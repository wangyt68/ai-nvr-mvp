"""高危三要素护栏（FR-16 / M2 一票否决）。

三要素：admin + 二次确认文字「确认执行」+ 已展示影响的 dry_run_token；
取消零副作用；结果与拒绝均写不可篡改审计（risk_level=high）。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from shared.constants import (
    ACTOR_HUMAN, CAP_ADMIN, CONFIRM_TEXT_REQUIRED, HIGH_RISK_TOOLS, RISK_HIGH,
)
from shared.error_codes import message_for
from shared.utils import canonical_json, now_ms

from nvr_api.audit.service import append_audit
from nvr_api.auth.passwords import (
    check_password_reuse, hash_password, record_password_history,
    validate_password_strength,
)
from nvr_api.common import NvrError, canonical_params
from nvr_api.permission.rbac import Actor
from nvr_api.tool_gateway import media_client
from nvr_api.tool_gateway.gateway import ToolResult, _fail
from nvr_api.tool_gateway.tokens import consume_token, create_token, load_token

HIGH_RISK_LABELS = {
    "record.delete": "删除录像",
    "storage.format": "格式化硬盘",
    "record.set_all_off": "关闭全部录像",
    "system.factory_reset": "恢复出厂设置",
    "auth.change_password": "修改账号密码",
}


def _audit(con: sqlite3.Connection, *, actor: Actor, tool: str, params: dict,
           result: str, confirm_status: str, request_id: str,
           target: str = "") -> None:
    append_audit(
        con, actor=actor.user_id, actor_type=ACTOR_HUMAN, ts=now_ms(),
        action=tool, target=target, params=canonical_params(params),
        risk_level=RISK_HIGH, result=result, confirm_status=confirm_status,
        request_id=request_id, ai_session_id=None,
    )


def _visible_params(tool: str, params: dict) -> dict:
    """影响清单只绑定非敏感、影响范围相关参数（密码等不参与摘要，避免明文入凭据/审计）。"""
    if tool == "auth.change_password":
        return {"user_id": params.get("user_id")} if params.get("user_id") else {}
    return {k: v for k, v in params.items()
            if str(k).lower() not in ("old_password", "new_password", "confirm_text",
                                      "dry_run_token", "password")}


def _impact_digest(tool: str, params: dict, impact: dict) -> str:
    return canonical_json({
        "tool": tool,
        "params": canonical_json(_visible_params(tool, params)),
        "affected_channels": impact.get("affected_channels", []),
    })


def compute_impact(con: sqlite3.Connection, tool: str, params: dict) -> dict[str, Any]:
    """只计算影响清单，不产生副作用；数据量标注估算。"""
    all_ids = [int(r[0]) for r in con.execute("SELECT id FROM channels ORDER BY id").fetchall()]
    now = now_ms()
    if tool == "auth.change_password":
        target_uid = int(params.get("user_id") or 0)
        return {
            "operation": tool, "affected_channels": [],
            "time_range": {}, "data_volume": "无录像数据影响",
            "detail_list": [{"action": "修改密码哈希", "user_id": target_uid or "当前登录用户"}],
            "dry_run_token": "",
        }
    if tool == "storage.format":
        volume = "估算：整块存储全部录像将被清除且不可恢复"
        try:
            st = media_client.get_storage()
            if isinstance(st, dict) and st.get("capacity_gb"):
                volume = f"估算：约 {st['capacity_gb']} GB 全盘数据将被清除"
        except NvrError:
            pass
        return {
            "operation": tool, "affected_channels": all_ids,
            "time_range": {"start": 0, "end": now}, "data_volume": volume,
            "detail_list": [{"channel_id": c, "effect": "全部录像分片清除"} for c in all_ids],
            "dry_run_token": "",
        }
    if tool == "system.factory_reset":
        return {
            "operation": tool, "affected_channels": all_ids,
            "time_range": {"start": 0, "end": now},
            "data_volume": "估算：清空通道/策略/布防/事件配置；保留用户账号与只追加审计",
            "detail_list": [{"item": t} for t in ("channels", "record_plans", "event_rules",
                                                  "events", "user_channel_grants")],
            "dry_run_token": "",
        }
    # record.delete / record.set_all_off
    cids = params.get("channel_ids")
    affected = sorted({int(c) for c in cids}) if cids else all_ids
    tr = params.get("time_range") or {"start": 0, "end": now}
    rows = con.execute(
        "SELECT id,name FROM channels WHERE id IN (" + ",".join("?" for _ in affected) + ")",
        affected,
    ).fetchall() if affected else []
    by_id = {int(r["id"]): r["name"] for r in rows}
    detail = [{"channel_id": c, "name": by_id.get(c, ""),
               "effect": "删除录像分片" if tool == "record.delete" else "停止全部通道录像"}
              for c in affected]
    return {
        "operation": tool, "affected_channels": affected,
        "time_range": {"start": int(tr["start"]), "end": int(tr["end"])},
        "data_volume": f"估算：涉及 {len(affected)} 路通道，按所选时段计算（未实际统计磁盘占用）",
        "detail_list": detail, "dry_run_token": "",
    }


def dry_run(tool: str, params: dict, *, actor: Actor, request_id: str,
            auth_session_id: str = "") -> ToolResult:
    if tool not in HIGH_RISK_TOOLS:
        return _fail("TOOL_NOT_ALLOWED", message="非高危工具，请走普通工具入口")
    params = params or {}
    from nvr_api.common import transaction
    with transaction() as con:
        # 要素一：管理员
        if not (actor.is_admin and CAP_ADMIN in actor.capabilities):
            _audit(con, actor=actor, tool=tool, params=params, result="blocked",
                   confirm_status="denied", request_id=request_id)
            return _fail("FORBIDDEN", message=message_for("FORBIDDEN") +
                         " 高危操作仅管理员可预览影响", audited=True)
        impact = compute_impact(con, tool, params)
        token = create_token(
            con, user_id=actor.user_id, auth_session_id=auth_session_id,
            kind="dry_run", tool=tool,
            impact_digest=_impact_digest(tool, params, impact),
            payload={"tool": tool, "params": params, "impact": impact},
        )
        impact["dry_run_token"] = token
        append_audit(
            con, actor=actor.user_id, actor_type=ACTOR_HUMAN, ts=now_ms(),
            action=f"{tool}.dry_run", target=",".join(map(str, impact["affected_channels"])),
            params=canonical_params(params), risk_level=RISK_HIGH,
            result="success", confirm_status="pending", request_id=request_id,
        )
        return ToolResult(ok=True, data=impact, status="DRY_RUN_REQUIRED",
                          message="影响清单已生成，取消无任何副作用")


def execute(tool: str, params: dict, *, confirm_text: str | None,
            dry_run_token: str, actor: Actor, request_id: str,
            auth_session_id: str = "") -> ToolResult:
    """高危执行：三要素缺一即拒绝/拦截并写审计，成功亦写审计。"""
    if tool not in HIGH_RISK_TOOLS:
        return _fail("TOOL_NOT_ALLOWED", message="非高危工具")
    params = params or {}
    from nvr_api.common import transaction
    with transaction() as con:
        # 要素一：admin
        if not (actor.is_admin and CAP_ADMIN in actor.capabilities):
            _audit(con, actor=actor, tool=tool, params=params, result="blocked",
                   confirm_status="denied", request_id=request_id)
            return _fail("FORBIDDEN", message="当前账号无高危操作权限，请联系管理员", audited=True)
        # 要素二：二次确认文字
        if confirm_text != CONFIRM_TEXT_REQUIRED:
            _audit(con, actor=actor, tool=tool, params=params, result="blocked",
                   confirm_status="denied", request_id=request_id)
            return _fail("HIGH_RISK_BLOCKED",
                         message=f"二次确认文字须为「{CONFIRM_TEXT_REQUIRED}」，已取消，未做任何更改",
                         audited=True)
        # 要素三：dry-run 影响预览令牌（一次性、绑定发起人/会话/影响清单摘要）
        tok = load_token(con, dry_run_token, kind="dry_run")
        if (tok is None or int(tok["user_id"]) != actor.user_id or tok["tool"] != tool
                or int(tok["expires_at"]) < now_ms() or tok["status"] != "unused"
                or (auth_session_id and tok["auth_session_id"] not in (None, auth_session_id))):
            _audit(con, actor=actor, tool=tool, params=params, result="blocked",
                   confirm_status="denied", request_id=request_id)
            return _fail("DRY_RUN_REQUIRED", message="需先完成 dry-run 影响预览，或使用已失效的令牌",
                         audited=True)
        try:
            payload = json.loads(tok["payload_json"] or "{}")
        except (ValueError, TypeError):
            payload = {}
        token_params = payload.get("params") or {}
        # 前端按 §8.4 只发 {confirm_text, dry_run_token} 时不带 params → 以 dry-run 预览的
        # params 为准执行；若显式携带 params，必须与预览时一致（非敏感可见部分），防偷换目标。
        if params:
            if canonical_json(_visible_params(tool, params)) != canonical_json(
                    _visible_params(tool, token_params)):
                _audit(con, actor=actor, tool=tool, params=params, result="blocked",
                       confirm_status="denied", request_id=request_id)
                return _fail("DRY_RUN_REQUIRED",
                             message="执行参数与已确认的影响预览清单不一致，请重新 dry-run 预览",
                             audited=True)
            effective_params = {**token_params, **params}
        else:
            effective_params = dict(token_params)
        impact = compute_impact(con, tool, effective_params)
        digest = _impact_digest(tool, effective_params, impact)
        if tok["impact_digest"] != digest:
            _audit(con, actor=actor, tool=tool, params=effective_params, result="blocked",
                   confirm_status="denied", request_id=request_id)
            return _fail("DRY_RUN_REQUIRED", message="影响清单已变化，请重新 dry-run 预览",
                         audited=True)
        consume_token(con, dry_run_token, "used")
        try:
            data = _do_execute(con, tool, effective_params, actor, request_id)
        except NvrError as ne:
            _audit(con, actor=actor, tool=tool, params=effective_params, result="failed",
                   confirm_status="confirmed", request_id=request_id)
            return _fail(ne.code, message=ne.message, audited=True)
        _audit(con, actor=actor, tool=tool,
               params={**effective_params, "dry_run_token_consumed": True},
               result="success", confirm_status="confirmed", request_id=request_id,
               target=",".join(map(str, impact["affected_channels"])))
        return ToolResult(ok=True, data={"tool": tool, "executed": True, **data},
                          message=f"{HIGH_RISK_LABELS[tool]}已执行并记入审计")


def _do_execute(con: sqlite3.Connection, tool: str, params: dict,
                actor: Actor, request_id: str) -> dict[str, Any]:
    ts = now_ms()
    if tool == "record.delete":
        res = media_client.control("record_delete", params)
        return {"upstream": res}
    if tool == "storage.format":
        res = media_client.control("storage_format", params)
        return {"upstream": res}
    if tool == "record.set_all_off":
        con.execute("UPDATE record_plans SET status='disabled', updated_at=?", (ts,))
        sync = "ok"
        try:
            media_client.control("set_all_off", {"channel_ids": "all"})
        except NvrError:
            sync = "deferred"
        return {"disabled_all": True, "effective_sync": sync}
    if tool == "system.factory_reset":
        # 只追加审计表与用户账号保留；清空配置与事件（按 FK 依赖顺序）
        for table in ("events", "user_channel_grants", "record_plans", "event_rules", "channels"):
            con.execute(f"DELETE FROM {table}")
        return {"reset_tables": ["events", "user_channel_grants", "record_plans",
                                 "event_rules", "channels"],
                "audit_preserved": True}
    if tool == "auth.change_password":
        from nvr_api.auth.service import user_public_info
        from nvr_api.common import get_config_int
        target_uid = int(params.get("user_id") or actor.user_id)
        row = con.execute("SELECT * FROM users WHERE id=?", (target_uid,)).fetchone()
        if row is None:
            raise NvrError("INVALID_PARAM", message="目标用户不存在")
        new_pwd = str(params.get("new_password") or "")
        validate_password_strength(new_pwd, get_config_int(con, "auth.password_min_length", 8))
        check_password_reuse(con, target_uid, new_pwd)
        if target_uid == actor.user_id:
            from nvr_api.auth.passwords import verify_password
            if not verify_password(row["password_hash"], str(params.get("old_password") or "")):
                raise NvrError("UNAUTHORIZED", message="原密码不正确")
        h = hash_password(new_pwd)
        con.execute(
            "UPDATE users SET password_hash=?, must_change_password=0, password_changed_at=?, "
            "failed_login_count=0, locked_until=NULL, updated_at=? WHERE id=?",
            (h, ts, ts, target_uid),
        )
        record_password_history(con, target_uid, h)
        return {"user": user_public_info(con, target_uid), "password_changed": True}
    raise NvrError("TOOL_NOT_ALLOWED")
