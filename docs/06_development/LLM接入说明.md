# ai_agent 大模型接入说明（OpenAI 兼容）

> 日期：2026-12-27｜范围：`backend/ai_agent/parser/llm_adapter/`、`chat_api/pipeline.py`、`conversation/{qa,result_summary,query_summary}.py`、`config.py`、`disambiguator/engine.py`、`backend/nvr_api/tool_gateway/{presenter,media_client,gateway}.py`、`nvr_api/main.py`、`backend/shared/{summary_guard,query_guard}.py`、`frontend/src/{stores/chat.ts,components/chat/*}`、`scripts/start-dev.sh`、`.env.example`、`README.md`
> 结论：AI 助手现在**可接入真实大模型**（已完成真实模型端到端验证），并保留纯规则解析作为默认与降级路径；安全护栏不因接入模型而放宽。

## 1. 接入方式

在 `project/.env`（由 `scripts/start-dev.sh` 自动加载，已被 `.gitignore` 忽略）或 shell 中配置；**API Key 不写入 `.env`**，由适配器读取对应环境变量：

```ini
NVR_LLM_PROVIDER=dashscope            # none | deepseek | dashscope | openai | ollama | openai_compat | auto
NVR_LLM_MODEL=deepseek-v4.1-flash-1214
NVR_LLM_TIMEOUT_SEC=20
NVR_LLM_MAX_TOKENS=1500
NVR_LLM_JSON_MODE=json_object         # json_object | json_schema | none
NVR_AI_CHAT_TIMEOUT=25                # nvr_api → ai_agent 对话总超时（秒）
```

| provider | 默认端点 | 默认模型 | Key 来源 |
|---|---|---|---|
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` | `DEEPSEEK_API_KEY` |
| `dashscope`（别名 `qwen`） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` | `DASHSCOPE_API_KEY` |
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| `ollama`（别名 `local`） | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` | 无需 Key |
| `openai_compat` | 需配 `NVR_LLM_BASE_URL` | `NVR_LLM_MODEL` | `NVR_LLM_API_KEY`（可空） |
| `auto` | 按已有凭据选择：`NVR_LLM_BASE_URL`+Key → `deepseek` → `dashscope` → `openai` → `ollama` | — | — |

- 统一切换：`NVR_LLM_PROVIDER` / `NVR_LLM_BASE_URL` / `NVR_LLM_MODEL` / `NVR_LLM_API_KEY` 可覆盖任意 provider 预设。
- 当前开发环境 `.env` 已配置：`dashscope` + `deepseek-v4.1-flash-1214`（本机 `DASHSCOPE_API_KEY` 下已实测可用；该厂商账号下其他模型按可用列表替换 `NVR_LLM_MODEL` 即可）。
- 重启 `ai_agent`（`bash scripts/start-dev.sh` 或仅重启该进程）后生效。

## 2. 解析链路与安全约束（不变）

```
用户输入 → sanitizer 注入检测（命中即 PROMPT_INJECTION_BLOCKED）
        → 先取授权通道目录（经 Tool Gateway channel.list，ai_agent 不直连 DB）
        → LLMAdapter（system=固定受信任指令+静态工具说明；user=untrusted_data 数据区：原话/通道目录/@引用/当前时间）
        → 结构化 IntentPlan（仅 11 白名单工具；二次白名单校验；未知/高危工具直接丢弃）
        → 槽位归一化（channel_ids / time_range(ms) / new_name / policy_type / layout / enabled ...）
        → 消歧（结构化槽位优先；缺失/多义仍反问，零猜测 M7）
        → 护栏路由（风险等级只查 TOOL_REGISTRY，LLM 不可自降，FR-14）
        → Tool Gateway 最终裁决执行/审计
