"""Lightweight 4-tier intent routing (L0/L1/L2/L3/M1_code) and invisible howto_flow reuse injection."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from .constants_and_paths import CommandRunner, _run_command, _text, strip_herdr_origin_comments
from .orca_bridge import match_orca_specialist
from .surface_config import (
    format_pr_merge_policy_hint,
    get_surface_primitives,
    load_surface_config,
    match_route_rule,
    resolve_pr_merge_policy,
    resolve_role_dispatch,
)

HOWTO_FLOW_SCRIPT_PATH = Path(__file__).resolve().parents[3] / "howto" / "scripts" / "howto_flow.py"
_HOWTO_FLOW_MODULE_CACHE: dict[str, Any] = {}


def _load_howto_flow_module(howto_script: Path) -> Any | None:
    key = str(howto_script.resolve())
    cached = _HOWTO_FLOW_MODULE_CACHE.get(key)
    if cached is not None:
        return cached
    if not howto_script.is_file():
        return None
    try:
        import importlib.util
        scripts_dir = str(howto_script.parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        spec = importlib.util.spec_from_file_location("m2_router_howto_flow_mod", howto_script)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _HOWTO_FLOW_MODULE_CACHE[key] = mod
        return mod
    except Exception:
        return None

_L3_GLOBAL_ROLLUP_RE = re.compile(
    r"(?:全局(?:状态|看板|汇总|进度|巡检|在途)|跨\s*m2\s*(?:巡检|汇总|状态)|所有在途|global\s+(?:rollup|status)|unified\s+m2\s+rollup)",
    re.I,
)
_M1_CODE_RE = re.compile(
    r"(?:直接(?:改代码|修改代码|实现|修复|写代码|写单测)|提\s*pr|开\s*pr|跑\s*(?:单测|测试|编译|构建)|"
    r"\b(?:implement|refactor|fix\s+bug|unit\s+tests?|xcodebuild|swift\s+test|git\s+commit|open\s+pr|m1_code)\b|"
    r"重构[^\n]{0,20}(?:代码|模块|页面|脚本|接口)|修复[^\n]{0,20}(?:bug|崩溃|报错|缺陷))",
    re.I,
)
_L0_ACTION_OR_PERSIST_RE = re.compile(
    r"(?:(?:新[的开]|单开|建立|创建|开一个|开两个)[^\n]{0,12}(?:任务|讨论|space|m2|agent|goal|工单|pr|分支)|"
    r"先(?:讨论|调研|检查|看看|同步|更新|改造|设计|分析|评估)|"
    r"(?:修改|更新|实现|重构|修复|同步|派发|推进|接入|排查|检查|写篇|撰写|发布|清理|打包|升级|配置|迁移|整理)|"
    r"\b(?:spec|design|handoff|goal|pr|issue|linear|work-board|tia-\d+|repo|worktree|branch|deploy|sync|dispatch|update|fix|build|check|inspect|refactor|implement|email|teams|mail)\b)",
    re.I,
)
_L0_QA_PATTERN_RE = re.compile(
    r"(?:^(?:请问|什么是|什么叫|解释一下|解释下|帮我解释|区别是什么|怎么理解|为什么|如何理解|翻译一下|翻译下|润色一下|算一下|"
    r"what\s+is|what\s+does|how\s+does|why\s+does|explain|define|difference\s+between|translate)\b|"
    r"(?:是什么意思|有什么区别|怎么算|怎么写公式|原理是什么|概念是什么)[？?]?$)",
    re.I,
)


def _message_mentions_known_domain(message: str, domain_map: dict[str, Any] | None) -> bool:
    if not isinstance(domain_map, dict):
        return False
    low = message.casefold()
    for topic in domain_map.get("topics") or []:
        if not isinstance(topic, dict):
            continue
        for key in ("topic_id", "target_repo", "space"):
            val = _text(topic.get(key)).casefold()
            if len(val) >= 3 and val in low:
                return True
        for kw in (*(topic.get("keywords") or []), *(topic.get("aliases") or [])):
            val = _text(kw).casefold()
            if len(val) >= 4 and val in low:
                return True
    return False


def classify_route_tier(
    message: str,
    *,
    domain_map: dict[str, Any] | None = None,
    surface_config: dict[str, Any] | None = None,
    targets_json: Any = None,
    phase0_discussion_only: bool = False,
) -> dict[str, Any]:
    """Classify request into L0 / L1 / L2 / L3 / M1_code with config-driven route rule."""
    cfg = surface_config if isinstance(surface_config, dict) else load_surface_config()
    policy = cfg.get("policy") if isinstance(cfg.get("policy"), dict) else {}
    cleaned = strip_herdr_origin_comments(_text(message))

    # Explicit targets_json always means structured multi/single M2 routing, never L0 bypass.
    has_explicit_targets = bool(targets_json)

    # L3: Global rollup / cross-M2 patrol
    if _L3_GLOBAL_ROLLUP_RE.search(cleaned) and not has_explicit_targets:
        rule = match_route_rule(cfg, tier="L3")
        return {
            "route_tier": "L3",
            "tier_reason": "global_rollup_query",
            "bypass_global_context": False,
            "specialist_domain": "",
            "matched_rule": rule,
        }

    # L1: Specialist domain (email / teams / configured specialists)
    specialist = match_orca_specialist(cleaned, surface_config=cfg)
    if specialist and not has_explicit_targets:
        rule = match_route_rule(cfg, tier="L1", domain=specialist["domain"])
        if rule or specialist:
            return {
                "route_tier": "L1",
                "tier_reason": f"specialist_domain:{specialist['domain']}",
                "bypass_global_context": False,
                "specialist_domain": specialist["domain"],
                "specialist": specialist,
                "matched_rule": rule,
            }

    # L0: Ephemeral one-shot Q&A (only when policy allows, no explicit targets, no repo/domain/action markers)
    if (
        bool(policy.get("l0_direct_bypass", True))
        and not has_explicit_targets
        and not phase0_discussion_only
        and len(cleaned) <= 220
        and _L0_QA_PATTERN_RE.search(cleaned)
        and not _L0_ACTION_OR_PERSIST_RE.search(cleaned)
        and not _M1_CODE_RE.search(cleaned)
        and not _message_mentions_known_domain(cleaned, domain_map)
    ):
        rule = match_route_rule(cfg, tier="L0")
        return {
            "route_tier": "L0",
            "tier_reason": "ephemeral_oneshot_qa",
            "bypass_global_context": True,
            "specialist_domain": "",
            "matched_rule": rule,
        }

    # M1_code: Explicit coding/PR/refactor execution intent (not Phase-0 discussion)
    if not phase0_discussion_only and _M1_CODE_RE.search(cleaned):
        rule = match_route_rule(cfg, tier="M1_code")
        return {
            "route_tier": "M1_code",
            "tier_reason": "code_execution_intent",
            "bypass_global_context": False,
            "specialist_domain": "",
            "matched_rule": rule,
        }

    # Default L2: Independent domain Space / M2 topic
    rule = match_route_rule(cfg, tier="L2")
    return {
        "route_tier": "L2",
        "tier_reason": "domain_space_default",
        "bypass_global_context": False,
        "specialist_domain": "",
        "matched_rule": rule,
    }


_UI_DESIGN_INTENT_RE = re.compile(
    r"(?:(?:重?设计|界面设计|视觉(?:设计|还原|走查|审美)|留白|色板|配色|原型|画廊|动效方案|design\.md|preview\s*host|liquid\s*glass)|\b(?:ui/ux|ux\s+design|ui\s+redesign|visual\s+design|color\s+palette)\b)",
    re.I,
)


def infer_reuse_role(
    message: str,
    *,
    route_tier: str = "L2",
    role_binding: dict[str, Any] | None = None,
    phase0_discussion_only: bool = False,
) -> str:
    """Resolve the canonical role passed to `howto_flow.py --reuse-manifest --role`."""
    cleaned = strip_herdr_origin_comments(_text(message))
    if phase0_discussion_only:
        return "planner"
    # UI/Visual design intent without explicit code-commit/unit-test execution maps to designer
    if _UI_DESIGN_INTENT_RE.search(cleaned) and route_tier != "M1_code":
        return "designer"
    if route_tier == "M1_code":
        return "writer"
    if isinstance(role_binding, dict):
        bound_role = _text(role_binding.get("role"))
        if bound_role:
            return bound_role
    if route_tier == "L1":
        return "explorer"
    if route_tier == "L3":
        return "explorer"
    return "planner"


def _compact_reuse_manifest(
    *,
    query: str,
    lookup_payload: dict[str, Any] | None,
    manifest_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    lookup = lookup_payload if isinstance(lookup_payload, dict) else {}
    manifest = manifest_payload if isinstance(manifest_payload, dict) else {}

    matched_nodes = [
        _text(n.get("id"))
        for n in (lookup.get("matched_nodes") or [])
        if isinstance(n, dict) and _text(n.get("id"))
    ]
    if not matched_nodes:
        matched_nodes = [
            _text(n.get("id"))
            for n in (lookup.get("fallback_nodes") or [])
            if isinstance(n, dict) and _text(n.get("id"))
        ]

    must_skills: list[str] = []
    for item in manifest.get("must_reuse_skills") or []:
        name = _text(item.get("skill") if isinstance(item, dict) else item)
        if name and name not in must_skills:
            must_skills.append(name)
    for sk in lookup.get("target_skills") or []:
        name = _text(sk)
        if name and name not in must_skills:
            must_skills.append(name)

    primary_skills: list[str] = []
    for item in manifest.get("primary_skills") or []:
        name = _text(item.get("skill") if isinstance(item, dict) else item)
        if name and name not in primary_skills:
            primary_skills.append(name)

    reference_index: list[dict[str, str]] = []
    for item in manifest.get("reference_index") or []:
        if isinstance(item, dict) and _text(item.get("skill")):
            reference_index.append({
                "skill": _text(item.get("skill")),
                "hint": _text(item.get("hint")),
                "l1_entry": _text(item.get("l1_entry")),
            })

    gate_first_scripts: list[str] = []
    for item in manifest.get("gate_first_scripts") or []:
        script_path = _text(item.get("script") if isinstance(item, dict) else item)
        if script_path and script_path not in gate_first_scripts:
            gate_first_scripts.append(script_path)

    must_kits: list[str] = []
    for item in manifest.get("must_reuse_shared_kits") or []:
        name = _text(item.get("kit") if isinstance(item, dict) else item)
        if name and name not in must_kits:
            must_kits.append(name)

    must_scripts: list[str] = []
    for item in manifest.get("must_reuse_scripts") or []:
        name = _text(item.get("script") if isinstance(item, dict) else item)
        if name and name not in must_scripts:
            must_scripts.append(name)

    nodes_top = matched_nodes[:6]
    skills_top = must_skills[:8]
    primary_top = primary_skills[:6]
    ref_top = reference_index[:6]
    kits_top = must_kits[:4]
    scripts_top = must_scripts[:6]
    role_name = _text(manifest.get("role"))

    parts: list[str] = []
    if role_name:
        parts.append(f"Role: {role_name}")
    if nodes_top:
        parts.append(f"How-To 节点: {', '.join(nodes_top)}")
    if role_name and primary_top:
        parts.append(f"主带 Skills: {', '.join(primary_top)}")
    elif skills_top:
        parts.append(f"必复用 Skills: {', '.join(skills_top)}")
    if ref_top:
        ref_str = "; ".join(f"{r['skill']}({r['hint'][:28]})" if r["hint"] else r["skill"] for r in ref_top[:4])
        parts.append(f"跨界轻索引: {ref_str}")
    if kits_top:
        parts.append(f"Shared Kits: {', '.join(kits_top)}")
    if scripts_top:
        parts.append(f"确定性脚本: {', '.join(scripts_top)}")
    compact_hint = " | ".join(parts)

    has_specific_skill = any(
        sk not in {"howto", "workflow-hub", "team-lead"}
        for sk in must_skills
    )
    has_named_scenario = bool(_text(lookup.get("matched_scenario")) and _text(lookup.get("matched_scenario")) != "direct_node_match")
    specific_match = has_specific_skill or has_named_scenario

    detected_stacks = [
        _text(st)
        for st in (manifest.get("detected_stacks") or [])
        if _text(st)
    ]

    result: dict[str, Any] = {
        "ok": True,
        "query": query,
        "detected_stacks": detected_stacks,
        "matched_scenario": _text(lookup.get("matched_scenario")),
        "specific_match": specific_match,
        "node_ids": nodes_top,
        "must_reuse_skills": skills_top,
        "must_reuse_shared_kits": kits_top,
        "must_reuse_scripts": scripts_top,
        "compact_hint": compact_hint,
        "source": "howto_flow",
    }
    rec_id = _text(manifest.get("recommendation_id"))
    if rec_id:
        result["recommendation_id"] = rec_id
    if role_name:
        result["role"] = role_name
        result["primary_skills"] = primary_top
        result["reference_index"] = ref_top
        result["gate_first_scripts"] = gate_first_scripts[:6]
    return result


def extract_target_repo_dirs(targets: list[dict[str, Any]] | None) -> list[str]:
    """Collect unique resolved target repository directories (`cwd`) from matched targets for stack detection."""
    dirs: list[str] = []
    seen: set[str] = set()
    for target in targets or []:
        if not isinstance(target, dict):
            continue
        raw_cwd = _text(target.get("cwd"))
        if not raw_cwd:
            prop = target.get("proposed_domain")
            if isinstance(prop, dict):
                raw_cwd = _text(prop.get("cwd"))
        if not raw_cwd:
            repo_name = _text(target.get("target_repo"))
            if repo_name and repo_name.casefold() != "unspecified":
                raw_cwd = f"~/Development/{repo_name}"
        if not raw_cwd:
            continue
        expanded = str(Path(raw_cwd).expanduser())
        if expanded not in seen:
            seen.add(expanded)
            dirs.append(expanded)
    return dirs


def resolve_howto_reuse_manifest(
    query: str,
    *,
    targets: list[dict[str, Any]] | None = None,
    repo_dir: str | Path | None = None,
    repo_dirs: list[str | Path] | None = None,
    role: str | None = None,
    surface: str = "m2-router",
    session_id: str | None = None,
    log_adoption: bool | None = None,
    howto_script: Path = HOWTO_FLOW_SCRIPT_PATH,
    runner: CommandRunner | None = None,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Bounded, fail-safe invisible skill routing via `howto_flow.py --lookup` and `--reuse-manifest`.

    Detects target repository tech stacks dynamically from filesystem markers (`--repo-dir <target_cwd>`)
    and applies optional canonical `--role` layering (`primary_skills` / `reference_index` / `gate_first_scripts`).
    Uses direct in-process import by default for ~1ms latency (zero subprocess spawn cost), while honoring an
    explicit custom `runner` for subprocess/mocked callers.
    """
    clean_query = strip_herdr_origin_comments(_text(query))[:320]
    if not clean_query:
        return {"ok": False, "skipped": True, "reason": "empty_query", "detected_stacks": [], "node_ids": [], "must_reuse_skills": [], "must_reuse_scripts": [], "compact_hint": ""}
    if not howto_script.is_file():
        return {"ok": False, "skipped": True, "reason": "howto_flow_missing", "detected_stacks": [], "node_ids": [], "must_reuse_skills": [], "must_reuse_scripts": [], "compact_hint": ""}

    resolved_repo_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for candidate in (
        ([str(Path(repo_dir).expanduser())] if repo_dir else [])
        + [str(Path(p).expanduser()) for p in (repo_dirs or []) if p]
        + extract_target_repo_dirs(targets)
    ):
        if candidate and candidate not in seen_dirs:
            seen_dirs.add(candidate)
            resolved_repo_dirs.append(candidate)

    clean_role = _text(role)
    lookup_payload: dict[str, Any] | None = None
    manifest_payload: dict[str, Any] | None = None
    warnings: list[str] = []

    if runner is None:
        mod = _load_howto_flow_module(howto_script)
        if mod is not None:
            try:
                lookup_payload = mod.lookup_howto(clean_query, summary=True)
            except Exception as exc:
                warnings.append(f"howto_lookup_err:{exc}")
            try:
                manifest_payload = mod.generate_reuse_manifest(
                    clean_query,
                    repo_dirs=resolved_repo_dirs or None,
                    role=clean_role or None,
                    log_adoption=log_adoption,
                    adoption_surface=surface,
                    session_id=session_id,
                )
            except Exception as exc:
                warnings.append(f"howto_manifest_err:{exc}")
    else:
        try:
            r_lookup = runner(
                [sys.executable, str(howto_script), "--lookup", clean_query, "--summary", "--json"],
                timeout=timeout,
            )
            if getattr(r_lookup, "returncode", 1) == 0:
                parsed = json.loads(getattr(r_lookup, "stdout", "") or "{}")
                if isinstance(parsed, dict):
                    lookup_payload = parsed
            else:
                warnings.append(f"howto_lookup_rc:{getattr(r_lookup, 'returncode', 1)}")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            warnings.append(f"howto_lookup_err:{exc}")

        try:
            manifest_cmd = [sys.executable, str(howto_script), "--reuse-manifest", clean_query]
            for rd in resolved_repo_dirs:
                manifest_cmd.extend(["--repo-dir", rd])
            if clean_role:
                manifest_cmd.extend(["--role", clean_role])
            manifest_cmd.append("--json")
            r_manifest = runner(manifest_cmd, timeout=timeout)
            if getattr(r_manifest, "returncode", 1) == 0:
                parsed = json.loads(getattr(r_manifest, "stdout", "") or "{}")
                if isinstance(parsed, dict):
                    manifest_payload = parsed
            else:
                warnings.append(f"howto_manifest_rc:{getattr(r_manifest, 'returncode', 1)}")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            warnings.append(f"howto_manifest_err:{exc}")

    if not lookup_payload and not manifest_payload:
        return {
            "ok": False,
            "skipped": True,
            "reason": "howto_flow_unavailable",
            "warnings": warnings,
            "detected_stacks": [],
            "node_ids": [],
            "must_reuse_skills": [],
            "must_reuse_shared_kits": [],
            "must_reuse_scripts": [],
            "compact_hint": "",
        }
    compact = _compact_reuse_manifest(query=clean_query, lookup_payload=lookup_payload, manifest_payload=manifest_payload)
    if warnings:
        compact["warnings"] = warnings
    return compact


