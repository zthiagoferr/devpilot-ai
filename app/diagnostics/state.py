"""Valid lifecycle transitions for diagnostics."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.diagnostics.model import Diagnostic, DiagnosticState

_ALLOWED: dict[str, frozenset[str]] = {
    "detected": frozenset(
        {"corrected", "not_corrected", "not_verifiable", "false_positive"}
    ),
    "corrected": frozenset({"regressed", "false_positive"}),
    "not_corrected": frozenset(
        {"corrected", "not_verifiable", "false_positive"}
    ),
    "not_verifiable": frozenset(
        {"corrected", "not_corrected", "false_positive"}
    ),
    "false_positive": frozenset({"detected"}),
    "regressed": frozenset(
        {"corrected", "not_corrected", "not_verifiable", "false_positive"}
    ),
}


def can_transition(current: str, target: str) -> bool:
    """Return whether ``current -> target`` is a valid state transition."""
    if current == target and current in _ALLOWED:
        return True
    return target in _ALLOWED.get(current, frozenset())


def transition(
    diagnostic: Diagnostic,
    target: str,
) -> Diagnostic:
    """Return ``diagnostic`` in ``target`` state or raise ``ValueError``."""
    if target not in _ALLOWED:
        raise ValueError(f"Unknown diagnostic state: {target}")
    if not can_transition(diagnostic.state, target):
        raise ValueError(
            f"Invalid diagnostic transition: {diagnostic.state} -> {target}"
        )
    return replace(diagnostic, state=target)  # type: ignore[arg-type]


def allowed_targets(state: str) -> frozenset[str]:
    """Return the valid target states for ``state``."""
    return _ALLOWED.get(state, frozenset())


__all__ = ["DiagnosticState", "allowed_targets", "can_transition", "transition"]
