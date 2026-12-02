"""Canonical baseline and bounded work plan for iterative corrections.

Design goals:

* the baseline is the canonical diagnostic list (fingerprints, occurrences and
  single counting), not a loose list of messages;
* targets are ordered by severity/kind and grouped into batches of
  ``correction_batch_size``;
* large sources are split into safe syntactic blocks (the same partitioner the
  analysis pipeline uses) so one prompt never carries a whole 9k-line file;
* no target is dropped. A target that cannot be placed in a block stays in the
  plan and is processed with the whole file (explicitly, never silently).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from app.diagnostics.aggregate import AggregatedResult, aggregate
from app.diagnostics.catalog import resolve_kind, resolve_rule_id
from app.diagnostics.fingerprint import base_id_for, diagnostic_id
from app.diagnostics.matching import diagnostic_signature
from app.diagnostics.model import Diagnostic
from app.diagnostics.text import normalize_message
from app.languages.base import LanguageIssue, ValidationContext, ValidationResult
from app.languages.partition import (
    PartitionLimits,
    PartitionResult,
    SourceChunk,
    line_count,
    partition_source,
)
from app.schemas.correction import CorrectionIssueRef

#: Severity priority (most severe first), mirrored from the full prompt.
SEVERITY_ORDER: dict[str, int] = {
    "critical": 0,
    "blocker": 0,
    "fatal": 0,
    "high": 1,
    "error": 1,
    "major": 1,
    "medium": 2,
    "warning": 2,
    "moderate": 2,
    "low": 3,
    "minor": 3,
    "info": 4,
    "informational": 4,
    "suggestion": 4,
}

_MISSING_LINE = 1_000_000_000


def severity_rank(severity: str | None) -> int:
    """Return the ordering rank of a severity (unknown values last)."""
    return SEVERITY_ORDER.get((severity or "").strip().lower(), 4)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _normalize(value: str | None) -> str:
    return " ".join((value or "").lower().split())


def _similar_message(left: str | None, right: str | None) -> bool:
    first = normalize_message(left)
    second = normalize_message(right)
    if not first or not second:
        return False
    return first == second or first in second or second in first


@dataclass(frozen=True, slots=True)
class Baseline:
    """Canonical result of validating the submitted source."""

    result: ValidationResult | None
    diagnostics: tuple[Diagnostic, ...]
    issues: tuple[LanguageIssue, ...]
    validator_available: bool

    @property
    def language(self) -> str:
        return self.result.language if self.result is not None else "unknown"

    def issue_for(self, diagnostic: Diagnostic) -> LanguageIssue | None:
        """Return the validator issue represented by ``diagnostic``."""
        for issue in self.issues:
            if _diagnostic_matches_issue(diagnostic, issue):
                return issue
        return None


@dataclass
class PlanTarget:
    """One correction target with its canonical identity."""

    ref: CorrectionIssueRef
    base_id: str | None = None
    occurrence: int | None = None
    diagnostic_id: str | None = None
    state: str = "detected"
    reason: str | None = None
    stable_key: str = ""

    def __post_init__(self) -> None:
        if not self.stable_key:
            self.stable_key = self._compute_key()

    @property
    def line(self) -> int | None:
        return self.ref.line

    @property
    def severity(self) -> str:
        return self.ref.severity or "info"

    def _compute_key(self) -> str:
        if self.diagnostic_id:
            return f"id:{self.diagnostic_id}"
        if self.base_id:
            return f"base:{self.base_id}:{self.occurrence or 1}"
        return (
            "legacy:"
            f"{_normalize(self.ref.rule_id)}:"
            f"{_normalize(self.ref.cause)}:"
            f"{_normalize(self.ref.message)}:"
            f"{self.ref.line}"
        )

    @property
    def key(self) -> str:
        return self.stable_key or self._compute_key()

    def update_from(self, diagnostic: Diagnostic) -> None:
        """Refresh the position/identity from a canonical diagnostic."""
        self.base_id = diagnostic.base_id
        self.occurrence = diagnostic.occurrence
        self.diagnostic_id = diagnostic.id
        self.ref = self.ref.model_copy(
            update={
                "line": diagnostic.line or self.ref.line,
                "column": diagnostic.column or self.ref.column,
                "rule_id": self.ref.rule_id or diagnostic.rule_id,
                "base_id": diagnostic.base_id,
                "id": diagnostic.id,
            }
        )

    def as_dict(self) -> dict[str, Any]:
        data = self.ref.model_dump(mode="json", exclude_none=True)
        data.update(
            {
                "base_id": self.base_id,
                "occurrence": self.occurrence,
                "id": self.diagnostic_id,
                "state": self.state,
                "reason": self.reason,
            }
        )
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PlanTarget":
        payload = dict(data)
        base_id = payload.pop("base_id", None)
        occurrence = _as_int(payload.pop("occurrence", None))
        diagnostic_id = payload.pop("id", None)
        state = str(payload.pop("state", "detected") or "detected")
        reason = payload.pop("reason", None)
        ref = CorrectionIssueRef.model_validate(payload)
        return cls(
            ref=ref,
            base_id=base_id if isinstance(base_id, str) else None,
            occurrence=occurrence,
            diagnostic_id=diagnostic_id if isinstance(diagnostic_id, str) else None,
            state=state,
            reason=reason if isinstance(reason, str) else None,
        )


@dataclass(frozen=True, slots=True)
class WorkItem:
    """One LLM call: a batch of targets inside a syntactic block (or the file)."""

    targets: tuple[PlanTarget, ...]
    chunk: SourceChunk | None = None
    batch_index: int = 0
    block_index: int | None = None

    @property
    def is_block(self) -> bool:
        return self.chunk is not None

    @property
    def block_label(self) -> str:
        if self.chunk is None:
            return "file"
        return f"block:{self.chunk.start_line}-{self.chunk.end_line}"

    def as_progress(self) -> dict[str, Any]:
        return {
            "batch": self.batch_index,
            "block": self.block_label,
            "block_start_line": self.chunk.start_line if self.chunk else None,
            "block_end_line": self.chunk.end_line if self.chunk else None,
            "targets": [target.key for target in self.targets],
        }


@dataclass(frozen=True, slots=True)
class CorrectionPlan:
    """Full plan built from a source and its targets."""

    baseline: Baseline
    targets: tuple[PlanTarget, ...]
    partition: PartitionResult | None
    notes: tuple[str, ...] = ()

    @property
    def split(self) -> bool:
        return bool(self.partition and self.partition.split)


class CorrectionPlanner:
    """Build canonical targets and decide batches/blocks for one file."""

    def __init__(self, settings: Any | None = None) -> None:
        self._settings = settings

    # ------------------------------------------------------------- baseline
    def baseline(
        self,
        source: str,
        *,
        language: str,
        file: str | None,
        context: ValidationContext | None = None,
        validate: Any | None = None,
    ) -> Baseline:
        """Validate ``source`` and return its canonical diagnostics."""
        validator = validate
        if validator is None:
            from app.languages.registry import validate_source

            validator = validate_source

        result = validator(
            source,
            requested_language=language,
            path=file,
            context=context,
        )
        issues = tuple(result.issues)
        aggregated = aggregate(issue.as_dict() for issue in issues)
        metadata = (
            result.metadata if isinstance(result.metadata, Mapping) else {}
        )
        validator_available = bool(metadata.get("validator")) and (
            result.language not in {"", "unknown"}
        )
        return Baseline(
            result=result,
            diagnostics=aggregated.diagnostics,
            issues=issues,
            validator_available=validator_available,
        )

    # -------------------------------------------------------------- targets
    def build_plan(
        self,
        source: str,
        *,
        language: str,
        file: str | None,
        request_issues: Sequence[CorrectionIssueRef] = (),
        analysis_issues: Sequence[Mapping[str, Any]] | None = None,
        context: ValidationContext | None = None,
        validate: Any | None = None,
    ) -> CorrectionPlan:
        """Build the canonical baseline and the ordered target list."""
        baseline = self.baseline(
            source,
            language=language,
            file=file,
            context=context,
            validate=validate,
        )
        if request_issues:
            targets = self._targets_from_request(
                request_issues,
                baseline=baseline,
                language=language,
                file=file,
            )
        elif analysis_issues:
            targets = self._targets_from_analysis(
                analysis_issues,
                baseline=baseline,
                language=language,
                file=file,
            )
        else:
            targets = self._targets_from_baseline(baseline)

        targets = self._order_targets(targets)
        partition, notes = self._partition(source, language)
        return CorrectionPlan(
            baseline=baseline,
            targets=tuple(targets),
            partition=partition,
            notes=tuple(notes),
        )

    def _targets_from_baseline(
        self,
        baseline: Baseline,
    ) -> list[PlanTarget]:
        return [
            PlanTarget(
                ref=_ref_from_diagnostic(diagnostic),
                base_id=diagnostic.base_id,
                occurrence=diagnostic.occurrence,
                diagnostic_id=diagnostic.id,
                state="detected",
            )
            for diagnostic in baseline.diagnostics
        ]

    def _targets_from_analysis(
        self,
        issues: Sequence[Mapping[str, Any]],
        *,
        baseline: Baseline,
        language: str,
        file: str | None,
    ) -> list[PlanTarget]:
        aggregated: AggregatedResult = aggregate(
            issues,
            default_language=language,
            provenance=("analysis",),
        )
        targets: list[PlanTarget] = []
        for diagnostic in aggregated.diagnostics:
            # Prefer the position/identity of the validator when it reports the
            # same problem; the analysis list may contain AI-only findings too.
            matched = _find_diagnostic(diagnostic, baseline.diagnostics)
            chosen = matched or diagnostic
            targets.append(
                PlanTarget(
                    ref=_ref_from_diagnostic(chosen),
                    base_id=chosen.base_id,
                    occurrence=chosen.occurrence,
                    diagnostic_id=chosen.id,
                    state="detected",
                )
            )
        return targets

    def _targets_from_request(
        self,
        issues: Sequence[CorrectionIssueRef],
        *,
        baseline: Baseline,
        language: str,
        file: str | None,
    ) -> list[PlanTarget]:
        targets: list[PlanTarget] = []
        for ref in issues:
            base_id = ref.base_id
            occurrence = None
            diagnostic_id = ref.id
            line = ref.line
            matched = _match_ref_to_diagnostics(
                ref,
                baseline.diagnostics,
            )
            if matched is not None:
                base_id = matched.base_id
                occurrence = matched.occurrence
                diagnostic_id = matched.id
                line = line if line is not None else matched.line
            if not base_id:
                data = ref.model_dump(mode="json")
                rule_id = resolve_rule_id(data, language=language)
                kind = resolve_kind(data, rule_id)
                base_id = base_id_for(
                    language=language,
                    file=file,
                    rule_id=rule_id,
                    kind=kind,
                    anchor=normalize_message(ref.message),
                )
                occurrence = 1
            if not diagnostic_id and base_id:
                diagnostic_id = diagnostic_id_for(
                    base_id,
                    occurrence or 1,
                )
            if line is not None and line != ref.line:
                ref = ref.model_copy(update={"line": line})
            targets.append(
                PlanTarget(
                    ref=ref,
                    base_id=base_id,
                    occurrence=occurrence or 1,
                    diagnostic_id=diagnostic_id,
                )
            )
        return targets

    @staticmethod
    def _order_targets(targets: Iterable[PlanTarget]) -> list[PlanTarget]:
        ordered = list(targets)
        ordered.sort(
            key=lambda target: (
                severity_rank(target.severity),
                0 if _kind_is_error(target.ref) else 1,
                target.line is None,
                target.line or 0,
                target.key,
            )
        )
        unique: list[PlanTarget] = []
        seen: set[str] = set()
        for target in ordered:
            if target.key in seen:
                continue
            seen.add(target.key)
            unique.append(target)
        return unique

    # --------------------------------------------------------------- blocks
    def _partition(
        self,
        source: str,
        language: str,
    ) -> tuple[PartitionResult | None, list[str]]:
        settings = self._settings
        lines = int(
            getattr(settings, "correction_block_threshold", None)
            or getattr(settings, "correction_block_threshold_lines", 500)
            or 500
        )
        size = int(
            getattr(settings, "correction_block_threshold_bytes", 32_000)
            or 32_000
        )
        notes: list[str] = []
        if line_count(source) <= lines and len(source.encode("utf-8")) <= size:
            return None, notes

        limits = partition_limits(settings)
        result = partition_source(source, language, limits)
        if not result.split:
            notes.append(
                "blocks:whole_file"
                + (f":{result.reason}" if result.reason else "")
            )
        elif result.unsplittable:
            notes.append(f"blocks:unsplittable:{result.reason}")
        return result, notes

    def next_work_item(
        self,
        source: str,
        *,
        language: str,
        remaining: Sequence[PlanTarget],
        batch_index: int = 0,
    ) -> WorkItem | None:
        """Return the next batch/block, or ``None`` when nothing remains."""
        if not remaining:
            return None
        batch_size = int(
            getattr(self._settings, "correction_batch_size", 10) or 10
        )
        if batch_size < 1:
            batch_size = 1

        ordered = list(remaining)
        first = ordered[0]
        block = self._block_for(source, language, first)
        if block is None:
            selected = tuple(ordered[:batch_size])
            return WorkItem(
                targets=selected,
                chunk=None,
                batch_index=batch_index,
            )

        in_block = [
            target
            for target in ordered
            if target.line is not None
            and block.start_line <= target.line <= block.end_line
        ]
        selected = tuple(in_block[:batch_size])
        if not selected:  # defensive: a stale line must not drop the target
            selected = (first,)
        return WorkItem(
            targets=selected,
            chunk=block,
            batch_index=batch_index,
            block_index=block.index,
        )

    def _block_for(
        self,
        source: str,
        language: str,
        target: PlanTarget,
    ) -> SourceChunk | None:
        if target.line is None:
            return None
        partition, _notes = self._partition(source, language)
        if partition is None or not partition.split:
            return None
        for chunk in partition.chunks:
            if chunk.start_line <= target.line <= chunk.end_line:
                return chunk
        return None

    def blocks(
        self,
        source: str,
        language: str,
    ) -> tuple[SourceChunk, ...]:
        """Return the safe blocks for ``source`` (whole file when small)."""
        partition, _notes = self._partition(source, language)
        if partition is None:
            return ()
        return partition.chunks


def partition_limits(settings: Any | None = None) -> PartitionLimits:
    """Return the partition limits used for correction blocks.

    The configured thresholds are the preferred/soft bound; the hard bound is
    twice that value so the splitter can reach a safe syntactic boundary
    without ever truncating the source.
    """
    lines = max(
        1,
        int(
            getattr(settings, "correction_block_threshold", None)
            or getattr(settings, "correction_block_threshold_lines", 500)
            or 500
        ),
    )
    size = max(
        1,
        int(
            getattr(settings, "correction_block_threshold_bytes", 32_000)
            or 32_000
        ),
    )
    chunk_lines = max(
        1,
        int(getattr(settings, "correction_block_max_lines", lines) or lines),
    )
    chunk_bytes = max(
        1,
        int(getattr(settings, "correction_block_max_bytes", size) or size),
    )
    return PartitionLimits(
        split_lines=lines,
        split_bytes=size,
        hard_lines=max(lines * 2, chunk_lines),
        hard_bytes=max(size * 2, chunk_bytes),
        chunk_target_lines=chunk_lines,
    )


# ------------------------------------------------------------------ helpers
def _kind_is_error(ref: CorrectionIssueRef) -> bool:
    severity = (ref.severity or "").lower()
    return severity in {"critical", "high", "error", "medium", "warning"}


def _ref_from_diagnostic(diagnostic: Diagnostic) -> CorrectionIssueRef:
    return CorrectionIssueRef(
        message=diagnostic.message,
        severity=diagnostic.severity,
        line=diagnostic.line,
        column=diagnostic.column,
        rule_id=diagnostic.rule_id,
        code=diagnostic.code,
        cause=diagnostic.cause,
        base_id=diagnostic.base_id,
        id=diagnostic.id,
    )


def diagnostic_id_for(base_id: str, occurrence: int) -> str:
    """Public alias used by the planner (kept explicit for readability)."""
    return diagnostic_id(base_id, occurrence)


def _diagnostic_matches_issue(
    diagnostic: Diagnostic,
    issue: LanguageIssue,
) -> bool:
    if diagnostic.line != issue.line:
        return False
    return _similar_message(diagnostic.message, issue.message) and (
        _normalize(diagnostic.rule_id) == _normalize(issue.resolved_rule_id)
        or _normalize(diagnostic.cause) == _normalize(issue.cause)
        or _similar_message(diagnostic.message, issue.message)
    )


def _find_diagnostic(
    diagnostic: Diagnostic,
    candidates: Sequence[Diagnostic],
) -> Diagnostic | None:
    for candidate in candidates:
        if candidate.id == diagnostic.id:
            return candidate
        if (
            candidate.base_id == diagnostic.base_id
            and candidate.occurrence == diagnostic.occurrence
        ):
            return candidate
    for candidate in candidates:
        if candidate.line == diagnostic.line and _similar_message(
            candidate.message,
            diagnostic.message,
        ):
            return candidate
    return None


def _match_ref_to_diagnostics(
    ref: CorrectionIssueRef,
    diagnostics: Sequence[Diagnostic],
) -> Diagnostic | None:
    """Resolve an explicit target against the canonical baseline."""
    if ref.id:
        for diagnostic in diagnostics:
            if diagnostic.id == ref.id:
                return diagnostic
    if ref.base_id:
        for diagnostic in diagnostics:
            if diagnostic.base_id == ref.base_id:
                if ref.line is None or diagnostic.line == ref.line:
                    return diagnostic
        for diagnostic in diagnostics:
            if diagnostic.base_id == ref.base_id and _similar_message(
                diagnostic.message,
                ref.message,
            ):
                return diagnostic

    target_rule = _normalize(ref.rule_id)
    target_cause = _normalize(ref.cause)
    for diagnostic in diagnostics:
        if target_rule and target_rule in {
            _normalize(diagnostic.rule_id),
            _normalize(diagnostic.cause),
        }:
            if ref.line is None or diagnostic.line == ref.line:
                return diagnostic
        if target_cause and target_cause in {
            _normalize(diagnostic.rule_id),
            _normalize(diagnostic.cause),
        }:
            if ref.line is None or diagnostic.line == ref.line:
                return diagnostic

    for diagnostic in diagnostics:
        if _similar_message(diagnostic.message, ref.message):
            if ref.line is None or diagnostic.line == ref.line:
                return diagnostic
    return None


def target_for_diagnostic(diagnostic: Diagnostic) -> PlanTarget:
    """Build a target from an already canonical diagnostic."""
    return PlanTarget(
        ref=_ref_from_diagnostic(diagnostic),
        base_id=diagnostic.base_id,
        occurrence=diagnostic.occurrence,
        diagnostic_id=diagnostic.id,
    )


def diagnostic_signature_for(target: PlanTarget) -> str:
    """Return a stable legacy-compatible identity for a target."""
    if target.diagnostic_id:
        return f"id:{target.diagnostic_id}"
    if target.base_id:
        return f"base:{target.base_id}"
    return diagnostic_signature(target.ref)


__all__ = [
    "Baseline",
    "CorrectionPlan",
    "CorrectionPlanner",
    "PlanTarget",
    "SEVERITY_ORDER",
    "WorkItem",
    "diagnostic_id_for",
    "diagnostic_signature_for",
    "partition_limits",
    "severity_rank",
    "target_for_diagnostic",
]
