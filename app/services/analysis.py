"""Application service for persisted analyses.

The service owns the read-only analysis flow: it validates the requested task,
enforces the configured source-code limit, detects the source language, runs the
orchestration pipeline, and persists a UI-ready normalized result. Development
tasks are deliberately not exposed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.agents.orchestrator import OrchestratorAgent
from app.core.config import get_settings
from app.core.repository_paths import (
    InvalidRepositoryPathError,
    normalize_repository_path,
)
from app.db.models import Analysis
from app.db.repositories import AnalysisRepository
from app.diagnostics.aggregate import aggregate, aggregate_analyses
from app.diagnostics.completeness import derive_completeness
from app.languages.base import ValidationContext, normalize_score_status
from app.languages.detector import detect_language
from app.schemas.analysis import AnalysisCreate, RepositoryContext
from app.services.relations import RepositorySource, build_repository_relations


# Public task name -> orchestrator task. ``code_analysis`` is the dashboard
# default and maps to the complete analysis pipeline so the consolidated
# ReportAgent result (code, tests, docs) is persisted.
_TASK_ALIASES: dict[str, str] = {
    "code_analysis": "full_analysis",
    "full_analysis": "full_analysis",
    "code": "code",
    "tests": "tests",
    "docs": "docs",
}


class InvalidAnalysisTaskError(ValueError):
    """Raised when the requested task is not a supported read-only analysis."""

    def __init__(self, task: str) -> None:
        self.task = task
        super().__init__(f"Unsupported analysis task: {task}")


class SourceCodeTooLargeError(ValueError):
    """Raised when the submitted source code exceeds the configured limit."""

    def __init__(self, size: int, limit: int) -> None:
        self.size = size
        self.limit = limit
        super().__init__(
            f"Source code is too large ({size} bytes); the limit is {limit} bytes."
        )


class RepositoryContextTooLargeError(ValueError):
    """Raised when the repository context exceeds a configured limit."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class InvalidRepositoryContextError(ValueError):
    """Raised when a repository context path is unsafe or malformed."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class AnalysisExecutionError(RuntimeError):
    """Raised when the orchestration pipeline cannot complete the analysis."""


@dataclass(frozen=True, slots=True)
class _PreparedRepositoryContext:
    """Normalized repository context ready for validation and relations."""

    paths: list[str] | None
    tree_complete: bool
    truncated: bool
    apps_json: dict[str, Any] | None
    apps_json_path: str | None
    sources: tuple[RepositorySource, ...]
    omitted_files: tuple[dict[str, str], ...] = ()


class AnalysisService:
    """Coordinate analysis orchestration and persistence."""

    def __init__(
        self,
        repository: AnalysisRepository,
        orchestrator: OrchestratorAgent | None = None,
    ) -> None:
        self._repository = repository
        self._orchestrator = (
            orchestrator if orchestrator is not None else OrchestratorAgent()
        )

    async def create_analysis(
        self,
        request: AnalysisCreate,
        user_id: str | None = None,
    ) -> Analysis:
        """Run and persist one analysis request.

        ``user_id`` is the verified Firebase uid (or ``None`` for an anonymous
        submission) and is decided by the API layer, never by the client body.
        """
        task = str(request.task).strip()
        project_name = str(request.project_name).strip()
        source_code = request.source_code
        repository_url = (request.repository_url or "").strip() or None
        file_path = getattr(request, "file_path", None)
        language = getattr(request, "language", None)
        protheus_version = getattr(request, "protheus_version", None)
        repository_context = getattr(request, "repository_context", None)

        orchestrator_task = _TASK_ALIASES.get(task)
        if orchestrator_task is None:
            raise InvalidAnalysisTaskError(task)

        self._enforce_source_code_limit(source_code)

        prepared_context: _PreparedRepositoryContext | None = None
        if repository_context is not None:
            prepared_context = self._prepare_repository_context(repository_context)

        detection = detect_language(
            source_code,
            path=file_path,
            requested=language,
        )
        validation_context = self._build_validation_context(
            prepared_context,
            file_path=file_path,
            protheus_version=protheus_version,
        )

        orchestration = await self._orchestrator.execute(
            {
                "task": orchestrator_task,
                "project_name": project_name,
                "source_code": source_code,
                "language": language,
                "file_path": file_path,
                "detection": detection,
                "validation_context": validation_context,
                "protheus_version": protheus_version,
            }
        )

        if orchestration.get("status") != "completed":
            raise AnalysisExecutionError(
                str(orchestration.get("message") or "Analysis could not be completed.")
            )

        result = self._normalize_result(orchestration, prepared=prepared_context)
        result["language"] = detection.language
        result["language_source"] = detection.source
        result["confidence"] = round(float(detection.confidence), 2)

        if prepared_context is not None:
            relations = build_repository_relations(
                prepared_context.sources,
                known_paths=(
                    frozenset(prepared_context.paths)
                    if prepared_context.paths is not None
                    else None
                ),
                tree_complete=prepared_context.tree_complete,
                truncated=prepared_context.truncated,
                apps_json=prepared_context.apps_json,
                apps_json_path=prepared_context.apps_json_path,
                max_edges=int(
                    getattr(get_settings(), "relations_max_edges", 5000)
                ),
            )
            # Relations are metadata only: score and issues are untouched.
            result["relations"] = relations
            if isinstance(result.get("report"), dict):
                result["report"]["relations"] = relations

        return await self._repository.create_analysis(
            task=task,
            project_name=project_name,
            source_code=source_code,
            result=result,
            status="completed",
            repository_url=repository_url,
            user_id=user_id,
        )

    async def list_analyses(
        self,
        limit: int = AnalysisRepository.DEFAULT_LIMIT,
        *,
        user_id: str,
    ) -> list[Analysis]:
        """Return the owner's persisted analyses, newest first."""
        return await self._repository.list_analyses(limit, user_id=user_id)

    async def get_analysis(
        self,
        analysis_id: UUID | str,
        *,
        user_id: str,
    ) -> Analysis | None:
        """Return one of the owner's analyses, or ``None`` when not visible."""
        try:
            identifier = (
                analysis_id
                if isinstance(analysis_id, UUID)
                else UUID(str(analysis_id))
            )
        except (TypeError, ValueError):
            return None
        return await self._repository.get_by_id(identifier, user_id=user_id)

    @staticmethod
    def _enforce_source_code_limit(source_code: str) -> None:
        limit = get_settings().max_source_code_bytes
        size = len(source_code.encode("utf-8"))
        if size > limit:
            raise SourceCodeTooLargeError(size, limit)

    @staticmethod
    def _normalize_repository_path(path: Any) -> str:
        """Return a safe repository-relative POSIX path or raise."""
        try:
            return normalize_repository_path(path)
        except InvalidRepositoryPathError as exc:
            raise InvalidRepositoryContextError(exc.reason) from None

    def _prepare_repository_context(
        self,
        context: RepositoryContext,
    ) -> _PreparedRepositoryContext:
        settings = get_settings()
        max_files = int(getattr(settings, "github_max_files", 1_000))
        max_file_bytes = int(getattr(settings, "github_max_file_bytes", 1_000_000))
        max_total_bytes = int(getattr(settings, "github_max_total_bytes", 5_000_000))

        if len(context.files) > max_files:
            raise RepositoryContextTooLargeError(
                f"Repository context has {len(context.files)} files; "
                f"the limit is {max_files}."
            )

        total_bytes = 0
        sources: list[RepositorySource] = []
        for item in context.files:
            path = self._normalize_repository_path(item.path)
            size = len(item.source_code.encode("utf-8"))
            if size > max_file_bytes:
                raise RepositoryContextTooLargeError(
                    f"Repository context file is too large ({size} bytes); "
                    f"the limit is {max_file_bytes} bytes."
                )
            total_bytes += size
            language = item.language
            if not isinstance(language, str) or not language.strip():
                language = detect_language(item.source_code, path=path).language
            else:
                language = language.strip().lower()
            sources.append(
                RepositorySource(
                    path=path,
                    source_code=item.source_code,
                    language=language,
                )
            )
        if total_bytes > max_total_bytes:
            raise RepositoryContextTooLargeError(
                f"Repository context is too large ({total_bytes} bytes); "
                f"the limit is {max_total_bytes} bytes."
            )

        paths: list[str] | None = None
        if context.paths is not None:
            # The path list is only reference metadata, but it is still bounded:
            # repositories may legitimately list more tree entries than are
            # supplied as file context, so the cap is twice the tree cap
            # (10_000 paths by default instead of 5_000).
            max_paths = int(getattr(settings, "github_max_tree_paths", 5_000)) * 2
            if len(context.paths) > max_paths:
                raise RepositoryContextTooLargeError(
                    f"Repository context has {len(context.paths)} paths; "
                    f"the limit is {max_paths}."
                )
            paths = [self._normalize_repository_path(path) for path in context.paths]

        apps_json_path = context.apps_json_path
        if apps_json_path is not None:
            apps_json_path = self._normalize_repository_path(apps_json_path)

        omitted_files: list[dict[str, str]] = []
        for omitted in context.omitted_files:
            path = self._normalize_repository_path(omitted.path)
            omitted_files.append(
                {"path": path, "reason": str(omitted.reason)}
            )

        return _PreparedRepositoryContext(
            paths=paths,
            tree_complete=bool(context.tree_complete),
            truncated=bool(context.truncated),
            apps_json=context.apps_json,
            apps_json_path=apps_json_path,
            sources=tuple(sources),
            omitted_files=tuple(omitted_files),
        )

    @staticmethod
    def _build_validation_context(
        prepared: _PreparedRepositoryContext | None,
        *,
        file_path: str | None,
        protheus_version: str | None,
    ) -> ValidationContext:
        if prepared is None:
            return ValidationContext(
                path=file_path,
                protheus_version=protheus_version,
            )
        return ValidationContext(
            path=file_path,
            known_paths=frozenset(prepared.paths or []),
            tree_complete=prepared.tree_complete,
            truncated=prepared.truncated,
            apps_json_path=prepared.apps_json_path,
            protheus_version=protheus_version,
        )

    @staticmethod
    def _normalize_result(
        orchestration: dict[str, Any],
        *,
        prepared: _PreparedRepositoryContext | None = None,
    ) -> dict[str, Any]:
        """Map an orchestration payload to the UI-facing result contract."""
        payload = orchestration.get("result")
        if not isinstance(payload, dict):
            payload = {}

        report = payload.get("report")
        insights = payload.get("insights")

        if isinstance(report, dict):
            aggregated = AnalysisService._aggregate_report(report)
            score = report.get("overall_score", 0)
            summary = report.get("summary", "")
            normalized_report: dict[str, Any] = report
        else:
            raw_issues = AnalysisService._as_issue_list(payload.get("issues"))
            agent_name = str(payload.get("agent") or "analysis")
            default_language = (
                payload.get("language")
                or (
                    "python"
                    if agent_name in {"code_agent", "test_agent", "docs_agent"}
                    else "unknown"
                )
            )
            aggregated = aggregate(
                raw_issues,
                default_language=default_language,
                provenance=(agent_name,),
            )
            score = payload.get("score", 0)
            summary = payload.get("summary", "")
            normalized_report = payload

        issues = aggregated.issues
        analysis_metadata = AnalysisService._collect_analysis_metadata(
            payload,
            report,
        )
        diagnostics = dict(aggregated.diagnostics_metadata)
        diagnostics.update(
            {
                "version": diagnostics.get("version", 1),
                "chunked": bool(analysis_metadata["chunked"]),
                "chunks": int(analysis_metadata["chunks"]),
                "failed_chunks": int(analysis_metadata["failed_chunks"]),
                "line_count": int(analysis_metadata["line_count"]),
                "analyzed_bytes": int(analysis_metadata["analyzed_bytes"]),
                "source_truncated": bool(analysis_metadata["source_truncated"]),
            }
        )
        if analysis_metadata["unsplittable"]:
            diagnostics["unsplittable"] = True
        if analysis_metadata["checks_disabled"]:
            diagnostics["checks_disabled"] = list(
                analysis_metadata["checks_disabled"]
            )

        result: dict[str, Any] = {
            "score": AnalysisService._as_score(score),
            "summary": "" if summary is None else str(summary),
            "issues": issues,
            "report": normalized_report,
            # Additive: an unknown language keeps a neutral score of 100, which
            # must never be presented as a real evaluation.
            "validation_skipped": AnalysisService._validation_skipped(
                payload,
                report,
            ),
            # Additive: canonical counting. ``total_issues`` is always the
            # length of the deduplicated list below.
            "total_issues": aggregated.total_issues,
            "issue_counts": aggregated.issue_counts,
            "diagnostics": diagnostics,
        }
        result["score_status"] = AnalysisService._score_status(
            payload,
            report,
            result["validation_skipped"],
        )
        checks_disabled = list(analysis_metadata["checks_disabled"])
        if result["validation_skipped"]:
            checks_disabled.append("validation")
        completeness = derive_completeness(
            score_status=result["score_status"],
            truncated=bool(prepared.truncated) if prepared is not None else False,
            skipped_files=(
                len(prepared.omitted_files)
                if prepared is not None and prepared.omitted_files
                else None
            ),
            checks_disabled=checks_disabled or None,
            limits=analysis_metadata["limits"],
            failed_chunks=int(analysis_metadata["failed_chunks"]),
            source_truncated=bool(analysis_metadata["source_truncated"]),
            unsplittable=bool(analysis_metadata["unsplittable"]),
            extra_reasons=analysis_metadata["completeness_reasons"],
        )
        result["analysis_completeness"] = completeness.status
        result["completeness_reasons"] = list(completeness.reasons)

        coverage = AnalysisService._coverage(
            payload,
            report,
            result["score_status"],
        )
        if coverage is not None:
            result["coverage"] = coverage
        if insights is not None:
            result["insights"] = insights

        # Keep the consolidated report synchronized with the canonical list,
        # including repository analyses. This is what makes the two numbers the
        # frontend used to show impossible to diverge.
        if isinstance(normalized_report, dict):
            normalized_report["total_issues"] = aggregated.total_issues
            normalized_report["issue_counts"] = aggregated.issue_counts
            normalized_report["issues"] = issues
            normalized_report["diagnostics"] = diagnostics
            normalized_report["analysis_completeness"] = completeness.status
            normalized_report["completeness_reasons"] = list(completeness.reasons)
        return result

    @staticmethod
    def _aggregate_report(report: dict[str, Any]):
        """Aggregate a consolidated report, falling back to its ``issues``."""
        analyses = report.get("analyses")
        if isinstance(analyses, dict):
            return aggregate_analyses(analyses)
        return aggregate(
            AnalysisService._as_issue_list(report.get("issues")),
            default_language=report.get("language") or "python",
            provenance=(str(report.get("agent") or "report"),),
        )

    @staticmethod
    def _collect_analysis_metadata(
        payload: dict[str, Any],
        report: Any,
    ) -> dict[str, Any]:
        """Merge the additive chunking/completeness metadata of every analysis.

        The primary language analysis carries it directly; the non-Python
        ``language_report_agent`` also exposes it at the report top level.
        """
        entries: list[dict[str, Any]] = []

        def add(value: Any) -> None:
            if isinstance(value, dict):
                entries.append(value)

        add(payload.get("analysis_metadata"))
        if isinstance(report, dict):
            top_level = report.get("analysis_metadata")
            if isinstance(top_level, dict):
                for value in top_level.values():
                    add(value)
            analyses = report.get("analyses")
            if isinstance(analyses, dict):
                for analysis in analyses.values():
                    if isinstance(analysis, dict):
                        add(analysis.get("analysis_metadata"))

        merged: dict[str, Any] = {
            "chunked": False,
            "chunks": 0,
            "failed_chunks": 0,
            "line_count": 0,
            "analyzed_bytes": 0,
            "source_truncated": False,
            "unsplittable": False,
            "checks_disabled": [],
            "completeness_reasons": [],
            "limits": None,
        }
        for entry in entries:
            merged["chunked"] = merged["chunked"] or bool(entry.get("chunked"))
            merged["chunks"] += int(entry.get("chunks") or 0)
            merged["failed_chunks"] += int(entry.get("failed_chunks") or 0)
            merged["line_count"] = max(
                merged["line_count"], int(entry.get("line_count") or 0)
            )
            merged["analyzed_bytes"] = max(
                merged["analyzed_bytes"], int(entry.get("analyzed_bytes") or 0)
            )
            merged["source_truncated"] = merged["source_truncated"] or bool(
                entry.get("source_truncated")
            )
            merged["unsplittable"] = merged["unsplittable"] or bool(
                entry.get("unsplittable")
            )
            for reason in entry.get("completeness_reasons") or []:
                if str(reason) not in merged["completeness_reasons"]:
                    merged["completeness_reasons"].append(str(reason))
            for disabled in entry.get("checks_disabled") or []:
                if str(disabled) not in merged["checks_disabled"]:
                    merged["checks_disabled"].append(str(disabled))
            limits = entry.get("limits")
            if isinstance(limits, dict):
                current = merged["limits"] or {}
                current.update(limits)
                merged["limits"] = current
        return merged

    @staticmethod
    def _score_status(
        payload: dict[str, Any],
        report: Any,
        validation_skipped: bool,
    ) -> str:
        """Return the score-confidence status for the normalized result.

        Older payloads (and the Python ``CodeAgent``, which does not use the
        structural validator yet) omit the field; they default to
        ``evaluated`` to preserve the historical contract.
        """
        direct = payload.get("score_status")
        if isinstance(direct, str):
            return normalize_score_status(direct)
        if isinstance(report, dict):
            report_status = report.get("score_status")
            if isinstance(report_status, str):
                return normalize_score_status(report_status)
            coverage = report.get("coverage")
            if isinstance(coverage, dict):
                statuses = [
                    normalize_score_status(entry.get("score_status"))
                    for entry in coverage.values()
                    if isinstance(entry, dict)
                ]
                for candidate in ("unavailable", "skipped", "partial"):
                    if candidate in statuses:
                        return candidate
                if statuses:
                    return "evaluated"
        if validation_skipped:
            return "skipped"
        return "evaluated"

    @staticmethod
    def _coverage(
        payload: dict[str, Any],
        report: Any,
        score_status: str,
    ) -> dict[str, Any] | None:
        """Return coverage keyed by language, or ``None`` when unavailable.

        Single-language agents expose ``{checks, limitations}`` while the
        language report exposes ``{language: {score_status, checks,
        limitations}}``; both are normalized to the keyed form (with the score
        status attached) to keep the frontend contract simple.
        """
        if isinstance(report, dict):
            report_coverage = report.get("coverage")
            if isinstance(report_coverage, dict):
                keyed: dict[str, Any] = {}
                for language, entry in report_coverage.items():
                    if not isinstance(entry, dict):
                        continue
                    normalized = dict(entry)
                    normalized.setdefault("score_status", score_status)
                    keyed[str(language)] = normalized
                if keyed:
                    return keyed
        single = payload.get("coverage")
        language = payload.get("language")
        if (
            isinstance(single, dict)
            and isinstance(language, str)
            and language.strip() != ""
        ):
            return {
                language: {"score_status": score_status, **dict(single)},
            }
        return None

    @staticmethod
    def _validation_skipped(payload: dict[str, Any], report: Any) -> bool:
        """Return whether no structural validator ran for the source.

        A single-language task carries the flag in the payload; a full analysis
        carries it inside each report analysis. Anything else defaults to
        ``False`` so the historical Python flow is unchanged.
        """
        direct = payload.get("validation_skipped")
        if isinstance(direct, bool):
            return direct
        if isinstance(report, dict):
            report_flag = report.get("validation_skipped")
            if isinstance(report_flag, bool):
                return report_flag
            analyses = report.get("analyses")
            if isinstance(analyses, dict):
                return any(
                    isinstance(analysis, dict)
                    and analysis.get("validation_skipped") is True
                    for analysis in analyses.values()
                )
        return False

    @staticmethod
    def _as_score(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _as_issue_list(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        normalized: list[dict[str, Any]] = []
        for issue in value:
            if isinstance(issue, dict):
                normalized.append(dict(issue))
            else:
                normalized.append({"message": str(issue)})
        return normalized

    @staticmethod
    def _flatten_issues(analyses: Any) -> list[dict[str, Any]]:
        """Return the canonical, deduplicated issue list for ``analyses``."""
        if not isinstance(analyses, dict):
            return []
        return aggregate_analyses(analyses).issues
