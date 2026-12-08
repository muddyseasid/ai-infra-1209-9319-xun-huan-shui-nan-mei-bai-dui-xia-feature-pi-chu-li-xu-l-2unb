"""Unit tests for shrimp_feat_audit SHA-256 hash chain, tamper check, and atomic export."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ras_shrimp_feats.shrimp_feat_audit import ShrimpFeatAuditService


class TestShrimpFeatAudit(unittest.TestCase):
    """Tests for provenance hash chaining, tamper detection, config_hash cache, and atomic export."""

    def setUp(self) -> None:
        self.audit = ShrimpFeatAuditService(active_config_hash="cfg-alpha")

    def _append_sample(self, seq_tag: str, cfg_hash: str = "cfg-alpha") -> None:
        self.audit.append_entry(
            pond_id="POND-RAS-01",
            decision_ts=f"2026-11-18T08:{seq_tag}:00+08:00",
            contract_version=1,
            config_hash=cfg_hash,
            selected_tier="OPTICAL_PROBE",
            recommended_tier="NORMAL_FEED",
            blocked_future_count=1,
            payload={"tag": seq_tag, "do": 6.1},
        )

    def test_empty_chain_verifies_valid_with_genesis_head(self) -> None:
        report = self.audit.verify_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.checked_entries, 0)

    def test_appended_entries_form_verifiable_sha256_chain(self) -> None:
        self._append_sample("10")
        self._append_sample("20")
        self._append_sample("30")
        entries = self.audit.get_entries()
        self.assertEqual(entries[1].prev_hash, entries[0].entry_hash)
        self.assertEqual(entries[2].prev_hash, entries[1].entry_hash)
        report = self.audit.verify_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.checked_entries, 3)

    def test_payload_tamper_is_detected_by_verify_chain(self) -> None:
        self._append_sample("10")
        self._append_sample("20")
        self.audit._entries[0].payload["do"] = 9.99
        report = self.audit.verify_chain()
        self.assertFalse(report.valid)
        self.assertIn(0, report.tampered_indices)

    def test_broken_prev_hash_link_is_detected(self) -> None:
        self._append_sample("10")
        self._append_sample("20")
        self.audit._entries[1].prev_hash = "f" * 64
        report = self.audit.verify_chain()
        self.assertFalse(report.valid)
        self.assertIn(1, report.tampered_indices)

    def test_config_hash_invalidation_clears_cached_summary(self) -> None:
        self._append_sample("10", cfg_hash="cfg-alpha")
        _, hit1 = self.audit.summarize_for_config("cfg-alpha")
        _, hit2 = self.audit.summarize_for_config("cfg-alpha")
        self.assertFalse(hit1)
        self.assertTrue(hit2)

        evicted = self.audit.invalidate_cache("cfg-beta")
        self.assertEqual(evicted, 1)
        summary, hit3 = self.audit.summarize_for_config("cfg-beta")
        self.assertFalse(hit3)
        self.assertEqual(summary["matching_config_entries"], 0)

    def test_atomic_json_export_writes_valid_document_without_temp_leftovers(self) -> None:
        self._append_sample("10")
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "exports" / "audit_chain.json"
            meta = self.audit.export_atomic_json(out_path)
            self.assertTrue(out_path.is_file())
            self.assertTrue(meta["chain_valid"])
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded["entries"]), 1)
            leftovers = [p for p in out_path.parent.iterdir() if p.name.startswith(".tmp_")]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
