"""Snapshot assembly, bounded stdout JSON compaction, Markdown rendering, and CLI entrypoint."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from .bare_chat_probe import collect_bare_chat_gaps
from .graph_and_topics import build_nodes_and_edges, build_topic_join_matrix
from .render_formatters import (
    DEFAULT_COMPACT_JSON_MAX_BYTES,
    _compact_snapshot_for_stdout,
    format_radar_json,
    render_radar_markdown,
)
from .inventory_probe import collect_four_layer_inventory, resolve_host_profile
from .sanitize_and_io import (
    DEFAULT_STATE_REL_PATH,
    SCHEMA_VERSION,
    RadarInputError,
    atomic_write_json,
    compute_host_scope,
    format_utc_iso,
    parse_utc_now,
    sanitize_logical_path,
    sanitize_radar_payload,
    validate_repo_root,
)

class RadarArgumentParser(argparse.ArgumentParser):
    """Fail-closed ArgumentParser bounded to <=3 actionable stderr lines (`exit=2`)."""

    def error(self, message: str) -> None:
        sys.stderr.write(f"{self.prog}: {message}\n")
        sys.stderr.write("Run `python3 skills/workflow-hub/scripts/capability_radar.py --help` for valid flags.\n")
        sys.stderr.write("Reference: skills/workflow-hub/SKILL.md\n")
        raise SystemExit(2)


def _emit_bounded_stderr(message: str) -> None:
    clean_msg = " ".join(str(message).splitlines()).strip()
    sys.stderr.write(f"capability_radar.py: {clean_msg}\n")
    sys.stderr.write("Fix: pass an existing --repo-root / readable --aidata-db, or use --no-aidata.\n")
    sys.stderr.write("Reference: skills/workflow-hub/SKILL.md\n")


def build_capability_radar(
    *,
    repo_root: Path | str | None = None,
    dev_root: Path | str | None = None,
    aidata_db: Path | str | None = None,
    explicit_aidata_db: bool = False,
    no_aidata: bool = False,
    window_days: int = 30,
    now: str | datetime | None = None,
    home_dir: Path | str | None = None,
    target_dirs: Sequence[Path | str] | None = None,
    job_skills_dirs: Sequence[Path | str] | None = None,
    host_managed_roots: Sequence[Path | str] | None = None,
    tools_manifest_path: Path | str | None = None,
    hostname_override: str | None = None,
    profile: str = "auto",
    hw_model_override: str | None = None,
) -> dict[str, Any]:
    """Deterministically build the complete `capability-radar/v1` snapshot dictionary."""
    default_repo_root = Path(__file__).resolve().parents[4]
    effective_home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    resolved_repo_root = validate_repo_root(repo_root, default_root=default_repo_root)
    effective_dev_root = (
        Path(dev_root).expanduser() if dev_root is not None else (effective_home / "Development")
    )
    now_dt = parse_utc_now(now)
    if int(window_days) <= 0:
        raise RadarInputError(f"--window-days must be > 0, got {window_days}")

    resolved_profile, profile_source = resolve_host_profile(
        profile, dev_root=effective_dev_root, home_dir=effective_home,
        job_skills_dirs=job_skills_dirs, hw_model=hw_model_override, hostname=hostname_override,
    )

    default_aidata_path = effective_home / ".local" / "share" / "aidata" / "warehouse" / "aidata.duckdb"
    if not default_aidata_path.is_file():
        default_aidata_path = effective_dev_root / "AIDash" / "aidata" / "L3_merge" / "warehouse.db"
    effective_aidata = Path(aidata_db).expanduser() if aidata_db is not None else default_aidata_path

    inventory, inv_fresh = collect_four_layer_inventory(
        repo_root=resolved_repo_root,
        dev_root=effective_dev_root,
        now_dt=now_dt,
        home_dir=effective_home,
        target_dirs=target_dirs,
        job_skills_dirs=job_skills_dirs,
        profile=resolved_profile,
        host_managed_roots=host_managed_roots,
        tools_manifest_path=tools_manifest_path,
    )
    nodes_and_edges, graph_fresh = build_nodes_and_edges(
        repo_root=resolved_repo_root,
        dev_root=effective_dev_root,
        home_dir=effective_home,
        now_dt=now_dt,
        inventory=inventory,
        profile=resolved_profile,
    )
    topic_join_matrix, topic_fresh = build_topic_join_matrix(
        repo_root=resolved_repo_root,
        dev_root=effective_dev_root,
        home_dir=effective_home,
        now_dt=now_dt,
        inventory=inventory,
        profile=resolved_profile,
        nodes_and_edges=nodes_and_edges,
    )
    bare_chat_gaps, aidata_fresh = collect_bare_chat_gaps(
        aidata_db=effective_aidata,
        explicit_aidata_db=explicit_aidata_db,
        no_aidata=no_aidata,
        window_days=int(window_days),
        now_dt=now_dt,
        home_dir=effective_home,
        topic_join_matrix=topic_join_matrix,
        nodes_and_edges=nodes_and_edges,
        profile=resolved_profile,
    )

    coverage_and_freshness = {
        **inv_fresh,
        "workflow_nodes_catalog": graph_fresh,
        "m2_domain_map": topic_fresh,
        "aidata_warehouse": aidata_fresh,
    }
    raw_snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": format_utc_iso(now_dt),
        "host_scope": compute_host_scope(hostname_override=hostname_override, profile=resolved_profile,
                                         profile_source=profile_source),
        "coverage_and_freshness": coverage_and_freshness,
        "inventory": inventory,
        "nodes_and_edges": nodes_and_edges,
        "topic_join_matrix": topic_join_matrix,
        "bare_chat_gaps": bare_chat_gaps,
    }
    return sanitize_radar_payload(raw_snapshot, home_dir=effective_home)








def build_arg_parser() -> RadarArgumentParser:
    parser = RadarArgumentParser(
        prog="capability_radar.py",
        description="Deterministic Global Capability Radar (`capability-radar/v1`) zero-token snapshot inspector.",
    )
    parser.add_argument("--profile", choices=("auto", "personal", "work"), default="auto",
                        help="Host-local view: auto detection, personal (Mac mini), or work (MBP).")
    parser.add_argument("--repo-root", type=Path, default=None, help="Path to user-skills repo root (auto-detected by default).")
    parser.add_argument("--dev-root", type=Path, default=None, help="Path to sibling repositories root (default: ~/Development).")
    parser.add_argument("--aidata-db", type=Path, default=None, help="Read-only aidata DuckDB or legacy SQLite warehouse path.")
    parser.add_argument("--no-aidata", action="store_true", help="Skip aidata warehouse inspection and record unavailable.")
    parser.add_argument("--window-days", type=int, default=30, help="Lookback window in days for bare_chat_gaps (default: 30).")
    parser.add_argument("--now", type=str, default=None, help="Deterministic ISO-8601 UTC clock override for hermetic tests.")
    parser.add_argument("--output", type=Path, default=None, help="Write full capability-radar/v1 JSON atomically to this path.")
    parser.add_argument(
        "--write-state",
        action="store_true",
        help="Write full snapshot to ~/.local/state/workflow-hub/capability-radar.json (0700 parent dir).",
    )
    parser.add_argument("--json", action="store_true", help="Emit capability-radar/v1 JSON to stdout (bounded <=15KB unless --full).")
    parser.add_argument("--summary", action="store_true", help="Emit compact summary view.")
    parser.add_argument("--full", action="store_true", help="Emit complete uncompacted JSON payload to stdout.")
    parser.add_argument("--markdown", action="store_true", help="Emit human-readable Markdown summary to stdout.")
    return parser


def run_radar_cli(argv: Sequence[str] | None = None) -> int:
    """CLI execution entrypoint returning POSIX exit code (`0` ok, `2` input/contract error)."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        snapshot = build_capability_radar(
            repo_root=args.repo_root,
            dev_root=args.dev_root,
            aidata_db=args.aidata_db,
            explicit_aidata_db=args.aidata_db is not None,
            no_aidata=bool(args.no_aidata),
            window_days=int(args.window_days),
            now=args.now,
            profile=args.profile,
        )

        # Write full deterministic payload when `--output` or `--write-state` is requested
        if args.output is not None:
            atomic_write_json(args.output, snapshot, private_parent=False)
        if args.write_state and args.output is None:
            default_state_path = Path.home() / DEFAULT_STATE_REL_PATH
            atomic_write_json(default_state_path, snapshot, private_parent=True)
        elif args.write_state and args.output is not None:
            default_state_path = Path.home() / DEFAULT_STATE_REL_PATH
            if args.output.expanduser().resolve() != default_state_path.expanduser().resolve():
                atomic_write_json(default_state_path, snapshot, private_parent=True)
    except RadarInputError as exc:
        _emit_bounded_stderr(str(exc))
        return 2
    except OSError as exc:
        _emit_bounded_stderr(f"filesystem error: {exc.__class__.__name__}")
        return 2

    if args.markdown and not args.json:
        sys.stdout.write(render_radar_markdown(snapshot))
        return 0

    if args.json or args.full or args.summary or (args.output is None and not args.write_state):
        sys.stdout.write(format_radar_json(snapshot, full=bool(args.full), summary=bool(args.summary)))
        return 0

    # Quiet pointer confirmation when only `--output` / `--write-state` was requested without stdout format flags
    dest = args.output if args.output is not None else (Path.home() / DEFAULT_STATE_REL_PATH)
    logical_dest = sanitize_logical_path(dest, home_dir=Path.home())
    sys.stdout.write(json.dumps({"ok": True, "schema_version": SCHEMA_VERSION, "written_to": logical_dest}) + "\n")
    return 0
