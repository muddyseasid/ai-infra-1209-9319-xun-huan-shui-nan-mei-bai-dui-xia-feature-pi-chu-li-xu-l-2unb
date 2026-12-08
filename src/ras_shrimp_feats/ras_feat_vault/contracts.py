"""Typed contracts for versioned RAS feature contract vault and broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ContractSnapshot:
    """Active feature contract revision snapshot."""

    contract_id: str
    version: int
    schema_version: str
    config_hash: str
    calibration_temperature: float
    ood_energy_threshold: float
    sump_return_offset_mg_l: float
    nh3_critical_mg_l: float
    hypoxia_warn_mg_l: float
    lookback_window_sec: int
    updated_by: str
    updated_at: str
    storage_mode: str
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert snapshot to plain dictionary."""
        return {
            "contract_id": self.contract_id,
            "version": self.version,
            "schema_version": self.schema_version,
            "config_hash": self.config_hash,
            "calibration_temperature": self.calibration_temperature,
            "ood_energy_threshold": self.ood_energy_threshold,
            "sump_return_offset_mg_l": self.sump_return_offset_mg_l,
            "nh3_critical_mg_l": self.nh3_critical_mg_l,
            "hypoxia_warn_mg_l": self.hypoxia_warn_mg_l,
            "lookback_window_sec": self.lookback_window_sec,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "storage_mode": self.storage_mode,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class InvalidationBroadcast:
    """Broadcast payload delivered to downstream modules upon contract change."""

    contract_id: str
    version: int
    previous_hash: str
    new_config_hash: str
    reason: str
    notified_modules: list[str] = field(default_factory=list)
    evicted_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize invalidation broadcast."""
        return {
            "contract_id": self.contract_id,
            "version": self.version,
            "previous_hash": self.previous_hash,
            "new_config_hash": self.new_config_hash,
            "reason": self.reason,
            "notified_modules": list(self.notified_modules),
            "evicted_counts": dict(self.evicted_counts),
        }


@dataclass
class PublishOutcome:
    """Combined result of contract publish/rollback and downstream cache invalidation."""

    snapshot: ContractSnapshot
    broadcast: InvalidationBroadcast

    def to_dict(self) -> dict[str, Any]:
        """Serialize publish outcome."""
        return {
            "snapshot": self.snapshot.to_dict(),
            "broadcast": self.broadcast.to_dict(),
        }
