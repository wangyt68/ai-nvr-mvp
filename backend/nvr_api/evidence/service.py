"""P1 证据层服务：跨设备统一事件、可验证据包与 6 个只读/提案工具。

设计边界：
  - 只做结构化证据，不接触画面像素；事件源由 ONVIF / GB28181 / 外部视觉适配器归一化写入。
  - 六个工具全部强类型校验、按通道范围授权、写 HMAC 审计链。
  - propose_change 只生成签名变更提案，P1 不提供 execute，不下发任何设备写。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from shared.evidence_schema import canonical_json, normalize_event, normalize_event_type, sha256_hex
from shared.schemas.evidence_tools import EVIDENCE_TOOL_REGISTRY, validate_evidence_tool
from shared.utils import new_id, now_ms
from nvr_api.audit.service import append_audit

ADAPTER_VERSION = "evidence-0.1.0"


def _escape_like(value: str) -> str:
    """转义 LIKE 通配符，避免用户输入 % / _ 改变查询语义。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class EvidenceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class EvidenceService:
    def __init__(
        self,
        con: sqlite3.Connection,
        *,
        actor_id: int = 0,
        allowed_channel_ids: set[int] | None = None,
        propose_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ):
        self.con = con
        self.actor_id = actor_id
        self.allowed_channel_ids = allowed_channel_ids
        self.propose_fn = propose_fn

    def _assert_scope(self, channel_id: int) -> None:
        if self.allowed_channel_ids is not None and int(channel_id) not in self.allowed_channel_ids:
            raise EvidenceError("FORBIDDEN", f"channel {channel_id} out of scope")

    def _audit(self, action: str, target: str, params: Any, *, result: str = "success") -> None:
        append_audit(
            self.con, actor=self.actor_id, actor_type="ai", action=action,
            target=target, params=params, risk_level="low", result=result,
            request_id=new_id("req_"),
        )

    def upsert_device_channel(self, channel_id: int, catalog: dict[str, Any]) -> dict[str, Any]:
        self._assert_scope(channel_id)
        ts = now_ms()
        self.con.execute(
            "INSERT INTO device_channels(channel_id,source_protocol,vendor_device_id,"
            "gb28181_code,capabilities_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(channel_id) DO UPDATE SET source_protocol=excluded.source_protocol,"
            "vendor_device_id=excluded.vendor_device_id,gb28181_code=excluded.gb28181_code,"
            "capabilities_json=excluded.capabilities_json,updated_at=excluded.updated_at",
            (int(channel_id), catalog["source_protocol"], catalog.get("vendor_device_id", ""),
             catalog.get("gb28181_code", ""), canonical_json(catalog.get("capabilities", {})),
             ts, ts),
        )
        self._audit("evidence.upsert_channel", str(channel_id), {"protocol": catalog["source_protocol"]})
        return {"channel_id": int(channel_id), **catalog}

    def ingest_event(self, *, raw_payload: dict[str, Any], channel_id: int,
                     source_protocol: str, source_event_id: str = "",
                     raw_type: str = "", start_ms: int = 0, end_ms: int | None = None,
                     confidence: float | None = None) -> int:
        """把任意协议事件归一化为 events_v2，按 (protocol, channel, event_id, start_ms) 幂等去重。"""
        self._assert_scope(channel_id)
        try:
            row = normalize_event(
                channel_id=channel_id, source_protocol=source_protocol,
                source_event_id=source_event_id, raw_type=raw_type,
                start_ms=start_ms, end_ms=end_ms if end_ms is not None else start_ms,
                raw_payload=raw_payload, confidence=confidence,
            )
        except ValueError as exc:
            raise EvidenceError("INVALID_PARAM", str(exc)) from None
        cur = self.con.execute(
            "INSERT OR IGNORE INTO events_v2(channel_id,source_protocol,source_event_id,raw_type,"
            "event_type,raw_payload_hash,start_ms,end_ms,confidence,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row["channel_id"], row["source_protocol"], row["source_event_id"],
             row["raw_type"], row["event_type"], row["raw_payload_hash"],
             row["start_ms"], row["end_ms"], row["confidence"], now_ms()),
        )
        if cur.rowcount:
            self._audit("evidence.ingest", str(channel_id),
                        {"event_type": row["event_type"], "raw_payload_hash": row["raw_payload_hash"]})
        got = self.con.execute(
            "SELECT id FROM events_v2 WHERE source_protocol=? AND channel_id=? "
            "AND source_event_id=? AND start_ms=?",
            (row["source_protocol"], row["channel_id"], row["source_event_id"], row["start_ms"]),
        ).fetchone()
        return int(got["id"])

    def get_event(self, event_id: int) -> dict[str, Any]:
        row = self.con.execute("SELECT * FROM events_v2 WHERE id=?", (int(event_id),)).fetchone()
        if row is None:
            raise EvidenceError("NOT_FOUND", f"event {event_id} not found")
        self._assert_scope(row["channel_id"])
        return dict(row)

    def _fact_of(self, ev: dict[str, Any]) -> dict[str, Any]:
        return {
            "event_id": ev["id"], "event_type": ev["event_type"], "raw_type": ev["raw_type"],
            "source_protocol": ev["source_protocol"], "start_ms": ev["start_ms"],
            "end_ms": ev["end_ms"], "confidence": ev["confidence"],
        }

    def _pack_view(self, row: Any) -> dict[str, Any]:
        return {
            "pack_id": row["pack_id"], "event_id": row["event_id"],
            "channel_id": row["channel_id"],
            "time_range": {"start": row["window_start_ms"], "end": row["window_end_ms"]},
            "facts": json.loads(row["facts_json"] or "[]"),
            "provenance": json.loads(row["provenance_json"] or "{}"),
            "chain_hash": row["chain_hash"],
        }

    def build_evidence_pack(self, event_id: int, *, pre_ms: int = 10000,
                            post_ms: int = 10000) -> dict[str, Any]:
        """幂等固化证据包：同事件同时间窗复用既有包，不重复插入、不改写已有证据。"""
        ev = self.get_event(event_id)
        start = max(0, int(ev["start_ms"]) - int(pre_ms))
        end = int(ev["end_ms"]) + int(post_ms)
        existing = self.con.execute(
            "SELECT * FROM evidence_packs WHERE event_id=? AND window_start_ms=? AND window_end_ms=? "
            "ORDER BY created_at LIMIT 1", (int(ev["id"]), start, end),
        ).fetchone()
        if existing is not None:
            self._sync_event_pack_ref(ev, existing["pack_id"])
            return self._pack_view(existing)

        facts = [self._fact_of(ev)]
        provenance = {
            "raw_payload_hash": ev["raw_payload_hash"],
            "adapter_version": ADAPTER_VERSION,
            "snapshot_sha256": ev["snapshot_sha256"],
            "clip_ref": f"/api/playback/clip?channel_id={ev['channel_id']}&start={start}&end={end}",
        }
        chain_hash = sha256_hex({"event_id": ev["id"], "facts": facts, "provenance": provenance})
        pack_id = "pack_" + sha256_hex(
            {"event_id": ev["id"], "start": start, "end": end})[:16]
        self.con.execute(
            "INSERT OR IGNORE INTO evidence_packs(pack_id,event_id,channel_id,window_start_ms,"
            "window_end_ms,keyframe_sha256,clip_sha256,facts_json,provenance_json,chain_hash,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pack_id, ev["id"], ev["channel_id"], start, end,
             ev["snapshot_sha256"], "", canonical_json(facts),
             canonical_json(provenance), chain_hash, now_ms()),
        )
        self._sync_event_pack_ref(ev, pack_id)
        self._audit("evidence.pack", pack_id, {"event_id": ev["id"], "chain_hash": chain_hash})
        row = self.con.execute(
            "SELECT * FROM evidence_packs WHERE pack_id=?", (pack_id,)).fetchone()
        return self._pack_view(row) if row is not None else {
            "pack_id": pack_id, "event_id": ev["id"], "channel_id": ev["channel_id"],
            "time_range": {"start": start, "end": end}, "facts": facts,
            "provenance": provenance, "chain_hash": chain_hash,
        }

    def _sync_event_pack_ref(self, ev: dict[str, Any], pack_id: str) -> None:
        """仅在 events_v2 尚未指向该证据包时写入引用；不触碰任何不可变证据字段。"""
        if ev.get("evidence_pack_id") == pack_id:
            return
        self.con.execute(
            "UPDATE events_v2 SET evidence_pack_id=? WHERE id=? AND evidence_pack_id=''",
            (pack_id, ev["id"]),
        )

    def describe_event(self, event_id: int, question: str = "") -> dict[str, Any]:
        """纯只读模板描述：从事件行直接出事实，不写证据包、不改 events_v2。"""
        ev = self.get_event(event_id)
        fact = self._fact_of(ev)
        label = {
            "motion": "移动侦测", "human": "人员出现", "vehicle": "车辆出现",
            "object_left": "物品遗留", "perimeter": "周界异常", "video_loss": "视频丢失",
            "device_offline": "设备离线", "disk_error": "磁盘异常",
            "illegal_login": "非法登录", "unclassified": "未分类事件",
        }.get(fact["event_type"], fact["event_type"])
        existing_pack = str(ev.get("evidence_pack_id") or "")
        return {
            "summary": f"{fact['start_ms']} 通道 {ev['channel_id']} 发生「{label}」"
                       f"（协议 {fact['source_protocol']}，置信度 {fact['confidence']}）",
            "facts_refs": [existing_pack] if existing_pack else [],
            "mode": "template", "grounded": True,
        }

    def call_tool(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        spec = EVIDENCE_TOOL_REGISTRY.get(name)
        if spec is None:
            raise EvidenceError("TOOL_NOT_ALLOWED", f"evidence tool not allowed: {name}")
        validated = validate_evidence_tool(name, params or {})
        p = validated.model_dump(exclude_none=True)

        if name == "list_cameras":
            rows = self.con.execute(
                "SELECT c.id,c.name,c.status,dc.source_protocol,dc.capabilities_json "
                "FROM channels c LEFT JOIN device_channels dc ON dc.channel_id=c.id ORDER BY c.id"
            ).fetchall()
            items = []
            for r in rows:
                if self.allowed_channel_ids is not None and r["id"] not in self.allowed_channel_ids:
                    continue
                caps = json.loads(r["capabilities_json"] or "{}")
                items.append({"channel_id": r["id"], "name": r["name"], "status": r["status"],
                              "protocol": r["source_protocol"] or "", "capabilities": caps})
            data = {"items": items, "total": len(items)}
        elif name == "search_events":
            requested = [int(x) for x in (p.get("channel_ids") or [])]
            if self.allowed_channel_ids is not None:
                # 数据范围在 SQL 层下推：显式请求的通道与授权通道取交集，无交集返回空结果
                effective = sorted(set(requested) & set(self.allowed_channel_ids)) if requested \
                    else sorted(self.allowed_channel_ids)
            else:
                effective = sorted(set(requested)) if requested else None
            if effective is not None and not effective:
                data = {"items": [], "total": 0}
            else:
                clauses, args = [], []
                if effective is not None:
                    clauses.append("channel_id IN (" + ",".join("?" for _ in effective) + ")")
                    args.extend(effective)
                tr = p.get("time_range")
                if tr:
                    clauses.append("start_ms>=? AND end_ms<=?")
                    args.extend([tr["start"], tr["end"]])
                q = str(p.get("query") or "").strip()
                if q:
                    et = normalize_event_type(q)
                    if et != "unclassified":
                        clauses.append("event_type=?")
                        args.append(et)
                    else:
                        clauses.append("(raw_type LIKE ? ESCAPE '\\' OR CAST(id AS TEXT)=?)")
                        args.extend([f"%{_escape_like(q)}%", q])
                where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
                rows = self.con.execute(
                    f"SELECT id,channel_id,event_type,start_ms,end_ms FROM events_v2{where} "
                    f"ORDER BY start_ms DESC LIMIT ?", (*args, int(p.get("limit", 20))),
                ).fetchall()
                items = [dict(r) for r in rows]
                data = {"items": items, "total": len(items)}
        elif name == "get_evidence_pack":
            data = self.build_evidence_pack(int(p["event_id"]), pre_ms=p.get("pre_ms", 10000),
                                            post_ms=p.get("post_ms", 10000))
        elif name == "describe_event":
            data = self.describe_event(int(p["event_id"]), p.get("question", ""))
        elif name == "audit_query":
            clauses, args = [], []
            tr = p.get("time_range")
            if tr:
                clauses.append("created_at>=? AND created_at<=?")
                args.extend([tr["start"], tr["end"]])
            if p.get("event_id") is not None:
                eid = int(p["event_id"])
                clauses.append("(target IN (?, ?) OR params LIKE ?)")
                args.extend([f"event:{eid}", str(eid), f'%"event_id":{eid}%'])
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = self.con.execute(
                "SELECT id,actor,actor_type,action,target,risk_level,result,prev_hash,hash,created_at "
                f"FROM audit_logs{where} ORDER BY id DESC LIMIT 50", args,
            ).fetchall()
            data = {"items": [dict(r) for r in rows], "total": len(rows)}
        elif name == "propose_change":
            proposal = self.propose_fn(p["tool"], p["params"]) if self.propose_fn else {
                "tool": p["tool"], "status": "PROPOSAL_ONLY", "executable": False,
                "notice": "P1 仅生成签名提案，不提供 execute，不下发任何设备写",
                "impact_digest": sha256_hex({"tool": p["tool"], "params": p["params"]}),
            }
            data = {"proposal": proposal, "status": "PROPOSAL_ONLY", "executable": False}
        else:  # pragma: no cover
            raise EvidenceError("TOOL_NOT_ALLOWED", name)
        self._audit(f"evidence.{name}", "", p)
        return {"tool": name, "status": "OK", "readonly": spec.readonly, "data": data}
