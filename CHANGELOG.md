# 变更日志

本文件记录本项目的所有重要变更。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [0.7.0] - 2026-12-29

对标并超越腾讯 `BrowserSkill` 官方 `bsk mcp` 与 `dsh-plugin` Harness 升级版：解除 VOM v2 二次截断改为原生透传、交互合并同步直省整轮往返、截图同时直返视觉模型看图与 QQ 发图、联动陪伴小屋 CEP v2 角色控制徽章、单次 `open` 链路降 60%–80% 子进程开销、补齐 `recipe.save` 与 `context_valid`/`observation_valid` 状态处理，以及 Windows `os error 5` 守护自愈。全仓 100% 保持商店 Tier 3 合规红线（`0 logging / 0 print / 0 __del__`、ZIP `< 16 MiB`）。

### 新增与核心升级

- **原生 VOM v2 / `@vom-diff 1` 透传（解除 `#7` 3000 字 / 40 元素二次截断，`bsk/pages.py`、`bsk/config.py`、`bsk/service.py`）**：
  - 新增 `vom_render_mode`（默认 `native`，保留 `legacy_summary` 兼容），`render_native_vom()` 原样保留树状缩进、`[state ...]`、`[field:]`/`[ctx:]`、全部 `@eN` 元素（不再硬截 40 个）与尾部 `bsk` 恢复提示；
  - `max_page_chars` 默认抬升至 `8000`（上限 `50000`），并支持设为 `0`（完全信任 `bsk 0.7.1+` 原生 4–6 KiB 紧凑预算，不做二次截断）。
- **`bsk_interact` 一次操作合并同步（`sync_after` / `until_visible`，`bsk/tools.py`、`bsk/service.py`、`main.py`）**：
  - 对标官方 `bsk mcp`，为 `click / hover / wheel / scroll-to / fill / select / press / drag` 接入 `sync_after`、`until_visible`、`wait_timeout_ms`、`policy`、`max_tokens`、`compact`、`save_full`，内部直连 `bsk step` 一步完成动作 + 等待就绪 + 增量同步，直省 1 整轮工具往返。
- **截图双通道直返（视觉模型看图 + QQ 直发图，`main.py`、`bsk/tools.py`）**：
  - `bsk_inspect(action="screenshot")` 新增 `return_image_to_llm`（默认自动探测当前模型 Provider 是否支持 `image` 模态），通过 AstrBot 原生 `mcp.types.CallToolResult([TextContent, ImageContent])` 让视觉模型直接看懂网页截图，同时支持与 `send_to_user=true` 组合一次完成「模型看图 + QQ 发图」。
- **CEP v2 角色控制徽章联动（`cep_bridge.py`、`bsk/config.py`、`bsk/service.py`、`main.py`）**：
  - 新增 `controller_name` / `controller_color` / `controller_project` 配置与 `bsk_session(start/open)` 的 `agent_name` / `project` / `controller_color` / `focus` 参数；留空时自动通过纯鸭子类型 CEP v2 读取当前陪伴角色公开昵称与主题色透传给 `bsk session start`，并在显式传入 `focus=true` 时允许弹出前台。
- **单次 `open` 链路子进程优化（降 60%–80% 开销，`bsk/session.py`、`bsk/service_v040.py`）**：
  - 新增 `SessionManager.open_with_session()`：已有会话直跑单条 `bsk open --session`，冷启动直跑单条 `bsk open <url> --compact --json` 一步建会 + 导航 + 稳定观察 + 落盘 journal + 缓存协作凭证（自动兼容旧版 CLI 与回退路径）。
- **`recipe.save`、`context_valid`/`observation_valid` 与 Windows `os error 5` 守护自愈（`bsk/sandbox.py`、`bsk/service_v040.py`、`bsk/session.py`、`bsk/daemon.py`、`bsk/runner.py`、`bsk/errors.py`）**：
  - `bsk_recipe` 补齐 `action="save"`（支持直接传 `recipe` 文档对象或插件 `recipes/` 安全沙箱内文件名，完成 `draft -> save -> run` 闭环）；
  - `bsk/session.py` 完整解析上游 PR `#944` 的 `context_valid` 与 `observation_valid`，避免派发前拒绝后误清仍有效的观察凭证；更新 `agent_window_scope`、`selector_not_found`、`extract_target_ambiguous` 等可操作中文提示；
  - `DaemonSupervisor` 按 `bsk` 版本自适应 `--daemon-idle`（`>=0.7.1` 用 `never`，旧版用 `24h`）、新增推荐版本健康告警（`0.7.1`），并接入 `BskRunner` Windows `os error 5` / Job Object breakaway 自动前台守护自愈重试（并发安全、卸载自动清理）。

## [0.6.0] - 2026-12-26

合并发布版（跳过已驳回的 `0.5.1`）：100% 通过 `cloud.astrbot.app` 插件市场合规检查并引入全仓永久 AST 合规门禁，彻底修复 5 项 P0 与 4 项 P1 运行时缺陷，对齐腾讯 `BrowserSkill / bsk 0.7.1 / main` 高价值过滤与上下文复用能力，并将默认静态工具面精简至 **9 个核心静态工具**（100% 启动期静态确定性注册，零轮中变异，显著降低工具前缀 Token 占用）。

### 合规与门禁加固

- **移除违规死代码与永久全仓 AST 合规守卫**：
  - 删除 `tests/verify_evaluate_gate.py` 中历史遗留的 `import logging` / `logging.getLogger` 死代码，改用临时替换 `main.astrbot_logger` 静默记录桩并断言异常日志；清理 `requirements.txt` 过时 `logging` 注释；
  - 扩展 `tests/test_logger_injection.py` 与 `tests/verify_release_ready.py` 的 AST 扫描范围至**全仓全部 `.py` 文件**（含 `cep_bridge.py` 与 `tests/*.py`），永久锁定 `0 import logging / logging.getLogger`、`0 __del__`、`0 eval/exec`、`0 同步 HTTP 库`、`生产代码 0 print()`、`非 main.py 0 astrbot 导入` 与 `0 面向用户 Markdown 标记`；
  - 将 `cleanup_shots` / `cleanup_downloads` 等目录遍历 I/O 通过 `asyncio.to_thread` 移出主事件循环线程。

