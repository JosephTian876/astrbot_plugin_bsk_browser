"""bsk 会话生命周期管理。

把 bsk 的"会话"（``session start`` / ``session stop``）封装成可按业务 key
（通常是 umo，即一个聊天会话）隔离的、并发安全的对象池。

本模块把下面这些实测确认的 bsk 语义全部消化掉，上层 ``service.py``
不需要再关心任何一条：

1. ``session start --no-focus --browser <instance_id> --json`` 返回
   ``{session_id, browser_instance_id, agent_window_id, interaction}``，
   ``session_id`` 是 4 个小写字母（如 ``mnaa``）。
2. ``session stop <SESSION_ID>`` 的 id 是位置参数，这是 bsk 里唯一的例外，
   其余所有命令都是 ``--session <id>``。
3. 绝不使用 ``bsk session stop --all`` —— 它会连带停掉别的程序
   （例如用户自己的 DSH）创建的会话。这里只按精确 id 停自己的会话。
4. 同一 session 严格串行：bsk 同时只允许 1 个 in-flight 命令，第二个并发命令
   会返回 ``session_busy``。所以插件侧必须自己按 key 加锁（用一把全局锁会把
   互不相干的聊天会话也串行化，白白拖慢）。
5. session 空闲 5 分钟被 bsk 回收，而且回收不保证归还借用的标签页。
   因此必须显式 stop（``reap_idle`` / ``release_all``），不能指望自动回收。
6. 会话失效的表现是 ``not_found``（``BskSessionGone``）。正确策略是
   用失败触发重建：操作失败且是 ``not_found`` 时才重建并重试一次，
   不要每次操作前先探测（那是白白多一次往返）。
7. ``session_busy`` 等一小会儿重试一次即可。
8. ``outcome_unknown`` 类错误（扩展断连等）绝对不能重试 —— 动作可能已经生效。
   此时把会话标记为 ``uncertain``，此后拒绝新的操作类动作，除非调用方显式
   声明这是只读动作（``allow_uncertain=True``，例如 observe / 截图）。
9. daemon 的生命周期独立于 AstrBot。AstrBot 被强杀时 ``terminate()`` 不会执行，
   daemon 与那些会话却还活着 —— 用户桌面上就留下了没人管的浏览器窗口。
   对策是 ``journal.py`` 的持久化所有权记录：建会话时落盘、正常 stop 后删掉、
   下次 ``initialize()`` 时按记录精确回收（见 ``recover_orphans``）。
10. ``session stop`` 会间歇性失败（实测 bsk 0.3.2 报
    ``Background execution cleanup timed out``，此时会话其实还活着）。
    因此 stop 走有界重试：只对瞬时故障最多试 ``STOP_MAX_ATTEMPTS`` 次，
    且总耗时受预算约束 —— ``terminate()`` 绝不能被拖住。
    分工：本次运行内的重试是第一道防线，journal + ``recover_orphans``
    是第二道（下次启动时兜底）。

设计约束（写代码时请勿破坏）：

- 零第三方依赖，不 import astrbot，也不 import 内置 ``logging``；日志由
  ``main.py`` 注入（见 ``bsk/logger.py``），未注入时走 ``NULL_LOGGER``，
  可脱离框架单测；
- 不自己起后台任务：空闲回收由 ``main.py`` 定时调用 ``reap_idle()``；
- 时间戳一律用 ``time.monotonic()``（``time.time()`` 会被系统时钟跳变影响）；
  例外是 journal 的 ``created_at``，那个要跨进程比较，必须用墙钟；
- 清理路径（``release`` / ``release_all`` / ``close``）绝不抛异常，
  否则会打断 ``terminate()``，留下无人回收的 Agent Window 打扰用户；
- journal 是尽力而为的辅助机制：它的读写失败不能影响会话的正常创建/停止。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import os
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from .cooperation import (
    COOP_MODE_NONE,
    COOP_MODE_STRICT,
    COOP_MODE_STRICT_BOOTSTRAP,
    COOP_PROBE_TIMEOUT_SEC,
    COOP_SYNC_TIMEOUT_SEC,
    CooperationCapability,
    CoopReceipt,
    attach_coop_flags,
    classify_command_coop,
    command_invalidates_tab_context,
    command_invalidates_window_context,
    command_leaves_blank_tab,
    command_switches_default_tab,
    extract_target_tab_id,
    has_snapshot_ref_target,
    is_readonly_strict_command,
)
from .errors import (
    CODE_CANCELLED,
    CODE_PERMISSION_DENIED,
    CODE_UNSUPPORTED,
    CODE_USER_ABORTED,
    COOPERATION_INVALIDATING_REASONS,
    COOPERATION_READONLY_RETRY_REASONS,
    COOPERATION_UNOBSERVABLE_REASONS,
    EXIT_TIMEOUT,
    OUTCOME_UNKNOWN_REASONS,
    BskBrowserAmbiguous,
    BskError,
    BskNotInstalled,
    BskOutcomeUnknown,
    BskProtocolError,
    BskSessionBusy,
    BskSessionGone,
    BskStartCancelled,
    BskTimeout,
    BskVersionError,
    classify as classify_error,
    is_cancelled_error,
)
from .journal import JournalEntry, SessionJournal, now_seconds
from .logger import NULL_LOGGER, LoggerLike
from .models import BrowserInstance, BskResult, BskSession
from .runner import DEFAULT_CANCEL_GRACE_SEC, DRAIN_TIMEOUT_SEC, BskRunner

if TYPE_CHECKING:  # pragma: no cover - 仅类型检查期存在，运行时不 import
    # config.py 由另一路并行开发，可能存在也可能不存在。
    # 放在 TYPE_CHECKING 里可以两边都跑通：真正 import 它会把本模块
    # 和对方的进度绑死，而运行时我们只用 getattr 读几个属性。
    from .config import Settings

__all__ = [
    "SessionManager",
    "BUSY_RETRY_DELAY_SEC",
    "DEFAULT_IDLE_RELEASE_SEC",
    "DEFAULT_MAX_SESSIONS",
    "LIVE_REQUEST_STATES",
    "REQUEST_PROBE_TIMEOUT_SEC",
    "REQUEST_PROTOCOL_TIMEOUT_SEC",
    "REQUEST_STATE_ACTIVE",
    "REQUEST_STATE_CANCELLING",
    "REQUEST_STATE_CLOSED",
    "REQUEST_STATE_PREPARED",
    "REQUEST_STATE_READY",
    "REQUEST_TOKEN_RE",
    "REQUEST_TOKEN_TTL_MARGIN_SEC",
    "REQUEST_TOKEN_TTL_MAX_SEC",
    "REQUEST_TOKEN_TTL_SEC",
    "STOP_MAX_ATTEMPTS",
    "STOP_RETRY_BUDGET_SEC",
    "STOP_RETRY_DELAY_SEC",
    "STOP_TIMEOUT_SEC",
    "STOP_TOTAL_BUDGET_SEC",
    "TERMINAL_REQUEST_STATES",
]


# --- 可调常量（全部有实测依据，改动前请先想清楚） ---

BUSY_RETRY_DELAY_SEC = 0.1
"""``session_busy`` 后的等待时长。bsk 的 in-flight 命令通常毫秒级结束。"""

MAX_ATTEMPTS = 2
"""一条命令最多执行几次。2 = 首次 + 重试一次，这是硬上限，别改成循环重试。"""

DEFAULT_MAX_SESSIONS = 3
"""未配置时的最大并发会话数（每个会话占一个 Agent Window，别开太多）。

刻意与 ``config.py`` 的 ``DEFAULT_MAX_SESSIONS`` 保持一致：这里只是
"配置对象缺这个字段"时的兜底，两边取值不同会变成很难查的行为漂移。
"""

DEFAULT_IDLE_RELEASE_SEC = 240.0
"""未配置时的空闲回收阈值。bsk 自己 5 分钟（300s）回收，我们取 4 分钟抢先一步，
这样回收动作是我们主动做的，标签页归还有机会走完整流程。"""

DEFAULT_COMMAND_TIMEOUT_SEC = 60.0
"""未配置时的默认命令超时（见 ARCHITECTURE §5 D6：必须小于框架的 120s 上限）。"""

START_TIMEOUT_FLOOR_SEC = 30.0
"""``session start`` 的超时下限。首次 start 要等浏览器扩展连接，不能给太短。"""

STOP_TIMEOUT_SEC = 15.0
"""``session stop`` 单次尝试的超时。stop 要等浏览器归还标签页，但也不能无限等。

首次尝试总是拿满它（除非总预算已经不够，见 ``STOP_RETRY_BUDGET_SEC``）。
"""

STOP_MAX_ATTEMPTS = 3
"""``session stop`` 最多尝试几次（含首次）。硬上限，别改成无限循环。

为什么是 3 而不是 2：实测 bsk 0.3.2 在"曾经有 navigate 失败过"的会话上会间歇性
报 ``Background execution cleanup timed out``（此时会话其实还活着），而
紧接一次重试就能成功 —— 说明是瞬时状态。给两次重试机会是为了覆盖
"连续两次都撞上同一个瞬时窗口"这种低概率情形，同时仍把最坏耗时钉死。
"""

STOP_RETRY_DELAY_SEC = 0.5
"""两次 ``session stop`` 之间的固定等待时长（秒）。

固定而不是递增：实测瞬时窗口极短（紧接一次重试即成功），递增带来的额外等待
只会拖长 ``terminate()``，换不来更高的成功率。
"""

STOP_RETRY_BUDGET_SEC = 5.0
"""``_stop_session_id`` 额外留给重试的时间预算（秒）。

它与前两项一起构成整次调用的总时间上限（见 ``STOP_TOTAL_BUDGET_SEC``）：

    总上限 = STOP_TIMEOUT_SEC + STOP_ATTEMPT_OVERHEAD_SEC + STOP_RETRY_BUDGET_SEC
           = 15 + 17 + 5 = 37 秒

前两项覆盖"首次尝试的正常最坏耗时"（bsk 真的卡满 15 秒超时，再加 runner 自己的
优雅取消与收管道），不做任何削减 —— 否则等于把 runner 的清理流程掐断，
反而更可能留下一个 bsk 子进程。这一项是额外多给的，专门用来重试。

为什么这 5 秒给得起：实测那条 ``cleanup timed out`` 是毫秒级快速失败，
根本用不到 15 秒超时，所以重试实际只花几十毫秒 —— 5 秒是几百倍的余量；
而它换来的是"不再泄漏一个用户桌面上的浏览器窗口"。
"""

STOP_RETRY_MIN_TIMEOUT_SEC = 1.0
"""一次尝试至少要有这么多剩余预算才值得发。

只剩 0.2 秒预算的 stop 几乎必然超时，发了也只是白花时间、白记一条错误。
低于这个值就直接放弃（计 ``stop_retry_budget_skips``）。
"""

STOP_ATTEMPT_OVERHEAD_SEC = DEFAULT_CANCEL_GRACE_SEC + DRAIN_TIMEOUT_SEC
"""单次 stop 在超时之后还可能多花的时间：runner 的优雅取消费 + 收管道。

``BskRunner.run`` 的内部最坏耗时是 ``timeout + cancel_grace + DRAIN_TIMEOUT_SEC``
（超时后先关 stdin 给 15 秒宽限，再 kill，然后有界地收管道 —— 见 ``runner.py``）。
本模块把这个开销显式计入自己的墙钟上界，否则"上界"就是假的。
"""

STOP_TOTAL_BUDGET_SEC = (
    STOP_TIMEOUT_SEC + STOP_ATTEMPT_OVERHEAD_SEC + STOP_RETRY_BUDGET_SEC
)
"""``_stop_session_id`` 整次调用的墙钟总上限（秒）= 15 + 17 + 5 = 37。

这是唯一的截止时刻，所有尝试与等待都从它反推剩余额度：

- 每次尝试的超时 = ``min(单次上限, 剩余)``；
- 每次尝试的兜底 = ``clamp(兜底上限, 尝试超时, 剩余)``；
- 每次重试前的等待 = ``min(重试延迟, 剩余)``；剩余不够就不发。

于是"整次调用不会越过这个上限"可以逐条推出来，而不是靠各处常量互相心算。
超了就放弃并记 ``stop_failed`` —— 绝不能把 ``terminate()`` 挂住。
"""

STOP_ATTEMPT_BACKSTOP_MARGIN_SEC = 5.0
"""墙钟兜底计时器的额外余量（秒），刻意给得宽松。

兜底值 = ``timeout + overhead + 本余量``，比 ``BskRunner`` 的理论最坏耗时再多 5 秒，
用来吸收它没算进那两个常量的开销（创建子进程、Windows 上杀软扫描 bsk.exe、
负载高时的调度延迟）。

为什么宁大勿小：兜底触发时会 ``cancel`` 掉正在执行的 ``BskRunner.run``，而那是
可能留下一个 bsk 子进程的操作。所以它的定位是"runner 彻底失控时的最后一道
保险丝"，而不是常规控制流 —— 正常路径永远不该碰到它。
（同理，它一旦触发，我们会把它翻译成 ``BskTimeout`` 并照常重试，而不是直接放弃。）
"""

STOP_TRANSIENT_ERROR_MARKERS: tuple[str, ...] = (
    # ↓↓ 实测原文（bsk 0.3.2）：
    # extension rejected tool.session_stop: RpcError {
    #     code: ProtocolError, message: "Background execution cleanup timed out" }
    # 此时会话仍然活着（Agent Window 还开着），而紧接一次重试就能成功。
    "background execution cleanup",
    "cleanup timed out",
    # bsk 侧 RPC 层的报错外壳。注意与 ``BskProtocolError``（那个是我们发错命令
    # 或输出不是 JSON）区分开：这里匹配的是错误文本里的 bsk 内部标记。
    "rpcerror",
    "protocolerror",
    # 扩展拒绝了这次 stop：可能是瞬时状态（清理还没收尾），也可能是权限。
    # 宁可多花一秒重试，也不要漏掉一次可以救回来的停止（漏掉 = 用户桌面留一个窗口）。
    "extension rejected",
    # 理论上会先被 errors.classify 归成 BskSessionBusy，这里只是文本兜底。
    "session_busy",
)
"""错误文本里出现任意一项，就认为 stop 失败是瞬时的、值得重试。

为什么按文本而不是按异常类型判定：实测那个失败在插件侧是
``BskError``（甚至可能是 ``BskProtocolError``），与"我们自己参数写错"完全同类，
按类型一刀切会把这条唯一有实测证据的瞬时故障一起排除掉。
反过来说，类型只用来认那些与文本无关的瞬时类别（超时、忙）。
"""


def _is_transient_stop_error(exc: BaseException) -> bool:
    """这次 ``session stop`` 失败是否值得重试。

    判定依据（按优先级）：

    1. 明确不可重试的类别直接否掉 —— ``BskNotInstalled``（bsk 没装）、
       ``BskVersionError``（CLI 与扩展版本对不上）：这两类重试多少次结果都一样，
       只会白等。它们放在最前面是为了防止"错误文本里恰好含某个标记"导致误判。
    2. ``outcome_unknown`` 类错误不重试 —— 这是本模块的铁律（见 ``errors.py`` 的
       ``OUTCOME_UNKNOWN_REASONS``）。stop 本身是幂等的、重试其实安全，但这里刻意
       不开这个口子：一旦给"结果未知"开了重试，将来很容易被照着抄到 click/fill
       这类重放会出事的动作命令上。这类失败的兜底手段是 journal + 下次启动的
       ``recover_orphans``。
    3. 文本含 ``STOP_TRANSIENT_ERROR_MARKERS`` 之一 → 是瞬时故障，重试。
       这是实测那条 ``Background execution cleanup timed out`` 的判定路径。
    4. 类型本身就是瞬时类别 → 重试：``BskTimeout``（超时；stop 幂等，重放安全）、
       ``BskSessionBusy``（会话上有 in-flight 命令，等一小会儿再来）。
    5. 其余一律不重试（包括没有瞬时标记的 ``BskProtocolError``、``BskBrowserError``、
       普通 ``BskError``、以及任何非 bsk 异常）。宁可少试一次，也不要把
       ``terminate()`` 的时间浪费在注定失败的重试上。

    Note:
        重试 stop 是安全的：如果会话其实已经停了，bsk 会回 ``not_found``，
        而 ``_stop_session_id`` 已经把 ``not_found`` 当成"目的已达成"的成功处理。
        所以"多停一次"最多多花一次往返，不会误判、也不会伤到别人的会话
        （命令里带的是精确 id，绝不是 ``--all``）。

    Args:
        exc: ``run_or_raise`` 抛出的异常（也可能是任何别的异常）。

    Returns:
        True 表示应当重试。
    """
    if isinstance(exc, (BskNotInstalled, BskVersionError)):
        return False

    reason = getattr(exc, "reason", "")
    if reason in OUTCOME_UNKNOWN_REASONS:
        return False

    haystack = f"{exc}".lower()
    for marker in STOP_TRANSIENT_ERROR_MARKERS:
        if marker in haystack:
            return True

    return isinstance(exc, (BskTimeout, BskSessionBusy))


RECOVER_LIST_TIMEOUT_SEC = 5.0
"""恢复时 ``session list`` 的超时。

