"""Rule id and diagnostic kind catalog tests."""

from __future__ import annotations

import pytest

from app.diagnostics.catalog import resolve_kind, resolve_rule_id

KNOWN_CAUSES = [
    ("python", "python_syntax"),
    ("python", "undefined_name"),
    ("python", "division_by_zero"),
    ("python", "incompatible_operand_types"),
    ("python", "index_out_of_range"),
    ("python", "break_outside_loop"),
    ("python", "continue_outside_loop"),
    ("python", "return_outside_function"),
    ("python", "duplicate_dict_key"),
    ("advpl", "include_unresolved"),
    ("advpl", "unclosed_block"),
    ("advpl", "unmatched_closer"),
    ("advpl", "undeclared_variable"),
    ("advpl", "naming_convention"),
    ("javascript", "assignment_in_condition"),
    ("javascript", "empty_assignment"),
    ("javascript", "debugger_statement"),
    ("javascript", "eval_usage"),
    ("html", "missing_alt"),
    ("html", "unclosed_tag"),
    ("css", "unbalanced_braces"),
    ("css", "invalid_value"),
    ("css", "important_usage"),
]

_PREFIXES = {
    "python": "PY-",
    "advpl": "ADVPL-",
    "javascript": "JS-",
    "html": "HTML-",
    "css": "CSS-",
}


@pytest.mark.parametrize(("language", "cause"), KNOWN_CAUSES)
def test_every_known_cause_gets_a_rule_id(language: str, cause: str) -> None:
    rule_id = resolve_rule_id({"cause": cause}, language=language)

    assert rule_id
    assert rule_id.startswith(_PREFIXES[language])


def test_explicit_curated_rule_is_preserved() -> None:
    assert (
        resolve_rule_id(
            {"cause": "deprecated_api", "rule_id": "CA1001"},
            language="advpl",
        )
        == "CA1001"
    )


@pytest.mark.parametrize(
    "cause",
    [
        "naming_convention",
        "global_variable",
        "important_usage",
        "debugger_statement",
        "eval_usage",
        "duplicate_dict_key",
    ],
)
def test_style_causes_are_recommendations(cause: str) -> None:
    issue = {"cause": cause, "severity": "critical"}
    rule_id = resolve_rule_id(issue, language="javascript")

    assert resolve_kind(issue, rule_id) == "recommendation"


def test_unverified_totvs_api_stays_an_error() -> None:
    issue = {"cause": "unverified_totvs_api", "severity": "low"}
    rule_id = resolve_rule_id(issue, language="advpl")

    assert resolve_kind(issue, rule_id) == "error"


def test_docs_and_test_findings_are_recommendations() -> None:
    docs_rule = resolve_rule_id(
        {"message": "Missing documentation.", "severity": "warning"},
        language="python",
        source_agent="docs_agent",
    )
    test_rule = resolve_rule_id(
        {"message": "No test functions were found.", "severity": "warning"},
        language="python",
        source_agent="test_agent",
    )

    assert docs_rule.startswith("DOC-")
    assert test_rule.startswith("TEST-")
    assert resolve_kind({}, docs_rule) == "recommendation"
    assert resolve_kind({}, test_rule) == "recommendation"


def test_severity_drives_kind_without_an_override() -> None:
    assert resolve_kind({"severity": "critical"}, "PY-X") == "error"
    assert resolve_kind({"severity": "low"}, "PY-X") == "recommendation"
    assert resolve_kind({"severity": "info"}, "PY-X") == "recommendation"


def test_explicit_kind_is_preserved() -> None:
    assert resolve_kind({"kind": "recommendation"}, "PY-X") == "recommendation"
    assert resolve_kind({"kind": "error"}, "DOC-X") == "error"
