"""Canonical aggregation: deduplication, provenance and single counting."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping

from app.diagnostics.catalog import resolve_kind, resolve_rule_id
from app.diagnostics.fingerprint import (
    FINGERPRINT_VERSION,
    assign_ids,
    base_id_for,
)
from app.diagnostics.model import Diagnostic, DiagnosticState
from app.diagnostics.text import normalize_anchor

_VALID_STATES: frozenset[str] = frozenset(
    {
        "detected",
        "corrected",
        "not_corrected",
        "not_verifiable",
        "false_positive",
        "regressed",
    }
)
_LANGUAGE_KEYS: frozenset[str] = frozenset(
    {"python", "advpl", "javascript", "html", "css"}
)


@dataclass(frozen=True, slots=True)
class AggregatedResult:
    """Deduplicated diagnostics plus the canonical counts derived from them."""

    diagnostics: tuple[Diagnostic, ...]

    @property
    def total_issues(self) -> int:
        return len(self.diagnostics)

    @property
    def issues(self) -> list[dict[str, Any]]:
        return [diagnostic.as_issue_dict() for diagnostic in self.diagnostics]

    @property
    def issue_counts(self) -> dict[str, Any]:
        errors = sum(1 for item in self.diagnostics if item.kind == "error")
        recommendations = self.total_issues - errors
        severities = Counter(
            str(item.severity).lower() for item in self.diagnostics
        )
        states = Counter(item.state for item in self.diagnostics)
        return {
            "total": self.total_issues,
            "errors": errors,
            "recommendations": recommendations,
            "by_severity": dict(sorted(severities.items())),
            "by_state": dict(sorted(states.items())),
        }

    @property
    def diagnostics_metadata(self) -> dict[str, Any]:
        rules = Counter(item.rule_id for item in self.diagnostics)
        return {
            "version": FINGERPRINT_VERSION,
            "total": self.total_issues,
            "unique_base_ids": len({item.base_id for item in self.diagnostics}),
            "by_rule": dict(sorted(rules.items())),
        }


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _as_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _provenance_for(
    issue: Mapping[str, Any],
    fallback: Iterable[str],
) -> tuple[str, ...]:
    raw = issue.get("provenance")
    values: list[str] = []
    if isinstance(raw, (list, tuple, set)):
        values.extend(str(item) for item in raw if str(item).strip())
    elif isinstance(raw, str) and raw.strip():
        values.append(raw.strip())
    if not values:
        agent = _as_text(issue.get("agent"))
        if agent:
            values.append(agent)
    if not values:
        values.extend(str(item) for item in fallback if str(item).strip())
    return tuple(sorted(set(values)))


def _canonical_diagnostic(
    issue: Mapping[str, Any],
    *,
    default_language: str | None,
    default_provenance: Iterable[str],
) -> Diagnostic:
    provenance = _provenance_for(issue, default_provenance)
    source_agent = provenance[0] if len(provenance) == 1 else None
    language = (
        _as_text(issue.get("language"))
        or default_language
        or "unknown"
    )
    rule_id = resolve_rule_id(
        issue,
        language=language,
        source_agent=source_agent,
    )
    kind = resolve_kind(issue, rule_id)
    message = str(issue.get("message") or "")
    anchor_source = issue.get("anchor")
    anchor = (
        anchor_source
        if isinstance(anchor_source, str) and anchor_source.strip()
        else normalize_anchor(message)
    )
    file = _as_text(issue.get("file"))
    base_id = base_id_for(
        language=language,
        file=file,
        rule_id=rule_id,
        kind=kind,
        anchor=anchor,
    )
    state = _as_text(issue.get("state")) or "detected"
    if state not in _VALID_STATES:
        state = "detected"

    return Diagnostic(
        id="",
        base_id=base_id,
        fingerprint_version=FINGERPRINT_VERSION,
        language=language,
        file=file,
        line=_as_int(issue.get("line")),
        column=_as_int(issue.get("column")),
        severity=str(issue.get("severity") or "info"),
        kind=kind,  # type: ignore[arg-type]
        rule_id=rule_id,
        cause=_as_text(issue.get("cause")),
        message=message,
        code=_as_text(issue.get("code")),
        origin=_as_text(issue.get("origin")),
        analysis_kind=_as_text(issue.get("analysis_kind")),
        provenance=provenance,
        occurrence=0,
        state=state,  # type: ignore[arg-type]
    )


def _merge_provenance(
    current: Diagnostic,
    incoming: Diagnostic,
) -> Diagnostic:
    """Merge the provenance of two reports of the same positioned finding."""
    merged = tuple(sorted(set(current.provenance) | set(incoming.provenance)))
    updates: dict[str, Any] = {"provenance": merged}
    for field in ("cause", "code", "origin", "analysis_kind"):
        if getattr(current, field) is None and getattr(incoming, field) is not None:
            updates[field] = getattr(incoming, field)
    return replace(current, **updates)


def aggregate(
    issues: Iterable[Mapping[str, Any]],
    default_language: str | None = None,
    provenance: Iterable[str] = (),
) -> AggregatedResult:
    """Canonicalize, deduplicate and count issues.

    Two reports of the same problem at the same position are merged and their
    provenance is unioned. The same problem at two different positions remains
    two occurrences with different ids.
    """
    by_position: dict[
        tuple[str, str | None, str, int | None, int | None],
        Diagnostic,
    ] = {}
    order: list[tuple[str, str | None, str, int | None, int | None]] = []

    for raw in issues:
        if not isinstance(raw, Mapping):
            continue
        diagnostic = _canonical_diagnostic(
            raw,
            default_language=default_language,
            default_provenance=provenance,
        )
        position_key = (
            diagnostic.language,
            diagnostic.file,
            diagnostic.base_id,
            diagnostic.line,
            diagnostic.column,
        )
        existing = by_position.get(position_key)
        if existing is None:
            by_position[position_key] = diagnostic
            order.append(position_key)
        else:
            by_position[position_key] = _merge_provenance(existing, diagnostic)

    numbered = assign_ids(by_position[key] for key in order)

    # Defensive: the position key makes this unique today, but the canonical
    # contract is dedup by (language, file, base_id, occurrence). Keeping the
    # explicit dedup here documents and enforces that contract.
    unique: dict[tuple[str, str | None, str, int], Diagnostic] = {}
    for diagnostic in numbered:
        key = (
            diagnostic.language,
            diagnostic.file,
            diagnostic.base_id,
            diagnostic.occurrence,
        )
        current = unique.get(key)
        if current is None:
            unique[key] = diagnostic
        else:
            merged = _merge_provenance(current, diagnostic)
            unique[key] = merged

    ordered = sorted(
        unique.values(),
        key=lambda item: (
            item.language,
            item.file or "",
            item.line is None,
            item.line or 0,
            item.column or 0,
            item.rule_id,
            item.message,
            item.occurrence,
            item.id,
        ),
    )
    return AggregatedResult(diagnostics=tuple(ordered))


def aggregate_analyses(
    analyses: Any,
    default_language: str | None = "python",
) -> AggregatedResult:
    """Aggregate the ``analyses`` mapping returned by the report agents."""
    if not isinstance(analyses, Mapping):
        return AggregatedResult(diagnostics=())

    tagged: list[dict[str, Any]] = []
    for key, analysis in analyses.items():
        if not isinstance(analysis, Mapping):
            continue
        agent = _as_text(analysis.get("agent")) or str(key)
        language = (
            _as_text(analysis.get("language"))
            or (str(key) if str(key) in _LANGUAGE_KEYS else None)
            or default_language
        )
        raw_issues = analysis.get("issues")
        if not isinstance(raw_issues, (list, tuple)):
            continue
        for issue in raw_issues:
            if not isinstance(issue, Mapping):
                continue
            item = dict(issue)
            item.setdefault("language", language)
            item.setdefault("agent", agent)
            item.setdefault("provenance", [agent])
            tagged.append(item)

    return aggregate(tagged, default_language=default_language)


__all__ = ["AggregatedResult", "aggregate", "aggregate_analyses"]
