"""事件卡服务：聚合派生、证据卡详情、人工确认/驳回并回写 events.ack_status。

只读派生 + 显式反馈写回：
  - sync_incidents 只从 events 表派生事件卡（幂等去重：channel:type:窗口桶）；
  - 事件卡记录置信度（确定性公式）、证据引用（事件 ID + 录像片段）、复核建议；
  - feedback(confirm/reject) 是唯一写入口：把关联事件 ack 为 acknowledged / ignored。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from shared.constants import CAP_PLAYBACK
from shared.utils import canonical_json, now_ms

from nvr_api.common import NvrError
from nvr_api.insights import service as insights_svc
from nvr_api.permission.rbac import Actor, authorized_channels
from nvr_api.tool_gateway import media_client

_CONF_BASE = {"info": 0.5, "warning": 0.65, "critical": 0.8}


def compute_confidence(severity: str, count: int, duration_ms: int) -> tuple[float, str]:
    """确定性置信度：严重级别基线 + 次数加成 + 持续时间加成（≤0.99）。"""
    base = _CONF_BASE.get(severity, 0.5)
    count_bonus = min(0.12, 0.02 * max(0, int(count) - 1))
    dur_bonus = min(0.06, max(0.0, duration_ms / 3600000.0) * 0.02)
    val = round(min(0.99, base + count_bonus + dur_bonus), 2)
    reason = f"基线 {base}（{severity}）+ 次数加成 {round(count_bonus, 2)} + 时长加成 {round(dur_bonus, 2)}"
    return val, reason


def _fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(int(ts) / 1000).astimezone().strftime("%m-%d %H:%M")


def _loads(raw: Any) -> dict[str, Any]:
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def _recordings_brief(channel_id: int, start: int, end: int) -> list[dict[str, Any]]:
    """从 media_daemon 读取与事件时段重叠的录像片段（不可达时返回空列表）。"""
    try:
        data = media_client.get_recordings(channel_id, start, end)
    except Exception:  # noqa: BLE001 - 媒体服务不可达不影响事件卡派生
        return []
    segs = (data or {}).get("segments") if isinstance(data, dict) else None
    out: list[dict[str, Any]] = []
    for s in segs if isinstance(segs, list) else []:
        if not isinstance(s, dict):
            continue
        try:
            st, en = int(s.get("start") or 0), int(s.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if en > st:
            out.append({"channel_id": channel_id, "start": st, "end": en,
                        "duration_sec": round((en - st) / 1000, 1)})
    return out[:10]


def sync_incidents(con: sqlite3.Connection, actor: Actor, *, start_ms: int, end_ms: int,
                   window_min: int = 5) -> dict[str, Any]:
    """从事件派生/更新事件卡（不修改事件本身）。"""
    if start_ms < 0 or end_ms <= start_ms:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    if end_ms - start_ms > 30 * 86400 * 1000:
        raise NvrError("INVALID_PARAM", message="时间跨度不得超过 30 天")
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    if not scope:
        return {"created": 0, "updated": 0, "total": 0, "window_min": int(window_min),
                "summary_text": "当前账号没有可查看的通道。"}
    marks = ",".join("?" for _ in scope)
    names = {int(r["id"]): str(r["name"]) for r in con.execute(
        f"SELECT id, name FROM channels WHERE id IN ({marks})", scope).fetchall()}
    rows = [dict(r) for r in con.execute(
        f"SELECT id, channel_id, ts, type, severity, ack_status, description FROM events "
        f"WHERE channel_id IN ({marks}) AND ts >= ? AND ts < ? ORDER BY ts ASC LIMIT 5000",
        scope + [start_ms, end_ms]).fetchall()]
    wms = max(1, int(window_min)) * 60000
    agg = insights_svc.attach_group_advice(insights_svc.aggregate_events(
        rows, window_ms=wms, channel_names=names))
    created = updated = 0
    ts_now = now_ms()
    for g in agg["groups"]:
        cid = int(g["channel_id"])
        etype = str(g["type"])
        first_ts, last_ts = int(g["first_ts"]), int(g["last_ts"])
        fp = f"{cid}:{etype}:{first_ts // wms}"
        conf, conf_reason = compute_confidence(
            str(g["severity"]), int(g["count"]), max(0, last_ts - first_ts))
        evidence = {
            "event_ids": list(g["event_ids"]),
            "pending_count": int(g["pending_count"]),
            "confidence_reason": conf_reason,
            "recordings": _recordings_brief(cid, max(0, first_ts - 5000),
                                            last_ts + 10000),
        }
        title = f"{g['channel_name']} {g['type_label']} ×{int(g['count'])}"
        summary = (f"{g['channel_name']}在 {_fmt_ts(first_ts)} 至 {_fmt_ts(last_ts)} 期间触发 "
                   f"{int(g['count'])} 次{g['type_label']}，其中未处理 {int(g['pending_count'])} 条。")
        summary = summary[:200]
        existing = con.execute(
            "SELECT id, status FROM incidents WHERE fingerprint = ?", (fp,)).fetchone()
        if existing is None:
            con.execute(
                "INSERT INTO incidents(fingerprint, channel_id, type, severity, status, "
                "confidence, title, summary, first_ts, last_ts, event_count, evidence_json, "
                "created_by, created_at, updated_at) VALUES (?,?,?,?, 'open', ?,?,?,?,?,?,?, ?,?,?)",
                (fp, cid, etype, str(g["severity"]), conf, title, summary,
                 first_ts, last_ts, int(g["count"]), canonical_json(evidence),
                 actor.user_id, ts_now, ts_now),
            )
            created += 1
        else:
            con.execute(
                "UPDATE incidents SET severity=?, confidence=?, title=?, summary=?, "
                "first_ts=?, last_ts=?, event_count=?, evidence_json=?, updated_at=? WHERE id=?",
                (str(g["severity"]), conf, title, summary, first_ts, last_ts,
                 int(g["count"]), canonical_json(evidence), ts_now, int(existing["id"])),
            )
            updated += 1
    return {
        "created": created, "updated": updated, "total": len(agg["groups"]),
        "window_min": int(window_min), "events_scanned": int(agg["total_events"]),
        "summary_text": (f"扫描 {int(agg['total_events'])} 条事件，生成 {created} 张新事件卡、"
                         f"更新 {updated} 张（共 {len(agg['groups'])} 张）。"),
    }


def _advice_for(row: sqlite3.Row, evidence: dict[str, Any]) -> str:
    return insights_svc.group_advice({
        "type": row["type"], "severity": row["severity"],
        "count": int(row["event_count"] or 1),
        "pending_count": int(evidence.get("pending_count") or 0),
    })


def _brief(row: sqlite3.Row, channel_name: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]), "title": row["title"], "summary": row["summary"],
        "channel_id": int(row["channel_id"]), "channel_name": channel_name,
        "type": row["type"], "type_label": insights_svc.EVENT_TYPE_LABELS.get(
            row["type"], row["type"]),
        "severity": row["severity"], "status": row["status"],
        "confidence": float(row["confidence"]),
        "first_ts": int(row["first_ts"]), "last_ts": int(row["last_ts"]),
        "event_count": int(row["event_count"]),
        "pending_count": int(evidence.get("pending_count") or 0),
        "evidence": {"event_ids": evidence.get("event_ids") or [],
                     "recording_count": len(evidence.get("recordings") or [])},
        "advice": _advice_for(row, evidence),
        "feedback_note": row["feedback_note"],
        "confirmed_by": row["confirmed_by"], "confirmed_at": row["confirmed_at"],
        "created_at": int(row["created_at"]), "updated_at": int(row["updated_at"]),
    }


def _scope_check(con: sqlite3.Connection, actor: Actor, channel_id: int) -> str:
    scope = authorized_channels(con, actor, CAP_PLAYBACK)
    if int(channel_id) not in scope:
        # 通道存在但越权 / 不存在统一按越权拒绝，避免 ID 枚举
        raise NvrError("FORBIDDEN", details={"channel_id": int(channel_id),
                                            "capability": CAP_PLAYBACK})
    row = con.execute("SELECT name FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return str(row["name"]) if row is not None else f"{channel_id} 号通道"


def list_incidents(con: sqlite3.Connection, actor: Actor, *, status: str | None = None,
                   channel_ids: list[int] | None = None, start: int | None = None,
                   end: int | None = None, limit: int = 50) -> dict[str, Any]:
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    if channel_ids:
        illegal = sorted(set(channel_ids) - set(scope))
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        use_ids = sorted(set(channel_ids))
    else:
        use_ids = scope
    if not use_ids:
        return {"items": [], "total": 0}
    sql = "SELECT * FROM incidents WHERE channel_id IN (" + ",".join("?" for _ in use_ids) + ")"
    args: list[Any] = list(use_ids)
    if status:
        if status not in ("open", "confirmed", "rejected", "closed"):
            raise NvrError("INVALID_PARAM", message="status 不合法")
        sql += " AND status = ?"
        args.append(status)
    if start is not None:
        sql += " AND last_ts >= ?"
        args.append(int(start))
    if end is not None:
        sql += " AND first_ts < ?"
        args.append(int(end))
    sql += " ORDER BY last_ts DESC, id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    rows = con.execute(sql, args).fetchall()
    names = {int(r["id"]): str(r["name"]) for r in con.execute(
        "SELECT id, name FROM channels WHERE id IN (" + ",".join("?" for _ in use_ids) + ")",
        use_ids).fetchall()}
    items = [_brief(r, names.get(int(r["channel_id"]), f"{r['channel_id']} 号通道"),
                    _loads(r["evidence_json"])) for r in rows]
    return {"items": items, "total": len(items)}


def get_incident(con: sqlite3.Connection, actor: Actor, incident_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", message="未找到指定事件卡")
    cname = _scope_check(con, actor, int(row["channel_id"]))
    evidence = _loads(row["evidence_json"])
    out = _brief(row, cname, evidence)
    ids = [int(x) for x in (evidence.get("event_ids") or []) if str(x).isdigit()][:200]
    events: list[dict[str, Any]] = []
    if ids:
        marks = ",".join("?" for _ in ids)
        events = [{
            "id": int(r["id"]), "ts": int(r["ts"]), "type": r["type"],
            "type_label": insights_svc.EVENT_TYPE_LABELS.get(r["type"], r["type"]),
            "severity": r["severity"], "ack_status": r["ack_status"],
            "description": r["description"],
        } for r in con.execute(
            f"SELECT id, ts, type, severity, ack_status, description FROM events "
            f"WHERE id IN ({marks}) ORDER BY ts ASC", ids).fetchall()]
    out["evidence_detail"] = {
        "events": events,
        "recordings": evidence.get("recordings") or [],
        "confidence_reason": evidence.get("confidence_reason") or "",
    }
    return out


def feedback(con: sqlite3.Connection, actor: Actor, incident_id: int, *,
             action: str, note: str = "") -> dict[str, Any]:
    """人工确认/驳回事件卡，并回写关联事件的 ack_status。"""
    act = str(action or "").strip().lower()
    if act not in ("confirm", "reject"):
        raise NvrError("INVALID_PARAM", message="action 仅支持 confirm 或 reject")
    row = con.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", message="未找到指定事件卡")
    cname = _scope_check(con, actor, int(row["channel_id"]))
    if str(row["status"]) in ("confirmed", "rejected"):
        raise NvrError("INVALID_PARAM", message="该事件卡已处理，不能重复确认或驳回")
    clean_note = "".join(ch for ch in str(note or "") if ch >= " ").strip()[:200]
    ts = now_ms()
    status = "confirmed" if act == "confirm" else "rejected"
    ack = "acknowledged" if act == "confirm" else "ignored"
    con.execute(
        "UPDATE incidents SET status=?, feedback_note=?, confirmed_by=?, confirmed_at=?, "
        "updated_at=? WHERE id=?",
        (status, clean_note, actor.user_id, ts, ts, incident_id),
    )
    evidence = _loads(row["evidence_json"])
    ids = [int(x) for x in (evidence.get("event_ids") or []) if str(x).isdigit()]
    changed = 0
    if ids:
        marks = ",".join("?" for _ in ids)
        cur = con.execute(
            f"UPDATE events SET ack_status=?, acked_by=?, acked_at=?, updated_at=? "
            f"WHERE id IN ({marks})", [ack, actor.user_id, ts, ts] + ids)
        changed = int(cur.rowcount or 0)
    detail = get_incident(con, actor, incident_id)
    detail["feedback_result"] = {
        "action": act, "status": status, "events_updated": changed,
        "ack_status": ack,
    }
    return detail
