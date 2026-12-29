"""子码流转 HTTP-FLV 流式分发（供浏览器 flv.js 消费，FR-02）。

说明：仅预览链路允许转封装/转码为 FLV（H.264+aac）以兼容 flv.js；
主码流录像链路严格 -c copy（见 recorder/ffmpeg_writer.py）。
"""
from __future__ import annotations

import subprocess
from collections.abc import Iterator

from media_daemon import config
from media_daemon.device_access.base import ChannelState
from media_daemon.device_access.mock_source import mock_video_input


def build_flv_command(channel: ChannelState, *, mock: bool = False) -> list[str]:
    """构造输出 FLV 到 stdout 的 ffmpeg 命令。"""
    if mock or not channel.sub_stream_url:
        # 模拟子码流：优先真实视频素材循环，缺失时回退 lavfi testsrc2
        video_input = mock_video_input(channel.channel_id)
        if video_input is None:
            video_input = [
                "-re", "-f", "lavfi", "-i",
                f"testsrc2=size={config.MOCK_VIDEO_SIZE}:rate={config.MOCK_FPS}",
            ]
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            *video_input,
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p", "-g", "30",
            "-f", "flv", "pipe:1",
        ]
        return cmd
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-rtsp_transport", "tcp", "-i", channel.sub_stream_url,
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-g", "30",
        "-c:a", "aac", "-ar", "8000",
        "-f", "flv", "pipe:1",
    ]


def flv_stream_generator(channel: ChannelState, *, mock: bool = False,
                         chunk_size: int = 64 * 1024) -> Iterator[bytes]:
    """按块产出 FLV 字节流；客户端断开时终止 ffmpeg 子进程，避免僵尸进程。"""
    cmd = build_flv_command(channel, mock=mock)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    )
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1)
        if proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass
