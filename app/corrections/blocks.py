"""Apply a corrected syntactic block without touching the rest of the file.

The engine never asks the model to return a whole 9k-line file when the source
was partitioned. It sends the block text and applies the answer by character
offsets, then re-validates the whole remounted file.

Two defensive rules keep the remount safe:

* the block offsets must be valid for the current source (otherwise the block
  is rejected, never applied at a guessed position);
* if the original block ended with a newline and the model omitted it, the
  newline is restored. This is the only structural normalisation performed.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.languages.partition import SourceChunk

__all__ = ["BlockApplicationError", "apply_block", "prepare_block_text"]


class BlockApplicationError(ValueError):
    """Raised when a block cannot be applied to the current source."""


@dataclass(frozen=True, slots=True)
class BlockApplication:
    """Result of applying one block."""

    code: str
    replaced_text: str
    start_offset: int
    end_offset: int


def prepare_block_text(original: str, corrected: str) -> str:
    """Return the model block with a guarded trailing newline."""
    if not isinstance(corrected, str) or not corrected.strip():
        raise BlockApplicationError("The corrected block is empty.")
    if original.endswith("\n") and not corrected.endswith("\n"):
        return corrected + "\n"
    return corrected


def apply_block(
    source: str,
    chunk: SourceChunk,
    corrected_block: str,
) -> BlockApplication:
    """Replace ``chunk`` in ``source`` and return the remounted code."""
    if not isinstance(source, str):
        raise BlockApplicationError("The source is not text.")
    start = int(chunk.start_offset)
    end = int(chunk.end_offset)
    if start < 0 or end < start or end > len(source):
        raise BlockApplicationError("The block offsets are outside the source.")
    if source[start:end] != chunk.text:
        raise BlockApplicationError(
            "The block no longer matches the current source."
        )

    replacement = prepare_block_text(chunk.text, corrected_block)
    code = source[:start] + replacement + source[end:]
    return BlockApplication(
        code=code,
        replaced_text=replacement,
        start_offset=start,
        end_offset=end,
    )
