"""3-tier DO probe outage mux (optical -> biofilter sump -> pond-age baseline) + OOD."""

from __future__ import annotations

import math
from typing import Any

from .contracts import (
    OutageMuxPolicy,
    PondAgeBaselinePoint,
    ProbeResolutionResult,
)

DEFAULT_BASELINE_CURVE: tuple[PondAgeBaselinePoint, ...] = (
    PondAgeBaselinePoint(doc_day=1, base_do_mg_l=6.85, biomass_factor=0.02, temp_coeff=-0.09),
    PondAgeBaselinePoint(doc_day=20, base_do_mg_l=6.45, biomass_factor=0.04, temp_coeff=-0.10),
    PondAgeBaselinePoint(doc_day=40, base_do_mg_l=5.95, biomass_factor=0.06, temp_coeff=-0.11),
    PondAgeBaselinePoint(doc_day=60, base_do_mg_l=5.45, biomass_factor=0.08, temp_coeff=-0.12),
    PondAgeBaselinePoint(doc_day=80, base_do_mg_l=5.05, biomass_factor=0.10, temp_coeff=-0.13),
    PondAgeBaselinePoint(doc_day=100, base_do_mg_l=4.75, biomass_factor=0.12, temp_coeff=-0.14),
)


def shifted_softmax(logits: list[float], temperature: float = 1.0) -> list[float]:
    """Numerically stable temperature-scaled softmax."""
    if not logits:
        return []
    temp = max(1e-6, float(temperature))
    scaled = [float(x) / temp for x in logits]
    max_val = max(scaled)
    exps = [math.exp(v - max_val) for v in scaled]
    denom = sum(exps)
    return [e / denom for e in exps]


