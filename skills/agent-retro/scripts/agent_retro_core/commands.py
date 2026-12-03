from __future__ import annotations

from . import base as _base
from . import metrics as _metrics
from . import contracts as _contracts
from . import horizon as _horizon
from . import analysis as _analysis
globals().update({k: v for module in (_base, _metrics, _contracts, _horizon, _analysis) for k, v in vars(module).items() if not k.startswith("__")})

_JSON_FACTS_SCHEMA = "agent-retro-json-facts/v1"
_JSON_PREVIEW_BYTES = 16_000
_SUMMARY_OUTPUT = 8_000


def _compact_value(value: Any, *, depth: int = 0, list_limit: int = 8,
                   string_limit: int = 420, map_limit: int = 24) -> Any:
    if isinstance(value, str):
        if len(value) <= string_limit:
            return value
        return value[: max(0, string_limit - 16)] + "... [truncated]"
    if isinstance(value, list):
        return [_compact_value(item, depth=depth + 1, list_limit=list_limit,
                               string_limit=string_limit, map_limit=map_limit)
                for item in value[:list_limit]]
    if isinstance(value, dict):
        items = list(value.items())
        if depth > 0 and len(items) > map_limit:
            items = items[:map_limit]
        return {str(key): _compact_value(item, depth=depth + 1, list_limit=list_limit,
                                         string_limit=string_limit, map_limit=map_limit)
                for key, item in items}
    return value


def _compact_payload(payload: Any, *, list_limit: int, string_limit: int,
                     map_limit: int, summary: bool) -> Any:
    compact = _compact_value(payload, list_limit=list_limit, string_limit=string_limit,
                             map_limit=map_limit)
    if isinstance(compact, dict):
        compact["truncated"] = True
        if isinstance(payload, dict) and isinstance(payload.get("horizon"), list):
            compact["total_horizon_sessions"] = len(payload["horizon"])
        if isinstance(payload, dict) and isinstance(payload.get("observations"), list):
            compact["total_observations"] = len(payload["observations"])
        if summary:
            compact["summary"] = True
    return compact


def _bounded_json(payload: Any, *, budget: int, summary: bool) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    if not summary and len(raw.encode("utf-8")) <= budget:
        return raw
    policies = ((3, 180, 16), (1, 100, 10)) if summary else ((12, 520, 32), (5, 260, 20), (1, 100, 10))
    for list_limit, string_limit, map_limit in policies:
        compact = _compact_payload(payload, list_limit=list_limit, string_limit=string_limit,
                                   map_limit=map_limit, summary=summary)
        text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text.encode("utf-8")) <= budget:
            return text
    if isinstance(payload, dict):
        compact = _compact_payload(payload, list_limit=1, string_limit=48, map_limit=4, summary=summary)
        for key, value in list(compact.items()):
            if key in {"schema", "ok", "truncated", "summary", "total_horizon_sessions", "total_observations"}:
                continue
            if isinstance(value, list):
                compact[key] = value[:1]
            elif isinstance(value, dict):
                compact[key] = {}
            elif isinstance(value, str):
                compact[key] = value[:48]
        text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text.encode("utf-8")) <= budget:
            return text
        compact = {key: (value if key in {"schema", "ok", "truncated", "summary"} else
                         [] if isinstance(value, list) else {} if isinstance(value, dict) else value)
                   for key, value in compact.items()}
        return json.dumps(compact, ensure_ascii=False, separators=(",", ":"), default=str)
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)[:budget]


def _compact_print(payload: Any, as_json: bool, summary: bool = False) -> None:
    payload = _redact_obj(payload)
    if as_json:
        text = _bounded_json(payload, budget=_SUMMARY_OUTPUT if summary else MAX_OUTPUT, summary=summary)
    elif isinstance(payload, dict):
        text = "\n".join([f"agent-retro: {payload.get('schema', 'ok')}", f"observations={len(payload.get('observations', []))} k={payload.get('k_cap', 0)}", "unknown sources remain unknown; no issue was published."])
    else:
        text = _text(payload)
    print(_redact(text))


def _load_issue_renderer():
    path = ROOT / "skills" / "issue-brief" / "scripts" / "verify_issue_format.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("agent_retro_issue_renderer", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, ImportError):
        return None
    return module


