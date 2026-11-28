"""组件目录：语言运行时、线程池、内存分配器、RPC 框架等。

版本差异是本目录的核心：同一组件在不同版本上对 cgroup 的识别能力不同，
sizing 公式也可能变化。所有公式在 note 中注明现实依据或“模拟假设”。

约定：
- cpu_fn(n) -> 创建的线程总数（含已创建但空闲的线程，内存按此数预留）
- runnable_fn(n) -> 真正参与抢核的活跃线程（默认等于 cpu_fn）
- mem_fn(n, m) -> 预留内存 MB，n=探测到的核数，m=探测到的内存 MB
"""
from __future__ import annotations

import math
from typing import List

from .model import Component, Knob, VersionSpec


# ----------------------------------------------------------- 1. JVM / HotSpot

def _jvm_gc_threads(n: int) -> int:
    """HotSpot ParallelGCThreads 经典公式：n<=8 取 n，否则 8+(n-8)*5/8。"""
    if n <= 8:
        return n
    return 8 + (n - 8) * 5 // 8


def _jvm_threads(n: int) -> int:
    gc = _jvm_gc_threads(n)
    jit = n                       # CICompilerCount 默认随核数
    fixed = 13                    # Reference/Finalizer/Signal/Cleaner/Service 等固定线程
    return gc + jit + fixed


def _jvm_runnable(n: int) -> int:
    # 固定服务线程长期阻塞在队列上，不参与常规抢核；只有 GC/JIT 工作线程会并行争抢
    return _jvm_gc_threads(n) + n


def _jvm_mem(n: int, m: int) -> int:
    # 老版本默认 MaxHeapSize=物理内存/4；线程栈 1MB/线程，Metaspace/CodeCache 取固定基线。
    # 模型校准：8 核/16GB 老宿主机 + 2c4g 容器下默认预留应略低于限额（真实部署通常可启动）
    heap = m // 5
    overhead = 32 + _jvm_threads(n)
    return heap + overhead


JVM = Component(
    key="jvm", name="HotSpot JVM", kind="runtime", runtime_base=None,
    description="Java 运行时：GC/JIT 线程数与默认堆大小均按探测到的机器规格推导",
    versions=[
        VersionSpec("8u131", False, False, _jvm_threads, _jvm_mem,
                    runnable_fn=_jvm_runnable,
                    note="UseContainerSupport 回移植之前，/proc 读取宿主机规格"),
        VersionSpec("8u191", True, True, _jvm_threads, _jvm_mem,
                    runnable_fn=_jvm_runnable,
                    note="8u191 回移植容器支持（JDK-8146115 系列），识别 cgroup v1"),
        VersionSpec("11.0.1", True, True, _jvm_threads, _jvm_mem,
                    runnable_fn=_jvm_runnable,
                    note="JDK 11 原生容器感知，按 quota 与 memory.limit 推导"),
        VersionSpec("17", True, True, _jvm_threads, _jvm_mem,
                    runnable_fn=_jvm_runnable,
                    note="JDK 17 同时支持 cgroup v1/v2，容器感知默认开启"),
    ],
    knobs=[
        Knob("jvm-flag", "-XX:ActiveProcessorCount", "-XX:ActiveProcessorCount={quota}",
             "强制 JVM 看到的处理器数，GC/JIT/各线程池全部收敛到该值"),
        Knob("jvm-flag", "-XX:MaxRAMPercentage", "-XX:MaxRAMPercentage=75.0",
             "按容器内存限额百分比定堆（等价显式 -Xmx{limit_mb_75}m）"),
        Knob("jvm-flag", "-XX:ParallelGCThreads", "-XX:ParallelGCThreads={quota}",
             "显式固定 GC 线程数，覆盖核数推导公式"),
        Knob("jvm-flag", "-XX:CICompilerCount", "-XX:CICompilerCount=2",
             "JIT 编译线程固定为 2，容器场景足够"),
    ],
)


# ----------------------------------------------------------- 2. Go runtime

