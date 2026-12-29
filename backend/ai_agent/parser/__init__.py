"""意图与槽位解析：规则模板+槽位解析（P3 首选）+ 可插拔 LLMAdapter。"""
from .models import IntentSpec, ParseResult
from .rules.engine import RuleParser

__all__ = ["IntentSpec", "ParseResult", "RuleParser"]
