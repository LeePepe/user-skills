"""Canonical skill wiring & elastic tree metadata lock for `skill_contract.py audit`.

Prevents newly authored canonical skills under `skills/*/SKILL.md` from becoming
silent orphans, and strictly validates `SKILL_TREE_METADATA` (fail-closed):
  - When `howto` routing registry is present, `skills/howto/scripts/skill_tree.py`
    and its literal `SKILL_TREE_METADATA` dict MUST exist and parse cleanly.
  - `skills/team-lead/references/runtime-profiles.yaml` MUST exist and yield canonical
    roles (zero silent fallback to hardcoded role lists).
  - Exact 1:1 key parity with canonical skills (no missing skills, no orphan/extra keys).
  - Required fields (`attach_to`, `stacks`, `primary_roles`, `reference_roles`, `trigger_mode`)
    explicitly present and validly typed.
  - `primary_roles` and `reference_roles` MUST contain ONLY authoritative canonical roles
    from `skills/team-lead/references/runtime-profiles.yaml` (never CLI aliases like `m2`,
    `m3`, or `specialist`), with zero overlap between primary and reference.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re
from typing import Any

from skill_runtime.strict_yaml import (
    StrictYamlError,
    extract_canonical_roles_from_runtime_profiles,
)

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
REQUIRED_TREE_FIELDS = ("attach_to", "stacks", "primary_roles", "reference_roles", "trigger_mode")
_STACK_TAG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,24}$")


def _load_authoritative_roles(repo_root: Path) -> tuple[set[str], str | None]:
    """Extract canonical roles strictly from `skills/team-lead/references/runtime-profiles.yaml`
    using full YAML syntax + schema validation (strictly fail-closed).
    """
    rp = repo_root / "skills" / "team-lead" / "references" / "runtime-profiles.yaml"
    rel_rp = "skills/team-lead/references/runtime-profiles.yaml"
    try:
        extracted = extract_canonical_roles_from_runtime_profiles(rp)
    except StrictYamlError as exc:
        return set(), f"Authoritative role catalog '{rel_rp}' failed strict YAML/schema validation: {exc}"
    return extracted, None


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


def _extract_skill_tree_metadata_ast(path: Path) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    """Safely extract `SKILL_TREE_METADATA` literal dict via `ast.literal_eval` without importing.

    Returns `(metadata_dict, error_detail)` — strictly fail-closed on missing file, syntax error,
    missing `SKILL_TREE_METADATA` binding, or non-dict / un-evaluatable literal.
    """
    rel_file = "skills/howto/scripts/skill_tree.py"
    if not path.is_file():
        return None, f"Required skill mount tree registry '{rel_file}' is missing (fail-closed)."
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        return None, f"Unable to parse '{rel_file}' AST: {exc}"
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
            except (ValueError, SyntaxError) as exc:
                return None, f"SKILL_TREE_METADATA in '{rel_file}' is not a valid static literal dict: {exc}"
            if not isinstance(parsed, dict):
                return None, f"SKILL_TREE_METADATA in '{rel_file}' must be a dict literal (got {type(parsed).__name__})."
            bad_entries = [str(k) for k, v in parsed.items() if not isinstance(k, str) or not isinstance(v, dict)]
            if bad_entries:
                return None, f"SKILL_TREE_METADATA in '{rel_file}' has non-dict or non-string entries: {bad_entries}."
            return {str(k): v for k, v in parsed.items()}, None
    return None, f"SKILL_TREE_METADATA assignment is missing from '{rel_file}' (fail-closed)."


def validate_skill_tree_metadata(
    repo_root: Path,
    canonical_packages: list[Path],
) -> list[dict[str, Any]]:
    """Fail-closed validation of `skills/howto/scripts/skill_tree.py` (`SKILL_TREE_METADATA`):
    - Rejects missing/unparseable `skill_tree.py` or `SKILL_TREE_METADATA`.
    - Rejects missing/unparseable `skills/team-lead/references/runtime-profiles.yaml`.
    - Enforces exact 1:1 key parity with canonical skills, all required fields explicitly present
      & valid, and roles strictly sourced from `runtime-profiles.yaml`.
    """
    rel_file = "skills/howto/scripts/skill_tree.py"
    skill_tree_py = repo_root / "skills" / "howto" / "scripts" / "skill_tree.py"
    findings: list[dict[str, Any]] = []

    metadata, parse_err = _extract_skill_tree_metadata_ast(skill_tree_py)
    if parse_err is not None or metadata is None:
        findings.append({
            "skill": "howto",
            "code": "invalid-skill-tree-metadata",
            "file": rel_file,
            "detail": parse_err or f"Unable to load SKILL_TREE_METADATA from {rel_file}.",
        })
        return findings

    valid_roles, roles_err = _load_authoritative_roles(repo_root)
    if roles_err is not None or not valid_roles:
        findings.append({
            "skill": "team-lead",
            "code": "invalid-skill-tree-role",
            "file": "skills/team-lead/references/runtime-profiles.yaml",
            "detail": roles_err or "Authoritative runtime-profiles.yaml roles unavailable (fail-closed).",
        })
        return findings

    canonical_names = {pkg.name for pkg in canonical_packages}

    for name in sorted(canonical_names - set(metadata.keys())):
        findings.append({
            "skill": name,
            "code": "unwired-canonical-skill",
            "file": rel_file,
            "detail": f"Canonical skill '{name}' is missing from SKILL_TREE_METADATA in {rel_file}.",
        })

    for extra_name in sorted(set(metadata.keys()) - canonical_names):
        findings.append({
            "skill": extra_name,
            "code": "invalid-skill-tree-metadata",
            "file": rel_file,
            "detail": (
                f"Orphan key '{extra_name}' in SKILL_TREE_METADATA does not correspond to any canonical "
                f"skills/*/SKILL.md package."
            ),
        })

    for skill_name, entry in sorted(metadata.items()):
        missing_fields = [field for field in REQUIRED_TREE_FIELDS if field not in entry]
        if missing_fields:
            findings.append({
                "skill": skill_name,
                "code": "invalid-skill-tree-metadata",
                "file": rel_file,
                "detail": (
                    f"Skill '{skill_name}' is missing required SKILL_TREE_METADATA field(s): "
                    f"{', '.join(missing_fields)}."
                ),
            })

        attach_to = str(entry.get("attach_to") or "").strip() if "attach_to" in entry else ""
        if "attach_to" in entry and attach_to not in VALID_ATTACH_TO:
            findings.append({
                "skill": skill_name,
                "code": "invalid-skill-tree-metadata",
                "file": rel_file,
                "detail": (
                    f"Skill '{skill_name}' has invalid attach_to '{attach_to}'; "
                    f"expected one of {sorted(VALID_ATTACH_TO)}."
                ),
            })

        if "stacks" in entry:
            stacks_val = entry.get("stacks")
            if not isinstance(stacks_val, (list, tuple)) or any(
                not isinstance(s, str) or not _STACK_TAG_RE.fullmatch(s)
                for s in stacks_val
            ):
                findings.append({
                    "skill": skill_name,
                    "code": "invalid-skill-tree-metadata",
                    "file": rel_file,
                    "detail": (
                        f"Skill '{skill_name}' stacks must be a tuple/list of lowercase stack identifiers "
                        f"(got {stacks_val!r})."
                    ),
                })

        trigger_mode = str(entry.get("trigger_mode") or "").strip() if "trigger_mode" in entry else ""
        if "trigger_mode" in entry and trigger_mode not in VALID_TRIGGER_MODES:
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
        if "primary_roles" in entry:
            if not isinstance(primary_roles, (list, tuple)) or not primary_roles or any(not isinstance(r, str) for r in primary_roles):
                findings.append({
                    "skill": skill_name,
                    "code": "invalid-skill-tree-metadata",
                    "file": rel_file,
                    "detail": f"Skill '{skill_name}' must declare non-empty tuple/list of string primary_roles.",
                })
            else:
                invalid_primary = sorted(r for r in primary_roles if r not in valid_roles)
                if invalid_primary:
                    findings.append({
                        "skill": skill_name,
                        "code": "invalid-skill-tree-role",
                        "file": rel_file,
                        "detail": (
                            f"Skill '{skill_name}' declares non-canonical primary_roles {invalid_primary}; "
                            f"must use exact roles from runtime-profiles.yaml."
                        ),
                    })

        if "reference_roles" in entry:
            reference_roles = entry.get("reference_roles")
            if not isinstance(reference_roles, (list, tuple)) or any(not isinstance(r, str) for r in reference_roles):
                findings.append({
                    "skill": skill_name,
                    "code": "invalid-skill-tree-metadata",
                    "file": rel_file,
                    "detail": f"Skill '{skill_name}' reference_roles must be a tuple/list of role name strings.",
                })
            else:
                invalid_ref = sorted(r for r in reference_roles if r not in valid_roles)
                if invalid_ref:
                    findings.append({
                        "skill": skill_name,
                        "code": "invalid-skill-tree-role",
                        "file": rel_file,
                        "detail": (
                            f"Skill '{skill_name}' declares non-canonical reference_roles {invalid_ref}; "
                            f"must use exact roles from runtime-profiles.yaml."
                        ),
                    })
                if isinstance(primary_roles, (list, tuple)):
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
    *,
    require_registry: bool = False,
) -> list[dict[str, Any]]:
    """Flag any canonical skill missing from `howto` routing tables, missing How-To registries,
    or carrying invalid tree metadata (strictly fail-closed).

    `require_registry=True` (or the presence of a `skills/howto` canonical package) guarantees
    that deleting ALL How-To registry scripts (`skill_tree.py`, `howto_reuse_rules.py`,
    `howto_map_sink.py`, `howto_flow.py`) produces an explicit `missing-howto-registry` finding
    instead of silently skipping wiring checks.
    """
    wired, registry_present = collect_wired_canonical_skills(repo_root)
    has_howto_pkg = any(pkg.name == "howto" for pkg in canonical_packages)
    if not registry_present:
        if require_registry or has_howto_pkg:
            return [
                {
                    "skill": "howto",
                    "code": "missing-howto-registry",
                    "file": "skills/howto/scripts/skill_tree.py",
                    "detail": (
                        "All authoritative How-To routing/tree registry files are missing under "
                        "skills/howto/scripts/ (expected skill_tree.py, howto_reuse_rules.py, "
                        "howto_map_sink.py, or howto_flow.py); wiring audit failed closed."
                    ),
                }
            ]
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
