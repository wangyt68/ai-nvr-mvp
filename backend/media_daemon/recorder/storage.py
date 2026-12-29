"""磁盘容量、分片索引、循环覆盖与剩余可录时长计算（FR-03 / MVP-02 §8.5 storage.status）。"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from media_daemon import config


@dataclass(frozen=True)
class SegmentInfo:
    channel_id: int
    path: str
    start: int  # epoch ms（由文件 mtime 推算的分片起始时间）
    end: int    # epoch ms
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_id": self.channel_id,
            "start": self.start,
            "end": self.end,
            "path": self.path,
            "size_bytes": self.size_bytes,
        }


def index_segments(
    channel_id: int | None = None,
    *,
    start: int | None = None,
    end: int | None = None,
    segment_sec: int | None = None,
    base_dir: str | Path | None = None,
    channel_dir: str | Path | None = None,
) -> list[SegmentInfo]:
    """扫描媒体目录生成 MP4 分片索引（按 start 升序），支持时间与通道过滤。

    base_dir / channel_dir 仅为测试/多卷场景的可选覆盖；默认使用 config.media_root()。
    """
    seg_ms = int(segment_sec or config.SEGMENT_DURATION_SEC) * 1000
    if channel_dir is not None:
        d = Path(channel_dir)
        dirs = [(channel_id if channel_id is not None else _cid_from_name(d), d)]
    else:
        root = Path(base_dir) if base_dir is not None else config.media_root()
        if channel_id is not None:
            dirs = [(channel_id, root / f"ch_{int(channel_id)}")]
        else:
            dirs = []
            if root.is_dir():
                for p in sorted(root.iterdir(), key=lambda x: x.name):
                    if p.is_dir() and p.name.startswith("ch_"):
                        cid = _cid_from_name(p)
                        if cid is not None:
                            dirs.append((cid, p))
    out: list[SegmentInfo] = []
    for cid, d in dirs:
        if cid is None or not d.is_dir():
            continue
        for f in sorted(d.glob("seg_*.mp4")):
            try:
                stat = f.stat()
            except OSError:
                continue
            end_ms = int(stat.st_mtime * 1000)
            start_ms = max(0, end_ms - seg_ms)
            if start is not None and end_ms < start:
                continue
            if end is not None and start_ms > end:
                continue
            out.append(SegmentInfo(cid, str(f), start_ms, end_ms, stat.st_size))
    out.sort(key=lambda s: (s.start, s.channel_id))
    return out


def _cid_from_name(d: Path) -> int | None:
    try:
        return int(d.name.split("_", 1)[1])
    except (ValueError, IndexError):
        return None


def _estimate_bitrate_bps(segments: list[SegmentInfo], active_channels: int) -> float:
    """由最近分片的 字节/时长 估算每路平均码率；无样本时用默认值（估算）。"""
    if segments:
        recent = segments[-min(20, len(segments)):]
        total_bytes = sum(s.size_bytes for s in recent)
        dur_sec = sum(max(1, (s.end - s.start) // 1000) for s in recent)
        if dur_sec > 0 and total_bytes > 0:
            return (total_bytes * 8 / dur_sec) / max(1, active_channels)
    return config.DEFAULT_BITRATE_KBPS * 1000


def storage_status(active_channels: int = 1) -> dict[str, Any]:
    """返回 {capacity_gb, free_gb, usable_record_hours, warning, ...}（口径：估算）。"""
    usage = shutil.disk_usage(config.media_root())
    segments = index_segments()
    bitrate_bps = _estimate_bitrate_bps(segments, max(1, active_channels))
    used_media_bytes = sum(s.size_bytes for s in segments)
    # 剩余可录时长口径：可用空间 / (单路码率 × 活跃路数)，单位小时
    usable_hours = usage.free / (bitrate_bps * max(1, active_channels) / 8) / 3600
    free_ratio = usage.free / usage.total if usage.total else 0.0
    cap = config.MEDIA_MAX_GB * 1024 ** 3
    media_exceeded = used_media_bytes > cap
    return {
        "capacity_gb": round(usage.total / 1024 ** 3, 2),
        "free_gb": round(usage.free / 1024 ** 3, 2),
        "used_gb": round(usage.used / 1024 ** 3, 2),
        "media_used_gb": round(used_media_bytes / 1024 ** 3, 3),
        "media_max_gb": config.MEDIA_MAX_GB,
        "usable_record_hours": round(usable_hours, 2),
        "bitrate_estimate_kbps": round(bitrate_bps / 1000, 1),
        "active_channels": max(1, active_channels),
        "warning": bool(free_ratio < config.WARNING_FREE_RATIO or media_exceeded),
        "caliber_note": (
            "剩余可录时长=磁盘可用空间/(单路估算码率×当前活跃路数)，"
            "目标/估算值；分片超 media_max_gb 时自动循环覆盖最旧分片"
        ),
    }


def enforce_retention(retention_days: int | None = None, *, max_gb: float | None = None) -> list[str]:
    """按保留天数与媒体容量上限循环覆盖最旧分片，返回被删除的路径列表。"""
    removed: list[str] = []
    segments = index_segments()
    now_ms = int(__import__("time").time() * 1000)
    if retention_days is not None and retention_days > 0:
        cutoff = now_ms - retention_days * 86400 * 1000
        for s in segments:
            if s.end < cutoff:
                try:
                    Path(s.path).unlink(missing_ok=True)
                    removed.append(s.path)
                except OSError:
                    pass
    limit = (max_gb if max_gb is not None else config.MEDIA_MAX_GB) * 1024 ** 3
    segments = index_segments()
    total = sum(s.size_bytes for s in segments)
    for s in segments:  # 已按 start 升序，最旧优先
        if total <= limit:
            break
        try:
            Path(s.path).unlink(missing_ok=True)
            removed.append(s.path)
            total -= s.size_bytes
        except OSError:
            continue
    return removed
