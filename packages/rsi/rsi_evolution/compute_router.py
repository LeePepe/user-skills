"""Four-tier RSI compute routing driven by canonical tuning configuration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

_DEFAULT_TUNING = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"

_TIER_KEYS = {
    "tier0_deterministic": "L1_deterministic",
    "tier1_jev_fast": "L15_jev",
    "tier2_fast_semantic": "L2_fast_semantic",
    "tier3_frontier_review": "L3_frontier_review",
}


class ComputeTierRouter:
    """Reserve high effort for justified grey-zone, architecture, and high-risk work."""

    def __init__(self, tuning_path: str | Path | None = None) -> None:
        path = Path(tuning_path) if tuning_path is not None else _DEFAULT_TUNING
        document = json.loads(path.read_text(encoding="utf-8"))
        routing = document.get("modelTierRouting")
        if not isinstance(routing, Mapping):
            raise ValueError("tuning.json is missing modelTierRouting")
        self._config = {name: dict(value) for name, value in routing.items() if isinstance(value, Mapping)}
        if set(self._config) != set(_TIER_KEYS.values()):
            raise ValueError("modelTierRouting must define the canonical four tiers")

    @staticmethod
    def _normalized(task_role: str) -> str:
        if not isinstance(task_role, str) or not task_role.strip():
            raise ValueError("task_role must be a non-empty string")
        return task_role.strip().lower().replace("-", "_").replace(" ", "_")

    def route(
        self,
        task_role: str,
        *,
        grey_zone: bool = False,
        architectural_review: bool = False,
        high_risk_pr: bool = False,
        effort: str | None = None,
    ) -> dict[str, Any]:
        role = self._normalized(task_role)
        if any(type(flag) is not bool for flag in (grey_zone, architectural_review, high_risk_pr)):
            raise TypeError("routing escalation flags must be exact bool values")
        if grey_zone or architectural_review or high_risk_pr or any(
            token in role for token in ("grey_zone", "architecture_review", "architectural_review", "high_risk_pr", "frontier_review")
        ):
            tier = "tier3_frontier_review"
        elif any(token in role for token in ("jev", "taste", "triage", "classification", "routine")):
            tier = "tier1_jev_fast"
        elif any(token in role for token in ("sql", "schema", "precheck", "lint", "cache", "deterministic")):
            tier = "tier0_deterministic"
        else:
            tier = "tier2_fast_semantic"
        config_key = _TIER_KEYS[tier]
        config = dict(self._config[config_key])
        if config.get("enabled") is not True:
            raise RuntimeError(f"configured tier {tier!r} is disabled")
        if tier == "tier0_deterministic":
            config.update({"token_budget": 0, "maxTokens": 0, "latency_target": "<10ms", "effort": "none"})
        elif tier == "tier1_jev_fast":
            config.update({"effort": "fast", "latency_target": "0.3-1.5s"})
        elif tier == "tier2_fast_semantic":
            requested = str(effort or config.get("reasoningLevel") or "low").lower()
            if requested not in ("low", "medium"):
                requested = "low"
            config["reasoningLevel"] = requested
            config["effort"] = requested
        elif tier == "tier3_frontier_review":
            config["reasoningLevel"] = "high"
            config["effort"] = "high"
        return {"tier": tier, "role": role, **config}

    route_for_role = route
    resolve = route


__all__ = ["ComputeTierRouter"]
