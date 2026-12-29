"""规则模板 + 槽位解析（确定性、可解释、可绕过端侧 LLM，P3 首选）。"""
from .dictionary import (
    CHANNEL_NUM_RE, GROUP_ALL_RE, extract_channel_numbers, extract_group_expr,
    parse_time_slot, extract_new_name,
)
from .engine import RuleParser

__all__ = [
    "CHANNEL_NUM_RE", "GROUP_ALL_RE", "extract_channel_numbers",
    "extract_group_expr", "parse_time_slot", "extract_new_name", "RuleParser",
]
