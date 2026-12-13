from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.privacy_policy import (
    EXTERNAL_PUBLIC_LLM_PROFILE,
    LOCAL_JEV_LOOPBACK_PROFILE,
    WORK_AUTHORIZED_LLM_PROFILE,
    PrivacyPolicyDeniedError,
    PrivacyPolicyMatrix,
    TargetRepoBinding,
)
from rsi_eval.jev_fast_judge import DeterministicJevClient, JevFastJudgeAdapter, StdlibHttpJevClient
from rsi_eval.scorer_port import LLMJudgeAdapter
from rsi_evolution.delivery import (
    DeliveryPolicy,
    DeliveryPrivacyError,
    DeliveryRouter,
    DeliveryViolationError,
    PrivateWorkSkillsRepoPRAdapter,
    RepoLocalAgentsMDAdapter,
)
from rsi_evolution.discovery import SkillOptDiscoveryAdapter, SlowSemanticDiscoveryAdapter
from rsi_evolution.models import CandidateRecord
from rsi_warehouse.models import SessionDossierDraft, SessionKey, ToolSummary


_TRACE = b'{"event":"synthetic_tool","status":"ok"}\\n'
_TRACE_SHA = hashlib.sha256(_TRACE).hexdigest()


def _bundle(privacy_tier: str, scope_id: str, *, bundle_id: str = "bundle-policy", complete: bool = True) -> EvidenceBundle:
    pointer = {
        "kind": "raw_pointer",
        "refId": "pointer-policy",
        "sourceGenerationId": "generation-policy",
        "contentSha256": _TRACE_SHA,
        "pointerUri": "rsi-source://device-policy/session/trace",
        "byteStart": 0,
        "byteEnd": len(_TRACE),
    }
    draft = {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-policy",
        "evalKind": "candidate_admission",
        "deviceId": "device-policy",
        "privacyTier": privacy_tier,
        "scopeId": scope_id,
        "sourceObservationIds": ["observation-policy"],
        "dossier": {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": "dossier-policy",
            "sessionKey": {
                "deviceId": "device-policy",
                "agentHost": "pi",
                "externalSessionId": "session-policy",
            },
            "privacyTier": privacy_tier,
            "scopeId": scope_id,
            "userIntent": "Validate a synthetic policy path",
            "toolSummary": {"totalCalls": 1, "errorCalls": 0},
            "skillExposures": [],
            "rawPointers": [pointer],
            "zeroPiiVerified": False,
        },
        "userIntent": "Validate a synthetic policy path",
        "toolEvents": [{"sequence": 0, "toolName": "test", "status": "ok"}],
        "skillVersions": [],
        "artifacts": {"diff": "safe patch", "verifyOutput": "OK", "rawPointers": [pointer]},
        "zeroPiiVerified": False,
        "scorable": False,
        "missingArtifacts": [] if complete else ["synthetic_required_artifact"],
        "assembledAtUtcMs": 1,
    }
    resolver = InMemoryEvidenceResolver()
    resolver.register(
        "pointer-policy",
        _TRACE,
        device_id="device-policy",
        privacy_tier=privacy_tier,
        scope_id=scope_id,
    )
    return PrivacyGuard().promote_draft(draft, bundle_id=bundle_id, evidence_resolver=resolver)


def _candidate(
    privacy_tier: str,
    scope_id: str,
    target_kind: str,
    target_ref: str,
    *,
    candidate_id: str = "candidate-policy",
) -> CandidateRecord:
    return CandidateRecord(
        candidate_id=candidate_id,
        origin_source="manual",
        discovery_method="human_manual",
        privacy_tier=privacy_tier,
        scope_id=scope_id,
        target_kind=target_kind,
        target_ref=target_ref,
        action_scope={
            "whole_skill_create": "create_new_skill",
            "whole_skill_retire": "retire_whole_skill",
        }.get(target_kind, "in_skill_autonomous"),
        requires_owner=target_kind in ("whole_skill_create", "whole_skill_retire"),
        imperative_rule="Keep this synthetic policy path bounded",
        status="scored_ready",
        evidence_bundle_id="bundle-policy",
        scorer_result={
            "scorerSlug": "policy-test",
            "verdict": "scored",
            "score": 1.0,
            "passingScore": 0.5,
            "passed": True,
            "label": "pass",
        },
    )


