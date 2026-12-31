"""Zero-dependency in-memory adapter for demo and tests."""
from __future__ import annotations

from typing import Any

from .base import BaseAdapter


class MockAdapter(BaseAdapter):
    def __init__(self, initial: dict[str, dict[str, Any]] | None = None):
        self.state: dict[str, dict[str, Any]] = initial or {
            "demo/feature_a": {"enabled": False, "mode": "off", "retention_days": 7},
            "demo/feature_b": {"enabled": True, "mode": "auto", "retention_days": 30},
        }
        self.deleted: list[str] = []

    def capabilities(self) -> list[str]:
        return sorted(self.state.keys())

    def read_state(self, resource: str) -> dict[str, Any]:
        if resource not in self.state:
            raise KeyError(f"resource not found: {resource}")
        return dict(self.state[resource])

    def apply(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        resource = str(params["resource"])
        if tool == "file.delete":
            if resource not in self.state:
                raise KeyError(f"resource not found: {resource}")
            self.deleted.append(resource)
            return {"deleted": True, "resource": resource}
        if resource not in self.state:
            raise KeyError(f"resource not found: {resource}")
        for key, value in params.items():
            if key != "resource":
                self.state[resource][key] = value
        return dict(self.state[resource])

    def restore(self, state: dict[str, Any]) -> dict[str, Any]:
        resource = str(state["__resource__"])
        self.state[resource] = {k: v for k, v in state.items() if k != "__resource__"}
        if resource in self.deleted:
            self.deleted.remove(resource)
        return dict(self.state[resource])
