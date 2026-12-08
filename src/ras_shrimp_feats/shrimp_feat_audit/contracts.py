"""Typed contracts for SHA-256 hash-chained shrimp feature provenance ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ProvenanceEntry:
    """Single immutable-by-hash entry in the feeding feature provenance chain."""

    seq: int
    pond_id: str
    decision_ts: str
    contract_version: int
    config_hash: str
    selected_tier: str
    recommended_tier: str
    blocked_future_count: int
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize ledger entry to dictionary."""
        return {
            "seq": self.seq,
            "pond_id": self.pond_id,
            "decision_ts": self.decision_ts,
            "contract_version": self.contract_version,
            "config_hash": self.config_hash,
            "selected_tier": self.selected_tier,
            "recommended_tier": self.recommended_tier,
            "blocked_future_count": self.blocked_future_count,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "recorded_at": self.recorded_at,
        }


@dataclass
class ChainVerificationReport:
    """Result of full hash-chain integrity verification."""

    valid: bool
    checked_entries: int
    tampered_indices: list[int] = field(default_factory=list)
    failure_reasons: list[str] = field(default_factory=list)
    head_hash: str = "GENESIS"

    def to_dict(self) -> dict[str, Any]:
        """Serialize verification report."""
        return {
            "valid": self.valid,
            "checked_entries": self.checked_entries,
            "tampered_indices": list(self.tampered_indices),
            "failure_reasons": list(self.failure_reasons),
            "head_hash": self.head_hash,
        }
