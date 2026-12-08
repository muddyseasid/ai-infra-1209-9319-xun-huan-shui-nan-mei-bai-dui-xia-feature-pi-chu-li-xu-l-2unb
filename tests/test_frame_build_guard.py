"""Unit tests for the single-core frame-build 1.2x P99 latency / peak-memory guard."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.frame_build_guard import (
    FrameBuildGuardService,
    FrameBudgetPolicy,
    FrameBuildObservation,
    percentile_nearest_rank,
)


class TestPercentileNearestRank(unittest.TestCase):
    def test_p99_nearest_rank_picks_high_sample(self) -> None:
        samples = [float(i) for i in range(1, 101)]  # 1..100
        self.assertEqual(percentile_nearest_rank(samples, 0.99), 99.0)

    def test_empty_samples_return_zero(self) -> None:
        self.assertEqual(percentile_nearest_rank([], 0.99), 0.0)

    def test_invalid_quantile_raises(self) -> None:
        with self.assertRaises(ValueError):
            percentile_nearest_rank([1.0, 2.0], 0.0)


class TestFrameBuildGuard(unittest.TestCase):
    def _guard(self) -> FrameBuildGuardService:
        return FrameBuildGuardService(
            FrameBudgetPolicy(
                budget_multiplier=1.2,
                baseline_p99_latency_ms=100.0,
                baseline_peak_memory_kb=1000.0,
            )
        )

    def test_measure_frame_records_latency_and_memory(self) -> None:
        guard = self._guard()
        with guard.measure_frame("POND-RAS-01", 2):
            _ = [0] * 1024  # allocate so tracemalloc observes a non-zero peak
        report = guard.build_report()
        self.assertEqual(report.sample_count, 1)
        self.assertGreaterEqual(report.p99_latency_ms, 0.0)
        self.assertGreater(report.peak_memory_kb, 0.0)
        self.assertTrue(report.single_core)
        # 1.2x limits: latency 120ms, memory 1200KB
        self.assertEqual(report.latency_limit_ms, 120.0)
        self.assertEqual(report.memory_limit_kb, 1200.0)

    def test_report_within_budget_when_under_limits(self) -> None:
        guard = self._guard()
        for idx in range(5):
            guard.record_observation(
                FrameBuildObservation(
                    pond_id=f"P{idx}",
                    contract_version=2,
                    elapsed_ms=50.0,
                    delta_memory_kb=10.0,
                    peak_memory_kb=500.0,
                )
            )
        report = guard.build_report()
        self.assertTrue(report.within_budget)
        self.assertEqual(report.p99_latency_ms, 50.0)
        self.assertEqual(report.peak_memory_kb, 500.0)
        self.assertEqual(report.latency_breach_count, 0)

    def test_p99_latency_breach_flagged_when_over_1_2x(self) -> None:
        guard = self._guard()
        for elapsed in (50.0, 60.0, 130.0):  # 130 > 120 limit
            guard.record_observation(
                FrameBuildObservation(
                    pond_id="P1",
                    contract_version=2,
                    elapsed_ms=elapsed,
                    delta_memory_kb=10.0,
                    peak_memory_kb=500.0,
                    over_latency_budget=elapsed > 120.0,
                )
            )
        report = guard.build_report()
        self.assertFalse(report.within_budget)
        self.assertEqual(report.latency_breach_count, 1)
        self.assertGreater(report.p99_latency_ms, 120.0)

    def test_peak_memory_breach_flagged_when_over_1_2x(self) -> None:
        guard = self._guard()
        guard.record_observation(
            FrameBuildObservation(
                pond_id="P1",
                contract_version=2,
                elapsed_ms=40.0,
                delta_memory_kb=10.0,
                peak_memory_kb=1300.0,  # > 1200 limit
                over_memory_budget=True,
            )
        )
        report = guard.build_report()
        self.assertFalse(report.within_budget)
        self.assertEqual(report.memory_breach_count, 1)

    def test_reset_clears_observations(self) -> None:
        guard = self._guard()
        guard.record_observation(
            FrameBuildObservation("P1", 1, 10.0, 1.0, 2.0)
        )
        guard.reset()
        report = guard.build_report()
        self.assertEqual(report.sample_count, 0)
        self.assertTrue(report.within_budget)

    def test_missing_baseline_never_breaches(self) -> None:
        guard = FrameBuildGuardService(FrameBudgetPolicy())
        guard.record_observation(
            FrameBuildObservation("P1", 1, 9999.0, 1.0, 9999.0)
        )
        report = guard.build_report()
        self.assertIsNone(report.latency_limit_ms)
        self.assertIsNone(report.memory_limit_kb)
        self.assertTrue(report.within_budget)


if __name__ == "__main__":
    unittest.main()
