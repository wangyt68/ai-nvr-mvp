"""HTTP Range 回放 / 片段 MP4 下载 / 抓图（FR-04）。

所有切片合并仅用 `-c copy` concat 重封装，不重编码；Range 响应严格按 RFC 7233 处理。
"""
from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Iterator
from pathlib import Path

from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from media_daemon import config
from media_daemon.recorder.storage import index_segments


def _range_header(request: Request, file_size: int) -> tuple[int, int, bool]:
    """解析 Range 头，返回 (start, end_inclusive, is_partial)。非法范围返回完整文件。"""
    raw = request.headers.get("range", "")
    if not raw.startswith("bytes="):
        return 0, file_size - 1, False
    spec = raw[6:].split(",")[0].strip()
    try:
        if "-" in spec:
            a, b = spec.split("-", 1)
            if a == "" and b:
                n = int(b)
                start = max(0, file_size - n)
                end = file_size - 1
            else:
                start = int(a)
                end = min(file_size - 1, int(b)) if b else file_size - 1
        else:
            start, end = 0, file_size - 1
        if start < 0 or start > end or start >= file_size:
            return 0, file_size - 1, False
        return start, end, True
    except ValueError:
        return 0, file_size - 1, False


def range_file_response(
    path: str | Path, request: Request, *, media_type: str = "video/mp4",
    download_name: str | None = None,
) -> Response:
    """标准 HTTP Range 文件响应（支持 206 Partial Content）。"""
    p = Path(path)
    if not p.is_file():
        return Response(status_code=404)
    size = p.stat().st_size
    start, end, partial = _range_header(request, size)
    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
    }
    if download_name:
        headers["Content-Disposition"] = f'attachment; filename="{download_name}"'
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def _iter() -> Iterator[bytes]:
        with p.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                buf = f.read(min(64 * 1024, remaining))
                if not buf:
                    break
                remaining -= len(buf)
                yield buf

    return StreamingResponse(
        _iter(), status_code=206 if partial else 200, media_type=media_type, headers=headers
    )


def build_concat_playback(paths: list[str], *, out_dir: Path | None = None) -> Path:
    """将多个 MP4 分片按 -c copy concat 重封装为单个可播放 MP4（不重编码）。"""
    key = hashlib.sha1("|".join(paths).encode("utf-8")).hexdigest()[:16]
    target_dir = out_dir or (config.media_root() / "_playback_cache")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_file = target_dir / f"concat_{key}.mp4"
    if out_file.is_file() and out_file.stat().st_size > 0:
        return out_file
    list_file = target_dir / f"concat_{key}.txt"
    list_file.write_text(
        "".join(f"file '{p.replace(chr(92), '/')}'\n" for p in paths), encoding="utf-8"
    )
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c", "copy", "-movflags", "+faststart", str(out_file),
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    if r.returncode != 0 or not out_file.is_file():
        raise RuntimeError(f"concat playback failed: {r.stderr.decode('utf-8', 'replace')[:300]}")
    return out_file


def _cache_dir_from(base_dir: Path | None, channel_dir: Path | None) -> Path | None:
    if channel_dir is not None:
        return channel_dir.parent / "_playback_cache"
    if base_dir is not None:
        return base_dir / "_playback_cache"
    return None


def resolve_playback_file(channel_id: int, start: int | None = None,
                          end: int | None = None, *,
                          base_dir: str | Path | None = None,
                          channel_dir: str | Path | None = None) -> Path | None:
    """按时间区间定位回放文件：单分片直接返回，多分片 copy-concat 后返回。

    base_dir / channel_dir 仅为测试/多卷场景的可选覆盖，默认走 config.media_root()。
    """
    bdir = Path(base_dir) if base_dir is not None else None
    cdir = Path(channel_dir) if channel_dir is not None else None
    segs = index_segments(channel_id=channel_id, start=start, end=end,
                          base_dir=bdir, channel_dir=cdir)
    if not segs:
        return None
    if len(segs) == 1:
        return Path(segs[0].path)
    return build_concat_playback([s.path for s in segs],
                                 out_dir=_cache_dir_from(bdir, cdir))


def capture_frame(channel_id: int, at_ms: int | None = None, *,
                  base_dir: str | Path | None = None,
                  channel_dir: str | Path | None = None) -> bytes | None:
    """单帧抓图（JPEG），用于 FR-04；无分片时返回 None。"""
    bdir = Path(base_dir) if base_dir is not None else None
    cdir = Path(channel_dir) if channel_dir is not None else None
    segs = index_segments(channel_id=channel_id, start=at_ms, end=at_ms,
                          base_dir=bdir, channel_dir=cdir)
    if not segs:
        segs = index_segments(channel_id=channel_id, base_dir=bdir, channel_dir=cdir)
    if not segs:
        return None
    seg = segs[0]
    ss = max(0.0, ((at_ms - seg.start) / 1000.0)) if at_ms is not None else 0.0
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{ss:.3f}", "-i", seg.path, "-frames:v", "1",
        "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None
