"""查询一句话结论（query_summary）的输出净化与防幻觉校验（nvr_api 与 ai_agent 共用）。

查询结果表格（query_result / query_results）是唯一事实源；query_summary 只是「口述层」：
  - 只复述查询结果中的计数 / 状态 / 容量 / 时段，绝不声称已执行任何操作；
  - validate_query_summary 做格式、越权动作词、数字一致性、离线/告警/空结果一致性、
    通道实体（「N 号通道」/「名称」）白名单校验，任一不通过即拒收（静默回退确定性模板）。
"""
from __future__ import annotations

import math
import re
from typing import Any

from shared import summary_guard as sg
from shared.summary_guard import sanitize_summary_text  # noqa: F401 - 供上层统一从本模块导入

# 查询结论提示语（模板结论不冒充 AI；仅 LLM 改写模式标注「AI 结论」）
QUERY_NOTICE_TEMPLATE = "系统根据查询结果汇总，以表格明细为准"
QUERY_NOTICE_LLM = "AI 结论，仅复述查询结果，以表格明细为准"

# 查询结论绝不能声称执行过任何操作（查询是只读的）
ACTION_CLAIM_WORDS = (
    "已改名", "改名为", "重命名", "已修改", "已设置", "已撤销", "已删除", "已关闭",
    "已开启", "已启用", "已停用", "已创建", "已新增", "已清空", "已重启",
    "操作成功", "执行成功", "已为你", "已帮你", "已经帮你", "已把", "已为你执行",
)
ALL_ONLINE_PHRASES = ("全部在线", "均在线", "都在线", "所有通道都在线", "所有通道在线",
                      "全部通道在线", "全部通道都在线", "全都在线", "全部正常")
_NEGATED_OFFLINE_RE = re.compile(r"(无|没有|零|0\s*路?|未发现|没有发现)\s*(任何)?\s*(通道)?\s*离线")
_WARNING_RE = re.compile(r"(无|没有|未见|没)\s*(容量)?\s*告警|无警告|没有警告|未告警|无容量警告")
_QUOTED_NAME_RE = re.compile(r"「([^」]{1,32})」")
_CHANNEL_NUM_RE = re.compile(r"(\d{1,4})\s*号通道")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _collect_numbers(obj: Any, out: set[float], *, depth: int = 0) -> None:
    """递归收集事实包中「允许出现」的数字（数值叶子 + 展示字符串里的数字）。"""
    if depth > 8:
        return
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        try:
            v = float(obj)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(v):
            return
        cands = {
            v, float(int(v)), float(math.floor(v)), float(math.ceil(v)),
            round(v, 1), round(v, 2),
        }
        # 十进制展示（如 190.5 / 952.6）
        for c in list(cands):
            try:
                cands.add(float(f"{c:.0f}"))
                cands.add(float(f"{c:.1f}"))
            except (TypeError, ValueError, OverflowError):
                continue
        out.update(cands)
        return
    if isinstance(obj, str):
        for m in _NUM_RE.findall(obj):
            try:
                out.add(float(m))
            except ValueError:
                continue
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("tool", "tool_label", "query_kind", "kind"):
                continue
            _collect_numbers(v, out, depth=depth + 1)
        return
    if isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numbers(v, out, depth=depth + 1)


def _number_allowed(tok: str, allowed: set[float]) -> bool:
    """数字 token 是否在允许集合内（整数严格相等；小数允许 0.1 舍入误差）。"""
    try:
        v = float(tok)
    except ValueError:
        return False
    if "." in tok:
        return any(abs(v - a) <= 0.051 for a in allowed)
    return any(abs(v - a) <= 0.001 for a in allowed)


def _allowed_names(facts: dict[str, Any]) -> set[str]:
    names = facts.get("names") if isinstance(facts.get("names"), list) else []
    return {str(x) for x in names if str(x or "").strip()}


def _allowed_channel_ids(facts: dict[str, Any]) -> set[int]:
    ids: set[int] = set()
    raw = facts.get("channel_ids")
    if isinstance(raw, list):
        for x in raw:
            try:
                ids.add(int(x))
            except (TypeError, ValueError):
                continue
    for m in _CHANNEL_NUM_RE.findall(" ".join(_allowed_names(facts))):
        ids.add(int(m))
    return ids


