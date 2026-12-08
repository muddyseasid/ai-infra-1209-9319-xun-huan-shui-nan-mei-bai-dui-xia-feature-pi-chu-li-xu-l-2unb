"""Unit tests for ras_drift_eval PSI drift, outage coverage, and empty/all-negative slice safety."""

from __future__ import annotations

import unittest

from ras_shrimp_feats.ras_drift_eval import (
    RasDriftEvalService,
    compute_chi_square_srm,
    compute_pr_auc,
    compute_psi,
)


class TestRasDriftEval(unittest.TestCase):
    """Tests for PSI drift, PR-AUC, SRM chi-square, and zero-division guards."""

    def setUp(self) -> None:
        self.evaluator = RasDriftEvalService(decision_threshold=0.5)

    def test_empty_slice_returns_explicit_empty_status_without_zero_division(self) -> None:
        res = self.evaluator.evaluate_slice("empty_maint", [])
        self.assertEqual(res.status_code, "EMPTY_SLICE")
        self.assertIsNone(res.precision)
        self.assertIsNone(res.recall)
        self.assertIsNone(res.f1)
        self.assertIsNone(res.pr_auc)
        self.assertIsNone(res.accuracy)
        self.assertTrue(res.accuracy_unreliable)

    def test_all_negative_slice_marks_accuracy_unreliable_and_avoids_div0(self) -> None:
        records = [
            {"y_true_hypoxia": 0, "y_pred_prob": 0.1, "tier": "OPTICAL_PROBE", "cohort": "A"},
            {"y_true_hypoxia": 0, "y_pred_prob": 0.2, "tier": "POND_AGE_BASELINE", "cohort": "B"},
        ]
        res = self.evaluator.evaluate_slice("all_neg", records)
        self.assertEqual(res.status_code, "ALL_NEGATIVE_SLICE")
        self.assertIsNone(res.recall)
        self.assertIsNone(res.f1)
        self.assertIsNone(res.pr_auc)
        self.assertTrue(res.accuracy_unreliable)
        self.assertEqual(res.false_alarm_rate, 0.0)
        self.assertAlmostEqual(res.outage_fallback_rate, 0.5, places=4)

    def test_zero_predicted_positives_with_actual_positives_sets_precision_none(self) -> None:
        records = [
            {"y_true_hypoxia": 1, "y_pred_prob": 0.2, "tier": "OPTICAL_PROBE", "cohort": "A"},
            {"y_true_hypoxia": 0, "y_pred_prob": 0.1, "tier": "OPTICAL_PROBE", "cohort": "B"},
        ]
        res = self.evaluator.evaluate_slice("zero_pred_pos", records)
        self.assertEqual(res.status_code, "ZERO_PREDICTED_POSITIVES")
        self.assertIsNone(res.precision)
        self.assertEqual(res.recall, 0.0)
        self.assertIsNotNone(res.pr_auc)

    def test_psi_detects_severe_dissolved_oxygen_distribution_shift(self) -> None:
        baseline = [6.4, 6.2, 6.5, 6.1, 6.3, 6.0, 6.4, 6.2]
        shifted = [3.8, 3.5, 4.1, 3.9, 3.7, 4.2, 3.6, 3.9]
        psi = compute_psi(baseline, shifted)
        self.assertEqual(psi.status_code, "DRIFT_ALERT")
        self.assertGreater(psi.psi_value, 0.25)

    def test_pr_auc_ranks_perfect_classifier_at_one(self) -> None:
        auc = compute_pr_auc([1, 1, 0, 0], [0.95, 0.85, 0.2, 0.1])
        self.assertIsNotNone(auc)
        self.assertAlmostEqual(auc, 1.0, places=6)

    def test_chi_square_srm_flags_skewed_cohort_traffic(self) -> None:
        chi2, alert = compute_chi_square_srm({"A": 90, "B": 10})
        self.assertIsNotNone(chi2)
        self.assertTrue(alert)
        _, ok_alert = compute_chi_square_srm({"A": 51, "B": 49})
        self.assertFalse(ok_alert)


if __name__ == "__main__":
    unittest.main()
