"""Single-core frame-build P99 latency and peak-memory budget guard (1.2x baseline)."""

from .contracts import (
    FrameBudgetPolicy,
    FrameBudgetReport,
    FrameBuildObservation,
)
from .service import FrameBuildGuardService, percentile_nearest_rank

__all__ = [
    "FrameBuildGuardService",
    "FrameBudgetPolicy",
    "FrameBudgetReport",
    "FrameBuildObservation",
    "percentile_nearest_rank",
]
