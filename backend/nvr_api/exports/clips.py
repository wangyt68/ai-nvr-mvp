"""智能片段导出：按检索问题 / 时间范围 / 事件，把事件时间点扩成可下载的录像片段计划。

只读 + 短时效签名 URL：
  - 不移动、不复制录像文件，不修改任何状态；
  - 输出按通道合并后的片段区间（重叠或间隔 ≤ merge_gap 的区间合并），每段带
    短时效 HMAC 签名链接（download=1，指向 /internal/playback；签名当前仅在
    nvr_api 侧生成，媒体服务尚未强校验，见安全复核 SEC-01）；
  - 需要 export 功能权限（Capability export）与通道级 can_export 授权，越权返回 FORBIDDEN；
  - 每次调用写一条 record.smart_export 审计（由路由层落库）。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from shared.constants import CAP_EXPORT
from nvr_api.common import NvrError
from nvr_api.permission.rbac import Actor, assert_capability, authorized_channels
from nvr_api.search import service as search_svc
from nvr_api.tool_gateway import media_client

MAX_SPAN_MS = 7 * 86400 * 1000
MAX_CLIPS = 100


def merge_intervals(raw: list[dict[str, Any]], *, gap_ms: int) -> list[dict[str, Any]]:
    """合并重叠或间隔 ≤ gap_ms 的区间，并保留每段关联的 event_ids（去重升序）。"""
    rows = [dict(x) for x in raw if int(x["end"]) > int(x["start"])]
    rows.sort(key=lambda x: (int(x["start"]), int(x["end"])))
    merged: list[dict[str, Any]] = []
    for r in rows:
        if merged:
            last = merged[-1]
            if int(r["start"]) <= int(last["end"]) + max(0, int(gap_ms)):
                if int(r["end"]) > int(last["end"]):
                    last["end"] = int(r["end"])
                for eid in r.get("event_ids") or []:
                    if eid not in last["event_ids"]:
                        last["event_ids"].append(eid)
                continue
        merged.append({
            "start": int(r["start"]), "end": int(r["end"]),
            "event_ids": list(dict.fromkeys(r.get("event_ids") or [])),
        })
    for m in merged:
        m["event_ids"] = sorted(m["event_ids"])
    return merged


def build_clip_plan(events: list[dict[str, Any]], *, range_start: int, range_end: int,
                    pre_ms: int = 5000, post_ms: int = 10000,
                    merge_gap_ms: int = 5000) -> dict[int, list[dict[str, Any]]]:
    """把事件时间点扩成按通道合并后的片段区间。"""
    by_channel: dict[int, list[dict[str, Any]]] = {}
    for e in events:
        try:
            cid = int(e.get("channel_id") or 0)
            ts = int(e.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if cid <= 0:
            continue
        s = max(int(range_start), ts - max(0, int(pre_ms)))
        en = min(int(range_end), ts + max(0, int(post_ms)))
        if en <= s:
            # 前拓/后拓均为 0 时至少保留 1 秒片段（避免零长度区间）
            en = min(int(range_end), s + 1000)
        if en <= s:
            continue
        by_channel.setdefault(cid, []).append({
            "start": s, "end": en,
            "event_ids": [int(e["id"])] if e.get("id") is not None else [],
        })
    return {cid: merge_intervals(rows, gap_ms=merge_gap_ms)
            for cid, rows in by_channel.items()}


def _filter_events(con: sqlite3.Connection, *, use_ids: list[int], start: int, end: int,
                   q: str | None, names: dict[int, str]) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in use_ids)
    rows = [dict(r) for r in con.execute(
        f"SELECT id, channel_id, ts, type, severity, ack_status, description "
        f"FROM events WHERE channel_id IN ({marks}) AND ts >= ? AND ts < ? "
        f"ORDER BY ts ASC LIMIT 5000",
        use_ids + [start, end]).fetchall()]
    text = str(q or "").strip()
    if not text:
        return rows
    etypes = search_svc.detect_event_types(text)
    keywords = search_svc.extract_keywords(text)
    if not etypes and not keywords:
        return rows
    out: list[dict[str, Any]] = []
    for r in rows:
        label = search_svc.EVENT_TYPE_LABELS.get(str(r["type"]), str(r["type"]))
        cname = names.get(int(r["channel_id"]), "")
        hay = f"{r['description']} {label} {r['type']} {cname}".lower()
        if etypes and str(r["type"]) in etypes:
            out.append(r)
            continue
        if any(kw in hay for kw in keywords):
            out.append(r)
    return out


def smart_export(con: sqlite3.Connection, actor: Actor, *, start: int, end: int,
                 q: str | None = None, channel_ids: list[int] | None = None,
                 pre_sec: int = 5, post_sec: int = 10, merge_gap_sec: int = 5) -> dict[str, Any]:
    """生成智能片段导出计划（只读 + 短时效下载链接）。"""
    assert_capability(actor, CAP_EXPORT)
    if start < 0 or end <= start:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    if end - start > MAX_SPAN_MS:
        raise NvrError("INVALID_PARAM", message="单次导出时间跨度不得超过 7 天")
    if not (0 <= int(pre_sec) <= 60 and 0 <= int(post_sec) <= 300):
        raise NvrError("INVALID_PARAM", message="前拓 0~60 秒、后拓 0~300 秒")
    if not (0 <= int(merge_gap_sec) <= 60):
        raise NvrError("INVALID_PARAM", message="合并间隔 0~60 秒")
    scope = authorized_channels(con, actor, CAP_EXPORT)
    if channel_ids:
        illegal = sorted(set(channel_ids) - scope)
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal,
                                                "capability": CAP_EXPORT})
        use_ids = sorted(set(channel_ids))
    else:
        use_ids = sorted(scope)
    if not use_ids:
        raise NvrError("FORBIDDEN", details={"capability": CAP_EXPORT,
                                            "reason": "no_exportable_channel"})
    names = {int(r["id"]): str(r["name"]) for r in con.execute(
        "SELECT id, name FROM channels WHERE id IN (" + ",".join("?" for _ in use_ids) + ")",
        use_ids).fetchall()}
    events = _filter_events(con, use_ids=use_ids, start=start, end=end, q=q, names=names)
    plan = build_clip_plan(
        events, range_start=start, range_end=end,
        pre_ms=int(pre_sec) * 1000, post_ms=int(post_sec) * 1000,
        merge_gap_ms=int(merge_gap_sec) * 1000,
    )
    items: list[dict[str, Any]] = []
    for cid in sorted(plan):
        for seg in plan[cid]:
            if len(items) >= MAX_CLIPS:
                break
            url, exp_ms = media_client.sign_url(
                f"/internal/playback/{cid}", user_id=actor.user_id,
                session_id=actor.auth_session_id,
            )
            s, en = int(seg["start"]), int(seg["end"])
            items.append({
                "channel_id": cid, "channel_name": names.get(cid, f"{cid} 号通道"),
                "start": s, "end": en, "duration_sec": round((en - s) / 1000, 1),
                "event_ids": seg["event_ids"],
                "download_url": f"{url}&start={s}&end={en}&download=1",
                "expires_at": exp_ms,
            })
    total_sec = round(sum(i["duration_sec"] for i in items), 1)
    truncated = len(items) >= MAX_CLIPS
    summary = (f"匹配到 {len(events)} 条事件，合并为 {len(items)} 个可下载片段"
               f"（合计 {total_sec} 秒）。" if items else
               f"在所选范围内未匹配到事件，无可导出片段。")
    return {
        "q": q or "", "start": start, "end": end,
        "channel_ids": use_ids,
        "params": {"pre_sec": int(pre_sec), "post_sec": int(post_sec),
                   "merge_gap_sec": int(merge_gap_sec)},
        "events_matched": len(events),
        "total": len(items),
        "total_duration_sec": total_sec,
        "truncated": truncated,
        "items": items,
        "summary_text": summary,
        "note": "片段链接为短时效签名 URL，请及时下载；媒体服务当前不做签名强校验，请勿暴露 8001 端口",
    }
