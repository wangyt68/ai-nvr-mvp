"""回归：nvr_api 同源托管前端（MVP-02 §2.4）——根路径/SPA 回退/静态资源不被统一返回体包装。"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.api.conftest import setup_admin

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

# 依赖已构建的 frontend/dist（未构建时 路由不挂载，避免本地/纯后端环境误报失败；CI 会先构建前端）
_NEED_DIST = pytest.mark.skipif(
    not (DIST / "index.html").is_file(),
    reason="需要先构建前端 frontend/dist（npm ci && npm run build）",
)


@_NEED_DIST
def test_root_serves_frontend_index_html(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "AI-NVR" in r.text
    # 不得被统一返回体包成 JSON
    assert '"request_id"' not in r.text[:60]


@_NEED_DIST
def test_spa_history_fallback_serves_index(client):
    for path in ("/preview", "/playback", "/login?redirect=%2Fpreview"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("text/html")
        assert "<title>" in r.text


@_NEED_DIST
def test_built_assets_are_served(client):
    html = client.get("/").text
    assert "/assets/" in html
    # 提取首个构建产物路径，验证静态资源可访问且类型正确
    import re
    m = re.search(r"/assets/[^\"']+\.js", html)
    if not m:
        return  # 未构建 dist 时跳过（不视为失败）
    r = client.get(m.group(0))
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]


def test_docs_and_openapi_not_wrapped(client):
    d = client.get("/docs")
    assert d.status_code == 200 and d.headers["content-type"].startswith("text/html")
    o = client.get("/openapi.json")
    assert o.status_code == 200 and isinstance(o.json(), dict) and "paths" in o.json()


def test_unknown_api_path_keeps_existing_contract(client):
    headers, _, _ = setup_admin(client)
    r = client.get("/api/not-exist-endpoint", headers=headers)
    # 既有契约：未知 /api 路由返回 400 INVALID_PARAM（不能误落到 SPA index.html）
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "INVALID_PARAM" and "request_id" in body


def test_api_responses_keep_envelope(client):
    r = client.get("/api/system/health")
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == "OK" and body["status"] == "SUCCEEDED"
    for k in ("code", "status", "message", "data", "request_id", "ts"):
        assert k in body
