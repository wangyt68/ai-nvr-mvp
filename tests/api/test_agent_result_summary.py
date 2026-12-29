"""回归：操作结果摘要（F1/F5）在 nvr_api 的装配、第二段升级、归属校验、幂等与历史收录。"""
from __future__ import annotations

import json

from nvr_api.common import read_conn
from shared.summary_guard import (
    SUMMARY_NOTICE_LLM, SUMMARY_NOTICE_TEMPLATE,
)
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _rename_decision(*, summary_llm: bool = True) -> dict:
    return {
        "code": "OK",
        "parsed_intent": {
            "understood": "把 1 号通道改名为北门", "will_execute": "重命名通道",
            "risk_level": "medium",
            "actions": [{"tool": "channel.rename",
                         "params": {"channel_id": 1, "new_name": "北门"}}],
        },
        "actions": [{"tool": "channel.rename", "params": {"channel_id": 1, "new_name": "北门"},
                     "risk_level": "low", "target_channels": [1], "impact_channel_count": 1}],
        "summary_llm": summary_llm,
    }


def _policy_decision(*, summary_llm: bool = True, channels=None) -> dict:
    chans = channels or [1, 2]
    params = {"channel_ids": chans,
              "policy": {"type": "continuous", "weekdays": [1, 2, 3, 4, 5, 6, 7],
                         "time_ranges": [], "retention_days": 30}}
    return {
        "code": "OK",
        "parsed_intent": {"understood": f"设置录像策略 {chans}", "will_execute": "设置录像策略",
                          "risk_level": "medium",
                          "actions": [{"tool": "record.set_policy", "params": params}]},
        "actions": [{"tool": "record.set_policy", "params": params, "risk_level": "low",
                     "target_channels": chans, "impact_channel_count": len(chans)}],
        "summary_llm": summary_llm,
    }


def _rule_decision(channels) -> dict:
    params = {"channel_ids": channels, "rule": {"enabled": True}}
    return {
        "code": "OK",
        "parsed_intent": {"understood": "开启布防", "will_execute": "设置布防规则",
                          "risk_level": "medium",
                          "actions": [{"tool": "event.set_rule", "params": params}]},
        "actions": [{"tool": "event.set_rule", "params": params, "risk_level": "low",
                     "target_channels": channels, "impact_channel_count": len(channels)}],
        "summary_llm": True,
    }


def _answer_decision(text: str = "刚才把 1 号通道改名为北门，可以点击「撤销上一步」。") -> dict:
    answer = {
        "text": text, "provider": "dashscope", "model": "deepseek-v4.1-flash-1214",
        "mode": "qa", "grounded": True, "data_used": ["channel.list"],
    }
    return {"code": "OK", "answer": answer, "actions": [], "summary_llm": True}


def _install_ai(monkeypatch, decisions: list[dict], captured: list[dict]):
    seq = list(decisions)

    def fake_ai_chat(payload: dict, timeout: float | None = None):
        captured.append(dict(payload))
        if not seq:
            raise AssertionError("fake ai_chat 没有剩余响应")
        return seq.pop(0)

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_chat", fake_ai_chat)


def _install_summary(monkeypatch, results: list[dict], captured: list[dict]):
    seq = list(results)

    def fake_summary(payload: dict, timeout: float | None = None):
        captured.append(dict(payload))
        if not seq:
            raise AssertionError("fake ai_result_summary 没有剩余响应")
        return seq.pop(0)

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_result_summary", fake_summary)


def _audit_count() -> int:
    with read_conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])


def _invocation_count() -> int:
    with read_conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM agent_tool_invocations").fetchone()[0])


