"""Deterministic T0 outcome comparison and zero-hint prose ablation advice."""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path

VERDICTS = ("VERIFIED_EFFECTIVE", "UPGRADE_TO_SCRIPT", "PRUNE_REDUNDANT_PRIOR", "INCONCLUSIVE_OBSERVE")
_BASELINE = [
    {"rule_id": "case-grounding", "skill": "skill-retro", "recurrence_rate_before": 0.4,
     "recurrence_rate_after": 0.1, "pass_rate_before": 0.6, "pass_rate_after": 0.9, "hit_count_30d": 4},
    {"rule_id": "static-guard", "skill": "skill-retro", "recurrence_rate_before": 0.2,
     "recurrence_rate_after": 0.2, "pass_rate_before": 0.8, "pass_rate_after": 0.8, "hit_count_30d": 3},
    {"rule_id": "generic-prior", "skill": "skill-retro", "recurrence_rate_before": 0.1,
     "recurrence_rate_after": 0, "pass_rate_before": 0.9, "pass_rate_after": 1,
     "hit_count_30d": 0, "base_model_blind_pass": True, "is_prose_prior": True},
]


def _load_rules(value: str | None) -> list[dict]:
    if value is None:
        return _BASELINE
    raw = value.strip()
    if raw.startswith(("[", "{")):
        payload = json.loads(raw)
    else:
        payload = json.loads(Path(raw).expanduser().read_text(encoding="utf-8"))
    rules = payload.get("rules") if isinstance(payload, dict) else payload
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ValueError("watermark-json must be an array of rules or an object containing rules")
    return rules


def _rate(rule: dict, key: str) -> float:
    value = rule.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"{key} must be a finite rate between 0 and 1")
    return value


def effectiveness_audit(watermark_json: str | None = None) -> dict:
    results = []
    for rule in _load_rules(watermark_json):
        for key in ("rule_id", "skill"):
            if not isinstance(rule.get(key), str) or not rule[key].strip():
                raise ValueError(f"each rule requires a non-empty {key}")
        metrics = {key: _rate(rule, key) for key in (
            "recurrence_rate_before", "recurrence_rate_after", "pass_rate_before", "pass_rate_after")}
        hits = rule.get("hit_count_30d")
        if isinstance(hits, bool) or not isinstance(hits, int) or hits < 0:
            raise ValueError("hit_count_30d must be a non-negative integer")
        for key in ("base_model_blind_pass", "is_prose_prior"):
            if not isinstance(rule.get(key, False), bool):
                raise ValueError(f"{key} must be boolean")
        before, after = metrics["recurrence_rate_before"], metrics["recurrence_rate_after"]
        if rule.get("base_model_blind_pass", False) or (hits == 0 and after == 0 and rule.get("is_prose_prior", False)):
            verdict = "PRUNE_REDUNDANT_PRIOR"
            reason = ("Zero-Hint Blind Critique already passes without the rule" if rule.get("base_model_blind_pass")
                      else "Prose prior has zero 30-day hits and zero post-T0 recurrence")
            action = "Ablate/delete the redundant Skill prose prior to save context tokens; replay the blind case."
        elif after >= before and after > 0:
            verdict = "UPGRADE_TO_SCRIPT"
            reason = "Post-T0 recurrence did not decrease; prose did not prevent the error"
            action = "Replace prose enforcement with a <10ms deterministic Python gate and counter-case replay."
        elif after < before and (hits > 0 or metrics["pass_rate_after"] >= metrics["pass_rate_before"]):
            verdict = "VERIFIED_EFFECTIVE"
            reason = "Post-T0 recurrence fell with observed hits or maintained/improved pass rate"
            action = "Keep the rule and continue measuring the next post-T0 window."
        else:
            verdict = "INCONCLUSIVE_OBSERVE"
            reason = "No decisive outcome delta; evidence does not meet keep, upgrade, or prune criteria"
            action = "Observe another comparable window; do not prune or claim efficacy yet."
        results.append({"rule_id": rule["rule_id"], "skill": rule["skill"], "t0": rule.get("t0"),
                        **metrics, "hit_count_30d": hits,
                        "base_model_blind_pass": rule.get("base_model_blind_pass", False),
                        "is_prose_prior": rule.get("is_prose_prior", False),
                        "verdict": verdict, "reason": reason, "recommended_action": action})
    counts = Counter(result["verdict"] for result in results)
    return {"ok": True, "subcommand": "effectiveness-audit", "total_rules": len(results),
            "source": "representative_baseline" if watermark_json is None else "provided_rules",
            "verdict_counts": {key: counts[key] for key in VERDICTS}, "results": results}
