# AI-NVR MVP

在传统 NVR（录像/预览/回放/告警/权限）基础上，通过受控 AI Agent 用一句话安全操作设备。

## 设计基线（唯一真源，位于 `../docs/`）
- `MVP-00-落地实施路线图.md` — 总纲与阶段门禁
- `MVP-01-范围与验收.md` — 19 条 Must 需求（FR-01~19）、M1~M8、E-01~E-14
- `MVP-01B-交互与页面规格.md` — 信息架构、6 类对话卡片、12 态矩阵、设计令牌
- `MVP-02-架构与接口.md` — 技术栈、三进程解耦、Tool Gateway、接口契约
- `MVP-03-数据模型与建表.md` + `sql/database.sql` — 15 表、审计哈希链、可执行建表 SQL

## 架构铁律
1. **录像零丢帧（M3）**：`media_daemon` 独立进程最高优先级，FFmpeg 主码流 copy 转封装不重编码；AI 崩溃/超时不影响录像与预览。
2. **纵深防御（M2/M8）**：`Tool Gateway` 落在 `nvr_api`（主链路侧），AI 进程不直连 DB/设备/媒体目录；11 白名单工具强类型校验；风险等级静态配置、LLM 不可自降；审计 HMAC 哈希链只追加（M5）。
3. **依赖可绕过（P3）**：意图解析默认规则模板+槽位解析，`LLMAdapter` 可插拔。

## 三进程
| 进程 | 端口 | 职责 |
|------|------|------|
| `media_daemon` | 8001 | 录像主链路、ONVIF/RTSP、HTTP-FLV、回放、事件采集 |
| `nvr_api` | 8000 | 传统 REST + Tool Gateway（最终裁决）+ Agent 端点 + 高危 GUI 入口 |
| `ai_agent` | 8002 | 注入隔离、规则解析、消歧、护栏路由、工具客户端 |

`shared/` 为三进程共享的唯一真源（常量、错误码、契约模型、TOOL_REGISTRY、SQLite 工厂、HMAC 工具）。

## 通用 AI 问答（需先配置大模型）
配置 `NVR_LLM_PROVIDER` 后，AI 助手除执行受控指令外，还支持**只读对话问答**：如「存储还能录多久？」「录像丢帧怎么排查？」「怎么看回放？」，会结合经 Tool Gateway 获取的实时通道/设备/存储状态作答，并支持多轮追问。问答仅提供信息与指引（`data.answer`，`actions` 恒为空），不执行任何操作；注入检测与受控指令链路优先。详见 `docs/06_development/LLM接入说明.md` §6。

## 操作结果摘要与查询一句话结论（`data.result_summary` / `data.query_summary`）
每次受控操作执行完，响应除回执明细外还带一段 1~2 句的人话摘要（如「已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。」），显示在回执卡顶部；只读查询（如「现在有几路离线？」）则在表格卡顶部给出一句结论（如「共 2 路通道：1 路在线，1 路离线（「西门」）。」）。两者为**独立字段**、互不混用：

- **明细是唯一事实源**：摘要只复述受控回执，查询结论只复述只读查询结果，都不判成败、不产生动作、不改回执/查询结果/审计；以明细为准。
- **两段式**：`/api/agent/chat`（及 confirm/undo）同步返回确定性模板（`mode=template`，`status=pending`）；前端随后调 `POST /api/agent/result-summary`（操作）或 `POST /api/agent/query-summary`（查询），请求体均为 `{session_id, request_id}`，由模型改写为更自然的话（`mode=llm, status=final`）并原位替换。模型超时（默认 2.5s）/不可用/输出与明细矛盾时静默保留模板。
- **事实包白名单 + 防幻觉校验**：模型只看脱敏后的事实包（操作：中文工具短语、通道展示名、失败原文；查询：计数/在线离线/容量/时段）；输出分别过 `shared/summary_guard.py` 与 `shared/query_guard.py`（禁工具名/字段名/JSON/Markdown、禁声称执行操作、数字必须来自事实、长度 ≤160 等），否则拒收；纯规则（`NVR_LLM_PROVIDER=none`）下只给模板。
- **进入多轮上下文**：摘要与查询结论随对话落库，后续问答（`[conversation_history]`）可引用，用于回答「刚才那个操作能撤销吗？」「刚才查到几路离线？」这类追问；不影响受控指令解析。
- 配置：`NVR_SUMMARY_ENABLED` / `NVR_SUMMARY_LLM` / `NVR_SUMMARY_TIMEOUT_SEC` / `NVR_SUMMARY_MAX_TOKENS` / `NVR_SUMMARY_MAX_CHARS`（见 `.env.example`）；关闭后不产生摘要与结论，界面照常显示明细。详见 `docs/06_development/LLM接入说明.md` §7、§8。

