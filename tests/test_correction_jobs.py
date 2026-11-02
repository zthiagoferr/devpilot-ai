"""Resumeable correction jobs (Fase 4 D1).

The job API is owner-scoped, requires authentication, and advances exactly one
engine iteration per call. The provider is a deterministic fake.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.db.models import Base
from app.llm.base import LLMProvider, LLMResponse
from app.llm.fake import FakeLLMProvider
from app.services.correction_prompt import SOURCE_END, SOURCE_START
from app.services.llm_service import LLMService


BROKEN_PYTHON = "def compute_total(items)\n    return sum(items)\n"
FIXED_PYTHON = "def compute_total(items):\n    return sum(items)\n"

TWENTY_FIVE_IMAGES = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Doc</title>\n</head>\n<body>\n"
    + "\n".join(f'<img src="{index}.png">' for index in range(25))
    + "\n</body>\n</html>\n"
)

FORTY_FIVE_IMAGES = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Doc</title>\n</head>\n<body>\n"
    + "\n".join(f'<img src="{index}.png">' for index in range(45))
    + "\n</body>\n</html>\n"
)


def _payload(corrected: str = FIXED_PYTHON, explanation: str = "Fixed it.") -> str:
    return json.dumps({"corrected_code": corrected, "explanation": explanation})


_ISSUE_LINE_RE = re.compile(r'"line":\s*(\d+)')


class _BatchFixProvider(LLMProvider):
    """Fix only the image lines listed in the prompt (whole-file batches)."""

    def __init__(self) -> None:
        self.calls = 0

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        start = prompt.index(SOURCE_START) + len(SOURCE_START)
        end = prompt.index(SOURCE_END)
        source = prompt[start:end]
        if source.startswith("\n"):
            source = source[1:]
        if source.endswith("\n"):
            source = source[:-1]
        lines = source.splitlines(keepends=True)
        for value in _ISSUE_LINE_RE.findall(prompt):
            index = int(value) - 1
            if 0 <= index < len(lines) and "alt=" not in lines[index]:
                lines[index] = lines[index].replace(">", ' alt="Fixed">', 1)
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": "".join(lines),
                    "explanation": "Fixed the listed images.",
                }
            ),
            model="fake",
        )


class _TimeoutOnceProvider(LLMProvider):
    """Fail the first call with a provider timeout, then correct the file."""

    def __init__(self) -> None:
        self.calls = 0

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("provider timed out")
        return LLMResponse(content=_payload(), model="fake")


class _AlwaysTimeoutProvider(LLMProvider):
    """Fail every call with a provider timeout."""

    def __init__(self) -> None:
        self.calls = 0

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        raise TimeoutError("provider timed out")


MIXED_PYTHON = (
    "def total(items):\n"
    "    return 10 / 0\n"
    "\n"
    "result = missing_name\n"
)

MIXED_PYTHON_ISSUES = [
    {
        "message": "Division by zero using the '/' operator.",
        "severity": "high",
        "line": 2,
        "cause": "division_by_zero",
    },
    {
        "message": "Name 'missing_name' is used but not defined in an enclosing scope.",
        "severity": "high",
        "line": 4,
        "cause": "undefined_name",
    },
    # Never reported by the deterministic validator: it is a target, but it can
    # never be re-checked (``not_verifiable``). ``low`` makes it the LAST batch,
    # so the test also proves a pending target is not classified by another
    # batch as a side effect before its own attempt.
    {
        "message": "Unused variable 'value'",
        "severity": "low",
        "line": 3,
    },
]


class _MixedTargetProvider(LLMProvider):
    """Fix only the listed validator findings and always change the file.

    The trailing comment makes every answer a different normalized code, so a
    repeated call is never masked by the cycle guard: only the engine dropping
    the target from ``remaining`` can stop the retry.
    """

    def __init__(self) -> None:
        self.calls = 0
        self.requested_lines: list[list[int]] = []

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        lines_requested = [int(value) for value in _ISSUE_LINE_RE.findall(prompt)]
        self.requested_lines.append(lines_requested)
        start = prompt.index(SOURCE_START) + len(SOURCE_START)
        end = prompt.index(SOURCE_END)
        source = prompt[start:end]
        if source.startswith("\n"):
            source = source[1:]
        if source.endswith("\n"):
            source = source[:-1]
        lines = source.splitlines(keepends=True)
        for value in lines_requested:
            index = value - 1
            if not (0 <= index < len(lines)):
                continue
            if "10 / 0" in lines[index]:
                lines[index] = lines[index].replace("10 / 0", "10")
            elif "missing_name" in lines[index]:
                lines[index] = lines[index].replace("missing_name", "0")
        lines.append(f"# touch {self.calls}\n")
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": "".join(lines),
                    "explanation": "Applied the listed fixes.",
                }
            ),
            model="fake",
        )


def _use_provider(app, provider: LLMProvider) -> None:
    from app.api.corrections import get_correction_llm

    app.dependency_overrides[get_correction_llm] = lambda: LLMService(provider)


def _job_row(db_path, job_id: str) -> dict:
    connection = sqlite3.connect(db_path)
    try:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT status, iteration, max_iterations, last_error_code, "
            "targets, remaining, baseline FROM correction_jobs WHERE id = ?",
            (job_id.replace("-", ""),),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    data = dict(row)
    for field in ("targets", "remaining", "baseline"):
        data[field] = json.loads(data[field]) if data[field] else data[field]
    return data


def _body(source: str = BROKEN_PYTHON, **overrides) -> dict:
    body = {
        "analysis_id": None,
        "file": "src/calc.py",
        "language": "python",
        "source_code": source,
        "mode": "full",
        "issue": None,
        "issues": [],
    }
    body.update(overrides)
    return body


@pytest.fixture()
def job_client(tmp_path, monkeypatch):
    """Return a ``TestClient``, the owned analysis id, and the app."""
    from app.api.corrections import get_correction_llm
    from app.api.deps import get_token_verifier
    from app.core.config import get_settings
    from app.db import session as db_session

    db_path = tmp_path / "jobs.db"
    database_url = f"sqlite+aiosqlite:///{db_path}"
    original_module_url = db_session.DATABASE_URL

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("CORRECTION_RATE_LIMIT_REQUESTS", "1000")
    db_session.DATABASE_URL = database_url
    db_session._engine = None
    db_session._session_factory = None
    get_settings.cache_clear()

    sync_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()

    analysis_id = uuid4()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO analyses "
            "(id, task, project_name, source_code, user_id, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                analysis_id.hex,
                "code_analysis",
                "job-project",
                BROKEN_PYTHON,
                "user-1",
                "completed",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    from app.main import app
    from tests.fake_auth import TEST_TOKEN, FakeTokenVerifier

    app.dependency_overrides[get_token_verifier] = lambda: FakeTokenVerifier()
    app.dependency_overrides[get_correction_llm] = lambda: LLMService(
        FakeLLMProvider(response=_payload())
    )

    try:
        with TestClient(
            app,
            headers={"Authorization": f"Bearer {TEST_TOKEN}"},
        ) as client:
            yield client, str(analysis_id), app, db_path
    finally:
        app.dependency_overrides.pop(get_token_verifier, None)
        app.dependency_overrides.pop(get_correction_llm, None)
        db_session.DATABASE_URL = original_module_url
        db_session._engine = None
        db_session._session_factory = None
        get_settings.cache_clear()


def _create_job(client: TestClient, analysis_id: str | None = None, **overrides) -> dict:
    response = client.post(
        "/corrections/full/jobs",
        json=_body(analysis_id=analysis_id, **overrides),
    )
    assert response.status_code == 202, response.text
    return response.json()


def _set_lease(db_path, job_id: str, *, owner: str, expires: str) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE correction_jobs SET lease_owner = ?, lease_expires_at = ?, "
            "status = 'running' WHERE id = ?",
            (owner, expires, job_id.replace("-", "")),
        )
        connection.commit()
    finally:
        connection.close()


def test_create_job_is_202_and_get_reports_progress(job_client) -> None:
    client, analysis_id, _app, _db = job_client

    created = _create_job(client, analysis_id)

    assert created["status"] == "queued"
    assert created["job_id"] == created["id"]
    assert created["iteration"] == 0
    assert created["progress"]["next_action"] == "advance"
    assert created["progress"]["remaining_targets"] == 1

    fetched = client.get(f"/corrections/full/jobs/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == created["id"]


def test_advance_executes_exactly_one_iteration(job_client) -> None:
    client, analysis_id, _app, _db = job_client
    created = _create_job(client, analysis_id)

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["iteration"] == 1
    assert data["status"] == "complete"
    assert data["final_status"] == "complete"
    assert data["progress"]["remaining_targets"] == 0

    # Subsequent advances are idempotent reads, not new provider calls.
    again = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert again.status_code == 200
    assert again.json()["iteration"] == 1


def test_advance_processes_all_batches_in_one_iteration(job_client) -> None:
    from app.api.corrections import get_correction_llm

    client, _analysis_id, app, _db = job_client
    fixed_html = TWENTY_FIVE_IMAGES
    for index in range(25):
        fixed_html = fixed_html.replace(
            f'<img src="{index}.png">',
            f'<img src="{index}.png" alt="Image {index}">',
        )
    app.dependency_overrides[get_correction_llm] = lambda: LLMService(
        FakeLLMProvider(response=_payload(fixed_html))
    )
    created = _create_job(
        client,
        source=TWENTY_FIVE_IMAGES,
        language="html",
        file="index.html",
    )

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "complete"
    assert data["iteration"] == 1
    assert data["progress"]["remaining_targets"] == 0


def test_advance_executes_one_batch_and_resumes_on_the_next_call(job_client) -> None:
    from app.api.corrections import get_correction_llm

    client, _analysis_id, app, _db = job_client
    provider = _BatchFixProvider()
    app.dependency_overrides[get_correction_llm] = lambda: LLMService(provider)
    created = _create_job(
        client,
        source=TWENTY_FIVE_IMAGES,
        language="html",
        file="index.html",
    )

    first = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert first.status_code == 200, first.text
    assert first.json()["iteration"] == 1
    assert first.json()["status"] == "running"
    assert first.json()["progress"]["remaining_targets"] == 15
    assert provider.calls == 1

    second = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert second.json()["iteration"] == 2
    assert second.json()["progress"]["remaining_targets"] == 5

    third = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert third.json()["iteration"] == 3
    assert third.json()["status"] == "complete"
    assert third.json()["progress"]["remaining_targets"] == 0
    assert provider.calls == 3


def test_expired_lease_is_resumed(job_client) -> None:
    client, analysis_id, _app, db_path = job_client
    created = _create_job(client, analysis_id)
    _set_lease(
        db_path,
        created["id"],
        owner="user-1",
        expires="2000-01-01 00:00:00.000000",
    )

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "complete"


def test_concurrent_advance_returns_409(job_client) -> None:
    client, analysis_id, _app, db_path = job_client
    created = _create_job(client, analysis_id)
    _set_lease(
        db_path,
        created["id"],
        owner="user-1",
        expires="2999-01-01 00:00:00.000000",
    )

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 409


def test_foreign_analysis_reference_is_404(job_client) -> None:
    from tests.fake_auth import OTHER_TEST_TOKEN

    _client, analysis_id, app, _db = job_client
    other = TestClient(
        app,
        headers={"Authorization": f"Bearer {OTHER_TEST_TOKEN}"},
    )

    response = other.post(
        "/corrections/full/jobs",
        json=_body(analysis_id=analysis_id),
    )

    assert response.status_code == 404


def test_other_user_cannot_read_or_advance_the_job(job_client) -> None:
    from tests.fake_auth import OTHER_TEST_TOKEN

    client, analysis_id, app, _db = job_client
    created = _create_job(client, analysis_id)
    other = TestClient(
        app,
        headers={"Authorization": f"Bearer {OTHER_TEST_TOKEN}"},
    )

    assert other.get(f"/corrections/full/jobs/{created['id']}").status_code == 404
    assert (
        other.post(f"/corrections/full/jobs/{created['id']}/advance").status_code
        == 404
    )


def test_job_routes_require_authentication(job_client) -> None:
    _client, analysis_id, app, _db = job_client
    anonymous = TestClient(app)

    response = anonymous.post(
        "/corrections/full/jobs",
        json=_body(analysis_id=analysis_id),
    )
    assert response.status_code == 401
    assert anonymous.get(f"/corrections/full/jobs/{uuid4()}").status_code == 401
    assert (
        anonymous.post(f"/corrections/full/jobs/{uuid4()}/advance").status_code
        == 401
    )


def test_job_without_targets_is_422(job_client) -> None:
    client, _analysis_id, _app, _db = job_client

    response = client.post(
        "/corrections/full/jobs",
        json=_body("value = 1\n", file="value.py"),
    )

    assert response.status_code == 422
    assert "No issues to correct" in response.json()["detail"]


def test_job_processes_forty_five_targets_across_advances(job_client) -> None:
    """M1: the job limit must cover every target, not the synchronous default."""
    client, _analysis_id, app, db_path = job_client
    provider = _BatchFixProvider()
    _use_provider(app, provider)
    created = _create_job(
        client,
        source=FORTY_FIVE_IMAGES,
        language="html",
        file="index.html",
    )
    assert created["max_iterations"] > 30

    first = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["status"] == "running"
    assert first_data["progress"]["remaining_targets"] == 35
    assert first_data["progress"]["next_action"] == "advance"

    # Menor 2: an intermediate advance must not finalize pending targets.
    row = _job_row(db_path, created["id"])
    pending = [
        target for target in row["targets"] if target.get("state") == "detected"
    ]
    assert len(pending) == 35
    assert all(
        target.get("state") != "not_corrected" for target in row["targets"]
    )

    current = first_data
    advances = 1
    while current["progress"]["next_action"] == "advance" and advances < 20:
        response = client.post(f"/corrections/full/jobs/{created['id']}/advance")
        assert response.status_code == 200, response.text
        current = response.json()
        advances += 1

    assert current["status"] == "complete"
    assert current["final_status"] == "complete"
    assert current["progress"]["remaining_targets"] == 0
    assert current["progress"]["completed_targets"] == 45
    assert provider.calls == 5

    row = _job_row(db_path, created["id"])
    assert row["status"] == "complete"
    assert row["remaining"] == []
    assert all(
        target.get("state") == "corrected" for target in row["targets"]
    )


def test_job_does_not_retry_a_target_the_validator_never_reported(
    job_client,
    monkeypatch,
) -> None:
    """A ``not_verifiable`` target leaves ``remaining`` after one attempt.

    Before this fix the planner re-selected the AI-only target on every advance,
    spending one useless provider call per iteration up to ``max_iterations``.
    The target must stay in the report as ``not_verifiable`` and the job must
    finish ``partial`` (it was never proven corrected), not ``failed``.
    """
    from app.core.config import get_settings

    client, _analysis_id, app, db_path = job_client
    provider = _MixedTargetProvider()
    _use_provider(app, provider)
    # One target per call makes the re-selection of the AI-only target visible
    # instead of hiding it inside a batch of correctable targets.
    monkeypatch.setenv("CORRECTION_BATCH_SIZE", "1")
    get_settings.cache_clear()
    created = _create_job(
        client,
        source=MIXED_PYTHON,
        file="src/mixed.py",
        issues=MIXED_PYTHON_ISSUES,
    )
    assert created["progress"]["remaining_targets"] == 3

    first = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "running"
    assert first.json()["progress"]["remaining_targets"] == 2
    assert provider.calls == 1

    second = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "running"
    assert second.json()["progress"]["remaining_targets"] == 1
    assert provider.calls == 2

    third = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert third.status_code == 200, third.text
    data = third.json()
    assert data["status"] == "partial"
    assert data["final_status"] == "partial"
    assert data["last_error_code"] is None
    assert data["progress"]["next_action"] == "complete"
    assert data["progress"]["remaining_targets"] == 0
    # Two correctable targets + exactly ONE attempt at the AI-only target, which
    # is attempted last and never re-selected.
    assert provider.calls == 3
    assert provider.requested_lines == [[2], [4], [3]]

    # The unverifiable target is still reported, only no longer a work item.
    row = _job_row(db_path, created["id"])
    assert row["status"] == "partial"
    assert row["remaining"] == []
    states = {target["message"]: target["state"] for target in row["targets"]}
    assert states["Unused variable 'value'"] == "not_verifiable"
    assert states["Division by zero using the '/' operator."] == "corrected"
    assert (
        states["Name 'missing_name' is used but not defined in an enclosing scope."]
        == "corrected"
    )
    # The job finished long before its derived safety limit.
    assert row["iteration"] < row["max_iterations"]

    # A further advance is an idempotent read: no new provider call.
    again = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "partial"
    assert provider.calls == 3


def test_persisted_not_verifiable_target_is_never_retried(job_client) -> None:
    """A ``not_verifiable`` target left in ``remaining`` is normalized away.

    Rows written before the engine dropped such targets could still resume with
    them in ``remaining``. Resuming must not spend a provider call on them, and
    the job must end ``partial`` (nothing left to do, one target unproven).
    """
    client, _analysis_id, app, db_path = job_client
    provider = _MixedTargetProvider()
    _use_provider(app, provider)
    created = _create_job(client, source=BROKEN_PYTHON)
    row = _job_row(db_path, created["id"])
    targets = row["targets"]
    for target in targets:
        target["state"] = "not_verifiable"
        target["reason"] = "not_in_baseline"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE correction_jobs SET status = 'running', remaining = ?, "
            "targets = ? WHERE id = ?",
            (
                json.dumps(targets),
                json.dumps(targets),
                created["id"].replace("-", ""),
            ),
        )
        connection.commit()
    finally:
        connection.close()

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    data = response.json()
    assert provider.calls == 0
    assert data["status"] == "partial"
    assert data["final_status"] == "partial"
    assert data["last_error_code"] is None
    assert data["progress"]["remaining_targets"] == 0
    persisted = _job_row(db_path, created["id"])
    assert persisted["remaining"] == []
    assert persisted["targets"][0]["state"] == "not_verifiable"


def test_transient_timeout_keeps_the_job_resumable(job_client, monkeypatch) -> None:
    """M2: a provider timeout is retryable, not a permanent failure."""
    from app.core.config import get_settings

    client, _analysis_id, app, db_path = job_client
    provider = _TimeoutOnceProvider()
    _use_provider(app, provider)
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "1")
    get_settings.cache_clear()
    created = _create_job(client, source=BROKEN_PYTHON)

    first = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["status"] == "running"
    assert first_data["final_status"] is None
    assert first_data["last_error_code"] == "timeout"
    assert first_data["iteration"] == 0
    assert first_data["progress"]["next_action"] == "advance"

    row = _job_row(db_path, created["id"])
    assert row["status"] == "running"
    assert row["baseline"]["transient_attempts"] == 1
    assert row["baseline"]["transient_error"] == "timeout"

    second = client.post(f"/corrections/full/jobs/{created['id']}/advance")
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["status"] == "complete"
    assert second_data["final_status"] == "complete"
    assert second_data["iteration"] == 1
    assert second_data["last_error_code"] is None
    assert provider.calls == 2

    row = _job_row(db_path, created["id"])
    assert "transient_attempts" not in row["baseline"]


def test_repeated_transient_failures_become_failed(job_client, monkeypatch) -> None:
    """The retry allowance is bounded so a broken provider cannot loop forever."""
    from app.core.config import get_settings

    client, _analysis_id, app, db_path = job_client
    provider = _AlwaysTimeoutProvider()
    _use_provider(app, provider)
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "1")
    get_settings.cache_clear()
    created = _create_job(client, source=BROKEN_PYTHON)

    last = None
    for _ in range(3):
        last = client.post(f"/corrections/full/jobs/{created['id']}/advance")
        assert last.status_code == 200, last.text

    assert last is not None
    data = last.json()
    assert data["status"] == "failed"
    assert data["final_status"] == "failed"
    assert data["last_error_code"] == "timeout_attempts_exhausted"
    assert provider.calls == 3

    row = _job_row(db_path, created["id"])
    assert row["iteration"] == 0
    assert row["status"] == "failed"


def test_target_missing_from_remaining_is_not_assumed_corrected(job_client) -> None:
    """Menor 1: absence from ``remaining`` is not re-validation evidence."""
    client, _analysis_id, _app, db_path = job_client
    created = _create_job(client, source=BROKEN_PYTHON)
    row = _job_row(db_path, created["id"])
    targets = row["targets"]
    for target in targets:
        target["state"] = "detected"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE correction_jobs SET status = 'running', remaining = ?, "
            "targets = ? WHERE id = ?",
            (
                json.dumps([]),
                json.dumps(targets),
                created["id"].replace("-", ""),
            ),
        )
        connection.commit()
    finally:
        connection.close()

    response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    persisted = _job_row(db_path, created["id"])
    assert persisted["targets"][0]["state"] == "not_verifiable"
    assert persisted["targets"][0]["reason"] == "missing_from_remaining"


def test_lost_lease_discards_the_iteration_and_warns(
    job_client,
    monkeypatch,
    caplog,
) -> None:
    """Menor 4: a zero-rowcount update must not be reported as persisted."""
    from app.db.repositories import CorrectionJobRepository

    client, _analysis_id, _app, _db = job_client
    created = _create_job(client, source=BROKEN_PYTHON)

    async def _lost(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return False

    monkeypatch.setattr(
        CorrectionJobRepository,
        "complete_iteration",
        _lost,
    )

    with caplog.at_level(logging.WARNING):
        response = client.post(f"/corrections/full/jobs/{created['id']}/advance")

    assert response.status_code == 200, response.text
    data = response.json()
    # The response reflects the persisted resume point, never the discarded run.
    assert data["iteration"] == 0
    assert data["status"] == "running"
    assert "lost its lease" in caplog.text
