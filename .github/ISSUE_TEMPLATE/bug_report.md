---
name: 缺陷报告
about: 报告可复现的功能、安全或非预期行为问题（安全漏洞请勿用此模板）
title: "[Bug] "
labels: bug
assignees: ''
---

## 问题描述

用一两句话说明发生了什么、预期是什么。

## 复现步骤

1. 环境与启动方式（`bash scripts/start-dev.sh` / systemd / Docker）
2. 具体操作步骤或请求（请脱敏账号、IP、密钥与监控画面）
3. 实际结果
4. 预期结果

## 环境与日志

- 版本 / 提交哈希：
- OS 与 Python / Node / ffmpeg 版本：
- 是否配置大模型（`NVR_LLM_PROVIDER`）：
- 相关日志片段（已脱敏，必要时附 `/healthz` 结果）：

## 影响面

- [ ] 影响录像主链路（零丢帧铁律）
- [ ] 影响权限 / 审计 / Tool Gateway
- [ ] 影响前端界面或体验
- [ ] 其他

> 安全漏洞（越权、认证绕过、审计篡改、密钥泄露等）请改用 GitHub 私密漏洞报告，不要在此公开细节，详见 `SECURITY.md`。
