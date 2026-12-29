"""ai_agent FastAPI app（AI 编排独立进程，端口 8002）。

★ 进程资源隔离说明（对齐 MVP-02 §2.1 / §2.5）：
  - 独立 systemd Unit / 低优先级用户 / cgroup：Nice=10、CPUWeight=100、IOWeight=50、
    MemoryMax=1G（目标）、Restart=always；对媒体目录无写权限。
  - systemd/ 目录由主理人统一维护，本文件不创建/修改该目录。
  - 绝不直连 SQLite / 设备 / 媒体目录；所有受控执行只经 tool_client → nvr_api.tool_gateway。

启动：
  uvicorn ai_agent.main:app --host 127.0.0.1 --port 8002
  （PYTHONPATH 需包含 project/backend）
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ai_agent import config
from ai_agent.chat_api.routes import router as chat_router
from shared.schemas.api import ApiResponse
from shared.utils import new_request_id, now_ms

# SEC-09：启动期校验服务令牌，避免生产缺令牌时工具调用静默 401
config.gateway_service_token()

app = FastAPI(title="AI-NVR ai-agent", version="0.1.0")
app.include_router(chat_router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
    """全局异常兜底：返回统一错误结构，禁止暴露堆栈/路径/SQL（MVP-02 §9.1）。"""
    resp = ApiResponse.err("INTERNAL_ERROR", request_id=new_request_id(), ts=now_ms())
    return JSONResponse(status_code=resp.http_status, content=resp.model_dump())
