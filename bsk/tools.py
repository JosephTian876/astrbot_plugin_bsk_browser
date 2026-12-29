"""八个多动作工具的规格与参数校验（纯标准库、纯函数）。

本模块是**工具规格的唯一事实源**：

- :data:`TOOL_ACTIONS` —— 工具名 → 该工具声明的 action 元组；
- :data:`TOOL_SCHEMAS` —— 工具名 → 完整 JSON Schema（``enum`` 从 ``TOOL_ACTIONS`` 生成）；
- :data:`TOOL_DESCRIPTIONS` —— 工具名 → 给模型看的中文描述；
- :func:`normalize_args` / :func:`validate` —— 归一化与逐 action 校验。

三处设计约束（与 ``TOOL-SPEC.md`` / ``REVIEW-ROUND1.md`` 一致，改动前先读那两份）：

1. **schema 里不写 ``required``** —— AstrBot 的 ``spec_to_func`` 只构造
   ``{type: "object", properties}``，``required`` 写进去也没人读。必填一律靠
   :func:`validate` 在运行时报中文错。
2. **整数语义的参数 ``type`` 一律是 ``"number"``** —— AstrBot 的类型白名单是
   ``{string, number, object, array, boolean}``，**没有 ``integer``**；
   整数性与范围在运行时的 :func:`_as_int` 里检查。
3. **不 import astrbot、不 import logging** —— ``bsk/`` 包的分层约束，
   ``tests/test_logger_injection.py`` 会静态检查。本模块只用标准库的
   ``json`` 与 ``re``（两者都是纯 C 模块，不参与 ``bsk.logger`` 的注入链）。

参数名统一 ``snake_case``；:func:`normalize_args` 同时接受 camelCase
（DSH 文档里的写法）与连字符 action（``scroll-to`` → ``scroll_to``）。
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = [
    "BskToolError",
    "TOOL_ACTIONS",
    "TOOL_SCHEMAS",
    "TOOL_DESCRIPTIONS",
    "DEVICE_PRESETS",
    "WAIT_UNTIL_VALUES",
    "MODIFIER_VALUES",
    "DEBUG_ACTIONS",
    "LOAD_TOOL_GROUPS",
    "DEBUG_PART_VALUES",
    "DEBUG_STATE_VALUES",
    "DEBUG_KIND_VALUES",
    "DRAG_MODE_VALUES",
    "EXTRACT_ACTION_VALUES",
    "EXTRACT_FORMAT_VALUES",
    "PLAN_STEP_ACTIONS",
    "STEP_ACTIONS",
    "SCREENSHOT_SCOPE_VALUES",
    "SYNC_POLICY_VALUES",
    "UPLOAD_MODE_VALUES",
    "VIDEO_QUALITY_VALUES",
    "WAIT_ELEMENT_STATES",
    "REQUEST_HELP_OUTCOMES",
    "ID_REQUIRED_DEBUG_ACTIONS",
    "CONTROLLED_ONLY_DEBUG_ACTIONS",
    "NO_SINCE_DEBUG_ACTIONS",
    "COMPLETION_CRITERIA_KEYS",
    "COMPLETION_CRITERIA_ALIASES",
    "COMPLETION_CRITERIA_CLI_KEYS",
    "normalize_args",
    "validate",
]


class BskToolError(Exception):
    """工具参数校验失败。``str()`` 出来的就是给模型看的中文提示。

    ``main.py`` 捕获它并把消息原样回给模型，所以消息必须写清「哪里错了、
    应该怎么改」，不能只写 ``invalid action`` 这种没信息量的字。
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------------------
# 枚举（唯一事实源）
# ---------------------------------------------------------------------------

DEBUG_ACTIONS: tuple[str, ...] = (
    "performance",
    "aggregate",
    "duplicates",
    "capabilities",
    "activity",
    "wait",
    "pin",
    "unpin",
    "start",
    "stop",
    "status",
    "requests",
    "request",
    "operations",
    "operation",
    "console",
    "pages",
    "export",
    "rules",
    "rule_add",
    "rule_enable",
    "rule_disable",
    "rule_remove",
    "replay",
)
"""``bsk_debug`` 的 24 个 action（顺序与 DSH 一致）。

刻意定义在 :data:`TOOL_ACTIONS` **之前**：``bsk_debug`` 的 action 元组就是它，
引用必须能成立，否则只能事后改字典（那就不是"唯一事实源"了）。
"""

LOAD_TOOL_GROUPS: tuple[str, ...] = ("debug",)
"""``bsk_load_tools`` 能按需加载的能力组（目前只有 ``debug``）。

``bsk_load_tools`` 是唯一一个**不操作浏览器**的工具：它只把别的大工具
（目前是 ``bsk_debug``）加进**当前这一轮请求**的工具集。所以它的 "action"
不是"要在页面上做什么"，而是"要加载哪一组能力" —— 取值就是这里的组名，
将来新增按需加载的能力时只需往这个元组里加一项。

为什么它也要进 :data:`TOOL_ACTIONS` / :data:`TOOL_SCHEMAS`：这个模块是工具
规格的唯一事实源，第 8 个工具若绕过它，就会同时绕过 ``enum`` 校验、
``_apply_tool_schemas`` 的 schema 覆写和 ``tests/verify_tool_params.py``
的检查 —— 那正是本模块存在的意义。
"""

TOOL_ACTIONS: dict[str, tuple[str, ...]] = {
    "bsk_session": (
        "start",
        "stop",
        "list",
        "open",
        "sync",
        "wait",
        "status",
        "browsers",
        "diagnostics",
        "browser_enhance",
        "browser_enhance_status",
        "browser_restore_normal",
    ),
    "bsk_page": (
        "navigate",
        "back",
        "forward",
        "reload",
        "wait",
        "wait_for_element",
        "wait_ms",
    ),
    "bsk_inspect": (
        "observe",
        "snapshot",
        "html",
        "screenshot",
        "console",
        "network",
        "read",
        "extract",
        "view",
    ),
    "bsk_plan": ("run", "step"),
    "bsk_ledger": ("status", "resolve"),
    "bsk_debug": DEBUG_ACTIONS,
    "bsk_load_tools": LOAD_TOOL_GROUPS,
    "bsk_interact": (
        "click",
        "hover",
        "wheel",
        "scroll-to",
        "focus",
        "blur",
        "fill",
        "select",
        "press",
        "drag",
        "upload",
        "download",
    ),
    "bsk_tabs": ("list", "create", "select", "close", "borrow", "return"),
    "bsk_assist": (
        "resize",
        "emulate",
        "request-help",
        "dialog_status",
        "dialog_accept",
        "dialog_dismiss",
        "operation_await",
        "operation_cancel",
    ),
    "bsk_video": ("start", "status", "stop", "save", "list", "discard"),
    "bsk_record": ("start", "stop"),
    "bsk_recipe": ("list", "show", "draft", "save", "run", "rm"),
}
"""工具名 → 该工具声明的 action 元组（唯一事实源）。

``TOOL_SCHEMAS`` 里 ``action`` 的 ``enum`` 与 :func:`validate` 的合法 action
判断都从这里生成，避免两处枚举不一致。
"""

SYNC_POLICY_VALUES: tuple[str, ...] = ("auto", "strict", "target")
WAIT_ELEMENT_STATES: tuple[str, ...] = ("visible", "hidden", "attached", "detached")
SCREENSHOT_SCOPE_VALUES: tuple[str, ...] = ("follow", "current")
EXTRACT_ACTION_VALUES: tuple[str, ...] = ("discover", "table", "list")
EXTRACT_FORMAT_VALUES: tuple[str, ...] = ("json", "csv")
DRAG_MODE_VALUES: tuple[str, ...] = ("press-move-release", "click-move-click")
UPLOAD_MODE_VALUES: tuple[str, ...] = ("input", "drop")
VIDEO_QUALITY_VALUES: tuple[str, ...] = ("standard", "clear")
STEP_ACTIONS: tuple[str, ...] = (
    "click",
    "press",
    "fill",
    "hover",
    "select",
    "drag",
    "scroll-to",
    "wheel",
    "navigate",
)
"""``bsk_plan(action="step")`` 允许的单步动作（9 项，不含 ``wait-for-element``）。"""

PLAN_STEP_ACTIONS: tuple[str, ...] = (
    *STEP_ACTIONS,
    "wait-for-element",
)
"""``bsk_plan(action="run")`` 步骤数组内允许的动作（10 项，含 ``wait-for-element``）。"""

DEVICE_PRESETS: tuple[str, ...] = (
    "iphone-14",
    "iphone-14-pro-max",
    "iphone-se",
    "pixel-7",
    "galaxy-s23",
    "ipad-mini",
    "galaxy-tab-s8",
)
"""``device`` 的 7 个内置预设（与 DSH/bsk 一致）。"""

WAIT_UNTIL_VALUES: tuple[str, ...] = ("load", "domcontentloaded", "networkidle", "commit")
"""页面生命周期阶段，``load`` 是默认值。"""

MODIFIER_VALUES: tuple[str, ...] = ("alt", "ctrl", "meta", "shift")
"""``modifiers`` 数组里允许出现的键名。"""

TABS_SCOPE_VALUES: tuple[str, ...] = ("user", "agent", "all")
"""``bsk_tabs(scope=...)`` 的取值，默认 ``all``。"""

CLICK_BUTTON_VALUES: tuple[str, ...] = ("left", "middle", "right")

DEBUG_PART_VALUES: tuple[str, ...] = ("metadata", "request", "response", "headers", "timing")
DEBUG_STATE_VALUES: tuple[str, ...] = (
    "pending",
    "complete",
    "failed",
    "redirected",
    "interrupted",
)
DEBUG_KIND_VALUES: tuple[str, ...] = ("all", "business", "resource", "extension")

REQUEST_HELP_OUTCOMES: tuple[str, ...] = (
    "continued",
    "cancelled",
    "timed_out",
    "completed",
    "navigated",
    "disabled",
)
"""``request-help`` 的 outcome。

**只有 ``continued`` / ``completed`` 是「用户已完成」**，
``navigated`` / ``disabled`` / ``timed_out`` / ``cancelled`` 都不是。
"""

ID_REQUIRED_DEBUG_ACTIONS: frozenset[str] = frozenset(
    {
        "request",
        "operation",
        "rule_enable",
        "rule_disable",
        "rule_remove",
        "replay",
        "pin",
        "unpin",
    }
)
"""必须带 ``id`` 的 debug action。"""

CONTROLLED_ONLY_DEBUG_ACTIONS: frozenset[str] = frozenset({"aggregate", "duplicates"})
"""``include_controlled`` 只能用于这两个 action。"""

NO_SINCE_DEBUG_ACTIONS: frozenset[str] = frozenset({"performance", "aggregate", "duplicates"})
"""这三个 action 用 ``offset`` 翻页，不接受 ``since``。"""

COMPLETION_CRITERIA_KEYS: tuple[str, ...] = (
    "urlContains",
    "urlMatches",
    "selectorExists",
    "selectorMissing",
    "textExists",
    "textMissing",
)
"""``completion_criteria`` 里每个条件对象允许的键（**camelCase**，与 DSH 一致）。

模型看到的 schema 用这套写法，:func:`validate` 也优先接受它们；
下划线写法（``selector_exists``）一样收，但输出统一转成
:data:`COMPLETION_CRITERIA_CLI_KEYS` 的 CLI 形态。
"""

COMPLETION_CRITERIA_CLI_KEYS: dict[str, str] = {
    "urlContains": "url_contains",
    "urlMatches": "url_matches",
    "selectorExists": "selector_exists",
    "selectorMissing": "selector_missing",
    "textExists": "text_exists",
    "textMissing": "text_missing",
}
"""camelCase 条件键 → 送进 ``bsk request-help --completion-criteria`` 的 snake_case 键。"""

COMPLETION_CRITERIA_ALIASES: dict[str, str] = {
    **{key: key for key in COMPLETION_CRITERIA_KEYS},
    **{cli: camel for camel, cli in COMPLETION_CRITERIA_CLI_KEYS.items()},
}
"""接受的条件键 → 规范 camelCase 键。两种写法都收，便于模型自我纠正。"""

_REF_RE = re.compile(r"^@?e\d+$")
"""快照元素引用：``@e3`` / ``e3``。"""

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
"""控制条徽章十六进制颜色：``#RRGGBB``。"""

_SYNC_AFTER_UNSUPPORTED_INTERACT: frozenset[str] = frozenset(
    {"focus", "blur", "upload", "download"}
)
"""不支持 ``sync_after`` / ``until_visible`` 的 ``bsk_interact`` 动作集合（对齐官方 bsk mcp）。"""

_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_MAX_SINCE = 2**63 - 1
"""``since`` 的上界，与 DSH 的 ``Number.MAX_SAFE_INTEGER`` 语义等价的整数哨兵。"""

_LOG_CONTROL_KEYS: tuple[str, ...] = ("since", "limit", "max_text_chars")
"""console/network 共用的游标三件套。"""

_DEBUG_CONTROL_KEYS: tuple[str, ...] = (
    "since",
    "limit",
    "offset",
    "max_chars",
    "budget",
    "slow_ms",
    "window_ms",
    "status",
    "wait_ms",
)

# 调试参数的中文说明。debug 的 24 个 action 共用同一批参数名，
# 所以描述必须写清「哪个 action 用得上」，否则模型会瞎传。
_DEBUG_PROPERTY_DESCRIPTIONS: dict[str, str] = {
    "id": (
        "request/operation/rule_enable/rule_disable/rule_remove/replay/pin/unpin 必填"
        "：request、operation、rule 的 ID，或 wait 的命令 ID（按 action 解释）。"
    ),
    "rule": (
        "rule_add 必填：规则的 JSON 字符串。形如 "
        '{"match":{"url":"https://a.com/*","method":"GET","resource_type":"Fetch"},'
        '"effect":{"type":"block"},"times":1}。'
        "url 必须是绝对地址，* 匹配路径与查询串；默认只作用于 Fetch/XHR，可加 Document。"
        "effect.type 取 block（拦截）、modify（改写同源 url/method/headers/body）或 "
        "mock（用 status/body/headers/delay_ms 伪造响应，delay_ms 0..10000）。"
        "只支持文本 body；times=0 表示一直生效到禁用或抓包结束；规则在本地生效，先匹配先赢。"
        "最大 81920 字符，必须是合法 JSON。"
    ),
    "replay": (
        "replay 必填：要重放的请求 JSON 字符串，形如 "
        '{"key":"唯一标识","url":"https://a.com/api","method":"POST","headers":{}, "body":"..."}。'
        "只会发送一次，重试请复用同一个 key。只允许同源；URL 或 body 有改动/被截断/"
        "未校验时必须整体替换而不是局部修补。URL 最长 16384 字符，抓到的 URL 最长 2048。"
        "重放可能会真的写入服务端数据。最大 81920 字符，必须是合法 JSON。"
    ),
    "slow_ms": "仅 aggregate 可用：慢请求阈值，0..60000 毫秒，默认 1000。",
    "window_ms": "仅 duplicates 可用：重复请求的固定窗口，100..10000 毫秒，默认 1000。",
    "include_controlled": (
        "仅 aggregate/duplicates 可用：把规则命中与重放产生的请求也算进分析"
        "（默认排除）。"
    ),
    "budget": (
        "返回 JSON 的总字节预算，4096..262144，默认 65536；export 不受它限制。"
        "结果里 omitted 为真时，按 next_since/next_offset 继续取。"
    ),
    "url": "requests/分析类 action：大小写敏感的 URL 子串过滤。",
    "method": "requests/分析类 action：精确的 HTTP 方法，例如 GET、POST。",
    "resource_type": "requests/分析类 action：精确的资源类型，例如 Fetch、XHR。",
    "status": "requests/分析类 action：精确的 HTTP 状态码，100..599。",
    "state": "requests/分析类 action：抓包状态过滤，取值 "
    "pending/complete/failed/redirected/interrupted。",
    "kind": "requests/分析类 action：流量分类，取值 all/business/resource/extension。",
    "fields": (
        "requests：要额外返回的字段，逗号分隔。身份字段与 body 可用性始终保留；"
        "可选字段清单用 capabilities 查。"
    ),
    "wait_ms": (
        "仅 wait 可用：等待时长，0..60000 毫秒，默认 10000。它只观察已有执行，"
        "不会重新发送任何命令；命令结束不等于成功，要另看结果。"
    ),
    "command_id": (
        "仅 wait 可用：要等待的命令 ID，来自 activity 或 session_busy 的报错；"
        "不传表示等到空闲为止。"
    ),
    "output": "仅 export 可用：导出 JSON 的新文件路径。返回路径与大小，而不是完整抓包。",
    "run_id": "抓包 ID，不传就用最近一次抓包。",
    "name": "仅 start 可用：这次抓包的简短名字。",
    "part": (
        "request 详情投影，取值 metadata/request/response/headers/timing，"
        "默认 metadata（不含 body 文本）。"
    ),
    "offset": (
        "翻页偏移：body 字符偏移，或 pages/console/performance/分析类的条目偏移，"
        "0..65536。performance/aggregate/duplicates 只能用 offset 翻页，不能用 since。"
    ),
    "max_chars": "body 切片长度，1..16384，默认 4096。",
    "pointer": (
        "RFC 6901 指针，指向完整的、已脱敏的 request/response JSON body；"
        "必须同时把 part 设为 request 或 response。"
    ),
}

_DEBUG_PROPERTY_TYPES: dict[str, str] = {
    "id": "string",
    "rule": "string",
    "replay": "string",
    "slow_ms": "number",
    "window_ms": "number",
    "include_controlled": "boolean",
    "budget": "number",
    "url": "string",
    "method": "string",
    "resource_type": "string",
    "status": "number",
    "state": "string",
    "kind": "string",
    "fields": "string",
    "wait_ms": "number",
    "command_id": "string",
    "output": "string",
    "run_id": "string",
    "name": "string",
    "part": "string",
    "offset": "number",
    "max_chars": "number",
    "pointer": "string",
}

