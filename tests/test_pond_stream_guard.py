"""Unit tests for pond_stream_guard point-in-time causality enforcement."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.pond_stream_guard import (
    GuardPolicy,
    PondStreamGuardService,
    parse_utc_epoch,
)


class TestPondStreamGuard(unittest.TestCase):
    """Tests for point-in-time stream filtering, timezone normalization, and deduplication."""

    def setUp(self) -> None:
        self.guard = PondStreamGuardService(
            GuardPolicy(lookback_window_sec=3600, late_tolerance_sec=300)
        )
        self.decision_ts = "2026-11-18T08:30:00+08:00"

    def test_blocks_future_post_feeding_ammonia_spike_and_boundary(self) -> None:
        events = [
            {"event_id": "e1", "pond_id": "P1", "event_ts": "2026-11-18T08:10:00+08:00", "tan_raw_mg_l": 0.6},
            {"event_id": "e2_boundary", "pond_id": "P1", "event_ts": "2026-11-18T08:30:00+08:00", "tan_raw_mg_l": 1.9},
            {"event_id": "e3_future", "pond_id": "P1", "event_ts": "2026-11-18T08:45:00+08:00", "tan_raw_mg_l": 2.8},
        ]
        res = self.guard.filter_stream("P1", self.decision_ts, events)
        self.assertEqual([s.event_id for s in res.accepted], ["e1"])
        self.assertEqual(res.blocked_future_count, 2)
        self.assertTrue(all(r.reason_code == "FUTURE_EVENT_LEAKAGE" for r in res.rejected))

    def test_temporal_isolation_mutating_future_events_does_not_change_history(self) -> None:
        base = [
            {"event_id": "e1", "pond_id": "P1", "event_ts": "2026-11-18T08:12:00+08:00", "do_probe_mg_l": 6.1},
            {"event_id": "e2_future", "pond_id": "P1", "event_ts": "2026-11-18T09:00:00+08:00", "do_probe_mg_l": 3.2},
        ]
        mutated = [
            {"event_id": "e1", "pond_id": "P1", "event_ts": "2026-11-18T08:12:00+08:00", "do_probe_mg_l": 6.1},
            {"event_id": "e2_future", "pond_id": "P1", "event_ts": "2026-11-18T09:00:00+08:00", "do_probe_mg_l": 1.1},
            {"event_id": "e3_future", "pond_id": "P1", "event_ts": "2026-11-18T09:15:00+08:00", "tan_raw_mg_l": 4.0},
        ]
        self.assertTrue(self.guard.verify_temporal_isolation("P1", self.decision_ts, base, mutated))

    def test_utc_z_and_plus08_equivalents_normalize_identically(self) -> None:
        t_z = parse_utc_epoch("2026-11-18T00:15:00Z")
        t_cn = parse_utc_epoch("2026-11-18T08:15:00+08:00")
        self.assertEqual(t_z, t_cn)

    def test_out_of_order_late_arrival_within_tolerance_is_retained_and_sorted(self) -> None:
        events = [
            {"event_id": "e_newer", "pond_id": "P1", "event_ts": "2026-11-18T08:25:00+08:00", "do_probe_mg_l": 5.9},
            {"event_id": "e_late", "pond_id": "P1", "event_ts": "2026-11-18T08:21:00+08:00", "do_probe_mg_l": 6.0},
        ]
        res = self.guard.filter_stream("P1", self.decision_ts, events)
        self.assertEqual([s.event_id for s in res.accepted], ["e_late", "e_newer"])
        self.assertEqual(res.late_arrival_count, 1)
        self.assertTrue(res.accepted[0].is_late_arrival)

    def test_stale_events_older_than_half_open_lookback_start_are_rejected(self) -> None:
        events = [
            {"event_id": "e_exact_start", "pond_id": "P1", "event_ts": "2026-11-18T07:30:00+08:00"},
            {"event_id": "e_too_old", "pond_id": "P1", "event_ts": "2026-11-18T07:29:59+08:00"},
        ]
        res = self.guard.filter_stream("P1", self.decision_ts, events)
        self.assertEqual([s.event_id for s in res.accepted], ["e_exact_start"])
        self.assertEqual(res.blocked_stale_count, 1)

    def test_duplicate_timestamp_conflict_is_recorded_deterministically(self) -> None:
        events = [
            {"event_id": "evt-a", "pond_id": "P1", "event_ts": "2026-11-18T08:15:00+08:00", "do_probe_mg_l": 5.8},
            {"event_id": "evt-b", "pond_id": "P1", "event_ts": "2026-11-18T00:15:00Z", "do_probe_mg_l": 6.1},
        ]
        res = self.guard.filter_stream("P1", self.decision_ts, events)
        self.assertEqual(len(res.accepted), 1)
        self.assertEqual(res.accepted[0].event_id, "evt-b")
        self.assertEqual(len(res.conflicts), 1)
        self.assertEqual(res.conflicts[0].dropped_event_id, "evt-a")


if __name__ == "__main__":
    unittest.main()
