"""bsk 0.7.1 版本一致性体检与可选 Windows 前台 daemon 托管（纯标准库、零 astrbot 依赖）。

设计参考 Tencent/BrowserSkill 官方 DSH 插件（``daemon.mts`` & ``version.mts``）：
1. **三方版本健康体检**：比对本机 ``bsk --version``、``daemon_version`` 与各已连接浏览器的
   ``extension_version``，同时解析 ``version_skew_browsers``、``last_protocol_mismatch``
   与 ``local_auth``，在出现版本漂移或握手拒绝时给出明确中文修复步骤；
2. **可选前台 Daemon 托管（``manage_daemon``，默认关闭）**：
   在 Windows 外层 Job Object 禁止 detached 后台守护进程逃逸的宿主环境下（例如部分
   桌面版/IDE 受限运行环境），可由插件以 ``bsk daemon start --foreground`` 托管后台服务：
   - 启动前先探测是否已有外部 daemon 在运行；若已有，绝不重复拉起，卸载时也绝不关闭外部进程；
   - 仅关闭本实例自己拉起的前台 daemon 子进程。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from typing import Any

from .logger import NULL_LOGGER, LoggerLike
from .runner import BskRunner, _subprocess_kwargs

__all__ = [
    "DaemonSupervisor",
    "RECOMMENDED_BSK_VERSION",
    "RECOMMENDED_BSK_VERSION_STR",
    "check_version_health",
    "is_protocol_compatible",
    "parse_protocol_version",
    "parse_semver",
]

RECOMMENDED_BSK_VERSION: tuple[int, int, int] = (0, 7, 1)
RECOMMENDED_BSK_VERSION_STR: str = "0.7.1"

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_PROTO_RE = re.compile(r"(\d+)(?:\.(\d+))?")


def parse_semver(text: Any) -> tuple[int, int, int] | None:
    """从版本号文本（如 ``"bsk 0.7.1"`` / ``"0.6.0"``）中提取三段语义版本号。"""
    if not isinstance(text, str) or not text.strip():
        return None
    m = _SEMVER_RE.search(text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def parse_protocol_version(text: Any) -> tuple[int, int] | None:
    """从协议版本文本（如 ``"2.1"`` / ``"2"``）解析 ``(major, minor)``。"""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        text = str(text)
    if not isinstance(text, str) or not text.strip():
        return None
    m = _PROTO_RE.search(text.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0))


def is_protocol_compatible(peer_protocol: Any, daemon_protocol: Any) -> bool:
    """参照官方 DSH 插件规则判断协议主次版本是否兼容（主版本一致，无信息时保守返回 True）。"""
    peer = parse_protocol_version(peer_protocol)
    daemon = parse_protocol_version(daemon_protocol)
    if peer is None or daemon is None:
        return True
    return peer[0] == daemon[0]


def check_version_health(
    cli_version: str, status_data: dict[str, Any] | None
) -> list[str]:
    """分析 CLI / Daemon / Extension 三方版本与协议一致性，返回中文告警列表。"""
    warnings: list[str] = []
    if not isinstance(status_data, dict):
        return warnings

    cli_ver = parse_semver(cli_version)
    daemon_ver_raw = str(status_data.get("daemon_version") or "").strip()
    daemon_ver = parse_semver(daemon_ver_raw)

    if cli_ver is not None and cli_ver < RECOMMENDED_BSK_VERSION:
        warnings.append(
            f"本机 bsk 版本（{'.'.join(map(str, cli_ver))}）低于插件推荐版本 {RECOMMENDED_BSK_VERSION_STR}。"
            "建议在终端执行 `bsk update --yes` 与 `bsk daemon restart` 以获得完整 VOM v2、紧凑 diff 与协议稳定性修复。"
        )

    if cli_ver is not None and daemon_ver is not None and cli_ver != daemon_ver:
        warnings.append(
            f"本机 bsk 命令行版本（{'.'.join(map(str, cli_ver))}）与正在运行的 daemon 版本"
            f"（{daemon_ver_raw}）不一致。请执行 `bsk daemon restart`（或在托管环境中重启 daemon）以同步版本。"
        )

    skew_list = status_data.get("version_skew_browsers")
    if isinstance(skew_list, list) and skew_list:
        for item in skew_list:
            if not isinstance(item, dict):
                continue
            label = (
                str(item.get("label") or item.get("browser_name") or item.get("instance_id") or "浏览器")
            )
            srv = str(item.get("server_version") or daemon_ver_raw or "?")
            cli = str(item.get("client_version") or "?")
            srv_proto = str(item.get("server_protocol_version") or status_data.get("protocol_version") or "?")
            cli_proto = str(item.get("client_protocol_version") or "?")
            warnings.append(
                f"检测到版本漂移：{label} 扩展版本为 {cli}（协议 {cli_proto}），"
                f"而本机 daemon 为 {srv}（协议 {srv_proto}）。"
                "请在终端执行 `bsk update --yes` 与 `bsk daemon restart`，并确认浏览器扩展为匹配版本。"
            )
    else:
        browsers = status_data.get("browsers")
        if isinstance(browsers, list):
            for b in browsers:
                if not isinstance(b, dict) or not b.get("version_skew"):
                    continue
                label = str(b.get("label") or b.get("browser_name") or b.get("instance_id") or "浏览器")
                ext_ver = str(b.get("extension_version") or "?")
                warnings.append(
                    f"检测到版本漂移：{label} 扩展（{ext_ver}）与当前 daemon（{daemon_ver_raw or '?'}）协议不匹配。"
                    "请执行 `bsk update --yes` 并重启 daemon。"
                )

    mismatch = status_data.get("last_protocol_mismatch")
    if isinstance(mismatch, dict) and mismatch:
        peer_proto = (
            mismatch.get("peer_protocol_version")
            or mismatch.get("client_protocol_version")
            or "?"
        )
        daemon_proto = (
            mismatch.get("daemon_protocol_version")
            or mismatch.get("server_protocol_version")
            or "?"
        )
        peer_ver = str(mismatch.get("peer_version") or mismatch.get("client_version") or "").strip()
        daemon_ver = str(mismatch.get("daemon_version") or mismatch.get("server_version") or "").strip()
        if peer_ver or daemon_ver:
            fallback_detail = (
                f"对端 {peer_ver or '?'}（协议 {peer_proto}） vs daemon {daemon_ver or '?'}（协议 {daemon_proto}）"
            )
        else:
            fallback_detail = f"扩展协议 {peer_proto} vs daemon 协议 {daemon_proto}"
        detail = (
            mismatch.get("message")
            or mismatch.get("reason")
            or fallback_detail
        )
        warnings.append(
            f"最近 5 分钟内有浏览器扩展因协议不匹配被拒绝连接：{detail}。"
            "请升级本机 bsk（`bsk update --yes` + `bsk daemon restart`）或更新浏览器扩展。"
        )

    local_auth = status_data.get("local_auth")
    if isinstance(local_auth, dict):
        mode = str(local_auth.get("mode") or "").strip().lower()
        paired = local_auth.get("paired_devices")
        last_unpaired = local_auth.get("last_unpaired_attempt")
        if mode in ("enforce", "strict", "require") and paired == 0:
            warnings.append(
                "本机 bsk 已开启严格本地配对模式且尚无已配对设备，连接可能被拒绝。"
                "请在终端执行 `bsk daemon pair` 完成配对。"
            )
        elif last_unpaired:
            warnings.append(
                f"检测到未配对的本地连接尝试（local_auth.mode={mode or 'unknown'}），"
                "如需严格鉴权请执行 `bsk daemon pair`。"
            )

    return warnings


class DaemonSupervisor:
    """可选的 Windows 前台 ``bsk daemon start --foreground`` 托管器。

    不变量：
    - 仅在用户显式启用 ``manage_daemon=True`` 时启动；
    - 启动前先探测是否已有运行中的外部 daemon；若已有则接管为"不拥有"状态，
      停止时绝不关闭外部进程；
    - 卸载/重载时优雅关闭自己拉起的前台 daemon 子进程，不抛异常。
    """

    def __init__(
        self,
        runner: BskRunner,
        *,
        session_idle_sec: float = 300.0,
        daemon_idle: str = "auto",
        logger: LoggerLike | None = None,
    ) -> None:
        self._runner = runner
        self._session_idle_sec = max(60, int(session_idle_sec))
        self._daemon_idle = (daemon_idle or "auto").strip()
        self._logger = logger or NULL_LOGGER
        self._proc: asyncio.subprocess.Process | None = None
        self._start_lock = asyncio.Lock()
        self._stopped: bool = False
        self.last_probe_code: str = ""
        self.self_healed: bool = False

    async def _resolve_daemon_idle(self) -> str:
        """按本机 bsk 版本自适应 ``--daemon-idle``：``>=0.7.1`` 用 ``never``，旧版用 ``24h``。"""
        if self._daemon_idle and self._daemon_idle.lower() != "auto":
            return self._daemon_idle
        try:
            res = await self._runner.run(["--version"], timeout=3.0, expect_json=False)
            ver = parse_semver(res.stdout) if res.ok and res.stdout else None
            if ver is not None and ver < (0, 7, 1):
                return "24h"
        except Exception:  # noqa: BLE001
            pass
        return "never"

    async def recover_from_breakaway(self, *, ready_timeout: float = 5.0) -> bool:
        """Windows ``os error 5`` / Job Object breakaway 守护自愈入口（并发安全，仅拉起一次）。"""
        async with self._start_lock:
            if self._stopped:
                return False
            if self.owns_process:
                if await self._probe_running():
                    return True
                stale_proc = self._proc
                self._proc = None
                if stale_proc is not None:
                    await self._terminate_process(stale_proc)
            self._logger.warning(
                "检测到 Windows Job Object breakaway（os error 5），正在自动切换前台守护自愈模式启动 bsk daemon…"
            )
            started = await self._ensure_started_unlocked(ready_timeout=ready_timeout)
            if started:
                self.self_healed = True
                return True
            if self._stopped:
                return False
            # 若外部 daemon 刚刚就绪，也允许调用方重试一次。
            return await self._probe_running()

    @property
    def owns_process(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def _probe_running(self) -> bool:
        """以 ``BSK_AUTO_START=0`` + ``BSK_BROWSER_WAIT_MS=0`` 非阻塞探测本机是否已有运行中的 daemon。

        若已有外部旧版本 daemon 占据端口并返回 ``version_too_old``，同样视为外部 daemon
        存在，避免重复拉起冲突前台进程，并记录明确告警提示用户重启/升级 daemon。
        """
        self.last_probe_code = ""
        try:
            res = await self._runner.run(
                ["status", "--json"],
                timeout=3.0,
                extra_env={"BSK_AUTO_START": "0", "BSK_BROWSER_WAIT_MS": "0"},
            )
            if res.ok and isinstance(res.data, dict) and res.data.get("pid"):
                return True
            if isinstance(res.data, dict):
                err_code = str(res.data.get("code") or "").strip().lower()
                if err_code == "version_too_old":
                    self.last_probe_code = "version_too_old"
                    self._logger.warning(
                        "检测到外部运行中的 bsk daemon 协议版本过旧（version_too_old），"
                        "托管器不会重复拉起冲突进程；请执行 `bsk update --yes` 与 `bsk daemon restart`。"
                    )
                    return True
            return False
        except Exception:  # noqa: BLE001
            return False

    async def ensure_started(self, *, ready_timeout: float = 5.0) -> bool:
        """若本机尚无 daemon，则拉起前台托管 daemon 并等待就绪。

        Returns:
            ``True`` 表示本次由托管器新拉起了前台 daemon；
            ``False`` 表示已有外部 daemon 在运行或启动未能完成。
        """
        async with self._start_lock:
            return await self._ensure_started_unlocked(ready_timeout=ready_timeout)

    async def _ensure_started_unlocked(self, *, ready_timeout: float = 5.0) -> bool:
        if self._stopped:
            return False
        if self.owns_process:
            if await self._probe_running():
                return True
            stale_proc = self._proc
            self._proc = None
            if stale_proc is not None:
                await self._terminate_process(stale_proc)
        if await self._probe_running():
            self._logger.info("检测到外部 bsk daemon 已在运行，前台托管器保持观望且不会接管其生命周期。")
            return False

        try:
            exe = self._runner.resolve()
        except Exception as exc:  # noqa: BLE001
            self._logger.warning("无法启动托管 daemon（未找到 bsk）：%r", exc)
            return False

        daemon_idle_val = await self._resolve_daemon_idle()
        if self._stopped:
            return False

        argv = [
            exe,
            "daemon",
            "start",
            "--foreground",
            "--session-idle",
            f"{self._session_idle_sec}s",
            "--daemon-idle",
            daemon_idle_val,
        ]
        env = dict(os.environ)
        env["BSK_SESSION_IDLE"] = f"{self._session_idle_sec}s"
        env["BSK_DAEMON_IDLE"] = daemon_idle_val

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                **_subprocess_kwargs(),
            )
        except OSError as exc:
            self._logger.warning("拉起前台 bsk daemon 失败：%r", exc)
            self._proc = None
            return False

        if self._stopped:
            await self._terminate_process(proc)
            self._proc = None
            return False
        self._proc = proc

        # 轮询就绪（最多 ready_timeout 秒）
        deadline = asyncio.get_running_loop().time() + max(0.5, float(ready_timeout))
        while asyncio.get_running_loop().time() < deadline:
            if self._stopped:
                self._proc = None
                await self._terminate_process(proc)
                return False
            if proc.returncode is not None:
                self._logger.warning(
                    "托管的前台 bsk daemon 提前退出（code=%s）", proc.returncode
                )
                self._proc = None
                return False
            if await self._probe_running():
                if self._stopped:
                    self._proc = None
                    await self._terminate_process(proc)
                    return False
                self._logger.info("前台托管 bsk daemon 已就绪（pid=%s）", proc.pid)
                return True
            await asyncio.sleep(0.2)

        if not self._stopped and proc.returncode is None and await self._probe_running():
            if not self._stopped:
                self._logger.info("前台托管 bsk daemon 已就绪（pid=%s）", proc.pid)
                return True

        self._logger.warning(
            "托管的前台 bsk daemon 在 %.1f 秒内未就绪，已清理未响应子进程。", ready_timeout
        )
        self._proc = None
        await self._terminate_process(proc)
        return False

    async def _terminate_process(
        self, proc: asyncio.subprocess.Process, *, grace_sec: float = 3.0
    ) -> bool:
        """优雅终止指定受管子进程，超时强杀，绝不抛异常。"""
        if proc.returncode is not None:
            return False
        with contextlib.suppress(Exception):
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        with contextlib.suppress(Exception):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=max(0.2, float(grace_sec)))
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
        self._logger.info("已关闭插件托管的前台 bsk daemon（pid=%s）。", proc.pid)
        return True

    async def stop(self, *, grace_sec: float = 3.0) -> bool:
        """优雅关闭由本托管器启动的前台 daemon（并发安全，绝不关闭外部进程）。"""
        # 先置位 _stopped，令正在就绪轮询或拉起中的 _ensure_started_unlocked 立即收手退出，
        # 再在 _start_lock 下收尾清理，彻底消灭 AttributeError 与孤儿进程竞态。
        self._stopped = True
        async with self._start_lock:
            proc = self._proc
            self._proc = None
            if proc is None:
                return False
            return await self._terminate_process(proc, grace_sec=grace_sec)
