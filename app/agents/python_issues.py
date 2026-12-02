"""Shared enrichment for Python syntax errors reported by the legacy agents.

``CodeAgent``, ``TestAgent`` and ``DocsAgent`` historically returned only
``severity``/``message``/``line``. The extra fields below are additive: the
legacy fields keep their exact values and the serializer omits any new field
whose value is unavailable.
"""

from __future__ import annotations

from typing import Any

PYTHON_SYNTAX_CAUSE = "python_syntax"
#: Canonical rule id (see ``app/diagnostics/catalog.py``). The same value the
#: catalog derives for the Python validator, so a syntax error reported by the
#: legacy agents collapses into one diagnostic with the validator finding.
PYTHON_SYNTAX_RULE_ID = "PY-PYTHON_SYNTAX"


def syntax_error_issue(exc: SyntaxError) -> dict[str, Any]:
    """Return the enriched issue for a Python ``SyntaxError``.

    The message mirrors the deterministic Python validator
    (``"Python syntax error: <msg>"``). Sharing message, cause, rule id and
    position lets the aggregator merge the three legacy agents and the
    validator into a single diagnostic with three provenances.
    """
    issue: dict[str, Any] = {
        "severity": "critical",
        "message": f"Python syntax error: {exc.msg}",
        "line": exc.lineno,
        "cause": PYTHON_SYNTAX_CAUSE,
        "rule_id": PYTHON_SYNTAX_RULE_ID,
        "kind": "error",
    }
    offset = getattr(exc, "offset", None)
    if isinstance(offset, int) and offset > 0:
        issue["column"] = offset
    return issue


__all__ = [
    "PYTHON_SYNTAX_CAUSE",
    "PYTHON_SYNTAX_RULE_ID",
    "syntax_error_issue",
]
