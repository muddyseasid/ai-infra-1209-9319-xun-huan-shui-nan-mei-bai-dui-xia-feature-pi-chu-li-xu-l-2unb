"""Point-in-time feature stream guard service blocking post-feeding leakage."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .contracts import (
    ConflictSample,
    GuardPolicy,
    LeakageRejection,
    StreamGuardResult,
    TelemetrySample,
)


def parse_utc_epoch(ts_value: str, require_timezone: bool = False) -> float:
    """Parse ISO-8601 timestamp (Z, +08:00, etc.) to UTC POSIX seconds."""
    if not isinstance(ts_value, str) or not ts_value.strip():
        raise ValueError("Timestamp string must be non-empty")
    normalized = ts_value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        if require_timezone:
            raise ValueError(f"Timestamp missing explicit timezone offset: {ts_value}")
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp()


class PondStreamGuardService:
    """Enforces strict causality [decision_ts - lookback, decision_ts) on pond streams."""

    def __init__(self, policy: GuardPolicy | None = None) -> None:
        self.policy = policy or GuardPolicy()

    def filter_stream(
        self,
        pond_id: str,
        decision_ts: str,
        events: list[dict[str, Any]],
        lookback_window_sec: int | None = None,
    ) -> StreamGuardResult:
        """Filter raw pond events to half-open historical lookback window before decision_ts."""
        if not pond_id:
            raise ValueError("pond_id must be non-empty")
        window_sec = (
            self.policy.lookback_window_sec
            if lookback_window_sec is None
            else int(lookback_window_sec)
        )
        if window_sec <= 0:
            raise ValueError("lookback_window_sec must be positive")

        decision_epoch = parse_utc_epoch(
            decision_ts, require_timezone=self.policy.require_timezone
        )
        window_start = decision_epoch - float(window_sec)

        result = StreamGuardResult(
            pond_id=pond_id,
            decision_ts=decision_ts,
            decision_epoch_sec=decision_epoch,
            window_start_epoch_sec=window_start,
        )

        dedup_by_key: dict[tuple[str, float], TelemetrySample] = {}
        high_watermark: float | None = None
        late_count = 0

        for idx, raw in enumerate(events):
            ev_pond = str(raw.get("pond_id") or pond_id)
            if ev_pond != pond_id:
                continue
            ev_id = str(raw.get("event_id") or f"evt-{idx}")
            ev_ts = str(raw.get("event_ts") or "")
            try:
                ev_epoch = parse_utc_epoch(
                    ev_ts, require_timezone=self.policy.require_timezone
                )
            except ValueError:
                result.rejected.append(
                    LeakageRejection(
                        event_id=ev_id,
                        pond_id=ev_pond,
                        event_ts=ev_ts,
                        event_epoch_sec=-1.0,
                        decision_epoch_sec=decision_epoch,
                        reason_code="INVALID_TIMESTAMP",
                    )
                )
                continue

            if ev_epoch >= decision_epoch:
                result.blocked_future_count += 1
                result.rejected.append(
                    LeakageRejection(
                        event_id=ev_id,
                        pond_id=ev_pond,
                        event_ts=ev_ts,
                        event_epoch_sec=ev_epoch,
                        decision_epoch_sec=decision_epoch,
                        reason_code="FUTURE_EVENT_LEAKAGE",
                    )
                )
                continue

            if ev_epoch < window_start:
                result.blocked_stale_count += 1
                result.rejected.append(
                    LeakageRejection(
                        event_id=ev_id,
                        pond_id=ev_pond,
                        event_ts=ev_ts,
                        event_epoch_sec=ev_epoch,
                        decision_epoch_sec=decision_epoch,
                        reason_code="STALE_OUTSIDE_WINDOW",
                    )
                )
                continue

            is_late = False
            if high_watermark is not None and ev_epoch < high_watermark:
                if (high_watermark - ev_epoch) <= self.policy.late_tolerance_sec:
                    is_late = True
                    late_count += 1
                else:
                    result.blocked_stale_count += 1
                    result.rejected.append(
                        LeakageRejection(
                            event_id=ev_id,
                            pond_id=ev_pond,
                            event_ts=ev_ts,
                            event_epoch_sec=ev_epoch,
                            decision_epoch_sec=decision_epoch,
                            reason_code="LATE_BEYOND_TOLERANCE",
                        )
                    )
                    continue
            if high_watermark is None or ev_epoch > high_watermark:
                high_watermark = ev_epoch

            sample = TelemetrySample(
                event_id=ev_id,
                pond_id=ev_pond,
                event_ts=ev_ts,
                event_epoch_sec=ev_epoch,
                payload=dict(raw),
                is_late_arrival=is_late,
            )
            key = (ev_pond, ev_epoch)
            if key in dedup_by_key:
                existing = dedup_by_key[key]
                if existing.event_id <= sample.event_id:
                    kept, dropped = sample, existing
                else:
                    kept, dropped = existing, sample
                dedup_by_key[key] = kept
                result.conflicts.append(
                    ConflictSample(
                        pond_id=ev_pond,
                        event_epoch_sec=ev_epoch,
                        kept_event_id=kept.event_id,
                        dropped_event_id=dropped.event_id,
                        resolution_rule="LEXICOGRAPHIC_EVENT_ID_PRIORITY",
                    )
                )
            else:
                dedup_by_key[key] = sample

        ordered = sorted(
            dedup_by_key.values(),
            key=lambda item: (item.event_epoch_sec, item.event_id),
        )
        result.accepted = ordered
        result.late_arrival_count = late_count
        return result

    def verify_temporal_isolation(
        self,
        pond_id: str,
        decision_ts: str,
        baseline_events: list[dict[str, Any]],
        mutated_future_events: list[dict[str, Any]],
    ) -> bool:
        """Verify that mutating events >= decision_ts does not alter historical accepted payloads."""
        res_a = self.filter_stream(pond_id, decision_ts, baseline_events)
        res_b = self.filter_stream(pond_id, decision_ts, mutated_future_events)
        sigs_a = [(s.event_id, s.event_epoch_sec, s.payload) for s in res_a.accepted]
        sigs_b = [(s.event_id, s.event_epoch_sec, s.payload) for s in res_b.accepted]
        return sigs_a == sigs_b
