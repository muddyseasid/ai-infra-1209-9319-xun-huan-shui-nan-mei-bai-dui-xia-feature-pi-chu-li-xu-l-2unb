"""Typed contracts for single-core frame-build latency and peak-memory budget guarding."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Rule-switch peaks run single-core; P99 latency and peak memory are capped at
# 1.2x the current-version baseline.
DEFAULT_BUDGET_MULTIPLIER = 1.2
DEFAULT_P99_QUANTILE = 0.99


@dataclass(frozen=True)
class FrameBudgetPolicy:
    """Resource budget expressed as multiples of the current-version baseline."""

    budget_multiplier: float = DEFAULT_BUDGET_MULTIPLIER
    p99_quantile: float = DEFAULT_P99_QUANTILE
    baseline_p99_latency_ms: float | None = None
    baseline_peak_memory_kb: float | None = None
    single_core: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "budget_multiplier": self.budget_multiplier,
            "p99_quantile": self.p99_quantile,
            "baseline_p99_latency_ms": self.baseline_p99_latency_ms,
            "baseline_peak_memory_kb": self.baseline_peak_memory_kb,
            "single_core": self.single_core,
        }


@dataclass
class FrameBuildObservation:
    """One frame-build resource sample captured around build_feeding_frame."""

    pond_id: str
    contract_version: int
    elapsed_ms: float
    delta_memory_kb: float
    peak_memory_kb: float
    over_latency_budget: bool = False
    over_memory_budget: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "pond_id": self.pond_id,
            "contract_version": self.contract_version,
            "elapsed_ms": round(self.elapsed_ms, 4),
            "delta_memory_kb": round(self.delta_memory_kb, 4),
            "peak_memory_kb": round(self.peak_memory_kb, 4),
            "over_latency_budget": self.over_latency_budget,
            "over_memory_budget": self.over_memory_budget,
        }


@dataclass
class FrameBudgetReport:
    """Aggregate P99/peak-memory budget verdict across observed frame builds."""

    observations: list[FrameBuildObservation] = field(default_factory=list)
    sample_count: int = 0
    p99_latency_ms: float = 0.0
    peak_memory_kb: float = 0.0
    latency_limit_ms: float | None = None
    memory_limit_kb: float | None = None
    latency_breach_count: int = 0
    memory_breach_count: int = 0
    within_budget: bool = True
    single_core: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "p99_latency_ms": round(self.p99_latency_ms, 4),
            "peak_memory_kb": round(self.peak_memory_kb, 4),
            "latency_limit_ms": (
                round(self.latency_limit_ms, 4) if self.latency_limit_ms is not None else None
            ),
            "memory_limit_kb": (
                round(self.memory_limit_kb, 4) if self.memory_limit_kb is not None else None
            ),
            "latency_breach_count": self.latency_breach_count,
            "memory_breach_count": self.memory_breach_count,
            "within_budget": self.within_budget,
            "single_core": self.single_core,
            "observations": [obs.to_dict() for obs in self.observations],
        }
