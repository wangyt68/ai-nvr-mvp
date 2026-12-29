"""事件写入与查询（FR-05；events 表由 database.sql 约束 type/severity/ack_status）。"""
from __future__ import annotations

import sqlite3
import threading
from typing import Any

from shared.utils import now_ms

VALID_EVENT_TYPES = frozenset({
    "motion_detection", "video_loss", "device_offline", "disk_error", "illegal_login",
})
VALID_SEVERITIES = frozenset({"info", "warning", "critical"})


def emit_event(
    db_path: str,
    channel_id: int,
    event_type: str,
    *,
    severity: str = "info",
    description: str = "",
    confidence: float | None = None,
    ts: int | None = None,
    attributes: dict[str, Any] | None = None,
) -> int | None:
    """写入一条事件，返回事件 id；失败返回 None（不阻断录像主链路）。"""
    import json

    if event_type not in VALID_EVENT_TYPES or severity not in VALID_SEVERITIES:
        return None
    now = now_ms()
    # 短超时 + 不重复设 journal_mode（已持久化 WAL）：DB 忙时快速失败，不拖住调用方线程
    con = sqlite3.connect(db_path, timeout=1.0)
    try:
        con.execute("PRAGMA busy_timeout = 1000")
        con.execute("PRAGMA foreign_keys = ON")
        cur = con.execute(
            "INSERT INTO events (channel_id, ts, type, severity, ack_status, "
            "attributes_json, confidence, description, created_at, updated_at) "
            "VALUES (?,?,?,?,'pending',?,?,?,?,?)",
            (
                int(channel_id), ts or now, event_type, severity,
                json.dumps(attributes, ensure_ascii=False) if attributes else None,
                confidence, description, now, now,
            ),
        )
        con.commit()
        return int(cur.lastrowid)
    except sqlite3.Error:
        return None
    finally:
        con.close()


def query_events(
    db_path: str,
    *,
    start: int | None = None,
    end: int | None = None,
    channel_ids: list[int] | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """按时间/通道查询 events（供 /internal/events 与 event.query 工具）。"""
    con = sqlite3.connect(db_path, timeout=5.0)
    con.row_factory = sqlite3.Row
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if start is not None:
            clauses.append("ts >= ?")
            params.append(int(start))
        if end is not None:
            clauses.append("ts <= ?")
            params.append(int(end))
        if channel_ids:
            marks = ",".join("?" for _ in channel_ids)
            clauses.append(f"channel_id IN ({marks})")
            params.extend(int(c) for c in channel_ids)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = con.execute(
            f"SELECT * FROM events{where} ORDER BY ts DESC LIMIT ?",
            (*params, int(limit)),
        ).fetchall()
        events = [dict(r) for r in rows]
        return {"events": events, "total": len(events)}
    except sqlite3.Error:
        return {"events": [], "total": 0}
    finally:
        con.close()


class EventSimulator:
    """dev 环境模拟事件源：定时产出 motion_detection 事件（独立守护线程，可停）。"""

    def __init__(self, db_path: str, channel_ids: list[int], interval_sec: float = 15.0):
        self.db_path = db_path
        self.channel_ids = channel_ids
        self.interval_sec = interval_sec
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="event-simulator")
        self._thread.start()

    def _loop(self) -> None:
        idx = 0
        while not self._stop.wait(self.interval_sec):
            if not self.channel_ids:
                continue
            cid = self.channel_ids[idx % len(self.channel_ids)]
            idx += 1
            emit_event(
                self.db_path, cid, "motion_detection", severity="info",
                description="模拟移动侦测事件（dev 测试源）", confidence=0.85,
            )

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
