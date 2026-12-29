"""中风险确认卡的变更前后差异（before → after diff）。

只读当前配置 + 待执行参数，不写库、不产生审计。供多通道/批量确认前展示影响，
让管理员看到「改什么、从什么变成什么」，而不是只看到工具名与 JSON 参数。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from nvr_api.common import NvrError
from nvr_api.config_svc import service as cfg

POLICY_LABELS = {
    "continuous": "全天连续录像",
    "scheduled": "定时录像",
    "motion": "事件录像",
    "off": "关闭录像",
}
TRIGGER_LABELS = {"motion": "移动侦测", "none": "无"}
_WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _fmt_weekdays(values: Any) -> str:
    try:
        days = sorted({int(d) for d in (values or []) if 1 <= int(d) <= 7})
    except (TypeError, ValueError):
        return "未设置"
    if not days:
        return "未设置"
    if len(days) == 7:
        return "每天"
    if days == [1, 2, 3, 4, 5]:
        return "工作日"
    return "、".join(_WEEKDAY_NAMES[d - 1] for d in days)


def _fmt_ranges(values: Any) -> str:
    if not isinstance(values, list) or not values:
        return "全天"
    parts: list[str] = []
    for r in values:
        if isinstance(r, dict) and r.get("start") and r.get("end"):
            parts.append(f"{str(r['start'])[:5]}-{str(r['end'])[:5]}")
    if not parts or parts == ["00:00-23:59"]:
        return "全天"
    return "、".join(parts)


def _changes(pairs: list[tuple[str, Any, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for label, before, after in pairs:
        b, a = str(before), str(after)
        if b != a:
            out.append({"label": label, "before": b, "after": a})
    return out


def _channel_names(con: sqlite3.Connection, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = con.execute(
        "SELECT id, name FROM channels WHERE id IN (" + ",".join("?" for _ in ids) + ")",
        ids,
    ).fetchall()
    return {int(r["id"]): str(r["name"]) for r in rows}


def _rule_changes_for(tool: str, params: dict[str, Any],
                      before_snap: dict[str, Any] | None) -> list[dict[str, str]]:
    """按工具语义计算单个通道字段级差异（before_snap 为 None 时跳过）。"""
    if before_snap is None:
        return []
    if tool == "channel.rename":
        return _changes([("通道名称", before_snap.get("name"), params.get("new_name"))])

    if tool == "record.set_policy":
        policy = params.get("policy") if isinstance(params.get("policy"), dict) else {}
        ptype = str(policy.get("type") or "continuous")
        db_type = {"continuous": "continuous", "scheduled": "scheduled",
                   "event": "motion", "off": "continuous"}.get(ptype, "continuous")
        trigger = "motion" if ptype in ("event", "motion") else "none"
        weekdays = policy.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
        ranges = policy.get("time_ranges") or [{"start": "00:00", "end": "23:59"}]
        retention = int(policy.get("retention_days", 30))
        return _changes([
            ("录像策略", POLICY_LABELS.get(str(before_snap.get("policy_type") or ""),
                                          before_snap.get("policy_type")),
             POLICY_LABELS.get(db_type, db_type)),
            ("生效星期", _fmt_weekdays(before_snap.get("weekdays")), _fmt_weekdays(weekdays)),
            ("录像时段", _fmt_ranges(before_snap.get("time_ranges")), _fmt_ranges(ranges)),
            ("触发方式", TRIGGER_LABELS.get(str(before_snap.get("trigger_type") or ""),
                                        before_snap.get("trigger_type")),
             TRIGGER_LABELS.get(trigger, trigger)),
            ("保留天数", f"{int(before_snap.get('retention_days') or 0)} 天", f"{retention} 天"),
        ])

    if tool == "event.set_rule":
        rule = params.get("rule") if isinstance(params.get("rule"), dict) else {}
        enabled = bool(rule.get("enabled"))
        weekdays = rule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
        ranges = rule.get("time_ranges") or [{"start": "00:00", "end": "23:59"}]
        return _changes([
            ("布防开关", "开启" if before_snap.get("enabled") else "关闭",
             "开启" if enabled else "关闭"),
            ("生效星期", _fmt_weekdays(before_snap.get("weekdays")), _fmt_weekdays(weekdays)),
            ("生效时段", _fmt_ranges(before_snap.get("time_ranges")), _fmt_ranges(ranges)),
        ])
    return []


def build_confirm_diff(con: sqlite3.Connection, tool: str, params: dict[str, Any],
                       targets: list[int]) -> dict[str, Any] | None:
    """计算确认卡的变更前后差异；非中风险写工具或无法读取时返回 None。"""
    if tool not in ("channel.rename", "record.set_policy", "event.set_rule"):
        return None
    names = _channel_names(con, targets)
    entity = {"channel.rename": "channel", "record.set_policy": "record_plan",
              "event.set_rule": "event_rule"}[tool]
    items: list[dict[str, Any]] = []
    for cid in targets:
        try:
            if tool == "channel.rename":
                before = cfg.get_channel_snapshot(con, cid)
            elif tool == "record.set_policy":
                before = cfg.get_plan_snapshot(con, cid)
            else:
                before = cfg.get_rule_snapshot(con, cid)
        except NvrError:
            continue
        except Exception:  # 展示层容错：任何读取异常都不应阻断确认链路
            continue
        changes = _rule_changes_for(tool, params, before)
        items.append({
            "channel_id": cid,
            "channel_name": names.get(cid) or f"{cid} 号通道",
            "changes": changes,
        })
    if not items:
        return None
    return {
        "entity": entity,
        "items": items,
        "unchanged": not any(it["changes"] for it in items),
    }
