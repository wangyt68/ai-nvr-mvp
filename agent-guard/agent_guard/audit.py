"""Tamper-evident HMAC hash chain with append-only external anchors."""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

from .diff import canonical_json, sha256_hex

GENESIS = "0" * 64


class AuditChain:
    def __init__(self, key: bytes, anchor_path: Path):
        self.key = key
        self.anchor_path = anchor_path
        self.anchor_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.anchor_path.exists():
            self.anchor_path.touch()

    def compute_hash(self, record: dict[str, Any]) -> str:
        body = {k: v for k, v in record.items() if k != "hash"}
        return hmac.new(self.key, canonical_json(body).encode("utf-8"), hashlib.sha256).hexdigest()

    def build_record(
        self, *, seq: int, ts: int, action: str, actor: str, tool: str, resource: str,
        payload_hash: str, prev_hash: str, raw_utterance_hash: str = "",
        parsed_intent_hash: str = "", approved_payload_hash: str = "",
        oob_verified: bool = False, result: str = "recorded",
    ) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "seq": seq,
            "ts": int(ts),
            "action": action,
            "actor": actor,
            "tool": tool,
            "resource": resource,
            "payload_hash": payload_hash,
            "raw_utterance_hash": raw_utterance_hash,
            "parsed_intent_hash": parsed_intent_hash,
            "approved_payload_hash": approved_payload_hash,
            "oob_verified": bool(oob_verified),
            "result": result,
            "prev_hash": prev_hash,
        }
        rec["hash"] = self.compute_hash(rec)
        return rec

    def anchor(self, rec: dict[str, Any]) -> None:
        line = json.dumps({"seq": rec["seq"], "hash": rec["hash"]}, ensure_ascii=False)
        with self.anchor_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def load_anchors(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for line in self.anchor_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            out[int(item["seq"])] = str(item["hash"])
        return out

    def verify(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Re-compute every HMAC link and compare against append-only anchors."""
        anchors = self.load_anchors()
        prev = GENESIS
        errors: list[str] = []
        for idx, rec in enumerate(records, start=1):
            expected_seq = idx
            if int(rec["seq"]) != expected_seq:
                errors.append(f"seq discontinuity at {expected_seq}")
            if rec.get("prev_hash") != prev:
                errors.append(f"prev_hash mismatch at seq={expected_seq}")
            expected = self.compute_hash(rec)
            if not hmac.compare_digest(str(rec.get("hash")), expected):
                errors.append(f"HMAC mismatch at seq={expected_seq}")
            if anchors.get(expected_seq) != expected:
                errors.append(f"anchor mismatch at seq={expected_seq}")
            prev = expected
        return {
            "valid": not errors,
            "verified_count": len(records),
            "errors": errors,
            "anchor_count": len(anchors),
            "digest": prev,
        }


def verify_triple_binding(rec: dict[str, Any], *, utterance: str, intent: Any, approved: Any) -> bool:
    return (
        rec.get("raw_utterance_hash") == sha256_hex(utterance)
        and rec.get("parsed_intent_hash") == sha256_hex(intent)
        and rec.get("approved_payload_hash") == sha256_hex(approved)
    )
