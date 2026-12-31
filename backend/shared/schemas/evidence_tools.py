"""P1 证据层独立工具契约（与 TOOL_REGISTRY=11 严格隔离，不改动既有 AI 白名单）。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceToolName = Literal[
    "list_cameras", "search_events", "get_evidence_pack",
    "describe_event", "audit_query", "propose_change",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CameraFilter(StrictModel):
    group: str | None = Field(default=None, max_length=64)
    online: Literal["online", "offline"] | None = None


class TimeRange(StrictModel):
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class SearchEventsParams(StrictModel):
    query: str = Field(default="", max_length=256)
    channel_ids: list[int] | None = None
    time_range: TimeRange | None = None
    limit: int = Field(default=20, ge=1, le=100)


class EvidencePackParams(StrictModel):
    event_id: int = Field(ge=1)
    pre_ms: int = Field(default=10000, ge=0, le=600000)
    post_ms: int = Field(default=10000, ge=0, le=600000)


class DescribeEventParams(StrictModel):
    event_id: int = Field(ge=1)
    question: str = Field(default="", max_length=256)


class AuditQueryParams(StrictModel):
    time_range: TimeRange | None = None
    event_id: int | None = None


class ProposeChangeParams(StrictModel):
    tool: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class EvidenceToolSpec:
    name: str
    risk: Literal["low", "medium"]
    readonly: bool
    param_model: type[StrictModel]
    description: str


EVIDENCE_TOOL_REGISTRY: dict[str, EvidenceToolSpec] = {
    "list_cameras": EvidenceToolSpec(
        "list_cameras", "low", True, CameraFilter, "列出授权范围内的通道及能力位"),
    "search_events": EvidenceToolSpec(
        "search_events", "low", True, SearchEventsParams, "按时间/关键词检索统一事件 ID"),
    "get_evidence_pack": EvidenceToolSpec(
        "get_evidence_pack", "low", True, EvidencePackParams, "生成带 SHA-256 的可验证据包"),
    "describe_event": EvidenceToolSpec(
        "describe_event", "low", True, DescribeEventParams, "基于事实模板描述事件（不污染证据链）"),
    "audit_query": EvidenceToolSpec(
        "audit_query", "low", True, AuditQueryParams, "查询审计哈希链节点与验链结果"),
    "propose_change": EvidenceToolSpec(
        "propose_change", "medium", False, ProposeChangeParams,
        "只生成签名变更提案与前后差异；P1 不下发设备、不提供 execute"),
}

assert set(EVIDENCE_TOOL_REGISTRY) == {
    "list_cameras", "search_events", "get_evidence_pack",
    "describe_event", "audit_query", "propose_change",
}


def validate_evidence_tool(name: str, params: dict[str, Any]) -> StrictModel:
    spec = EVIDENCE_TOOL_REGISTRY.get(name)
    if spec is None:
        raise KeyError(f"evidence tool not allowed: {name}")
    return spec.param_model(**(params or {}))
