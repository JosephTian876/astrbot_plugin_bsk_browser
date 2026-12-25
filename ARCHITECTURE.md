# astrbot_plugin_bsk_browser — 架构与实施方案

> 版本：`v0.5.1`（13 个静态工具族 / 94 action + 8 个兼容旧工具；默认静态激活 15 个，关闭 `legacy_tools` 为 11 个且零能力损失）
> 目标协议：腾讯 BrowserSkill `bsk CLI 0.7.1` / `Protocol 2.1`
>
> 全部数字（模块行数、工具数、action 数、配置数、用例数、字符数）均为本机实测值，未估算。
> 唯一事实源是 `bsk/tools.py`（工具规格）、`_conf_schema.json` / `bsk/config.py`（配置）与 `tests/`（测试），本文若与代码冲突以代码为准。
>
> **可交互架构图**：`docs/architecture.html`（直接用浏览器打开，支持明暗主题、5 个导览视图聚焦与节点说明；静态高分预览图见 `docs/architecture.png`，结构清单见 `docs/architecture.json`）。

---

## 1. 项目目标

把本机 `bsk` CLI（腾讯 BrowserSkill，推荐 `0.7.1+`）包装成 AstrBot 的 LLM 可调用静态工具集，让机器人能操作用户已登录的真实浏览器，并在可选安装陪伴小屋时通过纯字典 CEP v2 协议暴露安全可控的能力面板与活动租约。

**核心价值**：AstrBot 现有浏览器插件多为「另开干净的无头浏览器」，无法利用用户的真实登录态。本插件复用用户日常浏览器（Chrome / Edge / Firefox BiDi）的登录态，同时把高危能力与文件边界严格关在沙箱和管理员门控之内。

明确的非目标（防止范围与安全边界失控）：
- 不默认开放 `evaluate`（任意 JS 执行）与 `upload`（本地文件上传）—— 必须由管理员显式开启，并叠加独立管理员闸/目录白名单；
- 不捆绑、不分发 `bsk` 二进制或上游源码 —— 合规红线，必须由用户自装；
- 不向外部插件（包括陪伴小屋）暴露 `web.fetch_article` 或任何面向公网 URL 的抓取服务 —— 严禁把用户已登录浏览器 Cookie 暴露到不可信网页抓取链路；
- 不支持远程（非 loopback）模式 —— `bsk` 远程模式本身不支持文件传输。

---

## 2. 硬约束（全部来自 AstrBot 4.28+ / 4.30+ 源码实证，不可违反）

| # | 约束 | 源码证据 | 违反后果 |
|---|---|---|---|
| **C1** | 插件入口必须是 `main.py`（或与目录同名的 `.py`） | `star_manager._get_modules` L301-304 | 插件根本不被发现 |
| **C2** | `@filter.llm_tool` 装饰的函数必须定义在 `main.py` | `star_manager.py` L1281-1288：仅当 `ft.handler.__module__ == metadata.module_path` 才用 `functools.partial(raw_handler, metadata.star_cls)` 绑定 `self` | 工具定义在子模块 → **拿不到 self，调用时静默失败/TypeError** |
| **C3** | 绝不定义 `__del__` | `star_manager.py` L1944-1963 是 `if "__del__" in ...: ... elif "terminate" in ...` | 定义了 `__del__` → `terminate()` **永不执行** → 子进程/会话泄漏 |
| **C4** | `terminate` / `initialize` 必须定义在插件类自己的 `__dict__` 里 | 同上，用 `cls.__dict__` 判断 | 继承来的不算，钩子不触发 |
| **C5** | 配置 schema 的 `type` 必须在 `DEFAULT_VALUE_MAP` 白名单内 | `int/float/bool/string/text/list/file/object/template_list/dict` | 非法 type → `TypeError` 插件**加载失败** |
| **C6** | `@filter.llm_tool` 的 docstring `Args:` 段是旧工具参数 schema 的唯一来源（不读函数类型注解） | `star_handler.py` L633-665 | 漏写 `Args:` → schema 为空且**静默失效**；类型名非法 → `ValueError` 加载失败 |
| **C7** | `Star.__init__(self, context, config=None)`，`config` 必须有默认值 | 框架用关键字参数调用 | 无默认值 → 无配置时实例化失败 |
| **C8** | 插件是单例，消息处理是并发 task | `metadata.star_cls` 实例化一次；`event_bus.py` `asyncio.create_task` | 多用户并发进入同一实例 → 必须按 `umo`/`user` 隔离状态 + 加锁 |
| **C9** | AstrBot 自带 Python 3.12；Windows 下 `sys.stdout.encoding = gbk` | 实机实测 | 不显式指定 UTF-8 → `UnicodeDecodeError`（在 reader 线程抛，主线程只看到 `None`） |
| **C10** | 禁止在轮中改写 `req.func_tool`（KV 缓存与 `deferred_tool_search` 不变式） | AstrBot 4.30+ `DeferredToolSession` 轮前冻结 + LLM 前缀缓存 | 轮中 `add_tool`/`remove_tool` 击穿整段对话 KV 缓存，且不会更新已冻结的延迟工具索引 |
| **C11** | 全仓产品代码零 `import logging` / `logging.getLogger` | AstrBot 插件市场自动静态审核规范 | 审核直接拒稿（即使放在 `except ImportError:` 回退分支中也会被拦截） |