def _go_threads(n: int) -> int:
    return n + 10                 # GOMAXPROCS 个 P + sysmon/scavenge/信号等后台线程


def _go_mem(n: int, m: int) -> int:
    # 每个 P 持有 mcache/g 栈缓存/调度队列；GC 目标堆随规格放大
    return 12 + n * 2 + m // 100


GO = Component(
    key="go", name="Go runtime", kind="runtime", runtime_base=None,
    description="Go 运行时：GOMAXPROCS 默认=宿主机逻辑核（截至 1.22 运行时本身不读 cgroup）",
    versions=[
        VersionSpec(v, False, False, _go_threads, _go_mem,
                    note="runtime 不识别 cgroup quota，GOMAXPROCS=宿主机核数；需 automaxprocs 或显式设置")
        for v in ("1.8", "1.9", "1.18", "1.22")
    ],
    knobs=[
        Knob("env", "GOMAXPROCS", "GOMAXPROCS={quota}",
             "直接限制 P 的数量，所有工作线程与 per-P 缓存随之收敛"),
        Knob("env", "GOMEMLIMIT", "GOMEMLIMIT={limit_mb_soft}MiB",
             "Go 1.19+ 软内存上限，GC 按该值回收（取限额的 90%）"),
    ],
)


# ----------------------------------------------------------- 3. Node.js / libuv

def _node_threads(n: int) -> int:
    # cluster 模式：1 主 + n worker，每进程 4 个 libuv 线程池线程
    return 1 + n * (1 + 4)


def _node_mem(n: int, m: int) -> int:
    per_proc = 32 + m // 40       # 每进程老生代堆 + 基础开销，随探测内存线性放大
    return 40 + n * per_proc


NODEJS = Component(
    key="nodejs", name="Node.js", kind="runtime", runtime_base=None,
    description="Node.js：libuv 线程池固定 4，但 cluster worker 数常按 os.cpus() 开",
    versions=[
        VersionSpec("10", False, False, _node_threads, _node_mem,
                    note="os.cpus() 返回宿主机核数；老生代堆按宿主机内存推导"),
        VersionSpec("14", False, False, _node_threads, _node_mem,
                    note="仍无 cgroup 感知，worker 与堆按宿主机规格膨胀"),
        VersionSpec("18", False, True, _node_threads, _node_mem,
                    note="模拟假设：堆尺寸开始参考 cgroup memory，但 os.cpus() 仍是宿主机"),
        VersionSpec("20", True, True, _node_threads, _node_mem,
                    note="availableParallelism() 结合亲和性，模拟假设 cluster 改用该 API"),
    ],
    knobs=[
        Knob("env", "WEB_CONCURRENCY", "WEB_CONCURRENCY={quota}",
             "显式指定 cluster/PM2 worker 数，不使用 os.cpus()"),
        Knob("node-flag", "--max-old-space-size", "NODE_OPTIONS=--max-old-space-size={limit_mb_75}",
             "按容器内存的 75% 限定单进程老生代堆"),
        Knob("env", "UV_THREADPOOL_SIZE", "UV_THREADPOOL_SIZE=4",
             "libuv 线程池显式固定，避免被误调大"),
    ],
)


# ----------------------------------------------------------- 4. CPython

def _py_workers(n: int) -> int:
    return 2 * n + 1              # gunicorn 默认公式 2*cpu+1


def _py_threads(n: int) -> int:
    return 1 + _py_workers(n) * 3   # 1 master + 每 worker 进程 2 个辅助线程


def _py_mem(n: int, m: int) -> int:
    per = 24 + m // 250          # 每解释器：基础 24MB + 随探测内存放大的 import/缓冲
    return 32 + _py_workers(n) * per


