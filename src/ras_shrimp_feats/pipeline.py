"""End-to-end orchestration pipeline wiring all 8 RAS shrimp feature subsystems."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ras_shrimp_feats.ammonia_schema_bridge import (
    AmmoniaSchemaBridgeService,
    BridgeConfig,
)
from ras_shrimp_feats.dissolved_welford_stat import (
    DissolvedWelfordStatService,
    WelfordConfig,
)
from ras_shrimp_feats.feed_batch_pack import (
    BatchPackConfig,
    FeedBatchPackService,
    PondSequenceInput,
)
from ras_shrimp_feats.pond_stream_guard import (
    GuardPolicy,
    PondStreamGuardService,
    parse_utc_epoch,
)
from ras_shrimp_feats.probe_outage_mux import (
    OutageMuxPolicy,
    PondAgeBaselinePoint,
    ProbeOutageMuxService,
)
from ras_shrimp_feats.ras_drift_eval import RasDriftEvalService
from ras_shrimp_feats.ras_feat_vault import ContractSnapshot, RasFeatVaultService
from ras_shrimp_feats.shrimp_feat_audit import ShrimpFeatAuditService


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_json_if_exists(path: Path) -> dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


class RasFeaturePipeline:
    """DAG orchestrator across stream guard, schema bridge, Welford, outage mux, packing, vault, audit, and drift eval."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        seed_path: str | Path | None = None,
    ) -> None:
        root = _default_project_root()
        p_path = Path(
            policy_path or os.environ.get("RAS_POLICY_PATH") or (root / "configs/ras_shrimp_policy.json")
        )
        s_path = Path(
            seed_path or os.environ.get("RAS_SEED_PATH") or (root / "configs/ras_shrimp_seed.json")
        )
        self.policy_cfg = _load_json_if_exists(p_path)
        self.seed_cfg = _load_json_if_exists(s_path)
        self.root_dir = root

        # M6: Contract Vault
        self.vault = RasFeatVaultService(db_path=db_path)
        seed_contract = self.seed_cfg.get("initial_contract") or {
            "contract_id": "ras-shrimp-feed-v3",
            "version": 1,
            "schema_version": "v3",
            "calibration_temperature": 1.45,
            "ood_energy_threshold": -1.35,
            "sump_return_offset_mg_l": 0.45,
            "nh3_critical_mg_l": 0.1,
            "hypoxia_warn_mg_l": 4.8,
            "lookback_window_sec": 3600,
            "updated_by": "seed-bootstrap",
            "notes": "Default RAS feeding contract",
        }
        self.contract_id = str(seed_contract["contract_id"])
        active = self.vault.bootstrap(seed_contract)

        # M1: Point-in-time stream guard
        self.stream_guard = PondStreamGuardService(
            policy=GuardPolicy(
                lookback_window_sec=int(
                    self.policy_cfg.get("lookback_window_sec", active.lookback_window_sec)
                ),
                late_tolerance_sec=int(self.policy_cfg.get("late_tolerance_sec", 300)),
            )
        )

        # M2: Multi-version ammonia/DO schema bridge
        amm_cfg = self.policy_cfg.get("ammonia_thresholds", {})
        self.schema_bridge = AmmoniaSchemaBridgeService(
            config=BridgeConfig(
                config_hash=active.config_hash,
                target_schema=active.schema_version,
                emerson_const_a=float(amm_cfg.get("emerson_const_a", 0.09018)),
                emerson_const_b=float(amm_cfg.get("emerson_const_b", 2729.92)),
            ),
            schema_specs=self.policy_cfg.get("derived_feature_specs"),
        )

        # M3: Welford statistics
        welf_cfg = self.policy_cfg.get("welford_policy", {})
        self.welford = DissolvedWelfordStatService(
            config=WelfordConfig(
                variance_eps=float(welf_cfg.get("variance_eps", 1e-8)),
                min_samples_for_zscore=int(welf_cfg.get("min_samples_for_zscore", 2)),
                drift_z_alert=float(welf_cfg.get("drift_z_alert", 3.0)),
            )
        )

        # M4: 3-tier DO probe outage multiplexer
        raw_curve = [
            PondAgeBaselinePoint(
                doc_day=int(pt["doc_day"]),
                base_do_mg_l=float(pt["base_do_mg_l"]),
                biomass_factor=float(pt["biomass_factor"]),
                temp_coeff=float(pt["temp_coeff"]),
            )
            for pt in self.seed_cfg.get("pond_age_do_baselines", [])
        ]
        self.probe_mux = ProbeOutageMuxService(
            policy=self._build_mux_policy(active),
            baseline_curve=raw_curve or None,
        )

        # M5: Batch-invariant feature packing
        self.batch_pack = FeedBatchPackService(config=BatchPackConfig())

        # M7: Provenance ledger
        self.audit = ShrimpFeatAuditService(active_config_hash=active.config_hash)

        # M8: Drift & outage-coverage evaluation
        self.drift_eval = RasDriftEvalService(decision_threshold=0.5)

        # Wire config_hash invalidation propagation from M6 -> M2, M4, M7
        self.vault.register_invalidation_listener(
            "ammonia_schema_bridge",
            lambda new_hash, snap: self.schema_bridge.invalidate_cache(new_hash),
        )
        self.vault.register_invalidation_listener(
            "probe_outage_mux",
            lambda new_hash, snap: self.probe_mux.invalidate_cache(
                new_hash, updated_policy=self._build_mux_policy(snap)
            ),
        )
        self.vault.register_invalidation_listener(
            "shrimp_feat_audit",
            lambda new_hash, snap: self.audit.invalidate_cache(new_hash),
        )

    def _build_mux_policy(self, snap: ContractSnapshot) -> OutageMuxPolicy:
        do_cfg = self.policy_cfg.get("dissolved_oxygen_policy", {})
        return OutageMuxPolicy(
            config_hash=snap.config_hash,
            probe_stale_sec=int(do_cfg.get("probe_stale_sec", 180)),
            sump_stale_sec=int(do_cfg.get("sump_stale_sec", 300)),
            sump_return_offset_mg_l=snap.sump_return_offset_mg_l,
            hypoxia_warn_mg_l=snap.hypoxia_warn_mg_l,
            hypoxia_critical_mg_l=float(do_cfg.get("hypoxia_critical_mg_l", 3.5)),
            nh3_critical_mg_l=snap.nh3_critical_mg_l,
            ood_do_min_mg_l=float(do_cfg.get("ood_do_min_mg_l", 0.0)),
            ood_do_max_mg_l=float(do_cfg.get("ood_do_max_mg_l", 22.0)),
            ood_salinity_min_ppt=float(do_cfg.get("ood_salinity_min_ppt", 0.5)),
            ood_salinity_max_ppt=float(do_cfg.get("ood_salinity_max_ppt", 45.0)),
            ood_energy_threshold=snap.ood_energy_threshold,
            calibration_temperature=snap.calibration_temperature,
        )

    def get_active_contract(self) -> ContractSnapshot:
        """Return currently active contract snapshot."""
        snap = self.vault.get_active(self.contract_id)
        if snap is None:
            raise RuntimeError(f"Active contract {self.contract_id} missing")
        return snap

    def publish_contract(
        self,
        updates: dict[str, Any],
        expected_version: int,
        updated_by: str = "operator",
        reason: str = "contract_publish",
    ) -> dict[str, Any]:
        """Publish new contract version and propagate config_hash invalidation."""
        outcome = self.vault.publish(
            contract_id=self.contract_id,
            updates=updates,
            expected_version=expected_version,
            updated_by=updated_by,
            reason=reason,
        )
        return outcome.to_dict()

    def rollback_contract(
        self,
        target_version: int,
        expected_version: int,
        updated_by: str = "operator",
    ) -> dict[str, Any]:
        """Roll back contract to target_version and invalidate downstream caches."""
        outcome = self.vault.rollback(
            contract_id=self.contract_id,
            target_version=target_version,
            expected_version=expected_version,
            updated_by=updated_by,
        )
        return outcome.to_dict()

    def build_feeding_frame(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Execute full M1->M2->M3->M4->M5->M7 feature frame pipeline for a pond."""
        active = self.get_active_contract()
        pond_id = str(payload.get("pond_id") or "")
        decision_ts = str(payload.get("decision_ts") or "")
        if not pond_id or not decision_ts:
            raise ValueError("pond_id and decision_ts are required")
        events = list(payload.get("events") or [])
        doc_days = int(payload.get("doc_days") or 45)
        biomass_kg_m3 = float(payload.get("biomass_kg_m3") or 5.0)
        source_schema = str(payload.get("source_schema") or "v2")
        target_schema = str(payload.get("target_schema") or active.schema_version)

        # M1: Point-in-time causality filter
        guard_res = self.stream_guard.filter_stream(
            pond_id=pond_id,
            decision_ts=decision_ts,
            events=events,
            lookback_window_sec=active.lookback_window_sec,
        )
        decision_epoch = parse_utc_epoch(decision_ts)

        # M2 + M4: Bridge schema & resolve DO outages per accepted event
        bridged_records: list[dict[str, Any]] = []
        mux_decisions: list[dict[str, Any]] = []
        packed_steps: list[dict[str, float]] = []

        for sample in guard_res.accepted:
            bridged = self.schema_bridge.bridge_record(
                record=sample.payload,
                source_schema=source_schema,
                target_schema=target_schema,
                doc_days=doc_days,
                biomass_kg_m3=biomass_kg_m3,
                config_hash_override=active.config_hash,
            )
            sensor_age = max(0.0, decision_epoch - sample.event_epoch_sec)
            mux_input = dict(sample.payload)
            if bridged.do_mg_l is not None and mux_input.get("do_probe_mg_l") is None:
                mux_input["do_probe_mg_l"] = bridged.do_mg_l

            mux_res = self.probe_mux.resolve_probe(
                event=mux_input,
                doc_days=doc_days,
                biomass_kg_m3=biomass_kg_m3,
                nh3_mg_l=bridged.nh3_unionized_mg_l,
                sensor_age_sec=sensor_age,
                config_hash_override=active.config_hash,
            )

            bridged_dict = bridged.to_dict()
            bridged_dict["resolved_do_mg_l"] = mux_res.resolved_do_mg_l
            bridged_dict["salinity_ppt"] = float(sample.payload.get("salinity_ppt") or 18.0)
            bridged_dict["temp_c"] = float(sample.payload.get("temp_c") or 28.0)
            bridged_dict["do_mg_l"] = mux_res.resolved_do_mg_l
            bridged_records.append(bridged_dict)
            mux_decisions.append(mux_res.to_dict())
            packed_steps.append(
                {
                    "do_mg_l": mux_res.resolved_do_mg_l,
                    "nh3_mg_l": bridged.nh3_unionized_mg_l,
                    "salinity_ppt": float(sample.payload.get("salinity_ppt") or 18.0),
                    "temp_c": float(sample.payload.get("temp_c") or 28.0),
                }
            )

        # M3: Welford statistics over accepted historical samples
        welford_report = self.welford.evaluate_pond_channels(pond_id, bridged_records)

        # M5: Batch-invariant packing & feeding intensity scoring
        pond_profile = self.seed_cfg.get("pond_profiles", {}).get(pond_id, {})
        hopper_count = int(payload.get("hopper_count") or pond_profile.get("hopper_count", 3))
        primary_seq = PondSequenceInput(
            pond_id=pond_id,
            doc_days=doc_days,
            biomass_kg_m3=biomass_kg_m3,
            steps=packed_steps,
            hopper_count=hopper_count,
        )
        extra_seqs = [
            PondSequenceInput(
                pond_id=str(item["pond_id"]),
                doc_days=int(item.get("doc_days", 45)),
                biomass_kg_m3=float(item.get("biomass_kg_m3", 5.0)),
                steps=list(item.get("steps") or []),
                hopper_count=int(item.get("hopper_count", 3)),
            )
            for item in payload.get("batch_sequences", [])
            if str(item.get("pond_id")) != pond_id
        ]
        all_seqs = [primary_seq] + extra_seqs
        frames = self.batch_pack.score_packed_batch(all_seqs)
        primary_frame = frames[0]
        batch_diff = self.batch_pack.max_batch_invariance_diff(all_seqs)

        # Determine final outage tier & safety override when latest sample is OOD
        latest_mux = mux_decisions[-1] if mux_decisions else None
        selected_tier = (
            str(latest_mux["selected_tier"]) if latest_mux else "POND_AGE_BASELINE"
        )
        rec_tier = primary_frame.recommended_tier
        if latest_mux and latest_mux["is_ood"]:
            rec_tier = "HOLD_STOP"

        # M7: Append provenance entry to SHA-256 ledger
        audit_entry = self.audit.append_entry(
            pond_id=pond_id,
            decision_ts=decision_ts,
            contract_version=active.version,
            config_hash=active.config_hash,
            selected_tier=selected_tier,
            recommended_tier=rec_tier,
            blocked_future_count=guard_res.blocked_future_count,
            payload={
                "accepted_ids": [s.event_id for s in guard_res.accepted],
                "latest_mux": latest_mux,
                "recommended_ration_g": primary_frame.recommended_ration_g,
            },
        )
        verification = self.audit.verify_chain()

        return {
            "contract": active.to_dict(),
            "pond_id": pond_id,
            "decision_ts": decision_ts,
            "stream_guard": guard_res.to_dict(),
            "bridged_records": bridged_records,
            "welford_stats": welford_report.to_dict(),
            "probe_mux_decisions": mux_decisions,
            "feeding_frames": [f.to_dict() for f in frames],
            "primary_decision": {
                "selected_tier": selected_tier,
                "recommended_tier": rec_tier,
                "batch_invariance_max_diff": batch_diff,
            },
            "audit_entry": {
                "seq": audit_entry.seq,
                "entry_hash": audit_entry.entry_hash,
                "prev_hash": audit_entry.prev_hash,
                "chain_valid": verification.valid,
            },
        }

    def evaluate_drift(self, bench_payload: dict[str, Any]) -> dict[str, Any]:
        """Run M8 offline drift & outage-coverage evaluation."""
        return self.drift_eval.evaluate_benchmark(bench_payload).to_dict()

    def run_sample_scenario(self, mode: str = "demo") -> dict[str, Any]:
        """Execute normal ('demo') or dirty/outage ('degraded') sample scenario plus drift eval."""
        sample_name = (
            "pond_telemetry_normal.json"
            if mode == "demo"
            else "pond_telemetry_degraded.json"
        )
        sample_path = self.root_dir / "sample_data" / sample_name
        bench_path = self.root_dir / "sample_data" / "ras_eval_bench.json"
        payload = json.loads(sample_path.read_text(encoding="utf-8"))
        bench = json.loads(bench_path.read_text(encoding="utf-8"))

        frame_result = self.build_feeding_frame(payload)
        drift_result = self.evaluate_drift(bench)
        return {
            "mode": mode,
            "scenario": payload.get("scenario"),
            "feature_pipeline": frame_result,
            "drift_evaluation": drift_result,
        }
