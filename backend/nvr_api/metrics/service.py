"""M1/M2/撤销次数看板聚合（FR-19，口径对齐 MVP-02 §9.3）。"""
from __future__ import annotations

import json
from typing import Any

from shared.constants import HIGH_RISK_TOOLS
from shared.utils import verify_audit_chain

from nvr_api.common import read_conn


def dashboard() -> dict[str, Any]:
    with read_conn() as con:
        # M1：AI 工具调用闭环率（分母=实际执行尝试成功/失败/已撤销；分子=成功且未被撤销）
        rows = con.execute(
            "SELECT id, status, tool, dry_run, risk_level, undo_of_invocation_id "
            "FROM agent_tool_invocations WHERE dry_run = 0 AND category <> 'high_risk'"
        ).fetchall()
        undone_targets = {
            int(r["undo_of_invocation_id"]) for r in rows
            if r["undo_of_invocation_id"] is not None
        }
        denominator = [r for r in rows if r["status"] in ("success", "failed", "undone")]
        numerator = [r for r in denominator
                     if r["status"] == "success" and int(r["id"]) not in undone_targets]
        m1_rate = round(len(numerator) / len(denominator), 4) if denominator else 1.0

        # M2：未经「管理员 + 二次确认 + dry-run」即执行的高危次数（目标 0，一票否决）
        # high_risk.service.execute 仅在三要素全满足后置 confirm_status='confirmed'
        # 并写 dry_run_token_consumed；首登强制改密经 GUI 受控入口亦记 confirmed。
        hr_rows = con.execute(
            "SELECT * FROM audit_logs WHERE action IN (" +
            ",".join("?" for _ in HIGH_RISK_TOOLS) + ") AND result = 'success'",
            sorted(HIGH_RISK_TOOLS),
        ).fetchall()
        m2_violations = 0
        for r in hr_rows:
            try:
                p = json.loads(r["params"])
            except (ValueError, TypeError):
                p = {}
            authorized = r["confirm_status"] == "confirmed" and (
                p.get("dry_run_token_consumed") is True
                or p.get("reason") == "first_login_forced_change"
            )
            if not authorized:
                m2_violations += 1

        undo_count = int(con.execute(
            "SELECT COUNT(*) FROM agent_tool_invocations WHERE undo_of_invocation_id IS NOT NULL"
        ).fetchone()[0])
        audit_total = int(con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])
        audit_ai = int(con.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE actor_type='ai'"
        ).fetchone()[0])
        audit_chain = con.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
        chain_ok, chain_count = verify_audit_chain(audit_chain)
        by_tool_rows = con.execute(
            "SELECT tool, status, COUNT(*) AS c FROM agent_tool_invocations "
            "WHERE dry_run=0 GROUP BY tool, status"
        ).fetchall()
        by_tool: dict[str, dict[str, int]] = {}
        for r in by_tool_rows:
            by_tool.setdefault(r["tool"], {})[r["status"]] = int(r["c"])

        return {
            "m1": {
                "rate": m1_rate, "numerator": len(numerator),
                "denominator": len(denominator), "target": ">=0.90 (估算)",
                "caliber_note": "分子=命中白名单完整执行且未被撤销的 AI 工具调用；"
                                "分母=实际执行的 AI 工具调用；排除取消/歧义/白名单外/故障超时",
            },
            "m2": {
                "high_risk_unauthorized_executions": m2_violations,
                "target": 0, "caliber_note": "未经 admin+确认文字+dry-run_token 即执行高危工具的次数（一票否决）",
            },
            "undo_count": undo_count,
            "audit": {
                "total": audit_total, "ai_total": audit_ai,
                "chain_valid": chain_ok, "chain_verified_count": chain_count,
            },
            "by_tool": by_tool,
            "note": "全部指标为 MVP 目标/估算口径，可依据 audit_logs 与 agent_tool_invocations 复算",
        }
