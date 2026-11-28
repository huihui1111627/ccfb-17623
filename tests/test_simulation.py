"""一致性与黄金用例测试。运行：python3 -I tests/run_tests.py（见 scripts）。

核心断言：
A. 聚合线程数/内存 == 逐组件行之和（需求：推演值与逐组件计算一致）
B. 手算黄金用例 == 引擎输出
C. 加固后同一服务在所有宿主机上线程/内存/延迟完全一致（需求 3）
D. shim（automaxprocs）改写运行时视图
E. 继承组件（Netty/Tomcat）跟随 JVM 视图
"""
import sys
import unittest

sys.path.insert(0, "/Users/hhh/ccfb/runs/17623/workspace")

from coresim.catalog import CATALOG_BY_KEY
from coresim.config import config_report
from coresim.engine import HOSTS, DEFAULT_CONTAINER, _erlang_c, simulate_all_hosts, simulate_service_on_host
from coresim.fleet import generate_fleet, level_summary, scan_fleet
from coresim.model import Container
from coresim.services import SERVICES_BY_KEY


def jvm_gc(n):
    return n if n <= 8 else 8 + (n - 8) * 5 // 8


def jvm_threads(n):
    return jvm_gc(n) + n + 13


def jvm_runnable(n):
    return jvm_gc(n) + n


def jvm_mem(n, m):
    return m // 5 + 32 + jvm_threads(n)


class GoldenHandCalculation(unittest.TestCase):
    """legacy-java-order @ 8c/16GB 宿主 + 2c4g 容器，逐个组件手算。"""

    def setUp(self):
        self.svc = SERVICES_BY_KEY["legacy-java-order"]
        self.sim = simulate_service_on_host(self.svc, HOSTS[0], DEFAULT_CONTAINER)
        self.rows = {r.key: r for r in self.sim.rows}

    def test_jvm_row(self):
        # 8u131 不识别 cgroup：视图=宿主机 8 核/16384MB
        r = self.rows["jvm"]
        self.assertEqual((r.view_cpus, r.view_mem_mb), (8, 16384))
        self.assertEqual(r.threads, jvm_threads(8))           # 8 GC + 8 JIT + 13 = 29
        self.assertEqual(r.runnable_threads, jvm_runnable(8))  # 16
        self.assertEqual(r.mem_mb, jvm_mem(8, 16384))          # 3276+61=3337

    def test_netty_inherits_jvm_view(self):
        r = self.rows["netty"]
        self.assertEqual(r.view_cpus, 8)          # 继承 JVM 视图
        self.assertEqual(r.threads, 1 + 8)         # 4.0: boss 1 + worker n
        self.assertEqual(r.mem_mb, 16 + 8 * 8)

    def test_jemalloc_row(self):
        r = self.rows["jemalloc"]
        self.assertEqual(r.view_cpus, 8)
        self.assertEqual(r.threads, 0)             # 5.1 后台线程默认关闭
        self.assertEqual(r.mem_mb, 8 + 8)

    def test_tomcat_fixed_pool(self):
        r = self.rows["tomcat"]
        self.assertEqual(r.threads, 200)           # 固定上限，与核数无关
        self.assertEqual(r.runnable_threads, 10)   # n//2=4 -> 下限 10
        self.assertEqual(r.mem_mb, 232)

    def test_aggregate_equals_sum_of_rows(self):
        self.assertEqual(self.sim.total_threads, sum(r.threads for r in self.sim.rows))
        self.assertEqual(self.sim.total_runnable, sum(r.runnable_threads for r in self.sim.rows))
        self.assertEqual(self.sim.total_mem_mb, sum(r.mem_mb for r in self.sim.rows))
        self.assertEqual(self.sim.total_threads, 29 + 9 + 0 + 200)
        self.assertEqual(self.sim.total_mem_mb, 3337 + 80 + 16 + 232)

    def test_baseline_host_is_healthy(self):
        self.assertFalse(self.sim.oom)
        self.assertIn(self.sim.status, ("ok", "ok-high"))


class Golden96C(unittest.TestCase):
    """同一服务 @ 96c/192GB：组件读到宿主机规格后膨胀并 OOM。"""

    def setUp(self):
        self.svc = SERVICES_BY_KEY["legacy-java-order"]
        self.sim = simulate_service_on_host(self.svc, HOSTS[-1], DEFAULT_CONTAINER)
        self.rows = {r.key: r for r in self.sim.rows}

    def test_blind_components_see_host(self):
        self.assertEqual(self.rows["jvm"].view_cpus, 96)
        self.assertEqual(self.rows["jvm"].view_mem_mb, 196608)
        self.assertEqual(self.rows["netty"].view_cpus, 96)

    def test_jvm_96c_sizing(self):
        r = self.rows["jvm"]
        self.assertEqual(r.threads, jvm_threads(96))          # 63 GC + 96 JIT + 13 = 172
        self.assertEqual(jvm_gc(96), 63)
        self.assertEqual(r.mem_mb, jvm_mem(96, 196608))

    def test_oom(self):
        self.assertTrue(self.sim.oom)
        self.assertGreater(self.sim.total_mem_mb, 4096)
        self.assertEqual(self.sim.throughput, 0.0)
        self.assertEqual(self.sim.status, "oom")


