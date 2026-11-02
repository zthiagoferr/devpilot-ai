"""Before/after matching by canonical identity."""

from __future__ import annotations

from app.diagnostics.aggregate import aggregate
from app.diagnostics.matching import match_diagnostics


def _issues(*lines: int, message: str = "Image is missing an alt attribute.") -> list[dict]:
    return [
        {
            "severity": "medium",
            "message": message,
            "line": line,
            "language": "html",
            "file": "index.html",
            "cause": "missing_alt",
        }
        for line in lines
    ]


def test_moved_line_is_the_same_diagnostic() -> None:
    before = aggregate(_issues(10)).diagnostics
    after = aggregate(_issues(25)).diagnostics

    result = match_diagnostics(before, after)

    assert result.matched == ((0, 0),)
    assert result.resolved == ()
    assert result.added == ()


def test_two_occurrences_match_the_nearest_line() -> None:
    before = aggregate(_issues(10, 40)).diagnostics
    after = aggregate(_issues(12, 42)).diagnostics

    result = match_diagnostics(before, after)

    assert result.matched == ((0, 0), (1, 1))
    assert result.resolved == ()
    assert result.added == ()


def test_new_and_resolved_diagnostics_are_reported() -> None:
    before = aggregate(_issues(10)).diagnostics
    after = aggregate(
        [
            {
                "severity": "critical",
                "message": "Closing tag has no matching opening tag.",
                "line": 30,
                "language": "html",
                "file": "index.html",
                "cause": "unexpected_closing_tag",
            }
        ]
    ).diagnostics

    result = match_diagnostics(before, after)

    assert result.matched == ()
    assert result.resolved == (0,)
    assert result.added == (0,)


def test_legacy_issues_without_ids_still_match_by_message() -> None:
    before = [
        {
            "severity": "medium",
            "rule_id": "CA1001",
            "message": "Deprecated API usage.",
            "line": 1,
        }
    ]
    after = [
        {
            "severity": "medium",
            "rule_id": "CA1001",
            "message": "Deprecated API usage.",
            "line": 9,
        }
    ]

    result = match_diagnostics(before, after)

    assert result.matched == ((0, 0),)
    assert result.resolved == ()
    assert result.added == ()
