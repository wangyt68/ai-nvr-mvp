"""GB28181 最小归一化适配器契约（目录 / 告警 / 回放）。

边界声明：本模块只做协议报文到统一事件/目录 Schema 的确定性映射，不实现完整 SIP 注册、
国标级联或云台控制；真实 SIP 信令与媒体点播应由外部国标网关完成，再把归一化结果喂入
本适配器的三个入口。这样避免「把假能力包装成 Agent 工具」（参考 Frigate issue #25030）。
"""
from __future__ import annotations

from typing import Any

from shared.evidence_schema import normalize_event, normalize_event_type

SOURCE_PROTOCOL = "gb28181"


def normalize_catalog(item: dict[str, Any]) -> dict[str, Any]:
    """GB28181 Catalog 设备条目 → device_channels 行。"""
    device_id = str(item.get("DeviceID") or item.get("device_id") or "").strip()
    if not device_id:
        raise ValueError("GB28181 Catalog missing DeviceID")
    return {
        "source_protocol": SOURCE_PROTOCOL,
        "gb28181_code": device_id,
        "vendor_device_id": str(item.get("DeviceID") or device_id),
        "capabilities": {
            "can_read_snapshot": bool(item.get("can_read_snapshot", True)),
            "can_read_playback": bool(item.get("can_read_playback", True)),
            "can_write_config": False,   # P1 国标仅只读与提案，不开放写
            "privacy_mask": bool(item.get("privacy_mask", False)),
        },
    }


def normalize_notify(payload: dict[str, Any], *, channel_id: int) -> dict[str, Any]:
    """GB28181 Alarm Notify → events_v2 行（保留原始载荷哈希）。"""
    raw_type = str(payload.get("AlarmType") or payload.get("EventType") or payload.get("raw_type") or "")
    start_ms = int(payload.get("AlarmTime") or payload.get("start_ms") or 0)
    end_ms = int(payload.get("end_ms") or start_ms)
    return normalize_event(
        channel_id=channel_id,
        source_protocol=SOURCE_PROTOCOL,
        source_event_id=str(payload.get("AlarmID") or payload.get("source_event_id") or ""),
        raw_type=raw_type,
        start_ms=start_ms,
        end_ms=end_ms,
        raw_payload=payload,
    )


def normalize_playback(payload: dict[str, Any]) -> dict[str, Any]:
    """GB28181 回放片段元数据 → 证据包片段输入（不含实际媒体字节）。"""
    return {
        "source_protocol": SOURCE_PROTOCOL,
        "device_id": str(payload.get("DeviceID") or ""),
        "start_time": int(payload.get("StartTime") or 0),
        "end_time": int(payload.get("EndTime") or 0),
        "stream_url": str(payload.get("stream_url") or ""),
        "clip_sha256": str(payload.get("clip_sha256") or ""),
    }
