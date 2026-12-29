"""解析器内部结构（与 shared.schemas.api.ParsedIntent 解耦，最终由 chat_api 组装契约）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class IntentSpec:
    """一条原子意图（对应至多一个白名单工具，或识别出的高危工具）。"""
    tool: str
    rule_id: str
    understood: str
    confidence: float = 0.95
    slots: dict[str, Any] = field(default_factory=dict)
    needs_channels: bool = False
    needs_time: bool = False
    needs_explicit_time_range: bool = False
    allow_batch: bool = False
    channel_param_key: str = "channel_id"   # channel_id / channel_ids / 空（无通道参数）
    high_risk_tool: str | None = None       # 命中 5 高危工具时为工具名，绝不进入执行
    kind: str = "tool"                      # tool / undo（撤销为受控网关动作，非 AI 白名单工具）
    time_from_clause: str = ""


@dataclass
class ParseResult:
    intents: list[IntentSpec] = field(default_factory=list)
    parser_version: str = "rules-0.1.0"
    parser_kind: str = "rules"  # rules / llm
    raw_text: str = ""
