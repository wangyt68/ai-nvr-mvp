"""风险三级护栏路由（静态元数据不可被 LLM 改写，FR-14/15/16/M2）。"""
from .router import RouteDecision, GuardrailRouter

__all__ = ["RouteDecision", "GuardrailRouter"]
