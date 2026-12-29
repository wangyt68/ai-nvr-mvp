"""LLMAdapter 接口 + 强制 JSON Schema 约束的结构化 IntentPlan（MVP-02 §7.2 步骤2 / P3）。

LLM 只产出结构化意图，绝不产出工具执行凭据、风险等级或自由文本（FR-14）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from ai_agent.parser.models import ParseResult

# 强制 JSON Schema：仅 11 白名单工具名，禁止自由文本与风险等级自报
INTENT_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["intents"],
    "properties": {
        "intents": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["tool", "slots"],
                "properties": {
                    "tool": {
                        "type": "string",
                        "enum": [
                            "channel.list", "device.status", "storage.status",
                            "event.query", "record.query", "preview.set_layout",
                            "preview.open", "playback.open", "channel.rename",
                            "record.set_policy", "event.set_rule",
                        ],
                    },
                    "slots": {"type": "object", "additionalProperties": True},
                    "understood": {"type": "string", "maxLength": 200},
                },
            },
        }
    },
}


class IntentPlan(BaseModel):
    """LLM 结构化输出模型（严格白名单，无 risk_level / credentials 字段）。"""
    intents: list[dict[str, Any]] = Field(default_factory=list)


class LLMError(RuntimeError):
    """LLM 调用/解析失败（由上层降级到规则解析）。"""


class LLMTimeoutError(LLMError):
    """LLM 调用超时（上层据此区分 timeout 与其它失败，用于摘要降级统计）。"""


class SummaryRejected(LLMError):
    """摘要输出未通过防幻觉校验（上层保持确定性模板，不向用户暴露原因）。"""


class LLMAdapter(ABC):
    #: 是否真正启用了大模型（NullAdapter=False）
    enabled: bool = False
    #: 是否实现了操作结果摘要能力（summarize）
    supports_summary: bool = False
    #: 供 /healthz 等展示的非敏感描述（不得包含密钥）
    def describe(self) -> dict[str, Any]:
        return {"enabled": False, "provider": "none", "model": ""}

    @abstractmethod
    def parse(self, text: str, *, now: Any = None, catalog: Any = None,
              channel_refs: list[int] | None = None) -> ParseResult:
        ...

    def answer(self, question: str, *, snapshot: dict[str, Any] | None = None,
               data_used: list[str] | None = None,
               history: list[dict[str, str]] | None = None,
               now: Any = None) -> str:
        """通用问答（纯文本回答，仅信息与指引，不产生任何动作）。

        默认未实现（抛 LLMError）：规则解析后端不提供自由问答，由上层退回指令引导。
        """
        raise LLMError("当前解析后端不支持通用问答")

    def summarize(self, facts: dict[str, Any], *, command_text: str = "",
                  now_ms: int | None = None) -> str:
        """操作结果摘要（1~2 句复述回执事实，不判定成败、不产生动作）。

        默认未实现（抛 LLMError）：上层保持确定性模板摘要。
        """
        raise LLMError("当前解析后端不支持操作结果摘要")

    def summarize_query(self, facts: dict[str, Any], *, command_text: str = "",
                        now_ms: int | None = None) -> str:
        """查询一句话结论（只复述只读查询结果，不声称执行任何操作）。

        默认未实现（抛 LLMError）：上层保持确定性模板结论。
        """
        raise LLMError("当前解析后端不支持查询结论")

    def polish_insight(self, kind: str, facts: dict[str, Any], draft: str, *,
                       now_ms: int | None = None) -> str:
        """运营洞察润色（每日摘要 / 告警复核建议）：只润色系统草稿，不编造数据、不声称执行操作。

        默认未实现（抛 LLMError）：上层保持确定性草稿。
        """
        raise LLMError("当前解析后端不支持洞察润色")


class NullAdapter(LLMAdapter):
    """provider=none：不启用 LLM，调用方回退规则解析。"""

    enabled = False

    def parse(self, text: str, *, now: Any = None, catalog: Any = None,
              channel_refs: list[int] | None = None) -> ParseResult:
        return ParseResult(raw_text=text)
