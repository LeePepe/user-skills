"""W3-A discovery and fail-closed evolution state-machine contracts."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from rsi_control.evidence_models import ScorerResult
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.discovery import (
    FastSQLDiscoveryAdapter,
    SkillOptDiscoveryAdapter,
    SlowSemanticDiscoveryAdapter,
)
from rsi_evolution.models import CANDIDATE_STATUSES, CandidateRecord
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import InMemoryStateStoreAdapter
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors.copilot_cli import CopilotCLICollectorAdapter
from rsi_warehouse.models import SessionDossierDraft, SessionKey, ToolSummary
from rsi_warehouse.rebuild import activate_attribution_version, execute_isolated_rebuild


class _QueryWarehouse(RSIWarehouse):
    def __init__(self) -> None:
        self.rows = {
            "v_ads_unobserved_rule_refs_30d": [
                {
                    "rule_id": "rule-1", "skill_slug": "skill-a", "privacy_tier": "public",
                    "scope_id": "global_public", "unobserved_confirmed": 1,
                }
            ],
            "session_grain_summary": [],
            "dws_skill_daily": [],
        }

    def run_query(self, view, **kwargs):
        return {"rows": list(self.rows.get(view, ())), "row_count": len(self.rows.get(view, ()))}


def _dossier(index: int, errors: int = 1) -> SessionDossierDraft:
    return SessionDossierDraft(
        dossier_id=f"dossier-{index}",
        session_key=SessionKey("device-1", "pi", f"session-{index}"),
        privacy_tier="work",
        scope_id="work-scope",
        user_intent="Reduce repeated errors",
        tool_summary=ToolSummary(total_calls=2, error_calls=errors),
        skill_exposures=(),
        raw_pointers=(),
    )


def _candidate(candidate_id: str = "candidate-1", *, status: str = "discovered") -> CandidateRecord:
    ready = status in ("scored_ready", "promoted_to_outcome", "needs_owner_decision")
    return CandidateRecord(
        candidate_id=candidate_id,
        origin_source="manual",
        discovery_method="human_manual",
        privacy_tier="public",
        scope_id="global_public",
        target_kind="public_skill",
        target_ref="skill-a",
        action_scope="in_skill_autonomous",
        requires_owner=False,
        imperative_rule="Verify the candidate lifecycle.",
        status=status,
        evidence_bundle_id="bundle-1" if ready else None,
        scorer_result=(
            {"scorerSlug": "test", "verdict": "scored", "score": 0.9,
             "passingScore": 0.5, "passed": True, "label": "pass"}
            if ready else None
        ),
    )


class DiscoveryContractTests(unittest.TestCase):
    def test_verified_rebuild_keeps_clean_live_partitions_but_blocks_mixed_versions(self) -> None:
        t0 = 1_800_000_000_000
        day = 86_400_000
        with tempfile.TemporaryDirectory() as raw, RSIWarehouse(":memory:") as warehouse:
            store = warehouse.store
            adapter = FastSQLDiscoveryAdapter(warehouse)

            def ingest(session, slug, occurred_at, ingested_at):
                source = Path(raw) / f"{session}.jsonl"
                source.write_text(json.dumps({
                    "type": "tool.execution_complete",
                    "timestamp_utc_ms": occurred_at,
                    "privacy_tier": "work",
                    "scope_id": "repo",
                    "data": {
                        "sessionId": session,
                        "toolName": "bash",
                        "toolCallId": "script-call",
                        "arguments": {"command": f"python skills/{slug}/scripts/check.py"},
                        "success": False,
                        "exitCode": 1,
                    },
                }) + "\n", encoding="utf-8")
                if not store.query_readonly(
                    "SELECT 1 FROM dim_skill_version WHERE skill_slug = ?", (slug,),
                )[1]:
                    store.upsert_skill_version_scd2(slug, "work", "repo", "a" * 64, 0)
                warehouse.ingest(CopilotCLICollectorAdapter().collect(
                    source, device_id="device-1", now_utc_ms=ingested_at,
                ))

            def skills():
                return {
                    item.target_ref: item for item in adapter.discover()
                    if item.target_ref.startswith("skills/")
                }

            historical = "skills/historical-skill/SKILL.md"
            live = "skills/live-skill/SKILL.md"
            ingest("historic", "historical-skill", t0, t0)
            clean = skills()[historical]
            self.assertEqual((clean.owner_cycle, clean.attribution_status), ("fast_heal", "confirmed"))
            self.assertEqual(clean.evidence_summary["errorEventCount"], 1)
            self.assertTrue(clean.evidence_summary["eventRefs"])

            # Model contaminated attribution metadata without touching stored DWS counts.
            with store.transaction() as conn:
                conn.execute("UPDATE fact_skill_exposure SET attribution_version = 'legacy_bad'")
            blocked = skills()[historical]
            self.assertEqual((blocked.owner_cycle, blocked.attribution_status), ("daily", "legacy_unverified"))
            self.assertFalse(blocked.evidence_summary)

            execute_isolated_rebuild(store, target_version="rebuilt", run_id="run-rebuilt", now_utc_ms=t0 + 1)
            activate_attribution_version(store, target_version="rebuilt", run_id="run-rebuilt")
            ingest("historical-recurrence", "historical-skill", t0 + 1, t0 + day)
            ingest("after-rebuild", "live-skill", t0 + day, t0 + day)
            ingest("late-same-partition", "live-skill", t0 + day + 1, t0 + day + 1)
            ingest("untrusted-after-rebuild", "mixed-skill", t0 + day, t0 + day)
            with store.transaction() as conn:
                conn.execute("""
                    UPDATE fact_tool_event SET attribution_version = 'legacy_unknown'
                    WHERE session_sk IN (
                        SELECT session_sk FROM fact_session
                        WHERE external_session_id = 'untrusted-after-rebuild'
                    )
                """)

            found = skills()
            self.assertEqual(set(found), {historical, live})
            self.assertTrue(all(
                item.owner_cycle == "fast_heal" and item.attribution_status == "confirmed"
                for item in found.values()
            ))
            self.assertEqual(found[historical].evidence_summary["errorEventCount"], 1)
            self.assertEqual(found[historical].evidence_summary["eventRefs"], clean.evidence_summary["eventRefs"])
            self.assertEqual(found[live].evidence_summary["errorEventCount"], 2)
            self.assertEqual(len(found[live].evidence_summary["eventRefs"]), 2)
            self.assertIn(live, {
                item.target_ref for item in FastSQLDiscoveryAdapter(warehouse, query_limit=1).discover()
            })

    def test_workflow_incident_identity_includes_device_and_channel(self) -> None:
        warehouse = _QueryWarehouse()
        warehouse.rows["v_ads_unobserved_rule_refs_30d"] = []
        base = {
            "anomaly_kind": "ci_startup_failure", "flow_event_natural_id": "same-event",
            "device_id": "device-a", "channel_name": "pr_review", "event_date_cst": "2026-12-13",
        }
        warehouse.rows["v_ads_workflow_incidents"] = [
            base, dict(base, device_id="device-b"), dict(base, channel_name="other"),
        ]
        self.assertEqual(len(FastSQLDiscoveryAdapter(warehouse).discover()), 3)

    def test_all_tracks_emit_stable_unscored_discoveries(self) -> None:
        fast = FastSQLDiscoveryAdapter(_QueryWarehouse())
        slow = SlowSemanticDiscoveryAdapter(lambda dossier, context: "Constrain retry loops", stratified_target_rate=1.0, random_baseline_rate=0.0)
        skillopt = SkillOptDiscoveryAdapter(lambda dossier, exposure, context: "Refine the scoped skill")
        dossiers = tuple(_dossier(i) for i in range(3))
        for adapter, args in ((fast, ()), (slow, (dossiers,)), (skillopt, (dossiers,))):
            first = adapter.discover(*args)
            second = adapter.discover(*args)
            self.assertTrue(first)
            self.assertEqual(first, second)
            self.assertEqual(len({item.candidate_id for item in first}), len(first))
            self.assertTrue(all(item.status == "discovered" and item.scorer_result is None for item in first))

    def test_slow_sampling_and_skillopt_order_are_deterministic(self) -> None:
        dossiers = tuple(_dossier(i, errors=i % 2) for i in range(20))
        slow = SlowSemanticDiscoveryAdapter(lambda d, c: "Sampled recommendation", stratified_target_rate=0.1, random_baseline_rate=0.1)
        self.assertLessEqual(len(slow.discover(dossiers)), 4)
        skillopt = SkillOptDiscoveryAdapter(lambda d, e, c: f"Refine {d.dossier_id}", max_workers=4)
        result = skillopt.discover(dossiers)
        self.assertEqual(tuple(x.candidate_id for x in result), tuple(sorted(x.candidate_id for x in result)))


class CandidateAndOutcomeFSMTests(unittest.TestCase):
    def test_candidate_fail_closed_transitions_and_incomplete_evidence(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        discovered = machine.register_discovered(_candidate())
        with self.assertRaises(ValueError):
            replace(discovered, scorer_result={
                "scorerSlug": "x", "verdict": "scored", "score": 0.9,
                "passingScore": 0.5, "passed": True, "label": "pass",
            })
        drafted = machine.attach_draft_evidence(discovered.candidate_id, "draft-1")
        self.assertEqual(machine.attach_draft_evidence(discovered.candidate_id, "draft-1"), drafted)
        bundle = PrivacyGuard().promote_draft({
            "schemaVersion": "rsi-spec/v1", "draftId": "draft-1", "evalKind": "candidate_admission",
            "deviceId": "device-1", "privacyTier": "public", "scopeId": "global_public",
            "sourceObservationIds": ["obs-1"], "dossier": None, "userIntent": "Check candidate",
            "toolEvents": [], "skillVersions": [], "artifacts": {"diff": None, "verifyOutput": None, "rawPointers": []},
            "zeroPiiVerified": False, "scorable": False, "missingArtifacts": ["rawPointers"],
            "assembledAtUtcMs": 1,
        })
        incomplete = machine.attach_evidence_and_score(discovered.candidate_id, bundle, None)
        self.assertEqual(incomplete.status, "incomplete_evidence")
        self.assertEqual(
            machine.attach_draft_evidence(discovered.candidate_id, "draft-1"),
            incomplete,
        )

    def test_outcome_dual_axis_and_double_replay(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        store.save_candidate(_candidate("candidate-ready", status="scored_ready"))
        promoted = machine.promote_to_outcome("candidate-ready", "outcome-1", occurred_at_utc_ms=1_000)
        self.assertEqual(promoted.status, "promoted_to_outcome")
        self.assertEqual(machine.promote_to_outcome("candidate-ready", "outcome-1").status, "promoted_to_outcome")
        machine.transition_outcome("outcome-1", "confirmed", "unchanged", "test", "bundle-1", 1_001, "confirmed")
        machine.transition_outcome("outcome-1", "intervened", "pr_opened", "test", "bundle-1", 1_002, "pr")
        machine.transition_outcome("outcome-1", "awaiting_exposure", "deployed", "test", "bundle-1", 1_003, "deployed", "a" * 40)
        first = machine.record_verification_exposure("outcome-1", "exposure-1")
        second = machine.record_verification_exposure("outcome-1", "exposure-1")
        self.assertEqual(first, second)
        self.assertEqual(machine.store.get_outcome("outcome-1").fixed_commit_sha, "a" * 40)

    def test_candidate_status_space_and_illegal_transition(self) -> None:
        self.assertIn("pending_eval", CANDIDATE_STATUSES)
        self.assertIn("privacy_blocked", CANDIDATE_STATUSES)
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        store.save_candidate(_candidate())
        with self.assertRaises(ValueError):
            machine.promote_to_outcome("candidate-1", "outcome-x")
        with self.assertRaises(ValueError):
            ScorerResult("x", "scored", 2.0, 0.5, True, "bad")

    def test_wave3_owner_gate_terminal_replay_recovery_and_rollback(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        owner_candidate = _candidate("owner", status="needs_owner_decision")
        store.save_candidate(owner_candidate)
        with self.assertRaises(ValueError):
            machine.create_outcome("owner", "owner-outcome")
        self.assertEqual(
            machine.promote_to_outcome("owner", "owner-outcome", owner_approved=True).status,
            "promoted_to_outcome",
        )

        for status in ("rejected", "expired"):
            terminal = _candidate(f"{status}-candidate", status=status)
            store.save_candidate(terminal)
            with self.assertRaises(ValueError):
                machine.attach_draft_evidence(terminal.candidate_id, "draft")

        ready = _candidate("recovery", status="scored_ready")
        store.save_candidate(ready)
        first = machine.create_outcome("recovery", "recovery-outcome", occurred_at_utc_ms=10)
        store.save_candidate(ready)  # simulate the crash before the candidate promotion write
        self.assertEqual(
            machine.create_outcome("recovery", "recovery-outcome", occurred_at_utc_ms=10), first
        )
        self.assertEqual(store.get_candidate("recovery").status, "promoted_to_outcome")

        machine.transition_outcome("recovery-outcome", "confirmed", "unchanged", "test", "bundle-1", 11, "confirm")
        with self.assertRaises(ValueError):
            machine.transition_outcome(
                "recovery-outcome", "confirmed", "unchanged", "test", "bundle-1", 11, "confirm", "a" * 40
            )

        rollback_store = InMemoryStateStoreAdapter()
        rollback_machine = EvolutionStateMachine(rollback_store)
        rollback_store.save_candidate(_candidate("rollback", status="scored_ready"))
        rollback_machine.promote_to_outcome("rollback", "rollback-outcome", occurred_at_utc_ms=20)
        rollback_machine.transition_outcome("rollback-outcome", "confirmed", "unchanged", "test", "bundle-1", 21, "confirm")
        rollback_machine.transition_outcome("rollback-outcome", "intervened", "pr_opened", "test", "bundle-1", 22, "open")
        rollback_machine.transition_outcome("rollback-outcome", "awaiting_exposure", "deployed", "test", "bundle-1", 23, "deploy", "b" * 40)
        for index in range(5):
            rollback_machine.record_verification_exposure("rollback-outcome", f"exposure-{index}")
        rollback_machine.transition_outcome("rollback-outcome", "preliminary", "deployed", "test", "bundle-1", 24, "preliminary")
        rollback_machine.transition_outcome("rollback-outcome", "verified", "deployed", "test", "bundle-1", 25, "verified")
        with self.assertRaises(ValueError):
            rollback_machine.transition_outcome("rollback-outcome", "inconclusive", "deployed", "test", "bundle-1", 26, "bad rollback")
        self.assertEqual(
            rollback_machine.transition_outcome(
                "rollback-outcome", "inconclusive", "rollback_requested", "test", "bundle-1", 27, "rollback"
            ).evaluation_state,
            "inconclusive",
        )


if __name__ == "__main__":
    unittest.main()
