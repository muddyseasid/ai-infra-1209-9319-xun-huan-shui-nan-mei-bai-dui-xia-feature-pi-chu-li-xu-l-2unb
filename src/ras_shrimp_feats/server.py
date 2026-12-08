"""Standard-library HTTP JSON API server for RAS shrimp feeding feature service."""

from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from ras_shrimp_feats.ammonia_schema_bridge import DerivedDagError
from ras_shrimp_feats.pipeline import RasFeaturePipeline
from ras_shrimp_feats.pond_rule_router import RolloutPlanError
from ras_shrimp_feats.ras_db import StaleVersionError

ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness and storage health probe"},
    {"method": "GET", "path": "/routes", "summary": "List available HTTP endpoints"},
    {"method": "GET", "path": "/api/contracts/active", "summary": "Inspect active contract snapshot"},
    {"method": "GET", "path": "/api/audit/verify", "summary": "Verify SHA-256 provenance ledger"},
    {"method": "POST", "path": "/api/features/frame", "summary": "Build feeding feature frame"},
    {"method": "POST", "path": "/api/contracts/publish", "summary": "Publish contract with optimistic lock"},
    {"method": "POST", "path": "/api/contracts/rollback", "summary": "Rollback contract to target version"},
    {"method": "POST", "path": "/api/schema/validate-dag", "summary": "Validate derived-feature DAG"},
    {"method": "POST", "path": "/api/eval/drift", "summary": "Evaluate PSI drift and slice coverage"},
    {"method": "GET", "path": "/api/ponds/rollout-plan", "summary": "List per-pond rule revision rollout directives"},
    {"method": "POST", "path": "/api/ponds/rollout-plan", "summary": "Schedule when a pond switches rule revision"},
    {"method": "GET", "path": "/api/features/frame-budget", "summary": "Single-core P99 latency / peak-memory 1.2x budget report"},
]


class RasHttpServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying a shared RasFeaturePipeline instance."""

    def __init__(
        self,
        server_address: tuple[str, int],
        pipeline: RasFeaturePipeline,
    ) -> None:
        self.pipeline = pipeline
        super().__init__(server_address, RasRequestHandler)


class RasRequestHandler(BaseHTTPRequestHandler):
    """JSON request dispatcher with explicit HTTP 400/409/404 responses."""

    server: RasHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ValueError("Missing Content-Length header")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length <= 0 or length > 2_000_000:
            raise ValueError("Request body length out of allowed range")
        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Malformed JSON payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        pipe = self.server.pipeline

        if path == "/healthz":
            snap = pipe.get_active_contract()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "ras-shrimp-feats",
                    "storage_mode": pipe.vault.storage_mode,
                    "contract_version": snap.version,
                    "config_hash": snap.config_hash,
                },
            )
            return

        if path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
            return

        if path == "/api/contracts/active":
            snap = pipe.get_active_contract()
            self._send_json(
                HTTPStatus.OK,
                {
                    "contract": snap.to_dict(),
                    "invalidations": pipe.vault.list_invalidations(),
                },
            )
            return

        if path == "/api/audit/verify":
            report = pipe.audit.verify_chain()
            self._send_json(HTTPStatus.OK, report.to_dict())
            return

        if path == "/api/ponds/rollout-plan":
            self._send_json(
                HTTPStatus.OK,
                {"rollout_plan": pipe.get_pond_rollout_plan()},
            )
            return

        if path == "/api/features/frame-budget":
            self._send_json(HTTPStatus.OK, pipe.frame_budget_report())
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        pipe = self.server.pipeline

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "BAD_REQUEST", "detail": str(exc)},
            )
            return

        try:
            if path == "/api/features/frame":
                result = pipe.build_feeding_frame(body)
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/contracts/publish":
                if "expected_version" not in body:
                    raise ValueError("expected_version is required")
                updates = body.get("updates")
                if not isinstance(updates, dict):
                    raise ValueError("updates must be a JSON object")
                result = pipe.publish_contract(
                    updates=updates,
                    expected_version=int(body["expected_version"]),
                    updated_by=str(body.get("updated_by", "http-operator")),
                    reason=str(body.get("reason", "http_publish")),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/contracts/rollback":
                if "target_version" not in body or "expected_version" not in body:
                    raise ValueError("target_version and expected_version are required")
                result = pipe.rollback_contract(
                    target_version=int(body["target_version"]),
                    expected_version=int(body["expected_version"]),
                    updated_by=str(body.get("updated_by", "http-operator")),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/schema/validate-dag":
                schema_ver = str(body.get("schema_version") or "v3")
                custom_dag = body.get("custom_dag")
                order = pipe.schema_bridge.validate_dag(schema_ver, custom_dag=custom_dag)
                self._send_json(
                    HTTPStatus.OK,
                    {"valid": True, "schema_version": schema_ver, "evaluation_order": order},
                )
                return

            if path == "/api/eval/drift":
                result = pipe.evaluate_drift(body)
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/ponds/rollout-plan":
                if "pond_id" not in body or "contract_version" not in body:
                    raise ValueError("pond_id and contract_version are required")
                entry = pipe.set_pond_rollout_entry(
                    pond_id=str(body["pond_id"]),
                    contract_version=int(body["contract_version"]),
                    reason=str(body.get("reason") or "POND_ROLLOUT_PLAN"),
                    effective_after_ts=(
                        str(body["effective_after_ts"])
                        if body.get("effective_after_ts") is not None
                        else None
                    ),
                )
                self._send_json(HTTPStatus.OK, {"rollout_entry": entry})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})
        except StaleVersionError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "STALE_VERSION_CONFLICT",
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                    "detail": str(exc),
                },
            )
        except RolloutPlanError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "ROLLOUT_PLAN_INVALID", "detail": str(exc)},
            )
        except (DerivedDagError, ValueError, TypeError, KeyError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "BAD_REQUEST", "detail": str(exc)},
            )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | None = None,
) -> RasHttpServer:
    """Instantiate configured RasHttpServer without blocking."""
    pipeline = RasFeaturePipeline(db_path=db_path)
    return RasHttpServer((host, port), pipeline)


def main(argv: list[str] | None = None) -> int:
    """Start HTTP API server until interrupted."""
    parser = argparse.ArgumentParser(description="RAS Shrimp Feature HTTP API Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=None)
    args = parser.parse_args(argv)

    srv = create_server(host=args.host, port=args.port, db_path=args.db)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
