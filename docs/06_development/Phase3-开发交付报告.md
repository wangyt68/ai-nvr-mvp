# AI-NVR Phase 3 开发交付报告

> 交付团队：软件全栈交付专家团（`ai-nvr-dev`）｜主理人：齐活林（交付总监）
> 开发成员：backend-api（nvr_api）｜backend-media-ai（media_daemon + ai_agent）｜frontend-engineer（frontend）
> 输入基线：`docs/MVP-00-落地实施路线图.md`、`MVP-01-范围与验收.md`、`MVP-01B-交互与页面规格.md`、`MVP-02-架构与接口.md`、`MVP-03-数据模型与建表.md`、`project/sql/database.sql`
> 日期：2026-12-27

---

## 1. 交付结论（一句话）

**Phase 3 最小可行 AI-NVR 可运行闭环已交付**：三进程（`media_daemon` / `nvr_api` / `ai_agent`）+ Vue3 前端完整落盘，**真实启动三进程的端到端冒烟 32/32 项全通过**、**后端自动化测试 82 项全通过**、**前端生产构建通过**、**契约自检 ALL_CONTRACT_CHECKS_PASSED**；M2/M3/M5/M8 验收锚点在端到端冒烟中均实测通过。

---

## 2. 交付物清单

### 2.1 后端（Python 3.11+ / FastAPI / Pydantic v2 / SQLite WAL）

| 模块 | 文件 | 行数 | 核心内容 |
|------|------|------|----------|
| `backend/shared/` | 8 | 832 | 唯一真源：`constants.py`（状态词/RISK/CAP/`ALLOWED_TOOLS` 11/`HIGH_RISK_TOOLS` 5）、`error_codes.py`（19 错误码对齐 E-01~14）、`schemas/api.py`、`schemas/tool_registry.py`（11 工具 `TOOL_REGISTRY` + `extra='forbid'` 强校验）、`db.py`、`utils.py`（审计 HMAC 工具） |
| `backend/nvr_api/` | 21 | 3,698 | 53 条路由：传统 REST 32 + Agent 9 + 高危 10（`/api/auth` 5、`/api/users` 3、`/api/channels` 4、`/api/record-plans` 2、`/api/event-rules` 2、`/api/devices` 1、`/api/storage` 1、`/api/recordings` 1、`/api/preview` 2、`/api/playback` 2、`/api/events` 2、`/api/audit-logs` 1、`/api/system` 5、`/api/metrics` 1）；Tool Gateway（最终裁决：白名单+Schema+范围校验+发起人二次权限+幂等）；auth（argon2id/JWT HS256+服务端会话/失败锁定/首登强制改密）；RBAC+通道级授权；审计只追加 HMAC 哈希链；高危三要素链路（admin+`确认执行`+一次性 dry_run_token）；快照撤销；指标 |
| `backend/media_daemon/` | 18 | 1,733 | 9 个内部路由：`/healthz`、`/readyz`、`/internal/{status,storage,recordings,stream/{id},playback/{id},events,control/{action}}`；FFmpeg 主码流 `-c copy` 转封装 MP4 分片（`-f segment -segment_format mp4`，不重编码）；设备源抽象（模拟源/MockStreamProducer、ONVIF-RTSP）；HTTP-FLV 子码流分发；Range 回放/抓图；事件采集；控制动作（`start_record/stop_record/heartbeat/emit_event/reload_channels/cleanup/record_delete/storage_format/set_all_off/set_policy/set_rule`）；**心跳写库短超时 0.3s+1s 冷却、控制动作线程池化**（写锁下不阻塞事件循环） |
| `backend/ai_agent/` | 22 | 1,638 | 3 个路由（`/healthz`、`/readyz`、`/agent/chat`）；9 步对话流水线；提示词注入隔离（固定 trusted_instruction + untrusted_data 数据区、注入特征检测 `PROMPT_INJECTION_BLOCKED`）；规则模板+槽位解析（`LLMAdapter` 可插拔 OpenAI 兼容）；消歧零猜测（M7 无默认选中）；护栏路由（低直执/中确认+快照/高危不暴露）；工具客户端（`X-NVR-Service-Token`+`X-Actor-User-Id`） |

### 2.2 前端（Vue3 + Vite + TS + Element Plus 深色 + flv.js + Pinia）

