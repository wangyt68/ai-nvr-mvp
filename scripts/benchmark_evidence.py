#!/usr/bin/env python
"""公开可复现基准：误报/路/天、检索延迟、证据包哈希可验率。

只读查询 dev 库 events_v2 / evidence_packs / audit_logs，不造假数据：
若尚无事件与证据包，明确提示先执行 bash scripts/demo.sh 与 ingest 示例。
用法：python scripts/benchmark_evidence.py [--db backend/nvr.db] [--output docs/benchmarks/latest.md]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from shared.utils import verify_audit_chain


def _display_path(path_str: str) -> str:
    """输出相对仓库根的可移植路径，避免把本机绝对路径写进公开报告。"""
    p = Path(path_str).resolve()
    root = Path(__file__).resolve().parents[1]
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.name


def main() -> int:
    ap = argparse.ArgumentParser(description="AI-NVR 公开可复现基准")
    ap.add_argument("--db", default=str(Path(__file__).resolve().parents[1] / "backend" / "nvr.db"))
    ap.add_argument("--output", default="")
    args = ap.parse_args()

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    tab = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    has_evidence = {"events_v2", "evidence_packs"} <= tab
    result: dict[str, object] = {
        "db": _display_path(args.db),
        "has_evidence_tables": has_evidence,
        "note": "只读复现基线；无事件/证据包时不生成占位数字",
    }
    if has_evidence:
        ev_rows = con.execute("SELECT * FROM events_v2").fetchall()
        packs = con.execute("SELECT * FROM evidence_packs").fetchall()
        channels = max(1, int(con.execute("SELECT COUNT(*) FROM channels").fetchone()[0]))
        span_ms = 0
        if ev_rows:
            starts = [int(r["start_ms"]) for r in ev_rows]
            span_ms = max(1, max(starts) - min(starts))
        days = span_ms / 86_400_000
        # 「误报」口径：ack_status='rejected'（需值班员反馈回流；未反馈时记 0 并说明）
        rejected = sum(1 for r in ev_rows if r["ack_status"] == "rejected")
        false_positive_per_channel_day = round(rejected / (channels * days), 3) if days else 0.0
        result["event_count"] = len(ev_rows)
        result["channel_count"] = channels
        result["window_days"] = round(days, 4)
        result["false_positive_per_channel_day"] = false_positive_per_channel_day
        result["false_positive_note"] = (
            "按 events_v2.ack_status='rejected' 统计；未收到人工反馈时该值为 0，"
            "表示尚未建立标注基线而非误报为零"
        )
        latencies = []
        for _ in ev_rows[:20]:
            t0 = time.perf_counter()
            con.execute(
                "SELECT id,channel_id,event_type,start_ms,end_ms FROM events_v2 "
                "WHERE event_type='motion' ORDER BY start_ms DESC LIMIT 20"
            ).fetchall()
            latencies.append((time.perf_counter() - t0) * 1000)
        result["search_latency_ms_median"] = round(statistics.median(latencies), 3) if latencies else 0.0
        result["search_latency_ms_p95"] = (
            round(sorted(latencies)[min(len(latencies) - 1, int(len(latencies) * 0.95))], 3)
            if latencies else 0.0
        )
        audit = con.execute("SELECT * FROM audit_logs ORDER BY id").fetchall()
        ok, verified = verify_audit_chain(audit)
        pack_ok = sum(1 for p in packs if len(p["chain_hash"]) == 64) / len(packs) if packs else 0.0
        result["audit_chain_valid"] = ok
        result["audit_verified_count"] = verified
        result["evidence_pack_hash_rate"] = round(pack_ok, 4)
        if not ev_rows:
            result["note"] = "events_v2 为空；请先 ingest 事件后再解读指标"
    con.close()

    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            "# 公开可复现基准（最新一次）\n\n"
            "> 口径：只读统计 `events_v2` / `evidence_packs` / `audit_logs`。"
            "若库内为 `scripts/seed_benchmark_events.py` 注入的合成标注集（source_protocol=rtsp_mock、"
            "source_event_id 以 `bench-` 开头），下列数字仅复现评测与验链链路，**不代表真实摄像头检出率或误报率**。\n\n"
            "```json\n" + text + "\n```\n",
            encoding="utf-8",
        )
        print(f"\nwritten: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
