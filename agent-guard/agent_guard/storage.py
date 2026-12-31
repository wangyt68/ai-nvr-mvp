"""Private local storage: proposals, snapshots, one-time tokens and append-only audit chain."""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from .diff import canonical_json
from .models import Proposal

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    resource TEXT NOT NULL,
    state_json TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL,
    status TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_chain (
    seq INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    record_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_chain_no_update BEFORE UPDATE ON audit_chain
BEGIN SELECT RAISE(ABORT, 'audit_chain is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_chain_no_delete BEFORE DELETE ON audit_chain
BEGIN SELECT RAISE(ABORT, 'audit_chain is append-only'); END;
"""


def load_key(guard_dir: Path) -> bytes:
    guard_dir.mkdir(parents=True, exist_ok=True)
    key_path = guard_dir / ".guard_key"
    if not key_path.exists():
        key_path.write_text(secrets.token_hex(32), encoding="utf-8")
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
    return key_path.read_text(encoding="utf-8").strip().encode("utf-8")


def load_service_token(guard_dir: Path) -> str:
    """本地确认面令牌（0600 文件）：仅同用户可读，浏览器与其它本机进程默认拿不到。"""
    guard_dir.mkdir(parents=True, exist_ok=True)
    token_path = guard_dir / ".service_token"
    if not token_path.exists():
        token_path.write_text(secrets.token_hex(32), encoding="utf-8")
        try:
            token_path.chmod(0o600)
        except OSError:
            pass
    return token_path.read_text(encoding="utf-8").strip()


class Storage:
    def __init__(self, guard_dir: Path):
        self.guard_dir = Path(guard_dir)
        self.guard_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.guard_dir / "guard.db"
        self.key = load_key(self.guard_dir)
        self.service_token = load_service_token(self.guard_dir)
        self.service_token_path = self.guard_dir / ".service_token"
        self.anchor_path = self.guard_dir / "anchors.jsonl"
        with self.connect() as con:
            con.executescript(SCHEMA)

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def save_proposal(self, p: Proposal) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO proposals(proposal_id,data_json,created_at) VALUES (?,?,?)",
                        (p.proposal_id, canonical_json(p.__dict__), p.created_at))

    def update_proposal(self, p: Proposal) -> None:
        with self.connect() as con:
            con.execute("UPDATE proposals SET data_json=? WHERE proposal_id=?",
                        (canonical_json(p.__dict__), p.proposal_id))

    def get_proposal(self, proposal_id: str) -> Proposal | None:
        with self.connect() as con:
            row = con.execute("SELECT data_json FROM proposals WHERE proposal_id=?",
                              (proposal_id,)).fetchone()
        return Proposal(**json.loads(row["data_json"])) if row else None

    def save_snapshot(self, snapshot_id: str, resource: str, state: dict[str, Any], proposal_id: str) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO snapshots VALUES (?,?,?,?,?)",
                        (snapshot_id, resource, canonical_json(state), proposal_id, int(time.time() * 1000)))

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT state_json FROM snapshots WHERE snapshot_id=?",
                              (snapshot_id,)).fetchone()
        return json.loads(row["state_json"]) if row else None

    def last_undoable_snapshot(self) -> tuple[str, dict[str, Any]] | None:
        with self.connect() as con:
            row = con.execute("SELECT snapshot_id,state_json FROM snapshots ORDER BY created_at DESC LIMIT 1").fetchone()
        return (row["snapshot_id"], json.loads(row["state_json"])) if row else None

    def save_token(self, token: str, proposal_id: str, ttl_sec: int = 300) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO tokens VALUES (?,?,?,?)",
                        (token, proposal_id, "unused", int(time.time() * 1000) + ttl_sec * 1000))

    def consume_token(self, token: str) -> str | None:
        now = int(time.time() * 1000)
        with self.connect() as con:
            row = con.execute("SELECT proposal_id,status,expires_at FROM tokens WHERE token=?",
                              (token,)).fetchone()
            if row is None or row["status"] != "unused" or int(row["expires_at"]) < now:
                return None
            con.execute("UPDATE tokens SET status='used' WHERE token=?", (token,))
            return row["proposal_id"]

    def cancel_token(self, token: str) -> None:
        with self.connect() as con:
            con.execute("UPDATE tokens SET status='cancelled' WHERE token=?", (token,))

    def append_audit(self, record: dict[str, Any]) -> None:
        with self.connect() as con:
            con.execute("INSERT INTO audit_chain(seq,ts,record_json) VALUES (?,?,?)",
                        (int(record["seq"]), int(record["ts"]), canonical_json(record)))

    def audit_records(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute("SELECT record_json FROM audit_chain ORDER BY seq").fetchall()
        return [json.loads(r["record_json"]) for r in rows]

    def last_hash(self) -> str:
        """O(1)/O(log n) 读取链尾哈希，避免每次追加审计都全表加载与反序列化。"""
        with self.connect() as con:
            row = con.execute(
                "SELECT record_json FROM audit_chain ORDER BY seq DESC LIMIT 1").fetchone()
        return str(json.loads(row["record_json"]).get("hash", "")) if row else ""

    def next_seq(self) -> int:
        with self.connect() as con:
            row = con.execute("SELECT COALESCE(MAX(seq),0)+1 AS n FROM audit_chain").fetchone()
        return int(row["n"])
