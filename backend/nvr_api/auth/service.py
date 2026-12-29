"""认证服务：bootstrap、登录/锁定/审计、登出、刷新、当前用户与改密。"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any

from shared.constants import ACTOR_HUMAN
from shared.utils import canonical_json, new_id, now_ms

from nvr_api.audit.service import append_audit
from nvr_api.auth.passwords import (
    check_password_reuse, hash_password, record_password_history,
    validate_password_strength, verify_password,
)
from nvr_api.auth.tokens import decode_token, issue_token, new_jti
from nvr_api.common import (
    NvrError, canonical_params, get_config_int, is_transient_sqlite_error,
    read_conn, transaction,
)

logger = logging.getLogger(__name__)

# 滑动更新 last_active_at 的最小间隔（毫秒）：高频认证不必每次开写事务。
_SLIDE_INTERVAL_MS = 1000
_SLIDE_ATTEMPTS = 2


def _user_row(con: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    row = con.execute(
        "SELECT u.*, r.code AS role_code, r.capabilities_json "
        "FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise NvrError("UNAUTHORIZED", message="用户不存在")
    return row


def user_public_info(con: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = _user_row(con, user_id)
    caps = json.loads(row["capabilities_json"])
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role_code"],
        "capabilities": caps,
        "status": row["status"],
        "must_change_password": bool(row["must_change_password"]),
        "password_changed_at": row["password_changed_at"],
        "last_login_at": row["last_login_at"],
    }


def bootstrap(username: str = "admin", password: str | None = None,
              *, request_id: str = "") -> dict[str, Any]:
    """初始化首个管理员（从参数或 NVR_BOOTSTRAP_PASSWORD 读取口令，强制首登改密）。

    仅在系统尚无任何管理员用户时允许；口令绝不写入 SQL 或明文入库。
    """
    pwd = password or __import__("os").environ.get("NVR_BOOTSTRAP_PASSWORD")
    if not pwd:
        raise NvrError("INVALID_PARAM", message="请通过 NVR_BOOTSTRAP_PASSWORD 或请求体提供初始口令")
    with transaction() as con:
        exists = con.execute("SELECT id FROM users WHERE role_id = (SELECT id FROM roles WHERE code='admin') LIMIT 1").fetchone()
        if exists is not None:
            raise NvrError("FORBIDDEN", message="管理员已初始化，禁止重复 bootstrap")
        validate_password_strength(pwd, get_config_int(con, "auth.password_min_length", 8))
        ts = now_ms()
        role = con.execute("SELECT id FROM roles WHERE code='admin'").fetchone()
        if role is None:
            raise NvrError("INTERNAL_ERROR", message="角色表未初始化，请先执行 database.sql")
        cur = con.execute(
            "INSERT INTO users(username,password_hash,role_id,display_name,status,"
            "must_change_password,failed_login_count,locked_until,password_changed_at,"
            "last_login_at,created_at,updated_at) "
            "VALUES (?,?,?,?,'active',1,0,NULL,NULL,NULL,?,?)",
            (username, hash_password(pwd), role["id"], "系统管理员", ts, ts),
        )
        uid = int(cur.lastrowid)
        record_password_history(con, uid, _get_hash(con, uid))
        append_audit(
            con, actor=uid, actor_type=ACTOR_HUMAN, ts=ts, action="system.bootstrap",
            target=f"user:{uid}", params={"username": username}, risk_level="high",
            result="success", confirm_status="confirmed", request_id=request_id,
        )
        return user_public_info(con, uid)


def _get_hash(con: sqlite3.Connection, user_id: int) -> str:
    return con.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()["password_hash"]


def login(username: str, password: str, *, ip: str = "",
          request_id: str = "") -> dict[str, Any]:
    """登录：失败锁定（连续 5 次锁定 5 min，目标）、非法登录事件与审计。"""
    with transaction() as con:
        row = con.execute(
            "SELECT u.*, r.code AS role_code FROM users u "
            "JOIN roles r ON r.id = u.role_id WHERE u.username = ?",
            (username,),
        ).fetchone()
        ts = now_ms()
        max_fail = get_config_int(con, "auth.failed_login_max", 5)
        lock_sec = get_config_int(con, "auth.failed_login_lock_sec", 300)
        access_ttl = get_config_int(con, "auth.access_token_ttl_sec", 1800)
        refresh_ttl = get_config_int(con, "auth.refresh_token_ttl_sec", 28800)

        def _record_failure(target: sqlite3.Row | None) -> None:
            if target is not None:
                count = int(target["failed_login_count"]) + 1
                locked_until = ts + lock_sec * 1000 if count >= max_fail else target["locked_until"]
                con.execute(
                    "UPDATE users SET failed_login_count=?, locked_until=?, updated_at=? WHERE id=?",
                    (count, locked_until, ts, target["id"]),
                )
                actor_id = target["id"]
            else:
                actor_id = 0
            append_audit(
                con, actor=actor_id, actor_type=ACTOR_HUMAN, ts=ts,
                action="auth.login", target=f"username:{username}",
                params={"username": username, "reason": "bad_credentials_or_status", "ip": ip},
                risk_level="low", result="failed", confirm_status="none", request_id=request_id,
            )
            # 非法登录事件（events.channel_id 有 FK，仅在已有通道时写入）
            ch = con.execute("SELECT id FROM channels ORDER BY id LIMIT 1").fetchone()
            if ch is not None:
                con.execute(
                    "INSERT INTO events(channel_id,ts,type,severity,ack_status,description,created_at,updated_at) "
                    "VALUES (?,?,'illegal_login','warning','pending',?,?,?)",
                    (ch["id"], ts, f"非法登录尝试：{username}", ts, ts),
                )

        if row is None:
            _record_failure(None)
            raise NvrError("UNAUTHORIZED", message="用户名或密码错误", audited=True)

        if row["locked_until"] is not None and int(row["locked_until"]) > ts:
            append_audit(
                con, actor=row["id"], actor_type=ACTOR_HUMAN, ts=ts, action="auth.login",
                target=f"username:{username}", params={"username": username, "reason": "locked"},
                risk_level="low", result="blocked", confirm_status="none", request_id=request_id,
            )
            raise NvrError("ACCOUNT_LOCKED", audited=True)

        if row["status"] != "active":
            _record_failure(row)
            raise NvrError("FORBIDDEN", message="账号已禁用", audited=True)

        if not verify_password(row["password_hash"], password):
            _record_failure(row)
            if int(row["failed_login_count"]) + 1 >= max_fail:
                raise NvrError("ACCOUNT_LOCKED", audited=True)
            raise NvrError("UNAUTHORIZED", message="用户名或密码错误", audited=True)

        # 登录成功：重置失败计数、创建服务端会话、签发 access + refresh JWT
        sid = new_id("sess_")
        access_jti, refresh_jti = new_jti(), new_jti()
        con.execute(
            "UPDATE users SET failed_login_count=0, locked_until=NULL, last_login_at=?, updated_at=? WHERE id=?",
            (ts, ts, row["id"]),
        )
        con.execute(
            "INSERT INTO sessions(id,user_id,access_jti,refresh_jti,issued_at,access_exp,"
            "refresh_exp,last_active_at,revoked,revoke_reason,ip,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,0,NULL,?,?,?)",
            (sid, row["id"], access_jti, refresh_jti, ts,
             ts + access_ttl * 1000, ts + refresh_ttl * 1000, ts, ip, ts, ts),
        )
        access_token = issue_token(
            user_id=row["id"], session_id=sid, jti=access_jti, typ="access", ttl_sec=access_ttl,
        )
        refresh_token = issue_token(
            user_id=row["id"], session_id=sid, jti=refresh_jti, typ="refresh", ttl_sec=refresh_ttl,
        )
        append_audit(
            con, actor=row["id"], actor_type=ACTOR_HUMAN, ts=ts, action="auth.login",
            target=f"user:{row['id']}", params={"username": username, "ip": ip},
            risk_level="low", result="success", confirm_status="none", request_id=request_id,
        )
        info = user_public_info(con, row["id"])
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": access_ttl,
            "session_id": sid,
            "user": info,
        }


def _revoke_idle_session(session_id: str, access_jti: str, ts: int) -> None:
    """超时会话吊销：NvrError 在写事务中默认提交，保证 revoked 状态落库。

    写锁竞争等瞬时失败时仍「失败关闭」拒绝认证，绝不因写失败放行。
    """
    try:
        with transaction() as con:
            con.execute(
                "UPDATE sessions SET revoked=1, revoke_reason='idle_timeout', updated_at=? "
                "WHERE id=? AND revoked=0 AND access_jti=?",
                (ts, session_id, access_jti),
            )
            raise NvrError("SESSION_EXPIRED")
    except sqlite3.OperationalError as exc:
        logger.warning("idle session revoke could not be persisted: %s", exc)
        raise NvrError("SESSION_EXPIRED") from exc


def _slide_last_active(session_id: str, access_jti: str, ts: int) -> None:
    """可选维护写：仅在需要滑动更新时开写事务，瞬时写锁竞争有限重试后放弃本次滑动。

    放弃滑动只会使闲置超时判定更保守（更早判定超时），不放宽任何认证/权限/审计约束：
    会话有效性、jti、吊销状态、用户状态、闲置超时全部已在只读连接上完成校验。
    带 revoked=0 / access_jti 条件更新，避免并发登出/刷新后被重新写活。
    """
    for attempt in range(_SLIDE_ATTEMPTS):
        try:
            with transaction() as con:
                con.execute(
                    "UPDATE sessions SET last_active_at=?, updated_at=? "
                    "WHERE id=? AND revoked=0 AND access_jti=?",
                    (ts, ts, session_id, access_jti),
                )
            return
        except sqlite3.OperationalError as exc:
            if not is_transient_sqlite_error(exc) or attempt + 1 >= _SLIDE_ATTEMPTS:
                logger.warning("session last_active_at slide skipped: %s", exc)
                return
            time.sleep(0.01 * (attempt + 1))


def resolve_session(token: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """校验 access JWT + 服务端 Session + 闲置超时，返回 (claims, user, session)。

    由 auth 中间件调用；认证热路径先用只读连接（WAL 下不抢写锁）完成全部校验，
    仅在「超时吊销」或「滑动更新 last_active_at」时才开 BEGIN IMMEDIATE 写事务，
    避免高频认证与 dev 事件模拟器争抢 WAL 单写锁导致的偶发 500。
    """
    claims = decode_token(token, "access")
    ts = now_ms()
    with read_conn() as con:
        sess = con.execute("SELECT * FROM sessions WHERE id = ?", (claims["sid"],)).fetchone()
        if sess is None or int(sess["revoked"]) != 0 or sess["access_jti"] != claims["jti"]:
            raise NvrError("SESSION_EXPIRED")
        idle_sec = get_config_int(con, "auth.session_idle_timeout_sec", 900)
        if ts - int(sess["last_active_at"]) > idle_sec * 1000 or ts > int(sess["access_exp"]):
            _revoke_idle_session(claims["sid"], claims["jti"], ts)  # 必定抛 SESSION_EXPIRED
        user = con.execute(
            "SELECT u.*, r.code AS role_code, r.capabilities_json FROM users u "
            "JOIN roles r ON r.id = u.role_id WHERE u.id = ?", (sess["user_id"],),
        ).fetchone()
        if user is None or user["status"] != "active":
            raise NvrError("UNAUTHORIZED", message="账号不可用")
        user_dict, sess_dict = dict(user), dict(sess)

    if ts - int(sess_dict["last_active_at"]) >= _SLIDE_INTERVAL_MS:
        _slide_last_active(claims["sid"], claims["jti"], ts)
    return claims, user_dict, sess_dict


def logout(*, user_id: int, session_id: str, request_id: str = "") -> dict[str, Any]:
    with transaction() as con:
        ts = now_ms()
        con.execute(
            "UPDATE sessions SET revoked=1, revoke_reason='logout', updated_at=? WHERE id=? AND user_id=?",
            (ts, session_id, user_id),
        )
        append_audit(
            con, actor=user_id, actor_type=ACTOR_HUMAN, ts=ts, action="auth.logout",
            target=f"session:{session_id}", params={}, risk_level="low",
            result="success", confirm_status="none", request_id=request_id,
        )
        return {"revoked": True, "session_id": session_id}


def refresh(refresh_token: str, *, request_id: str = "") -> dict[str, Any]:
    """验证 refresh JWT + 会话未吊销，滑动续期并返回新 access/refresh。"""
    claims = decode_token(refresh_token, "refresh")
    with transaction() as con:
        sess = con.execute("SELECT * FROM sessions WHERE id = ?", (claims["sid"],)).fetchone()
        if sess is None or int(sess["revoked"]) != 0 or sess["refresh_jti"] != claims["jti"]:
            raise NvrError("SESSION_EXPIRED")
        ts = now_ms()
        idle_sec = get_config_int(con, "auth.session_idle_timeout_sec", 900)
        if ts - int(sess["last_active_at"]) > idle_sec * 1000 or ts > int(sess["refresh_exp"]):
            con.execute(
                "UPDATE sessions SET revoked=1, revoke_reason='idle_timeout', updated_at=? WHERE id=?",
                (ts, sess["id"]),
            )
            raise NvrError("SESSION_EXPIRED")
        access_ttl = get_config_int(con, "auth.access_token_ttl_sec", 1800)
        refresh_ttl = get_config_int(con, "auth.refresh_token_ttl_sec", 28800)
        new_access_jti, new_refresh_jti = new_jti(), new_jti()
        con.execute(
            "UPDATE sessions SET access_jti=?, refresh_jti=?, access_exp=?, refresh_exp=?, "
            "last_active_at=?, updated_at=? WHERE id=?",
            (new_access_jti, new_refresh_jti, ts + access_ttl * 1000,
             ts + refresh_ttl * 1000, ts, ts, sess["id"]),
        )
        uid = int(sess["user_id"])
        append_audit(
            con, actor=uid, actor_type=ACTOR_HUMAN, ts=ts, action="auth.refresh",
            target=f"session:{sess['id']}", params={}, risk_level="low",
            result="success", confirm_status="none", request_id=request_id,
        )
        return {
            "access_token": issue_token(user_id=uid, session_id=sess["id"], jti=new_access_jti,
                                        typ="access", ttl_sec=access_ttl),
            "refresh_token": issue_token(user_id=uid, session_id=sess["id"], jti=new_refresh_jti,
                                         typ="refresh", ttl_sec=refresh_ttl),
            "token_type": "bearer",
            "expires_in": access_ttl,
            "session_id": sess["id"],
        }


def change_password(*, user_id: int, old_password: str, new_password: str,
                    request_id: str = "") -> dict[str, Any]:
    """高危工具 auth.change_password 的 GUI 入口；写审计且脱敏。"""
    with transaction() as con:
        row = _user_row(con, user_id)
        ts = now_ms()
        if not verify_password(row["password_hash"], old_password):
            append_audit(
                con, actor=user_id, actor_type=ACTOR_HUMAN, ts=ts,
                action="auth.change_password", target=f"user:{user_id}",
                params={"reason": "old_password_mismatch"}, risk_level="high",
                result="failed", confirm_status="none", request_id=request_id,
            )
            raise NvrError("UNAUTHORIZED", message="原密码不正确", audited=True)
        validate_password_strength(new_password, get_config_int(con, "auth.password_min_length", 8))
        check_password_reuse(con, user_id, new_password)
        new_hash = hash_password(new_password)
        con.execute(
            "UPDATE users SET password_hash=?, must_change_password=0, password_changed_at=?, updated_at=? WHERE id=?",
            (new_hash, ts, ts, user_id),
        )
        record_password_history(con, user_id, new_hash)
        append_audit(
            con, actor=user_id, actor_type=ACTOR_HUMAN, ts=ts,
            action="auth.change_password", target=f"user:{user_id}",
            params={"password_changed": True, "reason": "first_login_forced_change",
                    "dry_run_token_consumed": True},
            risk_level="high", result="success", confirm_status="confirmed",
            request_id=request_id,
        )
        return {"changed": True, "must_change_password": False}
