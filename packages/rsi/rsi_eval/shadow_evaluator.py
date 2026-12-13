"""Warehouse-backed reversible execution-tier evaluation for soft shadow rules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping

from rsi_warehouse.store import SQLiteWALStore

from .open_factory_profile import OpenFactoryProfileError, load_and_validate_tuning_config


ExecutionTier = Literal["llm_advisory", "shadow_trial", "deterministic_advisory"]
_ALLOWED_TIERS = frozenset({"llm_advisory", "shadow_trial", "deterministic_advisory"})
_HARD_GATE_NAMES = frozenset({"hard_gate", "hard-gate", "hard_constraint", "hard-constraint", "hardconstraint"})
_DEFAULT_TUNING_PATH = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"


@dataclass(frozen=True)
class ShadowTrialDecision:
    rule_id: str
    trial_id: str
    from_tier: ExecutionTier
    to_tier: ExecutionTier
    action: Literal["promote", "demote", "keep"]
    reasons: tuple[str, ...]
    metrics: Mapping[str, Any]

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "ruleId": self.rule_id,
            "trialId": self.trial_id,
            "fromTier": self.from_tier,
            "toTier": self.to_tier,
            "action": self.action,
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
        }


class WarehouseShadowTrialEvaluator:
    """Evaluate `v_ads_shadow_rule_readiness` through the sole WarehouseStore seam."""

    def __init__(
        self,
        store: SQLiteWALStore,
        *,
        tuning_path: str | Path | None = None,
        sync_tuning: bool = False,
    ) -> None:
        self._store = store
        if sync_tuning:
            load_and_validate_tuning_config(tuning_path or _DEFAULT_TUNING_PATH, store)

    def sync_active_tuning(self, path: str | Path | None = None) -> dict[str, Any]:
        return load_and_validate_tuning_config(path or _DEFAULT_TUNING_PATH, self._store)

    def _active_policy(self) -> dict[str, Any]:
        columns, rows = self._store.query_readonly(
            "SELECT * FROM ods_tuning_config WHERE config_row_id = 1"
        )
        if not rows:
            raise ValueError("No active tuning policy exists in ods_tuning_config")
        row = rows[0]
        return {
            "minShadowDays": int(row["min_shadow_days"]),
            "maxShadowDays": int(row["max_shadow_days"]),
            "minShadowSamples": int(row["min_shadow_samples"]),
            "minPrecision": float(row["min_shadow_precision"]),
            "maxFalsePositiveRate": float(row["max_shadow_fp_rate"]),
            "demoteFalsePositiveRate": float(row["demote_fp_rate"]),
            "demoteZeroHitDays": int(row["demote_zero_hit_days"]),
        }

    def _readiness_row(self, *, trial_id: str | None, rule_id: str | None) -> dict[str, Any]:
        if trial_id is not None and rule_id is not None:
            sql = "SELECT * FROM v_ads_shadow_rule_readiness WHERE trial_id = ? AND rule_id = ?"
            params = (trial_id, rule_id)
        elif trial_id is not None:
            sql = "SELECT * FROM v_ads_shadow_rule_readiness WHERE trial_id = ?"
            params = (trial_id,)
        elif rule_id is not None:
            sql = "SELECT * FROM v_ads_shadow_rule_readiness WHERE rule_id = ? ORDER BY as_of_utc_ms DESC"
            params = (rule_id,)
        else:
            raise ValueError("trial_id or rule_id is required")
        _columns, rows = self._store.query_readonly(sql, params)
        if not rows:
            raise ValueError(f"No shadow readiness row found for trial_id={trial_id!r}, rule_id={rule_id!r}")
        if len(rows) > 1 and trial_id is None:
            raise ValueError(f"Multiple active shadow trials found for rule_id={rule_id!r}; specify trial_id")
        return dict(rows[0])

    @staticmethod
    def _assert_tier(tier: str, *, field: str) -> ExecutionTier:
        lowered = str(tier).strip().lower()
        if lowered in _HARD_GATE_NAMES:
            raise ValueError("Soft shadow rules can NEVER be promoted to a blocking HardConstraint")
        if lowered not in _ALLOWED_TIERS:
            raise ValueError(f"{field} must be one of {sorted(_ALLOWED_TIERS)}, got {tier!r}")
        return lowered  # type: ignore[return-value]

    @staticmethod
    def _number(row: Mapping[str, Any], *keys: str, default: float = 0.0) -> float:
        for key in keys:
            value = row.get(key)
            if value is not None:
                try:
                    return float(value)
                except (TypeError, ValueError):
                    continue
        return default

    def evaluate_shadow_trial(
        self,
        *,
        trial_id: str | None = None,
        rule_id: str | None = None,
        current_tier: str = "shadow_trial",
        requested_tier: str | None = None,
        desired_tier: str | None = None,
    ) -> ShadowTrialDecision:
        current = self._assert_tier(current_tier, field="current_tier")
        requested_raw = desired_tier if desired_tier is not None else requested_tier
        requested = self._assert_tier(requested_raw, field="requested_tier") if requested_raw is not None else None
        policy = self._active_policy()
        row = self._readiness_row(trial_id=trial_id, rule_id=rule_id)
        resolved_rule = str(row.get("rule_id") or rule_id or "")
        resolved_trial = str(row.get("trial_id") or trial_id or "")

        elapsed_calendar_days = self._number(
            row, "elapsed_calendar_days", "window_days", "shadow_days"
        )
        shadow_days = self._number(
            row, "shadow_days", "elapsed_calendar_days", "window_days"
        )
        sample_count = self._number(row, "would_block_count", "sample_count", "total_observations")
        tp = self._number(row, "tp_count", "true_positive_count")
        fp = self._number(row, "fp_count", "false_positive_count")
        labeled = tp + fp
        precision = self._number(row, "precision_rate", default=(tp / labeled if labeled else 0.0))
        fp_rate = self._number(row, "false_positive_rate", default=(fp / labeled if labeled else 0.0))
        rolling_tp = self._number(row, "rolling_tp_count")
        rolling_days = self._number(row, "rolling_observed_days")
        zero_hit_days = rolling_days if rolling_tp == 0 else 0.0
        missed_signal_count = self._number(row, "missed_signal_count", default=0.0)

        target: ExecutionTier = current
        action: Literal["promote", "demote", "keep"] = "keep"
        reasons: list[str] = []

        if current == "llm_advisory":
            target = "shadow_trial"
            action = "promote"
            reasons.append("initialized_shadow_trial")
        elif current == "shadow_trial":
            fp_breached = (
                labeled >= policy["minShadowSamples"]
                and fp_rate > policy["demoteFalsePositiveRate"]
            )
            zero_hit = zero_hit_days >= policy["demoteZeroHitDays"]
            promotion_ready = (
                missed_signal_count == 0
                and policy["minShadowDays"] <= shadow_days <= policy["maxShadowDays"]
                and sample_count >= policy["minShadowSamples"]
                and labeled >= policy["minShadowSamples"]
                and precision >= policy["minPrecision"]
                and fp_rate <= policy["maxFalsePositiveRate"]
                and not (elapsed_calendar_days > policy["maxShadowDays"])
            )
            if zero_hit:
                target, action = "llm_advisory", "demote"
                reasons.append("zero_hit_demotion_threshold")
            elif fp_breached:
                target, action = "llm_advisory", "demote"
                reasons.append("false_positive_ceiling")
            elif promotion_ready:
                target, action = "deterministic_advisory", "promote"
                reasons.append("all_shadow_graduation_thresholds_passed")
            elif elapsed_calendar_days >= policy["maxShadowDays"]:
                target, action = "llm_advisory", "demote"
                reasons.append("maximum_shadow_window_exceeded")
            else:
                reasons.append(
                    "missed_signal_blocks_promotion"
                    if missed_signal_count > 0
                    else str(row.get("shadow_status") or "insufficient_shadow_evidence")
                )
        else:  # deterministic_advisory
            if zero_hit_days >= policy["demoteZeroHitDays"]:
                target, action = "llm_advisory", "demote"
                reasons.append("zero_hit_demotion_threshold")
            elif (
                labeled >= policy["minShadowSamples"]
                and fp_rate > policy["demoteFalsePositiveRate"]
            ):
                target, action = "shadow_trial", "demote"
                reasons.append("false_positive_ceiling")
            else:
                reasons.append("deterministic_rule_remains_healthy")

        if requested is not None and requested != target:
            reasons.append(f"requested_tier_not_authorized:{requested}")
        metrics = {
            "elapsedCalendarDays": elapsed_calendar_days,
            "shadowDays": shadow_days,
            "windowDays": shadow_days,
            "sampleCount": sample_count,
            "labeledSamples": labeled,
            "precision": precision,
            "falsePositiveRate": fp_rate,
            "zeroHitDays": zero_hit_days,
            "missedSignalCount": missed_signal_count,
            "shadowStatus": row.get("shadow_status"),
            "policy": dict(policy),
        }
        return ShadowTrialDecision(
            rule_id=resolved_rule,
            trial_id=resolved_trial,
            from_tier=current,
            to_tier=target,
            action=action,
            reasons=tuple(reasons),
            metrics=metrics,
        )

    evaluate = evaluate_shadow_trial


ShadowTrialEvaluator = WarehouseShadowTrialEvaluator
