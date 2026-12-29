# astrbot_plugin_bsk_browser

让 AstrBot 机器人操作你**已经登录好的真实浏览器**：打开网页、增量同步、多步批处理填表点击、无 JS 结构化读取表格与列表、处理原生弹窗、整页或直发聊天截图。

> 本插件是腾讯 [BrowserSkill](https://github.com/Tencent/BrowserSkill)（命令名 `bsk`，推荐 `0.7.1+` / 协议 `2.1`）的**第三方非官方集成**。
> 详见文末[合规声明](#11-合规声明)。

![架构图](docs/architecture.png)

上图展示了本插件的稳定分层架构：一次工具调用的完整链路、路径安全沙箱、可选陪伴小屋 CEP v2 桥接以及与 AstrBot 的边界。
想放大看细节、切换明暗主题、按导览视图聚焦链路或点击模块查看职责，用浏览器直接打开可交互版本：
[`docs/architecture.html`](docs/architecture.html)（结构清单见 `docs/architecture.json`）。

---

## 1. 这是什么

一句话：它把 `bsk` 这个命令行工具包成机器人能直接调用的静态工具集，而 `bsk` 能指挥你桌面上那个已经登录好的浏览器。

平时你能直接看网盘、邮箱、后台系统，是因为浏览器里存着你的登录状态（Cookie、已登录的账号）。本插件让机器人借用同一个浏览器干活 —— 所以那些需要登录才能看的页面，它也能直接读、直接操作。

整条链路是一条清晰的单向调用链：

```
 你（在 QQ / Telegram 等平台对机器人说话）
      │  「用浏览器打开 example.com，提取表格并截一张图发我」
      ▼
┌─────────────┐
│   AstrBot   │  收到消息 → 交给大模型 → 模型决定调用哪个静态工具
└──────┬──────┘
       │  调用本插件注册的工具（bsk_session / bsk_plan / bsk_inspect / …）
       ▼
┌─────────────┐
│   本插件     │  权限门 → 参数校验 → 路径沙箱 → 翻译成 bsk 命令行
└──────┬──────┘
       │  异步无黑框子进程执行命令（UTF-8）
       ▼
┌─────────────┐
│  bsk 命令行  │  腾讯 BrowserSkill 提供（推荐 0.7.1+），需自行安装
└──────┬──────┘
       │  本地通信（扩展 / Firefox WebDriver BiDi）
       ▼
┌─────────────┐
│  浏览器扩展  │  装在 Chrome / Edge / Firefox 里，需自行安装
└──────┬──────┘
       ▼
┌─────────────┐
│ 你已登录的   │  插件会让它开一个专用窗口（Agent Window）来干活
│   浏览器     │
└─────────────┘
```

**先记住三个事实**：

- 本插件**不包含** `bsk`，也不包含浏览器扩展。这两样都要你自己装（见第 3 节）。
- 「Agent Window」是 `bsk` 在你浏览器里开出的专用窗口，机器人就在这个窗口里操作网页（也支持临时借用你已打开的标签页，并在结束时自动归还）。
- 它是一个浏览器会话（session）：会话存续期间网页状态（当前页、填了什么）会保留，直到你让它关掉、或空闲超过设定时长被自动回收。

---

## 2. 和别的浏览器插件有什么不同

**核心区别只有一条：复用你已登录的账号。**

AstrBot 生态里已有的浏览器类插件，绝大多数是「另开一个干净的无头浏览器」—— 程序在后台启动一个全新的、空的浏览器去访问网页。问题在于：

| 场景 | 「干净的无头浏览器」 | 本插件 |
|---|---|---|
| 打开公开网页（新闻、文档） | ✅ 可以 | ✅ 可以 |
| 打开你的网盘 / 邮箱 / 后台系统 | ❌ 没有登录状态，只会跳到登录页 | ✅ 直接就是你登录好的状态 |
| 需要短信验证码的站点 | ❌ 机器人拿不到验证码 | ✅ 你自己在浏览器里登录一次，或由 `request-help` 请你现场协助 |
| 页面操作影响真实账号 | ❌ 影响的是那个临时浏览器 | ⚠️ 影响你自己真实的账号（这是能力，也是风险） |

代价很直接：**它不是安全沙箱**。机器人操作的就是你日常在用的那个浏览器、那些账号。所以本插件默认只允许 AstrBot 管理员使用，并对本地文件上传、下载、观察文件读取与任意 JS 执行实施严格门控（见第 5、10 节）。

---

## 3. 安装前置条件

需要三样东西，缺一不可。插件不会替你装其中任何一样。

### 3.1 安装 `bsk` 命令行工具

`bsk` 是腾讯 BrowserSkill 项目提供的命令行工具，本项目只是调用它。**推荐安装 `bsk 0.7.1` 及以上版本**（完整支持协议 `2.1`、增量 `@vom-diff 1`、多步批处理 `plan`、无 JS `read`/`extract`、原生弹窗处理、Intent WAL 与 Firefox BiDi）。

**Windows（PowerShell）**：

```powershell
irm https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.ps1 | iex
```

默认装到 `C:\Users\<你的用户名>\.local\bin\bsk.exe`
（例如 `C:\Users\Alice\.local\bin\bsk.exe`）。

**macOS / Linux**：参考 [BrowserSkill 官方仓库](https://github.com/Tencent/BrowserSkill)，一般落在 `~/.local/bin/bsk`。

怎么确认装好了 —— 新开一个终端窗口执行：

```powershell
bsk --version
```

能打印版本号（如 `bsk 0.7.1`）就说明装好了。如果提示「不是内部或外部命令 / command not found」，说明没装成功，或者装完没有重开终端（PATH 需要新开窗口才生效）。

### 3.2 安装浏览器扩展

在 Chrome / Edge（需要 Chromium 125 或更新版本）或 Firefox（可搭配 WebDriver BiDi 增强模式）里安装 BrowserSkill 配套的浏览器扩展，安装方法同样见[官方仓库](https://github.com/Tencent/BrowserSkill)。

装完后必须确认一件事：扩展图标显示「已连接」。

- 显示未连接时：确认浏览器是开着的、扩展是启用状态，然后点一下扩展图标看它的提示。
- 这一步没做好，后面所有工具都会报「没有已连接的浏览器」之类的错误。

### 3.3 让 AstrBot 能找到 `bsk`

两种方式，推荐第二种：

1. 让系统 PATH 能找到 `bsk`（配置里 `bsk_path` 填 `bsk`，这是默认值）。
   缺点：AstrBot 若以开机自启方式运行，可能没继承到装 `bsk` 之后的新 PATH。
2. 在插件配置里直接填绝对路径（最稳妥），例如 `C:\Users\Alice\.local\bin\bsk.exe`。

### 3.4 自检

三步做完后，在终端执行 `bsk doctor`，它会检查环境并告诉你还缺什么。
另外 `bsk browsers --json` 可以看到当前有哪些浏览器连上了，也可以直接在聊天里对机器人说「检查一下浏览器环境」（调用 `bsk_session(action="status")`）。

---

## 4. 安装本插件

**第 1 步**：在 AstrBot 插件市场搜索「我会用浏览器」直接安装，或把整个 `astrbot_plugin_bsk_browser` 文件夹（注意：是文件夹本身，不是里面的文件）放到 AstrBot 的插件目录：

| 系统 | 插件目录 |
|---|---|
| Windows | `C:\Users\<你的用户名>\.astrbot\data\plugins\` |
| Linux / macOS | `~/.astrbot/data/plugins/` |

放好后路径应该长这样：`C:\Users\Alice\.astrbot\data\plugins\astrbot_plugin_bsk_browser\main.py`

> 目录名必须是 `astrbot_plugin_bsk_browser`，`main.py` 必须直接位于该目录里。
> 如果多套了一层文件夹（变成 `...\astrbot_plugin_bsk_browser\astrbot_plugin_bsk_browser\main.py`），插件会加载失败。

**第 2 步**：打开 AstrBot WebUI → 插件管理 → 重载插件（Reload）。

**第 3 步**：确认插件出现在列表里且状态为已启用。没出现就去 AstrBot 日志里看有没有报错。

**第 4 步**：在插件配置页填写 `bsk_path`（见 3.3），保存后重载插件。

---

## 5. 配置项说明

在 AstrBot WebUI 的插件配置页可以修改以下 **31 项**。默认值以下表为准（与 `_conf_schema.json`、`bsk/config.py` 经自动化测试 100% 校验一致）。

| 配置项 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `enabled` | 布尔 | `true` | 插件总开关。关掉后所有浏览器工具直接拒绝调用，重载时自动释放已有会话，不必卸载插件。 |
| `bsk_path` | 字符串 | `"bsk"` | `bsk` 可执行文件的位置（推荐 `0.7.1+`）。填 `bsk` 表示从系统 PATH 查找；找不到时改填绝对路径，如 `C:\Users\Alice\.local\bin\bsk.exe`。 |
| `browser_instance_id` | 字符串 | `""`（空） | 指定用哪个浏览器。留空即可：插件会自动选用唯一一个已连接的浏览器；同时连了好几个时才会报错要求你指定。 |
| `command_timeout_sec` | 浮点 | `60.0` | 所有常规浏览器命令的统一超时（范围 5–110 秒）。每条命令另有一个内置下限（打开网页 45 秒、读取页面 15 秒、交互 30 秒等），插件取两者中较大的那个 —— 调大一定生效，调小也不会让慢命令提前失败。 |
| `fullpage_timeout_sec` | 浮点 | `120.0` | 整页截图（`full_page=true`）最多等多久，范围 30–600 秒。它只管浏览器操作这一段耗时，与模型生成回复的快慢无关（模型出字慢不是调大这一项能解决的）。实测长页面约 11.7 秒、短页面约 2.9 秒，默认 120 秒已有约 10 倍余量，通常不用改。它不影响视口截图。⚠️ 注意 AstrBot 自己也有一层上限，见第 9 节第 1 条。 |
| `max_sessions` | 整数 | `3` | 最多同时开几个浏览器会话（范围 1–10）。每个会话占一个 Agent Window，超出后自动关闭最久未用的那一条。 |
| `admin_only` | 布尔 | `true` | **只允许 AstrBot 管理员使用。强烈建议保持开启**，详见下方说明。 |
| `allowed_users` | 列表 | `[]`（空） | 额外放行的用户 ID 白名单。名单里的人即使不是管理员也能使用常规浏览器操作（但不影响 `evaluate_require_admin`）。 |
| `session_scope` | 字符串 | `"umo"` | 会话隔离方式。`umo` = 按聊天窗口隔离（同群共用一条，私聊独立）；`user` = 在此基础上再按人拆开（群里每个人各自独立一条会话，互不串页）。 |
| `idle_release_sec` | 浮点 | `240.0` | 空闲多久主动关掉浏览器会话并归还借用标签页（范围 **60–3600 秒**，默认 4 分钟）。插件会自动将 `bsk` 的 `BSK_SESSION_IDLE` 设为「本项 + 60 秒」，避免 `bsk` 抢先回收。 |
| `screenshot_dir` | 字符串 | `""`（空） | 截图保存目录。留空默认落在插件数据目录下的 `shots`（`data/plugin_data/astrbot_plugin_bsk_browser/shots`）并定期清理。 |
| `journal_path` | 字符串 | `""`（空） | 会话所有权台账位置。留空默认落在插件数据目录下的 `sessions.json`，用于 AstrBot 意外崩溃重启后精确回收本插件遗留窗口。 |
| `max_page_chars` | 整数 | `8000` | 单次读网页或执行 JS 返回给模型的字符上限（范围 `0–50000`，`0` 表示完全信任 `bsk 0.7.1+` 原生 4–6 KiB 紧凑预算不做二次截断，正数截断时尽量保留尾部恢复提示）。配合 `sync(find=...)` 或 `read`/`extract` 可进一步节省上下文。 |
| `vom_render_mode` | 字符串 | `"native"` | 页面 VOM 渲染模式。`native`（默认）原生透传 `bsk 0.7.x` VOM v2 树状缩进、全部 `@eN` 元素与 `@vom-diff 1` 增量块；`legacy_summary` 回退旧版中文平铺摘要。 |
| `controller_name` | 字符串 | `""`（空） | 浏览器控制条显示名称（1–80 字符，可选）。留空且已联动陪伴小屋 CEP v2 时自动读取当前角色公开昵称。 |
| `controller_color` | 字符串 | `""`（空） | 浏览器控制条徽章颜色（`#RRGGBB`，可选，需配合显示名称生效）。留空时优先读取 CEP 角色主题色。 |
| `controller_project` | 字符串 | `""`（空） | 浏览器控制条项目标签（1–120 字符，如 `AstrBot`，可选）。 |
| `legacy_tools` | 布尔 | `false` | 是否注册旧版兼容工具（`bsk_screenshot`/`bsk_close`/`bsk_status`/`bsk_logs`/`bsk_load_tools`）。**v0.6.0 起默认关闭且零能力损失**：环境诊断已合入 `bsk_session`，整页与直发聊天截图已合入 `bsk_inspect`，默认仅激活 **9 个精干静态核心工具**，每轮节省约 2,500–4,200 字符固定工具定义开销；老提示词仍需旧工具名时可随时开启。`bsk_evaluate` 不受本项影响。 |
| `legacy_fringe_tools` | 布尔 | `false` | 是否注册罕见的 3 个旧工具：`bsk_open`、`bsk_read`、`bsk_act`。默认关闭，仅在 `legacy_tools=true` 且旧提示词仍直接引用这三个名字时开启。 |
| `lazy_debug_tool` | 布尔 | `true` | 兼容保留项。自 v0.3.3 起，为杜绝轮中改写工具列表击穿大模型 KV 前缀缓存，`bsk_debug` 始终在启动期静态注册（在 AstrBot `deferred_tool_search` 模式下原生进入延迟工具索引池、常规对话零线协议开销），`bsk_load_tools` 保留为纯只读引导入口。 |
| `enable_evaluate` | 布尔 | `false` | **允许执行 JavaScript（高风险，默认关闭）。强烈建议保持关闭**。v0.4.0+ 已提供无 JS 结构化读取（`bsk_inspect` 的 `read` / `extract`），绝大多数场景无需开启 JS。 |
| `evaluate_require_admin` | 布尔 | `true` | 执行 JavaScript 仅限管理员。即使关闭了 `admin_only` 或配置了 `allowed_users` 白名单，只要本项开启，非管理员依然无法执行脚本。 |
| `enable_request_id` | 布尔 | `true` | 可恢复启动：建会话前写前落盘一次性令牌并预约启动，即使启动超时或回执丢失也能找回并清理已开出的窗口，防止留下孤儿窗口（见 6.6）。 |
| `enable_upload` | 布尔 | `false` | **允许网页上传本地文件（高风险，默认关闭）**。开启后可通过 `bsk_interact(action="upload")` 上传文件，但仍严格受下方目录白名单保护，禁止读取白名单外任何文件。 |
| `allowed_upload_dirs` | 列表 | `[]`（空） | 允许上传文件的额外本地目录白名单（仅 `enable_upload=true` 时生效）。留空时仅允许插件数据目录下的 `uploads/` 文件夹；切勿填写包含密钥、配置或私人资料的目录。 |
| `enable_download` | 布尔 | `true` | 允许捕获网页下载文件（`bsk_interact(action="download")`）。强制落盘到插件安全下载目录 `downloads/<session>/`，防路径穿越并按体积上限自动清理。 |
| `max_download_mb` | 整数 | `50` | 单个网页下载文件允许保留的最大体积（MB，范围 1–500）。超出上限自动删除并提示，避免撑满磁盘。 |
| `manage_daemon` | 布尔 | `false` | 由插件托管前台 `bsk daemon start --foreground`（Windows 受限环境专用，默认关闭）。仅当外层环境禁止 `bsk` 自动拉起独立后台守护进程（如 Job Object breakaway 限制）时开启；另支持遇到 Windows `os error 5` 自动切换前台守护自愈并按版本自适应 `--daemon-idle`；绝不误关外部已有 daemon。 |
| `enable_video` | 布尔 | `false` | 选配静态扩展工具：开启后在启动期静态启用 `bsk_video`（将任务标签页录制为 H.264 MP4 并导出到安全目录 `videos/`）。改完请重载插件。 |
| `enable_record` | 布尔 | `false` | 选配静态扩展工具：开启后在启动期静态启用 `bsk_record`（将用户在浏览器中的操作录制成语义 Trace 到 `traces/`）。改完请重载插件。 |
| `enable_recipe` | 布尔 | `false` | 选配静态扩展工具：开启后在启动期静态启用 `bsk_recipe`（管理与回放已审核的浏览器自动化工作流配方）。改完请重载插件。 |

### ⚠️ 关于 `admin_only`（默认开启）

**这是本插件最重要的一项配置。**

- 默认开启（`true`）：只有 AstrBot 管理员能调用这些工具（除纯只读环境自查 `bsk_session(status/browsers/list)` 与 `bsk_status` 外）。
- 一旦关闭（`false`）：**任何能给机器人发消息的人**都能操控你这台电脑上已登录的浏览器 —— 翻你的网页、点按钮、填表单、截图，包括网银、邮箱、公司内部系统。插件启动时也会在日志里打印一条警告。

只想给某个人用怎么办？不要关 `admin_only`，而是保持它开启，把对方的用户 ID 填进 `allowed_users`。对方被拒绝时提示里会带上自己的 ID，也可以去 AstrBot 日志里找 `sender_id`。白名单的优先级高于管理员检查 —— 被写进白名单的人即使不是管理员也能使用常规操作。

### ⚠️⚠️ 关于 `enable_evaluate`（默认关闭，请先读完再决定）

**这是本插件风险最高的功能，默认关闭。** 打开后，机器人可以在你已登录的页面里运行任意 JavaScript。

它和「点击、输入」或「无 JS 结构化读取（`read`/`extract`）」不是同一个量级的东西：

| | `bsk_interact` / `bsk_inspect(read/extract)` | `enable_evaluate` 打开后 |
|---|---|---|
| 你能看见吗 | 交互动作显示在浏览器窗口里；无 JS 读取不改页面状态 | 看不见。脚本在后台静默运行 |
| 能读到什么 | 页面可见内容与受限字段 | 页面上一切：邮箱正文、后台数据、隐藏字段、登录凭证（token） |
| 能发请求吗 | 只能通过点按钮间接触发 | 可以直接带着你的登录状态发请求、提交表单 |
| 页面的确认框 | 会正常弹出、可由 `bsk_assist(dialog_*)` 或人工处理 | 被自动点「确定」（实测确认，你根本看不到那个弹窗） |

**保持关闭有什么影响**：绝大多数场景没有影响。读网页、点按钮、多步填表、抽取表格/列表、整页截图发图全都不需要它。

确实需要时怎么开（两步，缺一不可）：

1. 打开 `enable_evaluate`；
2. 确认 `evaluate_require_admin` 保持开启（默认就是开启的）。

第 2 项刻意设计成「要单独关一次」：即使你把 `admin_only` 关掉了、或者把某人加进了 `allowed_users` 白名单，只要这一项是开启的，非管理员就依然不能执行脚本。要真正放开，需要你明确做两次决定。

### 怎么查 `browser_instance_id`

只有在你同时连了多个浏览器、需要指定其中一个时才要填。步骤：

1. 直接对机器人说「列出已连接的浏览器」（调用 `bsk_session(action="browsers")`），或在终端执行 `bsk browsers --json`；
2. 在输出里找到 `instance_id` 字段，它形如 `a1b2c3d4`（一串短十六进制字符）；
3. 把这个值填进配置。

> **注意**：输出里的 `label` 字段经常是空的，不能用它来指定浏览器，请认准 `instance_id`。插件内部也只认 `instance_id`。

---

## 6. 9 个默认核心静态工具 + 可选扩展与兼容旧工具

插件一共定义 **21 个工具**（9 个核心静态工具 + 3 个选配静态扩展工具 + 9 个兼容/高危工具），**v0.6.0 起默认仅静态激活 9 个精干核心工具**（比官方 `bsk mcp` 的 11 个更精简，零能力损失、100% 启动期静态确定性注册且防框架收尾覆写复活，完整保护大模型 KV 前缀缓存）：

- **9 个默认核心静态工具（默认启用，推荐子智能体如 `butler` 管家工具白名单直接对齐此 9 个名字）**：
  `bsk_session`、`bsk_page`、`bsk_inspect`、`bsk_plan`、`bsk_ledger`、`bsk_interact`、`bsk_tabs`、`bsk_assist`、`bsk_debug`
- **3 个选配静态扩展工具（默认静态停用 `active=False`，共 13 个 action）** —— `bsk_video`（录屏）、`bsk_record`（操作录制）、`bsk_recipe`（工作流配方），按配置在启动期静态开启，平时零上下文开销；
- **独立高危工具（默认静态停用 `active=False`）** —— `bsk_evaluate`：仅在显式开启 `enable_evaluate=true` 时于启动期激活（同时保留运行时双重管理员锁纵深防线）；
- **8 个兼容旧工具（含 `bsk_load_tools`，默认静态停用 `active=False`）** —— `legacy_tools=true` 时恢复 `bsk_screenshot` / `bsk_close` / `bsk_status` / `bsk_logs` / `bsk_load_tools`；再开启 `legacy_fringe_tools=true` 恢复 `bsk_open` / `bsk_read` / `bsk_act`。

默认静态激活数 = **9 个核心静态工具**。

你不需要记这些名字 —— 直接对机器人说人话就行，模型会自己决定调哪个。下表供你排查问题或配置子智能体白名单（如 `butler`）时对照。

### 6.1 九个默认核心静态工具 + 三个选配扩展工具

#### 默认核心静态工具（默认启用，9 个）

| 工具名 | 做什么 | `action` 取值 | 模型通常在什么时候调用 |
|---|---|---|---|
| `bsk_session` | 管理会话、单子进程一键打开与增量同步、控制条角色徽章/显式前置（`focus`）、等待人工交还、环境诊断与 Firefox BiDi 增强模式。 | `start`、`stop`、`list`、`open`、`sync`、`wait`、`status`、`browsers`、`diagnostics`、`browser_enhance`、`browser_enhance_status`、`browser_restore_normal`（12 个） | 优先用 `open` 一键打开并紧凑同步（冷启动自动隔离 `--scope`、单子进程建会导航并缓存协作凭证；支持 `focus=true` 与 `agent_name`/`project`/`controller_color` 徽章）；用 `sync` 增量同步（支持 `compact`/`find`/`start_line`/`save_full`）；用户接管标签页后用 `wait` 等待交还；排查版本漂移与连接状态用 `status` / `browsers`（支持非管理员自助排查）；`diagnostics` 在 `bsk >= 0.7.2` 上导出脱敏诊断包到 `diagnostics/`。 |
| `bsk_page` | 页面导航、历史前后退、刷新、等待加载与等待元素就绪。 | `navigate`、`back`、`forward`、`reload`、`wait`、`wait_for_element`、`wait_ms`（7 个） | 打开网址、刷新（可 `hard` 绕缓存）、等待页面生命周期，或用 `wait_for_element` 等待目标元素进入 `visible`/`hidden`/`attached`/`detached` 状态。 |
| `bsk_inspect` | 读取与无 JS 结构化抽取页面内容、离线查阅观察文件、按条件过滤控制台/网络日志，以及**视觉模型直返看图 + 整页/直发聊天截图**。 | `observe`、`snapshot`、`html`、`screenshot`、`console`、`network`、`read`、`extract`、`view`（9 个） | 读页面用 `observe`（支持 `probe_hover`，默认原生透传 VOM v2）；无 JS 读字段/抽表格列表用 `read` / `extract`（`csv` 自动安全落盘到沙箱并返回路径与预览，支持 `csv_safe`）；`network` 支持 `failed` / `url` 过滤，`console` 支持 `level` / `include_browser` 过滤；`screenshot` 支持 `full_page=true`、`scope`、`return_image_to_llm`（视觉模型直返 `ImageContent` 看图）与 `send_to_user=true` 直接发图。 |
| `bsk_plan` | 多步原子批处理与单步同步执行（显著削减对话轮次，遇错完整返回进度、副作用状态与 `post` 页面观察）。 | `run`、`step`（2 个） | 需要连续填表、勾选、点击搜索并等待结果时，用 `run` 一次性按序提交 1–20 步（单步前置断言 `expect` 写在 `steps[i]` 内）；单步同步用 `step`（9 个动作，支持顶层 `expect`）。 |
| `bsk_ledger` | 查看或核销 Intent WAL 中挂起的未知状态操作台账。 | `status`、`resolve`（2 个） | 当上一步写操作因断连进入 `uncertain` 写保护态时，先通过 `status` 或人工观察确认真实状态，再用 `resolve` 安全解除写保护（不必销毁整条会话）。 |
| `bsk_debug` ⚠️ | 网络抓包与调试：性能分析、请求证据、导出与显式流量控制。**启动期静态注册**。 | `performance`、`aggregate`、`duplicates`、`capabilities`、`activity`、`wait`、`pin`、`unpin`、`start`、`stop`、`status`、`requests`、`request`、`operations`、`operation`、`console`、`pages`、`export`、`rules`、`rule_add`、`rule_enable`、`rule_disable`、`rule_remove`、`replay`（24 个） | 排查接口返回、慢请求、重复请求，或拦截/改写/重放请求。⚠️ `replay` 会带着登录态重发真实请求（可能改动服务端数据）；`rule_add` / `rule_enable` 能改写或伪造返回。 |
| `bsk_interact` | 与页面交互：点击、输入、按键（支持 `@eN` 与 CSS 选择器）、滚动、拖拽、单轮操作合并同步（`sync_after`）、白名单上传与安全沙箱下载。 | `click`、`hover`、`wheel`、`scroll-to`、`focus`、`blur`、`fill`、`select`、`press`、`drag`、`upload`、`download`（12 个） | 点击、填表、拖拽排序，或在开启对应配置后受沙箱保护地上传/下载文件。支持 `sync_after=true` / `until_visible`（经 `bsk step` 一次完成操作与页面同步）、`no_popup_tracking`、`trusted`（Firefox 增强）与 `expect` 前置断言。 |
| `bsk_tabs` | 管理当前会话可见的标签页。 | `list`、`create`、`select`、`close`、`borrow`、`return`（6 个） | 多页切换，或用 `borrow` 临时借用用户已打开的标签页、用完 `return` 归还（停止会话时自动归还）。 |
| `bsk_assist` | 窗口尺寸、完整设备模拟、求助真人、原生 JS 弹窗处理与挂起操作恢复（含挂起下载落盘）。 | `resize`、`emulate`、`request-help`、`dialog_status`、`dialog_accept`、`dialog_dismiss`、`operation_await`、`operation_cancel`（8 个） | 响应式与设备模拟（支持预设及 `dpr`/`ua`/`touch` 等进阶覆盖）；遇到扫码/验证码用 `request-help`；遇到 `alert`/`confirm`/`prompt` 卡死（`EXIT_DIALOG_PENDING=6`）时用 `dialog_*` 与 `operation_await`（支持传 `filename` 安全保存挂起的下载）彻底解套。 |

#### 选配静态扩展工具（默认静默关闭，3 个 / 14 action）

| 工具名 | 开启配置 | `action` 取值 | 说明 |
|---|---|---|---|
| `bsk_video` | `enable_video=true` | `start`、`status`、`stop`、`save`、`list`、`discard`（6 个） | 将任务标签页录制为 H.264 MP4 并导出至插件安全目录 `videos/`。 |
| `bsk_record` | `enable_record=true` | `start`、`stop`（2 个） | 将用户在浏览器中的真实操作录制成语义 Trace 文件至 `traces/`。 |
| `bsk_recipe` | `enable_recipe=true` | `list`、`show`、`draft`、`save`、`run`、`rm`（6 个） | 管理、起草、沙箱暂存校验保存（`save`）并免逐轮推理回放已审核的浏览器自动化工作流配方。 |

几点需要知道的行为：

- **`bsk_debug` 与全部静态工具的 KV 缓存保护**：自 v0.3.3 起彻底消除轮中动态改写 `req.func_tool`。开启 AstrBot 4.30+ `deferred_tool_search` 时，所有静态工具原生落入冻结延迟索引池，常规对话线协议 `tools` 前缀零额外抖动；常规模式下整段对话工具前缀字节稳定可缓存。
- **`bsk_inspect(action="screenshot")` 支持视觉模型直返看图、整页与直接发图**：`bsk_inspect` 支持 `full_page=true`、`scope`、`return_image_to_llm`（自动检测多模态模型并直返 `CallToolResult(ImageContent + TextContent)` 看图）与 `send_to_user=true`（通过 `event.image_result` 直接向聊天发图）。不再需要为了发图或整页截图而保留旧工具 `bsk_screenshot`。
- **`bsk_session(start/open)` 的 `focus` 与控制条角色徽章**：默认在后台打开 Agent Window、不抢桌面焦点；需用户扫码/观察演示时可显式传 `focus=true` 弹到前台；支持 `agent_name`/`project`/`controller_color` 并自动读取配置或 CEP v2 角色公开身份。
- **`bsk_assist(request-help)` 的 `outcome` 语义**：只有 `continued` 与 `completed` 表示真人已完成；`cancelled` / `timed_out` / `navigated` / `disabled` 均不是继续信号，插件会如实转达给模型。

### 6.2 兼容旧工具与高危工具分组

0.1.x 时代的单动作工具与只读调试引导工具均默认静态停用（`active=False`），按需通过配置项恢复：

| 分组 | 工具名 | 由哪一项配置控制 | 默认 | 现代替代 |
|---|---|---|---|---|
| core + 引导（5 个） | `bsk_screenshot`、`bsk_close`、`bsk_status`、`bsk_logs`、`bsk_load_tools` | `legacy_tools` | **不注册（停用）** | `bsk_inspect(screenshot)` / `bsk_session(stop/status)` / `bsk_inspect(console/network)` / `bsk_debug` |
| fringe（3 个） | `bsk_open`、`bsk_read`、`bsk_act` | `legacy_tools` + `legacy_fringe_tools` | **不注册（停用）** | `bsk_session(open)` / `bsk_page` / `bsk_inspect` / `bsk_interact` |
| 独立高危（1 个） | `bsk_evaluate` | `enable_evaluate` + `evaluate_require_admin` | **不注册（停用）** | 绝大多数读表场景优先用 `bsk_inspect(read/extract)` |

### 6.3 关于默认 9 工具瘦身与子智能体白名单对齐

自 `v0.6.0` 起，**`legacy_tools` 默认关闭（`false`）**，且 **`bsk_evaluate` 在 `enable_evaluate=false` 时启动期静态停用**，默认仅向模型暴露 **9 个精干静态核心工具**（零能力损失、并防止框架启动收尾覆写复活禁用工具）：

```
bsk_session, bsk_page, bsk_inspect, bsk_plan, bsk_ledger, bsk_interact, bsk_tabs, bsk_assist, bsk_debug
```

- 相比 `v0.5.1` 默认的 15 个活跃工具，少注册 6 个冗余/未启用工具，每轮直接省下约 **2,500–4,200 字符**固定工具定义开销；
- 若使用代理女仆 / 子智能体（例如 `butler` 管家）并为其配置工具白名单，请同步更新为上述 9 个核心工具名，避免残留旧版工具或已停用的 `bsk_evaluate`；
- 3 个选配工具（`bsk_video` / `bsk_record` / `bsk_recipe`）默认静默关闭，平时零上下文开销；
- 若在 AstrBot 4.30+ 中开启 `tool_schema_mode="deferred_tool_search"`，全部静态工具进一步由宿主按需检索，常规对话的线协议工具前缀开销近乎归零，同时保持 KV 前缀缓存 100% 稳定。

两个已知限制：

1. 注册期开关（`legacy_tools` / `legacy_fringe_tools` / `enable_evaluate` / `enable_video` / `enable_record` / `enable_recipe`）**只在插件重新加载时生效**；
2. 若在 AstrBot WebUI 的「扩展 → 组件」里手动停用过某个工具，本插件绝不会强制重新激活它，框架侧手动停用始终优先。

### 6.4 `bsk_act` 支持的动作（兼容旧工具参考）

`action` 参数统一推荐下划线写法（横线写法如 `scroll-to` 会自动归一化）：

| 动作 | 作用 | 必填参数 |
|---|---|---|
| `click` | 点击元素 | `target` |
| `fill` | 输入文字 | `target`（`value` 留空等于清空） |
| `press` | 按键 | `key_spec`（如 `Enter`、`Escape`、`Ctrl+A`）；`target` 可选 |
| `select` | 下拉框选择 | `target`、`value` |
| `hover` | 鼠标悬停 | `target` |
| `scroll_to` | 滚动到元素 | `target` |
| `wheel` | 滚轮滚动 | `delta_y` / `delta_x` |
| `focus` / `blur` | 聚焦 / 失焦 | `target` |
| `reload` / `navigate_back` / `navigate_forward` / `wait_for_navigation` | 刷新 / 后退 / 前进 / 等待加载 | — |

### 6.5 与 BrowserSkill 的对应关系

本插件 13 个静态工具族与腾讯 BrowserSkill `0.7.1` 命令结构保持高度一致（工具名统一使用 `bsk_` 前缀，同时接受 `snake_case` 与 `camelCase` 参数）：

| 本插件 | BrowserSkill 对应能力 | 说明 |
|---|---|---|
| `bsk_session` | `browser_session` / `open` / `sync` / `status` / `browsers` / `browser enhance` | 会话管理、一键打开与增量同步、三方版本体检与 Firefox BiDi 增强 |
| `bsk_page` | `browser_page` / `wait-for-element` / `wait-ms` | 导航、历史、刷新、页面加载与元素状态等待 |
| `bsk_inspect` | `browser_inspect` / `read` / `extract` / `view` | 页面观察、无 JS 结构化读取与表格抽取、离线查阅、日志与整页/直发截图 |
| `bsk_plan` | `plan` / `step` | 1–20 步原子批处理与单步同步（含 `until_visible` / `expect`） |
| `bsk_ledger` | `ledger` | Intent WAL 未知状态核查与安全核销 |
| `bsk_debug` | `debug`（24 个子动作） | 抓包、慢请求/重复请求分析、导出、流量规则与重放 |
| `bsk_load_tools` | （本插件独有只读引导） | 兼容既有提示词的只读调试速查入口 |
| `bsk_interact` | `browser_interact` / `drag` / `upload` / `download` | 页面交互、拖拽、白名单文件上传与安全沙箱下载 |
| `bsk_tabs` | `browser_tabs` | 标签页管理与用户标签页借用/归还 |
| `bsk_assist` | `browser_assist` / `dialog` / `operation` | 窗口尺寸、设备模拟、求助真人、原生 JS 弹窗与挂起操作恢复 |
| `bsk_video` / `bsk_record` / `bsk_recipe` | `video` / `record` / `recipe` | 默认静默关闭的 3 个选配静态扩展工具 |

**本插件超出 BrowserSkill 的部分**：独立门控的 `bsk_evaluate`（执行任意 JS）、`bsk_inspect(screenshot, send_to_user=true)` 直接发图到聊天、可恢复启动台账、以及可选的陪伴小屋 CEP v2 能力面板桥接。

> 本插件与腾讯没有任何隶属关系，工具命名沿用 `bsk_` 前缀是为了与历史版本保持连续并避免与生态内其它 `browser_*` 插件撞名，不代表官方。详见第 11 节。

### 6.6 可恢复启动：启动超时不再留下孤儿窗口

开启 `enable_request_id`（默认开启）时，插件采用「写前落盘 → 预约 → 启动 → 认领」四步协议：

1. 生成一次性令牌，**在发命令之前**先写进会话台账 `sessions.json`；
2. 凭令牌调用 `bsk session request <令牌> --prepare` 向 daemon 预约（只记账、不开窗口）；
3. 带 `--request-id <令牌>` 执行 `session start`；
4. 成功后调用 `--claim` 认领。

无论第 3 步发生超时、断连还是进程被强杀，插件都能凭令牌反查并关闭已开出的窗口，彻底消除永久孤儿窗口（实测仅在新建会话时多花约 80ms）。台账不可写时自动退回普通启动，不瘫痪浏览器功能。

### 6.7 可选集成：陪伴小屋 CEP v2 能力面板与活动租约（`cep_bridge.py`）

自 `v0.5.0` 起，本插件在顶层提供独立的 `cep_bridge.py` 适配模块，按需对接「陪伴小屋」（`astrbot_plugin_private_companion`）的通用 CEP v2 协议（`companion.capability-panel.v1` + 可选 `activity_lease`）：

- **零强依赖、未装静默**：未安装陪伴插件或宿主协议版本不匹配时为 O(1) 静默无操作，本插件可完全独立运行；
- **严格 MIT-Safe 边界**：`cep_bridge.py` 位于顶层（独立于 `bsk/`），零 `astrbot`、零 `logging`、零 `astrbot_plugin_private_companion` 内部导入，全部交互仅经鸭子类型 `extension_api` 与纯 JSON 字典完成；
- **能力面板（`bsk_browser.main` → `action.capabilities` 槽位）**：
  - 实时展示脱敏后的活跃会话数、BSK CLI / Daemon / Extension 版本健康态与只读安全态势标签（零密钥、零本机绝对路径暴露）；
  - 仅开放 **8 项安全运行参数**热更新（`enabled`、`max_sessions`、`idle_release_sec`、`max_page_chars`、`command_timeout_sec`、`session_scope`、`enable_download`、`max_download_mb`），原子拒绝 10 项高危开关与本地路径键（如 `admin_only`、`enable_evaluate`、`enable_upload`、`bsk_path` 等）；
  - 提供 **3 项安全运维动作**：立即体检 BSK 环境（`probe_status`）、清理空闲会话（`reap_idle`）与一键释放全部受管会话（`release_all`，带内联二次确认）；
- **安全红线**：绝不向陪伴小屋注册 `web.fetch_article` 或任何公网网页抓取服务提供方，严格隔离用户已登录浏览器 Cookie 与不可信网页内容；可选 `activity_lease` 默认 fail-closed，仅在用户于陪伴侧授权后在活跃浏览器会话期间轻轻持有租约。

---

## 7. 使用示例

直接对机器人说人话就行（不用记工具名或参数）：

**一键打开并增量阅读**

> 用浏览器打开 example.com，告诉我这个页面写了什么

**多步批处理填表与搜索（`bsk_plan`）**

> 在页面搜索框里输入「AstrBot」，勾选只看最新，点搜索并等结果列表出来后把前 5 条告诉我

**无 JS 抽取结构化表格（`bsk_inspect(extract)`）**

> 把这个页面里的价格对比表直接整理成表格发给我

**处理原生弹窗（`bsk_assist`）**

> 页面弹出确认框卡住了，帮我看一下弹窗内容并确认继续

**截图并直接发到聊天**

> 截个图给我看看
>
> 截一张完整的整页长图发给我

**收尾与环境体检**

> 关掉浏览器
>
> 浏览器怎么用不了了？检查一下环境和版本状态

---

## 8. 常见问题排查

遇到任何问题，第一步都可以对机器人说「检查一下浏览器环境」（调用 `bsk_session(action="status")`，不需要管理员权限），它会返回 `bsk` CLI、Daemon 与浏览器扩展的三方版本、协议健康检查建议及当前会话状态。

### 「提示找不到 bsk」

**原因**：AstrBot 进程的 PATH 里没有 `bsk`（常见于先启动 AstrBot 后安装 `bsk`，或开机自启未继承 PATH）。
**解决**：在插件配置里把 `bsk_path` 改填绝对路径，例如 `C:\Users\Alice\.local\bin\bsk.exe`（Windows 上漏写 `.exe` 插件也会自动补全重试）。

### 「提示没有已连接的浏览器」

1. 确认 Chrome / Edge / Firefox 正在运行且 BrowserSkill 扩展已启用；
2. 点击浏览器工具栏扩展图标，确认显示「已连接」；
3. 若仍未连接，重启浏览器或在终端执行 `bsk doctor` 按提示修复。

### 「提示三方版本漂移或协议不匹配」

当 `bsk` CLI、正在运行的 Daemon 与浏览器扩展版本不一致时，`bsk_session(action="status")` 会给出明确的健康检查建议。
**解决**：在终端执行 `bsk update --yes` 与 `bsk daemon restart`，并确认浏览器扩展已升级至匹配版本。

### 「Windows 受限环境下 bsk 无法拉起后台服务（Job Object breakaway）」

**解决**：在插件配置页开启 `manage_daemon`（托管前台 `bsk daemon start --foreground`）并重载插件。若外部已有 daemon 在跑，托管器会自动观望且绝不误关外部进程。

### 「提示仅限管理员」

**解决**（推荐第 2 种，不要关 `admin_only`）：

1. 把拒绝提示里的用户 ID 交给管理员；
2. 管理员将其填入配置的 `allowed_users`，保存并重载插件；
3. （不推荐）关闭 `admin_only` —— 这等于对所有能与机器人对话的人开放已登录浏览器。

### 「操作超时」

- 常规命令受 `command_timeout_sec`（默认 60 秒，上限 110 秒）与每条命令内置下限的较大值控制；
- 整页截图受 `fullpage_timeout_sec`（默认 120 秒，范围 30–600 秒）与 AstrBot `tool_call_timeout` 上限共同约束，详见第 9 节第 1 条。

### 「上一次操作结果未知（uncertain / Intent WAL）」

**这是刻意的安全设计，不是 bug。** 当点击/提交瞬间连接中断、结果无法确认时，插件绝不自动重试，而是将当前会话置入写保护态（只读观察、截图、查状态依然放行）。

**解决方式**：

1. 看一眼浏览器或让机器人只读观察，确认该操作是否已经生效；
2. 通过 `bsk_ledger(action="status")` 查看挂起条目，核实后用 `bsk_ledger(action="resolve")` 安全解除写保护继续操作；或者直接让机器人关掉会话重开。

---

## 9. 已知限制

诚实列出，请在安装前确认这些都能接受。

1. **整页截图（`full_page`）与超时钳制**：实测数据（本机，长页面为 Wikipedia 长条目）：
   - 短页面 `example.com`：视口截图 0.12 秒，整页截图 2.91 秒；
   - 长页面 Wikipedia：整页截图 11.72 / 11.11 / 10.91 秒（1820×11741，4.5 MB）。

   AstrBot 单次工具调用的默认上限是 120 秒，最慢的一次整页截图只用了它的约 1/10，留了 108 秒余量。所以**默认配置下整页截图就能用，什么都不用改**。

   整页截图的等待上限由插件配置里的 `fullpage_timeout_sec` 决定（默认 `120`，范围 30–600）。只有在页面或网络特别慢时才需要调大它 —— 而且必须两处一起调大，否则不会生效：

   1. 先把 AstrBot 主配置里的 `agent_runner` → `config` → `misc` → `tool_call_timeout` 调大（默认 `120`），然后重启 AstrBot；
   2. 再把插件配置里的 `fullpage_timeout_sec` 调大。

   **为什么必须两处一起调**：AstrBot 自己那一层是硬上限。插件会自动把它减去 5 秒当作内部超时的天花板，所以只调插件这一项、框架没放宽的话，实际并不会更久 —— 比如两边都是默认的 120 秒时，实际生效的是 115 秒（被钳到框架上限减 5 秒）；你在插件里填 600 也仍然是 115 秒。这样钳制能确保超时时由插件给出清晰中文提示，而不是被框架掐断成英文 `execution timeout`。

   > **注意**：`fullpage_timeout_sec` 管的是「调用浏览器这一段最多等多久」，与模型生成回复的快慢无关。AstrBot 的 `tool_call_timeout` 限制的同样是工具执行耗时，不包含模型出 token 的时间。另外，视口截图不受 `fullpage_timeout_sec` 影响，它走 `command_timeout_sec`（带 30 秒下限保护）。

2. **执行任意 JavaScript 与上传本地文件默认关闭**：`enable_evaluate` 与 `enable_upload` 默认均为 `false`。前者另有独立的强制管理员开关 `evaluate_require_admin=true`；后者开启后仍由 `bsk/sandbox.py` 强制限制在 `<data_dir>/uploads/` 与 `allowed_upload_dirs` 白名单目录内。
3. **需自行安装 `bsk` 与浏览器扩展**：插件既不包含也不分发它们，且需在浏览器里手动确认扩展已连接。
4. **Agent Window 共享真实登录态，不是安全沙箱**：机器人能访问你浏览器里已登录的一切站点，请只授予完全信任的用户（见第 10 节）。
5. **会话空闲回收后页面状态会丢失**：空闲超过 `idle_release_sec`（默认 240 秒，支持 **60–3600 秒**）后插件会主动关闭会话并归还借用标签页（插件自动把 `BSK_SESSION_IDLE` 设为比 `idle_release_sec` 多 60 秒，避免 `bsk` 提前回收）。重建的新会话停在空白页，原本打开的网页与输入不会恢复 —— 这是浏览器会话的固有性质。
6. **运行期数据统一落在插件数据目录并自动清理**：默认位于 `data/plugin_data/astrbot_plugin_bsk_browser/` 下：
   - `sessions.json`（会话所有权台账）
   - `shots/`（截图，自动保留最新 50 张并清理超过 1 天的旧图）
   - `downloads/`（安全下载沙箱，受 `max_download_mb` 限制并自动清理）
   - `uploads/`（默认允许上传的白名单目录）
   - `observations/`（`save_full` / `bsk_inspect(view)` 离线观察沙箱）
   - `videos/` 与 `traces/`（开启 `bsk_video` / `bsk_record` 时的产物目录）
   > 数据目录不可写时自动降级到系统临时目录，绝不阻断插件加载。

---

## 10. 隐私与安全提醒

**请认真读这一节。**

- 本插件能让机器人以你的身份操作网站。它读到的页面、点下的按钮、提交的表单，都是你真实账号下的行为。
- 请只给你信任的人使用，保持 `admin_only=true`。需要放行特定成员时请使用 `allowed_users`，不要随手关闭 `admin_only`。
- 插件本身不会把你的 Cookie 或密码发到第三方服务器，但**页面正文与截图会交给大模型处理**。请避免让它读取含敏感凭据或隐私信息的页面。
- 保持 `enable_evaluate=false`、`evaluate_require_admin=true` 与 `enable_upload=false`；确需上传文件时，仅将独立临时文件夹加入 `allowed_upload_dirs`，切勿加入用户主目录或包含配置文件/密钥的目录。
- `bsk/sandbox.py` 仅采用真实规范化路径校验（`Path.resolve().is_relative_to()`），拦截路径穿越与符号链接逃逸。
- 用完就说一句「关掉浏览器」，或在陪伴小屋面板点击「释放全部会话」，不要让会话长时间挂着。

---

## 11. 合规声明

本插件是 [Tencent/BrowserSkill](https://github.com/Tencent/BrowserSkill)（`bsk`）的**第三方非官方集成**，由社区开发者独立编写和维护，**与腾讯公司及其关联方没有任何隶属、赞助或背书关系**。

本插件**不包含**、也**不再分发** `bsk` 及其浏览器扩展的任何代码或二进制文件；`bsk` 需用户自行从其官方仓库安装，并受其自身许可证约束。

**命名说明**：为避免商标混淆，本插件名为 `astrbot_plugin_bsk_browser`，**刻意不使用 "BrowserSkill" 作为插件名或展示名**。

**致谢**：`bsk` / BrowserSkill 版权归腾讯及其贡献者所有。

---

## 12. 开源许可

本项目采用 **`MIT OR AGPL-3.0-or-later` 双许可**：你可以**任选其一**遵守，任选一个都是完整有效的授权 —— 这是 WordPress、Nextcloud 等生态长期使用的成熟做法。

- 选 **MIT**（全文见 [LICENSE](LICENSE)）：条款宽松，允许闭源使用，与 MIT 项目混用时没有额外负担。
- 选 **AGPL-3.0-or-later**（全文见 [LICENSE-AGPL](LICENSE-AGPL)，也可从 <https://www.gnu.org/licenses/agpl-3.0.txt> 获取）：采取最保守的合规立场，Copyleft 义务随之得到满足。

**为什么是双许可？** 本插件作为 AstrBot（AGPL-3.0）的同进程动态加载插件，业界对「插件是否构成衍生作品」尚无统一判例。双许可让两种立场都畅通无阻。`cep_bridge.py` 亦严格保持零 `astrbot_plugin_private_companion` 内部导入的纯字典边界，确保独立双许可不受任何外部插件污染。

**为什么 `LICENSE` 里只有 MIT 全文？** GitHub 的 licensee 只识别标准许可证文本，混入自定义双许可声明会导致侧栏显示 `Other` / `NOASSERTION`。将双许可声明放在本节、`LICENSE` 保留纯 MIT 全文、`LICENSE-AGPL` 保留完整 AGPL-3.0 全文后，两者均完整有效。

---

## 13. 开发与测试

### 项目结构

设计原则：**框架耦合只允许出现在 `main.py`；全仓 19 个产品模块零 `import logging`；`bsk/` 与顶层 `cep_bridge.py` 均零 `astrbot` 依赖。**

```
astrbot_plugin_bsk_browser/
├── main.py                  # 唯一 import astrbot 的框架适配层（2,875 行，21 个工具 handler）
├── cep_bridge.py            # 顶层 MIT-Safe CEP v2 桥接层（1,391 行，独立于 bsk/，零私有导入）
├── bsk/                     # 纯逻辑包（16,531 行 / 17 模块，零 astrbot、零 logging 依赖）
│   ├── __init__.py
│   ├── logger.py            #   LoggerLike 协议 + NullLogger 兜底（由 main.py 注入 astrbot.api.logger）
│   ├── paths.py             #   插件数据目录解析与降级（永不抛异常）
│   ├── models.py            #   数据模型（Session、PageObservation、Shot、Result 等）
│   ├── errors.py            #   7 档退出码（0–6）+ 129 项 RpcErrorReason 中文映射
│   ├── config.py            #   31 项配置强类型解析、边界夹取、框架超时与 tool_schema_mode 探测
│   ├── cooperation.py       #   bsk 0.4.x–0.7.1 协作控制协议与凭证生命周期
│   ├── daemon.py            #   CLI/Daemon/Extension 三方版本体检 + 可选前台 daemon 托管与自愈
│   ├── sandbox.py           #   纯 Path.resolve().is_relative_to() 严格路径沙箱
│   ├── runner.py            #   异步无黑框子进程调用（UTF-8、超时保护、BSK_SESSION_IDLE）
│   ├── session.py           #   会话隔离、单会话并发锁、request-id 可恢复启动、Intent WAL 写保护
│   ├── pages.py             #   VOM v1 / VOM v2 原生透传 / @vom-diff 1 增量文本解析与摘要截断
│   ├── shots.py             #   截图唯一路径、字节数与魔数校验、自动清理
│   ├── journal.py           #   会话所有权台账（原子写 + 损坏容错）
│   ├── tools.py             #   13 个静态工具族（95 action）规格唯一事实源、归一化与逐 action 校验
│   ├── service.py           #   核心业务编排
│   └── service_v040.py      #   bsk 0.7.1 扩展编排 Mixin（plan/read/extract/dialog/ledger/BiDi/选配）
├── docs/                    # v0.5.0 架构图（PNG + 可交互 HTML + JSON 结构清单）
├── tests/                   # 单元测试、契约测试、合规/隐私/发布自检脚本
├── metadata.yaml            # AstrBot 插件元信息（v0.7.0）
├── _conf_schema.json        # 31 项配置 schema
├── requirements.txt         # 纯标准库，零第三方依赖
├── ARCHITECTURE.md          # 架构设计、硬约束与关键决策文档
└── CHANGELOG.md             # 变更日志
```

### 跑测试

使用 AstrBot 自带的 Python 解释器（或任意 Python 3.12+ 环境）在仓库根目录运行：

```powershell
# 1. 全量单元测试（无需运行 AstrBot、无需真实浏览器）
python -m unittest discover -s tests
# 或使用 pytest：
python -m pytest tests/ -q

# 2. 配置一致性、合规核验、发布前自检与分层开关校验
python tests/verify_config_consistency.py
python tests/verify_compliance.py
python tests/verify_release_ready.py
python tests/verify_legacy_groups.py

# 3. L2 契约测试（在真实 AstrBot 环境验证 21 个工具注册与硬约束）
python tests/verify_astrbot_contract.py
```

另提供真实浏览器端到端验证脚本（需本机已装好 `bsk` 与扩展，仅访问 `example.com`）：

```powershell
python tests/verify_integration.py
```

### 为什么 `bsk/` 与 `cep_bridge.py` 均不 import `astrbot` 和 `logging`

- AstrBot 要求 `@filter.llm_tool` 装饰的函数定义在 `main.py`；将全部规格、校验、协议、沙箱与编排下沉到 `bsk/`，既能控制 `main.py` 体积，又能让全部纯逻辑脱离框架高速单测。
- AstrBot 插件市场规范要求日志必须来自 `astrbot.api`、禁止使用 Python 内置 `logging`。通过 `main.py` 注入 `astrbot.api.logger`、各子模块仅依赖 `bsk/logger.py` 的 `LoggerLike` 协议，同时满足「零内置 `logging`」与「纯逻辑解耦」两条硬约束，并由 `tests/test_logger_injection.py` 与 `tests/test_cep_bridge.py` 的 AST 扫描静态锁死。

---

## 相关链接

- 本插件使用的命令行工具（需自行安装）：[Tencent/BrowserSkill](https://github.com/Tencent/BrowserSkill)
- 运行框架：[AstrBot](https://github.com/AstrBotDevs/AstrBot)
