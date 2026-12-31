"""Canonical hashing and field-level before/after diff rendering."""
from __future__ import annotations

import hashlib
import json
from typing import Any

LABELS = {
    "enabled": "启用状态", "mode": "运行模式", "retention_days": "保留天数",
    "resource": "资源", "soft_delete": "软删除保护",
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(value: Any) -> str:
    text = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_diff(current: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Return field-level changes; params keys are the intended fields to apply."""
    changes: list[dict[str, Any]] = []
    for key, after in sorted(params.items()):
        if key == "resource":
            continue
        before = current.get(key)
        if before == after:
            continue
        changes.append({
            "field": key,
            "label": LABELS.get(key, key),
            "before": before,
            "after": after,
        })
    return changes


def describe_changes(changes: list[dict[str, Any]]) -> str:
    if not changes:
        return "无字段变化"
    parts = [f"{c['label']}：{c['before']} → {c['after']}" for c in changes]
    return "；".join(parts)
