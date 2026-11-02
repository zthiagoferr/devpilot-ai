"""Baseline: deterministic fixtures, known findings and single counting.

These tests freeze the validator output counts for the generated corpus and
assert the canonical invariants introduced by the diagnostics model. Large
sizes are marked ``slow`` so they can be deselected in quick local runs.
"""

from __future__ import annotations

import pytest

from app.diagnostics.aggregate import aggregate
from app.languages.base import ValidationContext
from app.languages.registry import validate_source
from tests.fixtures.generators import (
    SUPPORTED_SIZES,
    generate,
    generate_advpl,
    generate_css,
    generate_html,
    generate_javascript,
    generate_python,
)

#: Raw validator counts frozen from the pre-diagnostics baseline. They must not
#: change when only identity/counting is added: canonicalization may merge
#: cross-agent duplicates, but a single validator output is already unique.
EXPECTED_COUNTS: dict[str, dict[int, int]] = {
    "python": {100: 2, 1_000: 2, 5_000: 18, 9_000: 34, 9_001: 34},
    "advpl": {100: 3, 1_000: 33, 5_000: 166, 9_000: 300, 9_001: 300},
    "javascript": {100: 1, 1_000: 1, 5_000: 8, 9_000: 14, 9_001: 14},
    "html": {100: 7, 1_000: 7, 5_000: 12, 9_000: 17, 9_001: 17},
    "css": {100: 1, 1_000: 2, 5_000: 12, 9_000: 22, 9_001: 22},
}

GENERATORS = {
    "python": generate_python,
    "advpl": generate_advpl,
    "javascript": generate_javascript,
    "html": generate_html,
    "css": generate_css,
}


def _validate(generated):
    return validate_source(
        generated.source,
        requested_language=generated.language,
        path=f"generated.{generated.language}",
        context=ValidationContext(path=f"generated.{generated.language}"),
    )


@pytest.mark.parametrize(
    ("language", "size"),
    [
        pytest.param(language, size, marks=(
            pytest.mark.slow if size >= 5_000 else ()
        ))
        for language in GENERATORS
        for size in SUPPORTED_SIZES
    ],
)
def test_generated_source_has_exact_size_and_known_findings(
    language: str,
    size: int,
) -> None:
    generated = GENERATORS[language](size)

    assert len(generated.lines) == size
    assert generated.source.endswith("\n")
    assert generated.expected, "every fixture must inject at least one finding"

    result = _validate(generated)
    found = {(issue.cause, issue.line) for issue in result.issues}

    for expected in generated.expected:
        assert (expected.cause, expected.line) in found, (
            language,
            size,
            expected,
            sorted(found),
        )


@pytest.mark.parametrize(
    ("language", "size"),
    [
        pytest.param(language, size, marks=(
            pytest.mark.slow if size >= 5_000 else ()
        ))
        for language in GENERATORS
        for size in SUPPORTED_SIZES
    ],
)
def test_baseline_counts_and_canonical_invariants(
    language: str,
    size: int,
) -> None:
    generated = GENERATORS[language](size)
    result = _validate(generated)

    assert len(result.issues) == EXPECTED_COUNTS[language][size]

    aggregated = aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language=language,
    )
    counts = aggregated.issue_counts

    assert aggregated.total_issues == len(aggregated.issues)
    assert counts["total"] == len(aggregated.issues)
    assert counts["errors"] + counts["recommendations"] == counts["total"]
    assert len({item.id for item in aggregated.diagnostics}) == counts["total"]
    assert all(item.rule_id for item in aggregated.diagnostics)
    assert all(item.kind in {"error", "recommendation"} for item in aggregated.diagnostics)
    assert all(item.state == "detected" for item in aggregated.diagnostics)


def test_generators_are_deterministic() -> None:
    for language, generator in GENERATORS.items():
        first = generator(100)
        second = generator(100)
        assert language
        assert first == second


def test_generate_dispatches_by_language() -> None:
    for language in GENERATORS:
        generated = generate(language, 100)
        assert generated.language == language
        assert len(generated.lines) == 100


@pytest.mark.asyncio
async def test_report_total_matches_the_deduplicated_issue_list() -> None:
    """The two numbers the UI used to show now share one source of truth."""
    from app.agents.report_agent import ReportAgent

    syntax_issue = {
        "severity": "critical",
        "message": "expected ':'",
        "line": 1,
        "cause": "python_syntax",
        "rule_id": "python_syntax_error",
    }
    report = await ReportAgent().execute(
        {
            "project_name": "demo",
            "analyses": {
                "code": {"agent": "code_agent", "score": 0, "issues": [syntax_issue]},
                "tests": {"agent": "test_agent", "score": 0, "issues": [syntax_issue]},
                "docs": {"agent": "docs_agent", "score": 0, "issues": [syntax_issue]},
            },
        }
    )

    assert report["total_issues"] == len(report["issues"]) == 1
    assert len(report["issues"][0]["provenance"]) == 3
    assert report["issue_counts"]["total"] == report["total_issues"]

