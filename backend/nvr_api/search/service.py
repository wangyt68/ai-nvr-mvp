"""读侧语义检索（事件 + 录像片段混合检索）。

无外部依赖的轻量检索：
  - 中文分词：CJK 二元组 + 英文词；
  - 同义词/意图词典：把「有人闯入」「掉线」「黑屏」等自然表达映射到事件类型；
  - 时间解析：「昨天 / 今天 / 前天 / 最近 3 小时 / 近 7 天 / 本周 / 上周」；
  - 字段加权打分：事件类型命中 > 通道名命中 > 描述关键词命中 > 时间新近度；
  - 录像片段按通道调用 media_daemon 内部索引（不可达时静默跳过，不影响事件结果）。

只读、不做任何变更、不需要外部模型即可工作；后续可叠加 embedding 排序。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from shared.constants import CAP_PLAYBACK
from shared.utils import now_ms as _now_ms

from nvr_api.common import NvrError
from nvr_api.permission.rbac import Actor, authorized_channels
from nvr_api.tool_gateway import media_client

EVENT_TYPE_LABELS = {
    "motion_detection": "移动侦测",
    "video_loss": "视频丢失",
    "device_offline": "设备离线",
    "disk_error": "磁盘异常",
    "illegal_login": "非法登录",
}

# 自然语言表达 → 事件类型（用于意图映射与关键词扩展）
EVENT_TYPE_TERMS: dict[str, tuple[str, ...]] = {
    "motion_detection": (
        "移动侦测", "移动", "侦测", "有人", "人影", "活动", "闯入", "经过", "运动",
        "motion", "检测到人",
    ),
    "video_loss": (
        "视频丢失", "丢失", "黑屏", "无画面", "没画面", "信号丢失", "断流", "画面丢失",
    ),
    "device_offline": (
        "设备离线", "离线", "掉线", "断线", "不在线", "失联", "连接不上", "离线状态",
    ),
    "disk_error": (
        "磁盘异常", "磁盘", "硬盘", "磁盘错误", "存储异常", "storage error", "disk",
    ),
    "illegal_login": (
        "非法登录", "登录失败", "破解", "密码错误", "异常登录", "暴力破解", "尝试登录",
    ),
}

EVENT_HINTS = ("事件", "告警", "报警", "异常", "记录", "日志", "发生了什么")
RECORDING_HINTS = ("录像", "回放", "片段", "录了", "录制", "视频", "监控画面", "画面")

# 仅用于从「关键词」中剔除的口语/疑问/功能词（避免污染打分的二元组）
_STOP_PHRASES = (
    "昨天", "今天", "前天", "本周", "上周", "最近", "近", "过去", "这周",
    "有哪些", "哪些", "有没有", "多少次", "几次", "几个", "多少", "什么", "怎么样",
    "帮我", "请问", "请", "查询", "查一下", "看一下", "看看", "一下", "里", "中",
    "的", "了", "吗", "呢", "在", "有", "和", "与", "及", "时间段", "内", "期间",
    "录像", "回放", "片段", "视频", "事件", "告警", "报警", "记录", "所有", "全部",
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ASCII_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{1,}")
_CHANNEL_NUM_RE = re.compile(r"(\d{1,4})\s*号通道")
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _local_dt(ms: int | None = None) -> datetime:
    return (datetime.fromtimestamp(ms / 1000).astimezone()
            if ms is not None else datetime.now().astimezone())


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _num(token: str, default: int) -> int:
    t = token.strip()
    if t.isdigit():
        return max(1, int(t))
    if t in _CN_NUM:
        return _CN_NUM[t]
    return default


def resolve_time_range(text: str, now_ms: int | None = None) -> tuple[int, int, str] | None:
    """从自然语言中解析时间范围（本地时区），无时间表达返回 None。"""
    t = str(text or "")
    now = _local_dt(now_ms)
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if "前天" in t:
        s = today0 - timedelta(days=2)
        return _ms(s), _ms(s + timedelta(days=1)), "前天"
    if "昨天" in t or "昨日" in t:
        s = today0 - timedelta(days=1)
        return _ms(s), _ms(today0), "昨天"
    if "今天" in t or "今日" in t:
        return _ms(today0), _ms(now), "今天"
    m = re.search(r"(?:最近|近|过去)\s*(\d+|[一两二三四五六七八九十]+)?\s*(分钟|小时|天|日|周|星期)", t)
    if m:
        n = _num(m.group(1) or "", 1)
        unit = m.group(2)
        if unit == "分钟":
            s = now - timedelta(minutes=n)
        elif unit == "小时":
            s = now - timedelta(hours=n)
        elif unit in ("周", "星期"):
            s = now - timedelta(days=7 * n)
        else:
            s = now - timedelta(days=n)
        label = f"最近 {n} {unit}"
        return _ms(s), _ms(now), label
    if "上周" in t:
        start = today0 - timedelta(days=today0.isoweekday() + 6)
        return _ms(start), _ms(start + timedelta(days=7)), "上周"
    if "本周" in t or "这周" in t:
        start = today0 - timedelta(days=today0.isoweekday() - 1)
        return _ms(start), _ms(now), "本周"
    return None


def _strip_phrases(text: str) -> str:
    s = str(text or "")
    # 先去掉时间表达与类型同义词（它们走专门通道），再瞬时剔除停用词
    s = re.sub(r"(?:最近|近|过去)\s*(?:\d+|[一两二三四五六七八九十]+)?\s*(?:分钟|小时|天|日|周|星期)", " ", s)
    for phrase in sorted(_STOP_PHRASES, key=len, reverse=True):
        s = s.replace(phrase, " ")
    for terms in EVENT_TYPE_TERMS.values():
        for term in sorted(terms, key=len, reverse=True):
            s = s.replace(term, " ")
    return s


def extract_keywords(text: str) -> list[str]:
    """从自然语言提取检索关键词：CJK 二元组 + 英文词（去重保序）。"""
    rest = _strip_phrases(text)
    out: list[str] = []

    def add(tok: str) -> None:
        tok = tok.strip().lower()
        if len(tok) >= 2 and tok not in out:
            out.append(tok)

    for run in _CJK_RUN_RE.findall(rest):
        add(run)
        for i in range(len(run) - 1):
            add(run[i:i + 2])
    for word in _ASCII_WORD_RE.findall(rest):
        add(word)
    return out[:24]


def detect_event_types(text: str) -> list[str]:
    t = str(text or "").lower()
    hits: list[str] = []
    for etype, terms in EVENT_TYPE_TERMS.items():
        if any(term.lower() in t for term in terms):
            hits.append(etype)
    return hits


def wants_recording(text: str) -> bool:
    return any(h in str(text or "") for h in RECORDING_HINTS)


def has_event_hint(text: str) -> bool:
    t = str(text or "")
    return any(h in t for h in EVENT_HINTS)


def parse_query(con: sqlite3.Connection, actor: Actor, text: str, *,
                now_ms: int | None = None) -> dict[str, Any]:
    """解析检索问题：时间范围 / 事件类型 / 通道 / 关键词 / 检索模式。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    scope = sorted(authorized_channels(con, actor, CAP_PLAYBACK))
    channels: dict[int, str] = {}
    if scope:
        marks = ",".join("?" for _ in scope)
        channels = {int(r["id"]): str(r["name"])
                    for r in con.execute(
                        f"SELECT id, name FROM channels WHERE id IN ({marks})", scope).fetchall()}
    matched_ids: list[int] = []
    t = str(text or "")
    for cid, name in channels.items():
        if name and name in t:
            matched_ids.append(cid)
    for m in _CHANNEL_NUM_RE.finditer(t):
        cid = int(m.group(1))
        if cid in channels and cid not in matched_ids:
            matched_ids.append(cid)
    tr = resolve_time_range(t, now)
    etypes = detect_event_types(t)
    rec = wants_recording(t)
    ev_hint = has_event_hint(t)
    include_recording = rec or (not etypes and not ev_hint)
    include_event = not (rec and not ev_hint and not etypes)
    return {
        "text": t,
        "time_range": {"start": tr[0], "end": tr[1], "label": tr[2]} if tr else None,
        "event_types": etypes,
        "channels": [{"id": c, "name": channels.get(c, f"{c} 号通道")} for c in matched_ids],
        "keywords": extract_keywords(t),
        "include_event": include_event,
        "include_recording": include_recording,
        "scope_channel_ids": scope,
    }


