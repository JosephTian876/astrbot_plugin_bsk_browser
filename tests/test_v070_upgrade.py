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

from bsk import daemon, errors, pages, runner, sandbox, tools  # noqa: E402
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
    """#7 解除 VOM v2 3000 字 / 40 元素二次截断，保留完整树缩进与恢复提示。"""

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
            fake.handlers[("recipe", "save")] = lambda call: {
                "saved": True,
                "name": "daily_checkin",
                "revision": 2,
                "file_arg": call[call.index("--file") + 1],
            }
            svc = BskService(settings, runner=fake)

            # 1. 通过 recipe JSON 对象直接保存，文件严格落在 <data_dir>/recipes/
            res = await svc.recipe(
                "k1",
                "save",
                recipe_doc={"name": "daily_checkin", "version": 1, "steps": []},
            )
            staged = Path(res["file"]).resolve()
            self.assertTrue(staged.is_relative_to((data_dir / sandbox.RECIPE_DIR_NAME).resolve()))
            self.assertTrue(staged.is_file())
            self.assertEqual(res["data"]["revision"], 2)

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

            # 冷启动 open：仅发起 1 条 bsk open 子进程（零 session start / prepare / claim）
            opened = await svc.open_url("k_fast", "https://example.com")
            self.assertEqual(opened["session_id"], "fast")
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(fake.calls[0][0], "open")
            self.assertIn("--no-focus", fake.calls[0])
            self.assertIn("--browser", fake.calls[0])
            # 协作凭证已直接从 open 回执缓存
            self.assertTrue(svc.sessions.has_valid_coop_context("k_fast", None))

            # 热复用 open：仍然仅新增 1 条带 --session fast 的 bsk open 子进程
            await svc.open_url("k_fast", "https://example.com/page2")
            self.assertEqual(len(fake.calls), 2)
            self.assertIn("--session", fake.calls[1])
            self.assertIn("fast", fake.calls[1])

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
                admin = SimpleNamespace(
                    is_admin=lambda: True,
                    get_sender_id=lambda: "u1",
                    get_session_id=lambda: "s1",
                    unified_msg_origin="qq:private:u1",
                    image_result=lambda p: ("QQ_IMG", p),
                )

                # 1. 视觉模型 + send_to_user=True：同时 QQ 发图 + 直返 CallToolResult(TextContent + ImageContent)
                out = [
                    x
                    async for x in plugin.bsk_inspect(
                        admin, action="screenshot", send_to_user=True
                    )
                ]
                self.assertEqual(len(out), 2)
                self.assertEqual(out[0], ("QQ_IMG", str(shot_file)))
                from mcp.types import CallToolResult, ImageContent, TextContent

                self.assertIsInstance(out[1], CallToolResult)
                self.assertEqual(len(out[1].content), 2)
                self.assertIsInstance(out[1].content[0], TextContent)
                self.assertIsInstance(out[1].content[1], ImageContent)
                self.assertEqual(out[1].content[1].mimeType, "image/png")
                self.assertEqual(base64.b64decode(out[1].content[1].data), _MINIMAL_PNG)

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
                            "display_name": "冬马和纱",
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
                self.assertIn("冬马和纱 · AstrBot", reply)
                self.assertIn("弹到前台", reply)

                start_call = next(c for c in fake.calls if c[:2] == ["session", "start"])
                self.assertIn("--focus", start_call)
                self.assertNotIn("--no-focus", start_call)
                self.assertIn("--agent-name", start_call)
                self.assertEqual(start_call[start_call.index("--agent-name") + 1], "冬马和纱 · AstrBot")
                self.assertIn("--project", start_call)
                self.assertEqual(start_call[start_call.index("--project") + 1], "AstrBot")
                self.assertIn("--controller-color", start_call)
                self.assertEqual(start_call[start_call.index("--controller-color") + 1], "#3b82f6")
            finally:
                await plugin.terminate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