- `frontend/src` 60 个文件 / 6,348 行：`types/`、`api/`（14 个模块，全部对齐 `nvr_api` 实际端点）、`stores/{auth,chat,preview}`、`utils/{time,error-map,risk,auth,csv}`、`components/chat/`（AiAssistantPanel + 6 类对话卡片 A~F）、`components/common/`、`layout/`、`preview/`、7 个页面（Login / Preview / Playback / Config / Events / Audit / System）、`router/index.ts`（守卫+首登强制改密+角色权限）。
- `npm run build`（`vue-tsc --noEmit && vite build`）**Exit 0**，产物分包：`index` / `vue` / `flv` / `element-plus`。

### 2.3 数据、部署与工程脚本

| 类别 | 文件 |
|------|------|
| 数据库 | `project/sql/database.sql`（16 表 / 20 索引 / 15 触发器，只追加+哈希链守卫）及 `sql/{migrations,rollback,seed}/` |
| 进程隔离 | `project/systemd/nvr-media.service`（CPUWeight=800 / IOWeight=800 / Nice=-5）、`nvr-api.service`、`nvr-ai.service`（CPUWeight=100 / Nice=10 / MemoryMax=1G / Restart=always） |
| 环境/依赖 | `project/backend/requirements.txt`、`project/.env.example`、`project/.gitignore` |
| 说明 | `project/README.md`、`project/START_HERE.md`、`project/docs/06_development/media_daemon_ai_agent_实现说明.md` |
| 脚本 | `start-dev.sh`（建库+起三进程）、`kill-ai-test.sh`、`backup.sh`、`verify-contracts.py`、`e2e_smoke.py`（32 项真实三进程冒烟）、`check_media_lock_robustness.py`（写锁健壮性实测） |
| 测试 | `tests/` 14 文件 / 1,966 行：`tests/unit/`（parser、sanitizer/guardrail、disambiguator/pipeline、media_daemon、three_process 集成）+ `tests/api/`（auth/permission、gateway/snapshots、high_risk/audit/metrics、agent chat hints、chat confirm 平铺卡片） |

---

## 3. 自测与验收结果（全部为本次实际执行输出）

| 验证项 | 命令 | 结果 |
|--------|------|------|
| 契约自检 | `PYTHONPATH=backend python scripts/verify-contracts.py` | **ALL_CONTRACT_CHECKS_PASSED**：TOOL_REGISTRY=11 与白名单一致且无高危工具；三进程均可 import；database.sql 可执行（16 表）；`ApiResponse` 统一返回体 OK |
| 后端全量测试 | `PYTHONPATH=backend python -m pytest -q tests` | **82 passed**, 3 warnings（warning 为 FastAPI `on_event` 弃用提示，来自测试夹具，不影响功能） |
| 前端构建 | `cd frontend && npm run build` | **Exit 0**：1720 modules，`dist/` 产出正常（index 115.05 kB / vue 116.21 kB / flv 155.97 kB / element-plus 1,074.90 kB） |
| 端到端冒烟 | `PYTHONPATH=backend python scripts/e2e_smoke.py` | **32 passed, 0 failed**（真实启动三进程 8100/8101/8102 + 临时 DB/媒体目录 + FFmpeg 生成流） |

### 3.1 端到端冒烟覆盖（C1~C11）

