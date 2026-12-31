"""Core data structures: risk levels, proposals and audit records."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

RiskLevel = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: RiskLevel
    undoable: bool
    capability: str
    description: str
    params: dict[str, dict[str, Any]]
    confirm_phrase: str | None = None


@dataclass
class Proposal:
    proposal_id: str
    tool: str
    risk: RiskLevel
    resource: str
    params: dict[str, Any]
    current: dict[str, Any]
    impact_diff: list[dict[str, Any]]
    impact_digest: str
    snapshot_id: str
    confirm_token: str
    signature: str
    status: str = "pending"          # pending / approved / executed / undone / cancelled
    raw_utterance_hash: str = ""
    parsed_intent_hash: str = ""
    approved_payload_hash: str = ""
    oob_verified: bool = False
    created_at: int = 0
    extra: dict[str, Any] = field(default_factory=dict)
