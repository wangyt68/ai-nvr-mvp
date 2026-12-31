"""Local-only HTTP service (127.0.0.1) exposing the guardrail to any language.

安全边界（仅本机人类确认面可调用）：
  - Host 白名单：只接受 127.0.0.1 / localhost / [::1]，防 DNS rebinding；
  - 拒绝一切浏览器来源（Origin / Sec-Fetch-Site 非 none），防本地网页 CSRF；
  - 除 `/healthz` 外必须携带 `X-Guard-Token`，令牌存放在 guard-dir 下 0600 的
    `.service_token`（仅同用户可读），由 CLI / 独立确认面读取。
"""
from __future__ import annotations

import hmac
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .gateway import Gateway, GuardError

_LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _hostname_of(host_header: str) -> str:
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.split(":", 1)[0]


class ProposeBody(BaseModel):
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    actor: str = "ai"
    raw_utterance: str = ""
    parsed_intent: Any = None


class ApproveBody(BaseModel):
    proposal_id: str
    confirm_token: str
    confirm_phrase: str = ""
    oob_pin: str = ""
    actor: str = "human"


class ExecuteBody(BaseModel):
    proposal_id: str
    actor: str = "human"


class UndoBody(BaseModel):
    snapshot_id: str = ""
    actor: str = "human"


def create_app(gw: Gateway, *, service_token: str | None = None) -> FastAPI:
    app = FastAPI(title="agent-guard", version="0.2.0")
    expected_token = service_token if service_token is not None else gw.storage.service_token

    @app.middleware("http")
    async def guard_boundary(request: Request, call_next):
        if _hostname_of(request.headers.get("host", "")) not in _LOCAL_HOSTNAMES:
            return JSONResponse(status_code=403, content={
                "code": "FORBIDDEN_HOST", "message": "仅接受本机 Host（127.0.0.1 / localhost / [::1]）"})
        if request.headers.get("origin") or request.headers.get("sec-fetch-site") not in (None, "none"):
            return JSONResponse(status_code=403, content={
                "code": "FORBIDDEN_ORIGIN", "message": "拒绝浏览器来源调用；请通过 CLI 或本地确认面发起"})
        if request.url.path != "/healthz":
            supplied = request.headers.get("x-guard-token", "")
            if not supplied or not hmac.compare_digest(supplied, expected_token or ""):
                return JSONResponse(status_code=401, content={
                    "code": "AUTH_REQUIRED",
                    "message": "缺少或错误的 X-Guard-Token；从 guard-dir/.service_token 读取"})
        return await call_next(request)

    @app.exception_handler(GuardError)
    async def guard_error_handler(_request: Request, exc: GuardError):
        return JSONResponse(status_code=exc.http,
                            content={"code": exc.code, "message": exc.message})

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": "agent-guard"}

    @app.get("/tools/schema")
    def tools_schema():
        return {"tools": gw.registry.schemas(), "adapters": gw.adapter.capabilities()}

    @app.post("/propose")
    def propose(body: ProposeBody):
        return gw.propose(body.tool, body.params, actor=body.actor,
                          raw_utterance=body.raw_utterance, parsed_intent=body.parsed_intent)

    @app.post("/approve")
    def approve(body: ApproveBody):
        return gw.approve(body.proposal_id, body.confirm_token,
                          confirm_phrase=body.confirm_phrase, oob_pin=body.oob_pin,
                          actor=body.actor)

    @app.post("/execute")
    def execute(body: ExecuteBody):
        return gw.execute(body.proposal_id, actor=body.actor)

    @app.post("/undo")
    def undo(body: UndoBody):
        return gw.undo(body.snapshot_id, actor=body.actor)

    @app.post("/audit/verify")
    def verify():
        return gw.verify()

    @app.get("/audit/records")
    def records():
        return {"records": gw.storage.audit_records()}

    return app


def serve(gw: Gateway, host: str = "127.0.0.1", port: int = 8710) -> None:
    import uvicorn
    print(f"agent-guard local confirmation surface: http://{host}:{port} "
          f"(X-Guard-Token from {gw.storage.service_token_path})")
    uvicorn.run(create_app(gw), host=host, port=port, log_level="warning")
