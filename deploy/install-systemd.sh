#!/usr/bin/env bash
# 在 Linux 边缘主机上安装 systemd 单元（需 root；不复制代码，不启动服务）
# 约定：代码与 venv 位于 /opt/ai-nvr，状态位于 /var/lib/ai-nvr，配置位于 /etc/ai-nvr
# 密钥原则：随机值只写入 640 权限文件，绝不 echo 到日志/终端、绝不写入单元模板回显。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="/etc/systemd/system"
APP="/opt/ai-nvr"
STATE="/var/lib/ai-nvr"
CONF="/etc/ai-nvr"

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行（sudo bash deploy/install-systemd.sh）" >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "未找到 systemctl（当前不是 systemd 主机）" >&2
  exit 1
fi

# 前置校验：在产生任何写操作前确认代码/venv/前端/备份脚本/单元文件齐备，失败则无副作用退出
MISSING=0
for p in "$APP/backend" "$APP/venv/bin/python" "$APP/frontend/dist/index.html" \
         "$ROOT/scripts/backup.sh" "$ROOT/deploy/systemd/ai-nvr-backup.timer"; do
  if [ ! -e "$p" ]; then echo "缺少必需路径: $p" >&2; MISSING=1; fi
done
if [ ! -x "$APP/venv/bin/python" ]; then echo "不可执行: $APP/venv/bin/python" >&2; MISSING=1; fi
if [ "$MISSING" -ne 0 ]; then
  echo "请先把 backend / venv / frontend/dist / scripts / deploy/systemd 部署到 $APP 后再运行本脚本" >&2
  exit 1
fi

id ai-nvr >/dev/null 2>&1 || useradd --system --home "$STATE" --shell /usr/sbin/nologin ai-nvr
install -d -m 750 -o ai-nvr -g ai-nvr "$STATE"/db "$STATE"/media "$STATE"/backups "$STATE"/audit_anchors /var/log/ai-nvr
install -d -m 750 -o root -g ai-nvr "$CONF"

# JWT 密钥文件：幂等生成，已存在则复用不覆盖（SEC-09 最终裁决口径）。
# 权限 640 root:ai-nvr：服务 Group=ai-nvr 的组 r 足以 load_jwt_secret().read_text()，
# 且服务不可写密钥（仅 root 可轮换），比 600 ai-nvr:ai-nvr（服务为 owner 可读写）更窄；
# ProtectSystem=strict 且 /var/lib/ai-nvr 根不在 ReadWritePaths 提供第二层只读保护。
# 若设 600 root:ai-nvr 或把密钥放进 /opt/ai-nvr/backend，load_jwt_secret() 会 PermissionError 重现 P1；
# 不得为绕过该失败而放开 ReadWritePaths 或把密钥写入代码目录（放大 SEC-02 泄露面）。
# 服务令牌由 NVR_GATEWAY_SERVICE_TOKEN 独立提供、与此密钥不同值，切断回落提权通道（SEC-02/SEC-09）。
if [ ! -f "$STATE/.jwt_secret" ]; then
  python3 - <<'PY'
import secrets
from pathlib import Path
p = Path("/var/lib/ai-nvr/.jwt_secret")
p.write_text(secrets.token_hex(32), encoding="utf-8")
PY
  chown root:ai-nvr "$STATE/.jwt_secret"
  chmod 640 "$STATE/.jwt_secret"
  echo "已生成 JWT 密钥文件 $STATE/.jwt_secret（内容不回显）"
fi

# 生产环境变量：首次生成含独立随机服务令牌；已存在则只补齐缺失的关键行，绝不覆盖已有值
if [ ! -f "$CONF/ai-nvr.env" ]; then
  SERVICE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
  cat > "$CONF/ai-nvr.env" <<EOF