## 写侧加固与读侧洞察（本轮新增）

**写侧（安全与可治理）**
- **确认卡影响差异（diff）**：中风险操作触发确认卡时，`confirm_card.impact_diff` 给出按通道的字段级「变更前 → 变更后」（策略/星期/时段/天数、事件规则），只读当前快照、不写库不写审计；批量确认卡把多个目标合并展示（`entity` 唯一或 `mixed`）。前端 `MediumRiskConfirmCard.vue` 逐条展示前后值。
- **撤销候选列表**：`GET /api/agent/undo/candidates` 返回本人仍有效（未过期/未撤销）的快照候选（`action_label`、`channel_labels`、时间）；`ExecutionReceiptCard.vue` 支持「选择其他操作撤销」。确认执行后的轮次会回写为终态消息，进入多轮上下文（可追问「刚才那个操作能撤销吗？」）。
- **审计根外锚**：`POST /api/audit/anchor`（仅 admin）把链尾哈希追加写入独立只追加文件 `data/audit_anchors/anchors.jsonl`，可选同时 POST 到 `NVR_AUDIT_ANCHOR_URL`（Bearer `NVR_AUDIT_ANCHOR_TOKEN`）；每次锚定写一条 `audit.anchor` 审计。`GET /api/audit/anchors` 返回锚点列表与校验结果（`valid/chain_valid/chain_verified_count/anchor_count/latest/external_configured`）。配置见 `.env.example` 的 `NVR_AUDIT_ANCHOR_DIR/URL/TOKEN`。
- **审计导出（带水印与留痕）**：`POST /api/audit/export`（admin 或 `CAP_EXPORT`）需在请求体 `confirm_text` 填「导出」；服务端生成含 BOM 的 CSV，附「导出人/导出时间/锚点ID」水印列（防公式注入），响应含 `sha256/rows/truncated`；同时写一条 `audit.export` 审计，导出动作本身可追溯。前端 `AuditPage.vue` 提供「锚定审计链」与导出确认输入框；列表支持 `risk_level`、`result` 过滤。
- **参数校验修正**：`RecordPolicy.time_ranges` / `EventRule.time_ranges` 由 `list[dict[str,int]]` 修正为 `list[dict[str,str]]`，新增 `HH:MM` 与 `start < end` 校验（此前时段规则会误报 `INVALID_PARAM`）。注入特征加固（零宽字符/空白变体、角色越狱、密码改写句式），并新增对抗语料测试。

**读侧（洞察）**
- `GET /api/insights/daily?date=YYYY-MM-DD`：每日事实摘要（默认昨天，本地时区整天）：通道在线/离线、事件计数与分类、未处理数、存储状态，并给出确定性中文模板（`mode=template`、`grounded=true`），沿用模型改写链路。
- `GET /api/insights/alerts?start&end&window_min`：同通道同类型相邻事件按时间窗合并（`window_min` 1~120，默认 5），返回 `total_events/group_count/merged_events/noise_reduction/groups`；受 `CAP_PLAYBACK` 授权范围约束，跨度上限 30 天。

**只读 MCP 工具面**
- `POST /mcp`（JSON-RPC 2.0 over HTTP，需与 `/api/*` 相同的登录认证与限流）：支持 `initialize / notifications/*(202) / ping / tools/list / tools/call`；只暴露 5 个只读工具 `channel.list / device.status / storage.status / event.query / record.query`。每次调用仍经 `Tool Gateway` 重算 RBAC 与强校验，并写 `mcp.<tool>` 审计；写工具/高危工具一律 `-32601` 不可调用。便于外部 Agent/IDE 以 MCP 协议安全接入读侧能力。