### 修复（5 项 P0 + 4 项 P1）

- **P0-1 `bsk_plan` 后置观察与凭证解析（`bsk/cooperation.py`、`bsk/session.py`）**：`extract_sync_observation()` 与 `_ingest_response_receipt()` 优先读取 `bsk 0.7.1` 返回的顶层 `"post"` 键（兼容 `"sync"` 回退），`bsk_plan(run/step)` 后完整保留页面观察与最新 `context_id` / `observation_id`；
- **P0-2 `bsk_plan(action="run")` 顶层 `expect` 拦截（`bsk/tools.py`、`bsk/service_v040.py`）**：将顶层 `expect` 限定给 `action="step"`，在 `action="run"` 时给出清晰中文引导，告知模型将 `expect` 写入 `steps[i]` 对象内部，不再触发上游 CLI `invalid_params` 拒绝；
- **P0-3 `bsk_plan` / `bsk_step` 非零部分失败结构化拆包（`bsk/runner.py`、`bsk/service_v040.py`、`main.py`）**：解包失败 JSON 中的 `completed` / `stopped` / `not_run` / `post` 与上游 `hint`；当 `effect_state == "unknown"` 时立即标记会话 `uncertain=True` 锁定写保护并完整渲染进度、失败原因与中止后页面观察；
- **P0-4 `bsk_inspect(action="extract", output_format="csv")` 沙箱导出（`bsk/service_v040.py`、`main.py`）**：自动经 `bsk/sandbox.py` 分配 `<data_dir>/downloads/<session>/*.csv` 并传 `--out`（支持 `--csv-safe` / `--overwrite`），返回安全落盘路径与前若干行预览；
- **P0-5 `DaemonSupervisor` 探测与协议错配字段修正（`bsk/daemon.py`、`bsk/errors.py`）**：`_probe_running()` 补充 `BSK_BROWSER_WAIT_MS="0"` 避免无浏览器连接时 5 秒等待撞破 3 秒超时，并识别 `version_too_old` 外部旧 daemon；`check_version_health()` 优先读取上游真实字段 `peer_protocol_version` / `daemon_protocol_version`（保留旧键兼容）；为 Windows Job Object `os error 5` 补充直指 `manage_daemon` 的中文排障提示；
- **P1-1 ~ P1-4 一致性与时序根治**：
  - 拆分 `STEP_ACTIONS`（9 项，去除 `wait-for-element`）与 `PLAN_STEP_ACTIONS`（10 项）；
  - 修复 `bsk_interact(action="press")` 传 CSS 选择器时误发 `--ref` 的问题（`@eN` 走 `--ref`，CSS 选择器走 `--selector`）；
  - 为 `bsk_session(action="sync")` / `open` 补齐 `start_line` / `find` / `match_text` / `line_count` 中文互斥与依赖预检；
  - 根治 `enabled=false` 时 21 个工具仍为 `active=True` 以及 AstrBot `star_manager` 启动收尾覆写复活禁用工具的竞态问题（通过统一 `_sync_tool_active_states()` + `@filter.on_astrbot_loaded()` + 可取消 post-init 对齐，确保停用的旧工具、`bsk_evaluate` 与选配工具稳定保持 `active=False` 且绝不泄漏进 `offered_tools`，同时绝不覆盖 WebUI 手动关闭状态）；清理 `bsk_screenshot` / `bsk_status` / `bsk_evaluate` 过期 docstring 与 `**` 标记，并为 `bsk_inspect(screenshot)` / `bsk_screenshot` 补齐 `_touch_cep_lease`。

### 新增与工具面瘦身

- **默认精简为 9 个核心静态工具**：`legacy_tools` 默认值切换为 `false`（`bsk_load_tools` 归入兼容工具组），`bsk_evaluate` 在 `enable_evaluate=false` 时启动期静态置 `active=False`（保留运行时 `_evaluate_denied` 纵深防线）。默认仅激活 **9 个精干静态核心工具**：`bsk_session`、`bsk_page`、`bsk_inspect`、`bsk_plan`、`bsk_ledger`、`bsk_interact`、`bsk_tabs`、`bsk_assist`、`bsk_debug`（如需为 `butler` 等子智能体配置浏览器工具白名单，请对齐此 9 个核心工具名）；
- **高杠杆省 Token 过滤与上游 `0.7.1 / main` 能力对齐**：
  - `bsk_inspect`：`network` 新增 `failed` / `url` 过滤，`console` 新增 `level` / `include_browser` 过滤，`observe` 新增 `probe_hover`，`extract` 新增 `csv_safe` / `overwrite` / `filename`；
  - `bsk_assist`：`operation_await` 新增 `filename` / `overwrite` 安全沙箱下载保存，`emulate` 补齐 `dpr` / `no_mobile` / `ua` / `accept_language` / `touch` / `no_touch` / `max_touch_points`；
  - 协作协议增强：`bsk/cooperation.py` 将 `"open"` 纳入标签文档替换失效追踪；`bsk/session.py` 适配上游 PR `#944`，对 `target_moved` / `target_covered` 等声明 `context_valid=true` 的派发前拒绝保留控制凭证避免多余同步；`bsk_session` 新增 `action="wait"`（`bsk cooperate wait`）；
  - 能力探测门控：`bsk_session(action="diagnostics")` 按需探测 `bsk diagnostics export`（PR `#837`，落盘 `<data_dir>/diagnostics/*.zip`），`bsk_record(action="start", capture_network=true)` 按需探测 `--capture-network`（PR `#728`），在当前 `bsk 0.7.1` 上优雅提示升级而不崩溃。

## [0.5.1] - 2026-12-25

延迟工具检索命中率补丁版：为核心浏览器工具的描述补充自然中英文检索意图关键词，显著提升 AstrBot 4.30+ `deferred_tool_search` 模式下用户以中文（如「打开链接」「访问网址」「浏览网页」「读取网页正文」「网页截图」等）发起网页操作请求时的工具召回准确度。**零配置变更、零 schema 变更，完全向后兼容。**

