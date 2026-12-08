"""Optimistic-locked RAS feature contract vault with config_hash invalidation broadcast."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ras_shrimp_feats.ras_db import RasVaultStore, StaleVersionError

from .contracts import ContractSnapshot, InvalidationBroadcast, PublishOutcome

InvalidationCallback = Callable[[str, ContractSnapshot], int]


class RasFeatVaultService:
    """Manages versioned feature contracts with BEGIN IMMEDIATE optimistic locking."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.store = RasVaultStore(db_path=db_path)
        self._listeners: dict[str, InvalidationCallback] = {}

    @property
    def storage_mode(self) -> str:
        """Return active storage mode (sqlite_wal, json_fallback, memory_fallback)."""
        return self.store.storage_mode

    @property
    def fallback_reason(self) -> str | None:
        """Return reason when SQLite WAL fell back to JSON/memory storage."""
        return self.store.fallback_reason

    def register_invalidation_listener(
        self,
        module_name: str,
        callback: InvalidationCallback,
    ) -> None:
        """Register a downstream cache-invalidation callback keyed by module name."""
        if not module_name:
            raise ValueError("module_name must be non-empty")
        self._listeners[module_name] = callback

    def _to_snapshot(self, raw: dict[str, Any]) -> ContractSnapshot:
        return ContractSnapshot(
            contract_id=str(raw["contract_id"]),
            version=int(raw["version"]),
            schema_version=str(raw.get("schema_version", "v3")),
            config_hash=str(raw["config_hash"]),
            calibration_temperature=float(raw.get("calibration_temperature", 1.45)),
            ood_energy_threshold=float(raw.get("ood_energy_threshold", -1.35)),
            sump_return_offset_mg_l=float(raw.get("sump_return_offset_mg_l", 0.45)),
            nh3_critical_mg_l=float(raw.get("nh3_critical_mg_l", 0.1)),
            hypoxia_warn_mg_l=float(raw.get("hypoxia_warn_mg_l", 4.8)),
            lookback_window_sec=int(raw.get("lookback_window_sec", 3600)),
            updated_by=str(raw.get("updated_by", "unknown")),
            updated_at=str(raw.get("updated_at", "")),
            storage_mode=str(raw.get("storage_mode", self.store.storage_mode)),
            notes=str(raw.get("notes", "")),
        )

    def _broadcast(
        self,
        snapshot: ContractSnapshot,
        previous_hash: str,
        reason: str,
    ) -> InvalidationBroadcast:
        notified: list[str] = []
        evicted: dict[str, int] = {}
        for mod_name, callback in sorted(self._listeners.items()):
            count = int(callback(snapshot.config_hash, snapshot))
            notified.append(mod_name)
            evicted[mod_name] = count
        return InvalidationBroadcast(
            contract_id=snapshot.contract_id,
            version=snapshot.version,
            previous_hash=previous_hash,
            new_config_hash=snapshot.config_hash,
            reason=reason,
            notified_modules=notified,
            evicted_counts=evicted,
        )

    def bootstrap(self, seed_contract: dict[str, Any]) -> ContractSnapshot:
        """Ensure initial seed contract exists and return active snapshot."""
        raw = self.store.bootstrap_if_empty(seed_contract)
        return self._to_snapshot(raw)

    def get_active(self, contract_id: str) -> ContractSnapshot | None:
        """Fetch currently active contract revision."""
        raw = self.store.get_contract(contract_id)
        return self._to_snapshot(raw) if raw is not None else None

    def publish(
        self,
        contract_id: str,
        updates: dict[str, Any],
        expected_version: int,
        updated_by: str = "operator",
        reason: str = "contract_publish",
    ) -> PublishOutcome:
        """Publish new contract version with optimistic lock and downstream broadcast."""
        current = self.store.get_contract(contract_id)
        prev_hash = str(current["config_hash"]) if current else "GENESIS"
        merged = dict(current) if current else {}
        merged.update(updates)
        merged["contract_id"] = contract_id
        merged["updated_by"] = updated_by

        try:
            saved = self.store.publish_contract(
                contract_id=contract_id,
                payload=merged,
                expected_version=expected_version,
                updated_by=updated_by,
                reason=reason,
            )
        except StaleVersionError:
            raise

        snapshot = self._to_snapshot(saved)
        broadcast = self._broadcast(snapshot, prev_hash, reason)
        return PublishOutcome(snapshot=snapshot, broadcast=broadcast)

    def rollback(
        self,
        contract_id: str,
        target_version: int,
        expected_version: int,
        updated_by: str = "operator",
    ) -> PublishOutcome:
        """Roll back contract to target_version while advancing monotonic version."""
        current = self.store.get_contract(contract_id)
        prev_hash = str(current["config_hash"]) if current else "GENESIS"
        saved = self.store.rollback_contract(
            contract_id=contract_id,
            target_version=target_version,
            expected_version=expected_version,
            updated_by=updated_by,
        )
        snapshot = self._to_snapshot(saved)
        broadcast = self._broadcast(
            snapshot,
            prev_hash,
            f"rollback_to_v{target_version}",
        )
        return PublishOutcome(snapshot=snapshot, broadcast=broadcast)

    def list_revisions(self, contract_id: str) -> list[ContractSnapshot]:
        """Return historical contract revisions ordered by version."""
        return [self._to_snapshot(item) for item in self.store.list_revisions(contract_id)]

    def list_invalidations(self) -> list[dict[str, Any]]:
        """Return persisted invalidation broadcast records."""
        return self.store.list_invalidations()
