"""Typed contracts for 3-tier DO probe outage multiplexing and OOD hypoxia detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PondAgeBaselinePoint:
    """Historical dissolved oxygen curve anchor point indexed by stocking day."""

    doc_day: int
    base_do_mg_l: float
    biomass_factor: float
    temp_coeff: float


@dataclass(frozen=True)
class OutageMuxPolicy:
    """Policy parameters and config_hash for DO probe fallback and OOD gating."""

    config_hash: str = "seed-v1"
    probe_stale_sec: int = 180
    sump_stale_sec: int = 300
    sump_return_offset_mg_l: float = 0.45
    hypoxia_warn_mg_l: float = 4.8
    hypoxia_critical_mg_l: float = 3.5
    nh3_critical_mg_l: float = 0.1
    ood_do_min_mg_l: float = 0.0
    ood_do_max_mg_l: float = 22.0
    ood_salinity_min_ppt: float = 0.5
    ood_salinity_max_ppt: float = 45.0
    ood_temp_min_c: float = 10.0
    ood_temp_max_c: float = 40.0
    ood_energy_threshold: float = -1.35
    calibration_temperature: float = 1.45


@dataclass
class ProbeResolutionResult:
    """Resolved dissolved oxygen value, active fallback tier, and hypoxia/OOD state."""

    event_id: str
    config_hash: str
    resolved_do_mg_l: float
    selected_tier: str
    fallback_reasons: list[str] = field(default_factory=list)
    is_ood: bool = False
    ood_reasons: list[str] = field(default_factory=list)
    free_energy: float = 0.0
    calibrated_probs: list[float] = field(default_factory=list)
    uncalibrated_probs: list[float] = field(default_factory=list)
    hypoxia_confidence: float = 0.0
    hypoxia_decision: str = "NORMAL"
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize probe mux decision to plain dictionary."""
        return {
            "event_id": self.event_id,
            "config_hash": self.config_hash,
            "resolved_do_mg_l": round(self.resolved_do_mg_l, 4),
            "selected_tier": self.selected_tier,
            "fallback_reasons": list(self.fallback_reasons),
            "is_ood": self.is_ood,
            "ood_reasons": list(self.ood_reasons),
            "free_energy": round(self.free_energy, 6),
            "calibrated_probs": [round(p, 6) for p in self.calibrated_probs],
            "uncalibrated_probs": [round(p, 6) for p in self.uncalibrated_probs],
            "hypoxia_confidence": round(self.hypoxia_confidence, 6),
            "hypoxia_decision": self.hypoxia_decision,
            "cache_hit": self.cache_hit,
        }