# AI-NVR 生产环境变量（640 root:ai-nvr；不要提交到版本库）
NVR_ENV=prod
# 大模型（本地或云端，按合规要求二选一；留空即纯规则解析 + 确定性摘要）
NVR_LLM_PROVIDER=none
NVR_LLM_BASE_URL=
NVR_LLM_MODEL=
NVR_LLM_API_KEY=
NVR_SUMMARY_ENABLED=1
NVR_SUMMARY_LLM=auto
NVR_SUMMARY_TIMEOUT_SEC=2.5
NVR_SUMMARY_MAX_CHARS=160
# 审计外部锚定（可选 webhook；每日由 cron/timer 调 POST /api/audit/anchor）
NVR_AUDIT_ANCHOR_URL=
NVR_AUDIT_ANCHOR_TOKEN=
NVR_AUDIT_ANCHOR_DIR=$STATE/audit_anchors
# 服务间令牌与 JWT 密钥（安装脚本生成；服务令牌 fail-fast 依赖 NVR_GATEWAY_SERVICE_TOKEN）
NVR_GATEWAY_SERVICE_TOKEN=$SERVICE_TOKEN
NVR_JWT_SECRET_FILE=$STATE/.jwt_secret
EOF
  unset SERVICE_TOKEN
  chown root:ai-nvr "$CONF/ai-nvr.env"
  chmod 640 "$CONF/ai-nvr.env"
  echo "已生成 $CONF/ai-nvr.env（含服务令牌与 JWT 密钥路径，值不回显），请按现场填写后再启动"
else
  if ! grep -q '^NVR_JWT_SECRET_FILE=' "$CONF/ai-nvr.env"; then
    printf 'NVR_JWT_SECRET_FILE=%s/.jwt_secret\n' "$STATE" >> "$CONF/ai-nvr.env"
    echo "已补齐 NVR_JWT_SECRET_FILE（未覆盖已有配置）"
  fi
  if ! grep -q '^NVR_GATEWAY_SERVICE_TOKEN=' "$CONF/ai-nvr.env"; then
    SERVICE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    printf 'NVR_GATEWAY_SERVICE_TOKEN=%s\n' "$SERVICE_TOKEN" >> "$CONF/ai-nvr.env"
    unset SERVICE_TOKEN
    echo "已补齐 NVR_GATEWAY_SERVICE_TOKEN（未覆盖已有配置，值不回显）"
  fi
fi
if ! grep -qE '^NVR_GATEWAY_SERVICE_TOKEN=.+' "$CONF/ai-nvr.env"; then
  echo "NVR_GATEWAY_SERVICE_TOKEN 为空，请在 $CONF/ai-nvr.env 中显式设置后再启动" >&2
  exit 1
fi

if [ ! -f "$CONF/audit_hmac.key" ]; then
  python3 - <<'PY'
import secrets
from pathlib import Path
p = Path("/etc/ai-nvr/audit_hmac.key")
p.write_bytes(secrets.token_bytes(32))
PY
  chown root:ai-nvr "$CONF/audit_hmac.key"
  chmod 640 "$CONF/audit_hmac.key"
  echo "已生成审计 HMAC 密钥 $CONF/audit_hmac.key"
fi

cp "$ROOT"/deploy/systemd/ai-nvr-media.service "$ROOT"/deploy/systemd/ai-nvr-api.service \
   "$ROOT"/deploy/systemd/ai-nvr-ai.service "$ROOT"/deploy/systemd/ai-nvr-backup.service \
   "$ROOT"/deploy/systemd/ai-nvr-backup.timer "$ROOT"/deploy/systemd/ai-nvr.target "$UNIT_DIR"/
chmod 644 "$UNIT_DIR"/ai-nvr-*.service "$UNIT_DIR"/ai-nvr-backup.timer "$UNIT_DIR"/ai-nvr.target
systemctl daemon-reload
echo "已安装单元；启动：systemctl enable --now ai-nvr.target ai-nvr-backup.timer"
echo "日志：journalctl -u ai-nvr-api -f 或 /var/log/ai-nvr/*.log；备份日志：journalctl -u ai-nvr-backup -f"
