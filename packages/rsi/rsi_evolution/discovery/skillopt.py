"""Concurrent, bounded SkillOpt refinement directly over dossier drafts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from rsi_warehouse.models import SessionDossierDraft, SkillExposureSummary

from ..models import CandidateRecord
from .base import CandidateSynthesizer, candidate_from_discovery, dossier_natural_key, skill_target_ref


class SkillOptDiscoveryAdapter:
    track_name = "skillopt_mine"

    def __init__(self, skill_refiner: CandidateSynthesizer, *, max_workers: int = 4) -> None:
        if not callable(skill_refiner):
            raise TypeError("skill_refiner must be callable")
        if type(max_workers) is not int or not 1 <= max_workers <= 4:
            raise ValueError("max_workers must be in 1..4")
        self._refiner = skill_refiner
        self._max_workers = max_workers

    @staticmethod
    def _value(raw: Any) -> Mapping[str, Any]:
        if isinstance(raw, str) and raw.strip():
            return {"imperativeRule": raw.strip()}
        if isinstance(raw, Mapping) and raw:
            return dict(raw)
        return {}

    def _refine_one(
        self,
        dossier: SessionDossierDraft,
        exposure: SkillExposureSummary | None,
        context: Mapping[str, Any],
    ) -> tuple[CandidateRecord, ...]:
        raw = self._refiner(dossier, exposure, dict(context))
        values: Sequence[Any] = raw if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, Mapping)) else (raw,)
        output: list[CandidateRecord] = []
        for index, raw_value in enumerate(values):
            value = self._value(raw_value)
            imperative = value.get("imperativeRule", value.get("imperative_rule"))
            if not imperative:
                continue
            target = value.get("targetRef", value.get("target_ref")) or (exposure.skill_slug if exposure else None)
            natural = {
                **dossier_natural_key(dossier),
                "skillSlug": exposure.skill_slug if exposure else None,
                "synthesisIndex": index,
                "imperativeRule": str(imperative),
                "context": dict(context),
            }
            output.append(
                candidate_from_discovery(
                    origin_source="skillopt_mine",
                    discovery_method="skillopt_readonly",
                    privacy_tier=dossier.privacy_tier,
                    scope_id=dossier.scope_id,
                    target_ref=skill_target_ref(dossier.privacy_tier, str(target) if target else None),
                    imperative_rule=str(imperative),
                    natural_key=natural,
                )
            )
        return tuple(output)

    def discover(
        self,
        dossier_drafts: tuple[SessionDossierDraft, ...] | Sequence[SessionDossierDraft],
        **context: Any,
    ) -> tuple[CandidateRecord, ...]:
        dossiers = tuple(dossier_drafts)
        if any(type(item) is not SessionDossierDraft for item in dossiers):
            raise TypeError("dossier_drafts must contain exact SessionDossierDraft values")
        work = [
            (dossier, exposure)
            for dossier in dossiers
            for exposure in (tuple(sorted(dossier.skill_exposures, key=lambda x: x.skill_slug)) or (None,))
        ]
        with ThreadPoolExecutor(max_workers=min(self._max_workers, 4), thread_name_prefix="rsi-skillopt") as pool:
            futures = [
                pool.submit(self._refine_one, dossier, exposure, dict(context))
                for dossier, exposure in work
            ]
        candidates = [candidate for future in futures for candidate in future.result()]
        deduped = {candidate.candidate_id: candidate for candidate in candidates}
        return tuple(deduped[key] for key in sorted(deduped))


__all__ = ["SkillOptDiscoveryAdapter"]
