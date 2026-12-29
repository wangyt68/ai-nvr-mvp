"""11 工具白名单强校验、中风险快照+撤销、确认/失败即停、幂等、AI 最终裁决自测。"""
from __future__ import annotations

import pytest

from tests.api.conftest import (
    auth_headers, login, seed_channels, setup_admin,
)


def _invoke(client, headers, tool, params, key="k-test", extra=None):
    return client.post(
        "/api/agent/tools/invoke",
        headers={**headers, "Idempotency-Key": key, **(extra or {})},
        json={"tool": tool, "params": params},
    )


def test_tool_whitelist_and_schema_validation(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)

    # 非白名单工具 / 高危工具均被拦
    r = _invoke(client, headers, "os.system", {"cmd": "ls"}, "k-1")
    assert r.status_code == 403 and r.json()["code"] == "TOOL_NOT_ALLOWED"
    r = _invoke(client, headers, "storage.format", {}, "k-2")
    assert r.status_code == 403 and r.json()["code"] == "HIGH_RISK_BLOCKED"

    # Schema 强类型：负通道号 / extra 未知键 / 非法 layout
    r = _invoke(client, headers, "preview.open", {"channel_id": -1}, "k-3")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"
    r = _invoke(client, headers, "channel.list", {"filter": {"evil": "x"}}, "k-4")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"
    r = _invoke(client, headers, "preview.set_layout", {"layout": 5, "channel_ids": []}, "k-5")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"
    r = _invoke(client, headers, "event.query",
                {"time_range": {"start": 1700000000000, "end": 1700000000000}}, "k-6")
    assert r.status_code == 400 and r.json()["code"] == "INVALID_PARAM"

    # 白名单查询工具正常执行（含 media_daemon 转发）
    r = _invoke(client, headers, "channel.list", {}, "k-7")
    assert r.status_code == 200 and len(r.json()["data"]["channels"]) == 3
    r = _invoke(client, headers, "device.status", {}, "k-8")
    assert r.status_code == 200 and r.json()["data"]["online"] == 3
    r = _invoke(client, headers, "storage.status", {}, "k-9")
    assert r.status_code == 200 and r.json()["data"]["capacity_gb"] == 1000
    r = _invoke(client, headers, "record.query",
                {"channel_id": 1, "time_range": {"start": 1700000000000, "end": 1700003600000}}, "k-10")
    assert r.status_code == 200 and len(r.json()["data"]["segments"]) == 1
    r = _invoke(client, headers, "preview.open", {"channel_id": 1}, "k-11")
    assert r.status_code == 200 and "flv_url" in r.json()["data"]
    r = _invoke(client, headers, "playback.open",
                {"channel_id": 1, "time_range": {"start": 1700000000000, "end": 1700003600000}}, "k-12")
    assert r.status_code == 200 and "playback_url" in r.json()["data"]
    r = _invoke(client, headers, "preview.set_layout", {"layout": 4, "channel_ids": [1, 2]}, "k-13")
    assert r.status_code == 200 and len(r.json()["data"]["stream_urls"]) == 2

    # GET /api/agent/tools/schema 仅含 11 白名单工具
    schema = client.get("/api/agent/tools/schema", headers=headers)
    assert schema.status_code == 200 and schema.json()["data"]["count"] == 11
    assert "storage.format" not in [t["tool"] for t in schema.json()["data"]["tools"]]