**模型用量与时延指标**
- `GET /api/metrics/ai`（admin 或 `CAP_CONFIG`）聚合 `ai_agent` 的 `llm` 段：各链路 `calls/ok/failed/rejected/timeout`、`usage`（prompt/completion/total tokens）与 `latency_p95_ms`；AI 进程不可达时返回 `available=false` 降级。
- 摘要/查询结论在模型不可用时返回 `status="unavailable"`，前端卡片显示「AI 改写未完成，已保留系统结论」。

**工程化脚本与部署**
- `scripts/probe_onvif.py`：`discover`（ONVIF 探测）/ `check --host --http-port --rtsp-port --path --username --password [--ffprobe]`，输出脱敏 RTSP URL 与结构化 JSON（exit 0/2/3），便于接入前预检。
- `scripts/load_test.py`：纯标准库压测（`--base-url --username --password --concurrency --duration --max-error-rate --interval-report --include-agent`），输出 p50/p95/p99、状态码分布与分组错误率；成功口径与阈值判定见下节「压测口径（`scripts/load_test.py`）」。
- `scripts/restore.sh <backup.db> [--target <db>] [--force]`：校验 `PRAGMA integrity_check`、目标存在需 `--force`、先做 `*.pre-restore.TS` 安全副本、清理 `-wal/-shm` 后恢复。
- `deploy/systemd/ai-nvr-{media,api,ai}.service` + `ai-nvr.target`：三进程独立单元（media `Nice=-5/CPUWeight=300`；ai `InaccessiblePaths=/var/lib/ai-nvr /etc/ai-nvr`、`Nice=10`、`CPUQuota=150%`、`OOMScoreAdjust=500`）；`sudo bash deploy/install-systemd.sh` 创建 `ai-nvr` 系统用户与目录、`/etc/ai-nvr/ai-nvr.env` 模板与随机 `audit_hmac.key`，并复制单元文件（需 Linux/systemd 主机）。

### 压测口径（`scripts/load_test.py`）

- **成功 = 2xx**：4xx、5xx 与网络异常（连接/超时，状态码记 `0`）一律计入 `failed`，`error_rate = failed / total` 为真实口径；报告输出 `status_distribution` 与各端点 `status_distribution`、p50/p95/p99。
- **限流路径单独统计**：`/api/agent/*`、`/api/high-risk/*`、`/mcp` 归入 `rate_limited_paths`，明确标注 `30/min/user（NVR_AGENT_RATE_LIMIT）`；其 403 属于预期限流（记入 `expected_403`），不计入常规压测失败，限流阈值也不会因压测提高或取消。`--include-agent` 时命令行与 JSON 报告均输出该标注及 `limit` / `note` 字段。
- **阈值与退出码**：`--max-error-rate`（默认 `0.01`）只判定 `load_paths.error_rate`；但任何 5xx（`server_errors`）一律 `exit 1`，不会被限流分组掩盖。
- **合法请求窗**：`/api/events` 使用动态最近 24h 毫秒时间窗（跨度远小于 30 天上限），避免必然 400 的非法时间跨度污染错误率。
- 可直接执行的示例（口令用占位符，勿写真实口令）：

```bash
PYTHONPATH=backend python scripts/load_test.py --base-url http://127.0.0.1:8000 --username admin --password '<password>' --concurrency 4 --duration 6 --include-agent
```

## 读侧运营扩展、规则治理与前端入口（第二轮）

数据库在 `sql/database.sql` §7.7 追加 7 张幂等表：`incidents`、`rule_versions`、`rule_shadow_runs`、`daily_digests`、`investigation_cases`、`skill_packs`（含 `perimeter` / `fire_lane` / `duty_absence` 三个种子技能包）、`scenario_memory`；`python -c "from shared.db import init_db; init_db('backend/nvr.db')"` 幂等升级。

