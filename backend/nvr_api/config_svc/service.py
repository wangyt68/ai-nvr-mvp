"""配置服务实现（FR-01/03/05/06），全部使用参数化 SQL。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from shared.constants import CAP_CONFIG, CAP_PLAYBACK, CAP_PREVIEW, CHANNEL_ONLINE, MAX_CHANNELS
from shared.schemas.tool_registry import sanitize_name
from shared.utils import canonical_json, now_ms

from nvr_api.common import NvrError, get_config_int
from nvr_api.permission.rbac import (
    Actor, assert_capability, assert_channel_access, authorized_channels,
)


# ---------- 通道 ----------
def _channel_dict(row: sqlite3.Row, *, include_credentials: bool = False) -> dict[str, Any]:
    d = {
        "id": row["id"], "name": row["name"], "group": row["group_name"],
        "protocol": row["protocol"], "ip": row["ip"], "port": row["port"],
        "enabled": bool(row["enabled"]), "status": row["status"],
        "last_heartbeat_at": row["last_heartbeat_at"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
    if include_credentials:
        # 仅返回密钥文件引用，绝不返回明文设备口令
        d["credential_ref"] = row["credential_ref"]
        d["main_stream_url"] = row["main_stream_url"]
        d["sub_stream_url"] = row["sub_stream_url"]
    return d


def list_channels(con: sqlite3.Connection, actor: Actor,
                  flt: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """按数据范围下推过滤（先 SQL 过滤再返回，禁止前端取全量再隐藏）。"""
    scope = authorized_channels(con, actor, CAP_PREVIEW)
    if not scope:
        return []
    placeholders = ",".join("?" for _ in scope)
    sql = f"SELECT * FROM channels WHERE id IN ({placeholders})"
    args: list[Any] = sorted(scope)
    flt = flt or {}
    if flt.get("group"):
        sql += " AND group_name = ?"
        args.append(str(flt["group"])[:64])
    if flt.get("name"):
        sql += " AND name LIKE ?"
        args.append("%" + str(flt["name"])[:64] + "%")
    if flt.get("status") in ("online", "offline"):
        sql += " AND status = ?"
        args.append(flt["status"])
    sql += " ORDER BY id ASC"
    return [_channel_dict(r, include_credentials=actor.is_admin)
            for r in con.execute(sql, args).fetchall()]


def get_channel(con: sqlite3.Connection, actor: Actor, channel_id: int,
                *, capability: str = CAP_PREVIEW) -> dict[str, Any]:
    assert_channel_access(con, actor, channel_id, capability)
    row = con.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return _channel_dict(row, include_credentials=actor.is_admin)


def create_channel(con: sqlite3.Connection, actor: Actor, payload: dict[str, Any]) -> dict[str, Any]:
    """手工添加 IPC（FR-01），仅 admin + config。"""
    if not actor.is_admin:
        raise NvrError("FORBIDDEN", details={"reason": "admin_required"})
    assert_capability(actor, CAP_CONFIG)
    max_channels = get_config_int(con, "system.max_channels", MAX_CHANNELS)
    count = int(con.execute("SELECT COUNT(*) FROM channels").fetchone()[0])
    if count >= max_channels:
        raise NvrError("INVALID_PARAM", message=f"通道数已达上限 {max_channels} 路")
    name = sanitize_name(str(payload.get("name") or ""))
    if not (1 <= len(name) <= 32):
        raise NvrError("INVALID_PARAM", message="通道名净化后须为 1~32 字符")
    protocol = str(payload.get("protocol") or "").upper()
    if protocol not in ("ONVIF", "RTSP"):
        raise NvrError("INVALID_PARAM", message="protocol 仅支持 ONVIF 或 RTSP")
    ip = str(payload.get("ip") or "").strip()
    if not ip or len(ip) > 64 or any(c in ip for c in (" ", "\n", ";", "'", '"')):
        raise NvrError("INVALID_PARAM", message="IP 地址不合法")
    try:
        port = int(payload.get("port", 80))
    except (TypeError, ValueError):
        raise NvrError("INVALID_PARAM", message="端口不合法") from None
    if not (1 <= port <= 65535):
        raise NvrError("INVALID_PARAM", message="端口须在 1~65535")
    group = sanitize_name(str(payload.get("group") or ""))[:64]
    # 只存密钥文件引用，禁明文凭据
    credential_ref = str(payload.get("credential_ref") or "").strip()
    if credential_ref and not (credential_ref.startswith("env:") or credential_ref.startswith("file:")):
        raise NvrError("INVALID_PARAM", message="credential_ref 须为 env:/file: 引用，禁明文口令")
    ts = now_ms()
    cur = con.execute(
        "INSERT INTO channels(name,group_name,protocol,ip,port,credential_ref,"
        "main_stream_url,sub_stream_url,enabled,status,last_heartbeat_at,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,'offline',NULL,?,?)",
        (name, group, protocol, ip, port, credential_ref,
         str(payload.get("main_stream_url") or "")[:512],
         str(payload.get("sub_stream_url") or "")[:512],
         1 if payload.get("enabled", True) else 0, ts, ts),
    )
    cid = int(cur.lastrowid)
    # 默认生成录像策略与布防规则，避免后续配置空指针
    _ensure_default_plan_and_rule(con, cid, ts)
    # 管理员自动获得该通道全部授权
    con.execute(
        "INSERT OR IGNORE INTO user_channel_grants(user_id,channel_id,can_preview,can_playback,"
        "can_config,can_export,granted_by,created_at,updated_at) VALUES (?,?,1,1,1,1,?,?,?)",
        (actor.user_id, cid, actor.user_id, ts, ts),
    )
    row = con.execute("SELECT * FROM channels WHERE id = ?", (cid,)).fetchone()
    return _channel_dict(row, include_credentials=True)


def _ensure_default_plan_and_rule(con: sqlite3.Connection, channel_id: int, ts: int) -> None:
    con.execute(
        "INSERT OR IGNORE INTO record_plans(channel_id,policy_type,weekdays_json,time_ranges_json,"
        "trigger_type,retention_days,status,created_at,updated_at) "
        "VALUES (?,'continuous','[1,2,3,4,5,6,7]','[{\"start\":\"00:00\",\"end\":\"23:59\"}]',"
        "'none',30,'active',?,?)", (channel_id, ts, ts),
    )
    con.execute(
        "INSERT OR IGNORE INTO event_rules(channel_id,enabled,weekdays_json,time_ranges_json,"
        "status,created_at,updated_at) "
        "VALUES (?,1,'[1,2,3,4,5,6,7]','[{\"start\":\"00:00\",\"end\":\"23:59\"}]','active',?,?)",
        (channel_id, ts, ts),
    )


def get_channel_snapshot(con: sqlite3.Connection, channel_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    if row is None:
        raise NvrError("CHANNEL_NOT_FOUND", details={"channel_id": channel_id})
    return {"name": row["name"], "group_name": row["group_name"],
            "enabled": int(row["enabled"])}


def update_channel(con: sqlite3.Connection, actor: Actor, channel_id: int,
                   payload: dict[str, Any]) -> dict[str, Any]:
    """重命名/启停/分组（GUI 基座），写前先返回快照。"""
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    before = get_channel_snapshot(con, channel_id)
    fields, args = [], []
    if "name" in payload and payload["name"] is not None:
        name = sanitize_name(str(payload["name"]))
        if not (1 <= len(name) <= 32):
            raise NvrError("INVALID_PARAM", message="通道名净化后须为 1~32 字符")
        fields.append("name = ?")
        args.append(name)
    if "group" in payload and payload["group"] is not None:
        fields.append("group_name = ?")
        args.append(sanitize_name(str(payload["group"]))[:64])
    if "enabled" in payload and payload["enabled"] is not None:
        fields.append("enabled = ?")
        args.append(1 if payload["enabled"] else 0)
    if not fields:
        raise NvrError("INVALID_PARAM", message="未提供可更新字段")
    args.append(channel_id)
    con.execute("UPDATE channels SET " + ",".join(fields) + " WHERE id = ?", args)
    return {"before": before, "after": get_channel_snapshot(con, channel_id)}


def restore_channel_snapshot(con: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    con.execute(
        "UPDATE channels SET name=?, group_name=?, enabled=? WHERE id=?",
        (snapshot["name"], snapshot["group_name"], snapshot["enabled"], snapshot["id"]),
    )


# ---------- 录像策略 / 布防规则 ----------
def _plan_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "channel_id": row["channel_id"], "policy_type": row["policy_type"],
        "weekdays": json.loads(row["weekdays_json"]),
        "time_ranges": json.loads(row["time_ranges_json"]),
        "trigger_type": row["trigger_type"], "retention_days": row["retention_days"],
        "status": row["status"], "updated_at": row["updated_at"],
    }


def get_record_plan(con: sqlite3.Connection, actor: Actor, channel_id: int) -> dict[str, Any]:
    assert_channel_access(con, actor, channel_id, CAP_PREVIEW)
    row = con.execute("SELECT * FROM record_plans WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None:
        _ensure_default_plan_and_rule(con, channel_id, now_ms())
        row = con.execute("SELECT * FROM record_plans WHERE channel_id = ?", (channel_id,)).fetchone()
    return _plan_dict(row)


def list_record_plans(con: sqlite3.Connection, actor: Actor) -> list[dict[str, Any]]:
    scope = authorized_channels(con, actor, CAP_PREVIEW)
    if not scope:
        return []
    placeholders = ",".join("?" for _ in scope)
    rows = con.execute(
        f"SELECT * FROM record_plans WHERE channel_id IN ({placeholders}) ORDER BY channel_id",
        sorted(scope),
    ).fetchall()
    return [_plan_dict(r) for r in rows]


def get_plan_snapshot(con: sqlite3.Connection, channel_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM record_plans WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None:
        _ensure_default_plan_and_rule(con, channel_id, now_ms())
        row = con.execute("SELECT * FROM record_plans WHERE channel_id = ?", (channel_id,)).fetchone()
    d = _plan_dict(row)
    d["id"] = channel_id
    return d


def set_policy(con: sqlite3.Connection, channel_id: int, policy: dict[str, Any], *,
               actor_id: int | None = None, source: str = "manual",
               note: str = "") -> dict[str, Any]:
    """按通道幂等写录像策略；policy.type 由工具 Schema 映射到数据库枚举。"""
    ts = now_ms()
    _ensure_default_plan_and_rule(con, channel_id, ts)
    mapping = {"continuous": "continuous", "scheduled": "scheduled",
               "event": "motion", "off": "continuous"}
    ptype = mapping.get(str(policy.get("type")), "continuous")
    status = "disabled" if policy.get("type") == "off" else "active"
    trigger = "motion" if policy.get("type") in ("event", "motion") else "none"
    weekdays = json.dumps(policy.get("weekdays") or [1, 2, 3, 4, 5, 6, 7], ensure_ascii=False)
    time_ranges = json.dumps(_normalize_time_ranges(policy.get("time_ranges")), ensure_ascii=False)
    retention = int(policy.get("retention_days", 30))
    con.execute(
        "UPDATE record_plans SET policy_type=?, weekdays_json=?, time_ranges_json=?, "
        "trigger_type=?, retention_days=?, status=?, updated_at=? WHERE channel_id=?",
        (ptype, weekdays, time_ranges, trigger, retention, status, ts, channel_id),
    )
    snap = get_plan_snapshot(con, channel_id)
    from nvr_api.rules_shadow.service import record_version
    record_version(con, channel_id=channel_id, kind="record_plan", snapshot=snap,
                   actor_id=actor_id, source=source, note=note)
    return snap


def _normalize_time_ranges(ranges: Any) -> list[dict[str, str]]:
    if not isinstance(ranges, list) or not ranges:
        return [{"start": "00:00", "end": "23:59"}]
    out = []
    for r in ranges:
        if isinstance(r, dict) and "start" in r and "end" in r:
            out.append({"start": str(r["start"]), "end": str(r["end"])})
    return out or [{"start": "00:00", "end": "23:59"}]


def restore_plan_snapshot(con: sqlite3.Connection, snapshot: dict[str, Any], *,
                          actor_id: int | None = None, source: str = "undo",
                          record: bool = True) -> None:
    con.execute(
        "UPDATE record_plans SET policy_type=?, weekdays_json=?, time_ranges_json=?, "
        "trigger_type=?, retention_days=?, status=?, updated_at=? WHERE channel_id=?",
        (snapshot["policy_type"], json.dumps(snapshot["weekdays"], ensure_ascii=False),
         json.dumps(snapshot["time_ranges"], ensure_ascii=False), snapshot["trigger_type"],
         snapshot["retention_days"], snapshot["status"], now_ms(), snapshot["id"]),
    )
    if record:
        from nvr_api.rules_shadow.service import record_version
        record_version(con, channel_id=int(snapshot["id"]), kind="record_plan",
                       snapshot=get_plan_snapshot(con, int(snapshot["id"])),
                       actor_id=actor_id, source=source, note="恢复策略快照")


def _rule_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "channel_id": row["channel_id"], "enabled": bool(row["enabled"]),
        "weekdays": json.loads(row["weekdays_json"]),
        "time_ranges": json.loads(row["time_ranges_json"]),
        "status": row["status"], "updated_at": row["updated_at"],
    }


def get_event_rule(con: sqlite3.Connection, actor: Actor, channel_id: int) -> dict[str, Any]:
    assert_channel_access(con, actor, channel_id, CAP_CONFIG)
    row = con.execute("SELECT * FROM event_rules WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None:
        _ensure_default_plan_and_rule(con, channel_id, now_ms())
        row = con.execute("SELECT * FROM event_rules WHERE channel_id = ?", (channel_id,)).fetchone()
    return _rule_dict(row)


def get_rule_snapshot(con: sqlite3.Connection, channel_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM event_rules WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None:
        _ensure_default_plan_and_rule(con, channel_id, now_ms())
        row = con.execute("SELECT * FROM event_rules WHERE channel_id = ?", (channel_id,)).fetchone()
    d = _rule_dict(row)
    d["id"] = channel_id
    return d


def set_rule(con: sqlite3.Connection, channel_id: int, rule: dict[str, Any], *,
             actor_id: int | None = None, source: str = "manual",
             note: str = "") -> dict[str, Any]:
    ts = now_ms()
    _ensure_default_plan_and_rule(con, channel_id, ts)
    enabled = 1 if rule.get("enabled") else 0
    weekdays = json.dumps(rule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7], ensure_ascii=False)
    time_ranges = json.dumps(_normalize_time_ranges(rule.get("time_ranges")), ensure_ascii=False)
    con.execute(
        "UPDATE event_rules SET enabled=?, weekdays_json=?, time_ranges_json=?, status=?, updated_at=? "
        "WHERE channel_id=?",
        (enabled, weekdays, time_ranges, "active" if enabled else "disabled", ts, channel_id),
    )
    snap = get_rule_snapshot(con, channel_id)
    from nvr_api.rules_shadow.service import record_version
    record_version(con, channel_id=channel_id, kind="event_rule", snapshot=snap,
                   actor_id=actor_id, source=source, note=note)
    return snap


def restore_rule_snapshot(con: sqlite3.Connection, snapshot: dict[str, Any], *,
                          actor_id: int | None = None, source: str = "undo",
                          record: bool = True) -> None:
    con.execute(
        "UPDATE event_rules SET enabled=?, weekdays_json=?, time_ranges_json=?, status=?, updated_at=? "
        "WHERE channel_id=?",
        (1 if snapshot["enabled"] else 0, json.dumps(snapshot["weekdays"], ensure_ascii=False),
         json.dumps(snapshot["time_ranges"], ensure_ascii=False), snapshot["status"],
         now_ms(), snapshot["id"]),
    )
    if record:
        from nvr_api.rules_shadow.service import record_version
        record_version(con, channel_id=int(snapshot["id"]), kind="event_rule",
                       snapshot=get_rule_snapshot(con, int(snapshot["id"])),
                       actor_id=actor_id, source=source, note="恢复规则快照")


# ---------- 事件 ----------
def _event_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "channel_id": row["channel_id"], "ts": row["ts"],
        "type": row["type"], "severity": row["severity"], "ack_status": row["ack_status"],
        "description": row["description"], "acked_by": row["acked_by"],
        "acked_at": row["acked_at"], "confidence": row["confidence"],
        "created_at": row["created_at"],
    }


def query_events(con: sqlite3.Connection, actor: Actor, *, start: int, end: int,
                 channel_ids: list[int] | None = None, type_: str | None = None,
                 status: str | None = None, keyword: str | None = None,
                 sort: str | None = None, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    if start >= end:
        raise NvrError("INVALID_PARAM", message="time_range.start 必须小于 end")
    if end - start > 30 * 86400 * 1000:
        raise NvrError("INVALID_PARAM", message="事件查询跨度不得超过 30 天（估算）")
    scope = authorized_channels(con, actor, CAP_PLAYBACK)
    if channel_ids:
        illegal = sorted(set(channel_ids) - scope)
        if illegal:
            raise NvrError("FORBIDDEN", details={"forbidden_channels": illegal})
        target = sorted(set(channel_ids) & scope)
    else:
        target = sorted(scope)
    if not target:
        return {"events": [], "total": 0, "page": page, "page_size": page_size}
    placeholders = ",".join("?" for _ in target)
    sql = f"SELECT * FROM events WHERE channel_id IN ({placeholders}) AND ts >= ? AND ts <= ?"
    args: list[Any] = target + [start, end]
    if type_:
        sql += " AND type = ?"
        args.append(type_)
    if status:
        sql += " AND ack_status = ?"
        args.append(status)
    kw = str(keyword or "").strip()[:64]
    if kw:
        # 关键词匹配事件详情或所属通道名（仅限数据范围内）
        like = "%" + kw + "%"
        sql += (" AND (description LIKE ? OR channel_id IN "
                "(SELECT id FROM channels WHERE name LIKE ?))")
        args += [like, like]
    order = "ASC" if str(sort or "").lower() in ("asc", "ascending") else "DESC"
    total = int(con.execute("SELECT COUNT(*) FROM events WHERE " + sql.split("WHERE ", 1)[1], args).fetchone()[0])
    rows = con.execute(sql + f" ORDER BY ts {order}, id {order} LIMIT ? OFFSET ?",
                       args + [page_size, (page - 1) * page_size]).fetchall()
    return {"events": [_event_dict(r) for r in rows], "total": total,
            "page": page, "page_size": page_size}


def ack_event(con: sqlite3.Connection, actor: Actor, event_id: int, action: str) -> dict[str, Any]:
    if action not in ("acknowledged", "ignored"):
        raise NvrError("INVALID_PARAM", message="action 仅支持 acknowledged / ignored")
    row = con.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise NvrError("INVALID_PARAM", message="事件不存在", details={"event_id": event_id})
    assert_channel_access(con, actor, row["channel_id"], CAP_PLAYBACK)
    ts = now_ms()
    con.execute(
        "UPDATE events SET ack_status=?, acked_by=?, acked_at=?, updated_at=? WHERE id=?",
        (action, actor.user_id, ts, ts, event_id),
    )
    return {"event_id": event_id, "ack_status": action, "acked_at": ts}


# ---------- 用户与授权 ----------
def list_users(con: sqlite3.Connection, actor: Actor) -> list[dict[str, Any]]:
    if not actor.is_admin:
        raise NvrError("FORBIDDEN")
    rows = con.execute(
        "SELECT u.id,u.username,u.display_name,u.status,u.must_change_password,"
        "u.last_login_at,u.created_at,r.code AS role FROM users u JOIN roles r ON r.id=u.role_id ORDER BY u.id"
    ).fetchall()
    return [dict(r) | {"must_change_password": bool(r["must_change_password"])} for r in rows]


def create_user(con: sqlite3.Connection, actor: Actor, payload: dict[str, Any]) -> dict[str, Any]:
    from nvr_api.auth.passwords import hash_password, validate_password_strength
    if not actor.is_admin:
        raise NvrError("FORBIDDEN")
    username = str(payload.get("username") or "").strip()
    if not (2 <= len(username) <= 64) or any(c in username for c in (" ", "\n", "'", '"')):
        raise NvrError("INVALID_PARAM", message="用户名不合法")
    role = str(payload.get("role") or "guest")
    if role not in ("admin", "operator", "guest"):
        raise NvrError("INVALID_PARAM", message="角色不合法")
    validate_password_strength(str(payload.get("password") or ""),
                               get_config_int(con, "auth.password_min_length", 8))
    exists = con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    if exists:
        raise NvrError("INVALID_PARAM", message="用户名已存在")
    role_row = con.execute("SELECT id FROM roles WHERE code=?", (role,)).fetchone()
    ts = now_ms()
    cur = con.execute(
        "INSERT INTO users(username,password_hash,role_id,display_name,status,must_change_password,"
        "failed_login_count,locked_until,password_changed_at,last_login_at,created_at,updated_at) "
        "VALUES (?,?,?,?,'active',1,0,NULL,NULL,NULL,?,?)",
        (username, hash_password(str(payload["password"])), role_row["id"],
         sanitize_name(str(payload.get("display_name") or username))[:64], ts, ts),
    )
    return {"id": int(cur.lastrowid), "username": username, "role": role,
            "must_change_password": True}


def set_channel_grants(con: sqlite3.Connection, actor: Actor, user_id: int,
                       grants: list[dict[str, Any]]) -> dict[str, Any]:
    if not actor.is_admin:
        raise NvrError("FORBIDDEN")
    if con.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone() is None:
        raise NvrError("INVALID_PARAM", message="用户不存在")
    ts = now_ms()
    written = []
    for g in grants:
        cid = int(g.get("channel_id", 0))
        if con.execute("SELECT id FROM channels WHERE id=?", (cid,)).fetchone() is None:
            raise NvrError("CHANNEL_NOT_FOUND", details={"channel_id": cid})
        pv = 1 if g.get("can_preview") else 0
        pb = 1 if g.get("can_playback") else 0
        pc = 1 if g.get("can_config") else 0
        pe = 1 if g.get("can_export") else 0
        con.execute(
            "INSERT INTO user_channel_grants(user_id,channel_id,can_preview,can_playback,"
            "can_config,can_export,granted_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id,channel_id) DO UPDATE SET can_preview=excluded.can_preview,"
            "can_playback=excluded.can_playback,can_config=excluded.can_config,"
            "can_export=excluded.can_export,granted_by=excluded.granted_by,updated_at=excluded.updated_at",
            (user_id, cid, pv, pb, pc, pe, actor.user_id, ts, ts),
        )
        written.append(cid)
    return {"user_id": user_id, "granted_channels": written}


# ---------- 系统配置 ----------
def list_system_configs(con: sqlite3.Connection, actor: Actor) -> list[dict[str, Any]]:
    if not actor.is_admin:
        raise NvrError("FORBIDDEN")
    rows = con.execute("SELECT key,value,value_type,scope,description,is_secret FROM system_configs ORDER BY key").fetchall()
    return [dict(r) | {"is_secret": bool(r["is_secret"])} for r in rows]


def set_system_config(con: sqlite3.Connection, actor: Actor, key: str, value: str) -> dict[str, Any]:
    if not actor.is_admin:
        raise NvrError("FORBIDDEN")
    row = con.execute("SELECT * FROM system_configs WHERE key=?", (key,)).fetchone()
    if row is None:
        raise NvrError("INVALID_PARAM", message="配置键不存在")
    if int(row["is_secret"]) == 1:
        raise NvrError("FORBIDDEN", message="密钥类配置禁止通过 REST 修改")
    vtype = row["value_type"]
    if vtype == "int":
        try:
            int(value)
        except (TypeError, ValueError):
            raise NvrError("INVALID_PARAM", message="配置值须为整数") from None
    elif vtype == "bool" and value not in ("0", "1", "true", "false"):
        raise NvrError("INVALID_PARAM", message="配置值须为布尔")
    elif vtype == "json":
        try:
            json.loads(value)
        except (TypeError, ValueError):
            raise NvrError("INVALID_PARAM", message="配置值须为合法 JSON") from None
    ts = now_ms()
    con.execute("UPDATE system_configs SET value=?, updated_by=?, updated_at=? WHERE key=?",
                (value, actor.user_id, ts, key))
    return {"key": key, "value": value}
