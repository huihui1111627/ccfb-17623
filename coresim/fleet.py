"""集群扫描：批量生成服务画像，对每个服务跑全部宿主机档位并做风险评分。"""
from __future__ import annotations

import copy
import random
from typing import Dict, List, Optional, Tuple

from .engine import HOSTS, simulate_all_hosts
from .model import Container, HostSim, RiskRecord, ServiceDefinition
from .services import SERVICES


# 可用于生成随机集群的原型（去掉手工加固版，加固版单独按概率生成）
_ARCHETYPES = [s for s in SERVICES if not s.configured]
_HARDENED = {s.key: s for s in SERVICES if s.configured}
_HARDENED_PAIR = {
    "legacy-java-order": "legacy-java-order-hardened",
    "go-billing": "go-billing-hardened",
    "python-ml-api": "python-ml-api-hardened",
    "erlang-im": "erlang-im-hardened",
}

# 老技术栈在真实集群里占比更高
_WEIGHTS = {
    "legacy-java-order": 14, "java-mixed-inventory": 9, "modern-java-payment": 5,
    "go-billing": 13, "go-gateway": 8, "go-edge": 5,
    "node-web-legacy": 10, "node-bff": 5,
    "python-ml-api": 9, "python-ingest": 6,
    "rust-router": 5, "cpp-dataplane": 5, "cpp-dataplane-v2": 3, "erlang-im": 3,
}


def generate_fleet(n: int = 320, seed: int = 20261129) -> List[ServiceDefinition]:
    """确定性生成 n 个服务：约 15% 为已加固镜像。"""
    rng = random.Random(seed)
    keys = [s.key for s in _ARCHETYPES]
    weights = [_WEIGHTS[k] for k in keys]
    fleet: List[ServiceDefinition] = []
    for i in range(n):
        proto_key = rng.choices(keys, weights=weights, k=1)[0]
        proto = next(s for s in _ARCHETYPES if s.key == proto_key)
        hardened = rng.random() < 0.15
        if hardened and proto_key in _HARDENED_PAIR:
            proto = _HARDENED[_HARDENED_PAIR[proto_key]]
        svc = copy.deepcopy(proto)
        # object.__setattr__ 绕过 dataclass frozen 不适用（ServiceDefinition 非 frozen）
        svc.key = f"{proto.key}-{i:03d}"
        suffix = rng.choice(("prod-a", "prod-b", "canary", "staging"))
        svc.name = f"{proto.name} #{i:03d} ({suffix})"
        base_image = proto.image.split(":")[0]
        tag = f"{rng.randint(0, 9)}.{rng.randint(0, 30)}.{rng.randint(0, 99)}"
        if hardened:
            tag += "-hardened"
        svc.image = f"{base_image}:{tag}"
        fleet.append(svc)
    return fleet


def _first_bad_host(sims: List[HostSim]) -> Tuple[Optional[str], List[str]]:
    """返回从哪一档宿主机开始出问题，以及该档位的原因列表。"""
    baseline = sims[0]
    for sim in sims:
        reasons: List[str] = []
        if sim.oom:
            reasons.append(f"内存预留 {sim.total_mem_mb}MB > 限额 {sim.limit_mb}MB，OOM 被杀")
        if baseline.latency_ms and sim.latency_ms and sim.latency_ms > 2 * baseline.latency_ms:
            reasons.append(
                f"延迟 {sim.latency_ms}ms 较老宿主机 {baseline.latency_ms}ms 翻倍"
                f"（上下文切换损失 {sim.cs_overhead:.0%}、缓存失效 {sim.cache_penalty:.1%}）"
            )
        if sim.status in ("saturated",):
            reasons.append("限额核利用率打满，排队系统进入饱和")
        if reasons:
            return sim.host_name, reasons
    return None, []


