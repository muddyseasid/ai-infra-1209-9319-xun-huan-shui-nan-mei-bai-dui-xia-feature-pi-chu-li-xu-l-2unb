"""Unit tests for feed_batch_pack batch invariance and hopper ration conservation."""

from __future__ import annotations

import math
import unittest

from ras_shrimp_feats.feed_batch_pack import (
    BatchPackConfig,
    FeedBatchPackService,
    PondSequenceInput,
    allocate_hopper_rations,
    decimal_softmax_oracle,
    shifted_logsumexp,
)


class TestFeedBatchPack(unittest.TestCase):
    """Tests for batch=1 vs mixed-length padded batch=N invariance and numerical safety."""

    def setUp(self) -> None:
        self.packer = FeedBatchPackService(BatchPackConfig(pad_value=-9999.0))
        self.seq_long = PondSequenceInput(
            pond_id="POND-A",
            doc_days=45,
            biomass_kg_m3=5.2,
            hopper_count=3,
            steps=[
                {"do_mg_l": 6.2, "nh3_mg_l": 0.02, "salinity_ppt": 18.0, "temp_c": 28.4},
                {"do_mg_l": 6.1, "nh3_mg_l": 0.025, "salinity_ppt": 18.1, "temp_c": 28.5},
                {"do_mg_l": 5.95, "nh3_mg_l": 0.028, "salinity_ppt": 18.2, "temp_c": 28.6},
                {"do_mg_l": 5.88, "nh3_mg_l": 0.030, "salinity_ppt": 18.2, "temp_c": 28.6},
            ],
        )
        self.seq_short = PondSequenceInput(
            pond_id="POND-B",
            doc_days=22,
            biomass_kg_m3=3.1,
            hopper_count=2,
            steps=[
                {"do_mg_l": 6.5, "nh3_mg_l": 0.015, "salinity_ppt": 16.5, "temp_c": 28.0},
            ],
        )

    def test_batch_one_matches_mixed_length_padded_batch_within_1e6(self) -> None:
        max_diff = self.packer.max_batch_invariance_diff(
            [self.seq_long, self.seq_short], pad_to_min_len=16
        )
        self.assertLess(max_diff, 1e-6)

    def test_padding_length_and_sentinel_do_not_contaminate_short_sequence(self) -> None:
        single = self.packer.score_packed_batch([self.seq_short], pad_to_min_len=0)[0]
        padded = self.packer.score_packed_batch([self.seq_short], pad_to_min_len=32)[0]
        self.assertEqual(single.recommended_tier, padded.recommended_tier)
        self.assertEqual(single.recommended_ration_g, padded.recommended_ration_g)
        for a, b in zip(single.tier_probs, padded.tier_probs):
            self.assertLess(abs(a - b), 1e-12)

    def test_empty_sequence_triggers_safe_hold_stop(self) -> None:
        empty_seq = PondSequenceInput(
            pond_id="POND-EMPTY",
            doc_days=40,
            biomass_kg_m3=4.0,
            steps=[],
            hopper_count=3,
        )
        frame = self.packer.score_packed_batch([empty_seq])[0]
        self.assertEqual(frame.status_code, "EMPTY_SEQUENCE_HOLD")
        self.assertEqual(frame.recommended_tier, "HOLD_STOP")
        self.assertEqual(frame.recommended_ration_g, 0)
        self.assertEqual(frame.hopper_rations_g, [0, 0, 0])

    def test_shifted_logsumexp_handles_extreme_logits_against_decimal_oracle(self) -> None:
        logits = [500.0, 498.5, -450.0, 499.2]
        lse = shifted_logsumexp(logits)
        self.assertTrue(math.isfinite(lse))
        oracle_probs = decimal_softmax_oracle(logits)
        exps = [math.exp(x - lse) for x in logits]
        for a, b in zip(exps, oracle_probs):
            self.assertLess(abs(a - b), 1e-6)

    def test_largest_remainder_hopper_allocation_conserves_total_grams(self) -> None:
        alloc = allocate_hopper_rations(1000, 3, weights=[0.33, 0.33, 0.34])
        self.assertEqual(sum(alloc), 1000)
        self.assertEqual(len(alloc), 3)

    def test_pack_batch_builds_exact_attention_mask_and_pad_sentinels(self) -> None:
        packed = self.packer.pack_batch([self.seq_long, self.seq_short], pad_to_min_len=6)
        self.assertEqual(packed.max_seq_len, 6)
        self.assertEqual(packed.attention_mask[0], [1, 1, 1, 1, 0, 0])
        self.assertEqual(packed.attention_mask[1], [1, 0, 0, 0, 0, 0])
        self.assertEqual(packed.tensor_3d[1][5], [-9999.0, -9999.0, -9999.0, -9999.0])


if __name__ == "__main__":
    unittest.main()
