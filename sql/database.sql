-- ============================================================================
-- AI-NVR MVP 单文件建表 SQL（完整 schema 快照 + 索引 + 约束 + 种子数据）
-- ----------------------------------------------------------------------------
-- 技术栈：SQLite 3.45+ (WAL / foreign_keys=ON / busy_timeout) + SQLAlchemy 2 + Alembic
-- 对齐基线：docs/MVP-01-范围与验收.md (FR-01~FR-19)、docs/MVP-02-架构与接口.md (§5/§6/§7/§9)
-- 执行方式：sqlite3 <db_path> < project/sql/database.sql
-- 重要：PRAGMA foreign_keys 为连接级开关，每次新建 SQLite 连接（含 SQLAlchemy 引擎
--       connect 事件）必须显式执行 PRAGMA foreign_keys=ON，否则外键不生效。
-- 时间口径：所有时间戳均为 epoch 毫秒（UTC），与 MVP-02 §8.1 一致
-- 数值口径：全部为目标/估算，非实测数据
-- 安全纪律：本文件不含任何明文口令、Token、HMAC 密钥或设备凭据
-- 范围纪律：不含 ClipIndex / Embedding / EvidencePack 等 V1 语义检索与证据包表
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 0. 数据库基础设置（SQLite 会话级 PRAGMA）
-- ----------------------------------------------------------------------------
PRAGMA journal_mode = WAL;          -- 读写并发，录像主链路与审计/配置写分离
PRAGMA foreign_keys = ON;           -- 强制外键完整性
PRAGMA busy_timeout = 5000;         -- 写锁等待 5s（目标），避免瞬时锁竞争报错
PRAGMA synchronous = NORMAL;        -- WAL 下兼顾掉电安全与 IO 性能（目标）
PRAGMA temp_store = MEMORY;

-- ============================================================================
-- 1. 认证与权限域：roles / users / sessions / user_channel_grants
-- ============================================================================

