"""技能包（场景巡检清单）与场景记忆（反馈沉淀）。

- 技能包：把「周界 / 消防通道 / 值班室」等场景固化为若干只读检查步骤，
  执行时逐步经 ToolGateway.invoke 调用只读查询工具，输出检查项状态与建议；
- 场景记忆：人工备注（scenario_memory）+ 事件卡确认/驳回沉淀的统计（误报率参考）。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from shared.constants import CAP_PLAYBACK
from shared.utils import now_ms

from nvr_api.common import NvrError
from nvr_api.permission.rbac import (
    Actor, assert_channel_access, authorized_channels,
)
from nvr_api.tool_gateway.gateway import QUERY_TOOL_NAMES, ToolGateway

_READONLY = frozenset(QUERY_TOOL_NAMES)
MAX_SKILL_SPAN_MS = 7 * 86400 * 1000


def _loads(raw: Any, default: Any) -> Any:
    try:
        v = json.loads(raw) if raw else default
        return v if isinstance(v, type(default)) else default
    except (TypeError, ValueError):
        return default


def list_packs(con: sqlite3.Connection) -> dict[str, Any]:
    rows = con.execute(
        "SELECT * FROM skill_packs WHERE enabled = 1 ORDER BY id ASC").fetchall()
    items = [{
        "id": r["id"], "name": r["name"], "scene": r["scene"],
        "description": r["description"],
        "steps": _loads(r["steps_json"], []),
        "step_count": len(_loads(r["steps_json"], [])),
    } for r in rows]
    return {"items": items, "total": len(items)}


def _fmt_num(v: float) -> str:
    s = f"{float(v):.1f}"
    return s[:-2] if s.endswith(".0") else s


def run_skill(con: sqlite3.Connection, gw: ToolGateway, actor: Actor, skill_id: str, *,
              channel_ids: list[int] | None = None, start: int | None = None,
              end: int | None = None, now: int | None = None) -> dict[str, Any]:
    row = con.execute(
        "SELECT * FROM skill_packs WHERE id = ? AND enabled = 1", (str(skill_id),)).fetchone()
    if row is None:
        raise NvrError("INVALID_PARAM", message="未找到可用的技能包")
    steps_def = _loads(row["steps_json"], [])
    if not steps_def:
        raise NvrError("INVALID_PARAM", message="技能包没有可执行步骤")
    ts_now = int(now if now is not None else now_ms())
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    if channel_ids:
        illegal = sorted(set(channel_ids) - set(scope))
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        use_ids = sorted(set(channel_ids))
    else:
        use_ids = scope
    if not use_ids:
        raise NvrError("FORBIDDEN", details={"reason": "no_playback_channel"})
    if start is not None or end is not None:
        if start is None or end is None or start < 0 or end <= start:
            raise NvrError("INVALID_PARAM", message="start 与 end 须同时提供且 start < end")
        if end - start > MAX_SKILL_SPAN_MS:
            raise NvrError("INVALID_PARAM", message="巡检时间跨度不得超过 7 天")
        explicit_range = {"start": int(start), "end": int(end), "label": "指定时间范围"}
    else:
        explicit_range = None
    names = {int(r["id"]): str(r["name"]) for r in con.execute(
        "SELECT id, name FROM channels WHERE id IN (" + ",".join("?" for _ in use_ids) + ")",
        use_ids).fetchall()}

    checks: list[dict[str, Any]] = []
    for idx, st in enumerate(steps_def):
        if not isinstance(st, dict):
            continue
        key = str(st.get("key") or f"step_{idx + 1}")
        title = str(st.get("title") or key)
        tool = str(st.get("tool") or "")
        sp = st.get("params") if isinstance(st.get("params"), dict) else {}
        check: dict[str, Any] = {"key": key, "title": title, "tool": tool,
                                 "status": "ok", "detail": "", "ok": True, "code": "OK"}
        if tool not in _READONLY:
            check.update({"status": "skipped", "ok": False, "code": "TOOL_NOT_ALLOWED",
                          "detail": "技能包步骤仅允许只读查询工具，已跳过"})
            checks.append(check)
            continue
        if explicit_range is not None:
            rng = explicit_range
        else:
            hours = sp.get("hours") if isinstance(sp.get("hours"), (int, float)) else 24
            hours = max(1, min(int(hours), 168))
            rng = {"start": ts_now - hours * 3600 * 1000, "end": ts_now,
                   "label": f"最近 {hours} 小时"}
        try:
            if tool == "device.status":
                res = gw.invoke("device.status", {})
                if not res.ok:
                    raise _StepFailed(res.code, res.message)
                data = res.data if isinstance(res.data, dict) else {}
                chans = [c for c in (data.get("channels") or []) if isinstance(c, dict)]
                offline = [str(c.get("name") or c.get("id")) for c in chans
                           if str(c.get("status")) != "online"]
                total = int(data.get("total") or len(chans))
                online = int(data.get("online") or (total - len(offline)))
                check["detail"] = (f"共 {total} 路，{online} 路在线"
                                   + (f"，离线：{'、'.join(offline[:3])}" if offline else "，无离线"))
                if offline:
                    check["status"] = "warn"
            elif tool == "storage.status":
                res = gw.invoke("storage.status", {})
                if not res.ok:
                    raise _StepFailed(res.code, res.message)
                data = res.data if isinstance(res.data, dict) else {}
                check["detail"] = (
                    f"剩余 {_fmt_num(data.get('free_gb', 0))} GB / "
                    f"{_fmt_num(data.get('capacity_gb', 0))} GB，约可录 "
                    f"{_fmt_num(data.get('usable_record_hours', 0))} 小时")
                if bool(data.get("warning")):
                    check["status"] = "warn"
                    check["detail"] += "（存在容量告警）"
            elif tool == "channel.list":
                res = gw.invoke("channel.list", {})
                if not res.ok:
                    raise _StepFailed(res.code, res.message)
                data = res.data if isinstance(res.data, dict) else {}
                check["detail"] = f"可查看 {len(data.get('channels') or [])} 路通道"
            elif tool == "event.query":
                params: dict[str, Any] = {
                    "time_range": {"start": rng["start"], "end": rng["end"]},
                    "channel_ids": use_ids,
                }
                if sp.get("type"):
                    params["type"] = str(sp["type"])
                res = gw.invoke("event.query", params)
                if not res.ok:
                    raise _StepFailed(res.code, res.message)
                data = res.data if isinstance(res.data, dict) else {}
                events = [e for e in (data.get("events") or []) if isinstance(e, dict)]
                total = int(data.get("total") or len(events))
                critical = sum(1 for e in events if str(e.get("severity")) == "critical")
                pending = sum(1 for e in events if str(e.get("ack_status")) == "pending")
                check["detail"] = (f"{rng['label']}内 {total} 条事件"
                                   f"（严重 {critical}、待处理 {pending}）")
                if total > 0 and (critical > 0 or pending > 0):
                    check["status"] = "warn"
            elif tool == "record.query":
                targets = use_ids[:3]
                segs = 0
                dur_ms = 0
                errors: list[str] = []
                for cid in targets:
                    res = gw.invoke("record.query", {
                        "channel_id": cid,
                        "time_range": {"start": rng["start"], "end": rng["end"]},
                    })
                    if not res.ok:
                        errors.append(f"{names.get(cid, cid)}:{res.code}")
                        continue
                    data = res.data if isinstance(res.data, dict) else {}
                    for seg in data.get("segments") or []:
                        if not isinstance(seg, dict):
                            continue
                        try:
                            s0, e0 = int(seg.get("start") or 0), int(seg.get("end") or 0)
                        except (TypeError, ValueError):
                            continue
                        if e0 > s0:
                            segs += 1
                            dur_ms += e0 - s0
                if errors and segs == 0:
                    raise _StepFailed("TOOL_TIMEOUT", "录像索引读取失败：" + "；".join(errors[:2]))
                check["detail"] = (f"{rng['label']}内 {segs} 段录像，约 "
                                   f"{_fmt_num(dur_ms / 3600000)} 小时")
                if segs == 0:
                    check["status"] = "warn"
        except _StepFailed as sf:
            check.update({"status": "fail", "ok": False, "code": str(sf.code),
                          "detail": str(sf.message or "查询失败")})
        checks.append(check)

    fail_n = sum(1 for c in checks if c["status"] == "fail")
    warn_n = sum(1 for c in checks if c["status"] == "warn")
    ok_n = sum(1 for c in checks if c["status"] == "ok")
    overall = "fail" if fail_n else ("warn" if warn_n else "ok")
    if explicit_range is not None:
        label = explicit_range["label"]
    else:
        label = "最近 24 小时"
    summary = (f"技能「{row['name']}」在{label}内执行 {len(checks)} 项检查："
               f"正常 {ok_n}、需关注 {warn_n}、失败 {fail_n}"
               + (f"（覆盖 {len(use_ids)} 路通道）。" if len(use_ids) > 1 else "。"))
    return {
        "skill": {"id": row["id"], "name": row["name"], "scene": row["scene"],
                  "description": row["description"]},
        "status": overall,
        "read_only": True,
        "time_range": explicit_range or {"start": ts_now - 24 * 3600 * 1000,
                                         "end": ts_now, "label": label},
        "channel_ids": use_ids,
        "checks": checks,
        "summary_text": summary,
        "executed_at": ts_now,
    }


class _StepFailed(RuntimeError):
    def __init__(self, code: Any, message: Any = ""):
        super().__init__(str(message or code or "step failed"))
        self.code = str(code or "ERROR")
        self.message = str(message or "")


# ---------------------------------------------------------------------------
# 场景记忆
# ---------------------------------------------------------------------------
def _clean_scene(scene: Any) -> str:
    s = "".join(ch for ch in str(scene or "") if ch >= " ").strip()
    if not (1 <= len(s) <= 32):
        raise NvrError("INVALID_PARAM", message="scene 长度须为 1~32 字符")
    return s


def add_memory(con: sqlite3.Connection, actor: Actor, *, scene: str, note: str,
               channel_id: int | None = None) -> dict[str, Any]:
    sc = _clean_scene(scene)
    clean_note = "".join(ch for ch in str(note or "") if ch >= " ").strip()
    if not (1 <= len(clean_note) <= 200):
        raise NvrError("INVALID_PARAM", message="note 长度须为 1~200 字符")
    if channel_id is not None:
        assert_channel_access(con, actor, int(channel_id), CAP_PLAYBACK)
    ts = now_ms()
    cur = con.execute(
        "INSERT INTO scenario_memory(scene, channel_id, note, source, created_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (sc, int(channel_id) if channel_id is not None else None, clean_note,
         "manual", actor.user_id, ts, ts),
    )
    return {"id": int(cur.lastrowid), "scene": sc,
            "channel_id": channel_id, "note": clean_note, "source": "manual",
            "created_by": actor.user_id, "created_at": ts}


def list_memory(con: sqlite3.Connection, actor: Actor, *, scene: str | None = None,
                limit: int = 20) -> dict[str, Any]:
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    lim = max(1, min(int(limit), 100))
    params: list[Any] = []
    sql = "SELECT * FROM scenario_memory WHERE 1=1"
    if scene:
        sql += " AND scene = ?"
        params.append(_clean_scene(scene))
    if not actor.is_admin:
        if scope:
            marks = ",".join("?" for _ in scope)
            sql += f" AND (channel_id IS NULL OR channel_id IN ({marks}))"
            params.extend(scope)
        else:
            sql += " AND channel_id IS NULL"
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
    params.append(lim)
    notes = [{
        "id": int(r["id"]), "scene": r["scene"], "channel_id": r["channel_id"],
        "note": r["note"], "source": r["source"],
        "created_by": r["created_by"], "updated_at": int(r["updated_at"]),
    } for r in con.execute(sql, params).fetchall()]

    stats: list[dict[str, Any]] = []
    feedback_notes: list[dict[str, Any]] = []
    if scope:
        marks = ",".join("?" for _ in scope)
        names = {int(r["id"]): str(r["name"]) for r in con.execute(
            f"SELECT id, name FROM channels WHERE id IN ({marks})", scope).fetchall()}
        rows = con.execute(
            f"SELECT channel_id, type, status, COUNT(*) AS n FROM incidents "
            f"WHERE channel_id IN ({marks}) GROUP BY channel_id, type, status", scope
        ).fetchall()
        agg: dict[tuple[int, str], dict[str, int]] = {}
        for r in rows:
            key = (int(r["channel_id"]), str(r["type"]))
            agg.setdefault(key, {"confirmed": 0, "rejected": 0, "open": 0, "closed": 0})
            st = str(r["status"])
            if st in agg[key]:
                agg[key][st] += int(r["n"])
        from nvr_api.insights.service import EVENT_TYPE_LABELS
        for (cid, etype), cnt in sorted(agg.items()):
            decided = cnt["confirmed"] + cnt["rejected"]
            stats.append({
                "channel_id": cid, "channel_name": names.get(cid, f"{cid} 号通道"),
                "type": etype, "type_label": EVENT_TYPE_LABELS.get(etype, etype),
                "confirmed": cnt["confirmed"], "rejected": cnt["rejected"],
                "open": cnt["open"], "closed": cnt["closed"],
                "false_positive_rate": round(cnt["rejected"] / decided, 2) if decided else None,
            })
        fb = con.execute(
            f"SELECT * FROM incidents WHERE channel_id IN ({marks}) AND feedback_note != '' "
            f"ORDER BY updated_at DESC LIMIT 10", scope).fetchall()
        feedback_notes = [{
            "incident_id": int(r["id"]), "channel_id": int(r["channel_id"]),
            "channel_name": names.get(int(r["channel_id"]), f"{r['channel_id']} 号通道"),
            "type": r["type"], "status": r["status"],
            "note": r["feedback_note"], "updated_at": int(r["updated_at"]),
        } for r in fb]
    return {"scene": scene or "", "notes": notes, "incident_stats": stats,
            "feedback_notes": feedback_notes, "total_notes": len(notes)}