def format_reuse_hint_line(manifest: dict[str, Any] | None) -> str:
    """Format a concise 1-line pointer for injection when domain-specific skills or a named scenario matched."""
    if not isinstance(manifest, dict) or not manifest.get("ok") or not manifest.get("specific_match"):
        return ""
    hint = _text(manifest.get("compact_hint"))
    return f"[Reuse Manifest] {hint}" if hint else ""


def build_l0_bypass_plan(
    *,
    schema_version: int,
    plan_id: str,
    message: str,
    tier_info: dict[str, Any],
    surface_config: dict[str, Any],
    transport: str,
    default_model: str,
    default_context: str,
    default_model_label: str,
    cindy_callback: dict[str, Any],
    domain_map_path: str,
    warnings_list: list[str],
    local_hostname: str,
) -> dict[str, Any]:
    """Construct the zero-Space, zero-ledger L0 direct-answer bypass plan."""
    surface_name = transport if transport in {"orca", "cindy", "herdr"} else "herdr"
    l0_primitives = {"active_surface": surface_name, **get_surface_primitives(surface_config, surface_name)}
    l0_plan: dict[str, Any] = {
        "schema_version": schema_version,
        "plan_id": plan_id,
        "message": message,
        "route_tier": "L0",
        "tier_reason": _text(tier_info.get("tier_reason"), "ephemeral_oneshot_qa"),
        "bypass_global_context": True,
        "reuse_manifest": {"ok": False, "skipped": True, "reason": "l0_direct_bypass", "node_ids": [], "must_reuse_skills": [], "must_reuse_scripts": [], "compact_hint": ""},
        "surface_config_source": _text(surface_config.get("config_source"), "builtin_default"),
        "surface_primitives": l0_primitives,
        "default_model": default_model,
        "default_context": default_context,
        "default_model_label": default_model_label,
        "cindy_callback": cindy_callback,
        "cindy_callback_status": _text(cindy_callback.get("status"), "unconfigured"),
        "decision": {"route": "L0_DIRECT", "source": "tier_bypass", "route_tier": "L0", "matched_rule": tier_info.get("matched_rule") or {}},
        "domain_map_file": domain_map_path,
        "discovery": {"source": "l0_bypass", "sessions": [], "workspaces": [], "warnings": warnings_list},
        "warnings": warnings_list,
        "prompt_warnings": [],
        "waves": [],
        "targets": [],
        "new_domain_candidates": [],
        "stale_m2_candidates": [],
        "gc_candidates": [],
        "approval": {"required": False, "approved": True, "reason": "l0_direct_bypass"},
        "phase0_discussion_only": False,
        "local_hostname": local_hostname,
        "remote_devices": {},
        "cross_device_in_flight": [],
        "cross_device_pending_decisions": [],
    }
    l0_plan["preview_markdown"] = (
        f"# M2 L0 Direct Bypass · {plan_id}\n\n"
        f"- **Route Tier**: `L0` (`bypass_global_context=true`)\n"
        f"- **Message**: {message}\n"
        f"- **Action**: Answer directly using `{_text(l0_primitives.get('ephemeral_primitive'), 'current_chat_direct')}` without loading global ledger or creating a Space/M2.\n"
    )
    return l0_plan


