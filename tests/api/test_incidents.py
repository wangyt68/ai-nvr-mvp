"""事件卡（Incident）：派生、证据卡、确认/驳回回写与权限。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import now_ms, transaction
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


def test_incident_sync_detail_feedback(client, env):
    headers, _, admin_id = setup_admin(client)
    seed_channels(env, 2)
    base = _day_ms("2026-12-26", 10)
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "m1"),
        (1, base + 30_000, "motion_detection", "critical", "pending", "m2"),
        (1, base + 90_000, "motion_detection", "warning", "pending", "m3"),
        (2, base + 5 * 60_000, "device_offline", "critical", "pending", "off1"),
    ])
    start, end = base - 60_000, base + 3600_000
    r = client.post("/api/incidents/refresh", headers=headers,
                    json={"start": start, "end": end, "window_min": 5})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["created"] == 2 and d["total"] == 2 and d["events_scanned"] == 4
    # 重复 refresh 幂等：只更新不新建
    r_again = client.post("/api/incidents/refresh", headers=headers,
                          json={"start": start, "end": end, "window_min": 5}).json()["data"]
    assert r_again["created"] == 0 and r_again["updated"] == 2

    lst = client.get("/api/incidents", headers=headers, params={"status": "open"})
    assert lst.status_code == 200
    items = lst.json()["data"]["items"]
    assert len(items) == 2
    motion = [x for x in items if x["type"] == "motion_detection"][0]
    assert motion["channel_name"] == "东门" and motion["event_count"] == 3
    assert motion["pending_count"] == 3
    assert 0.8 <= motion["confidence"] <= 0.99
    assert motion["advice"].startswith("高优先级：")
    assert motion["evidence"]["recording_count"] >= 1  # 来自 mock media 片段

    detail = client.get(f"/api/incidents/{motion['id']}", headers=headers)
    assert detail.status_code == 200, detail.text
    dd = detail.json()["data"]
    assert len(dd["evidence_detail"]["events"]) == 3
    assert dd["evidence_detail"]["confidence_reason"].startswith("基线 0.8")
    assert dd["evidence_detail"]["recordings"]

    # 确认 → 回写 events.ack_status=acknowledged
    fb = client.post(f"/api/incidents/{motion['id']}/feedback", headers=headers,
                     json={"action": "confirm", "note": "已核实为人员经过"})
    assert fb.status_code == 200, fb.text
    fd = fb.json()["data"]
    assert fd["status"] == "confirmed"
    assert fd["feedback_result"]["events_updated"] == 3
    assert fd["feedback_result"]["ack_status"] == "acknowledged"
    assert fd["confirmed_by"] == admin_id
    with transaction(env["db"]) as con:
        rows = con.execute(
            "SELECT ack_status, acked_by FROM events WHERE description IN ('m1','m2','m3')"
        ).fetchall()
    assert all(r["ack_status"] == "acknowledged" and r["acked_by"] == admin_id for r in rows)

    # 重复处理拒绝
    again = client.post(f"/api/incidents/{motion['id']}/feedback", headers=headers,
                        json={"action": "reject"})
    assert again.status_code == 400
    # 驳回另一张卡 → ignored
    other = [x for x in items if x["type"] == "device_offline"][0]
    rej = client.post(f"/api/incidents/{other['id']}/feedback", headers=headers,
                      json={"action": "reject", "note": "误报"}).json()["data"]
    assert rej["status"] == "rejected" and rej["feedback_result"]["ack_status"] == "ignored"

    with transaction(env["db"]) as con:
        audit = con.execute(
            "SELECT action, risk_level FROM audit_logs WHERE action='incident.feedback'"
        ).fetchall()
    assert len(audit) == 2 and all(x["risk_level"] == "low" for x in audit)


def test_incident_scope_and_validation(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = _day_ms("2026-12-26", 10)
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "a"),
        (2, base, "motion_detection", "warning", "pending", "b"),
    ])
    r = client.post("/api/incidents/refresh", headers=headers,
                    json={"start": base - 1000, "end": base + 600_000})
    assert r.status_code == 200 and r.json()["data"]["created"] == 2

    create_user_with_grants(env, username="op_i", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_i", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    # 列表仅见通道 1 的事件卡
    lst = client.get("/api/incidents", headers=h_op).json()["data"]["items"]
    assert [x["channel_id"] for x in lst] == [1]
    # 显式越权通道 → 403
    assert client.get("/api/incidents", headers=h_op,
                      params={"channel_ids": "2"}).status_code == 403
    admin_items = client.get("/api/incidents", headers=headers).json()["data"]["items"]
    other_id = [x for x in admin_items if x["channel_id"] == 2][0]["id"]
    forbid = client.get(f"/api/incidents/{other_id}", headers=h_op)
    assert forbid.status_code == 403
    forbid_fb = client.post(f"/api/incidents/{other_id}/feedback", headers=h_op,
                            json={"action": "confirm"})
    assert forbid_fb.status_code == 403

    bad = client.post("/api/incidents/refresh", headers=headers,
                      json={"start": base, "end": base - 1})
    assert bad.status_code == 400
    bad_fb = client.post(f"/api/incidents/{lst[0]['id']}/feedback", headers=h_op,
                         json={"action": "whatever"})
    assert bad_fb.status_code == 400
