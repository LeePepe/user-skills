"""Three-tier scorer adjudication ports and local orchestration."""

from __future__ import annotations

from dataclasses import dataclass
import ast
import json
import math
import re
import time
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence

from rsi_control.evidence_models import EvidenceBundle, ScorerReport, ScorerResult
from rsi_control.privacy_guard import PrivacyGuard
from rsi_control.privacy_policy import (
    EXTERNAL_PUBLIC_LLM_PROFILE,
    ModelProviderProfile,
    PrivacyPolicyMatrix,
)


JudgeTier = Literal["L1", "L1.5", "L2", "replay"]


class ScorerJudgePort(Protocol):
    """Pluggable scorer judge contract; no judge owns evidence promotion."""

    tier: JudgeTier

    def supports(self, scorer_spec: Mapping[str, Any]) -> bool: ...

    def evaluate(
        self,
        bundle: EvidenceBundle,
        scorer_spec: Mapping[str, Any],
    ) -> ScorerResult: ...


def _scorer_slug(spec: Mapping[str, Any]) -> str:
    raw = spec.get("slug", spec.get("name", "unnamed-scorer"))
    slug = str(raw).strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return slug or "unnamed-scorer"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _label_for(spec: Mapping[str, Any], passed: bool) -> tuple[str, float]:
    passing = float(spec.get("passingScore", 0.5))
    labels = spec.get("labels") or ()
    eligible: list[tuple[str, float]] = []
    for item in labels:
        if not isinstance(item, Mapping):
            continue
        try:
            score = float(item["score"])
        except (KeyError, TypeError, ValueError):
            continue
        if (score >= passing) is passed:
            eligible.append((str(item["value"]), score))
    if eligible:
        eligible.sort(key=lambda pair: pair[1], reverse=passed)
        return eligible[0]
    return ("pass" if passed else "fail", 1.0 if passed else 0.0)


def _scored_result(spec: Mapping[str, Any], passed: bool, rationale: str) -> ScorerResult:
    label, score = _label_for(spec, passed)
    return ScorerResult(
        scorer_slug=_scorer_slug(spec),
        verdict="scored",
        score=score,
        passing_score=float(spec.get("passingScore", 0.5)),
        passed=passed,
        label=label,
        evaluated_at_utc_ms=_now_ms(),
        rationale=rationale,
    )


def _artifact_fields(bundle: EvidenceBundle) -> dict[str, str]:
    return {
        "diff": bundle.artifacts.diff or "",
        "verifyOutput": bundle.artifacts.verify_output or "",
        "userIntent": bundle.user_intent,
        "dossier": json.dumps(bundle.dossier.to_wire_dict() if bundle.dossier else {}, sort_keys=True),
        "bundle": json.dumps(bundle.to_wire_dict(), sort_keys=True),
    }