### 改进

- **补充核心工具中英文检索意图词以提升 `deferred_tool_search` 命中率（`bsk/tools.py`）**：
  - 为 `bsk_session`、`bsk_page`、`bsk_inspect`、`bsk_plan` 的 `TOOL_DESCRIPTIONS` 补充自然中英文检索意图关键词（`打开链接` / `打开网页` / `访问网址` / `浏览网页` / `读取网页正文` / `网页截图` / `browser` 等），保持全部既有参数 schema、长度预算上限（`<= 360` 字符）与启动期静态确定性注册约束不变；
  - 新增 `tests/test_tools.py` 单元测试 `test_core_descriptions_have_cjk_search_intent_keywords` 锁死核心工具中英文检索关键词与长度预算，防止后续改写回归。

## [0.5.0] - 2026-12-24

### 新增

- **陪伴小屋 CEP v2 通用能力面板与可选活动租约桥接（`cep_bridge.py`）**：
  - 按需注册 `bsk_browser.main` 能力面板至陪伴小屋 `action.capabilities` 槽位，支持实时会话/环境体检、安全配置热更新与一键释放全部受管会话（带内联二次确认），全链路零密钥/零本机绝对路径暴露；
  - 支持可选 `activity_lease` 扩展活动租约上报，未安装陪伴插件或关闭扩展协作时完全静默零副作用，严格保持独立 MIT OR AGPL-3.0-or-later 双许可边界。

### 文档

- **全面更新架构图与 `v0.5.0` 配套文档**：
  - 重新绘制版本无关的稳定分层架构图 `docs/architecture.png`（2x 高分渲染）并同步升级可交互 `docs/architecture.html` 与 `docs/architecture.json`，清晰呈现核心能力族、静态工具注册边界、路径沙箱、版本体检托管、Firefox BiDi 以及位于 `bsk/` 之外的顶层 `cep_bridge.py` 桥接；
  - 全面同步 `README.md` 与 `ARCHITECTURE.md` 至 `v0.5.0`（27 项配置、实测工具块开销表、无能力损失精简配置与 CEP v2 桥接说明）。

## [0.4.0] - 2026-12-23

全面对齐腾讯 BrowserSkill `bsk 0.7.1`（协议 `2.1`）的大版本架构升级：解除 `legacy_tools: false` 下的诊断与发图盲区、引入多步批处理 `bsk_plan` 与无 JS 结构化读取（`read`/`extract`/`view`）、原生弹窗/操作恢复、Intent WAL `bsk_ledger` 核销、全量 129 项 `RpcErrorReason` 映射、VOM v2 / `@vom-diff 1` 增量解析、严格上传白名单与下载沙箱、可选 Windows 前台 daemon 托管与 3 个选配静态扩展工具。**100% 启动期静态注册（零轮中 `func_tool` 修改，严格保护 LLM KV 前缀缓存），完全向后兼容既有配置。**

### 新增

- **诊断与截图发图全面合入主工具（彻底解除对旧工具的依赖）**：
  - `bsk_session` 新增 `status` 与 `browsers`（支持非管理员只读自助排查），并完整透出 `cli_version`、`protocol_version`、`extension_version`、`extension_protocol_version`、`engine`、`version_skew_browsers`、`last_protocol_mismatch`、`local_auth` 与三方版本健康检查建议；
  - `bsk_inspect(action="screenshot")` 升级为异步生成器，新增 `full_page`、`scope` 与 `send_to_user=true`（直接通过 `event.image_result` 向聊天发图），关闭 `legacy_tools` 后 100% 全功能无盲区。
- **高效多步批处理与增量同步**：
  - `bsk_session` 新增 `open` 与 `sync`（支持 `compact` 默认增量 `@vom-diff 1`、`find` 关键词过滤、`start_line`/`line_count` 行窗与 `save_full` 安全落盘）；
  - 新增静态核心工具 **`bsk_plan`**（`run` 批量 1–20 步 + `step` 单步同步，支持 `until_visible` 与 `expect` 前置断言，显著削减多步表单/搜索对话轮次）。
- **无 JS 结构化采集与离线查阅**：
  - `bsk_inspect` 新增 `read`（无 JS 安全采集 DOM 字段）、`extract`（`discover`/`table`/`list` 结构化表格/列表抽取）与 `view`（仅限插件观察目录的安全离线查阅）。
- **弹窗死锁解套与 Intent WAL 核销**：
  - `bsk_assist` 新增 `dialog_status` / `dialog_accept` / `dialog_dismiss` 与 `operation_await` / `operation_cancel`，彻底解开 `EXIT_DIALOG_PENDING=6` 卡死；
  - 新增静态核心工具 **`bsk_ledger`**（`status` / `resolve`），人工或观察核实后安全解除 `uncertain` 写保护。
- **交互、等待、Firefox BiDi 与选配扩展工具**：
  - `bsk_interact` 新增 `drag`、`upload`（默认关闭 `enable_upload` + 严格 `allowed_upload_dirs` 目录白名单）、`download`（强制落盘安全下载沙箱 + 体积上限 `max_download_mb` 与自动清理），以及 `no_popup_tracking`、`trusted` 与 `expect` 断言；
  - `bsk_page` 新增 `wait_for_element` 与 `wait_ms`；
  - `bsk_session` 新增 `browser_enhance` / `browser_enhance_status` / `browser_restore_normal`（Firefox WebDriver BiDi 增强模式）；
  - 新增 3 个默认关闭的静态选配扩展工具：`bsk_video`（`enable_video`）、`bsk_record`（`enable_record`）、`bsk_recipe`（`enable_recipe`）。
