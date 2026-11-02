"""Iterative, verifiable corrections (Fase 4).

The provider used here is a deterministic queue/parser; no network access and
no real provider is modified.
"""

from __future__ import annotations

import json
import re
from typing import Iterable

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
from app.languages.base import LanguageIssue, ValidationResult
from app.llm.base import LLMProvider, LLMResponse
from app.schemas.correction import CorrectionCreate, CorrectionIssueRef
from app.services.correction_prompt import BLOCK_END, BLOCK_START, SOURCE_END, SOURCE_START
from app.services.correction_service import CorrectionService
from app.services.llm_service import LLMService
from tests.fixtures.generators import generate_html, generate_python


TWENTY_FIVE_IMAGES = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Doc</title>\n</head>\n<body>\n"
    + "\n".join(f'<img src="{index}.png">' for index in range(25))
    + "\n</body>\n</html>\n"
)

ONE_IMAGE = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>Doc</title>\n</head>\n<body>\n"
    '<img src="a.png">\n'
    "</body>\n</html>\n"
)

ONE_IMAGE_WITH_REGRESSION = ONE_IMAGE.replace(
    '<img src="a.png">',
    '<img src="a.png" alt="Imagem A">\n<div>',
)

BROKEN_PYTHON = "def compute_total(items)\n    return sum(items)\n"

_ISSUE_LINE_RE = re.compile(r'"line":\s*(\d+)')
_BLOCK_RANGE_RE = re.compile(r"block: lines (\d+)-(\d+)")


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start) + len(start)
    finish = text.index(end)
    body = text[begin:finish]
    if body.startswith("\n"):
        body = body[1:]
    if body.endswith("\n"):
        body = body[:-1]
    return body


def _fix_lines(source: str, line_numbers: Iterable[int], offset: int = 0) -> str:
    lines = source.splitlines(keepends=True)
    for global_line in line_numbers:
        index = global_line - offset - 1
        if not (0 <= index < len(lines)):
            continue
        current = lines[index]
        if "<img " in current and "alt=" not in current:
            lines[index] = current.replace(">", ' alt="Fixed">', 1)
        elif "missing_generated_" in current:
            indent = current[: len(current) - len(current.lstrip())]
            lines[index] = f"{indent}missing = 0\n"
        elif "return 10 / 0" in current:
            indent = current[: len(current) - len(current.lstrip())]
            lines[index] = f"{indent}return 10\n"
    return "".join(lines)


