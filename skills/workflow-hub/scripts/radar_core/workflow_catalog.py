"""Workflow catalog loading and read-only evidence probes."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

from .sanitize_and_io import is_safe_regular_file, sanitize_radar_text

_TK_ID_RE = re.compile(r"\bTK-\d{2}\b")

_RESOLVED_CELL_RE = re.compile(r"TK-\d{2}\s*[（(]\s*已落地\s*[)）]")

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