-- 1.1 角色表（单一主角色；capabilities_json 为功能权限矩阵唯一真源）
CREATE TABLE IF NOT EXISTS roles (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    code              TEXT    NOT NULL UNIQUE
                              CHECK (code IN ('admin', 'operator', 'guest')),
    name              TEXT    NOT NULL,
    capabilities_json TEXT    NOT NULL CHECK (json_valid(capabilities_json)),
    description       TEXT    NOT NULL DEFAULT '',
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

-- 1.2 用户表（argon2id 加盐哈希；首登强制改密；失败锁定）
CREATE TABLE IF NOT EXISTS users (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    username              TEXT    NOT NULL UNIQUE,
    password_hash         TEXT    NOT NULL DEFAULT '',   -- argon2id；由 bootstrap 写入，SQL 不含口令
    role_id               INTEGER NOT NULL REFERENCES roles(id) ON DELETE RESTRICT,
    display_name          TEXT    NOT NULL DEFAULT '',
    status                TEXT    NOT NULL DEFAULT 'active'
                                  CHECK (status IN ('active', 'locked', 'disabled')),
    must_change_password  INTEGER NOT NULL DEFAULT 1
                                  CHECK (must_change_password IN (0, 1)),
    failed_login_count    INTEGER NOT NULL DEFAULT 0 CHECK (failed_login_count >= 0),
    locked_until          INTEGER,                       -- epoch ms；NULL=未锁定
    password_changed_at   INTEGER,
    last_login_at         INTEGER,
    created_at            INTEGER NOT NULL,
    updated_at            INTEGER NOT NULL
);

-- 1.3 服务端会话表（JWT 双控 + 主动吊销 + 闲置超时，FR-06 / E-13）
CREATE TABLE IF NOT EXISTS sessions (
    id                    TEXT    PRIMARY KEY,           -- UUID
    user_id               INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    access_jti            TEXT    NOT NULL UNIQUE,
    refresh_jti           TEXT    NOT NULL UNIQUE,
    issued_at             INTEGER NOT NULL,              -- iat
    access_exp            INTEGER NOT NULL,
    refresh_exp           INTEGER NOT NULL,
    last_active_at        INTEGER NOT NULL,
    revoked               INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    revoke_reason         TEXT,
    ip                    TEXT,
    created_at            INTEGER NOT NULL,
    updated_at            INTEGER NOT NULL
);

-- 1.4 通道级数据范围授权表（UserChannelGrant，MVP-02 §6.1）
--     数据范围 = 该用户在此表中对应能力为 1 的通道集合；admin 可绕过（全部通道）
CREATE TABLE IF NOT EXISTS user_channel_grants (
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    channel_id  INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    can_preview  INTEGER NOT NULL DEFAULT 0 CHECK (can_preview  IN (0, 1)),
    can_playback INTEGER NOT NULL DEFAULT 0 CHECK (can_playback IN (0, 1)),
    can_config   INTEGER NOT NULL DEFAULT 0 CHECK (can_config   IN (0, 1)),
    can_export   INTEGER NOT NULL DEFAULT 0 CHECK (can_export   IN (0, 1)),
    granted_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (user_id, channel_id)
);

-- ============================================================================
-- 2. 设备与业务配置域：channels / record_plans / event_rules / events
-- ============================================================================

-- 2.1 通道表（FR-01 设备与通道接入；name 允许重复以支撑别名歧义消歧 E-02）
CREATE TABLE IF NOT EXISTS channels (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,  -- 通道号，P1 建议 ≤8
    name               TEXT    NOT NULL,                   -- 去注入后 1~32 字符（估算）
    group_name         TEXT    NOT NULL DEFAULT '',        -- 分组/楼层标签（避 SQL 关键字 group）
    protocol           TEXT    NOT NULL CHECK (protocol IN ('ONVIF', 'RTSP')),
    ip                 TEXT    NOT NULL,
    port               INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
    credential_ref     TEXT    NOT NULL DEFAULT '',        -- 设备账号口令引用（0600 密钥文件条目），禁明文
    main_stream_url    TEXT    NOT NULL DEFAULT '',        -- 主码流（录像）
    sub_stream_url     TEXT    NOT NULL DEFAULT '',        -- 子码流（预览）
    enabled            INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    status             TEXT    NOT NULL DEFAULT 'offline' CHECK (status IN ('online', 'offline')),
    last_heartbeat_at  INTEGER,                            -- 心跳时间戳（epoch ms）
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL
);

-- 2.2 录像策略表（RecordPlan；每通道一条，按通道幂等，匹配 PUT /api/record-plans/{channel_id}）
CREATE TABLE IF NOT EXISTS record_plans (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id        INTEGER NOT NULL UNIQUE REFERENCES channels(id) ON DELETE CASCADE,
    policy_type       TEXT    NOT NULL DEFAULT 'continuous'
                              CHECK (policy_type IN ('continuous', 'scheduled', 'motion', 'hybrid')),
    weekdays_json     TEXT    NOT NULL DEFAULT '[1,2,3,4,5,6,7]' CHECK (json_valid(weekdays_json)),
    time_ranges_json  TEXT    NOT NULL DEFAULT '[{"start":"00:00","end":"23:59"}]' CHECK (json_valid(time_ranges_json)),
    trigger_type      TEXT    NOT NULL DEFAULT 'none'
                              CHECK (trigger_type IN ('none', 'motion', 'event', 'both')),
    retention_days    INTEGER NOT NULL DEFAULT 30 CHECK (retention_days BETWEEN 1 AND 365),
    status            TEXT    NOT NULL DEFAULT 'active'
                              CHECK (status IN ('active', 'disabled', 'conflict')),
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

-- 2.3 布防规则表（event.set_rule，最简布防开关/时段；可撤销快照对象）
CREATE TABLE IF NOT EXISTS event_rules (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id        INTEGER NOT NULL UNIQUE REFERENCES channels(id) ON DELETE CASCADE,
    enabled           INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    weekdays_json     TEXT    NOT NULL DEFAULT '[1,2,3,4,5,6,7]' CHECK (json_valid(weekdays_json)),
    time_ranges_json  TEXT    NOT NULL DEFAULT '[{"start":"00:00","end":"23:59"}]' CHECK (json_valid(time_ranges_json)),
    status            TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

-- 2.4 事件表（FR-05；不含 V1 的 embedding_id；bbox/attributes/thumbnail 为可选）
CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id      INTEGER NOT NULL REFERENCES channels(id) ON DELETE RESTRICT,
    ts              INTEGER NOT NULL,                       -- 事件发生时间（epoch ms）
    type            TEXT    NOT NULL
                            CHECK (type IN ('motion_detection', 'video_loss', 'device_offline',
                                            'disk_error', 'illegal_login')),
    severity        TEXT    NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'critical')),
    ack_status      TEXT    NOT NULL DEFAULT 'pending'
                            CHECK (ack_status IN ('pending', 'acknowledged', 'ignored')),
    bbox_json       TEXT    CHECK (bbox_json IS NULL OR json_valid(bbox_json)),
    attributes_json TEXT    CHECK (attributes_json IS NULL OR json_valid(attributes_json)),
    thumbnail_path  TEXT,
    confidence      REAL    CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    description     TEXT    NOT NULL DEFAULT '',
    acked_by        INTEGER REFERENCES users(id) ON DELETE SET NULL,
    acked_at        INTEGER,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

-- ============================================================================
-- 3. AI Agent 域：agent_sessions / agent_messages / agent_tool_invocations
-- ============================================================================

-- 3.1 对话会话表（多轮上下文与 @通道 引用，FR-08）
CREATE TABLE IF NOT EXISTS agent_sessions (
    id               TEXT    PRIMARY KEY,                  -- UUID，/api/agent/chat 的 session_id
    user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    auth_session_id  TEXT    REFERENCES sessions(id) ON DELETE SET NULL,
    title            TEXT    NOT NULL DEFAULT '',
    status           TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    last_active_at   INTEGER NOT NULL,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);

-- 3.2 对话消息表（结构化解析依据与回执，支撑 /api/agent/sessions/{id}/history）
CREATE TABLE IF NOT EXISTS agent_messages (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id         TEXT    NOT NULL REFERENCES agent_sessions(id) ON DELETE CASCADE,
    turn_index         INTEGER NOT NULL CHECK (turn_index >= 0),
    role               TEXT    NOT NULL CHECK (role IN ('user', 'assistant', 'system_card')),
    content            TEXT    NOT NULL DEFAULT '',
    parsed_intent_json TEXT    CHECK (parsed_intent_json IS NULL OR json_valid(parsed_intent_json)),
    parser_version     TEXT,
    prompt_version     TEXT,
    request_id         TEXT,
    created_at         INTEGER NOT NULL,
    UNIQUE (session_id, turn_index)
);

-- 3.3 工具调用回执与撤销快照表（承接 MVP-02 §7.2 步骤 7/8/9）
--     status: pending/success/failed/rejected/blocked/undone
--     撤销快照字段：snapshot_id / snapshot_entity / snapshot_before_json / snapshot_after_json /
--                  snapshot_status / snapshot_expires_at / undo_of_invocation_id
CREATE TABLE IF NOT EXISTS agent_tool_invocations (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id             TEXT    NOT NULL,               -- 全链路追踪 ID
    agent_session_id       TEXT    REFERENCES agent_sessions(id) ON DELETE SET NULL,
    auth_session_id        TEXT    REFERENCES sessions(id) ON DELETE SET NULL,
    actor_user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    tool                   TEXT    NOT NULL,               -- 11 白名单工具名或 5 高危工具名
    category               TEXT    NOT NULL CHECK (category IN ('query', 'preview', 'playback', 'config', 'high_risk')),
    risk_level             TEXT    NOT NULL CHECK (risk_level IN ('low', 'medium', 'high')),
    capability             TEXT    NOT NULL CHECK (capability IN ('any', 'preview', 'playback', 'config', 'export', 'admin')),
    params_json            TEXT    NOT NULL CHECK (json_valid(params_json)),
    target_channels_json   TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(target_channels_json)),
    status                 TEXT    NOT NULL DEFAULT 'pending'
                                   CHECK (status IN ('pending', 'success', 'failed', 'rejected', 'blocked', 'undone')),
    result_code            TEXT,                           -- 对齐 MVP-02 §8.2 错误码
    result_message         TEXT,
    receipts_json          TEXT    CHECK (receipts_json IS NULL OR json_valid(receipts_json)),
    idempotency_key        TEXT    UNIQUE,
    dry_run                INTEGER NOT NULL DEFAULT 0 CHECK (dry_run IN (0, 1)),
    confirm_status         TEXT    NOT NULL DEFAULT 'none'
                                   CHECK (confirm_status IN ('none', 'not_required', 'pending',
                                                             'confirmed', 'cancelled', 'denied')),
    -- 撤销快照（中风险配置操作执行前 before 值；保留 7 天/单用户最近 20 条，估算）
    snapshot_id            TEXT    UNIQUE,
    snapshot_entity        TEXT    CHECK (snapshot_entity IS NULL OR
                                          snapshot_entity IN ('channel', 'record_plan', 'event_rule')),
    snapshot_before_json   TEXT    CHECK (snapshot_before_json IS NULL OR json_valid(snapshot_before_json)),
    snapshot_after_json    TEXT    CHECK (snapshot_after_json IS NULL OR json_valid(snapshot_after_json)),
    snapshot_status        TEXT    NOT NULL DEFAULT 'none'
                                   CHECK (snapshot_status IN ('none', 'active', 'undone', 'expired')),
    snapshot_expires_at    INTEGER,
    undo_of_invocation_id  INTEGER REFERENCES agent_tool_invocations(id) ON DELETE SET NULL,
    parser_version         TEXT,
    prompt_version         TEXT,
    created_at             INTEGER NOT NULL,
    updated_at             INTEGER NOT NULL,
    undone_at              INTEGER
);

