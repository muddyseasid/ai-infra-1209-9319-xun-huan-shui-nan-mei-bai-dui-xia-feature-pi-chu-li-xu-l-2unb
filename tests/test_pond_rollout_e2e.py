"""End-to-end tests for mixed-generation parity, frame pinning, rollback, and rollout routing."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from ras_shrimp_feats.pipeline import RasFeaturePipeline
from ras_shrimp_feats.ras_db import StaleVersionError


def _v2_event(event_id: str, event_ts: str) -> dict:
    return {
        "event_id": event_id,
        "pond_id": "POND-RAS-01",
        "event_ts": event_ts,
        "do_probe_mg_l": 6.05,
        "biofilter_sump_do_mg_l": 6.5,
        "tan_raw_mg_l": 0.65,
        "ph": 7.84,
        "temp_c": 28.5,
        "salinity_ppt": 18.3,
        "orp_mv": 310.0,
        "probe_online": True,
        "sump_online": True,
        "schema_version": "v2",
    }


def _v1_event(event_id: str, event_ts: str) -> dict:
    # First-generation ammonia meter: percent DO saturation, no direct mg/L probe.
    return {
        "event_id": event_id,
        "pond_id": "POND-RAS-01",
        "event_ts": event_ts,
        "do_pct_sat": 86.0,
        "tan_raw_mg_l": 0.65,
        "ph": 7.84,
        "temp_c": 28.5,
        "salinity_ppt": 18.3,
        "schema_version": "v1",
    }


class TestMixedGenerationParity(unittest.TestCase):
    """Mixed two-generation reports must match equivalent single-generation reports."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.pipe = RasFeaturePipeline(db_path=Path(self._tmp.name) / "parity.sqlite")
        self.ts = "2026-11-18T08:30:00+08:00"
        self.hist_ts = "2026-11-18T08:15:00+08:00"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _payload(self, events: list[dict], source_schema: str) -> dict:
        return {
            "pond_id": "POND-RAS-01",
            "decision_ts": self.ts,
            "doc_days": 46,
            "biomass_kg_m3": 4.8,
            "source_schema": source_schema,
            "target_schema": "v3",
            "events": events,
        }

    def test_mixed_v1_v2_frame_bridges_each_event_with_its_own_generation(self) -> None:
        mixed = self._payload(
            [_v1_event("old-evt", self.hist_ts), _v2_event("new-evt", "2026-11-18T08:25:00+08:00")],
            source_schema="v2",
        )
        result = self.pipe.build_feeding_frame(mixed)
        report = result["mixed_generation_report"]
        self.assertTrue(report["is_mixed"])
        self.assertEqual(report["schema_counts"], {"v1": 1, "v2": 1})
        self.assertEqual(result["event_schema_usage"], {"v1": 1, "v2": 1})
        by_id = {rec["event_id"]: rec for rec in result["bridged_records"]}
        self.assertEqual(by_id["old-evt"]["detected_source_schema"], "v1")
        self.assertEqual(by_id["new-evt"]["detected_source_schema"], "v2")

    def test_mixed_frame_matches_equivalent_single_generation_frames(self) -> None:
        # Each event is compared against the SAME event in a same-generation frame,
        # so bridge inputs (timestamp, sensor age, fields) are byte-for-byte identical.
        v1_ts = "2026-11-18T08:15:00+08:00"
        v2_ts = "2026-11-18T08:25:00+08:00"
        v1_only = self._payload([_v1_event("e1", v1_ts)], source_schema="v1")
        v2_only = self._payload([_v2_event("e2", v2_ts)], source_schema="v2")
        mixed = self._payload(
            [_v1_event("e1", v1_ts), _v2_event("e2", v2_ts)],
            source_schema="v2",
        )

        res_v1 = self.pipe.build_feeding_frame(v1_only)
        res_v2 = self.pipe.build_feeding_frame(v2_only)
        res_mixed = self.pipe.build_feeding_frame(mixed)

        rec_v1 = res_v1["bridged_records"][0]
        rec_v2 = res_v2["bridged_records"][0]
        mixed_by_id = {rec["event_id"]: rec for rec in res_mixed["bridged_records"]}

        # The v1 event inside the mixed frame equals the standalone v1 frame event.
        for key in ("tan_mg_l", "nh3_unionized_mg_l", "do_mg_l", "oxygen_demand_idx"):
            self.assertAlmostEqual(
                mixed_by_id["e1"][key], rec_v1[key], places=6,
                msg=f"v1 event in mixed frame diverges on {key}",
            )
        # The v2 event inside the mixed frame equals the standalone v2 frame event.
        for key in ("tan_mg_l", "nh3_unionized_mg_l", "do_mg_l", "oxygen_demand_idx"):
            self.assertAlmostEqual(
                mixed_by_id["e2"][key], rec_v2[key], places=6,
                msg=f"v2 event in mixed frame diverges on {key}",
            )

        # Feeding recommendation for the identical v2 sample is unchanged by mixing.
        self.assertEqual(
            res_mixed["feeding_frames"][0]["recommended_tier"],
            res_v2["feeding_frames"][0]["recommended_tier"],
        )

    def test_same_generation_ammonia_is_stable_across_mixed_and_pure_frames(self) -> None:
        v1_ts = "2026-11-18T08:15:00+08:00"
        v2_ts = "2026-11-18T08:25:00+08:00"
        pure_v1 = self.pipe.build_feeding_frame(
            self._payload([_v1_event("e1", v1_ts)], source_schema="v1")
        )["bridged_records"][0]
        pure_v2 = self.pipe.build_feeding_frame(
            self._payload([_v2_event("e2", v2_ts)], source_schema="v2")
        )["bridged_records"][0]
        mixed = self.pipe.build_feeding_frame(
            self._payload(
                [_v1_event("e1", v1_ts), _v2_event("e2", v2_ts)], source_schema="v2"
            )
        )
        mixed_by_id = {rec["event_id"]: rec for rec in mixed["bridged_records"]}
        # NH3/TAN for a given physical sample must be identical whether it arrives
        # in a mixed-generation frame or an equivalent single-generation frame.
        self.assertAlmostEqual(
            mixed_by_id["e1"]["nh3_unionized_mg_l"],
            pure_v1["nh3_unionized_mg_l"],
            places=9,
        )
        self.assertAlmostEqual(
            mixed_by_id["e2"]["nh3_unionized_mg_l"],
            pure_v2["nh3_unionized_mg_l"],
            places=9,
        )
        # Generations legitimately differ: v2+ applies the salinity TAN correction
        # that the v1 unadjusted contract does not.
        self.assertNotAlmostEqual(pure_v1["tan_mg_l"], pure_v2["tan_mg_l"], places=4)


