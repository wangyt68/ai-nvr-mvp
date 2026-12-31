"""场景技能包与场景记忆路由（只读巡检清单 + 人工备注）。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request

from nvr_api.api_deps import actor_of as _actor, as_int as _as_int, gateway_of as _gw
from nvr_api.common import NvrError, ok, read_conn, transaction
from nvr_api.skills import service as skills_svc

router = APIRouter()


@router.get("/api/skills", summary="场景技能包列表（周界 / 消防通道 / 值班室）")
def skills_list(request: Request):
    _actor(request)
    with read_conn() as con:
        return ok(request, skills_svc.list_packs(con))


@router.post("/api/skills/{skill_id}/run", summary="执行场景技能包（只读巡检清单）")
def skills_run(request: Request, skill_id: str, body: dict = Body(default_factory=dict)):
    raw_ids = body.get("channel_ids") if isinstance(body, dict) else None
    cids = None
    if isinstance(raw_ids, list) and raw_ids:
        cids = sorted({_as_int(x, "channel_ids", minimum=1) for x in raw_ids})
    start = body.get("start") if isinstance(body, dict) else None
    end = body.get("end") if isinstance(body, dict) else None
    s_ms = _as_int(start, "start", minimum=0) if start is not None else None
    e_ms = _as_int(end, "end", minimum=1) if end is not None else None
    with transaction() as con:
        gw = _gw(con, request)
        res = skills_svc.run_skill(con, gw, _actor(request), skill_id,
                                   channel_ids=cids, start=s_ms, end=e_ms)
        gw.audit(action="skill.run", target=skill_id,
                 params={"status": res["status"], "checks": len(res["checks"]),
                         "channel_ids": res["channel_ids"]},
                 risk_level="low", result="success")
        return ok(request, res)


@router.get("/api/skills/memory", summary="场景记忆（人工备注 + 事件卡反馈统计）")
def skills_memory(request: Request, scene: str | None = Query(default=None),
                  limit: int = Query(default=20, ge=1, le=100)):
    with read_conn() as con:
        return ok(request, skills_svc.list_memory(con, _actor(request),
                                                  scene=scene, limit=limit))


@router.post("/api/skills/memory", summary="新增场景记忆备注")
def skills_memory_add(request: Request, body: dict = Body(...)):
    raw_cid = body.get("channel_id")
    cid = _as_int(raw_cid, "channel_id", minimum=1) if raw_cid is not None else None
    with transaction() as con:
        res = skills_svc.add_memory(con, _actor(request), scene=str(body.get("scene") or ""),
                                    note=str(body.get("note") or ""), channel_id=cid)
        _gw(con, request).audit(action="skill.memory.add", target=str(res["scene"]),
                                params={"scene": res["scene"], "channel_id": cid},
                                risk_level="low", result="success")
        return ok(request, res)
