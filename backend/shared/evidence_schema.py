"""P1 证据层共享真源：统一事件枚举、协议归一与证据哈希（与具体厂商无关）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

UNIFIED_EVENT_TYPES = (
    "motion", "human", "vehicle", "object_left", "perimeter",
    "video_loss", "device_offline", "disk_error", "illegal_login", "unclassified",
)

# 厂商/协议原始事件名 → 统一事件类型（无法映射的保留 raw_type 并归 unclassified）
RAW_EVENT_MAP: dict[str, str] = {
    "motion": "motion", "motion_detection": "motion", "移动侦测": "motion", "121201": "motion",
    "有人": "motion", "人影": "motion", "活动": "motion", "经过": "motion",
    "human": "human", "person": "human", "人体": "human", "人员": "human",
    "vehicle": "vehicle", "car": "vehicle", "车辆": "vehicle", "机动车": "vehicle",
    "object_left": "object_left", "遗留物": "object_left", "物品遗留": "object_left",
    "perimeter": "perimeter", "intrusion": "perimeter", "入侵": "perimeter", "周界": "perimeter",
    "video_loss": "video_loss", "视频丢失": "video_loss", "121202": "video_loss",
    "device_offline": "device_offline", "离线": "device_offline", "掉线": "device_offline",
    "disk_error": "disk_error", "磁盘异常": "disk_error", "硬盘错误": "disk_error",
    "illegal_login": "illegal_login", "非法登录": "illegal_login",
}


def normalize_event_type(raw_type: str) -> str:
    key = str(raw_type or "").strip().lower()
    if key in RAW_EVENT_MAP:
        return RAW_EVENT_MAP[key]
    for term, unified in RAW_EVENT_MAP.items():
        if term in key:
            return unified
    return "unclassified"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(value: Any) -> str:
    text = value if isinstance(value, str) else canonical_json(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_event(
    *, channel_id: int, source_protocol: str, source_event_id: str,
    raw_type: str, start_ms: int, end_ms: int,
    raw_payload: dict[str, Any], confidence: float | None = None,
) -> dict[str, Any]:
    """把任意协议上报的事件归一为 events_v2 行；原始载荷哈希绑定防篡改。"""
    if source_protocol not in ("onvif", "gb28181", "rtsp_mock", "vendor_api"):
        raise ValueError(f"unsupported source_protocol: {source_protocol}")
    if end_ms < start_ms:
        raise ValueError("end_ms must be >= start_ms")
    return {
        "channel_id": int(channel_id),
        "source_protocol": source_protocol,
        "source_event_id": str(source_event_id or ""),
        "raw_type": str(raw_type or ""),
        "event_type": normalize_event_type(raw_type),
        "raw_payload_hash": sha256_hex(raw_payload),
        "start_ms": int(start_ms),
        "end_ms": int(end_ms),
        "confidence": float(confidence if confidence is not None else raw_payload.get("confidence", 1.0)),
    }