实测这条命令 0.02-0.03 秒返回，5 秒是 100 倍余量；而它跑在插件启动路径上，
不能让用户对着一个卡住的 daemon 干等（超时也只是退化成"清掉记录"）。
"""


# --- 可恢复启动（request_id 协议）---
#
# 要修的缺陷（实测确认）：``session start`` 超时会让窗口成为永久孤儿。
#
#     fresh = await self._start(...)     # ← 超时在这里抛异常
#     self._journal_add(fresh)           # ← 永远执行不到
#
# 窗口可能已经开出来了，但调用方拿不到 session_id，于是 journal 里没有任何
# 记录，``recover_orphans()`` 也够不着它 —— 用户桌面上留下一个既关不掉、
# 也清理不掉的浏览器窗口。
#
# 对策：在**发出 start 之前**先落盘一个令牌，再让 daemon 认下这个令牌；
# 之后无论 start 的回执是超时、断连还是别的什么，都能凭令牌把那次启动
# 造出来的会话找回来（cancel 掉）。
#
# 实测（本机 bsk 0.3.2，真实 daemon）确认的四条语义：
#
# 1. ``session request <令牌> --help`` → exit 0，输出含 ``--prepare``；
# 2. ``--prepare`` → ``{"state": "prepared", "session": null, ...}``，**不开窗口**；
# 3. 未 prepare 过的令牌查询 → ``{"state": "unknown"}``，exit 0；
# 4. ``--cancel`` → ``{"state": "closed", "cleanup_error": null}``；
#    对不存在的令牌 ``--claim`` → exit 1 + ``code="not_found"``。

REQUEST_TOKEN_TTL_SEC = 300.0
"""令牌有效期下限（秒）。实测只需覆盖 3 次往返（每次约 40ms），5 分钟有 100 倍余量。"""

REQUEST_TOKEN_TTL_MAX_SEC = 540.0
"""令牌有效期上限（秒）。bsk 只接受 10 分钟内的墓碑，留 1 分钟余量。"""

REQUEST_TOKEN_TTL_MARGIN_SEC = 60.0
"""有效期 = max(下限, 2 × 启动超时 + 这个余量)，再钳到上限。"""

REQUEST_PROBE_TIMEOUT_SEC = 10.0
"""能力探测（``session request --help``）的超时。实测 40~160ms，10 秒是防呆。"""

REQUEST_PROTOCOL_TIMEOUT_SEC = 30.0
"""prepare / claim / cancel / query 各自的超时。它们不建窗口、不导航，只改 daemon 侧记账。"""

REQUEST_STATE_PREPARED = "prepared"
"""令牌已预约，窗口还没建出来（实测 ``--prepare`` 返回 ``session: null``）。"""

REQUEST_STATE_READY = "ready"
"""bsk 已受理这次启动，窗口正在建。"""

REQUEST_STATE_ACTIVE = "active"
"""窗口已建出来并被认领（``--claim`` 之后的状态）。"""

REQUEST_STATE_CLOSED = "closed"
"""窗口确定不在了（``--cancel`` 成功后的墓碑）。"""

REQUEST_STATE_CANCELLING = "cancelling"
"""取消正在进行中，窗口可能还在。"""

LIVE_REQUEST_STATES = frozenset({
    REQUEST_STATE_PREPARED, REQUEST_STATE_READY, REQUEST_STATE_ACTIVE, REQUEST_STATE_CANCELLING,
})
"""这些状态意味着「daemon 那边可能真有个窗口」，值得去 cancel。"""

TERMINAL_REQUEST_STATES = frozenset({REQUEST_STATE_CLOSED, "failed"})
"""终态墓碑：窗口确定不在了，记录可以直接删。"""

REQUEST_TOKEN_RE = re.compile(r"^\d+:[0-9a-f-]{36}$")
"""令牌格式（实测）：``<到期-unix-毫秒>:<UUID>``。"""


def _cancelled_from(exc: BaseException) -> BskStartCancelled:
    """把一次 ``code="cancelled"`` 的失败翻译成 BskStartCancelled。"""
    return BskStartCancelled(
        f"可恢复启动被取消：{exc}",
        friendly=("这次浏览器启动已被取消（bsk 回复 cancelled），不会重试、"
                  "也不会改用普通方式重开。如果这不是你预期的，请稍后重新发起一次。"),
        code=CODE_CANCELLED,
        exit_code=getattr(exc, "exit_code", -1),
        reason=getattr(exc, "reason", ""),
    )

RELEASE_WAIT_SEC = 5.0
"""释放会话前最多等多久让 in-flight 命令结束。超过就强行 stop（宁可命令失败，
也不能让 ``terminate()`` 挂住）。"""

RELEASE_POLL_STEP_SEC = 0.02
"""等待 in-flight 命令结束的轮询间隔。

这里刻意用"轮询 ``lock.locked()``"而不是 ``asyncio.wait_for(lock.acquire())``：
后者在超时取消时存在"锁被唤醒后又被取消"的经典边界，可能让锁状态错乱。
释放路径只在关闭/回收时走，轮询的代价可以忽略。
"""

MAX_ENTRY_RETRIES = 4
"""``execute`` 取 entry 的最大尝试次数。

只有当另一个协程在极窄的窗口里疯狂 release 时才可能用满，正常路径一次就够。
加这个上限是为了保证不出现活锁。
"""

ArgsBuilder = Callable[[str], "list[str] | Awaitable[list[str]]"]
"""参数构造函数：接收 session_id，返回完整参数列表（不含 bsk 自身路径）。

之所以要传函数而不是现成列表，是为了让"重建会话后用新 id 重新构造参数"
变得自然 —— 这是自动重建能正确工作的关键。
"""

BrowserProbe = Callable[[], Any]
"""可选的浏览器探测函数：返回 BrowserInstance（或它的列表 / instance_id 字符串）。

可以是同步函数也可以是协程函数，返回结果宽松解析。
"""


def _as_float(value: Any, default: float) -> float:
    """把配置里的任意值安全地转成 float。"""
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    """把配置里的任意值安全地转成 int。"""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any, default: str = "") -> str:
    """把配置里的任意值安全地转成去空白的字符串。"""
    if isinstance(value, str):
        return value.strip()
    return default


def _setting(settings: Any, name: str, default: Any) -> Any:
    """读一个配置项，缺属性 / 取值非法时回退到默认值。

    刻意用 ``getattr`` 而不是 ``settings.name``：``Settings`` 由另一路并行
    开发，字段名或存在性都可能在变，这里必须容错，不能因为对方少一个字段
    就让整个会话管理起不来。
    """
    if settings is None:
        return default
    return getattr(settings, name, default)


def _adopt(target: BskSession, fresh: BskSession) -> None:
    """把新建成功的会话字段原地写进旧对象。

    这样做的目的：``acquire()`` 返回的 ``BskSession`` 对象在同一个 key 上
    始终保持同一身份，自动重建之后调用方手里的引用不会变成陈旧副本。
    """
    target.session_id = fresh.session_id
    target.browser_instance_id = fresh.browser_instance_id
    target.agent_window_id = fresh.agent_window_id
    target.interaction = fresh.interaction
    target.uncertain = False
    """新会话是干净状态，不确定标记随之清除。"""


def _coerce_probe_result(value: Any) -> str:
    """从 ``browser_probe`` 的任意返回值里抠出一个 instance_id。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, BrowserInstance):
        # 无响应的浏览器不能选用（bsk 也会拒绝）。
        return "" if value.unresponsive else value.instance_id.strip()
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _coerce_probe_result(item)
            if found:
                return found
        return ""
    if isinstance(value, dict):
        return _coerce_probe_result(value.get("instance_id"))
    # 鸭子类型兜底：任何带 instance_id 属性的对象。
    return _as_str(getattr(value, "instance_id", None))


@dataclass(slots=True)
class _Entry:
    """一个 key 对应的会话槽位。

    锁和会话是分开的两件事：会话重建后 ``session`` 会换内容，
    但 ``lock`` 必须始终是同一把 —— 否则重建窗口里会漏进并发命令。
    """

    key: str
    session: BskSession
    lock: asyncio.Lock
    last_used: float
    """``time.monotonic()`` 时间戳，LRU 淘汰与空闲回收都用它。"""

    seq: int = 0
    """创建序号。``last_used`` 相同时用它做稳定的次级排序键。"""

    closed: bool = False
    """为 True 表示这个槽位已从管理器中摘除（正在/已经被 stop）。

    在这之后绝不允许再用它重建会话，否则会造出一个无人管理的僵尸会话。
    """

    coop_receipts: dict[int | None, CoopReceipt] = field(default_factory=dict)
    """按标签页缓存的 ``cooperate sync`` 凭证（``None`` 表示默认任务标签页）。"""

    bootstrap_blank: bool = True
    """是否仍处于未导航离开过的初始空白页（bsk >= 0.4.0 允许首次引导免凭证）。"""

    had_sync: bool = False
    """当前底层会话是否已至少完成过一次 ``cooperate sync``。"""

    force_strict_policy: bool = False
    """新版 CLI 搭配旧扩展（协议 < 1.8）时，需显式传 ``--policy strict``。"""


