"""撤销候选列表 + 确认执行摘要进入多轮历史。"""
from __future__ import annotations

from tests.api.conftest import seed_channels, setup_admin


def _install_ai(monkeypatch, decisions: list[dict], captured: list[dict]):
    seq = list(decisions)

    def fake_ai_chat(payload: dict, timeout: float | None = None):
        captured.append(dict(payload))
        if not seq:
            raise AssertionError("fake ai_chat 没有剩余响应")
        return seq.pop(0)

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_chat", fake_ai_chat)


def _rename_decision() -> dict:
    return {
        "code": "OK",
        "parsed_intent": {"understood": "把 1 号通道改名为北门", "will_execute": "重命名通道",
                          "risk_level": "medium",
                          "actions": [{"tool": "channel.rename",
                                       "params": {"channel_id": 1, "new_name": "北门"}}]},
        "actions": [{"tool": "channel.rename", "params": {"channel_id": 1, "new_name": "北门"},
                     "risk_level": "low", "target_channels": [1], "impact_channel_count": 1}],
        "summary_llm": False,
    }


def _policy_decision(channels: list[int]) -> dict:
    params = {"channel_ids": channels,
              "policy": {"type": "event", "weekdays": [1, 2, 3, 4, 5, 6, 7],
                         "time_ranges": [], "retention_days": 30}}
    return {
        "code": "OK",
        "parsed_intent": {"understood": "设置录像策略", "will_execute": "设置录像策略",
                          "risk_level": "medium",
                          "actions": [{"tool": "record.set_policy", "params": params}]},
        "actions": [{"tool": "record.set_policy", "params": params, "risk_level": "low",
                     "target_channels": channels, "impact_channel_count": len(channels)}],
        "summary_llm": False,
    }


def _answer_decision() -> dict:
    return {"code": "OK", "actions": [], "summary_llm": False,
            "answer": {"text": "刚才已完成批量设置录像策略，可以点击「撤销上一步」恢复。",
                       "provider": "", "model": "", "mode": "qa", "grounded": True,
                       "data_used": []}}


def test_undo_candidates_lists_and_clears(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    captured: list[dict] = []
    _install_ai(monkeypatch, [_rename_decision()], captured)

    r = client.get("/api/agent/undo/candidates", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["items"] == []

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把 1 号通道改名为北门", "session_id": "s-undo-c"})
    assert r.status_code == 200, r.text

    r = client.get("/api/agent/undo/candidates", headers=headers)
    items = r.json()["data"]["items"]
    assert len(items) == 1
    it = items[0]
    assert it["tool"] == "channel.rename" and it["entity"] == "channel"
    assert "重命名" in it["action_label"] or "改名" in it["action_label"]
    assert it["channel_ids"] == [1] and it["channel_labels"] == ["北门"]
    assert it["snapshot_id"] and it["expires_at"] > it["created_at"] > 0

    u = client.post("/api/agent/undo", headers=headers,
                    json={"snapshot_id": it["snapshot_id"]})
    assert u.status_code == 200, u.text
    assert client.get("/api/agent/undo/candidates", headers=headers).json()["data"]["items"] == []
    chans = client.get("/api/channels", headers=headers).json()["data"]["channels"]
    assert chans[0]["name"] == "东门"


def test_confirm_execution_summary_enters_history(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    captured: list[dict] = []
    _install_ai(monkeypatch, [_policy_decision([1, 2]), _answer_decision()], captured)

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把一楼所有摄像头改成移动侦测录像", "session_id": "s-cf-hist"})
    assert r.status_code == 409, r.text
    token = r.json()["data"]["confirm_token"]

    # 确认前：历史不含待确认卡片
    client.post("/api/agent/chat", headers=headers,
                json={"text": "刚才改了吗", "session_id": "s-cf-hist"})
    # 上一步消耗了 answer 决策，重新注入用于确认后再追问
    captured.clear()
    _install_ai(monkeypatch, [_answer_decision()], captured)

    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": token, "action": "confirm"})
    assert c.status_code == 200, c.text
    assert c.json()["data"]["result_summary"]["text"]

    r3 = client.post("/api/agent/chat", headers=headers,
                     json={"text": "刚才的操作结果是什么？", "session_id": "s-cf-hist"})
    assert r3.status_code == 200, r3.text
    hist = captured[-1]["history"]
    assert hist, "确认执行后追问应带上历史"
    pairs = [(hist[i]["content"], hist[i + 1]["content"])
             for i in range(0, len(hist) - 1, 2)]
    matched = [a for q, a in pairs if "一楼所有摄像头" in q]
    assert matched, f"历史里应包含确认执行轮次：{pairs}"
    assert "录像" in matched[-1] and "已完成" in matched[-1]
