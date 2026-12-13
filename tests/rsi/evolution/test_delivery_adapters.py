"""Contract tests for privacy-routed delivery and source-side cross-host reads."""

from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_evolution.cross_host_reader import (
    AuxiliarySourcePrivacyGate,
    CrossHostPrivacyDeniedError,
    PrimaryCrossHostReader,
)
from rsi_evolution.delivery import (
    DeliveryPolicy,
    DeliveryPrivacyError,
    DeliveryRouter,
    DeliveryViolationError,
    PrivateWorkSkillsRepoPRAdapter,
    PublicSkillsRepoPRAdapter,
    RepoLocalAgentsMDAdapter,
)
from rsi_evolution.models import CandidateRecord
from rsi_warehouse import RSIWarehouse, SQLiteWALStore


_TRACE = b'{"event":"tool_call","status":"ok"}\n'
_TRACE_SHA = hashlib.sha256(_TRACE).hexdigest()


def _promoted_bundle(privacy_tier: str = "public", scope_id: str = "global_public", *, bundle_id: str = "bundle-1"):
    pointer = {
        "kind": "raw_pointer",
        "refId": "ptr-1",
        "sourceGenerationId": "gen-1",
        "contentSha256": _TRACE_SHA,
        "pointerUri": "rsi-source://device-1/pi_session/trace.jsonl",
        "byteStart": 0,
        "byteEnd": len(_TRACE),
    }
    draft = {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-1",
        "evalKind": "skill_edit_review",
        "deviceId": "device-1",
        "privacyTier": privacy_tier,
        "scopeId": scope_id,
        "sourceObservationIds": ["obs-1"],
        "dossier": {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": "dossier-1",
            "sessionKey": {
                "deviceId": "device-1",
                "agentHost": "pi",
                "externalSessionId": "session-1",
            },
            "privacyTier": privacy_tier,
            "scopeId": scope_id,
            "userIntent": "Refine a local skill rule",
            "toolSummary": {"totalCalls": 1, "errorCalls": 0, "distinctTools": ["read"]},
            "skillExposures": [{"skillSlug": "sample-skill", "exposureCount": 1}],
            "rawPointers": [pointer],
            "zeroPiiVerified": False,
        },
        "userIntent": "Refine a local skill rule",
        "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skillVersions": [{"skillSlug": "sample-skill", "contentSha256": "b" * 64}],
        "artifacts": {
            "diff": "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-a\n+b\n",
            "verifyOutput": "OK",
            "rawPointers": [pointer],
        },
        "zeroPiiVerified": False,
        "scorable": False,
        "missingArtifacts": [],
        "assembledAtUtcMs": 1_760_000_000_000,
    }
    resolver = InMemoryEvidenceResolver()
    resolver.register(
        "ptr-1",
        _TRACE,
        device_id="device-1",
        privacy_tier=privacy_tier,
        scope_id=scope_id,
    )
    return PrivacyGuard().promote_draft(draft, bundle_id=bundle_id, evidence_resolver=resolver)


def _candidate(
    *,
    privacy_tier: str = "public",
    scope_id: str = "global_public",
    target_kind: str = "public_skill",
    target_ref: str = "skills/sample/SKILL.md",
    requires_owner: bool = False,
    candidate_id: str = "candidate-1",
) -> CandidateRecord:
    action_scope = "in_skill_autonomous"
    status = "scored_ready"
    if target_kind in ("whole_skill_create", "whole_skill_retire"):
        action_scope = "create_new_skill" if target_kind == "whole_skill_create" else "retire_whole_skill"
        requires_owner = True
        status = "needs_owner_decision"
    return CandidateRecord(
        candidate_id=candidate_id,
        origin_source="manual",
        discovery_method="human_manual",
        scope_id=scope_id,
        target_kind=target_kind,
        target_ref=target_ref,
        action_scope=action_scope,
        privacy_tier=privacy_tier,
        requires_owner=requires_owner,
        imperative_rule="Refine the scoped delivery rule",
        status=status,
        evidence_bundle_id="bundle-1",
        scorer_result={
            "scorerSlug": "delivery-contract",
            "verdict": "scored",
            "score": 0.9,
            "passingScore": 0.8,
            "passed": True,
            "label": "pass",
        },
    )


