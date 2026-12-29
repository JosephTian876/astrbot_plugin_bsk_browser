"""``bsk observe`` / ``sync`` / ``open`` 输出的 VOM v1、VOM v2 与 ``@vom-diff 1`` 解析。

兼容三种页面表示：

1. **VOM v1 / v2 全量树**（``@vom 1`` / ``@vom 2``）：
   包含 ``@view``、``@layers``、可选 ``[state ... obs=oN url="..."]`` 紧凑头、
   ``RootWebArea "..."``、正文节点以及 ``@eN role "name" [→ target] [field: "..."] [ctx: ...]``；
2. **VOM 增量文本补丁**（``@vom-diff 1``）：
   bsk 0.7.x 同页 ``sync --compact`` / ``plan`` 返回的增量差异，保留 ``+``/``-``/上下文行
   与新增/变更的可交互元素，不再整页重发、也不误报"没有可交互元素"；
3. **无变化紧凑回执**（``unchanged``）：
   原样给出简短状态提示，节省上下文 token。

本模块是纯函数集合：没有 IO、没有全局可变状态、不 import astrbot，
所有输入均视为不可信外部数据，畸形输入一律优雅降级，绝不抛异常。
"""

from __future__ import annotations

import re

from .models import PageObservation, PageRef

__all__ = [
    "is_vom_diff",
    "is_vom_v2",
    "parse_observation",
    "parse_state_header",
    "parse_vom_text",
    "render_native_vom",
    "summarize",
]


# ---------------------------------------------------------------------------
# 解析上限：防止畸形的超长输入把 CPU / 内存吃光
# ---------------------------------------------------------------------------

MAX_TEXT_CHARS = 1_000_000
"""单个 VOM 文本最多解析这么多字符，超出部分直接丢弃。"""

MAX_LINES = 20_000
"""最多扫描这么多行，防止病态输入拖慢解析。"""

MAX_REFS = 500
"""最多收集这么多元素。真实页面通常只有几十个。"""

MAX_TITLE_CHARS = 300
MAX_NAME_CHARS = 200
MAX_TARGET_CHARS = 200
MAX_LINE_CHARS = 400
"""摘要里单行正文的最大长度。"""

MAX_REFS_SHOWN = 40
"""旧版摘要模式（legacy_summary）里最多列出多少个元素；原生透传模式不截断元素数量。"""

DEFAULT_SUMMARY_CHARS = 8000
"""页面渲染的默认字符上限（VOM v2 原生模式下传入 0 表示不二次截断，信任 bsk 原生预算）。"""

TRUNCATION_NOTE = "……（页面内容过长，已截断）"


# ---------------------------------------------------------------------------
# 正则
# ---------------------------------------------------------------------------

# 视口：@view 910x604。分隔符宽容一点，兼容大写的 X 与全角乘号。
_RE_VIEW = re.compile(r"@view\s+(\d+)\s*[xX\u00d7]\s*(\d+)")

# 紧凑状态头：[state ... obs=o3 url="https://example.com" title="..."]
_RE_STATE_HEADER = re.compile(r"^\s*\[state\b(?P<body>[^\]]*)\]\s*$")
_RE_STATE_OBS = re.compile(r"\bobs=([^\s\]]+)")
_RE_STATE_URL = re.compile(r'\burl="((?:[^"\\]|\\.)*)"')
_RE_STATE_TITLE = re.compile(r'\btitle="((?:[^"\\]|\\.)*)"')

# 元素行（兼容 VOM v1/v2 及 @vom-diff 1 中以 +/- 开头的新增/删除行）
_RE_ELEMENT = re.compile(
    r"^\s*(?:[+-]\s*)?@(?P<ref>e\d+)\b"
    r"(?:\s+(?P<role>[A-Za-z][A-Za-z0-9_-]*))?"
    r"\s*(?P<tail>.*)$"
)

# tail 的基础形态 + VOM v2 多方括号注解（[→ host] / [field: "..."] / [ctx: ...]）
_RE_NAME_TARGET = re.compile(r'^"(?P<name>.*)"\s*\[(?P<target>[^\[\]]*)\]\s*$')
_RE_NAME_ONLY = re.compile(r'^"(?P<name>.*)"\s*$')
_RE_NAME_ESCAPED = re.compile(r'^"(?P<name>(?:[^"\\]|\\.)*)"(?P<rest>.*)$')
_RE_BRACKET_TAG = re.compile(r"\[([^\[\]]*)\]")