def score_service(sims: List[HostSim], configured: bool, arrival_rps: float) -> Tuple[int, str, Optional[str], List[str]]:
    sim96 = next(s for s in sims if s.host_cores == 96)
    baseline = sims[0]
    reasons: List[str] = []
    score = 0

    # 内存维度（权重最高：直接被杀）
    if sim96.oom:
        over = sim96.total_mem_mb - sim96.limit_mb
        score += 45 + min(25, over // 200)
        reasons.append(f"96 核宿主机上 OOM：预留 {sim96.total_mem_mb}MB / 限额 {sim96.limit_mb}MB")
    elif sim96.mem_ratio > 0.9:
        score += 20
        reasons.append(f"96 核宿主机内存水位 {sim96.mem_ratio:.0%}，逼近限额")
    elif sim96.mem_ratio > 0.6:
        score += 6

    # 延迟维度
    if baseline.latency_ms and sim96.latency_ms:
        ratio = sim96.latency_ms / max(0.01, baseline.latency_ms)
        if ratio >= 5:
            score += 32
        elif ratio >= 2:
            score += 16
        elif ratio >= 1.3:
            score += 7
        elif ratio >= 1.1:
            score += 3
        if ratio >= 1.3:
            reasons.append(f"96 核 vs 8 核延迟劣化 {ratio:.1f} 倍")

    # 线程超订维度
    over_sub = sim96.total_runnable - sim96.quota_cpus
    if over_sub > 32:
        score += min(14, 3 + over_sub // 20)
        reasons.append(f"{sim96.total_runnable} 个活跃线程争抢 {sim96.quota_cpus} 个限额核")
    elif over_sub > 8:
        score += 4

    # 饱和（实际吞吐跌破入口速率）是比单纯延迟劣化更严重的故障
    if not sim96.oom and sim96.throughput < arrival_rps * 0.99:
        score += 14
        reasons.append(f"96 核宿主机上排队饱和，吞吐跌至 {sim96.throughput:.0f} rps")

    if configured:
        score = min(score, 5)   # 已显式配置的镜像只保留残余风险分

    score = max(0, min(100, score))
    if score >= 60:
        level = "critical"      # OOM 类（直接被杀）
    elif score >= 44:
        level = "high"          # 饱和类（吞吐塌陷/延迟十倍级劣化）
    elif score >= 10:
        level = "medium"        # 延迟/内存劣化但仍可服务
    elif score > 0:
        level = "low"
    else:
        level = "safe"

    first_bad, bad_reasons = _first_bad_host(sims)
    if first_bad:
        reasons = bad_reasons + reasons
    return score, level, first_bad, reasons


def scan_fleet(
    fleet: Optional[List[ServiceDefinition]] = None,
    container: Optional[Container] = None,
) -> List[RiskRecord]:
    fleet = fleet or generate_fleet()
    records: List[RiskRecord] = []
    for svc in fleet:
        sims = simulate_all_hosts(svc, HOSTS, container)
        score, level, first_bad, reasons = score_service(sims, svc.configured, svc.arrival_rps)
        sim96 = next(s for s in sims if s.host_cores == 96)
        sim8 = sims[0]
        ratio = (
            sim96.latency_ms / max(0.01, sim8.latency_ms)
            if sim96.latency_ms and sim8.latency_ms else 1.0
        )
        records.append(RiskRecord(
            service_key=svc.key, service_name=svc.name, image=svc.image,
            configured=svc.configured, score=score, level=level,
            worst_host=first_bad, threads_on_96=sim96.total_threads,
            mem_mb_on_96=sim96.total_mem_mb, limit_mb=sim96.limit_mb,
            oom_on_96=sim96.oom, latency_ratio_96_vs_8=round(ratio, 2),
            reasons=reasons, sims=sims,
        ))
    records.sort(key=lambda r: (-r.score, r.service_key))
    return records


def level_summary(records: List[RiskRecord]) -> Dict[str, int]:
    out: Dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0, "safe": 0}
    for r in records:
        out[r.level] += 1
    return out
