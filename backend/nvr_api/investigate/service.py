"""只读调查 Agent（6~12 月路线 ②）：问题 → 查询计划 → 只读工具调用 → 证据与结论 → Case 持久化。

安全边界：
  - 只允许 5 个只读查询工具（channel.list / device.status / storage.status /
    event.query / record.query），且全部经 ToolGateway.invoke 走 RBAC、强校验与审计；
  - 不产生任何写操作、不创建确认卡、不改事件/通道/规则/录像；
  - 问题文本只用于解析时间/事件类型/通道名等检索线索，不拼接进任何系统提示词；
  - 每个 Case 落 investigation_cases 表（仅本人或管理员可读），结果附带证据引用。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from shared.constants import CAP_PLAYBACK
from shared.utils import canonical_json, new_id, now_ms

from nvr_api.common import NvrError
from nvr_api.permission.rbac import Actor, authorized_channels
from nvr_api.search import service as search_svc
from nvr_api.tool_gateway.gateway import QUERY_TOOL_NAMES, ToolGateway

MAX_SPAN_MS = 30 * 86400 * 1000
_READONLY_TOOLS = frozenset(QUERY_TOOL_NAMES)


def _fmt_ts(ts: int | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts) / 1000).astimezone().strftime("%m-%d %H:%M")


def _loads(raw: Any) -> dict[str, Any]:
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def _invoke(gw: ToolGateway, tool: str, params: dict[str, Any], title: str,
            step_no: int) -> tuple[dict[str, Any], Any]:
    """执行一个只读查询步骤，返回 (step_record, data_or_none)。"""
    if tool not in _READONLY_TOOLS:
        raise NvrError("TOOL_NOT_ALLOWED", message="调查 Agent 仅允许只读查询工具",
                       details={"tool": tool})
    res = gw.invoke(tool, params)
    data = res.data if res.ok and isinstance(res.data, dict) else None
    row_count = 0
    if isinstance(data, dict):
        if tool == "event.query":
            row_count = int(data.get("total") or 0)
        elif tool == "record.query":
            row_count = len(data.get("segments") or [])
        elif tool == "channel.list":
            row_count = len(data.get("channels") or [])
        elif tool == "device.status":
            row_count = len(data.get("channels") or [])
        elif tool == "storage.status":
            row_count = 1
    step = {
        "step": step_no, "title": title, "tool": tool, "params": params,
        "ok": bool(res.ok), "code": str(res.code or "OK"),
        "row_count": int(row_count),
        "message": str(res.message or ""),
    }
    if not res.ok:
        step["error"] = str(res.code or "")
    return step, data


def _build_plan(con: sqlite3.Connection, actor: Actor, question: str, *,
                now: int, start: int | None, end: int | None,
                channel_ids: list[int] | None) -> dict[str, Any]:
    parsed = search_svc.parse_query(con, actor, question, now_ms=now)
    if start is not None or end is not None:
        if start is None or end is None or start < 0 or end <= start:
            raise NvrError("INVALID_PARAM", message="start 与 end 须同时提供且 start < end")
        rng = {"start": int(start), "end": int(end), "label": "指定时间范围"}
    elif parsed["time_range"]:
        rng = parsed["time_range"]
    else:
        rng = {"start": now - 24 * 3600 * 1000, "end": now, "label": "最近 24 小时"}
    if rng["end"] - rng["start"] > MAX_SPAN_MS:
        raise NvrError("INVALID_PARAM", message="调查时间跨度不得超过 30 天")
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    if channel_ids:
        illegal = sorted(set(channel_ids) - set(scope))
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        use_ids = sorted(set(channel_ids))
    elif parsed["channels"]:
        use_ids = [c["id"] for c in parsed["channels"]]
    else:
        use_ids = scope
    return {
        "parsed": parsed, "time_range": rng, "channel_ids": use_ids,
        "scope": scope,
    }


def _conclusion(question: str, range_label: str, findings: dict[str, Any]) -> str:
    ch = findings.get("channels") or {}
    ev = findings.get("events") or {}
    rec = findings.get("recordings") or {}
    st = findings.get("storage") or {}
    parts: list[str] = []
    if ch:
        total = int(ch.get("total") or 0)
        offline = int(ch.get("offline") or 0)
        names = [str(n) for n in (ch.get("offline_names") or []) if str(n)][:3]
        if total <= 0:
            parts.append("当前账号没有可查看的通道")
        elif offline <= 0:
            parts.append(f"共 {total} 路通道全部在线")
        else:
            extra = f"（{'、'.join(names)}）" if names else ""
            parts.append(f"共 {total} 路通道，{int(ch.get('online') or 0)} 路在线、{offline} 路离线{extra}")
    if ev:
        total = int(ev.get("total") or 0)
        if total <= 0:
            parts.append("未查询到相关事件")
        else:
            parts.append(f"相关事件 {total} 条（严重 {int(ev.get('critical') or 0)}、"
                         f"警告 {int(ev.get('warning') or 0)}、待处理 {int(ev.get('pending') or 0)}）")
    if rec:
        segs = int(rec.get("segments") or 0)
        hours = float(rec.get("hours") or 0)
        parts.append(f"录像片段 {segs} 段（约 {hours:.1f} 小时）" if segs else "未查询到录像片段")
    if st:
        parts.append(f"存储剩余 {float(st.get('free_gb') or 0):.1f} GB、"
                     f"约可录 {float(st.get('usable_record_hours') or 0):.1f} 小时")
    head = f"针对「{str(question)[:60]}」，在{range_label}内完成只读调查："
    body = "；".join(parts) if parts else "没有可汇总的数据"
    if int((ev.get("critical") or 0)) > 0 or int((ev.get("pending") or 0)) > 0:
        tip = "建议优先复核高优先级事件并查看对应时段回放。"
    elif ch and int(ch.get("offline") or 0) > 0:
        tip = "建议检查离线通道的供电与网络链路。"
    else:
        tip = "未发现需要立即处理的异常。"
    text = f"{head}{body}。{tip}"
    return text[:300]


def run_investigation(con: sqlite3.Connection, gw: ToolGateway, actor: Actor, *,
                      question: str, start: int | None = None, end: int | None = None,
                      channel_ids: list[int] | None = None,
                      session_id: str = "", now: int | None = None) -> dict[str, Any]:
    """执行一次只读调查并落库 Case（不产生任何写操作）。"""
    q = str(question or "").strip()
    if not (1 <= len(q) <= 200):
        raise NvrError("INVALID_PARAM", message="question 长度须为 1~200 字符")
    ts_now = int(now if now is not None else now_ms())
    plan = _build_plan(con, actor, q, now=ts_now, start=start, end=end,
                       channel_ids=channel_ids)
    parsed = plan["parsed"]
    rng = plan["time_range"]
    use_ids = plan["channel_ids"]
    names = {}
    if use_ids:
        marks = ",".join("?" for _ in use_ids)
        names = {int(r["id"]): str(r["name"]) for r in con.execute(
            f"SELECT id, name FROM channels WHERE id IN ({marks})", use_ids).fetchall()}

    steps: list[dict[str, Any]] = []
    findings: dict[str, Any] = {}
    evidence: dict[str, Any] = {}
    step_no = 1

    # 1) 通道在线状态（总是执行，作为基础事实）
    st, data = _invoke(gw, "device.status", {}, "检查通道在线状态", step_no)
    steps.append(st)
    step_no += 1
    if isinstance(data, dict) and isinstance(data.get("channels"), list):
        scope_ids = set(use_ids) if channel_ids or parsed["channels"] else None
        chans = [c for c in data["channels"]
                 if scope_ids is None or int(c.get("id", 0)) in scope_ids]
        offline = [str(c.get("name") or c.get("id")) for c in chans
                   if str(c.get("status")) != "online"]
        findings["channels"] = {
            "total": len(chans),
            "online": len(chans) - len(offline),
            "offline": len(offline),
            "offline_names": offline[:5],
        }
        evidence["channels"] = [
            {"id": c.get("id"), "name": c.get("name"), "status": c.get("status")}
            for c in chans[:16]
        ]

    # 2) 存储状态（问题涉及存储/硬盘/容量/能录多久）
    q_lower = q.lower()
    if any(k in q for k in ("存储", "硬盘", "容量", "能录", "空间", "磁盘")) or "storage" in q_lower:
        st, data = _invoke(gw, "storage.status", {}, "检查存储容量与可录时长", step_no)
        steps.append(st)
        step_no += 1
        if isinstance(data, dict):
            findings["storage"] = {
                "capacity_gb": data.get("capacity_gb"),
                "free_gb": data.get("free_gb"),
                "usable_record_hours": data.get("usable_record_hours"),
                "warning": bool(data.get("warning", False)),
            }

    # 3) 事件查询（问题涉及事件/告警/具体事件类型，或未明确只问录像时默认查询）
    want_event = bool(
        parsed["event_types"] or search_svc.has_event_hint(q)
        or not search_svc.wants_recording(q)
    )
    if want_event and use_ids:
        etypes = parsed["event_types"]
        ev_params: dict[str, Any] = {
            "time_range": {"start": rng["start"], "end": rng["end"]},
            "channel_ids": use_ids,
        }
        title = "查询相关事件"
        if len(etypes) == 1:
            ev_params["type"] = etypes[0]
            title = f"查询{search_svc.EVENT_TYPE_LABELS.get(etypes[0], etypes[0])}事件"
        st, data = _invoke(gw, "event.query", ev_params, title, step_no)
        steps.append(st)
        step_no += 1
        if isinstance(data, dict):
            rows = [e for e in (data.get("events") or []) if isinstance(e, dict)]
            if etypes:
                rows = [e for e in rows if str(e.get("type")) in etypes]
            sev = {"critical": 0, "warning": 0, "info": 0}
            pending = 0
            by_type: dict[str, int] = {}
            for e in rows:
                s = str(e.get("severity") or "info")
                sev[s if s in sev else "info"] += 1
                if str(e.get("ack_status") or "") == "pending":
                    pending += 1
                label = search_svc.EVENT_TYPE_LABELS.get(str(e.get("type")), str(e.get("type")))
                by_type[label] = by_type.get(label, 0) + 1
            total = int(data.get("total") or len(rows))
            if etypes:
                total = len(rows) if total >= len(rows) else total
            findings["events"] = {
                "total": total, "returned": len(rows),
                "critical": sev["critical"], "warning": sev["warning"], "info": sev["info"],
                "pending": pending, "by_type": by_type,
            }
            evidence["events"] = [{
                "id": e.get("id"), "ts": e.get("ts"), "channel_id": e.get("channel_id"),
                "type": e.get("type"), "severity": e.get("severity"),
                "ack_status": e.get("ack_status"), "description": e.get("description"),
            } for e in rows[:10]]

    # 4) 录像片段（问题涉及录像/回放/片段/视频，或明确指定通道）
    want_rec = search_svc.wants_recording(q) or bool(parsed["channels"])
    if want_rec and use_ids:
        rec_targets = use_ids[:3]
        segs_all: list[dict[str, Any]] = []
        total_segs = 0
        dur_ms = 0
        for cid in rec_targets:
            st, data = _invoke(gw, "record.query", {
                "channel_id": cid,
                "time_range": {"start": rng["start"], "end": rng["end"]},
            }, f"查询「{names.get(cid, cid)}」录像片段", step_no)
            steps.append(st)
            step_no += 1
            segs = (data or {}).get("segments") if isinstance(data, dict) else None
            for seg in segs if isinstance(segs, list) else []:
                if not isinstance(seg, dict):
                    continue
                try:
                    s0, e0 = int(seg.get("start") or 0), int(seg.get("end") or 0)
                except (TypeError, ValueError):
                    continue
                if e0 <= s0:
                    continue
                total_segs += 1
                dur_ms += e0 - s0
                if len(segs_all) < 20:
                    segs_all.append({
                        "channel_id": cid, "channel_name": names.get(cid, f"{cid} 号通道"),
                        "start": s0, "end": e0,
                        "duration_sec": round((e0 - s0) / 1000, 1),
                    })
        if total_segs > 0 or any(s["tool"] == "record.query" for s in steps):
            findings["recordings"] = {
                "channels_checked": len(rec_targets),
                "segments": total_segs,
                "hours": round(dur_ms / 3600000, 1),
            }
            evidence["recordings"] = segs_all

    conclusion = _conclusion(q, rng["label"], findings)
    case_no = new_id("case_")
    con.execute(
        "INSERT INTO investigation_cases(case_no, question, session_id, actor_id, status, "
        "start_ms, end_ms, steps_json, findings_json, evidence_json, conclusion, "
        "created_at, updated_at) VALUES (?,?,?,?,'open',?,?,?,?,?,?,?,?)",
        (case_no, q, str(session_id or "")[:64], actor.user_id, rng["start"], rng["end"],
         canonical_json(steps), canonical_json(findings), canonical_json(evidence),
         conclusion, ts_now, ts_now),
    )
    return {
        "case_no": case_no,
        "question": q,
        "status": "open",
        "read_only": True,
        "time_range": rng,
        "channel_scope": use_ids,
        "steps": steps,
        "findings": findings,
        "evidence": evidence,
        "conclusion": conclusion,
        "created_at": ts_now,
    }


def _case_brief(row: sqlite3.Row, *, with_detail: bool = False) -> dict[str, Any]:
    out = {
        "case_no": row["case_no"], "question": row["question"],
        "session_id": row["session_id"], "actor_id": row["actor_id"],
        "status": row["status"],
        "time_range": {"start": row["start_ms"], "end": row["end_ms"]},
        "conclusion": row["conclusion"],
        "created_at": int(row["created_at"]), "updated_at": int(row["updated_at"]),
    }
    if with_detail:
        out["steps"] = _json_list(row["steps_json"])
        out["findings"] = _loads(row["findings_json"])
        out["evidence"] = _loads(row["evidence_json"])
    return out


def _json_list(raw: Any) -> list[Any]:
    try:
        v = json.loads(raw) if raw else []
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


def list_cases(con: sqlite3.Connection, actor: Actor, *, limit: int = 20) -> dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    if actor.is_admin:
        rows = con.execute(
            "SELECT * FROM investigation_cases ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,)).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM investigation_cases WHERE actor_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?", (actor.user_id, limit)).fetchall()
    return {"items": [_case_brief(r) for r in rows], "total": len(rows)}


def get_case(con: sqlite3.Connection, actor: Actor, case_no: str) -> dict[str, Any]:
    row = con.execute("SELECT * FROM investigation_cases WHERE case_no = ?",
                      (str(case_no),)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", message="未找到指定调查记录")
    if not actor.is_admin and int(row["actor_id"] or 0) != actor.user_id:
        raise NvrError("FORBIDDEN", details={"case_no": case_no})
    return _case_brief(row, with_detail=True)


def update_case_status(con: sqlite3.Connection, actor: Actor, case_no: str,
                       status: str) -> dict[str, Any]:
    st = str(status or "").strip().lower()
    if st not in ("confirm", "close"):
        raise NvrError("INVALID_PARAM", message="action 仅支持 confirm 或 close")
    row = con.execute("SELECT * FROM investigation_cases WHERE case_no = ?",
                      (str(case_no),)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", message="未找到指定调查记录")
    if not actor.is_admin and int(row["actor_id"] or 0) != actor.user_id:
        raise NvrError("FORBIDDEN", details={"case_no": case_no})
    new_status = "confirmed" if st == "confirm" else "closed"
    con.execute("UPDATE investigation_cases SET status=?, updated_at=? WHERE id=?",
                (new_status, now_ms(), int(row["id"])))
    return get_case(con, actor, case_no)
