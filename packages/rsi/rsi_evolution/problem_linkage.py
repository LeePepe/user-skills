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
from typing import Any, Mapping

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.runner import _run
from rsi_evolution.discovery.fast_sql import _handoff_dedup_key
from rsi_warehouse.collectors.workflow_ledger import event_timestamp
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors.base import build_logical_source_key
from rsi_warehouse.collectors.workflow_ledger import (
    parse_ledger_line,
    parse_ledger_metadata,
)

SCHEMA_VERSION = "rsi-problem-linkage/v1"
_LIVE_MARKERS = (".copilot", ".claude", ".codex", ".pi", "CindyGlobal", "Falcon")
_EXPECTED_CONTRACTS = {
    "goal_reopen_after_done": "GOAL_DONE must not reopen into TASK_BLOCKED.",
    "review_fail_storm": "Review failures must be bounded and resolved.",
    "authorization_overrun": "Review conclusions must respect authorization limits.",
    "simple_request_missing_intent": "Simple requests must preserve required intent.",
    "ci_startup_failure": "CI startup must produce executable jobs.",
    "full_review_fallback": "Review fallback must remain exceptional and bounded.",
}

_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _reject_path(path: Path, *, label: str) -> Path:
    candidate = Path(path).expanduser()
    if ".." in candidate.parts:
        raise ValueError(f"unsafe {label} path")

    def live(parts: tuple[str, ...]) -> bool:
        return any(marker in parts for marker in _LIVE_MARKERS) or any(
            parts[i : i + 3] == (".local", "state", "rsi-v2")
            for i in range(len(parts) - 2)
        )

    if live(candidate.parts):
        raise ValueError(f"unsafe {label} path")
    resolved = candidate.resolve()
    if live(resolved.parts):
        raise ValueError(f"unsafe {label} path")
    if candidate.is_symlink():
        raise ValueError(f"unsafe {label} symlink")
    current = Path(candidate.root) if candidate.is_absolute() else Path.cwd()
    for component in (
        candidate.parts[1:] if candidate.is_absolute() else candidate.parts
    ):
        current /= component
        if current.is_symlink() and str(current) not in {"/var", "/tmp", "/etc"}:
            raise ValueError(f"unsafe {label} symlink")
    return resolved


