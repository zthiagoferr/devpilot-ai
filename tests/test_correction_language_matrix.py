"""Correction matrix per language: multi-stage success and regression safety.

The manual mission covers one language per case; this matrix proves the two
generic engine guarantees for Python, ADVPL, JavaScript, HTML, and CSS:

* two or more consecutive iterations can converge to ``complete`` when the
  provider fixes one batch at a time (no issue is dropped between batches);
* a correction that introduces a new relevant error is reverted, the file is
  left untouched, and the new finding is reported in ``issues_new``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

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
from app.llm.base import LLMProvider, LLMResponse
from app.schemas.correction import CorrectionCreate
from app.services.correction_service import CorrectionService
from app.services.llm_service import LLMService


class _SequenceProvider(LLMProvider):
    """Return pre-built corrected files in order; no network, no randomness."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        self.calls += 1
        if not self._responses:
            raise AssertionError("provider called more times than expected")
        return LLMResponse(
            content=json.dumps(
                {
                    "corrected_code": self._responses.pop(0),
                    "explanation": "Scripted correction step.",
                }
            ),
            model="fake",
        )


@dataclass(frozen=True)
class _Case:
    language: str
    file: str
    original: str
    steps: tuple[str, ...]
    regression_original: str
    regression_output: str
    regression_cause: str


CASES: tuple[_Case, ...] = (
    _Case(
        language="python",
        file="src/matrix.py",
        original='value = 10 / 0\ntext = "a" + 1\n',
        steps=(
            'value = 10\ntext = "a" + 1\n',
            'value = 10\ntext = "a1"\n',
        ),
        regression_original="value = 10 / 0\n",
        regression_output=(
            'value = 10\nprint(variavel_inexistente)\n'
        ),
        regression_cause="undefined_name",
    ),
    _Case(
        language="advpl",
        file="src/matrix.prw",
        original=(
            "User Function Multi()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := nMissing + 1\n"
            "    Return nValue\n"
            "EndFunc\n"
        ),
        steps=(
            "User Function Multi()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := nMissing + 1\n"
            "    EndIf\n"
            "    Return nValue\n"
            "EndFunc\n",
            "User Function Multi()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        Local nMissing := 1\n"
            "        nValue := nMissing + 1\n"
            "    EndIf\n"
            "    Return nValue\n"
            "EndFunc\n",
        ),
        regression_original=(
            "User Function Regress()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        nValue := 2\n"
            "    Return nValue\n"
            "EndFunc\n"
        ),
        regression_output=(
            "User Function Multi()\n"
            "    Local nValue := 0\n"
            "    If nValue > 1\n"
            "        Local nMissing := 1\n"
            "        nValue := nMissing + 1\n"
            "    EndIf\n"
            "    Next\n"
            "    Return nValue\n"
            "EndFunc\n"
        ),
        regression_cause="unmatched_closer",
    ),
    _Case(
        language="javascript",
        file="src/matrix.js",
        original="const value = ;\ndebugger;\n",
        steps=(
            "const value = 1;\ndebugger;\n",
            "const value = 1;\nconsole.log(value);\n",
        ),
        regression_original=(
            "let value = 0;\nif (value = 1) { value += 1; }\n"
        ),
        regression_output=(
            "const value = 1;\nconsole.log(value);\n"
            "if (x = 1) { console.log(x); }\n"
        ),
        regression_cause="assignment_in_condition",
    ),
    _Case(
        language="html",
        file="index.html",
        original=(
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head>\n"
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "  <title>Doc</title>\n"
            "</head>\n"
            "<body>\n"
            '  <img src="a.png">\n'
            '  <img src="b.png">\n'
            "</body>\n"
            "</html>\n"
        ),
        steps=(
            '<!DOCTYPE html>\n<html lang="en">\n<head>\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '  <title>Doc</title>\n</head>\n<body>\n'
            '  <img src="a.png" alt="A">\n'
            '  <img src="b.png">\n'
            "</body>\n</html>\n",
            '<!DOCTYPE html>\n<html lang="en">\n<head>\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '  <title>Doc</title>\n</head>\n<body>\n'
            '  <img src="a.png" alt="A">\n'
            '  <img src="b.png" alt="B">\n'
            "</body>\n</html>\n",
        ),
        regression_original=(
            '<!DOCTYPE html>\n<html lang="en">\n<head>\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '  <title>Doc</title>\n</head>\n<body>\n'
            '  <img src="a.png">\n'
            "</body>\n</html>\n"
        ),
        regression_output=(
            '<!DOCTYPE html>\n<html lang="en">\n<head>\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '  <title>Doc</title>\n</head>\n<body>\n'
            '  <img src="a.png" alt="A">\n'
            '  <div>\n'
            "</body>\n</html>\n"
        ),
        regression_cause="unclosed_tag",
    ),
    _Case(
        language="css",
        file="src/matrix.css",
        original=".a { color: not-a-color; }\n.b { color: also-bad; }\n",
        steps=(
            ".a { color: #112233; }\n.b { color: also-bad; }\n",
            ".a { color: #112233; }\n.b { color: #445566; }\n",
        ),
        regression_original="body { color: not-a-color; }\n",
        regression_output=(
            ".a { color: #112233; }\n.b { color: #445566; margin: 10; }\n"
        ),
        regression_cause="invalid_unit",
    ),
)