CPYTHON = Component(
    key="cpython", name="CPython", kind="runtime", runtime_base=None,
    description="CPython + gunicorn：worker 数默认 2*cpu+1，os.cpu_count 不识别 cgroup",
    versions=[
        VersionSpec(v, False, False, _py_threads, _py_mem,
                    note="os.cpu_count()/sched_getaffinity 看到宿主机全部核（未设 cpuset 时）")
        for v in ("3.6", "3.9", "3.11", "3.12")
    ],
    knobs=[
        Knob("cli", "gunicorn --workers", "gunicorn --workers={quota} --threads=2",
             "worker 数显式绑定容器 quota，不再用 2n+1 公式"),
        Knob("env", "GUNICORN_CMD_ARGS", "GUNICORN_CMD_ARGS=--workers={quota}",
             "不改启动命令时通过环境变量覆盖"),
        Knob("env", "OMP_NUM_THREADS", "OMP_NUM_THREADS=1 MKL_NUM_THREADS=1",
             "数值库（numpy/torch 链路）内部线程池同步收敛"),
    ],
)


# ----------------------------------------------------------- 5. Netty（JVM 系线程池）

def _netty_threads_40(n: int) -> int:
    return 1 + n                  # boss 1 + worker n（4.0 旧默认）


def _netty_threads_41(n: int) -> int:
    return 1 + 2 * n              # boss 1 + worker 2*availableProcessors


def _netty_mem(n: int, m: int) -> int:
    return 16 + n * 8             # PoolArena（heap+direct）及每核池化缓冲


NETTY = Component(
    key="netty", name="Netty", kind="pool", runtime_base="jvm",
    description="Netty EventLoop：线程数取 Runtime.availableProcessors()，继承 JVM 的核数视图",
    versions=[
        VersionSpec("4.0", False, False, _netty_threads_40, _netty_mem,
                    note="worker group 默认 1*cpu；视图继承同进程 JVM"),
        VersionSpec("4.1.50", False, False, _netty_threads_41, _netty_mem,
                    note="worker group 默认 2*cpu，视图继承同进程 JVM"),
        VersionSpec("4.1.100", False, False, _netty_threads_41, _netty_mem,
                    note="sizing 公式不变；仍靠 JVM 的 ActiveProcessorCount 收敛"),
    ],
    knobs=[
        Knob("jvm-prop", "io.netty.eventLoopThreads", "-Dio.netty.eventLoopThreads={netty_io}",
             "显式 IO 线程数（建议 2*quota），覆盖 availableProcessors 推导"),
        Knob("jvm-prop", "io.netty.allocator.numDirectArenas",
             "-Dio.netty.allocator.numDirectArenas={quota} -Dio.netty.allocator.numHeapArenas={quota}",
             "池化分配器 arena 数绑定 quota，避免每核一块直接内存"),
    ],
)


# ----------------------------------------------------------- 6. jemalloc

def _je_mem(n: int, m: int) -> int:
    return 8 + n            # 每 arena 元数据 + dirty page 保留（1MB/arena 量级）


JEMALLOC = Component(
    key="jemalloc", name="jemalloc", kind="allocator", runtime_base=None,
    description="jemalloc：默认 narenas=逻辑核数，经 sysconf 探测，不读 cgroup",
    versions=[
        VersionSpec("5.1", False, False, lambda n: 0, _je_mem,
                    note="5.1 后台清理线程默认关闭，不额外建线程；arena 仍按宿主机核数"),
        VersionSpec("5.3", False, False, lambda n: min(n, 4), _je_mem,
                    note="background_thread 启用后每 arena 可派生后台线程（模型上限 4）"),
    ],
    knobs=[
        Knob("env", "MALLOC_CONF",
             "MALLOC_CONF=narenas:{quota},max_background_threads:2,dirty_decay_ms:1000",
             "arena 数绑定 quota，并限制后台清理线程"),
        Knob("env", "MALLOC_ARENA_MAX", "MALLOC_ARENA_MAX={quota}",
             "兼容写法，等价 narenas 上限"),
    ],
)


# ----------------------------------------------------------- 7. tcmalloc

