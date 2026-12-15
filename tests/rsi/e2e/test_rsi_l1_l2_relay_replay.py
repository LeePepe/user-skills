"""Hermetic runner replay with real warehouse ingest, promotion, and handoff state."""

from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_evolution.discovery.base import candidate_from_discovery
from rsi_evolution.runner import (
    _CANDIDATE_ADMISSION_SCORER, _EvidenceLookupCache, _inspect_same_domain_evidence,
    _run, _session_event_ref, _verified_failing_sessions, main,
)
from rsi_evolution.state_store import SQLiteStateStoreAdapter
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.rebuild import activate_attribution_version, execute_isolated_rebuild


def _candidate(index: int, *, owner_cycle: str = "fast_heal", origin: str = "fast_sql", tier: str = "work", scope: str | None = None):
    return candidate_from_discovery(
        origin_source=origin,
        discovery_method={"manual": "human_manual", "skillopt_mine": "skillopt_readonly"}.get(origin, "deterministic_sql"),
        privacy_tier=tier, scope_id=scope or ("work_quarantine" if tier == "work" else "global_public"),
        target_ref=f"skills/replay-{index}/SKILL.md",
        imperative_rule=f"Review replay candidate {index}.",
        natural_key={"replay": index, "origin": origin, "tier": tier},
        confidence="medium", attribution_status="pending_verification",
        owner_cycle=owner_cycle, created_at_utc_ms=1_000 + index,
        handoff_dedup_key=f"replay-{origin}-{tier}-{index}",
    )


def _incident(index: int):
    return replace(
        _candidate(index), target_ref="AGENTS.md", confidence="high",
        attribution_status="dispatch_runtime_anomaly",
        imperative_rule="Review deterministic workflow incident: ci_startup_failure.",
    )