- **协议、解析与 Windows 桌面运维增强**：
  - `bsk/errors.py` 补全 `bsk 0.7.1` 全量 129 项 `RpcErrorReason` 精细中文指导；
  - `bsk/pages.py` 原生兼容 VOM v2（`[state ...]`、`[field: "..."]`、`[ctx: ...]`）与 `@vom-diff 1` 增量文本补丁；
  - `bsk/cooperation.py` 适配 0.7.1 非共享 Agent Window 标签页免 `--observation` 放宽规则；
  - `bsk/runner.py` 透传 `BSK_SESSION_IDLE`，将 `idle_release_sec` 上限由 299 秒放宽至 3600 秒；
  - 新增 `bsk/daemon.py`（版本一致性体检 + 可选 `manage_daemon` Windows 前台 daemon 托管，绝不误关外部已有服务）与 `bsk/sandbox.py`（纯 `Path.resolve().is_relative_to()` 路径沙箱）。

## [0.3.3] - 2026-12-12

KV 前缀缓存稳定性补丁版：消除 `bsk_load_tools` 在多步工具循环中途改写 `req.func_tool` 导致的 LLM Prompt/KV 前缀缓存击穿，使 `bsk_debug` 采用启动期静态确定性注册并原生兼容 AstrBot `deferred_tool_search`。**没有破坏性变更，无需修改任何现有配置项。**

### 修复

- **消除工具轮内中途插入 `bsk_debug` 导致的 KV 前缀缓存失效（`main.py`）**：
  - `initialize()` 不再将 `bsk_debug` 置为 `active=False`，改为启动期静态确定性注册，保证每轮请求的 `tools` 前缀稳定不变，同时使 `bsk_debug` 在 AstrBot `tool_schema_mode="deferred_tool_search"` 下原生进入延迟工具索引池（常规对话零线协议工具前缀开销，可经 `astrbot_tool_search` / `astrbot_invoke_tool` 发现与调用）；
  - `bsk_load_tools` 改为纯只读引导工具，按当前会话 UMO 自动探测宿主 `tool_schema_mode`（按优先级兼容 AstrBot 4.30+ `agent.config.misc.tool_schema_mode`、`agent_runner.config.misc.tool_schema_mode` 与旧版 `provider_settings.tool_schema_mode`）并返回对应的 `bsk_debug` 动作与调用指引，绝不修改 `req.func_tool`；
  - 保留 `lazy_debug_tool` 配置项向后兼容（更新说明文案，不破坏现有用户配置），并新增 `tests/test_kv_cache_static_tools.py` 锁定零轮中 `func_tool` 变更与 `DeferredToolSession` 集成不变式。

## [0.3.2] - 2026-11-27

兼容与稳定性补丁版：完整适配腾讯 BrowserSkill `bsk 0.4.x / 0.5.0` 的协作控制协议与细粒度错误码，
并修复浏览器自动探测同步阻塞事件循环、Windows 闪黑框以及过期旧工具引导文案等问题。
**没有破坏性变更，无需修改任何现有配置项。**

### 新增

- **适配 `bsk 0.4.x / 0.5.0` 协作控制协议（新增 `bsk/cooperation.py`）**：
  - 自动探测 `bsk cooperate` 能力，按 `target` / `strict` / `bootstrap` 分类命令并接入
    `cooperate sync` 与 `--context` / `--observation` 生命周期（严格提取顶层
    `observation_id`，不误用嵌套字段）；
  - 支持初始空白页首屏引导、多标签页凭证隔离、旧版 `bsk <= 0.3.3` 零开销回退、
    `0.4.0` 与旧扩展 `--policy strict` 自动降级、全页截图过期观察单次重同步重试、
    过期 `@eN` 防误点，以及 `observe` / `evaluate` / `screenshot` 的 `session_id` 归并；
  - 细分 `bsk/errors.py` 与 `bsk/runner.py` 错误分类：按 `data.reason` 区分
    `permission_denied`（人机接管、人工暂停、协作状态失效等），识别 `effect_state=unknown`、
    `user_aborted`、`dialog_pending` 与目标 `not_found` 等新语义，给出更清晰的可操作中文提示；
  - 新增 `tests/test_cooperation.py`（38 个测试函数 / 100 个子用例）覆盖协议边界与版本兼容矩阵。

### 修复

- **消除自动探测浏览器同步阻塞事件循环**：`BskService.probe_browser()` 由在事件循环线程
  同步调用 `subprocess.run`（超时可随 `command_timeout_sec` 高达 60 秒）改为经
  `runner.run_or_raise(["browsers", "--json"], timeout=min(self._timeout(TIMEOUT_QUICK), 10.0))`
  异步非阻塞执行，并对接 `SessionManager` 原有的 awaitable 探测接缝。
  `bsk/runner.py` 自此成为 `bsk/` 包内唯一与子进程打交道的模块。
- **修复 Windows 桌面端调用 `bsk.exe` 闪现控制台黑框**：在 `bsk/runner.py` 启动子进程时
  按 `sys.platform == "win32"` 条件注入 `creationflags=subprocess.CREATE_NO_WINDOW`，
  在无控制台窗口的桌面版 AstrBot 下不再闪烁 cmd 窗口，同时严格保证 Linux / macOS 不传该参数。
- **更新失效的旧工具引导文案**：将 `bsk/service.py` 会话重建提示中的 `bsk_open` 更新为
  `bsk_page(action="navigate")`，将 `main.py` 中 `bsk_evaluate` 工具说明里的 `bsk_read` 更新为
  `bsk_inspect(action="observe")`，避免默认关闭旧工具时误导模型。

## [0.3.1] - 2026-10-29

补丁版：**插件的行为没有变化**。三处改动里只有许可证的文件布局对用户可见，另外两项是内部
清理 —— 按语义化版本，这是 PATCH。

### 变更

