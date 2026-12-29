"""告警复核建议（确定性 + 可选 LLM 润色）与每日摘要润色/定时推送。"""
from __future__ import annotations

from datetime import datetime

from nvr_api.common import transaction, now_ms
from nvr_api.insights import digest as digest_svc
from tests.api.conftest import (
    auth_headers, create_user_with_grants, login, seed_channels, setup_admin,
)


def _day_ms(date: str, hour: int = 0) -> int:
    dt = datetime.strptime(date, "%Y-%m-%d").replace(hour=hour).astimezone()
    return int(dt.timestamp() * 1000)


def _seed_events(env, rows):
    ts = now_ms()
    with transaction(env["db"]) as con:
        for cid, ets, etype, sev, ack, desc in rows:
            con.execute(
                "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (cid, ets, etype, sev, ack, desc, ts, ts),
            )


def test_alerts_advice_deterministic_and_llm(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = _day_ms("2026-12-26", 10)
    _seed_events(env, [
        (1, base, "motion_detection", "critical", "pending", "m1"),
        (1, base + 60_000, "motion_detection", "warning", "pending", "m2"),
        (1, base + 10 * 60_000, "motion_detection", "warning", "acknowledged", "m3"),
        (2, base + 30 * 60_000, "device_offline", "warning", "pending", "offline"),
    ])
    start, end = _day_ms("2026-12-26", 0), _day_ms("2026-12-27", 0)
    r = client.get("/api/insights/alerts", headers=headers,
                   params={"start": start, "end": end, "window_min": 5})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    g1 = [g for g in d["groups"]
          if g["type"] == "motion_detection" and g["severity"] == "critical"][0]
    assert g1["advice"].startswith("高优先级：") and "回放" in g1["advice"]
    g2 = [g for g in d["groups"] if g["type"] == "device_offline"][0]
    assert "供电" in g2["advice"]

    # 未配置模型（ai_agent mock 返回无 ok）→ 模板
    r2 = client.post("/api/insights/alerts/advice", headers=headers,
                     json={"start": start, "end": end, "window_min": 5})
    assert r2.status_code == 200, r2.text
    a2 = r2.json()["data"]["advice"]
    assert a2["mode"] == "template" and a2["status"] == "final"
    assert "合并为 3 组" in a2["text"] and len(a2["per_group"]) == 3
    assert any(g["advice"].startswith("高优先级：") for g in a2["per_group"])

    # LLM 返回合规文本（数字均来自事实包）
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_insight_polish", lambda payload, timeout=None: {
        "ok": True, "text": "共 4 条事件，按 5 分钟窗口合并为 3 组，建议优先复核「东门」的移动侦测。",
        "provider": "dashscope", "model": "fake", "latency_ms": 12,
    })
    r3 = client.post("/api/insights/alerts/advice", headers=headers,
                     json={"start": start, "end": end, "window_min": 5})
    a3 = r3.json()["data"]["advice"]
    assert a3["mode"] == "llm" and a3["status"] == "final"
    assert a3["provider"] == "dashscope" and "东门" in a3["text"]

    # LLM 输出声称执行动作 → 拒收并回退模板
    monkeypatch.setattr(mc, "ai_insight_polish", lambda payload, timeout=None: {
        "ok": True, "text": "已删除全部录像并关闭了通道。", "provider": "x", "model": "y",
        "latency_ms": 5,
    })
    r4 = client.post("/api/insights/alerts/advice", headers=headers,
                     json={"start": start, "end": end, "window_min": 5})
    a4 = r4.json()["data"]["advice"]
    assert a4["mode"] == "template" and a4["status"] == "unavailable"
    assert "已删除" not in a4["text"]


