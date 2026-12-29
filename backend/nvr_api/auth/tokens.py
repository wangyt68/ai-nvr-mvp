"""JWT(HS256) 签发/校验与本地密钥文件（0600，绝不入库）。"""
from __future__ import annotations

import os
import secrets
import uuid
from pathlib import Path

import jwt

from nvr_api.common import NvrError

_ALGORITHM = "HS256"
_SECRET_CACHE: dict[str, str] = {}


def load_jwt_secret() -> str:
    """优先 NVR_JWT_SECRET 环境变量；否则从 0600 权限文件读取/首次生成。"""
    env_secret = os.environ.get("NVR_JWT_SECRET")
    if env_secret:
        return env_secret
    path = os.environ.get("NVR_JWT_SECRET_FILE")
    if not path:
        path = str(Path(__file__).resolve().parents[2] / ".jwt_secret")
    if path in _SECRET_CACHE and Path(path).exists():
        return _SECRET_CACHE[path]
    p = Path(path)
    if p.exists():
        secret = p.read_text(encoding="utf-8").strip()
        if not secret:
            # SEC-09：空密钥文件绝不能当正常态（会让 HS256 签名可伪造）
            raise RuntimeError(
                "JWT 密钥文件为空：请配置 NVR_JWT_SECRET，或把 NVR_JWT_SECRET_FILE 指向"
                "内容有效的密钥文件（首次生成失败请检查目录可写）。"
                f" path={path}"
            )
    else:
        # SEC-09：生产 ProtectSystem=strict 下代码目录只读，首次生成会 PermissionError。
        # 不静默回落到任何弱密钥/临时值（那会让 JWT 可伪造），而是给出明确的配置指引。
        secret = secrets.token_hex(32)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(secret, encoding="utf-8")
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        except OSError as exc:
            raise RuntimeError(
                "JWT 密钥文件无法生成：请配置 NVR_JWT_SECRET，或把 NVR_JWT_SECRET_FILE 指向"
                "一个服务账号可写的目录（严禁放开代码目录写权限）。"
                f" path={path} reason={type(exc).__name__}"
            ) from exc
    _SECRET_CACHE[path] = secret
    return secret


def new_jti() -> str:
    return uuid.uuid4().hex


def issue_token(*, user_id: int, session_id: str, jti: str, typ: str, ttl_sec: int) -> str:
    now = int(__import__("time").time())
    payload = {
        "sub": str(user_id),
        "sid": session_id,
        "jti": jti,
        "typ": typ,
        "iat": now,
        "exp": now + int(ttl_sec),
    }
    return jwt.encode(payload, load_jwt_secret(), algorithm=_ALGORITHM)


def decode_token(token: str, expected_type: str) -> dict:
    try:
        claims = jwt.decode(token, load_jwt_secret(), algorithms=[_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise NvrError("SESSION_EXPIRED") from None
    except jwt.InvalidTokenError:
        raise NvrError("UNAUTHORIZED", message="无效的访问凭据，请重新登录") from None
    if claims.get("typ") != expected_type:
        raise NvrError("UNAUTHORIZED", message="凭据类型不匹配")
    if not claims.get("sub") or not claims.get("sid") or not claims.get("jti"):
        raise NvrError("UNAUTHORIZED", message="凭据字段不完整")
    return claims
