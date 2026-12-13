"""Stratified slow semantic discovery over local SessionDossierDraft tuples."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from rsi_control.privacy_policy import (
    LOCAL_JEV_LOOPBACK_PROFILE,
    ModelProviderProfile,
    PrivacyPolicyMatrix,
)
from rsi_warehouse.models import SessionDossierDraft

from ..models import CandidateRecord
from .base import CandidateSynthesizer, candidate_from_discovery, dossier_natural_key, skill_target_ref

_DEFAULT_TUNING = Path(__file__).resolve().parents[4] / "rsi" / "config" / "tuning.json"


class SlowSemanticDiscoveryAdapter:
    track_name = "slow_semantic"

    def __init__(
        self,
        semantic_synthesizer: CandidateSynthesizer,
        *,
        tuning_path: str | Path | None = None,
        stratified_target_rate: float | None = None,
        random_baseline_rate: float | None = None,
        provider_profile: ModelProviderProfile = LOCAL_JEV_LOOPBACK_PROFILE,
    ) -> None:
        if not callable(semantic_synthesizer):
            raise TypeError("semantic_synthesizer must be callable")
        path = Path(tuning_path) if tuning_path is not None else _DEFAULT_TUNING
        tuning = json.loads(path.read_text(encoding="utf-8"))
        sampling = tuning["slowTrackSampling"]
        self._stratified = self._rate(
            stratified_target_rate if stratified_target_rate is not None else sampling["stratifiedTargetRate"]
        )
        self._baseline = self._rate(
            random_baseline_rate if random_baseline_rate is not None else sampling["randomBaselineRate"]
        )
        self._synthesizer = semantic_synthesizer
        self._provider_profile = provider_profile
        self._privacy_policy = PrivacyPolicyMatrix()

    @staticmethod
    def _rate(value: Any) -> float:
        if type(value) not in (int, float) or not 0.0 <= float(value) <= 1.0:
            raise ValueError("sampling rates must be unit-interval numbers")
        return float(value)

    @staticmethod
    def _is_anomaly(dossier: SessionDossierDraft) -> bool:
        return dossier.tool_summary.error_calls > 0 or not dossier.skill_exposures

    @staticmethod
    def _rank_key(dossier: SessionDossierDraft) -> str:
        raw = json.dumps(dossier_natural_key(dossier), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _sample(self, dossiers: tuple[SessionDossierDraft, ...]) -> tuple[SessionDossierDraft, ...]:
        anomalous = tuple(sorted((d for d in dossiers if self._is_anomaly(d)), key=self._rank_key))
        baseline_pool = tuple(sorted((d for d in dossiers if not self._is_anomaly(d)), key=self._rank_key))
        anomaly_count = min(len(anomalous), math.ceil(len(dossiers) * self._stratified))
        baseline_count = min(len(baseline_pool), math.ceil(len(dossiers) * self._baseline))
        chosen = {id(dossier): dossier for dossier in anomalous[:anomaly_count] + baseline_pool[:baseline_count]}
        return tuple(chosen[id_key] for id_key in sorted(chosen, key=lambda key: self._rank_key(chosen[key])))

    @staticmethod
    def _synthesis_value(value: Any) -> Mapping[str, Any]:
        if isinstance(value, str) and value.strip():
            return {"imperativeRule": value.strip()}
        if isinstance(value, Mapping) and value:
            return dict(value)
        return {}

    def discover(
        self,
        dossier_drafts: tuple[SessionDossierDraft, ...] | Sequence[SessionDossierDraft],
        **context: Any,
    ) -> tuple[CandidateRecord, ...]:
        dossiers = tuple(dossier_drafts)
        if any(type(item) is not SessionDossierDraft for item in dossiers):
            raise TypeError("dossier_drafts must contain exact SessionDossierDraft values")
        output: list[CandidateRecord] = []
        for dossier in self._sample(dossiers):
            # SessionDossierDraft is always unverified.  Keep the gate directly
            # adjacent to the synthesizer call so no provider can observe it
            # before authorization.
            self._privacy_policy.authorize_model_call(
                privacy_tier=dossier.privacy_tier,
                zero_pii_verified=False,
                provider=self._provider_profile,
            )
            raw = self._synthesizer(dossier, dict(context))
            values: Sequence[Any] = raw if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, Mapping)) else (raw,)
            for index, raw_value in enumerate(values):
                synthesis = self._synthesis_value(raw_value)
                imperative = synthesis.get("imperativeRule", synthesis.get("imperative_rule"))
                if not imperative:
                    continue
                target = synthesis.get("targetRef", synthesis.get("target_ref"))
                if not target and dossier.skill_exposures:
                    target = dossier.skill_exposures[0].skill_slug
                natural_key = {
                    **dossier_natural_key(dossier),
                    "synthesisIndex": index,
                    "imperativeRule": str(imperative),
                    "context": dict(context),
                }
                output.append(
                    candidate_from_discovery(
                        origin_source="slow_semantic",
                        discovery_method="semantic_dossier_miner",
                        privacy_tier=dossier.privacy_tier,
                        scope_id=dossier.scope_id,
                        target_ref=skill_target_ref(dossier.privacy_tier, str(target) if target else None),
                        imperative_rule=str(imperative),
                        natural_key=natural_key,
                    )
                )
        return tuple(sorted({item.candidate_id: item for item in output}.values(), key=lambda item: item.candidate_id))


__all__ = ["SlowSemanticDiscoveryAdapter"]
