#!/usr/bin/env python
"""Docker Compose 一次性初始化：建库、bootstrap 管理员、将 dev 通道指向模拟 IPC。"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from nvr_api.auth.passwords import hash_password
from shared.db import init_db
from shared.utils import now_ms


def main() -> int:
    db_path = os.environ.get("NVR_DB", "/data/nvr.db")
    user = os.environ.get("NVR_BOOTSTRAP_USER", "admin")
    password = os.environ.get("NVR_BOOTSTRAP_PASSWORD", "Admin@12345")
    init_db(db_path)
    con = sqlite3.connect(db_path)
    try:
        if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            ts = now_ms()
            # 仅 dev 演示栈免首登强制改密，便于 docker compose up 后立即体验；
            # 生产（NVR_ENV=prod）始终强制 must_change_password=1。
            force_change = 0 if os.environ.get("NVR_ENV", "dev").lower() == "dev" else 1
            con.execute(
                "INSERT INTO users(username,password_hash,role_id,display_name,"
                "must_change_password,created_at,updated_at) VALUES (?,?,1,?,?,?,?)",
                (user, hash_password(password), "管理员", force_change, ts, ts),
            )
            print(f"[init] admin created (username={user}, must_change_password={force_change})")
        else:
            print("[init] admin exists, skip bootstrap")
        ts = now_ms()
        for cid, name, path in ((1, "演示西门", "rtsp://mock_onvif:8554/stream1"),
                                (2, "演示东门", "rtsp://mock_onvif:8554/stream2")):
            exists = con.execute("SELECT 1 FROM channels WHERE id=?", (cid,)).fetchone()
            if exists:
                con.execute(
                    "UPDATE channels SET main_stream_url=?, sub_stream_url=?, status='online' WHERE id=?",
                    (path, path, cid),
                )
            else:
                con.execute(
                    "INSERT INTO channels(id,name,group_name,protocol,ip,port,main_stream_url,"
                    "sub_stream_url,enabled,status,created_at,updated_at) "
                    "VALUES (?,?,'一楼','ONVIF','127.0.0.1',8554,?,?,1,'online',?,?)",
                    (cid, name, path, path, ts, ts),
                )
        con.commit()
    finally:
        con.close()
    print("[init] db ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
