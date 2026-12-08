"""Contracts for batch-invariant feeding feature frame packing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BatchPackConfig:
    """Locked inference normalization constants and feeding tier labels."""

    pad_value: float = -9999.0
    do_center: float = 5.5
    do_scale: float = 1.5
    nh3_center: float = 0.04
    nh3_scale: float = 0.04
    salinity_center: float = 18.0
    salinity_scale: float = 5.0
    temp_center: float = 28.5
    temp_scale: float = 2.5
    tier_labels: tuple[str, ...] = (
        "HOLD_STOP",
        "REDUCE_50PCT",
        "NORMAL_FEED",
        "BOOST_115PCT",
    )


@dataclass(frozen=True)
class PondSequenceInput:
    """Variable-length water-quality sequence for a single shrimp pond."""

    pond_id: str
    doc_days: int
    biomass_kg_m3: float
    steps: list[dict[str, float]]
    hopper_count: int = 3


@dataclass
class PackedFeedingBatch:
    """Padded [B, T_max, 4] tensor representation with explicit valid-step masks."""

    pond_ids: list[str]
    max_seq_len: int
    valid_lengths: list[int]
    tensor_3d: list[list[list[float]]]
    attention_mask: list[list[int]]


@dataclass
class PondFeatureFrame:
    """Batch-invariant feeding feature frame and tier probabilities for one pond."""

    pond_id: str
    valid_steps: int
    masked_mean_features: list[float]
    last_valid_features: list[float]
    tier_logits: list[float]
    tier_probs: list[float]
    recommended_tier: str
    recommended_ration_g: int
    hopper_rations_g: list[int] = field(default_factory=list)
    status_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        """Serialize feeding feature frame to plain dictionary."""
        return {
            "pond_id": self.pond_id,
            "valid_steps": self.valid_steps,
            "masked_mean_features": [round(x, 6) for x in self.masked_mean_features],
            "last_valid_features": [round(x, 6) for x in self.last_valid_features],
            "tier_logits": [round(x, 6) for x in self.tier_logits],
            "tier_probs": [round(x, 6) for x in self.tier_probs],
            "recommended_tier": self.recommended_tier,
            "recommended_ration_g": self.recommended_ration_g,
            "hopper_rations_g": list(self.hopper_rations_g),
            "status_code": self.status_code,
        }
