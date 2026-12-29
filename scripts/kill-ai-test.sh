#!/usr/bin/env bash
# kill AI 进程验证录像零中断（M3/M4 一票否决验收）
# 用法：./kill-ai-test.sh <media_pid> <ai_pid> <duration_sec>
set -euo pipefail
MEDIA_PID="${1:?需要 media_daemon PID}"
AI_PID="${2:?需要 ai_agent PID}"
DURATION="${3:-10}"

echo "[check] media_daemon($MEDIA_PID) 存活: $(kill -0 "$MEDIA_PID" 2>/dev/null && echo YES || echo NO)"
echo "[kill] 模拟 AI 崩溃：kill -9 $AI_PID"
kill -9 "$AI_PID" 2>/dev/null || true
sleep 2
echo "[check] kill AI 后 media_daemon 存活: $(kill -0 "$MEDIA_PID" 2>/dev/null && echo YES || echo NO)"
echo "[check] 检测录像分片持续增长（观察 $DURATION 秒）..."
BEFORE=$(find "${NVR_MEDIA_DIR:-./dev_media}" -name '*.mp4' -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}')
sleep "$DURATION"
AFTER=$(find "${NVR_MEDIA_DIR:-./dev_media}" -name '*.mp4' -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}')
echo "[result] 录像字节: before=$BEFORE after=$AFTER（after>before 且 media 存活 => M3 通过）"