def validate_query_summary(text: str, facts: dict[str, Any], *,
                           max_chars: int | None = None) -> tuple[bool, str]:
    """校验查询一句话结论：返回 (ok, reason)；reason 仅用于内部统计，不向用户暴露。"""
    limit = sg.summary_max_chars() if max_chars is None else max_chars
    if not text or not text.strip():
        return False, "empty"
    if len(text) > limit:
        return False, "too_long"
    if "\n" in text or "\r" in text or "\t" in text:
        return False, "format"
    if sg._FORBIDDEN_FORMAT_RE.search(text) or sg._BULLET_RE.search(text):
        return False, "format"
    if sg._TOOL_NAME_RE.search(text) or any(w in text for w in sg._INTERNAL_WORDS):
        return False, "internal_identifier"
    if any(p in text for p in sg.FORBIDDEN_PHRASES):
        return False, "forbidden_action"
    if any(w in text for w in ACTION_CLAIM_WORDS):
        return False, "action_overclaim"

    f = facts if isinstance(facts, dict) else {}
    items = [x for x in (f.get("items") or []) if isinstance(x, dict)]

    # 1) 数字必须能在查询结果中找到（防编造数量 / 容量 / 时长）
    allowed: set[float] = set()
    _collect_numbers(f, allowed)
    for tok in _NUM_RE.findall(text):
        if not _number_allowed(tok, allowed):
            return False, "number_mismatch"

    for it in items:
        kind = str(it.get("query_kind") or "")
        total = _as_int(it.get("total", it.get("row_count", 0)))
        if kind == "channels":
            offline = _as_int(it.get("offline"))
            if total <= 0:
                if not any(w in text for w in ("没有", "暂无", "未配置", "无通道", "空", "0 路", "零")):
                    return False, "empty_contradiction"
            elif offline > 0:
                if any(p in text for p in ALL_ONLINE_PHRASES):
                    return False, "offline_contradiction"
                if "离线" not in text and "不在线" not in text:
                    return False, "offline_missing"
            else:
                cleaned = _NEGATED_OFFLINE_RE.sub("", text)
                if "离线" in cleaned or "不在线" in cleaned:
                    return False, "offline_contradiction"
            rec = it.get("recording")
            if isinstance(rec, (int, float)) and not isinstance(rec, bool):
                # 声称「正在录像」的必须确有录像中的通道
                if int(rec) == 0 and "正在录像" in text:
                    return False, "recording_contradiction"
        elif kind == "storage":
            has_rows = total > 0
            warn = str(it.get("warning") or "").strip()
            if has_rows:
                cleaned = _WARNING_RE.sub("", text)
                if warn:
                    if not any(w in cleaned for w in ("告警", "警告", "注意", "不足", "偏低", "紧张", "异常", "风险")):
                        return False, "warning_missing"
                else:
                    if "告警" in cleaned or "警告" in cleaned:
                        return False, "warning_contradiction"
        elif kind == "events":
            if total <= 0:
                if not any(w in text for w in ("没有", "无", "未查询到", "未发现", "0 条", "零")):
                    return False, "empty_contradiction"
            else:
                if not _NUM_RE.search(text) or not any(w in text for w in ("条", "起", "个")):
                    return False, "count_missing"
        elif kind == "records":
            if total <= 0:
                if not any(w in text for w in ("没有", "无", "未查询到", "未发现", "0 个", "零")):
                    return False, "empty_contradiction"
            else:
                if not _NUM_RE.search(text) or not any(w in text for w in ("个", "段", "条", "片段")):
                    return False, "count_missing"

    # 2) 名称实体约束：被「」引用的名称必须来自查询结果
    names = _allowed_names(f)
    for quoted in _QUOTED_NAME_RE.findall(text):
        if quoted not in names:
            return False, "name_mismatch"

    # 3) 通道号实体约束：「N 号通道」必须在查询结果涉及的通道内
    mentioned = {int(n) for n in _CHANNEL_NUM_RE.findall(text)}
    if mentioned and not mentioned.issubset(_allowed_channel_ids(f)):
        return False, "channel_mismatch"

    return True, ""


def _as_int(v: Any) -> int:
    try:
        return int(v) if not isinstance(v, bool) else int(v)
    except (TypeError, ValueError):
        return 0
