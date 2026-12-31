#!/usr/bin/env bash
# 零硬件一键演示：模拟 RTSP/ONVIF 双路 IPC + 三进程 + 管理员初始化 + 对抗演示
# 用法：bash scripts/demo.sh [--stop] [--password <pw>]
#   --stop：还原 dev 库通道 URL、停止模拟 IPC 与三进程
# 兼容 Windows Git Bash 与 Linux/macOS；不修改生产配置，仅用于本地体验。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND="$ROOT/backend"
mkdir -p "$ROOT/logs"

STOP=0
DEMO_PW="${NVR_DEMO_PASSWORD:-Admin@12345}"
while [ $# -gt 0 ]; do
  case "$1" in
    --stop) STOP=1 ;;
    --password) DEMO_PW="${2:-Admin@12345}"; shift ;;
    *) echo "用法: bash scripts/demo.sh [--stop] [--password <pw>]" >&2; exit 2 ;;
  esac
  shift
done

detect_python() {
  local cand ok
  for cand in "${PYTHON:-}" "python" "python3" "/c/Python314/python"; do
    [ -z "$cand" ] && continue
    if command -v "$cand" >/dev/null 2>&1; then
      ok="$("$cand" -c 'import fastapi,uvicorn,pydantic' 2>/dev/null && echo yes || echo no)"
      if [ "$ok" = "yes" ]; then printf '%s' "$cand"; return 0; fi
    fi
  done
  echo "[error] 未找到带后端依赖的 Python；先执行 python -m pip install -r backend/requirements.txt" >&2
  return 1
}
PY="$(detect_python)"
export PYTHON="$PY"

port_open() {
  "$PY" -c 'import socket,sys; s=socket.socket(); s.settimeout(0.4); sys.exit(0 if s.connect_ex(("127.0.0.1",int(sys.argv[1])))==0 else 1)' "$1" >/dev/null 2>&1
}

kill_mock_by_port() {
  # 按端口定位 + 命令行白名单校验，只结束 mock_onvif_rtsp.py 进程（避免误杀）
  local pids="" pid cmd
  if [ "${OS:-}" = "Windows_NT" ] && command -v netstat >/dev/null 2>&1; then
    pids="$((netstat -ano 2>/dev/null || true) | grep -E '[:.](8554|8080)[[:space:]]' | grep -i LISTENING | awk '{print $NF}' | sort -u || true)"
  elif command -v lsof >/dev/null 2>&1; then
    pids="$((lsof -ti tcp:8554 -sTCP:LISTEN; lsof -ti tcp:8080 -sTCP:LISTEN) 2>/dev/null | sort -u || true)"
  fi
  for pid in $pids; do
    if [ -r "/proc/$pid/cmdline" ]; then
      cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    elif command -v powershell.exe >/dev/null 2>&1; then
      cmd="$(powershell.exe -NoProfile -NonInteractive -Command "(Get-CimInstance Win32_Process -Filter 'ProcessId=$pid').CommandLine" 2>/dev/null | tr -d '\r' || true)"
    else
      cmd=""
    fi
    case "$cmd" in
      *mock_onvif_rtsp.py*)
        if [ "${OS:-}" = "Windows_NT" ] || command -v taskkill >/dev/null 2>&1; then
          taskkill //F //T //PID "$pid" >/dev/null 2>&1 || true
        else
          kill "$pid" >/dev/null 2>&1 || true
        fi
        echo "[stop] 模拟 IPC pid=$pid 已结束" ;;
      *) echo "[refuse] 跳过非本项目进程 pid=$pid" >&2 ;;
    esac
  done
}

if [ "$STOP" -eq 1 ]; then
  echo "[stop] 还原 dev 库通道 URL..."
  "$PY" "$ROOT/scripts/mock_onvif_rtsp.py" --reset-db || true
  kill_mock_by_port
  rm -f "$ROOT/logs/mock_onvif.pid"
  bash "$ROOT/scripts/stop-dev.sh" || true
  echo "demo stopped."
  exit 0
fi

# 1. 启动模拟 IPC（若尚未运行）
if port_open 8554 && port_open 8080; then
  echo "[demo] 模拟 RTSP/ONVIF 设备已在运行（8554/8080）"
else
  if ! port_open 8554 && ! port_open 8080; then
    echo "[demo] 启动模拟 RTSP/ONVIF 双路 IPC（8554 / 8080）..."
    ("$PY" "$ROOT/scripts/mock_onvif_rtsp.py" > "$ROOT/logs/mock_onvif.log" 2>&1 & echo $! > "$ROOT/logs/mock_onvif.pid")
    for _ in {1..40}; do
      if port_open 8554 && port_open 8080; then break; fi
      sleep 0.25
    done
    if ! port_open 8554 || ! port_open 8080; then
      echo "[error] 模拟 IPC 未就绪，查看 $ROOT/logs/mock_onvif.log" >&2; exit 1
    fi
  else
    echo "[error] 8554 或 8080 部分被占用；先执行 bash scripts/demo.sh --stop" >&2; exit 1
  fi
fi

# 2. 将 dev 库通道 URL 指向模拟 IPC（自动备份原值）
echo "[demo] 将 dev 库两路通道指向模拟 RTSP..."
"$PY" "$ROOT/scripts/mock_onvif_rtsp.py" --configure-db

# 3. 启动三进程
echo "[demo] 启动三进程 8000/8001/8002..."
bash "$ROOT/scripts/start-dev.sh"

BASE="http://127.0.0.1:8000"

# 4. 幂等确保 dev 演示管理员可用（bootstrap 已初始化但口令不一致时，仅 dev 环境重置演示口令）
"$PY" - "$ROOT" "$DEMO_PW" "$BASE" <<'PYEOF'
import json, sys, urllib.request, urllib.error, sqlite3
root, pw, base = sys.argv[1], sys.argv[2], sys.argv[3]
def post(path, payload):
    r = urllib.request.Request(base + path, data=json.dumps(payload).encode(),
                               headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=4) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode() or "{}")
        except Exception: return e.code, {}
    except Exception: return 0, {}
code, _ = post("/api/system/bootstrap", {"username": "admin", "password": pw})
if code == 200:
    print("[demo] 管理员已初始化（admin / %s；生产首登须改密）" % pw)
    raise SystemExit(0)
lc, lb = post("/api/auth/login", {"username": "admin", "password": pw})
if lc == 200:
    print("[demo] 管理员 admin 可登录，跳过初始化")
    raise SystemExit(0)
sys.path.insert(0, root + "/backend")
from nvr_api.auth.passwords import hash_password
con = sqlite3.connect(root + "/backend/nvr.db")
row = con.execute("SELECT id FROM users WHERE username='admin'").fetchone()
if not row:
    print("[warn] bootstrap 返回 %s 且无 admin；请检查日志" % code)
    raise SystemExit(0)
from shared.utils import now_ms
ts = now_ms()
con.execute("UPDATE users SET password_hash=?, status='active', failed_login_count=0, "
            "locked_until=NULL, password_changed_at=?, updated_at=? WHERE id=?",
            (hash_password(pw), ts, ts, row[0]))
con.commit(); con.close()
print("[demo] dev 演示库 admin 口令已重置为 %s（仅本地 dev 库，生产不受影响）" % pw)
PYEOF

echo ""
echo "============================================================"
echo " AI-NVR 一键演示已就绪：${BASE}/"
echo " 管理员：admin / ${DEMO_PW}（dev 示例口令）"
echo " 30 秒对抗演示：${PY} scripts/demo_probe.py --password '${DEMO_PW}'"
echo " 停止并还原：bash scripts/demo.sh --stop"
echo "============================================================"
