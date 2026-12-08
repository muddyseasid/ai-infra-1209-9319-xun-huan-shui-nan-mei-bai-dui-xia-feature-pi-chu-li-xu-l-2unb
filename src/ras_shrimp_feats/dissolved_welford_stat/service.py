"""Numerically stable Welford one-pass rolling mean/variance for DO and salinity."""

from __future__ import annotations

import math
from decimal import Decimal, getcontext
from typing import Any

from .contracts import (
    ChannelSummary,
    WelfordAccumulator,
    WelfordConfig,
    WelfordReport,
)


def decimal_variance_oracle(values: list[float]) -> tuple[float, float]:
    """High-precision Decimal reference (mean, population_variance) for parity audits."""
    if not values:
        return 0.0, 0.0
    getcontext().prec = 50
    dec_vals = [Decimal(str(v)) for v in values]
    n = Decimal(len(dec_vals))
    mean_d = sum(dec_vals) / n
    var_d = sum((x - mean_d) ** 2 for x in dec_vals) / n
    return float(mean_d), float(var_d)


def merge_welford_states(
    left: WelfordAccumulator, right: WelfordAccumulator
) -> WelfordAccumulator:
    """Combine two disjoint Welford accumulators using Chan's parallel formula."""
    if left.count == 0:
        return WelfordAccumulator(
            count=right.count,
            mean=right.mean,
            m2=right.m2,
            min_val=right.min_val,
            max_val=right.max_val,
        )
    if right.count == 0:
        return WelfordAccumulator(
            count=left.count,
            mean=left.mean,
            m2=left.m2,
            min_val=left.min_val,
            max_val=left.max_val,
        )
    total = left.count + right.count
    delta = right.mean - left.mean
    mean = left.mean + delta * (right.count / total)
    m2 = left.m2 + right.m2 + (delta * delta) * (left.count * right.count / total)
    min_val = min(
        v for v in (left.min_val, right.min_val) if v is not None
    )
    max_val = max(
        v for v in (left.max_val, right.max_val) if v is not None
    )
    return WelfordAccumulator(
        count=total,
        mean=mean,
        m2=max(0.0, m2),
        min_val=min_val,
        max_val=max_val,
    )


class DissolvedWelfordStatService:
    """One-pass Welford variance engine immune to offset cancellation and zero-variance div0."""

    def __init__(self, config: WelfordConfig | None = None) -> None:
        self.config = config or WelfordConfig()

    def update(self, state: WelfordAccumulator, value: float) -> None:
        """Update Welford accumulator with a single finite observation."""
        if not math.isfinite(value):
            raise ValueError(f"Non-finite observation rejected: {value}")
        state.count += 1
        delta = value - state.mean
        state.mean += delta / state.count
        delta2 = value - state.mean
        state.m2 = max(0.0, state.m2 + delta * delta2)
        state.min_val = value if state.min_val is None else min(state.min_val, value)
        state.max_val = value if state.max_val is None else max(state.max_val, value)

    def summarize_series(self, channel: str, values: list[float]) -> ChannelSummary:
        """Compute Welford mean, non-negative variance, protected std, and safe z-score."""
        if not values:
            return ChannelSummary(
                channel=channel,
                count=0,
                mean=0.0,
                variance=0.0,
                std_safe=math.sqrt(self.config.variance_eps),
                latest_value=None,
                latest_zscore=0.0,
                is_constant_series=True,
                status_code="EMPTY_CHANNEL",
                drift_alert=False,
            )

        state = WelfordAccumulator()
        for val in values:
            self.update(state, float(val))

        variance = max(0.0, state.m2 / state.count)
        std_safe = math.sqrt(variance + self.config.variance_eps)
        latest = float(values[-1])

        is_constant = variance <= (self.config.variance_eps * 0.01)
        if state.count < self.config.min_samples_for_zscore:
            zscore = 0.0
            status = "INSUFFICIENT_SAMPLES"
        elif is_constant:
            zscore = 0.0
            status = "ZERO_VARIANCE_PROTECTED"
        else:
            zscore = (latest - state.mean) / std_safe
            status = "OK"

        drift = abs(zscore) >= self.config.drift_z_alert
        return ChannelSummary(
            channel=channel,
            count=state.count,
            mean=state.mean,
            variance=variance,
            std_safe=std_safe,
            latest_value=latest,
            latest_zscore=zscore,
            is_constant_series=is_constant,
            status_code=status,
            drift_alert=drift,
        )

    def normalize_series(self, values: list[float]) -> list[float]:
        """Standardize values using Welford mean and eps-protected denominator."""
        if not values:
            return []
        summary = self.summarize_series("norm", values)
        return [(float(v) - summary.mean) / summary.std_safe for v in values]

    def evaluate_pond_channels(
        self,
        pond_id: str,
        records: list[dict[str, Any]],
        channels: tuple[str, ...] = ("do_mg_l", "salinity_ppt", "nh3_unionized_mg_l", "temp_c"),
    ) -> WelfordReport:
        """Compute Welford summaries across selected water-quality channels."""
        report = WelfordReport(pond_id=pond_id)
        for ch in channels:
            series = [
                float(rec[ch])
                for rec in records
                if rec.get(ch) is not None and math.isfinite(float(rec[ch]))
            ]
            report.channels[ch] = self.summarize_series(ch, series)
        return report
