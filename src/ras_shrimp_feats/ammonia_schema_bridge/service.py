"""Multi-version TAN/NH3/DO schema bridge with DAG cycle detection and config_hash cache."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from .contracts import (
    BridgeConfig,
    BridgeTransformResult,
    CycleDetectedError,
    DerivedDagError,
)

DEFAULT_SCHEMA_SPECS: dict[str, dict[str, list[str]]] = {
    "v1": {
        "do_mg_l": ["do_pct_sat", "temp_c", "salinity_ppt"],
        "tan_mg_l": ["tan_raw_mg_l"],
        "nh3_unionized_mg_l": ["tan_mg_l", "ph", "temp_c"],
    },
    "v2": {
        "do_mg_l": ["do_probe_mg_l"],
        "tan_mg_l": ["tan_raw_mg_l", "salinity_ppt"],
        "nh3_unionized_mg_l": ["tan_mg_l", "ph", "temp_c"],
        "oxygen_demand_idx": ["do_mg_l", "nh3_unionized_mg_l", "doc_days"],
    },
    "v3": {
        "do_mg_l": ["do_probe_mg_l"],
        "tan_mg_l": ["tan_raw_mg_l", "salinity_ppt"],
        "nh3_unionized_mg_l": ["tan_mg_l", "ph", "temp_c"],
        "oxygen_demand_idx": ["do_mg_l", "nh3_unionized_mg_l", "doc_days"],
        "safe_feed_capacity": ["oxygen_demand_idx", "biomass_kg_m3", "temp_c"],
    },
}


def weiss_do_saturation_mg_l(temp_c: float, salinity_ppt: float) -> float:
    """Compute dissolved oxygen saturation (mg/L) at 1 atm using Benson-Krause/Weiss."""
    t_k = max(273.15, min(318.15, temp_c + 273.15))
    t_scaled = t_k / 100.0
    ln_c = (
        -173.4292
        + 249.6339 * (100.0 / t_k)
        + 143.3483 * math.log(t_scaled)
        - 21.8492 * t_scaled
        + max(0.0, salinity_ppt)
        * (-0.033096 + 0.014259 * t_scaled - 0.0017 * (t_scaled ** 2))
    )
    ml_per_l = math.exp(ln_c)
    return ml_per_l * 1.42905


def compute_unionized_nh3(
    tan_mg_l: float,
    ph: float,
    temp_c: float,
    const_a: float = 0.09018,
    const_b: float = 2729.92,
) -> float:
    """Compute toxic unionized NH3-N (mg/L) via Emerson aqueous ammonia equilibrium."""
    t_kelvin = max(273.15, temp_c + 273.15)
    pka = const_a + const_b / t_kelvin
    exponent = max(-40.0, min(40.0, pka - ph))
    fraction_nh3 = 1.0 / (1.0 + math.pow(10.0, exponent))
    return max(0.0, tan_mg_l) * fraction_nh3


def topological_feature_order(dag_spec: dict[str, list[str]]) -> list[str]:
    """Detect cycles (including self-references) and return topological evaluation order."""
    if not isinstance(dag_spec, dict):
        raise DerivedDagError("dag_spec must be a mapping")

    all_nodes: set[str] = set(dag_spec.keys())
    for deps in dag_spec.values():
        if not isinstance(deps, list):
            raise DerivedDagError("Dependencies for each derived feature must be a list")
        all_nodes.update(deps)

    state: dict[str, int] = {}
    stack: list[str] = []
    order: list[str] = []

    def visit(node: str) -> None:
        node_state = state.get(node, 0)
        if node_state == 1:
            start_idx = stack.index(node)
            raise CycleDetectedError(stack[start_idx:] + [node])
        if node_state == 2:
            return
        state[node] = 1
        stack.append(node)
        for dep in dag_spec.get(node, []):
            visit(dep)
        stack.pop()
        state[node] = 2
        if node in dag_spec:
            order.append(node)

    for key in sorted(all_nodes):
        if state.get(key, 0) == 0:
            visit(key)
    return order


class AmmoniaSchemaBridgeService:
    """Bridges v1/v2/v3 aquaculture water-quality schemas with config_hash caching."""

    def __init__(
        self,
        config: BridgeConfig | None = None,
        schema_specs: dict[str, dict[str, list[str]]] | None = None,
    ) -> None:
        self.config = config or BridgeConfig()
        self.schema_specs = schema_specs or DEFAULT_SCHEMA_SPECS
        self._cache: dict[tuple[str, str, str, str], BridgeTransformResult] = {}
        self.cache_hits = 0
        self.cache_misses = 0
        self.invalidation_count = 0

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Invalidate cached feature frames when active contract config_hash changes."""
        if new_config_hash == self.config.config_hash:
            return 0
        evicted = len(self._cache)
        self._cache.clear()
        self.config = BridgeConfig(
            config_hash=new_config_hash,
            target_schema=self.config.target_schema,
            emerson_const_a=self.config.emerson_const_a,
            emerson_const_b=self.config.emerson_const_b,
            salinity_tan_coeff=self.config.salinity_tan_coeff,
        )
        self.invalidation_count += 1
        return evicted

    def validate_dag(
        self,
        schema_version: str,
        custom_dag: dict[str, list[str]] | None = None,
    ) -> list[str]:
        """Validate derived-feature DAG for cycles and return topological order."""
        spec = custom_dag if custom_dag is not None else self.schema_specs.get(schema_version)
        if spec is None:
            raise DerivedDagError(f"Unsupported schema_version: {schema_version}")
        return topological_feature_order(spec)

    def _event_digest(self, payload: dict[str, Any], doc_days: int, biomass_kg_m3: float) -> str:
        body = {
            "payload": payload,
            "doc_days": doc_days,
            "biomass_kg_m3": biomass_kg_m3,
        }
        raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def bridge_record(
        self,
        record: dict[str, Any],
        source_schema: str = "v2",
        target_schema: str | None = None,
        doc_days: int = 45,
        biomass_kg_m3: float = 5.0,
        custom_dag: dict[str, list[str]] | None = None,
        config_hash_override: str | None = None,
    ) -> BridgeTransformResult:
        """Align legacy v1/v2 or v3 telemetry into target v3 feeding feature contract."""
        effective_hash = config_hash_override or self.config.config_hash
        if effective_hash != self.config.config_hash:
            self.invalidate_cache(effective_hash)

        target = target_schema or self.config.target_schema
        eval_order = self.validate_dag(target, custom_dag=custom_dag)

        digest = self._event_digest(record, doc_days, biomass_kg_m3)
        cache_key = (effective_hash, source_schema, target, digest)
        cached = self._cache.get(cache_key)
        if cached is not None:
            self.cache_hits += 1
            return BridgeTransformResult(
                event_id=cached.event_id,
                source_schema=cached.source_schema,
                target_schema=cached.target_schema,
                config_hash=cached.config_hash,
                do_mg_l=cached.do_mg_l,
                tan_mg_l=cached.tan_mg_l,
                nh3_unionized_mg_l=cached.nh3_unionized_mg_l,
                oxygen_demand_idx=cached.oxygen_demand_idx,
                safe_feed_capacity=cached.safe_feed_capacity,
                evaluation_order=list(cached.evaluation_order),
                cache_hit=True,
                provenance_notes=list(cached.provenance_notes),
            )

        self.cache_misses += 1
        notes: list[str] = []
        event_id = str(record.get("event_id", "unknown-evt"))
        temp_c = float(record.get("temp_c") if record.get("temp_c") is not None else 28.0)
        salinity_ppt = float(
            record.get("salinity_ppt") if record.get("salinity_ppt") is not None else 18.0
        )
        ph = float(record.get("ph") if record.get("ph") is not None else 7.8)
        tan_raw = float(
            record.get("tan_raw_mg_l")
            if record.get("tan_raw_mg_l") is not None
            else (record.get("tan_mg_l") or 0.5)
        )

        do_val: float | None = None
        if record.get("do_probe_mg_l") is not None:
            do_val = float(record["do_probe_mg_l"])
            notes.append("do_from_direct_mg_l")
        elif source_schema == "v1" and record.get("do_pct_sat") is not None:
            pct = float(record["do_pct_sat"])
            sat_mg_l = weiss_do_saturation_mg_l(temp_c, salinity_ppt)
            do_val = (pct / 100.0) * sat_mg_l
            notes.append("do_bridged_from_v1_pct_sat")
        else:
            notes.append("do_missing_awaiting_outage_mux")

        if source_schema == "v1":
            tan_mg_l = max(0.0, tan_raw)
            notes.append("tan_v1_unadjusted")
        else:
            sal_factor = 1.0 + self.config.salinity_tan_coeff * max(0.0, salinity_ppt)
            tan_mg_l = max(0.0, tan_raw) * sal_factor
            notes.append("tan_salinity_adjusted")

        nh3_mg_l = compute_unionized_nh3(
            tan_mg_l=tan_mg_l,
            ph=ph,
            temp_c=temp_c,
            const_a=self.config.emerson_const_a,
            const_b=self.config.emerson_const_b,
        )

        effective_do = do_val if do_val is not None else 5.0
        age_factor = 1.0 + 0.006 * max(0, doc_days)
        oxygen_demand_idx = (nh3_mg_l * 18.0 * age_factor) / max(0.5, effective_do)
        thermal_factor = max(0.4, 1.0 - 0.025 * abs(temp_c - 28.5))
        safe_feed_capacity = max(
            0.0,
            (effective_do / max(1.0, biomass_kg_m3))
            * thermal_factor
            / (1.0 + oxygen_demand_idx),
        )

        result = BridgeTransformResult(
            event_id=event_id,
            source_schema=source_schema,
            target_schema=target,
            config_hash=effective_hash,
            do_mg_l=do_val,
            tan_mg_l=tan_mg_l,
            nh3_unionized_mg_l=nh3_mg_l,
            oxygen_demand_idx=oxygen_demand_idx,
            safe_feed_capacity=safe_feed_capacity,
            evaluation_order=eval_order,
            cache_hit=False,
            provenance_notes=notes,
        )
        self._cache[cache_key] = result
        return result