# 层声明行，如 "L1 page"（正文按行判断前会先 strip）
_RE_LAYER = re.compile(r"^L\d+\b")

# 标题兜底：万一 RootWebArea 那行前面混进了别的前缀（格式变化），
# 用全文搜索再捞一次。只在逐行严格匹配失败后才用。
_RE_ROOT_FALLBACK = re.compile(r'RootWebArea\s+"((?:[^"\\]|\\.)*)"')

# 元素行开头的 @eN，用于从正文里剔除元素行
_RE_ELEMENT_PREFIX = re.compile(r"^@e\d+\b")

# 取一行里第一个完整引号对的内容（转义感知），用于抽取正文
_RE_FIRST_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')

# target 前缀里的箭头符号，剥掉后才是干净的目标（→ iana.org → iana.org）
_TARGET_ARROW_CHARS = "\u2192\u27f6\u2794\u279c\u27a1\u21d2>-\u2013\u2014 \t"

# JSON 风格转义表
_ESCAPE_MAP = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
}


# ---------------------------------------------------------------------------
# 文本清洗小工具
# ---------------------------------------------------------------------------


def _sanitize(value: str) -> str:
    """把无法编码成 UTF-8 的字符换成 U+FFFD。"""
    if not value:
        return value
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return "".join(
            "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value
        )
    return value


def _unescape(value: str) -> str:
    """还原 JSON 风格的反斜杠转义。"""
    if "\\" not in value:
        return value

    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue

        nxt = value[i + 1]
        if nxt in _ESCAPE_MAP:
            out.append(_ESCAPE_MAP[nxt])
            i += 2
        elif nxt == "u":
            hex4 = value[i + 2 : i + 6]
            try:
                out.append(chr(int(hex4, 16)))
                i += 6
            except ValueError:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _finalize(value: str, limit: int) -> str:
    """解析出来的文本片段的统一出口：反转义 → 清洗 → 限长。"""
    out = _sanitize(_unescape(value))
    if limit > 0 and len(out) > limit:
        out = out[:limit] + "…"
    return out


def _take_quoted(value: str) -> str:
    """从一段以引号开头的文本里取出引号内的内容。"""
    if not value.startswith('"'):
        return ""

    m = _RE_NAME_ONLY.match(value)
    if m:
        return m.group("name")

    m = _RE_NAME_ESCAPED.match(value)
    if m:
        return m.group("name")

    return value[1:]


def _first_quoted_or_raw(line: str) -> str:
    """取一行里第一对引号的内容；没有引号就返回整行。"""
    m = _RE_FIRST_QUOTED.search(line)
    if m:
        return m.group(1)
    return line


def _clean_target(raw: str) -> str:
    """把 ``[→ iana.org]`` 里的 ``→ iana.org`` 洗成 ``iana.org``。"""
    return raw.lstrip(_TARGET_ARROW_CHARS).strip()


def _parse_bracket_tags(rest: str) -> tuple[str, str, str]:
    """解析尾部的方括号注解集合，返回 ``(target, field_label, context)``。

    支持：
    - ``[→ iana.org]`` / ``[-> example.com]`` → ``target``
    - ``[field: "Email"]`` / ``[field: Email]`` → ``field_label``
    - ``[ctx: row=2]`` / ``[ctx: ...]`` → ``context``
    - 其他单一方括号值（如无箭头的跳转目标）→ 保留给 ``target``
    """
    target = ""
    field_label = ""
    context = ""
    for m in _RE_BRACKET_TAG.finditer(rest):
        inner = m.group(1).strip()
        if not inner:
            continue
        low = inner.lower()
        if low.startswith("field:"):
            val = inner[len("field:") :].strip()
            if val.startswith('"'):
                val = _take_quoted(val)
            field_label = val
        elif low.startswith("ctx:"):
            val = inner[len("ctx:") :].strip()
            if val.startswith('"'):
                val = _take_quoted(val)
            context = val
        elif not target:
            target = _clean_target(inner)
    return target, field_label, context


