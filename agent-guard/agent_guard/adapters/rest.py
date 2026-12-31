"""Generic REST adapter using only Python stdlib."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from .base import BaseAdapter


class RestAdapter(BaseAdapter):
    def __init__(self, base_url: str, token: str = "", timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _request(self, method: str, path: str, body: Any = None) -> Any:
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=self._headers(), method=method,
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}

    def capabilities(self) -> list[str]:
        return ["GET /resources/{resource}", "POST /actions/{tool}", "PUT /resources/{resource}"]

    def read_state(self, resource: str) -> dict[str, Any]:
        return self._request("GET", f"/resources/{quote(resource, safe='/')}")

    def apply(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"/actions/{quote(tool, safe='.')}", params)

    def restore(self, state: dict[str, Any]) -> dict[str, Any]:
        resource = str(state["__resource__"])
        return self._request("PUT", f"/resources/{quote(resource, safe='/')}",
                             {k: v for k, v in state.items() if k != "__resource__"})
