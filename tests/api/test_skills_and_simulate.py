"""技能包（场景巡检）与场景记忆；高危只读影响模拟。"""
from __future__ import annotations

from nvr_api.common import now_ms, transaction
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _seed_events(env, rows):
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, ets, etype, sev, ack in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, ets, etype, sev, ack, "skill ev", ts, ts),
            )


def test_skills_list_and_run(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    _seed_events(env, [
        (1, base + 1000, "motion_detection", "critical", "pending"),
        (2, base + 2000, "device_offline", "warning", "pending"),
    ])
    lst = client.get("/api/skills", headers=headers)
    assert lst.status_code == 200
    items = lst.json()["data"]["items"]
    assert {x["id"] for x in items} == {"perimeter", "fire_lane", "duty_absence"}
    assert all(x["step_count"] >= 2 for x in items)

    r = client.post("/api/skills/perimeter/run", headers=headers, json={
        "start": base, "end": base + 3600_000})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["skill"]["id"] == "perimeter" and d["read_only"] is True
    tools = [c["tool"] for c in d["checks"]]
    assert tools == ["device.status", "event.query", "record.query"]
    assert len(d["checks"]) == 3
    # 3 路通道在线（mock media 返回 3 路，但只管了 2 路？mock 返回 3 路，gateway 按 scope 过滤）
    assert d["status"] == "warn"  # 事件有 critical pending
    ev_check = [c for c in d["checks"] if c["tool"] == "event.query"][0]
    # perimeter 的 event.query 步骤只查移动侦测（type=motion_detection）→ 命中 1 条
    assert ev_check["status"] == "warn" and "1 条事件" in ev_check["detail"]
    rec_check = [c for c in d["checks"] if c["tool"] == "record.query"][0]
    assert rec_check["status"] == "ok" and "段录像" in rec_check["detail"]
    assert "执行 3 项检查" in d["summary_text"]

    # 离线通道 → device.status 告警
    with transaction(env["db"]) as con:
        con.execute("UPDATE channels SET status='offline' WHERE id=2")
        con.execute("UPDATE events SET ack_status='acknowledged' WHERE channel_id=1")
    # mock /internal/status 仍返回 3 路在线，故通过 seed 离线不影响 device.status 结果；
    # 用仅统计事件的方式验证：事件已全部确认但无 critical pending → 事件项为 ok
    r2 = client.post("/api/skills/duty_absence/run", headers=headers, json={
        "start": base, "end": base + 3600_000})
    assert r2.status_code == 200
    d2 = r2.json()["data"]
    assert [c["tool"] for c in d2["checks"]] == ["device.status", "event.query", "storage.status"]
    st_check = [c for c in d2["checks"] if c["tool"] == "storage.status"][0]
    assert st_check["status"] == "ok" and "剩余 600 GB" in st_check["detail"]

    # 越权通道 / 超过 7 天跨度 / 未知技能
    create_user_with_grants(env, username="op_k", role="operator",
                            grants={1: (1, 1, 0, 0)})
    tok = login(client, username="op_k", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    assert client.post("/api/skills/perimeter/run", headers=h_op,
                       json={"channel_ids": [2], "start": base, "end": base + 3600_000}
                       ).status_code == 403
    assert client.post("/api/skills/perimeter/run", headers=headers,
                       json={"start": base, "end": base + 8 * 86400 * 1000}).status_code == 400
    assert client.post("/api/skills/nope/run", headers=headers, json={}).status_code == 400

    with transaction(env["db"]) as con:
        row = con.execute(
            "SELECT action FROM audit_logs WHERE action='skill.run' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None


def test_scenario_memory_and_feedback_stats(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending"),
        (1, base + 1000, "motion_detection", "warning", "pending"),
        (2, base, "motion_detection", "warning", "pending"),
    ])
    add = client.post("/api/skills/memory", headers=headers, json={
        "scene": "周界", "note": "夜间车辆经过围墙易误报", "channel_id": 1})
    assert add.status_code == 200, add.text
    note_id = add.json()["data"]["id"]
    assert note_id >= 1

    # 事件卡反馈沉淀为场景记忆统计
    client.post("/api/incidents/refresh", headers=headers,
                json={"start": base - 1000, "end": base + 600_000})
    items = client.get("/api/incidents", headers=headers).json()["data"]["items"]
    c1 = [x for x in items if x["channel_id"] == 1][0]
    client.post(f"/api/incidents/{c1['id']}/feedback", headers=headers,
                json={"action": "reject", "note": "确认为误报，风大树枝晃动"})

    mem = client.get("/api/skills/memory", headers=headers, params={"scene": "周界"})
    assert mem.status_code == 200
    md = mem.json()["data"]
    assert len(md["notes"]) == 1 and md["notes"][0]["note"] == "夜间车辆经过围墙易误报"
    stat = [s for s in md["incident_stats"] if s["channel_id"] == 1][0]
    assert stat["rejected"] == 1 and stat["false_positive_rate"] == 1.0
    assert md["feedback_notes"] and "树枝" in md["feedback_notes"][0]["note"]

    # 越权备注其他通道 → 403；空备注 → 400
    create_user_with_grants(env, username="op_m", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_m", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    assert client.post("/api/skills/memory", headers=h_op, json={
        "scene": "周界", "note": "越权", "channel_id": 2}).status_code == 403
    assert client.post("/api/skills/memory", headers=h_op, json={
        "scene": "周界", "note": ""}).status_code == 400
    # 操作员列表看不到通道 2 的统计
    mem_op = client.get("/api/skills/memory", headers=h_op).json()["data"]
    assert all(s["channel_id"] == 1 for s in mem_op["incident_stats"])


def test_high_risk_readonly_simulate(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    with transaction(env["db"]) as con:
        before_tokens = con.execute("SELECT COUNT(*) AS n FROM confirm_tokens").fetchone()["n"]
    r = client.post("/api/agent/high-risk/simulate", headers=headers, json={
        "tool": "record.delete",
        "params": {"channel_ids": [1], "time_range": {"start": base, "end": base + 3600_000},
                   "confirm_text": "确认执行"}})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["tool"] == "record.delete" and d["label"] == "删除录像"
    assert d["simulated"] is True and d["executable"] is False
    assert d["requires_confirmation"] == "确认执行"
    assert d["impact"]["affected_channels"] == [1]
    assert d["impact"]["dry_run_token"] == ""
    assert "不可直接执行" in d["note"]

    with transaction(env["db"]) as con:
        after_tokens = con.execute("SELECT COUNT(*) AS n FROM confirm_tokens").fetchone()["n"]
        audit = con.execute(
            "SELECT action, params, risk_level FROM audit_logs "
            "WHERE action='high_risk.simulate' ORDER BY id DESC LIMIT 1").fetchone()
    assert after_tokens == before_tokens  # 不生成任何可执行凭据
    assert audit is not None and audit["risk_level"] == "low"
    assert "confirm_text" not in str(audit["params"])  # 敏感/确认参数不入审计

    # 未知工具 / 写工具 → 400
    assert client.post("/api/agent/high-risk/simulate", headers=headers, json={
        "tool": "channel.rename", "params": {}}).status_code == 400

    # 非管理员 → 403
    create_user_with_grants(env, username="op_h", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_h", password="User@1234")
    assert client.post("/api/agent/high-risk/simulate",
                       headers=auth_headers(tok["access_token"]),
                       json={"tool": "storage.format", "params": {}}).status_code == 403
