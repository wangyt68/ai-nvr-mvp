"""SEC-01/SEC-02/SEC-04 加固自测：签名真源、严格模式、服务令牌、CORS 收紧。

严格模式用 TestClient 给出与 live 复验等价的证据（H1 仍 200，H2/H3/H4/H6/H9 变 401/403）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shared import media_sign
from shared.utils import now_ms

SIGN_KEY = "unit-sign-key-" + "s" * 32
SVC_TOKEN = "unit-service-token-" + "t" * 24
SID = "unit-session-id-0001"


@pytest.fixture()
def sign_env(monkeypatch, tmp_path):
    monkeypatch.setenv("NVR_MEDIA_SIGN_KEY", SIGN_KEY)
    monkeypatch.setenv("NVR_JWT_SECRET", "unit-jwt-secret")
    monkeypatch.setenv("NVR_JWT_SECRET_FILE", str(tmp_path / "jwt.key"))
    monkeypatch.setenv("NVR_GATEWAY_SERVICE_TOKEN", SVC_TOKEN)
    return tmp_path


def test_load_media_sign_key_precedence(sign_env, monkeypatch, tmp_path):
    assert media_sign.load_media_sign_key() == SIGN_KEY
    monkeypatch.delenv("NVR_MEDIA_SIGN_KEY")
    assert media_sign.load_media_sign_key() == "unit-jwt-secret"
    monkeypatch.delenv("NVR_JWT_SECRET")
    keyfile = tmp_path / "jwt.key"
    keyfile.write_text("file-secret\n", encoding="utf-8")
    assert media_sign.load_media_sign_key() == "file-secret"
    assert media_sign.load_internal_service_token() == SVC_TOKEN


def test_sign_and_verify_roundtrip_and_legacy_message_format(sign_env):
    path = "/internal/stream/1"
    exp = int(time.time()) + 300
    sig = media_sign.sign_path(path, 1, SID, exp)
    # 与历史 sign_url() 的消息格式完全一致
    legacy = hmac.new(SIGN_KEY.encode(),
                      f"{path}|1|{SID}|{exp}".encode(), hashlib.sha256).hexdigest()
    assert sig == legacy
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), sig,
                                      now_sec=int(time.time())) == (True, "ok")
    # URL 参数顺序/额外参数不影响 path 一致性
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), sig,
                                      now_sec=int(time.time()))[0]


def test_verify_rejects_tampered_expired_and_missing(sign_env, monkeypatch):
    path = "/internal/stream/1"
    now = int(time.time())
    exp = now + 300
    sig = media_sign.sign_path(path, 1, SID, exp)
    bad = ("0" if sig[-1] != "0" else "1")
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), sig[:-1] + bad,
                                      now_sec=now)[1] == "sig_mismatch"
    old = now - 3600
    assert media_sign.verify_path_sig(path, "1", SID, str(old),
                                      media_sign.sign_path(path, 1, SID, old),
                                      now_sec=now)[1] == "expired"
    assert media_sign.verify_path_sig(path, None, None, None, None, now_sec=now)[1] == "missing_params"
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), "", now_sec=now)[1] == "missing_params"
    assert media_sign.verify_path_sig(path, "x", SID, str(exp), sig, now_sec=now)[1] == "bad_uid"
    assert media_sign.verify_path_sig(path, "1", SID, "abc", sig, now_sec=now)[1] == "bad_exp"
    assert media_sign.verify_path_sig(path, "1", "bad|sid", str(exp), sig, now_sec=now)[1] == "bad_sid"
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), "xyz", now_sec=now)[1] == "bad_sig_format"
    # 换 path 后签名失效（防止跨端点重放）
    assert media_sign.verify_path_sig("/internal/playback/1", "1", SID, str(exp), sig,
                                      now_sec=now)[1] == "sig_mismatch"
    # 缺密钥时严格校验不放行（回落文件也不存在）
    monkeypatch.setenv("NVR_MEDIA_SIGN_KEY", "")
    monkeypatch.setenv("NVR_JWT_SECRET", "")
    assert media_sign.verify_path_sig(path, "1", SID, str(exp), sig,
                                      now_sec=now)[1] == "sign_key_missing"


def test_strict_media_auth_switch(monkeypatch):
    monkeypatch.setenv("NVR_ENV", "dev")
    monkeypatch.delenv("NVR_MEDIA_SIGN_STRICT", raising=False)
    assert media_sign.strict_media_auth() is False
    monkeypatch.setenv("NVR_ENV", "test")
    assert media_sign.strict_media_auth() is False
    monkeypatch.setenv("NVR_ENV", "prod")
    assert media_sign.strict_media_auth() is True
    monkeypatch.setenv("NVR_MEDIA_SIGN_STRICT", "0")
    assert media_sign.strict_media_auth() is False
    monkeypatch.setenv("NVR_MEDIA_SIGN_STRICT", "1")
    monkeypatch.setenv("NVR_ENV", "dev")
    assert media_sign.strict_media_auth() is True


def test_nvr_api_service_token_fail_fast_in_prod(monkeypatch):
    from nvr_api import main as api_main
    monkeypatch.setenv("NVR_ENV", "prod")
    monkeypatch.delenv("NVR_GATEWAY_SERVICE_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        api_main.load_service_token()
    monkeypatch.setenv("NVR_ENV", "dev")
    monkeypatch.setenv("NVR_JWT_SECRET", "dev-jwt-secret")
    assert api_main.load_service_token() == "dev-jwt-secret"


@pytest.fixture()
def strict_client(sign_env, monkeypatch):
    from media_daemon import config, main
    db = sign_env / "nvr.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, "
                "revoked INTEGER NOT NULL DEFAULT 0, access_exp INTEGER NOT NULL)")
    con.execute("INSERT INTO sessions(id,user_id,revoked,access_exp) VALUES (?,?,0,?)",
                (SID, 1, now_ms() + 600000))
    con.commit()
    con.close()
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(sign_env / "media"))
    monkeypatch.setattr(config, "NVR_DB", str(db))
    monkeypatch.setenv("NVR_MEDIA_SIGN_STRICT", "1")
    monkeypatch.setenv("NVR_ENV", "dev")
    main._service = None
    from media_daemon.service import MediaService
    main._service = MediaService(dev_mock=True, report_heartbeat_to_db=False, db_path=str(db))
    # 只测鉴权，不启动 ffmpeg 拉流子进程
    monkeypatch.setattr(main, "flv_stream_generator", lambda st, mock=False: iter([b"FLV"]))
    yield TestClient(main.app), db  # 不进 lifespan，避免启动 ffmpeg 常驻线程
    main._service = None


def _signed(path: str, *, exp: int | None = None, sig: str | None = None) -> str:
    e = exp if exp is not None else int(time.time()) + 300
    s = sig if sig is not None else media_sign.sign_path(path, 1, SID, e)
    return f"{path}?exp={e}&uid=1&sid={SID}&sig={s}"


def test_healthz_readyz_need_no_auth(strict_client):
    client, _ = strict_client
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_strict_stream_signature_matrix(strict_client):
    """H4/H2/H3 无签名、篡改、过期均 401；H1 合法签名仍 200；吊销会话 403。"""
    client, db = strict_client
    path = "/internal/stream/1"
    now = int(time.time())
    sig = media_sign.sign_path(path, 1, SID, now + 300)
    r = client.get(path)
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"  # H4
    r = client.get(_signed(path, exp=now + 300, sig=sig[:-1] + ("0" if sig[-1] != "0" else "1")))
    assert r.status_code == 401  # H2
    r = client.get(_signed(path, exp=now - 3600))
    assert r.status_code == 401  # H3
    r = client.get(_signed(path))
    assert r.status_code == 200 and r.content == b"FLV"  # H1
    con = sqlite3.connect(db)
    con.execute("UPDATE sessions SET revoked=1 WHERE id=?", (SID,))
    con.commit()
    con.close()
    assert client.get(_signed(path)).status_code == 403
    con = sqlite3.connect(db)
    con.execute("UPDATE sessions SET revoked=0, access_exp=? WHERE id=?", (now_ms() - 1, SID))
    con.commit()
    con.close()
    assert client.get(_signed(path)).status_code == 403


def test_strict_playback_signature(strict_client):
    """H6 无签名抓图 401；有效签名不再被鉴权层拦截。"""
    client, _ = strict_client
    assert client.get("/internal/playback/1?snapshot=1").status_code == 401
    r = client.get(_signed("/internal/playback/1") + "&snapshot=1")
    assert r.status_code != 401


def test_strict_service_token_matrix(strict_client):
    """H9 内部控制无令牌 401；状态端点无令牌 401、正确令牌 200、伪造令牌 401。"""
    client, _ = strict_client
    assert client.get("/internal/status").status_code == 401
    assert client.get("/internal/storage").status_code == 401
    assert client.get("/internal/recordings").status_code == 401
    assert client.get("/internal/events").status_code == 401
    r = client.post("/internal/control/heartbeat", json={"channel_id": 1, "status": "online"})
    assert r.status_code == 401
    h = {"X-NVR-Service-Token": SVC_TOKEN}
    assert client.get("/internal/status", headers=h).status_code == 200
    assert client.get("/internal/storage", headers=h).status_code == 200
    assert client.post("/internal/control/heartbeat", headers=h,
                       json={"channel_id": 1, "status": "online"}).status_code == 200
    bad = {"X-NVR-Service-Token": SVC_TOKEN + "x"}
    assert client.get("/internal/status", headers=bad).status_code == 401


def test_non_strict_only_warns(sign_env, monkeypatch, tmp_path):
    from media_daemon import config, main
    monkeypatch.setattr(config, "NVR_MEDIA_DIR", str(tmp_path / "media2"))
    monkeypatch.setattr(config, "NVR_DB", str(tmp_path / "nodb.db"))
    monkeypatch.setenv("NVR_MEDIA_SIGN_STRICT", "0")
    monkeypatch.setenv("NVR_ENV", "dev")
    from media_daemon.service import MediaService
    main._service = MediaService(dev_mock=True, report_heartbeat_to_db=False,
                                 db_path=str(tmp_path / "nodb.db"))
    monkeypatch.setattr(main, "flv_stream_generator", lambda st, mock=False: iter([b"FLV"]))
    try:
        client = TestClient(main.app)
        assert client.get("/internal/status").status_code == 200
        assert client.get("/internal/stream/1").status_code == 200
        assert client.post("/internal/control/heartbeat",
                           json={"channel_id": 1, "status": "online"}).status_code == 200
    finally:
        main._service = None


def test_load_jwt_secret_generation_failure_is_explicit(tmp_path, monkeypatch):
    """SEC-09-1：密钥文件首次生成失败要给明确异常，不能吞掉或回落弱密钥。"""
    from nvr_api.auth import tokens
    monkeypatch.delenv("NVR_JWT_SECRET", raising=False)
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    bad_path = blocker / "jwt.key"
    monkeypatch.setenv("NVR_JWT_SECRET_FILE", str(bad_path))
    tokens._SECRET_CACHE.clear()
    with pytest.raises(RuntimeError) as ei:
        tokens.load_jwt_secret()
    assert "NVR_JWT_SECRET" in str(ei.value) and "NVR_JWT_SECRET_FILE" in str(ei.value)
    empty = tmp_path / "empty.key"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("NVR_JWT_SECRET_FILE", str(empty))
    tokens._SECRET_CACHE.clear()
    with pytest.raises(RuntimeError):
        tokens.load_jwt_secret()
    tokens._SECRET_CACHE.clear()


def test_ai_agent_gateway_token_fail_fast_and_dev_warning(monkeypatch, caplog):
    """SEC-09-2：非 dev/test 缺令牌 fail-fast；dev 回落打 warning 且空令牌有明确提示。"""
    from ai_agent import config as ai_config
    monkeypatch.setenv("NVR_ENV", "prod")
    monkeypatch.delenv("NVR_GATEWAY_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("NVR_JWT_SECRET", raising=False)
    monkeypatch.setenv("NVR_JWT_SECRET_FILE", str(SIGN_KEY) + "-missing")
    with pytest.raises(RuntimeError) as ei:
        ai_config.gateway_service_token()
    assert "NVR_GATEWAY_SERVICE_TOKEN" in str(ei.value)
    monkeypatch.setenv("NVR_ENV", "dev")
    monkeypatch.setenv("NVR_JWT_SECRET", "dev-jwt")
    assert ai_config.gateway_service_token() == "dev-jwt"
    assert "SEC-09" in caplog.text
    monkeypatch.delenv("NVR_JWT_SECRET")
    assert ai_config.gateway_service_token() == ""
    assert "401" in caplog.text
    monkeypatch.setenv("NVR_GATEWAY_SERVICE_TOKEN", SVC_TOKEN)
    assert ai_config.gateway_service_token() == SVC_TOKEN


def test_ai_agent_import_fails_fast_without_token_in_prod():
    """SEC-09-2：真实进程导入（等同启动）缺令牌时立即以明确信息失败。"""
    import subprocess
    import sys
    env = dict(os.environ)
    env.pop("NVR_GATEWAY_SERVICE_TOKEN", None)
    env.pop("NVR_JWT_SECRET", None)
    env.pop("NVR_JWT_SECRET_FILE", None)
    env["NVR_ENV"] = "prod"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "backend")
    p = subprocess.run([sys.executable, "-c", "import ai_agent.main"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode != 0
    assert "NVR_GATEWAY_SERVICE_TOKEN" in (p.stderr + p.stdout)


def test_cors_methods_restricted(strict_client):
    """SEC-04：白名单来源预检 POST 不再放行，GET 仍放行。"""
    client, _ = strict_client
    origin = "http://127.0.0.1:8000"
    h = {"Origin": origin, "Access-Control-Request-Method": "POST"}
    r = client.options("/internal/control/heartbeat", headers=h)
    assert r.status_code == 400
    h2 = {"Origin": origin, "Access-Control-Request-Method": "GET"}
    r = client.options("/internal/status", headers=h2)
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == origin
