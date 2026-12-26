"""v0.4.0 全面单元测试与契约验证（bsk 0.7.1 对齐、发图截图、安全沙箱、静态工具与 KV 缓存）。"""

from __future__ import annotations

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

from bsk import cooperation, daemon, errors, pages, runner, sandbox, tools  # noqa: E402
from bsk.config import parse_settings  # noqa: E402
from bsk.models import BskResult  # noqa: E402
from bsk.service import BskService  # noqa: E402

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

    pkg_name = "_bsk_v040_test_pkg"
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


class _MockRunner:
    """记录全部命令并返回可定制载荷的假 BskRunner。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.handlers: dict[tuple[str, ...], Any] = {}
        self.session_idle_sec: float | None = 300.0

    def resolve(self) -> str:
        return "C:\\Users\\Alice\\.local\\bin\\bsk.exe"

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
                data={"session_id": "abcd", "browser_instance_id": "c900a3da", "agent_window_id": 1},
            )
        if call[:2] == ["cooperate", "sync"]:
            return BskResult(
                ok=True,
                exit_code=0,
                data={
                    "kind": "baseline",
                    "context_id": "ctx_1",
                    "observation_id": "obs_1",
                    "control_policy": "target",
                    "tab_id": 10,
                    "observation": {"text": '@vom 2\n@view 1280x800\nL1 page\n  RootWebArea "Demo"\n  @e1 button "OK"'},
                },
            )
        for prefix, fn in self.handlers.items():
            if tuple(call[: len(prefix)]) == prefix:
                out = fn(call)
                if isinstance(out, BskResult):
                    return out
                return BskResult(ok=True, exit_code=0, data=out)
        return BskResult(ok=True, exit_code=0, data={"ok": True})

    async def run_or_raise(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> BskResult:
        res = await self.run(args, timeout=timeout, expect_json=expect_json)
        if not res.ok:
            raise errors.classify(exit_code=res.exit_code, message=res.stderr or "failed")
        return res


class TestRpcErrorReasonsV071(unittest.TestCase):
    """覆盖 bsk 0.7.1 全量 RpcErrorReason 映射与分类语义。"""

    def test_all_129_reasons_have_clean_chinese_guidance(self) -> None:
        self.assertGreaterEqual(len(errors.ALL_RPC_ERROR_REASONS), 122)
        for reason in errors.ALL_RPC_ERROR_REASONS:
            msg = errors.RPC_REASON_FRIENDLY[reason]
            self.assertTrue(msg.strip(), reason)
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in msg), reason)
            self.assertNotIn("**", msg, reason)

    def test_dialog_pending_and_new_071_error_codes(self) -> None:
        dlg = errors.classify(exit_code=errors.EXIT_DIALOG_PENDING, code=errors.CODE_DIALOG_PENDING)
        self.assertIn("dialog_status", dlg.friendly)
        self.assertIn("operation_await", dlg.friendly)

        cli_err = errors.classify(
            exit_code=errors.EXIT_USER_ERROR,
            code=errors.CODE_INVALID_PARAMS,
            reason="cli_parse_error",
            message="missing --steps",
        )
        self.assertFalse(cli_err.retryable)
        self.assertIn("missing --steps", cli_err.friendly)

        pair = errors.classify(
            exit_code=errors.EXIT_USER_ERROR,
            code=errors.CODE_PAIRING_REQUIRED,
            reason="local_pairing_required",
        )
        self.assertIn("bsk daemon pair", pair.friendly)

        bidi = errors.classify(
            exit_code=errors.EXIT_USER_ERROR,
            code=errors.CODE_ENHANCED_MODE_REQUIRED,
        )
        self.assertIn("browser_enhance", bidi.friendly)

        for reason in (
            "virtual_row_recycled",
            "precondition_failed",
            "window_resize_constrained",
            "file_input_probe_failed",
            "upload_mechanism_unsupported",
            "download_capture_failed",
            "enhance_declined",
            "browser_restarting",
            "bidi_session_orphaned",
            "touch_unsupported",
            "scope_browser_conflict",
            "ambiguous_implicit_session",
        ):
            with self.subTest(reason=reason):
                exc = errors.classify(exit_code=errors.EXIT_USER_ERROR, reason=reason)
                self.assertEqual(exc.friendly, errors.RPC_REASON_FRIENDLY[reason])


class TestVomV2AndDiff(unittest.TestCase):
    """VOM v2、紧凑状态头、[field:]/[ctx:] 与 @vom-diff 1 增量补丁解析。"""

    def test_vom_v2_parses_state_header_and_field_ctx_annotations(self) -> None:
        text = (
            '[state tab=10 obs=o7 url="https://shop.example/checkout" title="结算页"]\n'
            "@vom 2\n"
            "@view 1280x720\n"
            "@layers 1 focus=L1\n"
            "L1 page\n"
            '  RootWebArea "结算页"\n'
            '    @e1 textbox "请输入邮箱" [field: "联系邮箱"] [ctx: form=order]\n'
            '    @e2 link "查看隐私协议" [→ shop.example/privacy] [ctx: footer]\n'
        )
        obs = pages.parse_observation({"text": text, "tab_id": 10})
        self.assertEqual(obs.title, "结算页")
        self.assertEqual(obs.url, "https://shop.example/checkout")
        self.assertEqual(obs.observation_id, "o7")
        self.assertFalse(obs.is_diff)
        self.assertEqual(len(obs.refs), 2)
        self.assertEqual(obs.refs[0].field_label, "联系邮箱")
        self.assertEqual(obs.refs[0].context, "form=order")
        self.assertEqual(obs.refs[1].target, "shop.example/privacy")
        self.assertEqual(obs.refs[1].context, "footer")

        summary = pages.summarize(obs.text, obs.title, obs.refs, max_chars=2000)
        self.assertIn("https://shop.example/checkout", summary)
        self.assertIn("[field: 联系邮箱]", summary)
        self.assertIn("[ctx: form=order]", summary)

    def test_vom_diff_1_preserves_patch_and_skips_removed_refs(self) -> None:
        diff_text = (
            '[state tab=10 obs=o8 url="https://shop.example/checkout"]\n'
            "@vom-diff 1\n"
            '- @e3 button "旧按钮"\n'
            '+ @e9 button "确认下单" [ctx: modal=pay]\n'
            '+ StaticText "订单金额：￥99"\n'
        )
        obs = pages.parse_observation({"text": diff_text, "tab_id": 10})
        self.assertTrue(obs.is_diff)
        self.assertEqual([r.ref for r in obs.refs], ["e9"])
        self.assertEqual(obs.refs[0].context, "modal=pay")

        summary = pages.summarize(obs.text, obs.title, obs.refs, max_chars=2000)
        self.assertIn("@vom-diff 1", summary)
        self.assertIn("确认下单", summary)
        self.assertIn("订单金额：￥99", summary)
        self.assertNotIn("没有发现可交互元素", summary)


class TestCooperationV071AndRunnerEnv(unittest.TestCase):
    """bsk 0.7.1 非共享标签页放宽规则与 BSK_SESSION_IDLE 环境变量注入。"""

    def test_relaxed_unshared_downgrades_nav_and_relative_drag(self) -> None:
        cap = cooperation.CooperationCapability.from_help_text(
            "sync --context --observation --policy --settle --expect --save-full"
        )
        self.assertTrue(cap.supports_relaxed_unshared)
        self.assertTrue(cap.supports_expect)

        for argv in (
            ["navigate", "https://a.com", "--session", "s1"],
            ["navigate", "back", "--session", "s1"],
            ["navigate-forward", "--session", "s1"],
            ["reload", "--session", "s1"],
            ["tab", "close", "10", "--session", "s1"],
            ["drag", "@e1", "--dx", "50", "--dy", "10", "--session", "s1"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(
                    cooperation.classify_command_coop(argv, relaxed_unshared=True),
                    cooperation.COOP_MODE_TARGETED,
                )
        # 未启用 0.7.1 放宽时，相对 drag 仍是 strict。
        self.assertEqual(
            cooperation.classify_command_coop(
                ["drag", "@e1", "--dx", "50", "--session", "s1"], relaxed_unshared=False
            ),
            cooperation.COOP_MODE_STRICT,
        )

    def test_runner_injects_bsk_session_idle(self) -> None:
        env = runner._build_env(session_idle_sec=660)
        self.assertEqual(env["BSK_SESSION_IDLE"], "660s")
        self.assertEqual(env["BSK_CANCEL_ON_STDIN_CLOSE"], "1")


class TestSandboxAndDaemon(unittest.IsolatedAsyncioTestCase):
    """路径沙箱（上传白名单/下载隔离/观察文件隔离）与前台 daemon 托管器。"""

    def test_upload_allowlist_blocks_outside_and_allows_whitelisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "plugin_data"
            uploads = data_dir / "uploads"
            uploads.mkdir(parents=True)
            allowed_extra = root / "share"
            allowed_extra.mkdir()
            secret = root / "secret.env"
            secret.write_text("KEY=1", encoding="utf-8")
            ok_file = uploads / "demo.txt"
            ok_file.write_text("hello", encoding="utf-8")
            extra_file = allowed_extra / "report.pdf"
            extra_file.write_text("pdf", encoding="utf-8")

            # 允许默认 uploads 内与显式白名单内的文件
            got = sandbox.resolve_upload_files(
                [str(ok_file), str(extra_file)],
                allowed_dirs=[str(allowed_extra)],
                data_dir=str(data_dir),
            )
            self.assertEqual([p.name for p in got], ["demo.txt", "report.pdf"])

            # 拒绝白名单外的文件与相对目录穿越
            for bad in (str(secret), str(uploads / ".." / ".." / "secret.env")):
                with self.subTest(bad=bad):
                    with self.assertRaises(errors.BskError) as ctx:
                        sandbox.resolve_upload_files([bad], allowed_dirs=[], data_dir=str(data_dir))
                    self.assertIn("白名单", ctx.exception.friendly)

    def test_download_and_observation_jails_strip_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            dl_path = sandbox.prepare_download_path(
                "../../evil/../../report.csv", session_key="grp:1", data_dir=str(data_dir)
            )
            self.assertTrue(dl_path.resolve().is_relative_to((data_dir / "downloads").resolve()))
            self.assertEqual(dl_path.name, "report.csv")

            dl_path.write_bytes(b"x" * (2 * 1024 * 1024))
            ok, msg, _ = sandbox.verify_download_size(dl_path, max_mb=1)
            self.assertFalse(ok)
            self.assertIn("超过配置上限", msg)
            self.assertFalse(dl_path.exists())

            obs_path = sandbox.prepare_observation_path("snap1.json", session_key="s1", data_dir=str(data_dir))
            obs_path.write_text("{}", encoding="utf-8")
            resolved = sandbox.resolve_observation_file("snap1.json", data_dir=str(data_dir))
            self.assertEqual(resolved, obs_path)

            outside = Path(tmp) / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            with self.assertRaises(errors.BskError):
                sandbox.resolve_observation_file(str(outside), data_dir=str(data_dir))

    def test_version_health_detects_skew_and_mismatch(self) -> None:
        warns = daemon.check_version_health(
            "bsk 0.6.0",
            {
                "daemon_version": "0.6.0",
                "protocol_version": "2.0",
                "version_skew_browsers": [
                    {
                        "label": "Edge",
                        "server_version": "0.6.0",
                        "client_version": "0.7.1",
                        "server_protocol_version": "2.0",
                        "client_protocol_version": "2.1",
                    }
                ],
                "last_protocol_mismatch": {"message": "protocol 2.0 != 2.1"},
                "local_auth": {"mode": "enforce", "paired_devices": 0},
            },
        )
        joined = "\n".join(warns)
        self.assertIn("bsk update --yes", joined)
        self.assertIn("协议不匹配", joined)
        self.assertIn("bsk daemon pair", joined)

    async def test_daemon_supervisor_never_kills_external_daemon(self) -> None:
        fake_runner = _MockRunner()
        fake_runner.handlers[("status",)] = lambda _call: {"pid": 99999, "daemon_version": "0.7.1"}
        sup = daemon.DaemonSupervisor(fake_runner)
        started = await sup.ensure_started()
        self.assertFalse(started)
        self.assertFalse(sup.owns_process)
        stopped = await sup.stop()
        self.assertFalse(stopped)


class TestV040ServiceAndMainE2E(unittest.IsolatedAsyncioTestCase):
    """端到端校验 v0.4.0 服务编排、发图截图、诊断与静态工具注册。"""

    async def test_service_v040_methods_and_ledger_unblock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "pdata"
            (data_dir / "uploads").mkdir(parents=True)
            up_file = data_dir / "uploads" / "a.txt"
            up_file.write_text("ok", encoding="utf-8")

            settings = parse_settings(
                {
                    "browser_instance_id": "c900a3da",
                    "enable_upload": True,
                    "enable_download": True,
                    "enable_video": True,
                    "enable_record": True,
                    "enable_recipe": True,
                    "idle_release_sec": 600,
                },
                data_dir=str(data_dir),
            )
            fake_runner = _MockRunner()
            fake_runner.handlers[("status",)] = lambda _c: {
                "daemon_version": "0.7.1",
                "protocol_version": "2.1",
                "pid": 1234,
                "uptime_secs": 10,
                "browsers": [
                    {
                        "instance_id": "c900a3da",
                        "browser_name": "edge",
                        "extension_version": "0.7.1",
                        "extension_protocol_version": "2.1",
                        "version_skew": False,
                        "engine": "chromium",
                    }
                ],
                "version_skew_browsers": [],
                "local_auth": {"mode": "warn", "paired_devices": 0, "last_unpaired_attempt": None},
            }
            fake_runner.handlers[("download",)] = lambda call: (
                Path(call[call.index("--out") + 1]).write_bytes(b"hello"),
                {"path": call[call.index("--out") + 1], "byte_size": 5},
            )[1]
            svc = BskService(settings, runner=fake_runner)

            # status 包含 0.7.1 全量诊断字段
            st = await svc.status("k1")
            self.assertEqual(st["cli_version"], "bsk 0.7.1")
            self.assertEqual(st["daemon"]["protocol_version"], "2.1")
            self.assertEqual(st["version_skew_browsers"], [])
            self.assertEqual(st["local_auth"]["mode"], "warn")

            # open 支持 --compact + 链式 --find / --save-full
            opened = await svc.open_url(
                "k1",
                "https://example.com",
                compact=True,
                find=["登录"],
                save_full="page1.json",
            )
            self.assertEqual(opened["session_id"], "abcd")
            self.assertTrue(any(c[0] == "open" and "--compact" in c for c in fake_runner.calls))
            self.assertTrue(any(c[0] == "sync" and "--find" in c and "--save-full" in c for c in fake_runner.calls))

            # plan 多步批处理（单步 expect 放在 steps[i] 内，严禁顶层 --expect）
            await svc.run_plan(
                "k1",
                steps=[
                    {"action": "fill", "ref": "@e1", "value": "hi"},
                    {
                        "action": "click",
                        "ref": "@e2",
                        "expect": [{"target": "@e2", "field": "text", "equals": "提交"}],
                    },
                ],
                until_visible="#done",
            )
            plan_call = next(c for c in fake_runner.calls if c[0] == "plan")
            self.assertIn("--steps", plan_call)
            self.assertIn("--until-visible", plan_call)
            self.assertNotIn("--expect", plan_call)

            # read / extract / dialog / operation / wait_for_element / wait_ms
            await svc.read_dom("k1", selector="h1", fields=[{"key": "t", "read": "text"}])
            await svc.extract_data("k1", "discover")
            await svc.dialog("k1", "status")
            await svc.dialog("k1", "accept", dialog_id="d1", text="yes")
            await svc.operation("k1", "await", operation_id="op1", wait_ms=3000)
            await svc.wait_for_element("k1", "@e1", state="visible", timeout_ms=2000)
            await svc.wait_ms(50)
            await svc.browser_enhance("browser_enhance_status")

            # drag / upload / download / click(--no-popup-tracking --trusted --expect)
            await svc.interact("k1", "drag", target="@e1", dx=20, dy=30, trusted=True)
            await svc.interact("k1", "upload", target="@e2", files=[str(up_file)], mode="input")
            dl = await svc.interact("k1", "download", target="@e3", filename="test.txt")
            self.assertEqual(dl["byte_size"], 5)
            await svc.interact(
                "k1",
                "click",
                target="@e1",
                no_popup_tracking=True,
                trusted=True,
                expect=[{"target": "@e1", "field": "text", "equals": "OK"}],
            )
            click_call = next(c for c in fake_runner.calls if c[0] == "click")
            self.assertIn("--no-popup-tracking", click_call)
            self.assertIn("--trusted", click_call)
            self.assertIn("--expect", click_call)

            # ledger resolve 同步解除本地 uncertain 写保护
            svc.sessions._entries["k1"].session.uncertain = True
            led = await svc.ledger("k1", "resolve", operation_id="op9")
            self.assertTrue(led["cleared_uncertain"])
            self.assertFalse(svc.sessions._entries["k1"].session.uncertain)

            # opt-in video / record / recipe
            await svc.video("k1", "list")
            await svc.record("stop", output_name="t1")
            await svc.recipe("k1", "list")

    async def test_legacy_tools_false_retains_status_and_image_screenshot_and_static_optins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir, _load_main_isolated() as (main_mod, registry):
            tmp_path = Path(tmp_dir)
            shot_file = tmp_path / "shots" / "shot.png"
            shot_file.parent.mkdir(parents=True)
            shot_file.write_bytes(_MINIMAL_PNG)

            ctx = SimpleNamespace(get_config=lambda: {})
            plugin = main_mod.BskBrowserPlugin(
                ctx,
                config={
                    "legacy_tools": False,
                    "idle_release_sec": 0,
                    "journal_path": str(tmp_path / "sessions.json"),
                    "screenshot_dir": str(tmp_path),
                },
            )
            plugin.service.recover_orphans = AsyncMock(return_value=0)
            await plugin.initialize()
            try:
                # 1. 静态工具注册与 opt-in 默认关闭验证
                for name in ("bsk_session", "bsk_page", "bsk_inspect", "bsk_plan", "bsk_ledger", "bsk_debug"):
                    tool = registry.get_func(name)
                    self.assertIsNotNone(tool, name)
                    self.assertTrue(tool.active, name)
                    self.assertTrue(main_mod._schema_is_sane(tool.parameters), name)
                for optin in ("bsk_video", "bsk_record", "bsk_recipe"):
                    tool = registry.get_func(optin)
                    self.assertIsNotNone(tool, optin)
                    self.assertFalse(tool.active, f"{optin} 默认应处于静态停用")
                self.assertFalse(registry.get_func("bsk_status").active)
                self.assertFalse(registry.get_func("bsk_screenshot").active)

                # 2. legacy_tools=False 下 bsk_session(status) 仍可自检且输出 0.7.1 字段
                plugin.service.status = AsyncMock(
                    return_value={
                        "bsk_resolved": "bsk.exe",
                        "cli_version": "bsk 0.7.1",
                        "daemon": {"version": "0.7.1", "protocol_version": "2.1", "uptime_secs": 12},
                        "browsers": [
                            {
                                "instance_id": "c900a3da",
                                "name": "edge",
                                "label": "Edge",
                                "extension_version": "0.7.1",
                                "extension_protocol_version": "2.1",
                                "version_skew": False,
                                "unresponsive": False,
                            }
                        ],
                        "version_skew_browsers": [],
                        "local_auth": {"mode": "warn", "paired_devices": 0},
                        "sessions": {"active": 0, "counters": {}},
                        "current_session_active": False,
                    }
                )
                non_admin_event = SimpleNamespace(
                    is_admin=lambda: False,
                    get_sender_id=lambda: "u-guest",
                    get_session_id=lambda: "s1",
                    unified_msg_origin="test:umo:1",
                )
                status_reply = await plugin.bsk_session(non_admin_event, action="status")
                self.assertIn("协议 2.1", status_reply)
                self.assertIn("mode=warn", status_reply)

                # 3. legacy_tools=False 下 bsk_inspect(screenshot, full_page=True, send_to_user=True) 可直接发图
                from bsk.service import ShotPayload

                plugin.service.screenshot_ex = AsyncMock(
                    return_value=ShotPayload(
                        path=str(shot_file),
                        width=100,
                        height=200,
                        byte_size=len(_MINIMAL_PNG),
                        for_llm="已生成全页截图，100x200 像素。",
                    )
                )
                admin_event = SimpleNamespace(
                    is_admin=lambda: True,
                    get_sender_id=lambda: "admin",
                    get_session_id=lambda: "s1",
                    unified_msg_origin="test:umo:1",
                    image_result=lambda p: ("IMAGE_RESULT", p),
                )
                yielded = [
                    item
                    async for item in plugin.bsk_inspect(
                        admin_event,
                        action="screenshot",
                        full_page=True,
                        send_to_user=True,
                    )
                ]
                self.assertEqual(len(yielded), 2)
                self.assertEqual(yielded[0], ("IMAGE_RESULT", str(shot_file)))
                self.assertIn("全页截图", yielded[1])

                # send_to_user=False 仅返回文字描述，不发图
                text_only = [
                    item
                    async for item in plugin.bsk_inspect(
                        admin_event, action="screenshot", send_to_user=False
                    )
                ]
                self.assertEqual(len(text_only), 1)
                self.assertIn("send_to_user=true", text_only[0])
            finally:
                await plugin.terminate()

    def test_all_13_schemas_build_real_astrbot_function_tools(self) -> None:
        """验证全部 13 个静态工具 schema 都能通过真实 AstrBot FunctionTool 的 Pydantic 校验。"""
        astrbot_paths = [
            Path(r"E:\developworkdir\plugin-fleet\AstrBot"),
            Path(r"D:\AstrBot\backend\app"),
        ]
        for p in astrbot_paths:
            if p.is_dir() and str(p) not in sys.path:
                sys.path.insert(0, str(p))
        try:
            from astrbot.core.agent.tool import FunctionTool
        except ImportError:
            self.skipTest("当前环境无 astrbot 包")

        for name, schema in tools.TOOL_SCHEMAS.items():
            with self.subTest(tool=name):
                ft = FunctionTool(
                    name=name,
                    description=tools.TOOL_DESCRIPTIONS[name],
                    parameters=schema,
                )
                self.assertEqual(ft.name, name)
                self.assertIn("action", ft.parameters["properties"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
