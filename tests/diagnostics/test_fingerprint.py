"""Fingerprint stability and occurrence identity tests."""

from __future__ import annotations

from app.diagnostics.fingerprint import (
    FINGERPRINT_VERSION,
    assign_ids,
    base_id_for,
    diagnostic_id,
)
from app.diagnostics.model import Diagnostic


def _diagnostic(
    *,
    line: int | None,
    column: int | None = None,
    file: str | None = "src/app.py",
    rule_id: str = "PY-UNDEFINED_NAME",
    kind: str = "error",
    anchor: str = "name 'value' is not defined",
    language: str = "python",
) -> Diagnostic:
    base_id = base_id_for(
        language=language,
        file=file,
        rule_id=rule_id,
        kind=kind,
        anchor=anchor,
    )
    return Diagnostic(
        id="",
        base_id=base_id,
        fingerprint_version=FINGERPRINT_VERSION,
        language=language,
        file=file,
        line=line,
        column=column,
        severity="critical",
        kind=kind,  # type: ignore[arg-type]
        rule_id=rule_id,
        cause="undefined_name",
        message=anchor,
        code=None,
        origin="validator",
        analysis_kind="heuristic_validation",
        provenance=("code_agent",),
        occurrence=0,
        state="detected",
    )


def test_base_id_ignores_line_and_column_shift() -> None:
    before = _diagnostic(line=10, column=5)
    after = _diagnostic(line=42, column=9)

    assert before.base_id == after.base_id
    assert assign_ids([before])[0].id == assign_ids([after])[0].id


def test_distinct_occurrences_get_distinct_ids() -> None:
    first = _diagnostic(line=10)
    second = _diagnostic(line=20)

    assert first.base_id == second.base_id

    assigned = assign_ids([first, second])

    assert [item.occurrence for item in assigned] == [1, 2]
    assert assigned[0].id != assigned[1].id
    assert assigned[0].id == diagnostic_id(first.base_id, 1)


def test_assign_ids_is_idempotent() -> None:
    diagnostics = [_diagnostic(line=10), _diagnostic(line=20)]

    once = assign_ids(diagnostics)
    twice = assign_ids(once)

    assert [(item.id, item.occurrence) for item in once] == [
        (item.id, item.occurrence) for item in twice
    ]


def test_base_id_changes_with_rule_file_and_anchor() -> None:
    baseline = base_id_for(
        language="python",
        file="src/app.py",
        rule_id="PY-UNDEFINED_NAME",
        kind="error",
        anchor="name 'value' is not defined",
    )

    assert baseline != base_id_for(
        language="python",
        file="src/app.py",
        rule_id="PY-OTHER",
        kind="error",
        anchor="name 'value' is not defined",
    )
    assert baseline != base_id_for(
        language="python",
        file="src/other.py",
        rule_id="PY-UNDEFINED_NAME",
        kind="error",
        anchor="name 'value' is not defined",
    )
    assert baseline != base_id_for(
        language="python",
        file="src/app.py",
        rule_id="PY-UNDEFINED_NAME",
        kind="error",
        anchor="other",
    )


def test_base_id_normalizes_line_references() -> None:
    first = _diagnostic(
        line=10,
        anchor="'If' block opened on line 10 is not closed.",
    )
    second = _diagnostic(
        line=20,
        anchor="'If' block opened on line 20 is not closed.",
    )

    assert first.base_id == second.base_id