class TestFramePinningAndRollout(unittest.TestCase):
    """One feature frame uses one rule revision even when publish/rollback races it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.pipe = RasFeaturePipeline(db_path=Path(self._tmp.name) / "pin.sqlite")
        self.payload = {
            "pond_id": "POND-RAS-01",
            "decision_ts": "2026-11-18T08:30:00+08:00",
            "doc_days": 46,
            "biomass_kg_m3": 4.8,
            "source_schema": "v2",
            "events": [_v2_event("e1", "2026-11-18T08:15:00+08:00")],
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_publish_midstream_does_not_change_pinned_frame_revision(self) -> None:
        initial = self.pipe.get_active_contract()
        before = self.pipe.build_feeding_frame(self.payload)
        self.assertEqual(before["contract"]["version"], initial.version)

        pub = self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.2, "calibration_temperature": 1.8},
            expected_version=initial.version,
            reason="version_switch_peak",
        )
        new_version = pub["snapshot"]["version"]
        self.assertGreater(new_version, initial.version)

        after = self.pipe.build_feeding_frame(self.payload)
        # POND-RAS-01 is held on v1 by the seed rollout plan: frame stays on v1
        # even though the globally active contract advanced.
        self.assertEqual(after["frame_rule_resolution"]["contract_version"], 1)
        self.assertEqual(after["contract"]["version"], 1)
        self.assertTrue(after["frame_rule_resolution"]["pinned"])
        self.assertEqual(after["active_contract_version"], new_version)
        # Every bridged/mux record inside the frame carries the pinned config_hash.
        pinned_hash = after["contract"]["config_hash"]
        for rec in after["bridged_records"]:
            self.assertEqual(rec["config_hash"], pinned_hash)
        for decision in after["probe_mux_decisions"]:
            self.assertEqual(decision["config_hash"], pinned_hash)
        # The audit ledger records the pinned revision alongside the reason.
        self.assertEqual(after["audit_entry"]["seq"], after["audit_entry"]["seq"])
        entry = self.pipe.audit.get_entries()[-1]
        self.assertEqual(entry.contract_version, 1)
        self.assertEqual(entry.config_hash, pinned_hash)
        self.assertIn("rule_resolution", entry.payload)

    def test_frame_override_pins_specific_revision_with_reason(self) -> None:
        initial = self.pipe.get_active_contract()
        self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.2},
            expected_version=initial.version,
            reason="v2_release",
        )
        payload = copy.deepcopy(self.payload)
        payload["contract_version"] = initial.version  # explicitly pin old revision
        result = self.pipe.build_feeding_frame(payload)
        resolution = result["frame_rule_resolution"]
        self.assertEqual(resolution["contract_version"], initial.version)
        self.assertEqual(resolution["selection_reason"], "FRAME_VERSION_OVERRIDE")
        self.assertTrue(resolution["pinned"])

    def test_rollback_creates_monotonic_revision_and_frame_records_rollback_reason(self) -> None:
        initial = self.pipe.get_active_contract()
        self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.2},
            expected_version=initial.version,
            reason="v2_release",
        )
        active_v2 = self.pipe.get_active_contract()
        outcome = self.pipe.rollback_contract(
            target_version=initial.version,
            expected_version=active_v2.version,
        )
        rolled_version = outcome["snapshot"]["version"]
        self.assertGreater(rolled_version, active_v2.version)

        # Schedule the pond onto the rollback revision.
        self.pipe.set_pond_rollout_entry(
            pond_id="POND-RAS-01",
            contract_version=rolled_version,
            reason="ROLLBACK_DRILL",
        )
        result = self.pipe.build_feeding_frame(self.payload)
        resolution = result["frame_rule_resolution"]
        self.assertEqual(resolution["contract_version"], rolled_version)
        self.assertEqual(resolution["selection_reason"], "ROLLBACK_TARGET_PIN")
        self.assertEqual(result["contract"]["hypoxia_warn_mg_l"], initial.hypoxia_warn_mg_l)

    def test_stale_expected_version_still_rejected_during_switch_peak(self) -> None:
        initial = self.pipe.get_active_contract()
        self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.2},
            expected_version=initial.version,
            reason="v2_release",
        )
        with self.assertRaises(StaleVersionError):
            self.pipe.publish_contract(
                updates={"hypoxia_warn_mg_l": 5.4},
                expected_version=initial.version,  # stale
                reason="double_publish",
            )

    def test_unknown_revision_in_rollout_plan_raises_rollout_error(self) -> None:
        self.pipe.set_pond_rollout_entry(
            pond_id="POND-RAS-01", contract_version=99, reason="BAD"
        )
        with self.assertRaises(ValueError):
            self.pipe.build_feeding_frame(self.payload)


class TestFrameBuildGuardIntegration(unittest.TestCase):
    """Switch-peak frames are measured against the single-core 1.2x budget."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.pipe = RasFeaturePipeline(db_path=Path(self._tmp.name) / "guard.sqlite")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_each_frame_carries_observation_and_budget_report_stays_within_limit(self) -> None:
        payload = {
            "pond_id": "POND-RAS-01",
            "decision_ts": "2026-11-18T08:30:00+08:00",
            "doc_days": 46,
            "biomass_kg_m3": 4.8,
            "source_schema": "v2",
            "events": [_v2_event("e1", "2026-11-18T08:15:00+08:00")],
        }
        result = self.pipe.build_feeding_frame(payload)
        observation = result["frame_build_observation"]
        self.assertGreaterEqual(observation["elapsed_ms"], 0.0)
        self.assertIn("peak_memory_kb", observation)

        report = self.pipe.frame_budget_report()
        self.assertEqual(report["sample_count"], 1)
        self.assertTrue(report["single_core"])
        self.assertEqual(report["latency_limit_ms"], 120.0 * 1.2)
        self.assertEqual(report["memory_limit_kb"], 8192.0 * 1.2)
        self.assertTrue(report["within_budget"])

    def test_canary_pond_switches_early_for_hypoxia_alerts(self) -> None:
        # POND-RAS-03 has an effective v2 canary directive in the seed plan.
        first = self.pipe.get_active_contract()
        self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.2, "ood_energy_threshold": -1.1},
            expected_version=first.version,
            reason="early_hypoxia_release",
        )
        second = self.pipe.get_active_contract()
        self.pipe.publish_contract(
            updates={"hypoxia_warn_mg_l": 5.4},
            expected_version=second.version,
            reason="follow_up_release",
        )
        # Active contract is now v3 while the canary pond remains pinned to v2.
        payload = {
            "pond_id": "POND-RAS-03",
            "decision_ts": "2026-11-18T08:30:00+08:00",
            "doc_days": 24,
            "biomass_kg_m3": 2.9,
            "source_schema": "v2",
            "events": [
                {
                    "event_id": "e1",
                    "pond_id": "POND-RAS-03",
                    "event_ts": "2026-11-18T08:15:00+08:00",
                    "do_probe_mg_l": 6.4,
                    "tan_raw_mg_l": 0.4,
                    "ph": 7.7,
                    "temp_c": 28.1,
                    "salinity_ppt": 16.5,
                    "probe_online": True,
                    "sump_online": True,
                }
            ],
        }
        result = self.pipe.build_feeding_frame(payload)
        resolution = result["frame_rule_resolution"]
        # Canary stays on the revision its rollout directive pins (v2), not the
        # newest active revision, proving the system controls switch timing per pond.
        self.assertEqual(resolution["contract_version"], 2)
        self.assertEqual(resolution["selection_reason"], "EARLY_HYPOXIA_ALERT_CANARY")
        self.assertTrue(resolution["pinned"])


if __name__ == "__main__":
    unittest.main()
