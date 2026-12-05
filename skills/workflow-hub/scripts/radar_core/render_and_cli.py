"""Snapshot assembly, bounded stdout JSON compaction, Markdown rendering, and CLI entrypoint."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from .bare_chat_probe import collect_bare_chat_gaps
from .graph_and_topics import build_nodes_and_edges, build_topic_join_matrix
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

DEFAULT_COMPACT_JSON_MAX_BYTES = 14_500
DEFAULT_STDOUT_HARD_CAP_BYTES = 15_000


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


def _compact_snapshot_for_stdout(
    snapshot: Mapping[str, Any],
    *,
    summary_only: bool,
    max_bytes: int = DEFAULT_COMPACT_JSON_MAX_BYTES,
) -> dict[str, Any]:
    """Compact bulky per-item fields while preserving all top-level sections and all host-scoped nodes, edges, and M2 topics."""
    doc: dict[str, Any] = deepcopy(dict(snapshot))

    def _encoded_len(candidate: Mapping[str, Any]) -> int:
        return len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    doc["stdout_mode"] = "summary" if summary_only else "bounded_compact"
    inv = doc.get("inventory", {})
    tools = inv.get("linked_collected_tools")
    if isinstance(tools, dict) and isinstance(tools.get("repos"), list):
        tools["repo_names"] = [r.get("name") for r in tools["repos"] if isinstance(r, Mapping)]
        tools.pop("repos", None)

    ne = doc.get("nodes_and_edges", {})
    if isinstance(ne, dict) and isinstance(ne.get("nodes"), list):
        ne["nodes"] = [
            {
                "node_id": n["node_id"],
                "title": n["title"],
                "group": n["group"],
                "bound_skills": n["bound_skills"],
                "internal_readiness": n["internal_readiness"],
                "edge_status": n["edge_status"],
                "broken_edge_ids": n["broken_edge_ids"],
                "overall_lamp": n["overall_lamp"],
                **(
                    {"evidence_note": n["evidence_note"]}
                    if n.get("evidence_note") and n["node_id"] in {"O5", "O6"}
                    else {}
                ),
            }
            for n in ne["nodes"]
        ]
    if isinstance(ne, dict) and isinstance(ne.get("sub_workflows"), list):
        for sw in ne["sub_workflows"]:
            if isinstance(sw, dict):
                sw.pop("owned_paths", None)
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    # Step 2: Keep every node, broken edge, and topic dict with concise fields so stdout stays <= 14.5KB
    if isinstance(ne, dict) and isinstance(ne.get("nodes"), list):
        for n in ne["nodes"]:
            if isinstance(n, dict):
                n.pop("title", None)
                n.pop("group", None)
                if n.get("node_id") not in {"O5", "O6"}:
                    n.pop("bound_skills", None)
    if isinstance(ne, dict) and isinstance(ne.get("broken_edges"), list):
        ne["broken_edges"] = [
            {
                "edge_id": be["edge_id"],
                "edge_spec": be["edge_spec"],
                "owned_paths": be["owned_paths"],
                "acceptance_gate": str(be.get("acceptance_gate") or "")[:36],
                "probe_status": be["probe_status"],
            }
            for be in ne["broken_edges"]
        ]
    if isinstance(ne, dict) and isinstance(ne.get("self_evolution_loops"), list):
        ne["self_evolution_loops"] = [
            {
                "loop_id": lp["loop_id"],
                "status": lp["status"],
                "backlog_issue": lp["backlog_issue"],
            }
            for lp in ne["self_evolution_loops"]
        ]
    tjm = doc.get("topic_join_matrix", {})
    if isinstance(tjm, dict) and isinstance(tjm.get("topics"), list):
        tjm["topics"] = [
            {
                "topic_id": t["topic_id"],
                "target_repo": t["target_repo"],
                "canonical_skills": t.get("canonical_skills", []),
                "repo_local_skills": t.get("repo_local_skills", []),
                "mapped_node_ids": t.get("mapped_node_ids", []),
                "coverage_status": t["coverage_status"],
            }
            for t in tjm["topics"]
        ]
    bcg = doc.get("bare_chat_gaps", {})
    if isinstance(bcg, dict) and isinstance(bcg.get("hotspots"), list) and len(bcg["hotspots"]) > 10:
        bcg["hotspots_truncated_from"] = len(bcg["hotspots"])
        bcg["hotspots"] = bcg["hotspots"][:10]
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    # Step 3: Compact layer2 & topic skill lists to counts/IDs while keeping layer1 skills intact if within budget
    l2 = inv.get("layer2_repo_local_skills")
    if isinstance(l2, dict) and isinstance(l2.get("skills"), list):
        l2["skills"] = [
            {"skill_id": sk["skill_id"], "repo_name": sk["repo_name"], "relative_path": sk["relative_path"]}
            for sk in l2["skills"]
            if isinstance(sk, Mapping)
        ]
    if isinstance(tjm, dict) and isinstance(tjm.get("topics"), list):
        tjm["topics"] = [
            {
                "topic_id": t["topic_id"],
                "target_repo": t["target_repo"],
                "canonical_skills_count": len(t.get("canonical_skills", []))
                if "canonical_skills" in t
                else t.get("canonical_skills_count", 0),
                "repo_local_skills_count": len(t.get("repo_local_skills", []))
                if "repo_local_skills" in t
                else t.get("repo_local_skills_count", 0),
                "mapped_node_ids": t.get("mapped_node_ids", []),
                "coverage_status": t["coverage_status"],
            }
            for t in tjm["topics"]
        ]
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    # Step 4: Summary / progressive budget compaction (still preserves all top-level sections and host-scoped node, edge, and topic IDs)
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    for lk in ("layer1_canonical_skills", "layer2_repo_local_skills", "layer3_work_job_skills", "layer4_host_managed_skills"):
        layer = inv.get(lk)
        if isinstance(layer, dict) and isinstance(layer.get("skills"), list):
            layer["skill_ids"] = [s.get("skill_id") for s in layer["skills"] if isinstance(s, Mapping)]
            layer.pop("skills", None)
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    if isinstance(ne, dict) and isinstance(ne.get("broken_edges"), list):
        ne["broken_edges"] = [
            {"edge_id": be["edge_id"], "edge_spec": be.get("edge_spec", ""), "probe_status": be["probe_status"]}
            for be in ne["broken_edges"]
        ]
    if not summary_only and _encoded_len(doc) <= max_bytes:
        return doc

    if isinstance(tjm, dict) and isinstance(tjm.get("topics"), list):
        tjm["topics"] = [
            {
                "topic_id": t["topic_id"],
                "target_repo": t.get("target_repo", ""),
                "coverage_status": t["coverage_status"],
            }
            for t in tjm["topics"]
        ]
    if isinstance(bcg, dict) and isinstance(bcg.get("hotspots"), list) and len(bcg["hotspots"]) > 6:
        bcg["hotspots_truncated_from"] = bcg.get("hotspots_truncated_from", len(bcg["hotspots"]))
        bcg["hotspots"] = bcg["hotspots"][:6]
    if _encoded_len(doc) > max_bytes:
        if isinstance(ne, dict) and isinstance(ne.get("sub_workflows"), list):
            ne["sub_workflows"] = [
                {"id": sw["id"], "status": sw["status"], "owned_paths_present": sw.get("owned_paths_present", "")}
                for sw in ne["sub_workflows"]
            ]
        if isinstance(ne, dict) and isinstance(ne.get("nodes"), list):
            ne["nodes"] = [
                {
                    "node_id": n["node_id"],
                    "internal_readiness": n["internal_readiness"],
                    "edge_status": n["edge_status"],
                    **(
                        {"broken_edge_ids": n["broken_edge_ids"]}
                        if n.get("broken_edge_ids")
                        else {}
                    ),
                    "overall_lamp": n["overall_lamp"],
                    **(
                        {"evidence_note": n["evidence_note"][:180]}
                        if n.get("evidence_note") and n.get("node_id") in {"O5", "O6"}
                        else {}
                    ),
                }
                for n in ne["nodes"]
            ]
        if isinstance(ne, dict) and isinstance(ne.get("broken_edges"), list):
            ne["broken_edges"] = [{"edge_id": be["edge_id"], "probe_status": be["probe_status"]} for be in ne["broken_edges"]]
        if isinstance(tjm, dict) and isinstance(tjm.get("topics"), list):
            tjm["topics"] = [
                {"topic_id": t["topic_id"], "target_repo": t.get("target_repo", ""), "coverage_status": t["coverage_status"]}
                for t in tjm["topics"]
            ]
        if isinstance(bcg, dict) and isinstance(bcg.get("hotspots"), list) and len(bcg["hotspots"]) > 6:
            bcg["hotspots"] = bcg["hotspots"][:6]
    if _encoded_len(doc) > max_bytes:
        if isinstance(tjm, dict) and isinstance(tjm.get("topics"), list):
            tjm["topics"] = [{"topic_id": t["topic_id"], "coverage_status": t["coverage_status"]} for t in tjm["topics"]]
        if isinstance(tools, dict):
            tools.pop("repo_names", None)
        if isinstance(bcg, dict) and isinstance(bcg.get("hotspots"), list):
            bcg["hotspots"] = bcg["hotspots"][:3]
    return doc


def format_radar_json(
    snapshot: Mapping[str, Any],
    *,
    full: bool = False,
    summary: bool = False,
    max_bytes: int = DEFAULT_COMPACT_JSON_MAX_BYTES,
) -> str:
    """Format snapshot JSON for stdout (`--full` pretty, default/`--summary` bounded `<= 15000` bytes)."""
    if full and not summary:
        return json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    compacted = _compact_snapshot_for_stdout(snapshot, summary_only=summary, max_bytes=max_bytes)
    text = json.dumps(compacted, ensure_ascii=False, separators=(",", ":")) + "\n"
    if len(text.encode("utf-8")) > DEFAULT_STDOUT_HARD_CAP_BYTES:
        fallback = _compact_snapshot_for_stdout(snapshot, summary_only=True, max_bytes=max_bytes)
        text = json.dumps(fallback, ensure_ascii=False, separators=(",", ":")) + "\n"
    return text


def render_radar_markdown(snapshot: Mapping[str, Any]) -> str:
    """Render a concise human-readable Markdown summary of the capability radar snapshot."""
    inv = snapshot.get("inventory", {})
    l1 = inv.get("layer1_canonical_skills", {})
    l2 = inv.get("layer2_repo_local_skills", {})
    l3 = inv.get("layer3_work_job_skills", {})
    l4 = inv.get("layer4_host_managed_skills", {})
    tools = inv.get("linked_collected_tools", {})
    ne = snapshot.get("nodes_and_edges", {})
    sc = ne.get("summary_counts", {})
    lamps = sc.get("by_lamp", {})
    tjm = snapshot.get("topic_join_matrix", {})
    tcov = tjm.get("summary_by_coverage", {})
    bcg = snapshot.get("bare_chat_gaps", {})

    def _fmt_cnt(val: Any, status: str) -> str:
        return f"`null` ({status})" if val is None else f"`{val}` ({status})"

    lines = [
        f"# Global Capability Radar (`{snapshot.get('schema_version')}`)",
        f"- **Generated At**: `{snapshot.get('generated_at')}` · **Host**: `{snapshot.get('host_scope', {}).get('hostname_hash')}` (`{snapshot.get('host_scope', {}).get('os_platform')}`)",
        "",
        "## 1. Four-Layer Skill Inventory + Collected Tools",
        f"- **Layer 1 (Canonical `user-skills`)**: {_fmt_cnt(l1.get('count'), str(l1.get('collection_status')))}",
        f"- **Layer 2 (Repo-Local Sibling Skills)**: {_fmt_cnt(l2.get('count'), str(l2.get('collection_status')))}",
        f"- **Layer 3 (Work / Job Skills)**: {_fmt_cnt(l3.get('count'), str(l3.get('collection_status')))}",
        f"- **Layer 4 (Host-Managed System Skills)**: {_fmt_cnt(l4.get('count'), str(l4.get('collection_status')))}",
        f"- **Linked Collected Tools (Non-Executable Vault)**: repos={_fmt_cnt(tools.get('repo_count'), str(tools.get('collection_status')))}, notes=`{tools.get('note_count')}`",
        "",
        "## 2. `/workflow-hub` Host-Scoped Nodes & Broken Edges",
        (
            f"- **Nodes (`{sc.get('total_nodes', 0)}`)**: "
            f"🟢 `{lamps.get('green', 0)}` · 🟡 `{lamps.get('yellow', 0)}` · "
            f"🟠 `{lamps.get('orange', 0)}` · 🔴 `{lamps.get('red', 0)}`"
        ),
        f"- **Broken Edges**: `{sc.get('broken_edges_open', 0)}/{sc.get('broken_edges_total', 0)}` open · **Sub-Workflows**: `{sc.get('sub_workflows_total', 0)}` · **Loops**: `{sc.get('self_evolution_loops_total', 0)}` (`{sc.get('self_evolution_loops_backlog', 0)}` backlog `TIA-1174`)",
        "",
        "## 3. M2 Domain Topics Join",
        (
            f"- **Topics (`{tjm.get('topic_count', 0)}`)**: "
            f"covered=`{tcov.get('covered', 0)}` · repo_local_only=`{tcov.get('repo_local_only', 0)}` · "
            f"workflow_only=`{tcov.get('workflow_only', 0)}` · gap=`{tcov.get('gap', 0)}`"
        ),
        "",
        f"## 4. Bare-Chat Gaps (`{bcg.get('window_days', 30)}d`)",
    ]
    if bcg.get("collection_status") == "unavailable" or bcg.get("confirmed_bare_sessions") is None:
        lines.append(f"- **Status**: `unavailable` (`{bcg.get('reason')}`) — `count=null`")
    else:
        cbs = bcg.get("confirmed_bare_sessions", {})
        ut = bcg.get("unattributed_telemetry", {})
        leaf = bcg.get("delegated_leaf_execution", {})
        lines.append(f"- **Delegated Leaf Sessions (Isolated)**: `{leaf.get('session_count', 0)}` sessions / "
                     f"`{leaf.get('turn_count', 0)}` turns")
        lines.append(
            f"- **Confirmed Bare Sessions**: `{cbs.get('session_count', 0)}` sessions / `{cbs.get('turn_count', 0)}` turns "
            f"(filtered `{cbs.get('multica_boilerplate_filtered', 0)}` Multica boilerplate rows)"
        )
        lines.append(
            f"- **Unattributed Telemetry (Isolated)**: `{ut.get('unattributed_turn_count', 0)}` turns / "
            f"`{ut.get('unattributed_request_count', 0)}` gateway requests"
        )
        for hs in bcg.get("hotspots", [])[:5]:
            lines.append(
                f"  - `{hs['bucket_id']}`: sessions=`{hs['session_count']}`, turns=`{hs['turn_count']}`, "
                f"bound_skills=`{hs['bound_skills_count']}`, orthogonal_candidate=`{hs['orthogonal_candidate_signal']}`"
            )
    return "\n".join(lines) + "\n"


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
