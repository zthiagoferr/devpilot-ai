"""Contracts for the additive canonical-diagnostic payload.

These tests protect the wire format across versions:

* an old issue/result payload (without the additive fields) still round-trips;
* a new payload exposes every canonical field;
* the single-counting invariant holds for a real aggregated result;
* FastAPI's OpenAPI document advertises the additive fields;
* a source above the analysis capacity is reported explicitly
  (``413``/``incomplete``), never as a partial list presented as the total.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.diagnostics.aggregate import aggregate
from app.languages.base import ValidationContext
from app.languages.partition import PartitionLimits
from app.languages.registry import validate_source
from app.schemas.analysis import AnalysisIssue, CodeAnalysisResult
from app.services.analysis import AnalysisService, SourceCodeTooLargeError

LEGACY_ISSUE = {"severity": "warning", "message": "Example."}

NEW_ISSUE = {
    "severity": "high",
    "message": "Name 'total' is read but never bound.",
    "line": 3,
    "column": 12,
    "cause": "undefined_name",
    "file": "src/example.py",
    "language": "python",
    "origin": "validator",
    "analysis_kind": "heuristic_validation",
    "code": "undefined_name",
    "rule_id": "PY-UNDEFINED_NAME",
    "id": "abc123",
    "kind": "error",
    "state": "detected",
    "provenance": ["validator"],
    "occurrence": 1,
    "fingerprint_version": 1,
}

LEGACY_RESULT = {
    "agent": "language_agent",
    "project_name": "legacy",
    "score": 90,
    "issues": [LEGACY_ISSUE],
    "summary": "one issue",
}


def _aggregated_issues() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    source = "value = 10 / 0\ndata = {'a': 1, 'a': 2}\n"
    result = validate_source(
        source,
        requested_language="python",
        path="contracts.py",
        context=ValidationContext(path="contracts.py"),
    )
    aggregated = aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language="python",
        provenance=("validator",),
    )
    return list(aggregated.issues), dict(aggregated.issue_counts)


def test_legacy_issue_payload_still_serializes_and_deserializes() -> None:
    issue = AnalysisIssue.model_validate(LEGACY_ISSUE)

    assert issue.model_dump() == {
        "severity": "warning",
        "message": "Example.",
        "line": None,
    }
    # Round-trip: old JSON is still valid input for the current model.
    assert AnalysisIssue.model_validate(issue.model_dump()) == issue


def test_new_issue_payload_exposes_every_canonical_field() -> None:
    dumped = AnalysisIssue.model_validate(NEW_ISSUE).model_dump()

    for key, value in NEW_ISSUE.items():
        assert dumped[key] == value
    assert set(dumped) == set(NEW_ISSUE)


def test_legacy_code_result_payload_omits_uncomputed_counting_fields() -> None:
    result = CodeAnalysisResult.model_validate(LEGACY_RESULT)
    dumped = result.model_dump()

    assert dumped["issues"] == [LEGACY_ISSUE | {"line": None}]
    for key in (
        "total_issues",
        "issue_counts",
        "analysis_completeness",
        "completeness_reasons",
        "diagnostics",
    ):
        assert key not in dumped


def test_new_code_result_payload_carries_the_canonical_counts() -> None:
    issues, counts = _aggregated_issues()
    result = CodeAnalysisResult(
        agent="language_agent",
        project_name="contracts",
        score=75,
        issues=[AnalysisIssue.model_validate(issue) for issue in issues],
        summary="aggregated",
        total_issues=counts["total"],
        issue_counts=counts,
        analysis_completeness="complete",
        completeness_reasons=[],
        diagnostics={"version": 1, "fingerprint_version": 1},
    )
    dumped = result.model_dump()

    assert dumped["total_issues"] == len(dumped["issues"]) == counts["total"]
    assert counts["total"] == 2
    assert counts["errors"] + counts["recommendations"] == counts["total"]
    assert {issue["kind"] for issue in dumped["issues"]} == {
        "error",
        "recommendation",
    }


def test_single_counting_invariant_holds_on_a_real_payload() -> None:
    issues, counts = _aggregated_issues()

    assert counts["total"] == len(issues)
    assert counts["errors"] + counts["recommendations"] == counts["total"]
    assert counts["total"] == sum(counts["by_state"].values())
    assert len({issue["id"] for issue in issues}) == counts["total"]


def test_openapi_advertises_the_additive_fields() -> None:
    from app.main import app

    schemas = app.openapi()["components"]["schemas"]
    issue_properties = schemas["AnalysisIssue"]["properties"]
    result_properties = schemas["CodeAnalysisResult"]["properties"]

    assert {
        "id",
        "kind",
        "state",
        "provenance",
        "occurrence",
        "fingerprint_version",
        "rule_id",
        "cause",
    } <= set(issue_properties)
    assert {
        "total_issues",
        "issue_counts",
        "analysis_completeness",
        "completeness_reasons",
        "diagnostics",
    } <= set(result_properties)


def test_source_above_the_global_limit_is_rejected_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import analysis as analysis_module

    monkeypatch.setattr(
        analysis_module,
        "get_settings",
        lambda: SimpleNamespace(max_source_code_bytes=10),
    )

    with pytest.raises(SourceCodeTooLargeError):
        AnalysisService._enforce_source_code_limit("x" * 32)


def test_source_above_the_hard_capacity_is_explicitly_incomplete() -> None:
    """Above the hard limit an unsafe split must say ``incomplete``.

    The whole file is still analyzed (``source_truncated`` is false and the
    syntax error is reported), but the result never claims completeness or a
    total that was not actually observed.
    """
    limits = PartitionLimits(
        split_lines=2,
        split_bytes=10,
        hard_lines=5,
        hard_bytes=10_000,
        chunk_target_lines=2,
    )
    source = "def broken(:\n" + "".join("    x = 1\n" for _ in range(8))
    result = validate_source(
        source,
        requested_language="python",
        path="broken.py",
        context=ValidationContext(path="broken.py"),
        limits=limits,
    )

    metadata = result.metadata
    assert metadata["line_count"] == 9 > limits.hard_lines
    assert metadata["source_truncated"] is False
    assert metadata["analysis_completeness"] == "incomplete"
    assert "unsplittable" in metadata["completeness_reasons"]
    assert any(
        reason.startswith("unsplittable:")
        for reason in metadata["completeness_reasons"]
    )
    assert any(issue.cause == "python_syntax" for issue in result.issues)
