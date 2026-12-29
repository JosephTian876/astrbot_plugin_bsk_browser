"""bsk 的退出码与错误分类（适配 bsk 0.7.1 全量 RpcErrorReason）。

bsk 的退出码有 7 档（0–6，实测确认），错误 JSON 走 stdout 而不是 stderr，
结构是扁平的 ``{code, message, hint, exit_code, data?}``：

    {
      "code": "not_found",
      "message": "session not registered or already stopped",
      "hint": "run `bsk session list` to see current state",
      "exit_code": 1
    }

但有三种情况拿不到 JSON，调用方必须能容错：

1. clap 参数错误（例如写了不存在的 flag）→ stderr 纯文本，退出码 1；
2. 进程被我们杀掉（超时）→ 可能没有任何输出；
3. 极少数命令不带 ``--json`` 时输出人类可读文本。

因此判成败只看退出码，JSON 解析只是锦上添花。
"""

from __future__ import annotations

from typing import Any

# --- 退出码（来自 bsk 源码 render_error.rs，实测确认） ---

EXIT_OK = 0
"""成功。"""

EXIT_USER_ERROR = 1
"""用户错误：参数错误、沙箱限制、实体不存在（session 没了等）。

注意：clap 的参数解析失败与 0.7.0+ 的 cli_parse_error 也归到这一档。
"""

EXIT_PROTOCOL = 2
"""协议/传输层错误，包含 cancelled 与本地未预期的错误。"""

EXIT_BROWSER = 3
"""浏览器或 CDP 层错误（扩展断了、页面崩了等）。"""

EXIT_TIMEOUT = 4
"""命令超时。"""

EXIT_VERSION = 5
"""版本不匹配（CLI 与扩展协议版本对不上）。"""

EXIT_DIALOG_PENDING = 6
"""页面弹出原生对话框（alert/confirm/prompt/beforeunload），原操作被挂起。"""

# --- bsk 返回的 error code 字符串（对齐 bsk-protocol 0.7.1 ErrorCode） ---

CODE_UNKNOWN_METHOD = "unknown_method"
CODE_INVALID_PARAMS = "invalid_params"
CODE_NOT_FOUND = "not_found"
"""session/tab/browser 不存在或已停止。可以重建会话后重试。"""

CODE_SESSION_BUSY = "session_busy"
"""同一 session 上有 in-flight 命令。可以短暂等待后重试一次。"""

CODE_PERMISSION_DENIED = "permission_denied"
"""权限或协作策略拒绝（按 data.reason 细分为窗口归属、协作同步、人工接管、目标不可操作等）。"""

CODE_BROWSER_AMBIGUOUS = "browser_ambiguous"
"""同时连着多个浏览器，而用户没有指定用哪一个。必须改配置才能继续，重试无用。"""

CODE_MULTIPLE_BROWSERS_ONLINE = "multiple_browsers_online"
"""0.7.x 协议层多浏览器在线歧义错误码。"""

CODE_NO_BROWSER_CONNECTED = "no_browser_connected"
"""没有任何已连接的浏览器扩展。"""

CODE_USER_ABORTED = "user_aborted"
"""用户在浏览器浮层里主动点击了「停止任务」。禁止自动恢复或重试。"""

CODE_DIALOG_PENDING = "dialog_pending"
"""原生 JS 对话框挂起了当前操作。禁止重放提交，应通过 dialog/operation 工具处理。"""

CODE_UNSUPPORTED = "unsupported"
"""对端组件（daemon 或扩展）不支持该特性或协议版本过旧。"""

CODE_VERSION_TOO_OLD = "version_too_old"
"""对端组件协议版本过旧。"""

CODE_PAIRING_REQUIRED = "pairing_required"
"""本地连接或远程连接需要配对验证。"""

CODE_ENHANCED_MODE_REQUIRED = "enhanced_mode_required"
"""Firefox 当前能力需要启用 WebDriver BiDi 增强模式。"""

CODE_RESTART_BLOCKED = "restart_blocked"
"""Firefox 增强模式重启被阻断。"""

CODE_ENHANCE_UNSUPPORTED = "enhance_unsupported"
"""当前浏览器不支持增强模式。"""

CODE_ENHANCE_FAILED = "enhance_failed"
"""启用或退出 Firefox 增强模式失败。"""

CODE_CANCELLED = "cancelled"
"""可恢复启动的请求已被取消。

实测（bsk 0.3.2）：对已取消的令牌调 ``session start --request-id`` 返回
``exit=2`` + ``{"code": "cancelled", "message": "start request cancelled..."}``；
对 ``prepared`` 状态调 ``--claim`` 返回同一形状（``start request cannot be claimed``）。

它是"已按调用方的要求抑制"的成功语义，不是可重试的失败 ——
绝不能因此回退到不带 ``--request-id`` 的普通 start。
"""

# 这些 reason 出现在错误 JSON 的 data.reason 里，表示"动作可能已经生效"，
# 此时绝对禁止重试，否则可能重复点击/重复提交表单。
OUTCOME_UNKNOWN_REASONS: frozenset[str] = frozenset(
    {
        "extension_reconnected",
        "extension_disconnected",
        "input_outcome_unknown",
        "result_outcome_unknown",
        "transfer_outcome_unknown",
        "borrow_outcome_unknown",
    }
)