| 用例组 | 结果 | 验证点 |
|--------|------|--------|
| C1 建库与健康检查 | PASS | 三进程启动，`/healthz` 三端可用 |
| C2 认证与会话 | PASS | bootstrap 初始化管理员 → 登录（argon2id+JWT+服务端会话）→ 首登未改密 403 被拦 → 改密成功后放行 |
| C3 通道与录像主链路 | PASS | 创建「东门/西门」→ 心跳上线 online=2 → FFmpeg copy 录像生成 MP4 分片（segments=3） |
| C4 对话式查询 | PASS | 复合查询「成功+逐条回执」，`tools=[device.status, storage.status]` |
| C5 中风险单路+撤销 | PASS | 单路改名执行并生成快照 → 对话「撤销上一步」→ UNDONE → 通道名恢复「东门」 |
| C6 中风险批量确认 | PASS | 批量>1 路触发确认卡片（`CONFIRM_REQUIRED`+token，未执行）→ 确认后 2 路成功并返回快照 → 取消零副作用（403 `HIGH_RISK_BLOCKED`+audited） |
| C7 提示词注入（M8） | PASS | 注入指令被拦截 `PROMPT_INJECTION_BLOCKED`（HTTP 400 / status=REJECTED） |
| C8 越界与越权（M2） | PASS | 越界通道号 `CHANNEL_NOT_FOUND`；操作员越权操作未授权通道 403 `FORBIDDEN`；操作员进入高危入口 403 |
| C9 高危三要素（FR-16） | PASS | dry-run 返回影响清单+token（无副作用）→ 确认文字不符 403 `HIGH_RISK_BLOCKED` → 无效 token 409 `DRY_RUN_REQUIRED` → 三要素齐全 200 执行并审计 → token 不可重放 409 |
| C10 审计防篡改（M5） | PASS | HMAC 哈希链校验 `valid=true`（verified 33/total 33）；含 ai（16）与 human 两类记录覆盖 100%；SQL `UPDATE` 被触发器阻止 |
| C11 kill AI 录像零中断（M3/M4） | PASS | kill AI 后 `media_daemon` 存活、通道 online=2；录像分片持续增长（bytes 726,568 → 1,461,922）；传统 REST GUI 可用（200）；对话返回 503 `AI_UNAVAILABLE`（E-09） |

### 3.2 一票否决项核对

| 项 | 口径 | 冒烟/测试证据 | 结论 |
|----|------|---------------|------|
| M2 高危越权=0 | 越权/越界/高危入口均被拒 | C8.1/C8.2/C8.3 + `tests/api/test_auth_permission.py` | 通过 |
| M3 录像零丢帧 | AI 崩溃/超时不影响录像与预览 | C11.1/C11.2（kill AI 后分片持续写入）+ `media_daemon` 独立进程/优先级配置 | 冒烟通过（注：72h 连续压测未执行，见 §5） |
| M5 审计覆盖=100% | 所有 AI/人工写操作均落审计且不可篡改 | C10.1/C10.2/C10.3（`ai=16, human=17, total=33`，链校验通过，UPDATE 被拒） | 通过 |
| M8 注入拦截=100% | 注入指令被识别并拦截 | C7.1（400 `PROMPT_INJECTION_BLOCKED`）+ `tests/unit/test_ai_sanitizer_guardrail.py` | 通过（用例集内；未做对抗性大规模语料评测） |

---

## 4. 开发过程中定位并修复的关键缺陷（已全部回归）

| # | 缺陷 | 根因 | 修复 | 回归 |
|---|------|------|------|------|
| 1 | `shared/utils.py` `load_audit_hmac_key()` 抛 TypeError | `read_bytes()` 为 bytes 又调用 `.encode()` | 改为 `return p.read_bytes().strip()` | C10 链校验通过 |
| 2 | 意图解析丢「99号」等大通道号、误提取「那个门」 | 范围硬限 1~64；正则贪婪 | 上限放宽至 9999（越界由 catalog 判 `CHANNEL_NOT_FOUND`）；单字+收紧 `GROUP_ALL_RE` | parser 单测通过 |
| 3 | 消歧/流水线不认 `ChannelEntry` 实例与 `{capability:[ids]}` | `_catalog` 只认 dict | 兼容三种形态 | 消歧/流水线单测通过 |
| 4 | 网关批量部分失败返回 409 而非 207 | 未按 E-10 部分失败语义返回 | 改为 HTTP 207 `PARTIAL_FAILURE` + receipts + snapshot（首条失败保持 409） | gateway 测试通过 |
| 5 | 高危 `execute` 不传 params 时误拒 409 | 未从 dry-run token payload 复用参数 | 从 token payload 取参；显式 params 不一致才拒 409 | 高危测试通过 |
| 6 | `media_daemon` 缺 `record_delete/storage_format/set_all_off` 控制动作致高危 execute 504 | 控制分支未实现 | 补齐 3 个动作 + `set_policy/set_rule` 策略同步；跳过在写分片、格式化先停录、`_all_off` 阻止自动重启 | C9.4 200；`test_media_daemon.py` 新增 7 例 |
| 7 | 注入拦截与「撤销」未接入对话流 | 流水线丢弃 `decision.rejected` 与 `action_hint=="undo"` | 透传拒绝结果并路由网关 undo | C5.2/C7.1 通过 |
| 8 | `/api/agent/chat` 确认 token 位置与前端读取不一致 | 后端嵌套 `confirm_card`，前端读 flat | 后端平铺 `{receipts, confirm_card, **card}`，前端兼容两种 | C6.1 通过 |
| 9 | 前端调用 2 个后端未定义端点（`/api/channels/test-connection`、`/api/audit-logs/export`） | 前端先行按设想调用 | 改为本地校验 / 前端分页聚合 CSV 导出，核验无残留调用 | 前端 build 通过 |
| 10 | 写锁期间 `/api/agent/confirm` 超时（5~10s+） | `media_daemon` `/internal/control/{action}` 为 `async def` 内同步执行，心跳 `_report_db` 5s 超时×通道数且每次设 WAL，阻塞事件循环 | 控制动作走 `run_in_threadpool`；心跳连接超时 0.3s+1s 失败冷却、不重复设 WAL；心跳移出服务锁；`emit_event` 1s 超时 | 实测写锁下 2 路 set_policy 由 10.92s → 0.37s；C6/C9/C11 全过；新增 4 个回归用例 |

