"""通用工具：时间、request_id、canonical JSON、HMAC 哈希链、日期区间解析。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

GENESIS_HASH = "0" * 64


def now_ms() -> int:
    return int(time.time() * 1000)


def new_request_id() -> str:
    return "req_" + uuid.uuid4().hex[:20]


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:20]


def canonical_json(obj) -> str:
    """稳定序列化：键排序、无多余空格、ensure_ascii=False，供 HMAC 链与幂等哈希使用。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def load_audit_hmac_key() -> bytes:
    """从 0600 权限文件读取 HMAC 密钥，绝不入库；不存在则首次生成。"""
    path = os.environ.get("NVR_AUDIT_HMAC_KEY_FILE")
    if not path:
        path = str(Path(__file__).resolve().parents[2] / ".audit_hmac.key")
    p = Path(path)
    if p.exists():
        return p.read_bytes().strip()
    key = uuid.uuid4().hex + uuid.uuid4().hex
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(key, encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return key.encode("utf-8")


def audit_hash(prev_hash: str, fields: dict) -> str:
    """hash = HMAC-SHA256(key, prev_hash || canonical_json(除 hash 外所有字段))。"""
    key = load_audit_hmac_key()
    payload = prev_hash + canonical_json(fields)
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_audit_chain(rows) -> tuple[bool, int]:
    """校验审计哈希链，返回 (是否完整, 已校验条数)。"""
    prev = GENESIS_HASH
    count = 0
    for row in rows:
        if row["prev_hash"] != prev:
            return False, count
        fields = {k: row[k] for k in row.keys() if k not in ("hash",)}
        if audit_hash(prev, fields) != row["hash"]:
            return False, count
        prev = row["hash"]
        count += 1
    return True, count


# ---------- 自然语言时间表达解析（规则解析器用，MVP 分析器可复用） ----------
def parse_time_range(text: str, now: datetime | None = None) -> dict[str, int] | None:
    """解析简单中文时间表达为 {start,end} epoch ms；无法解析返回 None。

    支持：今天/昨天/前天 + HH:MM-HH:MM；最近N小时；HH:MM 到 HH:MM。
    仅作规则解析器辅助，不猜测模糊表达（M7）。
    """
    now = now or datetime.now()
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_offset = {"今天": 0, "昨天": -1, "前天": -2}
    offset = None
    for word, delta in day_offset.items():
        if word in text:
            offset = delta
            break
    m = re.search(r"(\d{1,2}):(\d{2})\s*(?:到|至|-|~)\s*(\d{1,2}):(\d{2})", text)
    if m is not None:
        h1, m1, h2, m2 = map(int, m.groups())
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 23 and 0 <= m2 <= 59):
            return None
        day = base + timedelta(days=offset if offset is not None else 0)
        start = day.replace(hour=h1, minute=m1)
        end = day.replace(hour=h2, minute=m2)
        if end <= start:
            return None
        return {"start": int(start.timestamp() * 1000), "end": int(end.timestamp() * 1000)}
    if offset is not None:
        day = base + timedelta(days=offset)
        return {
            "start": int(day.timestamp() * 1000),
            "end": int((day + timedelta(days=1)).timestamp() * 1000),
        }
    m = re.search(r"最近\s*(\d+)\s*小时", text)
    if m:
        hours = int(m.group(1))
        if hours <= 0 or hours > 720:
            return None
        return {"start": int((now - timedelta(hours=hours)).timestamp() * 1000),
                "end": int(now.timestamp() * 1000)}
    return None
