"""Canonical diagnostic model, fingerprinting and aggregation.

The package is intentionally independent from FastAPI, agents and the LLM: it
only defines identities and counts for deterministic findings.
"""

from app.diagnostics.aggregate import (
    AggregatedResult,
    aggregate,
    aggregate_analyses,
)
from app.diagnostics.catalog import (
    canonical_cause,
    resolve_kind,
    resolve_rule_id,
)
from app.diagnostics.completeness import (
    CompletenessResult,
    derive_completeness,
)
from app.diagnostics.fingerprint import (
    FINGERPRINT_VERSION,
    assign_ids,
    base_id_for,
    diagnostic_id,
)
from app.diagnostics.matching import MatchResult, match_diagnostics
from app.diagnostics.model import Diagnostic, DiagnosticKind, DiagnosticState
from app.diagnostics.state import can_transition, transition
from app.diagnostics.text import normalize_anchor, normalize_message

__all__ = [
    "AggregatedResult",
    "CompletenessResult",
    "Diagnostic",
    "DiagnosticKind",
    "DiagnosticState",
    "FINGERPRINT_VERSION",
    "MatchResult",
    "aggregate",
    "aggregate_analyses",
    "assign_ids",
    "base_id_for",
    "can_transition",
    "canonical_cause",
    "derive_completeness",
    "diagnostic_id",
    "match_diagnostics",
    "normalize_anchor",
    "normalize_message",
    "resolve_kind",
    "resolve_rule_id",
    "transition",
]
