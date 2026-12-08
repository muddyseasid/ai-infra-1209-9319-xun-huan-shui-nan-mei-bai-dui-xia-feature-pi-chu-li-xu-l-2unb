"""End-to-end integration tests across CLI, live HTTP API, cache invalidation, and DB fallback."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from ras_shrimp_feats import cli
from ras_shrimp_feats.pipeline import RasFeaturePipeline
from ras_shrimp_feats.server import create_server


class TestEndToEndRasShrimpFeats(unittest.TestCase):
    """Integration tests spanning all 8 modules, CLI subcommands, HTTP routes, and fallbacks."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "e2e_vault.sqlite"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cli_demo_executes_full_pipeline_and_blocks_future_leakage(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["--db", str(self.db_path), "demo"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "demo")
        guard = payload["feature_pipeline"]["stream_guard"]
        self.assertEqual(guard["blocked_future_count"], 1)
        self.assertTrue(payload["feature_pipeline"]["audit_entry"]["chain_valid"])
        self.assertLess(
            payload["feature_pipeline"]["primary_decision"]["batch_invariance_max_diff"],
            1e-6,
        )

    def test_cli_degraded_handles_probe_outage_and_ood_rejection(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["--db", str(self.db_path), "degraded"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "degraded")
        mux_decisions = payload["feature_pipeline"]["probe_mux_decisions"]
        tiers = [d["selected_tier"] for d in mux_decisions]
        self.assertIn("BIOFILTER_SUMP", tiers)
        self.assertIn("POND_AGE_BASELINE", tiers)
        self.assertTrue(any(d["is_ood"] for d in mux_decisions))
        self.assertEqual(
            payload["feature_pipeline"]["primary_decision"]["recommended_tier"],
            "HOLD_STOP",
        )
        drift = payload["drift_evaluation"]
        self.assertEqual(drift["empty_slice_count"], 1)
        self.assertEqual(drift["all_negative_slice_count"], 1)

    def test_contract_publish_propagates_config_hash_and_invalidates_m2_m4_m7(self) -> None:
        pipe = RasFeaturePipeline(db_path=self.db_path)
        initial = pipe.get_active_contract()

        # Populate caches in M2, M4, and M7 under initial config_hash
        pipe.schema_bridge.bridge_record(
            {"event_id": "c1", "do_probe_mg_l": 6.0, "tan_raw_mg_l": 0.6, "ph": 7.8, "temp_c": 28.0},
            source_schema="v2",
        )
        pipe.probe_mux.lookup_pond_age_baseline(46, 4.8, 28.0)
        pipe.audit.summarize_for_config(initial.config_hash)

        pub = pipe.publish_contract(
            updates={"calibration_temperature": 1.75, "hypoxia_warn_mg_l": 5.0},
            expected_version=initial.version,
            updated_by="qa-engineer",
            reason="e2e_propagation_check",
        )
        new_hash = pub["snapshot"]["config_hash"]
        self.assertNotEqual(new_hash, initial.config_hash)
        evicted = pub["broadcast"]["evicted_counts"]
        self.assertEqual(evicted["ammonia_schema_bridge"], 1)
        self.assertEqual(evicted["probe_outage_mux"], 1)
        self.assertEqual(evicted["shrimp_feat_audit"], 1)
        self.assertEqual(pipe.schema_bridge.config.config_hash, new_hash)
        self.assertEqual(pipe.probe_mux.policy.config_hash, new_hash)
        self.assertEqual(pipe.audit.active_config_hash, new_hash)

    def test_live_http_server_healthz_routes_post_and_400_on_malformed_json(self) -> None:
        srv = create_server(host="127.0.0.1", port=0, db_path=str(self.db_path))
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                routes_doc = json.loads(resp.read().decode("utf-8"))
                paths = {r["path"] for r in routes_doc["routes"]}
                self.assertIn("/api/features/frame", paths)

            req_body = json.dumps(
                {
                    "pond_id": "POND-RAS-01",
                    "decision_ts": "2026-11-18T08:30:00+08:00",
                    "doc_days": 46,
                    "biomass_kg_m3": 4.8,
                    "events": [
                        {
                            "event_id": "http-e1",
                            "pond_id": "POND-RAS-01",
                            "event_ts": "2026-11-18T08:20:00+08:00",
                            "do_probe_mg_l": 6.1,
                            "tan_raw_mg_l": 0.6,
                            "ph": 7.8,
                            "temp_c": 28.4,
                            "salinity_ppt": 18.0,
                        }
                    ],
                }
            ).encode("utf-8")
            post_req = urllib.request.Request(
                f"{base}/api/features/frame",
                data=req_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(post_req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                frame_resp = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(frame_resp["pond_id"], "POND-RAS-01")

            bad_req = urllib.request.Request(
                f"{base}/api/features/frame",
                data=b"{not-valid-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(http_err.exception.code, 400)
            err_body = json.loads(http_err.exception.read().decode("utf-8"))
            self.assertEqual(err_body["error"], "BAD_REQUEST")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_http_dag_cycle_endpoint_returns_400_with_cycle_detail(self) -> None:
        srv = create_server(host="127.0.0.1", port=0, db_path=str(self.db_path))
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            body = json.dumps(
                {
                    "schema_version": "v3",
                    "custom_dag": {"a": ["b"], "b": ["a"]},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base}/api/schema/validate-dag",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(http_err.exception.code, 400)
            err_body = json.loads(http_err.exception.read().decode("utf-8"))
            self.assertIn("CYCLE", err_body["detail"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_unwritable_db_parent_blocker_falls_back_cleanly_in_pipeline(self) -> None:
        blocker = Path(self._tmp.name) / "regular_file_blocker"
        blocker.write_text("occupied", encoding="utf-8")
        unwritable_db = blocker / "nested.sqlite"
        pipe = RasFeaturePipeline(db_path=unwritable_db)
        self.assertIn(pipe.vault.storage_mode, {"json_fallback", "memory_fallback"})
        out = pipe.run_sample_scenario("demo")
        self.assertEqual(out["mode"], "demo")
        self.assertTrue(out["feature_pipeline"]["audit_entry"]["chain_valid"])


if __name__ == "__main__":
    unittest.main()
