"""media_daemon FastAPI app（录像主链路独立进程，端口 8001）。

★ 进程资源隔离说明（对齐 MVP-02 §2.1 / §2.5）：
  - 本进程独立的 systemd Unit / PID / 系统用户，最高优先级：
      CPUWeight=800、IOWeight=800、Nice=-5、ionice -c1；独占媒体目录读写。
  - 建议 `KillMode=control-group`，确保停止/重启时 ffmpeg 子进程随主进程一并回收
    （Windows 无进程组级联回收，开发态需用 /internal/control/stop_record 优雅停录）。
  - systemd/ 目录由主理人统一维护，本文件不创建/修改该目录。
  - 绝不 import ai_agent，绝不调用任何 AI 组件；AI 崩溃/超时本进程零影响（M3/FR-07）。

★ /internal/* 响应契约（与 nvr_api.tool_gateway.media_client 实际读取方式对齐）：
  - status / storage / recordings / events / control 直接返回**裸数据对象**（无 ApiResponse 包裹），
    例如 /internal/status 返回 {"total","online","offline","channels":[...]}，
    因为 nvr_api 侧按 `data.get("channels")` / `data.get("segments")` 顶层键读取；
  - stream 为 FLV 流式响应、playback 为 MP4 Range/JPEG 二进制响应。

启动：
  uvicorn media_daemon.main:app --host 127.0.0.1 --port 8001
  （PYTHONPATH 需包含 project/backend）
"""
from __future__ import annotations

import hmac
import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from media_daemon import config
from media_daemon.event_collector import EventSimulator
from media_daemon.playback_svc import capture_frame, range_file_response, resolve_playback_file
from media_daemon.service import MediaService
from media_daemon.stream_dist import flv_stream_generator
from shared.media_sign import (
    load_internal_service_token, strict_media_auth, verify_path_sig,
)
from shared.utils import now_ms

logger = logging.getLogger("media_daemon.auth")

_service: MediaService | None = None
_simulator: EventSimulator | None = None


def get_service() -> MediaService:
    global _service
    if _service is None:
        _service = MediaService()
    return _service


@asynccontextmanager
async def lifespan(_app: FastAPI):
    svc = get_service()
    if config.NVR_ENV == "dev":
        svc.start_all()
        global _simulator
        _simulator = EventSimulator(svc.db_path, [s.channel_id for s in svc.registry.all()])
        _simulator.start()
    yield
    if _simulator:
        _simulator.stop()
    svc.stop_all()


app = FastAPI(title="AI-NVR media-daemon", version="0.1.0", lifespan=lifespan)


def _cors_origins() -> list[str]:
    """浏览器预览/回放为跨端口请求（前端 :8000 或 :5173 → 媒体 :8001），需显式放行来源。

    仅影响浏览器同源策略；/internal/* 已按端点分别做签名 URL / 服务令牌校验
    （严格模式由 NVR_MEDIA_SIGN_STRICT 控制），仍严禁把媒体端口暴露到公网
    （见安全复核 SEC-01/SEC-02）。
    可用 NVR_CORS_ORIGINS（逗号分隔）覆盖部署时的实际前端来源。
    """
    raw = os.environ.get("NVR_CORS_ORIGINS", "")
    if raw.strip():
        return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    return [
        "http://127.0.0.1:8000", "http://localhost:8000",
        "http://127.0.0.1:5173", "http://localhost:5173",
    ]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    # SEC-04：浏览器面只放行 GET/OPTIONS；控制面（POST /internal/control/*）仅服务端令牌可达
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["Range", "Content-Type"],
    expose_headers=["Content-Length", "Content-Range", "Accept-Ranges", "X-Channel-Id"],
)


# ---------------- SEC-01/SEC-02 鉴权依赖（唯一真源 shared.media_sign） ----------------
class MediaAuthError(Exception):
    """严格模式下的鉴权失败；统一 JSON 错误体，不回显堆栈/密钥/路径细节。"""

    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        super().__init__(code)


@app.exception_handler(MediaAuthError)
async def _media_auth_error_handler(_request: Request, exc: MediaAuthError):
    return JSONResponse(status_code=exc.status_code,
                        content={"code": exc.code, "status": "REJECTED",
                                 "message": "内部媒体面凭据无效或已过期",
                                 "ts": now_ms()})


def _warn_or_deny(kind: str, reason: str, status_code: int = 401,
                  code: str = "UNAUTHORIZED") -> None:
    """非严格模式（dev/test 默认）只告警不拒绝；严格模式统一拒绝。"""
    if strict_media_auth():
        raise MediaAuthError(status_code, code)
    logger.warning("media_auth_non_strict kind=%s reason=%s", kind, reason)


def _session_active(sid: str, uid: str) -> bool:
    """只读连接校验签名 URL 对应的登录会话仍有效（不写库、不触碰其它表）。"""
    db = config.NVR_DB
    if not db or db == ":memory:":
        return False
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    con = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        row = con.execute(
            "SELECT 1 FROM sessions WHERE id=? AND user_id=? AND revoked=0 AND access_exp>?",
            (sid, int(uid), now_ms()),
        ).fetchone()
        return row is not None
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.warning("media_auth_session_lookup_failed reason=%s", type(exc).__name__)
        return False
    finally:
        if con is not None:
            con.close()


