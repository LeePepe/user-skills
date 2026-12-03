from __future__ import annotations
from .common import *

"""Cli implementation for the skill-retro engine."""

# Keep one JSON invocation small enough that a short shell chain cannot overflow ACI output.
_CLI_MAX_OUTPUT_BYTES = 8_000
_COMPACT_SENTINEL = "__COMPACT_OUTPUT__"
_COMPACT_PROFILES: tuple[dict[str, int], ...] = (
    {"max_depth": 6, "list_default": 10, "list_priority": 14, "dict_default": 8, "string_max": 1400},
    {"max_depth": 5, "list_default": 7, "list_priority": 10, "dict_default": 6, "string_max": 1000},
    {"max_depth": 4, "list_default": 5, "list_priority": 7, "dict_default": 5, "string_max": 700},
    {"max_depth": 3, "list_default": 3, "list_priority": 5, "dict_default": 4, "string_max": 420},
    {"max_depth": 2, "list_default": 2, "list_priority": 3, "dict_default": 3, "string_max": 240},
)
_PRIORITY_LIST_KEYWORDS = (
    "picked",
    "selected",
    "actionable",
    "proposal",
    "count",
    "summary",
    "skill",
    "relay",
    "brief",
    "receipt",
    "finding",
    "roadblock",
    "latency",
    "trigger",
)
_FULL_LIST_KEYS = frozenset(
    {
        "aspects",
        "picked_aspects",
        "role_slots_reused",
        "selected_skills",
        "m1_outcomes_allowed",
        "owned_paths",
    }
)
_FALLBACK_PRIORITY_KEYS = frozenset(
    {
        "ok",
        "schema",
        "status",
        "status_message",
        "counts",
        "picked_skill",
        "picked_mode",
        "picked_aspects",
        "selected_skills",
        "skill_filter",
        "entry_mode",
        "summary",
        "m1_tls_to_spawn",
        "writers_spawned",
        "cross_skill_relays",
    }
)
_DIAGNOSTIC_ACTIONABLE_FIELDS = (
    "aspects",
    "proposals",
    "soft_quality_advisories",
    "layer0_direction_and_triggers",
    "layer1_drawer_metabolism",
    "layer2_script_efficacy_and_speed",
    "layer3_wild_patterns_and_eval",
    "problem_discovery_dimensions",
    "observation_pool",
)


class _SelfDisclosingArgumentParser(SelfDisclosingArgumentParser):

    def error(self, message: str) -> None:
        sys.stderr.write(f'[skill-retro] CLI error: {message}\n  Fix: run `python3 skills/skill-retro/scripts/skill_retro.py {{probe,triage,diagnose,verify-findings,emit-briefs,emit-relay,record-m1-receipt,rollup,roi}} --help`\n  Reference: skills/skill-retro/references/progressive-evolution-playbook.md\n')
        raise SystemExit(2)


def _is_priority_key(path: tuple[str, ...]) -> bool:
    if not path:
        return False
    key = str(path[-1]).strip().lower()
    return any((needle in key for needle in _PRIORITY_LIST_KEYWORDS))


def _truncate_utf8_string(value: str, max_chars: int) -> str:
    if max_chars <= 0 or len(value) <= max_chars:
        return value
    if max_chars <= 1:
        return value[:max_chars]
    return value[: max_chars - 1] + "…"


def _compact_value(value: Any, *, depth: int, path: tuple[str, ...], profile: Mapping[str, int]) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _compact_value(child, depth=depth + 1, path=(*path, str(key)), profile=profile)
            for key, child in dict(value).items()
        }
    if isinstance(value, list):
        key = str(path[-1]).strip().lower() if path else ""
        if key in _FULL_LIST_KEYS:
            limit = max(int(profile["list_priority"]), 12)
        else:
            limit = int(profile["list_priority"] if _is_priority_key(path) else profile["list_default"])
        if depth >= int(profile["max_depth"]) and key not in _FULL_LIST_KEYS:
            limit = min(limit, 2)
        compact_list = [
            _compact_value(item, depth=depth + 1, path=path, profile=profile)
            for item in value[:limit]
        ]
        if len(value) > limit:
            compact_list.append({"_truncated_items": len(value) - limit})
        return compact_list
    if isinstance(value, str):
        return _truncate_utf8_string(value, int(profile["string_max"]))
    return value


def _fallback_compact_payload(payload: Any) -> Any:
    if not isinstance(payload, Mapping):
        return {"summary": True, "truncated": True, "value_type": type(payload).__name__}
    out: dict[str, Any] = {}
    for key, value in payload.items():
        skey = str(key)
        if isinstance(value, (str, bytes)):
            out[skey] = _truncate_utf8_string(str(value), 120)
        elif isinstance(value, (int, float, bool)) or value is None:
            out[skey] = value
        elif skey in _FALLBACK_PRIORITY_KEYS:
            out[skey] = _compact_value(value, depth=1, path=(skey,), profile=_COMPACT_PROFILES[-1])
        else:
            out[skey] = {"_truncated": True, "_type": type(value).__name__}
    out["summary"] = True
    out["truncated"] = True
    return out


