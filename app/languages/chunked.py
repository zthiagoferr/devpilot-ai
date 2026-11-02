"""Chunked validation with global offsets and structural-cause isolation.

The local pass runs inside syntactic blocks and is only allowed to report
findings that are independent of the whole file. Structural causes
(``unbalanced_*``, ``unclosed_block``, ``unmatched_closer``, ``unclosed_tag``,
``unexpected_closing_tag``, ``unbalanced_ifdef``) are filtered from local
results and emitted exclusively by the global pass, so a chunk boundary can
never fabricate a false "unbalanced" finding.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.diagnostics.completeness import derive_completeness
from app.languages.base import (
    Detection,
    LanguageIssue,
    ValidationContext,
    ValidationResult,
    compute_score,
)
from app.languages.partition import (
    PartitionLimits,
    PartitionResult,
    limits_for,
    line_count,
    partition_source,
)

#: Causes that require the whole source. They are removed from every local
#: pass and may only be produced by ``validate_global``.
STRUCTURAL_CAUSES: frozenset[str] = frozenset(
    {
        "unbalanced_parentheses",
        "unbalanced_braces",
        "unbalanced_delimiters",
        "unclosed_block",
        "unmatched_closer",
        "unclosed_tag",
        "unexpected_closing_tag",
        "unbalanced_ifdef",
        # Unterminated literals/comments make boundary detection unsafe; if one
        # is ever reported by a local pass it is a split artifact, not a block
        # finding.
        "unterminated_string",
        "unterminated_comment",
        "unterminated_template",
    }
)


def validate_chunked(
    validator: Any,
    source: str,
    context: ValidationContext,
    *,
    language: str,
    detection: Detection | None = None,
    limits: PartitionLimits | None = None,
) -> ValidationResult:
    """Validate ``source`` locally per block plus globally on the whole file."""
    effective_limits = limits or limits_for(language)
    lines = line_count(source)
    analyzed_bytes = len(source.encode("utf-8"))

    partition = partition_source(source, language, effective_limits)
    if not partition.split:
        result = validator.validate(source, context)
        return _finalize(
            result,
            partition=partition,
            lines=lines,
            analyzed_bytes=analyzed_bytes,
            chunked=False,
            failed_chunks=0,
            reasons=(),
            unsplittable=partition.unsplittable,
            unsplittable_reason=partition.reason,
            detection=detection,
        )

    local_fn = getattr(validator, "validate_local", None)
    global_fn = getattr(validator, "validate_global", None)
    if local_fn is None or global_fn is None:
        result = validator.validate(source, context)
        return _finalize(
            result,
            partition=partition,
            lines=lines,
            analyzed_bytes=analyzed_bytes,
            chunked=False,
            failed_chunks=0,
            reasons=("validator exposes no local/global split",),
            unsplittable=True,
            unsplittable_reason="validator exposes no local/global split",
            detection=detection,
        )

    collected: dict[tuple[object, ...], LanguageIssue] = {}
    failed_chunks = 0
    failed_reasons: list[str] = []

    for chunk in partition.chunks:
        try:
            chunk_issues = local_fn(chunk.text, context)
        except Exception as exc:  # noqa: BLE001 - one bad block is contained
            failed_chunks += 1
            failed_reasons.append(
                f"chunk_{chunk.index}:{type(exc).__name__}"
            )
            continue
        for issue in chunk_issues or ():
            if issue.cause in STRUCTURAL_CAUSES:
                # Defensive: a local pass must never emit a structural cause.
                continue
            global_issue = _with_global_line(issue, chunk.start_line)
            collected.setdefault(_issue_key(global_issue), global_issue)

    try:
        global_result = global_fn(source, context)
    except Exception as exc:  # noqa: BLE001 - report explicit incompleteness
        failed_chunks += 1
        failed_reasons.append(f"global:{type(exc).__name__}")
        global_result = validator.validate(source, context)

    for issue in global_result.issues:
        collected.setdefault(_issue_key(issue), issue)

    issues = tuple(
        sorted(
            collected.values(),
            key=lambda item: (
                item.line is None,
                item.line or 0,
                item.column or 0,
                item.cause,
                item.message,
            ),
        )
    )
    metadata: dict[str, Any] = dict(global_result.metadata)
    metadata["failed_chunk_reasons"] = failed_reasons
    return _finalize(
        replace(
            global_result,
            issues=issues,
            score=compute_score(issues),
            summary=(
                f"Structural analysis reported {len(issues)} issue(s) "
                f"across {len(partition.chunks)} chunk(s)."
                if issues
                else (
                    "Structural analysis found no issues "
                    f"across {len(partition.chunks)} chunk(s)."
                )
            ),
            metadata=metadata,
        ),
        partition=partition,
        lines=lines,
        analyzed_bytes=analyzed_bytes,
        chunked=True,
        failed_chunks=failed_chunks,
        reasons=(),
        unsplittable=False,
        unsplittable_reason=None,
        detection=detection,
    )


def _with_global_line(issue: LanguageIssue, start_line: int) -> LanguageIssue:
    if issue.line is None:
        return issue
    return replace(issue, line=start_line + max(0, issue.line - 1))


def _issue_key(issue: LanguageIssue) -> tuple[object, ...]:
    return (
        issue.cause,
        issue.line,
        issue.column,
        issue.message,
        issue.severity,
    )


def _finalize(
    result: ValidationResult,
    *,
    partition: PartitionResult,
    lines: int,
    analyzed_bytes: int,
    chunked: bool,
    failed_chunks: int,
    reasons: tuple[str, ...],
    unsplittable: bool,
    unsplittable_reason: str | None,
    detection: Detection | None,
) -> ValidationResult:
    metadata: dict[str, Any] = dict(result.metadata)
    metadata.update(
        {
            "chunked": bool(chunked),
            "chunks": len(partition.chunks) if partition.chunks else 1,
            "failed_chunks": int(failed_chunks),
            "line_count": int(lines),
            "analyzed_bytes": int(analyzed_bytes),
            "source_truncated": False,
            "unsplittable": bool(unsplittable),
        }
    )
    if unsplittable_reason:
        metadata["unsplittable_reason"] = unsplittable_reason

    extra_reasons = list(reasons)
    if unsplittable and unsplittable_reason:
        extra_reasons.append(f"unsplittable:{unsplittable_reason}")

    completeness = derive_completeness(
        score_status=str(metadata.get("score_status") or "evaluated"),
        checks_disabled=metadata.get("checks_disabled"),
        failed_chunks=failed_chunks,
        source_truncated=bool(metadata.get("source_truncated")),
        unsplittable=unsplittable,
        extra_reasons=extra_reasons,
    )
    metadata["analysis_completeness"] = completeness.status
    metadata["completeness_reasons"] = list(completeness.reasons)

    return replace(
        result,
        detection=detection or result.detection,
        metadata=metadata,
    )


__all__ = ["STRUCTURAL_CAUSES", "validate_chunked"]
