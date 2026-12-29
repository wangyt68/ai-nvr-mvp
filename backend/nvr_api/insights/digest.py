"""每日运行摘要的润色、归档与定时推送（可选 LLM 润色 + webhook 推送）。

- 确定性模板是唯一事实层；LLM 只做「润色」且输出必须通过 shared.insights_guard 校验，
  失败/超时/拒收一律静默保留模板（mode=template）。
- 定时调度默认关闭（NVR_DIGEST_ENABLED=0）；开启后在 nvr_api 进程内以守护线程运行，
  到点（NVR_DIGEST_CRON，默认 07:30）为「昨天」生成摘要并可选推送到 NVR_DIGEST_WEBHOOK_URL。
- 推送结果记录在 daily_digests（date 主键），同一日期已被成功推送则当天不重复执行。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from shared.insights_guard import (
    INSIGHT_NOTICE_LLM, INSIGHT_NOTICE_TEMPLATE, validate_insight_text,
)
from shared.utils import canonical_json, now_ms

from nvr_api.common import NvrError, transaction
from nvr_api.insights import service as insights_svc
from nvr_api.permission.rbac import Actor
from nvr_api.tool_gateway import media_client

log = logging.getLogger("nvr_api.digest")


def _storage_safe() -> dict[str, Any]:
    try:
        st = media_client.get_storage()
        return st if isinstance(st, dict) else {}
    except Exception:  # noqa: BLE001 - 存储不可达时用空事实，不影响摘要生成
        return {}


def compute_daily(con: sqlite3.Connection, actor: Actor, date_str: str | None = None
                  ) -> tuple[dict[str, Any], dict[str, Any], str]:
    """返回 (facts, storage, template_text)。"""
    try:
        start_ms, end_ms, label = insights_svc.day_range(date_str)
    except ValueError:
        raise NvrError("INVALID_PARAM", message="date 格式须为 YYYY-MM-DD") from None
    storage = _storage_safe()
    facts = insights_svc.daily_facts(con, actor, start_ms=start_ms, end_ms=end_ms,
                                     storage=storage)
    text = insights_svc.render_daily_template(facts, date_label=label)
    facts = {**facts, "date": label}
    return facts, storage, text


def polish_insight(kind: str, facts: dict[str, Any], draft: str) -> dict[str, Any]:
    """调用 ai_agent 润色（失败/拒收静默回退草稿）。返回 {text, mode, status, notice, ...}。"""
    base = {
        "text": draft, "template_text": draft, "mode": "template", "status": "final",
        "grounded": True, "notice": INSIGHT_NOTICE_TEMPLATE,
        "provider": "", "model": "", "latency_ms": 0,
    }
    try:
        res = media_client.ai_insight_polish(
            {"kind": kind, "facts": facts, "draft": draft, "now_ms": now_ms()})
    except Exception:  # noqa: BLE001 - 媒体/AI 客户端任何异常都只回退草稿
        res = {}
    if not isinstance(res, dict) or not res.get("ok"):
        if isinstance(res, dict) and res.get("reason") in ("timeout", "error", "rejected"):
            base["status"] = "unavailable"
        return base
    text = str(res.get("text") or "").strip()
    ok, _ = validate_insight_text(text, facts, max_chars=240)
    if not ok:
        base["status"] = "unavailable"
        return base
    return {
        "text": text, "template_text": draft, "mode": "llm", "status": "final",
        "grounded": True, "notice": INSIGHT_NOTICE_LLM,
        "provider": str(res.get("provider") or ""), "model": str(res.get("model") or ""),
        "latency_ms": int(res.get("latency_ms") or 0),
    }


def _read_digest(con: sqlite3.Connection, date_str: str) -> dict[str, Any] | None:
    row = con.execute("SELECT * FROM daily_digests WHERE date = ?", (date_str,)).fetchone()
    if row is None:
        return None
    return {
        "date": row["date"], "summary": row["summary"], "mode": row["mode"],
        "facts": _loads(row["facts_json"]), "pushed_at": row["pushed_at"],
        "push_status": row["push_status"], "push_detail": row["push_detail"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def _loads(raw: Any) -> dict[str, Any]:
    import json
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def upsert_digest(con: sqlite3.Connection, *, date_str: str, text: str, mode: str,
                  facts: dict[str, Any]) -> dict[str, Any]:
    ts = now_ms()
    con.execute(
        "INSERT INTO daily_digests(date, summary, mode, facts_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET "
        "summary=excluded.summary, mode=excluded.mode, facts_json=excluded.facts_json, "
        "updated_at=excluded.updated_at",
        (date_str, text, mode, canonical_json(facts), ts, ts),
    )
    return _read_digest(con, date_str) or {}


def generate_daily_digest(con: sqlite3.Connection, actor: Actor, *,
                          date_str: str | None = None, polish: bool = True) -> dict[str, Any]:
    """生成/更新某日摘要并归档到 daily_digests。"""
    facts, _storage, template = compute_daily(con, actor, date_str)
    date_label = str(facts["date"])
    if polish:
        summary = polish_insight("daily", facts, template)
    else:
        summary = {
            "text": template, "template_text": template, "mode": "template",
            "status": "final", "grounded": True, "notice": INSIGHT_NOTICE_TEMPLATE,
            "provider": "", "model": "", "latency_ms": 0,
        }
    rec = upsert_digest(con, date_str=date_label, text=summary["text"],
                        mode=summary["mode"], facts=facts)
    return {
        "date": date_label, "facts": facts,
        "summary": summary,
        "record": {k: rec.get(k) for k in (
            "date", "summary", "mode", "pushed_at", "push_status", "push_detail")} if rec else {},
    }


def post_webhook(url: str, payload: dict[str, Any], timeout: float = 3.0) -> tuple[bool, str]:
    """向外部 webhook 推送 JSON；失败不抛异常（返回 ok=False + 简短原因）。"""
    import httpx
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(url, json=payload)
        if 200 <= r.status_code < 300:
            return True, f"http {r.status_code}"
        return False, f"http {r.status_code}"[:120]
    except Exception as exc:  # noqa: BLE001 - 推送失败不影响摘要生成
        return False, f"{type(exc).__name__}: {exc}"[:120]


def push_daily_digest(con: sqlite3.Connection, actor: Actor, *,
                      date_str: str | None = None, polish: bool = False,
                      force: bool = False) -> dict[str, Any]:
    """生成（如缺失）并推送某日摘要；记录推送状态。"""
    date_label = (insights_svc.day_range(date_str)[2] if date_str
                  else insights_svc.day_range(None)[2])
    existing = _read_digest(con, date_label)
    summary: dict[str, Any] | None = None
    rec = existing
    need_generate = existing is None or (force and polish) or (
        polish and existing.get("mode") == "template")
    if need_generate:
        gen = generate_daily_digest(con, actor, date_str=date_label, polish=polish)
        rec = gen["record"]
        summary = gen["summary"]
    url = os.environ.get("NVR_DIGEST_WEBHOOK_URL", "").strip()
    ts = now_ms()
    digest_text = (summary or {}).get("text") or (rec or {}).get("summary") or ""
    facts_row = con.execute("SELECT facts_json FROM daily_digests WHERE date=?",
                            (date_label,)).fetchone()
    if not url:
        status, detail = "skipped", "未配置 NVR_DIGEST_WEBHOOK_URL"
    else:
        ok, detail = post_webhook(url, {
            "type": "ai_nvr.daily_digest", "date": date_label, "summary": digest_text,
            "mode": (rec or {}).get("mode") or (summary or {}).get("mode") or "template",
            "facts": _loads(facts_row["facts_json"] if facts_row is not None else None),
            "ts": ts,
        })
        status = "success" if ok else "failed"
    con.execute(
        "UPDATE daily_digests SET pushed_at=?, push_status=?, push_detail=?, updated_at=? "
        "WHERE date=?",
        (ts if status != "skipped" else None, status, detail, ts, date_label),
    )
    return {
        "date": date_label, "summary": digest_text,
        "mode": (rec or {}).get("mode") or (summary or {}).get("mode") or "template",
        "push_status": status, "push_detail": detail,
        "webhook_configured": bool(url),
    }


def list_digests(con: sqlite3.Connection, *, limit: int = 14) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT * FROM daily_digests ORDER BY date DESC LIMIT ?", (max(1, min(limit, 60)),)
    ).fetchall()
    return [{
        "date": r["date"], "summary": r["summary"], "mode": r["mode"],
        "pushed_at": r["pushed_at"], "push_status": r["push_status"],
        "push_detail": r["push_detail"], "updated_at": r["updated_at"],
    } for r in rows]


# ============================================================================
# 进程内定时调度（守护线程；默认关闭）
# ============================================================================
def _scheduler_enabled() -> bool:
    return os.environ.get("NVR_DIGEST_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def _cron_hhmm() -> str:
    raw = os.environ.get("NVR_DIGEST_CRON", "07:30").strip()
    try:
        hh, mm = raw.split(":")
        int(hh), int(mm)
        return f"{int(hh):02d}:{int(mm):02d}"
    except (ValueError, AttributeError):
        return "07:30"


def _first_admin(con: sqlite3.Connection) -> Actor | None:
    row = con.execute(
        "SELECT u.id FROM users u JOIN roles r ON r.id = u.role_id "
        "WHERE r.code = 'admin' AND u.status = 'active' AND u.must_change_password = 0 "
        "ORDER BY u.id LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    from nvr_api.permission.rbac import load_actor
    return load_actor(con, int(row["id"]))


def run_due_digest(now: datetime | None = None, *, force: bool = False) -> dict[str, Any] | None:
    """若当前到点且昨天尚未成功推送，则生成并推送昨日摘要。返回结果或 None。"""
    dt = now or datetime.now().astimezone()
    if not force and dt.strftime("%H:%M") != _cron_hhmm():
        return None
    yesterday = (dt - timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        with transaction() as con:
            row = con.execute(
                "SELECT push_status FROM daily_digests WHERE date=?", (yesterday,)
            ).fetchone()
            if row is not None and row["push_status"] == "success" and not force:
                return None
            actor = _first_admin(con)
            if actor is None:
                return None
            res = push_daily_digest(con, actor, date_str=yesterday, polish=True)
            from nvr_api.audit.service import append_audit
            append_audit(
                con, actor=actor.user_id, actor_type="human", ts=now_ms(),
                action="insight.digest.push", target=f"date:{yesterday}",
                params={"date": yesterday, "auto": True, "push_status": res["push_status"],
                        "webhook_configured": res["webhook_configured"]},
                risk_level="low", result="success" if res["push_status"] != "failed" else "failed",
                confirm_status="none", request_id="", ai_session_id=None,
            )
            return res
    except Exception:  # noqa: BLE001 - 调度失败只记日志，不影响主服务
        log.exception("daily digest scheduler failed")
        return None


_STARTED = {"lock": threading.Lock(), "thread": None, "stop": None}


def maybe_start_scheduler() -> bool:
    """按环境变量决定是否启动守护线程（幂等）。"""
    if not _scheduler_enabled():
        return False
    with _STARTED["lock"]:
        t = _STARTED["thread"]
        if t is not None and t.is_alive():
            return True
        stop = threading.Event()
        _STARTED["stop"] = stop

        def _loop() -> None:
            while not stop.wait(20):
                try:
                    run_due_digest()
                except Exception:  # noqa: BLE001
                    log.exception("digest loop error")

        th = threading.Thread(target=_loop, name="ai-nvr-digest", daemon=True)
        _STARTED["thread"] = th
        th.start()
        return True
