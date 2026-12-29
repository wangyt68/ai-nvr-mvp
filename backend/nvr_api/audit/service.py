"""AuditLog 只追加写入与哈希链校验（FR-18/M5，复用 shared.utils）。

hash = HMAC-SHA256(key, prev_hash || canonical_json(除 hash 外所有列))，
与 shared.utils.verify_audit_chain 的字段集合严格一致；数据库触发器禁止 UPDATE/DELETE。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import shared.utils as _shared_utils
from shared.utils import (
    GENESIS_HASH, audit_hash, canonical_json, new_id, now_ms, verify_audit_chain,
)

# 兼容 shim：shared.utils.load_audit_hmac_key 在密钥文件已存在分支误对 bytes 调用 .encode()，
# 本模块不改 shared/ 只读真源，仅在进程内修正其返回值类型，仍复用 audit_hash / verify_audit_chain。
_ORIG_LOAD_AUDIT_KEY = _shared_utils.load_audit_hmac_key


def _safe_load_audit_key() -> bytes:
    path = os.environ.get("NVR_AUDIT_HMAC_KEY_FILE")
    if path and Path(path).exists():
        raw = Path(path).read_bytes().strip()
        return raw if isinstance(raw, bytes) else raw.encode("utf-8")
    return _ORIG_LOAD_AUDIT_KEY()


_shared_utils.load_audit_hmac_key = _safe_load_audit_key

from nvr_api.common import canonical_params, read_conn, transaction

_AUDIT_COLUMNS = (
    "id", "actor", "actor_type", "ts", "action", "target", "params",
    "risk_level", "result", "confirm_status", "parser_version", "prompt_version",
    "request_id", "ai_session_id", "invocation_id", "prev_hash", "created_at",
)


def append_audit(
    con: sqlite3.Connection,
    *,
    actor: int,
    actor_type: str,
    ts: int | None = None,
    action: str,
    target: str = "",
    params: Any = None,
    risk_level: str = "low",
    result: str = "success",
    confirm_status: str = "none",
    parser_version: str | None = None,
    prompt_version: str | None = None,
    request_id: str = "",
    ai_session_id: str | None = None,
    invocation_id: int | None = None,
) -> int:
    """在已有事务中追加一条审计记录，返回自增 id。"""
    ts = ts or now_ms()
    last = con.execute("SELECT hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    prev_hash = last["hash"] if last is not None else GENESIS_HASH
    next_id = int(con.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM audit_logs").fetchone()[0])
    params_str = params if isinstance(params, str) else canonical_params(params)
    fields = {
        "id": next_id,
        "actor": int(actor or 0),
        "actor_type": actor_type,
        "ts": int(ts),
        "action": str(action),
        "target": str(target),
        "params": params_str,
        "risk_level": risk_level,
        "result": result,
        "confirm_status": confirm_status,
        "parser_version": parser_version,
        "prompt_version": prompt_version,
        "request_id": str(request_id or ""),
        "ai_session_id": ai_session_id,
        "invocation_id": invocation_id,
        "prev_hash": prev_hash,
        "created_at": int(ts),
    }
    assert set(fields) == set(_AUDIT_COLUMNS)
    digest = audit_hash(prev_hash, fields)
    con.execute(
        "INSERT INTO audit_logs(" + ",".join(_AUDIT_COLUMNS + ("hash",)) + ") VALUES ("
        + ",".join("?" for _ in range(len(_AUDIT_COLUMNS) + 1)) + ")",
        tuple(fields.values()) + (digest,),
    )
    return next_id


def list_audit_logs(
    *, actor_type: str | None = None, action: str | None = None,
    actor: int | None = None, risk_level: str | None = None,
    result: str | None = None, page: int = 1, page_size: int = 20,
    verify: bool = False,
) -> dict[str, Any]:
    """按筛选条件分页查询审计；可选附带哈希链完整性校验结果。"""
    where, args = [], []
    if actor_type in ("human", "ai"):
        where.append("actor_type = ?")
        args.append(actor_type)
    if action:
        where.append("action LIKE ?")
        args.append(f"%{action}%")
    if actor is not None:
        where.append("actor = ?")
        args.append(actor)
    if risk_level in ("low", "medium", "high"):
        where.append("risk_level = ?")
        args.append(risk_level)
    if result:
        where.append("result = ?")
        args.append(result)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with read_conn() as con:
        total = int(con.execute("SELECT COUNT(*) FROM audit_logs" + clause, args).fetchone()[0])
        rows = con.execute(
            "SELECT * FROM audit_logs" + clause + " ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [page_size, (page - 1) * page_size],
        ).fetchall()
        items = [_row_to_dict(r) for r in rows]
        chain_ok, chain_count = (True, total)
        if verify:
            all_rows = con.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
            chain_ok, chain_count = verify_audit_chain(all_rows)
        return {
            "items": items, "total": total, "page": page, "page_size": page_size,
            "chain_valid": chain_ok, "chain_verified_count": chain_count,
        }


def verify_chain() -> dict[str, Any]:
    with read_conn() as con:
        rows = con.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
        ok, count = verify_audit_chain(rows)
        return {"valid": ok, "verified_count": count, "total": len(rows)}


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    raw = d.get("params")
    if isinstance(raw, str):
        try:
            d["params"] = json.loads(raw)
        except (ValueError, TypeError):
            d["params"] = {}
    return d


# ============================================================================
# 审计根外部锚定（anchor）：把链尾哈希写入独立只追加文件 + 可选外部 webhook
# ============================================================================

_ANCHOR_BODY_KEYS = ("anchor_id", "created_at", "audit_count", "last_id", "last_hash")


def anchor_dir() -> Path:
    raw = os.environ.get("NVR_AUDIT_ANCHOR_DIR")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[3] / "data" / "audit_anchors"


def _anchor_file() -> Path:
    return anchor_dir() / "anchors.jsonl"


def _read_anchors() -> list[dict[str, Any]]:
    """按写入顺序读取全部锚点记录（坏行跳过，不抛错）。"""
    p = _anchor_file()
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except OSError:
        return []
    return out


def list_anchors(limit: int = 50) -> list[dict[str, Any]]:
    """最近优先返回锚点列表。"""
    try:
        n = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        n = 50
    return list(reversed(_read_anchors()))[:n]


def _anchor_digest(rec: dict[str, Any]) -> str:
    body = {k: rec.get(k) for k in _ANCHOR_BODY_KEYS}
    return audit_hash(str(rec.get("last_hash") or ""), body)


def create_anchor(*, actor_id: int = 0, note: str = "") -> dict[str, Any]:
    """锚定当前审计链尾：本地只追加文件 + 可选推送到 NVR_AUDIT_ANCHOR_URL。

    锚点记录自身的完整性由 HMAC(anchor_hash) 保护；外部推送失败不会阻断本地锚定，
    结果写入 audit.anchor 审计参数（external.ok / detail）供追溯。
    """
    with transaction() as con:
        rows = con.execute("SELECT id, hash FROM audit_logs ORDER BY id ASC").fetchall()
        if not rows:
            return {"anchor_id": "", "audit_count": 0, "created_at": now_ms(), "empty": True,
                    "external": {"configured": False, "ok": False, "detail": "no_audit_rows"}}
        last = rows[-1]
        body = {
            "anchor_id": new_id("anc_"),
            "created_at": now_ms(),
            "audit_count": len(rows),
            "last_id": int(last["id"]),
            "last_hash": str(last["hash"]),
        }
        rec: dict[str, Any] = {**body, "anchor_hash": audit_hash(body["last_hash"], body)}
        if note:
            rec["note"] = str(note)[:200]
        d = anchor_dir()
        d.mkdir(parents=True, exist_ok=True)
        with _anchor_file().open("a", encoding="utf-8") as f:
            f.write(canonical_json(rec) + "\n")
        url = os.environ.get("NVR_AUDIT_ANCHOR_URL", "").strip()
        ext: dict[str, Any] = {"configured": bool(url), "ok": False, "detail": "not_configured"}
        if url:
            try:
                import httpx
                headers = {"Content-Type": "application/json"}
                tok = os.environ.get("NVR_AUDIT_ANCHOR_TOKEN", "").strip()
                if tok:
                    headers["Authorization"] = f"Bearer {tok}"
                with httpx.Client(timeout=3.0) as client:
                    rr = client.post(url, json=rec, headers=headers)
                ext = {"configured": True, "ok": 200 <= rr.status_code < 300,
                       "detail": f"HTTP {rr.status_code}"}
            except Exception as exc:  # 外部锚定不可用不影响本地锚点
                ext = {"configured": True, "ok": False, "detail": type(exc).__name__}
        append_audit(
            con, actor=int(actor_id or 0), actor_type="human", action="audit.anchor",
            target=f"anchor:{body['anchor_id']}",
            params={
                "audit_count": body["audit_count"], "last_id": body["last_id"],
                "last_hash": body["last_hash"], "anchor_hash": rec["anchor_hash"],
                "external": ext,
            },
            risk_level="low", result="success", confirm_status="not_required", request_id="",
        )
        return {**rec, "external": ext}


def verify_anchors() -> dict[str, Any]:
    """校验全部锚点：HMAC 完整、链上对应位置哈希一致、当前哈希链仍完整。"""
    recs = _read_anchors()
    with read_conn() as con:
        rows = con.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
        chain_ok, chain_count = verify_audit_chain(rows)
        by_id = {int(r["id"]): str(r["hash"]) for r in rows}
    checks: list[dict[str, Any]] = []
    all_ok = True
    for rec in recs:
        hash_ok = str(rec.get("anchor_hash") or "") == _anchor_digest(rec)
        chain_match = by_id.get(int(rec.get("last_id") or 0)) == str(rec.get("last_hash") or "")
        ok = bool(hash_ok and chain_match)
        all_ok = all_ok and ok
        checks.append({
            "anchor_id": str(rec.get("anchor_id") or ""),
            "created_at": int(rec.get("created_at") or 0),
            "audit_count": int(rec.get("audit_count") or 0),
            "last_id": int(rec.get("last_id") or 0),
            "hash_ok": hash_ok,
            "chain_match": chain_match,
            "ok": ok,
        })
    latest = checks[-1] if checks else None
    return {
        "valid": bool(all_ok and chain_ok),
        "chain_valid": bool(chain_ok),
        "chain_verified_count": chain_count,
        "audit_total": len(rows),
        "anchor_count": len(checks),
        "latest": latest,
        "anchors": list(reversed(checks))[:20],
        "external_configured": bool(os.environ.get("NVR_AUDIT_ANCHOR_URL", "").strip()),
    }


# ============================================================================
# 审计导出：服务端生成 CSV（带导出人/时间/锚点水印）+ 导出留痕（audit.export）
# ============================================================================

_EXPORT_HEADERS = [
    "id", "时间", "发起人", "来源类型", "动作", "目标", "风险等级", "结果", "确认状态",
    "参数", "request_id", "哈希链节点", "prev_hash", "导出人", "导出时间", "锚点ID",
]


def _csv_safe(v: Any) -> str:
    """防 CSV 公式注入：以 = + - @ 开头的单元格前置单引号。"""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def export_audit_csv(
    *, actor_id: int, actor_name: str, actor_type: str | None = None,
    action: str | None = None, risk_level: str | None = None,
    result: str | None = None, reason: str = "", max_rows: int = 5000,
) -> dict[str, Any]:
    """生成带水印的审计 CSV，并追加一条 audit.export 审计记录（含文件 SHA-256）。"""
    where, args = [], []
    if actor_type in ("human", "ai"):
        where.append("actor_type = ?")
        args.append(actor_type)
    if action:
        where.append("action LIKE ?")
        args.append(f"%{action}%")
    if risk_level in ("low", "medium", "high"):
        where.append("risk_level = ?")
        args.append(risk_level)
    if result:
        where.append("result = ?")
        args.append(result)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    limit = max(1, min(int(max_rows), 20000))
    with read_conn() as con:
        rows = con.execute(
            "SELECT * FROM audit_logs" + clause + " ORDER BY id ASC LIMIT ?",
            args + [limit + 1],
        ).fetchall()
    truncated = len(rows) > limit
    rows = rows[:limit]
    anchors = _read_anchors()
    anchor_id = str(anchors[-1].get("anchor_id") or "") if anchors else ""
    exported_at = now_ms()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exported_at / 1000))
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(_EXPORT_HEADERS)
    for row in rows:
        d = dict(row)
        params = d.get("params")
        if isinstance(params, str):
            try:
                params = json.dumps(json.loads(params), ensure_ascii=False)
            except (TypeError, ValueError):
                pass
        writer.writerow([_csv_safe(x) for x in (
            d.get("id"), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(d.get("ts") or 0) / 1000)),
            d.get("actor"), d.get("actor_type"), d.get("action"), d.get("target"),
            d.get("risk_level"), d.get("result"), d.get("confirm_status"),
            params, d.get("request_id"), d.get("hash"), d.get("prev_hash"),
            actor_name, stamp, anchor_id,
        )])
    csv_text = "\ufeff" + buf.getvalue()
    sha = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
    with transaction() as con:
        append_audit(
            con, actor=int(actor_id or 0), actor_type="human", action="audit.export",
            target=f"rows:{len(rows)}",
            params={
                "reason": str(reason or "")[:200], "rows": len(rows), "truncated": truncated,
                "sha256": sha, "latest_anchor": anchor_id,
                "filters": {"actor_type": actor_type or "", "action": action or "",
                            "risk_level": risk_level or "", "result": result or ""},
            },
            risk_level="low", result="success", confirm_status="not_required", request_id="",
        )
    return {
        "filename": f"ai-nvr-audit-{time.strftime('%Y%m%d-%H%M%S', time.localtime(exported_at / 1000))}.csv",
        "csv": csv_text, "sha256": sha, "rows": len(rows), "truncated": truncated,
        "anchor_id": anchor_id, "exported_at": exported_at, "exported_by": actor_name,
    }
