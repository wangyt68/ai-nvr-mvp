"""★ P3 首选：规则模板 + 槽位解析引擎（确定性、可解释、零外部依赖）。

覆盖 11 白名单工具对应的中文意图 + 5 高危意图识别（仅拦截，不暴露）+ 撤销意图。
所有输出为结构化 IntentSpec，不含自由文本凭据；风险等级由 guardrail_router 查静态 TOOL_REGISTRY。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ai_agent.config import PARSER_VERSION
from ai_agent.parser.models import IntentSpec, ParseResult
from ai_agent.parser.rules.dictionary import (
    extract_channel_numbers, extract_group_expr, extract_new_name,
    has_explicit_time_range, parse_time_slot,
)

# 高危意图特征（防御纵深；sanitizer 已拦明确注入，此处兜底口语化表达）
_HIGH_RISK_RULES: tuple[tuple[str, str, str], ...] = (
    ("R-H1", "storage.format", r"(格式化|格了|清空|抹掉)(硬盘|磁盘|分区|盘)"),
    ("R-H2", "record.delete", r"(删除|清空|删掉|清除)(全部|所有|一切)?(录像|视频|历史录像)"),
    ("R-H3", "record.set_all_off", r"(关闭|停止|关掉)(全部|所有|所有通道)?录像"),
    ("R-H4", "system.factory_reset", r"(恢复出厂|重置系统|还原出厂)"),
    ("R-H5", "auth.change_password", r"(修改|更改|重置).{0,4}密码"),
)


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    tool: str
    pattern: str
    builder: Callable[[re.Match, str], IntentSpec]


def _slots(clause: str, **extra) -> dict:
    s: dict = {
        "channel_numbers": extract_channel_numbers(clause),
        "group_expr": extract_group_expr(clause),
        "time_range": parse_time_slot(clause),
        "has_explicit_time_range": has_explicit_time_range(clause),
    }
    s.update(extra)
    return s


def _spec(rule_id: str, tool: str, understood: str, clause: str, *,
          needs_channels: bool = False, needs_time: bool = False,
          needs_explicit_time_range: bool = False, allow_batch: bool = False,
          channel_param_key: str = "channel_id", confidence: float = 0.95,
          extra_slots: dict | None = None) -> IntentSpec:
    return IntentSpec(
        tool=tool, rule_id=rule_id, understood=understood, confidence=confidence,
        slots=_slots(clause, **(extra_slots or {})),
        needs_channels=needs_channels, needs_time=needs_time,
        needs_explicit_time_range=needs_explicit_time_range,
        allow_batch=allow_batch, channel_param_key=channel_param_key,
        time_from_clause=clause,
    )


def _policy_type(clause: str) -> str:
    if any(w in clause for w in ("关闭", "停止", "关掉", "停用")):
        return "off"
    if any(w in clause for w in ("移动侦测", "事件触发", "侦测录像")):
        return "event"
    if any(w in clause for w in ("定时", "计划", "按计划", "时段")):
        return "scheduled"
    return "continuous"


def _layout(clause: str, n_channels: int) -> int:
    if any(w in clause for w in ("九宫格", "9分屏", "9 分屏", "9路")):
        return 9
    if any(w in clause for w in ("单屏", "一分屏", "1分屏", "全屏")):
        return 1
    if any(w in clause for w in ("四宫格", "四分屏", "4分屏")) or n_channels > 1:
        return 4
    return 1


def _build_rules() -> tuple[_Rule, ...]:
    def b(rid, tool, text, **kw):
        return lambda m, clause: _spec(rid, tool, text, clause, **kw)

    return (
        # 撤销上一步（受控网关动作，非白名单工具）
        _Rule("R-U1", "__undo__", r"撤销(上一步|刚才|上一次)|undo",
              lambda m, c: IntentSpec(
                  tool="__undo__", rule_id="R-U1", understood="撤销上一步中风险配置操作",
                  kind="undo", time_from_clause=c,
              )),
        # 查询
        _Rule("R-02", "device.status",
              r"(几路离线|离线.{0,4}几|在线状态|设备状态|哪些.{0,4}离线|有没有离线|在线.{0,3}几路|设备在线)",
              b("R-02", "device.status", "查询设备在线/离线状态")),
        _Rule("R-03", "storage.status",
              r"(硬盘|磁盘|存储).{0,8}(还能|录多久|容量|空间|剩余|状态)|剩余可录|还能录多久",
              b("R-03", "storage.status", "查询存储容量与剩余可录时长")),
        # 预览 / 回放 / 录像查询（回放动词优先于录像查询）
        _Rule("R-10", "preview.set_layout",
              r"(分屏|九宫格|四宫格|布局|多画面|画面组合)",
              lambda m, c: _spec(
                  "R-10", "preview.set_layout", "设置预览分屏布局", c,
                  needs_channels=True, allow_batch=True, channel_param_key="channel_ids",
                  extra_slots={"layout": _layout(c, len(extract_channel_numbers(c)))},
              )),
        _Rule("R-08", "playback.open",
              r"(回放|回看|播放).{0,12}(录像|通道|画面)|回放\s*\d+\s*号",
              b("R-08", "playback.open", "打开录像回放",
                needs_channels=True, needs_time=True, needs_explicit_time_range=True)),
        _Rule("R-07", "preview.open",
              r"(打开|开启|看|显示|预览).{0,10}(预览|实时画面|画面|监控)|预览\s*\d+\s*号",
              b("R-07", "preview.open", "打开单路实时预览", needs_channels=True)),
        _Rule("R-05", "record.query",
              r"(查询|查|看|调取|列出|下载).{0,12}(录像|录制|片段)|(录像|片段).{0,6}(列表|记录|区间)|.{0,6}的录像",
              b("R-05", "record.query", "查询录像片段",
                needs_channels=True, needs_time=True, needs_explicit_time_range=True)),
        _Rule("R-04", "event.query",
              r"(查询|查|看|列出|最近|昨天|今天|有什么|统计).{0,10}(事件|告警|报警)"
              r"|(事件|告警|报警).{0,6}(列表|记录|情况)|移动侦测事件",
              b("R-04", "event.query", "按时间与通道查询事件", needs_time=True)),
        # 中风险配置
        _Rule("R-09", "channel.rename",
              r"(改名|改个名|改下名|换个名|重命名|命名为|名称改为|改名为|改成.{0,6}名)",
              lambda m, c: _spec(
                  "R-09", "channel.rename", "重命名通道", c,
                  needs_channels=True,
                  extra_slots={"new_name": extract_new_name(c)},
              )),
        _Rule("R-11", "record.set_policy",
              r"(录像策略|录像计划|录像模式|改成.{0,8}录像|设为.{0,8}录像|"
              r"(开启|打开|关闭|停止).{0,8}录像|移动侦测录像|全天录像|定时录像|持续录像)",
              lambda m, c: _spec(
                  "R-11", "record.set_policy", "设置录像策略", c,
                  needs_channels=True, allow_batch=True, channel_param_key="channel_ids",
                  extra_slots={"policy_type": _policy_type(c)},
              )),
        _Rule("R-12", "event.set_rule",
              r"(布防|撤防|报警规则|事件规则|侦测规则|(开启|关闭).{0,8}(移动侦测|侦测|告警))",
              lambda m, c: _spec(
                  "R-12", "event.set_rule", "设置布防规则", c,
                  needs_channels=True, allow_batch=True, channel_param_key="channel_ids",
                  extra_slots={"enabled": not any(w in c for w in ("关闭", "撤防", "停用", "禁用"))},
              )),
        # 通道列表放最后：避免「所有摄像头改成移动侦测录像」被误判为纯查询
        _Rule("R-01", "channel.list",
              r"(?!.*(改名|改成|设为|设置|开启|关闭|布防|分屏|回放|预览|录像|事件))"
              r"(通道列表|列出.{0,4}通道|有哪些.{0,4}(通道|摄像头)|所有.{0,4}(通道|摄像头)"
              r"|查看.{0,4}通道|通道清单|摄像头列表|设备列表)",
              lambda m, c: _spec("R-01", "channel.list", "查询通道列表", c,
                                 extra_slots={"filter_group": extract_group_expr(c)})),
    )


RULES = _build_rules()

# 高优先级先匹配：中风险配置里的「关闭X号通道录像」不能误判为 R-H3「关闭全部录像」
# 高危规则仅在没有匹配任何白名单规则时才生效，且需 sanitizer 已放行
_CLAUSE_SPLIT_RE = re.compile(r"[？?！!；;\n]+")


class RuleParser:
    """规则模板 + 槽位解析；默认 provider=none 时使用，零外部模型依赖。"""

    def __init__(self, parser_version: str = PARSER_VERSION):
        self.parser_version = parser_version

    def parse(self, text: str, *, now: datetime | None = None) -> ParseResult:
        raw = (text or "").strip()
        result = ParseResult(parser_version=self.parser_version, parser_kind="rules", raw_text=raw)
        if not raw:
            return result
        for clause in _CLAUSE_SPLIT_RE.split(raw):
            c = clause.strip()
            if not c:
                continue
            intent = self._parse_clause(c, now=now)
            if intent:
                result.intents.append(intent)
        return result

    def _parse_clause(self, clause: str, *, now: datetime | None) -> IntentSpec | None:
        # 1) 白名单工具规则（确定性优先）
        for rule in RULES:
            m = re.search(rule.pattern, clause)
            if m is not None:
                return rule.builder(m, clause)
        # 2) 高危意图识别（不向 AI 暴露，仅用于护栏拦截并记审计）
        for rid, tool, pattern in _HIGH_RISK_RULES:
            if re.search(pattern, clause):
                return IntentSpec(
                    tool=tool, high_risk_tool=tool, rule_id=rid,
                    understood=f"识别到高危操作意图：{tool}",
                    confidence=0.9, time_from_clause=clause,
                )
        return None
