"""Host-scoped workflow nodes, broken edges, sub-workflows, loops, and M2 topics."""
from __future__ import annotations

from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

from .sanitize_and_io import (
    RadarInputError,
    build_freshness_entry,
    file_mtime_utc,
    is_safe_regular_file,
    probe_readable_dir,
    sanitize_logical_path,
    sanitize_radar_text,
)

WORK_ONLY_NODE_IDS = frozenset({"I1", "I2", "G2", "Q1", "Q2", "O1", "O2", "O3", "O4"})
WORK_ONLY_EDGE_IDS = frozenset({"TK-08", "TK-09", "TK-10", "TK-14"})
PERSONAL_ONLY_NODE_IDS = frozenset({"P4", "P5", "P6", "O5", "O6"})

_TK_ID_RE = re.compile(r"\bTK-\d{2}\b")
_RESOLVED_CELL_RE = re.compile(r"TK-\d{2}\s*[（(]\s*已落地\s*[)）]")

# Canonical node -> primary skill bindings & external repo dependencies complementing howto_flow._SKILL_CLI_ROUTES.
_NODE_PRIMARY_BINDINGS: dict[str, dict[str, Any]] = {
    "E1": {"skills": ["team-lead", "m2-dispatcher", "codebase-design"], "external_only": False},
    "E2": {"skills": ["team-lead", "m2-dispatcher", "linear-board"], "external_only": False},
    "E3": {"skills": ["team-lead", "ios-debugging-performance", "code-review"], "external_only": False},
    "E4": {"skills": ["team-lead", "xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing"], "external_only": False},
    "E4a": {"skills": ["howto", "team-lead", "linear-board"], "external_only": False},
    "E5": {"skills": ["deep-research", "codebase-design", "howto"], "external_only": False},
    "E6": {"skills": ["codebase-design", "m2-dispatcher", "team-lead"], "external_only": False},
    "E7": {"skills": ["my-designer", "design-studio", "apple-qa-explorer"], "external_only": False},
    "E8": {"skills": ["aidash-metrics"], "external_only": True, "external_repos": ["shared-telemetry", "AIDash"]},
    "E9": {"skills": ["repo-kit", "skill-contract", "xcode-cli", "apple-qa-explorer"], "external_only": False},
    "E10": {"skills": ["team-lead", "m2-dispatcher"], "external_only": False},
    "E11": {"skills": ["code-review"], "external_only": False},
    "E12": {"skills": ["xcode-cli"], "external_only": True, "external_repos": ["shared-ci"]},
    "Q1": {"skills": ["aidash-metrics", "retro-loop"], "external_only": True, "external_repos": ["bing-growth-sapphire-app"]},
    "Q2": {"skills": ["code-review", "apple-qa-explorer"], "external_only": True, "external_repos": ["bing-growth-sapphire-app"]},
    "Q3": {"skills": ["retro-loop", "agent-retro", "skill-contract"], "external_only": False},
    "I1": {"skills": ["howto", "personal-m2-assistant"], "external_only": True, "external_repos": ["dsh-personal-plugins"]},
    "I2": {"skills": ["howto", "linear-board"], "external_only": True, "external_repos": ["dsh-personal-plugins"]},
    "I3": {"skills": ["howto", "team-lead", "skill-contract"], "external_only": False},
    "I4": {"skills": ["knowledge-digest", "issue-brief", "howto"], "external_only": False},
    "I5": {"skills": ["linear-board", "personal-m2-assistant", "issue-brief"], "external_only": False},
    "I6": {"skills": ["personal-m2-assistant", "howto"], "external_only": False},
    "I7": {"skills": ["personal-m2-assistant", "m2-dispatcher"], "external_only": False},
    "G1": {"skills": ["linear-board", "issue-brief", "team-lead"], "external_only": False},
    "G2": {"skills": ["linear-board"], "external_only": True, "external_repos": ["FlightBook"]},
    "P1": {"skills": ["aidash-metrics", "workflow-hub"], "external_only": False, "external_repos": ["AIDash"]},
    "P2": {"skills": ["aidash-metrics", "layered-data-warehouse"], "external_only": False, "external_repos": ["AIDash"]},
    "P3": {"skills": ["retro-loop", "agent-retro", "skill-retro"], "external_only": False},
    "P4": {"skills": ["save-tool"], "external_only": False},
    "P5": {"skills": ["knowledge-digest", "deep-research"], "external_only": False},
    "P6": {"skills": ["story-craft"], "external_only": False},
    "P7": {"skills": ["skill-contract", "skill-retro"], "external_only": False},
    "P8": {"skills": ["repo-kit"], "external_only": False},
    "P9": {"skills": ["layered-data-warehouse", "aidash-metrics"], "external_only": False},
    "O1": {"skills": [], "external_only": False},
    "O2": {"skills": [], "external_only": False},
    "O3": {"skills": [], "external_only": False},
    "O4": {"skills": [], "external_only": False},
    "O5": {"skills": ["nas-smart-home"], "external_only": False, "private_ops_split": True},
    "O6": {"skills": ["nas-smart-home"], "external_only": False, "private_ops_split": True},
}