# 这些 reason 表示当前标签页缓存的协作控制凭证已经失效，必须清掉本地缓存。
COOPERATION_INVALIDATING_REASONS: frozenset[str] = frozenset(
    {
        "cooperation_sync_required",
        "control_context_invalid",
        "document_changed",
        "human_intervention",
        "control_held",
        "control_authority_required",
        "uncertain_prior_effect",
        "user_moved_tab",
        "browser_restarted",
        "bidi_session_orphaned",
    }
)

# 只读型严格命令（如 screenshot --full-page）遇到这些 reason（且 effect_state != unknown）时，
# 可以安全地重新执行一次 cooperate sync 再重试一次。
COOPERATION_READONLY_RETRY_REASONS: frozenset[str] = frozenset(
    {
        "cooperation_sync_required",
        "control_context_invalid",
        "observation_required",
        "observation_changed",
        "document_changed",
    }
)

# 这些 reason 表示目标页面当前无法建立协作采集（例如初始 about:blank 或受限页），
# 只读 observe/snapshot 遇到它们时应优雅降级为被动读取，不阻断页面查看。
COOPERATION_UNOBSERVABLE_REASONS: frozenset[str] = frozenset(
    {
        "frame_unobservable",
        "restricted_tab_url",
        "page_load_failed",
    }
)

# 这些 reason 表示人类正在操作该标签页（人工接管中）。
HUMAN_CONTROL_REASONS: frozenset[str] = frozenset(
    {
        "human_intervention",
        "control_held",
        "control_authority_required",
    }
)

# 这些 not_found 细分 reason 指向页面元素/选项/查询目标不存在，绝不表示整个会话失效。
NON_SESSION_NOT_FOUND_REASONS: frozenset[str] = frozenset(
    {
        "ref_not_found",
        "selector_not_found",
        "visual_target_changed",
        "option_not_found",
        "read_target_stale",
        "extract_target_stale",
        "ui_lookup_failed",
        "target_detached",
        "target_unavailable",
    }
)

