"""Welford one-pass rolling mean/variance statistics preventing cancellation and div0."""

from .contracts import (
    ChannelSummary,
    WelfordAccumulator,
    WelfordConfig,
    WelfordReport,
)
from .service import (
    DissolvedWelfordStatService,
    decimal_variance_oracle,
    merge_welford_states,
)

__all__ = [
    "ChannelSummary",
    "DissolvedWelfordStatService",
    "WelfordAccumulator",
    "WelfordConfig",
    "WelfordReport",
    "decimal_variance_oracle",
    "merge_welford_states",
]
