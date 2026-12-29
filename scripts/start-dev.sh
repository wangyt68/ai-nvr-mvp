#!/usr/bin/env bash
# 开发环境三进程一键启动（单机多端口，后台运行，日志写入 logs/）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND="$ROOT/backend"
mkdir -p "$ROOT/logs"

# 可选：读取项目根目录 .env（KEY=VALUE；已被 .gitignore 忽略）
# 实测语义（与旧注释相反）：source 语义下 .env 中的同名赋值会「覆盖」外部 shell 已 export 的变量；
# 下方 ${VAR:-default} 只在变量未设置时给默认值，不能让外部 export 优先于 .env。
# 如需让外部值生效，请从 .env 中移除/注释该项，或在 .env 内改用 ${VAR:-default} 写法。
if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
fi

export PYTHONPATH="$BACKEND"
export NVR_ENV="${NVR_ENV:-dev}"
export NVR_DB="${NVR_DB:-$BACKEND/nvr.db}"
export NVR_MEDIA_DIR="${NVR_MEDIA_DIR:-$ROOT/dev_media}"
# 大模型：未配置时为 none（纯规则解析）；在 .env 里设 NVR_LLM_PROVIDER=deepseek/dashscope/openai/ollama/...
export NVR_LLM_PROVIDER="${NVR_LLM_PROVIDER:-none}"
export NVR_API_URL="${NVR_API_URL:-http://127.0.0.1:8000}"
export NVR_MEDIA_URL="${NVR_MEDIA_URL:-http://127.0.0.1:8001}"
export NVR_AI_URL="${NVR_AI_URL:-http://127.0.0.1:8002}"

# 用 `python -m uvicorn` 而非裸 `uvicorn`：不依赖 Scripts 目录是否在 PATH 中
PY="${PYTHON:-python}"
PID_FILES=("$ROOT/logs/media.pid" "$ROOT/logs/api.pid" "$ROOT/logs/ai.pid")
PIDS=()

# 跨平台端口预检：尝试绑定 127.0.0.1:port（不依赖 netstat/lsof/ss，Windows Git Bash 与 Linux 通用）
port_free() {
  "$PY" -c 'import socket,sys; s=socket.socket(); s.bind(("127.0.0.1",int(sys.argv[1]))); s.close()' "$1" >/dev/null 2>&1
}
healthz_ok() {
  "$PY" -c 'import sys,urllib.request; r=urllib.request.urlopen("http://127.0.0.1:%s/healthz"%sys.argv[1],timeout=1); sys.exit(0 if r.status==200 else 1)' "$1" >/dev/null 2>&1
}
fail_cleanup() {
  echo "[error] 三进程启动/健康检查失败，回滚本次启动的进程与 pid 文件" >&2
  if [ "${#PIDS[@]}" -gt 0 ]; then
    for pid in "${PIDS[@]}"; do kill "$pid" >/dev/null 2>&1 || true; done
  fi
  rm -f "${PID_FILES[@]}"
  echo "[error] 排查日志：$ROOT/logs/{media,api,ai}.log" >&2
  exit 1
}

for port in 8001 8000 8002; do
  if ! port_free "$port"; then
    echo "[error] 端口 $port 已被占用（或不可绑定）；请先 bash scripts/stop-dev.sh 或释放该端口" >&2
    exit 1
  fi
done
echo "[precheck] 8000/8001/8002 均空闲"

echo "[init] 建库（幂等）..."
"$PY" -c "import sys; sys.path.insert(0,'$BACKEND'); from shared.db import init_db; init_db('$NVR_DB')"

echo "[start] media_daemon :8001 ..."
(cd "$BACKEND" && "$PY" -m uvicorn media_daemon.main:app --host 127.0.0.1 --port 8001 > "$ROOT/logs/media.log" 2>&1 & echo $! > "$ROOT/logs/media.pid")
PIDS+=("$(cat "$ROOT/logs/media.pid")")
echo "[start] nvr_api       :8000 ..."
(cd "$BACKEND" && "$PY" -m uvicorn nvr_api.main:app --host 127.0.0.1 --port 8000 > "$ROOT/logs/api.log" 2>&1 & echo $! > "$ROOT/logs/api.pid")
PIDS+=("$(cat "$ROOT/logs/api.pid")")
echo "[start] ai_agent      :8002 ..."
(cd "$BACKEND" && "$PY" -m uvicorn ai_agent.main:app --host 127.0.0.1 --port 8002 > "$ROOT/logs/ai.log" 2>&1 & echo $! > "$ROOT/logs/ai.pid")
PIDS+=("$(cat "$ROOT/logs/ai.pid")")

echo "[check] 等待三个 /healthz ..."
for port in 8001 8000 8002; do
  ok=0
  for _ in {1..40}; do
    if healthz_ok "$port"; then ok=1; break; fi
    sleep 0.25
  done
  if [ "$ok" -ne 1 ]; then
    echo "[error] :$port/healthz 未就绪（40 次轮询超时）" >&2
    fail_cleanup
  fi
  echo "[check] :$port/healthz OK"
done
echo "started. logs in $ROOT/logs"
echo "健康检查：curl http://127.0.0.1:8000/healthz  |  :8001/healthz  |  :8002/healthz"
echo "初始化管理员：curl -X POST http://127.0.0.1:8000/api/system/bootstrap -H 'Content-Type: application/json' -d '{\"username\":\"admin\",\"password\":\"Admin@12345\"}'"
