"""Regression tests reconstructed from the manual validation mission (Fase 6).

The original manual files were not part of the repository. Each fixture under
``tests/fixtures/manual_cases/`` was rebuilt from the written case description
and is registered with ``provenance="reconstructed"`` in
``tests.fixtures.manual_cases.manifest``. This module validates, for every
case:

* the diagnostics the pipeline really reports, by rule id + line + cause (never
  only a total count);
* that causes outside the reconstructed expectation do not appear;
* the iterative correction outcome with a deterministic in-process provider;
* that an unsolved problem is explicit in ``remaining_targets`` instead of
  being silently reported as corrected.

Criteria marked ``not_detected`` in the manifest are documented limitations of
the deterministic engine: they are asserted to be absent, not faked.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.db.models import Base
from app.db.repositories import AnalysisRepository, CorrectionRepository
from app.diagnostics.aggregate import aggregate
from app.languages.base import ValidationContext
from app.languages.registry import validate_source
from app.llm.fake import FakeLLMProvider
from app.schemas.correction import CorrectionCreate, CorrectionIssueRef
from app.services.correction_service import CorrectionService
from app.services.llm_service import LLMService
from tests.fixtures.manual_cases.manifest import (
    CASES,
    ManualCase,
    case_by_id,
    validate_manifest,
)

#: Cases that have at least one exact expected diagnostic.
DIAGNOSTIC_CASES = tuple(case for case in CASES if case.expected_diagnostics)
CORRECTION_CASES = tuple(case for case in CASES if case.correction is not None)
CRITERIA_CASES = tuple(case for case in CASES if case.criteria)


def _analyze(case: ManualCase) -> list[dict[str, Any]]:
    path = f"manual/case_{case.id}/{case.original}"
    result = validate_source(
        case.original_path.read_text(encoding="utf-8"),
        requested_language=case.language,
        path=path,
        context=ValidationContext(path=path),
    )
    return aggregate(
        [issue.as_dict() for issue in result.issues],
        default_language=case.language,
        provenance=("validator",),
    ).issues


def _signature(issues: list[dict[str, Any]]) -> list[tuple[str, str, int, str, str]]:
    return sorted(
        (
            str(issue["rule_id"]),
            str(issue["cause"]),
            int(issue["line"]),
            str(issue["kind"]),
            str(issue["severity"]),
        )
        for issue in issues
    )


def _expected_signature(case: ManualCase) -> list[tuple[str, str, int, str, str]]:
    return sorted(
        (
            diagnostic.rule_id,
            diagnostic.cause,
            diagnostic.line,
            diagnostic.kind,
            diagnostic.severity,
        )
        for diagnostic in case.expected_diagnostics
    )


def test_manifest_is_complete_and_auditable() -> None:
    validate_manifest()
    ids = [case.id for case in CASES]
    assert ids == ["01", "03", "04", "05", "06", "07", "08", "09", "10", "11"]
    assert "02" not in ids  # the material has no Teste 02
    assert all(case.provenance == "reconstructed" for case in CASES)
    assert len(case_by_id("09").criteria) == 12
    assert len(case_by_id("10").criteria) == 6
    assert len(case_by_id("11").criteria) == 15


def test_manifest_guard_rejects_missing_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tests.fixtures.manual_cases.manifest as manifest

    broken = replace(CASES[0], provenance="")
    monkeypatch.setattr(manifest, "CASES", (broken,))

    with pytest.raises(AssertionError, match="provenance"):
        manifest.validate_manifest()


def test_manifest_guard_rejects_missing_expected_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tests.fixtures.manual_cases.manifest as manifest

    broken = replace(
        CASES[0],
        expected_diagnostics=(),
        criteria=(),
        correction=None,
    )
    monkeypatch.setattr(manifest, "CASES", (broken,))

    with pytest.raises(AssertionError, match="expected outcome"):
        manifest.validate_manifest()


@pytest.mark.parametrize("case", DIAGNOSTIC_CASES, ids=lambda case: case.id)
def test_expected_diagnostics_match_exactly(case: ManualCase) -> None:
    """Location + rule + cause + kind + severity, and no extra finding."""
    issues = _analyze(case)

    assert _signature(issues) == _expected_signature(case)


@pytest.mark.parametrize(
    "case",
    [case for case in CASES if case.status == "resolved"],
    ids=lambda case: case.id,
)
def test_resolved_cases_have_a_clean_desired_output(case: ManualCase) -> None:
    assert case.desired is not None
    path = f"manual/case_{case.id}/{case.desired}"
    result = validate_source(
        case.read(case.desired),
        requested_language=case.language,
        path=path,
        context=ValidationContext(path=path),
    )
    assert result.issues == ()


@pytest.mark.parametrize(
    "case",
    [case for case in DIAGNOSTIC_CASES if case.desired and case.id != "06"],
    ids=lambda case: case.id,
)
def test_partial_output_keeps_the_remaining_diagnostics(case: ManualCase) -> None:
    """A correction output must not make an unresolved problem disappear."""
    issues = _analyze(case)
    expected_causes = {diagnostic.cause for diagnostic in case.expected_diagnostics}
    remaining = {
        cause
        for cause in expected_causes
        if case.correction is not None and cause in case.correction.remaining_causes
    }
    if not remaining:
        return

    path = f"manual/case_{case.id}/{case.desired}"
    result = validate_source(
        case.read(case.desired),  # type: ignore[arg-type]
        requested_language=case.language,
        path=path,
        context=ValidationContext(path=path),
    )
    found = {issue.cause for issue in result.issues}
    assert remaining <= found
    assert issues  # the original still has its findings


@pytest.mark.parametrize("case", CRITERIA_CASES, ids=lambda case: case.id)
def test_criteria_matrix_matches_what_the_engine_detects(case: ManualCase) -> None:
    """Honest matrix: detected criteria exist, limitations are really absent."""
    issues = _analyze(case)
    diagnostics = {
        (str(issue["cause"]), int(issue["line"])) for issue in issues
    }
    expected_lines = {diagnostic.line for diagnostic in case.expected_diagnostics}

    for criterion in case.criteria:
        if criterion.status == "detected":
            assert (criterion.cause, criterion.line) in diagnostics, criterion
        elif criterion.status == "not_detected":
            if criterion.cause is not None:
                assert (criterion.cause, criterion.line) not in diagnostics
            elif criterion.line not in expected_lines:
                # No other reconstructed finding shares the line: the engine
                # truly reports nothing there.
                assert all(issue["line"] != criterion.line for issue in issues), (
                    criterion
                )
        else:
            assert criterion.status == "satisfied"

    # Every case with a partially covered matrix must say so in the manifest.
    if any(
        criterion.status == "not_detected" for criterion in case.criteria
    ):
        assert case.status in {"partial", "limitation"}
        assert case.notes


def test_case_07_reports_the_ejecutar_call_as_undeclared_function() -> None:
    """The `ejecutar()` call is now detected as an undeclared function."""
    case = case_by_id("07")
    issues = _analyze(case)

    call = [
        issue
        for issue in issues
        if issue["line"] == 9 and issue["cause"] == "undeclared_function"
    ]
    assert len(call) == 1
    assert call[0]["rule_id"] == "JS-UNDECLARED_FUNCTION"
    assert call[0]["kind"] == "error"
    assert call[0]["severity"] == "high"
    assert "ejecutar" in str(call[0]["message"]).lower()
    # It must not also surface as the generic reference rule.
    assert not any(
        issue["line"] == 9 and issue["cause"] == "undeclared_reference"
        for issue in issues
    )
    assert any(
        issue["cause"] == "undeclared_reference" and issue["line"] == 3
        for issue in issues
    )
    note = " ".join(case.notes)
    assert "ejecutar()" in note


def test_case_10_now_detects_the_three_form_checks() -> None:
    """name/required/min are real diagnostics, not documented limitations."""
    case = case_by_id("10")
    issues = _analyze(case)
    by_cause = {str(issue["cause"]) for issue in issues}

    assert "input_missing_name" in by_cause
    assert "password_not_required" in by_cause
    assert "age_allows_negative" in by_cause
    assert {
        criterion.id
        for criterion in case.criteria
        if criterion.status == "detected"
    } >= {"email_missing_name", "password_not_required", "age_negative"}

    # The three checks are errors; the structural advice stays a recommendation.
    for issue in issues:
        if issue["cause"] in {
            "input_missing_name",
            "password_not_required",
            "age_allows_negative",
        }:
            assert issue["kind"] == "error"
        if issue["cause"] in {
            "missing_main",
            "missing_h1",
            "missing_fieldset",
            "password_missing_autocomplete",
        }:
            assert issue["kind"] == "recommendation"


# ---------------------------------------------------------------------------
# Correction flow (deterministic fake provider, no network)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'manual.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db_session:
            yield db_session
    finally:
        await engine.dispose()


def _settings(max_iterations: int) -> Settings:
    return Settings(
        _env_file=None,
        correction_max_source_bytes=5_000_000,
        correction_max_corrected_bytes=5_000_000,
        correction_batch_size=10,
        correction_max_iterations=max_iterations,
        correction_sync_budget_seconds=30.0,
        llm_timeout_seconds=5.0,
    )


def _service(session: AsyncSession, provider: FakeLLMProvider, case: ManualCase) -> CorrectionService:
    settings = _settings(case.correction.max_iterations if case.correction else 3)
    return CorrectionService(
        CorrectionRepository(session),
        AnalysisRepository(session),
        LLMService(provider),
        settings=settings,
        provider_name="fake",
    )


def _request(case: ManualCase) -> CorrectionCreate:
    assert case.correction is not None
    return CorrectionCreate(
        file=f"manual/case_{case.id}/{case.original}",
        language=case.language,
        source_code=case.original_path.read_text(encoding="utf-8"),
        mode="full",
        issues=[
            CorrectionIssueRef(
                message=target.message,
                severity=target.severity,
                line=target.line,
                cause=target.cause,
                rule_id=target.rule_id,
            )
            for target in case.correction.targets
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CORRECTION_CASES, ids=lambda case: case.id)
async def test_correction_flow_reports_the_expected_final_state(
    session: AsyncSession,
    case: ManualCase,
) -> None:
    assert case.correction is not None
    expected = case.correction
    output = case.read(expected.output)
    provider = FakeLLMProvider(
        response=json.dumps(
            {
                "corrected_code": output,
                "explanation": "Reconstructed correction attempt.",
            }
        )
    )
    service = _service(session, provider, case)

    correction = await service.create_full(_request(case), user_id="manual-user")

    validation = correction.post_validation
    assert validation["final_status"] == expected.final_status
    assert correction.corrected_code == output

    remaining = sorted(
        str(issue["cause"]) for issue in validation["remaining_targets"]
    )
    assert remaining == sorted(expected.remaining_causes)

    states = {
        state
        for record in validation["iterations"]
        for state in record["states"].values()
    }
    if expected.remaining_causes:
        assert validation["target_resolved"] is False
        assert "not_verifiable" in states or "not_corrected" in states
        remaining_lines = {
            issue["line"] for issue in validation["remaining_targets"]
        }
        claimed_lines = {
            issue["line"] for issue in validation["issues_resolved"]
        }
        assert not (remaining_lines & claimed_lines)
    else:
        assert validation["target_resolved"] is True
        assert validation["remaining_targets"] == []
        assert validation["final_status"] == "complete"
        assert validation["status"] == "passed"


@pytest.mark.asyncio
async def test_case_03_and_06_complete_without_hidden_remainders(
    session: AsyncSession,
) -> None:
    for case_id in ("03", "06"):
        case = case_by_id(case_id)
        assert case.correction is not None
        provider = FakeLLMProvider(
            response=json.dumps(
                {
                    "corrected_code": case.read(case.correction.output),
                    "explanation": "Reconstructed correction.",
                }
            )
        )
        correction = await _service(session, provider, case).create_full(
            _request(case),
            user_id="manual-user",
        )
        validation = correction.post_validation
        assert validation["final_status"] == "complete", case_id
        assert validation["remaining_targets"] == [], case_id
        assert validation["issues_remaining"] == [], case_id


@pytest.mark.asyncio
async def test_case_08_persisting_align_items_is_not_reported_corrected(
    session: AsyncSession,
) -> None:
    case = case_by_id("08")
    issues = _analyze(case)
    assert any(
        issue["cause"] == "invalid_value" and issue["line"] == 3
        for issue in issues
    )
    assert "align-items: middle" in case.read(case.correction.output)  # type: ignore[union-attr]

    assert case.correction is not None
    provider = FakeLLMProvider(
        response=json.dumps(
            {
                "corrected_code": case.read(case.correction.output),
                "explanation": "Fixed three findings; alignment kept.",
            }
        )
    )
    correction = await _service(session, provider, case).create_full(
        _request(case),
        user_id="manual-user",
    )
    validation = correction.post_validation
    assert validation["final_status"] == "partial"
    remaining_causes = [
        str(issue["cause"]) for issue in validation["remaining_targets"]
    ]
    assert remaining_causes == ["invalid_value"]
    assert "align-items: middle" in correction.corrected_code


@pytest.mark.asyncio
async def test_case_10_targets_are_verified_against_the_fixed_output(
    session: AsyncSession,
) -> None:
    """The three form checks are now real, verifiable targets."""
    case = case_by_id("10")
    assert case.correction is not None
    issues = _analyze(case)
    assert any(issue["cause"] == "input_missing_name" for issue in issues)
    provider = FakeLLMProvider(
        response=json.dumps(
            {
                "corrected_code": case.read(case.correction.output),
                "explanation": "Applied the reconstructed fixes.",
            }
        )
    )
    correction = await _service(session, provider, case).create_full(
        _request(case),
        user_id="manual-user",
    )
    validation = correction.post_validation

    assert validation["final_status"] == "complete"
    assert validation["target_resolved"] is True
    assert validation["remaining_targets"] == []
    resolved_causes = sorted(
        str(issue["cause"]) for issue in validation["issues_resolved"]
    )
    assert resolved_causes == [
        "age_allows_negative",
        "input_missing_name",
        "input_missing_name",
        "input_missing_name",
        "password_not_required",
    ]
    # Structural recommendations are not part of the requested targets; they
    # stay visible as remaining issues instead of being silently resolved.
    remaining_causes = {
        str(issue["cause"]) for issue in validation["issues_remaining"]
    }
    assert remaining_causes == {
        "missing_main",
        "missing_h1",
        "missing_fieldset",
        "password_missing_autocomplete",
    }


@pytest.mark.asyncio
async def test_case_10_unchanged_output_is_not_reported_corrected(
    session: AsyncSession,
) -> None:
    """Without a real fix the targets stay unresolved, never 'corrected'."""
    case = case_by_id("10")
    assert case.correction is not None
    provider = FakeLLMProvider(
        response=json.dumps(
            {
                "corrected_code": case.original_path.read_text(encoding="utf-8"),
                "explanation": "No change applied.",
            }
        )
    )
    correction = await _service(session, provider, case).create_full(
        _request(case),
        user_id="manual-user",
    )
    validation = correction.post_validation

    assert validation["final_status"] in {"partial", "blocked"}
    assert validation["target_resolved"] is False
    assert validation["issues_resolved"] == []
    assert sorted(
        str(issue["cause"]) for issue in validation["remaining_targets"]
    ) == [
        "age_allows_negative",
        "input_missing_name",
        "password_not_required",
    ]
    assert all(
        state != "corrected"
        for record in validation["iterations"]
        for state in record["states"].values()
    )

