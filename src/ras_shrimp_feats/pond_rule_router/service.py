"""Per-pond rule rollout routing, mixed-generation instrument detection, and single-version frame pinning."""

from __future__ import annotations

from typing import Any

from ras_shrimp_feats.pond_stream_guard import parse_utc_epoch
from ras_shrimp_feats.ras_feat_vault import ContractSnapshot

from .contracts import (
    FrameRuleResolution,
    GenerationDetection,
    MixedGenerationReport,
    PondRolloutEntry,
    REASON_ACTIVE_DEFAULT,
    REASON_FRAME_OVERRIDE,
    REASON_POND_ROLLOUT,
    REASON_ROLLBACK_PIN,
    REASON_UNKNOWN_POND,
    RolloutPlanError,
    SCHEMA_V1,
    SCHEMA_V2,
    SCHEMA_V3,
    SUPPORTED_SCHEMAS,
)

# Field signatures distinguishing the two physical ammonia meter generations.
# v1 meters report percent DO saturation and pre-salinity TAN; v2+ meters report
# direct mg/L DO probes and salinity alongside raw TAN.
V1_ONLY_FIELDS = frozenset({"do_pct_sat"})
V2_PLUS_FIELDS = frozenset({"do_probe_mg_l", "biofilter_sump_do_mg_l"})
SCHEMA_HINT_FIELD = "schema_version"
SCHEMA_HINT_FIELD_LEGACY = "source_schema"


