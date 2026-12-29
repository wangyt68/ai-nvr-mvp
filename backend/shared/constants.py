"""AI-NVR MVP 全局常量（对齐 MVP-02 §5/§6/§7/§8）。

所有数值为目标/估算值，可通过 system_configs / 环境变量覆盖。
"""
from __future__ import annotations

# ---------- 状态词（MVP-02 §8.1） ----------
STATUS_SUCCEEDED = "SUCCEEDED"
STATUS_NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
STATUS_CONFIRM_REQUIRED = "CONFIRM_REQUIRED"
STATUS_DRY_RUN_REQUIRED = "DRY_RUN_REQUIRED"
STATUS_PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
STATUS_UNDONE = "UNDONE"
STATUS_DEGRADED = "DEGRADED"
STATUS_REJECTED = "REJECTED"

VALID_STATUSES = frozenset({
    STATUS_SUCCEEDED, STATUS_NEEDS_CLARIFICATION, STATUS_CONFIRM_REQUIRED,
    STATUS_DRY_RUN_REQUIRED, STATUS_PARTIAL_SUCCESS, STATUS_UNDONE,
    STATUS_DEGRADED, STATUS_REJECTED,
})

# ---------- 风险等级（FR-14，静态配置，LLM 不可自降） ----------
RISK_LOW = "low"
RISK_MEDIUM = "medium"
RISK_HIGH = "high"
VALID_RISK_LEVELS = frozenset({RISK_LOW, RISK_MEDIUM, RISK_HIGH})
RISK_ORDER = {RISK_LOW: 0, RISK_MEDIUM: 1, RISK_HIGH: 2}

# ---------- 功能权限（MVP-02 §6.1） ----------
CAP_PREVIEW = "preview"
CAP_PLAYBACK = "playback"
CAP_CONFIG = "config"
CAP_EXPORT = "export"
CAP_ADMIN = "admin"
ALL_CAPABILITIES = frozenset({CAP_PREVIEW, CAP_PLAYBACK, CAP_CONFIG, CAP_EXPORT, CAP_ADMIN})

ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    "admin": frozenset({CAP_PREVIEW, CAP_PLAYBACK, CAP_CONFIG, CAP_EXPORT, CAP_ADMIN}),
    "operator": frozenset({CAP_PREVIEW, CAP_PLAYBACK, CAP_CONFIG}),
    "guest": frozenset({CAP_PREVIEW, CAP_PLAYBACK}),
}

# ---------- 11 个白名单工具（AI 仅可调用） ----------
ALLOWED_TOOLS: frozenset[str] = frozenset({
    "channel.list",
    "device.status",
    "storage.status",
    "event.query",
    "record.query",
    "preview.set_layout",
    "preview.open",
    "playback.open",
    "channel.rename",
    "record.set_policy",
    "event.set_rule",
})

# ---------- 5 个高危工具（仅 GUI 受控入口，不向 AI 暴露） ----------
HIGH_RISK_TOOLS: frozenset[str] = frozenset({
    "record.delete",
    "storage.format",
    "record.set_all_off",
    "system.factory_reset",
    "auth.change_password",
})

# 高危二次确认文字凭据（P4 默认）
CONFIRM_TEXT_REQUIRED = "确认执行"

# ---------- 执行器 / 会话默认值（目标/估算） ----------
DEFAULT_ACCESS_TOKEN_TTL_MIN = 30
DEFAULT_REFRESH_TOKEN_TTL_HOUR = 8
DEFAULT_IDLE_TIMEOUT_MIN = 15
DEFAULT_FAILED_LOGIN_LIMIT = 5
DEFAULT_LOCK_MINUTES = 5
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
DEFAULT_SNAPSHOT_RETENTION_DAYS = 7
DEFAULT_SNAPSHOT_MAX_PER_USER = 20
DEFAULT_IDEMPOTENCY_TTL_HOURS = 24
DEFAULT_STREAM_URL_TTL_MIN = 5
DEFAULT_AGENT_RATE_LIMIT_PER_MIN = 30
MAX_EVENT_QUERY_SPAN_DAYS = 30
MAX_CHANNELS = 8

# ---------- 通道状态 ----------
CHANNEL_ONLINE = "online"
CHANNEL_OFFLINE = "offline"
VALID_CHANNEL_STATUS = frozenset({CHANNEL_ONLINE, CHANNEL_OFFLINE})

# ---------- 工具调用状态 ----------
INVOCATION_PENDING = "pending"
INVOCATION_SUCCESS = "success"
INVOCATION_FAILED = "failed"
INVOCATION_REJECTED = "rejected"
INVOCATION_BLOCKED = "blocked"
INVOCATION_UNDONE = "undone"
VALID_INVOCATION_STATUS = frozenset({
    INVOCATION_PENDING, INVOCATION_SUCCESS, INVOCATION_FAILED,
    INVOCATION_REJECTED, INVOCATION_BLOCKED, INVOCATION_UNDONE,
})

# ---------- 审计 actor_type ----------
ACTOR_HUMAN = "human"
ACTOR_AI = "ai"
VALID_ACTOR_TYPES = frozenset({ACTOR_HUMAN, ACTOR_AI})

# ---------- 解析器版本（可解释性 FR-08） ----------
PARSER_VERSION = "rules-0.1.0"
PROMPT_VERSION = "prompt-0.1.0"
