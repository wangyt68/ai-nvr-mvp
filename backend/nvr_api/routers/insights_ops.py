"""读侧运营扩展路由：混合检索、智能片段导出、告警复核建议、每日摘要润色/推送/历史。

由 `nvr_api.main` 以 `app.include_router` 挂载；路径、请求体与响应契约与原内联定义一致。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query, Request

from shared.constants import CAP_CONFIG, CAP_PLAYBACK
from nvr_api.api_deps import actor_of as _actor, as_int as _as_int, gateway_of as _gw
from nvr_api.common import NvrError, ok, read_conn, transaction
from nvr_api.exports import clips as clips_svc
from nvr_api.insights import digest as digest_svc
from nvr_api.insights import service as insights_svc
from nvr_api.permission import rbac
from nvr_api.search import service as search_svc

router = APIRouter()


@router.get("/api/search", summary="读侧混合检索（事件 + 录像片段；支持自然语言时间/类型/通道）")
def search_endpoint(request: Request, q: str = Query(..., min_length=1, max_length=128),
                    start: int | None = Query(default=None, ge=0),
                    end: int | None = Query(default=None, ge=0),
                    channel_ids: str | None = Query(default=None),
                    kinds: str | None = Query(default=None),
                    limit: int = Query(default=20, ge=1, le=50)):
    a = _actor(request)
    cids = ([int(x) for x in channel_ids.split(",") if x.strip().isdigit()]
            if channel_ids else None)
    klist = [k.strip() for k in kinds.split(",") if k.strip() in ("event", "recording")] \
        if kinds else None
    with read_conn() as con:
        res = search_svc.search(con, a, q, start=start, end=end, channel_ids=cids,
                                kinds=klist, limit=limit)
        return ok(request, res)


@router.post("/api/records/smart-export", summary="智能片段导出计划（需 export 权限；只读 + 短时效下载链接）")
def records_smart_export(request: Request, body: dict = Body(...)):
    q = str(body.get("q") or "")[:128] or None
    start = _as_int(body.get("start"), "start", minimum=0)
    end = _as_int(body.get("end"), "end", minimum=1)
    pre = _as_int(body.get("pre_sec", 5), "pre_sec", minimum=0, maximum=60)
    post = _as_int(body.get("post_sec", 10), "post_sec", minimum=0, maximum=300)
    gap = _as_int(body.get("merge_gap_sec", 5), "merge_gap_sec", minimum=0, maximum=60)
    raw_ids = body.get("channel_ids")
    cids = None
    if isinstance(raw_ids, list) and raw_ids:
        cids = sorted({_as_int(x, "channel_ids", minimum=1) for x in raw_ids})
    with transaction() as con:
        a = _actor(request)
        res = clips_svc.smart_export(con, a, start=start, end=end, q=q, channel_ids=cids,
                                     pre_sec=pre, post_sec=post, merge_gap_sec=gap)
        _gw(con, request).audit(
            action="record.smart_export", target=",".join(str(x) for x in res["channel_ids"]),
            params={"q": q or "", "start": start, "end": end, "pre_sec": pre,
                    "post_sec": post, "merge_gap_sec": gap, "segments": res["total"]},
            risk_level="medium", result="success")
        return ok(request, res)


# ---- 洞察扩展：告警复核建议 / 每日摘要润色与推送 ----
@router.post("/api/insights/alerts/advice", summary="告警复核建议（确定性建议 + 可选 LLM 润色）")
def insights_alerts_advice(request: Request, body: dict = Body(...)):
    a = _actor(request)
    start = _as_int(body.get("start"), "start", minimum=0)
    end = _as_int(body.get("end"), "end", minimum=1)
    window_min = _as_int(body.get("window_min", 5), "window_min", minimum=1, maximum=120)
    if start >= end:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    if end - start > 30 * 86400 * 1000:
        raise NvrError("INVALID_PARAM", message="时间跨度不得超过 30 天")
    ids = body.get("channel_ids")
    with read_conn() as con:
        scope = rbac.authorized_channels(con, a, CAP_PLAYBACK)
        if ids:
            if not isinstance(ids, list):
                raise NvrError("INVALID_PARAM", message="channel_ids 须为数组")
            use_ids = sorted({_as_int(x, "channel_ids", minimum=1) for x in ids})
            illegal = sorted(set(use_ids) - scope)
            if illegal:
                raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        else:
            use_ids = sorted(scope)
        evs: list[dict[str, Any]] = []
        names: dict[int, str] = {}
        if use_ids:
            marks = ",".join("?" for _ in use_ids)
            evs = [dict(r) for r in con.execute(
                f"SELECT id, channel_id, ts, type, severity, ack_status, description "
                f"FROM events WHERE channel_id IN ({marks}) AND ts >= ? AND ts < ? "
                f"ORDER BY ts ASC LIMIT 5000", use_ids + [start, end]).fetchall()]
            names = {int(r["id"]): str(r["name"]) for r in con.execute(
                f"SELECT id, name FROM channels WHERE id IN ({marks})", use_ids).fetchall()}
    agg = insights_svc.attach_group_advice(insights_svc.aggregate_events(
        evs, window_ms=window_min * 60000, channel_names=names))
    agg["window_min"] = window_min
    agg["summary_text"] = (
        f"共 {agg['total_events']} 条事件，按 {window_min} 分钟窗口合并为 {agg['group_count']} 组"
        + (f"，减少 {int(round(agg['noise_reduction'] * 100))}% 重复提醒"
           if agg["total_events"] else "") + "。")
    template = insights_svc.render_alerts_advice_template(agg, window_min=window_min)
    facts = insights_svc.alerts_advice_facts(agg, window_min=window_min)
    advice = digest_svc.polish_insight("alerts", facts, template)
    return ok(request, {
        **agg,
        "advice": {
            **advice,
            "per_group": [{"channel_id": g["channel_id"], "channel_name": g["channel_name"],
                           "type": g["type"], "type_label": g["type_label"],
                           "count": g["count"], "severity": g["severity"],
                           "advice": g["advice"]} for g in agg["groups"][:20]],
        },
    })


@router.post("/api/insights/daily/polish", summary="每日摘要润色并归档（确定性模板 + 可选 LLM 润色）")
def insights_daily_polish(request: Request, body: dict = Body(default_factory=dict)):
    date = body.get("date") if isinstance(body, dict) else None
    with transaction() as con:
        a = _actor(request)
        rbac.assert_capability(a, CAP_CONFIG)
        facts, _storage, template = digest_svc.compute_daily(con, a, date)
        summary = digest_svc.polish_insight("daily", facts, template)
        rec = digest_svc.upsert_digest(con, date_str=str(facts["date"]),
                                       text=summary["text"], mode=summary["mode"], facts=facts)
        _gw(con, request).audit(action="insight.daily.polish", target=f"date:{facts['date']}",
                                params={"date": facts["date"], "mode": summary["mode"],
                                        "status": summary["status"]},
                                risk_level="low", result="success")
        return ok(request, {"date": facts["date"], "facts": facts, "summary": summary,
                            "record": {k: rec.get(k) for k in (
                                "date", "summary", "mode", "pushed_at", "push_status")}})


@router.post("/api/insights/daily/push", summary="生成并推送每日摘要（仅管理员；可选 webhook）")
def insights_daily_push(request: Request, body: dict = Body(default_factory=dict)):
    date = body.get("date") if isinstance(body, dict) else None
    polish = bool(body.get("polish", True)) if isinstance(body, dict) else True
    force = bool(body.get("force", False)) if isinstance(body, dict) else False
    with transaction() as con:
        a = _actor(request)
        if not a.is_admin:
            raise NvrError("FORBIDDEN", details={"reason": "admin_required"})
        res = digest_svc.push_daily_digest(con, a, date_str=date, polish=polish,
                                           force=force)
        _gw(con, request).audit(
            action="insight.digest.push", target=f"date:{res['date']}",
            params={"date": res["date"], "push_status": res["push_status"],
                    "webhook_configured": res["webhook_configured"],
                    "manual": True, "force": force},
            risk_level="low",
            result="success" if res["push_status"] != "failed" else "failed")
        return ok(request, res)


@router.get("/api/insights/daily/history", summary="每日摘要归档历史（已生成/推送记录）")
def insights_daily_history(request: Request, limit: int = Query(default=14, ge=1, le=60)):
    _actor(request)
    with read_conn() as con:
        items = digest_svc.list_digests(con, limit=limit)
    return ok(request, {"items": items, "total": len(items)})