---

## 3. 分层架构

**设计原则：框架耦合只允许出现在 `main.py` 一个文件里；全仓 19 个产品模块零 `import logging`；`bsk/` 核心纯逻辑包与顶层 `cep_bridge.py` 均不依赖 `astrbot`，均可脱离框架高速单测。**

日志由 `main.py` 从 `astrbot.api` 取来后**注入**（`BskService(..., logger=...)`、`BskCepBridge(..., logger=...)` → `SessionManager` / `SessionJournal` / `DaemonSupervisor`），子模块侧只声明接口（`bsk/logger.py` 的 `LoggerLike`）并提供无状态 `NULL_LOGGER` 兜底。这条设计同时满足 AstrBot 插件市场规范（C11）与分层解耦要求，并由 `tests/test_logger_injection.py` 与 `tests/test_cep_bridge.py` 的 AST 扫描静态锁死。

```
┌──────────────────────────────────────────────────────────────┐
│  顶层适配层（位于 bsk/ 之外）                                   │
│  ┌────────────────────────────────────────────────────────┐  │
│  │ main.py（2,875 行）← 唯一 import astrbot 的文件（C1/C2）  │  │
│  │ · BskBrowserPlugin(Star) 生命周期、权限门、热更新配置     │  │
│  │ · 21 个 @filter.llm_tool 薄适配 + bsk_inspect 发图流    │  │
│  │ · 从 astrbot.api 取 logger 与 StarTools 数据目录向下注入 │  │
│  └──────────────────┬───────────────────────┬─────────────┘  │
│                     │                       │ 鸭子类型桥接     │
│                     │                       ▼                │
│                     │  ┌──────────────────────────────────┐  │
│                     │  │ cep_bridge.py（1,391 行）         │  │
│                     │  │ · 顶层 MIT-Safe CEP v2 桥接       │  │
│                     │  │ · 零 astrbot/logging/私有插件导入 │  │
│                     │  │ · 8 安全项 + 3 运维动作 + 可选租约 │  │
│                     │  └──────────────────────────────────┘  │
└─────────────────────┼────────────────────────────────────────┘
                      │ 只依赖 bsk/ 公开 API
┌─────────────────────▼────────────────────────────────────────┐
│  bsk/（16,531 行 / 17 模块）← 纯逻辑层（零 astrbot、零 logging）│
│  · logger.py       (93 行)   LoggerLike 协议 + NullLogger    │
│  · paths.py       (198 行)   数据目录解析与降级（永不抛异常）  │
│  · models.py      (563 行)   数据模型（Session/Page/Shot 等） │
│  · errors.py      (871 行)   7 档退出码 + 129 项 RpcError     │
│  · config.py     (1114 行)   27 项配置强类型解析 + 框架探测   │
│  · cooperation.py (588 行)   0.4.x–0.7.1 协作控制与凭证周期   │
│  · daemon.py      (246 行)   三方版本体检 + 可选前台托管       │
│  · sandbox.py     (354 行)   纯 is_relative_to() 严格路径沙箱 │
│  · runner.py      (512 行)   异步无黑框子进程 + UTF-8 + 环境  │
│  · session.py    (2651 行)   会话隔离、并发锁、令牌启动、WAL  │
│  · pages.py       (583 行)   VOM v1/v2 与 @vom-diff 1 解析   │
│  · shots.py       (468 行)   截图唯一路径、魔数校验、自动清理 │
│  · journal.py     (450 行)   会话所有权台账（原子写+容错）    │
│  · tools.py      (3060 行)   13 静态工具族/94 action 事实源   │
│  · service.py    (3734 行)   核心业务编排                     │
│  · service_v040.py(1019 行)  0.7.1 扩展编排 Mixin             │
└──────────────────────────────────────────────────────────────┘
```

