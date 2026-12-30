"""v0.7.0 旗舰升级全量回归测试。

覆盖全部 7 项核心升级（零内置 logging、零真实浏览器依赖、钉住 ASTRBOT_ROOT）：
1. VOM v2 / @vom-diff 1 原生透传（解除 3000 字 / 40 元素二次截断，支持 max_page_chars=0）；
2. bsk_interact(sync_after / until_visible) 一次操作合并同步（走 bsk step）；
3. bsk_inspect(screenshot) 同时直返视觉模型看图（CallToolResult ImageContent）+ QQ 发图；
4. CEP v2 角色控制徽章联动（agent_name / project / controller_color）+ 显式 focus=true；
5. 单次 open 链路子进程优化（冷启动 1 次子进程建会+导航+凭证缓存，热复用 1 次子进程）；
6. bsk_recipe(action="save") 安全沙箱暂存闭环、context_valid / observation_valid 状态处理、
   推荐版本告警、自适应 --daemon-idle 与 Windows os error 5 自动前台守护自愈。
"""

from __future__ import annotations

import base64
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

from bsk import cooperation, daemon, errors, pages, runner, sandbox, tools  # noqa: E402
from bsk.config import parse_settings  # noqa: E402
from bsk.models import BskResult  # noqa: E402
from bsk.service import BskService, ShotPayload  # noqa: E402
from bsk.session import SessionManager  # noqa: E402
from cep_bridge import BskCepBridge  # noqa: E402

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

    pkg_name = "_bsk_v070_test_pkg"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(PROJECT_ROOT)]
    spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", PROJECT_ROOT / "main.py")
    assert spec is not None and spec.loader is not None
    main_mod = importlib.util.module_from_spec(spec)

    stub_modules: dict[str, types.ModuleType] = {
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
    has_mcp = "mcp.types" in sys.modules
    if not has_mcp and importlib.util.find_spec("mcp") is not None:
        try:
            has_mcp = importlib.util.find_spec("mcp.types") is not None
        except ModuleNotFoundError:
            has_mcp = False
    if not has_mcp:
        mcp_mod = types.ModuleType("mcp")
        mcp_types_mod = types.ModuleType("mcp.types")

        class _StubTextContent:
            def __init__(self, *, type: str = "text", text: str = "") -> None:
                self.type = type
                self.text = text

        class _StubImageContent:
            def __init__(
                self, *, type: str = "image", data: str = "", mimeType: str = ""
            ) -> None:
                self.type = type
                self.data = data
                self.mimeType = mimeType

        class _StubCallToolResult:
            def __init__(self, *, content: list[object]) -> None:
                self.content = content

        mcp_types_mod.TextContent = _StubTextContent  # type: ignore[attr-defined]
        mcp_types_mod.ImageContent = _StubImageContent  # type: ignore[attr-defined]
        mcp_types_mod.CallToolResult = _StubCallToolResult  # type: ignore[attr-defined]
        mcp_mod.types = mcp_types_mod  # type: ignore[attr-defined]
        stub_modules["mcp"] = mcp_mod
        stub_modules["mcp.types"] = mcp_types_mod

    with patch.dict(sys.modules, stub_modules):
        spec.loader.exec_module(main_mod)
        yield main_mod, registry


class _RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.handlers: dict[tuple[str, ...], object] = {}
        self.session_idle_sec: float | None = 300.0
        self.on_daemon_breakaway = None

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
        del timeout, expect_json, extra_env
        call = list(args)
        self.calls.append(call)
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
                data={"session_id": "s070", "browser_instance_id": "b1", "agent_window_id": 11},
            )
        if call[:2] == ["cooperate", "sync"]:
            return BskResult(
                ok=True,
                exit_code=0,
                data={
                    "kind": "baseline",
                    "context_id": "ctx_70",
                    "observation_id": "obs_70",
                    "control_policy": "target",
                    "tab_id": 22,
                    "observation": {
                        "text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "Init"\n  @e1 button "OK"'
                    },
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


class TestNativeVomV2Passthrough(unittest.TestCase):
    """解除 VOM v2 3000 字 / 40 元素二次截断，保留完整树缩进与恢复提示。"""

    def _build_large_vom_v2(self, count: int = 65) -> str:
        lines = [
            '[state tab=10 obs=o12 url="https://example.com/list" title="长列表页"]',
            "@vom 2",
            "@view 1280x800",
            "@layers 1 focus=L1",
            "L1 page",
            '  RootWebArea "长列表页"',
            "    main",
        ]
        for i in range(1, count + 1):
            lines.append(
                f'      @e{i} button "操作项 {i:02d}" [field: "第{i}行"] [ctx: row={i}]'
            )
        lines.append("[hint: run `bsk sync --find <kw>` to filter]")
        return "\n".join(lines)

    def test_native_mode_preserves_65_refs_indentation_and_tail_hint(self) -> None:
        raw = self._build_large_vom_v2(65)
        self.assertGreater(len(raw), 3500)
        self.assertTrue(pages.is_vom_v2(raw))

        obs = pages.parse_observation({"text": raw, "tab_id": 10})
        svc = BskService(parse_settings({"max_page_chars": 8000, "vom_render_mode": "native"}))
        rendered = svc.render_page(obs)

        # 不再按 40 个元素截断，也不再按 3000 字截断
        self.assertIn("      @e65 button", rendered)
        self.assertIn('[field: "第65行"]', rendered)
        self.assertIn("[hint: run `bsk sync --find <kw>` to filter]", rendered)
        self.assertNotIn("个元素未列出", rendered)
        self.assertNotIn(pages.TRUNCATION_NOTE, rendered)

    def test_max_page_chars_zero_trusts_native_vom_without_truncation(self) -> None:
        raw = self._build_large_vom_v2(150)
        self.assertGreater(len(raw), 8500)
        obs = pages.parse_observation({"text": raw, "tab_id": 10})
        svc = BskService(parse_settings({"max_page_chars": 0, "vom_render_mode": "native"}))
        rendered = svc.render_page(obs)
        self.assertIn("@e150 button", rendered)
        self.assertNotIn(pages.TRUNCATION_NOTE, rendered)

    def test_legacy_summary_mode_remains_available_opt_in(self) -> None:
        raw = self._build_large_vom_v2(55)
        obs = pages.parse_observation({"text": raw, "tab_id": 10})
        svc = BskService(parse_settings({"max_page_chars": 8000, "vom_render_mode": "legacy_summary"}))
        rendered = svc.render_page(obs)
        self.assertIn("可交互元素（共 55 个", rendered)
        self.assertIn("还有 15 个元素未列出", rendered)


class TestInteractSyncAfterAndRecipeSave(unittest.IsolatedAsyncioTestCase):
    """bsk_interact(sync_after / until_visible) 与 bsk_recipe(save) 闭环验证。"""

    def test_interact_validation_rules(self) -> None:
        # 合法：until_visible 隐含 sync_after
        parsed = tools.validate(
            "bsk_interact",
            tools.normalize_args(
                {
                    "action": "fill",
                    "target": "@e2",
                    "value": "hello",
                    "until_visible": "#results",
                    "wait_timeout_ms": 6000,
                    "policy": "target",
                }
            ),
        )
        self.assertEqual(parsed["until_visible"], "#results")
        self.assertEqual(parsed["wait_timeout_ms"], 6000)

        # 非法：不传 sync_after/until_visible 却传 policy
        with self.assertRaises(tools.BskToolError):
            tools.validate(
                "bsk_interact",
                tools.normalize_args({"action": "click", "target": "@e1", "policy": "target"}),
            )

        # 非法：focus 不支持 sync_after
        with self.assertRaises(tools.BskToolError):
            tools.validate(
                "bsk_interact",
                tools.normalize_args({"action": "focus", "target": "@e1", "sync_after": True}),
            )

    async def test_interact_sync_after_delegates_to_bsk_step_with_protocol_params(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("step",)] = lambda _c: {
                "ok": True,
                "post": {
                    "url": "https://example.com/search?q=bsk",
                    "context_id": "ctx_after_step",
                    "observation": {
                        "text": '@vom-diff 1\n+ @e9 link "Result 1"',
                        "tab_id": 22,
                    },
                },
            }
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k1")

            res = await svc.interact(
                "k1",
                "fill",
                target="@e2",
                value="bsk",
                sync_after=True,
                until_visible="#results",
                wait_timeout_ms=4000,
                policy="target",
            )
            self.assertTrue(res["synced"])
            self.assertTrue(res["ok"])
            self.assertIsNotNone(res["observation"])
            self.assertTrue(res["observation"].is_diff)

            step_call = next(c for c in fake.calls if c[0] == "step")
            self.assertIn("--action", step_call)
            self.assertEqual(step_call[step_call.index("--action") + 1], "fill")
            params_obj = json.loads(step_call[step_call.index("--params") + 1])
            self.assertEqual(params_obj["ref"], "e2")
            self.assertEqual(params_obj["value"], "bsk")
            self.assertIn("--until-visible", step_call)
            self.assertEqual(step_call[step_call.index("--until-visible") + 1], "#results")

    async def test_recipe_save_stages_into_sandbox_and_blocks_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "pdata"
            settings = parse_settings(
                {"browser_instance_id": "b1", "enable_recipe": True},
                data_dir=str(data_dir),
            )
            fake = _RecordingRunner()
            # 1. 准备用户手工保存的同名配方，验证 recipe_doc 暂存落到 .staging 且绝不覆写用户文件
            user_recipe = data_dir / sandbox.RECIPE_DIR_NAME / "daily_checkin.json"
            user_recipe.parent.mkdir(parents=True, exist_ok=True)
            user_recipe.write_text('{"name":"user_original"}', encoding="utf-8")

            seen_staging_exists: list[bool] = []

            def _handle_save(call: list[str]) -> dict:
                file_path = Path(call[call.index("--file") + 1])
                seen_staging_exists.append(file_path.is_file())
                return {
                    "saved": True,
                    "name": "daily_checkin",
                    "revision": 2,
                    "file_arg": str(file_path),
                }

            fake.handlers[("recipe", "save")] = _handle_save
            svc = BskService(settings, runner=fake)

            # 通过 recipe JSON 对象直接保存：暂存严格落在 <data_dir>/recipes/.staging/，成功后自动清理
            res = await svc.recipe(
                "k1",
                "save",
                name="daily_checkin.json",
                recipe_doc={"name": "daily_checkin", "version": 1, "steps": []},
            )
            self.assertEqual(res["file"], "")
            staged = Path(res["staged_file"]).resolve()
            self.assertTrue(staged.is_relative_to((data_dir / sandbox.RECIPE_DIR_NAME / ".staging").resolve()))
            self.assertFalse(staged.name.endswith(".json.json"))
            self.assertEqual(seen_staging_exists, [True])
            self.assertFalse(staged.exists())
            self.assertEqual(user_recipe.read_text(encoding="utf-8"), '{"name":"user_original"}')
            self.assertEqual(res["name"], "daily_checkin")
            self.assertEqual(res["data"]["revision"], 2)

            # name="foo" 与 doc["name"]="bar" 冲突时以实际保存名 bar 为准；失败时同样自动清理临时文件
            def _handle_save_bar(call: list[str]) -> dict:
                return {"saved": True, "name": "bar", "revision": 1}

            fake.handlers[("recipe", "save")] = _handle_save_bar
            res_bar = await svc.recipe(
                "k1",
                "save",
                name="foo",
                recipe_doc={"name": "bar", "steps": []},
            )
            self.assertEqual(res_bar["name"], "bar")
            self.assertEqual(res_bar["file"], "")
            self.assertFalse(Path(res_bar["staged_file"]).exists())

            fake.handlers[("recipe", "save")] = lambda _call: BskResult(
                ok=False,
                exit_code=2,
                data={"code": "invalid_params", "message": "bad recipe"},
            )
            with self.assertRaises(errors.BskError):
                await svc.recipe("k1", "save", recipe_doc={"name": "broken", "steps": []})
            leftover = list((data_dir / sandbox.RECIPE_DIR_NAME / ".staging").glob("*"))
            self.assertEqual(leftover, [])

            # 2. 通过 file 尝试路径穿越必须被沙箱拒绝
            with self.assertRaises(errors.BskError) as err:
                await svc.recipe("k1", "save", file_ref="../../etc/passwd")
            self.assertEqual(err.exception.code, "sandbox_path_denied")


class TestFastOpenAndObservationValidAndWindowsSelfHeal(unittest.IsolatedAsyncioTestCase):
    """单次 open 优化、observation_valid 保留与 Windows os error 5 自动守护自愈。"""

    async def test_cold_open_uses_single_subprocess_and_caches_coop_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("open",)] = lambda call: {
                "session_id": "fast",
                "browser_instance_id": "b1",
                "agent_window_id": 99,
                "tab_id": 5,
                "final_url": "https://example.com/",
                "context_id": "ctx_from_open",
                "observation_id": "obs_from_open",
                "control_policy": "target",
                "observation": {
                    "text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "Fast"\n  @e1 button "Go"',
                    "tab_id": 5,
                },
            }
            svc = BskService(settings, runner=fake)

            # 冷启动 open：仅发起 1 条带进程+槽位唯一 --scope 的 bsk open 子进程
            opened = await svc.open_url("k_fast", "https://example.com")
            self.assertEqual(opened["session_id"], "fast")
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(fake.calls[0][0], "open")
            self.assertIn("--scope", fake.calls[0])
            scope_val = fake.calls[0][fake.calls[0].index("--scope") + 1]
            self.assertTrue(scope_val.startswith(f"astrbot-{os.getpid()}-"))
            self.assertIn("--no-focus", fake.calls[0])
            self.assertIn("--browser", fake.calls[0])
            # 协作凭证已直接从 open 回执缓存
            self.assertTrue(svc.sessions.has_valid_coop_context("k_fast", None))

            # 热复用 open：携带已缓存 --context（不触发额外 cooperate sync），不带 --scope
            await svc.open_url("k_fast", "https://example.com/page2")
            open_calls = [c for c in fake.calls if c and c[0] == "open"]
            sync_calls = [c for c in fake.calls if c[:2] == ["cooperate", "sync"]]
            self.assertEqual(len(open_calls), 2)
            self.assertEqual(len(sync_calls), 0)
            self.assertIn("--session", open_calls[1])
            self.assertIn("fast", open_calls[1])
            self.assertIn("--context", open_calls[1])
            self.assertIn("ctx_from_open", open_calls[1])
            self.assertNotIn("--scope", open_calls[1])

            # 能力缓存后再次热复用 open：严格仅新增 1 条子进程
            calls_before = len(fake.calls)
            await svc.open_url("k_fast", "https://example.com/page3")
            self.assertEqual(len(fake.calls) - calls_before, 1)
            self.assertIn("--context", fake.calls[-1])

    async def test_pr944_observation_valid_preserved_and_invalidated_accurately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            attempts = {"n": 0}

            def _handle_strict_press(_call: list[str]) -> BskResult:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    # 无目标 press 需要严格 observation；派发前拒绝但声明 context_valid & observation_valid 均有效
                    return BskResult(
                        ok=False,
                        exit_code=1,
                        data={
                            "code": "permission_denied",
                            "message": "target covered before dispatch",
                            "data": {
                                "reason": "target_covered",
                                "context_valid": True,
                                "observation_valid": True,
                            },
                        },
                    )
                if attempts["n"] == 2:
                    # 第二次拒绝但声明 observation_valid=false
                    return BskResult(
                        ok=False,
                        exit_code=1,
                        data={
                            "code": "permission_denied",
                            "message": "target moved and invalidated observation",
                            "data": {
                                "reason": "target_moved",
                                "context_valid": True,
                                "observation_valid": False,
                            },
                        },
                    )
                return BskResult(ok=True, exit_code=0, data={"ok": True})

            fake.handlers[("press",)] = _handle_strict_press
            mgr = SessionManager(fake, settings)

            # 第 1 次：observation_valid=true -> 保留 observation，第 2 次不再额外 sync
            with self.assertRaises(errors.BskError):
                await mgr.execute("k1", lambda sid: ["press", "Enter", "--session", sid, "--json"])
            syncs_1 = sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"])
            self.assertEqual(syncs_1, 1)

            with self.assertRaises(errors.BskError):
                await mgr.execute("k1", lambda sid: ["press", "Enter", "--session", sid, "--json"])
            syncs_2 = sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"])
            self.assertEqual(syncs_2, 1)

            # 第 3 次：因第 2 次返回了 observation_valid=false，本次必须重跑 cooperate sync
            await mgr.execute("k1", lambda sid: ["press", "Enter", "--session", sid, "--json"])
            syncs_3 = sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"])
            self.assertEqual(syncs_3, 2)
            await mgr.release_all()

    async def test_windows_os_error_5_auto_self_heals_and_retries_once(self) -> None:
        calls: list[list[str]] = []
        healed = {"count": 0}

        async def _fake_on_breakaway() -> bool:
            healed["count"] += 1
            return True

        real_runner = runner.BskRunner(
            "bsk",
            default_timeout=5.0,
            on_daemon_breakaway=_fake_on_breakaway,
        )

        async def _fake_run(args, *, timeout=None, expect_json=True, extra_env=None):
            del timeout, expect_json, extra_env
            calls.append(list(args))
            if len(calls) == 1:
                return BskResult(
                    ok=False,
                    exit_code=2,
                    stderr="failed to spawn daemon: Access is denied. (os error 5)",
                )
            return BskResult(ok=True, exit_code=0, data={"pid": 4321})

        real_runner.run = _fake_run  # type: ignore[method-assign]
        res = await real_runner.run_or_raise(["status", "--json"])
        self.assertTrue(res.ok)
        self.assertEqual(res.data["pid"], 4321)
        self.assertEqual(healed["count"], 1)
        self.assertEqual(len(calls), 2)

    async def test_daemon_health_recommended_version_and_adaptive_idle(self) -> None:
        warns = daemon.check_version_health("bsk 0.6.0", {"daemon_version": "0.6.0"})
        self.assertTrue(any(daemon.RECOMMENDED_BSK_VERSION_STR in w for w in warns))

        fake_old = _RecordingRunner()
        fake_old.handlers[("--version",)] = lambda _c: BskResult(
            ok=True, exit_code=0, stdout="bsk 0.7.0"
        )
        sup_old = daemon.DaemonSupervisor(fake_old)
        self.assertEqual(await sup_old._resolve_daemon_idle(), "24h")

        fake_new = _RecordingRunner()
        sup_new = daemon.DaemonSupervisor(fake_new)
        self.assertEqual(await sup_new._resolve_daemon_idle(), "never")


class TestMultimodalScreenshotAndCepRoleBadge(unittest.IsolatedAsyncioTestCase):
    """截图双通道直返（视觉模型看图 + QQ 发图）与 CEP 角色控制徽章联动。"""

    async def test_screenshot_returns_image_to_vision_model_and_sends_to_qq(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _registry):
            shot_file = Path(tmp) / "capture.png"
            shot_file.write_bytes(_MINIMAL_PNG)

            vision_provider = SimpleNamespace(
                provider_config={"modalities": ["text", "image"]}
            )
            text_provider = SimpleNamespace(
                provider_config={"modalities": ["text"]}
            )
            current_prov = {"p": vision_provider}
            ctx = SimpleNamespace(
                get_config=lambda: {},
                get_using_provider=lambda umo="": current_prov["p"],
            )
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
                plugin.service.screenshot_ex = AsyncMock(
                    return_value=ShotPayload(
                        path=str(shot_file),
                        width=1280,
                        height=720,
                        byte_size=len(_MINIMAL_PNG),
                        for_llm="已生成视口截图，1280x720 像素。",
                    )
                )
                sent_to_chat: list[object] = []

                async def _fake_send(msg):
                    sent_to_chat.append(msg)

                admin = SimpleNamespace(
                    is_admin=lambda: True,
                    get_sender_id=lambda: "u1",
                    get_session_id=lambda: "s1",
                    unified_msg_origin="qq:private:u1",
                    image_result=lambda p: ("QQ_IMG", p),
                    send=_fake_send,
                )

                # 1. 视觉模型 + send_to_user=True：通过 event.send 发图到 QQ，生成器仅产出 1 个 CallToolResult（不双 yield None）
                out = [
                    x
                    async for x in plugin.bsk_inspect(
                        admin, action="screenshot", send_to_user=True
                    )
                ]
                self.assertEqual(sent_to_chat, [("QQ_IMG", str(shot_file))])
                self.assertEqual(len(out), 1)
                from mcp.types import CallToolResult, ImageContent, TextContent

                self.assertIsInstance(out[0], CallToolResult)
                self.assertEqual(len(out[0].content), 2)
                self.assertIsInstance(out[0].content[0], TextContent)
                self.assertIsInstance(out[0].content[1], ImageContent)
                self.assertEqual(out[0].content[1].mimeType, "image/png")
                self.assertEqual(base64.b64decode(out[0].content[1].data), _MINIMAL_PNG)

                # 2. 纯文本模型（modalities=["text"]）自动不塞图像块，返回清晰文本
                current_prov["p"] = text_provider
                out_text = [
                    x async for x in plugin.bsk_inspect(admin, action="screenshot")
                ]
                self.assertEqual(len(out_text), 1)
                self.assertIsInstance(out_text[0], str)

                # 3. 显式 return_image_to_llm=True 强制直返视觉块
                out_forced = [
                    x
                    async for x in plugin.bsk_inspect(
                        admin, action="screenshot", return_image_to_llm=True
                    )
                ]
                self.assertEqual(len(out_forced), 1)
                self.assertIsInstance(out_forced[0], CallToolResult)
            finally:
                await plugin.terminate()

    async def test_cep_role_badge_and_explicit_focus_forwarded_to_session_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _registry):
            fake = _RecordingRunner()

            class _FakeCepApi:
                def capabilities(self):
                    return {"cep_v2_primitives": ["register_capability_panel", "register_extension"]}

                def register_capability_panel(self, *a, **kw):
                    return "panel_tok"

                def register_extension(self, *a, **kw):
                    return "ext_tok"

                async def get_role_public_identity(self, *, user_id="", **kw):
                    del kw
                    if user_id == "u_master":
                        return {
                            "ok": True,
                            "display_name": "小伴",
                            "theme_color": "#3B82F6",
                        }
                    return {"ok": False}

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
            plugin.service.recover_orphans = AsyncMock(return_value=0)
            await plugin.initialize()
            try:
                plugin.on_companion_cep_ready(_FakeCepApi())
                admin = SimpleNamespace(
                    is_admin=lambda: True,
                    get_sender_id=lambda: "u_master",
                    get_session_id=lambda: "s_priv",
                    unified_msg_origin="qq:private:u_master",
                )
                reply = await plugin.bsk_session(admin, action="start", focus=True)
                self.assertIn("小伴 · AstrBot", reply)
                self.assertIn("弹到前台", reply)

                start_call = next(c for c in fake.calls if c[:2] == ["session", "start"])
                self.assertIn("--focus", start_call)
                self.assertNotIn("--no-focus", start_call)
                self.assertIn("--agent-name", start_call)
                self.assertEqual(start_call[start_call.index("--agent-name") + 1], "小伴 · AstrBot")
                self.assertIn("--project", start_call)
                self.assertEqual(start_call[start_call.index("--project") + 1], "AstrBot")
                self.assertIn("--controller-color", start_call)
                self.assertEqual(start_call[start_call.index("--controller-color") + 1], "#3b82f6")
            finally:
                await plugin.terminate()