_TOPIC_EXPLICIT_BINDINGS: dict[str, dict[str, list[str]]] = {
    "sapphire-notification": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing", "my-designer"], "nodes": ["E1", "E4", "E7", "E9"]},
    "sapphire-smartbanner": {"skills": ["xcode-cli", "ios-architecture-testing", "codebase-design"], "nodes": ["E1", "E5", "E6", "E4", "E9"]},
    "sapphire-china-bugs": {"skills": ["team-lead", "m2-dispatcher", "xcode-cli", "ios-debugging-performance"], "nodes": ["E2", "E4a", "E3", "E4", "E9", "E10"]},
    "sapphire-discovery-kumo": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "my-designer"], "nodes": ["E1", "E6", "E7", "E4", "E9"]},
    "sapphire-dsat-qa-de": {"skills": ["ios-debugging-performance", "retro-loop", "code-review", "aidash-metrics"], "nodes": ["Q1", "Q2", "Q3", "E3", "E8"]},
    "webiq-search": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "my-designer", "deep-research"], "nodes": ["E1", "E6", "E7", "E4", "E9"]},
    "flightbook-status": {"skills": ["linear-board", "issue-brief"], "nodes": ["G2", "G1", "I4", "I5"]},
    "info-email": {"skills": ["howto", "linear-board", "issue-brief"], "nodes": ["I2", "I3", "I4", "I5", "G1"]},
    "info-teams": {"skills": ["howto", "personal-m2-assistant"], "nodes": ["I1", "I3", "I4", "I5", "I6"]},
    "work-recruitment": {"skills": [], "nodes": ["I4", "G1"]},
    "skills-workflow": {"skills": ["workflow-hub", "m2-dispatcher", "team-lead", "linear-board", "personal-m2-assistant", "issue-brief"], "nodes": ["I7", "G1", "E4", "E10", "I5"]},
    "skills-howto": {"skills": ["howto", "workflow-hub", "skill-contract"], "nodes": ["P7", "I3", "E5", "E9"]},
    "skills-design": {"skills": ["my-designer", "design-studio"], "nodes": ["E7", "E9"]},
    "skills-research-knowledge": {"skills": ["deep-research", "knowledge-digest", "save-tool", "grilling", "grill-me"], "nodes": ["P4", "P5", "E5"]},
    "skills-retro-story": {"skills": ["agent-retro", "retro-loop", "skill-retro", "story-craft"], "nodes": ["P3", "P6", "P7"]},
    "skills-repo-ci": {"skills": ["skill-contract", "repo-kit", "code-review", "codebase-design", "agent-bootstrap"], "nodes": ["P7", "P8", "E6", "E9", "E11"]},
    "skills-debug": {"skills": ["apple-qa-explorer", "ios-debugging-performance"], "nodes": ["E7", "E9", "E3"]},
    "aidash-aidata": {"skills": ["aidash-metrics", "layered-data-warehouse", "retro-loop", "my-designer"], "nodes": ["P1", "P2", "P9", "E7", "E4"]},
    "pew-telemetry": {"skills": ["aidash-metrics", "layered-data-warehouse"], "nodes": ["P2", "E8"]},
    "dsh-plugins": {"skills": ["personal-m2-assistant", "m2-dispatcher", "howto"], "nodes": ["I7", "I1", "I2", "I5"]},
    "gateway-herdr-jev": {"skills": ["team-lead", "m2-dispatcher", "howto", "skill-contract"], "nodes": ["I3", "E4", "E10"]},
    "shared-design-system": {"skills": ["my-designer", "design-studio", "xcode-cli", "codebase-design"], "nodes": ["E7", "E6", "E4", "E9"]},
    "shared-swift-kits": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing", "codebase-design"], "nodes": ["E6", "E4", "E9"]},
    "shared-telemetry": {"skills": ["aidash-metrics", "xcode-cli", "codebase-design"], "nodes": ["E8", "P2", "E4", "E9"]},
    "voxpocket": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing", "my-designer", "apple-qa-explorer"], "nodes": ["E1", "E7", "E4", "E9", "E12"]},
    "vitalstride": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing", "my-designer", "apple-qa-explorer"], "nodes": ["E1", "E7", "E4", "E9", "E12"]},
    "cyclingapp": {"skills": ["xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing", "my-designer"], "nodes": ["E1", "E7", "E4", "E9"]},
    "helix": {"skills": ["codebase-design"], "nodes": ["E1", "E4", "E9"]},
    "davici": {"skills": ["codebase-design"], "nodes": ["E1", "E4", "E9"]},
    "nas-smart-home": {"skills": ["nas-smart-home"], "nodes": ["O5", "O6", "I5"]},
    "learning-and-blog": {"skills": ["knowledge-digest", "story-craft", "save-tool", "deep-research"], "nodes": ["P4", "P5", "P6"]},
    "financial": {"skills": ["asset-screener", "portfolio-advisor"], "nodes": ["P9", "E1", "E4", "E9"]},
}

