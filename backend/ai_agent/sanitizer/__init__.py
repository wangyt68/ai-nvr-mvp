"""输入隔离：trusted_instruction / untrusted_data 分离 + 注入特征检测（FR-13/M8）。"""
from .sanitizer import (
    TRUSTED_SYSTEM_INSTRUCTION, IsolatedInput, InjectionResult,
    isolate, detect_injection, sanitize_display_data,
)

__all__ = [
    "TRUSTED_SYSTEM_INSTRUCTION", "IsolatedInput", "InjectionResult",
    "isolate", "detect_injection", "sanitize_display_data",
]
