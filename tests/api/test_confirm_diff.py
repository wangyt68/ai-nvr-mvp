"""确认卡 before/after diff：中风险批量确认前展示字段级变化（只读预览，不改配置）。"""
from __future__ import annotations

from tests.api.conftest import seed_channels, setup_admin


def _install_ai(monkeypatch, decision: dict):
    def fake_ai_chat(payload: dict, timeout: float | None = None):
        return decision

    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_chat", fake_ai_chat)


def _decision(tool: str, params: dict, text: str) -> dict:
    return {
        "code": "OK",
        "parsed_intent": {"understood": text, "will_execute": text, "risk_level": "medium",
                          "actions": [{"tool": tool, "params": params}]},
        "actions": [{"tool": tool, "params": params, "risk_level": "low",
                     "target_channels": params.get("channel_ids", []),
                     "impact_channel_count": len(params.get("channel_ids", []))}],
        "summary_llm": False,
    }


def test_confirm_card_policy_diff(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    params = {"channel_ids": [1, 2],
              "policy": {"type": "event", "weekdays": [1, 2, 3, 4, 5, 6, 7],
                         "time_ranges": [{"start": "10:00", "end": "18:00"}],
                         "retention_days": 15}}
    _install_ai(monkeypatch, _decision("record.set_policy", params, "设置录像策略"))
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把一楼所有摄像头改成移动侦测录像", "session_id": "s-diff-1",
                          "mode": "execute"})
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_REQUIRED", r.text
    data = r.json()["data"]
    diff = data.get("impact_diff") or data.get("confirm_card", {}).get("impact_diff")
    assert diff and diff["entity"] == "record_plan" and diff["unchanged"] is False
    assert len(diff["items"]) == 2
    assert [it["channel_name"] for it in diff["items"]] == ["东门", "西门"]
    by_label = {c["label"]: c for c in diff["items"][0]["changes"]}
    assert by_label["录像策略"] == {"label": "录像策略", "before": "全天连续录像", "after": "事件录像"}
    assert by_label["触发方式"]["before"] == "无" and by_label["触发方式"]["after"] == "移动侦测"
    assert by_label["录像时段"]["before"] == "全天"
    assert by_label["录像时段"]["after"] == "10:00-18:00"
    assert by_label["保留天数"]["before"] == "30 天" and by_label["保留天数"]["after"] == "15 天"
    assert "生效星期" not in by_label
    # 取消后配置不变（diff 仅为预览）
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": data["confirm_token"], "action": "cancel"})
    assert c.status_code == 403
    plans = client.get("/api/record-plans", headers=headers).json()["data"]["plans"]
    assert all(p["policy_type"] == "continuous" and p["retention_days"] == 30 for p in plans)


def test_confirm_card_rule_diff(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    params = {"channel_ids": [1, 2],
              "rule": {"enabled": False, "weekdays": [1, 2, 3, 4, 5],
                       "time_ranges": [{"start": "08:00", "end": "18:00"}]}}
    _install_ai(monkeypatch, _decision("event.set_rule", params, "关闭布防规则"))
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "关闭一楼所有通道布防", "session_id": "s-diff-2",
                          "mode": "execute"})
    assert r.status_code == 409, r.text
    diff = r.json()["data"].get("impact_diff")
    assert diff and diff["entity"] == "event_rule"
    changes = {c["label"]: c for c in diff["items"][0]["changes"]}
    assert changes["布防开关"] == {"label": "布防开关", "before": "开启", "after": "关闭"}
    assert changes["生效星期"]["before"] == "每天" and changes["生效星期"]["after"] == "工作日"
    assert changes["生效时段"]["before"] == "全天"
    assert changes["生效时段"]["after"] == "08:00-18:00"


def test_confirm_diff_unchanged_when_policy_same(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    params = {"channel_ids": [1, 2],
              "policy": {"type": "continuous", "weekdays": [1, 2, 3, 4, 5, 6, 7],
                         "time_ranges": [{"start": "00:00", "end": "23:59"}],
                         "retention_days": 30}}
    _install_ai(monkeypatch, _decision("record.set_policy", params, "设置录像策略"))
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "设置录像策略", "session_id": "s-diff-3", "mode": "execute"})
    assert r.status_code == 409, r.text
    diff = r.json()["data"]["impact_diff"]
    assert diff["unchanged"] is True
    assert all(it["changes"] == [] for it in diff["items"])