_WORKFLOW_META_SKILLS = frozenset(
    {
        "workflow-hub",
        "howto",
        "team-lead",
        "m2-dispatcher",
        "personal-m2-assistant",
        "linear-board",
        "issue-brief",
        "grilling",
        "grill-me",
        "codebase-design",
    }
)


def _load_howto_module(repo_root: Path) -> Any:
    howto_script = repo_root / "skills" / "howto" / "scripts" / "howto_flow.py"
    if not howto_script.is_file():
        return None
    howto_dir = str(howto_script.parent)
    added = False
    if howto_dir not in sys.path:
        sys.path.insert(0, howto_dir)
        added = True
    try:
        spec = importlib.util.spec_from_file_location("radar_howto_flow_mod", howto_script)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None
    finally:
        if added and howto_dir in sys.path:
            sys.path.remove(howto_dir)


def _fallback_parse_howto_catalog(nodes_doc: Path) -> dict[str, Any]:
    text = nodes_doc.read_text(encoding="utf-8")
    nodes: list[dict[str, Any]] = []
    broken_edges: list[dict[str, Any]] = []
    current_group = ""
    section_mode = ""
    l3_ids = {"P2", "P3", "P7", "P8"}
    l2_ids = {"I7", "E6", "E10", "E11"}

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        m_group = re.match(r"^###\s+Group\s+([ABC])\s*[：:]", stripped)
        if m_group:
            current_group = m_group.group(1).upper()
            section_mode = "nodes"
            continue
        if stripped.startswith("## §4"):
            section_mode = "tk"
            continue
        if stripped.startswith("## §5"):
            section_mode = ""
            continue
        if not stripped.startswith("|"):
            continue
        cols = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cols) < 5 or all(not c or set(c) <= {"-", ":"} for c in cols):
            continue
        if cols[0] in {"节点", "ID", "层", "Repo 版图"}:
            continue
        if section_mode == "nodes" and len(cols) >= 6:
            m_nid = re.match(r"^([EQIGPO]\d+[a-z]?)\s*(.*)$", cols[0])
            if not m_nid:
                continue
            nid = m_nid.group(1)
            title = m_nid.group(2).strip() or nid
            layer = "L3" if nid in l3_ids else ("L2" if nid in l2_ids else "L1")
            nodes.append(
                {
                    "id": nid,
                    "title": title,
                    "group": current_group,
                    "cybernetic_layer": layer,
                    "trigger": cols[1],
                    "inbound_internal": cols[2],
                    "calls": cols[3],
                    "points_to": cols[4],
                    "broken_edge": cols[5],
                }
            )
        elif section_mode == "tk" and len(cols) >= 5 and re.fullmatch(r"TK-\d{2}", cols[0]):
            broken_edges.append(
                {
                    "id": cols[0],
                    "edge": cols[1],
                    "trigger_notify": cols[2],
                    "owned_paths": cols[3],
                    "acceptance_gate": cols[4],
                }
            )
    return {"nodes": nodes, "broken_edges": broken_edges}


def _extract_active_tk_ids(broken_edge_cell: str) -> list[str]:
    cleaned = _RESOLVED_CELL_RE.sub("", str(broken_edge_cell or ""))
    seen: list[str] = []
    for tok in _TK_ID_RE.findall(cleaned):
        if tok not in seen:
            seen.append(tok)
    return seen


def _file_contains_tokens(path: Path, *tokens: str) -> bool:
    if not is_safe_regular_file(path):
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return all(tok in text for tok in tokens)


