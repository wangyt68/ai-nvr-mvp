"""回归：查询一句话结论（F2）在 nvr_api 的装配、第二段升级、归属校验、幂等与历史收录。"""
from __future__ import annotations

import json

from nvr_api.common import read_conn, transaction
from shared.query_guard import QUERY_NOTICE_LLM, QUERY_NOTICE_TEMPLATE
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _query_decision(tools: list[str], *, summary_llm: bool = True,
                    extra_actions: list[dict] | None = None) -> dict:
    actions = [{"tool": t, "params": {}, "risk_level": "low",
                "target_channels": [], "impact_channel_count": 0} for t in tools]
    if extra_actions:
        actions = list(extra_actions) + actions
    return {
        "code": "OK",
        "parsed_intent": {
            "understood": "查询状态", "will_execute": "受控查询",
            "risk_level": "low",
            "actions": [{"tool": a["tool"], "params": a.get("params") or {}} for a in actions],
        },
        "actions": actions,
        "summary_llm": summary_llm,
    }


def _answer_decision(text: str = "刚才查到 2 路通道，其中 1 路离线。") -> dict:
    return {
        "code": "OK",
        "answer": {
            "text": text, "provider": "dashscope", "model": "deepseek-v4.1-flash-1214",
            "mode": "qa", "grounded": True, "data_used": ["channel.list"],
        },
        "actions": [], "summary_llm": True,
    }


def _install_ai(monkeypatch, decisions: list[dict], captured: list[dict]):
    seq = list(decisions)

    def fake_ai_chat(payload: dict, timeout: float | None = None):
        captured.append(dict(payload))
        if not seq:
            raise AssertionError("fake ai_chat 没有剩余响应")
        return seq.pop(0)

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_chat", fake_ai_chat)


def _install_query_summary(monkeypatch, results: list[dict], captured: list[dict]):
    seq = list(results)

    def fake_query(payload: dict, timeout: float | None = None):
        captured.append(dict(payload))
        if not seq:
            raise AssertionError("fake ai_query_summary 没有剩余响应")
        return seq.pop(0)

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_query_summary", fake_query)


def _audit_count() -> int:
    with read_conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])


def _invocation_count() -> int:
    with read_conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM agent_tool_invocations").fetchone()[0])


def _set_channel_offline(env, channel_id: int) -> None:
    with transaction(env["db"]) as con:
        con.execute("UPDATE channels SET status='offline' WHERE id=?", (channel_id,))


