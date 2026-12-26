"""v0.6.0 合并发布全量回归测试（5 项 P0 + 4 项 P1 + 上游 0.7.1/main 升级 + 9 工具瘦身 + star_manager 竞态）。

使用标准库 ``unittest`` / ``IsolatedAsyncioTestCase``，零内置 ``logging`` 依赖。
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ASTRBOT_ROOT", os.path.join(os.path.expanduser("~"), ".astrbot"))

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bsk import cooperation, daemon, errors, runner, sandbox, tools  # noqa: E402
from bsk.config import DEFAULT_LEGACY_TOOLS, parse_settings  # noqa: E402
from bsk.models import BskResult  # noqa: E402
from bsk.service import BskService, ShotPayload  # noqa: E402
from bsk.session import SessionManager  # noqa: E402

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeTool:
    def __init__(self, name: str, handler=None) -> None:
        self.name = name
        self.description = ""
        self.parameters: dict = {}
        self.handler = handler
        self.active = True
        self.always_load = False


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
    registry = _FakeLlmToolsRegistry()
    loaded_hooks: list = []

    class _FakeFilter:
        @staticmethod
        def llm_tool(name: str):
            def _dec(fn):
                registry.register(name, fn)
                return fn

            return _dec

        @staticmethod
        def on_astrbot_loaded():
            def _dec(fn):
                loaded_hooks.append(fn)
                return fn

            return _dec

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

    pkg_name = "_bsk_v060_test_pkg"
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
    with patch.dict(sys.modules, stub_modules):
        spec.loader.exec_module(main_mod)
        yield main_mod, registry, loaded_hooks


class _RecordingRunner:
    """精确复刻真实 BskRunner.run_or_raise 行为（含错误分类与 extra_env 记录）。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []
        self.handlers: dict[tuple[str, ...], object] = {}
        self.session_idle_sec: float | None = 300.0

    def resolve(self) -> str:
        return "bsk.exe"

    async def run(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        expect_json: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> BskResult:
        del timeout, expect_json
        call = list(args)
        self.calls.append(call)
        self.envs.append(dict(extra_env) if extra_env is not None else None)
        for prefix, fn in self.handlers.items():
            if tuple(call[: len(prefix)]) == prefix:
                out = fn(call)
                if isinstance(out, BskResult):
                    return out
                return BskResult(ok=True, exit_code=0, data=out)
        if call == ["--version"]:
            return BskResult(ok=True, exit_code=0, stdout="bsk 0.7.1")
        if call[:2] == ["cooperate", "--help"]:
            return BskResult(
                ok=True,
                exit_code=0,
                stdout="sync --context --observation --policy --settle --expect --save-full --baseline",
            )
        if call[:2] == ["session", "request"] and "--help" in call:
            return BskResult(ok=False, exit_code=1, stdout="")
        if call[:2] == ["session", "start"]:
            return BskResult(
                ok=True,
                exit_code=0,
                data={"session_id": "s060", "browser_instance_id": "b1", "agent_window_id": 7},
            )
        if call[:2] == ["cooperate", "sync"]:
            return BskResult(
                ok=True,
                exit_code=0,
                data={
                    "kind": "baseline",
                    "context_id": "ctx_init",
                    "observation_id": "obs_init",
                    "control_policy": "target",
                    "tab_id": 10,
                    "observation": {"text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "Init"\n  @e1 button "Go"'},
                },
            )
        return BskResult(ok=True, exit_code=0, data={"ok": True})

    async def run_or_raise(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> BskResult:
        res = await self.run(args, timeout=timeout, expect_json=expect_json)
        if res.ok:
            return res
        code, message, hint, reason = runner._extract_error_fields(res.data)
        effect_state = runner._extract_effect_state(res.data)
        raise errors.classify(
            exit_code=res.exit_code,
            code=code,
            message=message,
            hint=hint,
            reason=reason,
            stderr=res.stderr,
            effect_state=effect_state,
            data=res.data if isinstance(res.data, dict) else None,
        )


class TestP0FixesV060(unittest.IsolatedAsyncioTestCase):
    """覆盖全部 5 项 P0 运行时故障回归。"""

    async def test_p0_1_plan_and_step_extract_post_observation_and_ingest_receipt(self) -> None:
        """P0-1: bsk plan / step 返回顶层 post 时正确提取 VOM 并写入 SessionManager 凭证缓存。"""
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("plan",)] = lambda _c: {
                "ok": True,
                "completed": 2,
                "total": 2,
                "post": {
                    "kind": "delta",
                    "context_id": "ctx_post_2",
                    "observation_id": "obs_post_2",
                    "control_policy": "target",
                    "tab_id": 10,
                    "url": "https://example.com/done",
                    "observation": {
                        "text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "Done"\n  @e9 button "Next"'
                    },
                },
            }
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k1")
            res = await svc.run_plan(
                "k1",
                steps=[{"action": "click", "ref": "@e1"}, {"action": "click", "ref": "@e2"}],
            )
            self.assertTrue(res["ok"])
            self.assertIsNotNone(res["observation"])
            self.assertIn("Next", res["observation"].text)
            self.assertEqual(res["url"], "https://example.com/done")

            # SessionManager 必须已把 post.context_id 写入缓存
            entry = svc.sessions._entries["k1"]
            receipt = entry.coop_receipts.get(None)
            self.assertIsNotNone(receipt)
            self.assertEqual(receipt.context_id, "ctx_post_2")
            self.assertEqual(receipt.observation_id, "obs_post_2")

        # 同步确认 extract_sync_observation 同时保留对旧 sync 键与 post.vom_diff 的兼容
        legacy_sync = cooperation.extract_sync_observation(
            {"sync": {"observation": {"text": '@vom 1\nRootWebArea "Legacy"'}}}
        )
        self.assertIsNotNone(legacy_sync)
        self.assertIn("Legacy", legacy_sync["text"])

        post_diff = cooperation.extract_sync_observation(
            {"post": {"vom_diff": "@vom-diff 1\n+ @e5 button \"Saved\"", "tab_id": 4}}
        )
        self.assertIsNotNone(post_diff)
        self.assertIn("Saved", post_diff["text"])
        self.assertEqual(post_diff["tab_id"], 4)

    async def test_p0_2_plan_run_rejects_top_level_expect_with_chinese_guidance(self) -> None:
        """P0-2: bsk_plan(action='run') 拒绝顶层 expect 并引导写进 steps[i]，step 允许顶层 expect。"""
        with self.assertRaises(tools.BskToolError) as ctx:
            tools.validate(
                "bsk_plan",
                tools.normalize_args(
                    {
                        "action": "run",
                        "steps": [{"action": "click", "ref": "@e1"}],
                        "expect": [{"target": "@e1", "field": "text", "equals": "提交"}],
                    }
                ),
            )
        self.assertIn("steps", str(ctx.exception))
        self.assertIn("step", str(ctx.exception))

        # per-step expect 放行
        ok_run = tools.validate(
            "bsk_plan",
            tools.normalize_args(
                {
                    "action": "run",
                    "steps": [
                        {
                            "action": "click",
                            "ref": "@e1",
                            "expect": [{"target": "@e1", "field": "text", "equals": "提交"}],
                        }
                    ],
                }
            ),
        )
        self.assertEqual(len(ok_run["steps"]), 1)

        # action=step 顶层 expect 放行
        ok_step = tools.validate(
            "bsk_plan",
            tools.normalize_args(
                {
                    "action": "step",
                    "step_action": "click",
                    "params": {"ref": "@e1"},
                    "expect": [{"target": "@e1", "field": "text", "equals": "提交"}],
                }
            ),
        )
        self.assertIn("expect", ok_step)

    async def test_p0_3_plan_partial_failure_unknown_marks_uncertain_and_renders_post(self) -> None:
        """P0-3: bsk plan 非零退出且 stopped.effect_state='unknown' 时锁定 uncertain 并渲染 completed/stopped/not_run/post。"""
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _reg, _hooks):
            fake = _RecordingRunner()
            fake.handlers[("plan",)] = lambda _c: BskResult(
                ok=False,
                exit_code=3,
                data={
                    "ok": False,
                    "completed": 1,
                    "total": 3,
                    "stopped": {
                        "index": 1,
                        "action": "click",
                        "effect_state": "unknown",
                        "error": {
                            "code": "browser_error",
                            "message": "extension disconnected during click",
                            "hint": "verify order list before retrying",
                            "data": {"reason": "input_outcome_unknown", "effect_state": "unknown"},
                        },
                    },
                    "not_run": [{"index": 2, "action": "fill"}],
                    "post": {
                        "url": "https://shop.example/pay",
                        "observation": {
                            "text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "PayResult"\n  @e8 button "Orders"'
                        },
                    },
                },
            )
            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "browser_instance_id": "b1",
                    "idle_release_sec": 0,
                    "journal_path": str(Path(tmp) / "sessions.json"),
                    "screenshot_dir": tmp,
                },
            )
            plugin.service = BskService(plugin.settings, runner=fake)
            await plugin.service.start_session(key="test:p03")
            admin = SimpleNamespace(
                is_admin=lambda: True,
                get_sender_id=lambda: "1",
                get_session_id=lambda: "s1",
                unified_msg_origin="test:p03",
            )
            reply = await plugin.bsk_plan(
                admin,
                action="run",
                steps=[
                    {"action": "fill", "ref": "@e1", "value": "abc"},
                    {"action": "click", "ref": "@e2"},
                    {"action": "fill", "ref": "@e3", "value": "xyz"},
                ],
            )
            # 1. 本地会话必须已标记 uncertain=True，阻断后续写操作
            self.assertTrue(plugin.service.sessions._entries["test:p03"].session.uncertain)
            # 2. 渲染文本完整包含进度、中止位置、unknown 安全警告、hint、未执行步骤与 post 观察
            self.assertIn("已完成 1 / 3 步", reply)
            self.assertIn("第 2 步（click）", reply)
            self.assertIn("unknown", reply)
            self.assertIn("verify order list before retrying", reply)
            self.assertIn("未执行步骤", reply)
            self.assertIn("Orders", reply)
            await plugin.terminate()

    async def test_p0_4_extract_csv_allocates_sandbox_out_and_returns_preview(self) -> None:
        """P0-4: bsk_inspect(action='extract', output_format='csv') 自动传沙箱 --out 并返回路径与预览。"""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "pdata"
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=str(data_dir))
            fake = _RecordingRunner()

            def _handle_extract(call: list[str]) -> dict:
                out_idx = call.index("--out")
                out_file = Path(call[out_idx + 1])
                out_file.write_text("name,price\nApple,10\nBanana,5\n", encoding="utf-8")
                return {"rows": 2, "columns": 2, "path": str(out_file)}

            fake.handlers[("extract",)] = _handle_extract
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k1")
            res = await svc.extract_data(
                "k1",
                "table",
                selector="table.prices",
                output_format="csv",
                csv_safe=True,
                overwrite=True,
                filename="../../evil/prices",
            )
            extract_call = next(c for c in fake.calls if c[0] == "extract")
            self.assertIn("--format", extract_call)
            self.assertIn("csv", extract_call)
            self.assertIn("--out", extract_call)
            self.assertIn("--csv-safe", extract_call)
            self.assertIn("--overwrite", extract_call)
            out_path = Path(res["path"])
            self.assertTrue(out_path.resolve().is_relative_to((data_dir / "downloads").resolve()))
            self.assertTrue(out_path.name.endswith(".csv"))
            self.assertIn("Apple,10", res["preview"])

    async def test_p0_5_daemon_probe_wait_ms_zero_version_too_old_and_mismatch_fields(self) -> None:
        """P0-5: _probe_running 传 BSK_BROWSER_WAIT_MS=0、识别 version_too_old、解析 peer/daemon 协议字段。"""
        fake = _RecordingRunner()
        fake.handlers[("status",)] = lambda _c: BskResult(
            ok=False,
            exit_code=5,
            data={"code": "version_too_old", "message": "daemon protocol 1.0 < 2.1"},
        )
        sup = daemon.DaemonSupervisor(fake)
        started = await sup.ensure_started()
        self.assertFalse(started)
        self.assertFalse(sup.owns_process)
        self.assertEqual(sup.last_probe_code, "version_too_old")
        self.assertEqual(fake.envs[0], {"BSK_AUTO_START": "0", "BSK_BROWSER_WAIT_MS": "0"})

        # RejectedHandshake 真实字段名 peer_protocol_version / daemon_protocol_version
        warns = daemon.check_version_health(
            "bsk 0.7.1",
            {
                "daemon_version": "0.7.1",
                "last_protocol_mismatch": {
                    "peer_version": "0.6.0",
                    "daemon_version": "0.7.1",
                    "peer_protocol_version": "2.0",
                    "daemon_protocol_version": "2.1",
                },
            },
        )
        joined = "\n".join(warns)
        self.assertIn("2.0", joined)
        self.assertIn("2.1", joined)
        self.assertIn("0.6.0", joined)

        # Windows Job Object os error 5 直指 manage_daemon
        win_err = errors.classify(
            exit_code=2,
            stderr="failed to spawn daemon: Access is denied. (os error 5)",
        )
        self.assertIn("manage_daemon", win_err.friendly)


