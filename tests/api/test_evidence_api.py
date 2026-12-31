"""回归：P1 证据层 REST 路由（/api/evidence/*）——权限、范围下推、幂等证据包与审计过滤。"""
from __future__ import annotations

from nvr_api.common import read_conn
from shared.utils import now_ms
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _ingest(client, headers, *, channel_id=1, event_id="evt-1", raw_type="121201",
            start_ms=1700000000000, payload=None):
    return client.post("/api/evidence/events/ingest", headers=headers, json={
        "channel_id": channel_id, "source_protocol": "gb28181",
        "source_event_id": event_id, "raw_type": raw_type,
        "start_ms": start_ms, "end_ms": start_ms + 1000,
        "raw_payload": payload or {"AlarmType": "121201", "AlarmID": event_id, "confidence": 0.9},
        "confidence": 0.9,
    })


def _catalog(client, headers, channel_id, protocol="gb28181"):
    return client.post(f"/api/evidence/channels/{channel_id}/catalog", headers=headers, json={
        "source_protocol": protocol, "gb28181_code": "34020000001320000001",
        "capabilities": {"can_read_snapshot": True, "can_write_config": False},
    })


def test_admin_ingest_search_pack_describe_and_audit_filters(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)

    r = _catalog(client, headers, 1)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["source_protocol"] == "gb28181"

    r1 = _ingest(client, headers, channel_id=1, event_id="evt-1")
    assert r1.status_code == 200, r1.text
    eid = r1.json()["data"]["event_id"]
    # 幂等重放：同事件不新增行
    r2 = _ingest(client, headers, channel_id=1, event_id="evt-1")
    assert r2.status_code == 200 and r2.json()["data"]["event_id"] == eid

    r = client.post("/api/evidence/events/search", headers=headers,
                    json={"query": "有人", "limit": 10})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["total"] == 1 and data["items"][0]["id"] == eid

    # 证据包：同窗口重复调用返回同一 pack，不重复插入
    p1 = client.get(f"/api/evidence/events/{eid}/pack", headers=headers,
                    params={"pre_ms": 5000, "post_ms": 5000})
    p2 = client.get(f"/api/evidence/events/{eid}/pack", headers=headers,
                    params={"pre_ms": 5000, "post_ms": 5000})
    assert p1.status_code == 200 and p2.status_code == 200, p1.text
    pack1, pack2 = p1.json()["data"], p2.json()["data"]
    assert pack1["pack_id"] == pack2["pack_id"]
    assert pack1["time_range"] == {"start": 1699999995000, "end": 1700000006000}
    assert len(pack1["chain_hash"]) == 64
    with read_conn(env["db"]) as con:
        assert con.execute("SELECT COUNT(*) FROM evidence_packs").fetchone()[0] == 1

    # describe_event 纯只读：不新建证据包、不改事件引用
    with read_conn(env["db"]) as con:
        packs_before = con.execute("SELECT COUNT(*) FROM evidence_packs").fetchone()[0]
        ref_before = con.execute(
            "SELECT evidence_pack_id FROM events_v2 WHERE id=?", (eid,)).fetchone()[0]
    d = client.post(f"/api/evidence/events/{eid}/describe", headers=headers,
                    json={"question": "发生了什么"})
    assert d.status_code == 200, d.text
    body = d.json()["data"]
    assert body["mode"] == "template" and "移动侦测" in body["summary"]
    assert body["facts_refs"] == [ref_before]
    with read_conn(env["db"]) as con:
        assert con.execute("SELECT COUNT(*) FROM evidence_packs").fetchone()[0] == packs_before
        assert con.execute(
            "SELECT evidence_pack_id FROM events_v2 WHERE id=?", (eid,)).fetchone()[0] == ref_before

    # 审计查询：time_range 与 event_id 过滤均生效
    r = client.get("/api/evidence/audit", headers=headers,
                   params={"start": now_ms() - 60000, "end": now_ms() + 60000})
    assert r.status_code == 200, r.text
    all_total = r.json()["data"]["total"]
    assert all_total >= 1
    r = client.get("/api/evidence/audit", headers=headers,
                   params={"start": 1, "end": 2})
    assert r.status_code == 200 and r.json()["data"]["total"] == 0
    r = client.get("/api/evidence/audit", headers=headers, params={"event_id": eid})
    assert r.status_code == 200, r.text
    items = r.json()["data"]["items"]
    assert len(items) >= 1 and all(it["action"].startswith("evidence.") for it in items)
    assert len(items) < all_total
    bad = client.get("/api/evidence/audit", headers=headers, params={"start": 10, "end": 1})
    assert bad.status_code == 400


def test_channel_scope_is_pushed_into_sql_and_admin_only_endpoints(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    assert _ingest(client, headers, channel_id=1, event_id="ch1").status_code == 200
    assert _ingest(client, headers, channel_id=2, event_id="ch2", start_ms=1700000005000).status_code == 200

    guest_uid = create_user_with_grants(
        env, username="viewer", role="guest", grants={1: (1, 0, 0, 0)})
    assert guest_uid > 0
    gtokens = login(client, username="viewer", password="User@1234")
    gheaders = auth_headers(gtokens["access_token"])

    cams = client.get("/api/evidence/cameras", headers=gheaders)
    assert cams.status_code == 200, cams.text
    assert [c["channel_id"] for c in cams.json()["data"]["items"]] == [1]

    found = client.post("/api/evidence/events/search", headers=gheaders, json={"limit": 50})
    assert found.status_code == 200, found.text
    assert [it["channel_id"] for it in found.json()["data"]["items"]] == [1]

    # 显式请求越权通道：SQL 交集为空 → 返回空结果而非泄露或 500
    out = client.post("/api/evidence/events/search", headers=gheaders,
                      json={"channel_ids": [2]})
    assert out.status_code == 200 and out.json()["data"]["total"] == 0

    # 通配制符不会扩大匹配范围
    wild = client.post("/api/evidence/events/search", headers=gheaders, json={"query": "%"})
    assert wild.status_code == 200 and wild.json()["data"]["total"] == 0

    # 访客不可入库、不可登记目录、不可查审计
    assert _ingest(client, gheaders, channel_id=1, event_id="x").status_code == 403
    assert _catalog(client, gheaders, 1).status_code == 403
    assert client.get("/api/evidence/audit", headers=gheaders).status_code == 403

    # 参数与存在性校验
    assert _ingest(client, headers, channel_id=999, event_id="bad").status_code in (400, 404)
    bad_proto = client.post("/api/evidence/events/ingest", headers=headers, json={
        "channel_id": 1, "source_protocol": "unknown", "start_ms": 1})
    assert bad_proto.status_code == 400
    assert client.get("/api/evidence/events/99999/pack", headers=headers).status_code in (400, 404)