TCMALLOC = Component(
    key="tcmalloc", name="tcmalloc", kind="allocator", runtime_base=None,
    description="tcmalloc：线程缓存/ per-CPU 缓存随核数预留，新版开始具备 cgroup 内存感知",
    versions=[
        VersionSpec("2.7", False, False, lambda n: 0, lambda n, m: 16 + n * 3,
                    note="gperftools 旧版：thread cache 总量按核放大，不识别 cgroup"),
        VersionSpec("2.10", False, False, lambda n: 0, lambda n, m: 24 + n * 4,
                    note="per-CPU cache 上线，每核 slab 预留更大"),
        VersionSpec("2.12", False, True, lambda n: 0, lambda n, m: 24 + n * 4,
                    note="模拟假设：RSS 管控参考 cgroup memory，但 per-CPU slab 数仍看宿主机"),
    ],
    knobs=[
        Knob("env", "TCMALLOC_PERCPU_CACHE_MAX_CAPACITY",
             "TCMALLOC_PERCPU_CACHE_MAX_CAPACITY={quota}",
             "per-CPU cache 槽位按 quota 收敛"),
        Knob("env", "TCMALLOC_MAX_TOTAL_THREAD_CACHE_BYTES",
             "TCMALLOC_MAX_TOTAL_THREAD_CACHE_BYTES=67108864",
             "线程缓存总量封顶 64MB，不随核数膨胀"),
    ],
)


# ----------------------------------------------------------- 8. gRPC C++

GRPC_CPP = Component(
    key="grpc-cpp", name="gRPC C++ core", kind="rpc", runtime_base=None,
    description="gRPC 同步服务端：completion queue 与轮询线程默认按核数开",
    versions=[
        VersionSpec("1.30", False, False, lambda n: n, lambda n, m: 24 + n * 8,
                    note="NUM_CQS 默认=cpu 数，每 CQ 一个轮询线程"),
        VersionSpec("1.48", False, False, lambda n: 2 * n, lambda n, m: 24 + n * 8,
                    note="默认每 CQ 双线程，线程数翻倍"),
        VersionSpec("1.60", True, False, lambda n: 2 * n, lambda n, m: 24 + n * 8,
                    note="模拟假设：新版实验性 cgroup 探测生效，核数视图取 quota"),
    ],
    knobs=[
        Knob("code", "ServerBuilder.SetSyncServerOption",
             "builder.SetSyncServerOption(NUM_CQS, {quota}); "
             "builder.SetSyncServerOption(MIN_POLLERS, 1);",
             "CQ 数量与 poller 下限显式绑定 quota"),
        Knob("env", "GRPC_POLL_STRATEGY", "GRPC_POLL_STRATEGY=epoll1",
             "单 epoll fd 模型，避免每核一个 poller 线程"),
    ],
)


# ----------------------------------------------------------- 9. Tokio（Rust）

def _tokio_threads(n: int) -> int:
    return n + 8                    # worker 线程=n，blocking 池懒创建（模型基线 8）


TOKIO = Component(
    key="tokio", name="Tokio runtime", kind="scheduler", runtime_base=None,
    description="Tokio 多线程 runtime：worker 数默认取 num_cpus（读 /proc/cpuinfo，不读 cgroup）",
    versions=[
        VersionSpec(v, False, False, _tokio_threads, lambda n, m: 10 + n * 2,
                    note="num_cpus crate 看到宿主机全部逻辑核")
        for v in ("1.8", "1.20", "1.35")
    ],
    knobs=[
        Knob("env", "TOKIO_WORKER_THREADS", "TOKIO_WORKER_THREADS={quota}",
             "1.20+ 支持环境变量直接收敛 worker 数"),
        Knob("code", "Builder::new().worker_threads",
             "tokio::runtime::Builder::new_multi_thread().worker_threads({quota})",
             "全版本通用的显式构造方式"),
    ],
)


# ----------------------------------------------------------- 10. Erlang/OTP BEAM

def _beam_threads(n: int) -> int:
    return 2 * n + 4              # n 调度器 + n dirty-cpu 调度器 + 辅助线程


