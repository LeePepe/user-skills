"""Small facade for the RSI evaluation plane."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import EvidenceResolver, PrivacyGuard
from rsi_control.worktree_manager import CleanWorktreeManager
from rsi_warehouse.store import SQLiteWALStore

from .benchmark_runner import BenchmarkVerdict, GitCleanWorktreeBenchmarkRunner
from .open_factory_profile import (
    OpenFactoryLocalProfile,
    OpenFactoryProfileError,
    load_and_validate_tuning_config,
    parse_scorer_markdown,
)
from .scorer_port import ScorerJudgePort, ScorerRunner
from . import tier1_contract
from .shadow_evaluator import ShadowTrialDecision, WarehouseShadowTrialEvaluator


_SCORER_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class RSIEvalEngine:
    """Delegate-only facade; W1-C remains the sole PrivacyGuard/worktree authority."""

    def __init__(
        self,
        *,
        scorer_runner: ScorerRunner | None = None,
        judges: Sequence[ScorerJudgePort] | None = None,
        privacy_guard: PrivacyGuard | None = None,
        open_factory_profile: OpenFactoryLocalProfile | None = None,
        worktree_manager: CleanWorktreeManager | None = None,
        benchmark_runner: GitCleanWorktreeBenchmarkRunner | None = None,
        warehouse_store: SQLiteWALStore | None = None,
        shadow_evaluator: WarehouseShadowTrialEvaluator | None = None,
    ) -> None:
        self._privacy_guard = privacy_guard or PrivacyGuard()
        self._profile = open_factory_profile or OpenFactoryLocalProfile()
        self._scorer_runner = scorer_runner or ScorerRunner(
            judges,
            privacy_guard=self._privacy_guard,
        )
        self._benchmark_runner = benchmark_runner or GitCleanWorktreeBenchmarkRunner(
            profile=self._profile,
            worktree_manager=worktree_manager,
        )
        self._shadow_evaluator = shadow_evaluator
        if self._shadow_evaluator is None and warehouse_store is not None:
            self._shadow_evaluator = WarehouseShadowTrialEvaluator(warehouse_store)

    def promote_draft(
        self,
        draft: Mapping[str, Any] | object,
        *,
        bundle_id: str | None = None,
        evidence_resolver: EvidenceResolver | None = None,
    ) -> EvidenceBundle:
        return self._privacy_guard.promote_draft(
            draft,
            bundle_id=bundle_id,
            evidence_resolver=evidence_resolver,
        )

    def run_l2_scorers(
        self,
        bundle: EvidenceBundle | object,
        scorer_ids: Sequence[str] = (),
        *,
        scorer_specs: Sequence[Mapping[str, Any]] | None = None,
        scorers_root: str | Path | None = None,
    ) -> Any:
        specs: list[Mapping[str, Any]] = list(scorer_specs or ())
        for spec in specs:
            self._profile.validate_scorer(spec)
        root = (
            Path(scorers_root)
            if scorers_root is not None
            else Path(__file__).resolve().parents[3] / "scorers"
        ).resolve()
        for scorer_id in scorer_ids:
            if not isinstance(scorer_id, str) or not _SCORER_ID_RE.fullmatch(scorer_id):
                raise OpenFactoryProfileError("scorer_id must be a non-empty lowercase kebab-case slug")
            scorer_path = (root / scorer_id / "scorer.md").resolve()
            if not scorer_path.is_relative_to(root):
                raise OpenFactoryProfileError("Scorer path must remain within scorers_root")
            metadata = parse_scorer_markdown(scorer_path)
            self._profile.validate_scorer(metadata)
            specs.append(metadata)
        return self._scorer_runner.run(bundle, specs)

    def run_tier1_contract(self, skill_path: str | Path, cases_path: str | Path) -> Any:
        return tier1_contract.run_tier1_contract(skill_path, cases_path)

    def run_tier2_benchmark(
        self,
        task: Mapping[str, Any],
        suite: Mapping[str, Any],
        **kwargs: Any,
    ) -> BenchmarkVerdict:
        return self._benchmark_runner.run(task, suite, **kwargs)

    def evaluate_shadow_trial(self, **kwargs: Any) -> ShadowTrialDecision:
        if self._shadow_evaluator is None:
            raise ValueError("A warehouse_store or shadow_evaluator is required for shadow evaluation")
        return self._shadow_evaluator.evaluate_shadow_trial(**kwargs)


RSIEval = RSIEvalEngine

__all__ = ["RSIEvalEngine", "RSIEval", "load_and_validate_tuning_config"]
