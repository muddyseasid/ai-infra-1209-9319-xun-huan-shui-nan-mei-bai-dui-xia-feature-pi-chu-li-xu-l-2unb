"""Single-core frame-build resource guard enforcing the 1.2x P99 latency / peak-memory budget."""

from __future__ import annotations

import time
import tracemalloc
from contextlib import contextmanager
from typing import Any, Iterator

from .contracts import FrameBudgetPolicy, FrameBudgetReport, FrameBuildObservation


def percentile_nearest_rank(samples: list[float], quantile: float) -> float:
    """Nearest-rank percentile without third-party dependencies (P99 at quantile=0.99)."""
    if not samples:
        return 0.0
    if not 0.0 < quantile <= 1.0:
        raise ValueError("quantile must be within (0.0, 1.0]")
    ordered = sorted(samples)
    rank = max(1, int(round(quantile * len(ordered))))
    return ordered[rank - 1]


class FrameBuildGuardService:
    """Measures frame-build latency and peak memory and flags breaches of the 1.2x budget."""

    def __init__(self, policy: FrameBudgetPolicy | None = None) -> None:
        self.policy = policy or FrameBudgetPolicy()
        self._observations: list[FrameBuildObservation] = []

    # ------------------------------------------------------------- per-frame probe
    @contextmanager
    def measure_frame(
        self,
        pond_id: str,
        contract_version: int,
    ) -> Iterator[dict[str, Any]]:
        """Time one frame build and sample its peak Python allocation via tracemalloc."""
        owns_tracing = not tracemalloc.is_tracing()
        if owns_tracing:
            tracemalloc.start()
        tracemalloc.clear_traces()
        start_perf = time.perf_counter()
        current_start, _ = tracemalloc.get_traced_memory()
        probe: dict[str, Any] = {}
        try:
            yield probe
        finally:
            elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
            current_end, peak_end = tracemalloc.get_traced_memory()
            if owns_tracing:
                tracemalloc.stop()

            delta_kb = max(0.0, (current_end - current_start) / 1024.0)
            peak_kb = peak_end / 1024.0
            latency_limit = self._latency_limit()
            memory_limit = self._memory_limit()
            over_latency = latency_limit is not None and elapsed_ms > latency_limit
            over_memory = memory_limit is not None and peak_kb > memory_limit

            observation = FrameBuildObservation(
                pond_id=pond_id,
                contract_version=int(contract_version),
                elapsed_ms=elapsed_ms,
                delta_memory_kb=delta_kb,
                peak_memory_kb=peak_kb,
                over_latency_budget=over_latency,
                over_memory_budget=over_memory,
            )
            self._observations.append(observation)
            probe["observation"] = observation

    # ------------------------------------------------------------------ reporting
    def _latency_limit(self) -> float | None:
        if self.policy.baseline_p99_latency_ms is None:
            return None
        return self.policy.baseline_p99_latency_ms * self.policy.budget_multiplier

    def _memory_limit(self) -> float | None:
        if self.policy.baseline_peak_memory_kb is None:
            return None
        return self.policy.baseline_peak_memory_kb * self.policy.budget_multiplier

    def record_observation(self, observation: FrameBuildObservation) -> None:
        """Attach an externally measured observation (used by tests and alternate runtimes)."""
        self._observations.append(observation)

    def reset(self) -> None:
        self._observations.clear()

    def build_report(self) -> FrameBudgetReport:
        """Aggregate P99 latency and peak memory against the 1.2x budget."""
        latency_samples = [obs.elapsed_ms for obs in self._observations]
        memory_samples = [obs.peak_memory_kb for obs in self._observations]
        p99_latency = percentile_nearest_rank(latency_samples, self.policy.p99_quantile)
        peak_memory = max(memory_samples, default=0.0)

        latency_limit = self._latency_limit()
        memory_limit = self._memory_limit()
        latency_breaches = sum(1 for obs in self._observations if obs.over_latency_budget)
        memory_breaches = sum(1 for obs in self._observations if obs.over_memory_budget)

        within_budget = True
        if latency_limit is not None and p99_latency > latency_limit:
            within_budget = False
        if memory_limit is not None and peak_memory > memory_limit:
            within_budget = False

        return FrameBudgetReport(
            observations=list(self._observations),
            sample_count=len(self._observations),
            p99_latency_ms=p99_latency,
            peak_memory_kb=peak_memory,
            latency_limit_ms=latency_limit,
            memory_limit_kb=memory_limit,
            latency_breach_count=latency_breaches,
            memory_breach_count=memory_breaches,
            within_budget=within_budget,
            single_core=self.policy.single_core,
        )
