"""只读 MCP 工具面（JSON-RPC 2.0 over HTTP）。

设计约束：
  - 只暴露 5 个只读查询工具（channel.list / device.status / storage.status / event.query / record.query）；
    任何写工具（改名、录像策略、布防规则）与高危工具都不会出现在 tools/list，也无法经 tools/call 调用；
  - 复用 nvr_api 的 JWT 身份 + Tool Gateway 最终裁决（RBAC 通道范围、参数强校验），每次调用写审计（mcp.<tool>）；
  - 无状态、无会话协商：支持 initialize / notifications/initialized / ping / tools/list / tools/call。
"""
from __future__ import annotations

from typing import Any

from shared.schemas.tool_registry import tool_schemas_for_ai

READ_ONLY_TOOLS: tuple[str, ...] = (
    "channel.list", "device.status", "storage.status", "event.query", "record.query",
)
SERVER_INFO = {"name": "ai-nvr-readonly", "version": "0.1.0"}
DEFAULT_PROTOCOL_VERSION = "2025-06-18"


def jsonrpc_result(rid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def jsonrpc_error(rid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def tool_descriptors() -> list[dict[str, Any]]:
    """MCP tools/list：仅只读查询工具，schema 复用 TOOL_REGISTRY 的强类型参数模型。"""
    by_name = {s["tool"]: s for s in tool_schemas_for_ai()}
    out: list[dict[str, Any]] = []
    for name in READ_ONLY_TOOLS:
        s = by_name.get(name)
        if not s:
            continue
        out.append({
            "name": name,
            "description": f"{s.get('description') or name}（只读；每次调用记入审计）",
            "inputSchema": s.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def initialize_result(requested_version: Any) -> dict[str, Any]:
    ver = str(requested_version or "").strip() or DEFAULT_PROTOCOL_VERSION
    return {
        "protocolVersion": ver,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": SERVER_INFO,
        "instructions": "只读查询工具面：可查询通道、设备状态、存储、事件与录像片段；不提供任何写操作。",
    }


def tools_call_result(payload: Any, *, ok: bool, code: str = "", message: str = "") -> dict[str, Any]:
    """把工具结果封装为 MCP tools/call 结果（错误也放 result.isError，符合 MCP 约定）。"""
    if ok:
        return {
            "content": [{"type": "text", "text": _dumps(payload)}],
            "structuredContent": payload if isinstance(payload, dict) else {"data": payload},
            "isError": False,
        }
    err_obj: dict[str, Any] = {"code": code or "ERROR", "message": message or "查询失败"}
    return {
        "content": [{"type": "text", "text": _dumps(err_obj)}],
        "isError": True,
    }


def _dumps(v: Any) -> str:
    import json
    try:
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)
