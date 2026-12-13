"""G-02 W3 extension: discovery and evolution double-replay produce zero drift."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
import hashlib
import unittest

from rsi_evolution.discovery import FastSQLDiscoveryAdapter, SkillOptDiscoveryAdapter, SlowSemanticDiscoveryAdapter
from rsi_evolution.models import CandidateRecord
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import InMemoryStateStoreAdapter, SQLiteStateStoreAdapter
from rsi_control.evidence_models import ScorerResult
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.store import SQLiteWALStore
from rsi_warehouse.models import SessionDossierDraft, SessionKey, SkillExposureSummary, ToolSummary


class _FastWarehouse(RSIWarehouse):
    def __init__(self):
        self.rows = {}

    def run_query(self, view, **kwargs):
        if view in self.rows:
            return {"rows": self.rows[view]}
        if view == "v_ads_unobserved_rule_refs_30d":
            return {"rows": [{
                "rule_id": "rule-1", "skill_slug": "skill-a", "privacy_tier": "public",
                "scope_id": "global_public", "unobserved_confirmed": 1,
            }]}
        return {"rows": []}


def _dossier() -> SessionDossierDraft:
    return SessionDossierDraft(
        dossier_id="dossier-gate", session_key=SessionKey("device-1", "pi", "session-gate"),
        privacy_tier="single_repo", scope_id="repo-1", user_intent="Reduce errors",
        tool_summary=ToolSummary(2, 1),
        skill_exposures=(SkillExposureSummary("skill-a", 1),), raw_pointers=(),
    )


class EvolutionDoubleReplayGateTests(unittest.TestCase):
    def test_all_discovery_adapters_have_zero_id_drift(self) -> None:
        dossier_tuple = (_dossier(),)
        adapters = (
            (FastSQLDiscoveryAdapter(_FastWarehouse()), ()),
            (SlowSemanticDiscoveryAdapter(lambda d, c: "Improve the repeated error path", stratified_target_rate=1.0), (dossier_tuple,)),
            (SkillOptDiscoveryAdapter(lambda d, e, c: "Refine the scoped skill"), (dossier_tuple,)),
        )
        for adapter, args in adapters:
            with self.subTest(track=adapter.track_name):
                before = adapter.discover(*args)
                after = adapter.discover(*args)
                self.assertEqual(tuple(x.candidate_id for x in before), tuple(x.candidate_id for x in after))
                self.assertEqual(len(before), len(after))

    def test_fast_sql_preserves_daily_pk_and_skillless_session_targets(self) -> None:
        warehouse = _FastWarehouse()
        scopes = (("public", "global_public"), ("work", "work-scope"), ("single_repo", "repo-scope"))
        daily = [
            {"event_date_cst": date, "device_id": device, "skill_version_sk": version,
             "skill_slug": slug, "model_harness_sk": harness, "privacy_tier": tier, "scope_id": scope,
             "exposure_count": 2, "error_count": 1, "refreshed_at_utc_ms": 1_000}
            for date, device, (version, slug), harness, (tier, scope) in product(
                ("1970-01-01", "1970-01-02"), ("device-1", "device-2"),
                ((1, "code-review"), (2, "code-review"), (3, "skill-contract")), (1, 2), scopes,
            )
        ]
        # Slug-only rows retain a stable identity; truly skillless rows use AGENTS.md.
        daily.extend([
            dict(daily[0], skill_version_sk=None, skill_slug="slug-only"),
            dict(daily[0], skill_version_sk=None, skill_slug=None),
        ])
        warehouse.rows = {
            "v_ads_unobserved_rule_refs_30d": [], "dws_skill_daily": daily,
            "session_grain_summary": [
                {"device_id": "device-1", "privacy_tier": tier, "scope_id": scope,
                 "tool_events": 4, "tool_error_events": 1, "skill_slug": "must-be-ignored"}
                for tier, scope in scopes
            ],
        }
        adapter = FastSQLDiscoveryAdapter(warehouse)
        first = adapter.discover()
        self.assertEqual(len(first), len(daily) + len(scopes))
        self.assertEqual(len({item.candidate_id for item in first}), len(first))
        for item in first:
            if "tool retry" in item.imperative_rule or item.target_ref == "AGENTS.md":
                self.assertEqual((item.target_kind, item.target_ref), ("repo_agents_md", "AGENTS.md"))
            else:
                self.assertEqual(item.target_kind, "public_skill" if item.privacy_tier == "public" else "private_work_skill")
                self.assertIn(item.target_ref, ("skills/code-review/SKILL.md", "skills/skill-contract/SKILL.md", "skills/slug-only/SKILL.md"))
        for row in daily:
            row.update(error_count=2, refreshed_at_utc_ms=2_000)
        for row in warehouse.rows["session_grain_summary"]:
            row.update(tool_events=10, tool_error_events=3)
        self.assertEqual(tuple(item.candidate_id for item in first),
                         tuple(item.candidate_id for item in adapter.discover()))

    def test_candidate_outcome_events_and_exposures_have_zero_replay_drift(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = CandidateRecord(
            candidate_id="candidate-gate", origin_source="fast_sql",
            discovery_method="deterministic_sql", privacy_tier="public", scope_id="global_public",
            target_kind="public_skill", target_ref="skill-a", action_scope="in_skill_autonomous",
            requires_owner=False, imperative_rule="Verify deterministic idempotency",
            status="discovered", evidence_bundle_id=None, scorer_result=None,
        )
        first_count = len(machine.store.list_candidates())
        machine.register_discovered(candidate)
        drafted = machine.attach_draft_evidence(candidate.candidate_id, "draft-gate")
        scored = replace(
            drafted,
            status="scored_ready",
            evidence_bundle_id="bundle-gate",
            scorer_result={
                "scorerSlug": "gate", "verdict": "scored", "score": 0.9,
                "passingScore": 0.5, "passed": True, "label": "pass",
            },
        )
        store.save_candidate(scored)
        machine.promote_to_outcome(candidate.candidate_id, "outcome-gate", occurred_at_utc_ms=1_000)
        transitions = (
            ("confirmed", "unchanged", 1_001, "confirmed"),
            ("intervened", "pr_opened", 1_002, "opened"),
            ("awaiting_exposure", "deployed", 1_003, "deployed"),
        )
        for evaluation, deployment, at, reason in transitions:
            machine.transition_outcome(
                "outcome-gate", evaluation, deployment, "gate", "bundle-gate", at, reason,
                "b" * 40 if deployment == "deployed" else None,
            )
        machine.record_verification_exposure("outcome-gate", "exposure-gate")
        before_candidates = tuple(machine.store.list_candidates())
        before_outcomes = tuple(machine.store.list_outcomes())

        machine.register_discovered(candidate)
        machine.attach_draft_evidence(candidate.candidate_id, "draft-gate")
        machine.promote_to_outcome(candidate.candidate_id, "outcome-gate")
        for evaluation, deployment, at, reason in transitions:
            machine.transition_outcome(
                "outcome-gate", evaluation, deployment, "gate", "bundle-gate", at, reason,
                "b" * 40 if deployment == "deployed" else None,
            )
        machine.record_verification_exposure("outcome-gate", "exposure-gate")

        self.assertEqual(len(machine.store.list_candidates()), first_count + 1)
        self.assertEqual(tuple(machine.store.list_candidates()), before_candidates)
        self.assertEqual(tuple(machine.store.list_outcomes()), before_outcomes)
        outcome = machine.store.get_outcome("outcome-gate")
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(len(outcome.events), 3)
        self.assertEqual(len(outcome.unique_exposure_ids), 1)

    def test_real_sqlite_double_replay_and_refresh_have_zero_drift(self) -> None:
        warehouse = SQLiteWALStore(":memory:")
        try:
            state_store = SQLiteStateStoreAdapter(warehouse)
            raw = b"synthetic skill retry error\n"
            digest = hashlib.sha256(raw).hexdigest()
            with warehouse.transaction() as conn:
                now = 1_000
                conn.execute(
                    "INSERT OR IGNORE INTO dim_agent_host (agent_host, display_name, log_format, supports_skill_exposure, supports_token_usage, created_at_utc_ms) VALUES ('pi', 'g02', 'synthetic', 1, 0, ?)",
                    (now,),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO dim_model_harness (harness_type, model_id, provider_family, reasoning_level, created_at_utc_ms) VALUES ('g02', 'model', 'local', 'none', ?)",
                    (now,),
                )
                harness = conn.execute("SELECT model_harness_sk FROM dim_model_harness WHERE harness_type='g02'").fetchone()[0]
                conn.execute(
                    "INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('rsi-state-store-device', 'pi_session', 'pi', 'g02-session', ?, 'inode-g02', 'generation-g02', 'rsi-source://rsi-state-store-device/pi_session/g02-session', ?, ?, 'available', 'rsi-state-store-batch-v1')",
                    (digest, len(raw), now),
                )
                generation = conn.execute("SELECT generation_id FROM ods_source_generation WHERE generation_token='generation-g02'").fetchone()[0]
                conn.execute(
                    "INSERT INTO fact_session (device_id, agent_host, external_session_id, repo_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, event_date_cst, is_bare_chat, turn_count, total_input_tokens, total_output_tokens, source_generation_id, byte_offset_start, byte_offset_end, span_truncated, excerpt_sha256, ingest_batch_id, updated_at_utc_ms) VALUES ('rsi-state-store-device', 'pi', 'g02-session', NULL, 'public', 'global_public', ?, ?, ?, ?, '1970-01-01', 1, 0, 0, 0, ?, 0, ?, 0, ?, 'rsi-state-store-batch-v1', ?)",
                    (harness, now, now, now, generation, len(raw), digest, now),
                )
                session_sk = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='g02-session'").fetchone()[0]
                for index, skill_slug in enumerate(("code-review", "skill-contract")):
                    version = warehouse.upsert_skill_version_scd2(
                        skill_slug, "public", "global_public", f"{index + 1:064x}", 0,
                    )
                    conn.execute(
                        "INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, rule_id, model_harness_sk, exposure_kind, artifact_rel_path, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, post_exposure_errors, edit_churn_lines, exposure_tokens, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'rsi-state-store-device', 'pi', ?, ?, 'public', 'global_public', ?, 'resolved', NULL, ?, 'skill_md', ?, ?, ?, '1970-01-01', 1, 0, 0, ?, 0, ?, ?, 'rsi-state-store-batch-v1')",
                        (session_sk, f"exposure-{skill_slug}", skill_slug, version, harness,
                         f"skills/{skill_slug}/SKILL.md", now, now, generation, len(raw), digest),
                    )
            warehouse.set_warehouse_clock(3_000)
            self.assertEqual(warehouse.refresh_dws_skill_daily(refreshed_at_utc_ms=2_000), 2)
            adapter = FastSQLDiscoveryAdapter(RSIWarehouse(warehouse))
            first_discovery = adapter.discover()
            self.assertGreaterEqual(len(first_discovery), 2)
            self.assertEqual(len({item.candidate_id for item in first_discovery}), len(first_discovery))
            self.assertEqual(
                {item.target_ref for item in first_discovery},
                {"skills/code-review/SKILL.md", "skills/skill-contract/SKILL.md"},
            )
            self.assertTrue(all(item.target_kind == "public_skill" for item in first_discovery))
            self.assertNotIn("skills/AGENTS/SKILL.md", {item.target_ref for item in first_discovery})
            machine = EvolutionStateMachine(state_store)
            guard = PrivacyGuard()
            facade = RSIWarehouse(warehouse, promotion_verifier=guard.verify_promotion_proof)
            draft = facade.export_evidence_draft(
                session_ref=SessionKey("rsi-state-store-device", "pi", "g02-session"),
                eval_kind="candidate_admission", assembled_at_utc_ms=1_000, user_intent="Verify idempotency",
            )
            wire = draft.to_wire_dict()
            resolver = InMemoryEvidenceResolver()
            for pointer in wire["dossier"]["rawPointers"] + wire["artifacts"]["rawPointers"]:
                content = raw[pointer["byteStart"]:pointer["byteEnd"]]
                self.assertEqual(hashlib.sha256(content).hexdigest(), pointer["contentSha256"])
                resolver.register(pointer["refId"], content, device_id="rsi-state-store-device",
                                  privacy_tier="public", scope_id="global_public")
            bundle = guard.promote_draft(wire, evidence_resolver=resolver)
            self.assertTrue(bundle.zero_pii_verified and bundle.evidence_complete and bundle.scorable)
            self.assertEqual(bundle.missing_artifacts, ())
            canonical_json, proof = guard.issue_promotion_proof(bundle)
            warehouse.record_evidence_bundle(canonical_json, "rsi-state-store-batch-v1", promotion_proof=proof)
            scorer = ScorerResult("g02", "scored", 0.9, 0.5, True, "pass")

            def replay(candidates):
                for candidate in candidates:
                    outcome_id = f"outcome-{candidate.candidate_id}"
                    machine.register_discovered(candidate)
                    machine.attach_draft_evidence(candidate.candidate_id, draft.draft_id)
                    machine.attach_evidence_and_score(candidate.candidate_id, bundle, scorer)
                    machine.promote_to_outcome(candidate.candidate_id, outcome_id, occurred_at_utc_ms=1_000)
                    for evaluation, deployment, at, reason in (
                        ("confirmed", "unchanged", 1_001, "confirmed"),
                        ("intervened", "pr_opened", 1_002, "opened"),
                        ("awaiting_exposure", "deployed", 1_003, "deployed"),
                    ):
                        machine.transition_outcome(outcome_id, evaluation, deployment, "gate", bundle.bundle_id,
                                                   at, reason, "b" * 40 if deployment == "deployed" else None)
                    skill_slug = candidate.target_ref.split("/")[1]
                    machine.record_verification_exposure(outcome_id, f"exposure-{skill_slug}")

            replay(first_discovery)
            before_candidates = tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall())
            before_outcomes = tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_evolution_outcome ORDER BY outcome_id").fetchall())
            before_events = tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_outcome_event ORDER BY event_id").fetchall())
            before_exposures = tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_outcome_verification_exposure ORDER BY outcome_id, exposure_id").fetchall())
            self.assertEqual(warehouse.refresh_dws_skill_daily(refreshed_at_utc_ms=3_000), 2)
            self.assertEqual(
                {row[0] for row in warehouse._conn.execute("SELECT refreshed_at_utc_ms FROM dws_skill_daily")},
                {3_000},
            )
            second_discovery = adapter.discover()
            self.assertEqual(tuple(item.candidate_id for item in first_discovery), tuple(item.candidate_id for item in second_discovery))
            self.assertEqual((len(before_candidates), len(before_outcomes), len(before_events), len(before_exposures)),
                             (2, 2, 6, 2))
            replay(second_discovery)
            self.assertEqual(before_candidates, tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()))
            self.assertEqual(before_outcomes, tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_evolution_outcome ORDER BY outcome_id").fetchall()))
            self.assertEqual(before_events, tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_outcome_event ORDER BY event_id").fetchall()))
            self.assertEqual(before_exposures, tuple(dict(row) for row in warehouse._conn.execute("SELECT * FROM fact_outcome_verification_exposure ORDER BY outcome_id, exposure_id").fetchall()))
        finally:
            warehouse.close()


if __name__ == "__main__":
    unittest.main()
