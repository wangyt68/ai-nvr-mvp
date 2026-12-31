#!/usr/bin/env python
"""合成标注基准事件注入（无真实设备场景下的可复现评测口径）。

明确声明：本脚本写入的是**合成标注集**（source_protocol='rtsp_mock'，
source_event_id 以 'bench-' 开头），用于 reproducible 地演示与回归
「误报/路/天、检索延迟、证据包哈希可验率」的计算链路，
**不代表任何真实摄像头的检出率或误报率**。

幂等：按 (source_protocol, channel_id, source_event_id, start_ms) 去重，重复执行不重复写。
用法：python scripts/seed_benchmark_events.py [--db backend/nvr.db]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from nvr_api.evidence.service import EvidenceService

# 固定 24 小时窗口（便于跨机器复现同一组数字）
WINDOW_END = 1_800_000_000_000
WINDOW_START = WINDOW_END - 86_400_000
TYPES = (["motion"] * 100) + (["human"] * 10) + (["vehicle"] * 5) + (["video_loss"] * 3) + (["device_offline"] * 2)


def main() -> int:
    ap = argparse.ArgumentParser(description="注入合成标注基准事件（非真实设备数据）")
    ap.add_argument("--db", default=str(Path(__file__).resolve().parents[1] / "backend" / "nvr.db"))
    ap.add_argument("--with-packs", action="store_true", help="同时为每条事件生成 SHA-256 证据包")
    args = ap.parse_args()

    import sqlite3
    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    svc = EvidenceService(con, actor_id=1)
    inserted, packs = 0, 0
    for ch in (1, 2):
        for idx, etype in enumerate(TYPES):
            start = WINDOW_START + int((WINDOW_END - WINDOW_START) * idx / len(TYPES)) + (ch - 1) * 1000
            eid_src = f"bench-c{ch}-{idx:04d}"
            payload = {
                "AlarmType": etype, "AlarmID": eid_src, "AlarmTime": start,
                "synthetic": True, "label": "false_positive" if (etype == "motion" and idx % 10 == 0) else "true_positive",
            }
            eid = svc.ingest_event(
                raw_payload=payload, channel_id=ch, source_protocol="rtsp_mock",
                source_event_id=eid_src, raw_type=etype, start_ms=start,
                end_ms=start + 5000, confidence=0.85,
            )
            if payload["label"] == "false_positive":
                con.execute("UPDATE events_v2 SET ack_status='rejected' WHERE id=?", (eid,))
            else:
                con.execute("UPDATE events_v2 SET ack_status='confirmed' WHERE id=?", (eid,))
            inserted += 1
            if args.with_packs:
                svc.build_evidence_pack(eid, pre_ms=5000, post_ms=5000)
                packs += 1
    con.commit()
    con.close()
    print(f"[seed] 合成标注集就绪：{inserted} 条事件（2 路 × 24h），证据包 {packs} 个")
    print("[seed] 口径声明：source_protocol=rtsp_mock，source_event_id 前缀 bench-；非真实摄像头检出数据")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
