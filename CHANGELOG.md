# 更新日志

本项目的所有重要变更都会记录在此，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added
- 开源治理文件：`LICENSE`（Apache-2.0）、`NOTICE`、`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`、`CHANGELOG.md`。
- GitHub Actions CI：契约自检、后端全量测试、前端类型检查与构建、E2E 冒烟、脚本语法与敏感文件扫描。
- Issue / PR 模板及 `v0.1.0` 发布说明草案（`docs/releases/v0.1.0.md`）。

### Changed
- `README.md` 增加 CI 状态徽章与许可证入口。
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

[Unreleased]: https://github.com/wangyt68/ai-nvr-mvp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/wangyt68/ai-nvr-mvp/releases/tag/v0.1.0
