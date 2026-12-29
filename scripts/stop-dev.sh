#!/usr/bin/env bash
# 开发环境停止三进程（按端口定位 → 命令行白名单校验 → 结束进程树 → 端口复检）
# 用法：bash scripts/stop-dev.sh [--dry-run]（--dry-run 只读校验，不结束任何进程、不清理 pid 文件）
# 兼容 Windows Git Bash 与 Linux/macOS；拒绝结束命令行不含对应 uvicorn 模块名的非本项目进程。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORTS=(8000 8001 8002)
DRY_RUN=0
case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  "") ;;
  *) echo "用法: bash scripts/stop-dev.sh [--dry-run]" >&2; exit 2 ;;
esac

module_for_port() {
  case "$1" in
    8000) printf 'nvr_api.main:app' ;;
    8001) printf 'media_daemon.main:app' ;;
    8002) printf 'ai_agent.main:app' ;;
  esac
}

# 读取目标进程命令行；取不到时返回空（调用方保守跳过，绝不误杀）
proc_cmdline() {
  local pid="$1" cmd="" psbin=""
  if [ -r "/proc/$pid/cmdline" ]; then
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  elif [ "${OS:-}" = "Windows_NT" ]; then
    if command -v powershell.exe >/dev/null 2>&1; then psbin="powershell.exe"
    elif command -v powershell >/dev/null 2>&1; then psbin="powershell"
    fi
    if [ -n "$psbin" ]; then
      cmd="$("$psbin" -NoProfile -NonInteractive -Command "(Get-CimInstance Win32_Process -Filter 'ProcessId=$pid').CommandLine" 2>/dev/null | tr -d '\r' || true)"
    elif command -v wmic >/dev/null 2>&1; then
      cmd="$(wmic process where "ProcessId=$pid" get CommandLine 2>/dev/null | tail -n +2 || true)"
    fi
  elif command -v ps >/dev/null 2>&1; then
    cmd="$(ps -p "$pid" -o args= 2>/dev/null || true)"
  fi
  printf '%s' "$cmd"
}

is_target_process() {
  case "$1" in
    *uvicorn*"$2"*) return 0 ;;
    *) return 1 ;;
  esac
}

listening_pids() {
  local port="$1"
  if [ "${OS:-}" = "Windows_NT" ] && command -v netstat >/dev/null 2>&1; then
    # Windows netstat -ano：状态为 LISTENING，PID 在最后一列
    (netstat -ano 2>/dev/null || true) | grep -E "[:.]${port}[[:space:]]" | grep -i LISTENING | awk '{print $NF}' | sort -u || true
  elif command -v lsof >/dev/null 2>&1; then
    # Linux/macOS 首选：直接给出监听进程 PID
    (lsof -ti "tcp:${port}" -sTCP:LISTEN 2>/dev/null || true) | sort -u || true
  elif command -v ss >/dev/null 2>&1; then
    (ss -ltnp 2>/dev/null || true) | grep -E "[:.]${port}[[:space:]]" | grep -oE 'pid=[0-9]+' | cut -d= -f2 | sort -u || true
  elif command -v netstat >/dev/null 2>&1; then
    # Linux netstat -tlnp：状态为 LISTEN（非 LISTENING），PID 在 PID/Program 列
    (netstat -tlnp 2>/dev/null || true) | grep -E "[:.]${port}[[:space:]]" | grep -i LISTEN | awk '{print $NF}' | cut -d/ -f1 | grep -E '^[0-9]+$' | sort -u || true
  fi
}

kill_pid() {
  local pid="$1"
  [ -z "$pid" ] && return 0
  if [ "${OS:-}" = "Windows_NT" ] || command -v taskkill >/dev/null 2>&1; then
    # Windows：/T 连同 FFmpeg 等子进程一起结束（Git Bash 下用 // 避免路径转换）
    taskkill //F //T //PID "$pid" >/dev/null 2>&1 && { echo "stopped pid=$pid"; return 0; }
  else
    kill "$pid" >/dev/null 2>&1 && { echo "stopped pid=$pid"; return 0; }
  fi
  echo "未能结束 pid=$pid" >&2
  return 1
}

FAILED=0
for port in "${PORTS[@]}"; do
  module="$(module_for_port "$port")"
  pids="$(listening_pids "$port" || true)"
  if [ -z "$pids" ]; then echo "port=$port 无监听"; continue; fi
  for pid in $pids; do
    cmd="$(proc_cmdline "$pid")"
    if ! is_target_process "$cmd" "$module"; then
      echo "[refuse] 拒绝结束非本项目进程 port=$port pid=$pid expect=$module cmd=${cmd:0:160}" >&2
      FAILED=1
      continue
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "[dry-run] port=$port pid=$pid expect=$module -> would stop（未执行）"
      continue
    fi
    kill_pid "$pid" || FAILED=1
  done
done

if [ "$DRY_RUN" -eq 0 ]; then
  for port in "${PORTS[@]}"; do
    rest="$(listening_pids "$port" || true)"
    if [ -n "$rest" ]; then
      echo "[error] 停止后端口 $port 仍被占用（pid: $rest）" >&2
      FAILED=1
    else
      echo "[verify] port=$port 已释放"
    fi
  done
  rm -f "$ROOT"/logs/*.pid 2>/dev/null || true
fi

if [ "$FAILED" -ne 0 ]; then echo "stop failed." >&2; exit 1; fi
if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run done（未结束任何进程、未清理 pid 文件）"
else
  echo "stop done."
fi
