"""上传、下载、观察文件与录屏/录制产物的路径沙箱（纯标准库、零 astrbot 依赖）。

所有文件边界判断都只依赖 ``Path.resolve().is_relative_to(...)`` 真实规范化路径包含检查，
不做任何黑名单字符串匹配。

设计原则：
- 上传（``upload``）：强制白名单目录。默认仅允许 ``<data_dir>/uploads``；
  用户显式配置 ``allowed_upload_dirs`` 时仅额外放行这些目录及其子目录，
  严禁跨目录、符号链接逃逸或读取宿主配置/密钥目录；
- 下载（``download``）：强制落盘于 ``<data_dir>/downloads/<session_key>/``，
  校验文件名不含路径穿越、检查单文件大小上限，并定期清理旧文件；
- 观察保存与查看（``--save-full`` / ``bsk view``）：强制限定在
  ``<data_dir>/observations/`` 内，防止 ``bsk view`` 读取任意本机文件；
- 录屏（``bsk_video``）与录制（``bsk_record``）：分别限定在
  ``<data_dir>/videos/`` 与 ``<data_dir>/traces/``。
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .errors import BskError
from .logger import NULL_LOGGER, LoggerLike
from .paths import resolve_data_dir
from .shots import sanitize_session_id

__all__ = [
    "DIAGNOSTICS_DIR_NAME",
    "DOWNLOAD_DIR_NAME",
    "OBSERVATION_DIR_NAME",
    "RECIPE_DIR_NAME",
    "TRACE_DIR_NAME",
    "UPLOAD_DIR_NAME",
    "VIDEO_DIR_NAME",
    "cleanup_downloads",
    "prepare_diagnostics_path",
    "prepare_download_path",
    "prepare_observation_path",
    "prepare_recipe_path",
    "prepare_recipe_staging_path",
    "prepare_trace_dir",
    "prepare_video_path",
    "resolve_observation_file",
    "resolve_recipe_file",
    "resolve_upload_files",
    "verify_download_size",
]

UPLOAD_DIR_NAME = "uploads"
DOWNLOAD_DIR_NAME = "downloads"
OBSERVATION_DIR_NAME = "observations"
VIDEO_DIR_NAME = "videos"
TRACE_DIR_NAME = "traces"
DIAGNOSTICS_DIR_NAME = "diagnostics"
RECIPE_DIR_NAME = "recipes"

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\u4e00-\u9fff-]+")
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _safe_filename(raw: str, *, fallback_prefix: str, default_ext: str = "") -> str:
    """把外部文件名收敛成仅含安全字符的纯文件名（绝不含路径分隔符或 ``..``）。"""
    text = (raw or "").strip()
    if text:
        # 只取最后一段文件名，剥离任何目录前缀。
        text = text.replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem, ext = os.path.splitext(text) if text else ("", "")
    clean_stem = _SAFE_NAME_RE.sub("_", stem).strip("._- ")[:80]
    clean_ext = _SAFE_NAME_RE.sub("", ext)[:16]
    if clean_ext and not clean_ext.startswith("."):
        clean_ext = "." + clean_ext
    if not clean_stem or clean_stem.lower() in _WINDOWS_RESERVED_NAMES:
        clean_stem = f"{fallback_prefix}-{int(time.time() * 1000)}"
    if not clean_ext and default_ext:
        clean_ext = default_ext if default_ext.startswith(".") else "." + default_ext
    return f"{clean_stem}{clean_ext}"


def _ensure_contained(candidate: Path, root: Path, *, what: str) -> Path:
    """解析真实路径并断言其严格位于 ``root`` 目录之内。"""
    resolved_root = root.resolve()
    resolved_target = candidate.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise BskError(
            f"{what}路径越界：{resolved_target} 不在 {resolved_root} 内",
            friendly=f"{what}路径超出了安全目录范围，已拒绝执行。",
            code="sandbox_path_denied",
            reason="local_file_error",
        )
    return resolved_target


def resolve_upload_files(
    files: Sequence[str],
    *,
    allowed_dirs: Sequence[str] = (),
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> list[Path]:
    """校验待上传文件列表，确保每一个真实文件都位于白名单目录内。

    白名单始终包含 ``<data_dir>/uploads``；若配置了 ``allowed_dirs``，
    则将其中合法存在的目录一并纳入白名单。
    """
    if not files:
        raise BskError(
            "upload 缺少待上传文件",
            friendly="请提供至少一个待上传的本地文件路径。",
            code="invalid_params",
        )

    base = resolve_data_dir(data_dir, logger)
    default_upload_dir = (base / UPLOAD_DIR_NAME).resolve()
    try:
        default_upload_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    roots: list[Path] = [default_upload_dir]
    for raw_dir in allowed_dirs:
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            continue
        try:
            resolved_dir = Path(raw_dir.strip()).expanduser().resolve()
        except OSError:
            continue
        if resolved_dir not in roots:
            roots.append(resolved_dir)

    resolved_files: list[Path] = []
    for raw_file in files:
        text = (raw_file or "").strip() if isinstance(raw_file, str) else ""
        if not text:
            raise BskError(
                "upload 包含空白文件路径",
                friendly="上传文件列表中存在空白路径，请检查后重试。",
                code="invalid_params",
            )
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = default_upload_dir / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise BskError(
                f"待上传文件不存在或不可访问：{text} ({exc})",
                friendly=(
                    f"找不到待上传文件：{text}。"
                    f"请先把文件放到允许上传的目录（默认：{default_upload_dir}）后再试。"
                ),
                code="invalid_params",
                reason="local_file_error",
            ) from exc

        if not resolved.is_file():
            raise BskError(
                f"待上传目标不是普通文件：{resolved}",
                friendly=f"「{resolved.name}」不是普通文件，无法上传。",
                code="invalid_params",
                reason="local_file_error",
            )

        if not any(resolved.is_relative_to(root) for root in roots):
            shown_roots = "、".join(str(r) for r in roots[:5])
            raise BskError(
                f"拒绝上传白名单外文件：{resolved}",
                friendly=(
                    f"出于安全保护，禁止上传白名单目录之外的文件（{resolved.name}）。\n"
                    f"当前允许的上传目录：{shown_roots}。\n"
                    "请把文件移入上述目录，或由管理员在插件配置「允许上传的文件目录」（allowed_upload_dirs）中显式放行。"
                ),
                code="permission_denied",
                reason="local_file_error",
            )
        resolved_files.append(resolved)

    return resolved_files


def prepare_download_path(
    filename: str,
    *,
    session_key: str,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在安全下载目录 ``<data_dir>/downloads/<session>/`` 内分配下载落盘路径。"""
    base = resolve_data_dir(data_dir, logger)
    safe_sess = sanitize_session_id(session_key or "default")
    jail_dir = (base / DOWNLOAD_DIR_NAME / safe_sess).resolve()
    jail_dir.mkdir(parents=True, exist_ok=True)

    safe_name = _safe_filename(filename, fallback_prefix="download")
    return _ensure_contained(jail_dir / safe_name, jail_dir, what="下载")


