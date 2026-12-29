"""按 record_plans 时段计划录像（通道 × 星期 × 时段，FR-03）。"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from media_daemon.device_access.base import ChannelState


def parse_hhmm(value: str) -> tuple[int, int]:
    h, m = value.split(":", 1)
    return int(h), int(m)


def _in_time_ranges(now: datetime, ranges: list[dict]) -> bool:
    cur = now.hour * 60 + now.minute
    for r in ranges:
        try:
            s = parse_hhmm(str(r.get("start", "00:00")))
            e = parse_hhmm(str(r.get("end", "23:59")))
        except (ValueError, KeyError, AttributeError):
            continue
        start_min, end_min = s[0] * 60 + s[1], e[0] * 60 + e[1]
        if start_min <= cur < end_min:
            return True
    return False


def should_record_now(
    channel: ChannelState,
    plan: dict[str, Any] | None,
    now: datetime | None = None,
) -> bool:
    """判定某通道此刻是否应录像（只依据静态计划与在线状态，绝不依赖 AI）。

    无 plan 时：dev 环境对 enabled 且在线的通道默认持续录像，便于模拟源跑通闭环。
    """
    if not channel.enabled or channel.status != "online":
        return False
    now = now or datetime.now()
    if plan is None:
        return True
    if plan.get("status") not in (None, "active"):
        return False
    policy = plan.get("policy_type", "continuous")
    if policy == "continuous":
        return True
    if policy == "scheduled" or policy == "hybrid":
        weekdays = plan.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
        if now.isoweekday() not in weekdays:
            return False
        return _in_time_ranges(now, plan.get("time_ranges") or [{"start": "00:00", "end": "23:59"}])
    return False  # off / motion 等需触发，MVP 最小集默认 continuous/scheduled
