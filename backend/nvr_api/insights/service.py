"""读侧洞察：每日/每周运行摘要（确定性模板）+ 事件聚合降噪（同通道同类型时间窗合并）。

只读：不写回执、不产生动作、不需要模型即可工作（后续可复用两段式摘要做 LLM 润色）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from shared.constants import CAP_PLAYBACK
from nvr_api.permission.rbac import Actor, authorized_channels

EVENT_TYPE_LABELS = {
    "motion_detection": "移动侦测",
    "video_loss": "视频丢失",
    "device_offline": "设备离线",
    "disk_error": "磁盘异常",
    "illegal_login": "非法登录",
}
_SEV_RANK = {"info": 0, "warning": 1, "critical": 2}


def _fmt_num(v: float) -> str:
    s = f"{float(v):.1f}"
    return s[:-2] if s.endswith(".0") else s


def _fmt_hours(v: float) -> str:
    return f"{float(v):.0f}" if v >= 100 else _fmt_num(v)


def day_range(date_str: str | None) -> tuple[int, int, str]:
    """本地时区某日 [00:00, 次日 00:00) 的 epoch ms；缺省为昨天。"""
    if date_str:
        day = datetime.strptime(date_str, "%Y-%m-%d")
    else:
        day = (datetime.now() - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_dt = day.astimezone()
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = start_ms + 86400 * 1000
    return start_ms, end_ms, day.strftime("%Y-%m-%d")


def _scope_ids(con: sqlite3.Connection, actor: Actor) -> list[int]:
    return sorted(authorized_channels(con, actor, CAP_PLAYBACK))


def daily_facts(con: sqlite3.Connection, actor: Actor, *, start_ms: int, end_ms: int,
                storage: dict[str, Any] | None = None) -> dict[str, Any]:
    ids = _scope_ids(con, actor)
    if not ids:
        return {
            "period": "day", "start_ms": start_ms, "end_ms": end_ms, "channel_scope": [],
            "channels": {"total": 0, "online": 0, "offline": 0, "offline_names": []},
            "events": {"total": 0, "critical": 0, "warning": 0, "info": 0,
                       "unacked": 0, "by_type": {}},
            "storage": {},
        }
    marks = ",".join("?" for _ in ids)
    rows = con.execute(f"SELECT id, name, status FROM channels WHERE id IN ({marks})", ids).fetchall()
    online = sum(1 for r in rows if str(r["status"]) == "online")
    offline_names = [str(r["name"]) for r in rows if str(r["status"]) != "online"]
    ev = con.execute(
        f"SELECT type, severity, ack_status, COUNT(*) AS n FROM events "
        f"WHERE channel_id IN ({marks}) AND ts >= ? AND ts < ? GROUP BY type, severity, ack_status",
        ids + [start_ms, end_ms],
    ).fetchall()
    total = sum(int(r["n"]) for r in ev)
    sev = {"critical": 0, "warning": 0, "info": 0}
    unacked = 0
    by_type: dict[str, int] = {}
    for r in ev:
        n = int(r["n"])
        s = str(r["severity"] or "info")
        sev[s if s in sev else "info"] += n
        if str(r["ack_status"]) == "pending":
            unacked += n
        t = str(r["type"])
        by_type[t] = by_type.get(t, 0) + n
    st: dict[str, Any] = {}
    if isinstance(storage, dict):
        try:
            cap = round(float(storage.get("capacity_gb", 0) or 0), 2)
            free = round(float(storage.get("free_gb", 0) or 0), 2)
            hours = round(float(storage.get("usable_record_hours", 0) or 0), 2)
            if cap > 0 or free > 0 or hours > 0:
                st = {
                    "capacity_gb": cap, "free_gb": free, "usable_record_hours": hours,
                    "warning": bool(storage.get("warning", False))
                    or (cap > 0 and free / cap < 0.10),
                }
        except (TypeError, ValueError):
            st = {}
    return {
        "period": "day", "start_ms": start_ms, "end_ms": end_ms, "channel_scope": ids,
        "channels": {"total": len(rows), "online": online,
                     "offline": len(rows) - online, "offline_names": offline_names[:5]},
        "events": {"total": total, "critical": sev["critical"], "warning": sev["warning"],
                   "info": sev["info"], "unacked": unacked,
                   "by_type": {EVENT_TYPE_LABELS.get(k, k): v for k, v in sorted(by_type.items())}},
        "storage": st,
    }


def render_daily_template(facts: dict[str, Any], *, date_label: str, period_label: str = "") -> str:
    """确定性运行摘要（≤ 200 字）：通道在线情况 + 事件统计 + 存储余量。"""
    ch = facts.get("channels") or {}
    ev = facts.get("events") or {}
    st = facts.get("storage") or {}
    total_ch = int(ch.get("total") or 0)
    if total_ch <= 0:
        head = f"{date_label}：当前没有可查看的通道"
    else:
        offline = int(ch.get("offline") or 0)
        names = [str(x) for x in (ch.get("offline_names") or []) if str(x).strip()]
        if offline <= 0:
            head = f"{date_label}：共 {total_ch} 路通道，全部在线"
        else:
            ph = ""
            if names:
                ph = ("（" + "、".join(f"「{n}」" for n in names[:3])
                      + ("等" if len(names) > 3 else "") + "）")
            head = f"{date_label}：共 {total_ch} 路通道，{int(ch.get('online') or 0)} 路在线、{offline} 路离线{ph}"
    total_ev = int(ev.get("total") or 0)
    if total_ev <= 0:
        ev_txt = "未记录到事件"
    else:
        ev_txt = (f"新增事件 {total_ev} 条（严重 {int(ev.get('critical') or 0)}、"
                  f"警告 {int(ev.get('warning') or 0)}、提示 {int(ev.get('info') or 0)}）")
        unacked = int(ev.get("unacked") or 0)
        if unacked > 0:
            ev_txt += f"，其中未处理 {unacked} 条"
    if st:
        st_txt = (f"存储剩余 {_fmt_num(st.get('free_gb', 0))} GB"
                  f"（共 {_fmt_num(st.get('capacity_gb', 0))} GB）")
        if float(st.get("usable_record_hours") or 0) > 0:
            st_txt += f"，约可录 {_fmt_hours(st.get('usable_record_hours', 0))} 小时"
        st_txt += "，存在容量告警" if st.get("warning") else "，无容量告警"
    else:
        st_txt = "存储状态暂不可用"
    text = f"{head}；{ev_txt}；{st_txt}。"
    if len(text) > 200:
        text = text[:199].rstrip("，、；") + "…"
    return text


# ============================================================================
# 事件聚合降噪：同通道 + 同类型，相邻事件间隔 ≤ window_ms 合并为一组
# ============================================================================

def aggregate_events(events: list[dict[str, Any]], *, window_ms: int = 5 * 60 * 1000,
                     channel_names: dict[int, str] | None = None) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for e in events:
        if not isinstance(e, dict):
            continue
        try:
            ts = int(e.get("ts") or 0)
            cid = int(e.get("channel_id") or 0)
        except (TypeError, ValueError):
            continue
        rows.append({
            "id": e.get("id"), "channel_id": cid, "ts": ts,
            "type": str(e.get("type") or ""),
            "severity": str(e.get("severity") or "info"),
            "ack_status": str(e.get("ack_status") or "pending"),
            "description": str(e.get("description") or ""),
        })
    rows.sort(key=lambda x: (x["channel_id"], x["type"], x["ts"]))
    names = channel_names or {}
    groups: list[dict[str, Any]] = []
    by_key: dict[tuple[int, str], dict[str, Any]] = {}
    win = max(0, int(window_ms))
    for r in rows:
        key = (r["channel_id"], r["type"])
        g = by_key.get(key)
        if g is not None and r["ts"] - int(g["last_ts"]) <= win:
            g["count"] += 1
            g["last_ts"] = r["ts"]
            g["event_ids"].append(r["id"])
            g["pending_count"] += 1 if r["ack_status"] == "pending" else 0
            if _SEV_RANK.get(r["severity"], 0) > _SEV_RANK.get(g["severity"], 0):
                g["severity"] = r["severity"]
            if r["description"]:
                g["description"] = r["description"]
            if r["ack_status"] == "pending":
                g["ack_status"] = "pending"
        else:
            g = {
                "channel_id": r["channel_id"],
                "channel_name": names.get(r["channel_id"]) or f"{r['channel_id']} 号通道",
                "type": r["type"],
                "type_label": EVENT_TYPE_LABELS.get(r["type"], r["type"]),
                "severity": r["severity"],
                "count": 1,
                "first_ts": r["ts"], "last_ts": r["ts"],
                "event_ids": [r["id"]],
                "pending_count": 1 if r["ack_status"] == "pending" else 0,
                "ack_status": r["ack_status"],
                "description": r["description"],
            }
            by_key[key] = g
            groups.append(g)
    groups.sort(key=lambda g: g["last_ts"], reverse=True)
    total = len(rows)
    merged = max(0, total - len(groups))
    return {
        "window_ms": win,
        "total_events": total,
        "group_count": len(groups),
        "merged_events": merged,
        "noise_reduction": round(merged / total, 3) if total else 0.0,
        "groups": groups[:200],
    }


# ============================================================================
# 告警复核建议（确定性规则；可选 LLM 润色）与摘要事实包
# ============================================================================

_TYPE_ADVICE = {
    "motion_detection": "建议查看对应时段回放确认原因；若为树枝/车流等误报，可考虑调整侦测灵敏度或布防时段。",
    "video_loss": "建议检查摄像头供电与网络链路，并确认该时段录像是否连续。",
    "device_offline": "建议检查设备供电与网络连接，恢复后核对离线时段录像是否完整。",
    "disk_error": "建议立即检查磁盘健康状态与剩余容量，必要时备份重要录像。",
    "illegal_login": "建议核查登录来源与时间，必要时修改弱口令并收紧账号权限。",
}
_HIGH_SEV = ("critical",)


def group_advice(group: dict[str, Any]) -> str:
    """为单个告警组给出确定性复核建议（不调用模型）。"""
    gtype = str(group.get("type") or "")
    advice = _TYPE_ADVICE.get(gtype, "建议查看对应时段录像与事件明细进一步核实。")
    pending = int(group.get("pending_count") or 0)
    count = int(group.get("count") or 0)
    if count >= 5 and gtype == "motion_detection":
        advice = "高频移动侦测：建议先核对现场情况，再考虑调整侦测灵敏度或布防时段。"
    if str(group.get("severity") or "") in _HIGH_SEV and pending > 0:
        return "高优先级：" + advice
    return advice


def attach_group_advice(agg: dict[str, Any]) -> dict[str, Any]:
    """给聚合结果中的每个分组附加 advice 字段（幂等）。"""
    for g in agg.get("groups") or []:
        if isinstance(g, dict) and not g.get("advice"):
            g["advice"] = group_advice(g)
    return agg


def render_alerts_advice_template(agg: dict[str, Any], *, window_min: int) -> str:
    """告警复核总建议（确定性模板，≤ 200 字）。"""
    groups = [g for g in (agg.get("groups") or []) if isinstance(g, dict)]
    total = int(agg.get("total_events") or 0)
    gcount = int(agg.get("group_count") or 0)
    if total <= 0 or not groups:
        return "所选时段内没有告警事件，无需复核。"
    high = [g for g in groups if str(g.get("severity") or "") in _HIGH_SEV
            and int(g.get("pending_count") or 0) > 0]
    merged = int(agg.get("merged_events") or 0)
    pct = int(round(float(agg.get("noise_reduction") or 0) * 100))
    text = f"共 {total} 条事件，按 {window_min} 分钟窗口合并为 {gcount} 组"
    if merged > 0:
        text += f"，减少 {pct}% 重复提醒"
    text += "。"
    if high:
        top = high[0]
        text += (f"其中高优先级 {len(high)} 组，建议优先复核「{top.get('channel_name')}」的"
                 f"{top.get('type_label')}（{int(top.get('count') or 0)} 条）。")
    else:
        top = groups[0]
        text += (f"建议优先复核「{top.get('channel_name')}」的{top.get('type_label')}"
                 f"（{int(top.get('count') or 0)} 条）。")
    if len(text) > 200:
        text = text[:199].rstrip("，、；") + "…"
    return text


def alerts_advice_facts(agg: dict[str, Any], *, window_min: int) -> dict[str, Any]:
    """给 LLM 润色/校验用的紧凑事实包（含所有允许出现的数字）。"""
    groups = []
    for g in (agg.get("groups") or [])[:8]:
        if not isinstance(g, dict):
            continue
        groups.append({
            "channel": g.get("channel_name"), "type": g.get("type_label"),
            "count": int(g.get("count") or 0), "severity": g.get("severity"),
            "pending": int(g.get("pending_count") or 0),
            "advice": g.get("advice") or group_advice(g),
        })
    return {
        "kind": "alerts",
        "window_min": int(window_min),
        "total_events": int(agg.get("total_events") or 0),
        "group_count": int(agg.get("group_count") or 0),
        "merged_events": int(agg.get("merged_events") or 0),
        "noise_reduction": float(agg.get("noise_reduction") or 0),
        "noise_reduction_percent": int(round(float(agg.get("noise_reduction") or 0) * 100)),
        "high_priority_groups": sum(1 for g in groups
                                    if g["severity"] in _HIGH_SEV and g["pending"] > 0),
        "groups": groups,
        "summary_text": str(agg.get("summary_text") or ""),
    }
