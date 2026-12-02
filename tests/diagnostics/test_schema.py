"""Schema compatibility for the additive diagnostic fields."""

from __future__ import annotations

from app.schemas.analysis import AnalysisIssue, CodeAnalysisResult


def test_legacy_issue_shape_is_unchanged() -> None:
    dumped = AnalysisIssue(severity="warning", message="Example.").model_dump()

    assert dumped == {"severity": "warning", "message": "Example.", "line": None}


def test_canonical_fields_are_serialized_when_present() -> None:
    dumped = AnalysisIssue(
        severity="critical",
        message="expected ':'",
        line=1,
        rule_id="python_syntax_error",
        id="abc123",
        kind="error",
        state="detected",
        provenance=["code_agent", "test_agent"],
        occurrence=1,
        fingerprint_version=1,
    ).model_dump()

    assert dumped["id"] == "abc123"
    assert dumped["kind"] == "error"
    assert dumped["state"] == "detected"
    assert dumped["provenance"] == ["code_agent", "test_agent"]
    assert dumped["occurrence"] == 1
    assert dumped["fingerprint_version"] == 1


def test_code_result_omits_uncomputed_counting_fields() -> None:
    dumped = CodeAnalysisResult(
        agent="code_agent",
        project_name="demo",
        score=100,
        issues=[],
        summary="ok",
    ).model_dump()

    assert "total_issues" not in dumped
    assert "issue_counts" not in dumped
    assert "analysis_completeness" not in dumped


def test_code_result_can_carry_the_canonical_counts() -> None:
    dumped = CodeAnalysisResult(
        agent="language_agent",
        project_name="demo",
        score=90,
        issues=[],
        summary="ok",
        total_issues=0,
        issue_counts={"total": 0},
        analysis_completeness="complete",
        completeness_reasons=[],
        diagnostics={"version": 1},
    ).model_dump()

    assert dumped["total_issues"] == 0
    assert dumped["issue_counts"] == {"total": 0}
    assert dumped["analysis_completeness"] == "complete"
    assert dumped["diagnostics"] == {"version": 1}
