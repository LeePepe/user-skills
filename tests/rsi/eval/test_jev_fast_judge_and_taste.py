from __future__ import annotations

import unittest

from rsi_control.privacy_guard import PrivacyViolationError
from rsi_eval.jev_fast_judge import (
    DeterministicJevClient,
    JevFastJudgeAdapter,
    StdlibHttpJevClient,
)
from rsi_eval.models import EvidenceArtifacts, EvidenceBundle
from rsi_eval.taste_classifier import JevTasteClassifier


def _incomplete_bundle() -> EvidenceBundle:
    return EvidenceBundle(
        bundle_id="bundle-incomplete",
        eval_kind="candidate_admission",
        device_id="dev-001",
        privacy_tier="public",
        scope_id="global_public",
        source_observation_ids=("obs-001",),
        dossier=None,
        user_intent="Validate an incomplete candidate",
        tool_events=(),
        skill_versions=(),
        artifacts=EvidenceArtifacts(),
        zero_pii_verified=False,
        evidence_complete=False,
        scorable=False,
        missing_artifacts=("dossier",),
        assembled_at_utc_ms=1,
    )


def _scorable_bundle() -> EvidenceBundle:
    bundle = _incomplete_bundle()
    object.__setattr__(bundle, "zero_pii_verified", True)
    object.__setattr__(bundle, "evidence_complete", True)
    object.__setattr__(bundle, "scorable", True)
    object.__setattr__(bundle, "missing_artifacts", ())
    return bundle


class JevFastJudgeTests(unittest.TestCase):
    def test_high_low_and_grey_bands(self) -> None:
        cases = (
            ({"label": "pass", "confidence": 0.90, "margin": 0.50}, "high_confidence", False),
            ({"label": "fail", "confidence": 0.10, "margin": 0.50}, "low_confidence", False),
            ({"label": "pass", "confidence": 0.80, "margin": 0.10}, "grey_zone", True),
        )
        for response, band, escalation in cases:
            with self.subTest(band=band):
                adapter = JevFastJudgeAdapter(DeterministicJevClient(response))
                decision = adapter.judge("q-001", "noul", "Classify this case.")
                self.assertEqual(decision.band, band)
                self.assertEqual(decision.escalate_to_l2, escalation)
                self.assertEqual(len(decision.fingerprint_sha256), 64)

    def test_low_confidence_choice_and_score_escalate(self) -> None:
        adapter = JevFastJudgeAdapter(
            DeterministicJevClient({"label": "pass", "confidence": 0.10, "margin": 0.50})
        )
        for question_type in ("choice", "score"):
            with self.subTest(question_type=question_type):
                decision = adapter.judge("q-low-confidence", question_type, "Classify this case.")
                self.assertEqual(decision.band, "low_confidence")
                self.assertTrue(decision.escalate_to_l2)

    def test_low_confidence_passing_label_escalates_after_score_resolution(self) -> None:
        cases = (
            ("pass", {"passingScore": 0.70}),
            ("qualified", {"passingScore": 0.80, "labels": [{"value": "qualified", "score": 0.80}]}),
            ("fail", {"passingScore": 0.0}),
        )
        for label, scorer_spec in cases:
            with self.subTest(label=label):
                adapter = JevFastJudgeAdapter(
                    DeterministicJevClient({"label": label, "confidence": 0.10, "margin": 0.50})
                )
                result = adapter.judge_bundle(
                    _scorable_bundle(),
                    {"scorerSlug": "low-confidence-check", "questionType": "noul", **scorer_spec},
                )
                self.assertEqual(result.scorer_slug, "low-confidence-check")
                self.assertEqual(result.verdict, "error")
                self.assertEqual(result.label, "grey_zone")
                self.assertEqual(result.passing_score, scorer_spec["passingScore"])
                self.assertIsNone(result.score)
                self.assertIsNone(result.passed)
                self.assertIsNotNone(result.evaluated_at_utc_ms)
                self.assertIn("l2_escalation=True", result.rationale or "")
                self.assertIn("low_confidence_passing_label", result.rationale or "")
                self.assertIn("fingerprint=", result.rationale or "")

    def test_high_confidence_fail_uses_rubric_score_not_confidence(self) -> None:
        adapter = JevFastJudgeAdapter(
            DeterministicJevClient({"label": "fail", "confidence": 0.95, "margin": 0.80})
        )
        result = adapter.judge_bundle(_scorable_bundle(), {"passingScore": 0.70})
        self.assertEqual(result.verdict, "scored")
        self.assertEqual(result.score, 0.0)
        self.assertFalse(result.passed)

    def test_grey_zone_returns_error_without_constructing_invalid_score(self) -> None:
        adapter = JevFastJudgeAdapter(
            DeterministicJevClient({"label": "pass", "confidence": 0.80, "margin": 0.10})
        )
        result = adapter.judge_bundle(_scorable_bundle(), {"passingScore": 0.70})
        self.assertEqual(result.verdict, "error")
        self.assertEqual(result.label, "grey_zone")
        self.assertIsNone(result.score)
        self.assertIsNone(result.passed)
        self.assertIn("l2_escalation=True", result.rationale or "")

    def test_fallback_with_zero_passing_score_escalates_without_crashing(self) -> None:
        adapter = JevFastJudgeAdapter(DeterministicJevClient({"label": "pass"}))
        result = adapter.judge_bundle(_scorable_bundle(), {"passingScore": 0.0})
        self.assertEqual(result.verdict, "error")
        self.assertEqual(result.label, "grey_zone")
        self.assertEqual(result.passing_score, 0.0)
        self.assertIsNone(result.score)
        self.assertIsNone(result.passed)

    def test_stdlib_http_client_rejects_loopback_hostname_prefix_and_userinfo_spoof(self) -> None:
        for base_url in (
            "http://127.0.0.1.attacker.tld",
            "http://127.0.0.1@" + "attacker.tld",
        ):
            with self.subTest(base_url=base_url), self.assertRaises(ValueError):
                StdlibHttpJevClient(base_url)

    def test_connection_shape_error_and_incomplete_bundle_fail_closed(self) -> None:
        adapter = JevFastJudgeAdapter(DeterministicJevClient({"label": "pass"}))
        fallback = adapter.judge("q-invalid", "score", "score")
        self.assertEqual(fallback.band, "grey_zone")
        self.assertTrue(fallback.escalate_to_l2)
        result = adapter.judge_bundle(_incomplete_bundle(), {})
        self.assertEqual(result.verdict, "incomplete_evidence")
        self.assertIsNone(result.score)


