"""Hermetic S0-1/S0-2/S0-3 runner contract tests."""

from __future__ import annotations

from dataclasses import replace
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest, default_source_config, load_host_manifest
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.discovery.base import candidate_from_discovery
from rsi_evolution.models import CandidateRecord
from rsi_evolution.runner import _discover, _grey_zone_summary, _harvest, _resolve_source_files, _run as run_packet, main as runner_main
from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import InMemoryStateStoreAdapter, SQLiteStateStoreAdapter
from rsi_warehouse import RSIWarehouse


def _initialize_warehouse(path: Path) -> None:
    with RSIWarehouse(path):
        pass


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "traces"


def _runner_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "rsi")
    return env


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", "-B", "-m", "rsi_evolution.runner", *args],
        cwd=REPO_ROOT,
        env=_runner_env(),
        text=True,
        capture_output=True,
    )


def _sources(trace_root: Path) -> dict[str, dict[str, object]]:
    configs: dict[str, dict[str, object]] = {
        kind: {"enabled": False, "paths": [], "max_files_per_run": 20}
        for kind in SOURCE_KINDS
    }
    for kind, filename in (
        ("pi_session", "pi.jsonl"),
        ("copilot_cli_session", "copilot_sample.jsonl"),
        ("claude_code_session", "claude.jsonl"),
        ("codex_session", "codex.jsonl"),
        ("info_flow_event", "info_flow_sample.jsonl"),
    ):
        configs[kind] = {"enabled": True, "paths": [str(trace_root / filename)], "max_files_per_run": 20}
    return configs


def _manifest(tmp: Path, *, with_fixtures: bool, host_role: str = "primary") -> Path:
    runtime = tmp / "runtime"
    runtime.mkdir()
    (runtime / "skills" / "demo-skill").mkdir(parents=True)
    (runtime / "skills" / "demo-skill" / "SKILL.md").write_text("# Demo skill\n", encoding="utf-8")
    trace_root = tmp / "traces"
    trace_root.mkdir()
    sources = _sources(trace_root) if with_fixtures else {
        kind: {"enabled": False, "paths": [], "max_files_per_run": 20} for kind in SOURCE_KINDS
    }
    if with_fixtures:
        for fixture in FIXTURE_ROOT.glob("*.jsonl"):
            shutil.copyfile(fixture, trace_root / fixture.name)
    manifest = bootstrap_host_manifest(
        host_role,
        device_id=f"test-{host_role}",
        runtime_root=runtime,
        state_root=tmp / "state",
        sources=sources,
        warehouse_initializer=_initialize_warehouse,
    )
    return manifest.state_root / "host-manifest.json"


