#!/usr/bin/env python
"""Phase 3/4 契约一致性自检：验证三进程可导入、TOOL_REGISTRY 唯一真源、数据库与契约对齐。"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))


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

    print("\n".join("[PASS] " + c for c in checks))
    if errors:
        print("\n".join("[FAIL] " + e for e in errors))
        return 1
    print("\nALL_CONTRACT_CHECKS_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
