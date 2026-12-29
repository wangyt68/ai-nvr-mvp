#!/usr/bin/env python3
"""HTTP 压测/稳定性冒烟（无需第三方依赖）。

示例：
  # 只读端点并发压测（默认 30 秒）
  python scripts/load_test.py --base-url http://127.0.0.1:8000 --concurrency 20 --duration 30
  # 带登录压测受保护只读端点
  python scripts/load_test.py --username admin --password '...' --concurrency 10 --duration 60
  # 长稳（建议 72h 放到独立环境）：--duration 259200 --interval-report 60
输出：请求总数/2xx 成功率/RPS/状态码分布/各端点 p50 p95 p99 延迟。

口径：
  * 成功 = 2xx；4xx/5xx/网络异常一律计入 failed，error_rate 不被隐藏。
  * --include-agent 时 /api/agent/* 受 NVR_AGENT_RATE_LIMIT（默认 30 次/分/用户）限流，
    403 属于预期结果；这些限流路径与常规压测路径分开统计并单独标注，
    阈值判定使用常规压测路径 error_rate，且任何 5xx 都直接判失败。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict

LOAD_GROUP = "load_paths"
RATE_LIMITED_GROUP = "rate_limited_paths"
# agent/high-risk/mcp 共用 30 次/分/用户的内存滑动窗口限流，压测必然触顶
RATE_LIMITED_PREFIXES = ("/api/agent/", "/api/high-risk/", "/mcp")
RATE_LIMIT_NOTE = (
    "agent/high-risk/mcp 端点受 NVR_AGENT_RATE_LIMIT（默认 30 次/分/用户）限流，"
    "高频压测下 403 为预期结果；限流阈值未被提高或取消，此处单独统计以免掩盖常规路径真实错误率"
)


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.lat: dict[str, list[float]] = defaultdict(list)
        self.errors: dict[str, int] = defaultdict(int)
        self.status: dict[str, int] = defaultdict(int)
        self.endpoint_status: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.group: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "failed": 0})
        self.total = 0
        self.failed = 0

    def add(self, name: str, ms: float, ok: bool, status: int, group: str) -> None:
        with self.lock:
            self.total += 1
            self.lat[name].append(ms)
            key = str(status)
            self.status[key] += 1
            self.endpoint_status[name][key] += 1
            self.group[group]["total"] += 1
            if not ok:
                self.failed += 1
                self.errors[name] += 1
                self.group[group]["failed"] += 1


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(round(q * (len(s) - 1)))))
    return round(s[idx], 1)


def _req(method: str, url: str, body: dict | None = None, token: str = "",
         timeout: float = 5.0) -> tuple[bool, int, dict | list | None]:
    data = None
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except ValueError:
                parsed = None
            # 成功口径严格按 2xx：4xx（含限流 403、参数校验 400）、5xx 一律视为失败
            return 200 <= resp.status < 300, resp.status, parsed
    except urllib.error.HTTPError as exc:
        return 200 <= exc.code < 300, exc.code, None
    except Exception:  # noqa: BLE001 - 连接/超时异常，状态码记为 0
        return False, 0, None


def main() -> int:
    ap = argparse.ArgumentParser(description="AI-NVR HTTP 压测/稳定性脚本")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--username", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--concurrency", type=int, default=10)
    ap.add_argument("--duration", type=float, default=30.0, help="秒")
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--max-error-rate", type=float, default=0.01)
    ap.add_argument("--interval-report", type=float, default=0.0,
                    help=">0 时每隔 N 秒输出一行进度（长稳用）")
    ap.add_argument("--include-agent", action="store_true",
                    help="同时压 /api/agent/status 与只读查询（不发写操作）；"
                         "这些路径受 30/min/用户限流，403 单独统计并标注")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    token = ""
    if args.username:
        ok, _code, body = _req("POST", base + "/api/auth/login",
                               {"username": args.username, "password": args.password})
        if not ok or not isinstance(body, dict):
            print("登录失败", file=sys.stderr)
            return 2
        token = str(((body.get("data") or {}).get("access_token")) or "")
        if not token:
            print("登录响应缺少 access_token", file=sys.stderr)
            return 2

    def build_paths() -> list[tuple[str, str, str]]:
        """返回 (path, 端点名, 统计分组)；事件时间窗每次循环取最近 24h 毫秒，合法且 <30 天。"""
        end_ms = int(time.time() * 1000) + 60_000
        start_ms = end_ms - 24 * 3600 * 1000
        items = [("/healthz", None)]
        if token:
            items += [
                ("/api/channels", None),
                (f"/api/events?start={start_ms}&end={end_ms}&page=1&page_size=20", None),
                ("/api/audit-logs?page=1&page_size=20", None),
            ]
            if args.include_agent:
                items += [("/api/agent/status", None), ("/api/agent/tools/schema", None)]
        return [
            (path, path.split("?")[0],
             RATE_LIMITED_GROUP if path.startswith(RATE_LIMITED_PREFIXES) else LOAD_GROUP)
            for path, _body in items
        ]

    stats = Stats()
    stop_at = time.monotonic() + args.duration
    started = time.monotonic()

    def worker(seed: int) -> None:
        rnd = random.Random(seed)
        while time.monotonic() < stop_at:
            for path, name, group in build_paths():
                if time.monotonic() >= stop_at:
                    break
                t0 = time.perf_counter()
                ok, status, _ = _req("GET", base + path, None, token, args.timeout)
                stats.add(name, (time.perf_counter() - t0) * 1000, ok, status, group)
            time.sleep(rnd.uniform(0.0, 0.05))

    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(max(1, args.concurrency))]
    for t in threads:
        t.start()
    last_report = started
    while any(t.is_alive() for t in threads):
        time.sleep(0.5)
        if args.interval_report > 0 and time.monotonic() - last_report >= args.interval_report:
            last_report = time.monotonic()
            with stats.lock:
                print(json.dumps({"t": round(time.monotonic() - started, 1),
                                  "total": stats.total, "failed": stats.failed}),
                      flush=True)
    elapsed = max(1e-6, time.monotonic() - started)
    with stats.lock:
        total, failed = stats.total, stats.failed
        status_dist = {k: stats.status[k] for k in sorted(stats.status)}
        load = dict(stats.group.get(LOAD_GROUP, {"total": 0, "failed": 0}))
        limited = dict(stats.group.get(RATE_LIMITED_GROUP, {"total": 0, "failed": 0}))
        limited["expected_403"] = sum(
            v.get("403", 0) for name, v in stats.endpoint_status.items()
            if name.startswith(RATE_LIMITED_PREFIXES)
        )
        summary = {
            "duration_sec": round(elapsed, 2), "concurrency": args.concurrency,
            "total": total, "failed": failed,
            "error_rate": round(failed / total, 4) if total else 1.0,
            "rps": round(total / elapsed, 1),
            "status_distribution": status_dist,
            "success_definition": "2xx",
            LOAD_GROUP: {
                "total": load["total"], "failed": load["failed"],
                "error_rate": round(load["failed"] / load["total"], 4) if load["total"] else 1.0,
                "threshold": args.max_error_rate,
            },
            RATE_LIMITED_GROUP: {
                "enabled": bool(args.include_agent),
                "total": limited["total"], "failed": limited["failed"],
                "expected_403": limited["expected_403"],
                "error_rate": (round(limited["failed"] / limited["total"], 4)
                               if limited["total"] else 0.0),
                "limit": "30/min/user (API 进程默认；由 NVR_AGENT_RATE_LIMIT 覆盖)",
                "client_env_NVR_AGENT_RATE_LIMIT": os.environ.get("NVR_AGENT_RATE_LIMIT", "<unset>"),
                "note": RATE_LIMIT_NOTE,
            },
            "server_errors": sum(v for k, v in status_dist.items() if k.isdigit() and int(k) >= 500),
            "endpoints": {
                name: {
                    "count": len(vals), "failed": stats.errors.get(name, 0),
                    "status_distribution": dict(stats.endpoint_status[name]),
                    "p50_ms": _pct(vals, 0.50), "p95_ms": _pct(vals, 0.95),
                    "p99_ms": _pct(vals, 0.99), "max_ms": round(max(vals), 1) if vals else 0.0,
                }
                for name, vals in stats.lat.items()
            },
        }
    if args.include_agent:
        print(f"注意：{RATE_LIMIT_NOTE}", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # 阈值只判定常规压测路径；限流路径 403 单独统计且已在报告中标注，不被掩盖也不算作压测失败。
    # 任何 5xx 一律判失败，防止限流分组掩盖服务端错误。
    load_error_rate = load["failed"] / load["total"] if load["total"] else 1.0
    if not total or not load["total"] or load_error_rate > args.max_error_rate or summary["server_errors"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
