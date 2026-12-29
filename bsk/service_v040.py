"""bsk 0.7.1 扩展编排层（``BskService`` 的模块化 Mixin）。

把 v0.4.0 新增的高效编排原语与 0.7.1 协议能力抽成独立低耦合模块，
避免 ``bsk/service.py`` 无限膨胀：

- 会话高效入口：``open_url`` / ``sync_page`` / ``browsers_info`` / ``browser_enhance``
- 原子批处理：``run_plan`` / ``run_step``
- 无 JS 结构化读取：``read_dom`` / ``extract_data`` / ``view_observation``
- 弹窗与挂起操作恢复：``dialog`` / ``operation``
- Intent WAL 核销：``ledger``
- 元素等待与延时：``wait_for_element`` / ``wait_ms``
- 选配静态能力：``video`` / ``record`` / ``recipe``
- 守护进程托管与版本查询：``cli_version`` / ``ensure_daemon``

本模块零 astrbot 依赖、零内置 logging 依赖，所有路径操作严格通过 ``bsk/sandbox.py``。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from .cooperation import extract_sync_observation
from .daemon import parse_semver
from .errors import BskError
from .pages import parse_observation
from .sandbox import (
    cleanup_downloads,
    prepare_diagnostics_path,
    prepare_download_path,
    prepare_observation_path,
    prepare_recipe_staging_path,
    prepare_trace_dir,
    prepare_video_path,
    resolve_observation_file,
    resolve_recipe_file,
    verify_download_size,
)

__all__ = ["_V040ServiceMixin"]

TIMEOUT_PLAN = 120.0
TIMEOUT_VIDEO = 60.0
TIMEOUT_RECORD = 120.0
TIMEOUT_RECIPE = 120.0
TIMEOUT_ENHANCE = 120.0
TIMEOUT_DIAGNOSTICS = 30.0
_CSV_PREVIEW_MAX_LINES = 20
_CSV_PREVIEW_MAX_CHARS = 2000


def _unlink_quietly(path: Path) -> None:
    """删除临时暂存文件（忽略不存在或权限错误，供 asyncio.to_thread 调用）。"""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _json_compact(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _read_csv_preview(path: Path) -> str:
    """读取导出 CSV 的前若干行用于展示预览（同步辅助，由 ``asyncio.to_thread`` 调度）。"""
    if not path.is_file():
        return ""
    try:
        lines: list[str] = []
        total_chars = 0
        with path.open("r", encoding="utf-8", errors="replace") as fp:
            for idx, line in enumerate(fp):
                if idx >= _CSV_PREVIEW_MAX_LINES:
                    break
                text = line.rstrip("\r\n")
                if total_chars + len(text) > _CSV_PREVIEW_MAX_CHARS:
                    remain = max(0, _CSV_PREVIEW_MAX_CHARS - total_chars)
                    if remain > 0:
                        lines.append(text[:remain] + "…")
                    break
                lines.append(text)
                total_chars += len(text) + 1
        return "\n".join(lines)
    except OSError:
        return ""


def _post_container(data: dict[str, Any]) -> dict[str, Any]:
    """从 plan/step 返回中优先取 ``post`` 容器，向下兼容 ``sync`` 容器。"""
    if isinstance(data.get("post"), dict):
        return data["post"]
    if isinstance(data.get("sync"), dict):
        return data["sync"]
    return {}


def _extract_structured_effect_state(data: dict[str, Any]) -> str:
    """从 plan/step 结构化失败 JSON 里提取规范化的 ``effect_state``。"""
    candidates: list[Any] = [data.get("effect_state")]
    stopped = data.get("stopped")
    if isinstance(stopped, dict):
        candidates.append(stopped.get("effect_state"))
        err = stopped.get("error")
        if isinstance(err, dict):
            candidates.append(err.get("effect_state"))
            if isinstance(err.get("data"), dict):
                candidates.append(err["data"].get("effect_state"))
    err = data.get("error")
    if isinstance(err, dict):
        candidates.append(err.get("effect_state"))
        if isinstance(err.get("data"), dict):
            candidates.append(err["data"].get("effect_state"))
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return item.strip().lower()
    return ""


def _extract_structured_hint(data: dict[str, Any]) -> str:
    """从 plan/step 结构化失败 JSON 里提取上游 ``hint``（PR #944）。"""
    candidates: list[Any] = [data.get("hint")]
    stopped = data.get("stopped")
    if isinstance(stopped, dict):
        candidates.append(stopped.get("hint"))
        err = stopped.get("error")
        if isinstance(err, dict):
            candidates.append(err.get("hint"))
    err = data.get("error")
    if isinstance(err, dict):
        candidates.append(err.get("hint"))
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return item.strip()
    return ""


