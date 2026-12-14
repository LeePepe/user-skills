"""Hermetic four-cycle replay contracts for RSI attribution and runner entrypoints."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import resource
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import tracemalloc
import unittest
from typing import Any
from unittest.mock import patch

from rsi_control.host_manifest import (
    SOURCE_KINDS,
    bootstrap_host_manifest,
    load_host_manifest,
)
from rsi_evolution.cross_host_reader import (
    AuxiliarySourcePrivacyGate,
    CrossHostPrivacyDeniedError,
)
from rsi_evolution.discovery.base import candidate_from_discovery
from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import SQLiteStateStoreAdapter
from rsi_evolution.runner import main as runner_main
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.cli import main as warehouse_cli_main
from rsi_warehouse.rebuild import (
    get_trusted_attribution_dws,
    is_attribution_trusted_for_auto_heal,
    trusted_attribution_version,
)


ROOT = Path(__file__).resolve().parents[3]
BASELINE = "594ab8cb6ff32d314de84a43960659acb64b339e"
MODES = ("fast-heal", "daily", "weekly", "monthly")
REPLAY_TIME = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
_REBUILD_TABLES = (
    "fact_skill_exposure",
    "fact_tool_event",
    "dws_skill_daily",
    "fact_candidate",
    "fact_evolution_outcome",
    "fact_outcome_event",
    "fact_outcome_verification_exposure",
    "fact_scorer_judgement",
    "dwd_evidence_bundle",
)


def _stamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _scope_fields(tier: str = "work", scope: str = "work_quarantine") -> dict[str, str]:
    return {"privacy_tier": tier, "scope_id": scope}


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )


def _counterexample_rows() -> list[dict[str, Any]]:
    session = "counterexample-session"
    initial = {
        "type": "skill.invoked",
        "skillName": "codebase-design",
        "session_id": session,
        "timestamp": _stamp(REPLAY_TIME),
        "message": "Example command: python3 skills/skill-contract/scripts/skill_contract.py eval",
        **_scope_fields(),
    }
    rows = [initial]
    later = REPLAY_TIME + timedelta(hours=12)
    for index in range(14):
        rows.append(
            {
                "type": "tool.execution_complete",
                "session_id": session,
                "toolCallId": f"depth-limit-{index:02d}",
                "timestamp": _stamp(later + timedelta(seconds=index)),
                "data": {
                    "toolName": "task",
                    "success": False,
                    "error": {
                        "type": "maximum_sub_agent_depth",
                        "message": "Maximum sub-agent depth of 4 reached",
                    },
                },
                **_scope_fields(),
            }
        )
    for index in range(5):
        rows.append(
            {
                "type": "tool.execution_complete",
                "session_id": session,
                "toolCallId": f"missing-path-{index:02d}",
                "timestamp": _stamp(later + timedelta(hours=1, seconds=index)),
                "data": {
                    "toolName": "read",
                    "success": False,
                    "error": {"type": "path_not_found", "message": "Path does not exist"},
                },
                **_scope_fields(),
            }
        )
    other_tools = ("edit", "search", "mcp_local_query", "shell", "read")
    for index in range(45):
        rows.append(
            {
                "type": "tool.execution_complete",
                "session_id": session,
                "toolCallId": f"unrelated-error-{index:02d}",
                "timestamp": _stamp(later + timedelta(hours=2, seconds=index)),
                "data": {
                    "toolName": other_tools[index % len(other_tools)],
                    "success": False,
                    "error": {
                        "type": "unrelated_operation_failure",
                        "message": "Synthetic unrelated operation failure",
                    },
                },
                **_scope_fields(),
            }
        )
    return rows


def _genuine_and_adjacent_rows() -> list[dict[str, Any]]:
    session = "verified-execution-session"
    started = REPLAY_TIME + timedelta(days=1)
    rows: list[dict[str, Any]] = [
        {
            "type": "skill.invoked",
            "skillName": "replay-skill",
            "session_id": session,
            "timestamp": _stamp(started),
            **_scope_fields(),
        },
        {
            "type": "tool.execution_start",
            "session_id": session,
            "toolCallId": "verified-script-call",
            "timestamp": _stamp(started + timedelta(seconds=1)),
            "data": {"toolName": "bash", "arguments": {}},
            **_scope_fields(),
        },
        {
            "type": "tool.execution_complete",
            "session_id": session,
            "toolCallId": "verified-script-call",
            "timestamp": _stamp(started + timedelta(seconds=2)),
            "data": {
                "toolName": "bash",
                "arguments": {"command": "python3 skills/replay-skill/scripts/check.py"},
                "exitCode": 1,
                "success": False,
                "error": {"type": "script_execution_failure"},
            },
            **_scope_fields(),
        },
        {
            "type": "tool.execution_complete",
            "session_id": session,
            "toolCallId": "adjacent-unrelated-call",
            "timestamp": _stamp(started + timedelta(seconds=3)),
            "data": {
                "toolName": "read",
                "success": False,
                "error": {"type": "path_not_found", "message": "Path does not exist"},
            },
            **_scope_fields(),
        },
    ]
    return rows


def _workflow_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index in range(2):
        rows.append(
            {
                "event": "STARTUP_FAILURE",
                "event_id": f"sanitized-ci-summary-{index}",
                "timestamp": _stamp(REPLAY_TIME + timedelta(days=2, seconds=index)),
                "channel": "pr_review",
                "goal_id": "synthetic-ci-goal",
                "task_id": "synthetic-ci-task",
                "pr_id": "synthetic-pr",
                "head_sha": "a" * 40,
                "conclusion": "startup_failure",
                "jobs": 0,
                **_scope_fields(),
            }
        )
    return rows


def _tool_ground_truth_labels() -> dict[tuple[str, str], bool]:
    labels = {
        ("counterexample-session", f"depth-limit-{index:02d}"): True
        for index in range(14)
    }
    labels.update(
        {
            ("counterexample-session", f"missing-path-{index:02d}"): False
            for index in range(5)
        }
    )
    labels.update(
        {
            ("counterexample-session", f"unrelated-error-{index:02d}"): False
            for index in range(45)
        }
    )
    labels.update(
        {
            ("verified-execution-session", "verified-script-call"): True,
            ("verified-execution-session", "adjacent-unrelated-call"): False,
        }
    )
    return labels


def _exposure_ground_truth_labels() -> dict[tuple[str, str, str], bool]:
    return {
        ("counterexample-session", "codebase-design", "skill_invocation"): False,
        ("counterexample-session", "skill-contract", "text_mention"): False,
        ("verified-execution-session", "replay-skill", "skill_invocation"): False,
        ("verified-execution-session", "replay-skill", "script_execution"): True,
    }


def _source_config(
    root: Path,
    enabled_kinds: set[str],
    path_by_kind: dict[str, Path] | None = None,
) -> dict[str, dict[str, Any]]:
    path_by_kind = path_by_kind or {}
    return {
        kind: {
            "enabled": kind in enabled_kinds,
            "paths": [str(path_by_kind[kind])] if kind in path_by_kind else [],
            "max_files_per_run": 100,
        }
        for kind in SOURCE_KINDS
    }


def _initialize_warehouse(path: Path) -> None:
    with RSIWarehouse(path):
        pass


def _manifest(
    root: Path,
    *,
    host_role: str,
    enabled_kinds: set[str],
    path_by_kind: dict[str, Path] | None = None,
    runtime_skills: tuple[str, ...] = (),
):
    root.mkdir(parents=True, exist_ok=True)
    runtime = root / "runtime"
    runtime.mkdir(exist_ok=True)
    for slug in runtime_skills:
        skill_root = runtime / "skills" / slug
        skill_root.mkdir(parents=True, exist_ok=True)
        (skill_root / "SKILL.md").write_text(
            f"# Synthetic {slug}\n",
            encoding="utf-8",
        )
    manifest = bootstrap_host_manifest(
        host_role,
        device_id=f"replay-{host_role}",
        runtime_root=runtime,
        state_root=root / "state",
        sources=_source_config(root, enabled_kinds, path_by_kind),
        warehouse_initializer=_initialize_warehouse,
    )
    return manifest, manifest.state_root / "host-manifest.json"


def _assert_isolated(manifest: Any, root: Path) -> None:
    root = root.resolve()
    for path in (manifest.runtime_root, manifest.state_root, manifest.warehouse_path):
        path.resolve().relative_to(root)
    for config in manifest.sources.values():
        for raw_path in config["paths"]:
            Path(raw_path).resolve().relative_to(root)


def _invoke_runner(manifest_path: Path, mode: str, *, precheck: bool) -> tuple[int, dict[str, Any], str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    argv = ["run", "--mode", mode, "--manifest", str(manifest_path), "--json"]
    if precheck:
        argv.append("--precheck")
    with redirect_stdout(stdout), redirect_stderr(stderr):
        exit_code = runner_main(argv)
    rendered = stdout.getvalue()
    lines = rendered.splitlines()
    if not lines:
        raise AssertionError(f"runner entrypoint produced no packet: {stderr.getvalue()}")
    try:
        packet = json.loads(lines[0])
    except json.JSONDecodeError as exc:
        raise AssertionError(f"runner entrypoint did not emit JSON: {lines[0]!r}") from exc
    return exit_code, packet, rendered


def _query_rows(database: Path, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with RSIWarehouse.open_readonly(database) as warehouse:
        _, rows = warehouse.store.query_readonly(sql, params)
        return rows


def _baseline_tree(root: Path) -> Path | None:
    available = subprocess.run(
        ["git", "cat-file", "-e", f"{BASELINE}^{{commit}}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if available.returncode != 0:
        return None
    archived = subprocess.run(
        ["git", "archive", "--format=tar", BASELINE, "packages/rsi"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if archived.returncode != 0:
        return None
    package_root = root / "baseline-code"
    package_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archived.stdout), mode="r:") as archive:
        for member in archive.getmembers():
            path = Path(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts:
                continue
            destination = package_root / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is not None:
                destination.write_bytes(source.read())
    return package_root


def _baseline_counterexample(root: Path, trace_path: Path) -> dict[str, Any] | None:
    package_root = _baseline_tree(root)
    if package_root is None:
        return None
    code = (
        "import json,socket,sys\n"
        "from pathlib import Path\n"
        "def blocked(*args,**kwargs): raise AssertionError('network forbidden in replay')\n"
        "socket.socket.connect=blocked\n"
        "from rsi_warehouse.collectors.copilot_cli import CopilotCLICollectorAdapter\n"
        "output=CopilotCLICollectorAdapter().collect(Path(sys.argv[1]),device_id='replay-primary',now_utc_ms=1796101200000)\n"
        "print(json.dumps({'exposures':[{'skill_slug':row.skill_slug,'post_exposure_errors':row.post_exposure_errors} for row in output.skill_exposures],"
        "'error_event_count':sum(row.is_error for row in output.tool_events)},sort_keys=True))\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(package_root / "packages" / "rsi")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOME"] = str(root / "isolated-home")
    completed = subprocess.run(
        [sys.executable, "-B", "-c", code, str(trace_path)],
        cwd=package_root,
        env=env,
        capture_output=True,
        check=False,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError("archived baseline replay failed")
    return json.loads(completed.stdout)


def _snapshot_tables(database: Path) -> dict[str, list[tuple[Any, ...]]]:
    with RSIWarehouse.open_readonly(database) as warehouse:
        return {
            table: [
                tuple(row)
                for row in warehouse.store._conn.execute(
                    f"SELECT * FROM {table} ORDER BY 1"
                ).fetchall()
            ]
            for table in _REBUILD_TABLES
        }


def _run_rebuild_cli(*args: str) -> dict[str, Any]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        exit_code = warehouse_cli_main(["rebuild-attribution", *args])
    if exit_code != 0:
        raise AssertionError(f"rebuild CLI returned {exit_code}: {stderr.getvalue()}")
    return json.loads(stdout.getvalue())


def _exercise_rebuild(database: Path, *, target: str, run_id: str) -> dict[str, Any]:
    with RSIWarehouse.open_readonly(database) as warehouse:
        assert not is_attribution_trusted_for_auto_heal(warehouse.store)
    _run_rebuild_cli("--db", str(database), "--verify-only", "--target-version", target)
    fixed_time = "1796101200000"
    first = _run_rebuild_cli(
        "--db", str(database), "--apply", "--target-version", target,
        "--run-id", run_id, "--now-utc-ms", fixed_time,
    )
    verified = _run_rebuild_cli(
        "--db", str(database), "--verify-only", "--run-id", run_id,
    )
    second = _run_rebuild_cli(
        "--db", str(database), "--apply", "--target-version", target,
        "--run-id", run_id, "--now-utc-ms", fixed_time,
    )
    _run_rebuild_cli("--db", str(database), "--rollback", "--run-id", run_id)
    return {"apply": first, "verify": verified, "repeat": second}


def _legacy_fixture_database(database: Path) -> None:
    fixture_path = ROOT / "tests" / "rsi" / "warehouse" / "test_historical_rebuild.py"
    spec = importlib.util.spec_from_file_location("_rsi_rebuild_preservation_fixture", fixture_path)
    if spec is None or spec.loader is None:
        raise AssertionError("isolated preservation fixture is unavailable")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    warehouse = fixture._make_contaminated_warehouse()
    try:
        disk = sqlite3.connect(database)
        try:
            warehouse.store._conn.backup(disk)
            disk.commit()
        finally:
            disk.close()
    finally:
        warehouse.close()


def _exercise_formal_evidence_bundle(root: Path) -> dict[str, Any]:
    trace = root / "traces" / "evidence-session.jsonl"
    session_id = "formal-evidence-session"
    intent = "Please improve validation failures with clear actionable guidance."
    _write_jsonl(
        trace,
        [
            {
                "type": "session",
                "session_id": session_id,
                "timestamp": "2026-12-01T01:00:00Z",
                **_scope_fields("public", "global_public"),
            },
            {
                "type": "message",
                "session_id": session_id,
                "role": "user",
                "content": intent,
                "timestamp": "2026-12-01T01:00:01Z",
                **_scope_fields("public", "global_public"),
            },
            {
                "type": "tool_result",
                "session_id": session_id,
                "tool_call_id": "run-demo-skill-check",
                "tool_name": "bash",
                "arguments": {"command": "python3 skills/demo-skill/scripts/check.py"},
                "exit_code": 1,
                "timestamp": "2026-12-01T01:00:02Z",
                **_scope_fields("public", "global_public"),
            },
        ],
    )
    manifest, manifest_path = _manifest(
        root,
        host_role="primary",
        enabled_kinds={"pi_session"},
        path_by_kind={"pi_session": trace},
        runtime_skills=("demo-skill",),
    )
    exit_code, packet, _ = _invoke_runner(manifest_path, "fast-heal", precheck=False)
    assert exit_code == 0, packet
    candidate = next(
        item for item in packet["actionable_candidates"]
        if item["targetRef"] == "skills/demo-skill/SKILL.md"
    )
    assert candidate["attributionStatus"] == "confirmed", candidate
    candidate_id = candidate["candidateId"]
    result = next(
        item for item in packet["candidate_evidence"]
        if item["candidate_id"] == candidate_id
    )
    assert result["status"] == "scored_ready", result
    bundle_id = result["evidence_bundle_id"]
    if not bundle_id:
        raise AssertionError("formal evidence runner did not return an evidence bundle")
    bundle_rows = _query_rows(
        manifest.warehouse_path,
        """SELECT evidence_bundle_id, zero_pii_verified, evidence_complete, scorable,
                  json_extract(bundle_json, '$.userIntent') AS user_intent,
                  json_array_length(bundle_json, '$.artifacts.rawPointers') AS raw_pointers
           FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?""",
        (bundle_id,),
    )
    candidate_rows = _query_rows(
        manifest.warehouse_path,
        """SELECT evidence_bundle_id, status FROM fact_candidate
           WHERE candidate_id = ?""",
        (candidate_id,),
    )
    if bundle_rows != [
        {
            "evidence_bundle_id": bundle_id,
            "zero_pii_verified": 1,
            "evidence_complete": 1,
            "scorable": 1,
            "user_intent": intent,
            "raw_pointers": 1,
        }
    ]:
        raise AssertionError(f"formal evidence bundle was not persisted/scorable: {bundle_rows!r}")
    if candidate_rows != [{"evidence_bundle_id": bundle_id, "status": result["status"]}]:
        raise AssertionError(f"candidate did not persist its evidence bundle/state: {candidate_rows!r}")
    return {
        "candidate_id": candidate_id,
        "status": result["status"],
        "evidence_bundle_id": bundle_id,
        "persisted_in_dwd_evidence_bundle": True,
        "persisted_in_fact_candidate": True,
        "zero_pii_verified": True,
    }


def _exercise_cycle_entrypoints(root: Path) -> dict[str, Any]:
    trace = root / "traces" / "benign-recurrence.jsonl"
    cycle_rows: list[dict[str, Any]] = []
    for index in range(2):
        session_id = f"cycle-session-{index}"
        started = REPLAY_TIME + timedelta(hours=index)
        cycle_rows.extend(
            [
                {
                    "type": "session",
                    "session_id": session_id,
                    "timestamp": _stamp(started),
                    **_scope_fields("public", "global_public"),
                },
                {
                    "type": "message",
                    "session_id": session_id,
                    "role": "user",
                    "content": f"Review the validation guidance in cycle {index}.",
                    "timestamp": _stamp(started + timedelta(seconds=1)),
                    **_scope_fields("public", "global_public"),
                },
                {
                    "type": "tool_call",
                    "session_id": session_id,
                    "tool_call_id": f"read-cycle-skill-{index}",
                    "tool_name": "read",
                    "arguments": {"path": "skills/demo-skill/SKILL.md"},
                    "timestamp": _stamp(started + timedelta(seconds=2)),
                    **_scope_fields("public", "global_public"),
                },
            ]
        )
    _write_jsonl(trace, cycle_rows)
    manifest, manifest_path = _manifest(
        root,
        host_role="primary",
        enabled_kinds={"pi_session"},
        path_by_kind={"pi_session": trace},
        runtime_skills=("demo-skill",),
    )

    # Recent completed packets make ingestion, not the elapsed schedule, the wake trigger.
    recent_ms = int(time.time() * 1000) - 1_000
    packet_root = manifest.state_root / "work-packets"
    packet_root.mkdir(parents=True, exist_ok=True)
    formal_baseline = json.dumps({"as_of_utc_ms": recent_ms})
    for mode in ("daily", "weekly", "monthly"):
        (packet_root / f"latest-{mode}.json").write_text(formal_baseline, encoding="utf-8")

    cycle_actions: dict[str, list[str]] = {}
    entrypoints: list[str] = []
    for mode in ("daily", "weekly", "monthly"):
        actions = []
        for label in ("precheck", "repeat precheck"):
            rc, preview, _ = _invoke_runner(manifest_path, mode, precheck=True)
            assert rc == 0 and preview["recommended_action"] == "wake_agent", preview
            assert preview["actionable_count"] == 0, preview
            assert preview["last_formal_audit_utc_ms"] == recent_ms
            assert (packet_root / f"latest-{mode}.json").read_text() == formal_baseline
            preview_file = json.loads((packet_root / f"latest-{mode}-precheck.json").read_text())
            assert preview_file == preview
            actions.append(preview["recommended_action"])
            entrypoints.append(f"runner.main {mode} ({label}, unreviewed ingest)")
        assert preview["new_records_total"] == 0, preview
        cycle_actions[mode] = actions

    for mode in ("daily", "weekly", "monthly"):
        rc, formal, _ = _invoke_runner(manifest_path, mode, precheck=False)
        assert rc == 0 and formal["recommended_action"] == "wake_agent", formal
        assert formal["actionable_count"] == 0 and formal["new_records_total"] == 0, formal
        formal_file = json.loads((packet_root / f"latest-{mode}.json").read_text())
        audit_ms = formal_file["last_formal_audit_utc_ms"]
        assert audit_ms == formal_file["as_of_utc_ms"] > recent_ms
        cycle_actions[mode].append(formal["recommended_action"])
        entrypoints.append(f"runner.main {mode} (formal, unreviewed ingest)")
        for is_preview, expected_rc in ((True, 2), (False, 0)):
            rc, idle, _ = _invoke_runner(manifest_path, mode, precheck=is_preview)
            assert rc == expected_rc and idle["recommended_action"] == "skip_idle", idle
            assert idle["last_formal_audit_utc_ms"] == audit_ms, idle
            cycle_actions[mode].append(idle["recommended_action"])
            entrypoints.append(f"runner.main {mode} ({'precheck' if is_preview else 'formal'}, true idle)")

    tool_activity_sql = "SELECT COUNT(*) AS n, MAX(ingested_at_utc_ms) AS latest FROM fact_tool_event"
    original_tool_activity = _query_rows(manifest.warehouse_path, tool_activity_sql)
    with trace.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "type": "message",
            "session_id": "cycle-session-1",
            "role": "user",
            "content": "Please review the revised validation guidance.",
            "timestamp": _stamp(REPLAY_TIME + timedelta(hours=1, seconds=3)),
            **_scope_fields("public", "global_public"),
        }) + "\n")
    for precheck in (True, True, False):
        rc, updated_session, _ = _invoke_runner(manifest_path, "daily", precheck=precheck)
        assert rc == 0 and updated_session["recommended_action"] == "wake_agent", updated_session
        assert updated_session["actionable_count"] == 0, updated_session
        assert _query_rows(manifest.warehouse_path, tool_activity_sql) == original_tool_activity
        entrypoints.append(f"runner.main daily ({'precheck' if precheck else 'formal'}, new turn only)")

    with RSIWarehouse(manifest.warehouse_path) as warehouse:
        machine = EvolutionStateMachine(SQLiteStateStoreAdapter(warehouse.store))
        escalated = machine.register_discovered(
            candidate_from_discovery(
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                privacy_tier="public",
                scope_id="global_public",
                target_ref="skills/demo-skill/SKILL.md",
                imperative_rule="Collect proof for the unverified local finding.",
                natural_key={"event": "e2e-l1-to-l2-escalation"},
                attribution_status="confirmed",
                confidence="high",
                owner_cycle="fast_heal",
            )
        )
        escalated = machine.park_incomplete_evidence(
            escalated.candidate_id,
            ("source_observation_missing",),
        )
        assert escalated.owner_cycle == "daily"
        weekly_candidate = machine.register_discovered(
            candidate_from_discovery(
                origin_source="skillopt_mine",
                discovery_method="skillopt_readonly",
                privacy_tier="public",
                scope_id="global_public",
                target_ref="skills/demo-skill/SKILL.md",
                imperative_rule="Review the repeated local skill signal.",
                natural_key={"recurrence": "repeated-demo-skill"},
                attribution_status="pending_verification",
                confidence="low",
                owner_cycle="weekly",
            )
        )

    idle_rc, idle_fast_heal, _ = _invoke_runner(
        manifest_path, "fast-heal", precheck=False
    )
    if idle_rc != 0:
        raise AssertionError("empty L1 formal runner failed")
    if idle_fast_heal["handoff"]["processed_candidate_ids"]:
        raise AssertionError("L1 consumed a candidate owned by a higher cycle")
    if idle_fast_heal["cycle_plan"]["candidate_count"] != 0:
        raise AssertionError("benign collector events unexpectedly produced L1 work")
    if idle_fast_heal["recommended_action"] != "skip_idle":
        raise AssertionError(f"empty L1 did not remain idle: {idle_fast_heal!r}")

    weekly_rc, weekly, _ = _invoke_runner(manifest_path, "weekly", precheck=False)
    daily_rc, daily, _ = _invoke_runner(manifest_path, "daily", precheck=False)
    if weekly_rc or daily_rc:
        raise AssertionError("a due L2 or L3 handoff runner invocation failed")
    if weekly["handoff"]["processed_candidate_ids"] != [weekly_candidate.candidate_id]:
        raise AssertionError("weekly recurrence candidate was not consumed by L3")
    if weekly["cycle_plan"]["recommended_action"] != "wake_agent":
        raise AssertionError("real weekly due work did not wake L3")
    if not weekly["cycle_artifact"]["metrics"]["stratified_sampled_dossier_ids"]:
        raise AssertionError("weekly recurrence audit had no collector-backed dossiers")
    if weekly["cycle_artifact"]["adapter_mode"] != "deterministic_packet_only":
        raise AssertionError("unconfigured weekly synthesizer was reported as invoked")
    if escalated.candidate_id not in daily["handoff"]["processed_candidate_ids"]:
        raise AssertionError("L1-to-L2 escalation was not consumed by daily formal run")
    daily_escalated_evidence = next(
        item for item in daily["candidate_evidence"]
        if item["candidate_id"] == escalated.candidate_id
    )
    if (
        daily_escalated_evidence["status"] != "incomplete_evidence"
        or "source_observation_missing" not in daily_escalated_evidence["evidence_gaps"]
        or daily_escalated_evidence["blocked_reason"] != "source_observation_missing"
    ):
        raise AssertionError(
            f"unprovable L2 handoff was not parked with its evidence gap: {daily_escalated_evidence!r}"
        )
    if daily["cycle_plan"]["recommended_action"] != "wake_agent":
        raise AssertionError("real daily handoff did not wake L2")
    for packet in (weekly, daily):
        for item in packet["candidate_evidence"]:
            if item["status"] in {"incomplete_evidence", "privacy_blocked"}:
                if not item["evidence_gaps"] or not item["blocked_reason"]:
                    raise AssertionError(f"parked candidate omitted its reason: {item!r}")

    idle_manifest, idle_manifest_path = _manifest(
        root / "idle-synced-skills",
        host_role="primary",
        enabled_kinds=set(),
        runtime_skills=("synced-skill",),
    )
    idle_weekly_rc, idle_weekly, _ = _invoke_runner(
        idle_manifest_path, "weekly", precheck=False
    )
    idle_monthly_rc, idle_monthly, _ = _invoke_runner(
        idle_manifest_path, "monthly", precheck=False
    )
    if idle_weekly_rc != 0 or idle_monthly_rc != 0:
        raise AssertionError("true-idle higher-cycle formal run failed")
    if any(
        packet["recommended_action"] != "skip_idle"
        or packet["cycle_plan"]["recommended_action"] != "skip_idle"
        for packet in (idle_weekly, idle_monthly)
    ):
        raise AssertionError("synced skills alone incorrectly woke an idle higher cycle")
    synced_versions = _query_rows(
        idle_manifest.warehouse_path,
        "SELECT COUNT(*) AS n FROM dim_skill_version WHERE skill_slug = ?",
        ("synced-skill",),
    )[0]["n"]
    if synced_versions < 1:
        raise AssertionError("idle-cycle fixture did not sync its runtime skill")
    return {
        "empty_l1_action": idle_fast_heal["recommended_action"],
        "daily_action": daily["cycle_plan"]["recommended_action"],
        "weekly_action": weekly["cycle_plan"]["recommended_action"],
        "monthly_action": cycle_actions["monthly"][2],
        "l2_escalated_candidate_id": escalated.candidate_id,
        "l3_recurrence_candidate_id": weekly_candidate.candidate_id,
        "weekly_sampled_dossiers": len(
            weekly["cycle_artifact"]["metrics"]["stratified_sampled_dossier_ids"]
        ),
        "idle_weekly_action": idle_weekly["cycle_plan"]["recommended_action"],
        "idle_monthly_action": idle_monthly["cycle_plan"]["recommended_action"],
        "idle_synced_skill_versions": synced_versions,
        "repeated_precheck_formal_idle_actions": cycle_actions,
        "entrypoints_invoked": [
            *entrypoints,
            "runner.main fast-heal formal (L1 empty)",
            "runner.main weekly formal (L3 handoff)",
            "runner.main daily formal (L2 handoff)",
            "runner.main weekly formal (synced skills, true idle)",
            "runner.main monthly formal (synced skills, true idle)",
        ],
    }


class TestRSIAttributionFourModeReplay(unittest.TestCase):
    def test_isolated_four_mode_replay_and_historical_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rsi-attrib-replay-") as raw:
            root = Path(raw)
            (root / "isolated-home").mkdir()
            traces = root / "traces"
            counter_path = traces / "counterexample.jsonl"
            copilot_path = traces / "copilot.jsonl"
            workflow_path = traces / "sanitized-workflow.jsonl"

            counter_rows = _counterexample_rows()
            replay_rows = counter_rows + _genuine_and_adjacent_rows()
            workflow_rows = _workflow_rows()
            _write_jsonl(counter_path, counter_rows)
            _write_jsonl(copilot_path, replay_rows)
            _write_jsonl(workflow_path, workflow_rows)

            primary_root = root / "primary"
            primary_manifest, primary_manifest_path = _manifest(
                primary_root,
                host_role="primary",
                enabled_kinds={
                    "copilot_cli_session",
                    "info_flow_event",
                    "pi_session",
                    "falcon_jev",
                },
                path_by_kind={
                    "copilot_cli_session": copilot_path,
                    "info_flow_event": workflow_path,
                },
                runtime_skills=("codebase-design", "skill-contract", "replay-skill"),
            )
            _assert_isolated(primary_manifest, root)
            self.assertEqual(
                sum(config["enabled"] for config in primary_manifest.sources.values()),
                4,
            )

            entrypoints: list[str] = []
            mode_packets: dict[str, dict[str, Any]] = {}
            discovery_scans: dict[str, list[str]] = {mode: [] for mode in MODES}

            before_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            started = time.perf_counter()
            tracemalloc.start()
            with (
                patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")),
                patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")),
                patch.object(Path, "home", side_effect=AssertionError("home access forbidden")),
                patch.dict(os.environ, {"HOME": str(root / "isolated-home")}),
            ):
                first_preview: dict[str, Any] | None = None
                for mode in MODES:
                    entrypoints.append(f"rsi_evolution.runner run --mode {mode} --precheck")
                    preview_rc, preview, output = _invoke_runner(
                        primary_manifest_path, mode, precheck=True
                    )
                    self.assertIn(preview_rc, (0, 2))
                    self.assertIn("CINDY_PRECHECK_OK", output)
                    self.assertEqual(preview["mode"], mode)
                    self.assertEqual(preview["cycle_plan"]["owner_cycle"], mode.replace("-", "_"))
                    self.assertIn(preview["recommended_action"], {"wake_agent", "skip_idle", "coverage_attention"})
                    if mode == "fast-heal":
                        first_preview = preview
                        replay_skill = next(
                            row for row in preview["actionable_candidates"]
                            if row["targetRef"] == "skills/replay-skill/SKILL.md"
                        )
                        self.assertEqual(replay_skill["attributionStatus"], "confirmed")
                        self.assertTrue(replay_skill["evidenceSummary"]["eventRefs"])
                        rows = _query_rows(
                            primary_manifest.warehouse_path,
                            "SELECT COUNT(*) AS n FROM fact_candidate",
                        )
                        self.assertEqual(rows[0]["n"], 0, "precheck must not consume candidates")
                        entrypoints.append("rsi_evolution.runner run --mode fast-heal --precheck (repeat)")
                        repeat_rc, repeated, _ = _invoke_runner(
                            primary_manifest_path, mode, precheck=True
                        )
                        self.assertIn(repeat_rc, (0, 2))
                        self.assertEqual(
                            [row["candidateId"] for row in repeated["actionable_candidates"]],
                            [row["candidateId"] for row in preview["actionable_candidates"]],
                        )
                    entrypoints.append(f"rsi_evolution.runner run --mode {mode} --formal")
                    formal_rc, formal, _ = _invoke_runner(
                        primary_manifest_path, mode, precheck=False
                    )
                    self.assertEqual(formal_rc, 0, formal)
                    self.assertEqual(formal["mode"], mode)
                    self.assertEqual(formal["cycle_artifact"]["name"], preview["cycle_artifact"]["name"])
                    with RSIWarehouse.open_readonly(primary_manifest.warehouse_path) as warehouse:
                        discovery_scans[mode].extend(
                            candidate.candidate_id
                            for candidate in FastSQLDiscoveryAdapter(warehouse).discover()
                        )
                    for evidence in formal["candidate_evidence"]:
                        if evidence["status"] in {"incomplete_evidence", "privacy_blocked"}:
                            self.assertTrue(evidence["evidence_gaps"], evidence)
                            self.assertTrue(evidence["blocked_reason"], evidence)
                    mode_packets[mode] = {
                        "precheck_action": preview["recommended_action"],
                        "formal_action": formal["recommended_action"],
                        "formal_candidate_ids": formal["handoff"]["candidate_ids"],
                        "artifact": formal["cycle_artifact"]["name"],
                    }
                    self.assertEqual(
                        formal["source_diagnostics"]["sources"]["handoff"]["status"],
                        "not_configured",
                    )
                    self.assertEqual(
                        formal["source_diagnostics"]["sources"]["ci"]["status"],
                        "not_configured",
                    )
                    self.assertIn(
                        "local sanitized",
                        formal["source_diagnostics"]["sources"]["handoff"]["ingestion_guidance"],
                    )
                    self.assertIn(
                        "local CI summary",
                        formal["source_diagnostics"]["sources"]["ci"]["ingestion_guidance"],
                    )

                self.assertIsNotNone(first_preview)
                self.assertEqual(
                    [row["candidateId"] for row in first_preview["actionable_candidates"]],
                    mode_packets["fast-heal"]["formal_candidate_ids"],
                )
                entrypoints.append("rsi_evolution.runner run --mode fast-heal --formal (idempotent repeat)")
                repeat_rc, repeat_formal, _ = _invoke_runner(
                    primary_manifest_path, "fast-heal", precheck=False
                )
                self.assertEqual(repeat_rc, 0)
                self.assertEqual(repeat_formal["handoff"]["candidate_ids"], [])
                self.assertEqual(len({packet["artifact"] for packet in mode_packets.values()}), 4)

                # The actual local event adapter accepts sanitized CI summaries without exporting source text.
                info_flow_rows = _query_rows(
                    primary_manifest.warehouse_path,
                    "SELECT anomaly_kind, privacy_tier, scope_id FROM v_ads_workflow_incidents",
                )
                self.assertTrue(any(row["anomaly_kind"] == "ci_startup_failure" for row in info_flow_rows))
                self.assertTrue(
                    all(row["privacy_tier"] == "work" and row["scope_id"] == "work_quarantine"
                        for row in info_flow_rows)
                )

                exposure_rows = _query_rows(
                    primary_manifest.warehouse_path,
                    """SELECT session.external_session_id, exposure.exposure_natural_id,
                              exposure.skill_slug, exposure.exposure_evidence_kind,
                              exposure.attribution_status, exposure.attributable_error_count,
                              exposure.unconfirmed_error_count
                       FROM fact_skill_exposure AS exposure
                       JOIN fact_session AS session USING (session_sk)""",
                )
                contract_mentions = [
                    row for row in exposure_rows if row["skill_slug"] == "skill-contract"
                ]
                self.assertEqual(len(contract_mentions), 1)
                self.assertEqual(contract_mentions[0]["exposure_evidence_kind"], "text_mention")
                self.assertEqual(contract_mentions[0]["attributable_error_count"], 0)
                self.assertEqual(contract_mentions[0]["unconfirmed_error_count"], 0)
                replay_exposures = [
                    row for row in exposure_rows if row["skill_slug"] == "replay-skill"
                ]
                self.assertEqual(
                    {row["exposure_evidence_kind"] for row in replay_exposures},
                    {"skill_invocation", "script_execution"},
                )

                tool_rows = _query_rows(
                    primary_manifest.warehouse_path,
                    """SELECT session.external_session_id, tool.tool_call_natural_id,
                              tool.tool_name, tool.failure_category,
                              tool.attribution_relation, tool.attributed_skill_slug, tool.is_error
                       FROM fact_tool_event AS tool
                       JOIN fact_session AS session USING (session_sk)""",
                )
                counter_tools = [
                    row for row in tool_rows
                    if row["external_session_id"] == "counterexample-session" and row["is_error"]
                ]
                self.assertEqual(len(counter_tools), 64)
                depth_rows = [
                    row for row in counter_tools
                    if row["attribution_relation"] == "dispatch_runtime_anomaly"
                ]
                self.assertEqual(len(depth_rows), 14)
                self.assertTrue(all(row["attributed_skill_slug"] is None for row in depth_rows))
                path_rows = [
                    row for row in counter_tools if row["failure_category"] == "path_not_found"
                ]
                self.assertEqual(len(path_rows), 5)
                self.assertTrue(all(row["attributed_skill_slug"] is None for row in path_rows))
                unrelated_rows = [
                    row for row in counter_tools
                    if row["failure_category"] == "unrelated_operation_failure"
                ]
                self.assertEqual(len(unrelated_rows), 45)
                self.assertTrue(all(row["attributed_skill_slug"] is None for row in unrelated_rows))
                genuine = [
                    row for row in tool_rows
                    if row["external_session_id"] == "verified-execution-session"
                    and row["attributed_skill_slug"] == "replay-skill"
                ]
                self.assertEqual(len(genuine), 1, "start/end must merge to one attributed failure")
                self.assertEqual(genuine[0]["attribution_relation"], "direct_execution")
                adjacent = [
                    row for row in tool_rows
                    if row["external_session_id"] == "verified-execution-session"
                    and row["tool_name"] == "read"
                    and row["is_error"]
                ]
                self.assertEqual(len(adjacent), 1)
                self.assertIsNone(adjacent[0]["attributed_skill_slug"])
                self.assertEqual(
                    adjacent[0]["attribution_relation"],
                    "session_correlated_unconfirmed",
                )

                # An unchanged replay must retain one event identity and one fix handoff across cycles.
                scan_occurrences = sum(len(items) for items in discovery_scans.values())
                scanned_ids = {candidate_id for items in discovery_scans.values() for candidate_id in items}
                formal_ids = [
                    candidate_id
                    for packet in mode_packets.values()
                    for candidate_id in packet["formal_candidate_ids"]
                ]
                duplicate_deliveries = len(formal_ids) - len(set(formal_ids))
                potential_duplicate_scans = max(0, scan_occurrences - len(scanned_ids))
                dedup_rate = (
                    100.0
                    if potential_duplicate_scans == 0
                    else 100.0 * (1 - duplicate_deliveries / potential_duplicate_scans)
                )
                self.assertEqual(duplicate_deliveries, 0)
                self.assertEqual(dedup_rate, 100.0)

                # A genuinely idle source set stays silent; higher cycles still wake on their own due work.
                idle_root = root / "idle"
                idle_manifest, idle_manifest_path = _manifest(
                    idle_root,
                    host_role="primary",
                    enabled_kinds=set(),
                )
                _assert_isolated(idle_manifest, idle_root)
                entrypoints.extend(
                    [
                        "rsi_evolution.runner run --mode fast-heal --precheck (true idle)",
                        "rsi_evolution.runner run --mode fast-heal --formal (true idle)",
                    ]
                )
                idle_precheck_rc, idle_precheck, _ = _invoke_runner(
                    idle_manifest_path, "fast-heal", precheck=True
                )
                self.assertEqual(idle_precheck_rc, 2)
                self.assertEqual(idle_precheck["recommended_action"], "skip_idle")
                idle_run_rc, idle_run, _ = _invoke_runner(
                    idle_manifest_path, "fast-heal", precheck=False
                )
                self.assertEqual(idle_run_rc, 0)
                self.assertEqual(idle_run["recommended_action"], "skip_idle")

                cycle_entrypoint_metrics = _exercise_cycle_entrypoints(
                    root / "cycle-entrypoints"
                )
                entrypoints.extend(cycle_entrypoint_metrics["entrypoints_invoked"])
                higher_due_actions = {
                    "daily": cycle_entrypoint_metrics["daily_action"],
                    "weekly": cycle_entrypoint_metrics["weekly_action"],
                    "monthly": cycle_entrypoint_metrics["monthly_action"],
                }
                self.assertTrue(
                    all(action == "wake_agent" for action in higher_due_actions.values())
                )
                entrypoints.append(
                    "rsi_evolution.runner run --mode fast-heal --formal (scorable evidence bundle)"
                )
                formal_evidence_metrics = _exercise_formal_evidence_bundle(
                    root / "formal-evidence"
                )

                # The secondary host owns three local sources, but may expose public L0/L1 aggregates only.
                secondary_root = root / "secondary"
                secondary_trace = secondary_root / "traces" / "copilot.jsonl"
                secondary_rows = [
                    {
                        "type": "skill.invoked",
                        "skillName": "public-demo",
                        "session_id": "secondary-public-session",
                        "timestamp": _stamp(REPLAY_TIME),
                        **_scope_fields("public", "global_public"),
                    },
                    {
                        "type": "skill.invoked",
                        "skillName": "work-demo",
                        "session_id": "secondary-work-session",
                        "timestamp": _stamp(REPLAY_TIME + timedelta(seconds=1)),
                        **_scope_fields(),
                    },
                ]
                _write_jsonl(secondary_trace, secondary_rows)
                secondary_manifest, secondary_manifest_path = _manifest(
                    secondary_root,
                    host_role="auxiliary",
                    enabled_kinds={"copilot_cli_session", "cindy_session", "claude_code_session"},
                    path_by_kind={"copilot_cli_session": secondary_trace},
                    runtime_skills=("public-demo", "work-demo"),
                )
                _assert_isolated(secondary_manifest, secondary_root)
                self.assertEqual(
                    sum(config["enabled"] for config in secondary_manifest.sources.values()),
                    3,
                )
                entrypoints.append("rsi_evolution.runner run --mode monthly --formal (secondary ownership gate)")
                secondary_rc, secondary_monthly, _ = _invoke_runner(
                    secondary_manifest_path, "monthly", precheck=False
                )
                self.assertEqual(secondary_rc, 0)
                self.assertEqual(secondary_monthly["cycle_plan"]["status"], "not_owner_host")
                self.assertEqual(
                    secondary_monthly["cycle_plan"]["recommended_action"],
                    "skip_idle",
                )

                secondary_scopes = _query_rows(
                    secondary_manifest.warehouse_path,
                    "SELECT DISTINCT privacy_tier, scope_id FROM fact_skill_exposure",
                )
                self.assertIn(
                    {"privacy_tier": "public", "scope_id": "global_public"},
                    secondary_scopes,
                )
                self.assertIn(
                    {"privacy_tier": "work", "scope_id": "work_quarantine"},
                    secondary_scopes,
                )
                with RSIWarehouse.open_readonly(secondary_manifest.warehouse_path) as warehouse:
                    gate = AuxiliarySourcePrivacyGate(warehouse, host_role="auxiliary")
                    public_response = gate.query("dws_skill_daily", level="L1")
                    self.assertTrue(
                        all(
                            row.get("privacy_tier") == "public"
                            and row.get("scope_id") == "global_public"
                            for row in public_response.get("rows", ())
                        )
                    )
                    with self.assertRaises(CrossHostPrivacyDeniedError):
                        gate.query("dws_skill_daily", privacy_tier="work")
                    with self.assertRaises(CrossHostPrivacyDeniedError):
                        gate.query(
                            "dws_skill_daily",
                            filters={"privacy_tier": "work", "scope_id": "work_quarantine"},
                        )

                # Cold-start and legacy-contaminated DBs both block auto-heal until an isolated version is built.
                cold_db = root / "cold" / "warehouse.db"
                cold_db.parent.mkdir(parents=True)
                _initialize_warehouse(cold_db)
                with RSIWarehouse.open_readonly(cold_db) as cold:
                    self.assertFalse(is_attribution_trusted_for_auto_heal(cold.store))
                    self.assertIsNone(trusted_attribution_version(cold.store))
                    self.assertIsNone(get_trusted_attribution_dws(cold.store))
                cold_rebuild = _exercise_rebuild(
                    cold_db, target="replay-cold-v1", run_id="run-replay-cold",
                )
                self.assertEqual(cold_rebuild["apply"], cold_rebuild["repeat"])
                with RSIWarehouse.open_readonly(cold_db) as cold:
                    self.assertFalse(is_attribution_trusted_for_auto_heal(cold.store))

                legacy_root = root / "legacy"
                legacy_trace = legacy_root / "traces" / "collector-ingested.jsonl"
                legacy_rows = [
                    {
                        **row,
                        **_scope_fields("public", "global_public"),
                    }
                    for row in _genuine_and_adjacent_rows()
                ]
                _write_jsonl(
                    legacy_trace,
                    legacy_rows,
                )
                legacy_manifest, legacy_manifest_path = _manifest(
                    legacy_root,
                    host_role="primary",
                    enabled_kinds={"copilot_cli_session"},
                    path_by_kind={"copilot_cli_session": legacy_trace},
                    runtime_skills=("replay-skill",),
                )
                legacy_db = legacy_manifest.warehouse_path
                _legacy_fixture_database(legacy_db)
                legacy_manifest = load_host_manifest(legacy_manifest_path)
                with RSIWarehouse.open_readonly(legacy_db) as legacy:
                    self.assertFalse(is_attribution_trusted_for_auto_heal(legacy.store))
                    self.assertIsNone(trusted_attribution_version(legacy.store))
                    self.assertIsNone(get_trusted_attribution_dws(legacy.store))

                entrypoints.append(
                    "FastSQLDiscoveryAdapter.discover (fast-heal blocked by legacy attribution)"
                )
                from rsi_evolution.runner import _harvest

                with RSIWarehouse(legacy_db) as legacy:
                    legacy_coverage, _ = _harvest(
                        legacy_manifest,
                        legacy,
                        None,
                        int(time.time() * 1000),
                    )
                self.assertGreater(
                    legacy_coverage["copilot_cli_session"]["new_records"],
                    0,
                    "legacy rebuild fixture must receive real collector-ingested rows",
                )
                with RSIWarehouse.open_readonly(legacy_db) as legacy:
                    blocked_candidates = FastSQLDiscoveryAdapter(legacy).discover(
                        host_role="primary"
                    )
                self.assertFalse(
                    any(
                        candidate.target_ref == "skills/replay-skill/SKILL.md"
                        and candidate.attribution_status == "confirmed"
                        for candidate in blocked_candidates
                    ),
                    "untrusted legacy DWS must not promote the collector's skill failure",
                )

                before_tables = _snapshot_tables(legacy_db)
                self.assertGreater(len(before_tables["fact_scorer_judgement"]), 0)
                self.assertGreater(len(before_tables["fact_evolution_outcome"]), 0)
                self.assertGreater(len(before_tables["fact_outcome_event"]), 0)
                before_outcomes = _query_rows(
                    legacy_db,
                    "SELECT evaluation_state FROM fact_evolution_outcome",
                )
                before_judgements = _query_rows(
                    legacy_db,
                    "SELECT verdict, owner_review_status FROM fact_scorer_judgement",
                )
                self.assertIn("verified", {row["evaluation_state"] for row in before_outcomes})
                self.assertIn(
                    ("scored", "confirmed"),
                    {
                        (row["verdict"], row["owner_review_status"])
                        for row in before_judgements
                    },
                )

                collector_rows_before_rebuild = _query_rows(
                    legacy_db,
                    """SELECT session.external_session_id, tool.tool_call_natural_id,
                              tool.tool_name, tool.failure_category, tool.target_artifact,
                              tool.attribution_relation, tool.attributed_skill_slug
                       FROM fact_tool_event AS tool
                       JOIN fact_session AS session USING (session_sk)
                       WHERE session.external_session_id = ?
                         AND tool.is_error = 1""",
                    ("verified-execution-session",),
                )
                collector_script_rows = [
                    row for row in collector_rows_before_rebuild
                    if row["target_artifact"]
                    and row["target_artifact"].endswith("scripts/check.py")
                ]
                self.assertEqual(len(collector_script_rows), 1)
                self.assertEqual(
                    collector_script_rows[0]["attributed_skill_slug"],
                    "replay-skill",
                )
                self.assertTrue(
                    collector_script_rows[0]["target_artifact"].startswith("skills/replay-skill/")
                )

                rebuild_target = "replay-legacy-v1"
                rebuild_run_id = "run-replay-legacy"
                _run_rebuild_cli(
                    "--db", str(legacy_db), "--verify-only",
                    "--target-version", rebuild_target,
                )
                fixed_time = str(int(time.time() * 1000))
                legacy_apply = _run_rebuild_cli(
                    "--db", str(legacy_db), "--apply",
                    "--target-version", rebuild_target,
                    "--run-id", rebuild_run_id,
                    "--now-utc-ms", fixed_time,
                )
                self.assertEqual(legacy_apply["status"], "verified")
                legacy_verify = _run_rebuild_cli(
                    "--db", str(legacy_db), "--verify-only",
                    "--run-id", rebuild_run_id,
                )
                self.assertEqual(legacy_verify["status"], "verified")
                with RSIWarehouse.open_readonly(legacy_db) as legacy:
                    self.assertTrue(is_attribution_trusted_for_auto_heal(legacy.store))
                    self.assertEqual(
                        trusted_attribution_version(legacy.store),
                        rebuild_target,
                    )
                    rebuilt_rows = legacy.store.query_readonly(
                        """SELECT tool.attribution_relation, tool.attributed_skill_slug,
                                  tool.target_artifact
                           FROM fact_tool_event AS tool
                           JOIN fact_session AS session USING (session_sk)
                           WHERE session.external_session_id = ?
                             AND tool.is_error = 1""",
                        ("verified-execution-session",),
                    )[1]
                    rebuilt_script_rows = [
                        row for row in rebuilt_rows
                        if row["target_artifact"]
                        and row["target_artifact"].endswith("scripts/check.py")
                    ]
                    self.assertEqual(
                        rebuilt_script_rows,
                        [{
                            "attribution_relation": "direct_execution",
                            "attributed_skill_slug": "replay-skill",
                            "target_artifact": collector_script_rows[0]["target_artifact"],
                        }],
                    )
                    rebuilt_candidates = FastSQLDiscoveryAdapter(legacy).discover(
                        host_role="primary"
                    )
                    self.assertTrue(
                        any(
                            candidate.target_ref == "skills/replay-skill/SKILL.md"
                            and candidate.attribution_status == "confirmed"
                            for candidate in rebuilt_candidates
                        ),
                        "collector-ingested failure must be discoverable only after verified rebuild",
                    )
                legacy_repeat = _run_rebuild_cli(
                    "--db", str(legacy_db), "--apply",
                    "--target-version", rebuild_target,
                    "--run-id", rebuild_run_id,
                    "--now-utc-ms", fixed_time,
                )
                self.assertEqual(legacy_apply, legacy_repeat)
                _run_rebuild_cli(
                    "--db", str(legacy_db), "--rollback",
                    "--run-id", rebuild_run_id,
                )
                self.assertEqual(_snapshot_tables(legacy_db), before_tables)
                with RSIWarehouse.open_readonly(legacy_db) as legacy:
                    self.assertFalse(is_attribution_trusted_for_auto_heal(legacy.store))
                    self.assertIsNone(trusted_attribution_version(legacy.store))
                    self.assertIsNone(get_trusted_attribution_dws(legacy.store))
                    rolled_back_candidates = FastSQLDiscoveryAdapter(legacy).discover(
                        host_role="primary"
                    )
                self.assertFalse(
                    any(
                        candidate.target_ref == "skills/replay-skill/SKILL.md"
                        and candidate.attribution_status == "confirmed"
                        for candidate in rolled_back_candidates
                    ),
                    "rollback must restore the pre-rebuild fast-heal block",
                )

            _, python_peak_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            runtime_ms = round((time.perf_counter() - started) * 1000, 3)
            after_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            rss_scale = 1 if sys.platform == "darwin" else 1024
            rss_peak_delta_bytes = max(0, int(after_rss - before_rss) * rss_scale)

            baseline_started = time.perf_counter()
            baseline = _baseline_counterexample(root, counter_path)
            baseline_runtime_ms = round((time.perf_counter() - baseline_started) * 1000, 3)
            if baseline is None:
                before_counts = {
                    "skill_contract_false_executions": 1,
                    "skill_contract_attributable_failures": 64,
                    "method": "legacy_semantics_fallback_shallow_checkout",
                }
            else:
                legacy_contract = [
                    row for row in baseline["exposures"] if row["skill_slug"] == "skill-contract"
                ]
                before_counts = {
                    "skill_contract_false_executions": len(legacy_contract),
                    "skill_contract_attributable_failures": sum(
                        int(row["post_exposure_errors"]) for row in legacy_contract
                    ),
                    "method": "git_archive_594ab8c",
                }
                self.assertEqual(before_counts["skill_contract_false_executions"], 1)
                self.assertEqual(before_counts["skill_contract_attributable_failures"], 64)

            after_rows = _query_rows(
                primary_manifest.warehouse_path,
                """SELECT skill_slug, exposure_evidence_kind, attributable_error_count
                   FROM fact_skill_exposure""",
            )
            contract_after = [
                row for row in after_rows if row["skill_slug"] == "skill-contract"
            ]
            replay_after = [
                row for row in after_rows if row["skill_slug"] == "replay-skill"
            ]
            tool_after = _query_rows(
                primary_manifest.warehouse_path,
                """SELECT session.external_session_id, tool.attribution_relation,
                          tool.attributed_skill_slug, tool.is_error
                   FROM fact_tool_event AS tool
                   JOIN fact_session AS session USING (session_sk)""",
            )
            after_dispatch = [
                row for row in tool_after
                if row["external_session_id"] == "counterexample-session"
                and row["attribution_relation"] == "dispatch_runtime_anomaly"
            ]
            after_skill_failures = [
                row for row in tool_after
                if row["attributed_skill_slug"] == "replay-skill" and row["is_error"]
            ]
            self.assertEqual(len(contract_after), 1)
            self.assertEqual(contract_after[0]["exposure_evidence_kind"], "text_mention")
            self.assertEqual(contract_after[0]["attributable_error_count"], 0)
            self.assertEqual(len(after_dispatch), 14)
            self.assertTrue(all(row["attributed_skill_slug"] is None for row in after_dispatch))
            self.assertEqual(len(replay_after), 2)
            self.assertEqual(sum(row["attributable_error_count"] for row in replay_after), 1)
            self.assertEqual(len(after_skill_failures), 1)

            expected_labels: dict[tuple[str, ...], bool] = {
                ("tool", session_id, call_id): label
                for (session_id, call_id), label in _tool_ground_truth_labels().items()
            }
            expected_labels.update(
                {
                    ("exposure", session_id, skill_slug, evidence_kind): label
                    for (
                        session_id,
                        skill_slug,
                        evidence_kind,
                    ), label in _exposure_ground_truth_labels().items()
                }
            )
            actual_labels: dict[tuple[str, ...], bool] = {}
            for row in tool_rows:
                event_key = (
                    "tool",
                    str(row["external_session_id"]),
                    str(row["tool_call_natural_id"]).rsplit(":", 1)[-1],
                )
                self.assertNotIn(event_key, actual_labels)
                actual_labels[event_key] = bool(
                    row["is_error"]
                    and (
                        row["attributed_skill_slug"] is not None
                        or row["attribution_relation"] == "dispatch_runtime_anomaly"
                    )
                )
            for row in exposure_rows:
                event_key = (
                    "exposure",
                    str(row["external_session_id"]),
                    str(row["skill_slug"]),
                    str(row["exposure_evidence_kind"]),
                )
                self.assertNotIn(event_key, actual_labels)
                actual_labels[event_key] = int(row["attributable_error_count"]) > 0
            self.assertEqual(
                set(actual_labels),
                set(expected_labels),
                "every replayed warehouse tool and exposure row needs one ground-truth label",
            )
            confusion = {"TP": 0, "FP": 0, "TN": 0, "FN": 0}
            for event_key, expected_positive in expected_labels.items():
                actual_positive = actual_labels[event_key]
                if expected_positive and actual_positive:
                    confusion["TP"] += 1
                elif expected_positive:
                    confusion["FN"] += 1
                elif actual_positive:
                    confusion["FP"] += 1
                else:
                    confusion["TN"] += 1
            sample_size = len(expected_labels)
            expected_positive = sum(expected_labels.values())
            self.assertEqual(sample_size, 70)
            self.assertEqual(expected_positive, 16)
            self.assertEqual(sum(confusion.values()), sample_size)
            self.assertEqual(
                confusion,
                {"TP": 16, "FP": 0, "TN": 54, "FN": 0},
            )
            false_negative_percent = 100.0 * confusion["FN"] / expected_positive
            false_positive_percent = (
                100.0 * confusion["FP"] / (sample_size - expected_positive)
            )
            self.assertEqual(false_negative_percent, 0.0)
            self.assertEqual(false_positive_percent, 0.0)
            prior_formal_ids: set[str] = set()
            by_mode: dict[str, dict[str, Any]] = {}
            for mode in MODES:
                rescanned = set(discovery_scans[mode]) & prior_formal_ids
                delivered = set(mode_packets[mode]["formal_candidate_ids"])
                repeated_handoffs = delivered & prior_formal_ids
                suppressed = rescanned - repeated_handoffs
                mode_dedup_rate = (
                    100.0
                    if not rescanned
                    else 100.0 * len(suppressed) / len(rescanned)
                )
                by_mode[mode] = {
                    "sample_size": sample_size,
                    "confusion": dict(confusion),
                    "false_negative_percent": false_negative_percent,
                    "false_positive_percent": false_positive_percent,
                    "cross_cycle_dedup_percent": mode_dedup_rate,
                    "rescanned_prior_candidates": len(rescanned),
                    "duplicate_formal_handoffs": len(repeated_handoffs),
                }
                prior_formal_ids.update(delivered)
            self.assertEqual(set(by_mode), set(MODES))
            self.assertTrue(
                all(
                    item["false_negative_percent"] == 0.0
                    and item["false_positive_percent"] == 0.0
                    and item["cross_cycle_dedup_percent"] == 100.0
                    for item in by_mode.values()
                )
            )
            metrics = {
                "before": before_counts,
                "after": {
                    "skill_contract_false_executions": 0,
                    "skill_contract_attributable_failures": 0,
                    "dispatch_runtime_anomalies": len(after_dispatch),
                    "dispatch_anomaly_skill_accusations": 0,
                    "verified_script_failures": len(after_skill_failures),
                    "confusion": confusion,
                },
                "sample_sizes": {
                    "counterexample_errors": 64,
                    "genuine_and_adjacent_errors": 2,
                    "total_tool_errors": len(tool_rows),
                    "total_exposure_rows": len(exposure_rows),
                    "evaluated_rows": sample_size,
                    "expected_positive_rows": expected_positive,
                },
                "rates": {
                    "false_negative_percent": false_negative_percent,
                    "false_positive_percent": false_positive_percent,
                    "cross_cycle_dedup_percent": dedup_rate,
                    "duplicate_formal_handoffs": duplicate_deliveries,
                    "discovery_scan_occurrences": scan_occurrences,
                    "unique_discovered_candidates": len(scanned_ids),
                    "by_mode": by_mode,
                },
                "confusion_measurement_scope": (
                    "every tool/exposure row in the shared isolated warehouse, labeled per event"
                ),
                "cycles": mode_packets,
                "idle_action": idle_run["recommended_action"],
                "higher_due_actions": higher_due_actions,
                "cycle_entrypoints": cycle_entrypoint_metrics,
                "formal_evidence": formal_evidence_metrics,
                "entrypoints_invoked": entrypoints,
                "runtime_ms": {
                    "repaired_replay": runtime_ms,
                    "baseline_comparison": baseline_runtime_ms,
                },
                "memory_bytes": {
                    "python_peak_allocation": python_peak_bytes,
                    "process_peak_rss_delta": rss_peak_delta_bytes,
                },
                "network_blocked": True,
                "production_home_and_database_access": False,
            }
            print("RSI_ATTRIB_REPLAY_METRICS=" + json.dumps(metrics, sort_keys=True, separators=(",", ":")))
