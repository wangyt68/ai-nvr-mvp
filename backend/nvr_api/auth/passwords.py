"""argon2id 密码哈希、强密码策略与近 3 次复用校验。

近 3 次哈希以 JSON 存入 system_configs（仅存 argon2id 哈希，绝不存明文），
避免修改唯一建库脚本 database.sql。
"""
from __future__ import annotations

import json
import re
import sqlite3

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError, VerificationError

from nvr_api.common import NvrError

_HASHER = PasswordHasher(time_cost=2, memory_cost=32768, parallelism=1)
_HISTORY_KEY_PREFIX = "auth.password_history_"


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def validate_password_strength(password: str, min_length: int = 8) -> None:
    """最小 8 位且含大小写字母与数字（策略数值来自 system_configs，目标/估算）。"""
    if not isinstance(password, str) or len(password) < min_length:
        raise NvrError("WEAK_PASSWORD")
    if not (re.search(r"[a-z]", password) and re.search(r"[A-Z]", password)
            and re.search(r"\d", password)):
        raise NvrError("WEAK_PASSWORD")


def _history_key(user_id: int) -> str:
    return f"{_HISTORY_KEY_PREFIX}{user_id}"


def get_password_history(con: sqlite3.Connection, user_id: int) -> list[str]:
    row = con.execute(
        "SELECT value FROM system_configs WHERE key = ?", (_history_key(user_id),)
    ).fetchone()
    if row is None:
        return []
    try:
        data = json.loads(row["value"])
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def check_password_reuse(con: sqlite3.Connection, user_id: int, new_password: str) -> None:
    """新密码不得与当前密码及最近 3 次历史哈希相同。"""
    for h in get_password_history(con, user_id):
        if verify_password(h, new_password):
            raise NvrError("PASSWORD_REUSE")


def record_password_history(con: sqlite3.Connection, user_id: int, password_hash: str) -> None:
    history = [password_hash] + get_password_history(con, user_id)
    history = history[:3]  # 保留最近 3 次哈希
    ts = __import__("shared.utils", fromlist=["now_ms"]).now_ms()
    con.execute(
        "INSERT INTO system_configs(key,value,value_type,scope,description,is_secret,created_at,updated_at) "
        "VALUES (?,?,'json','auth','最近3次密码argon2id哈希（禁明文）',1,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (_history_key(user_id), json.dumps(history, ensure_ascii=False), ts, ts),
    )
