"""Text normalization used by diagnostic anchors and legacy signatures."""

from __future__ import annotations

import re

_LINE_REFERENCE_RE = re.compile(
    r"\b(?:line|linha)\s*[:#]?\s*\d+(?:\s*[:,-]\s*\d+)?\b",
    re.IGNORECASE,
)
_LINE_COLUMN_RE = re.compile(r"\b\d+\s*:\s*\d+\b")
_WHITESPACE_RE = re.compile(r"\s+")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def normalize_message(value: str | None) -> str:
    """Return a position-insensitive, lower-case message anchor.

    Line references are removed because a moved finding is still the same
    finding; whitespace is collapsed so formatting never changes the identity.
    """
    if not isinstance(value, str):
        return ""
    text = _LINE_REFERENCE_RE.sub(" ", value)
    text = _LINE_COLUMN_RE.sub(" ", text)
    text = text.lower().strip()
    return _WHITESPACE_RE.sub(" ", text)


def normalize_anchor(value: str | None) -> str:
    """Alias kept explicit for call sites that build an anchor from source text."""
    return normalize_message(value)


def slugify(value: str | None, *, limit: int = 60) -> str:
    """Return an upper-case identifier slug for fallback rule ids."""
    if not isinstance(value, str):
        return ""
    slug = _SLUG_RE.sub("_", value.lower()).strip("_")
    return slug[:limit].upper()


__all__ = ["normalize_anchor", "normalize_message", "slugify"]
