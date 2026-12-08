"""Typed contracts for point-in-time pond telemetry stream filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GuardPolicy:
    """Point-in-time causality window and deduplication parameters."""

    lookback_window_sec: int = 3600
    late_tolerance_sec: int = 300
    require_timezone: bool = False


@dataclass(frozen=True)
class TelemetrySample:
    """Normalized pond telemetry sample with UTC epoch timestamp."""

    event_id: str
    pond_id: str
    event_ts: str
    event_epoch_sec: float
    payload: dict[str, Any]
    is_late_arrival: bool = False


@dataclass(frozen=True)
class LeakageRejection:
    """Audit record for a blocked future or out-of-window telemetry event."""

    event_id: str
    pond_id: str
    event_ts: str
    event_epoch_sec: float
    decision_epoch_sec: float
    reason_code: str


@dataclass(frozen=True)
class ConflictSample:
    """Audit record when duplicate (pond_id, event_epoch_sec) keys disagree."""

    pond_id: str
    event_epoch_sec: float
    kept_event_id: str
    dropped_event_id: str
    resolution_rule: str


@dataclass
class StreamGuardResult:
    """Output of point-in-time telemetry stream enforcement."""

    pond_id: str
    decision_ts: str
    decision_epoch_sec: float
    window_start_epoch_sec: float
    accepted: list[TelemetrySample] = field(default_factory=list)
    rejected: list[LeakageRejection] = field(default_factory=list)
    conflicts: list[ConflictSample] = field(default_factory=list)
    blocked_future_count: int = 0
    blocked_stale_count: int = 0
    late_arrival_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize stream guard output into plain dictionary."""
        return {
            "pond_id": self.pond_id,
            "decision_ts": self.decision_ts,
            "decision_epoch_sec": self.decision_epoch_sec,
            "window_start_epoch_sec": self.window_start_epoch_sec,
            "accepted_count": len(self.accepted),
            "rejected_count": len(self.rejected),
            "blocked_future_count": self.blocked_future_count,
            "blocked_stale_count": self.blocked_stale_count,
            "late_arrival_count": self.late_arrival_count,
            "conflicts_count": len(self.conflicts),
            "accepted_ids": [s.event_id for s in self.accepted],
            "rejected": [
                {
                    "event_id": r.event_id,
                    "event_ts": r.event_ts,
                    "reason_code": r.reason_code,
                }
                for r in self.rejected
            ],
        }
