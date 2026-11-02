from typing import Any

from app.agents.base import BaseAgent
from app.diagnostics.aggregate import aggregate, aggregate_analyses

_PYTHON_AGENT_KEYS: frozenset[str] = frozenset({"code", "tests", "docs"})


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class ReportAgent(BaseAgent):
    """Consolidates specialized agent results into a final report."""

    def __init__(self) -> None:
        super().__init__(
            name="report_agent",
            responsibility="Consolidate analysis results into a final report.",
        )

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        project_name = context["project_name"]
        analyses = context["analyses"]

        if not analyses:
            return {
                "agent": self.name,
                "project_name": project_name,
                "overall_score": 0,
                "total_issues": 0,
                "issue_counts": {
                    "total": 0,
                    "errors": 0,
                    "recommendations": 0,
                    "by_severity": {},
                    "by_state": {},
                },
                "issues": [],
                "diagnostics": {"version": 1, "total": 0, "unique_base_ids": 0, "by_rule": {}},
                "analyses": {},
                "summary": "No analysis results were provided.",
            }

        canonical_analyses: dict[str, Any] = {}
        for key, analysis in analyses.items():
            if not isinstance(analysis, dict):
                continue
            item = dict(analysis)
            raw_issues = item.get("issues")
            if isinstance(raw_issues, (list, tuple)):
                language = (
                    item.get("language")
                    or ("python" if str(key) in _PYTHON_AGENT_KEYS else str(key))
                )
                agent = str(item.get("agent") or key)
                item["issues"] = aggregate(
                    [issue for issue in raw_issues if isinstance(issue, dict)],
                    default_language=language,
                    provenance=(agent,),
                ).issues
            canonical_analyses[key] = item

        aggregated = aggregate_analyses(canonical_analyses)

        # The score comes from the primary code analyzer. Averaging it with
        # documentation/test scores would let unrelated warnings change the
        # code-quality result.
        primary = canonical_analyses.get("code")
        if isinstance(primary, dict):
            overall_score = _as_int(primary.get("score"))
        else:
            scores = [
                _as_int(analysis.get("score"))
                for analysis in canonical_analyses.values()
                if isinstance(analysis, dict)
            ]
            overall_score = round(sum(scores) / len(scores)) if scores else 0

        total_issues = aggregated.total_issues

        return {
            "agent": self.name,
            "project_name": project_name,
            "overall_score": overall_score,
            "total_issues": total_issues,
            "issue_counts": aggregated.issue_counts,
            "issues": aggregated.issues,
            "diagnostics": aggregated.diagnostics_metadata,
            "analyses": canonical_analyses,
            "summary": (
                f"Analysis completed with an overall score of "
                f"{overall_score}/100 and {total_issues} issue(s) found."
            ),
        }
