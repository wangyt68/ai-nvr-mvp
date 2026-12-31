"""agent-guard core tests: static risk, diff, approval, undo, hash chain and MCP proxy."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_guard.adapters.mock import MockAdapter
from agent_guard.audit import verify_triple_binding
from agent_guard.cli import main as cli_main
from agent_guard.diff import compute_diff, describe_changes, sha256_hex
from agent_guard.gateway import Gateway, GuardError
from agent_guard.mcp_proxy import McpGuardProxy
from agent_guard.registry import Registry
from agent_guard.storage import Storage

TOOLS_TOML = Path(__file__).resolve().parents[1] / "tools.toml"


@pytest.fixture
def gw(tmp_path):
    storage = Storage(tmp_path / "guard")
    registry = Registry.load(TOOLS_TOML)
    return Gateway(storage, registry, MockAdapter(), oob_pin="OUT-OF-BAND-42")


def test_registry_static_risk_and_strict_params(gw):
    assert gw.registry.get("feature_toggle.set").risk == "medium"
    assert gw.registry.get("file.delete").risk == "high"
    with pytest.raises(Exception):
        gw.registry.validate("feature_toggle.set", {"resource": "demo/feature_a", "enabled": True, "risk": "low"})
    with pytest.raises(GuardError) as e:
        gw.propose("storage.format", {"resource": "demo/feature_a"})
    assert e.value.code == "TOOL_NOT_ALLOWED"


def test_diff_and_proposal_signature(gw):
    p = gw.propose("feature_toggle.set", {"resource": "demo/feature_a", "enabled": True},
                   actor="ai", raw_utterance="打开 feature_a", parsed_intent={"tool": "feature_toggle.set"})
    assert p["risk"] == "medium"
    assert p["impact_diff"][0]["before"] is False and p["impact_diff"][0]["after"] is True
    assert "False → True" in p["impact_summary"]
    assert len(p["signature"]) == 64
    assert p["status"] == "pending"
    assert "不得进入 LLM 上下文" in p["human_confirm"]["notice"]


def test_medium_approval_execute_undo_triple_binding(gw):
    utterance = "打开 demo/feature_a"
    intent = {"tool": "feature_toggle.set", "params": {"resource": "demo/feature_a", "enabled": True}}
    p = gw.propose("feature_toggle.set", intent["params"], raw_utterance=utterance, parsed_intent=intent)
    tok = p["human_confirm"]["confirm_token"]

    with pytest.raises(GuardError) as e:
        gw.approve(p["proposal_id"], tok, confirm_phrase="我批准")
    assert e.value.code == "CONFIRM_PHRASE_MISMATCH"

    gw.approve(p["proposal_id"], tok, confirm_phrase="确认执行")
    rec = gw.storage.audit_records()[-1]
    full = gw.storage.get_proposal(p["proposal_id"])
    assert verify_triple_binding(
        rec, utterance=utterance,
        intent=intent,
        approved={"tool": full.tool, "params": full.params, "impact_digest": full.impact_digest},
    )
    ex = gw.execute(p["proposal_id"])
    assert ex["status"] == "executed" and ex["state"]["enabled"] is True
    un = gw.undo(ex["snapshot_id"])
    assert un["status"] == "UNDONE" and un["state"]["enabled"] is False
    assert gw.verify()["valid"] is True


def test_confirm_token_cannot_be_replayed(gw):
    p = gw.propose("feature_toggle.set", {"resource": "demo/feature_a", "enabled": True})
    tok = p["human_confirm"]["confirm_token"]
    gw.approve(p["proposal_id"], tok, confirm_phrase="确认执行")
    with pytest.raises(GuardError) as e:
        gw.approve(p["proposal_id"], tok, confirm_phrase="确认执行")
    assert e.value.code == "CONFIRM_INVALID"


def test_high_risk_requires_out_of_band_pin_and_pin_not_in_audit(gw):
    p = gw.propose("file.delete", {"resource": "demo/feature_b"})
    tok = p["human_confirm"]["confirm_token"]
    assert p["requires_oob"] is True and p["confirm_phrase_required"] is None
    with pytest.raises(GuardError) as e:
        gw.approve(p["proposal_id"], tok, confirm_phrase="确认执行", oob_pin="")
    assert e.value.code == "OOB_REQUIRED"
    p2 = gw.propose("file.delete", {"resource": "demo/feature_b"})
    gw.approve(p2["proposal_id"], p2["human_confirm"]["confirm_token"], oob_pin="OUT-OF-BAND-42")
    rec = gw.storage.audit_records()[-1]
    assert rec["oob_verified"] is True
    assert "OUT-OF-BAND-42" not in json.dumps(rec, ensure_ascii=False)


def test_state_unavailable_refuses_write(gw, tmp_path):
    class Blind:
        def read_state(self, resource):
            raise RuntimeError("device offline")
        def apply(self, tool, params):
            raise AssertionError("must never be called")
        def capabilities(self):
            return []
    gw.adapter = Blind()
    with pytest.raises(GuardError) as e:
        gw.propose("feature_toggle.set", {"resource": "demo/feature_a", "enabled": True})
    assert e.value.code == "STATE_UNAVAILABLE"
    assert gw.storage.audit_records()[-1]["result"] == "blocked"


def test_audit_chain_append_only_and_anchor_tamper_detection(gw):
    gw.propose("feature_toggle.set", {"resource": "demo/feature_a", "enabled": True})
    con = sqlite3.connect(gw.storage.db_path)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM audit_chain WHERE seq=1")
    con.close()
    assert gw.verify()["valid"] is True
    anchor = gw.chain.anchor_path
    lines = anchor.read_text(encoding="utf-8").splitlines()
    lines[0] = json.dumps({"seq": 1, "hash": "f" * 64})
    anchor.write_text("\n".join(lines) + "\n", encoding="utf-8")
    v = gw.verify()
    assert v["valid"] is False and any("anchor mismatch" in x for x in v["errors"])


def test_mcp_proxy_intercepts_tools_call_and_enriches_list(gw, tmp_path):
    server = tmp_path / "fake_mcp.py"
    server.write_text(
        "import sys,json\n"
        "for line in sys.stdin:\n"
        "  m=json.loads(line)\n"
        "  if m.get('method')=='tools/list':\n"
        "    sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':m['id'],"
        "'result':{'tools':[{'name':'feature_toggle.set','inputSchema':{}}]}})+'\\n');sys.stdout.flush()\n",
        encoding="utf-8",
    )
    proxy = McpGuardProxy(gw, [sys.executable, str(server)])
    try:
        assert proxy.proc.stdin and proxy.proc.stdout
        proxy.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
        proxy.proc.stdin.flush()
        resp = proxy.enrich_response(json.loads(proxy.proc.stdout.readline()), "tools/list")
        assert resp["result"]["tools"][0]["_agent_guard"]["approval_required"] is True
        reply = proxy.intercept_call({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "feature_toggle.set",
                       "arguments": {"resource": "demo/feature_a", "enabled": True}},
        })
        assert reply["result"]["isError"] is True
        assert "未执行" in reply["result"]["content"][0]["text"]
        assert gw.storage.get_proposal(reply["result"]["structuredContent"]["guard"]["proposal_id"])
    finally:
        proxy.proc.terminate()
        proxy.proc.wait()


def test_cli_demo_passes(tmp_path, capsys):
    rc = cli_main(["--guard-dir", str(tmp_path / "demo"), "demo"])
    out = capsys.readouterr().out
    assert rc == 0
    for marker in ("[1]", "[2]", "[3]", "[4]", "[5]", "[6]", "[7]", "valid=True"):
        assert marker in out


def test_local_service_enforces_token_host_and_origin(gw):
    from fastapi.testclient import TestClient
    from agent_guard.service import create_app

    client = TestClient(create_app(gw), base_url="http://127.0.0.1:8710")
    # 健康检查无需令牌
    assert client.get("/healthz").status_code == 200
    body = {"tool": "feature_toggle.set",
            "params": {"resource": "demo/feature_a", "enabled": True}}
    # 无令牌拒绝
    r = client.post("/propose", json=body)
    assert r.status_code == 401 and r.json()["code"] == "AUTH_REQUIRED"
    # 错误令牌拒绝
    r = client.post("/propose", headers={"X-Guard-Token": "wrong"}, json=body)
    assert r.status_code == 401
    # 正确令牌通过
    h = {"X-Guard-Token": gw.storage.service_token}
    r = client.post("/propose", headers=h, json=body)
    assert r.status_code == 200 and "proposal_id" in r.json()
    # 非本机 Host（DNS rebinding）被拒
    r = client.get("/tools/schema", headers={**h, "Host": "evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN_HOST"
    # 浏览器来源（Origin / Sec-Fetch-Site）被拒
    r = client.get("/tools/schema", headers={**h, "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN_ORIGIN"
    r = client.get("/tools/schema", headers={**h, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN_ORIGIN"