def _settings(max_iterations: int) -> Settings:
    return Settings(
        _env_file=None,
        correction_max_source_bytes=5_000_000,
        correction_max_corrected_bytes=5_000_000,
        correction_batch_size=1,
        correction_max_iterations=max_iterations,
        correction_sync_budget_seconds=30.0,
        llm_timeout_seconds=5.0,
    )


@pytest_asyncio.fixture()
async def session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'matrix.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db_session:
            yield db_session
    finally:
        await engine.dispose()


def _service(
    session: AsyncSession,
    provider: LLMProvider,
    *,
    max_iterations: int,
) -> CorrectionService:
    return CorrectionService(
        CorrectionRepository(session),
        AnalysisRepository(session),
        LLMService(provider),
        settings=_settings(max_iterations),
        provider_name="fake",
    )


def _request(case: _Case, *, source: str | None = None) -> CorrectionCreate:
    return CorrectionCreate(
        file=case.file,
        language=case.language,
        source_code=case.original if source is None else source,
        mode="full",
        issues=[],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.language)
async def test_two_batches_converge_to_complete(
    session: AsyncSession,
    case: _Case,
) -> None:
    provider = _SequenceProvider(list(case.steps))
    service = _service(session, provider, max_iterations=5)

    correction = await service.create_full(_request(case), user_id="matrix-user")

    validation = correction.post_validation
    assert provider.calls == len(case.steps)
    assert len(validation["iterations"]) == len(case.steps)
    assert validation["final_status"] == "complete"
    assert validation["target_resolved"] is True
    assert validation["remaining_targets"] == []
    assert validation["issues_remaining"] == []
    assert correction.corrected_code == case.steps[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.language)
async def test_regression_is_reverted_and_reported(
    session: AsyncSession,
    case: _Case,
) -> None:
    provider = _SequenceProvider([case.regression_output])
    service = _service(session, provider, max_iterations=3)

    correction = await service.create_full(
        _request(case, source=case.regression_original),
        user_id="matrix-user",
    )

    validation = correction.post_validation
    assert correction.corrected_code == case.regression_original
    assert validation["final_status"] == "failed"
    assert validation["target_resolved"] is False
    assert validation["iterations"][0]["reverted"] is True
    assert validation["iterations"][0]["reason"] == "regression"
    assert [issue["cause"] for issue in validation["issues_new"]] == [
        case.regression_cause
    ]
    assert "regressed" in validation["diagnostic_states"].values()
