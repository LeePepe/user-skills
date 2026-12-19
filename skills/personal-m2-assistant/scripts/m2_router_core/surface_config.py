"""Config-driven shared policy, split per-surface capability declarations, canonical role
truth source (`runtime-profiles.yaml`), and `role_dispatch` resolution for m2-router.

Resolution priority:
1. Split-directory mode (`--surface-config-dir` > `M2_ROUTER_CONFIG_DIR` > `~/.config/m2-router/`):
   loads `policy.yaml` and every `*.yaml` / `*.json` under `surfaces_dir` (default `./surfaces`).
2. Legacy single-file mode (`--surface-config <file>` > `M2_ROUTER_SURFACES_CONFIG` >
   `~/.config/m2-router/surfaces.yaml`): loads combined `policy` + `surfaces` + `routes`.
3. Built-in defaults (zero-crash fallback when no files exist).

Stdlib-only: parses JSON and the canonical YAML subset (including flow maps `{k: v}`,
flow lists `[a, b]`, and nested block mappings/sequences) without requiring PyYAML.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

from .pr_merge_and_sync import (
    DEFAULT_PR_MERGE_POLICY,
    REPO_OPERATOR_POLICY_PATH,
    format_pr_merge_policy_hint,
    init_surface_config,
    load_operator_delivery_policy,
    merge_pr_merge_policy,
    resolve_pr_merge_policy,
)
from .yaml_subset import parse_surface_config_text

DEFAULT_CONFIG_DIR = Path("~/.config/m2-router")
DEFAULT_POLICY_FILENAME = "policy.yaml"
DEFAULT_SURFACES_SUBDIR = "surfaces"
DEFAULT_SURFACES_CONFIG_PATH = Path("~/.config/m2-router/surfaces.yaml")
CONFIG_DIR_ENV_VAR = "M2_ROUTER_CONFIG_DIR"
SURFACES_CONFIG_ENV_VAR = "M2_ROUTER_SURFACES_CONFIG"

REPO_RUNTIME_PROFILES_PATH = (
    Path(__file__).resolve().parents[3] / "team-lead" / "references" / "runtime-profiles.yaml"
)

DEFAULT_CANONICAL_ROLES: dict[str, dict[str, str]] = {
    "team_lead": {"group": "group/steering", "tier": "strong", "access": "orchestrate"},
    "planner": {"group": "group/steering", "tier": "mid", "access": "plan_only"},
    "arbitration": {"group": "group/steering", "tier": "strong", "access": "arbitrate"},
    "explorer": {"group": "group/coding", "tier": "worker", "access": "read_only"},
    "writer": {"group": "group/coding", "tier": "worker", "access": "write_worktree"},
    "code_reviewer": {"group": "group/reviewing", "tier": "mid", "access": "read_only_cross_vendor"},
    "planner_reviewer": {"group": "group/reviewing", "tier": "mid", "access": "read_only"},
    "designer": {"group": "group/designer", "tier": "mid", "access": "design_only"},
    "fresh_eyes": {"group": "group/design-reviewing", "tier": "mid", "access": "read_only_visual"},
    "pr_monitor": {"group": "group/coding", "tier": "worker", "access": "monitor_only"},
    "mechanical": {"group": "group/coding", "tier": "worker", "access": "write_worktree"},
    "research_primary": {"group": "group/reviewing", "tier": "research", "access": "read_only"},
    "research_co": {"group": "group/reviewing", "tier": "research", "access": "read_only"},
    "specialist": {"group": "surface_native", "tier": "service", "access": "domain_channel"},
}

DEFAULT_ROLE_ENFORCEMENT_POLICY: dict[str, Any] = {
    "strict_role_separation": True,
    "require_plan_review_before_code": True,
    "allow_parallel_writers_on_disjoint_paths": True,
    "require_independent_cross_vendor_reviewer": True,
    "writer_cannot_self_merge_without_review": True,
    "planner_can_dispatch_readonly_explorer": True,
    "planner_explorer_max_fanout": 4,
    "explorer_strict_leaf_no_nesting": True,
    "two_level_plan_contract": True,
}

DEFAULT_SURFACES_CONFIG: dict[str, Any] = {
    "schema_version": 2,
    "policy": {
        "l0_direct_bypass": True,
        "router_max_lookup_rounds": 2,
        "auto_inject_reuse_manifest": True,
        "space_context_max_lines": 60,
        "role_enforcement": copy.deepcopy(DEFAULT_ROLE_ENFORCEMENT_POLICY),
        "ssot": {
            "work": "work-board",
            "personal": "linear",
            "privacy_wall": "one-way-work-board-never-leaks-out",
        },
        "operator_policy_ref": "~/.agents/skills/team-lead/references/operator-policy.json",
        "pr_merge": copy.deepcopy(DEFAULT_PR_MERGE_POLICY),
    },
    "roles_ref": {
        "canonical_source": "~/.agents/skills/team-lead/references/runtime-profiles.yaml",
        "canonical_roles": copy.deepcopy(DEFAULT_CANONICAL_ROLES),
    },
    "surfaces_dir": "./surfaces",
    "surfaces": {
        "orca": {
            "surface": "orca",
            "enabled": True,
            "ingress_bot": "Global Router",
            "bot_base_contract": "~/.config/m2-router/surfaces/orca-bot-base.md",
            "space_binding": "bot_chat",
            "chat_title_prefix": "[Space] ",
            "ephemeral_primitive": "current_chat_direct",
            "gate_primitive": "orca_item",
            "async_wait_primitive": "orca_automation",
            "code_backend": "orca_multi_role",
            "code_backend_fallback": "delegate:herdr",
            "primitives": {
                "space_binding": "bot_chat",
                "chat_title_prefix": "[Space] ",
                "ephemeral_primitive": "current_chat_direct",
                "gate_primitive": "orca_item",
                "async_wait_primitive": "orca_automation",
            },
            "specialists": {
                "email": "bot:Email Digest",
                "teams": "bot:Teams Summary",
            },
            "role_dispatch": {
                "explorer": {"primitive": "invoke_subagent", "subagent_type": "research", "worktree": "none", "read_only": True, "leaf_only": True, "parallel": True, "max_fanout": 4},
                "research_primary": {"primitive": "invoke_subagent", "subagent_type": "research", "worktree": "none", "read_only": True, "leaf_only": True, "parallel": True},
                "research_co": {"primitive": "invoke_subagent", "subagent_type": "research", "worktree": "none", "read_only": True, "leaf_only": True, "parallel": True},
                "planner": {"primitive": "bot_chat", "can_dispatch_readonly_explorer": True, "max_explorer_fanout": 4},
                "planner_reviewer": {"primitive": "orca_worker", "agent": "codex", "worktree": "none", "cross_vendor_from_runtime_profiles": True, "read_only": True},
                "code_reviewer": {"primitive": "orca_worker", "agent": "codex", "worktree": "new-child", "cross_vendor_from_runtime_profiles": True, "read_only": True},
                "fresh_eyes": {"primitive": "delegate_surface", "target_surface": "herdr"},
                "designer": {"primitive": "bot_chat"},
                "team_lead": {"primitive": "orca_multi_role", "plan_reviewer_agent": "codex", "code_reviewer_agent": "codex", "parallel_writers_max": 4, "fallback": {"primitive": "delegate_surface", "target_surface": "herdr"}},
                "writer": {"primitive": "orca_worker", "worktree": "new-child", "parallel_max": 4, "require_disjoint_owned_paths": True, "self_merge_allowed": False},
                "mechanical": {"primitive": "orca_worker", "worktree": "new-child"},
                "pr_monitor": {"primitive": "orca_automation", "command": "watch-pr"},
                "specialist": {"primitive": "orca_bot_handoff", "command": "orchestration send --to bot:<name>"},
            },
        },
        "cindy": {
            "surface": "cindy",
            "enabled": True,
            "space_binding": "cindy_session",
            "session_title_prefix": "[M2] ",
            "ephemeral_primitive": "cindy_subagent",
            "gate_primitive": "rich_ask_user",
            "async_wait_primitive": "cindy_scheduler",
            "persistent_team_primitive": "cindy_orca",
            "code_backend": "delegate:herdr",
            "primitives": {
                "space_binding": "cindy_session",
                "session_title_prefix": "[M2] ",
                "ephemeral_primitive": "cindy_subagent",
                "gate_primitive": "rich_ask_user",
                "async_wait_primitive": "cindy_scheduler",
                "persistent_team_primitive": "cindy_orca",
            },
            "role_dispatch": {
                "explorer": {"primitive": "cindy_subagent", "subagent_role": "scout", "async": True, "max_fanout": 8},
                "research_primary": {"primitive": "cindy_subagent", "subagent_role": "scout", "async": True},
                "research_co": {"primitive": "cindy_subagent", "subagent_role": "scout", "async": True},
                "planner": {"primitive": "cindy_subagent", "subagent_role": "planner", "async": True},
                "planner_reviewer": {"primitive": "cindy_subagent", "subagent_role": "reviewer", "async": True},
                "code_reviewer": {
                    "primitive": "cindy_subagent",
                    "subagent_role": "reviewer",
                    "async": True,
                    "cross_vendor_from_runtime_profiles": True,
                },
                "fresh_eyes": {"primitive": "delegate_surface", "target_surface": "herdr"},
                "designer": {"primitive": "cindy_session"},
                "team_lead": {"primitive": "delegate_surface", "target_surface": "herdr"},
                "writer": {"primitive": "delegate_surface", "target_surface": "herdr"},
                "mechanical": {"primitive": "delegate_surface", "target_surface": "herdr"},
                "pr_monitor": {"primitive": "cindy_scheduler", "pre_run_hook_required": True},
                "specialist": {
                    "primitive": "delegate_surface",
                    "target_surface": "orca",
                    "fallback_primitive": "read_headless_state",
                },
            },
        },
        "herdr": {
            "surface": "herdr",
            "enabled": True,
            "space_binding": "herdr_workspace",
            "ephemeral_primitive": "cli_oneshot",
            "gate_primitive": "cli_confirm",
            "async_wait_primitive": "launchd_precheck",
            "code_backend": "herdr_team_lead",
            "primitives": {
                "space_binding": "herdr_workspace",
                "ephemeral_primitive": "cli_oneshot",
                "gate_primitive": "cli_confirm",
                "async_wait_primitive": "launchd_precheck",
            },
            "role_dispatch": {
                "team_lead": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --new-workspace --role team_lead"},
                "writer": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role writer"},
                "mechanical": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role mechanical"},
                "explorer": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role explorer"},
                "code_reviewer": {
                    "primitive": "herdr_dispatch",
                    "command": "herdr-dispatch.sh --role code_reviewer",
                    "cross_vendor_from_runtime_profiles": True,
                },
                "planner": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role planner"},
                "planner_reviewer": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role planner_reviewer"},
                "designer": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role designer"},
                "fresh_eyes": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role fresh_eyes"},
                "research_primary": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role research_primary"},
                "research_co": {"primitive": "herdr_dispatch", "command": "herdr-dispatch.sh --role research_co"},
                "pr_monitor": {"primitive": "layer0_script", "command": "ci-monitor.py", "fallback_role": "pr_monitor"},
                "specialist": {"primitive": "read_headless_state", "state_root": "~/.local/state"},
            },
        },
    },
    "routes": [
        {"id": "l0-direct", "when": {"tier": "L0"}, "action": {"surface": "current", "mode": "ephemeral_primitive", "load_global_context": False}},
        {"id": "l1-specialist-email-teams", "when": {"tier": "L1", "domain": ["email", "teams"]}, "action": {"surface": "orca", "role": "specialist", "mode": "specialist_bot"}},
        {"id": "l2-domain-space", "when": {"tier": "L2"}, "action": {"surface": "current", "mode": "space_binding", "inject_space_context": True, "inject_reuse_manifest": True}},
        {"id": "l3-global-rollup", "when": {"tier": "L3"}, "action": {"surface": "current", "mode": "global_rollup", "read_only_fast_lookup": True}},
        {"id": "m1-code-execution", "when": {"tier": "M1_code"}, "action": {"surface": "herdr", "fallback_surface": "orca", "role": "team_lead", "mode": "role_dispatch", "inject_reuse_manifest": True}},
    ],
}


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _normalize_surface_profile(surface_name: str, raw_spec: dict[str, Any]) -> dict[str, Any]:
    """Hoist nested `primitives.*` keys to top-level aliases and derive `code_backend` cleanly."""
    spec = copy.deepcopy(raw_spec) if isinstance(raw_spec, dict) else {}
    spec.setdefault("surface", surface_name)
    primitives = spec.get("primitives") if isinstance(spec.get("primitives"), dict) else {}
    for pkey in (
        "space_binding",
        "chat_title_prefix",
        "session_title_prefix",
        "ephemeral_primitive",
        "gate_primitive",
        "async_wait_primitive",
        "persistent_team_primitive",
    ):
        if pkey in primitives and pkey not in spec:
            spec[pkey] = primitives[pkey]
        elif pkey in spec and pkey not in primitives:
            primitives[pkey] = spec[pkey]
    if primitives:
        spec["primitives"] = primitives

    role_dispatch = spec.get("role_dispatch") if isinstance(spec.get("role_dispatch"), dict) else {}
    tl_disp = role_dispatch.get("team_lead") if isinstance(role_dispatch.get("team_lead"), dict) else {}
    if tl_disp and not spec.get("code_backend"):
        prim = str(tl_disp.get("primitive") or "").strip()
        target_surf = str(tl_disp.get("target_surface") or "").strip()
        if prim == "delegate_surface" and target_surf:
            spec["code_backend"] = f"delegate:{target_surf}"
        elif prim == "herdr_dispatch":
            spec["code_backend"] = "herdr_team_lead"
        elif prim:
            spec["code_backend"] = prim
    fb = tl_disp.get("fallback") if isinstance(tl_disp.get("fallback"), dict) else {}
    if fb and not spec.get("code_backend_fallback") and fb.get("primitive"):
        fb_prim = str(fb["primitive"]).strip()
        fb_target = str(fb.get("target_surface") or "").strip()
        if fb_prim == "delegate_surface" and fb_target:
            spec["code_backend_fallback"] = f"delegate:{fb_target}"
        else:
            spec["code_backend_fallback"] = fb_prim
    return spec


def _normalize_role_enforcement_policy(raw_re: Any) -> dict[str, Any]:
    """Normalize `policy.role_enforcement` booleans and bounded fanout integers safely."""
    src = raw_re if isinstance(raw_re, dict) else {}
    normalized = copy.deepcopy(DEFAULT_ROLE_ENFORCEMENT_POLICY)
    for bkey in (
        "strict_role_separation",
        "require_plan_review_before_code",
        "allow_parallel_writers_on_disjoint_paths",
        "require_independent_cross_vendor_reviewer",
        "writer_cannot_self_merge_without_review",
        "planner_can_dispatch_readonly_explorer",
        "explorer_strict_leaf_no_nesting",
        "two_level_plan_contract",
    ):
        if bkey in src:
            normalized[bkey] = bool(src[bkey])
    try:
        normalized["planner_explorer_max_fanout"] = max(1, int(src.get("planner_explorer_max_fanout", 4)))
    except (TypeError, ValueError):
        normalized["planner_explorer_max_fanout"] = 4
    return normalized


def _resolve_runtime_profiles_path(canonical_source: str | Path | None = None) -> Path | None:
    """Resolve authoritative `runtime-profiles.yaml` without duplicating model/vendor tables."""
    candidates: list[Path] = []
    if canonical_source:
        candidates.append(Path(str(canonical_source)).expanduser())
    candidates.append(REPO_RUNTIME_PROFILES_PATH)
    candidates.append(Path("~/.agents/skills/team-lead/references/runtime-profiles.yaml").expanduser())
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def load_canonical_roles(
    roles_ref: dict[str, Any] | None = None,
    *,
    runtime_profiles_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load canonical roles from `runtime-profiles.yaml` (`gateway.groups` + `tiers`),
    falling back safely to `policy.yaml`'s `roles_ref.canonical_roles` index.
    """
    ref = roles_ref if isinstance(roles_ref, dict) else {}
    policy_roles = ref.get("canonical_roles") if isinstance(ref.get("canonical_roles"), dict) else {}
    roles: dict[str, dict[str, Any]] = {}
    for rname, rmeta in DEFAULT_CANONICAL_ROLES.items():
        roles[rname] = dict(rmeta)
    for rname, rmeta in policy_roles.items():
        if isinstance(rmeta, dict):
            roles[str(rname)] = {**roles.get(str(rname), {}), **rmeta}

    rp_path = _resolve_runtime_profiles_path(runtime_profiles_path or ref.get("canonical_source"))
    source_kind = "policy_fallback"
    loaded_path = ""
    warnings: list[str] = []

    if rp_path is not None:
        try:
            rp_doc = parse_surface_config_text(rp_path.read_text(encoding="utf-8"))
            tier_by_role: dict[str, str] = {}
            tiers_map = rp_doc.get("tiers") if isinstance(rp_doc.get("tiers"), dict) else {}
            for tier_name, role_list in tiers_map.items():
                if isinstance(role_list, list):
                    for r in role_list:
                        r_str = str(r).strip()
                        if r_str:
                            tier_by_role[r_str] = str(tier_name).strip()

            gateway = rp_doc.get("gateway") if isinstance(rp_doc.get("gateway"), dict) else {}
            groups = gateway.get("groups") if isinstance(gateway.get("groups"), dict) else {}
            for _gkey, gval in groups.items():
                if not isinstance(gval, dict):
                    continue
                gid = str(gval.get("id") or "").strip()
                g_roles = gval.get("roles") if isinstance(gval.get("roles"), list) else []
                for r in g_roles:
                    r_str = str(r).strip()
                    if not r_str:
                        continue
                    entry = dict(roles.get(r_str, {}))
                    if gid:
                        entry["group"] = gid
                    if r_str in tier_by_role:
                        entry["tier"] = tier_by_role[r_str]
                    if gval.get("machine_only"):
                        entry["machine_only"] = str(gval["machine_only"])
                    if gval.get("routing"):
                        entry["routing"] = str(gval["routing"])
                    if gval.get("stays"):
                        entry["stays"] = str(gval["stays"])
                    entry.setdefault("access", DEFAULT_CANONICAL_ROLES.get(r_str, {}).get("access", "unspecified"))
                    entry["source"] = "runtime-profiles.yaml"
                    roles[r_str] = entry
            for r_str, t_name in tier_by_role.items():
                entry = dict(roles.get(r_str, {}))
                entry["tier"] = t_name
                entry.setdefault("source", "runtime-profiles.yaml")
                roles[r_str] = entry
            source_kind = "runtime_profiles"
            loaded_path = str(rp_path)
        except (OSError, ValueError) as exc:
            warnings.append(f"runtime_profiles_fallback:{exc}")

    return {
        "source": source_kind,
        "canonical_source_path": loaded_path,
        "roles": roles,
        "warnings": warnings,
    }