> 设计取舍备注（第 10 项）：长写锁期间 `channels.last_heartbeat_at` 可能滞后（内存状态仍 online），经核对 `nvr_api` **没有**基于 `last_heartbeat_at` 的离线判定逻辑（仅读写透传），故不影响业务；锁释放后下一次心跳自动补齐。

---

## 5. 已知限制与遗留项

| 项 | 现状 | 建议归属阶段 |
|----|------|--------------|
| 真实 ONVIF/RTSP 摄像机接入 | 已实现 `onvif_rtsp.py` 适配与协议抽象，但开发环境无真实样机，未实测 | Phase 4 现场联调 |
| 72h 连续录像稳定性 / 长时间写锁压测 | 未执行；M3/M4 仅以短时 kill-AI 冒烟验证（分片持续增长） | Phase 4 性能与稳定性测试 |
| 端侧真实 LLM 接入 | 默认规则模板+槽位解析（P3 已确认可绕过），`OpenAICompatAdapter` 已实现但未对真实模型服务联调 | Phase 4 可选验证 |
| 多通道并发/8 路上限压力 | 测试为 2 路；`≤8 路` 为设计假设（P1），需按目标硬件压测 | Phase 4 / 用户拍板 P1 后 |
| 安全专项审计（越权/注入对抗/敏感数据/依赖漏洞扫描） | 单元与冒烟层面已覆盖核心，未做系统化安全审计 | Phase 5 |
| 真实部署（systemd 安装、Nginx/HTTPS、备份恢复演练） | 已交付 unit 文件与脚本，未在 Linux 边缘机实装演练 | Phase 6 |
| 真实恶意注入语料评测集 | 仅规则特征用例覆盖，M8 的「100%」为用例集内结论 | Phase 4/5 扩充 |
| 前端自动化 E2E | 前端仅 `vue-tsc + vite build` 通过，未跑浏览器自动化（冒烟脚本覆盖后端 API 链路） | Phase 4 |
| 版本管理 | 工作区未初始化 git 仓库，未产生提交记录 | 建议用户按 `project/` 初始化 git |

---

## 6. 下一步建议

1. **Phase 4 联调与质量**：在目标边缘硬件上接入真实 ONVIF/RTSP 样机，做 72h 录像稳定性、8 路并发、kill-AI 恢复（M4 ≤30s 目标）实测；补充 E-01~E-14 边界用例与前端浏览器 E2E。
2. **Phase 5 安全审计**：针对 Tool Gateway、RBAC 通道级授权、高危三要素、审计哈希链、注入对抗语料做专项审计与修复。
3. **Phase 6 部署运维**：Linux 边缘机实装三份 systemd unit、Nginx/HTTPS、环境变量与密钥管理、备份恢复演练、监控告警接入。
4. **配置项待用户确认**：P1（算力/路数）、P4（确认文字强度）；以及 `storage_format` 后是否连带「全关」（当前默认只清盘不改策略，`media_daemon` 实现说明 §7 已标注）。

---

> 说明：本报告中所有性能/容量/时限数值若未标注「实测」，均为目标或估算；已标注实测的数据来自本机 Windows 开发环境（Python 3.13.12、FFmpeg）执行输出，不代表目标边缘硬件表现。
