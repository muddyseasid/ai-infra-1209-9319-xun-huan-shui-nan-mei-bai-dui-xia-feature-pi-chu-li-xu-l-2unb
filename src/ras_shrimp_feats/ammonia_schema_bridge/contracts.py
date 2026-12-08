"""Contracts and error types for multi-version water-quality schema bridging."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class DerivedDagError(ValueError):
    """Base error for invalid derived-feature dependency graphs."""


class CycleDetectedError(DerivedDagError):
    """Raised when a derived-feature specification contains a dependency cycle."""

    def __init__(self, cycle_path: list[str]) -> None:
        self.cycle_path = list(cycle_path)
        joined = " -> ".join(self.cycle_path)
        super().__init__(f"DERIVED_FEATURE_CYCLE_DETECTED: {joined}")


@dataclass(frozen=True)
class BridgeConfig:
    """Configuration binding water-chemistry constants and active config_hash."""

    config_hash: str = "seed-v1"
    target_schema: str = "v3"
    emerson_const_a: float = 0.09018
    emerson_const_b: float = 2729.92
    salinity_tan_coeff: float = 0.0028


@dataclass
class BridgeTransformResult:
    """Normalized v3 water-quality feature record produced by schema bridge."""

    event_id: str
    source_schema: str
    target_schema: str
    config_hash: str
    do_mg_l: float | None
    tan_mg_l: float
    nh3_unionized_mg_l: float
    oxygen_demand_idx: float
    safe_feed_capacity: float
    evaluation_order: list[str] = field(default_factory=list)
    cache_hit: bool = False
    provenance_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert bridge result to JSON-serializable dictionary."""
        return {
            "event_id": self.event_id,
            "source_schema": self.source_schema,
            "target_schema": self.target_schema,
            "config_hash": self.config_hash,
            "do_mg_l": self.do_mg_l,
            "tan_mg_l": round(self.tan_mg_l, 6),
            "nh3_unionized_mg_l": round(self.nh3_unionized_mg_l, 6),
            "oxygen_demand_idx": round(self.oxygen_demand_idx, 6),
            "safe_feed_capacity": round(self.safe_feed_capacity, 6),
            "evaluation_order": list(self.evaluation_order),
            "cache_hit": self.cache_hit,
            "provenance_notes": list(self.provenance_notes),
        }
