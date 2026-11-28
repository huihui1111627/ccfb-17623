"""Web 服务：stdlib http.server 提供 JSON API，前端为原生 JS/SVG 单页。

启动：python3 -I scripts/run_web.py [--port 8000]
"""
import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from coresim.catalog import CATALOG
from coresim.config import config_report
from coresim.engine import DEFAULT_CONTAINER, HOSTS, simulate_all_hosts
from coresim.fleet import generate_fleet, level_summary, scan_fleet
from coresim.services import SERVICES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, "web")

# 启动时一次性算好集群扫描（确定性数据，刷新页面结果不变）
_FLEET = generate_fleet(320)
_RECORDS = scan_fleet(_FLEET)
_SERVICE_INDEX = {s.key: s for s in SERVICES}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # 安静一点
        sys.stderr.write("[web] %s\n" % (fmt % args))

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, mime):
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        try:
            if path in ("/", "/index.html"):
                return self._send_file(os.path.join(WEB_DIR, "index.html"),
                                       "text/html; charset=utf-8")
            if path == "/app.js":
                return self._send_file(os.path.join(WEB_DIR, "app.js"),
                                       "application/javascript; charset=utf-8")
            if path == "/styles.css":
                return self._send_file(os.path.join(WEB_DIR, "styles.css"),
                                       "text/css; charset=utf-8")
            if path == "/api/meta":
                return self._send_json({
                    "hosts": [{"name": h.name, "cores": h.cores, "mem_mb": h.mem_mb}
                              for h in HOSTS],
                    "container": {
                        "cpu_limit": DEFAULT_CONTAINER.cpu_limit,
                        "mem_mb": DEFAULT_CONTAINER.mem_mb,
                        "effective_cpus": DEFAULT_CONTAINER.effective_cpus,
                    },
                    "catalog": [
                        {
                            "key": c.key, "name": c.name, "kind": c.kind,
                            "runtime_base": c.runtime_base,
                            "description": c.description,
                            "versions": [
                                {"version": v.version, "cpu_aware": v.cpu_aware,
                                 "mem_aware": v.mem_aware, "note": v.note}
                                for v in c.versions
                            ],
                        } for c in CATALOG
                    ],
                })
            if path == "/api/services":
                return self._send_json([
                    {
                        "key": s.key, "name": s.name, "language": s.language,
                        "image": s.image, "configured": s.configured,
                        "components": s.components, "note": s.note,
                    } for s in SERVICES
                ])
            if path.startswith("/api/service/"):
                key = path.rsplit("/", 1)[1]
                svc = _SERVICE_INDEX[key]
                sims = simulate_all_hosts(svc)
                return self._send_json({
                    "service": {
                        "key": svc.key, "name": svc.name, "language": svc.language,
                        "image": svc.image, "configured": svc.configured,
                        "components": svc.components, "note": svc.note,
                        "work_ms": svc.work_ms, "arrival_rps": svc.arrival_rps,
                    },
                    "sims": [s.to_dict() for s in sims],
                    "knobs": config_report(svc, DEFAULT_CONTAINER),
                })
            if path == "/api/fleet":
                return self._send_json({
                    "fleet_size": len(_FLEET),
                    "summary": level_summary(_RECORDS),
                    "records": [
                        {
                            "service_key": r.service_key, "service_name": r.service_name,
                            "image": r.image, "configured": r.configured,
                            "score": r.score, "level": r.level,
                            "worst_host": r.worst_host,
                            "threads_on_96": r.threads_on_96,
                            "mem_mb_on_96": r.mem_mb_on_96,
                            "limit_mb": r.limit_mb, "oom_on_96": r.oom_on_96,
                            "latency_ratio_96_vs_8": r.latency_ratio_96_vs_8,
                            "reasons": r.reasons,
                        } for r in _RECORDS
                    ],
                })
            if path == "/api/health":
                return self._send_json({"ok": True})
            self._send_json({"error": "not found"}, 404)
        except FileNotFoundError:
            self._send_json({"error": "file missing"}, 404)
        except KeyError as exc:
            self._send_json({"error": "unknown key: %s" % exc}, 404)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--host", default="127.0.0.1")
    args = p.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print("coresim web: http://%s:%d  (fleet=%d services)" %
          (args.host, args.port, len(_FLEET)))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
