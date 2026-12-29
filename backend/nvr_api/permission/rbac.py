"""RBAC 与通道级数据范围下推（MVP-02 §6，纯函数，不信任 AI/前端自报角色）。"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from shared.constants import ALLOWED_TOOLS, CAP_ADMIN, CAP_CONFIG, CAP_PLAYBACK, CAP_PREVIEW
from shared.schemas.tool_registry import ToolSpec

from nvr_api.common import NvrError


@dataclass(frozen=True)
class Actor:
    """从数据库加载的发起人身份（唯一裁决依据）。"""
    user_id: int
    username: str
    role: str
    capabilities: frozenset[str]
    auth_session_id: str = ""
    must_change_password: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin" or CAP_ADMIN in self.capabilities


def actor_from_row(row, *, auth_session_id: str = "") -> Actor:
    caps = json.loads(row["capabilities_json"]) if "capabilities_json" in row.keys() else []
    return Actor(
        user_id=int(row["id"]),
        username=str(row["username"]),
        role=str(row["role_code"] if "role_code" in row.keys() else row["role"]),
        capabilities=frozenset(caps),
        auth_session_id=auth_session_id,
        must_change_password=bool(row["must_change_password"]),
    )


def load_actor(con: sqlite3.Connection, user_id: int, *, auth_session_id: str = "") -> Actor:
    row = con.execute(
        "SELECT u.*, r.code AS role_code, r.capabilities_json FROM users u "
        "JOIN roles r ON r.id = u.role_id WHERE u.id = ?", (user_id,),
    ).fetchone()
    if row is None:
        raise NvrError("UNAUTHORIZED", message="用户不存在")
    return actor_from_row(row, auth_session_id=auth_session_id)


def authorized_channels(con: sqlite3.Connection, actor: Actor, capability: str) -> set[int]:
    """纯函数：数据范围 = UserChannelGrant 中对应能力为真的通道集合；admin 全量。

    访客按 MVP-02 §6.1 可由通道级授权补充 playback（角色 capabilities 仅 preview）。
    """
    if actor.is_admin:
        return {int(r[0]) for r in con.execute("SELECT id FROM channels").fetchall()}
    col_map = {
        CAP_PREVIEW: "can_preview",
        CAP_PLAYBACK: "can_playback",
        CAP_CONFIG: "can_config",
        "export": "can_export",
    }
    if capability not in (actor.capabilities | ({CAP_PLAYBACK} if actor.role == "guest" else set())):
        return set()
    col = col_map.get(capability)
    if col is None:
        return set()
    rows = con.execute(
        f"SELECT channel_id FROM user_channel_grants WHERE user_id = ? AND {col} = 1",
        (actor.user_id,),
    ).fetchall()
    return {int(r[0]) for r in rows}


def can_access_channel(con: sqlite3.Connection, actor: Actor, channel_id: int,
                       capability: str) -> bool:
    return channel_id in authorized_channels(con, actor, capability)


def assert_channel_access(con: sqlite3.Connection, actor: Actor, channel_id: int,
                          capability: str) -> None:
    """REST 端点数据归属校验，禁止 ID 枚举越权。"""
    if int(channel_id) < 1:
        raise NvrError("INVALID_PARAM", message="channel_id 须为正整数")
    ch = con.execute("SELECT id FROM channels WHERE id = ?", (channel_id,)).fetchone()
    if ch is None:
        raise NvrError("CHANNEL_NOT_FOUND", details={"channel_id": channel_id})
    if not can_access_channel(con, actor, channel_id, capability):
        raise NvrError("FORBIDDEN", details={"channel_id": channel_id, "capability": capability})


def assert_capability(actor: Actor, capability: str) -> None:
    if capability not in actor.capabilities:
        raise NvrError("FORBIDDEN", details={"required_capability": capability})


def authorize_tool(con: sqlite3.Connection, actor: Actor, spec: ToolSpec,
                   target_channels: list[int]) -> None:
    """工具网关最终裁决前置：白名单 + 功能权限 + 通道级数据范围 + 高危角色门槛。"""
    if spec.name not in ALLOWED_TOOLS:
        raise NvrError("TOOL_NOT_ALLOWED", details={"tool": spec.name})
    cap = spec.capability
    if cap is not None and cap not in actor.capabilities:
        # 访客的 playback 可由通道授权补充（MVP-02 §6.1）
        if not (actor.role == "guest" and cap == CAP_PLAYBACK):
            raise NvrError("FORBIDDEN", details={"tool": spec.name, "required_capability": cap})
    if spec.risk_level == "high" and not actor.is_admin:
        raise NvrError("FORBIDDEN", details={"tool": spec.name, "reason": "admin_required"})
    if target_channels:
        allowed = authorized_channels(con, actor, cap or CAP_PREVIEW)
        illegal = sorted(set(target_channels) - allowed)
        if illegal:
            raise NvrError("FORBIDDEN", details={
                "tool": spec.name, "forbidden_channels": illegal,
                "capability": cap or CAP_PREVIEW,
            })


def actor_context(con: sqlite3.Connection, actor: Actor) -> dict:
    """组装转发给 ai_agent 的 actor_ctx（权限在网关侧仍会重算，不信任此快照）。"""
    return {
        "user_id": actor.user_id,
        "username": actor.username,
        "role": actor.role,
        "capabilities": sorted(actor.capabilities),
        "is_admin": actor.is_admin,
        "authorized_channels": {
            CAP_PREVIEW: sorted(authorized_channels(con, actor, CAP_PREVIEW)),
            CAP_PLAYBACK: sorted(authorized_channels(con, actor, CAP_PLAYBACK)),
            CAP_CONFIG: sorted(authorized_channels(con, actor, CAP_CONFIG)),
            "export": sorted(authorized_channels(con, actor, "export")),
        },
        "auth_session_id": actor.auth_session_id,
    }


def pagination(page: int, page_size: int, max_size: int = 100) -> tuple[int, int]:
    page = max(1, int(page))
    page_size = max(1, min(max_size, int(page_size)))
    return page, page_size
