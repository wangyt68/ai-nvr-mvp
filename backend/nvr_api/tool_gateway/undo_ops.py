"""ToolGateway 撤销逻辑（按快照归属校验 + 快照恢复 + 撤销审计）。

拆自 gateway.py 以便独立审阅；调用方仍通过 `ToolGateway.undo / undo_candidates` 使用，
行为与拆分前一致：仅本人仍有效的 active 快照可撤销，撤销本身写入审计链。
"""
from __future__ import annotations

import json
from typing import Any

from shared.constants import RISK_MEDIUM, STATUS_UNDONE
from shared.schemas.api import Receipt
from shared.utils import canonical_json, now_ms

from nvr_api.config_svc import service as cfg


def undo_candidates_for(gw, limit: int = 10) -> list[dict[str, Any]]:
    """当前用户仍可撤销的快照列表（最近优先，不修改任何状态）。"""
    try:
        n = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        n = 10
    rows = gw.con.execute(
        "SELECT id, snapshot_id, tool, snapshot_entity, target_channels_json, "
        "created_at, snapshot_expires_at FROM agent_tool_invocations "
        "WHERE actor_user_id = ? AND snapshot_status = 'active' "
        "AND snapshot_id IS NOT NULL "
        "AND (snapshot_expires_at IS NULL OR snapshot_expires_at >= ?) "
        "ORDER BY id DESC LIMIT ?",
        (gw.actor.user_id, now_ms(), n),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            channels = [int(x) for x in json.loads(r["target_channels_json"] or "[]")]
        except (TypeError, ValueError):
            channels = []
        out.append({
            "snapshot_id": str(r["snapshot_id"]),
            "tool": str(r["tool"]),
            "entity": str(r["snapshot_entity"] or ""),
            "channel_ids": channels,
            "created_at": int(r["created_at"] or 0),
            "expires_at": int(r["snapshot_expires_at"] or 0),
        })
    return out


def perform_undo(gw, snapshot_id: str):
    """按快照撤销并返回 ToolResult；内部延迟导入 gateway 以避免循环依赖。"""
    from .gateway import ToolResult, _fail

    now = now_ms()
    # 「撤销上一步」：未指定 snapshot_id 时取发起人最近一条仍有效的 active 快照
    if not snapshot_id:
        latest = gw.con.execute(
            "SELECT snapshot_id FROM agent_tool_invocations WHERE actor_user_id = ? "
            "AND snapshot_status = 'active' AND snapshot_id IS NOT NULL "
            "AND (snapshot_expires_at IS NULL OR snapshot_expires_at >= ?) "
            "ORDER BY id DESC LIMIT 1",
            (gw.actor.user_id, now),
        ).fetchone()
        if latest is not None:
            snapshot_id = str(latest["snapshot_id"])
    row = (
        gw.con.execute(
            "SELECT * FROM agent_tool_invocations WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        if snapshot_id else None
    )
    if (row is None or int(row["actor_user_id"]) != gw.actor.user_id
            or row["snapshot_status"] != "active"
            or (row["snapshot_expires_at"] is not None and int(row["snapshot_expires_at"]) < now)):
        gw.audit(action="undo", target=f"snapshot:{snapshot_id}",
                 params={"snapshot_id": snapshot_id}, risk_level=RISK_MEDIUM, result="rejected")
        return _fail("UNDO_UNAVAILABLE", details={"snapshot_id": snapshot_id})
    entity = row["snapshot_entity"]
    before = json.loads(row["snapshot_before_json"] or "[]")
    restored = []
    try:
        for item in before:
            cid = int(item["id"])
            if entity == "channel":
                cfg.restore_channel_snapshot(gw.con, item)
            elif entity == "record_plan":
                cfg.restore_plan_snapshot(gw.con, item)
            elif entity == "event_rule":
                cfg.restore_rule_snapshot(gw.con, item)
            else:
                raise ValueError("unsupported snapshot entity")
            restored.append(cid)
    except Exception:
        gw.audit(action="undo", target=f"snapshot:{snapshot_id}",
                 params={"snapshot_id": snapshot_id}, risk_level=RISK_MEDIUM, result="failed")
        return _fail("INTERNAL_ERROR", message="撤销失败，请在传统界面手动调整")
    gw.con.execute(
        "UPDATE agent_tool_invocations SET snapshot_status='undone', status='undone', "
        "undone_at=?, updated_at=? WHERE id=?", (now, now, row["id"]),
    )
    cur = gw.con.execute(
        "INSERT INTO agent_tool_invocations(request_id,agent_session_id,auth_session_id,"
        "actor_user_id,tool,category,risk_level,capability,params_json,target_channels_json,"
        "status,undo_of_invocation_id,created_at,updated_at,undone_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,'undone',?,?,?,?)",
        (gw.request_id, gw.agent_session_id, gw.actor.auth_session_id or None,
         gw.actor.user_id, f"undo:{row['tool']}", "config", "medium", "config",
         canonical_json({"snapshot_id": snapshot_id}), canonical_json(restored),
         row["id"], now, now, now),
    )
    undo_inv_id = int(cur.lastrowid)
    gw.audit(action=f"undo:{row['tool']}", target=f"snapshot:{snapshot_id}",
             params={"snapshot_id": snapshot_id, "restored_channels": restored},
             risk_level=RISK_MEDIUM, result="undone", confirm_status="confirmed",
             invocation_id=undo_inv_id)
    return ToolResult(ok=True, status=STATUS_UNDONE,
                      data={"snapshot_id": snapshot_id, "restored_channels": restored,
                            "undo_of_invocation_id": undo_inv_id,
                            "receipts": [Receipt(
                                action_index=0, tool=f"undo:{row['tool']}", result="undone",
                                code="OK", message="已按快照撤销", fail_fast=True,
                                audited=True, undo_available=False,
                            ).model_dump(exclude_none=True)]},
                      message="已按快照撤销")
