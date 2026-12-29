"""只读 MCP 工具面：仅暴露查询工具；复用 RBAC 与审计；写工具/高危工具不可达。"""
from __future__ import annotations

from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _rpc(client, headers, method, params=None, rid=1, extra=None):
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    if extra:
        body.update(extra)
    return client.post("/mcp", headers=headers, json=body)


def test_mcp_initialize_and_tools_list_only_readonly(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    r = _rpc(client, headers, "initialize", {"protocolVersion": "2025-06-18"})
    assert r.status_code == 200, r.text
    init = r.json()["result"]
    assert init["serverInfo"]["name"] == "ai-nvr-readonly"
    assert init["protocolVersion"] == "2025-06-18"
    assert "tools" in init["capabilities"]

    n = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert n.status_code == 202

    t = _rpc(client, headers, "tools/list", {})
    tools = t.json()["result"]["tools"]
    names = {x["name"] for x in tools}
    assert names == {"channel.list", "device.status", "storage.status", "event.query", "record.query"}
    for x in tools:
        assert x["inputSchema"]["type"] == "object"
    for forbidden in ("channel.rename", "record.set_policy", "event.set_rule",
                      "storage.format", "record.delete", "record.set_all_off",
                      "system.factory_reset", "auth.change_password"):
        assert forbidden not in names


def test_mcp_tools_call_readonly_ok_and_audited(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    r = _rpc(client, headers, "tools/call", {"name": "channel.list", "arguments": {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["isError"] is False
    text = res["content"][0]["text"]
    assert "东门" in text and "西门" in text
    sc = res["structuredContent"]
    assert isinstance(sc, dict) and len(sc.get("channels") or []) == 3

    # 每次调用写审计
    logs = client.get("/api/audit-logs?action=mcp.channel.list", headers=headers).json()["data"]
    assert logs["total"] == 1
    p = logs["items"][0]["params"]
    assert p["tool"] == "channel.list" and p["arguments"] == {}

    # event.query 参数强校验：缺少 time_range → isError true（不执行）
    bad = _rpc(client, headers, "tools/call", {"name": "event.query", "arguments": {}})
    assert bad.status_code == 200
    res_bad = bad.json()["result"]
    assert res_bad["isError"] is True
    assert "INVALID_PARAM" in res_bad["content"][0]["text"]


def test_mcp_blocks_write_and_high_risk_tools(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    for name, args in (
        ("channel.rename", {"channel_id": 1, "new_name": "新名"}),
        ("record.set_policy", {"channel_ids": [1, 2], "policy": {"type": "event"}}),
        ("event.set_rule", {"channel_ids": [1], "rule": {"enabled": False}}),
        ("storage.format", {}),
    ):
        r = _rpc(client, headers, "tools/call", {"name": name, "arguments": args})
        assert r.status_code == 200
        body = r.json()
        assert "error" in body and body["error"]["code"] == -32601, body
        assert name in body["error"]["message"]
    chans = client.get("/api/channels", headers=headers).json()["data"]["channels"]
    assert chans[0]["name"] == "东门"
    plans = client.get("/api/record-plans", headers=headers).json()["data"]["plans"]
    assert all(p["policy_type"] == "continuous" for p in plans)


def test_mcp_enforces_rbac_channel_scope(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    create_user_with_grants(env, username="op_mcp", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_mcp", password="User@1234")
    oh = auth_headers(tok["access_token"])
    r = _rpc(client, oh, "tools/call", {"name": "channel.list", "arguments": {}})
    res = r.json()["result"]
    assert res["isError"] is False
    chans = res["structuredContent"]["channels"]
    assert [c["id"] for c in chans] == [1]
    # 查询未授权通道的事件 → 拒绝
    r2 = _rpc(client, oh, "tools/call", {"name": "event.query", "arguments": {
        "time_range": {"start": 0, "end": 1000}, "channel_ids": [2]}})
    res2 = r2.json()["result"]
    assert res2["isError"] is True and "FORBIDDEN" in res2["content"][0]["text"]


def test_mcp_requires_auth_and_valid_rpc(client, env):
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code in (401, 403)
    headers, _, _ = setup_admin(client)
    bad = client.post("/mcp", headers={**headers, "Content-Type": "application/json"}, content="not-json")
    assert bad.status_code == 200
    assert bad.json()["error"]["code"] == -32700
    unk = _rpc(client, headers, "foo/bar", {})
    assert unk.json()["error"]["code"] == -32601
