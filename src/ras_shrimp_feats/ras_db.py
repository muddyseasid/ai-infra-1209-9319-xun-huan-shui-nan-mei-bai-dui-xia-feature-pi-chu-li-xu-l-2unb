"""SQLite WAL storage backend with BEGIN IMMEDIATE optimistic locking and fallback."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class VaultStorageError(RuntimeError):
    """Raised when contract persistence fails irrecoverably."""


class StaleVersionError(ValueError):
    """Raised when optimistic version check fails against active contract."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"STALE_VERSION_CONFLICT: expected version {expected_version}, "
            f"but active version is {actual_version}"
        )


def canonical_config_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash over contract payload excluding metadata."""
    normalized = {
        k: v
        for k, v in payload.items()
        if k not in {"updated_at", "config_hash", "storage_mode"}
    }
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_write_json(target_path: Path, data: Any) -> Path:
    """Write JSON atomically via temp file + fsync + os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_", suffix=".json", dir=str(target_path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


class RasVaultStore:
    """Versioned contract store backed by SQLite WAL with safe in-memory/JSON fallback."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        raw_path = db_path or os.environ.get("RAS_VAULT_DB", "/tmp/ras_shrimp_vault.sqlite")
        self.db_path = Path(raw_path)
        self._lock = threading.RLock()
        self.storage_mode = "sqlite_wal"
        self.fallback_reason: str | None = None
        self._mem_contracts: dict[str, dict[str, Any]] = {}
        self._mem_revisions: dict[str, list[dict[str, Any]]] = {}
        self._mem_invalidations: list[dict[str, Any]] = []
        self._json_fallback_path: Path | None = None
        self._init_backend()

    def _init_backend(self) -> None:
        try:
            if str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ras_feature_contracts (
                        contract_id TEXT PRIMARY KEY,
                        version INTEGER NOT NULL,
                        schema_version TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        updated_by TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ras_contract_revisions (
                        contract_id TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        schema_version TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        updated_by TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (contract_id, version)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ras_invalidation_events (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        contract_id TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        previous_hash TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        emitted_at TEXT NOT NULL
                    )
                    """
                )
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            self.storage_mode = "memory_fallback"
            self.fallback_reason = f"{type(exc).__name__}: {exc}"
            candidate_json = Path(tempfile.gettempdir()) / f"{self.db_path.stem}_fallback.json"
            try:
                atomic_write_json(candidate_json, {"contracts": {}, "revisions": {}, "invalidations": []})
                self._json_fallback_path = candidate_json
                self.storage_mode = "json_fallback"
            except OSError:
                self._json_fallback_path = None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _flush_json_fallback(self) -> None:
        if self.storage_mode == "json_fallback" and self._json_fallback_path is not None:
            payload = {
                "contracts": self._mem_contracts,
                "revisions": self._mem_revisions,
                "invalidations": self._mem_invalidations,
            }
            try:
                atomic_write_json(self._json_fallback_path, payload)
            except OSError:
                self.storage_mode = "memory_fallback"

    def bootstrap_if_empty(self, seed_contract: dict[str, Any]) -> dict[str, Any]:
        """Insert initial seed contract only when contract_id does not yet exist."""
        contract_id = str(seed_contract["contract_id"])
        existing = self.get_contract(contract_id)
        if existing is not None:
            return existing
        return self.publish_contract(
            contract_id=contract_id,
            payload=seed_contract,
            expected_version=0,
            updated_by=str(seed_contract.get("updated_by", "seed-bootstrap")),
            reason="bootstrap_seed",
        )

    def get_contract(self, contract_id: str) -> dict[str, Any] | None:
        """Fetch active contract snapshot by contract_id."""
        with self._lock:
            if self.storage_mode != "sqlite_wal":
                rec = self._mem_contracts.get(contract_id)
                return dict(rec) if rec is not None else None
            try:
                conn = self._connect()
                try:
                    row = conn.execute(
                        """
                        SELECT contract_id, version, schema_version, config_hash,
                               payload_json, updated_by, updated_at
                        FROM ras_feature_contracts
                        WHERE contract_id = ?
                        """,
                        (contract_id,),
                    ).fetchone()
                finally:
                    conn.close()
                if row is None:
                    return None
                payload = json.loads(row[4])
                payload.update(
                    {
                        "contract_id": row[0],
                        "version": int(row[1]),
                        "schema_version": row[2],
                        "config_hash": row[3],
                        "updated_by": row[5],
                        "updated_at": row[6],
                        "storage_mode": self.storage_mode,
                    }
                )
                return payload
            except (OSError, sqlite3.Error) as exc:
                self.storage_mode = "memory_fallback"
                self.fallback_reason = f"{type(exc).__name__}: {exc}"
                rec = self._mem_contracts.get(contract_id)
                return dict(rec) if rec is not None else None

    def publish_contract(
        self,
        contract_id: str,
        payload: dict[str, Any],
        expected_version: int,
        updated_by: str = "operator",
        reason: str = "contract_publish",
    ) -> dict[str, Any]:
        """Atomically publish next contract revision using BEGIN IMMEDIATE optimistic lock."""
        with self._lock:
            now_iso = _utc_now_iso()
            next_version = expected_version + 1
            clean_payload = dict(payload)
            clean_payload["contract_id"] = contract_id
            clean_payload["version"] = next_version
            clean_payload["schema_version"] = str(clean_payload.get("schema_version", "v3"))
            clean_payload["updated_by"] = updated_by
            cfg_hash = canonical_config_hash(clean_payload)
            clean_payload["config_hash"] = cfg_hash
            clean_payload["updated_at"] = now_iso

            if self.storage_mode != "sqlite_wal":
                current = self._mem_contracts.get(contract_id)
                actual_ver = int(current["version"]) if current else 0
                if actual_ver != expected_version:
                    raise StaleVersionError(expected_version, actual_ver)
                prev_hash = str(current["config_hash"]) if current else "GENESIS"
                clean_payload["storage_mode"] = self.storage_mode
                self._mem_contracts[contract_id] = dict(clean_payload)
                self._mem_revisions.setdefault(contract_id, []).append(dict(clean_payload))
                self._mem_invalidations.append(
                    {
                        "contract_id": contract_id,
                        "version": next_version,
                        "previous_hash": prev_hash,
                        "config_hash": cfg_hash,
                        "reason": reason,
                        "emitted_at": now_iso,
                    }
                )
                self._flush_json_fallback()
                return dict(clean_payload)

            try:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        "SELECT version, config_hash FROM ras_feature_contracts WHERE contract_id = ?",
                        (contract_id,),
                    ).fetchone()
                    actual_ver = int(row[0]) if row else 0
                    prev_hash = str(row[1]) if row else "GENESIS"
                    if actual_ver != expected_version:
                        conn.execute("ROLLBACK")
                        raise StaleVersionError(expected_version, actual_ver)

                    serialized = json.dumps(clean_payload, sort_keys=True)
                    conn.execute(
                        """
                        INSERT INTO ras_feature_contracts (
                            contract_id, version, schema_version, config_hash,
                            payload_json, updated_by, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(contract_id) DO UPDATE SET
                            version = excluded.version,
                            schema_version = excluded.schema_version,
                            config_hash = excluded.config_hash,
                            payload_json = excluded.payload_json,
                            updated_by = excluded.updated_by,
                            updated_at = excluded.updated_at
                        """,
                        (
                            contract_id,
                            next_version,
                            clean_payload["schema_version"],
                            cfg_hash,
                            serialized,
                            updated_by,
                            now_iso,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO ras_contract_revisions (
                            contract_id, version, schema_version, config_hash,
                            payload_json, updated_by, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            contract_id,
                            next_version,
                            clean_payload["schema_version"],
                            cfg_hash,
                            serialized,
                            updated_by,
                            now_iso,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO ras_invalidation_events (
                            contract_id, version, previous_hash, config_hash, reason, emitted_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (contract_id, next_version, prev_hash, cfg_hash, reason, now_iso),
                    )
                    conn.execute("COMMIT")
                    clean_payload["storage_mode"] = self.storage_mode
                    return dict(clean_payload)
                except StaleVersionError:
                    raise
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    conn.close()
            except StaleVersionError:
                raise
            except (OSError, sqlite3.Error) as exc:
                self.storage_mode = "memory_fallback"
                self.fallback_reason = f"{type(exc).__name__}: {exc}"
                return self.publish_contract(
                    contract_id=contract_id,
                    payload=payload,
                    expected_version=expected_version,
                    updated_by=updated_by,
                    reason=reason,
                )

    def rollback_contract(
        self,
        contract_id: str,
        target_version: int,
        expected_version: int,
        updated_by: str = "operator",
    ) -> dict[str, Any]:
        """Publish a new monotonic revision restoring payload from target_version."""
        revisions = self.list_revisions(contract_id)
        target = next((rev for rev in revisions if int(rev["version"]) == target_version), None)
        if target is None:
            raise KeyError(f"Revision {target_version} not found for {contract_id}")
        restored = dict(target)
        restored["notes"] = f"Rollback to version {target_version}"
        return self.publish_contract(
            contract_id=contract_id,
            payload=restored,
            expected_version=expected_version,
            updated_by=updated_by,
            reason=f"rollback_to_v{target_version}",
        )

    def list_revisions(self, contract_id: str) -> list[dict[str, Any]]:
        """List stored revisions ordered ascending by version."""
        with self._lock:
            if self.storage_mode != "sqlite_wal":
                return [dict(item) for item in self._mem_revisions.get(contract_id, [])]
            try:
                conn = self._connect()
                try:
                    rows = conn.execute(
                        """
                        SELECT payload_json, version, config_hash, updated_at
                        FROM ras_contract_revisions
                        WHERE contract_id = ?
                        ORDER BY version ASC
                        """,
                        (contract_id,),
                    ).fetchall()
                finally:
                    conn.close()
                result: list[dict[str, Any]] = []
                for payload_json, ver, cfg_hash, updated_at in rows:
                    item = json.loads(payload_json)
                    item["version"] = int(ver)
                    item["config_hash"] = cfg_hash
                    item["updated_at"] = updated_at
                    result.append(item)
                return result
            except (OSError, sqlite3.Error):
                return [dict(item) for item in self._mem_revisions.get(contract_id, [])]

    def list_invalidations(self) -> list[dict[str, Any]]:
        """Return recorded config_hash invalidation events in chronological order."""
        with self._lock:
            if self.storage_mode != "sqlite_wal":
                return [dict(ev) for ev in self._mem_invalidations]
            try:
                conn = self._connect()
                try:
                    rows = conn.execute(
                        """
                        SELECT contract_id, version, previous_hash, config_hash, reason, emitted_at
                        FROM ras_invalidation_events
                        ORDER BY seq ASC
                        """
                    ).fetchall()
                finally:
                    conn.close()
                return [
                    {
                        "contract_id": r[0],
                        "version": int(r[1]),
                        "previous_hash": r[2],
                        "config_hash": r[3],
                        "reason": r[4],
                        "emitted_at": r[5],
                    }
                    for r in rows
                ]
            except (OSError, sqlite3.Error):
                return [dict(ev) for ev in self._mem_invalidations]