BEAM = Component(
    key="beam", name="Erlang/OTP BEAM", kind="runtime", runtime_base=None,
    description="BEAM：默认调度器数=逻辑核数，dirty CPU 调度器同数，另加辅助线程",
    versions=[
        VersionSpec("22", False, False, _beam_threads, lambda n, m: 48 + n * 6,
                    note="调度器按宿主机核数全开，内存探测同样不识别 cgroup"),
        VersionSpec("25", False, False, _beam_threads, lambda n, m: 48 + n * 6,
                    note="CPU 拓扑检测增强，但仍不直接识别 cgroup quota"),
        VersionSpec("26", False, True, _beam_threads, lambda n, m: 48 + n * 6,
                    note="模拟假设：内存监督参考 cgroup limit；调度器数仍需 +S 显式收敛"),
    ],
    knobs=[
        Knob("erl-flag", "+S", "erl +S {quota}:{quota} +SDio {quota}",
             "常规与 dirty 调度器数同时绑定 quota"),
        Knob("env", "ERL_FLAGS", "ERL_FLAGS=+S {quota}:{quota}",
             "不改启动脚本时经环境变量注入"),
    ],
)


# ----------------------------------------------------------- 11. Tomcat（JVM 系固定上限池，对照组）

def _tomcat_threads(n: int) -> int:
    return 200                    # maxThreads=200，压测下全部创建（栈内存按此预留）


def _tomcat_runnable(n: int) -> int:
    # 上限池不随核数膨胀；真正活跃的线程只占一部分，其余空闲（不参与抢核）
    return min(200, max(10, n // 2))


def _tomcat_mem(n: int, m: int) -> int:
    return 32 + 200 * 1           # 200 个线程各 1MB 栈 + 连接缓冲，固定成本


TOMCAT = Component(
    key="tomcat", name="Apache Tomcat", kind="pool", runtime_base="jvm",
    description="Tomcat HTTP 连接器：maxThreads=200 固定上限，是“不按核数膨胀”的对照组组件",
    versions=[
        VersionSpec(v, False, False, _tomcat_threads, _tomcat_mem,
                    runnable_fn=_tomcat_runnable,
                    note="线程总数固定 200；视图继承 JVM，但 sizing 本身不随核数变化")
        for v in ("8.5", "9.0", "10.1")
    ],
    knobs=[
        Knob("config", "server.tomcat.threads.max",
             "server.tomcat.threads.max=200",
             "显式声明上限（默认即 200，作用是防止被人改成按核数计算）"),
        Knob("config", "server.tomcat.threads.min-spare",
             "server.tomcat.threads.min-spare=10",
             "最小空闲线程收敛，避免冷启动建满 200 线程"),
    ],
)


# ----------------------------------------------------------- 12. uber automaxprocs（Go 修复 shim）

AUTOMAXPROCS = Component(
    key="automaxprocs", name="uber-go/automaxprocs", kind="shim", runtime_base=None,
    description="Go 侧 cgroup 修复库：init 时把 GOMAXPROCS 改写为 cpu quota（自身几乎不耗资源）",
    versions=[
        VersionSpec("1.4", True, False, lambda n: 0, lambda n, m: 2,
                    note="支持 cgroup v1，启动时改写 GOMAXPROCS=ceil(quota/period)"),
        VersionSpec("1.5", True, False, lambda n: 0, lambda n, m: 2,
                    note="增加 cgroup v2 支持；只修核数，不管内存"),
    ],
    knobs=[
        Knob("code", "blank import", 'import _ "go.uber.org/automaxprocs"',
             "一行引入即可生效；也可用 GOMAXPROCS 环境变量覆盖"),
    ],
)


CATALOG: List[Component] = [
    JVM, GO, NODEJS, CPYTHON, NETTY, JEMALLOC, TCMALLOC,
    GRPC_CPP, TOKIO, BEAM, TOMCAT, AUTOMAXPROCS,
]
CATALOG_BY_KEY = {c.key: c for c in CATALOG}
