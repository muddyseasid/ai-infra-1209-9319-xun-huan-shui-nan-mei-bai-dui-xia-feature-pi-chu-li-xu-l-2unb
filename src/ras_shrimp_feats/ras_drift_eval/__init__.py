"""Offline drift, outage-coverage, and safe imbalanced-slice evaluation."""

from .contracts import (
    DriftEvalReport,
    PsiResult,
    SliceEvalResult,
)
from .service import (
    RasDriftEvalService,
    compute_chi_square_srm,
    compute_pr_auc,
    compute_psi,
)

__all__ = [
    "DriftEvalReport",
    "PsiResult",
    "RasDriftEvalService",
    "SliceEvalResult",
    "compute_chi_square_srm",
    "compute_pr_auc",
    "compute_psi",
]