### 3.1 `bsk/tools.py` 的职责（13 个静态工具族 / 94 action 的唯一事实源）

这个模块是全部 **13 个现代静态工具族（10 个核心 81 action + 3 个选配 13 action = 94 action）** 的规格唯一事实源，全是纯函数：

| 导出 | 职责 |
|---|---|
| `TOOL_ACTIONS` | 工具名 → 该工具声明的 action 元组：`bsk_session` (10)、`bsk_page` (7)、`bsk_inspect` (9)、`bsk_plan` (2)、`bsk_ledger` (2)、`bsk_debug` (24)、`bsk_load_tools` (1)、`bsk_interact` (12)、`bsk_tabs` (6)、`bsk_assist` (8)；以及选配 `bsk_video` (6)、`bsk_record` (2)、`bsk_recipe` (5) —— 合计 **13 族 / 94 个 action** |
| `TOOL_SCHEMAS` | 工具名 → 完整 JSON Schema。全部枚举（`action`、24 项 `DEBUG_ACTIONS`、7 种 `DEVICE_PRESETS`、10 种 `PLAN_STEP_ACTIONS`、`EXTRACT_ACTION_VALUES`、`WAIT_ELEMENT_STATES` 等）均从常量派生，不手抄 |
| `TOOL_DESCRIPTIONS` | 工具名 → 精炼中文工具描述。已在 `main.py` 的 `_apply_tool_schemas()` 中同步覆写到 `tool.description`（缺失时安全保留 docstring 描述，绝不置空），彻底消除 docstring 与规格表的重复漂移 |
| `normalize_args` / `validate` | 参数归一化（兼容 `snake_case`、`camelCase` 与连字符写法）与**逐 action 校验**；失败抛 `BskToolError`，`str()` 直接输出给模型的可操作中文提示 |

**为什么这一层必须零框架依赖**：
1. 它是被覆写进框架的载荷本身，与 `main.py` 的薄适配层解耦（满足 C2）；
2. AstrBot 的 Schema 方言白名单是 `{string, number, object, array, boolean}`（不含 `integer`），所有整数语义参数统一声明为 `"number"` 并在 `validate` 中做整数性与上下界检查；
3. 94 个 action 的逐分支参数校验（含 `bsk_plan` 1–20 步嵌套步骤校验）可脱离 AstrBot 和真实浏览器高速单测。

**数据落盘位置**：由 `main.py` 通过 `StarTools.get_data_dir("astrbot_plugin_bsk_browser")` 注入 `Settings.data_dir`，由 `bsk/paths.py` 统一解析，失败逐级降级至系统临时目录，任何一步绝不抛异常。

---

## 4. 模块职责与接口契约

### 4.1 `bsk/errors.py`

退出码映射（7 档，`0–6`，对齐 `bsk 0.7.1`）：
- `0` 成功 / `1` 用户错误（含 clap 参数解析） / `2` 协议传输 / `3` 浏览器 CDP / `4` 超时 / `5` 版本不匹配 / `6` `EXIT_DIALOG_PENDING`（原生 JS 对话框挂起操作）。

除分层异常（`BskNotInstalled`、`BskTimeout`、`BskSessionGone`、`BskSessionBusy`、`BskOutcomeUnknown`、`BskProtocolError`）外，内置全量 **129 项** `RpcErrorReason` 精细中文指导（`ALL_RPC_ERROR_REASONS` / `RPC_REASON_FRIENDLY`），按 `data.reason` 精确区分协作凭证失效（10 类）、非会话类 `not_found`（9 类）、结果未知禁重试（6 类 `OUTCOME_UNKNOWN_REASONS`）、原生弹窗阻塞、Firefox 增强模式需求与本地配对需求。

### 4.2 `bsk/runner.py`

`bsk/` 中唯一与子进程打交道的模块：
1. `asyncio.create_subprocess_exec(*args)` —— 列表参数，绝不走 shell；
2. 超时包住 `communicate()`，超时先关 stdin 给 15 秒宽限再 `kill()`；
3. stdout/stderr 显式 `.decode("utf-8", errors="replace")`（满足 C9）；
4. 错误 JSON 走 stdout，clap 报错走 stderr，退出码非 0 即判失败；
5. Windows（`sys.platform == "win32"`）注入 `creationflags=subprocess.CREATE_NO_WINDOW`，彻底消除桌面端闪黑框；非 Windows 严禁传入；
6. 支持 `extra_env` 与默认透传 `BSK_SESSION_IDLE`（`idle_release_sec + 60s`），使会话最长空闲时间扩展至 3600 秒；`BskService.probe_browser()` 亦经本模块异步执行，绝不阻塞事件循环。

