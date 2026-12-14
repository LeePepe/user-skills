"""Regression contracts for non-consuming prechecks and RSI cycle routing."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from unittest.mock import patch

from rsi_control.privacy_guard import InMemoryEvidenceResolver
from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_evolution.cycles import build_cycle_plan, classify_source_status, source_coverage_diagnostics
from rsi_evolution.discovery.base import candidate_from_discovery
from rsi_evolution.runner import _discover, _process_candidate_evidence, _run
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import InMemoryStateStoreAdapter
from rsi_warehouse import RSIWarehouse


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


def test_precheck_is_repeatable_and_does_not_register_candidates():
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


def test_cycle_plans_are_distinct_and_higher_tiers_wake_independently():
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


def test_cycle_plans_deduplicate_cross_cycle_fixes_and_respect_auxiliary_boundary():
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


def test_formal_runner_writes_a_distinct_artifact_for_each_cycle():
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
        packets = [
            _run(manifest, mode, None)
            for mode in ("fast-heal", "daily", "weekly", "monthly")
        ]
        assert len({packet["cycle_artifact"]["name"] for packet in packets}) == 4
        assert all(packet["cycle_plan"]["owner_cycle"] == packet["mode"].replace("-", "_") for packet in packets)
        assert all(packet["recommended_action"] == "skip_idle" for packet in packets)
        assert packets[0]["cycle_artifact"]["metrics"]["shared_telemetry"]["priority"] == "low"
        assert packets[1]["cycle_artifact"]["metrics"]["semantic_adapter_status"] == "offline_no_model"
        assert packets[2]["cycle_artifact"]["metrics"]["skillopt_adapter_status"] == "offline_no_model"


def test_source_diagnostics_use_all_five_explicit_states():
    assert classify_source_status(configured=False) == "not_configured"
    assert classify_source_status(configured=True, coverage="stale") == "missing_coverage"
    assert classify_source_status(configured=True, coverage="complete") == "idle"
    assert classify_source_status(configured=True, busy=True) == "busy_lock"
    assert classify_source_status(configured=True, error=True) == "failed"


def test_formal_evidence_requires_a_verified_bundle_and_explicitly_parks_gaps():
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


def test_formal_run_routes_verified_candidate_through_canonical_evidence_and_scoring():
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
        evidence = packet["candidate_evidence"][0]
        assert evidence["status"] == "scored_ready"
        assert evidence["evidence_bundle_id"]
        assert packet["actionable_count"] == 1


def test_missing_handoff_and_ci_sources_include_sanitized_local_guidance():
    diagnostics = source_coverage_diagnostics({}, {})
    assert diagnostics["sources"]["handoff"]["status"] == "not_configured"
    assert diagnostics["sources"]["ci"]["status"] == "not_configured"
    assert "local sanitized" in diagnostics["sources"]["handoff"]["ingestion_guidance"]
    assert "local CI summary" in diagnostics["sources"]["ci"]["ingestion_guidance"]
