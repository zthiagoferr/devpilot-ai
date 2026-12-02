"""Rule id, kind, severity and count matrix for every supported language.

Each scenario has an exact expected diagnostic list (not just a "contains
cause" assertion), so a catalog regression or an accidental extra finding fails
the test.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.diagnostics.aggregate import aggregate
from app.languages.base import ValidationContext
from app.languages.registry import validate_source

ExpectedIssue = tuple[str, str, str, int | None, str]

#: Shared clean HTML skeleton used to isolate a single accessibility finding.
_HTML_CLEAN = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n'
    "<head>\n"
    '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "  <title>Test</title>\n"
    "</head>\n"
    "<body>\n"
    '  <img src="logo.png" alt="Logo">\n'
    "</body>\n"
    "</html>\n"
)

_HTML_FORM_CLEAN = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n'
    "<head>\n"
    '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "  <title>Form</title>\n"
    "</head>\n"
    "<body>\n"
    "<main>\n"
    "<h1>Login</h1>\n"
    '<form method="post" action="/login">\n'
    '  <label for="pass">Password</label>\n'
    '  <input id="pass" name="pass" type="password" required '
    'autocomplete="current-password">\n'
    '  <button type="submit">Send</button>\n'
    "</form>\n"
    "</main>\n"
    "</body>\n"
    "</html>\n"
)

CASES: dict[str, dict[str, tuple[str, list[ExpectedIssue]]]] = {
    "python": {
        "clean": ("def ok(value):\n    return value + 1\n", []),
        "single_error": (
            "value = 10 / 0\n",
            [("PY-DIVISION_BY_ZERO", "error", "high", 1, "division_by_zero")],
        ),
        "multiple_independent": (
            "value = 10 / 0\ntext = 'a' + 1\n",
            [
                ("PY-DIVISION_BY_ZERO", "error", "high", 1, "division_by_zero"),
                (
                    "PY-INCOMPATIBLE_OPERAND_TYPES",
                    "error",
                    "medium",
                    2,
                    "incompatible_operand_types",
                ),
            ],
        ),
        "repeated_lines": (
            "a = 1 / 0\nb = 2 / 0\n",
            [
                ("PY-DIVISION_BY_ZERO", "error", "high", 1, "division_by_zero"),
                ("PY-DIVISION_BY_ZERO", "error", "high", 2, "division_by_zero"),
            ],
        ),
        "recommendation": (
            "data = {'a': 1, 'a': 2}\n",
            [
                (
                    "PY-DUPLICATE_DICT_KEY",
                    "recommendation",
                    "low",
                    1,
                    "duplicate_dict_key",
                )
            ],
        ),
    },
    "advpl": {
        "clean": (
            "User Function Clean()\n"
            "    Local nValue := 1\n"
            "    Return nValue\n"
            "EndFunc\n",
            [],
        ),
        "single_error": (
            "User Function Broken()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := 2\n"
            "    Return nValue\n"
            "EndFunc\n",
            [("ADVPL-UNCLOSED_BLOCK", "error", "high", 3, "unclosed_block")],
        ),
        "multiple_independent": (
            "User Function Multi()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := nMissing + 1\n"
            "    Return nValue\n"
            "EndFunc\n",
            [
                ("ADVPL-UNCLOSED_BLOCK", "error", "high", 3, "unclosed_block"),
                (
                    "ADVPL-UNDECLARED_VARIABLE",
                    "error",
                    "medium",
                    4,
                    "undeclared_variable",
                ),
            ],
        ),
        "repeated_lines": (
            "User Function Repeat()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := 2\n"
            "    If nValue > 2\n"
            "        nValue := 3\n"
            "    Return nValue\n"
            "EndFunc\n",
            [
                ("ADVPL-UNCLOSED_BLOCK", "error", "high", 3, "unclosed_block"),
                ("ADVPL-UNCLOSED_BLOCK", "error", "high", 5, "unclosed_block"),
            ],
        ),
        "recommendation": (
            "User Function Naming()\n"
            "    Local value := 1\n"
            "    Return value\n"
            "EndFunc\n",
            [
                (
                    "ADVPL-NAMING_CONVENTION",
                    "recommendation",
                    "info",
                    2,
                    "naming_convention",
                )
            ],
        ),
    },
    "javascript": {
        "clean": ("const value = 1;\nconsole.log(value);\n", []),
        "single_error": (
            "const value = ;\n",
            [("JS-EMPTY_ASSIGNMENT", "error", "medium", 1, "empty_assignment")],
        ),
        "multiple_independent": (
            'const value = ;\nif ("1" == 1) { console.log(value); }\n',
            [
                ("JS-EMPTY_ASSIGNMENT", "error", "medium", 1, "empty_assignment"),
                (
                    "JS-SUSPICIOUS_LOOSE_EQUALITY",
                    "recommendation",
                    "low",
                    2,
                    "suspicious_loose_equality",
                ),
            ],
        ),
        "repeated_lines": (
            "const a = ;\nconst b = ;\n",
            [
                ("JS-EMPTY_ASSIGNMENT", "error", "medium", 1, "empty_assignment"),
                ("JS-EMPTY_ASSIGNMENT", "error", "medium", 2, "empty_assignment"),
            ],
        ),
        "recommendation": (
            "debugger;\n",
            [
                (
                    "JS-DEBUGGER_STATEMENT",
                    "recommendation",
                    "low",
                    1,
                    "debugger_statement",
                )
            ],
        ),
        "clean_declared_call": (
            "function run() {\n  return 1;\n}\nrun();\n",
            [],
        ),
        "hoisted_call": (
            "run();\nfunction run() {\n  return 1;\n}\n",
            [],
        ),
        "known_globals_and_methods": (
            'const value = 1;\nconsole.log(parseInt("1", 10), value);\n',
            [],
        ),
        "undeclared_function": (
            "ejecutar();\n",
            [
                (
                    "JS-UNDECLARED_FUNCTION",
                    "error",
                    "high",
                    1,
                    "undeclared_function",
                )
            ],
        ),
        "undeclared_function_repeated": (
            "ejecutar();\nactualizar();\n",
            [
                (
                    "JS-UNDECLARED_FUNCTION",
                    "error",
                    "high",
                    1,
                    "undeclared_function",
                ),
                (
                    "JS-UNDECLARED_FUNCTION",
                    "error",
                    "high",
                    2,
                    "undeclared_function",
                ),
            ],
        ),
    },
    "html": {
        "clean": (_HTML_CLEAN, []),
        "single_error": (
            _HTML_CLEAN.replace(' alt="Logo"', ""),
            [("HTML-MISSING_ALT", "error", "medium", 8, "missing_alt")],
        ),
        "multiple_independent": (
            _HTML_CLEAN.replace(' alt="Logo"', "").replace(
                "</body>", '  <input type="text">\n</body>'
            ),
            [
                ("HTML-MISSING_ALT", "error", "medium", 8, "missing_alt"),
                (
                    "HTML-INPUT_MISSING_NAME",
                    "error",
                    "medium",
                    9,
                    "input_missing_name",
                ),
                ("HTML-MISSING_LABEL", "error", "medium", 9, "missing_label"),
            ],
        ),
        "repeated_lines": (
            _HTML_CLEAN.replace(
                '  <img src="logo.png" alt="Logo">',
                '  <img src="a.png">\n  <img src="b.png">',
            ),
            [
                ("HTML-MISSING_ALT", "error", "medium", 8, "missing_alt"),
                ("HTML-MISSING_ALT", "error", "medium", 9, "missing_alt"),
            ],
        ),
        "recommendation": (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            "  <title>Test</title>\n"
            "</head>\n"
            "<body></body>\n"
            "</html>\n",
            [
                (
                    "HTML-MISSING_VIEWPORT",
                    "recommendation",
                    "low",
                    1,
                    "missing_viewport",
                )
            ],
        ),
        "clean_form": (_HTML_FORM_CLEAN, []),
        "form_get_password": (
            _HTML_FORM_CLEAN.replace('method="post"', 'method="get"'),
            [
                (
                    "HTML-UNSAFE_FORM_METHOD",
                    "error",
                    "high",
                    10,
                    "unsafe_form_method",
                )
            ],
        ),
        "input_missing_name_repeated": (
            _HTML_CLEAN.replace(
                '  <img src="logo.png" alt="Logo">',
                (
                    '  <label>Name <input type="text"></label>\n'
                    '  <label>Other <input type="text"></label>'
                ),
            ),
            [
                (
                    "HTML-INPUT_MISSING_NAME",
                    "error",
                    "medium",
                    8,
                    "input_missing_name",
                ),
                (
                    "HTML-INPUT_MISSING_NAME",
                    "error",
                    "medium",
                    9,
                    "input_missing_name",
                ),
            ],
        ),
    },
    "css": {
        "clean": ("body {\n  color: #112233;\n}\n", []),
        "single_error": (
            "body {\n  color: not-a-color;\n}\n",
            [("CSS-INVALID_VALUE", "error", "medium", 2, "invalid_value")],
        ),
        "multiple_independent": (
            "body {\n  color: not-a-color;\n  widht: 10px;\n}\n",
            [
                ("CSS-INVALID_VALUE", "error", "medium", 2, "invalid_value"),
                (
                    "CSS-UNKNOWN_PROPERTY",
                    "recommendation",
                    "low",
                    3,
                    "unknown_property",
                ),
            ],
        ),
        "repeated_lines": (
            ".a {\n  color: not-a-color;\n}\n"
            ".b {\n  color: not-a-color;\n}\n",
            [
                ("CSS-INVALID_VALUE", "error", "medium", 2, "invalid_value"),
                ("CSS-INVALID_VALUE", "error", "medium", 5, "invalid_value"),
            ],
        ),
        "recommendation": (
            "body {\n  colour: red;\n}\n",
            [
                (
                    "CSS-UNKNOWN_PROPERTY",
                    "recommendation",
                    "low",
                    2,
                    "unknown_property",
                )
            ],
        ),
        "clean_extended": (
            ":root {\n"
            "  --brand: #112233;\n"
            "}\n"
            ".a {\n"
            "  color: var(--brand);\n"
            "  align-items: center;\n"
            "  display: flex;\n"
            "  animation: fade 1s linear;\n"
            "}\n"
            "@keyframes fade {\n"
            "  from { opacity: 0; }\n"
            "  to { opacity: 1; }\n"
            "}\n"
            "@media (max-width: 600px) {\n"
            "  .a { display: block; }\n"
            "}\n",
            [],
        ),
        "undefined_variable": (
            ".a {\n  color: var(--missing);\n}\n",
            [
                (
                    "CSS-UNDEFINED_VARIABLE",
                    "error",
                    "high",
                    2,
                    "undefined_variable",
                )
            ],
        ),
        "undefined_variable_repeated": (
            ".a { color: var(--one); }\n.b { color: var(--two); }\n",
            [
                (
                    "CSS-UNDEFINED_VARIABLE",
                    "error",
                    "high",
                    1,
                    "undefined_variable",
                ),
                (
                    "CSS-UNDEFINED_VARIABLE",
                    "error",
                    "high",
                    2,
                    "undefined_variable",
                ),
            ],
        ),
        "invalid_alignment": (
            ".a {\n  align-items: middle;\n}\n",
            [
                (
                    "CSS-INVALID_VALUE",
                    "error",
                    "medium",
                    2,
                    "invalid_value",
                )
            ],
        ),
        "undefined_keyframes": (
            ".a {\n  animation: spin 1s linear;\n}\n",
            [
                (
                    "CSS-UNDEFINED_KEYFRAMES",
                    "error",
                    "medium",
                    2,
                    "undefined_keyframes",
                )
            ],
        ),
        "invalid_media_query": (
            "@media (max-widht: 600px) {\n  .a { color: red; }\n}\n",
            [
                (
                    "CSS-INVALID_MEDIA_QUERY",
                    "error",
                    "medium",
                    1,
                    "invalid_media_query",
                )
            ],
        ),
        "conflicting_layout": (
            ".a {\n  display: flex;\n  float: left;\n}\n",
            [
                (
                    "CSS-CONFLICTING_LAYOUT",
                    "error",
                    "medium",
                    3,
                    "conflicting_layout",
                )
            ],
        ),
    },
}


def _diagnostics(language: str, source: str) -> list[dict[str, Any]]:
    result = validate_source(
        source,
        requested_language=language,
        path=f"sample.{language}",
        context=ValidationContext(path=f"sample.{language}"),
        chunking=False,
    )
    return aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language=language,
        provenance=("validator",),
    ).issues


def _canonical_diagnostics(language: str, source: str):
    result = validate_source(
        source,
        requested_language=language,
        path=f"sample.{language}",
        context=ValidationContext(path=f"sample.{language}"),
        chunking=False,
    )
    return aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language=language,
        provenance=("validator",),
    ).diagnostics


@pytest.mark.parametrize(
    ("language", "scenario"),
    [
        (language, scenario)
        for language, scenarios in CASES.items()
        for scenario in scenarios
    ],
)
def test_rule_id_matrix_has_exact_diagnostics(
    language: str,
    scenario: str,
) -> None:
    source, expected = CASES[language][scenario]
    issues = _diagnostics(language, source)

    actual = [
        (
            issue["rule_id"],
            issue["kind"],
            issue["severity"],
            issue["line"],
            issue["cause"],
        )
        for issue in issues
    ]

    assert actual == expected
    assert len(issues) == len(expected)


@pytest.mark.parametrize("language", sorted(CASES))
def test_duplicate_findings_from_two_analyzers_collapse_to_one(
    language: str,
) -> None:
    expected_rule, expected_kind, severity, line, cause = CASES[language][
        "single_error"
    ][1][0]

    issue = {
        "severity": severity,
        "message": f"{cause} duplicated across analyzers",
        "line": line,
        "cause": cause,
        "language": language,
        "file": f"sample.{language}",
    }
    aggregated = aggregate(
        [
            {**issue, "provenance": ["language_agent"]},
            {**issue, "provenance": ["code_agent"]},
        ],
        default_language=language,
    )

    assert aggregated.total_issues == 1
    diagnostic = aggregated.diagnostics[0]
    assert diagnostic.rule_id == expected_rule
    assert diagnostic.kind == expected_kind
    assert diagnostic.severity == severity
    assert diagnostic.line == line
    assert diagnostic.cause == cause
    assert diagnostic.provenance == ("code_agent", "language_agent")
    assert aggregated.issue_counts == {
        "total": 1,
        "errors": 1 if expected_kind == "error" else 0,
        "recommendations": 1 if expected_kind == "recommendation" else 0,
        "by_severity": {severity: 1},
        "by_state": {"detected": 1},
    }


@pytest.mark.parametrize("language", sorted(CASES))
def test_clean_source_has_no_diagnostics_and_complete_validation(
    language: str,
) -> None:
    """No error means an empty list plus an explicit ``complete`` analysis."""
    source, expected = CASES[language]["clean"]
    assert expected == []

    result = validate_source(
        source,
        requested_language=language,
        path=f"sample.{language}",
        context=ValidationContext(path=f"sample.{language}"),
    )
    aggregated = aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language=language,
        provenance=("validator",),
    )
    issues = aggregated.issues

    assert issues == []
    assert result.metadata["analysis_completeness"] == "complete"
    assert result.metadata["source_truncated"] is False


@pytest.mark.parametrize("language", sorted(CASES))
def test_repeated_findings_on_different_lines_keep_separate_occurrences(
    language: str,
) -> None:
    """The same problem on two lines is two occurrences, never collapsed."""
    source, expected = CASES[language]["repeated_lines"]
    assert len(expected) == 2

    issues = _diagnostics(language, source)
    diagnostics = _canonical_diagnostics(language, source)

    assert len(issues) == 2
    assert len({diagnostic.base_id for diagnostic in diagnostics}) == 1
    assert {diagnostic.occurrence for diagnostic in diagnostics} == {1, 2}
    assert len({diagnostic.id for diagnostic in diagnostics}) == 2
    assert {issue["line"] for issue in issues} == {
        expected[0][3],
        expected[1][3],
    }
