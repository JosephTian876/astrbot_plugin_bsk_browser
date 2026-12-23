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

import json
from typing import Any

from .cooperation import extract_sync_observation
from .errors import BskError
from .pages import parse_observation
from .sandbox import (
    prepare_observation_path,
    prepare_trace_dir,
    prepare_video_path,
    resolve_observation_file,
)

__all__ = ["_V040ServiceMixin"]

TIMEOUT_PLAN = 120.0
TIMEOUT_VIDEO = 60.0
TIMEOUT_RECORD = 120.0
TIMEOUT_RECIPE = 120.0
TIMEOUT_ENHANCE = 120.0


def _json_compact(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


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
        """一键复用或新建会话、打开网址并返回稳定后的页面状态（``bsk open``）。"""
        target_key = self._resolve_existing_key(key) if key else ""
        if not target_key:
            target_key = self._start_key("")

        start_args: list[str] = []
        if width is not None and height is not None:
            start_args += ["--width", str(int(width)), "--height", str(int(height))]
        if browser:
            start_args += ["--browser", browser]
        if incognito:
            start_args.append("--incognito")

        session = await self.sessions.acquire(target_key, start_args=start_args)
        self._owned()[target_key] = session.session_id
        self._current_key_slot()[0] = target_key

        args: list[str] = ["open", url]
        args.append("--compact" if compact else "--full")
        if wait_until and wait_until != "load":
            args += ["--wait-until", str(wait_until)]
        if wait_for:
            args += ["--wait-for", str(wait_for)]
        if wait_not:
            args += ["--wait-not", str(wait_not)]
        if timeout_ms is not None:
            args += ["--timeout-ms", str(int(timeout_ms))]
        if max_tokens is not None:
            args += ["--max-tokens", str(int(max_tokens))]

        open_timeout = self._timeout(45.0)
        if timeout_ms is not None:
            open_timeout = max(open_timeout, self._wait_timeout(int(timeout_ms)))

        result = await self.sessions.execute(
            target_key,
            lambda sid: [*args, "--session", sid, "--json"],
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
        if expect:
            args += ["--expect", _json_compact(expect)]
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

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._timeout(TIMEOUT_PLAN),
            allow_uncertain=False,
        )
        data = result.data if isinstance(result.data, dict) else {}
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        return {
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(data),
            "steps_count": len(steps),
            "observation": observation,
            "unchanged": bool(data.get("unchanged")),
            "saved_path": saved_path or str(data.get("saved_path") or ""),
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

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._timeout(45.0),
            allow_uncertain=False,
        )
        data = result.data if isinstance(result.data, dict) else {}
        obs_raw = extract_sync_observation(data)
        observation = parse_observation(obs_raw) if obs_raw is not None else None
        return {
            "session": self._session_field(session_key),
            "tab_id": self._payload_tab_id(data),
            "step_action": step_action,
            "observation": observation,
            "saved_path": saved_path or str(data.get("saved_path") or ""),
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
        if full:
            args.append("--full")

        result = await self.sessions.execute(
            session_key,
            lambda sid: self._with_tab_id(args, tab_id) + ["--session", sid, "--json"],
            timeout=self._timeout(20.0),
            allow_uncertain=True,
        )
        return {
            "session": self._session_field(session_key),
            "extract_action": extract_action,
            "data": result.data,
        }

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
    ) -> dict[str, Any]:
        """取回或取消被原生弹窗挂起的原始操作（``bsk operation await|cancel``）。"""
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
        return {
            "session": self._session_field(session_key),
            "op_action": op_action,
            "operation_id": operation_id,
            "data": result.data,
        }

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
        use_session: bool = False,
        keep_session: bool = False,
        checked_run_id: str = "",
        browser: str = "",
        tab_id: int | None = None,
    ) -> dict[str, Any]:
        """已审核工作流配方管理与回放（``bsk recipe``，受 ``enable_recipe`` 门控）。"""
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
            friendly="bsk_recipe 仅支持 list / show / draft / run / rm。",
            code="invalid_params",
        )