def verify_download_size(path: str | Path, *, max_mb: int = 50) -> tuple[bool, str, int]:
    """校验已下载文件存在且未超过体积上限（超限时自动删除并返回原因）。"""
    target = Path(path)
    if not target.is_file():
        return False, "下载文件未生成", 0
    size = target.stat().st_size
    limit_bytes = max(1, int(max_mb)) * 1024 * 1024
    if size > limit_bytes:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return (
            False,
            f"下载文件体积（{size / (1024 * 1024):.1f} MB）超过配置上限 {max_mb} MB，已自动清理",
            size,
        )
    return True, "", size


def cleanup_downloads(
    data_dir: str = "",
    *,
    max_age_sec: float = 24 * 3600,
    max_files: int = 100,
    logger: LoggerLike | None = None,
) -> int:
    """清理过旧或过多的安全下载目录文件，失败静默忽略。"""
    base = resolve_data_dir(data_dir, logger)
    dl_root = base / DOWNLOAD_DIR_NAME
    if not dl_root.is_dir():
        return 0
    now = time.time()
    files: list[tuple[float, Path]] = []
    for item in dl_root.rglob("*"):
        if item.is_file():
            try:
                files.append((item.stat().st_mtime, item))
            except OSError:
                continue
    files.sort(key=lambda pair: pair[0])
    removed = 0
    for idx, (mtime, item) in enumerate(files):
        too_old = (now - mtime) > max_age_sec
        too_many = (len(files) - idx) > max_files
        if too_old or too_many:
            try:
                item.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return removed