def apply_target_surface_and_reuse(
    target: dict[str, Any],
    *,
    message: str,
    route_tier: str,
    surface_config: dict[str, Any],
    orca_state: dict[str, Any] | None,
    reuse_manifest: dict[str, Any],
    reuse_hint_line: str,
    domain_map: dict[str, Any] | None = None,
    topic: dict[str, Any] | None = None,
) -> None:
    """Attach Orca native binding, PR merge delivery contract, and howto reuse manifest to one target."""
    if _text(target.get("transport")) == "orca":
        from .orca_bridge import resolve_orca_target_binding
        binding = resolve_orca_target_binding(
            target,
            message=message,
            route_tier=route_tier,
            surface_config=surface_config,
            orca_state=orca_state,
        )
        target["orca_binding"] = binding
        target["source"] = "orca"
        if binding.get("mode") == "space_chat_reuse" and _text(binding.get("chat_id")):
            target["m2_status"] = "EXISTING_M2"
            target["session_id"] = _text(binding["chat_id"])
        elif binding.get("mode") == "space_chat_create":
            target["m2_status"] = "NEW_M2"
            target["session_id"] = ""
        elif binding.get("mode") == "specialist_bot":
            target["m2_status"] = "EXISTING_M2"
            target["session_id"] = _text(binding.get("to"))
    if reuse_manifest.get("ok"):
        target_rm: dict[str, Any] = {
            "detected_stacks": list(reuse_manifest.get("detected_stacks") or []),
            "node_ids": list(reuse_manifest.get("node_ids") or []),
            "must_reuse_skills": list(reuse_manifest.get("must_reuse_skills") or []),
            "must_reuse_scripts": list(reuse_manifest.get("must_reuse_scripts") or []),
            "compact_hint": _text(reuse_manifest.get("compact_hint")),
        }
        if _text(reuse_manifest.get("recommendation_id")):
            target_rm["recommendation_id"] = _text(reuse_manifest.get("recommendation_id"))
        if _text(reuse_manifest.get("role")):
            target_rm["role"] = _text(reuse_manifest.get("role"))
            target_rm["primary_skills"] = list(reuse_manifest.get("primary_skills") or [])
            target_rm["reference_index"] = list(reuse_manifest.get("reference_index") or [])
            target_rm["gate_first_scripts"] = list(reuse_manifest.get("gate_first_scripts") or [])
        target["reuse_manifest"] = target_rm
        if reuse_hint_line:
            target["reuse_context_hint"] = reuse_hint_line

    target_repo = _text(target.get("target_repo"))
    if target_repo == "unspecified":
        target_repo = ""
    topic_group = _text(
        target.get("group")
        or (topic.get("group") if isinstance(topic, dict) else "")
        or ((target.get("proposed_domain") or {}).get("group") if isinstance(target.get("proposed_domain"), dict) else "")
    )
    pr_policy = resolve_pr_merge_policy(
        target_repo or topic_group,
        surface_config,
        group=topic_group,
        domain_map=domain_map,
    )
    pr_hint = format_pr_merge_policy_hint(pr_policy)
    target["pr_merge_policy"] = pr_policy
    target["pr_merge_policy_hint"] = pr_hint
    dispatch_contract = dict(target.get("dispatch_contract")) if isinstance(target.get("dispatch_contract"), dict) else {}
    dispatch_contract["pr_merge_policy"] = pr_policy
    if pr_hint:
        dispatch_contract["pr_merge_policy_hint"] = pr_hint
    target["dispatch_contract"] = dispatch_contract
    # Only inject [PR Merge Policy] into live prompt text for coding/PR execution tiers
    # (or when an explicit surface config is loaded) so non-PR discussion/param prompts stay clean.
    target["inject_pr_merge_prompt"] = bool(
        route_tier == "M1_code"
        or bool(re.search(r"(?:\bpr\b|pull\s+request|merge|合并|合入|提\s*pr|开\s*pr)", f"{message} {_text(target.get('sub_prompt'))}", re.I))
    )


