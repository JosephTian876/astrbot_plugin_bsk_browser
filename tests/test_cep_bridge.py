"""CEP v2 通用能力桥接适配层（``cep_bridge.py``）全面单元测试与安全/AST 守护测试。

覆盖范围：
1. 独立运行与旧版宿主静默降级（无 ``private_companion``、未激活、旧协议、异常隔离）；
2. 启动顺序竞态与热重载韧性（``initialize()`` 主动探测 + ``on_companion_cep_ready`` 零轮询 + ``terminate()`` 令牌清理）；
3. 严格安全边界（绝不注册 ``web.fetch_article`` / 任何服务提供方；绝不泄露本机非沙箱路径或白名单 ID；只读安全态势标签）；
4. 快捷配置白名单（仅 8 项安全运行参数；原子拒绝 10 项高危键与非法边界；``save_config()`` 持久化与异常回滚；运行时热生效）；
5. 3 项安全运维动作（``probe_status`` 含版本漂移检测、``reap_idle``、``release_all`` 含二次确认文案）；
6. 可选已有 CEP v2 ``activity_lease`` 集成（默认 fail-closed 静默无操作；授权后 begin/heartbeat/end 全生命周期）；
7. AST 与架构卫生守护（``cep_bridge.py`` 位于顶层且零 ``astrbot``/``logging``/``private_companion``/``subprocess`` 导入，``bsk/`` 洁净）。
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
import math
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ASTRBOT_ROOT", os.path.join(os.path.expanduser("~"), ".astrbot"))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cep_bridge  # noqa: E402
from bsk.config import parse_settings  # noqa: E402
from bsk.models import BskResult  # noqa: E402
from bsk.service import BskService  # noqa: E402
from cep_bridge import (  # noqa: E402
    ACTIVITY_LEASE_CAPABILITY,
    CAPABILITY_PANEL_PROTOCOL,
    CAPABILITY_STATUS_SCHEMA,
    COMPANION_PLUGIN_ID,
    EXTENSION_DISPLAY_NAME,
    FORBIDDEN_HIGH_RISK_KEYS,
    PANEL_CONFIG_ROUTE,
    PANEL_ICON,
    PANEL_ID,
    PANEL_PRIORITY,
    PANEL_SLOT,
    PANEL_SUBTITLE,
    PANEL_TITLE,
    PLUGIN_ID,
    SAFE_SETTINGS_KEYS,
    BskCepBridge,
    build_panel_actions,
    build_settings_schema,
)


# ----------------------------------------------------------------------
# 测试替身：纯鸭子类型 CEP v2 宿主 + 可保存配置 + 隔离加载 main.py
# ----------------------------------------------------------------------


class _SaveableConfig(dict):
    """模拟 AstrBotConfig：dict 子类并带 ``save_config()``。"""

    def __init__(self, *args: Any, fail_on_save: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.save_calls: int = 0
        self.fail_on_save = fail_on_save

    def save_config(self) -> None:
        if self.fail_on_save:
            raise OSError("disk full")
        self.save_calls += 1


class _FakeCompanionAPI:
    """纯鸭子类型 CEP v2 宿主 API 替身（零内部依赖）。"""

    def __init__(
        self,
        *,
        support_panels: bool = True,
        panel_protocol: str = CAPABILITY_PANEL_PROTOCOL,
        support_display_name: bool = True,
        raise_on_panel_register: bool = False,
        grant_activity_lease: bool = False,
        granted_user_id: str = "u-1001",
    ) -> None:
        self._support_panels = support_panels
        self._panel_protocol = panel_protocol
        self._support_display_name = support_display_name
        self._raise_on_panel_register = raise_on_panel_register
        self.grant_activity_lease = grant_activity_lease
        self.granted_user_id = granted_user_id

        self.panels: dict[str, dict[str, Any]] = {}
        self.panel_register_calls: list[dict[str, Any]] = []
        self.panel_unregister_calls: list[str] = []

        self.extensions: dict[str, dict[str, Any]] = {}
        self.extension_register_calls: list[dict[str, Any]] = []
        self.extension_unregister_calls: list[tuple[str, str]] = []

        self.service_provider_calls: list[dict[str, Any]] = []

        self.leases: dict[str, dict[str, Any]] = {}
        self.lease_events: list[tuple[str, str, dict[str, Any]]] = []

        if not support_panels:
            # 模拟旧版宿主完全没有 register_capability_panel 方法。
            self.register_capability_panel = None  # type: ignore[assignment]

    def capabilities(self) -> dict[str, Any]:
        primitives = ["register_extension", "get_extension_target", "activity_lease"]
        protocols: dict[str, str] = {}
        if self._support_panels:
            primitives.extend(["register_capability_panel", "unregister_capability_panel", "cep_ready_hook"])
            protocols["capability_panels"] = self._panel_protocol
        return {
            "cep": "cep.v2",
            "protocols": protocols,
            "capability_panels": self._panel_protocol if self._support_panels else "",
            "cep_v2_primitives": primitives,
            "extension_data_capabilities": [ACTIVITY_LEASE_CAPABILITY],
        }

    def register_capability_panel(self, panel_id: str, **kwargs: Any) -> str:
        if self._raise_on_panel_register:
            raise RuntimeError("panel boom")
        tok = f"pt-{len(self.panel_register_calls) + 1}"
        entry = {"panel_id": panel_id, "tok": tok, **kwargs}
        self.panels[tok] = entry
        self.panel_register_calls.append(entry)
        return tok

    def unregister_capability_panel(self, tok: str) -> bool:
        self.panel_unregister_calls.append(tok)
        return self.panels.pop(tok, None) is not None

    def register_service_provider(self, *args: Any, **kwargs: Any) -> str:
        self.service_provider_calls.append({"args": args, "kwargs": kwargs})
        return "svc-1"

    def register_extension(self, extension_id: str, **kwargs: Any) -> str:
        if not self._support_display_name and "display_name" in kwargs:
            raise TypeError("unexpected keyword argument 'display_name'")
        etok = f"et-{len(self.extension_register_calls) + 1}"
        entry = {"extension_id": extension_id, "etok": etok, **kwargs}
        self.extensions[extension_id] = entry
        self.extension_register_calls.append(entry)
        return etok

    def unregister_extension(self, extension_id: str, *, extension_token: str = "") -> bool:
        self.extension_unregister_calls.append((extension_id, extension_token))
        return self.extensions.pop(extension_id, None) is not None

    def get_extension_target(
        self,
        *,
        extension_id: str,
        extension_token: str,
        user_id: str = "",
        **_: Any,
    ) -> dict[str, Any]:
        ext = self.extensions.get(extension_id)
        if ext is None or ext.get("etok") != extension_token:
            return {"ok": False, "error": "unregistered_extension"}
        if not self.grant_activity_lease or (user_id and user_id != self.granted_user_id):
            return {"ok": False, "error": "account_not_authorized"}
        return {
            "ok": True,
            "user_id": self.granted_user_id,
            "account_id": f"acc-{self.granted_user_id}",
            "role_id": "role-main",
            "window_id": "win-priv-1",
            "capabilities": [ACTIVITY_LEASE_CAPABILITY],
        }

    def begin_activity_lease(self, lease_id: str, **kwargs: Any) -> dict[str, Any]:
        if not self.grant_activity_lease:
            return {"ok": False, "error": "capability_denied"}
        self.leases[lease_id] = dict(kwargs)
        self.lease_events.append(("begin", lease_id, dict(kwargs)))
        return {"ok": True, "active": True, "lease_id": lease_id}

    def heartbeat_activity_lease(self, lease_id: str, **kwargs: Any) -> dict[str, Any]:
        if lease_id not in self.leases:
            return {"ok": False, "error": "target_not_found"}
        self.leases[lease_id].update(kwargs)
        self.lease_events.append(("heartbeat", lease_id, dict(kwargs)))
        return {"ok": True, "active": True, "lease_id": lease_id}

    def end_activity_lease(self, lease_id: str, **kwargs: Any) -> dict[str, Any]:
        existed = self.leases.pop(lease_id, None) is not None
        self.lease_events.append(("end", lease_id, dict(kwargs)))
        return {"ok": existed, "ended": existed, "lease_id": lease_id}


class _FakeRunner:
    """永不起真实子进程的假 BskRunner，可定制 status / version 返回。"""

    def __init__(
        self,
        *,
        cli_version: str = "bsk 0.7.1",
        status_data: dict[str, Any] | None = None,
        resolve_error: Exception | None = None,
        resolved_path: str = r"Z:\MockTools\bin\bsk.exe",
    ) -> None:
        self.default_timeout = 60.0
        self.session_idle_sec: float | None = 300.0
        self.calls: list[list[str]] = []
        self.cli_version_text = cli_version
        self.status_data = status_data
        self.resolve_error = resolve_error
        self.resolved_path = resolved_path

    def resolve(self) -> str:
        if self.resolve_error is not None:
            raise self.resolve_error
        return self.resolved_path

    async def run(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        expect_json: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> BskResult:
        del timeout, expect_json, extra_env
        call = list(args)
        self.calls.append(call)
        if call == ["--version"]:
            return BskResult(ok=True, exit_code=0, stdout=self.cli_version_text)
        if call == ["status", "--json"]:
            return BskResult(ok=True, exit_code=0, data=self.status_data or {})
        if call[:2] == ["session", "start"]:
            return BskResult(
                ok=True,
                exit_code=0,
                data={"session_id": "mnaa", "browser_instance_id": "inst-edge-1", "agent_window_id": 7},
            )
        if call[:2] == ["session", "stop"]:
            return BskResult(ok=True, exit_code=0, data={})
        if call[:2] == ["session", "list"]:
            return BskResult(ok=True, exit_code=0, data=[])
        return BskResult(ok=True, exit_code=0, data={})

    async def run_or_raise(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> BskResult:
        return await self.run(args, timeout=timeout, expect_json=expect_json)


class _FakeTool:
    def __init__(self, name: str, handler=None) -> None:
        self.name = name
        self.description = ""
        self.parameters: dict[str, Any] = {}
        self.handler = handler
        self.active = True


class _FakeLlmToolsRegistry:
    def __init__(self) -> None:
        self.func_list: list[_FakeTool] = []

    def register(self, name: str, handler) -> None:
        self.func_list = [t for t in self.func_list if t.name != name]
        self.func_list.append(_FakeTool(name=name, handler=handler))

    def get_func(self, name: str) -> _FakeTool | None:
        for tool in self.func_list:
            if tool.name == name:
                return tool
        return None


@contextlib.contextmanager
def _load_main_isolated():
    """在完全脱离真实 AstrBot 运行时的情况下加载顶层 ``main.py`` + ``cep_bridge.py``。"""
    registry = _FakeLlmToolsRegistry()

    class _FakeFilter:
        @staticmethod
        def llm_tool(name: str):
            def _dec(fn):
                registry.register(name, fn)
                return fn

            return _dec

    class _FakeStar:
        def __init__(self, context) -> None:
            self.context = context

    tmp_dir = tempfile.TemporaryDirectory(prefix="bsk-cep-test-")

    class _FakeStarTools:
        @staticmethod
        def get_data_dir(plugin_name: str) -> str:
            return str(Path(tmp_dir.name) / plugin_name)

    fake_logger = SimpleNamespace(
        debug=lambda *a, **kw: None,
        info=lambda *a, **kw: None,
        warning=lambda *a, **kw: None,
        error=lambda *a, **kw: None,
        exception=lambda *a, **kw: None,
    )

    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")
    api_mod.logger = fake_logger
    event_mod = types.ModuleType("astrbot.api.event")
    event_mod.AstrMessageEvent = object
    event_mod.filter = _FakeFilter
    star_mod = types.ModuleType("astrbot.api.star")
    star_mod.Context = object
    star_mod.Star = _FakeStar
    star_mod.StarTools = _FakeStarTools
    core_mod = types.ModuleType("astrbot.core")
    provider_mod = types.ModuleType("astrbot.core.provider")
    register_mod = types.ModuleType("astrbot.core.provider.register")
    register_mod.llm_tools = registry

    pkg_name = "_bsk_cep_test_pkg"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(PROJECT_ROOT)]
    spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", PROJECT_ROOT / "main.py")
    assert spec is not None and spec.loader is not None
    main_mod = importlib.util.module_from_spec(spec)

    stub_modules = {
        "astrbot": astrbot_mod,
        "astrbot.api": api_mod,
        "astrbot.api.event": event_mod,
        "astrbot.api.star": star_mod,
        "astrbot.core": core_mod,
        "astrbot.core.provider": provider_mod,
        "astrbot.core.provider.register": register_mod,
        pkg_name: pkg_mod,
        f"{pkg_name}.main": main_mod,
    }
    try:
        with patch.dict(sys.modules, stub_modules):
            spec.loader.exec_module(main_mod)
            yield main_mod, registry
    finally:
        tmp_dir.cleanup()


def _make_star_stub(api: Any, *, activated: bool = True, plugin_id: str = COMPANION_PLUGIN_ID) -> Any:
    return SimpleNamespace(
        root_dir_name=plugin_id,
        name=plugin_id,
        activated=activated,
        star_cls=SimpleNamespace(extension_api=api),
    )


def _make_context_with_stars(stars: list[Any] | None = None, *, has_get_all_stars: bool = True) -> Any:
    if not has_get_all_stars:
        return SimpleNamespace(get_config=lambda: {})
    return SimpleNamespace(
        get_config=lambda: {},
        get_all_stars=lambda: list(stars or []),
    )


def _make_plugin_double(
    raw_config: dict[str, Any] | None = None,
    *,
    stars: list[Any] | None = None,
    runner: _FakeRunner | None = None,
    data_dir: str = "",
) -> Any:
    cfg = raw_config if raw_config is not None else _SaveableConfig()
    settings = parse_settings(cfg, data_dir=data_dir)
    fake_runner = runner or _FakeRunner()
    service = BskService(settings, runner=fake_runner)  # type: ignore[arg-type]

    class _PluginDouble:
        def __init__(self) -> None:
            self.context = _make_context_with_stars(stars)
            self._raw_config = cfg
            self._data_dir = data_dir
            self.settings = settings
            self.service = service
            self._closed = False

        def _apply_runtime_settings(self, new_settings: Any) -> None:
            self.settings = new_settings
            self.service.apply_settings(new_settings)

    return _PluginDouble()


# ----------------------------------------------------------------------
# 1. 独立运行、旧版宿主降级、零轮询就绪钩子与清理
# ----------------------------------------------------------------------


class TestCepLifecycleAndDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_no_companion_is_silent_noop(self) -> None:
        with _load_main_isolated() as (main_mod, _):
            ctx = _make_context_with_stars([])
            plugin = main_mod.BskBrowserPlugin(ctx, config={"enabled": True})
            plugin.service.runner = _FakeRunner()
            plugin.service.sessions._runner = plugin.service.runner

            await plugin.initialize()
            self.assertFalse(plugin._cep_bridge.is_panel_bound)
            self.assertFalse(plugin._cep_bridge.is_extension_bound)
            await plugin.terminate()

    async def test_context_without_get_all_stars_is_silent_noop(self) -> None:
        with _load_main_isolated() as (main_mod, _):
            ctx = _make_context_with_stars(has_get_all_stars=False)
            plugin = main_mod.BskBrowserPlugin(ctx, config={"enabled": True})
            plugin.service.runner = _FakeRunner()
            plugin.service.sessions._runner = plugin.service.runner

            await plugin.initialize()
            self.assertFalse(plugin._cep_bridge.is_panel_bound)
            await plugin.terminate()

    async def test_inactive_companion_star_is_skipped(self) -> None:
        api = _FakeCompanionAPI()
        plugin = _make_plugin_double(stars=[_make_star_stub(api, activated=False)])
        bridge = BskCepBridge(plugin)

        self.assertFalse(bridge.bind_from_context())
        self.assertEqual(api.panel_register_calls, [])
        self.assertEqual(api.extension_register_calls, [])

    async def test_older_companion_without_panel_api_degrades_gracefully(self) -> None:
        api = _FakeCompanionAPI(support_panels=False, support_display_name=False)
        plugin = _make_plugin_double(stars=[_make_star_stub(api)])
        bridge = BskCepBridge(plugin)

        bound = bridge.bind_from_context()
        # 面板跳过，但旧版 CEP v2 register_extension 无 display_name 回退仍可成功
        self.assertTrue(bound)
        self.assertFalse(bridge.is_panel_bound)
        self.assertTrue(bridge.is_extension_bound)
        self.assertEqual(len(api.extension_register_calls), 1)
        self.assertNotIn("display_name", api.extension_register_calls[0])
        self.assertEqual(api.service_provider_calls, [])

    async def test_incompatible_panel_protocol_version_is_skipped(self) -> None:
        api = _FakeCompanionAPI(panel_protocol="companion.capability-panel.v99")
        plugin = _make_plugin_double(stars=[_make_star_stub(api)])
        bridge = BskCepBridge(plugin)

        bridge.bind_from_context()
        self.assertFalse(bridge.is_panel_bound)
        self.assertEqual(api.panel_register_calls, [])

    async def test_panel_registration_exception_does_not_break_plugin(self) -> None:
        api = _FakeCompanionAPI(raise_on_panel_register=True)
        plugin = _make_plugin_double(stars=[_make_star_stub(api)])
        bridge = BskCepBridge(plugin)

        bridge.bind_from_context()
        self.assertFalse(bridge.is_panel_bound)
        self.assertTrue(bridge.is_extension_bound)

    async def test_load_order_race_on_companion_cep_ready_hot_reload_and_terminate(self) -> None:
        with _load_main_isolated() as (main_mod, _):
            ctx = _make_context_with_stars([])
            plugin = main_mod.BskBrowserPlugin(ctx, config=_SaveableConfig(enabled=True))
            plugin.service.runner = _FakeRunner()
            plugin.service.sessions._runner = plugin.service.runner

            # 1. bsk_browser 先于 private_companion 启动 -> 初始未绑定
            await plugin.initialize()
            self.assertFalse(plugin._cep_bridge.is_panel_bound)

            # 2. private_companion 就绪广播 on_companion_cep_ready(api1)
            api1 = _FakeCompanionAPI()
            self.assertTrue(plugin.on_companion_cep_ready(api1))
            self.assertTrue(plugin._cep_bridge.is_panel_bound)
            self.assertTrue(plugin._cep_bridge.is_extension_bound)
            self.assertEqual(len(api1.panel_register_calls), 1)
            self.assertEqual(api1.service_provider_calls, [])

            panel_call = api1.panel_register_calls[0]
            self.assertEqual(panel_call["panel_id"], PANEL_ID)
            self.assertEqual(panel_call["plugin_id"], PLUGIN_ID)
            self.assertIs(panel_call["plugin"], plugin)
            self.assertEqual(panel_call["slot"], PANEL_SLOT)
            self.assertEqual(panel_call["title"], PANEL_TITLE)
            self.assertEqual(panel_call["subtitle"], PANEL_SUBTITLE)
            self.assertEqual(panel_call["icon"], PANEL_ICON)
            self.assertEqual(panel_call["priority"], PANEL_PRIORITY)
            self.assertEqual(panel_call["config_route"], PANEL_CONFIG_ROUTE)
            self.assertTrue(panel_call["is_active"]())

            ext_call = api1.extension_register_calls[0]
            self.assertEqual(ext_call["extension_id"], PLUGIN_ID)
            self.assertEqual(ext_call["display_name"], EXTENSION_DISPLAY_NAME)
            self.assertEqual(ext_call["capabilities"], (ACTIVITY_LEASE_CAPABILITY,))

            # 3. 幂等：重复对同一个 api1 回调不重复注册
            self.assertTrue(plugin.on_companion_cep_ready(api1))
            self.assertEqual(len(api1.panel_register_calls), 1)
            self.assertEqual(len(api1.extension_register_calls), 1)

            # 4. 热重载：private_companion 换新实例 api2 -> 先清理 api1 令牌，再绑定 api2
            api2 = _FakeCompanionAPI()
            self.assertTrue(plugin.on_companion_cep_ready(api2))
            self.assertEqual(len(api1.panel_unregister_calls), 1)
            self.assertEqual(len(api1.extension_unregister_calls), 1)
            self.assertEqual(len(api2.panel_register_calls), 1)
            self.assertEqual(len(api2.extension_register_calls), 1)

            # 5. terminate() 释放全部令牌，且终止后拒绝再绑定
            await plugin.terminate()
            self.assertFalse(plugin._cep_bridge.is_panel_bound)
            self.assertFalse(plugin._cep_bridge.is_extension_bound)
            self.assertEqual(len(api2.panel_unregister_calls), 1)
            self.assertEqual(len(api2.extension_unregister_calls), 1)
            self.assertFalse(panel_call["is_active"]())
            self.assertFalse(plugin.on_companion_cep_ready(_FakeCompanionAPI()))

    async def test_disabled_plugin_still_binds_panel_in_initialize(self) -> None:
        api = _FakeCompanionAPI()
        with _load_main_isolated() as (main_mod, _):
            ctx = _make_context_with_stars([_make_star_stub(api)])
            plugin = main_mod.BskBrowserPlugin(ctx, config=_SaveableConfig(enabled=False))
            await plugin.initialize()

            self.assertTrue(plugin._cep_bridge.is_panel_bound)
            status = plugin._cep_bridge.get_status()
            self.assertEqual(status["state"], "disabled")
            self.assertEqual(status["values"]["enabled"], False)
            await plugin.terminate()


# ----------------------------------------------------------------------
# 2. 同步 get_status()、脱敏防泄露与只读安全态势标签
# ----------------------------------------------------------------------


class TestStatusSanitizationAndSecurityBadges(unittest.TestCase):
    def test_get_status_is_sync_never_spawns_subprocesses(self) -> None:
        runner = _FakeRunner()
        plugin = _make_plugin_double(runner=runner)
        bridge = BskCepBridge(plugin)

        status = bridge.get_status()
        self.assertEqual(runner.calls, [])
        self.assertEqual(status["schema"], CAPABILITY_STATUS_SCHEMA)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(len(status["metrics"]), 4)
        self.assertEqual(
            [m["label"] for m in status["metrics"]],
            ["BSK 引擎版本", "已连浏览器", "活跃会话", "安全沙箱"],
        )
        self.assertEqual(set(status["values"].keys()), SAFE_SETTINGS_KEYS)
        self.assertTrue(status["revision"])

    def test_security_badges_reflect_default_and_high_risk_posture(self) -> None:
        plugin_safe = _make_plugin_double(
            raw_config={
                "admin_only": True,
                "enable_evaluate": False,
                "enable_upload": False,
                "manage_daemon": False,
            }
        )
        badges_safe = {b["label"]: b["tone"] for b in BskCepBridge(plugin_safe).get_status()["badges"]}
        self.assertEqual(badges_safe["仅管理员: 已开启"], "ok")
        self.assertEqual(badges_safe["JS 执行: 已关闭"], "ok")
        self.assertEqual(badges_safe["本地上传: 已关闭"], "ok")
        self.assertEqual(badges_safe["托管守护: 关闭"], "neutral")

        plugin_risky = _make_plugin_double(
            raw_config={
                "admin_only": False,
                "enable_evaluate": True,
                "enable_upload": True,
                "manage_daemon": True,
            }
        )
        status_risky = BskCepBridge(plugin_risky).get_status()
        badges_risky = {b["label"]: b["tone"] for b in status_risky["badges"]}
        self.assertEqual(badges_risky["仅管理员: 已关闭"], "warn")
        self.assertEqual(badges_risky["JS 执行: 已开启"], "warn")
        self.assertEqual(badges_risky["本地上传: 已开启"], "warn")
        self.assertEqual(badges_risky["托管守护: 开启"], "neutral")
        self.assertTrue(any("仅管理员" in w for w in status_risky["warnings"]))
        self.assertTrue(any("JS 执行" in w for w in status_risky["warnings"]))

    def test_get_status_never_leaks_non_sandbox_paths_or_sensitive_ids(self) -> None:
        secret_bsk = r"Z:\PrivateVault\tools\bsk.exe"
        secret_shot = r"Z:\PrivateVault\my_shots"
        secret_journal = r"Z:\PrivateVault\my_journal.json"
        secret_upload = r"Z:\PrivateVault\upload_box"
        secret_sock = "/var/run/private_bsk.sock"
        secret_uid = "9988776655"

        plugin = _make_plugin_double(
            raw_config={
                "bsk_path": secret_bsk,
                "screenshot_dir": secret_shot,
                "journal_path": secret_journal,
                "allowed_upload_dirs": [secret_upload],
                "allowed_users": [secret_uid],
                "enable_download": True,
                "max_download_mb": 80,
            }
        )
        bridge = BskCepBridge(plugin)
        bridge.record_status_probe(
            {
                "bsk_path": secret_bsk,
                "bsk_resolved": secret_bsk,
                "cli_version": "bsk 0.7.1",
                "daemon": {"version": "0.7.1", "protocol_version": "2.0", "pid": 1234, "sock_path": secret_sock},
                "browsers": [
                    {
                        "instance_id": "inst-priv-9",
                        "name": "Edge",
                        "extension_version": "0.7.1",
                        "unresponsive": False,
                        "version_skew": False,
                    }
                ],
                "error": rf"启动失败：找不到 {secret_bsk} 或 {secret_sock}",
                "health_warnings": [rf"配置路径 {secret_upload} 异常"],
            }
        )

        serialized = json.dumps(bridge.get_status(), ensure_ascii=False)
        for leak in (secret_bsk, secret_shot, secret_journal, secret_upload, secret_sock, secret_uid, "inst-priv-9"):
            self.assertNotIn(leak, serialized, f"状态载荷意外泄露敏感内容：{leak}")


# ----------------------------------------------------------------------
# 3. 安全快捷配置白名单、拒绝高危项、持久化与运行时热更新
# ----------------------------------------------------------------------


class TestSafeSettingsSchemaAndHotUpdate(unittest.TestCase):
    def test_schema_contains_exact_8_safe_keys_and_zero_high_risk_keys(self) -> None:
        schema = build_settings_schema()
        keys = [item["key"] for item in schema]
        self.assertEqual(len(keys), 8)
        self.assertEqual(set(keys), SAFE_SETTINGS_KEYS)
        self.assertTrue(set(keys).isdisjoint(FORBIDDEN_HIGH_RISK_KEYS))

        allowed_types = {"bool", "int", "float", "select", "text_readonly"}
        for item in schema:
            self.assertIn(item["type"], allowed_types)
            self.assertTrue(item.get("label"))
            self.assertTrue(item.get("help"))

    def test_rejects_every_high_risk_key_atomically(self) -> None:
        cfg = _SaveableConfig(enabled=True, max_sessions=3, admin_only=True, enable_evaluate=False)
        plugin = _make_plugin_double(raw_config=cfg)
        bridge = BskCepBridge(plugin)

        samples: dict[str, Any] = {
            "admin_only": False,
            "allowed_users": ["123"],
            "enable_evaluate": True,
            "evaluate_require_admin": False,
            "enable_upload": True,
            "allowed_upload_dirs": [r"Z:\AnyDir"],
            "manage_daemon": True,
            "bsk_path": "evil",
            "screenshot_dir": r"Z:\Shots",
            "journal_path": r"Z:\j.json",
        }
        self.assertEqual(set(samples.keys()), FORBIDDEN_HIGH_RISK_KEYS)

        for bad_key, bad_val in samples.items():
            with self.subTest(bad_key=bad_key):
                # 混入一个合法键验证原子拒绝（不得落地任何部分修改）
                res = bridge.update_settings({"max_sessions": 7, bad_key: bad_val})
                self.assertFalse(res["ok"])
                self.assertIn(bad_key, res["rejected_keys"])
                self.assertEqual(cfg.save_calls, 0)
                self.assertEqual(plugin.settings.max_sessions, 3)
                self.assertTrue(plugin.settings.admin_only)
                self.assertFalse(plugin.settings.enable_evaluate)

    def test_rejects_out_of_range_and_wrong_types(self) -> None:
        cfg = _SaveableConfig()
        plugin = _make_plugin_double(raw_config=cfg)
        bridge = BskCepBridge(plugin)

        bad_payloads: list[dict[str, Any]] = [
            {"enabled": "true"},
            {"enable_download": 1},
            {"max_sessions": 0},
            {"max_sessions": 11},
            {"max_sessions": True},
            {"idle_release_sec": 59},
            {"idle_release_sec": 3601},
            {"idle_release_sec": math.nan},
            {"max_page_chars": 199},
            {"max_page_chars": 50001},
            {"max_page_chars": -1},
            {"command_timeout_sec": 4.9},
            {"command_timeout_sec": 111},
            {"command_timeout_sec": math.inf},
            {"session_scope": "global"},
            {"max_download_mb": 0},
            {"max_download_mb": 501},
            {"unknown_future_key": 1},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                res = bridge.update_settings(payload)
                self.assertFalse(res["ok"])
                self.assertEqual(cfg.save_calls, 0)

    def test_valid_hot_update_persists_and_propagates_to_runtime(self) -> None:
        cfg = _SaveableConfig(admin_only=True, enable_evaluate=False, bsk_path="bsk")
        plugin = _make_plugin_double(raw_config=cfg, data_dir=r"Z:\PluginData")
        bridge = BskCepBridge(plugin)
        rev_before = bridge.get_status()["revision"]

        res = bridge.update_settings(
            {
                "enabled": False,
                "max_sessions": 6,
                "idle_release_sec": 600,
                "max_page_chars": 8000,
                "command_timeout_sec": 90.0,
                "session_scope": "user",
                "enable_download": False,
                "max_download_mb": 120,
            }
        )
        self.assertTrue(res["ok"])
        self.assertEqual(cfg.save_calls, 1)
        self.assertEqual(set(res["updated"]), SAFE_SETTINGS_KEYS)
        self.assertNotEqual(res["revision"], rev_before)

        # 验证持久化写入 _raw_config 且未破坏高危字段
        self.assertEqual(cfg["max_sessions"], 6)
        self.assertEqual(cfg["session_scope"], "user")
        self.assertTrue(cfg["admin_only"])
        self.assertFalse(cfg["enable_evaluate"])

        # 验证运行时 Settings + BskService + BskRunner + SessionManager + DaemonSupervisor 全量热生效
        self.assertFalse(plugin.settings.enabled)
        self.assertEqual(plugin.settings.max_sessions, 6)
        self.assertEqual(plugin.settings.idle_release_sec, 600.0)
        self.assertEqual(plugin.settings.max_page_chars, 8000)
        self.assertEqual(plugin.settings.command_timeout_sec, 90.0)
        self.assertEqual(plugin.settings.session_scope, "user")
        self.assertFalse(plugin.settings.enable_download)
        self.assertEqual(plugin.settings.max_download_mb, 120)
        self.assertEqual(plugin.settings.data_dir, r"Z:\PluginData")

        self.assertEqual(plugin.service.settings.max_page_chars, 8000)
        self.assertEqual(plugin.service.runner.default_timeout, 90.0)
        self.assertEqual(plugin.service.runner.session_idle_sec, 660.0)
        self.assertEqual(plugin.service.sessions._max_sessions, 6)
        self.assertEqual(plugin.service.sessions._idle_release_sec, 600.0)
        self.assertEqual(plugin.service.sessions._command_timeout, 90.0)
        self.assertEqual(plugin.service.daemon._session_idle_sec, 660)

    def test_save_config_failure_rolls_back_cleanly(self) -> None:
        cfg = _SaveableConfig(max_sessions=3, fail_on_save=True)
        plugin = _make_plugin_double(raw_config=cfg)
        bridge = BskCepBridge(plugin)

        res = bridge.update_settings({"max_sessions": 8, "session_scope": "user"})
        self.assertFalse(res["ok"])
        self.assertEqual(cfg["max_sessions"], 3)
        self.assertNotIn("session_scope", cfg)
        self.assertEqual(plugin.settings.max_sessions, 3)
        self.assertEqual(plugin.settings.session_scope, "umo")


# ----------------------------------------------------------------------
# 4. 3 项安全运维动作（probe_status / reap_idle / release_all）
# ----------------------------------------------------------------------


class TestPanelActions(unittest.IsolatedAsyncioTestCase):
    def test_panel_actions_definition_and_confirm_copy(self) -> None:
        actions = build_panel_actions()
        self.assertEqual([a["id"] for a in actions], ["probe_status", "reap_idle", "release_all"])
        release_act = actions[2]
        self.assertEqual(
            release_act["confirm"],
            "将关闭本插件创建的全部浏览器会话（不影响你手动打开的标签页），确认继续？",
        )

    async def test_probe_status_detects_version_skew_and_updates_cached_status(self) -> None:
        runner = _FakeRunner(
            cli_version="bsk 0.7.1",
            status_data={
                "daemon_version": "0.6.0",
                "protocol_version": "1.9",
                "pid": 4321,
                "browsers": [
                    {
                        "instance_id": "inst-chrome-1",
                        "browser_name": "Chrome",
                        "extension_version": "0.6.0",
                        "unresponsive": False,
                        "version_skew": True,
                    }
                ],
                "version_skew_browsers": [
                    {
                        "browser_name": "Chrome",
                        "server_version": "0.6.0",
                        "client_version": "0.5.9",
                        "server_protocol_version": "1.9",
                        "client_protocol_version": "1.8",
                    }
                ],
            },
        )
        plugin = _make_plugin_double(runner=runner)
        # 故意放一个旧 CLI 缓存，验证 probe_status 会主动清缓存重查
        plugin.service._cached_cli_version = "bsk 0.5.0"
        bridge = BskCepBridge(plugin)

        res = await bridge.run_action("probe_status")
        self.assertTrue(res["ok"])
        self.assertIn("告警", res["message"])

        status = bridge.get_status()
        self.assertEqual(status["state"], "degraded")
        self.assertIn("CLI 0.7.1", status["metrics"][0]["value"])
        self.assertIn("Daemon 0.6.0", status["metrics"][0]["value"])
        self.assertEqual(status["metrics"][0]["tone"], "warn")
        self.assertEqual(status["metrics"][1]["value"], "1 个已连接")
        self.assertIn("Chrome", status["metrics"][1]["detail"])
        self.assertTrue(any("版本" in w for w in status["warnings"]))

    async def test_probe_status_healthy_and_missing_bsk(self) -> None:
        runner_ok = _FakeRunner(
            cli_version="bsk 0.7.1",
            status_data={
                "daemon_version": "0.7.1",
                "protocol_version": "2.0",
                "pid": 1111,
                "browsers": [
                    {
                        "instance_id": "inst-edge-2",
                        "browser_name": "Edge",
                        "extension_version": "0.7.1",
                        "unresponsive": False,
                        "version_skew": False,
                    }
                ],
            },
        )
        bridge_ok = BskCepBridge(_make_plugin_double(runner=runner_ok))
        res_ok = await bridge_ok.run_action("probe_status")
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["status"]["state"], "ready")
        self.assertEqual(res_ok["status"]["metrics"][0]["tone"], "ok")
        self.assertEqual(res_ok["status"]["metrics"][1]["tone"], "ok")

        from bsk.errors import BskNotInstalled

        runner_missing = _FakeRunner(
            resolve_error=BskNotInstalled("missing", friendly=r"找不到 Z:\SecretBin\bsk.exe")
        )
        bridge_miss = BskCepBridge(_make_plugin_double(runner=runner_missing))
        res_miss = await bridge_miss.run_action("probe_status")
        self.assertTrue(res_miss["ok"])
        self.assertEqual(res_miss["status"]["state"], "unavailable")
        self.assertNotIn(r"Z:\SecretBin\bsk.exe", json.dumps(res_miss, ensure_ascii=False))

    async def test_reap_idle_and_release_all_actions_and_unknown_action(self) -> None:
        runner = _FakeRunner()
        plugin = _make_plugin_double(runner=runner, raw_config={"idle_release_sec": 60.0})
        bridge = BskCepBridge(plugin)

        # 用假时钟建两条会话：一条空闲超 60 秒，一条刚活跃
        now = [1000.0]
        plugin.service.sessions._clock = lambda: now[0]
        await plugin.service.sessions.acquire("chat:1")
        now[0] = 1070.0
        await plugin.service.sessions.acquire("chat:2")

        # reap_idle 只回收空闲的 chat:1
        res_reap = await bridge.run_action("reap_idle")
        self.assertTrue(res_reap["ok"])
        self.assertEqual(res_reap["reaped"], 1)
        self.assertEqual(plugin.service.sessions.stats()["sessions"], 1)

        # release_all 释放剩余的本插件会话（绝不使用 --all 参数）
        res_rel = await bridge.run_action("release_all")
        self.assertTrue(res_rel["ok"])
        self.assertEqual(res_rel["released"], 1)
        self.assertEqual(plugin.service.sessions.stats()["sessions"], 0)
        for call in runner.calls:
            self.assertNotIn("--all", call)

        # 未知动作返回 ok=False
        res_unknown = await bridge.run_action("drop_database")
        self.assertFalse(res_unknown["ok"])


# ----------------------------------------------------------------------
# 5. 可选 CEP v2 activity_lease 集成（默认 fail-closed 无操作，授权后生效）
# ----------------------------------------------------------------------


class TestOptionalActivityLeaseIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_ungranted_activity_lease_is_silent_noop(self) -> None:
        api = _FakeCompanionAPI(grant_activity_lease=False)
        plugin = _make_plugin_double(stars=[_make_star_stub(api)])
        bridge = BskCepBridge(plugin)
        bridge.bind_from_context()

        self.assertFalse(bridge.touch_activity_lease("chat:priv:u-1001", user_id="u-1001"))
        self.assertEqual(api.lease_events, [])

    async def test_granted_activity_lease_full_lifecycle(self) -> None:
        api = _FakeCompanionAPI(grant_activity_lease=True, granted_user_id="u-1001")
        runner = _FakeRunner()
        plugin = _make_plugin_double(
            raw_config={"idle_release_sec": 180.0},
            stars=[_make_star_stub(api)],
            runner=runner,
        )
        bridge = BskCepBridge(plugin)
        bridge.bind_from_context()

        await plugin.service.sessions.acquire("chat:priv:u-1001")

        # 1. 首次活动 -> begin_activity_lease
        self.assertTrue(bridge.touch_activity_lease("chat:priv:u-1001", user_id="u-1001"))
        self.assertEqual(len(api.lease_events), 1)
        kind, lease_id, payload = api.lease_events[0]
        self.assertEqual(kind, "begin")
        self.assertTrue(lease_id.startswith("bsk_browser:"))
        self.assertNotIn("u-1001", lease_id)
        self.assertEqual(payload["extension_id"], PLUGIN_ID)
        self.assertEqual(payload["source_plugin"], PLUGIN_ID)
        self.assertEqual(payload["ttl_seconds"], 180.0)

        # 2. 再次活动 -> heartbeat_activity_lease
        self.assertTrue(bridge.touch_activity_lease("chat:priv:u-1001", user_id="u-1001"))
        self.assertEqual(api.lease_events[1][0], "heartbeat")

        # 3. 非授权用户 -> fail-closed 静默返回 False
        self.assertFalse(bridge.touch_activity_lease("chat:priv:u-9999", user_id="u-9999"))
        self.assertEqual(len(api.lease_events), 2)

        # 4. release_all -> end_activity_lease
        res = await bridge.run_action("release_all")
        self.assertTrue(res["ok"])
        self.assertEqual(api.lease_events[-1][0], "end")
        self.assertEqual(api.leases, {})

    async def test_end_to_end_plugin_dispatch_updates_probe_and_activity_lease(self) -> None:
        api = _FakeCompanionAPI(grant_activity_lease=True, granted_user_id="u-1001")
        with _load_main_isolated() as (main_mod, _):
            ctx = _make_context_with_stars([_make_star_stub(api)])
            cfg = _SaveableConfig(enabled=True, admin_only=True, browser_instance_id="inst-edge-1")
            plugin = main_mod.BskBrowserPlugin(ctx, config=cfg)
            runner = _FakeRunner(
                cli_version="bsk 0.7.1",
                status_data={
                    "daemon_version": "0.7.1",
                    "protocol_version": "2.0",
                    "pid": 8888,
                    "browsers": [
                        {
                            "instance_id": "inst-edge-1",
                            "browser_name": "Edge",
                            "extension_version": "0.7.1",
                            "unresponsive": False,
                            "version_skew": False,
                        }
                    ],
                },
            )
            plugin.service.runner = runner
            plugin.service.sessions._runner = runner
            plugin.service.sessions._enable_request_id = False
            await plugin.initialize()

            event = SimpleNamespace(
                is_admin=lambda: True,
                get_sender_id=lambda: "u-1001",
                get_session_id=lambda: "priv:u-1001",
                unified_msg_origin="aiocqhttp:FriendMessage:u-1001",
            )

            # 1. bsk_session(action="status") 顺手刷新面板缓存快照
            out_status = await plugin.bsk_session(event, action="status")
            self.assertIn("0.7.1", out_status)
            snap = plugin._cep_bridge.get_status()
            self.assertEqual(snap["state"], "ready")
            self.assertIn("CLI 0.7.1", snap["metrics"][0]["value"])

            # 2. bsk_session(action="start") 启动会话 -> 自动挂上活动租约
            out_start = await plugin.bsk_session(event, action="start")
            self.assertIn("mnaa", out_start)
            self.assertEqual(len(api.lease_events), 1)
            self.assertEqual(api.lease_events[0][0], "begin")

            # 3. bsk_session(action="stop") 停止会话 -> 自动释放活动租约
            out_stop = await plugin.bsk_session(event, action="stop")
            self.assertIn("已停止", out_stop)
            self.assertEqual(api.lease_events[-1][0], "end")
            self.assertEqual(api.leases, {})

            await plugin.terminate()


# ----------------------------------------------------------------------
# 6. AST 与架构卫生守护（顶层定位、零内部/框架/日志导入、无服务注册）
# ----------------------------------------------------------------------


def _imported_roots(tree: ast.AST) -> list[str]:
    roots: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.extend(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                roots.append(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "attr", None) or getattr(fn, "id", None)
            if name in ("import_module", "__import__"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        roots.append(arg.value.split(".")[0])
    return roots


class TestCepBridgeAstHygiene(unittest.TestCase):
    def test_cep_bridge_is_top_level_and_never_inside_bsk_package(self) -> None:
        self.assertTrue((PROJECT_ROOT / "cep_bridge.py").is_file())
        self.assertFalse((PROJECT_ROOT / "bsk" / "cep_bridge.py").exists())

    def test_cep_bridge_zero_forbidden_imports_and_no_service_provider(self) -> None:
        src = (PROJECT_ROOT / "cep_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        roots = _imported_roots(tree)

        for forbidden in ("astrbot", "logging", "astrbot_plugin_private_companion", "subprocess"):
            self.assertNotIn(forbidden, roots, f"cep_bridge.py 违规导入 {forbidden}")

        # 绝不注册 web.fetch_article 或调用 register_service_provider
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "register_service_provider")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotEqual(node.value.strip(), "--all")
                self.assertNotEqual(node.value.strip(), "web.fetch_article")

        # 产品代码不含装饰星号
        self.assertNotIn(chr(0x2605), src)

    def test_bsk_package_preserves_zero_astrbot_and_zero_logging_invariant(self) -> None:
        for py in sorted((PROJECT_ROOT / "bsk").glob("*.py")):
            roots = _imported_roots(ast.parse(py.read_text(encoding="utf-8")))
            self.assertNotIn("astrbot", roots, f"bsk/{py.name} 违规导入 astrbot")
            self.assertNotIn("logging", roots, f"bsk/{py.name} 违规导入 logging")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
