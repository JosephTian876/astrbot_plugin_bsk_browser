"""KV-Cache 工具前缀不变式测试：确保 ``bsk_debug`` 静态确定性注册且轮中绝不改动 ``req.func_tool``。

回归目标：
- 修复 v0.3.0–v0.3.2 中 ``bsk_load_tools`` 在工具轮中途执行 ``req.func_tool.add_tool(bsk_debug)``
  导致 LLM KV 前缀缓存失效、且与 AstrBot ``deferred_tool_search`` 不兼容的问题。
"""

from __future__ import annotations

import ast
import importlib.util
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

# 钉住 ASTRBOT_ROOT，避免 import astrbot 时在插件源码目录里生成 data/ 运行期产物。
os.environ.setdefault("ASTRBOT_ROOT", os.path.join(os.path.expanduser("~"), ".astrbot"))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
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


def _load_plugin_module(monkeypatch: pytest.MonkeyPatch):
    """在隔离的假 astrbot 模块桩下加载 main.py，不依赖宿主机安装环境。"""
    registry = _FakeLlmToolsRegistry()

    class _FakeFilter:
        @staticmethod
        def llm_tool(name: str):
            def _decorator(fn):
                registry.register(name, fn)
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

    stub_modules = {
        "astrbot": astrbot_mod,
        "astrbot.api": api_mod,
        "astrbot.api.event": event_mod,
        "astrbot.api.star": star_mod,
        "astrbot.core": core_mod,
        "astrbot.core.provider": provider_mod,
        "astrbot.core.provider.register": register_mod,
    }
    for mod_name, mod_obj in stub_modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod_obj)

    pkg_name = "_bsk_kv_test_pkg"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(PROJECT_ROOT)]
    monkeypatch.setitem(sys.modules, pkg_name, pkg_mod)

    spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", MAIN_PATH)
    assert spec is not None and spec.loader is not None
    main_mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, f"{pkg_name}.main", main_mod)
    spec.loader.exec_module(main_mod)
    return main_mod, registry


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


def test_main_has_no_mid_turn_func_tool_mutation_in_ast() -> None:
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
    assert forbidden_calls == [], f"检测到轮中改动 func_tool 的调用：{forbidden_calls}"


