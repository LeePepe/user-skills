"""L1.5 Jev fast judge adapter with strict fail-closed routing."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Literal, Mapping, Protocol, runtime_checkable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from rsi_control.privacy_policy import (
    EXTERNAL_PUBLIC_LLM_PROFILE,
    LOCAL_JEV_LOOPBACK_PROFILE,
    ModelProviderProfile,
    PrivacyPolicyMatrix,
)

from .models import EvidenceBundle, JevBand, JevFastDecision, ScorerResult

DEFAULT_JEV_BASE_URL = "http://127.0.0.1:19823"
DEFAULT_BOUNDS: Mapping[str, float] = {"low": 0.30, "high": 0.70, "minMargin": 0.25}


@runtime_checkable
class JevClientPort(Protocol):
    def noul(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def choice(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def score(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...


class DeterministicJevClient:
    """Injectable deterministic client for isolated tests and offline callers."""

    def __init__(self, responses: Mapping[str, Mapping[str, Any]] | Mapping[str, Any]) -> None:
        if "label" in responses or "confidence" in responses or "result" in responses:
            self._responses: Mapping[str, Mapping[str, Any]] = {"*": dict(responses)}
        else:
            self._responses = dict(responses)  # type: ignore[arg-type]

    def _response(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        key = str(request.get("questionId", ""))
        response = self._responses.get(key, self._responses.get("*", {}))
        return dict(response)

    def noul(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._response(request)

    def choice(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._response(request)

    def score(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._response(request)


FakeJevClient = DeterministicJevClient


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise HTTPError(
            req.full_url,
            code,
            "Redirects are forbidden for loopback Jev client",
            headers,
            fp,
        )


class StdlibHttpJevClient:
    """Small stdlib-only JSON client for a local Falcon/Jev endpoint."""

    def __init__(self, base_url: str = DEFAULT_JEV_BASE_URL, *, timeout_seconds: float = 1.5) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"127.0.0.1", "::1"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Jev base_url must target loopback without credentials, query, or fragment")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 5:
            raise ValueError("timeout_seconds must be in (0, 5]")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self._opener = build_opener(ProxyHandler({}), _NoRedirectHandler())

    def _post(self, question_type: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        payload = json.dumps(dict(request), ensure_ascii=False, sort_keys=True).encode("utf-8")
        req = Request(
            f"{self.base_url}/jev/{question_type}",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with self._opener.open(req, timeout=self.timeout_seconds) as response:  # noqa: S310 - validated loopback only
            raw = response.read()
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, Mapping):
            raise ValueError("Jev response must be a JSON object")
        return dict(document)

    def noul(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._post("noul", request)

    def choice(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._post("choice", request)

    def score(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._post("score", request)


LocalHttpJevClient = StdlibHttpJevClient


class JevFastJudgeAdapter:
    """Structured L1.5 judge and grey-zone router implementing ScorerJudgePort."""

    tier: Literal["L1.5"] = "L1.5"

    def __init__(
        self,
        client: JevClientPort | None = None,
        *,
        tuning: Mapping[str, Any] | None = None,
        base_url: str = DEFAULT_JEV_BASE_URL,
        timeout_seconds: float = 1.5,
        provider_profile: ModelProviderProfile | None = None,
    ) -> None:
        injected_client = client is not None
        self.client: JevClientPort = client or StdlibHttpJevClient(base_url, timeout_seconds=timeout_seconds)
        # The concrete HTTP client is structurally constrained to loopback.
        # DeterministicJevClient is the sanctioned offline test double; any
        # other injected client must declare its provider locality explicitly
        # (or is conservatively treated as external public LLM traffic).
        if provider_profile is not None:
            self.provider_profile = provider_profile
        elif isinstance(self.client, (StdlibHttpJevClient, DeterministicJevClient)):
            self.provider_profile = LOCAL_JEV_LOOPBACK_PROFILE
        elif injected_client:
            self.provider_profile = EXTERNAL_PUBLIC_LLM_PROFILE
        else:
            self.provider_profile = EXTERNAL_PUBLIC_LLM_PROFILE
        self._privacy_policy = PrivacyPolicyMatrix()
        raw = dict(tuning or {})
        bounds = raw.get("jevGreyZoneBounds", raw.get("jev_grey_zone_bounds", raw))
        if not isinstance(bounds, Mapping):
            bounds = DEFAULT_BOUNDS
        self.low = self._bound(bounds, "low", 0.30)
        self.high = self._bound(bounds, "high", 0.70)
        self.min_margin = self._bound(bounds, "minMargin", self._bound(bounds, "min_margin", 0.25))
        if not self.low < self.high:
            raise ValueError("jevGreyZoneBounds.low must be less than high")

    @staticmethod
    def _bound(bounds: Mapping[str, Any], key: str, default: float) -> float:
        value = bounds.get(key, default)
        if type(value) not in (int, float) or not 0.0 <= float(value) <= 1.0:
            raise ValueError(f"jevGreyZoneBounds.{key} must be a unit interval")
        return float(value)

    @staticmethod
    def _request_fingerprint(request: Mapping[str, Any]) -> str:
        canonical = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _route(self, confidence: float, margin: float) -> tuple[JevBand, bool]:
        if confidence >= self.high and margin >= self.min_margin:
            return "high_confidence", False
        if confidence < self.low and margin >= self.min_margin:
            return "low_confidence", False
        return "grey_zone", True

    def _fallback(self, request: Mapping[str, Any], question_type: str, question_id: str, started: float) -> JevFastDecision:
        band, escalate = self._route(0.0, 0.0)
        return JevFastDecision(
            question_id=question_id,
            question_type=question_type,  # type: ignore[arg-type]
            label="incomplete_evidence",
            confidence=0.0,
            margin=0.0,
            band=band,
            latency_ms=int((time.perf_counter() - started) * 1000),
            escalate_to_l2=escalate,
            fingerprint_sha256=self._request_fingerprint(request),
        )

    def judge(
        self,
        question_id: str | Mapping[str, Any],
        question_type: Literal["noul", "choice", "score"] = "noul",
        prompt: str = "",
        *,
        criteria: str = "",
        choices: tuple[str, ...] | list[str] | None = None,
        context: Mapping[str, Any] | None = None,
        privacy_tier: str = "work",
        zero_pii_verified: bool = False,
    ) -> JevFastDecision:
        # Authorization is deliberately outside the client-error fallback: a
        # privacy denial must remain observable and must never become a Jev
        # incomplete-evidence result.
        self._privacy_policy.authorize_model_call(
            privacy_tier=privacy_tier,
            zero_pii_verified=zero_pii_verified,
            provider=self.provider_profile,
        )
        if isinstance(question_id, Mapping):
            request = dict(question_id)
            question_id = str(request.get("questionId", request.get("id", "")))
            question_type = request.get("type", question_type)  # type: ignore[assignment]
            prompt = str(request.get("prompt", prompt))
            criteria = str(request.get("criteria", criteria))
            choices = request.get("choices", choices)
        else:
            request = {
                "questionId": question_id,
                "type": question_type,
                "prompt": prompt,
                "criteria": criteria,
            }
            if choices is not None:
                request["choices"] = list(choices)
            if context:
                request["context"] = dict(context)
        if question_type not in ("noul", "choice", "score") or not question_id:
            raise ValueError("valid question_id and question_type are required")
        request.setdefault("questionId", question_id)
        request.setdefault("type", question_type)
        started = time.perf_counter()
        try:
            response = getattr(self.client, question_type)(request)
            if not isinstance(response, Mapping):
                return self._fallback(request, question_type, question_id, started)
            payload = response.get("result", response)
            if not isinstance(payload, Mapping):
                return self._fallback(request, question_type, question_id, started)
            label_value = payload.get("label", payload.get("classification", payload.get("decision")))
            confidence_value = payload.get("confidence", 0.0)
            margin_value = payload.get("margin", 0.0)
            if type(label_value) is not str or not label_value:
                return self._fallback(request, question_type, question_id, started)
            if type(confidence_value) not in (int, float) or type(margin_value) not in (int, float):
                return self._fallback(request, question_type, question_id, started)
            confidence = float(confidence_value)
            margin = float(margin_value)
            if not 0.0 <= confidence <= 1.0 or not 0.0 <= margin <= 1.0:
                return self._fallback(request, question_type, question_id, started)
        except (OSError, TimeoutError, URLError, HTTPError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
            return self._fallback(request, question_type, question_id, started)

        band, escalate = self._route(confidence, margin)
        if question_type in ("choice", "score") and band == "low_confidence":
            escalate = True
        return JevFastDecision(
            question_id=question_id,
            question_type=question_type,
            label=label_value,
            confidence=confidence,
            margin=margin,
            band=band,
            latency_ms=int((time.perf_counter() - started) * 1000),
            escalate_to_l2=escalate,
            fingerprint_sha256=self._request_fingerprint(request),
        )

    judge_question = judge

    def supports(self, scorer_spec: Mapping[str, Any]) -> bool:
        return not bool(scorer_spec.get("x-l1Only", False)) and not bool(scorer_spec.get("x-l2Only", False))

    def evaluate(self, bundle: EvidenceBundle, scorer_spec: Mapping[str, Any]) -> ScorerResult:
        return self.judge_bundle(bundle, scorer_spec)

    def judge_bundle(self, bundle: EvidenceBundle, scorer_spec: Mapping[str, Any]) -> ScorerResult:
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
        scorer_slug = str(
            scorer_spec.get(
                "scorerSlug",
                scorer_spec.get("slug", scorer_spec.get("id", scorer_spec.get("name", "jev-fast"))),
            )
        )
        if type(bundle) is not EvidenceBundle:
            return ScorerResult(
                scorer_slug=scorer_slug,
                verdict="incomplete_evidence",
                score=None,
                passing_score=None,
                passed=None,
                label="incomplete_evidence",
            )
        if bundle.scorable is not True or bundle.zero_pii_verified is not True:
            return ScorerResult(
                scorer_slug=scorer_slug,
                verdict="incomplete_evidence",
                score=None,
                passing_score=None,
                passed=None,
                label="incomplete_evidence",
            )
        raw_qtype = scorer_spec.get("questionType", scorer_spec.get("type", "noul"))
        qtype: Literal["noul", "choice", "score"] = raw_qtype if raw_qtype in ("noul", "choice", "score") else "noul"
        question = {
            "questionId": scorer_spec.get("questionId", scorer_slug),
            "type": qtype,
            "prompt": scorer_spec.get("prompt", "Evaluate the supplied evidence bundle."),
            "criteria": scorer_spec.get("criteria", "Return a structured pass/fail classification."),
            "context": {"evidenceBundleId": bundle.bundle_id, "evidence": bundle.to_wire_dict()},
        }
        if "choices" in scorer_spec:
            question["choices"] = scorer_spec["choices"]
        decision = self.judge(
            question,
            privacy_tier=privacy_tier,
            zero_pii_verified=zero_pii_verified,
        )
        try:
            passing_score = float(scorer_spec.get("passingScore", 0.70))
        except (TypeError, ValueError):
            passing_score = 0.70
        if not 0.0 <= passing_score <= 1.0:
            passing_score = 0.70
        evaluated_at_utc_ms = int(time.time() * 1000)
        if decision.escalate_to_l2 or (
            decision.question_type == "choice" and decision.band == "low_confidence"
        ):
            return ScorerResult(
                scorer_slug=scorer_slug,
                verdict="error",
                score=None,
                passing_score=passing_score,
                passed=None,
                label="grey_zone",
                evaluated_at_utc_ms=evaluated_at_utc_ms,
                rationale=(
                    "grey_zone; l2_escalation=True; "
                    f"band={decision.band}; fingerprint={decision.fingerprint_sha256}"
                ),
            )

        score: float | None = None
        labels = scorer_spec.get("labels")
        if labels is not None:
            if isinstance(labels, (list, tuple)):
                for item in labels:
                    if not isinstance(item, Mapping):
                        continue
                    value = item.get("value")
                    if type(value) is str and value.casefold() == decision.label.casefold():
                        raw_score = item.get("score")
                        if type(raw_score) in (int, float) and 0.0 <= float(raw_score) <= 1.0:
                            score = float(raw_score)
                        break
        else:
            normalized_label = decision.label.strip().casefold()
            if normalized_label in {"pass", "yes", "true", "approve", "clean"}:
                score = 1.0
            elif normalized_label in {"fail", "no", "false", "reject", "violation"}:
                score = 0.0

        if score is None:
            return ScorerResult(
                scorer_slug=scorer_slug,
                verdict="error",
                score=None,
                passing_score=passing_score,
                passed=None,
                label="grey_zone",
                evaluated_at_utc_ms=evaluated_at_utc_ms,
                rationale=(
                    "grey_zone; l2_escalation=True; unknown_label; "
                    f"band={decision.band}; fingerprint={decision.fingerprint_sha256}"
                ),
            )

        if decision.band == "low_confidence" and score >= passing_score:
            return ScorerResult(
                scorer_slug=scorer_slug,
                verdict="error",
                score=None,
                passing_score=passing_score,
                passed=None,
                label="grey_zone",
                evaluated_at_utc_ms=evaluated_at_utc_ms,
                rationale=(
                    "grey_zone; l2_escalation=True; low_confidence_passing_label; "
                    f"fingerprint={decision.fingerprint_sha256}"
                ),
            )

        passed = score >= passing_score
        return ScorerResult(
            scorer_slug=scorer_slug,
            verdict="scored",
            score=score,
            passing_score=passing_score,
            passed=passed,
            label=decision.label,
            evaluated_at_utc_ms=evaluated_at_utc_ms,
            rationale=(
                f"{decision.band}; l2_escalation=False; fingerprint={decision.fingerprint_sha256}"
            ),
        )


__all__ = [
    "DEFAULT_JEV_BASE_URL",
    "JevClientPort",
    "DeterministicJevClient",
    "FakeJevClient",
    "StdlibHttpJevClient",
    "LocalHttpJevClient",
    "JevFastJudgeAdapter",
]
