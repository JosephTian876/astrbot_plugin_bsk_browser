感谢贡献！本仓库采用 [MIT](https://github.com/JosephTian876/astrbot_plugin_bsk_browser/blob/main/LICENSE) OR [AGPL-3.0-or-later](https://github.com/JosephTian876/astrbot_plugin_bsk_browser/blob/main/LICENSE-AGPL) 双许可，提交 PR 即表示同意按该协议共享你的改动。常用命令与仓库约定可参考 [AGENTS.md](https://github.com/JosephTian876/astrbot_plugin_bsk_browser/blob/main/AGENTS.md)。

## 改动说明

<!-- 简述解决了什么问题或新增了什么功能，如有相关 Issue 可写 Fixes #123。 -->

## 验证情况

- [ ] `git diff --check`
- [ ] `python tests/verify_privacy.py --selftest` 与 `python tests/verify_privacy.py`
- [ ] `python tests/verify_release_ready.py`
- [ ] `python -m pytest -q`

## 隐私与兼容（可选）

- 是否涉及 `_conf_schema.json` / 工具参数 / Windows 与 Linux 平台差异：
- 确认未包含真实 `instance_id`、Cookie、密钥或本机路径，且未捆绑 `bsk` 二进制文件。
