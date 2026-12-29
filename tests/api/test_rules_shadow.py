"""规则版本 / 影子回放 / 回滚。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import now_ms, transaction
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _local_ms(y: int, mo: int, d: int, h: int, mi: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi).astimezone().timestamp() * 1000)


def _seed_events(env, rows):
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, ets, etype in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,'warning','pending','ev',?,?)",
                (cid, ets, etype, ts, ts),
            )


CANDIDATE = {
    "enabled": True, "weekdays": [1, 2, 3, 4, 5],
    "time_ranges": [{"start": "08:00", "end": "18:00"}],
}


def test_rule_versions_shadow_and_rollback(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    # 2026-12-21 是周一，2026-12-26 是周六
    base = _local_ms(2026, 12, 21, 10, 0)
    _seed_events(env, [
        (1, base, "motion_detection"),               # 周一 10:00 → 候选命中
        (1, _local_ms(2026, 12, 21, 10, 5), "motion_detection"),  # 周一 10:05 → 候选命中
        (1, _local_ms(2026, 12, 21, 20, 0), "motion_detection"),  # 周一 20:00 → 候选不命中
        (1, _local_ms(2026, 12, 26, 10, 0), "motion_detection"),  # 周六 10:00 → 候选不命中
    ])
    start, end = _local_ms(2026, 12, 21, 0), _local_ms(2026, 12, 27, 0)

    # 首次访问生成基线版本
    v0 = client.get("/api/rules/event_rule/1/versions", headers=headers)
    assert v0.status_code == 200, v0.text
    vd = v0.json()["data"]
    assert vd["current_version"] == 1 and len(vd["items"]) == 1
    assert vd["items"][0]["source"] == "baseline"
    assert vd["items"][0]["snapshot"]["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert vd["items"][0]["snapshot"]["time_ranges"] == [{"start": "00:00", "end": "23:59"}]

    # 影子回放：当前规则（全天）命中 4，候选命中 2，减少 2，新增 0
    r = client.post("/api/rules/event_rule/1/shadow", headers=headers, json={
        "candidate": CANDIDATE, "start": start, "end": end, "note": "收窄到工作日白天"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["total_events"] == 4 and d["would_trigger"] == 2
    assert d["current_triggered"] == 4 and d["suppressed"] == 2
    assert d["delta_triggered"] == 0 and d["delta_suppressed"] == 2
    assert "4 条历史事件" in d["summary_text"] and d["kind_label"] == "布防规则"
    details = {x["event_id"]: x for x in d["details"]}
    assert sum(1 for x in details.values() if x["candidate_triggered"]) == 2

    runs = client.get("/api/rules/event_rule/1/shadow-runs", headers=headers).json()["data"]
    assert runs["total"] == 1 and runs["items"][0]["run_id"] == d["run_id"]

    with transaction(env["db"]) as con:
        row = con.execute(
            "SELECT action, result FROM audit_logs WHERE action='rule.shadow.run' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and row["result"] == "success"

    # 版本快照可直接作为候选（含 channel_id/status 等只读字段时自动剥离）
    r_snap = client.post("/api/rules/event_rule/1/shadow", headers=headers, json={
        "candidate": vd["items"][0]["snapshot"], "start": start, "end": end})
    assert r_snap.status_code == 200, r_snap.text
    assert r_snap.json()["data"]["would_trigger"] == 4

    # 非法候选（时间段格式错误）→ 400
    bad = client.post("/api/rules/event_rule/1/shadow", headers=headers, json={
        "candidate": {"enabled": True, "weekdays": [1], "time_ranges": [{"start": "8点", "end": "18:00"}]},
        "start": start, "end": end})
    assert bad.status_code == 400

    # 通过 GUI PUT 写入新规则 → 版本 +1，source=gui
    put = client.put("/api/event-rules/1", headers=headers, json={"rule": CANDIDATE})
    assert put.status_code == 200, put.text
    v1 = client.get("/api/rules/event_rule/1/versions", headers=headers).json()["data"]
    assert v1["current_version"] == 2 and v1["items"][0]["source"] == "gui"
    assert v1["items"][0]["snapshot"]["weekdays"] == [1, 2, 3, 4, 5]
    baseline_id = [it["id"] for it in v1["items"] if it["version"] == 1][0]

    # 回滚：确认文字错误 → 400
    rb_bad = client.post("/api/rules/event_rule/1/rollback", headers=headers,
                         json={"version_id": baseline_id, "confirm_text": "确认"})
    assert rb_bad.status_code == 400
    # 正确确认 → 恢复基线并产生 v3
    rb = client.post("/api/rules/event_rule/1/rollback", headers=headers,
                     json={"version_id": baseline_id, "confirm_text": "回滚", "note": "恢复全天布防"})
    assert rb.status_code == 200, rb.text
    rd = rb.json()["data"]
    assert rd["rolled_back_to"] == 1 and rd["new_version"] == 3
    assert rd["current"]["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert rd["current"]["time_ranges"] == [{"start": "00:00", "end": "23:59"}]
    assert rd["effective_sync"] in ("ok", "deferred")
    now_rule = client.get("/api/event-rules/1", headers=headers).json()["data"]
    assert now_rule["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    v2 = client.get("/api/rules/event_rule/1/versions", headers=headers).json()["data"]
    assert v2["current_version"] == 3 and v2["items"][0]["source"] == "rollback"

    with transaction(env["db"]) as con:
        row = con.execute(
            "SELECT action, risk_level FROM audit_logs WHERE action='rule.rollback' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and row["risk_level"] == "medium"


def test_record_plan_shadow_and_permissions(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    base = _local_ms(2026, 12, 21, 10, 0)
    _seed_events(env, [(1, base, "motion_detection"),
                       (1, _local_ms(2026, 12, 21, 22, 0), "motion_detection")])
    r = client.post("/api/rules/record_plan/1/shadow", headers=headers, json={
        "candidate": {"type": "scheduled", "weekdays": [1, 2, 3, 4, 5],
                      "time_ranges": [{"start": "08:00", "end": "18:00"}],
                      "retention_days": 30},
        "start": _local_ms(2026, 12, 21, 0), "end": _local_ms(2026, 12, 22, 0)})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["kind"] == "record_plan" and d["total_events"] == 2
    assert d["would_trigger"] == 1 and d["delta_suppressed"] == 1

    # 录像策略版本快照（policy_type 形式）也可直接作为候选
    vplan = client.get("/api/rules/record_plan/1/versions", headers=headers).json()["data"]
    snap = dict(vplan["items"][0]["snapshot"])
    snap["time_ranges"] = [{"start": "08:00", "end": "18:00"}]
    r_snap = client.post("/api/rules/record_plan/1/shadow", headers=headers, json={
        "candidate": snap, "start": _local_ms(2026, 12, 21, 0),
        "end": _local_ms(2026, 12, 22, 0)})
    assert r_snap.status_code == 200, r_snap.text
    assert r_snap.json()["data"]["would_trigger"] == 1

    # 越权：操作员未被授权通道配置 → 403
    create_user_with_grants(env, username="op_r", role="operator",
                            grants={1: (1, 1, 0, 0)})
    tok = login(client, username="op_r", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    assert client.get("/api/rules/event_rule/1/versions", headers=h_op).status_code == 403
    assert client.post("/api/rules/event_rule/1/shadow", headers=h_op, json={
        "candidate": CANDIDATE, "start": _local_ms(2026, 12, 21, 0),
        "end": _local_ms(2026, 12, 22, 0)}).status_code == 403

    # 非法 kind
    assert client.get("/api/rules/bad/1/versions", headers=headers).status_code == 400
    # 落后配置的版本回滚：不存在的 version_id → 404
    assert client.post("/api/rules/event_rule/1/rollback", headers=headers, json={
        "version_id": 9999, "confirm_text": "回滚"}).status_code == 404