def test_pure_query_gets_template_conclusion_then_second_stage_upgrades(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    chat_calls: list[dict] = []
    up_calls: list[dict] = []
    _install_ai(monkeypatch, [_query_decision(["device.status", "storage.status"])], chat_calls)
    upgraded = "共 2 路通道，目前全部在线。"
    _install_query_summary(monkeypatch, [{
        "ok": True, "text": upgraded, "provider": "dashscope",
        "model": "deepseek-v4.1-flash-1214", "latency_ms": 520, "reason": "",
    }], up_calls)

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "现在有几路离线？硬盘还能录多久？", "session_id": "s-q1"})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body["data"]
    assert body["code"] == "OK" and body["status"] == "SUCCEEDED"
    # 查询表格照常返回；不再出现「操作成功」式操作摘要
    assert [q["tool"] for q in data["query_results"]] == ["device.status", "storage.status"]
    assert "result_summary" not in data
    # 第一段：确定性一句话结论 + pending；不回传 facts
    qs = data["query_summary"]
    assert qs["text"] == (
        "共 2 路通道，全部在线。存储剩余 600 GB（共 1000 GB），约可录 120 小时，无容量告警。")
    assert qs["mode"] == "template" and qs["status"] == "pending"
    assert qs["notice"] == QUERY_NOTICE_TEMPLATE and "facts" not in qs
    assert up_calls == []  # 第一段不调用第二段

    sid, rid = data["session_id"], body["request_id"]
    # 落库的助手消息带事实包（仅落库，供第二段重建/校验）
    with read_conn() as con:
        stored = con.execute(
            "SELECT parsed_intent_json FROM agent_messages WHERE role='assistant' "
            "AND request_id=? ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
        payload = json.loads(stored["parsed_intent_json"])
        facts = payload["query_summary"]["facts"]
        assert facts["kind"] == "query_result" and facts["tool_count"] == 2
        assert facts["items"][0]["query_kind"] == "channels"
        assert facts["items"][1]["query_kind"] == "storage"
        assert facts["items"][1]["free_gb"] == 600.0
    audit_before, inv_before = _audit_count(), _invocation_count()

    # 第二段：按 request_id 换取 AI 结论（事实包由服务端从落库记录重建）
    r2 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r2.status_code == 200, r2.text
    up = r2.json()["data"]["query_summary"]
    assert up["mode"] == "llm" and up["status"] == "final"
    assert up["text"] == upgraded
    assert up["provider"] == "dashscope" and up["model"] == "deepseek-v4.1-flash-1214"
    assert up["latency_ms"] == 520 and up["notice"] == QUERY_NOTICE_LLM
    assert "facts" not in up
    assert len(up_calls) == 1
    sent = up_calls[0]
    assert [it["tool"] for it in sent["facts"]["items"]] == ["device.status", "storage.status"]
    assert sent["command_text"] == "现在有几路离线？硬盘还能录多久？"
    # 第二段不产生工具调用、不新增审计
    assert _audit_count() == audit_before and _invocation_count() == inv_before

    # 幂等：重复请求返回缓存，不再调模型
    r3 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r3.status_code == 200
    assert r3.json()["data"]["query_summary"]["text"] == upgraded
    assert len(up_calls) == 1

    # 升级后的结论落库，可被后续问答作为多轮上下文引用
    _install_ai(monkeypatch, [_answer_decision()], chat_calls)
    r4 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才查到几路离线？", "session_id": sid})
    assert r4.status_code == 200, r4.text
    hist = chat_calls[-1]["history"]
    assert {"role": "user", "content": "现在有几路离线？硬盘还能录多久？"} in hist
    assert {"role": "assistant", "content": upgraded} in hist
    # 问答轮次不附带任何摘要/结论
    assert "query_summary" not in r4.json()["data"]
    assert "result_summary" not in r4.json()["data"]


def test_offline_channel_conclusion_and_second_stage_guards(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _set_channel_offline(env, 2)
    _install_ai(monkeypatch, [
        _query_decision(["channel.list"]),
        _query_decision(["channel.list"]),
    ], [])
    # 模型输出与事实矛盾（明明 1 路离线却说全部在线）→ 拒收、保留模板
    up_calls: list[dict] = []
    _install_query_summary(monkeypatch, [
        {"ok": True, "text": "共 2 路通道，全部在线。", "provider": "x", "model": "m",
         "latency_ms": 300, "reason": ""},
        {"ok": False, "text": "", "provider": "", "model": "",
         "latency_ms": 0, "reason": "timeout"},
    ], up_calls)

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "列出所有通道", "session_id": "s-q2"})
    b = r.json()
    qs = b["data"]["query_summary"]
    assert qs["text"] == "共 2 路通道：1 路在线，1 路离线（「西门」）。"
    assert qs["status"] == "pending" and qs["mode"] == "template"
    sid, rid = b["data"]["session_id"], b["request_id"]

    r2 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    up = r2.json()["data"]["query_summary"]
    assert up["mode"] == "template" and up["status"] == "unavailable"
    assert up["text"] == qs["text"]
    # 终态后不再调模型
    r3 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": sid, "request_id": rid})
    assert r3.json()["data"]["query_summary"]["status"] == "unavailable"
    assert len(up_calls) == 1

    # 模型超时同样静默保留模板
    r4 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "列出所有通道", "session_id": "s-q3"})
    b4 = r4.json()
    r5 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": b4["data"]["session_id"], "request_id": r4.json()["request_id"]})
    up5 = r5.json()["data"]["query_summary"]
    assert up5["status"] == "unavailable" and up5["mode"] == "template"
    assert up5["text"] == b4["data"]["query_summary"]["text"]