class TestDeliveryAdapters(unittest.TestCase):
    def test_public_adapter_opens_pr_and_active_trial_locks_auto_merge(self) -> None:
        calls: list[dict] = []

        def opener(**kwargs):
            calls.append(kwargs)
            return "https://example.invalid/pull/1"

        candidate = _candidate()
        bundle = _promoted_bundle()
        policy = DeliveryPolicy("primary", "active", True)
        receipt = PublicSkillsRepoPRAdapter(opener).deliver(candidate, bundle, "safe patch", policy)
        self.assertEqual(receipt.status, "pr_opened")
        self.assertFalse(receipt.auto_merge_enabled)
        self.assertTrue(receipt.auto_merge_blocked_by_trial)
        self.assertFalse(calls[0]["auto_merge"])
        self.assertFalse(calls[0]["auto_merge_enabled"])

    def test_public_adapter_hard_denies_work_and_private_adapter_hard_denies_auxiliary(self) -> None:
        work = _candidate(
            privacy_tier="work",
            scope_id="work-scope",
            target_kind="private_work_skill",
            target_ref="skills/private/SKILL.md",
        )
        work_bundle = _promoted_bundle("work", "work-scope")
        with self.assertRaises(DeliveryPrivacyError):
            PublicSkillsRepoPRAdapter().deliver(work, work_bundle, "safe patch", DeliveryPolicy("primary", "active", False))
        with self.assertRaises(DeliveryPrivacyError):
            PrivateWorkSkillsRepoPRAdapter().deliver(work, work_bundle, "safe patch", DeliveryPolicy("auxiliary", "active", False))
        with self.assertRaises(DeliveryPrivacyError):
            PrivateWorkSkillsRepoPRAdapter().deliver(
                _candidate(), _promoted_bundle(), "safe patch", DeliveryPolicy("primary", "active", False)
            )

    def test_private_adapter_opens_only_primary_ready_pr(self) -> None:
        work = _candidate(
            privacy_tier="work",
            scope_id="work-scope",
            target_kind="private_work_skill",
            target_ref="skills/private/SKILL.md",
        )
        receipt = PrivateWorkSkillsRepoPRAdapter(lambda **_: {"pr_url": "https://example.invalid/pull/2"}).deliver(
            work,
            _promoted_bundle("work", "work-scope"),
            "safe patch",
            DeliveryPolicy("primary", "active", True),
        )
        self.assertEqual(receipt.sink_kind, "private_work_skills_repo")
        self.assertFalse(receipt.auto_merge_enabled)

    def test_repo_agents_md_path_checks_and_worktree_cleanliness_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            candidate = _candidate(
                privacy_tier="single_repo",
                scope_id="repo-1",
                target_kind="repo_agents_md",
                target_ref="AGENTS.md",
            )
            adapter = RepoLocalAgentsMDAdapter(repo_root=root)
            receipt = adapter.deliver(
                candidate,
                _promoted_bundle("single_repo", "repo-1"),
                "safe patch",
                DeliveryPolicy("primary", "active", False),
            )
            self.assertEqual(receipt.status, "patch_prepared")

            traversal = _candidate(
                privacy_tier="single_repo",
                scope_id="repo-1",
                target_kind="repo_agents_md",
                target_ref="../AGENTS.md",
            )
            with self.assertRaises(DeliveryViolationError):
                adapter.deliver(
                    traversal,
                    _promoted_bundle("single_repo", "repo-1"),
                    "safe patch",
                    DeliveryPolicy("primary", "active", False),
                )
            absolute = replace(candidate, target_ref="/etc/AGENTS.md")
            with self.assertRaises(DeliveryViolationError):
                adapter.deliver(
                    absolute,
                    _promoted_bundle("single_repo", "repo-1"),
                    "safe patch",
                    DeliveryPolicy("primary", "active", False),
                )

            link_root = root / "linked"
            link_root.symlink_to(root, target_is_directory=True)
            symlinked = _candidate(
                privacy_tier="single_repo",
                scope_id="repo-1",
                target_kind="repo_agents_md",
                target_ref="linked/AGENTS.md",
            )
            with self.assertRaises(DeliveryViolationError):
                adapter.deliver(
                    symlinked,
                    _promoted_bundle("single_repo", "repo-1"),
                    "safe patch",
                    DeliveryPolicy("primary", "active", False),
                )

            symlinked_root = root / "root-link"
            symlinked_root.symlink_to(root, target_is_directory=True)
            with self.assertRaises(DeliveryViolationError):
                RepoLocalAgentsMDAdapter(repo_root=symlinked_root)

    def test_delivery_candidate_lifecycle_and_scored_result_are_fail_closed(self) -> None:
        candidate = _candidate()
        invalid_candidates = (
            replace(candidate, status="rejected"),
            replace(candidate, status="expired"),
            replace(candidate, status="discovered", evidence_bundle_id=None, scorer_result=None),
            replace(
                candidate,
                status="incomplete_evidence",
                scorer_result={
                    "scorerSlug": "delivery-contract",
                    "verdict": "incomplete_evidence",
                    "score": None,
                    "passingScore": None,
                    "passed": None,
                    "label": None,
                },
            ),
        )
        for invalid in invalid_candidates:
            with self.subTest(status=invalid.status), self.assertRaises(DeliveryViolationError):
                PublicSkillsRepoPRAdapter().deliver(
                    invalid,
                    _promoted_bundle(),
                    "safe patch",
                    DeliveryPolicy("primary", "active", False),
                )

    def test_needs_owner_decision_requires_approval_even_without_requires_owner(self) -> None:
        candidate = replace(_candidate(), status="needs_owner_decision", requires_owner=False)
        with self.assertRaises(DeliveryViolationError):
            PublicSkillsRepoPRAdapter().deliver(
                candidate,
                _promoted_bundle(),
                "safe patch",
                DeliveryPolicy("primary", "active", False, owner_approved=False),
            )

    def test_authoritative_active_trial_rejects_graduated_auto_merge_override(self) -> None:
        with self.assertRaises(DeliveryViolationError):
            DeliveryPolicy("primary", "graduated", True)

    def test_owner_approval_and_zero_pii_patch_are_fail_closed(self) -> None:
        owner_candidate = _candidate(target_kind="whole_skill_create", target_ref="skills/new/SKILL.md")
        with self.assertRaises(DeliveryViolationError):
            PublicSkillsRepoPRAdapter().deliver(
                owner_candidate,
                _promoted_bundle(),
                "safe patch",
                DeliveryPolicy("primary", "active", False),
            )
        approved = PublicSkillsRepoPRAdapter().deliver(
            owner_candidate,
            _promoted_bundle(),
            "safe patch",
            DeliveryPolicy("primary", "active", False, owner_approved=True),
        )
        self.assertEqual(approved.status, "patch_prepared")
        pii_patch = "contact synthetic" + chr(64) + "internal.invalid"
        with self.assertRaises(DeliveryPrivacyError):
            PublicSkillsRepoPRAdapter().deliver(
                _candidate(), _promoted_bundle(), pii_patch, DeliveryPolicy("primary", "active", False)
            )

    def test_router_selects_exact_privacy_tier_and_target(self) -> None:
        router = DeliveryRouter(
            (
                PublicSkillsRepoPRAdapter(),
                PrivateWorkSkillsRepoPRAdapter(),
                RepoLocalAgentsMDAdapter(repo_root="."),
            )
        )
        self.assertIsInstance(router.select(_candidate()), PublicSkillsRepoPRAdapter)
        self.assertIsInstance(
            router.select(
                _candidate(
                    privacy_tier="work",
                    scope_id="work-scope",
                    target_kind="private_work_skill",
                )
            ),
            PrivateWorkSkillsRepoPRAdapter,
        )
        with self.assertRaises(DeliveryPrivacyError):
            router.select(SimpleNamespace(privacy_tier="work", target_kind="public_skill"))
        with self.assertRaises(DeliveryPrivacyError):
            router.select(SimpleNamespace(privacy_tier="public", target_kind="not-real"))

    def test_dry_run_has_zero_pr_opener_side_effects(self) -> None:
        called = False

        def opener(**_kwargs):
            nonlocal called
            called = True
            return "https://example.invalid/pull/3"

        receipt = PublicSkillsRepoPRAdapter(opener).deliver(
            _candidate(),
            _promoted_bundle(),
            "safe patch",
            DeliveryPolicy("primary", "active", False, dry_run=True),
        )
        self.assertEqual(receipt.status, "dry_run")
        self.assertFalse(called)


