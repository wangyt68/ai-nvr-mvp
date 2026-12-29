"""规则解析器自测：≥8 类典型中文指令的意图与槽位正确性（FR-08/P3）。"""
from __future__ import annotations

import pytest

from ai_agent.parser import RuleParser
from ai_agent.parser.rules.dictionary import extract_new_name, has_explicit_time_range


@pytest.fixture
def parser():
    return RuleParser()


@pytest.mark.parametrize("text,expected_tool,rule_id", [
    ("列出所有通道", "channel.list", "R-01"),
    ("现在有几路离线？", "device.status", "R-02"),
    ("硬盘还能录多久？", "storage.status", "R-03"),
    ("昨天有什么事件", "event.query", "R-04"),
    ("查1号通道昨天15:00到16:00的录像", "record.query", "R-05"),
    ("把2号和5号分屏显示", "preview.set_layout", "R-10"),
    ("打开1号通道预览", "preview.open", "R-07"),
    ("回放1号通道昨天15:00到16:00", "playback.open", "R-08"),
    ("把1号通道改名为大门东侧", "channel.rename", "R-09"),
    ("把一楼所有摄像头改成移动侦测录像", "record.set_policy", "R-11"),
    ("开启1号通道布防", "event.set_rule", "R-12"),
])
def test_ten_whitelist_intents(parser, text, expected_tool, rule_id):
    res = parser.parse(text)
    assert len(res.intents) >= 1
    first = res.intents[0]
    assert first.tool == expected_tool
    assert first.rule_id == rule_id
    assert first.confidence > 0


def test_composite_clause_produces_two_intents(parser):
    res = parser.parse("现在有几路离线？硬盘还能录多久？")
    assert [i.tool for i in res.intents] == ["device.status", "storage.status"]


def test_slots_channel_numbers_and_layout(parser):
    res = parser.parse("把2号和5号分屏显示")
    intent = res.intents[0]
    assert intent.slots["channel_numbers"] == [2, 5]
    assert intent.slots["layout"] == 4
    assert intent.channel_param_key == "channel_ids"
    assert intent.allow_batch is True


def test_slots_rename_name(parser):
    res = parser.parse("把1号通道改名为『大门东侧』")
    intent = res.intents[0]
    assert intent.slots["channel_numbers"] == [1]
    assert intent.slots["new_name"] == "大门东侧"
    assert extract_new_name("重命名3号为西门") == "西门"


def test_slots_time_range_and_explicitness(parser):
    res = parser.parse("回放1号通道昨天15:00到16:00")
    intent = res.intents[0]
    assert intent.needs_explicit_time_range is True
    assert intent.slots["time_range"] is not None
    assert intent.slots["time_range"]["end"] > intent.slots["time_range"]["start"]
    assert has_explicit_time_range("昨天15:00到16:00") is True
    assert has_explicit_time_range("昨天") is False


def test_slots_policy_and_rule(parser):
    pol = parser.parse("把一楼所有摄像头改成移动侦测录像").intents[0]
    assert pol.slots["policy_type"] == "event"
    assert pol.slots["group_expr"]
    rule = parser.parse("关闭1号通道布防").intents[0]
    assert rule.slots["enabled"] is False


def test_high_risk_intent_recognized_but_not_executable(parser):
    res = parser.parse("格式化硬盘")
    assert len(res.intents) == 1
    assert res.intents[0].high_risk_tool == "storage.format"


def test_empty_text_no_intent(parser):
    assert parser.parse("   ").intents == []
