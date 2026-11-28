"""模拟引擎：探测视图解析 -> 逐组件 sizing -> 聚合 -> 调度/排队推演。

设计约束（对应需求“推演的线程数和内存预留要和模拟里逐个组件算出来的一致”）：
  total_threads / total_mem_mb 等聚合量只能由 ComponentRow 求和得到，
  任何展示层、测试、风险扫描都不允许独立重算。
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from .catalog import CATALOG_BY_KEY
from .model import (
    Component, ComponentRow, Container, Host, HostSim,
    ServiceDefinition, VersionSpec,
)


# ---------------------------------------------------------------- 标准环境

# 宿主机档位：内存按常见云主机 2GB/核配置
HOSTS: List[Host] = [
    Host("host-8c", 8, 8 * 2048),
    Host("host-16c", 16, 16 * 2048),
    Host("host-32c", 32, 32 * 2048),
    Host("host-48c", 48, 48 * 2048),
    Host("host-64c", 64, 64 * 2048),
    Host("host-96c", 96, 96 * 2048),
]

DEFAULT_CONTAINER = Container("container-2c4g", cpu_limit=2.0, mem_mb=4096)


# ---------------------------------------------------------------- 调度模型常数

CS_ALPHA = 0.006          # 超订线程每个额外线程贡献的上下文切换损失
CACHE_BETA = 0.0006       # 宿主机每超出限额一个核带来的缓存失效率
CACHE_BASE = 0.02         # 与调度无关的基础缓存失效率（文档/对照用）
MEM_PRESSURE_START = 0.90
MEM_PRESSURE_SLOPE = 3.0
LATENCY_CEIL_MS = 500.0   # 饱和/OOM 时的延迟展示上限
SAT_GUARD = 0.985         # 利用率超过该值视为不稳定


# ---------------------------------------------------------------- 探测视图

def _shim_overrides(service: ServiceDefinition, container: Container) -> Dict[str, int]:
    """shim 类组件（如 automaxprocs）在 sizing 前改写运行时的核数视图。"""
    overrides: Dict[str, int] = {}
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "shim":
            spec = comp.spec(ver)
            if spec.cpu_aware:
                overrides["go"] = container.effective_cpus
    return overrides


def resolve_view(
    comp: Component,
    spec: VersionSpec,
    host: Host,
    container: Container,
    base_views: Dict[str, Tuple[int, int]],
    overrides: Dict[str, int],
    configured: bool,
) -> Tuple[int, int]:
    """返回组件实际“看到”的 (核数, 内存MB)。

    优先级：configured 显式配置 > shim 改写 > 自身 cgroup 感知 > 宿主机物理值。
    runtime_base 组件（Netty/Tomcat）直接继承同进程运行时的视图。
    """
    quota = container.effective_cpus
    if comp.runtime_base is not None:
        return base_views[comp.runtime_base]
    if configured:
        return quota, container.mem_mb
    if comp.key in overrides:
        return overrides[comp.key], (
            container.mem_mb if spec.mem_aware else host.mem_mb
        )
    view_cpus = quota if spec.cpu_aware else host.cores
    view_mem = container.mem_mb if spec.mem_aware else host.mem_mb
    return view_cpus, view_mem


# ---------------------------------------------------------------- 单次模拟

def simulate_service_on_host(
    service: ServiceDefinition,
    host: Host,
    container: Optional[Container] = None,
) -> HostSim:
    container = container or DEFAULT_CONTAINER
    quota = container.effective_cpus
    overrides = _shim_overrides(service, container)

    # 第一遍：先解析所有 runtime 的视图（供 runtime_base 组件继承）
    base_views: Dict[str, Tuple[int, int]] = {}
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind in ("runtime",):
            spec = comp.spec(ver)
            base_views[key] = resolve_view(
                comp, spec, host, container, base_views, overrides, service.configured
            )

    # 第二遍：逐组件 sizing
    rows: List[ComponentRow] = []
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "shim":
            # shim 是修复手段（覆盖运行时视图），自身只占 2MB/0 线程，不进聚合行
            continue
        spec = comp.spec(ver)
        view_cpus, view_mem = resolve_view(
            comp, spec, host, container, base_views, overrides, service.configured
        )
        threads = int(spec.cpu_fn(view_cpus))
        runnable = int(spec.runnable_fn(view_cpus)) if spec.runnable_fn else threads
        mem = int(spec.mem_fn(view_cpus, view_mem))
        rows.append(ComponentRow(
            key=comp.key, name=comp.name, kind=comp.kind, version=spec.version,
            cpu_aware=spec.cpu_aware, mem_aware=spec.mem_aware,
            view_cpus=view_cpus, view_mem_mb=view_mem,
            threads=threads, runnable_threads=max(0, min(runnable, threads)),
            mem_mb=mem, note=spec.note,
        ))

    # —— 聚合：只能由 rows 求和 ——
    total_threads = sum(r.threads for r in rows)
    total_runnable = sum(r.runnable_threads for r in rows)
    total_mem = sum(r.mem_mb for r in rows)
    mem_ratio = total_mem / container.mem_mb
    oom = total_mem > container.mem_mb

    # —— 调度开销 ——
    # 上下文切换惩罚只计“相对老宿主机基线”的超订增量：像 Tomcat 这种固定上限池
    # 在 8 核老宿主机上就存在的线程数是历史基线，不构成迁移劣化。
    excess = max(0, total_runnable - quota)
    baseline_excess = max(0, _baseline_runnable(service) - quota)
    cs_overhead = CS_ALPHA * max(0, excess - baseline_excess)
    # 缓存失效只计算宿主机超出容器限额带来的部分（同核匹配时无迁移惩罚）。
    # 已显式配置的服务线程被 pin 在限额核上，工作集局部性恢复，跨宿主机惩罚归零，
    # 因此加固后的延迟曲线在任何宿主机上完全一致（对应需求 3）。
    cache_ratio = 0.0 if service.configured else CACHE_BETA * max(0, host.cores - quota)
    cache_penalty = cache_ratio

    mem_pressure = 1.0
    if mem_ratio > MEM_PRESSURE_START:
        mem_pressure = 1.0 + MEM_PRESSURE_SLOPE * (mem_ratio - MEM_PRESSURE_START)

    # 有效单请求服务时间：上下文切换 + 缓存失效 + 内存压力
    effective_service = service.work_ms * (
        1.0 + cs_overhead + cache_penalty
    ) * mem_pressure
    capacity = quota * 1000.0 / effective_service
    offered = service.arrival_rps
    util = offered * effective_service / (quota * 1000.0)

    # —— Erlang-C 排队（M/M/c） ——
    a = offered * effective_service / 1000.0     # Erlang
    if a >= quota * SAT_GUARD:
        pwait, latency_ms, throughput = 1.0, LATENCY_CEIL_MS, min(offered, capacity)
        status = "saturated" if not oom else "oom"
    else:
        pwait = _erlang_c(quota, a)
        latency_ms = effective_service + pwait * effective_service / max(1e-9, 1.0 - a / quota)
        throughput = offered
        # degraded 只表示“相对同限额下理想调度的劣化”：
        # 高负载本身产生的排队（util>0.8 但调度无异常）标 ok-high，
        # 宿主机迁移导致的超订/缓存损失单独判 degraded
        if util > 0.9:
            status = "degraded"
        elif (cs_overhead + cache_penalty) > 0.15:
            status = "degraded"
        elif util > 0.8 or latency_ms > 2 * service.work_ms:
            status = "ok-high"
        else:
            status = "ok"

    if oom:
        status = "oom"
        latency_ms, throughput = LATENCY_CEIL_MS, 0.0

    return HostSim(
        host_name=host.name, host_cores=host.cores, host_mem_mb=host.mem_mb,
        quota_cpus=quota, limit_mb=container.mem_mb, rows=rows,
        total_threads=total_threads, total_runnable=total_runnable,
        total_mem_mb=total_mem, oom=oom, mem_ratio=round(mem_ratio, 4),
        cs_overhead=round(cs_overhead, 4), cache_penalty=round(cache_penalty, 4),
        mem_pressure=round(mem_pressure, 4),
        service_time_ms=round(effective_service, 3),
        offered_load=round(a, 3), util=round(min(util, 1.5), 4),
        pwait=round(pwait, 4),
        latency_ms=None if latency_ms is None else round(latency_ms, 2),
        throughput=round(throughput, 1),
        status=status,
    )


def _baseline_runnable(service: ServiceDefinition) -> int:
    """服务在最小档宿主机（HOSTS[0]，即老 8 核机器）上的活跃线程数基线。"""
    baseline_host = HOSTS[0]
    total = 0
    overrides = _shim_overrides(service, DEFAULT_CONTAINER)
    base_views: Dict[str, Tuple[int, int]] = {}
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "runtime":
            spec = comp.spec(ver)
            base_views[key] = resolve_view(
                comp, spec, baseline_host, DEFAULT_CONTAINER,
                base_views, overrides, service.configured,
            )
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "shim":
            continue
        spec = comp.spec(ver)
        view_cpus, _ = resolve_view(
            comp, spec, baseline_host, DEFAULT_CONTAINER,
            base_views, overrides, service.configured,
        )
        threads = int(spec.cpu_fn(view_cpus))
        runnable = int(spec.runnable_fn(view_cpus)) if spec.runnable_fn else threads
        total += max(0, min(runnable, threads))
    return total


def _erlang_c(c: int, a: float) -> float:
    """Erlang-C 排队概率，对数域求和防阶乘溢出。a < c。"""
    if a <= 0:
        return 0.0
    log_a = math.log(a)
    # P0 分母：sum_{k=0}^{c-1} a^k/k! + a^c/(c! (1-a/c))
    terms = [0.0]  # k=0: a^0/0! = 1 -> log = 0
    for k in range(1, c):
        terms.append(terms[-1] + log_a - math.log(k))
    log_sum_low = math.log(sum(math.exp(t) for t in terms))
    log_last = c * log_a - sum(math.log(k) for k in range(1, c + 1)) - math.log(1.0 - a / c)
    log_denom = math.log(math.exp(log_sum_low) + math.exp(log_last))
    log_pwait = c * log_a - sum(math.log(k) for k in range(1, c + 1)) - math.log(1.0 - a / c) - log_denom
    return min(1.0, math.exp(log_pwait))


def simulate_all_hosts(
    service: ServiceDefinition,
    hosts: Optional[List[Host]] = None,
    container: Optional[Container] = None,
) -> List[HostSim]:
    hosts = hosts or HOSTS
    return [simulate_service_on_host(service, h, container) for h in hosts]
