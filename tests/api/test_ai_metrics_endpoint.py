"""GET /api/metrics/ai：暴露摘要/查询统计、token 用量与 p95 延迟（admin/operator）。"""
from __future__ import annotations

from tests.api.conftest import auth_headers, create_user_with_grants, login, setup_admin


def test_ai_metrics_endpoint_admin(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_llm_stats", lambda timeout=1.5: {
        "provider": "dashscope", "model": "m",
        "summary_stats": {"calls": 2, "ok": 1, "rejected": 1, "timeout": 0},
        "query_stats": {"calls": 1, "ok": 1, "rejected": 0, "timeout": 0},
        "usage": {"calls": 3, "prompt_tokens": 500, "completion_tokens": 80, "total_tokens": 580},
        "latency_p95_ms": {"intent": 900, "qa": 1200, "summary": 700, "query": 650},
    })
    r = client.get("/api/metrics/ai", headers=headers)
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["available"] is True
    assert d["summary_stats"]["rejected"] == 1
    assert d["usage"]["total_tokens"] == 580
    assert d["latency_p95_ms"]["summary"] == 700


def test_ai_metrics_endpoint_degrades_when_ai_down(client, env, monkeypatch):
    headers, _, _ = setup_admin(client)
    import nvr_api.tool_gateway.media_client as mc
    monkeypatch.setattr(mc, "ai_llm_stats", lambda timeout=1.5: {})
    d = client.get("/api/metrics/ai", headers=headers).json()["data"]
    assert d["available"] is False and d["llm"] == {}


def test_ai_metrics_requires_config_capability(client, env):
    headers, _, _ = setup_admin(client)
    create_user_with_grants(env, username="op_ai_metrics", role="operator", grants={})
    tok = login(client, username="op_ai_metrics", password="User@1234")
    oh = auth_headers(tok["access_token"])
    # operator 具备 config 能力 → 允许查看；admin 也允许
    r = client.get("/api/metrics/ai", headers=oh)
    assert r.status_code == 200
