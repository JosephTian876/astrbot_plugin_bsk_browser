"""CEP v2 通用能力桥接适配层（顶层模块，独立于 ``bsk/`` 核心包）。

将「我会用浏览器」（``astrbot_plugin_bsk_browser``）无缝接入陪伴小屋通用
CEP v2 协议（``companion.capability-panel.v1`` + 可选已有 ``activity_lease``）：

- **MIT-Safe 纯字典边界**：零 ``astrbot``、零 ``logging``、零
  ``astrbot_plugin_private_companion`` 内部导入；全部跨插件交互仅通过
  鸭子类型 ``extension_api`` 与纯 JSON 兼容字典完成；
- **独立运行零侵入**：未安装陪伴插件或宿主版本较旧时静默降级为 O(1) 无操作；
- **严格安全红线**：
  1. 绝不注册 ``web.fetch_article`` 或任何面向公网 URL 的服务提供方
     （隔离用户已登录浏览器 Cookie 与不可信网页抓取边界）；
  2. ``settings_schema`` 严格限定 8 项安全运行参数，绝不暴露或接受高危权限
     开关与本地路径配置（``admin_only``、``allowed_users``、``enable_evaluate``、
     ``evaluate_require_admin``、``enable_upload``、``allowed_upload_dirs``、
     ``manage_daemon``、``bsk_path``、``screenshot_dir``、``journal_path``）；
  3. ``get_status()`` 严格同步、零子进程阻塞，仅返回脱敏状态、KPI、只读安全
     态势标签与安全参数值，绝不泄露本机非沙箱路径或敏感信息。
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import inspect
import json
import math
import re
import time
from pathlib import Path
from typing import Any

if __package__:
    from .bsk.config import (
        COMMAND_TIMEOUT_MAX_SEC,
        COMMAND_TIMEOUT_MIN_SEC,
        IDLE_RELEASE_MAX_SEC,
        IDLE_RELEASE_MIN_SEC,
        MAX_DOWNLOAD_MB_MAX,
        MAX_DOWNLOAD_MB_MIN,
        MAX_PAGE_CHARS_MAX,
        MAX_PAGE_CHARS_MIN,
        MAX_SESSIONS_MAX,
        MAX_SESSIONS_MIN,
        SESSION_SCOPES,
    )
    from .bsk.daemon import check_version_health, parse_semver
    from .bsk.logger import NULL_LOGGER, LoggerLike
else:
    from bsk.config import (
        COMMAND_TIMEOUT_MAX_SEC,
        COMMAND_TIMEOUT_MIN_SEC,
        IDLE_RELEASE_MAX_SEC,
        IDLE_RELEASE_MIN_SEC,
        MAX_DOWNLOAD_MB_MAX,
        MAX_DOWNLOAD_MB_MIN,
        MAX_PAGE_CHARS_MAX,
        MAX_PAGE_CHARS_MIN,
        MAX_SESSIONS_MAX,
        MAX_SESSIONS_MIN,
        SESSION_SCOPES,
    )
    from bsk.daemon import check_version_health, parse_semver
    from bsk.logger import NULL_LOGGER, LoggerLike

__all__ = [
    "ACTIVITY_LEASE_CAPABILITY",
    "BskCepBridge",
    "CAPABILITY_PANEL_PROTOCOL",
    "CAPABILITY_STATUS_SCHEMA",
    "COMPANION_PLUGIN_ID",
    "EXTENSION_DISPLAY_NAME",
    "FORBIDDEN_HIGH_RISK_KEYS",
    "PANEL_CONFIG_ROUTE",
    "PANEL_ICON",
    "PANEL_ID",
    "PANEL_PRIORITY",
    "PANEL_SLOT",
    "PANEL_SUBTITLE",
    "PANEL_TITLE",
    "PLUGIN_ID",
    "SAFE_SETTINGS_KEYS",
    "build_panel_actions",
    "build_settings_schema",
    "sanitize_probe_snapshot",
]

COMPANION_PLUGIN_ID = "astrbot_plugin_private_companion"
PLUGIN_ID = "astrbot_plugin_bsk_browser"
PANEL_ID = "bsk_browser.main"

CAPABILITY_PANEL_PROTOCOL = "companion.capability-panel.v1"
CAPABILITY_STATUS_SCHEMA = "companion.capability-status.v1"

PANEL_SLOT = "action.capabilities"
PANEL_TITLE = "我会用浏览器"
PANEL_SUBTITLE = "BSK 0.7.1+ 真实浏览器协作 · 原生 VOM v2、视觉看图与安全沙箱"
PANEL_ICON = "compass"
PANEL_PRIORITY = 60
PANEL_CONFIG_ROUTE = "/#/extension/plugins"

EXTENSION_DISPLAY_NAME = "我会用浏览器"
ACTIVITY_LEASE_CAPABILITY = "activity_lease.manage"

PROBE_ACTION_TIMEOUT_SEC = 8.0
LEASE_TTL_MIN_SEC = 60.0
LEASE_TTL_MAX_SEC = 1800.0

SAFE_SETTINGS_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "max_sessions",
        "idle_release_sec",
        "max_page_chars",
        "command_timeout_sec",
        "session_scope",
        "enable_download",
        "max_download_mb",
    }
)

FORBIDDEN_HIGH_RISK_KEYS: frozenset[str] = frozenset(
    {
        "admin_only",
        "allowed_users",
        "enable_evaluate",
        "evaluate_require_admin",
        "enable_upload",
        "allowed_upload_dirs",
        "manage_daemon",
        "bsk_path",
        "screenshot_dir",
        "journal_path",
    }
)

_PANEL_SETTINGS_SCHEMA: tuple[dict[str, Any], ...] = (
    {
        "key": "enabled",
        "label": "启用浏览器协作",
        "type": "bool",
        "default": True,
        "help": "关闭后机器人暂停所有浏览器操作，可随时重新开启。",
    },
    {
        "key": "max_sessions",
        "label": "最大并发会话数",
        "type": "int",
        "min": MAX_SESSIONS_MIN,
        "max": MAX_SESSIONS_MAX,
        "step": 1,
        "unit": "个",
        "default": 3,
        "help": "同时保持的浏览器会话上限（1–10），超出后自动回收最久未用的会话。",
    },
    {
        "key": "idle_release_sec",
        "label": "空闲自动释放",
        "type": "float",
        "min": IDLE_RELEASE_MIN_SEC,
        "max": IDLE_RELEASE_MAX_SEC,
        "step": 30,
        "unit": "秒",
        "default": 240.0,
        "help": "空闲超过此时长后主动关闭会话并归还借用标签页（60–3600 秒）。",
    },
    {
        "key": "max_page_chars",
        "label": "页面文字返回上限",
        "type": "int",
        "min": 0,
        "max": MAX_PAGE_CHARS_MAX,
        "step": 200,
        "unit": "字",
        "default": 8000,
        "help": "单次交给模型的页面文本字符上限（0 表示不二次截断，正数范围 200–50000 字）。",
    },
    {
        "key": "command_timeout_sec",
        "label": "单条命令超时",
        "type": "float",
        "min": COMMAND_TIMEOUT_MIN_SEC,
        "max": COMMAND_TIMEOUT_MAX_SEC,
        "step": 5,
        "unit": "秒",
        "default": 60.0,
        "help": "常规浏览器命令的超时上限（5–110 秒，低于框架 120 秒上限）。",
    },
    {
        "key": "session_scope",
        "label": "会话隔离粒度",
        "type": "select",
        "default": "umo",
        "options": [
            {"value": "umo", "label": "按聊天窗口隔离 (umo)"},
            {"value": "user", "label": "按用户独立隔离 (user)"},
        ],
        "help": "umo 表示同群共用一条会话；user 表示群内每人各自独立一条会话。",
    },
    {
        "key": "enable_download",
        "label": "允许安全沙箱下载",
        "type": "bool",
        "default": True,
        "help": "允许接管网页下载并统一保存至插件安全下载目录。",
    },
    {
        "key": "max_download_mb",
        "label": "单文件下载上限",
        "type": "int",
        "min": MAX_DOWNLOAD_MB_MIN,
        "max": MAX_DOWNLOAD_MB_MAX,
        "step": 5,
        "unit": "MB",
        "default": 50,
        "help": "单次网页下载允许保留的最大文件体积（1–500 MB）。",
    },
)

_PANEL_ACTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "probe_status",
        "label": "立即体检 BSK 环境",
        "icon": "activity",
        "tone": "neutral",
    },
    {
        "id": "reap_idle",
        "label": "清理空闲会话",
        "icon": "clock",
        "tone": "neutral",
    },
    {
        "id": "release_all",
        "label": "释放全部会话",
        "icon": "trash-2",
        "tone": "warn",
        "confirm": "将关闭本插件创建的全部浏览器会话（不影响你手动打开的标签页），确认继续？",
    },
)

_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`<>|，。；：！？（）()]+")
_UNIX_PATH_RE = re.compile(
    r"(?<!\w)/(?:Users|home|root|etc|var|opt|tmp|usr|mnt|srv|Library|Applications)"
    r"/[^\s\"'`<>|，。；：！？（）()]*"
)
_VERSION_LINE_RE = re.compile(r"^version:\s*[\"']?([0-9][0-9A-Za-z._-]*)[\"']?\s*$", re.MULTILINE)
_MARK_STAR = chr(0x2605)
_MARK_BOLD = chr(0x2A) * 2


def build_settings_schema() -> list[dict[str, Any]]:
    """返回 8 项安全运行参数的独立副本，防止调用方原地修改模块常量。"""
    return copy.deepcopy(list(_PANEL_SETTINGS_SCHEMA))


def build_panel_actions() -> list[dict[str, Any]]:
    """返回 3 项安全运维按钮定义的独立副本。"""
    return copy.deepcopy(list(_PANEL_ACTIONS))


def _read_plugin_version() -> str:
    """从同级 ``metadata.yaml`` 读取插件版本号，失败时安全回退。"""
    meta_path = Path(__file__).resolve().parent / "metadata.yaml"
    try:
        text = meta_path.read_text(encoding="utf-8")
        match = _VERSION_LINE_RE.search(text)
        if match:
            return match.group(1)[:32]
    except OSError:
        pass
    return "0.7.0"


def _sanitize_text(text: Any, *, max_len: int = 180) -> str:
    """脱敏面向面板的展示文本：移除本机绝对路径与装饰/Markdown 标记并做长度裁剪。"""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    cleaned = _WIN_PATH_RE.sub("<本地路径>", text)
    cleaned = _UNIX_PATH_RE.sub("<本地路径>", cleaned)
    cleaned = cleaned.replace(_MARK_BOLD, "").replace(_MARK_STAR, "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        return cleaned[: max(1, max_len - 1)].rstrip() + "…"
    return cleaned


def _format_semver_or_short(raw: Any) -> str:
    """从版本文本提取简洁版本号（如 ``0.7.1``），不暴露任何路径。"""
    if not isinstance(raw, str):
        return ""
    ver = parse_semver(raw)
    if ver is not None:
        return ".".join(str(part) for part in ver)
    cleaned = _sanitize_text(raw, max_len=24)
    return cleaned


def sanitize_probe_snapshot(info: dict[str, Any] | None) -> dict[str, Any]:
    """将 ``BskService.status()`` 的返回收敛为不含本机路径与密钥的脱敏体检快照。"""
    if not isinstance(info, dict):
        return {}

    cli_raw = str(info.get("cli_version") or "").strip()
    cli_version = _format_semver_or_short(cli_raw)
    daemon_raw = info.get("daemon") if isinstance(info.get("daemon"), dict) else {}
    daemon_version = _format_semver_or_short(daemon_raw.get("version"))
    protocol_version = _sanitize_text(daemon_raw.get("protocol_version") or "", max_len=24)

    browsers_clean: list[dict[str, Any]] = []
    raw_browsers = info.get("browsers")
    if isinstance(raw_browsers, list):
        for item in raw_browsers[:12]:
            if not isinstance(item, dict):
                continue
            name = _sanitize_text(
                item.get("name") or item.get("browser_name") or item.get("label") or "浏览器",
                max_len=32,
            )
            ext_ver = _format_semver_or_short(item.get("extension_version"))
            browsers_clean.append(
                {
                    "name": name or "浏览器",
                    "extension_version": ext_ver,
                    "unresponsive": bool(item.get("unresponsive")),
                    "version_skew": bool(item.get("version_skew")),
                    "session_count": int(item.get("session_count") or 0)
                    if not isinstance(item.get("session_count"), bool)
                    else 0,
                }
            )

    raw_health = info.get("health_warnings")
    health_warnings: list[str] = []
    if isinstance(raw_health, list) and raw_health:
        for item in raw_health:
            sanitized = _sanitize_text(item, max_len=180)
            if sanitized and sanitized not in health_warnings:
                health_warnings.append(sanitized)
    else:
        # 兜底：若调用方直接提供了简化状态载荷，仍执行一次三方版本一致性体检。
        synthetic: dict[str, Any] = {
            "daemon_version": daemon_raw.get("version") or "",
            "protocol_version": daemon_raw.get("protocol_version") or "",
            "browsers": raw_browsers if isinstance(raw_browsers, list) else [],
        }
        if isinstance(info.get("version_skew_browsers"), list):
            synthetic["version_skew_browsers"] = info["version_skew_browsers"]
        if isinstance(info.get("last_protocol_mismatch"), dict):
            synthetic["last_protocol_mismatch"] = info["last_protocol_mismatch"]
        if isinstance(info.get("local_auth"), dict):
            synthetic["local_auth"] = info["local_auth"]
        for item in check_version_health(cli_raw, synthetic):
            sanitized = _sanitize_text(item, max_len=180)
            if sanitized and sanitized not in health_warnings:
                health_warnings.append(sanitized)

    skew_browsers = info.get("version_skew_browsers")
    skew_count = len(skew_browsers) if isinstance(skew_browsers, list) else 0
    if skew_count == 0:
        skew_count = sum(1 for b in browsers_clean if b["version_skew"])

    error_text = _sanitize_text(info.get("error") or "", max_len=160)
    bsk_found = bool(info.get("bsk_resolved")) or bool(cli_version) or bool(daemon_version)
    if "bsk_resolved" in info and info.get("bsk_resolved") is None:
        bsk_found = False

    return {
        "probed": True,
        "bsk_found": bsk_found,
        "cli_version": cli_version,
        "daemon_running": bool(daemon_version or daemon_raw.get("pid")),
        "daemon_version": daemon_version,
        "protocol_version": protocol_version,
        "daemon_supervised": bool(info.get("daemon_supervised")),
        "browsers": browsers_clean,
        "skew_count": skew_count,
        "health_warnings": health_warnings[:4],
        "error": error_text,
    }


def _supports_capability_panels(api: Any, caps: dict[str, Any]) -> bool:
    """判断宿主 ``extension_api`` 是否支持 ``companion.capability-panel.v1``。"""
    if not callable(getattr(api, "register_capability_panel", None)):
        return False
    if not caps:
        return True
    protocols = caps.get("protocols") if isinstance(caps.get("protocols"), dict) else {}
    primitives = caps.get("cep_v2_primitives")
    panel_proto = protocols.get("capability_panels") or caps.get("capability_panels")
    if isinstance(panel_proto, str) and panel_proto:
        return panel_proto == CAPABILITY_PANEL_PROTOCOL
    if isinstance(primitives, (list, tuple, set, frozenset)):
        return "register_capability_panel" in primitives
    return True


def _supports_extension_registry(api: Any, caps: dict[str, Any]) -> bool:
    """判断宿主 ``extension_api`` 是否支持 CEP v2 扩展元数据与活动租约。"""
    if not callable(getattr(api, "register_extension", None)):
        return False
    if not caps:
        return True
    primitives = caps.get("cep_v2_primitives")
    if isinstance(primitives, (list, tuple, set, frozenset)):
        if "register_extension" not in primitives:
            return False
    ext_caps = caps.get("extension_data_capabilities")
    if isinstance(ext_caps, (list, tuple, set, frozenset)):
        return ACTIVITY_LEASE_CAPABILITY in ext_caps
    return True


def _validate_safe_changes(changes: Any) -> tuple[dict[str, Any], list[str], str]:
    """严格原子校验快捷配置变更，仅放行 8 项安全运行参数。

    Returns:
        ``(validated_dict, rejected_keys, error_message)``。
        只要存在任何非法键或越界值，``error_message`` 非空，调用方不得落地任何变更。
    """
    if not isinstance(changes, dict):
        return {}, [], "配置变更必须是对象字典。"
    if not changes:
        return {}, [], ""

    unknown_or_forbidden = [str(k) for k in changes.keys() if k not in SAFE_SETTINGS_KEYS]
    if unknown_or_forbidden:
        high_risk = [k for k in unknown_or_forbidden if k in FORBIDDEN_HIGH_RISK_KEYS]
        if high_risk:
            return (
                {},
                unknown_or_forbidden,
                "安全限制：高危权限或路径项仅允许在 AstrBot 原生插件配置页修改："
                + "、".join(high_risk),
            )
        return (
            {},
            unknown_or_forbidden,
            "包含不支持通过快捷面板修改的配置项：" + "、".join(unknown_or_forbidden),
        )

    validated: dict[str, Any] = {}
    for key, val in changes.items():
        if key in ("enabled", "enable_download"):
            if not isinstance(val, bool):
                return {}, [key], f"配置项 {key} 必须为布尔值。"
            validated[key] = val
            continue

        if key == "max_sessions":
            if isinstance(val, bool) or not isinstance(val, int):
                return {}, [key], "max_sessions 必须为整数。"
            if not (MAX_SESSIONS_MIN <= val <= MAX_SESSIONS_MAX):
                return (
                    {},
                    [key],
                    f"max_sessions 必须在 {MAX_SESSIONS_MIN}–{MAX_SESSIONS_MAX} 之间。",
                )
            validated[key] = val
            continue

        if key == "max_page_chars":
            if isinstance(val, bool) or not isinstance(val, int):
                return {}, [key], "max_page_chars 必须为整数。"
            if val != 0 and not (MAX_PAGE_CHARS_MIN <= val <= MAX_PAGE_CHARS_MAX):
                return (
                    {},
                    [key],
                    f"max_page_chars 必须为 0（不二次截断）或在 {MAX_PAGE_CHARS_MIN}–{MAX_PAGE_CHARS_MAX} 之间。",
                )
            validated[key] = val
            continue

        if key == "max_download_mb":
            if isinstance(val, bool) or not isinstance(val, int):
                return {}, [key], "max_download_mb 必须为整数。"
            if not (MAX_DOWNLOAD_MB_MIN <= val <= MAX_DOWNLOAD_MB_MAX):
                return (
                    {},
                    [key],
                    f"max_download_mb 必须在 {MAX_DOWNLOAD_MB_MIN}–{MAX_DOWNLOAD_MB_MAX} 之间。",
                )
            validated[key] = val
            continue

        if key == "idle_release_sec":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return {}, [key], "idle_release_sec 必须为数值。"
            fval = float(val)
            if not math.isfinite(fval) or not (
                IDLE_RELEASE_MIN_SEC <= fval <= IDLE_RELEASE_MAX_SEC
            ):
                return (
                    {},
                    [key],
                    f"idle_release_sec 必须在 {int(IDLE_RELEASE_MIN_SEC)}–{int(IDLE_RELEASE_MAX_SEC)} 秒之间。",
                )
            validated[key] = fval
            continue

        if key == "command_timeout_sec":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return {}, [key], "command_timeout_sec 必须为数值。"
            fval = float(val)
            if not math.isfinite(fval) or not (
                COMMAND_TIMEOUT_MIN_SEC <= fval <= COMMAND_TIMEOUT_MAX_SEC
            ):
                return (
                    {},
                    [key],
                    f"command_timeout_sec 必须在 {int(COMMAND_TIMEOUT_MIN_SEC)}–{int(COMMAND_TIMEOUT_MAX_SEC)} 秒之间。",
                )
            validated[key] = fval
            continue

        if key == "session_scope":
            if not isinstance(val, str) or val not in SESSION_SCOPES:
                return (
                    {},
                    [key],
                    f"session_scope 仅允许取值：{' / '.join(SESSION_SCOPES)}。",
                )
            validated[key] = val
            continue

    return validated, [], ""


def _lease_id_for_key(session_key: str) -> str:
    """为浏览器会话键生成稳定且脱敏的活动租约 ID（不泄露群号或原始 UMO）。"""
    digest = hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:16]
    return f"bsk_browser:{digest}"


class BskCepBridge:
    """「我会用浏览器」的 CEP v2 能力面板与可选活动租约桥接器。"""

    def __init__(
        self,
        plugin: Any,
        *,
        logger: LoggerLike | None = None,
        plugin_version: str = "",
    ) -> None:
        self._plugin = plugin
        self._logger = logger or NULL_LOGGER
        self._version = (plugin_version or "").strip() or _read_plugin_version()

        self._api: Any = None
        self._panel_token: Any = None
        self._ext_token: str = ""

        self._last_probe: dict[str, Any] | None = None
        self._last_probe_at: float = 0.0
        self._active_leases: dict[str, dict[str, str]] = {}

    @property
    def is_panel_bound(self) -> bool:
        return self._api is not None and self._panel_token is not None

    @property
    def is_extension_bound(self) -> bool:
        return self._api is not None and bool(self._ext_token)

    def _is_plugin_alive(self) -> bool:
        return not bool(getattr(self._plugin, "_closed", False))

    # ------------------------------------------------------------------
    # 发现、绑定与生命周期清理（零轮询）
    # ------------------------------------------------------------------

    def discover_companion_api(self) -> Any:
        """从 ``plugin.context.get_all_stars()`` 精确按插件目录名发现陪伴宿主 API。"""
        context = getattr(self._plugin, "context", None)
        getter = getattr(context, "get_all_stars", None)
        if not callable(getter):
            return None
        try:
            stars = getter() or ()
        except Exception as exc:  # noqa: BLE001 - 独立运行或测试替身兼容
            self._logger.debug("[bsk_browser] 探测陪伴插件列表失败（已忽略）：%r", exc)
            return None

        for star in stars:
            pid = getattr(star, "root_dir_name", None) or getattr(star, "name", None)
            if pid != COMPANION_PLUGIN_ID or not bool(getattr(star, "activated", False)):
                continue
            api = getattr(getattr(star, "star_cls", None), "extension_api", None)
            if api is not None:
                return api
        return None

    def bind_from_context(self) -> bool:
        """插件 ``initialize()`` 阶段主动探测一次陪伴宿主；未安装或版本不符时静默返回。"""
        if not self._is_plugin_alive():
            return False
        api = self.discover_companion_api()
        if api is None:
            return False
        return self.bind(api)

    def on_companion_cep_ready(self, extension_api: Any) -> bool:
        """陪伴宿主启动或热重载就绪后的零轮询鸭子类型回调。"""
        if not self._is_plugin_alive() or extension_api is None:
            return False
        return self.bind(extension_api)

    def bind(self, extension_api: Any) -> bool:
        """将能力面板与可选扩展元数据挂载到给定的 ``extension_api``。绝不抛异常。"""
        if extension_api is None or not self._is_plugin_alive():
            return False

        # 若已绑定到同一个存活宿主实例，保持幂等不重复注册。
        if self._api is extension_api and (
            self._panel_token is not None or bool(self._ext_token)
        ):
            return True

        # 宿主热重载更换了新的 extension_api：先静默清理旧句柄再绑定新实例。
        if self._api is not None and self._api is not extension_api:
            self.unbind()

        caps: dict[str, Any] = {}
        caps_fn = getattr(extension_api, "capabilities", None)
        if callable(caps_fn):
            try:
                raw_caps = caps_fn()
                if isinstance(raw_caps, dict):
                    caps = raw_caps
            except Exception as exc:  # noqa: BLE001
                self._logger.debug("[bsk_browser] 读取宿主 capabilities 失败（已忽略）：%r", exc)

        panel_token: Any = None
        ext_token: str = ""

        # 1. 注册「行动 -> 行动能力」声明式能力面板（companion.capability-panel.v1）
        #    注意：bsk_browser 绝不调用 register_service_provider（绝不注册 web.fetch_article）。
        if _supports_capability_panels(extension_api, caps):
            try:
                panel_token = extension_api.register_capability_panel(
                    PANEL_ID,
                    plugin_id=PLUGIN_ID,
                    plugin=self._plugin,
                    slot=PANEL_SLOT,
                    title=PANEL_TITLE,
                    subtitle=PANEL_SUBTITLE,
                    icon=PANEL_ICON,
                    priority=PANEL_PRIORITY,
                    is_active=self._is_plugin_alive,
                    get_status=self.get_status,
                    settings_schema=build_settings_schema(),
                    update_settings=self.update_settings,
                    actions=build_panel_actions(),
                    run_action=self.run_action,
                    config_route=PANEL_CONFIG_ROUTE,
                )
            except Exception as exc:  # noqa: BLE001 - 兼容旧版或异常宿主，绝不阻断插件加载
                self._logger.debug(
                    "[bsk_browser] 注册 CEP v2 能力面板失败（已静默降级）：%r", exc
                )
                panel_token = None

        # 2. 注册可选 CEP v2 扩展元数据（用于用户显式授权 activity_lease.manage 后的忙碌避让）
        if _supports_extension_registry(extension_api, caps):
            ext_token = self._register_extension_metadata(extension_api)

        if panel_token is None and not ext_token:
            return False

        self._api = extension_api
        self._panel_token = panel_token
        self._ext_token = ext_token
        self._logger.info(
            "[bsk_browser] 已对接陪伴小屋 CEP v2（能力面板=%s，扩展租约=%s）。",
            panel_token is not None,
            bool(ext_token),
        )
        return True

    def _register_extension_metadata(self, extension_api: Any) -> str:
        """调用 ``register_extension``，兼容带/不带 ``display_name`` 参数的宿主版本。"""
        reg_fn = getattr(extension_api, "register_extension", None)
        if not callable(reg_fn):
            return ""
        base_kwargs: dict[str, Any] = {
            "capabilities": (ACTIVITY_LEASE_CAPABILITY,),
            "plugin_id": PLUGIN_ID,
            "plugin": self._plugin,
            "enabled": True,
            "is_active": self._is_plugin_alive,
        }
        try:
            token = reg_fn(
                PLUGIN_ID,
                display_name=EXTENSION_DISPLAY_NAME,
                **base_kwargs,
            )
            return str(token) if token else ""
        except TypeError:
            # 兼容尚未支持 display_name 关键字参数的旧版 CEP v2 宿主。
            try:
                token = reg_fn(PLUGIN_ID, **base_kwargs)
                return str(token) if token else ""
            except Exception as exc:  # noqa: BLE001
                self._logger.debug("[bsk_browser] 注册 CEP v2 扩展元数据失败（已忽略）：%r", exc)
                return ""
        except Exception as exc:  # noqa: BLE001
            self._logger.debug("[bsk_browser] 注册 CEP v2 扩展元数据失败（已忽略）：%r", exc)
            return ""

    def unbind(self) -> None:
        """卸载/停用时彻底释放活动租约、能力面板令牌与扩展令牌。绝不抛异常。"""
        self.release_all_activity_leases(outcome="plugin_terminated")

        api = self._api
        panel_token = self._panel_token
        ext_token = self._ext_token

        self._api = None
        self._panel_token = None
        self._ext_token = ""
        self._active_leases.clear()

        if api is None:
            return

        if panel_token is not None:
            unreg_panel = getattr(api, "unregister_capability_panel", None)
            if callable(unreg_panel):
                try:
                    unreg_panel(panel_token)
                except Exception as exc:  # noqa: BLE001
                    self._logger.debug("[bsk_browser] 注销 CEP 能力面板失败（已忽略）：%r", exc)

        if ext_token:
            unreg_ext = getattr(api, "unregister_extension", None)
            if callable(unreg_ext):
                try:
                    unreg_ext(PLUGIN_ID, extension_token=ext_token)
                except TypeError:
                    try:
                        unreg_ext(ext_token)
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as exc:  # noqa: BLE001
                    self._logger.debug("[bsk_browser] 注销 CEP 扩展凭证失败（已忽略）：%r", exc)

    # ------------------------------------------------------------------
    # 状态快照（100% 同步、零子进程、脱敏）
    # ------------------------------------------------------------------

    def record_status_probe(self, info: dict[str, Any] | None) -> dict[str, Any]:
        """脱敏并缓存一次 ``BskService.status()`` 体检结果。"""
        snapshot = sanitize_probe_snapshot(info)
        if snapshot:
            self._last_probe = snapshot
            self._last_probe_at = time.time()
        return snapshot

    def _safe_values(self) -> dict[str, Any]:
        settings = self._plugin.settings
        return {
            "enabled": bool(getattr(settings, "enabled", True)),
            "max_sessions": int(getattr(settings, "max_sessions", 3)),
            "idle_release_sec": float(getattr(settings, "idle_release_sec", 240.0)),
            "max_page_chars": int(getattr(settings, "max_page_chars", 8000)),
            "command_timeout_sec": float(getattr(settings, "command_timeout_sec", 60.0)),
            "session_scope": str(getattr(settings, "session_scope", "umo")),
            "enable_download": bool(getattr(settings, "enable_download", True)),
            "max_download_mb": int(getattr(settings, "max_download_mb", 50)),
        }

    def _compute_revision(self, values: dict[str, Any]) -> str:
        canonical = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def _read_session_stats(self) -> dict[str, Any]:
        service = getattr(self._plugin, "service", None)
        sessions = getattr(service, "sessions", None)
        stats_fn = getattr(sessions, "stats", None)
        if callable(stats_fn):
            try:
                raw = stats_fn()
                if isinstance(raw, dict):
                    return raw
            except Exception as exc:  # noqa: BLE001
                self._logger.debug("[bsk_browser] 读取会话统计失败（已忽略）：%r", exc)
        return {}

    def get_status(self) -> dict[str, Any]:
        """同步构建 ``companion.capability-status.v1`` 状态载荷（绝不拉起子进程）。"""
        settings = self._plugin.settings
        values = self._safe_values()
        revision = self._compute_revision(values)
        stats = self._read_session_stats()
        probe = self._last_probe

        active_sessions = int(stats.get("sessions", 0) or 0)
        max_sessions = int(values["max_sessions"])
        uncertain_count = int(stats.get("uncertain_count", 0) or 0)
        counters = stats.get("counters") if isinstance(stats.get("counters"), dict) else {}
        started_total = int(counters.get("started", 0) or 0)

        # --- 1. BSK 引擎版本 KPI ---
        if probe:
            cli_v = probe.get("cli_version") or ""
            daemon_v = probe.get("daemon_version") or ""
            proto_v = probe.get("protocol_version") or ""
            skew_count = int(probe.get("skew_count") or 0)
            if not probe.get("bsk_found"):
                engine_val = "未检测到 bsk"
                engine_detail = "请先在宿主机安装 bsk 0.7.1+ 并配置路径"
                engine_tone = "warn"
            else:
                cli_label = f"CLI {cli_v}" if cli_v else "CLI 未知"
                daemon_label = f"Daemon {daemon_v}" if daemon_v else "后台未运行"
                engine_val = f"{cli_label} / {daemon_label}"
                if skew_count > 0 or probe.get("health_warnings"):
                    engine_detail = "检测到版本漂移或协议告警，请查看下方提示"
                    engine_tone = "warn"
                elif probe.get("daemon_running"):
                    proto_part = f"协议 {proto_v} · " if proto_v else ""
                    engine_detail = f"{proto_part}三方版本一致"
                    engine_tone = "ok"
                else:
                    engine_detail = "首次操作浏览器时自动拉起后台服务"
                    engine_tone = "neutral"
        else:
            engine_val = "尚未体检"
            engine_detail = "点击「立即体检 BSK 环境」核对 CLI / Daemon / 扩展版本"
            engine_tone = "neutral"

        # --- 2. 已连浏览器 KPI ---
        if probe:
            browsers = probe.get("browsers") if isinstance(probe.get("browsers"), list) else []
            browser_count = len(browsers)
            browsers_val = f"{browser_count} 个已连接"
            if browser_count == 0:
                browsers_detail = "未发现已连接扩展，请打开浏览器并确认 bsk 扩展在线"
                browsers_tone = "warn"
            else:
                parts: list[str] = []
                any_issue = False
                for b in browsers[:3]:
                    bname = str(b.get("name") or "浏览器")
                    ext_v = str(b.get("extension_version") or "")
                    flags: list[str] = []
                    if b.get("unresponsive"):
                        flags.append("无响应")
                        any_issue = True
                    if b.get("version_skew"):
                        flags.append("版本漂移")
                        any_issue = True
                    segment = f"{bname} 扩展 {ext_v}" if ext_v else bname
                    if flags:
                        segment += f"（{'/'.join(flags)}）"
                    parts.append(segment)
                if browser_count > 3:
                    parts.append(f"等 {browser_count} 个")
                browsers_detail = _sanitize_text("；".join(parts), max_len=96)
                browsers_tone = "warn" if any_issue else "ok"
        else:
            browsers_val = "待探测"
            browsers_detail = "按需体检后展示已连浏览器及扩展版本"
            browsers_tone = "neutral"

        # --- 3. 活跃会话 KPI ---
        sessions_val = f"{active_sessions} / {max_sessions}"
        sessions_detail = (
            f"不确定台账 {uncertain_count} 条 · 空闲 {int(values['idle_release_sec'])} 秒释放"
            f" · 累计 {started_total} 次"
        )
        if uncertain_count > 0:
            sessions_tone = "warn"
        elif active_sessions > 0:
            sessions_tone = "ok"
        else:
            sessions_tone = "neutral"

        # --- 4. 安全沙箱 KPI（仅展示脱敏目录状态，绝不泄露本机原始路径） ---
        custom_shot = bool(str(getattr(settings, "screenshot_dir", "") or "").strip())
        custom_journal = bool(str(getattr(settings, "journal_path", "") or "").strip())
        if values["enable_download"]:
            sandbox_val = f"下载上限 {values['max_download_mb']} MB"
            sandbox_tone = "ok"
        else:
            sandbox_val = "网页下载已关闭"
            sandbox_tone = "neutral"
        if custom_shot or custom_journal:
            custom_parts = []
            if custom_shot:
                custom_parts.append("截图")
            if custom_journal:
                custom_parts.append("台账")
            sandbox_detail = (
                f"沙箱目录：downloads / observations（{'、'.join(custom_parts)}使用自定义目录）"
            )
        else:
            sandbox_detail = "沙箱目录：downloads / shots / observations（插件数据目录）"

        metrics: list[dict[str, str]] = [
            {
                "label": "BSK 引擎版本",
                "value": engine_val,
                "detail": engine_detail,
                "tone": engine_tone,
            },
            {
                "label": "已连浏览器",
                "value": browsers_val,
                "detail": browsers_detail,
                "tone": browsers_tone,
            },
            {
                "label": "活跃会话",
                "value": sessions_val,
                "detail": sessions_detail,
                "tone": sessions_tone,
            },
            {
                "label": "安全沙箱",
                "value": sandbox_val,
                "detail": sandbox_detail,
                "tone": sandbox_tone,
            },
        ]

        # --- 只读安全态势标签（Badges） ---
        admin_only = bool(getattr(settings, "admin_only", True))
        enable_evaluate = bool(getattr(settings, "enable_evaluate", False))
        enable_upload = bool(getattr(settings, "enable_upload", False))
        manage_daemon = bool(getattr(settings, "manage_daemon", False))
        badges: list[dict[str, str]] = [
            {
                "label": "仅管理员: 已开启" if admin_only else "仅管理员: 已关闭",
                "tone": "ok" if admin_only else "warn",
            },
            {
                "label": "JS 执行: 已开启" if enable_evaluate else "JS 执行: 已关闭",
                "tone": "warn" if enable_evaluate else "ok",
            },
            {
                "label": "本地上传: 已开启" if enable_upload else "本地上传: 已关闭",
                "tone": "warn" if enable_upload else "ok",
            },
            {
                "label": "托管守护: 开启" if manage_daemon else "托管守护: 关闭",
                "tone": "neutral",
            },
        ]

        # --- 告警列表（<= 4 条，全部脱敏） ---
        warnings: list[str] = []
        if probe:
            for item in probe.get("health_warnings") or ():
                if item and item not in warnings:
                    warnings.append(_sanitize_text(item, max_len=180))
            if probe.get("error"):
                err_msg = _sanitize_text(probe["error"], max_len=180)
                if err_msg and err_msg not in warnings:
                    warnings.append(err_msg)
        if uncertain_count > 0:
            warnings.append(
                f"当前存在 {uncertain_count} 条不确定操作会话，建议核查台账或释放会话。"
            )
        if not admin_only:
            warnings.append("当前已关闭「仅管理员可用」，所有对话用户均可操控已登录浏览器。")
        if enable_evaluate:
            warnings.append("当前已开启任意 JS 执行能力，高危权限项请在 AstrBot 原生插件配置页管理。")
        warnings = warnings[:4]

        # --- 整体状态推导 ---
        if not values["enabled"]:
            state = "disabled"
            state_label = "已停用"
            summary = "浏览器协作已在配置中停用，开启后即可恢复使用。"
        elif probe and (not probe.get("bsk_found") or probe.get("error")):
            state = "unavailable"
            state_label = "环境未就绪"
            summary = "未检测到可用的 bsk 环境，请确认 bsk 已安装并查看告警提示。"
        elif (
            uncertain_count > 0
            or (
                probe
                and (
                    bool(probe.get("health_warnings"))
                    or int(probe.get("skew_count") or 0) > 0
                    or len(probe.get("browsers") or ()) == 0
                    or any(b.get("unresponsive") for b in (probe.get("browsers") or ()))
                )
            )
        ):
            state = "degraded"
            state_label = "需关注"
            summary = (
                f"活跃会话 {active_sessions}/{max_sessions}；检测到环境、版本或会话告警，建议排查。"
            )
        elif probe:
            state = "ready"
            state_label = "运行就绪"
            browser_n = len(probe.get("browsers") or ())
            summary = f"已连 {browser_n} 个浏览器，活跃会话 {active_sessions}/{max_sessions}，沙箱保护正常。"
        else:
            state = "ready"
            state_label = "已启用"
            summary = (
                f"活跃会话 {active_sessions}/{max_sessions}；按需点击「立即体检 BSK 环境」核对版本与连接。"
            )

        return {
            "schema": CAPABILITY_STATUS_SCHEMA,
            "state": state,
            "state_label": state_label[:32],
            "summary": _sanitize_text(summary, max_len=160),
            "version": self._version[:32],
            "metrics": metrics,
            "badges": badges,
            "warnings": warnings,
            "values": values,
            "revision": revision,
        }

    # ------------------------------------------------------------------
    # 安全快捷配置热更新（严格 8 项白名单）
    # ------------------------------------------------------------------

    def update_settings(self, changes: Any) -> dict[str, Any]:
        """校验、持久化并热更新 8 项安全运行参数；拒绝一切高危或未知键。"""
        validated, rejected, err = _validate_safe_changes(changes)
        if err:
            return {
                "ok": False,
                "error": err,
                "message": err,
                "rejected_keys": rejected,
            }
        if not validated:
            values = self._safe_values()
            return {
                "ok": True,
                "message": "没有需要保存的配置变更。",
                "updated": [],
                "values": values,
                "revision": self._compute_revision(values),
                "status": self.get_status(),
            }

        raw_cfg = getattr(self._plugin, "_raw_config", None)
        if raw_cfg is None or not (
            isinstance(raw_cfg, dict)
            or (hasattr(raw_cfg, "__getitem__") and hasattr(raw_cfg, "__setitem__"))
        ):
            raw_cfg = {}
            self._plugin._raw_config = raw_cfg

        # 快照变更前的原始值，保存失败时完整回滚。
        sentinel = object()
        backup: dict[str, Any] = {}
        for key in validated:
            try:
                backup[key] = raw_cfg[key]
            except (KeyError, TypeError):
                backup[key] = sentinel

        try:
            for key, val in validated.items():
                raw_cfg[key] = val
            save_fn = getattr(raw_cfg, "save_config", None)
            if callable(save_fn):
                save_fn()
        except Exception as exc:  # noqa: BLE001
            for key, old_val in backup.items():
                try:
                    if old_val is sentinel:
                        if isinstance(raw_cfg, dict):
                            raw_cfg.pop(key, None)
                    else:
                        raw_cfg[key] = old_val
                except Exception:  # noqa: BLE001
                    pass
            self._logger.warning("[bsk_browser] 保存快捷配置失败：%r", exc)
            return {
                "ok": False,
                "error": "持久化插件配置失败，未应用变更。",
                "message": "持久化插件配置失败，未应用变更。",
            }

        # 使用 dataclasses.replace 仅替换已校验的 8 项安全字段，
        # 数学上保证高危字段与注入的 data_dir 绝不会被改写或漂移。
        new_settings = dataclasses.replace(self._plugin.settings, **validated)
        apply_fn = getattr(self._plugin, "_apply_runtime_settings", None)
        if callable(apply_fn):
            apply_fn(new_settings)
        else:
            self._plugin.settings = new_settings
            service = getattr(self._plugin, "service", None)
            if service is not None:
                svc_apply = getattr(service, "apply_settings", None)
                if callable(svc_apply):
                    svc_apply(new_settings)
                else:
                    service.settings = new_settings

        values = self._safe_values()
        return {
            "ok": True,
            "message": f"已保存 {len(validated)} 项安全运行参数并热生效。",
            "updated": sorted(validated.keys()),
            "values": values,
            "revision": self._compute_revision(values),
            "status": self.get_status(),
        }

    # ------------------------------------------------------------------
    # 3 项安全运维动作
    # ------------------------------------------------------------------

    async def run_action(self, action_id: str) -> dict[str, Any]:
        """执行能力面板声明的安全运维动作：probe_status / reap_idle / release_all。"""
        act = str(action_id or "").strip()

        if act == "probe_status":
            return await self._action_probe_status()
        if act == "reap_idle":
            return await self._action_reap_idle()
        if act == "release_all":
            return await self._action_release_all()

        return {
            "ok": False,
            "message": f"不支持的面板动作：{act or '(空)'}",
        }

    async def _action_probe_status(self) -> dict[str, Any]:
        service = self._plugin.service
        # 主动体检时刷新 CLI 版本缓存，确保及时发现升级后的版本漂移。
        if hasattr(service, "_cached_cli_version"):
            service._cached_cli_version = None
        try:
            info = await asyncio.wait_for(
                service.status("__cep_probe__"),
                timeout=PROBE_ACTION_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "message": "BSK 环境体检超时，请确认本机 bsk daemon 状态正常。",
                "status": self.get_status(),
            }
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("[bsk_browser] BSK 环境体检异常：%r", exc)
            return {
                "ok": False,
                "message": f"BSK 环境体检失败：{_sanitize_text(str(exc), max_len=120)}",
                "status": self.get_status(),
            }

        snap = self.record_status_probe(info)
        status_payload = self.get_status()
        if not snap.get("bsk_found"):
            msg = "体检完成：未检测到可用的 bsk 命令行工具，请先安装并配置路径。"
        elif snap.get("error"):
            msg = f"体检完成：检测到异常（{snap['error']}）。"
        elif snap.get("health_warnings"):
            msg = f"体检完成：发现 {len(snap['health_warnings'])} 条版本或协议告警，请查看面板提示。"
        else:
            cli_v = snap.get("cli_version") or "未知"
            daemon_v = snap.get("daemon_version") or "未运行"
            browser_n = len(snap.get("browsers") or ())
            msg = f"体检完成：CLI {cli_v} / Daemon {daemon_v}，已连接 {browser_n} 个浏览器。"

        return {
            "ok": True,
            "message": msg,
            "status": status_payload,
        }

    async def _action_reap_idle(self) -> dict[str, Any]:
        try:
            reaped = int(await self._plugin.service.sessions.reap_idle())
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("[bsk_browser] 清理空闲会话异常：%r", exc)
            return {
                "ok": False,
                "message": f"清理空闲会话失败：{_sanitize_text(str(exc), max_len=120)}",
                "status": self.get_status(),
            }
        self.sync_activity_leases()
        msg = (
            f"已清理 {reaped} 个空闲浏览器会话。"
            if reaped > 0
            else "当前没有达到空闲阈值的可清理会话。"
        )
        return {
            "ok": True,
            "reaped": reaped,
            "message": msg,
            "status": self.get_status(),
        }

    async def _action_release_all(self) -> dict[str, Any]:
        try:
            released = int(await self._plugin.service.sessions.release_all())
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("[bsk_browser] 释放全部会话异常：%r", exc)
            return {
                "ok": False,
                "message": f"释放会话失败：{_sanitize_text(str(exc), max_len=120)}",
                "status": self.get_status(),
            }
        self.release_all_activity_leases(outcome="released")
        msg = (
            f"已释放 {released} 个由本插件创建的浏览器会话。"
            if released > 0
            else "当前没有运行中的本插件浏览器会话。"
        )
        return {
            "ok": True,
            "released": released,
            "message": msg,
            "status": self.get_status(),
        }

    # ------------------------------------------------------------------
    # 可选已有 CEP v2 活动租约集成（默认拒绝 / 未授权时 O(1) 静默无操作）
    # ------------------------------------------------------------------

    def has_activity_lease_support(self) -> bool:
        return (
            self._api is not None
            and bool(self._ext_token)
            and callable(getattr(self._api, "begin_activity_lease", None))
        )

    def _resolve_lease_target(self, user_id: str) -> dict[str, str] | None:
        """向宿主查询当前私聊窗口是否已显式授予 ``activity_lease.manage``（默认拒绝）。"""
        if not self.has_activity_lease_support() or not user_id:
            return None
        get_target = getattr(self._api, "get_extension_target", None)
        if callable(get_target):
            try:
                target = get_target(
                    extension_id=PLUGIN_ID,
                    extension_token=self._ext_token,
                    user_id=user_id,
                )
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(target, dict) or not target.get("ok"):
                return None
            caps = target.get("capabilities") or ()
            if ACTIVITY_LEASE_CAPABILITY not in caps:
                return None
            return {
                "user_id": str(target.get("user_id") or user_id),
                "account_id": str(target.get("account_id") or ""),
                "role_id": str(target.get("role_id") or ""),
                "window_id": str(target.get("window_id") or ""),
            }
        return {
            "user_id": user_id,
            "account_id": "",
            "role_id": "",
            "window_id": "",
        }

    def touch_activity_lease(self, session_key: str, *, user_id: str = "") -> bool:
        """在活跃浏览器会话期间轻轻持有或续期活动租约（未授权时静默无操作）。"""
        key = str(session_key or "").strip()
        uid = str(user_id or "").strip()
        if not key or not uid or not self.has_activity_lease_support():
            return False

        target = self._resolve_lease_target(uid)
        if target is None:
            return False

        lease_id = _lease_id_for_key(key)
        idle_sec = float(getattr(self._plugin.settings, "idle_release_sec", 240.0) or 240.0)
        ttl_seconds = max(LEASE_TTL_MIN_SEC, min(LEASE_TTL_MAX_SEC, idle_sec))

        existing = self._active_leases.get(key)
        if (
            existing is not None
            and existing.get("lease_id") == lease_id
            and existing.get("user_id") == target["user_id"]
            and existing.get("window_id") == target["window_id"]
        ):
            hb_fn = getattr(self._api, "heartbeat_activity_lease", None)
            if callable(hb_fn):
                try:
                    res = hb_fn(
                        lease_id,
                        extension_id=PLUGIN_ID,
                        extension_token=self._ext_token,
                        ttl_seconds=ttl_seconds,
                        user_id=target["user_id"],
                        account_id=target["account_id"],
                        role_id=target["role_id"],
                        window_id=target["window_id"],
                    )
                    if isinstance(res, dict) and res.get("ok"):
                        return True
                    err = str(res.get("error") or res.get("reason") or "") if isinstance(res, dict) else ""
                    if err and err != "target_not_found":
                        self._active_leases.pop(key, None)
                        return False
                except Exception:  # noqa: BLE001
                    return False

        begin_fn = getattr(self._api, "begin_activity_lease", None)
        if not callable(begin_fn):
            return False
        try:
            res = begin_fn(
                lease_id,
                extension_id=PLUGIN_ID,
                extension_token=self._ext_token,
                user_id=target["user_id"],
                account_id=target["account_id"],
                role_id=target["role_id"],
                window_id=target["window_id"],
                source_plugin=PLUGIN_ID,
                kind="browser_assist",
                label="正在协作操作浏览器",
                ttl_seconds=ttl_seconds,
            )
        except Exception:  # noqa: BLE001
            return False

        if isinstance(res, dict) and res.get("ok"):
            self._active_leases[key] = {
                "lease_id": lease_id,
                **target,
            }
            return True
        return False

    def release_activity_lease(self, session_key: str, *, outcome: str = "completed") -> bool:
        """结束指定会话键对应的活动租约；不存在或失败时静默返回。"""
        record = self._active_leases.pop(str(session_key or "").strip(), None)
        if record is None or self._api is None or not self._ext_token:
            return False
        end_fn = getattr(self._api, "end_activity_lease", None)
        if not callable(end_fn):
            return False
        try:
            res = end_fn(
                record["lease_id"],
                extension_id=PLUGIN_ID,
                extension_token=self._ext_token,
                outcome=outcome,
                summary="浏览器会话已结束",
                user_id=record.get("user_id") or None,
                account_id=record.get("account_id") or "",
                role_id=record.get("role_id") or "",
                window_id=record.get("window_id") or "",
            )
            return bool(isinstance(res, dict) and res.get("ok"))
        except Exception:  # noqa: BLE001
            return False

    def sync_activity_leases(self) -> int:
        """清理已不在活跃会话池中的活动租约。无租约时 O(1) 直接返回。"""
        if not self._active_leases:
            return 0
        stats = self._read_session_stats()
        details = stats.get("details") if isinstance(stats.get("details"), list) else []
        live_keys = {
            str(item.get("key") or "")
            for item in details
            if isinstance(item, dict) and item.get("key")
        }
        stale = [key for key in list(self._active_leases.keys()) if key not in live_keys]
        ended = 0
        for key in stale:
            if self.release_activity_lease(key, outcome="session_closed"):
                ended += 1
        return ended

    def release_all_activity_leases(self, *, outcome: str = "released") -> int:
        """释放全部由本插件持有的活动租约。"""
        if not self._active_leases:
            return 0
        ended = 0
        for key in list(self._active_leases.keys()):
            if self.release_activity_lease(key, outcome=outcome):
                ended += 1
        return ended

    # ------------------------------------------------------------------
    # 可选 CEP v2 角色控制徽章解析（agent_name / controller_color / project）
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_hex_color(raw: Any) -> str:
        if not isinstance(raw, str):
            return ""
        token = raw.strip()
        if len(token) == 7 and token[0] == "#" and all(
            ch in "0123456789abcdefABCDEF" for ch in token[1:]
        ):
            return token.lower()
        return ""

    async def resolve_controller_identity(
        self, *, user_id: str = "", platform_id: str = ""
    ) -> dict[str, str]:
        """从已绑定的陪伴小屋 CEP v2 读取当前角色公开昵称与主题色，用于浏览器控制条徽章。

        严格通过纯鸭子类型 ``extension_api`` 读取公开身份字段，不导入陪伴插件内部代码；
        未安装陪伴插件、未授权或查询失败时静默返回空字典。
        """
        api = self._api
        if api is None or not self._is_plugin_alive():
            return {}

        uid = str(user_id or "").strip()
        pid = str(platform_id or "").strip()
        role_name = ""
        theme_color = ""

        # 1. 优先尝试 CEP v2 公开身份接口（companion.role-public-identity.v1）
        pub_fn = getattr(api, "get_role_public_identity", None)
        if callable(pub_fn) and uid:
            try:
                raw_pub = pub_fn(
                    user_id=uid,
                    platform_id=pid,
                    extension_id=PLUGIN_ID,
                    extension_token=self._ext_token,
                )
                if inspect.isawaitable(raw_pub):
                    raw_pub = await raw_pub
                if isinstance(raw_pub, dict) and raw_pub.get("ok"):
                    role_name = _sanitize_text(
                        raw_pub.get("display_name") or raw_pub.get("persona_name") or "",
                        max_len=64,
                    )
                    for color_key in (
                        "controller_color",
                        "theme_color",
                        "accent_color",
                        "badge_color",
                        "color",
                    ):
                        theme_color = self._clean_hex_color(raw_pub.get(color_key))
                        if theme_color:
                            break
            except Exception as exc:  # noqa: BLE001
                self._logger.debug("[bsk_browser] 读取 CEP 角色公开身份失败（已忽略）：%r", exc)

        # 2. 兜底尝试中性陪伴快照接口（仅当上面未拿到昵称或颜色时）
        if not role_name or not theme_color:
            snap_fn = getattr(api, "get_companion_snapshot", None)
            if callable(snap_fn) and uid:
                try:
                    raw_snap = snap_fn(user_id=uid)
                    if inspect.isawaitable(raw_snap):
                        raw_snap = await raw_snap
                    if isinstance(raw_snap, dict):
                        if not role_name:
                            role_name = _sanitize_text(
                                raw_snap.get("role_display_name")
                                or raw_snap.get("display_name")
                                or raw_snap.get("role_name")
                                or "",
                                max_len=64,
                            )
                        if not theme_color:
                            for color_key in (
                                "controller_color",
                                "theme_color",
                                "accent_color",
                            ):
                                theme_color = self._clean_hex_color(raw_snap.get(color_key))
                                if theme_color:
                                    break
                except Exception as exc:  # noqa: BLE001
                    self._logger.debug("[bsk_browser] 读取 CEP 陪伴快照失败（已忽略）：%r", exc)

        if not role_name:
            return {}

        result: dict[str, str] = {
            "agent_name": f"{role_name} · AstrBot"[:80],
            "project": "AstrBot",
        }
        if theme_color:
            result["controller_color"] = theme_color
        return result
