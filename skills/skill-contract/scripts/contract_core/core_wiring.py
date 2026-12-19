"""Canonical skill wiring & elastic tree metadata lock for `skill_contract.py audit`.

Prevents newly authored canonical skills under `skills/*/SKILL.md` from becoming
silent orphans, and validates `SKILL_TREE_METADATA` entries (`attach_to`,
`trigger_mode`, and authoritative role names against `runtime-profiles.yaml` +
allowed entry aliases).
"""
from __future__ import annotations

import ast
from pathlib import Path
import re
from typing import Any

WIRING_REMEDIATION_TARGETS = (
    "skills/howto/scripts/skill_tree.py (SKILL_TREE_METADATA)",
    "skills/howto/scripts/howto_reuse_rules.py (REUSE_SKILL_RULES or STANDALONE_SKILL_ROUTES)",
    "skills/howto/scripts/howto_map_sink.py (FLOW_MAP_SCENARIOS)",
    "skills/howto/scripts/howto_flow.py (_CYBERNETIC_PYRAMID or _SKILL_CLI_ROUTES)",
)

VALID_ATTACH_TO = frozenset({
    "orchestration",
    "design",
    "dev",
    "qa_release",
    "ops_board",
    "meta_rsi",
    "standalone",
})
VALID_TRIGGER_MODES = frozenset({
    "gate_first",
    "prompt_on_demand",
    "standalone",
})
ENTRY_ALIAS_ROLES = frozenset({"m3", "m2", "specialist"})
DEFAULT_RUNTIME_ROLES = frozenset({
    "team_lead",
    "planner",
    "arbitration",
    "explorer",
    "writer",
    "code_reviewer",
    "planner_reviewer",
    "designer",
    "fresh_eyes",
    "pr_monitor",
    "mechanical",
    "research_primary",
    "research_co",
    "research_arbiter",
})


def _load_authoritative_roles(repo_root: Path) -> set[str]:
    """Extract canonical roles from `skills/team-lead/references/runtime-profiles.yaml` + entry aliases."""
    roles: set[str] = set(DEFAULT_RUNTIME_ROLES) | set(ENTRY_ALIAS_ROLES)
    rp = repo_root / "skills" / "team-lead" / "references" / "runtime-profiles.yaml"
    if not rp.is_file():
        return roles
    try:
        text = rp.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return roles
    extracted: set[str] = set()
    # Parse flow-style role lists (`roles: [a, b, c]`) and tier lists (`strong: [a, b]`)
    for match in re.finditer(r"^\s*(?:roles|strong|mid|worker|research)\s*:\s*\[([^\]]+)\]", text, re.MULTILINE):
        for raw_tok in match.group(1).split(","):
            tok = raw_tok.strip().strip("\"'")
            if tok and re.fullmatch(r"[a-z][a-z0-9_]*", tok):
                extracted.add(tok)
    if extracted:
        return extracted | set(ENTRY_ALIAS_ROLES)
    return roles


def _extract_string_literals_from_assign(tree: ast.AST, target_names: set[str]) -> set[str]:
    """Static AST extraction of skill slug literals inside named top-level rule constants."""
    found: set[str] = set()

    def _walk_value(node: ast.AST, *, collect_dict_keys: bool = False) -> None:
        if isinstance(node, ast.Dict):
            for key_node, val_node in zip(node.keys, node.values):
                if collect_dict_keys and isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                    slug = key_node.value.strip()
                    if slug:
                        found.add(slug)
                if isinstance(key_node, ast.Constant) and key_node.value in {"skill", "skills"}:
                    if isinstance(val_node, ast.Constant) and isinstance(val_node.value, str):
                        slug = val_node.value.strip().split()[0]
                        if slug:
                            found.add(slug)
                    elif isinstance(val_node, (ast.List, ast.Tuple, ast.Set)):
                        for elt in val_node.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                slug = elt.value.strip().split()[0]
                                if slug:
                                    found.add(slug)
                else:
                    _walk_value(val_node, collect_dict_keys=False)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for elt in node.elts:
                _walk_value(elt, collect_dict_keys=False)

    for stmt in getattr(tree, "body", ()):
        name = None
        value = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name = stmt.target.id
            value = stmt.value
        if name in target_names and value is not None:
            _walk_value(value, collect_dict_keys=(name in {"STANDALONE_SKILL_ROUTES", "SKILL_TREE_METADATA"}))
    return found


