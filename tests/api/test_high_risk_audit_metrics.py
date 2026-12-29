"""高危三要素、审计哈希链防篡改、指标看板与降级自测。"""
from __future__ import annotations

import pytest

from shared.utils import verify_audit_chain

from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def test_high_risk_three_factor_gate(client, env):
    headers, tokens, admin_id = setup_admin(client)
    seed_channels(env, 2)
    # 非管理员直接拒绝
    create_user_with_grants(env, username="op_hr", role="operator",
                            grants={1: (1, 1, 1, 0)})
    op_h = auth_headers(login(client, "op_hr", "User@1234")["access_token"])
    r = client.post("/api/high-risk/storage.format/dry-run", headers=op_h, json={})
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN" and r.json()["audited"] is True

    # 管理员 dry-run 生成影响预览与 token
    dr = client.post("/api/high-risk/storage.format/dry-run", headers=headers, json={})
    assert dr.status_code == 200 and dr.json()["status"] == "DRY_RUN_REQUIRED"
    impact = dr.json()["data"]
    assert impact["affected_channels"] == [1, 2] and impact["dry_run_token"]

    # 缺确认文字 → HIGH_RISK_BLOCKED
    e1 = client.post("/api/high-risk/storage.format/execute", headers=headers,
                     json={"confirm_text": "随便", "dry_run_token": impact["dry_run_token"]})
    assert e1.status_code == 403 and e1.json()["code"] == "HIGH_RISK_BLOCKED"

    # 缺/错 dry-run token → DRY_RUN_REQUIRED
    e2 = client.post("/api/high-risk/storage.format/execute", headers=headers,
                     json={"confirm_text": "确认执行", "dry_run_token": "wrong_token"})
    assert e2.status_code == 409 and e2.json()["code"] == "DRY_RUN_REQUIRED"

    # 三要素齐全 → 执行成功并记审计
    e3 = client.post("/api/high-risk/storage.format/execute", headers=headers,
                     json={"confirm_text": "确认执行", "dry_run_token": impact["dry_run_token"]})
    assert e3.status_code == 200 and e3.json()["data"]["executed"] is True

    # 一次性 token 重放被拒
    e4 = client.post("/api/high-risk/storage.format/execute", headers=headers,
                     json={"confirm_text": "确认执行", "dry_run_token": impact["dry_run_token"]})
    assert e4.status_code == 409 and e4.json()["code"] == "DRY_RUN_REQUIRED"

    # 高危 auth.change_password 的明文密码不入审计
    dr = client.post("/api/high-risk/auth.change_password/dry-run", headers=headers, json={})
    tok = dr.json()["data"]["dry_run_token"]
    e5 = client.post("/api/high-risk/auth.change_password/execute", headers=headers,
                     json={"confirm_text": "确认执行", "dry_run_token": tok,
                           "old_password": "Admin@5678", "new_password": "Admin@9999"})
    assert e5.status_code == 200
    logs = client.get("/api/audit-logs", headers=headers, params={"action": "auth.change_password"})
    assert "Admin@9999" not in logs.text and "Admin@5678" not in logs.text


def test_audit_hash_chain_append_only_and_tamper_detection(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    client.post("/api/high-risk/record.set_all_off/dry-run", headers=headers, json={})

    v = client.post("/api/system/audit-verify", headers=headers)
    assert v.status_code == 200 and v.json()["data"]["valid"] is True

    # 只追加触发器：UPDATE / DELETE 均被数据库拒绝
    import sqlite3
    con = sqlite3.connect(env["db"])
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE audit_logs SET action='forged' WHERE id=1")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM audit_logs WHERE id=1")
    rows = con.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
    con.close()
    cols = [d[0] for d in sqlite3.connect(env["db"]).execute("SELECT * FROM audit_logs LIMIT 0").description]
    dict_rows = [dict(zip(cols, r)) for r in rows]
    assert verify_audit_chain(dict_rows) == (True, len(dict_rows))

    # 内存中篡改某条记录 → verify_audit_chain 立即侦测（模拟离库篡改/导出校验）
    tampered = [dict(r) for r in dict_rows]
    tampered[1]["action"] = "forged_action"
    ok, checked = verify_audit_chain(tampered)
    assert ok is False and checked <= 1


