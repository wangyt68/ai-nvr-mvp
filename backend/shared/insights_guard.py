"""运营洞察文本（每日摘要 / 告警复核建议）的净化与防幻觉校验（nvr_api 与 ai_agent 共用）。

与 query_guard 的差异：
  - 允许「建议 / 建议核查 / 可考虑」等复核建议措辞（告警降噪场景）；
  - 仍然禁止声称已执行任何写操作（删除/修改/关闭/格式化等），禁止工具名/字段名/JSON/Markdown；
  - 文本中出现的每个数字必须能在事实包（facts）中找到，避免编造数量、比例与时长。
"""
from __future__ import annotations

import re
from typing import Any

from shared.query_guard import ACTION_CLAIM_WORDS, _collect_numbers
from shared.summary_guard import (
    FORBIDDEN_PHRASES, _BULLET_RE, _FORBIDDEN_FORMAT_RE, _INTERNAL_WORDS,
    _TOOL_NAME_RE, sanitize_summary_text,
)

INSIGHT_NOTICE_TEMPLATE = "系统根据通道/事件/存储数据汇总，以明细为准"
INSIGHT_NOTICE_LLM = "AI 润色，仅复述系统数据与建议，以明细为准"

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def validate_insight_text(text: str, facts: dict[str, Any], *,
                          max_chars: int = 240) -> tuple[bool, str]:
    """校验润色后的洞察文本；返回 (ok, reason)，reason 仅用于内部统计。"""
    if not text or not text.strip():
        return False, "empty"
    if len(text) > max(40, int(max_chars)):
        return False, "too_long"
    if "\n" in text or "\r" in text or "\t" in text:
        return False, "format"
    if _FORBIDDEN_FORMAT_RE.search(text) or _BULLET_RE.search(text):
        return False, "format"
    if _TOOL_NAME_RE.search(text) or any(w in text for w in _INTERNAL_WORDS):
        return False, "internal_identifier"
    if any(p in text for p in FORBIDDEN_PHRASES):
        return False, "forbidden_action"
    if any(w in text for w in ACTION_CLAIM_WORDS):
        return False, "action_overclaim"
    allowed: set[float] = set()
    _collect_numbers(facts if isinstance(facts, dict) else {}, allowed)
    for tok in _NUM_RE.findall(text):
        try:
            v = float(tok)
        except ValueError:
            continue
        if v not in allowed:
            # 允许常见的「0 / 1」等窗口/序号类小整数出现在事实里才放行；否则拒收
            return False, "number_mismatch"
    return True, "ok"
