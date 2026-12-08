"""Unit tests for dissolved_welford_stat numerical stability and zero-variance protection."""

from __future__ import annotations

import math
import unittest

from ras_shrimp_feats.dissolved_welford_stat import (
    DissolvedWelfordStatService,
    WelfordAccumulator,
    WelfordConfig,
    decimal_variance_oracle,
    merge_welford_states,
)


class TestDissolvedWelfordStat(unittest.TestCase):
    """Tests for Welford online variance stability, Decimal oracle parity, and div0 safety."""

    def setUp(self) -> None:
        self.svc = DissolvedWelfordStatService(WelfordConfig(variance_eps=1e-8))

    def test_high_constant_offset_avoids_catastrophic_cancellation(self) -> None:
        # Naive E[x^2] - E[x]^2 cancels catastrophically at 1e8 + tiny delta
        values = [1e8 + 0.001, 1e8 + 0.002, 1e8 + 0.003, 1e8 + 0.004, 1e8 + 0.005]
        summary = self.svc.summarize_series("conductivity", values)
        oracle_mean, oracle_var = decimal_variance_oracle(values)
        self.assertGreater(summary.variance, 0.0)
        self.assertTrue(math.isfinite(summary.std_safe))
        self.assertAlmostEqual(summary.mean, oracle_mean, places=6)
        self.assertAlmostEqual(summary.variance, oracle_var, places=8)

    def test_constant_series_prevents_zero_division_and_flags_status(self) -> None:
        values = [18.2, 18.2, 18.2, 18.2]
        summary = self.svc.summarize_series("salinity_ppt", values)
        self.assertEqual(summary.variance, 0.0)
        self.assertGreater(summary.std_safe, 0.0)
        self.assertEqual(summary.latest_zscore, 0.0)
        self.assertTrue(summary.is_constant_series)
        self.assertEqual(summary.status_code, "ZERO_VARIANCE_PROTECTED")

    def test_empty_and_single_observation_series_return_safe_statuses(self) -> None:
        empty = self.svc.summarize_series("do_mg_l", [])
        self.assertEqual(empty.status_code, "EMPTY_CHANNEL")
        self.assertIsNone(empty.latest_value)

        single = self.svc.summarize_series("do_mg_l", [6.1])
        self.assertEqual(single.status_code, "INSUFFICIENT_SAMPLES")
        self.assertEqual(single.latest_zscore, 0.0)

    def test_chan_parallel_merge_matches_single_pass_welford(self) -> None:
        left_vals = [5.8, 6.0, 5.9, 6.2]
        right_vals = [5.4, 5.1, 4.9]
        acc_left = WelfordAccumulator()
        acc_right = WelfordAccumulator()
        acc_all = WelfordAccumulator()
        for v in left_vals:
            self.svc.update(acc_left, v)
            self.svc.update(acc_all, v)
        for v in right_vals:
            self.svc.update(acc_right, v)
            self.svc.update(acc_all, v)

        merged = merge_welford_states(acc_left, acc_right)
        self.assertEqual(merged.count, acc_all.count)
        self.assertAlmostEqual(merged.mean, acc_all.mean, places=12)
        self.assertAlmostEqual(merged.m2, acc_all.m2, places=12)

    def test_non_finite_value_is_rejected_explicitly(self) -> None:
        acc = WelfordAccumulator()
        with self.assertRaises(ValueError):
            self.svc.update(acc, float("nan"))
        with self.assertRaises(ValueError):
            self.svc.update(acc, float("inf"))

    def test_normalize_series_on_constant_values_returns_zero_vector(self) -> None:
        normed = self.svc.normalize_series([6.0, 6.0, 6.0])
        self.assertEqual(normed, [0.0, 0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
