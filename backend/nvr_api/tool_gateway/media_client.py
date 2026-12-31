"""media_daemon 内部 REST 客户端 + 短时效 HMAC 签名 URL（跨进程协作契约）。

失败时返回明确错误码 TOOL_TIMEOUT（含 upstream 明细），绝不崩溃主服务。
"""
from __future__ import annotations

import os
import time
from typing import Any

import httpx

from nvr_api.common import NvrError
from shared.media_sign import (
    load_internal_service_token, load_media_sign_key, sign_path,
)

DEFAULT_MEDIA_URL = "http://127.0.0.1:8001"
DEFAULT_AI_URL = "http://127.0.0.1:8002"


def media_url() -> str:
    """容器内服务端调用 media_daemon 的地址（compose 下为服务名）。"""
    return os.environ.get("NVR_MEDIA_URL", DEFAULT_MEDIA_URL).rstrip("/")


def media_public_url() -> str:
    """返回给浏览器的签名媒体地址；未配置时回退 media_url，保持本地单进程行为不变。"""
    return os.environ.get("NVR_MEDIA_PUBLIC_URL") or media_url()


def ai_url() -> str:
    return os.environ.get("NVR_AI_URL", DEFAULT_AI_URL).rstrip("/")


def _request(method: str, path: str, *, params: dict | None = None,
             json_body: dict | None = None, timeout: float = 5.0) -> Any:
    url = media_url() + path
    headers = {"X-NVR-Service-Token": load_internal_service_token()} if path.startswith("/internal/") else {}
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.request(method, url, params=params, json=json_body, headers=headers)
            r.raise_for_status()
            try:
                return r.json()
            except ValueError:
                return {"raw": r.text[:2000]}
    except httpx.TimeoutException:
        raise NvrError("TOOL_TIMEOUT", message="设备响应超时，请检查连接后重试",
                       details={"upstream": "media_daemon", "path": path}) from None
    except httpx.HTTPError as exc:
        raise NvrError("TOOL_TIMEOUT", message="媒体服务暂不可达，传统配置与审计不受影响",
                       details={"upstream": "media_daemon", "path": path,
                                "reason": type(exc).__name__}) from None


def get_status() -> Any:
    return _request("GET", "/internal/status")


def get_storage() -> Any:
    return _request("GET", "/internal/storage")


def get_recordings(channel_id: int, start: int, end: int) -> Any:
    return _request("GET", "/internal/recordings",
                    params={"channel_id": channel_id, "start": start, "end": end})


def get_events(start: int, end: int, channel_ids: list[int] | None = None) -> Any:
    params: dict[str, Any] = {"start": start, "end": end}
    if channel_ids:
        params["channel_ids"] = ",".join(str(x) for x in channel_ids)
    return _request("GET", "/internal/events", params=params)


def control(action: str, payload: dict[str, Any] | None = None) -> Any:
    return _request("POST", f"/internal/control/{action}", json_body=payload or {})


def sign_url(path: str, *, user_id: int, session_id: str,
             ttl_min: int = 5) -> tuple[str, int]:
    """生成短时效 HMAC 签名鉴权 URL（目标 5 min），防止未授权拉流。

    签名真源为 shared.media_sign（与 media_daemon 校验侧同源）；消息格式保持
    f"{path}|{uid}|{sid}|{exp}" 不变，已有签名 URL 语义兼容。
    """
    exp = int(time.time()) + ttl_min * 60
    if not load_media_sign_key():
        # dev 兼容：密钥文件尚未生成时沿用旧路径生成一次（绝不输出密钥内容）
        from nvr_api.auth.tokens import load_jwt_secret
        load_jwt_secret()
    sig = sign_path(path, user_id, session_id, exp)
    url = f"{media_public_url()}{path}?exp={exp}&uid={user_id}&sid={session_id}&sig={sig}"
    return url, exp * 1000


def stream_url(channel_id: int, *, user_id: int, session_id: str) -> dict[str, Any]:
    path = f"/internal/stream/{channel_id}"
    url, exp_ms = sign_url(path, user_id=user_id, session_id=session_id)
    return {"channel_id": channel_id, "flv_url": url, "expires_at": exp_ms}


