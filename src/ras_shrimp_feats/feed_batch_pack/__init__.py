"""Batch-invariant feeding feature frame packing and scoring."""

from .contracts import (
    BatchPackConfig,
    PackedFeedingBatch,
    PondFeatureFrame,
    PondSequenceInput,
)
from .service import (
    FeedBatchPackService,
    allocate_hopper_rations,
    decimal_softmax_oracle,
    shifted_logsumexp,
)

__all__ = [
    "BatchPackConfig",
    "FeedBatchPackService",
    "PackedFeedingBatch",
    "PondFeatureFrame",
    "PondSequenceInput",
    "allocate_hopper_rations",
    "decimal_softmax_oracle",
    "shifted_logsumexp",
]
