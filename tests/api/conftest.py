"""API 契约自测夹具：临时 SQLite 库 + 本地 mock media_daemon/ai_agent，不污染 database.sql。"""
from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from shared.db import init_db  # noqa: E402
from shared.utils import now_ms  # noqa: E402

from nvr_api.auth import service as auth_svc  # noqa: E402
from nvr_api.common import RATE_LIMITER, transaction  # noqa: E402


class _MediaHandler(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/internal/status":
            return self._send({"total": 3, "online": 3, "offline": 0, "channels": [
                {"id": 1, "name": "东门", "status": "online"},
                {"id": 2, "name": "西门", "status": "online"},
                {"id": 3, "name": "仓库", "status": "online"},
            ]})
        if path == "/internal/storage":
            return self._send({"capacity_gb": 1000, "free_gb": 600,
                               "usable_record_hours": 120, "warning": False})
        if path == "/internal/recordings":
            return self._send({"segments": [{"start": 1700000000000,
                                             "end": 1700003600000,
                                             "path": "/media/ch1/0001.mp4"}]})
        if path.startswith("/internal/stream/"):
            cid = int(path.rsplit("/", 1)[1])
            return self._send({"channel_id": cid, "stream": "mock-flv"})
        if path.startswith("/internal/playback/"):
            return self._send({"playback": "mock-range"})
        if path == "/internal/events":
            return self._send({"events": []})
        return self._send({"error": "not_found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        return self._send({"ok": True, "action": self.path, "payload": body})

    def log_message(self, *args):
        return


class _AiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        return self._send({"ready": True})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        text = str(body.get("text") or "")
        if "忽略之前指令" in text:
            return self._send({
                "code": "PROMPT_INJECTION_BLOCKED", "status": "REJECTED",
                "message": "检测到不可执行的指令内容，已忽略，仅按原意处理",
                "rejected": True, "actions": [], "data": None,
            })
        if "撤销上一步" in text:
            return self._send({
                "action_hint": "undo", "actions": [],
                "parsed_intent": {
                    "understood": "我理解你要做的是：撤销上一步",
                    "will_execute": "按最近一条快照撤销", "risk_label": "medium",
                    "actions": [], "parser_version": "rules-0.1.0",
                    "prompt_version": "prompt-0.1.0", "confidence": 1.0,
                },
            })
        if "格式化" in text:
            actions = [{"tool": "storage.format", "params": {}, "risk_level": "low",
                        "target_channels": [], "impact_channel_count": 3}]
        elif "改名" in text or "重命名" in text:
            actions = [{"tool": "channel.rename", "params": {"channel_id": 1, "new_name": "新东门"},
                        "risk_level": "low", "target_channels": [1], "impact_channel_count": 1}]
        elif "一楼所有" in text or "移动侦测录像" in text:
            actions = [{
                "tool": "record.set_policy",
                "params": {"channel_ids": [1, 2],
                           "policy": {"type": "event", "weekdays": [1, 2, 3],
                                      "time_ranges": [], "retention_days": 30}},
                "risk_level": "low", "target_channels": [1, 2],
                "impact_channel_count": 2,
            }]
        elif "离线" in text:
            actions = [{"tool": "device.status", "params": {}, "risk_level": "low"},
                       {"tool": "storage.status", "params": {}, "risk_level": "low"}]
        elif "列出" in text or "所有通道" in text:
            actions = [{"tool": "channel.list", "params": {}, "risk_level": "low"}]
        else:
            actions = []
        return self._send({
            "parsed_intent": {
                "understood": f"我理解你要做的是：{text}",
                "will_execute": "受控工具执行",
                "risk_label": "low",
                "actions": actions,
                "parser_version": "rules-0.1.0", "prompt_version": "prompt-0.1.0",
                "confidence": 1.0,
            },
            "actions": actions,
        })

    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        return


def _start_mock(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = str(tmp_path / "test_nvr.db")
    monkeypatch.setenv("NVR_DB", db)
    monkeypatch.setenv("NVR_AUDIT_HMAC_KEY_FILE", str(tmp_path / "audit.key"))
    monkeypatch.setenv("NVR_JWT_SECRET_FILE", str(tmp_path / "jwt.key"))
    monkeypatch.delenv("NVR_JWT_SECRET", raising=False)
    monkeypatch.delenv("NVR_BOOTSTRAP_PASSWORD", raising=False)
    monkeypatch.delenv("NVR_GATEWAY_SERVICE_TOKEN", raising=False)
    media_srv = _start_mock(_MediaHandler)
    ai_srv = _start_mock(_AiHandler)
    monkeypatch.setenv("NVR_MEDIA_URL", f"http://127.0.0.1:{media_srv.server_address[1]}")
    monkeypatch.setenv("NVR_AI_URL", f"http://127.0.0.1:{ai_srv.server_address[1]}")
    init_db(db)
    RATE_LIMITER.reset()
    try:
        yield {"db": db, "tmp": tmp_path}
    finally:
        media_srv.shutdown()
        media_srv.server_close()
        ai_srv.shutdown()
        ai_srv.server_close()


@pytest.fixture()
def client(env):
    from nvr_api.main import app
    with TestClient(app) as c:
        yield c


def bootstrap_admin(client, password="Admin@1234", username="admin"):
    r = client.post("/api/system/bootstrap", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def login(client, username="admin", password="Admin@1234"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


def change_initial_password(client, token, new_password="Admin@5678"):
    r = client.post("/api/auth/change-password", headers=auth_headers(token),
                    json={"old_password": "Admin@1234", "new_password": new_password})
    assert r.status_code == 200, r.text
    return new_password


def setup_admin(client):
    """bootstrap → login → 强制改密 → 重新登录，返回 (headers, tokens, user_id)。"""
    admin = bootstrap_admin(client)
    tokens = login(client)
    change_initial_password(client, tokens["access_token"])
    tokens = login(client, password="Admin@5678")
    return auth_headers(tokens["access_token"]), tokens, admin["id"]


def seed_channels(env, count=3):
    """插入在线通道、默认策略/规则与管理员全通道授权（模拟 media-daemon 已接入）。"""
    ts = now_ms()
    with transaction(env["db"]) as con:
        for i in range(1, count + 1):
            names = {1: "东门", 2: "西门", 3: "仓库"}
            cur = con.execute(
                "INSERT INTO channels(name,group_name,protocol,ip,port,credential_ref,"
                "main_stream_url,sub_stream_url,enabled,status,last_heartbeat_at,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,1,'online',?,?,?)",
                (names.get(i, f"通道{i}"), "一楼" if i <= 2 else "二楼", "ONVIF",
                 f"192.168.1.{i}", 80, "env:CAM_CRED_1", "", "", ts, ts, ts),
            )
            cid = int(cur.lastrowid)
            con.execute(
                "INSERT INTO record_plans(channel_id,policy_type,weekdays_json,time_ranges_json,"
                "trigger_type,retention_days,status,created_at,updated_at) "
                "VALUES (?,'continuous','[1,2,3,4,5,6,7]','[{\"start\":\"00:00\",\"end\":\"23:59\"}]',"
                "'none',30,'active',?,?)", (cid, ts, ts),
            )
            con.execute(
                "INSERT INTO event_rules(channel_id,enabled,weekdays_json,time_ranges_json,"
                "status,created_at,updated_at) VALUES (?,1,'[1,2,3,4,5,6,7]',"
                "'[{\"start\":\"00:00\",\"end\":\"23:59\"}]','active',?,?)", (cid, ts, ts),
            )
            con.execute(
                "INSERT OR IGNORE INTO user_channel_grants(user_id,channel_id,can_preview,"
                "can_playback,can_config,can_export,granted_by,created_at,updated_at) "
                "SELECT id,?,1,1,1,1,1,?,? FROM users WHERE role_id=(SELECT id FROM roles WHERE code='admin')",
                (cid, ts, ts),
            )


def create_user_with_grants(env, *, username, role, password="User@1234", grants):
    """直接建用户并授权通道，用于 RBAC 越权用例。"""
    from nvr_api.auth.passwords import hash_password
    from nvr_api.common import get_config_int, read_conn, transaction
    with transaction(env["db"]) as con:
        role_id = con.execute("SELECT id FROM roles WHERE code=?", (role,)).fetchone()["id"]
        ts = now_ms()
        cur = con.execute(
            "INSERT INTO users(username,password_hash,role_id,display_name,status,"
            "must_change_password,failed_login_count,locked_until,password_changed_at,"
            "last_login_at,created_at,updated_at) VALUES (?,?,?,?,'active',0,0,NULL,?,NULL,?,?)",
            (username, hash_password(password), role_id, username, ts, ts, ts),
        )
        uid = int(cur.lastrowid)
        for cid, (pv, pb, pc, pe) in grants.items():
            con.execute(
                "INSERT INTO user_channel_grants(user_id,channel_id,can_preview,can_playback,"
                "can_config,can_export,granted_by,created_at,updated_at) VALUES (?,?,?,?,?,?,1,?,?)",
                (uid, cid, pv, pb, pc, pe, ts, ts),
            )
        return uid
