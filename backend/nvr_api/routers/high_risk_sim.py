"""高危工具只读影响模拟路由（仅管理员，不生成可执行凭据）。"""
from __future__ import annotations

from fastapi import APIRouter, Body, Request

from shared.constants import CONFIRM_TEXT_REQUIRED, HIGH_RISK_TOOLS
from nvr_api.api_deps import actor_of as _actor, gateway_of as _gw
from nvr_api.common import NvrError, ok, transaction
from nvr_api.high_risk import service as high_risk_svc

router = APIRouter()


@router.post("/api/agent/high-risk/simulate", summary="高危工具只读影响模拟（仅管理员；不生成 dry-run_token，不可执行）")
def agent_high_risk_simulate(request: Request, body: dict = Body(...)):
    tool = str(body.get("tool") or "")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    if tool not in HIGH_RISK_TOOLS:
        raise NvrError("INVALID_PARAM", message="仅支持 5 个高危工具的只读影响模拟",
                       details={"tool": tool})
    with transaction() as con:
        a = _actor(request)
        if not a.is_admin:
            raise NvrError("FORBIDDEN", details={"reason": "admin_required"})
        impact = high_risk_svc.compute_impact(con, tool, params)
        _gw(con, request).audit(
            action="high_risk.simulate", target=tool,
            params={"tool": tool, "params": high_risk_svc._visible_params(tool, params)},
            risk_level="low", result="success")
        return ok(request, {
            "tool": tool, "label": high_risk_svc.HIGH_RISK_LABELS.get(tool, tool),
            "simulated": True, "executable": False,
            "requires_confirmation": CONFIRM_TEXT_REQUIRED,
            "impact": impact,
            "note": "仅为只读影响模拟，未生成 dry-run_token，不可直接执行；如需执行请使用高危 GUI 入口三要素。",
        })
