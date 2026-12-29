"""统一返回体与对话卡片结构化契约（对齐 MVP-02 §8.1 / §8.4 / §8.6）。

字段以 MVP-02 §8.4 OpenAPI Schema 为准；前端 MVP-01B 卡片 A~F 直接消费。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from shared.constants import (
    PARSER_VERSION, PROMPT_VERSION, STATUS_SUCCEEDED, VALID_STATUSES,
)
from shared.error_codes import http_status_for, message_for


class ApiResponse(BaseModel):
    code: str = "OK"
    status: str = STATUS_SUCCEEDED
    message: str = "操作成功"
    data: Any = None
    details: Any = None
    request_id: str = ""
    ts: int = 0
    audited: bool | None = None  # 拒绝/拦截/取消响应带 True，供前端呈现「已记入审计」

    @classmethod
    def ok(cls, data: Any = None, *, status: str = STATUS_SUCCEEDED,
           message: str = "操作成功", request_id: str = "", ts: int = 0,
           audited: bool | None = None) -> "ApiResponse":
        return cls(code="OK", status=status, message=message, data=data,
                   request_id=request_id, ts=ts, audited=audited)

    @classmethod
    def err(cls, code: str, *, status: str | None = None,
            message: str | None = None, details: Any = None,
            data: Any = None, request_id: str = "", ts: int = 0,
            audited: bool | None = None) -> "ApiResponse":
        return cls(
            code=code,
            status=status or "REJECTED",
            message=message_for(code, message),
            data=data,
            details=details,
            request_id=request_id,
            ts=ts,
            audited=audited,
        )

    @property
    def http_status(self) -> int:
        return http_status_for(self.code)


class ActionItem(BaseModel):
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    risk_level: Literal["low", "medium", "high"] = "low"
    target_channels: list[int] = Field(default_factory=list)
    impact_channel_count: int = 0
    description: str = ""


class ParsedIntent(BaseModel):
    understood: str = ""
    will_execute: str = ""
    risk_label: Literal["low", "medium", "high"] = "low"
    actions: list[ActionItem] = Field(default_factory=list)
    impact_summary: str = ""
    basis: str = ""
    parser_version: str = PARSER_VERSION
    prompt_version: str = PROMPT_VERSION
    confidence: float = 1.0


class ClarificationCandidate(BaseModel):
    channel_id: int
    alias: str
    status: Literal["online", "offline"] = "online"
    authorized: bool = True


class Clarification(BaseModel):
    reason: Literal["AMBIGUOUS_CHANNEL", "AMBIGUOUS_TIME"]
    prompt: str
    candidates: list[ClarificationCandidate] = Field(default_factory=list)


class DryRunImpact(BaseModel):
    operation: str = ""
    affected_channels: list[int] = Field(default_factory=list)
    time_range: dict[str, int] = Field(default_factory=dict)
    data_volume: str = ""
    detail_list: list[dict[str, Any]] = Field(default_factory=list)
    dry_run_token: str = ""


class Receipt(BaseModel):
    action_index: int
    tool: str
    result: Literal["success", "failed", "not_executed", "rejected", "undone"]
    code: str = "OK"
    message: str = ""
    suggestion: str | None = None
    fail_fast: bool = True
    audited: bool = True
    undo_available: bool = False
    undo_unavailable_reason: str | None = None
    snapshot_id: str | None = None


class ConfirmCard(BaseModel):
    risk_level: Literal["medium", "high"]
    is_admin: bool
    actions: list[ActionItem] = Field(default_factory=list)
    dry_run: DryRunImpact | None = None
    confirm_text_required: str | None = None
    undo_available: bool = False
    undo_unavailable_reason: str | None = None
    zero_side_effect_on_cancel: bool = True
    audited: bool = True


class QueryResult(BaseModel):
    tool: str
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    caliber_note: str = ""
    audited: bool = True


class CapabilityGuide(BaseModel):
    example_commands: list[str] = Field(default_factory=list)
    allowed_categories: list[str] = Field(default_factory=list)


class AiServiceStatus(BaseModel):
    available: bool = True
    degraded: bool = False
    message: str = "AI 助手就绪"


# ---- 请求体契约 ----
class ChatRequest(BaseModel):
    text: str = Field(default="", max_length=512)
    session_id: str = ""
    channel_refs: list[int] = Field(default_factory=list)
    mode: Literal["parse_only", "execute"] = "execute"


class ConfirmRequest(BaseModel):
    confirm_token: str = ""
    confirm_text: str | None = None
    action: Literal["confirm", "cancel"] = "confirm"


class DryRunRequest(BaseModel):
    tool: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class UndoRequest(BaseModel):
    snapshot_id: str = ""


class ResultSummaryRequest(BaseModel):
    """操作结果摘要第二段请求：只需定位到已落库的助手消息（事实包由服务端重建）。"""
    session_id: str = ""
    request_id: str = ""


class QuerySummaryRequest(BaseModel):
    """查询一句话结论第二段请求（与 ResultSummaryRequest 同构，独立端点与字段）。"""
    session_id: str = ""
    request_id: str = ""


class AuditAnchorRequest(BaseModel):
    note: str = Field(default="", max_length=200)


class AuditExportRequest(BaseModel):
    """审计导出：须显式输入「导出」确认，并记录导出人与原因（audit.export）。"""
    confirm_text: str = ""
    reason: str = Field(default="", max_length=200)
    actor_type: str | None = None
    risk_level: str | None = None
    result: str | None = None
    action: str | None = None


class ToolInvokeRequest(BaseModel):
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False


__all__ = [
    "ApiResponse", "ActionItem", "ParsedIntent", "Clarification",
    "ClarificationCandidate", "DryRunImpact", "Receipt", "ConfirmCard",
    "QueryResult", "CapabilityGuide", "AiServiceStatus", "ChatRequest",
    "ConfirmRequest", "DryRunRequest", "UndoRequest", "ResultSummaryRequest",
    "QuerySummaryRequest", "ToolInvokeRequest", "AuditAnchorRequest",
    "AuditExportRequest", "VALID_STATUSES",
]
