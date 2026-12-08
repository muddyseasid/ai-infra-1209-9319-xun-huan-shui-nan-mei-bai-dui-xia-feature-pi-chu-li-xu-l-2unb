"""Offline drift & outage-coverage evaluator safe on empty and all-negative slices."""

from __future__ import annotations

import math
from typing import Any

from .contracts import DriftEvalReport, PsiResult, SliceEvalResult


def compute_psi(
    expected: list[float],
    actual: list[float],
    bin_edges: tuple[float, ...] = (0.0, 4.0, 5.0, 6.0, 7.0, 25.0),
    eps: float = 1e-6,
) -> PsiResult:
    """Compute Population Stability Index across dissolved-oxygen ranges."""
    if not expected or not actual:
        return PsiResult(psi_value=0.0, status_code="EMPTY_DISTRIBUTION", bin_details=[])

    n_bins = len(bin_edges) - 1
    exp_counts = [0] * n_bins
    act_counts = [0] * n_bins

    def assign_bin(val: float) -> int:
        for idx in range(n_bins):
            low, high = bin_edges[idx], bin_edges[idx + 1]
            if idx == n_bins - 1:
                if low <= val <= high or val > high:
                    return idx
            elif low <= val < high or (idx == 0 and val < low):
                return idx
        return n_bins - 1

    for val in expected:
        exp_counts[assign_bin(float(val))] += 1
    for val in actual:
        act_counts[assign_bin(float(val))] += 1

    exp_total = len(expected)
    act_total = len(actual)
    psi_sum = 0.0
    details: list[dict[str, float | str]] = []

    for idx in range(n_bins):
        exp_p = max(eps, exp_counts[idx] / exp_total)
        act_p = max(eps, act_counts[idx] / act_total)
        contrib = (act_p - exp_p) * math.log(act_p / exp_p)
        psi_sum += contrib
        details.append(
            {
                "bin": f"[{bin_edges[idx]}, {bin_edges[idx + 1]})",
                "expected_prop": round(exp_p, 6),
                "actual_prop": round(act_p, 6),
                "psi_contrib": round(contrib, 6),
            }
        )

    status = "DRIFT_ALERT" if psi_sum >= 0.25 else ("MODERATE_SHIFT" if psi_sum >= 0.1 else "STABLE")
    return PsiResult(psi_value=psi_sum, status_code=status, bin_details=details)


def compute_pr_auc(y_true: list[int], y_scores: list[float]) -> float | None:
    """Compute exact step-wise Precision-Recall AUC; returns None when no positives exist."""
    pos_total = sum(1 for y in y_true if y == 1)
    if not y_true or pos_total == 0:
        return None

    paired = sorted(
        zip(y_scores, y_true),
        key=lambda item: (-item[0], -item[1]),
    )
    tp = 0
    fp = 0
    prev_recall = 0.0
    auc = 0.0
    for _, label in paired:
        if label == 1:
            tp += 1
        else:
            fp += 1
        precision = tp / (tp + fp)
        recall = tp / pos_total
        auc += precision * (recall - prev_recall)
        prev_recall = recall
    return auc


def compute_chi_square_srm(
    cohort_counts: dict[str, int],
    expected_ratios: dict[str, float] | None = None,
) -> tuple[float | None, bool]:
    """Compute Pearson chi-square statistic to detect sample ratio mismatch across cohorts."""
    total = sum(cohort_counts.values())
    if total == 0 or len(cohort_counts) < 2:
        return None, False

    keys = sorted(cohort_counts.keys())
    if expected_ratios is None:
        ratios = {k: 1.0 / len(keys) for k in keys}
    else:
        weight_sum = sum(max(0.0, expected_ratios.get(k, 0.0)) for k in keys)
        if weight_sum <= 0.0:
            return None, False
        ratios = {k: max(0.0, expected_ratios.get(k, 0.0)) / weight_sum for k in keys}

    chi2 = 0.0
    for k in keys:
        exp = total * ratios[k]
        if exp <= 0.0:
            continue
        obs = cohort_counts[k]
        chi2 += ((obs - exp) ** 2) / exp

    # Conservative 1-df critical threshold (p < 0.001 ~ 10.83) scaled by (k - 1)
    threshold = 10.83 * max(1, len(keys) - 1)
    return chi2, chi2 >= threshold