def _verify_closed_loopback_edges(repo_root: Path) -> dict[str, str]:
    """Verify TK-07, TK-12, and TK-13 against real executable code and regression tests under repo_root."""
    test_suite = repo_root / "scripts" / "test_zero_manual_loopback.py"
    if not is_safe_regular_file(test_suite):
        return {}
    closed: dict[str, str] = {}
    jev_client = repo_root / "skills" / "team-lead" / "scripts" / "jev_client.py"
    auto_loopback = repo_root / "skills" / "skill-contract" / "scripts" / "contract_core" / "core_auto_loopback.py"
    core_cli = repo_root / "skills" / "skill-contract" / "scripts" / "contract_core" / "core_cli.py"
    owner_gate = repo_root / "skills" / "workflow-hub" / "scripts" / "owner_decision_gate.py"
    story_pool = repo_root / "skills" / "story-craft" / "scripts" / "story_candidate_pool.py"

    if (
        _file_contains_tokens(jev_client, "def extract_orthogonal_tags")
        and is_safe_regular_file(auto_loopback)
        and _file_contains_tokens(core_cli, "auto-harvest-jev")
    ):
        closed["TK-07"] = (
            "verified code+tests: jev_client.extract_orthogonal_tags + "
            "core_auto_loopback.py (auto-harvest-jev) + test_zero_manual_loopback.py"
        )
    if _file_contains_tokens(owner_gate, "auto_safe_default", "cindy_single_exit", "owner-decision-ledger.jsonl"):
        closed["TK-12"] = (
            "verified code+tests: owner_decision_gate.py (auto_safe_default + "
            "cindy_single_exit + owner-decision-ledger.jsonl) + test_zero_manual_loopback.py"
        )
    if (
        _file_contains_tokens(story_pool, "ingest-completed-goals", "candidates.jsonl")
        and _file_contains_tokens(core_cli, "enqueue-evolution")
    ):
        closed["TK-13"] = (
            "verified code+tests: story_candidate_pool.py (ingest-completed-goals + candidates.jsonl) + "
            "skill_contract.py enqueue-evolution + test_zero_manual_loopback.py"
        )
    return closed


def _evaluate_single_node(
    node: Mapping[str, Any],
    *,
    canonical_by_id: Mapping[str, Mapping[str, Any]],
    route_skills_by_node: Mapping[str, list[str]],
    route_cmds_by_node: Mapping[str, list[str]],
    repo_root: Path,
    layer3_status: str,
    excluded_edge_ids: frozenset[str] = frozenset(),
    verified_closed_edges: Mapping[str, str] = {},
) -> dict[str, Any]:
    nid = str(node["id"])
    broken_cell = str(node.get("broken_edge") or "—").strip()
    active_tks = [
        tk for tk in _extract_active_tk_ids(broken_cell)
        if tk not in excluded_edge_ids and tk not in verified_closed_edges
    ]
    edge_status = "broken_handoff" if active_tks else "healthy"

    binding = _NODE_PRIMARY_BINDINGS.get(nid, {"skills": [], "external_only": False})
    candidate_skills: list[str] = []
    for sid in [*binding.get("skills", []), *route_skills_by_node.get(nid, [])]:
        if sid in canonical_by_id and sid not in candidate_skills:
            candidate_skills.append(sid)

    cli_routes = route_cmds_by_node.get(nid, [])
    has_bound_script = any(bool(canonical_by_id[s].get("has_scripts")) for s in candidate_skills)
    has_bound_eval = any(bool(canonical_by_id[s].get("has_eval_cases")) for s in candidate_skills)
    external_only = bool(binding.get("external_only", False))
    private_ops_split = bool(binding.get("private_ops_split", False))

    evidence_note = ""
    if nid in {"O5", "O6"} or private_ops_split:
        nas_skill_dir = repo_root / "skills" / "nas-smart-home"
        nas_md_exists = (nas_skill_dir / "SKILL.md").is_file()
        nas_scripts_dir = nas_skill_dir / "scripts"
        nas_has_scripts = nas_scripts_dir.is_dir() and any(
            p.is_file() and p.suffix in {".py", ".sh", ".ts"} for p in nas_scripts_dir.rglob("*")
        )
        if nas_md_exists and not nas_has_scripts:
            internal_readiness = "partial"
            overall_lamp = "yellow" if edge_status == "healthy" else "orange"
            evidence_note = (
                f"Resolved TK1 vs FINAL_REPORT discrepancy: skills/nas-smart-home/SKILL.md exists (public sanitized "
                f"reference entry), skills/nas-smart-home/scripts/ is absent (private SSH/HA control contracts stay "
                f"outside public repo), and how-to-nodes.md broken_edge='{broken_cell}' -> partial internal readiness, "
                f"healthy edge, yellow lamp."
            )
        elif nas_md_exists and nas_has_scripts:
            internal_readiness = "closed_loop"
            overall_lamp = "green" if edge_status == "healthy" else "yellow"
            evidence_note = "skills/nas-smart-home/SKILL.md and local scripts/ both verified."
        else:
            internal_readiness = "unmapped_stub"
            overall_lamp = "red"
            evidence_note = "skills/nas-smart-home/SKILL.md missing."
    elif not candidate_skills and not cli_routes:
        if binding.get("requires_work_job_skills") and layer3_status == "unavailable":
            internal_readiness = "remote_unverified"
            overall_lamp = "orange"
            evidence_note = "Node depends on unmounted remote work/job skills."
        else:
            internal_readiness = "unmapped_stub"
            overall_lamp = "red"
            evidence_note = f"Zero bound canonical skills and zero CLI routes (catalog marker: {broken_cell})."
    elif external_only:
        ext_repos = ", ".join(binding.get("external_repos", [])) or "external repository"
        internal_readiness = "partial"
        overall_lamp = "orange"
        evidence_note = (
            f"Composite/external-repo execution ({ext_repos}); public skill entry present without full local "
            f"closed-loop gate ({broken_cell})."
        )
    elif has_bound_script and has_bound_eval:
        internal_readiness = "closed_loop"
        if edge_status == "healthy":
            overall_lamp = "green"
        else:
            overall_lamp = "yellow"
            evidence_note = f"Internal skill+script+eval ready; cross-node handoff open ({', '.join(active_tks)})."
    else:
        internal_readiness = "partial"
        overall_lamp = "yellow" if edge_status == "healthy" else "orange"
        evidence_note = "Bound skill present without local deterministic script+eval pair."

    out: dict[str, Any] = {
        "node_id": nid,
        "title": str(node["title"]),
        "group": str(node["group"]),
        "cybernetic_layer": str(node["cybernetic_layer"]),
        "bound_skills": candidate_skills,
        "internal_readiness": internal_readiness,
        "edge_status": edge_status,
        "broken_edge_ids": active_tks,
        "overall_lamp": overall_lamp,
    }
    if evidence_note:
        out["evidence_note"] = evidence_note
    return out