def _parse_element_line(line: str) -> PageRef | None:
    """解析一行元素声明（兼容 VOM v1/v2），失败返回 None（不抛异常）。"""
    m = _RE_ELEMENT.match(line)
    if not m:
        return None

    ref = m.group("ref") or ""
    if not ref:
        return None

    role = m.group("role") or ""
    tail = m.group("tail") or ""

    name = ""
    target = ""
    field_label = ""
    context = ""

    # 优先检测带多方括号的 VOM v2 形态，同时兼容名字含裸引号的 VOM v1 形态。
    if tail.startswith('"'):
        # 若整行以单个方括号收尾且中间无额外方括号，优先走 VOM v1 兼容路径（支持名字内含裸引号）。
        mt = _RE_NAME_TARGET.match(tail)
        if mt and "[" not in mt.group("name"):
            name = mt.group("name")
            target, field_label, context = _parse_bracket_tags(f"[{mt.group('target')}]")
        else:
            me = _RE_NAME_ESCAPED.match(tail)
            if me and me.group("rest").strip().startswith("["):
                name = me.group("name")
                target, field_label, context = _parse_bracket_tags(me.group("rest"))
            else:
                name = _take_quoted(tail)
    elif "[" in tail:
        prefix, bracket_rest = tail.split("[", 1)
        name = prefix.strip()
        target, field_label, context = _parse_bracket_tags("[" + bracket_rest)
    else:
        name = tail.strip()

    return PageRef(
        ref=ref,
        role=_finalize(role, MAX_NAME_CHARS),
        name=_finalize(name, MAX_NAME_CHARS),
        target=_finalize(target, MAX_TARGET_CHARS),
        field_label=_finalize(field_label, MAX_NAME_CHARS),
        context=_finalize(context, MAX_NAME_CHARS),
    )


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def is_vom_diff(text: str) -> bool:
    """判断文本是否为 bsk 0.7.x 的 ``@vom-diff 1`` 增量补丁。"""
    if not isinstance(text, str) or not text:
        return False
    for line in text[:4096].splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("@vom-diff"):
            return True
        if stripped.startswith("@vom "):
            return False
        if not stripped.startswith("[state"):
            return False
    return False


def is_vom_v2(text: str) -> bool:
    """判断文本是否为 bsk 0.7.x 原生 VOM v2 树（``@vom 2`` 或带 ``[state ...]`` 的紧凑树）。"""
    if not isinstance(text, str) or not text:
        return False
    saw_state = False
    for line in text[:4096].splitlines()[:12]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("@vom-diff"):
            return False
        if stripped.startswith("@vom "):
            parts = stripped.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) >= 2
            return False
        if _RE_STATE_HEADER.match(stripped):
            saw_state = True
            continue
        break
    return saw_state


def parse_state_header(text: str) -> dict[str, str]:
    """解析 VOM v2 / 紧凑输出顶部的 ``[state ... obs=oN url="..."]`` 状态头。"""
    if not isinstance(text, str) or not text:
        return {}
    for line in text[:4096].splitlines()[:10]:
        m = _RE_STATE_HEADER.match(line)
        if not m:
            continue
        body = m.group("body") or ""
        info: dict[str, str] = {}
        mo = _RE_STATE_OBS.search(body)
        if mo:
            info["obs"] = mo.group(1).strip()
        mu = _RE_STATE_URL.search(body)
        if mu:
            info["url"] = _finalize(mu.group(1), MAX_TITLE_CHARS)
        mt = _RE_STATE_TITLE.search(body)
        if mt:
            info["title"] = _finalize(mt.group(1), MAX_TITLE_CHARS)
        return info
    return {}


