"""Pydantic 契约模型与 TOOL_REGISTRY 唯一真源。"""
from shared.schemas.api import *  # noqa: F401,F403
from shared.schemas.tool_registry import (  # noqa: F401
    TOOL_REGISTRY, ToolSpec, get_tool_spec, validate_params, tool_schemas_for_ai,
    sanitize_name, StrictModel,
)
