"""规则版本 / 影子回放 / 回滚路由（回滚需输入确认词并同步媒体面）。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Query, Request

from nvr_api.api_deps import actor_of as _actor, as_int as _as_int, gateway_of as _gw
from nvr_api.common import NvrError, ok, read_conn, transaction
from nvr_api.rules_shadow import service as rules_shadow_svc
from nvr_api.tool_gateway import media_client

router = APIRouter()


@router.get("/api/rules/{kind}/{channel_id}/versions", summary="规则版本历史（首次访问以当前规则留基线）")
def rule_versions(request: Request, kind: str, channel_id: int,
                  limit: int = Query(default=20, ge=1, le=100)):
    with transaction() as con:
        res = rules_shadow_svc.list_versions(con, _actor(request), kind, channel_id,
                                             limit=limit)
        return ok(request, res)


@router.post("/api/rules/{kind}/{channel_id}/shadow", summary="规则影子回放（候选规则 vs 当前规则，只读）")
def rule_shadow(request: Request, kind: str, channel_id: int, body: dict = Body(...)):
    candidate = body.get("candidate")
    if not isinstance(candidate, dict):
        raise NvrError("INVALID_PARAM", message="candidate 须为规则对象")
    start = _as_int(body.get("start"), "start", minimum=0)
    end = _as_int(body.get("end"), "end", minimum=1)
    with transaction() as con:
        a = _actor(request)
        res = rules_shadow_svc.shadow_run(
            con, a, kind, channel_id, candidate, start=start, end=end,
            note=str(body.get("note") or ""))
        _gw(con, request).audit(
            action="rule.shadow.run", target=f"channel:{channel_id}",
            params={"kind": kind, "run_id": res["run_id"], "total_events": res["total_events"],
                    "would_trigger": res["would_trigger"], "delta_triggered": res["delta_triggered"],
                    "delta_suppressed": res["delta_suppressed"]},
            risk_level="low", result="success")
        return ok(request, res)


@router.get("/api/rules/{kind}/{channel_id}/shadow-runs", summary="规则影子回放记录")
def rule_shadow_runs(request: Request, kind: str, channel_id: int,
                     limit: int = Query(default=10, ge=1, le=50)):
    with read_conn() as con:
        return ok(request, rules_shadow_svc.list_shadow_runs(
            con, _actor(request), kind, channel_id, limit=limit))


@router.post("/api/rules/{kind}/{channel_id}/rollback", summary="回滚规则到指定版本（需输入「回滚」确认）")
def rule_rollback(request: Request, kind: str, channel_id: int, body: dict = Body(...)):
    version_id = _as_int(body.get("version_id"), "version_id", minimum=1)
    with transaction() as con:
        a = _actor(request)
        res = rules_shadow_svc.rollback(
            con, a, kind, channel_id, version_id=version_id,
            confirm_text=str(body.get("confirm_text") or ""),
            note=str(body.get("note") or ""))
        sync = "ok"
        try:
            if kind == "event_rule":
                media_client.control("set_rule", {"channel_ids": [channel_id],
                                                  "rule": res["current"]})
            else:
                media_client.control("set_policy", {"channel_ids": [channel_id],
                                                    "policy": res["current"]})
        except NvrError:
            sync = "deferred"
        res["effective_sync"] = sync
        _gw(con, request).audit(
            action="rule.rollback", target=f"channel:{channel_id}",
            params={"kind": kind, "version_id": version_id,
                    "rolled_back_to": res["rolled_back_to"], "new_version": res["new_version"]},
            risk_level="medium", result="success")
        return ok(request, res)
