"""W3-A grey-zone rendering, compute routing, feedback, and score fail-closed tests."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_eval.scorer_port import LLMJudgeAdapter
from rsi_evolution.compute_router import ComputeTierRouter
from rsi_evolution.grey_zone_renderer import FingerprintGreyZoneCardRenderer
from rsi_evolution.owner_feedback import GitHubAndFalconFeedbackIngestor
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.store import SQLiteWALStore


class _Store:
    def __init__(self, rows=(), shadow_rows=()) -> None:
        self.rows = list(rows)
        self.shadow_rows = [dict(row, batch_device_id="device-1") for row in shadow_rows]
        self.upserts = []
        self.labels = []

    @contextmanager
    def readonly_connection(self):
        class Conn:
            def __init__(self, rows, shadow_rows):
                self.rows = rows
                self.shadow_rows = shadow_rows

            def execute(self, sql, params):
                if "fact_shadow_evaluation" in sql:
                    return _Rows(self.shadow_rows)
                if "ods_ingest_batch" in sql:
                    return _Rows([{"device_id": "device-1", "started_at_utc_ms": 0}])
                fingerprint, tier, scope = params
                return _Rows([row for row in self.rows if row["jev_fingerprint_sha256"] == fingerprint
                              and row["privacy_tier"] == tier and row["scope_id"] == scope
                              and row["owner_review_status"] == "unreviewed"])

        yield Conn(self.rows, self.shadow_rows)

    def upsert_jev_observation(self, *args, **kwargs):
        self.upserts.append((args, kwargs))
        return len(self.upserts)

    def append_shadow_label_event(self, *args, **kwargs):
        self.labels.append((args, kwargs))
        return len(self.labels)


class _Rows:
    def __init__(self, values):
        self.values = values

    def fetchall(self):
        return self.values

    def fetchone(self):
        return self.values[0] if self.values else None


class _QueryWarehouse(RSIWarehouse):
    def __init__(self, rows, store=None):
        self.rows = rows
        self.store = store or _Store()

    def run_query(self, view, **kwargs):
        return {"rows": list(self.rows), "row_count": len(self.rows)}


def _queue_row(index: int, fingerprint: str | None = None, privacy="public"):
    return {
        "record_origin": "external_falcon_jev",
        "privacy_tier": privacy,
        "scope_id": "global_public" if privacy == "public" else "work-scope",
        "jev_fingerprint_sha256": fingerprint or f"{index:064x}",
        "source_or_scorer": "falcon",
        "skill_slug": "skill-a",
        "recurrence_count": 7 - index,
        "avg_confidence": 0.5,
        "avg_margin": 0.1,
        "latest_occurred_at_utc_ms": 1000 + index,
        "latest_jev_request_id": f"request-{index}",
        "latest_evidence_bundle_id": None,
    }


class GreyZoneRendererTests(unittest.TestCase):
    def test_card_budget_fingerprint_clustering_and_public_isolation(self) -> None:
        rows = [_queue_row(i) for i in range(6)]
        rows.append(_queue_row(99, rows[0]["jev_fingerprint_sha256"]))
        rows.append(_queue_row(100, "f" * 64, privacy="work"))
        renderer = FingerprintGreyZoneCardRenderer(_QueryWarehouse(rows))
        cards = renderer.render_cards(audience_privacy_tier="public")
        self.assertLessEqual(len(cards), 5)
        self.assertEqual(len([c for c in cards if c["fingerprint_sha256"] == rows[0]["jev_fingerprint_sha256"]]), 1)
        self.assertTrue(all(len(card["l0_lines"]) == 3 for card in cards))
        self.assertTrue(all("work" not in card["l1"]["privacy_tiers"] for card in cards))
        self.assertTrue(all(card["l1"]["scope_ids"] == ["global_public"] for card in cards))

    def test_owner_ruling_writes_jev_and_shadow_gold_labels(self) -> None:
        fingerprint = "a" * 64
        row = {
            "device_id": "device-1", "jev_request_id": "req-1", "question_id": "q-1",
            "source_name": "falcon", "skill_slug": "skill-a", "privacy_tier": "public",
            "scope_id": "global_public", "jev_fingerprint_sha256": fingerprint,
            "question_type": "choice", "jev_band": "grey_zone", "occurred_at_utc_ms": 10,
            "source_generation_id": 1, "ingest_batch_id": "batch-1", "result_label": "maybe",
            "confidence": 0.5, "margin": 0.1, "latency_ms": 2, "ingested_at_utc_ms": 11,
            "event_date_cst": "1970-01-01", "source_question_key": None,
            "owner_review_status": "unreviewed",
        }
        store = _Store([row], [{"privacy_tier": "public", "scope_id": "global_public", "would_block": 1}])
        renderer = FingerprintGreyZoneCardRenderer(_QueryWarehouse([], store))
        result = renderer.record_owner_ruling(
            fingerprint, "override", "owner-label", privacy_tier="public", scope_id="global_public",
            occurred_at_utc_ms=20, shadow_eval_sk=7, ingest_batch_id="batch-1",
        )
        self.assertEqual(result["updated_observations"], 1)
        self.assertEqual(store.upserts[0][1]["owner_review_status"], "overridden")
        self.assertEqual(store.labels[0][1]["confirmed_false_positive"], 1)


class RealSQLiteFeedbackTests(unittest.TestCase):
    """Exercise the full warehouse CHECKs, triggers, and WAL write boundaries."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = SQLiteWALStore(Path(temporary.name) / "feedback.db")
        self.addCleanup(self.store.close)
        self.warehouse = RSIWarehouse(self.store)
        self.renderer = FingerprintGreyZoneCardRenderer(self.warehouse)
        self.ingestor = GitHubAndFalconFeedbackIngestor(self.warehouse)
        self.store.upsert_device("synthetic-device", now_utc_ms=0)
        self.store.ensure_ingest_batch("batch", "synthetic-device", "test", "1", 0)
        self.store.upsert_agent_host("pi", "synthetic", now_utc_ms=0)
        harness = self.store.upsert_model_harness("test", "synthetic", "local", now_utc_ms=0)
        self.jev_generation = self.store.register_source_generation(
            "synthetic-device", "falcon_jev", "jev-source", "a" * 64,
            "rsi-source://synthetic-device/falcon_jev/source", "batch", first_seen_utc_ms=0,
        )
        session_generation = self.store.register_source_generation(
            "synthetic-device", "pi_session", "session-source", "b" * 64,
            "rsi-source://synthetic-device/pi_session/source", "batch",
            agent_host="pi", first_seen_utc_ms=0,
        )
        self.scopes = {"work": "work-scope", "public": "global_public", "single_repo": "repo-scope"}
        self.sessions = {}
        for tier, scope in self.scopes.items():
            self.sessions[tier] = self.store.upsert_session(
                "synthetic-device", "pi", f"session-{tier}", tier, scope, harness, 0,
                session_generation, "c" * 64, "batch",
            )
            self.store.upsert_rule(f"rule-{tier}", "code-review", "soft_guideline", tier, scope,
                                   introduced_at_utc_ms=0)
            self.store.record_shadow_trial(f"trial-{tier}", f"rule-{tier}", "d" * 64,
                                           tier, scope, 0, "batch")
        self.store.sync_tuning_config({}, updated_at_utc_ms=0)
        self.store.set_warehouse_clock(10_000)
        self.sequence = 0
        self.assertEqual(self.store.verify_connection_pragmas()["journal_mode"], "wal")

    def _observation(self, tier="public", fingerprint="e" * 64, status="unreviewed"):
        self.sequence += 1
        observation = {
            "device_id": "synthetic-device", "jev_request_id": f"request-{self.sequence}",
            "question_id": f"question-{self.sequence}", "source_name": "falcon",
            "skill_slug": "code-review", "privacy_tier": tier, "scope_id": self.scopes[tier],
            "jev_fingerprint_sha256": fingerprint, "question_type": "choice", "jev_band": "grey_zone",
            "occurred_at_utc_ms": 10, "source_generation_id": self.jev_generation,
            "ingest_batch_id": "batch", "result_label": "maybe", "confidence": 0.5, "margin": 0.1,
        }
        review = {"owner_review_status": status}
        if status != "unreviewed":
            review.update(owner_agreed=1, owner_reviewed_at_utc_ms=20)
        self.store.upsert_jev_observation(**observation, **review)
        return observation

    def _shadow(self, tier="public", would_block=1):
        self.sequence += 1
        return self.store.record_shadow_evaluation(
            f"shadow-{self.sequence}", f"rule-{tier}", "d" * 64, f"trial-{tier}",
            tier, self.scopes[tier], self.sessions[tier], would_block, 10, "batch",
        )

    def _snapshot(self, table="fact_jev_observation"):
        return tuple(tuple(row) for row in self.store._conn.execute(f"SELECT * FROM {table} ORDER BY 1"))

    def _assert_persisted(self, observation, shadow, status, agreed, tp, fp, missed):
        row = self.store._conn.execute(
            "SELECT * FROM fact_jev_observation WHERE jev_request_id = ?", (observation["jev_request_id"],)
        ).fetchone()
        self.assertEqual((row["owner_review_status"], row["owner_agreed"]), (status, agreed))
        self.assertEqual(row["owner_override_label"], "owner-label" if status == "overridden" else None)
        label = self.store._conn.execute(
            "SELECT * FROM fact_shadow_label_event WHERE shadow_eval_sk = ?", (shadow,)
        ).fetchone()
        self.assertIsNotNone(label)
        self.assertEqual(
            (label["confirmed_true_positive"], label["confirmed_false_positive"], label["missed_signal_flagged"]),
            (tp, fp, missed),
        )

    def test_same_fingerprint_cards_and_public_ruling_are_isolated(self) -> None:
        work = self._observation("work")
        public = self._observation()
        reviewed = self._observation(status="confirmed")
        cards = self.renderer.render_cards()
        self.assertEqual(len(cards), 2)
        self.assertEqual({tuple(card["l1"]["privacy_tiers"]) for card in cards}, {("work",), ("public",)})
        self.assertTrue(all(card["fingerprint_sha256"] == "e" * 64 for card in cards))
        public_cards = self.renderer.render_cards(audience_privacy_tier="public")
        self.assertEqual(len(public_cards), 1)
        self.assertEqual(public_cards[0]["l1"]["scope_ids"], ["global_public"])
        self.assertEqual(public_cards[0]["l1"]["privacy_tiers"], ["public"])
        protected = tuple(row for row in self._snapshot() if row[2] in (work["jev_request_id"], reviewed["jev_request_id"]))
        result = self.renderer.record_owner_ruling(
            "e" * 64, "overridden", "owner-label", privacy_tier="public", scope_id="global_public",
            occurred_at_utc_ms=1_000, ingest_batch_id="batch",
        )
        self.assertEqual(result["updated_observations"], 1)
        self.assertEqual(protected, tuple(row for row in self._snapshot() if row[2] in (work["jev_request_id"], reviewed["jev_request_id"])))
        row = self.store._conn.execute("SELECT owner_review_status, owner_agreed FROM fact_jev_observation WHERE jev_request_id=?",
                                       (public["jev_request_id"],)).fetchone()
        self.assertEqual(tuple(row), ("overridden", 0))

    def test_invalid_shadow_or_batch_never_mutates_either_fact(self) -> None:
        observation = self._observation()
        cross_tier = self._shadow("work")
        valid_shadow = self._shadow()
        self.store.ensure_ingest_batch("future-batch", "synthetic-device", "test", "1", 2_000)
        self.store.upsert_device("other-device", now_utc_ms=0)
        self.store.ensure_ingest_batch("other-batch", "other-device", "test", "1", 0)
        cases = ((cross_tier, "batch"), (999_999, "batch"), (valid_shadow, None),
                 (valid_shadow, ""), (valid_shadow, "unknown-batch"),
                 (valid_shadow, "future-batch"), (valid_shadow, "other-batch"))
        for method in ("ruling", "pr_event"):
            for shadow, batch in cases:
                with self.subTest(method=method, shadow=shadow, batch=batch):
                    before = self._snapshot()
                    labels = self._snapshot("fact_shadow_label_event")
                    with self.assertRaises(ValueError):
                        if method == "ruling":
                            self.renderer.record_owner_ruling(
                                "e" * 64, "confirmed", privacy_tier="public", scope_id="global_public",
                                occurred_at_utc_ms=1_000, shadow_eval_sk=shadow, ingest_batch_id=batch,
                            )
                        else:
                            self.ingestor.ingest_pr_event(
                                "approved", "public", "global_public", occurred_at_utc_ms=1_000,
                                shadow_eval_sk=shadow, ingest_batch_id=batch, jev_observation=observation,
                            )
                    self.assertEqual(self._snapshot(), before)
                    self.assertEqual(self._snapshot("fact_shadow_label_event"), labels)
        self.assertTrue(all(row["owner_review_status"] == "unreviewed" for row in
                            self.store._conn.execute("SELECT owner_review_status FROM fact_jev_observation")))
        # A Jev validation failure must not leave a separately committed shadow label behind.
        with self.assertRaises(ValueError):
            self.ingestor.ingest_pr_event(
                "approved", "public", "global_public", ingest_batch_id="batch", occurred_at_utc_ms=1_000,
                shadow_eval_sk=valid_shadow, jev_observation=dict(observation, privacy_tier="work"),
            )
        self.assertEqual(self._snapshot("fact_shadow_label_event"), ())

    def test_late_sqlite_constraint_failures_roll_back_both_facts(self) -> None:
        observation = self._observation()
        shadow = self._shadow()
        before = self._snapshot()
        # The ingestor appends the label first; a subsequent Jev CHECK must undo it.
        with self.assertRaises(sqlite3.IntegrityError):
            self.ingestor.ingest_pr_event(
                "approved", "public", "global_public", ingest_batch_id="batch", occurred_at_utc_ms=1_000,
                shadow_eval_sk=shadow, jev_observation=dict(observation, question_type="invalid"),
            )
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(self._snapshot("fact_shadow_label_event"), ())
        # The renderer upserts Jev first; a subsequent label trigger must undo it.
        self.store.advance_sealed_watermark(1_000)
        with self.assertRaises(sqlite3.IntegrityError):
            self.renderer.record_owner_ruling(
                "e" * 64, "confirmed", privacy_tier="public", scope_id="global_public",
                ingest_batch_id="batch", occurred_at_utc_ms=1_000, shadow_eval_sk=shadow,
            )
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(self._snapshot("fact_shadow_label_event"), ())

    def test_real_rulings_preserve_agreement_and_exact_shadow_semantics(self) -> None:
        decisions = (("approved", "confirmed", 1), ("confirmed", "confirmed", 1),
                     ("rejected", "overridden", 0), ("overridden", "overridden", 0),
                     ("dismissed", "dismissed", None))
        for tier, scope in self.scopes.items():
            for would_block in (0, 1):
                for decision, status, agreed in decisions:
                    with self.subTest(tier=tier, would_block=would_block, decision=decision):
                        fingerprint = f"{self.sequence + 1:064x}"
                        observation = self._observation(tier, fingerprint)
                        shadow = self._shadow(tier, would_block)
                        result = self.renderer.record_owner_ruling(
                            fingerprint, decision, "owner-label", privacy_tier=tier, scope_id=scope,
                            occurred_at_utc_ms=1_000, shadow_eval_sk=shadow, ingest_batch_id="batch",
                        )
                        self.assertEqual(result["updated_observations"], 1)
                        tp = agreed if would_block else None
                        fp = (1 - agreed) if would_block and agreed is not None else None
                        missed = int(not would_block and status == "overridden")
                        self._assert_persisted(observation, shadow, status, agreed, tp, fp, missed)
        readiness = self.warehouse.run_query("v_ads_shadow_rule_readiness", level="L1")["rows"]
        self.assertEqual(len(readiness), 3)
        self.assertTrue(all(row["missed_signal_count"] == 2 and row["fp_count"] == 2 for row in readiness))

    def test_real_pr_events_preserve_agreement_and_exact_shadow_semantics(self) -> None:
        events = (("approved", "confirmed", 1), ("rejected", "overridden", 0),
                  ("manual_edit_diff", "overridden", 0), ("review_comment", "dismissed", None))
        for tier, scope in self.scopes.items():
            for would_block in (0, 1):
                for event, status, agreed in events:
                    with self.subTest(tier=tier, would_block=would_block, event=event):
                        observation = self._observation(tier, f"{self.sequence + 1:064x}")
                        shadow = self._shadow(tier, would_block)
                        result = self.ingestor.ingest_pr_event(
                            event, tier, scope, ingest_batch_id="batch", occurred_at_utc_ms=1_000,
                            shadow_eval_sk=shadow, jev_observation=observation, override_label="owner-label",
                        )
                        self.assertIsNotNone(result["jev_obs_sk"])
                        tp = agreed if would_block else None
                        fp = (1 - agreed) if would_block and agreed is not None else None
                        missed = int(not would_block and event in ("rejected", "manual_edit_diff"))
                        self._assert_persisted(observation, shadow, status, agreed, tp, fp, missed)
        readiness = self.warehouse.run_query("v_ads_shadow_rule_readiness", level="L1")["rows"]
        self.assertEqual(len(readiness), 3)
        self.assertTrue(all(row["missed_signal_count"] == 2 and row["fp_count"] == 2 for row in readiness))