### 4.3 `bsk/session.py`

- `session stop <ID>` 使用位置参数（唯一例外）；绝不使用 `session stop --all`（防止误停 DSH 等外部程序的会话）；
- 每个会话键一把 `asyncio.Lock`，同会话严格串行（防 `session_busy`）；
- 会话失效按需重建（`not_found` → 重建 → 仅安全读/幂等路径重试），`session_busy` 等待 100ms 重试 1 次；
- `outcome_unknown` 禁止自动重试并置入 `uncertain` 写保护态，只放行只读操作直至 `bsk_ledger(action="resolve")` 核销或会话重建；
- `terminate()` 经 `try/finally` 释放全部受管会话。

### 4.4 `bsk/pages.py`

原生兼容 `bsk 0.7.1` 的三种页面表示：
1. **VOM v1 / VOM v2 全量树**（`@vom 1` / `@vom 2`）：解析 `@view`、紧凑状态头 `[state ... obs=oN url="..." title="..."]`、`RootWebArea` 标题、正文与 `@eN role "name"` 及 VOM v2 方括号注解（`[→ host]` / `[field: "..."]` / `[ctx: ...]`）；
2. **VOM 增量补丁**（`@vom-diff 1`）：保留 `+/-`/上下文行与新增可交互元素，不误报「页面没有可交互元素」；
3. **无变化回执**（`unchanged`）：紧凑提示沿用现有元素编号。

### 4.5 `bsk/shots.py`

- 唯一绝对路径（`<shots>/<session_id>/<ts>_<nonce>.png`），并发互不覆盖；
- 三重校验：文件存在、字节数匹配 `byte_size`、前 8 字节魔数识别（兼容 Chromium 请求 png 返回 JPEG）；
- 定期自动清理（保留最新 50 张并删除超过 1 天的旧图）。

### 4.6 `bsk/config.py`

- 将任意原始 dict 收敛为强类型 `Settings`（27 项用户配置 + 1 项注入 `data_dir`），永不抛异常；
- `read_framework_tool_timeout()` 读取宿主 `tool_call_timeout` 用于超时钳制；
- `read_framework_tool_schema_mode()` 按会话 UMO 探测宿主 `tool_schema_mode`（按优先级兼容 AstrBot 4.30+ `agent.config.misc.tool_schema_mode`、`agent_runner.config.misc.tool_schema_mode` 与旧版 `provider_settings.tool_schema_mode`）。

### 4.7 `bsk/logger.py` 与 `bsk/paths.py`

- `LoggerLike` 协议（`debug`/`info`/`warning`/`error`/`exception`，惰性 `%`-格式化）+ 无状态 `NULL_LOGGER`；
- `resolve_data_dir()` / `default_journal_path()` / `default_shot_dir()` 统一解析插件数据目录并在不可用时静默降级至 `<系统临时目录>/astrbot_bsk_browser`。

### 4.8 `bsk/cooperation.py`

纯函数实现 `bsk 0.4.x / 0.5.0 / 0.7.1` 协作控制协议：
- 自动探测 `bsk cooperate` 能力，按 `none` / `targeted` / `strict` / `strict_bootstrap` 分类命令；
- 严格提取 `cooperate sync` 顶层 `observation_id`（绝不误用嵌套字段）；
- 兼容 `0.7.1` 非共享 Agent Window 标签页免 `--observation` 放宽规则与旧版 `bsk <= 0.3.3` 零开销回退。

### 4.9 `bsk/sandbox.py`

全路径边界只使用 `Path.resolve().is_relative_to(...)` 真实规范化路径包含判断（不做易绕过的黑名单字符串匹配），同时收敛外部文件名防路径穿越与 Windows 保留设备名：
- **上传**（`uploads/` + `allowed_upload_dirs` 白名单，且受 `enable_upload=False` 默认门控）；
- **下载**（强制落盘 `downloads/<session>/` + `verify_download_size` 体积上限 + 自动清理）；
- **离线观察**（`--save-full` 与 `bsk_inspect(view)` 严格限定在 `observations/` 内，防任意文件读取）；
- **录屏与轨迹**（分别限定在 `videos/` 与 `traces/`）。