class DeterministicRuleJudgeAdapter:
    """Fast local regex, length, AST, and JSON checks with zero network/LLM."""

    tier: Literal["L1"] = "L1"

    def supports(self, scorer_spec: Mapping[str, Any]) -> bool:
        return not bool(scorer_spec.get("x-l2Only", False))

    @staticmethod
    def _check_rule(rule: Mapping[str, Any], fields: Mapping[str, str]) -> bool:
        kind = str(rule.get("kind", rule.get("check", "")))
        field = str(rule.get("field", "diff"))
        text = fields.get(field, "")
        if kind == "regex":
            matched = re.search(str(rule.get("pattern", "")), text, re.MULTILINE) is not None
            return (not matched) if rule.get("negate") is True else matched
        if kind in ("minLength", "min_length"):
            return len(text) >= int(rule.get("value", rule.get("length", 0)))
        if kind in ("maxLength", "max_length"):
            return len(text) <= int(rule.get("value", rule.get("length", 0)))
        if kind in ("json", "valid_json"):
            try:
                json.loads(text)
                return True
            except (TypeError, json.JSONDecodeError):
                return False
        if kind in ("ast", "valid_python_ast"):
            try:
                ast.parse(text)
                return True
            except (TypeError, SyntaxError):
                return False
        # Unknown checks fail closed rather than silently widening L1.
        return False

    def evaluate(self, bundle: EvidenceBundle, scorer_spec: Mapping[str, Any]) -> ScorerResult:
        raw_rules = scorer_spec.get("x-rules", scorer_spec.get("x-deterministicRules"))
        if raw_rules is None:
            rules: Sequence[Any] = ()
        elif not isinstance(raw_rules, (list, tuple)):
            return ScorerResult(
                scorer_slug=_scorer_slug(scorer_spec),
                verdict="error",
                score=None,
                passing_score=float(scorer_spec.get("passingScore", 0.5)),
                passed=None,
                label=None,
                evaluated_at_utc_ms=_now_ms(),
                rationale="Deterministic x-rules must be a list.",
            )
        else:
            rules = raw_rules
        fields = _artifact_fields(bundle)
        failed: list[str] = []
        for index, raw_rule in enumerate(rules):
            if not isinstance(raw_rule, Mapping) or not self._check_rule(raw_rule, fields):
                failed.append(str(raw_rule.get("name", index) if isinstance(raw_rule, Mapping) else index))
        passed = not failed
        rationale = "All deterministic checks passed." if passed else f"Failed deterministic checks: {', '.join(failed)}"
        return _scored_result(scorer_spec, passed, rationale)


LLMCallable = Callable[[EvidenceBundle, Mapping[str, Any]], Any]


def _grounded_citations(bundle: EvidenceBundle) -> frozenset[str]:
    grounded = {
        bundle.bundle_id,
        *bundle.source_observation_ids,
        "diff" if bundle.artifacts.diff else None,
        "verifyOutput" if bundle.artifacts.verify_output else None,
    }
    grounded.discard(None)
    pointer_groups = [bundle.artifacts.raw_pointers]
    if bundle.dossier is not None:
        grounded.add(bundle.dossier.dossier_id)
        pointer_groups.append(bundle.dossier.raw_pointers)
    for pointers in pointer_groups:
        for pointer in pointers:
            grounded.add(pointer.ref_id)
            grounded.add(pointer.pointer_uri)
    return frozenset(grounded)