def test_daily_polish_and_history(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 2)
    base = _day_ms("2026-12-26", 9)
    _seed_events(env, [
        (1, base, "motion_detection", "warning", "pending", "m1"),
        (2, base + 60_000, "device_offline", "critical", "pending", "off1"),
    ])
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_insight_polish", lambda payload, timeout=None: {
        "ok": True, "text": "2026-12-26：共 2 路通道，1 路离线，新增事件 2 条，建议检查离线通道。",
        "provider": "dashscope", "model": "fake", "latency_ms": 20,
    })
    r = client.post("/api/insights/daily/polish", headers=headers,
                    json={"date": "2026-12-26"})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["date"] == "2026-12-26"
    assert d["summary"]["mode"] == "llm" and "建议" in d["summary"]["text"]
    assert d["summary"]["template_text"].startswith("2026-12-26：共 2 路通道")
    assert d["record"]["mode"] == "llm"

    # 数字不在事实里 → 拒收回退模板
    monkeypatch.setattr(mc, "ai_insight_polish", lambda payload, timeout=None: {
        "ok": True, "text": "共 99 路通道离线，新增事件 123 条。", "provider": "x",
        "model": "y", "latency_ms": 5,
    })
    r2 = client.post("/api/insights/daily/polish", headers=headers,
                     json={"date": "2026-12-26"})
    d2 = r2.json()["data"]
    assert d2["summary"]["mode"] == "template" and d2["summary"]["status"] == "unavailable"
    assert "99" not in d2["summary"]["text"]

    hist = client.get("/api/insights/daily/history", headers=headers)
    assert hist.status_code == 200
    items = hist.json()["data"]["items"]
    assert items and items[0]["date"] == "2026-12-26"
    assert items[0]["mode"] == "template"

    # 非 config 权限不能润色归档（访客）
    create_user_with_grants(env, username="g1", role="guest", grants={1: (1, 1, 0, 0)})
    tok = login(client, username="g1", password="User@1234")
    forbid = client.post("/api/insights/daily/polish",
                         headers=auth_headers(tok["access_token"]),
                         json={"date": "2026-12-26"})
    assert forbid.status_code == 403


def test_daily_push_webhook_and_scheduler(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    seed_channels(env, 1)
    sent: list[dict] = []

    def fake_post(url, payload, timeout=3.0):
        sent.append({"url": url, "payload": payload})
        return True, "http 200"

    monkeypatch.setattr(digest_svc, "post_webhook", fake_post)
    monkeypatch.setenv("NVR_DIGEST_WEBHOOK_URL", "http://example.test/hook")
    r = client.post("/api/insights/daily/push", headers=headers,
                    json={"date": "2026-12-26", "polish": False})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["push_status"] == "success" and d["webhook_configured"] is True
    assert len(sent) == 1 and sent[0]["url"] == "http://example.test/hook"
    assert sent[0]["payload"]["date"] == "2026-12-26"
    assert sent[0]["payload"]["type"] == "ai_nvr.daily_digest"
    assert "2026-12-26" in sent[0]["payload"]["summary"]

    with transaction(env["db"]) as con:
        row = con.execute(
            "SELECT action, result FROM audit_logs WHERE action='insight.digest.push' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    assert row is not None and row["result"] == "success"

    # 非管理员不能推送
    create_user_with_grants(env, username="op_p", role="operator",
                            grants={1: (1, 1, 1, 0)})
    tok = login(client, username="op_p", password="User@1234")
    forbid = client.post("/api/insights/daily/push",
                         headers=auth_headers(tok["access_token"]),
                         json={"date": "2026-12-26"})
    assert forbid.status_code == 403

    # 未配置 webhook → skipped
    monkeypatch.delenv("NVR_DIGEST_WEBHOOK_URL", raising=False)
    r2 = client.post("/api/insights/daily/push", headers=headers,
                     json={"date": "2026-12-25", "polish": False})
    d2 = r2.json()["data"]
    assert d2["push_status"] == "skipped" and d2["webhook_configured"] is False

    # 定时调度：到点（07:30）为昨天生成并推送；已成功推送的日期不重复
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_insight_polish", lambda payload, timeout=None: {
        "ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
        "reason": "unavailable"})
    monkeypatch.setenv("NVR_DIGEST_WEBHOOK_URL", "http://example.test/hook")
    sent.clear()
    res = digest_svc.run_due_digest(datetime(2026, 12, 26, 7, 30).astimezone())
    assert res is not None and res["date"] == "2026-12-25"
    assert res["push_status"] == "success" and len(sent) == 1
    assert digest_svc.run_due_digest(datetime(2026, 12, 26, 7, 30).astimezone()) is None
    # 未到点不执行
    assert digest_svc.run_due_digest(datetime(2026, 12, 28, 6, 0).astimezone()) is None