class TestP1AndUpstreamV060Upgrades(unittest.IsolatedAsyncioTestCase):
    """覆盖 4 项 P1 修复、上游 0.7.1/main 升级、PR #944 上下文复用与 9 工具瘦身。"""

    def test_p1_1_step_actions_vs_plan_step_actions(self) -> None:
        self.assertEqual(len(tools.STEP_ACTIONS), 9)
        self.assertEqual(len(tools.PLAN_STEP_ACTIONS), 10)
        self.assertNotIn("wait-for-element", tools.STEP_ACTIONS)
        self.assertIn("wait-for-element", tools.PLAN_STEP_ACTIONS)
        with self.assertRaises(tools.BskToolError) as ctx:
            tools.validate(
                "bsk_plan",
                tools.normalize_args(
                    {
                        "action": "step",
                        "step_action": "wait-for-element",
                        "params": {"selector": "#ok"},
                    }
                ),
            )
        self.assertIn("wait_for_element", str(ctx.exception))

    def test_p1_2_press_css_selector_uses_selector_flag_not_ref(self) -> None:
        argv_ref, _ = BskService._build_interact_args("press", {"key": "Enter", "target": "@e3"})
        self.assertEqual(argv_ref, ["press", "Enter", "--ref", "@e3"])

        argv_css, _ = BskService._build_interact_args("press", {"key": "Enter", "target": "#search input"})
        self.assertEqual(argv_css, ["press", "Enter", "--selector", "#search input"])
        self.assertNotIn("--ref", argv_css)
        self.assertEqual(
            cooperation.classify_command_coop(argv_css),
            cooperation.COOP_MODE_TARGETED,
        )

    def test_p1_3_session_sync_mutual_exclusion_validation(self) -> None:
        bad_cases = [
            {"action": "sync", "start_line": 1, "find": ["abc"]},
            {"action": "sync", "start_line": 1, "match_text": ["abc"]},
            {"action": "sync", "find": ["a"], "match_text": ["b"]},
            {"action": "sync", "line_count": 50},
        ]
        for payload in bad_cases:
            with self.subTest(payload=payload):
                with self.assertRaises(tools.BskToolError):
                    tools.validate("bsk_session", tools.normalize_args(payload))

    async def test_p1_4_enabled_false_star_manager_race_9_tool_slimming_and_cep_lease(self) -> None:
        """验证默认 9 核心工具、enabled=false 停用 21 工具、star_manager 覆写复活防护与截图租约续期。"""
        self.assertIs(DEFAULT_LEGACY_TOOLS, False)

        # 1. 默认配置：严格激活 9 个精干静态核心工具
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, registry, hooks):
            self.assertEqual(len(hooks), 1, "应注册 on_astrbot_loaded 钩子以对抗 star_manager 收尾覆写")
            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "idle_release_sec": 0,
                    "journal_path": str(Path(tmp) / "sessions.json"),
                    "screenshot_dir": tmp,
                },
            )
            plugin.service.recover_orphans = AsyncMock(return_value=0)
            await plugin.initialize()
            try:
                active = {t.name for t in registry.func_list if t.active}
                expected_9 = {
                    "bsk_session",
                    "bsk_page",
                    "bsk_inspect",
                    "bsk_plan",
                    "bsk_ledger",
                    "bsk_interact",
                    "bsk_tabs",
                    "bsk_assist",
                    "bsk_debug",
                }
                self.assertEqual(active, expected_9)
                self.assertFalse(registry.get_func("bsk_evaluate").active)
                self.assertFalse(registry.get_func("bsk_load_tools").active)

                # 模拟 WebUI 手动关闭 bsk_debug，并模拟 star_manager 启动收尾把禁用工具覆写复活
                registry.get_func("bsk_debug").active = False
                for leaked in ("bsk_evaluate", "bsk_status", "bsk_screenshot", "bsk_load_tools", "bsk_video"):
                    registry.get_func(leaked).active = True

                # 触发 on_astrbot_loaded（冷启动收尾路径）
                await plugin.on_astrbot_loaded()
                for leaked in ("bsk_evaluate", "bsk_status", "bsk_screenshot", "bsk_load_tools", "bsk_video"):
                    self.assertFalse(registry.get_func(leaked).active, f"{leaked} 不得泄漏为 active=True")
                # 绝不能覆写用户在 WebUI 手动关闭的 bsk_debug
                self.assertFalse(registry.get_func("bsk_debug").active)

                # 模拟单插件重载后 star_manager 立即覆写复活 → post-init 协程对齐任务必须将其压回 False
                registry.get_func("bsk_evaluate").active = True
                registry.get_func("bsk_record").active = True
                plugin._schedule_post_init_tool_sync()
                await asyncio.sleep(0.05)
                self.assertFalse(registry.get_func("bsk_evaluate").active)
                self.assertFalse(registry.get_func("bsk_record").active)

                # bsk_inspect(screenshot) 必须触发 _touch_cep_lease
                shot_file = Path(tmp) / "s.png"
                shot_file.write_bytes(_MINIMAL_PNG)
                plugin.service.screenshot_ex = AsyncMock(
                    return_value=ShotPayload(
                        path=str(shot_file),
                        width=10,
                        height=10,
                        byte_size=len(_MINIMAL_PNG),
                        for_llm="已生成视口截图",
                    )
                )
                touched: list[tuple[str, object]] = []
                plugin._touch_cep_lease = lambda k, ev: touched.append((k, ev))
                admin = SimpleNamespace(
                    is_admin=lambda: True,
                    get_sender_id=lambda: "1",
                    get_session_id=lambda: "s1",
                    unified_msg_origin="test:shot",
                    image_result=lambda p: ("IMG", p),
                )
                out = [x async for x in plugin.bsk_inspect(admin, action="screenshot", send_to_user=True)]
                self.assertEqual(len(out), 2)
                self.assertEqual(len(touched), 1)
            finally:
                await plugin.terminate()

        # 2. enabled=False：全部 21 个工具均 active=False（即使 star_manager 尝试覆写）
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, registry, _hooks):
            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "enabled": False,
                    "idle_release_sec": 0,
                    "journal_path": str(Path(tmp) / "sessions.json"),
                    "screenshot_dir": tmp,
                },
            )
            await plugin.initialize()
            try:
                self.assertEqual(len(registry.func_list), 21)
                self.assertEqual([t.name for t in registry.func_list if t.active], [])
                for t in registry.func_list:
                    t.active = True
                await plugin.on_astrbot_loaded()
                self.assertEqual([t.name for t in registry.func_list if t.active], [])
            finally:
                await plugin.terminate()

        # 3. 清理后的旧工具 docstring 不含 ** 标记且无过时误导
        tree = ast.parse((PROJECT_ROOT / "main.py").read_text(encoding="utf-8"))
        for fn_name in ("bsk_screenshot", "bsk_status", "bsk_evaluate"):
            node = next(
                n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == fn_name
            )
            doc = ast.get_docstring(node) or ""
            self.assertNotIn("**", doc, fn_name)
        shot_doc = ast.get_docstring(
            next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "bsk_screenshot")
        ) or ""
        self.assertNotIn("不会把图片发给用户", shot_doc)

    async def test_upstream_071_filters_operation_await_download_and_emulate(self) -> None:
        """验证 network(failed/url)、console(level/include_browser)、observe(probe_hover)、operation_await 沙箱下载与 emulate。"""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "pdata"
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=str(data_dir))
            fake = _RecordingRunner()
            fake.handlers[("operation",)] = lambda call: (
                Path(call[call.index("--out") + 1]).write_bytes(b"PDFDATA"),
                {"path": call[call.index("--out") + 1], "completed": True},
            )[1]
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k1")

            await svc.read_network_ex("k1", failed=True, url="/api/orders")
            net_call = next(c for c in fake.calls if c[0] == "network")
            self.assertIn("--failed", net_call)
            self.assertIn("--url", net_call)
            self.assertIn("/api/orders", net_call)

            await svc.read_console_ex("k1", level="error", include_browser=True)
            con_call = next(c for c in fake.calls if c[0] == "console")
            self.assertIn("--level", con_call)
            self.assertIn("error", con_call)
            self.assertIn("--include-browser", con_call)

            await svc.observe("k1", probe_hover=True)
            obs_call = next(c for c in fake.calls if c[0] == "observe")
            self.assertIn("--probe-hover", obs_call)

            op_res = await svc.operation(
                "k1",
                "await",
                operation_id="op_dl_1",
                wait_ms=5000,
                filename="../../escape/report.pdf",
                overwrite=True,
            )
            op_call = next(c for c in fake.calls if c[0] == "operation")
            self.assertIn("--out", op_call)
            self.assertIn("--overwrite", op_call)
            self.assertTrue(Path(op_res["path"]).resolve().is_relative_to((data_dir / "downloads").resolve()))
            self.assertEqual(op_res["byte_size"], 7)

            await svc.emulate(
                "k1",
                device="iphone-14",
                dpr=3.0,
                ua="CustomUA",
                accept_language="zh-CN",
                touch=True,
                max_touch_points=5,
            )
            emu_call = next(c for c in fake.calls if c[0] == "emulate")
            for flag in ("--device", "--dpr", "--ua", "--accept-language", "--touch", "--max-touch-points"):
                self.assertIn(flag, emu_call)

    async def test_pr944_context_valid_reuse_and_open_invalidates_tab_context(self) -> None:
        """PR #944: target_moved/target_covered 带 context_valid=true 时保留凭证；open 纳入上下文失效集。"""
        self.assertTrue(cooperation.command_invalidates_tab_context(["open", "https://example.com"]))
        self.assertTrue(cooperation.command_leaves_blank_tab(["open", "https://example.com"]))

        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            click_attempts = {"n": 0}

            def _handle_click(_call: list[str]) -> BskResult:
                click_attempts["n"] += 1
                if click_attempts["n"] == 1:
                    return BskResult(
                        ok=False,
                        exit_code=1,
                        data={
                            "code": "permission_denied",
                            "message": "target moved before dispatch",
                            "data": {
                                "reason": "target_moved",
                                "context_valid": True,
                                "dispatched": False,
                            },
                        },
                    )
                return BskResult(ok=True, exit_code=0, data={"ok": True})

            fake.handlers[("click",)] = _handle_click
            mgr = SessionManager(fake, settings)

            # 第 1 次 click 触发 cooperate sync + target_moved(context_valid=true)
            with self.assertRaises(errors.BskError) as ctx:
                await mgr.execute("k1", lambda sid: ["click", "@e1", "--session", sid, "--json"])
            self.assertEqual(ctx.exception.reason, "target_moved")
            syncs_after_first = sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"])
            self.assertEqual(syncs_after_first, 1)
            self.assertTrue(mgr.has_valid_coop_context("k1", None))

            # 第 2 次 click 必须直接复用同一个 context_id，不再多跑 cooperate sync
            await mgr.execute("k1", lambda sid: ["click", "@e1", "--session", sid, "--json"])
            syncs_after_second = sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"])
            self.assertEqual(syncs_after_second, 1)
            await mgr.release_all()

    async def test_diagnostics_export_and_record_capture_network_probing(self) -> None:
        """bsk diagnostics export 与 record --capture-network 在 0.7.1 优雅提示升级，在 0.7.2+ 正常落盘。"""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "pdata"
            settings = parse_settings(
                {"browser_instance_id": "b1", "enable_record": True},
                data_dir=str(data_dir),
            )
            # 0.7.1: 不支持 diagnostics export 与 --capture-network
            fake_071 = _RecordingRunner()
            fake_071.handlers[("diagnostics", "--help")] = lambda _c: BskResult(
                ok=False, exit_code=2, stderr="unrecognized subcommand 'diagnostics'"
            )
            fake_071.handlers[("record", "start", "--help")] = lambda _c: BskResult(
                ok=True, exit_code=0, stdout="Usage: bsk record start --output <DIR>"
            )
            svc_071 = BskService(settings, runner=fake_071)
            with self.assertRaises(errors.BskError) as diag_err:
                await svc_071.export_diagnostics()
            self.assertIn("bsk update --yes", diag_err.exception.friendly)

            with self.assertRaises(errors.BskError) as rec_err:
                await svc_071.record("start", capture_network=True)
            self.assertIn("--capture-network", rec_err.exception.friendly)

            # 0.7.2+: 支持 diagnostics export 与 --capture-network
            fake_072 = _RecordingRunner()
            fake_072.handlers[("diagnostics", "--help")] = lambda _c: BskResult(
                ok=True, exit_code=0, stdout="Commands:\n  export  Export redacted diagnostics bundle"
            )
            fake_072.handlers[("diagnostics", "export")] = lambda call: {
                "output": call[call.index("--output") + 1]
            }
            fake_072.handlers[("record", "start", "--help")] = lambda _c: BskResult(
                ok=True, exit_code=0, stdout="Options:\n  --capture-network  Capture HTTP requests"
            )
            svc_072 = BskService(settings, runner=fake_072)
            diag_res = await svc_072.export_diagnostics(filename="../../bad/bundle")
            self.assertTrue(diag_res["supported"])
            diag_path = Path(diag_res["path"])
            self.assertTrue(diag_path.resolve().is_relative_to((data_dir / "diagnostics").resolve()))
            self.assertTrue(diag_path.name.endswith(".zip"))

            await svc_072.record("start", capture_network=True, output_name="t_net")
            rec_call = next(c for c in fake_072.calls if c[:2] == ["record", "start"] and "--help" not in c)
            self.assertIn("--capture-network", rec_call)

            # bsk_session(action="wait") -> cooperate wait
            await svc_072.start_session(key="k1")
            await svc_072.wait_cooperation("k1", timeout_ms=3000)
            wait_call = next(c for c in fake_072.calls if c[:2] == ["cooperate", "wait"])
            self.assertIn("--timeout-ms", wait_call)
            self.assertIn("3000", wait_call)


if __name__ == "__main__":
    unittest.main(verbosity=2)
