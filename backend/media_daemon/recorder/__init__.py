"""录像器：主码流 FFmpeg copy 转封装 MP4 分片、按计划录像、分片轮转与覆盖。"""
from .ffmpeg_writer import (
    build_copy_command, CopySegmentRecorder, record_mock_segments,
)
from .plan import should_record_now, parse_hhmm
from .storage import SegmentInfo, index_segments, storage_status, enforce_retention

__all__ = [
    "build_copy_command", "CopySegmentRecorder", "record_mock_segments",
    "should_record_now", "parse_hhmm", "SegmentInfo", "index_segments",
    "storage_status", "enforce_retention",
]
