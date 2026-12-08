"""Bounded JSON and Markdown formatting for capability radar snapshots."""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Mapping

DEFAULT_COMPACT_JSON_MAX_BYTES = 14_500
DEFAULT_STDOUT_HARD_CAP_BYTES = 15_000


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
                "as_of": lp.get("as_of"),
                "reason": lp.get("reason"),
                "backlog_issue": lp.get("backlog_issue"),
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
        f"- **Broken Edges**: `{sc.get('broken_edges_open', 0)}/{sc.get('broken_edges_total', 0)}` open · **Sub-Workflows**: `{sc.get('sub_workflows_total', 0)}` · **Loops**: `{sc.get('self_evolution_loops_total', 0)}` (active=`{sc.get('self_evolution_loops_active', 0)}`, unavailable=`{sc.get('self_evolution_loops_unavailable', 0)}`, backlog=`{sc.get('self_evolution_loops_backlog', 0)}` `TIA-1174`)",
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
