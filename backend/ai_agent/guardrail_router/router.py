"""护栏路由：风险等级只查 shared.TOOL_REGISTRY 静态配置，LLM 输出无法自降（FR-14）。

路由策略：
  - 低风险 → 直接经 tool_client 调 nvr_api.tool_gateway 执行；
  - 中风险单通道 → 展示动作清单后执行（附撤销入口，由网关生成快照）；
  - 中风险批量 >1 通道 → ConfirmCard(medium) 等待 /api/agent/confirm（FR-15 Ask first）；
  - 高风险（5 高危工具）→ 不向 AI 暴露，拦截并记审计（FR-16/M2）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from shared.constants import (
    CAP_ADMIN, RISK_HIGH, RISK_LOW, RISK_MEDIUM, ROLE_CAPABILITIES,
)
from shared.schemas.api import ActionItem, ConfirmCard
from shared.schemas.tool_registry import get_tool_spec

from ai_agent.disambiguator import authorized_ids as _authorized_ids
from ai_agent.parser.models import ParseResult


@dataclass
class RouteDecision:
    kind: Literal["execute", "confirm_medium", "blocked_high_risk", "forbidden", "undo"]
    actions: list[ActionItem] = field(default_factory=list)
    code: str = "OK"
    confirm_card: ConfirmCard | None = None
    reason: str = ""


class GuardrailRouter:
    """步骤 4（权限预检）+ 5（静态风险判定）+ 6（护栏路由）。

    注：本模块仅做展示层收敛预检，最终裁决始终在 nvr_api.tool_gateway（§6.2）。
    """

    def route(self, actions: list[ActionItem], actor_ctx: dict[str, Any],
              parsed: ParseResult | None = None) -> RouteDecision:
        role = str(actor_ctx.get("role") or "guest")
        caps = set(actor_ctx.get("capabilities") or ROLE_CAPABILITIES.get(role, set()))
        is_admin = role == "admin" or CAP_ADMIN in caps

        # 1) 静态风险赋值（强制覆盖 parser/LLM 可能写入的任何风险字段）
        for a in actions:
            spec = get_tool_spec(a.tool)
            if spec is not None:
                a.risk_level = spec.risk_level
            elif a.tool == "__undo__":
                a.risk_level = RISK_MEDIUM
            else:
                a.risk_level = RISK_HIGH  # 未知/高危工具一律视为高风险

        # 2) 高风险：绝不向 AI 暴露执行路径
        high = [a for a in actions if a.risk_level == RISK_HIGH]
        if high:
            return RouteDecision(
                kind="blocked_high_risk",
                code="FORBIDDEN" if not is_admin else "HIGH_RISK_BLOCKED",
                actions=[],
                reason="该操作属于 5 类高危工具，不在 AI 可执行范围，请通过传统界面受控入口操作",
            )

        # 3) 撤销动作
        if len(actions) == 1 and actions[0].tool == "__undo__":
            return RouteDecision(kind="undo", actions=actions)

        # 4) 权限预检（继承发起人权限）
        for a in actions:
            spec = get_tool_spec(a.tool)
            if spec and spec.capability and spec.capability not in caps:
                return RouteDecision(
                    kind="forbidden", code="FORBIDDEN", actions=[],
                    reason="当前账号无此操作权限，请联系管理员",
                )
            # 通道级数据范围预检（authorized_channels 为空表示未下发，交由网关终裁）
            authorized = actor_ctx.get("authorized_channels")
            if authorized and a.target_channels:
                allowed_ids = _authorized_ids(authorized)
                if allowed_ids and any(cid not in allowed_ids for cid in a.target_channels):
                    return RouteDecision(
                        kind="forbidden", code="FORBIDDEN", actions=[],
                        reason="目标通道不在当前账号授权范围内",
                    )

        max_risk = max((a.risk_level for a in actions), default=RISK_LOW)
        impact_channels = {cid for a in actions for cid in a.target_channels}

        # 5) 中风险批量 >1 通道 → 显式确认卡片（FR-15）
        if max_risk == RISK_MEDIUM and len(impact_channels) > 1:
            return RouteDecision(
                kind="confirm_medium",
                code="CONFIRM_REQUIRED",
                actions=actions,
                confirm_card=ConfirmCard(
                    risk_level="medium",
                    is_admin=is_admin,
                    actions=actions,
                    undo_available=True,
                    undo_unavailable_reason=None,
                    zero_side_effect_on_cancel=True,
                    audited=True,
                ),
                reason="该操作影响多个通道，请确认动作清单后执行",
            )

        return RouteDecision(kind="execute", actions=actions)
