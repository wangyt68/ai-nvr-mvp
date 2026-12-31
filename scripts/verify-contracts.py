#!/usr/bin/env python
"""Phase 3/4 契约一致性自检：验证三进程可导入、TOOL_REGISTRY 唯一真源、数据库与契约对齐。"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))


def _collect_route_paths(routes, out: set[str] | None = None) -> set[str]:
    """收集已挂载路由路径，兼容 FastAPI 0.170+ 的 `_IncludedRouter` 惰性嵌套结构。"""
    out = set() if out is None else out
    for route in routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            out.add(path)
        nested = getattr(route, "routes", None)
        if not nested:
            original = getattr(route, "original_router", None)
            nested = getattr(original, "routes", None) if original is not None else None
        if nested:
            _collect_route_paths(nested, out)
    return out


def main() -> int:
    errors: list[str] = []
    checks: list[str] = []

    # 1. shared 唯一真源
    from shared.schemas import ApiResponse, TOOL_REGISTRY, tool_schemas_for_ai
    from shared.constants import ALLOWED_TOOLS, HIGH_RISK_TOOLS
    from shared.db import init_db
    assert set(TOOL_REGISTRY) == set(ALLOWED_TOOLS), "工具注册表与白名单不一致"
    assert not (set(TOOL_REGISTRY) & HIGH_RISK_TOOLS), "高危工具混入 AI 白名单"
    assert len(tool_schemas_for_ai()) == 11
    checks.append("shared/ TOOL_REGISTRY=11 且与白名单一致、无高危工具")

    # 2. 三进程模块可导入
    for mod in ("media_daemon.main", "nvr_api.main", "ai_agent.main"):
        try:
            importlib.import_module(mod)
            checks.append(f"import OK: {mod}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"import FAIL: {mod}: {type(exc).__name__}: {exc}")

    # 3. 数据库可执行（内存库）
    try:
        import sqlite3
        con = sqlite3.connect(":memory:")
        con.executescript((ROOT / "sql" / "database.sql").read_text(encoding="utf-8"))
        tabs = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        assert len(tabs) >= 15
        checks.append(f"database.sql 可执行，{len(tabs)} 张表")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"database.sql FAIL: {exc}")

    # 4. 统一返回体契约
    r = ApiResponse.ok({"k": "v"})
    assert r.code == "OK" and r.status == "SUCCEEDED"
    checks.append("ApiResponse 统一返回体 OK")

    # 5. P1 证据层契约（与 TOOL_REGISTRY=11 严格隔离）
    from shared.evidence_schema import UNIFIED_EVENT_TYPES, normalize_event_type
    from shared.schemas.evidence_tools import EVIDENCE_TOOL_REGISTRY
    assert len(EVIDENCE_TOOL_REGISTRY) == 6
    assert sum(1 for s in EVIDENCE_TOOL_REGISTRY.values() if s.readonly) == 5
    assert not (set(TOOL_REGISTRY) & set(EVIDENCE_TOOL_REGISTRY))
    assert normalize_event_type("121201") == "motion" and len(UNIFIED_EVENT_TYPES) >= 10
    importlib.import_module("nvr_api.evidence.service")
    importlib.import_module("nvr_api.evidence.router")
    for route_mod in ("insights_ops", "incidents", "investigate", "rules", "skills", "high_risk_sim"):
        importlib.import_module(f"nvr_api.routers.{route_mod}")
    importlib.import_module("media_daemon.device_access.gb28181")
    with sqlite3.connect(":memory:") as c:
        c.executescript((ROOT / "sql" / "database.sql").read_text(encoding="utf-8"))
        tabs = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"device_channels", "events_v2", "evidence_packs"} <= tabs
    nvr_app = importlib.import_module("nvr_api.main").app
    route_paths = _collect_route_paths(nvr_app.routes)
    assert {"/api/evidence/cameras", "/api/evidence/events/ingest",
            "/api/incidents", "/api/rules/{kind}/{channel_id}/versions",
            "/api/skills"} <= route_paths
    checks.append("P1 证据层：6 独立工具(5只读+1提案) + 统一事件枚举 + 3 新表 + /api/evidence 路由已挂载")

    print("\n".join("[PASS] " + c for c in checks))
    if errors:
        print("\n".join("[FAIL] " + e for e in errors))
        return 1
    print("\nALL_CONTRACT_CHECKS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
