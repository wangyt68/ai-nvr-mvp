"""AI-NVR 后端控制面（nvr_api）。

按 MVP-02 契约实现：认证/会话、RBAC+通道数据范围、配置服务、只追加审计、
受控工具网关、高危 GUI 受控入口、指标看板与 FastAPI 主入口。
"""
from __future__ import annotations

import sys
from pathlib import Path

# 确保从任意工作目录启动 uvicorn / pytest 均可导入 shared/ 唯一真源（只读复用）
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))
