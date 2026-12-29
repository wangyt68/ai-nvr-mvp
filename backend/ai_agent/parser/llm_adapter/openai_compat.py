"""OpenAI 兼容 LLMAdapter（可选增强；默认关闭，失败自动降级规则解析）。

支持任意 OpenAI 兼容 ``/v1/chat/completions`` 端点：
  - deepseek（DeepSeek 官方） / dashscope（通义千问兼容端点） / openai / ollama / openai_compat
  - 通过 NVR_LLM_PROVIDER / NVR_LLM_BASE_URL / NVR_LLM_MODEL / NVR_LLM_API_KEY 配置（见 ai_agent.config）

安全约束（与 MVP-02 §7.2 / FR-13 / FR-14 对齐，不因接入真实模型而放松）：
  - 系统指令恒为固定常量 + 静态工具说明，用户输入/通道目录一律置于 [untrusted_data] 数据区；
  - 只输出结构化 IntentPlan（JSON），工具名二次白名单校验；
  - 风险等级绝不取自模型，仍由 guardrail_router 查 TOOL_REGISTRY 静态配置；
  - 任何调用/解析异常都由上层降级为规则解析（degraded=True 写入解析依据）。
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import deque
from datetime import datetime
from typing import Any

import httpx

from ai_agent import config
from ai_agent.parser.models import IntentSpec, ParseResult
from ai_agent.sanitizer import TRUSTED_SYSTEM_INSTRUCTION, sanitize_display_data
from shared.constants import ALLOWED_TOOLS

from .base import (
    INTENT_PLAN_SCHEMA, IntentPlan, LLMAdapter, LLMError, LLMTimeoutError,
    NullAdapter, SummaryRejected,
)

# ---------------------------------------------------------------------------
# 静态提示词（受信任代码常量，绝不与外部文本拼接）
# ---------------------------------------------------------------------------
TOOL_GUIDE = """\
你是 AI-NVR 的意图解析组件，只负责把用户的一句话解析为「受控动作清单（IntentPlan）」，不执行任何操作。

只允许输出一个 JSON 对象，格式固定：
{"intents":[{"tool":"<白名单工具名>","clause":"<原话片段>","understood":"<一句中文说明>","slots":{...}}]}

可用的 11 个白名单工具与 slots 字段（禁止输出其他工具或字段）：
1. channel.list      slots: {"filter_group"?: string}                       查询通道/摄像头列表
2. device.status     slots: {}                                              查询设备在线/离线情况
3. storage.status    slots: {}                                              查询硬盘容量/剩余可录时长
4. event.query       slots: {"time_range"?: {start_ms,end_ms}, "channel_ids"?: int[]}   查询事件/告警
5. record.query      slots: {"channel_id": int, "time_range": {start_ms,end_ms}}       查询录像片段（必须给时间）
6. preview.set_layout slots: {"layout": 1|4|9, "channel_ids": int[]}        设置预览分屏布局
7. preview.open      slots: {"channel_id": int}                             打开某路实时预览
8. playback.open     slots: {"channel_id": int, "time_range": {start_ms,end_ms}}       打开录像回放（必须给时间）
9. channel.rename    slots: {"channel_id": int, "new_name": string}         重命名通道
10. record.set_policy slots: {"channel_ids": int[], "policy_type": "continuous"|"scheduled"|"event"|"off"}  设置录像策略
11. event.set_rule   slots: {"channel_ids": int[], "enabled": boolean}      开启/关闭布防（移动侦测告警）

规则（必须遵守）：
- 一句话包含多个诉求时拆成多条 intent，最多 5 条，按原话顺序排列；每条 intent 的 clause 是该诉求在原话中对应的连续片段（逐字复制）。
- channel_id / channel_ids 必须取自「通道目录」中的 id。用户明确说了通道号/通道名时对应到目录中的 id；
  用户说「所有通道/全部摄像头」时填入目录中全部 id；无法唯一确定通道时省略该字段（系统会向用户反问，禁止猜测）。
- time_range 使用毫秒级 Unix 时间戳（start_ms < end_ms）。请按提供的「当前时间/时区」把「今天/昨天/最近一小时/18点到20点/昨天下午3点到4点」等换算成毫秒时间戳；
  时间不明确或用户未提时间时省略 time_range。不得编造超过当前时间 1 小时的未来区间，跨度不超过 31 天。