def helmholtz_free_energy(logits: list[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(x) = -T * logsumexp(logits / T)."""
    if not logits:
        return 0.0
    temp = max(1e-6, float(temperature))
    scaled = [float(x) / temp for x in logits]
    max_val = max(scaled)
    lse = max_val + math.log(sum(math.exp(v - max_val) for v in scaled))
    return -temp * lse


def compute_ece(
    confidences: list[float],
    correctness: list[int],
    num_bins: int = 5,
) -> float:
    """Compute Expected Calibration Error (ECE) over probability bins."""
    if not confidences or len(confidences) != len(correctness):
        raise ValueError("confidences and correctness must be non-empty and equal length")
    n = len(confidences)
    ece = 0.0
    for bin_idx in range(num_bins):
        low = bin_idx / num_bins
        high = (bin_idx + 1) / num_bins
        members = [
            i
            for i, p in enumerate(confidences)
            if (low <= p < high) or (bin_idx == num_bins - 1 and p == 1.0)
        ]
        if not members:
            continue
        avg_conf = sum(confidences[i] for i in members) / len(members)
        avg_acc = sum(correctness[i] for i in members) / len(members)
        ece += (len(members) / n) * abs(avg_acc - avg_conf)
    return ece


class ProbeOutageMuxService:
    """Multiplexes DO telemetry across 3 reliability tiers and rejects OOD hypoxia states."""

    def __init__(
        self,
        policy: OutageMuxPolicy | None = None,
        baseline_curve: list[PondAgeBaselinePoint] | tuple[PondAgeBaselinePoint, ...] | None = None,
    ) -> None:
        self.policy = policy or OutageMuxPolicy()
        raw_curve = list(baseline_curve) if baseline_curve else list(DEFAULT_BASELINE_CURVE)
        self.baseline_curve = sorted(raw_curve, key=lambda pt: pt.doc_day)
        self._baseline_cache: dict[tuple[str, int, float, float], float] = {}
        self.invalidation_count = 0

    def invalidate_cache(
        self,
        new_config_hash: str,
        updated_policy: OutageMuxPolicy | None = None,
    ) -> int:
        """Clear cached pond-age DO baseline lookups on contract config_hash updates."""
        if updated_policy is not None:
            self.policy = updated_policy
        elif new_config_hash == self.policy.config_hash:
            return 0
        else:
            self.policy = OutageMuxPolicy(
                config_hash=new_config_hash,
                probe_stale_sec=self.policy.probe_stale_sec,
                sump_stale_sec=self.policy.sump_stale_sec,
                sump_return_offset_mg_l=self.policy.sump_return_offset_mg_l,
                hypoxia_warn_mg_l=self.policy.hypoxia_warn_mg_l,
                hypoxia_critical_mg_l=self.policy.hypoxia_critical_mg_l,
                nh3_critical_mg_l=self.policy.nh3_critical_mg_l,
                ood_do_min_mg_l=self.policy.ood_do_min_mg_l,
                ood_do_max_mg_l=self.policy.ood_do_max_mg_l,
                ood_salinity_min_ppt=self.policy.ood_salinity_min_ppt,
                ood_salinity_max_ppt=self.policy.ood_salinity_max_ppt,
                ood_temp_min_c=self.policy.ood_temp_min_c,
                ood_temp_max_c=self.policy.ood_temp_max_c,
                ood_energy_threshold=self.policy.ood_energy_threshold,
                calibration_temperature=self.policy.calibration_temperature,
            )
        evicted = len(self._baseline_cache)
        self._baseline_cache.clear()
        self.invalidation_count += 1
        return evicted

    def lookup_pond_age_baseline(
        self,
        doc_days: int,
        biomass_kg_m3: float,
        temp_c: float,
        config_hash_override: str | None = None,
    ) -> tuple[float, bool]:
        """Interpolate temperature- and biomass-corrected pond-age DO baseline."""
        active_hash = config_hash_override or self.policy.config_hash
        if active_hash != self.policy.config_hash:
            self.invalidate_cache(active_hash)

        key = (active_hash, int(doc_days), round(biomass_kg_m3, 3), round(temp_c, 2))
        if key in self._baseline_cache:
            return self._baseline_cache[key], True

        pts = self.baseline_curve
        if doc_days <= pts[0].doc_day:
            base, bio_f, t_coeff = pts[0].base_do_mg_l, pts[0].biomass_factor, pts[0].temp_coeff
        elif doc_days >= pts[-1].doc_day:
            base, bio_f, t_coeff = pts[-1].base_do_mg_l, pts[-1].biomass_factor, pts[-1].temp_coeff
        else:
            base, bio_f, t_coeff = pts[-1].base_do_mg_l, pts[-1].biomass_factor, pts[-1].temp_coeff
            for idx in range(len(pts) - 1):
                left, right = pts[idx], pts[idx + 1]
                if left.doc_day <= doc_days <= right.doc_day:
                    ratio = (doc_days - left.doc_day) / max(1, right.doc_day - left.doc_day)
                    base = left.base_do_mg_l + ratio * (right.base_do_mg_l - left.base_do_mg_l)
                    bio_f = left.biomass_factor + ratio * (right.biomass_factor - left.biomass_factor)
                    t_coeff = left.temp_coeff + ratio * (right.temp_coeff - left.temp_coeff)
                    break

        adjusted = base - bio_f * max(0.0, biomass_kg_m3 - 4.0) + t_coeff * (temp_c - 28.0)
        bounded = max(2.2, min(8.5, adjusted))
        self._baseline_cache[key] = bounded
        return bounded, False

    def _is_physical_do(self, val: float) -> bool:
        return math.isfinite(val) and (
            self.policy.ood_do_min_mg_l <= val <= self.policy.ood_do_max_mg_l
        )

    def resolve_probe(
        self,
        event: dict[str, Any],
        doc_days: int = 45,
        biomass_kg_m3: float = 5.0,
        nh3_mg_l: float = 0.03,
        sensor_age_sec: float = 0.0,
        config_hash_override: str | None = None,
    ) -> ProbeResolutionResult:
        """Resolve DO across Tier 1/2/3 fallback hierarchy and classify hypoxia/OOD."""
        active_hash = config_hash_override or self.policy.config_hash
        if active_hash != self.policy.config_hash:
            self.invalidate_cache(active_hash)

        event_id = str(event.get("event_id", "evt-unknown"))
        temp_c = float(event.get("temp_c") if event.get("temp_c") is not None else 28.0)
        salinity_ppt = float(
            event.get("salinity_ppt") if event.get("salinity_ppt") is not None else 18.0
        )

        fallback_reasons: list[str] = []
        ood_reasons: list[str] = []

        probe_online = bool(event.get("probe_online", True))
        raw_probe = event.get("do_probe_mg_l")
        if raw_probe is None:
            raw_probe = event.get("do_mg_l")
        sump_online = bool(event.get("sump_online", True))
        raw_sump = event.get("biofilter_sump_do_mg_l")

        selected_tier = "POND_AGE_BASELINE"
        resolved_do: float | None = None
        cache_hit = False

        # Tier 1: Optical DO probe
        if not probe_online or raw_probe is None:
            fallback_reasons.append("OPTICAL_PROBE_OFFLINE")
        elif sensor_age_sec > self.policy.probe_stale_sec:
            fallback_reasons.append("OPTICAL_PROBE_STALE")
        elif not self._is_physical_do(float(raw_probe)):
            fallback_reasons.append("OPTICAL_PROBE_OOD_SPIKE")
            ood_reasons.append(f"RAW_PROBE_OUT_OF_BOUNDS({raw_probe})")
        else:
            resolved_do = float(raw_probe)
            selected_tier = "OPTICAL_PROBE"

        # Tier 2: Biofilter sump sensor
        if resolved_do is None:
            if not sump_online or raw_sump is None:
                fallback_reasons.append("BIOFILTER_SUMP_OFFLINE")
            elif sensor_age_sec > self.policy.sump_stale_sec:
                fallback_reasons.append("BIOFILTER_SUMP_STALE")
            elif not self._is_physical_do(float(raw_sump)):
                fallback_reasons.append("BIOFILTER_SUMP_OOD_SPIKE")
                ood_reasons.append(f"RAW_SUMP_OUT_OF_BOUNDS({raw_sump})")
            else:
                resolved_do = max(
                    0.0, float(raw_sump) - self.policy.sump_return_offset_mg_l
                )
                selected_tier = "BIOFILTER_SUMP"

        # Tier 3: Pond-age historical baseline
        if resolved_do is None:
            resolved_do, cache_hit = self.lookup_pond_age_baseline(
                doc_days=doc_days,
                biomass_kg_m3=biomass_kg_m3,
                temp_c=temp_c,
                config_hash_override=active_hash,
            )
            selected_tier = "POND_AGE_BASELINE"

        # Physical domain OOD checks for salinity & temperature
        if not (self.policy.ood_salinity_min_ppt <= salinity_ppt <= self.policy.ood_salinity_max_ppt):
            ood_reasons.append(f"SALINITY_OOD({salinity_ppt})")
        if not (self.policy.ood_temp_min_c <= temp_c <= self.policy.ood_temp_max_c):
            ood_reasons.append(f"TEMP_OOD({temp_c})")

        # Hypoxia risk logits: [NORMAL, HYPOXIA_WARN, HYPOXIA_CRITICAL]
        warn_gap = self.policy.hypoxia_warn_mg_l - resolved_do
        crit_gap = self.policy.hypoxia_critical_mg_l - resolved_do
        nh3_pressure = max(0.0, nh3_mg_l / max(1e-4, self.policy.nh3_critical_mg_l) - 0.5)

        if ood_reasons:
            # Ambiguous low-magnitude logits reflecting high epistemic uncertainty
            logits = [0.15, 0.20, 0.18]
        else:
            logit_normal = 2.6 - 1.9 * max(0.0, warn_gap) - 1.1 * nh3_pressure
            logit_warn = 0.6 + 1.8 * warn_gap - 0.9 * max(0.0, crit_gap) + 0.6 * nh3_pressure
            logit_critical = -0.8 + 2.6 * crit_gap + 1.4 * nh3_pressure
            logits = [logit_normal, logit_warn, logit_critical]

        uncalibrated = shifted_softmax(logits, temperature=1.0)
        calibrated = shifted_softmax(logits, temperature=self.policy.calibration_temperature)
        energy = helmholtz_free_energy(logits, temperature=1.0)

        if energy > self.policy.ood_energy_threshold:
            ood_reasons.append(f"FREE_ENERGY_EXCEEDED({energy:.4f})")

        is_ood = len(ood_reasons) > 0
        hypoxia_conf = calibrated[1] + calibrated[2]

        if is_ood:
            decision = "OOD_REJECT_MANUAL_CHECK"
        elif resolved_do <= self.policy.hypoxia_critical_mg_l or calibrated[2] >= 0.45:
            decision = "CRITICAL_HYPOXIA_HOLD_FEED"
        elif resolved_do <= self.policy.hypoxia_warn_mg_l or hypoxia_conf >= 0.50:
            decision = "WARN_REDUCE_FEED"
        else:
            decision = "NORMAL"

        return ProbeResolutionResult(
            event_id=event_id,
            config_hash=active_hash,
            resolved_do_mg_l=resolved_do,
            selected_tier=selected_tier,
            fallback_reasons=fallback_reasons,
            is_ood=is_ood,
            ood_reasons=ood_reasons,
            free_energy=energy,
            calibrated_probs=calibrated,
            uncalibrated_probs=uncalibrated,
            hypoxia_confidence=hypoxia_conf,
            hypoxia_decision=decision,
            cache_hit=cache_hit,
        )