_DEBUG_PROPERTY_ENUMS: dict[str, tuple[str, ...]] = {
    "state": DEBUG_STATE_VALUES,
    "kind": DEBUG_KIND_VALUES,
    "part": DEBUG_PART_VALUES,
}

# 数值范围表：参数名 → (下界, 上界, 中文单位说明)。
_DEBUG_RANGES: dict[str, tuple[int, int]] = {
    "since": (0, _MAX_SINCE),
    "limit": (1, 100),
    "offset": (0, 65536),
    "max_chars": (1, 16384),
    "budget": (4096, 262144),
    "slow_ms": (0, 60000),
    "window_ms": (100, 10000),
    "status": (100, 599),
    "wait_ms": (0, 60000),
}

_COMPLETION_CRITERIA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "request-help 的自动完成条件（可选）：any（满足任一）与 all（全部满足）里"
        "合计最多 8 条条件，stableForMs 表示条件需连续成立多久（毫秒，>=0）。"
        "条件键用 camelCase："
        + "/".join(COMPLETION_CRITERIA_KEYS)
        + "。"
    ),
    "properties": {
        "any": {
            "type": "array",
            "description": "满足其中任意一条就算完成。",
            "items": {
                "type": "object",
                "properties": {
                    key: {"type": "string", "description": f"条件 {key}。"}
                    for key in COMPLETION_CRITERIA_KEYS
                },
            },
        },
        "all": {
            "type": "array",
            "description": "必须全部满足才算完成。",
            "items": {
                "type": "object",
                "properties": {
                    key: {"type": "string", "description": f"条件 {key}。"}
                    for key in COMPLETION_CRITERIA_KEYS
                },
            },
        },
        "stableForMs": {
            "type": "number",
            "description": "条件需连续成立多久（毫秒）才算完成，>=0，默认 0。",
        },
    },
}


def _action_property(tool: str) -> dict[str, Any]:
    """构造 ``action`` 属性；``enum`` 一律从 :data:`TOOL_ACTIONS` 取。"""
    actions = TOOL_ACTIONS[tool]
    return {
        "type": "string",
        "enum": list(actions),
        "description": (
            "要执行的操作，取值 "
            + " / ".join(actions)
            + "。它是必填项，其余参数按 action 取舍，写错会被拒绝并说明原因。"
        ),
    }