class SessionManager:
    """按 key 管理 bsk 会话的并发安全对象池。

    Args:
        runner: 子进程执行器。只用到 ``run_or_raise``。
        settings: 插件配置（``bsk/config.py`` 的 ``Settings``，或任何同名属性的对象）。
            只读这四个字段，且都用 ``getattr`` 兜底：
            ``max_sessions`` / ``idle_release_sec`` / ``browser_instance_id`` /
            ``command_timeout_sec``。
        browser_probe: 可选。当 ``settings.browser_instance_id`` 为空时，用它
            探测一个可用浏览器（``bsk browsers`` 的薄封装）。探测失败就退化成
            不传 ``--browser``，让 bsk 用默认浏览器。
        journal: 可选的持久化所有权记录（``bsk/journal.py``）。传了它，
            每建一个会话就落盘、每正常停一个就删记录，从而使
            :meth:`recover_orphans` 能在下一个进程里认出遗留会话。
            不传（None）时所有 journal 动作都变成无操作 —— 现有调用方
            与测试因此完全不受影响。
        stop_max_attempts: ``session stop`` 的最多尝试次数（含首次）。
            默认取模块常量 ``STOP_MAX_ATTEMPTS``。抽成参数只为测试能把
            次数与延迟调小，避免每个用例真的 sleep 半秒；生产代码不要传它。
        stop_retry_delay_sec: 两次 stop 之间的等待时长。默认 ``STOP_RETRY_DELAY_SEC``。
        stop_retry_budget_sec: 重试阶段的墙钟总预算。默认 ``STOP_RETRY_BUDGET_SEC``。
        stop_timeout_sec: 单次 stop 的超时。默认 ``STOP_TIMEOUT_SEC``。
        stop_total_budget_sec: 整次 ``_stop_session_id`` 的墙钟总上限。
            ``None``（默认）时按
            ``stop_timeout_sec + stop_attempt_overhead_sec + stop_retry_budget_sec``
            推导（生产值 37 秒），保证"首次尝试的正常最坏耗时"不被削减。
        stop_attempt_overhead_sec: 单次尝试超时之后 runner 还要花的清理时间。
            默认 ``STOP_ATTEMPT_OVERHEAD_SEC``（= 优雅取消宽限 + 收管道，17 秒）。
            测试用假 runner 时把它调成 0，因为假 runner 不做真实清理。
        stop_attempt_backstop_sec: 单次尝试的硬性墙钟兜底上限。``None``（默认）时
            按 ``stop_timeout_sec + 本开销 + 余量`` 自动推导。
            抽成参数同样只为测试能把兜底调小，不必真的等 30 秒。

    Attributes:
        _clock: ``time.monotonic`` 的接缝，单元测试可替换成假时钟来验证
            LRU 与空闲回收，避免测试里真的 sleep。生产代码不要动它。
            ⚠️ stop 的重试预算不用它（假时钟不会自己走，会把预算变成永不
            到期）；见 ``_stop_session_id`` 里的说明。
    """

    def __init__(
        self,
        runner: BskRunner,
        settings: "Settings | Any",
        *,
        browser_probe: BrowserProbe | None = None,
        journal: SessionJournal | None = None,
        stop_max_attempts: int = STOP_MAX_ATTEMPTS,
        stop_retry_delay_sec: float = STOP_RETRY_DELAY_SEC,
        stop_retry_budget_sec: float = STOP_RETRY_BUDGET_SEC,
        stop_timeout_sec: float = STOP_TIMEOUT_SEC,
        stop_total_budget_sec: float | None = None,
        stop_attempt_overhead_sec: float = STOP_ATTEMPT_OVERHEAD_SEC,
        stop_attempt_backstop_sec: float | None = None,
        logger: LoggerLike | None = None,
    ) -> None:
        self._runner = runner
        self._browser_probe = browser_probe
        self._journal = journal
        self._logger = logger or NULL_LOGGER

        # stop 重试的可调参数。只给测试用：生产路径一律用模块常量的默认值。
        # 非法值（<=0、非数字）一律回退到常量，避免调用方传 0 导致
        # "预算为 0 → 永远不重试"或"次数为 0 → 一次都不试"这种静默失效。
        attempts = _as_int(stop_max_attempts, STOP_MAX_ATTEMPTS)
        self._stop_max_attempts = attempts if attempts >= 1 else STOP_MAX_ATTEMPTS
        delay = _as_float(stop_retry_delay_sec, STOP_RETRY_DELAY_SEC)
        self._stop_retry_delay_sec = delay if delay >= 0 else STOP_RETRY_DELAY_SEC
        budget = _as_float(stop_retry_budget_sec, STOP_RETRY_BUDGET_SEC)
        self._stop_retry_budget_sec = budget if budget > 0 else STOP_RETRY_BUDGET_SEC
        timeout = _as_float(stop_timeout_sec, STOP_TIMEOUT_SEC)
        self._stop_timeout_sec = timeout if timeout > 0 else STOP_TIMEOUT_SEC
        # runner 超时后的清理开销：生产用 runner.py 的真实常量（17s），
        # 测试用假 runner 时传 0（假 runner 不做任何真实清理）。
        overhead = _as_float(stop_attempt_overhead_sec, STOP_ATTEMPT_OVERHEAD_SEC)
        self._stop_attempt_overhead_sec = (
            overhead if overhead >= 0 else STOP_ATTEMPT_OVERHEAD_SEC
        )
        # 整次调用的总上限：显式传值就用它（测试用），否则按"首次尝试的正常最坏
        # 耗时 + 重试预算"推导。首次那一份不做削减，否则等于掐断 runner 的
        # 清理流程（见 STOP_RETRY_BUDGET_SEC 的说明）。
        if stop_total_budget_sec is None:
            self._stop_total_budget_sec = (
                self._stop_timeout_sec
                + self._stop_attempt_overhead_sec
                + self._stop_retry_budget_sec
            )
        else:
            total = _as_float(stop_total_budget_sec, 0.0)
            self._stop_total_budget_sec = (
                total if total > 0 else self._stop_timeout_sec
            )
        # 墙钟兜底：显式传值就用它（测试用），否则按 runner 的理论最坏耗时推导。
        if stop_attempt_backstop_sec is None:
            self._stop_attempt_backstop_sec = (
                self._stop_timeout_sec
                + self._stop_attempt_overhead_sec
                + STOP_ATTEMPT_BACKSTOP_MARGIN_SEC
            )
        else:
            backstop = _as_float(stop_attempt_backstop_sec, 0.0)
            self._stop_attempt_backstop_sec = (
                backstop if backstop > 0 else self._stop_timeout_sec
            )
        # 兜底永远不该晚于总预算生效：否则"总耗时有界"就不再成立。
        self._stop_attempt_backstop_sec = min(
            self._stop_attempt_backstop_sec, self._stop_total_budget_sec
        )

        self._max_sessions = max(
            1, _as_int(_setting(settings, "max_sessions", DEFAULT_MAX_SESSIONS),
                       DEFAULT_MAX_SESSIONS)
        )
        idle = _as_float(
            _setting(settings, "idle_release_sec", DEFAULT_IDLE_RELEASE_SEC),
            DEFAULT_IDLE_RELEASE_SEC,
        )
        self._idle_release_sec = idle
        """<= 0 表示关闭自动回收（用户显式选择），而不是"立刻全回收"。"""

        self._browser_instance_id = _as_str(
            _setting(settings, "browser_instance_id", "")
        )
        self._command_timeout = _as_float(
            _setting(settings, "command_timeout_sec", DEFAULT_COMMAND_TIMEOUT_SEC),
            DEFAULT_COMMAND_TIMEOUT_SEC,
        )
        if self._command_timeout <= 0:
            self._command_timeout = DEFAULT_COMMAND_TIMEOUT_SEC
        self._start_timeout = max(START_TIMEOUT_FLOOR_SEC, self._command_timeout)

        # 可恢复启动（request_id 协议）。两个字段一起决定"这次要不要带令牌建会话"：
        #
        #   _enable_request_id：用户配置。关掉它 = 完全回到旧行为（少两条命令）。
        #   _request_protocol：能力探测结果，**每进程只探一次**（None = 还没探）。
        #
        # 拆成两个是有意的：配置关掉与 bsk 不支持都会退回旧行为，但原因不同，
        # 日志与计数器也必须能区分开（排查"为什么没有可恢复启动"时全靠它）。
        self._enable_request_id = bool(
            _setting(settings, "enable_request_id", True)
        )
        self._request_protocol: bool | None = None
        # bsk 0.4.x / 0.5.0 协作控制协议能力探测结果（每进程只探一次；None = 尚未探）。
        self._coop_capability: CooperationCapability | None = None
        # bsk >= 0.7.x 冷启动单条 ``bsk open --scope ...`` 能力缓存（None = 未观测到不支持）。
        self._cold_open_supported: bool | None = None

        self._entries: dict[str, _Entry] = {}
        self._registry_lock = asyncio.Lock()
        """只保护 ``_entries`` 字典的增删（内部不含长 await），
        与 per-key 的会话锁是两把不同的锁，别混用。"""

        self._seq = 0
        self._closed = False
        self._clock: Callable[[], float] = time.monotonic

        self._counters: dict[str, int] = {
            "started": 0,
            "rebuilt": 0,
            "stopped": 0,
            "stop_failed": 0,
            "busy_retries": 0,
            "evicted": 0,
            "reaped": 0,
            "uncertain_blocks": 0,
            "not_found_rebuilds": 0,
            # --- stop 重试的可观测性（见 _stop_session_id）---
            #
            # stop_retries：实际发生的 stop 重试次数（不含首次尝试）。
            #     用来诊断"瞬时故障有多常见"。
            # stop_recovered：靠重试才停成功的次数。这是本次修复直接救回来的
            #     会话数 —— 它 > 0 就说明旧代码会在这里泄漏一个浏览器窗口。
            # stop_retry_budget_skips：因重试预算耗尽而主动放弃剩余重试的次数
            #     （不是失败，是止损）。
            "stop_retries": 0,
            "stop_recovered": 0,
            "stop_retry_budget_skips": 0,
            # --- 可恢复启动的可观测性（见 _start_into / _recover_by_request）---
            #
            # request_protocol_unsupported：bsk 不支持 session request（老版本）。
            # request_protocol_disabled：用户把 enable_request_id 关掉了。
            #     上面两个都只是"退回旧行为"，不是错误。
            # request_write_ahead_failed：令牌写不进 journal → 这次不带令牌启动。
            # request_start_failed：带着令牌的 start 失败了（回执丢失的高危时刻）。
            # request_cancelled：start 被 bsk 回复 cancelled（刻意抑制，不重试）。
            # request_claim_failed：start 成功但 claim 失败。
            # request_orphans_cancelled：recover_orphans 里靠令牌回收掉的遗留请求。
            "request_protocol_unsupported": 0,
            "request_protocol_disabled": 0,
            "request_write_ahead_failed": 0,
            "request_start_failed": 0,
            "request_cancelled": 0,
            "request_claim_failed": 0,
            "request_orphans_cancelled": 0,
            # --- 协作控制协议（bsk >= 0.4.0 / 0.5.0）的可观测性 ---
            "coop_syncs": 0,
            "coop_retries": 0,
        }
        self._recent_stop_errors: list[str] = []

    # ------------------------------------------------------------------
    # 公开 API
    # ------------------------------------------------------------------

    def has_live_session(self, key: str) -> bool:
        """判断指定 key 当前是否已有存活会话（纯内存检查，不拉起子进程）。"""
        entry = self._entries.get(key)
        return entry is not None and not entry.closed and entry.session.is_valid()

    @staticmethod
    def _new_open_scope(key: str) -> str:
        """为冷启动 ``bsk open`` 生成进程+槽位+随机唯一隔离的 ``--scope``，严禁回落宿主机默认作用域。"""
        key_hash = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:12]
        return f"astrbot-{os.getpid()}-{key_hash}-{uuid.uuid4().hex[:8]}"

    def _is_session_id_owned_by_other(
        self, session_id: str, *, exclude_entry: _Entry
    ) -> bool:
        """校验 ``session_id`` 是否已被当前管理器中其他存活槽位占用，防极端复用碰撞串话。"""
        if not session_id:
            return False
        return any(
            other is not exclude_entry
            and not other.closed
            and other.session.session_id == session_id
            for other in self._entries.values()
        )

    @staticmethod
    def _is_cold_open_unsupported_error(exc: BskError) -> bool:
        """判断冷启动 ``bsk open --scope`` 是否在未导航前就因旧版 CLI 不支持参数而被拒绝。"""
        if isinstance(exc, (BskOutcomeUnknown, BskSessionGone, BskSessionBusy)):
            return False
        if exc.reason in OUTCOME_UNKNOWN_REASONS:
            return False
        for node in SessionManager._error_payload_nodes(exc):
            if (
                node.get("session_id")
                or node.get("final_url")
                or node.get("url")
                or node.get("observation")
                or node.get("tab_id") is not None
            ):
                return False
        if exc.code == CODE_UNSUPPORTED or exc.reason == "unsupported_feature":
            return True
        combined = f"{exc.message}\n{exc.friendly}\n{getattr(exc, 'stderr', '')}".lower()
        return (
            "unexpected argument '--scope'" in combined
            or "found argument '--scope'" in combined
            or ("--session" in combined and "required" in combined)
            or "unrecognized subcommand 'open'" in combined
        )

    async def _enrich_agent_window_id(self, session: BskSession) -> None:
        """冷启动 ``bsk open`` 省略 ``agent_window_id`` 时轻量补查，保障崩溃恢复 ``recover_orphans`` 精确比对。"""
        if not session.is_valid() or session.agent_window_id > 0:
            return
        try:
            res = await self._runner.run(["session", "list", "--json"], timeout=3.0)
            if res.ok and res.data is not None:
                items = (
                    res.data
                    if isinstance(res.data, list)
                    else (res.data.get("sessions") if isinstance(res.data, dict) else None)
                )
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        if str(item.get("session_id") or "").strip() != session.session_id:
                            continue
                        raw_wid = item.get("agent_window_id")
                        if isinstance(raw_wid, int) and not isinstance(raw_wid, bool) and raw_wid > 0:
                            session.agent_window_id = raw_wid
                            return
        except Exception:  # noqa: BLE001 - 补查绝不阻断主路径
            pass
        if session.agent_window_id <= 0:
            self._logger.warning(
                "冷启动 bsk open 返回的会话 %s 未含 agent_window_id（0），崩溃恢复时将无法按窗口 ID 精确比对。",
                session.session_id,
            )

    async def open_with_session(
        self,
        key: str,
        url: str,
        *,
        open_args: Sequence[str] = (),
        cold_args: Sequence[str] = (),
        browser: str = "",
        focus: bool = False,
        allow_cold_start: bool = True,
        timeout: float | None = None,
    ) -> tuple[BskSession | None, BskResult | None]:
        """单次子进程优化入口：合并冷启动建会 + 导航 + 紧凑同步（``bsk open``）。

        - 若 ``key`` 已有存活会话：直接执行 ``bsk open <url> --session <sid> ...``（1 次子进程），
          并完整保留与 :meth:`execute` 对齐的 ``BskOutcomeUnknown`` 写保护、``BskSessionBusy`` 重试、
          协作错误凭证清理与 ``BskSessionGone`` 旧 journal 清理；
        - 若 ``key`` 尚无会话（且 ``allow_cold_start=True``）：携带进程+槽位唯一隔离的 ``--scope``
          以单条 ``bsk open <url> --scope <scope> ... --json`` 一步建会并打开网页，校验无跨槽位
          ``session_id`` 碰撞后写入槽位、落盘 journal 并缓存协作凭证；
        - 若热会话失活但调用方需要 ``session start`` 专属参数（如控制条徽章）或底层 bsk 不支持冷启动
          ``open --scope``，返回 ``(None, result_or_none)`` 由调用方平滑回退到 ``acquire() + open --session``；
          若底层已实际完成导航却缺失 ``session_id``，直接抛出协议错误绝不二次打开同一 URL。
        """
        self._ensure_open()
        effective_timeout = (
            float(timeout) if timeout is not None else self._command_timeout
        )
        extra = [str(item) for item in open_args]
        cold_extra = [str(item) for item in cold_args]

        async with self._locked_entry(key) as entry:
            if entry.session.is_valid():
                if entry.session.uncertain:
                    self._counters["uncertain_blocks"] += 1
                    raise self._uncertain_error(entry.session)
                self._touch(entry)

                for attempt in range(1, MAX_ATTEMPTS + 1):
                    sid = entry.session.session_id
                    raw_argv = ["open", url, *extra, "--session", sid, "--json"]
                    coop_mode = classify_command_coop(raw_argv)
                    used_receipt: CoopReceipt | None = None
                    used_bootstrap = False
                    prev_receipt = entry.coop_receipts.get(None)
                    prev_policy = prev_receipt.control_policy if prev_receipt is not None else ""
                    try:
                        effective_argv, used_receipt, used_bootstrap = (
                            await self._prepare_coop_args(
                                entry,
                                raw_argv,
                                mode=coop_mode,
                                tab_id=None,
                                timeout=effective_timeout,
                            )
                        )
                        result = await self._runner.run_or_raise(
                            effective_argv, timeout=effective_timeout
                        )
                    except BskOutcomeUnknown as exc:
                        self._invalidate_tab_receipt(entry, None)
                        self._mark_uncertain(entry, f"命令结果未知：{exc.message}")
                        raise
                    except BskError as exc:
                        if exc.reason in OUTCOME_UNKNOWN_REASONS:
                            self._invalidate_tab_receipt(entry, None)
                            self._mark_uncertain(entry, f"命令结果未知：{exc.message}")
                            raise

                        if isinstance(exc, BskSessionBusy):
                            if attempt >= MAX_ATTEMPTS:
                                raise
                            self._counters["busy_retries"] += 1
                            await asyncio.sleep(BUSY_RETRY_DELAY_SEC)
                            continue

                        if isinstance(exc, BskSessionGone):
                            if entry.closed:
                                raise
                            self._counters["not_found_rebuilds"] += 1
                            old_sid = entry.session.session_id
                            entry.session.session_id = ""
                            self._reset_coop_state(entry)
                            if old_sid:
                                self._journal_remove(old_sid)
                            if not allow_cold_start or self._cold_open_supported is False:
                                return None, None
                            break

                        self._handle_coop_error(
                            entry,
                            exc,
                            tab_id=None,
                            used_receipt=used_receipt,
                            used_bootstrap=used_bootstrap,
                        )
                        if isinstance(exc.data, dict) and (
                            isinstance(exc.data.get("post"), dict)
                            or isinstance(exc.data.get("sync"), dict)
                        ):
                            self._ingest_response_receipt(
                                entry,
                                exc.data,
                                requested_tab_id=None,
                                raw_args=raw_argv,
                                fallback_policy=prev_policy,
                            )
                        raise
                    else:
                        self._invalidate_tab_receipt(entry, None)
                        self._ingest_response_receipt(
                            entry,
                            result.data,
                            requested_tab_id=None,
                            raw_args=raw_argv,
                            fallback_policy=prev_policy,
                        )
                        entry.had_sync = True
                        entry.bootstrap_blank = False
                        self._touch(entry)
                        return entry.session, result

            if not allow_cold_start or self._cold_open_supported is False:
                return None, None

            # 冷启动单次 bsk open：强制携带进程+槽位唯一 --scope，杜绝多会话串话与劫持外部默认作用域。
            resolved_browser = (browser or "").strip() or await self._resolve_browser_instance()
            scope = self._new_open_scope(key)
            cold_argv = ["open", url, "--scope", scope]
            cold_argv.append("--focus" if focus else "--no-focus")
            if resolved_browser:
                cold_argv += ["--browser", resolved_browser]
            if cold_extra:
                cold_argv += cold_extra
            cold_argv += [*extra, "--json"]

            try:
                result = await self._runner.run_or_raise(
                    cold_argv, timeout=max(effective_timeout, self._start_timeout)
                )
            except BskError as exc:
                # 若失败载荷（含真实 bsk 0.7.1 导航超时嵌套 data.session_id）已携带新建出的 session_id，
                # 立即纳管落盘（防孤儿窗口），必要时标 uncertain。
                partial: BskSession | None = None
                for node in self._error_payload_nodes(exc):
                    candidate_sess = BskSession.from_json(node)
                    if candidate_sess.is_valid():
                        partial = candidate_sess
                        break
                if partial is not None and not self._is_session_id_owned_by_other(
                    partial.session_id, exclude_entry=entry
                ):
                    if not partial.browser_instance_id and resolved_browser:
                        partial.browser_instance_id = resolved_browser
                    if partial.agent_window_id <= 0:
                        await self._enrich_agent_window_id(partial)
                    self._journal_add(partial)
                    if entry.closed:
                        with contextlib.suppress(Exception):
                            await self._stop_session_id(partial.session_id)
                    else:
                        _adopt(entry.session, partial)
                        self._reset_coop_state(entry)
                        entry.last_used = self._clock()
                        self._counters["started"] += 1
                        if isinstance(exc, BskOutcomeUnknown) or (
                            exc.reason in OUTCOME_UNKNOWN_REASONS
                        ):
                            self._invalidate_tab_receipt(entry, None)
                            self._mark_uncertain(entry, f"命令结果未知：{exc.message}")
                    raise
                if self._is_cold_open_unsupported_error(exc):
                    self._cold_open_supported = False
                    return None, None
                raise

            data = result.data if isinstance(result.data, dict) else {}
            fresh = BskSession.from_json(data)
            if not fresh.is_valid():
                # 严防二次打开：若回执已显示发生导航（url/observation/tab_id）却缺失 session_id，
                # 绝不能回退再去执行一次 open <url>（可能重复提交/扣费并泄漏首次窗口）。
                if any(
                    data.get(field)
                    for field in ("final_url", "url", "observation", "tab_id", "post", "sync")
                ):
                    self._cold_open_supported = False
                    raise BskProtocolError(
                        "bsk open 已返回页面结果但缺少 session_id，已阻止二次打开以防重复提交",
                        friendly="浏览器打开网页后未返回会话标识，为避免重复访问已中止重试，请先检查当前浏览器窗口。",
                        code="bad_session_payload",
                        exit_code=result.exit_code,
                    )
                return None, result

            if self._is_session_id_owned_by_other(
                fresh.session_id, exclude_entry=entry
            ):
                raise BskProtocolError(
                    f"bsk open 返回了已被其他会话占用的 session_id={fresh.session_id}",
                    friendly="检测到浏览器会话标识冲突，已拦截以防跨会话串话，请重试本次操作。",
                    code="session_scope_collision",
                    exit_code=result.exit_code,
                )

            if not fresh.browser_instance_id and resolved_browser:
                fresh.browser_instance_id = resolved_browser
            if fresh.agent_window_id <= 0:
                await self._enrich_agent_window_id(fresh)
            self._journal_add(fresh)
            if entry.closed:
                with contextlib.suppress(Exception):
                    await self._stop_session_id(fresh.session_id)
                raise BskError(
                    f"会话槽位 {entry.key} 在打开网页期间被释放",
                    friendly="浏览器会话已被释放，请重新发起这次操作。",
                    code="session_released",
                )

            _adopt(entry.session, fresh)
            self._reset_coop_state(entry)
            self._ingest_response_receipt(
                entry, data, requested_tab_id=None, raw_args=cold_argv
            )
            entry.had_sync = True
            entry.bootstrap_blank = False
            entry.last_used = self._clock()
            self._counters["started"] += 1
            return entry.session, result

    async def acquire(self, key: str, *, start_args: Sequence[str] = ()) -> BskSession:
        """获取（必要时创建）某个 key 的会话。

        同一 key 并发调用只会 ``start`` 一次（其余协程等待并复用），
        返回的也是同一个对象。

        Args:
            key: 会话键。
            start_args: 仅在该 key **需要新建会话**时，追加到 ``session start``
                后面的额外参数（如 ``--width``/``--height``）。
                **已有会话时完全忽略** —— 窗口尺寸只在建会话那一刻有意义。

        Note:
            返回值主要用于读取 ``session_id`` / ``agent_window_id``，
            或者用来判断 ``uncertain``。真正的命令执行请走 ``execute()``。

        Note:
            ``start_args`` 是**按调用栈传递**的普通参数，不是任何形式的全局/
            实例状态：并发地给不同 key 建会话时，各自的参数只落在各自那条
            ``session start`` 上，绝无串味。同时，会话失效后的自动重建
            （``_restart`` → ``_start_into``）**不带** ``start_args`` ——
            重建是为了把会话恢复回来，不是为了改窗口尺寸；把一个过期的
            尺寸参数重放到重建命令上，只会让"恢复"变成一次意外的改尺寸。
        """
        self._ensure_open()
        extra = tuple(str(item) for item in start_args)
        async with self._locked_entry(key) as entry:
            await self._ensure_session(entry, start_args=extra)
            self._touch(entry)
            return entry.session

    async def execute(
        self,
        key: str,
        args_builder: ArgsBuilder,
        *,
        timeout: float | None = None,
        allow_uncertain: bool = False,
    ) -> BskResult:
        """核心方法：带上会话 id 执行一条 bsk 命令。

        自动处理：per-key 加锁（同 key 串行）、会话失效时重建、``session_busy``
        短暂重试、``outcome_unknown`` 标记不确定态。任何情况下都只重试一次。

        Args:
            key: 业务键（umo 等）。
            args_builder: 接收 ``session_id`` 返回完整参数列表的可调用对象，
                例如 ``lambda sid: ["observe", "--session", sid, "--json"]``。
                可以是协程函数（返回值会被 await）。
                用函数而不是现成列表，是为了重建会话后能用新的 session_id
                重新构造参数。
            timeout: 超时秒数；None 时用 ``settings.command_timeout_sec``。
            allow_uncertain: 显式声明"这是只读动作"，允许在会话处于不确定态时
                继续执行（例如 observe、截图）。写/点击类动作绝对不要传 True。

        Returns:
            成功的 ``BskResult``。

        Raises:
            BskOutcomeUnknown: 会话不确定态被拒；或命令本身结果未知（此时会话已被
                标记为 uncertain，后续动作都会被拒绝）。
            BskSessionGone: 会话失效且重建后仍然失效（重试已用尽）。
            BskSessionBusy: 会话一直忙（重试已用尽）。
            BskError: 其他 bsk 错误，``friendly`` 可直接给用户/模型看。
        """
        self._ensure_open()
        effective_timeout = (
            float(timeout) if timeout is not None else self._command_timeout
        )

        async with self._locked_entry(key) as entry:
            await self._ensure_session(entry)
            self._touch(entry)

            if entry.session.uncertain and not allow_uncertain:
                self._counters["uncertain_blocks"] += 1
                raise self._uncertain_error(entry.session)

            # 重试次数硬上限 = MAX_ATTEMPTS(2)，即"首次 + 重试一次"。
            #   循环体里的每个分支要么 return、要么 continue（消耗掉下一次机会）、
            #   要么 raise，所以不存在无限重试的可能。
            for attempt in range(1, MAX_ATTEMPTS + 1):
                raw_args = await self._build_args(args_builder, entry.session.session_id)
                coop_mode = classify_command_coop(raw_args)
                target_tab = extract_target_tab_id(raw_args)
                used_receipt: CoopReceipt | None = None
                used_bootstrap = False
                effective_mode = coop_mode
                try:
                    effective_args, used_receipt, used_bootstrap = (
                        await self._prepare_coop_args(
                            entry,
                            raw_args,
                            mode=coop_mode,
                            tab_id=target_tab,
                            timeout=effective_timeout,
                        )
                    )
                    if (
                        self._coop_capability is not None
                        and self._coop_capability.supports_relaxed_unshared
                    ):
                        effective_mode = classify_command_coop(
                            raw_args, relaxed_unshared=True
                        )
                    result = await self._runner.run_or_raise(
                        effective_args, timeout=effective_timeout
                    )
                except BskOutcomeUnknown as exc:
                    # 动作可能已经生效，绝不重试；标记后让异常冒出去。
                    self._invalidate_tab_receipt(entry, target_tab)
                    self._mark_uncertain(entry, f"命令结果未知：{exc.message}")
                    raise
                except BskError as exc:
                    # classify() 已把 data.reason 归到 BskOutcomeUnknown，
                    # 这里再兜一层：任何带 outcome_unknown reason 的错误都按
                    # 不可重试处理，防止上游改了分类逻辑就悄悄退化成重试。
                    if exc.reason in OUTCOME_UNKNOWN_REASONS:
                        self._invalidate_tab_receipt(entry, target_tab)
                        self._mark_uncertain(entry, f"命令结果未知：{exc.message}")
                        raise

                    if isinstance(exc, BskSessionGone):
                        if attempt >= MAX_ATTEMPTS or entry.closed:
                            # entry.closed：槽位已被 release/reap 摘走，
                            # 此时重建会造出无人管理的僵尸会话，必须放弃。
                            raise
                        # 用失败触发重建：不先 stop 旧会话（bsk 已确认它不存在），
                        #   再由下一轮用新的 session_id 重新构造参数。
                        self._counters["not_found_rebuilds"] += 1
                        await self._restart(entry, stop_old=False)
                        self._logger.info(
                            "会话 %s 已失效，已重建为 %s，重试一次",
                            key,
                            entry.session.session_id,
                        )
                        continue

                    if isinstance(exc, BskSessionBusy):
                        if attempt >= MAX_ATTEMPTS:
                            raise
                        self._counters["busy_retries"] += 1
                        await asyncio.sleep(BUSY_RETRY_DELAY_SEC)
                        continue

                    self._handle_coop_error(
                        entry,
                        exc,
                        tab_id=target_tab,
                        used_receipt=used_receipt,
                        used_bootstrap=used_bootstrap,
                    )
                    if isinstance(exc.data, dict) and (
                        isinstance(exc.data.get("post"), dict)
                        or isinstance(exc.data.get("sync"), dict)
                    ):
                        self._ingest_response_receipt(
                            entry,
                            exc.data,
                            requested_tab_id=target_tab,
                            raw_args=raw_args,
                        )
                    # 只读型严格动作（目前仅 screenshot --full-page）遇到过期观察凭证时，
                    # 无页面写副作用，清掉旧凭证并在下一轮自动重同步重试一次。
                    if (
                        attempt < MAX_ATTEMPTS
                        and allow_uncertain
                        and is_readonly_strict_command(raw_args)
                        and exc.code == CODE_PERMISSION_DENIED
                        and exc.reason in COOPERATION_READONLY_RETRY_REASONS
                        and not entry.closed
                    ):
                        self._invalidate_tab_receipt(entry, target_tab)
                        self._counters["coop_retries"] += 1
                        continue

                    raise

                prev_receipt = entry.coop_receipts.get(target_tab) or entry.coop_receipts.get(None)
                prev_policy = prev_receipt.control_policy if prev_receipt is not None else ""
                self._record_coop_success(
                    entry,
                    raw_args,
                    mode=effective_mode,
                    tab_id=target_tab,
                    used_receipt=used_receipt,
                )
                self._ingest_response_receipt(
                    entry,
                    result.data,
                    requested_tab_id=target_tab,
                    raw_args=raw_args,
                    fallback_policy=prev_policy,
                )
                self._touch(entry)
                return result

            # 循环必然以 return 或 raise 结束，正常走不到这里。
            raise AssertionError("unreachable")  # pragma: no cover

    async def cooperation_capability(self) -> CooperationCapability:
        """探测当前 bsk CLI 是否支持协作控制协议（每进程只探测一次）。"""
        if self._coop_capability is None:
            self._coop_capability = await self._probe_cooperation_protocol()
            if self._coop_capability.supported:
                self._logger.debug(
                    "bsk 支持协作控制协议（observation=%s, settle=%s, policy=%s）",
                    self._coop_capability.supports_observation,
                    self._coop_capability.supports_settle,
                    self._coop_capability.supports_policy,
                )
        return self._coop_capability

    def has_valid_coop_context(self, key: str, tab_id: int | None = None) -> bool:
        """本地是否已为该会话的目标标签页缓存了有效控制凭证（纯内存判断，不跑子进程）。"""
        entry = self._entries.get(key)
        if entry is None or entry.closed:
            return False
        receipt = entry.coop_receipts.get(tab_id)
        return receipt is not None and receipt.has_valid_context()

    def mark_uncertain(self, key: str, reason: str = "") -> bool:
        """显式将指定会话标记为不确定写保护态（例如 plan/step 返回 effect_state=unknown）。"""
        entry = self._entries.get(key)
        if entry is None or entry.closed:
            return False
        self._mark_uncertain(entry, reason or "命令返回未知副作用状态（effect_state=unknown）")
        return True

    def clear_uncertain(self, key: str) -> bool:
        """在 ``bsk ledger resolve`` 成功核销后解除该会话本地的不确定写保护。"""
        entry = self._entries.get(key)
        if entry is None or entry.closed or not entry.session.uncertain:
            return False
        entry.session.uncertain = False
        self._logger.info("已解除会话 %s 的不确定写保护状态", key)
        return True

    def _ingest_response_receipt(
        self,
        entry: _Entry,
        data: Any,
        *,
        requested_tab_id: int | None = None,
        raw_args: Sequence[str] | None = None,
        fallback_policy: str = "",
    ) -> None:
        """若命令返回（如 ``bsk open`` / ``bsk sync`` / ``bsk plan`` / ``bsk step``）自带新凭证，顺手更新本地缓存。"""
        if not isinstance(data, dict):
            return
        candidate: Any = data
        if "context_id" not in data and "ctx" not in data:
            if isinstance(data.get("post"), dict):
                candidate = data["post"]
            elif isinstance(data.get("sync"), dict):
                candidate = data["sync"]
        if not isinstance(candidate, dict):
            return

        explicit_strict = bool(
            raw_args
            and (
                "--policy=strict" in raw_args
                or any(
                    raw_args[i] == "--policy"
                    and i + 1 < len(raw_args)
                    and str(raw_args[i + 1]).strip().lower() == "strict"
                    for i in range(len(raw_args))
                )
            )
        )
        cap_known_no_policy = (
            self._coop_capability is not None
            and not self._coop_capability.supports_policy
        )
        default_policy = ""
        if explicit_strict or entry.force_strict_policy:
            default_policy = "strict"
        elif not cap_known_no_policy:
            existing = entry.coop_receipts.get(requested_tab_id) or entry.coop_receipts.get(None)
            inherited_policy = (
                existing.control_policy
                if (existing is not None and existing.control_policy)
                else fallback_policy
            )
            if inherited_policy:
                default_policy = inherited_policy
            elif (
                (self._coop_capability is not None and self._coop_capability.supports_policy)
                or (isinstance(candidate.get("ctx"), str) and bool(candidate["ctx"].strip()))
                or (raw_args and str(raw_args[0]) in ("open", "sync", "step", "plan"))
            ):
                default_policy = "target"

        receipt = CoopReceipt.from_sync_json(candidate, default_policy=default_policy)
        if receipt is not None:
            self._store_receipt(entry, receipt, requested_tab_id=requested_tab_id)
            entry.had_sync = True
            entry.bootstrap_blank = False

    async def wait_cooperation(
        self,
        key: str,
        *,
        tab_id: int | None = None,
        timeout_ms: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """执行 ``bsk cooperate wait --json`` 等待人工交还控制权并刷新本地凭证。"""
        self._ensure_open()
        cap = await self.cooperation_capability()
        if not cap.supported:
            raise BskError(
                "当前 bsk 版本不支持 cooperate wait",
                friendly="当前本机 bsk 版本过旧，不支持等待人工交还控制权（cooperate wait）。请执行 `bsk update --yes` 升级后再试。",
                code="unsupported_feature",
                reason="unsupported_feature",
            )
        clamped_ms = (
            max(100, min(25000, int(timeout_ms)))
            if timeout_ms is not None
            else None
        )
        effective_timeout = (
            float(timeout)
            if timeout is not None
            else max(self._command_timeout, ((clamped_ms or 10000) / 1000.0) + 10.0)
        )

        def _build(sid: str) -> list[str]:
            cmd = ["cooperate", "wait"]
            if tab_id is not None:
                cmd += ["--tab-id", str(int(tab_id))]
            if clamped_ms is not None:
                cmd += ["--timeout-ms", str(clamped_ms)]
            return [*cmd, "--session", sid, "--json"]

        res = await self.execute(
            key,
            _build,
            timeout=effective_timeout,
            allow_uncertain=True,
        )
        return res.data if isinstance(res.data, dict) else {}

    async def sync_cooperation(
        self,
        key: str,
        *,
        tab_id: int | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """执行 ``bsk cooperate sync --json`` 并缓存颁发的 ``context_id`` / 顶层 ``observation_id``。

        老版本 bsk（<= 0.3.3）不支持协作协议时直接返回 ``None``，调用方按原路径继续。

        Returns:
            ``cooperate sync --json`` 的原始字典载荷；老 bsk 不支持时返回 ``None``。
        """
        self._ensure_open()
        cap = await self.cooperation_capability()
        if not cap.supported:
            return None

        effective_timeout = (
            float(timeout) if timeout is not None else self._command_timeout
        )
        async with self._locked_entry(key) as entry:
            await self._ensure_session(entry)
            self._touch(entry)

            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    _, data = await self._sync_entry_cooperation(
                        entry,
                        cap,
                        tab_id=tab_id,
                        max_tokens=max_tokens,
                        timeout=effective_timeout,
                    )
                except BskSessionGone:
                    if attempt >= MAX_ATTEMPTS or entry.closed:
                        raise
                    self._counters["not_found_rebuilds"] += 1
                    await self._restart(entry, stop_old=False)
                    self._logger.info(
                        "会话 %s 在协作同步时失效，已重建为 %s，重试一次",
                        key,
                        entry.session.session_id,
                    )
                    continue
                except BskSessionBusy:
                    if attempt >= MAX_ATTEMPTS:
                        raise
                    self._counters["busy_retries"] += 1
                    await asyncio.sleep(BUSY_RETRY_DELAY_SEC)
                    continue

                self._touch(entry)
                return data

            raise AssertionError("unreachable")  # pragma: no cover

    async def release(self, key: str) -> bool:
        """显式关闭并移除某个 key 的会话。

        会先等在飞的命令结束（最多 ``RELEASE_WAIT_SEC`` 秒），再发
        ``session stop <id>``（位置参数，唯一例外，绝不用 ``--all``）。

        Returns:
            True 表示这个 key 原本有会话，且已确认在 bsk 侧不再存活
            （显式 stop 成功，或 bsk 回 ``not_found`` 说明早已被回收）。
            False 表示原本就没有会话记录，或 stop 因其他原因失败 ——
            无论哪种，本地记录都已删除，stop 失败原因见 ``stats()``。

        Note:
            本方法不会抛异常（terminate 路径不能被它打断）。
        """
        entry = self._entries.pop(key, None)
        if entry is None:
            return False
        entry.closed = True
        try:
            await self._wait_idle(entry, RELEASE_WAIT_SEC)
            return await self._stop_entry(entry)
        except Exception as exc:  # noqa: BLE001 - 清理路径必须吞掉一切
            self._logger.warning("释放会话 %s 时出现意外错误：%r", key, exc)
            self._record_stop_error(f"{key}: {exc!r}")
            return False

    async def release_all(self) -> int:
        """关闭所有会话，返回成功关闭的数量。``terminate()`` 用。

        先一次性把本地记录全部摘除（只做同步操作，不给并发留窗口），
        再并发 stop。任何一个 stop 失败都不影响其他会话的清理，也不会抛异常。

        时间上界（``terminate()`` 绝不能被拖住，这是硬要求）：
        :meth:`_shutdown_entries` 用 ``asyncio.gather`` 并发停所有会话，
        所以总耗时 ≈ 单个会话的最坏耗时，而不是会话数 × 单次耗时。
        单个会话的最坏耗时又有明确上界：

            RELEASE_WAIT_SEC（等在飞命令，5s）
          + STOP_TIMEOUT_SEC + STOP_RETRY_BUDGET_SEC（stop 含重试，15 + 5s）

        这个上界不随会话数增长。相比加重试之前（单个会话 5 + 15s），
        这里多出的只有 5 秒重试预算 —— 换来的是"不再泄漏用户桌面上的浏览器窗口"，
        而实测那条瞬时故障是毫秒级返回的，实际上根本用不到这 5 秒。
        """
        entries: list[_Entry] = []
        for key in list(self._entries.keys()):
            entry = self._entries.pop(key, None)
            if entry is not None:
                entry.closed = True
                entries.append(entry)
        if not entries:
            return 0
        return await self._shutdown_entries(entries)

    async def reap_idle(self) -> int:
        """回收空闲超时的会话，返回回收数量。由 ``main.py`` 的后台任务定期调用。

        判定用 ``self._clock() - entry.last_used >= idle_release_sec``。
        正在执行命令的会话（锁被持有）不算空闲，跳过不回收 —— 否则会打断
        一个正在跑的长命令（例如全页截图）。

        Note:
            ``idle_release_sec <= 0`` 表示用户关闭了自动回收，直接返回 0。
        """
        if self._idle_release_sec <= 0 or not self._entries:
            return 0

        now = self._clock()
        victims: list[_Entry] = []
        for key in list(self._entries.keys()):
            entry = self._entries.get(key)
            if entry is None or entry.lock.locked():
                continue
            if now - entry.last_used >= self._idle_release_sec:
                popped = self._entries.pop(key, None)
                if popped is not None:
                    popped.closed = True
                    victims.append(popped)

        if not victims:
            return 0
        count = await self._shutdown_entries(victims)
        self._counters["reaped"] += count
        self._logger.info("空闲回收了 %d 个浏览器会话", count)
        return count

    async def recover_orphans(self) -> int:
        """清理上一次进程遗留的、仍然活着的自己的会话。

        场景：AstrBot 被强杀（任务管理器结束进程 / 崩溃 / 断电）时 ``terminate()``
        不会执行，而 bsk daemon 的生命周期独立于 AstrBot —— 它和那些会话都还活着，
        用户桌面上于是留着没人管的浏览器窗口。本方法在下次 ``initialize()`` 时
        按 journal 里的记录把它们收干净。

        算法（每一步都是"只停自己的"）：

        1. 读 journal；空就直接返回 0（绝大多数启动走这条路，零额外开销）；
        2. ``bsk session list --json`` 拿当前活着的会话；
        3. 逐条比对：``session_id`` 与 ``agent_window_id`` 都匹配才停；
        4. 清空 journal。

        绝不用 ``bsk session stop --all``：那会连带停掉别的程序
        （用户自己的 DSH、他们的另一个 AI 工具）创建的会话。这里只按精确 id 停。

        为什么要比对 ``agent_window_id``：``session_id`` 只有 4 个小写字母
        （26^4 ≈ 45.7 万空间），存在碰撞可能 —— 我们记录的 ``mnaa`` 已经过期，
        之后另一个程序也建了一个 ``mnaa``。此时仅凭 session_id 匹配就会误停别人的
        会话。``agent_window_id`` 是另一扇窗口的编号，数值空间大得多，两者同时
        相同才足以认定"这就是我们上次留下的那个"。

        Note:
            - 绝不抛异常：它在插件启动路径上跑，抛异常会让插件加载失败；
            - daemon 没在跑（``session list`` 失败）时不算错误：daemon 都没了，
              会话自然也没了，直接清空 journal 即可；
            - 停不掉某条会话时不阻止 journal 清空 —— 下一次启动还会再试一次
              也没有意义（那条记录对应的进程已经死了，反复重试只会拖慢启动）。

        Returns:
            实际清理掉的会话数量。
        """
        journal = self._journal
        if journal is None:
            return 0

        try:
            recorded = journal.load()
        except Exception as exc:  # noqa: BLE001 - journal 自身已经吞异常，这里再兜一层
            self._logger.debug("读取会话 journal 失败（忽略）：%r", exc)
            return 0

        if not recorded:
            return 0

        # --- 第一轮：按令牌回收（老路径结构上覆盖不到的那一类）---
        # 必须在 _list_live_sessions() 之前：只有令牌、没有 session_id 的记录
        # 靠下面的 session_id 比对永远匹配不上。
        recorded, token_stopped = await self._recover_by_request(recorded)

        # --- 问 daemon 现在有哪些会话 ---
        try:
            live = await self._list_live_sessions()
        except Exception as exc:  # noqa: BLE001
            # 包括"daemon 没在跑"：那不是错误，会话自然也随着 daemon 一起没了。
            self._logger.debug("session list 失败，跳过孤儿会话恢复：%r", exc)
            live = None

        if live is None:
            self._journal_clear()
            return token_stopped

        # --- 逐条比对，只停自己的 ---
        stopped = token_stopped
        skipped = 0
        for entry in recorded:
            matches = live.get(entry.session_id)
            if matches is None or entry.agent_window_id not in matches:
                # 两种情况都跳过：
                #   - bsk 里已经没有这个 id（会话早被回收/正常停掉了）；
                #   - 有这个 id，但 agent_window_id 对不上 —— 那是别人的会话，
                #     只是恰好撞了 id。绝不能停。
                skipped += 1
                self._logger.debug(
                    "跳过遗留会话 %s（agent_window_id=%s）：daemon 侧不匹配",
                    entry.session_id,
                    entry.agent_window_id,
                )
                continue
            if await self._stop_session_id(entry.session_id):
                stopped += 1
            else:
                skipped += 1

        if stopped or skipped:
            self._logger.info(
                "恢复清理：停掉 %d 个上次遗留的浏览器会话，跳过 %d 个不匹配的",
                stopped,
                skipped,
            )
        # 无论停成功几个都清空：这些记录属于已经退出的进程，
        # 留着只会让每次启动都重复做同一轮无用功。
        self._journal_clear()
        return stopped

    async def _recover_by_request(
        self, recorded: list[JournalEntry]
    ) -> tuple[list[JournalEntry], int]:
        """按令牌回收上一轮留下的请求，返回（仍需走老路径的记录，已停掉的数量）。

        覆盖老路径**结构上覆盖不到**的那一类：上次进程连 session_id 都没收到
        （journal 里只有令牌、session_id 为空）—— 那种记录靠 session_id 比对
        永远匹配不上，只能凭令牌去问 daemon。

        每个分支的取舍：

        - 问不到（``None``）→ 保留：daemon 没跑/超时/输出不是 JSON 都只是
          "我们不知道"，不知道就不能删记录；
        - 活着（``LIVE_REQUEST_STATES``）→ 去 cancel。**只有确认关掉了**
          （``_cancel_request`` 返回 True）才删记录并计数；没确认就保留，
          留给下次启动重试；
        - 终态（``TERMINAL_REQUEST_STATES``）→ 窗口确定不在，直接删记录；
        - ``"unknown"`` → 交给老路径（daemon 说没见过这个请求，但记录里可能
          还有 session_id 那条线索可用）。

        绝不抛异常：它跑在插件启动路径上。
        """
        tokens = [e.request_id for e in recorded if e.request_id]
        if not tokens:
            return recorded, 0
        # 老 bsk 整轮跳过。探测本身每进程只做一次（结果被缓存），
        # 所以这里不会给启动路径增加额外的子进程开销。
        if not await self._request_protocol_supported():
            return recorded, 0

        remaining: list[JournalEntry] = []
        stopped = 0
        for entry in recorded:
            token = entry.request_id
            if not token:
                remaining.append(entry)
                continue
            state = await self._query_request(token)
            if state is None:
                # 问不到 ≠ 不存在 → 保守，留给下次（也交给老路径再试一次）。
                remaining.append(entry)
                continue
            if state in LIVE_REQUEST_STATES:
                if await self._cancel_request(token):
                    self._journal_remove_by_request(token)
                    stopped += 1
                    self._counters["request_orphans_cancelled"] += 1
                else:
                    remaining.append(entry)  # 未确认 → 保留
                continue
            if state in TERMINAL_REQUEST_STATES:
                self._journal_remove_by_request(token)  # 窗口确定不在
                continue
            remaining.append(entry)  # unknown → 交给老路径
        if stopped:
            self._logger.info("按启动令牌回收了 %d 个遗留的浏览器启动请求", stopped)
        return remaining, stopped

    async def _list_live_sessions(self) -> dict[str, set[int]]:
        """``bsk session list --json`` → ``{session_id: {agent_window_id, ...}}``。

        Raises:
            BskError: daemon 没在跑或命令失败。调用方会把"失败"当成
                "没有遗留会话"处理。
        """
        result = await self._runner.run_or_raise(
            ["session", "list", "--json"], timeout=RECOVER_LIST_TIMEOUT_SEC
        )
        raw = result.data
        mapping: dict[str, set[int]] = {}
        if not isinstance(raw, list):
            return mapping
        for item in raw:
            if not isinstance(item, dict):
                continue
            session_id = _as_str(item.get("session_id"))
            if not session_id:
                continue
            mapping.setdefault(session_id, set()).add(
                _as_int(item.get("agent_window_id"), 0)
            )
        return mapping

    def stats(self) -> dict:
        """给 ``/bskstatus`` 用的运行状态摘要（同步方法，随时可调）。"""
        now = self._clock()
        details: list[dict[str, Any]] = []
        for key, entry in self._entries.items():
            details.append(
                {
                    "key": key,
                    "session_id": entry.session.session_id or "(未建立)",
                    "browser_instance_id": entry.session.browser_instance_id,
                    "agent_window_id": entry.session.agent_window_id,
                    "uncertain": entry.session.uncertain,
                    "busy": entry.lock.locked(),
                    "idle_sec": round(max(0.0, now - entry.last_used), 1),
                }
            )
        return {
            "closed": self._closed,
            "sessions": len(details),
            "max_sessions": self._max_sessions,
            "idle_release_sec": self._idle_release_sec,
            "default_timeout_sec": self._command_timeout,
            "uncertain_count": sum(1 for d in details if d["uncertain"]),
            "details": details,
            "counters": dict(self._counters),
            "recent_stop_errors": list(self._recent_stop_errors),
        }

    def apply_settings(self, settings: "Settings | Any") -> None:
        """热刷新会话池的可调运行参数（并发上限、空闲回收阈值、命令超时）。"""
        self._max_sessions = max(
            1,
            _as_int(
                _setting(settings, "max_sessions", self._max_sessions),
                self._max_sessions,
            ),
        )
        self._idle_release_sec = _as_float(
            _setting(settings, "idle_release_sec", self._idle_release_sec),
            self._idle_release_sec,
        )
        timeout = _as_float(
            _setting(settings, "command_timeout_sec", self._command_timeout),
            self._command_timeout,
        )
        if timeout > 0:
            self._command_timeout = timeout
            self._start_timeout = max(START_TIMEOUT_FLOOR_SEC, self._command_timeout)

    async def close(self) -> None:
        """释放全部资源（等价 ``release_all`` + 清理内部状态）。

        本模块不创建任何后台任务（空闲回收由 ``main.py`` 调度），
        所以"清理任务"这一步在这里没有对应动作，只做状态收尾。

        关闭后 ``acquire`` / ``execute`` 会抛 ``BskError(code="manager_closed")``：
        明确失败好过在插件卸载后悄悄新建一个没人回收的会话。
        本方法不抛异常。
        """
        try:
            await self.release_all()
        except Exception as exc:  # noqa: BLE001 - 关闭路径绝不抛
            self._logger.warning("close() 释放会话时出现意外错误：%r", exc)
        finally:
            self._entries.clear()
            self._closed = True

    # ------------------------------------------------------------------
    # 内部：entry 生命周期
    # ------------------------------------------------------------------

    def _ensure_open(self) -> None:
        """管理器已被 close 时，拒绝新建/执行（防止 terminate 后泄漏会话）。"""
        if self._closed:
            raise BskError(
                "会话管理器已关闭",
                friendly="浏览器插件正在关闭或已关闭，会话已全部释放。请稍后重试。",
                code="manager_closed",
            )

    @contextlib.asynccontextmanager
    async def _locked_entry(self, key: str):
        """取到 key 的 entry 并持有它的锁，退出时自动释放。

        会处理"取到 entry 后、拿到锁前，该 entry 被 release 摘走"的竞态：
        发现槽位已不是字典里的那个就重新取（有次数上限，保证不活锁）。
        """
        for _ in range(MAX_ENTRY_RETRIES):
            entry = await self._get_or_create_entry(key)
            await entry.lock.acquire()
            try:
                if self._entries.get(key) is entry and not entry.closed:
                    yield entry
                    return
                self._logger.debug("会话槽位 %s 在等待锁期间已被释放，重新获取", key)
            finally:
                entry.lock.release()
        raise BskError(
            f"会话槽位 {key} 反复被释放",
            friendly="浏览器会话正在被反复释放，请稍后重试。",
            code="session_churn",
        )

    async def _get_or_create_entry(self, key: str) -> _Entry:
        """取 key 的槽位；没有就先占位再返回（真正的 start 在锁内做）。

        占位很关键：如果等 ``start`` 完成才写进字典，10 个并发 ``acquire``
        会各起一个会话（bsk 侧留下 10 个 Agent Window）。
        """
        # 重试路径可能已经跨过了 close()，这里再确认一次：
        # 关闭之后绝不允许再造新会话，否则 terminate 后还会泄漏 Agent Window。
        self._ensure_open()

        entry = self._entries.get(key)
        if entry is not None and not entry.closed:
            return entry

        # 可能需要新建：先按 LRU 腾出容量（这一步会 await stop，不能放在登记锁里）。
        await self._evict_for_capacity()

        async with self._registry_lock:
            entry = self._entries.get(key)
            if entry is not None and not entry.closed:
                return entry
            self._seq += 1
            entry = _Entry(
                key=key,
                session=BskSession(session_id=""),
                lock=asyncio.Lock(),
                last_used=self._clock(),
                seq=self._seq,
            )
            self._entries[key] = entry
            return entry

    async def _ensure_session(
        self, entry: _Entry, *, start_args: tuple[str, ...] = ()
    ) -> BskSession:
        """确保槽位里有一个可用的会话（占位 entry 在这里才真正 start）。

        Args:
            start_args: 仅在**这一步真的要新建会话**时生效，见
                :meth:`acquire`。已有会话时直接返回，参数被忽略。
        """
        if entry.session.is_valid():
            return entry.session
        return await self._start_into(entry, start_args=start_args)

    async def _start_into(
        self,
        entry: _Entry,
        *,
        is_rebuild: bool = False,
        start_args: tuple[str, ...] = (),
    ) -> BskSession:
        """新建一个 bsk 会话并原地写进槽位。

        进函数先把 id 清空：万一 ``start`` 失败，槽位必须如实报告"当前没有
        会话"，否则下次 ``execute`` 会拿着死 id 再撞一次 ``not_found``。

        Args:
            is_rebuild: 这是不是一次"会话失效后的重建"（只影响计数器）。
            start_args: 追加到 ``session start`` 后面的额外参数。只有
                :meth:`acquire` 那条路径会传；重建路径（:meth:`_restart`）
                刻意不传 —— 重建是为了恢复，不是为了改窗口尺寸。
        """
        previous_id = entry.session.session_id
        entry.session.session_id = ""

        # --- 可恢复启动：写前落盘 → prepare → start --request-id → claim ---
        #
        # 顺序不能换。核心不变式是「**绝不带着 --request-id 发出 start，却没有
        # 持久化的令牌**」：令牌是 start 回执丢失后唯一能把窗口找回来的东西，
        # 落盘晚一步就等于没落。所以落盘失败时不带令牌走普通启动（= 旧行为），
        # 而不是拒绝启动。
        token = ""
        if await self._request_protocol_supported():
            token = self._new_request_token()
            if not self._journal_add_pending(token):
                # 裁决（见 DECISION-write-ahead-failure.md）：降级，不拒绝。
                #   要守的不变式是「绝不带 --request-id 启动却没有持久令牌」——
                #   既然写不进去，就不带令牌走普通启动（= 今天的行为，逐字节相同）。
                #   拒绝启动会让"数据目录不可写"这种环境问题把整个浏览器功能瘫痪，
                #   而既有测试 TestJournalFailureIsHarmless 明确要求会话必须照常建立。
                self._counters["request_write_ahead_failed"] += 1
                self._logger.warning(
                    "启动令牌写不进 journal，这次会话将不带可恢复启动（退回旧行为）：%s",
                    token,
                )
                token = ""
            else:
                try:
                    await self._prepare_request(token)
                except BaseException:
                    # 还没发 start —— 窗口一定不存在（实测 prepare 返回 session: null）。
                    await self._cancel_request(token)
                    self._journal_remove_by_request(token)
                    raise

        try:
            fresh = await self._start(start_args=start_args, request_id=token)
        except BaseException:
            # 必须是 BaseException（含 CancelledError）。此刻 start 的结果
            #   **未知** —— 可能什么都没建，也可能窗口已经开出来而回执丢了。
            #   令牌是唯一能把那个窗口找回来的东西。
            if token:
                self._counters["request_start_failed"] += 1
                if await self._cancel_request(token):
                    # 已确认窗口不在 → 记录可以删。没确认就**保留**（见下）。
                    self._journal_remove_by_request(token)
            raise

        # 立刻落盘 —— 这是整个崩溃恢复机制的起点。
        #   必须在这里（而不是等 acquire 返回后）写：从 start 成功到调用方拿到
        #   会话之间有任何一处崩溃，那个会话就已经无人知晓了。
        #   注意这条记录此时还不属于任何槽位，所以即使下面发现 entry 已被
        #   摘除，也要先把记录清掉再抛异常。
        self._journal_add(
            fresh,
            request_id=token,
            state=(REQUEST_STATE_PREPARED if token else ""),
        )
        if previous_id and previous_id != fresh.session_id:
            # 这是一次"带旧 id 的重建"（``not_found`` 触发的路径不会去 stop
            # 旧会话，所以那个 id 的 journal 记录还在）。把它删掉：bsk 已经确认
            # 旧会话不存在了，留着只会让下次启动拿它去比对，白多一轮无用功。
            self._journal_remove(previous_id)

        if token:
            try:
                await self._claim_request(token)
            except BaseException:
                self._counters["request_claim_failed"] += 1
                if await self._cancel_request(token):
                    self._journal_remove_by_request(token)
                raise
            # claim 成功：把 state 更新为 active（此时才真正"认领"）。
            #   这次写失败只记日志：窗口已存在、且我们有 session_id，
            #   旧的 v1 兜底路径仍然覆盖得住它。
            self._journal_add(fresh, request_id=token, state=REQUEST_STATE_ACTIVE)

        if entry.closed:
            # 极端竞态：槽位在 start 期间被 release/reap 摘走（start 慢于
            # RELEASE_WAIT_SEC 时可能发生）。这个新会话已经没人管了，必须立刻
            # 停掉 —— 否则它会一直占着用户的浏览器，而 bsk 5 分钟后才回收，
            # 且回收不保证归还借用的标签页。
            with contextlib.suppress(Exception):
                await self._stop_session_id(fresh.session_id)
            raise BskError(
                f"会话槽位 {entry.key} 在建立会话期间被释放",
                friendly="浏览器会话已被释放，请重新发起这次操作。",
                code="session_released",
            )

        _adopt(entry.session, fresh)
        self._reset_coop_state(entry)
        entry.last_used = self._clock()
        self._counters["started"] += 1
        if is_rebuild:
            self._counters["rebuilt"] += 1
        return entry.session

    async def _restart(self, entry: _Entry, *, stop_old: bool) -> BskSession:
        """丢弃旧会话并重建。

        Args:
            stop_old: 是否先显式 stop 旧会话。``not_found`` 触发的重建必须传
                False：bsk 已经说了这个会话不存在，再 stop 一次既多花一次往返，
                又可能误杀"别的程序刚建出来的同 id 会话"（4 个小写字母的组合
                空间并不大）。

        Note:
            重建**刻意不接收也不携带** ``start_args``：它的职责是把会话恢复
            回可用状态，不是为了改窗口尺寸。原来的尺寸要求属于"当初那次建会话"
            那一次调用，只在那一次有意义。
        """
        if stop_old and entry.session.is_valid():
            await self._stop_entry(entry)
        return await self._start_into(entry, is_rebuild=True)

    async def _start(
        self, *, start_args: Sequence[str] = (), request_id: str = ""
    ) -> BskSession:
        """执行 ``session start`` 并解析出会话。

        Args:
            start_args: 追加到命令末尾的额外参数（``--width``/``--height`` 等）。
                正常路径传空元组；只有"显式要求带尺寸建会话"的
                :meth:`acquire` 会一路传到这里。
            request_id: 可恢复启动令牌。非空时追加 ``--request-id``，让 daemon
                把这次启动与令牌绑定 —— 这正是"回执丢了也能找回窗口"的依据。
                空串（默认）时命令行与旧实现逐字节相同。

        Raises:
            BskError: 启动失败，或返回里没有 session_id（协议异常）。
            BskStartCancelled: 这次启动已被取消（``code="cancelled"``）。
        """
        has_focus_flag = any(
            str(item) in ("--focus", "--no-focus") for item in start_args
        )
        args = ["session", "start"]
        if not has_focus_flag:
            args.append("--no-focus")
        args.append("--json")
        browser_id = await self._resolve_browser_instance()
        if browser_id and not any(
            str(item) == "--browser" or str(item).startswith("--browser=")
            for item in start_args
        ):
            # 必须用 instance_id：实测 label 经常是空串，拿它选浏览器会选错。
            args += ["--browser", browser_id]
        if start_args:
            # 放在最后：位置无关（clap 不介意），但让"固定参数 → 自动选出的
            # 浏览器 → 调用方额外要求的参数"这个顺序在日志/报错里一眼可读。
            args += [str(item) for item in start_args]
        if request_id:
            # 排在 start_args 之后：它由本模块自己生成并保管，不是调用方参数。
            args += ["--request-id", request_id]

        try:
            result = await self._runner.run_or_raise(args, timeout=self._start_timeout)
        except BskError as exc:
            # T6：cancelled 是"已按调用方的要求抑制"的成功语义，必须显式识别。
            #   重试会被同一条墓碑再次拒绝；回退到不带 --request-id 的普通 start
            #   则会绕开取消，开出一个没有任何所有权凭据保护的窗口。
            if is_cancelled_error(exc):
                self._counters["request_cancelled"] += 1
                raise _cancelled_from(exc) from exc
            raise
        session = BskSession.from_json(result.data)
        if not session.is_valid():
            raise BskProtocolError(
                f"session start 未返回 session_id：{(result.stdout or '')[:200]}",
                friendly="无法创建浏览器会话（bsk 返回的数据不完整），请稍后重试。",
                code="bad_session_payload",
                exit_code=result.exit_code,
            )
        self._logger.info(
            "已创建浏览器会话 %s（browser=%s）",
            session.session_id,
            session.browser_instance_id or browser_id or "默认",
        )
        return session

    # ------------------------------------------------------------------
    # 内部：可恢复启动（request_id 协议）
    #
    # 协议本身只有四条命令，且都不开窗口、不导航，只改 daemon 侧的记账：
    #
    #     prepare  预约令牌（返回 session: null）
    #     start --request-id <令牌>   真正的启动，窗口在这里才出现
    #     claim    认领：此后不再被 daemon 的到期回收关掉
    #     cancel   立墓碑并关掉可能的窗口
    #
    # 分工见 ``_start_into``；本节的每个方法都刻意把失败语义写清楚 ——
    # 它们在"start 回执已经丢了"这种最需要确定性的时刻被调用。
    # ------------------------------------------------------------------

    def _new_request_token(self) -> str:
        """生成 bsk 可恢复启动令牌：``<到期-unix-毫秒>:<UUID>``。

        格式由 bsk 决定（实测 ``1791240198465:95861217-...``），两处细节都不能错：
        到期时间**必须是 Unix 毫秒**（写成秒会立刻过期）；
        UUID 用随机值 —— **每次启动都必须新生成，绝不复用**（复用会让第二次 start
        返回第一次的会话，随后的 cancel 会关掉用户正在用的窗口）。
        """
        ttl = min(
            REQUEST_TOKEN_TTL_MAX_SEC,
            max(REQUEST_TOKEN_TTL_SEC, 2 * self._start_timeout + REQUEST_TOKEN_TTL_MARGIN_SEC),
        )
        return f"{int((time.time() + ttl) * 1000)}:{uuid.uuid4()}"

    async def _request_protocol_supported(self) -> bool:
        """本次运行是否支持 bsk 的可恢复启动。**每进程只探测一次**。

        探测用 ``bsk session request --help``：零副作用、不碰 daemon 状态，
        老 bsk 会以非零退出码拒绝这个子命令 —— 那就是"不支持"。
        **绝不能因为探测失败就让插件报错**：bsk 没装、版本老、临时抽风，
        都只是"退回旧行为"，旧行为本来就是今天的行为。
        """
        if not self._enable_request_id:
            self._counters["request_protocol_disabled"] += 1
            self._logger.info(
                "配置里关闭了可恢复启动（enable_request_id=false），"
                "会话将按旧方式建立（不带启动令牌）"
            )
            return False
        if self._request_protocol is None:
            self._request_protocol = await self._probe_request_protocol()
            if self._request_protocol:
                self._logger.debug("bsk 支持可恢复启动（session request --prepare 可用）")
            else:
                self._counters["request_protocol_unsupported"] += 1
                self._logger.warning(
                    "当前 bsk 不支持可恢复启动（session request 子命令不可用），"
                    "本次运行退回旧行为：浏览器会话照常建立，但启动回执丢失时"
                    "无法凭令牌找回窗口。把 bsk 升级到最新版即可恢复这层保护。"
                )
        return self._request_protocol

    async def _probe_request_protocol(self) -> bool:
        """真正跑一次能力探测。任何失败都只是"不支持"，绝不抛异常。"""
        try:
            result = await self._runner.run_or_raise(
                ["session", "request", "--help"],
                timeout=REQUEST_PROBE_TIMEOUT_SEC,
                expect_json=False,
            )
        except Exception as exc:  # noqa: BLE001 - 老 bsk 会以非零码拒绝，bsk 没装也会抛
            self._logger.debug("bsk 不支持 session request（能力探测失败）：%r", exc)
            return False
        return "--prepare" in (result.stdout or "")

    # ------------------------------------------------------------------
    # 内部：协作控制协议（bsk >= 0.4.0 / 0.5.0）
    # ------------------------------------------------------------------

    async def _probe_cooperation_protocol(self) -> CooperationCapability:
        """探测 ``bsk cooperate --help``。任何失败都退化为"不支持"（兼容 bsk <= 0.3.3）。"""
        try:
            result = await self._runner.run_or_raise(
                ["cooperate", "--help"],
                timeout=COOP_PROBE_TIMEOUT_SEC,
                expect_json=False,
            )
        except Exception as exc:  # noqa: BLE001 - 老 bsk 无 cooperate 子命令，直接降级
            self._logger.debug("bsk 不支持 cooperate 协议（能力探测失败）：%r", exc)
            return CooperationCapability()
        return CooperationCapability.from_help_text(result.stdout or "")

    @staticmethod
    def _reset_coop_state(entry: _Entry) -> None:
        """新建/重建底层会话后清空全部协作缓存。"""
        entry.coop_receipts.clear()
        entry.bootstrap_blank = True
        entry.had_sync = False
        entry.force_strict_policy = False

    @staticmethod
    def _store_receipt(
        entry: _Entry, receipt: CoopReceipt, *, requested_tab_id: int | None
    ) -> None:
        """按具体 tab_id（以及默认标签页槽位 None）同步存入同一份凭证对象。"""
        if receipt.tab_id is not None:
            entry.coop_receipts[receipt.tab_id] = receipt
        if requested_tab_id is None:
            entry.coop_receipts[None] = receipt
        else:
            entry.coop_receipts[requested_tab_id] = receipt

    @staticmethod
    def _invalidate_tab_receipt(entry: _Entry, tab_id: int | None) -> None:
        """清除目标标签页（及其默认别名）的协作凭证缓存。"""
        if tab_id is None:
            popped = entry.coop_receipts.pop(None, None)
            if (
                popped is not None
                and popped.tab_id is not None
                and entry.coop_receipts.get(popped.tab_id) is popped
            ):
                entry.coop_receipts.pop(popped.tab_id, None)
            return
        entry.coop_receipts.pop(tab_id, None)
        default_receipt = entry.coop_receipts.get(None)
        if default_receipt is not None and default_receipt.tab_id == tab_id:
            entry.coop_receipts.pop(None, None)

    async def _sync_entry_cooperation(
        self,
        entry: _Entry,
        cap: CooperationCapability,
        *,
        tab_id: int | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> tuple[CoopReceipt, dict[str, Any]]:
        """在已持锁的槽位上跑一次 ``bsk cooperate sync --json`` 并更新本地凭证缓存。"""
        sync_timeout = (
            max(1.0, min(float(timeout), COOP_SYNC_TIMEOUT_SEC))
            if timeout is not None
            else max(1.0, min(self._command_timeout, COOP_SYNC_TIMEOUT_SEC))
        )

        def _build_sync_args(*, strict_policy: bool) -> list[str]:
            argv = ["cooperate", "sync"]
            if strict_policy and cap.supports_policy:
                argv += ["--policy", "strict"]
            if tab_id is not None:
                argv += ["--tab-id", str(int(tab_id))]
            if max_tokens is not None:
                argv += ["--max-tokens", str(int(max_tokens))]
            if cap.supports_settle:
                argv.append("--settle")
            argv += ["--session", entry.session.session_id, "--json"]
            return argv

        try:
            result = await self._runner.run_or_raise(
                _build_sync_args(strict_policy=entry.force_strict_policy),
                timeout=sync_timeout,
            )
        except BskError as exc:
            # 新版 CLI（0.4.1+/0.5.0）连旧扩展（协议 < 1.8）时，--policy auto 会被
            # 拒绝并报 unsupported / unsupported_feature；降级到 --policy strict 再试一次。
            if (
                exc.code == CODE_UNSUPPORTED
                and exc.reason == "unsupported_feature"
                and cap.supports_policy
                and not entry.force_strict_policy
            ):
                entry.force_strict_policy = True
                result = await self._runner.run_or_raise(
                    _build_sync_args(strict_policy=True),
                    timeout=sync_timeout,
                )
            else:
                raise

        data = result.data if isinstance(result.data, dict) else {}
        if data.get("stopped") is True:
            entry.coop_receipts.clear()
            raise classify_error(
                exit_code=1,
                code=CODE_USER_ABORTED,
                message="The user stopped this task",
            )

        receipt = CoopReceipt.from_sync_json(data)
        if receipt is None:
            self._invalidate_tab_receipt(entry, tab_id)
            state_obj = data.get("state")
            mode = (
                str(state_obj.get("mode") or "").strip().lower()
                if isinstance(state_obj, dict)
                else ""
            )
            if data.get("ready") is False and mode in ("human", "held"):
                raise classify_error(
                    exit_code=1,
                    code=CODE_PERMISSION_DENIED,
                    message="The user is operating this tab",
                    reason="control_held",
                )
            raise classify_error(
                exit_code=1,
                code=CODE_PERMISSION_DENIED,
                message="cooperate sync did not return a control context",
                reason="cooperation_sync_required",
            )

        self._store_receipt(entry, receipt, requested_tab_id=tab_id)
        entry.had_sync = True
        entry.bootstrap_blank = False
        self._counters["coop_syncs"] += 1
        return receipt, data

    async def _prepare_coop_args(
        self,
        entry: _Entry,
        raw_args: list[str],
        *,
        mode: str,
        tab_id: int | None,
        timeout: float,
    ) -> tuple[list[str], CoopReceipt | None, bool]:
        """为需要协作凭证的命令准备 ``--context`` / ``--observation`` 参数。

        Returns:
            ``(最终参数列表, 使用的凭证或 None, 是否走了空白页免凭证引导)``。
        """
        if mode == COOP_MODE_NONE:
            return raw_args, None, False

        cap = await self.cooperation_capability()
        if not cap.supported:
            return raw_args, None, False

        orig_mode = mode
        if cap.supports_relaxed_unshared:
            mode = classify_command_coop(raw_args, relaxed_unshared=True)
            if mode == COOP_MODE_NONE:
                return raw_args, None, False

        receipt = entry.coop_receipts.get(tab_id)
        if (
            orig_mode == COOP_MODE_STRICT_BOOTSTRAP
            and tab_id is None
            and entry.bootstrap_blank
            and receipt is None
        ):
            return raw_args, None, True

        needs_strict_obs = mode in (COOP_MODE_STRICT, COOP_MODE_STRICT_BOOTSTRAP)
        needs_sync = receipt is None or not receipt.has_valid_context()
        if (
            not needs_sync
            and receipt is not None
            and needs_strict_obs
            and cap.supports_observation
            and receipt.is_target_policy
            and not receipt.has_valid_observation()
        ):
            needs_sync = True

        if needs_sync:
            had_prior_sync = entry.had_sync
            try:
                receipt, _ = await self._sync_entry_cooperation(
                    entry, cap, tab_id=tab_id, timeout=timeout
                )
            except BskError as exc:
                # 引导/脱离类动作（open / navigate <url> / emulate / window resize / tab close）
                # 遇到新开空白页或加载失败页（frame_unobservable / page_load_failed 等）时，
                # 不应被 sync 卡死（即使 relaxed_unshared 已将其降权为 targeted），
                # 直接交给 bsk 自身判定是否允许免凭证引导/关闭。
                if (
                    orig_mode == COOP_MODE_STRICT_BOOTSTRAP
                    and exc.reason in COOPERATION_UNOBSERVABLE_REASONS
                ):
                    return raw_args, None, True
                raise
            # 安全防线：若本次自动同步返回的是全新 baseline（说明页面结构/文档已经
            # 替换、ref 编号可能变化），绝不能拿模型之前看到的 @eN 盲目执行操作。
            if (
                had_prior_sync
                and receipt.kind == "baseline"
                and has_snapshot_ref_target(raw_args)
            ):
                raise classify_error(
                    exit_code=1,
                    code=CODE_PERMISSION_DENIED,
                    message="Page structure changed before targeted ref action",
                    reason="document_changed",
                )

        assert receipt is not None
        attached = attach_coop_flags(raw_args, receipt, mode=mode, capability=cap)
        return attached, receipt, False

    def _record_coop_success(
        self,
        entry: _Entry,
        raw_args: list[str],
        *,
        mode: str,
        tab_id: int | None,
        used_receipt: CoopReceipt | None,
    ) -> None:
        """命令成功后按 bsk 协议精确更新本地凭证的消费/失效状态。"""
        if command_invalidates_window_context(raw_args):
            entry.coop_receipts.clear()
        elif command_invalidates_tab_context(raw_args):
            self._invalidate_tab_receipt(entry, tab_id)
        elif command_switches_default_tab(raw_args):
            entry.coop_receipts.pop(None, None)
        elif raw_args[:2] == ["tab", "close"]:
            self._invalidate_tab_receipt(entry, tab_id)
        elif raw_args and raw_args[0] in ("observe", "snapshot"):
            # strict 策略下补充 observe/snapshot 会推进 refStore 版本并使旧严格上下文失效；
            # target 策略下补充读取不影响 context_id 与 observation_id。
            existing = entry.coop_receipts.get(tab_id)
            if existing is not None and not existing.is_target_policy:
                existing.context_consumed = True
                existing.observation_consumed = True
        elif used_receipt is not None:
            if used_receipt.is_target_policy:
                if mode in (COOP_MODE_STRICT, COOP_MODE_STRICT_BOOTSTRAP):
                    used_receipt.observation_consumed = True
            else:
                used_receipt.context_consumed = True
                used_receipt.observation_consumed = True

        if command_leaves_blank_tab(raw_args):
            entry.bootstrap_blank = False

    @staticmethod
    def _error_payload_nodes(exc: BskError) -> list[dict[str, Any]]:
        """收集错误载荷中可能承载 ``context_valid`` / ``observation_valid`` 的字典节点。"""
        payload = getattr(exc, "data", None)
        if not isinstance(payload, dict):
            return []
        nodes: list[dict[str, Any]] = [payload]
        for key in ("data", "error", "stopped"):
            sub = payload.get(key)
            if isinstance(sub, dict):
                nodes.append(sub)
                sub_err = sub.get("error")
                if isinstance(sub_err, dict):
                    nodes.append(sub_err)
                    if isinstance(sub_err.get("data"), dict):
                        nodes.append(sub_err["data"])
                if isinstance(sub.get("data"), dict):
                    nodes.append(sub["data"])
        return nodes

    @classmethod
    def _error_context_valid(cls, exc: BskError) -> bool | None:
        """检查上游错误载荷（PR #944）是否声明控制上下文仍可复用（``context_valid``）。"""
        nodes = cls._error_payload_nodes(exc)
        for node in nodes:
            if isinstance(node.get("context_valid"), bool):
                return node["context_valid"]
        for node in nodes:
            if node.get("dispatched") is False or node.get("press_sent") is False:
                return True
        return None

    @classmethod
    def _error_observation_valid(cls, exc: BskError) -> bool | None:
        """检查上游错误载荷（PR #944）是否声明严格观察凭证仍可复用（``observation_valid``）。"""
        nodes = cls._error_payload_nodes(exc)
        for node in nodes:
            if isinstance(node.get("observation_valid"), bool):
                return node["observation_valid"]
        return None

    def _handle_coop_error(
        self,
        entry: _Entry,
        exc: BskError,
        *,
        tab_id: int | None,
        used_receipt: CoopReceipt | None,
        used_bootstrap: bool,
    ) -> None:
        """命令失败后按错误原因及 ``context_valid`` / ``observation_valid`` 精确更新本地凭证。"""
        if exc.code == CODE_USER_ABORTED:
            entry.coop_receipts.clear()
            return
        ctx_valid = self._error_context_valid(exc)
        obs_valid = self._error_observation_valid(exc)

        if exc.reason in ("target_moved", "target_covered"):
            if ctx_valid is False:
                self._invalidate_tab_receipt(entry, tab_id)
                return
            if used_receipt is not None:
                if ctx_valid is True:
                    # 上游 PR #944：派发前拒绝且声明控制上下文有效，保留可复用凭证避免多余重同步。
                    used_receipt.context_consumed = False
                if obs_valid is True:
                    used_receipt.observation_consumed = False
                elif obs_valid is False:
                    used_receipt.observation_consumed = True
            return

        if exc.reason in COOPERATION_INVALIDATING_REASONS:
            if ctx_valid is True:
                if used_receipt is not None:
                    used_receipt.context_consumed = False
                    if obs_valid is True:
                        used_receipt.observation_consumed = False
                    elif obs_valid is False:
                        used_receipt.observation_consumed = True
                return
            self._invalidate_tab_receipt(entry, tab_id)
            if used_bootstrap and exc.reason in (
                "cooperation_sync_required",
                "control_context_invalid",
            ):
                entry.bootstrap_blank = False
            return

        if (
            exc.reason in ("observation_required", "observation_changed")
            and used_receipt is not None
        ):
            used_receipt.observation_consumed = obs_valid is not True
            return

        # 通用前派发拒绝兜底：上游显式返回 context_valid / observation_valid 时同步落地。
        if used_receipt is not None:
            if ctx_valid is False:
                self._invalidate_tab_receipt(entry, tab_id)
                return
            if ctx_valid is True:
                used_receipt.context_consumed = False
            if obs_valid is True:
                used_receipt.observation_consumed = False
            elif obs_valid is False:
                used_receipt.observation_consumed = True

    async def _request_command(
        self, args: list[str], *, request_id: str
    ) -> dict[str, Any]:
        """跑一条 ``session request`` 命令并解析 JSON。失败抛 BskError。"""
        try:
            result = await self._runner.run_or_raise(
                args, timeout=REQUEST_PROTOCOL_TIMEOUT_SEC
            )
        except BskSessionGone as exc:
            # 令牌不存在（实测退出码 1）。绝不能让 BskSessionGone 冒到 execute() 的
            # 重建逻辑里 —— 那会去重建一个本不该存在的会话。
            raise BskError(
                f"启动令牌不存在或已过期：{request_id}（{exc}）",
                friendly=(
                    "这次可恢复启动的令牌在后台服务里查不到（可能已过期或已被清理）。"
                    "请重新发起一次浏览器操作。"
                ),
                code="request_not_found",
                exit_code=getattr(exc, "exit_code", -1),
                reason=getattr(exc, "reason", ""),
            ) from exc
        except BskError as exc:
            if is_cancelled_error(exc):
                # 统一的翻译点：cancelled 在四条命令里含义一致（已被抑制）。
                raise _cancelled_from(exc) from exc
            raise
        data = result.data
        if not isinstance(data, dict):
            raise BskProtocolError(
                f"session request 未返回 JSON 对象：{(result.stdout or '')[:200]}",
                friendly=(
                    "bsk 命令行与后台服务版本不匹配，无法使用可恢复启动。"
                    "请把 bsk 与本插件都升级到最新版。"
                ),
                code="request_bad_payload",
                exit_code=result.exit_code,
            )
        return data

    async def _prepare_request(self, request_id: str) -> None:
        """``session request <令牌> --prepare``：在 daemon 里预约一次启动。

        这一步**不开任何窗口**（实测返回 ``session: null``），它的价值是让 daemon
        先认下令牌 —— 之后 start 的回执即使丢了，也能凭令牌反查出那次启动造出的会话。
        """
        data = await self._request_command(
            ["session", "request", request_id, "--prepare", "--json"],
            request_id=request_id,
        )
        state = _as_str(data.get("state"))
        if state != REQUEST_STATE_PREPARED:
            raise BskError(
                f"session request --prepare 返回了意外的状态：{state or '(空)'}",
                friendly=(
                    "bsk 命令行与后台服务版本不匹配，无法准备可恢复启动。"
                    "请把 bsk 与本插件都升级到最新版。"
                ),
                code="request_prepare_failed",
            )

    async def _claim_request(self, request_id: str) -> None:
        """``--claim``：把这次启动**认领**下来，从此它不再被 daemon 的到期回收关掉。"""
        data = await self._request_command(
            ["session", "request", request_id, "--claim", "--json"],
            request_id=request_id,
        )
        state = _as_str(data.get("state"))
        if state != REQUEST_STATE_ACTIVE:
            raise BskError(
                f"session request --claim 返回了意外的状态：{state or '(空)'}",
                friendly=(
                    "bsk 命令行与后台服务版本不匹配，无法确认这次浏览器启动的所有权。"
                    "请把 bsk 与本插件都升级到最新版。"
                ),
                code="request_claim_failed",
            )

    async def _cancel_request(self, request_id: str) -> bool:
        """``--cancel``：立墓碑并关掉可能的窗口。**绝不抛异常**（清理路径铁律）。

        Returns:
            True 表示**已确认窗口不在**（``state == "closed"`` 且 ``cleanup_error`` 为空）；
            False 表示没确认 —— 调用方**必须保留 journal 记录**，留给下次启动重试。
        """
        if not request_id:
            return False
        try:
            data = await self._request_command(
                ["session", "request", request_id, "--cancel", "--json"],
                request_id=request_id,
            )
        except BaseException as exc:  # noqa: BLE001 - 含 CancelledError，这是刻意的
            # 它只从错误路径调用，调用方会原样重抛原始异常；这里吞掉一切是为了
            # 保证"补偿动作本身"永远不会把真正的失败原因盖掉。
            self._logger.warning(
                "取消启动请求 %s 失败，保留 journal 记录待下次启动重试：%r",
                request_id,
                exc,
            )
            return False
        state = _as_str(data.get("state"))
        cleanup_error = data.get("cleanup_error")
        if state == REQUEST_STATE_CLOSED and not cleanup_error:
            self._logger.debug("启动请求 %s 已取消（确认窗口不在）", request_id)
            return True
        self._logger.warning(
            "启动请求 %s 未确认已关闭（state=%s, cleanup_error=%r），"
            "保留 journal 记录待下次启动重试",
            request_id,
            state or "(空)",
            cleanup_error,
        )
        return False

    async def _query_request(self, request_id: str) -> str | None:
        """查令牌当前状态。**问不到返回 None**（绝不抛）。

        ``None`` 与 ``"unknown"`` 是两回事：
        - ``"unknown"``：daemon 明确回答"没见过这个请求"（实测 exit 0）；
        - ``None``：我们没问着（daemon 没跑、超时、输出不是 JSON）。
        前者的信息是确定的，后者必须保守（保留记录）。
        """
        if not request_id:
            return None
        try:
            data = await self._request_command(
                ["session", "request", request_id, "--json"], request_id=request_id
            )
        except Exception as exc:  # noqa: BLE001 - 启动路径上跑的，不该吞取消
            self._logger.debug("查询启动请求 %s 状态失败：%r", request_id, exc)
            return None
        state = _as_str(data.get("state"))
        return state or None

    async def _resolve_browser_instance(self) -> str:
        """决定 ``session start`` 要指定哪个浏览器。

        优先用配置里的 ``browser_instance_id``；没配就用 ``browser_probe``
        探一个；探测失败返回空串（不传 ``--browser``，让 bsk 自己选默认）。

        唯一的例外是 :class:`BskBrowserAmbiguous`：它表示"探测成功了，但
        同时连着多个浏览器，无法确定用哪一个"——这是用户配置问题，
        不是探测失败。它必须原样抛出去让用户看到，否则会被下面的
        ``except Exception`` 吞掉，退化成"不传 --browser，让 bsk 随便选一个"
        （正是本次要修掉的静默随机行为）。注意用户的显式配置在上面的
        ``if`` 里已经直接返回，所以"配了就必须尊重配置"不受此影响。
        """
        if self._browser_instance_id:
            return self._browser_instance_id
        if self._browser_probe is None:
            return ""
        try:
            probed = self._browser_probe()
            if inspect.isawaitable(probed):
                probed = await probed
            return _coerce_probe_result(probed)
        except BskBrowserAmbiguous:
            raise
        except Exception as exc:  # noqa: BLE001 - 探测失败只是回退，不是错误
            self._logger.debug("browser_probe 探测失败，回退到 bsk 默认浏览器：%r", exc)
            return ""

    async def _stop_entry(self, entry: _Entry) -> bool:
        """停掉一个槽位里的会话。绝不抛异常。

        Returns:
            True 表示 bsk 侧确认该会话已不存在（stop 成功，或本来就没了）。
        """
        if not entry.session.session_id:
            return True  # 只有占位槽位，没有真实会话可停。
        return await self._stop_session_id(entry.session.session_id)

    async def _stop_session_id(self, session_id: str) -> bool:
        """按 id 停掉一个会话，对瞬时故障做有界重试。绝不抛异常。

        为什么必须重试（实测缺陷）：bsk 0.3.2 会间歇性地对 ``session stop`` 返回

            extension rejected tool.session_stop: RpcError {
                code: ProtocolError, message: "Background execution cleanup timed out" }

        此时会话仍然活着（Agent Window 还开着），而旧实现只试一次就放弃 ——
        会话于是泄漏在 daemon 里，直到 bsk 自己 5 分钟后回收，且回收不保证归还
        借用的标签页，用户桌面上会留下没关的浏览器窗口。实测（本机真实浏览器）
        "曾经 navigate 失败过"的会话 48 轮泄漏 6 轮（≈12.5%），而紧接一次重试
        就能成功，说明这是瞬时状态 —— 重试正是对症的修法。

        重试 stop 是安全的，理由有两条：

        1. 幂等：如果会话其实已经停了，bsk 会回 ``not_found``，而本方法已经把
           ``not_found`` 当作"目的已达成"处理（见下面的 ``except BskSessionGone``）。
           所以"多停一次"最多多花一次往返，不会误判。
        2. 不碰别人的会话：命令里带的是精确 id，永远不是
           ``session stop --all``（红线，见模块文档第 3 条与既有守护测试）。

        时间上界（``terminate()`` 绝不能被拖住）：整次调用只有一个截止
        时刻，在进入循环前算好：

            总上限 = STOP_TIMEOUT_SEC + STOP_RETRY_BUDGET_SEC = 15 + 5 = 20 秒

        每次尝试的超时取 ``min(单次上限, 剩余预算)``，每次等待也取
        ``min(重试延迟, 剩余预算)``，所以再怎么写都不会越过这 20 秒。
        实测那条 ``cleanup timed out`` 是毫秒级快速失败，根本用不到 15 秒超时，
        因此重试实际只花几十毫秒；多给的 5 秒预算换来的是"不再泄漏一个窗口"。
        多会话并发时由 ``release_all`` 用 ``asyncio.gather`` 并发跑，总耗时不随
        会话数线性累加（见 ``release_all`` 的说明）。

        与 journal 的分工：这里的重试是本次运行内的第一道防线；
        ``journal.py`` + ``recover_orphans()``（下次启动时按记录精确回收）是
        第二道。两道防线互补：重试解决"进程还活着但这一次 stop 撞上瞬时故障"，
        journal 解决"进程被强杀、根本没有机会 stop"。所以下面对 journal 的
        增删语义必须与旧实现一致：

        - stop 成功 → 删记录；
        - stop 报 not_found → 也删（bsk 已确认会话不存在）；
        - stop 失败（含重试用尽） → 刻意保留记录，留给下次启动兜底。

        Args:
            session_id: bsk 会话 id。空串直接当成功（没有会话可停）。

        Returns:
            True 表示 bsk 侧确认该会话已不存在（stop 成功，或本来就没了）。
        """
        if not session_id:
            return True

        # id 是位置参数！这是 bsk 里唯一的例外（其余命令都用 --session）。
        # 绝不用 `session stop --all`：那会停掉别的程序（如用户的 DSH）的会话。
        args = ["session", "stop", session_id]

        # 整次调用的唯一截止时刻（单调钟）。所有尝试与等待都必须落在它之内，
        #   于是"总耗时有界"这件事是可证明的，而不是靠各处常量互相心算。
        #
        #   刻意用 time.monotonic() 而不是 self._clock：self._clock 是给 LRU/空闲
        #   回收用的接缝，单元测试里会被换成不会自己走的假时钟，拿它做超时预算会
        #   导致重试永不停止。_wait_idle 也是同样的选择。
        deadline = time.monotonic() + self._stop_total_budget_sec
        last_exc: BaseException | None = None
        attempt = 0

        # 循环次数硬上限 = self._stop_max_attempts（生产值 STOP_MAX_ATTEMPTS），
        #   且每个分支要么 return、要么 break，所以不存在无限重试的可能。
        for attempt in range(1, self._stop_max_attempts + 1):
            # 每次尝试的两条时限都从剩余总预算反推，而不是各用各的固定常量。
            #
            #   关键点：一次尝试的完整耗时是 ``attempt_timeout + 超时后的清理开销``
            #   （runner 要先关 stdin 给宽限、再 kill、再收管道）。所以必须先把这份
            #   开销预留出来，再决定这次能拿多少超时 —— 否则我们会把 runner 的
            #   清理流程从中间掐断，反而更可能留下一个 bsk 子进程。
            #
            #   于是每次尝试的耗时有上界 ``min(剩余, attempt_timeout + 开销)``，
            #   "整次调用不超过 deadline"因此可以逐条推出来。
            remaining = max(0.0, deadline - time.monotonic())
            budget_for_timeout = remaining - self._stop_attempt_overhead_sec
            attempt_timeout = min(self._stop_timeout_sec, max(0.0, budget_for_timeout))
            # "值得再试一次"的门槛：正常情况下是 STOP_RETRY_MIN_TIMEOUT_SEC（1s），
            # 但若单次超时本身就被配得比它还小，门槛必须跟着降下来 ——
            # 否则会出现"每次尝试本来就只给 0.05s，却要求剩余预算 ≥ 1s"的矛盾，
            # 让重试永远发不出去（把配置值当成错误来用）。
            min_worthwhile = min(
                STOP_RETRY_MIN_TIMEOUT_SEC, self._stop_timeout_sec
            )
            if attempt > 1 and attempt_timeout < min_worthwhile:
                # 剩余额度已经不够"一次有意义的尝试 + 它的清理开销"了。
                # 再发一次只会立刻超时，纯粹浪费 terminate() 的时间。
                # 首次尝试不走这个判断（它的额度由总预算本身保证）。
                self._counters["stop_retry_budget_skips"] += 1
                self._logger.warning(
                    "停止会话 %s 的剩余预算 %.2fs 不足以再试一次，放弃重试",
                    session_id,
                    remaining,
                )
                break
            if attempt == 1 and attempt_timeout < min_worthwhile:
                # 走到这里说明总预算被外部配得异常小（只可能出现在测试里）。
                # 首次尝试仍然要发一次，但额度绝不越过剩余总预算。
                attempt_timeout = min(remaining, min_worthwhile)
            if attempt > 1:
                # 只在真的要再发一次时记数，这样 stop_retries 的含义是
                # "实际发出的重试次数"，而不是"打算重试的次数"。
                self._counters["stop_retries"] += 1

            # 兜底的三条约束取最小：
            #   ① 兜底常量 —— "runner 彻底失控"时保险丝的长度；
            #   ② remaining —— 绝不越过总截止时刻（保证总耗时有界）；
            #   ③ 本次超时 + 清理开销 + 余量 —— 对守约的 runner 永不触发。
            # 因为 attempt_timeout ≤ remaining - 开销（上面的预留保证了这点），
            # 三者取最小后仍 ≥ runner 的合法最坏耗时（attempt_timeout + 开销），
            # 所以兜底不会抢在 runner 自己的超时之前动手 —— 那会把正常的
            # BskTimeout 变成一个语义更差的兜底错误。
            backstop = min(
                self._stop_attempt_backstop_sec,
                remaining,
                attempt_timeout
                + self._stop_attempt_overhead_sec
                + STOP_ATTEMPT_BACKSTOP_MARGIN_SEC,
            )
            # 兜底至少要 ≥ 本次超时，否则 wait_for 会立刻超时（等于不执行）。
            backstop = max(backstop, attempt_timeout)
            try:
                await self._stop_once(args, session_id, attempt_timeout, backstop)
            except BskSessionGone:
                # bsk 说它已经不存在了 —— 对我们来说目的已达成，不算失败。
                self._counters["stopped"] += 1
                self._journal_remove(session_id)
                if attempt > 1:
                    # 靠重试救回来的（上一次报了 not_found 之外的错，这次 bsk 说
                    # 会话没了）—— 单列一个计数器，便于诊断"瞬时故障有多常见"。
                    self._counters["stop_recovered"] += 1
                    self._logger.info(
                        "会话 %s 在第 %d 次尝试时确认已停止", session_id, attempt
                    )
                else:
                    self._logger.debug("会话 %s 已不存在，无需停止", session_id)
                return True
            except Exception as exc:  # noqa: BLE001 - 清理路径吞掉一切
                last_exc = exc
                remaining = deadline - time.monotonic()

                if attempt >= self._stop_max_attempts:
                    break  # 次数用尽
                if not _is_transient_stop_error(exc):
                    # 重试无意义（bsk 没装 / 版本不匹配 / 命令本身有问题）。
                    # 立刻放弃，别浪费 terminate() 的时间预算。
                    self._logger.debug(
                        "停止会话 %s 失败且不属于瞬时故障，不再重试：%r",
                        session_id,
                        exc,
                    )
                    break
                # 预算检查与 stop_retries 记数统一放在循环开头（各只有一处），
                # 这里只负责打日志并等待。
                self._logger.warning(
                    "停止会话 %s 第 %d 次失败（瞬时故障），%.2fs 后重试：%r",
                    session_id,
                    attempt,
                    self._stop_retry_delay_sec,
                    exc,
                )
                # 等待时长也受预算约束：绝不会睡过 deadline。
                await asyncio.sleep(
                    min(self._stop_retry_delay_sec, max(0.0, remaining))
                )
                continue
            else:
                self._counters["stopped"] += 1
                # 已确认停掉，立刻从 journal 里移除 —— 否则下次启动会去停一个已经
                # 不存在的 id，白白多一次往返（虽然比对逻辑会挡住误停）。
                self._journal_remove(session_id)
                if attempt > 1:
                    self._counters["stop_recovered"] += 1
                    self._logger.info(
                        "会话 %s 在第 %d 次尝试时停止成功（瞬时故障已恢复）",
                        session_id,
                        attempt,
                    )
                else:
                    self._logger.info("已停止浏览器会话 %s", session_id)
                return True

        self._counters["stop_failed"] += 1
        self._record_stop_error(f"{session_id}: {last_exc}")
        self._logger.warning(
            "停止会话 %s 失败（共尝试 %d 次，上限 %d）：%r",
            session_id,
            attempt,
            self._stop_max_attempts,
            last_exc,
        )
        # 刻意不删 journal 记录：这次没停掉，会话可能还活着，
        # 留着记录能让下一次启动的 recover_orphans 再试一次。
        return False

    async def _stop_once(
        self, args: list[str], session_id: str, attempt_timeout: float, backstop: float
    ) -> None:
        """发一次 ``session stop`` 命令，成功即返回，失败即抛。

        单独抽出来只为一件事：把"硬性墙钟兜底"与业务重试逻辑分开，让
        :meth:`_stop_session_id` 的重试循环保持可读。

        兜底的必要性：``BskRunner.run`` 自己就有超时，正常情况这一层永远不触发。
        但只要 runner 因为任何原因（bug、Windows 上进程卡在不可中断的系统调用）
        不返回，兜底保证 ``terminate()`` 仍然能在有限时间内结束 —— 那是硬要求。

        Args:
            args: 完整参数列表（``["session", "stop", <id>]``）。
            session_id: 仅用于错误信息。
            attempt_timeout: 本次尝试的超时（已按剩余总预算收敛过）。
            backstop: 本次尝试的硬性墙钟上限（同样已按剩余总预算收敛过，
                且严格大于 ``attempt_timeout``）。

        Raises:
            BskError: 原样抛出 runner 的分类异常；
                兜底触发时抛出 ``code="stop_backstop_timeout"`` 的 ``BskTimeout``
                （刻意不是裸 ``TimeoutError``：后者没有 ``friendly`` 中文提示，
                进 ``recent_stop_errors`` 也只是一句空话，排查时毫无指向性）。
        """
        try:
            await asyncio.wait_for(
                self._runner.run_or_raise(
                    args, timeout=attempt_timeout, expect_json=False
                ),
                timeout=backstop,
            )
        except asyncio.TimeoutError as exc:
            # 走到这里说明 runner 没有遵守自己的超时约定（正常路径永远到不了）。
            raise BskTimeout(
                f"session stop {session_id} 超过 {backstop:.1f}s 未返回"
                "（runner 未遵守自身超时约定）",
                friendly="关闭浏览器会话超时了，稍后会自动重试。",
                code="stop_backstop_timeout",
                exit_code=EXIT_TIMEOUT,
            ) from exc

    async def _shutdown_entries(self, entries: list[_Entry]) -> int:
        """并发停掉一批会话，返回成功数量。任何失败都不会传播。"""
        results = await asyncio.gather(
            *(self._shutdown_one(entry) for entry in entries),
            return_exceptions=True,
        )
        return sum(1 for r in results if r is True)

    async def _shutdown_one(self, entry: _Entry) -> bool:
        """等的命令结束 → stop。包了 try/except，绝不抛。"""
        try:
            await self._wait_idle(entry, RELEASE_WAIT_SEC)
            return await self._stop_entry(entry)
        except Exception as exc:  # noqa: BLE001 - 清理路径吞掉一切
            self._logger.warning("关闭会话槽位 %s 时出现意外错误：%r", entry.key, exc)
            self._record_stop_error(f"{entry.key}: {exc!r}")
            return False

    async def _evict_for_capacity(self) -> int:
        """LRU 淘汰：容量满了就把最久未使用的会话停掉。

        Returns:
            淘汰数量。
        """
        evicted = 0
        # 每轮都至少 pop 一个，字典单调收缩，不会死循环。
        while self._entries and len(self._entries) >= self._max_sessions:
            victim_key, victim = self._pick_lru()
            popped = self._entries.pop(victim_key, None)
            if popped is None:  # pragma: no cover - 防御，理论上不会发生
                break
            popped.closed = True
            await self._wait_idle(popped, RELEASE_WAIT_SEC)
            await self._stop_entry(popped)
            evicted += 1
            self._counters["evicted"] += 1
            self._logger.info(
                "会话数已达上限 %d，淘汰最久未使用的会话 %s（key=%s）",
                self._max_sessions,
                popped.session.session_id or "(未建立)",
                victim_key,
            )
            del victim  # 仅为可读性
        return evicted

    def _pick_lru(self) -> tuple[str, _Entry]:
        """挑出最久未使用的槽位。

        次级排序键用创建序号，保证"同一时刻创建"时淘汰的是最先建的那个
        （``time.monotonic`` 分辨率虽高，但测试里可能被假时钟拉平）。
        """
        return min(
            self._entries.items(),
            key=lambda kv: (kv[1].last_used, kv[1].seq),
        )

    async def _wait_idle(self, entry: _Entry, timeout: float) -> bool:
        """等在飞的命令结束（最多 timeout 秒）。

        Returns:
            True 表示锁已空闲；False 表示等超时了（调用方仍应继续 stop ——
            宁可让在飞命令失败，也不能让关闭流程挂住）。
        """
        if not entry.lock.locked():
            return True
        deadline = time.monotonic() + max(0.0, timeout)
        while entry.lock.locked() and time.monotonic() < deadline:
            await asyncio.sleep(RELEASE_POLL_STEP_SEC)
        if entry.lock.locked():
            self._logger.warning("等待会话 %s 空闲超过 %.1fs，仍继续停止", entry.key, timeout)
            return False
        return True

    # ------------------------------------------------------------------
    # 内部：小工具
    # ------------------------------------------------------------------

    def _touch(self, entry: _Entry) -> None:
        """刷新活跃时间（LRU 与空闲回收的唯一依据）。"""
        entry.last_used = self._clock()

    async def _build_args(self, builder: ArgsBuilder, session_id: str) -> list[str]:
        """用当前 session_id 构造参数列表（支持同步/异步 builder）。"""
        produced = builder(session_id)
        if inspect.isawaitable(produced):
            produced = await produced
        if isinstance(produced, tuple):
            produced = list(produced)
        if not isinstance(produced, list):
            raise BskProtocolError(
                f"args_builder 必须返回参数列表，实际返回 {type(produced).__name__}",
                friendly="插件内部错误：命令参数构造失败，请反馈。",
                code="bad_args_builder",
            )
        return [str(item) for item in produced]

    def _mark_uncertain(self, entry: _Entry, why: str) -> None:
        """把会话标记为不确定态：动作结果未知，此后拒绝新的操作动作。"""
        entry.session.uncertain = True
        self._logger.warning(
            "会话 %s 进入不确定态（%s）：后续动作将被拒绝，"
            "需要人工确认页面状态或 release 后重建",
            entry.session.session_id or entry.key,
            why,
        )

    @staticmethod
    def _uncertain_error(session: BskSession) -> BskOutcomeUnknown:
        """构造"因不确定态拒绝执行"的异常。"""
        return BskOutcomeUnknown(
            f"会话 {session.session_id} 处于不确定状态，拒绝执行新动作",
            friendly=(
                "上一次浏览器操作的结果无法确认，为避免重复点击/重复提交，"
                "我不会再执行新的操作。请先人工确认浏览器里的实际状态；"
                "确认没问题后可以让我重新建立会话再继续。"
            ),
            code="session_uncertain",
        )

    def _record_stop_error(self, detail: str) -> None:
        """记下 stop 失败原因（只留最近 5 条，供 /bskstatus 排查）。"""
        self._recent_stop_errors.append(detail)
        del self._recent_stop_errors[:-5]

    # ------------------------------------------------------------------
    # 内部：journal（全部是"尽力而为"，失败只记 debug 日志）
    #
    # journal 是辅助机制，不是会话生命周期的一部分。它的读写失败绝不能
    # 影响会话的正常创建/停止 —— 一个只会写诊断记录的功能，不该有能力
    # 让浏览器操作失败。
    # ------------------------------------------------------------------

    def _journal_add(
        self, session: BskSession, *, request_id: str = "", state: str = ""
    ) -> None:
        """把一个刚建成的会话记进 journal。任何失败都只记 debug 日志。

        Args:
            session: 刚建成的会话（``session_id`` 为空时是空操作）。
            request_id: 可恢复启动令牌（v2）。空串表示这次是普通启动。
            state: 这条记录处于哪一步（v2）。空串表示"没有状态概念"。

        Note:
            刻意用 ``add`` 而不是 ``add_checked``：走到这里窗口**已经存在**了，
            写失败也已无可挽回（我们手里已有 session_id，旧的比对路径覆盖得住）。
            需要"写不进去就不发 start"的调用点用 :meth:`_journal_add_pending`。
        """
        if self._journal is None or not session.session_id:
            return
        try:
            self._journal.add(
                JournalEntry(
                    session_id=session.session_id,
                    browser_instance_id=session.browser_instance_id,
                    agent_window_id=session.agent_window_id,
                    # 墙钟，不是 monotonic：这条记录要跨进程读。
                    created_at=now_seconds(),
                    pid=os.getpid(),
                    request_id=request_id,
                    state=state,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 只影响可恢复性，不影响本次会话
            self._logger.debug("写会话 journal 失败（忽略）：%r", exc)

    def _journal_add_pending(self, request_id: str) -> bool:
        """**写前落盘**：在发出任何浏览器副作用之前，先把令牌记下来。

        Returns:
            True 表示"可以继续"：要么已确实落盘，要么**根本没有 journal**
            （那种配置下记录本来就没处放，跨进程恢复本来就不存在，
            不该因此拒绝启动）。False 表示**有 journal 但写失败**。
        """
        if not REQUEST_TOKEN_RE.match(request_id or ""):
            self._logger.warning(
                "拒绝把格式非法的启动令牌写进 journal：%r（这通常意味着插件有 bug）",
                request_id,
            )
            return False
        if self._journal is None:
            self._logger.debug(
                "没有配置 journal，启动令牌 %s 无处落盘（跨进程恢复本就不存在）",
                request_id,
            )
            return True
        try:
            ok = bool(
                self._journal.add_checked(
                    JournalEntry(
                        # 这一步还不知道 session_id，只有令牌 —— 这正是 v2 记录
                        # 存在的意义（journal 的 _dedup_key 优先用令牌去重，
                        # 所以两条并发启动的 pending 记录不会互相覆盖）。
                        session_id="",
                        browser_instance_id="",
                        agent_window_id=0,
                        created_at=now_seconds(),
                        pid=os.getpid(),
                        request_id=request_id,
                        state=REQUEST_STATE_PREPARED,
                    )
                )
            )
        except Exception as exc:  # noqa: BLE001 - duck-typed journal 可能没有 add_checked
            self._logger.warning("写启动令牌到 journal 失败：%r", exc)
            return False
        if not ok:
            self._logger.debug("journal.add_checked 报告写入失败：%s", request_id)
        return ok

    def _journal_remove_by_request(self, request_id: str) -> None:
        """按令牌删记录。空串 no-op；任何异常只记 debug（清理路径绝不抛）。"""
        if self._journal is None or not request_id:
            return
        try:
            self._journal.remove_by_request(request_id)
        except Exception as exc:  # noqa: BLE001
            self._logger.debug("按令牌清理 journal 记录失败（忽略）：%r", exc)

    def _journal_remove(self, session_id: str) -> None:
        """会话已被正常停掉，从 journal 里移除它的记录。"""
        if self._journal is None or not session_id:
            return
        try:
            self._journal.remove(session_id)
        except Exception as exc:  # noqa: BLE001
            self._logger.debug("清理会话 journal 记录失败（忽略）：%r", exc)

    def _journal_clear(self) -> None:
        """清空 journal。"""
        if self._journal is None:
            return
        try:
            self._journal.clear()
        except Exception as exc:  # noqa: BLE001
            self._logger.debug("清空会话 journal 失败（忽略）：%r", exc)