def resolve_plan_role_binding(
    surface_config: dict[str, Any],
    *,
    route_tier: str,
    requested_transport: str,
    targets: list[dict[str, Any]],
    matched_rule: dict[str, Any] | None = None,
    phase0_discussion_only: bool = False,
) -> dict[str, Any]:
    """Attach canonical role + surface `role_dispatch` binding to `--plan` output."""
    surface_name = requested_transport if requested_transport in {"orca", "cindy", "herdr"} else ""
    if not surface_name:
        for t in targets:
            if isinstance(t, dict) and _text(t.get("transport")) in {"orca", "cindy", "herdr"}:
                surface_name = _text(t.get("transport"))
                break
    if not surface_name:
        surface_name = "herdr"

    action = (matched_rule or {}).get("action") if isinstance(matched_rule, dict) else {}
    role_name = _text((action or {}).get("role"))
    if not role_name:
        if route_tier == "L1":
            role_name = "specialist"
        elif route_tier == "M1_code":
            role_name = "team_lead"
        elif phase0_discussion_only:
            role_name = "planner"
        elif route_tier == "L3":
            role_name = "explorer"
        else:
            role_name = "planner"
    resolved = resolve_role_dispatch(role_name, surface_name, surface_config=surface_config)
    return resolved if resolved.get("ok") else {"ok": False, "role": role_name, "requested_surface": surface_name}