def test_chat_returns_template_summary_then_second_stage_upgrades_in_place(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    chat_calls: list[dict] = []
    summary_calls: list[dict] = []
    _install_ai(monkeypatch, [_rename_decision(), _answer_decision()], chat_calls)
    upgraded = "已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。"
    _install_summary(monkeypatch, [{
        "ok": True, "text": upgraded, "provider": "dashscope",
        "model": "deepseek-v4.1-flash-1214", "latency_ms": 640, "reason": "",
    }], summary_calls)

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-sum-1"})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body["data"]
    assert body["code"] == "OK"
    # 第一段：立即返回确定性模板摘要 + pending；未等待模型
    summary = data["result_summary"]
    assert summary["text"] == "已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。"
    assert summary["mode"] == "template" and summary["status"] == "pending"
    assert summary["notice"] == SUMMARY_NOTICE_TEMPLATE
    assert "facts" not in summary  # 事实包仅落库，不回传前端
    assert data["receipts"][0]["result"] == "success"
    assert summary_calls == []  # 第一段绝不调用第二段摘要

    sid = data["session_id"]
    rid = body["request_id"]
    # 落库的助手消息带有事实包（供第二段重建/校验）
    with read_conn() as con:
        stored = con.execute(
            "SELECT parsed_intent_json FROM agent_messages WHERE role='assistant' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        payload = json.loads(stored["parsed_intent_json"])
        facts = payload["result_summary"]["facts"]
        assert facts["kind"] == "action_result" and facts["status"] == "SUCCEEDED"
        assert facts["undo_available"] is True
        assert facts["actions"][0]["params_display"] == {"channel": "东门", "new_name": "北门"}
    audit_before, inv_before = _audit_count(), _invocation_count()

    # 第二段：按 request_id 换取 AI 改写（事实包由服务端从落库记录重建，不接受前端回执）
    r2 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r2.status_code == 200, r2.text
    up = r2.json()["data"]["result_summary"]
    assert up["mode"] == "llm" and up["status"] == "final"
    assert up["text"] == upgraded
    assert up["provider"] == "dashscope" and up["model"] == "deepseek-v4.1-flash-1214"
    assert up["latency_ms"] == 640 and up["notice"] == SUMMARY_NOTICE_LLM
    assert "facts" not in up
    assert len(summary_calls) == 1
    sent = summary_calls[0]
    assert sent["facts"]["actions"][0]["tool"] == "channel.rename"
    assert sent["command_text"] == "把 1 号通道改名为北门"
    # 第二段不产生工具调用、不新增审计
    assert _audit_count() == audit_before and _invocation_count() == inv_before

    # 幂等：重复请求直接返回缓存，不再调用模型
    r3 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r3.status_code == 200
    assert r3.json()["data"]["result_summary"]["text"] == upgraded
    assert len(summary_calls) == 1

    # 升级后的摘要回写落库：下一轮提问携带操作结果摘要作为多轮上下文（F5）
    r4 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才改的是哪个通道？能撤销吗？", "session_id": sid})
    assert r4.status_code == 200, r4.text
    hist = chat_calls[-1]["history"]
    assert {"role": "user", "content": "把 1 号通道改名为北门"} in hist
    assert {"role": "assistant", "content": upgraded} in hist
    # 问答轮次不附带操作摘要
    assert "result_summary" not in r4.json()["data"]


def test_second_stage_rejects_contradiction_and_keeps_template(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [_rename_decision()], [])
    summary_calls: list[dict] = []
    _install_summary(monkeypatch, [
        # 成功事实被模型说成「失败」→ nvr_api 二次校验拒收，保持模板
        {"ok": True, "text": "改名失败，请稍后重试。", "provider": "x", "model": "m",
         "latency_ms": 300, "reason": ""},
    ], summary_calls)
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-sum-bad"})
    body = r.json()
    template_text = body["data"]["result_summary"]["text"]
    sid, rid = body["data"]["session_id"], body["request_id"]

    r2 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r2.status_code == 200
    up = r2.json()["data"]["result_summary"]
    assert up["mode"] == "template" and up["status"] == "unavailable"
    assert up["text"] == template_text
    # 终态后再次请求不再调用模型
    r3 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r3.json()["data"]["result_summary"]["status"] == "unavailable"
    assert len(summary_calls) == 1

    # 模型超时/失败同样静默保留模板
    _install_ai(monkeypatch, [_rename_decision()], [])
    _install_summary(monkeypatch, [{"ok": False, "text": "", "provider": "", "model": "",
                                    "latency_ms": 0, "reason": "timeout"}], [])
    r4 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "把 1 号通道改名为北门", "session_id": "s-sum-timeout"})
    d4 = r4.json()
    r5 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": d4["data"]["session_id"], "request_id": r4.json()["request_id"]})
    up5 = r5.json()["data"]["result_summary"]
    assert up5["status"] == "unavailable" and up5["mode"] == "template"
    assert up5["text"] == d4["data"]["result_summary"]["text"]


