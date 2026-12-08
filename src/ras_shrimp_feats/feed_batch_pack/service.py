"""Batch-invariant feeding feature packing ensuring batch=1 == mixed padded batch=N."""

from __future__ import annotations

import math
from decimal import Decimal, getcontext
from typing import Any

from .contracts import (
    BatchPackConfig,
    PackedFeedingBatch,
    PondFeatureFrame,
    PondSequenceInput,
)

FEATURE_KEYS: tuple[str, ...] = ("do_mg_l", "nh3_mg_l", "salinity_ppt", "temp_c")


def shifted_logsumexp(logits: list[float]) -> float:
    """Compute numerically stable logsumexp(logits) via max-shift."""
    if not logits:
        return 0.0
    max_val = max(logits)
    return max_val + math.log(sum(math.exp(x - max_val) for x in logits))


def _shifted_softmax(logits: list[float]) -> list[float]:
    if not logits:
        return []
    lse = shifted_logsumexp(logits)
    return [math.exp(x - lse) for x in logits]


def decimal_softmax_oracle(logits: list[float]) -> list[float]:
    """High-precision Decimal softmax reference for parity validation."""
    if not logits:
        return []
    getcontext().prec = 50
    max_d = max(Decimal(str(x)) for x in logits)
    exps = [(Decimal(str(x)) - max_d).exp() for x in logits]
    denom = sum(exps)
    return [float(val / denom) for val in exps]


def allocate_hopper_rations(
    total_grams: int,
    hopper_count: int,
    weights: list[float] | None = None,
) -> list[int]:
    """Allocate integer feed grams across hoppers via largest-remainder conservation."""
    if hopper_count <= 0:
        raise ValueError("hopper_count must be positive")
    if total_grams <= 0:
        return [0] * hopper_count
    raw_weights = list(weights) if weights and len(weights) == hopper_count else [1.0] * hopper_count
    total_w = sum(max(0.0, w) for w in raw_weights)
    if total_w <= 0.0:
        raw_weights = [1.0] * hopper_count
        total_w = float(hopper_count)

    exact = [(total_grams * max(0.0, w)) / total_w for w in raw_weights]
    floors = [int(math.floor(val)) for val in exact]
    remainder = total_grams - sum(floors)
    remainders = sorted(
        [(exact[idx] - floors[idx], -idx, idx) for idx in range(hopper_count)],
        reverse=True,
    )
    for _, _, idx in remainders[:remainder]:
        floors[idx] += 1
    return floors


