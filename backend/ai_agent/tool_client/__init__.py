"""受控工具客户端：ai_agent 唯一对外执行出口（绝不直连 DB/设备/媒体目录）。"""
from .client import ToolCallResult, ToolClient

__all__ = ["ToolCallResult", "ToolClient"]