### 4.10 `bsk/daemon.py`

- `check_version_health()`：比对 `cli_version`、`daemon_version`、`extension_version`、`version_skew_browsers`、`last_protocol_mismatch` 与 `local_auth`，生成具体中文排查建议；
- `DaemonSupervisor`：仅在 `manage_daemon=True` 时启用；先以 `BSK_AUTO_START=0` 探测是否已有外部 daemon，已有则不接管、卸载时绝不误关外部进程；仅回收本实例自行拉起的前台 daemon。

### 4.11 `bsk/service_v040.py`

`_V040ServiceMixin` 承担 `bsk 0.7.1` 扩展编排（`open_url`、`sync_page`、`browsers_info`、`browser_enhance`、`run_plan`、`run_step`、`read_dom`、`extract_data`、`view_observation`、`dialog`、`operation`、`ledger`、`wait_for_element`、`wait_ms`、`video`、`record`、`recipe`、`cli_version`、`ensure_daemon`），避免 `bsk/service.py` 无限膨胀。

### 4.12 `cep_bridge.py`（顶层独立适配层）

位于仓库顶层（独立于 `bsk/`），实现陪伴小屋 CEP v2 通用能力桥接（`BskCepBridge`）：
- **零外部/框架耦合**：AST 测试钉死零 `astrbot`、零 `logging`、零 `astrbot_plugin_private_companion`、零 `subprocess` 导入；
- **启动顺序无关**：`initialize()` 主动探测一次 + 提供 `on_companion_cep_ready(extension_api)` 零轮询就绪钩子 + `terminate()` 幂等注销面板与全部租约；
- **严格安全红线**：
  1. 绝不注册 `web.fetch_article` 或任何公网抓取服务提供方；
  2. `get_status()` 严格同步、零子进程阻塞，脱敏移除本机绝对路径与 Markdown 标记；
  3. 仅开放 8 项安全运行参数热更新（经 `save_config()` 持久化并支持异常回滚），原子拒绝 10 项高危/路径键；
  4. 提供 3 项安全运维动作（`probe_status` / `reap_idle` / 带二次确认的 `release_all`）；
  5. 可选 `activity_lease` 默认 fail-closed，未授权时 O(1) 静默无操作。

---

## 5. 关键设计决策

### D1–D5：注册路径、权限门、独立 `evaluate`、会话键与中文错误

- **D1**：采用 `@filter.llm_tool` 注册（由框架维护 handler 与 `self` 绑定），再于 `initialize()` 覆写完整 schema 与描述（见 D8）。
- **D2**：默认 `admin_only=true` + 可选 `allowed_users`，与 AstrBot 原生 `tool_permissions` 取严；纯只读自查（`bsk_session(list/status/browsers)` 与 `bsk_status`）放行非管理员。
- **D3 / D7**：`bsk_evaluate` 独立成工具、默认关闭（`enable_evaluate=false`）、独立强制管理员（`evaluate_require_admin=true` 排在 `_denied()` 之前，盖过 `admin_only=false` 与白名单）。JS 抛错时 `bsk` 返回 `exit=0` + `ok: false`，必须由 `service.evaluate()` 显式检查 `evaluation.ok`。
- **D4**：会话键默认 `umo`，可选 `user`（`{umo}#u{sender}`），三级兜底提取。
- **D5**：全部异常在 `main.py` 收敛成模型可行动的中文提示，绝不向框架抛裸堆栈。

### D6：超时采用「取较大值 + 框架上限钳制」

```
最终超时 = min( max(内置下限, command_timeout_sec), 框架上限 - 5s )
整页截图：内置下限换成 settings.fullpage_timeout_sec（默认 120，范围 30–600）
```

| 命令 | 内置下限 |
|---|---|
| `status` / `browsers` / `session list` / `console` / `network` | 5s |
| `session request --help` / `cooperate --help` | 10s |
| `observe` | 15s |
| `cooperate sync` | 20s |
| `session start` / `session request prepare/claim/cancel` / `screenshot` 视口 | 30s |
| `navigate` / `open` / `evaluate` | 45s |
| `video` | 60s |
| `plan` / `record` / `recipe` / `browser_enhance` | 120s |
| `screenshot --full-page` | `fullpage_timeout_sec`（默认 120s，可调 30–600s） |

框架上限读取自 `agent_runner.config.misc.tool_call_timeout`（默认 120s），自动留 5s 余量以确保超时时由插件返回中文提示。实测长页面整页截图仅 ~11s，默认配置已有约 10 倍余量。