class _TargetAwareProvider(LLMProvider):
    """Fix exactly the lines listed in the prompt (whole file or block)."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        self.prompts.append(prompt)
        line_numbers = [int(value) for value in _ISSUE_LINE_RE.findall(prompt)]
        if BLOCK_START in prompt:
            block = _between(prompt, BLOCK_START, BLOCK_END)
            match = _BLOCK_RANGE_RE.search(prompt)
            start = int(match.group(1)) if match else 1
            corrected = _fix_lines(block, line_numbers, offset=start - 1)
            content = {
                "corrected_block": corrected,
                "explanation": "Fixed the listed block issues.",
            }
        else:
            source = _between(prompt, SOURCE_START, SOURCE_END)
            corrected = _fix_lines(source, line_numbers)
            content = {
                "corrected_code": corrected,
                "explanation": "Fixed the listed issues.",
            }
        return LLMResponse(content=json.dumps(content), model="fake")


MIXED_PYTHON = (
    "def total(items):\n"
    "    return 10 / 0\n"
    "\n"
    "result = missing_name\n"
)

MIXED_PYTHON_ISSUES = [
    CorrectionIssueRef(
        message="Division by zero using the '/' operator.",
        severity="high",
        line=2,
        cause="division_by_zero",
    ),
    CorrectionIssueRef(
        message="Name 'missing_name' is used but not defined in an enclosing scope.",
        severity="high",
        line=4,
        cause="undefined_name",
    ),
    # Never reported by the validator: it can only become ``not_verifiable``.
    # ``low`` makes it the LAST batch, so the test also proves a pending target
    # is not classified by another batch as a side effect before its own attempt.
    CorrectionIssueRef(
        message="Unused variable 'value'",
        severity="low",
        line=3,
    ),
]


class _MixedTargetProvider(LLMProvider):
    """Fix the listed validator findings and always change the file."""

    def __init__(self) -> None:
        self.calls = 0
        self.requested_lines: list[list[int]] = []

    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        self.calls += 1
        lines_requested = [int(value) for value in _ISSUE_LINE_RE.findall(prompt)]
        self.requested_lines.append(lines_requested)
        source = _between(prompt, SOURCE_START, SOURCE_END)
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


class _NonResolvingProvider(LLMProvider):
    """Change the file every call without fixing the reported problem."""

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        self.calls += 1
        source = _between(prompt, SOURCE_START, SOURCE_END)
        corrected = source + f"# attempt {self.calls}\n"
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": corrected,
                    "explanation": "Attempted a change.",
                }
            ),
            model="fake",
        )


class _IdenticalProvider(LLMProvider):
    """Return the original file unchanged (cycle)."""

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        self.calls += 1
        source = _between(prompt, SOURCE_START, SOURCE_END)
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": source,
                    "explanation": "No change was necessary.",
                }
            ),
            model="fake",
        )


class _RegressionProvider(LLMProvider):
    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": ONE_IMAGE_WITH_REGRESSION,
                    "explanation": "Fixed the image.",
                }
            ),
            model="fake",
        )


class _SingleResponseProvider(LLMProvider):
    def __init__(self, response: str) -> None:
        self.response = response

    async def generate(self, prompt: str, *, system_prompt: str | None = None) -> LLMResponse:
        return LLMResponse(content=self.response, model="fake")


@pytest_asyncio.fixture()
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'iterative.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db_session:
            yield db_session
    finally:
        await engine.dispose()


def _settings(**overrides) -> Settings:
    values = {
        "correction_max_source_bytes": 5_000_000,
        "correction_max_corrected_bytes": 5_000_000,
        "correction_batch_size": 10,
        "correction_max_iterations": 3,
        "correction_sync_budget_seconds": 30.0,
        "llm_timeout_seconds": 5.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _service(session, provider: LLMProvider, *, settings: Settings | None = None) -> CorrectionService:
    return CorrectionService(
        CorrectionRepository(session),
        AnalysisRepository(session),
        LLMService(provider),
        settings=settings or _settings(),
        provider_name="fake",
    )


def _full_request(source_code: str, *, issues=None, language="html", file="index.html") -> CorrectionCreate:
    return CorrectionCreate(
        file=file,
        language=language,
        source_code=source_code,
        mode="full",
        issues=issues or [],
    )


@pytest.mark.asyncio
async def test_full_mode_processes_25_targets_in_three_batches(session) -> None:
    provider = _TargetAwareProvider()
    service = _service(session, provider)

    correction = await service.create_full(
        _full_request(TWENTY_FIVE_IMAGES),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert validation["final_status"] == "complete"
    assert validation["status"] == "passed"
    assert validation["target_resolved"] is True
    assert len(validation["iterations"]) == 3
    assert len(provider.prompts) == 3
    assert all(record["block"] == "file" for record in validation["iterations"])
    assert validation["remaining_targets"] == []
    assert correction.corrected_code.count("alt=") == 25


@pytest.mark.asyncio
async def test_non_resolving_correction_is_partial_after_second_iteration(session) -> None:
    provider = _NonResolvingProvider()
    service = _service(
        session,
        provider,
        settings=_settings(correction_max_iterations=2),
    )

    correction = await service.create_full(
        _full_request(
            BROKEN_PYTHON,
            language="python",
            file="src/calc.py",
            issues=[
                CorrectionIssueRef(
                    message="Python syntax error: expected ':'",
                    severity="critical",
                    line=1,
                    code="python_syntax",
                )
            ],
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert provider.calls == 2
    assert len(validation["iterations"]) == 2
    assert validation["final_status"] == "partial"
    assert validation["target_resolved"] is False
    assert validation["remaining_targets"]
    assert all(
        state == "not_corrected"
        for record in validation["iterations"]
        for state in record["states"].values()
    )


@pytest.mark.asyncio
async def test_identical_response_stops_as_blocked_cycle(session) -> None:
    provider = _IdenticalProvider()
    service = _service(session, provider)

    correction = await service.create_full(
        _full_request(
            BROKEN_PYTHON,
            language="python",
            file="src/calc.py",
            issues=[
                CorrectionIssueRef(
                    message="Python syntax error: expected ':'",
                    severity="critical",
                    line=1,
                    code="python_syntax",
                )
            ],
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert validation["final_status"] == "blocked"
    assert validation["final_reason"] == "cycle"
    assert validation["iterations"][-1]["reason"] == "cycle"
    assert "cycle" in validation["summary"]
    assert provider.calls < 3


@pytest.mark.asyncio
async def test_regression_reverts_the_block_and_reports_the_new_issue(session) -> None:
    service = _service(session, _RegressionProvider())

    correction = await service.create_full(
        _full_request(ONE_IMAGE),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert correction.corrected_code == ONE_IMAGE
    assert validation["final_status"] == "failed"
    assert validation["target_resolved"] is False
    assert [issue["cause"] for issue in validation["issues_new"]] == [
        "unclosed_tag"
    ]
    assert validation["iterations"][0]["reverted"] is True
    assert "regressed" in validation["diagnostic_states"].values()


@pytest.mark.asyncio
@pytest.mark.slow
async def test_large_file_is_corrected_by_blocks_without_truncation(session) -> None:
    generated = generate_python(9_000)
    provider = _TargetAwareProvider()
    service = _service(session, provider)

    correction = await service.create_full(
        _full_request(
            generated.source,
            language="python",
            file="src/generated.py",
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert len(validation["iterations"]) == 3
    assert all(
        record["block_start_line"] is not None
        for record in validation["iterations"]
    )
    # The file was re-mounted, never truncated: same line count, the final
    # line is intact, and only listed lines were rewritten.
    assert correction.corrected_code.count("\n") == generated.source.count("\n")
    assert correction.corrected_code.endswith(generated.source.splitlines()[-1] + "\n")
    assert validation["final_status"] in {"partial", "failed", "blocked"}


@pytest.mark.asyncio
async def test_target_without_validator_is_not_verifiable(
    session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.correction_service as correction_service_module

    def unknown_validation(source: str, **kwargs):
        return ValidationResult(
            language="unknown",
            detection=kwargs.get("detection"),
            issues=(),
            metadata={"validator": None, "score_status": "skipped"},
        )

    monkeypatch.setattr(
        correction_service_module,
        "validate_source",
        unknown_validation,
    )
    service = _service(
        session,
        _SingleResponseProvider(
            json.dumps(
                {
                    "corrected_code": "value = 2\n",
                    "explanation": "Changed the value.",
                }
            )
        ),
    )

    correction = await service.create_full(
        _full_request(
            "value = 1\n",
            language="python",
            file="src/value.py",
            issues=[
                CorrectionIssueRef(
                    message="Unused variable 'value'",
                    severity="low",
                    line=1,
                )
            ],
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert validation["status"] == "not_run"
    assert validation["final_status"] == "partial"
    assert validation["remaining_targets"]
    assert all(
        state == "not_verifiable"
        for record in validation["iterations"]
        for state in record["states"].values()
    )


@pytest.mark.asyncio
async def test_target_never_reported_by_the_validator_is_not_corrected(
    session,
) -> None:
    """Absence is not evidence for an AI-only target.

    The validator has no rule for ``Unused variable``, so its disappearance
    after a provider change proves nothing. The target must stay
    ``not_verifiable`` instead of being reported as corrected.
    """
    service = _service(
        session,
        _SingleResponseProvider(
            json.dumps(
                {
                    "corrected_code": "value = 1\n",
                    "explanation": "Changed the value.",
                }
            )
        ),
        settings=_settings(correction_max_iterations=1),
    )

    correction = await service.create_full(
        _full_request(
            "value = 2\n",
            language="python",
            file="src/value.py",
            issues=[
                CorrectionIssueRef(
                    message="Unused variable 'value'",
                    severity="low",
                    line=1,
                )
            ],
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    assert validation["final_status"] == "partial"
    assert validation["target_resolved"] is False
    assert validation["issues_resolved"] == []
    assert [issue["message"] for issue in validation["remaining_targets"]] == [
        "Unused variable 'value'"
    ]
    assert all(
        state == "not_verifiable"
        for record in validation["iterations"]
        for state in record["states"].values()
    )


@pytest.mark.asyncio
async def test_unverifiable_target_is_attempted_once_and_not_retried(
    session,
) -> None:
    """Retrying a target the validator never reported cannot change anything.

    The AI-only target is still attempted (it is the user's request) and stays
    in the report as ``not_verifiable``, but it leaves the work list after that
    one attempt: no extra provider call is spent on it.
    """
    provider = _MixedTargetProvider()
    service = _service(
        session,
        provider,
        settings=_settings(correction_batch_size=1, correction_max_iterations=4),
    )

    correction = await service.create_full(
        _full_request(
            MIXED_PYTHON,
            language="python",
            file="src/mixed.py",
            issues=MIXED_PYTHON_ISSUES,
        ),
        user_id="user-1",
    )

    validation = correction.post_validation
    # Two correctable targets + exactly one attempt at the AI-only target. The
    # provider changes the file on every call, so the cycle guard cannot hide a
    # retry: only dropping the target from ``remaining`` can stop it.
    assert provider.calls == 3
    assert provider.requested_lines == [[2], [4], [3]]
    assert validation["final_status"] == "partial"
    assert validation["target_resolved"] is False
    assert [issue["message"] for issue in validation["remaining_targets"]] == [
        "Unused variable 'value'"
    ]
    assert all(
        state == "not_verifiable"
        for state in validation["iterations"][-1]["states"].values()
    )
    assert "not_verifiable" in validation["diagnostic_states"].values()
