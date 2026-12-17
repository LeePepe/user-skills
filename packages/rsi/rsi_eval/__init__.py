"""RSI v2 evaluation and contract plane."""

from .benchmark_runner import GitCleanWorktreeBenchmarkRunner
from .eval_engine import RSIEvalEngine
from .jev_fast_judge import JevFastJudgeAdapter
from .models import (
    BenchmarkVerdict,
    EvalCheckResult,
    EvalVerdict,
    EvidenceBundle,
    JevFastDecision,
    ScorerReport,
    ScorerResult,
    SessionDossier,
    TasteClassificationResult,
)
from .open_factory_profile import (
    OpenFactoryLocalProfile,
    OpenFactoryProfileError,
    load_and_validate_tuning_config,
)
from .policy_comparison import (
    MetricRegistry,
    compare_paired_trials,
    render_comparison_markdown,
    write_comparison_json,
    write_comparison_markdown,
)
from .privacy_guard import PrivacyGuard
from .scorer_port import (
    CalibrationReplayJudgeAdapter,
    DeterministicRuleJudgeAdapter,
    LLMJudgeAdapter,
    ScorerJudgePort,
    ScorerRunner,
)
from .shadow_evaluator import ShadowTrialDecision, WarehouseShadowTrialEvaluator
from .taste_classifier import JevTasteClassifier
from .tier1_contract import Tier1ContractRunner, run_tier1_contract

__all__ = [
    "PrivacyGuard",
    "EvidenceBundle",
    "SessionDossier",
    "ScorerReport",
    "ScorerResult",
    "EvalCheckResult",
    "EvalVerdict",
    "BenchmarkVerdict",
    "JevFastDecision",
    "TasteClassificationResult",
    "JevFastJudgeAdapter",
    "JevTasteClassifier",
    "Tier1ContractRunner",
    "run_tier1_contract",
    "OpenFactoryLocalProfile",
    "OpenFactoryProfileError",
    "load_and_validate_tuning_config",
    "ScorerJudgePort",
    "DeterministicRuleJudgeAdapter",
    "LLMJudgeAdapter",
    "CalibrationReplayJudgeAdapter",
    "ScorerRunner",
    "GitCleanWorktreeBenchmarkRunner",
    "ShadowTrialDecision",
    "WarehouseShadowTrialEvaluator",
    "RSIEvalEngine",
    "MetricRegistry",
    "compare_paired_trials",
    "render_comparison_markdown",
    "write_comparison_json",
    "write_comparison_markdown",
]
