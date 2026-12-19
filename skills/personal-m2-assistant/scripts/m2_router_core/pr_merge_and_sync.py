"""PR merge delivery policy resolution (`operator-policy.json` + `policy.yaml`) and
idempotent surface-config template synchronization (`--init-surface-config`).

Zero-PII contract: never hardcode real personal/company names or private repo names;
only semantic scopes (`personal_owner_repos` / `work_shared_repos`) and config-driven
or `m2-domain-map.json`-derived classifications.
"""
from __future__ import annotations

import copy
import fnmatch
import json
import os
from pathlib import Path
from typing import Any

from .yaml_subset import parse_surface_config_text

REPO_OPERATOR_POLICY_PATH = (
    Path(__file__).resolve().parents[3] / "team-lead" / "references" / "operator-policy.json"
)
REPO_SURFACE_CONFIG_EXAMPLE_DIR = (
    Path(__file__).resolve().parents[2] / "references" / "surface-config-example"
)
DEFAULT_SURFACE_CONFIG_TARGET_DIR = Path("~/.config/m2-router")

DEFAULT_AUTO_MERGE_COMMAND = "gh pr merge --auto --squash --delete-branch"
DEFAULT_DIRECT_SQUASH_MERGE_COMMAND = "gh pr merge --squash --delete-branch"

DEFAULT_OPERATOR_DELIVERY_REQUIREMENTS: dict[str, Any] = {
    "auto_merge_when_checks_green": True,
    "require_cross_vendor_review": True,
    "require_r10_receipt": True,
    "clean_worktree_on_merge": True,
    "close_workspace_on_goal_done": True,
}

DEFAULT_PR_MERGE_POLICY: dict[str, Any] = {
    "default_scope": "personal",
    "personal_owner_repos": {
        "merge_mode": "auto_squash_when_gates_green",
        "auto_merge_when_checks_green": True,
        "require_owner_approval": False,
        "gh_merge_command": DEFAULT_AUTO_MERGE_COMMAND,
        "gh_merge_direct_command": DEFAULT_DIRECT_SQUASH_MERGE_COMMAND,
        "groups": ["personal", "user-skills", "personal-core-gateways", "personal-products-home"],
        "repo_patterns": [],
    },
    "work_shared_repos": {
        "merge_mode": "require_owner_approval",
        "auto_merge_when_checks_green": False,
        "require_owner_approval": True,
        "gh_merge_command": None,
        "gh_merge_direct_command": None,
        "groups": ["work-business", "work", "work-shared"],
        "repo_patterns": [],
    },
}


