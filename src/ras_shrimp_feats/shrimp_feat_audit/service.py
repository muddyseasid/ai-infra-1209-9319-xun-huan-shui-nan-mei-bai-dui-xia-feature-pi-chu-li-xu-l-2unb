"""SHA-256 hash-chained feature provenance ledger with tamper check & atomic export."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contracts import ChainVerificationReport, ProvenanceEntry

GENESIS_HASH = "0" * 64


class ShrimpFeatAuditService:
    """Appends, verifies, summarizes, and atomically exports feature provenance logs."""

    def __init__(self, active_config_hash: str = "seed-v1") -> None:
        self.active_config_hash = active_config_hash
        self._entries: list[ProvenanceEntry] = []
        self._summary_cache: dict[str, dict[str, Any]] = {}
        self.invalidation_count = 0

    @staticmethod
    def _compute_entry_hash(
        seq: int,
        pond_id: str,
        decision_ts: str,
        contract_version: int,
        config_hash: str,
        selected_tier: str,
        recommended_tier: str,
        blocked_future_count: int,
        payload: dict[str, Any],
        prev_hash: str,
        recorded_at: str,
    ) -> str:
        body = {
            "seq": seq,
            "pond_id": pond_id,
            "decision_ts": decision_ts,
            "contract_version": contract_version,
            "config_hash": config_hash,
            "selected_tier": selected_tier,
            "recommended_tier": recommended_tier,
            "blocked_future_count": blocked_future_count,
            "payload": payload,
            "prev_hash": prev_hash,
            "recorded_at": recorded_at,
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Invalidate cached summary views when contract config_hash changes."""
        if new_config_hash == self.active_config_hash:
            return 0
        evicted = len(self._summary_cache)
        self._summary_cache.clear()
        self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return evicted

    def append_entry(
        self,
        pond_id: str,
        decision_ts: str,
        contract_version: int,
        config_hash: str,
        selected_tier: str,
        recommended_tier: str,
        blocked_future_count: int,
        payload: dict[str, Any],
        recorded_at: str | None = None,
    ) -> ProvenanceEntry:
        """Append a hash-chained provenance record and invalidate active summary cache."""
        if config_hash != self.active_config_hash:
            self.invalidate_cache(config_hash)
        seq = len(self._entries) + 1
        prev_hash = self._entries[-1].entry_hash if self._entries else GENESIS_HASH
        ts_now = recorded_at or datetime.now(timezone.utc).isoformat()
        payload_copy = json.loads(json.dumps(payload, sort_keys=True))
        entry_hash = self._compute_entry_hash(
            seq=seq,
            pond_id=pond_id,
            decision_ts=decision_ts,
            contract_version=contract_version,
            config_hash=config_hash,
            selected_tier=selected_tier,
            recommended_tier=recommended_tier,
            blocked_future_count=blocked_future_count,
            payload=payload_copy,
            prev_hash=prev_hash,
            recorded_at=ts_now,
        )
        entry = ProvenanceEntry(
            seq=seq,
            pond_id=pond_id,
            decision_ts=decision_ts,
            contract_version=contract_version,
            config_hash=config_hash,
            selected_tier=selected_tier,
            recommended_tier=recommended_tier,
            blocked_future_count=blocked_future_count,
            payload=payload_copy,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            recorded_at=ts_now,
        )
        self._entries.append(entry)
        self._summary_cache.pop(config_hash, None)
        return entry

    def get_entries(self) -> list[ProvenanceEntry]:
        """Return shallow list of ledger entries."""
        return list(self._entries)

    def verify_chain(self) -> ChainVerificationReport:
        """Verify every link and SHA-256 digest in the provenance ledger."""
        if not self._entries:
            return ChainVerificationReport(
                valid=True,
                checked_entries=0,
                head_hash=GENESIS_HASH,
            )

        tampered: list[int] = []
        reasons: list[str] = []
        expected_prev = GENESIS_HASH

        for idx, entry in enumerate(self._entries):
            if entry.seq != idx + 1:
                tampered.append(idx)
                reasons.append(f"idx={idx}: sequence discontinuity expected {idx + 1}, got {entry.seq}")
            if entry.prev_hash != expected_prev:
                if idx not in tampered:
                    tampered.append(idx)
                reasons.append(f"idx={idx}: prev_hash mismatch")
            recomputed = self._compute_entry_hash(
                seq=entry.seq,
                pond_id=entry.pond_id,
                decision_ts=entry.decision_ts,
                contract_version=entry.contract_version,
                config_hash=entry.config_hash,
                selected_tier=entry.selected_tier,
                recommended_tier=entry.recommended_tier,
                blocked_future_count=entry.blocked_future_count,
                payload=entry.payload,
                prev_hash=entry.prev_hash,
                recorded_at=entry.recorded_at,
            )
            if recomputed != entry.entry_hash:
                if idx not in tampered:
                    tampered.append(idx)
                reasons.append(f"idx={idx}: entry_hash payload tamper detected")
            expected_prev = entry.entry_hash

        return ChainVerificationReport(
            valid=len(tampered) == 0,
            checked_entries=len(self._entries),
            tampered_indices=tampered,
            failure_reasons=reasons,
            head_hash=self._entries[-1].entry_hash,
        )

    def summarize_for_config(self, config_hash: str | None = None) -> tuple[dict[str, Any], bool]:
        """Build or retrieve cached summary keyed by active config_hash."""
        target_hash = config_hash or self.active_config_hash
        if target_hash != self.active_config_hash:
            self.invalidate_cache(target_hash)
        if target_hash in self._summary_cache:
            return dict(self._summary_cache[target_hash]), True

        matching = [e for e in self._entries if e.config_hash == target_hash]
        tier_counts: dict[str, int] = {}
        blocked_total = 0
        for entry in matching:
            tier_counts[entry.selected_tier] = tier_counts.get(entry.selected_tier, 0) + 1
            blocked_total += entry.blocked_future_count

        verification = self.verify_chain()
        summary = {
            "config_hash": target_hash,
            "total_entries": len(self._entries),
            "matching_config_entries": len(matching),
            "tier_counts": tier_counts,
            "blocked_future_total": blocked_total,
            "chain_valid": verification.valid,
            "head_hash": verification.head_hash,
        }
        self._summary_cache[target_hash] = summary
        return dict(summary), False

    def export_atomic_json(self, output_path: str | Path) -> dict[str, Any]:
        """Atomically export full provenance chain and integrity verification via os.replace."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        verification = self.verify_chain()
        document = {
            "active_config_hash": self.active_config_hash,
            "verification": verification.to_dict(),
            "entries": [entry.to_dict() for entry in self._entries],
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp_audit_", suffix=".json", dir=str(target.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(document, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return {
            "export_path": str(target),
            "entry_count": len(self._entries),
            "chain_valid": verification.valid,
            "head_hash": verification.head_hash,
        }
