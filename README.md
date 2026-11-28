# coresim — 容器内进程运行时行为模拟器

模拟一个 **2 核 / 4GB 限额容器**中的多语言服务，在 **8 → 96 核不同宿主机**上的运行时行为：
组件如何探测核数与内存、按探测结果开多少线程 / 预留多少内存、超额线程在限额核上调度的
上下文切换与缓存失效代价，以及由此导致的延迟、吞吐变化和 OOM。

纯 Python 标准库实现，无第三方依赖。

## 背景问题

同一服务在 8 核虚拟机上正常，迁到 96 核宿主机后延迟升高、频繁 OOM：
程序和依赖库启动时按 `os.cpu_count()` / `/proc/meminfo` / `sched_getaffinity` 探测机器规格，
在容器里读到的是**宿主机的 96 核**而非 cgroup 限额的 2 核，于是线程池、GC 线程、内存 arena
全部按 96 核开，几百个线程抢 2 个核，内存按核数乘出来超过 4GB 被杀。

## 目录结构

```
coresim/
  model.py      数据模型：Host/Container/Component/HostSim/RiskRecord
  catalog.py    12 个组件族、44 个版本的探测行为与 sizing 公式
  engine.py     探测视图解析、逐组件推演、Erlang-C 排队与调度开销模型
  services.py   18 个服务镜像（14 个原型 + 4 个加固版）
  config.py     把组件 knob 模板按容器限额渲染成显式配置清单
  fleet.py      320 服务集群的确定性生成与风险评分排序
scripts/
  run_cli.py    四个场景的命令行入口
  run_web.py    stdlib http.server + JSON API
web/            单页前端（原生 JS + 手绘 SVG 图表）
tests/          黄金手算用例 + 一致性不变量测试
data/           CLI 导出的 JSON 推演结果
```

## 运行方式

```bash
# 测试（黄金用例 + 聚合一致性 + 加固不变量）
python3 -I tests/test_simulation.py

# 四个场景
python3 -I scripts/run_cli.py catalog --service legacy-java-order   # 场景1：组件清单与逐组件 sizing
python3 -I scripts/run_cli.py curves  --service go-billing          # 场景2：延迟/吞吐曲线与拐点
python3 -I scripts/run_cli.py config  --service go-billing          # 场景3：显式配置清单
python3 -I scripts/run_cli.py scan    --n 320                        # 场景4：集群风险扫描
python3 -I scripts/run_cli.py demo                                  # 四场景连跑

# Web 页面：http://127.0.0.1:8000
python3 -I scripts/run_web.py --port 8000
```

## 组件目录与探测方式（场景 1）

| 组件 | 版本 | 核数探测 | 内存探测 | sizing 行为 |
|---|---|---|---|---|
| HotSpot JVM | 8u131 | 宿主机 | 宿主机 | GC=`8+(n-8)*5/8`，JIT=n，堆=内存/4 |
| HotSpot JVM | 8u191 / 11 / 17 | **cgroup** | **cgroup** | 同公式，视图换成 quota / limit |
| Go runtime | 1.8–1.22 | 宿主机 | 宿主机 | GOMAXPROCS=n，线程=n+10 |
| Node.js | 10 / 14 | 宿主机 | 宿主机 | cluster worker=n，每进程 4 个 libuv 线程 |
| Node.js | 18 / 20 | 20 起 cgroup | 18 起 cgroup | availableParallelism 结合亲和性 |
| CPython | 3.6–3.12 | 宿主机 | 宿主机 | gunicorn worker=2n+1 |
| Netty | 4.0 / 4.1 | 继承 JVM 视图 | 继承 JVM | worker=n / 2n，PoolArena 每核一块 |
| jemalloc | 5.1 / 5.3 | 宿主机 | 宿主机 | narenas=n，5.3 起后台线程 |
| tcmalloc | 2.7–2.12 | 宿主机 | 2.12 起 cgroup | per-CPU slab 按核预留 |
| gRPC C++ | 1.30 / 1.48 | 宿主机 | 宿主机 | CQ 数=n，1.48 起双线程 |
| gRPC C++ | 1.60 | **cgroup** | 宿主机 | 实验性 cgroup 探测 |
| Tokio | 1.8–1.35 | 宿主机 | 宿主机 | worker=num_cpus=n |
| Erlang BEAM | 22 / 25 / 26 | 宿主机 | 26 起 cgroup | 调度器 n + dirty-cpu n |
| Tomcat | 8.5–10.1 | 继承 JVM（固定上限池对照） | — | maxThreads=200，不随核数膨胀 |
| automaxprocs | 1.4 / 1.5 | **cgroup shim** | — | init 时改写 GOMAXPROCS=ceil(quota) |

