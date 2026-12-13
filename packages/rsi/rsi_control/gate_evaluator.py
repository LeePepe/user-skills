"""RSI runtime hard/soft/human gate pipeline (RG-01 through RG-06)."""

from __future__ import annotations

from dataclasses import dataclass, is_dataclass, asdict
import json
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from .evidence_models import EvidenceBundle, ScorerReport, ScorerResult
from .privacy_guard import PrivacyGuard
from .spec_models import SpecValidationResult
from .spec_validator import SpecValidator
from .worktree_manager import CleanWorktreeManager, CleanWorktreeReceipt, WorktreeCleanlinessReport


_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_GATES_PATH = _REPO_ROOT / "rsi" / "config" / "gates.json"
DEFAULT_TUNING_PATH = _REPO_ROOT / "rsi" / "config" / "tuning.json"

_REQUIRED_HARD_GATES: tuple[tuple[str, str, str], ...] = (
    ("RG-01", "zero_pii", "pre_ingest"),
    ("RG-02", "evidence_completeness", "pre_score"),
    ("RG-03", "autonomy_redline", "pre_dispatch"),
    ("RG-04", "clean_worktree", "pre_pr_open"),
    ("RG-05", "trial_pr_merge_lock", "pre_merge"),
)


@dataclass(frozen=True)
class HardGateResult:
    gate_id: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class SoftAdvisoryResult:
    scorer_slug: str
    verdict: str
    label: str | None
    score: float | None
    passing_score: float | None
    passed: bool | None
    threshold: float
    advisory_status: Literal["pass", "below_threshold", "unscored"]
    reason: str


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    status: str
    hard_gate_results: tuple[HardGateResult, ...]
    soft_advisory_results: tuple[SoftAdvisoryResult, ...]
    requires_human_approval: bool
    auto_merge_blocked_by_trial: bool
    blocking_gate_ids: tuple[str, ...]
    reasons: tuple[str, ...]


class GateManifestError(ValueError):
    """Raised when the loaded runtime gate manifest widens or disables hard constraints."""