def _safe_write(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return False
    path.write_text(_redact(text), encoding="utf-8")
    return True


def _selected(scan: dict[str, Any], pick_top: int = 3, skill: str | None = None, *, include_pre_fix: bool = False) -> list[dict[str, Any]]:
    by_skill: dict[str, dict[str, Any]] = {}
    priority = {"E4_unfaithful_receipt_and_cancelled_noise": 100, "R2_m2_direct_code_edit": 95, "I3_l2_exit2_and_output_bloat": 90, "E1_blind_spin_loop_vs_progressive_catch": 80}
    active_leases = set(scan.get("active_leases", []))
    excluded = set(scan.get("excluded_by_active_lease", []))
    for item in scan.get("observations", []):
        if not include_pre_fix and item.get("fix_bucket") == "pre_fix" and int(item.get("post_fix_count", 0) or 0) == 0:
            continue
        if skill and item.get("upstream_skill") != skill and item.get("skill") != skill:
            continue
        candidate_skill = item.get("upstream_skill") or item.get("skill") or "unknown"
        if not skill and candidate_skill in active_leases:
            excluded.add(candidate_skill)
            continue
        if item.get("count", 0) < 3 and item["metric"] not in priority:
            continue
        key = item.get("upstream_skill") or item.get("skill") or "unknown"
        base_count = int(item.get("post_fix_count", item.get("count", 0)) or 0) if not include_pre_fix else int(item.get("count", 0) or 0)
        score = base_count + priority.get(item["metric"], 0)
        if key not in by_skill or score > by_skill[key].get("_score", -1):
            copy = dict(item); copy["_score"] = score; by_skill[key] = copy
    chosen = sorted(by_skill.values(), key=lambda x: (-x["_score"], x["upstream_skill"]))[:pick_top]
    for item in chosen:
        item.pop("_score", None)
    scan["excluded_by_active_lease"] = sorted(excluded)
    return chosen


def _brief_text(skill: str, item: dict[str, Any], root: Path) -> tuple[str, str, str]:
    owned = f"skills/{skill}/**\nscripts/test_{skill.replace('-', '_')}*.py"
    spec = (f"# Agent Retro remediation: {skill}\n\nGoal: address `{item['metric']}` using the first-fault evidence below.\n\n"
            f"## Owned Paths\n- {owned}\n\n## Interfaces\n- Consumes: events.jsonl, handoff receipts, optional aidata (read-only).\n"
            "- Produces: one physical lock, positive replay, counter-case replay, and R10 receipt.\n\n"
            f"## Acceptance\n- Preserve progressive disclosure exemption when applicable.\n- Attribute the first upstream skill, not downstream symptoms.\n- Run targeted tests and a strict skill-contract audit.\n\n## M1 dispatch guardrails\n- Do not pre-read full target scripts before dispatching Writer.\n- Require an explicit coding or cross-vendor model; never inherit `group/steering`.\n- Expand absolute owned paths before Writer source inspection.\n\nEvidence: {json.dumps(item, ensure_ascii=False)}\n")
    skill_tests = f"test_{skill.replace('-', '_')}*.py"
    brief = (f"# Writer brief — agent-retro remediation for {skill}\n\n## Owned Paths\n- {owned}\n- {root}/receipts/* (R10 only)\n\n## Required behavior\nImplement the smallest physical lock for `{item['metric']}`. Do not change unrelated skills, CI policy, or public secrets. Add positive and counter-case fixtures.\n\n## M1 dispatch guardrails\n- Do not pre-read full target scripts in M1 before dispatching Writer; the Writer owns source inspection.\n- Dispatch Writer with an explicit coding or cross-vendor model; never inherit `group/steering`.\n- Expand and pass absolute owned paths before source inspection.\n\n## Verification\n- Run targeted-first checks: `python3 -m unittest discover -s scripts -p \"{skill_tests}\"`.\n- Run strict skill checks: `python3 skills/skill-contract/scripts/skill_contract.py audit --skill {skill} --strict` and `python3 skills/skill-contract/scripts/skill_contract.py eval --skill {skill} --strict`.\n- Only after targeted checks pass, run any final full-suite gate such as `./scripts/verify`; never run `--all` or `./scripts/verify` mid-flight.\n- Record exact exit codes in R10.\n")
    ledger = (f"# Goal: agent-retro-{skill}\n\nstatus: ready\n\n## Owned Paths\n- {owned}\n\n## Interfaces\n- Consumes: events.jsonl, handoff receipts, optional aidata.\n- Produces: physical lock, positive/counter replay, R10 receipt.\n\n## Acceptance\n- Exact targeted test and strict audit exit 0.\n- No live issue publication or schedule mutation during validation.\n")
    return spec, brief, ledger


def command_probe(args: argparse.Namespace) -> dict[str, Any]:
    if int(getattr(args, "days", 30) or 30) <= 3 and not getattr(args, "fast", False):
        args._probe_budget = True
    return _scan(args)


def command_horizon(args: argparse.Namespace) -> dict[str, Any]:
    args._include_horizon = True
    args._horizon_only = True
    result = _scan(args)
    result["schema"] = "agent-retro-horizon/v1"
    result["horizon"] = [row for row in result.get("observations", []) if row.get("layer") == "horizon"]
    result["min_turns"] = args.min_turns
    result["min_duration_min"] = args.min_duration_min
    return result


def _agent_retro_coverage(scan: Mapping[str, Any]) -> str:
    source = scan.get("source") if isinstance(scan.get("source"), Mapping) else scan
    event_source = source.get("events") if isinstance(source.get("events"), Mapping) else {}
    handoff_source = source.get("handoff") if isinstance(source.get("handoff"), Mapping) else {}
    if not event_source.get("available") and not handoff_source.get("available"):
        return "missing"
    coverage = scan.get("coverage") if isinstance(scan.get("coverage"), Mapping) else {}
    sessions = int(coverage.get("sessions", 0) or 0)
    return "healthy" if sessions > 0 and not coverage.get("incomplete") else "degraded"


def collect_agent_retro_snapshot(
    *,
    days: int = 3,
    handoff_root: Path | None = None,
    output_path: Path | None = None,
    watermark_path: Path | None = None,
    persist: bool = True,
    target_date: Any | None = None,
) -> dict[str, Any]:
    """Collect a deterministic three-day snapshot without network or Multica side effects."""
    args = argparse.Namespace(
        days=max(1, int(days)), role=None, layer=None, fast=True,
        handoff_root=str(handoff_root) if handoff_root else None, handoff_dir=None,
    )
    scan = _scan(args)
    if target_date is None:
        import inspect
        caller = inspect.currentframe()
        try:
            back = caller.f_back if caller is not None else None
            if back is not None and back.f_code.co_name == "_default_loop_collector" and back.f_locals.get("date_str"):
                target_date = back.f_locals["date_str"]
        finally:
            del caller
    if target_date is not None:
        date_str = target_date.isoformat() if hasattr(target_date, "isoformat") else str(target_date)
    else:
        date_str = datetime.now(timezone.utc).astimezone(CST).date().isoformat()
    coverage = _agent_retro_coverage(scan)
    sessions = int((scan.get("coverage") or {}).get("sessions", 0) or 0)
    cohort = hashlib.sha256(json.dumps(
        {"observations": scan.get("observations", []), "sessions": sessions, "coverage": coverage},
        ensure_ascii=False, sort_keys=True, default=str,
    ).encode("utf-8")).hexdigest()[:16]
    snapshot = {
        "schema": "agent-retro-collect/v1",
        "ok": True,
        "date": date_str,
        "window_days": max(1, int(days)),
        "dedup_key": f"agent-retro-autopilot-{date_str}",
        "cursor": f"agent-retro-autopilot-{date_str}",
        "summary": {
            "sample_size": sessions,
            "sessions": sessions,
            "coverage_status": coverage,
            "coverage": coverage,
            "observation_count": len(scan.get("observations", [])),
        },
        "coverage": {"sessions": sessions, "status": coverage},
        "scan": scan,
        "watermark": cohort,
    }
    if persist:
        target = output_path or DEFAULT_COLLECT_OUTPUT
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        watermark = watermark_path or _default_agent_retro_watermark_path()
        watermark.parent.mkdir(parents=True, exist_ok=True)
        watermark.write_text(json.dumps({
            "schema": "agent-retro-watermark/v1", "cohort_watermark": cohort,
            "date": date_str, "sessions": sessions, "coverage": coverage,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        snapshot["output"] = str(target)
        snapshot["watermark_path"] = str(watermark)
    return snapshot


def command_collect(args: argparse.Namespace) -> dict[str, Any]:
    return collect_agent_retro_snapshot(
        days=int(getattr(args, "days", 3) or 3),
        handoff_root=Path(args.handoff_root).expanduser() if getattr(args, "handoff_root", None) else None,
        output_path=Path(args.output).expanduser() if getattr(args, "output", None) else DEFAULT_COLLECT_OUTPUT,
        watermark_path=Path(args.watermark_file).expanduser() if getattr(args, "watermark_file", None) else None,
        persist=True,
        target_date=getattr(args, "date", None),
    )


def _mock_jev(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    candidate = Path(value).expanduser()
    raw = candidate.read_text(encoding="utf-8") if candidate.is_file() else value
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _key_filters(raw: str) -> list[str]:
    return [item for item in (part.strip() for part in str(raw or "").split(",")) if item]


def _lookup_key(payload: Any, selector: str) -> tuple[bool, Any]:
    current = payload
    for token in selector.split("."):
        if isinstance(current, dict) and token in current:
            current = current[token]
            continue
        if isinstance(current, list) and token.isdigit():
            idx = int(token)
            if 0 <= idx < len(current):
                current = current[idx]
                continue
        return False, None
    return True, current


def _preview_source(payload: Any, *, limit: int, selectors: list[str]) -> Any:
    if selectors:
        selected: dict[str, Any] = {}
        for selector in selectors[:32]:
            found, value = _lookup_key(payload, selector)
            if found:
                selected[selector] = value
        return selected
    if isinstance(payload, dict):
        keys = sorted(payload.keys())[: max(1, limit)]
        return {key: payload[key] for key in keys}
    if isinstance(payload, list):
        return payload[: max(1, limit)]
    return payload


def _preview_text(payload: Any) -> tuple[str, bool]:
    rendered = json.dumps(_redact_obj(payload), ensure_ascii=False, default=str)
    if len(rendered.encode("utf-8")) <= _JSON_PREVIEW_BYTES:
        return rendered, False
    truncated = rendered.encode("utf-8")[: _JSON_PREVIEW_BYTES - 3].decode("utf-8", errors="ignore") + "..."
    return truncated, True


def _inspect_json_file(path: Path, selectors: list[str], limit: int) -> tuple[dict[str, Any], str | None]:
    row: dict[str, Any] = {"path": str(path), "kind": "file", "exists": path.exists()}
    if not path.exists():
        return row, f"path not found: {path}"
    if not _external_path_safe(path):
        return row, f"path blocked by dataless guard: {path}"
    try:
        size = int(path.stat().st_size)
    except OSError:
        size = 0
    row["bytes"] = size
    try:
        text = path.read_text(encoding="utf-8")
        payload = json.loads(text)
    except OSError:
        return row, f"unable to read JSON file: {path}"
    except json.JSONDecodeError:
        row["parse_ok"] = False
        return row, f"invalid JSON: {path}"
    row["parse_ok"] = True
    row["json_type"] = type(payload).__name__
    if isinstance(payload, dict):
        row["top_level_keys"] = sorted(payload.keys())[:128]
        row["key_count"] = len(payload)
        row["item_count"] = len(payload)
    elif isinstance(payload, list):
        row["item_count"] = len(payload)
    preview, was_truncated = _preview_text(_preview_source(payload, limit=limit, selectors=selectors))
    row["preview"] = preview
    row["preview_truncated"] = was_truncated
    if selectors:
        matches = {}
        for selector in selectors:
            found, value = _lookup_key(payload, selector)
            if found:
                matches[selector] = value
        row["key_matches"] = _redact_obj(matches)
    return row, None


def command_inspect_json(args: argparse.Namespace) -> dict[str, Any]:
    raw_paths: list[str] = []
    for key in ("paths", "path", "file", "dir"):
        value = getattr(args, key, None)
        if isinstance(value, list):
            raw_paths.extend(str(item) for item in value if str(item).strip())
        elif value:
            raw_paths.append(str(value))
    unique_paths: list[Path] = []
    seen: set[str] = set()
    for raw in raw_paths:
        path = Path(raw).expanduser()
        marker = str(path)
        if marker not in seen:
            unique_paths.append(path)
            seen.add(marker)
    selectors = _key_filters(getattr(args, "keys", ""))
    limit = max(1, min(200, int(getattr(args, "limit", 3) or 3)))
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    if not unique_paths:
        warnings.append("inspect-json needs at least one path via positional paths or --path/--file/--dir")
    for path in unique_paths:
        if path.is_dir():
            if not _external_path_safe(path):
                warnings.append(f"path blocked by dataless guard: {path}")
                rows.append({"path": str(path), "kind": "directory", "exists": True, "json_file_count": 0})
                continue
            files = sorted(
                item for item in path.iterdir()
                if item.is_file() and item.suffix.lower() in {".json", ".jsonl"}
            )
            rows.append({"path": str(path), "kind": "directory", "exists": True, "json_file_count": len(files), "entry_count": len(list(path.iterdir()))})
            if not files:
                warnings.append(f"directory has no JSON files: {path}")
            for file_path in files[:limit]:
                row, warning = _inspect_json_file(file_path, selectors, limit)
                rows.append(row)
                if warning:
                    warnings.append(warning)
            continue
        row, warning = _inspect_json_file(path, selectors, limit)
        rows.append(row)
        if warning:
            warnings.append(warning)
    strict = bool(getattr(args, "strict", False))
    hard_fail = strict and bool(warnings)
    advisories: list[str] = []
    if warnings and not strict:
        advisories.append("soft_advisory_exit_0: warnings were captured; add --strict to fail fast.")
    result = {
        "schema": _JSON_FACTS_SCHEMA,
        "ok": not hard_fail,
        "gate": "hard_fail_exit_1" if strict else "soft_advisory_exit_0",
        "strict": strict,
        "inspected": rows,
        "summary": {
            "input_paths": len(unique_paths),
            "inspected_nodes": len(rows),
            "warnings": len(warnings),
            "parsed_files": sum(1 for row in rows if row.get("kind") == "file" and row.get("parse_ok") is True),
            "invalid_files": sum(1 for row in rows if row.get("kind") == "file" and row.get("parse_ok") is False),
        },
        "warnings": warnings,
        "advisories": advisories,
    }
    if warnings:
        result["_stderr_hint"] = warnings[0]
    if hard_fail:
        result["_exit_code"] = 1
    return result


def _load_jev_client() -> Any | None:
    path = ROOT / "skills" / "team-lead" / "scripts" / "jev_client.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("agent_retro_jev_client", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError, AttributeError):
        return None


def _run_jev(selected: list[dict[str, Any]], *, enabled: bool, mock: dict[str, Any] | None) -> dict[str, Any]:
    fallback = {"choice": "deterministic_fallback", "noul": 0.0, "confidence": 0.0}
    if not enabled:
        return {"used": False, "bounded_seconds": 1.5, "decision": fallback}
    module = _load_jev_client()
    if module is None or not hasattr(module, "jev_decide"):
        return {"used": False, "bounded_seconds": 1.5, "decision": fallback, "fallback": "client_unavailable"}
    questions = {"choice": {"type": "choice", "options": [str(x.get("upstream_skill", "unknown")) for x in selected]},
                 "noul": {"type": "noul", "instructions": "Probability this is novel and actionable, 0 to 1."}}
    try:
        decision = module.jev_decide({"candidates": selected[:3]}, questions, agent_role="agent-retro",
                                     timeout_sec=1.5, mock_response=mock)
    except (OSError, ValueError, TypeError):
        decision = None
    if not isinstance(decision, dict):
        return {"used": False, "bounded_seconds": 1.5, "decision": fallback, "fallback": "timeout_or_invalid"}
    try:
        noul = float(decision.get("noul", decision.get("novelty", 0.0)))
    except (TypeError, ValueError):
        noul = 0.0
    choice = decision.get("choice") if noul > 0.70 else "deterministic_fallback"
    if noul < 0.30:
        choice = "deterministic_fallback"
    return {"used": True, "bounded_seconds": 1.5, "decision": {"choice": choice, "noul": noul}, "raw": decision}


def command_triage(args: argparse.Namespace) -> dict[str, Any]:
    args._include_horizon = True
    scan = _scan(args)
    selected = _selected(scan, 1 if args.pick_one else min(3, args.pick_top), include_pre_fix=bool(getattr(args, "include_pre_fix", False)))
    mock = _mock_jev(args.mock_jev_json)
    jev = _run_jev(selected, enabled=bool(args.use_jev), mock=mock)
    root = Path(args.emit_briefs).expanduser() if args.emit_briefs else None
    emitted = []
    if root:
        for item in selected:
            skill = re.sub(r"[^A-Za-z0-9_-]+", "-", str(item.get("upstream_skill", "unknown"))).strip("-")
            target = root / f"agent-retro-{skill}"
            spec, brief, ledger = _brief_text(skill, item, target)
            emitted.append({"skill": skill, "spec": _safe_write(target / "spec.md", spec), "brief": _safe_write(target / "briefs" / "agent-retro.md", brief), "ledger": _safe_write(target / "ledger.md", ledger), "path": str(target)})
    return {"schema": "agent-retro-triage/v1", "ok": True, "picked": selected, "picked_count": len(selected), "healthy_no_issues": not selected,
            "excluded_by_active_lease": sorted(scan.get("excluded_by_active_lease", [])),
            "soft_session_quality_advisories": scan.get("soft_session_quality_advisories", {
                "tier": "soft_advisory_exit_0", "false_positive_churn_count": 0,
                "fake_or_unprobed_test_count": 0, "total_count": 0, "by_skill": [], "items": [],
            }),
            "worker_role_slot": {"role": "explorer", "tier": "worker", "tokens": 0},
            "jev": {**jev, "mock": bool(mock), "mock_payload": mock},
            "emitted": emitted, "m2_dispatch_plan": {"schema": "agent-retro-m2-dispatch-plan/v1", "m2_coordinator_count": 1,
                "k": len(selected), "skills": [x.get("upstream_skill") for x in selected], "honest_cap": 3}}


def command_record_receipt(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.handoff_root or "~/Development/handoff").expanduser()
    target = root / f"agent-retro-{args.skill}" / "receipts" / "m1-r10.md"
    summary = str(args.summary or "")
    summary_file = getattr(args, "summary_file", None)
    if not summary and summary_file:
        candidate = Path(summary_file).expanduser()
        if candidate.is_file() and _external_path_safe(candidate):
            summary = _safe_text(candidate, 20_000).strip()
    merge_sha = args.merge_sha or getattr(args, "head_sha", None)
    pr_ref = args.pr or getattr(args, "pr_number", None)
    lines = [f"# R10 Receipt — agent-retro-{args.skill}", "", f"- Skill: `{args.skill}`", f"- Goal ID: `{args.goal_id}`", f"- Status: `{args.status}`"]
    if merge_sha:
        lines.append(f"- Merge SHA: `{merge_sha}`")
    if pr_ref:
        lines.append(f"- PR: {pr_ref}")
    if getattr(args, "m1_tl_agent_name", None):
        lines.append(f"- M1 TL Agent: `{args.m1_tl_agent_name}`")
    if getattr(args, "writers_spawned", None) is not None:
        lines.append(f"- Writers Spawned: `{args.writers_spawned}`")
    if getattr(args, "reviewers_spawned", None) is not None:
        lines.append(f"- Reviewers Spawned: `{args.reviewers_spawned}`")
    lines.extend(["", summary or "Recorded by agent-retro."])
    written = _safe_write(target, "\n".join(lines) + "\n")
    return {"schema": "agent-retro-m1-receipt/v1", "ok": True, "path": str(target), "written": written,
            "skill": args.skill, "goal_id": args.goal_id, "status": args.status, "merge_sha": merge_sha, "pr": pr_ref}


def command_emit_relay(args: argparse.Namespace) -> dict[str, Any]:
    if args.from_skill == args.to_skill:
        raise ValueError("Host and Guest skill must be distinct")
    root = Path(args.handoff_root or "~/Development/handoff").expanduser()
    target = root / f"agent-retro-relay-{args.from_skill}-to-{args.to_skill}" / "relay.md"
    text = (f"# Cross-Skill Relay\n\n- From: `{args.from_skill}`\n- To: `{args.to_skill}`\n- Requirement: {args.requirement}\n\n"
            "Wave 2 only; the host must not edit Guest-owned paths.\n")
    written = _safe_write(target, text)
    return {"schema": "agent-retro-relay/v1", "ok": True, "from_skill": args.from_skill, "to_skill": args.to_skill,
            "path": str(target), "written": written}


def command_diagnose(args: argparse.Namespace) -> dict[str, Any]:
    scan = _scan(args)
    matches = [x for x in scan["observations"] if x.get("upstream_skill") == args.skill or x.get("skill") == args.skill]
    include_pre_fix = bool(getattr(args, "include_pre_fix", False))
    actionable = []
    watermarked_resolved = []
    for item in matches:
        pre_fix_only = item.get("fix_bucket") == "pre_fix" and int(item.get("post_fix_count", 0) or 0) == 0
        if pre_fix_only and not include_pre_fix:
            watermarked_resolved.append(item)
            continue
        actionable.append(item)
    quality = _soft_session_quality_advisories([], [], args.skill) if not scan.get("soft_session_quality_advisories") else {
        **scan["soft_session_quality_advisories"],
        "by_skill": [row for row in scan["soft_session_quality_advisories"].get("by_skill", []) if row.get("skill") == args.skill],
        "items": [row for row in scan["soft_session_quality_advisories"].get("items", []) if row.get("upstream_skill") == args.skill or row.get("skill") == args.skill],
    }
    quality["false_positive_churn_count"] = sum(int(row.get("count", 0) or 0) for row in quality["items"] if row.get("kind") == "session_false_positive_churn")
    quality["fake_or_unprobed_test_count"] = sum(int(row.get("count", 0) or 0) for row in quality["items"] if row.get("kind") == "session_fake_or_unprobed_test")
    quality["total_count"] = quality["false_positive_churn_count"] + quality["fake_or_unprobed_test_count"]
    status = "actionable" if actionable else ("watermarked_resolved" if watermarked_resolved else "HEALTHY_NO_ISSUES")
    return {"schema": "agent-retro-diagnose/v1", "ok": True, "skill": args.skill, "observations": actionable,
            "watermarked_resolved": watermarked_resolved, "soft_session_quality_advisories": quality,
            "first_fault": actionable[0] if actionable else None, "status": status,
            "positive_counter_replay": {"required": bool(actionable), "positive": True, "counter": True}}


def command_emit(args: argparse.Namespace) -> dict[str, Any]:
    scan = _scan(args)
    selected = _selected(scan, 1 if args.pick_one else 3, args.skill)
    root = Path(args.emit_briefs or "~/Development/handoff").expanduser()
    emitted = []
    for item in selected:
        skill = str(item.get("upstream_skill", "unknown"))
        target = root / f"agent-retro-{skill}"
        spec, brief, ledger = _brief_text(skill, item, target)
        emitted.append({"skill": skill, "path": str(target), "spec_created": _safe_write(target / "spec.md", spec), "brief_created": _safe_write(target / "briefs" / "agent-retro.md", brief), "ledger_created": _safe_write(target / "ledger.md", ledger)})
    return {"schema": "agent-retro-emit-briefs/v1", "ok": True, "k": len(emitted), "emitted": emitted, "honest_cap": 3,
            "excluded_by_active_lease": sorted(scan.get("excluded_by_active_lease", []))}


def _receipts(root: Path) -> list[dict[str, Any]]:
    rows = []
    if not _external_path_safe(root) or not root.is_dir():
        return rows
    for directory in sorted(root.iterdir())[:128]:
        receipt_dir = directory / "receipts"
        if not receipt_dir.is_dir():
            continue
        for path in sorted(receipt_dir.glob("*.md"))[:16]:
            text = _safe_text(path, 20_000)
            rows.append({"path": _redact(str(path)), "status": next((s for s in ("FIXED_AND_MERGED", "HEALTHY_NO_ISSUES", "CROSS_SKILL_RELAY") if s in text), "UNKNOWN"), "text": _redact(text[:1000])})
    return rows[:100]


def command_rollup(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.handoff_root or "~/Development/handoff").expanduser()
    days = max(1, int(getattr(args, "days", 30) or 30))
    scan = _scan(argparse.Namespace(days=days, role=None, layer=None, fast=True, handoff_root=str(root), handoff_dir=None, _include_horizon=True, min_turns=40, min_duration_min=15))
    receipts = _receipts(root)
    grounding: list[dict[str, Any]] = []
    for receipt in receipts:
        match = re.search(r"Merge SHA:\s*`?([0-9a-f]{7,40})", receipt.get("text", ""), re.I)
        if match:
            sha = match.group(1)
            grounded = _git_exists(f"{sha}^{{commit}}")
            grounding.append({"path": receipt["path"], "merge_sha": sha, "grounded": grounded})
    day = args.date or datetime.now().date().isoformat()
    payload = {"schema": "agent-retro-rollup/v1", "date": day, "source": scan.get("source"), "coverage": scan.get("coverage"), "observations": scan["observations"][:30], "metrics": scan["metrics"], "receipts": receipts[:10], "receipt_grounding": grounding, "observation_pool": scan["observation_pool"][:20], "version_watermark": scan["version_watermark"]}
    markdown = None
    verified = None
    if args.issue_brief:
        renderer = _load_issue_renderer()
        items = [{"what": f"核对技能 {x['upstream_skill']} 的首错证据", "why": f"复现 {x['metric']} 的 {x['count']} 次可观察信号"} for x in _selected(scan, 3)]
        if not items:
            items = [{"what": "保留当前观测池并等待更多场景", "why": "当前没有达到派发阈值的可执行异常"}]
        if renderer:
            markdown = renderer.render_dual_zone_issue(tldr=f"本次轨迹复盘覆盖 {scan['coverage']['sessions']} 个会话，派发上限为 {scan['k_cap']} 个技能。", items=items, cursor=f"agent-retro-{day}", heading=f"[Agent Retro {day}]", ai_payload=payload)
            verified = renderer.verify_dual_zone_issue(markdown)
    return {"schema": "agent-retro-rollup/v1", "ok": True, "date": day, "receipts": len(receipts), "k": scan["k_cap"], "payload": payload, "issue_markdown": markdown, "issue_verified": verified}


def _default_multica_runner(
    command: list[str], *, stdin_text: str | None = None,
    multica_bin: str | None = None, server_url: str | None = None,
    workspace_id: str | None = None,
) -> subprocess.CompletedProcess[str]:
    binary = multica_bin or os.environ.get("MULTICA_BIN") or shutil.which("multica") or "/opt/homebrew/bin/multica"
    cmd = [binary]
    if server_url:
        cmd += ["--server-url", server_url]
    if workspace_id:
        cmd += ["--workspace-id", workspace_id]
    cmd += command
    env = dict(os.environ)
    if server_url:
        env["MULTICA_SERVER_URL"] = server_url
    if workspace_id:
        env["MULTICA_WORKSPACE_ID"] = workspace_id
    return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, env=env, check=False)


def _parse_multica_json(proc: subprocess.CompletedProcess[str], context: str) -> Any:
    if proc.returncode != 0:
        raise RuntimeError(f"multica {context} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout or '').strip()[:300]}")
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"multica {context} returned invalid JSON: {raw[:300]}") from exc


def _telemetry_issue_markdown(markdown: str, *, day: str, sessions: int, coverage: str) -> str:
    marker = f"agent-retro-autopilot-{day}"
    result = markdown.replace(f"<!-- multica-cursor:agent-retro-{day} -->", f"<!-- multica-cursor:{marker} -->")
    telemetry = f"- **Telemetry**: `sessions={sessions}` · `coverage={coverage}`"
    if "</details>" in result and telemetry not in result:
        result = result.replace("</details>", telemetry + "\n</details>", 1)
    return result


def _apply_agent_retro_issue(
    *, title: str, description: str, assignee_id: str, priority: str, status: str,
    server_url: str, workspace_id: str, runner: Callable[..., subprocess.CompletedProcess[str]],
) -> dict[str, Any]:
    listed_proc = runner(["issue", "list", "--assignee-id", assignee_id, "--limit", "50", "--output", "json"],
                         server_url=server_url, workspace_id=workspace_id)
    listed = _parse_multica_json(listed_proc, "issue list")
    issues = listed.get("issues", []) if isinstance(listed, Mapping) else (listed if isinstance(listed, list) else [])
    marker = re.search(r"agent-retro-autopilot-\d{4}-\d{2}-\d{2}", description)
    cursor = marker.group(0) if marker else ""
    existing = next((item for item in issues if isinstance(item, Mapping) and str(item.get("status") or "").lower() not in {"done", "cancelled", "canceled"}
                     and (str(item.get("title") or "") == title or (cursor and cursor in str(item.get("description") or "")))), None)
    if existing is not None and (existing.get("id") or existing.get("identifier")):
        target = str(existing.get("id") or existing.get("identifier"))
        proc = runner(["issue", "update", target, "--title", title, "--description-stdin", "--priority", priority,
                       "--status", status, "--assignee-id", assignee_id, "--no-start", "--output", "json"],
                      stdin_text=description, server_url=server_url, workspace_id=workspace_id)
        return {"action": "updated_existing", "issue": _parse_multica_json(proc, "issue update"), "dedup_key": cursor}
    proc = runner(["issue", "create", "--title", title, "--priority", priority, "--status", status,
                   "--assignee-id", assignee_id, "--description-stdin", "--output", "json"],
                  stdin_text=description, server_url=server_url, workspace_id=workspace_id)
    return {"action": "created", "issue": _parse_multica_json(proc, "issue create"), "dedup_key": cursor}


def _sync_linear_agent_retro(*, title: str, description: str, day: str) -> dict[str, Any]:
    """Use the existing Linear client only when explicitly requested by --sync-linear."""
    path = ROOT / "skills" / "linear-board" / "scripts" / "daily-brief.py"
    spec = importlib.util.spec_from_file_location("agent_retro_linear_bridge", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Linear client bridge unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = module._load_linear_client(dry_run=False)
    if client is None:
        raise RuntimeError("Linear credentials unavailable for --sync-linear")
    team = client.team_metadata("TIA")
    marker = f"<!-- multica-cursor:agent-retro-autopilot-{day} -->"
    issues = client.list_issues("TIA", limit=None)
    existing = next((item for item in issues if marker in str(item.get("description") or "") or item.get("title") == title), None)
    # The Linear bridge has its own user namespace; Multica UUIDs are not valid here.
    linear_owner_id = str(getattr(module, "OWNER_ID", "") or "")
    kwargs = {"title": title, "description": description, "assignee_id": linear_owner_id or DEFAULT_OWNER_ID}
    if existing:
        return client.update_issue(existing["id"], **kwargs)
    states = team.get("states", {}).get("nodes", [])
    todo = next((state for state in states if str(state.get("name", "")).casefold() == "todo"), None)
    kwargs.update({"team_id": team["id"], "state_id": todo["id"] if todo else None, "parent_id": None})
    return client.create_issue(**kwargs)


def command_file_issue(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.handoff_root or "~/Development/handoff").expanduser()
    days = max(1, int(getattr(args, "days", 30) or 30))
    roll = command_rollup(argparse.Namespace(handoff_root=str(root), date=args.date, days=days, issue_brief=True))
    day = str(roll["date"])
    payload = roll.get("payload", {}) if isinstance(roll.get("payload"), Mapping) else {}
    scan = payload.get("coverage", {}) if isinstance(payload.get("coverage"), Mapping) else {}
    sessions = int(scan.get("sessions", 0) or 0)
    coverage = _agent_retro_coverage(payload)
    markdown = _telemetry_issue_markdown(str(roll.get("issue_markdown") or ""), day=day, sessions=sessions, coverage=coverage)
    verification = _load_issue_renderer().verify_dual_zone_issue(markdown) if _load_issue_renderer() else {"ok": False, "violations": ["renderer unavailable"]}
    if not verification.get("ok"):
        raise ValueError(f"Dual-Zone issue verification failed before Multica publish: {verification.get('violations')}")
    dry_run = bool(getattr(args, "dry_run", False) or not getattr(args, "apply", False))
    server_url = getattr(args, "server", "") or DEFAULT_SERVER_URL
    workspace = getattr(args, "workspace", "") or DEFAULT_WORKSPACE_ID
    owner = getattr(args, "owner", "") or DEFAULT_OWNER_ID
    title = f"[Agent Retro {day}]"
    result: dict[str, Any] = {"schema": "agent-retro-file-issue/v1", "ok": True, "dry_run": dry_run,
                              "published": False, "server": server_url, "workspace": workspace,
                              "owner": owner, "agent": getattr(args, "agent", "agent-retro"),
                              "dedup_key": f"agent-retro-autopilot-{day}", "issue_markdown": markdown,
                              "dual_zone_verification": verification, "action": "dry_run"}
    if not dry_run:
        applied = _apply_agent_retro_issue(title=title, description=markdown, assignee_id=owner,
                                           priority="medium", status="backlog", server_url=server_url,
                                           workspace_id=workspace, runner=getattr(args, "runner", _default_multica_runner))
        result.update(applied, published=True, action=applied["action"])
        if getattr(args, "sync_linear", False):
            result["linear"] = _sync_linear_agent_retro(title=title, description=markdown, day=day)
    return result


def _agent_retro_prompt() -> str:
    """Return the structured runbook mirrored by the canonical skill-retro autopilot."""
    return (
        f"# {DEFAULT_AUTOPILOT_TITLE}\n\n"
        "- **Loop ID**: `agent-retro-diagnostic`\n"
        "- **Primary Engine**: `skills/agent-retro/scripts/agent_retro.py`\n"
        "- **Orchestration Topology**: `1 M2 -> 1 Cheap Probe Worker -> K (0..3) Independent Per-Skill M1 TLs -> Rollup to Single M2 -> M3 [Agent Retro YYYY-MM-DD] Multica & Linear Issue`\n"
        "- **Execution Mode**: `run_only`; collect and triage remain deterministic and side-effect-free until explicit apply.\n\n"
        "## Stage 1+2 · Scheduled Tick and Cheap Probe Worker (04:40 CST)\n\n"
        "Run the Layer 0 loop collector followed by the single bounded worker/Jev triage. "
        "The honest cap is K=0..3; K=0 is `HEALTHY_NO_ISSUES` and never forces an M1.\n\n"
        "```bash\n"
        "python3 skills/team-lead/scripts/multica_loop_runner.py run-loop --loop agent-retro-diagnostic --json\n"
        "python3 skills/agent-retro/scripts/agent_retro.py triage --pick-top 3 --use-jev --emit-briefs ~/Development/handoff --json\n"
        "```\n\n"
        "## Stage 3 · K (0..3) Independent Per-Skill M1 TLs\n\n"
        "For each selected skill, dispatch one independent M1 TL as "
        "`agent-retro-<skill>-goal-tl-r1` in `~/Development/worktrees/agent-retro-<skill>`. "
        "If deep reasoning confirms a benign signal, record `HEALTHY_NO_ISSUES` and spawn zero Writers/Reviewers. "
        "If confirmed actionable, run Writer -> Reviewer, positive and counter-case replay, `./scripts/verify`, and merge; "
        "each M1 returns an R10 receipt to the single M2.\n\n"
        "## Final Rollup · Single M2\n\n"
        "After all K M1 results return, collect the three-day cohort, render and verify the Dual-Zone issue, "
        "then explicitly publish Multica and sync the standalone Linear Team TIA M3 issue:\n\n"
        "```bash\n"
        "python3 skills/agent-retro/scripts/agent_retro.py collect --days 3 --json\n"
        "python3 skills/agent-retro/scripts/agent_retro.py rollup --issue-brief --json\n"
        "python3 skills/agent-retro/scripts/agent_retro.py file-issue --apply --sync-linear --json\n"
        "```\n\n"
        "## v2 Parity + Horizon Pass\n\n"
        "Before triage, resolve per-skill `vN@sha` watermarks and rank recurring post-fix anomalies; run H5 cross-skill AST/warehouse drift and I5 wild-glue discovery. "
        "Use `record-m1-receipt` or `emit-relay` for every M1 outcome and ground merge SHAs during rollup. "
        "Run `python3 skills/agent-retro/scripts/agent_retro.py horizon --days 7 --min-turns 40 --json` so successful long runs receive HZN1..HZN5 optimization profiling.\n\n"
        "The issue must retain `<!-- multica-cursor:agent-retro-autopilot-YYYY-MM-DD -->`, "
        "`sessions=<N>`, and `coverage=<healthy|degraded>` in its AI evidence block."
    )


def _apply_agent_retro_autopilot(*, runner: Callable[..., subprocess.CompletedProcess[str]], server_url: str,
                                  workspace: str, receipt: Path | None = None) -> dict[str, Any]:
    prompt = _agent_retro_prompt()
    listed = _parse_multica_json(runner(["autopilot", "list", "--output", "json"], server_url=server_url, workspace_id=workspace), "autopilot list")
    autopilots = listed.get("autopilots", []) if isinstance(listed, Mapping) else (listed if isinstance(listed, list) else [])
    existing = next((ap for ap in autopilots if isinstance(ap, Mapping) and
                     ("Daily Agent Trajectory Retro" in str(ap.get("title") or "") or "agent-retro-diagnostic" in str(ap.get("description") or ""))), None)
    if existing:
        ap_id = str(existing.get("id"))
        ap_action = "updated"
        ap_obj = _parse_multica_json(runner(["autopilot", "update", ap_id, "--title", DEFAULT_AUTOPILOT_TITLE,
                                             "--agent", DEFAULT_AGENT_ID, "--mode", "run_only", "--status", "active",
                                             "--subscriber", DEFAULT_OWNER_ID, "--description", prompt, "--output", "json"],
                                            server_url=server_url, workspace_id=workspace), "autopilot update")
    else:
        ap_action = "created"
        ap_obj = _parse_multica_json(runner(["autopilot", "create", "--title", DEFAULT_AUTOPILOT_TITLE,
                                             "--agent", DEFAULT_AGENT_ID, "--mode", "run_only", "--subscriber", DEFAULT_OWNER_ID,
                                             "--description", prompt, "--output", "json"], server_url=server_url, workspace_id=workspace), "autopilot create")
        ap_id = str(ap_obj.get("id") or (ap_obj.get("autopilot") or {}).get("id") or "")
        if not ap_id:
            raise RuntimeError(f"Could not extract agent-retro autopilot id: {ap_obj}")
    trig_data = _parse_multica_json(runner(["autopilot", "trigger-list", ap_id, "--output", "json"], server_url=server_url, workspace_id=workspace), "autopilot trigger-list")
    triggers = trig_data.get("triggers", []) if isinstance(trig_data, Mapping) else (trig_data if isinstance(trig_data, list) else [])
    sched = next((t for t in triggers if isinstance(t, Mapping) and str(t.get("kind") or "schedule") == "schedule"), None)
    if sched:
        trig_id = str(sched.get("id"))
        trigger_action = "unchanged" if (str(sched.get("cron") or sched.get("cron_expression") or "") == DEFAULT_CRON and
                                          str(sched.get("timezone") or "") == DEFAULT_TIMEZONE and
                                          str(sched.get("label") or DEFAULT_TRIGGER_LABEL) == DEFAULT_TRIGGER_LABEL) else "updated"
        if trigger_action == "updated":
            trigger = _parse_multica_json(runner(["autopilot", "trigger-update", ap_id, trig_id, "--cron", DEFAULT_CRON,
                                                   "--timezone", DEFAULT_TIMEZONE, "--label", DEFAULT_TRIGGER_LABEL, "--output", "json"],
                                                  server_url=server_url, workspace_id=workspace), "autopilot trigger-update")
        else:
            trigger = sched
    else:
        trigger_action = "created"
        trigger = _parse_multica_json(runner(["autopilot", "trigger-add", ap_id, "--kind", "schedule", "--cron", DEFAULT_CRON,
                                               "--timezone", DEFAULT_TIMEZONE, "--label", DEFAULT_TRIGGER_LABEL, "--output", "json"],
                                              server_url=server_url, workspace_id=workspace), "autopilot trigger-add")
    result = {"ok": True, "autopilot_action": ap_action, "autopilot_id": ap_id, "autopilot": ap_obj,
              "trigger_action": trigger_action, "trigger": trigger, "prompt": prompt}
    if receipt:
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["receipt"] = str(receipt)
    return result


def command_autopilot(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.handoff_root or "~/Development/handoff").expanduser()
    config = {"name": DEFAULT_AUTOPILOT_TITLE, "schedule": {"cron": DEFAULT_CRON, "timezone": DEFAULT_TIMEZONE, "mode": "run_only"},
              "command": "python3 skills/agent-retro/scripts/agent_retro.py collect --days 3 --json", "skill": "agent-retro",
              "prompt": _agent_retro_prompt()}
    path = root / "agent-retro-autopilot.json"
    dry_run = bool(getattr(args, "dry_run", False) or not getattr(args, "apply", False))
    result = {"schema": "agent-retro-autopilot/v1", "ok": True, "dry_run": dry_run, "config": config,
              "path": str(path), "written": False, "skill_retro_schedule_untouched": True}
    if not dry_run:
        result.update(_apply_agent_retro_autopilot(runner=getattr(args, "runner", _default_multica_runner),
                                                   server_url=getattr(args, "server", "") or DEFAULT_SERVER_URL,
                                                   workspace=getattr(args, "workspace", "") or DEFAULT_WORKSPACE_ID,
                                                   receipt=Path(args.receipt).expanduser() if getattr(args, "receipt", None) else None))
        result["written"] = _safe_write(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n")
    return result
