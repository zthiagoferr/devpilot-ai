"""Deterministic validator selection and error containment.

The registry is the only entry point upper layers need. It detects the
language, picks a validator, and converts unexpected validator failures into a
stable result instead of propagating an exception into the API.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from app.languages.base import (
    AUTO_CONFIDENCE_THRESHOLD,
    CANDIDATE_CONFIDENCE_FLOOR,
    SUPPORTED_LANGUAGES,
    Detection,
    LanguageIssue,
    LanguageValidator,
    UnsupportedLanguageError,
    ValidationContext,
    ValidationResult,
    compute_score,
    copy_coverage,
)
from app.languages.chunked import validate_chunked
from app.languages.detector import detect_language
from app.languages.partition import PartitionLimits
from app.languages.spec import SPECS
from app.languages.validators.advpl_official import (
    OfficialAdvplValidatorUnavailable,
    get_official_validator,
)

logger = logging.getLogger(__name__)

#: Language -> validator instance, derived from :data:`SPECS`.
_VALIDATORS: dict[str, LanguageValidator] = {
    language: spec.create_validator() for language, spec in SPECS.items()
}


def get_validator(language: str) -> LanguageValidator:
    """Return the validator registered for ``language``.

    Raises :class:`UnsupportedLanguageError` for ``unknown``, empty, or
    unsupported values.
    """
    if not isinstance(language, str):
        raise UnsupportedLanguageError(str(language))
    normalized = language.strip().lower()
    validator = _VALIDATORS.get(normalized)
    if validator is None:
        raise UnsupportedLanguageError(language)
    return validator


def validate_source(
    source: str,
    *,
    requested_language: str | None = None,
    path: str | None = None,
    context: ValidationContext | None = None,
    chunking: bool = True,
    limits: PartitionLimits | None = None,
) -> ValidationResult:
    """Detect and structurally validate ``source``.

    ``requested_language`` takes precedence over the path. Unknown detections
    return an informational result with ``metadata["validator"] is None``. A
    validator exception is converted into a warning issue; it never escapes
    this function. Invalid non-empty manual language values raise
    :class:`UnsupportedLanguageError`, because they indicate a caller bug
    rather than an analyzable file.

    ``chunking`` (default ``True``) enables safe partitioning of large sources.
    ``limits`` overrides the configured thresholds; the legacy signature keeps
    working because both arguments are optional.
    """
    effective_context = _context_for(path, context)
    document_path = effective_context.path
    detection = detect_language(
        source,
        path=document_path,
        requested=requested_language,
    )

    if detection.language == "unknown" or detection.confidence < (
        CANDIDATE_CONFIDENCE_FLOOR
    ):
        return _unknown_result(detection, document_path)

    validator = get_validator(detection.language)
    if detection.language == "advpl":
        try:
            official_validator = get_official_validator(_settings())
        except OfficialAdvplValidatorUnavailable as exc:
            # Enabled but unavailable: fail explicitly instead of silently
            # downgrading to the heuristic validator.
            return _official_advpl_unavailable_result(
                detection,
                document_path,
                exc,
            )
        if official_validator is not None:
            validator = official_validator

    try:
        if chunking and _chunking_enabled():
            result = validate_chunked(
                validator,
                source,
                effective_context,
                language=detection.language,
                detection=detection,
                limits=limits,
            )
        else:
            result = validator.validate(source, effective_context)
        if not isinstance(result, ValidationResult):
            raise TypeError("Validator did not return a ValidationResult.")
    except Exception as exc:  # noqa: BLE001 - validator failures are contained
        logger.warning(
            "Language validator failed: %s",
            type(exc).__name__,
        )
        issue = LanguageIssue(
            severity="warning",
            message=(
                "The language validator could not complete the structural "
                "analysis."
            ),
            cause="validator_error",
            file=document_path,
            language=detection.language,
        )
        issues = (issue,)
        return ValidationResult(
            language=detection.language,
            detection=detection,
            issues=issues,
            score=compute_score(issues),
            summary="Structural validation could not be completed.",
            metadata={
                "validator": None,
                "score_status": "unavailable",
            },
        )

    # A validator actually ran, so the score is an evaluation rather than a
    # neutral 100. The explicit flag lets the UI distinguish this case from an
    # unknown language whose informational issue has zero severity weight.
    metadata: dict[str, Any] = dict(result.metadata)
    metadata["validation_skipped"] = False
    metadata["score_status"] = "evaluated"
    coverage = _coverage_for(validator, result)
    if coverage is not None:
        metadata["coverage"] = coverage
    result = replace(result, detection=detection, metadata=metadata)
    if (
        CANDIDATE_CONFIDENCE_FLOOR
        <= detection.confidence
        < AUTO_CONFIDENCE_THRESHOLD
    ):
        result = _flag_low_confidence(result, document_path)

    return result


def _settings() -> Any:
    from app.core.config import get_settings

    return get_settings()


def _chunking_enabled() -> bool:
    return bool(getattr(_settings(), "analysis_chunking_enabled", True))


def _official_advpl_unavailable_result(
    detection: Detection,
    document_path: str | None,
    exc: Exception,
) -> ValidationResult:
    """Return an explicit incomplete result when official ADVPL is enabled."""
    reason = "official_validator_unavailable:advpl"
    issue = LanguageIssue(
        severity="high",
        message=(
            "Official ADVPL validation is enabled but no official validator is "
            "available in this build."
        ),
        cause="official_validator_unavailable",
        file=document_path,
        language="advpl",
    )
    issues = (issue,)
    return ValidationResult(
        language="advpl",
        detection=detection,
        issues=issues,
        score=compute_score(issues),
        summary="Official ADVPL validation could not be completed.",
        metadata={
            "validator": {
                "name": "advpl_official",
                "official": True,
                "available": False,
            },
            "validation_skipped": False,
            "score_status": "unavailable",
            "analysis_completeness": "incomplete",
            "completeness_reasons": [
                reason,
                "checks_disabled:official_validation",
            ],
            "checks_disabled": ["official_validation"],
            "official_validation": {
                "enabled": True,
                "available": False,
                "reason": str(exc),
            },
        },
    )


def _context_for(
    path: str | None,
    context: ValidationContext | None,
) -> ValidationContext:
    if context is None:
        return ValidationContext(path=path)
    if path is not None and context.path != path:
        return replace(context, path=path)
    return context


def _unknown_result(
    detection: Detection,
    document_path: str | None,
) -> ValidationResult:
    low_confidence = (
        CANDIDATE_CONFIDENCE_FLOOR <= detection.confidence
        < AUTO_CONFIDENCE_THRESHOLD
    )
    cause = "language_low_confidence" if low_confidence else "language_undetected"
    message = (
        "Language detection confidence is too low for structural validation."
        if low_confidence
        else "Language could not be detected from the file path or content."
    )
    issue = LanguageIssue(
        severity="info",
        message=message,
        cause=cause,
        file=document_path,
        language="unknown",
    )
    issues = (issue,)
    return ValidationResult(
        language="unknown",
        detection=detection,
        issues=issues,
        score=compute_score(issues),
        summary="Language detection did not select a structural validator.",
        metadata={
            "validator": None,
            "validation_skipped": True,
            "score_status": "skipped",
            "detection_reason": detection.reason,
        },
    )


def _flag_low_confidence(
    result: ValidationResult,
    document_path: str | None,
) -> ValidationResult:
    issue = LanguageIssue(
        severity="info",
        message=(
            "Language detection confidence is low; structural findings should "
            "be reviewed."
        ),
        cause="language_low_confidence",
        file=document_path,
        language=result.language,
    )
    issues = (issue,) + tuple(result.issues)
    metadata: dict[str, Any] = dict(result.metadata)
    metadata["low_confidence"] = True
    metadata["score_status"] = "partial"
    if metadata.get("analysis_completeness") == "complete":
        metadata["analysis_completeness"] = "partial"
        reasons = list(metadata.get("completeness_reasons") or [])
        if "score_status:partial" not in reasons:
            reasons.append("score_status:partial")
        metadata["completeness_reasons"] = reasons
    return replace(
        result,
        issues=issues,
        score=compute_score(issues),
        metadata=metadata,
    )


def _coverage_for(
    validator: LanguageValidator,
    result: ValidationResult,
) -> dict[str, Any] | None:
    """Return the validator's declared coverage, if any.

    Validators may expose coverage through their result metadata or as a class
    attribute; both are accepted so adding coverage is purely additive.
    """
    declared = result.metadata.get("coverage")
    if not isinstance(declared, Mapping):
        declared = getattr(validator, "coverage", None)
    if not isinstance(declared, Mapping):
        return None
    return copy_coverage(declared)


__all__ = [
    "SUPPORTED_LANGUAGES",
    "UnsupportedLanguageError",
    "get_validator",
    "validate_source",
]