class TestDeterministicRunner(unittest.TestCase):
    def test_scoped_real_skill_versions_backfill_and_idle_partition_preservation(self) -> None:
        from rsi_warehouse.collectors import PiCollectorAdapter

        for historical, tier, scope in (
            (False, "work", "work_quarantine"), (True, "work", "work_quarantine"),
            (False, "single_repo", "repo-local"), (True, "single_repo", "repo-local"),
        ):
            with self.subTest(historical=historical, tier=tier), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                manifest_path = _manifest(root, with_fixtures=False)
                manifest = load_host_manifest(manifest_path)
                trace = root / "traces" / "work.jsonl"
                rows = [
                    {"type": "session", "session_id": "work-session", "timestamp": "2026-12-13T01:00:00Z"},
                    {"type": "tool_call", "session_id": "work-session", "tool_call_id": "read-known",
                     "tool_name": "read", "arguments": {"path": "skills/demo-skill/SKILL.md"}, "timestamp": "2026-12-13T01:00:01Z"},
                    {"type": "tool_call", "session_id": "work-session", "tool_call_id": "read-unknown",
                     "tool_name": "read", "arguments": {"path": "skills/unregistered-skill/SKILL.md"}, "timestamp": "2026-12-13T01:00:02Z"},
                    {"type": "tool_call", "session_id": "work-session", "tool_call_id": "error",
                     "tool_name": "bash", "is_error": True, "exit_code": 1, "timestamp": "2026-12-13T01:00:03Z"},
                ]
                for row in rows:
                    row.update(privacy_tier=tier, scope_id=scope)
                trace.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
                if not historical:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    data["sources"]["pi_session"] = {"enabled": True, "paths": [str(trace)], "max_files_per_run": 20}
                    manifest_path.write_text(json.dumps(data), encoding="utf-8")
                    manifest = load_host_manifest(manifest_path)
                with RSIWarehouse(manifest.warehouse_path) as wh:
                    if historical:
                        wh.ingest([PiCollectorAdapter(known_public_skills=frozenset({"demo-skill"})).collect(
                            trace, device_id=manifest.device_id, now_utc_ms=1_800_000_000_000,
                        )])
                    _harvest(manifest, wh, None, 1_800_000_001_000)
                    _, daily = wh.store.query_readonly("SELECT * FROM dws_skill_daily")
                    self.assertTrue(daily)
                    self.assertTrue(all((row["privacy_tier"], row["scope_id"]) == (tier, scope) for row in daily))
                    self.assertGreaterEqual(daily[0]["error_count"] / daily[0]["exposure_count"], 0.1)
                    candidates = FastSQLDiscoveryAdapter(wh).discover()
                    self.assertTrue(any("skill-exposure" in item.imperative_rule for item in candidates))
                    _, versions = wh.store.query_readonly(
                        "SELECT * FROM dim_skill_version WHERE privacy_tier=?", (tier,),
                    )
                    import hashlib
                    digest = hashlib.sha256((manifest.runtime_root / "skills/demo-skill/SKILL.md").read_bytes()).hexdigest()
                    self.assertEqual([(row["skill_slug"], row["content_sha256"]) for row in versions], [("demo-skill", digest)])
                    _, unresolved = wh.store.query_readonly(
                        "SELECT skill_slug FROM fact_skill_exposure WHERE skill_version_sk IS NULL"
                    )
                    self.assertEqual([row["skill_slug"] for row in unresolved], ["unregistered-skill"])
                    with patch.object(wh.store, "refresh_dws_skill_daily", wraps=wh.store.refresh_dws_skill_daily) as refresh:
                        _harvest(manifest, wh, None, 1_800_000_002_000)
                    refresh.assert_not_called()
                    self.assertEqual(wh.store.query_readonly("SELECT * FROM dws_skill_daily")[1], daily)
                    self.assertEqual(wh.store.refresh_dws_skill_daily(event_dates=[], refreshed_at_utc_ms=1_800_000_003_000), 0)
                    self.assertEqual(wh.store.query_readonly("SELECT * FROM dws_skill_daily")[1], daily)
                    if not historical:
                        with trace.open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps({
                                "type": "message", "session_id": "work-session", "role": "assistant",
                                "content": "sanitized completion", "privacy_tier": tier, "scope_id": scope,
                                "timestamp": "2026-12-13T01:00:04Z",
                            }) + "\n")
                        with patch.object(wh.store, "refresh_dws_skill_daily", wraps=wh.store.refresh_dws_skill_daily) as refresh:
                            _harvest(manifest, wh, None, 1_800_000_004_000)
                        refresh.assert_not_called()
                        self.assertEqual(wh.store.query_readonly("SELECT * FROM dws_skill_daily")[1], daily)

    def test_daily_wake_matrix_respects_deployment_samples_deadlines_and_terminal_states(self) -> None:
        cases = [
            ("deployed", "awaiting_exposure", 0, "2099-01-01T00:00:00Z", False, 1, 0),
            ("deployed", "preliminary", 5, "2099-01-01T00:00:00Z", False, 1, 0),
            ("not_deployed", "awaiting_exposure", 5, "2099-01-01T00:00:00Z", False, 1, 0),
            ("deployed", "awaiting_exposure", 5, "2099-01-01T00:00:00Z", True, 1, 1),
            ("deployed", "preliminary", 5, "2020-01-01T00:00:00Z", True, 1, 0),
            *[("deployed", state, 5, "2020-01-01T00:00:00Z", False, 0, 0)
              for state in ("verified", "inconclusive", "no_action")],
        ]
        with tempfile.TemporaryDirectory() as raw:
            manifest = load_host_manifest(_manifest(Path(raw), with_fixtures=False))
            for deployment, evaluation, samples, deadline, wake, open_count, ready in cases:
                entry = SimpleNamespace(
                    deployment_state=deployment, evaluation_state=evaluation, observed_samples=samples,
                    min_verification_samples=5, trial_deadline=deadline,
                )
                with self.subTest(state=(deployment, evaluation, samples)), patch(
                    "rsi_evolution.runner.SQLiteStateStoreAdapter.list_outcomes", return_value=[entry],
                ):
                    packet = run_packet(manifest, "daily", None)
                self.assertEqual(packet["recommended_action"], "wake_agent" if wake else "skip_idle")
                self.assertEqual(packet["ledger_reconciliation"]["open_count"], open_count)
                self.assertEqual(packet["ledger_reconciliation"]["ready_for_verification"], ready)
                for coverage in packet["source_coverage"].values():
                    self.assertEqual(coverage["error_codes"], [])
                    self.assertIs(coverage["coverage_attention"], False)

    def test_coverage_distinguishes_normal_no_skill_chat_shell_and_partial_source(self) -> None:
        for kind in ("chat", "shell", "partial"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                manifest_path = _manifest(root, with_fixtures=False)
                trace = root / "traces" / ("cindy-main.db" if kind == "partial" else "pi.jsonl")
                if kind == "partial":
                    trace.write_bytes(b"not sqlite")
                else:
                    rows = [{"type": "session", "session_id": "normal", "timestamp": "2026-12-13T01:00:00Z"}]
                    if kind == "chat":
                        rows.append({"type": "message", "session_id": "normal", "role": "user", "content": "sanitized question"})
                    trace.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
                source_kind = "cindy_session" if kind == "partial" else "pi_session"
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                data["sources"][source_kind] = {"enabled": True, "paths": [str(trace)], "max_files_per_run": 20}
                manifest_path.write_text(json.dumps(data), encoding="utf-8")
                packet = run_packet(load_host_manifest(manifest_path), "fast-heal", None)
                self.assertEqual(packet["source_coverage"][source_kind]["coverage_attention"], kind != "chat")
                self.assertEqual(packet["recommended_action"], "skip_idle" if kind == "chat" else "coverage_attention")

    def test_argument_errors_are_private_json_exit_one_without_stderr(self) -> None:
        for args in (
            ("run", "--mode", "private-argument-marker"),
            ("run", "--mode", "daily", "--private-argument-marker"),
            ("run", "--mode", "daily", "--max-files-per-source", "private-argument-marker"),
            ("private-argument-marker",),
        ):
            result = _run(*args)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, "")
            self.assertEqual(json.loads(result.stdout), {"status": "error", "error_code": "invalid_arguments"})
            self.assertNotIn("private-argument-marker", result.stdout)

    def test_new_date_and_host_have_new_occurrences_but_terminal_same_window_is_idle(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest = load_host_manifest(_manifest(Path(raw), with_fixtures=False))
            with RSIWarehouse(manifest.warehouse_path) as wh:
                def ingest(index: int, day: int, host: str = "pi") -> None:
                    from rsi_warehouse.collectors import CindyCollectorAdapter, PiCollectorAdapter
                    at = 1_797_120_000_000 + day * 86_400_000
                    trace = Path(raw) / f"window-{index}.jsonl"
                    rows = [
                        {"type": "session", "session_id": f"session-{index}", "timestamp": at},
                        {"type": "tool_call", "session_id": f"session-{index}", "tool_call_id": f"call-{index}",
                         "tool_name": "bash", "is_error": True, "timestamp": at},
                    ]
                    if index == 1:
                        rows.append({
                            "type": "message", "session_id": f"session-{index}", "role": "assistant",
                            "content": "sanitized completion after an idle date", "timestamp": at + 2 * 86_400_000,
                        })
                    trace.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
                    adapter = PiCollectorAdapter() if host == "pi" else CindyCollectorAdapter()
                    wh.ingest([adapter.collect(trace, device_id=manifest.device_id, now_utc_ms=at)])

                ingest(1, 0)
                windows = wh.run_query("session_grain_summary", level="L1")["rows"]
                self.assertEqual(len(windows), 3)
                self.assertEqual(sum(row["session_days"] for row in windows), 3)
                self.assertEqual(sum(row["tool_events"] for row in windows), 1)
                first = FastSQLDiscoveryAdapter(wh).discover()
                self.assertEqual(len(first), 1)
                for status in ("rejected", "expired", "promoted_to_outcome"):
                    state = InMemoryStateStoreAdapter()
                    terminal = replace(
                        first[0], status=status,
                        evidence_bundle_id="bundle" if status == "promoted_to_outcome" else None,
                        scorer_result={
                            "scorerSlug": "test", "verdict": "scored", "score": 1.0,
                            "passingScore": 0.5, "passed": True, "label": "pass",
                        } if status == "promoted_to_outcome" else None,
                    )
                    state.save_candidate(terminal)
                    self.assertEqual(_discover(wh, host_role="primary", state_store=state), ([], 0))
                state = InMemoryStateStoreAdapter()
                state.save_candidate(replace(first[0], status="rejected"))
                ingest(2, 1)
                next_window, count = _discover(wh, host_role="primary", state_store=state)
                self.assertEqual(count, 1)
                self.assertNotEqual(next_window[0]["candidateId"], first[0].candidate_id)
                self.assertEqual(_discover(wh, host_role="primary", state_store=state), ([], 0))
                ingest(3, 1, "cindy")
                self.assertEqual(_discover(wh, host_role="primary", state_store=state)[1], 1)

    def test_missing_production_db_fails_closed_without_creating_a_db(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            manifest_path = _manifest(tmp, with_fixtures=False)
            manifest = load_host_manifest(manifest_path)
            manifest.warehouse_path.unlink()
            result = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("CINDY_PRECHECK_OK", result.stdout)
            self.assertFalse(manifest.warehouse_path.exists())

    def test_bootstrap_is_private_and_identity_is_stable(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            manifest_path = _manifest(tmp, with_fixtures=False)
            manifest = load_host_manifest(manifest_path)
            self.assertEqual(manifest_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(manifest.warehouse_path.stat().st_mode & 0o777, 0o600)
            identity = manifest.warehouse_identity_sha256
            loaded_again = load_host_manifest(manifest_path)
            self.assertEqual(identity, loaded_again.warehouse_identity_sha256)

    def test_idle_precheck_is_zero_token_and_has_all_coverage_rows(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest_path = _manifest(Path(raw), with_fixtures=False)
            result = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(result.returncode, 2, result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[-1], "CINDY_PRECHECK_OK")
            payload = json.loads(lines[0])
            self.assertEqual(payload["actionable_count"], 0)
            self.assertEqual(set(payload["source_coverage"]), set(SOURCE_KINDS))
            self.assertTrue(PrivacyGuard().audit_payload(payload).ok)

    def test_incremental_harvest_discovery_packet_and_idempotent_second_precheck(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest_path = _manifest(Path(raw), with_fixtures=True)
            first = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(first.returncode, 0, first.stderr)
            payload = json.loads(first.stdout.splitlines()[0])
            self.assertGreaterEqual(payload["actionable_count"], 1)
            self.assertEqual(set(payload["source_coverage"]), set(SOURCE_KINDS))
            self.assertGreater(payload["source_coverage"]["pi_session"]["sessions_ingested"], 0)
            self.assertGreater(payload["source_coverage"]["pi_session"]["exposures_ingested"], 0)
            self.assertTrue(PrivacyGuard().audit_payload(payload).ok)
            self.assertEqual(payload["handoff"]["status"], "preview")
            self.assertTrue(payload["handoff"]["batch_id"])
            packet = Path(raw) / "state" / "work-packets" / "latest-fast-heal-precheck.json"
            self.assertEqual(packet.stat().st_mode & 0o777, 0o600)

            second = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(second.returncode, 0, second.stderr)
            second_payload = json.loads(second.stdout.splitlines()[0])
            self.assertEqual(second_payload["actionable_candidates"], payload["actionable_candidates"])
            self.assertEqual(second_payload["handoff"], payload["handoff"])
            self.assertEqual(second.stdout.splitlines()[-1], "CINDY_PRECHECK_OK")

    def test_daily_first_claims_unreserved_workflow_incident_once(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manifest_path = _manifest(root, with_fixtures=False)
            source = root / "traces" / "workflow.jsonl"
            source.write_text("".join(json.dumps({
                "event": "STARTUP_FAILURE", "event_id": f"test-ci-startup-{index}", "channel": "pr_review",
                "timestamp": f"2026-12-13T01:00:0{index}Z", "goal_id": "test-goal",
                "task_id": "test-task", "pr_id": "test-pr", "head_sha": "a" * 40,
                "conclusion": "startup_failure", "jobs": 0, "privacy_tier": "work",
                "scope_id": "work_quarantine",
            }) + "\n" for index in range(2)), encoding="utf-8")
            config = json.loads(manifest_path.read_text(encoding="utf-8"))
            config["sources"]["info_flow_event"] = {
                "enabled": True, "paths": [str(source)], "max_files_per_run": 10,
            }
            manifest_path.write_text(json.dumps(config), encoding="utf-8")
            manifest = load_host_manifest(manifest_path)

            daily = run_packet(manifest, "daily", None)
            self.assertEqual(len(daily["actionable_candidates"]), 1)
            candidate = daily["actionable_candidates"][0]
            self.assertEqual(candidate["attributionStatus"], "dispatch_runtime_anomaly")
            self.assertEqual(candidate["ownerCycle"], "daily")
            self.assertEqual(daily["handoff"]["candidate_ids"], [candidate["candidateId"]])

            fast_heal = run_packet(manifest, "fast-heal", None)
            self.assertEqual(fast_heal["handoff"]["claimed_candidate_ids"], [])
            with RSIWarehouse(manifest.warehouse_path) as warehouse:
                state = SQLiteStateStoreAdapter(warehouse.store)
                self.assertEqual([item.candidate_id for item in state.list_candidates()], [candidate["candidateId"]])
                self.assertEqual(state.candidate_handoff_cycles(candidate["candidateId"]), ("daily",))

    def test_real_cli_promotes_and_persists_candidate_evidence_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manifest_path = _manifest(root, with_fixtures=False)
            manifest = load_host_manifest(manifest_path)
            trace = root / "traces" / "confirmed.jsonl"
            rows = [
                {
                    "type": "session",
                    "session_id": "real-evidence-session",
                    "timestamp": "2026-12-13T01:00:00Z",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                },
                {
                    "type": "message",
                    "session_id": "real-evidence-session",
                    "role": "user",
                    "content": "Please improve validation failures with clear actionable guidance.",
                    "timestamp": "2026-12-13T01:00:01Z",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                },
                {
                    "type": "tool_call",
                    "session_id": "real-evidence-session",
                    "tool_call_id": "read-demo-skill",
                    "tool_name": "read",
                    "arguments": {"path": "skills/demo-skill/SKILL.md"},
                    "timestamp": "2026-12-13T01:00:02Z",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                },
            ]
            trace.write_text(
                "".join(json.dumps(row) + "\n" for row in rows),
                encoding="utf-8",
            )
            config = json.loads(manifest_path.read_text(encoding="utf-8"))
            config["sources"]["pi_session"] = {
                "enabled": True,
                "paths": [str(trace)],
                "max_files_per_run": 10,
            }
            manifest_path.write_text(json.dumps(config), encoding="utf-8")
            manifest = load_host_manifest(manifest_path)
            with RSIWarehouse(manifest.warehouse_path) as warehouse:
                _harvest(manifest, warehouse, None, 1_800_000_001_000)
                _, session_rows = warehouse.store.query_readonly(
                    "SELECT session_sk FROM fact_session WHERE external_session_id = ?",
                    ("real-evidence-session",),
                )
            self.assertEqual(len(session_rows), 1)
            event_ref = "event-" + hashlib.sha256(
                f"obs-session-{session_rows[0]['session_sk']}".encode("utf-8")
            ).hexdigest()[:16]
            candidate = candidate_from_discovery(
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                privacy_tier="public",
                scope_id="global_public",
                target_ref="skills/demo-skill/SKILL.md",
                imperative_rule="Review the confirmed local validation failure.",
                natural_key={"event": "real-cli-evidence"},
                attribution_status="confirmed",
                confidence="high",
                owner_cycle="fast_heal",
                evidence_summary={
                    "sampleSize": 1,
                    "denominator": 1,
                    "errorEventCount": 1,
                    "eventRefs": [event_ref],
                },
            )

            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch(
                "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
                return_value=(candidate,),
            ), redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = runner_main([
                    "run",
                    "--mode",
                    "fast-heal",
                    "--manifest",
                    str(manifest_path),
                    "--json",
                ])
            self.assertEqual(exit_code, 0, stderr.getvalue())
            packet = json.loads(stdout.getvalue().splitlines()[0])
            self.assertEqual(packet["candidate_evidence"][0]["status"], "scored_ready")
            bundle_id = packet["candidate_evidence"][0]["evidence_bundle_id"]
            self.assertTrue(bundle_id)
            self.assertEqual(packet["handoff"]["status"], "confirmed")

            with RSIWarehouse(manifest.warehouse_path) as warehouse:
                state = SQLiteStateStoreAdapter(warehouse.store)
                stored = state.get_candidate(candidate.candidate_id)
                self.assertEqual(stored.status, "scored_ready")
                self.assertEqual(stored.evidence_bundle_id, bundle_id)
                _, bundles = warehouse.store.query_readonly(
                    "SELECT evidence_bundle_id, scorable FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                    (bundle_id,),
                )
                _, fact_candidates = warehouse.store.query_readonly(
                    "SELECT evidence_bundle_id FROM fact_candidate WHERE candidate_id = ?",
                    (candidate.candidate_id,),
                )
                self.assertEqual(bundles, [{"evidence_bundle_id": bundle_id, "scorable": 1}])
                self.assertEqual(
                    fact_candidates,
                    [{"evidence_bundle_id": bundle_id}],
                )
                outcome = EvolutionStateMachine(state).create_outcome(
                    candidate.candidate_id,
                    "outcome-real-cli-evidence",
                    occurred_at_utc_ms=1_800_000_002_000,
                )
                self.assertEqual(outcome.evidence_bundle_id, bundle_id)

    def test_self_generated_session_is_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            manifest_path = _manifest(tmp, with_fixtures=False)
            self_generated = tmp / "self.jsonl"
            self_generated.write_text('{"title":"RSI v2 · deterministic run"}\n', encoding="utf-8")
            manifest = load_host_manifest(manifest_path)
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            data["sources"]["pi_session"] = {"enabled": True, "paths": [str(self_generated)], "max_files_per_run": 20}
            from rsi_evolution.runner import _write_private_json
            _write_private_json(manifest_path, data)
            result = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(result.returncode, 2, result.stderr)
            payload = json.loads(result.stdout.splitlines()[0])
            self.assertEqual(payload["source_coverage"]["pi_session"]["files_discovered"], 0)

    def test_source_scoping_never_double_ingests_pi_as_cindy(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            app_support = home / "Library" / "Application Support" / "CindyGlobal"
            pi_sessions = app_support / "pi-agent-home" / "sessions"
            pi_sessions.mkdir(parents=True)
            (pi_sessions / "pi.jsonl").write_text('{"title":"not Cindy"}\n', encoding="utf-8")
            cindy_db = app_support / "cindy-main.db"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.execute("CREATE TABLE marker (value TEXT)")
                conn.execute("INSERT INTO marker VALUES (?)", ("RSI v2 · self text",))
                conn.commit()
            finally:
                conn.close()
            (app_support / "Falcon").mkdir()
            (app_support / "Falcon" / "cindy-falcon.db").write_bytes(b"not a source for Cindy")
            files = _resolve_source_files("cindy_session", [str(app_support)], ("RSI v2 ·",), 20)
            self.assertEqual(files, [cindy_db.resolve()])
            explicit_jsonl = home / "cindy-trace.jsonl"
            explicit_jsonl.write_text('{"role":"assistant","content":"RSI v2 · in tool output"}\n', encoding="utf-8")
            self.assertEqual(
                _resolve_source_files("cindy_session", [str(explicit_jsonl)], ("RSI v2 ·",), 20),
                [explicit_jsonl.resolve()],
            )
            self.assertEqual(
                default_source_config("primary", home)["cindy_session"]["paths"],
                [str(app_support)],
            )

    def test_shared_sqlite_sources_are_not_marker_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            falcon = root / "falcon.sqlite"
            conn = sqlite3.connect(falcon)
            try:
                conn.execute("CREATE TABLE questions (id TEXT, prompt TEXT)")
                conn.execute("INSERT INTO questions VALUES (?, ?)", ("q1", "RSI v2 · ordinary historical row"))
                conn.commit()
            finally:
                conn.close()
            files = _resolve_source_files("falcon_jev", [str(falcon)], ("RSI v2 ·",), 20)
            self.assertEqual(files, [falcon.resolve()])
            copilot_root = root / "copilot"
            copilot_root.mkdir()
            copilot_db = copilot_root / "copilot.db"
            copilot_db.write_bytes(b"SQLite placeholder")
            copilot_jsonl = copilot_root / "copilot.jsonl"
            copilot_jsonl.write_text('{"role":"assistant","content":"ordinary"}\n', encoding="utf-8")
            self.assertEqual(
                set(_resolve_source_files("copilot_cli_session", [str(copilot_root)], (), 20)),
                {copilot_db.resolve(), copilot_jsonl.resolve()},
            )

    def test_auxiliary_device_is_not_auto_registered_as_primary(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest_path = _manifest(Path(raw), with_fixtures=False, host_role="auxiliary")
            result = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(result.returncode, 2, result.stderr)
            manifest = load_host_manifest(manifest_path)
            with RSIWarehouse.open_readonly(manifest.warehouse_path) as wh:
                _, rows = wh.store.query_readonly(
                    "SELECT host_role FROM dim_device WHERE device_id = ?", (manifest.device_id,)
                )
            self.assertEqual(rows[0]["host_role"], "auxiliary")

    def test_skill_versions_and_daily_dws_are_live_after_harvest(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest_path = _manifest(Path(raw), with_fixtures=True)
            first = _run("run", "--mode", "daily", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(first.returncode, 0, first.stderr)
            manifest = load_host_manifest(manifest_path)
            with RSIWarehouse.open_readonly(manifest.warehouse_path) as wh:
                _, versions = wh.store.query_readonly(
                    "SELECT skill_slug, content_sha256 FROM dim_skill_version WHERE skill_slug = 'demo-skill'"
                )
                _, daily = wh.store.query_readonly("SELECT * FROM dws_skill_daily")
                _, coverage = wh.store.query_readonly(
                    "SELECT source_kind FROM dws_collection_coverage_daily WHERE device_id = ?",
                    (manifest.device_id,),
                )
            self.assertEqual(len(versions), 1)
            self.assertEqual({row["source_kind"] for row in coverage}, set(SOURCE_KINDS))

            self.assertGreaterEqual(len(daily), 1)
            self.assertTrue(any(row["skill_version_sk"] is not None for row in daily))

    def test_idle_same_day_harvest_preserves_complete_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest = load_host_manifest(_manifest(Path(raw), with_fixtures=True))
            with RSIWarehouse(manifest.warehouse_path) as wh:
                now_ms = 1_800_000_000_000
                first, _ = _harvest(manifest, wh, None, now_ms)
                second, _ = _harvest(manifest, wh, None, now_ms + 1_000)
                self.assertEqual(first["pi_session"]["status"], "enabled")
                self.assertEqual(second["pi_session"]["errors"], [])
                self.assertEqual(second["pi_session"]["sessions_ingested"], 0)
                self.assertEqual(second["pi_session"]["exposures_ingested"], 0)
                self.assertEqual(second["pi_session"]["status"], "enabled")
                _, rows = wh.store.query_readonly(
                    "SELECT coverage_status FROM dws_collection_coverage_daily "
                    "WHERE device_id = ? AND source_kind = 'pi_session'",
                    (manifest.device_id,),
                )
                self.assertEqual([row["coverage_status"] for row in rows], ["complete"])

    def test_harvest_syncs_tuning_and_registers_enabled_source_expectations(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            manifest = load_host_manifest(_manifest(Path(raw), with_fixtures=True))
            with RSIWarehouse(manifest.warehouse_path) as wh:
                _harvest(manifest, wh, None, 1_800_000_000_000)
                _, tuning = wh.store.query_readonly("SELECT * FROM ods_tuning_config")
                _, expected = wh.store.query_readonly(
                    "SELECT * FROM dim_coverage_expectation WHERE device_id = ?", (manifest.device_id,),
                )
            self.assertTrue(tuning)
            self.assertEqual(
                {row["source_kind"] for row in expected},
                {kind for kind, config in manifest.sources.items() if config["enabled"]},
            )
            self.assertTrue(all(
                row["privacy_tier"] == "public" and row["scope_id"] == "global_public"
                and row["is_required"] == 1 for row in expected
            ))

    def test_sixth_candidate_is_not_stranded_in_existing_ids(self) -> None:
        def candidate(index: int) -> CandidateRecord:
            return CandidateRecord(
                candidate_id=f"candidate-{index}",
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                scope_id="global_public",
                target_kind="public_skill",
                target_ref=f"skills/skill-{index}/SKILL.md",
                action_scope="in_skill_autonomous",
                privacy_tier="public",
                requires_owner=False,
                imperative_rule="Keep this deterministic rule",
                status="discovered",
                created_at_utc_ms=1,
            )

        candidates = [candidate(index) for index in range(1, 7)]
        state_store = InMemoryStateStoreAdapter()
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter") as adapter_type:
            adapter_type.return_value.discover.return_value = candidates
            actionable, count = _discover(
                object(), host_role="primary", state_store=state_store, max_items=5
            )
        self.assertEqual(count, 6)
        self.assertEqual(len(actionable), 5)
        self.assertEqual(len(state_store.list_candidates()), 6)
        self.assertIsNotNone(state_store.get_candidate("candidate-6"))
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter") as adapter_type:
            adapter_type.return_value.discover.return_value = candidates
            next_batch, _ = _discover(
                object(), host_role="primary", state_store=state_store, max_items=5
            )
        self.assertEqual([item["candidateId"] for item in next_batch], ["candidate-6"])

    def test_grey_zone_summary_reads_recurrence_count_and_fixed_band(self) -> None:
        class FakeWarehouse:
            def run_query(self, *args: object, **kwargs: object) -> dict[str, object]:
                return {"rows": ({"recurrence_count": 7, "jev_band": "wrong"},)}

        summary = _grey_zone_summary(FakeWarehouse())
        self.assertEqual(summary["top"], [{"jev_band": "grey_zone", "count": 7}])

    def test_host_manifest_has_no_upward_or_circular_imports(self) -> None:
        source = (REPO_ROOT / "packages" / "rsi" / "rsi_control" / "host_manifest.py").read_text(encoding="utf-8")
        self.assertNotIn("rsi_warehouse", source)
        self.assertNotIn("rsi_evolution", source)

    def test_automation_hooks_only_accept_success(self) -> None:
        config = json.loads((REPO_ROOT / "rsi" / "config" / "automations.json").read_text(encoding="utf-8"))
        self.assertEqual(len(config), 4)
        self.assertTrue(all(item["preRunHook"]["expectedExitCodes"] == [0] for item in config))

    def test_overlapping_runner_coalesces_with_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            manifest_path = _manifest(tmp, with_fixtures=False)
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_data["sources"]["pi_session"] = {
                "enabled": True,
                "paths": [str(tmp / "not-present.jsonl")],
                "max_files_per_run": 1,
            }
            manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
            manifest = load_host_manifest(manifest_path)
            lock_path = manifest.state_root / "runner.lock"
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = _run("run", "--mode", "fast-heal", "--manifest", str(manifest_path), "--precheck", "--json")
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            self.assertEqual(result.returncode, 2)
            payload = json.loads(result.stdout.splitlines()[0])
            self.assertEqual(payload["status"], "coalesced_lease_busy")
            self.assertEqual(payload["source_diagnostics"]["sources"]["handoff"]["status"], "not_configured")
            self.assertEqual(payload["source_diagnostics"]["sources"]["ci"]["status"], "not_configured")
            self.assertEqual(payload["source_diagnostics"]["sources"]["pi_session"]["status"], "busy_lock")
            self.assertIn("CINDY_PRECHECK_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
