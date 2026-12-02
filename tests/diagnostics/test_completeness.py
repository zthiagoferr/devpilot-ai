"""Analysis completeness derivation tests."""

from __future__ import annotations

from app.diagnostics.completeness import derive_completeness


def test_complete_when_every_check_ran() -> None:
    result = derive_completeness(score_status="evaluated")

    assert result.status == "complete"
    assert result.reasons == ()
    assert result.complete


def test_partial_when_the_tree_was_truncated() -> None:
    result = derive_completeness(score_status="evaluated", truncated=True)

    assert result.status == "partial"
    assert result.reasons == ("tree_truncated",)


def test_partial_when_checks_are_disabled_or_score_is_partial() -> None:
    disabled = derive_completeness(
        score_status="partial",
        checks_disabled=["references"],
    )

    assert disabled.status == "partial"
    assert "score_status:partial" in disabled.reasons
    assert "checks_disabled:references" in disabled.reasons


def test_incomplete_when_the_score_was_skipped() -> None:
    result = derive_completeness(score_status="skipped")

    assert result.status == "incomplete"
    assert result.reasons == ("score_status:skipped",)


def test_incomplete_when_the_validator_was_unavailable() -> None:
    result = derive_completeness(score_status="unavailable")

    assert result.status == "incomplete"
    assert result.reasons == ("score_status:unavailable",)


def test_incomplete_with_skipped_files_or_exceeded_limits() -> None:
    files = derive_completeness(skipped_files=["a.py", "b.py"])
    limits = derive_completeness(
        limits={"max_lines": {"limit": 100, "observed": 150}}
    )

    assert files.status == "incomplete"
    assert files.reasons == ("skipped_files:2",)
    assert limits.status == "incomplete"
    assert limits.reasons == ("limit_exceeded:max_lines",)
