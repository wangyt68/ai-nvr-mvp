"""读侧语义检索（GET /api/search）与智能片段导出（POST /api/records/smart-export）。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import transaction, now_ms
from nvr_api.insights import service as insights_svc
from nvr_api.search import service as search_svc
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _day_ms(date: str, hour: int = 0) -> int:
    dt = datetime.strptime(date, "%Y-%m-%d").replace(hour=hour).astimezone()
    return int(dt.timestamp() * 1000)


def _seed_events(env, rows):
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, ets, etype, sev, ack, desc in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, ets, etype, sev, ack, desc, ts, ts),
            )


def test_search_parse_natural_language():
    now = _day_ms("2026-12-27", 12) + 30 * 60000
    tr = search_svc.resolve_time_range("昨天有人闯入", now)
    assert tr is not None
    assert tr[2] == "昨天"
    assert tr[0] == _day_ms("2026-12-26", 0)
    assert tr[1] == _day_ms("2026-12-27", 0)
    rng = search_svc.resolve_time_range("最近 3 小时掉了什么", now)
    assert rng is not None and rng[2] == "最近 3 小时"
    assert rng[1] - rng[0] == 3 * 3600 * 1000
    assert search_svc.detect_event_types("昨天有人闯入") == ["motion_detection"]
    assert search_svc.detect_event_types("摄像头黑屏了") == ["video_loss"]
    assert search_svc.wants_recording("查一下昨天的录像回放") is True
    kws = search_svc.extract_keywords("昨天西门有人闯入")
    assert "西门" in kws and "闯入" not in kws  # 类型同义词走专门通道，不混入普通关键词
    assert search_svc.resolve_time_range("现在几路在线") is None


def test_search_events_by_channel_type_and_keywords(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    base = _day_ms("2026-12-26", 9)
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "东门检测到人员徘徊"),
        (2, base + 60_000, "motion_detection", "critical", "pending", "西门检测到人员翻越"),
        (2, base + 120_000, "video_loss", "warning", "acknowledged", "西门画面丢失"),
        (3, base + 180_000, "disk_error", "critical", "pending", "仓库磁盘异常"),
    ])
    r = client.get("/api/search", headers=headers, params={
        "q": "西门 移动侦测", "start": base - 3600_000, "end": base + 3600_000})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["parsed"]["event_types"] == ["motion_detection"]
    assert [c["id"] for c in d["parsed"]["channels"]] == [2]
    assert d["total"] == 1 and d["items"][0]["kind"] == "event"
    assert d["items"][0]["channel_name"] == "西门"
    assert d["items"][0]["type"] == "motion_detection"
    assert "检索到 1 条结果" in d["summary_text"]

    # 关键词检索（未指定类型）命中描述
    r2 = client.get("/api/search", headers=headers, params={
        "q": "翻越", "start": base - 3600_000, "end": base + 3600_000,
        "kinds": "event"})
    assert r2.status_code == 200, r2.text
    d2 = r2.json()["data"]
    assert d2["total"] == 1 and d2["items"][0]["channel_id"] == 2
    assert "翻越" in d2["items"][0]["description"]

    # 指定通道无结果时返回空
    r3 = client.get("/api/search", headers=headers, params={
        "q": "磁盘异常", "start": base, "end": base + 230_000, "channel_ids": "1"})
    assert r3.status_code == 200 and r3.json()["data"]["total"] == 0


def test_search_recordings_and_permissions(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    r = client.get("/api/search", headers=headers, params={
        "q": "东门 录像", "start": 1700000000000, "end": 1700003600000,
        "kinds": "recording"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["counts"]["recording"] >= 1
    rec = [x for x in d["items"] if x["kind"] == "recording"][0]
    assert rec["channel_id"] == 1 and rec["duration_sec"] == 3600.0
    assert rec["channel_name"] == "东门"

    # 越权通道号 → 403
    create_user_with_grants(env, username="op_s", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_s", password="User@1234")
    h_op = auth_headers(tok["access_token"])
    bad = client.get("/api/search", headers=h_op, params={
        "q": "事件", "start": 1700000000000, "end": 1700003600000, "channel_ids": "2"})
    assert bad.status_code == 403
    ok_r = client.get("/api/search", headers=h_op, params={
        "q": "事件", "start": 1700000000000, "end": 1700003600000})
    assert ok_r.status_code == 200 and ok_r.json()["data"]["total"] == 0


def test_smart_export_plan_merge_rbac_and_audit(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = 1_700_000_000_000
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "e1"),
        (1, base + 60_000, "motion_detection", "warning", "pending", "e2"),
        (2, base + 300_000, "video_loss", "warning", "pending", "e3"),
    ])
    start, end = base - 10_000, base + 600_000

    # 默认前后拓：两个事件间隔 60s，gap=5s 不合并 → 2 段；gap=60s 合并为 1 段
    r = client.post("/api/records/smart-export", headers=headers, json={
        "start": start, "end": end, "channel_ids": [1], "pre_sec": 5, "post_sec": 10})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["events_matched"] == 2 and d["total"] == 2
    assert all(x["channel_id"] == 1 for x in d["items"])
    assert all("download=1" in x["download_url"] and "/internal/playback/1" in x["download_url"]
               for x in d["items"])

    r2 = client.post("/api/records/smart-export", headers=headers, json={
        "start": start, "end": end, "channel_ids": [1],
        "pre_sec": 5, "post_sec": 10, "merge_gap_sec": 60})
    d2 = r2.json()["data"]
    assert d2["total"] == 1 and len(d2["items"][0]["event_ids"]) == 2
    seg = d2["items"][0]
    assert seg["start"] == base - 5000 and seg["end"] == base + 70_000
    assert seg["duration_sec"] == 75.0

    # 语义过滤 q="视频丢失" 只导出 channel2 的 video_loss
    r3 = client.post("/api/records/smart-export", headers=headers, json={
        "q": "视频丢失", "start": start, "end": end, "pre_sec": 0, "post_sec": 0})
    d3 = r3.json()["data"]
    assert d3["events_matched"] == 1 and d3["items"][0]["channel_id"] == 2

    # 审计落库
    with transaction(env["db"]) as con:
        row = con.execute(
            "SELECT action, risk_level FROM audit_logs WHERE action='record.smart_export' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and row["risk_level"] == "medium"

    # 操作员无 export 能力 → 403
    create_user_with_grants(env, username="op_x", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_x", password="User@1234")
    forbid = client.post("/api/records/smart-export",
                         headers=auth_headers(tok["access_token"]),
                         json={"start": start, "end": end})
    assert forbid.status_code == 403

    # 参数校验
    bad = client.post("/api/records/smart-export", headers=headers, json={
        "start": start, "end": start + 8 * 86400 * 1000})
    assert bad.status_code == 400
    bad2 = client.post("/api/records/smart-export", headers=headers, json={
        "start": end, "end": start})
    assert bad2.status_code == 400