def _load_split_config_dir(config_dir: Path) -> tuple[dict[str, Any], list[str], list[str]]:
    """Load `policy.yaml` and `<surfaces_dir>/*.yaml` from a split config directory."""
    warnings: list[str] = []
    loaded_files: list[str] = []
    policy_path = config_dir / DEFAULT_POLICY_FILENAME
    policy_doc: dict[str, Any] = {}
    if policy_path.is_file():
        try:
            policy_doc = parse_surface_config_text(policy_path.read_text(encoding="utf-8"))
            loaded_files.append(str(policy_path))
        except (OSError, ValueError) as exc:
            warnings.append(f"policy_config_parse_fallback:{exc}")

    surfaces_rel = str(policy_doc.get("surfaces_dir") or DEFAULT_SURFACES_SUBDIR).strip()
    surfaces_dir = Path(surfaces_rel).expanduser()
    if not surfaces_dir.is_absolute():
        surfaces_dir = (config_dir / surfaces_dir).resolve()

    surfaces_map: dict[str, Any] = {}
    if surfaces_dir.is_dir():
        for cand in sorted(surfaces_dir.iterdir()):
            if not cand.is_file() or cand.suffix.lower() not in {".yaml", ".yml", ".json"}:
                continue
            try:
                sdoc = parse_surface_config_text(cand.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                warnings.append(f"surface_file_parse_fallback:{cand.name}:{exc}")
                continue
            if not isinstance(sdoc, dict) or not sdoc:
                continue
            sname = str(sdoc.get("surface") or cand.stem).strip().lower()
            if sname:
                surfaces_map[sname] = sdoc
                loaded_files.append(str(cand))

    combined = copy.deepcopy(policy_doc)
    if surfaces_map:
        combined["surfaces"] = _deep_merge_dict(
            combined.get("surfaces") if isinstance(combined.get("surfaces"), dict) else {},
            surfaces_map,
        )
    return combined, loaded_files, warnings


def resolve_surface_config_source(
    *,
    config_path: str | Path | None = None,
    config_dir: str | Path | None = None,
) -> tuple[str, Path | None, str]:
    """Return `(mode, path, source_kind)` where `mode` is `'dir' | 'file' | 'builtin'`."""
    # 1. Explicit directory flag
    if config_dir:
        return "dir", Path(str(config_dir)).expanduser(), "cli_dir"

    # 2. Explicit file flag (may also point to a directory)
    if config_path:
        p = Path(str(config_path)).expanduser()
        if p.is_dir():
            return "dir", p, "cli_dir"
        return "file", p, "cli_arg"

    # 3. Environment variable for split config dir
    env_dir = str(os.environ.get(CONFIG_DIR_ENV_VAR) or "").strip()
    if env_dir:
        return "dir", Path(env_dir).expanduser(), "env_dir"

    # 4. Environment variable for legacy single file
    env_file = str(os.environ.get(SURFACES_CONFIG_ENV_VAR) or "").strip()
    if env_file:
        p = Path(env_file).expanduser()
        return ("dir", p, "env_dir") if p.is_dir() else ("file", p, "env")

    # 5. Default split config dir (`~/.config/m2-router/policy.yaml` or `surfaces/*.yaml`)
    default_dir = DEFAULT_CONFIG_DIR.expanduser()
    if (default_dir / DEFAULT_POLICY_FILENAME).is_file() or (default_dir / DEFAULT_SURFACES_SUBDIR).is_dir():
        return "dir", default_dir, "user_default_dir"

    # 6. Legacy default single file (`~/.config/m2-router/surfaces.yaml`)
    default_file = DEFAULT_SURFACES_CONFIG_PATH.expanduser()
    if default_file.is_file():
        return "file", default_file, "user_default"

    return "builtin", None, "builtin_default"


def resolve_surface_config_path(explicit_path: str | Path | None = None) -> tuple[Path | None, str]:
    """Backward-compatible helper returning `(resolved_path, source_kind)`."""
    _mode, path, source_kind = resolve_surface_config_source(config_path=explicit_path)
    return path, source_kind


def load_surface_config(
    config_path: str | Path | None = None,
    *,
    config_dir: str | Path | None = None,
    runtime_profiles_path: str | Path | None = None,
    operator_policy_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load shared m2-router policy, per-surface profiles, and canonical roles with zero-crash fallback."""
    base = copy.deepcopy(DEFAULT_SURFACES_CONFIG)
    mode, resolved_path, source_kind = resolve_surface_config_source(
        config_path=config_path,
        config_dir=config_dir,
    )
    warnings: list[str] = []
    loaded: dict[str, Any] = {}
    loaded_files: list[str] = []

    if mode == "dir" and resolved_path is not None:
        if resolved_path.is_dir():
            loaded, loaded_files, dir_warnings = _load_split_config_dir(resolved_path)
            warnings.extend(dir_warnings)
            if not loaded_files:
                if source_kind in {"cli_dir", "env_dir"}:
                    warnings.append(f"surface_config_dir_empty:{resolved_path}")
                source_kind = "builtin_default"
        else:
            if source_kind in {"cli_dir", "env_dir"}:
                warnings.append(f"surface_config_dir_not_found:{resolved_path}")
            source_kind = "builtin_default"
    elif mode == "file" and resolved_path is not None:
        if resolved_path.is_file():
            try:
                raw_text = resolved_path.read_text(encoding="utf-8")
                loaded = parse_surface_config_text(raw_text)
                loaded_files.append(str(resolved_path))
            except (OSError, ValueError) as exc:
                warnings.append(f"surface_config_parse_fallback:{exc}")
                source_kind = "builtin_default"
        else:
            if source_kind in {"cli_arg", "env"}:
                warnings.append(f"surface_config_not_found:{resolved_path}")
            source_kind = "builtin_default"

    merged = _deep_merge_dict(base, loaded) if loaded else base
    if "routes" in loaded and isinstance(loaded["routes"], list):
        merged["routes"] = copy.deepcopy(loaded["routes"])

    # Normalize policy types safely.
    policy = merged.setdefault("policy", {})
    policy["l0_direct_bypass"] = bool(policy.get("l0_direct_bypass", True))
    try:
        policy["router_max_lookup_rounds"] = max(0, int(policy.get("router_max_lookup_rounds", 2)))
    except (TypeError, ValueError):
        policy["router_max_lookup_rounds"] = 2
    policy["auto_inject_reuse_manifest"] = bool(policy.get("auto_inject_reuse_manifest", True))
    try:
        policy["space_context_max_lines"] = max(10, int(policy.get("space_context_max_lines", 60)))
    except (TypeError, ValueError):
        policy["space_context_max_lines"] = 60
    policy["role_enforcement"] = _normalize_role_enforcement_policy(policy.get("role_enforcement"))
    if not isinstance(policy.get("ssot"), dict):
        policy["ssot"] = copy.deepcopy(DEFAULT_SURFACES_CONFIG["policy"]["ssot"])

    # Load authoritative operator-policy.json delivery_requirements and merge with policy.pr_merge.
    op_ref = operator_policy_path or policy.get("operator_policy_ref") or merged.get("operator_policy_ref")
    op_bundle = load_operator_delivery_policy(op_ref)
    warnings.extend(op_bundle["warnings"])
    loaded_policy = loaded.get("policy") if isinstance(loaded.get("policy"), dict) else {}
    user_pr_merge = loaded_policy.get("pr_merge") if isinstance(loaded_policy.get("pr_merge"), dict) else None
    policy["pr_merge"] = merge_pr_merge_policy(
        user_pr_merge,
        op_bundle["delivery_requirements"],
    )
    merged["operator_policy"] = {
        "source": op_bundle["source"],
        "path": op_bundle["path"],
        "delivery_requirements": op_bundle["delivery_requirements"],
    }

    # Normalize every surface profile (hoisting `primitives.*` & deriving `code_backend`).
    raw_surfaces = merged.get("surfaces") if isinstance(merged.get("surfaces"), dict) else {}
    loaded_surfaces = loaded.get("surfaces") if isinstance(loaded.get("surfaces"), dict) else {}
    normalized_surfaces: dict[str, dict[str, Any]] = {}
    for sname, sspec in raw_surfaces.items():
        if not isinstance(sspec, dict):
            continue
        skey = str(sname).strip().lower()
        loaded_sspec = loaded_surfaces.get(sname) if isinstance(loaded_surfaces.get(sname), dict) else loaded_surfaces.get(skey)
        if isinstance(loaded_sspec, dict):
            loaded_rd = loaded_sspec.get("role_dispatch") if isinstance(loaded_sspec.get("role_dispatch"), dict) else {}
            loaded_tl = loaded_rd.get("team_lead") if isinstance(loaded_rd.get("team_lead"), dict) else {}
            if loaded_tl:
                if "code_backend" not in loaded_sspec:
                    sspec.pop("code_backend", None)
                if "code_backend_fallback" not in loaded_sspec and isinstance(loaded_tl.get("fallback"), dict):
                    sspec.pop("code_backend_fallback", None)
        normalized_surfaces[skey] = _normalize_surface_profile(skey, sspec)
    merged["surfaces"] = normalized_surfaces

    # Resolve canonical roles from authoritative runtime-profiles.yaml (with policy fallback).
    roles_bundle = load_canonical_roles(
        merged.get("roles_ref") if isinstance(merged.get("roles_ref"), dict) else None,
        runtime_profiles_path=runtime_profiles_path,
    )
    warnings.extend(roles_bundle["warnings"])
    merged["canonical_roles"] = roles_bundle["roles"]
    merged["canonical_roles_source"] = roles_bundle["source"]
    merged["canonical_roles_path"] = roles_bundle["canonical_source_path"]

    merged["config_mode"] = "split_dir" if (mode == "dir" and source_kind != "builtin_default") else ("single_file" if (mode == "file" and source_kind != "builtin_default") else "builtin")
    merged["config_source"] = source_kind
    merged["config_path"] = str(resolved_path) if (resolved_path and source_kind != "builtin_default") else ""
    merged["loaded_files"] = loaded_files
    merged["warnings"] = warnings
    return merged


def get_surface_spec(surface_config: dict[str, Any] | None, surface_name: str) -> dict[str, Any]:
    """Return the normalized capability spec for a surface (`orca`, `cindy`, `herdr`)."""
    cfg = surface_config if isinstance(surface_config, dict) else DEFAULT_SURFACES_CONFIG
    surfaces = cfg.get("surfaces") if isinstance(cfg.get("surfaces"), dict) else {}
    raw = surfaces.get(str(surface_name or "").strip().lower())
    return copy.deepcopy(raw) if isinstance(raw, dict) else {}


def get_surface_primitives(surface_config: dict[str, Any] | None, surface_name: str) -> dict[str, Any]:
    """Extract surface primitive declarations for plan output."""
    spec = get_surface_spec(surface_config, surface_name)
    if not spec:
        return {}
    keys = (
        "enabled",
        "ingress_bot",
        "bot_base_contract",
        "space_binding",
        "chat_title_prefix",
        "session_title_prefix",
        "ephemeral_primitive",
        "gate_primitive",
        "async_wait_primitive",
        "persistent_team_primitive",
        "code_backend",
        "code_backend_fallback",
        "specialists",
    )
    return {k: spec[k] for k in keys if k in spec}


def resolve_role_dispatch(
    role: str,
    surface: str,
    *,
    surface_config: dict[str, Any] | None = None,
    config_path: str | Path | None = None,
    config_dir: str | Path | None = None,
    runtime_profiles_path: str | Path | None = None,
    _visited: set[str] | None = None,
) -> dict[str, Any]:
    """Resolve the optimal native execution binding for `(canonical_role, surface)`.

    - Looks up `canonical_role` from `runtime-profiles.yaml` (via `surface_config["canonical_roles"]`).
    - Resolves `surfaces.<surface>.role_dispatch.<role>`.
    - When `primitive == "delegate_surface"`, follows `target_surface` to expand the effective
      target binding while preserving `delegated_from` and `fallback`.
    """
    cfg = (
        surface_config
        if isinstance(surface_config, dict) and "surfaces" in surface_config
        else load_surface_config(
            config_path=config_path,
            config_dir=config_dir,
            runtime_profiles_path=runtime_profiles_path,
        )
    )
    role_key = str(role or "").strip()
    surface_key = str(surface or "").strip().lower()
    if not role_key:
        return {"ok": False, "error": "role is required"}
    if not surface_key:
        return {"ok": False, "error": "surface is required"}

    canonical_roles = cfg.get("canonical_roles")
    if not isinstance(canonical_roles, dict):
        roles_bundle = load_canonical_roles(
            cfg.get("roles_ref") if isinstance(cfg.get("roles_ref"), dict) else None,
            runtime_profiles_path=runtime_profiles_path,
        )
        canonical_roles = roles_bundle["roles"]
        roles_source = roles_bundle["source"]
        roles_path = roles_bundle["canonical_source_path"]
    else:
        roles_source = str(cfg.get("canonical_roles_source") or "policy_fallback")
        roles_path = str(cfg.get("canonical_roles_path") or "")

    role_meta = canonical_roles.get(role_key)
    if not isinstance(role_meta, dict):
        return {
            "ok": False,
            "error": f"unknown canonical role: {role_key}",
            "known_roles": sorted(canonical_roles.keys()),
        }

    surf_spec = get_surface_spec(cfg, surface_key)
    if not surf_spec:
        return {
            "ok": False,
            "error": f"unknown surface: {surface_key}",
            "known_surfaces": sorted((cfg.get("surfaces") or {}).keys()),
        }

    role_dispatch_map = surf_spec.get("role_dispatch") if isinstance(surf_spec.get("role_dispatch"), dict) else {}
    raw_binding = role_dispatch_map.get(role_key)
    if not isinstance(raw_binding, dict):
        return {
            "ok": False,
            "error": f"role '{role_key}' has no role_dispatch binding on surface '{surface_key}'",
            "canonical_role": {"role": role_key, **copy.deepcopy(role_meta)},
            "requested_surface": surface_key,
        }

    binding = copy.deepcopy(raw_binding)
    canonical_role_payload = {
        "role": role_key,
        "group": str(role_meta.get("group") or ""),
        "tier": str(role_meta.get("tier") or ""),
        "access": str(role_meta.get("access") or ""),
        **({"machine_only": role_meta["machine_only"]} if role_meta.get("machine_only") else {}),
        "source": roles_source,
        **({"canonical_source_path": roles_path} if roles_path else {}),
    }

    visited = set(_visited or set())
    visited.add(surface_key)

    delegated_from: str | None = None
    effective_surface = surface_key
    execution_binding = binding
    fallback_binding: dict[str, Any] | None = None

    if isinstance(binding.get("fallback"), dict):
        fallback_binding = copy.deepcopy(binding["fallback"])
    elif binding.get("fallback_primitive"):
        fallback_binding = {"primitive": str(binding["fallback_primitive"]).strip()}

    if str(binding.get("primitive") or "").strip() == "delegate_surface":
        target_surface = str(binding.get("target_surface") or "").strip().lower()
        if target_surface and target_surface not in visited:
            target_spec = get_surface_spec(cfg, target_surface)
            target_enabled = bool(target_spec.get("enabled", True)) if target_spec else False
            if target_spec and target_enabled:
                nested = resolve_role_dispatch(
                    role_key,
                    target_surface,
                    surface_config=cfg,
                    _visited=visited,
                )
                if nested.get("ok"):
                    delegated_from = surface_key
                    effective_surface = str(nested["effective_surface"])
                    execution_binding = copy.deepcopy(nested["execution_binding"])
                    if binding.get("note") and not execution_binding.get("delegation_note"):
                        execution_binding["delegation_note"] = binding["note"]
                elif fallback_binding is not None:
                    execution_binding = copy.deepcopy(fallback_binding)
                    execution_binding["used_fallback"] = True
                    execution_binding["delegation_error"] = nested.get("error", "")
            elif fallback_binding is not None:
                execution_binding = copy.deepcopy(fallback_binding)
                execution_binding["used_fallback"] = True
                execution_binding["delegation_unavailable_surface"] = target_surface

    return {
        "ok": True,
        "role": role_key,
        "requested_surface": surface_key,
        "effective_surface": effective_surface,
        "delegated": delegated_from is not None,
        "delegated_from": delegated_from,
        "canonical_role": canonical_role_payload,
        "execution_binding": execution_binding,
        "fallback": fallback_binding,
    }


def match_route_rule(
    surface_config: dict[str, Any] | None,
    *,
    tier: str,
    domain: str = "",
) -> dict[str, Any]:
    """Find the first matching route entry in `routes` for `(tier, domain)`."""
    cfg = surface_config if isinstance(surface_config, dict) else DEFAULT_SURFACES_CONFIG
    routes = cfg.get("routes") if isinstance(cfg.get("routes"), list) else []
    tier_norm = str(tier or "").strip()
    domain_norm = str(domain or "").strip().lower()
    for rule in routes:
        if not isinstance(rule, dict):
            continue
        when = rule.get("when") if isinstance(rule.get("when"), dict) else {}
        rule_tier = str(when.get("tier") or "").strip()
        if rule_tier and rule_tier.casefold() != tier_norm.casefold():
            continue
        rule_domains = when.get("domain")
        if isinstance(rule_domains, list) and rule_domains:
            norm_list = [str(d).strip().lower() for d in rule_domains if str(d).strip()]
            if not domain_norm or domain_norm not in norm_list:
                continue
        elif isinstance(rule_domains, str) and rule_domains.strip():
            if domain_norm != rule_domains.strip().lower():
                continue
        return copy.deepcopy(rule)
    return {}
