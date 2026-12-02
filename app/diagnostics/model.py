"""Canonical diagnostic dataclass and vocabularies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

DiagnosticKind = Literal["error", "recommendation"]
DiagnosticState = Literal[
    "detected",
    "corrected",
    "not_corrected",
    "not_verifiable",
    "false_positive",
    "regressed",
]

#: Version of the fingerprint algorithm. Bump it only when the canonical
#: payload changes, so persisted ids remain interpretable.
FINGERPRINT_VERSION = 1

#: Additive fields that are omitted from the issue-shaped dict when ``None``.
#: The legacy keys stay present even when ``None`` so the historical language
#: validator payload shape is preserved.
_OPTIONAL_ISSUE_FIELDS: tuple[str, ...] = (
    "id",
    "kind",
    "state",
    "provenance",
    "occurrence",
    "fingerprint_version",
)


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One canonical, deduplicated diagnostic.

    ``base_id`` identifies the problem independently of its position.
    ``id`` identifies one occurrence of that problem. The legacy issue fields
    (``severity``/``message``/``line``) keep their original values.
    """

    id: str
    base_id: str
    fingerprint_version: int
    language: str
    file: str | None
    line: int | None
    column: int | None
    severity: str
    kind: DiagnosticKind
    rule_id: str
    cause: str | None
    message: str
    code: str | None
    origin: str | None
    analysis_kind: str | None
    provenance: tuple[str, ...]
    occurrence: int
    state: DiagnosticState

    def as_issue_dict(self) -> dict[str, Any]:
        """Return the issue-shaped representation used by the API payload.

        ``severity``/``message``/``line`` are always present, including an
        explicit ``line: null``. Legacy language-validator keys are also always
        present to preserve their historical shape; only the additive
        fingerprint fields are omitted when unavailable.
        """
        data: dict[str, Any] = {
            "severity": self.severity,
            "message": self.message,
            "line": self.line,
            "cause": self.cause,
            "file": self.file,
            "column": self.column,
            "language": self.language,
            "origin": self.origin,
            "analysis_kind": self.analysis_kind,
            "code": self.code,
            "rule_id": self.rule_id,
            "id": self.id,
            "kind": self.kind,
            "state": self.state,
            "provenance": list(self.provenance),
            "occurrence": self.occurrence,
            "fingerprint_version": self.fingerprint_version,
        }
        for key in _OPTIONAL_ISSUE_FIELDS:
            if data.get(key) is None:
                data.pop(key, None)
        return data

    def as_metadata(self) -> dict[str, Any]:
        """Return diagnostic metadata without duplicating the issue payload."""
        return {
            "id": self.id,
            "base_id": self.base_id,
            "fingerprint_version": self.fingerprint_version,
            "language": self.language,
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "rule_id": self.rule_id,
            "kind": self.kind,
            "occurrence": self.occurrence,
            "state": self.state,
            "provenance": list(self.provenance),
        }

    def as_dict(self) -> dict[str, Any]:
        """Alias for :meth:`as_issue_dict` for generic consumers."""
        return self.as_issue_dict()


__all__ = [
    "Diagnostic",
    "DiagnosticKind",
    "DiagnosticState",
    "FINGERPRINT_VERSION",
]