### D8：13 个静态工具族的覆写管线

在 `initialize()` 中执行 `_apply_tool_schemas()`：
1. 先过纯标准库 `_schema_is_sane()` 预检（拦截非法类型、`integer`、空 `properties` 及嵌套结构错误，避免污染全机器人每条普通消息）；
2. 将 `bsk/tools.py` 的 `TOOL_SCHEMAS` 深拷贝覆写至 `tool.parameters`，同时将 `TOOL_DESCRIPTIONS` 覆写至 `tool.description`；
3. 回读校验 `action.enum` 确认写入成功；
4. 所有现代工具 handler 统一采用 `(self, event, **kwargs)` 签名，由 `bsk/tools.py` 纯函数做统一归一化与逐 action 校验；
5. **`bsk_inspect` 升级为异步生成器**：对非 `screenshot` 动作单次 `yield await self._dispatch(...)`，对 `screenshot` 且 `send_to_user=true` 时先 `yield event.image_result(payload.path)` 再 `yield` 文本摘要。

### D9：分层工具开关与实测开销

| 配置 | 静态激活数 | Google | Anthropic | OpenAI |
|---|---|---|---|---|
| 全部打开（13 静态 + 8 旧） | 21 | 34673 | 34870 | 35414 |
| `legacy_tools=true` + `legacy_fringe_tools=true`（10 核心 + 8 旧） | 18 | 31214 | 31405 | 31853 |
| **默认**（`legacy_tools=true`、fringe 关、3 选配关） | **15** | **29273** | **29392** | **29792** |
| **推荐精简**（`legacy_tools=false`，10 核心 + `bsk_evaluate`，零能力损失） | **11** | **27642** | **27653** | **27989** |
| 精简 + 3 选配全开（13 静态 + `bsk_evaluate`） | 14 | 31101 | 31118 | 31550 |

- 停用未开启的旧工具与选配工具直接修改运行期 `tool.active = False`（不调用框架持久化停用 API，避免污染全局 SharedPreferences）；
- 自 v0.4.0 起 `legacy_tools=false` 彻底零能力损失（诊断与发图均已合入核心工具）。

### D10：与 DSH（`dsh-plugin-browserskill`）的有意差异

| 项 | DSH | 本插件 | 理由 |
|---|---|---|---|
| `request_id` / 可恢复启动 | 模型可传参数 | **插件内部驱动**（`enable_request_id`） | 恢复路径的正确性不应依赖模型记忆一次性令牌（见 D12） |
| `current` 会话回退 | `stop` 后回退到最近 active 会话 | **不回退** | 防止关掉 A 后误操作用户未意识到的会话 B |
| SSE 实时侧边栏 UI | 有 | **由可选 CEP v2 能力面板替代部分运维视图** | AstrBot 无 DSH 原生侧边栏路由，通过 `cep_bridge.py` 零侵入挂载陪伴小屋面板 |
| `lazyTools` 轮中加载 | 动态注册 | **100% 启动期静态确定性注册** | 零轮中 `func_tool` 修改，保护 LLM KV 前缀缓存并兼容 AstrBot `deferred_tool_search`（见 D11） |
| `bsk_evaluate` | 不暴露 | **独立保留**（双闸门控） | 兼容既有能力，风险由 `enable_evaluate` + `evaluate_require_admin` 严格隔离 |
| 截图发图与整页截图 | 仅常规发图 | **`bsk_inspect(screenshot)` 支持 `full_page` + `send_to_user`** | v0.4.0 彻底消除早期的功能回退点 |

### D11：启动期静态确定性注册与 KV-Cache 保护（v0.3.3+ 延续至 v0.5.0）

- 全部 13 个静态工具族 + 8 个旧工具的 `active` 状态在 `initialize()` 一次性静态决定，对话运行期**零 `req.func_tool.add_tool/remove_tool`**（由 `tests/test_kv_cache_static_tools.py` AST 守卫锁死）；
- `bsk_debug` 保持静态激活，在 AstrBot `tool_schema_mode="deferred_tool_search"` 下原生落入冻结延迟索引池（线协议前缀 0 额外开销），常规模式下整段会话前缀字节稳定可缓存；
- `bsk_load_tools` 保持纯只读引导入口；`bsk_video`/`bsk_record`/`bsk_recipe` 同样在启动期按配置静态开关。

### D12：可恢复启动（`enable_request_id`）

