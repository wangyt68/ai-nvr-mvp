"""回归：/api/agent/chat 中风险确认卡片字段平铺到 data 顶层（含 confirm_token）+ 确认闭环。"""
from __future__ import annotations

from tests.api.conftest import seed_channels, setup_admin


def test_chat_medium_confirm_flat_data(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)

    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把一楼所有摄像头改成移动侦测录像",
                          "session_id": "s-flat", "mode": "execute"})
    assert r.status_code == 409 and r.json()["code"] == "CONFIRM_REQUIRED"
    body = r.json()
    assert body["status"] == "CONFIRM_REQUIRED"
    data = body["data"]

    # 前端 extractConfirmToken 读 data.confirm_token；嵌套 confirm_card 兼容保留
    assert data["confirm_token"]
    assert data["confirm_card"]["confirm_token"] == data["confirm_token"]
    assert data["risk_level"] == "medium"
    assert data["is_admin"] is True
    assert data["zero_side_effect_on_cancel"] is True
    assert data["undo_available"] is True
    assert data["audited"] is True

    # 顶层 actions 为待确认动作清单，字段与 ActionItem 契约一致
    acts = data["actions"]
    assert isinstance(acts, list) and len(acts) == 1
    act = acts[0]
    assert act["tool"] == "record.set_policy"
    assert act["risk_level"] == "medium"
    assert act["target_channels"] == [1, 2]
    assert act["impact_channel_count"] == 2
    assert "description" in act and isinstance(act["params"], dict)
    assert act["params"]["channel_ids"] == [1, 2]

    # 用顶层 confirm_token 提交确认 → 执行成功
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": data["confirm_token"], "action": "confirm"})
    assert c.status_code == 200, c.text
    assert len(c.json()["data"]["results"]) == 2
    assert c.json()["data"]["snapshot_id"]


def test_chat_medium_confirm_cancel_zero_side_effect(client, env):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    r = client.post("/api/agent/chat", headers=headers,
                    json={"text": "把一楼所有摄像头改成移动侦测录像",
                          "session_id": "s-cancel", "mode": "execute"})
    assert r.status_code == 409
    token = r.json()["data"]["confirm_token"]
    c = client.post("/api/agent/confirm", headers=headers,
                    json={"confirm_token": token, "action": "cancel"})
    assert c.status_code == 403 and c.json()["code"] == "HIGH_RISK_BLOCKED"
    assert c.json()["data"]["zero_side_effect"] is True
    # 取消后录像策略未变更（仍为默认 continuous/active）
    plans = client.get("/api/record-plans", headers=headers).json()["data"]["plans"]
    assert all(p["policy_type"] == "continuous" and p["status"] == "active" for p in plans)
    # 已取消令牌不可再确认
    c2 = client.post("/api/agent/confirm", headers=headers,
                     json={"confirm_token": token, "action": "confirm"})
    assert c2.status_code == 409 and c2.json()["code"] == "CONFIRM_REQUIRED"