# bsk 0.7.1 全量 RpcErrorReason 友好中文映射（对齐 Tencent/BrowserSkill cli-v0.7.1 bsk-protocol/src/error.rs）。
# 所有 129 个协议 reason 均在此登记；同时保持与既有 _PERMISSION_DENIED_FRIENDLY 别名兼容。
RPC_REASON_FRIENDLY: dict[str, str] = {
    # --- 协作控制与页面变化 ---
    "user_moved_tab": (
        "用户把受控标签页移出了任务窗口，该浏览器会话已结束且无法恢复。"
        "请向用户确认是否需要新建会话。"
    ),
    "cooperation_sync_required": (
        "当前标签页的协作控制状态尚未同步或已失效。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 重新同步页面状态后再试。'
    ),
    "frame_unobservable": (
        "当前页面无法建立交互监测（例如空白页 about:blank、受限内部页面或子框架无响应）。"
        "请先导航到正常网页或刷新页面；只读查看可改用 snapshot 或 html。"
    ),
    "page_load_failed": (
        "目标主页面加载失败，暂时无法交互。请检查网址与网络连接后重新打开或刷新。"
    ),
    "control_authority_required": (
        "当前未持有该标签页的控制权（可能处于人工接管或共享控制已结束）。"
        "请等用户交回控制权后检查当前页面状态，不要盲目重试。"
    ),
    "control_context_invalid": (
        "当前标签页的控制上下文已失效（页面可能发生了切换或人工操作）。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 重新读取页面状态后再试。'
    ),
    "human_intervention": (
        "用户正在亲自操作这个标签页，浏览器已暂停自动操作。"
        '请等用户操作完成后，再用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 确认当前页面状态。'
    ),
    "control_held": (
        "用户当前正持有该标签页的控制权，浏览器已暂停自动操作。"
        '请等用户交回控制权后，再用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 同步状态。'
    ),
    "document_changed": (
        "页面主文档已跳转或重新加载，原有的控制上下文与元素编号均已失效。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 重新读取页面后再操作。'
    ),
    "observation_required": (
        "该操作需要来自最新协作同步（cooperate sync）的显式观察凭证（--observation）。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 刷新页面状态后再试。'
    ),
    "observation_changed": (
        "页面内容在执行前发生了变化，浏览器已拦截本次操作以防误点。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 确认页面最新状态后再决定下一步。'
    ),
    "precondition_invalid": (
        "操作前传入的 expect 断言格式或目标无效，请检查字段名与目标写法后重试。"
    ),
    "precondition_failed": (
        "操作前校验的页面条件不再匹配（目标文字或状态已变化）。"
        '请先用 bsk_inspect(action="observe") 核对最新内容后再决定是否操作。'
    ),
    # --- DOM 目标状态 ---
    "target_detached": (
        "目标元素已从页面中移除。"
        '请先用 bsk_inspect(action="observe") 重新获取最新的元素编号后再试。'
    ),
    "target_hidden": (
        "目标元素当前处于隐藏状态，无法操作。"
        '请确认页面状态或先用 bsk_inspect(action="observe") 查看最新元素。'
    ),
    "target_disabled": "目标元素当前处于禁用（disabled）状态，暂时无法操作。",
    "target_readonly": "目标输入框当前为只读（readonly）状态，无法写入内容。",
    "target_focus_lost": (
        "键盘焦点已从目标元素移走，按键未落到目标上。"
        "请先确认无弹窗遮挡，再重新聚焦该元素或改带目标 target 重试。"
    ),
    "target_moved": (
        "目标元素在执行前发生了位置移动，本次输入已取消以防点偏。"
        "若控制上下文仍有效可直接重定位元素，否则先同步页面后再试。"
    ),
    "target_covered": (
        "目标元素被页面上的弹窗、浮层或其他元素遮挡，本次操作在派发前已取消。"
        "请先关闭遮挡层或滚动页面后再试。"
    ),
    "virtual_row_recycled": (
        "目标所在的列表行已被虚拟列表复用到另一条记录，浏览器已拦截操作以防点错。"
        '请先用 bsk_inspect(action="observe") 刷新列表编号后再试。'
    ),
    # --- 结构化读取（read） ---
    "read_params_invalid": "read 参数格式不合法，请检查 selector、ref 或 fields 字段定义后重试。",
    "read_target_stale": (
        "read 指定的元素引用已过期（页面已更新）。"
        '请先用 bsk_session(action="sync") 或 bsk_inspect(action="observe") 刷新后再读。'
    ),
    "read_selector_invalid": "read 的 CSS 选择器语法无效，请修正选择器后重试。",
    "read_field_ambiguous": "read 的字段选择器匹配到了多个子节点，请收紧相对选择器后重试。",
    "read_limit": "read 返回的数据超过了节点数或字节数上限，请缩小选择器范围或调大限制后再试。",
    # --- 结构化抽取（extract） ---
    "extract_params_invalid": "extract 参数不合法，请检查 action（discover/table/list）与对应参数。",
    "extract_target_stale": (
        "extract 指定的容器目标已过期（文档或列表已刷新）。"
        '请重新执行 bsk_inspect(action="extract", extract_action="discover") 获取新目标。'
    ),
    "extract_target_ambiguous": (
        "extract 的容器选择器匹配到了多个表格或列表，无法确定目标。"
        '请先执行 bsk_inspect(action="extract", extract_action="discover") 选定唯一的 target_id，或收紧选择器后重试。'
    ),
    "extract_target_hidden": "extract 指定的表格或列表当前不可见，请先展开或滚动到该区域后再抽取。",
    "extract_selector_invalid": "extract 的 CSS 选择器语法无效，请修正后重试。",
    "extract_structure_invalid": "目标容器的 DOM 结构不符合表格/列表抽取要求，可改用 read 或 observe 读取。",
    "extract_field_ambiguous": "extract 列表字段匹配到多个元素，请指定更精确的子选择器。",
    "extract_limit": "extract 数据量触发了行数、列数或字节数上限，请分批读取或收窄范围。",
    # --- 任务与 UI 查找 ---
    "ui_lookup_failed": "浏览器扩展未能定位目标 UI 节点，请重新同步页面后再试。",
    "task_unavailable": "当前任务上下文不可用，请检查会话状态或重新同步。",
    "target_unavailable": (
        "目标元素当前不可用或已失效。"
        '请先用 bsk_inspect(action="observe") 重新读取页面并选择有效目标。'
    ),
    "task_stopping": "当前浏览器任务正在停止中，无法接收新动作。",
    "ui_deadline": "等待浏览器界面响应超时，请稍后重试。",
    "preview_busy": "页面预览/采集正忙，请稍后重试。",
    "agent_window_scope": (
        "浏览器拒绝了这次操作：该动作只允许在 bsk 自己的窗口里执行（Agent Window 受控标签页）。"
        '请用 bsk_tabs(action="list", scope="agent") 查看任务窗口标签页，'
        '或通过 bsk_tabs(action="borrow"/"create") / bsk_session(action="open") 获取受控标签页后再试。'
    ),
    "agent_navigation_observation_optional": (
        "非共享的 Agent Window 标签页执行导航/刷新/关闭或相对拖拽时不再强制要求 observation 凭证，"
        "可直接凭当前控制上下文执行。"
    ),
    "element_not_visible": (
        "目标元素当前不在可见视口范围内，无法直接操作。"
        "请先滚动页面让元素进入视野，或重新读取页面确认元素位置后再试。"
    ),
    # --- 输入、结果未知与视觉点击 ---
    "input_not_ready": "页面当前尚未准备好接收输入（可能正在切换或渲染），请稍后重试。",
    "input_clock_unavailable": "浏览器输入计时时钟不可用，请重试或重启浏览器标签页。",
    "input_outcome_unknown": (
        "输入操作的结果无法确认（连接中断或状态未知）。"
        '为防止重复提交，请先用 bsk_inspect(action="observe") 与 bsk_ledger(action="status") 核实页面实际状态。'
    ),
    "uncertain_prior_effect": (
        "上一步操作的结果尚未确认，bsk 已拦截后续写操作以防重复提交。"
        '请先用 bsk_inspect(action="observe") 检查页面或业务状态；核实无误后可用 bsk_ledger(action="resolve") 解除写保护。'
    ),
    "input_paint_unconfirmed": "输入已派发但未能确认页面重绘完成，请先观察页面确认实际效果。",
    "input_cleanup_failed": "输入完成后的状态清理失败，请先观察页面再决定下一步。",
    "ref_not_found": (
        "找不到对应的元素编号（可能页面已经变化，旧的 @eN 已失效）。"
        '请先用 bsk_inspect(action="observe") 重新读取页面获取最新编号后再试。'
    ),
    "ref_kind_unsupported": "该元素编号的类型不支持当前操作，请改选可交互的对应控件。",
    "visual_capture_stale": (
        "Canvas 截屏捕获已过期，请重新执行 screenshot --ref 后再点击。"
    ),
    "visual_capture_invalid": "Canvas 截屏 capture_id 无效，请先用带 ref 的 screenshot 获取有效 capture_id。",
    "visual_coordinate_invalid": "Canvas 点击坐标超出截屏图像范围，请检查 image_x / image_y 像素坐标。",
    "visual_target_changed": (
        "Canvas 截图目标在点击前已变化或失效。"
        '请重新 observe 并对元素截屏（screenshot --ref）后再试。'
    ),
    "visual_pixel_budget_exceeded": "视觉截屏像素尺寸超过上限，请缩小目标区域或改用视口截图。",
    "selector_not_found": (
        "页面上找不到匹配的 CSS 选择器。"
        '请检查选择器是否拼写正确、元素是否位于 iframe 内，或先用 bsk_session(action="sync") / bsk_inspect(action="observe") 获取最新 @eN 编号。'
    ),
    # --- 表单填写与下拉选择 ---
    "target_not_fillable": "目标元素不是可输入控件（input/textarea/contenteditable），无法执行 fill。",
    "fill_value_invalid": "要填入的值不符合该输入控件的格式要求（如日期/数字类型限制）。",
    "fill_target_changed": "填写过程中目标输入框已变化，请重新读取页面确认后重试。",
    "fill_focus_lost": "填写过程中输入框失去焦点，未能完成输入，请先确认页面无弹窗遮挡后再试。",
    "fill_value_mismatch": "写入后的输入框内容与预期不一致（可能被页面脚本改写或截断），请观察页面确认。",
    "fill_failed": "表单输入执行失败，请观察页面确认输入框是否可编辑。",
    "target_not_select": "目标元素不是原生 <select> 下拉框；自定义下拉菜单请先 click 展开再点击选项。",
    "option_not_found": "下拉框中找不到匹配的选项值，请先读取该下拉框的可用选项后再选。",
    "option_ambiguous": "下拉框中有多个选项同时匹配该值，请给出更精确的选项值。",
    "single_select_value_count": "该下拉框为单选框，只允许传入 1 个选项值。",
    # --- 标签页、窗口缩放与受限页 ---
    "tab_not_active": "目标标签页当前不是活动标签页，请先用 bsk_tabs(action=\"select\") 切换到该页后再试。",
    "window_resize_inactive_tab": "只能在当前活动标签页所属窗口上调整尺寸，请先切换为活动标签页。",
    "window_resize_constrained": (
        "窗口尺寸被操作系统或显示器边界限制，无法缩放到请求的大小，请改用更贴近屏幕分辨率的尺寸。"
    ),
    "window_resize_unconfirmed": "已请求调整窗口大小，但未在超时内确认最终尺寸变化。",
    "window_resize_viewport_unchanged": "窗口尺寸调整后视口未发生变化（可能窗口处于最大化/全屏或已被系统限幅）。",
    "restricted_tab_url": (
        "当前标签页属于浏览器受限内部页面（如 chrome:// 或扩展页），不允许执行此操作。"
    ),
    "cdp_extension_access_denied": (
        "浏览器拦截了当前页面里其他扩展内容的访问权限。"
        "可尝试导航离开该页面，或停用冲突扩展后刷新重试。"
    ),
    "observe_identity_reload_loop": (
        "目标站点检测到调试器附加并不断自动刷新（反调试限制），"
        "请不要反复观察或刷新该页，改用其他页面或由用户自行操作。"
    ),
    # --- 标签借用 ---
    "borrow_agent_window_tab": "该标签页已经在机器人自己的任务窗口里，不需要借用。",
    "borrow_conflict": "该标签页已被另一个会话占用，暂时无法借用。",
    "incognito_borrow_disabled": "隐私/无痕模式标签页未启用借用权限，请改在普通窗口操作或在扩展设置中放行。",
    "borrow_in_progress": "该标签页正在等待借用确认，请勿重复发起请求。",
    "user_denied": "用户拒绝了借用标签页的授权请求，请不要重复发起同一请求。",
    "confirmation_timeout": "等待用户确认借用标签页超时，本次操作未执行。",
    "confirmation_ui_unavailable": (
        "浏览器当前无法弹出借用确认界面，请检查浏览器窗口状态或扩展的自动化设置。"
    ),
    "borrow_outcome_unknown": (
        "借用标签页的结果未知（连接中断），请先列出标签页确认归属，不要重复借用。"
    ),
    # --- 截图与渲染稳定性 ---
    "screenshot_capture_failed": (
        "截屏失败。若是动态变化或无限滚动页面，可改用普通视口截图，或等页面稳定后再试。"
    ),
    "renderer_read_timeout": "页面渲染进程读取超时（页面可能卡顿或脚本阻塞），请稍后重试。",
    "operation_settling": "上一条浏览器操作还在收尾中，本次动作未发出。请稍等一秒后重试。",
    "user_cancelled": "操作已被用户中断（如全页截图期间发生人工操作），不会自动重试。",
    "page_hidden": "截图失败：目标标签页当前处于隐藏状态，请保持窗口可见后再试。",
    "navigation": "操作过程中页面发生了跳转，请重新读取页面后再试。",
    "watchdog_timeout": "全页截图与页面失去响应，请确认浏览器正常运行后再试。",
    "stale_frame": "全页截图失败：页面滚动后画面未刷新，请保持目标窗口可见后再试。",
    "loading_stalled": (
        "全页截图超时：页面底部一直处于加载状态且高度不再增长，"
        "建议改用视口截图而不是继续放大超时。"
    ),
    # --- 文件上传与下载 ---
    "file_input_probe_failed": "未能探测到目标页面上的文件上传控件，请确认目标按钮或 input[type=file] 选择器。",
    "file_input_not_activated": "点击上传触发器后未能激活文件选择控件，可改直接指定 input[type=file] 或使用 drop 模式。",
    "set_file_input_failed": "向文件输入框写入本地文件失败，请确认文件可读且页面未阻止文件赋值。",
    "upload_mechanism_unsupported": "当前浏览器环境或该元素不支持所选上传方式，请切换 mode（input/drop）或检查扩展版本。",
    "file_drop_target_unavailable": "无法安全定位文件拖放目标，本次上传未发出。",
    "file_drop_failed": "向目标区域派发文件拖放事件失败，请尝试改用 input 模式上传。",
    "download_capture_failed": "未能捕获到浏览器下载（触发器可能未发起下载，或下载被站点拦截）。",
    "download_path_mismatch": "下载目标文件路径校验未通过，请确认输出文件名合法且位于允许目录内。",
    "transfer_outcome_unknown": (
        "文件上传或下载的结果未知（传输中断）。请先确认页面及本地文件状态，切勿盲目重复传输。"
    ),
    "transfer_timeout": "文件上传或下载超时，请检查文件体积与网络速度后再试。",
    "cleanup_failed": "操作完成后的浏览器临时资源清理失败，建议检查当前会话状态。",
    # --- 会话、作用域与连接状态 ---
    "session_busy": "浏览器正忙（上一条操作还没结束），请稍等片刻后重试。",
    "session_idle_timeout": "浏览器会话因空闲超时已被 bsk 回收，请重新建立会话。",
    "session_window_closed": "浏览器任务窗口已被关闭，当前会话已结束，请重新启动会话。",
    "browser_disconnected": "浏览器扩展连接已断开，请确认浏览器仍在运行且 bsk 扩展处于已连接状态。",
    "no_active_session": '当前没有活跃的浏览器会话，请先用 bsk_session(action="start" 或 "open") 建立会话。',
    "ambiguous_implicit_session": (
        "当前同时存在多个活跃会话，无法隐式推断目标；"
        '请先用 bsk_session(action="list") 查看并显式传入 session 参数。'
    ),
    "session_stopped": "目标浏览器会话已经停止，如需继续操作请新建会话。",
    "scope_browser_conflict": (
        "当前会话作用域已绑定到另一台浏览器实例，与本次指定的 browser 冲突；"
        "请保持浏览器一致或先停止旧会话。"
    ),
    "scope_incognito_conflict": "当前会话作用域的无痕模式设置与已有会话冲突，请先停止旧会话再切换模式。",
    "record_start_page_unreachable": "录制起始页面无法访问，请检查 URL 是否可正常打开后重试。",
    "unsupported_feature": "当前浏览器扩展或后台服务版本不支持该特性，请执行 bsk update 与更新扩展后再试。",
    "local_pairing_required": (
        "本机 bsk 后台服务已开启严格本地配对模式，当前客户端尚未配对。"
        "请在终端执行 `bsk daemon pair` 完成本地配对，或检查 `bsk status --json` 的 local_auth 状态。"
    ),
    "local_file_error": "本地文件路径无效、不在允许目录内或无读写权限，请检查目标路径。",
    "extension_unresponsive": "浏览器扩展当前无响应，请检查浏览器是否卡死或重新启用扩展。",
    "extension_disconnected": (
        "操作期间浏览器扩展断开连接，动作结果无法确认，不会自动重试。"
    ),
    "extension_reconnected": (
        "操作期间浏览器扩展发生重连，动作结果无法确认，不会自动重试。"
    ),
    "cancel_cleanup_timeout": "取消超时命令时浏览器清理耗时过长，请先观察页面确认当前状态。",
    "cancelled_before_dispatch": "该操作在派发到浏览器前已被取消，页面未发生变更。",
    "cancelled": "该操作已被取消。",
    "cli_parse_error": "传递给 bsk 命令的参数格式有误，请检查字段类型与必填项后重试。",
    "dialog_pending": (
        "页面弹出了原生对话框（alert/confirm/prompt/beforeunload），当前操作已挂起。"
        '请先用 bsk_assist(action="dialog_status") 查看弹窗内容，'
        '再用 dialog_accept / dialog_dismiss 处理，随后用 operation_await 取回原操作结果，切勿重复提交。'
    ),
    # --- Firefox WebDriver BiDi 增强模式 ---
    "enhance_declined": "用户拒绝了 Firefox 增强模式（WebDriver BiDi）重启授权，本次操作未执行。",
    "browser_restarted": "浏览器刚刚完成重启，旧的会话与上下文已失效，请重新同步或启动会话。",
    "browser_restarting": "Firefox 正在切换增强模式并重启中，请稍等几秒后再查看状态或继续操作。",
    "dialog_before_hook": "在弹窗钩子建立前已存在未处理的原生对话框，请先手动或用 dialog 工具处理该弹窗。",
    "bidi_session_orphaned": "Firefox WebDriver BiDi 会话已失效，请重新检查浏览器增强状态并重建会话。",
    "touch_unsupported": "当前浏览器模式不支持触摸输入模拟（Firefox 请先启用增强模式或改用常规点击）。",
}