def require_signed_url(request: Request) -> None:
    """浏览器直连端点：校验 exp/uid/sid/sig + sessions 有效性。"""
    q = request.query_params
    uid, sid, exp, sig = q.get("uid"), q.get("sid"), q.get("exp"), q.get("sig")
    ok, reason = verify_path_sig(request.url.path, uid, sid, exp, sig,
                                 now_sec=int(time.time()))
    if not ok:
        _warn_or_deny("signature", reason)
        return
    if strict_media_auth() and not _session_active(str(sid), str(uid)):
        _warn_or_deny("session", "session_invalid", 403, "FORBIDDEN")


def require_service_token(request: Request) -> None:
    """服务端内部端点：X-NVR-Service-Token 必须与共享令牌一致。"""
    expected = load_internal_service_token()
    got = request.headers.get("X-NVR-Service-Token", "")
    if not expected or not hmac.compare_digest(got, expected):
        _warn_or_deny("service_token", "missing_or_invalid")


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "process": "media_daemon",
        "ai_dependency": False,
        "env": config.NVR_ENV,
        "ts": now_ms(),
    }


@app.get("/readyz")
def readyz() -> dict[str, Any]:
    return {"ready": True, "process": "media_daemon", "ts": now_ms()}


# ---------------- §协作契约 /internal/* ----------------
@app.get("/internal/status", dependencies=[Depends(require_service_token)])
def internal_status() -> dict[str, Any]:
    """返回 {total, online, offline, channels:[...]}（对齐 MVP-02 §8.5 device.status）。"""
    return get_service().status()


@app.get("/internal/storage", dependencies=[Depends(require_service_token)])
def internal_storage() -> dict[str, Any]:
    """返回 {capacity_gb, free_gb, usable_record_hours, warning, ...}。"""
    return get_service().storage()


@app.get("/internal/recordings", dependencies=[Depends(require_service_token)])
def internal_recordings(
    channel_id: int | None = Query(default=None, ge=1),
    start: int | None = Query(default=None, ge=0),
    end: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    """录像分片索引查询（record.query 基座）；返回 {segments:[...], total}。"""
    return get_service().recordings(channel_id=channel_id, start=start, end=end)


@app.get("/internal/stream/{channel_id}", dependencies=[Depends(require_signed_url)])
def internal_stream(channel_id: int, request: Request) -> StreamingResponse:
    """子码流 HTTP-FLV 预览分发（preview.open 基座）。"""
    svc = get_service()
    st = svc.registry.get(channel_id)
    if st is None:
        raise HTTPException(status_code=404, detail=f"未找到 {channel_id} 号通道")
    if st.status != "online":
        raise HTTPException(status_code=409, detail=f"{channel_id} 号通道当前离线")
    return StreamingResponse(
        flv_stream_generator(st, mock=svc._use_mock(st)),
        media_type="video/x-flv",
        headers={"Cache-Control": "no-store", "X-Channel-Id": str(channel_id)},
    )


@app.get("/internal/playback/{channel_id}", dependencies=[Depends(require_signed_url)])
def internal_playback(
    channel_id: int,
    request: Request,
    start: int | None = Query(default=None, ge=0),
    end: int | None = Query(default=None, ge=0),
    snapshot: bool = Query(default=False),
    download: bool = Query(default=False),
) -> Response:
    """HTTP Range 回放 / 片段 MP4 下载 / 抓图（playback.open & FR-04 基座）。"""
    svc = get_service()
    if svc.registry.get(channel_id) is None:
        raise HTTPException(status_code=404, detail=f"未找到 {channel_id} 号通道")
    if snapshot:
        jpeg = capture_frame(channel_id, start)
        if not jpeg:
            raise HTTPException(status_code=404, detail="该时间段无可用录像帧")
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})
    path = resolve_playback_file(channel_id, start, end)
    if path is None:
        raise HTTPException(status_code=404, detail="该时间段无可用录像分片")
    name = f"ch{channel_id}_{start or 0}.mp4" if download else None
    return range_file_response(path, request, media_type="video/mp4", download_name=name)


@app.get("/internal/events", dependencies=[Depends(require_service_token)])
def internal_events(
    start: int | None = Query(default=None, ge=0),
    end: int | None = Query(default=None, ge=0),
    channel_ids: str | None = Query(default=None, description="逗号分隔的通道号"),
) -> dict[str, Any]:
    """事件查询（event.query 基座）；返回 {events:[...], total}。"""
    cids = [int(x) for x in channel_ids.split(",") if x.strip().isdigit()] if channel_ids else None
    return get_service().events(start=start, end=end, channel_ids=cids)


@app.post("/internal/control/{action}", dependencies=[Depends(require_service_token)])
async def internal_control(action: str, request: Request) -> Response:
    """内部运维/测试控制：start_record/stop_record/heartbeat/emit_event/reload_channels/cleanup…

    ★ 必须 `run_in_threadpool` 执行同步的 service.control()：
      控制动作里含 ffmpeg 启停、文件删除、心跳写库等同步阻塞调用；若直接在事件循环里跑，
      一旦 DB 被 nvr_api 的写事务占用（BEGIN IMMEDIATE），就会卡死整个事件循环，
      连带 /healthz、/internal/status、预览/回放全部无响应（违反「心跳失败不影响录像主链路」）。
      放入线程池后：阻塞只发生在该 worker 线程，事件循环保持可用。
    """
    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    result = await run_in_threadpool(get_service().control, action, payload)
    if not result.get("ok") and result.get("reason") == "UNKNOWN_ACTION":
        return JSONResponse(status_code=400,
                            content={"code": "INVALID_PARAM",
                                     "message": f"未知控制动作: {action}"})
    return JSONResponse(content=result)