def _dossier() -> SessionDossierDraft:
    return SessionDossierDraft(
        dossier_id="dossier-discovery-policy",
        session_key=SessionKey("device-policy", "pi", "session-discovery-policy"),
        privacy_tier="public",
        scope_id="global_public",
        user_intent="Synthetic discovery policy test",
        tool_summary=ToolSummary(total_calls=1, error_calls=0),
        skill_exposures=(),
        raw_pointers=(),
    )



class TestPrivacyPolicyMatrix(unittest.TestCase):
    def setUp(self) -> None:
        self.matrix = PrivacyPolicyMatrix()

    def test_model_matrix_covers_every_tier_verification_and_provider_locality(self) -> None:
        providers = (
            (LOCAL_JEV_LOOPBACK_PROFILE, True),
            (EXTERNAL_PUBLIC_LLM_PROFILE, False),
            (WORK_AUTHORIZED_LLM_PROFILE, False),
        )
        for tier in ("public", "single_repo", "work"):
            for provider, allows_unverified in providers:
                for verified in (False, True):
                    with self.subTest(tier=tier, provider=provider.locality, verified=verified):
                        allowed = tier in provider.allowed_privacy_tiers and (verified or allows_unverified)
                        if allowed:
                            self.matrix.authorize_model_call(
                                privacy_tier=tier,
                                zero_pii_verified=verified,
                                provider=provider,
                            )
                        else:
                            with self.assertRaises(PrivacyPolicyDeniedError):
                                self.matrix.authorize_model_call(
                                    privacy_tier=tier,
                                    zero_pii_verified=verified,
                                    provider=provider,
                                )

    def test_model_denials_are_reasoned_and_fail_closed(self) -> None:
        with self.assertRaises(PrivacyPolicyDeniedError) as unknown:
            self.matrix.authorize_model_call(
                privacy_tier="not-a-tier",
                zero_pii_verified=True,
                provider=EXTERNAL_PUBLIC_LLM_PROFILE,
            )
        self.assertEqual(unknown.exception.reason_code, "unknown_privacy_tier")
        self.assertEqual(unknown.exception.privacy_tier, "not-a-tier")
        self.assertEqual(unknown.exception.target_locality, "external_public")

        for provider in (EXTERNAL_PUBLIC_LLM_PROFILE, WORK_AUTHORIZED_LLM_PROFILE):
            with self.subTest(provider=provider.locality), self.assertRaises(PrivacyPolicyDeniedError) as denied:
                self.matrix.authorize_model_call(
                    privacy_tier="public",
                    zero_pii_verified=False,
                    provider=provider,
                )
            self.assertEqual(denied.exception.reason_code, "unverified_draft_external_model_denied")

        with self.assertRaises(PrivacyPolicyDeniedError) as tier_denied:
            self.matrix.authorize_model_call(
                privacy_tier="work",
                zero_pii_verified=True,
                provider=EXTERNAL_PUBLIC_LLM_PROFILE,
            )
        self.assertEqual(tier_denied.exception.reason_code, "privacy_tier_model_provider_denied")

    def test_delivery_target_tier_and_scope_cells(self) -> None:
        for tier, scope in (("public", "global_public"), ("single_repo", "repo-a"), ("work", "work-a")):
            with self.subTest(tier=tier):
                target = TargetRepoBinding("target", tier, scope)
                disposition = self.matrix.authorize_delivery(
                    candidate_privacy_tier=tier,
                    candidate_scope_id=scope,
                    target_kind="repo_agents_md",
                    host_role="primary",
                    has_private_work_repo=True,
                    target_repo=target,
                )
                self.assertTrue(disposition.allowed)

        with self.assertRaises(PrivacyPolicyDeniedError) as tier_mismatch:
            self.matrix.authorize_delivery(
                candidate_privacy_tier="work",
                candidate_scope_id="work-a",
                target_kind="repo_agents_md",
                host_role="primary",
                has_private_work_repo=True,
                target_repo=TargetRepoBinding("target", "public", "global_public"),
            )
        self.assertEqual(tier_mismatch.exception.reason_code, "repo_agents_md_target_tier_mismatch")

        with self.assertRaises(PrivacyPolicyDeniedError):
            self.matrix.authorize_delivery(
                candidate_privacy_tier="single_repo",
                candidate_scope_id="repo-a",
                target_kind="repo_agents_md",
                host_role="primary",
                has_private_work_repo=True,
                target_repo=TargetRepoBinding("target", "single_repo", "repo-b"),
            )

    def test_host_role_and_terminal_local_only_delivery_cell(self) -> None:
        blocked = self.matrix.authorize_delivery(
            candidate_privacy_tier="work",
            candidate_scope_id="work-a",
            target_kind="private_work_skill",
            host_role="auxiliary",
            has_private_work_repo=False,
        )
        self.assertEqual(
            (blocked.allowed, blocked.status, blocked.retryable, blocked.reason),
            (False, "local_only_deploy_blocked", False, "no_private_work_repo"),
        )
        primary_without_repo = self.matrix.authorize_delivery(
            candidate_privacy_tier="work",
            candidate_scope_id="work-a",
            target_kind="private_work_skill",
            host_role="primary",
            has_private_work_repo=False,
        )
        self.assertEqual(
            (primary_without_repo.allowed, primary_without_repo.status, primary_without_repo.reason),
            (False, "local_only_deploy_blocked", "no_private_work_repo"),
        )
        allowed = self.matrix.authorize_delivery(
            candidate_privacy_tier="work",
            candidate_scope_id="work-a",
            target_kind="private_work_skill",
            host_role="primary",
            has_private_work_repo=True,
        )
        self.assertTrue(allowed.allowed)

        with self.assertRaises(PrivacyPolicyDeniedError) as public:
            self.matrix.authorize_delivery(
                candidate_privacy_tier="work",
                candidate_scope_id="work-a",
                target_kind="public_skill",
                host_role="primary",
                has_private_work_repo=True,
            )
        self.assertEqual(public.exception.reason_code, "work_to_public_denied")

    def test_work_repo_agents_target_is_never_implicit(self) -> None:
        with self.assertRaises(PrivacyPolicyDeniedError) as denied:
            self.matrix.authorize_delivery(
                candidate_privacy_tier="work",
                candidate_scope_id="work-a",
                target_kind="repo_agents_md",
                host_role="primary",
                has_private_work_repo=True,
            )
        self.assertEqual(denied.exception.reason_code, "repo_agents_md_target_tier_mismatch")

        with self.assertRaises(PrivacyPolicyDeniedError):
            self.matrix.authorize_delivery(
                candidate_privacy_tier="work",
                candidate_scope_id="work-a",
                target_kind="repo_agents_md",
                host_role="auxiliary",
                has_private_work_repo=False,
            )

    def test_repo_local_agents_md_live_delivery_translates_privacy_denial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "AGENTS.md").write_text("# synthetic policy target\\n", encoding="utf-8")
            candidate = _candidate("single_repo", "repo-policy", "repo_agents_md", "AGENTS.md")
            adapter = RepoLocalAgentsMDAdapter(
                repo_root=root,
                target_repo_privacy_tier="single_repo",
                target_repo_scope_id="repo-policy",
            )
            receipt = adapter.deliver(
                candidate,
                _bundle("single_repo", "repo-policy"),
                "safe synthetic patch",
                DeliveryPolicy("primary", "active", False),
            )
            self.assertEqual(receipt.status, "patch_prepared")
            with self.assertRaises(DeliveryPrivacyError):
                adapter.deliver(
                    candidate,
                    _bundle("single_repo", "repo-policy"),
                    "safe synthetic patch",
                    DeliveryPolicy(
                        "primary",
                        "active",
                        False,
                        target_repo_privacy_tier="public",
                        target_repo_scope_id="global_public",
                    ),
                )

    def test_router_local_only_receipt_runs_all_preconditions_first(self) -> None:
        candidate = _candidate("work", "work-policy", "private_work_skill", "skills/policy/SKILL.md")
        bundle = _bundle("work", "work-policy")
        router = DeliveryRouter((PrivateWorkSkillsRepoPRAdapter(),))
        receipt = router.deliver(
            candidate,
            bundle,
            "safe synthetic patch",
            DeliveryPolicy("auxiliary", "active", False),
        )
        self.assertEqual(
            (receipt.status, receipt.retryable, receipt.reason),
            ("local_only_deploy_blocked", False, "no_private_work_repo"),
        )
        with self.assertRaises(DeliveryPrivacyError):
            router.deliver(
                candidate,
                bundle,
                "contact synthetic" + chr(64) + "internal.invalid",
                DeliveryPolicy("auxiliary", "active", False),
            )
        with self.assertRaises(DeliveryViolationError):
            router.deliver(
                replace(candidate, status="rejected"),
                bundle,
                "safe synthetic patch",
                DeliveryPolicy("auxiliary", "active", False),
            )
        with self.assertRaises(DeliveryViolationError):
            router.deliver(
                candidate,
                None,
                "safe synthetic patch",
                DeliveryPolicy("auxiliary", "active", False),
            )

    def test_external_jev_and_llm_deny_unverified_drafts_before_shape_access(self) -> None:
        external_jev = JevFastJudgeAdapter(
            DeterministicJevClient({"label": "pass", "confidence": 0.9, "margin": 0.5}),
            provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE,
        )
        with self.assertRaises(PrivacyPolicyDeniedError):
            external_jev.judge(
                "policy-question",
                privacy_tier="public",
                zero_pii_verified=False,
            )
        with self.assertRaises(PrivacyPolicyDeniedError):
            external_jev.judge_bundle({"privacyTier": "public", "scorable": False}, {})

        called = False

        def should_not_run(_bundle, _spec):
            nonlocal called
            called = True
            return {"label": "pass", "score": 1.0, "citations": ["synthetic"]}

        with self.assertRaises(PrivacyPolicyDeniedError):
            LLMJudgeAdapter(
                should_not_run,
                provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE,
            ).evaluate(
                {"privacyTier": "public", "zeroPiiVerified": False},
                {"name": "policy-scorer"},
            )
        self.assertFalse(called)

    def test_work_whole_skill_targets_are_terminal_local_only_without_primary_repo(self) -> None:
        opener = Mock(return_value="https://example.invalid/pr/1")
        router = DeliveryRouter((PrivateWorkSkillsRepoPRAdapter(pr_opener=opener),))
        bundle = _bundle("work", "work-policy")
        for target in ("private_work_skill", "whole_skill_create", "whole_skill_retire"):
            candidate = _candidate("work", "work-policy", target, "skills/policy/SKILL.md")
            for role, has_repo in (("primary", False), ("auxiliary", False), ("auxiliary", True)):
                with self.subTest(target=target, role=role, has_repo=has_repo):
                    disposition = self.matrix.authorize_delivery(
                        candidate_privacy_tier="work", candidate_scope_id="work-policy",
                        target_kind=target, host_role=role, has_private_work_repo=has_repo,
                    )
                    self.assertEqual(
                        (disposition.allowed, disposition.status, disposition.retryable),
                        (False, "local_only_deploy_blocked", False),
                    )
                    policy = DeliveryPolicy(role, "active", False, has_private_work_repo=has_repo, owner_approved=True)
                    receipt = router.deliver(candidate, bundle, "safe patch", policy)
                    self.assertEqual((receipt.status, receipt.retryable), ("local_only_deploy_blocked", False))
                    with self.assertRaises(DeliveryPrivacyError):
                        router.select(candidate).deliver(candidate, bundle, "safe patch", policy)
        opener.assert_not_called()

    def test_public_scope_and_skill_target_tier_parity(self) -> None:
        for tier, scope, target, reason in (
            ("public", "repo-a", "public_skill", "public_scope_mismatch"),
            ("single_repo", "repo-a", "public_skill", None),
            ("public", "global_public", "private_work_skill", None),
            ("single_repo", "repo-a", "private_work_skill", None),
        ):
            with self.subTest(tier=tier, scope=scope, target=target):
                with self.assertRaises(PrivacyPolicyDeniedError) as denied:
                    self.matrix.authorize_delivery(
                        candidate_privacy_tier=tier, candidate_scope_id=scope,
                        target_kind=target, host_role="primary", has_private_work_repo=True,
                    )
                if reason is not None:
                    self.assertEqual(denied.exception.reason_code, reason)

    def test_partial_target_binding_overrides_fail_closed_in_router_and_adapter(self) -> None:
        candidate = _candidate("single_repo", "repo-a", "repo_agents_md", "AGENTS.md")
        bundle = _bundle("single_repo", "repo-a")
        opener = Mock()
        for adapter_tier, adapter_scope, policy_tier, policy_scope in (
            (None, None, None, "repo-b"),
            ("single_repo", "repo-a", None, "repo-b"),
            ("public", "repo-a", "single_repo", None),
            (None, None, "invalid-tier", "repo-a"),
            ("invalid-tier", "repo-a", None, None),
        ):
            with self.subTest(binding=(adapter_tier, adapter_scope, policy_tier, policy_scope)):
                adapter = RepoLocalAgentsMDAdapter(
                    pr_opener=opener, target_repo_privacy_tier=adapter_tier,
                    target_repo_scope_id=adapter_scope,
                )
                policy = DeliveryPolicy(
                    "primary", "active", False, target_repo_privacy_tier=policy_tier,
                    target_repo_scope_id=policy_scope,
                )
                with self.assertRaises(DeliveryPrivacyError):
                    DeliveryRouter((adapter,)).evaluate_disposition(candidate, policy)
                with self.assertRaises(DeliveryPrivacyError):
                    adapter.deliver(candidate, bundle, "safe patch", policy)
        opener.assert_not_called()

    def test_llm_post_authorization_rg02_gate_never_calls_model_for_drafts_or_incomplete_bundles(self) -> None:
        complete = _bundle("public", "global_public")
        incomplete = _bundle("public", "global_public", complete=False)
        self.assertTrue(incomplete.zero_pii_verified)
        self.assertFalse(incomplete.scorable)
        unverified = replace(incomplete, zero_pii_verified=False)
        call = Mock(return_value={"label": "pass", "score": 1.0, "citations": [complete.bundle_id]})
        adapter = LLMJudgeAdapter(call, provider_profile=LOCAL_JEV_LOOPBACK_PROFILE)
        for bundle in ({"privacyTier": "public"}, object(), incomplete, unverified):
            with self.subTest(bundle_type=type(bundle).__name__):
                result = adapter.evaluate(bundle, {"name": "rg02-test"})
                self.assertEqual(result.verdict, "incomplete_evidence")
                self.assertEqual((result.score, result.label, result.passed), (None, None, None))
        call.assert_not_called()
        self.assertEqual(adapter.evaluate(complete, {"name": "rg02-test"}).verdict, "scored")
        call.assert_called_once()

    def test_explicit_jev_profile_is_never_widened_for_builtin_clients(self) -> None:
        for client in (StdlibHttpJevClient(), DeterministicJevClient({"label": "pass"})):
            with self.subTest(client=type(client).__name__):
                client.noul = Mock()
                adapter = JevFastJudgeAdapter(client, provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE)
                self.assertIs(adapter.provider_profile, EXTERNAL_PUBLIC_LLM_PROFILE)
                with self.assertRaises(PrivacyPolicyDeniedError):
                    adapter.judge("question", privacy_tier="work", zero_pii_verified=True)
                client.noul.assert_not_called()
        default_http = JevFastJudgeAdapter(provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE)
        self.assertIs(default_http.provider_profile, EXTERNAL_PUBLIC_LLM_PROFILE)

    def test_external_discovery_denies_unverified_dossier_before_synthesis(self) -> None:
        dossier = _dossier()
        with self.assertRaises(PrivacyPolicyDeniedError):
            SlowSemanticDiscoveryAdapter(
                lambda _dossier, _context: "must not synthesize",
                stratified_target_rate=1.0,
                random_baseline_rate=0.0,
                provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE,
            ).discover((dossier,))
        with self.assertRaises(PrivacyPolicyDeniedError):
            SkillOptDiscoveryAdapter(
                lambda _dossier, _exposure, _context: "must not refine",
                provider_profile=EXTERNAL_PUBLIC_LLM_PROFILE,
            ).discover((dossier,))


if __name__ == "__main__":
    unittest.main()
