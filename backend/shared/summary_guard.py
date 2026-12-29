"""操作结果摘要（result_summary）的输出净化与防幻觉校验（nvr_api 与 ai_agent 共用）。

回执（receipts / status / code）是唯一事实源；摘要只是回执的「口述层」：
  - sanitize_summary_text：摘要文本进入系统前的净化（去控制字符、单段化、压缩空白）；
  - validate_summary：基于事实包做长度 / 格式 / 状态一致性 / 撤销能力 / 实体词表校验，
    任一不通过即拒收（上层静默回退确定性模板，不向用户报错、不重试）；
  - summary_enabled / summary_max_chars：从环境变量读取总开关与长度上限。
"""
from __future__ import annotations

import os
import re
from typing import Any

# 摘要区提示语（模板摘要不冒充 AI；仅 LLM 改写模式标注「AI 摘要」）
SUMMARY_NOTICE_TEMPLATE = "系统根据执行回执生成，以回执明细为准"
SUMMARY_NOTICE_LLM = "AI 摘要，仅复述执行回执，以回执明细为准"

# 与回执状态矛盾的词表（第一版从严：出现即拒收）
FAIL_WORDS = ("失败", "未成功", "未执行", "没有执行", "没能", "出错", "无法", "被拒绝", "拒绝执行")
ALL_SUCCESS_WORDS = ("全部成功", "均已成功", "已全部完成", "全部完成", "全部执行成功")
PARTIAL_REQUIRED = ("未执行", "未处理", "没有继续", "其余", "未进行", "没有执行", "已停止")
UNDO_WORDS = ("可以撤销", "可随时撤销", "可撤销", "随时撤销", "可以随时撤销", "撤销上一步")
# 安防场景高危动作：摘要绝不能凭空声称发生（注入/幻觉兜底）
FORBIDDEN_PHRASES = (
    "已删除", "删除全部", "全部删除", "已格式化", "格式化完成", "已恢复出厂", "恢复出厂设置完成",
    "已修改密码", "密码已修改", "已清空", "已关闭全部录像", "关闭了全部录像", "已重启设备",
)
# 撤销失败时，摘要必须体现「未成功」语义（避免把失败写成成功）
UNDO_FAIL_REQUIRED = ("没有成功", "未成功", "失败", "无法", "不可撤销", "不能撤销", "未能")

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS_RE = re.compile(r"[ \t\u3000]+")
_FORBIDDEN_FORMAT_RE = re.compile(r"```|<[a-zA-Z/][^>]*>|https?://|www\.|\||\*\*|__")
_BULLET_RE = re.compile(r"(^|\s)[-*•·]\s|^\d+[.、)]\s")
# 内部标识：工具名（channel.rename）、request_id、字段名等
_TOOL_NAME_RE = re.compile(r"\b[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\b", re.I)
_INTERNAL_WORDS = ("request_id", "action_index", "snapshot", "receipts", "parsed_intent",
                   "result_summary", "json", "JSON")
_CHANNEL_NUM_RE = re.compile(r"(\d{1,4})\s*号通道")


def summary_enabled() -> bool:
    """总开关（NVR_SUMMARY_ENABLED，默认开启；0/false/off 时不输出任何摘要）。"""
    return (os.environ.get("NVR_SUMMARY_ENABLED", "1").strip().lower()
            not in ("0", "false", "off", "no"))


def summary_max_chars() -> int:
    """摘要长度上限（NVR_SUMMARY_MAX_CHARS，默认 160 字符 ≈ 2 句）。"""
    try:
        return max(40, min(int(os.environ.get("NVR_SUMMARY_MAX_CHARS", "160") or 160), 400))
    except (TypeError, ValueError):
        return 160


def sanitize_summary_text(text: Any) -> str:
    """净化摘要文本：去控制字符、单段化（换行合并为空格）、压缩空白、去首尾包裹引号。

    不做截断：超长由 validate_summary 拒收（避免截断丢掉「未执行」等必要语义）。
    """
    s = _CTRL_RE.sub("", str(text or ""))
    s = s.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    s = _WS_RE.sub(" ", s).strip()
    if len(s) >= 2 and s[0] in "\"'" and s[-1] == s[0]:
        s = s[1:-1].strip()
    return s


