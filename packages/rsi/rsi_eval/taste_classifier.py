"""Three-bucket Jev taste classification and schema-validated rubric builder."""

from __future__ import annotations

import re
from typing import Any, Literal, Mapping, Sequence

from rsi_control.privacy_guard import PrivacyGuard, PrivacyViolationError
from rsi_control.spec_validator import SpecValidator

from .jev_fast_judge import DeterministicJevClient, JevClientPort, JevFastJudgeAdapter
from .models import TasteClassificationResult

TasteDomain = Literal["architecture_code", "ui_design", "prose_spec"]
TasteBucket = Literal["universal_taste", "product_taste", "one_off_context"]
_BUCKETS = ("universal_taste", "product_taste", "one_off_context")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class JevTasteClassifier:
    """Classify reusable principles while physically isolating ephemeral context."""

    def __init__(
        self,
        client: JevClientPort | None = None,
        *,
        judge: JevFastJudgeAdapter | None = None,
        tuning: Mapping[str, Any] | None = None,
        validator: SpecValidator | None = None,
    ) -> None:
        if judge is not None and client is not None:
            raise ValueError("pass either client or judge, not both")
        if judge is None:
            # A deterministic empty response is fail-closed (one_off_context) for
            # offline calls; inject a semantic client for real classification.
            judge = JevFastJudgeAdapter(
                client=client or DeterministicJevClient({}),
                tuning=tuning,
            )
        self.judge = judge
        self.validator = validator or SpecValidator()

    @staticmethod
    def _normalize_bucket(label: str, *, escalate: bool) -> TasteBucket:
        normalized = label.strip().lower().replace("-", "_").replace(" ", "_")
        if escalate or normalized not in _BUCKETS:
            return "one_off_context"
        return normalized  # type: ignore[return-value]

    def classify(
        self,
        candidate_rule: str,
        domain: TasteDomain,
        *,
        question_id: str = "taste-classification",
        context: Mapping[str, Any] | None = None,
    ) -> TasteClassificationResult:
        if domain not in ("architecture_code", "ui_design", "prose_spec"):
            raise ValueError("domain must be architecture_code, ui_design, or prose_spec")
        if type(candidate_rule) is not str or not candidate_rule.strip():
            raise ValueError("candidate_rule must be a non-empty string")
        decision = self.judge.judge(
            question_id,
            "choice",
            candidate_rule,
            criteria=(
                "Classify this rule as universal_taste, product_taste, or one_off_context. "
                "Choose one_off_context whenever reuse outside the supplied context is uncertain."
            ),
            choices=list(_BUCKETS),
            context={"domain": domain, **dict(context or {})},
        )
        bucket = self._normalize_bucket(
            decision.label,
            escalate=(decision.escalate_to_l2 or decision.band != "high_confidence"),
        )
        privacy = "public" if bucket == "universal_taste" else (
            "single_repo" if bucket == "product_taste" else "work"
        )
        if bucket == "one_off_context":
            reason = "ephemeral context or insufficient Jev confidence; rubric persistence forbidden"
        elif bucket == "universal_taste":
            reason = "domain-independent craft principle eligible for global public advisory use"
        else:
            reason = "reusable product-specific preference; restricted from public/global scope"
        return TasteClassificationResult(
            bucket=bucket,
            domain=domain,
            confidence=decision.confidence,
            margin=decision.margin,
            band=decision.band,
            persistable_as_rubric=(bucket != "one_off_context"),
            target_privacy_tier=privacy,
            reason=reason,
        )

    def build_rubric_document(
        self,
        classification: TasteClassificationResult,
        *,
        rubric_id: str,
        display_name: str,
        principles: Sequence[str],
        anti_patterns: Sequence[str] = (),
        description: str | None = None,
        privacy_tier: str | None = None,
        scope_id: str | None = None,
        jev_questions: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        if type(classification) is not TasteClassificationResult:
            raise TypeError("classification must be TasteClassificationResult")
        if classification.bucket == "one_off_context":
            raise PermissionError("one_off_context can never be persisted as a taste rubric")
        if type(rubric_id) is not str or not _SLUG_RE.fullmatch(rubric_id):
            raise ValueError("rubric_id must be lowercase kebab-case")
        if type(display_name) is not str or not display_name.strip():
            raise ValueError("display_name must be non-empty")
        frozen_principles = list(principles)
        if not frozen_principles or not all(type(item) is str and item.strip() for item in frozen_principles):
            raise ValueError("principles must contain at least one non-empty string")

        if classification.bucket == "universal_taste":
            effective_tier = "public"
            effective_scope = "global_public"
        else:
            effective_tier = privacy_tier or classification.target_privacy_tier
            effective_scope = scope_id or "repo_local"
            if effective_tier == "public" or effective_scope == "global_public":
                raise ValueError("product_taste cannot route to public/global_public")
            if effective_tier not in ("single_repo", "work"):
                raise ValueError("product_taste privacy_tier must be single_repo or work")

        questions = [dict(item) for item in jev_questions]
        if not questions:
            questions = [
                {
                    "questionId": f"{rubric_id}-taste",
                    "type": "choice",
                    "prompt": "Does this change satisfy the rubric principles?",
                    "criteria": "; ".join(frozen_principles),
                    "choices": ["pass", "fail", "needs_review"],
                }
            ]
        document: dict[str, Any] = {
            "schemaVersion": "rsi-spec/v1",
            "rubricId": rubric_id,
            "displayName": display_name,
            "tasteScope": classification.bucket,
            "privacyTier": effective_tier,
            "scopeId": effective_scope,
            "domain": classification.domain,
            "constraintTier": "soft_advisory",
            "principles": frozen_principles,
            "jevQuestions": questions,
        }
        anti = [str(item) for item in anti_patterns]
        if anti:
            document["antiPatterns"] = anti
        if description:
            document["description"] = description
        audit = PrivacyGuard().audit_payload(document)
        if not audit.ok:
            raise PrivacyViolationError(
                f"RG-01 Zero-PII audit rejected taste rubric: {', '.join(audit.violations)}",
                violations=audit.violations,
            )
        result = self.validator.validate_document(document, "rsi-taste-rubric.schema.json")
        if not result.ok:
            details = "; ".join(issue.message for issue in result.issues)
            raise ValueError(f"taste rubric schema validation failed: {details}")
        return document


__all__ = ["JevTasteClassifier"]
