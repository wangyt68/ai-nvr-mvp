#!/usr/bin/env python3
"""ONVIF / RTSP 连通性探针（上线前真机联调第一步，不改任何配置）。

用法：
  python scripts/probe_onvif.py discover [--timeout 2] [--xaddr http://127.0.0.1:8080/onvif/device_service]
  python scripts/probe_onvif.py check --host 192.168.1.64 --port 554 \
      [--rtsp-port 554] [--path Streaming/Channels/101] \
      [--username u --password p] [--ffprobe]

凭据可来自环境变量 NVR_CAM_USER / NVR_CAM_PASSWORD，避免出现在命令行历史与日志中。
输出 JSON（不打印密码/完整 RTSP 地址中的凭据）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def _tcp_check(host: str, port: int, timeout: float) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, "ok"
    except OSError as exc:
        return False, type(exc).__name__


def cmd_discover(args: argparse.Namespace) -> int:
    from media_daemon.device_access.onvif_rtsp import probe_onvif_profile_s
    xaddrs = [args.xaddr] if args.xaddr else None
    found = probe_onvif_profile_s(timeout=args.timeout, xaddrs=xaddrs)
    print(json.dumps({"tool": "onvif_discover", "found": len(found),
                      "devices": [{"xaddr": d.get("xaddr"), "profile": d.get("profile")}
                                  for d in found]}, ensure_ascii=False, indent=2))
    return 0 if found else 2


def cmd_check(args: argparse.Namespace) -> int:
    from media_daemon.device_access.onvif_rtsp import build_rtsp_url
    host = args.host
    user = args.username if args.username is not None else os.environ.get("NVR_CAM_USER", "")
    pwd = args.password if args.password is not None else os.environ.get("NVR_CAM_PASSWORD", "")
    result: dict = {"tool": "onvif_check", "host": host, "checks": {}}
    ok_http, detail = _tcp_check(host, args.http_port, args.timeout)
    result["checks"]["onvif_http"] = {"port": args.http_port, "ok": ok_http, "detail": detail}
    ok_rtsp, detail = _tcp_check(host, args.rtsp_port, args.timeout)
    result["checks"]["rtsp_tcp"] = {"port": args.rtsp_port, "ok": ok_rtsp, "detail": detail}
    rtsp_url = build_rtsp_url(host, args.rtsp_port, args.path, user, pwd)
    # 输出脱敏地址（不含凭据）
    result["rtsp_url_masked"] = build_rtsp_url(host, args.rtsp_port, args.path, "", "")
    if args.ffprobe:
        ff = shutil.which("ffprobe")
        if not ff:
            result["checks"]["ffprobe"] = {"ok": False, "detail": "ffprobe_not_found"}
        else:
            try:
                env = dict(os.environ)
                proc = subprocess.run(
                    [ff, "-v", "error", "-rtsp_transport", "tcp", "-i", rtsp_url,
                     "-show_entries", "stream=codec_name,width,height", "-of", "json"],
                    capture_output=True, text=True, timeout=args.timeout + 8, env=env,
                )
                result["checks"]["ffprobe"] = {
                    "ok": proc.returncode == 0,
                    "detail": (proc.stderr or "").strip()[-200:] if proc.returncode else "ok",
                }
            except Exception as exc:  # noqa: BLE001
                result["checks"]["ffprobe"] = {"ok": False, "detail": type(exc).__name__}
    result["ok"] = ok_http and ok_rtsp
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 3


def main() -> int:
    ap = argparse.ArgumentParser(description="ONVIF / RTSP 连通性探针")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="WS-Discovery 探测 ONVIF Profile S 设备")
    d.add_argument("--timeout", type=float, default=2.0)
    d.add_argument("--xaddr", default=None,
                   help="指定 ONVIF XAddr 直接探测（如 http://127.0.0.1:8080/onvif/device_service）；"
                        "默认仍使用 239.255.255.250:3702 组播")
    d.set_defaults(func=cmd_discover)
    c = sub.add_parser("check", help="检查单台设备的 ONVIF/RTSP 端口与可选 ffprobe 取流")
    c.add_argument("--host", required=True)
    c.add_argument("--http-port", type=int, default=80)
    c.add_argument("--rtsp-port", type=int, default=554)
    c.add_argument("--path", default="Streaming/Channels/101")
    c.add_argument("--username", default=None)
    c.add_argument("--password", default=None)
    c.add_argument("--timeout", type=float, default=3.0)
    c.add_argument("--ffprobe", action="store_true")
    c.set_defaults(func=cmd_check)
    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