def playback_url(channel_id: int, start: int, end: int,
                 *, user_id: int, session_id: str) -> dict[str, Any]:
    path = f"/internal/playback/{channel_id}"
    url, exp_ms = sign_url(path, user_id=user_id, session_id=session_id)
    return {"channel_id": channel_id, "playback_url": f"{url}&start={start}&end={end}",
            "expires_at": exp_ms, "time_range": {"start": start, "end": end}}


def _ai_chat_timeout() -> float:
    """对话超时（秒）：接入真实大模型时需大于模型推理耗时；可用 NVR_AI_CHAT_TIMEOUT 覆盖。"""
    try:
        return max(1.0, float(os.environ.get("NVR_AI_CHAT_TIMEOUT", "25")))
    except ValueError:
        return 25.0


def ai_chat(payload: dict[str, Any], timeout: float | None = None) -> Any:
    """转发对话请求到 ai_agent；不可达/超时抛 AI_UNAVAILABLE（E-09），传统 GUI 不受影响。"""
    url = ai_url() + "/agent/chat"
    t = _ai_chat_timeout() if timeout is None else timeout
    try:
        with httpx.Client(timeout=t) as client:
            r = client.post(url, json=payload)
            r.raise_for_status()
            return r.json()
    except (httpx.TimeoutException, httpx.HTTPError):
        raise NvrError("AI_UNAVAILABLE", details={"upstream": "ai_agent"}) from None


def _summary_timeout() -> float:
    """第二段摘要改写的超时（秒）：默认 2.5s，由 NVR_SUMMARY_TIMEOUT_SEC 覆盖。"""
    try:
        return max(0.5, float(os.environ.get("NVR_SUMMARY_TIMEOUT_SEC", "2.5")))
    except ValueError:
        return 2.5


def _post_ai_summary(path: str, payload: dict[str, Any],
                     timeout: float | None = None) -> dict[str, Any]:
    """第二段摘要类请求的统一转发：任何失败/超时都返回 {"ok": False, "reason": ...}，绝不抛错。"""
    url = ai_url() + path
    t = _summary_timeout() if timeout is None else timeout
    try:
        with httpx.Client(timeout=t) as client:
            r = client.post(url, json=payload)
            r.raise_for_status()
            body = r.json()
            return body if isinstance(body, dict) else {"ok": False, "reason": "error"}
    except httpx.TimeoutException:
        return {"ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
                "reason": "timeout"}
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "text": "", "provider": "", "model": "", "latency_ms": 0,
                "reason": "error"}


def ai_result_summary(payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """第二段：请 ai_agent 把受控回执事实改写成 1~2 句摘要。

    与回执链路解耦：任何失败/超时都返回 {"ok": False, "reason": ...}，绝不抛错，
    由调用方静默保留确定性模板摘要（P3 确定性兜底）。
    """
    return _post_ai_summary("/agent/result-summary", payload, timeout)


def ai_query_summary(payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """第二段：请 ai_agent 把查询结果事实包改写为一句结论（与回执链路完全解耦）。"""
    return _post_ai_summary("/agent/query-summary", payload, timeout)


def ai_insight_polish(payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """运营洞察润色（每日摘要 / 告警复核建议）：失败/超时返回 ok=False，绝不抛错。"""
    return _post_ai_summary("/agent/insights/polish", payload, timeout)


def ai_status(timeout: float = 1.5) -> dict[str, Any]:
    for path in ("/readyz", "/agent/status"):
        try:
            with httpx.Client(timeout=timeout) as client:
                r = client.get(ai_url() + path)
                if r.status_code < 500:
                    msg = "AI 助手就绪"
                    try:
                        body = r.json()
                        if isinstance(body, dict) and isinstance(body.get("message"), str) and body["message"]:
                            msg = body["message"]
                    except ValueError:
                        pass
                    return {"available": True, "degraded": False, "message": msg}
        except httpx.HTTPError:
            continue
    return {"available": False, "degraded": True,
            "message": "AI 助手正在恢复，录像与预览正常，您可继续使用传统界面"}


def ai_llm_stats(timeout: float = 1.5) -> dict[str, Any]:
    """读取 ai_agent /healthz 中的 llm 段（摘要/查询统计、token 用量、p95 延迟），失败返回空。"""
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(ai_url() + "/healthz")
            if r.status_code != 200:
                return {}
            body = r.json()
            llm = body.get("llm") if isinstance(body, dict) else None
            return llm if isinstance(llm, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}
