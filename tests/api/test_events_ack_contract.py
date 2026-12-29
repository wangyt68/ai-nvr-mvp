"""回归：PATCH /api/events/{id}/ack 的字段契约与审计落库。

浏览器实测载荷为 `{status: 'acknowledged'|'ignored'}`（frontend/src/api/config.ts eventsApi.ack），
后端原只解析 action/ack_status，导致 INVALID_PARAM 400；本文件覆盖三个别名字段、
非法值拦截与 event.ack 审计，防止旧前端/外部客户端再次踩坑。
"""
from __future__ import annotations

import json

import pytest

from nvr_api.common import read_conn, transaction
from shared.utils import now_ms
from tests.api.conftest import seed_channels, setup_admin


def _insert_event(db: str, channel_id: int = 1) -> int:
    ts = now_ms()
    with transaction(db) as con:
        cur = con.execute(
            "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,created_at,updated_at) "
            "VALUES (?,?,'motion_detection','warning','pending','东门检测到移动',?,?)",
            (channel_id, ts, ts, ts),
        )
        return int(cur.lastrowid)


def _ack_status(db: str, event_id: int) -> str:
    with read_conn(db) as con:
        return con.execute("SELECT ack_status FROM events WHERE id=?", (event_id,)).fetchone()["ack_status"]


def _ack_logs(db: str, event_id: int) -> list[dict]:
    with read_conn(db) as con:
        return [dict(r) for r in con.execute(
            "SELECT action,target,params,result,risk_level FROM audit_logs "
            "WHERE action='event.ack' AND target=? ORDER BY id", (f"event:{event_id}",),
        ).fetchall()]


def _patch(client, headers, event_id: int, payload: dict):
    # 与真实浏览器一致携带 Idempotency-Key（前端 genIdempotencyKey('event-ack')）
    return client.patch(
        f"/api/events/{event_id}/ack",
        headers={**headers, "Idempotency-Key": f"k-ack-{event_id}"},
        json=payload,
    )


@pytest.mark.parametrize("payload,expected", [
    ({"action": "acknowledged"}, "acknowledged"),
    ({"status": "ignored"}, "ignored"),                 # 本次浏览器实际载荷
    ({"ack_status": "acknowledged"}, "acknowledged"),
])
def test_ack_accepts_action_status_ack_status_and_writes_audit(client, env, payload, expected):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    event_id = _insert_event(env["db"])

    r = _patch(client, headers, event_id, payload)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["ack_status"] == expected
    assert _ack_status(env["db"], event_id) == expected

    logs = _ack_logs(env["db"], event_id)
    assert len(logs) == 1, logs
    assert logs[0]["result"] == "success" and logs[0]["risk_level"] == "low"
    assert json.loads(logs[0]["params"]) == {"action": expected}


@pytest.mark.parametrize("payload", [
    {"status": "pending"},       # 别名同样受枚举校验，不得放宽
    {"action": "deleted"},
    {"ack_status": ""},
    {},
])
def test_ack_rejects_invalid_action_and_keeps_event_pending(client, env, payload):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    event_id = _insert_event(env["db"])

    r = _patch(client, headers, event_id, payload)
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "INVALID_PARAM"
    assert _ack_status(env["db"], event_id) == "pending"
    assert _ack_logs(env["db"], event_id) == []


def test_ack_canonical_action_takes_precedence_over_status(client, env):
    """同时给出两个字段时以 canonical 的 action 优先，避免别名造成歧义。"""
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    event_id = _insert_event(env["db"])

    r = _patch(client, headers, event_id, {"action": "ignored", "status": "acknowledged"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["ack_status"] == "ignored"
    assert _ack_status(env["db"], event_id) == "ignored"
    assert json.loads(_ack_logs(env["db"], event_id)[0]["params"]) == {"action": "ignored"}