- **许可证文件布局调整，授权本身没有变。** `LICENSE` 现在只包含标准 MIT 全文；此前它是"自定义双许可声明 + MIT 全文"，GitHub 的许可证识别因此把本仓库标成 `Other` / `NOASSERTION`。现在 GitHub 侧栏显示 **`MIT`**。双许可声明、两种选择的说明与理由移到了 [README 第 12 节](README.md#12-开源许可)，AGPL-3.0 全文仍在 [`LICENSE-AGPL`](LICENSE-AGPL)。**你依然可以任选 MIT 或 AGPL-3.0-or-later**，两者都是完整有效的授权。

### 修复（均为内部改动，不影响插件行为）

- **journal 临时目录的 teardown 加固。** Windows 上 `TemporaryDirectory.cleanup()` 偶发
  `OSError: [WinError 145] 目录不是空的`，会让整轮测试挂在 teardown 上，而目录事后看是空的。
  现在改成有界重试，并把两种情形分开：目录已空但删不掉 → 警告后继续；目录里真的还有文件 →
  原样报错，真残留不许被吞。新增 4 个用例钉住这个判据。
- **删掉 `bsk/service.py` 里两个没用到的导入**（`BskProtocolError` / `BskSession`）。
  `ruff check bsk/` 因此变干净；对外行为、API 与配置项都没有变化。

## [0.3.0] - 2026-10-07

对齐腾讯 BrowserSkill 的 DSH 插件形态：把工具按能力拆成 8 个多动作主工具（合计 57 个 action），
把最大的那个改成按需加载，给旧工具分了两级开关，并补上可恢复启动。

这次发布**不是纯向后兼容**：旧工具默认只保留常用的 4 个，`bsk_inspect` 的调试 action 也换成了
独立工具 —— 两处破坏性变更见下方"变更"一节，升级前请先看那两条。

本次移植过程中用真机实测逐条核对了参考实现的行为，因此下方"修复"一节的多数条目
不是新代码自带的缺陷，而是**照抄推理、没有实测**留下的错误 —— 单测全绿时它们依然存在。

### 新增

- **8 个多动作主工具（共 57 个 action）**，参数名与 action 名均与参考实现一致：
  - `bsk_session`（3）：打开 / 关闭 / 列出机器人自己的浏览器会话
  - `bsk_page`（5）：导航、前进、后退、刷新（可绕缓存）、等待页面生命周期
  - `bsk_inspect`（6）：读取页面（`observe` / `snapshot` / `html`）、`screenshot`、
    控制台与网络请求
  - `bsk_debug`（24）：抓包与网络调试 —— 性能、请求证据、导出，以及显式控制网络流量
  - `bsk_load_tools`（1）：按需加载大工具，目前只有 `debug` 一组
  - `bsk_interact`（9）：点击、悬停、滚轮、滚动到元素、聚焦、失焦、填表、下拉选择、按键
  - `bsk_tabs`（6）：列出 / 新建 / 切换 / 关闭 / 借用 / 归还标签页
  - `bsk_assist`（3）：窗口缩放、设备模拟、在页面上向真人求助
- **`bsk_debug` 按需加载（新配置项 `lazy_debug_tool`，默认 `true`）**：这个工具光 schema 就
  4431 字符，而绝大多数对话并不调试网络，所以默认**不**把它注册给模型。模型需要调试时先调
  常驻的小工具 `bsk_load_tools`，插件再把 `bsk_debug` 加进**当前这一轮请求**的工具集 ——
  同一轮的下一次 LLM 请求就带上它了，而用户的下一条消息会重新回到未加载状态。实测每轮省下
  4937 / 4939 / 4971 字符（Google / Anthropic / OpenAI 三种 provider 格式）
- **可恢复启动（新配置项 `enable_request_id`，默认 `true`）**：建立会话时先用一次性令牌
  「写前落盘 + 向 daemon 预约」，再带令牌启动、成功后认领。启动回执超时或丢失时，仍能凭令牌
  找回并关掉那个已经开出来的窗口（根因与修法见"修复"一节）。代价是每次建新会话多两条命令，
  实测约多花 80 毫秒，且只在新会话建立时产生一次
- **`legacy_fringe_tools`（默认 `false`）**：旧工具从"全开或全关"改成两级 —— 常用的 4 个
  （`bsk_screenshot` / `bsk_close` / `bsk_status` / `bsk_logs`）跟着 `legacy_tools` 常驻；
  罕见的 3 个（`bsk_open` / `bsk_read` / `bsk_act`，都有等价新工具）由这一项单独控制。
  实测少注册这 3 个工具省下 1941 / 2013 / 2061 字符（三种 provider 格式）
- **标签页管理**：`bsk_tabs` 支持列出、新建、切换、关闭，以及 **借用用户自己已打开的
  标签页**（`borrow`，用完 `return` 归还）—— 需要登录态的页面不必再让用户手动重开一次
- **设备模拟与窗口缩放**：`bsk_assist` 的 `emulate` 内置 7 种设备预设
  （iPhone / Pixel / Galaxy / iPad 等），`resize` 可直接改窗口尺寸，另可单独清除模拟
- **网络调试**：`bsk_debug` 提供 24 个 action —— 开始 / 结束抓包、
  读取页面与请求证据、查看规则、导出，以及**显式控制网络流量**：`rule_add` /
  `rule_enable` 可拦截、改写或伪造真实请求，`replay` 会重新发送一次请求
  （**可能改动服务端数据**）
- **页面内求助真人**：`bsk_assist(action="request-help")` 让模型在页面上高亮目标并
  说明要做什么，然后等用户完成（例如扫码、短信验证码）。带 `completion_criteria`
  完成条件判定：`continued` / `completed` 才算完成，`cancelled` / `timed_out` /
  `navigated` / `disabled` 都不是
- **观察的游标分页**：`observe` 支持 `cursor` / `max_depth` / `max_tokens`，
  返回里给出 `next_cursor` 供续读，内容被截断时模型不再无从下手
- **新配置项 `legacy_tools`（默认 `true`）**：控制旧的 8 个工具是否继续注册。
  默认开启以保证升级无感；关掉可省下每轮对话 1631 / 1739 / 1803 字符的工具描述开销
  （实测，三种 provider 格式；默认状态下 fringe 那 3 个本来就没注册，所以这里的数字
  比"8 个旧工具全开与全关之差"小）。
  `bsk_evaluate` 不受这一项影响（它有自己的高风险开关 `enable_evaluate`），
  因此关掉后停用的是 8 个中的 7 个。该项只在插件重新加载时生效

### 修复

按严重性排序。第一条是实际使用中暴露的缺陷，其余为本次移植中实测发现：

- **启动超时留下永久孤儿浏览器窗口（P0）**：此前的顺序是「先等 `session start` 返回，
  成功之后再写会话记录」。一旦 start 超时（或回执丢失），写记录那一步**永远执行不到** ——
  窗口可能已经开出来了，但插件拿不到它的 session id、记录里也没有它，`recover_orphans()`
  同样够不着，于是桌面上留下一个既关不掉也清理不掉的窗口，重启 AstrBot 也带不走。
  现改为**写前落盘**：发 start 之前先把一次性令牌写进 journal，凭令牌向 daemon 预约启动，
  成功后认领；之后无论 start 那一步发生什么（超时、断连、进程被杀），都能凭令牌把那次
  启动造出来的会话找回来关掉。落盘失败时不带令牌走普通启动（退回旧行为），而不是拒绝启动
- **`scroll-to` 完全不可用（P0）**：`bsk_interact` 的 action 名是连字符
  （`scroll-to`，与 CLI 子命令一致），而内部规格表的键写成了下划线 `scroll_to`，
  两边对不上 —— 模型传对了名字反而报错。现两种写法都收，输出统一为连字符
- **`tab_id` 在 8/10 个 action 被静默丢弃（P0）**：校验阶段读了它、却没写回结果，
  模型指定了标签页**不报错也不生效**，命令打在另一个标签上。现全部保留
- **`completion_criteria` 三层键名不一致，`request-help` 完全失效（P0）**：
  schema 用 camelCase、内部校验用 snake_case、送进 CLI 的又是另一套，
  三层各写各的。现在有唯一的转换表，两种写法都收
- **`debug` 的 `replay` / `rule_*` 在"上次结果不确定"时仍会执行（P0，安全分级错误）**：
  这两类动作会改变外部可见状态，判断标准应是"重放一次会不会改变服务端数据"，
  而不是"bsk 自己会不会校验"。现已归入写类动作，在状态不确定时一律挡住
- **`debug_action=wait` 的超时倒挂（P0）**：`wait_ms` 的合法上限是 60 秒，
  而外层超时默认也是 60 秒 —— 一次**合法的最长等待**会被自己的超时掐死，
  用户看到超时错误而不是等到的结果。现保证外层超时严格大于 bsk 自身预算
- **`observe` 的 `cursor` / `max_depth` / `max_tokens` / `tab_id` 被丢弃（P0）**：
  参数收下了却没有传下去，分页与限深限长形同虚设
- **`console` 时间戳让渲染整条崩掉（P0）**：`bsk` 的 `console` 用 Unix 毫秒、
  `network` 用相对毫秒，此前按同一种解释直接 `localtime()`，`console` 抛
  `OSError` 导致渲染失败。现按来源分别解释
- **截图落点出现重复的 `shots` 层级（P1）**：数据目录解析返回 `.../shots`
  而落盘函数内部又拼一层，实际写成 `.../shots/shots/<会话id>/`
- **若干文档事实错误（P1）**：工具数、用例数、自检项数均与实际不符；
  「视口截图超时固定 30 秒」也是错的（实测随 `command_timeout_sec` 变化，
  30 秒只是下限）。契约测试的工具清单改为从源码自动推导，杜绝再次过时

### 变更

**以下两条是破坏性变更** —— 升级后老用户能直接感知到，请先确认自己不受影响：

- **⚠️ `bsk_open` / `bsk_read` / `bsk_act` 升级后不再注册**：旧工具从"全开或全关"改成两级，
  新配置项 `legacy_fringe_tools` 默认 `false`，这三个有等价新工具的名字默认停用
  （`bsk_open` → `bsk_page` + `bsk_inspect`，`bsk_read` → `bsk_inspect`，`bsk_act` → `bsk_interact`）。
  提示词、工作流或使用习惯里还在直接写这三个名字的，请打开 `legacy_fringe_tools` 找回它们，
  或改用新工具。常用的 4 个旧工具（`bsk_screenshot` / `bsk_close` / `bsk_status` / `bsk_logs`）
  不受影响，`legacy_tools` 的默认值仍是 `true`
- **⚠️ `bsk_inspect(action="debug")` 不再可用**：24 个调试 action 已拆成独立工具 `bsk_debug`，
  `bsk_inspect` 只保留 6 个读页面类 action。原来写 `bsk_inspect(action="debug", debug_action=...)`
  的提示词需要改成 `bsk_debug(action=...)`（参数名也去掉了 `debug_` 前缀）
- **`bsk_inspect` 的调试参数拆到新的 `bsk_debug`**：它的 schema 从 5436 字符降到 1407 字符
  （36 个参数降到 12 个），不调试的对话不必再为那 23 个调试参数付费
- **工具块整体瘦身**：默认注册的工具数 14 → 12（8 个主工具里 `bsk_debug` 按需加载、
  8 个旧工具里 fringe 3 个默认停用），本插件占用的工具说明从 18914 / 19097 / 19417 字符
  降到 13300 / 13413 / 13717 字符（Google / Anthropic / OpenAI 三种 provider 格式），
  **每轮少 5614 / 5684 / 5700 字符（约 29%）**
- **`bsk_session` 不接受模型传 `request_id`**：`request_id` 的语义已实测确认
  （`bsk session request` 的 prepare 预约 / claim 认领 / cancel 关闭 / 未预约令牌返回
  `unknown`），但它**不作为参数暴露给模型** —— 可恢复启动改由插件自己用配置项
  `enable_request_id`（默认开启）驱动，令牌由插件生成与落盘。详见下方「与 BrowserSkill 的差异」
- **旧工具的 docstring 增加引导语**（"兼容保留，新用法请优先用 X"），
  让模型在旧写法与新工具之间优先选择新工具。行为一个字未改。
  8 个旧工具里有 6 个加上了引导语；`bsk_status` 与 `bsk_evaluate` 刻意不加 ——
  前者给出的诊断信息是新工具看不到的，后者是本插件独有能力，
  两者都没有等价替代品，加引导语反而会把模型从唯一可用的工具上引开

### 与 BrowserSkill 的差异

以下差异是**有意为之**，不是未完成项，如实标注如下：

- **`request_id` 由插件驱动，而不是交给模型**：可恢复启动能力**已支持**（`enable_request_id`，
  默认开启），但接口形态不同 —— 参考实现把它做成 `browser_session` 的一个可选参数，
  本插件改为插件内部生成令牌、写前落盘、启动后认领，模型侧看不到这个参数。
  这样做是因为令牌一旦由模型填，恢复路径的正确性就取决于模型是否填对值，
  而它只在启动失败这条罕见路径上起作用，暴露给模型只会增加误用的机会
- **`current` 会话在 stop 后不回退**：参考实现会回退到最近 active 的会话，
  本插件不回退 —— 避免用户的下一步操作被静默作用在另一个会话上
- **无 SSE 实时观察 / 侧边栏 / 缩略图**：这三项属于展示层，AstrBot 没有对应接缝
- **新增的 `bsk_inspect(action="screenshot")` 只回文字、不发图片**：它的 handler
  返回字符串而不是 async generator，拿不到发图那条路。**要发图或要整页截图，
  请继续用 `bsk_screenshot`** —— 这两件事目前只有它做得到
- **懒加载的触发方式不同**：参考实现靠 skill 触发注册，本插件改由模型显式调用常驻的
  小工具 `bsk_load_tools` 触发；改的是**当轮** `ProviderRequest.func_tool`，
  同一轮的下一次请求就生效，不需要等下一步操作
- **`bsk_evaluate`（执行任意 JS）是本插件独有的**：DSH 不暴露它，因此新工具里
  没有对应替代。风险由独立开关（`enable_evaluate`）与强制管理员双重门控

## [0.2.0] - 2026-10-06

对齐腾讯 BrowserSkill 的 DSH 插件形态：新增 6 个多动作主工具（合计 33 个 action），
旧版 8 个单动作工具全部保留、由 `legacy_tools` 开关控制。

这一版是**首个进插件市场的版本**（0.1.1 只修了审核拒绝项，未提交市场）。
当时的形态是「6 个主工具 + 8 个旧工具」，`bsk_inspect` 自带 24 个调试子动作，
工具块约 18914 字符/轮。

### 新增

- **6 个多动作主工具（共 33 个 action）**，参数名与 action 名均与参考实现一致：
  `bsk_session`（3）、`bsk_page`（5）、`bsk_inspect`（7，含 debug 的 24 个子动作）、
  `bsk_interact`（9）、`bsk_tabs`（6）、`bsk_assist`（3）
- **`legacy_tools` 配置项（默认 `true`）**：控制是否同时注册旧版 8 个工具
- **架构图** `docs/architecture.{html,png,json}`，并在 README 顶部嵌入

### 修复

本版移植过程中用真机实测逐条核对了参考实现的行为，因此下面的多数条目不是新代码
自带的缺陷，而是**照抄推理、没有实测**留下的错误 —— 单测全绿时它们依然存在：

- **`scroll-to` 完全不可用**：action 键名在下划线与连字符之间不一致，掉进了错误分支
- **`tab_id` 在 8/10 个 action 上被静默丢弃**：模型指定了标签页，命令却打在另一个标签上
- **`completion_criteria` 三层键名不一致**，导致 `request-help` 完全失效
- **`debug` 的 `replay` / `rule_*` 在"上次结果不确定"时仍会执行**（安全分级错误）
- **`debug_action=wait` 超时倒挂**：合法的 60 秒等待会被自己的 60 秒外层超时掐死
- **`observe` 的 `cursor` / `max_depth` / `max_tokens` / `tab_id` 被丢弃**
- **`console` 的 Unix 毫秒时间戳让渲染抛 `OSError`**
- **截图落点出现重复的 `shots` 层级**
- 若干文档事实错误（工具数、用例数、自检项数）

### 变更

- `bsk_session` 的 `request_id` 参数在 0.1.x 曾被移除（不支持的能力不暴露），
  本版仍未加回 —— 它在 0.3.0 里以另一种形态落地（见该版"新增"）

## [0.1.1] - 2026-10-05

修复插件市场 LLM Guard 审核拒绝的两项问题。本次发布不含功能变更。

### 修复

- **日志改用依赖注入，不再使用 Python 内置 logging 模块**：审核规则要求 logger 必须
  来自 `astrbot.api`（`from astrbot.api import logger`），严禁使用内置 `logging` 模块；
  而本仓库另有一条被静态测试强制的分层约束 —— `bsk/` 包不得依赖 AstrBot，否则就无法
  脱离框架独立单测。两条要求正面冲突，解法是审核原文明确许可的第三条路：
  `main.py`（唯一允许依赖框架的文件）从 `astrbot.api` 取 logger 后**注入**给 `bsk/`
  各组件（`BskService` → `SessionManager` / `SessionJournal`），`bsk/` 侧只在新增的
  `bsk/logger.py` 里声明接口（`LoggerLike` 协议）并提供 `NullLogger` 兜底。
  `bsk/` 下因此既没有 `import astrbot`，也没有 `import logging`。未注入时
  （单元测试、独立脚本）走 `NullLogger`：不产生任何输出，也永不抛异常

### 变更

- **会话所有权 journal 与截图迁移到插件数据目录**：此前两者都写在系统临时目录
  （`<临时目录>\astrbot_bsk_browser\sessions.json` 与 `<临时目录>\astrbot_bsk_shots`）。
  按审核规则，跨重启持久化的数据应存放在 `data/plugin_data/astrbot_plugin_bsk_browser`
  下。现由新增的 `bsk/paths.py` 统一解析落盘位置，journal 与截图默认都落在该目录。
  **保留降级容错**（审核明确要求）：数据目录拿不到或不可写时自动退回临时目录并记一条
  警告，任何一步都不抛异常 —— 它在插件加载路径上，抛异常等于插件加载失败。
  用户显式配置的 `screenshot_dir` / `journal_path` 优先级不变，仍然最高
- 更换插件图标（1:1，512×512 PNG）

## [0.1.0] - 2026-10-03

首个版本。把本机 `bsk` 命令行工具（腾讯 BrowserSkill）包装成 AstrBot 的
LLM 可调用工具，让机器人能操作**用户已登录的真实浏览器**。

### 新增

- **6 个 LLM 工具**：`bsk_open`（打开网页）、`bsk_read`（读取页面）、
  `bsk_act`（点击/输入/按键/滚动等 13 种动作）、`bsk_screenshot`（截图并
  直接发给用户）、`bsk_close`（关闭会话）、`bsk_status`（环境诊断）
- **`bsk_evaluate`（执行任意 JavaScript，高风险，默认关闭）**：第 7 个工具，
  在页面里执行 JS 表达式并返回结果。**默认关闭**（`enable_evaluate=false`）
  且**强制仅管理员**（`evaluate_require_admin=true`，优先于 `admin_only`
  与用户白名单）。独立成工具而非 `bsk_act` 的一个动作，因此可以被单独禁用、
  也能被 AstrBot 原生的 `tool_permissions` 单独控制。实测确认：JS 抛异常时
  bsk 退出码仍为 0，故成败以返回 JSON 的 `ok` 字段为准
- **`bsk_logs`（读取控制台消息与网络请求）**：第 8 个工具。`bsk/service.py`
  里的 `read_console` / `read_network` / `render_console` 此前已实现但没有
  调用点，模型拿不到这两个能力。参数 `kind`（`console` / `network`，默认
  `console`）与 `since`（增量游标，`--since N` 是开区间，返回里给出下次该传
  的值）。只读，走 `_denied` 权限门。空结果返回明确中文说明而不是空串；
  复用 `render_console` 的 URL 截断，防止 `network` 把内联的
  `data:image/png;base64,...` 塞进模型上下文
- **15 项可配置项**，默认**仅 AstrBot 管理员可用**（`admin_only`），
  支持用户白名单与「一个群一条 / 每人一条」两种会话隔离粒度。
  其中 `fullpage_timeout_sec` 专门控制整页截图的等待上限（默认 120 秒，
  可调 30–600），不再与其余命令共用 `command_timeout_sec`
- **分层架构**：框架耦合只出现在 `main.py`，业务逻辑全在 `bsk/` 包内
  且不依赖 AstrBot，因此可脱离框架独立单元测试
- **会话 journal**：持久化记录自己创建的浏览器会话，插件被强杀后重启时
  能清理遗留会话，且通过比对 `agent_window_id` 避免误停其他程序的会话
- `session stop` 对瞬时故障有界重试，降低会话泄漏概率
- 双许可 `MIT OR AGPL-3.0-or-later` + 第三方组件声明

### 安全性

- 默认仅管理员可用；关闭时启动即打印安全警告
- 拒绝 `file://` 等非 http(s) 协议，模型无法借此读取本机文件
- `evaluate`（执行任意 JS）**默认不开放**：需要用户显式打开 `enable_evaluate`，
  且默认强制仅管理员（`evaluate_require_admin` 优先于 `admin_only` 与白名单），
  开启任一开关时插件启动都会打印针对性的安全提醒
- 全程不使用 `bsk session stop --all`，只按精确 id 停止自己的会话

### 修复（开发期发现，均为"只有真实环境才暴露"的类型）

- **stdin 自杀式取消**：`communicate()` 会立刻关闭 stdin，而环境变量设了
  `BSK_CANCEL_ON_STDIN_CLOSE=1`，导致 bsk 把「stdin 被关」当成用户按了
  Ctrl-C，命令在执行途中被自己取消（并发 8 个请求只有 5 个成功）。
  改为保持 stdin 打开、自行并发抽取两个管道
- **GBK 编码崩溃**：Windows 下 Python 默认用 cp936 解码，页面含阿拉伯文/
  俄文时抛 `UnicodeDecodeError`，且异常在 reader 线程抛出、主线程只看到
  `None`，极难定位。改为显式 UTF-8 + replace
- **`session stop` 不重试导致会话泄漏**：实测在有 navigate 失败过的场景下
  48 轮泄漏 6 轮（约 12.5%），泄漏的浏览器窗口会一直留着。改为有界重试
- **配置项形同虚设**：各命令硬编码超时、忽略用户的 `command_timeout_sec`。
  改为 `max(命令内置下限, 用户配置)` 的单一规则
- **文档夸大了整页截图的超时要求（实测推翻）**：README / ARCHITECTURE 曾写
  「整页截图必须同时调大插件的 `command_timeout_sec` 与 AstrBot 的
  `tool_call_timeout`，否则会被框架掐断」。实测长页面（Wikipedia 长条目）
  整页截图为 **11.72 / 11.11 / 10.91 秒**（1820x11741、4.5MB），短页面 2.91 秒，
  而框架默认上限 120 秒 —— 只用了约 1/10，留了 108 秒余量。该说法是照搬推理、
  没有实测造成的，已删除并改为基于实测的表述
- **可能被框架"悄悄掐断"（真问题，插件侧已修）**：整页截图的超时预算与框架默认
  上限同为 120 秒时，一旦超出，用户看到的是框架抛的英文
  `tool <name> execution timeout after 120 seconds.`，而不是插件写的中文提示，
  且「会话可能留下未完成状态」被掩盖。现改为读取框架的
  `agent_runner.config.misc.tool_call_timeout` 并把插件超时钳到
  「框架上限 − 5 秒」之下（读不到时不钳制，行为与改动前一致），
  启动时打印一条解释性告警（不是报错）
- **VOM 元素引用前缀丢失**：正则漏捕获 `e`，`@e1` 被存成 `"1"`，
  导致所有元素操作失效
- **截图清理失效**：清理函数只下探一层，而文件写在两层目录下，
  清理永远返回 0
- **权限提示与实现相反**：配置校验说白名单「不生效」，实际是白名单优先

[0.3.2]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.3.2
[0.3.1]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.3.1
[0.3.0]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.3.0
[0.2.0]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.2.0
[0.1.1]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.1.1
[0.1.0]: https://github.com/JosephTian876/astrbot_plugin_bsk_browser/releases/tag/v0.1.0

