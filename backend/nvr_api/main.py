"""AI-NVR 后端控制面 FastAPI 主入口（MVP-02 §5/§6/§7/§8 完整端点注册）。

启动：cd project/backend && python -m uvicorn nvr_api.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

# 允许从任意目录启动
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import Body, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from shared.constants import (
    ACTOR_AI, ACTOR_HUMAN, CAP_ADMIN, CAP_CONFIG, CAP_EXPORT, CAP_PLAYBACK, CAP_PREVIEW,
    CHANNEL_ONLINE, CONFIRM_TEXT_REQUIRED, DEFAULT_AGENT_RATE_LIMIT_PER_MIN,
    DEFAULT_PAGE_SIZE, HIGH_RISK_TOOLS, PARSER_VERSION, PROMPT_VERSION,
    STATUS_CONFIRM_REQUIRED, STATUS_NEEDS_CLARIFICATION, STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCEEDED,
)
from shared.db import init_db
from shared.error_codes import get_error, http_status_for, message_for
from shared.schemas.api import (
    ApiResponse, AuditAnchorRequest, AuditExportRequest, ChatRequest, Clarification,
    ConfirmRequest, DryRunRequest, QuerySummaryRequest, ResultSummaryRequest,
    ToolInvokeRequest, UndoRequest,
)
from shared.query_guard import QUERY_NOTICE_LLM, validate_query_summary
from shared.schemas.tool_registry import TOOL_REGISTRY, get_tool_spec, tool_schemas_for_ai, validate_params
from shared.summary_guard import (
    SUMMARY_NOTICE_LLM, SUMMARY_NOTICE_TEMPLATE, sanitize_summary_text,
    summary_enabled, summary_max_chars, validate_summary,
)
from shared.utils import canonical_json, new_request_id, now_ms

from nvr_api.audit import service as audit_svc
from nvr_api.config_svc import service as cfg
from nvr_api import high_risk
from nvr_api.insights import service as insights_svc
from nvr_api.insights import digest as digest_svc
from nvr_api import mcp_readonly
from nvr_api.high_risk import service as high_risk_svc
from nvr_api.metrics import service as metrics_svc
from nvr_api.auth import service as auth_svc
from nvr_api.auth.tokens import load_jwt_secret
from nvr_api.common import (
    NvrError, RATE_LIMITER, canonical_params, err, error_to_response,
    get_db_path, ok, read_conn, request_id_of, transaction,
)
from nvr_api.permission import rbac
from nvr_api.tool_gateway import media_client, presenter
from nvr_api.tool_gateway.gateway import ToolGateway
from nvr_api.search import service as search_svc
from nvr_api.exports import clips as clips_svc
from nvr_api.incidents import service as incidents_svc
from nvr_api.investigate import service as investigate_svc
from nvr_api.rules_shadow import service as rules_shadow_svc
from nvr_api.skills import service as skills_svc

logger = logging.getLogger("nvr_api")

app = FastAPI(
    title="AI-NVR MVP Control Plane API",
    version="0.1.0",
    description="统一返回体 {code,status,message,data,request_id,ts}；非公开端点需 Bearer JWT",
)

PUBLIC_PATHS = frozenset({
    "/api/auth/login", "/api/system/health", "/api/system/bootstrap",
    "/healthz", "/readyz",
})
# 首登强制改密期间仅放行这些路径
FIRST_LOGIN_PATHS = frozenset({
    "/api/auth/change-password", "/api/auth/me", "/api/auth/logout", "/api/auth/refresh",
})


def load_service_token() -> str:
    """nvr_api 与 ai_agent 之间的内部服务令牌（仅用于转发工具调用，不含角色）。

    SEC-02：非 dev/test 环境必须显式配置独立令牌，禁止回落到 JWT 密钥；缺失时启动期 fail-fast。
    dev/test 保留回落以便本地联调，但每次回退都打 warning。
    """
    tok = os.environ.get("NVR_GATEWAY_SERVICE_TOKEN")
    if tok:
        return tok.strip()
    if os.environ.get("NVR_ENV", "dev").strip().lower() not in ("dev", "test"):
        raise RuntimeError("NVR_GATEWAY_SERVICE_TOKEN 必须在非 dev/test 环境显式配置（SEC-02）")
    logger.warning("NVR_GATEWAY_SERVICE_TOKEN 未配置，dev 回落到 JWT 密钥（SEC-02）")
    return load_jwt_secret()


@app.on_event("startup")
def _startup() -> None:
    load_service_token()  # SEC-02 启动期 fail-fast，避免带着回落令牌上线
    db_path = get_db_path()
    if db_path != ":memory:":
        init_db(db_path)
    # 每日摘要定时推送（默认关闭；NVR_DIGEST_ENABLED=1 时启动守护线程）
    try:
        digest_svc.maybe_start_scheduler()
    except Exception:  # noqa: BLE001 - 调度启动失败不影响主服务
        logger.exception("digest scheduler start failed")


# ============================================================================
# 中间件：请求 ID + 认证 + 限流 + 统一返回体 + 访问日志
# ============================================================================
@app.middleware("http")
async def unified_middleware(request: Request, call_next):
    rid = new_request_id()
    request.state.request_id = rid
    started = time.perf_counter()
    path = request.url.path

    try:
        if (path.startswith("/api/") or path == "/mcp") and path not in PUBLIC_PATHS:
            actor, actor_type = _authenticate(request, path)
            request.state.actor = actor
            request.state.actor_type = actor_type
            if actor.must_change_password and path not in FIRST_LOGIN_PATHS:
                return err(request, "FORBIDDEN", message="首次登录需先修改密码")

        # 限流：agent/high-risk 每用户 30 次/分（目标）；login 每 IP 20 次/分
        if path.startswith(("/api/agent/", "/api/high-risk/", "/mcp")):
            uid = getattr(getattr(request.state, "actor", None), "user_id", 0)
            limit = int(os.environ.get("NVR_AGENT_RATE_LIMIT", DEFAULT_AGENT_RATE_LIMIT_PER_MIN))
            if not RATE_LIMITER.allow(f"user:{uid}", limit):
                return err(request, "FORBIDDEN", message="请求过于频繁，请稍后重试")
        elif path == "/api/auth/login":
            ip = request.client.host if request.client else "unknown"
            if not RATE_LIMITER.allow(f"login:{ip}", 20):
                return err(request, "FORBIDDEN", message="登录尝试过于频繁，请稍后重试")

        response = await call_next(request)
        # 非 /api 路径（前端静态资源、SPA 页面、/docs、/openapi.json）原样透传，不做 JSON 包装
        if not path.startswith("/api/") and path not in ("/healthz", "/readyz"):
            response.headers["X-Request-Id"] = rid
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        response = _ensure_envelope(response, body, request)
        response.headers["X-Request-Id"] = rid
        return response
    except NvrError as ne:
        response = error_to_response(request, ne)
        response.headers["X-Request-Id"] = rid
        return response
    except Exception as exc:
        logger.error("unhandled error: %s\n%s", exc, traceback.format_exc())
        response = err(request, "INTERNAL_ERROR")
        response.headers["X-Request-Id"] = rid
        return response
    finally:
        uid = getattr(getattr(request.state, "actor", None), "user_id", "-")
        logger.info(json.dumps({
            "ts": now_ms(), "request_id": rid, "method": request.method,
            "path": path, "user_id": uid, "status": locals().get("response").status_code
            if "response" in locals() and hasattr(locals()["response"], "status_code") else 500,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "ip": request.client.host if request.client else "",
        }, ensure_ascii=False))


def _authenticate(request: Request, path: str) -> tuple[rbac.Actor, str]:
    import hmac
    svc_token = request.headers.get("X-NVR-Service-Token")
    actor_header = request.headers.get("X-Actor-User-Id")
    if svc_token and actor_header and path == "/api/agent/tools/invoke":
        if not hmac.compare_digest(svc_token, load_service_token()):
            raise NvrError("UNAUTHORIZED", message="内部服务凭据无效")
        try:
            uid = int(actor_header)
        except ValueError:
            raise NvrError("UNAUTHORIZED", message="发起人标识非法") from None
        # 关键：角色与权限永远从数据库重算，不信任 AI 自报字段
        with read_conn() as con:
            actor = rbac.load_actor(con, uid, auth_session_id=request.headers.get("X-Auth-Session-Id", ""))
        return actor, ACTOR_AI

    authz = request.headers.get("Authorization", "")
    if not authz.startswith("Bearer "):
        raise NvrError("UNAUTHORIZED")
    _, actor_row, sess = auth_svc.resolve_session(authz[7:].strip())
    actor = rbac.actor_from_row(actor_row, auth_session_id=sess["id"])
    return actor, ACTOR_HUMAN


def _ensure_envelope(response: Response, body: bytes, request: Request) -> JSONResponse:
    try:
        payload = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        payload = None
    if isinstance(payload, dict) and "code" in payload and "request_id" in payload:
        return JSONResponse(status_code=response.status_code, content=payload,
                            headers=dict(response.headers))
    if response.status_code >= 400:
        code = "INVALID_PARAM" if response.status_code in (400, 404, 405, 422) else "INTERNAL_ERROR"
        details = payload if isinstance(payload, dict) else None
        out = ApiResponse.err(code, status="REJECTED",
                              details=details, request_id=request_id_of(request), ts=now_ms())
        return JSONResponse(status_code=http_status_for(code),
                            content=out.model_dump(exclude_none=True))
    out = ApiResponse.ok(data=payload, request_id=request_id_of(request), ts=now_ms())
    return JSONResponse(status_code=200, content=out.model_dump(exclude_none=True))


@app.exception_handler(NvrError)
async def _nvr_error_handler(request: Request, exc: NvrError):
    return error_to_response(request, exc)


@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError):
    # 仅回传 loc/msg/type（剔除原始输入与异常对象，避免序列化失败把 400 变成 500）
    safe = [
        {"loc": [str(x) for x in e.get("loc", ())], "msg": str(e.get("msg", "")),
         "type": str(e.get("type", ""))}
        for e in exc.errors()
    ]
    return err(request, "INVALID_PARAM", details=safe)


@app.exception_handler(StarletteHTTPException)
async def _http_error_handler(request: Request, exc: StarletteHTTPException):
    code = "INVALID_PARAM" if exc.status_code in (400, 404, 405) else "INTERNAL_ERROR"
    return err(request, code, message=str(exc.detail) if exc.status_code == 404 else None)


@app.exception_handler(Exception)
async def _generic_handler(request: Request, exc: Exception):
    logger.error("INTERNAL_ERROR %s\n%s", exc, traceback.format_exc())
    return err(request, "INTERNAL_ERROR")


def _actor(request: Request) -> rbac.Actor:
    return request.state.actor


def _rid(request: Request) -> str:
    return request_id_of(request)


def _gw(con, request: Request, *, source: str | None = None) -> ToolGateway:
    return ToolGateway(
        con, _actor(request), request_id=_rid(request),
        source=source or getattr(request.state, "actor_type", ACTOR_HUMAN),
    )


# ============================================================================
# A. 传统 REST API
# ============================================================================
@app.post("/api/system/bootstrap", summary="初始化首个管理员（首登强制改密）")
def bootstrap(request: Request, body: dict = Body(default_factory=dict)):
    return ok(request, auth_svc.bootstrap(
        username=str(body.get("username") or "admin"),
        password=body.get("password"), request_id=_rid(request),
    ))


@app.get("/api/system/health", summary="系统健康状态（公开，不含敏感信息）")
def system_health():
    return JSONResponse(status_code=200, content={
        "code": "OK", "status": "SUCCEEDED", "message": "操作成功",
        "data": {"status": "ok", "service": "nvr_api", "version": "0.1.0",
                 "db": "sqlite(wal)", "ts": now_ms()},
        "request_id": new_request_id(), "ts": now_ms(),
    })


@app.get("/healthz", include_in_schema=False)
@app.get("/readyz", include_in_schema=False)
def healthz():
    return system_health()


@app.get("/api/system/configs", summary="读取系统配置（仅管理员）")
def get_system_configs(request: Request):
    with read_conn() as con:
        return ok(request, {"configs": cfg.list_system_configs(con, _actor(request))})


@app.put("/api/system/configs/{key}", summary="修改非密钥类系统配置（仅管理员）")
def put_system_config(request: Request, key: str, body: dict = Body(...)):
    with transaction() as con:
        return ok(request, cfg.set_system_config(con, _actor(request), key, str(body.get("value", ""))))


@app.post("/api/system/audit-verify", summary="校验审计哈希链完整性（仅管理员）")
def verify_audit(request: Request):
    res = audit_svc.verify_chain()
    return err(request, "INTERNAL_ERROR", message="审计哈希链校验失败", details=res) if not res["valid"] else ok(request, res)


# ---- 认证 ----
@app.post("/api/auth/login", summary="登录（argon2id + 失败锁定）")
def login(request: Request, body: dict = Body(...)):
    ip = request.client.host if request.client else ""
    return ok(request, auth_svc.login(
        str(body.get("username") or ""), str(body.get("password") or ""),
        ip=ip, request_id=_rid(request),
    ))


@app.post("/api/auth/logout", summary="登出并吊销会话")
def logout(request: Request):
    a = _actor(request)
    return ok(request, auth_svc.logout(user_id=a.user_id, session_id=a.auth_session_id,
                                       request_id=_rid(request)))


@app.post("/api/auth/refresh", summary="刷新 access_token")
def refresh(request: Request, body: dict = Body(default_factory=dict)):
    token = body.get("refresh_token") or request.cookies.get("refresh_token", "")
    if not token:
        raise NvrError("INVALID_PARAM", message="缺少 refresh_token")
    return ok(request, auth_svc.refresh(str(token), request_id=_rid(request)))


@app.get("/api/auth/me", summary="当前用户 + 角色 + 权限 + 数据范围")
def me(request: Request):
    a = _actor(request)
    with read_conn() as con:
        return ok(request, {
            "user": auth_svc.user_public_info(con, a.user_id),
            "role": a.role, "capabilities": sorted(a.capabilities),
            "is_admin": a.is_admin,
            "authorized_channels": rbac.actor_context(con, a)["authorized_channels"],
            "auth_session_id": a.auth_session_id,
            "actor_type": getattr(request.state, "actor_type", ACTOR_HUMAN),
        })


@app.post("/api/auth/change-password", summary="修改密码（对应高危工具 auth.change_password 的 GUI 入口）")
def change_password(request: Request, body: dict = Body(...)):
    return ok(request, auth_svc.change_password(
        user_id=_actor(request).user_id,
        old_password=str(body.get("old_password") or ""),
        new_password=str(body.get("new_password") or ""),
        request_id=_rid(request),
    ))


# ---- 通道 ----
@app.get("/api/channels", summary="通道列表（按数据范围过滤）")
def get_channels(request: Request, group: str | None = None, name: str | None = None,
                 status: str | None = Query(default=None, pattern="^(online|offline)$")):
    with read_conn() as con:
        chans = cfg.list_channels(con, _actor(request), {"group": group, "name": name, "status": status})
        return ok(request, {"channels": chans, "total": len(chans)})


@app.post("/api/channels", summary="手工添加 IPC（admin + config）")
def post_channel(request: Request, body: dict = Body(...)):
    with transaction() as con:
        res = cfg.create_channel(con, _actor(request), body)
        _gw(con, request).audit(action="channel.create", target=f"channel:{res['id']}",
                                params={"name": res["name"], "protocol": res["protocol"],
                                        "ip": res["ip"], "port": res["port"]},
                                risk_level="medium", result="success")
        return ok(request, res)


@app.get("/api/channels/{channel_id}", summary="通道详情（数据范围校验）")
def get_channel(request: Request, channel_id: int):
    with read_conn() as con:
        return ok(request, cfg.get_channel(con, _actor(request), channel_id))


@app.patch("/api/channels/{channel_id}", summary="重命名/启停/分组（返回快照 ID）")
def patch_channel(request: Request, channel_id: int, body: dict = Body(...)):
    with transaction() as con:
        a = _actor(request)
        res = cfg.update_channel(con, a, channel_id, body)
        snap_id = _gw(con, request).record_gui_snapshot(
            tool="channel.rename" if "name" in body else "channel.update",
            entity="channel", before=[{**res["before"], "id": channel_id}],
            after=[{**res["after"], "id": channel_id}], targets=[channel_id],
            params={"channel_id": channel_id, **{k: v for k, v in body.items()
                                                 if k in ("name", "group", "enabled")}},
        )
        return ok(request, {"channel_id": channel_id, **res["after"],
                            "before": res["before"], "snapshot_id": snap_id,
                            "undo_available": True})


# ---- 设备 / 存储 ----
@app.get("/api/devices/status", summary="设备在线状态（按预览数据范围过滤）")
def device_status(request: Request):
    a = _actor(request)
    data = media_client.get_status()
    if isinstance(data, dict) and isinstance(data.get("channels"), list):
        with read_conn() as con:
            scope = rbac.authorized_channels(con, a, CAP_PREVIEW)
        chans = [c for c in data["channels"] if int(c.get("id", 0)) in scope]
        online = sum(1 for c in chans if c.get("status") == CHANNEL_ONLINE)
        data = {"total": len(chans), "online": online, "offline": len(chans) - online,
                "channels": chans}
    return ok(request, data)


@app.get("/api/storage/status", summary="存储容量与剩余可录时长（估算口径）")
def storage_status(request: Request):
    data = media_client.get_storage()
    if isinstance(data, dict):
        cap = float(data.get("capacity_gb", 0) or 0)
        free = float(data.get("free_gb", 0) or 0)
        data["warning"] = bool(data.get("warning", False)) or (cap > 0 and free / cap < 0.10)
        data["caliber_note"] = "剩余可录时长按当前码率与剩余空间估算（目标）"
    return ok(request, data)


# ---- 预览 / 回放 ----
@app.post("/api/preview/url", summary="短时效 HTTP-FLV 预览鉴权 URL")
def preview_url(request: Request, body: dict = Body(...)):
    cid = int(body.get("channel_id", 0))
    with read_conn() as con:
        rbac.assert_channel_access(con, _actor(request), cid, CAP_PREVIEW)
        row = con.execute("SELECT status FROM channels WHERE id=?", (cid,)).fetchone()
        if row["status"] != CHANNEL_ONLINE:
            raise NvrError("CHANNEL_OFFLINE", details={"channel_id": cid})
        a = _actor(request)
        return ok(request, media_client.stream_url(cid, user_id=a.user_id,
                                                   session_id=a.auth_session_id))


@app.put("/api/preview/layout", summary="设置预览分屏布局")
def preview_layout(request: Request, body: dict = Body(...)):
    layout = body.get("layout")
    cids = [int(x) for x in (body.get("channel_ids") or [])]
    if layout not in (1, 4, 9) or len(cids) > layout:
        raise NvrError("INVALID_PARAM", message="layout 须为 1/4/9 且 channel_ids 数量不超过 layout")
    with read_conn() as con:
        a = _actor(request)
        for cid in cids:
            rbac.assert_channel_access(con, a, cid, CAP_PREVIEW)
            row = con.execute("SELECT status FROM channels WHERE id=?", (cid,)).fetchone()
            if row["status"] != CHANNEL_ONLINE:
                raise NvrError("CHANNEL_OFFLINE", details={"channel_id": cid})
        urls = [media_client.stream_url(cid, user_id=a.user_id, session_id=a.auth_session_id)
                for cid in cids]
        return ok(request, {"layout": layout, "channel_ids": cids, "stream_urls": urls})


@app.get("/api/recordings", summary="查询录像片段（record.query 基座）")
def get_recordings(request: Request, channel_id: int = Query(..., ge=1),
                   start: int = Query(..., ge=0), end: int = Query(..., ge=0)):
    with read_conn() as con:
        rbac.assert_channel_access(con, _actor(request), channel_id, CAP_PLAYBACK)
    if start >= end:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    data = media_client.get_recordings(channel_id, start, end)
    return ok(request, data if isinstance(data, dict) else {"raw": data})


@app.post("/api/playback/url", summary="短时效回放鉴权 URL")
def playback_url(request: Request, body: dict = Body(...)):
    cid = int(body.get("channel_id", 0))
    start, end = int(body.get("start", 0)), int(body.get("end", 0))
    if start >= end:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    with read_conn() as con:
        a = _actor(request)
        rbac.assert_channel_access(con, a, cid, CAP_PLAYBACK)
        row = con.execute("SELECT status FROM channels WHERE id=?", (cid,)).fetchone()
        if row["status"] != CHANNEL_ONLINE:
            raise NvrError("CHANNEL_OFFLINE", details={"channel_id": cid})
        return ok(request, media_client.playback_url(cid, start, end,
                                                     user_id=a.user_id,
                                                     session_id=a.auth_session_id))


@app.get("/api/playback/clip", summary="片段 MP4 下载鉴权 URL（FR-04）")
def playback_clip(request: Request, channel_id: int = Query(..., ge=1),
                  start: int = Query(..., ge=0), end: int = Query(..., ge=0)):
    if start >= end:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    with read_conn() as con:
        a = _actor(request)
        rbac.assert_channel_access(con, a, channel_id, CAP_PLAYBACK)
        url, exp = media_client.sign_url(f"/internal/playback/{channel_id}",
                                        user_id=a.user_id, session_id=a.auth_session_id)
        return ok(request, {"download_url": f"{url}&start={start}&end={end}&download=1",
                            "expires_at": exp, "channel_id": channel_id})


# ---- 录像策略 / 布防规则 ----
@app.get("/api/record-plans", summary="录像策略列表")
def list_plans(request: Request):
    with read_conn() as con:
        return ok(request, {"plans": cfg.list_record_plans(con, _actor(request))})


@app.put("/api/record-plans/{channel_id}", summary="设置单通道录像策略（GUI 基座）")
def put_plan(request: Request, channel_id: int, body: dict = Body(...)):
    policy = body.get("policy", body)
    try:
        validated = validate_params("record.set_policy", {"channel_ids": [channel_id], "policy": policy})
    except Exception as ve:
        raise NvrError("INVALID_PARAM", details={"errors": ve.errors() if hasattr(ve, "errors") else str(ve)}) from None
    with transaction() as con:
        a = _actor(request)
        rbac.assert_channel_access(con, a, channel_id, CAP_CONFIG)
        before = cfg.get_plan_snapshot(con, channel_id)
        after = cfg.set_policy(con, channel_id, validated.policy.model_dump(),
                               actor_id=a.user_id, source="gui")
        snap_id = _gw(con, request).record_gui_snapshot(
            tool="record.set_policy", entity="record_plan",
            before=[before], after=[after], targets=[channel_id],
            params={"channel_ids": [channel_id], "policy": validated.policy.model_dump()},
        )
        sync = "ok"
        try:
            media_client.control("set_policy", {"channel_ids": [channel_id],
                                                "policy": validated.policy.model_dump()})
        except NvrError:
            sync = "deferred"
        return ok(request, {"channel_id": channel_id, "policy": after,
                            "snapshot_id": snap_id, "effective_sync": sync,
                            "undo_available": True})


@app.get("/api/event-rules/{channel_id}", summary="布防规则读")
def get_rule(request: Request, channel_id: int):
    with read_conn() as con:
        return ok(request, cfg.get_event_rule(con, _actor(request), channel_id))


@app.put("/api/event-rules/{channel_id}", summary="布防规则写（GUI 基座）")
def put_rule(request: Request, channel_id: int, body: dict = Body(...)):
    rule = body.get("rule", body)
    try:
        validated = validate_params("event.set_rule", {"channel_ids": [channel_id], "rule": rule})
    except Exception as ve:
        raise NvrError("INVALID_PARAM", details={"errors": ve.errors() if hasattr(ve, "errors") else str(ve)}) from None
    with transaction() as con:
        a = _actor(request)
        rbac.assert_channel_access(con, a, channel_id, CAP_CONFIG)
        before = cfg.get_rule_snapshot(con, channel_id)
        after = cfg.set_rule(con, channel_id, validated.rule.model_dump(),
                             actor_id=a.user_id, source="gui")
        snap_id = _gw(con, request).record_gui_snapshot(
            tool="event.set_rule", entity="event_rule",
            before=[before], after=[after], targets=[channel_id],
            params={"channel_ids": [channel_id], "rule": validated.rule.model_dump()},
        )
        sync = "ok"
        try:
            media_client.control("set_rule", {"channel_ids": [channel_id],
                                              "rule": validated.rule.model_dump()})
        except NvrError:
            sync = "deferred"
        return ok(request, {"channel_id": channel_id, "rule": after,
                            "snapshot_id": snap_id, "effective_sync": sync,
                            "undo_available": True})


# ---- 事件 ----
@app.get("/api/events", summary="事件查询（event.query 基座）")
def get_events(request: Request, start: int = Query(..., ge=0), end: int = Query(..., ge=0),
               channel_ids: str | None = None, type: str | None = None,
               status: str | None = None, keyword: str | None = None,
               sort: str | None = None, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE):
    ids = [int(x) for x in channel_ids.split(",") if x.strip()] if channel_ids else None
    with read_conn() as con:
        res = cfg.query_events(con, _actor(request), start=start, end=end,
                               channel_ids=ids, type_=type, status=status,
                               keyword=keyword, sort=sort,
                               page=page, page_size=min(page_size, 100))
        return ok(request, res)


@app.patch("/api/events/{event_id}/ack", summary="确认/忽略事件")
def ack_event(request: Request, event_id: int, body: dict = Body(...)):
    with transaction() as con:
        a = _actor(request)
        res = cfg.ack_event(con, a, event_id,
                            str(body.get("action") or body.get("ack_status") or body.get("status") or ""))
        _gw(con, request).audit(action="event.ack", target=f"event:{event_id}",
                                params={"action": res["ack_status"]}, risk_level="low",
                                result="success")
        return ok(request, res)


# ---- 读侧洞察：每日摘要 / 事件聚合降噪 ----
@app.get("/api/insights/daily", summary="每日运行摘要（确定性模板，默认昨天；date=YYYY-MM-DD）")
def insights_daily(request: Request,
                   date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    a = _actor(request)
    try:
        start_ms, end_ms, label = insights_svc.day_range(date)
    except ValueError:
        raise NvrError("INVALID_PARAM", message="date 格式须为 YYYY-MM-DD")
    try:
        storage = media_client.get_storage() or {}
    except Exception:
        storage = {}
    with read_conn() as con:
        facts = insights_svc.daily_facts(con, a, start_ms=start_ms, end_ms=end_ms,
                                         storage=storage if isinstance(storage, dict) else {})
    text = insights_svc.render_daily_template(facts, date_label=label)
    return ok(request, {
        "date": label, "facts": facts,
        "summary": {"text": text, "mode": "template", "status": "final", "grounded": True,
                    "notice": "系统根据通道/事件/存储数据汇总，以明细为准"},
    })


@app.get("/api/insights/alerts", summary="事件聚合降噪（同通道同类型时间窗合并）")
def insights_alerts(request: Request, start: int = Query(..., ge=0),
                    end: int = Query(..., ge=0),
                    window_min: int = Query(default=5, ge=1, le=120),
                    channel_ids: str | None = None):
    a = _actor(request)
    if start >= end:
        raise NvrError("INVALID_PARAM", message="start 必须小于 end")
    if end - start > 30 * 86400 * 1000:
        raise NvrError("INVALID_PARAM", message="时间跨度不得超过 30 天")
    ids = [int(x) for x in channel_ids.split(",") if x.strip().isdigit()] if channel_ids else None
    with read_conn() as con:
        scope = rbac.authorized_channels(con, a, CAP_PLAYBACK)
        if ids:
            illegal = sorted(set(ids) - scope)
            if illegal:
                raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
            use_ids = ids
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
    res = insights_svc.aggregate_events(evs, window_ms=int(window_min) * 60000,
                                        channel_names=names)
    insights_svc.attach_group_advice(res)
    res["window_min"] = int(window_min)
    res["summary_text"] = (
        f"共 {res['total_events']} 条事件，按 {int(window_min)} 分钟窗口合并为 {res['group_count']} 组"
        + (f"，减少 {int(round(res['noise_reduction'] * 100))}% 重复提醒" if res["total_events"] else "")
        + "。"
    )
    return ok(request, res)


# ---- 用户与授权 ----
@app.get("/api/users", summary="用户列表（仅管理员）")
def get_users(request: Request):
    with read_conn() as con:
        return ok(request, {"users": cfg.list_users(con, _actor(request))})


@app.post("/api/users", summary="创建用户（仅管理员）")
def post_users(request: Request, body: dict = Body(...)):
    with transaction() as con:
        res = cfg.create_user(con, _actor(request), body)
        _gw(con, request).audit(action="user.create", target=f"user:{res['id']}",
                                params={"username": res["username"], "role": res["role"]},
                                risk_level="high", result="success")
        return ok(request, res)


@app.put("/api/users/{user_id}/channel-grants", summary="设置通道级数据范围（仅管理员）")
def put_grants(request: Request, user_id: int, body: dict = Body(...)):
    grants = body.get("grants") if isinstance(body, dict) else body
    if not isinstance(grants, list):
        raise NvrError("INVALID_PARAM", message="grants 须为数组")
    with transaction() as con:
        res = cfg.set_channel_grants(con, _actor(request), user_id, grants)
        _gw(con, request).audit(action="user.set_channel_grants", target=f"user:{user_id}",
                                params={"grants": grants}, risk_level="high", result="success")
        return ok(request, res)


# ---- 审计 / 看板 ----
@app.get("/api/audit-logs", summary="审计日志查询（admin/operator，可按来源/风险/结果/动作筛选）")
def get_audit_logs(request: Request, actor_type: str | None = None,
                   action: str | None = None, risk_level: str | None = None,
                   result: str | None = None, page: int = 1,
                   page_size: int = DEFAULT_PAGE_SIZE, verify: bool = False,
                   export: bool = False):
    a = _actor(request)
    if not (a.is_admin or CAP_CONFIG in a.capabilities):
        raise NvrError("FORBIDDEN")
    if actor_type and actor_type not in ("human", "ai"):
        raise NvrError("INVALID_PARAM", message="actor_type 仅支持 human/ai")
    if risk_level and risk_level not in ("low", "medium", "high"):
        raise NvrError("INVALID_PARAM", message="risk_level 仅支持 low/medium/high")
    page, size = rbac.pagination(page, 1000 if export else page_size)
    return ok(request, audit_svc.list_audit_logs(
        actor_type=actor_type, action=action, risk_level=risk_level, result=result,
        page=page, page_size=size, verify=verify,
    ))


@app.post("/api/audit/anchor", summary="锚定当前审计链尾（仅管理员；本地只追加锚点 + 可选外部推送）")
def create_audit_anchor(request: Request, body: AuditAnchorRequest | None = None):
    a = _actor(request)
    if not a.is_admin:
        raise NvrError("FORBIDDEN")
    rec = audit_svc.create_anchor(actor_id=a.user_id, note=(body.note if body else ""))
    return ok(request, rec)


@app.get("/api/audit/anchors", summary="审计锚点列表与校验（仅管理员）")
def list_audit_anchors(request: Request):
    a = _actor(request)
    if not a.is_admin:
        raise NvrError("FORBIDDEN")
    out = audit_svc.verify_anchors()
    out["items"] = audit_svc.list_anchors(50)
    return ok(request, out)


@app.post("/api/audit/export", summary="导出审计 CSV（输入「导出」确认 + 水印 + 导出留痕）")
def export_audit(request: Request, body: AuditExportRequest):
    a = _actor(request)
    if not (a.is_admin or CAP_EXPORT in a.capabilities):
        raise NvrError("FORBIDDEN")
    if (body.confirm_text or "").strip() != "导出":
        raise NvrError("INVALID_PARAM", message="请先输入「导出」确认后再导出")
    res = audit_svc.export_audit_csv(
        actor_id=a.user_id, actor_name=a.username, actor_type=body.actor_type,
        action=body.action, risk_level=body.risk_level, result=body.result,
        reason=body.reason,
    )
    return ok(request, res)


@app.get("/api/metrics/ai", summary="AI 模型调用指标（摘要/查询统计、token 用量、p95 延迟；admin/operator）")
def get_ai_metrics(request: Request):
    a = _actor(request)
    if not (a.is_admin or CAP_CONFIG in a.capabilities):
        raise NvrError("FORBIDDEN")
    llm = media_client.ai_llm_stats()
    return ok(request, {
        "available": bool(llm),
        "llm": llm,
        "summary_stats": llm.get("summary_stats") or {},
        "query_stats": llm.get("query_stats") or {},
        "insight_stats": llm.get("insight_stats") or {},
        "usage": llm.get("usage") or {},
        "latency_p95_ms": llm.get("latency_p95_ms") or {},
    })


@app.get("/api/metrics/dashboard", summary="M1/M2/撤销次数看板（admin/operator）")
def get_dashboard(request: Request):
    a = _actor(request)
    if not (a.is_admin or CAP_CONFIG in a.capabilities):
        raise NvrError("FORBIDDEN")
    return ok(request, metrics_svc.dashboard())


# ============================================================================
# B. Agent 对话与工具接口
# ============================================================================

# ---------- 通用 AI 问答：多轮历史提取与回答净化（不产生任何动作） ----------
QA_ANSWER_NOTICE = "以上为 AI 生成回答，仅提供信息与指引，未执行任何设备操作"
QA_DATA_TOOLS = frozenset({"channel.list", "device.status", "storage.status",
                           "event.query", "record.query"})


def _history_text_from_payload(raw: Any) -> str:
    """从落库的助手消息 payload 提取可进入多轮上下文的文本：问答回答 或 操作结果摘要。

    仅用于问答的 [conversation_history] 数据区，不进入意图解析，不会被当成新的指令。
    待确认（CONFIRM_REQUIRED）卡片不收录，避免把「尚未执行」误当成已发生的事实。
    """
    if not raw:
        return ""
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    ans = payload.get("answer")
    if isinstance(ans, dict) and isinstance(ans.get("text"), str) and ans["text"].strip():
        return ans["text"]
    rs = payload.get("result_summary")
    if isinstance(rs, dict) and isinstance(rs.get("text"), str) and rs["text"].strip():
        if payload.get("status") == STATUS_CONFIRM_REQUIRED:
            return ""
        facts = rs.get("facts") if isinstance(rs.get("facts"), dict) else {}
        if facts.get("kind") == "confirm_pending":
            return ""
        if str(rs.get("mode") or "template") in ("template", "llm"):
            return rs["text"]
    qs = payload.get("query_summary")
    if isinstance(qs, dict) and isinstance(qs.get("text"), str) and qs["text"].strip():
        if str(qs.get("mode") or "template") in ("template", "llm"):
            return qs["text"]
    return ""


def _recent_chat_history(con, *, session_id: str, actor: rbac.Actor,
                         max_msgs: int = 6) -> list[dict[str, str]]:
    """取该会话最近若干条「问答 / 操作结果摘要」消息作为多轮上下文（仅本人会话，受限截断）。

    收录助手回答过的轮次（response_data.answer.text）与已生成操作结果摘要的动作/撤销轮次
    （response_data.result_summary.text）；澄清、待确认、纯报错轮次不进入上下文。
    """
    if not session_id:
        return []
    row = con.execute("SELECT user_id FROM agent_sessions WHERE id=?", (session_id,)).fetchone()
    if row is None or int(row["user_id"]) != actor.user_id:
        return []
    try:
        limit = max(2, min(int(max_msgs), 16))
    except (TypeError, ValueError):
        limit = 6
    rows = con.execute(
        "SELECT turn_index, role, content, parsed_intent_json FROM agent_messages "
        "WHERE session_id=? ORDER BY turn_index DESC LIMIT ?",
        (session_id, limit * 2 + 2),
    ).fetchall()
    pairs: list[tuple[str, str]] = []
    i = 0
    while i + 1 < len(rows) and len(pairs) * 2 < limit:
        a_row, u_row = rows[i], rows[i + 1]
        if (str(a_row["role"]) == "assistant" and str(u_row["role"]) == "user"
                and int(a_row["turn_index"]) == int(u_row["turn_index"]) + 1):
            text = _history_text_from_payload(a_row["parsed_intent_json"])
            if text.strip():
                pairs.append((str(u_row["content"] or "")[:400], text[:600]))
            i += 2
        else:
            i += 1
    pairs.reverse()
    out: list[dict[str, str]] = []
    for q, ans in pairs:
        out.append({"role": "user", "content": q})
        out.append({"role": "assistant", "content": ans})
    return out[-limit:]


# 兼容旧名（历史函数已扩展为包含操作结果摘要）
_recent_qa_history = _recent_chat_history


def _public_summary(summary: Any) -> dict[str, Any] | None:
    """下发前剥离仅用于落库的内部字段（result_summary.facts）。"""
    if not isinstance(summary, dict):
        return None
    return {k: v for k, v in summary.items() if k != "facts"}


def _wire_data(data: Any) -> Any:
    """响应 data 的对外形态：result_summary / query_summary 不含 facts（事实包只留存在会话记录里）。"""
    if not isinstance(data, dict):
        return data
    fields = [k for k in ("result_summary", "query_summary") if k in data]
    if not fields:
        return data
    out = dict(data)
    for k in fields:
        out[k] = _public_summary(data.get(k))
    return out


def _attach_chat_summary(con, data: dict[str, Any], *, res, actions: list[dict],
                         channel_names: dict[int, str], llm_ready: bool) -> None:
    """在对话执行响应上装配 result_summary（模板即时返回；LLM 改写由第二段端点完成）。"""
    if not summary_enabled():
        return
    receipts = data.get("receipts") if isinstance(data.get("receipts"), list) else []
    status = str(getattr(res, "status", "") or "")
    if not res.ok and status == STATUS_CONFIRM_REQUIRED:
        facts = presenter.build_confirm_facts(actions, channel_names)
        data["result_summary"] = presenter.build_result_summary(
            facts, llm_ready=False, allow_llm=False, include_facts=True)
        return
    action_receipts = [
        r for r in receipts
        if isinstance(r, dict) and str(r.get("tool") or "") not in presenter.QUERY_TOOL_NAMES
    ]
    if not action_receipts:
        return
    final_status = STATUS_SUCCEEDED if res.ok else (status or "REJECTED")
    facts = presenter.build_facts(
        status=final_status, code="OK" if res.ok else str(res.code or ""),
        receipts=action_receipts, actions=actions, channel_names=channel_names,
    )
    if not facts.get("actions"):
        return
    data["result_summary"] = presenter.build_result_summary(
        facts, llm_ready=llm_ready, allow_llm=True, include_facts=True)


def _query_results_of(data: dict[str, Any]) -> list[dict[str, Any]]:
    """取 data 里的全部查询表格（query_results 优先，其次单条 query_result）。"""
    qrs: list[dict[str, Any]] = []
    if isinstance(data.get("query_results"), list):
        qrs = [q for q in data["query_results"] if isinstance(q, dict)]
    if not qrs and isinstance(data.get("query_result"), dict):
        qrs = [data["query_result"]]
    return qrs


def _attach_query_summary(data: dict[str, Any], *, llm_ready: bool) -> None:
    """为只读查询结果装配一句话结论 query_summary（模板即时 / 可选 LLM 改写；不改变查询结果）。"""
    if not summary_enabled():
        return
    qrs = _query_results_of(data)
    if not qrs:
        return
    facts = presenter.build_query_facts(qrs)
    if not facts.get("items"):
        return
    data["query_summary"] = presenter.build_query_summary(
        facts, llm_ready=llm_ready, allow_llm=True, include_facts=True)


def _attach_confirm_summary(con, res) -> None:
    """二次确认执行的模板摘要（confirm 响应不落库，无第二段升级，status=final）。"""
    if not summary_enabled() or not isinstance(res.data, dict):
        return
    receipts = res.data.get("receipts")
    if not isinstance(receipts, list) or not receipts:
        return
    action_receipts = [
        r for r in receipts
        if isinstance(r, dict) and str(r.get("tool") or "") not in presenter.QUERY_TOOL_NAMES
    ]
    if not action_receipts:
        return
    ids: list[int] = []
    for item in (res.data.get("results") or []):
        if isinstance(item, dict) and item.get("channel_id") is not None:
            try:
                ids.append(int(item["channel_id"]))
            except (TypeError, ValueError):
                pass
    if res.data.get("failed_channel_id") is not None:
        try:
            ids.append(int(res.data["failed_channel_id"]))
        except (TypeError, ValueError):
            pass
    ids = sorted(set(ids))
    names = presenter.load_channel_names(con, ids)
    facts = presenter.build_facts(
        status=STATUS_SUCCEEDED if res.ok else str(res.status or "REJECTED"),
        code="OK" if res.ok else str(res.code or ""),
        receipts=action_receipts, actions=[], channel_names=names, channel_ids=ids,
    )
    if not facts.get("actions"):
        return
    res.data = {
        **res.data,
        "result_summary": presenter.build_result_summary(
            facts, llm_ready=False, allow_llm=False),
    }


def _attach_undo_summary(con, data: dict[str, Any], res) -> None:
    """撤销结果摘要（成功/失败；模板即最终，不发起 LLM 改写）。"""
    if not summary_enabled():
        return
    receipts = data.get("receipts") if isinstance(data.get("receipts"), list) else []
    undo_tool = str(receipts[0].get("tool") or "") if receipts and isinstance(receipts[0], dict) else ""
    undo_of = presenter.TOOL_LABELS.get(undo_tool[5:], "") if undo_tool.startswith("undo:") else ""
    if res.ok:
        restored_ids: list[int] = []
        for x in (data.get("restored_channels") or []):
            try:
                restored_ids.append(int(x))
            except (TypeError, ValueError):
                continue
        names = presenter.load_channel_names(con, restored_ids)
        labels = [presenter.channel_label(cid, names) for cid in restored_ids]
        facts = presenter.build_undo_facts(
            ok=True, code=str(res.code or "OK"), restored_labels=labels, undo_of=undo_of)
    else:
        facts = presenter.build_undo_facts(
            ok=False, code=str(res.code or ""), restored_labels=[],
            message=str(res.message or message_for(res.code)))
    data["result_summary"] = presenter.build_result_summary(
        facts, llm_ready=False, allow_llm=False)


def _sanitize_answer(raw: dict[str, Any]) -> dict[str, Any]:
    """按固定白名单重写 AI 回答对象（忽略模型自报的任何额外字段）。"""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(raw.get("text") or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()[:4000]
    raw_used = raw.get("data_used")
    used = [str(x) for x in (raw_used if isinstance(raw_used, list) else [])
            if str(x) in QA_DATA_TOOLS]
    try:
        latency = max(0, min(int(raw.get("latency_ms") or 0), 600_000))
    except (TypeError, ValueError):
        latency = 0
    return {
        "text": text,
        "provider": str(raw.get("provider") or "")[:32],
        "model": str(raw.get("model") or "")[:80],
        "mode": "qa",
        "grounded": bool(raw.get("grounded")) and bool(used),
        "data_used": used,
        "latency_ms": latency,
        "notice": QA_ANSWER_NOTICE,
    }

def _persist_chat(con, *, session_id: str, actor: rbac.Actor, text: str,
                  response_data: Any, request_id: str) -> None:
    ts = now_ms()
    con.execute(
        "INSERT OR IGNORE INTO agent_sessions(id,user_id,auth_session_id,title,status,"
        "last_active_at,created_at,updated_at) VALUES (?,?,?,'','active',?,?,?)",
        (session_id, actor.user_id, actor.auth_session_id or None, ts, ts, ts),
    )
    row = con.execute("SELECT user_id, status FROM agent_sessions WHERE id=?", (session_id,)).fetchone()
    if row is None or int(row["user_id"]) != actor.user_id:
        raise NvrError("FORBIDDEN", message="对话会话不属于当前用户")
    turn = int(con.execute(
        "SELECT COALESCE(MAX(turn_index), -1) + 1 FROM agent_messages WHERE session_id=?",
        (session_id,),
    ).fetchone()[0])
    con.execute(
        "INSERT INTO agent_messages(session_id,turn_index,role,content,parsed_intent_json,"
        "parser_version,prompt_version,request_id,created_at) VALUES (?,?,'user',?,NULL,NULL,NULL,?,?)",
        (session_id, turn, text[:512], request_id, ts),
    )
    con.execute(
        "INSERT INTO agent_messages(session_id,turn_index,role,content,parsed_intent_json,"
        "parser_version,prompt_version,request_id,created_at) VALUES (?,?,'assistant','',?,?,?,?,?)",
        (session_id, turn + 1, canonical_json(response_data), PARSER_VERSION,
         PROMPT_VERSION, request_id, ts),
    )
    con.execute("UPDATE agent_sessions SET last_active_at=?, updated_at=? WHERE id=?",
                (ts, ts, session_id))


@app.post("/api/agent/chat", summary="对话式意图解析与受控执行（Tool Gateway 最终裁决）")
def agent_chat(request: Request, body: ChatRequest):
    a = _actor(request)
    rid = _rid(request)
    text = (body.text or "").strip()
    if not text:
        raise NvrError("PARSE_FAILED")
    session_id = body.session_id or new_sid()
    with read_conn() as con:
        actor_ctx = rbac.actor_context(con, a)
        qa_history = _recent_chat_history(con, session_id=session_id, actor=a)
    # 转发 ai_agent（产出结构化意图或只读问答；不可达返回 AI_UNAVAILABLE E-09）
    decision = media_client.ai_chat({
        "text": text, "session_id": session_id,
        "channel_refs": body.channel_refs, "mode": body.mode,
        "actor_ctx": actor_ctx, "request_id": rid,
        "history": qa_history,
    })
    if not isinstance(decision, dict):
        raise NvrError("PARSE_FAILED")
    # ai_agent 告知是否具备第二段摘要改写能力（决定第一段 result_summary 的 pending/final）
    summary_llm = bool(decision.get("summary_llm"))

    # AI 侧拦截/拒绝（提示词注入 E-08 / 解析失败 E-01 / 越权等）透传，禁止当作成功空动作
    if decision.get("rejected"):
        code = str(decision.get("code") or "PARSE_FAILED")
        if get_error(code).code != code:
            code = "PARSE_FAILED"
        with transaction() as con:
            _gw(con, request, source=ACTOR_HUMAN).audit(
                action="agent.chat", params={"text": text, "rejected_code": code},
                risk_level="high" if code == "PROMPT_INJECTION_BLOCKED" else "low",
                result="blocked", confirm_status="denied",
            )
        raise NvrError(code, message=decision.get("message"), audited=True)

    # 「撤销上一步」：ai_agent 给出 action_hint=undo，由网关以发起人身份校验快照归属后撤销
    if decision.get("action_hint") == "undo":
        parsed_hint = decision.get("parsed_intent") or {
            "understood": "撤销上一步", "will_execute": "按最近一条快照撤销",
            "risk_label": "medium", "actions": [], "parser_version": PARSER_VERSION,
            "prompt_version": PROMPT_VERSION, "confidence": 1.0,
        }
        if body.mode == "parse_only":
            data = {"parsed_intent": parsed_hint, "actions": [],
                    "session_id": session_id, "mode": body.mode}
            with transaction() as con:
                _persist_chat(con, session_id=session_id, actor=a, text=text,
                              response_data=data, request_id=rid)
            return ok(request, data)
        with transaction() as con:
            ts = now_ms()
            con.execute(
                "INSERT OR IGNORE INTO agent_sessions(id,user_id,auth_session_id,title,status,"
                "last_active_at,created_at,updated_at) VALUES (?,?,?,'','active',?,?,?)",
                (session_id, a.user_id, a.auth_session_id or None, ts, ts, ts),
            )
            gw = _gw(con, request, source=ACTOR_AI)
            gw.agent_session_id = session_id
            res = gw.undo("")
            data = {"parsed_intent": parsed_hint, "actions": [],
                    "session_id": session_id, **(res.data or {})}
            _attach_undo_summary(con, data, res)
            _persist_chat(con, session_id=session_id, actor=a, text=text,
                          response_data=data, request_id=rid)
            res.data = _wire_data(data)
            return res.to_response(request)

    # 反问 / 消歧
    clarification = decision.get("clarification")
    if clarification and clarification.get("reason") in ("AMBIGUOUS_CHANNEL", "AMBIGUOUS_TIME"):
        card = Clarification(**clarification)
        code = card.reason
        payload = ApiResponse.err(code, status=STATUS_NEEDS_CLARIFICATION,
                                  data=card.model_dump(), request_id=rid, ts=now_ms())
        return JSONResponse(status_code=payload.http_status,
                            content=payload.model_dump(exclude_none=True))

    # 通用 AI 问答（只读信息回答与指引）：actions 恒为空，不触发任何执行，审计记为 agent.qa
    if not decision.get("rejected") and isinstance(decision.get("answer"), dict):
        raw_answer = decision["answer"]
        if str(raw_answer.get("text") or "").strip():
            answer = _sanitize_answer(raw_answer)
            data: dict[str, Any] = {
                "answer": answer, "actions": [], "session_id": session_id,
                "mode": body.mode,
            }
            with transaction() as con:
                _persist_chat(con, session_id=session_id, actor=a, text=text,
                              response_data=data, request_id=rid)
                _gw(con, request, source=ACTOR_HUMAN).audit(
                    action="agent.qa",
                    params={"text": text[:200], "model": answer.get("model", "")},
                    risk_level="low", result="success",
                )
            return ok(request, data)

    raw_actions = decision.get("actions")
    if raw_actions is None and isinstance(decision.get("parsed_intent"), dict):
        raw_actions = decision["parsed_intent"].get("actions")
    raw_actions = raw_actions or []

    # ★ 风险等级永远按 TOOL_REGISTRY 静态配置重写，忽略 AI 自报（FR-14）
    actions = []
    for act in raw_actions:
        if not isinstance(act, dict):
            continue
        tool = str(act.get("tool") or "")
        spec = get_tool_spec(tool)
        risk = spec.risk_level if spec else ("high" if tool in HIGH_RISK_TOOLS else "low")
        target = [int(x) for x in (act.get("target_channels") or [])]
        actions.append({
            "tool": tool, "params": act.get("params") or {}, "risk_level": risk,
            "target_channels": target,
            "impact_channel_count": len(target) or len((act.get("params") or {}).get("channel_ids") or []),
            "description": f"将执行：{tool}({canonical_params(act.get('params') or {})})",
        })

    parsed_intent = decision.get("parsed_intent") or {
        "understood": decision.get("understood", "已解析指令"),
        "will_execute": "; ".join(x["description"] for x in actions),
        "risk_label": max((x["risk_level"] for x in actions),
                          key=lambda r: {"low": 0, "medium": 1, "high": 2}.get(r, 0),
                          default="low"),
        "actions": actions, "parser_version": PARSER_VERSION,
        "prompt_version": PROMPT_VERSION, "confidence": 1.0,
    }

    if body.mode == "parse_only" or not actions:
        data = {"parsed_intent": parsed_intent, "actions": actions,
                "session_id": session_id, "mode": body.mode}
        with transaction() as con:
            _persist_chat(con, session_id=session_id, actor=a, text=text,
                          response_data=data, request_id=rid)
            _gw(con, request, source=ACTOR_HUMAN).audit(
                action="agent.chat.parse", params={"text": text, "mode": body.mode},
                risk_level="low", result="success",
            )
        return ok(request, data)

    with transaction() as con:
        ts = now_ms()
        con.execute(
            "INSERT OR IGNORE INTO agent_sessions(id,user_id,auth_session_id,title,status,"
            "last_active_at,created_at,updated_at) VALUES (?,?,?,'','active',?,?,?)",
            (session_id, a.user_id, a.auth_session_id or None, ts, ts, ts),
        )
        gw = _gw(con, request, source=ACTOR_AI)
        gw.agent_session_id = session_id
        gw.audit(action="agent.chat", params={"text": text}, risk_level="low", result="success")
        # 执行前读取通道展示名（重命名后名称已变，摘要需要旧名 → 新名）
        channel_names = presenter.load_channel_names(
            con, presenter.collect_channel_ids(actions))
        res = gw.execute_actions(actions)
        data = {"parsed_intent": parsed_intent, "actions": actions,
                "session_id": session_id, **(res.data or {})}
        _attach_chat_summary(con, data, res=res, actions=actions,
                             channel_names=channel_names, llm_ready=summary_llm)
        _attach_query_summary(data, llm_ready=summary_llm)
        _persist_chat(con, session_id=session_id, actor=a, text=text,
                      response_data=data, request_id=rid)
        if res.ok:
            return ok(request, _wire_data(data))
        res.data = _wire_data(data)
        return res.to_response(request)


def new_sid() -> str:
    return "asess_" + __import__("uuid").uuid4().hex[:20]


@app.get("/api/agent/undo/candidates", summary="可撤销操作列表（仅本人仍有效的快照）")
def agent_undo_candidates(request: Request, limit: int = 10):
    a = _actor(request)
    with read_conn() as con:
        rows = _gw(con, request).undo_candidates(limit)
        ids = sorted({int(cid) for r in rows for cid in (r.get("channel_ids") or [])})
        names = presenter.load_channel_names(con, ids)
    items: list[dict[str, Any]] = []
    for r in rows:
        cids = [int(x) for x in (r.get("channel_ids") or [])]
        items.append({
            **r,
            "action_label": presenter.TOOL_LABELS.get(r["tool"], r["tool"]),
            "channel_labels": [presenter.channel_label(cid, names) for cid in cids],
        })
    return ok(request, {"items": items, "total": len(items)})


def _mark_confirm_message(con, *, actor: rbac.Actor, token: str, res) -> None:
    """确认执行后，把待确认轮次的助手消息更新为执行结果，使其摘要进入后续多轮上下文。

    待确认卡片本身不进入历史（避免把未执行误当成事实）；确认成功后用最终摘要替换，
    下一轮追问「刚才批量改的能撤销吗」即可引用。仅更新该轮消息，不改回执/审计。
    """
    if not token or len(token) < 8 or not isinstance(res.data, dict):
        return
    rows = con.execute(
        "SELECT m.id, m.parsed_intent_json FROM agent_messages m "
        "JOIN agent_sessions s ON s.id = m.session_id "
        "WHERE m.role = 'assistant' AND m.parsed_intent_json LIKE ? AND s.user_id = ? "
        "ORDER BY m.id DESC LIMIT 5",
        (f"%{token}%", actor.user_id),
    ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["parsed_intent_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        card = payload.get("confirm_card") if isinstance(payload.get("confirm_card"), dict) else payload
        if (str(card.get("confirm_token") or "") != token
                and str(payload.get("confirm_token") or "") != token):
            continue
        data = res.data
        new_payload = dict(payload)
        new_payload["status"] = str(getattr(res, "status", "") or ("SUCCEEDED" if res.ok else "REJECTED"))
        if data.get("receipts") is not None:
            new_payload["receipts"] = data["receipts"]
        if data.get("results") is not None:
            new_payload["results"] = data["results"]
        if data.get("result_summary") is not None:
            new_payload["result_summary"] = data["result_summary"]
        new_payload["confirm_resolved"] = True
        con.execute("UPDATE agent_messages SET parsed_intent_json=? WHERE id=?",
                    (canonical_json(new_payload), row["id"]))
        return


@app.post("/api/agent/confirm", summary="提交中风险二次确认")
def agent_confirm(request: Request, body: ConfirmRequest):
    a = _actor(request)
    with transaction() as con:
        gw = _gw(con, request)
        res = gw.confirm(body.confirm_token, action=body.action)
        _attach_confirm_summary(con, res)
        if body.action != "cancel":
            _mark_confirm_message(con, actor=a, token=body.confirm_token, res=res)
        return res.to_response(request)


@app.post("/api/agent/dry-run", summary="高危影响预览（仅管理员）")
def agent_dry_run(request: Request, body: DryRunRequest):
    a = _actor(request)
    if not a.is_admin:
        with transaction() as con:
            _gw(con, request).audit(action=f"{body.tool}.dry_run", params=body.params,
                                    risk_level="high", result="blocked", confirm_status="denied")
        return err(request, "FORBIDDEN", audited=True)
    with transaction() as con:
        gw = _gw(con, request)
        if body.tool in HIGH_RISK_TOOLS:
            impact = high_risk_svc.compute_impact(con, body.tool, body.params or {})
            impact["dry_run_token"] = gw.create_dry_run_token(body.tool, body.params or {}, impact)
            gw.audit(action=f"{body.tool}.dry_run", params=body.params,
                     risk_level="high", result="success", confirm_status="pending")
            return ok(request, impact, status="DRY_RUN_REQUIRED")
        try:
            validated = validate_params(body.tool, body.params or {})
        except Exception:
            raise NvrError("INVALID_PARAM", message="工具入参不合法") from None
        targets = ToolGateway._target_channels(validated)
        impact = gw._dry_run_impact(body.tool, validated, targets)
        impact["dry_run_token"] = gw.create_dry_run_token(body.tool, body.params or {}, impact)
        gw.audit(action=f"{body.tool}.dry_run", params=body.params,
                 risk_level=get_tool_spec(body.tool).risk_level, result="success",
                 confirm_status="pending")
        return ok(request, impact, status="DRY_RUN_REQUIRED")


@app.post("/api/agent/undo", summary="按快照撤销上一步中风险操作")
def agent_undo(request: Request, body: UndoRequest):
    with transaction() as con:
        gw = _gw(con, request)
        res = gw.undo(body.snapshot_id)
        data = dict(res.data or {})
        _attach_undo_summary(con, data, res)
        res.data = data
        return res.to_response(request)


def _upgrade_summary(summary: dict[str, Any], ai_res: Any, facts: dict[str, Any]) -> dict[str, Any]:
    """第二段改写结果落库前校验与状态迁移：成功→llm/final；失败→保留模板（unavailable/final）。"""
    base = dict(summary)
    ai = ai_res if isinstance(ai_res, dict) else {}
    text = sanitize_summary_text(ai.get("text"))
    if ai.get("ok") and text:
        valid, _reason = validate_summary(text, facts, max_chars=summary_max_chars())
        if valid:
            try:
                latency = max(0, min(int(ai.get("latency_ms") or 0), 600_000))
            except (TypeError, ValueError):
                latency = 0
            base.update({
                "text": text,
                "mode": "llm",
                "status": "final",
                "provider": re.sub(r"[^a-zA-Z0-9_.:-]", "", str(ai.get("provider") or ""))[:32],
                "model": re.sub(r"[^a-zA-Z0-9_.:/\-]", "", str(ai.get("model") or ""))[:80],
                "latency_ms": latency,
                "grounded": True,
                "notice": SUMMARY_NOTICE_LLM,
            })
            return base
    reason = str(ai.get("reason") or "")
    base["status"] = "final" if reason in ("disabled", "not_configured") else "unavailable"
    return base


@app.post("/api/agent/result-summary", summary="操作结果摘要第二段：按已落库回执由 AI 改写（不改变回执/状态/审计）")
def agent_result_summary(request: Request, body: ResultSummaryRequest):
    """两段式的第二段：仅根据本会话已落库的受控回执事实包生成自然语言改写。

    - 归属校验：session_id 必须属于当前用户，request_id 必须对应本会话含回执的助手消息；否则 404；
    - 事实包由服务端从已落库响应重建（不信任前端）；不接受任何前端传入的回执；
    - 幂等：已升级（mode=llm）或已是最终/不可用态直接返回缓存，不重复调用模型；
    - 失败静默：模型不可用/超时/输出违规一律保留模板，不报错；
    - 摘要不写审计、不产生工具调用，不改变 receipts / status / code。
    """
    a = _actor(request)
    if not summary_enabled():
        return ok(request, {"result_summary": None})
    not_found_msg = "未找到可生成摘要的操作记录"
    with read_conn() as con:
        sess = con.execute(
            "SELECT user_id FROM agent_sessions WHERE id=?", (body.session_id,)).fetchone()
        if sess is None or int(sess["user_id"]) != a.user_id:
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        msg = con.execute(
            "SELECT turn_index, parsed_intent_json FROM agent_messages "
            "WHERE session_id=? AND request_id=? AND role='assistant' "
            "ORDER BY turn_index DESC LIMIT 1",
            (body.session_id, body.request_id),
        ).fetchone()
        if msg is None or not msg["parsed_intent_json"]:
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        try:
            payload = json.loads(msg["parsed_intent_json"])
        except (TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        receipts = payload.get("receipts")
        summary = payload.get("result_summary")
        if (not isinstance(receipts, list) or not receipts
                or not isinstance(summary, dict) or not str(summary.get("text") or "").strip()):
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        # 已是最终态：幂等直接返回已生成结果
        if summary.get("mode") == "llm" or summary.get("status") in ("final", "unavailable"):
            return ok(request, {"result_summary": _public_summary(summary)})
        facts = summary.get("facts") if isinstance(summary.get("facts"), dict) else None
        if not facts or not facts.get("actions"):
            # 无事实包（旧消息或待确认卡片）→ 不支持升级，保持模板
            fixed = {**summary, "status": "final"}
            with transaction() as con:
                _write_summary_back(con, body.session_id, body.request_id, fixed)
            return ok(request, {"result_summary": _public_summary(fixed)})
        cmd_row = con.execute(
            "SELECT content FROM agent_messages WHERE session_id=? AND turn_index=? AND role='user'",
            (body.session_id, int(msg["turn_index"]) - 1),
        ).fetchone()
        command_text = str(cmd_row["content"] or "") if cmd_row is not None else ""
    # 第二段：仅调用 ai_agent 的只读摘要能力（失败/超时静默保留模板）
    ai_res = media_client.ai_result_summary({"facts": facts, "command_text": command_text})
    updated = _upgrade_summary(summary, ai_res, facts)
    with transaction() as con:
        _write_summary_back(con, body.session_id, body.request_id, updated)
    return ok(request, {"result_summary": _public_summary(updated)})


def _write_summary_back(con, session_id: str, request_id: str, summary: dict[str, Any],
                        *, field: str = "result_summary") -> None:
    """回写该轮助手消息的摘要/结论元数据（仅改摘要字段，回执与 status 保持不变）。"""
    row = con.execute(
        "SELECT id, parsed_intent_json FROM agent_messages "
        "WHERE session_id=? AND request_id=? AND role='assistant' "
        "ORDER BY turn_index DESC LIMIT 1",
        (session_id, request_id),
    ).fetchone()
    if row is None or not row["parsed_intent_json"]:
        return
    try:
        stored = json.loads(row["parsed_intent_json"])
    except (TypeError, ValueError):
        return
    if not isinstance(stored, dict):
        return
    stored[field] = summary
    con.execute("UPDATE agent_messages SET parsed_intent_json=? WHERE id=?",
                (canonical_json(stored), row["id"]))


def _upgrade_query_summary(summary: dict[str, Any], ai_res: Any,
                           facts: dict[str, Any]) -> dict[str, Any]:
    """查询结论第二段：成功→llm/final；拒收/超时/失败→保留模板（unavailable/final）。"""
    base = dict(summary)
    ai = ai_res if isinstance(ai_res, dict) else {}
    text = sanitize_summary_text(ai.get("text"))
    if ai.get("ok") and text:
        valid, _reason = validate_query_summary(text, facts, max_chars=summary_max_chars())
        if valid:
            try:
                latency = max(0, min(int(ai.get("latency_ms") or 0), 600_000))
            except (TypeError, ValueError):
                latency = 0
            base.update({
                "text": text,
                "mode": "llm",
                "status": "final",
                "provider": re.sub(r"[^a-zA-Z0-9_.:-]", "", str(ai.get("provider") or ""))[:32],
                "model": re.sub(r"[^a-zA-Z0-9_.:/\-]", "", str(ai.get("model") or ""))[:80],
                "latency_ms": latency,
                "grounded": True,
                "notice": QUERY_NOTICE_LLM,
            })
            return base
    reason = str(ai.get("reason") or "")
    base["status"] = "final" if reason in ("disabled", "not_configured") else "unavailable"
    return base


@app.post("/api/agent/query-summary", summary="查询一句话结论第二段：按已落库查询结果由 AI 改写（不改变查询结果/回执/审计）")
def agent_query_summary(request: Request, body: QuerySummaryRequest):
    """两段式的第二段（只读查询）：仅根据本会话已落库的 query_result 事实包改写一句结论。

    - 归属校验：session_id 必须属于当前用户，request_id 必须对应本会话含查询结果的助手消息；否则 404；
    - 事实包由服务端从已落库响应重建（不信任前端），且查询结论绝不声称执行任何操作；
    - 幂等：已是终态（mode=llm / final / unavailable）直接返回缓存，不重复调用模型；
    - 失败静默：模型不可用/超时/输出违规一律保留模板，不报错、不重试、不写审计。
    """
    a = _actor(request)
    if not summary_enabled():
        return ok(request, {"query_summary": None})
    not_found_msg = "未找到可生成结论的查询记录"
    with read_conn() as con:
        sess = con.execute(
            "SELECT user_id FROM agent_sessions WHERE id=?", (body.session_id,)).fetchone()
        if sess is None or int(sess["user_id"]) != a.user_id:
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        msg = con.execute(
            "SELECT turn_index, parsed_intent_json FROM agent_messages "
            "WHERE session_id=? AND request_id=? AND role='assistant' "
            "ORDER BY turn_index DESC LIMIT 1",
            (body.session_id, body.request_id),
        ).fetchone()
        if msg is None or not msg["parsed_intent_json"]:
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        try:
            payload = json.loads(msg["parsed_intent_json"])
        except (TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        qs = payload.get("query_summary")
        qrs = _query_results_of(payload)
        if (not qrs or not isinstance(qs, dict) or not str(qs.get("text") or "").strip()):
            raise NvrError("CHANNEL_NOT_FOUND", message=not_found_msg)
        if qs.get("mode") == "llm" or qs.get("status") in ("final", "unavailable"):
            return ok(request, {"query_summary": _public_summary(qs)})
        facts = qs.get("facts") if isinstance(qs.get("facts"), dict) else None
        if not facts or not facts.get("items"):
            fixed = {**qs, "status": "final"}
            with transaction() as con:
                _write_summary_back(con, body.session_id, body.request_id, fixed,
                                    field="query_summary")
            return ok(request, {"query_summary": _public_summary(fixed)})
        cmd_row = con.execute(
            "SELECT content FROM agent_messages WHERE session_id=? AND turn_index=? AND role='user'",
            (body.session_id, int(msg["turn_index"]) - 1),
        ).fetchone()
        command_text = str(cmd_row["content"] or "") if cmd_row is not None else ""
    ai_res = media_client.ai_query_summary({"facts": facts, "command_text": command_text})
    updated = _upgrade_query_summary(qs, ai_res, facts)
    with transaction() as con:
        _write_summary_back(con, body.session_id, body.request_id, updated, field="query_summary")
    return ok(request, {"query_summary": _public_summary(updated)})


@app.get("/api/agent/tools/schema", summary="11 白名单工具 JSON Schema + 风险元数据（不含高危工具）")
def agent_tool_schema(request: Request):
    return ok(request, {"tools": tool_schemas_for_ai(), "count": len(TOOL_REGISTRY)})


@app.post("/api/agent/tools/invoke", summary="受控白名单工具统一入口（需 Idempotency-Key）")
def agent_tools_invoke(request: Request, body: ToolInvokeRequest,
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    if not idempotency_key:
        raise NvrError("INVALID_PARAM", message="缺少 Idempotency-Key 请求头")
    with transaction() as con:
        res = _gw(con, request).invoke(
            body.tool, body.params, dry_run=body.dry_run,
            idempotency_key=idempotency_key,
        )
        return res.to_response(request)


@app.get("/api/agent/sessions/{session_id}/history", summary="多轮上下文与解析依据（仅本人）")
def agent_session_history(request: Request, session_id: str):
    with read_conn() as con:
        row = con.execute("SELECT user_id FROM agent_sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise NvrError("CHANNEL_NOT_FOUND", message="对话会话不存在")
        if int(row["user_id"]) != _actor(request).user_id:
            raise NvrError("FORBIDDEN")
        rows = con.execute(
            "SELECT turn_index,role,content,parsed_intent_json,parser_version,prompt_version,"
            "request_id,created_at FROM agent_messages WHERE session_id=? ORDER BY turn_index",
            (session_id,),
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            if d["parsed_intent_json"]:
                try:
                    d["parsed_intent"] = json.loads(d["parsed_intent_json"])
                except ValueError:
                    pass
            items.append(d)
        return ok(request, {"session_id": session_id, "messages": items})


@app.get("/api/agent/capability-guide", summary="卡片 F 空态示例指令（按角色权限收敛）")
def agent_capability_guide(request: Request):
    a = _actor(request)
    caps = a.capabilities
    categories = ["query_status"]
    examples = ["现在有几路离线？", "硬盘还能录多久？", "列出所有通道"]
    if CAP_PREVIEW in caps or CAP_PLAYBACK in caps:
        categories.append("preview_playback")
        examples += ["打开 1 号通道预览", "把 1 号和 2 号分屏显示", "回放昨天 15:00 到 16:00"]
    if CAP_CONFIG in caps:
        categories.append("config_rename_policy")
        examples += ["把 1 号通道改名为大门东侧", "把 1 号通道改成移动侦测录像"]
        categories.append("config_alarm_rule")
        examples += ["开启 1 号通道的布防规则"]
    return ok(request, {"example_commands": examples, "allowed_categories": categories})


@app.get("/api/agent/status", summary="AI 服务状态（E-09 顶栏提示，不阻断传统 GUI）")
def agent_status(request: Request):
    return ok(request, media_client.ai_status())


# ============================================================================
# B2. 只读 MCP 工具面（JSON-RPC 2.0 over HTTP；不暴露任何写工具）
# ============================================================================
@app.post("/mcp", summary="只读 MCP 工具面（initialize / tools/list / tools/call；仅只读查询）")
async def mcp_endpoint(request: Request):
    a = _actor(request)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(content=mcp_readonly.jsonrpc_error(None, -32700, "Parse error"))
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(body.get("method"), str):
        return JSONResponse(content=mcp_readonly.jsonrpc_error(
            body.get("id") if isinstance(body, dict) else None, -32600, "Invalid Request"))
    rid = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    if method.startswith("notifications/"):
        return Response(status_code=202)
    if method == "initialize":
        return JSONResponse(content=mcp_readonly.jsonrpc_result(
            rid, mcp_readonly.initialize_result(params.get("protocolVersion"))))
    if method == "ping":
        return JSONResponse(content=mcp_readonly.jsonrpc_result(rid, {}))
    if method == "tools/list":
        return JSONResponse(content=mcp_readonly.jsonrpc_result(
            rid, {"tools": mcp_readonly.tool_descriptors()}))
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if name not in mcp_readonly.READ_ONLY_TOOLS:
            return JSONResponse(content=mcp_readonly.jsonrpc_error(
                rid, -32601, f"只读工具面不提供工具：{name}"))
        with transaction() as con:
            gw = _gw(con, request)
            res = gw.invoke(name, args)
            payload = _wire_data(dict(res.data or {})) if isinstance(res.data, dict) else res.data
            if isinstance(payload, dict):
                payload = {k: v for k, v in payload.items() if k != "receipts"}
            gw.audit(action=f"mcp.{name}", params={"tool": name, "arguments": args},
                     risk_level="low", result="success" if res.ok else "failed")
        return JSONResponse(content=mcp_readonly.jsonrpc_result(rid, mcp_readonly.tools_call_result(
            payload, ok=res.ok, code=str(res.code or ""), message=str(res.message or ""))))
    return JSONResponse(content=mcp_readonly.jsonrpc_error(rid, -32601, f"Method not found: {method}"))


# ============================================================================
# C. 5 个高危工具的 GUI 受控入口（10 端点，不接受 AI 调用）
# ============================================================================
def _make_hr_dry_run(tool: str):
    def handler(request: Request, body: dict = Body(default_factory=dict)):
        params = body.get("params") if isinstance(body.get("params"), dict) else {
            k: v for k, v in body.items() if k != "params"
        }
        res = high_risk_svc.dry_run(
            tool, params, actor=_actor(request), request_id=_rid(request),
            auth_session_id=_actor(request).auth_session_id,
        )
        return res.to_response(request)
    return handler


def _make_hr_execute(tool: str):
    def handler(request: Request, body: dict = Body(default_factory=dict)):
        params = body.get("params") if isinstance(body.get("params"), dict) else {
            k: v for k, v in body.items() if k not in ("params", "confirm_text", "dry_run_token")
        }
        res = high_risk_svc.execute(
            tool, params,
            confirm_text=body.get("confirm_text"),
            dry_run_token=str(body.get("dry_run_token") or ""),
            actor=_actor(request), request_id=_rid(request),
            auth_session_id=_actor(request).auth_session_id,
        )
        return res.to_response(request)
    return handler


for _hr_tool in sorted(HIGH_RISK_TOOLS):
    app.add_api_route(
        f"/api/high-risk/{_hr_tool}/dry-run", _make_hr_dry_run(_hr_tool),
        methods=["POST"], name=f"high_risk_dry_run_{_hr_tool.replace('.', '_')}",
        summary=f"高危影响预览：{high_risk_svc.HIGH_RISK_LABELS[_hr_tool]}（仅 admin）",
    )
    app.add_api_route(
        f"/api/high-risk/{_hr_tool}/execute", _make_hr_execute(_hr_tool),
        methods=["POST"], name=f"high_risk_execute_{_hr_tool.replace('.', '_')}",
        summary=f"高危执行：{high_risk_svc.HIGH_RISK_LABELS[_hr_tool]}（admin + 确认文字 + dry-run_token）",
    )

# ============================================================================
# B3. 读侧运营扩展（2026-12-27）：语义检索 / 智能片段导出 / 事件卡 /
#     只读调查 Agent / 规则版本与影子回放 / 技能包与场景记忆 / 高危只读模拟
# ============================================================================
def _as_int(value, name: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise NvrError("INVALID_PARAM", message=f"{name} 须为整数") from None
    if minimum is not None and v < minimum:
        raise NvrError("INVALID_PARAM", message=f"{name} 不能小于 {minimum}")
    if maximum is not None and v > maximum:
        raise NvrError("INVALID_PARAM", message=f"{name} 不能大于 {maximum}")
    return v


@app.get("/api/search", summary="读侧混合检索（事件 + 录像片段；支持自然语言时间/类型/通道）")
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


@app.post("/api/records/smart-export", summary="智能片段导出计划（需 export 权限；只读 + 短时效下载链接）")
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
@app.post("/api/insights/alerts/advice", summary="告警复核建议（确定性建议 + 可选 LLM 润色）")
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


@app.post("/api/insights/daily/polish", summary="每日摘要润色并归档（确定性模板 + 可选 LLM 润色）")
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


@app.post("/api/insights/daily/push", summary="生成并推送每日摘要（仅管理员；可选 webhook）")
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


@app.get("/api/insights/daily/history", summary="每日摘要归档历史（已生成/推送记录）")
def insights_daily_history(request: Request, limit: int = Query(default=14, ge=1, le=60)):
    _actor(request)
    with read_conn() as con:
        items = digest_svc.list_digests(con, limit=limit)
    return ok(request, {"items": items, "total": len(items)})


# ---- 事件卡（Incident）：证据卡 + 人工确认/驳回回写 ----
@app.post("/api/incidents/refresh", summary="从事件派生/更新事件卡（只读派生，不改事件）")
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


@app.get("/api/incidents", summary="事件卡列表（按通道数据范围过滤）")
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


@app.get("/api/incidents/{incident_id}", summary="事件卡详情（证据卡：事件 + 录像片段 + 置信度 + 建议）")
def incidents_detail(request: Request, incident_id: int):
    with read_conn() as con:
        return ok(request, incidents_svc.get_incident(con, _actor(request), incident_id))


@app.post("/api/incidents/{incident_id}/feedback", summary="事件卡确认/驳回并回写关联事件状态")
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


# ---- 只读调查 Agent（Case 持久化） ----
@app.post("/api/agent/investigate", summary="只读调查 Agent：规划查询步骤、调用只读工具并生成带证据的 Case")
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


@app.get("/api/agent/cases", summary="调查 Case 列表（本人；管理员可见全部）")
def agent_cases(request: Request, limit: int = Query(default=20, ge=1, le=100)):
    with read_conn() as con:
        return ok(request, investigate_svc.list_cases(con, _actor(request), limit=limit))


@app.get("/api/agent/cases/{case_no}", summary="调查 Case 详情（步骤 / 发现 / 证据）")
def agent_case_detail(request: Request, case_no: str):
    with read_conn() as con:
        return ok(request, investigate_svc.get_case(con, _actor(request), case_no))


@app.post("/api/agent/cases/{case_no}/status", summary="更新调查 Case 状态（确认/关闭）")
def agent_case_status(request: Request, case_no: str, body: dict = Body(...)):
    with transaction() as con:
        res = investigate_svc.update_case_status(
            con, _actor(request), case_no, str(body.get("action") or ""))
        _gw(con, request).audit(action="agent.case.update", target=case_no,
                                params={"status": res["status"]}, risk_level="low",
                                result="success")
        return ok(request, res)


# ---- 规则版本 / 影子回放 / 回滚 ----
@app.get("/api/rules/{kind}/{channel_id}/versions", summary="规则版本历史（首次访问以当前规则留基线）")
def rule_versions(request: Request, kind: str, channel_id: int,
                  limit: int = Query(default=20, ge=1, le=100)):
    with transaction() as con:
        res = rules_shadow_svc.list_versions(con, _actor(request), kind, channel_id,
                                             limit=limit)
        return ok(request, res)


@app.post("/api/rules/{kind}/{channel_id}/shadow", summary="规则影子回放（候选规则 vs 当前规则，只读）")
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


@app.get("/api/rules/{kind}/{channel_id}/shadow-runs", summary="规则影子回放记录")
def rule_shadow_runs(request: Request, kind: str, channel_id: int,
                     limit: int = Query(default=10, ge=1, le=50)):
    with read_conn() as con:
        return ok(request, rules_shadow_svc.list_shadow_runs(
            con, _actor(request), kind, channel_id, limit=limit))


@app.post("/api/rules/{kind}/{channel_id}/rollback", summary="回滚规则到指定版本（需输入「回滚」确认）")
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


# ---- 技能包与场景记忆 ----
@app.get("/api/skills", summary="场景技能包列表（周界 / 消防通道 / 值班室）")
def skills_list(request: Request):
    _actor(request)
    with read_conn() as con:
        return ok(request, skills_svc.list_packs(con))


@app.post("/api/skills/{skill_id}/run", summary="执行场景技能包（只读巡检清单）")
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


@app.get("/api/skills/memory", summary="场景记忆（人工备注 + 事件卡反馈统计）")
def skills_memory(request: Request, scene: str | None = Query(default=None),
                  limit: int = Query(default=20, ge=1, le=100)):
    with read_conn() as con:
        return ok(request, skills_svc.list_memory(con, _actor(request),
                                                  scene=scene, limit=limit))


@app.post("/api/skills/memory", summary="新增场景记忆备注")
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


# ---- 高危只读模拟（仅 admin；不生成可执行凭据） ----
@app.post("/api/agent/high-risk/simulate", summary="高危工具只读影响模拟（仅管理员；不生成 dry-run_token，不可执行）")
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


# ---------- 前端静态资源同源托管（MVP-02 §2.4）：frontend/dist ----------
# 生产/单机形态下由 nvr_api 同源提供前端页面（默认 http://127.0.0.1:8000/ 即可访问），
# 不依赖 Vite 开发服务器；可用 NVR_FRONTEND_DIST 覆盖目录，目录不存在时自动跳过。
_FRONTEND_DIST = Path(
    os.environ.get("NVR_FRONTEND_DIST")
    or (Path(__file__).resolve().parents[2] / "frontend" / "dist")
).resolve()

if (_FRONTEND_DIST / "index.html").is_file():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    _ASSETS_DIR = _FRONTEND_DIST / "assets"
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="frontend-assets")

    _RESERVED_PREFIXES = ("api/", "api", "docs", "redoc", "openapi.json", "healthz", "readyz")

    @app.get("/", include_in_schema=False)
    def _frontend_index():
        return FileResponse(str(_FRONTEND_DIST / "index.html"), media_type="text/html")

    @app.get("/{full_path:path}", include_in_schema=False)
    def _frontend_spa(full_path: str):
        """SPA history 路由回退：静态文件存在则返回文件，其余非 API 路径回退 index.html。"""
        if full_path.startswith(_RESERVED_PREFIXES):
            # 保留既有契约：未知 /api 路由统一由 HTTPException 处理器转为 400 INVALID_PARAM
            raise StarletteHTTPException(status_code=404)
        candidate = (_FRONTEND_DIST / full_path).resolve()
        try:
            candidate.relative_to(_FRONTEND_DIST)
        except ValueError:
            candidate = _FRONTEND_DIST / "index.html"
        if candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(_FRONTEND_DIST / "index.html"), media_type="text/html")
