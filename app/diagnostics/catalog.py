"""Canonical rule ids and diagnostic kinds.

Validators provide a ``cause`` (and sometimes a curated ``rule_id``). The
catalog turns those into a stable, language-prefixed rule id and decides whether
the finding blocks the analysis (``error``) or is only an improvement
(``recommendation``).
"""

from __future__ import annotations

from typing import Any, Mapping

from app.diagnostics.text import slugify

_LANGUAGE_PREFIXES: dict[str, str] = {
    "python": "PY",
    "advpl": "ADVPL",
    "javascript": "JS",
    "html": "HTML",
    "css": "CSS",
    "tests": "TEST",
    "test": "TEST",
    "docs": "DOC",
    "doc": "DOC",
    "ai": "AI",
}

_ERROR_SEVERITIES: frozenset[str] = frozenset(
    {"critical", "high", "medium", "warning", "error"}
)
_RECOMMENDATION_SEVERITIES: frozenset[str] = frozenset({"low", "info"})

#: Causes that are style/safety advice even when the validator labels them with
#: a blocking severity.
_RECOMMENDATION_CAUSES: frozenset[str] = frozenset(
    {
        "naming_convention",
        "global_variable",
        "important_usage",
        "debugger_statement",
        "eval_usage",
        "duplicate_dict_key",
        # Curated quality advice: these findings suggest a preferred API or
        # pattern but do not prove a correctness defect, even when the
        # validator uses a blocking-looking severity such as ``medium``.
        "deprecated_api",
        "obsolete_include",
        "api_in_loop",
        "ui_call_in_transaction",
    }
)

#: Causes that must remain blocking even when another rule would soften them.
_ERROR_CAUSES: frozenset[str] = frozenset({"unverified_totvs_api"})

_RECOMMENDATION_RULE_PREFIXES: tuple[str, ...] = ("DOC-", "TEST-")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def canonical_cause(issue: Mapping[str, Any]) -> str:
    """Return the issue cause, falling back to a slug of the message."""
    cause = _text(issue.get("cause"))
    if cause:
        return cause
    return slugify(_text(issue.get("message"))) or "unknown"


def _prefix_for(
    issue: Mapping[str, Any],
    *,
    language: str | None,
    source_agent: str | None,
) -> str:
    has_cause = bool(_text(issue.get("cause")))
    agent = _text(source_agent).lower()
    if agent.endswith("_agent"):
        agent = agent[: -len("_agent")]
    # Docs/test findings without a validator cause are specific to the
    # documentation/test checks, so they get their own namespace. A finding
    # with an explicit cause (for example a Python syntax error) is always
    # namespaced by language, which is what lets the same error collapse across
    # the code/test/docs agents.
    if not has_cause and agent in {"tests", "test"}:
        return "TEST"
    if not has_cause and agent in {"docs", "doc"}:
        return "DOC"
    resolved_language = _text(language or issue.get("language")).lower()
    if resolved_language in _LANGUAGE_PREFIXES:
        return _LANGUAGE_PREFIXES[resolved_language]
    if agent in _LANGUAGE_PREFIXES:
        return _LANGUAGE_PREFIXES[agent]
    return "AI"


def resolve_rule_id(
    issue: Mapping[str, Any],
    language: str | None = None,
    source_agent: str | None = None,
) -> str:
    """Return the canonical rule id for ``issue``.

    An explicit, curated rule id (``CA1001``...) is preserved. Otherwise the
    fallback is ``<PREFIX>-<CAUSE>`` with the prefix selected from the language
    (or from the docs/test agent when the issue has no validator cause).
    """
    explicit = _text(issue.get("rule_id"))
    if explicit:
        return explicit

    cause = canonical_cause(issue)
    prefix = _prefix_for(
        issue,
        language=language,
        source_agent=source_agent,
    )
    return f"{prefix}-{slugify(cause)}"[:64]


def resolve_kind(
    issue: Mapping[str, Any],
    rule_id: str,
) -> str:
    """Return ``error`` or ``recommendation`` for one issue."""
    explicit = _text(issue.get("kind")).lower()
    if explicit in {"error", "recommendation"}:
        return explicit

    upper_rule = rule_id.upper()
    if upper_rule.startswith(_RECOMMENDATION_RULE_PREFIXES):
        return "recommendation"

    cause = _text(issue.get("cause")).lower()
    if cause in _ERROR_CAUSES:
        return "error"
    if cause in _RECOMMENDATION_CAUSES:
        return "recommendation"

    severity = _text(issue.get("severity")).lower()
    if severity in _RECOMMENDATION_SEVERITIES:
        return "recommendation"
    if severity in _ERROR_SEVERITIES:
        return "error"

    # Unknown severity: fail safe by treating the finding as an error, since
    # hiding a potential blocking problem is worse than an extra warning.
    return "error"


__all__ = [
    "canonical_cause",
    "resolve_kind",
    "resolve_rule_id",
]