def test_medium_snapshot_and_undo(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    r = _invoke(client, headers, "channel.rename",
                {"channel_id": 1, "new_name": "大门东侧"}, "k-rename")
    assert r.status_code == 200, r.text
    snap_id = r.json()["data"]["snapshot_id"]
    assert snap_id and r.json()["data"]["undo_available"] is True
    assert client.get("/api/channels/1", headers=headers).json()["data"]["name"] == "大门东侧"

    u = client.post("/api/agent/undo", headers=headers, json={"snapshot_id": snap_id})
    assert u.status_code == 200 and u.json()["status"] == "UNDONE"
    assert client.get("/api/channels/1", headers=headers).json()["data"]["name"] == "东门"

    # 二次撤销不可用
    u2 = client.post("/api/agent/undo", headers=headers, json={"snapshot_id": snap_id})
    assert u2.status_code == 409 and u2.json()["code"] == "UNDO_UNAVAILABLE"


def test_medium_batch_confirm_and_fail_fast(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    policy = {"type": "scheduled", "weekdays": [1, 2, 3], "time_ranges": [], "retention_days": 30}

    # 批量 >1 通道先确认
    r = _invoke(client, headers, "record.set_policy", {"channel_ids": [1, 2], "policy": policy},
                "k-batch")
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_REQUIRED"
    assert r.json()["status"] == "CONFIRM_REQUIRED"
    token = r.json()["data"]["confirm_token"]
    assert token

    # 取消零副作用
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": token, "action": "cancel"})
    assert c.status_code == 403 and c.json()["code"] == "HIGH_RISK_BLOCKED"
    assert c.json()["data"]["zero_side_effect"] is True

    # 重新发起并确认
    r = _invoke(client, headers, "record.set_policy", {"channel_ids": [1, 2], "policy": policy},
                "k-batch2")
    token = r.json()["data"]["confirm_token"]
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": token, "action": "confirm"})
    assert c.status_code == 200, c.text
    assert len(c.json()["data"]["results"]) == 2
    assert c.json()["data"]["snapshot_id"]

    # 失败即停：把 2 号通道置为离线，批量 3 路应在第 2 路停止
    from nvr_api.common import transaction
    with transaction(env["db"]) as con:
        con.execute("UPDATE channels SET status='offline' WHERE id=2")
    # 中风险批量 >1 通道仍需先确认（FR-15），确认后执行在第 2 路失败即停（FR-17）
    r = _invoke(client, headers, "event.set_rule",
                {"channel_ids": [1, 2, 3], "rule": {"enabled": True}}, "k-failfast")
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_REQUIRED"
    token = r.json()["data"]["confirm_token"]
    resp = client.post("/api/agent/confirm", headers=headers,
                       json={"confirm_token": token, "action": "confirm"})
    assert resp.status_code == 207 and resp.json()["code"] == "PARTIAL_FAILURE"
    assert resp.json()["status"] == "PARTIAL_SUCCESS"
    assert "已执行 1/3" in resp.json()["message"]
    data = resp.json()["data"]
    assert data["executed"] == 1 and data["total"] == 3
    assert data["snapshot_id"] and data["results"][0]["channel_id"] == 1
    receipts = data["receipts"]
    assert receipts[0]["result"] == "success"
    assert receipts[1]["result"] == "failed" and receipts[1]["code"] == "CHANNEL_OFFLINE"
    assert receipts[2]["result"] == "not_executed"
    # 已执行通道的配置可撤销（快照只覆盖成功项）
    u = client.post("/api/agent/undo", headers=headers,
                    json={"snapshot_id": data["snapshot_id"]})
    assert u.status_code == 200 and u.json()["data"]["restored_channels"] == [1]
    # 审计真实记录部分成功与未执行项（不得只记成功）
    logs = client.get("/api/audit-logs", headers=headers,
                      params={"action": "event.set_rule", "page_size": 50}).json()["data"]["items"]
    partial_logs = [x for x in logs if "partial_result" in x["params"]]
    assert partial_logs, "部分成功调用须有 result=failed 的审计记录"
    pinfo = partial_logs[0]["params"]["partial_result"]
    assert pinfo["applied_channels"] == [1] and pinfo["failed_channel_id"] == 2
    assert pinfo["not_executed_channels"] == [2]
    assert any(x["result"] == "success" and x["target"] == "channel:1" for x in logs)


def test_idempotency_key(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    r1 = _invoke(client, headers, "channel.list", {}, "k-idem")
    assert r1.status_code == 200
    r2 = _invoke(client, headers, "channel.list", {}, "k-idem")
    assert r2.status_code == 200 and r2.json()["data"] == r1.json()["data"]
    r3 = _invoke(client, headers, "channel.rename",
                 {"channel_id": 1, "new_name": "复用键"}, "k-idem")
    assert r3.status_code == 400 and r3.json()["code"] == "INVALID_PARAM"


def test_agent_chat_gateway_final_decision(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    # AI 试图降低风险并夹带高危工具，网关必须按静态注册表重判并拦截高危
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "格式化硬盘", "session_id": "sess-1", "mode": "execute"})
    assert r.status_code == 403 and r.json()["code"] == "HIGH_RISK_BLOCKED"
    assert r.json()["audited"] is True

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名", "session_id": "sess-2", "mode": "execute"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["actions"][0]["risk_level"] == "medium"
    assert client.get("/api/channels/1", headers=headers).json()["data"]["name"] == "新东门"

    # 审计 actor_type=ai（AI 发起的调用）
    logs = client.get("/api/audit-logs", headers=headers, params={"actor_type": "ai"})
    assert logs.status_code == 200 and logs.json()["data"]["total"] >= 2