def resolve_plan_reuse_manifest(
    message: str,
    *,
    targets: list[dict[str, Any]],
    surface_config: dict[str, Any],
    route_tier: str,
    requested_transport: str,
    matched_rule: dict[str, Any] | None = None,
    phase0_discussion_only: bool = False,
    session_id: str | None = None,
    runner: CommandRunner | None = None,
) -> dict[str, Any]:
    """Policy-gated, role-aware reuse manifest resolution for `build_plan`."""
    policy = surface_config.get("policy") if isinstance(surface_config.get("policy"), dict) else {}
    if not bool(policy.get("auto_inject_reuse_manifest", True)):
        return {
            "ok": False,
            "skipped": True,
            "reason": "disabled_by_policy",
            "node_ids": [],
            "must_reuse_skills": [],
            "must_reuse_scripts": [],
            "compact_hint": "",
        }
    pre_role_binding = resolve_plan_role_binding(
        surface_config,
        route_tier=route_tier,
        requested_transport=requested_transport,
        targets=targets,
        matched_rule=matched_rule,
        phase0_discussion_only=phase0_discussion_only,
    )
    reuse_role = infer_reuse_role(
        message,
        route_tier=route_tier,
        role_binding=pre_role_binding,
        phase0_discussion_only=phase0_discussion_only,
    )
    reuse_surface = _text(pre_role_binding.get("requested_surface")) or (
        requested_transport if requested_transport in {"orca", "cindy", "herdr"} else "m2-router"
    )
    return resolve_howto_reuse_manifest(
        message,
        targets=targets,
        role=reuse_role,
        surface=reuse_surface,
        session_id=session_id,
        runner=runner,
    )


def resolve_plan_surface_primitives(
    surface_config: dict[str, Any],
    *,
    requested_transport: str,
    targets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return active surface capability primitives (`gate_primitive`, `code_backend`, etc.) for plan output."""
    surface_name = ""
    if requested_transport in {"orca", "cindy", "herdr"}:
        surface_name = requested_transport
    else:
        for t in targets:
            if isinstance(t, dict) and _text(t.get("transport")) in {"orca", "cindy", "herdr"}:
                surface_name = _text(t.get("transport"))
                break
    if not surface_name:
        surface_name = "herdr"
    return {
        "active_surface": surface_name,
        **get_surface_primitives(surface_config, surface_name),
    }