def _allowed_channel_numbers(facts: dict[str, Any]) -> set[int]:
    allowed: set[int] = set()
    raw_ids = facts.get("channel_ids")
    if isinstance(raw_ids, list):
        for x in raw_ids:
            try:
                allowed.add(int(x))
            except (TypeError, ValueError):
                continue
    for a in facts.get("actions") if isinstance(facts.get("actions"), list) else []:
        if not isinstance(a, dict):
            continue
        pd = a.get("params_display") if isinstance(a.get("params_display"), dict) else {}
        texts: list[Any] = []
        for k in ("channel", "new_name", "channels"):
            v = pd.get(k)
            if isinstance(v, str):
                texts.append(v)
            elif isinstance(v, list):
                texts.extend(v)
        for t in texts:
            for m in _CHANNEL_NUM_RE.findall(str(t)):
                allowed.add(int(m))
    restored = facts.get("restored_channels")
    if isinstance(restored, list):
        for t in restored:
            for m in _CHANNEL_NUM_RE.findall(str(t)):
                allowed.add(int(m))
    return allowed


def validate_summary(text: str, facts: dict[str, Any], *,
                     max_chars: int | None = None) -> tuple[bool, str]:
    """校验摘要是否可直接展示：返回 (ok, reason)；reason 仅用于内部统计，不向用户暴露。"""
    limit = summary_max_chars() if max_chars is None else max_chars
    if not text or not text.strip():
        return False, "empty"
    if len(text) > limit:
        return False, "too_long"
    if "\n" in text or "\r" in text or "\t" in text:
        return False, "format"
    if _FORBIDDEN_FORMAT_RE.search(text) or _BULLET_RE.search(text):
        return False, "format"
    if _TOOL_NAME_RE.search(text) or any(w in text for w in _INTERNAL_WORDS):
        return False, "internal_identifier"
    if any(p in text for p in FORBIDDEN_PHRASES):
        return False, "forbidden_action"

    f = facts if isinstance(facts, dict) else {}
    kind = str(f.get("kind") or "")
    status = str(f.get("status") or "").upper()
    actions = [a for a in (f.get("actions") or []) if isinstance(a, dict)]
    results = [str(a.get("result") or "") for a in actions]
    has_failure = any(r in ("failed", "rejected") for r in results)
    has_not_executed = "not_executed" in results
    n_ok = sum(1 for r in results if r == "success")
    all_ok = bool(results) and n_ok == len(results) and not has_failure and not has_not_executed

    # 1) 过度声称「全部成功」
    if any(w in text for w in ALL_SUCCESS_WORDS) and not all_ok:
        return False, "all_success_overclaim"

    # 2) 状态一致性
    if kind == "undo_result":
        if status == "UNDONE":
            if any(w in text for w in FAIL_WORDS):
                return False, "status_contradiction"
        elif not any(w in text for w in UNDO_FAIL_REQUIRED):
            return False, "status_contradiction"
    elif kind == "confirm_pending":
        if any(w in text for w in ALL_SUCCESS_WORDS):
            return False, "status_contradiction"
    elif status == "SUCCEEDED":
        if any(w in text for w in FAIL_WORDS):
            return False, "status_contradiction"
    else:
        # PARTIAL_SUCCESS / REJECTED / 其他非成功态
        if status == "REJECTED" or (has_failure and n_ok == 0):
            if not any(w in text for w in (*FAIL_WORDS, "取消")):
                return False, "status_contradiction"
        elif has_failure and n_ok > 0:
            # 部分成功：必须体现失败（否则等于把部分失败说成全成功）
            if not any(w in text for w in FAIL_WORDS):
                return False, "status_contradiction"

    # 3) 存在 not_executed：必须说明「其余未执行」
    if has_not_executed and not any(w in text for w in PARTIAL_REQUIRED):
        return False, "not_executed_missing"

    # 4) 不可撤销时不得说「可以撤销」
    if not f.get("undo_available") and any(w in text for w in UNDO_WORDS):
        return False, "undo_contradiction"

    # 5) 通道实体约束：提到的「N 号通道」必须来自事实包
    mentioned = {int(n) for n in _CHANNEL_NUM_RE.findall(text)}
    if mentioned and not mentioned.issubset(_allowed_channel_numbers(f)):
        return False, "channel_mismatch"

    return True, ""
