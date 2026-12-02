"""Iterative, verifiable correction engine.

One engine iteration is exactly one LLM call (one batch, or one syntactic
block). The engine then:

1. applies the answer (whole file or block by offsets);
2. re-validates the WHOLE file with the deterministic local validator;
3. canonicalizes both sides and matches by ``base_id`` + ``occurrence``
   (``app.diagnostics.matching``), using textual containment only as fallback;
4. classifies every target as ``corrected``/``not_corrected``/
   ``not_verifiable``/``regressed`` and removes from the work list the states
   a retry can never change (a ``not_verifiable`` target is kept in the report,
   never retried);
5. reverts the block when the answer introduces a relevant new diagnostic;
6. stops as ``blocked`` when the normalized code repeats (cycle);
7. aggregates ``complete | partial | blocked | failed`` plus the remaining
   targets, and stops on the synchronous budget with an explicit ``partial``.

Nothing is executed. The only verification is the local structural validator.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from app.corrections.blocks import BlockApplicationError, apply_block
from app.corrections.plan import (
    Baseline,
    CorrectionPlanner,
    PlanTarget,
    WorkItem,
)
from app.diagnostics.aggregate import AggregatedResult, aggregate
from app.diagnostics.catalog import resolve_kind, resolve_rule_id
from app.diagnostics.fingerprint import base_id_for, diagnostic_id
from app.diagnostics.matching import match_diagnostics
from app.diagnostics.model import Diagnostic
from app.diagnostics.text import normalize_message
from app.diagnostics.state import can_transition
from app.languages.base import (
    LanguageIssue,
    ValidationContext,
    normalize_severity,
)
from app.llm.base import IncompleteLLMResponseError
from app.schemas.analysis import AnalysisIssue
from app.services.correction_diff import build_unified_diff, iter_added_lines
from app.services.correction_errors import (
    CorrectionInvalidResponseError,
    CorrectionProviderError,
    CorrectionSafetyError,
    CorrectionTimeoutError,
)
from app.services.correction_prompt import (
    _BLOCK_SYSTEM_PROMPT,
    FULL_SYSTEM_PROMPT,
    build_block_prompt,
    build_full_prompt,
    parse_response,
)
from app.services.correction_safety import (
    assert_no_execution_claims,
    detect_unverified_totvs_usage,
)

logger = logging.getLogger(__name__)

_RELEVANT_SEVERITIES = frozenset({"critical", "high", "error", "medium"})
_NOT_OFFICIAL = (
    "This is a deterministic local check, not an official Protheus validation."
)
_DEFAULT_EXPLANATION = "No correction explanation was provided."
_DEFAULT_MAX_CORRECTED_BYTES = 1_000_000
_DEFAULT_MAX_EXPLANATION_BYTES = 20_000


class BudgetExhausted(RuntimeError):
    """Internal signal: the synchronous budget ended before an LLM call."""


@dataclass
class CorrectionSession:
    """Mutable state of one correction run.

    The job layer persists the same fields (targets/remaining/iterations/
    current_code/baseline) so a later ``advance`` resumes exactly where the
    previous one stopped.
    """

    language: str
    file: str | None
    original_code: str
    current_code: str
    baseline: Baseline
    targets: list[PlanTarget]
    remaining: list[PlanTarget]
    iterations: list[dict[str, Any]] = field(default_factory=list)
    current_diagnostics: tuple[Diagnostic, ...] = ()
    current_issues: tuple[LanguageIssue, ...] = ()
    regression_issues: list[LanguageIssue] = field(default_factory=list)
    warning_issues: list[LanguageIssue] = field(default_factory=list)
    explanation_parts: list[str] = field(default_factory=list)
    iteration: int = 0
    max_iterations: int = 3
    budget_seconds: float = 80.0
    deadline: float = 0.0
    final_status: str | None = None
    reason: str | None = None
    model: str | None = None
    validator_available: bool = False
    repository_context: Any = None
    protheus_version: str | None = None
    budget_is_call_limit: bool = False

    def __post_init__(self) -> None:
        if not self.current_diagnostics:
            self.current_diagnostics = self.baseline.diagnostics
        if not self.current_issues:
            self.current_issues = self.baseline.issues
        if not self.deadline:
            self.deadline = time.monotonic() + max(self.budget_seconds, 0.0)
        self.validator_available = self.baseline.validator_available

    @property
    def target_states(self) -> dict[str, str]:
        return {target.key: target.state for target in self.targets}

    def remaining_budget(self) -> float:
        return self.deadline - time.monotonic()


@dataclass(frozen=True, slots=True)
class CorrectionRun:
    """Aggregated outcome of a correction run (or of one iteration)."""

    code: str
    explanation: str
    final_status: str
    reason: str | None
    iterations: tuple[dict[str, Any], ...]
    target_states: Mapping[str, str]
    diagnostic_states: Mapping[str, str]
    remaining_targets: tuple[PlanTarget, ...]
    issues_resolved: tuple[LanguageIssue, ...]
    issues_remaining: tuple[LanguageIssue, ...]
    issues_new: tuple[LanguageIssue, ...]
    issues_warnings: tuple[LanguageIssue, ...]
    issues: tuple[LanguageIssue, ...]
    baseline: Baseline
    validator_available: bool
    target_resolved: bool
    model: str | None = None


class IterativeCorrectionEngine:
    """Run the re-validate -> match -> classify loop for one file."""

    def __init__(
        self,
        llm: Any,
        *,
        settings: Any,
        planner: CorrectionPlanner | None = None,
        validate: Any | None = None,
        time_func: Any = time.monotonic,
    ) -> None:
        self._llm = llm
        self._settings = settings
        self._planner = planner or CorrectionPlanner(settings)
        self._validate_source = validate
        self._time = time_func

    # -------------------------------------------------------------- sessions
    def new_session(
        self,
        *,
        source_code: str,
        language: str,
        file: str | None,
        targets: Sequence[PlanTarget],
        baseline: Baseline,
        max_iterations: int | None = None,
        budget_seconds: float | None = None,
        repository_context: Any = None,
        protheus_version: str | None = None,
        budget_is_call_limit: bool = False,
    ) -> CorrectionSession:
        limit = int(
            max_iterations
            if max_iterations is not None
            else getattr(self._settings, "correction_max_iterations", 3) or 3
        )
        budget = float(
            budget_seconds
            if budget_seconds is not None
            else getattr(self._settings, "correction_sync_budget_seconds", 80.0)
            or 80.0
        )
        return CorrectionSession(
            language=language,
            file=file,
            original_code=source_code,
            current_code=source_code,
            baseline=baseline,
            targets=list(targets),
            remaining=list(targets),
            max_iterations=max(1, limit),
            budget_seconds=max(0.0, budget),
            deadline=self._time() + max(0.0, budget),
            repository_context=repository_context,
            protheus_version=protheus_version,
            budget_is_call_limit=budget_is_call_limit,
        )

    # ------------------------------------------------------------------ run
    async def run(self, session: CorrectionSession) -> CorrectionRun:
        """Run until convergence, the iteration limit, or the budget."""
        while (
            session.remaining
            and session.iteration < session.max_iterations
            and session.final_status is None
        ):
            if session.remaining_budget() <= 0:
                session.reason = session.reason or "budget"
                break
            try:
                await self.iterate(session)
            except BudgetExhausted:
                session.reason = session.reason or "budget"
                break
        return self.finalize(session)

    async def iterate(self, session: CorrectionSession) -> CorrectionSession:
        """Execute exactly one batch/block iteration and persist its result."""
        if not session.remaining:
            return session
        if session.iteration >= session.max_iterations:
            return session

        item = self._planner.next_work_item(
            session.current_code,
            language=session.language,
            remaining=session.remaining,
            batch_index=session.iteration,
        )
        if item is None:
            return session

        started = self._time()
        budget = session.remaining_budget()
        if budget <= 0:
            raise BudgetExhausted()
        budget_limited = not session.budget_is_call_limit and budget + 1e-9 < float(
            getattr(self._settings, "llm_timeout_seconds", 90.0) or 90.0
        )

        prompt = self._build_prompt(session, item)
        system_prompt = (
            _BLOCK_SYSTEM_PROMPT if item.is_block else FULL_SYSTEM_PROMPT
        )
        try:
            response = await self._generate(
                prompt,
                system_prompt=system_prompt,
                timeout_seconds=budget,
                language=session.language,
            )
        except TimeoutError:
            if budget_limited:
                session.reason = "budget"
                raise BudgetExhausted() from None
            logger.warning(
                "correction provider timed out (language=%s)",
                session.language,
            )
            raise CorrectionTimeoutError(
                "The AI provider timed out while generating the correction."
            ) from None
        payload = self._parse_generated(response)
        if response is not None and getattr(response, "model", None):
            session.model = str(response.model)[:100]

        try:
            candidate = self._candidate_code(session, item, payload)
        except BlockApplicationError as exc:
            self._record_failure(session, item, "block_apply", str(exc), started)
            return session

        diff = build_unified_diff(session.current_code, candidate, session.file)
        try:
            assert_no_execution_claims(
                "\n".join([payload.explanation, *iter_added_lines(diff)])
            )
        except CorrectionSafetyError:
            raise

        unverified = detect_unverified_totvs_usage(
            session.current_code,
            candidate,
            payload.explanation,
            protheus_version=_protheus_version(session),
        )

        after_result = self._validate(
            candidate,
            session=session,
        )
        validator_available = self._validator_available(after_result)
        after_aggregated = aggregate(
            issue.as_dict() for issue in after_result.issues
        )
        before_aggregated = AggregatedResult(
            diagnostics=tuple(session.current_diagnostics)
        )
        match = match_diagnostics(
            before_aggregated.diagnostics,
            after_aggregated.diagnostics,
        )
        new_diagnostics = [
            after_aggregated.diagnostics[index] for index in match.added
        ]
        relevant_new = [
            diagnostic
            for diagnostic in new_diagnostics
            if _is_relevant(diagnostic.severity)
        ]

        # A new relevant diagnostic (or an unverifiable TOTVS API) means the
        # block is unsafe. The block is reverted and the target is marked
        # ``regressed``; the file never keeps the regression.
        if relevant_new or unverified:
            self._apply_revert(
                session,
                item,
                new_diagnostics=relevant_new,
                unverified=unverified,
                explanation=payload.explanation,
                started=started,
            )
            return session

        session.current_code = candidate
        session.current_diagnostics = after_aggregated.diagnostics
        session.current_issues = tuple(after_result.issues)
        session.validator_available = validator_available
        if payload.explanation:
            session.explanation_parts.append(payload.explanation)

        warning_new = [
            diagnostic
            for diagnostic in new_diagnostics
            if not _is_relevant(diagnostic.severity)
        ]
        session.warning_issues.extend(_diag_to_issue(d) for d in warning_new)

        if not validator_available:
            for target in item.targets:
                self._mark(session, target, "not_verifiable", "no_validator")
            self._drop_remaining(session, item.targets)
            self._record_iteration(
                session,
                item,
                payload=payload,
                states={
                    target.key: "not_verifiable" for target in item.targets
                },
                new_issues=len(warning_new),
                elapsed_ms=_elapsed_ms(started, self._time),
            )
            session.iteration += 1
            return session

        before_hash = _normalized_hash(session.current_code)
        # ``before_hash`` is already the new code, so keep the previous value
        # explicitly to detect a repeated normalized answer.
        previous_hash = _normalized_hash(session.original_code)
        if session.iterations:
            previous_hash = str(
                session.iterations[-1].get("code_hash") or previous_hash
            )
        current_hash = _normalized_hash(session.current_code)

        states: dict[str, str] = {}
        item_keys = {target.key for target in item.targets}
        # A target the deterministic validator can never re-check is
        # permanently non-actionable: retrying it cannot produce evidence and
        # would only spend one provider call per iteration. Such targets leave
        # the work list (``remaining``) as soon as they are classified, but stay
        # in ``session.targets`` so the final report still lists them.
        unverifiable: list[PlanTarget] = []
        for target in item.targets:
            # A target the deterministic validator never reported (for example
            # an AI-only finding) cannot be confirmed by absence: the validator
            # has no rule to re-check it. It must stay ``not_verifiable``
            # instead of being reported as corrected without evidence.
            if not _observed_in_baseline(target, session.baseline.diagnostics):
                self._mark(session, target, "not_verifiable", "not_in_baseline")
                states[target.key] = "not_verifiable"
                unverifiable.append(target)
                continue
            present = _find_target_in(
                target,
                after_aggregated.diagnostics,
                baseline=session.baseline.diagnostics,
            )
            if present is not None:
                target.update_from(present)
                self._mark(session, target, "not_corrected")
                states[target.key] = "not_corrected"
            else:
                self._mark(session, target, "corrected")
                states[target.key] = "corrected"

        # Another batch may have removed a pending target as a side effect.
        # A target the validator never reported is NOT a side-effect
        # resolution: it stays pending until it is selected, gets its single
        # attempt, and only then leaves the work list as ``not_verifiable``.
        for target in list(session.remaining):
            if target.key in item_keys:
                continue
            if not _observed_in_baseline(target, session.baseline.diagnostics):
                continue
            present = _find_target_in(
                target,
                after_aggregated.diagnostics,
                baseline=session.baseline.diagnostics,
            )
            if present is None:
                self._mark(session, target, "corrected")
                continue
            target.update_from(present)

        self._drop_remaining(
            session,
            [
                *unverifiable,
                *(
                    target
                    for target in session.targets
                    if target.state == "corrected"
                ),
            ],
        )

        # A cycle only matters while actionable work is left: an unchanged
        # answer for a target just classified as permanently unverifiable is not
        # a loop, it is the absence of work.
        cycle = current_hash == previous_hash and bool(session.remaining)

        if cycle:
            session.final_status = "blocked"
            session.reason = "cycle"
            for target in item.targets:
                if target.state == "corrected":
                    self._mark(session, target, "not_corrected", "cycle")
                states[target.key] = target.state
                if target.state == "not_verifiable":
                    # Permanently non-actionable: it must not re-enter the work
                    # list it was just dropped from.
                    continue
                if target not in session.remaining:
                    session.remaining.append(target)
            self._record_iteration(
                session,
                item,
                payload=payload,
                states=states,
                new_issues=len(warning_new),
                reason="cycle",
                elapsed_ms=_elapsed_ms(started, self._time),
                code_hash=current_hash,
            )
            session.iteration += 1
            return session

        self._record_iteration(
            session,
            item,
            payload=payload,
            states=states,
            new_issues=len(warning_new),
            elapsed_ms=_elapsed_ms(started, self._time),
            code_hash=current_hash,
        )
        session.iteration += 1
        return session

    # ---------------------------------------------------------------- final
    def finalize(
        self,
        session: CorrectionSession,
        *,
        mark_pending: bool = True,
    ) -> CorrectionRun:
        """Aggregate target states and issue lists into the final result.

        ``mark_pending=False`` keeps targets that were never attempted in their
        current state (``detected``). The resumeable job layer uses it for an
        intermediate ``advance`` so a pending target is not persisted as
        ``not_corrected`` before it had a chance to run.
        """
        final_match = match_diagnostics(
            session.baseline.diagnostics,
            session.current_diagnostics,
        )
        resolved_issues = tuple(
            _diag_to_issue(session.baseline.diagnostics[index])
            for index in final_match.resolved
        )
        remaining_issues = tuple(
            _diag_to_issue(session.current_diagnostics[after_index])
            for _before_index, after_index in final_match.matched
        )
        new_issues = tuple(session.regression_issues)
        warnings = tuple(session.warning_issues)

        # Targets explicitly marked corrected/regressed keep their state. A
        # target still pending was not attempted (budget/limit) and is
        # ``not_corrected``; without a validator it is ``not_verifiable``.
        validator_available = session.validator_available
        if mark_pending:
            for target in session.targets:
                if target.state in {"corrected", "regressed", "not_verifiable"}:
                    continue
                if not validator_available:
                    target.state = "not_verifiable"
                elif not _observed_in_baseline(target, session.baseline.diagnostics):
                    # The validator never reported this target, so its absence after
                    # the correction is not evidence that it was resolved.
                    target.state = "not_verifiable"
                else:
                    target.state = "not_corrected"

        remaining_targets = tuple(
            target
            for target in session.targets
            if target.state != "corrected"
        )
        target_resolved = bool(session.targets) and all(
            target.state == "corrected" for target in session.targets
        )

        if session.final_status in {"blocked", "failed"}:
            final_status = session.final_status
        elif not validator_available:
            final_status = "partial"
            session.reason = session.reason or "no_validator"
        elif not remaining_targets:
            final_status = "complete"
        elif not resolved_issues and all(
            target.state == "regressed" for target in session.targets
        ):
            final_status = "failed"
        else:
            final_status = "partial"

        diagnostic_states = _diagnostic_states(
            session,
            validator_available=validator_available,
        )
        explanation = "\n\n".join(session.explanation_parts).strip()
        if not explanation:
            explanation = _DEFAULT_EXPLANATION

        return CorrectionRun(
            code=session.current_code,
            explanation=explanation,
            final_status=final_status,
            reason=session.reason,
            iterations=tuple(session.iterations),
            target_states=session.target_states,
            diagnostic_states=diagnostic_states,
            remaining_targets=remaining_targets,
            issues_resolved=resolved_issues,
            issues_remaining=remaining_issues,
            issues_new=new_issues,
            issues_warnings=warnings,
            issues=tuple(session.current_issues) + new_issues,
            baseline=session.baseline,
            validator_available=validator_available,
            target_resolved=target_resolved,
            model=session.model,
        )

    # ------------------------------------------------------------ internals
    def _build_prompt(
        self,
        session: CorrectionSession,
        item: WorkItem,
    ) -> str:
        refs = [target.ref for target in item.targets]
        if item.chunk is None:
            return build_full_prompt(
                source_code=session.current_code,
                language=session.language,
                file=session.file,
                issues=refs,
                repository_context=_repository_context(session),
                protheus_version=_protheus_version(session),
            )
        return build_block_prompt(
            block_code=item.chunk.text,
            block_start_line=item.chunk.start_line,
            block_end_line=item.chunk.end_line,
            language=session.language,
            file=session.file,
            issues=refs,
            repository_context=_repository_context(session),
            protheus_version=_protheus_version(session),
        )

    async def _generate(
        self,
        prompt: str,
        *,
        system_prompt: str,
        timeout_seconds: float,
        language: str,
    ) -> Any:
        timeout = float(
            getattr(self._settings, "llm_timeout_seconds", 90.0) or 90.0
        )
        timeout = min(timeout, max(float(timeout_seconds), 0.001))
        try:
            return await asyncio.wait_for(
                self._llm.generate(prompt, system_prompt=system_prompt),
                timeout=timeout,
            )
        except TimeoutError:
            logger.warning(
                "correction provider timed out after %.0fs (language=%s)",
                timeout,
                language,
            )
            raise
        except CorrectionSafetyError:
            raise
        except IncompleteLLMResponseError:
            raise CorrectionInvalidResponseError(
                "The AI provider returned an incomplete response."
            ) from None
        except Exception as exc:  # noqa: BLE001 - provider errors are sanitized
            logger.warning(
                "correction provider failed: %s (language=%s)",
                type(exc).__name__,
                language,
            )
            raise CorrectionProviderError(
                "The AI provider could not complete the correction."
            ) from None

    def _parse_generated(self, response: Any) -> Any:
        return parse_response(
            response.content,
            max_bytes=int(
                getattr(
                    self._settings,
                    "correction_max_corrected_bytes",
                    _DEFAULT_MAX_CORRECTED_BYTES,
                )
            ),
            max_explanation_bytes=int(
                getattr(
                    self._settings,
                    "correction_max_explanation_bytes",
                    _DEFAULT_MAX_EXPLANATION_BYTES,
                )
            ),
        )

    def _candidate_code(
        self,
        session: CorrectionSession,
        item: WorkItem,
        payload: Any,
    ) -> str:
        if item.is_block:
            assert item.chunk is not None
            corrected = payload.corrected_block or payload.corrected_code
            if not corrected:
                raise BlockApplicationError(
                    "The provider did not return corrected_block for a block."
                )
            return apply_block(
                session.current_code,
                item.chunk,
                corrected,
            ).code
        corrected = payload.corrected_code or payload.corrected_block
        if not corrected:
            raise CorrectionInvalidResponseError(
                "The provider did not return corrected_code."
            )
        return corrected

    def _validate(
        self,
        source: str,
        *,
        session: CorrectionSession,
    ) -> Any:
        if self._validate_source is not None:
            validator = self._validate_source
        else:
            from app.languages.registry import validate_source

            validator = validate_source

        return validator(
            source,
            requested_language=session.language,
            path=session.file,
            context=_validation_context(session=session),
        )

    @staticmethod
    def _validator_available(result: Any) -> bool:
        metadata = result.metadata if isinstance(result.metadata, Mapping) else {}
        return bool(metadata.get("validator")) and result.language not in {
            "",
            "unknown",
        }

    def _apply_revert(
        self,
        session: CorrectionSession,
        item: WorkItem,
        *,
        new_diagnostics: Sequence[Diagnostic],
        unverified: Sequence[LanguageIssue],
        explanation: str,
        started: float,
    ) -> None:
        # The candidate is discarded: the file keeps the code from before this
        # block. If the block cannot be reverted (it never was applied), the
        # target fails instead of pretending success.
        session.regression_issues.extend(
            _diag_to_issue(diagnostic) for diagnostic in new_diagnostics
        )
        session.regression_issues.extend(unverified)
        states: dict[str, str] = {}
        for target in item.targets:
            self._mark(session, target, "regressed", "regression")
            states[target.key] = "regressed"
        self._drop_remaining(session, item.targets)
        if explanation:
            session.explanation_parts.append(explanation)
        self._record_iteration(
            session,
            item,
            payload=None,
            states=states,
            new_issues=len(new_diagnostics) + len(unverified),
            reverted=True,
            reason="regression",
            elapsed_ms=_elapsed_ms(started, self._time),
            code_hash=_normalized_hash(session.current_code),
        )
        session.iteration += 1
        session.reason = session.reason or "regression"

    def _record_failure(
        self,
        session: CorrectionSession,
        item: WorkItem,
        reason: str,
        detail: str,
        started: float,
    ) -> None:
        session.reason = reason
        session.final_status = "failed"
        states: dict[str, str] = {}
        for target in item.targets:
            self._mark(session, target, "not_corrected", reason)
            states[target.key] = "not_corrected"
        session.explanation_parts.append(detail[:500])
        self._record_iteration(
            session,
            item,
            payload=None,
            states=states,
            new_issues=0,
            reverted=True,
            reason=reason,
            elapsed_ms=_elapsed_ms(started, self._time),
            code_hash=_normalized_hash(session.current_code),
        )
        session.iteration += 1

    def _record_iteration(
        self,
        session: CorrectionSession,
        item: WorkItem,
        *,
        payload: Any,
        states: Mapping[str, str],
        new_issues: int,
        elapsed_ms: int,
        reverted: bool = False,
        reason: str | None = None,
        code_hash: str | None = None,
    ) -> None:
        counts = {
            state: sum(1 for value in states.values() if value == state)
            for state in (
                "corrected",
                "not_corrected",
                "not_verifiable",
                "regressed",
            )
        }
        record: dict[str, Any] = {
            "iteration": session.iteration + 1,
            "batch": item.batch_index,
            "block": item.block_label,
            "block_start_line": item.chunk.start_line if item.chunk else None,
            "block_end_line": item.chunk.end_line if item.chunk else None,
            "target_ids": [
                target.diagnostic_id or target.base_id or target.key
                for target in item.targets
            ],
            "states": dict(states),
            "corrected": counts["corrected"],
            "not_corrected": counts["not_corrected"],
            "not_verifiable": counts["not_verifiable"],
            "regressed": counts["regressed"],
            "new_issues": new_issues,
            "reverted": reverted,
            "reason": reason,
            "elapsed_ms": elapsed_ms,
        }
        if payload is not None and getattr(payload, "explanation", None):
            record["explanation"] = str(payload.explanation)[:500]
        if code_hash is not None:
            record["code_hash"] = code_hash
        session.iterations.append(record)

    @staticmethod
    def _mark(
        session: CorrectionSession,
        target: PlanTarget,
        state: str,
        reason: str | None = None,
    ) -> None:
        target.state = state
        target.reason = reason

    @staticmethod
    def _drop_remaining(
        session: CorrectionSession,
        targets: Iterable[PlanTarget],
    ) -> None:
        keys = {target.key for target in targets}
        session.remaining = [
            target for target in session.remaining if target.key not in keys
        ]


# ------------------------------------------------------------------ helpers
def _normalized_hash(code: str) -> str:
    text = "\n".join(
        line.rstrip() for line in (code or "").replace("\r\n", "\n").splitlines()
    )
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _elapsed_ms(started: float, now_func: Any) -> int:
    try:
        return int((now_func() - started) * 1000)
    except Exception:  # pragma: no cover - time function is monotonic
        return 0


def _is_relevant(severity: str | None) -> bool:
    return normalize_severity(severity) in _RELEVANT_SEVERITIES


def _diag_to_issue(diagnostic: Diagnostic) -> LanguageIssue:
    return LanguageIssue(
        severity=diagnostic.severity,  # type: ignore[arg-type]
        message=diagnostic.message,
        cause=diagnostic.cause or diagnostic.rule_id,
        file=diagnostic.file,
        line=diagnostic.line,
        column=diagnostic.column,
        language=diagnostic.language,
        origin=diagnostic.origin or "validator",  # type: ignore[arg-type]
        analysis_kind=diagnostic.analysis_kind or "heuristic_validation",  # type: ignore[arg-type]
        code=diagnostic.code,
        rule_id=diagnostic.rule_id,
    )


def analysis_issue(issue: LanguageIssue) -> AnalysisIssue:
    """Convert a language finding to its persisted API representation."""
    return AnalysisIssue(**issue.as_dict())


def _observed_in_baseline(
    target: PlanTarget,
    baseline: Sequence[Diagnostic],
) -> bool:
    """Return whether the deterministic validator reported ``target`` at all.

    An explicit target coming from an AI review may not exist in the validator
    baseline. Absence after a correction then proves nothing: the validator has
    no rule to re-check it, so the target is ``not_verifiable`` rather than
    silently reported as corrected.
    """
    return bool(baseline) and _find_target_in(
        target,
        baseline,
        baseline=baseline,
    ) is not None


def _find_target_in(
    target: PlanTarget,
    diagnostics: Sequence[Diagnostic],
    *,
    baseline: Sequence[Diagnostic] | None = None,
) -> Diagnostic | None:
    """Find the occurrence a target represents in ``diagnostics``.

    When the same problem has several occurrences, the line disambiguates them:
    fixing occurrence 1 makes occurrence 2 the new #1, so matching by numeric
    occurrence alone would report the wrong one as resolved. A single
    occurrence is still matched wherever it moved.
    """
    same_base = (
        [
            diagnostic
            for diagnostic in diagnostics
            if target.base_id and diagnostic.base_id == target.base_id
        ]
        if target.base_id
        else []
    )
    baseline_same_base = (
        [
            diagnostic
            for diagnostic in (baseline or ())
            if target.base_id and diagnostic.base_id == target.base_id
        ]
        if target.base_id
        else []
    )
    multiple_occurrences = len(baseline_same_base) > 1

    if target.diagnostic_id and not (
        multiple_occurrences and target.line is not None
    ):
        for diagnostic in diagnostics:
            if diagnostic.id == target.diagnostic_id:
                return diagnostic

    if same_base:
        if target.line is not None:
            same_line = [
                diagnostic
                for diagnostic in same_base
                if diagnostic.line == target.line
            ]
            if same_line:
                return same_line[0]
            if multiple_occurrences:
                # The target occurrence is gone; a different occurrence of the
                # same base_id is not the target.
                return None
        if target.occurrence:
            for diagnostic in same_base:
                if diagnostic.occurrence == target.occurrence:
                    return diagnostic
        if target.line is not None:
            with_line = [
                diagnostic for diagnostic in same_base if diagnostic.line
            ]
            if with_line:
                return min(
                    with_line,
                    key=lambda diagnostic: abs(
                        (diagnostic.line or 0) - (target.line or 0)
                    ),
                )
        return same_base[0]

    normalized_rule = _normalize(target.ref.rule_id)
    normalized_cause = _normalize(target.ref.cause)
    for diagnostic in diagnostics:
        keys = {
            _normalize(diagnostic.rule_id),
            _normalize(diagnostic.cause),
        }
        if normalized_rule and normalized_rule in keys:
            if target.line is None or diagnostic.line == target.line:
                return diagnostic
        if normalized_cause and normalized_cause in keys:
            if target.line is None or diagnostic.line == target.line:
                return diagnostic
    for diagnostic in diagnostics:
        if _similar(diagnostic.message, target.ref.message):
            if target.line is None or diagnostic.line == target.line:
                return diagnostic
    return None


def _normalize(value: str | None) -> str:
    return " ".join((value or "").lower().split())


def _similar(left: str | None, right: str | None) -> bool:
    first = normalize_message(left)
    second = normalize_message(right)
    if not first or not second:
        return False
    return first == second or first in second or second in first


def _diagnostic_states(
    session: CorrectionSession,
    *,
    validator_available: bool,
) -> dict[str, str]:
    """Map every known diagnostic id to its final lifecycle state."""
    states: dict[str, str] = {}
    for diagnostic in session.baseline.diagnostics:
        candidates = [
            target
            for target in session.targets
            if target.base_id and target.base_id == diagnostic.base_id
        ]
        chosen = next(
            (
                target
                for target in candidates
                if target.diagnostic_id == diagnostic.id
            ),
            None,
        )
        if chosen is None and diagnostic.line is not None:
            chosen = next(
                (
                    target
                    for target in candidates
                    if target.line == diagnostic.line
                ),
                None,
            )
        if chosen is None and len(candidates) == 1:
            chosen = candidates[0]
        if chosen is None:
            states[diagnostic.id] = (
                "not_verifiable" if not validator_available else "detected"
            )
            continue
        state = chosen.state
        if state == "detected":
            state = "not_corrected" if validator_available else "not_verifiable"
        if can_transition(diagnostic.state, state):
            states[diagnostic.id] = state
        else:
            states[diagnostic.id] = diagnostic.state
    for target in session.targets:
        if target.diagnostic_id and target.diagnostic_id not in states:
            states[target.diagnostic_id] = target.state
    for issue in session.regression_issues:
        base = _base_id_for_issue(issue)
        if base:
            states[diagnostic_id(base, 1)] = "regressed"
    return states


def _base_id_for_issue(issue: LanguageIssue) -> str | None:
    data = issue.as_dict()
    rule_id = resolve_rule_id(data, language=issue.language)
    kind = resolve_kind(data, rule_id)
    anchor = normalize_message(issue.message)
    if not anchor:
        return None
    return base_id_for(
        language=issue.language,
        file=issue.file,
        rule_id=rule_id,
        kind=kind,
        anchor=anchor,
    )


def _repository_context(session: CorrectionSession) -> Any:
    return getattr(session, "repository_context", None)


def _protheus_version(session: CorrectionSession) -> str | None:
    return getattr(session, "protheus_version", None)


def _validation_context(*, session: CorrectionSession) -> ValidationContext:
    context = session.repository_context
    paths = getattr(context, "paths", None) if context is not None else None
    return ValidationContext(
        path=session.file,
        known_paths=frozenset(paths or []),
        tree_complete=bool(getattr(context, "tree_complete", True))
        if context is not None
        else True,
        truncated=bool(getattr(context, "truncated", False))
        if context is not None
        else False,
        protheus_version=session.protheus_version,
    )


__all__ = [
    "BudgetExhausted",
    "CorrectionRun",
    "CorrectionSession",
    "IterativeCorrectionEngine",
    "analysis_issue",
]