def _safe_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()
    tmp = path.with_name("." + path.name + ".tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink()


def _rows(
    wh: RSIWarehouse, sql: str, args: tuple[Any, ...] = ()
) -> list[dict[str, Any]]:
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
    goals_dir = corpus / "goals"
    if goals_dir.is_symlink():
        raise ValueError("unsafe corpus symlink")
    root = goals_dir if goals_dir.is_dir() else corpus
    paths = []
    for path in sorted(root.rglob("ledger.md")):
        relative = path.relative_to(corpus)
        current = corpus
        for component in relative.parts:
            current /= component
            if current.is_symlink():
                raise ValueError("unsafe corpus symlink")
        if path.is_file():
            paths.append(path)
    if not paths:
        raise ValueError("corpus has no ledger files")
    return paths


def _source_key(kind: str, path: Path) -> str:
    return build_logical_source_key(kind, path)


def build_linked_problem_report(
    wh: RSIWarehouse,
    *,
    corpus_dir: Path,
    corpus_id: str,
    replay_mode: str,
    corpus_manifest_sha256: str | None,
    runtime_root: Path,
    source_paths: list[Path],
    fast: Mapping[str, Any],
    daily: Mapping[str, Any],
) -> dict[str, Any]:
    generations = _rows(
        wh, "SELECT * FROM ods_source_generation WHERE source_kind='info_flow_event'"
    )
    events = _rows(
        wh,
        "SELECT * FROM fact_info_flow_event ORDER BY occurred_at_utc_ms, info_flow_event_sk",
    )
    candidates = _rows(wh, "SELECT * FROM fact_candidate")
    jev = _rows(wh, "SELECT * FROM fact_jev_observation")
    outcomes = _rows(wh, "SELECT * FROM fact_evolution_outcome")
    metadata = {}
    parsed = {}
    for src in source_paths:
        key = _source_key("info_flow_event", src)
        metadata[key] = parse_ledger_metadata(
            src.read_text(encoding="utf-8").splitlines(),
            fallback_goal_id=src.parent.name,
        )
        parsed[key] = _events_for(src)
    gen_by_id = {int(g["generation_id"]): g for g in generations}
    grouped = {}
    for event in events:
        generation_id = int(event["source_generation_id"])
        generation = gen_by_id.get(generation_id)
        if generation is None:
            continue
        grouped.setdefault(
            (
                str(generation["source_natural_key"]),
                event.get("anomaly_kind"),
                event.get("privacy_tier"),
                event.get("scope_id"),
            ),
            [],
        ).append(event)
    records = []
    for (key, anomaly, tier, scope_id), group in sorted(
        grouped.items(),
        key=lambda item: (
            item[0][0],
            item[0][1],
            str(item[0][2]),
            str(item[0][3]),
        ),
    ):
        generation_ids = {
            int(row["source_generation_id"])
            for row in group
            if row.get("source_generation_id") is not None
        }
        if not generation_ids:
            continue
        gid = max(generation_ids)
        gen = gen_by_id[gid]
        meta = metadata.get(
            key,
            {
                "goal_id": "unknown",
                "skill_slug": None,
                "skill_version": "unknown",
                "skill_version_exact": False,
            },
        )
        src = next(
            (
                path
                for path in source_paths
                if _source_key("info_flow_event", path) == key
            ),
            None,
        )
        timeline = sorted(
            parsed.get(key, []),
            key=lambda row: (event_timestamp(row), int(row.get("_line", 0))),
        )
        names = [str(row.get("event", "")).strip("`'\"").upper() for row in timeline]
        done_idx = next(
            (i for i, name in enumerate(names) if name == "GOAL_DONE"), None
        )
        pre_done = timeline[:done_idx] if done_idx is not None else timeline
        post_done = timeline[done_idx + 1 :] if done_idx is not None else []
        reopen_idx = next(
            (
                i
                for i, row in enumerate(post_done)
                if str(row.get("event", "")).upper()
                in {"DISPATCHED", "GOAL_REOPENED", "REOPENED"}
            ),
            None,
        )
        reopen = post_done[reopen_idx] if reopen_idx is not None else None
        post_reopen = post_done[reopen_idx:] if reopen_idx is not None else []
        blocked = [
            row
            for row in post_reopen
            if str(row.get("event", "")).upper() == "TASK_BLOCKED"
        ]
        pre_blocked = [
            row
            for row in pre_done
            if str(row.get("event", "")).upper() == "TASK_BLOCKED"
        ]
        scope = group[0]
        tier, scope_id = scope.get("privacy_tier"), scope.get("scope_id")
        natural_ids = sorted({str(row["flow_event_natural_id"]) for row in group})
        exact_keys = {
            _handoff_dedup_key(
                "workflow",
                anomaly,
                row["flow_event_natural_id"],
                row.get("device_id"),
                row.get("channel_name"),
                row.get("privacy_tier"),
                row.get("scope_id"),
            )
            for row in group
        }
        linked = []
        for candidate in candidates:
            try:
                wire = json.loads(candidate.get("wire_payload_json") or "{}")
            except (TypeError, ValueError):
                wire = {}
            if (
                wire.get("handoffDedupKey") in exact_keys
                or wire.get("flow_event_natural_id") in natural_ids
            ):
                linked.append(str(candidate["candidate_id"]))
        task_ids = sorted(
            {str(row.get("task_id")) for row in blocked if row.get("task_id")}
        )
        fact_task_ids = set()
        if src:
            raw_bytes = src.read_bytes()
            for row in group:
                start = row.get("byte_offset_start")
                end = row.get("byte_offset_end")
                if isinstance(start, int) and isinstance(end, int):
                    excerpt = raw_bytes[start:end].decode("utf-8", errors="ignore")
                    parsed_excerpt = parse_ledger_line(excerpt)
                    if parsed_excerpt and parsed_excerpt.get("task_id"):
                        fact_task_ids.add(str(parsed_excerpt["task_id"]))
        trace_task_ids = sorted(fact_task_ids) or task_ids

        def minutes(a, b):
            if a is None or b is None:
                return None
            ta, tb = event_timestamp(a), event_timestamp(b)
            return round((tb - ta) / 60000.0, 2) if ta > 0 and tb > 0 else None

        feedback_rows = [
            row
            for row in jev
            if row.get("skill_slug") == meta.get("skill_slug")
            and row.get("privacy_tier") == tier
            and row.get("scope_id") == scope_id
        ]
        feedback = (
            {
                "status": "recorded",
                "synthetic_preference_used": False,
                "record_count": len(feedback_rows),
                "records": [
                    {
                        "id": row.get("jev_request_id"),
                        "status": row.get("owner_review_status"),
                    }
                    for row in feedback_rows
                ],
            }
            if feedback_rows
            else {
                "status": "missing",
                "reason": "no_owner_feedback_recorded_in_scope",
                "synthetic_preference_used": False,
                "record_count": 0,
                "records": [],
            }
        )
        scorer_verdicts = []
        for candidate in candidates:
            if str(candidate.get("candidate_id")) not in linked:
                continue
            try:
                result = json.loads(candidate.get("wire_payload_json") or "{}").get(
                    "scorerResult"
                )
            except (TypeError, ValueError):
                result = None
            if isinstance(result, Mapping) and result.get("verdict") is not None:
                scorer_verdicts.append(result["verdict"])
        eval_rows = [row for row in outcomes if str(row.get("candidate_id")) in linked]
        evaluation = {
            "status": "recorded" if eval_rows else "unassessed",
            "outcome_ids": [row.get("outcome_id") for row in eval_rows],
            "scorer_verdicts": scorer_verdicts,
            "evalopt_compatible": True,
        }
        if evaluation["status"] == "unassessed":
            evaluation["reason"] = "discovery_only_no_post_intervention_evaluation"
        problem_id = (
            "prob-" + hashlib.sha256(f"{key}|{anomaly}".encode()).hexdigest()[:24]
        )
        trace_id = "trace-" + hashlib.sha256(key.encode()).hexdigest()[:24]
        source_sha = hashlib.sha256(src.read_bytes()).hexdigest() if src else None
        records.append(
            {
                "task_key": meta.get("goal_id", "unknown"),
                "problem_id": problem_id,
                "trace": {
                    "trace_id": trace_id,
                    "goal_id": meta.get("goal_id"),
                    "task_ids": trace_task_ids,
                    "source_generation_id": gid,
                    "source_natural_key": key,
                    "source_relpath": str(src.relative_to(corpus_dir))
                    if src
                    else "unknown",
                    "source_sha256": source_sha,
                    "event_count": len(group),
                    "hit_event_ids": natural_ids,
                    "byte_spans": [
                        {
                            "start": row.get("byte_offset_start"),
                            "end": row.get("byte_offset_end"),
                            "excerpt_sha256": row.get("excerpt_sha256"),
                        }
                        for row in group
                    ],
                    "spec_sha": meta.get("spec_sha"),
                    "data_scope": {
                        "privacy_tier": tier,
                        "scope_id": scope_id,
                        "corpus_id": corpus_id,
                        "corpus_manifest_sha256": corpus_manifest_sha256,
                        "replay_mode": replay_mode,
                    },
                    "context": {
                        "role": "m1_team_lead"
                        if meta.get("skill_slug") in {"team-lead", "goal-task"}
                        else "unknown",
                        "orchestration": "goal_task_ledger",
                        "scenario": "engineering_goal_execution",
                        "personalization_profile": None,
                    },
                },
                "problem": {
                    "problem_id": problem_id,
                    "dedup_key": f"{key}|{anomaly}",
                    "anomaly_kind": anomaly,
                    "linked_candidate_ids": sorted(linked),
                    "raw_event_count": len(group),
                    "object": {
                        "target_kind": "skill"
                        if meta.get("skill_slug")
                        else "workflow_boundary",
                        "skill_slug": meta.get("skill_slug"),
                        "skill_version": meta.get("skill_version", "unknown"),
                        "skill_version_exact": meta.get("skill_version_exact", False),
                        "baseline_sha": meta.get("baseline_sha"),
                        "runtime_skill_present": bool(
                            meta.get("skill_slug")
                            and (
                                runtime_root
                                / "skills"
                                / str(meta["skill_slug"])
                                / "SKILL.md"
                            ).is_file()
                        ),
                    },
                    "expected_contract": _EXPECTED_CONTRACTS.get(
                        anomaly,
                        "Workflow contract must hold through terminal closeout.",
                    ),
                    "observed_deviation": {
                        "goal_done_timestamp": timeline[done_idx].get("timestamp")
                        if done_idx is not None
                        else None,
                        "first_reopen_timestamp": reopen.get("timestamp")
                        if reopen
                        else None,
                        "first_post_reopen_blocked_timestamp": blocked[0].get(
                            "timestamp"
                        )
                        if blocked
                        else None,
                        "has_review_pass_before_goal_done": any(
                            str(row.get("event", "")).upper() == "REVIEW_PASS"
                            for row in pre_done
                        ),
                        "pre_goal_done_blocked_count": len(pre_blocked),
                        "post_reopen_blocked_task_ids": task_ids,
                    },
                    "impact_signals": {
                        "reopen_delay_minutes": minutes(
                            timeline[done_idx] if done_idx is not None else None, reopen
                        ),
                        "post_reopen_dispatch_count": sum(
                            str(row.get("event", "")).upper() == "DISPATCHED"
                            for row in post_reopen
                        ),
                        "post_reopen_review_fail_count": sum(
                            str(row.get("event", "")).upper()
                            in {"REVIEW_FAIL", "REVIEW_FAILED"}
                            for row in post_reopen
                        ),
                        "post_reopen_blocked_event_count": len(blocked),
                        "post_reopen_blocked_tasks_count": len(task_ids),
                        "post_reopen_duration_minutes": minutes(reopen, post_reopen[-1])
                        if post_reopen
                        else None,
                    },
                    "attribution_status": "skill_contract_attributed"
                    if meta.get("skill_slug")
                    else "unattributed_runtime_anomaly",
                },
                "feedback": feedback,
                "evaluation": evaluation,
            }
        )
    latest_gen_by_key = {}
    for gen in generations:
        key = str(gen["source_natural_key"])
        previous = latest_gen_by_key.get(key)
        if previous is None or int(gen["generation_id"]) > int(
            previous["generation_id"]
        ):
            latest_gen_by_key[key] = gen
    hit_keys = {key for key, _, _, _ in grouped}
    counters, counts = (
        [],
        {
            "normal_clean_closeout": 0,
            "adjacent_churn_no_incident": 0,
            "other_non_hit": 0,
        },
    )
    for gen in latest_gen_by_key.values():
        key = str(gen["source_natural_key"])
        if key in hit_keys:
            continue
        timeline = sorted(
            parsed.get(key, []),
            key=lambda row: (event_timestamp(row), int(row.get("_line", 0))),
        )
        names = [str(row.get("event", "")).strip("`'\"").upper() for row in timeline]
        done = "GOAL_DONE" in names
        done_index = names.index("GOAL_DONE") if done else -1
        post = (
            any(
                name in {"PR_MONITOR", "DISPATCHED", "GOAL_REOPENED", "REOPENED"}
                for name in names[done_index + 1 :]
            )
            if done
            else False
        )
        fail_count = sum(name in {"REVIEW_FAIL", "REVIEW_FAILED"} for name in names)
        blocked_count = names.count("TASK_BLOCKED")
        if done and not post and fail_count == 0 and blocked_count == 0:
            category = "normal_clean_closeout"
        elif fail_count > 0 or blocked_count > 0 or post:
            category = "adjacent_churn_no_incident"
        else:
            category = "other_non_hit"
        counts[category] += 1
        src = next(
            (
                path
                for path in source_paths
                if _source_key("info_flow_event", path) == key
            ),
            None,
        )
        meta = metadata.get(key, {})
        counters.append(
            {
                "goal_id": meta.get("goal_id", "unknown"),
                "source_relpath": str(src.relative_to(corpus_dir))
                if src
                else "unknown",
                "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest()
                if src
                else None,
                "skill_slug": meta.get("skill_slug"),
                "skill_version": meta.get("skill_version", "unknown"),
                "category": category,
                "event_counts": {
                    name: names.count(name) for name in sorted(set(names))
                },
                "has_goal_done": done,
                "had_post_done_activity": post,
            }
        )
    missing = {"token_cost"}
    if records:
        for record in records:
            if record["feedback"]["status"] == "missing":
                missing.add("feedback")
            if record["evaluation"]["status"] == "unassessed":
                missing.add("evaluation")
    else:
        if not jev:
            missing.add("feedback")
        if not outcomes:
            missing.add("evaluation")
    report = {
        "schema_version": SCHEMA_VERSION,
        "run_metadata": {
            "schema_version": SCHEMA_VERSION,
            "corpus_id": corpus_id,
            "replay_mode": replay_mode,
            "runner_modes": ["fast-heal", "daily"],
            "fast_heal_actionable_count": int(fast.get("actionable_count", 0)),
            "daily_actionable_count": int(daily.get("actionable_count", 0)),
            "elapsed_ms": 0,
            "extra_llm_tokens": 0,
        },
        "records": records,
        "counterexamples": counters,
        "denominator": {
            "sources_total": len(latest_gen_by_key),
            "sources_hit": len(hit_keys),
            "sources_non_hit": len(latest_gen_by_key) - len(hit_keys),
            "raw_info_flow_events": len(events),
            "raw_candidates": len(candidates),
            "deduplicated_problems": len(records),
            "counterexample_counts": counts,
            "missing_measurements": sorted(missing),
        },
    }
    return report


def _initialize_warehouse(path: Path) -> None:
    with RSIWarehouse(path):
        pass


def run_isolated_problem_discovery(
    corpus_dir: Path,
    *,
    runtime_root: Path,
    out_dir: Path,
    corpus_id: str,
    replay_mode: str = "historical_replay",
    corpus_manifest_sha256: str | None = None,
    device_id: str = "rsi-isolated-eval",
) -> dict[str, Any]:
    if replay_mode not in {"historical_replay", "live_new_usage"}:
        raise ValueError("invalid replay mode")
    corpus = _reject_path(Path(corpus_dir), label="corpus")
    runtime = _reject_path(Path(runtime_root), label="runtime")
    out = _reject_path(Path(out_dir), label="output")
    ledgers = _discover_ledgers(corpus)
    state = _reject_path(out / "state", label="output")
    db = _reject_path(state / "warehouse.sqlite", label="output")
    manifest_file = corpus / "corpus-manifest.json"
    if corpus_manifest_sha256 is None and manifest_file.is_symlink():
        raise ValueError("unsafe corpus symlink")
    if corpus_manifest_sha256 is None and manifest_file.is_file():
        corpus_manifest_sha256 = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
    sources = {
        kind: {
            "enabled": kind == "info_flow_event",
            "paths": [str(corpus / "goals" if (corpus / "goals").is_dir() else corpus)]
            if kind == "info_flow_event"
            else [],
            "max_files_per_run": max(50, len(ledgers))
            if kind == "info_flow_event"
            else 0,
        }
        for kind in SOURCE_KINDS
    }
    manifest = bootstrap_host_manifest(
        "primary",
        device_id=device_id,
        runtime_root=runtime,
        state_root=state,
        warehouse_path=db,
        sources=sources,
        warehouse_initializer=lambda p: _initialize_warehouse(p),
    )
    started = time.monotonic()
    fast = _run(manifest, "fast-heal", max(50, len(ledgers)))
    _safe_json(out / "raw-fast-heal.json", fast)
    daily = _run(manifest, "daily", max(50, len(ledgers)))
    _safe_json(out / "raw-daily.json", daily)
    with RSIWarehouse.open_readonly(db) as wh:
        report = build_linked_problem_report(
            wh,
            corpus_dir=corpus,
            corpus_id=corpus_id,
            replay_mode=replay_mode,
            corpus_manifest_sha256=corpus_manifest_sha256,
            runtime_root=runtime,
            source_paths=ledgers,
            fast=fast,
            daily=daily,
        )
    report["run_metadata"]["elapsed_ms"] = max(
        0, int((time.monotonic() - started) * 1000)
    )
    audit = PrivacyGuard().audit_payload(report)
    if not audit.ok:
        raise ValueError("RG-01 linked problem report audit failed")
    _safe_json(out / "linked-problems.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rsi_evolution.problem_linkage")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--corpus-dir", type=Path, required=True)
    run.add_argument("--runtime-root", type=Path, required=True)
    run.add_argument("--out-dir", type=Path, required=True)
    run.add_argument("--corpus-id", required=True)
    run.add_argument(
        "--replay-mode",
        choices=["historical_replay", "live_new_usage"],
        default="historical_replay",
    )
    run.add_argument("--corpus-manifest-sha256")
    run.add_argument("--device-id", default="rsi-isolated-eval")
    run.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
        manifest_sha = args.corpus_manifest_sha256
        report = run_isolated_problem_discovery(
            args.corpus_dir,
            runtime_root=args.runtime_root,
            out_dir=args.out_dir,
            corpus_id=args.corpus_id,
            replay_mode=args.replay_mode,
            corpus_manifest_sha256=manifest_sha,
            device_id=args.device_id,
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error_code": "invalid_configuration"
                    if isinstance(exc, ValueError)
                    else type(exc).__name__
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
