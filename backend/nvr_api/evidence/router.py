"""P1 证据层 REST 路由（`/api/evidence/*`）。

边界：
  - 读/描述/证据包工具经 `EvidenceService.call_tool` 统一强校验并写审计；
  - 数据范围按 JWT 用户重算 `CAP_PREVIEW` 授权通道并在 SQL 层下推；
  - 协商目录（catalog）与事件入库仅管理员可用，供 ONVIF / GB28181 / 外部适配器调用；
  - `propose_change` 仅作为契约保留，不在此暴露执行入口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query, Request
from pydantic import ValidationError

from shared.constants import CAP_CONFIG, CAP_PREVIEW
from nvr_api.common import NvrError, ok, transaction
from nvr_api.evidence.service import EvidenceError, EvidenceService
from nvr_api.permission import rbac

router = APIRouter(prefix="/api/evidence", tags=["evidence"])

_ALLOWED_PROTOCOLS = ("onvif", "gb28181", "rtsp_mock", "vendor_api")


def _actor(request: Request) -> rbac.Actor:
    actor = getattr(request.state, "actor", None)
    if actor is None:
        raise NvrError("UNAUTHORIZED")
    return actor


def _service(con, request: Request) -> EvidenceService:
    actor = _actor(request)
    return EvidenceService(
        con, actor_id=actor.user_id,
        allowed_channel_ids=rbac.authorized_channels(con, actor, CAP_PREVIEW),
    )


def _require_admin(request: Request) -> rbac.Actor:
    actor = _actor(request)
    if not actor.is_admin:
        raise NvrError("FORBIDDEN", details={"reason": "admin_required"})
    return actor


def _call(svc: EvidenceService, name: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        return svc.call_tool(name, params)
    except EvidenceError as exc:
        code = "INVALID_PARAM" if exc.code in ("NOT_FOUND", "INVALID_PARAM") else exc.code
        raise NvrError(code, message=exc.message) from None
    except ValidationError as exc:
        details = [{"loc": [str(x) for x in e.get("loc", ())], "msg": str(e.get("msg", "")),
                    "type": str(e.get("type", ""))} for e in exc.errors()]
        raise NvrError("INVALID_PARAM", message="参数校验失败", details=details) from None


def _channel_exists(con, channel_id: int) -> None:
    if int(channel_id) < 1:
        raise NvrError("INVALID_PARAM", message="channel_id 须为正整数")
    row = con.execute("SELECT 1 FROM channels WHERE id=?", (int(channel_id),)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", details={"channel_id": int(channel_id)})


@router.get("/cameras", summary="证据层：列出授权通道与能力位")
def evidence_cameras(request: Request):
    with transaction() as con:
        svc = _service(con, request)
        return ok(request, _call(svc, "list_cameras", {})["data"])


@router.post("/events/search", summary="证据层：按时间/关键词检索统一事件（通道范围 SQL 下推）")
def evidence_search_events(request: Request, body: dict = Body(default_factory=dict)):
    body = body if isinstance(body, dict) else {}
    params: dict[str, Any] = {}
    if "query" in body:
        params["query"] = body["query"]
    if body.get("channel_ids") is not None:
        params["channel_ids"] = body["channel_ids"]
    if body.get("time_range") is not None:
        params["time_range"] = body["time_range"]
    elif body.get("start") is not None or body.get("end") is not None:
        params["time_range"] = {"start": body.get("start"), "end": body.get("end")}
    if "limit" in body:
        params["limit"] = body["limit"]
    with transaction() as con:
        svc = _service(con, request)
        return ok(request, _call(svc, "search_events", params)["data"])


@router.get("/events/{event_id}/pack", summary="证据层：生成/复用可验证据包（同窗口幂等）")
def evidence_pack(request: Request, event_id: int,
                  pre_ms: int = Query(default=10000, ge=0, le=600000),
                  post_ms: int = Query(default=10000, ge=0, le=600000)):
    with transaction() as con:
        svc = _service(con, request)
        return ok(request, _call(svc, "get_evidence_pack", {
            "event_id": event_id, "pre_ms": pre_ms, "post_ms": post_ms})["data"])


@router.post("/events/{event_id}/describe", summary="证据层：基于事实模板描述事件（纯只读，不写证据）")
def evidence_describe(request: Request, event_id: int, body: dict = Body(default_factory=dict)):
    question = str(body.get("question") or "") if isinstance(body, dict) else ""
    with transaction() as con:
        svc = _service(con, request)
        return ok(request, _call(svc, "describe_event", {
            "event_id": event_id, "question": question})["data"])


@router.get("/audit", summary="证据层：查询审计链节点（admin/operator，可按时间/事件过滤）")
def evidence_audit(request: Request, start: int | None = Query(default=None, ge=0),
                   end: int | None = Query(default=None, ge=0),
                   event_id: int | None = Query(default=None, ge=1)):
    actor = _actor(request)
    if not (actor.is_admin or CAP_CONFIG in actor.capabilities):
        raise NvrError("FORBIDDEN")
    params: dict[str, Any] = {}
    if start is not None or end is not None:
        if start is None or end is None or end < start:
            raise NvrError("INVALID_PARAM", message="start/end 须同时提供且 end >= start")
        params["time_range"] = {"start": start, "end": end}
    if event_id is not None:
        params["event_id"] = event_id
    with transaction() as con:
        svc = _service(con, request)
        return ok(request, _call(svc, "audit_query", params)["data"])


@router.post("/channels/{channel_id}/catalog", summary="证据层：登记通道能力目录（仅管理员）")
def evidence_upsert_catalog(request: Request, channel_id: int, body: dict = Body(...)):
    _require_admin(request)
    if not isinstance(body, dict):
        raise NvrError("INVALID_PARAM", message="body 须为对象")
    protocol = str(body.get("source_protocol") or "")
    if protocol not in _ALLOWED_PROTOCOLS:
        raise NvrError("INVALID_PARAM", message="source_protocol 仅支持 " + "/".join(_ALLOWED_PROTOCOLS))
    capabilities = body.get("capabilities", {})
    if not isinstance(capabilities, dict):
        raise NvrError("INVALID_PARAM", message="capabilities 须为对象")
    catalog = {
        "source_protocol": protocol,
        "vendor_device_id": str(body.get("vendor_device_id") or ""),
        "gb28181_code": str(body.get("gb28181_code") or ""),
        "capabilities": capabilities,
    }
    with transaction() as con:
        _channel_exists(con, channel_id)
        svc = _service(con, request)
        try:
            res = svc.upsert_device_channel(channel_id, catalog)
        except EvidenceError as exc:
            raise NvrError("INVALID_PARAM" if exc.code != "FORBIDDEN" else "FORBIDDEN",
                           message=exc.message) from None
        return ok(request, res)


@router.post("/events/ingest", summary="证据层：适配器事件归一化入库（仅管理员，幂等）")
def evidence_ingest(request: Request, body: dict = Body(...)):
    _require_admin(request)
    if not isinstance(body, dict):
        raise NvrError("INVALID_PARAM", message="body 须为对象")
    channel_id = body.get("channel_id")
    if not isinstance(channel_id, int) or isinstance(channel_id, bool):
        raise NvrError("INVALID_PARAM", message="channel_id 须为整数")
    protocol = str(body.get("source_protocol") or "")
    if protocol not in _ALLOWED_PROTOCOLS:
        raise NvrError("INVALID_PARAM", message="source_protocol 仅支持 " + "/".join(_ALLOWED_PROTOCOLS))
    raw_payload = body.get("raw_payload", {})
    if not isinstance(raw_payload, dict):
        raise NvrError("INVALID_PARAM", message="raw_payload 须为对象")
    start_ms = body.get("start_ms", 0)
    end_ms = body.get("end_ms")
    if not isinstance(start_ms, int) or isinstance(start_ms, bool) or start_ms < 0:
        raise NvrError("INVALID_PARAM", message="start_ms 须为非负整数")
    if end_ms is not None and (not isinstance(end_ms, int) or isinstance(end_ms, bool)):
        raise NvrError("INVALID_PARAM", message="end_ms 须为整数")
    confidence = body.get("confidence")
    if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool)):
        raise NvrError("INVALID_PARAM", message="confidence 须为数值")
    with transaction() as con:
        _channel_exists(con, channel_id)
        svc = _service(con, request)
        try:
            event_id = svc.ingest_event(
                raw_payload=raw_payload, channel_id=channel_id,
                source_protocol=protocol,
                source_event_id=str(body.get("source_event_id") or ""),
                raw_type=str(body.get("raw_type") or ""),
                start_ms=start_ms, end_ms=end_ms, confidence=confidence,
            )
        except EvidenceError as exc:
            raise NvrError("INVALID_PARAM" if exc.code != "FORBIDDEN" else "FORBIDDEN",
                           message=exc.message) from None
        except ValueError as exc:
            raise NvrError("INVALID_PARAM", message=str(exc)) from None
        return ok(request, {"event_id": event_id})