def _collect_wired_skills_from_file(path: Path, target_names: set[str]) -> set[str]:
    if not path.is_file():
        return set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError):
        return set()
    return _extract_string_literals_from_assign(tree, target_names)


def _extract_skill_tree_metadata_ast(path: Path) -> tuple[dict[str, dict[str, Any]], bool]:
    """Safely extract `SKILL_TREE_METADATA` literal dict via `ast.literal_eval` without importing."""
    if not path.is_file():
        return {}, False
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError):
        return {}, False
    for stmt in getattr(tree, "body", ()):
        name = None
        value = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name = stmt.target.id
            value = stmt.value
        if name == "SKILL_TREE_METADATA" and value is not None:
            try:
                parsed = ast.literal_eval(value)
            except (ValueError, SyntaxError):
                return {}, True
            if isinstance(parsed, dict):
                return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}, True
            return {}, True
    return {}, False


def validate_skill_tree_metadata(
    repo_root: Path,
    canonical_packages: list[Path],
) -> list[dict[str, Any]]:
    """Validate every entry in `skills/howto/scripts/skill_tree.py` (`SKILL_TREE_METADATA`)
    for valid `attach_to`, `trigger_mode`, authoritative role names, and full canonical coverage.
    """
    skill_tree_py = repo_root / "skills" / "howto" / "scripts" / "skill_tree.py"
    metadata, present = _extract_skill_tree_metadata_ast(skill_tree_py)
    if not present:
        return []

    findings: list[dict[str, Any]] = []
    valid_roles = _load_authoritative_roles(repo_root)
    rel_file = "skills/howto/scripts/skill_tree.py"

    for pkg in canonical_packages:
        name = pkg.name
        if name not in metadata:
            findings.append({
                "skill": name,
                "code": "unwired-canonical-skill",
                "file": rel_file,
                "detail": (
                    f"Canonical skill '{name}' is missing from SKILL_TREE_METADATA in {rel_file}."
                ),
            })

    for skill_name, entry in sorted(metadata.items()):
        attach_to = str(entry.get("attach_to") or "").strip()
        if attach_to not in VALID_ATTACH_TO:
            findings.append({
                "skill": skill_name,
                "code": "invalid-skill-tree-metadata",
                "file": rel_file,
                "detail": (
                    f"Skill '{skill_name}' has invalid attach_to '{attach_to}'; "
                    f"expected one of {sorted(VALID_ATTACH_TO)}."
                ),
            })

        trigger_mode = str(entry.get("trigger_mode") or "").strip()
        if trigger_mode not in VALID_TRIGGER_MODES:
            findings.append({
                "skill": skill_name,
                "code": "invalid-skill-tree-metadata",
                "file": rel_file,
                "detail": (
                    f"Skill '{skill_name}' has invalid trigger_mode '{trigger_mode}'; "
                    f"expected one of {sorted(VALID_TRIGGER_MODES)}."
                ),
            })

        primary_roles = entry.get("primary_roles")
        reference_roles = entry.get("reference_roles")
        if not isinstance(primary_roles, (list, tuple, set)) or not primary_roles:
            findings.append({
                "skill": skill_name,
                "code": "invalid-skill-tree-metadata",
                "file": rel_file,
                "detail": f"Skill '{skill_name}' must declare non-empty primary_roles.",
            })
        else:
            invalid_primary = sorted(str(r) for r in primary_roles if str(r) not in valid_roles)
            if invalid_primary:
                findings.append({
                    "skill": skill_name,
                    "code": "invalid-skill-tree-role",
                    "file": rel_file,
                    "detail": (
                        f"Skill '{skill_name}' declares unknown primary_roles {invalid_primary}; "
                        f"roles must come from runtime-profiles.yaml or {sorted(ENTRY_ALIAS_ROLES)}."
                    ),
                })

        if reference_roles is not None:
            if not isinstance(reference_roles, (list, tuple, set)):
                findings.append({
                    "skill": skill_name,
                    "code": "invalid-skill-tree-metadata",
                    "file": rel_file,
                    "detail": f"Skill '{skill_name}' reference_roles must be a tuple/list of role names.",
                })
            else:
                invalid_ref = sorted(str(r) for r in reference_roles if str(r) not in valid_roles)
                if invalid_ref:
                    findings.append({
                        "skill": skill_name,
                        "code": "invalid-skill-tree-role",
                        "file": rel_file,
                        "detail": (
                            f"Skill '{skill_name}' declares unknown reference_roles {invalid_ref}; "
                            f"roles must come from runtime-profiles.yaml or {sorted(ENTRY_ALIAS_ROLES)}."
                        ),
                    })
                if isinstance(primary_roles, (list, tuple, set)):
                    overlap = sorted(set(str(r) for r in primary_roles) & set(str(r) for r in reference_roles))
                    if overlap:
                        findings.append({
                            "skill": skill_name,
                            "code": "invalid-skill-tree-role",
                            "file": rel_file,
                            "detail": (
                                f"Skill '{skill_name}' lists role(s) {overlap} in both primary_roles and reference_roles."
                            ),
                        })

    return findings