def test_query_summary_ownership_validation_and_isolation(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [
        _query_decision(["channel.list"]),
        _answer_decision("这是只读问答，不能换取查询结论。"),
    ], [])
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "列出所有通道", "session_id": "s-qown"})
    body = r.json()
    sid, rid = body["data"]["session_id"], body["request_id"]

    # 他人访问该会话结论 → 404（不泄露内容）
    create_user_with_grants(env, username="op_qsum", role="operator",
                            password="User@1234", grants={1: (1, 0, 0, 0)})
    other = login(client, username="op_qsum", password="User@1234")
    oh = auth_headers(other["access_token"])
    rx = client.post("/api/agent/query-summary", headers=oh,
                     json={"session_id": sid, "request_id": rid})
    assert rx.status_code == 404, rx.text
    assert "query_summary" not in (rx.json().get("data") or {})

    # 不存在的会话 / request_id → 404
    for sid2, rid2 in (("asess_missing", rid), (sid, "req-missing")):
        rn = client.post("/api/agent/query-summary", headers=headers,
                         json={"session_id": sid2, "request_id": rid2})
        assert rn.status_code == 404, rn.text

    # 无查询结果的问答消息 → 404
    rq = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才查到什么？", "session_id": sid})
    rq_body = rq.json()
    assert "query_summary" not in rq_body["data"]
    rn2 = client.post("/api/agent/query-summary", headers=headers,
                      json={"session_id": sid, "request_id": rq_body["request_id"]})
    assert rn2.status_code == 404, rn2.text


def test_query_summary_not_pending_when_llm_unavailable_or_disabled(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    _install_ai(monkeypatch, [
        _query_decision(["channel.list"], summary_llm=False),
        _query_decision(["channel.list"], summary_llm=False),
    ], [])

    def _boom(payload, timeout=None):
        raise AssertionError("summary_llm=false 时不应发起第二段查询结论调用")

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_query_summary", _boom)
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "列出所有通道", "session_id": "s-qfinal"})
    body = r.json()
    qs = body["data"]["query_summary"]
    assert qs["mode"] == "template" and qs["status"] == "final"
    assert qs["text"] == "共 2 路通道，全部在线。"

    # 总开关关闭：不输出任何 query_summary；第二段返回 null
    monkeypatch.setenv("NVR_SUMMARY_ENABLED", "0")
    r2 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "列出所有通道", "session_id": "s-qoff"})
    assert "query_summary" not in r2.json()["data"]
    r3 = client.post("/api/agent/query-summary", headers=headers,
                     json={"session_id": "s-qoff", "request_id": r2.json()["request_id"]})
    assert r3.status_code == 200 and r3.json()["data"]["query_summary"] is None


def test_mixed_action_and_query_attaches_both_summaries(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    rename = {"tool": "channel.rename",
              "params": {"channel_id": 1, "new_name": "北门"},
              "risk_level": "low", "target_channels": [1], "impact_channel_count": 1}
    _install_ai(monkeypatch, [_query_decision(["storage.status"], extra_actions=[rename])], [])
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把1号通道改名为北门，再看下硬盘还能录多久", "session_id": "s-qmix"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    # 执行类动作仍走 result_summary（只描述动作回执，不含查询）
    rs = data["result_summary"]
    assert rs["text"] == "已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。"
    action_receipts = [x for x in data["receipts"] if x["tool"] == "channel.rename"]
    assert action_receipts and action_receipts[0]["result"] == "success"
    # 查询结果另走 query_summary（只描述查询事实，不声称执行）
    qs = data["query_summary"]
    assert qs["text"] == "存储剩余 600 GB（共 1000 GB），约可录 120 小时，无容量告警。"
    assert "操作" not in qs["text"] and "改名" not in qs["text"]
    assert "facts" not in rs and "facts" not in qs


def test_plain_action_turn_has_no_query_summary(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    rename = {"tool": "channel.rename",
              "params": {"channel_id": 1, "new_name": "北门"},
              "risk_level": "low", "target_channels": [1], "impact_channel_count": 1}
    _install_ai(monkeypatch, [_query_decision([], extra_actions=[rename])], [])
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-qnone"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert "result_summary" in data and "query_summary" not in data