def parse_vom_text(text: str) -> tuple[str, list[PageRef], tuple[int, int] | None]:
    """解析 VOM 文本树（兼容 VOM v1、VOM v2 与 ``@vom-diff 1``）。

    Args:
        text: ``observe`` / ``sync`` / ``open`` 返回的 ``text`` 字段原文。

    Returns:
        三元组 ``(标题, 元素列表, 视口尺寸)``。
    """
    if not isinstance(text, str) or not text:
        return "", [], None

    text = text[:MAX_TEXT_CHARS]

    title = ""
    viewport: tuple[int, int] | None = None
    refs: list[PageRef] = []
    seen_refs: set[str] = set()

    state_meta = parse_state_header(text)
    if state_meta.get("title"):
        title = state_meta["title"]

    for line_no, line in enumerate(text.splitlines()):
        if line_no >= MAX_LINES:
            break
        if not line.strip():
            continue

        # 1) 视口：只在还没拿到时找一次
        if viewport is None:
            mv = _RE_VIEW.search(line)
            if mv:
                width, height = int(mv.group(1)), int(mv.group(2))
                if width > 0 and height > 0:
                    viewport = (width, height)

        # 2) 标题：拿第一个非空的 RootWebArea。
        stripped_line = line.lstrip()
        if not title and stripped_line.startswith("RootWebArea"):
            candidate = _take_quoted(stripped_line[len("RootWebArea") :].lstrip())
            if candidate:
                title = _finalize(candidate, MAX_TITLE_CHARS)

        # 3) 元素：@eN 必须出现在行首（允许前导缩进，或 @vom-diff 的 +/- 前缀）。
        #    删除行（以 '-' 开头）不再作为当前有效可交互元素收集。
        if len(refs) < MAX_REFS and not stripped_line.startswith("-"):
            ref = _parse_element_line(line)
            if ref is not None and ref.ref not in seen_refs:
                seen_refs.add(ref.ref)
                refs.append(ref)

    # 4) 标题兜底：逐行没找到时再全文捞一次
    if not title:
        mf = _RE_ROOT_FALLBACK.search(text)
        if mf:
            title = _finalize(mf.group(1), MAX_TITLE_CHARS)

    return title, refs, viewport


def parse_observation(raw_json: dict) -> PageObservation:
    """把 ``observe`` / ``sync`` / ``open`` 的原始 dict 解析成 :class:`PageObservation`。"""
    observation = PageObservation.from_json(raw_json)

    if not isinstance(observation.text, str):
        observation.text = ""
    title, refs, viewport = parse_vom_text(observation.text)
    state_meta = parse_state_header(observation.text)

    observation.title = title or observation.title
    if not observation.url and state_meta.get("url"):
        observation.url = state_meta["url"]
    if not observation.observation_id and state_meta.get("obs"):
        observation.observation_id = state_meta["obs"]
    observation.is_diff = observation.is_diff or is_vom_diff(observation.text)
    observation.refs = refs
    observation.viewport = viewport

    declared = observation.ref_count if isinstance(observation.ref_count, int) else 0
    observation.ref_count = max(declared, len(refs))

    return observation


def _extract_text_lines(text: str) -> list[str]:
    """从 VOM 文本里抽出"给人看的正文行"。"""
    if not isinstance(text, str) or not text:
        return []

    out: list[str] = []
    previous = ""
    for line in text[:MAX_TEXT_CHARS].splitlines()[:MAX_LINES]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("@vom", "@view", "@layers")):
            continue
        if _RE_STATE_HEADER.match(stripped):
            continue
        if _RE_LAYER.match(stripped):
            continue
        if stripped.startswith("RootWebArea"):
            continue
        if _RE_ELEMENT_PREFIX.match(stripped):
            continue

        content = _finalize(_first_quoted_or_raw(stripped), MAX_LINE_CHARS)
        if not content or content == previous:
            continue
        out.append(content)
        previous = content
    return out


def _format_ref_line(ref: PageRef) -> str:
    """渲染单个可交互元素行（包含 VOM v2 的 field/ctx 提示）。"""
    role = ref.role or "未知角色"
    extras: list[str] = []
    if ref.field_label:
        extras.append(f"[field: {ref.field_label}]")
    if ref.context:
        extras.append(f"[ctx: {ref.context}]")
    if ref.target:
        extras.append(f"→ {ref.target}")
    suffix = ("  " + " ".join(extras)) if extras else ""
    return f'  @{ref.ref} {role} "{ref.name}"{suffix}'


