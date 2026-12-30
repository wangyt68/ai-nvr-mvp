## 变更摘要

简述本次改动解决了什么问题，以及关键实现思路。

## 关联 Issue

Closes #

## 类型

- [ ] 功能（feat）
- [ ] 修复（fix）
- [ ] 安全加固（security）
- [ ] 文档（docs）
- [ ] 测试 / 重构 / 工具链（test / refactor / chore）

## 自检清单

- [ ] 已阅读 `CONTRIBUTING.md` 与 `CODE_OF_CONDUCT.md`
- [ ] `PYTHONPATH=backend python scripts/verify-contracts.py` 通过
- [ ] `PYTHONPATH=backend pytest -q tests` 通过（新增行为有对应测试）
- [ ] `cd frontend && npm run typecheck && npm run build` 通过（如涉及前端）
- [ ] `PYTHONPATH=backend python scripts/e2e_smoke.py` 通过
- [ ] 未破坏三条设计铁律：录像零丢帧、纵深防御、依赖可绕过
- [ ] 若涉及契约 / 权限 / 审计，已同步更新 `backend/shared/`、`sql/database.sql`、文档与测试
- [ ] 未提交 `.env`、`*.key`、`.jwt_secret`、`*.db`、日志、凭据或真实监控画面
- [ ] 已按需更新 `CHANGELOG.md`
