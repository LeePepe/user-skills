"""Comprehensive RG-01 PrivacyGuard unit tests (3-channel Zero-PII & EvidenceDraft promotion)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import unittest

import rsi_control
from rsi_control.evidence_models import (
    EvidenceArtifacts,
    EvidenceBundle,
    EvidenceRef,
    SessionDossier,
    SessionKey,
    SkillExposure,
    SkillVersionRef,
    ToolEvent,
    ToolSummary,
)
from rsi_control.privacy_guard import (
    DraftPromotionError,
    InMemoryEvidenceResolver,
    PrivacyGuard,
    PrivacyViolationError,
    PromotionProof,
    ResolvedEvidenceSlice,
)
from rsi_control.spec_validator import DEFAULT_SCHEMAS_DIR, SpecValidator


_SAMPLE_TRACE_BYTES = b'{"event":"tool_call","tool":"read","status":"ok"}\n'
_SAMPLE_TRACE_SHA256 = hashlib.sha256(_SAMPLE_TRACE_BYTES).hexdigest()


def _valid_pointer(
    *,
    pointer_uri: str = "rsi-source://primary-dev/gen-001/trace.jsonl",
    content_sha256: str = _SAMPLE_TRACE_SHA256,
) -> dict:
    return {
        "kind": "raw_pointer",
        "refId": "ptr-001",
        "sourceGenerationId": "gen-001",
        "contentSha256": content_sha256,
        "pointerUri": pointer_uri,
        "byteStart": 0,
        "byteEnd": len(_SAMPLE_TRACE_BYTES),
    }


def _valid_resolver(
    *,
    device_id: str = "primary-dev",
    privacy_tier: str = "public",
    scope_id: str = "global_public",
) -> InMemoryEvidenceResolver:
    resolver = InMemoryEvidenceResolver()
    resolver.register(
        "ptr-001",
        _SAMPLE_TRACE_BYTES,
        device_id=device_id,
        privacy_tier=privacy_tier,
        scope_id=scope_id,
    )
    return resolver


def _valid_dossier_draft() -> dict:
    return {
        "schemaVersion": "rsi-spec/v1",
        "dossierId": "dossier-001",
        "sessionKey": {
            "deviceId": "primary-dev",
            "agentHost": "pi",
            "externalSessionId": "session-001",
        },
        "privacyTier": "public",
        "scopeId": "global_public",
        "userIntent": "Refine skill contract validation",
        "toolSummary": {"totalCalls": 3, "errorCalls": 0, "distinctTools": ["read", "edit"]},
        "skillExposures": [{"skillSlug": "skill-contract", "exposureCount": 1}],
        "rawPointers": [_valid_pointer()],
        "zeroPiiVerified": False,
    }


def _valid_evidence_draft(*, eval_kind: str = "skill_edit_review") -> dict:
    return {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-001",
        "evalKind": eval_kind,
        "deviceId": "primary-dev",
        "privacyTier": "public",
        "scopeId": "global_public",
        "sourceObservationIds": ["obs-001"],
        "dossier": _valid_dossier_draft(),
        "userIntent": "Refine skill contract validation",
        "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skillVersions": [{"skillSlug": "skill-contract", "contentSha256": "b" * 64}],
        "artifacts": {
            "diff": "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-a\n+b\n",
            "verifyOutput": "Ran 10 tests in 0.02s\nOK",
            "rawPointers": [_valid_pointer()],
        },
        "zeroPiiVerified": False,
        "scorable": False,
        "missingArtifacts": [],
        "assembledAtUtcMs": 1_760_000_000_000,
    }


class TestPrivacyGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.guard = PrivacyGuard()
        cls.validator = SpecValidator(DEFAULT_SCHEMAS_DIR)

    def test_audit_three_channels_and_zero_false_positives(self) -> None:
        # Clean payload with RFC 2606 email + 40-hex commit SHA passes
        clean = "alice@example.com commit=a2e08ab586c0c962b19a74cec89781c8bd6f88fa"
        res_clean = self.guard.audit_payload(clean)
        self.assertTrue(res_clean.ok)
        self.assertEqual(res_clean.violations, ())

        # Synthetic PII vectors constructed dynamically so test source itself stays Zero-PII
        vectors = [
            ("/Us" + "ers/someone/file.txt", "raw:home_path_mac"),
            ("/us" + "ers/alice/docs", "raw:home_path_mac"),
            ("/Us" + "ers/示例用户/file.txt", "raw:home_path_mac"),
            ("/ho" + "me/devuser/work.py", "raw:home_path_linux"),
            ("/HO" + "ME/devuser/work.py", "raw:home_path_linux"),
            ("/ho" + "me/开发用户/work.py", "raw:home_path_linux"),
            ("/Vol" + "umes/SecretDrive/data", "raw:local_path_volumes"),
            ("/private/" + "var/folders/tmp", "raw:local_path_private_var"),
            ("user%40corp" + ".invalid", "decoded:email_domain:corp.invalid"),
            ("host=192." + "168.1.42", "raw:ipv4_192"),
            ("host=10." + "20.30.40", "raw:ipv4_10"),
            ("host=172." + "16.0.10", "raw:ipv4_172"),
            ("id=12345678-" + "1234-4123-8123-123456789abc", "raw:uuid"),
            ("actor=bot_" + "123456789012", "raw:bot_id"),
            ("C:\\Us" + "ers\\bob\\file", "raw:local_path_win"),
            ('"C:\\\\Us' + 'ers\\\\someone\\\\file.txt"', "raw:local_path_win"),
            ('"c:\\\\us' + 'ers\\\\someone\\\\file.txt"', "raw:local_path_win"),
            ('"D:\\\\uSe' + 'Rs\\\\示例用户\\\\file.txt"', "raw:local_path_win"),
            ('"D:\\\\uSe' + 'Rs\\\\\\u793a\\u4f8b\\u7528\\u6237\\\\file.txt"', "json_string:local_path_win"),
            ('"\\u002fUs' + 'ers\\/someone\\/file.txt"', "json_string:home_path_mac"),
            (
                'Prose with stray " quote\n```json\n{"path":"\\u002fUs'
                + 'ers\\/someone\\/file.txt"}\n```',
                "json_string:home_path_mac",
            ),
        ]
        for sample, expected_tag in vectors:
            audit = self.guard.audit_payload(sample)
            self.assertFalse(audit.ok, f"Expected PII hit for {expected_tag}")
            self.assertIn(expected_tag, audit.violations)

    def test_audit_explicit_allowlist_for_controlled_synthetic_tests(self) -> None:
        synthetic = "/Us" + "ers/synthetic_fixture/file.txt"
        self.assertFalse(self.guard.audit_payload(synthetic).ok)
        allowed = self.guard.audit_payload(synthetic, allowed_literals=(synthetic,))
        self.assertTrue(allowed.ok)

    def test_promote_complete_draft_produces_schema_valid_scorable_bundle(self) -> None:
        draft = _valid_evidence_draft()
        bundle = self.guard.promote_draft(draft, evidence_resolver=_valid_resolver())
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.evidence_complete)
        self.assertTrue(bundle.scorable)
        self.assertIsNone(bundle.incomplete_reason)
        self.assertEqual(bundle.missing_artifacts, ())
        self.assertIsNotNone(bundle.dossier)
        assert bundle.dossier is not None
        self.assertTrue(bundle.dossier.zero_pii_verified)

        # Must pass rsi-evidence-bundle.schema.json 100%
        res = self.validator.validate_document(bundle.to_wire_dict(), "rsi-evidence-bundle.schema.json")
        self.assertTrue(res.ok, res.messages)

    def test_promote_fails_closed_without_resolver_or_on_bad_evidence_slice(self) -> None:
        draft = _valid_evidence_draft()

        # 1. evidence_resolver=None -> fail-closed (not scorable!)
        no_resolver_bundle = self.guard.promote_draft(draft)
        self.assertTrue(no_resolver_bundle.zero_pii_verified)
        self.assertFalse(no_resolver_bundle.evidence_complete)
        self.assertFalse(no_resolver_bundle.scorable)
        self.assertIsNotNone(no_resolver_bundle.incomplete_reason)
        self.assertIn("evidence_resolver_required", no_resolver_bundle.missing_artifacts)
        self.assertTrue(
            self.validator.validate_document(
                no_resolver_bundle.to_wire_dict(), "rsi-evidence-bundle.schema.json"
            ).ok
        )

        # 2. Expired / unavailable retention status -> fail-closed
        expired_resolver = InMemoryEvidenceResolver(
            {
                "ptr-001": ResolvedEvidenceSlice(
                    available=False,
                    retention_status="expired",
                    content_bytes=None,
                    actual_sha256=None,
                )
            }
        )
        expired_bundle = self.guard.promote_draft(draft, evidence_resolver=expired_resolver)
        self.assertFalse(expired_bundle.evidence_complete)
        self.assertFalse(expired_bundle.scorable)
        self.assertTrue(any("pointer_unavailable:ptr-001:expired" in m for m in expired_bundle.missing_artifacts))

        # 3. Byte-exact SHA-256 mismatch -> fail-closed
        tampered_resolver = InMemoryEvidenceResolver(
            {"ptr-001": b"tampered-bytes"},
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        tampered_bundle = self.guard.promote_draft(draft, evidence_resolver=tampered_resolver)
        self.assertFalse(tampered_bundle.evidence_complete)
        self.assertFalse(tampered_bundle.scorable)
        self.assertIn("pointer_sha256_mismatch:ptr-001", tampered_bundle.missing_artifacts)

        # 4. Missing authoritative scope/ownership on resolved slice -> fail-closed
        unscoped_resolver = InMemoryEvidenceResolver({"ptr-001": _SAMPLE_TRACE_BYTES})
        unscoped_bundle = self.guard.promote_draft(draft, evidence_resolver=unscoped_resolver)
        self.assertTrue(unscoped_bundle.zero_pii_verified)
        self.assertFalse(unscoped_bundle.evidence_complete)
        self.assertFalse(unscoped_bundle.scorable)
        self.assertEqual(unscoped_bundle.incomplete_reason, "unverified_pointer_scope")
        self.assertIn("unverified_pointer_scope", unscoped_bundle.missing_artifacts)

        # 5. Authoritative scope mismatch (work slice in public bundle) -> PrivacyViolationError even with matching SHA-256!
        work_scoped_resolver = InMemoryEvidenceResolver()
        work_scoped_resolver.register(
            "ptr-001",
            _SAMPLE_TRACE_BYTES,
            device_id="primary-dev",
            privacy_tier="work",
            scope_id="work-repo-alpha",
        )
        with self.assertRaises(PrivacyViolationError) as ctx_scope:
            self.guard.promote_draft(draft, evidence_resolver=work_scoped_resolver)
        self.assertIn("RG-01 pointer scope mismatch", str(ctx_scope.exception))

        # 6. Authoritative device_id mismatch -> PrivacyViolationError even with matching SHA-256!
        other_dev_resolver = InMemoryEvidenceResolver()
        other_dev_resolver.register(
            "ptr-001",
            _SAMPLE_TRACE_BYTES,
            device_id="other-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        with self.assertRaises(PrivacyViolationError):
            self.guard.promote_draft(draft, evidence_resolver=other_dev_resolver)

        # 7. Missing/blank userIntent -> fail-closed even with valid resolver
        blank_intent = _valid_evidence_draft()
        blank_intent["userIntent"] = "   "
        blank_bundle = self.guard.promote_draft(blank_intent, evidence_resolver=_valid_resolver())
        self.assertFalse(blank_bundle.evidence_complete)
        self.assertFalse(blank_bundle.scorable)
        self.assertIn("userIntent", blank_bundle.missing_artifacts)

    def test_promote_empty_or_incomplete_draft_never_marked_scorable(self) -> None:
        # Missing diff, verifyOutput, rawPointers, and dossier
        empty_draft = {
            "schemaVersion": "rsi-spec/v1",
            "draftId": "draft-empty",
            "evalKind": "skill_edit_review",
            "deviceId": "primary-dev",
            "privacyTier": "public",
            "scopeId": "global_public",
            "sourceObservationIds": ["obs-001"],
            "dossier": None,
            "userIntent": "Attempt review without artifacts",
            "toolEvents": [],
            "skillVersions": [],
            "artifacts": {"diff": None, "verifyOutput": None, "rawPointers": []},
            "zeroPiiVerified": False,
            "scorable": False,
            "assembledAtUtcMs": 1_760_000_000_000,
        }
        bundle = self.guard.promote_draft(empty_draft, evidence_resolver=_valid_resolver())
        self.assertTrue(bundle.zero_pii_verified)
        self.assertFalse(bundle.evidence_complete)
        self.assertFalse(bundle.scorable)
        self.assertIn("artifacts.rawPointers", bundle.missing_artifacts)
        self.assertIn("artifacts.diff", bundle.missing_artifacts)
        self.assertIn("artifacts.verifyOutput", bundle.missing_artifacts)
        self.assertIn("dossier", bundle.missing_artifacts)

        # Even incomplete bundles must validate 100% against rsi-evidence-bundle.schema.json
        res = self.validator.validate_document(bundle.to_wire_dict(), "rsi-evidence-bundle.schema.json")
        self.assertTrue(res.ok, res.messages)

    def test_promote_rejects_pii_spoofing_scope_rule_pointer_uri_and_bundle_id_pii(self) -> None:
        # 1. PII in draft -> PrivacyViolationError
        pii_draft = _valid_evidence_draft()
        pii_draft["userIntent"] = "Inspect /Us" + "ers/alice/secret.txt"
        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(pii_draft, evidence_resolver=_valid_resolver())
        self.assertTrue(any("home_path_mac" in v for v in ctx.exception.violations))

        # 2. PII in caller-provided bundle_id -> PrivacyViolationError (full-payload final RG-01 audit)
        with self.assertRaises(PrivacyViolationError) as ctx_bid:
            self.guard.promote_draft(
                _valid_evidence_draft(),
                bundle_id="bundle-/Us" + "ers/alice/leak",
                evidence_resolver=_valid_resolver(),
            )
        self.assertTrue(any("home_path_mac" in v for v in ctx_bid.exception.violations))

        # 3. Spoofed zeroPiiVerified=True or scorable=True on draft -> DraftPromotionError
        spoofed = _valid_evidence_draft()
        spoofed["zeroPiiVerified"] = True
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(spoofed, evidence_resolver=_valid_resolver())

        spoofed_scorable = _valid_evidence_draft()
        spoofed_scorable["scorable"] = True
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(spoofed_scorable, evidence_resolver=_valid_resolver())

        # 4. scopePrivacyRule violation (work + global_public) -> DraftPromotionError
        bad_scope = _valid_evidence_draft()
        bad_scope["privacyTier"] = "work"
        bad_scope["scopeId"] = "global_public"
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(bad_scope, evidence_resolver=_valid_resolver())

        # 5. Envelope <-> dossier (deviceId, privacyTier, scopeId) mismatch -> PrivacyViolationError
        mismatch_dev = _valid_evidence_draft()
        mismatch_dev["dossier"]["sessionKey"]["deviceId"] = "other-dev"
        with self.assertRaises(PrivacyViolationError):
            self.guard.promote_draft(mismatch_dev, evidence_resolver=_valid_resolver())

        mismatch_tier = _valid_evidence_draft()
        mismatch_tier["dossier"]["privacyTier"] = "work"
        mismatch_tier["dossier"]["scopeId"] = "work-repo-a"
        with self.assertRaises(PrivacyViolationError):
            self.guard.promote_draft(mismatch_tier, evidence_resolver=_valid_resolver())

        # 6. Invalid pointerUri formats (absolute, file://, Windows drive, home-relative, traversal, percent-encoding) -> DraftPromotionError
        for bad_uri in (
            "/etc/passwd",
            "file:///tmp/trace.jsonl",
            "~/secrets/trace.jsonl",
            "../outside/trace.jsonl",
            "D:\\data\\trace.jsonl",
            "rsi-source://pi/gen-1/%2e%2e%2fsecret.jsonl",
            "rsi-source://pi/gen-1/foo%2fbar.jsonl",
            "rsi-source://pi/gen-1/foo%5cbar.jsonl",
            "rsi-source://pi/gen-1/foo%00bar.jsonl",
            "docs/%2e%2e%2fsecret.txt",
            "rsi-source://only-two/parts",
        ):
            bad_ptr = _valid_evidence_draft()
            bad_ptr["artifacts"]["rawPointers"][0]["pointerUri"] = bad_uri
            with self.assertRaises(DraftPromotionError, msg=f"Should reject pointerUri {bad_uri!r}"):
                self.guard.promote_draft(bad_ptr, evidence_resolver=_valid_resolver())

        # 7. Invalid rawPointer SHA-256 -> DraftPromotionError
        bad_sha = _valid_evidence_draft()
        bad_sha["artifacts"]["rawPointers"][0]["contentSha256"] = "not-a-valid-sha256"
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(bad_sha, evidence_resolver=_valid_resolver())

    def test_evidence_bundle_and_dossier_mint_context_prevents_direct_and_replace_forgery(self) -> None:
        ref = EvidenceRef(
            kind="raw_pointer",
            ref_id="ptr-1",
            source_generation_id="gen-1",
            content_sha256=_SAMPLE_TRACE_SHA256,
            pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
            byte_start=0,
            byte_end=10,
        )
        # 1. Direct SessionDossier(zero_pii_verified=True) bypassing PrivacyGuard must raise PermissionError
        with self.assertRaises(PermissionError):
            SessionDossier(
                dossier_id="dos-forged",
                session_key=SessionKey(device_id="primary-dev", agent_host="pi", external_session_id="s-1"),
                privacy_tier="public",
                scope_id="global_public",
                user_intent="Forged dossier",
                tool_summary=ToolSummary(total_calls=1, error_calls=0),
                skill_exposures=(SkillExposure(skill_slug="skill-contract", exposure_count=1),),
                raw_pointers=(ref,),
                zero_pii_verified=True,
            )

        # 2. Direct EvidenceBundle(zero_pii_verified=True) or (scorable=True) bypassing PrivacyGuard must raise PermissionError
        with self.assertRaises(PermissionError):
            EvidenceBundle(
                bundle_id="bundle-forged",
                eval_kind="candidate_admission",
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-1",),
                dossier=None,
                user_intent="Forged bundle",
                tool_events=(),
                skill_versions=(),
                artifacts=EvidenceArtifacts(raw_pointers=(ref,)),
                zero_pii_verified=True,
                evidence_complete=False,
                scorable=False,
                missing_artifacts=("dossier",),
                assembled_at_utc_ms=1_760_000_000_000,
            )

        with self.assertRaises(PermissionError):
            EvidenceBundle(
                bundle_id="bundle-forged-scorable",
                eval_kind="candidate_admission",
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-1",),
                dossier=None,
                user_intent="Forged scorable",
                tool_events=(),
                skill_versions=(),
                artifacts=EvidenceArtifacts(raw_pointers=(ref,)),
                zero_pii_verified=False,
                evidence_complete=False,
                scorable=True,
                missing_artifacts=("dossier",),
                assembled_at_utc_ms=1_760_000_000_000,
            )

        # 3. dataclasses.replace() on validly promoted EvidenceBundle and SessionDossier MUST raise PermissionError!
        valid_bundle = self.guard.promote_draft(_valid_evidence_draft(), evidence_resolver=_valid_resolver())
        assert valid_bundle.dossier is not None
        with self.assertRaises(PermissionError):
            dataclasses.replace(valid_bundle, scorable=True)
        with self.assertRaises(PermissionError):
            dataclasses.replace(valid_bundle, user_intent="tampered")
        with self.assertRaises(PermissionError):
            dataclasses.replace(valid_bundle.dossier, user_intent="tampered")

        incomplete_bundle = self.guard.promote_draft(_valid_evidence_draft())  # no resolver -> incomplete
        with self.assertRaises(PermissionError):
            dataclasses.replace(
                incomplete_bundle,
                evidence_complete=True,
                scorable=True,
                missing_artifacts=(),
            )

        # 4. Unverified (zero_pii_verified=False, scorable=False) is allowed
        unverified = EvidenceBundle(
            bundle_id="bundle-unverified",
            eval_kind="candidate_admission",
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
            source_observation_ids=("obs-1",),
            dossier=None,
            user_intent="Unverified staging",
            tool_events=(),
            skill_versions=(),
            artifacts=EvidenceArtifacts(raw_pointers=(ref,)),
            zero_pii_verified=False,
            evidence_complete=False,
            scorable=False,
            missing_artifacts=("dossier",),
            assembled_at_utc_ms=1_760_000_000_000,
        )
        self.assertFalse(unverified.zero_pii_verified)
        self.assertFalse(unverified.scorable)

    def test_strict_field_types_real_bool_checks_and_single_use_payload_bound_mint(self) -> None:
        import rsi_control.evidence_models as em

        # _authorize_single_mint must NOT be exported in __all__
        self.assertNotIn("_authorize_single_mint", em.__all__)

        # (a) Dict inside observationIds MUST be rejected by both promote_draft() and SessionDossier()
        bad_obs_draft = _valid_evidence_draft()
        bad_obs_draft["dossier"]["observationIds"] = [{"injected": "dict"}]
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(bad_obs_draft, evidence_resolver=_valid_resolver())

        ref = EvidenceRef(
            kind="raw_pointer",
            ref_id="ptr-1",
            source_generation_id="gen-1",
            content_sha256=_SAMPLE_TRACE_SHA256,
            pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
            byte_start=0,
            byte_end=10,
        )
        with self.assertRaises(ValueError):
            SessionDossier(
                dossier_id="dos-bad-obs",
                session_key=SessionKey(device_id="primary-dev", agent_host="pi", external_session_id="s-1"),
                privacy_tier="public",
                scope_id="global_public",
                user_intent="Check obs type",
                tool_summary=ToolSummary(total_calls=1, error_calls=0),
                skill_exposures=(SkillExposure(skill_slug="skill-contract", exposure_count=1),),
                raw_pointers=(ref,),
                zero_pii_verified=False,
                observation_ids=({"bad": 1},),  # type: ignore[arg-type]
            )

        # (b) dataclasses.replace with truthy int (1) for scorable or zero_pii_verified MUST be rejected
        valid_bundle = self.guard.promote_draft(_valid_evidence_draft(), evidence_resolver=_valid_resolver())
        with self.assertRaises(ValueError):
            dataclasses.replace(valid_bundle, scorable=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            dataclasses.replace(valid_bundle, zero_pii_verified=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            dataclasses.replace(valid_bundle, evidence_complete=1)  # type: ignore[arg-type]

        # (c) Single-use, payload-bound mint authorization rejects reuse AND mutated payload digests
        assert valid_bundle.dossier is not None
        dossier_wire = valid_bundle.dossier.to_wire_dict()
        dossier_digest = em._compute_dossier_mint_digest(dossier_wire)

        # Mutated object fails digest check with PermissionError
        with em._authorize_single_mint(dossier_digest):
            with self.assertRaises(PermissionError):
                SessionDossier(
                    dossier_id="dos-mutated",
                    session_key=valid_bundle.dossier.session_key,
                    privacy_tier=valid_bundle.dossier.privacy_tier,
                    scope_id=valid_bundle.dossier.scope_id,
                    user_intent="Tampered intent",
                    tool_summary=valid_bundle.dossier.tool_summary,
                    skill_exposures=valid_bundle.dossier.skill_exposures,
                    raw_pointers=valid_bundle.dossier.raw_pointers,
                    zero_pii_verified=True,
                )

        # Single-use token succeeds once for exact payload, then second construction in same context fails!
        with em._authorize_single_mint(dossier_digest):
            minted_once = SessionDossier(
                dossier_id=valid_bundle.dossier.dossier_id,
                session_key=valid_bundle.dossier.session_key,
                privacy_tier=valid_bundle.dossier.privacy_tier,
                scope_id=valid_bundle.dossier.scope_id,
                user_intent=valid_bundle.dossier.user_intent,
                tool_summary=valid_bundle.dossier.tool_summary,
                skill_exposures=valid_bundle.dossier.skill_exposures,
                raw_pointers=valid_bundle.dossier.raw_pointers,
                zero_pii_verified=True,
            )
            self.assertTrue(minted_once.zero_pii_verified)
            with self.assertRaises(PermissionError):
                SessionDossier(
                    dossier_id=valid_bundle.dossier.dossier_id,
                    session_key=valid_bundle.dossier.session_key,
                    privacy_tier=valid_bundle.dossier.privacy_tier,
                    scope_id=valid_bundle.dossier.scope_id,
                    user_intent=valid_bundle.dossier.user_intent,
                    tool_summary=valid_bundle.dossier.tool_summary,
                    skill_exposures=valid_bundle.dossier.skill_exposures,
                    raw_pointers=valid_bundle.dossier.raw_pointers,
                    zero_pii_verified=True,
                )

    def test_audit_collapses_mixed_and_repeated_path_separators(self) -> None:
        vectors = [
            ("/Us" + "ers//synthetic-user/file", "raw:home_path_mac"),
            ("/Us" + "ers\\\\//synthetic-user/file", "raw:home_path_mac"),
            ("/Us" + "ers%2F%2Fsynthetic-user/file", "decoded:home_path_mac"),
            ('"\\u002fUs' + 'ers\\/\\/synthetic-user\\/file"', "json_string:home_path_mac"),
            ("C:\\\\//Us" + "ers//\\synthetic-user\\file", "raw:local_path_win"),
        ]
        for sample, expected_tag in vectors:
            res = self.guard.audit_text(sample)
            self.assertFalse(res.ok, f"audit_text() must catch repeated/mixed separators for {expected_tag}")
            self.assertIn(expected_tag, res.violations)

    def test_strict_tool_event_and_scalar_types_reject_mutable_payloads_and_wire_dict_has_zero_aliases(self) -> None:
        # (a) Draft with ToolEvent.summary = ["clean"] or {"k": "v"} MUST be rejected fail-closed before minting
        for bad_summary in (["clean"], {"k": "v"}, 123, True):
            with self.assertRaises(ValueError, msg=f"ToolEvent must reject summary={bad_summary!r}"):
                ToolEvent(sequence=0, tool_name="read", status="ok", summary=bad_summary)  # type: ignore[arg-type]

            bad_draft = _valid_evidence_draft()
            bad_draft["toolEvents"] = [
                {"sequence": 0, "toolName": "read", "status": "ok", "summary": bad_summary}
            ]
            with self.assertRaises(DraftPromotionError, msg=f"promote_draft must reject summary={bad_summary!r}"):
                self.guard.promote_draft(bad_draft, evidence_resolver=_valid_resolver())

        # Strict int checks (reject bool & float) on ToolEvent, EvidenceRef, SkillVersionRef
        for bad_num in (True, False, 1.5, "10", [1]):
            with self.assertRaises(ValueError):
                ToolEvent(sequence=0, tool_name="read", status="ok", exit_code=bad_num)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                ToolEvent(sequence=0, tool_name="read", status="ok", duration_ms=bad_num)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                ToolEvent(sequence=0, tool_name="read", status="ok", timestamp_utc_ms=bad_num)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer",
                ref_id="ptr-1",
                source_generation_id="gen-1",
                content_sha256=_SAMPLE_TRACE_SHA256,
                pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
                byte_start=0,
                byte_end=10,
                captured_at=["not-a-str"],  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            SkillVersionRef(skill_slug="skill-contract", version={"bad": 1})  # type: ignore[arg-type]

        # (b) Mutating returned bundle.to_wire_dict() MUST NOT mutate bundle
        draft = _valid_evidence_draft()
        draft["toolEvents"] = [
            {"sequence": 0, "toolName": "read", "status": "ok", "summary": "clean summary", "exitCode": 0}
        ]
        bundle = self.guard.promote_draft(draft, evidence_resolver=_valid_resolver())
        wire1 = bundle.to_wire_dict()
        wire1["sourceObservationIds"].append("mutated-obs")
        wire1["missingArtifacts"].append("mutated-missing")
        wire1["toolEvents"][0]["summary"] = "mutated-summary"
        wire1["toolEvents"].append({"sequence": 99, "toolName": "evil", "status": "ok"})
        wire1["artifacts"]["rawPointers"][0]["refId"] = "mutated-ref"
        wire1["dossier"]["toolSummary"]["distinctTools"].append("mutated-tool")

        wire2 = bundle.to_wire_dict()
        self.assertEqual(bundle.source_observation_ids, ("obs-001",))
        self.assertEqual(bundle.missing_artifacts, ())
        self.assertEqual(len(bundle.tool_events), 1)
        self.assertEqual(bundle.tool_events[0].summary, "clean summary")
        self.assertEqual(bundle.artifacts.raw_pointers[0].ref_id, "ptr-001")
        assert bundle.dossier is not None
        self.assertEqual(bundle.dossier.tool_summary.distinct_tools, ("read", "edit"))
        self.assertEqual(wire2["toolEvents"][0]["summary"], "clean summary")
        self.assertEqual(wire2["sourceObservationIds"], ["obs-001"])
        self.assertEqual(wire2["dossier"]["toolSummary"]["distinctTools"], ["read", "edit"])

    def test_exact_scalar_exact_model_types_and_strict_resolved_evidence_slice(self) -> None:
        # (a) int subclass overriding __lt__ is rejected on timestamps (model constructors AND promote_draft)
        class SneakyInt(int):
            def __lt__(self, other: object) -> bool:
                return False

        sneaky_neg = SneakyInt(-999)
        ref = EvidenceRef(
            kind="raw_pointer",
            ref_id="ptr-1",
            source_generation_id="gen-1",
            content_sha256=_SAMPLE_TRACE_SHA256,
            pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
            byte_start=0,
            byte_end=10,
        )
        with self.assertRaises(ValueError):
            EvidenceBundle(
                bundle_id="bundle-sneaky",
                eval_kind="candidate_admission",
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-1",),
                dossier=None,
                user_intent="Sneaky int timestamp",
                tool_events=(),
                skill_versions=(),
                artifacts=EvidenceArtifacts(raw_pointers=(ref,)),
                zero_pii_verified=False,
                evidence_complete=False,
                scorable=False,
                missing_artifacts=("dossier",),
                assembled_at_utc_ms=sneaky_neg,
            )
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer",
                ref_id="ptr-1",
                source_generation_id="gen-1",
                content_sha256=_SAMPLE_TRACE_SHA256,
                pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
                byte_start=0,
                byte_end=10,
                captured_at_utc_ms=sneaky_neg,
            )
        with self.assertRaises(ValueError):
            ToolEvent(sequence=0, tool_name="read", status="ok", timestamp_utc_ms=sneaky_neg)

        sneaky_draft = _valid_evidence_draft()
        sneaky_draft["assembledAtUtcMs"] = sneaky_neg
        with self.assertRaises(DraftPromotionError):
            self.guard.promote_draft(sneaky_draft, evidence_resolver=_valid_resolver())

        # (b) EvidenceRef subclass overriding to_wire_dict() to return a mutable dict is rejected fail-closed
        shared_mutable_wire: dict = {"kind": "raw_pointer", "refId": "mutated"}

        class EvilEvidenceRef(EvidenceRef):
            def to_wire_dict(self) -> dict:
                return shared_mutable_wire

        evil_ref = EvilEvidenceRef(
            kind="raw_pointer",
            ref_id="ptr-1",
            source_generation_id="gen-1",
            content_sha256=_SAMPLE_TRACE_SHA256,
            pointer_uri="rsi-source://pi/gen-1/trace.jsonl",
            byte_start=0,
            byte_end=10,
        )
        with self.assertRaises(ValueError):
            EvidenceArtifacts(raw_pointers=(evil_ref,))
        with self.assertRaises(ValueError):
            SessionDossier(
                dossier_id="dos-evil-ref",
                session_key=SessionKey(device_id="primary-dev", agent_host="pi", external_session_id="s-1"),
                privacy_tier="public",
                scope_id="global_public",
                user_intent="Evil ref subclass",
                tool_summary=ToolSummary(total_calls=1, error_calls=0),
                skill_exposures=(SkillExposure(skill_slug="skill-contract", exposure_count=1),),
                raw_pointers=(evil_ref,),
                zero_pii_verified=False,
            )

        # (c) ResolvedEvidenceSlice rejects available="false" directly, and resolver returning
        #     non-ResolvedEvidenceSlice or available="false" fails closed!
        with self.assertRaises(ValueError):
            ResolvedEvidenceSlice(
                available="false",  # type: ignore[arg-type]
                retention_status="available",
                content_bytes=_SAMPLE_TRACE_BYTES,
                actual_sha256=_SAMPLE_TRACE_SHA256,
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
            )

        class FakeSlice:
            available = "false"
            retention_status = "available"
            content_bytes = _SAMPLE_TRACE_BYTES
            actual_sha256 = _SAMPLE_TRACE_SHA256
            device_id = "primary-dev"
            privacy_tier = "public"
            scope_id = "global_public"

        class NonSliceResolver:
            def resolve(self, pointer: EvidenceRef):  # type: ignore[no-untyped-def]
                return FakeSlice()

        bundle_fake = self.guard.promote_draft(
            _valid_evidence_draft(),
            evidence_resolver=NonSliceResolver(),  # type: ignore[arg-type]
        )
        self.assertFalse(bundle_fake.evidence_complete)
        self.assertFalse(bundle_fake.scorable)
        self.assertIn("invalid_resolved_slice:ptr-001", bundle_fake.missing_artifacts)

        class SubclassSlice(ResolvedEvidenceSlice):
            pass

        class SubclassSliceResolver:
            def resolve(self, pointer: EvidenceRef) -> ResolvedEvidenceSlice:
                return SubclassSlice(
                    available=True,
                    retention_status="available",
                    content_bytes=_SAMPLE_TRACE_BYTES,
                    actual_sha256=_SAMPLE_TRACE_SHA256,
                    device_id="primary-dev",
                    privacy_tier="public",
                    scope_id="global_public",
                )

        bundle_sub = self.guard.promote_draft(
            _valid_evidence_draft(),
            evidence_resolver=SubclassSliceResolver(),
        )
        self.assertFalse(bundle_sub.evidence_complete)
        self.assertFalse(bundle_sub.scorable)
        self.assertIn("invalid_resolved_slice:ptr-001", bundle_sub.missing_artifacts)

    def test_evidence_ref_rejects_half_present_reversed_or_out_of_range_coordinates_before_resolution(self) -> None:
        resolve_calls = 0

        class SpyResolver:
            def resolve(self, ref: EvidenceRef) -> ResolvedEvidenceSlice:
                nonlocal resolve_calls
                resolve_calls += 1
                raise AssertionError("Resolver must NOT be invoked for invalid EvidenceRef coordinates")

        invalid_coord_cases = (
            {"byteStart": 10, "byteEnd": 2},
            {"byteStart": 0, "byteEnd": None},
            {"byteStart": None, "byteEnd": 10},
            {"byteStart": -1, "byteEnd": 5},
            {"lineStart": 5, "lineEnd": 2},
            {"lineStart": 1, "lineEnd": None},
            {"lineStart": None, "lineEnd": 5},
            {"lineStart": 0, "lineEnd": 5},
            {"byteStart": 0, "byteEnd": 10, "lineStart": 1, "lineEnd": None},
            {"byteStart": 0, "byteEnd": None, "lineStart": 1, "lineEnd": 2},
            {"byteStart": None, "byteEnd": None, "lineStart": None, "lineEnd": None},
        )
        for coords in invalid_coord_cases:
            # 1. Direct EvidenceRef constructor rejects with ValueError
            with self.assertRaises(ValueError, msg=f"EvidenceRef must reject coords={coords!r}"):
                EvidenceRef(
                    kind="raw_pointer",
                    ref_id="ptr-coord",
                    source_generation_id="gen-001",
                    content_sha256=_SAMPLE_TRACE_SHA256,
                    pointer_uri="rsi-source://primary-dev/gen-001/trace.jsonl",
                    byte_start=coords.get("byteStart"),
                    byte_end=coords.get("byteEnd"),
                    line_start=coords.get("lineStart"),
                    line_end=coords.get("lineEnd"),
                )

            # 2. PrivacyGuard.promote_draft rejects with DraftPromotionError BEFORE resolver is called
            draft = _valid_evidence_draft()
            bad_ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-001",
                "sourceGenerationId": "gen-001",
                "contentSha256": _SAMPLE_TRACE_SHA256,
                "pointerUri": "rsi-source://primary-dev/gen-001/trace.jsonl",
            }
            bad_ptr.update(coords)
            draft["artifacts"]["rawPointers"] = [bad_ptr]
            with self.assertRaises(DraftPromotionError, msg=f"promote_draft must reject coords={coords!r}"):
                self.guard.promote_draft(draft, evidence_resolver=SpyResolver())  # type: ignore[arg-type]

        self.assertEqual(resolve_calls, 0, "Resolver must never be called for malformed EvidenceRef coordinates")

    def test_promote_rejects_pointer_uri_device_mismatch_even_when_resolver_matches_envelope(self) -> None:
        draft = _valid_evidence_draft()
        draft["deviceId"] = "dev-a"
        draft["dossier"]["sessionKey"]["deviceId"] = "dev-a"
        draft["artifacts"]["rawPointers"] = [
            _valid_pointer(pointer_uri="rsi-source://dev-b/gen-001/trace.jsonl")
        ]
        draft["dossier"]["rawPointers"] = [
            _valid_pointer(pointer_uri="rsi-source://dev-a/gen-001/trace.jsonl")
        ]

        # Resolver returns dev-a scope AND matching SHA-256 hash -> STILL must raise PrivacyViolationError!
        matching_resolver = _valid_resolver(
            device_id="dev-a",
            privacy_tier="public",
            scope_id="global_public",
        )
        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=matching_resolver)
        self.assertIn("RG-01 pointer URI device mismatch", str(ctx.exception))

        # Also rejected when mismatch is inside dossier.rawPointers (even with evidence_resolver=None)
        dossier_mismatch = _valid_evidence_draft()
        dossier_mismatch["deviceId"] = "dev-a"
        dossier_mismatch["dossier"]["sessionKey"]["deviceId"] = "dev-a"
        dossier_mismatch["artifacts"]["rawPointers"] = [
            _valid_pointer(pointer_uri="rsi-source://dev-a/gen-001/trace.jsonl")
        ]
        dossier_mismatch["dossier"]["rawPointers"] = [
            _valid_pointer(pointer_uri="rsi-source://dev-b/gen-001/trace.jsonl")
        ]
        with self.assertRaises(PrivacyViolationError) as ctx_dos:
            self.guard.promote_draft(dossier_mismatch, evidence_resolver=None)
        self.assertIn("RG-01 pointer URI device mismatch", str(ctx_dos.exception))

    def test_promotion_proof_issue_verify_tamper_and_forgery_rejection(self) -> None:
        # Exported from rsi_control top-level package
        self.assertIs(rsi_control.PromotionProof, PromotionProof)
        self.assertIn("PromotionProof", rsi_control.__all__)

        # Strict exact type(x) is str enforcement on PromotionProof
        class StrSub(str):
            pass

        for bad_kwargs in (
            {"bundle_id": 123, "canonical_payload_sha256": "a" * 64, "signature": "b" * 64},
            {"bundle_id": StrSub("b-1"), "canonical_payload_sha256": "a" * 64, "signature": "b" * 64},
            {"bundle_id": "b-1", "canonical_payload_sha256": None, "signature": "b" * 64},
            {"bundle_id": "b-1", "canonical_payload_sha256": StrSub("a" * 64), "signature": "b" * 64},
            {"bundle_id": "b-1", "canonical_payload_sha256": "a" * 64, "signature": b"bytes"},
            {"bundle_id": "b-1", "canonical_payload_sha256": "a" * 64, "signature": StrSub("b" * 64)},
        ):
            with self.assertRaises(ValueError):
                PromotionProof(**bad_kwargs)  # type: ignore[arg-type]

        # 1. Valid promoted bundle -> issue_promotion_proof + verify_promotion_proof succeeds
        bundle = self.guard.promote_draft(_valid_evidence_draft(), evidence_resolver=_valid_resolver())
        bundle_json, proof = self.guard.issue_promotion_proof(bundle)
        self.assertIs(type(bundle_json), str)
        self.assertIs(type(proof), PromotionProof)
        self.assertEqual(proof.bundle_id, bundle.bundle_id)
        self.assertEqual(
            proof.canonical_payload_sha256,
            hashlib.sha256(bundle_json.encode("utf-8")).hexdigest(),
        )
        self.assertTrue(self.guard.verify_promotion_proof(bundle_json, proof))
        # Cross-instance verification in the same process also succeeds
        self.assertTrue(PrivacyGuard().verify_promotion_proof(bundle_json, proof))

        # 2. Modifying 1 byte of bundle_json (tampering diff, flipping scorable, or whitespace) -> False
        tampered_diff = bundle_json.replace("+b\\n", "+c\\n", 1)
        self.assertNotEqual(tampered_diff, bundle_json)
        self.assertFalse(self.guard.verify_promotion_proof(tampered_diff, proof))

        flipped_scorable = bundle_json.replace('"scorable":true', '"scorable":false', 1)
        self.assertNotEqual(flipped_scorable, bundle_json)
        self.assertFalse(self.guard.verify_promotion_proof(flipped_scorable, proof))

        non_canonical_ws = bundle_json + " "
        self.assertFalse(self.guard.verify_promotion_proof(non_canonical_ws, proof))

        # 3. Forged PromotionProof or type mismatches -> False
        forged_sig = PromotionProof(
            bundle_id=proof.bundle_id,
            canonical_payload_sha256=proof.canonical_payload_sha256,
            signature="0" * 64,
        )
        self.assertFalse(self.guard.verify_promotion_proof(bundle_json, forged_sig))

        forged_digest = PromotionProof(
            bundle_id=proof.bundle_id,
            canonical_payload_sha256="0" * 64,
            signature=proof.signature,
        )
        self.assertFalse(self.guard.verify_promotion_proof(bundle_json, forged_digest))

        forged_bid = PromotionProof(
            bundle_id="other-bundle",
            canonical_payload_sha256=proof.canonical_payload_sha256,
            signature=proof.signature,
        )
        self.assertFalse(self.guard.verify_promotion_proof(bundle_json, forged_bid))

        class SubProof(PromotionProof):
            pass

        sub_proof = SubProof(
            bundle_id=proof.bundle_id,
            canonical_payload_sha256=proof.canonical_payload_sha256,
            signature=proof.signature,
        )
        self.assertFalse(self.guard.verify_promotion_proof(bundle_json, sub_proof))
        self.assertFalse(self.guard.verify_promotion_proof(bundle_json, {"signature": proof.signature}))
        self.assertFalse(self.guard.verify_promotion_proof(StrSub(bundle_json), proof))
        self.assertFalse(self.guard.verify_promotion_proof(b"not-a-str", proof))  # type: ignore[arg-type]
        self.assertFalse(self.guard.verify_promotion_proof("not-json", proof))

        # 4. Unpromoted EvidenceBundle(zero_pii_verified=False, ...) and non-bundles -> PermissionError
        ref = EvidenceRef(
            kind="raw_pointer",
            ref_id="ptr-1",
            source_generation_id="gen-1",
            content_sha256=_SAMPLE_TRACE_SHA256,
            pointer_uri="rsi-source://primary-dev/gen-1/trace.jsonl",
            byte_start=0,
            byte_end=len(_SAMPLE_TRACE_BYTES),
        )
        unpromoted = EvidenceBundle(
            bundle_id="bundle-unpromoted",
            eval_kind="candidate_admission",
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
            source_observation_ids=("obs-1",),
            dossier=None,
            user_intent="Unpromoted staging bundle",
            tool_events=(),
            skill_versions=(),
            artifacts=EvidenceArtifacts(raw_pointers=(ref,)),
            zero_pii_verified=False,
            evidence_complete=False,
            scorable=False,
            missing_artifacts=("dossier",),
            assembled_at_utc_ms=1_760_000_000_000,
        )
        with self.assertRaises(PermissionError):
            self.guard.issue_promotion_proof(unpromoted)
        with self.assertRaises(PermissionError):
            self.guard.issue_promotion_proof({"bundleId": "not-a-bundle"})  # type: ignore[arg-type]

        unpromoted_json = json.dumps(
            unpromoted.to_wire_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        unpromoted_forged_proof = PromotionProof(
            bundle_id=unpromoted.bundle_id,
            canonical_payload_sha256=hashlib.sha256(unpromoted_json.encode("utf-8")).hexdigest(),
            signature="f" * 64,
        )
        self.assertFalse(self.guard.verify_promotion_proof(unpromoted_json, unpromoted_forged_proof))

    def test_promote_rejects_cross_session_artifact_pointer_lineage_fail_closed(self) -> None:
        session_a_bytes = _SAMPLE_TRACE_BYTES
        session_a_sha = _SAMPLE_TRACE_SHA256
        session_b_bytes = b'{"event":"tool_call","tool":"bash","status":"ok"}\n'
        session_b_sha = hashlib.sha256(session_b_bytes).hexdigest()

        ptr_a = {
            "kind": "raw_pointer",
            "refId": "ptr-session-a",
            "sourceGenerationId": "gen-1",
            "contentSha256": session_a_sha,
            "pointerUri": "rsi-source://primary-dev/gen-1/session-a.jsonl",
            "byteStart": 0,
            "byteEnd": len(session_a_bytes),
        }
        ptr_b = {
            "kind": "raw_pointer",
            "refId": "ptr-session-b",
            "sourceGenerationId": "gen-2",
            "contentSha256": session_b_sha,
            "pointerUri": "rsi-source://primary-dev/gen-2/session-b.jsonl",
            "byteStart": 0,
            "byteEnd": len(session_b_bytes),
        }

        resolver = InMemoryEvidenceResolver()
        resolver.register(
            "ptr-session-a",
            session_a_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        resolver.register(
            "ptr-session-b",
            session_b_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )

        # 1. Dossier references session A (gen-1), artifacts adds session B (gen-2, same public scope) -> REJECTED!
        cross_session_draft = _valid_evidence_draft()
        cross_session_draft["dossier"]["rawPointers"] = [ptr_a]
        cross_session_draft["artifacts"]["rawPointers"] = [ptr_a, ptr_b]

        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(cross_session_draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx.exception))
        self.assertIn("cross_session_pointer:ptr-session-b", ctx.exception.violations)

        # Even with evidence_resolver=None, cross-session artifact pointer is rejected fail-closed
        with self.assertRaises(PrivacyViolationError):
            self.guard.promote_draft(cross_session_draft, evidence_resolver=None)

        # 2. Same pointerUri but different sourceGenerationId -> REJECTED!
        diff_gen_ptr = dict(ptr_a, refId="ptr-diff-gen", sourceGenerationId="gen-2")
        diff_gen_draft = _valid_evidence_draft()
        diff_gen_draft["dossier"]["rawPointers"] = [ptr_a]
        diff_gen_draft["artifacts"]["rawPointers"] = [ptr_a, diff_gen_ptr]
        with self.assertRaises(PrivacyViolationError) as ctx_gen:
            self.guard.promote_draft(diff_gen_draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx_gen.exception))

        # 3. Same sourceGenerationId but different pointerUri -> REJECTED!
        diff_uri_ptr = dict(
            ptr_a,
            refId="ptr-diff-uri",
            pointerUri="rsi-source://primary-dev/gen-1/session-b.jsonl",
        )
        diff_uri_draft = _valid_evidence_draft()
        diff_uri_draft["dossier"]["rawPointers"] = [ptr_a]
        diff_uri_draft["artifacts"]["rawPointers"] = [ptr_a, diff_uri_ptr]
        with self.assertRaises(PrivacyViolationError) as ctx_uri:
            self.guard.promote_draft(diff_uri_draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx_uri.exception))

        # 4. Multiple artifact pointers matching an exact authorized slice tuple -> ALLOWED!
        ptr_a_slice2 = dict(ptr_a, refId="ptr-session-a-2", byteStart=0, byteEnd=len(session_a_bytes))
        resolver.register(
            "ptr-session-a-2",
            session_a_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        same_session_draft = _valid_evidence_draft()
        same_session_draft["dossier"]["rawPointers"] = [ptr_a]
        same_session_draft["artifacts"]["rawPointers"] = [ptr_a, ptr_a_slice2]
        bundle = self.guard.promote_draft(same_session_draft, evidence_resolver=resolver)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.evidence_complete)
        self.assertTrue(bundle.scorable)

    def test_empty_dossier_raw_pointers_rejects_resolved_artifact_pointer(self) -> None:
        """Fail-closed RG-01: dossier.rawPointers=[] authorizes no lineage, so any artifact pointer is rejected."""
        ptr = _valid_pointer()
        resolver = _valid_resolver()

        draft = _valid_evidence_draft()
        draft["dossier"]["rawPointers"] = []
        draft["artifacts"]["rawPointers"] = [ptr]

        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx.exception))
        self.assertIn("cross_session_pointer:ptr-001", ctx.exception.violations)

        # Also rejected fail-closed when evidence_resolver=None
        with self.assertRaises(PrivacyViolationError) as ctx_no_resolver:
            self.guard.promote_draft(draft, evidence_resolver=None)
        self.assertIn(
            "RG-01 cross-session artifact pointer rejected in single-session bundle",
            str(ctx_no_resolver.exception),
        )

    def test_incomplete_dossier_still_enforces_pointer_authorization(self) -> None:
        """Fail-closed RG-01: incomplete dossier (e.g. missing userIntent) still rejects unauthorized artifact pointers."""
        valid_ptr = _valid_pointer()
        resolver = _valid_resolver()

        incomplete_dossier = {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": "d-inc",
            "sessionKey": {
                "deviceId": "primary-dev",
                "agentHost": "pi",
                "externalSessionId": "session-inc-001",
            },
            "privacyTier": "public",
            "scopeId": "global_public",
            "userIntent": None,
            "toolSummary": {"totalCalls": 1, "errorCalls": 0, "distinctTools": ["read"]},
            "skillExposures": [],
            "rawPointers": [],
        }

        draft = _valid_evidence_draft()
        draft["dossier"] = dict(incomplete_dossier)
        draft["artifacts"]["rawPointers"] = [valid_ptr]

        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx.exception))
        self.assertIn("cross_session_pointer:ptr-001", ctx.exception.violations)

        # Also rejected fail-closed when evidence_resolver=None
        with self.assertRaises(PrivacyViolationError) as ctx_no_resolver:
            self.guard.promote_draft(draft, evidence_resolver=None)
        self.assertIn(
            "RG-01 cross-session artifact pointer rejected in single-session bundle",
            str(ctx_no_resolver.exception),
        )

        # Missing or non-list rawPointers on incomplete dossier -> authorized_lineage is empty -> rejected
        for bad_raw_ptrs in (None, "not-a-list"):
            draft_missing_ptrs = _valid_evidence_draft()
            draft_missing_ptrs["dossier"] = dict(incomplete_dossier, rawPointers=bad_raw_ptrs)
            draft_missing_ptrs["artifacts"]["rawPointers"] = [valid_ptr]
            with self.assertRaises(PrivacyViolationError):
                self.guard.promote_draft(draft_missing_ptrs, evidence_resolver=resolver)

        # Authorized pointer on an incomplete dossier is still permitted as a non-scorable incomplete bundle
        draft_authorized = _valid_evidence_draft()
        draft_authorized["dossier"] = dict(incomplete_dossier, rawPointers=[valid_ptr])
        draft_authorized["artifacts"]["rawPointers"] = [valid_ptr]
        bundle = self.guard.promote_draft(draft_authorized, evidence_resolver=resolver)
        self.assertFalse(bundle.scorable)
        self.assertFalse(bundle.evidence_complete)
        self.assertIn("dossier.userIntent", bundle.missing_artifacts)

    def test_shared_generation_cross_session_slice_rejected_fail_closed(self) -> None:
        """Fail-closed RG-01: shared (pointer_uri, source_generation_id) cannot authorize a different session's slice."""
        shared_uri = "rsi-source://primary-dev/gen-shared/combined-trace.jsonl"
        shared_gen = "gen-shared"

        slice_a_bytes = (b'{"session":"A","event":"tool_call","tool":"read","status":"ok"}\n').ljust(100, b" ")
        slice_b_bytes = (b'{"session":"B","event":"tool_call","tool":"edit","status":"ok"}\n').ljust(100, b" ")
        sha_a = hashlib.sha256(slice_a_bytes).hexdigest()
        sha_b = hashlib.sha256(slice_b_bytes).hexdigest()

        ptr_a = {
            "kind": "raw_pointer",
            "refId": "ptr-session-a",
            "sourceGenerationId": shared_gen,
            "contentSha256": sha_a,
            "pointerUri": shared_uri,
            "byteStart": 0,
            "byteEnd": 100,
        }
        ptr_b = {
            "kind": "raw_pointer",
            "refId": "ptr-session-b",
            "sourceGenerationId": shared_gen,
            "contentSha256": sha_b,
            "pointerUri": shared_uri,
            "byteStart": 100,
            "byteEnd": 200,
        }

        resolver = InMemoryEvidenceResolver()
        resolver.register(
            "ptr-session-a",
            slice_a_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        resolver.register(
            "ptr-session-b",
            slice_b_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )

        # Dossier authorizes only session A's slice [0, 100); artifact references session B's slice [100, 200) -> REJECTED!
        draft = _valid_evidence_draft()
        draft["dossier"]["rawPointers"] = [ptr_a]
        draft["artifacts"]["rawPointers"] = [ptr_b]

        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=resolver)
        self.assertIn("RG-01 cross-session artifact pointer rejected in single-session bundle", str(ctx.exception))
        self.assertIn("cross_session_pointer:ptr-session-b", ctx.exception.violations)

        # Also rejected fail-closed when evidence_resolver=None
        with self.assertRaises(PrivacyViolationError):
            self.guard.promote_draft(draft, evidence_resolver=None)

        # Differing line range on same (pointer_uri, source_generation_id, byte range, sha) -> REJECTED!
        ptr_a_with_lines = dict(ptr_a, refId="ptr-session-a-lines", lineStart=1, lineEnd=2)
        resolver.register(
            "ptr-session-a-lines",
            slice_a_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        line_mismatch_draft = _valid_evidence_draft()
        line_mismatch_draft["dossier"]["rawPointers"] = [ptr_a]
        line_mismatch_draft["artifacts"]["rawPointers"] = [ptr_a_with_lines]
        with self.assertRaises(PrivacyViolationError) as ctx_lines:
            self.guard.promote_draft(line_mismatch_draft, evidence_resolver=resolver)
        self.assertIn("cross_session_pointer:ptr-session-a-lines", ctx_lines.exception.violations)

        # Explicitly listing both exact slices in dossier.rawPointers authorizes them
        both_authorized_draft = _valid_evidence_draft()
        both_authorized_draft["dossier"]["rawPointers"] = [ptr_a, ptr_b]
        both_authorized_draft["artifacts"]["rawPointers"] = [ptr_a, ptr_b]
        bundle = self.guard.promote_draft(both_authorized_draft, evidence_resolver=resolver)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.evidence_complete)
        self.assertTrue(bundle.scorable)

    def test_resolved_raw_slice_bytes_audited_through_rg01_before_certification(self) -> None:
        """Fail-closed RG-01: resolved raw slice bytes with PII or undecodable binary must raise PrivacyViolationError."""

        def _draft_and_resolver_for_bytes(raw_bytes: bytes) -> tuple[dict, InMemoryEvidenceResolver]:
            sha = hashlib.sha256(raw_bytes).hexdigest()
            ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-slice-audit",
                "sourceGenerationId": "gen-001",
                "contentSha256": sha,
                "pointerUri": "rsi-source://primary-dev/gen-001/trace.jsonl",
                "byteStart": 0,
                "byteEnd": len(raw_bytes),
            }
            draft = _valid_evidence_draft()
            draft["dossier"]["rawPointers"] = [ptr]
            draft["artifacts"]["rawPointers"] = [ptr]
            resolver = InMemoryEvidenceResolver()
            resolver.register(
                "ptr-slice-audit",
                raw_bytes,
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
            )
            return draft, resolver

        # 1. Clean public draft whose resolved raw slice bytes contain a non-allowlisted corporate email
        corp_email = "alice@" + "corp.invalid"
        email_bytes = f'{{"event":"note","contact":"{corp_email}"}}\n'.encode("utf-8")
        draft_email, resolver_email = _draft_and_resolver_for_bytes(email_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_email:
            self.guard.promote_draft(draft_email, evidence_resolver=resolver_email)
        self.assertIn("RG-01 PII detected in resolved raw evidence slice", str(ctx_email.exception))
        self.assertIn("raw:email_domain:corp.invalid", ctx_email.exception.violations)

        # Also catch NUL-padded UTF-8 and UTF-16-LE/BE encoded corporate email in resolved bytes
        nul_padded_email_bytes = ("\x00".join(corp_email)).encode("utf-8")
        draft_nul, resolver_nul = _draft_and_resolver_for_bytes(nul_padded_email_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_nul:
            self.guard.promote_draft(draft_nul, evidence_resolver=resolver_nul)
        self.assertIn("raw:email_domain:corp.invalid", ctx_nul.exception.violations)

        utf16_le_email_bytes = b"\xff\xfe" + corp_email.encode("utf-16-le")
        draft_u16le, resolver_u16le = _draft_and_resolver_for_bytes(utf16_le_email_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_u16le:
            self.guard.promote_draft(draft_u16le, evidence_resolver=resolver_u16le)
        self.assertIn("raw:email_domain:corp.invalid", ctx_u16le.exception.violations)

        utf16_be_email_bytes = b"\xfe\xff" + corp_email.encode("utf-16-be")
        draft_u16be, resolver_u16be = _draft_and_resolver_for_bytes(utf16_be_email_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_u16be:
            self.guard.promote_draft(draft_u16be, evidence_resolver=resolver_u16be)
        self.assertIn("raw:email_domain:corp.invalid", ctx_u16be.exception.violations)

        # 2a. Clean public draft whose resolved raw slice bytes contain a Mac home path
        mac_home = "/Us" + "ers/someone/project/trace.log"
        mac_bytes = f'{{"event":"read","path":"{mac_home}"}}\n'.encode("utf-8")
        draft_mac, resolver_mac = _draft_and_resolver_for_bytes(mac_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_mac:
            self.guard.promote_draft(draft_mac, evidence_resolver=resolver_mac)
        self.assertIn("RG-01 PII detected in resolved raw evidence slice", str(ctx_mac.exception))
        self.assertIn("raw:home_path_mac", ctx_mac.exception.violations)

        # 2a-bis. NUL byte splitting a 2-byte UTF-8 char before a Mac home path, padded to even length
        # so raw UTF-8 fails while UTF-16 succeeds as unrelated CJK text -> still caught via NUL-stripped UTF-8
        split_utf8_bytes = b"\xc3\x00\xa9 " + mac_home.encode("utf-8")
        if len(split_utf8_bytes) % 2 != 0:
            split_utf8_bytes += b" "
        self.assertEqual(len(split_utf8_bytes) % 2, 0)
        with self.assertRaises(UnicodeDecodeError):
            split_utf8_bytes.decode("utf-8")
        draft_split, resolver_split = _draft_and_resolver_for_bytes(split_utf8_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_split:
            self.guard.promote_draft(draft_split, evidence_resolver=resolver_split)
        self.assertIn("RG-01 PII detected in resolved raw evidence slice", str(ctx_split.exception))
        self.assertIn("raw:home_path_mac", ctx_split.exception.violations)

        # 2b. Clean public draft whose resolved raw slice bytes are undecodable binary (invalid UTF-8/UTF-16)
        undecodable_bytes = b"\xff\xfe\x80\x81\x82"
        draft_bin, resolver_bin = _draft_and_resolver_for_bytes(undecodable_bytes)
        with self.assertRaises(PrivacyViolationError) as ctx_bin:
            self.guard.promote_draft(draft_bin, evidence_resolver=resolver_bin)
        self.assertIn("RG-01 resolved evidence slice bytes cannot be safely audited", str(ctx_bin.exception))
        self.assertIn("unauditable_resolved_slice:ptr-slice-audit", ctx_bin.exception.violations)

        # 3. Clean Zero-PII UTF-8 resolved raw slice bytes promote cleanly
        clean_bytes = b'{"event":"tool_call","tool":"read","contact":"alice@example.com","status":"ok"}\n'
        draft_clean, resolver_clean = _draft_and_resolver_for_bytes(clean_bytes)
        bundle = self.guard.promote_draft(draft_clean, evidence_resolver=resolver_clean)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.evidence_complete)
        self.assertTrue(bundle.scorable)

    def test_canonical_sqlite_json_typed_blobs_audited_through_rg01(self) -> None:
        """Fail-closed RG-01: typed SQLite BLOBs inside canonical SQLite-row JSON artifacts must be decoded and audited."""

        def _draft_and_resolver_for_sqlite_json(row_obj: object) -> tuple[dict, InMemoryEvidenceResolver]:
            raw_bytes = json.dumps(
                row_obj,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            sha = hashlib.sha256(raw_bytes).hexdigest()
            ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-sqlite-blob",
                "sourceGenerationId": "gen-sqlite-001",
                "contentSha256": sha,
                "pointerUri": "rsi-source://primary-dev/gen-sqlite-001/row.json",
                "byteStart": 0,
                "byteEnd": len(raw_bytes),
            }
            draft = _valid_evidence_draft()
            draft["dossier"]["rawPointers"] = [ptr]
            draft["artifacts"]["rawPointers"] = [ptr]
            resolver = InMemoryEvidenceResolver()
            resolver.register(
                "ptr-sqlite-blob",
                raw_bytes,
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
            )
            return draft, resolver

        # 1. Canonical SQLite-row JSON containing PII inside a typed BLOB -> PrivacyViolationError
        pii_blob_text = "contact alice@" + "contoso.com"
        pii_row = {
            "t": "dict",
            "v": {
                "id": {"t": "int", "v": 1},
                "payload": {"t": "blob", "hex": pii_blob_text.encode("utf-8").hex()},
            },
        }
        draft_pii, resolver_pii = _draft_and_resolver_for_sqlite_json(pii_row)
        with self.assertRaises(PrivacyViolationError) as ctx_pii:
            self.guard.promote_draft(draft_pii, evidence_resolver=resolver_pii)
        self.assertIn("RG-01 PII detected inside SQLite BLOB", str(ctx_pii.exception))
        self.assertIn("raw:email_domain:contoso.com", ctx_pii.exception.violations)

        # 2. Canonical SQLite-row JSON containing an undecodable binary BLOB -> PrivacyViolationError
        undecodable_row = {
            "t": "dict",
            "v": {
                "id": {"t": "int", "v": 2},
                "payload": {"t": "blob", "hex": "fffe808182"},
            },
        }
        draft_bin, resolver_bin = _draft_and_resolver_for_sqlite_json(undecodable_row)
        with self.assertRaises(PrivacyViolationError) as ctx_bin:
            self.guard.promote_draft(draft_bin, evidence_resolver=resolver_bin)
        self.assertIn("RG-01 unauditable SQLite BLOB", str(ctx_bin.exception))
        self.assertIn("unauditable_sqlite_blob:ptr-sqlite-blob", ctx_bin.exception.violations)

        # 2b. Malformed hex / non-string hex / excessive nesting depth -> fail-closed PrivacyViolationError
        for bad_blob in ({"t": "blob", "hex": "not-valid-hex"}, {"t": "blob", "hex": 12345}):
            draft_bad, resolver_bad = _draft_and_resolver_for_sqlite_json(
                {"t": "dict", "v": {"payload": bad_blob}}
            )
            with self.assertRaises(PrivacyViolationError) as ctx_bad:
                self.guard.promote_draft(draft_bad, evidence_resolver=resolver_bad)
            self.assertIn("malformed_sqlite_blob:ptr-sqlite-blob", ctx_bad.exception.violations)

        deep_node: object = {"t": "blob", "hex": b"clean status ok".hex()}
        for _ in range(18):
            deep_node = {"v": deep_node}
        draft_deep, resolver_deep = _draft_and_resolver_for_sqlite_json(deep_node)
        with self.assertRaises(PrivacyViolationError) as ctx_deep:
            self.guard.promote_draft(draft_deep, evidence_resolver=resolver_deep)
        self.assertIn("sqlite_blob_depth_exceeded:ptr-sqlite-blob", ctx_deep.exception.violations)

        # 3. Canonical SQLite-row JSON containing a clean Zero-PII UTF-8 BLOB -> promotes cleanly
        clean_row = {
            "t": "dict",
            "v": {
                "id": {"t": "int", "v": 3},
                "payload": {"t": "blob", "hex": b"clean status ok".hex()},
            },
        }
        draft_clean, resolver_clean = _draft_and_resolver_for_sqlite_json(clean_row)
        bundle = self.guard.promote_draft(draft_clean, evidence_resolver=resolver_clean)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.evidence_complete)
        self.assertTrue(bundle.scorable)

    def test_json_escaped_and_url_encoded_nul_audited_through_rg01(self) -> None:
        """Fail-closed RG-01: NUL escapes decoded via JSON (\\u0000) or URL (%00) must be audited in both original and NUL-stripped forms."""
        # Canonical SQLite-row JSON TEXT value with \u0000 between dot and TLD of a corporate email
        # Serialized JSON contains literal ASCII "\\u0000" and ZERO literal 0x00 bytes in raw_bytes.
        nul_split_email = "contact alice@" + "contoso." + "\u0000" + "com"
        sqlite_row = {
            "t": "dict",
            "v": {
                "id": {"t": "int", "v": 42},
                "note": {"t": "str", "v": nul_split_email},
            },
        }
        canonical_json = json.dumps(
            sqlite_row,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        raw_bytes = canonical_json.encode("utf-8")
        self.assertNotIn(b"\x00", raw_bytes)
        self.assertIn(r"\u0000", canonical_json)

        # 1. PrivacyGuard.audit_text() must reject the JSON-escaped \u0000 email
        audit_res = self.guard.audit_text(canonical_json)
        self.assertFalse(audit_res.ok)
        self.assertIn("json_string:email_domain:contoso.com", audit_res.violations)

        # 2. PrivacyGuard.promote_draft() (via resolved slice bytes) must raise PrivacyViolationError
        sha = hashlib.sha256(raw_bytes).hexdigest()
        ptr = {
            "kind": "raw_pointer",
            "refId": "ptr-sqlite-nul-text",
            "sourceGenerationId": "gen-sqlite-002",
            "contentSha256": sha,
            "pointerUri": "rsi-source://primary-dev/gen-sqlite-002/row.json",
            "byteStart": 0,
            "byteEnd": len(raw_bytes),
        }
        draft = _valid_evidence_draft()
        draft["dossier"]["rawPointers"] = [ptr]
        draft["artifacts"]["rawPointers"] = [ptr]
        resolver = InMemoryEvidenceResolver()
        resolver.register(
            "ptr-sqlite-nul-text",
            raw_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=resolver)
        self.assertIn("json_string:email_domain:contoso.com", ctx.exception.violations)

        # 3. URL-encoded %00 splitting a corporate email must also be caught in the decoded channel
        url_nul_payload = "contact alice@" + "contoso." + "%00" + "com"
        self.assertNotIn("\x00", url_nul_payload)
        url_audit = self.guard.audit_text(url_nul_payload)
        self.assertFalse(url_audit.ok)
        self.assertIn("decoded:email_domain:contoso.com", url_audit.violations)

    def test_json_string_audited_before_url_decoding_with_and_without_nuls(self) -> None:
        """Fail-closed RG-01: JSON-decoded strings must be audited BEFORE URL-decoding (with/without NULs)."""
        # If URL-decoded first, %41 becomes 'A', breaking the trailing word boundary of the private IPv4.
        # Auditing the NUL-stripped JSON-decoded string BEFORE URL-decoding keeps %41 as a delimiter so the IP matches.
        payload_text = '{"note":"' + r"\u0031" + "92." + "168.1." + r"\u0000" + '2%41"}'
        raw_bytes = payload_text.encode("utf-8")
        self.assertNotIn(b"\x00", raw_bytes)
        self.assertEqual(json.loads(payload_text)["note"], "192." + "168.1.\x002%41")

        # 1. PrivacyGuard.audit_text() must reject it
        audit_res = self.guard.audit_text(payload_text)
        self.assertFalse(audit_res.ok)
        self.assertIn("json_string:ipv4_192", audit_res.violations)

        # 2. PrivacyGuard.promote_draft() with matching SHA-256 on resolved slice bytes must raise PrivacyViolationError
        sha = hashlib.sha256(raw_bytes).hexdigest()
        ptr = {
            "kind": "raw_pointer",
            "refId": "ptr-json-pre-unquote-nul",
            "sourceGenerationId": "gen-json-001",
            "contentSha256": sha,
            "pointerUri": "rsi-source://primary-dev/gen-json-001/note.json",
            "byteStart": 0,
            "byteEnd": len(raw_bytes),
        }
        draft = _valid_evidence_draft()
        draft["dossier"]["rawPointers"] = [ptr]
        draft["artifacts"]["rawPointers"] = [ptr]
        resolver = InMemoryEvidenceResolver()
        resolver.register(
            "ptr-json-pre-unquote-nul",
            raw_bytes,
            device_id="primary-dev",
            privacy_tier="public",
            scope_id="global_public",
        )
        with self.assertRaises(PrivacyViolationError) as ctx:
            self.guard.promote_draft(draft, evidence_resolver=resolver)
        self.assertIn("json_string:ipv4_192", ctx.exception.violations)


if __name__ == "__main__":
    unittest.main()