class RSIL1L2RelayReplayTests(unittest.TestCase):
    def make_runtime(self, name: str, *, collect: bool = False) -> None:
        root = self.root / name
        runtime = root / "runtime"
        runtime.mkdir(parents=True)
        self.traces = root / "traces"
        self.traces.mkdir()
        sources = {kind: {"enabled": False, "paths": [], "max_files_per_run": 10} for kind in SOURCE_KINDS}
        if collect:
            sources["copilot_cli_session"].update(enabled=True, paths=[str(self.traces)], max_files_per_run=25)

        def initialize(path: str) -> None:
            with RSIWarehouse(path):
                pass

        self.manifest = bootstrap_host_manifest(
            "primary", device_id="replay-primary", runtime_root=runtime, state_root=root / "state",
            sources=sources, warehouse_initializer=initialize,
        )
        self.manifest_path = self.manifest.state_root / "host-manifest.json"
        db = self.manifest.warehouse_path
        self.handoffs = db.with_name(f"{db.name}.rsi-handoffs.json")

    def run_packet(self, mode: str, *, cli: bool = False, **kwargs):
        if cli:
            stdout = StringIO()
            argv = ["run", "--mode", mode, "--manifest", str(self.manifest_path), "--json"]
            if kwargs.get("precheck"):
                argv.append("--precheck")
            with redirect_stdout(stdout):
                result = main(argv)
            self.assertIn(result, (0, 2), stdout.getvalue())
            packet = json.loads(stdout.getvalue().splitlines()[0])
        else:
            packet = _run(self.manifest, mode, None, max_items=5, **kwargs)
        self.assertTrue(PrivacyGuard().audit_payload(packet).ok)
        suffix = "-precheck" if kwargs.get("precheck") else ""
        persisted = self.manifest.state_root / "work-packets" / f"latest-{mode}{suffix}.json"
        self.assertEqual(json.loads(persisted.read_text()), json.loads(json.dumps(packet)))
        return packet

    def append_trace(self, index: int, *, tier="work", scope=None, intent=True, success=False, doc_only=False,
                     skill_index=None):
        slug = f"replay-{index if skill_index is None else skill_index}"
        session = f"fixture-{tier}-{index}"
        scope = scope or ("work_quarantine" if tier == "work" else "global_public")
        domain = {"session_id": session, "privacy_tier": tier, "scope_id": scope}
        if tier == "public":
            domain["repo_alias"] = "user-skills"
        events = []
        if intent:
            events.append({"type": "message", "role": "user", "content": "Please review the validation guidance."})
        if doc_only:
            events.append({"type": "tool.execution_complete", "toolCallId": "read-doc", "data": {
                "toolName": "read", "arguments": {"path": f"skills/{slug}/SKILL.md"}, "success": True,
            }})
        else:
            events.extend([
                *([{"type": "skill.invoked", "skillName": slug}] if skill_index is None else []),
                {"type": "tool.execution_start", "toolCallId": "verify", "data": {"toolName": "bash", "arguments": {}}},
                {"type": "tool.execution_complete", "toolCallId": "verify", "data": {
                    "toolName": "bash", "arguments": {"command": f"python3 skills/{slug}/scripts/check.py"},
                    "success": success, "exitCode": 0 if success else 1,
                    **({} if success else {"error": {"type": "script_execution_failure"}}),
                }},
            ])
        with (self.traces / f"{session}.jsonl").open("a", encoding="utf-8") as stream:
            for i, record in enumerate(events):
                timestamp = datetime.fromtimestamp(1_800_000_000 + i, timezone.utc).isoformat()
                stream.write(json.dumps({**record, **domain, "timestamp": timestamp}) + "\n")

    def assert_preview_matches(self, preview, formal):
        before, after = preview["handoff"], formal["handoff"]
        self.assertEqual(before["batch_id"], after["batch_id"])
        self.assertEqual(before["claimed_candidate_ids"], after["claimed_candidate_ids"])
        for key in ("l2_received_candidate_ids", "l2_autonomous_candidate_ids", "l2_deferred_candidate_ids"):
            self.assertEqual(before["relay"].get(key), after["relay"].get(key))

    def evolution_snapshot(self):
        with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
            tables = ("fact_candidate", "dwd_evidence_bundle", "fact_evolution_outcome")
            rows = {table: wh.store.query_readonly(f"SELECT * FROM {table} ORDER BY 1")[1] for table in tables}
        return rows, self.handoffs.read_bytes() if self.handoffs.exists() else None

    def scenario_backlog(self):
        self.make_runtime("backlog")
        l1 = tuple(_candidate(i) for i in range(10))
        native = tuple(_incident(i) for i in range(10, 15)) + tuple(_candidate(i, owner_cycle="daily") for i in range(15, 25))
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", side_effect=(l1[:5], l1[5:], *([native] * 6))):
            fast = [self.run_packet("fast-heal")["handoff"]["relay"] for _ in range(2)]
            self.assertEqual([r["pending_for_l2_count"] for r in fast], [5, 10])
            before = self.evolution_snapshot()
            preview = self.run_packet("daily", precheck=True)
            repeat = self.run_packet("daily", precheck=True)
            self.assertEqual(preview["handoff"], repeat["handoff"])
            self.assertEqual(repeat["new_records_total"], 0)
            self.assertEqual(self.evolution_snapshot(), before)
            self.assertEqual(preview["handoff"]["relay"]["remaining_actionable_l1_count"], 10)
            self.assertEqual(preview["handoff"]["relay"]["l2_processed_count"], 0)
            self.assertIn(preview["handoff"]["relay"]["l2_autonomous_candidate_ids"][0], {c.candidate_id for c in native[:5]})
            packets = [self.run_packet("daily") for _ in range(4)]
        self.assert_preview_matches(preview, packets[0])
        rounds = [packet["handoff"]["relay"] for packet in packets]
        metrics = {
            "fast_heal_rounds": [r["transferred_count"] for r in fast],
            "daily_l1_rounds": [r["l2_processed_count"] for r in rounds],
            "daily_autonomous_rounds": [r["l2_autonomous_count"] for r in rounds],
            "remaining_l1_after_round": [r["remaining_actionable_l1_count"] for r in rounds],
        }
        self.assertEqual(metrics, {"fast_heal_rounds": [5, 5], "daily_l1_rounds": [4, 4, 2, 0],
                                  "daily_autonomous_rounds": [1, 1, 3, 5], "remaining_l1_after_round": [6, 2, 0, 0]})
        self.assertCountEqual([cid for r in rounds for cid in r["l2_processed_candidate_ids"]], [c.candidate_id for c in l1])
        self.assertEqual([r["waiting_new_evidence_count"] for r in rounds], [4, 8, 10, 10])
        self.assertEqual([r["l2_deferred_count"] for r in rounds], [6, 2, 0, 0])
        self.assertEqual([r["l2_autonomous_deferred_count"] for r in rounds], [14, 13, 10, 5])
        for packet, report in zip(packets, rounds):
            self.assertEqual(report["direction"], "l1_to_l2")
            self.assertEqual(report["l1_transferred_total"], 10)
            self.assertEqual(report["still_incomplete_evidence_count"], 10)
            self.assertEqual([item["candidate_id"] for item in report["results"]], report["l2_processed_candidate_ids"])
            self.assertEqual([item["lane"] for item in report["results"]], ["l1_relay"] * report["l2_processed_count"])
            self.assertEqual([item["lane"] for item in report["autonomous_results"]], ["daily_autonomous"] * report["l2_autonomous_count"])
            self.assertEqual(packet["cycle_artifact"]["metrics"]["l1_to_l2_relay"]["run_progress"], report["run_progress"])
        return metrics

    def scenario_reservation(self):
        self.make_runtime("reservation")
        incident = _incident(0)
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(incident,)):
            preview = self.run_packet("fast-heal", precheck=True)
            self.assertEqual(preview["handoff"]["relay"]["transferred_count"], 0)
            self.assertFalse(self.handoffs.exists())
            daily = self.run_packet("daily")
            self.assertEqual(daily["handoff"]["claimed_candidate_ids"], [])
            formal = self.run_packet("fast-heal")
        self.assert_preview_matches(preview, formal)
        self.assertEqual(formal["handoff"]["claimed_candidate_ids"], [incident.candidate_id])

    def scenario_legacy_and_privacy(self):
        self.make_runtime("legacy", collect=True)
        l1 = tuple(_candidate(i, scope="work_replay") for i in range(10))
        legacy = l1[0]
        with RSIWarehouse(self.manifest.warehouse_path) as wh:
            store = SQLiteStateStoreAdapter(wh.store)
            for c in l1:
                store.save_candidate(replace(c, owner_cycle="daily", status="incomplete_evidence",
                                             next_action="escalate_l2_daily", evidence_gaps=("attribution_not_confirmed",)))
        entries = [{"candidateId": c.candidate_id, "ownerCycle": "fast_heal", "dedupKey": c.handoff_dedup_key,
                    "batchId": "handoff-legacy-l1"} for c in l1]
        entries.append({**entries[0], "ownerCycle": "daily", "batchId": "handoff-legacy-daily"})
        self.handoffs.write_text(json.dumps({"handoffState": {"claims": {}, "batches": {}, "confirmed": entries}}))
        first = self.run_packet("daily", cli=True)
        report = first["handoff"]["relay"]
        self.assertEqual(report["l1_pending_before_run"], 9)
        self.assertEqual(report["l2_received_count"], 5)
        self.assertNotIn(legacy.candidate_id, report["l2_received_candidate_ids"])
        self.assertEqual(report["results"][0]["source_batch_id"], "handoff-legacy-l1")
        with RSIWarehouse(self.manifest.warehouse_path) as wh:
            legacy_relay = next(r for r in SQLiteStateStoreAdapter(wh.store).list_relays() if r["candidateId"] == legacy.candidate_id)
        self.assertEqual(legacy_relay["status"], "waiting_new_evidence")
        self.assertIsNone(legacy_relay["lastProcessedAtUtcMs"])
        self.assertIsNotNone(legacy_relay["lastEvidenceFingerprint"])
        self.append_trace(0, tier="public")
        self.append_trace(1, scope="work_replay", doc_only=True)
        self.append_trace(2, scope="work_replay", success=True)
        cross_domain = self.run_packet("daily", cli=True)
        self.assertNotIn(legacy.candidate_id, cross_domain["handoff"]["relay"]["l2_received_candidate_ids"])
        self.assertEqual(cross_domain["handoff"]["relay"]["resolved_count"], 0)
        with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
            public = wh.store.query_readonly(
                "SELECT COUNT(*) AS n FROM fact_skill_exposure WHERE skill_slug='replay-0' AND privacy_tier='public' AND attributable_error_count > 0"
            )[1][0]
            self.assertGreater(public["n"], 0)
            for idx in (1, 2):
                self.assertEqual(SQLiteStateStoreAdapter._candidate_from_row(wh.store.query_readonly(
                    "SELECT * FROM fact_candidate WHERE candidate_id=?", (l1[idx].candidate_id,),
                )[1][0]).attribution_status, "pending_verification")
        self.append_trace(0, scope="work_replay")
        before = self.evolution_snapshot()
        preview = self.run_packet("daily", cli=True, precheck=True)
        self.assertGreater(preview["new_records_total"], 0)
        repeat = self.run_packet("daily", cli=True, precheck=True)
        self.assertEqual(repeat["new_records_total"], 0)
        self.assertEqual(repeat["handoff"], preview["handoff"])
        self.assertEqual(self.evolution_snapshot(), before)
        formal = self.run_packet("daily", cli=True)
        self.assert_preview_matches(preview, formal)
        report = formal["handoff"]["relay"]
        self.assertEqual(report["l2_received_candidate_ids"], [legacy.candidate_id])
        self.assertEqual(report["resolved_count"], 1, report["results"])
        result, = report["results"]
        self.assertTrue(result["evidence_completed"])
        self.assertEqual(result["status"], "scored_ready")
        with RSIWarehouse(self.manifest.warehouse_path) as wh:
            store = SQLiteStateStoreAdapter(wh.store)
            self.assertEqual(store.get_candidate(legacy.candidate_id).attribution_status, "confirmed")
            bundle, = wh.store.query_readonly(
                "SELECT zero_pii_verified, evidence_complete, scorable FROM dwd_evidence_bundle WHERE evidence_bundle_id=? AND privacy_tier='work' AND scope_id='work_replay'",
                (result["evidence_bundle_id"],),
            )[1]
        self.assertEqual(bundle, {"zero_pii_verified": 1, "evidence_complete": 1, "scorable": 1})
        self.assertEqual(self.run_packet("daily", cli=True)["handoff"]["relay"]["l2_processed_count"], 0)
        return report["resolved_count"]

    def scenario_quarantine_boundary(self):
        self.make_runtime("quarantine", collect=True)
        candidate = _candidate(0)
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(candidate,)):
            self.run_packet("fast-heal")
            self.run_packet("daily")
            self.append_trace(0, tier="public")
            isolated = self.run_packet("daily")["handoff"]["relay"]
            self.assertEqual(isolated["l2_received_count"], 0)
            self.append_trace(0)
            preview = self.run_packet("daily", precheck=True)
            formal = self.run_packet("daily")
            self.assert_preview_matches(preview, formal)
            self.assertEqual(formal["handoff"]["relay"]["l2_received_count"], 0)
            self.assertEqual(formal["handoff"]["relay"]["waiting_new_evidence_candidate_ids"], [candidate.candidate_id])
        with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
            self.assertEqual(wh.store.query_readonly("SELECT COUNT(*) AS n FROM dwd_evidence_bundle")[1][0]["n"], 0)
            row, = wh.store.query_readonly("SELECT * FROM fact_candidate WHERE candidate_id=?", (candidate.candidate_id,))[1]
        current = SQLiteStateStoreAdapter._candidate_from_row(row)
        self.assertEqual(current.status, "incomplete_evidence")
        self.assertEqual(current.attribution_status, "pending_verification")
        self.assertIsNone(current.evidence_bundle_id)
        return current.status

    def scenario_new_user_intent(self):
        self.make_runtime("user-intent", collect=True)
        candidate = _candidate(0, scope="work_replay")
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(candidate,)):
            self.run_packet("fast-heal")
            self.append_trace(0, scope="work_replay", intent=False)
            parked = self.run_packet("daily")["handoff"]["relay"]
            self.assertEqual(parked["results"][0]["recovery_condition"], "awaiting_same_domain_observation")
            self.assertEqual(self.run_packet("daily")["handoff"]["relay"]["l2_received_count"], 0)
            with (self.traces / "fixture-work-0.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({
                    "type": "message", "role": "user", "content": "Please review the new validation guidance.",
                    "session_id": "fixture-work-0", "privacy_tier": "work", "scope_id": "work_replay",
                    "timestamp": "2027-01-15T08:01:00Z",
                }) + "\n")
            before = self.evolution_snapshot()
            preview = self.run_packet("daily", precheck=True)
            repeat = self.run_packet("daily", precheck=True)
            self.assertEqual(repeat["new_records_total"], 0)
            self.assertEqual(repeat["handoff"], preview["handoff"])
            self.assertEqual(self.evolution_snapshot(), before)
            formal = self.run_packet("daily")
            self.assert_preview_matches(preview, formal)
            self.assertEqual(formal["handoff"]["relay"]["resolved_candidate_ids"], [candidate.candidate_id])
        return formal["handoff"]["relay"]["resolved_count"]

    def scenario_pending_eval(self):
        self.make_runtime("pending-eval", collect=True)
        self.append_trace(0, scope="work_replay")
        self.run_packet("weekly")
        with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
            sk = wh.store.query_readonly("SELECT session_sk FROM fact_session")[1][0]["session_sk"]
        candidate = replace(_candidate(0, scope="work_replay"), attribution_status="confirmed",
                            evidence_summary={"eventRefs": [_session_event_ref(sk)]})
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(candidate,)):
            l1 = self.run_packet("fast-heal", scorer_specs=())
            self.assertEqual(l1["handoff"]["relay"]["transferred_candidate_ids"], [candidate.candidate_id])
            self.assertEqual(l1["candidate_evidence"][0]["status"], "pending_eval")
            parked = self.run_packet("daily", scorer_specs=())["handoff"]["relay"]
            self.assertEqual(parked["pending_eval_count"], 1)
            self.assertEqual(parked["results"][0]["blocked_reason"], "scorer_not_configured")
            self.assertEqual(parked["results"][0]["recovery_condition"], "awaiting_scorer_configuration")
            self.assertFalse(parked["results"][0]["evidence_completed"])
            self.assertEqual(self.run_packet("daily", scorer_specs=())["handoff"]["relay"]["l2_received_count"], 0)
            options = {"scorer_specs": (_CANDIDATE_ADMISSION_SCORER,)}
            unavailable = self.run_packet("daily", precheck=True, evidence_resolver=InMemoryEvidenceResolver(), **options)
            self.assertEqual(unavailable["handoff"]["relay"]["l2_received_count"], 0)
            preview = self.run_packet("daily", precheck=True, **options)
            formal = self.run_packet("daily", **options)
        self.assert_preview_matches(preview, formal)
        result, = formal["handoff"]["relay"]["results"]
        self.assertEqual(result["status"], "scored_ready")
        self.assertEqual(result["evidence_bundle_id"], parked["results"][0]["evidence_bundle_id"])
        self.assertTrue(result["evidence_completed"])
        return {"without_scorer": parked["results"][0]["status"], "with_scorer": result["status"]}

    def scenario_failure_and_dedup(self):
        self.make_runtime("failure")
        candidate = _candidate(0)
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(candidate,)):
            with patch("rsi_evolution.runner._write_private_json", side_effect=OSError("packet interrupted")):
                with self.assertRaisesRegex(OSError, "packet interrupted"):
                    self.run_packet("fast-heal")
            with RSIWarehouse(self.manifest.warehouse_path) as wh:
                store = SQLiteStateStoreAdapter(wh.store)
                self.assertEqual(store.list_relays(), ())
                self.assertEqual(store.candidate_handoff_cycles(candidate.candidate_id), ())
                store.claim_candidate_handoff_batch("expired-lease", "fast_heal", [candidate.candidate_id], now_utc_ms=1, lease_duration_ms=1)
            with RSIWarehouse(self.manifest.warehouse_path) as wh:
                store = SQLiteStateStoreAdapter(wh.store)
                self.assertEqual(store.recover_candidate_handoff_claims(now_utc_ms=2), ("expired-lease",))
            self.assertEqual(self.run_packet("fast-heal")["handoff"]["relay"]["transferred_count"], 1)
            with patch("rsi_evolution.runner._write_private_json", side_effect=OSError("packet interrupted")), patch.object(
                SQLiteStateStoreAdapter, "record_relay_updates",
            ) as update:
                with self.assertRaisesRegex(OSError, "packet interrupted"):
                    self.run_packet("daily")
                update.assert_not_called()
            self.assertEqual(self.run_packet("daily")["handoff"]["relay"]["l2_processed_count"], 1)
            self.assertEqual(self.run_packet("fast-heal")["handoff"]["relay"]["transferred_count"], 0)
        duplicate = replace(_candidate(1, owner_cycle="daily"), handoff_dedup_key=candidate.handoff_dedup_key)
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(duplicate,)):
            repeat = self.run_packet("daily")
        self.assertEqual(repeat["handoff"]["claimed_candidate_ids"], [])
        return len(repeat["handoff"]["claimed_candidate_ids"])

    def scenario_autonomy_and_manual_isolation(self):
        self.make_runtime("autonomy")
        native = tuple(_candidate(i, owner_cycle="daily") for i in range(5))
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=native):
            autonomy = self.run_packet("daily")["handoff"]["relay"]
        self.assertEqual(autonomy["l2_autonomous_count"], 5)
        self.assertEqual(autonomy["l1_transferred_total"], 0)
        self.make_runtime("manual-isolation", collect=True)
        self.append_trace(1, scope="work_replay")
        self.run_packet("weekly")
        with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
            sk = wh.store.query_readonly("SELECT session_sk FROM fact_session")[1][0]["session_sk"]
        manual = _candidate(0, origin="manual", owner_cycle="daily")
        owner = replace(_candidate(1, owner_cycle="daily", scope="work_replay"),
                        attribution_status="confirmed", target_kind="whole_skill_create",
                        action_scope="create_new_skill", requires_owner=True,
                        evidence_summary={"eventRefs": [_session_event_ref(sk)]},
                        jev_precheck={"jevRequestId": "jev-replay", "jevFingerprintSha256": "a" * 64,
                                      "confidence": 0.6, "margin": 0.1, "band": "grey_zone",
                                      "greyZoneEscalated": True})
        public = _candidate(0, tier="public")
        with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(public, manual, owner)):
            self.assertEqual(self.run_packet("fast-heal")["handoff"]["relay"]["transferred_count"], 1)
            report = self.run_packet("daily", evidence_observations={
                public.candidate_id: {"privacy_tier": "work", "scope_id": "work_quarantine"},
            })["handoff"]["relay"]
        self.assertEqual(report["l1_transferred_total"], 1)
        self.assertEqual(report["l2_received_candidate_ids"], [public.candidate_id])
        self.assertEqual(report["closed_or_blocked_count"], 1)
        self.assertEqual(report["resolved_count"], 0)
        result, = report["results"]
        self.assertEqual((result["status"], result["next_action"]), ("privacy_blocked", "park_privacy_blocked"))
        self.assertCountEqual(report["l2_autonomous_candidate_ids"], [manual.candidate_id, owner.candidate_id])
        self.assertEqual({item["candidate_id"]: item["status"] for item in report["autonomous_results"]}[owner.candidate_id],
                         "needs_owner_decision")
        with RSIWarehouse(self.manifest.warehouse_path) as wh:
            self.assertEqual(SQLiteStateStoreAdapter(wh.store).get_candidate(owner.candidate_id).jev_precheck["band"], "grey_zone")
        return autonomy["l2_autonomous_count"], result["status"] == "privacy_blocked"

    def test_below_threshold_uses_all_verified_calls_not_only_failures(self):
        with tempfile.TemporaryDirectory() as raw:
            self.root = Path(raw)
            self.make_runtime("failure-rate", collect=True)
            candidate = _candidate(0, scope="work_replay")
            for i in range(20):
                self.append_trace(i, scope="work_replay", skill_index=0, success=i != 0)
            with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=(candidate,)):
                self.run_packet("fast-heal")
                self.run_packet("daily")
            with RSIWarehouse.open_readonly(self.manifest.warehouse_path) as wh:
                verified, failed, _ = _verified_failing_sessions(wh, "work", "work_replay", "replay-0", _EvidenceLookupCache())
                self.assertEqual((verified, failed), (20, 1))
                row, = wh.store.query_readonly("SELECT * FROM fact_candidate WHERE candidate_id=?", (candidate.candidate_id,))[1]
                saved = SQLiteStateStoreAdapter._candidate_from_row(row)
                _, actionable, _, matched, summary = _inspect_same_domain_evidence(wh, saved, None, PrivacyGuard())
                self.assertEqual((actionable, matched, summary), (False, None, None))
                self.assertEqual(saved.attribution_status, "pending_verification")

    def test_live_exposures_after_rebuild_require_trusted_tool_events(self):
        with tempfile.TemporaryDirectory() as raw:
            self.root = Path(raw)
            self.make_runtime("post-rebuild-tool-trust", collect=True)
            with RSIWarehouse(self.manifest.warehouse_path) as wh:
                rebuild = {"target_version": "review-test-v1", "run_id": "review-test-rebuild"}
                execute_isolated_rebuild(wh.store, **rebuild)
                activate_attribution_version(wh.store, **rebuild)
            self.append_trace(0, scope="work_replay", skill_index=0)
            self.run_packet("weekly")
            with RSIWarehouse(self.manifest.warehouse_path) as wh:
                def counts():
                    return _verified_failing_sessions(wh, "work", "work_replay", "replay-0", _EvidenceLookupCache())[:2]

                self.assertEqual(counts(), (1, 1))
                with wh.store.transaction() as conn:
                    conn.execute("UPDATE fact_tool_event SET attribution_version = 'legacy_unverified'")
                self.assertEqual(counts(), (0, 0))

    def test_daily_without_a_batch_persists_legacy_waiting_baseline(self):
        with tempfile.TemporaryDirectory() as raw:
            self.root = Path(raw)
            self.make_runtime("legacy-without-batch")
            candidate = replace(_candidate(0), owner_cycle="daily", status="incomplete_evidence",
                                next_action="escalate_l2_daily", evidence_gaps=("attribution_not_confirmed",))
            with RSIWarehouse(self.manifest.warehouse_path) as wh:
                SQLiteStateStoreAdapter(wh.store).save_candidate(candidate)
            cid = candidate.candidate_id
            confirmed = [{"candidateId": cid, "ownerCycle": cycle, "dedupKey": candidate.handoff_dedup_key,
                          "batchId": f"handoff-legacy-{cycle}"} for cycle in ("fast_heal", "daily")]
            self.handoffs.write_text(json.dumps({"handoffState": {"confirmed": confirmed}}))
            handoff = self.run_packet("daily")["handoff"]
            self.assertIsNone(handoff["batch_id"])
            self.assertEqual(handoff["relay"]["waiting_new_evidence_candidate_ids"], [cid])
            self.assertEqual(handoff["relay"]["waiting_new_evidence_count"], 1)
            record = json.loads(self.handoffs.read_text())["handoffState"]["relays"][cid]
            self.assertEqual(record["status"], "waiting_new_evidence")
            self.assertIsNotNone(record["lastEvidenceFingerprint"])
            self.assertIsNone(record["lastProcessedAtUtcMs"])

    def test_recovered_but_deferred_relays_are_not_reported_as_waiting(self):
        with tempfile.TemporaryDirectory() as raw:
            self.root = Path(raw)
            self.make_runtime("deferred-recovery")
            candidates = tuple(_candidate(i) for i in range(6))
            with patch("rsi_evolution.runner.FastSQLDiscoveryAdapter.discover", return_value=candidates):
                for _ in range(2):
                    self.run_packet("fast-heal")
                    self.run_packet("daily")
                before = json.loads(self.handoffs.read_text())["handoffState"]["relays"]
                self.assertTrue(all(record["status"] == "waiting_new_evidence" for record in before.values()))
                explicit = {c.candidate_id: {"privacy_tier": c.privacy_tier, "scope_id": c.scope_id} for c in candidates}
                report = self.run_packet("daily", evidence_observations=explicit)["handoff"]["relay"]
                deferred, = report["l2_deferred_candidate_ids"]
                self.assertNotIn(deferred, report["waiting_new_evidence_candidate_ids"])
                updated = json.loads(self.handoffs.read_text())["handoffState"]["relays"][deferred]
                self.assertEqual(updated["status"], "deferred")
                for field in ("lastEvidenceFingerprint", "lastProcessedAtUtcMs", "lastProcessedBatchId"):
                    self.assertEqual(updated[field], before[deferred][field])

    def test_hermetic_relay_replay(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as raw:
            self.root = Path(raw)
            connect = sqlite3.connect

            def fixture_sqlite(database, *args, **kwargs):
                value = str(database)
                if value != ":memory:":
                    path = Path(unquote(urlsplit(value).path) if value.startswith("file:") else value).resolve()
                    self.assertTrue(path.is_relative_to(self.root), "production SQLite forbidden")
                return connect(database, *args, **kwargs)

            def blocked(*_args, **_kwargs):
                raise AssertionError("network and production home forbidden")

            with patch.object(Path, "home", blocked), patch.object(sqlite3, "connect", fixture_sqlite), patch.object(
                socket.socket, "connect", blocked,
            ), patch.object(socket.socket, "connect_ex", blocked), patch.object(socket, "create_connection", blocked):
                metrics = self.scenario_backlog()
                self.scenario_reservation()
                metrics["legacy_recovered_to_scored_ready"] = self.scenario_legacy_and_privacy()
                metrics["legacy_recovery_scope"] = "work_replay"
                metrics["work_quarantine_recovery_status"] = self.scenario_quarantine_boundary()
                metrics["new_user_intent_recovered"] = self.scenario_new_user_intent()
                metrics["pending_eval"] = self.scenario_pending_eval()
                metrics["duplicate_formal_handoffs"] = self.scenario_failure_and_dedup()
                metrics["autonomous_slots_without_l1"], metrics["privacy_cross_domain_blocked"] = self.scenario_autonomy_and_manual_isolation()
                metrics.update(network_blocked=True, production_home_and_database_access=False,
                               remaining_limitations=[
                                   "work_quarantine exposures are excluded from live attribution and their raw pointers cannot be promoted; scoring uses work_replay",
                                   "synthetic local fixtures and deterministic scorer only; no production runs or external models",
                               ])
                print("RSI_L1_L2_RELAY_REPLAY_METRICS=" + json.dumps(metrics, sort_keys=True))
