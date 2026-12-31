"""Declarative tool registry: static risk levels and strict Pydantic parameter models."""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from pydantic import ConfigDict, create_model

from .models import ToolSpec

_TYPE_MAP = {"string": str, "integer": int, "boolean": bool, "number": float}


class Registry:
    def __init__(self, specs: dict[str, ToolSpec]):
        self.specs = specs
        self._models = {name: self._build_model(spec) for name, spec in specs.items()}

    @classmethod
    def load(cls, path: str | Path) -> "Registry":
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        specs: dict[str, ToolSpec] = {}
        for item in data.get("tools", []):
            spec = ToolSpec(
                name=str(item["name"]),
                risk=str(item["risk"]),
                undoable=bool(item.get("undoable", False)),
                capability=str(item.get("capability", "read")),
                description=str(item.get("description", "")),
                params=dict(item.get("params", {})),
                confirm_phrase=item.get("confirm_phrase"),
            )
            if spec.risk not in ("low", "medium", "high"):
                raise ValueError(f"invalid static risk: {spec.name}={spec.risk}")
            specs[spec.name] = spec
        return cls(specs)

    @staticmethod
    def _build_model(spec: ToolSpec):
        fields: dict[str, Any] = {}
        for key, meta in spec.params.items():
            py_type = _TYPE_MAP[str(meta.get("type", "string"))]
            default = ... if meta.get("required", False) else None
            fields[key] = (py_type | None if default is None else py_type, default)
        return create_model(
            f"Params_{spec.name.replace('.', '_')}",
            __config__=ConfigDict(extra="forbid"),
            **fields,
        )

    def get(self, name: str) -> ToolSpec | None:
        return self.specs.get(name)

    def validate(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        spec = self.specs.get(name)
        if spec is None:
            raise KeyError(f"tool not allowed: {name}")
        model = self._models[name](**params)
        out = model.model_dump(exclude_none=True)
        if spec.risk == "high" and spec.undoable:
            raise ValueError("high-risk tool must not be marked undoable")
        return out

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {"name": s.name, "risk": s.risk, "undoable": s.undoable,
             "capability": s.capability, "description": s.description,
             "params": self._models[s.name].model_json_schema()}
            for s in self.specs.values()
        ]