class TestV070HardeningRegressions(unittest.IsolatedAsyncioTestCase):
    """v0.7.0 并发隔离、协作凭证、守护自愈与边界回归测试。"""

    async def test_multi_session_cold_open_uses_distinct_scopes_and_blocks_sid_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1", "max_sessions": 4}, data_dir=tmp)
            fake = _RecordingRunner()
            sid_seq = iter(["sidA", "sidB", "sidA"])

            fake.handlers[("open",)] = lambda _call: {
                "session_id": next(sid_seq),
                "browser_instance_id": "b1",
                "final_url": "https://example.com/",
            }
            svc = BskService(settings, runner=fake)

            r_a = await svc.open_url("umo_A", "https://example.com/a")
            r_b = await svc.open_url("umo_B", "https://example.com/b")
            self.assertEqual(r_a["session_id"], "sidA")
            self.assertEqual(r_b["session_id"], "sidB")

            open_calls = [c for c in fake.calls if c[0] == "open"]
            scope_a = open_calls[0][open_calls[0].index("--scope") + 1]
            scope_b = open_calls[1][open_calls[1].index("--scope") + 1]
            self.assertNotEqual(scope_a, scope_b)

            # 若异常 daemon 为 umo_C 返回已被 umo_A 占用的 sidA，必须拒绝且不污染 umo_A
            with self.assertRaises(errors.BskProtocolError) as err:
                await svc.open_url("umo_C", "https://example.com/c")
            self.assertEqual(err.exception.code, "session_scope_collision")
            self.assertEqual(svc.sessions._entries["umo_A"].session.session_id, "sidA")
            await svc.shutdown()

    async def test_hot_open_uncertain_busy_coop_journal_and_badge_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings(
                {"browser_instance_id": "b1", "controller_name": "小伴 · AstrBot"},
                data_dir=tmp,
            )
            fake = _RecordingRunner()
            open_calls = {"n": 0}

            def _open_handler(call: list[str]):
                open_calls["n"] += 1
                n = open_calls["n"]
                if n == 1:
                    return {"final_url": "https://example.com/1", "context_id": "ctx_1", "control_policy": "target"}
                if n == 2:
                    # 热路径遇到 session_busy -> 必须重试一次并成功
                    return BskResult(ok=False, exit_code=1, data={"code": "session_busy", "message": "busy"})
                if n == 3:
                    return {"final_url": "https://example.com/2", "context_id": "ctx_2", "control_policy": "target"}
                if n == 4:
                    # 热路径遇到 user_aborted -> 必须清空 coop_receipts
                    return BskResult(ok=False, exit_code=1, data={"code": "user_aborted", "message": "stopped"})
                if n == 5:
                    # 热路径遇到 session_gone -> 必须删旧 journal 并回退 acquire(含徽章/尺寸/无痕)
                    return BskResult(ok=False, exit_code=1, data={"code": "not_found", "message": "session gone"})
                if n == 6:
                    return {"final_url": "https://example.com/rebuilt", "context_id": "ctx_3", "control_policy": "target"}
                # 热路径遇到 outcome_unknown -> 必须标 uncertain
                return BskResult(
                    ok=False,
                    exit_code=3,
                    data={"code": "timeout", "message": "lost", "data": {"effect_state": "unknown"}},
                )

            start_sids = iter(["s001", "s002"])
            fake.handlers[("session", "start")] = lambda _c: {
                "session_id": next(start_sids),
                "browser_instance_id": "b1",
                "agent_window_id": 10,
            }
            fake.handlers[("open",)] = _open_handler

            svc = BskService(settings, runner=fake)
            # 1. 首次因带 controller_name 走 session start + open
            await svc.open_url("k_hot", "https://example.com/1")
            self.assertIn("s001", {e.session_id for e in svc.journal.load()})

            # 2. 热路径 session_busy 重试一次成功
            r2 = await svc.open_url("k_hot", "https://example.com/2")
            self.assertEqual(r2["url"], "https://example.com/2")

            # 3. 热路径 user_aborted 清空协作凭证
            self.assertTrue(svc.sessions.has_valid_coop_context("k_hot", None))
            with self.assertRaises(errors.BskError):
                await svc.open_url("k_hot", "https://example.com/abort")
            self.assertFalse(svc.sessions.has_valid_coop_context("k_hot", None))

            # 4. 热路径 session_gone 清旧 journal，且重建保留 --agent-name / --width / --height / --incognito
            r_rebuilt = await svc.open_url(
                "k_hot", "https://example.com/rebuilt", width=1024, height=768, incognito=True
            )
            self.assertEqual(r_rebuilt["session_id"], "s002")
            journal_sids = {e.session_id for e in svc.journal.load()}
            self.assertNotIn("s001", journal_sids)
            self.assertIn("s002", journal_sids)
            start_calls = [c for c in fake.calls if c[:2] == ["session", "start"]]
            self.assertEqual(len(start_calls), 2)
            self.assertIn("--agent-name", start_calls[1])
            self.assertIn("--width", start_calls[1])
            self.assertIn("--incognito", start_calls[1])

            # 5. 热路径 outcome_unknown 必须标 uncertain 并阻断后续写操作
            with self.assertRaises(errors.BskOutcomeUnknown):
                await svc.open_url("k_hot", "https://example.com/unknown")
            self.assertTrue(svc.sessions._entries["k_hot"].session.uncertain)
            with self.assertRaises(errors.BskOutcomeUnknown):
                await svc.open_url("k_hot", "https://example.com/blocked")
            await svc.shutdown()

    async def test_cold_open_with_nav_payload_but_missing_sid_never_double_opens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("open",)] = lambda _c: {
                "final_url": "https://example.com/paid",
                "tab_id": 7,
            }
            svc = BskService(settings, runner=fake)
            with self.assertRaises(errors.BskProtocolError):
                await svc.open_url("k_nodup", "https://example.com/paid")
            open_calls = [c for c in fake.calls if c[0] == "open"]
            self.assertEqual(len(open_calls), 1)

    async def test_step_and_plan_strict_actions_attach_observation(self) -> None:
        # 单元分类校验
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "press", "--params", '{"key":"Enter"}']
            ),
            cooperation.COOP_MODE_STRICT,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "press", "--params", '{"ref":"e1","key":"Enter"}']
            ),
            cooperation.COOP_MODE_TARGETED,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "wheel", "--params", '{"delta_y":300}']
            ),
            cooperation.COOP_MODE_STRICT,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "click", "--params", '{"capture_id":"c1","image_x":5,"image_y":8}']
            ),
            cooperation.COOP_MODE_STRICT,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "drag", "--params", '{"source":{"ref":"e1"},"delta":{"x":10,"y":0}}'],
                relaxed_unshared=False,
            ),
            cooperation.COOP_MODE_STRICT,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["step", "--action", "drag", "--params", '{"source":{"ref":"e1"},"delta":{"x":10,"y":0}}'],
                relaxed_unshared=True,
            ),
            cooperation.COOP_MODE_TARGETED,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["plan", "--steps", '[{"action":"press","key":"Enter"}]']
            ),
            cooperation.COOP_MODE_STRICT,
        )

        # 端到端 bsk_interact(press 无目标, sync_after=True) 必须附带顶层 --observation
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("step",)] = lambda _c: {
                "ok": True,
                "post": {"url": "https://example.com/", "context_id": "ctx_71", "observation": {"text": "@vom 2\nL1 page"}},
            }
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k_obs")
            await svc.interact("k_obs", "press", press_key="Enter", sync_after=True)
            step_call = next(c for c in fake.calls if c[0] == "step")
            self.assertIn("--observation", step_call)
            self.assertEqual(step_call[step_call.index("--observation") + 1], "obs_70")
            await svc.shutdown()

    async def test_daemon_stop_lock_race_and_ready_timeout_returns_false(self) -> None:
        import asyncio as _asyncio

        class _FakeProc:
            def __init__(self, pid: int = 8888) -> None:
                self.pid = pid
                self.returncode: int | None = None
                self.stdin = SimpleNamespace(is_closing=lambda: False, close=lambda: None)
                self.terminated = False

            def terminate(self) -> None:
                self.terminated = True
                self.returncode = 0

            def kill(self) -> None:
                self.terminated = True
                self.returncode = -9

            async def wait(self) -> int:
                return self.returncode if self.returncode is not None else 0

        # 1. 就绪超时必须清理子进程并返回 False，recover_from_breakaway 不得误置 self_healed=True
        fake = _RecordingRunner()
        fake.handlers[("status",)] = lambda _c: BskResult(ok=False, exit_code=2, data={})
        sup = daemon.DaemonSupervisor(fake)
        proc1 = _FakeProc(pid=8801)
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc1)):
            ok = await sup.recover_from_breakaway(ready_timeout=0.5)
        self.assertFalse(ok)
        self.assertFalse(sup.self_healed)
        self.assertFalse(sup.owns_process)
        self.assertTrue(proc1.terminated)

        # 2. 并发 stop() 发生在轮询期间不得抛 AttributeError，且优雅终止子进程
        sup2 = daemon.DaemonSupervisor(fake)
        proc2 = _FakeProc(pid=8802)
        with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc2)):
            start_task = _asyncio.create_task(sup2.ensure_started(ready_timeout=3.0))
            await _asyncio.sleep(0.05)
            await sup2.stop()
            started = await start_task
        self.assertFalse(started)
        self.assertFalse(sup2.owns_process)
        self.assertTrue(proc2.terminated)

    async def test_run_step_dynamic_timeout_tail_hint_and_upload_download_reject_sync_after(self) -> None:
        # 1. run_step 动态超时计入 timeout_ms + wait_timeout_ms
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings(
                {"browser_instance_id": "b1", "command_timeout_sec": 30.0},
                data_dir=tmp,
            )
            seen_timeouts: list[float] = []
            fake = _RecordingRunner()
            orig_run = fake.run

            async def _capture_run(args, *, timeout=None, expect_json=True, extra_env=None):
                if args and args[0] == "step" and timeout is not None:
                    seen_timeouts.append(float(timeout))
                return await orig_run(args, timeout=timeout, expect_json=expect_json, extra_env=extra_env)

            fake.run = _capture_run  # type: ignore[method-assign]
            fake.handlers[("step",)] = lambda _c: {"ok": True, "post": {"url": "https://example.com"}}
            svc = BskService(settings, runner=fake)
            await svc.start_session(key="k_t")
            await svc.run_step(
                "k_t",
                step_action="click",
                params={"ref": "e1", "timeout_ms": 30000},
                until_visible="#ok",
                wait_timeout_ms=25000,
            )
            self.assertTrue(seen_timeouts and seen_timeouts[0] >= 65.0)

            # 2. upload / download 在服务层同样拒绝 sync_after
            for act in ("upload", "download"):
                with self.assertRaises(errors.BskError) as err:
                    await svc.interact("k_t", act, sync_after=True, target="@e1")
                self.assertEqual(err.exception.code, "invalid_params")
            await svc.shutdown()

        # 3. render_native_vom 截断保留尾部恢复提示行且严格不超 max_chars
        lines = [
            '[state tab=1 url="https://example.com"]',
            "@vom 2",
            *[f'  @e{i} button "按钮项目编号 {i:03d}"' for i in range(1, 80)],
            "[hint: run `bsk sync --find <kw>` to filter]",
        ]
        raw = "\n".join(lines)
        clipped = pages.render_native_vom(raw, max_chars=400)
        self.assertLessEqual(len(clipped), 400)
        self.assertIn(pages.TRUNCATION_NOTE, clipped)
        self.assertIn("[hint: run `bsk sync --find <kw>` to filter]", clipped)

    async def test_empty_screenshot_not_reported_over_8mib_and_stop_rejects_new_params(self) -> None:
        # 1. stop 拒绝 focus / agent_name / project / controller_color
        for bad_kw in (
            {"focus": True},
            {"agent_name": "bot"},
            {"project": "p"},
            {"controller_color": "#2563eb"},
        ):
            with self.assertRaises(tools.BskToolError):
                tools.validate("bsk_session", tools.normalize_args({"action": "stop", **bad_kw}))

        # 2. 空截图文件不得误报"超过 8 MiB"；仅传 controller_color 时可复用配置中的 controller_name
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _registry):
            empty_shot = Path(tmp) / "empty.png"
            empty_shot.write_bytes(b"")
            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "idle_release_sec": 0,
                    "controller_name": "已配助手",
                    "journal_path": str(Path(tmp) / "sessions.json"),
                    "screenshot_dir": tmp,
                },
            )
            payload = ShotPayload(
                path=str(empty_shot), width=0, height=0, byte_size=0, for_llm="截图完成"
            )
            out = await plugin._build_screenshot_llm_result(payload, "截图完成", include_image=True)
            self.assertIsInstance(out, str)
            self.assertNotIn("超过 8 MiB", out)
            self.assertIn("为空", out)

            validated = tools.validate(
                "bsk_session",
                tools.normalize_args({"action": "start", "controller_color": "#112233"}),
            )
            name, _proj, color = await plugin._resolve_controller_badge(validated)
            self.assertEqual(name, "已配助手")
            self.assertEqual(color, "#112233")

    async def test_real_astrbot_executor_screenshot_dual_channel_single_yield(self) -> None:
        """经真实 AstrBot FunctionToolExecutor._execute_local 执行 send_to_user=True 必须仅产 1 个 CallToolResult。"""
        try:
            from astrbot.core.agent.run_context import ContextWrapper
            from astrbot.core.agent.tool import FunctionTool
            from astrbot.core.astr_agent_runtime.context import AstrAgentContext
            from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
            from astrbot.core.message.message_event_result import MessageEventResult
            from astrbot.core.platform.astr_message_event import AstrMessageEvent
            from astrbot.core.star.context import Context
            from mcp.types import CallToolResult, ImageContent, TextContent
        except Exception:
            self.skipTest("真实 AstrBot 运行时不可用，跳过执行器契约测试")

        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _registry):
            shot_file = Path(tmp) / "real_exec.png"
            shot_file.write_bytes(_MINIMAL_PNG)

            vision_provider = SimpleNamespace(provider_config={"modalities": ["text", "image"]})

            class _RealLikeContext(Context):
                def __init__(self) -> None:
                    pass

                def get_config(self, *args, **kwargs):
                    return {}

                def get_using_provider(self, umo: str = ""):
                    return vision_provider

            ctx = _RealLikeContext()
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
                plugin.service.screenshot_ex = AsyncMock(
                    return_value=ShotPayload(
                        path=str(shot_file),
                        width=640,
                        height=480,
                        byte_size=len(_MINIMAL_PNG),
                        for_llm="已生成视口截图，640x480 像素。",
                    )
                )
                sent_messages: list[object] = []

                class _RealLikeEvent(AstrMessageEvent):
                    unified_msg_origin = "qq:private:u_exec"

                    def __init__(self) -> None:
                        self._result = None

                    def is_admin(self) -> bool:
                        return True

                    def get_sender_id(self) -> str:
                        return "u_exec"

                    def get_session_id(self) -> str:
                        return "s_exec"

                    async def send(self, message) -> None:
                        sent_messages.append(message)

                ev = _RealLikeEvent()
                fn_tool = FunctionTool(
                    name="bsk_inspect",
                    description="inspect",
                    parameters={},
                    handler=plugin.bsk_inspect,
                )
                run_ctx = ContextWrapper(
                    context=AstrAgentContext(context=ctx, event=ev)
                )
                emitted = [
                    item
                    async for item in FunctionToolExecutor._execute_local(
                        fn_tool,
                        run_ctx,
                        action="screenshot",
                        send_to_user=True,
                    )
                ]
                # 绝不能产出 None（否则 ToolLoopAgentRunner 立即进入 AgentState.DONE 并重复写 tool_call_id）
                self.assertEqual(len(emitted), 1)
                self.assertIsInstance(emitted[0], CallToolResult)
                self.assertEqual(len(emitted[0].content), 2)
                self.assertIsInstance(emitted[0].content[0], TextContent)
                self.assertIsInstance(emitted[0].content[1], ImageContent)
                self.assertEqual(len(sent_messages), 1)
                self.assertIsInstance(sent_messages[0], MessageEventResult)
                self.assertIsNone(ev.get_result())

                # 同类排查：旧版 bsk_screenshot 也必须遵守同一单一 yield + event.send 契约
                plugin.service.screenshot = AsyncMock(
                    return_value=ShotPayload(
                        path=str(shot_file),
                        width=640,
                        height=480,
                        byte_size=len(_MINIMAL_PNG),
                        for_llm="已生成旧版视口截图。",
                    )
                )
                legacy_tool = FunctionTool(
                    name="bsk_screenshot",
                    description="legacy screenshot",
                    parameters={},
                    handler=plugin.bsk_screenshot,
                )
                sent_messages.clear()
                legacy_emitted = [
                    item
                    async for item in FunctionToolExecutor._execute_local(
                        legacy_tool,
                        run_ctx,
                        full_page=False,
                    )
                ]
                self.assertEqual(len(legacy_emitted), 1)
                self.assertIsInstance(legacy_emitted[0], CallToolResult)
                self.assertEqual(len(sent_messages), 1)
                self.assertIsInstance(sent_messages[0], MessageEventResult)
                self.assertIsNone(ev.get_result())
            finally:
                await plugin.terminate()

    async def test_cooperation_step_plan_nav_invalidation_top_refs_and_cold_open_recovery(self) -> None:
        """step/plan 导航失效与顶层 source/from/to ref 检测；冷启动缺 window_id 补查与局部纳管 _owned 同步。"""
        # 1. step/plan 导航动作触发标签页上下文失效与离空白页标记
        self.assertTrue(
            cooperation.command_invalidates_tab_context(
                ["step", "--action", "navigate", "--params", '{"url":"https://a.com"}']
            )
        )
        self.assertTrue(
            cooperation.command_leaves_blank_tab(
                ["step", "--action", "navigate", "--params", '{"url":"https://a.com"}']
            )
        )
        self.assertTrue(
            cooperation.command_invalidates_tab_context(
                ["plan", "--steps", '[{"action":"click","ref":"@e1"},{"action":"navigate","url":"https://b.com"}]']
            )
        )
        self.assertFalse(
            cooperation.command_invalidates_tab_context(
                ["step", "--action", "click", "--params", '{"ref":"e1"}']
            )
        )
        # 2. 顶层字符串 source / from / to ref 识别
        self.assertTrue(
            cooperation.has_snapshot_ref_target(
                ["plan", "--steps", '[{"action":"drag","source":"@e1","delta":{"x":50,"y":0}}]']
            )
        )
        self.assertTrue(
            cooperation.has_snapshot_ref_target(
                ["plan", "--steps", '[{"action":"drag","from":"e2","to":"@e3"}]']
            )
        )

        # 3. 冷启动 open 缺 agent_window_id 时自动补查 session list；失败带 partial session_id 时对 list_sessions 可见
        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            fake.handlers[("open",)] = lambda _c: {
                "session_id": "s_nowin",
                "browser_instance_id": "b1",
                "final_url": "https://example.com/",
            }
            fake.handlers[("session", "list")] = lambda _c: {
                "sessions": [
                    {"session_id": "s_nowin", "agent_window_id": 777},
                    {"session_id": "s_part", "agent_window_id": 888},
                ]
            }
            svc = BskService(settings, runner=fake)
            await svc.open_url("k_nowin", "https://example.com/")
            recs = {e.session_id: e for e in svc.journal.load()}
            self.assertIn("s_nowin", recs)
            self.assertEqual(recs["s_nowin"].agent_window_id, 777)

            # 冷启动 open 建窗后导航超时但错误载荷带 partial session_id -> 必须进入 _owned 与 list_sessions()
            fake.handlers[("open",)] = lambda _c: BskResult(
                ok=False,
                exit_code=3,
                data={
                    "code": "timeout",
                    "message": "nav timeout",
                    "session_id": "s_part",
                    "data": {"effect_state": "unknown"},
                },
            )
            with self.assertRaises(errors.BskOutcomeUnknown):
                await svc.open_url("k_part", "https://example.com/slow")
            listed = svc.list_sessions()["sessions"]
            self.assertTrue(
                any(item["key"] == "k_part" and item["session_id"] == "s_part" and item["state"] == "active" for item in listed)
            )
            recs2 = {e.session_id: e for e in svc.journal.load()}
            self.assertEqual(recs2["s_part"].agent_window_id, 888)
            await svc.shutdown()

        # 4. 配置了 controller_name 但留空 controller_color 时仍可读取 CEP 角色主题色
        with tempfile.TemporaryDirectory() as tmp, _load_main_isolated() as (main_mod, _registry):
            class _ColorOnlyCep:
                def capabilities(self):
                    return {"cep_v2_primitives": ["register_capability_panel", "register_extension"]}

                def register_capability_panel(self, *a, **kw):
                    return "p"

                def register_extension(self, *a, **kw):
                    return "e"

                async def get_role_public_identity(self, *, user_id="", **kw):
                    del kw
                    return {"ok": True, "display_name": "CEP角色", "theme_color": "#AB12CD"}

            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "idle_release_sec": 0,
                    "controller_name": "自定义显示名",
                    "journal_path": str(Path(tmp) / "sessions.json"),
                    "screenshot_dir": tmp,
                },
            )
            plugin.service.recover_orphans = AsyncMock(return_value=0)
            await plugin.initialize()
            try:
                plugin.on_companion_cep_ready(_ColorOnlyCep())
                ev = SimpleNamespace(get_sender_id=lambda: "u1", get_platform_id=lambda: "qq")
                name, _proj, color = await plugin._resolve_controller_badge({}, ev)
                self.assertEqual(name, "自定义显示名")
                self.assertEqual(color, "#ab12cd")
            finally:
                await plugin.terminate()

    async def test_fill_clear_before_hot_open_coop_nested_timeout_policy_and_dead_list(self) -> None:
        """fill clear_before、热复用 open 协作凭证、嵌套 data.session_id、隐式 target 策略与死会话列表清洗。"""
        # 1. fill + no_clear=True 必须生成 clear_before=False（严禁发 no_clear 撞 deny_unknown_fields）
        fill_params = BskService._build_step_params_from_interact(
            "fill", {"target": "@e1", "value": "hello", "no_clear": True, "timeout_ms": 5000}
        )
        self.assertEqual(fill_params, {"ref": "e1", "value": "hello", "clear_before": False, "timeout_ms": 5000})
        self.assertNotIn("no_clear", fill_params)
        # 核对全 8 个 step 动作字段白名单
        self.assertEqual(
            BskService._build_step_params_from_interact("click", {"target": "@e2", "click_count": 2}),
            {"ref": "e2", "click_count": 2},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("hover", {"target": "@e3", "settle_ms": 200}),
            {"ref": "e3", "settle_ms": 200},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("wheel", {"target": "@e4", "delta_y": 120}),
            {"ref": "e4", "delta_x": 0, "delta_y": 120},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("scroll-to", {"target": "@e5"}),
            {"ref": "e5"},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("select", {"target": "@e6", "values": ["a"]}),
            {"ref": "e6", "values": ["a"]},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("press", {"target": "@e7", "key": "Enter"}),
            {"ref": "e7", "key": "Enter"},
        )
        self.assertEqual(
            BskService._build_step_params_from_interact("drag", {"target": "@e8", "to": "@e9"}),
            {"source": {"ref": "e8"}, "target": {"ref": "e9"}},
        )

        # 2. classify_command_coop("open") 与热复用 open 必带 --context（严格模式还须 --observation）
        self.assertEqual(
            cooperation.classify_command_coop(["open", "https://a.com", "--session", "s1"]),
            cooperation.COOP_MODE_STRICT_BOOTSTRAP,
        )
        self.assertEqual(
            cooperation.classify_command_coop(
                ["open", "https://a.com", "--session", "s1"], relaxed_unshared=True
            ),
            cooperation.COOP_MODE_TARGETED,
        )

        with tempfile.TemporaryDirectory() as tmp:
            settings = parse_settings({"browser_instance_id": "b1"}, data_dir=tmp)
            fake = _RecordingRunner()
            # 模拟真实 bsk 0.7.1 open --json：省略 control_policy，带 ctx / context_id / observation_id
            fake.handlers[("open",)] = lambda _c: {
                "session_id": "s_coop",
                "browser_instance_id": "b1",
                "agent_window_id": 101,
                "tab_id": 7,
                "final_url": "https://example.com/",
                "ctx": "ctx_coop",
                "context_id": "ctx_coop",
                "observation_id": "obs_coop",
                "observation": {"text": '@vom 2\nL1 page\n  @e1 button "OK"', "tab_id": 7},
            }
            fake.handlers[("click",)] = lambda _c: {"ok": True}
            svc = BskService(settings, runner=fake)

            # 冷启动 open（省略 control_policy）-> 必须按 target 策略缓存，连续两次 click 不触发额外 sync
            await svc.open_url("k_coop", "https://example.com/")
            await svc.interact("k_coop", "click", target="@e1")
            await svc.interact("k_coop", "click", target="@e1")
            self.assertEqual(sum(1 for c in fake.calls if c[:2] == ["cooperate", "sync"]), 0)

            # 热复用 open 在非 relaxed_unshared（旧版/共享页）下必带 --context 与 --observation
            svc.sessions._coop_capability = cooperation.CooperationCapability(
                supported=True,
                supports_observation=True,
                supports_policy=True,
                supports_relaxed_unshared=False,
            )
            await svc.open_url("k_coop", "https://example.com/2")
            last_open = [c for c in fake.calls if c and c[0] == "open"][-1]
            self.assertIn("--context", last_open)
            self.assertIn("--observation", last_open)

            # 3. 冷启动导航超时嵌套 data.session_id 必须纳管落盘且绝不误判不支持冷启动
            fake.handlers[("session", "list")] = lambda _c: {
                "sessions": [{"session_id": "s_nested_to", "agent_window_id": 505}]
            }
            fake.handlers[("open",)] = lambda _c: BskResult(
                ok=False,
                exit_code=3,
                data={
                    "code": "timeout",
                    "message": "navigation timed out",
                    "data": {
                        "session_id": "s_nested_to",
                        "tab_id": 19,
                        "reached": "timeout",
                        "timeout_ms": 1500,
                    },
                },
            )
            with self.assertRaises(errors.BskError):
                await svc.open_url("k_nested", "https://example.com/slow")
            self.assertIsNot(svc.sessions._cold_open_supported, False)
            listed = svc.list_sessions()["sessions"]
            self.assertTrue(
                any(
                    item["key"] == "k_nested"
                    and item["session_id"] == "s_nested_to"
                    and item["state"] == "active"
                    for item in listed
                )
            )
            recs = {e.session_id: e for e in svc.journal.load()}
            self.assertIn("s_nested_to", recs)
            self.assertEqual(recs["s_nested_to"].agent_window_id, 505)

            # 4. 热会话 BskSessionGone 后冷重建失败，list_sessions 绝不能把死会话标为 active
            call_seq = {"n": 0}

            def _gone_then_fail(_c: list[str]) -> BskResult:
                call_seq["n"] += 1
                if call_seq["n"] == 1:
                    return BskResult(
                        ok=False,
                        exit_code=2,
                        data={"code": "not_found", "message": "session gone", "reason": "session_not_found"},
                    )
                return BskResult(
                    ok=False,
                    exit_code=1,
                    data={"code": "internal_error", "message": "browser crashed"},
                )

            fake.handlers[("open",)] = _gone_then_fail
            with self.assertRaises(errors.BskError):
                await svc.open_url("k_coop", "https://example.com/dead")
            listed_after_dead = svc.list_sessions()["sessions"]
            self.assertFalse(
                any(item["key"] == "k_coop" and item["state"] == "active" for item in listed_after_dead)
            )
            await svc.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
