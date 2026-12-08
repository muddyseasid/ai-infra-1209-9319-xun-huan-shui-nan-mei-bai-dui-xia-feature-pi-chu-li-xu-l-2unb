"""Contracts for numerically stable Welford water-quality statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class WelfordConfig:
    """Configuration for Welford variance stabilization and drift alerting."""

    variance_eps: float = 1e-8
    min_samples_for_zscore: int = 2
    drift_z_alert: float = 3.0


@dataclass
class WelfordAccumulator:
    """Mutable one-pass Welford state (count, mean, m2)."""

    count: int = 0
    mean: float = 0.0
    m2: float = 0.0
    min_val: float | None = None
    max_val: float | None = None


@dataclass(frozen=True)
class ChannelSummary:
    """Immutable statistical summary for a single water-quality telemetry channel."""

    channel: str
    count: int
    mean: float
    variance: float
    std_safe: float
    latest_value: float | None
    latest_zscore: float
    is_constant_series: bool
    status_code: str
    drift_alert: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize channel summary into plain dictionary."""
        return {
            "channel": self.channel,
            "count": self.count,
            "mean": round(self.mean, 8),
            "variance": round(self.variance, 10),
            "std_safe": round(self.std_safe, 8),
            "latest_value": None if self.latest_value is None else round(self.latest_value, 6),
            "latest_zscore": round(self.latest_zscore, 6),
            "is_constant_series": self.is_constant_series,
            "status_code": self.status_code,
            "drift_alert": self.drift_alert,
        }


@dataclass
class WelfordReport:
    """Aggregated channel summaries across a pond telemetry batch."""

    pond_id: str
    channels: dict[str, ChannelSummary] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize full report."""
        return {
            "pond_id": self.pond_id,
            "channels": {k: v.to_dict() for k, v in self.channels.items()},
        }