**语义检索与智能片段导出**
- `GET /api/search?q=...&start&end&channel_ids&kinds&limit`：混合检索事件 + 录像片段。无需 embedding：自然语言时间表达（昨天/今天/前天/最近 N 分钟|小时|天|周/本周/上周）+ 事件类型同义词（如「翻越/人员」→ 移动侦测）+ CJK 二元组/ASCII 关键词 + 字段加权与轻微新近度；事件类型下推 SQL；`channel_ids` 越权返回 403；录像片段仅覆盖最近 7 天（`media_daemon` 不可达时静默跳过）。返回 `parsed/time_range/counts/items/summary_text`。
- `POST /api/records/smart-export`（需 `CAP_EXPORT` + 通道级 `can_export`）：把命中事件按 `pre_sec/post_sec` 扩为区间并合并重叠或间隔 ≤ `merge_gap_sec` 的片段，输出短时效签名下载链接（`download=1`，`expires_at`）；跨度 ≤ 7 天、最多 100 段；写 `record.smart_export` 审计。

**告警复核建议与每日摘要润色/推送**
- `POST /api/insights/alerts/advice`：在时间窗聚合基础上附每类事件复核建议（高频/高严重级文案），再由可选 LLM 润色整段建议（确定性模板为事实层，输出过 `shared/insights_guard.py` 校验，失败静默回退）；`GET /api/insights/alerts` 同时返回 `advice`。
- `POST /api/insights/daily/polish`（`CAP_CONFIG`）：润色当日摘要并归档到 `daily_digests`；`POST /api/insights/daily/push`（仅 admin）：生成/沿用归档并推送到 `NVR_DIGEST_WEBHOOK_URL`（未配置返回 `push_status=skipped`），写 `insight.digest.push` 审计；`GET /api/insights/daily/history?limit=14` 查看归档与推送结果。
- 定时推送：`NVR_DIGEST_ENABLED=1` 开启进程内调度线程（每 20s 检查），按 `NVR_DIGEST_CRON`（默认 `07:30` 本地时间）为「昨天」生成并推送；已成功推送的日期当天不重复。默认关闭，不配置不影响手动调用。

**事件卡（Incident）**
- `POST /api/incidents/refresh`：按 `window_min` 从事件表幂等派生/更新事件卡（fingerprint = `channel:type:first_ts//window`），置信度 = 严重级别基线（0.5/0.65/0.8）+ 次数加成 + 持续时间加成（上限 0.99）；同卡互补事件；写 `incident.refresh` 审计。
- `GET /api/incidents`、`GET /api/incidents/{id}`（含 `evidence_detail`：关联事件、录像片段与置信度理由）、`POST /api/incidents/{id}/feedback`（`confirm`/`reject` + 可选备注；回写关联 `events.ack_status`，已处理卡片不可重复反馈；写 `incident.feedback` 审计）。列表受通道数据范围约束。

**只读调查 Agent**
- `POST /api/agent/investigate {question, start?, end?, channel_ids?}`：复用自然语言解析规划时间范围与通道，按步骤调用只读工具（`device.status` → 可选 `storage.status` → `event.query` → 可选 `record.query`，全部经 Tool Gateway RBAC/审计，非只读工具拒绝），产出带 `steps/findings/evidence/conclusion` 的 Case 落 `investigation_cases`；`GET /api/agent/cases`（本人，admin 全部）、`GET /api/agent/cases/{case_no}`、`POST /api/agent/cases/{case_no}/status`（`confirm`/`close`）。
- `POST /api/agent/high-risk/simulate {tool, params}`（仅 admin）：对 5 个高危工具做只读影响模拟，返回 `simulated=true/executable=false` 与影响清单，**不生成 dry-run_token**、不提供执行能力；写 `high_risk.simulate` 审计（敏感参数过滤）。

**规则版本、影子回放与回滚**
- 每次规则写入（对话工具、GUI PUT、撤销恢复、回滚）自动在 `rule_versions` 追加版本（`source=ai/manual/gui/undo/rollback/baseline`）；
- `GET /api/rules/{kind}/{channel_id}/versions`（`kind` ∈ `event_rule` / `record_plan`；首次访问以当前规则留基线）、`POST /api/rules/{kind}/{channel_id}/shadow`（候选规则 vs 当前规则在历史事件上的只读命中对比，输出 `current_triggered/would_trigger/delta_triggered/delta_suppressed/details`，跨度 ≤ 30 天；候选可直接粘贴版本快照）、`GET .../shadow-runs`、`POST .../rollback`（`confirm_text` 必须为「回滚」，恢复后生成新版本并 best-effort 下发媒体服务，返回 `effective_sync`；写 `rule.rollback` 审计，risk=medium）。