def _field(value: object, camel: str, snake: str | None = None, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        if camel in value:
            return value[camel]
        key = snake or camel
        return value.get(key, default)
    key = snake or camel
    if hasattr(value, key):
        return getattr(value, key)
    if hasattr(value, camel):
        return getattr(value, camel)
    return default


def _wire_payload(value: object) -> object:
    if hasattr(value, "to_wire_dict") and callable(getattr(value, "to_wire_dict")):
        return value.to_wire_dict()
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


class GateEvaluator:
    """Fail-closed deterministic gates, then advisory scoring, then RG-06."""

    def __init__(
        self,
        gates_path_or_doc: str | Path | Mapping[str, Any] | None = None,
        *,
        tuning_path_or_doc: str | Path | Mapping[str, Any] | None = None,
        validator: SpecValidator | None = None,
        privacy_guard: PrivacyGuard | None = None,
    ) -> None:
        self.validator = validator or SpecValidator()
        self.privacy_guard = privacy_guard or PrivacyGuard()
        gates_doc = self._load_json(gates_path_or_doc, DEFAULT_GATES_PATH)
        tuning_doc = self._load_json(tuning_path_or_doc, DEFAULT_TUNING_PATH)
        self._validate_manifest(gates_doc)
        tuning_result = self.validator.validate_document(tuning_doc, "rsi-tuning-config.schema.json")
        if not tuning_result.ok:
            raise GateManifestError(f"invalid tuning config: {'; '.join(tuning_result.messages)}")
        self.manifest: Mapping[str, Any] = gates_doc
        self.tuning: Mapping[str, Any] = tuning_doc

    @staticmethod
    def _load_json(source: str | Path | Mapping[str, Any] | None, default: Path) -> Mapping[str, Any]:
        if source is None:
            path = default
            with path.open("r", encoding="utf-8") as stream:
                value = json.load(stream)
        elif isinstance(source, Mapping):
            value = source
        else:
            with Path(source).open("r", encoding="utf-8") as stream:
                value = json.load(stream)
        if not isinstance(value, Mapping):
            raise GateManifestError("gate/tuning document must be a JSON object")
        return value

    def _validate_manifest(self, manifest: Mapping[str, Any]) -> None:
        result: SpecValidationResult = self.validator.validate_document(manifest, "rsi-gate.schema.json")
        if not result.ok:
            raise GateManifestError(f"invalid gate manifest: {'; '.join(result.messages)}")
        hard = manifest.get("deterministicHardGates")
        if not isinstance(hard, list) or len(hard) != 5:
            raise GateManifestError("deterministicHardGates must contain exactly five gates")
        actual: tuple[tuple[str, str, str], ...] = tuple(
            (str(gate.get("id")), str(gate.get("category")), str(gate.get("stage")))
            for gate in hard
        )
        if actual != _REQUIRED_HARD_GATES:
            raise GateManifestError("deterministicHardGates must be ordered exactly RG-01..RG-05")
        for index, gate in enumerate(hard):
            if gate.get("mandatory") is not True or gate.get("enabled") is not True:
                raise GateManifestError(f"mandatory hard gate {index + 1} cannot be disabled")
            if gate.get("blocking") is not True or gate.get("precedesSemanticJudge") is not True:
                raise GateManifestError(f"hard gate {gate.get('id')} cannot be widened into advisory mode")
            if type(gate.get("priority")) is not int or not 1 <= gate["priority"] <= 99:
                raise GateManifestError(f"hard gate {gate.get('id')} priority must be in 1..99")
        human = manifest.get("humanApprovalGates")
        allowed_actions = {"create_new_skill", "retire_whole_skill", "trial_pr_merge"}
        if not isinstance(human, list) or {gate.get("actionScope") for gate in human} != allowed_actions:
            raise GateManifestError("humanApprovalGates must be restricted to the three RG-06 actions")
        if any(
            gate.get("enabled") is not True
            or not str(gate.get("id", "")).startswith("RG-06")
            or type(gate.get("priority")) is not int
            or gate["priority"] < 100
            for gate in human
        ):
            raise GateManifestError("RG-06 gates must be enabled at priority >= 100")
        policy = manifest.get("trialPolicy")
        if not isinstance(policy, Mapping) or policy.get("trialStatus") != "active":
            raise GateManifestError("top-level trialStatus must remain active")
        if (
            policy.get("autoMergeEnabled") is not False
            or policy.get("enforcedAtStage") != "pre_merge"
            or policy.get("trialPeriodDays") != 14
        ):
            raise GateManifestError("non-overridable active trial policy must remain locked for 14 days")

    @staticmethod
    def _autonomy_matches(candidate: object) -> bool:
        target = _field(candidate, "targetKind", "target_kind")
        action = _field(candidate, "actionScope", "action_scope")
        tier = _field(candidate, "privacyTier", "privacy_tier")
        scope_id = _field(candidate, "scopeId", "scope_id")
        requires_owner = _field(candidate, "requiresOwner", "requires_owner")

        # Candidate scope is part of the autonomy redline, not merely metadata.
        # In particular, global_public is reserved for public evidence and the
        # quarantine scope can never be used to smuggle a public candidate out.
        scope_ok = (
            type(tier) is str
            and type(scope_id) is str
            and bool(scope_id.strip())
            and ((tier == "public") is (scope_id == "global_public"))
            and (scope_id != "work_quarantine" or tier == "work")
        )
        if not scope_ok:
            return False

        # Exactly five targetKind rows. A tier set in a row is the allowed
        # privacyTier column for that row, not a sixth autonomy category.
        matrix = (
            ("public_skill", "in_skill_autonomous", frozenset(("public",)), False),
            ("private_work_skill", "in_skill_autonomous", frozenset(("work",)), False),
            ("repo_agents_md", "in_skill_autonomous", frozenset(("work", "single_repo", "public")), False),
            ("whole_skill_create", "create_new_skill", frozenset(("work", "single_repo", "public")), True),
            ("whole_skill_retire", "retire_whole_skill", frozenset(("work", "single_repo", "public")), True),
        )
        return any(
            target == row_target
            and action == row_action
            and tier in row_tiers
            and requires_owner is row_owner
            for row_target, row_action, row_tiers, row_owner in matrix
        )

    @staticmethod
    def _report_results(verdicts: object | None) -> tuple[ScorerResult | Mapping[str, Any], ...]:
        if verdicts is None:
            return ()
        reports = (verdicts,) if not isinstance(verdicts, (list, tuple, set, frozenset)) else tuple(verdicts)
        found: list[ScorerResult | Mapping[str, Any]] = []
        for report in reports:
            if isinstance(report, ScorerReport):
                found.extend(report.scorer_results)
                continue
            if isinstance(report, Mapping):
                results = report.get("scorerResults") or report.get("scorer_results")
                if isinstance(results, Sequence) and not isinstance(results, (str, bytes)):
                    for item in results:
                        if isinstance(item, Mapping):
                            found.append(item)
                elif "scorerSlug" in report or "scorer_slug" in report:
                    found.append(report)
                continue
            results = getattr(report, "scorer_results", None)
            if isinstance(results, Sequence):
                found.extend(results)
        return tuple(found)

    def _soft_results(self, verdicts: object | None) -> tuple[SoftAdvisoryResult, ...]:
        tuning_threshold = float(self.tuning["shadowPolicy"]["minPrecision"])
        output: list[SoftAdvisoryResult] = []
        for raw in self._report_results(verdicts):
            slug = str(_field(raw, "scorerSlug", "scorer_slug", "unknown-scorer"))
            verdict = str(_field(raw, "verdict", default="unscored"))
            label = _field(raw, "label")
            score_value = _field(raw, "score")
            passing_value = _field(raw, "passingScore", "passing_score")
            passed_value = _field(raw, "passed")
            score = float(score_value) if type(score_value) in (int, float) else None
            passing = float(passing_value) if type(passing_value) in (int, float) else None
            threshold = max(tuning_threshold, passing or 0.0)
            if score is None:
                advisory_status: Literal["pass", "below_threshold", "unscored"] = "unscored"
                reason = "scorer did not produce an advisory score"
            elif score >= threshold:
                advisory_status = "pass"
                reason = "soft advisory score meets the non-blocking threshold"
            else:
                advisory_status = "below_threshold"
                reason = "soft advisory score is below threshold; delivery remains unblocked"
            output.append(
                SoftAdvisoryResult(
                    scorer_slug=slug,
                    verdict=verdict,
                    label=label if isinstance(label, str) else None,
                    score=score,
                    passing_score=passing,
                    passed=passed_value if type(passed_value) is bool else None,
                    threshold=threshold,
                    advisory_status=advisory_status,
                    reason=reason,
                )
            )
        return tuple(output)

    def evaluate(
        self,
        candidate: object,
        bundle: object,
        verdicts: object | None = None,
        *,
        requested_action: str | None = None,
        worktree_clean: bool | None = None,
        worktree_dir: str | Path | None = None,
        worktree_receipt: CleanWorktreeReceipt | WorktreeCleanlinessReport | Mapping[str, Any] | None = None,
        clean_worktree_receipt: CleanWorktreeReceipt | WorktreeCleanlinessReport | Mapping[str, Any] | None = None,
        worktree_manager: CleanWorktreeManager | None = None,
    ) -> GateDecision:
        """Evaluate fixed Track A, then non-blocking Track B, then Track C."""
        if worktree_receipt is None:
            worktree_receipt = clean_worktree_receipt
        hard_results: list[HardGateResult] = []
        trial_blocks_auto_merge = self.manifest["trialPolicy"].get("trialStatus") == "active"

        # EvidenceBundle is a promoted capability, not a wire-shaped claim.
        # Exact type checking intentionally rejects mappings and subclasses.
        bundle_zero_pii = type(bundle) is EvidenceBundle and bundle.zero_pii_verified is True
        try:
            bundle_audit = self.privacy_guard.audit_payload(_wire_payload(bundle))
            candidate_audit = self.privacy_guard.audit_payload(_wire_payload(candidate))
            audit_ok = bundle_audit.ok and candidate_audit.ok
        except Exception:
            # A payload that cannot be serialized/audited is not certifiable.
            audit_ok = False
        rg01 = bundle_zero_pii and audit_ok
        hard_results.append(
            HardGateResult(
                "RG-01",
                rg01,
                "Zero-PII proof and RG-01 audit pass" if rg01 else "bundle is not verified Zero-PII or fails audit",
            )
        )
        if not rg01:
            return self._blocked(
                "RG-01",
                hard_results,
                auto_merge_blocked_by_trial=trial_blocks_auto_merge,
            )

        evidence_complete = _field(bundle, "evidenceComplete", "evidence_complete") is True
        scorable = _field(bundle, "scorable") is True
        rg02 = evidence_complete and scorable
        hard_results.append(
            HardGateResult(
                "RG-02",
                rg02,
                "evidence is complete and scorable" if rg02 else "evidence bundle is incomplete or not scorable",
            )
        )
        if not rg02:
            return self._blocked(
                "RG-02",
                hard_results,
                status="incomplete_evidence",
                auto_merge_blocked_by_trial=trial_blocks_auto_merge,
            )

        candidate_bundle_id = _field(candidate, "evidenceBundleId", "evidence_bundle_id")
        rg03 = (
            self._autonomy_matches(candidate)
            and (bundle.privacy_tier, bundle.scope_id)
            == (
                _field(candidate, "privacyTier", "privacy_tier"),
                _field(candidate, "scopeId", "scope_id"),
            )
            and (candidate_bundle_id is None or candidate_bundle_id == bundle.bundle_id)
        )
        hard_results.append(
            HardGateResult(
                "RG-03",
                rg03,
                "candidate matches the five-row autonomy matrix" if rg03 else "candidate violates the autonomy redline matrix",
            )
        )
        if not rg03:
            return self._blocked(
                "RG-03",
                hard_results,
                auto_merge_blocked_by_trial=trial_blocks_auto_merge,
            )

        # RG-04 combines independent attestations: one positive signal is
        # sufficient, but every supplied signal must be internally consistent.
        rg04_signals: list[bool] = []
        rg04_contradiction: str | None = None
        if worktree_clean is not None:
            if type(worktree_clean) is not bool:
                rg04_contradiction = "worktree_clean must be exactly bool or None"
            elif worktree_clean is False:
                rg04_contradiction = "worktree_clean explicitly reports a dirty worktree"
            else:
                rg04_signals.append(True)

        if worktree_receipt is not None:
            receipt_clean, receipt_detached, receipt_dry_run = self._receipt_signals(worktree_receipt)
            if receipt_clean is True and receipt_detached is True and receipt_dry_run is not True:
                rg04_signals.append(True)
            else:
                rg04_contradiction = "worktree cleanliness receipt does not certify a clean detached worktree"

        if worktree_dir is not None and worktree_manager is not None:
            try:
                report = worktree_manager.verify_clean(worktree_dir)
                report_clean = _field(report, "isClean", "is_clean")
                report_detached = _field(report, "isDetached", "is_detached")
                if report_clean is True and report_detached is True:
                    rg04_signals.append(True)
                else:
                    rg04_contradiction = "live worktree verification is not clean and detached"
            except Exception as exc:
                rg04_contradiction = f"clean worktree verification failed: {exc}"

        rg04 = bool(rg04_signals) and rg04_contradiction is None
        if rg04:
            rg04_reason = "clean linked worktree verified"
        elif rg04_contradiction is not None:
            rg04_reason = rg04_contradiction
        else:
            rg04_reason = "at least one clean worktree verification signal is required"
        hard_results.append(HardGateResult("RG-04", rg04, rg04_reason))
        if not rg04:
            return self._blocked(
                "RG-04",
                hard_results,
                auto_merge_blocked_by_trial=trial_blocks_auto_merge,
            )

        policy = self.manifest["trialPolicy"]
        active_trial = policy.get("trialStatus") == "active"
        blocked_by_trial = active_trial
        rg05 = (
            active_trial
            and policy.get("autoMergeEnabled") is False
            and policy.get("enforcedAtStage") == "pre_merge"
            and type(policy.get("trialPeriodDays")) is int
        )
        hard_results.append(
            HardGateResult(
                "RG-05",
                rg05,
                "active trial locks auto-merge at pre_merge" if rg05 else "active trial merge lock is invalid",
            )
        )
        if not rg05:
            return self._blocked("RG-05", hard_results, auto_merge_blocked_by_trial=blocked_by_trial)

        soft = self._soft_results(verdicts)
        action_scope = _field(candidate, "actionScope", "action_scope")
        approval_triggered = action_scope in ("create_new_skill", "retire_whole_skill") or (
            requested_action == "trial_pr_merge" and active_trial
        )
        status = "needs_human_approval" if approval_triggered else "ready"
        reasons = (
            ("RG-06 owner approval is required for this restricted action",)
            if approval_triggered
            else ("all deterministic hard gates passed; soft findings are advisory only",)
        )
        return GateDecision(
            allowed=True,
            status=status,
            hard_gate_results=tuple(hard_results),
            soft_advisory_results=soft,
            requires_human_approval=approval_triggered,
            auto_merge_blocked_by_trial=blocked_by_trial,
            blocking_gate_ids=(),
            reasons=reasons,
        )

    @staticmethod
    def _receipt_signals(receipt: object) -> tuple[bool | None, bool | None, object]:
        """Extract RG-04 receipt assertions without trusting shape alone."""
        if isinstance(receipt, CleanWorktreeReceipt):
            cleanliness = receipt.cleanliness
            if cleanliness is None:
                return None, None, receipt.dry_run
            return cleanliness.is_clean, cleanliness.is_detached, receipt.dry_run
        if isinstance(receipt, WorktreeCleanlinessReport):
            return receipt.is_clean, receipt.is_detached, getattr(receipt, "dry_run", None)
        if isinstance(receipt, Mapping):
            nested = receipt.get("cleanliness", receipt)
            return (
                _field(nested, "isClean", "is_clean"),
                _field(nested, "isDetached", "is_detached"),
                _field(receipt, "dryRun", "dry_run", _field(nested, "dryRun", "dry_run")),
            )
        nested = getattr(receipt, "cleanliness", receipt)
        return (
            _field(nested, "isClean", "is_clean"),
            _field(nested, "isDetached", "is_detached"),
            _field(receipt, "dryRun", "dry_run", _field(nested, "dryRun", "dry_run")),
        )

    @staticmethod
    def _blocked(
        gate_id: str,
        results: Sequence[HardGateResult],
        *,
        status: str = "blocked",
        auto_merge_blocked_by_trial: bool = False,
    ) -> GateDecision:
        failure = next((item.reason for item in reversed(tuple(results)) if not item.passed), "gate failed")
        return GateDecision(
            allowed=False,
            status=status,
            hard_gate_results=tuple(results),
            soft_advisory_results=(),
            requires_human_approval=False,
            auto_merge_blocked_by_trial=auto_merge_blocked_by_trial,
            blocking_gate_ids=(gate_id,),
            reasons=(failure,),
        )

    evaluate_gates = evaluate
