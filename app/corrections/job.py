"""Persistence helpers for resumeable correction jobs.

Jobs are deliberately worker-free: the serverless deployment only has request
handlers. ``GET`` is read-only; each ``POST .../advance`` executes exactly one
engine iteration under an optimistic lease. A crashed invocation leaves an
expired lease, and the next advance resumes from ``current_code``/``remaining``.
"""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from app.corrections.plan import (
    Baseline,
    CorrectionPlanner,
    PlanTarget,
    WorkItem,
)
from app.diagnostics.aggregate import aggregate
from app.languages.base import LanguageIssue

#: Maximum number of iteration records kept in one job row. The engine can
#: legitimately run only ``correction_max_iterations`` times per advance, so a
#: small cap avoids an unbounded JSON value while keeping the whole history.
MAX_ITERATIONS_KEPT = 200


def code_hash(code: str) -> str:
    """Return the stable hash used for cycle detection/persistence."""
    text = "\n".join(
        line.rstrip() for line in (code or "").replace("\r\n", "\n").splitlines()
    )
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def lease_expiry(seconds: float, *, now: datetime | None = None) -> datetime:
    """Return the UTC instant when a lease acquired now expires."""
    current = now or datetime.now(timezone.utc)
    return current + timedelta(seconds=max(0.0, float(seconds)))


def baseline_to_json(baseline: Baseline) -> dict[str, Any]:
    """Serialize the parts of the baseline a resumed job needs."""
    return {
        "issues": [issue.as_dict() for issue in baseline.issues],
        "validator_available": bool(baseline.validator_available),
        "language": baseline.language,
    }


def baseline_from_json(data: Mapping[str, Any] | None) -> Baseline:
    """Rebuild the canonical baseline from a persisted job payload."""
    if not isinstance(data, Mapping):
        return Baseline(
            result=None,
            diagnostics=(),
            issues=(),
            validator_available=False,
        )
    raw_issues = data.get("issues")
    issues: list[LanguageIssue] = []
    if isinstance(raw_issues, (list, tuple)):
        for item in raw_issues:
            if isinstance(item, Mapping):
                issues.append(LanguageIssue(**dict(item)))
    aggregated = aggregate(issue.as_dict() for issue in issues)
    return Baseline(
        result=None,
        diagnostics=aggregated.diagnostics,
        issues=tuple(issues),
        validator_available=bool(data.get("validator_available", False)),
    )


def targets_to_json(targets: Sequence[PlanTarget]) -> list[dict[str, Any]]:
    """Serialize targets/remaining targets."""
    return [target.as_dict() for target in targets]


def targets_from_json(data: Any) -> list[PlanTarget]:
    """Deserialize a persisted target list, ignoring malformed entries."""
    if not isinstance(data, (list, tuple)):
        return []
    targets: list[PlanTarget] = []
    for item in data:
        if not isinstance(item, Mapping):
            continue
        try:
            targets.append(PlanTarget.from_dict(item))
        except Exception:  # noqa: BLE001 - one malformed row must not kill the job
            continue
    return targets


def iterations_to_json(iterations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return a bounded copy of the iteration history."""
    return [dict(item) for item in list(iterations)[-MAX_ITERATIONS_KEPT:]]


def next_progress(
    planner: CorrectionPlanner,
    *,
    source: str,
    language: str,
    file: str | None,
    remaining: Sequence[PlanTarget],
    iteration: int,
    max_iterations: int,
    status: str,
) -> dict[str, Any]:
    """Describe the next unit of work without mutating anything."""
    item: WorkItem | None = planner.next_work_item(
        source,
        language=language,
        remaining=remaining,
        batch_index=iteration,
    )
    if status in {"complete", "failed", "blocked"} or item is None:
        next_action = (
            status if status in {"complete", "failed", "blocked"} else "complete"
        )
        return {
            "iteration": iteration,
            "max_iterations": max_iterations,
            "file": file,
            "block": None,
            "block_start_line": None,
            "block_end_line": None,
            "state": status,
            "next_action": next_action,
            "remaining_targets": len(remaining),
            "completed_targets": 0,
        }
    return {
        "iteration": iteration,
        "max_iterations": max_iterations,
        "file": file,
        "block": item.block_label,
        "block_start_line": item.chunk.start_line if item.chunk else None,
        "block_end_line": item.chunk.end_line if item.chunk else None,
        "state": status,
        "next_action": "advance",
        "remaining_targets": len(remaining),
        "completed_targets": 0,
    }


def now_utc() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def monotonic() -> float:
    """Indirection that keeps tests able to freeze time if needed."""
    return time.monotonic()


__all__ = [
    "MAX_ITERATIONS_KEPT",
    "baseline_from_json",
    "baseline_to_json",
    "code_hash",
    "iterations_to_json",
    "lease_expiry",
    "monotonic",
    "next_progress",
    "now_utc",
    "targets_from_json",
    "targets_to_json",
]
