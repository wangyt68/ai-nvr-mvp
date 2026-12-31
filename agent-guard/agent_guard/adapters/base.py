"""Adapter contract: only three methods needed to support a new system."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class BaseAdapter(ABC):
    @abstractmethod
    def capabilities(self) -> list[str]:
        """List supported resource/action identifiers."""

    @abstractmethod
    def read_state(self, resource: str) -> dict[str, Any]:
        """Read current full state; if unavailable, writes MUST be refused."""

    @abstractmethod
    def apply(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        """Apply action and return resulting full state (for read-back verification)."""

    def restore(self, state: dict[str, Any]) -> dict[str, Any]:
        """Restore a snapshot; adapters with transactional restore override this."""
        resource = str(state.get("__resource__", ""))
        return self.apply("policy.update", {"resource": resource, **{
            k: v for k, v in state.items() if k != "__resource__"
        }})
