"""Diagnostic state transition tests."""

from __future__ import annotations

import pytest

from app.diagnostics.aggregate import aggregate
from app.diagnostics.state import can_transition, transition


def _diagnostic():
    return aggregate(
        [
            {
                "severity": "critical",
                "message": "Blocking problem.",
                "line": 1,
                "cause": "python_syntax",
                "language": "python",
            }
        ]
    ).diagnostics[0]


def test_valid_transitions_are_applied() -> None:
    diagnostic = _diagnostic()

    corrected = transition(diagnostic, "corrected")
    regressed = transition(corrected, "regressed")

    assert diagnostic.state == "detected"
    assert corrected.state == "corrected"
    assert regressed.state == "regressed"
    assert regressed.id == diagnostic.id


def test_invalid_transitions_are_rejected() -> None:
    diagnostic = _diagnostic()

    assert not can_transition("detected", "regressed")
    with pytest.raises(ValueError):
        transition(diagnostic, "regressed")
    with pytest.raises(ValueError):
        transition(diagnostic, "unknown_state")


def test_same_state_is_idempotent() -> None:
    diagnostic = _diagnostic()

    assert can_transition("detected", "detected")
    assert transition(diagnostic, "detected") == diagnostic
