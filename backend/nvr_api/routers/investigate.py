"""只读调查 Agent 路由：调查规划执行与 Case 持久化查询。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request

from nvr_api.api_deps import actor_of as _actor, as_int as _as_int, gateway_of as _gw
from nvr_api.common import NvrError, ok, read_conn, transaction
from nvr_api.investigate import service as investigate_svc

router = APIRouter()


@router.post("/api/agent/investigate", summary="只读调查 Agent：规划查询步骤、调用只读工具并生成带证据的 Case")
def agent_investigate(request: Request, body: dict = Body(...)):
    question = str(body.get("question") or body.get("q") or "")
    start = body.get("start")
    end = body.get("end")
    raw_ids = body.get("channel_ids")
    cids = None
    if isinstance(raw_ids, list) and raw_ids:
        cids = sorted({_as_int(x, "channel_ids", minimum=1) for x in raw_ids})
    s_ms = _as_int(start, "start", minimum=0) if start is not None else None
    e_ms = _as_int(end, "end", minimum=1) if end is not None else None
    with transaction() as con:
        a = _actor(request)
        gw = _gw(con, request)
        res = investigate_svc.run_investigation(
            con, gw, a, question=question, start=s_ms, end=e_ms, channel_ids=cids,
            session_id=str(body.get("session_id") or ""))
        gw.audit(action="agent.investigate", target=res["case_no"],
                 params={"question": question[:80], "time_range": res["time_range"],
                         "steps": len(res["steps"]), "read_only": True},
                 risk_level="low", result="success")
        return ok(request, res)


@router.get("/api/agent/cases", summary="调查 Case 列表（本人；管理员可见全部）")
def agent_cases(request: Request, limit: int = Query(default=20, ge=1, le=100)):
    with read_conn() as con:
        return ok(request, investigate_svc.list_cases(con, _actor(request), limit=limit))


@router.get("/api/agent/cases/{case_no}", summary="调查 Case 详情（步骤 / 发现 / 证据）")
def agent_case_detail(request: Request, case_no: str):
    with read_conn() as con:
        return ok(request, investigate_svc.get_case(con, _actor(request), case_no))


@router.post("/api/agent/cases/{case_no}/status", summary="更新调查 Case 状态（确认/关闭）")
def agent_case_status(request: Request, case_no: str, body: dict = Body(...)):
    with transaction() as con:
        res = investigate_svc.update_case_status(
            con, _actor(request), case_no, str(body.get("action") or ""))
        _gw(con, request).audit(action="agent.case.update", target=case_no,
                                params={"status": res["status"]}, risk_level="low",
                                result="success")
        return ok(request, res)
