"""Safe partitioning of large sources into syntactically bounded blocks.

The partitioner never truncates a source. It only cuts on boundaries that are
guaranteed not to be inside a string, comment, template literal, regex literal
or balanced block. When no such boundary exists (or the source is syntactically
broken in a way that makes boundary detection unsafe), the result is marked
``unsplittable`` so the caller can report an explicit incomplete analysis.
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

#: Per-language hard capacity ``(lines, bytes)``. The settings can lower/raise
#: these values, but the defaults are documented here so every language has an
#: explicit limit instead of an implicit one.
LANGUAGE_HARD_LIMITS: Mapping[str, tuple[int, int]] = {
    "python": (12_000, 600_000),
    "advpl": (12_000, 600_000),
    "javascript": (12_000, 600_000),
    "html": (12_000, 600_000),
    "css": (12_000, 600_000),
}

#: Languages that stay whole-file until the hard limit. Python needs the whole
#: AST for name resolution; HTML/CSS are linear and split only above hard.
WHOLE_FILE_UNTIL_HARD: frozenset[str] = frozenset({"python", "html", "css"})

_HTML_VOID_TAGS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_HTML_RAW_TEXT_RE = re.compile(
    r"(?P<open><(?P<tag>script|style)\b[^>]*>)"
    r"(?P<body>.*?)"
    r"(?P<close></(?P=tag)\s*>)",
    re.DOTALL | re.IGNORECASE,
)

_HTML_TAG_RE = re.compile(
    r"<!--.*?-->"
    r"|<!\[CDATA\[.*?\]\]>"
    r"|<![^>]*>"
    r"|<\?[^>]*\?>"
    r"|</\s*(?P<close>[A-Za-z][\w:-]*)[^>]*>"
    r"|<\s*(?P<open>[A-Za-z][\w:-]*)"
    r"(?:[^>\"']|\"[^\"]*\"|'[^']*')*?(?P<slash>/?)>",
    re.DOTALL | re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PartitionLimits:
    """Thresholds used to decide whether and where to split a source."""

    split_lines: int = 4_000
    split_bytes: int = 150_000
    hard_lines: int = 12_000
    hard_bytes: int = 600_000
    chunk_target_lines: int = 4_000


@dataclass(frozen=True, slots=True)
class SourceChunk:
    """One partition with global 1-based line and character offsets."""

    index: int
    start_line: int
    end_line: int
    start_offset: int
    end_offset: int
    text: str


@dataclass(frozen=True, slots=True)
class PartitionResult:
    """Outcome of partitioning one source."""

    language: str
    chunks: tuple[SourceChunk, ...]
    split: bool = False
    unsplittable: bool = False
    reason: str | None = None
    line_count: int = 0
    byte_count: int = 0


def line_count(source: str) -> int:
    """Return the number of logical lines (a trailing newline adds none)."""
    if not source:
        return 0
    return source.count("\n") + (0 if source.endswith("\n") else 1)


def limits_for(language: str, settings: Any | None = None) -> PartitionLimits:
    """Return the effective partition limits for ``language``."""
    normalized = str(language).strip().lower()
    default_hard_lines, default_hard_bytes = LANGUAGE_HARD_LIMITS.get(
        normalized,
        (12_000, 600_000),
    )
    if settings is None:
        try:
            from app.core.config import get_settings

            settings = get_settings()
        except Exception:  # pragma: no cover - settings always importable in app
            settings = None

    hard_lines = int(
        getattr(settings, "analysis_hard_lines", default_hard_lines)
        or default_hard_lines
    )
    hard_bytes = int(
        getattr(settings, "analysis_hard_bytes", default_hard_bytes)
        or default_hard_bytes
    )
    chunk_target = int(
        getattr(settings, "analysis_chunk_target_lines", 4_000) or 4_000
    )
    split_lines = int(getattr(settings, "analysis_split_lines", 4_000) or 4_000)
    split_bytes = int(
        getattr(settings, "analysis_split_bytes", 150_000) or 150_000
    )
    if normalized in WHOLE_FILE_UNTIL_HARD:
        split_lines = hard_lines
        split_bytes = hard_bytes
    return PartitionLimits(
        split_lines=max(1, split_lines),
        split_bytes=max(1, split_bytes),
        hard_lines=max(1, hard_lines),
        hard_bytes=max(1, hard_bytes),
        chunk_target_lines=max(1, chunk_target),
    )


def should_split(
    source: str,
    language: str,
    limits: PartitionLimits | None = None,
) -> bool:
    """Return whether ``source`` exceeds the soft or hard partition bound."""
    effective = limits or limits_for(language)
    lines = line_count(source)
    size = len(source.encode("utf-8"))
    if lines > effective.hard_lines or size > effective.hard_bytes:
        return True
    return lines > effective.split_lines or size > effective.split_bytes


def partition_source(
    source: str,
    language: str,
    limits: PartitionLimits | None = None,
) -> PartitionResult:
    """Partition ``source`` into safe chunks, never truncating it."""
    normalized = str(language).strip().lower()
    effective = limits or limits_for(normalized)
    lines = line_count(source)
    size = len(source.encode("utf-8"))

    if not should_split(source, normalized, effective):
        return PartitionResult(
            language=normalized,
            chunks=(_whole_chunk(source),),
            split=False,
            line_count=lines,
            byte_count=size,
        )

    splitter = {
        "python": _split_python,
        "advpl": _split_advpl,
        "javascript": _split_javascript,
        "html": _split_html,
        "css": _split_css,
    }.get(normalized)
    if splitter is None:
        return PartitionResult(
            language=normalized,
            chunks=(_whole_chunk(source),),
            split=False,
            unsplittable=True,
            reason=f"no partitioner for language {normalized!r}",
            line_count=lines,
            byte_count=size,
        )

    boundaries, reason = splitter(source, effective)
    if reason is not None:
        return PartitionResult(
            language=normalized,
            chunks=(_whole_chunk(source),),
            split=False,
            unsplittable=True,
            reason=reason,
            line_count=lines,
            byte_count=size,
        )

    chunks = _chunks_from_boundaries(source, boundaries)
    if len(chunks) <= 1:
        return PartitionResult(
            language=normalized,
            chunks=(_whole_chunk(source),),
            split=False,
            unsplittable=True,
            reason="no safe syntactic boundary was found",
            line_count=lines,
            byte_count=size,
        )
    return PartitionResult(
        language=normalized,
        chunks=tuple(chunks),
        split=True,
        line_count=lines,
        byte_count=size,
    )


def _whole_chunk(source: str) -> SourceChunk:
    lines = line_count(source)
    return SourceChunk(
        index=0,
        start_line=1,
        end_line=lines,
        start_offset=0,
        end_offset=len(source),
        text=source,
    )


def _line_of(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def _chunks_from_boundaries(
    source: str,
    boundaries: Iterable[int],
) -> list[SourceChunk]:
    """Build chunks from 1-based start lines and preserve all source bytes."""
    lines = source.splitlines(keepends=True)
    if not lines:
        return []
    starts = [1]
    starts.extend(
        sorted(
            {
                int(boundary)
                for boundary in boundaries
                if 1 < int(boundary) <= len(lines)
            }
        )
    )

    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    chunks: list[SourceChunk] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] - 1 if index + 1 < len(starts) else len(lines)
        if end < start:
            continue
        chunks.append(
            SourceChunk(
                index=index,
                start_line=start,
                end_line=end,
                start_offset=offsets[start - 1],
                end_offset=offsets[end],
                text="".join(lines[start - 1 : end]),
            )
        )
    return chunks


# ---------------------------------------------------------------------------
# Python: whole AST until hard, then top-level statement boundaries.
# ---------------------------------------------------------------------------


def _split_python(
    source: str,
    limits: PartitionLimits,
) -> tuple[list[int], str | None]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [], (
            "python syntax error"
            + (f" at line {exc.lineno}" if exc.lineno else "")
            + " prevents a safe top-level split"
        )
    except (ValueError, TypeError) as exc:
        return [], f"python source could not be parsed ({type(exc).__name__})"

    if not tree.body:
        return [], "python source has no top-level statement boundary"

    total_lines = line_count(source)
    boundaries: list[int] = []
    current_start = 1
    for node in tree.body:
        end_line = getattr(node, "end_lineno", None) or getattr(node, "lineno", 0)
        if not isinstance(end_line, int) or end_line < current_start:
            continue
        if (
            end_line - current_start + 1 >= limits.chunk_target_lines
            and end_line < total_lines
        ):
            boundary = end_line + 1
            boundaries.append(boundary)
            current_start = boundary
    if not boundaries:
        return [], "python source has no top-level statement boundary"
    return boundaries, None


# ---------------------------------------------------------------------------
# ADVPL: Function/UserFunction headers.
# ---------------------------------------------------------------------------


def _split_advpl(
    source: str,
    limits: PartitionLimits,
) -> tuple[list[int], str | None]:
    from app.languages.validators.advpl import (
        _FUNCTION_RE,
        _blank_preprocessor_lines,
        _mask_source,
    )

    masked, unterminated = _mask_source(source, mask_strings=True)
    if unterminated:
        line, _column = unterminated[0]
        return [], f"unterminated string at line {line} prevents a safe split"
    if not _delimiters_balanced(_blank_preprocessor_lines(masked)):
        return [], "unbalanced delimiter prevents a safe split"

    function_starts = sorted(
        {
            _line_of(masked, match.start())
            for match in _FUNCTION_RE.finditer(masked)
        }
    )
    if not function_starts:
        return [], "no Function/UserFunction boundary was found"

    total_lines = line_count(source)
    boundaries: list[int] = []
    current_start = 1
    for line in function_starts:
        if line <= 1:
            continue
        if line - current_start >= limits.chunk_target_lines and line <= total_lines:
            boundaries.append(line)
            current_start = line
    if not boundaries:
        return [], "no safe Function/UserFunction boundary was found"
    return boundaries, None


def _delimiters_balanced(source: str) -> bool:
    """Return whether ``()`` and ``{}`` are balanced and correctly ordered."""
    pairs = {")": "(", "}": "{"}
    stack: list[str] = []
    for char in source:
        if char in "({":
            stack.append(char)
        elif char in ")}":
            if not stack or stack[-1] != pairs[char]:
                return False
            stack.pop()
    return not stack


# ---------------------------------------------------------------------------
# JavaScript: top-level balanced statements.
# ---------------------------------------------------------------------------


def _split_javascript(
    source: str,
    limits: PartitionLimits,
) -> tuple[list[int], str | None]:
    from app.languages.validators.javascript import _mask_javascript

    masked, findings = _mask_javascript(source)
    if findings:
        return [], "unterminated literal or comment prevents a safe split"

    lines = masked.splitlines(keepends=True)
    depth = 0
    boundaries: list[int] = []
    current_start = 1

    for line_number, line in enumerate(lines, start=1):
        for char in line:
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth < 0:
                    return [], "unbalanced delimiter prevents a safe split"
        if depth != 0:
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if not (stripped.endswith(";") or stripped.endswith("}")):
            continue
        if not _safe_javascript_boundary(lines, line_number):
            continue
        if (
            line_number - current_start + 1 >= limits.chunk_target_lines
            and line_number < len(lines)
        ):
            boundaries.append(line_number + 1)
            current_start = line_number + 1

    if depth != 0:
        return [], "unbalanced delimiter prevents a safe split"
    if not boundaries:
        return [], "no safe top-level JavaScript statement boundary was found"
    return boundaries, None


def _safe_javascript_boundary(lines: list[str], line_number: int) -> bool:
    """Return whether cutting after ``line_number`` keeps statements whole."""
    current = lines[line_number - 1].strip()
    if current.endswith(";"):
        return True
    for following in lines[line_number:]:
        stripped = following.strip()
        if not stripped:
            continue
        return stripped[:1] not in ".,)]}+-*/%&|^?:="
    return True


# ---------------------------------------------------------------------------
# HTML: top-level elements (raw text and comments are opaque).
# ---------------------------------------------------------------------------


def _split_html(
    source: str,
    limits: PartitionLimits,
) -> tuple[list[int], str | None]:
    from app.languages.validators.html import _OPTIONAL_CLOSE_MAP

    masked = _mask_html_raw_text(source)
    line_starts = [0]
    for index, char in enumerate(masked):
        if char == "\n":
            line_starts.append(index + 1)

    stack: list[str] = []
    boundaries: list[int] = []
    current_start = 1
    total_lines = line_count(source)

    for match in _HTML_TAG_RE.finditer(masked):
        token = match.group(0)
        if token.startswith("<!") or token.startswith("<?"):
            continue
        closing = match.group("close")
        opening = match.group("open")
        line = bisect_right(line_starts, match.start())
        line_end = masked.find("\n", match.end())
        if line_end < 0:
            line_end = len(masked)
        trailing = masked[match.end() : line_end].strip()

        if closing is not None:
            normalized = closing.lower()
            if not stack:
                return [], f"closing tag </{normalized}> has no opening tag"
            if stack[-1] != normalized:
                if normalized not in stack:
                    return [], f"unexpected closing tag </{normalized}>"
                while stack and stack[-1] != normalized:
                    stack.pop()
            if stack:
                stack.pop()
            if not stack and not trailing:
                if (
                    line - current_start + 1 >= limits.chunk_target_lines
                    and line < total_lines
                ):
                    boundaries.append(line + 1)
                    current_start = line + 1
            continue

        if opening is None:
            continue
        normalized = opening.lower()
        self_closing = bool(match.group("slash")) or normalized in _HTML_VOID_TAGS
        if self_closing:
            if not stack and not trailing:
                if (
                    line - current_start + 1 >= limits.chunk_target_lines
                    and line < total_lines
                ):
                    boundaries.append(line + 1)
                    current_start = line + 1
            continue

        # Optional end tags (for example ``<p>`` closed by ``<div>``) keep the
        # stack consistent with the validator's own HTML5 rules.
        while stack and normalized in _OPTIONAL_CLOSE_MAP.get(
            stack[-1], frozenset()
        ):
            stack.pop()
        stack.append(normalized)

    if stack:
        return [], f"unclosed tag <{stack[-1]}> prevents a safe split"
    if not boundaries:
        return [], "no safe top-level HTML element boundary was found"
    return boundaries, None


def _mask_html_raw_text(source: str) -> str:
    """Blank ``<script>``/``<style>`` bodies while preserving offsets."""
    chars = list(source)

    def _replace(match: Any) -> str:
        body = match.group("body")
        start = match.start("body")
        for offset, char in enumerate(body):
            if char != "\n":
                chars[start + offset] = " "
        return source[match.start() : match.end()]

    _HTML_RAW_TEXT_RE.sub(_replace, source)
    return "".join(chars)


# ---------------------------------------------------------------------------
# CSS: top-level rules and at-statements.
# ---------------------------------------------------------------------------


def _split_css(
    source: str,
    limits: PartitionLimits,
) -> tuple[list[int], str | None]:
    from app.languages.validators.css import _mask_css

    masked = _mask_css(source)
    lines = masked.splitlines(keepends=True)
    depth = 0
    parentheses = 0
    boundaries: list[int] = []
    current_start = 1

    for line_number, line in enumerate(lines, start=1):
        for char in line:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth < 0:
                    return [], "unbalanced braces prevent a safe split"
            elif char == "(":
                parentheses += 1
            elif char == ")":
                parentheses -= 1
                if parentheses < 0:
                    return [], "unbalanced parentheses prevent a safe split"
        stripped = line.strip()
        if depth != 0 or parentheses != 0 or not stripped:
            continue
        if not (stripped.endswith("}") or stripped.endswith(";")):
            continue
        if (
            line_number - current_start + 1 >= limits.chunk_target_lines
            and line_number < len(lines)
        ):
            boundaries.append(line_number + 1)
            current_start = line_number + 1

    if depth != 0:
        return [], "unbalanced braces prevent a safe split"
    if parentheses != 0:
        return [], "unbalanced parentheses prevent a safe split"
    if not boundaries:
        return [], "no safe top-level CSS rule boundary was found"
    return boundaries, None


__all__ = [
    "LANGUAGE_HARD_LIMITS",
    "WHOLE_FILE_UNTIL_HARD",
    "PartitionLimits",
    "PartitionResult",
    "SourceChunk",
    "limits_for",
    "line_count",
    "partition_source",
    "should_split",
]
