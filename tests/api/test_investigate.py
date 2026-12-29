"""只读调查 Agent（POST /api/agent/investigate + Case 查询/状态）。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import now_ms, transaction
from nvr_api.tool_gateway.gateway import QUERY_TOOL_NAMES
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _day_ms(date: str, hour: int = 0) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(hour=hour).astimezone().timestamp() * 1000)


def _seed_events(env, rows):
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, ets, etype, sev, ack, desc in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, ets, etype, sev, ack, desc, ts, ts),
            )


def test_investigate_readonly_case_and_evidence(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "东门人员经过"),
        (1, base + 60_000, "motion_detection", "critical", "pending", "东门人员翻越"),
        (1, base + 120_000, "video_loss", "warning", "acknowledged", "画面丢失"),
        (2, base + 180_000, "motion_detection", "warning", "pending", "西门人员经过"),
    ])
    start, end = base - 60_000, base + 3600_000
    with transaction(env["db"]) as con:
        before_rules = con.execute("SELECT * FROM event_rules ORDER BY channel_id").fetchall()
        before_plans = con.execute("SELECT * FROM record_plans ORDER BY channel_id").fetchall()

    r = client.post("/api/agent/investigate", headers=headers, json={
        "question": "东门近 1 小时有几次移动侦测？", "start": start, "end": end})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["case_no"].startswith("case_") and d["read_only"] is True
    assert d["status"] == "open"
    assert d["channel_scope"] == [1]
    tools = [s["tool"] for s in d["steps"]]
    assert tools[0] == "device.status" and "event.query" in tools
    assert all(t in QUERY_TOOL_NAMES for t in tools)
    ev_step = [s for s in d["steps"] if s["tool"] == "event.query"][0]
    assert ev_step["params"]["type"] == "motion_detection"
    assert ev_step["ok"] is True and ev_step["row_count"] == 2
    assert d["findings"]["events"]["total"] == 2
    assert d["findings"]["events"]["critical"] == 1
    assert d["findings"]["events"]["pending"] == 2
    assert d["findings"]["channels"]["total"] == 1
    assert len(d["evidence"]["events"]) == 2
    assert "相关事件 2 条" in d["conclusion"]
    assert "高优先级" in d["conclusion"]

    # 只读：规则与策略表没有任何变更
    with transaction(env["db"]) as con:
        after_rules = con.execute("SELECT * FROM event_rules ORDER BY channel_id").fetchall()
        after_plans = con.execute("SELECT * FROM record_plans ORDER BY channel_id").fetchall()
        audits = con.execute(
            "SELECT action, actor_type FROM audit_logs WHERE action IN "
            "('agent.investigate','event.query','device.status') ORDER BY id").fetchall()
    assert [dict(x) for x in before_rules] == [dict(x) for x in after_rules]
    assert [dict(x) for x in before_plans] == [dict(x) for x in after_plans]
    actions = [a["action"] for a in audits]
    assert "agent.investigate" in actions and "event.query" in actions
    assert all(a["actor_type"] in ("human", "ai") for a in audits)

    # Case 查询（本人/管理员）与详情
    cases = client.get("/api/agent/cases", headers=headers)
    assert cases.status_code == 200 and cases.json()["data"]["total"] == 1
    detail = client.get(f"/api/agent/cases/{d['case_no']}", headers=headers)
    assert detail.status_code == 200
    dd = detail.json()["data"]
    assert len(dd["steps"]) == len(d["steps"]) and dd["findings"]["events"]["total"] == 2

    # 关闭 Case
    st = client.post(f"/api/agent/cases/{d['case_no']}/status", headers=headers,
                     json={"action": "close"})
    assert st.status_code == 200 and st.json()["data"]["status"] == "closed"


def test_investigate_storage_and_recordings_question(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    start, end = base - 60_000, base + 3600_000
    r = client.post("/api/agent/investigate", headers=headers, json={
        "question": "存储还能录多久？西门录像还有吗？", "start": start, "end": end,
        "channel_ids": [2]})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    tools = [s["tool"] for s in d["steps"]]
    assert "storage.status" in tools
    assert "record.query" in tools
    assert d["findings"]["storage"]["free_gb"] == 600
    assert d["findings"]["recordings"]["segments"] >= 1
    assert "存储剩余 600" in d["conclusion"]


def test_investigate_rbac_and_validation(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    create_user_with_grants(env, username="op_inv", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_inv", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    base = 1_700_000_000_000

    # 显式越权通道 → 403
    forbid = client.post("/api/agent/investigate", headers=h_op, json={
        "question": "西门事件", "start": base, "end": base + 3600_000,
        "channel_ids": [2]})
    assert forbid.status_code == 403

    # 操作员仅能看自己通道（问题提到未授权通道时自动落回自身范围）
    ok_r = client.post("/api/agent/investigate", headers=h_op, json={
        "question": "近 1 小时有几次移动侦测", "start": base, "end": base + 3600_000})
    assert ok_r.status_code == 200, ok_r.text
    d = ok_r.json()["data"]
    assert d["channel_scope"] == [1]
    ev_step = [s for s in d["steps"] if s["tool"] == "event.query"][0]
    assert ev_step["params"]["channel_ids"] == [1]

    # 操作员看不到管理员的 Case 详情
    admin_case = client.post("/api/agent/investigate", headers=headers, json={
        "question": "设备是否在线", "start": base, "end": base + 3600_000}).json()["data"]
    forbid_case = client.get(f"/api/agent/cases/{admin_case['case_no']}", headers=h_op)
    assert forbid_case.status_code == 403
    own_cases = client.get("/api/agent/cases", headers=h_op).json()["data"]["items"]
    assert all(c["actor_id"] == tok["user"]["id"] for c in own_cases)

    # 参数校验
    bad_q = client.post("/api/agent/investigate", headers=headers, json={"question": ""})
    assert bad_q.status_code == 400
    bad_range = client.post("/api/agent/investigate", headers=headers, json={
        "question": "查事件", "start": base, "end": base - 1})
    assert bad_range.status_code == 400
    too_long = client.post("/api/agent/investigate", headers=headers, json={
        "question": "查事件", "start": base, "end": base + 31 * 86400 * 1000})
    assert too_long.status_code == 400
    bad_status = client.post(f"/api/agent/cases/{admin_case['case_no']}/status",
                             headers=headers, json={"action": "nope"})
    assert bad_status.status_code == 400
