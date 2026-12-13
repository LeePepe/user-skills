from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.cross_host_cli import (
    SCHEMA_VERSION,
    CrossHostPrivacyDeniedError,
    PrimaryCrossHostReader,
    SubprocessCrossHostQueryAdapter,
    _coverage_from_response,
    main,
)
from rsi_warehouse.warehouse import RSIWarehouse


class CrossHostCLITest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # macOS exposes tempfile paths through the /var symlink.  The public
        # CLI deliberately rejects symlinked parents, so use the canonical path
        # for ordinary fixtures and reserve lexical symlinks for rejection tests.
        self.root = Path(self.tmp.name).resolve()
        self.db = self.root / "warehouse.db"
        self.manifest = self.root / "host-manifest.json"
        with RSIWarehouse(self.db) as warehouse:
            conn = warehouse.store._conn
            conn.execute(
                "INSERT INTO dim_device (device_id, host_role, created_at_utc_ms, updated_at_utc_ms) "
                "VALUES ('aux-device', 'auxiliary', 1797150000000, 1797150000000)"
            )
            conn.execute(
                "INSERT INTO ods_warehouse_clock (clock_id, as_of_utc_ms, as_of_date_cst, updated_at_utc_ms) "
                "VALUES (1, 1797150000000, '2026-12-13', 1797150000000)"
            )
            for tier, scope, status in (
                ("public", "global_public", "complete"),
                ("work", "aux-work", "complete"),
            ):
                conn.execute(
                    """
                    INSERT INTO dws_collection_coverage_daily
                      (event_date_cst, device_id, source_kind, privacy_tier, scope_id,
                       coverage_status, files_expected, files_ingested,
                       last_ingested_at_utc_ms, refreshed_at_utc_ms)
                    VALUES ('2026-12-13', 'aux-device', 'pi_session', ?, ?, ?, 1, 1, ?, ?)
                    """,
                    (tier, scope, status, 1797150000000, 1797150000000),
                )
        self.manifest.write_text(
            json.dumps(
                {
                    "warehouse_path": str(self.db),
                    "runtime_sha": "runtime-test",
                    "warehouse_identity_sha256": hashlib.sha256(self.db.read_bytes()).hexdigest(),
                    "host_role": "auxiliary",
                }
            ),
            encoding="utf-8",
        )
        self.prefix = [sys.executable, "-B", "-m", "rsi_evolution.cross_host_cli"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _command(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                *self.prefix,
                "serve-public-summary",
                "--warehouse",
                str(self.db),
                "--manifest",
                str(self.manifest),
                *extra,
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[3] / "packages" / "rsi")},
        )

    def test_public_l0_and_l1_are_fixed_envelopes_and_exclude_work(self) -> None:
        expected_keys = {
            "schema_version",
            "ok",
            "host_role",
            "runtime_sha",
            "warehouse_identity_sha256",
            "as_of_utc_ms",
            "coverage",
            "view_name",
            "level",
            "generation_id",
            "rows",
        }
        for level in ("L0", "L1"):
            completed = self._command(
                "--view",
                "dws_collection_coverage_daily",
                "--level",
                level,
                "--privacy-tier",
                "public",
                "--scope-id",
                "global_public",
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            payload = json.loads(completed.stdout)
            if level == "L0":
                self.assertEqual(set(payload), expected_keys | {"summary"})
                self.assertEqual(payload["summary"]["headline"].startswith("[dws_collection_coverage_daily]"), True)
                self.assertEqual(payload["summary"]["metrics"]["row_count"], 1)
                self.assertEqual(payload["summary"]["row_count"], 1)
                self.assertEqual(payload["summary"]["freshness_status"], "ok")
                self.assertEqual(payload["rows"], [])
            else:
                self.assertEqual(set(payload), expected_keys)
            self.assertEqual(payload["schema_version"], SCHEMA_VERSION)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["host_role"], "auxiliary")
            self.assertEqual(payload["runtime_sha"], "runtime-test")
            self.assertEqual(payload["warehouse_identity_sha256"], hashlib.sha256(self.db.read_bytes()).hexdigest())
            self.assertEqual(payload["as_of_utc_ms"], 1797150000000)
            self.assertEqual(payload["coverage"], "complete")
            self.assertEqual(payload["view_name"], "dws_collection_coverage_daily")
            self.assertEqual(payload["level"], level)
            self.assertTrue(all(row.get("privacy_tier") == "public" for row in payload["rows"]))
            self.assertTrue(all(row.get("scope_id") == "global_public" for row in payload["rows"]))
            self.assertFalse(any(row.get("privacy_tier") == "work" for row in payload["rows"]))
            self.assertTrue(PrivacyGuard().audit_payload(payload).ok)

        reader = PrimaryCrossHostReader(
            SubprocessCrossHostQueryAdapter(
                self.prefix,
                warehouse_path=self.db,
                manifest_path=self.manifest,
            )
        )
        l0 = reader.query("dws_collection_coverage_daily", level="L0")
        self.assertEqual(l0["rows"], [])
        self.assertEqual(l0["summary"]["row_count"], 1)

    def test_l0_empty_result_is_not_reported_as_complete(self) -> None:
        completed = self._command(
            "--view",
            "dws_collection_coverage_daily",
            "--level",
            "L0",
            "--filters-json",
            '{"event_date_cst":"2099-01-01"}',
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["rows"], [])
        self.assertEqual(payload["coverage"], "empty")
        self.assertEqual(payload["summary"]["row_count"], 0)
        self.assertEqual(payload["summary"]["freshness_status"], "empty")
        self.assertTrue(PrivacyGuard().audit_payload(payload).ok)

    def test_row_level_coverage_is_honest_at_l0_and_l1(self) -> None:
        for statuses, expected, freshness in (
            (("missing", "missing"), "unavailable", "missing_coverage"),
            (("stale", "stale"), "stale", "stale"),
            (("complete", "missing"), "partial", "partial"),
            (("complete", "stale"), "partial", "partial"),
            (("partial", "partial"), "partial", "partial"),
        ):
            with self.subTest(statuses=statuses):
                with RSIWarehouse(self.db) as warehouse:
                    for kind, status in zip(("pi_session", "codex_session"), statuses):
                        warehouse.store.upsert_coverage_daily(
                            "2026-12-13", "aux-device", kind, "public", "global_public", status,
                            refreshed_at_utc_ms=1797150000000,
                        )
                manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
                manifest["warehouse_identity_sha256"] = hashlib.sha256(self.db.read_bytes()).hexdigest()
                self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
                with RSIWarehouse.open_readonly(self.db) as warehouse:
                    for level in ("L0", "L1"):
                        result = warehouse.run_query(
                            "dws_collection_coverage_daily", level=level,
                            filters={"privacy_tier": "public", "scope_id": "global_public"},
                        )
                        self.assertEqual(result["freshness_status"], freshness)
                        completed = self._command("--view", "dws_collection_coverage_daily", "--level", level)
                        self.assertEqual(completed.returncode, 0, completed.stderr)
                        self.assertEqual(json.loads(completed.stdout)["coverage"], expected)

    def test_unobserved_rule_insufficient_coverage_is_not_complete(self) -> None:
        with RSIWarehouse(self.db) as warehouse:
            warehouse.store.upsert_rule(
                "rule-synthetic", "demo-skill", "soft_guideline", "public", "global_public",
                introduced_at_utc_ms=1797150000000, updated_at_utc_ms=1797150000000,
            )
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        manifest["warehouse_identity_sha256"] = hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        for level in ("L0", "L1"):
            completed = self._command("--view", "v_ads_unobserved_rule_refs_30d", "--level", level)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["coverage"], "unavailable")
            if level == "L0":
                self.assertEqual(payload["summary"]["freshness_status"], "missing_coverage")
            else:
                self.assertEqual(payload["rows"][0]["coverage_status"], "unknown_insufficient_coverage")

    def test_coverage_checks_nested_summary_and_both_row_signal_columns(self) -> None:
        for column in ("coverage_status", "coverage_state"):
            for status, expected in (
                ("missing", "unavailable"), ("missing_coverage", "unavailable"),
                ("unknown_insufficient_coverage", "unavailable"), ("unavailable", "unavailable"),
                ("stale", "stale"), ("partial", "partial"), ("complete_30d", "complete"),
            ):
                with self.subTest(column=column, status=status):
                    self.assertEqual(_coverage_from_response(
                        {"freshness_status": "ok", "row_count": 1}, [{column: status}],
                    ), expected)
        self.assertEqual(_coverage_from_response(
            {"summary": {"freshness_status": "stale", "row_count": 1}}, [],
        ), "stale")
        self.assertEqual(_coverage_from_response(
            {"summary": {"freshness_status": "missing_coverage", "row_count": 1}}, [],
        ), "unavailable")
        self.assertEqual(_coverage_from_response(
            {"freshness_status": "ok", "row_count": 2},
            [{"coverage_status": "complete"}, {"coverage_state": "missing_coverage"}],
        ), "partial")

    def test_exit_zero_error_reasons_are_scrubbed_before_raising(self) -> None:
        raw_path = "/" + "Users/synthetic-owner/private/secret.db"
        for code, error_type in (("privacy_denied", CrossHostPrivacyDeniedError), ("command_error", RuntimeError)):
            with self.subTest(code=code):
                adapter = SubprocessCrossHostQueryAdapter(
                    self.prefix, warehouse_path=self.db, manifest_path=self.manifest,
                    runner=lambda *args, **kwargs: subprocess.CompletedProcess(
                        args[0], 0, stdout=json.dumps({
                            "schema_version": SCHEMA_VERSION, "ok": False,
                            "error_code": code, "reason": f"cannot read {raw_path}",
                        }), stderr="",
                    ),
                )
                with self.assertRaises(error_type) as denied:
                    adapter.query("dws_collection_coverage_daily")
                self.assertNotIn(raw_path, str(denied.exception))
                self.assertNotIn("synthetic-owner", str(denied.exception))
                self.assertTrue(PrivacyGuard().audit_payload({"reason": str(denied.exception)}).ok)

    def test_missing_manifest_and_symlinked_inputs_fail_closed_with_clean_json(self) -> None:
        missing_manifest = subprocess.run(
            [
                *self.prefix,
                "serve-public-summary",
                "--warehouse",
                str(self.db),
                "--view",
                "dws_collection_coverage_daily",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[3] / "packages" / "rsi")},
        )
        self.assertEqual(missing_manifest.returncode, 3)
        self.assertNotIn("Traceback", missing_manifest.stderr)
        self.assertNotIn(str(self.root), missing_manifest.stderr)
        self.assertFalse(json.loads(missing_manifest.stdout)["ok"])

        symlink_manifest = self.root / "manifest-link.json"
        symlink_manifest.symlink_to(self.manifest)
        completed = subprocess.run(
            [
                *self.prefix,
                "serve-public-summary",
                "--warehouse",
                str(self.db),
                "--manifest",
                str(symlink_manifest),
                "--view",
                "dws_collection_coverage_daily",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[3] / "packages" / "rsi")},
        )
        self.assertEqual(completed.returncode, 3)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertNotIn(str(self.root), completed.stderr)

        symlink_db = self.root / "warehouse-link.db"
        symlink_db.symlink_to(self.db)
        completed = subprocess.run(
            [
                *self.prefix,
                "serve-public-summary",
                "--warehouse",
                str(symlink_db),
                "--manifest",
                str(self.manifest),
                "--view",
                "dws_collection_coverage_daily",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[3] / "packages" / "rsi")},
        )
        self.assertEqual(completed.returncode, 3)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertNotIn(str(self.root), completed.stderr)

        primary_manifest = self.root / "primary-manifest.json"
        primary_manifest.write_text(
            self.manifest.read_text(encoding="utf-8").replace('"auxiliary"', '"primary"'),
            encoding="utf-8",
        )
        completed = subprocess.run(
            [
                *self.prefix,
                "serve-public-summary",
                "--warehouse",
                str(self.db),
                "--manifest",
                str(primary_manifest),
                "--view",
                "dws_collection_coverage_daily",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[3] / "packages" / "rsi")},
        )
        self.assertEqual(completed.returncode, 3)
        self.assertNotIn("Traceback", completed.stderr)
        self.assertNotIn(str(self.root), completed.stderr)

    def test_missing_or_unreadable_warehouse_and_sqlite_error_are_zero_pii(self) -> None:
        missing = self._command(
            "--warehouse",
            str(self.root / "missing.db"),
            "--view",
            "dws_collection_coverage_daily",
        )
        self.assertEqual(missing.returncode, 3)
        self.assertNotIn("Traceback", missing.stderr)
        self.assertNotIn(str(self.root), missing.stderr)
        missing_payload = json.loads(missing.stdout)
        self.assertTrue(PrivacyGuard().audit_payload(missing_payload).ok)
        self.assertNotIn(str(self.root), missing.stdout)
        self.assertNotIn("Traceback", missing.stderr)

        unreadable = self.root / "unreadable.db"
        unreadable.write_text("not a sqlite database", encoding="utf-8")
        self.manifest.write_text(
            json.dumps({
                "warehouse_path": str(unreadable),
                "runtime_sha": "runtime-test",
                "warehouse_identity_sha256": hashlib.sha256(unreadable.read_bytes()).hexdigest(),
                "host_role": "auxiliary",
            }),
            encoding="utf-8",
        )
        failed = self._command(
            "--warehouse",
            str(unreadable),
            "--view",
            "dws_collection_coverage_daily",
        )
        self.assertEqual(failed.returncode, 2)
        self.assertNotIn("Traceback", failed.stderr)
        self.assertNotIn(str(self.root), failed.stderr)
        failed_payload = json.loads(failed.stdout)
        self.assertTrue(PrivacyGuard().audit_payload(failed_payload).ok)
        self.assertNotIn(str(self.root), failed.stdout)
        self.assertNotIn("Traceback", failed.stderr)

        output = io.StringIO()
        error_output = io.StringIO()
        with mock.patch(
            "rsi_evolution.cross_host_cli._serve_public_summary",
            side_effect=sqlite3.OperationalError(f"database locked at {self.root / 'private.db'}"),
        ), contextlib.redirect_stdout(output), contextlib.redirect_stderr(error_output):
            result = main([
                "serve-public-summary",
                "--warehouse",
                str(self.db),
                "--manifest",
                str(self.manifest),
                "--view",
                "dws_collection_coverage_daily",
            ])
        self.assertEqual(result, 2)
        self.assertEqual(error_output.getvalue(), "")
        self.assertNotIn(str(self.root), output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())
        self.assertTrue(PrivacyGuard().audit_payload(json.loads(output.getvalue())).ok)

    def test_adapter_never_forwards_unredacted_stderr_on_exit_three_parse_failure(self) -> None:
        adapter = SubprocessCrossHostQueryAdapter(
            self.prefix,
            warehouse_path=self.db,
            manifest_path=self.manifest,
            runner=lambda *args, **kwargs: type(
                "Completed", (), {
                    "returncode": 3,
                    "stdout": "not-json",
                    "stderr": f"Traceback at {self.root / 'secret.db'}",
                }
            )(),
        )
        with self.assertRaisesRegex(CrossHostPrivacyDeniedError, "^auxiliary_privacy_denied$"):
            adapter.query("dws_collection_coverage_daily")

    def test_source_denials_are_exit_three_and_adapter_preserves_them(self) -> None:
        denied_commands = (
            ("--privacy-tier", "work"),
            ("--scope-id", "single_repo"),
            ("--level", "L2"),
            ("--view", "fact_session"),
            ("--raw-sql", "SELECT * FROM fact_session"),
        )
        for extra in denied_commands:
            command = ("--view", "dws_collection_coverage_daily", "--level", "L1", *extra)
            completed = self._command(*command)
            self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
            denial = json.loads(completed.stdout)
            self.assertEqual(denial["schema_version"], SCHEMA_VERSION)
            self.assertFalse(denial["ok"])
            self.assertEqual(denial["error_code"], "privacy_denied")

        adapter = SubprocessCrossHostQueryAdapter(
            self.prefix,
            warehouse_path=self.db,
            manifest_path=self.manifest,
        )
        with self.assertRaises(CrossHostPrivacyDeniedError):
            adapter.query("dws_collection_coverage_daily", privacy_tier="work")
        with self.assertRaises(CrossHostPrivacyDeniedError):
            adapter.query("dws_collection_coverage_daily", raw_sql="SELECT 1")
        reader = PrimaryCrossHostReader(adapter)
        with self.assertRaises(CrossHostPrivacyDeniedError):
            reader.query("fact_session")
        with self.assertRaises(CrossHostPrivacyDeniedError):
            reader.query("dws_collection_coverage_daily", level="L2")

    def test_missing_is_not_zero_for_unreachable_and_timeout(self) -> None:
        unreachable = SubprocessCrossHostQueryAdapter(
            [str(self.root / "does-not-exist")],
            warehouse_path=self.db,
            allow_offline_degrade=True,
        )
        unavailable = unreachable.query("dws_collection_coverage_daily")
        self.assertEqual(unavailable["schema_version"], SCHEMA_VERSION)
        self.assertFalse(unavailable["ok"])
        self.assertEqual(unavailable["coverage"], "unavailable")
        self.assertEqual(unavailable["reason"], "auxiliary_unreachable")
        self.assertEqual(unavailable["rows"], [])

        timed_out = SubprocessCrossHostQueryAdapter(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            warehouse_path=self.db,
            timeout_seconds=0.05,
            allow_offline_degrade=True,
        )
        unavailable = timed_out.query("dws_collection_coverage_daily")
        self.assertFalse(unavailable["ok"])
        self.assertEqual(unavailable["coverage"], "unavailable")
        self.assertEqual(unavailable["reason"], "timeout")
        self.assertEqual(unavailable["rows"], [])

    def test_ssh_transport_exit_255_degrades(self) -> None:
        adapter = SubprocessCrossHostQueryAdapter(
            [sys.executable, "-c", "import sys; sys.exit(255)"],
            warehouse_path=self.db,
            allow_offline_degrade=True,
        )
        response = adapter.query("dws_collection_coverage_daily")
        self.assertEqual(response["coverage"], "unavailable")
        self.assertEqual(response["reason"], "auxiliary_unreachable")


if __name__ == "__main__":
    unittest.main()
