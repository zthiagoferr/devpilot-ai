"""Large-file analysis tests with exact counts and completeness guarantees.

Chunking must be invisible in the result: the canonical issue set of the
chunked run is compared with the whole-file run for every size. This proves
that partitioning neither loses nor invents a diagnostic (especially structural
causes such as ``unclosed_block`` or ``unbalanced_*``).
"""

from __future__ import annotations

import pytest

from app.languages.base import ValidationContext
from app.languages.registry import validate_source
from tests.fixtures.generators import generate
from tests.test_diagnostics_baseline import EXPECTED_COUNTS

LANGUAGES = ("python", "advpl", "javascript", "html", "css")
QUICK_SIZES = (100, 1_000, 5_000)
SLOW_SIZES = (9_000, 9_001)


def _validate(language: str, source: str, *, chunking: bool = True):
    path = f"generated.{language}"
    return validate_source(
        source,
        requested_language=language,
        path=path,
        context=ValidationContext(path=path),
        chunking=chunking,
    )


def _signature(result) -> list[tuple[str, int | None, int | None, str, str]]:
    return [
        (issue.cause, issue.line, issue.column, issue.message, issue.severity)
        for issue in result.issues
    ]


def _assert_integral(language: str, size: int) -> None:
    generated = generate(language, size)
    chunked = _validate(language, generated.source)
    baseline = _validate(language, generated.source, chunking=False)

    assert len(generated.source.splitlines()) == size
    assert len(chunked.issues) == EXPECTED_COUNTS[language][size]
    # Chunking must not change a single finding (no false structural causes and
    # no missing occurrence).
    assert _signature(chunked) == _signature(baseline)

    found = {(issue.cause, issue.line) for issue in chunked.issues}
    for expected in generated.expected:
        assert (expected.cause, expected.line) in found, (
            language,
            size,
            expected,
            sorted(found),
        )

    metadata = chunked.metadata
    assert metadata["line_count"] == size
    assert metadata["analyzed_bytes"] == len(generated.source.encode("utf-8"))
    assert metadata["source_truncated"] is False
    assert metadata["failed_chunks"] == 0
    assert metadata["chunks"] >= 1
    assert metadata["analysis_completeness"] == "complete"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("size", QUICK_SIZES)
def test_quick_large_file_analysis_is_exact(language: str, size: int) -> None:
    _assert_integral(language, size)


@pytest.mark.slow
@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("size", SLOW_SIZES)
def test_slow_large_file_analysis_is_exact(language: str, size: int) -> None:
    _assert_integral(language, size)


@pytest.mark.slow
def test_generated_9001_line_source_is_processed_integrally() -> None:
    """A 9.001-line generated source is analyzed whole, never truncated."""
    generated = generate("advpl", 9_001)
    result = _validate("advpl", generated.source)

    assert result.metadata["line_count"] == 9_001
    assert result.metadata["source_truncated"] is False
    assert result.metadata["analyzed_bytes"] == len(
        generated.source.encode("utf-8")
    )
    assert len(result.issues) == EXPECTED_COUNTS["advpl"][9_001]
    # The injected probe is near the end of the generated file and keeps its
    # exact global line after chunking.
    expected_lines = {expected.line for expected in generated.expected}
    assert expected_lines
    found_lines = {issue.line for issue in result.issues}
    assert expected_lines.issubset(found_lines)
