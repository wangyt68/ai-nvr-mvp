#!/usr/bin/env bash
# SQLite WAL 在线备份（MVP-03 备份恢复设计）
# 用法：bash scripts/backup.sh
# 环境变量：NVR_DB（源库）、NVR_BACKUP_DIR（备份目录）、NVR_BACKUP_RETENTION_DAYS（可选保留天数，默认不清理）、PYTHON（可选解释器）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DB="${NVR_DB:-$ROOT/backend/nvr.db}"
BACKUP_DIR="${NVR_BACKUP_DIR:-$ROOT/backups}"
PY="${PYTHON:-python}"
# 参数前置校验：非法保留周期在产生任何产物前退出
if [ -n "${NVR_BACKUP_RETENTION_DAYS:-}" ]; then
  case "$NVR_BACKUP_RETENTION_DAYS" in
    ''|*[!0-9]*) echo "NVR_BACKUP_RETENTION_DAYS 必须为正整数" >&2; exit 2 ;;
  esac
fi
mkdir -p "$BACKUP_DIR"
TS="$(date +%Y%m%d_%H%M%S)"

# 同秒内多次备份不相互覆盖：mktemp 生成唯一临时文件 → 校验通过 → mv 原子落盘
TMP="$(mktemp "$BACKUP_DIR/nvr_${TS}.XXXXXX.tmp")"
trap 'rm -f "$TMP"' EXIT

"$PY" - "$DB" "$TMP" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
try:
    con = sqlite3.connect(src)
    with sqlite3.connect(dst) as out:
        con.backup(out)
    con.close()
    # 备份产物自检：完整性不通过则非零退出，临时文件由外层 trap 清理，不留垃圾
    chk = sqlite3.connect(dst)
    try:
        row = chk.execute("PRAGMA integrity_check").fetchone()
    finally:
        chk.close()
    if not row or row[0] != "ok":
        print("备份产物完整性校验失败", file=sys.stderr)
        raise SystemExit(3)
except sqlite3.Error as exc:
    print(f"备份失败: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise SystemExit(3)
print("BACKUP_INTEGRITY_OK", dst)
PY

DST="${TMP%.tmp}.db"
mv -f "$TMP" "$DST"
echo "BACKUP_OK $DST"

# 可选保留周期：仅当显式设置 NVR_BACKUP_RETENTION_DAYS 时启用，默认不删除任何文件；
# 只清理本目录下超过 N 天的 nvr_*.db，不触碰安全副本、临时文件与其他目录。
if [ -n "${NVR_BACKUP_RETENTION_DAYS:-}" ] && [ "$NVR_BACKUP_RETENTION_DAYS" -gt 0 ]; then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'nvr_*.db' -mtime "+$NVR_BACKUP_RETENTION_DAYS" -print -delete
fi