def _summarize_vom_diff(
    text: str,
    title: str,
    refs: list[PageRef],
    *,
    limit: int,
) -> str:
    """把 ``@vom-diff 1`` 增量补丁紧凑呈现给模型，不丢弃增删行。"""
    state_meta = parse_state_header(text)
    header_lines: list[str] = ["增量变化（@vom-diff 1，其余未变部分沿用上一次页面内容）："]
    if title:
        header_lines.append(f"标题：{title}")
    if state_meta.get("url"):
        header_lines.append(f"地址：{state_meta['url']}")
    if state_meta.get("obs"):
        header_lines.append(f"观察版本：{state_meta['obs']}")
    if refs:
        header_lines.append(f"本次增量涉及的可交互元素（{len(refs)} 个）：")
        for ref in refs[:MAX_REFS_SHOWN]:
            header_lines.append(_format_ref_line(ref))

    header = "\n".join(header_lines)
    budget = limit - len(header) - len(TRUNCATION_NOTE) - 2
    diff_lines: list[str] = []
    used = 0
    truncated = False
    for raw_line in text[:MAX_TEXT_CHARS].splitlines()[:MAX_LINES]:
        stripped = raw_line.rstrip()
        if not stripped or stripped.strip().startswith("@vom-diff") or _RE_STATE_HEADER.match(stripped):
            continue
        safe = _finalize(stripped, MAX_LINE_CHARS)
        cost = len(safe) + 1
        if used + cost > budget:
            truncated = True
            break
        diff_lines.append(safe)
        used += cost

    result = header
    if diff_lines:
        result += "\n\n" + "\n".join(diff_lines)
    if truncated:
        result += "\n" + TRUNCATION_NOTE
    if len(result) > limit:
        result = result[:limit]
    return result


def render_native_vom(
    text: str,
    title: str = "",
    *,
    max_chars: int = 0,
) -> str:
    """原生透传 bsk 0.7.x 的 VOM v2 / ``@vom-diff 1`` 文本。

    保留完整的树状缩进、``[state ...]`` 紧凑头、全部 ``@eN`` 元素（不按 40 个截断）、
    ``[field: ...]`` / ``[ctx: ...]`` 注解以及尾部 ``bsk`` 恢复提示：
    - ``max_chars <= 0``：不做插件侧二次截断，直接信任 bsk 自身 4–6 KiB 紧凑预算
      （仅保留 ``MAX_TEXT_CHARS`` 防止畸形超大载荷拖垮内存）；
    - ``max_chars > 0``：仅在原文超出 ``max_chars`` 时做整行温和截断，确保不超预算。
    """
    if not isinstance(text, str):
        text = ""
    if title is None:
        title = ""
    elif not isinstance(title, str):
        title = str(title)
    safe_title = _sanitize(title).strip()

    cleaned_lines = [
        _sanitize(raw_line).rstrip()
        for raw_line in text[:MAX_TEXT_CHARS].splitlines()[:MAX_LINES]
    ]
    # 去掉首尾多余空行，同时完整保留树内缩进。
    while cleaned_lines and not cleaned_lines[0]:
        cleaned_lines.pop(0)
    while cleaned_lines and not cleaned_lines[-1]:
        cleaned_lines.pop()

    if not cleaned_lines:
        return f"标题：{safe_title}" if safe_title else ""

    rendered = "\n".join(cleaned_lines)

    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0 or len(rendered) <= limit:
        return rendered

    # 超出显式上限时按整行截断；若空间充足且尾部有 bsk 恢复提示行（[hint/view/save...]），尽量保留。
    note_cost = len(TRUNCATION_NOTE) + 1
    if limit <= note_cost:
        return rendered[:limit]

    tail_hints: list[str] = []
    idx = len(cleaned_lines) - 1
    while idx >= 0 and len(tail_hints) < 3 and _is_vom_tail_hint(cleaned_lines[idx]):
        tail_hints.append(cleaned_lines[idx])
        idx -= 1
    tail_hints.reverse()
    body_lines = cleaned_lines[: len(cleaned_lines) - len(tail_hints)] if tail_hints else cleaned_lines

    tail_block = ""
    min_body_room = len(body_lines[0]) if body_lines else 0
    if tail_hints:
        full_tail = "\n".join(tail_hints)
        if limit - note_cost - (len(full_tail) + 1) >= min_body_room:
            tail_block = full_tail
        elif len(tail_hints) > 1:
            last_hint = tail_hints[-1]
            if limit - note_cost - (len(last_hint) + 1) >= min_body_room:
                tail_block = last_hint

    tail_cost = (len(tail_block) + 1) if tail_block else 0
    budget = limit - note_cost - tail_cost
    kept: list[str] = []
    used = 0
    for line in body_lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > budget:
            break
        kept.append(line)
        used += cost

    suffix = TRUNCATION_NOTE + (f"\n{tail_block}" if tail_block else "")
    if not kept:
        out = rendered[: max(0, budget)] + "\n" + suffix
    else:
        out = "\n".join(kept) + "\n" + suffix
    return out[:limit] if len(out) > limit else out