def test_metrics_dashboard(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    r = client.get("/api/metrics/dashboard", headers=headers)
    assert r.status_code == 200
    d = r.json()["data"]
    assert d["m2"]["high_risk_unauthorized_executions"] == 0
    assert d["audit"]["chain_valid"] is True
    assert "m1" in d and "undo_count" in d


def test_degradation_when_daemons_unavailable(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    monkeypatch.setenv("NVR_MEDIA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("NVR_AI_URL", "http://127.0.0.1:1")

    # media_daemon 不可达 → 明确 TOOL_TIMEOUT，不崩服务
    r = client.get("/api/storage/status", headers=headers)
    assert r.status_code == 504 and r.json()["code"] == "TOOL_TIMEOUT"
    # 传统 GUI（通道列表）不受影响
    assert client.get("/api/channels", headers=headers).status_code == 200
    # ai_agent 不可达 → AI_UNAVAILABLE (E-09)
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "现在有几路离线？", "session_id": "s-off"})
    assert r.status_code == 503 and r.json()["code"] == "AI_UNAVAILABLE"
    st = client.get("/api/agent/status", headers=headers)
    assert st.status_code == 200 and st.json()["data"]["available"] is False


def test_high_risk_execute_uses_dry_run_params(client, env):
    """回归：§8.4 只发 {confirm_text, dry_run_token} 时按 dry-run 预览的 params 执行。"""
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)

    # 1) dry-run 指定 channel_ids=[1] → execute 不带 params → 按 token 内 params 执行成功
    dr = client.post("/api/high-risk/record.delete/dry-run", headers=headers,
                     json={"params": {"channel_ids": [1]}})
    assert dr.status_code == 200
    impact = dr.json()["data"]
    assert impact["affected_channels"] == [1]
    token = impact["dry_run_token"]
    ex = client.post("/api/high-risk/record.delete/execute", headers=headers,
                     json={"confirm_text": "确认执行", "dry_run_token": token})
    assert ex.status_code == 200, ex.text
    assert ex.json()["data"]["executed"] is True
    # 令牌一次性：重放被拒
    replay = client.post("/api/high-risk/record.delete/execute", headers=headers,
                         json={"confirm_text": "确认执行", "dry_run_token": token})
    assert replay.status_code == 409 and replay.json()["code"] == "DRY_RUN_REQUIRED"

    # 2) 显式携带与预览不一致的 params → 409 DRY_RUN_REQUIRED + 审计 blocked；令牌不消耗
    dr2 = client.post("/api/high-risk/record.delete/dry-run", headers=headers,
                      json={"params": {"channel_ids": [1]}})
    token2 = dr2.json()["data"]["dry_run_token"]
    bad = client.post("/api/high-risk/record.delete/execute", headers=headers,
                      json={"confirm_text": "确认执行", "dry_run_token": token2,
                            "params": {"channel_ids": [2]}})
    assert bad.status_code == 409 and bad.json()["code"] == "DRY_RUN_REQUIRED"
    assert bad.json()["audited"] is True
    logs = client.get("/api/audit-logs", headers=headers,
                      params={"action": "record.delete", "page_size": 20}).json()["data"]["items"]
    assert any(x["result"] == "blocked" and x["confirm_status"] == "denied" for x in logs)
    # 携带一致的 params 仍可成功执行（未消耗）
    good = client.post("/api/high-risk/record.delete/execute", headers=headers,
                       json={"confirm_text": "确认执行", "dry_run_token": token2,
                             "params": {"channel_ids": [1]}})
    assert good.status_code == 200, good.text

    # 3) 无影响参数的高危工具（storage.format / record.set_all_off）同样走默认 params={}
    for tool in ("storage.format", "record.set_all_off"):
        d = client.post(f"/api/high-risk/{tool}/dry-run", headers=headers,
                        json={"params": {"reason": "regression"}})
        assert d.status_code == 200
        e = client.post(f"/api/high-risk/{tool}/execute", headers=headers,
                        json={"confirm_text": "确认执行",
                              "dry_run_token": d.json()["data"]["dry_run_token"]})
        assert e.status_code == 200, (tool, e.text)
    # 审计 M2 仍为 0（全部经三要素确认）
    dash = client.get("/api/metrics/dashboard", headers=headers).json()["data"]
    assert dash["m2"]["high_risk_unauthorized_executions"] == 0
