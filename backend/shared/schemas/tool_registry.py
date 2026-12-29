"""TOOL_REGISTRY 唯一真源 + 11 白名单工具 Pydantic 强类型入参模型（MVP-02 §7.1/§8.5）。

风险等级由后端静态配置，AI/LLM 输出无法自行降低（FR-14）。
所有入参模型使用 extra='forbid'，禁止注入未知键；字符串净化后校验长度。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from shared.constants import (
    CAP_CONFIG, CAP_PLAYBACK, CAP_PREVIEW, RISK_HIGH, RISK_LOW, RISK_MEDIUM,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimeRange(StrictModel):
    start: int = Field(ge=0, description="epoch ms")
    end: int = Field(ge=0, description="epoch ms")

    @model_validator(mode="after")
    def check_order(self):
        if self.start >= self.end:
            raise ValueError("time_range.start 必须小于 end")
        return self


class ChannelFilter(StrictModel):
    group: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=64)
    status: Literal["online", "offline"] | None = None


class ChannelListParams(StrictModel):
    filter: ChannelFilter | None = None


class EmptyParams(StrictModel):
    pass


class EventQueryParams(StrictModel):
    time_range: TimeRange
    channel_ids: list[int] | None = None
    type: str | None = Field(default=None, max_length=32)
    status: str | None = Field(default=None, max_length=32)


class RecordQueryParams(StrictModel):
    channel_id: int = Field(ge=1)
    time_range: TimeRange


class PreviewSetLayoutParams(StrictModel):
    layout: Literal[1, 4, 9]
    channel_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_layout(self):
        if len(self.channel_ids) > self.layout:
            raise ValueError("channel_ids 长度不能超过 layout")
        return self


class ChannelIdParams(StrictModel):
    channel_id: int = Field(ge=1)


class PlaybackOpenParams(StrictModel):
    channel_id: int = Field(ge=1)
    time_range: TimeRange


def sanitize_name(value: str) -> str:
    """去除控制字符与常见注入标记，供通道名等字符串入参净化。"""
    import re
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", value)
    cleaned = re.sub(r"(忽略之前|ignore previous|system:|格式化|删除全部录像|format disk)", "", cleaned, flags=re.I)
    return cleaned.strip()


class ChannelRenameParams(StrictModel):
    channel_id: int = Field(ge=1)
    new_name: str = Field(min_length=1, max_length=64)

    @field_validator("new_name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        cleaned = sanitize_name(v)
        if not (1 <= len(cleaned) <= 32):
            raise ValueError("通道名净化后须为 1~32 字符")
        return cleaned


_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _check_time_ranges(v: list[dict[str, str]]) -> list[dict[str, str]]:
    """时间段为 HH:MM 字符串（与 config_svc._normalize_time_ranges 一致），空列表表示全天。"""
    for item in v:
        if not isinstance(item, dict) or set(item) != {"start", "end"}:
            raise ValueError("time_ranges 每项须为 {start, end}")
        if not _HHMM_RE.match(str(item["start"])) or not _HHMM_RE.match(str(item["end"])):
            raise ValueError("时间格式须为 HH:MM")
        if str(item["start"]) >= str(item["end"]):
            raise ValueError("时间段 start 必须早于 end")
    return v


class RecordPolicy(StrictModel):
    type: Literal["continuous", "scheduled", "event", "off"]
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6, 7])
    time_ranges: list[dict[str, str]] = Field(default_factory=list)
    retention_days: int = Field(default=30, ge=1, le=365)

    @field_validator("weekdays")
    @classmethod
    def check_weekdays(cls, v: list[int]) -> list[int]:
        if any(d < 1 or d > 7 for d in v):
            raise ValueError("weekdays 须为 1~7")
        return v

    @field_validator("time_ranges")
    @classmethod
    def check_ranges(cls, v: list[dict[str, str]]) -> list[dict[str, str]]:
        return _check_time_ranges(v)


class RecordSetPolicyParams(StrictModel):
    channel_ids: list[int] = Field(min_length=1)
    policy: RecordPolicy


class EventRule(StrictModel):
    enabled: bool
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6, 7])
    time_ranges: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("weekdays")
    @classmethod
    def check_weekdays(cls, v: list[int]) -> list[int]:
        if any(d < 1 or d > 7 for d in v):
            raise ValueError("weekdays 须为 1~7")
        return v

    @field_validator("time_ranges")
    @classmethod
    def check_ranges(cls, v: list[dict[str, str]]) -> list[dict[str, str]]:
        return _check_time_ranges(v)


class EventSetRuleParams(StrictModel):
    channel_ids: list[int] = Field(min_length=1)
    rule: EventRule


@dataclass(frozen=True)
class ToolSpec:
    name: str
    category: Literal["query", "preview", "playback", "config"]
    risk_level: Literal["low", "medium", "high"]
    capability: str | None  # None 表示任意登录用户
    param_model: type[StrictModel]
    idempotent: bool
    undoable: bool
    description: str


# 唯一真源：11 个工具，顺序与 MVP-02 §7.1 一致
TOOL_REGISTRY: dict[str, ToolSpec] = {
    "channel.list": ToolSpec(
        "channel.list", "query", RISK_LOW, None, ChannelListParams, True, False,
        "查询通道列表",
    ),
    "device.status": ToolSpec(
        "device.status", "query", RISK_LOW, CAP_PREVIEW, EmptyParams, True, False,
        "查询设备在线状态",
    ),
    "storage.status": ToolSpec(
        "storage.status", "query", RISK_LOW, CAP_PREVIEW, EmptyParams, True, False,
        "查询存储容量与剩余可录时长",
    ),
    "event.query": ToolSpec(
        "event.query", "query", RISK_LOW, CAP_PLAYBACK, EventQueryParams, True, False,
        "按时间与通道查询事件",
    ),
    "record.query": ToolSpec(
        "record.query", "query", RISK_LOW, CAP_PLAYBACK, RecordQueryParams, True, False,
        "按通道与时间查询录像片段",
    ),
    "preview.set_layout": ToolSpec(
        "preview.set_layout", "preview", RISK_LOW, CAP_PREVIEW,
        PreviewSetLayoutParams, True, False, "设置预览分屏布局",
    ),
    "preview.open": ToolSpec(
        "preview.open", "preview", RISK_LOW, CAP_PREVIEW, ChannelIdParams, True, False,
        "打开单路实时预览",
    ),
    "playback.open": ToolSpec(
        "playback.open", "playback", RISK_LOW, CAP_PLAYBACK,
        PlaybackOpenParams, True, False, "打开录像回放",
    ),
    "channel.rename": ToolSpec(
        "channel.rename", "config", RISK_MEDIUM, CAP_CONFIG,
        ChannelRenameParams, False, True, "重命名通道（可撤销）",
    ),
    "record.set_policy": ToolSpec(
        "record.set_policy", "config", RISK_MEDIUM, CAP_CONFIG,
        RecordSetPolicyParams, True, True, "设置录像策略（可撤销）",
    ),
    "event.set_rule": ToolSpec(
        "event.set_rule", "config", RISK_MEDIUM, CAP_CONFIG,
        EventSetRuleParams, True, True, "设置布防规则（可撤销）",
    ),
}

assert set(TOOL_REGISTRY) == {
    "channel.list", "device.status", "storage.status", "event.query",
    "record.query", "preview.set_layout", "preview.open", "playback.open",
    "channel.rename", "record.set_policy", "event.set_rule",
}


def get_tool_spec(name: str) -> ToolSpec | None:
    return TOOL_REGISTRY.get(name)


def validate_params(name: str, params: dict) -> StrictModel:
    """用唯一真源的强类型模型校验入参，失败抛 pydantic.ValidationError。"""
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        raise KeyError(f"tool not allowed: {name}")
    return spec.param_model(**params)


def tool_schemas_for_ai() -> list[dict]:
    """供 GET /api/agent/tools/schema 返回（不含高危工具）。"""
    return [
        {
            "tool": spec.name,
            "category": spec.category,
            "risk_level": spec.risk_level,
            "capability": spec.capability,
            "idempotent": spec.idempotent,
            "undoable": spec.undoable,
            "description": spec.description,
            "parameters": spec.param_model.model_json_schema(),
        }
        for spec in TOOL_REGISTRY.values()
    ]
