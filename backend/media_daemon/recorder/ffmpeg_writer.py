"""★ FFmpeg 主码流 copy 转封装 MP4 分片（绝不重编码，M3 录像零丢帧核心）。

硬约束：
  - 输出参数强制 `-c copy`（音视频均直拷比特流），禁止出现任何 `-c:v/-c:a libx264` 等编码参数。
  - 使用 segment muxer 按 segment_time 切分独立可索引 MP4 文件，掉电后已落盘分片可播放。
  - 仅主码流录像用 copy；预览/回放按需可另设转码（见 stream_dist）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from media_daemon import config
from media_daemon.device_access.base import DeviceSource
from media_daemon.device_access.mock_source import MockStreamProducer, build_mock_ffmpeg_cmd


def build_copy_command(
    input_args: list[str],
    out_pattern: str | Path,
    segment_sec: int | None = None,
) -> list[str]:
    """构造纯 copy 转封装命令（不含任何重编码参数）。

    input_args 示例：
      真实 RTSP: ["-rtsp_transport", "tcp", "-i", "rtsp://..."]
      模拟源:    ["-f", "mpegts", "-i", "pipe:0"]
    """
    seg = int(segment_sec or config.SEGMENT_DURATION_SEC)
    if seg < 1:
        raise ValueError("segment_sec 必须 >= 1")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    cmd += list(input_args)
    cmd += [
        "-map", "0:v:0?", "-map", "0:a:0?",
        "-c", "copy",                     # ★ 绝对不重编码
        "-f", "segment",
        "-segment_time", str(seg),
        "-segment_format", "mp4",
        "-reset_timestamps", "1",
        "-segment_start_number", "0",
        str(out_pattern),
    ]
    # 自我守卫：命令中禁止出现任何编码器
    for forbidden in ("libx264", "libx265", "libvpx", "mpeg4", "h264_nvenc"):
        if forbidden in cmd:
            raise AssertionError(f"录像命令禁止重编码: {forbidden}")
    return cmd


class CopySegmentRecorder:
    """管理单路通道的 copy 录像子进程；start/stop 幂等，fail-safe。"""

    def __init__(self, channel_id: int, source: DeviceSource, *, segment_sec: int | None = None):
        self.channel_id = int(channel_id)
        self.source = source
        self.segment_sec = int(segment_sec or config.SEGMENT_DURATION_SEC)
        self.out_dir = config.channel_dir(self.channel_id)
        self.out_pattern = str(self.out_dir / "seg_%04d.mp4")
        self._proc: subprocess.Popen | None = None

    def start(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        cmd = build_copy_command(self.source.input_args(), self.out_pattern, self.segment_sec)
        stdin_target = self.source.stdin_pipe if self.source.stdin_pipe is not None else subprocess.DEVNULL
        self._proc = subprocess.Popen(
            cmd, stdin=stdin_target, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        return self._proc

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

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
        if proc.stderr:
            try:
                proc.stderr.close()
            except OSError:
                pass

    def command(self) -> list[str]:
        """供自测/审计查看实际执行的 copy 命令（不含凭据明文）。"""
        return build_copy_command(self.source.input_args(), self.out_pattern, self.segment_sec)


def record_mock_segments(
    channel_id: int,
    *,
    duration_sec: float = 7.0,
    segment_sec: int = 2,
    out_dir: str | Path | None = None,
) -> list[Path]:
    """dev/test 闭环辅助：模拟源 -> copy 转封装 -> 返回生成的 MP4 分片列表。

    仅用于自测/开发模拟；生产由 RecorderManager 常驻运行。
    """
    target_dir = Path(out_dir) if out_dir else config.channel_dir(channel_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    out_pattern = str(target_dir / "seg_%04d.mp4")
    producer = subprocess.Popen(
        build_mock_ffmpeg_cmd(duration_sec=duration_sec),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
    )
    cmd = build_copy_command(["-f", "mpegts", "-i", "pipe:0"], out_pattern, segment_sec)
    consumer = subprocess.Popen(
        cmd, stdin=producer.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    if producer.stdout:
        producer.stdout.close()  # 由 consumer 持有读端
    try:
        consumer.wait(timeout=max(30, duration_sec * 4))
    except subprocess.TimeoutExpired:
        consumer.kill()
        consumer.wait(timeout=3)
    finally:
        if producer.poll() is None:
            producer.terminate()
            try:
                producer.wait(timeout=3)
            except subprocess.TimeoutExpired:
                producer.kill()
                producer.wait(timeout=2)
        for s in (producer.stderr, consumer.stderr):
            if s:
                try:
                    s.close()
                except OSError:
                    pass
    return sorted(target_dir.glob("seg_*.mp4"))