-- ============================================================================
-- 4. 护栏凭据与幂等域：idempotency_keys / confirm_tokens
-- ============================================================================

-- 4.1 幂等键表（写操作 Idempotency-Key 去重，估算保留 24h，MVP-02 §8.1/§10.4）
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key           TEXT    PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint      TEXT    NOT NULL,
    request_hash  TEXT    NOT NULL,
    response_json TEXT    CHECK (response_json IS NULL OR json_valid(response_json)),
    status        TEXT    NOT NULL DEFAULT 'in_progress'
                          CHECK (status IN ('in_progress', 'completed')),
    expires_at    INTEGER NOT NULL,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

-- 4.2 二次确认 / dry-run 凭据表（一次性，绑定发起人会话与影响清单摘要，防重放）
CREATE TABLE IF NOT EXISTS confirm_tokens (
    token            TEXT    PRIMARY KEY,
    user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    auth_session_id  TEXT    REFERENCES sessions(id) ON DELETE SET NULL,
    kind             TEXT    NOT NULL CHECK (kind IN ('confirm', 'dry_run')),
    tool             TEXT    NOT NULL,
    impact_digest    TEXT    NOT NULL,
    payload_json     TEXT    NOT NULL CHECK (json_valid(payload_json)),
    status           TEXT    NOT NULL DEFAULT 'unused'
                             CHECK (status IN ('unused', 'used', 'cancelled', 'expired')),
    expires_at       INTEGER NOT NULL,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);

