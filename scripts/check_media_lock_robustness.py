"""一次性真实进程验证：写锁期间 media_daemon 心跳快速失败 + 事件循环不被阻塞。

用法：cd project && PYTHONPATH=backend python scripts/check_media_lock_robustness.py
（不会被 pytest 收集；仅用于给主理人提供真实 uvicorn 进程的实测耗时）
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT / "backend"
sys.path.insert(0, str(BACKEND))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _service_headers() -> dict[str, str]:
    """内部端点服务令牌（与子进程 env 同源；未配置时返回空，dev 非严格模式仍可用）。"""
    tok = os.environ.get("NVR_GATEWAY_SERVICE_TOKEN")
    return {"X-NVR-Service-Token": tok} if tok else {}


def get(url: str, timeout: float = 5.0):
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers=_service_headers())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, time.perf_counter() - t0, json.loads(r.read().decode())


def post(url: str, payload: dict, timeout: float = 20.0):
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **_service_headers()},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, time.perf_counter() - t0, json.loads(r.read().decode())


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="media_robust_"))
    db = str(tmp / "nvr.db")
    from shared.db import init_db

    init_db(db)
    now = int(time.time() * 1000)
    con = sqlite3.connect(db, timeout=5.0)
    for cid in (1, 2):
        con.execute(
            "INSERT INTO channels (id,name,group_name,protocol,ip,port,enabled,status,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (cid, f"{cid}号通道", "一楼", "RTSP", "127.0.0.1", 554, 1, "offline", now, now))
    con.commit()
    con.close()

    port = free_port()
    # NVR_ENV=prod 会默认开启严格鉴权，故为子进程与请求头设置同一个独立服务令牌
    if not os.environ.get("NVR_GATEWAY_SERVICE_TOKEN"):
        os.environ["NVR_GATEWAY_SERVICE_TOKEN"] = "robust-token-" + os.urandom(8).hex()
    env = dict(os.environ, PYTHONPATH=str(BACKEND), NVR_DB=db,
               NVR_MEDIA_DIR=str(tmp / "media"), NVR_ENV="prod")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "media_daemon.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                get(f"{base}/healthz", timeout=1.0)
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise SystemExit("media_daemon 未能启动")
        print(f"media_daemon 已启动 :{port}（NVR_ENV=prod，无 ffmpeg）")

        # 常态：心跳写库应生效
        st, dt, body = post(f"{base}/internal/control/heartbeat",
                            {"channel_id": 1, "status": "online"})
        print(f"[无锁] heartbeat -> {st} {dt*1000:.0f}ms ok={body['ok']}")

        locker = sqlite3.connect(db, isolation_level=None, timeout=1.0)
        locker.execute("BEGIN IMMEDIATE")
        try:
            t0 = time.perf_counter()
            st1, dt1, b1 = post(f"{base}/internal/control/heartbeat",
                                {"channel_id": 1, "status": "online"})
            st2, dt2, b2 = post(f"{base}/internal/control/heartbeat",
                                {"channel_id": 2, "status": "online"})
            print(f"[写锁中] heartbeat#1 -> {st1} {dt1*1000:.0f}ms ok={b1['ok']}")
            print(f"[写锁中] heartbeat#2 -> {st2} {dt2*1000:.0f}ms ok={b2['ok']}")

            # 事件循环可用性：控制请求还在等锁时，/healthz 与 /internal/status 应持续快速返回
            slow = threading.Thread(
                target=lambda: post(f"{base}/internal/control/heartbeat",
                                    {"channel_id": 1, "status": "online"}))
            slow.start()
            time.sleep(0.05)
            lat_hz, lat_st = [], []
            for _ in range(5):
                s1, d1, _ = get(f"{base}/healthz")
                s2, d2, body2 = get(f"{base}/internal/status")
                assert s1 == 200 and s2 == 200
                lat_hz.append(d1)
                lat_st.append(d2)
            slow.join()
            print(f"[写锁中] /healthz 最大 {max(lat_hz)*1000:.0f}ms；"
                  f"/internal/status 最大 {max(lat_st)*1000:.0f}ms；"
                  f"online={body2['online']}")
        finally:
            locker.execute("ROLLBACK")
            locker.close()

        con = sqlite3.connect(db, timeout=5.0)
        rows = con.execute(
            "SELECT id,status,last_heartbeat_at FROM channels ORDER BY id").fetchall()
        con.close()
        print(f"[锁释放后] channels 表: {rows}")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
