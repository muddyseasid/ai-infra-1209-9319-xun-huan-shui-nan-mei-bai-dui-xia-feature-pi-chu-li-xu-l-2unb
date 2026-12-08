"""Unit tests for probe_outage_mux 3-tier DO fallback, calibration, and OOD rejection."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.probe_outage_mux import (
    OutageMuxPolicy,
    ProbeOutageMuxService,
    compute_ece,
    helmholtz_free_energy,
    shifted_softmax,
)


class TestProbeOutageMux(unittest.TestCase):
    """Tests for optical -> biofilter sump -> pond-age baseline fallback and OOD detection."""

    def setUp(self) -> None:
        self.mux = ProbeOutageMuxService(
            OutageMuxPolicy(
                config_hash="cfg-1",
                sump_return_offset_mg_l=0.45,
                calibration_temperature=1.6,
                ood_energy_threshold=-1.35,
            )
        )

    def test_tier1_optical_probe_selected_when_healthy_and_fresh(self) -> None:
        res = self.mux.resolve_probe(
            event={
                "event_id": "ok-1",
                "do_probe_mg_l": 6.15,
                "biofilter_sump_do_mg_l": 6.6,
                "temp_c": 28.0,
                "salinity_ppt": 18.0,
                "probe_online": True,
                "sump_online": True,
            },
            doc_days=45,
            biomass_kg_m3=5.0,
            sensor_age_sec=30.0,
        )
        self.assertEqual(res.selected_tier, "OPTICAL_PROBE")
        self.assertAlmostEqual(res.resolved_do_mg_l, 6.15, places=4)
        self.assertFalse(res.is_ood)
        self.assertEqual(res.hypoxia_decision, "NORMAL")

    def test_tier2_biofilter_sump_fallback_applies_return_offset(self) -> None:
        res = self.mux.resolve_probe(
            event={
                "event_id": "deg-sump",
                "do_probe_mg_l": None,
                "biofilter_sump_do_mg_l": 5.20,
                "temp_c": 28.5,
                "salinity_ppt": 19.0,
                "probe_online": False,
                "sump_online": True,
            },
            doc_days=50,
            biomass_kg_m3=5.5,
            sensor_age_sec=60.0,
        )
        self.assertEqual(res.selected_tier, "BIOFILTER_SUMP")
        self.assertAlmostEqual(res.resolved_do_mg_l, 4.75, places=4)
        self.assertIn("OPTICAL_PROBE_OFFLINE", res.fallback_reasons)

    def test_tier3_pond_age_baseline_activates_when_both_sensors_offline(self) -> None:
        res = self.mux.resolve_probe(
            event={
                "event_id": "deg-both",
                "do_probe_mg_l": None,
                "biofilter_sump_do_mg_l": None,
                "temp_c": 29.0,
                "salinity_ppt": 20.0,
                "probe_online": False,
                "sump_online": False,
            },
            doc_days=80,
            biomass_kg_m3=7.5,
        )
        self.assertEqual(res.selected_tier, "POND_AGE_BASELINE")
        self.assertGreater(res.resolved_do_mg_l, 3.0)
        self.assertLess(res.resolved_do_mg_l, 5.2)
        self.assertIn("BIOFILTER_SUMP_OFFLINE", res.fallback_reasons)

    def test_ood_probe_spike_and_high_free_energy_trigger_rejection(self) -> None:
        res = self.mux.resolve_probe(
            event={
                "event_id": "ood-1",
                "do_probe_mg_l": 34.0,
                "biofilter_sump_do_mg_l": None,
                "temp_c": 29.0,
                "salinity_ppt": 20.0,
                "probe_online": True,
                "sump_online": False,
            },
            doc_days=60,
            biomass_kg_m3=6.0,
        )
        self.assertTrue(res.is_ood)
        self.assertEqual(res.hypoxia_decision, "OOD_REJECT_MANUAL_CHECK")
        self.assertGreater(res.free_energy, -1.35)

    def test_temperature_scaling_reduces_ece_on_overconfident_logits(self) -> None:
        # Synthetic validation set with overconfident uncalibrated logits (~97% raw conf vs 75% acc)
        logits_batch = [
            [3.6, 0.0],
            [3.6, 0.0],
            [0.0, 3.6],
            [3.6, 0.0],
            [0.0, 3.6],
            [3.6, 0.0],
            [0.0, 3.6],
            [3.6, 0.0],
        ]
        correctness = [1, 1, 1, 0, 1, 1, 0, 1]
        raw_confs = [max(shifted_softmax(lg, temperature=1.0)) for lg in logits_batch]
        cal_confs = [max(shifted_softmax(lg, temperature=3.2)) for lg in logits_batch]

        ece_raw = compute_ece(raw_confs, correctness, num_bins=4)
        ece_cal = compute_ece(cal_confs, correctness, num_bins=4)
        self.assertLess(ece_cal, ece_raw)
        self.assertLess(helmholtz_free_energy([3.5, 0.0], temperature=1.0), -3.0)

    def test_config_hash_invalidation_clears_baseline_cache(self) -> None:
        _, hit_1 = self.mux.lookup_pond_age_baseline(45, 5.0, 28.0, config_hash_override="cfg-1")
        _, hit_2 = self.mux.lookup_pond_age_baseline(45, 5.0, 28.0, config_hash_override="cfg-1")
        self.assertFalse(hit_1)
        self.assertTrue(hit_2)

        evicted = self.mux.invalidate_cache("cfg-2")
        self.assertEqual(evicted, 1)
        _, hit_3 = self.mux.lookup_pond_age_baseline(45, 5.0, 28.0, config_hash_override="cfg-2")
        self.assertFalse(hit_3)


if __name__ == "__main__":
    unittest.main()