```
写前落盘令牌 → session request <令牌> --prepare → session start --request-id <令牌> → --claim
```

核心不变式：**绝不带着 `--request-id` 发出 `start` 却没有持久化的令牌**。`start` 或 `--claim` 异常时凭令牌 `--cancel`，未确认关闭前保留台账记录供下次启动 `recover_orphans()` 兜底。

### D13：0.7.1 选配静态扩展与路径沙箱治理（v0.4.0 新增）

- `bsk_video`、`bsk_record`、`bsk_recipe` 均作为独立静态工具注册，默认在 `initialize()` 置 `active=False` 以免污染日常工具上下文；
- 所有涉及本机文件读写的能力（`upload` / `download` / `save_full` / `view` / `video` / `record`）强制通过 `bsk/sandbox.py` 真实路径归一化包含校验，绝不信任模型传入的任意路径。

### D14：陪伴小屋 CEP v2 顶层桥接（v0.5.0 新增）

- 刻意将 `cep_bridge.py` 置于仓库顶层而非 `bsk/` 内，保持 `bsk/` 纯浏览器领域边界洁净；
- 全部跨插件协议走纯字典 + 鸭子类型 `extension_api`，保持独立双许可 `MIT OR AGPL-3.0-or-later` 零传染；
- 快捷设置白名单仅限 8 项安全运行参数，并支持内存回滚，确保 `save_config()` 失败时不产生脏状态。

---

## 6. 测试策略

分四层 + 专项验证脚本。前两层与专项静态核验无需浏览器。

| 层 | 范围 | AstrBot | 浏览器 | 脚本 |
|---|---|---|---|---|
| L1 单元测试 | `bsk/*` 与 `cep_bridge.py` 纯逻辑：错误映射（129 项）、VOM v1/v2/diff 解析、27 项配置校验、截图魔数、会话状态机与可恢复启动、协作控制协议、路径沙箱、版本体检与前台托管、13 工具族 / 94 action 校验、KV 缓存 AST 守卫、logger 注入 AST 守卫、CEP v2 桥接安全与生命周期 | ❌ | ❌ | `tests/test_*.py`（**934 个用例**，`unittest` / `pytest` 口径） |
| L2 契约测试 | 真实 AstrBot 环境 import `main.py`、21 个工具注册成功、docstring/schema 合法、硬约束满足 | ✅ | ❌ | `tests/verify_astrbot_contract.py` |
| L3 服务层集成 | 真实调用 `bsk`：开→导航→读→截图→关，含并发与会话重建 | ✅ | ✅ | `tests/verify_integration.py` |
| L4 工具层端到端 | 直接 await `main.py` 工具函数，验证权限门、参数校验、异步发图生成器与异常包装 | ✅ | ✅ | `verify_tools_e2e.py`、`verify_logs_tool.py`、`verify_evaluate_gate.py`、`verify_new_tools_real.py` |

核心离线专项核验脚本（发布前必跑）：
- `tests/verify_config_consistency.py`：27 项 `_conf_schema.json` 与 `bsk/config.py` 默认值一致性校验；
- `tests/verify_legacy_groups.py`：核心静态工具 × `legacy_tools` × `legacy_fringe_tools` 四组合真实注册数（18 / 15 / 11 / 11）与 `bsk_debug`/`bsk_evaluate` 静态注册不变式（37 项）；
- `tests/verify_compliance.py`：法律/商标/许可/安全红线核验（26 项）；
- `tests/verify_release_ready.py`：元数据、架构约束、打包体积（< 4MB、单文件 < 1MB）、工作区卫生与面向用户文案无 Markdown 标记（38 项）；
- `tests/verify_privacy.py`：隐私与凭据扫描（含 `--selftest` 自检）。

运行方式（仓库根目录）：

```powershell
python -m unittest discover -s tests
python -m pytest tests/ -q
python tests/verify_config_consistency.py
python tests/verify_legacy_groups.py
python tests/verify_compliance.py
python tests/verify_release_ready.py
python tests/verify_astrbot_contract.py
```

**强制卫生约束**：所有 import `astrbot` 的测试脚本必须在 import 前调用 `os.environ.setdefault("ASTRBOT_ROOT", ...)`，防止在仓库目录就地生成含主配置的 `data/cmd_config.json`（已由 `verify_release_ready.py` AST 静态拦截）。

### 6.1 已修复的真实缺陷（回归测试守护，勿回退）