class TestCrossHostPrivacyBoundary(unittest.TestCase):
    def test_real_store_gate_serves_only_public_dws_ads_l0_l1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "auxiliary.sqlite"
            store = SQLiteWALStore(db_path)
            t0 = 1_760_000_000_000
            store.upsert_device("device-public", "auxiliary", now_utc_ms=t0)
            store.ensure_ingest_batch("batch-public", "device-public", "test", "1", t0, status="committed")
            store.upsert_coverage_daily(
                "2026-01-01", "device-public", "pi_session", "public", "global_public", "complete",
                last_ingested_at_utc_ms=t0, refreshed_at_utc_ms=t0,
            )
            store.upsert_coverage_daily(
                "2026-01-01", "device-public", "pi_session", "work", "work-scope", "complete",
                last_ingested_at_utc_ms=t0, refreshed_at_utc_ms=t0,
            )
            store.upsert_candidate(
                "candidate-public", "manual", "human_manual", "sample-skill", "public",
                "global_public", "public_skill", "in_skill_autonomous", 0, "discovered",
                t0, "batch-public",
            )
            store.upsert_candidate(
                "candidate-work", "manual", "human_manual", "private-skill", "work",
                "work-scope", "private_work_skill", "in_skill_autonomous", 0, "discovered",
                t0, "batch-public",
            )
            store.close()

            with RSIWarehouse.open_readonly(db_path) as warehouse:
                gate = AuxiliarySourcePrivacyGate(warehouse)
                for level in ("L0", "L1"):
                    dws = gate.query("dws_collection_coverage_daily", level=level)
                    self.assertEqual(dws["level"], level)
                    if level == "L1":
                        self.assertTrue(dws["rows"])
                        self.assertTrue(all(r["privacy_tier"] == "public" for r in dws["rows"]))
                ads = gate.query("v_ads_active_evolution_queue", level="L1")
                self.assertTrue(all(r["scope_id"] == "global_public" for r in ads["rows"]))

                denied = (
                    ("v_ads_active_evolution_queue", {"privacy_tier": "work"}),
                    ("v_ads_active_evolution_queue", {"privacy_tier": "single_repo"}),
                    ("v_ads_active_evolution_queue", {"level": "L2"}),
                    ("fact_session", {}),
                    ("SELECT * FROM fact_session", {}),
                    ("dwd_evidence_bundle", {}),
                    ("ods_ingest_batch", {}),
                )
                for view, kwargs in denied:
                    with self.subTest(view=view, kwargs=kwargs):
                        with self.assertRaises(CrossHostPrivacyDeniedError):
                            gate.query(view, **kwargs)

    def test_primary_reader_rejects_faulty_transport_privacy_and_l2_payloads(self) -> None:
        class FaultyTransport:
            def __init__(self, response):
                self.response = response

            def query(self, *_args, **_kwargs):
                return self.response

        responses = (
            {"level": "L1", "rows": [{"privacy_tier": "work", "scope_id": "work-scope"}]},
            {"level": "L1", "rows": [], "raw_pointers": [{"refId": "raw-1"}]},
        )
        for response in responses:
            with self.subTest(response=response), self.assertRaises(CrossHostPrivacyDeniedError):
                PrimaryCrossHostReader(FaultyTransport(response)).query("v_ads_rsi_meta_health")

    def test_primary_reader_rejects_invalid_query_before_transport(self) -> None:
        class CountingTransport:
            def __init__(self):
                self.calls = 0

            def query(self, *_args, **_kwargs):
                self.calls += 1
                return {"level": "L1", "rows": []}

        transport = CountingTransport()
        reader = PrimaryCrossHostReader(transport)
        invalid_queries = (
            {"view_or_slice": "fact_session"},
            {"view_or_slice": "v_ads_rsi_meta_health", "level": "L2"},
            {
                "view_or_slice": "v_ads_rsi_meta_health",
                "filters": {"privacy_tier": "work"},
            },
        )
        for kwargs in invalid_queries:
            with self.subTest(kwargs=kwargs), self.assertRaises(CrossHostPrivacyDeniedError):
                reader.query(**kwargs)
        self.assertEqual(transport.calls, 0)

    def test_primary_reader_reaudits_transport_response(self) -> None:
        class UnsafeTransport:
            def query(self, *_args, **_kwargs):
                return {"level": "L1", "rows": [{"note": "synthetic" + chr(64) + "internal.invalid"}]}

        with self.assertRaises(CrossHostPrivacyDeniedError):
            PrimaryCrossHostReader(UnsafeTransport()).query("v_ads_rsi_meta_health")


if __name__ == "__main__":
    unittest.main()
