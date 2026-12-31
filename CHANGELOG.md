# 更新日志

本项目的所有重要变更都会记录在此，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added
- GitHub Actions `Release` 工作流：推送 `v*` 标签（或手动触发指定标签）自动创建 GitHub Release，正文取自 `docs/releases/<tag>.md`，缺失时回退自动生成；已存在则跳过。

### Fixed
- CI 后端作业先构建 `frontend/dist`，让同源托管相关用例真实运行；对应 3 条用例补充 `skipif`，未构建前端时本地跳过而非失败。
- CI 后端与 E2E 作业显式安装 `ffmpeg`（GitHub `ubuntu-latest` 镜像不再预装），修复 3 条依赖 `ffmpeg/ffprobe` 的单测在 CI 上 `FileNotFoundError`；对应单测补充 `skipif`，本地缺少二进制时跳过而非失败。
- `verify-contracts.py` 路由断言兼容 FastAPI 0.170+ 的惰性 `_IncludedRouter` 路由包装（CI 用最新依赖时误报路由未挂载）。
- `agent-guard` 测试依赖补齐 `httpx`（`TestClient` 运行本地服务边界测试所需），修复隔离环境测试失败。

## [0.2.0] - 2027-01-01

> 定位：**本地可完整体验与评估的公开版本**；生产上线仍需按 `docs/08_security/real_host_checklist.md` 在真实主机与摄像头复验。

### Added
- 开源治理文件：`LICENSE`（Apache-2.0）、`NOTICE`、`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`、`CHANGELOG.md`、`agent-guard/LICENSE`。
- GitHub Actions CI：契约自检、后端全量测试、前端类型检查与构建、E2E 冒烟、agent-guard 独立包测试与对抗演示、Docker 构建（含 prod compose 叠加校验）、脚本语法与敏感文件扫描。
- Issue / PR 模板及版本发布说明（`docs/releases/v0.1.0.md`、`docs/releases/v0.2.0.md`）。
- 零硬件一键演示：`scripts/demo.sh`（模拟 RTSP/ONVIF 双路 IPC + 三进程 + 管理员初始化，支持 `--stop` 还原）、`scripts/demo_probe.py`（30 秒对抗演示，8/8 实测通过）。
- Docker 一键部署：`Dockerfile`（多阶段构建前端 + 三进程，支持 `--build-arg REGISTRY` 切换镜像源）、`docker-compose.yml`（零硬件 demo 栈，端口仅绑定 `127.0.0.1`）、`docker-compose.prod.yml`（严格模式、独立令牌 fail-fast、`cap_drop: ALL`、`read_only`、`shm_size: 256mb`）、`.dockerignore`、`scripts/compose_init.py` 幂等初始化管理员与两路模拟通道（dev 免首登改密，生产强制）；`media_client.py` 拆分 `NVR_MEDIA_PUBLIC_URL` 解决容器内呼与浏览器签名流地址分裂。
- 独立护栏包 `agent-guard/`：声明式 `tools.toml` 静态风险、强类型入参、签名 diff、快照撤销、HMAC 三方绑定审计与只追加锚、本地服务、CLI、MCP stdio 代理、REST/Mock 适配器（10 passed）。
- P1 证据层：`device_channels` / `events_v2` / `evidence_packs` 三表与只追加/不可变触发器、`shared/evidence_schema.py` 统一事件枚举、`media_daemon/device_access/gb28181.py` 最小归一化契约、`shared/schemas/evidence_tools.py` 6 个独立工具（5 只读 + `propose_change`，与 `TOOL_REGISTRY=11` 隔离）、`nvr_api/evidence/service.py` 证据包生成与 SHA-256 链；**新增 `/api/evidence/*` REST 路由**（`GET /cameras`、`POST /events/search`、`GET /events/{id}/pack`、`POST /events/{id}/describe`、`GET /audit`；管理员专属 `POST /events/ingest` 与 `POST /channels/{id}/catalog`）。
- `docs/support-matrix.md` 设备与协议支持矩阵、`docs/08_security/real_host_checklist.md` 真实主机/摄像头复验清单、`scripts/benchmark_evidence.py` 公开可复现基准（报告输出相对路径）、`scripts/seed_benchmark_events.py` 合成标注基准集注入（无真实设备即可复现三项指标与验链，明确标注非真实摄像头数据）。