class LLMJudgeAdapter:
    """Escalation-only L2 adapter requiring evidence citations from its callable."""

    tier: Literal["L2"] = "L2"

    def __init__(
        self,
        llm_callable: LLMCallable,
        provider_profile: ModelProviderProfile | None = None,
    ) -> None:
        if not callable(llm_callable):
            raise TypeError("llm_callable must be callable")
        self._llm_callable = llm_callable
        self.provider_profile = provider_profile or EXTERNAL_PUBLIC_LLM_PROFILE
        self._privacy_policy = PrivacyPolicyMatrix()

    def supports(self, scorer_spec: Mapping[str, Any]) -> bool:
        return True

    @staticmethod
    def _citation_error(scorer_spec: Mapping[str, Any], rationale: str, *, slug: str | None = None) -> ScorerResult:
        return ScorerResult(
            scorer_slug=slug or _scorer_slug(scorer_spec),
            verdict="error",
            score=None,
            passing_score=float(scorer_spec.get("passingScore", 0.5)),
            passed=None,
            label=None,
            evaluated_at_utc_ms=_now_ms(),
            rationale=rationale,
        )

    def evaluate(self, bundle: EvidenceBundle, scorer_spec: Mapping[str, Any]) -> ScorerResult:
        # Extract wire/draft metadata without dereferencing EvidenceBundle-only
        # fields.  Authorization must precede every callable and every later
        # evidence operation so external models fail closed on unverified data.
        if type(bundle) is EvidenceBundle:
            privacy_tier = bundle.privacy_tier
            zero_pii_verified = bundle.zero_pii_verified is True
        elif isinstance(bundle, Mapping):
            privacy_tier = bundle.get("privacyTier", bundle.get("privacy_tier", "work"))
            zero_pii_verified = False
        else:
            privacy_tier = getattr(bundle, "privacy_tier", "work")
            zero_pii_verified = False
        self._privacy_policy.authorize_model_call(
            privacy_tier=privacy_tier,
            zero_pii_verified=zero_pii_verified,
            provider=self.provider_profile,
        )
        if type(bundle) is not EvidenceBundle or not (
            bundle.zero_pii_verified is True
            and bundle.evidence_complete is True
            and bundle.scorable is True
        ):
            return ScorerResult(
                scorer_slug=_scorer_slug(scorer_spec),
                verdict="incomplete_evidence",
                score=None,
                passing_score=float(scorer_spec.get("passingScore", 0.5)),
                passed=None,
                label=None,
                evaluated_at_utc_ms=_now_ms(),
                rationale="RG-02: evidence is incomplete or unverified.",
            )
        payload = self._llm_callable(bundle, scorer_spec)
        if isinstance(payload, ScorerResult):
            citations = ()
            if payload.rationale:
                citations = tuple(re.findall(r"(?:evidence|citation)[:=]\s*([^\s,;]+)", payload.rationale, re.I))
            if not citations:
                return self._citation_error(
                    scorer_spec,
                    "L2 response lacks mandatory evidence citations.",
                    slug=payload.scorer_slug,
                )
            if any(type(citation) is not str or not citation.strip() or citation not in _grounded_citations(bundle) for citation in citations):
                return self._citation_error(
                    scorer_spec,
                    "L2 response contains an ungrounded evidence citation.",
                    slug=payload.scorer_slug,
                )
            return payload
        if not isinstance(payload, Mapping):
            raise ValueError("LLM callable must return a Mapping or ScorerResult")
        citations = payload.get("citations", payload.get("evidenceCitations", ()))
        if not isinstance(citations, Sequence) or isinstance(citations, (str, bytes)) or not citations:
            return self._citation_error(scorer_spec, "L2 response lacks mandatory evidence citations.")
        if any(type(citation) is not str or not citation.strip() or citation not in _grounded_citations(bundle) for citation in citations):
            return self._citation_error(scorer_spec, "L2 response contains an ungrounded evidence citation.")
        raw_label = payload.get("label")
        if type(raw_label) is not str or not raw_label.strip():
            return self._citation_error(scorer_spec, "L2 response label must be a non-blank string.")
        label = raw_label
        labels: dict[str, float] = {}
        for item in scorer_spec.get("labels", ()):
            if not isinstance(item, Mapping) or "value" not in item or "score" not in item:
                continue
            raw_label_score = item.get("score")
            if type(raw_label_score) not in (int, float):
                continue
            label_score = float(raw_label_score)
            if math.isfinite(label_score):
                labels[str(item.get("value"))] = label_score
        declared_labels = scorer_spec.get("labels", ())
        if declared_labels and label not in labels:
            return self._citation_error(scorer_spec, "L2 response label is not recognized by the scorer spec.")
        raw_score = payload.get("score", labels.get(label))
        passing = float(scorer_spec.get("passingScore", 0.5))
        if (
            ("score" not in payload and label not in labels)
            or type(raw_score) not in (int, float)
            or isinstance(raw_score, bool)
            or not math.isfinite(float(raw_score))
            or not 0.0 <= float(raw_score) <= 1.0
        ):
            rationale = (
                "L2 response has an unrecognized label and no numeric score."
                if "score" not in payload and label not in labels
                else "L2 response score must be a finite number in [0, 1]."
            )
            return self._citation_error(scorer_spec, rationale)
        score = float(raw_score)
        passed = score >= passing
        if "passed" in payload and type(payload["passed"]) is not bool:
            return self._citation_error(scorer_spec, "L2 response passed flag must be a bool.")
        if "passed" in payload and type(payload["passed"]) is bool and payload["passed"] is not passed:
            return ScorerResult(
                scorer_slug=_scorer_slug(scorer_spec),
                verdict="error",
                score=None,
                passing_score=passing,
                passed=None,
                label=None,
                evaluated_at_utc_ms=_now_ms(),
                rationale="L2 response passed flag conflicts with its numeric score.",
            )
        return ScorerResult(
            scorer_slug=_scorer_slug(scorer_spec),
            verdict="scored",
            score=score,
            passing_score=passing,
            passed=passed,
            label=label or next(iter(labels), "reviewed"),
            evaluated_at_utc_ms=_now_ms(),
            rationale=str(payload.get("rationale", "L2 scored with cited evidence.")),
        )