class TasteClassifierTests(unittest.TestCase):
    def _classifier(self, bucket: str) -> JevTasteClassifier:
        client = DeterministicJevClient({"label": bucket, "confidence": 0.95, "margin": 0.5})
        return JevTasteClassifier(client=client)

    def test_three_bucket_routing_and_persistence_rule(self) -> None:
        for bucket, tier, persistable in (
            ("universal_taste", "public", True),
            ("product_taste", "single_repo", True),
            ("one_off_context", "work", False),
        ):
            with self.subTest(bucket=bucket):
                result = self._classifier(bucket).classify("Prefer explicit interfaces.", "architecture_code")
                self.assertEqual(result.bucket, bucket)
                self.assertEqual(result.target_privacy_tier, tier)
                self.assertEqual(result.persistable_as_rubric, persistable)

    def test_low_confidence_universal_taste_is_not_persistable_or_public(self) -> None:
        classifier = JevTasteClassifier(
            client=DeterministicJevClient(
                {"label": "universal_taste", "confidence": 0.10, "margin": 0.50}
            )
        )
        result = classifier.classify("Prefer explicit interfaces.", "architecture_code")
        self.assertEqual(result.band, "low_confidence")
        self.assertEqual(result.bucket, "one_off_context")
        self.assertFalse(result.persistable_as_rubric)
        self.assertEqual(result.target_privacy_tier, "work")

    def test_rubric_document_rejects_pii_before_return(self) -> None:
        classifier = self._classifier("universal_taste")
        result = classifier.classify("Prefer explicit interfaces.", "architecture_code")
        pii_path = "/Us" + "ers/synthetic-user/private.txt"
        with self.assertRaises(PrivacyViolationError):
            classifier.build_rubric_document(
                result,
                rubric_id="explicit-interfaces-pii",
                display_name="Explicit Interfaces PII",
                principles=[f"Do not include {pii_path}."],
            )

    def test_rubric_documents_validate_and_scope_is_physically_locked(self) -> None:
        classifier = self._classifier("universal_taste")
        result = classifier.classify("Prefer explicit interfaces.", "architecture_code")
        document = classifier.build_rubric_document(
            result,
            rubric_id="explicit-interfaces",
            display_name="Explicit Interfaces",
            principles=["Prefer explicit narrow interfaces."],
            privacy_tier="work",
            scope_id="work-repo",
        )
        self.assertEqual(document["privacyTier"], "public")
        self.assertEqual(document["scopeId"], "global_public")
        self.assertEqual(document["constraintTier"], "soft_advisory")

        product = self._classifier("product_taste").classify("Use the product card rhythm.", "ui_design")
        with self.assertRaises(ValueError):
            classifier.build_rubric_document(
                product,
                rubric_id="product-card-rhythm",
                display_name="Product Card Rhythm",
                principles=["Use the product card rhythm."],
                privacy_tier="public",
                scope_id="global_public",
            )
        one_off = self._classifier("one_off_context").classify("Fix this issue exactly once.", "prose_spec")
        with self.assertRaises(PermissionError):
            classifier.build_rubric_document(
                one_off,
                rubric_id="one-off",
                display_name="One Off",
                principles=["Fix only this case."],
            )


if __name__ == "__main__":
    unittest.main()