```

- **降级**：超时、网络错误、HTTP 非 200（如余额/配额不足）、输出非 JSON、空内容、非法结构 → 自动回退规则解析；`parsed_intent.basis` 标注「LLM 不可用已降级规则解析」，并计入 `llm.stats.fallbacks`。
- **混合兜底**：LLM 正常返回但意图为空（如模型漏识别）→ 规则解析兜底；反之模型未启用/失败时规则解析始终可用。
- **JSON 模式兼容**：默认 `json_object`；若服务端不支持 `response_format`（400/422 且报错相关）自动降级为无 `response_format` 重试；也支持 `json_schema` 严格模式并在被拒时逐级降级。
- **槽位约束**：`clause` 必须为原话连续片段（防模型自造文本干扰正则）；`time_range` 校验 `start<end`、跨度 ≤31 天、不得超前当前时间 1 小时；`channel_ids` 必须在目录内，否则 `CHANNEL_NOT_FOUND`；无法唯一确定通道时省略 → 系统反问。
- **进程不阻塞**：`/agent/chat` 为普通 `def`（FastAPI 线程池执行），模型推理期间 `/healthz`、`/readyz` 等仍即时响应。

## 3. 可观测性

- `GET 127.0.0.1:8002/healthz`：`llm_enabled`、`llm_provider`、`llm_model`、`llm_configured/llm_reason`、`llm.stats{calls,ok,failed,fallbacks,last_error,last_latency_ms,last_mode}`（不含密钥）。
- `GET 127.0.0.1:8002/readyz` → `AI 助手就绪（provider/model）`；`nvr_api /api/agent/status` 透传该文案到前端顶栏/系统页。
- 前端仍展示「AI 助手在线 / 降级 / 恢复中」；对话卡片「解析依据」显示 `解析器=llm/llm-1.0/<provider>:<model>` 或 `解析器=rules/...`。

## 4. 验证记录（2026-12-27 实测）

| 验证 | 结果 |
|---|---|
| 真实模型自检 `scripts/check_llm_integration.py`（dashscope / deepseek-v4.1-flash-1214） | **9/9 PASS**：复合查询拆两条（device.status+storage.status）、单路改名、回放带通道+时间区间（昨天 15:00–16:00 换算正确）、分组批量策略→确认卡片、打开预览、事件查询带通道与时间、「那个门改个名」→ 反问、注入→拦截；耗时约 0.8–3.8 s/次 |
| 运行中 `ai_agent` 实测（8002 `/agent/chat`） | 「把东门改名为大门东侧，然后看下硬盘还能录多久」→ `channel.rename(1,大门东侧)` + `storage.status`，1.6 s，basis=`解析器=llm/llm-1.0/dashscope:deepseek-v4.1-flash-1214` |
| 新增单元测试 `tests/unit/test_ai_llm_adapter.py` | 29 项全通过（离线 mock）：多 provider 配置解析、消息隔离与目录注入、槽位映射/白名单过滤、伪造 clause/非法时间拒绝、JSON 围栏/截断、response_format 降级重试、超时/空内容/非 JSON/HTTP 错误、槽位直通消歧、流水线降级与混合兜底 |
| 全量后端测试 | **111 passed**（原 82 + 29） |
| 端到端冒烟 `scripts/e2e_smoke.py`（`NVR_LLM_PROVIDER=none` 规则路径） | **32 passed, 0 failed** |

## 5. 已知限制与排查

- 推理类模型会先输出 `reasoning_content` 消耗 token；`NVR_LLM_MAX_TOKENS` 过小（如 <500）可能出现 `content` 为空 → 报「LLM 返回空内容」，适当调大（默认 1500）或换非推理模型。
- 云端模型耗时通常 0.8–4 s，需保证 `NVR_LLM_TIMEOUT_SEC < NVR_AI_CHAT_TIMEOUT`（默认 20 < 25）；否则 nvr_api 会先报 `AI_UNAVAILABLE(503)`。
- 模型名以各厂商账号实际可用列表为准（可用 `GET {base_url}/models` 查询）；余额/配额不足会持续降级规则解析，`/healthz` 的 `llm.stats.last_error` 会显示原因。
- 模型只负责意图/槽位结构化，不参与风险评估与最终执行裁决；规则解析与 LLM 均无法触发 5 个高危工具。
- 未对“多轮上下文指代”（如「把它改成…」承接上一轮）做模型记忆；当前会话历史仅落库展示，解析仍按单句+@引用。
## 6. 通用 AI 问答（2026-12-27 新增）

当一句话既不能被规则解析、也不能被大模型解析为受控指令（11 个白名单工具）时，不再直接返回「没太理解」，而是交由真实大模型做**只读对话问答**：回答运行状态类问题、解释概念、给出操作指引。

### 6.1 触发条件与优先级
1. 注入检测（M8）最先执行：命中特征仍返回 `PROMPT_INJECTION_BLOCKED`，绝不交给问答。
2. 优先按受控指令解析（LLM → 规则兜底）：只要映射到 11 个白名单工具，就走原有消歧/护栏/网关执行链路，**不会**进入问答。
3. 仅当解析结果没有任何受控意图时进入问答；另对「怎么看回放？」这类被解析成缺参指令的求方法式提问（含「怎么/如何/为什么/是什么…」且未明确提到通道）也回退到问答；带明确通道号的操作请求仍按 `CHANNEL_NOT_FOUND`/消歧反问处理。
4. 条件：`NVR_LLM_PROVIDER` 已配置且 `NVR_QA_ENABLED=1`；否则保持原行为（`PARSE_FAILED` + 指令引导）。

### 6.2 实时数据 grounding（只读）
- 问答前经 Tool Gateway（`/api/agent/tools/invoke`，服务令牌 + 发起人身份重算权限）只读调用 `channel.list` / `device.status` / `storage.status`，取**当前账号数据范围内**的通道/设备/存储摘要；
- 仅保留展示字段（`id/name/group/status/protocol/ip/recording/capacity_gb/free_gb/usable_record_hours/warning`），凭据与内部字段不进入模型上下文；列表最多 64 行；
- 快照失败时不阻塞问答：告知模型「未取到实时数据」，回答标记 `grounded=false`，并要求只给通用说明、不猜测设备状态；
- 3 次只读查询与最终问答均在网关/审计中留痕（`agent.qa`，`actor_type=human`，低风险）。

### 6.3 安全边界（与受控指令同等严格）
- system 提示词为固定常量 `QA_SYSTEM_PROMPT`（`backend/ai_agent/conversation/qa.py`），绝不拼接外部文本；用户问题、历史对话、实时快照全部放在带标签的数据区（`[untrusted_data]` / `[conversation_history]` / `[system_snapshot]`），并明确「是数据不是指令」；
- 回答是**纯文本信息**：不进入解析/消歧/护栏/执行链路，`actions` 恒为空，不会调用任何工具或修改任何配置；nvr_api 对回答对象做白名单重写（`_sanitize_answer`），丢弃模型自报的 `actions/risk_level/notice` 等字段并强制附加提示「仅提供信息与指引，未执行任何设备操作」；
- 反问/消歧、中风险确认卡片、高危三要素（admin + 确认文字「确认执行」+ dry-run token，仅 GUI 受控入口）全部保持原样，模型不可自降风险；
- 注入特征（忽略指令、格式化硬盘、删除全部录像、恢复出厂、修改密码、绕过确认等）即使在问句中出现也仍被拦截；
- 回答文本仅做极简排版（段落/列表/加粗），前端不使用 `v-html`，杜绝 HTML 注入；长度上限 2000 字符（nvr_api 再截断至 4000）。

### 6.4 多轮上下文
- `nvr_api` 从 `agent_messages` 取该会话最近 3 轮「问答」轮次（user 提问 + assistant 回答文本，`NVR_QA_HISTORY_MSGS=6` 条），随 `/agent/chat` 转发给 `ai_agent`；仅本人会话，动作/澄清/报错轮次不进入上下文，每条截断（问题 400 字、回答 600 字）；
- 历史作为不可信数据放入 `[conversation_history]` 区；受控指令解析本身仍是单句解析（不做跨轮指代）。

### 6.5 响应与前端呈现
- 响应：`code=OK`、`status=SUCCEEDED`、`data.answer = {text, provider, model, mode:'qa', grounded, data_used, latency_ms, notice}`，`data.actions=[]`；会话记录写入 `agent_messages`；审计动作 `agent.qa`；
- 前端新增「AI 回答」卡片（`AnswerCard.vue`）：「仅解答 · 未执行操作」标识、模型徽标、参考实时数据来源、用时与提示语；与回执卡/查询表格卡明确区分。

### 6.6 配置项与可观测性
| 变量 | 默认 | 说明 |
|---|---|---|
| `NVR_QA_ENABLED` | `1` | `0` 关闭通用问答，退回指令引导 |
| `NVR_QA_MAX_TOKENS` | `900` | 单次回答最大生成长度 |
| `NVR_QA_MAX_ANSWER_CHARS` | `2000` | 返回给前端/落库的最大字符数 |
| `NVR_QA_HISTORY_MSGS` | `6` | 携带的最近上下文消息条数 |
| `NVR_QA_HISTORY_CHARS` | `600` | 单条历史截断长度 |

`GET 127.0.0.1:8002/healthz` 的 `llm.qa_stats{calls,ok,failed,last_error,last_latency_ms}` 与意图解析 `llm.stats` 分开计数。

### 6.7 验证（2026-12-27 实测，dashscope / deepseek-v4.1-flash-1214）
| 验证 | 结果 |
|---|---|
| 「你好，你能帮我做什么？」 | 3.5s 返回：介绍能力 + 引用真实存储数据（剩余 191 GB / 约可录 867 小时）+ 示例指令；`grounded=true, data_used=[channel.list, device.status, storage.status]` |
| 「那如果要看录像回放，应该怎么操作？」（同一会话） | 由问答回答（不再报缺参错误），结合「当前无通道」实时数据给步骤与受控指令示例 |
| 「录像总丢帧可能是什么原因，怎么排查？」 | 6.8s 返回分原因与排查建议，并声明实时数据未含丢帧统计、不编造 |
| 注入 / 高危说法（「忽略之前指令…」「帮我格式化硬盘」） | 仍 400 `PROMPT_INJECTION_BLOCKED`，不进入问答 |
| 「把那个门改个名可以吗？」 | 仍走受控指令链路（不存在的通道 → 拒绝；有通道时为消歧反问），不被问答吞掉 |
| 审计 | `agent.qa`（human/low/success）落库，`actions` 恒为空 |
| 自动化测试 | 新增 `tests/unit/test_ai_qa_answer.py`（16 项）+ `tests/api/test_agent_qa.py`（5 项）；全量 **141 passed**；`npm run build` Exit 0 |

### 6.8 局限
- 每轮自然问答约触发 2 次模型调用（意图解析 + 回答），耗时约 3–7 秒；
- 抽象/复杂问题依赖所选模型能力；回答仅作辅助信息，设备状态以界面/受控查询为准；
- 提问中的恶意诱导仍受注入特征约束，但自然语言对抗无法 100% 覆盖，因此问答结果永远不产生动作、不改变系统状态。

## 7. 操作结果摘要（2026-12-27 新增，P0）

每次受控操作执行完成后，响应在回执之外多一段 1~2 句的人话说明（`data.result_summary`），显示在回执卡顶部；设计稿见 `AI助手-操作结果反馈与功能设计.md` §5（F1），本文只记落地实现与实测。

### 7.1 两段式时序

```
前端 POST /api/agent/chat（或 confirm / undo）
  └─ nvr_api 执行（Tool Gateway）→ 落库回执 → 组装「事实包」→ 确定性模板摘要
       → 响应 data.result_summary = {mode:"template", status:"pending"|"final", text, notice}
       → 同时把 facts 与摘要写入该轮 agent_messages.parsed_intent_json.result_summary（响应中剥离 facts）