@dataclass(frozen=True)
class CalibrationReplayCase:
    label: str
    score: float
    rationale: str = "Offline calibration replay."


class CalibrationReplayJudgeAdapter:
    """Offline golden-set replay; never performs network or model calls."""

    tier: Literal["replay"] = "replay"

    def __init__(
        self,
        golden_set: Mapping[str, Any] | str | None = None,
    ) -> None:
        if isinstance(golden_set, str):
            with open(golden_set, encoding="utf-8") as stream:
                golden_set = json.load(stream)
        self._golden_set = dict(golden_set or {})

    def supports(self, scorer_spec: Mapping[str, Any]) -> bool:
        return _scorer_slug(scorer_spec) in self._golden_set or bool(scorer_spec.get("x-replayOnly", False))

    def evaluate(self, bundle: EvidenceBundle, scorer_spec: Mapping[str, Any]) -> ScorerResult:
        key = _scorer_slug(scorer_spec)
        raw = self._golden_set.get(key)
        if raw is None and isinstance(scorer_spec.get("x-goldenResult"), Mapping):
            raw = scorer_spec["x-goldenResult"]
        if not isinstance(raw, Mapping):
            return ScorerResult(
                scorer_slug=key,
                verdict="error",
                score=None,
                passing_score=float(scorer_spec.get("passingScore", 0.5)),
                passed=None,
                label=None,
                evaluated_at_utc_ms=_now_ms(),
                rationale="No offline golden-set entry is registered.",
            )
        passing = float(scorer_spec.get("passingScore", 0.5))
        score = float(raw.get("score", passing))
        return ScorerResult(
            scorer_slug=key,
            verdict="scored",
            score=score,
            passing_score=passing,
            passed=score >= passing,
            label=str(raw.get("label", "pass" if score >= passing else "fail")),
            evaluated_at_utc_ms=_now_ms(),
            rationale=str(raw.get("rationale", "Offline calibration replay.")),
        )


