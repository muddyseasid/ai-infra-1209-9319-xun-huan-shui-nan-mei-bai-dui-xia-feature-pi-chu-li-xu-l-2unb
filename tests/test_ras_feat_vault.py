"""Unit tests for ras_feat_vault optimistic locking, rollback, and invalidation broadcast."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ras_shrimp_feats.ras_db import StaleVersionError
from ras_shrimp_feats.ras_feat_vault import RasFeatVaultService


class TestRasFeatVault(unittest.TestCase):
    """Tests for SQLite WAL contract publishing, stale-version rejection, and fallback."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "vault.sqlite"
        self.vault = RasFeatVaultService(db_path=self.db_path)
        self.seed = {
            "contract_id": "ras-shrimp-feed-v3",
            "version": 1,
            "schema_version": "v3",
            "calibration_temperature": 1.45,
            "ood_energy_threshold": -1.35,
            "sump_return_offset_mg_l": 0.45,
            "nh3_critical_mg_l": 0.10,
            "hypoxia_warn_mg_l": 4.8,
            "lookback_window_sec": 3600,
            "updated_by": "seed",
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_bootstrap_is_idempotent_and_uses_sqlite_wal(self) -> None:
        snap1 = self.vault.bootstrap(self.seed)
        snap2 = self.vault.bootstrap(self.seed)
        self.assertEqual(snap1.version, 1)
        self.assertEqual(snap1.config_hash, snap2.config_hash)
        self.assertEqual(self.vault.storage_mode, "sqlite_wal")

    def test_stale_expected_version_commit_is_rejected(self) -> None:
        snap1 = self.vault.bootstrap(self.seed)
        self.vault.publish(
            contract_id="ras-shrimp-feed-v3",
            updates={"hypoxia_warn_mg_l": 5.0},
            expected_version=snap1.version,
            updated_by="tech-a",
        )
        with self.assertRaises(StaleVersionError) as ctx:
            self.vault.publish(
                contract_id="ras-shrimp-feed-v3",
                updates={"hypoxia_warn_mg_l": 4.2},
                expected_version=1,
                updated_by="tech-b",
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)
        active = self.vault.get_active("ras-shrimp-feed-v3")
        self.assertIsNotNone(active)
        self.assertEqual(active.hypoxia_warn_mg_l, 5.0)

    def test_publish_broadcasts_new_config_hash_to_listeners(self) -> None:
        snap1 = self.vault.bootstrap(self.seed)
        received: list[tuple[str, int, str]] = []
        self.vault.register_invalidation_listener(
            "downstream_a",
            lambda h, snap: received.append(("a", snap.version, h)) or 3,
        )
        self.vault.register_invalidation_listener(
            "downstream_b",
            lambda h, snap: received.append(("b", snap.version, h)) or 2,
        )
        outcome = self.vault.publish(
            contract_id="ras-shrimp-feed-v3",
            updates={"calibration_temperature": 1.85},
            expected_version=snap1.version,
            updated_by="lead",
            reason="recalibration",
        )
        self.assertEqual(outcome.snapshot.version, 2)
        self.assertNotEqual(outcome.snapshot.config_hash, snap1.config_hash)
        self.assertEqual(outcome.broadcast.evicted_counts, {"downstream_a": 3, "downstream_b": 2})
        self.assertEqual(len(received), 2)

    def test_rollback_advances_monotonic_version_and_restores_parameters(self) -> None:
        snap1 = self.vault.bootstrap(self.seed)
        snap2 = self.vault.publish(
            contract_id="ras-shrimp-feed-v3",
            updates={"hypoxia_warn_mg_l": 5.4, "calibration_temperature": 2.0},
            expected_version=snap1.version,
        ).snapshot
        rb = self.vault.rollback(
            contract_id="ras-shrimp-feed-v3",
            target_version=1,
            expected_version=snap2.version,
            updated_by="ops-lead",
        )
        self.assertEqual(rb.snapshot.version, 3)
        self.assertEqual(rb.snapshot.hypoxia_warn_mg_l, 4.8)
        self.assertEqual(rb.snapshot.calibration_temperature, 1.45)

    def test_revisions_and_invalidations_persist_chronologically(self) -> None:
        snap1 = self.vault.bootstrap(self.seed)
        self.vault.publish(
            contract_id="ras-shrimp-feed-v3",
            updates={"nh3_critical_mg_l": 0.08},
            expected_version=snap1.version,
        )
        revs = self.vault.list_revisions("ras-shrimp-feed-v3")
        invs = self.vault.list_invalidations()
        self.assertEqual([r.version for r in revs], [1, 2])
        self.assertEqual(len(invs), 2)

    def test_unwritable_db_parent_falls_back_gracefully_with_optimistic_lock(self) -> None:
        blocker = Path(self._tmp.name) / "file_blocker"
        blocker.write_text("not-a-directory", encoding="utf-8")
        bad_db = blocker / "nested.sqlite"
        fallback_vault = RasFeatVaultService(db_path=bad_db)
        self.assertIn(fallback_vault.storage_mode, {"json_fallback", "memory_fallback"})
        snap1 = fallback_vault.bootstrap(self.seed)
        with self.assertRaises(StaleVersionError):
            fallback_vault.publish(
                contract_id="ras-shrimp-feed-v3",
                updates={"hypoxia_warn_mg_l": 5.1},
                expected_version=0,
            )
        snap2 = fallback_vault.publish(
            contract_id="ras-shrimp-feed-v3",
            updates={"hypoxia_warn_mg_l": 5.1},
            expected_version=snap1.version,
        ).snapshot
        self.assertEqual(snap2.version, 2)


if __name__ == "__main__":
    unittest.main()
