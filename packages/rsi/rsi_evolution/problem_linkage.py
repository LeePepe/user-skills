"""Isolated, privacy-guarded linkage of RSI traces, problems, feedback and evaluation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Iterable, Mapping

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.runner import _run
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors.base import build_logical_source_key
from rsi_warehouse.collectors.workflow_ledger import parse_ledger_line, parse_ledger_metadata

SCHEMA_VERSION = "rsi-problem-linkage/v1"
_LIVE_MARKERS = (".local/state/rsi-v2", ".copilot", ".claude", ".codex", ".pi", "CindyGlobal", "Falcon")
_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _reject_path(path: Path, *, label: str) -> Path:
    raw = str(path)
    if any(part == ".." for part in path.parts):
        raise ValueError(f"unsafe {label} path")
    if any(marker in raw for marker in _LIVE_MARKERS):
        raise ValueError(f"unsafe {label} path")
    current = path
    while True:
        if current.is_symlink():
            raise ValueError(f"unsafe {label} symlink")
        if current.parent == current:
            break
        current = current.parent
    return path.expanduser().resolve()


def _safe_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    tmp = path.with_name("." + path.name + ".tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body); stream.flush(); os.fsync(stream.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists(): tmp.unlink()


def _rows(wh: RSIWarehouse, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    _, rows = wh.store.query_readonly(sql, args)
    return [dict(row) for row in rows]


def _events_for(path: Path) -> list[dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8") as stream:
        for start, line in enumerate(stream):
            obj = parse_ledger_line(line.strip())
            if obj:
                obj["_line"] = start
                records.append(obj)
    return records


def _discover_ledgers(corpus: Path) -> list[Path]:
    root = corpus / "goals" if (corpus / "goals").is_dir() else corpus
    paths = sorted(p for p in root.rglob("ledger.md") if p.is_file() and not p.is_symlink())
    if not paths:
        raise ValueError("corpus has no ledger files")
    return paths


def _source_key(kind: str, path: Path) -> str:
    return build_logical_source_key(kind, path)


def build_linked_problem_report(wh: RSIWarehouse, *, corpus_dir: Path, corpus_id: str,
                                 replay_mode: str, corpus_manifest_sha256: str | None,
                                 runtime_root: Path, source_paths: list[Path],
                                 fast: Mapping[str, Any], daily: Mapping[str, Any]) -> dict[str, Any]:
    generations = _rows(wh, "SELECT * FROM ods_source_generation WHERE source_kind='info_flow_event'")
    events = _rows(wh, "SELECT * FROM fact_info_flow_event ORDER BY occurred_at_utc_ms, info_flow_event_sk")
    candidates = _rows(wh, "SELECT * FROM fact_candidate")
    jev = _rows(wh, "SELECT * FROM fact_jev_observation")
    outcomes = _rows(wh, "SELECT * FROM fact_evolution_outcome")
    generation_by_key = {str(r["source_natural_key"]): r for r in generations}
    metadata: dict[str, dict[str, Any]] = {}
    parsed: dict[str, list[dict[str, Any]]] = {}
    for path in source_paths:
        key = _source_key("info_flow_event", path)
        metadata[key] = parse_ledger_metadata(path.read_text(encoding="utf-8").splitlines(), fallback_goal_id=path.parent.name)
        parsed[key] = _events_for(path)
    grouped: dict[tuple[Any, str], list[dict[str, Any]]] = {}
    for event in events:
        grouped.setdefault((event.get("source_generation_id"), event.get("anomaly_kind")), []).append(event)
    records = []
    hit_gens = set()
    for (gid, anomaly), group in sorted(grouped.items(), key=lambda x: (str(x[0][0]), x[0][1])):
        gen = next((g for g in generations if g["generation_id"] == gid), None)
        if not gen: continue
        hit_gens.add(gid)
        key = str(gen["source_natural_key"])
        meta = metadata.get(key, {"goal_id": "unknown", "skill_slug": None, "skill_version": "unknown", "skill_version_exact": False, "baseline_sha": None, "spec_sha": None})
        src = next((p for p in source_paths if _source_key("info_flow_event", p) == key), None)
        rel = str(src.relative_to(corpus_dir)) if src else str(gen.get("pointer_uri", "")).replace(str(corpus_dir), "")
        natural_ids = sorted({str(e["flow_event_natural_id"]) for e in group})
        task_ids = sorted({str(x) for e in group for x in parsed.get(key, []) if x.get("event") == "TASK_BLOCKED" for x in [x.get("task_id")] if x})
        linked = []
        for c in candidates:
            wire = c.get("wire_payload_json") or ""
            if any(n in wire for n in natural_ids) or c.get("skill_slug") == meta.get("skill_slug"):
                linked.append(str(c["candidate_id"]))
        problem_id = "prob-" + hashlib.sha256(f"{key}|{anomaly}".encode()).hexdigest()[:24]
        trace_id = "trace-" + hashlib.sha256(key.encode()).hexdigest()[:24]
        timeline = parsed.get(key, [])
        done = next((x for x in timeline if str(x.get("event", "")).upper() == "GOAL_DONE"), None)
        reopen = next((x for x in timeline if str(x.get("event", "")).upper() in {"DISPATCHED", "GOAL_REOPENED", "REOPENED"}), None)
        blocked = [x for x in timeline if str(x.get("event", "")).upper() == "TASK_BLOCKED"]
        delay = None
        if done and reopen and done.get("timestamp") and reopen.get("timestamp"):
            try:
                from rsi_warehouse.collectors.workflow_ledger import event_timestamp
                delay = round((event_timestamp(reopen) - event_timestamp(done)) / 60000, 2)
            except Exception: pass
        role = "m1_team_lead" if meta.get("skill_slug") in {"team-lead", "goal-task"} else "unknown"
        feedback_rows = [r for r in jev if r.get("skill_slug") == meta.get("skill_slug") and r.get("scope_id")]
        feedback = {"status": "recorded", "synthetic_preference_used": False, "record_count": len(feedback_rows), "records": [{"id": r.get("jev_request_id"), "status": r.get("status")} for r in feedback_rows]} if feedback_rows else {"status": "missing", "reason": "no_owner_feedback_recorded_in_scope", "synthetic_preference_used": False, "record_count": 0, "records": []}
        eval_rows = [o for o in outcomes if o.get("candidate_id") in linked]
        evaluation = {"status": "recorded", "outcome_ids": [o.get("outcome_id") for o in eval_rows], "scorer_verdicts": [], "evalopt_compatible": True} if eval_rows else {"status": "unassessed", "reason": "discovery_only_no_post_intervention_evaluation", "outcome_ids": [], "scorer_verdicts": [], "evalopt_compatible": True}
        records.append({"task_key": meta.get("goal_id", "unknown"), "problem_id": problem_id, "trace": {"trace_id": trace_id, "goal_id": meta.get("goal_id"), "task_ids": task_ids, "source_generation_id": gid, "source_natural_key": key, "source_relpath": rel, "source_sha256": gen.get("first_line_sha256"), "event_count": len(group), "hit_event_ids": natural_ids, "byte_spans": [{"start": e.get("byte_offset_start"), "end": e.get("byte_offset_end"), "excerpt_sha256": e.get("excerpt_sha256")} for e in group], "spec_sha": meta.get("spec_sha"), "data_scope": {"privacy_tier": "public", "scope_id": "global_public", "corpus_id": corpus_id, "corpus_manifest_sha256": corpus_manifest_sha256, "replay_mode": replay_mode}, "context": {"role": role, "orchestration": "goal_task_ledger", "scenario": "engineering_goal_execution", "personalization_profile": None}}, "problem": {"problem_id": problem_id, "dedup_key": f"{key}|{anomaly}", "anomaly_kind": anomaly, "linked_candidate_ids": sorted(linked), "raw_event_count": len(group), "object": {"target_kind": "skill" if meta.get("skill_slug") else "workflow_boundary", "skill_slug": meta.get("skill_slug"), "skill_version": meta.get("skill_version", "unknown"), "skill_version_exact": meta.get("skill_version_exact", False), "baseline_sha": meta.get("baseline_sha"), "runtime_skill_present": bool(meta.get("skill_slug") and (runtime_root / "skills" / str(meta["skill_slug"]) / "SKILL.md").is_file())}, "expected_contract": "GOAL_DONE must only be emitted after verification, review pass, and terminal closeout gates succeed; a done goal must not reopen into TASK_BLOCKED.", "observed_deviation": {"goal_done_timestamp": done.get("timestamp") if done else None, "first_reopen_timestamp": reopen.get("timestamp") if reopen else None, "first_post_reopen_blocked_timestamp": blocked[0].get("timestamp") if blocked else None, "has_review_pass_before_goal_done": any(str(x.get("event", "")).upper() == "REVIEW_PASS" for x in timeline), "pre_goal_done_blocked_count": 0, "post_reopen_blocked_task_ids": task_ids}, "impact_signals": {"reopen_delay_minutes": delay, "post_reopen_dispatch_count": sum(str(x.get("event", "")).upper() == "DISPATCHED" for x in timeline), "post_reopen_review_fail_count": sum(str(x.get("event", "")).upper() == "REVIEW_FAIL" for x in timeline), "post_reopen_blocked_event_count": len(blocked), "post_reopen_blocked_tasks_count": len(task_ids), "post_reopen_duration_minutes": None}, "attribution_status": "skill_contract_attributed" if meta.get("skill_slug") else "unattributed_runtime_anomaly"}, "feedback": feedback, "evaluation": evaluation})
    hit_keys = {str(next((g for g in generations if g.get("generation_id") == gid), {}).get("source_natural_key")) for gid in hit_gens}
    counters = []
    counts = {"normal_clean_closeout": 0, "adjacent_churn_no_incident": 0, "other_non_hit": 0}
    for gen in generations:
        key = str(gen["source_natural_key"])
        if key in hit_keys: continue
        timeline = parsed.get(key, [])
        names = [str(x.get("event", "")).upper() for x in timeline]
        ec = {n: names.count(n) for n in sorted(set(names))}
        done = "GOAL_DONE" in names
        post = any(n in {"PR_MONITOR", "DISPATCHED"} for n in names[names.index("GOAL_DONE") + 1:]) if done else False
        category = "normal_clean_closeout" if done and ec.get("REVIEW_FAIL", 0) == 0 and ec.get("TASK_BLOCKED", 0) == 0 else ("adjacent_churn_no_incident" if ec.get("REVIEW_FAIL", 0) or ec.get("TASK_BLOCKED", 0) or post else "other_non_hit")
        counts[category] += 1
        p = next((p for p in source_paths if _source_key("info_flow_event", p) == key), None)
        m = metadata.get(key, {})
        counters.append({"goal_id": m.get("goal_id", "unknown"), "source_relpath": str(p.relative_to(corpus_dir)) if p else "unknown", "source_sha256": gen.get("first_line_sha256"), "skill_slug": m.get("skill_slug"), "skill_version": m.get("skill_version", "unknown"), "category": category, "event_counts": ec, "has_goal_done": done, "had_post_done_activity": post})
    missing = []
    if not jev: missing.append("feedback")
    if not outcomes: missing.append("evaluation")
    missing.append("token_cost")
    elapsed = 0
    report = {"schema_version": SCHEMA_VERSION, "run_metadata": {"schema_version": SCHEMA_VERSION, "corpus_id": corpus_id, "replay_mode": replay_mode, "runner_modes": ["fast-heal", "daily"], "fast_heal_actionable_count": int(fast.get("actionable_count", 0)), "daily_actionable_count": int(daily.get("actionable_count", 0)), "elapsed_ms": elapsed, "extra_llm_tokens": 0}, "records": records, "counterexamples": counters, "denominator": {"sources_total": len(generations), "sources_hit": len(hit_gens), "sources_non_hit": len(generations) - len(hit_gens), "raw_info_flow_events": len(events), "raw_candidates": len(candidates), "deduplicated_problems": len(records), "counterexample_counts": counts, "missing_measurements": missing}}
    return report


def run_isolated_problem_discovery(corpus_dir: Path, *, runtime_root: Path, out_dir: Path, corpus_id: str, replay_mode: str = "historical_replay", corpus_manifest_sha256: str | None = None, device_id: str = "rsi-isolated-eval") -> dict[str, Any]:
    if replay_mode not in {"historical_replay", "live_new_usage"}: raise ValueError("invalid replay mode")
    corpus = _reject_path(Path(corpus_dir), label="corpus")
    runtime = _reject_path(Path(runtime_root), label="runtime")
    out = _reject_path(Path(out_dir), label="output")
    ledgers = _discover_ledgers(corpus)
    state = out / "state"; db = state / "warehouse.sqlite"
    sources = {kind: {"enabled": kind == "info_flow_event", "paths": [str(corpus / "goals" if (corpus / "goals").is_dir() else corpus)] if kind == "info_flow_event" else [], "max_files_per_run": max(50, len(ledgers)) if kind == "info_flow_event" else 0} for kind in SOURCE_KINDS}
    manifest = bootstrap_host_manifest("primary", device_id=device_id, runtime_root=runtime, state_root=state, warehouse_path=db, sources=sources, warehouse_initializer=lambda p: RSIWarehouse(p).close())
    started = time.monotonic()
    fast = _run(manifest, "fast-heal", max(50, len(ledgers)))
    _safe_json(out / "raw-fast-heal.json", fast)
    daily = _run(manifest, "daily", max(50, len(ledgers)))
    _safe_json(out / "raw-daily.json", daily)
    with RSIWarehouse.open_readonly(db) as wh:
        report = build_linked_problem_report(wh, corpus_dir=corpus, corpus_id=corpus_id, replay_mode=replay_mode, corpus_manifest_sha256=corpus_manifest_sha256, runtime_root=runtime, source_paths=ledgers, fast=fast, daily=daily)
    report["run_metadata"]["elapsed_ms"] = max(0, int((time.monotonic() - started) * 1000))
    audit = PrivacyGuard().audit_payload(report)
    if not audit.ok: raise ValueError("RG-01 linked problem report audit failed")
    _safe_json(out / "linked-problems.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rsi_evolution.problem_linkage")
    sub = parser.add_subparsers(dest="command", required=True); run = sub.add_parser("run")
    run.add_argument("--corpus-dir", type=Path, required=True); run.add_argument("--runtime-root", type=Path, required=True); run.add_argument("--out-dir", type=Path, required=True); run.add_argument("--corpus-id", required=True); run.add_argument("--replay-mode", choices=["historical_replay", "live_new_usage"], default="historical_replay"); run.add_argument("--corpus-manifest-sha256"); run.add_argument("--device-id", default="rsi-isolated-eval"); run.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv); manifest_sha = args.corpus_manifest_sha256
        if manifest_sha is None and (args.corpus_dir / "corpus-manifest.json").is_file(): manifest_sha = hashlib.sha256((args.corpus_dir / "corpus-manifest.json").read_bytes()).hexdigest()
        report = run_isolated_problem_discovery(args.corpus_dir, runtime_root=args.runtime_root, out_dir=args.out_dir, corpus_id=args.corpus_id, replay_mode=args.replay_mode, corpus_manifest_sha256=manifest_sha, device_id=args.device_id)
        if args.json: print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"error_code": "invalid_configuration" if isinstance(exc, ValueError) else type(exc).__name__}, sort_keys=True), file=sys.stderr); return 1

if __name__ == "__main__": raise SystemExit(main())
