# 公开可复现基准（最新一次）

> 口径：只读统计 `events_v2` / `evidence_packs` / `audit_logs`。若库内为 `scripts/seed_benchmark_events.py` 注入的合成标注集（source_protocol=rtsp_mock、source_event_id 以 `bench-` 开头），下列数字仅复现评测与验链链路，**不代表真实摄像头检出率或误报率**。

```json
{
  "db": "backend/nvr.db",
  "has_evidence_tables": true,
  "note": "只读复现基线；无事件/证据包时不生成占位数字",
  "event_count": 240,
  "channel_count": 2,
  "window_days": 0.9917,
  "false_positive_per_channel_day": 10.084,
  "false_positive_note": "按 events_v2.ack_status='rejected' 统计；未收到人工反馈时该值为 0，表示尚未建立标注基线而非误报为零",
  "search_latency_ms_median": 0.043,
  "search_latency_ms_p95": 0.09,
  "audit_chain_valid": true,
  "audit_verified_count": 1083,
  "evidence_pack_hash_rate": 1.0
}
```