1. stdin 提前关闭导致 `BSK_CANCEL_ON_STDIN_CLOSE=1` 误取消（`test_runner.py`）；
2. Windows GBK 解码多语言页面崩溃（`test_runner.py::TestEncoding`）；
3. VOM `@eN` 前缀丢失（`test_pages.py`）；
4. 截图两层子目录清理失效（`test_shots.py`）；
5. 硬编码超时忽略 `command_timeout_sec`（`test_service.py`）；
6. 多浏览器静默随机选（`verify_browser_ambiguity.py`）；
7. 启动超时留下永久孤儿浏览器窗口（`test_session.py` + D12）；
8. `probe_browser` 同步阻塞事件循环（`test_service.py` + `test_logger_injection.py`）；
9. Windows 桌面端闪现控制台黑框（`test_runner.py::TestWindowsNoConsoleWindow`）；
10. 轮中 `req.func_tool.add_tool` 击穿 LLM KV 前缀缓存与 `deferred_tool_search` 不兼容（`test_kv_cache_static_tools.py`）；
11. 关闭 `legacy_tools` 丢失诊断与直发截图能力（`test_v040_upgrade.py`）。

---

## 7. 版本控制与许可

- 仓库根即插件根目录，便于直接安装进 `data/plugins/astrbot_plugin_bsk_browser/`；
- 分支模型：`main` 为稳定分支，功能与文档改动在独立 `feat/*` / `fix/*` 分支开发，遵循 Conventional Commits；
- 协议：`MIT OR AGPL-3.0-or-later` 双许可 —— `LICENSE` 仅放纯 MIT 全文（确保 GitHub licensee 正确识别），`LICENSE-AGPL` 放完整 AGPL-3.0 全文，双许可声明在 `README.md` 第 12 节；
- 商标纪律：插件名固定为 `astrbot_plugin_bsk_browser`，严禁使用 "BrowserSkill" 作为产品名或展示名。

---

## 8. 合规清单（发布前逐条自检）

- [x] 不包含 `bsk` 二进制或浏览器扩展
- [x] 不复制 Tencent/BrowserSkill 的任何源码 / schema / SKILL.md
- [x] 不复制 AstrBot 或其他第三方插件源码
- [x] 全仓 19 个产品 `.py` 文件零 `import logging` / `logging.getLogger` / 裸 `print()`
- [x] `LICENSE` 为纯 MIT 全文、`LICENSE-AGPL` 为完整 AGPL-3.0 全文、双许可声明在 README §12
- [x] README 含：第三方非官方集成声明、致谢 Tencent/BrowserSkill、隐私与安全提醒、已知限制
- [x] 仓库公开（满足 AGPL §13）

---

## 9. 交付物与运行期数据

```
astrbot_plugin_bsk_browser/
├── main.py
├── cep_bridge.py
├── bsk/
│   ├── __init__.py
│   ├── config.py
│   ├── cooperation.py
│   ├── daemon.py
│   ├── errors.py
│   ├── journal.py
│   ├── logger.py
│   ├── models.py
│   ├── pages.py
│   ├── paths.py
│   ├── runner.py
│   ├── sandbox.py
│   ├── service.py
│   ├── service_v040.py
│   ├── session.py
│   ├── shots.py
│   └── tools.py
├── docs/
│   ├── architecture.png     # 2x 高分静态架构图（README 顶部预览）
│   ├── architecture.html    # 可交互架构图（明暗主题 + 5 导览视图 + 节点详情）
│   └── architecture.json    # v0.5.0 架构结构清单
├── tests/
├── metadata.yaml
├── _conf_schema.json
├── requirements.txt         # 空（纯标准库）
├── LICENSE
├── LICENSE-AGPL
├── logo.png
├── README.md
├── CHANGELOG.md
├── ARCHITECTURE.md
└── .gitignore
```

**运行期数据**（不进版本库，位于 AstrBot 插件数据目录 `data/plugin_data/astrbot_plugin_bsk_browser/` 下）：

```
data/plugin_data/astrbot_plugin_bsk_browser/
├── sessions.json            # 会话所有权台账（跨重启精确回收）
├── shots/                   # 截图（按会话分子目录，自动清理）
├── downloads/               # 网页下载安全沙箱（按体积上限与时间清理）
├── uploads/                 # 默认允许上传的白名单目录
├── observations/            # --save-full 与 bsk_inspect(view) 离线观察目录
├── videos/                  # bsk_video 录屏导出目录
└── traces/                  # bsk_record 操作录制轨迹目录
```
