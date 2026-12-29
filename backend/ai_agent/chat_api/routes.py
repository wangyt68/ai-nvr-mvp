"""ai_agent HTTP 路由：POST /agent/chat、/agent/result-summary、/agent/query-summary + GET /healthz / /readyz。"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from shared.schemas.api import AiServiceStatus
from shared.utils import new_request_id, now_ms

from ai_agent import config
from ai_agent.chat_api.pipeline import ChatContext, ChatPipeline
from ai_agent.parser.llm_adapter.base import LLMError, LLMTimeoutError, SummaryRejected

router = APIRouter()

_EMPTY_SUMMARY_STATS: dict[str, Any] = {
    "calls": 0, "ok": 0, "failed": 0, "rejected": 0, "timeout": 0,
    "last_error": "", "last_latency_ms": 0,
} 


class AgentChatRequest(BaseModel):
    text: str = Field(default="", max_length=512)
    session_id: str = ""
    channel_refs: list[int] = Field(default_factory=list)
    mode: str = Field(default="execute", pattern="^(parse_only|execute)$")
    actor_ctx: dict[str, Any] = Field(default_factory=dict)
    request_id: str = ""
    # 通用问答的多轮上下文（nvr_api 从会话记录提取；仅作不可信数据拼入提示词）
    history: list[dict[str, str]] = Field(default_factory=list, max_length=16)


class ResultSummaryRequest(BaseModel):
    """操作结果摘要第二段请求：facts 由 nvr_api 从受控回执构造（不信任浏览器自报）。"""
    facts: dict[str, Any] = Field(default_factory=dict)
    command_text: str = Field(default="", max_length=512)
    now_ms: int | None = None


class QuerySummaryRequest(BaseModel):
    """查询一句话结论第二段请求：facts 由 nvr_api 从只读查询结果构造。"""
    facts: dict[str, Any] = Field(default_factory=dict)
    command_text: str = Field(default="", max_length=512)
    now_ms: int | None = None


class InsightPolishRequest(BaseModel):
    """运营洞察润色请求（每日摘要 / 告警复核建议）：facts 与 draft 由 nvr_api 构造。"""
    kind: str = Field(default="daily", pattern="^(daily|alerts)$")
    facts: dict[str, Any] = Field(default_factory=dict)
    draft: str = Field(default="", max_length=800)
    now_ms: int | None = None


_pipeline = ChatPipeline()


def get_pipeline() -> ChatPipeline:
    return _pipeline


def _summary_meta(pipeline: ChatPipeline) -> dict[str, Any]:
    s = config.resolve_summary_settings()
    return {
        "summary_enabled": bool(s["enabled"]),
        "summary_llm_allowed": bool(s["llm_allowed"]),
        "summary_llm_ready": pipeline.summary_llm_ready()[0],
    }


@router.get("/healthz")
def healthz() -> dict[str, Any]:
    pipeline = get_pipeline()
    adapter = pipeline.llm_adapter
    desc = adapter.describe() if hasattr(adapter, "describe") else {"enabled": False}
    desc = dict(desc) if isinstance(desc, dict) else {"enabled": False}
    desc.setdefault("summary_stats", dict(_EMPTY_SUMMARY_STATS))
    desc.setdefault("query_stats", dict(_EMPTY_SUMMARY_STATS))
    desc.setdefault("insight_stats", dict(_EMPTY_SUMMARY_STATS))
    desc.update(_summary_meta(pipeline))
    settings = config.resolve_llm_settings()
    return {
        "status": "ok", "process": "ai_agent",
        # 有效解析后端：启用大模型时为 provider 名，否则为 none（规则解析）
        "llm_provider": desc.get("provider", "none") if desc.get("enabled") else "none",
        "llm_model": desc.get("model", ""),
        "llm_enabled": bool(desc.get("enabled")),
        "llm_requested_provider": settings.get("requested_provider"),
        "llm_configured": bool(settings.get("configured")),
        "llm_reason": settings.get("reason"),
        "llm": desc,
        "self_execute": config.SELF_EXECUTE,
        "nvr_api_url": config.NVR_API_URL,
        "ts": now_ms(),
    }


@router.get("/readyz")
def readyz() -> dict[str, Any]:
    adapter = get_pipeline().llm_adapter
    desc = adapter.describe() if hasattr(adapter, "describe") else {"enabled": False}
    if desc.get("enabled"):
        msg = f"AI 助手就绪（{desc.get('provider')}/{desc.get('model')}）"
    else:
        msg = "AI 助手就绪（规则解析）"
    return AiServiceStatus(available=True, degraded=False, message=msg).model_dump()


@router.post("/agent/chat")
def agent_chat(body: AgentChatRequest, request: Request) -> dict[str, Any]:
    """供 nvr_api 转发调用。

    普通 def（由 FastAPI 放线程池执行）：接入真实大模型时推理可能耗时数秒，
    绝不能在事件循环里同步阻塞 /healthz、/readyz 等其它请求。
    响应体同时含 ApiResponse 字段与顶层决策字段（clarification/actions/parsed_intent/rejected），
    以兼容 nvr_api 现有读取方式（见 pipeline.py 顶部说明）。
    """
    ctx = ChatContext(
        text=body.text,
        session_id=body.session_id,
        channel_refs=body.channel_refs,
        mode=body.mode,
        actor_ctx=body.actor_ctx,
        auth_headers=dict(request.headers),
        request_id=body.request_id or new_request_id(),
        history=list(body.history or []),
    )
    return get_pipeline().run(ctx)


@router.post("/agent/result-summary")
def result_summary(body: ResultSummaryRequest) -> dict[str, Any]:
    """操作结果摘要第二段（仅由 nvr_api 服务内网调用，不暴露给浏览器）。

    只复述 nvr_api 给出的事实包：不判定成败、不产生动作、不进入解析/消歧/路由/网关。
    模型不可用、超时、输出未通过防幻觉校验时返回 ok=False，由 nvr_api 静默保留确定性模板。
    """
    pipeline = get_pipeline()
    adapter = pipeline.llm_adapter
    ready, reason = pipeline.summary_llm_ready()
    provider = str(getattr(adapter, "provider", "") or "") if ready else ""
    model = str(getattr(adapter, "model", "") or "") if ready else ""
    if not ready:
        return {"ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
                "reason": reason}
    t0 = time.monotonic()
    try:
        text = adapter.summarize(body.facts, command_text=body.command_text,
                                 now_ms=body.now_ms)
    except SummaryRejected:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "rejected"}
    except LLMTimeoutError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "timeout"}
    except LLMError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    except Exception:  # noqa: BLE001 - 任何异常都只降级为模板，不暴露堆栈
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    return {
        "ok": True, "text": str(text or ""), "provider": provider, "model": model,
        "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "",
    }


@router.post("/agent/query-summary")
def query_summary(body: QuerySummaryRequest) -> dict[str, Any]:
    """查询一句话结论第二段（仅服务内网调用）：只复述只读查询结果，不声称执行任何操作。

    与 /agent/result-summary 完全独立：不进入解析/消歧/路由/网关，不产生任何动作。
    模型不可用、超时、输出未通过防幻觉校验时返回 ok=False，由 nvr_api 静默保留确定性模板。
    """
    pipeline = get_pipeline()
    adapter = pipeline.llm_adapter
    ready, reason = pipeline.summary_llm_ready()
    provider = str(getattr(adapter, "provider", "") or "") if ready else ""
    model = str(getattr(adapter, "model", "") or "") if ready else ""
    if not ready:
        return {"ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
                "reason": reason}
    t0 = time.monotonic()
    try:
        text = adapter.summarize_query(body.facts, command_text=body.command_text,
                                       now_ms=body.now_ms)
    except SummaryRejected:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "rejected"}
    except LLMTimeoutError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "timeout"}
    except LLMError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    except Exception:  # noqa: BLE001 - 任何异常都只降级为模板，不暴露堆栈
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    return {
        "ok": True, "text": str(text or ""), "provider": provider, "model": model,
        "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "",
    }


@router.post("/agent/insights/polish")
def insights_polish(body: InsightPolishRequest) -> dict[str, Any]:
    """运营洞察润色（仅服务内网调用）：把每日摘要 / 告警复核建议草稿润色为自然中文。

    只复述 facts 与 draft，不改变任何数据；模型不可用/超时/输出未通过校验时返回 ok=False，
    由 nvr_api 静默保留确定性草稿。
    """
    pipeline = get_pipeline()
    adapter = pipeline.llm_adapter
    ready, reason = pipeline.summary_llm_ready()
    provider = str(getattr(adapter, "provider", "") or "") if ready else ""
    model = str(getattr(adapter, "model", "") or "") if ready else ""
    if not ready:
        return {"ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
                "reason": reason}
    t0 = time.monotonic()
    try:
        text = adapter.polish_insight(body.kind, body.facts, body.draft,
                                      now_ms=body.now_ms)
    except SummaryRejected:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "rejected"}
    except LLMTimeoutError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "timeout"}
    except LLMError:
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    except Exception:  # noqa: BLE001 - 任何异常都只降级为草稿，不暴露堆栈
        return {"ok": False, "text": "", "provider": provider, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "error"}
    return {
        "ok": True, "text": str(text or ""), "provider": provider, "model": model,
        "latency_ms": int((time.monotonic() - t0) * 1000), "reason": "",
    }