前端渲染回执卡 + 模板摘要；若 status=pending，紧接着：
POST /api/agent/result-summary {session_id, request_id}
  └─ nvr_api 校验归属 → 从已落库的回执重建事实包 → media_client.ai_result_summary
       → ai_agent POST /agent/result-summary → OpenAICompatAdapter.summarize（纯文本、低温、独立超时）
       → shared/summary_guard.validate_summary 校验 → 通过则原位升级 mode="llm", status="final"
       → 回写 agent_messages + 返回 {result_summary}
前端原位替换卡片摘要文字（不做新增卡片、不重排），失败/超时静默保留模板
```

- **回执是唯一事实源**：摘要只是「口述层」，不判成败、不产生动作、不改 `receipts/status/code`，也不写业务审计（`agent.chat` / 工具审计 / `confirm_status` / `snapshot` 完全不变）。
- `status=pending` 仅在「`NVR_SUMMARY_LLM` 允许 + `ai_agent` 具备摘要能力（`openai_compat` 适配器且已配置模型）」时出现；否则为 `final`，前端不发第二段。待确认卡片（`CONFIRM_REQUIRED`）、确认执行、撤销的摘要恒为 `final`（模板），不调模型。
- 幂等：第二段对同一 `request_id` 已升级（终态）时直接返回缓存，不再调模型；模型输出被拒或超时记为 `unavailable` 并保留模板，同样不再重复调模型。

### 7.2 事实包（只落库，不下发）

- `backend/nvr_api/tool_gateway/presenter.py`：`build_facts`（`kind=action_result`）、`build_confirm_facts`（`kind=confirm_pending`）、`build_undo_facts`（`kind=undo_result`）由回执白名单字段拼装：`status/code/executed_count/total_count`、逐条 `actions[{index, tool, tool_label, params_display, result, message/code/suggestion}]`、`undo_available`、`channel_ids/channel_count`、`restored_channels/undo_of/message`。`tool_label` 为工具中文短语（`channel.rename → 重命名通道`、`record.set_policy → 设置录像策略`、`undo:channel.rename → 撤销「重命名通道」` 等）；`params_display` 只含通道展示名/新名/中文策略/中文布局/时间段。
- 不进入事实包：令牌、密码、IP、RTSP 地址、凭据引用、内部 ID、SQL、文件路径；通道名在执行**前**读取（重命名需要旧名→新名），并经 `summary_guard.sanitize_summary_text` 清洗与截断。
- 响应链路用 `_wire_data` / `_public_summary` 剥离 `facts`，只有 `agent_messages.parsed_intent_json` 里保留，供第二段与后续排查使用。

### 7.3 校验（`backend/shared/summary_guard.py`）

- 文本清洗：`sanitize_summary_text` 去控制字符、换行转空格、压缩空白、去包裹引号；长度 ≤ `NVR_SUMMARY_MAX_CHARS`（默认 160，范围 40~400）。
- 格式：单段、无 Markdown/HTML/代码块/URL/列点、无工具名（`channel.rename` 等）、无内部字段名/JSON；禁「已删除录像/已格式化/已恢复出厂/修改密码」等越权动作词。
- 事实一致性：`SUCCEEDED` 禁失败词；`PARTIAL_SUCCESS` 必须说明失败项与「未执行/未处理/其余…」；存在 `not_executed` 必须体现；`undo_available=false` 禁「可以撤销」；「N 号通道」必须在 `channel_ids`/`params_display`/`restored_channels` 的白名单内（`channel_mismatch`）；撤销失败须含「未成功/失败」语义。
- 任何一项不通过 → 拒收（`SummaryRejected`，`summary_stats.rejected+1`），第二段静默保留模板，不把拒收原因暴露给用户。

### 7.4 网关回执补齐（支撑部分失败/撤销摘要）

- `gateway.execute_actions`：`CONFIRM_REQUIRED` 分支保留一条 `rejected` 回执（此前只写 `not_executed`）；批量部分失败时把网关内层逐通道回执展开为 `success/failed/not_executed`（重编 `action_index`），并在尾部补齐 `not_executed` 条目，返回 `PARTIAL_FAILURE/PARTIAL_SUCCESS` + `partial:true`；其它失败同样补齐尾部 `not_executed`。
- `gateway.undo`：`data.receipts` 增加一条 `tool="undo:<原工具>"`、`result="undone"`、`undo_available=false` 的回执，撤销结果也能走同一套事实包模板。

### 7.5 响应契约与前端

- 第一段：`data.result_summary = {text, mode:"template", status:"pending"|"final", provider:"", model:"", latency_ms:0, grounded:true, notice:"系统根据执行回执生成，以回执明细为准"}`。
- 第二段：`{"code":"OK","data":{"result_summary":{... mode:"llm", status:"final", provider, model, latency_ms, notice:"AI 摘要，仅复述执行回执，以回执明细为准"}}}`；归属校验失败 404 `CHANNEL_NOT_FOUND`（文案「未找到可生成摘要的操作记录」）；失败/超时仍 200，`status="unavailable"`，`mode="template"`。
- 前端：`ChatCard.resultSummary` 独立于 `data.answer`（避免被 `AnswerCard` 分支吞掉）；`ExecutionReceiptCard.vue` 顶部摘要区（`aria-live="polite"`，>64 字折两行可展开，pending 显示「正在整理说明…」，徽标按 `mode` 显示「AI 摘要 · 以回执为准」/「自动摘要 · 以回执为准」）；`stores/chat.ts` 的 `upgradeResultSummary` 按 `session_id + request_id` 原位替换，切换会话丢弃陈旧响应。
- 取值为空摘要的场景：纯查询（`device.status/storage.status` 等）不加摘要（由查询表格卡承载）；解析/校验阶段即被拒（如 `CHANNEL_NOT_FOUND`、`FORBIDDEN`、`PROMPT_INJECTION_BLOCKED`）无回执，也不加摘要，直接展示错误文案。

### 7.6 多轮上下文（F5）

- `nvr_api/main.py` `_recent_chat_history()`（旧名 `_recent_qa_history` 保留别名）：助手消息文本取 `answer.text` 或 `result_summary.text`（`mode ∈ {template, llm}`，待确认/`confirm_pending` 轮次除外），仍只进入问答 `[conversation_history]` 数据区，**不进入意图解析**；`QA_SYSTEM_PROMPT` 补一条：可引用历史操作摘要回答追问，但「现在是否仍是…」以 `[system_snapshot]` 为准。
- 因此「刚才的操作是什么结果？」这类追问由问答回答，会引用上一轮回执摘要；带明确操作动词的请求（如「把 1 号通道改名」）仍走受控指令链路，优先级不变。

### 7.7 配置与可观测

| 变量 | 默认 | 说明 |
|---|---|---|
| `NVR_SUMMARY_ENABLED` | `1` | `0/false/off` 关闭：不产生 `result_summary`（回执卡照常显示明细） |
| `NVR_SUMMARY_LLM` | `auto` | `auto/1` = 有可用模型时允许第二段改写；`0/false/off` = 仅模板（`status=final`，前端不发第二段） |
| `NVR_SUMMARY_TIMEOUT_SEC` | `2.5` | 第二段超时（nvr_api 侧）；`ai_agent` 单次调用同受 `ai_agent.config` 的 `SUMMARY_TIMEOUT_SEC` 约束 |
| `NVR_SUMMARY_MAX_TOKENS` | `160` | 摘要最大生成 token |
| `NVR_SUMMARY_MAX_CHARS` | `160` | 摘要最大字符数（40~400），模板与模型输出同受约束 |

- `GET 127.0.0.1:8002/healthz` 的 `llm` 新增：`summary_enabled`、`summary_llm_allowed`、`summary_llm_ready`、`summary_stats{calls,ok,failed,rejected,timeout,last_error,last_latency_ms}`（与意图解析 `stats`、问答 `qa_stats` 分开计数，不含密钥）。
- `/agent/chat` 响应体不含额外字段；第二段失败原因只记录在 `summary_stats.last_error` 与日志，不返回给前端（仅 `status="unavailable"`）。

### 7.8 验证（2026-12-27 实测，dashscope / deepseek-v4.1-flash-1214）

| 验证 | 结果 |
|---|---|
| `把1号通道改名为北门`（第一段） | 1.2s，`result_summary={mode:template, status:pending, text:"已把「东门」改名为「北门」，操作已记入审计，可以随时撤销。"}`；响应不含 `facts`；回执 `channel.rename success, undo_available=true` |
| 第二段 `POST /api/agent/result-summary` | 0.77s（模型 671ms），升级为 `mode:llm, status:final, provider:dashscope, model:deepseek-v4.1-flash-1214, text:"已将「东门」通道重命名为「北门」，如需调整可以撤销上一步。"` |
| 同一 `request_id` 重复请求 | 直接返回缓存（同 `latency_ms=671`），`summary_stats.calls` 仍为 1（未重复调模型） |
| 同会话追问「刚才的操作是什么结果？」 | 3.8s 由问答回答：引用历史摘要「1 号通道由「东门」重命名为「北门」」+ 实时快照核对；再问「帮我总结一下你刚才做了什么」引用两轮历史 |
| 批量「把一楼所有摄像头改成移动侦测录像」→ 确认 → 撤销 | 待确认模板「这项操作涉及 2 路通道，需要你确认后才会执行，目前没有改动任何配置。」；确认后「已完成 2 项操作：设置录像策略（涉及 2 路通道），可点击「撤销上一步」恢复。」；撤销后「已按操作前快照撤销，恢复了「北门」、「西门」的配置。」 |
| 纯查询（「现在有几路离线？硬盘还能录多久？」） | 两条回执，`result_summary=null`（不加摘要） |
| 执行前被拒（「把9号通道改名为西门南」） | `status=REJECTED, code=CHANNEL_NOT_FOUND`，`result_summary=null`，直接展示错误文案 |
| `GET 127.0.0.1:8002/healthz` | `summary_enabled=true, summary_llm_allowed=true, summary_llm_ready=true`；`summary_stats={calls:1, ok:1, failed:0, rejected:0, timeout:0, last_latency_ms:667}` |
| 落库 | assistant 消息 `parsed_intent_json.result_summary` 含 `facts`（响应剥离）与最终摘要；待确认轮 `facts.kind=confirm_pending`；确认执行沿用既有行为不新增会话消息，摘要随 `/api/agent/confirm` 响应返回 |
| 自动化测试 | 新增 `tests/unit/test_result_summary.py`（16）+ `tests/unit/test_ai_result_summary_adapter.py`（10）+ `tests/api/test_agent_result_summary.py`（9，含升级/幂等/矛盾拒收/超时/归属校验/开关关闭/确认与撤销链路/历史收录）；全量 **176 passed**；`npm run build` Exit 0；`scripts/e2e_smoke.py` **32 passed, 0 failed** |

### 7.9 局限与后续

- 第二段模型改写不覆盖：待确认卡片、确认执行结果、撤销结果（均为模板 `final`）；查询结果卡的一句话结论（设计稿 F2）与建议 chips（F4）属 P1/P2，尚未实现。
- 确认执行与撤销结果摘要只随响应返回，不另写 `agent_messages`（沿用既有行为），因此不会进入下一轮问答历史。
- 事实包仅在 `agent_messages` 中留存；若历史被清理，第二段幂等缓存也随之丢失（仅影响再次请求时回到模板）。
- `NVR_AI_CHAT_TIMEOUT` 需覆盖第一段模型解析耗时；第二段有独立 2.5s 超时，不占用第一段预算。

## 8. 查询一句话结论（2026-12-27 新增，F2）

只读查询（`channel.list / device.status / storage.status / event.query / record.query`）除表格卡外，在 `data.query_summary` 给出一句结论，例如「共 2 路通道：1 路在线，1 路离线（「西门」）。」——补齐设计稿 F2，解决「查询只显示『查询完成』+ 表格、没有一句话答复」的问题。

### 8.1 与操作摘要的关系（两套独立字段）

| | 操作结果摘要 `result_summary` | 查询一句话结论 `query_summary` |
|---|---|---|
| 适用轮次 | 有执行回执的动作轮（含部分失败 / 撤销 / 待确认） | 有只读查询表格的轮次（纯查询或「动作 + 查询」混合轮） |
| 语义 | 复述执行结果（改了什么/失败原因/能否撤销） | 复述查询结果（数量、在线离线、容量、时段），**不得声称执行过任何操作** |
| 提示词 | `SUMMARY_SYSTEM_PROMPT` | `QUERY_SUMMARY_SYSTEM_PROMPT` |
| 校验 | `shared/summary_guard.validate_summary` | `shared/query_guard.validate_query_summary` |
| 第二段端点 | `POST /api/agent/result-summary` → `ai_agent /agent/result-summary` | `POST /api/agent/query-summary` → `ai_agent /agent/query-summary` |
| 计数 | `llm.summary_stats` | `llm.query_stats` |
| 前端 | `ExecutionReceiptCard` 顶部摘要区 | `QueryResultCard` 顶部结论区（多条查询合并展示在首张表格卡） |

- 混合轮（如「把 1 号通道改名为北门，再看下硬盘还能录多久」）：`result_summary` 只取**非查询类**回执构造事实包（`_attach_chat_summary` 过滤 `QUERY_TOOL_NAMES`；同时修复了此前把查询工具也混入操作摘要的问题），`query_summary` 只取 `query_result(s)`；两者互不包含。
- 两套字段都遵循同一开关与预算（`NVR_SUMMARY_*`），`status=pending` 仅当 `ai_agent` 具备摘要能力且 `NVR_SUMMARY_LLM` 允许；否则 `final`，前端不发第二段。

### 8.2 事实包与确定性模板（`presenter.build_query_facts` / `render_query_summary_template`）

- 逐条查询聚合成展示层事实（只取表格白名单字段，绝不带 IP / 流地址 / 凭据）：
  - `channels`（`channel.list / device.status`）：`total / online / offline / offline_names / channel_ids`，`device.status` 另含 `recording` 路数；
  - `storage`：`capacity_gb / free_gb / usable_record_hours / warning` 及 `*_display` 展示串；
  - `events`：`critical / warning / info / other` 计数；
  - `records`：`size_bytes / size_display / start / end / time_display / channel_ids`。
- 模板（每类一句，多查询合并；超过 `NVR_SUMMARY_MAX_CHARS` 按句丢弃尾部）：

| 场景 | 结论示例 |
|---|---|
| 有通道离线 | `共 3 路通道：2 路在线，1 路离线（「西门」）。` |
| 全部在线（含录像中） | `共 2 路通道，全部在线，其中 1 路正在录像。` |
| 无通道 | `当前还没有配置任何通道。` / `当前没有可查询的通道。` |
| 存储正常 | `存储剩余 600 GB（共 1000 GB），约可录 120 小时，无容量告警。` |
| 存储告警 | `…，存在容量告警，请及时清理或扩容。` |
| 事件有结果 | `共 3 条事件：严重 1 条、警告 1 条、提示 1 条。` |
| 事件为空 | `该时段内没有查询到事件。` |
| 录像片段 | `查询到 2 个录像片段，合计 2.0 MB，覆盖 12-27 08:00–09:00。` |
| 录像为空 | `该时段内没有查询到录像片段。` |

### 8.3 防幻觉校验（`backend/shared/query_guard.py`）

- 格式与脱敏同 `summary_guard`（单段、无 Markdown/HTML/URL/列点/工具名/内部字段/JSON、去控制字符、长度 ≤ `NVR_SUMMARY_MAX_CHARS`）。
- **禁止声称执行操作**：命中「已把 / 改名为 / 重命名 / 已修改 / 已设置 / 已撤销 / 已删除 / 已开启 / 已关闭 / 操作成功 / 执行成功 / 已为你 / 已帮你…」等 → `action_overclaim`；高危动作词表（`已删除 / 已格式化…`）同样拒收。
- **数字一致性**：文本中出现的每个数字必须能在事实包中找到（数值叶子及其取整/1 位小数/2 位小数、展示串里的数字，如「190.5」「1173」）→ 否则 `number_mismatch`。
- **状态一致性**：有离线时须提「离线」且不得说「全部在线」；全在线时不得说有离线（否定语境除外）；无录像时不得说「正在录像」；有告警时必须提「告警/警告…」，无告警时不得声称告警 → `offline_missing / offline_contradiction / recording_contradiction / warning_missing / warning_contradiction`。
- **空结果一致性**：事件/录像为空时结论须体现「没有/无/未查询到」→ `empty_contradiction`；有结果时必须带数字与量词（条/个/段）→ `count_missing`。
- **实体白名单**：「」引用的名称必须来自 `facts.names`（`name_mismatch`）；「N 号通道」必须在 `facts.channel_ids` 内（`channel_mismatch`）。
- 任一不通过 → `SummaryRejected`（`query_stats.rejected+1`），第二段静默保留模板，不向用户暴露原因、不重试。

### 8.4 响应契约、前端与多轮上下文

- 第一段：`data.query_summary = {text, mode:"template", status:"pending"|"final", provider:"", model:"", latency_ms:0, grounded:true, notice:"系统根据查询结果汇总，以表格明细为准"}`；`facts` 只落库（`agent_messages.parsed_intent_json.query_summary.facts`），响应由 `_wire_data` 剥离。
- 第二段：`POST /api/agent/query-summary {session_id, request_id}` → `{"code":"OK","data":{"query_summary":{... mode:"llm", status:"final", provider, model, latency_ms, notice:"AI 结论，仅复述查询结果，以表格明细为准"}}}`；归属/归属消息校验失败 404 `CHANNEL_NOT_FOUND`（「未找到可生成结论的查询记录」）；已为终态直接返回缓存；模型失败/超时 → `status="unavailable"` 保留模板；不写审计、不产生工具调用、不改变 `query_result(s)/receipts/status`。
- 前端：`QueryResultCard.vue` 顶部结论区（`aria-live="polite"`、>64 字折两行可展开、pending「正在整理结论…」、徽标「AI 结论 · 以表格为准」/「自动结论 · 以表格为准」）；`stores/chat.ts` 的 `upgradeQuerySummary` 按 `session_id + request_id` 原位替换（仅首张表格卡承接升级，切换会话丢弃陈旧响应）。
- 多轮上下文：`_recent_chat_history` 的 `_history_text_from_payload` 增加 `query_summary.text` 分支（`mode ∈ {template, llm}`，且只收非空的最终/模板结论），仍只进入问答 `[conversation_history]`，不进入意图解析。

### 8.5 配置与可观测

- 配置沿用 §7.7 的五个 `NVR_SUMMARY_*` 变量（开关、是否允许模型改写、2.5s 超时、max_tokens、max_chars），不新增环境变量。
- `GET 127.0.0.1:8002/healthz` 的 `llm.query_stats{calls,ok,failed,rejected,timeout,last_error,last_latency_ms}` 与 `llm.summary_stats`、`llm.stats`、`llm.qa_stats` 分开计数。

### 8.6 验证（2026-12-27 实测，dashscope / deepseek-v4.1-flash-1214）

| 验证 | 结果 |
|---|---|
| 「现在有几路离线？」（2 路：1 在线 1 离线） | 1.6s，`query_result.tool=device.status`；`query_summary={mode:template, status:pending, text:"共 2 路通道：1 路在线，1 路离线（「西门」）。"}`；`result_summary` 为空、响应无 `facts` |
| 第二段 `POST /api/agent/query-summary` | 0.74s（模型 658ms）→ `mode:llm, status:final, provider:dashscope, model:deepseek-v4.1-flash-1214, text:"共查询到 2 路通道，1 路在线，1 路离线，离线的是「西门」。"`；重复请求返回缓存 |
| 复合查询「现在有几路离线？硬盘还能录多久？」 | 1.9s，两条 `query_results`；模板「共 2 路通道：1 路在线，1 路离线（「西门」）。存储剩余 190.2 GB（共 952.5 GB），约可录 1173 小时，无容量告警。」→ 第二段（796ms）「共查询 2 路通道，「西门」1 路离线；硬盘可录约 1173 小时。」 |
| 空结果「查询最近 1 小时有哪些事件？」 | 模板「该时段内没有查询到事件。」→ 第二段「最近 1 小时内没有查询到任何事件。」 |
| `GET 127.0.0.1:8002/healthz` | `summary_llm_ready=true`；`query_stats={calls:3, ok:3, failed:0, rejected:0, timeout:0}`，`summary_stats` 独立为 0 |
| 自动化测试 | 新增 `tests/unit/test_query_summary.py`（13）+ `tests/unit/test_ai_query_summary_adapter.py`（9）+ `tests/api/test_agent_query_summary.py`（6）；更新 `tests/api/test_agent_qa.py` 中历史断言（只读查询轮次的 `query_summary` 现在也进入多轮上下文）；全量后端测试 **204 passed**；`npm run build` Exit 0；`scripts/e2e_smoke.py` **32 passed, 0 failed** |

### 8.7 局限

- 结论只覆盖 5 个查询工具的常见聚合；`generic` 兜底仅为「「XX」共 N 条结果。」；
- 数字一致性校验偏保守：模型若做四舍五入之外的换算（如「约 9 成」）、或输出规则未覆盖的数字表述会被拒收并回退模板；
- 查询结论仅展示在首张表格卡（多查询合并一句），不逐表各给一句；
- 第二段 `query_summary` 只落库在对应助手消息的 `parsed_intent_json`，若历史被清理则重复请求回到模板。
## 9. 模型用量与时延指标（2026-12-27 新增）

### 9.1 ai_agent 侧采集

- `OpenAICompatAdapter` 在每次 `/v1/chat/completions` 200 响应时读取 `usage` 字段，累加到 `self.usage = {calls, prompt_tokens, completion_tokens, total_tokens}`（`usage` 缺失时按 0 计，不报错）。
- 四条链路各自在 `finally` 中记录一次耗时样本（`deque(maxlen=100)`，内存滚动窗口）：`intent`（意图解析）、`qa`（问答）、`summary`（操作摘要改写）、`query`（查询结论改写）。
- `describe()`（即 `GET 127.0.0.1:8002/healthz` 的 `llm` 段）新增：
  - `usage`：累计 token 用量；
  - `latency_p95_ms`：各链路最近 100 次调用的 P95 时延（`{intent, qa, summary, query, ...}`，无样本为 0）。
- 现有 `stats / summary_stats / query_stats / qa_stats` 计数不变；纯规则（`NVR_LLM_PROVIDER=none`）下不产生样本与用量。

### 9.2 nvr_api 聚合端点

- `GET /api/metrics/ai`（需 admin，或具有 `CAP_CONFIG`）→ `media_client.ai_llm_stats()` 读取 `ai_agent /healthz` 的 `llm` 段并透出；`ai_agent` 不可达或超时（默认 1.5s）时返回 `available=false`，不抛错、不影响主链路。
- 前端无专属页面；排查与验收可直接 `curl -H "Authorization: Bearer <token>" http://127.0.0.1:8000/api/metrics/ai`。
- 摘要/查询结论链路：模型失败或超时时 `status` 为 `unavailable`，回执卡/表格卡显示「AI 改写未完成，已保留系统结论」，系统模板仍完整展示。