**技能包与场景记忆**
- `GET /api/skills`、`POST /api/skills/{skill_id}/run`：执行种子技能包（`perimeter` 周界 / `fire_lane` 消防通道 / `duty_absence` 值班离岗）的只读巡检步骤，返回 `checks[{title,tool,status,detail}]` 与 `summary_text`（`ok/warn/fail`）。
- `GET /api/skills/memory?scene=`、`POST /api/skills/memory`：人工场景备注（1~200 字）与事件卡反馈统计（`confirmed/rejected/open/closed/false_positive_rate`）。

**前端入口**
- `frontend/src/pages/InsightsPage.vue`（导航「智能洞察」，路由 `/insights`，`src/api/insights.ts` 封装）分 7 个标签页：语义检索（含片段导出）、每日摘要（润色/推送/归档历史）、告警复核、事件卡（刷新/详情抽屉/确认驳回）、调查 Agent（提问/Case 列表与状态）、技能包与场景记忆、规则回放（版本/影子对比/回滚）。

**验证**：全量后端 `pytest -q tests` → **280 passed**；前端 `npm run build` Exit 0；三进程 `scripts/e2e_smoke.py` → **32 passed, 0 failed**；重启 dev 三进程后实测新端点（`/api/search`、`/api/records/smart-export`、`/api/insights/alerts/advice`、`/api/insights/daily/{polish,push,history}`、`/api/incidents*`、`/api/agent/investigate`、`/api/agent/cases`、`/api/rules/*`、`/api/skills*`、`/api/agent/high-risk/simulate`）全部返回 `code=OK`。

## 快速启动（dev）
```bash
python -m pip install -r backend/requirements.txt
cp .env.example .env          # 首次启动由 bootstrap 写入管理员 argon2id，首登强制改密
bash scripts/start-dev.sh     # 建库 + 启动三进程
```
- 前端（方式一，推荐）：`cd frontend && npm run build` 后直接访问 **http://127.0.0.1:8000/**（`nvr_api` 同源托管 `frontend/dist`，SPA 路由自动回退，无需 Node 常驻）
- 前端（方式二，开发热更新）：`cd frontend && npm install && npm run dev` → http://127.0.0.1:5173/（Vite 代理 /api → 8000）
- 停止后端：`bash scripts/stop-dev.sh`（Windows 按端口结束进程树）
- 自测：`PYTHONPATH=backend pytest -q tests/`
- kill AI 验证录像零中断：`bash scripts/kill-ai-test.sh <media_pid> <ai_pid>`
- 备份 / 恢复：`bash scripts/backup.sh`、`bash scripts/restore.sh <backup.db> [--target <db>] [--force]`
- 压测：`python scripts/load_test.py --base-url http://127.0.0.1:8000 --username admin --password '<pw>' --duration 10 --concurrency 8`
- 摄像头接入预检：`python scripts/probe_onvif.py check --host <ip> --rtsp-port 554 --path Streaming/Channels/101 --username <u> --password <p>`
- 端到端冒烟（需三进程在运行）：`PYTHONPATH=backend python scripts/e2e_smoke.py`

### 安全部署边界（生产必读）

