"""Resumeable correction jobs without a worker.

Vercel/serverless deployments cannot run a background worker. The job API is
therefore a state machine driven by the client:

* ``POST /corrections/full/jobs`` validates the request once and persists the
  plan (status ``queued``, no LLM call);
* ``GET .../{job_id}`` is read-only and reports the next unit of work;
* ``POST .../{job_id}/advance`` executes exactly ONE engine iteration under an
  optimistic lease.

An expired lease means the previous invocation died; the next advance resumes
from the persisted ``current_code``/``remaining``. Two concurrent advances are
serialized: the second one receives a conflict instead of running the provider
twice.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.corrections.engine import (
    BudgetExhausted,
    CorrectionSession,
    IterativeCorrectionEngine,
)
from app.corrections.job import (
    baseline_from_json,
    baseline_to_json,
    iterations_to_json,
    next_progress,
    targets_from_json,
    targets_to_json,
)
from app.corrections.plan import CorrectionPlanner
from app.db.models import CorrectionJob
from app.db.repositories import CorrectionJobRepository
from app.languages.base import UnsupportedLanguageError
from app.languages.registry import validate_source
from app.schemas.correction import (
    CorrectionCreate,
    CorrectionJobInfo,
    CorrectionJobProgress,
)
from app.services.correction_errors import (
    CorrectionInvalidResponseError,
    CorrectionJobConflictError,
    CorrectionJobNotFoundError,
    CorrectionNoIssuesError,
    CorrectionProviderError,
    CorrectionSafetyError,
    CorrectionSourceTooLargeError,
    CorrectionTimeoutError,
    CorrectionUnavailableError,
)
from app.services.correction_service import CorrectionService

logger = logging.getLogger(__name__)

_TERMINAL = frozenset({"complete", "blocked", "failed"})

#: Target states a retry can never change. ``not_verifiable`` means the
#: deterministic validator has no rule to re-check the finding (no validator for
#: the language, or the finding was never reported by it), and ``corrected`` is
#: already resolved. Both are kept in the report, never re-selected as work.
_NON_ACTIONABLE_STATES = frozenset({"corrected", "not_verifiable"})


class CorrectionJobService:
    """Create, inspect, and advance owner-scoped correction jobs."""

    def __init__(
        self,
        jobs: CorrectionJobRepository,
        corrections: CorrectionService,
        *,
        session: AsyncSession,
        settings: Settings | None = None,
    ) -> None:
        self._jobs = jobs
        self._corrections = corrections
        self._session = session
        self._settings = settings or corrections.settings

    def _effective_settings(self) -> Any:
        return self._settings or get_settings()

    # ----------------------------------------------------------------- create
    async def create_job(
        self,
        request: CorrectionCreate,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        """Validate and persist a queued job (no provider call yet)."""
        settings = self._effective_settings()
        source_code = request.source_code
        CorrectionService._enforce_source_limit(settings, source_code)
        language = CorrectionService._resolve_language(request)
        effective_user_id = await self._corrections.resolve_owner(
            request.analysis_id,
            user_id=user_id,
        )
        self._corrections.ensure_available()
        if not effective_user_id:
            # Jobs are owner-scoped; anonymous jobs could never be read back.
            raise CorrectionJobNotFoundError("Correction job not found")

        analysis_issues = await self._corrections._analysis_issues(
            request,
            user_id=effective_user_id,
        )
        planner = CorrectionPlanner(settings)
        request_issues = list(request.issues)
        if not request_issues and request.issue is not None:
            request_issues = [request.issue]
        plan = planner.build_plan(
            source_code,
            language=language,
            file=request.file,
            request_issues=request_issues,
            analysis_issues=analysis_issues if not request_issues else None,
            validate=validate_source,
        )
        if not plan.targets:
            raise CorrectionNoIssuesError()

        baseline = baseline_to_json(plan.baseline)
        baseline["repository_context"] = (
            request.repository_context.model_dump(mode="json")
            if request.repository_context is not None
            else None
        )
        baseline["protheus_version"] = request.protheus_version
        # The synchronous default (``correction_max_iterations=3``) is a limit
        # for ONE call, not for a resumeable job. A job must be able to process
        # every target: each advance resolves at most one batch (or one syntactic
        # block), and an unresolved target may need a retry. Derive the job limit
        # from its own targets and keep a separate absolute safety cap so a
        # pathological resume loop still stops (cycle detection is the primary
        # guard).
        target_count = len(plan.targets)
        batch_size = max(
            1,
            int(getattr(settings, "correction_batch_size", 10) or 10),
        )
        batches_needed = max(1, math.ceil(target_count / batch_size))
        retry_margin = max(2, target_count)
        safety_cap = max(
            1,
            int(
                getattr(settings, "correction_job_max_iterations", 300) or 300
            ),
        )
        max_iterations = min(safety_cap, batches_needed + retry_margin)
        budget = float(
            getattr(settings, "correction_job_budget_seconds", 80.0) or 80.0
        )
        job = await self._jobs.create(
            analysis_id=request.analysis_id,
            user_id=effective_user_id,
            language=language,
            file=request.file,
            source_code=source_code,
            current_code=source_code,
            status="queued",
            iteration=0,
            max_iterations=max(1, max_iterations),
            budget_seconds=max(0.0, budget),
            targets=targets_to_json(plan.targets),
            baseline=baseline,
            remaining=targets_to_json(plan.targets),
            iterations=[],
            last_error_code=None,
        )
        await self._session.commit()
        await self._session.refresh(job)
        logger.info(
            "correction job created id=%s language=%s targets=%d",
            job.id,
            language,
            len(plan.targets),
        )
        return job

    # ------------------------------------------------------------------- read
    async def get(
        self,
        job_id: UUID | str,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        """Return one of the caller's jobs or raise a not-found error."""
        identifier = _as_uuid(job_id)
        if identifier is None:
            raise CorrectionJobNotFoundError("Correction job not found")
        job = await self._jobs.get_by_id(identifier, user_id=user_id)
        if job is None:
            raise CorrectionJobNotFoundError("Correction job not found")
        return job

    def describe(self, job: CorrectionJob) -> CorrectionJobInfo:
        """Build the read-only API representation (no engine iteration)."""
        settings = self._effective_settings()
        planner = CorrectionPlanner(settings)
        remaining = targets_from_json(job.remaining)
        targets = targets_from_json(job.targets)
        progress_data = next_progress(
            planner,
            source=job.current_code,
            language=job.language,
            file=job.file,
            remaining=remaining,
            iteration=int(job.iteration or 0),
            max_iterations=int(job.max_iterations or 0),
            status=str(job.status),
        )
        progress_data["completed_targets"] = max(
            0, len(targets) - len(remaining)
        )
        if (
            job.status == "partial"
            and int(job.iteration or 0) >= int(job.max_iterations or 0)
        ):
            progress_data["next_action"] = "complete"
        final_status = (
            job.status
            if job.status in {"complete", "partial", "blocked", "failed"}
            else None
        )
        return CorrectionJobInfo(
            id=job.id,
            job_id=job.id,
            analysis_id=job.analysis_id,
            status=str(job.status),
            language=job.language,
            file=job.file,
            iteration=int(job.iteration or 0),
            max_iterations=int(job.max_iterations or 0),
            budget_seconds=float(job.budget_seconds or 0.0),
            final_status=final_status,
            last_error_code=job.last_error_code,
            progress=CorrectionJobProgress(**progress_data),
            created_at=job.created_at,
            updated_at=job.updated_at,
        )

    # --------------------------------------------------------------- advance
    async def advance(
        self,
        job_id: UUID | str,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        """Execute exactly one engine iteration and persist its resume point."""
        job = await self.get(job_id, user_id=user_id)
        if job.status in _TERMINAL:
            return job
        if job.status == "partial" and (
            int(job.iteration or 0) >= int(job.max_iterations or 0)
            or not targets_from_json(job.remaining)
        ):
            return job

        owner = (user_id or "").strip()
        settings = self._effective_settings()
        lease_seconds = float(
            getattr(settings, "correction_job_lease_seconds", 120.0) or 120.0
        )
        acquired = await self._jobs.acquire_lease(
            job.id,
            owner=owner,
            lease_seconds=lease_seconds,
        )
        await self._session.commit()
        if not acquired:
            raise CorrectionJobConflictError(
                "The correction job is being advanced by another request."
            )

        session: CorrectionSession | None = None
        try:
            await self._session.refresh(job)
            session, planner = self._build_session(job, settings)
            if session.remaining_budget() <= 0:
                status = "partial"
                persisted = await self._jobs.complete_iteration(
                    job.id,
                    owner=owner,
                    iteration=session.iteration,
                    current_code=session.current_code,
                    remaining=targets_to_json(session.remaining),
                    targets=targets_to_json(session.targets),
                    iterations=iterations_to_json(session.iterations),
                    status=status,
                    last_error_code="budget",
                )
            else:
                engine = IterativeCorrectionEngine(
                    self._corrections.llm,
                    settings=settings,
                    planner=planner,
                    validate=validate_source,
                )
                iteration_before = session.iteration
                await engine.iterate(session)
                terminal = self._iteration_is_terminal(session)
                run = engine.finalize(session, mark_pending=terminal)
                if (
                    session.iteration == iteration_before
                    and session.remaining
                    and session.final_status is None
                ):
                    # The planner produced no work item: never spin the client
                    # forever on an advance that cannot progress. This is a
                    # structural inconsistency, so it is terminal.
                    status = "failed"
                    last_error_code = "no_progress"
                else:
                    status = self._status_after_iteration(session, run)
                    last_error_code = (
                        run.reason
                        if status in {"failed", "blocked", "partial"}
                        else None
                    )
                persisted = await self._jobs.complete_iteration(
                    job.id,
                    owner=owner,
                    iteration=session.iteration,
                    current_code=session.current_code,
                    remaining=targets_to_json(session.remaining),
                    targets=targets_to_json(session.targets),
                    iterations=iterations_to_json(session.iterations),
                    status=status,
                    last_error_code=last_error_code,
                    baseline=self._baseline_after_success(job),
                )
            if not persisted:
                return await self._discard_unpersisted(job, user_id=user_id)
            await self._session.commit()
            await self._session.refresh(job)
            return job
        except BudgetExhausted:
            if session is not None:
                persisted = await self._jobs.complete_iteration(
                    job.id,
                    owner=owner,
                    iteration=session.iteration,
                    current_code=session.current_code,
                    remaining=targets_to_json(session.remaining),
                    targets=targets_to_json(session.targets),
                    iterations=iterations_to_json(session.iterations),
                    status="partial",
                    last_error_code="budget",
                )
                if not persisted:
                    return await self._discard_unpersisted(
                        job,
                        user_id=user_id,
                    )
                await self._session.commit()
            return await self._reload(job, user_id=user_id)
        except CorrectionInvalidResponseError:
            return await self._transient_failure(
                job,
                owner,
                "invalid_response",
                settings,
                user_id=user_id,
            )
        except CorrectionSafetyError:
            await self._fail(job, owner, "safety_rejected")
            logger.warning("correction job advance safety rejected id=%s", job.id)
            return await self._reload(job, user_id=user_id)
        except CorrectionTimeoutError:
            return await self._transient_failure(
                job,
                owner,
                "timeout",
                settings,
                user_id=user_id,
            )
        except CorrectionProviderError:
            return await self._transient_failure(
                job,
                owner,
                "provider_error",
                settings,
                user_id=user_id,
            )
        except UnsupportedLanguageError:
            await self._fail(job, owner, "unsupported_language")
            return await self._reload(job, user_id=user_id)
        except Exception as exc:  # noqa: BLE001 - record failure, never leak
            return await self._transient_failure(
                job,
                owner,
                type(exc).__name__[:64],
                settings,
                user_id=user_id,
            )

    # ------------------------------------------------------------- internals
    def _build_session(
        self,
        job: CorrectionJob,
        settings: Any,
    ) -> tuple[CorrectionSession, CorrectionPlanner]:
        baseline_payload = job.baseline if isinstance(job.baseline, dict) else {}
        baseline = baseline_from_json(baseline_payload)
        planner = CorrectionPlanner(settings)
        repository_context = _context_from_payload(baseline_payload)
        protheus_version = (
            baseline_payload.get("protheus_version")
            if isinstance(baseline_payload, dict)
            else None
        )
        current = planner.baseline(
            job.current_code,
            language=job.language,
            file=job.file,
            context=_validation_context(
                file=job.file,
                repository_context=repository_context,
                protheus_version=protheus_version,
            ),
            validate=validate_source,
        )
        targets = targets_from_json(job.targets)
        remaining_payload = targets_from_json(job.remaining)
        if not remaining_payload and job.status in {"queued"}:
            remaining_payload = list(targets)
        by_key = {target.key: target for target in targets}
        remaining: list[PlanTarget] = []
        for saved in remaining_payload:
            target = by_key.get(saved.key)
            if target is None:
                # A target persisted only in ``remaining`` (for example after a
                # future schema addition) is still processed, never dropped.
                target = saved
                targets.append(target)
                by_key[target.key] = target
            else:
                target.state = saved.state or target.state
                target.reason = saved.reason
                target.ref = target.ref.model_copy(
                    update={
                        "line": saved.ref.line or target.ref.line,
                        "column": saved.ref.column or target.ref.column,
                    }
                )
            if target.state in _NON_ACTIONABLE_STATES:
                # Retrying a target the validator can never re-check (or one
                # already corrected) cannot produce evidence: it would only
                # spend one provider call per advance. Rows persisted before
                # this invariant existed are normalized here.
                continue
            remaining.append(target)
        remaining_keys = {target.key for target in remaining}
        for target in targets:
            if target.key not in remaining_keys and target.state == "detected":
                # A target that is neither pending nor already resolved cannot
                # be assumed corrected: there was no re-validation proving it.
                target.state = "not_verifiable"
                target.reason = "missing_from_remaining"
        budget = float(job.budget_seconds or 0.0)
        session = CorrectionSession(
            language=job.language,
            file=job.file,
            original_code=job.source_code,
            current_code=job.current_code,
            baseline=baseline,
            targets=targets,
            remaining=remaining,
            iterations=list(job.iterations or []),
            current_diagnostics=current.diagnostics,
            current_issues=current.issues,
            iteration=int(job.iteration or 0),
            max_iterations=int(job.max_iterations or 3),
            budget_seconds=budget,
            deadline=time.monotonic() + budget,
            repository_context=repository_context,
            protheus_version=protheus_version,
            model=None,
        )
        session.validator_available = current.validator_available
        return session, planner

    @staticmethod
    def _status_after_iteration(
        session: CorrectionSession,
        run: Any,
    ) -> str:
        if run.final_status == "blocked":
            return "blocked"
        if run.final_status == "failed":
            return "failed"
        if run.final_status == "complete":
            return "complete"
        if session.iteration >= session.max_iterations:
            return "partial" if run.final_status == "partial" else run.final_status
        if not session.remaining:
            return "partial" if run.final_status == "partial" else run.final_status
        return "running"

    @staticmethod
    def _iteration_is_terminal(session: CorrectionSession) -> bool:
        """Return whether this iteration reaches the job's final state.

        Only a terminal iteration may turn still-pending targets into final
        ``not_corrected``/``not_verifiable`` states; an intermediate advance
        keeps them ``detected`` so the persisted resume point stays honest.
        """
        return (
            session.final_status in {"blocked", "failed"}
            or not session.remaining
            or session.iteration >= session.max_iterations
        )

    @staticmethod
    def _baseline_payload(job: CorrectionJob) -> dict[str, Any]:
        payload = job.baseline
        return dict(payload) if isinstance(payload, dict) else {}

    def _baseline_after_success(self, job: CorrectionJob) -> dict[str, Any]:
        """Return the baseline without the transient-failure bookkeeping."""
        payload = self._baseline_payload(job)
        payload.pop("transient_attempts", None)
        payload.pop("transient_error", None)
        return payload

    async def _transient_failure(
        self,
        job: CorrectionJob,
        owner: str,
        error_code: str,
        settings: Any,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        """Release the lease but keep the job resumable (M2).

        Structural problems (safety rejection, unsupported language, a confirmed
        cycle) are terminal; a timeout/invalid response/provider error is not.
        The attempt counter is persisted in the baseline JSON (no schema change)
        and resets on the next successful iteration. After the configured number
        of consecutive failures the job becomes ``failed`` with an explicit code,
        so a permanently broken provider cannot be retried forever.
        """
        payload = self._baseline_payload(job)
        attempts = _as_int(payload.get("transient_attempts")) + 1
        max_attempts = max(
            1,
            int(
                getattr(
                    settings,
                    "correction_job_max_transient_attempts",
                    3,
                )
                or 3
            ),
        )
        if attempts >= max_attempts:
            exhausted_code = f"{error_code[:40]}_attempts_exhausted"
            await self._fail(job, owner, exhausted_code)
            logger.warning(
                "correction job advance attempts exhausted id=%s code=%s "
                "attempts=%d",
                job.id,
                error_code,
                attempts,
            )
            return await self._reload(job, user_id=user_id)

        remaining = targets_from_json(job.remaining)
        iteration = int(job.iteration or 0)
        max_iterations = int(job.max_iterations or 0)
        status = (
            "running"
            if remaining and iteration < max_iterations
            else "partial"
        )
        payload["transient_attempts"] = attempts
        payload["transient_error"] = error_code
        persisted = await self._jobs.mark_retry(
            job.id,
            owner=owner,
            status=status,
            last_error_code=error_code,
            baseline=payload,
        )
        await self._session.commit()
        if not persisted:
            logger.warning(
                "correction job retry could not be persisted id=%s code=%s",
                job.id,
                error_code,
            )
            return await self._discard_unpersisted(job, user_id=user_id)
        logger.warning(
            "correction job advance transient failure id=%s code=%s attempt=%d/%d",
            job.id,
            error_code,
            attempts,
            max_attempts,
        )
        return await self._reload(job, user_id=user_id)

    async def _fail(
        self,
        job: CorrectionJob,
        owner: str,
        error_code: str,
    ) -> None:
        persisted = await self._jobs.mark_failed(
            job.id,
            owner=owner,
            error_code=error_code,
        )
        await self._session.commit()
        if not persisted:
            logger.warning(
                "correction job could not be marked failed id=%s code=%s",
                job.id,
                error_code,
            )

    async def _discard_unpersisted(
        self,
        job: CorrectionJob,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        """Discard an iteration the lease no longer owns and reload the truth.

        ``complete_iteration`` only updates a row still leased by this request.
        A zero row count means another invocation owns the row now; leaking the
        in-memory state would report progress that was never persisted.
        """
        job_id = job.id
        logger.warning(
            "correction job advance lost its lease; iteration not persisted "
            "id=%s",
            job_id,
        )
        await self._session.rollback()
        refreshed = await self._jobs.get_by_id(job_id, user_id=user_id)
        if refreshed is None:
            raise CorrectionJobNotFoundError("Correction job not found")
        return refreshed

    async def _reload(
        self,
        job: CorrectionJob,
        *,
        user_id: str | None,
    ) -> CorrectionJob:
        # ``expire_on_commit=False`` keeps the identity map populated, so force
        # a fresh read: the UPDATE released the lease outside the ORM. Read the
        # id before expiring, because expired attribute access is sync IO.
        job_id = job.id
        self._session.expire_all()
        refreshed = await self._jobs.get_by_id(job_id, user_id=user_id)
        return refreshed or job


def _as_uuid(value: UUID | str | None) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _context_from_payload(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    raw = payload.get("repository_context")
    if not isinstance(raw, dict):
        return None
    from app.schemas.correction import CorrectionRepositoryContext

    try:
        return CorrectionRepositoryContext.model_validate(raw)
    except Exception:  # noqa: BLE001 - a malformed stored context is ignored
        return None


def _validation_context(
    *,
    file: str | None,
    repository_context: Any,
    protheus_version: str | None,
) -> Any:
    from app.languages.base import ValidationContext

    paths = getattr(repository_context, "paths", None) if repository_context else None
    return ValidationContext(
        path=file,
        known_paths=frozenset(paths or []),
        tree_complete=bool(getattr(repository_context, "tree_complete", True))
        if repository_context
        else True,
        truncated=bool(getattr(repository_context, "truncated", False))
        if repository_context
        else False,
        protheus_version=protheus_version,
    )


__all__ = ["CorrectionJobService"]
