"""Official ADVPL validator flag: explicit failure, never silent fallback."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.languages.registry as registry_module
from app.languages.registry import validate_source
from app.languages.validators.advpl_official import (
    OfficialAdvplValidatorUnavailable,
    get_official_validator,
)

ADVPL_SOURCE = "User Function X()\nLocal nValue := 1\nReturn nValue\n"


def test_official_validator_is_none_when_the_flag_is_disabled() -> None:
    settings = SimpleNamespace(advpl_official_validation_enabled=False)

    assert get_official_validator(settings) is None


def test_enabled_official_validator_fails_explicitly() -> None:
    settings = SimpleNamespace(advpl_official_validation_enabled=True)

    with pytest.raises(OfficialAdvplValidatorUnavailable):
        get_official_validator(settings)


def test_enabled_and_unavailable_marks_the_analysis_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        registry_module,
        "_settings",
        lambda: SimpleNamespace(
            advpl_official_validation_enabled=True,
            analysis_chunking_enabled=True,
        ),
    )

    result = validate_source(ADVPL_SOURCE, requested_language="advpl")

    assert result.metadata["score_status"] == "unavailable"
    assert result.metadata["analysis_completeness"] == "incomplete"
    assert result.metadata["official_validation"] == {
        "enabled": True,
        "available": False,
        "reason": "The official ADVPL validator is not available in this build.",
    }
    assert "official_validation" in result.metadata["checks_disabled"]
    assert any(
        reason.startswith("official_validator_unavailable:")
        for reason in result.metadata["completeness_reasons"]
    )
    assert [issue.cause for issue in result.issues] == [
        "official_validator_unavailable"
    ]
    # No heuristic finding is presented as if official validation had run.
    assert result.issues[0].severity == "high"