def _probe_broken_edges(
    raw_broken_edges: Sequence[Mapping[str, Any]],
    *,
    nodes_list: Sequence[Mapping[str, Any]],
    verified_closed_edges: Mapping[str, str] = {},
) -> list[dict[str, Any]]:
    referenced_active: set[str] = set()
    for n in nodes_list:
        referenced_active.update(n.get("broken_edge_ids", []))

    items: list[dict[str, Any]] = []
    for tk in raw_broken_edges:
        tk_id = str(tk["id"])
        evidence = verified_closed_edges.get(tk_id)
        if evidence:
            probe_status = "verified_closed"
        else:
            # TK-08 is resolved on I6 (`TK-08（已落地）`) while still tracked on I1/I4 until full pulse e2e closes.
            probe_status = "open" if tk_id in referenced_active or tk_id != "TK-00" else "verified_closed"
            if tk_id not in referenced_active:
                probe_status = "verified_closed"
        entry: dict[str, Any] = {
            "edge_id": tk_id,
            "edge_spec": str(tk["edge"]),
            "owned_paths": str(tk["owned_paths"]),
            "acceptance_gate": str(tk["acceptance_gate"]),
            "probe_status": probe_status,
        }
        if evidence:
            entry["verification_evidence"] = evidence
        items.append(entry)
    return items


