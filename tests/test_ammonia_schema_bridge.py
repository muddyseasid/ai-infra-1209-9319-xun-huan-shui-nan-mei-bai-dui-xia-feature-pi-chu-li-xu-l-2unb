"""Unit tests for ammonia_schema_bridge DAG validation, schema bridging, and cache invalidation."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.ammonia_schema_bridge import (
    AmmoniaSchemaBridgeService,
    BridgeConfig,
    CycleDetectedError,
    compute_unionized_nh3,
    topological_feature_order,
    weiss_do_saturation_mg_l,
)


class TestAmmoniaSchemaBridge(unittest.TestCase):
    """Tests for TAN/NH3/DO bridging, DAG cycle detection, and config_hash caching."""

    def setUp(self) -> None:
        self.bridge = AmmoniaSchemaBridgeService(BridgeConfig(config_hash="hash-v1"))

    def test_self_referencing_derived_feature_raises_cycle_error(self) -> None:
        cyclic_spec = {
            "tan_mg_l": ["tan_raw_mg_l"],
            "nh3_unionized_mg_l": ["nh3_unionized_mg_l", "ph"],
        }
        with self.assertRaises(CycleDetectedError) as ctx:
            topological_feature_order(cyclic_spec)
        self.assertEqual(ctx.exception.cycle_path, ["nh3_unionized_mg_l", "nh3_unionized_mg_l"])

    def test_multi_node_cycle_returns_explicit_cycle_path(self) -> None:
        cyclic_spec = {
            "nh3_unionized_mg_l": ["oxygen_demand_idx"],
            "oxygen_demand_idx": ["safe_feed_capacity"],
            "safe_feed_capacity": ["nh3_unionized_mg_l"],
        }
        with self.assertRaises(CycleDetectedError) as ctx:
            self.bridge.validate_dag("v3", custom_dag=cyclic_spec)
        path = ctx.exception.cycle_path
        self.assertEqual(path[0], path[-1])
        self.assertGreaterEqual(len(path), 4)

    def test_acyclic_v3_dag_produces_valid_topological_order(self) -> None:
        order = self.bridge.validate_dag("v3")
        self.assertLess(order.index("tan_mg_l"), order.index("nh3_unionized_mg_l"))
        self.assertLess(order.index("nh3_unionized_mg_l"), order.index("oxygen_demand_idx"))
        self.assertLess(order.index("oxygen_demand_idx"), order.index("safe_feed_capacity"))

    def test_v1_percent_saturation_bridges_to_saline_do_mg_l(self) -> None:
        sat = weiss_do_saturation_mg_l(temp_c=28.0, salinity_ppt=20.0)
        self.assertGreater(sat, 6.5)
        self.assertLess(sat, 7.6)
        res = self.bridge.bridge_record(
            record={
                "event_id": "v1-evt",
                "do_pct_sat": 85.0,
                "tan_raw_mg_l": 1.0,
                "ph": 8.0,
                "temp_c": 28.0,
                "salinity_ppt": 20.0,
            },
            source_schema="v1",
            target_schema="v3",
        )
        self.assertIsNotNone(res.do_mg_l)
        self.assertAlmostEqual(res.do_mg_l, 0.85 * sat, places=5)
        self.assertIn("do_bridged_from_v1_pct_sat", res.provenance_notes)

    def test_emerson_unionized_nh3_increases_sharply_with_ph_and_temp(self) -> None:
        low_nh3 = compute_unionized_nh3(tan_mg_l=1.5, ph=7.4, temp_c=24.0)
        high_nh3 = compute_unionized_nh3(tan_mg_l=1.5, ph=8.4, temp_c=30.0)
        self.assertGreater(high_nh3, low_nh3 * 5.0)

    def test_config_hash_change_invalidates_bridge_cache(self) -> None:
        rec = {
            "event_id": "evt-cache",
            "do_probe_mg_l": 5.9,
            "tan_raw_mg_l": 0.7,
            "ph": 7.85,
            "temp_c": 28.5,
            "salinity_ppt": 18.0,
        }
        first = self.bridge.bridge_record(rec, source_schema="v2", config_hash_override="hash-v1")
        second = self.bridge.bridge_record(rec, source_schema="v2", config_hash_override="hash-v1")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        evicted = self.bridge.invalidate_cache("hash-v2")
        self.assertEqual(evicted, 1)
        third = self.bridge.bridge_record(rec, source_schema="v2", config_hash_override="hash-v2")
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "hash-v2")


if __name__ == "__main__":
    unittest.main()