def _compact_proposal_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("id", "ref", "metric_id", "layer", "category", "skill", "priority", "title", "detail", "action", "recommended_action", "plain_reason", "scope_verdict", "emit_proposal"):
        if key in entry:
            value = entry[key]
            out[key] = _truncate_utf8_string(value, 600) if isinstance(value, str) else value
    for key in ("evidence", "samples", "failing_command_samples"):
        raw = entry.get(key)
        if isinstance(raw, list):
            out[key] = [
                _truncate_utf8_string(str(item), 260) if not isinstance(item, Mapping)
                else _compact_value(item, depth=1, path=(key,), profile=_COMPACT_PROFILES[3])
                for item in raw[:3]
            ]
            if len(raw) > 3:
                out[f"{key}_omitted"] = len(raw) - 3
    return out


def _summarize_nested(value: Any, *, top_items: int=3, field: str="") -> Any:
    if isinstance(value, Mapping):
        counts = {k: len(v) for k, v in value.items() if isinstance(v, list)}
        scalars = {k: v for k, v in value.items() if not isinstance(v, (list, dict))}
        out: dict[str, Any] = {}
        if counts:
            out["counts"] = counts
        if scalars:
            out["summary"] = _compact_value(scalars, depth=1, path=(field,), profile=_COMPACT_PROFILES[3])
        samples: dict[str, Any] = {}
        for key, child in value.items():
            if isinstance(child, list):
                samples[key] = [_compact_value(item, depth=1, path=(field, str(key)), profile=_COMPACT_PROFILES[4]) for item in child[:top_items]]
                if len(child) > top_items:
                    samples[f"{key}_omitted"] = len(child) - top_items
            elif isinstance(child, Mapping):
                samples[key] = _compact_value(child, depth=1, path=(field, str(key)), profile=_COMPACT_PROFILES[4])
        if samples:
            out["sample"] = samples
        return out or {"count": len(value)}
    if isinstance(value, list):
        compact_items = [_compact_value(item, depth=1, path=(field,), profile=_COMPACT_PROFILES[4]) for item in value[:top_items]]
        if len(value) > top_items:
            compact_items.append({"_omitted_items": len(value) - top_items})
        return compact_items
    return value


def _compact_diagnostic_payload(payload: Mapping[str, Any], *, proposal_limit: int=8, observation_limit: int=5, top_items: int=3) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if key in _DIAGNOSTIC_ACTIONABLE_FIELDS:
            continue
        if key in {"inventory_snapshot", "emitted_briefs"}:
            if isinstance(value, Mapping):
                out[key] = {"keys": list(value.keys())[:3], "total_keys": len(value)}
            else:
                out[key] = {"type": type(value).__name__}
            continue
        if key in {"cross_repo_gate_health", "context_uptake_triad"}:
            out[key] = _summarize_nested(value, top_items=1, field=key)
            continue
        if isinstance(value, list):
            out[key] = _summarize_nested(value, top_items=top_items, field=key)
        elif isinstance(value, Mapping):
            out[key] = _summarize_nested(value, top_items=top_items, field=key)
        else:
            out[key] = value
    aspects = payload.get("aspects")
    if isinstance(aspects, list):
        out["aspects"] = list(aspects)
    proposals = payload.get("proposals")
    if isinstance(proposals, list):
        out["proposals_total"] = len(proposals)
        out["proposals"] = [_compact_proposal_entry(item) if isinstance(item, Mapping) else {"value": _truncate_utf8_string(str(item), 240)} for item in proposals[:proposal_limit]]
        if len(proposals) > proposal_limit:
            out["proposals"].append({"_omitted_items": len(proposals) - proposal_limit})
    for key in ("soft_quality_advisories", "layer0_direction_and_triggers", "layer1_drawer_metabolism", "layer2_script_efficacy_and_speed", "layer3_wild_patterns_and_eval", "problem_discovery_dimensions"):
        if key in payload:
            out[key] = _summarize_nested(payload.get(key), field=key, top_items=top_items)
    observation_pool = payload.get("observation_pool")
    if isinstance(observation_pool, list):
        out["observation_pool_total"] = len(observation_pool)
        out["observation_pool"] = [_compact_value(item, depth=1, path=("observation_pool",), profile=_COMPACT_PROFILES[4]) for item in observation_pool[:observation_limit]]
        if len(observation_pool) > observation_limit:
            out["observation_pool"].append({"_omitted_items": len(observation_pool) - observation_limit})
    return out


