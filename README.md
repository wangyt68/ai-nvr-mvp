# AI-NVR MVP

[![CI](https://github.com/wangyt68/ai-nvr-mvp/actions/workflows/ci.yml/badge.svg)](https://github.com/wangyt68/ai-nvr-mvp/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](backend/requirements.txt)

> **可审计的对话式 NVR 运维台**：用一句话查询状态或操作设备，改前看得见字段级差异、改错撤得回来、事后验得了哈希链。录像零丢帧，AI 不直连数据库/设备/媒体目录，默认纯规则解析、大模型可插拔。

## 5 分钟零硬件体验

无需摄像头、GPU 或云账号。任选一种入口：

**方式一 · Docker Compose（推荐，跨平台免装 Python/FFmpeg/Node）**

```bash
docker compose up --build -d               # 构建前端+三进程+模拟 IPC，仅绑定 127.0.0.1
python scripts/demo_probe.py               # 30 秒对抗演示：8/8 实测通过
docker compose down -v                     # 停止并清理卷
```

`init` 容器会自动建库、初始化 2 路模拟通道（一楼演示西门/东门）并创建 dev 管理员 `admin / Admin@12345`（**仅 dev 栈免首登强制改密**，生产始终强制）。受限网络可加 `DOCKER_REGISTRY=<mirror>/library`，例如 `DOCKER_REGISTRY=docker.1ms.run/library docker compose up --build -d`。

**方式二 · 本机脚本（Windows Git Bash / Linux）**

```bash
python -m pip install -r backend/requirements.txt
(cd frontend && npm ci && npm run build)
bash scripts/demo.sh                       # Windows 可指定 PYTHON=/c/Python314/python
python scripts/demo_probe.py               # 30 秒对抗演示：8/8 实测通过
bash scripts/demo.sh --stop                # 停止并还原 dev 库通道 URL
```

`demo_probe.py` 依次验证：登录取 Bearer → 模拟 RTSP 签名 FLV 出图 → 提示词注入被拦 → 中风险字段级 diff 确认 → 确认执行并生成快照 → 一键撤销 → 审计哈希链校验 → 只读 MCP 5 工具。

## 效果预览

| 实时预览与 AI 助手 | 智能洞察（语义检索） |
| --- | --- |
| ![实时预览与 AI 助手](docs/screenshots/01-preview.png) | ![智能洞察语义检索](docs/screenshots/02-insights.png) |

| 审计指标看板 | 事件列表与详情抽屉 |
| --- | --- |
| ![审计指标看板](docs/screenshots/03-audit-metrics.png) | ![事件列表与详情抽屉](docs/screenshots/04-events.png) |

> 以上为真实浏览器 **1600×900** 渲染截图。dev 演示环境用 `backend/media_daemon/mock_assets/vtest.mp4` 循环提供两路错峰模拟摄像头画面；接入真实 RTSP/ONVIF 设备后同一界面即为实况视频。指标看板 M1/M2/撤销次数由后端实时复算，截图数值为拍摄时刻的真实状态。

## 它能做什么

- **一句话运维**：在 AI 助手输入「开启 1 号通道的布防规则」，系统给出结构化意图；中风险操作弹出字段级「变更前 → 变更后」确认卡，执行后可「撤销上一步」按快照恢复。
- **NVR 主链路**：实时预览、主码流 `-c copy` 录像（AI 崩溃/超时不影响录像）、HTTP Range 回放与片段下载、事件采集与处置。
- **读侧智能洞察**：自然语言语义检索（时间表达 + 事件类型同义词 + 关键词加权，无需 embedding）、智能片段导出、每日摘要润色/归档/定时推送、告警合并降噪、事件卡、只读调查 Agent、规则版本/影子回放/回滚、技能包与场景记忆。
- **可审计与可治理**：RBAC + 通道级数据范围、11 个白名单工具强类型校验、风险等级静态配置（LLM 不可自降）、高危三要素确认、审计 HMAC 哈希链与外锚、带水印 CSV 导出，以及只读 MCP 工具面（5 个只读工具）。

## 架构

| 进程 | 端口 | 职责 |
| --- | --- | --- |
| `media_daemon` | 8001 | 录像主链路、ONVIF/RTSP、HTTP-FLV、回放、事件采集 |
| `nvr_api` | 8000 | REST API + Tool Gateway（唯一裁决点）+ Agent 端点 + 同源托管前端 |
| `ai_agent` | 8002 | 注入隔离、规则解析、消歧、护栏路由、工具客户端 |

`backend/shared/` 为三进程共享唯一真源（常量、错误码、契约模型、Tool Registry、SQLite 工厂、HMAC 工具）；`sql/database.sql` 为可执行建表与种子 SQL。三条设计铁律：**录像零丢帧**、**纵深防御**（AI 不直连 DB/设备/媒体目录）、**依赖可绕过**（默认规则解析，可插拔大模型）。

## 快速开始（本地演示）

```bash
python -m pip install -r backend/requirements.txt
cd frontend && npm ci && npm run build && cd ..
cp .env.example .env          # 可选：配置大模型；首次启动 bootstrap 写入管理员 argon2id 口令
bash scripts/start-dev.sh     # 初始化 SQLite + 启动三进程（8000 / 8001 / 8002）
```

打开 **http://127.0.0.1:8000/**，使用 bootstrap 输出的管理员账号密码登录（生产首登强制改密）。前端热更新开发可改为 `cd frontend && npm run dev` → http://127.0.0.1:5173/。

常用命令：

```bash
bash scripts/stop-dev.sh                                       # 停止三进程
PYTHONPATH=backend pytest -q tests                              # 全量测试（309 passed）
PYTHONPATH=backend python scripts/e2e_smoke.py                  # 端到端冒烟（自起 8100/8101/8102，32 passed）
python scripts/load_test.py --base-url http://127.0.0.1:8000 --username admin --password '<pw>' --concurrency 4 --duration 6 --include-agent
python scripts/probe_onvif.py check --host <ip> --rtsp-port 554 --path Streaming/Channels/101 --username <u> --password <p>
bash scripts/backup.sh && bash scripts/restore.sh <backup.db> [--target <db>] [--force]
```

> Windows 下若默认 `python` 缺少后端依赖，可显式指定解释器：`PYTHON=/c/Python314/python bash scripts/start-dev.sh`。

### 模拟 RTSP / ONVIF 设备（协议联调，无需真实摄像头）

`scripts/mock_onvif_rtsp.py` 用纯标准库 + 系统 ffmpeg 启动 2 路模拟 IPC，走**真实 RTSP/1.0 over TCP（H.264 RTP）与 ONVIF SOAP** 协议，默认端口 `8554`（`/stream1`、`/stream2`）与 `8080`（`/onvif/device_service`），画面取自 `vtest.mp4` 并错峰 0s / 7s：

```bash
python scripts/mock_onvif_rtsp.py                              # 启动两路模拟 IPC
python scripts/mock_onvif_rtsp.py --configure-db               # 将 dev 库两通道 URL 指向模拟 RTSP（自动备份原值）
python scripts/probe_onvif.py discover --xaddr http://127.0.0.1:8080/onvif/device_service
python scripts/probe_onvif.py check --host 127.0.0.1 --http-port 8080 --rtsp-port 8554 --path stream1 --ffprobe
python scripts/mock_onvif_rtsp.py --reset-db                   # 还原 --configure-db 前的通道 URL
```

配合 `NVR_ENV=prod` + `NVR_MEDIA_SIGN_STRICT=1` 可完整复验「真实 RTSP → 签名 HTTP-FLV → 浏览器/ffmpeg 出图」链路。仅限受信任的本机/隔离网络，不含鉴权与 TLS，禁止暴露公网。

## 使用方式

1. **受控对话**：输入「开启 1 号通道的布防规则」→ 中风险确认卡展示前后差异 → 确认执行 → 回执卡可「撤销上一步」。
2. **只读问答**（需配置大模型）：「存储还能录多久？」「最近 24 小时移动侦测」—— 只返回信息和结论，不产生动作。
3. **智能洞察**：侧栏 `/insights` 含语义检索与片段导出、每日摘要、告警复核、事件卡、调查 Agent、技能包与记忆、规则回放 7 个标签。
4. **审计与指标**：「审计日志」查看操作链与哈希节点、M1 指令闭环成功率、M2 高危越权执行数（一票否决）、撤销次数、外锚与带水印 CSV 导出。
5. **MCP 接入**：`POST /mcp`（JSON-RPC 2.0，Bearer 登录）仅暴露 5 个只读工具，仍经 Tool Gateway 重算 RBAC 并写审计。
6. **证据层接口（P1）**：`GET /api/evidence/cameras`、`POST /api/evidence/events/search`、`GET /api/evidence/events/{id}/pack`、`POST /api/evidence/events/{id}/describe`、`GET /api/evidence/audit`（admin/operator）；适配器写入入口 `POST /api/evidence/events/ingest` 与 `POST /api/evidence/channels/{id}/catalog` 仅管理员可用。所有读取按 JWT 用户的通道数据范围在 SQL 层过滤并写审计；证据包同窗口幂等复用，`describe` 为纯只读模板。

### 大模型接入（可选，默认纯规则解析）

在 `.env` 或环境变量中设置 `NVR_LLM_PROVIDER`（`dashscope` / `deepseek` / `openai` / `ollama` / `openai_compat` / `none`）与 `NVR_LLM_MODEL`；API Key 通过 `DASHSCOPE_API_KEY` 等环境变量提供，**不写入仓库**。模型只产出结构化意图或摘要草稿，超时/不可用/与事实矛盾时静默回退确定性模板；风险等级与执行权限始终由护栏与 Tool Gateway 最终裁决。详见 `docs/06_development/LLM接入说明.md`。

## 生产部署与安全边界

Linux + systemd 主机：

```bash
sudo bash deploy/install-systemd.sh         # 创建 ai-nvr 用户、/etc/ai-nvr/ai-nvr.env、随机密钥与 systemd 单元
sudo systemctl enable --now ai-nvr.target
sudo systemctl enable --now ai-nvr-backup.timer   # 每日 02:15 备份，保留 14 天
```

容器化部署为备选（生产主推 systemd）：在宿主机预置 `0600` 密钥并显式注入独立令牌后，执行
`docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`；缺失
`NVR_GATEWAY_SERVICE_TOKEN` 或 `NVR_MEDIA_SIGN_KEY` 时 Compose 直接 fail-fast，并启用
`cap_drop: ALL`、`read_only`、`no-new-privileges`、`shm_size: 256mb`。

**生产必读**：

- 只对外暴露 `8000`；`8001` / `8002` 仅绑定 `127.0.0.1`，禁止公网监听、端口映射或反向代理外放。
- 必须显式配置独立于 JWT 密钥的 `NVR_GATEWAY_SERVICE_TOKEN`（非 dev/test 缺失时启动期 fail-fast）、三进程同值的 `NVR_MEDIA_SIGN_KEY` 与 `NVR_MEDIA_SIGN_STRICT=1`；可用 `NVR_CORS_ORIGINS` 收紧浏览器来源。轮换密钥/令牌须同步重启三进程。
- 预览依赖真实 RTSP/ONVIF 视频源：dev 演示的 `vtest.mp4` 模拟流仅用于本地体验；无摄像头时可用 `scripts/mock_onvif_rtsp.py` 走真实 RTSP/ONVIF 协议链，生产仍需接入真实摄像头并复验严格模式出图。
- 完整安全复核与放行门禁见 `docs/08_security/security_audit_and_release_gate.md`（结论：**有条件放行**，未闭环项含真实 systemd 主机实装与真实硬件摄像头验证）。

## 实测验证

> 以下为 `v0.1.0` 发布基线的实机结果；日常回归以 GitHub Actions CI 徽章为准。

- `pytest -q tests`：**309 passed**
- `agent-guard` 独立包：`pytest -q tests` **10 passed**，CLI 对抗演示 7/7 步骤通过
- `scripts/e2e_smoke.py`：**32 passed / 0 failed**
- 真实三进程严格模式压测：**4518 请求、0 个 5xx**（常规 2297 全 200；`--include-agent` 2221 中 711 个 403 均属预期限流，阈值未放宽）
- 真实浏览器 1600×900 全流程：双通道签名流预览、受控对话执行与撤销、智能洞察 7 标签、审计指标看板与哈希链、事件确认/忽略 4 路径全部通过

## 仓库结构

```text
backend/     media_daemon / nvr_api / ai_agent / shared / mock_assets(vtest.mp4)
frontend/    Vue3 + Element Plus + flv.js
sql/         database.sql（建表与种子）
scripts/     demo / demo_probe / benchmark_evidence / start-dev / stop-dev / e2e_smoke / load_test / backup / restore / probe_onvif / mock_onvif_rtsp
Dockerfile / docker-compose.yml / docker-compose.prod.yml / .dockerignore
agent-guard/ 独立可发布的 Agent 写操作护栏包（签名 diff / 快照撤销 / HMAC 三方绑定 / MCP 代理）
backend/     shared/evidence_schema.py、shared/schemas/evidence_tools.py、nvr_api/evidence/、media_daemon/device_access/gb28181.py
docs/        screenshots/、06_development/、08_security/（含 real_host_checklist.md）、support-matrix.md、releases/
tests/       api/、unit/、security/
.github/     workflows/ci.yml、workflows/release.yml、ISSUE_TEMPLATE/、PULL_REQUEST_TEMPLATE.md
```

## 开源与贡献

- 许可：**Apache-2.0**（见 [`LICENSE`](LICENSE) 与 [`NOTICE`](NOTICE)）；第三方素材与依赖声明见 `NOTICE`。
- 参与开发：见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，含开发环境、三条设计铁律与提交前检查清单。
- 安全漏洞：**请勿开公开 Issue**，按 [`SECURITY.md`](SECURITY.md) 私下报告；部署安全基线与放行门禁见 [`docs/08_security/security_audit_and_release_gate.md`](docs/08_security/security_audit_and_release_gate.md)。
- 社区规范：[`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)；版本变更：[`CHANGELOG.md`](CHANGELOG.md)；版本说明：[`docs/releases/v0.2.0.md`](docs/releases/v0.2.0.md)、[`docs/releases/v0.1.0.md`](docs/releases/v0.1.0.md)。
- 发布流程：更新 `CHANGELOG.md` 并新增 `docs/releases/<tag>.md` 后推送 `v*` 标签，`Release` 工作流会自动创建 GitHub Release；也可在 Actions 页手动触发为已有标签补建。
- 设备与协议支持矩阵：[`docs/support-matrix.md`](docs/support-matrix.md)（矩阵内可写、矩阵外只读）。
- 独立护栏包：`agent-guard/` 可将写操作裁决能力挂到任意 MCP server 或 REST 系统；本地确认面仅接受本机 Host + `X-Guard-Token`（guard-dir 下 `0600` 的 `.service_token`），并拒绝浏览器来源调用，详见 [`agent-guard/README.md`](agent-guard/README.md)。
- **无硬件可复现基准**：`python scripts/seed_benchmark_events.py --with-packs && python scripts/benchmark_evidence.py --output docs/benchmarks/latest.md`。注入 2 路 × 24h 合成标注集（`rtsp_mock` / `bench-` 前缀，幂等），只读统计误报/路/天、检索延迟、证据包哈希可验率并验审计链；**合成数据仅复现评测链路，不代表真实摄像头检出率**。真实设备复验按 `docs/support-matrix.md` 与 `real_host_checklist.md` 由部署方执行，不阻塞本地与开源使用。

## 已知边界

- 语义检索是词典 + 关键词 + 时间解析的轻量实现，非向量/embedding 检索。
- dev 演示视频为 `vtest.mp4` 模拟源；如需协议级联调，可用 `scripts/mock_onvif_rtsp.py` 提供模拟 RTSP/ONVIF IPC，真实摄像头仍需通过 ONVIF 探测与 RTSP 接入。
- `NVR_ENV=prod` 搭配占位 RTSP 地址时预览流无首帧；已用模拟 RTSP 设备验证严格模式出图，真实硬件设备仍建议上线前复验。
- systemd 部署脚本已完成沙箱演练，尚未在真实 Linux + systemd 主机实测。上线前请按 [`real_host_checklist.md`](docs/08_security/real_host_checklist.md) 逐条复验 A 组 7 条与 C 组第 13 条；门禁维持「有条件放行」。