- **内部端口不得外露**：`8001`（`media_daemon`）与 `8002`（`ai_agent`）仅供本机 `127.0.0.1` 内部调用（`scripts/start-dev.sh` 与 `deploy/systemd/*.service` 均按此绑定），禁止公网监听、端口映射或经反向代理外放；对外只暴露 `8000`（`nvr_api`），媒体能力经 Tool Gateway 与签名链接受控访问。
- **服务令牌必填**：生产部署必须显式设置 `NVR_GATEWAY_SERVICE_TOKEN`（`nvr_api ↔ ai_agent / media_daemon` 内部服务令牌，须与 JWT 密钥不同）；非 dev/test 环境缺失时 `nvr_api` 启动期 fail-fast（`RuntimeError`），不再回落 `.jwt_secret`。
- **媒体签名密钥与严格模式**：配置 `NVR_MEDIA_SIGN_KEY`（独立于 JWT 密钥的高熵随机值，三进程取值必须一致）与 `NVR_MEDIA_SIGN_STRICT=1`（签名/服务令牌校验失败即返回 401/403；未设置时 dev/test 默认关闭、其它环境默认开启）；可选用 `NVR_CORS_ORIGINS` 收紧浏览器来源。键名与说明见 `.env.example` 的「媒体面鉴权 / 服务令牌」段。
- **开源前检查**：确认 `.gitignore` 已覆盖 `backend/.jwt_secret`（以及 `.env`、`*.key`），避免本地随机生成的 JWT 密钥随仓库发布。
- **严格模式下的运维演练**：`NVR_ENV=prod` / `NVR_MEDIA_SIGN_STRICT=1` 时，运维脚本（如 `scripts/check_media_lock_robustness.py`、`start-dev.sh`、`stop-dev.sh --dry-run`）需先 `export` 与三进程**同一个** `NVR_GATEWAY_SERVICE_TOKEN`，否则演练会表现为 401 鉴权失败，容易被误判为锁鲁棒性或停止脚本故障。
- **密钥与令牌轮换**：轮换 `/var/lib/ai-nvr/.jwt_secret` 会作废全部已签发 JWT（预期行为），须配合会话清理与重新登录；轮换 `NVR_GATEWAY_SERVICE_TOKEN` 需更新 `/etc/ai-nvr/ai-nvr.env` 后**同步重启** media / api / ai 三份 unit，否则各进程令牌不一致会导致工具调用鉴权失败。`NVR_MEDIA_SIGN_KEY` 同理需三进程取值一致。

## 大模型接入（可选，默认纯规则解析）

`ai_agent` 支持任意 **OpenAI 兼容** `/v1/chat/completions` 端点；在 `project/.env`（由 `start-dev.sh` 自动加载，已被 `.gitignore` 忽略）或 shell 中配置：

```ini
# 任选其一：deepseek / dashscope / openai / ollama / openai_compat / auto（不填或 none = 纯规则解析）
NVR_LLM_PROVIDER=dashscope
NVR_LLM_MODEL=deepseek-v4.1-flash-1214   # 不填用 provider 预设：deepseek-chat / qwen-plus / gpt-4o-mini / qwen2.5:7b
# API Key 不写进 .env：读取对应环境变量 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY / OPENAI_API_KEY，
# 或统一用 NVR_LLM_API_KEY 指定；自建端点（openai_compat）可配 NVR_LLM_BASE_URL 且 Key 可空
NVR_LLM_TIMEOUT_SEC=20
NVR_LLM_MAX_TOKENS=1500
NVR_AI_CHAT_TIMEOUT=25
```

- 设置后重启 `ai_agent`（或 `bash scripts/start-dev.sh`），`curl http://127.0.0.1:8002/healthz` 可见 `llm_enabled/llm_provider/llm_model` 与调用统计；
- 自检（真实调用大模型，逐条打印解析动作与耗时）：`PYTHONPATH=backend python scripts/check_llm_integration.py`；
- 降级：模型超时/报错/输出非法时自动回退规则解析，解析依据标注「LLM 不可用已降级规则解析」；模型只产出结构化意图，风险等级/权限/执行仍由护栏与 Tool Gateway 最终裁决；
- 关闭：`NVR_LLM_PROVIDER=none`。

## 默认假设（可推翻，见 MVP-00 §6 与 MVP-01 §5）
P1 本地边缘离线/≤8 路/入门 CPU；P2 ONVIF Profile S + RTSP；P3 规则模板+槽位解析（可插拔大模型）；P4 文字确认「确认执行」+ 管理员 + dry-run；A3 人脸/车牌比对默认关闭。

> 所有性能/容量/时限数值均为目标或估算，非实测数据。生产部署请结合合规与法务要求确认。