class RasDriftEvalService:
    """Evaluates DO distribution shift, outage-tier coverage, and imbalanced hypoxia slices."""

    def __init__(self, decision_threshold: float = 0.5) -> None:
        if not (0.0 < decision_threshold < 1.0):
            raise ValueError("decision_threshold must be in (0, 1)")
        self.decision_threshold = decision_threshold

    def evaluate_slice(
        self,
        slice_name: str,
        records: list[dict[str, Any]],
    ) -> SliceEvalResult:
        """Evaluate a slice safely, guarding against empty and all-negative slices."""
        n = len(records)
        if n == 0:
            return SliceEvalResult(
                slice_name=slice_name,
                total_records=0,
                positive_count=0,
                negative_count=0,
                predicted_positive_count=0,
                status_code="EMPTY_SLICE",
                precision=None,
                recall=None,
                f1=None,
                pr_auc=None,
                accuracy=None,
                false_alarm_rate=None,
                accuracy_unreliable=True,
                tier_coverage={},
                outage_fallback_rate=0.0,
                cohort_chi_square=None,
                srm_alert=False,
            )

        y_true: list[int] = []
        y_prob: list[float] = []
        tier_counts: dict[str, int] = {}
        cohort_counts: dict[str, int] = {}
        fallback_count = 0

        for rec in records:
            label = 1 if int(rec.get("y_true_hypoxia", 0)) == 1 else 0
            prob = float(rec.get("y_pred_prob", 0.0))
            tier = str(rec.get("tier") or "OPTICAL_PROBE")
            cohort = str(rec.get("cohort") or "A")
            y_true.append(label)
            y_prob.append(prob)
            tier_counts[tier] = tier_counts.get(tier, 0) + 1
            cohort_counts[cohort] = cohort_counts.get(cohort, 0) + 1
            if tier != "OPTICAL_PROBE":
                fallback_count += 1

        y_pred = [1 if p >= self.decision_threshold else 0 for p in y_prob]
        tp = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 1 and yp == 1)
        fp = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 0 and yp == 1)
        fn = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 1 and yp == 0)
        tn = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 0 and yp == 0)

        pos_count = tp + fn
        neg_count = tn + fp
        pred_pos_count = tp + fp
        accuracy = (tp + tn) / n
        false_alarm_rate = (fp / neg_count) if neg_count > 0 else None
        outage_rate = fallback_count / n
        chi2, srm_alert = compute_chi_square_srm(cohort_counts)

        if pos_count == 0:
            return SliceEvalResult(
                slice_name=slice_name,
                total_records=n,
                positive_count=0,
                negative_count=neg_count,
                predicted_positive_count=pred_pos_count,
                status_code="ALL_NEGATIVE_SLICE",
                precision=0.0 if pred_pos_count > 0 else None,
                recall=None,
                f1=None,
                pr_auc=None,
                accuracy=accuracy,
                false_alarm_rate=false_alarm_rate,
                accuracy_unreliable=True,
                tier_coverage=tier_counts,
                outage_fallback_rate=outage_rate,
                cohort_chi_square=chi2,
                srm_alert=srm_alert,
            )

        precision = (tp / pred_pos_count) if pred_pos_count > 0 else None
        recall = tp / pos_count
        if precision is not None and (precision + recall) > 0.0:
            f1 = (2.0 * precision * recall) / (precision + recall)
        else:
            f1 = 0.0 if pred_pos_count > 0 else None

        pr_auc = compute_pr_auc(y_true, y_prob)
        status = "ZERO_PREDICTED_POSITIVES" if pred_pos_count == 0 else "OK"
        imbalance_flag = (pos_count / n) < 0.05

        return SliceEvalResult(
            slice_name=slice_name,
            total_records=n,
            positive_count=pos_count,
            negative_count=neg_count,
            predicted_positive_count=pred_pos_count,
            status_code=status,
            precision=precision,
            recall=recall,
            f1=f1,
            pr_auc=pr_auc,
            accuracy=accuracy,
            false_alarm_rate=false_alarm_rate,
            accuracy_unreliable=imbalance_flag,
            tier_coverage=tier_counts,
            outage_fallback_rate=outage_rate,
            cohort_chi_square=chi2,
            srm_alert=srm_alert,
        )

    def evaluate_benchmark(self, bench_payload: dict[str, Any]) -> DriftEvalReport:
        """Run full offline PSI drift + multi-slice outage-coverage evaluation."""
        bench_id = str(bench_payload.get("bench_id") or "ras-bench")
        baseline = [float(x) for x in bench_payload.get("baseline_do_distribution", [])]
        current = [float(x) for x in bench_payload.get("current_do_distribution", [])]
        psi = compute_psi(baseline, current)

        slice_results: list[SliceEvalResult] = []
        empty_count = 0
        all_neg_count = 0
        for raw_slice in bench_payload.get("slices", []):
            name = str(raw_slice.get("slice_name") or "unnamed")
            records = list(raw_slice.get("records") or [])
            res = self.evaluate_slice(name, records)
            if res.status_code == "EMPTY_SLICE":
                empty_count += 1
            elif res.status_code == "ALL_NEGATIVE_SLICE":
                all_neg_count += 1
            slice_results.append(res)

        return DriftEvalReport(
            bench_id=bench_id,
            psi=psi,
            slices=slice_results,
            empty_slice_count=empty_count,
            all_negative_slice_count=all_neg_count,
        )
