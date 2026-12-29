"""规则治理：版本历史 + 影子回放（候选规则在历史事件上的只读对比）+ 版本回滚。

约定：
  - kind ∈ {event_rule, record_plan}，分别对应 event_rules / record_plans 表；
  - 每次写入（对话工具、GUI PUT、撤销恢复、回滚）都会在 rule_versions 追加新版本；
  - 影子回放只读事件表与版本/当前规则，不修改任何规则或事件；
  - 回滚要求 confirm_text == "回滚"，返回恢复后的当前规则。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from shared.constants import CAP_CONFIG
from shared.schemas.tool_registry import validate_params
from shared.utils import canonical_json, now_ms

from nvr_api.common import NvrError
from nvr_api.permission.rbac import Actor, assert_channel_access

KINDS = ("event_rule", "record_plan")
_KIND_LABELS = {"event_rule": "布防规则", "record_plan": "录像策略"}
_ROLLBACK_TEXT = "回滚"


def _cfg():
    from nvr_api.config_svc import service as cfg
    return cfg


def _parse_json(raw: Any) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def record_version(con: sqlite3.Connection, *, channel_id: int, kind: str, snapshot: dict[str, Any],
                   actor_id: int | None = None, source: str = "manual",
                   note: str = "") -> int:
    """追加一个规则版本（版本号按 channel_id + kind 自增）。"""
    if kind not in KINDS:
        raise ValueError(f"unsupported rule kind: {kind}")
    row = con.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM rule_versions "
        "WHERE channel_id = ? AND kind = ?", (int(channel_id), kind)).fetchone()
    version = int(row["v"] if row is not None else 1)
    cur = con.execute(
        "INSERT INTO rule_versions(channel_id, kind, version, snapshot_json, source, note, "
        "created_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (int(channel_id), kind, version, canonical_json(snapshot), str(source)[:32],
         str(note or "")[:200], actor_id, now_ms()),
    )
    return int(cur.lastrowid)


def _norm_snapshot(kind: str, channel_id: int, snap: dict[str, Any]) -> dict[str, Any]:
    """把版本快照规范成可读结构（去掉与回滚无关的噪声字段）。"""
    if kind == "event_rule":
        return {
            "channel_id": channel_id, "enabled": bool(snap.get("enabled")),
            "weekdays": list(snap.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]),
            "time_ranges": list(snap.get("time_ranges") or []),
            "status": str(snap.get("status") or "active"),
        }
    return {
        "channel_id": channel_id, "policy_type": str(snap.get("policy_type") or "continuous"),
        "weekdays": list(snap.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]),
        "time_ranges": list(snap.get("time_ranges") or []),
        "trigger_type": str(snap.get("trigger_type") or "none"),
        "retention_days": int(snap.get("retention_days") or 30),
        "status": str(snap.get("status") or "active"),
    }


def _current_snapshot(con: sqlite3.Connection, kind: str, channel_id: int) -> dict[str, Any]:
    cfg = _cfg()
    snap = (cfg.get_rule_snapshot(con, channel_id) if kind == "event_rule"
            else cfg.get_plan_snapshot(con, channel_id))
    return _norm_snapshot(kind, channel_id, snap)


def list_versions(con: sqlite3.Connection, actor: Actor, kind: str, channel_id: int,
                  *, limit: int = 20) -> dict[str, Any]:
    if kind not in KINDS:
        raise NvrError("INVALID_PARAM", message="kind 仅支持 event_rule 或 record_plan")
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    rows = con.execute(
        "SELECT * FROM rule_versions WHERE channel_id = ? AND kind = ? "
        "ORDER BY version DESC LIMIT ?", (channel_id, kind, max(1, min(int(limit), 100)))
    ).fetchall()
    if not rows:
        # 首次访问：以当前规则作为基线版本留档（幂等）
        snap = _current_snapshot(con, kind, channel_id)
        record_version(con, channel_id=channel_id, kind=kind, snapshot=snap,
                       actor_id=actor.user_id, source="baseline", note="当前规则基线")
        rows = con.execute(
            "SELECT * FROM rule_versions WHERE channel_id = ? AND kind = ? "
            "ORDER BY version DESC LIMIT ?", (channel_id, kind, max(1, min(int(limit), 100)))
        ).fetchall()
    latest = int(rows[0]["version"]) if rows else 0
    items = []
    for r in rows:
        snap = _parse_json(r["snapshot_json"]) or {}
        items.append({
            "id": int(r["id"]), "channel_id": int(r["channel_id"]), "kind": r["kind"],
            "version": int(r["version"]),
            "is_current": int(r["version"]) == latest,
            "source": r["source"], "note": r["note"],
            "created_by": r["created_by"], "created_at": int(r["created_at"]),
            "snapshot": _norm_snapshot(kind, channel_id, snap),
        })
    return {"channel_id": channel_id, "kind": kind, "kind_label": _KIND_LABELS[kind],
            "current_version": latest, "items": items, "total": len(items)}


# ---------------------------------------------------------------------------
# 影子回放
# ---------------------------------------------------------------------------
def _hm_to_min(hhmm: str) -> int:
    try:
        h, m = str(hhmm).split(":")
        return max(0, min(1439, int(h) * 60 + int(m)))
    except (ValueError, AttributeError):
        return 0


def rule_matches(rule: dict[str, Any], ts_ms: int) -> tuple[bool, str]:
    """判断某个时间点是否落在规则生效范围内（本地时区星期与时段）。返回 (是否命中, 原因)。"""
    if not bool(rule.get("enabled")):
        return False, "disabled"
    dt = datetime.fromtimestamp(int(ts_ms) / 1000).astimezone()
    weekday = dt.isoweekday()
    weekdays = [int(x) for x in (rule.get("weekdays") or []) if str(x).isdigit()]
    if weekdays and weekday not in weekdays:
        return False, f"weekday_{weekday}_not_in_rule"
    minute = dt.hour * 60 + dt.minute
    ranges = rule.get("time_ranges") or []
    for r in ranges:
        if not isinstance(r, dict):
            continue
        start = _hm_to_min(r.get("start", "00:00"))
        end = _hm_to_min(r.get("end", "23:59"))
        if start <= minute <= end:
            return True, "in_time_range"
    return False, "outside_time_range"


def _normalize_candidate(kind: str, channel_id: int, candidate: dict[str, Any]) -> dict[str, Any]:
    """把候选规则规范为强类型入参：容忍直接粘贴版本快照（剥离只读元字段）。

    版本快照里带 channel_id / status 等展示字段，回放候选应只取规则本身的字段；
    record_plan 快照用 policy_type 表示策略类型，这里映射回 schema 的 type 字段。
    """
    if kind == "event_rule":
        cand = {k: candidate[k] for k in ("enabled", "weekdays", "time_ranges")
                if k in candidate}
        v = validate_params("event.set_rule", {"channel_ids": [channel_id], "rule": cand})
        return v.rule.model_dump()
    cand = {k: candidate[k] for k in ("type", "weekdays", "time_ranges", "retention_days")
            if k in candidate}
    if "type" not in cand and "policy_type" in candidate:
        cand["type"] = candidate["policy_type"]
    v = validate_params("record.set_policy", {"channel_ids": [channel_id], "policy": cand})
    return v.policy.model_dump()


def _match_rule(kind: str, snap: dict[str, Any]) -> dict[str, Any]:
    """把规则/策略快照转成匹配用结构 {enabled, weekdays, time_ranges}。"""
    if kind == "event_rule":
        return {
            "enabled": bool(snap.get("enabled")),
            "weekdays": list(snap.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]),
            "time_ranges": list(snap.get("time_ranges") or []),
        }
    ptype = str(snap.get("policy_type") or snap.get("type") or "continuous")
    enabled = (ptype != "off") and str(snap.get("status") or "active") == "active"
    return {
        "enabled": enabled,
        "weekdays": list(snap.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]),
        "time_ranges": list(snap.get("time_ranges") or []),
    }


def shadow_run(con: sqlite3.Connection, actor: Actor, kind: str, channel_id: int,
               candidate: dict[str, Any], *, start: int, end: int,
               note: str = "") -> dict[str, Any]:
    """候选规则 vs 当前规则在历史事件上的只读影子回放（不修改任何规则/事件）。"""
    if kind not in KINDS:
        raise NvrError("INVALID_PARAM", message="kind 仅支持 event_rule 或 record_plan")
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    if start < 0 or end <= start:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    if end - start > 30 * 86400 * 1000:
        raise NvrError("INVALID_PARAM", message="回放时间跨度不得超过 30 天")
    try:
        cand = _normalize_candidate(kind, channel_id, candidate)
    except Exception as exc:  # pydantic.ValidationError 等
        if hasattr(exc, "errors"):
            errors = [{"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")),
                       "type": str(e.get("type", ""))}
                      for e in exc.errors(include_url=False)]
        else:
            errors = str(exc)
        raise NvrError("INVALID_PARAM", message="候选规则参数不合法",
                       details={"errors": errors}) from None
    current = _current_snapshot(con, kind, channel_id)
    cur_rule = _match_rule(kind, current)
    cand_rule = _match_rule(kind, cand)
    events = con.execute(
        "SELECT id, ts, type, severity, ack_status, description FROM events "
        "WHERE channel_id = ? AND ts >= ? AND ts < ? ORDER BY ts ASC LIMIT 5000",
        (channel_id, start, end)).fetchall()
    total = len(events)
    cur_hit = cand_hit = 0
    delta_on = delta_off = 0
    details: list[dict[str, Any]] = []
    for e in events:
        ts = int(e["ts"])
        c_ok, c_reason = rule_matches(cur_rule, ts)
        n_ok, n_reason = rule_matches(cand_rule, ts)
        cur_hit += 1 if c_ok else 0
        cand_hit += 1 if n_ok else 0
        if n_ok and not c_ok:
            delta_on += 1
        if c_ok and not n_ok:
            delta_off += 1
        if len(details) < 200:
            details.append({
                "event_id": int(e["id"]), "ts": ts, "type": e["type"],
                "severity": e["severity"],
                "current_triggered": c_ok, "candidate_triggered": n_ok,
                "reason": n_reason if not n_ok else ("新增命中" if not c_ok else "继续命中"),
            })
    ts_now = now_ms()
    cur = con.execute(
        "INSERT INTO rule_shadow_runs(channel_id, kind, candidate_json, start_ms, end_ms, "
        "total_events, would_trigger, suppressed, details_json, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (channel_id, kind, canonical_json(cand), start, end, total, cand_hit,
         total - cand_hit, canonical_json({"details": details, "note": str(note or "")[:200]}),
         actor.user_id, ts_now),
    )
    summary = (f"影子回放 {total} 条历史事件：当前规则命中 {cur_hit} 条，候选规则命中 {cand_hit} 条"
               f"（新增命中 {delta_on} 条、减少命中 {delta_off} 条、仍不命中 {total - cand_hit} 条）。")
    return {
        "run_id": int(cur.lastrowid), "channel_id": channel_id, "kind": kind,
        "kind_label": _KIND_LABELS[kind],
        "candidate": cand, "current": current,
        "time_range": {"start": start, "end": end},
        "total_events": total,
        "current_triggered": cur_hit,
        "would_trigger": cand_hit,
        "suppressed": total - cand_hit,
        "delta_triggered": delta_on,
        "delta_suppressed": delta_off,
        "details": details,
        "note": str(note or "")[:200],
        "summary_text": summary,
        "created_at": ts_now,
    }


def list_shadow_runs(con: sqlite3.Connection, actor: Actor, kind: str, channel_id: int,
                     *, limit: int = 10) -> dict[str, Any]:
    if kind not in KINDS:
        raise NvrError("INVALID_PARAM", message="kind 仅支持 event_rule 或 record_plan")
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    rows = con.execute(
        "SELECT * FROM rule_shadow_runs WHERE channel_id = ? AND kind = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ?", (channel_id, kind, max(1, min(int(limit), 50)))
    ).fetchall()
    return {"items": [{
        "run_id": int(r["id"]), "channel_id": int(r["channel_id"]), "kind": r["kind"],
        "start_ms": int(r["start_ms"]), "end_ms": int(r["end_ms"]),
        "total_events": int(r["total_events"]), "would_trigger": int(r["would_trigger"]),
        "suppressed": int(r["suppressed"]),
        "candidate": _parse_json(r["candidate_json"]) or {},
        "created_at": int(r["created_at"]),
    } for r in rows], "total": len(rows)}


def rollback(con: sqlite3.Connection, actor: Actor, kind: str, channel_id: int, *,
             version_id: int, confirm_text: str, note: str = "") -> dict[str, Any]:
    """回滚到指定版本（要求 confirm_text == "回滚"），并生成一条回滚版本记录。"""
    if kind not in KINDS:
        raise NvrError("INVALID_PARAM", message="kind 仅支持 event_rule 或 record_plan")
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    if str(confirm_text or "").strip() != _ROLLBACK_TEXT:
        raise NvrError("INVALID_PARAM", message="请先输入「回滚」确认后再执行")
    row = con.execute(
        "SELECT * FROM rule_versions WHERE id = ? AND channel_id = ? AND kind = ?",
        (int(version_id), channel_id, kind)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", message="未找到指定规则版本")
    snap = _norm_snapshot(kind, channel_id, _parse_json(row["snapshot_json"]) or {})
    cfg = _cfg()
    if kind == "event_rule":
        restore_snap = {**snap, "id": channel_id,
                        "status": "active" if snap["enabled"] else "disabled"}
        cfg.restore_rule_snapshot(con, restore_snap, record=False)
        after = cfg.get_rule_snapshot(con, channel_id)
    else:
        restore_snap = {**snap, "id": channel_id}
        cfg.restore_plan_snapshot(con, restore_snap, record=False)
        after = cfg.get_plan_snapshot(con, channel_id)
    new_id = record_version(
        con, channel_id=channel_id, kind=kind, snapshot=_norm_snapshot(kind, channel_id, after),
        actor_id=actor.user_id, source="rollback",
        note=str(note or "")[:120] or f"回滚至 v{int(row['version'])}")
    ver_row = con.execute("SELECT version FROM rule_versions WHERE id = ?",
                          (new_id,)).fetchone()
    return {
        "channel_id": channel_id, "kind": kind, "kind_label": _KIND_LABELS[kind],
        "rolled_back_to": int(row["version"]),
        "new_version": int(ver_row["version"]) if ver_row is not None else None,
        "current": _norm_snapshot(kind, channel_id, after),
    }
