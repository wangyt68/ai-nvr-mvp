"""控制面公共设施：DB 事务、统一响应、业务异常、限流与敏感字段脱敏。

严格对齐 MVP-02 §8.1/§8.2 与 shared 唯一真源；所有 SQL 均为参数化查询。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import Request
from fastapi.responses import JSONResponse

from shared.db import DEFAULT_DB_PATH, connect
from shared.error_codes import get_error, http_status_for, message_for
from shared.schemas.api import ApiResponse
from shared.utils import canonical_json, new_request_id, now_ms


class NvrError(Exception):
    """业务异常：统一由 main.py 的异常处理器转为 ApiResponse。"""

    def __init__(
        self,
        code: str,
        *,
        message: str | None = None,
        status: str | None = None,
        details: Any = None,
        data: Any = None,
        audited: bool | None = None,
    ) -> None:
        super().__init__(message or message_for(code))
        self.code = code
        self.message = message
        self.status = status
        self.details = details
        self.data = data
        self.audited = audited

    @property
    def http_status(self) -> int:
        return http_status_for(self.code)


# ---------- DB 路径与连接 ----------
def get_db_path() -> str:
    """动态读取 NVR_DB，便于测试用临时库隔离而不污染 database.sql 建库脚本。"""
    return os.environ.get("NVR_DB", DEFAULT_DB_PATH)


@contextmanager
def read_conn(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    con = connect(db_path or get_db_path())
    try:
        yield con
    finally:
        con.close()


# BEGIN IMMEDIATE 争抢 WAL 单写锁时，SQLite 在 Windows/WAL 下可能返回
# "database is locked" / "attempt to write a readonly database" 这类瞬时错误。
_TRANSIENT_SQLITE_MARKERS = (
    "database is locked", "database table is locked",
    "database is busy", "attempt to write a readonly database",
)
_BEGIN_RETRIES = 3
_BEGIN_BACKOFF_SEC = 0.02


def is_transient_sqlite_error(exc: BaseException) -> bool:
    """仅识别瞬时写锁竞争错误；真实只读库/权限问题在有限重试后仍会抛出。"""
    return isinstance(exc, sqlite3.OperationalError) and any(
        marker in str(exc).lower() for marker in _TRANSIENT_SQLITE_MARKERS
    )


def _begin_immediate(db_path: str) -> sqlite3.Connection:
    """有限重试 BEGIN IMMEDIATE（复用 shared.db.PRAGMAS 的 busy_timeout=5000）。

    每次重试使用新连接，失败重连后重新应用 PRAGMA；重试耗尽则原样抛出，
    不吞掉非瞬时错误（例如数据库文件真的只读）。
    """
    last: sqlite3.OperationalError | None = None
    for attempt in range(_BEGIN_RETRIES):
        con = connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            return con
        except sqlite3.OperationalError as exc:
            con.close()
            if not is_transient_sqlite_error(exc):
                raise
            last = exc
            if attempt + 1 < _BEGIN_RETRIES:
                time.sleep(_BEGIN_BACKOFF_SEC * (attempt + 1))
    assert last is not None
    raise last


@contextmanager
def transaction(db_path: str | None = None, *, commit_on_nvr_error: bool = True) -> Iterator[sqlite3.Connection]:
    """写事务：BEGIN IMMEDIATE 串行化写锁，配合 WAL + busy_timeout 防锁竞争。

    业务异常 NvrError 属于可预期的拒绝/拦截/失败结果，其副作用（失败计数、锁定时间、
    审计记录、invocation 状态）必须落库，故默认提交；未预期异常一律回滚。
    """
    con = _begin_immediate(db_path or get_db_path())
    try:
        yield con
        con.commit()
    except NvrError:
        if commit_on_nvr_error:
            con.commit()
        else:
            con.rollback()
        raise
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def get_config(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM system_configs WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else default


def get_config_int(con: sqlite3.Connection, key: str, default: int) -> int:
    try:
        return int(get_config(con, key, str(default)))
    except (TypeError, ValueError):
        return default


# ---------- 统一返回体 ----------
def request_id_of(request: Request | None) -> str:
    if request is None:
        return new_request_id()
    rid = getattr(request.state, "request_id", "")
    return rid or new_request_id()


def ok(
    request: Request | None = None,
    data: Any = None,
    *,
    status: str = "SUCCEEDED",
    message: str = "操作成功",
    code: str = "OK",
    audited: bool | None = None,
) -> JSONResponse:
    payload = ApiResponse.ok(
        data=data, status=status, message=message,
        request_id=request_id_of(request), ts=now_ms(), audited=audited,
    )
    if code != "OK":
        payload.code = code
        payload.message = message
    return JSONResponse(status_code=200, content=payload.model_dump(exclude_none=True))


def err(
    request: Request | None,
    code: str,
    *,
    status: str | None = None,
    message: str | None = None,
    details: Any = None,
    data: Any = None,
    audited: bool | None = None,
) -> JSONResponse:
    payload = ApiResponse.err(
        code, status=status, message=message, details=details, data=data,
        request_id=request_id_of(request), ts=now_ms(), audited=audited,
    )
    return JSONResponse(status_code=payload.http_status, content=payload.model_dump(exclude_none=True))


def error_to_response(request: Request | None, exc: NvrError) -> JSONResponse:
    return err(
        request, exc.code, status=exc.status, message=exc.message,
        details=exc.details, data=exc.data, audited=exc.audited,
    )


# ---------- 内存滑动窗口限流（目标：agent/high-risk 30次/分/用户） ----------
class RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int, window_sec: float = 60.0) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._buckets.get(key, []) if now - t < window_sec]
            if len(hits) >= limit:
                self._buckets[key] = hits
                return False
            hits.append(now)
            self._buckets[key] = hits
            return True

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


RATE_LIMITER = RateLimiter()


# ---------- 日志脱敏：禁止明文密码/Token/密钥入库 ----------
_SENSITIVE_KEYS = frozenset({
    "password", "old_password", "new_password", "confirm_password",
    "access_token", "refresh_token", "token", "dry_run_token", "confirm_token",
    "secret", "jwt_secret", "hmac_key", "credential", "credential_ref",
    "authorization", "api_key", "private_key",
})


def mask_sensitive(obj: Any) -> Any:
    """递归将敏感键的值替换为 [REDACTED]，保证 params 入审计/回执不泄密。"""
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_KEYS else mask_sensitive(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [mask_sensitive(v) for v in obj]
    return obj


def canonical_params(params: Any) -> str:
    return canonical_json(mask_sensitive(params or {}))


def error_def(code: str):
    return get_error(code)
