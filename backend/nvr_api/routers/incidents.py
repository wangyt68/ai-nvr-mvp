"""事件卡（Incident）路由：只读派生、列表、详情与人工确认/驳回回写。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request

from nvr_api.api_deps import actor_of as _actor, as_int as _as_int, gateway_of as _gw
from nvr_api.common import ok, read_conn, transaction
from nvr_api.incidents import service as incidents_svc

router = APIRouter()


@router.post("/api/incidents/refresh", summary="从事件派生/更新事件卡（只读派生，不改事件）")
def incidents_refresh(request: Request, body: dict = Body(...)):
    start = _as_int(body.get("start"), "start", minimum=0)
    end = _as_int(body.get("end"), "end", minimum=1)
    window_min = _as_int(body.get("window_min", 5), "window_min", minimum=1, maximum=120)
    with transaction() as con:
        a = _actor(request)
        res = incidents_svc.sync_incidents(con, a, start_ms=start, end_ms=end,
                                           window_min=window_min)
        _gw(con, request).audit(action="incident.refresh", params={
            "start": start, "end": end, "window_min": window_min,
            "created": res["created"], "updated": res["updated"]},
            risk_level="low", result="success")
        return ok(request, res)


@router.get("/api/incidents", summary="事件卡列表（按通道数据范围过滤）")
def incidents_list(request: Request, status: str | None = Query(default=None),
                   channel_ids: str | None = Query(default=None),
                   start: int | None = Query(default=None, ge=0),
                   end: int | None = Query(default=None, ge=0),
                   limit: int = Query(default=50, ge=1, le=200)):
    a = _actor(request)
    cids = ([int(x) for x in channel_ids.split(",") if x.strip().isdigit()]
            if channel_ids else None)
    with read_conn() as con:
        return ok(request, incidents_svc.list_incidents(
            con, a, status=status, channel_ids=cids, start=start, end=end, limit=limit))


@router.get("/api/incidents/{incident_id}", summary="事件卡详情（证据卡：事件 + 录像片段 + 置信度 + 建议）")
def incidents_detail(request: Request, incident_id: int):
    with read_conn() as con:
        return ok(request, incidents_svc.get_incident(con, _actor(request), incident_id))


@router.post("/api/incidents/{incident_id}/feedback", summary="事件卡确认/驳回并回写关联事件状态")
def incidents_feedback(request: Request, incident_id: int, body: dict = Body(...)):
    with transaction() as con:
        a = _actor(request)
        res = incidents_svc.feedback(
            con, a, incident_id, action=str(body.get("action") or ""),
            note=str(body.get("note") or ""))
        _gw(con, request).audit(
            action="incident.feedback", target=f"incident:{incident_id}",
            params={"action": res["feedback_result"]["action"],
                    "status": res["feedback_result"]["status"],
                    "events_updated": res["feedback_result"]["events_updated"]},
            risk_level="low", result="success")
        return ok(request, res)