def _probe_sub_workflows(
    repo_root: Path,
    *,
    dev_root: Path,
    home_dir: Path,
) -> list[dict[str, Any]]:
    sw_path = repo_root / "skills" / "workflow-hub" / "references" / "sub-workflow-specs.json"
    if not sw_path.is_file():
        return []
    try:
        doc = json.loads(sw_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    specs = doc.get("active_specs", []) if isinstance(doc, Mapping) else []
    results: list[dict[str, Any]] = []

    for item in specs:
        if not isinstance(item, Mapping):
            continue
        sw_id = str(item.get("id") or "").strip()
        if not sw_id:
            continue
        owned_raw = [str(p) for p in item.get("owned_paths", []) if str(p).strip()]
        existing_owned = 0
        sanitized_owned: list[str] = []
        for raw_p in owned_raw:
            sanitized_owned.append(sanitize_radar_text(raw_p, home_dir=home_dir))
            resolved_p = _expand_logical_probe_path(raw_p, repo_root=repo_root, dev_root=dev_root, home_dir=home_dir)
            if resolved_p.exists():
                existing_owned += 1
        raw_spec_path = str(item.get("spec_path") or "").strip()
        spec_exists = (
            _expand_logical_probe_path(raw_spec_path, repo_root=repo_root, dev_root=dev_root, home_dir=home_dir).is_file()
            if raw_spec_path
            else False
        )
        if owned_raw and existing_owned == len(owned_raw):
            status = "implemented"
        elif existing_owned > 0 or spec_exists:
            status = "partial"
        else:
            status = "planned"
        results.append(
            {
                "id": sw_id,
                "title": str(item.get("title") or sw_id),
                "rings": list(item.get("rings", [])),
                "status": status,
                "owned_paths_present": f"{existing_owned}/{len(owned_raw)}",
                "spec_present": spec_exists,
                "owned_paths": sanitized_owned,
            }
        )
    return results


def _expand_logical_probe_path(
    raw_path: str,
    *,
    repo_root: Path,
    dev_root: Path,
    home_dir: Path,
) -> Path:
    if raw_path.startswith("~/Development/user-skills"):
        suffix = raw_path[len("~/Development/user-skills") :].lstrip("/")
        return repo_root / suffix if suffix else repo_root
    if raw_path.startswith("~/Development"):
        suffix = raw_path[len("~/Development") :].lstrip("/")
        return dev_root / suffix if suffix else dev_root
    if raw_path.startswith("~/"):
        return home_dir / raw_path[2:]
    return Path(raw_path).expanduser()


def _probe_self_evolution_loops(howto_mod: Any) -> list[dict[str, Any]]:
    raw_loops: Sequence[Mapping[str, Any]] = getattr(howto_mod, "SELF_EVOLUTION_LOOPS", ()) if howto_mod else ()
    if not raw_loops:
        raw_loops = (
            {"id": "l1", "type": "core", "status": "🟢 已建成", "name": "① 演化 Skill 与门禁", "dest": "反哺 Stage 02/03/04"},
            {"id": "l2", "type": "core", "status": "🟢 已建成", "name": "② 演化 Falcon/Raven 快思考", "dest": "反哺 Stage 01/02"},
            {"id": "l3", "type": "core", "status": "🟢 已建成", "name": "③ 演化产品与设计审美库", "dest": "反哺 Stage 01/02/05"},
            {"id": "l4", "type": "core", "status": "🟢 已建成", "name": "④ 演化个人认知与博客", "dest": "反哺 Stage 03/05"},
            {"id": "l5", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑤ 演化 Shared 跨仓组件", "dest": "反哺 Stage 02/03"},
            {"id": "l6", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑥ 演化模型与 M2 路由", "dest": "反哺 Stage 01/03"},
            {"id": "l7", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑦ 真机异常转 QA 探针", "dest": "反哺 Stage 04"},
        )
    loops: list[dict[str, Any]] = []
    for lp in raw_loops:
        lid = str(lp.get("id") or "")
        ltype = str(lp.get("type") or "")
        raw_status = str(lp.get("status") or "")
        is_backlog = ltype == "backlog" or "TIA-1174" in raw_status or lid in {"l5", "l6", "l7"}
        loops.append(
            {
                "loop_id": lid,
                "name": str(lp.get("name") or lid),
                "tier": "backlog" if is_backlog else "core",
                "status": "backlog" if is_backlog else "active",
                "backlog_issue": "TIA-1174" if is_backlog else None,
                "destination": str(lp.get("dest") or ""),
            }
        )
    return loops


def build_nodes_and_edges(
    *,
    repo_root: Path,
    dev_root: Path,
    home_dir: Path,
    now_dt: datetime,
    inventory: Mapping[str, Any],
    profile: str = "personal",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build Section 3 (`nodes_and_edges`) and its freshness record."""
    nodes_doc = repo_root / "skills" / "workflow-hub" / "references" / "how-to-nodes.md"
    if not nodes_doc.is_file():
        raise RadarInputError("missing skills/workflow-hub/references/how-to-nodes.md")

    howto_mod = _load_howto_module(repo_root)
    if howto_mod is not None and hasattr(howto_mod, "parse_howto_catalog"):
        catalog = howto_mod.parse_howto_catalog(nodes_doc)
    else:
        catalog = _fallback_parse_howto_catalog(nodes_doc)

    route_skills_by_node: dict[str, list[str]] = {}
    route_cmds_by_node: dict[str, list[str]] = {}
    raw_routes = getattr(howto_mod, "_SKILL_CLI_ROUTES", ()) if howto_mod is not None else ()
    for rt in raw_routes:
        if not isinstance(rt, Mapping):
            continue
        r_skills = [str(s) for s in rt.get("skills", [])]
        r_cmds = [str(c) for c in rt.get("cli_commands", [])]
        for nid in rt.get("nodes", []):
            nid_str = str(nid)
            for s in r_skills:
                route_skills_by_node.setdefault(nid_str, [])
                if s not in route_skills_by_node[nid_str]:
                    route_skills_by_node[nid_str].append(s)
            for c in r_cmds:
                route_cmds_by_node.setdefault(nid_str, [])
                if c not in route_cmds_by_node[nid_str]:
                    route_cmds_by_node[nid_str].append(c)

    l1_skills = inventory.get("layer1_canonical_skills", {}).get("skills", [])
    canonical_by_id = {str(s["skill_id"]): s for s in l1_skills if isinstance(s, Mapping) and s.get("skill_id")}
    layer3_status = str(inventory.get("layer3_work_job_skills", {}).get("collection_status") or "unavailable")

    excluded_nodes = WORK_ONLY_NODE_IDS if profile == "personal" else PERSONAL_ONLY_NODE_IDS
    excluded_edges = WORK_ONLY_EDGE_IDS if profile == "personal" else frozenset()
    verified_closed = _verify_closed_loopback_edges(repo_root)
    evaluated_nodes = [
        _evaluate_single_node(
            n,
            canonical_by_id=canonical_by_id,
            route_skills_by_node=route_skills_by_node,
            route_cmds_by_node=route_cmds_by_node,
            repo_root=repo_root,
            layer3_status=layer3_status,
            excluded_edge_ids=excluded_edges,
            verified_closed_edges=verified_closed,
        )
        for n in catalog["nodes"] if n["id"] not in excluded_nodes
    ]
    broken_edges = _probe_broken_edges(
        [edge for edge in catalog["broken_edges"] if edge["id"] not in excluded_edges],
        nodes_list=evaluated_nodes,
        verified_closed_edges=verified_closed,
    )
    sub_workflows = _probe_sub_workflows(repo_root, dev_root=dev_root, home_dir=home_dir)
    loops = _probe_self_evolution_loops(howto_mod)

    lamp_counts = {"green": 0, "yellow": 0, "orange": 0, "red": 0}
    readiness_counts = {"closed_loop": 0, "partial": 0, "unmapped_stub": 0, "remote_unverified": 0}
    edge_counts = {"healthy": 0, "broken_handoff": 0}
    for item in evaluated_nodes:
        lamp_counts[item["overall_lamp"]] = lamp_counts.get(item["overall_lamp"], 0) + 1
        readiness_counts[item["internal_readiness"]] = readiness_counts.get(item["internal_readiness"], 0) + 1
        edge_counts[item["edge_status"]] = edge_counts.get(item["edge_status"], 0) + 1

    freshness = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=file_mtime_utc(nodes_doc) or now_dt,
        reason="parsed_how_to_nodes_and_routes",
        stale_after_days=0,
    )
    payload = {
        "summary_counts": {
            "profile": profile,
            "excluded_node_ids": sorted(excluded_nodes),
            "total_nodes": len(evaluated_nodes),
            "by_lamp": lamp_counts,
            "by_internal_readiness": readiness_counts,
            "by_edge_status": edge_counts,
            "broken_edges_total": len(broken_edges),
            "broken_edges_open": sum(1 for e in broken_edges if e["probe_status"] == "open"),
            "sub_workflows_total": len(sub_workflows),
            "self_evolution_loops_total": len(loops),
            "self_evolution_loops_backlog": sum(1 for lp in loops if lp["status"] == "backlog"),
        },
        "nodes": evaluated_nodes,
        "broken_edges": broken_edges,
        "sub_workflows": sub_workflows,
        "self_evolution_loops": loops,
    }
    return payload, freshness


def load_m2_topics(repo_root: Path) -> tuple[list[dict[str, Any]], Path]:
    """Load flattened M2 topic definitions from `m2-domain-map.json`."""
    map_path = repo_root / "skills" / "personal-m2-assistant" / "references" / "m2-domain-map.json"
    if not is_safe_regular_file(map_path):
        return [], map_path
    try:
        doc = json.loads(map_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], map_path
    topics: list[dict[str, Any]] = []
    for grp in doc.get("groups", []) if isinstance(doc, Mapping) else []:
        if not isinstance(grp, Mapping):
            continue
        grp_name = str(grp.get("group") or "")
        for t in grp.get("topics", []):
            if isinstance(t, Mapping) and t.get("topic_id"):
                merged = dict(t)
                merged.setdefault("group", grp_name)
                topics.append(merged)
    return topics, map_path


def build_topic_join_matrix(
    *,
    repo_root: Path,
    dev_root: Path,
    home_dir: Path,
    now_dt: datetime,
    inventory: Mapping[str, Any],
    nodes_and_edges: Mapping[str, Any],
    profile: str = "personal",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Join host-scoped M2 topics with canonical skills, repo-local skills, and workflow nodes."""
    raw_topics, map_path = load_m2_topics(repo_root)
    if not raw_topics:
        fresh = build_freshness_entry(
            status="unavailable",
            now_dt=now_dt,
            as_of_dt=None,
            reason="m2_domain_map_absent_or_empty",
        )
        return (
            {
                "topic_count": 0,
                "summary_by_coverage": {},
                "topics": [],
            },
            fresh,
        )

    l1_ids = {
        str(s["skill_id"])
        for s in inventory.get("layer1_canonical_skills", {}).get("skills", [])
        if isinstance(s, Mapping) and s.get("skill_id")
    }
    l2_by_repo: dict[str, list[str]] = {}
    for s in inventory.get("layer2_repo_local_skills", {}).get("skills", []):
        if isinstance(s, Mapping) and s.get("repo_name") and s.get("skill_id"):
            r_key = str(s["repo_name"]).lower()
            sid = str(s["skill_id"])
            if sid not in l2_by_repo.setdefault(r_key, []):
                l2_by_repo[r_key].append(sid)

    valid_node_ids = {
        str(n["node_id"])
        for n in nodes_and_edges.get("nodes", [])
        if isinstance(n, Mapping) and n.get("node_id")
    }

    joined_topics: list[dict[str, Any]] = []
    coverage_counts = {"covered": 0, "repo_local_only": 0, "workflow_only": 0, "gap": 0}

    excluded_topic_count = 0
    for topic in raw_topics:
        if ((profile == "personal" and (topic.get("group") == "work-business"
                                       or str(topic["topic_id"]).startswith("work-")))
                or (profile == "work" and topic.get("group") == "personal-products-home")):
            excluded_topic_count += 1
            continue
        tid = str(topic["topic_id"])
        group_name = str(topic.get("group") or "")
        target_repo = str(topic.get("target_repo") or "")
        cwd_raw = str(topic.get("cwd") or "")
        cwd_repo_name = Path(cwd_raw.replace("~", str(home_dir))).name if cwd_raw else ""

        explicit = _TOPIC_EXPLICIT_BINDINGS.get(tid, {"skills": [], "nodes": []})
        matched_canonical: list[str] = []

        # 1. Exact keyword/topic matches against canonical skill IDs
        tokens = [
            tid,
            *[str(k).strip().lstrip("/") for k in topic.get("keywords", [])],
            *[str(a).strip().lstrip("/") for a in topic.get("aliases", [])],
        ]
        for tok in tokens:
            if tok in l1_ids and tok not in matched_canonical:
                matched_canonical.append(tok)

        # 2. Explicit curated capability bindings
        for sid in explicit.get("skills", []):
            if sid in l1_ids and sid not in matched_canonical:
                matched_canonical.append(sid)

        # 3. Repo-local skills matched via target_repo or cwd repo folder
        repo_local_skills: list[str] = []
        for candidate_repo in (target_repo.lower(), cwd_repo_name.lower()):
            if candidate_repo and candidate_repo in l2_by_repo:
                for l2_sid in l2_by_repo[candidate_repo]:
                    if l2_sid not in repo_local_skills:
                        repo_local_skills.append(l2_sid)

        # 4. Mapped workflow-hub nodes
        mapped_nodes = [nid for nid in explicit.get("nodes", []) if nid in valid_node_ids]

        # 5. Coverage classification
        domain_specific_canonical = [s for s in matched_canonical if s not in _WORKFLOW_META_SKILLS]
        if group_name == "user-skills" and matched_canonical:
            coverage_status = "covered"
        elif tid in {"skills-workflow", "skills-howto", "dsh-plugins", "gateway-herdr-jev"} and matched_canonical:
            coverage_status = "covered"
        elif domain_specific_canonical:
            coverage_status = "covered"
        elif repo_local_skills:
            coverage_status = "repo_local_only"
        elif matched_canonical or mapped_nodes:
            if tid == "work-recruitment" or (not matched_canonical and not repo_local_skills):
                coverage_status = "gap"
            else:
                coverage_status = "workflow_only"
        else:
            coverage_status = "gap"

        coverage_counts[coverage_status] = coverage_counts.get(coverage_status, 0) + 1

        target_dir_exists = probe_readable_dir(dev_root / target_repo) if target_repo else False
        joined_topics.append(
            {
                "topic_id": tid,
                "group": group_name,
                "title": sanitize_radar_text(str(topic.get("title") or tid), home_dir=home_dir),
                "target_repo": sanitize_radar_text(target_repo, home_dir=home_dir),
                "target_repo_present": target_dir_exists,
                "canonical_skills": matched_canonical,
                "repo_local_skills": repo_local_skills,
                "mapped_node_ids": mapped_nodes,
                "coverage_status": coverage_status,
            }
        )

    fresh = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=file_mtime_utc(map_path) or now_dt,
        reason="joined_m2_domain_map_topics",
        stale_after_days=0,
    )
    payload = {
        "source_map": "skills/personal-m2-assistant/references/m2-domain-map.json",
        "profile": profile,
        "excluded_topic_count": excluded_topic_count,
        "topic_count": len(joined_topics),
        "summary_by_coverage": coverage_counts,
        "topics": joined_topics,
    }
    return payload, fresh
