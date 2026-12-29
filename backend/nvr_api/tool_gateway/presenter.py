"""操作结果摘要（result_summary）事实包构造与确定性模板（nvr_api 侧）。

回执（receipts / status / code）是唯一事实源；本模块只做「口述层」：
  - build_facts / build_confirm_facts / build_undo_facts：只取展示层白名单字段
    （工具中文短语、通道展示名、策略/布局中文名、原始失败消息），绝不含令牌、密码、
    流地址、IP、SQL、堆栈或内部 ID；
  - render_summary_template：1~2 句中文摘要（确定性、0 延迟、无模型也永远可用）；
  - build_result_summary：组装 result_summary 对象（pending / final / unavailable 状态语义）。

本模块没有任何写权限：摘要不改变回执、status、code、审计与配置。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from shared.query_guard import QUERY_NOTICE_TEMPLATE
from shared.summary_guard import SUMMARY_NOTICE_TEMPLATE, summary_max_chars

QUERY_TOOL_LABELS: dict[str, str] = {
    "channel.list": "通道列表",
    "device.status": "设备状态",
    "storage.status": "存储状态",
    "event.query": "事件查询",
    "record.query": "录像查询",
}

TOOL_LABELS: dict[str, str] = {
    "channel.list": "查看通道列表",
    "device.status": "查看设备状态",
    "storage.status": "查看存储状态",
    "event.query": "查询事件",
    "record.query": "查询录像",
    "preview.set_layout": "切换预览分屏",
    "preview.open": "打开实时预览",
    "playback.open": "打开录像回放",
    "channel.rename": "重命名通道",
    "record.set_policy": "设置录像策略",
    "event.set_rule": "设置布防规则",
}
QUERY_TOOL_NAMES = frozenset({"channel.list", "device.status", "storage.status",
                             "event.query", "record.query"})
_POLICY_LABELS = {"continuous": "全天录像", "scheduled": "定时录像",
                  "event": "移动侦测录像", "off": "关闭录像"}
_LAYOUT_LABELS = {1: "单画面", 4: "四分屏", 9: "九分屏"}
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: Any, max_len: int = 32) -> str:
    """展示层文本净化：去控制字符、压缩空白、按长度截断（超长加省略号）。"""
    s = _CTRL_RE.sub("", str(value or ""))
    s = re.sub(r"\s+", " ", s).strip()
    if max_len > 0 and len(s) > max_len:
        s = s[: max(1, max_len - 1)].rstrip() + "…"
    return s


def tool_label(tool: str) -> str:
    t = str(tool or "")
    if t.startswith("undo:"):
        inner = TOOL_LABELS.get(t[5:], "")
        return f"撤销「{inner}」" if inner else "撤销上一步操作"
    return TOOL_LABELS.get(t, "系统操作")


def _int_list(value: Any) -> list[int]:
    out: list[int] = []
    if isinstance(value, (list, tuple)):
        for x in value:
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if n not in out:
                out.append(n)
    return out


def collect_channel_ids(actions: Any) -> list[int]:
    """从动作清单提取涉及的通道 id（仅用于展示名映射与实体约束，不回传前端）。"""
    ids: set[int] = set()
    if not isinstance(actions, list):
        return []
    for act in actions:
        if not isinstance(act, dict):
            continue
        params = act.get("params") if isinstance(act.get("params"), dict) else {}
        try:
            if params.get("channel_id") is not None:
                ids.add(int(params["channel_id"]))
        except (TypeError, ValueError):
            pass
        for x in _int_list(params.get("channel_ids")) + _int_list(act.get("target_channels")):
            ids.add(x)
    return sorted(ids)


def load_channel_names(con, ids: list[int]) -> dict[int, str]:
    """读取通道展示名（仅 id → name；不取流地址/凭据等任何敏感字段）。"""
    clean_ids = sorted({int(i) for i in ids if i})
    if not clean_ids:
        return {}
    ph = ",".join("?" for _ in clean_ids)
    try:
        rows = con.execute(
            f"SELECT id, name FROM channels WHERE id IN ({ph})", clean_ids
        ).fetchall()
    except Exception:  # noqa: BLE001 - 名称映射失败不影响摘要主体（回退「N 号通道」）
        return {}
    return {int(r["id"]): str(r["name"] or "") for r in rows if r["id"] is not None}


def channel_label(cid: int, names: dict[int, str]) -> str:
    name = names.get(int(cid)) if isinstance(names, dict) else None
    return clean_text(name, 32) if name else f"{int(cid)} 号通道"


def _fmt_time_range(tr: Any) -> str:
    if not isinstance(tr, dict):
        return ""
    try:
        start = int(tr.get("start"))
        end = int(tr.get("end"))
    except (TypeError, ValueError):
        return ""
    if start <= 0 or end <= 0 or end < start:
        return ""
    try:
        a = datetime.fromtimestamp(start / 1000).astimezone()
        b = datetime.fromtimestamp(end / 1000).astimezone()
    except (OverflowError, OSError, ValueError):
        return ""
    if a.date() == b.date():
        return f"{a:%m-%d} {a:%H:%M}–{b:%H:%M}"
    return f"{a:%m-%d %H:%M}–{b:%m-%d %H:%M}"


def _channels_phrase(labels: Any) -> str:
    """通道列表展示短语：「A」/「A」、「B」/ 超过 4 路写「A」等 N 路。"""
    items = [clean_text(x, 32) for x in (labels if isinstance(labels, list) else []) if str(x or "").strip()]
    if not items:
        return "所选通道"
    if len(items) > 4:
        return f"「{items[0]}」等 {len(items)} 路"
    return "、".join(f"「{x}」" for x in items)


def _params_display(tool: str, params: Any, names: dict[int, str]) -> dict[str, Any]:
    """按工具白名单把参数转为展示值（只输出中文短语/展示名，绝不透传原始参数）。"""
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    if tool == "channel.rename":
        try:
            cid = int(params.get("channel_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        out["channel"] = channel_label(cid, names) if cid else "目标通道"
        out["new_name"] = clean_text(params.get("new_name"), 32) or "新名称"
    elif tool == "record.set_policy":
        ids = _int_list(params.get("channel_ids"))
        out["channels"] = [channel_label(c, names) for c in ids]
        policy = params.get("policy") if isinstance(params.get("policy"), dict) else {}
        ptype = str(policy.get("type") or "")
        out["policy"] = _POLICY_LABELS.get(ptype, "指定录像策略")
    elif tool == "event.set_rule":
        ids = _int_list(params.get("channel_ids"))
        out["channels"] = [channel_label(c, names) for c in ids]
        rule = params.get("rule") if isinstance(params.get("rule"), dict) else {}
        out["enabled"] = "已启用" if bool(rule.get("enabled")) else "已停用"
    elif tool == "preview.set_layout":
        try:
            layout = int(params.get("layout") or 0)
        except (TypeError, ValueError):
            layout = 0
        out["layout"] = _LAYOUT_LABELS.get(layout, f"{layout} 分屏" if layout else "所选")
        ids = _int_list(params.get("channel_ids"))
        if ids:
            out["channels"] = [channel_label(c, names) for c in ids]
    elif tool == "preview.open":
        try:
            cid = int(params.get("channel_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        out["channel"] = channel_label(cid, names) if cid else "目标通道"
    elif tool == "playback.open":
        try:
            cid = int(params.get("channel_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        out["channel"] = channel_label(cid, names) if cid else "目标通道"
        tr = _fmt_time_range(params.get("time_range"))
        if tr:
            out["time_range"] = tr
    elif tool == "record.query":
        try:
            cid = int(params.get("channel_id") or 0)
        except (TypeError, ValueError):
            cid = 0
        if cid:
            out["channel"] = channel_label(cid, names)
        tr = _fmt_time_range(params.get("time_range"))
        if tr:
            out["time_range"] = tr
    elif tool == "event.query":
        tr = _fmt_time_range(params.get("time_range"))
        if tr:
            out["time_range"] = tr
        ids = _int_list(params.get("channel_ids"))
        if ids:
            out["channels"] = [channel_label(c, names) for c in ids]
    return out


def _match_action(actions: Any, idx: Any, tool: str) -> dict[str, Any] | None:
    """把回执对应回计划动作（批量部分失败展开后 index 可能错位，退化为按工具名匹配）。"""
    if not isinstance(actions, list) or not actions:
        return None
    if isinstance(idx, int) and 0 <= idx < len(actions):
        cand = actions[idx]
        if isinstance(cand, dict) and str(cand.get("tool") or "") == tool:
            return cand
    for a in actions:
        if isinstance(a, dict) and str(a.get("tool") or "") == tool:
            return a
    return None


def build_facts(*, status: str, code: str, receipts: Any, actions: Any,
                channel_names: dict[int, str],
                channel_ids: list[int] | None = None) -> dict[str, Any]:
    """从执行回执 + 计划动作构造事实包（status 取回执侧判定的最终状态）。

    channel_ids 用于补充「回执未携带参数」场景（如二次确认响应）涉及的通道 id，
    以便模板与校验器能识别「N 号通道」实体。
    """
    planned = actions if isinstance(actions, list) else []
    all_ids: set[int] = set(collect_channel_ids(planned)) | {int(x) for x in (channel_ids or [])}
    acts_out: list[dict[str, Any]] = []
    n_ok = 0
    undo_available = False
    for i, r in enumerate(receipts if isinstance(receipts, list) else []):
        if not isinstance(r, dict):
            continue
        tool = str(r.get("tool") or "")
        idx = r.get("action_index")
        matched = _match_action(planned, idx, tool)
        params = matched.get("params") if isinstance(matched, dict) else {}
        all_ids.update(collect_channel_ids([matched] if matched else []))
        result = str(r.get("result") or "")
        if result == "success":
            n_ok += 1
        if r.get("undo_available"):
            undo_available = True
        item: dict[str, Any] = {
            "index": (int(idx) + 1) if isinstance(idx, int) and idx >= 0 else i + 1,
            "tool": tool,
            "tool_label": tool_label(tool),
            "params_display": _params_display(tool, params, channel_names),
            "result": result,
        }
        if r.get("message"):
            item["message"] = clean_text(r.get("message"), 160)
        if result in ("failed", "rejected") and r.get("code"):
            item["code"] = str(r.get("code"))[:40]
        if result in ("failed", "rejected") and r.get("suggestion"):
            item["suggestion"] = clean_text(r.get("suggestion"), 80)
        acts_out.append(item)
    return {
        "kind": "action_result",
        "status": str(status or "").upper() or "REJECTED",
        "code": str(code or ""),
        "executed_count": n_ok,
        "total_count": len(acts_out),
        "channel_ids": sorted(all_ids),
        "channel_count": len(all_ids),
        "undo_available": bool(undo_available),
        "actions": acts_out,
    }


def build_confirm_facts(actions: Any, channel_names: dict[int, str]) -> dict[str, Any]:
    """待确认（CONFIRM_REQUIRED）事实包：不进入执行摘要，不调 LLM（仅模板说明）。"""
    planned = actions if isinstance(actions, list) else []
    all_ids = set(collect_channel_ids(planned))
    acts: list[dict[str, Any]] = []
    for i, a in enumerate(planned):
        if not isinstance(a, dict):
            continue
        tool = str(a.get("tool") or "")
        acts.append({
            "index": i + 1, "tool": tool, "tool_label": tool_label(tool),
            "params_display": _params_display(tool, a.get("params") or {}, channel_names),
            "result": "pending",
        })
    return {
        "kind": "confirm_pending",
        "status": "CONFIRM_REQUIRED",
        "code": "CONFIRM_REQUIRED",
        "executed_count": 0,
        "total_count": len(acts),
        "channel_ids": sorted(all_ids),
        "channel_count": len(all_ids),
        "undo_available": False,
        "actions": acts,
    }


def build_undo_facts(*, ok: bool, code: str, restored_labels: list[str],
                     undo_of: str = "", message: str = "") -> dict[str, Any]:
    """撤销结果事实包（成功/失败；撤销不可再撤销，undo_available 恒为 False）。"""
    if ok:
        return {
            "kind": "undo_result", "status": "UNDONE", "code": str(code or "OK"),
            "restored_channels": [clean_text(x, 32) for x in (restored_labels or []) if str(x or "").strip()],
            "undo_of": clean_text(undo_of, 32) if undo_of else "",
            "undo_available": False, "executed_count": 1, "total_count": 1, "actions": [],
        }
    return {
        "kind": "undo_result", "status": "REJECTED", "code": str(code or ""),
        "message": clean_text(message, 80) or "原操作已无法撤销",
        "undo_available": False, "executed_count": 0, "total_count": 0, "actions": [],
    }


def _msg_of(action: dict[str, Any]) -> str:
    return clean_text(action.get("message"), 160) or "原因未提供"


def _unique(items: list[str]) -> list[str]:
    out: list[str] = []
    for x in items:
        if x and x not in out:
            out.append(x)
    return out


def _single_success(action: dict[str, Any], undo_available: bool) -> str:
    tool = str(action.get("tool") or "")
    pd = action.get("params_display") if isinstance(action.get("params_display"), dict) else {}
    tail = "，操作已记入审计，可以随时撤销。" if undo_available else "，操作已记入审计。"
    if tool == "channel.rename":
        return f"已把「{pd.get('channel') or '目标通道'}」改名为「{pd.get('new_name') or '新名称'}」{tail}"
    if tool == "record.set_policy":
        return f"已将{_channels_phrase(pd.get('channels'))}的录像策略设为{pd.get('policy') or '指定策略'}{tail}"
    if tool == "event.set_rule":
        return f"已为{_channels_phrase(pd.get('channels'))}更新布防规则（{pd.get('enabled') or '已更新'}）{tail}"
    if tool == "preview.set_layout":
        return f"已切换为{pd.get('layout') or '所选'}预览。"
    if tool == "preview.open":
        return f"已打开「{pd.get('channel') or '目标通道'}」的实时预览。"
    if tool == "playback.open":
        tr = pd.get("time_range") or ""
        base = f"已打开「{pd.get('channel') or '目标通道'}」"
        return f"{base}在 {tr} 的录像回放。" if tr else f"{base}的录像回放。"
    return f"已完成「{action.get('tool_label') or '系统操作'}」{tail}"


def render_summary_template(facts: dict[str, Any]) -> str:
    """确定性模板摘要：1~2 句；先讲结果，再讲影响 / 撤销 / 下一步。"""
    if not isinstance(facts, dict):
        return ""
    kind = str(facts.get("kind") or "")
    status = str(facts.get("status") or "").upper()
    actions = [a for a in (facts.get("actions") or []) if isinstance(a, dict)]

    if kind == "undo_result":
        if status == "UNDONE":
            labels = facts.get("restored_channels") or []
            if labels:
                return f"已按操作前快照撤销，恢复了{_channels_phrase(labels)}的配置。"
            return "已按操作前快照撤销，配置已恢复。"
        return f"撤销没有成功：{clean_text(facts.get('message'), 80) or '原操作已无法撤销'}。原配置保持不变。"

    if kind == "confirm_pending" or status == "CONFIRM_REQUIRED":
        n = int(facts.get("channel_count") or 0) or int(facts.get("total_count") or 0) or 1
        return f"这项操作涉及 {n} 路通道，需要你确认后才会执行，目前没有改动任何配置。"

    if not actions:
        return ""

    successes = [a for a in actions if a.get("result") == "success"]
    failures = [a for a in actions if a.get("result") in ("failed", "rejected")]
    not_exec = [a for a in actions if a.get("result") == "not_executed"]
    total = len(actions)
    n_ok = len(successes)
    undo_avail = bool(facts.get("undo_available"))

    if n_ok == total and status == "SUCCEEDED":
        if total == 1:
            return _single_success(successes[0], undo_avail)
        labels = _unique([str(a.get("tool_label") or "系统操作") for a in successes])
        ch = int(facts.get("channel_count") or 0)
        ch_txt = f"（涉及 {ch} 路通道）" if ch >= 1 else ""
        head = f"已完成 {total} 项操作：{'、'.join(labels)}{ch_txt}"
        return f"{head}，可点击「撤销上一步」恢复。" if undo_avail else f"{head}。"

    if failures and n_ok > 0:
        fail = failures[0]
        tail = f"其余 {len(not_exec)} 项按失败即停未执行。" if not_exec else ""
        return (f"共 {total} 项操作，已完成 {n_ok} 项；第 {int(fail.get('index') or 1)} 项"
                f"「{fail.get('tool_label') or '系统操作'}」未成功：{_msg_of(fail)}。{tail}")

    if failures:
        fail = failures[0]
        label = fail.get("tool_label") or "系统操作"
        msg = _msg_of(fail)
        if fail.get("result") == "rejected":
            return f"「{label}」被拒绝，未执行：{msg}。"
        suggestion = clean_text(fail.get("suggestion"), 80)
        if suggestion:
            if not suggestion.endswith("。"):
                suggestion += "。"
            return f"「{label}」没有执行成功：{msg}。{suggestion}"
        return f"「{label}」没有执行成功：{msg}。请检查设备或参数后重试。"

    if n_ok > 0:
        return f"已完成 {n_ok}/{total} 项操作，详情请查看回执明细。"
    return "操作没有完成，详情请查看回执明细。"


def build_result_summary(facts: dict[str, Any], *, llm_ready: bool = False,
                         allow_llm: bool = True, include_facts: bool = False) -> dict[str, Any]:
    """组装 result_summary 响应字段。

    - status: pending（可发起第二段 LLM 改写）/ final（模板即最终）/ unavailable（第二段尝试失败）；
    - mode: template / llm（仅第二段成功改写后由上层改为 llm）；
    - include_facts=True 时附带 facts（仅落库供第二段使用，响应前由上层剥离）。
    """
    can_llm = bool(llm_ready and allow_llm)
    summary: dict[str, Any] = {
        "text": render_summary_template(facts),
        "mode": "template",
        "status": "pending" if can_llm else "final",
        "provider": "",
        "model": "",
        "latency_ms": 0,
        "grounded": True,
        "notice": SUMMARY_NOTICE_TEMPLATE,
    }
    if include_facts:
        summary["facts"] = facts
    return summary


# ============================================================================
# F2 查询一句话结论（query_summary）：由 query_result 事实包 + 确定性模板 + 可选 LLM 改写
# ============================================================================

def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return x


def _fmt_num(v: float) -> str:
    """1 位小数展示，整数不带 .0（190.5 / 1000）。"""
    s = f"{v:.1f}"
    return s[:-2] if s.endswith(".0") else s


def _fmt_hours(v: float) -> str:
    return f"{v:.0f}" if v >= 100 else _fmt_num(v)


def _fmt_bytes(n: float) -> str:
    if n < 1024:
        return f"{int(n)} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


def build_query_facts(query_results: Any) -> dict[str, Any]:
    """把 query_result / query_results 归一化为查询事实包（仅展示层聚合，不含原始敏感字段）。"""
    src = query_results if isinstance(query_results, list) else []
    items: list[dict[str, Any]] = []
    all_ids: set[int] = set()
    all_names: list[str] = []
    for qr in src:
        if not isinstance(qr, dict):
            continue
        tool = str(qr.get("tool") or "")
        rows = [r for r in (qr.get("rows") or []) if isinstance(r, dict)]
        item: dict[str, Any] = {
            "tool": tool,
            "tool_label": QUERY_TOOL_LABELS.get(tool, "数据查询"),
            "query_kind": "",
            "row_count": len(rows),
            "total": len(rows),
        }
        if tool in ("channel.list", "device.status"):
            item["query_kind"] = "channels"
            online = 0
            recording = 0
            offline_names: list[str] = []
            ids: list[int] = []
            for r in rows:
                try:
                    if r.get("id") is not None:
                        ids.append(int(r["id"]))
                except (TypeError, ValueError):
                    pass
                if str(r.get("status") or "") == "online":
                    online += 1
                else:
                    nm = clean_text(r.get("name"), 32)
                    cid = r.get("id")
                    offline_names.append(nm or (f"{cid} 号通道" if cid is not None else "未命名通道"))
                if r.get("recording"):
                    recording += 1
                nm2 = clean_text(r.get("name"), 32)
                if nm2:
                    all_names.append(nm2)
            item.update({
                "online": online,
                "offline": len(rows) - online,
                "offline_names": offline_names[:8],
                "channel_ids": sorted(set(ids)),
            })
            if tool == "device.status":
                item["recording"] = recording
            all_ids.update(ids)
        elif tool == "storage.status":
            item["query_kind"] = "storage"
            if rows:
                r = rows[0]
                capacity = round(_to_float(r.get("capacity_gb")), 2)
                free = round(_to_float(r.get("free_gb")), 2)
                hours = round(_to_float(r.get("usable_record_hours")), 2)
                w = r.get("warning")
                if isinstance(w, str):
                    warn = clean_text(w, 40)
                elif w:
                    warn = "容量告警"
                else:
                    warn = ""
                item.update({
                    "capacity_gb": capacity,
                    "free_gb": free,
                    "usable_record_hours": hours,
                    "warning": warn,
                    "capacity_display": _fmt_num(capacity),
                    "free_display": _fmt_num(free),
                    "hours_display": _fmt_hours(hours),
                })
        elif tool == "event.query":
            item["query_kind"] = "events"
            sev = {"critical": 0, "warning": 0, "info": 0, "other": 0}
            for r in rows:
                s = str(r.get("severity") or "")
                sev[s if s in sev else "other"] += 1
            item.update(sev)
        elif tool == "record.query":
            item["query_kind"] = "records"
            ids_rec: list[int] = []
            total_size = 0
            starts: list[int] = []
            ends: list[int] = []
            for r in rows:
                try:
                    if r.get("channel_id") is not None:
                        ids_rec.append(int(r["channel_id"]))
                except (TypeError, ValueError):
                    pass
                try:
                    total_size += max(0, int(r.get("size_bytes") or 0))
                except (TypeError, ValueError):
                    pass
                try:
                    if r.get("start") is not None:
                        starts.append(int(r["start"]))
                    if r.get("end") is not None:
                        ends.append(int(r["end"]))
                except (TypeError, ValueError):
                    pass
            item.update({
                "size_bytes": total_size,
                "size_display": _fmt_bytes(total_size) if total_size > 0 else "",
                "channel_ids": sorted(set(ids_rec)),
            })
            if starts and ends:
                lo, hi = min(starts), max(ends)
                td = _fmt_time_range({"start": lo, "end": hi})
                if td:
                    item["start"] = lo
                    item["end"] = hi
                    item["time_display"] = td
            all_ids.update(ids_rec)
        else:
            item["query_kind"] = "generic"
        items.append(item)
    return {
        "kind": "query_result",
        "tool_count": len(items),
        "items": items,
        "channel_ids": sorted(all_ids),
        "names": _unique(all_names)[:32],
    }


def _channels_clause(item: dict[str, Any]) -> str:
    tool = str(item.get("tool") or "")
    total = int(item.get("total") or item.get("row_count") or 0)
    online = int(item.get("online") or 0)
    offline = int(item.get("offline") or 0)
    if total <= 0:
        return "当前还没有配置任何通道。" if tool == "channel.list" else "当前没有可查询的通道。"
    if offline <= 0:
        base = f"共 {total} 路通道，全部在线"
        rec = item.get("recording")
        if isinstance(rec, int) and rec > 0:
            base += f"，其中 {rec} 路正在录像"
        return base + "。"
    names = [str(x) for x in (item.get("offline_names") or []) if str(x or "").strip()]
    if names:
        if len(names) <= 3:
            ph = "（" + "、".join(f"「{n}」" for n in names) + "）"
        else:
            ph = f"（「{names[0]}」等 {offline} 路）"
    else:
        ph = ""
    return f"共 {total} 路通道：{online} 路在线，{offline} 路离线{ph}。"


def _storage_clause(item: dict[str, Any]) -> str:
    if int(item.get("row_count") or 0) <= 0:
        return "暂未取到存储状态数据。"
    cap = _to_float(item.get("capacity_gb"))
    free = _to_float(item.get("free_gb"))
    hours = _to_float(item.get("usable_record_hours"))
    if cap <= 0 and free <= 0 and hours <= 0:
        return "暂未取到存储状态数据。"
    cap_txt = str(item.get("capacity_display") or _fmt_num(cap))
    free_txt = str(item.get("free_display") or _fmt_num(free))
    base = f"存储剩余 {free_txt} GB（共 {cap_txt} GB）"
    if hours > 0:
        base += f"，约可录 {item.get('hours_display') or _fmt_hours(hours)} 小时"
    if str(item.get("warning") or "").strip():
        return base + "，存在容量告警，请及时清理或扩容。"
    return base + "，无容量告警。"


def _events_clause(item: dict[str, Any]) -> str:
    total = int(item.get("total") or item.get("row_count") or 0)
    if total <= 0:
        return "该时段内没有查询到事件。"
    parts: list[str] = []
    for key, label in (("critical", "严重"), ("warning", "警告"), ("info", "提示"), ("other", "其他")):
        n = int(item.get(key) or 0)
        if n > 0:
            parts.append(f"{label} {n} 条")
    detail = "：" + "、".join(parts) if parts else ""
    return f"共 {total} 条事件{detail}。"


def _records_clause(item: dict[str, Any]) -> str:
    total = int(item.get("total") or item.get("row_count") or 0)
    if total <= 0:
        return "该时段内没有查询到录像片段。"
    parts = [f"查询到 {total} 个录像片段"]
    size_txt = str(item.get("size_display") or "")
    if size_txt:
        parts.append(f"合计 {size_txt}")
    td = str(item.get("time_display") or "")
    if td:
        parts.append(f"覆盖 {td}")
    return "，".join(parts) + "。"


def _query_item_clause(item: dict[str, Any]) -> str:
    kind = str(item.get("query_kind") or "")
    if kind == "channels":
        return _channels_clause(item)
    if kind == "storage":
        return _storage_clause(item)
    if kind == "events":
        return _events_clause(item)
    if kind == "records":
        return _records_clause(item)
    n = int(item.get("total") or 0)
    label = item.get("tool_label") or "数据查询"
    return f"「{label}」共 {n} 条结果。" if n > 0 else f"「{label}」没有查询到结果。"


def render_query_summary_template(facts: dict[str, Any]) -> str:
    """确定性查询结论：每类查询一句话，多查询合并；超长按句丢弃尾部并保证 ≤ 上限。"""
    if not isinstance(facts, dict):
        return ""
    items = [x for x in (facts.get("items") or []) if isinstance(x, dict)]
    if not items:
        return ""
    limit = summary_max_chars()
    text = ""
    for it in items:
        clause = _query_item_clause(it)
        if not clause:
            continue
        if not text:
            text = clause
            continue
        if len(text) + len(clause) > limit:
            break
        text += clause
    if len(text) > limit:
        cut = text[: max(1, limit - 1)]
        idx = cut.rfind("。")
        if idx >= 8:
            text = cut[: idx + 1]
        else:
            text = cut.rstrip("，、；：") + "…"
    return text


def build_query_summary(facts: dict[str, Any], *, llm_ready: bool = False,
                        allow_llm: bool = True, include_facts: bool = False) -> dict[str, Any]:
    """组装 query_summary 响应字段（与 result_summary 同构，但语义是只读查询结论）。"""
    can_llm = bool(llm_ready and allow_llm)
    summary: dict[str, Any] = {
        "text": render_query_summary_template(facts),
        "mode": "template",
        "status": "pending" if can_llm else "final",
        "provider": "",
        "model": "",
        "latency_ms": 0,
        "grounded": True,
        "notice": QUERY_NOTICE_TEMPLATE,
    }
    if include_facts:
        summary["facts"] = facts
    return summary
