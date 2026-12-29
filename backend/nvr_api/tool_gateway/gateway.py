"""★ 受控工具网关（MVP-02 §7.2 最终裁决点）。

执行顺序：白名单强校验 → Pydantic Schema 强校验 → 目标通道存在性/范围校验
→ 以发起人身份重算 RBAC + 数据范围二次校验 → 风险三级护栏 → 幂等
→ 执行（失败即停 + 中风险快照）→ 逐条回执 → 100% 审计落库（actor_type=ai|human）。
AI 与前端均不可绕过本网关；风险等级只查 TOOL_REGISTRY 静态配置。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from shared.constants import (
    ACTOR_AI, ACTOR_HUMAN, CAP_CONFIG, CAP_PLAYBACK, CAP_PREVIEW,
    CONFIRM_TEXT_REQUIRED, DEFAULT_IDEMPOTENCY_TTL_HOURS, DEFAULT_PAGE_SIZE,
    DEFAULT_SNAPSHOT_MAX_PER_USER, DEFAULT_SNAPSHOT_RETENTION_DAYS,
    HIGH_RISK_TOOLS, MAX_EVENT_QUERY_SPAN_DAYS,
    RISK_MEDIUM, STATUS_CONFIRM_REQUIRED, STATUS_DRY_RUN_REQUIRED,
    STATUS_PARTIAL_SUCCESS, STATUS_SUCCEEDED, STATUS_UNDONE,
)
from shared.error_codes import http_status_for, message_for
from shared.schemas.api import ApiResponse, Receipt
from shared.schemas.tool_registry import TOOL_REGISTRY, get_tool_spec, validate_params
from shared.utils import canonical_json, new_id, now_ms

from nvr_api.audit.service import append_audit
from nvr_api.common import NvrError, canonical_params, err
from nvr_api.config_svc import service as cfg
from nvr_api.permission.rbac import Actor, authorized_channels, authorize_tool
from nvr_api.tool_gateway import media_client
from nvr_api.tool_gateway.impact import build_confirm_diff
from nvr_api.tool_gateway.tokens import (
    acquire_idempotency, consume_token, create_token, finish_idempotency, load_token,
)


@dataclass
class ToolResult:
    ok: bool
    code: str = "OK"
    status: str = STATUS_SUCCEEDED
    data: Any = None
    message: str | None = None
    details: Any = None
    audited: bool = True
    receipts: list[dict] = field(default_factory=list)

    def to_response(self, request: Request | None) -> JSONResponse:
        if not self.ok:
            return err(
                request, self.code, status=self.status, message=self.message,
                details=self.details, data=self.data, audited=self.audited,
            )
        return JSONResponse(
            status_code=200,
            content=ApiResponse.ok(
                data=self.data, status=self.status, message=self.message or "操作成功",
                request_id=getattr(getattr(request, "state", None), "request_id", ""),
                ts=now_ms(), audited=self.audited,
            ).model_dump(exclude_none=True),
        )


def _fail(code: str, *, message: str | None = None, status: str | None = None,
          details: Any = None, data: Any = None, audited: bool = True) -> ToolResult:
    return ToolResult(ok=False, code=code, status=status or "REJECTED",
                      message=message, details=details, data=data, audited=audited)


# 查询类工具（结果面向用户展示为卡片 E 结构化表格，MVP-02 §8.6）
QUERY_TOOL_NAMES = frozenset({
    "channel.list", "device.status", "storage.status", "event.query", "record.query",
})


def build_query_result(tool: str, data: Any) -> dict[str, Any] | None:
    """把查询类工具的 data 归一化为 QueryResult（columns/rows/caliber_note）。

    - 列名保留英文字段键，由前端映射中文表头与枚举值；
    - 行仅保留展示所需字段（不回传凭据 / 流地址等敏感字段）；
    - 非查询类工具返回 None。
    """
    if tool not in QUERY_TOOL_NAMES or not isinstance(data, dict):
        return None
    # 工具已自带表格（event.query）→ 原样使用
    if isinstance(data.get("query_result"), dict):
        return data["query_result"]

    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    note = ""
    if tool == "channel.list":
        columns = ["id", "name", "group", "status", "protocol", "ip"]
        for c in data.get("channels") or []:
            if isinstance(c, dict):
                rows.append({k: c.get(k) for k in columns})
        note = "仅列出当前账号数据范围内的通道"
    elif tool == "device.status":
        columns = ["id", "name", "status", "recording"]
        for c in data.get("channels") or []:
            if isinstance(c, dict):
                rows.append({k: c.get(k) for k in columns})
        note = (f"共 {int(data.get('total') or 0)} 路：在线 {int(data.get('online') or 0)} 路，"
                f"离线 {int(data.get('offline') or 0)} 路")
    elif tool == "storage.status":
        columns = ["capacity_gb", "free_gb", "usable_record_hours", "warning"]
        rows = [{k: data.get(k) for k in columns}]
        note = str(data.get("caliber_note") or "剩余可录时长按当前码率与剩余空间估算")
    elif tool == "record.query":
        columns = ["channel_id", "start", "end", "size_bytes"]
        for s in data.get("segments") or []:
            if isinstance(s, dict):
                rows.append({k: s.get(k) for k in columns})
        note = "仅列出当前账号数据范围内的录像分片；起止时间为毫秒级时间戳"
    return {"tool": tool, "columns": columns, "rows": rows,
            "caliber_note": note, "audited": True}


class ToolGateway:
    """在调用方已开启的事务上执行所有工具调用，保证网关裁决与写入原子一致。"""

    def __init__(self, con: sqlite3.Connection, actor: Actor, *,
                 request_id: str = "", agent_session_id: str | None = None,
                 source: str = "human") -> None:
        self.con = con
        self.actor = actor
        self.request_id = request_id
        self.agent_session_id = agent_session_id
        self.source = source if source in ("ai", "human") else "human"
        self.actor_type = ACTOR_AI if self.source == "ai" else ACTOR_HUMAN

    # ---------- 审计 ----------
    def audit(self, *, action: str, target: str = "", params: Any = None,
              risk_level: str = "low", result: str = "success",
              confirm_status: str = "none", invocation_id: int | None = None) -> int:
        return append_audit(
            self.con, actor=self.actor.user_id, actor_type=self.actor_type,
            ts=now_ms(), action=action, target=target, params=params,
            risk_level=risk_level, result=result, confirm_status=confirm_status,
            request_id=self.request_id, ai_session_id=self.agent_session_id,
            invocation_id=invocation_id,
        )

    # ---------- 幂等包装 ----------
    def _invoke_idempotent(self, endpoint: str, key: str | None,
                           req_hash: str, fn) -> ToolResult:
        if not key:
            return fn()
        hit, cached = acquire_idempotency(
            self.con, key=key, user_id=self.actor.user_id, endpoint=endpoint,
            request_hash=req_hash,
            ttl_sec=DEFAULT_IDEMPOTENCY_TTL_HOURS * 3600,
        )
        if hit:
            if cached:
                return ToolResult(ok=True, data=json.loads(cached), status=STATUS_SUCCEEDED,
                                  message="命中幂等缓存")
            return _fail("INVALID_PARAM", message="请求正在处理中，请勿重复提交")
        res = fn()
        finish_idempotency(self.con, key, res.data if res.ok else {"error": res.code})
        return res

    # ---------- 单工具调用 ----------
    def invoke(self, tool: str, params: dict[str, Any], *, dry_run: bool = False,
               idempotency_key: str | None = None, confirm_token: str | None = None,
               skip_medium_confirm: bool = False) -> ToolResult:
        def _run() -> ToolResult:
            return self._invoke_once(tool, params, dry_run=dry_run,
                                     confirm_token=confirm_token,
                                     skip_medium_confirm=skip_medium_confirm)
        body_hash = canonical_json({"tool": tool, "params": canonical_params(params),
                                    "dry_run": dry_run})
        return self._invoke_idempotent("agent.tools.invoke", idempotency_key, body_hash, _run)

    def _invoke_once(self, tool: str, params: dict[str, Any], *, dry_run: bool,
                     confirm_token: str | None, skip_medium_confirm: bool) -> ToolResult:
        safe_params = canonical_params(params)
        # 1. 白名单强校验（5 高危工具不在 AI 注册表，也不允许经网关绕过 GUI）
        spec = get_tool_spec(tool)
        if spec is None:
            code = "HIGH_RISK_BLOCKED" if tool in HIGH_RISK_TOOLS else "TOOL_NOT_ALLOWED"
            self.audit(action=tool, target="", params=safe_params,
                       risk_level="high" if tool in HIGH_RISK_TOOLS else "low",
                       result="blocked", confirm_status="denied")
            return _fail(code, details={"tool": tool, "reason": "not_in_ai_whitelist"})

        # 2. Pydantic 强类型 Schema 校验（extra='forbid'）
        try:
            validated = validate_params(tool, params or {})
        except ValidationError as ve:
            self.audit(action=tool, params=safe_params, risk_level=spec.risk_level,
                       result="rejected")
            safe_errors = [
                {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")),
                 "type": str(e.get("type", ""))}
                for e in ve.errors(include_url=False)
            ]
            return _fail("INVALID_PARAM", details={"tool": tool, "errors": safe_errors})

        # 3. 目标通道存在性 + 时间跨度校验
        try:
            targets = self._target_channels(validated)
            self._check_span(validated)
        except NvrError as ne:
            self.audit(action=tool, params=canonical_json(validated.model_dump()),
                       risk_level=spec.risk_level, result="rejected")
            return _fail(ne.code, message=ne.message, details=ne.details)

        # 4. 发起人身份二次权限校验（最终裁决）
        try:
            authorize_tool(self.con, self.actor, spec, targets)
        except NvrError as ne:
            self.audit(action=tool, target=",".join(map(str, targets)),
                       params=canonical_json(validated.model_dump()),
                       risk_level=spec.risk_level,
                       result="blocked" if ne.code == "FORBIDDEN" else "rejected",
                       confirm_status="denied")
            return _fail(ne.code, message=ne.message, details=ne.details)

        vparams = canonical_json(validated.model_dump())
        target_str = ",".join(map(str, targets))

        # 5. dry-run：只算影响，不落任何变更
        if dry_run:
            impact = self._dry_run_impact(tool, validated, targets)
            self.audit(action=f"{tool}.dry_run", target=target_str, params=vparams,
                       risk_level=spec.risk_level, result="success")
            return ToolResult(ok=True, data=impact, status=STATUS_DRY_RUN_REQUIRED,
                              message="影响预览已生成，未做任何更改")

        # 6. 二次确认令牌校验（中风险批量 >1 通道）
        needs_confirm = (spec.risk_level == RISK_MEDIUM and len(targets) > 1)
        if needs_confirm and not skip_medium_confirm:
            tok = None
            if confirm_token:
                tok = load_token(self.con, confirm_token, kind="confirm")
                digest = canonical_json({"tool": tool, "params": vparams, "targets": targets})
                if (tok is None or int(tok["user_id"]) != self.actor.user_id
                        or int(tok["expires_at"]) < now_ms() or tok["status"] != "unused"
                        or tok["tool"] != tool or tok["impact_digest"] != digest):
                    self.audit(action=tool, target=target_str, params=vparams,
                               risk_level=spec.risk_level, result="blocked",
                               confirm_status="denied")
                    return _fail("CONFIRM_REQUIRED", message="确认凭据无效或已过期，请重新确认")
                consume_token(self.con, confirm_token, "used")
            else:
                digest = canonical_json({"tool": tool, "params": vparams, "targets": targets})
                token = create_token(
                    self.con, user_id=self.actor.user_id,
                    auth_session_id=self.actor.auth_session_id, kind="confirm",
                    tool=tool, impact_digest=digest,
                    payload={"tool": tool, "params": validated.model_dump(), "targets": targets},
                )
                inv_id = self._record_invocation(tool, spec, vparams, targets,
                                                 status="blocked", confirm_status="pending")
                self.audit(action=tool, target=target_str, params=vparams,
                           risk_level=spec.risk_level, result="blocked",
                           confirm_status="pending", invocation_id=inv_id)
                card = {
                    "risk_level": "medium", "is_admin": self.actor.is_admin,
                    "actions": [{"tool": tool, "params": validated.model_dump(),
                                 "risk_level": spec.risk_level,
                                 "target_channels": targets,
                                 "impact_channel_count": len(targets),
                                 "description": f"将执行：{tool}({validated.model_dump()})"}],
                    "confirm_text_required": None,
                    "undo_available": True, "zero_side_effect_on_cancel": True,
                    "audited": True, "confirm_token": token,
                }
                # 变更前后 diff：让确认人看到「改什么、从什么变成什么」，而非只有工具名与 JSON
                try:
                    diff = build_confirm_diff(self.con, tool, validated.model_dump(), targets)
                    if diff:
                        card["impact_diff"] = diff
                except Exception:
                    pass
                return _fail("CONFIRM_REQUIRED", status=STATUS_CONFIRM_REQUIRED,
                             data=card, message=message_for("CONFIRM_REQUIRED"))

        # 7. 记录 invocation（pending）
        inv_id = self._record_invocation(tool, spec, vparams, targets, status="pending")
        # 8. 执行
        try:
            data, receipts, snap = self._execute(tool, validated, inv_id)
        except NvrError as ne:
            ef = _ExecFailure(ne.code, ne.message or message_for(ne.code),
                              ne.details or {}, [])
            raise ef from None
        except _PartialFailure as pf:
            # 部分成功（FR-17 / E-10）：保留已执行结果与快照，后续项 not_executed
            snap_fields = {}
            if pf.snapshot is not None:
                snap_fields = {
                    "snapshot_id": pf.snapshot["snapshot_id"],
                    "snapshot_entity": pf.snapshot["entity"],
                    "snapshot_before_json": canonical_json(pf.snapshot["before"]),
                    "snapshot_after_json": canonical_json(pf.snapshot["after"]),
                    "snapshot_status": "active",
                    "snapshot_expires_at": now_ms() + DEFAULT_SNAPSHOT_RETENTION_DAYS * 86400 * 1000,
                }
                self._prune_snapshots(spec.risk_level)
            partial_info = {
                "partial": True, "applied_channels": pf.applied,
                "failed_channel_id": pf.details.get("channel_id"),
                "not_executed_channels": [x["action_index"] for x in pf.receipts
                                          if x["result"] == "not_executed"],
                "receipts": [{"action_index": x["action_index"], "result": x["result"],
                              "code": x["code"]} for x in pf.receipts],
            }
            self.con.execute(
                "UPDATE agent_tool_invocations SET status='failed', result_code=?, "
                "result_message=?, receipts_json=?, " +
                (",".join(f"{k}=?" for k in snap_fields) + "," if snap_fields else "") +
                "updated_at=? WHERE id=?",
                (["PARTIAL_FAILURE", pf.message, canonical_json(pf.receipts)]
                 + list(snap_fields.values()) + [now_ms(), inv_id]),
            )
            # 审计真实记录部分成功/未执行：主观测记录 result=failed + 逐条已应用通道
            self.audit(action=tool, target=",".join(map(str, pf.applied)),
                       params={**json.loads(vparams), "partial_result": partial_info},
                       risk_level=spec.risk_level, result="failed", invocation_id=inv_id)
            for cid in pf.applied:
                self.audit(action=tool, target=f"channel:{cid}",
                           params={"channel_id": cid, "partial_batch": True},
                           risk_level=spec.risk_level, result="success", invocation_id=inv_id)
            details = {"channel_id": pf.details.get("channel_id"),
                       "suggestion": "可重试失败通道（离线恢复后）或跳过继续，已执行项可一键撤销"}
            return _fail("PARTIAL_FAILURE", status=STATUS_PARTIAL_SUCCESS,
                         message=pf.message, details=details, data=pf.data)
        except _ExecFailure as ef:
            self.con.execute(
                "UPDATE agent_tool_invocations SET status='failed', result_code=?, "
                "result_message=?, receipts_json=?, updated_at=? WHERE id=?",
                (ef.code, ef.message, canonical_json(ef.receipts), now_ms(), inv_id),
            )
            self.audit(action=tool, target=target_str, params=vparams,
                       risk_level=spec.risk_level, result="failed", invocation_id=inv_id)
            status = STATUS_PARTIAL_SUCCESS if any(r["result"] == "success" for r in ef.receipts) else None
            code = "PARTIAL_FAILURE" if status else ef.code
            suggestions = [r.get("suggestion") for r in ef.receipts if r.get("suggestion")]
            return _fail(code, status=status, message=ef.message,
                         details={"channel_id": ef.details.get("channel_id") if ef.details else None,
                                  "suggestion": suggestions[-1] if suggestions else None},
                         data={"receipts": ef.receipts, "partial": True})

        snap_fields = {}
        if snap is not None:
            snap_fields = {
                "snapshot_id": snap["snapshot_id"],
                "snapshot_entity": snap["entity"],
                "snapshot_before_json": canonical_json(snap["before"]),
                "snapshot_after_json": canonical_json(snap["after"]),
                "snapshot_status": "active",
                "snapshot_expires_at": now_ms() + DEFAULT_SNAPSHOT_RETENTION_DAYS * 86400 * 1000,
            }
            self._prune_snapshots(spec.risk_level)
        set_clause = ",".join(f"{k}=?" for k in snap_fields) + "," if snap_fields else ""
        args = list(snap_fields.values()) + [
            "success", canonical_json(receipts), now_ms(), inv_id,
        ]
        self.con.execute(
            "UPDATE agent_tool_invocations SET " + set_clause +
            "status=?, result_code='OK', receipts_json=?, updated_at=? WHERE id=?", args,
        )
        self.audit(action=tool, target=target_str, params=vparams,
                   risk_level=spec.risk_level, result="success", invocation_id=inv_id)
        out = dict(data)
        # 查询类工具统一附带 QueryResult（卡片 E 表格化呈现；单工具调用与对话执行共用）
        qr = build_query_result(tool, out)
        if qr is not None:
            out["query_result"] = qr
        if snap is not None:
            out["snapshot_id"] = snap["snapshot_id"]
            out["undo_available"] = True
        out["receipts"] = receipts
        return ToolResult(ok=True, data=out, status=STATUS_SUCCEEDED, receipts=receipts)

    # ---------- 辅助：目标通道 / 时间跨度 ----------
    @staticmethod
    def _target_channels(validated) -> list[int]:
        d = validated.model_dump()
        if "channel_id" in d:
            return [int(d["channel_id"])]
        if "channel_ids" in d and d["channel_ids"]:
            return sorted({int(x) for x in d["channel_ids"]})
        return []

    @staticmethod
    def _check_span(validated) -> None:
        d = validated.model_dump()
        tr = d.get("time_range")
        if tr and (int(tr["end"]) - int(tr["start"])) > MAX_EVENT_QUERY_SPAN_DAYS * 86400 * 1000:
            raise NvrError("INVALID_PARAM", message=f"时间跨度不得超过 {MAX_EVENT_QUERY_SPAN_DAYS} 天（估算）")

    def _channel_rows(self, ids: list[int]) -> dict[int, sqlite3.Row]:
        if not ids:
            return {}
        ph = ",".join("?" for _ in ids)
        return {int(r["id"]): r for r in self.con.execute(
            f"SELECT * FROM channels WHERE id IN ({ph})", ids).fetchall()}

    def _record_invocation(self, tool: str, spec, params_json: str, targets: list[int],
                           *, status: str, confirm_status: str = "none") -> int:
        ts = now_ms()
        cap = spec.capability or "any"
        cur = self.con.execute(
            "INSERT INTO agent_tool_invocations(request_id,agent_session_id,auth_session_id,"
            "actor_user_id,tool,category,risk_level,capability,params_json,target_channels_json,"
            "status,confirm_status,parser_version,prompt_version,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.request_id, self.agent_session_id, self.actor.auth_session_id or None,
             self.actor.user_id, tool, spec.category, spec.risk_level, cap,
             params_json, canonical_json(targets), status, confirm_status,
             None, None, ts, ts),
        )
        return int(cur.lastrowid)

    def _prune_snapshots(self, risk_level: str) -> None:
        if risk_level != RISK_MEDIUM:
            return
        max_keep = DEFAULT_SNAPSHOT_MAX_PER_USER
        rows = self.con.execute(
            "SELECT id FROM agent_tool_invocations WHERE actor_user_id=? AND snapshot_status='active' "
            "ORDER BY created_at DESC", (self.actor.user_id,),
        ).fetchall()
        for row in rows[max_keep:]:
            self.con.execute(
                "UPDATE agent_tool_invocations SET snapshot_status='expired', updated_at=? WHERE id=?",
                (now_ms(), row["id"]),
            )

    # ---------- dry-run 影响预览 ----------
    def _dry_run_impact(self, tool: str, validated, targets: list[int]) -> dict[str, Any]:
        tr = (validated.model_dump().get("time_range") or {})
        rows = self._channel_rows(targets)
        details = [{"channel_id": cid, "name": rows[cid]["name"], "status": rows[cid]["status"]}
                   for cid in targets if cid in rows]
        return {
            "operation": tool,
            "affected_channels": targets,
            "time_range": tr,
            "data_volume": "估算：按受影响通道与时段计算，不含实际磁盘占用统计",
            "detail_list": details,
            "dry_run_token": "",
        }

    def create_dry_run_token(self, tool: str, params: dict[str, Any],
                             impact: dict[str, Any]) -> str:
        digest = canonical_json({"tool": tool, "params": canonical_json(params),
                                 "affected_channels": impact["affected_channels"]})
        return create_token(
            self.con, user_id=self.actor.user_id,
            auth_session_id=self.actor.auth_session_id, kind="dry_run",
            tool=tool, impact_digest=digest, payload={"tool": tool, "params": params},
        )

    # ---------- 执行分发 ----------
    def _execute(self, tool: str, validated, invocation_id: int):
        d = validated.model_dump()
        if tool == "channel.list":
            chans = cfg.list_channels(self.con, self.actor, d.get("filter"))
            return ({"channels": chans},
                    [self._receipt(0, tool, "success")], None)
        if tool == "device.status":
            return self._exec_device_status(tool)
        if tool == "storage.status":
            return self._exec_storage_status(tool)
        if tool == "event.query":
            res = cfg.query_events(
                self.con, self.actor, start=d["time_range"]["start"],
                end=d["time_range"]["end"], channel_ids=d.get("channel_ids"),
                type_=d.get("type"), status=d.get("status"),
                page=1, page_size=DEFAULT_PAGE_SIZE,
            )
            qr = {"tool": tool, "columns": ["id", "channel_id", "ts", "type", "severity", "ack_status", "description"],
                  "rows": res["events"], "caliber_note": "事件按 epoch ms 与通道数据范围过滤", "audited": True}
            return ({"events": res["events"], "total": res["total"], "query_result": qr},
                    [self._receipt(0, tool, "success")], None)
        if tool == "record.query":
            data = media_client.get_recordings(d["channel_id"], d["time_range"]["start"], d["time_range"]["end"])
            segments = data.get("segments", []) if isinstance(data, dict) else []
            return ({"segments": segments},
                    [self._receipt(0, tool, "success")], None)
        if tool == "preview.set_layout":
            cids = d.get("channel_ids") or []
            rows = self._channel_rows(cids)
            for cid in cids:
                if cid not in rows:
                    raise _ExecFailure("CHANNEL_NOT_FOUND", f"未找到 {cid} 号通道", {"channel_id": cid}, [])
                if rows[cid]["status"] != "online":
                    raise _ExecFailure("CHANNEL_OFFLINE", f"{cid} 号通道当前离线，无法预览",
                                       {"channel_id": cid}, [])
            urls = [media_client.stream_url(cid, user_id=self.actor.user_id,
                                            session_id=self.actor.auth_session_id)
                    for cid in cids]
            return ({"layout": d["layout"], "channel_ids": cids, "stream_urls": urls},
                    [self._receipt(0, tool, "success")], None)
        if tool == "preview.open":
            cid = d["channel_id"]
            rows = self._channel_rows([cid])
            if cid not in rows:
                raise _ExecFailure("CHANNEL_NOT_FOUND", f"未找到 {cid} 号通道", {"channel_id": cid}, [])
            if rows[cid]["status"] != "online":
                raise _ExecFailure("CHANNEL_OFFLINE", f"{cid} 号通道当前离线，无法预览",
                                   {"channel_id": cid}, [])
            return (media_client.stream_url(cid, user_id=self.actor.user_id,
                                            session_id=self.actor.auth_session_id),
                    [self._receipt(0, tool, "success")], None)
        if tool == "playback.open":
            cid = d["channel_id"]
            rows = self._channel_rows([cid])
            if cid not in rows:
                raise _ExecFailure("CHANNEL_NOT_FOUND", f"未找到 {cid} 号通道", {"channel_id": cid}, [])
            if rows[cid]["status"] != "online":
                raise _ExecFailure("CHANNEL_OFFLINE", f"{cid} 号通道当前离线，无法回放",
                                   {"channel_id": cid}, [])
            return (media_client.playback_url(cid, d["time_range"]["start"], d["time_range"]["end"],
                                              user_id=self.actor.user_id,
                                              session_id=self.actor.auth_session_id),
                    [self._receipt(0, tool, "success")], None)
        if tool == "channel.rename":
            return self._exec_channel_rename(tool, d)
        if tool == "record.set_policy":
            return self._exec_batch_config(tool, d["channel_ids"], self._apply_policy,
                                           "record_plan", d["policy"])
        if tool == "event.set_rule":
            return self._exec_batch_config(tool, d["channel_ids"], self._apply_rule,
                                           "event_rule", d["rule"])
        raise _ExecFailure("TOOL_NOT_ALLOWED", f"未实现工具 {tool}", {}, [])

    def _exec_device_status(self, tool: str):
        data = media_client.get_status()
        if isinstance(data, dict) and isinstance(data.get("channels"), list):
            scope = authorized_channels(self.con, self.actor, CAP_PREVIEW)
            chans = [c for c in data["channels"] if int(c.get("id", 0)) in scope]
            online = sum(1 for c in chans if c.get("status") == "online")
            return ({"total": len(chans), "online": online,
                     "offline": len(chans) - online, "channels": chans},
                    [self._receipt(0, tool, "success")], None)
        return (data if isinstance(data, dict) else {"raw": data},
                [self._receipt(0, tool, "success")], None)

    def _exec_storage_status(self, tool: str):
        data = media_client.get_storage()
        if not isinstance(data, dict):
            data = {"capacity_gb": 0, "free_gb": 0, "usable_record_hours": 0, "warning": False}
        warning = bool(data.get("warning", False))
        capacity = float(data.get("capacity_gb", 0) or 0)
        free = float(data.get("free_gb", 0) or 0)
        if capacity > 0 and free / capacity < 0.05:
            warning = True
        if warning:
            raise _ExecFailure("STORAGE_FULL", message_for("STORAGE_FULL"), {}, [])
        data["warning"] = warning
        data["caliber_note"] = "剩余可录时长按当前码率与剩余空间估算（目标）"
        return (data, [self._receipt(0, tool, "success")], None)

    def _exec_channel_rename(self, tool: str, d: dict):
        cid = int(d["channel_id"])
        rows = self._channel_rows([cid])
        if cid not in rows:
            raise _ExecFailure("CHANNEL_NOT_FOUND", f"未找到 {cid} 号通道", {"channel_id": cid}, [])
        if rows[cid]["status"] != "online":
            raise _ExecFailure("CHANNEL_OFFLINE", f"{cid} 号通道当前离线，无法配置",
                               {"channel_id": cid}, [])
        before = cfg.get_channel_snapshot(self.con, cid)
        cfg.update_channel(self.con, self.actor, cid, {"name": d["new_name"]})
        after = cfg.get_channel_snapshot(self.con, cid)
        snap = {"snapshot_id": new_id("snap_"), "entity": "channel",
                "before": [{**before, "id": cid}], "after": [{**after, "id": cid}]}
        return ({"channel_id": cid, "new_name": after["name"]},
                [self._receipt(0, tool, "success", snapshot_id=snap["snapshot_id"],
                               undo_available=True)], snap)

    def _apply_policy(self, cid: int, payload: dict):
        return cfg.set_policy(self.con, cid, payload, actor_id=self.actor.user_id,
                              source="ai" if self.source == "ai" else "manual")

    def _apply_rule(self, cid: int, payload: dict):
        return cfg.set_rule(self.con, cid, payload, actor_id=self.actor.user_id,
                            source="ai" if self.source == "ai" else "manual")

    def _exec_batch_config(self, tool: str, channel_ids: list[int], apply_fn,
                           entity: str, payload: dict):
        rows = self._channel_rows(channel_ids)
        receipts: list[dict] = []
        before_list, after_list = [], []
        total = len(channel_ids)
        for idx, cid in enumerate(channel_ids):
            err_code, err_msg = None, ""
            if cid not in rows:
                err_code = "CHANNEL_NOT_FOUND"
                err_msg = f"未找到 {cid} 号通道"
            elif rows[cid]["status"] != "online":
                err_code = "CHANNEL_OFFLINE"
                err_msg = f"{cid} 号通道当前离线"
            if err_code:
                # 失败即停（FR-17）：保留已成功项，后续项 not_executed
                stop_msg = (f"已执行 {idx}/{total}；{err_msg}已停止，可重试或跳过继续"
                            if idx > 0 else f"{err_msg}，未执行任何配置")
                receipts.extend(self._fail_fast_tail(idx, tool, err_code, stop_msg,
                                                     channel_ids, total))
                if idx == 0:
                    # 一条都未执行 → 保持原错误码（CHANNEL_OFFLINE/CHANNEL_NOT_FOUND）
                    raise _ExecFailure(err_code, stop_msg, {"channel_id": cid}, receipts)
                snap = (self._make_batch_snapshot(entity, before_list, after_list)
                        if after_list else None)
                snap_id = snap["snapshot_id"] if snap else None
                for r in receipts:
                    r["snapshot_id"] = snap_id
                results = [{"channel_id": a["channel_id"], "ok": True, "snapshot_id": snap_id}
                           for a in after_list]
                raise _PartialFailure(
                    err_code, stop_msg, {"channel_id": cid}, receipts,
                    data={"receipts": receipts, "results": results, "snapshot_id": snap_id,
                          "partial": True, "executed": len(after_list), "total": total,
                          "failed_channel_id": cid},
                    snapshot=snap,
                    applied=[int(a["channel_id"]) for a in after_list],
                )
            before = (cfg.get_plan_snapshot(self.con, cid) if entity == "record_plan"
                      else cfg.get_rule_snapshot(self.con, cid))
            after = apply_fn(cid, payload)
            before_list.append(before)
            after_list.append(after)
            receipts.append(self._receipt(idx, tool, "success", undo_available=True))
        # 尽力同步 media_daemon 使策略/布防生效；不可达时明确标注 deferred，不回滚 DB 配置
        sync = "ok"
        try:
            media_client.control("set_policy" if entity == "record_plan" else "set_rule",
                                 {"channel_ids": channel_ids, "payload": payload})
        except NvrError:
            sync = "deferred"
        snap = self._make_batch_snapshot(entity, before_list, after_list)
        for r in receipts:
            r["snapshot_id"] = snap["snapshot_id"]
        return ({"results": [{"channel_id": a["channel_id"], "ok": True,
                              "snapshot_id": snap["snapshot_id"]} for a in after_list],
                 "effective_sync": sync},
                receipts, snap)

    @staticmethod
    def _make_batch_snapshot(entity: str, before_list: list[dict],
                             after_list: list[dict]) -> dict:
        return {"snapshot_id": new_id("snap_"), "entity": entity,
                "before": before_list, "after": after_list}

    def _fail_fast_tail(self, fail_idx: int, tool: str, code: str, message: str,
                        channel_ids: list[int], total: int | None = None) -> list[dict]:
        out = [self._receipt(fail_idx, tool, "failed", code=code, message=message,
                             suggestion="请检查通道状态后重试，或在传统界面手动配置")]
        for i in range(fail_idx + 1, len(channel_ids)):
            out.append(self._receipt(i, tool, "not_executed", code="PARTIAL_FAILURE",
                                     message=f"前序步骤失败，按失败即停策略未执行（第 {i + 1}/{total or len(channel_ids)} 项）"))
        return out

    @staticmethod
    def _receipt(idx: int, tool: str, result: str, *, code: str = "OK", message: str = "",
                 suggestion: str | None = None, undo_available: bool = False,
                 snapshot_id: str | None = None) -> dict:
        return Receipt(
            action_index=idx, tool=tool, result=result, code=code, message=message,
            suggestion=suggestion, fail_fast=True, audited=True,
            undo_available=undo_available, snapshot_id=snapshot_id,
        ).model_dump(exclude_none=True)

    # ---------- 中风险二次确认 ----------
    def confirm(self, confirm_token: str, *, action: str = "confirm") -> ToolResult:
        tok = load_token(self.con, confirm_token, kind="confirm")
        if tok is None or int(tok["user_id"]) != self.actor.user_id or int(tok["expires_at"]) < now_ms():
            return _fail("CONFIRM_REQUIRED", message="确认凭据无效或已过期")
        if tok["status"] != "unused":
            return _fail("CONFIRM_REQUIRED", message="确认凭据已使用或已取消，不可重放")
        payload = json.loads(tok["payload_json"])
        digest = canonical_json({"tool": tok["tool"],
                                 "params": canonical_json(payload["params"]),
                                 "targets": payload["targets"]})
        if tok["impact_digest"] != digest:
            return _fail("CONFIRM_REQUIRED", message="影响清单已变化，请重新确认")
        if action == "cancel":
            consume_token(self.con, confirm_token, "cancelled")
            self.audit(action=tok["tool"], target=",".join(map(str, payload["targets"])),
                       params=payload["params"], risk_level=RISK_MEDIUM,
                       result="cancelled", confirm_status="cancelled")
            return _fail("HIGH_RISK_BLOCKED", status="REJECTED",
                         message="已取消操作，未做任何更改",
                         data={"cancelled": True, "zero_side_effect": True})
        consume_token(self.con, confirm_token, "used")
        return self.invoke(tok["tool"], payload["params"], skip_medium_confirm=True)

    # ---------- GUI 基座写操作的快照与审计 ----------
    def record_gui_snapshot(self, *, tool: str, entity: str, before: list[dict],
                            after: list[dict], targets: list[int],
                            params: dict[str, Any]) -> str:
        """传统 REST 写操作的中风险快照（供 /api/agent/undo 统一撤销）与审计。"""
        snap_id = new_id("snap_")
        ts = now_ms()
        cur = self.con.execute(
            "INSERT INTO agent_tool_invocations(request_id,agent_session_id,auth_session_id,"
            "actor_user_id,tool,category,risk_level,capability,params_json,target_channels_json,"
            "status,confirm_status,snapshot_id,snapshot_entity,snapshot_before_json,"
            "snapshot_after_json,snapshot_status,snapshot_expires_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,'config','medium','config',?,?,'success','not_required',?,?,?,?,"
            "'active',?,?,?)",
            (self.request_id, None, self.actor.auth_session_id or None, self.actor.user_id,
             tool, canonical_json(params), canonical_json(targets), snap_id, entity,
             canonical_json(before), canonical_json(after),
             ts + DEFAULT_SNAPSHOT_RETENTION_DAYS * 86400 * 1000, ts, ts),
        )
        inv_id = int(cur.lastrowid)
        self._prune_snapshots(RISK_MEDIUM)
        append_audit(
            self.con, actor=self.actor.user_id, actor_type=ACTOR_HUMAN, ts=ts,
            action=tool, target=",".join(map(str, targets)), params=canonical_params(params),
            risk_level=RISK_MEDIUM, result="success", confirm_status="not_required",
            request_id=self.request_id, invocation_id=inv_id,
        )
        return snap_id

    # ---------- 撤销（按快照归属校验） ----------
    def undo_candidates(self, limit: int = 10) -> list[dict[str, Any]]:
        """当前用户仍可撤销的快照列表（最近优先，不修改任何状态）。"""
        try:
            n = max(1, min(int(limit), 20))
        except (TypeError, ValueError):
            n = 10
        rows = self.con.execute(
            "SELECT id, snapshot_id, tool, snapshot_entity, target_channels_json, "
            "created_at, snapshot_expires_at FROM agent_tool_invocations "
            "WHERE actor_user_id = ? AND snapshot_status = 'active' "
            "AND snapshot_id IS NOT NULL "
            "AND (snapshot_expires_at IS NULL OR snapshot_expires_at >= ?) "
            "ORDER BY id DESC LIMIT ?",
            (self.actor.user_id, now_ms(), n),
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

    def undo(self, snapshot_id: str) -> ToolResult:
        now = now_ms()
        # 「撤销上一步」：未指定 snapshot_id 时取发起人最近一条仍有效的 active 快照
        if not snapshot_id:
            latest = self.con.execute(
                "SELECT snapshot_id FROM agent_tool_invocations WHERE actor_user_id = ? "
                "AND snapshot_status = 'active' AND snapshot_id IS NOT NULL "
                "AND (snapshot_expires_at IS NULL OR snapshot_expires_at >= ?) "
                "ORDER BY id DESC LIMIT 1",
                (self.actor.user_id, now),
            ).fetchone()
            if latest is not None:
                snapshot_id = str(latest["snapshot_id"])
        row = (
            self.con.execute(
                "SELECT * FROM agent_tool_invocations WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
            if snapshot_id else None
        )
        if (row is None or int(row["actor_user_id"]) != self.actor.user_id
                or row["snapshot_status"] != "active"
                or (row["snapshot_expires_at"] is not None and int(row["snapshot_expires_at"]) < now)):
            self.audit(action="undo", target=f"snapshot:{snapshot_id}", params={"snapshot_id": snapshot_id},
                       risk_level=RISK_MEDIUM, result="rejected")
            return _fail("UNDO_UNAVAILABLE", details={"snapshot_id": snapshot_id})
        entity = row["snapshot_entity"]
        before = json.loads(row["snapshot_before_json"] or "[]")
        restored = []
        try:
            for item in before:
                cid = int(item["id"])
                if entity == "channel":
                    cfg.restore_channel_snapshot(self.con, item)
                elif entity == "record_plan":
                    cfg.restore_plan_snapshot(self.con, item)
                elif entity == "event_rule":
                    cfg.restore_rule_snapshot(self.con, item)
                else:
                    raise ValueError("unsupported snapshot entity")
                restored.append(cid)
        except Exception:
            self.audit(action="undo", target=f"snapshot:{snapshot_id}", params={"snapshot_id": snapshot_id},
                       risk_level=RISK_MEDIUM, result="failed")
            return _fail("INTERNAL_ERROR", message="撤销失败，请在传统界面手动调整")
        self.con.execute(
            "UPDATE agent_tool_invocations SET snapshot_status='undone', status='undone', "
            "undone_at=?, updated_at=? WHERE id=?", (now, now, row["id"]),
        )
        cur = self.con.execute(
            "INSERT INTO agent_tool_invocations(request_id,agent_session_id,auth_session_id,"
            "actor_user_id,tool,category,risk_level,capability,params_json,target_channels_json,"
            "status,undo_of_invocation_id,created_at,updated_at,undone_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'undone',?,?,?,?)",
            (self.request_id, self.agent_session_id, self.actor.auth_session_id or None,
             self.actor.user_id, f"undo:{row['tool']}", "config", "medium", "config",
             canonical_json({"snapshot_id": snapshot_id}), canonical_json(restored),
             row["id"], now, now, now),
        )
        undo_inv_id = int(cur.lastrowid)
        self.audit(action=f"undo:{row['tool']}", target=f"snapshot:{snapshot_id}",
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

    # ---------- 动作清单逐条执行（失败即停 FR-17） ----------
    def execute_actions(self, actions: list[dict[str, Any]]) -> ToolResult:
        receipts: list[dict] = []
        results: list[dict] = []
        query_results: list[dict] = []
        next_index = 0

        def _qr_fields() -> dict[str, Any]:
            # 查询结果提升到 data 顶层：query_result（首条，兼容单查询契约）
            # 与 query_results（全部，支持一句话多查询逐条表格呈现）
            if not query_results:
                return {}
            return {"query_result": query_results[0], "query_results": query_results}

        def _tail_not_executed(after_idx: int) -> None:
            nonlocal next_index
            for j in range(after_idx + 1, len(actions)):
                receipts.append(Receipt(
                    action_index=next_index, tool=str(actions[j].get("tool") or ""),
                    result="not_executed", code="PARTIAL_FAILURE",
                    message="前序步骤失败，按失败即停策略未执行",
                    fail_fast=True, audited=True,
                ).model_dump(exclude_none=True))
                next_index += 1

        for idx, act in enumerate(actions):
            tool = str(act.get("tool") or "")
            # 风险等级永远以静态注册表为准，忽略 AI 自报 risk_level（FR-14）
            spec = get_tool_spec(tool)
            params = act.get("params") or {}
            if spec is None:
                r = Receipt(action_index=next_index, tool=tool, result="rejected",
                            code="HIGH_RISK_BLOCKED" if tool in HIGH_RISK_TOOLS else "TOOL_NOT_ALLOWED",
                            message="此操作不在 AI 可执行范围内", fail_fast=True, audited=True)
                self.audit(action=tool, params=canonical_params(params),
                           risk_level="high" if tool in HIGH_RISK_TOOLS else "low",
                           result="blocked", confirm_status="denied")
                receipts.append(r.model_dump(exclude_none=True))
                return _fail(r.code, status="REJECTED",
                             data={"receipts": receipts, "results": results, **_qr_fields()})
            res = self.invoke(tool, params)
            if not res.ok:
                if res.code == "CONFIRM_REQUIRED":
                    # 卡片字段同时平铺到 data 顶层（含 confirm_token）并保留 confirm_card 嵌套，
                    # 前端取 token / 渲染卡片均可用；actions 为本批待确认的完整动作清单。
                    receipts.append(Receipt(
                        action_index=next_index, tool=tool, result="rejected",
                        code=res.code, message=res.message or message_for(res.code),
                        suggestion=(res.details or {}).get("suggestion") if isinstance(res.details, dict) else None,
                        fail_fast=True, audited=True,
                    ).model_dump(exclude_none=True))
                    card = dict(res.data or {})
                    card["actions"] = [
                        {
                            "tool": str(x.get("tool") or ""),
                            "params": x.get("params") or {},
                            "risk_level": x.get("risk_level") or "medium",
                            "target_channels": [int(t) for t in (x.get("target_channels") or [])],
                            "impact_channel_count": int(x.get("impact_channel_count")
                                                        or len(x.get("target_channels") or [])),
                            "description": str(x.get("description") or ""),
                        }
                        for x in actions[idx:]
                    ]
                    # 待确认动作的变更前后 diff（覆盖本批全部待确认动作）
                    try:
                        diff_items: list[dict[str, Any]] = []
                        diff_entities: set[str] = set()
                        for x in actions[idx:]:
                            xtool = str(x.get("tool") or "")
                            xparams = x.get("params") or {}
                            if xtool not in ("channel.rename", "record.set_policy", "event.set_rule"):
                                continue
                            xv = validate_params(xtool, xparams)
                            xtargets = [int(t) for t in (x.get("target_channels")
                                                         or self._target_channels(xv))]
                            xd = build_confirm_diff(self.con, xtool, xv.model_dump(), xtargets)
                            if xd:
                                diff_items.extend(xd["items"])
                                diff_entities.add(str(xd.get("entity") or ""))
                        if diff_items:
                            card["impact_diff"] = {
                                "entity": next(iter(diff_entities)) if len(diff_entities) == 1 else "mixed",
                                "items": diff_items,
                                "unchanged": not any(it["changes"] for it in diff_items),
                            }
                    except Exception:
                        pass
                    return _fail("CONFIRM_REQUIRED", status=STATUS_CONFIRM_REQUIRED,
                                 message=res.message or message_for("CONFIRM_REQUIRED"),
                                 data={"receipts": receipts, "confirm_card": card, **card,
                                       **_qr_fields()})
                # 批量配置部分失败 / 失败即停：展开网关返回的逐通道明细回执（成功/失败/未执行），
                # 避免把「已执行 N 项」折叠成一条失败回执（FR-17 / E-10）。
                inner = (res.data or {}).get("receipts") if isinstance(res.data, dict) else None
                if isinstance(inner, list) and inner:
                    for ir in inner:
                        if not isinstance(ir, dict):
                            continue
                        rr = dict(ir)
                        rr["action_index"] = next_index
                        rr["tool"] = tool
                        next_index += 1
                        receipts.append(rr)
                    _tail_not_executed(idx)
                    has_ok = any(x.get("result") == "success" for x in receipts)
                    status = (STATUS_PARTIAL_SUCCESS
                              if (res.status == STATUS_PARTIAL_SUCCESS or has_ok) else None)
                    code = "PARTIAL_FAILURE" if status else res.code
                    extra: dict[str, Any] = {"partial": True}
                    if isinstance(res.data, dict) and res.data.get("snapshot_id"):
                        extra["snapshot_id"] = res.data.get("snapshot_id")
                    return _fail(code, status=status, message=res.message or message_for(res.code),
                                 data={"receipts": receipts, "results": results,
                                       **extra, **_qr_fields()})
                receipts.append(Receipt(
                    action_index=next_index, tool=tool,
                    result="rejected" if res.code in ("FORBIDDEN", "TOOL_NOT_ALLOWED", "HIGH_RISK_BLOCKED") else "failed",
                    code=res.code, message=res.message or message_for(res.code),
                    suggestion=(res.details or {}).get("suggestion") if isinstance(res.details, dict) else None,
                    fail_fast=True, audited=True,
                ).model_dump(exclude_none=True))
                next_index += 1
                _tail_not_executed(idx)
                status = STATUS_PARTIAL_SUCCESS if any(x["result"] == "success" for x in receipts) else None
                code = "PARTIAL_FAILURE" if status else res.code
                return _fail(code, status=status, message=res.message or message_for(res.code),
                             data={"receipts": receipts, "results": results, **_qr_fields()})
            receipts.append(self._receipt(next_index, tool, "success",
                                          snapshot_id=(res.data or {}).get("snapshot_id"),
                                          undo_available=bool((res.data or {}).get("undo_available"))))
            next_index += 1
            results.append({"tool": tool, "data": res.data})
            qr = (res.data or {}).get("query_result") if isinstance(res.data, dict) else None
            if isinstance(qr, dict):
                query_results.append(qr)
        return ToolResult(ok=True, data={"receipts": receipts, "results": results,
                                         "actions_executed": len(actions), **_qr_fields()})


class _ExecFailure(Exception):
    def __init__(self, code: str, message: str, details: dict, receipts: list[dict]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.receipts = receipts


class _PartialFailure(_ExecFailure):
    """批量部分成功：已执行项保留结果与快照，未执行项 not_executed（FR-17/E-10）。"""

    def __init__(self, code: str, message: str, details: dict, receipts: list[dict],
                 *, data: dict, snapshot: dict | None, applied: list[int]) -> None:
        super().__init__(code, message, details, receipts)
        self.data = data
        self.snapshot = snapshot
        self.applied = applied
