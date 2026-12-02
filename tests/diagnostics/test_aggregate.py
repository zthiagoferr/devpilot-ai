"""Canonical aggregation, deduplication and single-counting tests."""

from __future__ import annotations

from app.diagnostics.aggregate import aggregate, aggregate_analyses


def _syntax_issue() -> dict:
    return {
        "severity": "critical",
        "message": "expected ':'",
        "line": 1,
        "cause": "python_syntax",
        "rule_id": "python_syntax_error",
    }


def test_aggregate_counts_are_consistent() -> None:
    result = aggregate(
        [
            {
                "severity": "critical",
                "message": "Blocking problem.",
                "line": 3,
                "cause": "unbalanced_braces",
                "language": "css",
            },
            {
                "severity": "low",
                "message": "Declaration uses !important.",
                "line": 7,
                "cause": "important_usage",
                "language": "css",
            },
        ]
    )

    counts = result.issue_counts

    assert result.total_issues == len(result.issues) == counts["total"] == 2
    assert counts["errors"] + counts["recommendations"] == counts["total"]
    assert counts["errors"] == 1
    assert counts["recommendations"] == 1
    assert counts["by_state"] == {"detected": 2}


def test_same_syntax_error_from_three_agents_collapses_with_provenance() -> None:
    analyses = {
        "code": {
            "agent": "code_agent",
            "score": 0,
            "issues": [_syntax_issue()],
        },
        "tests": {
            "agent": "test_agent",
            "score": 0,
            "issues": [_syntax_issue()],
        },
        "docs": {
            "agent": "docs_agent",
            "score": 0,
            "issues": [_syntax_issue()],
        },
    }

    result = aggregate_analyses(analyses)

    assert result.total_issues == 1
    diagnostic = result.diagnostics[0]
    assert diagnostic.provenance == ("code_agent", "docs_agent", "test_agent")
    assert len(diagnostic.provenance) == 3
    assert diagnostic.occurrence == 1
    assert result.issues[0]["rule_id"] == "python_syntax_error"


def test_two_real_occurrences_do_not_collapse() -> None:
    issues = [
        {
            "severity": "medium",
            "message": "Image is missing an alt attribute.",
            "line": 10,
            "language": "html",
            "file": "index.html",
            "cause": "missing_alt",
        },
        {
            "severity": "medium",
            "message": "Image is missing an alt attribute.",
            "line": 20,
            "language": "html",
            "file": "index.html",
            "cause": "missing_alt",
        },
    ]

    result = aggregate(issues)

    assert result.total_issues == 2
    assert len({item.id for item in result.diagnostics}) == 2
    assert {item.occurrence for item in result.diagnostics} == {1, 2}
    assert result.diagnostics[0].base_id == result.diagnostics[1].base_id


def test_aggregate_is_stable_and_idempotent() -> None:
    issues = [
        {"severity": "warning", "message": "No test functions were found.", "line": None},
        {"severity": "warning", "message": "Missing documentation.", "line": None},
    ]

    first = aggregate(issues, default_language="python", provenance=("tests",))
    second = aggregate(issues, default_language="python", provenance=("tests",))

    assert first.issues == second.issues
    assert first.issue_counts == second.issue_counts
