"""读侧洞察：每日运行摘要（确定性模板）+ 事件聚合降噪。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import transaction, now_ms
from tests.api.conftest import seed_channels, setup_admin


def _day_start_ms(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").astimezone().timestamp() * 1000)


def _seed_events(env, rows: list[tuple[int, int, str, str, str]]) -> None:
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, t, typ, sev, ack in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, t, typ, sev, ack, f"{typ} event", ts, ts),
            )
        con.execute("UPDATE channels SET status='offline' WHERE id=2")


def test_daily_summary_template(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    date = "2026-12-26"
    base = _day_start_ms(date) + 8 * 3600 * 1000
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending"),
        (1, base + 60_000, "motion_detection", "warning", "acknowledged"),
        (2, base + 3_600_000, "device_offline", "critical", "pending"),
    ])
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "get_storage", lambda: {
        "capacity_gb": 1000, "free_gb": 100, "usable_record_hours": 500, "warning": False,
    })
    r = client.get(f"/api/insights/daily?date={date}", headers=headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    facts = data["facts"]
    assert facts["channels"] == {"total": 2, "online": 1, "offline": 1, "offline_names": ["西门"]}
    assert facts["events"]["total"] == 3
    assert facts["events"]["critical"] == 1 and facts["events"]["warning"] == 2
    assert facts["events"]["unacked"] == 2
    assert data["summary"]["mode"] == "template" and data["summary"]["status"] == "final"
    text = data["summary"]["text"]
    assert text.startswith("2026-12-26：共 2 路通道，1 路在线、1 路离线（「西门」）")
    assert "新增事件 3 条（严重 1、警告 2、提示 0）" in text
    assert "未处理 2 条" in text
    assert "存储剩余 100 GB（共 1000 GB）" in text and "约可录 500 小时" in text
    assert "无容量告警" in text
    assert len(text) <= 200


def test_daily_summary_no_events_and_storage_warning(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "get_storage", lambda: {
        "capacity_gb": 1000, "free_gb": 50, "usable_record_hours": 120, "warning": False,
    })
    d = client.get("/api/insights/daily?date=2026-12-20", headers=headers).json()["data"]
    text = d["summary"]["text"]
    assert "全部在线" in text and "未记录到事件" in text
    assert "存在容量告警" in text  # free/cap < 10% 自动判定告警
    bad = client.get("/api/insights/daily?date=2026-13-40", headers=headers)
    assert bad.status_code == 400


def test_alerts_aggregation_window_and_permissions(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    date = "2026-12-26"
    base = _day_start_ms(date) + 9 * 3600 * 1000
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending"),
        (1, base + 60_000, "motion_detection", "critical", "pending"),
        (1, base + 10 * 60_000, "motion_detection", "warning", "acknowledged"),
    ])
    start, end = _day_start_ms(date), _day_start_ms(date) + 86400_000
    r = client.get(f"/api/insights/alerts?start={start}&end={end}&window_min=5", headers=headers)
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["total_events"] == 3 and d["group_count"] == 2 and d["merged_events"] == 1
    assert d["noise_reduction"] == 0.333
    motion = [g for g in d["groups"] if g["type"] == "motion_detection"]
    merged = [g for g in motion if g["count"] == 2][0]
    assert merged["severity"] == "critical" and merged["pending_count"] == 2
    assert merged["channel_name"] == "东门" and merged["type_label"] == "移动侦测"
    assert "合并为 2 组" in d["summary_text"]
    # 窗口放大到 15 分钟 → 3 条合并为 1 组
    r2 = client.get(f"/api/insights/alerts?start={start}&end={end}&window_min=15", headers=headers)
    assert r2.json()["data"]["group_count"] == 1
    # 越权通道
    bad = client.get(f"/api/insights/alerts?start={start}&end={end}&channel_ids=99", headers=headers)
    assert bad.status_code == 403
    # 非法跨度
    assert client.get(f"/api/insights/alerts?start={end}&end={start}", headers=headers).status_code == 400