# 向后兼容别名：保持既有内部映射名可查。
_PERMISSION_DENIED_FRIENDLY: dict[str, str] = RPC_REASON_FRIENDLY

ALL_RPC_ERROR_REASONS: frozenset[str] = frozenset(RPC_REASON_FRIENDLY)
"""bsk 0.7.1 全量 RpcErrorReason 集合（129 项）。"""


class BskError(Exception):
    """所有 bsk 调用失败的基类。

    Args:
        message: 面向开发者的详细描述（英文或中文均可，进日志）。
        friendly: 面向用户/模型的中文提示。必须包含"下一步怎么做"。
        code: bsk 返回的 error code，拿不到时为 ""。
        exit_code: 进程退出码，非进程失败时为 -1。
        reason: 错误 JSON 里的 data.reason，用于判断能否重试。
    """

    def __init__(
        self,
        message: str,
        *,
        friendly: str = "",
        code: str = "",
        exit_code: int = -1,
        reason: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.friendly = friendly or message
        self.code = code
        self.exit_code = exit_code
        self.reason = reason
        self.data = data

    @property
    def retryable(self) -> bool:
        """这个错误是否安全重试。"""
        return False

    def __str__(self) -> str:  # pragma: no cover - 便于日志排查
        parts = [self.message]
        if self.code:
            parts.append(f"code={self.code}")
        if self.exit_code >= 0:
            parts.append(f"exit={self.exit_code}")
        return " | ".join(parts)


class BskNotInstalled(BskError):
    """找不到 bsk 可执行文件，或没有执行权限。重试无用，必须改配置。"""

    @property
    def retryable(self) -> bool:
        return False


class BskTimeout(BskError):
    """命令超时。重试可能有意义（页面慢），但需谨慎。"""

    @property
    def retryable(self) -> bool:
        return True


class BskSessionGone(BskError):
    """会话不存在或已停止（``not_found``）。

    这是最常见的可恢复错误：bsk 会话空闲会被回收。
    正确处理是重建会话后重试一次，而不是报错给用户。
    """

    @property
    def retryable(self) -> bool:
        return True


class BskSessionBusy(BskError):
    """同 session 上有命令正在执行（``session_busy``）。

    说明我们自己的锁没生效，或另有程序在操作同一 session。
    等一小会儿重试一次即可。
    """

    @property
    def retryable(self) -> bool:
        return True


class BskOutcomeUnknown(BskError):
    """动作结果未知（扩展断开/重连等）。

    绝对不能重试：动作可能已经执行了。重试会造成重复点击、重复提交。
    调用方应把会话标记为"不确定态"，并要求人工核实或通过 ``bsk_ledger`` 核销。
    """

    @property
    def retryable(self) -> bool:
        return False


class BskProtocolError(BskError):
    """输出不是预期格式（例如 clap 参数错误返回纯文本）或 IPC/daemon 通信失败。"""

    @property
    def retryable(self) -> bool:
        return False


class BskBrowserError(BskError):
    """浏览器/CDP 层错误（退出码 3）。"""

    @property
    def retryable(self) -> bool:
        return False


class BskVersionError(BskError):
    """bsk CLI 与浏览器扩展版本不匹配（退出码 5）。需用户升级。"""

    @property
    def retryable(self) -> bool:
        return False


class BskStartCancelled(BskError):
    """这次可恢复启动已被取消（``code="cancelled"``）。"""

    @property
    def retryable(self) -> bool:
        return False


class BskBrowserAmbiguous(BskError):
    """同时连着多个浏览器，而用户没有指定要用哪一个。"""

    @property
    def retryable(self) -> bool:
        return False


# --- 判定辅助 ---


def is_cancelled_error(exc: BaseException) -> bool:
    """这个异常是不是「请求已被取消」（而不是普通失败）。"""
    return getattr(exc, "code", "") == CODE_CANCELLED


def _permission_denied_friendly(reason: str, detail: str) -> str:
    """把 ``code="permission_denied"`` 按 ``data.reason`` 翻译成准确的中文提示。"""
    if not reason:
        return RPC_REASON_FRIENDLY["agent_window_scope"]
    known = RPC_REASON_FRIENDLY.get(reason)
    if known is not None:
        return known
    return f"操作被浏览器策略拒绝（{reason}）：{detail}"


def _browser_error_friendly(reason: str, detail: str) -> str:
    """为退出码 3（浏览器/CDP 层失败）提供按 ``data.reason`` 细分的中文提示。"""
    if reason == "screenshot_capture_failed":
        return (
            f"截屏失败：{detail}。"
            "若是动态变化或无限滚动页面，可改用普通视口截图，或等页面稳定后再试。"
        )
    if reason and reason in RPC_REASON_FRIENDLY:
        return RPC_REASON_FRIENDLY[reason]
    return (
        "浏览器层面出错了。请确认浏览器和 bsk 扩展还在正常运行"
        "（可以看浏览器工具栏里的扩展图标是否为已连接）。"
    )


def _timeout_friendly(reason: str, detail: str) -> str:
    """为退出码 4（超时）提供按 ``data.reason`` 细分的中文提示。"""
    if reason == "screenshot_capture_failed":
        return f"截图超时：{detail}。请确认标签页响应正常后再试。"
    if reason and reason in RPC_REASON_FRIENDLY:
        return RPC_REASON_FRIENDLY[reason]
    return "网页响应太慢，操作超时了。可以稍后重试，或换一个更快的页面。"


def is_windows_job_breakaway_error(detail: str, stderr: str = "") -> bool:
    """判断错误是否来自 Windows Job Object 禁止 detached 子进程逃逸（os error 5）。"""
    combined = f"{detail}\n{stderr}".lower()
    if "job object" in combined or "breakaway" in combined:
        return True
    if "os error 5" in combined and any(
        kw in combined for kw in ("daemon", "spawn", "start", "access is denied", "拒绝访问")
    ):
        return True
    return False


_is_windows_job_breakaway_error = is_windows_job_breakaway_error


# --- 构造错误的统一入口 ---


def classify(
    *,
    exit_code: int,
    code: str = "",
    message: str = "",
    hint: str = "",
    reason: str = "",
    stderr: str = "",
    effect_state: str = "",
    data: dict[str, Any] | None = None,
) -> BskError:
    """把一次失败的 bsk 调用归类成具体的异常。

    这是唯一的分类入口，保证 ``main.py`` 与 ``bsk/`` 拿到一致的错误语义。
    """
    detail = message or stderr.strip() or "bsk 命令执行失败。"
    if hint:
        detail = f"{detail}（提示：{hint}）"

    # 优先级 1：动作结果未知 —— 必须最先判断，否则会被当成可重试错误。
    if reason in OUTCOME_UNKNOWN_REASONS or effect_state == "unknown":
        return BskOutcomeUnknown(
            detail,
            friendly=(
                "上一步操作的结果无法确认（连接中断或浏览器执行状态未知）。"
                "为避免重复操作，我不会自动重试。"
                '请先看一眼浏览器里的实际状态，核实后可用 bsk_ledger(action="status"/"resolve") 查看或解除写保护。'
            ),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # 优先级 1.5：明确不可自动重建/重试的协作终态、弹窗挂起、配对门禁或目标不存在。
    if code == CODE_USER_ABORTED:
        return BskError(
            detail,
            friendly="用户已主动停止当前浏览器任务。请尊重用户操作，不要自动恢复或重试。",
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if reason == "user_moved_tab":
        return BskError(
            detail,
            friendly=RPC_REASON_FRIENDLY["user_moved_tab"],
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if (
        code == CODE_DIALOG_PENDING
        or exit_code == EXIT_DIALOG_PENDING
        or reason == "dialog_pending"
    ):
        return BskError(
            detail,
            friendly=RPC_REASON_FRIENDLY["dialog_pending"],
            code=code or CODE_DIALOG_PENDING,
            exit_code=exit_code,
            reason=reason or "dialog_pending",
            data=data,
        )

    if code == CODE_PAIRING_REQUIRED or reason == "local_pairing_required":
        return BskError(
            detail,
            friendly=RPC_REASON_FRIENDLY["local_pairing_required"],
            code=code or CODE_PAIRING_REQUIRED,
            exit_code=exit_code,
            reason=reason or "local_pairing_required",
            data=data,
        )

    if code in (
        CODE_ENHANCED_MODE_REQUIRED,
        CODE_RESTART_BLOCKED,
        CODE_ENHANCE_UNSUPPORTED,
        CODE_ENHANCE_FAILED,
    ):
        friendly = (
            RPC_REASON_FRIENDLY.get(reason)
            or (
                "该操作在 Firefox 上需要先启用增强模式（WebDriver BiDi）。"
                '可先用 bsk_session(action="browser_enhance_status") 查看状态，'
                '或在用户同意后执行 bsk_session(action="browser_enhance")。'
                if code == CODE_ENHANCED_MODE_REQUIRED
                else f"Firefox 增强模式操作受限：{detail}"
            )
        )
        return BskError(
            detail,
            friendly=friendly,
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if code == CODE_NO_BROWSER_CONNECTED:
        return BskBrowserError(
            detail,
            friendly=(
                "当前没有任何已连接的浏览器扩展。"
                "请先打开浏览器并确认 bsk 扩展图标显示已连接，再用 bsk_session(action=\"status\") 复查。"
            ),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if code in (CODE_BROWSER_AMBIGUOUS, CODE_MULTIPLE_BROWSERS_ONLINE):
        return BskBrowserAmbiguous(
            detail,
            friendly=(
                "检测到多个已连接的浏览器，请用 bsk_session(action=\"browsers\") 查看清单，"
                "并在插件配置中指定目标浏览器（browser_instance_id）或在本次调用传 browser 参数。"
            ),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if code == CODE_NOT_FOUND and reason in NON_SESSION_NOT_FOUND_REASONS:
        return BskError(
            detail,
            friendly=RPC_REASON_FRIENDLY.get(reason, f"找不到目标对象：{detail}"),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # 优先级 2：会话不存在 —— 可自动重建。
    if code == CODE_NOT_FOUND:
        return BskSessionGone(
            detail,
            friendly="浏览器会话已失效（可能空闲太久被回收），正在重新建立。",
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # 优先级 3：会话忙 —— 短暂等待后可重试一次。
    if code == CODE_SESSION_BUSY or reason == "session_busy":
        return BskSessionBusy(
            detail,
            friendly="浏览器正忙（上一条操作还没结束），稍后重试。",
            code=code or CODE_SESSION_BUSY,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if code == CODE_PERMISSION_DENIED:
        return BskError(
            detail,
            friendly=_permission_denied_friendly(reason, detail),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # 优先级 3.5：参数错误 / cli_parse_error（bsk 0.7.0 #829，exit 1，绝不归咎 daemon）。
    if code == CODE_INVALID_PARAMS or reason == "cli_parse_error":
        friendly = RPC_REASON_FRIENDLY.get(reason) if reason and reason != "cli_parse_error" else None
        return BskError(
            detail,
            friendly=friendly or f"参数校验未通过：{detail}",
            code=code or CODE_INVALID_PARAMS,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # Windows 受限环境 Job Object 禁止 detached 子进程逃逸（os error 5）
    if is_windows_job_breakaway_error(detail, stderr):
        return BskProtocolError(
            detail,
            friendly=(
                "当前 Windows 运行环境禁止 bsk 自动拉起独立后台守护进程（Job Object breakaway / os error 5）。"
                "插件已支持自动前台守护自愈；若仍持续出现，请在插件配置中开启"
                "「由插件托管前台浏览器后台服务」（manage_daemon=true）并重载插件，"
                "或升级 bsk 后使用后台守护安装命令（如 `bsk daemon supervisor install`）后重试。"
            ),
            code=code or "windows_job_breakaway",
            exit_code=exit_code,
            reason=reason or "windows_job_breakaway",
            data=data,
        )

    # 优先级 4：按退出码兜底。
    if exit_code == EXIT_TIMEOUT:
        return BskTimeout(
            detail,
            friendly=_timeout_friendly(reason, detail),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if exit_code == EXIT_BROWSER:
        return BskBrowserError(
            detail,
            friendly=_browser_error_friendly(reason, detail),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if exit_code == EXIT_VERSION or code == CODE_VERSION_TOO_OLD:
        return BskVersionError(
            detail,
            friendly=(
                "bsk 命令行与浏览器扩展的版本不一致。"
                "请在终端执行 `bsk update --yes` 并重启 daemon，再确认浏览器扩展已升级到最新版本。"
            ),
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    if exit_code == EXIT_PROTOCOL:
        if reason and reason in RPC_REASON_FRIENDLY and reason != "cancelled":
            return BskProtocolError(
                detail,
                friendly=RPC_REASON_FRIENDLY[reason],
                code=code,
                exit_code=exit_code,
                reason=reason,
                data=data,
            )
        return BskProtocolError(
            detail,
            friendly="与 bsk 后台服务的通信失败了。可以在终端执行 `bsk doctor` 检查环境。",
            code=code,
            exit_code=exit_code,
            reason=reason,
            data=data,
        )

    # 默认：用户错误（参数写错、实体不存在、已知 reason 等）。
    if reason and reason in RPC_REASON_FRIENDLY:
        friendly = RPC_REASON_FRIENDLY[reason]
    elif code:
        friendly = f"操作失败：{detail}"
    elif stderr.strip():
        # clap 参数错误走这里：没有 JSON，只有 stderr 文本。
        friendly = f"命令参数有问题，这是个 bug，请反馈：{stderr.strip()[:200]}"
    else:
        friendly = detail

    return BskError(
        detail,
        friendly=friendly,
        code=code,
        exit_code=exit_code,
        reason=reason,
        data=data,
    )
