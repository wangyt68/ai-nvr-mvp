"""路由层共享辅助：供 main.py 与拆分出的 APIRouter 模块复用，行为与历史 main.py 保持一致。"""
from __future__ import annotations

from typing import Any

from fastapi import Request

from shared.constants import ACTOR_HUMAN
from nvr_api.common import NvrError, request_id_of
from nvr_api.permission import rbac
from nvr_api.tool_gateway.gateway import ToolGateway


def actor_of(request: Request) -> rbac.Actor:
    return request.state.actor


def rid_of(request: Request) -> str:
    return request_id_of(request)


def gateway_of(con, request: Request, *, source: str | None = None) -> ToolGateway:
    return ToolGateway(
        con, actor_of(request), request_id=rid_of(request),
        source=source or getattr(request.state, "actor_type", ACTOR_HUMAN),
    )


def as_int(value: Any, name: str, *, minimum: int | None = None,
           maximum: int | None = None) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise NvrError("INVALID_PARAM", message=f"{name} 须为整数") from None
    if minimum is not None and v < minimum:
        raise NvrError("INVALID_PARAM", message=f"{name} 不能小于 {minimum}")
    if maximum is not None and v > maximum:
        raise NvrError("INVALID_PARAM", message=f"{name} 不能大于 {maximum}")
    return v
