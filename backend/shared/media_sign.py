"""媒体面签名 / 内部服务令牌的唯一真源（nvr_api、media_daemon 共享，禁止跨进程 import 业务包）。

安全边界（SEC-01/SEC-02/SEC-08）：
  - 浏览器直连的 /internal/stream/*、/internal/playback/* 用短时效 HMAC-SHA256 签名 URL；
  - 服务端调用的 /internal/status|storage|recordings|events|control 用独立服务令牌；
  - NVR_MEDIA_SIGN_KEY 与 NVR_GATEWAY_SERVICE_TOKEN 生产必须独立配置，dev 才允许回落到 JWT 密钥。

签名消息格式与历史 sign_url() 完全一致：f"{path}|{uid}|{sid}|{exp}"（exp 为秒级 Unix 时间戳）。
本模块绝不打印密钥/令牌内容。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_DEFAULT_SECRET_FILE = _BACKEND_DIR / ".jwt_secret"
_CLOCK_SKEW_SEC = 30
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SIG_RE = re.compile(r"^[0-9a-f]{64}$")


def load_media_sign_key() -> str:
    """优先 NVR_MEDIA_SIGN_KEY → NVR_JWT_SECRET → NVR_JWT_SECRET_FILE / backend/.jwt_secret。

    仅读取，不生成、不落盘、不输出密钥内容；文件不存在时返回空串，由严格模式拒绝请求。
    """
    key = os.environ.get("NVR_MEDIA_SIGN_KEY")
    if key:
        return key.strip()
    key = os.environ.get("NVR_JWT_SECRET")
    if key:
        return key.strip()
    path = os.environ.get("NVR_JWT_SECRET_FILE") or str(_DEFAULT_SECRET_FILE)
    p = Path(path)
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    return ""


def sign_path(path: str, uid: int | str, sid: str, exp: int | str) -> str:
    """HMAC-SHA256(key, f"{path}|{uid}|{sid}|{exp}") 的 hexdigest（与旧 sign_url 消息格式一致）。"""
    msg = f"{path}|{int(uid)}|{sid}|{int(exp)}".encode("utf-8")
    return hmac.new(load_media_sign_key().encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_path_sig(path: str, uid: str | None, sid: str | None, exp: str | None,
                    sig: str | None, *, now_sec: int) -> tuple[bool, str]:
    """校验签名 URL；返回 (是否通过, 原因)。使用 compare_digest 防时序侧信道。"""
    if not uid or not sid or not exp or not sig:
        return False, "missing_params"
    if not uid.isdigit() or int(uid) <= 0:
        return False, "bad_uid"
    if not exp.isdigit() or int(exp) <= 0:
        return False, "bad_exp"
    if not _SID_RE.match(sid):
        return False, "bad_sid"
    if not _SIG_RE.match(sig.lower()):
        return False, "bad_sig_format"
    exp_i = int(exp)
    if exp_i + _CLOCK_SKEW_SEC <= now_sec:
        return False, "expired"
    key = load_media_sign_key()
    if not key:
        return False, "sign_key_missing"
    expected = sign_path(path, int(uid), sid, exp_i)
    if not hmac.compare_digest(sig.lower(), expected):
        return False, "sig_mismatch"
    return True, "ok"


def load_internal_service_token() -> str:
    """内部服务令牌：NVR_GATEWAY_SERVICE_TOKEN 优先，否则 dev 回落到媒体签名密钥。"""
    tok = os.environ.get("NVR_GATEWAY_SERVICE_TOKEN")
    if tok:
        return tok.strip()
    return load_media_sign_key()


def strict_media_auth() -> bool:
    """严格模式开关：显式 NVR_MEDIA_SIGN_STRICT=1/0 优先，否则 dev/test 关闭、其它环境开启。"""
    raw = os.environ.get("NVR_MEDIA_SIGN_STRICT")
    if raw is not None and raw.strip() in ("1", "0"):
        return raw.strip() == "1"
    return os.environ.get("NVR_ENV", "dev").strip().lower() not in ("dev", "test")
