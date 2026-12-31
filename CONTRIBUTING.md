# 参与贡献

感谢你考虑为 AI-NVR 做贡献。这是一个「录像优先、AI 受控、全链路可审计」的 NVR 项目，任何改动都必须以不破坏这三条设计铁律为前提：

1. **录像零丢帧**：`media_daemon` 的录像主链路不得依赖 `ai_agent` 或任何 LLM 调用；AI 崩溃/超时不能影响录像与回放。
2. **纵深防御**：`ai_agent` 不直连数据库、设备或媒体目录；所有写操作必须经 `nvr_api` 的 Tool Gateway 唯一裁决，RBAC 与通道级数据范围在数据库重算，风险等级静态配置，LLM 不可自降。
3. **依赖可绕过**：默认规则解析可用，大模型只是可选增强；模型超时、不可用或与事实矛盾时回退确定性模板。

## 开发环境

- Python 3.11+（本地 3.13 已验证）、Node.js 20+、npm、系统 `ffmpeg` / `ffprobe`
- 可选：真实 RTSP/ONVIF 摄像头；无设备时可用 `scripts/mock_onvif_rtsp.py` 提供模拟 IPC

```bash
python -m pip install -r backend/requirements.txt
cd frontend && npm ci && npm run build && cd ..
cp .env.example .env
bash scripts/start-dev.sh
```

打开 http://127.0.0.1:8000/，使用 bootstrap 输出的管理员账号登录。停止服务：`bash scripts/stop-dev.sh`。

## 提交前必须通过的检查

```bash
PYTHONPATH=backend python scripts/verify-contracts.py       # 三进程可导入 / TOOL_REGISTRY 唯一真源 / 建表 SQL
PYTHONPATH=backend pytest -q tests                          # 单元 + API + 安全测试
cd frontend && npm run typecheck && npm run build           # TypeScript + 前端构建
PYTHONPATH=backend python scripts/e2e_smoke.py              # 端到端冒烟（自起 8100/8101/8102）
(cd agent-guard && python -m pytest -q tests)               # 独立写操作护栏包
bash scripts/demo.sh && python scripts/demo_probe.py        # 零硬件一键演示 + 30 秒对抗探针
docker compose config -q && docker build -t ai-nvr:local .  # 可选：Docker 镜像与编排校验
bash -n scripts/*.sh deploy/*.sh
```

CI（`.github/workflows/ci.yml`）在每次 PR 与 push 到 `main` 时运行以上检查；本地通过后再提 PR 可以省去来回。

## 变更约定

- 提交信息遵循 Conventional Commits：`feat:` / `fix:` / `docs:` / `test:` / `refactor:` / `chore:` / `security:`。
- 一个 PR 只做一件事；涉及契约（API 返回体、错误码、`TOOL_REGISTRY`、数据库表结构）的改动，必须同步更新 `backend/shared/` 唯一真源、`sql/database.sql` 与对应测试。
- **禁止提交**：`.env`、`.audit_hmac.key`、`backend/.jwt_secret`、`*.db`、`logs/`、`data/`、`dev_media/`、`frontend/dist/`、`node_modules/`、API Key 或真实设备凭据。若误提交密钥，立即按 `SECURITY.md` 处理并轮换，不要只靠后续提交覆盖。
- 新增高危操作必须走高危 GUI 入口，并补充审计哈希链与 M2 越权测试。
- 安全加固项详见 `docs/08_security/security_audit_and_release_gate.md`；未闭环项不得在 PR 中放宽。

## 扩展点与社区贡献路径

项目刻意把「稳定内核」与「可插拔扩展」分开，以下是收益最高的贡献方向：

| 扩展点 | 契约位置 | 如何贡献 |
|---|---|---|
| **Event/Device Adapter** | `backend/media_daemon/device_access/base.py` `DeviceSource`；国标/存量归一化见 `gb28181.py` + `backend/shared/evidence_schema.py` | 新增厂商协议或检测模型适配器，只把结果归一为 `events_v2` 统一事件类型；**读不到当前态就不开放写** |
| **Evidence Tool Pack** | `backend/shared/schemas/evidence_tools.py` `EVIDENCE_TOOL_REGISTRY` | 新增只读/提案工具，保持与 `TOOL_REGISTRY=11` 隔离，补强类型入参、通道级范围与 `evidence.<tool>` 审计 |
| **Guard Adapter / tools.toml** | `agent-guard/agent_guard/adapters/base.py`、`agent-guard/tools.toml` | 实现 `read_state / apply / restore` 三个方法即可给新系统加护栏；配套 `tests/test_agent_guard.py` |
| **Skill Pack / 场景记忆** | `backend/nvr_api/skills/service.py` 种子场景 | 新增周界/消防通道类只读巡检清单与反馈闭环 |
| **对抗语料与公开基准** | `tests/security/test_adversarial_corpus.py`、`scripts/benchmark_evidence.py` | 补充中英文注入样本、误报/路/天、检索延迟与算力成本的可复现基线 |
| **支持矩阵** | `docs/support-matrix.md` | 实机复验后更新厂商 × 型号 × 固件 × 可读/可写/可撤销矩阵，附命令与输出 |

**Good first issues 建议**：补一条厂商事件类型映射、增加一个 `tools.toml` 示例适配器、扩充对抗语料、完善 `docs/support-matrix.md` 的实机证据。所有新增能力默认只读，写能力须先证明「当前态可读 + 快照可回滚 + 审计可验」。

## 报告问题与提出想法

- 缺陷与需求请使用对应 Issue 模板，尽量提供可复现步骤、环境版本、日志（脱敏）与预期行为。
- 涉及安全漏洞时**不要开公开 Issue**，按 `SECURITY.md` 私下报告。
- 参与讨论请遵守 `CODE_OF_CONDUCT.md`。

## 许可

提交即表示同意你的贡献以本仓库 `LICENSE`（Apache-2.0）授权发布；请确保你有权提交相应代码或素材，且第三方素材的许可与 Apache-2.0 兼容。