def _recording_segments(channel_id: int, start: int, end: int) -> list[dict[str, Any]]:
    try:
        data = media_client.get_recordings(channel_id, start, end)
    except Exception:  # noqa: BLE001 - 媒体服务不可达时只返回事件结果
        return []
    segs = (data or {}).get("segments") if isinstance(data, dict) else None
    if not isinstance(segs, list):
        return []
    out: list[dict[str, Any]] = []
    for s in segs:
        if not isinstance(s, dict):
            continue
        try:
            st, en = int(s.get("start") or 0), int(s.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if en <= st:
            continue
        out.append({
            "channel_id": channel_id, "start": st, "end": en,
            "duration_sec": round((en - st) / 1000, 1),
            "size_bytes": s.get("size_bytes") or s.get("size") or 0,
            "path": s.get("path") or "",
        })
    return out


def search(con: sqlite3.Connection, actor: Actor, q: str, *,
           start: int | None = None, end: int | None = None,
           channel_ids: list[int] | None = None, kinds: list[str] | None = None,
           limit: int = 20, now_ms: int | None = None) -> dict[str, Any]:
    """混合检索：返回排序后的统一结果列表（事件 + 录像片段）。"""
    now = int(now_ms if now_ms is not None else _now_ms())
    parsed = parse_query(con, actor, q, now_ms=now)
    scope = list(parsed["scope_channel_ids"])
    if not scope:
        return _empty(q, parsed, limit, "当前账号没有可查看的通道")
    if channel_ids:
        illegal = sorted(set(channel_ids) - set(scope))
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        use_ids = sorted(set(channel_ids))
    elif parsed["channels"]:
        use_ids = [c["id"] for c in parsed["channels"]]
    else:
        use_ids = scope

    tr = parsed["time_range"]
    if start is not None or end is not None:
        if start is None or end is None or start < 0 or end <= start:
            raise NvrError("INVALID_PARAM", message="start 与 end 须同时提供且 start < end")
        if end - start > 90 * 86400 * 1000:
            raise NvrError("INVALID_PARAM", message="检索时间跨度不得超过 90 天")
        rng = {"start": int(start), "end": int(end), "label": "指定时间范围"}
    elif tr:
        rng = tr
    else:
        rng = {"start": now - 24 * 3600 * 1000, "end": now, "label": "最近 24 小时"}

    modes = set(kinds or [])
    want_event = ("event" in modes) if modes else bool(parsed["include_event"])
    want_rec = ("recording" in modes) if modes else bool(parsed["include_recording"])

    names = {int(r["id"]): str(r["name"]) for r in con.execute(
        "SELECT id, name FROM channels WHERE id IN (" + ",".join("?" for _ in use_ids) + ")",
        use_ids).fetchall()}
    keywords: list[str] = parsed["keywords"]
    etypes: list[str] = parsed["event_types"]
    matched_channels = {c["id"] for c in parsed["channels"]}
    generic = not keywords and not etypes

    items: list[dict[str, Any]] = []
    warnings: list[str] = []
    if want_event:
        marks = ",".join("?" for _ in use_ids)
        type_sql = ""
        type_args: list[Any] = []
        if etypes:
            type_sql = " AND type IN (" + ",".join("?" for _ in etypes) + ")"
            type_args = list(etypes)
        rows = con.execute(
            f"SELECT id, channel_id, ts, type, severity, ack_status, description, confidence "
            f"FROM events WHERE channel_id IN ({marks}) AND ts >= ? AND ts < ?{type_sql} "
            f"ORDER BY ts DESC LIMIT 2000",
            use_ids + [rng["start"], rng["end"]] + type_args,
        ).fetchall()
        for r in rows:
            cid = int(r["channel_id"])
            etype = str(r["type"])
            label = EVENT_TYPE_LABELS.get(etype, etype)
            desc = str(r["description"] or "")
            cname = names.get(cid, f"{cid} 号通道")
            hay = f"{desc} {label} {etype} {cname}".lower()
            score = 0.0
            matched: list[str] = []
            if etype in etypes:
                score += 5
                matched.append(label)
            if cid in matched_channels:
                score += 3
            for kw in keywords:
                if kw in hay:
                    score += 2
                    if kw not in matched:
                        matched.append(kw)
            if generic:
                score += 1
            if score <= 0:
                continue
            # 新近度轻微加权（同分时更近的事件排前）
            age_days = max(0.0, (now - int(r["ts"])) / 86400000)
            score += max(0.0, 0.5 - age_days * 0.01)
            items.append({
                "kind": "event", "score": round(score, 3), "matched": matched[:6],
                "id": int(r["id"]), "channel_id": cid, "channel_name": cname,
                "ts": int(r["ts"]), "type": etype, "type_label": label,
                "severity": str(r["severity"]), "ack_status": str(r["ack_status"]),
                "description": desc,
            })

    rec_truncated = False
    if want_rec:
        r_start, r_end = int(rng["start"]), int(rng["end"])
        if r_end - r_start > 7 * 86400 * 1000:
            r_start = r_end - 7 * 86400 * 1000
            rec_truncated = True
        for cid in use_ids:
            cname = names.get(cid, f"{cid} 号通道")
            for seg in _recording_segments(cid, r_start, r_end):
                score = 2.0
                matched = []
                if cid in matched_channels:
                    score += 3
                for kw in keywords:
                    if kw in cname.lower() or kw in "录像 片段":
                        score += 1.5
                        if kw not in matched:
                            matched.append(kw)
                items.append({
                    "kind": "recording", "score": round(score, 3), "matched": matched[:6],
                    "channel_id": cid, "channel_name": cname,
                    "start": seg["start"], "end": seg["end"],
                    "duration_sec": seg["duration_sec"], "size_bytes": seg["size_bytes"],
                })
        if rec_truncated:
            warnings.append("录像片段检索仅覆盖所选时间范围的最后 7 天")

    items.sort(key=lambda x: (x["score"], x.get("ts") or x.get("end") or 0), reverse=True)
    total = len(items)
    ev_n = sum(1 for x in items if x["kind"] == "event")
    rec_n = total - ev_n
    top = items[:max(1, min(int(limit), 50))]
    summary = (f"在{rng['label']}内按「{q}」检索到 {total} 条结果"
               f"（事件 {ev_n} 条、录像片段 {rec_n} 条）。")
    return {
        "query": q,
        "parsed": {
            "keywords": keywords,
            "event_types": etypes,
            "channels": parsed["channels"],
            "time_range": rng,
            "modes": [m for m, on in (("event", want_event), ("recording", want_rec)) if on],
        },
        "total": total,
        "counts": {"event": ev_n, "recording": rec_n},
        "limit": max(1, min(int(limit), 50)),
        "items": top,
        "warnings": warnings,
        "summary_text": summary,
    }


def _empty(q: str, parsed: dict[str, Any], limit: int, reason: str) -> dict[str, Any]:
    return {
        "query": q,
        "parsed": {"keywords": parsed["keywords"], "event_types": parsed["event_types"],
                   "channels": parsed["channels"], "time_range": parsed["time_range"],
                   "modes": []},
        "total": 0, "counts": {"event": 0, "recording": 0}, "limit": limit,
        "items": [], "warnings": [reason],
        "summary_text": f"在可查看范围内没有检索到与「{q}」相关的结果。",
    }
