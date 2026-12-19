"""Canonical skill wiring lock (`unwired-canonical-skill`) for `skill_contract.py audit`.

Prevents newly authored canonical skills under `skills/*/SKILL.md` from becoming
silent orphans that are never reachable from `howto`'s routing/reuse tables.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

WIRING_REMEDIATION_TARGETS = (
    "skills/howto/scripts/howto_reuse_rules.py (REUSE_SKILL_RULES or STANDALONE_SKILL_ROUTES)",
    "skills/howto/scripts/howto_map_sink.py (FLOW_MAP_SCENARIOS)",
    "skills/howto/scripts/howto_flow.py (_CYBERNETIC_PYRAMID or _SKILL_CLI_ROUTES)",
)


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
            _walk_value(value, collect_dict_keys=(name == "STANDALONE_SKILL_ROUTES"))
    return found


def _collect_wired_skills_from_file(path: Path, target_names: set[str]) -> set[str]:
    if not path.is_file():
        return set()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError):
        return set()
    return _extract_string_literals_from_assign(tree, target_names)


def collect_wired_canonical_skills(repo_root: Path) -> tuple[set[str], bool]:
    """Return `(wired_skill_names, registry_present)` from authoritative `howto` routing tables."""
    howto_scripts = repo_root / "skills" / "howto" / "scripts"
    reuse_rules_py = howto_scripts / "howto_reuse_rules.py"
    map_sink_py = howto_scripts / "howto_map_sink.py"
    flow_py = howto_scripts / "howto_flow.py"

    if not any(p.is_file() for p in (reuse_rules_py, map_sink_py, flow_py)):
        return set(), False

    wired: set[str] = set()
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
    """Flag any canonical skill under `skills/*/SKILL.md` missing from `howto` routing/reuse tables."""
    wired, registry_present = collect_wired_canonical_skills(repo_root)
    if not registry_present:
        return []
    findings: list[dict[str, Any]] = []
    for pkg in canonical_packages:
        name = pkg.name
        if name not in wired:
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
    return findings
