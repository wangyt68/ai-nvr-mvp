#!/usr/bin/env bash
# SQLite 备份恢复 + 完整性校验（与 scripts/backup.sh 配套；默认不覆盖正在使用的库）
# 用法：
#   scripts/restore.sh <backup.db> [--target <nvr.db>] [--force] [--no-safety-copy]
# 退出码：2=用法/备份文件不存在，3=备份完整性校验失败，4=目标已存在需 --force
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-python}"
usage() {
  echo "用法: scripts/restore.sh <backup.db> [--target <db>] [--force] [--no-safety-copy]" >&2
}
SRC="${1:-}"
if [ -z "$SRC" ]; then
  usage
  exit 2
fi
shift || true
TARGET="${NVR_DB:-$ROOT/backend/nvr.db}"
FORCE=0
SAFETY=1
while [ $# -gt 0 ]; do
  case "$1" in
    --target)
      # 先校验 $# 再引用 $2 / shift 2，避免 set -u 下 unbound variable 与无提示退出
      if [ "$#" -lt 2 ]; then
        echo "--target 缺少目标库路径" >&2
        usage
        exit 2
      fi
      if [ -z "$2" ] || [ "${2#--}" != "$2" ]; then
        echo "--target 缺少合法的目标库路径: $2" >&2
        usage
        exit 2
      fi
      TARGET="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --no-safety-copy) SAFETY=0; shift ;;
    *) echo "未知参数: $1" >&2; usage; exit 2 ;;
  esac
done
if [ ! -f "$SRC" ]; then echo "备份文件不存在: $SRC" >&2; exit 2; fi

"$PY" - "$SRC" <<'PY'
import sqlite3, sys
p = sys.argv[1]
try:
    con = sqlite3.connect(p)
    try:
        row = con.execute("PRAGMA integrity_check").fetchone()
    finally:
        con.close()
    ok = bool(row and row[0] == "ok")
except sqlite3.Error as exc:
    # 损坏/非 SQLite 文件统一为友好提示 + exit 3，不抛 traceback
    print(f"备份文件完整性校验失败: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise SystemExit(3)
if not ok:
    print("备份文件完整性校验失败", file=sys.stderr)
    raise SystemExit(3)
print("INTEGRITY_OK", p)
PY

if [ -f "$TARGET" ] && [ "$FORCE" -ne 1 ]; then
  echo "目标库已存在: $TARGET；确认覆盖请加 --force（建议先停掉三进程）" >&2
  exit 4
fi
if [ -f "$TARGET" ] && [ "$SAFETY" -eq 1 ]; then
  SAFETY_DST="${TARGET}.pre-restore.$(date +%Y%m%d_%H%M%S)"
  "$PY" - "$TARGET" "$SAFETY_DST" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
con = sqlite3.connect(src)
with sqlite3.connect(dst) as out:
    con.backup(out)
con.close()
print("SAFETY_COPY", dst)
PY
fi
# 清理 WAL 残留，避免旧 -wal 覆盖恢复后的库
rm -f "${TARGET}-wal" "${TARGET}-shm"
"$PY" - "$SRC" "$TARGET" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
con = sqlite3.connect(src)
with sqlite3.connect(dst) as out:
    con.backup(out)
con.close()
print("RESTORE_OK", dst)
PY
echo "恢复完成；请重启三进程并检查 /healthz 与审计链（POST /api/system/audit-verify）"
