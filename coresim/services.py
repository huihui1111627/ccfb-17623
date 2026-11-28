"""服务/镜像清单：由具体版本的组件组装，代表集群里真实的服务画像。

每个服务标注是否已做显式限额配置（configured=True 即“加固版”）。
"""
from __future__ import annotations

from typing import List

from .model import ServiceDefinition


SERVICES: List[ServiceDefinition] = [
    # ---------------- Java 系 ----------------
    ServiceDefinition(
        "legacy-java-order", "订单服务 order-svc", "java",
        "registry.example.com/order-svc:2.3.1",
        {"jvm": "8u131", "netty": "4.0", "jemalloc": "5.1", "tomcat": "8.5"},
        note="2018 年构建，JDK 8u131 早于容器支持回移植，从未升级"),
    ServiceDefinition(
        "legacy-java-order-hardened", "订单服务 order-svc（加固版）", "java",
        "registry.example.com/order-svc:2.4.0-hardened",
        {"jvm": "8u131", "netty": "4.0", "jemalloc": "5.1", "tomcat": "8.5"},
        configured=True, note="同镜像组件，全部 sizing 改为显式配置"),
    ServiceDefinition(
        "java-mixed-inventory", "库存服务 inventory-svc", "java",
        "registry.example.com/inventory-svc:5.1.0",
        {"jvm": "8u191", "netty": "4.1.50", "tomcat": "9.0", "tcmalloc": "2.10"},
        note="8u191 起 JVM 已识别 cgroup，但 Netty 2*cpu 与 tcmalloc 仍有残留风险"),
    ServiceDefinition(
        "modern-java-payment", "支付服务 payment-svc", "java",
        "registry.example.com/payment-svc:9.0.2",
        {"jvm": "17", "netty": "4.1.100", "tomcat": "10.1", "tcmalloc": "2.12"},
        note="JDK17 + 新版组件，默认即按 cgroup 限额 sizing"),

    # ---------------- Go 系 ----------------
    ServiceDefinition(
        "go-billing", "计费服务 billing-svc", "go",
        "registry.example.com/billing-svc:1.8.7",
        {"go": "1.9", "jemalloc": "5.3"},
        note="老 Go，未引入 automaxprocs，GOMAXPROCS 直接等于宿主机核数"),
    ServiceDefinition(
        "go-billing-hardened", "计费服务 billing-svc（加固版）", "go",
        "registry.example.com/billing-svc:1.9.0-hardened",
        {"go": "1.9", "jemalloc": "5.3"},
        configured=True, note="GOMAXPROCS/MALLOC_CONF 全部显式化"),
    ServiceDefinition(
        "go-gateway", "网关 gateway-svc", "go",
        "registry.example.com/gateway-svc:3.2.0",
        {"go": "1.18", "automaxprocs": "1.4"},
        note="引入 automaxprocs，GOMAXPROCS 自动跟随 quota（cgroup v1 集群）"),
    ServiceDefinition(
        "go-edge", "边缘代理 edge-proxy", "go",
        "registry.example.com/edge-proxy:0.7.3",
        {"go": "1.22", "automaxprocs": "1.5", "tcmalloc": "2.12"},
        note="automaxprocs 1.5 支持 v2；tcmalloc 新版自带 cgroup 内存感知"),

    # ---------------- Node 系 ----------------
    ServiceDefinition(
        "node-web-legacy", "活动页服务 promo-web", "nodejs",
        "registry.example.com/promo-web:0.9.4",
        {"nodejs": "10", "jemalloc": "5.1"},
        note="Node 10 cluster 按 os.cpus() 开 worker，老生代堆按宿主机内存推导"),
    ServiceDefinition(
        "node-bff", "BFF 聚合层 shop-bff", "nodejs",
        "registry.example.com/shop-bff:4.5.1",
        {"nodejs": "20"},
        note="Node 20 availableParallelism 结合亲和性，默认行为已安全"),

    # ---------------- Python 系 ----------------
    ServiceDefinition(
        "python-ml-api", "模型推理 API ml-api", "python",
        "registry.example.com/ml-api:1.2.6",
        {"cpython": "3.9", "tcmalloc": "2.10"},
        arrival_rps=400.0,
        note="gunicorn 默认 2n+1 worker，numpy 链路还自带数值库线程池"),
    ServiceDefinition(
        "python-ml-api-hardened", "模型推理 API ml-api（加固版）", "python",
        "registry.example.com/ml-api:1.3.0-hardened",
        {"cpython": "3.9", "tcmalloc": "2.10"},
        configured=True, arrival_rps=400.0,
        note="worker/数值库线程/分配器缓存全部显式收敛"),
    ServiceDefinition(
        "python-ingest", "数据接入 ingest-worker", "python",
        "registry.example.com/ingest-worker:7.0.0",
        {"cpython": "3.12"},
        arrival_rps=350.0, note="新版本解释器但 sizing 默认值没变"),

    # ---------------- 原生 / Rust / BEAM ----------------
    ServiceDefinition(
        "rust-router", "路由计算 route-engine", "rust",
        "registry.example.com/route-engine:0.11.2",
        {"tokio": "1.20", "jemalloc": "5.3"},
        note="Tokio worker=num_cpus=宿主机核数，jemalloc arena 同数膨胀"),
    ServiceDefinition(
        "cpp-dataplane", "数据面 data-plane", "cpp",
        "registry.example.com/data-plane:1.4.0",
        {"grpc-cpp": "1.30", "tcmalloc": "2.7"},
        note="gRPC 1.30 每核一个 CQ 轮询线程，tcmalloc 旧版线程缓存按核放大"),
    ServiceDefinition(
        "cpp-dataplane-v2", "数据面 data-plane（v2）", "cpp",
        "registry.example.com/data-plane:2.0.0",
        {"grpc-cpp": "1.60", "tcmalloc": "2.12"},
        note="新版 gRPC 实验性 cgroup 探测 + 新版 tcmalloc，行为已收敛"),
    ServiceDefinition(
        "erlang-im", "IM 长连接 im-server", "erlang",
        "registry.example.com/im-server:3.1.0",
        {"beam": "22"},
        arrival_rps=800.0, note="调度器与 dirty-cpu 调度器都按宿主机核数全开"),
    ServiceDefinition(
        "erlang-im-hardened", "IM 长连接 im-server（加固版）", "erlang",
        "registry.example.com/im-server:3.2.0-hardened",
        {"beam": "22"},
        configured=True, arrival_rps=800.0,
        note="+S 显式固定调度器数"),
]

SERVICES_BY_KEY = {s.key: s for s in SERVICES}
