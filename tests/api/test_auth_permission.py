"""认证/JWT/失败锁定、RBAC+通道数据范围越权拦截自测。"""
from __future__ import annotations

import pytest

from tests.api.conftest import (
    auth_headers, bootstrap_admin, change_initial_password, create_user_with_grants,
    login, seed_channels, setup_admin,
)


def test_login_jwt_failed_lock_and_session_revoke(client):
    bootstrap_admin(client)
    # 连续 5 次密码错误 → 账号锁定
    for i in range(5):
        r = client.post("/api/auth/login", json={"username": "admin", "password": "Wrong@123"})
        if i < 4:
            assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"
        else:
            assert r.status_code == 423 and r.json()["code"] == "ACCOUNT_LOCKED"
    # 清锁（模拟 5 分钟过后）以便继续验证后续闭环
    from nvr_api.common import transaction
    with transaction() as con:
        con.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE username='admin'")

    tokens = login(client)
    headers = auth_headers(tokens["access_token"])
    # 首登强制改密：其他接口被拦截（/me 与改密路径本身放行）
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    r = client.get("/api/channels", headers=headers)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    change_initial_password(client, tokens["access_token"])
    tokens = login(client, password="Admin@5678")
    headers = auth_headers(tokens["access_token"])

    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["data"]["role"] == "admin"
    assert "admin" in me.json()["data"]["capabilities"]

    # refresh 滑动续期
    ref = client.post("/api/auth/refresh", headers=headers, json={"refresh_token": tokens["refresh_token"]})
    assert ref.status_code == 200 and ref.json()["data"]["access_token"]
    headers = auth_headers(ref.json()["data"]["access_token"])

    # logout 吊销服务端会话
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    r = client.get("/api/auth/me", headers=headers)
    assert r.status_code == 401 and r.json()["code"] == "SESSION_EXPIRED"


def test_rbac_and_channel_data_scope_enforcement(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)

    # 访客仅被授权 1 号通道的 preview
    create_user_with_grants(env, username="guest1", role="guest",
                            grants={1: (1, 0, 0, 0)})
    guest_tokens = login(client, "guest1", "User@1234")
    gh = auth_headers(guest_tokens["access_token"])

    r = client.get("/api/channels", headers=gh)
    assert r.status_code == 200
    assert [c["id"] for c in r.json()["data"]["channels"]] == [1]

    # 越权读取 2 号通道详情
    r = client.get("/api/channels/2", headers=gh)
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"

    # 访客尝试配置类工具（即使目标通道是 1 号）
    r = client.post("/api/agent/tools/invoke", headers=gh,
                    json={"tool": "channel.rename", "params": {"channel_id": 1, "new_name": "改名"}},
                    params={})
    assert r.status_code == 400  # 缺少 Idempotency-Key
    r = client.post("/api/agent/tools/invoke", headers={**gh, "Idempotency-Key": "k-guest-rename"},
                    json={"tool": "channel.rename", "params": {"channel_id": 1, "new_name": "改名"}})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"

    # 操作员具备 config 能力但仅授权 1 号通道，尝试操作 2 号通道应被拒
    create_user_with_grants(env, username="op1", role="operator",
                            grants={1: (1, 1, 1, 0)})
    op_tokens = login(client, "op1", "User@1234")
    oh = auth_headers(op_tokens["access_token"])
    r = client.post("/api/agent/tools/invoke", headers={**oh, "Idempotency-Key": "k-op-ch2"},
                    json={"tool": "channel.rename", "params": {"channel_id": 2, "new_name": "越权改名"}})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"

    # 越权尝试被记入审计
    logs = client.get("/api/audit-logs", headers=headers, params={"action": "channel.rename"})
    assert logs.status_code == 200
    assert any(x["result"] == "blocked" for x in logs.json()["data"]["items"])


def test_unauthenticated_and_unified_envelope(client):
    r = client.get("/api/channels")
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"
    for key in ("code", "status", "message", "request_id", "ts"):
        assert key in r.json()

    h, _, _ = setup_admin(client)
    r = client.get("/api/not-exists", headers=h)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"
    assert "request_id" in r.json()

    r = client.post("/api/preview/url", headers=h, json={})
    assert r.status_code in (400, 422)
    assert r.json()["code"] == "INVALID_PARAM"
