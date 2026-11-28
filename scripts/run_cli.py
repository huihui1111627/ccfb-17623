"""命令行入口，覆盖需求中的四个推演场景。

用法：
  python3 -I scripts/run_cli.py catalog  [--service KEY]
  python3 -I scripts/run_cli.py curves   [--service KEY] [--out data/curves.json]
  python3 -I scripts/run_cli.py config   [--service KEY]
  python3 -I scripts/run_cli.py scan     [--n 320] [--out data/fleet_scan.json]
  python3 -I scripts/run_cli.py demo                                # 四个场景全跑一遍
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from coresim.catalog import CATALOG, CATALOG_BY_KEY
from coresim.config import config_report
from coresim.engine import DEFAULT_CONTAINER, HOSTS, simulate_all_hosts
from coresim.fleet import generate_fleet, level_summary, scan_fleet
from coresim.services import SERVICES, SERVICES_BY_KEY

# ---------------------------------------------------------------- 场景 1

def cmd_catalog(args):
    svc = SERVICES_BY_KEY[args.service] if args.service else None
    if svc is None:
        out = []
        for comp in CATALOG:
            out.append({
                "key": comp.key, "name": comp.name, "kind": comp.kind,
                "runtime_base": comp.runtime_base, "description": comp.description,
                "versions": [
                    {
                        "version": v.version, "cpu_aware": v.cpu_aware,
                        "mem_aware": v.mem_aware, "note": v.note,
                    } for v in comp.versions
                ],
            })
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print("=" * 96)
    print("服务: %s  镜像: %s" % (svc.name, svc.image))
    print("组件清单与探测方式（组件版本 -> 核数/内存探测 -> 各宿主机 sizing）")
    print("=" * 96)
    sims = simulate_all_hosts(svc)
    sim_by_host = {s.host_name: s for s in sims}
    for key, ver in svc.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "shim":
            spec = comp.spec(ver)
            print("\n[shim] %s %s —— cgroup 感知=%s，启动时改写运行时视图"
                  % (comp.name, ver, spec.cpu_aware))
            continue
        spec = comp.spec(ver)
        print("\n[%s] %s %s  CPU感知=%s 内存感知=%s  视图继承=%s"
              % (comp.kind, comp.name, ver, spec.cpu_aware, spec.mem_aware,
                 comp.runtime_base or "-"))
        print("    %s" % spec.note)
        print("    %-10s %8s %10s %10s %10s %10s" %
              ("宿主机", "视图核数", "视图内存", "线程", "活跃线程", "预留MB"))
        for host in HOSTS:
            row = next(r for r in sim_by_host[host.name].rows if r.key == key)
            print("    %-10s %8d %9dMB %10d %10d %9dMB" %
                  (host.name, row.view_cpus, row.view_mem_mb,
                   row.threads, row.runnable_threads, row.mem_mb))
    print("\n" + "-" * 96)
    print("%-10s %10s %10s %12s %8s %12s %10s" %
          ("宿主机", "总线程", "活跃线程", "预留内存", "水位", "延迟ms", "状态"))
    for s in sims:
        print("%-10s %10d %10d %10dMB %7.0f%% %12s %10s" %
              (s.host_name, s.total_threads, s.total_runnable, s.total_mem_mb,
               100 * s.mem_ratio, str(s.latency_ms), s.status))


# ---------------------------------------------------------------- 场景 2

def cmd_curves(args):
    svc = SERVICES_BY_KEY[args.service] if args.service else SERVICES[0]
    sims = simulate_all_hosts(svc)
    payload = {
        "service": svc.key,
        "hosts": [h.name for h in HOSTS],
        "cores": [h.cores for h in HOSTS],
        "latency": [s.latency_ms for s in sims],
        "throughput": [s.throughput for s in sims],
        "threads": [s.total_threads for s in sims],
        "runnable": [s.total_runnable for s in sims],
        "mem_mb": [s.total_mem_mb for s in sims],
        "status": [s.status for s in sims],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print("written %s" % args.out)
    else:
        print(text)

    # 文本版拐点分析
    base_lat = sims[0].latency_ms or 1.0
    print("\n延迟/吞吐随宿主机核数变化（拐点分析）:")
    for s in sims:
        flag = ""
        if s.oom:
            flag = "  <-- OOM 被杀"
        elif s.status in ("degraded", "saturated"):
            flag = "  <-- 从该档起劣化"
        print("  %-10s 延迟 %7sms  吞吐 %7.1f rps  线程 %4d  水位 %5.1f%%%s" %
              (s.host_name, str(s.latency_ms), s.throughput,
               s.total_threads, 100 * s.mem_ratio, flag))


# ---------------------------------------------------------------- 场景 3

def cmd_config(args):
    svc = SERVICES_BY_KEY[args.service] if args.service else SERVICES[0]
    report = config_report(svc, DEFAULT_CONTAINER)
    print("服务: %s" % svc.name)
    print("按 2 核 / 4096MB 容器限额渲染的显式配置清单:")
    print("-" * 96)
    cur = None
    for item in report:
        if item["component"] != cur:
            cur = item["component"]
            print("\n# %s" % cur)
        print("  [%-9s] %s" % (item["target"], item["flag"]))
        print("      %s" % item["value"])
        print("      -> %s" % item["description"])

    # 验证配置后跨宿主机一致性
    hardened = SERVICES_BY_KEY.get(svc.key + "-hardened")
    if hardened is not None:
        sims = simulate_all_hosts(hardened)
        lat = {s.latency_ms for s in sims}
        mem = {s.total_mem_mb for s in sims}
        thr = {s.total_threads for s in sims}
        print("\n加固版跨宿主机一致性验证: 线程集合=%s 内存集合=%s 延迟集合=%s"
              % (thr, mem, lat))
        assert len(lat) == 1 and len(mem) == 1 and len(thr) == 1


# ---------------------------------------------------------------- 场景 4

def cmd_scan(args):
    fleet = generate_fleet(args.n)
    records = scan_fleet(fleet)
    summary = level_summary(records)
    payload = {
        "fleet_size": len(fleet),
        "summary": summary,
        "records": [r.to_dict() for r in records],
    }
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("written %s" % args.out)
    print("集群扫描: %d 个服务  风险分布 %s" % (len(fleet), summary))
    print("-" * 100)
    print("%-3s %-26s %-7s %-9s %-9s %8s %10s %s" %
          ("#", "服务", "评分", "等级", "首发档", "线程96", "内存96", "原因"))
    for i, r in enumerate(records[:25], 1):
        reason = r.reasons[0] if r.reasons else ""
        print("%-3d %-26s %-7d %-9s %-9s %8d %9dMB %s" %
              (i, r.service_name[:26], r.score, r.level,
               r.worst_host or "-", r.threads_on_96, r.mem_mb_on_96, reason[:60]))


def cmd_demo(args):
    print("#" * 96)
    print("# 场景 1：组件清单与逐组件推演（legacy-java-order）")
    print("#" * 96)
    args.service = "legacy-java-order"
    cmd_catalog(args)
    print("\n" + "#" * 96)
    print("# 场景 2：延迟/吞吐曲线与拐点（go-billing）")
    print("#" * 96)
    args.service = "go-billing"
    args.out = None
    cmd_curves(args)
    print("\n" + "#" * 96)
    print("# 场景 3：显式配置清单（go-billing）")
    print("#" * 96)
    args.service = "go-billing"
    cmd_config(args)
    print("\n" + "#" * 96)
    print("# 场景 4：集群风险扫描")
    print("#" * 96)
    args.n = 320
    args.out = None
    cmd_scan(args)


def main():
    p = argparse.ArgumentParser(description="容器内进程运行时行为模拟器")
    sub = p.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("catalog", help="场景1：组件清单与逐组件 sizing 推演")
    p1.add_argument("--service", default=None)
    p1.set_defaults(func=cmd_catalog)

    p2 = sub.add_parser("curves", help="场景2：延迟/吞吐随宿主机核数曲线")
    p2.add_argument("--service", default=None)
    p2.add_argument("--out", default=None)
    p2.set_defaults(func=cmd_curves)

    p3 = sub.add_parser("config", help="场景3：按容器限额渲染的显式配置清单")
    p3.add_argument("--service", default=None)
    p3.set_defaults(func=cmd_config)

    p4 = sub.add_parser("scan", help="场景4：集群扫描与风险排序")
    p4.add_argument("--n", type=int, default=320)
    p4.add_argument("--out", default=None)
    p4.set_defaults(func=cmd_scan)

    p5 = sub.add_parser("demo", help="四个场景依次演示")
    p5.set_defaults(func=cmd_demo)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
