# AGENTS.md

面向协作者与编码助手的精简开发说明（`astrbot_plugin_bsk_browser`）。

## 常用验证命令

```bash
git diff --check
python tests/verify_privacy.py --selftest
python tests/verify_privacy.py
python tests/verify_release_ready.py
python -m pytest -q
```

## 测试建议

- 优先复用现有测试；修 Bug 补 1 个精准回归用例，新功能补 1–3 个核心行为测试。
- 涉及管理员权限边界、上传/下载沙箱、journal 恢复或进程超时清理时按具体风险补齐测试；请勿写凑数 mock 或削弱既有断言。

## 仓库约定

- 只改本次任务相关文件，避免无关格式化或大改；不要提交 `*_SUMMARY.md`、`REPORT.md`、`data/`、`runtime/`、`shots/`、`test-reports/` 等产物。
- 严禁提交真实浏览器 `instance_id`、Cookie、密钥或本机绝对路径（`tests/verify_privacy.py` 需保持 0 命中）。
- 保持 `tests/verify_release_ready.py` 架构与合规红线：不捆绑 `bsk` 二进制、保持 `MIT OR AGPL-3.0-or-later` 双许可（`LICENSE` 保留纯 MIT 全文）、全仓零 `logging`/`__del__`/`eval`/`exec`/同步 HTTP、仅 `main.py` 导入 `astrbot`、所有导入 `astrbot` 的测试先钉住 `ASTRBOT_ROOT`。