def test_second_stage_ownership_validation_and_isolation(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    _install_ai(monkeypatch, [
        _rename_decision(),
        _answer_decision("这是只读问答，不应能换取摘要。"),
    ], [])
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-own"})
    body = r.json()
    sid, rid = body["data"]["session_id"], body["request_id"]

    # 另一位用户访问他人会话的摘要 → 404（不泄露内容）
    create_user_with_grants(env, username="op_sum", role="operator",
                            password="User@1234", grants={1: (1, 0, 0, 0)})
    other = login(client, username="op_sum", password="User@1234")
    oh = auth_headers(other["access_token"])
    rx = client.post("/api/agent/result-summary", headers=oh,
                     json={"session_id": sid, "request_id": rid})
    assert rx.status_code == 404, rx.text
    assert "result_summary" not in (rx.json().get("data") or {})

    # 不存在的会话 / 不存在的 request_id / 无回执的问答消息 → 404
    for sid2, rid2 in (("asess_not_exist", rid), (sid, "req-not-exist")):
        rn = client.post("/api/agent/result-summary", headers=headers,
                         json={"session_id": sid2, "request_id": rid2})
        assert rn.status_code == 404, rn.text
    rq = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才改的是哪个通道？", "session_id": sid})
    rq_body = rq.json()
    assert "result_summary" not in rq_body["data"]
    rn2 = client.post("/api/agent/result-summary", headers=headers,
                      json={"session_id": sid, "request_id": rq_body["request_id"]})
    assert rn2.status_code == 404


def test_summary_not_pending_when_llm_unavailable(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [_rename_decision(summary_llm=False)], [])

    def _boom(payload, timeout=None):
        raise AssertionError("summary_llm=false 时不应发起第二段摘要调用")

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_result_summary", _boom)
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-final"})
    body = r.json()
    summary = body["data"]["result_summary"]
    assert summary["mode"] == "template" and summary["status"] == "final"
    assert "可以随时撤销" in summary["text"]
    # final 已是终态：第二段直接返回缓存，不调用模型
    r2 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": body["data"]["session_id"],
                           "request_id": body["request_id"]})
    assert r2.status_code == 200
    assert r2.json()["data"]["result_summary"]["text"] == summary["text"]


def test_summary_master_switch_disables_everything(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [_rename_decision()], [])
    monkeypatch.setenv("NVR_SUMMARY_ENABLED", "0")
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-off"})
    body = r.json()
    assert r.status_code == 200 and body["data"]["receipts"][0]["result"] == "success"
    assert "result_summary" not in body["data"]
    r2 = client.post("/api/agent/result-summary", headers=headers,
                     json={"session_id": body["data"]["session_id"],
                           "request_id": body["request_id"]})
    assert r2.status_code == 200 and r2.json()["data"]["result_summary"] is None