def _is_vom_tail_hint(line: str) -> bool:
    """判断是否为 bsk VOM v2 尾部恢复提示行（如 ``[hint: ...]`` / ``bsk view ...``）。"""
    stripped = line.strip()
    if not stripped:
        return False
    lower = stripped.lower()
    if stripped.startswith("[") and any(
        lower.startswith(prefix)
        for prefix in ("[hint", "[view", "[save", "[more", "[next", "[tip", "[note", "[truncated")
    ):
        return True
    return "bsk view" in lower or "bsk sync --" in lower


def summarize(
    text: str,
    title: str,
    refs: list[PageRef],
    *,
    max_chars: int = DEFAULT_SUMMARY_CHARS,
    mode: str = "legacy_summary",
) -> str:
    """生成给 LLM 看的页面文本（支持 VOM v2 原生透传与旧版中文摘要两种模式）。

    Args:
        text: ``observe`` / ``sync`` / ``open`` 的原始 VOM 文本。
        title: 页面标题。
        refs: 解析出的可交互元素列表。
        max_chars: 字符上限。``legacy_summary`` 模式下 ``<= 0`` 返回空串；
            ``native`` 模式下 ``<= 0`` 表示不二次截断、完全信任 bsk 原生预算。
        mode: ``"legacy_summary"``（默认，保持历史直接调用兼容）、
            ``"native"``（始终原生透传）或 ``"auto"``（VOM v2 / ``@vom-diff`` 走原生透传，VOM v1 走摘要）。
    """
    norm_mode = (mode or "legacy_summary").strip().lower()
    if norm_mode == "native" or (
        norm_mode == "auto" and (is_vom_v2(text) or is_vom_diff(text))
    ):
        try:
            native_limit = int(max_chars)
        except (TypeError, ValueError):
            native_limit = DEFAULT_SUMMARY_CHARS
        return render_native_vom(text, title, max_chars=max(0, native_limit))

    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = DEFAULT_SUMMARY_CHARS
    if limit <= 0:
        return ""

    if not isinstance(text, str):
        text = ""
    if title is None:
        title = ""
    elif not isinstance(title, str):
        title = str(title)
    title = _sanitize(title).strip()

    if not isinstance(refs, (list, tuple)):
        refs = []
    safe_refs = [r for r in refs if isinstance(r, PageRef)]

    # @vom-diff 1 走增量摘要分支，避免把 diff 误压成"没有发现可交互元素"。
    if is_vom_diff(text):
        return _summarize_vom_diff(text, title, safe_refs, limit=limit)

    state_meta = parse_state_header(text)

    # --- 头部：标题 / 地址 / 视口 / 元素清单 ---
    header_lines: list[str] = []
    if title:
        header_lines.append(f"标题：{title}")
    if state_meta.get("url"):
        header_lines.append(f"地址：{state_meta['url']}")
    if state_meta.get("obs"):
        header_lines.append(f"观察版本：{state_meta['obs']}")

    mv = _RE_VIEW.search(text) if text else None
    if mv:
        header_lines.append(f"视口：{mv.group(1)}x{mv.group(2)}（CSS px）")

    if safe_refs:
        header_lines.append(f"可交互元素（共 {len(safe_refs)} 个，用 @ref 引用）：")
        for ref in safe_refs[:MAX_REFS_SHOWN]:
            header_lines.append(_format_ref_line(ref))
        hidden = len(safe_refs) - MAX_REFS_SHOWN
        if hidden > 0:
            header_lines.append(f"  ……还有 {hidden} 个元素未列出")
    else:
        header_lines.append("没有发现可交互元素（页面上没有可点击或可输入的东西）。")

    header = "\n".join(header_lines)

    # --- 正文：按行填充，塞不下就停 ---
    budget = limit - len(header) - len(TRUNCATION_NOTE) - 2
    body: list[str] = []
    used = 0
    truncated = False
    for line in _extract_text_lines(text):
        cost = len(line) + 1
        if used + cost > budget:
            truncated = True
            break
        body.append(line)
        used += cost

    result = header
    if body:
        result += "\n\n" + "\n".join(body)
    if truncated:
        result += "\n" + TRUNCATION_NOTE

    if len(result) > limit:
        result = result[:limit]
    return result
