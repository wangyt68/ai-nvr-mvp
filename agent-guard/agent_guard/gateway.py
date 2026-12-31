"""Single裁决点: propose → signed diff → human approve → execute → snapshot undo → hash chain."""
from __future__ import annotations

import hmac
import secrets
import time
from typing import Any

from .adapters.base import BaseAdapter
from .audit import GENESIS, AuditChain, verify_triple_binding
from .diff import canonical_json, compute_diff, describe_changes, sha256_hex
from .models import Proposal
from .registry import Registry
from .storage import Storage


class GuardError(Exception):
    def __init__(self, code: str, message: str, http: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http = http


class Gateway:
    def __init__(self, storage: Storage, registry: Registry, adapter: BaseAdapter,
                 *, oob_pin: str = ""):
        self.storage = storage
        self.registry = registry
        self.adapter = adapter
        self.oob_pin = oob_pin
        self.chain = AuditChain(storage.key, storage.anchor_path)

    def _last_hash(self) -> str:
        return self.storage.last_hash() or GENESIS

    def _audit(self, *, action: str, actor: str, tool: str, resource: str,
               payload: Any, raw_utterance_hash: str = "", parsed_intent_hash: str = "",
               approved_payload_hash: str = "", oob_verified: bool = False,
               result: str = "recorded") -> dict[str, Any]:
        seq = self.storage.next_seq()
        rec = self.chain.build_record(
            seq=seq, ts=int(time.time() * 1000), action=action, actor=actor,
            tool=tool, resource=resource, payload_hash=sha256_hex(payload),
            prev_hash=self._last_hash(), raw_utterance_hash=raw_utterance_hash,
            parsed_intent_hash=parsed_intent_hash,
            approved_payload_hash=approved_payload_hash,
            oob_verified=oob_verified, result=result,
        )
        self.storage.append_audit(rec)
        self.chain.anchor(rec)
        return rec

    def _signature(self, p: Proposal) -> str:
        body = canonical_json({
            "proposal_id": p.proposal_id, "tool": p.tool, "risk": p.risk,
            "params": p.params, "impact_diff": p.impact_diff,
            "impact_digest": p.impact_digest, "snapshot_id": p.snapshot_id,
        })
        return hmac.new(self.storage.key, body.encode("utf-8"), "sha256").hexdigest()

    def propose(self, tool: str, params: dict[str, Any], *, actor: str = "ai",
                raw_utterance: str = "", parsed_intent: Any = None) -> dict[str, Any]:
        spec = self.registry.get(tool)
        if spec is None:
            raise GuardError("TOOL_NOT_ALLOWED", f"tool not allowed: {tool}", 403)
        validated = self.registry.validate(tool, params or {})
        resource = str(validated["resource"])
        try:
            current = self.adapter.read_state(resource)
        except Exception as exc:  # noqa: BLE001
            self._audit(action="propose", actor=actor, tool=tool, resource=resource,
                        payload={"error": str(exc)}, result="blocked")
            raise GuardError("STATE_UNAVAILABLE", "读不到当前态，拒绝开放写操作", 409) from None
        changes = compute_diff(current, validated)
        if not changes and spec.risk != "high":
            raise GuardError("NO_CHANGES", "无字段变化，无需提交提案")

        proposal_id = "prop_" + secrets.token_hex(8)
        snapshot_id = "snap_" + secrets.token_hex(8)
        confirm_token = "tok_" + secrets.token_hex(16)
        impact_digest = sha256_hex({"tool": tool, "params": validated, "current": current})
        p = Proposal(
            proposal_id=proposal_id, tool=tool, risk=spec.risk, resource=resource,
            params=validated, current=current, impact_diff=changes,
            impact_digest=impact_digest, snapshot_id=snapshot_id,
            confirm_token=confirm_token, signature="", status="pending",
            raw_utterance_hash=sha256_hex(raw_utterance) if raw_utterance else "",
            parsed_intent_hash=sha256_hex(parsed_intent) if parsed_intent is not None else "",
            created_at=int(time.time() * 1000),
        )
        p.signature = self._signature(p)
        self.storage.save_proposal(p)
        self.storage.save_snapshot(snapshot_id, resource, {**current, "__resource__": resource}, proposal_id)
        self.storage.save_token(confirm_token, proposal_id)
        self._audit(action="propose", actor=actor, tool=tool, resource=resource,
                    payload={"params": validated, "impact_diff": changes, "impact_digest": impact_digest},
                    raw_utterance_hash=p.raw_utterance_hash,
                    parsed_intent_hash=p.parsed_intent_hash, result="pending")
        return self.public_proposal(p)

    def public_proposal(self, p: Proposal) -> dict[str, Any]:
        spec = self.registry.get(p.tool)
        return {
            "proposal_id": p.proposal_id,
            "tool": p.tool,
            "risk": p.risk,
            "resource": p.resource,
            "impact_diff": p.impact_diff,
            "impact_summary": describe_changes(p.impact_diff) if p.impact_diff
                             else f"破坏性操作：作用于资源 {p.resource}",
            "impact_digest": p.impact_digest,
            "snapshot_id": p.snapshot_id,
            "signature": p.signature,
            "status": p.status,
            "undoable": bool(spec and spec.undoable),
            "requires_oob": p.risk == "high",
            "confirm_phrase_required": spec.confirm_phrase if p.risk == "medium" else None,
            "human_confirm": {"confirm_token": p.confirm_token,
                              "notice": "仅交付人类确认面，不得进入 LLM 上下文"},
        }

    def approve(self, proposal_id: str, confirm_token: str, *, confirm_phrase: str = "",
                oob_pin: str = "", actor: str = "human") -> dict[str, Any]:
        p = self.storage.get_proposal(proposal_id)
        if p is None:
            raise GuardError("PROPOSAL_INVALID", "提案不存在", 409)
        spec = self.registry.get(p.tool)
        assert spec is not None
        oob_verified = False
        if p.status == "pending":
            if p.risk == "medium":
                if not spec.confirm_phrase or confirm_phrase != spec.confirm_phrase:
                    raise GuardError("CONFIRM_PHRASE_MISMATCH", f"须输入确认短语：{spec.confirm_phrase}")
            elif p.risk == "high":
                if not self.oob_pin or not oob_pin or not hmac.compare_digest(oob_pin, self.oob_pin):
                    raise GuardError("OOB_REQUIRED", "高危操作须带外二次认证，且不得经对话上下文传递")
                oob_verified = True
        if self.storage.consume_token(confirm_token) != proposal_id:
            raise GuardError("CONFIRM_INVALID", "确认凭据无效、过期或已使用", 409)
        if p.status != "pending":
            raise GuardError("PROPOSAL_INVALID", "提案已处理", 409)
        approved_payload = {"tool": p.tool, "params": p.params, "impact_digest": p.impact_digest}
        p.status = "approved"
        p.approved_payload_hash = sha256_hex(approved_payload)
        p.oob_verified = oob_verified
        self.storage.update_proposal(p)
        rec = self._audit(action="approve", actor=actor, tool=p.tool, resource=p.resource,
                          payload=approved_payload, raw_utterance_hash=p.raw_utterance_hash,
                          parsed_intent_hash=p.parsed_intent_hash,
                          approved_payload_hash=p.approved_payload_hash,
                          oob_verified=oob_verified, result="approved")
        if not (rec.get("raw_utterance_hash") == p.raw_utterance_hash
                and rec.get("parsed_intent_hash") == p.parsed_intent_hash
                and rec.get("approved_payload_hash") == sha256_hex(approved_payload)):
            raise GuardError("BINDING_FAILED", "三方绑定校验失败", 500)
        return {"status": "approved", "proposal_id": p.proposal_id,
                "approved_payload_hash": p.approved_payload_hash, "oob_verified": oob_verified}

    def execute(self, proposal_id: str, *, actor: str = "human") -> dict[str, Any]:
        p = self.storage.get_proposal(proposal_id)
        if p is None or p.status != "approved":
            raise GuardError("NOT_APPROVED", "提案未获批准", 409)
        spec = self.registry.get(p.tool)
        assert spec is not None
        result_state = self.adapter.apply(p.tool, p.params)
        p.status = "executed"
        self.storage.update_proposal(p)
        self._audit(action="execute", actor=actor, tool=p.tool, resource=p.resource,
                    payload={"params": p.params, "result": result_state},
                    raw_utterance_hash=p.raw_utterance_hash,
                    parsed_intent_hash=p.parsed_intent_hash,
                    approved_payload_hash=p.approved_payload_hash,
                    oob_verified=p.oob_verified, result="executed")
        return {"status": "executed", "proposal_id": p.proposal_id,
                "snapshot_id": p.snapshot_id, "undoable": spec.undoable,
                "state": result_state}

    def undo(self, snapshot_id: str = "", *, actor: str = "human") -> dict[str, Any]:
        if not snapshot_id:
            last = self.storage.last_undoable_snapshot()
            if last is None:
                raise GuardError("NO_SNAPSHOT", "无可撤销快照", 409)
            snapshot_id = last[0]
        state = self.storage.get_snapshot(snapshot_id)
        if state is None:
            raise GuardError("NO_SNAPSHOT", "快照不存在", 404)
        with self.storage.connect() as con:
            row = con.execute("SELECT proposal_id FROM snapshots WHERE snapshot_id=?",
                              (snapshot_id,)).fetchone()
        p = self.storage.get_proposal(row["proposal_id"]) if row else None
        if p is None:
            raise GuardError("NO_SNAPSHOT", "快照无对应提案", 404)
        spec = self.registry.get(p.tool)
        if spec is None or not spec.undoable:
            raise GuardError("NOT_UNDOABLE", "高危或不可撤销操作不支持按快照回滚", 403)
        restored = self.adapter.restore(state)
        expected = {k: v for k, v in state.items() if k != "__resource__"}
        actual = {k: v for k, v in restored.items() if k != "__resource__"}
        ok = actual == expected
        p.status = "undone" if ok else "undo_failed"
        self.storage.update_proposal(p)
        self._audit(action="undo", actor=actor, tool=p.tool, resource=p.resource,
                    payload={"snapshot_id": snapshot_id, "expected": expected, "actual": actual},
                    approved_payload_hash=p.approved_payload_hash,
                    result="undone" if ok else "undo_verification_failed")
        return {"status": "UNDONE" if ok else "UNDO_VERIFICATION_FAILED",
                "snapshot_id": snapshot_id, "resource": p.resource, "state": actual}

    def verify(self) -> dict[str, Any]:
        return self.chain.verify(self.storage.audit_records())
