"""Unit tests for per-pond rule routing, mixed-generation detection, and frame pinning."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.pond_rule_router import (
    FrameRuleResolution,
    PondRolloutEntry,
    PondRuleRouterService,
    RolloutPlanError,
)
from ras_shrimp_feats.ras_feat_vault import ContractSnapshot


def _snapshot(version: int, config_hash: str | None = None, notes: str = "") -> ContractSnapshot:
    return ContractSnapshot(
        contract_id="ras-shrimp-feed-v3",
        version=version,
        schema_version="v3",
        config_hash=config_hash or f"hash-v{version}",
        calibration_temperature=1.45,
        ood_energy_threshold=-1.35,
        sump_return_offset_mg_l=0.45,
        nh3_critical_mg_l=0.1,
        hypoxia_warn_mg_l=4.8,
        lookback_window_sec=3600,
        updated_by="tester",
        updated_at="2026-11-18T00:00:00+00:00",
        storage_mode="memory_fallback",
        notes=notes,
    )


class TestMixedGenerationDetection(unittest.TestCase):
    """Two physical ammonia meter generations can coexist inside one pond stream."""

    def setUp(self) -> None:
        self.router = PondRuleRouterService()

    def test_detects_v1_generation_from_percent_saturation_field(self) -> None:
        detection = self.router.detect_generation(
            {"event_id": "old-1", "do_pct_sat": 85.0, "tan_raw_mg_l": 0.6},
            frame_default_schema="v2",
        )
        self.assertEqual(detection.detected_schema, "v1")
        self.assertEqual(detection.confidence, "FIELD_SIGNATURE")
        self.assertIn("v1_field:do_pct_sat", detection.signals)

    def test_detects_v2_generation_from_direct_probe_field(self) -> None:
        detection = self.router.detect_generation(
            {"event_id": "new-1", "do_probe_mg_l": 6.1, "tan_raw_mg_l": 0.6},
            frame_default_schema="v2",
        )
        self.assertEqual(detection.detected_schema, "v2")

    def test_explicit_hint_distinguishes_v3_on_shared_v2_wire_format(self) -> None:
        detection = self.router.detect_generation(
            {
                "event_id": "new-2",
                "do_probe_mg_l": 6.1,
                "tan_raw_mg_l": 0.6,
                "schema_version": "v3",
            },
            frame_default_schema="v2",
        )
        self.assertEqual(detection.detected_schema, "v3")
        self.assertEqual(detection.confidence, "EXPLICIT_HINT")

    def test_classify_stream_flags_two_generations_as_mixed(self) -> None:
        events = [
            {"event_id": "old-1", "do_pct_sat": 85.0},
            {"event_id": "new-1", "do_probe_mg_l": 6.1},
            {"event_id": "new-2", "do_probe_mg_l": 6.0},
        ]
        report = self.router.classify_stream(events, frame_default_schema="v2")
        self.assertTrue(report.is_mixed)
        self.assertEqual(report.schema_counts, {"v1": 1, "v2": 2})

    def test_single_generation_stream_is_not_mixed(self) -> None:
        events = [
            {"event_id": "a", "do_probe_mg_l": 6.1},
            {"event_id": "b", "do_probe_mg_l": 6.0},
        ]
        report = self.router.classify_stream(events, frame_default_schema="v2")
        self.assertFalse(report.is_mixed)
        self.assertEqual(report.schema_counts, {"v2": 2})


class TestFrameRuleResolution(unittest.TestCase):
    """Each feature frame adopts exactly one rule revision, including rollback cases."""

    def setUp(self) -> None:
        self.active = _snapshot(3, "hash-v3")
        self.revisions = [
            _snapshot(1, "hash-v1"),
            _snapshot(2, "hash-v2"),
            _snapshot(3, "hash-v3"),
        ]
        self.decision_ts = "2026-11-18T08:30:00+08:00"

    def test_unknown_pond_uses_active_contract(self) -> None:
        router = PondRuleRouterService()
        snap, resolution = router.resolve_frame_rule(
            "POND-NEW", self.decision_ts, self.active, self.revisions
        )
        self.assertEqual(snap.version, 3)
        self.assertFalse(resolution.pinned)
        self.assertEqual(resolution.selection_reason, "UNKNOWN_POND_FALLBACK_ACTIVE")

    def test_rollout_plan_pins_pond_to_older_revision(self) -> None:
        router = PondRuleRouterService(
            [
                PondRolloutEntry(
                    pond_id="POND-RAS-01",
                    contract_version=1,
                    reason="LEGACY_POND_HOLDS_OLD_RULE",
                )
            ]
        )
        snap, resolution = router.resolve_frame_rule(
            "POND-RAS-01", self.decision_ts, self.active, self.revisions
        )
        self.assertEqual(snap.version, 1)
        self.assertEqual(snap.config_hash, "hash-v1")
        self.assertTrue(resolution.pinned)
        self.assertEqual(resolution.selection_reason, "LEGACY_POND_HOLDS_OLD_RULE")

    def test_not_yet_effective_directive_keeps_active_revision(self) -> None:
        router = PondRuleRouterService(
            [
                PondRolloutEntry(
                    pond_id="POND-RAS-03",
                    contract_version=2,
                    reason="CANARY",
                    effective_after_ts="2026-12-31T00:00:00Z",
                )
            ]
        )
        snap, resolution = router.resolve_frame_rule(
            "POND-RAS-03", self.decision_ts, self.active, self.revisions
        )
        self.assertEqual(snap.version, 3)
        self.assertFalse(resolution.pinned)

    def test_frame_override_beats_rollout_plan(self) -> None:
        router = PondRuleRouterService(
            [PondRolloutEntry("POND-RAS-01", 1, "PLAN")]
        )
        snap, resolution = router.resolve_frame_rule(
            "POND-RAS-01",
            self.decision_ts,
            self.active,
            self.revisions,
            frame_override_version=2,
        )
        self.assertEqual(snap.version, 2)
        self.assertEqual(resolution.selection_reason, "FRAME_VERSION_OVERRIDE")

    def test_rollback_revision_is_marked_with_rollback_reason(self) -> None:
        rollback_snap = _snapshot(4, "hash-v1-reborn", notes="Rollback to version 1")
        revisions = self.revisions + [rollback_snap]
        router = PondRuleRouterService(
            [PondRolloutEntry("POND-RAS-04", 4, "ROLLBACK_DRILL")]
        )
        _, resolution = router.resolve_frame_rule(
            "POND-RAS-04", self.decision_ts, self.active, revisions
        )
        self.assertEqual(resolution.contract_version, 4)
        self.assertEqual(resolution.selection_reason, "ROLLBACK_TARGET_PIN")

    def test_missing_revision_raises_explicit_rollout_error(self) -> None:
        router = PondRuleRouterService(
            [PondRolloutEntry("POND-RAS-01", 99, "BAD_TARGET")]
        )
        with self.assertRaises(RolloutPlanError):
            router.resolve_frame_rule(
                "POND-RAS-01", self.decision_ts, self.active, self.revisions
            )

    def test_from_config_builds_router_from_json_plan(self) -> None:
        router = PondRuleRouterService.from_config(
            [
                {
                    "pond_id": "POND-RAS-03",
                    "contract_version": 2,
                    "reason": "CANARY",
                    "effective_after_ts": "2026-11-01T00:00:00Z",
                }
            ]
        )
        self.assertEqual(len(router.list_rollout_plan()), 1)
        snap, _ = router.resolve_frame_rule(
            "POND-RAS-03", self.decision_ts, self.active, self.revisions
        )
        self.assertEqual(snap.version, 2)

    def test_resolution_dict_is_json_friendly(self) -> None:
        resolution = FrameRuleResolution(
            pond_id="P1",
            decision_ts=self.decision_ts,
            contract_version=1,
            config_hash="h1",
            schema_version="v3",
            selection_reason="X",
            rollout_source="plan",
            pinned=True,
        )
        doc = resolution.to_dict()
        self.assertEqual(doc["contract_version"], 1)
        self.assertTrue(doc["pinned"])


if __name__ == "__main__":
    unittest.main()