def collect_wired_canonical_skills(repo_root: Path) -> tuple[set[str], bool]:
    """Return `(wired_skill_names, registry_present)` from authoritative `howto` routing tables."""
    howto_scripts = repo_root / "skills" / "howto" / "scripts"
    skill_tree_py = howto_scripts / "skill_tree.py"
    reuse_rules_py = howto_scripts / "howto_reuse_rules.py"
    map_sink_py = howto_scripts / "howto_map_sink.py"
    flow_py = howto_scripts / "howto_flow.py"

    if not any(p.is_file() for p in (skill_tree_py, reuse_rules_py, map_sink_py, flow_py)):
        return set(), False

    wired: set[str] = set()
    wired |= _collect_wired_skills_from_file(skill_tree_py, {"SKILL_TREE_METADATA"})
    wired |= _collect_wired_skills_from_file(
        reuse_rules_py, {"REUSE_SKILL_RULES", "STANDALONE_SKILL_ROUTES"}
    )
    wired |= _collect_wired_skills_from_file(
        map_sink_py, {"REUSE_SKILL_RULES", "STANDALONE_SKILL_ROUTES", "FLOW_MAP_SCENARIOS"}
    )
    wired |= _collect_wired_skills_from_file(
        flow_py, {"_CYBERNETIC_PYRAMID", "_SKILL_CLI_ROUTES"}
    )
    return wired, True


def check_canonical_skill_wiring(
    repo_root: Path,
    canonical_packages: list[Path],
) -> list[dict[str, Any]]:
    """Flag any canonical skill missing from `howto` routing tables or carrying invalid tree metadata."""
    wired, registry_present = collect_wired_canonical_skills(repo_root)
    if not registry_present:
        return []
    findings: list[dict[str, Any]] = []
    seen_unwired: set[str] = set()
    for pkg in canonical_packages:
        name = pkg.name
        if name not in wired:
            seen_unwired.add(name)
            findings.append(
                {
                    "skill": name,
                    "code": "unwired-canonical-skill",
                    "file": f"skills/{name}/SKILL.md",
                    "detail": (
                        f"Canonical skill '{name}' is not wired into any authoritative howto routing/reuse table "
                        f"({'; '.join(WIRING_REMEDIATION_TARGETS)})."
                    ),
                }
            )
    for tree_finding in validate_skill_tree_metadata(repo_root, canonical_packages):
        if tree_finding.get("code") == "unwired-canonical-skill" and tree_finding.get("skill") in seen_unwired:
            continue
        findings.append(tree_finding)
    return findings
