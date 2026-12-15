"""Regression contracts for non-consuming prechecks and RSI cycle routing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_evolution.cycles import build_cycle_plan, classify_source_status, source_coverage_diagnostics
from rsi_evolution.discovery.base import candidate_from_discovery
from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter
from rsi_evolution.evidence_bridge import EvidenceBridge
from rsi_evolution.runner import (
    _cycle_artifact, _discover, _handoff_batch_id, _inspect_same_domain_evidence, _process_candidate_evidence, _run,
)
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import InMemoryStateStoreAdapter, SQLiteStateStoreAdapter
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.models import SessionDossierDraft, SessionKey, ToolSummary


_TRACE = b'{"event":"tool_call","tool":"read","status":"ok"}\n'


def _candidate(index: int, *, confidence: str = "medium", anomaly: bool = False):
    return candidate_from_discovery(
        origin_source="fast_sql",
        discovery_method="deterministic_sql",
        privacy_tier="work",
        scope_id="work_quarantine",
        target_ref="AGENTS.md",
        imperative_rule=f"Review synthetic incident {index}.",
        natural_key={"incident": index},
        confidence=confidence,
        attribution_status="dispatch_runtime_anomaly" if anomaly else "pending_verification",
        owner_cycle="fast_heal",
        created_at_utc_ms=1_000 + index,
        handoff_dedup_key=f"incident-{index}",
    )


def _observation():
    return {
        "observation_id": "observation-1",
        "device_id": "device-1",
        "agent_host": "pi",
        "session_id": "session-1",
        "privacy_tier": "work",
        "scope_id": "work_quarantine",
        "assembled_at_utc_ms": 1_800_000_000_000,
        "user_intent": "Improve the scoped validation flow.",
        "tool_summary": {"totalCalls": 1, "errorCalls": 0, "distinctTools": ["read"]},
        "skill_exposures": [],
        "raw_pointers": [{
            "kind": "raw_pointer",
            "refId": "pointer-1",
            "sourceGenerationId": "generation-1",
            "contentSha256": hashlib.sha256(_TRACE).hexdigest(),
            "pointerUri": "rsi-source://device-1/trace/observation-1",
            "byteStart": 0,
            "byteEnd": len(_TRACE),
        }],
        "tool_events": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skill_versions": [],
    }

class TestPrecheckAndCycles(unittest.TestCase):
    def test_precheck_is_repeatable_and_does_not_register_candidates(self):
        candidates = tuple(
            _candidate(index, confidence="low", anomaly=index == 9)
            for index in range(10)
        )
        state = InMemoryStateStoreAdapter()
        with RSIWarehouse(":memory:") as warehouse, patch(
            "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
            return_value=candidates,
        ):
            first, total = _discover(
                warehouse, host_role="primary", state_store=state, max_items=5,
                precheck=True, owner_cycle="fast_heal",
            )
            second, _ = _discover(
                warehouse, host_role="primary", state_store=state, max_items=5,
                precheck=True, owner_cycle="fast_heal",
            )

            assert total == 10
            assert first == second
            assert len(first) == 5
            assert first[0]["candidateId"] == candidates[-1].candidate_id
            assert state.list_candidates() == ()

            formal, _ = _discover(
                warehouse, host_role="primary", state_store=state, max_items=5,
                precheck=False, owner_cycle="fast_heal",
            )
            assert [item["candidateId"] for item in formal] == [
                item["candidateId"] for item in first
            ]
            assert len(state.list_candidates()) == 10
            later, _ = _discover(
                warehouse, host_role="primary", state_store=state, max_items=5,
                precheck=True, owner_cycle="fast_heal",
            )
            assert not {item["candidateId"] for item in later} & {
                item["candidateId"] for item in formal
            }


    def test_cycle_plans_are_distinct_and_higher_tiers_wake_independently(self):
        plans = {
            mode: build_cycle_plan(
                mode,
                host_role="primary",
                candidate_count=0,
                pending_handoffs=1 if mode == "daily" else 0,
                due_verifications=1 if mode == "daily" else 0,
                audit_due=mode == "monthly",
            )
            for mode in ("fast-heal", "daily", "weekly", "monthly")
        }

        assert len({plan["artifact"] for plan in plans.values()}) == 4
        assert plans["daily"]["recommended_action"] == "wake_agent"
        assert plans["weekly"]["responsibility"] != plans["daily"]["responsibility"]
        assert plans["monthly"]["owner_gate"] is True
        idle = build_cycle_plan("weekly", host_role="primary")
        assert idle["recommended_action"] == "skip_idle"
        grey_zone = build_cycle_plan("daily", due_grey_zone_items=1)
        assert grey_zone["recommended_action"] == "wake_agent"


    def test_cycle_plans_deduplicate_cross_cycle_fixes_and_respect_auxiliary_boundary(self):
        weekly = build_cycle_plan(
            "weekly", host_role="primary", candidate_count=4,
            deduplicated_event_count=3,
        )
        monthly = build_cycle_plan(
            "monthly", host_role="auxiliary", candidate_count=1, audit_due=True,
        )
        assert weekly["deduplicated_event_count"] == 3
        assert weekly["fix_count"] <= weekly["deduplicated_event_count"]
        assert monthly["status"] == "not_owner_host"
        assert monthly["recommended_action"] == "skip_idle"


    def test_formal_runner_writes_a_distinct_artifact_for_each_cycle(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            runtime = root / "runtime"
            runtime.mkdir()
            skill = runtime / "skills" / "synced-skill"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Synced skill\n", encoding="utf-8")
            sources = {
                kind: {"enabled": False, "paths": [], "max_files_per_run": 10}
                for kind in SOURCE_KINDS
            }

            def initialize(path):
                with RSIWarehouse(path):
                    pass

            manifest = bootstrap_host_manifest(
                "primary",
                device_id="test-primary",
                runtime_root=runtime,
                state_root=root / "state",
                sources=sources,
                warehouse_initializer=initialize,
            )
            packets = [
                _run(manifest, mode, None)
                for mode in ("fast-heal", "daily", "weekly", "monthly")
            ]
            assert len({packet["cycle_artifact"]["name"] for packet in packets}) == 4
            assert all(packet["cycle_plan"]["owner_cycle"] == packet["mode"].replace("-", "_") for packet in packets)
            assert all(packet["recommended_action"] == "skip_idle" for packet in packets)
            assert packets[0]["cycle_artifact"]["metrics"]["shared_telemetry"]["priority"] == "low"
            assert packets[1]["cycle_artifact"]["metrics"]["semantic_adapter_status"] == "deterministic_packet_only"
            assert packets[1]["cycle_artifact"]["metrics"]["semantic_adapter_invoked"] is False
            assert packets[1]["cycle_artifact"]["metrics"]["semantic_adapter_mode"] == "deterministic_packet_only"
            assert packets[1]["cycle_artifact"]["adapter_mode"] == "deterministic_packet_only"
            assert packets[2]["cycle_artifact"]["metrics"]["skillopt_adapter_status"] == "deterministic_packet_only"
            assert packets[2]["cycle_artifact"]["metrics"]["skillopt_adapter_invoked"] is False
            assert packets[2]["cycle_artifact"]["metrics"]["skillopt_adapter_mode"] == "deterministic_packet_only"
            assert packets[2]["cycle_artifact"]["adapter_mode"] == "deterministic_packet_only"
            assert packets[2]["cycle_plan"]["recommended_action"] == "skip_idle"
            assert packets[3]["cycle_plan"]["recommended_action"] == "skip_idle"


    def test_daily_does_not_hijack_fast_heal_but_picks_up_l1_escalations(self):
        candidate = _candidate(61)
        state = InMemoryStateStoreAdapter()
        with RSIWarehouse(":memory:") as warehouse, patch(
            "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
            return_value=(candidate,),
        ):
            actionable, _ = _discover(
                warehouse, host_role="primary", state_store=state,
                owner_cycle="daily",
            )
        assert actionable == []
        assert state.list_candidates() == ()

        machine = EvolutionStateMachine(state)
        discovered = machine.register_discovered(candidate)
        escalated = machine.park_incomplete_evidence(
            discovered.candidate_id, ("source_observation_missing",),
        )
        assert escalated.owner_cycle == "daily"
        with RSIWarehouse(":memory:") as warehouse, patch(
            "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
            return_value=(candidate,),
        ):
            actionable, _ = _discover(
                warehouse, host_role="primary", state_store=state,
                owner_cycle="daily",
            )
        assert [item["candidateId"] for item in actionable] == [candidate.candidate_id]


    def test_daily_only_claims_unreserved_workflow_incidents(self):
        for preview_first, label in ((True, "pending-preview"), (False, "daily-first")):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as raw:
                tmp_path = Path(raw)
                source = tmp_path / "workflow.jsonl"
                source.write_text("".join(json.dumps({
                    "event": "STARTUP_FAILURE", "event_id": f"test-ci-startup-{index}", "channel": "pr_review",
                    "timestamp": f"2026-12-13T01:00:0{index}Z", "goal_id": "test-goal",
                    "task_id": "test-task", "pr_id": "test-pr", "head_sha": "a" * 40,
                    "conclusion": "startup_failure", "jobs": 0, "privacy_tier": "work",
                    "scope_id": "work_quarantine",
                }) + "\n" for index in range(2)), encoding="utf-8")
                runtime = tmp_path / "runtime"
                runtime.mkdir()
                sources = {
                    kind: {"enabled": False, "paths": [], "max_files_per_run": 10}
                    for kind in SOURCE_KINDS
                }
                sources["info_flow_event"] = {"enabled": True, "paths": [str(source)], "max_files_per_run": 10}

                def initialize(path):
                    with RSIWarehouse(path):
                        pass

                manifest = bootstrap_host_manifest(
                    "primary", device_id="test-primary", runtime_root=runtime,
                    state_root=tmp_path / "state", sources=sources, warehouse_initializer=initialize,
                )
                depth = replace(
                    _candidate(63, confidence="high", anomaly=True),
                    imperative_rule="Review deterministic runtime anomaly: subagent_depth_exceeded.",
                )
                discover = FastSQLDiscoveryAdapter.discover

                def discover_with_depth(adapter, **kwargs):
                    return (*discover(adapter, **kwargs), depth)

                with patch.object(FastSQLDiscoveryAdapter, "discover", discover_with_depth):
                    preview = _run(manifest, "fast-heal", None, precheck=True) if preview_first else None
                    daily = _run(manifest, "daily", None)
                    with RSIWarehouse.open_readonly(manifest.warehouse_path) as warehouse:
                        _, rows = warehouse.store.query_readonly("SELECT candidate_id FROM fact_candidate")
                    assert {row["candidate_id"] for row in rows} == set(daily["handoff"]["claimed_candidate_ids"])
                    formal = _run(manifest, "fast-heal", None)

                assert formal["handoff"]["status"] == "confirmed"
                if preview is not None:
                    preview_ids = preview["handoff"]["candidate_ids"]
                    assert len(preview_ids) == 2 and depth.candidate_id in preview_ids
                    assert daily["handoff"]["claimed_candidate_ids"] == []
                    assert formal["handoff"]["candidate_ids"] == preview_ids
                    assert formal["handoff"]["batch_id"] == preview["handoff"]["batch_id"]
                else:
                    incident, = daily["actionable_candidates"]
                    assert incident["imperativeRule"] == "Review deterministic workflow incident: ci_startup_failure."
                    assert incident["ownerCycle"] == "daily"
                    assert daily["handoff"]["candidate_ids"] == [incident["candidateId"]]
                    assert formal["handoff"]["candidate_ids"] == [depth.candidate_id]


    def test_daily_picks_up_l1_pending_evaluation_and_incomplete_bundle(self):
        state = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(state)
        bridge = EvidenceBridge(
            machine,
            evidence_resolver=InMemoryEvidenceResolver(
                {"pointer-1": _TRACE}, device_id="device-1", privacy_tier="work", scope_id="work_quarantine",
            ),
        )
        expected = {}
        for index, status in enumerate(("pending_eval", "incomplete_evidence")):
            candidate = machine.register_discovered(replace(
                _candidate(index), attribution_status="confirmed",
            ))
            observation = _observation()
            if status == "incomplete_evidence":
                observation["raw_pointers"] = []
            result = bridge.process(candidate.candidate_id, observation)
            assert result.bundle is not None
            assert result.candidate.status == status
            assert result.candidate.evidence_bundle_id == result.bundle.bundle_id
            assert result.candidate.next_action == "escalate_l2_daily"
            assert result.candidate.owner_cycle == "daily"
            expected[candidate.candidate_id] = status

        with RSIWarehouse(":memory:") as warehouse:
            picked_up, _ = _discover(warehouse, host_role="primary", state_store=state, owner_cycle="daily")
            l1, _ = _discover(warehouse, host_role="primary", state_store=state, owner_cycle="fast_heal")
        assert {item["candidateId"]: item["status"] for item in picked_up} == expected
        assert not l1


    def test_relay_recovery_only_reselects_changed_actionable_fingerprints(self):
        candidate = replace(_candidate(64), attribution_status="confirmed")
        state = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(state)
        state.save_candidate(candidate)
        cid = candidate.candidate_id
        state.claim_candidate_handoff_batch("fast", "fast_heal", [cid], now_utc_ms=1)
        machine.park_incomplete_evidence(cid, ("source_observation_missing",))
        state.confirm_candidate_handoff_batch("fast", now_utc_ms=2)
        with RSIWarehouse(":memory:") as warehouse:
            first, _ = _discover(warehouse, host_role="primary", state_store=state, owner_cycle="daily", now_utc_ms=3)
            self.assertEqual([item["candidateId"] for item in first], [cid])
            handoff = _handoff_batch_id("daily", (cid,), {})
            state.confirm_candidate_handoff_batch(handoff, now_utc_ms=4)
            observation = _observation()
            fingerprint = _inspect_same_domain_evidence(
                warehouse, state.get_candidate(cid), None, PrivacyGuard(), explicit_observation=observation,
            )[0]
            state.record_relay_updates([cid], status_by_candidate={cid: "waiting_new_evidence"}, now_utc_ms=4,
                                       fingerprint_by_candidate={cid: fingerprint})

            def preview(explicit):
                return _discover(warehouse, host_role="primary", state_store=state, owner_cycle="daily",
                                 precheck=True, explicit_observations=explicit)[0]

            self.assertEqual(preview({}), [])
            self.assertEqual(preview({cid: observation}), [])
            changed = {**observation, "user_intent": "Review the revised guidance."}
            self.assertEqual([item["candidateId"] for item in preview({cid: changed})], [cid])

    def test_expired_l1_and_native_daily_claims_recover_in_their_own_lanes(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "warehouse.db"
            l1 = _candidate(65)
            native = replace(_candidate(66), owner_cycle="daily")
            with RSIWarehouse(path) as warehouse:
                state = SQLiteStateStoreAdapter(warehouse.store)
                machine = EvolutionStateMachine(state)
                for candidate in (l1, native):
                    machine.register_discovered(candidate)
                    state.claim_candidate_handoff_batch(
                        candidate.owner_cycle, candidate.owner_cycle, [candidate.candidate_id],
                        now_utc_ms=1, lease_duration_ms=10,
                    )
                    machine.park_incomplete_evidence(candidate.candidate_id, ("source_observation_missing",))
                active = state.plan_daily_relay_lanes(now_utc_ms=10)
                self.assertEqual(active["known_l1"], ())
                self.assertEqual(active["selected"], ())
                self.assertEqual(state.list_relays(), ())
            with RSIWarehouse(path) as warehouse:
                state = SQLiteStateStoreAdapter(warehouse.store)
                preview = state.plan_daily_relay_lanes(now_utc_ms=11)
                self.assertEqual(state.recover_candidate_handoff_claims(now_utc_ms=11), ("daily", "fast_heal"))
                lanes = state.plan_daily_relay_lanes(now_utc_ms=11)
                self.assertEqual(preview, lanes)
                self.assertEqual([c.candidate_id for c in lanes["known_l1"]], [l1.candidate_id])
                self.assertEqual([c.candidate_id for c in lanes["selected_l1"]], [l1.candidate_id])
                self.assertEqual([c.candidate_id for c in lanes["selected_autonomous"]], [native.candidate_id])
                state.claim_candidate_handoff_batch(
                    "recovery", "daily", [c.candidate_id for c in lanes["selected"]], now_utc_ms=11,
                )
                state.confirm_candidate_handoff_batch("recovery", now_utc_ms=12)
                record, = state.list_relays()
                self.assertEqual(record["sourceBatchId"], "fast_heal")

    def test_omitting_evidence_fingerprint_preserves_previous_relay_fingerprint(self):
        state = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(state)
        cid = machine.register_discovered(_candidate(67)).candidate_id
        machine.park_incomplete_evidence(cid, ("source_observation_missing",))
        statuses = {cid: "waiting_new_evidence"}
        state.record_relay_updates([cid], status_by_candidate=statuses, now_utc_ms=1,
                                   fingerprint_by_candidate={cid: "original-fingerprint"})
        for options in ({}, {"fingerprint_by_candidate": {"other": "different"}}):
            with self.subTest(options=options):
                state.record_relay_updates([cid], status_by_candidate=statuses, now_utc_ms=2, **options)
                record, = state.list_relays()
                self.assertEqual(record["lastEvidenceFingerprint"], "original-fingerprint")
                self.assertEqual(record["lastProcessedAtUtcMs"], 2)

    def test_handoff_claim_is_released_when_packet_write_fails(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            runtime = root / "runtime"
            runtime.mkdir()
            sources = {
                kind: {"enabled": False, "paths": [], "max_files_per_run": 10}
                for kind in SOURCE_KINDS
            }

            def initialize(path):
                with RSIWarehouse(path):
                    pass

            manifest = bootstrap_host_manifest(
                "primary",
                device_id="test-primary",
                runtime_root=runtime,
                state_root=root / "state",
                sources=sources,
                warehouse_initializer=initialize,
            )
            candidate = _candidate(62, confidence="high")
            with patch(
                "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
                return_value=(candidate,),
            ), patch(
                "rsi_evolution.runner._process_candidate_evidence",
                return_value=[],
            ), patch(
                "rsi_evolution.runner._write_private_json",
                side_effect=OSError("simulated atomic write failure"),
            ), patch.object(
                SQLiteStateStoreAdapter, "confirm_candidate_handoff_batch",
            ) as confirm:
                with self.assertRaisesRegex(OSError, "simulated atomic write failure"):
                    _run(manifest, "fast-heal", None)
                confirm.assert_not_called()

            with RSIWarehouse(manifest.warehouse_path) as warehouse:
                state = SQLiteStateStoreAdapter(warehouse.store)
                preview = state.preview_pending_candidates(
                    owner_cycle="fast_heal", now_utc_ms=2_000_000_000_000,
                )
            assert [item.candidate_id for item in preview] == [candidate.candidate_id]


    def test_due_grey_zone_item_wakes_daily_cycle(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            runtime = root / "runtime"
            runtime.mkdir()
            sources = {
                kind: {"enabled": False, "paths": [], "max_files_per_run": 10}
                for kind in SOURCE_KINDS
            }

            def initialize(path):
                with RSIWarehouse(path):
                    pass

            manifest = bootstrap_host_manifest(
                "primary",
                device_id="test-primary",
                runtime_root=runtime,
                state_root=root / "state",
                sources=sources,
                warehouse_initializer=initialize,
            )
            with patch(
                "rsi_evolution.runner._grey_zone_summary",
                return_value={"count": 1, "top": [{"jev_band": "grey_zone", "count": 2}]},
            ):
                packet = _run(manifest, "daily", None)
            assert packet["cycle_plan"]["due_grey_zone_items"] == 1
            assert packet["recommended_action"] == "wake_agent"


    def test_configured_cycle_synthesizers_are_invoked_and_candidates_persisted(self):
        dossier = SessionDossierDraft(
            dossier_id="dossier-synthesizer-test",
            session_key=SessionKey("device-1", "pi", "session-1"),
            privacy_tier="work",
            scope_id="work_quarantine",
            user_intent="Reduce repeated validation failures.",
            tool_summary=ToolSummary(total_calls=2, error_calls=1),
            skill_exposures=(),
            raw_pointers=(),
        )

        class FakeStore:
            def query_readonly(self, *_args, **_kwargs):
                return [], [{"session_sk": 1}]

        class FakeWarehouse:
            store = FakeStore()

            def build_dossier_draft(self, _session_sk):
                return dossier

            def run_query(self, _view, **_kwargs):
                return {"rows": []}

        plan = {
            "artifact": "test-cycle",
            "status": "ready",
            "responsibility": "test",
            "outputs": (),
        }
        ledger = {"open_count": 0, "ready_for_verification": 0}
        state = InMemoryStateStoreAdapter()
        daily = _cycle_artifact(
            FakeWarehouse(),
            "daily",
            plan=plan,
            candidates=[],
            evidence_results=[],
            ledger=ledger,
            source_diagnostics={},
            state_store=state,
            semantic_synthesizer=lambda _dossier, _context: "Constrain validation retry loops.",
        )
        weekly = _cycle_artifact(
            FakeWarehouse(),
            "weekly",
            plan=plan,
            candidates=[],
            evidence_results=[],
            ledger=ledger,
            source_diagnostics={},
            state_store=state,
            skillopt_refiner=lambda _dossier, _exposure, _context: "Clarify the validation contract.",
        )

        assert daily["metrics"]["semantic_adapter_invoked"] is True
        assert weekly["metrics"]["skillopt_adapter_invoked"] is True
        assert daily["adapter_mode"] == "configured_synthesizer"
        assert weekly["adapter_mode"] == "configured_synthesizer"
        assert {candidate.owner_cycle for candidate in state.list_candidates()} == {"daily", "weekly"}


    def test_source_diagnostics_use_all_five_explicit_states(self):
        assert classify_source_status(configured=False) == "not_configured"
        assert classify_source_status(configured=True, coverage="stale") == "missing_coverage"
        assert classify_source_status(configured=True, coverage="complete") == "idle"
        assert classify_source_status(configured=True, busy=True) == "busy_lock"
        assert classify_source_status(configured=True, error=True) == "failed"


    def test_formal_evidence_requires_a_verified_bundle_and_explicitly_parks_gaps(self):
        state = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(state)
        confirmed = machine.register_discovered(
            candidate_from_discovery(
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                privacy_tier="work",
                scope_id="work_quarantine",
                target_ref="AGENTS.md",
                imperative_rule="Review the evidence-backed workflow event.",
                natural_key={"event": "confirmed"},
                attribution_status="confirmed",
                confidence="high",
            )
        )
        unverified = machine.register_discovered(
            candidate_from_discovery(
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                privacy_tier="work",
                scope_id="work_quarantine",
                target_ref="AGENTS.md",
                imperative_rule="Review the unverified workflow event.",
                natural_key={"event": "unverified"},
                attribution_status="pending_verification",
            )
        )
        resolver = InMemoryEvidenceResolver(
            {"pointer-1": _TRACE},
            device_id="device-1",
            privacy_tier="work",
            scope_id="work_quarantine",
        )
        scorer = {
            "name": "candidate-admission-smoke",
            "scopeMode": "task",
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.8,
            "x-rules": [{"kind": "minLength", "field": "userIntent", "value": 2}],
        }

        results = _process_candidate_evidence(
            state,
            (confirmed.candidate_id, unverified.candidate_id),
            observations={confirmed.candidate_id: _observation()},
            evidence_resolver=resolver,
            scorer_specs=(scorer,),
        )
        assert results[0]["status"] == "scored_ready"
        assert results[0]["evidence_bundle_id"]
        assert results[1]["status"] == "incomplete_evidence"
        assert results[1]["blocked_reason"] == "attribution_not_confirmed"
        assert results[1]["evidence_bundle_id"] is None


    def test_formal_run_routes_verified_candidate_through_canonical_evidence_and_scoring(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            runtime = root / "runtime"
            runtime.mkdir()
            sources = {
                kind: {"enabled": False, "paths": [], "max_files_per_run": 10}
                for kind in SOURCE_KINDS
            }

            def initialize(path):
                with RSIWarehouse(path):
                    pass

            manifest = bootstrap_host_manifest(
                "primary",
                device_id="test-primary",
                runtime_root=runtime,
                state_root=root / "state",
                sources=sources,
                warehouse_initializer=initialize,
            )
            candidate = candidate_from_discovery(
                origin_source="fast_sql",
                discovery_method="deterministic_sql",
                privacy_tier="work",
                scope_id="work_quarantine",
                target_ref="AGENTS.md",
                imperative_rule="Review the evidence-backed workflow event.",
                natural_key={"event": "formal-run-confirmed"},
                attribution_status="confirmed",
                confidence="high",
                evidence_summary={
                    "sampleSize": 10,
                    "denominator": 10,
                    "errorEventCount": 2,
                    "eventRefs": ["event-0123456789abcdef"],
                },
            )
            resolver = InMemoryEvidenceResolver(
                {"pointer-1": _TRACE},
                device_id="device-1",
                privacy_tier="work",
                scope_id="work_quarantine",
            )
            scorer = {
                "name": "candidate-admission-smoke",
                "scopeMode": "task",
                "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
                "passingScore": 0.8,
                "x-rules": [{"kind": "minLength", "field": "userIntent", "value": 2}],
            }

            with patch(
                "rsi_evolution.runner.FastSQLDiscoveryAdapter.discover",
                return_value=(candidate,),
            ):
                preview = _run(
                    manifest,
                    "fast-heal",
                    None,
                    precheck=True,
                )
                packet = _run(
                    manifest,
                    "fast-heal",
                    None,
                    evidence_observations={candidate.candidate_id: _observation()},
                    evidence_resolver=resolver,
                    scorer_specs=(scorer,),
                )

            metric = preview["cycle_artifact"]["metrics"]["attributable_failure_metrics"][0]
            assert metric == {
                "failed_call_count": 2,
                "denominator": 10,
                "sample_size": 10,
                "attributable_failed_call_rate": 0.2,
            }
            assert candidate.evidence_summary["eventRefs"] == ("event-0123456789abcdef",)
            assert packet["candidate_evidence"][0]["status"] == "incomplete_evidence"
            assert packet["candidate_evidence"][0]["blocked_reason"] == "source_observation_missing"


    def test_missing_handoff_and_ci_sources_include_sanitized_local_guidance(self):
        diagnostics = source_coverage_diagnostics({}, {})
        assert diagnostics["sources"]["handoff"]["status"] == "not_configured"
        assert diagnostics["sources"]["ci"]["status"] == "not_configured"
        assert "local sanitized" in diagnostics["sources"]["handoff"]["ingestion_guidance"]
        assert "local CI summary" in diagnostics["sources"]["ci"]["ingestion_guidance"]
