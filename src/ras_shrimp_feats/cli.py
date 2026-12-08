"""Command-line interface for the RAS shrimp feeding feature bridge & fallback engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ras_shrimp_feats.pipeline import RasFeaturePipeline
from ras_shrimp_feats.ras_db import StaleVersionError


def _load_json_arg(file_path: str) -> dict[str, Any]:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input JSON file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with domain subcommands."""
    parser = argparse.ArgumentParser(
        prog="ras-shrimp-feats",
        description="RAS Litopenaeus vannamei feature bridge & DO probe outage fallback CLI",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite vault path (defaults to RAS_VAULT_DB)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run normal morning feeding feature scenario + drift eval")
    sub.add_parser("degraded", help="Run degraded DO probe outage & future-leakage scenario")

    p_frame = sub.add_parser("build-frame", help="Build feeding feature frame from JSON input")
    p_frame.add_argument("--input", required=True, help="Path to pond telemetry JSON payload")

    p_pub = sub.add_parser("publish-contract", help="Publish new contract version")
    p_pub.add_argument("--expected-version", type=int, required=True)
    p_pub.add_argument("--calibration-temp", type=float, default=None)
    p_pub.add_argument("--ood-threshold", type=float, default=None)
    p_pub.add_argument("--hypoxia-warn", type=float, default=None)
    p_pub.add_argument("--updated-by", default="cli-operator")
    p_pub.add_argument("--reason", default="cli_contract_publish")

    p_rb = sub.add_parser("rollback-contract", help="Rollback contract to prior version")
    p_rb.add_argument("--target-version", type=int, required=True)
    p_rb.add_argument("--expected-version", type=int, required=True)
    p_rb.add_argument("--updated-by", default="cli-operator")

    p_eval = sub.add_parser("eval-drift", help="Evaluate offline PSI drift & outage slices")
    p_eval.add_argument("--input", required=True, help="Path to eval benchmark JSON")

    p_export = sub.add_parser("export-audit", help="Atomically export SHA-256 provenance chain")
    p_export.add_argument("--output", required=True, help="Output JSON path")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point returning POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    pipeline = RasFeaturePipeline(db_path=args.db)

    try:
        if args.command == "demo":
            out = pipeline.run_sample_scenario("demo")
        elif args.command == "degraded":
            out = pipeline.run_sample_scenario("degraded")
        elif args.command == "build-frame":
            payload = _load_json_arg(args.input)
            out = pipeline.build_feeding_frame(payload)
        elif args.command == "publish-contract":
            updates: dict[str, Any] = {}
            if args.calibration_temp is not None:
                updates["calibration_temperature"] = args.calibration_temp
            if args.ood_threshold is not None:
                updates["ood_energy_threshold"] = args.ood_threshold
            if args.hypoxia_warn is not None:
                updates["hypoxia_warn_mg_l"] = args.hypoxia_warn
            out = pipeline.publish_contract(
                updates=updates,
                expected_version=args.expected_version,
                updated_by=args.updated_by,
                reason=args.reason,
            )
        elif args.command == "rollback-contract":
            out = pipeline.rollback_contract(
                target_version=args.target_version,
                expected_version=args.expected_version,
                updated_by=args.updated_by,
            )
        elif args.command == "eval-drift":
            bench = _load_json_arg(args.input)
            out = pipeline.evaluate_drift(bench)
        elif args.command == "export-audit":
            pipeline.run_sample_scenario("demo")
            out = pipeline.audit.export_atomic_json(args.output)
        else:
            parser.print_help()
            return 2
    except StaleVersionError as exc:
        print(json.dumps({"error": "STALE_VERSION_CONFLICT", "detail": str(exc)}), file=sys.stderr)
        return 3
    except (ValueError, KeyError, FileNotFoundError) as exc:
        print(json.dumps({"error": "INVALID_INPUT", "detail": str(exc)}), file=sys.stderr)
        return 1

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
