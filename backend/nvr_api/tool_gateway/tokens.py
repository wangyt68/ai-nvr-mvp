"""幂等键与一次性二次确认 / dry-run 凭据（防重放，绑定发起人与影响清单摘要）。"""
from __future__ import annotations

import sqlite3
from typing import Any

from shared.utils import canonical_json, new_id, now_ms

from nvr_api.common import NvrError


def create_token(
    con: sqlite3.Connection, *, user_id: int, auth_session_id: str,
    kind: str, tool: str, impact_digest: str, payload: dict[str, Any],
    ttl_sec: int = 600,
) -> str:
    token = new_id(f"{kind}_")
    ts = now_ms()
    con.execute(
        "INSERT INTO confirm_tokens(token,user_id,auth_session_id,kind,tool,impact_digest,"
        "payload_json,status,expires_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,'unused',?,?,?)",
        (token, user_id, auth_session_id or None, kind, tool, impact_digest,
         canonical_json(payload), ts + ttl_sec * 1000, ts, ts),
    )
    return token


def load_token(con: sqlite3.Connection, token: str, *, kind: str) -> sqlite3.Row | None:
    row = con.execute("SELECT * FROM confirm_tokens WHERE token = ? AND kind = ?",
                      (token, kind)).fetchone()
    return row


def consume_token(con: sqlite3.Connection, token: str, status: str) -> None:
    con.execute("UPDATE confirm_tokens SET status=?, updated_at=? WHERE token=?",
                (status, now_ms(), token))


def acquire_idempotency(con: sqlite3.Connection, *, key: str, user_id: int, endpoint: str,
                        request_hash: str, ttl_sec: int = 86400) -> tuple[bool, Any]:
    """返回 (hit_cached, cached_response_json)；新键写入 in_progress 占位。"""
    if not key or len(key) > 128:
        raise NvrError("INVALID_PARAM", message="Idempotency-Key 不合法")
    ts = now_ms()
    row = con.execute("SELECT * FROM idempotency_keys WHERE key = ?", (key,)).fetchone()
    if row is not None:
        if int(row["user_id"]) != user_id or row["endpoint"] != endpoint:
            raise NvrError("FORBIDDEN", message="幂等键不属于当前用户或接口")
        if row["request_hash"] != request_hash:
            raise NvrError("INVALID_PARAM", message="幂等键复用于不同请求内容")
        if int(row["expires_at"]) < ts:
            con.execute("DELETE FROM idempotency_keys WHERE key=?", (key,))
        else:
            return True, row["response_json"]
    con.execute(
        "INSERT INTO idempotency_keys(key,user_id,endpoint,request_hash,response_json,status,"
        "expires_at,created_at,updated_at) VALUES (?,?,?,?,NULL,'in_progress',?,?,?)",
        (key, user_id, endpoint, request_hash, ts + ttl_sec * 1000, ts, ts),
    )
    return False, None


def finish_idempotency(con: sqlite3.Connection, key: str, response_json: Any) -> None:
    con.execute(
        "UPDATE idempotency_keys SET response_json=?, status='completed', updated_at=? WHERE key=?",
        (canonical_json(response_json), now_ms(), key),
    )
