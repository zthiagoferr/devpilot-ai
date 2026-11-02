"""Before/after diagnostic matching.

Identity is the canonical ``base_id`` (plus ``occurrence`` as a preference),
with the line used only as a proximity tie-breaker. Legacy issues that predate
fingerprints fall back to ``rule_id``/``cause``/normalized message.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.diagnostics.text import normalize_message


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Outcome of comparing two diagnostic lists."""

    matched: tuple[tuple[int, int], ...]
    resolved: tuple[int, ...]
    added: tuple[int, ...]

    @property
    def unchanged(self) -> int:
        return len(self.matched)


def _get(issue: Any, key: str) -> Any:
    if isinstance(issue, Mapping):
        return issue.get(key)
    return getattr(issue, key, None)


def base_identity(issue: Any) -> str | None:
    """Return the position-independent identity carried by ``issue``."""
    base_id = _get(issue, "base_id")
    if isinstance(base_id, str) and base_id.strip():
        return f"base:{base_id.strip()}"
    diagnostic_id = _get(issue, "id")
    if isinstance(diagnostic_id, str) and diagnostic_id.strip():
        return f"id:{diagnostic_id.strip()}"
    return None


def legacy_signature(issue: Any) -> str:
    """Return the legacy identity used when no fingerprint is available."""
    rule_id = normalize_message(_get(issue, "rule_id"))
    if rule_id:
        return f"rule:{rule_id}"
    cause = normalize_message(_get(issue, "cause"))
    if cause:
        return f"cause:{cause}"
    severity = normalize_message(_get(issue, "severity"))
    message = normalize_message(_get(issue, "message"))
    return f"message:{severity}:{message}"


def diagnostic_signature(issue: Any) -> str:
    """Return the best available identity for ``issue``."""
    return base_identity(issue) or legacy_signature(issue)


def _line_distance(before: Any, after: Any) -> int:
    first = _get(before, "line")
    second = _get(after, "line")
    if isinstance(first, int) and isinstance(second, int):
        return abs(first - second)
    if first is None and second is None:
        return 0
    # A missing position is still matchable by identity, but never preferred
    # over two known positions.
    return 1_000_000


def _occurrence(issue: Any) -> int:
    value = _get(issue, "occurrence")
    return value if isinstance(value, int) and value > 0 else 1


def _identity_map(issues: Sequence[Any]) -> dict[str, list[int]]:
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, issue in enumerate(issues):
        grouped[diagnostic_signature(issue)].append(index)
    return grouped


def match_diagnostics(
    before: Sequence[Any],
    after: Sequence[Any],
) -> MatchResult:
    """Match ``before``/``after`` diagnostics by canonical identity.

    Returns matched ``(before_index, after_index)`` pairs, the before-only
    indexes (resolved problems) and the after-only indexes (new problems).
    Occurrences are matched greedily: same occurrence first, then the nearest
    line, so a problem that merely moved lines is still the same problem.
    """
    before_by_identity = _identity_map(before)
    matched_before: set[int] = set()
    pairs: list[tuple[int, int]] = []
    added: list[int] = []

    for after_index, after_issue in enumerate(after):
        candidates = [
            index
            for index in before_by_identity.get(
                diagnostic_signature(after_issue), ()
            )
            if index not in matched_before
        ]
        if not candidates:
            added.append(after_index)
            continue

        chosen = min(
            candidates,
            key=lambda index: (
                _occurrence(before[index]) != _occurrence(after_issue),
                _line_distance(before[index], after_issue),
                index,
            ),
        )
        matched_before.add(chosen)
        pairs.append((chosen, after_index))

    resolved = [
        index for index in range(len(before)) if index not in matched_before
    ]
    return MatchResult(
        matched=tuple(sorted(pairs)),
        resolved=tuple(resolved),
        added=tuple(added),
    )


__all__ = [
    "MatchResult",
    "base_identity",
    "diagnostic_signature",
    "legacy_signature",
    "match_diagnostics",
]