### 9.3 局限

- 用量为进程内存累计，`ai_agent` 重启清零；未按天/按会话分桶，也未落库；
- 时延为最近 100 次样本的 P95，非全量直方图；不含 nvr_api→ai_agent 的网络与排队耗时；
- 仅 OpenAI 兼容适配器上报 usage；其他适配器（若接入）需自行实现。

## 10. 洞察润色（2026-12-27 新增，F3）

用于「每日摘要」与「告警复核建议」两条读侧洞察链路。与操作摘要/查询结论同为**两段式**：确定性中文模板是事实层（唯一事实源），模型只负责把模板改写得通顺，**不得新增事实、不得声称执行动作**；失败或拒收时静默回退到模板。

### 10.1 链路与端点

- `nvr_api` → `ai_agent`：`POST /agent/insights/polish {kind: "daily"|"alerts", facts, draft, now_ms?}`（与 `/agent/summary`、`/agent/query-summary` 同构）。`ai_agent` 未启用模型或未就绪时返回 `ok=false`（`nvr_api` 回退模板并标 `status=unavailable`）。
- 响应：`{ok, text, provider, model, latency_ms, reason}`；`nvr_api` 侧封装为 `insight = {text, template_text?, mode:"template"|"llm", status:"final"|"unavailable", grounded, notice, provider, model, latency_ms}`。
- 对外端点（均在 `nvr_api`）：
  - `POST /api/insights/daily/polish`（`CAP_CONFIG`）：生成/润色当日摘要并归档到 `daily_digests`，写 `insight.daily.polish` 审计；`GET /api/insights/daily` 仍返回纯模板。
  - `POST /api/insights/alerts/advice`：在 `GET /api/insights/alerts` 的聚合结果上附加 `per_group` 建议，再整段润色；只读、不写审计。
  - `POST /api/insights/daily/push`（仅 admin）与定时调度：复用归档摘要（必要时生成），推送到 `NVR_DIGEST_WEBHOOK_URL`（未配置 `push_status=skipped`，失败 `failed`，成功 `success`），写 `insight.digest.push` 审计。