def _minimal_diagnostic_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    def _section_meta(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {"total_keys": len(value), "keys": list(value.keys())[:5]}
        if isinstance(value, list):
            return {"count": len(value)}
        return value

    proposals = payload.get("proposals")
    compact_proposals = []
    if isinstance(proposals, list):
        compact_proposals = [_compact_proposal_entry(item) if isinstance(item, Mapping) else {"value": _truncate_utf8_string(str(item), 180)} for item in proposals[:3]]
        if len(proposals) > 3:
            compact_proposals.append({"_omitted_items": len(proposals) - 3})
    return {
        "ok": payload.get("ok"),
        "schema": payload.get("schema"),
        "status": payload.get("status"),
        "status_message": payload.get("status_message"),
        "skill_filter": payload.get("skill_filter"),
        "mode": payload.get("mode"),
        "aspects": list(payload.get("aspects") or []) if isinstance(payload.get("aspects"), list) else [],
        "proposals_total": len(proposals) if isinstance(proposals, list) else 0,
        "proposals": compact_proposals,
        "soft_quality_advisories": _section_meta(payload.get("soft_quality_advisories")),
        "layer0_direction_and_triggers": _section_meta(payload.get("layer0_direction_and_triggers")),
        "layer1_drawer_metabolism": _section_meta(payload.get("layer1_drawer_metabolism")),
        "layer2_script_efficacy_and_speed": _section_meta(payload.get("layer2_script_efficacy_and_speed")),
        "layer3_wild_patterns_and_eval": _section_meta(payload.get("layer3_wild_patterns_and_eval")),
        "problem_discovery_dimensions": _section_meta(payload.get("problem_discovery_dimensions")),
        "observation_pool_total": len(payload.get("observation_pool") or []) if isinstance(payload.get("observation_pool"), list) else 0,
        "observation_pool": [_compact_value(item, depth=1, path=("observation_pool",), profile=_COMPACT_PROFILES[4]) for item in (payload.get("observation_pool") or [])[:2]] if isinstance(payload.get("observation_pool"), list) else [],
    }


def _resolve_output_budget(payload: Any, *, summary: bool, max_bytes: int) -> int:
    if max_bytes != _CLI_MAX_OUTPUT_BYTES:
        return max_bytes
    schema = str(payload.get("schema") or "") if isinstance(payload, Mapping) else ""
    subcommand = str(payload.get("subcommand") or "") if isinstance(payload, Mapping) else ""
    if subcommand in {"handoff-distill", "effectiveness-audit"}:
        return 8_000 if summary else 16_000
    if schema == "skill-retro-probe/v1":
        return 8_000
    if schema == "skill-retro-diagnostic/v1":
        return 10_000 if summary else 12_000
    return 8_000 if summary else _CLI_MAX_OUTPUT_BYTES


def _render_json_payload(payload: Any, *, summary: bool, force_full: bool, max_bytes: int=_CLI_MAX_OUTPUT_BYTES) -> str:
    max_bytes = _resolve_output_budget(payload, summary=summary, max_bytes=max_bytes)
    pretty = json.dumps(payload, ensure_ascii=False, indent=2)
    if force_full:
        return pretty
    if not summary and len(pretty.encode("utf-8")) <= max_bytes:
        return pretty
    if isinstance(payload, Mapping) and str(payload.get("schema") or "") == "skill-retro-diagnostic/v1":
        for proposal_limit, observation_limit, top_items in ((8, 5, 3), (6, 4, 2), (4, 3, 2), (3, 2, 1)):
            compact_diagnostic = _compact_diagnostic_payload(payload, proposal_limit=proposal_limit, observation_limit=observation_limit, top_items=top_items)
            compact_text = json.dumps(compact_diagnostic, ensure_ascii=False, separators=(",", ":"))
            if len(compact_text.encode("utf-8")) <= max_bytes:
                return compact_text
        minimal_text = json.dumps(_minimal_diagnostic_payload(payload), ensure_ascii=False, separators=(",", ":"))
        if len(minimal_text.encode("utf-8")) <= max_bytes:
            return minimal_text
    for profile in _COMPACT_PROFILES:
        compact_payload = _compact_value(payload, depth=0, path=(), profile=profile)
        compact_text = json.dumps(compact_payload, ensure_ascii=False, separators=(",", ":"))
        if len(compact_text.encode("utf-8")) <= max_bytes:
            return compact_text
    fallback = _fallback_compact_payload(payload)
    fallback_text = json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
    if len(fallback_text.encode("utf-8")) <= max_bytes:
        return fallback_text
    # Keep top-level keys, but force tiny placeholder values if needed.
    if isinstance(fallback, dict):
        tiny = {
            str(key): (
                fallback[key]
                if isinstance(fallback.get(key), (int, float, bool)) or fallback.get(key) is None
                else {"_truncated": True}
            )
            for key in fallback
        }
        tiny["summary"] = True
        tiny["truncated"] = True
        tiny_text = json.dumps(tiny, ensure_ascii=False, separators=(",", ":"))
        if len(tiny_text.encode("utf-8")) <= max_bytes:
            return tiny_text
    return json.dumps({"summary": True, "truncated": True, "schema": str(getattr(payload, "get", lambda *_: "unknown")("schema") if isinstance(payload, Mapping) else "unknown")}, ensure_ascii=False, separators=(",", ":"))


def _emit_json(payload: Any, *, summary: bool=False, force_full: bool=False) -> None:
    print(_render_json_payload(payload, summary=summary, force_full=force_full))


def _add_common_source_args(p: argparse.ArgumentParser) -> None:
    p.add_argument('--skill', '--target-skill', dest='skill', default=None, help='Target skill name (or single-skill direct mode).')
    p.add_argument('--warehouse-db', type=Path, default=None)
    p.add_argument('--copilot-db', type=Path, default=None)
    p.add_argument('--copilot-sessions-dir', type=Path, default=None)
    p.add_argument('--usage-jsonl', type=Path, default=None)
    p.add_argument('--trace-export', type=Path, default=None)
    p.add_argument('--handoff-root', type=Path, default=None)
    p.add_argument('--skills-root', type=Path, default=DEFAULT_SKILLS_ROOT)
    p.add_argument('--dev-root', type=Path, default=DEFAULT_DEV_ROOT)
    p.add_argument('--icloud-sync-dir', type=Path, default=None)
    p.add_argument('--telemetry-shards-dir', type=Path, default=None)
    p.add_argument('--falcon-db', '--db-path', dest='falcon_db', type=Path, default=None, help='Optional read-only Falcon SQLite database.')
    p.add_argument('--isolated-fixtures', action='store_true', default=False, help='Treat custom --handoff-root as isolated test fixture mode and disable default home telemetry sources.')
    p.add_argument('--days', type=int, default=30)
    p.add_argument('--limit-sessions', type=int, default=DEFAULT_MAX_COPILOT_SESSIONS_SCAN, help='Bound recent Copilot session scanning (default 60).')
    p.add_argument('--deep-all', action='store_true', default=False, help='Opt into an unbounded historical session scan.')
    p.add_argument('--summary', '--compact', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
    p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
    p.add_argument('--json', action='store_true', default=True)


def main(argv: list[str] | None=None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    known_subcommands = {'probe', 'triage', 'falcon-health', 'jev-health', 'diagnose', 'verify-findings', 'uptake-check', 'emit-briefs', 'emit-relay', 'record-m1-receipt', 'rollup', 'skill-retro', 'roi', 'skill-roi'}
    if not args_list or args_list[0] in {'-h', '--help'}:
        top = _SelfDisclosingArgumentParser(prog='skill_retro.py', description='3-Stage Skill Progressive Self-Evolution: Fast Probe -> Cheap Worker + Jev Triage -> 1 M2 -> K (0..3) Parallel M1 TLs -> M2 Rollup.')
        top.add_argument('command', nargs='?', choices=sorted(known_subcommands), help='Subcommand: probe | triage | diagnose | verify-findings | uptake-check | emit-briefs | emit-relay | record-m1-receipt | rollup | roi')
        _add_common_source_args(top)
        top.parse_args(args_list)
        return 0
    cmd = args_list[0]
    rest = args_list[1:]
    if cmd.startswith('-'):
        cmd = 'diagnose'
        rest = args_list
    elif cmd not in known_subcommands:
        sys.stderr.write(f'[skill-retro] Unknown subcommand: {cmd!r}\n  Valid subcommands: probe, triage, diagnose, verify-findings, uptake-check, emit-briefs, emit-relay, record-m1-receipt, rollup, roi\n  Reference: skills/skill-retro/references/progressive-evolution-playbook.md\n')
        raise SystemExit(2)
    if cmd == 'verify-findings':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py verify-findings')
        g = p.add_mutually_exclusive_group(required=True)
        g.add_argument('--findings-json', '--input', dest='findings_json', help='Inline JSON string, "-" for stdin, @file, or existing JSON file path of blind-review findings.')
        g.add_argument('--findings-file', type=Path, default=None, help='Path to findings JSON file.')
        p.add_argument('--cwd', '--worktree', '--repo', '--dir', '--root', '--target-dir', '--handoff-dir', '--handoff-root', dest='cwd', type=Path, default=None, help='Working directory for executing repro_cmd (default: cwd).')
        p.add_argument('--timeout', dest='timeout_sec', type=float, default=VERIFY_FINDINGS_MAX_TIMEOUT_SEC, help='Per-finding repro timeout in seconds (clamped <= 10s).')
        p.add_argument('--strict', action='store_true', default=False, help='Exit 1 if any Class A auto-fix or Class C owner-tradeoff finding is confirmed.')
        p.add_argument('--summary', '--compact', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        findings_input: Any = ns.findings_json if ns.findings_json is not None else str(ns.findings_file)
        try:
            out = verify_blind_review_findings(findings_input, cwd=ns.cwd, timeout_sec=ns.timeout_sec, summary=ns.summary)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f'[skill-retro] verify-findings error: {exc}\n  Fix: pass valid JSON array or {{"findings": [...]}} with id, title, category (contract_breach|architecture_smell|tradeoff), and repro_cmd.\n  Reference: skills/skill-retro/references/progressive-evolution-playbook.md\n')
            raise SystemExit(2) from exc
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 1 if ns.strict and (out['confirmed_auto_fix'] or out['owner_tradeoffs']) else 0
    if cmd == 'uptake-check':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py uptake-check')
        p.add_argument('--skill', '--skills', '--target-skill', dest='skill', default=None, help='Comma-separated expected skill(s) to evaluate.')
        p.add_argument('--triggered-skills', default=None, help='Comma-separated triggered skills observed in trace (defaults to expected skills).')
        p.add_argument('--target-dir', '--worktree', '--dir', '--cwd', '--repo', '--root', '--handoff-dir', '--handoff-root', '--emit-briefs', dest='target_dir', type=Path, default=None, help='Target workspace/directory to inspect.')
        p.add_argument('--scenario', default='skills_available_unmentioned', choices=sorted(VALID_SKILL_SCENARIOS), help='3-condition scenario: skills_unavailable | skills_available_unmentioned | skills_available_mentioned.')
        p.add_argument('--uptake-map', dest='uptake_map_path', type=Path, default=None, help='Custom uptake_map.json path.')
        p.add_argument('--baseline-pct', type=float, default=None, help='Baseline (skills_unavailable) evaluator score percentage.')
        p.add_argument('--skill-pct', type=float, default=None, help='Skill-enabled evaluator score percentage.')
        p.add_argument('--build-success', action='store_true', default=None)
        p.add_argument('--strict', action='store_true', default=False, help='Exit 1 if any hard uptake check fails.')
        p.add_argument('--summary', '--compact', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        out = evaluate_skill_uptake(skills=ns.skill, triggered_skills=ns.triggered_skills, target_dir=ns.target_dir, scenario=ns.scenario, uptake_map_path=ns.uptake_map_path, baseline_evaluator_pct=ns.baseline_pct, skill_evaluator_pct=ns.skill_pct, build_success=ns.build_success)
        if not out['ok']:
            drawers = sorted({str(c.get('remediation_drawer')) for c in out.get('static_checks') or [] if c.get('status') == UPTAKE_STATUS_FAILED and c.get('remediation_drawer')})
            if drawers:
                sys.stderr.write(f"[skill-retro] Hard uptake check failure(s) detected. Read {', '.join(drawers[:3])} for remediation rules.\n")
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 1 if ns.strict and (not out['ok']) else 0
    if cmd == 'probe':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py probe')
        _add_common_source_args(p)
        p.add_argument('--aspect', '--aspects', dest='aspect', default=None, help='Optional aspect filter (l0,l1,l2,l3,creative,eval).')
        p.add_argument('--fast', action='store_true', default=True, help='Sub-second watermark/signal scan (default True).')
        p.add_argument('--deep', dest='fast', action='store_false', help='Force full session/DB scan during probe.')
        ns = p.parse_args(rest)
        out = probe_skills(skill=ns.skill, aspect=ns.aspect, fast=ns.fast, summary=ns.summary, warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, days=ns.days, falcon_db=ns.falcon_db)
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 0
    if cmd in {'falcon-health', 'jev-health'}:
        p = _SelfDisclosingArgumentParser(prog=f'skill_retro.py {cmd}')
        p.add_argument('--falcon-db', '--db-path', dest='falcon_db', type=Path, default=None)
        p.add_argument('--skill', default=None)
        p.add_argument('--min-samples', type=int, default=5)
        p.add_argument('--grey-threshold', type=float, default=0.25)
        p.add_argument('--strict', action='store_true', default=False)
        p.add_argument('--summary', '--compact', action='store_true', default=False)
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False)
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        out = probe_falcon_jev_health(ns.falcon_db, min_samples=ns.min_samples, grey_threshold=ns.grey_threshold, skill=ns.skill, strict=ns.strict)
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 1 if not out.get('ok') and (ns.strict or ns.falcon_db is not None) else 0
    if cmd == 'triage':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py triage')
        _add_common_source_args(p)
        p.add_argument('--aspect', '--aspects', dest='aspect', default=None)
        p.add_argument('--pick-one', action='store_true', default=False, help='Pick the single top actionable skill.')
        p.add_argument('--pick-top', type=int, default=None, help='Pick top N mutually disjoint skills for parallel Wave 1 (default 3 in daily autonomous batch).')
        p.add_argument('--use-jev', action='store_true', default=True, help='Use jev_client.py jev_decide with deterministic fallback.')
        p.add_argument('--no-jev', dest='use_jev', action='store_false')
        p.add_argument('--mock-jev-json', default=None, help='Inline JSON or file path for deterministic Jev testing.')
        p.add_argument('--emit-briefs', '--handoff-dir', dest='emit_briefs', type=Path, default=None)
        p.add_argument('--coupled-with', default=None, help='Explicitly lock a coupled Guest Skill into the same worktree.')
        p.add_argument('--relay-to', default=None, help='Emit a Wave 2 Cross-Skill Relay Brief to this Guest Skill.')
        p.add_argument('--relay-requirement', default='', help='Requirement text for --relay-to.')
        ns = p.parse_args(rest)
        relays_list = [{'from_skill': ns.skill or '', 'to_skill': ns.relay_to, 'requirement': ns.relay_requirement}] if ns.relay_to else None
        out = triage_skills(skill=ns.skill, aspect=ns.aspect, pick_one=ns.pick_one, pick_top=ns.pick_top, use_jev=ns.use_jev, mock_jev_json=ns.mock_jev_json, emit_briefs_dir=ns.emit_briefs, coupled_with=ns.coupled_with, relays=relays_list, summary=ns.summary, warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, days=ns.days, falcon_db=ns.falcon_db)
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 0
    if cmd == 'emit-relay':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py emit-relay')
        p.add_argument('--from', '--from-skill', '--host', dest='from_skill', required=True, help='Host skill originating the relay.')
        p.add_argument('--to', '--to-skill', '--guest', dest='to_skill', required=True, help='Guest skill to update in Wave 2.')
        p.add_argument('--requirement', required=True, help='Concrete contract/CLI change required in Guest skill.')
        p.add_argument('--evidence-summary', default='', help='Optional observed failure/telemetry summary.')
        p.add_argument('--wave', type=int, default=2, help='Target wave number (default 2).')
        p.add_argument('--emit-briefs', '--handoff-dir', '--handoff-root', '--dir', '--root', '--target-dir', '--cwd', '--repo', dest='emit_briefs', type=Path, required=True)
        p.add_argument('--summary', '--compact', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        try:
            out = emit_cross_skill_relay(from_skill=ns.from_skill, to_skill=ns.to_skill, requirement=ns.requirement, emit_dir=ns.emit_briefs, evidence_summary=ns.evidence_summary, wave=ns.wave)
        except ValueError as exc:
            sys.stderr.write(f'[skill-retro] Relay error: {exc}\n  Fix: pass distinct `--from <host>` and `--to <guest>` skill names.\n  Reference: skills/skill-retro/references/progressive-evolution-playbook.md\n')
            raise SystemExit(2) from exc
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 0
    if cmd == 'record-m1-receipt':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py record-m1-receipt')
        p.add_argument('--skill', '--target-skill', dest='skill', required=True, help='Skill investigated by this independent M1 TL.')
        p.add_argument('--status', required=True, choices=('FIXED_AND_MERGED', 'HEALTHY_NO_ISSUES', 'CROSS_SKILL_RELAY'), help='Final M1 TL deep-reasoning outcome.')
        p.add_argument('--handoff-root', '--emit-briefs', '--handoff-dir', '--dir', '--root', '--target-dir', '--cwd', '--repo', dest='handoff_root', type=Path, default=DEFAULT_HANDOFF_ROOT)
        p.add_argument('--summary', dest='summary_arg', nargs='?', const=_COMPACT_SENTINEL, default=None, help='Concise M1 TL finding / fix summary. Use `--summary` (no value) for compact output alias.')
        p.add_argument('--compact', dest='compact_output', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
        p.add_argument('--pr-url', default=None)
        p.add_argument('--pr-number', type=int, default=None)
        p.add_argument('--commit-sha', default=None)
        p.add_argument('--writers-spawned', type=int, default=None)
        p.add_argument('--reviewers-spawned', type=int, default=None)
        p.add_argument('--relay-to', default=None)
        p.add_argument('--relay-requirement', default='')
        p.add_argument('--mode', choices=('full', 'partial'), default='full')
        p.add_argument('--aspects', '--aspect', dest='aspects', default=None)
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        compact_output = bool(ns.compact_output)
        receipt_summary = ''
        if ns.summary_arg == _COMPACT_SENTINEL:
            compact_output = True
        elif ns.summary_arg is not None:
            receipt_summary = ns.summary_arg
        out = record_m1_retro_receipt(skill=ns.skill, status=ns.status, handoff_root=ns.handoff_root, summary=receipt_summary, pr_url=ns.pr_url, pr_number=ns.pr_number, commit_sha=ns.commit_sha, writers_spawned=ns.writers_spawned, reviewers_spawned=ns.reviewers_spawned, relay_to=ns.relay_to, relay_requirement=ns.relay_requirement, mode=ns.mode, aspects=ns.aspects)
        _emit_json(out, summary=compact_output, force_full=ns.full_output)
        return 0
    if cmd == 'rollup':
        p = _SelfDisclosingArgumentParser(prog='skill_retro.py rollup')
        p.add_argument('--handoff-root', '--emit-briefs', '--handoff-dir', '--dir', '--root', '--target-dir', '--cwd', '--repo', dest='handoff_root', type=Path, default=DEFAULT_HANDOFF_ROOT)
        p.add_argument('--skills', '--skill', dest='skills', default=None, help='Optional comma-separated skill list to roll up.')
        p.add_argument('--date', dest='target_date', default=None, help='Target date YYYY-MM-DD (default CST today).')
        p.add_argument('--repo-root', type=Path, default=None, help='Optional git repository root to verify claimed commit SHAs.')
        p.add_argument('--verify-grounding', action='store_true', default=False, help='Verify claimed FIXED_AND_MERGED SHAs against git history.')
        p.add_argument('--output', type=Path, default=None, help='Optional output JSON path.')
        p.add_argument('--markdown-output', type=Path, default=None, help='Optional markdown summary output path.')
        p.add_argument('--summary', '--compact', action='store_true', default=False, help='Bound output arrays for compact ACI consumption.')
        p.add_argument('--full', '--no-truncate', '--verbose', dest='full_output', action='store_true', default=False, help='Disable bounded output and print full payload.')
        p.add_argument('--json', action='store_true', default=True)
        ns = p.parse_args(rest)
        out = rollup_m1_retro_receipts(handoff_root=ns.handoff_root, skills=ns.skills, target_date=ns.target_date, output_path=ns.output, repo_root=ns.repo_root, verify_grounding=ns.verify_grounding)
        if ns.markdown_output is not None:
            ns.markdown_output.parent.mkdir(parents=True, exist_ok=True)
            ns.markdown_output.write_text(str(out.get('markdown_summary') or ''), encoding='utf-8')
        _emit_json(out, summary=ns.summary, force_full=ns.full_output)
        return 0
    if cmd in {'roi', 'skill-roi'}:
        p = _SelfDisclosingArgumentParser(prog=f'skill_retro.py {cmd}')
        _add_common_source_args(p)
        p.add_argument('--magpie-usage', type=Path, default=None)
        p.add_argument('--dsh-sessions', type=Path, default=DEFAULT_DSH_SESSIONS)
        p.add_argument('--icloud-roi-path', type=Path, default=None)
        p.add_argument('--no-icloud-mirror', action='store_true')
        p.add_argument('--auto-propose', action='store_true')
        p.add_argument('--proposals-path', type=Path, default=DEFAULT_PROPOSALS_PATH)
        ns = p.parse_args(rest)
        report = compute_skill_roi(warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, skills_root=ns.skills_root, dev_root=ns.dev_root, magpie_usage=ns.magpie_usage, dsh_sessions=ns.dsh_sessions, telemetry_shards_dir=ns.telemetry_shards_dir, icloud_sync_dir=ns.icloud_sync_dir, mirror_icloud_roi=False if ns.no_icloud_mirror else None, icloud_roi_path=ns.icloud_roi_path)
        if ns.auto_propose:
            queued = _queue_recommendations(report.get('low_roi_proposals', []), ns.proposals_path)
            report.update(auto_proposed=queued, proposals_written=len(queued), proposals_skipped=len(report.get('low_roi_proposals', [])) - len(queued))
        _emit_json(report, summary=ns.summary, force_full=ns.full_output)
        return 0
    p = _SelfDisclosingArgumentParser(prog=f'skill_retro.py {cmd}')
    _add_common_source_args(p)
    emit_aliases = ['--emit-briefs', '--handoff-dir']
    if cmd == 'emit-briefs':
        emit_aliases.extend(['--dir', '--root', '--target-dir', '--cwd', '--repo'])
    p.add_argument(*emit_aliases, dest='emit_briefs', type=Path, default=None)
    p.add_argument('--mode', choices=('full', 'partial', 'auto'), default='full')
    p.add_argument('--aspects', '--aspect', dest='aspects', default=None, help='Comma-separated aspects (l0,l1,l2,l3,creative,eval).')
    p.add_argument('--pick-one', action='store_true', default=False, help='Auto-pick top 1 actionable skill via Stage 1+2 if --skill is omitted.')
    p.add_argument('--pick-top', type=int, default=None, help='Auto-pick top N disjoint skills via Stage 1+2.')
    p.add_argument('--use-jev', action='store_true', default=False)
    p.add_argument('--mock-jev-json', default=None)
    p.add_argument('--coupled-with', default=None, help='Lock a coupled Guest Skill into the same worktree Owned Paths.')
    p.add_argument('--relay-to', default=None, help='Emit a Wave 2 Cross-Skill Relay Brief to this Guest Skill.')
    p.add_argument('--relay-requirement', default='', help='Requirement text for --relay-to.')
    p.add_argument('--icloud-roi-path', type=Path, default=None)
    p.add_argument('--local-roi-path', type=Path, default=None)
    p.add_argument('--no-roi-mirror', action='store_true')
    p.add_argument('--auto-propose', action='store_true')
    p.add_argument('--proposals-path', type=Path, default=DEFAULT_PROPOSALS_PATH)
    ns = p.parse_args(rest)
    target_skill = ns.skill
    eff_mode = 'full' if ns.mode == 'auto' else ns.mode
    eff_aspects = ns.aspects
    triage_meta: dict[str, Any] | None = None
    if (ns.pick_one or ns.pick_top is not None or ns.mode == 'auto') and (not target_skill):
        triage_meta = triage_skills(skill=None, aspect=ns.aspects, pick_one=True if ns.pick_top is None else False, pick_top=ns.pick_top, use_jev=ns.use_jev, mock_jev_json=ns.mock_jev_json, warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, days=ns.days, falcon_db=ns.falcon_db)
        if ns.pick_top is not None and int(ns.pick_top) > 1 and (ns.emit_briefs is not None):
            multi_selected = list(triage_meta.get('selected_skills') or [])
            combined_briefs: list[dict[str, Any]] = []
            combined_specs: list[dict[str, Any]] = []
            combined_relays: list[dict[str, Any]] = []
            wave1_hosts: list[dict[str, Any]] = []
            wave2_relays: list[dict[str, Any]] = []
            last_report: dict[str, Any] | None = None
            for item in multi_selected:
                sk_name = str(item.get('skill') or '')
                sk_mode = str(item.get('mode') or ('full' if ns.mode == 'auto' else ns.mode))
                sk_aspects = item.get('aspects') if ns.aspects is None else ns.aspects
                sub_rep = compute_skill_retro(warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, skill=sk_name, emit_briefs_dir=ns.emit_briefs, mode=sk_mode, aspects=sk_aspects, coupled_with=ns.coupled_with, days=ns.days, limit_sessions=None if ns.deep_all else ns.limit_sessions, auto_propose=ns.auto_propose, proposals_path=ns.proposals_path, icloud_sync_dir=ns.icloud_sync_dir, icloud_roi_path=ns.icloud_roi_path, local_roi_path=ns.local_roi_path, mirror_roi_snapshot=False if ns.no_roi_mirror else None, isolated_fixtures=bool(ns.isolated_fixtures))
                last_report = sub_rep
                eb = sub_rep.get('emitted_briefs') or {}
                combined_briefs.extend(eb.get('briefs') or [])
                combined_specs.extend(eb.get('m1_goal_specs') or [])
                combined_relays.extend(eb.get('cross_skill_relays') or [])
                wp = eb.get('wave_plan') or {}
                wave1_hosts.extend(wp.get('wave_1_disjoint_hosts') or [])
                wave2_relays.extend(wp.get('wave_2_cross_skill_relays') or [])
            base_report = last_report or compute_skill_retro(warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, skill=None, emit_briefs_dir=None, mode=eff_mode, aspects=eff_aspects, days=ns.days, limit_sessions=None if ns.deep_all else ns.limit_sessions, mirror_roi_snapshot=False, isolated_fixtures=bool(ns.isolated_fixtures))
            m2_plan = build_m2_dispatch_plan(combined_briefs, handoff_root=ns.emit_briefs, dev_root=ns.dev_root)
            base_report['emitted_briefs'] = {'briefs_dir': str(ns.emit_briefs / 'briefs' if ns.emit_briefs.name != 'briefs' else ns.emit_briefs), 'handoff_root': str(ns.emit_briefs.parent if ns.emit_briefs.name == 'briefs' else ns.emit_briefs), 'status': 'ACTIONABLE' if combined_briefs else 'HEALTHY_NO_ISSUES', 'status_message': f'Emitted {len(combined_briefs)} per-skill M1 Goal spec(s) & brief(s)' if combined_briefs else 'healthy / 0 issues found (no changes needed)', 'm1_tls_to_spawn': len(combined_briefs), 'writers_spawned': len(combined_briefs), 'mode': eff_mode, 'role_slots_reused': ['M1-TL', 'writer', 'reviewer'] if combined_briefs else [], 'new_agent_roles_created': 0, 'count': len(combined_briefs), 'briefs': combined_briefs, 'm1_goal_specs': combined_specs, 'm2_dispatch_plan': m2_plan, 'cross_skill_relays': combined_relays, 'wave_plan': {'wave_1_disjoint_hosts': wave1_hosts, 'wave_2_cross_skill_relays': wave2_relays}}
            base_report['m2_dispatch_plan'] = m2_plan
            base_report['stage2_triage'] = {'picked_skill': triage_meta.get('picked_skill'), 'picked_mode': triage_meta.get('picked_mode'), 'picked_aspects': triage_meta.get('picked_aspects'), 'selected_skills': triage_meta.get('selected_skills'), 'excluded_by_active_lease': triage_meta.get('excluded_by_active_lease'), 'm2_dispatch_plan': m2_plan}
            _emit_json(base_report, summary=ns.summary, force_full=ns.full_output)
            return 0
        target_skill = triage_meta.get('picked_skill')
        if ns.mode == 'auto' and triage_meta.get('picked_mode') in {'partial', 'full'}:
            eff_mode = str(triage_meta['picked_mode'])
        if not eff_aspects and triage_meta.get('picked_aspects'):
            eff_aspects = ','.join(triage_meta['picked_aspects'])
    relays_list = [{'from_skill': target_skill or '', 'to_skill': ns.relay_to, 'requirement': ns.relay_requirement}] if ns.relay_to else None
    report = compute_skill_retro(warehouse_db=ns.warehouse_db, copilot_db=ns.copilot_db, copilot_sessions_dir=ns.copilot_sessions_dir, usage_jsonl=ns.usage_jsonl, trace_export_path=ns.trace_export, handoff_root=ns.handoff_root, skills_root=ns.skills_root, dev_root=ns.dev_root, telemetry_shards_dir=ns.telemetry_shards_dir, skill=target_skill, emit_briefs_dir=ns.emit_briefs, mode=eff_mode, aspects=eff_aspects, coupled_with=ns.coupled_with, relays=relays_list, days=ns.days, limit_sessions=None if ns.deep_all else ns.limit_sessions, auto_propose=ns.auto_propose, proposals_path=ns.proposals_path, icloud_sync_dir=ns.icloud_sync_dir, icloud_roi_path=ns.icloud_roi_path, local_roi_path=ns.local_roi_path, mirror_roi_snapshot=False if ns.no_roi_mirror else None, isolated_fixtures=bool(ns.isolated_fixtures))
    if triage_meta is not None:
        report['stage2_triage'] = {'picked_skill': triage_meta.get('picked_skill'), 'picked_mode': triage_meta.get('picked_mode'), 'picked_aspects': triage_meta.get('picked_aspects'), 'selected_skills': triage_meta.get('selected_skills'), 'excluded_by_active_lease': triage_meta.get('excluded_by_active_lease')}
    _emit_json(report, summary=ns.summary, force_full=ns.full_output)
    return 0
