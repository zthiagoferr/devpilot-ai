"""Stable diagnostics fingerprints.

``base_id`` identifies *what* the problem is and deliberately excludes
``line``/``column``. ``id`` identifies one occurrence of that problem.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import replace
from typing import Any, Iterable

from app.diagnostics.model import FINGERPRINT_VERSION, Diagnostic
from app.diagnostics.text import normalize_anchor

_ID_LENGTH = 24


def canonical_json(payload: Any) -> str:
    """Return a deterministic JSON representation for hashing."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:_ID_LENGTH]


def base_id_for(
    language: str | None,
    file: str | None,
    rule_id: str,
    kind: str,
    anchor: str | None,
    version: int = FINGERPRINT_VERSION,
) -> str:
    """Return the position-independent identity of one problem."""
    payload = {
        "v": version,
        "language": str(language or ""),
        "file": str(file or ""),
        "rule_id": str(rule_id or ""),
        "kind": str(kind or ""),
        "anchor": normalize_anchor(anchor),
    }
    return _digest(canonical_json(payload))


def diagnostic_id(base_id: str, occurrence: int) -> str:
    """Return the identity of one occurrence of ``base_id``."""
    return _digest(f"{base_id}:{int(occurrence)}")


def assign_ids(diagnostics: Iterable[Diagnostic]) -> list[Diagnostic]:
    """Number occurrences 1..N per ``base_id`` and return rebuilt diagnostics.

    The input order is preserved for the returned list; occurrence numbers are
    assigned by ``(line, column, input order)`` so the result is deterministic
    and stable when unrelated lines are inserted.
    """
    items = list(diagnostics)
    grouped: dict[str, list[int]] = defaultdict(list)
    for index, diagnostic in enumerate(items):
        grouped[diagnostic.base_id].append(index)

    assigned: dict[int, Diagnostic] = {}
    for base_id, indexes in grouped.items():
        ordered = sorted(
            indexes,
            key=lambda index: (
                items[index].line is None,
                items[index].line or 0,
                items[index].column or 0,
                index,
            ),
        )
        for occurrence, index in enumerate(ordered, start=1):
            assigned[index] = replace(
                items[index],
                occurrence=occurrence,
                id=diagnostic_id(base_id, occurrence),
            )

    return [assigned[index] for index in range(len(items))]


__all__ = [
    "FINGERPRINT_VERSION",
    "assign_ids",
    "base_id_for",
    "canonical_json",
    "diagnostic_id",
]