@pytest.mark.asyncio
@pytest.mark.parametrize("lazy_flag", [True, False])
async def test_initialize_keeps_bsk_debug_statically_active_and_deterministic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lazy_flag: bool,
) -> None:
    """无论 lazy_debug_tool 为 True 还是 False，initialize() 都保持 bsk_debug 静态注册。"""
    main_mod, registry = _load_plugin_module(monkeypatch)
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
        assert debug_tool is not None
        assert load_tool is not None
        assert debug_tool.active is True
        assert load_tool.active is True
        assert debug_tool.always_load is False
        assert "action" in debug_tool.parameters.get("properties", {})
        assert len(debug_tool.parameters["properties"]) == 28
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_bsk_load_tools_never_mutates_req_func_tool_in_classic_or_deferred_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """调用 bsk_load_tools(action='debug') 绝不修改 req.func_tool，且适配 4.30+/旧路径与 UMO 配置。"""
    main_mod, registry = _load_plugin_module(monkeypatch)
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
        assert func_tool.mutated is False
        assert req.func_tool is func_tool
        assert func_tool.tools == before_snapshot
        assert "bsk_debug" not in func_tool.names()
        assert "bsk_debug" in reply_classic
        assert "静态注册" in reply_classic
        assert "astrbot_tool_search" not in reply_classic
        assert seen_umos[-1] == "aiocqhttp:FriendMessage:1"

        # Case 2: req.func_tool is None — MUST remain None (never allocated or mutated mid-turn).
        req_none = SimpleNamespace(func_tool=None)
        reply_none_tool = await plugin.bsk_load_tools(_make_fake_event(req=req_none), action="debug")
        assert req_none.func_tool is None
        assert "bsk_debug" in reply_none_tool

        # Case 3: No provider_request extra at all — still succeeds cleanly as a read-only helper.
        reply_no_req = await plugin.bsk_load_tools(_make_fake_event(req=None), action="debug")
        assert "bsk_debug" in reply_no_req
        assert "无法加载" not in reply_no_req

        # Case 4a: AstrBot 4.30+ canonical path agent.config.misc.tool_schema_mode="deferred_tool_search"
        host_config["agent"]["config"]["misc"]["tool_schema_mode"] = "deferred_tool_search"
        reply_deferred = await plugin.bsk_load_tools(event, action="debug")
        assert func_tool.mutated is False
        assert func_tool.tools == before_snapshot
        assert "astrbot_tool_search" in reply_deferred
        assert "astrbot_invoke_tool" in reply_deferred
        assert "bsk_debug" in reply_deferred

        # Case 4b: Per-UMO config override (global is full, UMO config uses deferred_tool_search via attr access)
        host_config["agent"]["config"]["misc"]["tool_schema_mode"] = "full"
        umo_configs["aiocqhttp:FriendMessage:1"] = SimpleNamespace(
            agent=SimpleNamespace(
                config=SimpleNamespace(misc=SimpleNamespace(tool_schema_mode="deferred_tool_search"))
            )
        )
        reply_umo_deferred = await plugin.bsk_load_tools(event, action="debug")
        assert func_tool.mutated is False
        assert "astrbot_tool_search" in reply_umo_deferred
        assert "astrbot_invoke_tool" in reply_umo_deferred
        umo_configs.clear()

        # Case 4c: Fallback paths (agent_runner.config.misc and legacy provider_settings) + no-arg get_config stub
        ctx.get_config = lambda: {"agent_runner": {"config": {"misc": {"tool_schema_mode": "deferred_tool_search"}}}}
        reply_runner_fallback = await plugin.bsk_load_tools(event, action="debug")
        assert "astrbot_tool_search" in reply_runner_fallback

        ctx.get_config = lambda: {"provider_settings": {"tool_schema_mode": "deferred_tool_search"}}
        reply_legacy_fallback = await plugin.bsk_load_tools(event, action="debug")
        assert "astrbot_tool_search" in reply_legacy_fallback
        assert func_tool.mutated is False

        # Case 5: If an operator explicitly disabled bsk_debug in WebUI (active=False),
        # bsk_load_tools respects that setting instead of re-enabling or injecting it.
        debug_tool = registry.get_func("bsk_debug")
        assert debug_tool is not None
        debug_tool.active = False
        reply_disabled = await plugin.bsk_load_tools(event, action="debug")
        assert func_tool.mutated is False
        assert debug_tool.active is False
        assert "停用" in reply_disabled
    finally:
        await plugin.terminate()


def test_real_astrbot_deferred_tool_session_indexes_bsk_debug_statically() -> None:
    """对接真实 AstrBot DeferredToolSession：静态注册的 bsk_debug 进入延迟池且 wire_tool_set 冻结不变。"""
    try:
        from astrbot.core.agent.deferred_tools import DeferredToolSession
        from astrbot.core.agent.tool import FunctionTool, ToolSet
    except ModuleNotFoundError:
        pytest.skip("当前环境未挂载 AstrBot deferred_tools 模块")

    from bsk import tools as tools_mod

    # 模拟 20 个普通工具 + bsk_debug（超过 DEFAULT_DEFERRED_PINNED_LIMIT=16，使 bsk_debug 落入延迟池）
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

    assert "bsk_debug" in session.all_active_by_name
    assert "bsk_debug" in session.deferred_by_name
    assert session.wire_tool_set.get_tool("bsk_debug") is None
    search_result = session.search(names=["bsk_debug"])
    assert "bsk_debug" in search_result
    assert "capabilities" in search_result
