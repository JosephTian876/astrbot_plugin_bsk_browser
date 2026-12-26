"""KV-Cache 工具前缀不变式测试：确保 ``bsk_debug`` 静态确定性注册且轮中绝不改动 ``req.func_tool``。

回归目标：
- 修复 v0.3.0–v0.3.2 中 ``bsk_load_tools`` 在工具轮中途执行 ``req.func_tool.add_tool(bsk_debug)``
  导致 LLM KV 前缀缓存失效、且与 AstrBot ``deferred_tool_search`` 不兼容的问题。

使用标准库 ``unittest`` / ``IsolatedAsyncioTestCase``，不依赖 ``pytest-asyncio``，
可同时在 ``python -m pytest -q`` 与 ``python -m unittest discover -s tests`` 下运行。
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# 钉住 ASTRBOT_ROOT，避免 import astrbot 时在插件源码目录里生成 data/ 运行期产物。
os.environ.setdefault("ASTRBOT_ROOT", os.path.join(os.path.expanduser("~"), ".astrbot"))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
MAIN_PATH = PROJECT_ROOT / "main.py"


class _FakeTool:
    def __init__(self, name: str, handler=None) -> None:
        self.name = name
        self.description = ""
        self.parameters: dict = {}
        self.handler = handler
        self.active = True
        self.always_load = False


class _FakeToolSet:
    def __init__(self, tools: list[_FakeTool] | None = None) -> None:
        self.tools: list[_FakeTool] = list(tools or [])
        self.mutated = False

    def add_tool(self, tool: _FakeTool) -> None:
        self.mutated = True
        self.tools.append(tool)

    def remove_tool(self, name: str) -> None:
        self.mutated = True
        self.tools = [t for t in self.tools if t.name != name]

    def get_tool(self, name: str) -> _FakeTool | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def names(self) -> list[str]:
        return [t.name for t in self.tools]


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
def _load_plugin_module():
    """在隔离的假 astrbot 模块桩下加载 main.py，不依赖宿主机安装环境。"""
    registry = _FakeLlmToolsRegistry()

    class _FakeFilter:
        @staticmethod
        def llm_tool(name: str):
            def _decorator(fn):
                registry.register(name, fn)
                return fn

            return _decorator

        @staticmethod
        def on_astrbot_loaded():
            def _decorator(fn):
                return fn

            return _decorator

    class _FakeStar:
        def __init__(self, context) -> None:
            self.context = context

    class _FakeStarTools:
        @staticmethod
        def get_data_dir(plugin_name: str) -> str:
            return str(PROJECT_ROOT / ".tmp_test_data" / plugin_name)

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

    pkg_name = "_bsk_kv_test_pkg"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(PROJECT_ROOT)]

    spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", MAIN_PATH)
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
    with patch.dict(sys.modules, stub_modules):
        spec.loader.exec_module(main_mod)
        yield main_mod, registry


def _make_fake_event(*, req=None):
    extras: dict = {}
    if req is not None:
        extras["provider_request"] = req
    return SimpleNamespace(
        is_admin=lambda: True,
        get_sender_id=lambda: "admin-1",
        get_session_id=lambda: "sess-1",
        unified_msg_origin="aiocqhttp:FriendMessage:1",
        get_extra=lambda key=None, default=None: extras if key is None else extras.get(key, default),
        set_extra=lambda key, val: extras.__setitem__(key, val),
    )


class TestKvCacheStaticTools(unittest.IsolatedAsyncioTestCase):
    def test_main_has_no_mid_turn_func_tool_mutation_in_ast(self) -> None:
        """静态 AST 守卫：main.py 中绝不允许出现 ``*.func_tool.add_tool`` / ``remove_tool``。"""
        tree = ast.parse(MAIN_PATH.read_text(encoding="utf-8"), filename=str(MAIN_PATH))
        forbidden_calls: list[tuple[int, str]] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in {"add_tool", "remove_tool"}
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "func_tool"
            ):
                forbidden_calls.append((node.lineno, func.attr))
        self.assertEqual(forbidden_calls, [], f"检测到轮中改动 func_tool 的调用：{forbidden_calls}")

    async def test_initialize_keeps_bsk_debug_statically_active_and_deterministic(self) -> None:
        """无论 lazy_debug_tool 为 True 还是 False，initialize() 都保持 bsk_debug 静态注册。"""
        for lazy_flag in (True, False):
            with self.subTest(lazy_debug_tool=lazy_flag):
                with tempfile.TemporaryDirectory() as tmp_dir, _load_plugin_module() as (main_mod, registry):
                    tmp_path = Path(tmp_dir)
                    ctx = SimpleNamespace(get_config=lambda: {})
                    plugin = main_mod.BskBrowserPlugin(
                        ctx,
                        config={
                            "lazy_debug_tool": lazy_flag,
                            "idle_release_sec": 0,
                            "journal_path": str(tmp_path / "sessions.json"),
                            "screenshot_dir": str(tmp_path),
                        },
                    )
                    plugin.service.recover_orphans = AsyncMock(return_value=0)
                    await plugin.initialize()
                    try:
                        debug_tool = registry.get_func("bsk_debug")
                        load_tool = registry.get_func("bsk_load_tools")
                        self.assertIsNotNone(debug_tool)
                        self.assertIsNotNone(load_tool)
                        self.assertTrue(debug_tool.active)
                        # v0.6.0 起 legacy_tools 默认关闭，bsk_load_tools 归入兼容工具默认停用
                        self.assertFalse(load_tool.active)
                        self.assertFalse(debug_tool.always_load)
                        self.assertIn("action", debug_tool.parameters.get("properties", {}))
                        self.assertEqual(len(debug_tool.parameters["properties"]), 28)
                    finally:
                        await plugin.terminate()

    async def test_bsk_load_tools_never_mutates_req_func_tool_in_classic_or_deferred_mode(self) -> None:
        """调用 bsk_load_tools(action='debug') 绝不修改 req.func_tool，且适配 4.30+/旧路径与 UMO 配置。"""
        with tempfile.TemporaryDirectory() as tmp_dir, _load_plugin_module() as (main_mod, registry):
            tmp_path = Path(tmp_dir)
            host_config: dict = {"agent": {"config": {"misc": {"tool_schema_mode": "full"}}}}
            umo_configs: dict[str, object] = {}
            seen_umos: list[str | None] = []

            def _get_config(umo: str | None = None):
                seen_umos.append(umo)
                if umo and umo in umo_configs:
                    return umo_configs[umo]
                return host_config

            ctx = SimpleNamespace(get_config=_get_config)
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "lazy_debug_tool": True,
                    "idle_release_sec": 0,
                    "journal_path": str(tmp_path / "sessions.json"),
                    "screenshot_dir": str(tmp_path),
                },
            )
            plugin.service.recover_orphans = AsyncMock(return_value=0)
            await plugin.initialize()
            try:
                # Case 1: Classic mode — even if req.func_tool does NOT contain bsk_debug, it MUST NOT be mutated.
                initial_tools = [registry.get_func("bsk_session"), registry.get_func("bsk_load_tools")]
                func_tool = _FakeToolSet([t for t in initial_tools if t is not None])
                before_snapshot = list(func_tool.tools)
                req = SimpleNamespace(func_tool=func_tool)
                event = _make_fake_event(req=req)

                reply_classic = await plugin.bsk_load_tools(event, action="debug")
                self.assertFalse(func_tool.mutated)
                self.assertIs(req.func_tool, func_tool)
                self.assertEqual(func_tool.tools, before_snapshot)
                self.assertNotIn("bsk_debug", func_tool.names())
                self.assertIn("bsk_debug", reply_classic)
                self.assertIn("静态注册", reply_classic)
                self.assertNotIn("astrbot_tool_search", reply_classic)
                self.assertEqual(seen_umos[-1], "aiocqhttp:FriendMessage:1")

                # Case 2: req.func_tool is None — MUST remain None (never allocated or mutated mid-turn).
                req_none = SimpleNamespace(func_tool=None)
                reply_none_tool = await plugin.bsk_load_tools(_make_fake_event(req=req_none), action="debug")
                self.assertIsNone(req_none.func_tool)
                self.assertIn("bsk_debug", reply_none_tool)

                # Case 3: No provider_request extra at all — still succeeds cleanly as a read-only helper.
                reply_no_req = await plugin.bsk_load_tools(_make_fake_event(req=None), action="debug")
                self.assertIn("bsk_debug", reply_no_req)
                self.assertNotIn("无法加载", reply_no_req)

                # Case 4a: AstrBot 4.30+ canonical path agent.config.misc.tool_schema_mode="deferred_tool_search"
                host_config["agent"]["config"]["misc"]["tool_schema_mode"] = "deferred_tool_search"
                reply_deferred = await plugin.bsk_load_tools(event, action="debug")
                self.assertFalse(func_tool.mutated)
                self.assertEqual(func_tool.tools, before_snapshot)
                self.assertIn("astrbot_tool_search", reply_deferred)
                self.assertIn("astrbot_invoke_tool", reply_deferred)
                self.assertIn("bsk_debug", reply_deferred)

                # Case 4b: Per-UMO config override (global is full, UMO config uses deferred_tool_search via attr access)
                host_config["agent"]["config"]["misc"]["tool_schema_mode"] = "full"
                umo_configs["aiocqhttp:FriendMessage:1"] = SimpleNamespace(
                    agent=SimpleNamespace(
                        config=SimpleNamespace(misc=SimpleNamespace(tool_schema_mode="deferred_tool_search"))
                    )
                )
                reply_umo_deferred = await plugin.bsk_load_tools(event, action="debug")
                self.assertFalse(func_tool.mutated)
                self.assertIn("astrbot_tool_search", reply_umo_deferred)
                self.assertIn("astrbot_invoke_tool", reply_umo_deferred)
                umo_configs.clear()

                # Case 4c: Fallback paths (agent_runner.config.misc and legacy provider_settings) + no-arg get_config stub
                ctx.get_config = lambda: {
                    "agent_runner": {"config": {"misc": {"tool_schema_mode": "deferred_tool_search"}}}
                }
                reply_runner_fallback = await plugin.bsk_load_tools(event, action="debug")
                self.assertIn("astrbot_tool_search", reply_runner_fallback)

                ctx.get_config = lambda: {"provider_settings": {"tool_schema_mode": "deferred_tool_search"}}
                reply_legacy_fallback = await plugin.bsk_load_tools(event, action="debug")
                self.assertIn("astrbot_tool_search", reply_legacy_fallback)
                self.assertFalse(func_tool.mutated)

                # Case 5: If an operator explicitly disabled bsk_debug in WebUI (active=False),
                # bsk_load_tools respects that setting instead of re-enabling or injecting it.
                debug_tool = registry.get_func("bsk_debug")
                self.assertIsNotNone(debug_tool)
                debug_tool.active = False
                reply_disabled = await plugin.bsk_load_tools(event, action="debug")
                self.assertFalse(func_tool.mutated)
                self.assertFalse(debug_tool.active)
                self.assertIn("停用", reply_disabled)
            finally:
                await plugin.terminate()

    def test_real_astrbot_deferred_tool_session_indexes_bsk_debug_statically(self) -> None:
        """对接真实 AstrBot DeferredToolSession：静态注册的 bsk_debug 进入延迟池且 wire_tool_set 冻结不变。"""
        try:
            from astrbot.core.agent.deferred_tools import DeferredToolSession
            from astrbot.core.agent.tool import FunctionTool, ToolSet
        except ModuleNotFoundError as exc:
            self.skipTest(f"当前环境未挂载 AstrBot deferred_tools 模块: {exc}")

        from bsk import tools as tools_mod

        # 模拟 18 个普通工具 + bsk_debug（超过 DEFAULT_DEFERRED_PINNED_LIMIT=16，使 bsk_debug 落入延迟池）
        dummy_tools = [
            FunctionTool(
                name=f"a_core_tool_{i:02d}",
                description=f"core tool {i}",
                parameters={"type": "object", "properties": {"q": {"type": "string"}}},
            )
            for i in range(18)
        ]
        bsk_debug_tool = FunctionTool(
            name="bsk_debug",
            description=tools_mod.TOOL_DESCRIPTIONS["bsk_debug"],
            parameters=tools_mod.TOOL_SCHEMAS["bsk_debug"],
            active=True,
        )
        toolset = ToolSet([*dummy_tools, bsk_debug_tool])
        session = DeferredToolSession.from_tool_set(toolset, max_pinned=16)

        self.assertIn("bsk_debug", session.all_active_by_name)
        self.assertIn("bsk_debug", session.deferred_by_name)
        self.assertIsNone(session.wire_tool_set.get_tool("bsk_debug"))
        search_result = session.search(names=["bsk_debug"])
        self.assertIn("bsk_debug", search_result)
        self.assertIn("capabilities", search_result)


if __name__ == "__main__":
    unittest.main()
