"""Hermetic S0-1/S0-2/S0-3 runner contract tests."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest, default_source_config, load_host_manifest
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.models import CandidateRecord
from rsi_evolution.runner import _discover, _grey_zone_summary, _harvest, _resolve_source_files
from rsi_evolution.state_store import InMemoryStateStoreAdapter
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
            first = _run("run", "--mode", "daily", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(first.returncode, 0, first.stderr)
            payload = json.loads(first.stdout.splitlines()[0])
            self.assertGreaterEqual(payload["actionable_count"], 1)
            self.assertEqual(set(payload["source_coverage"]), set(SOURCE_KINDS))
            self.assertGreater(payload["source_coverage"]["pi_session"]["sessions_ingested"], 0)
            self.assertGreater(payload["source_coverage"]["pi_session"]["exposures_ingested"], 0)
            self.assertTrue(PrivacyGuard().audit_payload(payload).ok)
            packet = Path(raw) / "state" / "work-packets" / "latest-daily.json"
            self.assertEqual(packet.stat().st_mode & 0o777, 0o600)

            second = _run("run", "--mode", "daily", "--manifest", str(manifest_path), "--precheck", "--json")
            self.assertEqual(second.returncode, 2, second.stderr)
            second_payload = json.loads(second.stdout.splitlines()[0])
            self.assertEqual(second_payload["actionable_count"], 0)
            self.assertEqual(second.stdout.splitlines()[-1], "CINDY_PRECHECK_OK")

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
        self.assertEqual(len(state_store.list_candidates()), 5)
        self.assertIsNone(state_store.get_candidate("candidate-6"))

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
            self.assertIn("CINDY_PRECHECK_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
