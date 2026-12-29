"""media_daemon 进程配置（全部可通过环境变量覆盖；数值为目标/估算）。"""
from __future__ import annotations

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

# 运行环境：dev 使用 ffmpeg 模拟测试源（无需真实 IPC）
NVR_ENV = os.environ.get("NVR_ENV", "dev")

# SQLite 路径（仅读写 channels 心跳 / events / record_plans，不触碰 AI 域表）
NVR_DB = os.environ.get("NVR_DB", str(BACKEND_DIR / "nvr.db"))

# 媒体存储根目录（media-daemon 独占读写，AI 用户无写权限）
NVR_MEDIA_DIR = os.environ.get("NVR_MEDIA_DIR", str(PROJECT_DIR / "dev_media"))

# 单个 MP4 分片时长（秒，目标/估算）；2~5s 兼顾掉电保护与索引粒度
SEGMENT_DURATION_SEC = int(os.environ.get("NVR_SEGMENT_SEC", "3"))

# 磁盘占用上限（GB，估算）；超过即按最旧分片循环覆盖
MEDIA_MAX_GB = float(os.environ.get("NVR_MEDIA_MAX_GB", "2.0"))

# 满盘告警余量阈值（比例，对齐 system_configs.storage.warning_free_ratio）
WARNING_FREE_RATIO = float(os.environ.get("NVR_STORAGE_WARNING_RATIO", "0.10"))

# 默认估算码率（kbps/路，仅无历史分片时用于剩余可录时长估算）
DEFAULT_BITRATE_KBPS = float(os.environ.get("NVR_DEFAULT_BITRATE_KBPS", "1024"))

# 模拟源参数（dev/test 用；优先真实视频素材循环，缺失时回退 ffmpeg lavfi testsrc2 + sine）
MOCK_VIDEO_SIZE = os.environ.get("NVR_MOCK_SIZE", "320x240")
MOCK_FPS = int(os.environ.get("NVR_MOCK_FPS", "15"))
MOCK_VIDEO_FILE = os.environ.get("NVR_MOCK_VIDEO_FILE") or str(
    Path(__file__).resolve().parent / "mock_assets" / "vtest.mp4"
)

# 流/回放鉴权 URL 有效期（秒，目标）
STREAM_URL_TTL_SEC = int(os.environ.get("NVR_STREAM_URL_TTL", "300"))

# 进程监听
HOST = os.environ.get("NVR_MEDIA_HOST", "127.0.0.1")
PORT = int(os.environ.get("NVR_MEDIA_PORT", "8001"))


def media_root() -> Path:
    p = Path(NVR_MEDIA_DIR)
    p.mkdir(parents=True, exist_ok=True)
    return p


def channel_dir(channel_id: int) -> Path:
    p = media_root() / f"ch_{int(channel_id)}"
    p.mkdir(parents=True, exist_ok=True)
    return p
