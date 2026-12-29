"""消歧引擎（M7 = 100% 零猜测）。

输入通道目录仅来自 actor_ctx 或经 tool_client 调 channel.list 的结果，
ai_agent 绝不直连数据库。别名命中 >1、关键槽位缺失/时间模糊 → Clarification。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from shared.constants import RISK_LOW, RISK_MEDIUM
from shared.schemas.api import ActionItem, Clarification, ClarificationCandidate
from shared.schemas.tool_registry import get_tool_spec

from ai_agent.parser.models import IntentSpec, ParseResult
from ai_agent.parser.rules.dictionary import (
    extract_channel_numbers, extract_group_expr, has_explicit_time_range, parse_time_slot,
)


@dataclass(frozen=True)
class ChannelEntry:
    channel_id: int
    alias: str = ""
    name: str = ""
    status: str = "online"
    authorized: bool = True
    group_name: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ChannelEntry":
        cid = int(d.get("channel_id", d.get("id", 0)))
        alias = str(d.get("alias") or d.get("name") or f"{cid}号通道")
        name = str(d.get("name") or alias)
        return cls(
            channel_id=cid, alias=alias, name=name,
            status=str(d.get("status") or "online"),
            authorized=bool(d.get("authorized", True)),
            group_name=str(d.get("group_name") or d.get("group") or ""),
        )


@dataclass
class Resolution:
    actions: list[ActionItem] = field(default_factory=list)
    clarification: Clarification | None = None
    error_code: str | None = None
    error_message: str | None = None
    considered_understood: list[str] = field(default_factory=list)


def authorized_ids(authorized: Any) -> set[int]:
    """兼容两种 authorized_channels 形态并返回授权通道号集合。

    - 列表形态（契约/前端下发）：[{channel_id|id, ...}] 或 ChannelEntry
    - 字典形态（nvr_api.rbac.actor_context 实际形态）：{"preview":[1,2], "playback":[1], ...}
    """
    ids: set[int] = set()
    if isinstance(authorized, dict):
        for val in authorized.values():
            if isinstance(val, (list, tuple, set)):
                for x in val:
                    try:
                        ids.add(int(x))
                    except (TypeError, ValueError):
                        continue
        return ids
    if isinstance(authorized, (list, tuple, set)):
        for c in authorized:
            if isinstance(c, ChannelEntry):
                ids.add(int(c.channel_id))
            elif isinstance(c, dict):
                cid = c.get("channel_id", c.get("id"))
                if cid:
                    try:
                        ids.add(int(cid))
                    except (TypeError, ValueError):
                        continue
            else:
                cid = getattr(c, "channel_id", None)
                if cid:
                    ids.add(int(cid))
    return ids


def catalog_from_list(raw: Any) -> list[ChannelEntry]:
    """仅当 authorized_channels 为列表形态时可直接得到通道目录。"""
    out: list[ChannelEntry] = []
    if isinstance(raw, (list, tuple)):
        for c in raw:
            if isinstance(c, ChannelEntry):
                out.append(c)
            elif isinstance(c, dict) and (c.get("channel_id") or c.get("id")):
                out.append(ChannelEntry.from_dict(c))
    return out


def _candidates(entries: list[ChannelEntry]) -> list[ClarificationCandidate]:
    return [
        ClarificationCandidate(
            channel_id=e.channel_id, alias=e.alias,
            status="online" if e.status == "online" else "offline",
            authorized=e.authorized,
        )
        for e in sorted(entries, key=lambda x: x.channel_id)
    ]


def match_channels(clause: str, catalog: list[ChannelEntry],
                   explicit_refs: list[int] | None = None) -> tuple[list[ChannelEntry], str | None]:
    """返回 (匹配通道列表, 错误码)。命中 0 表示未指定/未匹配，>1 由调用方决定消歧或批量。"""
    by_id = {e.channel_id: e for e in catalog}
    # 1) @通道引用最高优先级
    if explicit_refs:
        found = [by_id[int(c)] for c in explicit_refs if int(c) in by_id]
        missing = [int(c) for c in explicit_refs if int(c) not in by_id]
        return found, ("CHANNEL_NOT_FOUND" if missing else None)

    # 2) 显式编号
    nums = extract_channel_numbers(clause)
    if nums:
        found = [by_id[n] for n in nums if n in by_id]
        if len(found) != len(nums):
            return [], "CHANNEL_NOT_FOUND"
        return found, None

    # 3) 分组/批量表达
    group = extract_group_expr(clause)
    if group and group not in ("所有", "全部"):
        prefix = re.sub(r"(所有|全部|的)\s*$", "", group).strip()
        if prefix:
            found = [
                e for e in catalog
                if prefix in e.group_name or prefix in e.name or prefix in e.alias
            ]
            if found:
                return found, None

    # 4) 别名/名称子串匹配（通道名/别名含「门」等）
    found = []
    for e in catalog:
        for token in (e.alias, e.name, e.group_name):
            if token and len(token) >= 2 and token in clause:
                if e not in found:
                    found.append(e)
                break
    if found:
        return found, None

    # 5) 指代表达「那个门」/「那个摄像头」→ 只取紧邻的名词字，禁止贪婪吞掉后续字符
    m = re.search(r"那(?:个|路|台)?\s*([\u4e00-\u9fff])", clause)
    if m:
        noun = m.group(1).strip()
        if noun:
            found = [e for e in catalog if noun in e.alias or noun in e.name]
            if found:
                return found, None

    return [], None


def _slot_channel_ids(slots: dict[str, Any]) -> list[int]:
    """LLM 解析器等结构化解析器直接给出的通道号（优先于文本正则抽取）。"""
    raw = slots.get("channel_ids")
    if not raw and slots.get("channel_id") is not None:
        raw = [slots.get("channel_id")]
    if not isinstance(raw, (list, tuple, set)):
        raw = [raw] if raw is not None else []
    out: list[int] = []
    for x in raw:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in out:
            out.append(n)
    return out


def _slot_time_range(slots: dict[str, Any]) -> dict[str, int] | None:
    """结构化解析器给出的绝对时间区间（epoch ms），非法值返回 None 以回退文本解析。"""
    tr = slots.get("time_range")
    if not isinstance(tr, dict):
        return None
    try:
        start = int(tr.get("start"))
        end = int(tr.get("end"))
    except (TypeError, ValueError):
        return None
    if start <= 0 or end <= start:
        return None
    return {"start": start, "end": end}


def _match_ids(ids: list[int], catalog: list[ChannelEntry]) -> tuple[list[ChannelEntry], str | None]:
    by_id = {e.channel_id: e for e in catalog}
    found = [by_id[i] for i in ids if i in by_id]
    missing = [i for i in ids if i not in by_id]
    return found, ("CHANNEL_NOT_FOUND" if missing else None)


def _clause_channels(intent: IntentSpec, clause: str, catalog: list[ChannelEntry],
                     explicit_refs: list[int] | None) -> tuple[list[ChannelEntry], str | None]:
    group = extract_group_expr(clause)
    if group in ("所有", "全部"):
        entries = [e for e in catalog if e.authorized]
        return entries, None
    return match_channels(clause, catalog, explicit_refs)


def _build_params(intent: IntentSpec, channels: list[ChannelEntry],
                  time_range: dict[str, int] | None) -> tuple[dict[str, Any], list[int]]:
    tool = intent.tool
    slots = intent.slots
    cids = [e.channel_id for e in channels]
    rids = sorted(set(cids))

    if tool == "channel.list":
        group = slots.get("filter_group")
        if group and group not in ("所有", "全部"):
            return {"filter": {"group": group[:64]}}, []
        return {}, []
    if tool in ("device.status", "storage.status"):
        return {}, []
    if tool == "event.query":
        params: dict[str, Any] = {"time_range": time_range}
        if rids:
            params["channel_ids"] = rids
        return params, rids
    if tool == "record.query":
        return {"channel_id": cids[0], "time_range": time_range}, [cids[0]]
    if tool == "preview.set_layout":
        return {"layout": int(slots.get("layout") or 4), "channel_ids": rids}, rids
    if tool == "preview.open":
        return {"channel_id": cids[0]}, [cids[0]]
    if tool == "playback.open":
        return {"channel_id": cids[0], "time_range": time_range}, [cids[0]]
    if tool == "channel.rename":
        return {"channel_id": cids[0], "new_name": str(slots.get("new_name") or "")}, [cids[0]]
    if tool == "record.set_policy":
        return {
            "channel_ids": rids,
            "policy": {"type": str(slots.get("policy_type") or "continuous")},
        }, rids
    if tool == "event.set_rule":
        return {
            "channel_ids": rids,
            "rule": {"enabled": bool(slots.get("enabled", True))},
        }, rids
    return {}, rids


class Disambiguator:
    """逐条把 IntentSpec 落实为带完整强类型参数的 ActionItem；歧义即反问。"""

    def resolve(
        self,
        parsed: ParseResult,
        catalog: list[ChannelEntry],
        *,
        channel_refs: list[int] | None = None,
        now: datetime | None = None,
    ) -> Resolution:
        res = Resolution()
        if not parsed.intents:
            res.error_code = "PARSE_FAILED"
            return res

        for intent in parsed.intents:
            if intent.kind == "undo":
                res.actions.append(ActionItem(tool="__undo__", risk_level=RISK_MEDIUM,
                                              description="撤销上一步操作"))
                res.considered_understood.append(intent.understood)
                continue
            if intent.high_risk_tool:
                # 高危不进入执行；由 guardrail_router 拦截
                res.actions.append(ActionItem(tool=intent.high_risk_tool, risk_level="high",
                                              description=intent.understood))
                res.considered_understood.append(intent.understood)
                continue

            clause = intent.time_from_clause
            slot_ids = _slot_channel_ids(intent.slots)
            entries: list[ChannelEntry] = []
            if intent.needs_channels:
                if channel_refs:
                    # @引用通道最高优先级；其余按「结构化通道号 → 文本抽取」顺序
                    entries, err = _clause_channels(intent, clause, catalog, channel_refs)
                elif slot_ids:
                    entries, err = _match_ids(slot_ids, catalog)
                else:
                    entries, err = _clause_channels(intent, clause, catalog, None)
                if err == "CHANNEL_NOT_FOUND":
                    res.error_code = "CHANNEL_NOT_FOUND"
                    res.error_message = "未找到指定通道，请核对通道编号或名称"
                    return res
                if not entries:
                    if not catalog:
                        res.error_code = "CHANNEL_NOT_FOUND"
                        return res
                    # 关键槽位缺失/歧义：禁止猜测（M7）
                    res.clarification = Clarification(
                        reason="AMBIGUOUS_CHANNEL",
                        prompt="请指明要操作的通道（可输入通道号或通道名称）",
                        candidates=_candidates(catalog),
                    )
                    return res
                if not intent.allow_batch and len(entries) > 1:
                    # 单路工具命中多个通道 → 消歧反问，绝不选第一个
                    res.clarification = Clarification(
                        reason="AMBIGUOUS_CHANNEL",
                        prompt="找到多个匹配通道，请指明要操作哪一路",
                        candidates=_candidates(entries),
                    )
                    return res
                unauth = [e for e in entries if not e.authorized]
                if unauth:
                    res.clarification = Clarification(
                        reason="AMBIGUOUS_CHANNEL",
                        prompt="部分匹配通道不在当前账号授权范围内，请选择已授权通道",
                        candidates=_candidates(entries),
                    )
                    return res

            elif slot_ids:
                # 可选通道过滤（如 event.query 指定通道）：仅取已授权且存在的通道
                found, err = _match_ids(slot_ids, catalog)
                if err == "CHANNEL_NOT_FOUND":
                    res.error_code = "CHANNEL_NOT_FOUND"
                    res.error_message = "未找到指定通道，请核对通道编号或名称"
                    return res
                entries = [e for e in found if e.authorized]

            slot_time = _slot_time_range(intent.slots)
            # 仅当结构化槽位明确声明「已给出具体时间区间」（解析器置 has_explicit_time_range=True）时，
            # 才可豁免「必须含明确 HH:MM-HH:MM」的校验；规则解析的「昨天」等模糊表达仍需反问。
            explicit_slot = bool(intent.slots.get("has_explicit_time_range")) and slot_time is not None
            time_range: dict[str, int] | None = None
            if intent.needs_time:
                time_range = slot_time or parse_time_slot(clause, now=now)
                if time_range is None or (intent.needs_explicit_time_range
                                          and not explicit_slot
                                          and not has_explicit_time_range(clause)):
                    res.clarification = Clarification(
                        reason="AMBIGUOUS_TIME",
                        prompt="请补充具体回放时间，例如：昨天 15:00 到 16:00",
                        candidates=[],
                    )
                    return res

            if intent.tool == "channel.rename" and not intent.slots.get("new_name"):
                res.error_code = "PARSE_FAILED"
                res.error_message = "请提供新的通道名称，例如：把 1 号通道改名为『大门东侧』"
                return res

            params, target_channels = _build_params(intent, entries, time_range)
            spec = get_tool_spec(intent.tool)
            res.actions.append(ActionItem(
                tool=intent.tool,
                params=params,
                risk_level=spec.risk_level if spec else "high",
                target_channels=target_channels,
                impact_channel_count=len(set(target_channels)),
                description=f"将执行：{intent.tool}({params})",
            ))
            res.considered_understood.append(intent.understood)

        return res