def _p(  # noqa: PLR0913 - 纯数据构造器，参数多但无逻辑
    type_: str,
    description: str,
    *,
    enum: tuple[str, ...] | None = None,
    items: dict[str, Any] | None = None,
    properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造一个 JSON Schema 属性。

    刻意不提供 ``required`` / ``integer`` 两个入口：前者 AstrBot 不读，
    后者会触发 ``SUPPORTED_TYPES`` 白名单失败（见模块 docstring）。
    """
    prop: dict[str, Any] = {"type": type_, "description": description}
    if enum is not None:
        prop["enum"] = list(enum)
    if items is not None:
        prop["items"] = items
    if properties is not None:
        prop["properties"] = properties
    return prop


# 跨工具共享的属性（同一含义在不同工具里必须字面一致）。
_SESSION_PROP = _p(
    "string",
    "要操作的浏览器会话 ID，必须是用 bsk_session(action=\"start\") 创建的。"
    "省略则用 current 会话（最近一次 start 或被指定过的那一个）。",
)
_TAB_ID_PROP = _p(
    "number",
    "目标标签页 ID（来自 bsk_tabs(action=\"list\")）。省略则用 Agent Window 的当前活动标签页。"
    "指定了就会把命令打在那一页上。",
)
_TARGET_PROP = _p("string", "元素定位：快照引用（如 @e3、e3）或 CSS 选择器。")
_HTML_REF_PROP = _p(
    "string",
    "从最近一次 observe/snapshot 拿到的快照引用（形如 @e3），限定只导出该子树的 HTML。",
)
_SCREENSHOT_REF_PROP = _p(
    "string", "从最近一次 observe/snapshot 拿到的快照引用（形如 @e3），只截该元素。"
)
_WAIT_UNTIL_PROP = _p(
    "string",
    "等待的页面生命周期阶段，默认 load。",
    enum=WAIT_UNTIL_VALUES,
)
_TIMEOUT_MS_PROP = _p("number", "本命令的超时时间（毫秒），必须大于 0。")
_DEVICE_PROP = _p("string", "设备预设名。", enum=DEVICE_PRESETS)
_WIDTH_PROP = _p("number", "宽度（CSS 像素）。resize 时为 100..7680，且必须与 height 同时给。")
_HEIGHT_PROP = _p("number", "高度（CSS 像素）。resize 时为 100..7680，且必须与 width 同时给。")

# ``bsk_debug`` 独占的 23 个参数。
#
# 为什么单独抽一张表：``bsk_inspect`` 与 ``bsk_debug`` 是**互斥**的两套参数 ——
# 日常读页面不需要那 3260 字符的调试参数说明，用到调试时才带 ``bsk_debug``。
# 抽表是为了让"哪些参数属于 debug"只有一处定义，两个 schema 都从这里取，
# 也就不可能出现"拆分后某个参数两边都在/两边都没有"。
#
# 表里**没有** ``debug_action``：那只是 ``bsk_debug`` 刚造出来时给 ``action``
# 起的别名，而 ``bsk_debug`` 是本次新增的工具、任何既有提示词都不可能写过它，
# 所以别名是纯粹的冗余（多占 738 字符的 prompt，还让模型多一个选错的机会）。
# 调试子动作的唯一入口就是工具级的 ``action``。
_DEBUG_ONLY_PROPS: dict[str, Any] = {
    "id": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["id"]),
    "rule": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["rule"]),
    "replay": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["replay"]),
    "slow_ms": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["slow_ms"]),
    "window_ms": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["window_ms"]),
    "include_controlled": _p("boolean", _DEBUG_PROPERTY_DESCRIPTIONS["include_controlled"]),
    "budget": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["budget"]),
    "url": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["url"]),
    "method": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["method"]),
    "resource_type": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["resource_type"]),
    "status": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["status"]),
    "state": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["state"], enum=DEBUG_STATE_VALUES),
    "kind": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["kind"], enum=DEBUG_KIND_VALUES),
    "fields": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["fields"]),
    "wait_ms": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["wait_ms"]),
    "command_id": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["command_id"]),
    "output": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["output"]),
    "run_id": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["run_id"]),
    "name": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["name"]),
    "part": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["part"], enum=DEBUG_PART_VALUES),
    "offset": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["offset"]),
    "max_chars": _p("number", _DEBUG_PROPERTY_DESCRIPTIONS["max_chars"]),
    "pointer": _p("string", _DEBUG_PROPERTY_DESCRIPTIONS["pointer"]),
}


# ---------------------------------------------------------------------------
# 八个工具的完整 schema
# ---------------------------------------------------------------------------

def _schema(tool: str, properties: dict[str, Any]) -> dict[str, Any]:
    """拼一个工具 schema。

    ``required`` 只声明 ``action``：AstrBot 的 ``spec_to_func`` 不生成它，
    但我们走的是「装饰器注册后覆写 ``parameters``」这条路，覆写后的 schema
    会被原样交给 provider，所以这里写的 ``required`` 是**真的会传给模型**的
    （DSH 侧同样是 ``required: ["action"]``）。其余参数的必填仍然只能靠
    :func:`validate` 在运行时报中文错 —— AstrBot 读不懂 per-action 的必填。
    """
    return {
        "type": "object",
        "required": ["action"],
        "properties": {"action": _action_property(tool), **properties},
    }


_EXPECT_PROP = _p(
    "array",
    '操作前断言列表（bsk 0.7.x target 策略），形如 [{"target":"@e1","field":"text","equals":"保存"}]。',
    items={
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "要核对的元素引用或选择器。"},
            "field": {"type": "string", "description": "要核对的字段（如 text/value/checked/exists）。"},
            "equals": {"type": "string", "description": "期望完全相等的值。"},
            "contains": {"type": "string", "description": "期望包含的子串。"},
        },
    },
)

TOOL_SCHEMAS: dict[str, dict] = {
    "bsk_session": _schema(
        "bsk_session",
        {
            "url": _p("string", "start/open：要打开的网址（open 必填，start 可选）；给了就不能是空串。"),
            "width": _p("number", "start/open：Agent Window 宽度（CSS 像素），必须与 height 同时给。"),
            "height": _p("number", "start/open：Agent Window 高度（CSS 像素），必须与 width 同时给。"),
            "no_focus": _p(
                "boolean",
                "start：是否在后台打开（默认后台不抢焦点；如需前台弹出请显式传 focus=true）。",
            ),
            "focus": _p(
                "boolean",
                "start/open：设为 true 将新建的 Agent Window 弹到前台；默认 false 保持后台不打扰。",
            ),
            "agent_name": _p(
                "string",
                "start/open：浏览器控制条上显示的代理名称（1..80 字符）；省略时优先使用插件配置或 CEP 角色昵称。",
            ),
            "project": _p(
                "string",
                "start/open：显示在代理名称旁的项目标签（1..120 字符，需配合 agent_name 生效）。",
            ),
            "controller_color": _p(
                "string",
                "start/open：浏览器控制条徽章颜色（#RRGGBB，如 #2563eb；需配合 agent_name 生效）。",
            ),
            "incognito": _p("boolean", "open：是否以无痕/隐私模式新建 Agent Window。"),
            "browser": _p(
                "string",
                "start/open/browser_*：目标浏览器实例 ID 或唯一名称。",
            ),
            "device": _DEVICE_PROP,
            "session": _p(
                "string",
                "stop/open/sync/browser_enhance：要操作的自有会话 ID；省略时使用 current 会话。",
            ),
            "tab_id": _TAB_ID_PROP,
            "wait_until": _WAIT_UNTIL_PROP,
            "wait_for": _p("string", "open/sync：等待渲染后的页面包含该文本子串后再返回。"),
            "wait_not": _p("string", "open/sync：等待渲染后的页面不再包含该文本子串后再返回。"),
            "timeout_ms": _TIMEOUT_MS_PROP,
            "max_tokens": _p("number", "open/sync：捕获页面的 token 预算（0 表示无上限）。"),
            "compact": _p(
                "boolean",
                "open/sync：是否使用紧凑输出（默认 true，同页同步返回 @vom-diff 增量补丁省 token；设为 false 输出完整内容）。",
            ),
            "find": _p(
                "array",
                "open/sync：只返回包含这些关键词（不区分大小写）的页面行及其上下文，大幅压缩大页面。",
                items={"type": "string"},
            ),
            "start_line": _p("number", "open/sync：从第几行开始读取页面窗口（1-based）。"),
            "line_count": _p("number", "open/sync：配合 start_line 一次读取多少行（默认 100）。"),
            "save_full": _p(
                "string",
                "open/sync：把未裁剪的完整观察结果保存到插件安全目录的文件名（随后可用 bsk_inspect view 离线查阅）。",
            ),
            "policy": _p("string", "sync：协作控制策略（auto/strict/target）。", enum=SYNC_POLICY_VALUES),
            "match_text": _p(
                "array",
                "sync：围绕这些关键词保留上下文窗口，折叠窗口外的无状态编号按钮。",
                items={"type": "string"},
            ),
            "context_lines": _p("number", "sync：配合 find/match_text 保留前后上下文行数（0..200）。"),
            "wait": _p("boolean", "browser_enhance：是否阻塞等待用户确认、Firefox 重启并恢复标签页。"),
            "timeout_sec": _p("number", "browser_enhance：配合 wait=true 时的最大等待秒数（1..180）。"),
            "capability": _p("string", "browser_enhance：展示在 Firefox 授权弹窗里的能力名。"),
            "reason": _p("string", "browser_enhance/browser_restore_normal：展示给用户或记入审计的原因说明。"),
            "filename": _p("string", "diagnostics 可选：导出脱敏诊断包的文件名（保存到插件安全 diagnostics 目录）。"),
        },
    ),
    "bsk_page": _schema(
        "bsk_page",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "url": _p("string", "navigate 必填：要打开的网址，不能是空串。"),
            "wait_until": _WAIT_UNTIL_PROP,
            "timeout_ms": _TIMEOUT_MS_PROP,
            "hard": _p("boolean", "reload：true 表示绕过 HTTP 缓存强制刷新。"),
            "target": _p("string", "wait_for_element 必填：要等待的元素引用（@e3）或 CSS 选择器。"),
            "state": _p(
                "string",
                "wait_for_element：等待的元素状态，默认 visible。",
                enum=WAIT_ELEMENT_STATES,
            ),
            "poll_ms": _p("number", "wait_for_element：轮询间隔毫秒数（16..2000，默认 100）。"),
            "duration_ms": _p("number", "wait_ms 必填：在 daemon 侧休眠的毫秒数（1..60000）。"),
        },
    ),
    "bsk_inspect": _schema(
        "bsk_inspect",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "cursor": _p(
                "string",
                "observe：继续取被省略的内容。翻页后上一页的 ref 会失效。"
                "snapshot 不支持 cursor。",
            ),
            "max_depth": _p("number", "observe/snapshot：树的最大深度，超过就截断。"),
            "max_tokens": _p("number", "observe/snapshot：渲染结果的 token 软上限（约 4 字符/token）。"),
            "probe_hover": _p(
                "boolean",
                "observe：是否主动悬停控件以探测悬停菜单与提示（耗时数秒，仅静态观察缺失悬停内容时开启）。",
            ),
            "max_bytes": _p(
                "number",
                "html/read/extract：返回内容的字节上限，必须大于 0。",
            ),
            "since": _p(
                "number",
                "console/network：增量游标，按 ID 去重，>=0。"
                "要按 offset 翻页的抓包分析请用 bsk_debug。",
            ),
            "limit": _p("number", "console/network：最多返回多少条，必须大于 0。"),
            "max_text_chars": _p("number", "console/network：每条文本最多多少字符，必须大于 0。"),
            "include_stack": _p("boolean", "console：是否附带结构化调用栈。"),
            "level": _p("string", "console：按日志级别过滤（不区分大小写，如 error / warning / log）。"),
            "include_browser": _p("boolean", "console：是否包含浏览器级控制台消息（Firefox 增强模式）。"),
            "failed": _p("boolean", "network：设为 true 仅返回失败或 HTTP 状态码 >= 400 的请求，大幅节省 token。"),
            "url": _p("string", "network：按 URL 子串过滤（不区分大小写）。"),
            "ref": _p("string", _HTML_REF_PROP["description"] + " screenshot/read/extract 也可用它定位元素。"),
            "full_page": _p(
                "boolean",
                "screenshot：设为 true 滚动拼接整页长截图（不能与 ref 同时使用）；默认 false 只截可见区域。",
            ),
            "send_to_user": _p(
                "boolean",
                "screenshot：设为 true 直接把截图作为图片消息发送给用户（与 full_page、return_image_to_llm 可自由组合）；默认 false。",
            ),
            "return_image_to_llm": _p(
                "boolean",
                "screenshot：是否把截图图像块直返给视觉模型看图（省略时自动探测当前模型是否支持视觉；true 强制看图，false 仅返回文字描述与路径）。",
            ),
            "scope": _p(
                "string",
                "screenshot（配合 full_page=true）：follow 跟随滚动新增内容，current 只截当前文档高度。",
                enum=SCREENSHOT_SCOPE_VALUES,
            ),
            "selector": _p("string", "read/extract：主文档中的 CSS 选择器。"),
            "read_fields": _p(
                "array",
                'read/extract(list)：要采集的字段定义列表，如 [{"key":"title","read":"text","selector":"h3"}]。无需执行 JS。',
                items={
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "description": "输出字段名。"},
                        "read": {"type": "string", "description": "读取方式：text / attribute / value / checked / exists。"},
                        "selector": {"type": "string", "description": "可选相对子选择器。"},
                        "attribute": {"type": "string", "description": "read=attribute 时的属性名。"},
                    },
                },
            ),
            "max_nodes": _p("number", "read：最多读取多少个匹配节点（正整数）。"),
            "timeout_ms": _TIMEOUT_MS_PROP,
            "full": _p("boolean", "read/extract：true 表示禁用紧凑截断并输出完整结构化结果。"),
            "extract_action": _p(
                "string",
                "extract 必填：discover（发现表格/列表容器）、table（抽取表格）或 list（抽取列表）。",
                enum=EXTRACT_ACTION_VALUES,
            ),
            "target": _p("string", "extract(table/list)：由 extract discover 返回的 target_id。"),
            "item_selector": _p("string", "extract(list)：相对于列表容器的单项 CSS 选择器。"),
            "max_rows": _p("number", "extract：最多抽取多少行（正整数）。"),
            "max_columns": _p("number", "extract：最多抽取多少列（正整数）。"),
            "output_format": _p(
                "string",
                "extract：输出格式（json 或 csv；csv 自动安全落盘到插件下载目录并返回路径与前几行预览）。",
                enum=EXTRACT_FORMAT_VALUES,
            ),
            "csv_safe": _p("boolean", "extract(csv)：为公式样单元格加单引号前缀以防 CSV 公式注入。"),
            "overwrite": _p("boolean", "extract(csv)：目标文件名已存在时是否允许覆盖。"),
            "filename": _p("string", "extract(csv) 可选：导出 CSV 的安全文件名（不含目录路径）。"),
            "file": _p("string", "view 必填：由 sync/open/plan 的 save_full 保存的观察文件名（仅限插件观察目录）。"),
            "start_line": _p("number", "view：起始行号（1-based，默认 1）。"),
            "line_count": _p("number", "view：最多展示多少行（默认 120）。"),
            "find": _p("string", "view：按字面关键词搜索并列出所有匹配行号。"),
        },
    ),
    "bsk_plan": _schema(
        "bsk_plan",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "steps": _p(
                "array",
                'run 必填：1–20 个已决策动作步骤，按序执行、遇错即停并返回同步后页面。每项形如 {"action":"fill","ref":"@e1","value":"关键字"} 或 {"action":"click","ref":"@e2"}，可选带单步 expect。',
                items={
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "description": "步骤动作（click/fill/select/hover/press/drag/scroll-to/wheel/navigate/wait-for-element）。"},
                        "ref": {"type": "string", "description": "目标元素引用（如 @e1）。"},
                        "selector": {"type": "string", "description": "目标 CSS 选择器。"},
                        "target": {"type": "string", "description": "目标元素引用或选择器简写。"},
                        "value": {"type": "string", "description": "fill 文本值。"},
                        "values": {"type": "array", "description": "select 选项值列表。", "items": {"type": "string"}},
                        "key": {"type": "string", "description": "press 按键名。"},
                        "url": {"type": "string", "description": "navigate 目标地址。"},
                        "expect": {
                            "type": "array",
                            "description": "可选：仅对该步骤生效的前置断言列表。",
                            "items": {"type": "object"},
                        },
                    },
                },
            ),
            "step_action": _p(
                "string",
                "step 必填：单个动作类型（9 项，不含 wait-for-element）。",
                enum=STEP_ACTIONS,
            ),
            "params": _p(
                "object",
                "step 必填：动作参数 JSON 对象（含 ref/selector/value/key 等协议字段）。",
            ),
            "until_visible": _p(
                "string",
                "可选：全部步骤完成后等待该 CSS 选择器变为可见（支持主文档与同源 iframe）。",
            ),
            "wait_timeout_ms": _p("number", "配合 until_visible 的就绪等待上限（1..25000 毫秒，默认 5000）。"),
            "max_tokens": _p("number", "执行后同步页面的 token 预算（0 表示无上限）。"),
            "compact": _p("boolean", "是否紧凑输出（默认 true，返回增量 diff 省 token）。"),
            "save_full": _p("string", "可选：将完整结果保存到插件安全观察目录的文件名。"),
            "expect": _p(
                "array",
                '仅 step 可用：单步操作前断言列表（action=run 请把 expect 放在对应 steps[i] 对象内）。',
                items=_EXPECT_PROP["items"],
            ),
            "policy": _p("string", "step 可选：执行后同步策略（auto/strict/target）。", enum=SYNC_POLICY_VALUES),
            "match_text": _p(
                "array",
                "run 可选：保留匹配关键词附近上下文，折叠窗口外无状态编号按钮。",
                items={"type": "string"},
            ),
            "context_lines": _p("number", "run 可选：match_text 保留的上下文行数（0..200，默认 12）。"),
        },
    ),
    "bsk_ledger": _schema(
        "bsk_ledger",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "operation_id": _p("string", "resolve 可选：仅核销指定的单个挂起 operation_id。"),
        },
    ),
    "bsk_debug": _schema(
        "bsk_debug",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "since": _p(
                "number",
                "console/pages：增量游标，按 ID 去重，>=0。"
                "performance/aggregate/duplicates 不接受 since，请改用 offset。",
            ),
            "limit": _p("number", "列表类 action：最多返回多少条，范围 1..100。"),
            **_DEBUG_ONLY_PROPS,
        },
    ),
    "bsk_load_tools": {
        "type": "object",
        "required": ["action"],
        "properties": {
            "action": _p(
                "string",
                "要查看/引导哪一组扩展能力。目前只有 debug（抓包与网络调试），"
                "填 debug 即可；本工具只读返回用法说明，不改动当前轮次工具列表。",
                enum=TOOL_ACTIONS["bsk_load_tools"],
            ),
        },
    },
    "bsk_interact": _schema(
        "bsk_interact",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "target": _TARGET_PROP,
            "button": _p("string", "click/drag：鼠标键，默认 left。", enum=CLICK_BUTTON_VALUES),
            "click_count": _p("number", "click：连击次数，双击就是 2；Canvas 只接受 1 或 2。"),
            "capture_id": _p(
                "string",
                "click：Canvas 截图的单次捕获 ID；用它定位时必须同时给 image_x 与 image_y。",
            ),
            "image_x": _p("number", "click：坐标 X，单位是原始 PNG 像素；必须与 capture_id、image_y 同时给。"),
            "image_y": _p("number", "click：坐标 Y，单位是原始 PNG 像素；必须与 capture_id、image_x 同时给。"),
            "value": _p("string", "fill 必填：要输入的文本。"),
            "no_clear": _p(
                "boolean",
                "fill：追加到原有内容末尾，而不是先清空。工具会自动把光标移到位，不用先点击。",
            ),
            "modifiers": _p(
                "array",
                "hover/wheel/click/press/drag：过程中按住的修饰键。",
                items={"type": "string", "enum": list(MODIFIER_VALUES)},
            ),
            "settle_ms": _p("number", "hover：等待悬浮触发的内容稳定下来的毫秒数，必须大于 0，默认 200。"),
            "delta_x": _p("number", "wheel：水平滚动量，单位 CSS 像素，正数向右。"),
            "delta_y": _p("number", "wheel：垂直滚动量，单位 CSS 像素，正数向下。"),
            "timeout_ms": _TIMEOUT_MS_PROP,
            "values": _p(
                "array",
                "select 必填：要选中的 option value 列表，至少 1 项；会整体替换当前选择。",
                items={"type": "string"},
            ),
            "key": _p(
                "string",
                "press 必填：键名或组合键，例如 Enter、Escape、ArrowDown、Ctrl+A。",
            ),
            "hold_ms": _p("number", "press/drag：按下到松开之间保持的毫秒数。"),
            "to": _p("string", "drag：目标放置元素的快照引用或 CSS 选择器（与 dx/dy 互斥）。"),
            "dx": _p("number", "drag：相对水平拖拽偏移像素（与 to 互斥）。"),
            "dy": _p("number", "drag：相对垂直拖拽偏移像素（与 to 互斥）。"),
            "mode": _p(
                "string",
                "drag：手势模式（press-move-release / click-move-click）；upload：投递模式（input / drop）。",
            ),
            "from_offset_x": _p("number", "drag：起点水平偏移（CSS 像素）。"),
            "from_offset_y": _p("number", "drag：起点垂直偏移（CSS 像素）。"),
            "to_offset_x": _p("number", "drag：终点水平偏移（CSS 像素）。"),
            "to_offset_y": _p("number", "drag：终点垂直偏移（CSS 像素）。"),
            "duration_ms": _p("number", "drag：拖拽持续毫秒数（默认 500）。"),
            "files": _p(
                "array",
                "upload 必填：待上传的本地文件路径列表（严格受插件上传目录白名单限制，默认关闭）。",
                items={"type": "string"},
            ),
            "filename": _p("string", "download 可选：保存到安全下载目录的目标文件名（不含目录路径）。"),
            "overwrite": _p("boolean", "download 可选：目标文件名已存在时是否允许覆盖。"),
            "no_popup_tracking": _p(
                "boolean",
                "click/press：跳过新弹窗/新标签页追踪等待（点击纯页内按钮更快）。",
            ),
            "trusted": _p(
                "boolean",
                "click/press/drag：在 Firefox 增强模式下派发浏览器级可信输入（Chromium 上自动忽略）。",
            ),
            "expect": _EXPECT_PROP,
            "sync_after": _p(
                "boolean",
                "设为 true 时在交互完成后自动等待并同步最新页面状态（一步走 bsk step，省去一轮 sync/observe；不支持 focus/blur/upload/download）。",
            ),
            "until_visible": _p(
                "string",
                "交互完成后等待该 CSS 选择器变为可见再同步返回（自动隐含 sync_after=true；不支持 focus/blur/upload/download）。",
            ),
            "wait_timeout_ms": _p(
                "number",
                "配合 sync_after / until_visible 的就绪等待上限（1..25000 毫秒，默认 5000）。",
            ),
            "policy": _p(
                "string",
                "配合 sync_after / until_visible 的执行后同步策略（auto/strict/target）。",
                enum=SYNC_POLICY_VALUES,
            ),
            "max_tokens": _p(
                "number",
                "配合 sync_after / until_visible 的执行后同步页面 token 预算（>=0，0 表示无上限）。",
            ),
            "compact": _p(
                "boolean",
                "配合 sync_after / until_visible 时是否使用紧凑输出（默认 true）。",
            ),
            "save_full": _p(
                "string",
                "配合 sync_after / until_visible 时保存完整观察结果到安全目录的文件名。",
            ),
        },
    ),
    "bsk_tabs": _schema(
        "bsk_tabs",
        {
            "session": _SESSION_PROP,
            "tab_id": _p("number", "select/close/borrow/return 必填：来自 list 或 create 的标签页 ID。"),
            "scope": _p(
                "string",
                "list：列出哪个范围的标签页，默认 all。",
                enum=TABS_SCOPE_VALUES,
            ),
            "url": _p("string", "create：新标签页要打开的网址，默认 chrome://newtab/。"),
            "active": _p("boolean", "create：是否切到新标签页，默认 true。"),
            "index": _p("number", "create：插入位置下标。"),
        },
    ),
    "bsk_assist": _schema(
        "bsk_assist",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "width": _p(
                "number",
                "resize 必填、emulate 可选：宽度（CSS 像素）。"
                "resize 时范围 100..7680；emulate 时要求与 height 同时给。",
            ),
            "height": _p(
                "number",
                "resize 必填、emulate 可选：高度（CSS 像素）。"
                "resize 时范围 100..7680；emulate 时要求与 width 同时给。",
            ),
            "device": _p("string", "emulate：内置设备预设。", enum=DEVICE_PRESETS),
            "dpr": _p("number", "emulate：设备像素比（无 device 时须配合 width/height）。"),
            "mobile": _p(
                "boolean",
                "emulate：模拟移动端视口（无 device 时须同时给 width 与 height，与 no_mobile 互斥）。",
            ),
            "no_mobile": _p("boolean", "emulate：关闭设备预设的移动端视口标记（与 mobile 互斥）。"),
            "ua": _p("string", "emulate：自定义 User-Agent 字符串。"),
            "accept_language": _p("string", "emulate：自定义 Accept-Language 请求头（需配合 ua 或 device）。"),
            "touch": _p("boolean", "emulate：开启触摸事件模拟（与 no_touch 互斥）。"),
            "no_touch": _p("boolean", "emulate：关闭设备预设的触摸事件模拟（与 touch 互斥）。"),
            "max_touch_points": _p("number", "emulate：触摸模拟上报的触点数（正整数，隐含开启 touch）。"),
            "off": _p("boolean", "emulate：清除该标签页上的全部模拟设置，只能单独使用。"),
            "prompt": _p(
                "string",
                "request-help 必填：显示在浏览器浮层里、写给用户看的具体操作说明。",
            ),
            "title": _p("string", "request-help：浮层标题。"),
            "targets": _p(
                "array",
                "request-help：要滚动到并高亮的快照引用或 CSS 选择器列表。",
                items={"type": "string"},
            ),
            "timeout_ms": _p("number", "request-help：最多等用户多久（毫秒），默认 300000。"),
            "completion_criteria": _COMPLETION_CRITERIA_SCHEMA,
            "dialog_id": _p(
                "string",
                "dialog_accept / dialog_dismiss 必填：挂起的原生对话框 ID（来自 dialog_status）。",
            ),
            "text": _p("string", "dialog_accept 可选：为 prompt 对话框提供的输入文本（允许空字符串）。"),
            "operation_id": _p(
                "string",
                "operation_await / operation_cancel 必填：被原生对话框挂起的原操作 ID。",
            ),
            "wait_ms": _p("number", "operation_await 可选：等待原操作结果返回的毫秒数（默认 10000）。"),
            "filename": _p(
                "string",
                "operation_await 可选：若被弹窗挂起的原操作是网页下载，传此文件名将保留的下载安全保存到插件下载目录。",
            ),
            "overwrite": _p("boolean", "operation_await 可选：配合 filename 时允许覆盖已有同名下载文件。"),
        },
    ),
    "bsk_video": _schema(
        "bsk_video",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "recording": _p("string", "status/stop/save/discard 可选：录屏 ID（仅 1 条时可省略）。"),
            "browser": _p("string", "status/stop/save/list/discard 可选：浏览器实例 ID。"),
            "duration_sec": _p("number", "start 可选：最大录制秒数（默认 60）。"),
            "quality": _p("string", "start 可选：画质（standard/clear）。", enum=VIDEO_QUALITY_VALUES),
            "filename": _p("string", "save 必填、stop 可选：导出到安全录屏目录的 MP4 文件名。"),
            "overwrite": _p("boolean", "stop/save 可选：是否覆盖同名文件。"),
        },
    ),
    "bsk_record": _schema(
        "bsk_record",
        {
            "browser": _p("string", "start 可选：目标浏览器实例 ID。"),
            "tab_id": _TAB_ID_PROP,
            "url": _p("string", "start 可选：录制前先打开的 http(s) 网址。"),
            "purpose": _p("string", "start 可选：记录在 trace 中的任务目的描述。"),
            "max_page_tokens": _p("number", "start 可选：每页观察的最大 token 数（默认 3000）。"),
            "redact_values": _p("boolean", "start 可选：是否对所有表单输入值脱敏。"),
            "capture_network": _p("boolean", "start 可选：录制时同步采集关联 HTTP 请求（需 bsk >= 0.7.2）。"),
            "output_name": _p("string", "start/stop 可选：保存到插件安全 traces 下的目录名。"),
        },
    ),
    "bsk_recipe": _schema(
        "bsk_recipe",
        {
            "session": _SESSION_PROP,
            "tab_id": _TAB_ID_PROP,
            "name": _p("string", "show/draft/run/rm 必填、save 可选：配方名称。"),
            "site": _p("string", "list 可选：按站点 origin 过滤（如 https://erp.example.com）。"),
            "params": _p("object", "run 可选：传给配方的键值对参数对象。"),
            "description": _p("string", "draft 可选：配方用途描述。"),
            "recipe": _p(
                "object",
                "save 可选：已审核的完整配方 JSON 文档对象（与 file 二选一，优先推荐直接传对象）。",
            ),
            "file": _p(
                "string",
                "save 可选：位于插件安全 recipes 目录内的配方文件名（与 recipe 二选一）。",
            ),
            "use_session": _p("boolean", "run 可选：是否在当前已有会话的标签页上运行（默认新建临时会话）。"),
            "keep_session": _p("boolean", "run 可选：新建会话运行完成后是否保留窗口不关闭。"),
            "checked_run_id": _p("string", "run 可选：人工核实不确定运行结果后的 run_id，用于解除阻塞。"),
            "browser": _p("string", "run 可选：新建会话时指定的浏览器实例 ID。"),
        },
    ),
}
"""工具名 → 完整 JSON Schema（键与 :data:`TOOL_ACTIONS` 一致，全部静态注册）。"""


TOOL_DESCRIPTIONS: dict[str, str] = {
    "bsk_session": (
        "管理浏览器会话，支持一键打开链接、访问网址、浏览网页、增量同步页面、等待人工交还与环境诊断（browser open/sync url）。"
        "action 取 start / stop / list / open / sync / wait / status / browsers / diagnostics / "
        "browser_enhance / browser_enhance_status / browser_restore_normal。"
        "推荐优先用 open 一键打开+紧凑同步、sync 增量同步（支持 find/start_line/save_full）；查环境用 status / browsers。"
    ),
    "bsk_page": (
        "在浏览器当前标签页打开链接、打开网页、访问网址、浏览网页与等待（browser open/navigate url）。"
        "action 取 navigate / back / forward / reload / wait / "
        "wait_for_element / wait_ms。navigate 必填 url；wait_for_element 等待指定元素变为 "
        "visible/hidden/attached/detached；wait_ms 在后台等待指定毫秒。"
    ),
    "bsk_inspect": (
        "在浏览器中浏览网页、读取网页正文、无 JS 抽取字段表格以及网页截图发图（browser read/extract/screenshot）。"
        "action 取 observe / snapshot / html / screenshot / console / network / read / extract / view。"
        "读页面优先 observe，读表用 read / extract（CSV 自动沙箱导出）；console 支持 level，network 支持 failed/url；"
        "screenshot 支持 full_page、return_image_to_llm（直返视觉模型看图）与 send_to_user=true（直发 QQ 聊天）。抓包与规则调试改用 bsk_debug。"
    ),
    "bsk_plan": (
        "浏览器网页自动化多步原子批处理与单步同步执行（browser batch/workflow，适合打开网页后连续填表、搜索、点击，大幅减少对话轮次）。"
        "action 取 run（按序执行 1–20 步、遇错即停并返回同步状态，单步断言 expect 写在 steps[i] 内）"
        "或 step（单步动作并同步，支持顶层 expect）。填表/搜索/连续点击优先用本工具。"
    ),
    "bsk_ledger": (
        "检查或核销 Intent WAL 中处于 UNKNOWN 状态的操作台账。"
        "action 取 status（查看挂起的未知操作）或 resolve（在人工/观察确认业务状态后解除写操作保护）。"
    ),
    "bsk_debug": (
        "调试与网络流量控制：抓包、分析、导出证据，以及显式控制请求。"
        "什么时候用它：要查接口返回、慢请求、重复请求，或要拦截/改写/伪造请求时。"
        "action 取 performance / aggregate / duplicates / capabilities / activity / "
        "wait / pin / unpin / start / stop / status / requests / request / operations / "
        "operation / console / pages / export / rules / rule_add / rule_enable / "
        "rule_disable / rule_remove / replay。action 就是子动作本身。"
        "典型顺序：先 start 开抓包，再去访问页面，最后读结果。"
        "rule_add/rule_enable 能拦截、改写或伪造真实请求；"
        "replay 会带着用户的 cookie 重新发送一次请求，可能改动服务端数据。"
    ),
    "bsk_load_tools": (
        "查看扩展调试能力引导（只读，不修改本轮工具列表以保护 KV 缓存）。目前只有一组：debug。"
        "bsk_debug 已静态注册：在常规模式下可直接调用 bsk_debug，"
        "在 deferred_tool_search 模式下可通过 astrbot_tool_search / astrbot_invoke_tool 调用。"
        "调用本工具可获取这一轮调试所需的 bsk_debug 常用动作与调用指引"
        "（performance / aggregate / requests / rule_add / replay 等）。"
    ),
    "bsk_interact": (
        "与当前标签页交互。action 取 click / hover / wheel / scroll-to / focus / blur / fill / "
        "select / press / drag / upload / download。"
        "支持 sync_after=true 与 until_visible 一次操作合并等待与同步（直省一轮工具往返），"
        "以及 no_popup_tracking、trusted（Firefox 增强）与 expect 前置断言。"
        "upload 受严格白名单目录限制且默认关闭；download 自动落盘到插件安全下载目录。"
    ),
    "bsk_tabs": (
        "管理当前会话可见的标签页。action 取 list / create / select / close / borrow / return。"
        "select/close/borrow/return 必填 tab_id，取自 list 或 create。"
        "borrow 会把用户自己的标签页移进 Agent Window，用完请尽快 return。"
    ),
    "bsk_assist": (
        "显示设置、求助真人，以及处理阻塞页面的原生 JS 弹窗与挂起操作。"
        "action 取 resize / emulate / request-help / dialog_status / dialog_accept / "
        "dialog_dismiss / operation_await / operation_cancel。"
        "遇到原生 alert/confirm/prompt/beforeunload 卡住时，先 dialog_status 再 accept/dismiss，"
        "然后用 operation_await 取回原操作结果，切勿重复提交。"
    ),
    "bsk_video": (
        "将任务标签页录制为 H.264 MP4 并导出到安全目录（需在插件配置开启 enable_video）。"
        "action 取 start / status / stop / save / list / discard。"
    ),
    "bsk_record": (
        "录制用户在浏览器里的操作为语义 Trace 文件（需在插件配置开启 enable_record）。"
        "action 取 start（会打开窗口并持续等待用户在浏览器完成录制，可选 capture_network）或 stop。"
    ),
    "bsk_recipe": (
        "管理并回放已审核的浏览器自动化工作流配方，免去逐轮模型推理（需开启 enable_recipe）。"
        "action 取 list / show / draft / save / run / rm（完整支持 draft -> save -> run 闭环）。"
    ),
}
"""工具名 → 给模型看的中文描述，键与 :data:`TOOL_SCHEMAS` 完全一致。"""


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------

_CAMEL_BOUNDARY = re.compile(r"(?<!^)(?=[A-Z])")


def _to_snake(name: str) -> str:
    """``maxDepth`` → ``max_depth``；已经是 snake_case 的原样返回。"""
    if not name:
        return name
    if "-" in name:
        name = name.replace("-", "_")
    if "_" in name or name.islower():
        return name
    return _CAMEL_BOUNDARY.sub("_", name).lower()


def normalize_args(raw: dict) -> dict:
    """把模型传来的参数归一化成内部 ``snake_case``。

    规则：

    - 同时接受 ``snake_case`` 与 ``camelCase``（camelCase 转成 snake_case）；
    - 键名里的连字符也算分隔符（``tab-id`` → ``tab_id``）；
    - ``action`` 值里的连字符转下划线（``"scroll-to"`` → ``"scroll_to"``）；
    - 去掉值为 ``None`` 的键。

    **不抛异常**：非法输入（不是 dict、键名不是字符串等）原样跳过，
    真正的报错交给 :func:`validate`，这样错误消息能说清是哪个参数。

    Args:
        raw: 模型传来的原始参数字典。

    Returns:
        新的 dict，键是 snake_case。
    """
    if not isinstance(raw, dict):
        return {}

    out: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        normalized = _to_snake(key.strip())
        if not normalized or not _SNAKE_RE.match(normalized):
            # 键名归一化后仍不是合法标识符：保留原样，让 validate 报「未知参数」。
            normalized = key.strip()
        if value is None:
            continue
        if normalized == "action" and isinstance(value, str):
            # 连字符归一化只对 ``action`` 做：它是唯一一个取值里可能出现
            # 连字符的键（``scroll-to`` / ``request-help``）。子动作的取值
            # （``rule_add`` 这类）本身就用下划线，模型的 ``rule-add``
            # 也在这一步被归一成 ``rule_add``，所以不需要第二张别名表。
            out[normalized] = value.strip().lower().replace("-", "_")
        elif isinstance(value, str):
            out[normalized] = value.strip()
        else:
            out[normalized] = value
    return out


# ---------------------------------------------------------------------------
# 校验：基础断言
# ---------------------------------------------------------------------------


def _where(tool: str, action: str) -> str:
    return f"{tool} 的 action={action}" if action else tool


class _Ctx:
    """一次校验的上下文：工具名、action、参数、schema 里声明过的键。"""

    __slots__ = ("tool", "action", "args", "known")

    def __init__(self, tool: str, args: dict) -> None:
        self.tool = tool
        self.action = str(args.get("action", "") or "")
        self.args = args
        self.known = set(TOOL_SCHEMAS[tool]["properties"])

    # --- 存在性 ---

    def has(self, key: str) -> bool:
        """参数是否**有效**存在。

        空串、纯空白串、空数组都算「没给」：模型经常把可选参数填成 ``""``
        来表示「不设置」，把它当成有效值会让必填校验和互斥校验都失效。
        """
        if key not in self.args:
            return False
        value = self.args[key]
        if isinstance(value, str):
            return value.strip() != ""
        if isinstance(value, (list, tuple, dict)):
            return len(value) > 0
        return True

    def given(self, key: str) -> bool:
        """参数是否**出现在入参里**（哪怕是空串/空数组）。

        与 :meth:`has` 的分工：必填与互斥用 ``has``（空串视为没给），
        「这个 action 不该接受某参数」的拒绝用 ``given`` —— 模型显式传了
        ``target=""`` 也是传了，静默忽略会掩盖它写错的事实。
        """
        return key in self.args and self.args[key] is not None

    def raw(self, key: str) -> Any:
        return self.args.get(key)

    def where(self) -> str:
        return _where(self.tool, self.action)

    def fail(self, message: str) -> None:
        raise BskToolError(message)

    # --- 通用检查 ---

    def require(self, *keys: str) -> None:
        """必填检查；缺一个就整体报错，一次说完。"""
        missing = [key for key in keys if not self.has(key)]
        if missing:
            self.fail(
                f"{self.where()} 缺少必填参数 "
                + "、".join(missing)
                + "；请补上后重试。"
            )

    def check_known(self) -> None:
        """拒绝 schema 里没声明的参数。

        为什么必须拦：AstrBot 的 handler 是 ``**kwargs`` 透传，
        schema 外的参数不会被框架拦下，会一路走到 service 造成难查的行为差异。
        """
        unknown = sorted(key for key in self.args if key not in self.known)
        if unknown:
            self.fail(
                f"{self.tool} 不认识参数 "
                + "、".join(unknown)
                + "；请改用 schema 里声明的参数名（参数名是 snake_case，"
                "例如 max_depth、timeout_ms），或先读一次工具说明。"
            )

    def check_consumed(self, *keys: str) -> None:
        """拒绝属于**别的 action** 的参数。

        为什么还需要这一道（``check_known`` 拦不住）：六个工具的 schema 是
        该工具**全部 action 参数的并集**（对齐 DSH 的扁平设计），所以
        ``known`` 是并集 —— ``click`` 收到 ``delta_y``、``wheel`` 收到
        ``values`` 都能通过 ``check_known``，然后被**静默丢弃**。

        这与 ``tab_id``/``timeout_ms``/``session`` 那几次缺陷是同一类：
        模型以为参数生效了，实际命令里没有它。区别是那几次是漏写回，
        这次是跨 action 的键根本不该被接受。

        Args:
            *keys: 本 action **真正会消费**的参数名。不在其中的、且模型确实
                给了值的参数，一律报错。
        """
        allowed = set(keys) | {"action"}
        extras = sorted(
            key
            for key in self.args
            if key not in allowed and self.given(key)
        )
        if extras:
            self.fail(
                f"{self.where()} 不接受参数 "
                + "、".join(extras)
                + "（它们属于同一个工具里的其他 action，传进来只会被忽略）；"
                "请去掉它们，或改用对应的 action。"
            )

    def as_str(self, key: str) -> str:
        """取字符串参数（空串归一成 ``""``）。"""
        value = self.raw(key)
        if value is None:
            return ""
        if not isinstance(value, str):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是字符串，"
                f"收到的是 {type(value).__name__}（{value!r}）；请改成字符串。"
            )
        return value

    def as_bool(self, key: str) -> bool:
        """取布尔参数。

        只认真正的布尔值。``"true"`` / ``1`` 这类模糊输入一律拒绝：静默转换会
        让模型以为自己传对了，而实际行为取决于我们猜的规则。
        """
        value = self.raw(key)
        if value is None:
            return False
        if not isinstance(value, bool):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是布尔值 true/false，"
                f"收到的是 {type(value).__name__}（{value!r}）；请不要用字符串或数字代替。"
            )
        return value

    def as_int(
        self,
        key: str,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
        positive: bool = False,
        non_negative: bool = False,
        default: int | None = None,
    ) -> int | None:
        """取整数参数并按范围校验。

        整数语义的参数在 schema 里是 ``number``（AstrBot 白名单没有 ``integer``），
        所以整数性只能在这里查。``3.0`` 放行，``3.5`` 拒绝 —— 后者几乎必然
        是模型算错了，静默取整会导致行为与模型预期不符。
        """
        value = self.raw(key)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是整数，"
                f"收到的是 {type(value).__name__}（{value!r}）；请改成数字。"
            )
        if isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                self.fail(f"{self.where()} 的参数 {key} 必须是有限数字，收到的是 {value!r}。")
            if not float(value).is_integer():
                self.fail(
                    f"{self.where()} 的参数 {key} 必须是整数，收到的是 {value!r}；"
                    "请去掉小数部分。"
                )
        number = int(value)

        if positive and number <= 0:
            self.fail(
                f"{self.where()} 的参数 {key} 必须大于 0，收到的是 {number}；请改成正整数。"
            )
        if non_negative and number < 0:
            self.fail(
                f"{self.where()} 的参数 {key} 必须大于等于 0，收到的是 {number}；"
                "请改成非负整数。"
            )
        if minimum is not None and number < minimum:
            self.fail(
                f"{self.where()} 的参数 {key} 必须在 {minimum}..{maximum} 之间，"
                f"收到的是 {number}；请改成不小于 {minimum} 的值。"
            )
        if maximum is not None and number > maximum:
            self.fail(
                f"{self.where()} 的参数 {key} 必须在 {minimum}..{maximum} 之间，"
                f"收到的是 {number}；请改成不大于 {maximum} 的值。"
            )
        return number

    def as_float(self, key: str) -> float | None:
        """取浮点参数（``image_x`` / ``image_y`` 用）。"""
        value = self.raw(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是数字，"
                f"收到的是 {type(value).__name__}（{value!r}）。"
            )
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            self.fail(f"{self.where()} 的参数 {key} 必须是有限数字，收到的是 {value!r}。")
        return number

    def as_str_list(self, key: str) -> list[str] | None:
        """取字符串数组参数。"""
        value = self.raw(key)
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是字符串数组，"
                f"收到的是 {type(value).__name__}（{value!r}）；"
                f'请写成 ["a", "b"] 这种形式。'
            )
        out: list[str] = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                self.fail(
                    f"{self.where()} 的参数 {key} 第 {index + 1} 项必须是字符串，"
                    f"收到的是 {type(item).__name__}（{item!r}）。"
                )
            out.append(item)
        return out

    def as_enum(self, key: str, allowed: tuple[str, ...], *, default: str = "") -> str:
        """取枚举参数。"""
        value = self.raw(key)
        if value is None:
            return default
        if not isinstance(value, str):
            self.fail(
                f"{self.where()} 的参数 {key} 必须是字符串，"
                f"收到的是 {type(value).__name__}（{value!r}）；"
                f"可选值：{'/'.join(allowed)}。"
            )
        text = value.strip()
        if not text:
            return default
        if text not in allowed:
            self.fail(
                f"{self.where()} 的参数 {key} 只能是 {'/'.join(allowed)} 之一，"
                f"收到的是 {text!r}；请从这些取值里挑一个。"
            )
        return text


def _check_log_controls(ctx: _Ctx) -> None:
    """console/network 共用的游标三件套校验。"""
    ctx.as_int("since", minimum=0, maximum=_MAX_SINCE)
    ctx.as_int("limit", positive=True)
    ctx.as_int("max_text_chars", positive=True)
    if ctx.has("cursor"):
        ctx.fail(
            f"{ctx.where()} 不支持 cursor（只有 observe 有续读游标）；"
            "console/network 请改用 since 游标。"
        )


def _check_tab_id(ctx: _Ctx) -> int | None:
    """校验 ``tab_id`` 并返回它。

    返回值必须由调用方放进结果 dict 里 —— DSH 把 ``tabId`` 放进全部六个工具
    的参数并集，并由 ``appendTabId`` 转发成 ``--tab-id``（只在未传时才退回活动
    标签页）。只校验不写回会让模型传了 tab_id 却打在别的标签上，属于静默错误。
    """
    return ctx.as_int("tab_id", minimum=0)


# ---------------------------------------------------------------------------
# 校验：每个工具的 per-action 规则
# ---------------------------------------------------------------------------


def _validate_expect(ctx: _Ctx) -> list[dict[str, Any]] | None:
    """校验 ``--expect`` 前置断言数组（可选）。"""
    raw = ctx.raw("expect")
    if raw is None:
        return None
    if not isinstance(raw, list):
        ctx.fail(
            f"{ctx.where()} 的 expect 必须是断言对象数组，"
            '形如 [{"target":"@e1","field":"text","equals":"保存"}]。'
        )
    if not raw:
        ctx.fail(f"{ctx.where()} 的 expect 不能是空数组；不需要断言请省略它。")
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict) or not item:
            ctx.fail(f"{ctx.where()} 的 expect 第 {idx + 1} 项必须是非空对象。")
        cleaned.append(dict(item))
    return cleaned


def _validate_session(ctx: _Ctx) -> dict:
    action = ctx.action

    if action == "start":
        if ctx.given("tab_id"):
            ctx.fail(
                f"{ctx.where()} 不接受 tab_id：start 是新建会话，"
                "会话建好后才有标签页可用。"
            )
        if ctx.given("session"):
            ctx.fail(
                f"{ctx.where()} 不接受 session：start 本来就是新建会话，"
                "要给会话定位请改用 stop。"
            )
        url = ctx.as_str("url")
        _reject_blank(ctx, "url", "要么给一个完整网址，要么整个省略它。")
        width_given = ctx.has("width")
        height_given = ctx.has("height")
        if width_given != height_given:
            ctx.fail(
                f"{ctx.where()} 的 width 与 height 必须同时给："
                f"现在只给了 {'width' if width_given else 'height'}，请补上另一个。"
            )
        width = ctx.as_int("width", positive=True) if width_given else None
        height = ctx.as_int("height", positive=True) if height_given else None
        agent_name = ctx.as_str("agent_name")
        project = ctx.as_str("project")
        controller_color = ctx.as_str("controller_color")
        _reject_blank(ctx, "agent_name", "请提供 1..80 字符的代理名称或省略 agent_name。")
        _reject_blank(ctx, "project", "请提供 1..120 字符的项目标签或省略 project。")
        _reject_blank(ctx, "controller_color", "请提供 #RRGGBB 颜色值或省略 controller_color。")
        if agent_name and len(agent_name) > 80:
            ctx.fail(f"{ctx.where()} 的 agent_name 长度不能超过 80 个字符。")
        if project and len(project) > 120:
            ctx.fail(f"{ctx.where()} 的 project 长度不能超过 120 个字符。")
        if controller_color and not _HEX_COLOR_RE.match(controller_color):
            ctx.fail(
                f"{ctx.where()} 的 controller_color 必须是 #RRGGBB 格式（例如 #2563eb），收到的是 {controller_color!r}。"
            )
        if (project or controller_color) and not agent_name:
            ctx.fail(
                f"{ctx.where()} 的 project / controller_color 必须配合 agent_name 一起传入。"
            )
        ctx.check_known()
        out: dict[str, Any] = {
            "url": url,
            "no_focus": ctx.as_bool("no_focus"),
            "browser": ctx.as_str("browser"),
            "device": ctx.as_enum("device", DEVICE_PRESETS),
        }
        if ctx.given("focus"):
            out["focus"] = ctx.as_bool("focus")
        if agent_name:
            out["agent_name"] = agent_name
        if project:
            out["project"] = project
        if controller_color:
            out["controller_color"] = controller_color.lower()
        if width is not None and height is not None:
            out["width"] = width
            out["height"] = height
        return out

    if action == "stop":
        for key in ("url", "device", "width", "height", "no_focus", "browser"):
            if ctx.given(key):
                ctx.fail(
                    f"{ctx.where()} 不接受参数 {key}：它只对 start 有意义。"
                    "要停止会话只需要 session。"
                )
        if ctx.given("tab_id"):
            ctx.fail(
                f"{ctx.where()} 不接受 tab_id：会话管理不涉及标签页，"
                "要停止会话只需要 session。"
            )
        ctx.check_known()
        return {"session": ctx.as_str("session")}

    if action in ("list", "status", "browsers"):
        ctx.check_known()
        ctx.check_consumed()
        return {}

    if action == "open":
        ctx.require("url")
        url = ctx.as_str("url")
        _reject_blank(ctx, "url", "请给一个完整网址，例如 https://example.com。")
        width_given = ctx.has("width")
        height_given = ctx.has("height")
        if width_given != height_given:
            ctx.fail(
                f"{ctx.where()} 的 width 与 height 必须同时给："
                f"现在只给了 {'width' if width_given else 'height'}，请补上另一个。"
            )
        width = ctx.as_int("width", positive=True) if width_given else None
        height = ctx.as_int("height", positive=True) if height_given else None
        wait_until = ctx.as_enum("wait_until", WAIT_UNTIL_VALUES, default="load")
        timeout_ms = ctx.as_int("timeout_ms", positive=True)
        max_tokens = ctx.as_int("max_tokens", non_negative=True)
        compact = ctx.as_bool("compact") if ctx.given("compact") else True
        find = ctx.as_str_list("find")
        start_line = ctx.as_int("start_line", positive=True)
        line_count = ctx.as_int("line_count", positive=True)
        if start_line is not None and find:
            ctx.fail(
                f"{ctx.where()} 的 start_line 与 find 互斥："
                "行窗口读取与关键词过滤不能同时使用，请二选一。"
            )
        if line_count is not None and start_line is None:
            ctx.fail(
                f"{ctx.where()} 的 line_count 必须配合 start_line 使用；"
                "请补充 start_line（1-based 起始行号），或去掉 line_count。"
            )
        save_full = ctx.as_str("save_full")
        _reject_blank(ctx, "save_full", "请提供保存文件名或省略 save_full。")
        agent_name = ctx.as_str("agent_name")
        project = ctx.as_str("project")
        controller_color = ctx.as_str("controller_color")
        _reject_blank(ctx, "agent_name", "请提供 1..80 字符的代理名称或省略 agent_name。")
        _reject_blank(ctx, "project", "请提供 1..120 字符的项目标签或省略 project。")
        _reject_blank(ctx, "controller_color", "请提供 #RRGGBB 颜色值或省略 controller_color。")
        if agent_name and len(agent_name) > 80:
            ctx.fail(f"{ctx.where()} 的 agent_name 长度不能超过 80 个字符。")
        if project and len(project) > 120:
            ctx.fail(f"{ctx.where()} 的 project 长度不能超过 120 个字符。")
        if controller_color and not _HEX_COLOR_RE.match(controller_color):
            ctx.fail(
                f"{ctx.where()} 的 controller_color 必须是 #RRGGBB 格式（例如 #2563eb），收到的是 {controller_color!r}。"
            )
        if (project or controller_color) and not agent_name:
            ctx.fail(
                f"{ctx.where()} 的 project / controller_color 必须配合 agent_name 一起传入。"
            )
        ctx.check_known()
        out = {
            "url": url,
            "wait_until": wait_until,
            "compact": compact,
        }
        if ctx.given("focus"):
            out["focus"] = ctx.as_bool("focus")
        if agent_name:
            out["agent_name"] = agent_name
        if project:
            out["project"] = project
        if controller_color:
            out["controller_color"] = controller_color.lower()
        if ctx.given("session"):
            _reject_blank(ctx, "session", "要么提供有效 session，要么省略。")
            out["session"] = ctx.as_str("session")
        if ctx.given("browser"):
            out["browser"] = ctx.as_str("browser")
        if ctx.given("incognito"):
            out["incognito"] = ctx.as_bool("incognito")
        if width is not None and height is not None:
            out["width"] = width
            out["height"] = height
        if ctx.given("wait_for"):
            out["wait_for"] = ctx.as_str("wait_for")
        if ctx.given("wait_not"):
            out["wait_not"] = ctx.as_str("wait_not")
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        if max_tokens is not None:
            out["max_tokens"] = max_tokens
        if find is not None:
            out["find"] = find
        if start_line is not None:
            out["start_line"] = start_line
        if line_count is not None:
            out["line_count"] = line_count
        if save_full:
            out["save_full"] = save_full
        return out

    if action == "sync":
        tab_id = _check_tab_id(ctx)
        compact = ctx.as_bool("compact") if ctx.given("compact") else True
        find = ctx.as_str_list("find")
        match_text = ctx.as_str_list("match_text")
        start_line = ctx.as_int("start_line", positive=True)
        line_count = ctx.as_int("line_count", positive=True)
        context_lines = ctx.as_int("context_lines", minimum=0, maximum=200)
        timeout_ms = ctx.as_int("timeout_ms", positive=True)
        max_tokens = ctx.as_int("max_tokens", non_negative=True)
        policy = ctx.as_enum("policy", SYNC_POLICY_VALUES) if ctx.given("policy") else ""
        save_full = ctx.as_str("save_full")
        _reject_blank(ctx, "save_full", "请提供保存文件名或省略 save_full。")
        if start_line is not None and find:
            ctx.fail(
                f"{ctx.where()} 的 start_line 与 find 互斥："
                "bsk sync 不能同时按行号窗口与关键词过滤，请二选一。"
            )
        if start_line is not None and match_text:
            ctx.fail(
                f"{ctx.where()} 的 start_line 与 match_text 互斥："
                "行窗口模式不能与 match_text 折叠窗口同时使用，请二选一。"
            )
        if find and match_text:
            ctx.fail(
                f"{ctx.where()} 的 find 与 match_text 互斥："
                "find 只返回匹配行，match_text 保留整页并折叠编号按钮，请按需二选一。"
            )
        if line_count is not None and start_line is None:
            ctx.fail(
                f"{ctx.where()} 的 line_count 必须配合 start_line 使用；"
                "请补充 start_line（例如 start_line=1），或去掉 line_count。"
            )
        ctx.check_known()
        out = {"compact": compact, "tab_id": tab_id}
        if ctx.given("session"):
            _reject_blank(ctx, "session", "要么提供有效 session，要么省略。")
            out["session"] = ctx.as_str("session")
        if find is not None:
            out["find"] = find
        if match_text is not None:
            out["match_text"] = match_text
        if start_line is not None:
            out["start_line"] = start_line
        if line_count is not None:
            out["line_count"] = line_count
        if context_lines is not None:
            out["context_lines"] = context_lines
        if save_full:
            out["save_full"] = save_full
        if ctx.given("wait_for"):
            out["wait_for"] = ctx.as_str("wait_for")
        if ctx.given("wait_not"):
            out["wait_not"] = ctx.as_str("wait_not")
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        if max_tokens is not None:
            out["max_tokens"] = max_tokens
        if policy:
            out["policy"] = policy
        return out

    if action == "wait":
        tab_id = _check_tab_id(ctx)
        timeout_ms = ctx.as_int("timeout_ms", minimum=100, maximum=25000)
        ctx.check_known()
        out = {"tab_id": tab_id}
        if ctx.given("session"):
            _reject_blank(ctx, "session", "要么提供有效 session，要么省略。")
            out["session"] = ctx.as_str("session")
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return out

    if action == "diagnostics":
        filename = ctx.as_str("filename")
        _reject_blank(ctx, "filename", "要么提供合法的诊断包文件名（如 diag.zip），要么省略自动命名。")
        ctx.check_known()
        out = {}
        if filename:
            out["filename"] = filename
        return out

    if action == "browser_enhance":
        timeout_sec = ctx.as_int("timeout_sec", minimum=1, maximum=180)
        ctx.check_known()
        out = {}
        if ctx.given("browser"):
            out["browser"] = ctx.as_str("browser")
        if ctx.given("wait"):
            out["wait"] = ctx.as_bool("wait")
        if timeout_sec is not None:
            out["timeout_sec"] = timeout_sec
        if ctx.given("capability"):
            out["capability"] = ctx.as_str("capability")
        if ctx.given("reason"):
            out["reason"] = ctx.as_str("reason")
        if ctx.given("session"):
            out["session"] = ctx.as_str("session")
        return out

    if action == "browser_enhance_status":
        ctx.check_known()
        out = {}
        if ctx.given("browser"):
            out["browser"] = ctx.as_str("browser")
        return out

    # browser_restore_normal
    ctx.check_known()
    out = {}
    if ctx.given("browser"):
        out["browser"] = ctx.as_str("browser")
    if ctx.given("reason"):
        out["reason"] = ctx.as_str("reason")
    return out


def _validate_page(ctx: _Ctx) -> dict:
    action = ctx.action

    if action == "wait_ms":
        ctx.require("duration_ms")
        duration_ms = ctx.as_int("duration_ms", minimum=1, maximum=60000)
        ctx.check_known()
        return {"duration_ms": duration_ms}

    if action == "wait_for_element":
        ctx.require("target")
        target = ctx.as_str("target")
        _reject_blank(ctx, "target", "请给一个元素引用（如 @e3）或 CSS 选择器。")
        state = ctx.as_enum("state", WAIT_ELEMENT_STATES, default="visible")
        timeout_ms = ctx.as_int("timeout_ms", positive=True)
        poll_ms = ctx.as_int("poll_ms", minimum=16, maximum=2000)
        tab_id = _check_tab_id(ctx)
        ctx.check_known()
        out: dict[str, Any] = {"target": target, "state": state, "tab_id": tab_id}
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        if poll_ms is not None:
            out["poll_ms"] = poll_ms
        return out

    tab_id = _check_tab_id(ctx)
    wait_until = ctx.as_enum("wait_until", WAIT_UNTIL_VALUES, default="load")
    timeout_ms = ctx.as_int("timeout_ms", positive=True)

    if action == "navigate":
        ctx.require("url")
        url = ctx.as_str("url")
        _reject_blank(ctx, "url", "请给一个完整网址，例如 https://example.com。")
        if ctx.given("hard"):
            ctx.fail(f"{ctx.where()} 不接受 hard：它只对 reload 有意义。")
        ctx.check_known()
        return {
            "url": url,
            "wait_until": wait_until,
            "timeout_ms": timeout_ms,
            "tab_id": tab_id,
            "hard": False,
        }

    if ctx.given("url"):
        ctx.fail(
            f"{ctx.where()} 不接受 url：它只对 navigate 有意义"
            f"（back/forward 由浏览器历史决定，reload 用当前地址）。"
        )

    if action == "reload":
        ctx.check_known()
        return {
            "wait_until": wait_until,
            "timeout_ms": timeout_ms,
            "hard": ctx.as_bool("hard"),
            "tab_id": tab_id,
        }

    if ctx.given("hard"):
        ctx.fail(f"{ctx.where()} 不接受 hard：它只对 reload 有意义。")
    ctx.check_known()
    return {
        "wait_until": wait_until,
        "timeout_ms": timeout_ms,
        "tab_id": tab_id,
    }


def _validate_inspect(ctx: _Ctx) -> dict:
    action = ctx.action
    tab_id = _check_tab_id(ctx)

    # ``debug`` 已拆成独立的 ``bsk_debug`` 工具，而它默认**不注册**（由
    # ``bsk_load_tools`` 按需加载）。模型如果还按旧习惯往这里传 ``debug_action``，
    # 必须把两步都告诉它 —— 只说"改用 bsk_debug"，它会去工具列表里找一个
    # 根本不存在的名字，然后卡住。
    if ctx.given("debug_action"):
        ctx.fail(
            f"{ctx.where()} 不接受 debug_action：调试已拆成独立的 bsk_debug 工具，"
            "请直接调用 bsk_debug（action 设为原来的 debug_action 取值；"
            '延迟工具模式下可先用 astrbot_tool_search 或 bsk_load_tools(action="debug") 查看说明）。'
        )

    if action in ("observe", "snapshot"):
        if ctx.given("ref"):
            ctx.fail(
                f"{ctx.where()} 不接受 ref：树状快照不需要限定范围，"
                "要按元素取内容请用 html。"
            )
        max_depth = ctx.as_int("max_depth")
        max_tokens = ctx.as_int("max_tokens")
        if action == "snapshot" and ctx.given("probe_hover"):
            ctx.fail(
                f"{ctx.where()} 不接受 probe_hover：它只对 observe 有意义。"
            )
        ctx.check_known()
        out: dict[str, Any] = {"tab_id": tab_id}
        if ctx.has("cursor"):
            if action == "snapshot":
                ctx.fail(
                    f"{ctx.where()} 不接受 cursor：snapshot 是静态快照，没有续读游标；"
                    "需要翻页请用 observe。"
                )
            out["cursor"] = ctx.as_str("cursor")
        if max_depth is not None:
            out["max_depth"] = max_depth
        if max_tokens is not None:
            out["max_tokens"] = max_tokens
        if action == "observe" and ctx.given("probe_hover"):
            out["probe_hover"] = ctx.as_bool("probe_hover")
        return out

    if action == "html":
        for key in ("cursor", "max_depth", "max_tokens"):
            if ctx.given(key):
                ctx.fail(
                    f"{ctx.where()} 不接受 {key}：它只对 observe/snapshot 有意义。"
                )
        ref = ctx.as_str("ref")
        _reject_blank(ctx, "ref", "要么给 @e3 这样的快照引用，要么省略它。")
        if ctx.given("ref"):
            if not _REF_RE.match(ref.strip()):
                ctx.fail(
                    f"{ctx.where()} 的 ref 必须形如 @e3 或 e3（来自最近一次 observe/snapshot），"
                    f"收到的是 {ref!r}；CSS 选择器不支持。"
                )
            ref = ref.strip()
        max_bytes = ctx.as_int("max_bytes", positive=True)
        ctx.check_known()
        out = {"ref": ref, "tab_id": tab_id}
        if max_bytes is not None:
            out["max_bytes"] = max_bytes
        return out

    if action == "screenshot":
        for key in ("cursor", "max_depth", "max_tokens", "max_bytes"):
            if ctx.given(key):
                ctx.fail(f"{ctx.where()} 不接受 {key}：它不属于 screenshot。")
        ref = ctx.as_str("ref").strip()
        _reject_blank(ctx, "ref", "要么给 @e3 这样的快照引用，要么整个省略它（截整页或视口）。")
        full_page = ctx.as_bool("full_page")
        send_to_user = ctx.as_bool("send_to_user")
        scope = ctx.as_enum("scope", SCREENSHOT_SCOPE_VALUES) if ctx.given("scope") else ""
        if ref and full_page:
            ctx.fail(
                f"{ctx.where()} 的 ref 与 full_page 不能同时使用："
                "ref 用于裁剪单个元素或 Canvas，full_page 用于整页长截图。"
            )
        if scope and not full_page:
            ctx.fail(f"{ctx.where()} 的 scope 仅在 full_page=true 时可用。")
        ctx.check_known()
        out = {
            "ref": ref,
            "tab_id": tab_id,
        }
        if ctx.given("full_page"):
            out["full_page"] = full_page
        if ctx.given("send_to_user"):
            out["send_to_user"] = send_to_user
        if ctx.given("return_image_to_llm"):
            out["return_image_to_llm"] = ctx.as_bool("return_image_to_llm")
        if scope:
            out["scope"] = scope
        return out

    if action == "read":
        selector = ctx.as_str("selector").strip()
        ref = ctx.as_str("ref").strip()
        if not selector and not ref:
            ctx.fail(
                f"{ctx.where()} 必须提供 selector 或 ref 之一来定位要读取的 DOM 节点。"
            )
        if selector and ref:
            ctx.fail(f"{ctx.where()} 的 selector 与 ref 互斥，请只传其中一个。")
        raw_fields = ctx.raw("read_fields")
        if raw_fields is not None:
            if not isinstance(raw_fields, list) or not raw_fields or any(
                not isinstance(item, dict) for item in raw_fields
            ):
                ctx.fail(
                    f"{ctx.where()} 的 read_fields 必须是非空对象数组，"
                    '形如 [{"key":"text","read":"text"}]。'
                )
        max_nodes = ctx.as_int("max_nodes", positive=True)
        max_bytes = ctx.as_int("max_bytes", positive=True)
        timeout_ms = ctx.as_int("timeout_ms", positive=True)
        ctx.check_known()
        out = {"tab_id": tab_id}
        if selector:
            out["selector"] = selector
        if ref:
            out["ref"] = ref
        if raw_fields is not None:
            out["read_fields"] = raw_fields
        if max_nodes is not None:
            out["max_nodes"] = max_nodes
        if max_bytes is not None:
            out["max_bytes"] = max_bytes
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        if ctx.given("full"):
            out["full"] = ctx.as_bool("full")
        return out

    if action == "extract":
        ctx.require("extract_action")
        extract_action = ctx.as_enum("extract_action", EXTRACT_ACTION_VALUES)
        selector = ctx.as_str("selector").strip()
        target = ctx.as_str("target").strip()
        ref = ctx.as_str("ref").strip()
        item_selector = ctx.as_str("item_selector").strip()
        raw_fields = ctx.raw("read_fields")
        if raw_fields is not None:
            if not isinstance(raw_fields, list) or not raw_fields or any(
                not isinstance(item, dict) for item in raw_fields
            ):
                ctx.fail(f"{ctx.where()} 的 read_fields 必须是非空对象数组。")
        max_rows = ctx.as_int("max_rows", positive=True)
        max_columns = ctx.as_int("max_columns", positive=True)
        max_bytes = ctx.as_int("max_bytes", positive=True)
        timeout_ms = ctx.as_int("timeout_ms", positive=True)
        output_format = (
            ctx.as_enum("output_format", EXTRACT_FORMAT_VALUES)
            if ctx.given("output_format")
            else ""
        )
        filename = ctx.as_str("filename")
        _reject_blank(ctx, "filename", "要么提供合法的 CSV 文件名，要么省略由插件自动命名。")
        ctx.check_known()
        out = {"extract_action": extract_action, "tab_id": tab_id}
        if selector:
            out["selector"] = selector
        if target:
            out["target"] = target
        if ref:
            out["ref"] = ref
        if item_selector:
            out["item_selector"] = item_selector
        if raw_fields is not None:
            out["read_fields"] = raw_fields
        if max_rows is not None:
            out["max_rows"] = max_rows
        if max_columns is not None:
            out["max_columns"] = max_columns
        if max_bytes is not None:
            out["max_bytes"] = max_bytes
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        if output_format:
            out["output_format"] = output_format
        if ctx.given("csv_safe"):
            out["csv_safe"] = ctx.as_bool("csv_safe")
        if ctx.given("overwrite"):
            out["overwrite"] = ctx.as_bool("overwrite")
        if filename:
            out["filename"] = filename
        if ctx.given("full"):
            out["full"] = ctx.as_bool("full")
        return out

    if action == "view":
        ctx.require("file")
        file_ref = ctx.as_str("file")
        _reject_blank(ctx, "file", "请提供由 sync/open/plan 的 save_full 保存的观察文件名。")
        start_line = ctx.as_int("start_line", positive=True)
        line_count = ctx.as_int("line_count", positive=True)
        find = ctx.as_str("find")
        ctx.check_known()
        out = {"file": file_ref}
        if start_line is not None:
            out["start_line"] = start_line
        if line_count is not None:
            out["line_count"] = line_count
        if find:
            out["find"] = find
        return out

    if action == "console":
        for key in ("ref", "max_chars", "max_depth", "max_tokens", "offset", "budget",
                    "pointer", "run_id", "id", "rule", "replay", "slow_ms", "window_ms",
                    "part", "state", "kind", "fields", "wait_ms", "command_id", "output",
                    "name", "method", "resource_type", "status", "url", "failed",
                    "include_controlled"):
            if ctx.given(key):
                ctx.fail(
                    f"{ctx.where()} 不接受 {key}：它属于 bsk_debug / network 或 observe/snapshot，"
                    "console 支持 since / limit / max_text_chars / include_stack / level / include_browser。"
                )
        _check_log_controls(ctx)
        _check_tab_id(ctx)
        level = ctx.as_str("level")
        _reject_blank(ctx, "level", "请提供日志级别（如 error / warning / log）或省略 level。")
        ctx.check_known()
        out = {
            "since": ctx.as_int("since", minimum=0, maximum=_MAX_SINCE, default=0),
            "limit": ctx.as_int("limit", positive=True),
            "max_text_chars": ctx.as_int("max_text_chars", positive=True),
            "include_stack": ctx.as_bool("include_stack"),
            "tab_id": tab_id,
        }
        if level:
            out["level"] = level
        if ctx.given("include_browser"):
            out["include_browser"] = ctx.as_bool("include_browser")
        return out

    if action == "network":
        for key in ("ref", "max_chars", "max_depth", "max_tokens", "offset", "budget",
                    "pointer", "run_id", "id", "rule", "replay", "slow_ms", "window_ms",
                    "part", "state", "kind", "fields", "wait_ms", "command_id", "output",
                    "name", "method", "resource_type", "status", "level", "include_browser",
                    "include_controlled", "include_stack"):
            if ctx.given(key):
                ctx.fail(
                    f"{ctx.where()} 不接受 {key}：它属于 bsk_debug 或 console，"
                    "network 支持 since / limit / max_text_chars / failed / url。"
                )
        _check_log_controls(ctx)
        _check_tab_id(ctx)
        url_filter = ctx.as_str("url")
        _reject_blank(ctx, "url", "请提供非空 URL 子串过滤条件或省略 url。")
        ctx.check_known()
        out = {
            "since": ctx.as_int("since", minimum=0, maximum=_MAX_SINCE, default=0),
            "limit": ctx.as_int("limit", positive=True),
            "max_text_chars": ctx.as_int("max_text_chars", positive=True),
            "tab_id": tab_id,
        }
        if ctx.given("failed"):
            out["failed"] = ctx.as_bool("failed")
        if url_filter:
            out["url"] = url_filter
        return out

    # 走不到这里：action 必须是 TOOL_ACTIONS["bsk_inspect"] 里的六个之一，
    # 而上面五个分支已经覆盖全部（debug 已拆成独立的 bsk_debug 工具）。
    # 用 raise 而不是 ctx.fail：这一行同时是"函数不会返回 None"的类型保证。
    raise BskToolError(
        f"{ctx.where()} 不是 bsk_inspect 支持的操作；"
        "可选值：" + " / ".join(TOOL_ACTIONS["bsk_inspect"]) + "。"
    )


def _validate_debug(ctx: _Ctx) -> dict:
    """``bsk_debug`` 的 24 个 action 的规则，逐条对照 DSH。

    为什么整条 debug 规则链原封不动地留在这里、只是换了个入口：这些条件规则
    （id 必填、pointer↔part、slow_ms 仅 aggregate、since 禁用于分析类、
    rule_add↔rule、<=81920 字符……）是过去几轮实测逐条钉下来的，拆工具时
    放松任何一条都等于把已修好的缺陷放回去。

    子动作只有一个入口：工具级的 ``action``（schema 的 enum 就是那 24 个，
    ``validate`` 已经确认它是合法取值之一，所以这里不需要再查一遍）。
    """
    tab_id = _check_tab_id(ctx)
    debug_action = ctx.action

    # --- 范围（先查范围，再查条件规则：范围错时先说范围）---
    values: dict[str, int | None] = {}
    for key, (low, high) in _DEBUG_RANGES.items():
        values[key] = ctx.as_int(key, minimum=low, maximum=high)

    # --- 条件规则 ---
    # 下面每条的前半段都是 ``ctx.where()``（形如 "bsk_debug 的 action=replay"），
    # 所以正文里只说参数名的约束，不再重复一遍 action=xxx，避免报错读起来像绕口令。
    if debug_action in ID_REQUIRED_DEBUG_ACTIONS and not ctx.has("id"):
        ctx.fail(
            f"{ctx.where()} 必须带 id；"
            "request/operation/rule 的 ID 来自对应的列表类 action，"
            "pin/unpin 与 replay 也需要它来定位对象。"
        )
    if ctx.has("id"):
        ctx.as_str("id")

    if ctx.has("pointer"):
        ctx.as_str("pointer")
        part = ctx.as_enum("part", DEBUG_PART_VALUES)
        if part not in ("request", "response"):
            ctx.fail(
                f"{ctx.where()} 用了 pointer，就必须把 part 设成 request 或 response"
                "（pointer 只在完整请求/响应体里有意义），"
                f"当前 part 是 {part or '未设置'}。"
            )

    if ctx.has("slow_ms") and debug_action != "aggregate":
        ctx.fail(
            f"{ctx.where()} 的 slow_ms 只能用于 action=aggregate，"
            f"当前是 {debug_action}；慢请求阈值只在聚合分析里有意义。"
        )
    if ctx.has("window_ms") and debug_action != "duplicates":
        ctx.fail(
            f"{ctx.where()} 的 window_ms 只能用于 action=duplicates，"
            f"当前是 {debug_action}。"
        )
    if ctx.has("include_controlled") and debug_action not in CONTROLLED_ONLY_DEBUG_ACTIONS:
        ctx.fail(
            f"{ctx.where()} 的 include_controlled 只能用于 action=aggregate 或 "
            f"duplicates，当前是 {debug_action}。"
        )
    if ctx.has("since") and debug_action in NO_SINCE_DEBUG_ACTIONS:
        ctx.fail(
            f"{ctx.where()} 不接受 since，"
            "它用 offset 翻页；请把 since 换成 offset。"
        )

    has_rule = ctx.has("rule")
    has_replay = ctx.has("replay")
    if (debug_action == "rule_add") != has_rule:
        ctx.fail(
            f"{ctx.where()} 的 rule 与 rule_add 必须成对出现："
            "action=rule_add 必须带 rule（规则 JSON），其他 action 不要带 rule。"
        )
    if (debug_action == "replay") != has_replay:
        ctx.fail(
            f"{ctx.where()} 的 replay 与 replay 动作必须成对出现："
            "action=replay 必须带 replay（请求 JSON），其他 action 不要带 replay。"
        )

    for key, label in (("rule", "rule_add 的规则"), ("replay", "replay 的请求")):
        if not ctx.has(key):
            continue
        text = ctx.as_str(key)
        if len(text) > 81920:
            ctx.fail(
                f"{ctx.where()} 的 {key} 太长了（{len(text)} 字符），上限是 81920 字符；"
                f"请拆成多次调用，或改用 export 导出后再处理。"
            )
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            ctx.fail(
                f"{ctx.where()} 的 {key} 不是合法 JSON（{exc}）；"
                f"请给一个 JSON 字符串，例如 {label} 的合法对象。"
            )
        if not isinstance(parsed, dict):
            ctx.fail(
                f"{ctx.where()} 的 {key} 必须是 JSON 对象（以 {{ 开头），"
                f"收到的是 {type(parsed).__name__}。"
            )

    ctx.check_known()

    out: dict[str, Any] = {"tab_id": tab_id}
    for key, value in values.items():
        if value is not None:
            out[key] = value
    for key in (
        "id",
        "rule",
        "replay",
        "url",
        "method",
        "resource_type",
        "fields",
        "command_id",
        "output",
        "run_id",
        "name",
        "pointer",
    ):
        text = ctx.as_str(key)
        if text:
            out[key] = text
    # 枚举字段必须走 as_enum —— 直接 as_str 会让非法取值静默通过，
    # 一路传进 argv 变成 bsk 的 clap 报错（对模型毫无指导价值）。
    for key, allowed in (
        ("part", DEBUG_PART_VALUES),
        ("state", DEBUG_STATE_VALUES),
        ("kind", DEBUG_KIND_VALUES),
    ):
        if ctx.has(key):
            out[key] = ctx.as_enum(key, allowed)
    out["include_controlled"] = ctx.as_bool("include_controlled")
    return out


def _validate_plan(ctx: _Ctx) -> dict:
    """``bsk_plan`` 的 run（多步批处理）与 step（单步同步）校验。"""
    action = ctx.action
    tab_id = _check_tab_id(ctx)
    until_visible = ctx.as_str("until_visible")
    wait_timeout_ms = ctx.as_int("wait_timeout_ms", minimum=1, maximum=25000)
    max_tokens = ctx.as_int("max_tokens", non_negative=True)
    compact = ctx.as_bool("compact") if ctx.given("compact") else True
    save_full = ctx.as_str("save_full")
    _reject_blank(ctx, "save_full", "请提供保存文件名或省略 save_full。")

    if action == "run":
        if ctx.given("expect"):
            ctx.fail(
                f"{ctx.where()} 不支持顶层 expect（bsk plan CLI 会拒绝计划级 --expect）："
                '请把 expect 条件放进 steps 数组中需要保护的具体步骤对象内，例如 '
                '{"action":"click","ref":"@e2","expect":[{"target":"@e2","field":"text","equals":"提交"}]}；'
                '若只需执行单步并附带顶层断言，请改用 bsk_plan(action="step")。'
            )
        raw_steps = ctx.raw("steps")
        if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= 20):
            ctx.fail(
                f"{ctx.where()} 的 steps 必须是包含 1 到 20 个步骤对象的数组，"
                '例如 [{"action":"fill","ref":"@e1","value":"关键字"},{"action":"click","ref":"@e2"}]。'
            )
        cleaned_steps: list[dict[str, Any]] = []
        for idx, step_item in enumerate(raw_steps):
            if not isinstance(step_item, dict) or not str(step_item.get("action") or "").strip():
                ctx.fail(
                    f"{ctx.where()} 的 steps 第 {idx + 1} 项必须是包含 action 字段的对象。"
                )
            cleaned_steps.append(dict(step_item))
        match_text = ctx.as_str_list("match_text")
        context_lines = ctx.as_int("context_lines", minimum=0, maximum=200)
        ctx.check_known()
        out: dict[str, Any] = {
            "steps": cleaned_steps,
            "compact": compact,
            "tab_id": tab_id,
        }
        if until_visible:
            out["until_visible"] = until_visible
        if wait_timeout_ms is not None:
            out["wait_timeout_ms"] = wait_timeout_ms
        if max_tokens is not None:
            out["max_tokens"] = max_tokens
        if save_full:
            out["save_full"] = save_full
        if match_text is not None:
            out["match_text"] = match_text
        if context_lines is not None:
            out["context_lines"] = context_lines
        return out

    # step
    expect = _validate_expect(ctx)
    ctx.require("step_action", "params")
    raw_step_action = ctx.as_str("step_action").strip().lower().replace("_", "-")
    if raw_step_action == "wait-for-element":
        ctx.fail(
            f"{ctx.where()} 的 step_action 不支持 wait-for-element（bsk step 仅支持 "
            + "/".join(STEP_ACTIONS)
            + '）：等待元素请改用 bsk_page(action="wait_for_element")，'
            '或放进 bsk_plan(action="run") 的 steps 数组中执行。'
        )
    step_action = ctx.as_enum("step_action", STEP_ACTIONS)
    params = ctx.raw("params")
    if not isinstance(params, dict):
        ctx.fail(f"{ctx.where()} 的 params 必须是 JSON 对象。")
    policy = ctx.as_enum("policy", SYNC_POLICY_VALUES) if ctx.given("policy") else ""
    ctx.check_known()
    out = {
        "step_action": step_action,
        "params": dict(params),
        "compact": compact,
        "tab_id": tab_id,
    }
    if until_visible:
        out["until_visible"] = until_visible
    if wait_timeout_ms is not None:
        out["wait_timeout_ms"] = wait_timeout_ms
    if max_tokens is not None:
        out["max_tokens"] = max_tokens
    if save_full:
        out["save_full"] = save_full
    if expect is not None:
        out["expect"] = expect
    if policy:
        out["policy"] = policy
    return out


def _validate_ledger(ctx: _Ctx) -> dict:
    """``bsk_ledger`` 的 status / resolve 校验。"""
    action = ctx.action
    tab_id = _check_tab_id(ctx)
    operation_id = ctx.as_str("operation_id")
    if action == "status" and (ctx.given("tab_id") or ctx.given("operation_id")):
        ctx.fail(f"{ctx.where()} 不接受 tab_id 或 operation_id：它们仅用于 action=resolve。")
    ctx.check_known()
    out: dict[str, Any] = {}
    if tab_id is not None:
        out["tab_id"] = tab_id
    if operation_id:
        out["operation_id"] = operation_id
    return out


def _validate_load_tools(ctx: _Ctx) -> dict:
    """``bsk_load_tools`` 的校验：只有 ``action``（=要加载的能力组）。

    它没有别的参数 —— 加载哪一组由 ``action`` 表达，而 ``action`` 是否在
    :data:`LOAD_TOOL_GROUPS` 里、是不是 ``__model__`` 这类保留名，都已经由
    :func:`validate` 的统一入口查过（它按 :data:`TOOL_ACTIONS` 比对取值），
    所以这里只剩一件事：拒绝 schema 之外的多余参数。

    为什么值得给它一个校验器（而不是在 handler 里裸奔）：``**kwargs`` 透传
    意味着 schema 外的参数不会被框架拦下，模型写 ``group="debug"`` 这类
    猜测出来的参数名时，只有这一层能明确告诉它"参数名不对"。
    """
    ctx.check_known()
    return {}


def _validate_interact(ctx: _Ctx) -> dict:
    action = ctx.action
    tab_id = _check_tab_id(ctx)
    out: dict[str, Any] = {"tab_id": tab_id}

    modifiers = ctx.as_str_list("modifiers")
    if modifiers is not None:
        bad = [m for m in modifiers if m not in MODIFIER_VALUES]
        if bad:
            ctx.fail(
                f"{ctx.where()} 的 modifiers 只能包含 {'/'.join(MODIFIER_VALUES)}，"
                f"收到的是 {bad}；请去掉不支持的键名。"
            )
    timeout_ms = ctx.as_int("timeout_ms", positive=True)
    expect = _validate_expect(ctx)

    # sync_after / until_visible 一次操作合并同步（对齐官方 bsk mcp）
    sync_after = ctx.as_bool("sync_after") if ctx.given("sync_after") else False
    until_visible = ctx.as_str("until_visible")
    _reject_blank(ctx, "until_visible", "请提供要等待可见的 CSS 选择器，或省略 until_visible。")
    wait_timeout_ms = ctx.as_int("wait_timeout_ms", minimum=1, maximum=25000)
    policy = ctx.as_enum("policy", SYNC_POLICY_VALUES) if ctx.given("policy") else ""
    max_tokens = ctx.as_int("max_tokens", non_negative=True)
    compact_given = ctx.given("compact")
    compact = ctx.as_bool("compact") if compact_given else True
    save_full = ctx.as_str("save_full")
    _reject_blank(ctx, "save_full", "请提供保存文件名或省略 save_full。")

    stepped = sync_after or bool(until_visible)
    if stepped and action in _SYNC_AFTER_UNSUPPORTED_INTERACT:
        ctx.fail(
            f"{ctx.where()} 不支持 sync_after / until_visible"
            "（focus / blur / upload / download 不能合并走 bsk step，请先执行该动作再调用 bsk_session(action=\"sync\")）。"
        )
    if not stepped and (
        wait_timeout_ms is not None
        or bool(policy)
        or max_tokens is not None
        or compact_given
        or bool(save_full)
    ):
        ctx.fail(
            f"{ctx.where()} 的 wait_timeout_ms / policy / max_tokens / compact / save_full "
            "仅在启用 sync_after=true 或传入 until_visible 时有效。"
        )

    def _attach_sync_opts(target_out: dict[str, Any]) -> dict[str, Any]:
        if ctx.given("sync_after"):
            target_out["sync_after"] = sync_after
        if until_visible:
            target_out["until_visible"] = until_visible
        if wait_timeout_ms is not None:
            target_out["wait_timeout_ms"] = wait_timeout_ms
        if policy:
            target_out["policy"] = policy
        if max_tokens is not None:
            target_out["max_tokens"] = max_tokens
        if compact_given:
            target_out["compact"] = compact
        if save_full:
            target_out["save_full"] = save_full
        return target_out

    if action == "click":
        ctx.require("target")
        target = ctx.as_str("target")
        if not target.strip():
            ctx.fail(
                f"{ctx.where()} 的 target 不能是空白字符串；"
                "请给 @e3 这样的快照引用，或一个 CSS 选择器。"
            )
        button = ctx.as_enum("button", CLICK_BUTTON_VALUES, default="left")
        click_count = ctx.as_int("click_count", positive=True)
        capture_id = ctx.as_str("capture_id").strip()
        image_x = ctx.as_float("image_x")
        image_y = ctx.as_float("image_y")
        canvas_args = (bool(capture_id), image_x is not None, image_y is not None)
        if any(canvas_args):
            if not all(canvas_args):
                ctx.fail(
                    f"{ctx.where()} 走 Canvas 截图点击时必须同时给 capture_id、image_x、"
                    "image_y 三个参数；请补齐后再试。"
                )
            if click_count is not None and click_count not in (1, 2):
                ctx.fail(
                    f"{ctx.where()} 在 Canvas 截图上点击时 click_count 只能是 1 或 2，"
                    f"收到的是 {click_count}。"
                )
        ctx.check_known()
        out.update({"target": target, "button": button, "capture_id": capture_id})
        if modifiers:
            out["modifiers"] = modifiers
        if click_count is not None:
            out["click_count"] = click_count
        if image_x is not None and image_y is not None:
            out["image_x"] = image_x
            out["image_y"] = image_y
        if ctx.given("no_popup_tracking"):
            out["no_popup_tracking"] = ctx.as_bool("no_popup_tracking")
        if ctx.given("trusted"):
            out["trusted"] = ctx.as_bool("trusted")
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "hover":
        ctx.require("target")
        target = ctx.as_str("target")
        if not target.strip():
            ctx.fail(f"{ctx.where()} 的 target 不能是空白字符串。")
        settle_ms = ctx.as_int("settle_ms", positive=True)
        ctx.check_known()
        out.update({"target": target})
        if modifiers:
            out["modifiers"] = modifiers
        if settle_ms is not None:
            out["settle_ms"] = settle_ms
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "wheel":
        if "target" in ctx.args:
            target = ctx.as_str("target").strip()
            if not target:
                ctx.fail(
                    f"{ctx.where()} 的 target 不能是空白字符串；不指定落点就整个省略它。"
                )
            out["target"] = target
        delta_x = ctx.as_float("delta_x")
        delta_y = ctx.as_float("delta_y")
        if (delta_x or 0.0) == 0.0 and (delta_y or 0.0) == 0.0:
            ctx.fail(
                f"{ctx.where()} 要求 delta_x 与 delta_y 至少有一个非零，"
                "否则等于什么都没滚；请给一个非零的滚动量。"
            )
        ctx.check_known()
        # delta 用整数渲染：CLI 报告里的默认值是整数 `0`，而 as_float 会得到
        # float，str() 之后变成 "0.0"/"100.0"。服务层再 str() 一次就会把
        # 浮点形态发进 argv —— 没必要冒这个险，滚动量本来就没有小数语义。
        out.update(
            {
                "delta_x": int(delta_x or 0),
                "delta_y": int(delta_y or 0),
            }
        )
        if modifiers:
            out["modifiers"] = modifiers
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    # action 已在 validate() 里归一到 TOOL_ACTIONS 的写法（连字符版），
    # 这里必须用 "scroll-to"，写 "scroll_to" 会永远匹配不上并掉到 press 分支。
    if action in ("scroll-to", "focus", "blur"):
        ctx.require("target")
        target = ctx.as_str("target")
        if not target.strip():
            ctx.fail(f"{ctx.where()} 的 target 不能是空白字符串。")
        ctx.check_known()
        out.update({"target": target})
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "fill":
        ctx.require("target")
        target = ctx.as_str("target")
        if not target.strip():
            ctx.fail(f"{ctx.where()} 的 target 不能是空白字符串。")
        # value 可以是空串（清空输入框是合法意图），但不能缺席。
        if "value" not in ctx.args or ctx.raw("value") is None:
            ctx.fail(
                f"{ctx.where()} 缺少必填参数 value；"
                '请补上要输入的文本（想看齐输入框就传空字符串 ""）。'
            )
        ctx.check_known()
        out.update(
            {
                "target": target,
                "value": ctx.as_str("value"),
                "no_clear": ctx.as_bool("no_clear"),
                "tab_id": tab_id,
            }
        )
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "select":
        ctx.require("target", "values")
        target = ctx.as_str("target")
        if not target.strip():
            ctx.fail(f"{ctx.where()} 的 target 不能是空白字符串。")
        values = ctx.as_str_list("values") or []
        if not values:
            ctx.fail(
                f"{ctx.where()} 的 values 至少要有一项；"
                '请写成 ["选项值"] 这样，否则等于没有选择任何选项。'
            )
        if any(not item.strip() for item in values):
            ctx.fail(f"{ctx.where()} 的 values 里不能有空字符串项。")
        ctx.check_known()
        out.update({"target": target, "values": values})
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "drag":
        ctx.require("target")
        target = ctx.as_str("target")
        _reject_blank(ctx, "target", "请给起点元素的快照引用或 CSS 选择器。")
        to = ctx.as_str("to").strip()
        dx = ctx.as_float("dx")
        dy = ctx.as_float("dy")
        has_offset = dx is not None or dy is not None
        if to and has_offset:
            ctx.fail(f"{ctx.where()} 的 to 与 dx/dy 互斥，请二选一。")
        if not to and not has_offset:
            ctx.fail(f"{ctx.where()} 必须指定目标元素 to，或相对偏移 dx/dy。")
        mode = ctx.as_enum("mode", DRAG_MODE_VALUES) if ctx.given("mode") else ""
        button = ctx.as_enum("button", CLICK_BUTTON_VALUES) if ctx.given("button") else ""
        hold_ms = ctx.as_int("hold_ms", non_negative=True)
        duration_ms = ctx.as_int("duration_ms", positive=True)
        from_ox = ctx.as_float("from_offset_x")
        from_oy = ctx.as_float("from_offset_y")
        to_ox = ctx.as_float("to_offset_x")
        to_oy = ctx.as_float("to_offset_y")
        ctx.check_known()
        out.update({"target": target})
        if to:
            out["to"] = to
        if dx is not None:
            out["dx"] = int(dx)
        if dy is not None:
            out["dy"] = int(dy)
        if mode:
            out["mode"] = mode
        if button:
            out["button"] = button
        if modifiers:
            out["modifiers"] = modifiers
        if hold_ms is not None:
            out["hold_ms"] = hold_ms
        if duration_ms is not None:
            out["duration_ms"] = duration_ms
        if from_ox is not None:
            out["from_offset_x"] = int(from_ox)
        if from_oy is not None:
            out["from_offset_y"] = int(from_oy)
        if to_ox is not None:
            out["to_offset_x"] = int(to_ox)
        if to_oy is not None:
            out["to_offset_y"] = int(to_oy)
        if ctx.given("trusted"):
            out["trusted"] = ctx.as_bool("trusted")
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "upload":
        ctx.require("files")
        files = ctx.as_str_list("files") or []
        if not files or any(not item.strip() for item in files):
            ctx.fail(f"{ctx.where()} 的 files 至少需要一个非空文件路径。")
        mode = ctx.as_enum("mode", UPLOAD_MODE_VALUES) if ctx.given("mode") else ""
        ctx.check_known()
        out.update({"files": files})
        if ctx.given("target"):
            _reject_blank(ctx, "target", "请给上传按钮或 input[type=file] 的引用/选择器。")
            out["target"] = ctx.as_str("target")
        if mode:
            out["mode"] = mode
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    if action == "download":
        ctx.require("target")
        target = ctx.as_str("target")
        _reject_blank(ctx, "target", "请给触发下载的链接/按钮引用或 CSS 选择器。")
        filename = ctx.as_str("filename")
        _reject_blank(ctx, "filename", "要么提供合法文件名，要么省略让插件自动命名。")
        ctx.check_known()
        out.update({"target": target})
        if filename:
            out["filename"] = filename
        if ctx.given("overwrite"):
            out["overwrite"] = ctx.as_bool("overwrite")
        if expect is not None:
            out["expect"] = expect
        if timeout_ms is not None:
            out["timeout_ms"] = timeout_ms
        return _attach_sync_opts(out)

    # press
    ctx.require("key")
    key = ctx.as_str("key")
    if not key.strip():
        ctx.fail(
            f"{ctx.where()} 的 key 不能是空白字符串；"
            "请给键名或组合键，例如 Enter、Escape、ArrowDown、Ctrl+A。"
        )
    hold_ms = ctx.as_int("hold_ms", non_negative=True)
    ctx.check_known()
    out.update({"key": key.strip()})
    if "target" in ctx.args:
        target = ctx.as_str("target").strip()
        if not target:
            ctx.fail(
                f"{ctx.where()} 的 target 不能是空白字符串；"
                "不想先聚焦某个元素就整个省略它。"
            )
        out["target"] = target
    if modifiers:
        out["modifiers"] = modifiers
    if hold_ms is not None:
        out["hold_ms"] = hold_ms
    if ctx.given("no_popup_tracking"):
        out["no_popup_tracking"] = ctx.as_bool("no_popup_tracking")
    if ctx.given("trusted"):
        out["trusted"] = ctx.as_bool("trusted")
    if expect is not None:
        out["expect"] = expect
    if timeout_ms is not None:
        out["timeout_ms"] = timeout_ms
    return _attach_sync_opts(out)


def _validate_tabs(ctx: _Ctx) -> dict:
    action = ctx.action

    if action == "list":
        for key in ("url", "active", "index"):
            if ctx.given(key):
                ctx.fail(
                    f"{ctx.where()} 不接受参数 {key}：list 只列标签页，"
                    "请用 scope 选择要列的范围。"
                )
        ctx.check_known()
        # tab_id 允许出现：DSH 把它放在全部六个工具的并集里，校验层拒绝会让
        # 模型以为参数写错了。list 用不到它，原样回传，由 service 决定是否忽略。
        # 只在模型显式传了时才回传，避免凭空多出一个 None 键。
        out_list: dict[str, Any] = {
            "scope": ctx.as_enum("scope", TABS_SCOPE_VALUES, default="all")
        }
        if ctx.given("tab_id"):
            out_list["tab_id"] = ctx.as_int("tab_id", minimum=0)
        return out_list

    if action == "create":
        if ctx.given("scope"):
            ctx.fail(f"{ctx.where()} 不接受参数 scope：它只有 list 需要。")
        url = ctx.as_str("url")
        _reject_blank(ctx, "url", "要么给一个网址，要么整个省略它（默认 chrome://newtab/）。")
        active = ctx.as_bool("active") if ctx.given("active") else True
        index = ctx.as_int("index", minimum=0)
        ctx.check_known()
        out: dict[str, Any] = {"url": url.strip(), "active": active}
        if ctx.given("tab_id"):
            out["tab_id"] = ctx.as_int("tab_id", minimum=0)
        if index is not None:
            out["index"] = index
        return out

    # select / close / borrow / return
    for key in ("scope", "url", "active", "index"):
        if ctx.given(key):
            ctx.fail(
                f"{ctx.where()} 不接受参数 {key}：只需 tab_id"
                "（来自 list 或 create 的返回值）。"
            )
    ctx.require("tab_id")
    tab_id = ctx.as_int("tab_id", minimum=0)
    ctx.check_known()
    return {"tab_id": tab_id}


def _reject_blank(ctx: _Ctx, key: str, hint: str) -> None:
    """显式传了但值为空白 → 直接拒绝。

    不能靠 :meth:`_Ctx.has` 判定：``has`` 把空白当「没给」，于是
    ``{"url": "   "}`` 会静默通过并变成空串往下走。模型显式写了这个键，
    就说明它想传值，只是传错了，必须让它知道。
    """
    if ctx.given(key):
        value = ctx.raw(key)
        if isinstance(value, str) and not value.strip():
            ctx.fail(f"{ctx.where()} 的 {key} 不能是空白字符串；{hint}")


def _validate_assist(ctx: _Ctx) -> dict:
    action = ctx.action

    if action == "resize":
        for key in ("device", "mobile", "off", "prompt", "title", "targets",
                    "completion_criteria"):
            if ctx.given(key):
                ctx.fail(f"{ctx.where()} 不接受参数 {key}：resize 只需要 width 与 height。")
        ctx.require("width", "height")
        width = ctx.as_int("width", minimum=100, maximum=7680)
        height = ctx.as_int("height", minimum=100, maximum=7680)
        tab_id = _check_tab_id(ctx)
        ctx.check_known()
        return {"width": width, "height": height, "tab_id": tab_id}

    if action == "emulate":
        for key in ("prompt", "title", "targets", "completion_criteria", "filename", "overwrite"):
            if ctx.given(key):
                ctx.fail(f"{ctx.where()} 不接受参数 {key}：它不属于 emulate。")
        off = ctx.as_bool("off")
        device = ctx.as_enum("device", DEVICE_PRESETS)
        width = ctx.as_int("width", positive=True)
        height = ctx.as_int("height", positive=True)
        dpr = ctx.as_float("dpr")
        if dpr is not None and dpr <= 0:
            ctx.fail(f"{ctx.where()} 的 dpr 必须大于 0，收到的是 {dpr}。")
        mobile = ctx.as_bool("mobile")
        no_mobile = ctx.as_bool("no_mobile")
        ua = ctx.as_str("ua")
        _reject_blank(ctx, "ua", "请提供非空 User-Agent 字符串或省略 ua。")
        accept_language = ctx.as_str("accept_language")
        _reject_blank(ctx, "accept_language", "请提供非空 Accept-Language 字符串或省略。")
        touch = ctx.as_bool("touch")
        no_touch = ctx.as_bool("no_touch")
        max_touch_points = ctx.as_int("max_touch_points", positive=True)

        if off:
            conflicts = [
                name
                for name, given in (
                    ("device", ctx.has("device")),
                    ("width", ctx.has("width")),
                    ("height", ctx.has("height")),
                    ("dpr", ctx.given("dpr")),
                    ("mobile", mobile),
                    ("no_mobile", no_mobile),
                    ("ua", bool(ua)),
                    ("accept_language", bool(accept_language)),
                    ("touch", touch),
                    ("no_touch", no_touch),
                    ("max_touch_points", max_touch_points is not None),
                )
                if given
            ]
            if conflicts:
                ctx.fail(
                    f"{ctx.where()} 的 off 与 " + "、".join(conflicts)
                    + " 互斥：off 是清除全部模拟设置，请单独使用它。"
                )
        else:
            if mobile and no_mobile:
                ctx.fail(f"{ctx.where()} 的 mobile 与 no_mobile 互斥，请二选一。")
            if touch and no_touch:
                ctx.fail(f"{ctx.where()} 的 touch 与 no_touch 互斥，请二选一。")
            if max_touch_points is not None and no_touch:
                ctx.fail(f"{ctx.where()} 的 max_touch_points 与 no_touch 互斥。")
            if (width is None) != (height is None):
                ctx.fail(
                    f"{ctx.where()} 的 width 与 height 必须同时给："
                    f"现在只给了 {'width' if width is not None else 'height'}，"
                    "请补上另一个。"
                )
            if mobile and not device and width is None:
                ctx.fail(
                    f"{ctx.where()} 的 mobile 不能单独使用："
                    "bsk 不接受没有视口尺寸的 --mobile，请同时给 width 与 height（或指定 device）。"
                )
            if dpr is not None and not device and width is None:
                ctx.fail(
                    f"{ctx.where()} 的 dpr 在未指定 device 时必须配合 width 与 height 使用。"
                )
            if accept_language and not ua and not device:
                ctx.fail(
                    f"{ctx.where()} 的 accept_language 必须配合 ua 或 device 使用。"
                )
            has_any_override = any(
                (
                    bool(device),
                    width is not None,
                    bool(ua),
                    touch,
                    no_touch,
                    max_touch_points is not None,
                    no_mobile,
                )
            )
            if not has_any_override:
                ctx.fail(
                    f"{ctx.where()} 没说要模拟什么：请给 device，"
                    "或同时给 width 与 height（mobile/dpr 也须配 width+height），"
                    "或指定 ua/touch，或者用 off 清除已有设置。"
                )
        tab_id = _check_tab_id(ctx)
        ctx.check_known()
        out: dict[str, Any] = {
            "off": off,
            "device": device,
            "mobile": mobile,
            "tab_id": tab_id,
        }
        if width is not None and height is not None:
            out["width"] = width
            out["height"] = height
        if dpr is not None:
            out["dpr"] = dpr
        if ctx.given("no_mobile"):
            out["no_mobile"] = no_mobile
        if ua:
            out["ua"] = ua
        if accept_language:
            out["accept_language"] = accept_language
        if ctx.given("touch"):
            out["touch"] = touch
        if ctx.given("no_touch"):
            out["no_touch"] = no_touch
        if max_touch_points is not None:
            out["max_touch_points"] = max_touch_points
        return out

    if action == "dialog_status":
        tab_id = _check_tab_id(ctx)
        ctx.check_known()
        return {"tab_id": tab_id}

    if action in ("dialog_accept", "dialog_dismiss"):
        ctx.require("dialog_id")
        dialog_id = ctx.as_str("dialog_id")
        _reject_blank(ctx, "dialog_id", "请提供 dialog_status 返回的 dialog_id。")
        if action == "dialog_dismiss" and ctx.given("text"):
            ctx.fail(f"{ctx.where()} 不接受 text：只有 dialog_accept 可以为 prompt 填文本。")
        ctx.check_known()
        out = {"dialog_id": dialog_id}
        if action == "dialog_accept" and ctx.given("text"):
            out["text"] = ctx.as_str("text")
        return out

    if action in ("operation_await", "operation_cancel"):
        ctx.require("operation_id")
        operation_id = ctx.as_str("operation_id")
        _reject_blank(ctx, "operation_id", "请提供被弹窗挂起的 operation_id。")
        if action == "operation_cancel":
            for extra_key in ("wait_ms", "filename", "overwrite"):
                if ctx.given(extra_key):
                    ctx.fail(f"{ctx.where()} 不接受 {extra_key}：它只用于 operation_await。")
        wait_ms = ctx.as_int("wait_ms", positive=True) if action == "operation_await" else None
        filename = ctx.as_str("filename") if action == "operation_await" else ""
        if action == "operation_await":
            _reject_blank(ctx, "filename", "要么提供合法的下载文件名，要么省略 filename。")
            if ctx.given("overwrite") and not filename:
                ctx.fail(f"{ctx.where()} 的 overwrite 仅在配合 filename 导出挂起下载时有效。")
        ctx.check_known()
        out = {"operation_id": operation_id}
        if wait_ms is not None:
            out["wait_ms"] = wait_ms
        if filename:
            out["filename"] = filename
        if action == "operation_await" and ctx.given("overwrite"):
            out["overwrite"] = ctx.as_bool("overwrite")
        return out

    # request-help
    for key in ("device", "mobile", "off", "url", "max_depth", "max_tokens", "max_bytes"):
        if ctx.given(key):
            ctx.fail(f"{ctx.where()} 不接受参数 {key}：它不属于 request-help。")
    ctx.require("prompt")
    prompt = ctx.as_str("prompt")
    if not prompt.strip():
        ctx.fail(
            f"{ctx.where()} 的 prompt 不能是空白字符串；"
            "请写给用户看的具体操作说明，例如「请在弹出的登录框里完成手机验证码」。"
        )
    title = ctx.as_str("title")
    targets = ctx.as_str_list("targets")
    if targets is not None:
        if not targets:
            ctx.fail(f"{ctx.where()} 的 targets 不能是空数组；不指定就整个省略它。")
        if any(not item.strip() for item in targets):
            ctx.fail(f"{ctx.where()} 的 targets 里不能有空字符串项。")
    timeout_ms = ctx.as_int("timeout_ms", positive=True)
    completion_criteria = _validate_completion_criteria(ctx)
    tab_id = _check_tab_id(ctx)
    ctx.check_known()
    out = {"prompt": prompt, "title": title, "targets": targets or [],
           "timeout_ms": timeout_ms if timeout_ms is not None else 300000,
           "tab_id": tab_id}
    if completion_criteria is not None:
        out["completion_criteria"] = completion_criteria
    return out


def _validate_completion_criteria(ctx: _Ctx) -> dict | None:
    """校验 ``completion_criteria``，并转成 bsk CLI 需要的 snake_case。

    对模型暴露的是 **camelCase**（与 DSH 的 schema 一致，见
    :data:`COMPLETION_CRITERIA_KEYS`）；但 ``service.request_help`` 会把它塞进
    ``--completion-criteria`` 的 JSON 里，CLI 侧要的是 snake_case。

    所以这里两种写法都收（``stableForMs`` 与 ``stable_for_ms``、
    ``selectorExists`` 与 ``selector_exists``），**输出统一是 snake_case**。
    错误消息一律用 camelCase 指代字段 —— 那才是模型在 schema 里看到的写法，
    用别的写法报错会让它无从纠正。
    """
    value = ctx.raw("completion_criteria")
    if value is None:
        return None
    if not isinstance(value, dict):
        ctx.fail(
            f"{ctx.where()} 的 completion_criteria 必须是对象，"
            f"收到的是 {type(value).__name__}（{value!r}）；"
            '形如 {"any": [{"textExists": "已完成"}]}。'
        )

    where = f"{ctx.where()} 的 completion_criteria"
    normalized: dict[str, Any] = {}
    total = 0

    for bucket in ("any", "all"):
        conditions = value.get(bucket)
        if conditions is None:
            continue
        if not isinstance(conditions, (list, tuple)):
            ctx.fail(
                f"{where}.{bucket} 必须是数组，"
                f"收到的是 {type(conditions).__name__}（{conditions!r}）。"
            )
        cleaned: list[dict[str, str]] = []
        for index in range(len(conditions)):
            condition = conditions[index]
            if not isinstance(condition, dict):
                ctx.fail(
                    f"{where}.{bucket} 第 {index + 1} 项必须是对象，"
                    f"收到的是 {type(condition).__name__}（{condition!r}）。"
                )
            if not condition:
                ctx.fail(
                    f"{where}.{bucket} 第 {index + 1} 项是空对象；"
                    "请至少写一个条件键，例如 selectorExists 或 textExists。"
                )
            item: dict[str, str] = {}
            for key, raw in condition.items():
                canonical = COMPLETION_CRITERIA_ALIASES.get(key)
                if canonical is None:
                    ctx.fail(
                        f"{where}.{bucket} 第 {index + 1} 项含未知条件键 {key!r}；"
                        "可选键是 "
                        + "/".join(COMPLETION_CRITERIA_KEYS)
                        + "（camelCase，与工具参数说明一致）。"
                    )
                if not isinstance(raw, str):
                    ctx.fail(
                        f"{where}.{bucket} 第 {index + 1} 项的 {canonical} 必须是字符串，"
                        f"收到的是 {type(raw).__name__}（{raw!r}）。"
                    )
                # 输出用 CLI 侧的 snake_case。
                item[COMPLETION_CRITERIA_CLI_KEYS[canonical]] = raw
            cleaned.append(item)
        total += len(cleaned)
        if cleaned:
            normalized[bucket] = cleaned

    if total > 8:
        ctx.fail(
            f"{where} 里 any 与 all 合计最多 8 条条件，"
            f"现在是 {total} 条；请删掉一些，或拆成多次 request-help。"
        )

    stable_keys = [k for k in ("stableForMs", "stable_for_ms") if k in value]
    if stable_keys:
        stable = value[stable_keys[0]]
        if isinstance(stable, bool) or not isinstance(stable, (int, float)):
            ctx.fail(
                f"{where}.stableForMs 必须是整数，"
                f"收到的是 {type(stable).__name__}（{stable!r}）。"
            )
        if isinstance(stable, float) and not float(stable).is_integer():
            ctx.fail(
                f"{where}.stableForMs 必须是整数，收到的是 {stable!r}。"
            )
        if int(stable) < 0:
            ctx.fail(
                f"{where}.stableForMs 必须大于等于 0，"
                f"收到的是 {int(stable)}；0 表示条件一成立就算完成。"
            )
        normalized["stable_for_ms"] = int(stable)

    unknown_top = sorted(
        key for key in value if key not in ("any", "all", "stableForMs", "stable_for_ms")
    )
    if unknown_top:
        ctx.fail(
            f"{where} 含未知字段 "
            + "、".join(unknown_top)
            + "；只支持 any、all、stableForMs。"
        )
    return normalized or None


# ---------------------------------------------------------------------------
# 校验入口
# ---------------------------------------------------------------------------

# action 的两种写法（下划线与连字符）都接受，校验前先归一到 TOOL_ACTIONS 的写法。
#
# 这张表是从 ``TOOL_ACTIONS`` 生成的，所以它对**每个**工具都生效 —— 包括
# ``bsk_debug``：它的 24 个子动作本身没有连字符，但模型的 ``rule-add`` /
# ``rule-enable`` 会在 :func:`normalize_args` 里先被归一成 ``rule_add`` /
# ``rule_enable``（那一步对 ``action`` 是无条件做的），于是直接就命中规范写法。
# 所以这里不需要、也不该再有第二张"调试专用"的别名表。
_ACTION_ALIASES: dict[str, str] = {
    alias: canonical
    for actions in TOOL_ACTIONS.values()
    for canonical in actions
    for alias in (canonical.replace("-", "_"),)
    if alias != canonical
}

def _validate_video(ctx: _Ctx) -> dict:
    action = ctx.action
    tab_id = _check_tab_id(ctx)
    ctx.check_known()
    out: dict[str, Any] = {}
    if action == "start":
        if tab_id is not None:
            out["tab_id"] = tab_id
        dur = ctx.as_int("duration_sec", minimum=1, maximum=600)
        if dur is not None:
            out["duration_sec"] = dur
        if ctx.given("quality"):
            out["quality"] = ctx.as_enum("quality", VIDEO_QUALITY_VALUES)
        return out
    if action == "save":
        ctx.require("filename")
        _reject_blank(ctx, "filename", "请提供导出 MP4 文件名。")
    if ctx.given("recording"):
        out["recording"] = ctx.as_str("recording")
    if ctx.given("browser"):
        out["browser"] = ctx.as_str("browser")
    if ctx.given("filename"):
        out["filename"] = ctx.as_str("filename")
    if ctx.given("overwrite"):
        out["overwrite"] = ctx.as_bool("overwrite")
    return out


def _validate_record(ctx: _Ctx) -> dict:
    action = ctx.action
    ctx.check_known()
    out: dict[str, Any] = {}
    if ctx.given("output_name"):
        out["output_name"] = ctx.as_str("output_name")
    if action == "start":
        if ctx.given("browser"):
            out["browser"] = ctx.as_str("browser")
        tab_id = _check_tab_id(ctx)
        if tab_id is not None:
            out["tab_id"] = tab_id
        if ctx.given("url"):
            out["url"] = ctx.as_str("url")
        if ctx.given("purpose"):
            out["purpose"] = ctx.as_str("purpose")
        mpt = ctx.as_int("max_page_tokens", positive=True)
        if mpt is not None:
            out["max_page_tokens"] = mpt
        if ctx.given("redact_values"):
            out["redact_values"] = ctx.as_bool("redact_values")
        if ctx.given("capture_network"):
            out["capture_network"] = ctx.as_bool("capture_network")
    return out


def _validate_recipe(ctx: _Ctx) -> dict:
    action = ctx.action
    ctx.check_known()
    out: dict[str, Any] = {}
    if action == "list":
        if ctx.given("site"):
            out["site"] = ctx.as_str("site")
        return out
    if action == "save":
        has_recipe = ctx.given("recipe")
        has_file = ctx.given("file")
        if not has_recipe and not has_file:
            ctx.fail(
                f"{ctx.where()} 必须提供 recipe（已审核的配方 JSON 对象）或 file（插件 recipes 目录内的配方文件名）。"
            )
        if has_recipe and has_file:
            ctx.fail(f"{ctx.where()} 的 recipe 与 file 互斥，请二选一。")
        if has_recipe:
            raw_doc = ctx.raw("recipe")
            if isinstance(raw_doc, str):
                try:
                    raw_doc = json.loads(raw_doc)
                except ValueError as exc:
                    ctx.fail(f"{ctx.where()} 的 recipe 不是合法 JSON：{exc}。")
            if not isinstance(raw_doc, dict) or not raw_doc:
                ctx.fail(f"{ctx.where()} 的 recipe 必须是非空 JSON 对象。")
            out["recipe"] = dict(raw_doc)
        if has_file:
            _reject_blank(ctx, "file", "请提供位于插件 recipes 目录内的配方文件名。")
            out["file"] = ctx.as_str("file")
        if ctx.given("name"):
            _reject_blank(ctx, "name", "请提供非空配方名称 name 或省略。")
            out["name"] = ctx.as_str("name")
        return out
    ctx.require("name")
    _reject_blank(ctx, "name", "请提供配方名称 name。")
    out["name"] = ctx.as_str("name")
    if action == "draft":
        if ctx.given("description"):
            out["description"] = ctx.as_str("description")
        return out
    if action == "run":
        if ctx.given("params"):
            raw_p = ctx.raw("params")
            if not isinstance(raw_p, dict):
                ctx.fail(f"{ctx.where()} 的 params 必须是键值对对象。")
            out["params"] = dict(raw_p)
        if ctx.given("use_session"):
            out["use_session"] = ctx.as_bool("use_session")
        if ctx.given("keep_session"):
            out["keep_session"] = ctx.as_bool("keep_session")
        if ctx.given("checked_run_id"):
            out["checked_run_id"] = ctx.as_str("checked_run_id")
        if ctx.given("browser"):
            out["browser"] = ctx.as_str("browser")
        tab_id = _check_tab_id(ctx)
        if tab_id is not None:
            out["tab_id"] = tab_id
    return out


_VALIDATORS = {
    "bsk_session": _validate_session,
    "bsk_page": _validate_page,
    "bsk_inspect": _validate_inspect,
    "bsk_plan": _validate_plan,
    "bsk_ledger": _validate_ledger,
    "bsk_debug": _validate_debug,
    "bsk_load_tools": _validate_load_tools,
    "bsk_interact": _validate_interact,
    "bsk_tabs": _validate_tabs,
    "bsk_assist": _validate_assist,
    "bsk_video": _validate_video,
    "bsk_record": _validate_record,
    "bsk_recipe": _validate_recipe,
}


def validate(tool_name: str, args: dict) -> dict:
    """校验并归一化某个工具的参数。

    Args:
        tool_name: 八个工具名之一。
        args: 已经过 :func:`normalize_args` 的参数（必须含 ``action``）。

    Returns:
        可直接交给 service 的 dict：键是 snake_case，值是校验过的正确类型。
        ``action`` 已归一成 :data:`TOOL_ACTIONS` 里的写法（``scroll_to`` → ``scroll-to``）。

    Raises:
        BskToolError: 工具名未知 / action 缺失或非法 / 必填缺失 / 类型错误 /
            范围越界 / 互斥冲突 / 条件规则违反。消息是中文，且说明该怎么改。

    Note:
        纯函数：不改 ``args``、不写全局状态，同样输入永远得到同样结果。
    """
    if tool_name not in TOOL_SCHEMAS:
        raise BskToolError(
            f"未知工具 {tool_name!r}；可用的工具是 "
            + "、".join(TOOL_SCHEMAS)
            + "。"
        )
    if not isinstance(args, dict):
        raise BskToolError(
            f"{tool_name} 的参数必须是对象，收到的是 {type(args).__name__}（{args!r}）。"
        )

    ctx = _Ctx(tool_name, args)

    if not ctx.action:
        raise BskToolError(
            f"{tool_name} 缺少必填参数 action；可选值："
            + " / ".join(TOOL_ACTIONS[tool_name])
            + "。"
        )
    if ctx.action == "__model__":
        raise BskToolError(
            f"{tool_name} 的 action 不能是 __model__（那只是提示符，不是可执行操作）；"
            "可选值：" + " / ".join(TOOL_ACTIONS[tool_name]) + "。"
        )

    canonical = _ACTION_ALIASES.get(ctx.action, ctx.action)
    if canonical not in TOOL_ACTIONS[tool_name]:
        # 旧写法 ``bsk_inspect(action="debug")`` 单独给一条指向新工具的提示。
        # 泛泛地说"取值不对"会让模型以为名字写错了，然后反复重试同一个工具；
        # 而且 ``bsk_debug`` 默认**不在工具列表里**，只说"改用 bsk_debug"
        # 它根本找不到，所以必须把"先 bsk_load_tools 加载"这一步也说出来。
        if canonical == "debug":
            raise BskToolError(
                f"{tool_name} 的 action 不再接受 debug：调试已拆成独立的 bsk_debug 工具，"
                "请直接调用 bsk_debug（action 设为原来的 debug_action 取值，例如 "
                'bsk_debug 的 action="capabilities"；延迟工具模式下可先通过 '
                'astrbot_tool_search 或 bsk_load_tools(action="debug") 查看说明）。'
            )
        raise BskToolError(
            f"{tool_name} 的 action 必须是 "
            + "/".join(TOOL_ACTIONS[tool_name])
            + f" 之一，收到的是 {ctx.action!r}；请从这些取值里挑一个。"
        )
    # 必须在分派**之前**写回规范写法：``scroll_to`` 若原样带进
    # _validate_interact，`action == "scroll_to"` 永远不成立，会一路掉到
    # 最后的 press 分支，报出「缺少必填参数 key」这种误导性错误。
    ctx.action = canonical
    ctx.known = set(TOOL_SCHEMAS[tool_name]["properties"])

    checked = _VALIDATORS[tool_name](ctx)
    if checked is None:  # pragma: no cover - 每个校验器都返回 dict
        checked = {}

    # 只保留校验器明确给出的键（None 表示「没给」），其余一律不进结果 ——
    # service 侧不需要靠「键在不在」判断，但少一些噪音键更好读日志。
    result: dict[str, Any] = {"action": canonical}
    for key, value in checked.items():
        if value is None:
            continue
        result[key] = value

    # ``session`` 统一在这里补：5 个多动作工具的 schema 里都有它（对齐 DSH 的
    # 参数并集），而每个工具的校验器只关心自己的 action 专属参数，不该各自重复
    # 处理会话。早先没有这一步，模型显式指定的 session 被**静默丢弃** ——
    # 多会话场景下命令打在另一个会话上（与 tab_id 那一类缺陷同型）。
    #
    # ``bsk_session`` 不在此列：它的 session 有独立语义（"要停止哪个会话"），
    # 该校验器自己会给出，这里不覆盖它。
    if tool_name != "bsk_session" and "session" in TOOL_SCHEMAS[tool_name]["properties"]:
        session = ctx.as_str("session").strip()
        if session:
            result["session"] = session

    # ------------------------------------------------------------------
    # 通用守卫：模型给了值、却没有出现在结果里的参数 = 被静默丢弃。
    #
    # 为什么要有这一道：「schema 收下了、执行时丢了」这个缺陷在本项目里
    # 已经出现过**四次**（tab_id → timeout_ms → session → 跨 action 的键），
    # 每一次都是靠人工审阅或突变测试才发现的，而且每次都只修了当时那一个参数。
    # 逐个补是治标；这条守卫把整类问题一次性堵住 —— 以后任何新增 action
    # 只要漏写回一个参数，这里立刻报错，而不是等下一轮审阅。
    #
    # 豁免清单只放**确实允许不写回**的键，且每个都要写明理由。
    # ------------------------------------------------------------------
    _DROP_OK = frozenset()
    dropped = sorted(
        key
        for key in ctx.args
        if key not in result
        and key not in _DROP_OK
        and ctx.given(key)
    )
    if dropped:
        raise BskToolError(
            f"{tool_name} 的 action={canonical} 收到了 "
            + "、".join(dropped)
            + "，但这一步用不上它们（照现在这样执行，它们会被忽略）。"
            "请去掉它们，或改用会用到这些参数的那个 action；"
            "如果你认为这是插件的缺陷，请把这个工具的调用参数告诉用户。"
        )
    return result