class ScorerRunner:
    """Run fail-closed RG-02 evidence checks and the L1 -> L1.5 -> L2 funnel."""

    def __init__(
        self,
        judges: Sequence[ScorerJudgePort] | None = None,
        *,
        privacy_guard: PrivacyGuard | None = None,
    ) -> None:
        self._judges = tuple(judges or (DeterministicRuleJudgeAdapter(),))
        if any(judge.tier not in ("L1", "L1.5", "L2", "replay") for judge in self._judges):
            raise ValueError("Every judge tier must be one of L1, L1.5, L2, replay")
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def _promote_if_needed(self, bundle: EvidenceBundle | object) -> EvidenceBundle:
        if type(bundle) is EvidenceBundle:
            return bundle
        return self._privacy_guard.promote_draft(bundle)

    @staticmethod
    def _needs_l2(result: ScorerResult, spec: Mapping[str, Any]) -> bool:
        label = (result.label or "").lower()
        rationale = (result.rationale or "").lower()
        explicit = bool(
            spec.get("x-requiresL2")
            or spec.get("x-l2Only")
            or str(spec.get("x-riskLevel", "")).lower() == "high"
            or str(spec.get("x-risk", "")).lower() == "high"
        )
        uncertain = result.verdict != "scored" or label in {
            "grey_zone",
            "grey-zone",
            "escalate",
            "low_confidence",
            "uncertain",
        } or any(
            token in rationale
            for token in ("grey zone", "grey_zone", "low margin", "escalate", "l2_escalation=true")
        )
        return explicit or uncertain

    def run(
        self,
        bundle: EvidenceBundle | object,
        scorer_specs: Sequence[Mapping[str, Any]],
    ) -> ScorerReport:
        if not scorer_specs:
            raise ValueError("At least one scorer spec is required")
        promoted = self._promote_if_needed(bundle)
        if (
            promoted.scorable is not True
            or promoted.evidence_complete is not True
            or promoted.zero_pii_verified is not True
        ):
            passing = float(scorer_specs[0].get("passingScore", 0.5))
            results = tuple(
                ScorerResult(
                    scorer_slug=_scorer_slug(spec),
                    verdict="incomplete_evidence",
                    score=None,
                    passing_score=float(spec.get("passingScore", passing)),
                    passed=None,
                    label=None,
                    evaluated_at_utc_ms=_now_ms(),
                    rationale="RG-02: evidence is incomplete or unverified.",
                )
                for spec in scorer_specs
            )
            return ScorerReport(
                evidence_bundle_id=promoted.bundle_id,
                scorer_results=results,
                aggregate_status="incomplete_evidence",
                evaluated_at_utc_ms=_now_ms(),
            )

        results: list[ScorerResult] = []
        for spec in scorer_specs:
            replay = next((j for j in self._judges if j.tier == "replay" and j.supports(spec)), None)
            if replay is not None:
                results.append(replay.evaluate(promoted, spec))
                continue
            l1 = next((j for j in self._judges if j.tier == "L1" and j.supports(spec)), None)
            l1_result = l1.evaluate(promoted, spec) if l1 is not None else ScorerResult(
                scorer_slug=_scorer_slug(spec),
                verdict="error",
                score=None,
                passing_score=float(spec.get("passingScore", 0.5)),
                passed=None,
                label=None,
                evaluated_at_utc_ms=_now_ms(),
                rationale="No supporting L1 judge is registered.",
            )
            if l1 is not None and (l1_result.verdict != "scored" or l1_result.passed is False):
                results.append(l1_result)
                continue
            l15 = next((j for j in self._judges if j.tier == "L1.5" and j.supports(spec)), None)
            current = l15.evaluate(promoted, spec) if l15 is not None else l1_result
            explicit_l2 = bool(
                spec.get("x-requiresL2")
                or spec.get("x-l2Only")
                or str(spec.get("x-riskLevel", "")).lower() == "high"
                or str(spec.get("x-risk", "")).lower() == "high"
            )
            if (l15 is not None and self._needs_l2(current, spec)) or explicit_l2:
                l2 = next((j for j in self._judges if j.tier == "L2" and j.supports(spec)), None)
                if l2 is None:
                    current = ScorerResult(
                        scorer_slug=_scorer_slug(spec),
                        verdict="error",
                        score=None,
                        passing_score=float(spec.get("passingScore", 0.5)),
                        passed=None,
                        label=None,
                        evaluated_at_utc_ms=_now_ms(),
                        rationale="L2 escalation required but no L2 judge is registered.",
                    )
                else:
                    current = l2.evaluate(promoted, spec)
            results.append(current)

        report_results = tuple(results)
        if all(result.verdict == "scored" and result.passed is True for result in report_results):
            aggregate = "pass"
        elif any(result.verdict in ("incomplete_evidence",) for result in report_results):
            aggregate = "incomplete_evidence"
        elif any(result.verdict == "error" for result in report_results):
            aggregate = "error"
        else:
            aggregate = "fail"
        return ScorerReport(
            evidence_bundle_id=promoted.bundle_id,
            scorer_results=report_results,
            aggregate_status=aggregate,
            evaluated_at_utc_ms=_now_ms(),
        )

    score = run
