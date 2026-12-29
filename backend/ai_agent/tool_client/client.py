"""通过 HTTP 调 nvr_api /api/agent/tools/invoke，透传发起人 actor_ctx（MVP-02 §2.1/§7.2）。

强约束：
  - ai_agent 不 import shared.db、不打开 SQLite、不调用 ffmpeg、不访问媒体目录；
  - 每次调用携带 Idempotency-Key 与发起人上下文，最终权限/范围由 tool_gateway 重算；
  - 超时/连接失败不抛出到主链路，转换为可解释 Result。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from ai_agent import config
from shared.schemas.api import QueryResult


@dataclass
class ToolCallResult:
    success: bool
    code: str = "OK"
    message: str = ""
    data: Any = None
    query_result: QueryResult | None = None


def _to_query_result(tool: str, data: Any) -> QueryResult | None:
    """把工具响应 data 转成 QueryResult（卡片 E 表格化渲染，FR-09）。"""
    if not isinstance(data, dict):
        return None
    if "query_result" in data and isinstance(data["query_result"], dict):
        return QueryResult(**data["query_result"])
    # 常见列表形态：channels / events / segments / devices
    rows: list[dict[str, Any]] | None = None
    for key in ("channels", "events", "segments", "rows", "items", "devices", "results"):
        val = data.get(key)
        if isinstance(val, list) and (not val or isinstance(val[0], dict)):
            rows = val
            break
    if rows is None:
        return None
    columns = list(rows[0].keys()) if rows else []
    caliber = str(data.get("caliber_note") or "")
    return QueryResult(tool=tool, columns=columns, rows=rows, caliber_note=caliber, audited=True)


class ToolClient:
    def __init__(self, *, base_url: str | None = None, timeout: float | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = (base_url or config.NVR_API_URL).rstrip("/")
        self.timeout = timeout or config.TOOL_TIMEOUT_SEC
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self.timeout, transport=self._transport)

    @staticmethod
    def _actor_headers(auth_headers: dict[str, str] | None) -> dict[str, str]:
        allowed = {"authorization", "x-actor-user-id", "x-actor-context", "x-session-id"}
        return {k: v for k, v in (auth_headers or {}).items() if k.lower() in allowed}

    @staticmethod
    def _service_headers(actor_ctx: dict[str, Any]) -> dict[str, str]:
        """nvr_api /api/agent/tools/invoke 的服务间鉴权：X-NVR-Service-Token + X-Actor-User-Id。

        角色/权限由 nvr_api 从数据库重算，绝不信任 actor_ctx 自报（MVP-02 §6.1）。
        """
        headers: dict[str, str] = {}
        token = config.gateway_service_token()
        uid = actor_ctx.get("user_id")
        if token and uid is not None:
            headers["X-NVR-Service-Token"] = token
            headers["X-Actor-User-Id"] = str(uid)
            sid = actor_ctx.get("auth_session_id")
            if sid:
                headers["X-Auth-Session-Id"] = str(sid)
        return headers

    def invoke(
        self,
        tool: str,
        params: dict[str, Any],
        actor_ctx: dict[str, Any],
        *,
        idempotency_key: str,
        auth_headers: dict[str, str] | None = None,
    ) -> ToolCallResult:
        payload = {"tool": tool, "params": params}
        headers = {**self._actor_headers(auth_headers), **self._service_headers(actor_ctx)}
        headers["Idempotency-Key"] = idempotency_key
        try:
            with self._client() as client:
                r = client.post(f"{self.base_url}/api/agent/tools/invoke",
                                json=payload, headers=headers)
            try:
                body = r.json()
            except ValueError:
                return ToolCallResult(False, "INTERNAL_ERROR",
                                      f"网关响应非 JSON (HTTP {r.status_code})")
            code = str(body.get("code") or ("OK" if r.status_code < 400 else "INTERNAL_ERROR"))
            ok = r.status_code < 400 and code == "OK"
            data = body.get("data")
            return ToolCallResult(
                success=ok,
                code=code if not ok else "OK",
                message=str(body.get("message") or ("操作成功" if ok else "工具调用失败")),
                data=data,
                query_result=_to_query_result(tool, data) if ok else None,
            )
        except httpx.TimeoutException:
            return ToolCallResult(False, "TOOL_TIMEOUT", "设备响应超时，请检查连接后重试")
        except httpx.HTTPError as exc:
            return ToolCallResult(False, "INTERNAL_ERROR", f"无法连接工具网关：{type(exc).__name__}")

    def undo(self, snapshot_id: str, auth_headers: dict[str, str] | None = None) -> ToolCallResult:
        try:
            with self._client() as client:
                r = client.post(f"{self.base_url}/api/agent/undo",
                                json={"snapshot_id": snapshot_id},
                                headers=self._actor_headers(auth_headers))
            body = r.json()
            code = str(body.get("code") or ("OK" if r.status_code < 400 else "UNDO_UNAVAILABLE"))
            return ToolCallResult(
                success=r.status_code < 400 and code == "OK",
                code=code,
                message=str(body.get("message") or ""),
                data=body.get("data"),
            )
        except httpx.HTTPError:
            return ToolCallResult(False, "UNDO_UNAVAILABLE", "无法连接工具网关执行撤销")
