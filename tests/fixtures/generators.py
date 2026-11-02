"""Deterministic source generators for diagnostics tests.

Each generator produces exactly ``size`` lines and injects known findings at
known 1-based lines. There is no randomness: block contents depend only on the
block index, so the same size always yields byte-identical source and the same
``expected`` list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping
SUPPORTED_SIZES: tuple[int, ...] = (100, 1_000, 5_000, 9_000, 9_001)


@dataclass(frozen=True, slots=True)
class ExpectedDiagnostic:
    """One finding the generator deliberately injected."""

    language: str
    cause: str
    line: int
    message_contains: str = ""


@dataclass(frozen=True, slots=True)
class GeneratedSource:
    """Generated source plus the findings and line map expected from it."""

    language: str
    size: int
    source: str
    expected: tuple[ExpectedDiagnostic, ...]
    line_map: Mapping[int, str]

    @property
    def lines(self) -> list[str]:
        return self.source.splitlines()

    @property
    def line_map_dict(self) -> dict[int, str]:
        return dict(self.line_map)

    @property
    def line_map_pairs(self) -> tuple[tuple[int, str], ...]:
        return tuple(sorted(self.line_map.items()))

    def expected_causes(self) -> tuple[str, ...]:
        return tuple(item.cause for item in self.expected)


def _pad_block(
    content: Iterable[str],
    size: int,
    filler: str,
) -> list[str]:
    lines = list(content)
    if len(lines) > size:
        raise ValueError(f"block content has {len(lines)} lines; expected {size}")
    while len(lines) < size:
        lines.append(filler)
    return lines


def _positions(size: int, interval: int, block_size: int) -> list[int]:
    """Return aligned 0-based block starts for injected probes."""
    if size < block_size:
        return []
    if size <= interval:
        start = block_size * max(1, (size // block_size) // 2)
    else:
        start = interval
    positions = list(range(start, size - block_size + 1, interval))
    return [position for position in positions if position % block_size == 0]


def _build(
    *,
    size: int,
    block_size: int,
    block: Callable[[int], list[str]],
    probe: Callable[[int], list[str]],
    interval: int,
    language: str,
    probe_causes: tuple[tuple[str, int], ...],
    filler: str,
) -> GeneratedSource:
    lines: list[str] = []
    index = 0
    while len(lines) + block_size <= size:
        lines.extend(block(index))
        index += 1
    while len(lines) < size:
        lines.append(filler)

    expected: list[ExpectedDiagnostic] = []
    line_map: dict[int, str] = {}
    for position in _positions(size, interval, block_size):
        probe_lines = probe(position)
        if len(probe_lines) != block_size:
            raise ValueError(
                f"probe block has {len(probe_lines)} lines; expected {block_size}"
            )
        lines[position : position + block_size] = probe_lines
        for cause, relative_line in probe_causes:
            line = position + relative_line
            expected.append(
                ExpectedDiagnostic(language=language, cause=cause, line=line)
            )
            line_map[line] = cause

    expected.sort(key=lambda item: (item.line, item.cause))
    return GeneratedSource(
        language=language,
        size=size,
        source="\n".join(lines) + "\n",
        expected=tuple(expected),
        line_map=dict(sorted(line_map.items())),
    )


# ---------------------------------------------------------------------------
# Python: 20-line functions, probes every ~500 lines.
# ---------------------------------------------------------------------------

_PYTHON_BLOCK = 20
_PYTHON_INTERVAL = 500


def _python_function(index: int) -> list[str]:
    return [
        f"def generated_fn_{index:04d}(arg):",
        f'    """Generated function {index}."""',
        "    total = 0",
        "    values = []",
        "    for item in range(arg):",
        "        if item % 3 == 0:",
        "            values.append(item)",
        "        elif item % 3 == 1:",
        "            total += item",
        "        else:",
        "            total -= 1",
        "    for value in values:",
        "        if value > 10:",
        "            total += value",
        "        else:",
        "            total -= 0",
        "    if total < 0:",
        "        total = 0",
        "    return total",
        "",
    ]


def _python_probe(position: int) -> list[str]:
    return _pad_block(
        [
            f"def generated_probe_{position}(arg):",
            f'    """Generated probe {position}."""',
            f"    missing = missing_generated_{position}",
            "    return 10 / 0",
        ],
        _PYTHON_BLOCK,
        "    # probe filler",
    )


def generate_python(size: int) -> GeneratedSource:
    return _build(
        size=size,
        block_size=_PYTHON_BLOCK,
        block=_python_function,
        probe=_python_probe,
        interval=_PYTHON_INTERVAL,
        language="python",
        probe_causes=(("undefined_name", 3), ("division_by_zero", 4)),
        filler="# generated filler",
    )


# ---------------------------------------------------------------------------
# ADVPL: 30-line functions, probes every ~720 lines (aligned to 30).
# ---------------------------------------------------------------------------

_ADVPL_BLOCK = 30
_ADVPL_INTERVAL = 720


def _advpl_function(index: int) -> list[str]:
    return _pad_block(
        [
            f"User Function Generated{index:04d}()",
            "    Local nTotal := 0",
            "    Local nIndex := 0",
            "    For nIndex := 1 To 10",
            "        nTotal += nIndex",
            "    Next nIndex",
            "    If nTotal > 0",
            "        nTotal += 1",
            "    Else",
            "        nTotal -= 1",
            "    EndIf",
            "    While nIndex > 0",
            "        nIndex -= 1",
            "    EndWhile",
            "    Do Case",
            "        Case nTotal > 10",
            "            nTotal := 10",
            "        Otherwise",
            "            nTotal := 1",
            "    EndCase",
            "    Return nTotal",
            "EndFunc",
        ],
        _ADVPL_BLOCK,
        "// generated filler",
    )


def _advpl_probe(position: int) -> list[str]:
    return _pad_block(
        [
            f"User Function GeneratedProbe{position}()",
            "    Local nValue := 0",
            "    If nValue > 1",
            '        MsgInfo("probe")',
            "    Return nValue",
            "EndFunc",
        ],
        _ADVPL_BLOCK,
        "// probe filler",
    )


def generate_advpl(size: int) -> GeneratedSource:
    return _build(
        size=size,
        block_size=_ADVPL_BLOCK,
        block=_advpl_function,
        probe=_advpl_probe,
        interval=_ADVPL_INTERVAL,
        language="advpl",
        probe_causes=(("unclosed_block", 3),),
        filler="// generated filler",
    )


# ---------------------------------------------------------------------------
# JavaScript: 25-line functions, probes every ~600 lines.
# ---------------------------------------------------------------------------

_JS_BLOCK = 25
_JS_INTERVAL = 600


def _javascript_function(index: int) -> list[str]:
    return _pad_block(
        [
            f"function generatedFn{index:04d}(arg) {{",
            "  let total = 0;",
            "  const values = [];",
            "  for (let i = 0; i < arg; i++) {",
            "    if (i % 3 === 0) {",
            "      values.push(i);",
            "    } else if (i % 3 === 1) {",
            "      total += i;",
            "    } else {",
            "      total -= 1;",
            "    }",
            "  }",
            "  for (const value of values) {",
            "    if (value > 10) {",
            "      total += value;",
            "    } else {",
            "      total -= 0;",
            "    }",
            "  }",
            "  if (total < 0) {",
            "    total = 0;",
            "  }",
            "  return total;",
            "}",
            "",
        ],
        _JS_BLOCK,
        "// generated filler",
    )


def _javascript_probe(position: int) -> list[str]:
    return _pad_block(
        [
            f"function generatedProbe{position}() {{",
            "  let value = 0;",
            "  if (value = 1) {",
            "    value += 1;",
            "  }",
            "  return value;",
            "}",
        ],
        _JS_BLOCK,
        "  // probe filler",
    )


def generate_javascript(size: int) -> GeneratedSource:
    return _build(
        size=size,
        block_size=_JS_BLOCK,
        block=_javascript_function,
        probe=_javascript_probe,
        interval=_JS_INTERVAL,
        language="javascript",
        probe_causes=(("assignment_in_condition", 3),),
        filler="// generated filler",
    )


# ---------------------------------------------------------------------------
# HTML: 40-line sections, probes every ~800 lines.
# ---------------------------------------------------------------------------

_HTML_BLOCK = 40
_HTML_INTERVAL = 800


def _html_section(index: int) -> list[str]:
    return _pad_block(
        [
            f'<section class="generated-{index}">',
            f"  <h2>Generated section {index}</h2>",
            f"  <p>Generated paragraph {index}.</p>",
            "  <ul>",
            "    <li>Item one</li>",
            "    <li>Item two</li>",
            "    <li>Item three</li>",
            "  </ul>",
            f'  <a href="docs/{index}.html">Documentation</a>',
            "  <p>More generated content.</p>",
            "  <span>Generated span.</span>",
            "</section>",
        ],
        _HTML_BLOCK,
        "  <!-- filler -->",
    )


def _html_probe(position: int) -> list[str]:
    return _pad_block(
        [
            f'<section class="probe-{position}">',
            f"  <h2>Probe section {position}</h2>",
            f'  <img src="probe-{position}.png">',
            "  <p>Probe content.</p>",
            "</section>",
        ],
        _HTML_BLOCK,
        "  <!-- probe filler -->",
    )


def generate_html(size: int) -> GeneratedSource:
    return _build(
        size=size,
        block_size=_HTML_BLOCK,
        block=_html_section,
        probe=_html_probe,
        interval=_HTML_INTERVAL,
        language="html",
        probe_causes=(("missing_alt", 3),),
        filler="<!-- generated filler -->",
    )


# ---------------------------------------------------------------------------
# CSS: 20-line rule groups, probes every ~400 lines.
# ---------------------------------------------------------------------------

_CSS_BLOCK = 20
_CSS_INTERVAL = 400


def _css_rules(index: int) -> list[str]:
    return _pad_block(
        [
            f".generated-{index}-1 {{",
            "  color: #112233;",
            "  margin: 0;",
            "  padding: 0;",
            "}",
            "",
            f".generated-{index}-2 {{",
            "  background-color: #445566;",
            "  border: 1px solid #778899;",
            "  width: 100px;",
            "}",
            "",
            f".generated-{index}-3 {{",
            "  font-size: 12px;",
            "  line-height: 1.5;",
            "  text-align: left;",
            "}",
            "",
        ],
        _CSS_BLOCK,
        "/* generated filler */",
    )


def _css_probe(position: int) -> list[str]:
    return _pad_block(
        [
            f".probe-{position} {{",
            "  color: not-a-color;",
            "  margin: 0;",
            "  padding: 0;",
            "}",
        ],
        _CSS_BLOCK,
        "/* probe filler */",
    )


def generate_css(size: int) -> GeneratedSource:
    return _build(
        size=size,
        block_size=_CSS_BLOCK,
        block=_css_rules,
        probe=_css_probe,
        interval=_CSS_INTERVAL,
        language="css",
        probe_causes=(("invalid_value", 2),),
        filler="/* generated filler */",
    )


GENERATORS: Mapping[str, Callable[[int], GeneratedSource]] = {
    "python": generate_python,
    "advpl": generate_advpl,
    "javascript": generate_javascript,
    "html": generate_html,
    "css": generate_css,
}


def generate(language: str, size: int) -> GeneratedSource:
    """Generate a source for ``language`` at exactly ``size`` lines."""
    try:
        generator = GENERATORS[language]
    except KeyError as exc:
        raise ValueError(f"Unsupported generator language: {language}") from exc
    return generator(size)


__all__ = [
    "GENERATORS",
    "SUPPORTED_SIZES",
    "ExpectedDiagnostic",
    "GeneratedSource",
    "generate",
    "generate_advpl",
    "generate_css",
    "generate_html",
    "generate_javascript",
    "generate_python",
]