def _resolve_operator_policy_path(operator_policy_ref: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if operator_policy_ref:
        candidates.append(Path(str(operator_policy_ref)).expanduser())
    candidates.append(REPO_OPERATOR_POLICY_PATH)
    candidates.append(Path("~/.agents/skills/team-lead/references/operator-policy.json").expanduser())
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def load_operator_delivery_policy(
    operator_policy_ref: str | Path | None = None,
) -> dict[str, Any]:
    """Load `delivery_requirements` from `skills/team-lead/references/operator-policy.json`
    with zero-crash fallback when the file is missing or malformed.
    """
    base = copy.deepcopy(DEFAULT_OPERATOR_DELIVERY_REQUIREMENTS)
    resolved = _resolve_operator_policy_path(operator_policy_ref)
    warnings: list[str] = []
    source = "builtin_fallback"
    loaded_path = ""

    if resolved is not None:
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                reqs = raw.get("delivery_requirements")
                if isinstance(reqs, dict):
                    base.update(reqs)
                    source = "operator_policy"
                    loaded_path = str(resolved)
                else:
                    warnings.append(f"operator_policy_missing_delivery_requirements:{resolved}")
            else:
                warnings.append(f"operator_policy_invalid_root:{resolved}")
        except (OSError, ValueError) as exc:
            warnings.append(f"operator_policy_parse_fallback:{exc}")
    elif operator_policy_ref:
        warnings.append(f"operator_policy_not_found:{operator_policy_ref}")

    return {
        "source": source,
        "path": loaded_path,
        "delivery_requirements": base,
        "warnings": warnings,
    }


def _derive_required_gates(
    delivery_reqs: dict[str, Any],
    extra_gates: list[Any] | None = None,
) -> list[str]:
    gates: list[str] = ["ci_green"]
    if bool(delivery_reqs.get("require_cross_vendor_review", True)):
        gates.append("cross_vendor_review")
    if bool(delivery_reqs.get("require_r10_receipt", True)):
        gates.append("r10_receipt")
    if isinstance(extra_gates, list):
        for item in extra_gates:
            token = str(item or "").strip()
            if token and token not in gates:
                gates.append(token)
    return gates


def _normalize_repo_slug(raw: str) -> tuple[str, str]:
    cleaned = str(raw or "").strip().strip("/")
    if not cleaned:
        return "", ""
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    low = cleaned.casefold()
    bare = low.rsplit("/", 1)[-1]
    return low, bare


def _matches_repo_patterns(repo_slug: str, repo_bare: str, patterns: Any) -> bool:
    if not repo_slug or not isinstance(patterns, list):
        return False
    for raw_pat in patterns:
        pat = str(raw_pat or "").strip().casefold()
        if not pat:
            continue
        if fnmatch.fnmatch(repo_slug, pat) or fnmatch.fnmatch(repo_bare, pat):
            return True
    return False


def _infer_group_from_domain_map(
    repo_slug: str,
    repo_bare: str,
    domain_map: dict[str, Any] | None,
) -> tuple[str, str]:
    """Return `(group, topic_id)` inferred from `m2-domain-map.json` when a repo matches."""
    if not isinstance(domain_map, dict) or not repo_bare:
        return "", ""
    topics = domain_map.get("topics")
    if not isinstance(topics, list):
        topics = []
        for grp in domain_map.get("groups") or []:
            if isinstance(grp, dict) and isinstance(grp.get("topics"), list):
                for topic in grp["topics"]:
                    if isinstance(topic, dict):
                        item = dict(topic)
                        item.setdefault("group", grp.get("group", ""))
                        topics.append(item)
    matched_groups: list[tuple[str, str]] = []
    for topic in topics:
        if not isinstance(topic, dict):
            continue
        t_repo = str(topic.get("target_repo") or "").strip().casefold()
        if not t_repo:
            continue
        if t_repo in {repo_slug, repo_bare} or t_repo.rsplit("/", 1)[-1] == repo_bare:
            grp = str(topic.get("group") or "").strip()
            tid = str(topic.get("topic_id") or "").strip()
            if grp:
                matched_groups.append((grp, tid))
    if not matched_groups:
        return "", ""
    # Fail-safe: if any mapped topic for this repo belongs to work-business, treat as work-business.
    for grp, tid in matched_groups:
        if grp.casefold() in {"work-business", "work", "work-shared"}:
            return grp, tid
    return matched_groups[0]


def merge_pr_merge_policy(
    policy_pr_merge: dict[str, Any] | None,
    operator_delivery: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge `operator-policy.json` `delivery_requirements` with `policy.yaml` `policy.pr_merge`."""
    delivery = (
        dict(operator_delivery)
        if isinstance(operator_delivery, dict)
        else copy.deepcopy(DEFAULT_OPERATOR_DELIVERY_REQUIREMENTS)
    )
    merged = copy.deepcopy(DEFAULT_PR_MERGE_POLICY)
    op_auto = bool(delivery.get("auto_merge_when_checks_green", True))
    merged["personal_owner_repos"]["auto_merge_when_checks_green"] = op_auto
    if not op_auto:
        merged["personal_owner_repos"]["merge_mode"] = "require_owner_approval"
        merged["personal_owner_repos"]["require_owner_approval"] = True
        merged["personal_owner_repos"]["gh_merge_command"] = None

    override = policy_pr_merge if isinstance(policy_pr_merge, dict) else {}
    if override.get("default_scope") in {"personal", "work_shared"}:
        merged["default_scope"] = str(override["default_scope"])
    if isinstance(override.get("required_gates"), list):
        merged["required_gates"] = [str(g).strip() for g in override["required_gates"] if str(g).strip()]

    for bucket_key, alias_keys in (
        ("personal_owner_repos", ("personal_owner_repos", "personal_repos", "personal")),
        ("work_shared_repos", ("work_shared_repos", "work_repos", "work_shared")),
    ):
        for ak in alias_keys:
            raw_bucket = override.get(ak)
            if isinstance(raw_bucket, dict):
                merged[bucket_key].update(copy.deepcopy(raw_bucket))
    return merged


def resolve_pr_merge_policy(
    repo_slug_or_group: str = "",
    config: dict[str, Any] | None = None,
    *,
    group: str = "",
    domain_map: dict[str, Any] | None = None,
    operator_policy_path: str | Path | None = None,
) -> dict[str, Any]:
    """Deterministically resolve PR merge contract for a target repo or domain group.

    Priority:
    1. Explicit `group` argument (`work-business` -> `work_shared`; `personal` / personal domain groups -> `personal`).
    2. Explicit `policy.pr_merge.work_shared_repos.repo_patterns` / `personal_owner_repos.repo_patterns`.
    3. `m2-domain-map.json` topic group for the target repo.
    4. Direct group name passed in `repo_slug_or_group` (e.g. `"work-business"` or `"personal"`).
    5. `policy.pr_merge.default_scope` (default `"personal"`).
    """
    cfg = config if isinstance(config, dict) else {}
    policy = cfg.get("policy") if isinstance(cfg.get("policy"), dict) else {}

    op_bundle = cfg.get("operator_policy") if isinstance(cfg.get("operator_policy"), dict) else None
    if operator_policy_path is not None or op_bundle is None:
        ref = operator_policy_path or policy.get("operator_policy_ref") or cfg.get("operator_policy_ref")
        op_bundle = load_operator_delivery_policy(ref)
    delivery_reqs = (
        op_bundle.get("delivery_requirements")
        if isinstance(op_bundle.get("delivery_requirements"), dict)
        else copy.deepcopy(DEFAULT_OPERATOR_DELIVERY_REQUIREMENTS)
    )
    pr_merge_cfg = merge_pr_merge_policy(
        policy.get("pr_merge") if isinstance(policy.get("pr_merge"), dict) else None,
        delivery_reqs,
    )

    personal_rule = pr_merge_cfg["personal_owner_repos"]
    work_rule = pr_merge_cfg["work_shared_repos"]
    work_groups = {str(g).strip().casefold() for g in (work_rule.get("groups") or []) if str(g).strip()}
    work_groups.update({"work-business", "work", "work-shared", "work_shared"})
    personal_groups = {str(g).strip().casefold() for g in (personal_rule.get("groups") or []) if str(g).strip()}
    personal_groups.update({"personal", "user-skills", "personal-core-gateways", "personal-products-home"})

    repo_slug, repo_bare = _normalize_repo_slug(repo_slug_or_group)
    raw_input = str(repo_slug_or_group or "").strip()
    explicit_group = str(group or "").strip()

    resolved_scope = ""
    resolved_group = explicit_group
    matched_by = "default_scope"
    matched_topic_id = ""

    # 1. Explicit --group wins (e.g. `work-business` vs `personal`)
    if explicit_group:
        eg_cf = explicit_group.casefold()
        if eg_cf in work_groups:
            resolved_scope = "work_shared"
            matched_by = "explicit_group"
        elif eg_cf in personal_groups:
            resolved_scope = "personal"
            matched_by = "explicit_group"

    # 2. Explicit repo_patterns in policy.pr_merge (work_shared checked first for fail-safe)
    if not resolved_scope and repo_slug:
        if _matches_repo_patterns(repo_slug, repo_bare, work_rule.get("repo_patterns")):
            resolved_scope = "work_shared"
            matched_by = "policy_repo_pattern"
        elif _matches_repo_patterns(repo_slug, repo_bare, personal_rule.get("repo_patterns")):
            resolved_scope = "personal"
            matched_by = "policy_repo_pattern"

    # 3. Group passed directly as first positional arg (`resolve_pr_merge_policy("work-business", cfg)`)
    if not resolved_scope and "/" not in raw_input and repo_slug:
        if repo_slug in work_groups:
            resolved_scope = "work_shared"
            resolved_group = resolved_group or raw_input
            matched_by = "group_token"
        elif repo_slug in personal_groups:
            resolved_scope = "personal"
            resolved_group = resolved_group or raw_input
            matched_by = "group_token"

    # 4. Infer group from m2-domain-map.json
    if not resolved_scope and repo_bare:
        dm_group, dm_topic = _infer_group_from_domain_map(repo_slug, repo_bare, domain_map)
        if dm_group:
            resolved_group = resolved_group or dm_group
            matched_topic_id = dm_topic
            if dm_group.casefold() in work_groups:
                resolved_scope = "work_shared"
            else:
                resolved_scope = "personal"
            matched_by = "domain_map_group"

    # 5. Fallback to policy default_scope
    if not resolved_scope:
        resolved_scope = "work_shared" if pr_merge_cfg.get("default_scope") == "work_shared" else "personal"
        matched_by = "default_scope"

    active_rule = work_rule if resolved_scope == "work_shared" else personal_rule
    rule_auto = bool(active_rule.get("auto_merge_when_checks_green", resolved_scope == "personal"))
    rule_require_approval = bool(active_rule.get("require_owner_approval", resolved_scope == "work_shared"))
    merge_mode = str(active_rule.get("merge_mode") or "").strip()
    if not merge_mode:
        merge_mode = "auto_squash_when_gates_green" if (rule_auto and not rule_require_approval) else "require_owner_approval"

    if resolved_scope == "work_shared" or merge_mode == "require_owner_approval" or rule_require_approval:
        merge_mode = "require_owner_approval"
        require_owner_approval = True
        auto_merge = False
        gh_merge_command = None
        gh_merge_direct_command = None
    else:
        merge_mode = "auto_squash_when_gates_green"
        require_owner_approval = False
        auto_merge = True
        gh_merge_command = str(active_rule.get("gh_merge_command") or DEFAULT_AUTO_MERGE_COMMAND).strip() or DEFAULT_AUTO_MERGE_COMMAND
        gh_merge_direct_command = (
            str(active_rule.get("gh_merge_direct_command") or DEFAULT_DIRECT_SQUASH_MERGE_COMMAND).strip()
            or DEFAULT_DIRECT_SQUASH_MERGE_COMMAND
        )

    extra_gates = pr_merge_cfg.get("required_gates") if isinstance(pr_merge_cfg.get("required_gates"), list) else None
    required_gates = _derive_required_gates(delivery_reqs, extra_gates=extra_gates)
    if require_owner_approval and "owner_approval" not in required_gates:
        required_gates.append("owner_approval")

    has_surface_pr_merge = isinstance(policy.get("pr_merge"), dict) and bool(policy.get("pr_merge"))
    op_loaded = op_bundle.get("source") == "operator_policy"
    if op_loaded or has_surface_pr_merge:
        source_tag = "operator_policy+surface_policy"
    else:
        source_tag = "builtin_default"

    return {
        "ok": True,
        "repo": raw_input,
        "group": resolved_group,
        "matched_topic_id": matched_topic_id,
        "matched_by": matched_by,
        "repo_scope": resolved_scope,
        "merge_mode": merge_mode,
        "auto_merge_when_checks_green": auto_merge,
        "require_owner_approval": require_owner_approval,
        "gh_merge_command": gh_merge_command,
        "gh_merge_direct_command": gh_merge_direct_command,
        "required_gates": required_gates,
        "clean_worktree_on_merge": bool(delivery_reqs.get("clean_worktree_on_merge", True)),
        "source": source_tag,
        "operator_policy_path": str(op_bundle.get("path") or ""),
    }


def format_pr_merge_policy_hint(pr_policy: dict[str, Any] | None) -> str:
    """Format a compact deterministic contract line for injection into dispatched prompts."""
    if not isinstance(pr_policy, dict) or not pr_policy.get("repo_scope"):
        return ""
    scope = str(pr_policy.get("repo_scope"))
    mode = str(pr_policy.get("merge_mode") or "")
    gates = ", ".join(str(g) for g in (pr_policy.get("required_gates") or []) if str(g))
    if mode == "auto_squash_when_gates_green":
        cmd = str(pr_policy.get("gh_merge_command") or DEFAULT_AUTO_MERGE_COMMAND)
        direct = str(pr_policy.get("gh_merge_direct_command") or DEFAULT_DIRECT_SQUASH_MERGE_COMMAND)
        return (
            f"[PR Merge Policy] scope={scope} | mode={mode} | gates=[{gates}] | "
            f"门禁全绿即自动合并，不打断 Owner: `{cmd}` (or `{direct}` once checks green)"
        )
    return (
        f"[PR Merge Policy] scope={scope} | mode=require_owner_approval | gates=[{gates}] | "
        "工作共享仓禁止自动合并，必须等待 Owner 审批后再 merge"
    )


def _find_missing_keys(template_obj: Any, existing_obj: Any, prefix: str = "") -> list[str]:
    """Recursively report keys present in template dict but absent from existing dict."""
    if not isinstance(template_obj, dict):
        return []
    if not isinstance(existing_obj, dict):
        return [prefix] if prefix else sorted(str(k) for k in template_obj.keys())
    missing: list[str] = []
    for key, tmpl_val in template_obj.items():
        dotted = f"{prefix}.{key}" if prefix else str(key)
        if key not in existing_obj:
            missing.append(dotted)
        elif isinstance(tmpl_val, dict):
            missing.extend(_find_missing_keys(tmpl_val, existing_obj.get(key), dotted))
    return missing


def _iter_template_files(template_dir: Path) -> list[Path]:
    files: list[Path] = []
    policy_file = template_dir / "policy.yaml"
    if policy_file.is_file():
        files.append(policy_file)
    surfaces_dir = template_dir / "surfaces"
    if surfaces_dir.is_dir():
        for cand in sorted(surfaces_dir.iterdir()):
            if cand.is_file() and cand.suffix.lower() in {".yaml", ".yml", ".json", ".md"}:
                files.append(cand)
    return files


def init_surface_config(
    target_dir: str | Path | None = None,
    *,
    template_dir: str | Path | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Idempotently initialize or diff-report `~/.config/m2-router/` (or `M2_ROUTER_CONFIG_DIR`)
    from `skills/personal-m2-assistant/references/surface-config-example/`.

    Safety guarantees:
    - Creates missing files preserving directory structure (`policy.yaml`, `surfaces/*.yaml`, `surfaces/*.md`).
    - Never overwrites existing user files unless `force=True`; instead records `skipped_existing`
      and reports schema `missing_keys` for YAML/JSON files (never YAML-parsing Markdown files) so upgrades stay lossless.
    - When `dry_run=True`, performs zero filesystem writes and returns the planned operations.
    """
    raw_target = (
        str(target_dir).strip()
        if target_dir is not None and str(target_dir).strip()
        else str(os.environ.get("M2_ROUTER_CONFIG_DIR") or "").strip()
    )
    resolved_target = Path(raw_target).expanduser() if raw_target else DEFAULT_SURFACE_CONFIG_TARGET_DIR.expanduser()
    resolved_template = (
        Path(str(template_dir)).expanduser()
        if template_dir is not None and str(template_dir).strip()
        else REPO_SURFACE_CONFIG_EXAMPLE_DIR
    )
    if not resolved_template.is_dir():
        return {
            "ok": False,
            "error": f"surface config template directory not found: {resolved_template}",
            "target_dir": str(resolved_target),
            "template_dir": str(resolved_template),
        }

    template_files = _iter_template_files(resolved_template)
    if not template_files:
        return {
            "ok": False,
            "error": f"no template files found under: {resolved_template}",
            "target_dir": str(resolved_target),
            "template_dir": str(resolved_template),
        }

    created: list[str] = []
    overwritten: list[str] = []
    skipped_existing: list[str] = []
    missing_keys: dict[str, list[str]] = {}
    parse_warnings: list[str] = []
    operations: list[dict[str, Any]] = []

    for src in template_files:
        rel = src.relative_to(resolved_template).as_posix()
        dst = resolved_target / rel
        src_text = src.read_text(encoding="utf-8")

        if dst.exists():
            if force:
                if not dry_run:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(src_text, encoding="utf-8")
                overwritten.append(rel)
                operations.append({
                    "file": rel,
                    "target_path": str(dst),
                    "action": "would_overwrite" if dry_run else "overwritten",
                })
            else:
                skipped_existing.append(rel)
                file_missing: list[str] = []
                if src.suffix.lower() in {".yaml", ".yml", ".json"}:
                    try:
                        tmpl_doc = parse_surface_config_text(src_text)
                        exist_doc = parse_surface_config_text(dst.read_text(encoding="utf-8"))
                        file_missing = _find_missing_keys(tmpl_doc, exist_doc)
                    except (OSError, ValueError) as exc:
                        parse_warnings.append(f"diff_parse_error:{rel}:{exc}")
                if file_missing:
                    missing_keys[rel] = file_missing
                operations.append({
                    "file": rel,
                    "target_path": str(dst),
                    "action": "skipped_existing",
                    "missing_keys": file_missing,
                })
        else:
            if not dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(src_text, encoding="utf-8")
            created.append(rel)
            operations.append({
                "file": rel,
                "target_path": str(dst),
                "action": "would_create" if dry_run else "created",
            })

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "force": bool(force),
        "target_dir": str(resolved_target),
        "template_dir": str(resolved_template),
        "config_dir_env_var": "M2_ROUTER_CONFIG_DIR",
        "created": created,
        "overwritten": overwritten,
        "skipped_existing": skipped_existing,
        "missing_keys": missing_keys,
        "has_missing_keys": bool(missing_keys),
        "warnings": parse_warnings,
        "operations": operations,
    }
