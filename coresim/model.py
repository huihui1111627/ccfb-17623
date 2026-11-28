"""核心数据模型。所有数值单位：内存 MB，时间 ms，速率 req/s。"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional


# ---------------------------------------------------------------- 环境模型

@dataclass(frozen=True)
class Host:
    """宿主机：组件能探测到的物理资源。"""
    name: str
    cores: int          # 逻辑核数（os.cpu_count / sched_getaffinity 看到的值）
    mem_mb: int         # 物理内存（/proc/meminfo 看到的值）


@dataclass(frozen=True)
class Container:
    """cgroup 容器限额。"""
    name: str
    cpu_limit: float    # cpu.cfs_quota / cpu.cfs_period 折算的核数（可为小数）
    mem_mb: int         # memory.limit_in_bytes / memory.max
    cpu_period_us: int = 100_000

    @property
    def effective_cpus(self) -> int:
        """限额可占用的整核数（线程池 sizing 通常按 ceil 取整）。"""
        import math
        return max(1, math.ceil(self.cpu_limit))


# ---------------------------------------------------------------- 组件目录

@dataclass(frozen=True)
class Knob:
    """把组件收敛到容器限额所需的一个显式配置项。"""
    target: str         # 配置位置：环境变量 / 启动参数 / 配置文件
    flag: str           # 配置名
    template: str       # 模板，{quota} {limit_mb} 运行时替换
    description: str


@dataclass(frozen=True)
class VersionSpec:
    """组件某个版本的探测与资源行为。

    cpu_fn(view_cpus) -> 该组件创建的线程总数（含空闲但已创建的）
    runnable_fn(view_cpus) -> 其中真正会参与抢核的活跃线程（默认等于 cpu_fn）
    mem_fn(view_cpus, view_mem_mb) -> 预留内存 MB（线程栈 / 堆 / arena / 缓冲）
    """
    version: str
    cpu_aware: bool     # 核数探测是否识别 cgroup cpu 限额
    mem_aware: bool     # 内存探测是否识别 cgroup memory 限额
    cpu_fn: Callable[[int], int]
    mem_fn: Callable[[int, int], int]
    runnable_fn: Optional[Callable[[int], int]] = None
    note: str = ""


@dataclass(frozen=True)
class Component:
    key: str
    name: str
    kind: str                       # runtime / pool / allocator / rpc / scheduler / shim
    runtime_base: Optional[str]     # 如 netty 继承 jvm 的核数视图
    versions: List[VersionSpec]
    knobs: List[Knob]
    description: str

    def spec(self, version: str) -> VersionSpec:
        for v in self.versions:
            if v.version == version:
                return v
        raise KeyError(f"{self.key} 无版本 {version}，可选: {[v.version for v in self.versions]}")


# ---------------------------------------------------------------- 推演结果

@dataclass
class ComponentRow:
    """单个组件在一次模拟中的逐项结果（聚合值必须由这些行求和得到）。"""
    key: str
    name: str
    kind: str
    version: str
    cpu_aware: bool
    mem_aware: bool
    view_cpus: int          # 组件“自以为”机器有多少核
    view_mem_mb: int        # 组件“自以为”机器有多少内存
    threads: int            # 实际创建线程数
    runnable_threads: int   # 参与抢核的活跃线程数
    mem_mb: int             # 预留内存 MB
    note: str

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class HostSim:
    """一个服务在一台宿主机上的完整模拟结果。"""
    host_name: str
    host_cores: int
    host_mem_mb: int
    quota_cpus: int
    limit_mb: int
    rows: List[ComponentRow]
    # —— 聚合量，全部由 rows 求和，禁止独立计算 ——
    total_threads: int
    total_runnable: int
    total_mem_mb: int
    oom: bool
    mem_ratio: float
    # —— 调度与排队 ——
    cs_overhead: float          # 上下文切换导致的有效算力损失比例
    cache_penalty: float        # 缓存失效导致的有效算力损失比例
    mem_pressure: float         # 内存接近限额时 GC/回收压力倍数
    service_time_ms: float      # 单请求有效服务时间
    offered_load: float         # 到达强度（Erlang）
    util: float                 # 限额核利用率
    pwait: float                # Erlang-C 排队概率
    latency_ms: Optional[float]
    throughput: float           # 实际吞吐 req/s（OOM 为 0）
    status: str                 # ok / degraded / saturated / oom

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["rows"] = [r.to_dict() for r in self.rows]
        return d


@dataclass
class ServiceDefinition:
    """一个镜像 / 服务：由若干具体版本的组件组装而成。"""
    key: str
    name: str
    language: str
    image: str
    components: Dict[str, str]          # component_key -> version
    configured: bool = False            # 镜像是否已做显式限额配置
    work_ms: float = 2.0                # 单请求 CPU 工作量
    arrival_rps: float = 600.0          # 入口请求速率
    note: str = ""


@dataclass
class RiskRecord:
    service_key: str
    service_name: str
    image: str
    configured: bool
    score: int                          # 0-100
    level: str                          # critical / high / medium / low / safe
    worst_host: Optional[str]           # 从哪一档宿主机开始出问题
    threads_on_96: int
    mem_mb_on_96: int
    limit_mb: int
    oom_on_96: bool
    latency_ratio_96_vs_8: float
    reasons: List[str]
    sims: List[HostSim] = field(default_factory=list)

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["sims"] = [s.to_dict() for s in self.sims]
        return d