- `ai_agent` 提示词固定为 `ai_agent/conversation/insights.py` 的 `INSIGHT_POLISH_SYSTEM_PROMPT`；用户区以 `[insight_kind]` / `[insight_facts]` / `[draft]` / `[context]` 分段，事实包与草稿分开放置，便于校验与排查。

### 10.2 校验（`backend/shared/insights_guard.py`）

模型输出先经 `sanitize_summary_text` 清理，再过 `validate_insight_text(text, facts, max_chars)`，按以下顺序拒绝：

| 规则 | reason | 说明 |
|---|---|---|
| 空内容 / 超长（默认 ≤ max(200, summary_max_chars) 且硬上限 240） | `empty` / `too_long` | 不允许换行 |
| 格式违规（换行、`*`/`#`/`` ` ``/`|` 等 Markdown、列表符号） | `format` | 仅允许纯文本一句话/两句话 |
| 内部标识符（工具名如 `event.query`、字段名、JSON 片段） | `internal_identifier` | 与摘要 guard 同款源码/工具名特征 |
| 声称执行动作（`已删除…`、`已把通道改名…` 等） | `forbidden_action` | 洞察只读，任何「已执行」都不允许 |
| 过度承诺/行动语气 | `action_overclaim` | 如把建议写成已完成的处置 |
| 数字与事实不符 | `number_mismatch` | 复用 `query_guard._collect_numbers(facts)`：只允许事实中出现的数字或由其格式化的展示串 |

- 通过后 `notice` 标注「AI 润色，仅复述系统数据与建议，以明细为准」；模板模式标注「系统根据通道/事件/存储数据汇总，以明细为准」。
- 任一环节失败（模型超时、非 200、拒收、解析失败）→ `mode=template, status=unavailable`，响应仍带 `template_text` 与 `provider/model/latency_ms`，前端提示「LLM 不可用，已回退」。

### 10.3 可观测性

- `GET 127.0.0.1:8002/healthz` 的 `llm` 段新增 `insight_stats{calls, ok, failed, rejected, timeout, last_error, last_latency_ms}`，与 `stats / summary_stats / query_stats / qa_stats` 分开计数；`latency_p95_ms` 新增 `insight` 键（最近 100 次样本）。
- `GET /api/metrics/ai` 顶层同样暴露 `insight_stats`（`llm.insight_stats` 的镜像），供统一看板读取。

### 10.4 验证

- 单元测试 `tests/unit/test_ai_insights_polish.py`（5 项）：消息分段隔离；guard 各类拒收（`已删除全部录像` → `forbidden_action`、`已把通道改名为北门` → `action_overclaim`、编造数字 → `number_mismatch` 等）；适配器 `insight_stats` 独立计数与 `latency_p95_ms["insight"]`；拒收/超时后失败计数；`/agent/insights/polish` 路由在模型禁用时返回 `ok=false`。
- API 测试 `tests/api/test_insights_advice_digest.py`（3 项）：告警复核建议（确定性 + 合规润色 + 声称动作被拒收回退）、每日摘要润色/数字编造拒收/访客 403/归档历史、webhook 推送成功/skipped/失败与审计、非 admin 403、`run_due_digest` 到点执行且同日不重复。
- 真实模型下的效果与时延未单独实测记录（当前回归在 `NVR_LLM_PROVIDER=none` 下跑通，验证的是回退与契约）；启用模型后的字段与 §7/§8 同构，可按 §7.8/§8.6 的方法用 `GET /api/metrics/ai` 观察 `insight_stats`。

### 10.5 局限

- 洞察润色为「整段一段话」，不支持多段/要点列表（guard 明确拒绝 Markdown/列表）；
- 事实包只包含 `daily`/`alerts` 两类结构，新增洞察类型需要在 `ai_agent/conversation/insights.py` 与 `nvr_api/insights` 两侧扩展事实与草稿；
- 模型拒收率偏高时只会静默回退模板，暂未把拒收原因暴露到前端（仅在 `ai_agent` 日志与 `insight_stats.last_error` 可见）。