关键建模区分：**总线程**（含空闲但已创建的线程，栈内存按此预留）与
**活跃线程**（真正参与抢核，Tomcat 这类固定上限池两者不同）。

## 推演模型

逐组件计算后**求和**得到聚合量（测试强制断言聚合值 == 逐行之和）：

```
视图核数   = cgroup 感知组件 ? ceil(cpu_quota) : 宿主机逻辑核
线程/内存  = 各版本 sizing 公式（见 catalog.py，每个公式带 note 说明依据）
超订线程   = max(0, 活跃线程 - 限额核)
上下文切换损失 = α · (超订线程 - 老宿主机基线超订)          # α=0.006
缓存失效损失   = β · max(0, 宿主机核数 - 限额核)            # β=0.0006
内存压力       = 1 + 3 · max(0, 预留/限额 - 0.90)
有效服务时间   = work_ms · (1 + 切换损失 + 缓存损失) · 内存压力
延迟         = Erlang-C(M/M/c) 排队：服务时间 + Pwait · 服务时间/(1-util)
OOM         = 预留内存 > 4096MB → 吞吐 0、延迟 500ms 封顶
```

加固模式（`configured=True`）下所有组件视图强制为 quota/limit、缓存惩罚归零（pin 核后
局部性恢复），因此**同一加固服务在任意宿主机上的线程数、内存、延迟完全相同**（测试断言）。

## 典型推演结论

| 服务 | 8 核宿主机 | 首发问题档 | 96 核宿主机 |
|---|---|---|---|
| legacy-java-order (JDK 8u131) | 238 线程 / 3665MB，正常 | **16 核即 OOM** | 469 线程 / 40645MB，OOM |
| node-web-legacy (Node 10) | 41 线程 / 3584MB，正常 | **16 核即 OOM** | 481 线程 / 475GB，OOM |
| python-ml-api (gunicorn) | 52 线程 / 1601MB，正常 | **16 核即 OOM** | 580 线程 / 153GB，OOM |
| go-billing (Go 1.9) | 22 线程，4.3ms | 32 核延迟劣化，48 核饱和 | 110 线程，62ms → 饱和 |
| erlang-im (OTP 22) | 20 线程，9.3ms | **32 核饱和** | 196 线程，吞吐跌至 331 rps |
| modern-java-payment (JDK 17) | 全程正常 | — | 延迟仅 4.3→5.0ms |
| 各加固版 | 任意宿主机线程/内存/延迟完全一致 | 无拐点 | 与 8 核相同 |

320 服务集群扫描分布：critical 103（OOM）/ high 8（饱和）/ medium 66（劣化）/
low 141 / safe 2，另含 16 个已加固镜像（风险分被 cap 到 5 以下）。

## 页面

- **① 服务组件推演**：每个组件在 6 档宿主机上的探测视图、线程数、内存预留，及聚合表
- **② 延迟/吞吐曲线**：延迟、吞吐、线程、内存四张 SVG 折线图 + 拐点自动判定
- **③ 显式配置清单**：按 2c4g 渲染的全部 knob（如 `GOMAXPROCS=2`、
  `-XX:ActiveProcessorCount=2`、`MALLOC_CONF=narenas:2`），附加固前后对比
- **④ 集群风险清单**：五级风险排序、首发问题档位、过滤、点击跳转服务详情
