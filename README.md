# AI-NVR MVP

[![CI](https://github.com/wangyt68/ai-nvr-mvp/actions/workflows/ci.yml/badge.svg)](https://github.com/wangyt68/ai-nvr-mvp/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](backend/requirements.txt)

> 在传统 NVR（实时预览、录像、回放、告警、权限）之上叠加**受控 AI Agent**：用一句话查询状态或操作设备。所有写操作经 Tool Gateway 唯一裁决，可预览差异、可确认、可撤销、全链路可审计。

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
PYTHONPATH=backend pytest -q tests                              # 全量测试（302 passed）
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

### 大模型接入（可选，默认纯规则解析）

在 `.env` 或环境变量中设置 `NVR_LLM_PROVIDER`（`dashscope` / `deepseek` / `openai` / `ollama` / `openai_compat` / `none`）与 `NVR_LLM_MODEL`；API Key 通过 `DASHSCOPE_API_KEY` 等环境变量提供，**不写入仓库**。模型只产出结构化意图或摘要草稿，超时/不可用/与事实矛盾时静默回退确定性模板；风险等级与执行权限始终由护栏与 Tool Gateway 最终裁决。详见 `docs/06_development/LLM接入说明.md`。

## 生产部署与安全边界

Linux + systemd 主机：

```bash
sudo bash deploy/install-systemd.sh         # 创建 ai-nvr 用户、/etc/ai-nvr/ai-nvr.env、随机密钥与 systemd 单元
sudo systemctl enable --now ai-nvr.target
sudo systemctl enable --now ai-nvr-backup.timer   # 每日 02:15 备份，保留 14 天
```

**生产必读**：

- 只对外暴露 `8000`；`8001` / `8002` 仅绑定 `127.0.0.1`，禁止公网监听、端口映射或反向代理外放。
- 必须显式配置独立于 JWT 密钥的 `NVR_GATEWAY_SERVICE_TOKEN`（非 dev/test 缺失时启动期 fail-fast）、三进程同值的 `NVR_MEDIA_SIGN_KEY` 与 `NVR_MEDIA_SIGN_STRICT=1`；可用 `NVR_CORS_ORIGINS` 收紧浏览器来源。轮换密钥/令牌须同步重启三进程。
- 预览依赖真实 RTSP/ONVIF 视频源：dev 演示的 `vtest.mp4` 模拟流仅用于本地体验；无摄像头时可用 `scripts/mock_onvif_rtsp.py` 走真实 RTSP/ONVIF 协议链，生产仍需接入真实摄像头并复验严格模式出图。
- 完整安全复核与放行门禁见 `docs/08_security/security_audit_and_release_gate.md`（结论：**有条件放行**，未闭环项含真实 systemd 主机实装与真实硬件摄像头验证）。

## 实测验证

> 以下为 `v0.1.0` 发布基线的实机结果；日常回归以 GitHub Actions CI 徽章为准。

- `pytest -q tests`：**302 passed**
- `scripts/e2e_smoke.py`：**32 passed / 0 failed**
- 真实三进程严格模式压测：**4518 请求、0 个 5xx**（常规 2297 全 200；`--include-agent` 2221 中 711 个 403 均属预期限流，阈值未放宽）
- 真实浏览器 1600×900 全流程：双通道签名流预览、受控对话执行与撤销、智能洞察 7 标签、审计指标看板与哈希链、事件确认/忽略 4 路径全部通过

## 仓库结构

```text
backend/     media_daemon / nvr_api / ai_agent / shared / mock_assets(vtest.mp4)
frontend/    Vue3 + Element Plus + flv.js
sql/         database.sql（建表与种子）
scripts/     start-dev / stop-dev / e2e_smoke / load_test / backup / restore / probe_onvif / mock_onvif_rtsp
deploy/      systemd 单元与 install-systemd.sh
docs/        screenshots/、06_development/、08_security/、releases/
tests/       api/、unit/、security/
.github/     workflows/ci.yml、ISSUE_TEMPLATE/、PULL_REQUEST_TEMPLATE.md
```

## 开源与贡献

- 许可：**Apache-2.0**（见 [`LICENSE`](LICENSE) 与 [`NOTICE`](NOTICE)）；第三方素材与依赖声明见 `NOTICE`。
- 参与开发：见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，含开发环境、三条设计铁律与提交前检查清单。
- 安全漏洞：**请勿开公开 Issue**，按 [`SECURITY.md`](SECURITY.md) 私下报告；部署安全基线与放行门禁见 [`docs/08_security/security_audit_and_release_gate.md`](docs/08_security/security_audit_and_release_gate.md)。
- 社区规范：[`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)；版本变更：[`CHANGELOG.md`](CHANGELOG.md)；首个版本说明：[`docs/releases/v0.1.0.md`](docs/releases/v0.1.0.md)。

## 已知边界

- 语义检索是词典 + 关键词 + 时间解析的轻量实现，非向量/embedding 检索。
- dev 演示视频为 `vtest.mp4` 模拟源；如需协议级联调，可用 `scripts/mock_onvif_rtsp.py` 提供模拟 RTSP/ONVIF IPC，真实摄像头仍需通过 ONVIF 探测与 RTSP 接入。
- `NVR_ENV=prod` 搭配占位 RTSP 地址时预览流无首帧；已用模拟 RTSP 设备验证严格模式出图，真实硬件设备仍建议上线前复验。
- systemd 部署脚本已完成沙箱演练，尚未在真实 Linux + systemd 主机实测。
