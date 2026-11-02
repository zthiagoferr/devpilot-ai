"""Iterative, verifiable AI correction (Fase 4).

The package is deliberately independent from FastAPI and the database:

* :mod:`app.corrections.plan` builds a canonical baseline and a bounded work
  plan (batches and syntactic blocks);
* :mod:`app.corrections.blocks` applies a corrected block by offsets;
* :mod:`app.corrections.engine` runs the re-validate -> match -> classify loop;
* :mod:`app.corrections.job` holds the resumeable-job helpers.

The LLM output is never executed. The only verification is the deterministic
local validator used by the analysis pipeline.
"""

from app.corrections.engine import (
    CorrectionRun,
    CorrectionSession,
    IterativeCorrectionEngine,
)
from app.corrections.plan import (
    Baseline,
    CorrectionPlanner,
    PlanTarget,
    WorkItem,
)

__all__ = [
    "Baseline",
    "CorrectionPlanner",
    "CorrectionRun",
    "CorrectionSession",
    "IterativeCorrectionEngine",
    "PlanTarget",
    "WorkItem",
]