class HardenedInvariance(unittest.TestCase):
    """需求 3：加固后任何宿主机上推演结果完全一致。"""

    def test_all_hardened_services_are_host_invariant(self):
        hardened = [s for s in SERVICES_BY_KEY.values() if s.configured]
        self.assertGreaterEqual(len(hardened), 4)
        for svc in hardened:
            sims = simulate_all_hosts(svc)
            base = sims[0]
            for sim in sims[1:]:
                self.assertEqual(sim.total_threads, base.total_threads, svc.key)
                self.assertEqual(sim.total_runnable, base.total_runnable, svc.key)
                self.assertEqual(sim.total_mem_mb, base.total_mem_mb, svc.key)
                self.assertEqual(sim.latency_ms, base.latency_ms, svc.key)
                self.assertEqual(sim.throughput, base.throughput, svc.key)
                self.assertEqual(sim.status, base.status, svc.key)
                for r in sim.rows:
                    self.assertEqual(r.view_cpus, 2, f"{svc.key}/{r.key}")
                    self.assertEqual(r.view_mem_mb, 4096)

    def test_config_report_renders_quota_values(self):
        svc = SERVICES_BY_KEY["go-billing-hardened"]
        report = config_report(svc, DEFAULT_CONTAINER)
        gomax = next(k for k in report if k["flag"] == "GOMAXPROCS")
        self.assertEqual(gomax["value"], "GOMAXPROCS=2")
        je = next(k for k in report if "MALLOC_CONF" in k["flag"])
        self.assertIn("narenas:2", je["value"])


class ShimAndAwareVersions(unittest.TestCase):
    def test_automaxprocs_overrides_go_view(self):
        plain = simulate_service_on_host(SERVICES_BY_KEY["go-billing"], HOSTS[-1])
        gw = simulate_service_on_host(SERVICES_BY_KEY["go-gateway"], HOSTS[-1])
        self.assertEqual(next(r for r in plain.rows if r.key == "go").view_cpus, 96)
        self.assertEqual(next(r for r in gw.rows if r.key == "go").view_cpus, 2)
        # automaxprocs 自身不进聚合行
        self.assertNotIn("automaxprocs", {r.key for r in gw.rows})

    def test_aware_jvm_uses_quota_on_all_hosts(self):
        for host in HOSTS:
            sim = simulate_service_on_host(SERVICES_BY_KEY["modern-java-payment"], host)
            jvm_row = next(r for r in sim.rows if r.key == "jvm")
            self.assertEqual(jvm_row.view_cpus, 2)
            self.assertEqual(jvm_row.view_mem_mb, 4096)

    def test_same_components_different_versions_differ(self):
        old = simulate_service_on_host(SERVICES_BY_KEY["cpp-dataplane"], HOSTS[-1])
        new = simulate_service_on_host(SERVICES_BY_KEY["cpp-dataplane-v2"], HOSTS[-1])
        old_thr = next(r for r in old.rows if r.key == "grpc-cpp").threads
        new_thr = next(r for r in new.rows if r.key == "grpc-cpp").threads
        self.assertEqual(old_thr, 96)     # 1.30 不识别 cgroup
        self.assertEqual(new_thr, 4)      # 1.60 识别，按 quota 2 -> 2*2


class ErlangC(unittest.TestCase):
    def test_limits(self):
        self.assertAlmostEqual(_erlang_c(2, 0.0), 0.0)
        self.assertGreater(_erlang_c(2, 1.9), 0.9)
        self.assertLessEqual(_erlang_c(4, 0.5), 1.0)
        # 高 c 不溢出
        self.assertGreater(_erlang_c(64, 63.0), 0.0)


class FleetScan(unittest.TestCase):
    def test_deterministic_generation(self):
        f1 = generate_fleet(64, seed=7)
        f2 = generate_fleet(64, seed=7)
        self.assertEqual([s.key for s in f1], [s.key for s in f2])
        self.assertEqual([s.components for s in f1], [s.components for s in f2])

    def test_scan_sorting_and_levels(self):
        fleet = generate_fleet(120, seed=11)
        records = scan_fleet(fleet)
        scores = [r.score for r in records]
        self.assertEqual(scores, sorted(scores, reverse=True))
        summary = level_summary(records)
        self.assertEqual(sum(summary.values()), len(records))
        # 集群里应当能扫出 critical（老 Java / Python 占比不低）
        self.assertGreater(summary["critical"], 0)
        # 加固镜像不允许出现在 critical/high
        for r in records:
            if r.configured:
                self.assertIn(r.level, ("safe", "low", "medium"))

    def test_every_record_carries_full_sims(self):
        records = scan_fleet(generate_fleet(20, seed=3))
        for r in records:
            self.assertEqual(len(r.sims), len(HOSTS))
            for sim in r.sims:
                self.assertEqual(sim.total_threads, sum(x.threads for x in sim.rows))
                self.assertEqual(sim.total_mem_mb, sum(x.mem_mb for x in sim.rows))


if __name__ == "__main__":
    unittest.main(verbosity=2)
