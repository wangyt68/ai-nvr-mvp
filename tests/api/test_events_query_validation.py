"""回归：事件查询参数校验（缺参 400 而非 500）、返回 {events,total} 与前端字段一致、keyword/sort 生效。"""
from __future__ import annotations

from nvr_api.common import transaction
from shared.utils import now_ms
from tests.api.conftest import seed_channels, setup_admin


def _insert_events(db: str, base_ts: int) -> None:
    ts = now_ms()
    with transaction(db) as con:
        con.execute(
            "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,created_at,updated_at) "
            "VALUES (1,?,'motion_detection','warning','pending','东门检测到移动',?,?)",
            (base_ts, ts, ts),
        )
        con.execute(
            "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,created_at,updated_at) "
            "VALUES (2,?,'video_loss','critical','pending','视频丢失',?,?)",
            (base_ts + 1000, ts, ts),
        )


def test_events_missing_time_range_returns_400(client, env):
    headers, _, _ = setup_admin(client)
    # /api/events 必填 start/end；缺参应走统一校验错误（E-01 形态），不得 500
    r = client.get("/api/events", headers=headers, params={"status": "pending", "page_size": 1})
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["code"] == "INVALID_PARAM" and body["status"] == "REJECTED"
    locs = [item["loc"] for item in (body.get("details") or [])]
    assert any("start" in loc for loc in locs) and any("end" in loc for loc in locs)


def test_events_list_keyword_sort_and_shape(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    end = now_ms() + 60_000
    start = end - 24 * 3600 * 1000
    _insert_events(env["db"], end - 3600_000)

    # 响应契约 {events,total,page,page_size}（与前端 EventsPage 消费字段一致）
    r = client.get("/api/events", headers=headers,
                   params={"start": start, "end": end, "page": 1, "page_size": 10})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert set(data) >= {"events", "total", "page", "page_size"}
    assert data["total"] == 2 and [e["type"] for e in data["events"]] == ["video_loss", "motion_detection"]

    # sort=asc → 按时间升序
    asc = client.get("/api/events", headers=headers,
                     params={"start": start, "end": end, "sort": "asc"}).json()["data"]
    assert [e["type"] for e in asc["events"]] == ["motion_detection", "video_loss"]

    # keyword 匹配通道名（西门=2 号通道）与事件详情
    by_channel = client.get("/api/events", headers=headers,
                            params={"start": start, "end": end, "keyword": "西门"}).json()["data"]
    assert by_channel["total"] == 1 and by_channel["events"][0]["channel_id"] == 2
    by_desc = client.get("/api/events", headers=headers,
                         params={"start": start, "end": end, "keyword": "移动"}).json()["data"]
    assert by_desc["total"] == 1 and by_desc["events"][0]["type"] == "motion_detection"
