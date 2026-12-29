"""dev/test 模拟流源：用 ffmpeg lavfi 生成 H.264/AAC MPEG-TS 主码流。

用途：无真实 IPC 时跑通「主码流 -> recorder copy 转封装 MP4 分片」闭环。
注意：编码只发生在「模拟 IPC 侧」，recorder 侧永远 -c copy，不重编码（M3 零丢帧）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from media_daemon import config
from media_daemon.device_access.base import DeviceSource


def mock_video_input(channel_id: int | None = None, *, fps: int | None = None) -> list[str] | None:
    """模拟真实视频素材的 ffmpeg 输入参数组；素材不存在时返回 None，由调用方回退 testsrc2。

    `-re` 与 `-stream_loop -1` 均置于 `-i` 之前，按素材原生帧率实时循环，
    避免 100x 超速产流写满磁盘；`-ss` 置于 `-i` 前做快速定位，按通道错峰
    （(channel_id - 1) * 7 秒）让多路模拟画面不同步。fps 仅为兼容签名保留，
    素材以原生帧率回放。
    """
    path = Path(config.MOCK_VIDEO_FILE)
    if not path.is_file():
        return None
    offset = max(0, (int(channel_id or 1) - 1) * 7)
    return ["-re", "-stream_loop", "-1", "-ss", str(offset), "-i", str(path)]


def build_mock_ffmpeg_cmd(
    *, size: str | None = None, fps: int | None = None,
    duration_sec: float | None = None, realtime: bool = False,
    channel_id: int | None = None,
) -> list[str]:
    """生成模拟 IPC 的 ffmpeg 命令：真实视频素材循环（缺失回退 testsrc2）+ sine -> H.264/AAC MPEG-TS stdout。"""
    re_flag = ["-re"] if realtime else []  # 常驻模拟按真实时间产流，否则 lavfi 会 100x 超速写满磁盘
    video_input = mock_video_input(channel_id, fps=fps)
    if video_input is None:
        video_input = [
            *re_flag, "-f", "lavfi", "-i",
            f"testsrc2=size={size or config.MOCK_VIDEO_SIZE}:rate={fps or config.MOCK_FPS}",
        ]
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        *video_input,
        *re_flag, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-g", "30", "-x264-params", "keyint=30:min-keyint=30:scenecut=0",
        "-c:a", "aac", "-b:a", "32k",
        "-f", "mpegts",
    ]
    if duration_sec is not None:
        cmd.extend(["-t", str(duration_sec)])
    cmd.append("pipe:1")
    return cmd


class _PipeDeviceSource(DeviceSource):
    def __init__(self, pipe: Any):
        self._pipe = pipe

    def input_args(self) -> list[str]:
        return ["-f", "mpegts", "-i", "pipe:0"]

    @property
    def stdin_pipe(self):
        return self._pipe


class MockStreamProducer:
    """管理一个 ffmpeg 模拟源进程，向 recorder 提供实时 MPEG-TS 比特流。"""

    def __init__(self, channel_id: int, *, size: str | None = None, fps: int | None = None):
        self.channel_id = int(channel_id)
        self.size = size
        self.fps = fps
        self._proc: subprocess.Popen | None = None

    def start(self) -> DeviceSource:
        if self._proc is not None and self._proc.poll() is None:
            return _PipeDeviceSource(self._proc.stdout)
        cmd = build_mock_ffmpeg_cmd(size=self.size, fps=self.fps, realtime=True,
                                    channel_id=self.channel_id)
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        )
        return _PipeDeviceSource(self._proc.stdout)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None