class _V040ServiceMixin:
    """``BskService`` 的 v0.4.0 / bsk 0.7.1 扩展方法集合。"""

    # ------------------------------------------------------------------
    # 版本查询与可选前台 Daemon 托管
    # ------------------------------------------------------------------

    async def cli_version(self) -> str:
        """读取并缓存本机 ``bsk --version`` 输出（失败返回空串，绝不抛异常）。"""
        cached = getattr(self, "_cached_cli_version", None)
        if isinstance(cached, str) and cached:
            return cached
        try:
            res = await self.runner.run(["--version"], timeout=5.0, expect_json=False)
            if res.ok and res.stdout:
                version_text = res.stdout.splitlines()[0].strip()
                self._cached_cli_version = version_text
                return version_text
        except Exception:  # noqa: BLE001
            pass
        return ""

    async def ensure_daemon(self) -> bool:
        """当 ``manage_daemon=True`` 时启动或确认前台托管 daemon。"""
        if not getattr(self.settings, "manage_daemon", False):
            return False
        supervisor = getattr(self, "daemon", None)
        if supervisor is None:
            return False
        return await supervisor.ensure_started()

    async def supports_diagnostics_export(self) -> bool:
        """按进程缓存探测当前 ``bsk`` 是否支持 ``bsk diagnostics export``（PR #837 / >= 0.7.2）。"""
        cached = getattr(self, "_cached_supports_diagnostics", None)
        if isinstance(cached, bool):
            return cached
        try:
            res = await self.runner.run(["diagnostics", "--help"], timeout=5.0, expect_json=False)
            supported = bool(res.ok and "export" in (res.stdout or "").lower())
        except Exception:  # noqa: BLE001
            supported = False
        self._cached_supports_diagnostics = supported
        return supported

    async def export_diagnostics(self, *, filename: str = "") -> dict[str, Any]:
        """导出自动脱敏的 bsk 诊断包到插件安全目录 ``<data_dir>/diagnostics/``。

        旧版 ``bsk 0.7.1`` 尚未合入 ``diagnostics export`` 时，给出清晰的升级引导。
        """
        if not await self.supports_diagnostics_export():
            cli_ver = await self.cli_version()
            ver_label = cli_ver or "当前版本"
            raise BskError(
                f"bsk diagnostics export 不受支持（{ver_label}）",
                friendly=(
                    f"当前本机 bsk（{ver_label}）尚不支持 `bsk diagnostics export` 脱敏诊断包导出"
                    "（该能力需要 bsk >= 0.7.2）。请在终端执行 `bsk update --yes` 升级后重试，"
                    '或先用 bsk_session(action="status") 查看当前环境体检。'
                ),
                code="unsupported_feature",
                reason="unsupported_feature",
            )
        data_dir = getattr(self.settings, "data_dir", "") or ""
        out_path = prepare_diagnostics_path(filename, data_dir=data_dir, logger=self._logger)
        result = await self.runner.run_or_raise(
            ["diagnostics", "export", "--output", str(out_path), "--json"],
            timeout=self._timeout(TIMEOUT_DIAGNOSTICS),
        )
        return {
            "supported": True,
            "path": str(out_path),
            "data": result.data,
        }

    async def supports_record_capture_network(self) -> bool:
        """按进程缓存探测当前 ``bsk`` 是否支持 ``bsk record start --capture-network``（PR #728）。"""
        cached = getattr(self, "_cached_supports_record_capture_network", None)
        if isinstance(cached, bool):
            return cached
        try:
            res = await self.runner.run(["record", "start", "--help"], timeout=5.0, expect_json=False)
            supported = bool(res.ok and "--capture-network" in (res.stdout or ""))
        except Exception:  # noqa: BLE001
            supported = False
        self._cached_supports_record_capture_network = supported
        return supported

    async def wait_cooperation(
        self,
        key: str,
        *,
        tab_id: int | None = None,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """等待用户交还标签页控制权（``bsk cooperate wait``）。"""
        session_key = self._resolve(key)
        data = await self.sessions.wait_cooperation(
            session_key,
            tab_id=tab_id,
            timeout_ms=timeout_ms,
        )
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        return {
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(data),
            "observation": observation,
            "raw": data,
        }

    async def browsers_info(self) -> list[dict[str, Any]]:
        """返回已连接浏览器的完整诊断信息列表。"""
        instances = await self.list_browsers()
        return [
            {
                "instance_id": b.instance_id,
                "browser_name": b.browser_name,
                "browser_version": b.browser_version,
                "extension_version": b.extension_version,
                "extension_protocol_version": b.extension_protocol_version,
                "engine": b.engine,
                "label": b.label,
                "session_count": b.session_count,
                "unresponsive": b.unresponsive,
                "version_skew": b.version_skew,
            }
            for b in instances
        ]

    # ------------------------------------------------------------------
    # bsk_session(open / sync)：高效建会/导航/增量同步
    # ------------------------------------------------------------------

    async def open_url(
        self,
        key: str,
        url: str,
        *,
        browser: str = "",
        incognito: bool = False,
        width: int | None = None,
        height: int | None = None,
        focus: bool = False,
        agent_name: str = "",
        project: str = "",
        controller_color: str = "",
        wait_until: str = "load",
        wait_for: str = "",
        wait_not: str = "",
        timeout_ms: int | None = None,
        max_tokens: int | None = None,
        compact: bool = True,
        find: list[str] | None = None,
        start_line: int | None = None,
        line_count: int | None = None,
        save_full: str = "",
    ) -> dict[str, Any]:
        """一键复用或新建会话、打开网址并返回稳定后的页面状态（单次子进程优化版 ``bsk open``）。

        性能设计（v0.7.0，降低 60%–80% 子进程开销）：
        - 已有存活会话时直接单条 ``bsk open --session <sid>``；
        - 冷启动且未要求仅 ``session start`` 支持的自定义徽章参数时，优先走
          ``sessions.open_with_session`` 单条 ``bsk open <url> --compact --json``
          一步完成建会 + 导航 + 稳定观察 + 协作凭证缓存；
        - 若指定了控制者身份徽章（``agent_name`` / ``controller_name``）或旧版 bsk
          未从 ``open`` 返回 ``session_id``，自动平滑回退到 ``acquire() + open --session``。
        """
        target_key = self._resolve_existing_key(key) if key else ""
        if not target_key:
            target_key = self._start_key("")

        open_flags: list[str] = ["--compact" if compact else "--full"]
        if wait_until and wait_until != "load":
            open_flags += ["--wait-until", str(wait_until)]
        if wait_for:
            open_flags += ["--wait-for", str(wait_for)]
        if wait_not:
            open_flags += ["--wait-not", str(wait_not)]
        if timeout_ms is not None:
            open_flags += ["--timeout-ms", str(int(timeout_ms))]
        if max_tokens is not None:
            open_flags += ["--max-tokens", str(int(max_tokens))]

        open_timeout = self._timeout(45.0)
        if timeout_ms is not None:
            open_timeout = max(open_timeout, self._wait_timeout(int(timeout_ms)))

        badge_args_fn = getattr(self, "_build_controller_start_args", None)
        badge_args = (
            badge_args_fn(
                agent_name=agent_name,
                project=project,
                controller_color=controller_color,
            )
            if callable(badge_args_fn)
            else []
        )
        has_live = callable(getattr(self.sessions, "has_live_session", None)) and bool(
            self.sessions.has_live_session(target_key)
        )
        open_with_session_fn = getattr(self.sessions, "open_with_session", None)
        cached_ver = parse_semver(getattr(self, "_cached_cli_version", None))
        cold_version_ok = cached_ver is None or cached_ver >= (0, 7, 0)
        allow_cold = cold_version_ok and not badge_args

        session = None
        data: dict[str, Any] = {}

        # 快速单子进程路径：已有会话，或冷启动且版本 >= 0.7.0 且无需 session start 专属徽章参数。
        if callable(open_with_session_fn) and (has_live or allow_cold):
            cold_flags: list[str] = []
            if width is not None and height is not None:
                cold_flags += ["--width", str(int(width)), "--height", str(int(height))]
            if incognito:
                cold_flags.append("--incognito")
            try:
                session, fast_result = await open_with_session_fn(
                    target_key,
                    url,
                    open_args=open_flags,
                    cold_args=cold_flags,
                    browser=browser,
                    focus=focus,
                    allow_cold_start=allow_cold,
                    timeout=open_timeout,
                )
            except BskError:
                # 若冷启动在建窗后导航失败并纳管了局部会话，立刻登记 _owned 避免对 list_sessions 隐身；
                # 若原热会话遇 BskSessionGone 已清空 session_id 且冷重建失败，同步清掉失效 _owned 条目。
                entries_map = getattr(self.sessions, "_entries", None)
                if isinstance(entries_map, dict):
                    adopted = entries_map.get(target_key)
                    adopted_sid = (
                        getattr(getattr(adopted, "session", None), "session_id", "")
                        if adopted is not None and not getattr(adopted, "closed", False)
                        else ""
                    )
                    if adopted_sid:
                        self._owned()[target_key] = adopted_sid
                        self._current_key_slot()[0] = target_key
                    elif adopted is not None:
                        self._owned().pop(target_key, None)
                        if self._current_key_slot()[0] == target_key:
                            self._current_key_slot()[0] = None
                raise
            if session is not None and fast_result is not None:
                data = fast_result.data if isinstance(fast_result.data, dict) else {}
                self._owned()[target_key] = session.session_id
                self._current_key_slot()[0] = target_key

        if session is None:
            start_args: list[str] = []
            if focus:
                start_args.append("--focus")
            if width is not None and height is not None:
                start_args += ["--width", str(int(width)), "--height", str(int(height))]
            if browser:
                start_args += ["--browser", browser]
            if incognito:
                start_args.append("--incognito")
            start_args += badge_args

            session = await self.sessions.acquire(target_key, start_args=start_args)
            self._owned()[target_key] = session.session_id
            self._current_key_slot()[0] = target_key

            result = await self.sessions.execute(
                target_key,
                lambda sid: ["open", url, *open_flags, "--session", sid, "--json"],
                timeout=open_timeout,
                allow_uncertain=False,
            )
            data = result.data if isinstance(result.data, dict) else {}

        # 若同时请求了 sync 专属的 --find / --start-line / --save-full，无缝接一次 sync。
        if find or start_line is not None or save_full:
            synced = await self.sync_page(
                target_key,
                compact=compact,
                find=find,
                start_line=start_line,
                line_count=line_count,
                save_full=save_full,
                max_tokens=max_tokens,
            )
            synced["url"] = synced.get("url") or str(data.get("final_url") or data.get("url") or url)
            synced["session_id"] = session.session_id
            return synced

        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        final_url = (
            str(data.get("final_url") or data.get("url") or "")
            or (observation.url if observation else "")
            or url
        )
        return {
            "session": self._session_field(target_key),
            "session_id": session.session_id,
            "url": final_url,
            "observation": observation,
            "unchanged": bool(data.get("unchanged") or str(data.get("kind") or "").lower() == "unchanged"),
            "saved_path": str(data.get("saved_path") or data.get("saved_full_path") or ""),
            "raw": data,
        }

    async def sync_page(
        self,
        key: str,
        *,
        tab_id: int | None = None,
        compact: bool = True,
        find: list[str] | None = None,
        start_line: int | None = None,
        line_count: int | None = None,
        save_full: str = "",
        wait_for: str = "",
        wait_not: str = "",
        timeout_ms: int | None = None,
        max_tokens: int | None = None,
        policy: str = "",
        match_text: list[str] | None = None,
        context_lines: int | None = None,
    ) -> dict[str, Any]:
        """执行 ``bsk sync``（支持紧凑 diff、关键词过滤、行窗口与安全落盘）。"""
        session_key = self._resolve(key)
        args: list[str] = ["sync", "--compact" if compact else "--full"]
        if policy:
            args += ["--policy", str(policy)]
        if wait_for:
            args += ["--wait-for", str(wait_for)]
        if wait_not:
            args += ["--wait-not", str(wait_not)]
        if timeout_ms is not None:
            args += ["--timeout-ms", str(int(timeout_ms))]
        if max_tokens is not None:
            args += ["--max-tokens", str(int(max_tokens))]
        if start_line is not None:
            args += ["--start-line", str(int(start_line))]
        if line_count is not None:
            args += ["--line-count", str(int(line_count))]
        for kw in find or []:
            if str(kw).strip():
                args += ["--find", str(kw)]
        for mt in match_text or []:
            if str(mt).strip():
                args += ["--match-text", str(mt)]
        if context_lines is not None:
            args += ["--context-lines", str(int(context_lines))]

        saved_path = ""
        if save_full:
            data_dir = getattr(self.settings, "data_dir", "") or ""
            jailed = prepare_observation_path(
                save_full,
                session_key=session_key,
                data_dir=data_dir,
                logger=self._logger,
            )
            saved_path = str(jailed)
            args += ["--save-full", saved_path]

        sync_timeout = self._timeout(15.0)
        if timeout_ms is not None:
            sync_timeout = max(sync_timeout, self._wait_timeout(int(timeout_ms)))

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=sync_timeout,
            allow_uncertain=True,
        )
        data = result.data if isinstance(result.data, dict) else {}
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        unchanged = bool(
            data.get("unchanged")
            or str(data.get("kind") or "").lower() == "unchanged"
        )
        return {
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(data),
            "url": str(data.get("url") or (observation.url if observation else "")),
            "observation": observation,
            "unchanged": unchanged,
            "saved_path": saved_path or str(data.get("saved_path") or data.get("saved_full_path") or ""),
            "raw": data,
        }

    # ------------------------------------------------------------------
    # bsk_plan：多步原子批处理（plan / step）
    # ------------------------------------------------------------------

    async def run_plan(
        self,
        key: str,
        *,
        steps: list[dict[str, Any]],
        tab_id: int | None = None,
        until_visible: str = "",
        wait_timeout_ms: int | None = None,
        max_tokens: int | None = None,
        compact: bool = True,
        save_full: str = "",
        expect: list[dict[str, Any]] | str | None = None,
        match_text: list[str] | None = None,
        context_lines: int | None = None,
    ) -> dict[str, Any]:
        """执行多步原子计划（``bsk plan --steps ...``），遇错即停并返回同步后状态。"""
        if expect:
            raise BskError(
                "bsk plan 不支持顶层 --expect",
                friendly=(
                    "bsk_plan(action=\"run\") 不支持顶层 expect（bsk CLI 会拒绝计划级 --expect）："
                    "请把 expect 条件放进 steps 数组中需要保护的具体步骤对象内，"
                    "或改用 bsk_plan(action=\"step\") 执行单步断言。"
                ),
                code="invalid_params",
            )
        session_key = self._resolve(key)
        args: list[str] = [
            "plan",
            "--steps",
            _json_compact(steps),
            "--compact" if compact else "--full",
        ]
        if until_visible:
            args += ["--until-visible", str(until_visible)]
        if wait_timeout_ms is not None:
            args += ["--wait-timeout-ms", str(int(wait_timeout_ms))]
        if max_tokens is not None:
            args += ["--max-tokens", str(int(max_tokens))]
        for mt in match_text or []:
            if str(mt).strip():
                args += ["--match-text", str(mt)]
        if context_lines is not None:
            args += ["--context-lines", str(int(context_lines))]

        saved_path = ""
        if save_full:
            data_dir = getattr(self.settings, "data_dir", "") or ""
            jailed = prepare_observation_path(
                save_full,
                session_key=session_key,
                data_dir=data_dir,
                logger=self._logger,
            )
            saved_path = str(jailed)
            args += ["--save-full", saved_path]

        plan_steps_ms = 0
        for st in steps:
            if isinstance(st, dict) and st.get("timeout_ms") is not None:
                try:
                    plan_steps_ms += max(0, int(st["timeout_ms"]))
                except (TypeError, ValueError):
                    pass
        plan_wait_ms = 0
        if wait_timeout_ms is not None:
            try:
                plan_wait_ms = max(0, int(wait_timeout_ms))
            except (TypeError, ValueError):
                plan_wait_ms = 0
        plan_timeout = self._timeout(
            max(TIMEOUT_PLAN, (plan_steps_ms + plan_wait_ms) / 1000.0 + 10.0)
        )

        try:
            result = await self.sessions.execute(
                session_key,
                lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
                timeout=plan_timeout,
                allow_uncertain=False,
            )
        except BskError as exc:
            raw_fail = exc.data if isinstance(exc.data, dict) else None
            if raw_fail is not None and (
                isinstance(raw_fail.get("stopped"), dict)
                or "not_run" in raw_fail
                or raw_fail.get("phase") == "action"
            ):
                effect_state = _extract_structured_effect_state(raw_fail)
                if effect_state == "unknown":
                    mark_fn = getattr(self.sessions, "mark_uncertain", None)
                    if callable(mark_fn):
                        mark_fn(session_key, f"bsk plan 中断且副作用未知：{exc.message}")
                post = _post_container(raw_fail)
                obs_raw = extract_sync_observation(raw_fail)
                observation = parse_observation(obs_raw) if obs_raw is not None else None
                return {
                    "ok": False,
                    "partial_failure": True,
                    "session": self._session_field(session_key),
                    "tab_id": self._payload_tab_id(post) or self._payload_tab_id(raw_fail),
                    "url": str(
                        post.get("url")
                        or raw_fail.get("url")
                        or (observation.url if observation else "")
                    ),
                    "steps_count": len(steps),
                    "completed": raw_fail.get("completed", 0),
                    "total": raw_fail.get("total", len(steps)),
                    "stopped": raw_fail.get("stopped"),
                    "not_run": raw_fail.get("not_run") or [],
                    "effect_state": effect_state,
                    "uncertain": effect_state == "unknown",
                    "error_friendly": exc.friendly,
                    "hint": _extract_structured_hint(raw_fail),
                    "observation": observation,
                    "unchanged": bool(
                        post.get("unchanged")
                        or raw_fail.get("unchanged")
                        or str(post.get("kind") or "").lower() == "unchanged"
                    ),
                    "saved_path": saved_path
                    or str(
                        post.get("saved_path")
                        or post.get("saved_full_path")
                        or raw_fail.get("saved_path")
                        or ""
                    ),
                    "raw": raw_fail,
                }
            raise

        data = result.data if isinstance(result.data, dict) else {}
        post = _post_container(data)
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        return {
            "ok": True,
            "partial_failure": False,
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(post) or self._payload_tab_id(data),
            "url": str(
                post.get("url")
                or data.get("url")
                or (observation.url if observation else "")
            ),
            "steps_count": len(steps),
            "completed": data.get("completed", len(steps)),
            "total": data.get("total", len(steps)),
            "observation": observation,
            "unchanged": bool(
                post.get("unchanged")
                or data.get("unchanged")
                or str(post.get("kind") or "").lower() == "unchanged"
            ),
            "saved_path": saved_path
            or str(
                post.get("saved_path")
                or post.get("saved_full_path")
                or data.get("saved_path")
                or ""
            ),
            "raw": data,
        }

    async def run_step(
        self,
        key: str,
        *,
        step_action: str,
        params: dict[str, Any],
        tab_id: int | None = None,
        until_visible: str = "",
        wait_timeout_ms: int | None = None,
        max_tokens: int | None = None,
        compact: bool = True,
        save_full: str = "",
        expect: list[dict[str, Any]] | str | None = None,
        policy: str = "",
    ) -> dict[str, Any]:
        """执行单步动作并自动等待就绪与同步（``bsk step``）。"""
        session_key = self._resolve(key)
        args: list[str] = [
            "step",
            "--action",
            str(step_action),
            "--params",
            _json_compact(params),
            "--compact" if compact else "--full",
        ]
        if policy:
            args += ["--policy", str(policy)]
        if until_visible:
            args += ["--until-visible", str(until_visible)]
        if wait_timeout_ms is not None:
            args += ["--wait-timeout-ms", str(int(wait_timeout_ms))]
        if max_tokens is not None:
            args += ["--max-tokens", str(int(max_tokens))]
        if expect:
            args += ["--expect", _json_compact(expect)]

        saved_path = ""
        if save_full:
            data_dir = getattr(self.settings, "data_dir", "") or ""
            jailed = prepare_observation_path(
                save_full,
                session_key=session_key,
                data_dir=data_dir,
                logger=self._logger,
            )
            saved_path = str(jailed)
            args += ["--save-full", saved_path]

        action_ms = 0
        if isinstance(params, dict) and params.get("timeout_ms") is not None:
            try:
                action_ms = max(0, int(params["timeout_ms"]))
            except (TypeError, ValueError):
                action_ms = 0
        wait_ms = 0
        if wait_timeout_ms is not None:
            try:
                wait_ms = max(0, int(wait_timeout_ms))
            except (TypeError, ValueError):
                wait_ms = 0
        step_timeout = self._timeout(
            max(45.0, (action_ms + wait_ms) / 1000.0 + 10.0)
        )

        try:
            result = await self.sessions.execute(
                session_key,
                lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
                timeout=step_timeout,
                allow_uncertain=False,
            )
        except BskError as exc:
            raw_fail = exc.data if isinstance(exc.data, dict) else None
            if raw_fail is not None and (
                isinstance(raw_fail.get("stopped"), dict)
                or raw_fail.get("phase") == "action"
                or isinstance(raw_fail.get("post"), dict)
            ):
                effect_state = _extract_structured_effect_state(raw_fail)
                if effect_state == "unknown":
                    mark_fn = getattr(self.sessions, "mark_uncertain", None)
                    if callable(mark_fn):
                        mark_fn(session_key, f"bsk step 失败且副作用未知：{exc.message}")
                post = _post_container(raw_fail)
                obs_raw = extract_sync_observation(raw_fail)
                observation = parse_observation(obs_raw) if obs_raw is not None else None
                return {
                    "ok": False,
                    "partial_failure": True,
                    "session": self._session_field(session_key),
                    "tab_id": self._payload_tab_id(post) or self._payload_tab_id(raw_fail),
                    "url": str(
                        post.get("url")
                        or raw_fail.get("url")
                        or (observation.url if observation else "")
                    ),
                    "step_action": step_action,
                    "stopped": raw_fail.get("stopped") or {
                        "action": step_action,
                        "phase": raw_fail.get("phase") or "action",
                        "effect_state": effect_state,
                        "error": raw_fail.get("error"),
                    },
                    "effect_state": effect_state,
                    "uncertain": effect_state == "unknown",
                    "error_friendly": exc.friendly,
                    "hint": _extract_structured_hint(raw_fail),
                    "observation": observation,
                    "unchanged": bool(
                        post.get("unchanged")
                        or raw_fail.get("unchanged")
                        or str(post.get("kind") or "").lower() == "unchanged"
                    ),
                    "saved_path": saved_path
                    or str(
                        post.get("saved_path")
                        or post.get("saved_full_path")
                        or raw_fail.get("saved_path")
                        or ""
                    ),
                    "raw": raw_fail,
                }
            raise

        data = result.data if isinstance(result.data, dict) else {}
        post = _post_container(data)
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        return {
            "ok": True,
            "partial_failure": False,
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(post) or self._payload_tab_id(data),
            "url": str(
                post.get("url")
                or data.get("url")
                or (observation.url if observation else "")
            ),
            "step_action": step_action,
            "observation": observation,
            "unchanged": bool(
                post.get("unchanged")
                or data.get("unchanged")
                or str(post.get("kind") or "").lower() == "unchanged"
            ),
            "saved_path": saved_path
            or str(
                post.get("saved_path")
                or post.get("saved_full_path")
                or data.get("saved_path")
                or ""
            ),
            "raw": data,
        }

    # ------------------------------------------------------------------
    # bsk_inspect(read / extract / view)：无 JS 结构化读取与离线查阅
    # ------------------------------------------------------------------

    async def read_dom(
        self,
        key: str,
        *,
        selector: str = "",
        ref: str = "",
        fields: list[dict[str, Any]] | str | None = None,
        max_nodes: int | None = None,
        max_bytes: int | None = None,
        timeout_ms: int | None = None,
        full: bool = False,
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """无 JS 安全读取当前 DOM 字段（``bsk read``）。"""
        session_key = self._resolve(key)
        args: list[str] = ["read"]
        if ref:
            args += ["--ref", str(ref)]
        elif selector:
            args += ["--selector", str(selector)]
        if fields:
            args += ["--fields-json", _json_compact(fields)]
        if max_nodes is not None:
            args += ["--max-nodes", str(int(max_nodes))]
        if max_bytes is not None:
            args += ["--max-bytes", str(int(max_bytes))]
        if timeout_ms is not None:
            args += ["--timeout-ms", str(int(timeout_ms))]
        if full:
            args.append("--full")

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._timeout(15.0),
            allow_uncertain=True,
        )
        return {
            "session": self._session_field(session_key),
            "data": result.data,
        }

    async def extract_data(
        self,
        key: str,
        extract_action: str,
        *,
        selector: str = "",
        target: str = "",
        ref: str = "",
        item_selector: str = "",
        fields: dict[str, Any] | list[dict[str, Any]] | str | None = None,
        max_rows: int | None = None,
        max_columns: int | None = None,
        max_bytes: int | None = None,
        timeout_ms: int | None = None,
        output_format: str = "",
        csv_safe: bool = False,
        overwrite: bool = False,
        filename: str = "",
        full: bool = False,
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """无 JS 结构化抽取表格或列表（``bsk extract discover|table|list``）。"""
        session_key = self._resolve(key)
        args: list[str] = ["extract", str(extract_action)]
        if target:
            args += ["--target", str(target)]
        if ref:
            args += ["--ref", str(ref)]
        if selector:
            args += ["--selector", str(selector)]
        if item_selector:
            args += ["--item-selector", str(item_selector)]
        if fields:
            payload = {"fields": fields} if isinstance(fields, list) else fields
            args += ["--fields-json", _json_compact(payload)]
        if max_rows is not None:
            args += ["--max-rows", str(int(max_rows))]
        if max_columns is not None:
            args += ["--max-columns", str(int(max_columns))]
        if max_bytes is not None:
            args += ["--max-bytes", str(int(max_bytes))]
        if timeout_ms is not None:
            args += ["--timeout-ms", str(int(timeout_ms))]
        if output_format:
            args += ["--format", str(output_format)]

        csv_out_path: Path | None = None
        data_dir = getattr(self.settings, "data_dir", "") or ""
        if str(output_format).strip().lower() == "csv":
            raw_csv_name = (
                filename.strip()
                if filename and filename.strip()
                else f"extract-{extract_action}-{int(time.time() * 1000)}.csv"
            )
            if not raw_csv_name.lower().endswith(".csv"):
                raw_csv_name = f"{raw_csv_name}.csv"
            csv_out_path = prepare_download_path(
                raw_csv_name,
                session_key=session_key,
                data_dir=data_dir,
                logger=self._logger,
            )
            args += ["--out", str(csv_out_path)]
            if csv_safe:
                args.append("--csv-safe")
            if overwrite:
                args.append("--overwrite")
        else:
            if csv_safe:
                args.append("--csv-safe")
            if overwrite:
                args.append("--overwrite")

        if full:
            args.append("--full")

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._timeout(20.0),
            allow_uncertain=True,
        )
        out: dict[str, Any] = {
            "session": self._session_field(session_key),
            "extract_action": extract_action,
            "data": result.data,
        }
        if csv_out_path is not None:
            preview = await asyncio.to_thread(_read_csv_preview, csv_out_path)
            try:
                await asyncio.to_thread(cleanup_downloads, data_dir, logger=self._logger)
            except Exception:  # noqa: BLE001
                pass
            out["output_format"] = "csv"
            out["path"] = str(csv_out_path)
            out["preview"] = preview
        return out

    async def view_observation(
        self,
        file_ref: str,
        *,
        start_line: int = 1,
        line_count: int = 120,
        find: str = "",
    ) -> dict[str, Any]:
        """离线按行窗或关键词查阅已保存的观察文件（``bsk view``，不接触浏览器）。"""
        data_dir = getattr(self.settings, "data_dir", "") or ""
        resolved = resolve_observation_file(
            file_ref, data_dir=data_dir, logger=self._logger
        )
        args: list[str] = [
            "view",
            str(resolved),
            "--start-line",
            str(max(1, int(start_line))),
            "--line-count",
            str(max(1, int(line_count))),
            "--json",
        ]
        if find:
            args += ["--find", str(find)]
        result = await self.runner.run_or_raise(
            args, timeout=self._timeout(5.0)
        )
        return {
            "file": str(resolved),
            "data": result.data if result.data is not None else result.stdout,
        }

    # ------------------------------------------------------------------
    # bsk_assist(dialog_* / operation_*)：原生弹窗与挂起操作恢复
    # ------------------------------------------------------------------

    async def dialog(
        self,
        key: str,
        dialog_action: str,
        *,
        dialog_id: str = "",
        text: str | None = None,
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """查看或处理原生 JS 弹窗（``bsk dialog status|accept|dismiss``）。"""
        session_key = self._resolve(key)
        args: list[str] = ["dialog", str(dialog_action)]
        if dialog_action in ("accept", "dismiss"):
            if not dialog_id:
                raise BskError(
                    f"dialog {dialog_action} 缺少 dialog_id",
                    friendly=f'执行 dialog_{dialog_action} 必须提供 dialog_id（先用 dialog_status 查看）。',
                    code="invalid_params",
                )
            args.append(str(dialog_id))
        if dialog_action == "accept" and text is not None:
            args += ["--text", str(text)]

        def _build(sid: str) -> list[str]:
            cmd = list(args)
            if dialog_action == "status" and tab_id is not None:
                cmd += ["--tab-id", str(int(tab_id))]
            return [*cmd, "--session", sid, "--json"]

        result = await self.sessions.execute(
            session_key,
            _build,
            timeout=self._timeout(15.0),
            allow_uncertain=True,
        )
        return {
            "session": self._session_field(session_key),
            "dialog_action": dialog_action,
            "data": result.data,
        }

    async def operation(
        self,
        key: str,
        op_action: str,
        *,
        operation_id: str,
        wait_ms: int | None = None,
        filename: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """取回或取消被原生弹窗挂起的原始操作（``bsk operation await|cancel``）。

        当被挂起的原操作是一次网页下载时，传入 ``filename`` 可将保留的下载字节
        安全落盘到插件沙箱下载目录（``--out`` + 可选 ``--overwrite``），无需重复点击下载。
        """
        session_key = self._resolve(key)
        if not operation_id:
            raise BskError(
                f"operation {op_action} 缺少 operation_id",
                friendly=f'执行 operation_{op_action} 必须提供 operation_id。',
                code="invalid_params",
            )
        args: list[str] = ["operation", str(op_action), str(operation_id)]
        if op_action == "await" and wait_ms is not None:
            args += ["--wait-ms", str(int(wait_ms))]

        out_path: Path | None = None
        data_dir = getattr(self.settings, "data_dir", "") or ""
        if op_action == "await" and filename:
            if not getattr(self.settings, "enable_download", True):
                raise BskError(
                    "enable_download 已关闭",
                    friendly="网页下载捕获功能已在插件配置中关闭，无法通过 operation_await 保存下载文件。",
                    code="permission_denied",
                    reason="local_file_error",
                )
            out_path = prepare_download_path(
                filename,
                session_key=session_key,
                data_dir=data_dir,
                logger=self._logger,
            )
            args += ["--out", str(out_path)]
            if overwrite:
                args.append("--overwrite")

        timeout = (
            self._wait_timeout(int(wait_ms))
            if op_action == "await" and wait_ms is not None
            else self._timeout(20.0)
        )
        result = await self.sessions.execute(
            session_key,
            lambda sid: [*args, "--session", sid, "--json"],
            timeout=timeout,
            allow_uncertain=True,
        )
        out: dict[str, Any] = {
            "session": self._session_field(session_key),
            "op_action": op_action,
            "operation_id": operation_id,
            "data": result.data,
        }
        if out_path is not None:
            data = result.data if isinstance(result.data, dict) else {}
            final_path = str(data.get("path") or out_path)
            max_mb = int(getattr(self.settings, "max_download_mb", 50) or 50)
            ok, warn_msg, byte_size = verify_download_size(final_path, max_mb=max_mb)
            try:
                await asyncio.to_thread(cleanup_downloads, data_dir, logger=self._logger)
            except Exception:  # noqa: BLE001
                pass
            if not ok and "超过配置上限" in warn_msg:
                raise BskError(
                    warn_msg,
                    friendly=warn_msg,
                    code="download_too_large",
                    reason="local_file_error",
                )
            out["path"] = final_path
            out["byte_size"] = byte_size
            if warn_msg:
                out["warning"] = warn_msg
        return out

    # ------------------------------------------------------------------
    # bsk_ledger：Intent WAL 查看与人工核销
    # ------------------------------------------------------------------

    async def ledger(
        self,
        key: str,
        ledger_action: str,
        *,
        tab_id: int | None = None,
        operation_id: str = "",
    ) -> dict[str, Any]:
        """查看或核销 Intent WAL 中挂起的 UNKNOWN 操作（``bsk ledger status|resolve``）。"""
        args: list[str] = ["ledger", str(ledger_action)]
        if ledger_action == "resolve":
            if tab_id is not None:
                args += ["--tab-id", str(int(tab_id))]
            if operation_id:
                args += ["--operation-id", str(operation_id)]

        # 尽量解析自有会话；status 允许在没有活跃会话时做全局 daemon 级查询。
        mapped = self._key_for(key) if key else self.current_key()
        if mapped:
            result = await self.sessions.execute(
                mapped,
                lambda sid: [*args, "--session", sid, "--json"],
                timeout=self._timeout(15.0),
                allow_uncertain=True,
            )
            cleared = False
            if ledger_action == "resolve":
                clear_fn = getattr(self.sessions, "clear_uncertain", None)
                if callable(clear_fn):
                    cleared = bool(clear_fn(mapped))
            return {
                "session": self._session_field(mapped),
                "ledger_action": ledger_action,
                "cleared_uncertain": cleared,
                "data": result.data,
            }

        if ledger_action == "resolve":
            raise self._no_current_session_error("核销操作台账")

        result = await self.runner.run_or_raise(
            [*args, "--json"], timeout=self._timeout(10.0)
        )
        return {
            "session": "",
            "ledger_action": ledger_action,
            "cleared_uncertain": False,
            "data": result.data,
        }

    # ------------------------------------------------------------------
    # bsk_page：wait_for_element / wait_ms
    # ------------------------------------------------------------------

    async def wait_for_element(
        self,
        key: str,
        target: str,
        *,
        state: str = "visible",
        timeout_ms: int | None = None,
        poll_ms: int | None = None,
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """等待指定元素达到 visible / hidden / attached / detached 状态。"""
        session_key = self._resolve(key)
        budget_ms = int(timeout_ms) if timeout_ms is not None else 10000
        args: list[str] = [
            "wait-for-element",
            str(target),
            "--state",
            str(state or "visible"),
            "--timeout",
            self._bsk_duration(budget_ms),
        ]
        if poll_ms is not None:
            args += ["--poll-ms", str(int(poll_ms))]
        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._wait_timeout(budget_ms),
            allow_uncertain=True,
        )
        data = result.data if isinstance(result.data, dict) else {}
        return {
            "session": self._session_field(session_key),
            "target": target,
            "state": state,
            "satisfied": data.get("satisfied"),
            "data": data,
        }

    async def wait_ms(self, duration_ms: int) -> dict[str, Any]:
        """在 daemon 侧等待指定毫秒数（上限 60000ms）。"""
        clamped = max(1, min(60000, int(duration_ms)))
        result = await self.runner.run_or_raise(
            ["wait-ms", f"{clamped}ms", "--json"],
            timeout=self._wait_timeout(clamped),
        )
        return {
            "duration_ms": clamped,
            "data": result.data,
        }

    # ------------------------------------------------------------------
    # Firefox WebDriver BiDi 增强模式（bsk browser enhance/status/restore-normal）
    # ------------------------------------------------------------------

    async def browser_enhance(
        self,
        action: str,
        *,
        browser: str = "",
        wait: bool = False,
        timeout_sec: int | None = None,
        capability: str = "",
        reason: str = "",
        session: str = "",
    ) -> dict[str, Any]:
        """管理 Firefox WebDriver BiDi 增强模式。"""
        cli_action = {
            "browser_enhance": "enhance",
            "enhance": "enhance",
            "browser_enhance_status": "status",
            "status": "status",
            "browser_restore_normal": "restore-normal",
            "restore-normal": "restore-normal",
            "restore_normal": "restore-normal",
        }.get(action)
        if not cli_action:
            raise BskError(
                f"不支持的浏览器增强动作：{action}",
                friendly="浏览器增强动作只支持 browser_enhance / browser_enhance_status / browser_restore_normal。",
                code="invalid_params",
            )

        target_browser = (browser or getattr(self.settings, "browser_instance_id", "") or "").strip()
        args: list[str] = ["browser", cli_action]
        if target_browser:
            args += ["--browser", target_browser]
        if cli_action == "enhance":
            if wait:
                args.append("--wait")
            if timeout_sec is not None:
                args += ["--timeout", str(max(1, min(180, int(timeout_sec))))]
            if capability:
                args += ["--capability", str(capability)]
            if reason:
                args += ["--reason", str(reason)]
            if session:
                args += ["--session", str(session)]
        elif cli_action == "restore-normal" and reason:
            args += ["--reason", str(reason)]
        args.append("--json")

        timeout = (
            self._timeout(TIMEOUT_ENHANCE)
            if (cli_action == "enhance" and wait)
            else self._timeout(30.0)
        )
        result = await self.runner.run_or_raise(args, timeout=timeout)
        return {
            "action": cli_action,
            "browser": target_browser,
            "data": result.data,
        }

    # ------------------------------------------------------------------
    # 选配静态能力：bsk_video / bsk_record / bsk_recipe
    # ------------------------------------------------------------------

    async def video(
        self,
        key: str,
        video_action: str,
        *,
        tab_id: int | None = None,
        recording: str = "",
        browser: str = "",
        duration_sec: int | None = None,
        quality: str = "",
        filename: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """任务标签页 MP4 录屏（``bsk video``，受 ``enable_video`` 门控）。"""
        if not getattr(self.settings, "enable_video", False):
            raise BskError(
                "enable_video 未开启",
                friendly="网页录屏（bsk_video）默认关闭。如需使用，请在插件配置里开启「启用网页录屏工具」并重载插件。",
                code="feature_disabled",
            )

        target_browser = (browser or getattr(self.settings, "browser_instance_id", "") or "").strip()
        data_dir = getattr(self.settings, "data_dir", "") or ""

        if video_action == "start":
            session_key = self._resolve(key)
            args: list[str] = ["video", "start"]
            if duration_sec is not None:
                args += ["--duration", f"{max(1, int(duration_sec))}s"]
            if quality:
                args += ["--quality", str(quality)]
            result = await self.sessions.execute(
                session_key,
                lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
                timeout=self._timeout(30.0),
                allow_uncertain=True,
            )
            return {"action": video_action, "session": self._session_field(session_key), "data": result.data}

        args = ["video", str(video_action)]
        if recording and video_action in ("status", "stop", "save", "discard"):
            args += ["--recording", str(recording)]
        if target_browser and video_action in ("status", "stop", "save", "list", "discard"):
            args += ["--browser", target_browser]

        saved_path = ""
        if video_action == "save" or (video_action == "stop" and filename):
            jailed = prepare_video_path(
                filename,
                session_key=key or "default",
                data_dir=data_dir,
                logger=self._logger,
            )
            saved_path = str(jailed)
            args += ["--out", saved_path]
            if overwrite:
                args.append("--overwrite")
        args.append("--json")
        result = await self.runner.run_or_raise(args, timeout=self._timeout(TIMEOUT_VIDEO))
        return {
            "action": video_action,
            "path": saved_path,
            "data": result.data,
        }

    async def record(
        self,
        record_action: str,
        *,
        browser: str = "",
        tab_id: int | None = None,
        url: str = "",
        purpose: str = "",
        max_page_tokens: int | None = None,
        redact_values: bool = False,
        capture_network: bool = False,
        output_name: str = "",
    ) -> dict[str, Any]:
        """用户操作语义录制（``bsk record``，受 ``enable_record`` 门控）。"""
        if not getattr(self.settings, "enable_record", False):
            raise BskError(
                "enable_record 未开启",
                friendly="操作录制（bsk_record）默认关闭。如需使用，请在插件配置里开启「启用用户操作录制工具」并重载插件。",
                code="feature_disabled",
            )

        data_dir = getattr(self.settings, "data_dir", "") or ""
        out_dir = prepare_trace_dir(output_name, data_dir=data_dir, logger=self._logger)
        target_browser = (browser or getattr(self.settings, "browser_instance_id", "") or "").strip()

        args: list[str] = ["record", str(record_action), "--output", str(out_dir)]
        if record_action == "start":
            if capture_network:
                if not await self.supports_record_capture_network():
                    cli_ver = await self.cli_version()
                    ver_label = cli_ver or "当前版本"
                    raise BskError(
                        f"bsk record start --capture-network 不受支持（{ver_label}）",
                        friendly=(
                            f"当前本机 bsk（{ver_label}）尚不支持录制关联网络请求（--capture-network，需要 bsk >= 0.7.2）。"
                            "请去掉 capture_network 或执行 `bsk update --yes` 升级后重试。"
                        ),
                        code="unsupported_feature",
                        reason="unsupported_feature",
                    )
                args.append("--capture-network")
            if target_browser:
                args += ["--browser", target_browser]
            if tab_id is not None:
                args += ["--tab-id", str(int(tab_id))]
            if url:
                args += ["--url", str(url)]
            if purpose:
                args += ["--purpose", str(purpose)]
            if max_page_tokens is not None:
                args += ["--max-page-tokens", str(int(max_page_tokens))]
            if redact_values:
                args.append("--redact-values")
        args.append("--json")
        result = await self.runner.run_or_raise(args, timeout=self._timeout(TIMEOUT_RECORD))
        return {
            "action": record_action,
            "output_dir": str(out_dir),
            "data": result.data,
        }

    async def recipe(
        self,
        key: str,
        recipe_action: str,
        *,
        name: str = "",
        site: str = "",
        params: dict[str, Any] | None = None,
        description: str = "",
        recipe_doc: dict[str, Any] | str | None = None,
        file_ref: str = "",
        use_session: bool = False,
        keep_session: bool = False,
        checked_run_id: str = "",
        browser: str = "",
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """已审核工作流配方管理与回放（``bsk recipe``，含 ``save`` 闭环，受 ``enable_recipe`` 门控）。"""
        if not getattr(self.settings, "enable_recipe", False):
            raise BskError(
                "enable_recipe 未开启",
                friendly="工作流配方（bsk_recipe）默认关闭。如需使用，请在插件配置里开启「启用工作流配方工具」并重载插件。",
                code="feature_disabled",
            )

        if recipe_action == "list":
            args = ["recipe", "list"]
            if site:
                args += ["--site", str(site)]
            args.append("--json")
            res = await self.runner.run_or_raise(args, timeout=self._timeout(15.0))
            return {"action": recipe_action, "data": res.data}

        if recipe_action in ("show", "rm"):
            if not name:
                raise BskError(
                    f"recipe {recipe_action} 缺少 name",
                    friendly=f"recipe {recipe_action} 必须提供配方名称 name。",
                    code="invalid_params",
                )
            res = await self.runner.run_or_raise(
                ["recipe", recipe_action, str(name), "--json"],
                timeout=self._timeout(15.0),
            )
            return {"action": recipe_action, "name": name, "data": res.data}

        if recipe_action == "draft":
            session_key = self._resolve(key)
            if not name:
                raise BskError(
                    "recipe draft 缺少 name",
                    friendly="起草配方必须提供 name（仅小写字母、数字、-、_）。",
                    code="invalid_params",
                )
            args = ["recipe", "draft", "--name", str(name)]
            if description:
                args += ["--description", str(description)]
            res = await self.sessions.execute(
                session_key,
                lambda sid: [*args, "--session", sid, "--json"],
                timeout=self._timeout(30.0),
                allow_uncertain=True,
            )
            return {"action": recipe_action, "name": name, "session": self._session_field(session_key), "data": res.data}

        if recipe_action == "save":
            data_dir = getattr(self.settings, "data_dir", "") or ""
            staged_path: Path | None = None
            doc_name = ""
            if recipe_doc is not None:
                parsed_doc: Any = recipe_doc
                if isinstance(parsed_doc, str):
                    try:
                        parsed_doc = json.loads(parsed_doc)
                    except ValueError as exc:
                        raise BskError(
                            f"recipe save 文档不是合法 JSON：{exc}",
                            friendly=f"recipe 参数不是合法 JSON 对象：{exc}",
                            code="invalid_params",
                        ) from exc
                if not isinstance(parsed_doc, dict) or not parsed_doc:
                    raise BskError(
                        "recipe save 文档必须是非空对象",
                        friendly="保存配方时 recipe 必须是非空 JSON 对象。",
                        code="invalid_params",
                    )
                doc_to_save = dict(parsed_doc)
                clean_explicit_name = name.strip()
                doc_name = str(doc_to_save.get("name") or "").strip()
                if not doc_name and clean_explicit_name:
                    doc_to_save["name"] = clean_explicit_name
                    doc_name = clean_explicit_name
                hint_name = doc_name or clean_explicit_name or f"recipe-{int(time.time() * 1000)}"
                staged_path = prepare_recipe_staging_path(
                    hint_name,
                    ext=".json",
                    data_dir=data_dir,
                    logger=self._logger,
                )
                payload_text = json.dumps(doc_to_save, ensure_ascii=False, indent=2)
                target_file = staged_path
            elif file_ref:
                payload_text = ""
                target_file = resolve_recipe_file(
                    file_ref, data_dir=data_dir, logger=self._logger
                )
            else:
                raise BskError(
                    "recipe save 缺少 recipe 或 file",
                    friendly="保存配方必须提供 recipe 文档对象或位于插件 recipes 目录内的 file 文件名。",
                    code="invalid_params",
                )

            try:
                if staged_path is not None:
                    await asyncio.to_thread(
                        staged_path.write_text, payload_text, encoding="utf-8"
                    )
                res = await self.runner.run_or_raise(
                    ["recipe", "save", "--file", str(target_file), "--json"],
                    timeout=self._timeout(30.0),
                )
            finally:
                if staged_path is not None:
                    await asyncio.to_thread(_unlink_quietly, staged_path)

            res_name = ""
            if isinstance(res.data, dict):
                res_name = str(res.data.get("name") or "").strip()
            resolved_name = res_name or doc_name or name.strip() or target_file.stem
            out_payload: dict[str, Any] = {
                "action": recipe_action,
                "name": resolved_name,
                "file": "" if staged_path is not None else str(target_file),
                "data": res.data,
            }
            if staged_path is not None:
                out_payload["staged_file"] = str(staged_path)
            return out_payload

        if recipe_action == "run":
            if not name:
                raise BskError(
                    "recipe run 缺少 name",
                    friendly="运行配方必须提供配方名称 name。",
                    code="invalid_params",
                )
            args = ["recipe", "run", str(name)]
            for k, v in (params or {}).items():
                args += ["--param", f"{k}={v}"]
            if checked_run_id:
                args += ["--checked", str(checked_run_id)]
            if use_session:
                session_key = self._resolve(key)
                res = await self.sessions.execute(
                    session_key,
                    lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
                    timeout=self._timeout(TIMEOUT_RECIPE),
                    allow_uncertain=False,
                )
                return {"action": recipe_action, "name": name, "session": self._session_field(session_key), "data": res.data}

            target_browser = (browser or getattr(self.settings, "browser_instance_id", "") or "").strip()
            if target_browser:
                args += ["--browser", target_browser]
            if keep_session:
                args.append("--keep-session")
            args.append("--json")
            res = await self.runner.run_or_raise(args, timeout=self._timeout(TIMEOUT_RECIPE))
            return {"action": recipe_action, "name": name, "data": res.data}

        raise BskError(
            f"不支持的 recipe 动作：{recipe_action}",
            friendly="bsk_recipe 仅支持 list / show / draft / save / run / rm。",
            code="invalid_params",
        )
