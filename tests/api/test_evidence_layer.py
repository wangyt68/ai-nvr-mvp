"""P1 证据层：统一事件 Schema、GB28181 归一化、证据包哈希、6 工具与审计链。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript((ROOT / "sql" / "database.sql").read_text(encoding="utf-8"))
    c.execute("INSERT INTO channels(id,name,protocol,ip,port,main_stream_url,created_at,updated_at) "
              "VALUES (1,'西门','ONVIF','127.0.0.1',554,'rtsp://x/1',1,1)")
    c.execute("INSERT INTO channels(id,name,protocol,ip,port,main_stream_url,created_at,updated_at) "
              "VALUES (2,'东门','ONVIF','127.0.0.1',554,'rtsp://x/2',1,1)")
    c.commit()
    yield c
    c.close()


def test_new_tables_and_immutability_triggers(con):
    tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"device_channels", "events_v2", "evidence_packs"} <= tabs
    con.execute("INSERT INTO events_v2(channel_id,source_protocol,event_type,raw_payload_hash,"
                "start_ms,end_ms,created_at) VALUES (1,'gb28181','motion','h',1,2,1)")
    con.execute("INSERT INTO evidence_packs(pack_id,event_id,channel_id,window_start_ms,"
                "window_end_ms,chain_hash,created_at) VALUES ('p1',1,1,1,2,'h',1)")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM events_v2")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE evidence_packs SET chain_hash='x'")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE events_v2 SET raw_payload_hash='tampered' WHERE id=1")


def test_gb28181_minimal_normalization():
    from media_daemon.device_access.gb28181 import (
        normalize_catalog, normalize_notify, normalize_playback,
    )
    cat = normalize_catalog({"DeviceID": "34020000001320000001"})
    assert cat["source_protocol"] == "gb28181"
    assert cat["capabilities"]["can_write_config"] is False
    ev = normalize_notify(
        {"AlarmType": "121201", "AlarmID": "a1", "AlarmTime": 1700000000000},
        channel_id=1,
    )
    assert ev["event_type"] == "motion" and len(ev["raw_payload_hash"]) == 64
    pb = normalize_playback({"DeviceID": "34020000001320000001", "StartTime": 1, "EndTime": 2})
    assert pb["source_protocol"] == "gb28181" and pb["end_time"] == 2


def test_ingest_dedup_evidence_pack_and_tools(con):
    from nvr_api.evidence.service import EvidenceService
    from shared.utils import verify_audit_chain
    svc = EvidenceService(con, actor_id=1, allowed_channel_ids={1})

    svc.upsert_device_channel(1, {
        "source_protocol": "gb28181", "gb28181_code": "34020000001320000001",
        "capabilities": {"can_read_snapshot": True, "can_read_playback": True,
                         "can_write_config": False, "privacy_mask": False},
    })
    payload = {"AlarmType": "121201", "AlarmID": "a1", "AlarmTime": 1700000000000}
    eid = svc.ingest_event(raw_payload=payload, channel_id=1, source_protocol="gb28181",
                           source_event_id="a1", raw_type="121201", start_ms=1700000000000)
    eid2 = svc.ingest_event(raw_payload=payload, channel_id=1, source_protocol="gb28181",
                            source_event_id="a1", raw_type="121201", start_ms=1700000000000)
    assert eid == eid2
    assert svc.get_event(eid)["event_type"] == "motion"

    pack = svc.call_tool("get_evidence_pack", {"event_id": eid, "pre_ms": 5000, "post_ms": 5000})
    assert pack["status"] == "OK" and pack["readonly"] is True
    assert pack["data"]["time_range"] == {"start": 1699999995000, "end": 1700000005000}
    assert len(pack["data"]["chain_hash"]) == 64
    assert pack["data"]["facts"][0]["event_id"] == eid

    desc = svc.call_tool("describe_event", {"event_id": eid, "question": "发生了什么"})
    assert desc["data"]["mode"] == "template" and "移动侦测" in desc["data"]["summary"]

    cams = svc.call_tool("list_cameras", {})
    assert [i["channel_id"] for i in cams["data"]["items"]] == [1]

    found = svc.call_tool("search_events", {"query": "有人", "limit": 10})
    assert found["data"]["total"] == 1

    audit = svc.call_tool("audit_query", {})
    assert audit["data"]["total"] >= 6

    prop = svc.call_tool("propose_change", {"tool": "feature_toggle.set", "params": {"enabled": True}})
    assert prop["status"] == "OK" and prop["data"]["executable"] is False

    rows = con.execute("SELECT * FROM audit_logs ORDER BY id").fetchall()
    ok, count = verify_audit_chain(rows)
    assert ok and count == len(rows)


def test_channel_scope_and_strict_params(con):
    from nvr_api.evidence.service import EvidenceError, EvidenceService
    svc = EvidenceService(con, actor_id=1, allowed_channel_ids={1})
    with pytest.raises(EvidenceError) as e:
        svc.ingest_event(raw_payload={}, channel_id=2, source_protocol="gb28181", start_ms=1)
    assert e.value.code == "FORBIDDEN"
    with pytest.raises(Exception):
        svc.call_tool("list_cameras", {"unknown": 1})
    with pytest.raises(EvidenceError) as e2:
        svc.call_tool("storage.format", {})
    assert e2.value.code == "TOOL_NOT_ALLOWED"


def test_evidence_tool_registry_contract():
    from shared.schemas.evidence_tools import EVIDENCE_TOOL_REGISTRY, validate_evidence_tool
    assert len(EVIDENCE_TOOL_REGISTRY) == 6
    assert sum(1 for s in EVIDENCE_TOOL_REGISTRY.values() if s.readonly) == 5
    assert EVIDENCE_TOOL_REGISTRY["propose_change"].risk == "medium"
    assert validate_evidence_tool("get_evidence_pack", {"event_id": 1}).event_id == 1