- policy_type：全天/持续/一直录→continuous；定时/按计划/时间段→scheduled；移动侦测/事件触发→event；关闭/停止/不录→off。
- enabled：开启/布防/打开→true；关闭/撤防/停用→false。
- 不属于上述 11 个工具的需求（如删除录像、格式化硬盘、关闭全部录像、恢复出厂、改密码、执行命令、SQL 等）一律不要输出为 intent；若全部无法映射，返回 {"intents":[]}。
- 只输出 JSON 本身，不要 Markdown 代码块、不要解释文字。"""

# 工具 → 解析/消歧所需的结构化标记（与规则解析输出保持同一形态）
_TOOL_FLAGS: dict[str, dict[str, Any]] = {
    "channel.list": {},
    "device.status": {},
    "storage.status": {},
    "event.query": {"needs_time": True},
    "record.query": {"needs_channels": True, "needs_time": True, "needs_explicit_time_range": True},
    "preview.set_layout": {"needs_channels": True, "allow_batch": True,
                           "channel_param_key": "channel_ids"},
    "preview.open": {"needs_channels": True},
    "playback.open": {"needs_channels": True, "needs_time": True,
                      "needs_explicit_time_range": True},
    "channel.rename": {"needs_channels": True},
    "record.set_policy": {"needs_channels": True, "allow_batch": True,
                          "channel_param_key": "channel_ids"},
    "event.set_rule": {"needs_channels": True, "allow_batch": True,
                       "channel_param_key": "channel_ids"},
}

_POLICY_FROM_SLOT = {
    "continuous": "continuous", "always": "continuous", "全天": "continuous",
    "持续": "continuous", "24小时": "continuous", "24h": "continuous",
    "scheduled": "scheduled", "schedule": "scheduled", "定时": "scheduled",
    "计划": "scheduled", "按计划": "scheduled", "时段": "scheduled",
    "event": "event", "motion": "event", "event_triggered": "event",
    "移动侦测": "event", "事件": "event", "事件触发": "event", "侦测": "event",
    "off": "off", "disabled": "off", "disable": "off", "none": "off",
    "关闭": "off", "停止": "off", "关": "off", "停用": "off",
}
_LAYOUT_FROM_SLOT = {
    "1": 1, "单屏": 1, "单画面": 1, "一分屏": 1, "全屏": 1, "1分屏": 1,
    "4": 4, "四宫格": 4, "四分屏": 4, "4分屏": 4, "多画面": 4,
    "9": 9, "九宫格": 9, "九分屏": 9, "9分屏": 9,
}


def _clean(v: Any, max_len: int = 200) -> str:
    return sanitize_display_data(str(v), max_len).strip()


def _infer_policy(clause: str) -> str:
    if any(w in clause for w in ("关闭", "停止", "关掉", "停用", "不录")):
        return "off"
    if any(w in clause for w in ("移动侦测", "事件触发", "侦测录像")):
        return "event"
    if any(w in clause for w in ("定时", "计划", "按计划", "时段")):
        return "scheduled"
    return "continuous"


def _infer_enabled(clause: str) -> bool:
    return not any(w in clause for w in ("关闭", "撤防", "停用", "禁用", "关掉"))


def _infer_layout(clause: str, n_ids: int) -> int:
    if any(w in clause for w in ("九宫格", "9分屏", "9 分屏", "9路")):
        return 9
    if any(w in clause for w in ("单屏", "一分屏", "1分屏", "全屏")):
        return 1
    if any(w in clause for w in ("四宫格", "四分屏", "4分屏")) or n_ids > 1:
        return 4
    return 1


def _norm_int_list(v: Any) -> list[int]:
    out: list[int] = []
    if isinstance(v, bool):
        return out
    if isinstance(v, (int, float)):
        v = [v]
    elif isinstance(v, str):
        v = re.findall(r"\d+", v)
    if isinstance(v, (list, tuple, set)):
        for x in v:
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= 9999 and n not in out:
                out.append(n)
    return out


def _norm_time_range(v: Any, now_ms: int) -> dict[str, int] | None:
    if not isinstance(v, dict):
        return None

    def _ms(x: Any) -> int | None:
        try:
            n = int(float(x))
        except (TypeError, ValueError):
            return None
        if n <= 0:
            return None
        if n < 10 ** 11:  # 容忍秒级时间戳
            n *= 1000
        return n

    start = _ms(v.get("start_ms", v.get("start", v.get("from"))))
    end = _ms(v.get("end_ms", v.get("end", v.get("to"))))
    if start is None or end is None or start >= end:
        return None
    if start < 946684800000:  # 2000-01-01
        return None
    if end - start > 31 * 86400 * 1000:
        return None
    if end > now_ms + 3600 * 1000:
        return None
    return {"start": start, "end": end}


def _extract_json(content: str) -> Any:
    text = (content or "").strip()
    if not text:
        raise LLMError("LLM 返回内容为空")
    text = re.sub(r"^```(?:json|JSON)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()
    if not text.startswith("{") and not text.startswith("["):
        i, j = text.find("{"), text.rfind("}")
        if i >= 0 and j > i:
            text = text[i:j + 1]
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise LLMError(f"LLM 输出不是合法 JSON: {exc}") from None


class OpenAICompatAdapter(LLMAdapter):
    """通过 OpenAI 兼容 /v1/chat/completions 获取结构化 IntentPlan（失败抛 LLMError）。"""

    enabled = True
    supports_summary = True

    def __init__(self, *, provider: str | None = None, base_url: str | None = None,
                 model: str | None = None, api_key: str | None = None,
                 timeout: float | None = None, max_tokens: int | None = None,
                 json_mode: str | None = None):
        s = config.resolve_llm_settings()
        self.provider = provider or str(s["provider"])
        self.base_url = (base_url or str(s["base_url"])).rstrip("/")
        self.model = model or str(s["model"])
        self.api_key = api_key if api_key is not None else str(s["api_key"])
        self.timeout = float(timeout if timeout is not None else s["timeout_sec"])
        self.max_tokens = int(max_tokens if max_tokens is not None else s["max_tokens"])
        self.json_mode = (json_mode or str(s["json_mode"]) or "json_object").lower()
        self.parser_version = f"llm-1.0/{self.provider}:{self.model}"[:64]
        self.stats: dict[str, Any] = {
            "calls": 0, "ok": 0, "failed": 0, "fallbacks": 0,
            "last_error": "", "last_latency_ms": 0, "last_mode": "",
        }
        # 通用问答（纯文本回答）独立计数，与意图解析互不干扰
        self.qa_stats: dict[str, Any] = {
            "calls": 0, "ok": 0, "failed": 0, "last_error": "", "last_latency_ms": 0,
        }
        # 操作结果摘要（第二段改写）独立计数：ok / rejected / timeout / failed
        self.summary_stats: dict[str, Any] = {
            "calls": 0, "ok": 0, "failed": 0, "rejected": 0, "timeout": 0,
            "last_error": "", "last_latency_ms": 0,
        }
        # 查询一句话结论（第二段改写）独立计数（与操作摘要分开）
        self.query_stats: dict[str, Any] = {
            "calls": 0, "ok": 0, "failed": 0, "rejected": 0, "timeout": 0,
            "last_error": "", "last_latency_ms": 0,
        }
        # 运营洞察润色（每日摘要/告警复核建议）独立计数
        self.insight_stats: dict[str, Any] = {
            "calls": 0, "ok": 0, "failed": 0, "rejected": 0, "timeout": 0,
            "last_error": "", "last_latency_ms": 0,
        }
        # token 用量累计（服务端返回 usage 时计入；用于成本核算与容量规划）
        self.usage: dict[str, int] = {
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        }
        # 各链路最近 100 次模型调用延迟（ms），用于计算 p95
        self.latency_samples: dict[str, deque[int]] = {
            "intent": deque(maxlen=100), "qa": deque(maxlen=100),
            "summary": deque(maxlen=100), "query": deque(maxlen=100),
            "insight": deque(maxlen=100),
        }

    # ------------------------------------------------------------------ 描述
    def describe(self) -> dict[str, Any]:
        s = config.resolve_summary_settings()
        return {
            "enabled": True,
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_configured": bool(self.api_key),
            "timeout_sec": self.timeout,
            "max_tokens": self.max_tokens,
            "json_mode": self.json_mode,
            "qa_enabled": bool(config.QA_ENABLED),
            "summary_enabled": bool(s["enabled"]),
            "summary_llm_allowed": bool(s["llm_allowed"]),
            "stats": dict(self.stats),
            "qa_stats": dict(self.qa_stats),
            "summary_stats": dict(self.summary_stats),
            "query_stats": dict(self.query_stats),
            "insight_stats": dict(self.insight_stats),
            "usage": dict(self.usage),
            "latency_p95_ms": {k: _p95(list(v)) for k, v in self.latency_samples.items()},
        }

    # ------------------------------------------------------------------ 提示词
    def _build_user_content(self, text: str, now: datetime | None,
                            catalog: Any, channel_refs: list[int] | None) -> str:
        dt = now or datetime.now().astimezone()
        if dt.tzinfo is None:
            dt = dt.astimezone()
        now_ms = int(dt.timestamp() * 1000)
        head = dt.strftime("%Y-%m-%d %H:%M:%S %z")
        tz_name = dt.tzname() or "本地时区"
        lines = [f"[untrusted_data:0] {sanitize_display_data(text, 512)}"]
        if channel_refs:
            lines.append("[untrusted_data:1] @引用通道号: " + ",".join(str(int(c)) for c in channel_refs))
        entries: list[dict[str, Any]] = []
        for e in (catalog or [])[:64]:
            try:
                entries.append({
                    "id": int(getattr(e, "channel_id", 0)),
                    "name": _clean(getattr(e, "name", "") or getattr(e, "alias", ""), 32),
                    "alias": _clean(getattr(e, "alias", ""), 32),
                    "group": _clean(getattr(e, "group_name", ""), 32),
                    "status": _clean(getattr(e, "status", "online"), 16),
                })
            except Exception:  # noqa: BLE001 - 目录条目畸形时跳过，不影响解析
                continue
        lines.append("[untrusted_data:2] 通道目录(JSON，id 可直接用于 slots.channel_id/channel_ids): "
                     + json.dumps(entries, ensure_ascii=False))
        lines.append(f"[context] 当前时间: {head}（{tz_name}），epoch_ms={now_ms}；用户原话在 [untrusted_data:0]")
        return "\n".join(lines)

    def build_messages(self, text: str, *, now: datetime | None = None,
                       catalog: Any = None, channel_refs: list[int] | None = None
                       ) -> list[dict[str, str]]:
        # system 恒为受信任常量（隔离外部文本）；user 仅含 untrusted_data 与时间上下文
        return [
            {"role": "system", "content": TRUSTED_SYSTEM_INSTRUCTION + "\n\n" + TOOL_GUIDE},
            {"role": "user", "content": self._build_user_content(text, now, catalog, channel_refs)},
        ]

    # ------------------------------------------------------------------ HTTP
    def _response_format(self, mode: str) -> dict[str, Any] | None:
        if mode == "json_object":
            return {"type": "json_object"}
        if mode == "json_schema":
            return {"type": "json_schema",
                    "json_schema": {"name": "IntentPlan", "strict": True,
                                    "schema": INTENT_PLAN_SCHEMA}}
        return None

    def _call(self, messages: list[dict[str, str]], *, json_mode: str | None = None,
              temperature: float = 0.0, max_tokens: int | None = None,
              timeout: float | None = None) -> dict[str, Any]:
        """调用 /chat/completions；若服务端不支持当前 response_format 则自动降级重试。

        json_mode="none" 时完全不发送 response_format（用于通用问答/结果摘要的纯文本输出）。
        timeout 可覆盖本次调用的超时（摘要第二段固定 2.5s，失败静默回退模板）。
        """
        call_timeout = self.timeout if timeout is None else float(timeout)
        if json_mode is not None:
            mode_cfg = str(json_mode).lower()
        else:
            mode_cfg = (self.json_mode or "json_object").lower()
        if mode_cfg == "json_schema":
            modes = ["json_schema", "json_object", "none"]
        elif mode_cfg == "none":
            modes = ["none"]
        else:
            modes = ["json_object", "none"]
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        last_err: Exception | None = None
        for idx, mode in enumerate(modes):
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": int(max_tokens if max_tokens is not None else self.max_tokens),
            }
            rf = self._response_format(mode)
            if rf is not None:
                payload["response_format"] = rf
            try:
                with httpx.Client(timeout=call_timeout) as client:
                    resp = client.post(f"{self.base_url}/chat/completions",
                                        json=payload, headers=headers)
            except httpx.TimeoutException:
                raise LLMTimeoutError(
                    f"调用 LLM 超时（>{call_timeout}s，provider={self.provider}）") from None
            except httpx.HTTPError as exc:
                raise LLMError(f"无法连接 LLM 端点（provider={self.provider}）：{type(exc).__name__}") from None
            if resp.status_code == 200:
                self.stats["last_mode"] = mode
                try:
                    body = resp.json()
                except ValueError:
                    raise LLMError("LLM 响应不是 JSON") from None
                self._record_usage(body)
                return body
            body_text = ""
            try:
                body_text = resp.text[:300]
            except Exception:  # noqa: BLE001
                pass
            if resp.status_code in (400, 404, 422) and idx + 1 < len(modes) \
                    and any(k in body_text.lower() for k in
                            ("response_format", "json_object", "json_schema", "format", "not support")):
                self.stats["last_error"] = f"HTTP {resp.status_code} 不支持 response_format={mode}，尝试降级"
                last_err = LLMError(self.stats["last_error"])
                continue
            raise LLMError(f"LLM 返回 HTTP {resp.status_code}：{body_text[:160]}")
        raise last_err or LLMError("LLM 调用失败")

    def _record_usage(self, body: Any) -> None:
        """累计 token 用量（兼容 OpenAI 风格 usage 字段；缺失则不计）。"""
        if not isinstance(body, dict):
            return
        u = body.get("usage")
        if not isinstance(u, dict):
            return

        def _int(key: str) -> int:
            try:
                return max(0, int(u.get(key) or 0))
            except (TypeError, ValueError):
                return 0

        pt, ct = _int("prompt_tokens"), _int("completion_tokens")
        total = _int("total_tokens") or (pt + ct)
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += pt
        self.usage["completion_tokens"] += ct
        self.usage["total_tokens"] += total

    # ------------------------------------------------------------------ 通用问答
    def answer(self, question: str, *, snapshot: dict[str, Any] | None = None,
               data_used: list[str] | None = None,
               history: list[dict[str, str]] | None = None,
               now: datetime | None = None) -> str:
        """通用问答：返回纯文本回答（不可执行任何动作，仅信息与指引）。

        失败（超时/网络/空响应）抛 LLMError，由上层退回「仅受控指令」引导，不影响主链路。
        """
        from ai_agent.conversation.qa import build_qa_messages, sanitize_answer_text

        self.qa_stats["calls"] += 1
        t0 = time.monotonic()
        try:
            messages = build_qa_messages(
                question, snapshot=snapshot, data_used=data_used,
                history=history, now=now,
            )
            body = self._call(messages, json_mode="none", temperature=0.3,
                              max_tokens=config.QA_MAX_TOKENS)
            choices = body.get("choices") if isinstance(body, dict) else None
            if not choices:
                raise LLMError("LLM 响应缺少 choices")
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""
            text = sanitize_answer_text(str(content), config.QA_MAX_ANSWER_CHARS)
            if not text:
                fr = choices[0].get("finish_reason")
                raise LLMError(f"LLM 返回空回答（finish_reason={fr}）")
            self.qa_stats["ok"] += 1
            self.qa_stats["last_error"] = ""
            return text
        except LLMError as exc:
            self.qa_stats["failed"] += 1
            self.qa_stats["last_error"] = str(exc)[:300]
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常转为 LLMError 交给上层降级
            self.qa_stats["failed"] += 1
            self.qa_stats["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise LLMError(self.qa_stats["last_error"]) from None
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.qa_stats["last_latency_ms"] = ms
            self.latency_samples["qa"].append(ms)

    # ------------------------------------------------------------------ 操作结果摘要（F1 第二段）
    def summarize(self, facts: dict[str, Any], *, command_text: str = "",
                  now_ms: int | None = None) -> str:
        """把受控回执事实改写成 1~2 句摘要；只复述事实，不判定成败、不产生动作。

        失败（超时/空响应/未通过防幻觉校验）抛 LLMError 子类，由上层静默回退确定性模板。
        """
        from ai_agent.conversation.result_summary import build_summary_messages
        from shared.summary_guard import sanitize_summary_text, validate_summary

        s = config.resolve_summary_settings()
        self.summary_stats["calls"] += 1
        t0 = time.monotonic()
        try:
            messages = build_summary_messages(facts, command_text=command_text, now_ms=now_ms)
            body = self._call(
                messages, json_mode="none", temperature=0.2,
                max_tokens=int(s["max_tokens"]), timeout=float(s["timeout_sec"]),
            )
            choices = body.get("choices") if isinstance(body, dict) else None
            if not choices:
                raise LLMError("LLM 响应缺少 choices")
            msg = choices[0].get("message") or {}
            raw_text = str(msg.get("content") or "")
            text = sanitize_summary_text(raw_text)
            if not text:
                fr = choices[0].get("finish_reason")
                raise LLMError(f"LLM 返回空摘要（finish_reason={fr}）")
            ok, reason = validate_summary(text, facts, max_chars=int(s["max_chars"]))
            if not ok:
                self.summary_stats["rejected"] += 1
                self.summary_stats["last_error"] = f"摘要校验未通过: {reason}"[:300]
                raise SummaryRejected(self.summary_stats["last_error"])
            self.summary_stats["ok"] += 1
            self.summary_stats["last_error"] = ""
            return text
        except SummaryRejected:
            raise
        except LLMTimeoutError as exc:
            self.summary_stats["failed"] += 1
            self.summary_stats["timeout"] += 1
            self.summary_stats["last_error"] = str(exc)[:300]
            raise
        except LLMError as exc:
            self.summary_stats["failed"] += 1
            self.summary_stats["last_error"] = str(exc)[:300]
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常统一转为 LLMError 交给上层回退模板
            self.summary_stats["failed"] += 1
            self.summary_stats["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise LLMError(self.summary_stats["last_error"]) from None
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.summary_stats["last_latency_ms"] = ms
            self.latency_samples["summary"].append(ms)

    # ------------------------------------------------------------------ 查询一句话结论（F2 第二段）
    def summarize_query(self, facts: dict[str, Any], *, command_text: str = "",
                        now_ms: int | None = None) -> str:
        """把只读查询结果事实包改写为一句结论；只复述查询结果，绝不声称执行任何操作。

        失败（超时/空响应/未通过防幻觉校验）抛 LLMError 子类，由上层静默回退确定性模板。
        """
        from ai_agent.conversation.query_summary import build_query_summary_messages
        from shared.query_guard import sanitize_summary_text, validate_query_summary

        s = config.resolve_summary_settings()
        self.query_stats["calls"] += 1
        t0 = time.monotonic()
        try:
            messages = build_query_summary_messages(
                facts, command_text=command_text, now_ms=now_ms)
            body = self._call(
                messages, json_mode="none", temperature=0.2,
                max_tokens=int(s["max_tokens"]), timeout=float(s["timeout_sec"]),
            )
            choices = body.get("choices") if isinstance(body, dict) else None
            if not choices:
                raise LLMError("LLM 响应缺少 choices")
            msg = choices[0].get("message") or {}
            raw_text = str(msg.get("content") or "")
            text = sanitize_summary_text(raw_text)
            if not text:
                fr = choices[0].get("finish_reason")
                raise LLMError(f"LLM 返回空结论（finish_reason={fr}）")
            ok, reason = validate_query_summary(text, facts, max_chars=int(s["max_chars"]))
            if not ok:
                self.query_stats["rejected"] += 1
                self.query_stats["last_error"] = f"结论校验未通过: {reason}"[:300]
                raise SummaryRejected(self.query_stats["last_error"])
            self.query_stats["ok"] += 1
            self.query_stats["last_error"] = ""
            return text
        except SummaryRejected:
            raise
        except LLMTimeoutError as exc:
            self.query_stats["failed"] += 1
            self.query_stats["timeout"] += 1
            self.query_stats["last_error"] = str(exc)[:300]
            raise
        except LLMError as exc:
            self.query_stats["failed"] += 1
            self.query_stats["last_error"] = str(exc)[:300]
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常统一转为 LLMError 交给上层回退模板
            self.query_stats["failed"] += 1
            self.query_stats["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise LLMError(self.query_stats["last_error"]) from None
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.query_stats["last_latency_ms"] = ms
            self.latency_samples["query"].append(ms)

    # ------------------------------------------------------------------ 运营洞察润色（F3）
    def polish_insight(self, kind: str, facts: dict[str, Any], draft: str, *,
                       now_ms: int | None = None) -> str:
        """把系统确定性草稿润色为运营简报/复核建议；只复述事实并可给谨慎建议。

        失败（超时/空响应/未通过校验）抛 LLMError 子类，由上层静默回退确定性草稿。
        """
        from ai_agent.conversation.insights import build_insight_messages
        from shared.insights_guard import validate_insight_text
        from shared.summary_guard import sanitize_summary_text, summary_max_chars

        s = config.resolve_summary_settings()
        self.insight_stats["calls"] += 1
        t0 = time.monotonic()
        max_chars = max(200, int(summary_max_chars()))
        try:
            messages = build_insight_messages(kind, facts, draft, now_ms=now_ms)
            body = self._call(
                messages, json_mode="none", temperature=0.2,
                max_tokens=int(s["max_tokens"]), timeout=float(s["timeout_sec"]),
            )
            choices = body.get("choices") if isinstance(body, dict) else None
            if not choices:
                raise LLMError("LLM 响应缺少 choices")
            msg = choices[0].get("message") or {}
            raw_text = str(msg.get("content") or "")
            text = sanitize_summary_text(raw_text)
            if not text:
                fr = choices[0].get("finish_reason")
                raise LLMError(f"LLM 返回空润色结果（finish_reason={fr}）")
            ok, reason = validate_insight_text(text, facts, max_chars=max_chars)
            if not ok:
                self.insight_stats["rejected"] += 1
                self.insight_stats["last_error"] = f"洞察校验未通过: {reason}"[:300]
                raise SummaryRejected(self.insight_stats["last_error"])
            self.insight_stats["ok"] += 1
            self.insight_stats["last_error"] = ""
            return text
        except SummaryRejected:
            raise
        except LLMTimeoutError as exc:
            self.insight_stats["failed"] += 1
            self.insight_stats["timeout"] += 1
            self.insight_stats["last_error"] = str(exc)[:300]
            raise
        except LLMError as exc:
            self.insight_stats["failed"] += 1
            self.insight_stats["last_error"] = str(exc)[:300]
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常统一转为 LLMError 交给上层回退草稿
            self.insight_stats["failed"] += 1
            self.insight_stats["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise LLMError(self.insight_stats["last_error"]) from None
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.insight_stats["last_latency_ms"] = ms
            self.latency_samples["insight"].append(ms)

    # ------------------------------------------------------------------ 解析
    def _build_intent(self, raw: Any, text: str, now_ms: int, idx: int) -> IntentSpec | None:
        if not isinstance(raw, dict):
            return None
        tool = str(raw.get("tool") or "").strip()
        if tool not in ALLOWED_TOOLS:  # 二次白名单校验（高危/未知工具一律丢弃）
            return None
        clause_raw = raw.get("clause")
        clause = _clean(clause_raw, 512) if isinstance(clause_raw, str) and clause_raw.strip() else ""
        # clause 只接受原话中的连续片段，避免模型自造文本影响槽位抽取
        if not clause or clause not in text:
            clause = text
        flags = dict(_TOOL_FLAGS.get(tool, {}))
        raw_slots = raw.get("slots") if isinstance(raw.get("slots"), dict) else {}
        slots: dict[str, Any] = {
            "channel_numbers": _norm_int_list(raw_slots.get("channel_numbers")),
            "group_expr": "",
            "time_range": None,
            "has_explicit_time_range": False,
        }
        ids = _norm_int_list(raw_slots.get("channel_ids"))
        single = _norm_int_list(raw_slots.get("channel_id"))
        if not ids and single:
            ids = single
        if ids:
            slots["channel_ids"] = ids
            slots["channel_id"] = ids[0]
            if flags.get("needs_channels") and len(ids) == 1:
                slots["channel_numbers"] = ids
        tr = _norm_time_range(raw_slots.get("time_range"), now_ms)
        if tr:
            slots["time_range"] = tr
            slots["has_explicit_time_range"] = True

        if tool == "channel.rename":
            nm = raw_slots.get("new_name")
            nm = _clean(nm, 64).strip("\"'“”‘’") if isinstance(nm, (str, int, float)) else ""
            if nm:
                slots["new_name"] = nm
        elif tool == "record.set_policy":
            pt = raw_slots.get("policy_type") or raw_slots.get("policy")
            key = str(pt).strip().lower() if isinstance(pt, str) else str(pt).strip()
            pt_norm = _POLICY_FROM_SLOT.get(key, "") if pt is not None else ""
            slots["policy_type"] = pt_norm or _infer_policy(clause)
        elif tool == "event.set_rule":
            en = raw_slots.get("enabled")
            if isinstance(en, str):
                en = en.strip().lower() in ("true", "1", "yes", "on", "开启", "启用", "布防")
            elif not isinstance(en, bool):
                en = None
            slots["enabled"] = _infer_enabled(clause) if en is None else bool(en)
        elif tool == "preview.set_layout":
            lay = raw_slots.get("layout")
            lay_i: int | None = None
            if isinstance(lay, bool):
                lay_i = None
            elif isinstance(lay, (int, float)):
                lay_i = int(lay) if int(lay) in (1, 4, 9) else None
            elif isinstance(lay, str):
                lay_i = _LAYOUT_FROM_SLOT.get(lay.strip())
            slots["layout"] = lay_i or _infer_layout(clause, len(ids))
        elif tool == "channel.list":
            fg = raw_slots.get("filter_group")
            if isinstance(fg, str) and fg.strip():
                slots["filter_group"] = _clean(fg, 64)

        understood = _clean(raw.get("understood") or f"执行 {tool}", 200)
        return IntentSpec(
            tool=tool,
            rule_id=f"LLM-{idx + 1}",
            understood=understood,
            confidence=0.85,
            slots=slots,
            needs_channels=bool(flags.get("needs_channels", False)),
            needs_time=bool(flags.get("needs_time", False)),
            needs_explicit_time_range=bool(flags.get("needs_explicit_time_range", False)),
            allow_batch=bool(flags.get("allow_batch", False)),
            channel_param_key=str(flags.get("channel_param_key", "channel_id")),
            time_from_clause=clause,
        )

    def parse(self, text: str, *, now: datetime | None = None, catalog: Any = None,
              channel_refs: list[int] | None = None) -> ParseResult:
        self.stats["calls"] += 1
        t0 = time.monotonic()
        try:
            messages = self.build_messages(text, now=now, catalog=catalog,
                                           channel_refs=channel_refs)
            body = self._call(messages)
            choices = body.get("choices") if isinstance(body, dict) else None
            if not choices:
                raise LLMError("LLM 响应缺少 choices")
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""
            if not str(content).strip():
                fr = choices[0].get("finish_reason")
                raise LLMError(f"LLM 返回空内容（finish_reason={fr}）")
            data = _extract_json(str(content))
            if isinstance(data, list):
                data = {"intents": data}
            if not isinstance(data, dict):
                raise LLMError("LLM 输出顶层必须为对象")
            plan = IntentPlan.model_validate(data)
            dt = now or datetime.now().astimezone()
            if dt.tzinfo is None:
                dt = dt.astimezone()
            now_ms = int(dt.timestamp() * 1000)
            intents: list[IntentSpec] = []
            for raw in plan.intents[:5]:
                spec = self._build_intent(raw, text, now_ms, len(intents))
                if spec is not None:
                    intents.append(spec)
            self.stats["ok"] += 1
            self.stats["last_error"] = ""
            return ParseResult(intents=intents, parser_version=self.parser_version,
                               parser_kind="llm", raw_text=text)
        except LLMError as exc:
            self.stats["failed"] += 1
            self.stats["last_error"] = str(exc)[:300]
            raise
        except Exception as exc:  # noqa: BLE001 - 任何异常统一转为 LLMError 交给上层降级
            self.stats["failed"] += 1
            self.stats["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise LLMError(self.stats["last_error"]) from None
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.stats["last_latency_ms"] = ms
            self.latency_samples["intent"].append(ms)


def _p95(samples: list[int]) -> int:
    if not samples:
        return 0
    s = sorted(samples)
    idx = max(0, min(len(s) - 1, math.ceil(0.95 * len(s)) - 1))
    return int(s[idx])


def build_adapter(settings: dict[str, object] | None = None) -> LLMAdapter:
    """按环境配置（ai_agent.config.resolve_llm_settings）构造解析后端。

    - provider=none 或配置不完整 → NullAdapter（调用方回退规则解析）；
    - 任意 OpenAI 兼容 provider → OpenAICompatAdapter。
    """
    s = settings if settings is not None else config.resolve_llm_settings()
    if not s.get("configured") or s.get("provider") in (None, "", "none"):
        return NullAdapter()
    try:
        return OpenAICompatAdapter(
            provider=str(s["provider"]), base_url=str(s["base_url"]),
            model=str(s["model"]), api_key=str(s.get("api_key") or ""),
            timeout=float(s["timeout_sec"]), max_tokens=int(s["max_tokens"]),
            json_mode=str(s["json_mode"]),
        )
    except Exception:  # noqa: BLE001 - 配置异常绝不阻断服务，退化为规则解析
        return NullAdapter()