class FeedBatchPackService:
    """Packs variable-length pond telemetry batches without cross-sample contamination."""

    def __init__(self, config: BatchPackConfig | None = None) -> None:
        self.config = config or BatchPackConfig()

    def _encode_step(self, step: dict[str, Any]) -> list[float]:
        do_val = float(step.get("do_mg_l", self.config.do_center))
        nh3_val = float(step.get("nh3_mg_l", self.config.nh3_center))
        sal_val = float(step.get("salinity_ppt", self.config.salinity_center))
        temp_val = float(step.get("temp_c", self.config.temp_center))
        return [
            (do_val - self.config.do_center) / self.config.do_scale,
            (nh3_val - self.config.nh3_center) / self.config.nh3_scale,
            (sal_val - self.config.salinity_center) / self.config.salinity_scale,
            (temp_val - self.config.temp_center) / self.config.temp_scale,
        ]

    def pack_batch(
        self,
        sequences: list[PondSequenceInput],
        pad_to_min_len: int = 0,
    ) -> PackedFeedingBatch:
        """Pack variable-length pond sequences into padded [B, T_max, 4] + mask."""
        if not sequences:
            return PackedFeedingBatch(
                pond_ids=[],
                max_seq_len=0,
                valid_lengths=[],
                tensor_3d=[],
                attention_mask=[],
            )
        max_len = max([len(seq.steps) for seq in sequences] + [max(0, pad_to_min_len)])
        pad_vec = [self.config.pad_value] * len(FEATURE_KEYS)

        pond_ids: list[str] = []
        valid_lengths: list[int] = []
        tensor_3d: list[list[list[float]]] = []
        attention_mask: list[list[int]] = []

        for seq in sequences:
            pond_ids.append(seq.pond_id)
            valid_len = len(seq.steps)
            valid_lengths.append(valid_len)
            encoded = [self._encode_step(step) for step in seq.steps]
            pad_needed = max_len - valid_len
            tensor_3d.append(encoded + [list(pad_vec) for _ in range(pad_needed)])
            attention_mask.append(([1] * valid_len) + ([0] * pad_needed))

        return PackedFeedingBatch(
            pond_ids=pond_ids,
            max_seq_len=max_len,
            valid_lengths=valid_lengths,
            tensor_3d=tensor_3d,
            attention_mask=attention_mask,
        )

    def score_packed_batch(
        self,
        sequences: list[PondSequenceInput],
        pad_to_min_len: int = 0,
    ) -> list[PondFeatureFrame]:
        """Score packed batch using strict per-sample masked reductions (no cross-batch stats)."""
        packed = self.pack_batch(sequences, pad_to_min_len=pad_to_min_len)
        frames: list[PondFeatureFrame] = []

        for row_idx, seq in enumerate(sequences):
            row_tensor = packed.tensor_3d[row_idx]
            row_mask = packed.attention_mask[row_idx]
            valid_count = sum(row_mask)

            if valid_count == 0:
                frames.append(
                    PondFeatureFrame(
                        pond_id=seq.pond_id,
                        valid_steps=0,
                        masked_mean_features=[0.0, 0.0, 0.0, 0.0],
                        last_valid_features=[0.0, 0.0, 0.0, 0.0],
                        tier_logits=[4.0, 0.0, -2.0, -4.0],
                        tier_probs=_shifted_softmax([4.0, 0.0, -2.0, -4.0]),
                        recommended_tier="HOLD_STOP",
                        recommended_ration_g=0,
                        hopper_rations_g=[0] * max(1, seq.hopper_count),
                        status_code="EMPTY_SEQUENCE_HOLD",
                    )
                )
                continue

            feat_dim = len(FEATURE_KEYS)
            sums = [0.0] * feat_dim
            last_valid = [0.0] * feat_dim
            for t_idx in range(packed.max_seq_len):
                if row_mask[t_idx] == 1:
                    vec = row_tensor[t_idx]
                    for f_idx in range(feat_dim):
                        sums[f_idx] += vec[f_idx]
                    last_valid = list(vec)

            masked_mean = [s / valid_count for s in sums]

            # Combine masked mean (40%) and latest valid step (60%) — zero dependence on pad slots
            do_z = 0.4 * masked_mean[0] + 0.6 * last_valid[0]
            nh3_z = 0.4 * masked_mean[1] + 0.6 * last_valid[1]
            sal_z = 0.4 * masked_mean[2] + 0.6 * last_valid[2]
            temp_z = 0.4 * masked_mean[3] + 0.6 * last_valid[3]

            age_norm = (seq.doc_days - 45.0) / 30.0
            logit_hold = -1.6 * do_z + 2.1 * nh3_z + 0.4 * abs(temp_z) - 0.5
            logit_reduce = -0.6 * do_z + 1.1 * nh3_z + 0.3 * abs(sal_z) + 0.4
            logit_normal = 1.2 * do_z - 1.3 * nh3_z - 0.2 * abs(temp_z) + 1.1
            logit_boost = 1.9 * do_z - 2.0 * nh3_z - 0.3 * age_norm - 0.1

            logits = [logit_hold, logit_reduce, logit_normal, logit_boost]
            probs = _shifted_softmax(logits)
            best_idx = max(range(len(probs)), key=lambda i: probs[i])
            tier = self.config.tier_labels[best_idx]

            base_ration = max(0.0, seq.biomass_kg_m3 * 120.0 * 0.035 * 10.0)
            multiplier = (0.0, 0.5, 1.0, 1.15)[best_idx]
            ration_g = int(round(base_ration * multiplier))
            hoppers = allocate_hopper_rations(ration_g, max(1, seq.hopper_count))

            frames.append(
                PondFeatureFrame(
                    pond_id=seq.pond_id,
                    valid_steps=valid_count,
                    masked_mean_features=masked_mean,
                    last_valid_features=last_valid,
                    tier_logits=logits,
                    tier_probs=probs,
                    recommended_tier=tier,
                    recommended_ration_g=ration_g,
                    hopper_rations_g=hoppers,
                    status_code="OK",
                )
            )

        return frames

    def max_batch_invariance_diff(
        self,
        sequences: list[PondSequenceInput],
        pad_to_min_len: int = 12,
    ) -> float:
        """Compare batch=1 unpadded frames against mixed-length padded batch=N frames."""
        if not sequences:
            return 0.0
        batched = self.score_packed_batch(sequences, pad_to_min_len=pad_to_min_len)
        max_diff = 0.0
        for idx, seq in enumerate(sequences):
            single = self.score_packed_batch([seq], pad_to_min_len=0)[0]
            batched_item = batched[idx]
            for a, b in zip(single.masked_mean_features, batched_item.masked_mean_features):
                max_diff = max(max_diff, abs(a - b))
            for a, b in zip(single.tier_probs, batched_item.tier_probs):
                max_diff = max(max_diff, abs(a - b))
        return max_diff
