"""Analysis completeness derivation.

The score only says *how good* the analysed code looks. Completeness says
*whether the analysis covered the target*. A neutral score of 100 must never be
presented as an evaluation when the validator did not run or the tree was
truncated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Literal, Mapping

CompletenessStatus = Literal["complete", "partial", "incomplete"]


@dataclass(frozen=True, slots=True)
class CompletenessResult:
    status: CompletenessStatus
    reasons: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return self.status == "complete"


def _exceeded_limits(limits: Any) -> list[str]:
    if limits is None:
        return []
    exceeded: list[str] = []
    if isinstance(limits, Mapping):
        for name, value in limits.items():
            if isinstance(value, Mapping):
                limit = value.get("limit")
                observed = value.get("observed")
                if (
                    isinstance(limit, (int, float))
                    and isinstance(observed, (int, float))
                    and observed > limit
                ):
                    exceeded.append(str(name))
            elif value is True:
                exceeded.append(str(name))
        return exceeded
    if isinstance(limits, Iterable) and not isinstance(limits, (str, bytes)):
        return [str(item) for item in limits if str(item).strip()]
    return exceeded


def _reason_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, Iterable):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


#: Reason prefixes that mean the target was not fully covered.
_INCOMPLETE_REASON_PREFIXES: tuple[str, ...] = (
    "unsplittable",
    "source_truncated",
    "failed_chunks",
    "limit_exceeded",
)


def derive_completeness(
    score_status: str | None = "evaluated",
    truncated: bool = False,
    skipped_files: Iterable[str] | int | None = None,
    checks_disabled: Iterable[str] | str | None = None,
    limits: Any = None,
    *,
    failed_chunks: int = 0,
    source_truncated: bool = False,
    unsplittable: bool = False,
    extra_reasons: Iterable[str] | str | None = None,
) -> CompletenessResult:
    """Derive the completeness status and its human-readable reasons.

    ``truncated`` keeps the historical meaning (repository tree/path set was
    truncated) and is only ``partial``. ``source_truncated``, failed chunks and
    an unsafe split mean the analyzed source was not fully covered, so they are
    ``incomplete``.
    """
    reasons: list[str] = []
    incomplete = False

    status = str(score_status or "evaluated").lower()
    if status == "skipped":
        reasons.append("score_status:skipped")
        incomplete = True
    elif status == "unavailable":
        reasons.append("score_status:unavailable")
        incomplete = True
    elif status == "partial":
        reasons.append("score_status:partial")

    if truncated:
        reasons.append("tree_truncated")

    if source_truncated:
        reasons.append("source_truncated")
        incomplete = True

    if isinstance(skipped_files, int) and not isinstance(skipped_files, bool):
        skipped_count = skipped_files
    else:
        skipped_count = len(_reason_list(skipped_files))
    if skipped_count:
        reasons.append(f"skipped_files:{skipped_count}")
        incomplete = True

    disabled = _reason_list(checks_disabled)
    if disabled:
        reasons.append("checks_disabled:" + ",".join(sorted(disabled)))

    for name in _exceeded_limits(limits):
        reasons.append(f"limit_exceeded:{name}")
        incomplete = True

    if failed_chunks and failed_chunks > 0:
        reasons.append(f"failed_chunks:{failed_chunks}")
        incomplete = True

    if unsplittable:
        reasons.append("unsplittable")
        incomplete = True

    for reason in _reason_list(extra_reasons):
        if reason not in reasons:
            reasons.append(reason)
        if reason.startswith(_INCOMPLETE_REASON_PREFIXES):
            incomplete = True

    if incomplete:
        return CompletenessResult("incomplete", tuple(reasons))
    if reasons:
        return CompletenessResult("partial", tuple(reasons))
    return CompletenessResult("complete", ())


__all__ = ["CompletenessResult", "CompletenessStatus", "derive_completeness"]