def test_confirm_pending_confirm_execute_and_undo_summaries(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    _install_ai(monkeypatch, [_policy_decision(channels=[1, 2])], [])

    # 1) 待确认：固定模板说明，不调 LLM（allow_llm=False → final）
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号和 2 号通道设为全天录像", "session_id": "s-conf"})
    assert r.status_code == 409 and r.json()["status"] == "CONFIRM_REQUIRED", r.text
    pending = r.json()["data"]["result_summary"]
    assert pending["text"] == "这项操作涉及 2 路通道，需要你确认后才会执行，目前没有改动任何配置。"
    assert pending["mode"] == "template" and pending["status"] == "final"
    token = r.json()["data"]["confirm_token"]

    # 2) 确认执行：confirm 响应带模板摘要（多通道成功 + 可撤销）
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": token, "action": "confirm"})
    assert c.status_code == 200, c.text
    cdata = c.json()["data"]
    assert cdata["result_summary"]["text"] == (
        "已完成 2 项操作：设置录像策略（涉及 2 路通道），可点击「撤销上一步」恢复。")
    assert cdata["result_summary"]["mode"] == "template" and cdata["result_summary"]["status"] == "final"
    assert "facts" not in cdata["result_summary"]
    snapshot_id = cdata["snapshot_id"]

    # 3) 撤销：/api/agent/undo 返回撤销回执 + 摘要「恢复了「东门」「西门」的配置」
    u = client.post("/api/agent/undo", headers=headers, json={"snapshot_id": snapshot_id})
    assert u.status_code == 200 and u.json()["status"] == "UNDONE", u.text
    udata = u.json()["data"]
    assert udata["receipts"][0]["result"] == "undone" and udata["receipts"][0]["tool"] == "undo:record.set_policy"
    assert udata["receipts"][0]["undo_available"] is False and "snapshot_id" not in udata["receipts"][0]
    assert udata["result_summary"]["text"] == "已按操作前快照撤销，恢复了「东门」、「西门」的配置。"
    assert udata["result_summary"]["status"] == "final"

    # 4) 再次撤销失败：返回「撤销没有成功」摘要，不伪造成成功
    u2 = client.post("/api/agent/undo", headers=headers, json={"snapshot_id": snapshot_id})
    assert u2.status_code == 409 and u2.json()["code"] == "UNDO_UNAVAILABLE"
    u2_summary = u2.json()["data"]["result_summary"]
    assert u2_summary["text"].startswith("撤销没有成功：")
    assert u2_summary["text"].endswith("原配置保持不变。")


def test_confirm_partial_failure_summary_expands_receipts(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    from nvr_api.common import transaction
    with transaction(env["db"]) as con:
        con.execute("UPDATE channels SET status='offline' WHERE id=2")
    _install_ai(monkeypatch, [_rule_decision([1, 2, 3])], [])

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "开启 1、2、3 号通道布防", "session_id": "s-part"})
    pending = r.json()["data"]
    assert r.status_code == 409
    assert pending["result_summary"]["text"] == (
        "这项操作涉及 3 路通道，需要你确认后才会执行，目前没有改动任何配置。")
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": pending["confirm_token"], "action": "confirm"})
    assert c.status_code == 207, c.text
    cdata = c.json()["data"]
    assert [x["result"] for x in cdata["receipts"]] == ["success", "failed", "not_executed"]
    text = cdata["result_summary"]["text"]
    assert text.startswith("共 3 项操作，已完成 1 项；第 2 项「设置布防规则」未成功：")
    assert "2 号通道当前离线" in text
    assert text.endswith("其余 1 项按失败即停未执行。")
    assert "facts" not in cdata["result_summary"]


def test_chat_undo_hint_attaches_undo_summary_and_receipt(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [
        _rename_decision(summary_llm=False),
        {
            "action_hint": "undo", "actions": [], "summary_llm": True,
            "parsed_intent": {"understood": "撤销上一步", "will_execute": "按最近一条快照撤销",
                              "risk_label": "medium", "actions": [],
                              "parser_version": "rules-0.1.0", "prompt_version": "prompt-0.1.0",
                              "confidence": 1.0},
        },
    ], [])
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-u"})
    assert r.status_code == 200

    u = client.post("/api/agent/chat", headers=headers,
                    json={"text": "撤销上一步", "session_id": "s-u", "mode": "execute"})
    assert u.status_code == 200 and u.json()["status"] == "UNDONE", u.text
    ud = u.json()["data"]
    assert ud["restored_channels"] == [1]
    assert ud["receipts"][0]["result"] == "undone"
    assert ud["result_summary"]["text"] == "已按操作前快照撤销，恢复了「东门」的配置。"
    assert ud["result_summary"]["status"] == "final"


def test_history_includes_operation_turn_without_leaking_confirm(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 3)
    chat_calls: list[dict] = []
    _install_ai(monkeypatch, [
        _policy_decision(channels=[1, 2]),       # 第 1 轮：待确认（不进入历史）
        _rename_decision(summary_llm=False),     # 第 2 轮：执行成功（模板摘要进入历史）
        _answer_decision(),                      # 第 3 轮：问答
    ], chat_calls)
    r1 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "把 1 号和 2 号通道设为全天录像", "session_id": "s-hist"})
    assert r1.status_code == 409
    r2 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "把 1 号通道改名为北门", "session_id": "s-hist"})
    assert r2.status_code == 200
    r3 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才做了什么？", "session_id": "s-hist"})
    assert r3.status_code == 200, r3.text
    hist = chat_calls[-1]["history"]
    texts = [m["content"] for m in hist if m["role"] == "assistant"]
    assert any("已把「东门」改名为「北门」" in t for t in texts)
    # 待确认卡片不进历史
    assert not any("需要你确认" in t for t in texts)
    assert {"role": "user", "content": "把 1 号通道改名为北门"} in hist
