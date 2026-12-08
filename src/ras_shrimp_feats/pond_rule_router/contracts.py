"""Typed contracts for per-pond rule rollout routing, mixed-generation detection, and frame pinning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# Instrument generations recognised inside one pond's telemetry stream.
SCHEMA_V1 = "v1"
SCHEMA_V2 = "v2"
SCHEMA_V3 = "v3"
SUPPORTED_SCHEMAS: tuple[str, ...] = (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3)

# Fallback routing reason codes.
REASON_ACTIVE_DEFAULT = "ACTIVE_CONTRACT_DEFAULT"
REASON_POND_ROLLOUT = "POND_ROLLOUT_PLAN"
REASON_FRAME_OVERRIDE = "FRAME_VERSION_OVERRIDE"
REASON_ROLLBACK_PIN = "ROLLBACK_TARGET_PIN"
REASON_UNKNOWN_POND = "UNKNOWN_POND_FALLBACK_ACTIVE"


class RolloutPlanError(ValueError):
    """Raised when a per-pond rollout plan references an unusable rule revision."""


@dataclass(frozen=True)
class PondRolloutEntry:
    """Rollout directive deciding when a single pond switches rule revision."""

    pond_id: str
    contract_version: int
    reason: str
    effective_after_ts: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pond_id": self.pond_id,
            "contract_version": self.contract_version,
            "reason": self.reason,
            "effective_after_ts": self.effective_after_ts,
        }


@dataclass(frozen=True)
class GenerationDetection:
    """Generation classification for a single telemetry event."""

    event_id: str
    detected_schema: str
    confidence: str
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "detected_schema": self.detected_schema,
            "confidence": self.confidence,
            "signals": list(self.signals),
        }


@dataclass
class MixedGenerationReport:
    """Aggregate view of how the generations inside one feature frame are mixed."""

    frame_default_schema: str
    detections: list[GenerationDetection] = field(default_factory=list)
    schema_counts: dict[str, int] = field(default_factory=dict)
    is_mixed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_default_schema": self.frame_default_schema,
            "is_mixed": self.is_mixed,
            "schema_counts": dict(self.schema_counts),
            "detections": [d.to_dict() for d in self.detections],
        }


@dataclass(frozen=True)
class FrameRuleResolution:
    """The single immutable rule revision selected for one feature frame."""

    pond_id: str
    decision_ts: str
    contract_version: int
    config_hash: str
    schema_version: str
    selection_reason: str
    rollout_source: str
    pinned: bool
    target_contract_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pond_id": self.pond_id,
            "decision_ts": self.decision_ts,
            "contract_version": self.contract_version,
            "config_hash": self.config_hash,
            "schema_version": self.schema_version,
            "selection_reason": self.selection_reason,
            "rollout_source": self.rollout_source,
            "pinned": self.pinned,
            "target_contract_version": self.target_contract_version,
        }
