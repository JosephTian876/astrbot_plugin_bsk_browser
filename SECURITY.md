# Security Policy / 安全策略

## 支持的版本

当前仅对 `main` 分支及最新发布版本提供安全修复。

## 如何报告安全漏洞

本插件会操控用户已登录的真实浏览器，涉及管理员权限校验、文件上传/下载沙箱路径限制与 `enable_evaluate` 等高危边界。如发现安全漏洞，请**不要**在公开 Issue 或 Pull Request 中披露细节。

请通过 GitHub Private Security Advisory 私密上报：

- https://github.com/JosephTian876/astrbot_plugin_bsk_browser/security/advisories/new

上报时请尽量包含复现步骤、影响范围与受影响版本，切勿附带真实 Cookie、账号凭据或生产 Token。

## 公开反馈脱敏提醒

在公开 Issue / PR 提交日志或截图前，请务必移除或脱敏浏览器 Cookie、Authorization Token、私网地址、本机路径、真实 `instance_id`、管理员账号与网页隐私截图。