-- ============================================================================
-- 5. 审计域：audit_logs（只追加 + HMAC 哈希链防篡改，FR-18 / M5 / MVP-02 §9.2）
-- ============================================================================
-- 说明：
--   * hash = HMAC-SHA256(key, prev_hash || canonical_json(除 hash 外所有字段))
--   * HMAC 密钥存于 0600 权限文件（NVR_AUDIT_HMAC_KEY），绝不入库；由 nvr-api.audit 计算
--   * 首条 prev_hash = 64 个 '0'（GENESIS）
--   * 仅允许 INSERT / SELECT；以下触发器禁止 UPDATE / DELETE 并校验链连续性
CREATE TABLE IF NOT EXISTS audit_logs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    actor             INTEGER NOT NULL,               -- 发起人 user_id（AI 发起时亦为发起人）
    actor_type        TEXT    NOT NULL CHECK (actor_type IN ('human', 'ai')),
    ts                INTEGER NOT NULL,               -- epoch ms UTC
    action            TEXT    NOT NULL,               -- 工具名或 REST action（含 undo）
    target            TEXT    NOT NULL DEFAULT '',    -- 目标摘要（通道号/资源 ID）
    params            TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(params)),
    risk_level        TEXT    NOT NULL CHECK (risk_level IN ('low', 'medium', 'high')),
    result            TEXT    NOT NULL CHECK (result IN ('success', 'failed', 'rejected',
                                                        'blocked', 'cancelled', 'undone')),
    confirm_status    TEXT    NOT NULL DEFAULT 'none'
                              CHECK (confirm_status IN ('none', 'not_required', 'pending',
                                                        'confirmed', 'cancelled', 'denied')),
    parser_version    TEXT,
    prompt_version    TEXT,
    request_id        TEXT    NOT NULL,
    ai_session_id     TEXT,
    invocation_id     INTEGER REFERENCES agent_tool_invocations(id) ON DELETE SET NULL,
    prev_hash         TEXT    NOT NULL,               -- 前一条 hash
    hash              TEXT    NOT NULL,               -- HMAC-SHA256 链节点
    created_at        INTEGER NOT NULL
);

-- 5.1 只追加触发器：禁止 UPDATE
CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'AUDIT_APPEND_ONLY: UPDATE forbidden');
END;

-- 5.2 只追加触发器：禁止 DELETE
CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'AUDIT_APPEND_ONLY: DELETE forbidden');
END;

-- 5.3 哈希链连续性守卫：新行 prev_hash 必须等于当前末行 hash（首行为 GENESIS）
CREATE TRIGGER IF NOT EXISTS trg_audit_logs_chain_guard
BEFORE INSERT ON audit_logs
WHEN (
    SELECT COALESCE(
        (SELECT hash FROM audit_logs ORDER BY id DESC LIMIT 1),
        '0000000000000000000000000000000000000000000000000000000000000000'
    )
) <> NEW.prev_hash
BEGIN
    SELECT RAISE(ABORT, 'AUDIT_CHAIN_BROKEN: prev_hash mismatch');
END;

-- ============================================================================
-- 6. 系统配置域：system_configs
-- ============================================================================
-- 说明：is_secret=1 的行只存密钥文件引用而非明文；MVP 不在库中保存任何密钥
CREATE TABLE IF NOT EXISTS system_configs (
    key         TEXT    PRIMARY KEY,
    value       TEXT    NOT NULL,
    value_type  TEXT    NOT NULL DEFAULT 'string'
                        CHECK (value_type IN ('string', 'int', 'bool', 'json')),
    scope       TEXT    NOT NULL DEFAULT 'system'
                        CHECK (scope IN ('system', 'auth', 'audit', 'ai', 'storage')),
    description TEXT    NOT NULL DEFAULT '',
    is_secret   INTEGER NOT NULL DEFAULT 0 CHECK (is_secret IN (0, 1)),
    updated_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);