class PondRuleRouterService:
    """Routes each pond to one rule revision and keeps a feature frame pinned to it."""

    def __init__(
        self,
        rollout_plan: list[PondRolloutEntry] | tuple[PondRolloutEntry, ...] | None = None,
    ) -> None:
        self.rollout_plan: dict[str, PondRolloutEntry] = {}
        for entry in rollout_plan or ():
            if not entry.pond_id:
                raise RolloutPlanError("rollout entry pond_id must be non-empty")
            self.rollout_plan[entry.pond_id] = entry

    # ------------------------------------------------------------------ planning
    @classmethod
    def from_config(cls, plan_cfg: list[dict[str, Any]] | None) -> "PondRuleRouterService":
        """Build router from a JSON-friendly rollout plan list."""
        entries: list[PondRolloutEntry] = []
        for raw in plan_cfg or []:
            entries.append(
                PondRolloutEntry(
                    pond_id=str(raw["pond_id"]),
                    contract_version=int(raw["contract_version"]),
                    reason=str(raw.get("reason") or REASON_POND_ROLLOUT),
                    effective_after_ts=(
                        str(raw["effective_after_ts"])
                        if raw.get("effective_after_ts") is not None
                        else None
                    ),
                )
            )
        return cls(entries)

    def upsert_rollout_entry(self, entry: PondRolloutEntry) -> None:
        """Register or replace a per-pond rollout directive."""
        self.rollout_plan[entry.pond_id] = entry

    def list_rollout_plan(self) -> list[PondRolloutEntry]:
        return [self.rollout_plan[key] for key in sorted(self.rollout_plan)]

    # ------------------------------------------------- mixed-generation detection
    def detect_generation(self, event: dict[str, Any], frame_default_schema: str) -> GenerationDetection:
        """Classify one telemetry event's instrument generation from its physical field shape."""
        event_id = str(event.get("event_id") or "unknown-evt")
        hint = event.get(SCHEMA_HINT_FIELD) or event.get(SCHEMA_HINT_FIELD_LEGACY)
        signals: list[str] = []

        has_v1_field = any(field in event and event[field] is not None for field in V1_ONLY_FIELDS)
        has_v2_field = any(field in event and event[field] is not None for field in V2_PLUS_FIELDS)

        detected: str
        confidence: str
        if has_v1_field and not has_v2_field:
            detected = SCHEMA_V1
            signals.append("v1_field:do_pct_sat")
            confidence = "FIELD_SIGNATURE"
        elif has_v2_field:
            # v2 and v3 share the same physical meter wire format; the contract
            # schema distinguishes them, so fall back to the explicit hint / frame default.
            detected = str(hint) if hint in (SCHEMA_V2, SCHEMA_V3) else frame_default_schema
            signals.append("v2plus_field:do_probe_mg_l")
            if hint in (SCHEMA_V2, SCHEMA_V3):
                signals.append(f"schema_hint:{hint}")
                confidence = "EXPLICIT_HINT"
            else:
                confidence = "FIELD_SIGNATURE_DEFAULT"
        elif hint in SUPPORTED_SCHEMAS:
            detected = str(hint)
            signals.append(f"schema_hint:{hint}")
            confidence = "EXPLICIT_HINT"
        else:
            detected = frame_default_schema
            signals.append("fallback:frame_default")
            confidence = "FRAME_DEFAULT"

        if detected not in SUPPORTED_SCHEMAS:
            detected = frame_default_schema
        return GenerationDetection(
            event_id=event_id,
            detected_schema=detected,
            confidence=confidence,
            signals=signals,
        )

    def classify_stream(
        self,
        events: list[dict[str, Any]],
        frame_default_schema: str,
    ) -> MixedGenerationReport:
        """Classify every event and report whether two meter generations coexist in the frame."""
        default_schema = (
            frame_default_schema if frame_default_schema in SUPPORTED_SCHEMAS else SCHEMA_V3
        )
        report = MixedGenerationReport(frame_default_schema=default_schema)
        counts: dict[str, int] = {}
        for event in events:
            detection = self.detect_generation(event, default_schema)
            report.detections.append(detection)
            counts[detection.detected_schema] = counts.get(detection.detected_schema, 0) + 1
        report.schema_counts = counts
        report.is_mixed = len(counts) > 1
        return report

    @staticmethod
    def resolve_event_schema(
        event: dict[str, Any],
        detection: GenerationDetection,
        frame_default_schema: str,
    ) -> str:
        """Return the per-event source schema so mixed reports bridge each event with its own generation."""
        hint = event.get(SCHEMA_HINT_FIELD) or event.get(SCHEMA_HINT_FIELD_LEGACY)
        if hint in SUPPORTED_SCHEMAS:
            return str(hint)
        return detection.detected_schema or frame_default_schema

    # ------------------------------------------------------------- rule resolution
    def _entry_active(self, entry: PondRolloutEntry, decision_epoch: float) -> bool:
        if entry.effective_after_ts is None:
            return True
        try:
            return parse_utc_epoch(entry.effective_after_ts) <= decision_epoch
        except ValueError:
            return False

    def resolve_frame_rule(
        self,
        pond_id: str,
        decision_ts: str,
        active: ContractSnapshot,
        revisions: list[ContractSnapshot],
        frame_override_version: int | None = None,
    ) -> tuple[ContractSnapshot, FrameRuleResolution]:
        """Select exactly one rule revision for the frame; never blend two revisions inside a frame."""
        decision_epoch = parse_utc_epoch(decision_ts)
        revision_by_version = {snap.version: snap for snap in revisions}
        revision_by_version.setdefault(active.version, active)

        target_version: int
        reason: str
        source: str

        if frame_override_version is not None:
            target_version = int(frame_override_version)
            reason = REASON_FRAME_OVERRIDE
            source = "frame_payload_override"
        else:
            entry = self.rollout_plan.get(pond_id)
            if entry is not None and self._entry_active(entry, decision_epoch):
                target_version = entry.contract_version
                reason = entry.reason or REASON_POND_ROLLOUT
                source = "pond_rollout_plan"
            elif entry is not None:
                # Directive not yet effective: stay on the active revision until the switch time.
                target_version = active.version
                reason = REASON_ACTIVE_DEFAULT
                source = "rollout_pending_effective_time"
            else:
                target_version = active.version
                reason = REASON_UNKNOWN_POND
                source = "active_contract"

        pinned = target_version != active.version
        snapshot = revision_by_version.get(target_version)
        if snapshot is None:
            raise RolloutPlanError(
                f"Rule revision v{target_version} for pond {pond_id} is not present in vault history"
            )

        # A rollback always lands as a fresh monotonic revision; surface that lineage explicitly.
        selection_reason = reason
        if snapshot.notes.lower().startswith("rollback"):
            selection_reason = REASON_ROLLBACK_PIN

        resolution = FrameRuleResolution(
            pond_id=pond_id,
            decision_ts=decision_ts,
            contract_version=snapshot.version,
            config_hash=snapshot.config_hash,
            schema_version=snapshot.schema_version,
            selection_reason=selection_reason,
            rollout_source=source,
            pinned=pinned,
            target_contract_version=target_version,
        )
        return snapshot, resolution
