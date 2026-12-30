"""子码流转 HTTP-FLV 流式分发（供浏览器 flv.js 消费，FR-02）。

说明：仅预览链路允许转封装/转码为 FLV（H.264+aac）以兼容 flv.js；
主码流录像链路严格 -c copy（见 recorder/ffmpeg_writer.py）。
"""
from __future__ import annotations

import logging
import queue
import subprocess
import threading
from collections.abc import Iterator

from media_daemon import config
from media_daemon.device_access.base import ChannelState
from media_daemon.device_access.mock_source import mock_video_input

logger = logging.getLogger(__name__)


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
    """按块产出 FLV 字节流；客户端断开时终止 ffmpeg 子进程，避免僵尸进程。

    读取放在独立线程 + 有界队列：ASGI 线程仅做短超时 get，客户端断开时
    finally 会立刻 terminate 子进程并释放阻塞在 stdout.read() 的读取线程，
    避免长连接/中途断开耗尽 Starlette 的 anyio 线程池。
    """
    cmd = build_flv_command(channel, mock=mock)
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
    )
    chunks: queue.Queue[bytes | None] = queue.Queue(maxsize=8)
    stop = threading.Event()

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            while not stop.is_set():
                chunk = proc.stdout.read(chunk_size)
                if not chunk:
                    break
                while not stop.is_set():
                    try:
                        chunks.put(chunk, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        except OSError:
            pass
        finally:
            if not stop.is_set():
                try:
                    chunks.put_nowait(None)
                except queue.Full:
                    pass

    reader = threading.Thread(target=_reader, daemon=True,
                              name=f"flv-reader-{channel.channel_id}")
    reader.start()
    try:
        while True:
            try:
                chunk = chunks.get(timeout=0.2)
            except queue.Empty:
                if stop.is_set():
                    break
                continue
            if chunk is None:
                break
            yield chunk
        if proc.poll() is not None and proc.poll() != 0 and proc.stderr:
            err = proc.stderr.read(2048).decode("utf-8", "replace").strip()
            if err:
                logger.warning("FLV 转发提前退出 channel=%s rc=%s: %s",
                               channel.channel_id, proc.returncode, err[-500:])
    finally:
        stop.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1)
        for pipe in (proc.stdout, proc.stderr):
            if pipe:
                try:
                    pipe.close()
                except OSError:
                    pass
