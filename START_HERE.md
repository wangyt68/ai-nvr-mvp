# START_HERE — AI-NVR 开发入口

1. 先读 `README.md`（快速开始、架构与安全边界）、`CONTRIBUTING.md`（开发规范与提交前检查）、`docs/08_security/security_audit_and_release_gate.md`（安全复核与放行门禁）。
2. 所有业务代码在 `backend/`、`frontend/`，建表在 `sql/database.sql`，部署单元统一在 `deploy/systemd/`。
3. `backend/shared/` 为唯一真源：常量、错误码、契约模型、TOOL_REGISTRY、SQLite 工厂、HMAC 工具——三进程只读复用，不各自复制。
4. 三进程各自独立入口：`media_daemon.main:app`（8001）、`nvr_api.main:app`（8000）、`ai_agent.main:app`（8002）。
5. 严格模式门禁：登录认证、RBAC+通道级数据范围、审计哈希链、11 白名单工具强校验、高危三要素、提示词注入隔离——任何改动不得放宽。
6. 验收锚点：M2 高危越权=0、M3 录像零丢帧、M5 审计覆盖=100%、M8 注入拦截=100%。
7. 提交 PR 前运行 `scripts/verify-contracts.py`、`pytest -q tests`、`npm run typecheck && npm run build` 与 `scripts/e2e_smoke.py`；安全漏洞按 `SECURITY.md` 私下报告。