### Fixed
- 修复 `docker-compose.yml` + `docker-compose.prod.yml` 叠加失败：prod 以 `!reset` 清除对已禁用 `init`/`mock_onvif` 的依赖，`nvr_api` 仅依赖 `media_daemon` 与 `ai_agent`；CI 增加 prod overlay `config -q` 校验。
- 证据层一致性：`get_evidence_pack` 改为确定性 `pack_id` + 同窗口幂等复用，不重复插入证据包；`describe_event` 改为纯只读模板（不再写证据包、不改写 `events_v2`）；`audit_query` 真正按 `time_range` / `event_id` 过滤；`search_events` 将通道数据范围下推 SQL（越权通道返回空而非 403）并转义 `LIKE` 通配符。

### Security
- `agent-guard` 本地确认面加固：仅接受本机 Host（`127.0.0.1` / `localhost` / `[::1]`），拒绝携带 `Origin` 或非 `none` 的 `Sec-Fetch-Site` 的浏览器请求；除 `/healthz` 外必须携带 `X-Guard-Token`（guard-dir 下 `0600` 的 `.service_token`，仅 CLI/独立人类确认面读取）；审计链尾哈希改为按序索引读取，避免每次追加全表扫描。
- `README.md` 增加 CI 状态徽章、许可证入口与证据层接口说明。

### Changed
- 拆分 `nvr_api/main.py`（2125 → 约 1725 行）：读侧运营路由迁至 `nvr_api/routers/{insights_ops,incidents,investigate,rules,skills,high_risk_sim}.py`，共享辅助抽到 `nvr_api/api_deps.py`；路径与响应契约保持不变。
- 拆分 `nvr_api/tool_gateway/gateway.py`（988 → 约 895 行）：撤销逻辑迁至 `nvr_api/tool_gateway/undo_ops.py`。
- `support-matrix.md` 与 README 的测试基线更新为 309 passed；`docs/benchmarks/latest.md` 去除本机绝对路径。
- `START_HERE.md` 移除指向仓库外设计文档的死链，改为指向仓库内入口。

### Removed
- 移除过时的 `systemd/` 原型单元目录，统一使用 `deploy/systemd/`（含 OS 级加固与备份定时器）。

## [0.1.0] - 2026-12-30

首个公开版本定位为 **MVP / 有条件放行**；功能与安全验证基线如下。

### Added
- 三进程架构：`media_daemon`（8001，录像/预览/回放/事件）、`nvr_api`（8000，REST API + Tool Gateway + Agent 端点 + 同源托管前端）、`ai_agent`（8002，解析/护栏/工具客户端），`backend/shared/` 为唯一真源。
- 受控 AI Agent：11 个白名单工具、风险等级静态配置、字段级差异确认、快照撤销、提示词注入隔离、审计 HMAC 哈希链与外锚、带水印 CSV 导出、5 个只读 MCP 工具。
- 读侧智能洞察：语义检索与片段导出、每日摘要、告警降噪、事件卡、只读调查 Agent、规则版本/影子回放/回滚、技能包与场景记忆。
- 可选大模型接入（规则解析默认可用，支持 dashscope / deepseek / openai / ollama / openai_compat，超时回退确定性模板）。
- 本地演示与联调工具：`vtest.mp4` 模拟流、`scripts/mock_onvif_rtsp.py`（真实 RTSP/ONVIF 协议模拟）、`scripts/probe_onvif.py`、备份/恢复、压测与 E2E 冒烟。
- Linux systemd 部署与每日备份单元（`deploy/`），以及 4 张 1600×900 真实界面截图。

### Security
- 生产严格模式：JWT 认证、RBAC + 通道级数据范围、`NVR_GATEWAY_SERVICE_TOKEN`、媒体签名 HTTP-FLV、`NVR_CORS_ORIGINS`。
- 安全复核报告 `docs/08_security/security_audit_and_release_gate.md`：302 passed / 32 E2E / 4518 请求 0 个 5xx；结论为「有条件放行」，真实 systemd 主机与真实硬件摄像头验证待闭环。

### Known limitations
- 语义检索为词典 + 关键词 + 时间解析的轻量实现，非向量检索。
- `systemd` 主机实装与真实硬件摄像头尚未实测；`ai_agent` 服务令牌与单进程限流仍待加强。
- 详见 `README.md`「已知边界」与 `SECURITY.md`。

[Unreleased]: https://github.com/wangyt68/ai-nvr-mvp/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/wangyt68/ai-nvr-mvp/releases/tag/v0.2.0
[0.1.0]: https://github.com/wangyt68/ai-nvr-mvp/releases/tag/v0.1.0