-- ============================================================================
-- 7. 索引清单（依据 MVP 高频查询路径设计，见 MVP-03 §4）
-- ============================================================================

-- 7.1 通道心跳与列表过滤（device.status / channel.list / 心跳状态刷新）
CREATE INDEX IF NOT EXISTS idx_channels_status_hb ON channels(status, last_heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_channels_group_name ON channels(group_name);

-- 7.2 通道级授权反查（用户数据范围下推、按通道查被授权用户）
CREATE INDEX IF NOT EXISTS idx_ucg_channel_user ON user_channel_grants(channel_id, user_id);

-- 7.3 事件按时间 + 通道查询（event.query 基座，FR-05）
CREATE INDEX IF NOT EXISTS idx_events_channel_ts ON events(channel_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_type_ack ON events(type, ack_status);

-- 7.4 审计按 actor_type + 时间、按发起人、按 request_id 查询（FR-18/19、M5）
CREATE INDEX IF NOT EXISTS idx_audit_actor_type_ts ON audit_logs(actor_type, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor_ts ON audit_logs(actor, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_logs(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_action_ts ON audit_logs(action, ts DESC);

-- 7.5 工具调用按会话 / 用户 / 幂等键 / 撤销快照可用性查询
CREATE INDEX IF NOT EXISTS idx_inv_session_created ON agent_tool_invocations(agent_session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_inv_actor_created ON agent_tool_invocations(actor_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_inv_request ON agent_tool_invocations(request_id);
CREATE INDEX IF NOT EXISTS idx_inv_snapshot_active ON agent_tool_invocations(snapshot_status, snapshot_expires_at);

-- 7.6 会话过期清理、对话消息、凭据到期清理
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(refresh_exp);
CREATE INDEX IF NOT EXISTS idx_messages_session_turn ON agent_messages(session_id, turn_index);
CREATE INDEX IF NOT EXISTS idx_idempotency_exp ON idempotency_keys(expires_at);
CREATE INDEX IF NOT EXISTS idx_confirm_tokens_exp ON confirm_tokens(expires_at);

-- ============================================================================
-- 7.7 读侧运营 / 调查 / 规则治理扩展表（2026-12-27 追加；均 IF NOT EXISTS 幂等）
-- ============================================================================

-- 事件卡（Incident）：把同一通道同类型的相邻事件聚合为带证据与置信度的事件卡，
-- 支持人工确认/驳回并回写 events.ack_status（确认→acknowledged，驳回→ignored）。
CREATE TABLE IF NOT EXISTS incidents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint     TEXT    NOT NULL UNIQUE,               -- channel:type:窗口桶，用于同步去重
    channel_id      INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    type            TEXT    NOT NULL,
    severity        TEXT    NOT NULL DEFAULT 'info' CHECK (severity IN ('info','warning','critical')),
    status          TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open','confirmed','rejected','closed')),
    confidence      REAL    NOT NULL DEFAULT 0.5 CHECK (confidence >= 0 AND confidence <= 1),
    title           TEXT    NOT NULL,
    summary         TEXT    NOT NULL DEFAULT '',
    first_ts        INTEGER NOT NULL,
    last_ts         INTEGER NOT NULL,
    event_count     INTEGER NOT NULL DEFAULT 1,
    evidence_json   TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(evidence_json)),
    feedback_note   TEXT    NOT NULL DEFAULT '',
    created_by      INTEGER,
    confirmed_by    INTEGER,
    confirmed_at    INTEGER,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_channel_ts ON incidents(channel_id, first_ts DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);

-- 规则版本表：event_rule / record_plan 每次写入产生新版本（含回滚产生的版本）
CREATE TABLE IF NOT EXISTS rule_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id    INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    kind          TEXT    NOT NULL CHECK (kind IN ('event_rule','record_plan')),
    version       INTEGER NOT NULL,
    snapshot_json TEXT    NOT NULL CHECK (json_valid(snapshot_json)),
    source        TEXT    NOT NULL DEFAULT 'manual',
    note          TEXT    NOT NULL DEFAULT '',
    created_by    INTEGER,
    created_at    INTEGER NOT NULL,
    UNIQUE(channel_id, kind, version)
);
CREATE INDEX IF NOT EXISTS idx_rule_versions_channel ON rule_versions(channel_id, kind, version DESC);

-- 规则影子回放记录：候选规则在历史事件上的只读回放结果
CREATE TABLE IF NOT EXISTS rule_shadow_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id      INTEGER NOT NULL,
    kind            TEXT    NOT NULL,
    candidate_json  TEXT    NOT NULL CHECK (json_valid(candidate_json)),
    start_ms        INTEGER NOT NULL,
    end_ms          INTEGER NOT NULL,
    total_events    INTEGER NOT NULL DEFAULT 0,
    would_trigger   INTEGER NOT NULL DEFAULT 0,
    suppressed      INTEGER NOT NULL DEFAULT 0,
    details_json    TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
    created_by      INTEGER,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_channel_ts ON rule_shadow_runs(channel_id, created_at DESC);

-- 每日运行摘要归档与推送状态（date=YYYY-MM-DD 主键）
CREATE TABLE IF NOT EXISTS daily_digests (
    date            TEXT PRIMARY KEY,
    summary         TEXT    NOT NULL,
    mode            TEXT    NOT NULL DEFAULT 'template',
    facts_json      TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(facts_json)),
    pushed_at       INTEGER,
    push_status     TEXT    NOT NULL DEFAULT 'not_pushed',
    push_detail     TEXT    NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

-- 只读调查 Case：保存调查问题、步骤轨迹、发现与证据引用（只读调查 Agent 产出）
CREATE TABLE IF NOT EXISTS investigation_cases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    case_no         TEXT    NOT NULL UNIQUE,
    question        TEXT    NOT NULL,
    session_id      TEXT    NOT NULL DEFAULT '',
    actor_id        INTEGER,
    status          TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open','confirmed','closed')),
    start_ms        INTEGER,
    end_ms          INTEGER,
    steps_json      TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(steps_json)),
    findings_json   TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(findings_json)),
    evidence_json   TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(evidence_json)),
    conclusion      TEXT    NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_actor_created ON investigation_cases(actor_id, created_at DESC);

-- 技能包（场景化检查清单）：steps_json 仅包含只读查询工具
CREATE TABLE IF NOT EXISTS skill_packs (
    id            TEXT    PRIMARY KEY,
    name          TEXT    NOT NULL,
    scene         TEXT    NOT NULL,
    description   TEXT    NOT NULL DEFAULT '',
    steps_json    TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(steps_json)),
    enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);

-- 场景记忆：人工备注 + 事件卡反馈沉淀（用于复核建议与技能包参考）
CREATE TABLE IF NOT EXISTS scenario_memory (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    scene         TEXT    NOT NULL,
    channel_id    INTEGER,
    note          TEXT    NOT NULL,
    source        TEXT    NOT NULL DEFAULT 'manual',
    created_by    INTEGER,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scenario_memory_scene ON scenario_memory(scene, updated_at DESC);

INSERT OR IGNORE INTO skill_packs(id, name, scene, description, steps_json, enabled, created_at, updated_at) VALUES
('perimeter', '周界防范巡检', '周界',
 '检查周界通道在线情况、近 24 小时移动侦测事件与最近录像覆盖，给出复核建议。',
 '[{"key":"channels","title":"检查各通道在线状态","tool":"device.status","params":{}},{"key":"events","title":"查询近 24 小时移动侦测事件","tool":"event.query","params":{"hours":24,"type":"motion_detection"}},{"key":"recordings","title":"检查最近 1 小时录像覆盖","tool":"record.query","params":{"minutes":60}}]',
 1, 1700000000000, 1700000000000),
('fire_lane', '消防通道占用巡检', '消防通道',
 '检查消防通道监控通道在线情况、近 24 小时移动侦测事件与录像覆盖率，辅助判断是否存在占用。',
 '[{"key":"channels","title":"检查消防通道摄像头在线状态","tool":"device.status","params":{}},{"key":"events","title":"查询近 24 小时移动侦测事件","tool":"event.query","params":{"hours":24,"type":"motion_detection"}},{"key":"recordings","title":"检查最近 1 小时录像覆盖","tool":"record.query","params":{"minutes":60}}]',
 1, 1700000000000, 1700000000000),
('duty_absence', '值班离岗巡检', '值班室',
 '检查值班室通道在线情况、近 24 小时设备离线/移动侦测事件与存储余量，辅助发现离岗或设备异常。',
 '[{"key":"channels","title":"检查值班室通道在线状态","tool":"device.status","params":{}},{"key":"events","title":"查询近 24 小时异常事件","tool":"event.query","params":{"hours":24}},{"key":"storage","title":"检查存储余量与可录时长","tool":"storage.status","params":{}}]',
 1, 1700000000000, 1700000000000);

-- ============================================================================
-- 8. updated_at 自动维护触发器（audit_logs 除外：只追加无 updated_at）
-- ============================================================================
CREATE TRIGGER IF NOT EXISTS trg_users_updated_at BEFORE UPDATE ON users
BEGIN UPDATE users SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_sessions_updated_at BEFORE UPDATE ON sessions
BEGIN UPDATE sessions SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_channels_updated_at BEFORE UPDATE ON channels
BEGIN UPDATE channels SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_ucg_updated_at BEFORE UPDATE ON user_channel_grants
BEGIN UPDATE user_channel_grants SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000)
    WHERE user_id = NEW.user_id AND channel_id = NEW.channel_id; END;
CREATE TRIGGER IF NOT EXISTS trg_record_plans_updated_at BEFORE UPDATE ON record_plans
BEGIN UPDATE record_plans SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_event_rules_updated_at BEFORE UPDATE ON event_rules
BEGIN UPDATE event_rules SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_events_updated_at BEFORE UPDATE ON events
BEGIN UPDATE events SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_agent_sessions_updated_at BEFORE UPDATE ON agent_sessions
BEGIN UPDATE agent_sessions SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_inv_updated_at BEFORE UPDATE ON agent_tool_invocations
BEGIN UPDATE agent_tool_invocations SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_idempotency_updated_at BEFORE UPDATE ON idempotency_keys
BEGIN UPDATE idempotency_keys SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE key = NEW.key; END;
CREATE TRIGGER IF NOT EXISTS trg_confirm_tokens_updated_at BEFORE UPDATE ON confirm_tokens
BEGIN UPDATE confirm_tokens SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE token = NEW.token; END;
CREATE TRIGGER IF NOT EXISTS trg_system_configs_updated_at BEFORE UPDATE ON system_configs
BEGIN UPDATE system_configs SET updated_at = (CAST(strftime('%s','now') AS INTEGER) * 1000) WHERE key = NEW.key; END;

-- ============================================================================
-- 9. 初始化种子数据（仅角色与最小权限矩阵、系统配置；不含管理员口令）
--    说明：默认管理员账号由 /api/system/bootstrap 从环境变量读取初始口令并 argon2id 哈希后创建，
--          且置 must_change_password=1（首登强制改密），禁止把口令/哈希写入本 SQL。
-- ============================================================================
INSERT OR IGNORE INTO roles (code, name, capabilities_json, description, created_at, updated_at) VALUES
    ('admin',    '管理员', '["preview","playback","config","export","admin"]',
     '全部通道 + 用户/权限/系统管理；高危满足三要素可进入可执行态', 1700000000000, 1700000000000),
    ('operator', '操作员', '["preview","playback","config"]',
     '仅被授权通道的预览/回放/配置；一律拒绝高危操作(E-06)', 1700000000000, 1700000000000),
    ('guest',    '访客',   '["preview"]',
     '仅被授权通道的预览（可按通道授权 playback）；一律拒绝配置与高危', 1700000000000, 1700000000000);

INSERT OR IGNORE INTO system_configs (key, value, value_type, scope, description, is_secret, created_at, updated_at) VALUES
    ('system.max_channels',              '8',     'int',  'system', 'P1 建议默认最大通道数（估算/待拍板）',        0, 1700000000000, 1700000000000),
    ('auth.access_token_ttl_sec',        '1800',  'int',  'auth',   'access_token 有效期 30min（目标）',            0, 1700000000000, 1700000000000),
    ('auth.refresh_token_ttl_sec',       '28800', 'int',  'auth',   'refresh_token 有效期 8h（目标）',              0, 1700000000000, 1700000000000),
    ('auth.session_idle_timeout_sec',    '900',   'int',  'auth',   '闲置超时 15min（目标，E-13）',                 0, 1700000000000, 1700000000000),
    ('auth.failed_login_max',            '5',     'int',  'auth',   '连续失败 5 次锁定（目标）',                    0, 1700000000000, 1700000000000),
    ('auth.failed_login_lock_sec',       '300',   'int',  'auth',   '锁定时长 5min（目标）',                        0, 1700000000000, 1700000000000),
    ('auth.password_min_length',         '8',     'int',  'auth',   '密码最小长度 8（估算）',                       0, 1700000000000, 1700000000000),
    ('audit.genesis_hash',               '0000000000000000000000000000000000000000000000000000000000000000',
                                                  'string','audit', 'HMAC 哈希链 GENESIS 前驱值',                 0, 1700000000000, 1700000000000),
    ('audit.hmac_key_ref',               'env:NVR_AUDIT_HMAC_KEY', 'string', 'audit',
                                                  'HMAC 密钥引用（0600 文件/环境变量），禁存明文', 1, 1700000000000, 1700000000000),
    ('ai.snapshot_retention_days',       '7',     'int',  'ai',     '撤销快照保留期 7 天（估算）',                  0, 1700000000000, 1700000000000),
    ('ai.snapshot_max_per_user',         '20',    'int',  'ai',     '单用户保留最近 20 条快照（估算）',             0, 1700000000000, 1700000000000),
    ('ai.idempotency_ttl_sec',           '86400', 'int',  'ai',     '幂等键保留 24h（估算）',                       0, 1700000000000, 1700000000000),
    ('ai.parse_timeout_ms',              '3000',  'int',  'ai',     '单条意图解析超时 3s（目标）',                  0, 1700000000000, 1700000000000),
    ('ai.tool_timeout_ms',               '5000',  'int',  'ai',     '单次工具调用超时 5s（目标）',                  0, 1700000000000, 1700000000000),
    ('ai.parser_version',                'rules-0.1.0', 'string', 'ai', '当前解析规则版本（RK-18 版本化回退）',   0, 1700000000000, 1700000000000),
    ('ai.prompt_version',                'prompt-0.1.0','string', 'ai', '当前系统提示版本（RK-18 版本化回退）',   0, 1700000000000, 1700000000000),
    ('storage.warning_free_ratio',       '0.10',  'string','storage','满盘告警余量阈值 10%（估算）',               0, 1700000000000, 1700000000000);

-- ============================================================================
-- 10. 迁移记录占位（Alembic 管理版本；本快照等价于 migrations/0001_init + 0002_seed）
--     实际部署以 alembic_version 表由 Alembic 自动维护，此处不手工伪造 revision

-- ============================================================================
-- 11. P1 证据层：跨设备能力协商、统一事件 Schema 与可验证据包
--     设计原则：厂商协议差异隔离在适配器层，证据字段不可篡改，只追加。
-- ============================================================================
CREATE TABLE IF NOT EXISTS device_channels (
    channel_id        INTEGER PRIMARY KEY REFERENCES channels(id) ON DELETE CASCADE,
    source_protocol   TEXT NOT NULL CHECK (source_protocol IN ('onvif','gb28181','rtsp_mock','vendor_api')),
    vendor_device_id  TEXT NOT NULL DEFAULT '',
    gb28181_code      TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    created_at        INTEGER NOT NULL,
    updated_at        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS events_v2 (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id          INTEGER NOT NULL REFERENCES channels(id) ON DELETE RESTRICT,
    source_protocol     TEXT NOT NULL,
    source_event_id     TEXT NOT NULL DEFAULT '',
    raw_type            TEXT NOT NULL DEFAULT '',
    event_type          TEXT NOT NULL,
    raw_payload_hash    TEXT NOT NULL,
    start_ms            INTEGER NOT NULL,
    end_ms              INTEGER NOT NULL,
    confidence          REAL NOT NULL DEFAULT 1.0,
    snapshot_path       TEXT NOT NULL DEFAULT '',
    snapshot_sha256     TEXT NOT NULL DEFAULT '',
    evidence_pack_id    TEXT NOT NULL DEFAULT '',
    ack_status          TEXT NOT NULL DEFAULT 'pending',
    created_at          INTEGER NOT NULL,
    UNIQUE(source_protocol, channel_id, source_event_id, start_ms)
);
CREATE INDEX IF NOT EXISTS idx_events_v2_channel_time ON events_v2(channel_id, start_ms, end_ms);
CREATE INDEX IF NOT EXISTS idx_events_v2_type ON events_v2(event_type);

CREATE TABLE IF NOT EXISTS evidence_packs (
    pack_id           TEXT PRIMARY KEY,
    event_id          INTEGER NOT NULL REFERENCES events_v2(id) ON DELETE RESTRICT,
    channel_id        INTEGER NOT NULL REFERENCES channels(id) ON DELETE RESTRICT,
    window_start_ms   INTEGER NOT NULL,
    window_end_ms     INTEGER NOT NULL,
    keyframe_sha256   TEXT NOT NULL DEFAULT '',
    clip_sha256       TEXT NOT NULL DEFAULT '',
    facts_json        TEXT NOT NULL DEFAULT '[]',
    provenance_json   TEXT NOT NULL DEFAULT '{}',
    chain_hash        TEXT NOT NULL DEFAULT '',
    created_at        INTEGER NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_events_v2_evidence_immutable BEFORE UPDATE ON events_v2
WHEN OLD.raw_payload_hash != NEW.raw_payload_hash
  OR OLD.event_type != NEW.event_type
  OR OLD.start_ms != NEW.start_ms
  OR OLD.channel_id != NEW.channel_id
BEGIN SELECT RAISE(ABORT, 'events_v2 evidence fields are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_events_v2_no_delete BEFORE DELETE ON events_v2
BEGIN SELECT RAISE(ABORT, 'events_v2 is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_evidence_packs_no_update BEFORE UPDATE ON evidence_packs
BEGIN SELECT RAISE(ABORT, 'evidence_packs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_evidence_packs_no_delete BEFORE DELETE ON evidence_packs
BEGIN SELECT RAISE(ABORT, 'evidence_packs is append-only'); END;
-- ============================================================================
