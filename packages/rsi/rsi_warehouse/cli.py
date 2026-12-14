"""Read-only `rsi-dw query --level L0|L1|L2` CLI entrypoint (pure stdlib)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from .rebuild import (
    activate_attribution_version,
    execute_isolated_rebuild,
    plan_rebuild,
    rollback_attribution_version,
    verify_rebuild,
)
from .store import WarehouseStore
from .warehouse import RSIWarehouse


def _sha256(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def build_smoke_fixture_batch() -> dict[str, Any]:
    """Deterministic Zero-PII fixture batch for `--fixture-smoke`."""
    # 2026-04-01 09:00:00 CST == 2026-04-01 01:00:00 UTC == 1775005200000 ms
    t0 = 1775005200000
    t1 = t0 + 60_000
    t2 = t0 + 120_000
    return {
        "batch_id": "smoke-batch-001",
        "device_id": "dev-smoke-primary",
        "collector_name": "smoke_fixture_collector",
        "collector_version": "1.0.0",
        "started_at_utc_ms": t0,
        "finished_at_utc_ms": t2,
        "devices": [
            {
                "device_id": "dev-smoke-primary",
                "host_role": "primary",
                "os_family": "darwin",
                "collection_status": "active",
                "last_heartbeat_utc_ms": t2,
            }
        ],
        "agent_hosts": [
            {
                "agent_host": "pi",
                "display_name": "Pi Harness",
                "log_format": "jsonl",
            }
        ],
        "model_harnesses": [
            {
                "harness_type": "pi",
                "model_id": "smoke-model-v1",
                "provider_family": "example",
                "reasoning_level": "default",
            }
        ],
        "skill_versions": [
            {
                "skill_slug": "smoke-skill",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "content_sha256": _sha256("smoke-skill-v1"),
                "git_commit_sha": "a" * 40,
                "valid_from_utc_ms": t0 - 3_600_000,
            }
        ],
        "coverage_expectations": [
            {
                "privacy_tier": "public",
                "scope_id": "global_public",
                "device_id": "dev-smoke-primary",
                "source_kind": "pi_session",
                "metric_family": "skill_exposure",
                "is_required": 1,
            }
        ],
        "source_generations": [
            {
                "device_id": "dev-smoke-primary",
                "source_kind": "pi_session",
                "agent_host": "pi",
                "source_natural_key": "smoke-session-log-001",
                "first_line_sha256": _sha256("smoke-first-line-001"),
                "pointer_uri": "rsi://smoke/pi/session-001.jsonl",
                "last_known_size_bytes": 512,
                "first_seen_utc_ms": t0,
            }
        ],
        "sessions": [
            {
                "device_id": "dev-smoke-primary",
                "agent_host": "pi",
                "external_session_id": "smoke-sess-001",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "started_at_utc_ms": t0,
                "ended_at_utc_ms": t2,
                "topic_cluster": "smoke-check",
                "turn_count": 3,
                "total_input_tokens": 250,
                "total_output_tokens": 120,
                "source_natural_key": "smoke-session-log-001",
                "byte_offset_start": 0,
                "byte_offset_end": 512,
                "excerpt_sha256": _sha256("smoke-sess-excerpt-001"),
            }
        ],
        "tool_events": [
            {
                "device_id": "dev-smoke-primary",
                "agent_host": "pi",
                "external_session_id": "smoke-sess-001",
                "tool_call_natural_id": "call-1",
                "occurred_at_utc_ms": t0 + 10_000,
                "tool_name": "read",
                "is_error": 0,
                "duration_ms": 15,
                "source_natural_key": "smoke-session-log-001",
                "byte_offset_start": 0,
                "byte_offset_end": 128,
                "excerpt_sha256": _sha256("smoke-call-1"),
            },
            {
                "device_id": "dev-smoke-primary",
                "agent_host": "pi",
                "external_session_id": "smoke-sess-001",
                "tool_call_natural_id": "call-2",
                "occurred_at_utc_ms": t1,
                "tool_name": "bash",
                "is_error": 0,
                "duration_ms": 42,
                "source_natural_key": "smoke-session-log-001",
                "byte_offset_start": 128,
                "byte_offset_end": 256,
                "excerpt_sha256": _sha256("smoke-call-2"),
            },
        ],
        "skill_exposures": [
            {
                "device_id": "dev-smoke-primary",
                "agent_host": "pi",
                "external_session_id": "smoke-sess-001",
                "exposure_natural_id": "exp-1",
                "skill_slug": "smoke-skill",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "exposure_kind": "skill_md",
                "occurred_at_utc_ms": t0 + 5_000,
                "post_exposure_errors": 0,
                "edit_churn_lines": 4,
                "exposure_tokens": 180,
                "source_natural_key": "smoke-session-log-001",
                "byte_offset_start": 0,
                "byte_offset_end": 128,
                "excerpt_sha256": _sha256("smoke-exp-1"),
            }
        ],
        "coverage_daily": [
            {
                "event_date_cst": "2026-04-01",
                "device_id": "dev-smoke-primary",
                "source_kind": "pi_session",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "coverage_status": "complete",
                "files_expected": 1,
                "files_ingested": 1,
                "last_ingested_at_utc_ms": t2,
            }
        ],
        "warehouse_clock": {
            "as_of_utc_ms": t2,
            "as_of_date_cst": "2026-04-01",
        },
    }


def _format_text(payload: dict[str, Any]) -> str:
    level = payload["level"]
    if level == "L0":
        return (
            f"{payload['headline']}\n"
            f"level=L0 freshness={payload['freshness_status']} "
            f"sample_sufficient={payload['sample_sufficient']} rows={payload['row_count']}"
        )
    lines = [
        f"view={payload['view']} level={level} rows={payload['row_count']} "
        f"freshness={payload['freshness_status']} grain_verified={payload['grain_verified']}"
    ]
    for row in payload.get("rows", []):
        lines.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
    if level == "L2":
        ptrs = payload.get("raw_pointers", [])
        lines.append(
            f"l2_status={payload.get('l2_status', 'unknown')} raw_pointers={len(ptrs)}"
        )
        for ptr in ptrs:
            lines.append(json.dumps(ptr, ensure_ascii=False, sort_keys=True))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rsi-dw",
        description="RSI v2 read-only layered warehouse CLI (L0 / L1 / L2 progressive disclosure).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser("query", help="Run a read-only query against ADS/DWS views.")
    src = q.add_mutually_exclusive_group(required=True)
    src.add_argument("--fixture-smoke", action="store_true", help="Run against an in-memory smoke fixture.")
    src.add_argument("--db", type=Path, help="Path to an existing SQLite WAL warehouse file.")
    q.add_argument(
        "--view",
        default="v_ads_skill_version_comparison",
        help="Target ADS/DWS view or slice (default: v_ads_skill_version_comparison).",
    )
    q.add_argument(
        "--level",
        choices=("L0", "L1", "L2"),
        default="L0",
        help="Progressive disclosure level (default: L0).",
    )
    q.add_argument("--privacy-tier", dest="privacy_tier", default=None)
    q.add_argument("--scope-id", dest="scope_id", default=None)
    q.add_argument("--skill-slug", dest="skill_slug", default=None)
    q.add_argument("--device-id", dest="device_id", default=None)
    q.add_argument("--limit", type=int, default=100)
    q.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output.")

    rebuild = sub.add_parser(
        "rebuild-attribution",
        help="Plan, verify, apply, or roll back an isolated attribution rebuild.",
    )
    rebuild_action = rebuild.add_mutually_exclusive_group(required=True)
    rebuild_action.add_argument("--verify-only", action="store_true")
    rebuild_action.add_argument("--apply", action="store_true")
    rebuild_action.add_argument("--rollback", action="store_true")
    rebuild.add_argument("--db", type=Path, required=True, help="Explicit existing SQLite warehouse file.")
    rebuild.add_argument("--target-version", default=None)
    rebuild.add_argument("--run-id", default=None)
    rebuild.add_argument("--now-utc-ms", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "rebuild-attribution":
        if not args.db.exists():
            print(f"error: database file not found: {args.db}", file=sys.stderr)
            return 2
        if args.verify_only:
            if args.run_id is not None:
                with WarehouseStore.open_readonly(args.db) as store:
                    payload = verify_rebuild(store, run_id=args.run_id)
                    if args.target_version is not None and payload["target_version"] != args.target_version:
                        print("error: run-id does not match target-version", file=sys.stderr)
                        return 2
            else:
                if args.target_version is None:
                    parser.error("--verify-only requires --target-version or --run-id")
                with WarehouseStore.open_readonly(args.db) as store:
                    payload = plan_rebuild(store, target_version=args.target_version)
        elif args.apply:
            if args.target_version is None or args.run_id is None:
                parser.error("--apply requires --target-version and --run-id")
            with WarehouseStore(args.db) as store:
                payload = execute_isolated_rebuild(
                    store,
                    target_version=args.target_version,
                    run_id=args.run_id,
                    now_utc_ms=args.now_utc_ms,
                )
                payload = {
                    **payload,
                    "activation": activate_attribution_version(
                        store,
                        target_version=args.target_version,
                        run_id=args.run_id,
                        now_utc_ms=args.now_utc_ms,
                    ),
                }
        else:
            if args.run_id is None:
                parser.error("--rollback requires --run-id")
            with WarehouseStore(args.db) as store:
                payload = rollback_attribution_version(
                    store,
                    run_id=args.run_id,
                    now_utc_ms=args.now_utc_ms,
                )
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.command != "query":
        parser.error(f"Unknown command: {args.command}")

    filters: dict[str, Any] = {}
    if args.privacy_tier is not None:
        filters["privacy_tier"] = args.privacy_tier
    if args.scope_id is not None:
        filters["scope_id"] = args.scope_id
    if args.skill_slug is not None:
        filters["skill_slug"] = args.skill_slug
    if args.device_id is not None:
        filters["device_id"] = args.device_id

    if args.fixture_smoke:
        with RSIWarehouse(":memory:") as wh:
            wh.ingest(build_smoke_fixture_batch())
            payload = wh.run_query(args.view, level=args.level, filters=filters or None, limit=args.limit)
    else:
        db_path: Path = args.db
        if not db_path.exists():
            print(f"error: database file not found: {db_path}", file=sys.stderr)
            return 2
        with RSIWarehouse.open_readonly(db_path) as wh:
            payload = wh.run_query(args.view, level=args.level, filters=filters or None, limit=args.limit)

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_format_text(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