def prepare_observation_path(
    name: str,
    *,
    session_key: str,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """为 ``--save-full`` 在 ``<data_dir>/observations/`` 下生成唯一且受限的文件路径。"""
    base = resolve_data_dir(data_dir, logger)
    obs_root = (base / OBSERVATION_DIR_NAME).resolve()
    obs_root.mkdir(parents=True, exist_ok=True)

    safe_sess = sanitize_session_id(session_key or "default")
    raw_name = (name or "").strip()
    if not raw_name:
        raw_name = f"{safe_sess}-{int(time.time() * 1000)}.json"
    safe_name = _safe_filename(raw_name, fallback_prefix=safe_sess, default_ext=".json")
    candidate = _ensure_contained(obs_root / safe_name, obs_root, what="观察文件")
    # bsk --save-full 要求不覆写已有文件，撞名时自动附时间戳后缀。
    if candidate.exists():
        stem, ext = os.path.splitext(safe_name)
        unique_name = f"{stem}-{int(time.time() * 1000)}{ext or '.json'}"
        candidate = _ensure_contained(obs_root / unique_name, obs_root, what="观察文件")
    return candidate


def resolve_observation_file(
    file_ref: str,
    *,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """解析 ``bsk view`` 的观察文件，严格限制在 ``<data_dir>/observations/`` 内。"""
    raw = (file_ref or "").strip()
    if not raw:
        raise BskError(
            "view 缺少观察文件路径",
            friendly='请提供由 sync / open / plan 的 save_full 保存的观察文件名或路径。',
            code="invalid_params",
        )
    base = resolve_data_dir(data_dir, logger)
    obs_root = (base / OBSERVATION_DIR_NAME).resolve()
    obs_root.mkdir(parents=True, exist_ok=True)

    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = obs_root / candidate
    resolved = _ensure_contained(candidate, obs_root, what="观察文件")
    if not resolved.is_file():
        raise BskError(
            f"找不到观察文件：{resolved}",
            friendly=(
                f"找不到观察文件「{resolved.name}」。"
                '请先使用 bsk_session(action="sync", save_full=...) 或 bsk_plan(save_full=...) 保存观察文件后再用 view 查看。'
            ),
            code="invalid_params",
            reason="local_file_error",
        )
    return resolved


def prepare_video_path(
    filename: str,
    *,
    session_key: str,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在 ``<data_dir>/videos/`` 下生成 MP4 导出路径。"""
    base = resolve_data_dir(data_dir, logger)
    vid_root = (base / VIDEO_DIR_NAME).resolve()
    vid_root.mkdir(parents=True, exist_ok=True)
    safe_sess = sanitize_session_id(session_key or "default")
    safe_name = _safe_filename(
        filename or f"video-{safe_sess}-{int(time.time() * 1000)}.mp4",
        fallback_prefix=f"video-{safe_sess}",
        default_ext=".mp4",
    )
    return _ensure_contained(vid_root / safe_name, vid_root, what="录屏文件")


def prepare_trace_dir(
    name: str,
    *,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在 ``<data_dir>/traces/`` 下生成用户录制输出目录。"""
    base = resolve_data_dir(data_dir, logger)
    trace_root = (base / TRACE_DIR_NAME).resolve()
    trace_root.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_filename(
        name or f"trace-{int(time.time() * 1000)}",
        fallback_prefix="trace",
    )
    target = _ensure_contained(trace_root / safe_name, trace_root, what="录制目录")
    target.mkdir(parents=True, exist_ok=True)
    return target


def prepare_diagnostics_path(
    filename: str = "",
    *,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在 ``<data_dir>/diagnostics/`` 下生成脱敏诊断包（``.zip``）安全落盘路径。"""
    base = resolve_data_dir(data_dir, logger)
    diag_root = (base / DIAGNOSTICS_DIR_NAME).resolve()
    diag_root.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_filename(
        filename or f"diagnostics-{int(time.time() * 1000)}.zip",
        fallback_prefix="diagnostics",
        default_ext=".zip",
    )
    if not safe_name.lower().endswith(".zip"):
        safe_name = f"{safe_name}.zip"
    return _ensure_contained(diag_root / safe_name, diag_root, what="诊断包")


def prepare_recipe_path(
    name: str = "",
    *,
    ext: str = ".json",
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在 ``<data_dir>/recipes/`` 下生成配方文件路径（防双扩展名与路径穿越）。"""
    base = resolve_data_dir(data_dir, logger)
    recipe_root = (base / RECIPE_DIR_NAME).resolve()
    recipe_root.mkdir(parents=True, exist_ok=True)
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    if clean_ext.lower() not in (".json", ".yaml", ".yml"):
        clean_ext = ".json"
    raw_name = (name or "").strip()
    if raw_name and not raw_name.lower().endswith(clean_ext.lower()):
        raw_name = f"{raw_name}{clean_ext}"
    safe_name = _safe_filename(
        raw_name or f"recipe-{int(time.time() * 1000)}{clean_ext}",
        fallback_prefix="recipe",
        default_ext=clean_ext,
    )
    return _ensure_contained(recipe_root / safe_name, recipe_root, what="配方文件")


def prepare_recipe_staging_path(
    name: str = "",
    *,
    ext: str = ".json",
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """在 ``<data_dir>/recipes/.staging/`` 下生成唯一临时配方暂存路径（绝不覆写用户同名配方）。"""
    base = resolve_data_dir(data_dir, logger)
    recipe_root = (base / RECIPE_DIR_NAME).resolve()
    staging_root = _ensure_contained(
        recipe_root / ".staging", recipe_root, what="配方暂存目录"
    )
    staging_root.mkdir(parents=True, exist_ok=True)
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    if clean_ext.lower() not in (".json", ".yaml", ".yml"):
        clean_ext = ".json"
    raw_stem = (name or "").strip()
    for suffix in (".json", ".yaml", ".yml"):
        if raw_stem.lower().endswith(suffix):
            raw_stem = raw_stem[: -len(suffix)]
            break
    unique_raw = f"{raw_stem or 'recipe'}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}{clean_ext}"
    safe_name = _safe_filename(
        unique_raw,
        fallback_prefix="recipe",
        default_ext=clean_ext,
    )
    return _ensure_contained(staging_root / safe_name, recipe_root, what="配方暂存文件")


def resolve_recipe_file(
    file_ref: str,
    *,
    data_dir: str = "",
    logger: LoggerLike | None = None,
) -> Path:
    """解析待保存的配方文件，严格限制在 ``<data_dir>/recipes/`` 内防止任意文件读取。"""
    raw = (file_ref or "").strip()
    if not raw:
        raise BskError(
            "recipe save 缺少配方文件路径",
            friendly="保存配方时请提供 recipe 文档对象，或提供位于插件 recipes 目录内的 file 文件名。",
            code="invalid_params",
        )
    base = resolve_data_dir(data_dir, logger)
    recipe_root = (base / RECIPE_DIR_NAME).resolve()
    recipe_root.mkdir(parents=True, exist_ok=True)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = recipe_root / candidate
    resolved = _ensure_contained(candidate, recipe_root, what="配方文件")
    if not resolved.is_file():
        raise BskError(
            f"找不到配方文件：{resolved}",
            friendly=(
                f"找不到配方文件「{resolved.name}」。"
                "请直接通过 recipe 参数传入已审核的配方 JSON 对象，或先将配方文件放入插件 recipes 目录。"
            ),
            code="invalid_params",
            reason="local_file_error",
        )
    return resolved
