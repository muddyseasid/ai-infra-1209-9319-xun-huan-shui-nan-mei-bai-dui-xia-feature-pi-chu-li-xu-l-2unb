"""Typed contracts for offline water-quality drift and outage-coverage evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PsiResult:
    """Population Stability Index summary comparing reference vs current DO."""

    psi_value: float
    status_code: str
    bin_details: list[dict[str, float | str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize PSI summary."""
        return {
            "psi_value": round(self.psi_value, 6),
            "status_code": self.status_code,
            "bin_details": list(self.bin_details),
        }


@dataclass
class SliceEvalResult:
    """Evaluation metrics for one pond/time slice with explicit degenerate state flags."""

    slice_name: str
    total_records: int
    positive_count: int
    negative_count: int
    predicted_positive_count: int
    status_code: str
    precision: float | None
    recall: float | None
    f1: float | None
    pr_auc: float | None
    accuracy: float | None
    false_alarm_rate: float | None
    accuracy_unreliable: bool
    tier_coverage: dict[str, int] = field(default_factory=dict)
    outage_fallback_rate: float = 0.0
    cohort_chi_square: float | None = None
    srm_alert: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize slice evaluation result."""
        return {
            "slice_name": self.slice_name,
            "total_records": self.total_records,
            "positive_count": self.positive_count,
            "negative_count": self.negative_count,
            "predicted_positive_count": self.predicted_positive_count,
            "status_code": self.status_code,
            "precision": None if self.precision is None else round(self.precision, 6),
            "recall": None if self.recall is None else round(self.recall, 6),
            "f1": None if self.f1 is None else round(self.f1, 6),
            "pr_auc": None if self.pr_auc is None else round(self.pr_auc, 6),
            "accuracy": None if self.accuracy is None else round(self.accuracy, 6),
            "false_alarm_rate": (
                None if self.false_alarm_rate is None else round(self.false_alarm_rate, 6)
            ),
            "accuracy_unreliable": self.accuracy_unreliable,
            "tier_coverage": dict(self.tier_coverage),
            "outage_fallback_rate": round(self.outage_fallback_rate, 6),
            "cohort_chi_square": (
                None if self.cohort_chi_square is None else round(self.cohort_chi_square, 6)
            ),
            "srm_alert": self.srm_alert,
        }


@dataclass
class DriftEvalReport:
    """Complete offline drift and slice outage-coverage benchmark report."""

    bench_id: str
    psi: PsiResult
    slices: list[SliceEvalResult] = field(default_factory=list)
    empty_slice_count: int = 0
    all_negative_slice_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Serialize full benchmark report."""
        return {
            "bench_id": self.bench_id,
            "psi": self.psi.to_dict(),
            "empty_slice_count": self.empty_slice_count,
            "all_negative_slice_count": self.all_negative_slice_count,
            "slices": [s.to_dict() for s in self.slices],
        }