class ComputeAndFeedbackTests(unittest.TestCase):
    def test_mechanical_roles_never_receive_high_effort(self) -> None:
        router = ComputeTierRouter()
        for role in ("mechanical edit", "scoped synthesis", "fast semantic rewrite"):
            route = router.route(role, effort="high")
            self.assertEqual(route["tier"], "tier2_fast_semantic")
            self.assertNotEqual(route["effort"], "high")
        self.assertEqual(router.route("grey zone escalation")["tier"], "tier3_frontier_review")
        self.assertEqual(router.route("deterministic sql")["token_budget"], 0)

    def test_owner_feedback_preserves_domain_and_writes_label(self) -> None:
        store = _Store(shadow_rows=[{"privacy_tier": "work", "scope_id": "work-scope", "would_block": 1}])
        ingestor = GitHubAndFalconFeedbackIngestor(store)
        receipt = ingestor.ingest_pr_event(
            "approved", "work", "work-scope", ingest_batch_id="batch-1",
            occurred_at_utc_ms=20, shadow_eval_sk=9,
        )
        self.assertEqual(receipt["privacy_tier"], "work")
        self.assertEqual(store.labels[0][1]["confirmed_true_positive"], 1)
        with self.assertRaises(ValueError):
            ingestor.ingest_pr_event(
                "approved", "work", "work-scope", ingest_batch_id="batch-1",
                destination_privacy_tier="public", destination_scope_id="global_public",
            )

    def test_llm_mapping_score_is_fail_closed(self) -> None:
        # Pass RG-02 with real promoted evidence so this test reaches score validation.
        raw = b"synthetic score evidence"
        pointer = {
            "kind": "raw_pointer", "refId": "pointer-score", "sourceGenerationId": "generation-score",
            "contentSha256": hashlib.sha256(raw).hexdigest(),
            "pointerUri": "rsi-source://device-1/pi_session/score", "byteStart": 0, "byteEnd": len(raw),
        }
        resolver = InMemoryEvidenceResolver()
        resolver.register("pointer-score", raw, device_id="device-1", privacy_tier="public", scope_id="global_public")
        bundle = PrivacyGuard().promote_draft({
            "schemaVersion": "rsi-spec/v1", "draftId": "draft-score", "evalKind": "candidate_admission",
            "deviceId": "device-1", "privacyTier": "public", "scopeId": "global_public",
            "sourceObservationIds": ["obs-1"],
            "dossier": {
                "schemaVersion": "rsi-spec/v1", "dossierId": "dossier-score",
                "sessionKey": {"deviceId": "device-1", "agentHost": "pi", "externalSessionId": "session-score"},
                "privacyTier": "public", "scopeId": "global_public", "userIntent": "Check score",
                "toolSummary": {"totalCalls": 0, "errorCalls": 0}, "skillExposures": [],
                "rawPointers": [pointer], "zeroPiiVerified": False,
            },
            "userIntent": "Check score", "toolEvents": [], "skillVersions": [],
            "artifacts": {"diff": "safe patch", "verifyOutput": "OK", "rawPointers": [pointer]},
            "zeroPiiVerified": False, "scorable": False, "missingArtifacts": [],
            "assembledAtUtcMs": 1,
        }, evidence_resolver=resolver)
        self.assertTrue(bundle.scorable)
        spec = {"slug": "llm-check", "passingScore": 0.5, "labels": []}
        for payload in (
            {"label": "unknown", "citations": [bundle.bundle_id]},
            {"label": "pass", "score": True, "citations": [bundle.bundle_id]},
            {"label": "pass", "score": float("nan"), "citations": [bundle.bundle_id]},
            {"label": "pass", "score": 1.1, "citations": [bundle.bundle_id]},
        ):
            result = LLMJudgeAdapter(lambda b, s, p=payload: p).evaluate(bundle, spec)
            self.assertEqual(result.verdict, "error")
            self.assertIsNone(result.score)
            self.assertIsNone(result.passed)
            self.assertIsNone(result.label)


if __name__ == "__main__":
    unittest.main()
