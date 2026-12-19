"""Declarative configuration for the RSI v4 G2 scenario engine."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping

LANDING_DIMENSIONS = (
    "skill", "orchestration_policy", "role_model_routing", "context_handoff_memory",
    "tool_aci_guard", "eval_judge_config", "project_scenario_config",
)
COMPUTE_TIERS = (
    "tier0_deterministic", "tier1_jev_fast", "tier2_fast_semantic", "tier3_frontier_review",
)


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True)
class ScenarioConfig:
    scenario_id: str
    display_name: str
    active_round_id: str
    min_independent_families: int
    required_discovery_tool_count: int
    compute_tiers: tuple[str, ...]
    signal_extractors: tuple[Mapping[str, Any], ...]
    excluded_baseline_ids: tuple[str, ...]
    privacy_require_rg01: bool
    transfer_metadata: Mapping[str, Any]

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "ScenarioConfig":
        for key in ("scenario_id", "display_name", "active_round_id"):
            _required_text(raw.get(key), key)
        families = raw.get("min_independent_families")
        tools = raw.get("required_discovery_tool_count")
        if type(families) is not int or families < 2:
            raise ValueError("min_independent_families must be an integer >= 2")
        if type(tools) is not int or tools < 2:
            raise ValueError("required_discovery_tool_count must be an integer >= 2")
        tiers = tuple(raw.get("compute_tiers", ()))
        if not tiers or any(t not in COMPUTE_TIERS for t in tiers):
            raise ValueError("compute_tiers must contain known compute tiers")
        extractors = raw.get("signal_extractors")
        if not isinstance(extractors, list) or not extractors:
            raise ValueError("signal_extractors must be a non-empty list")
        for index, extractor in enumerate(extractors):
            if not isinstance(extractor, Mapping):
                raise ValueError(f"signal_extractors[{index}] must be an object")
            _required_text(extractor.get("tool_name"), "tool_name")
            _required_text(extractor.get("source"), "source")
            _required_text(extractor.get("finding_key"), "finding_key")
            if "owned_paths" in extractor:
                owned_paths = extractor["owned_paths"]
                if (not isinstance(owned_paths, (list, tuple)) or isinstance(owned_paths, (str, bytes))
                        or any(not isinstance(path, str) or not path.strip() for path in owned_paths)):
                    raise ValueError("owned_paths must be a list or tuple of non-empty strings")
            if extractor.get("landing_dimension") not in LANDING_DIMENSIONS:
                raise ValueError("signal extractor has an invalid landing_dimension")
            if extractor.get("compute_tier") not in COMPUTE_TIERS:
                raise ValueError("signal extractor has an invalid compute_tier")
        if raw.get("privacy_require_rg01") is not True:
            raise ValueError("privacy_require_rg01 must be true")
        transfer = raw.get("transfer_metadata")
        if not isinstance(transfer, Mapping):
            raise ValueError("transfer_metadata must be an object")
        for key in ("config_changes", "extra_cost", "non_reusable_parts"):
            if key not in transfer:
                raise ValueError(f"transfer_metadata missing {key}")
        return cls(
            scenario_id=raw["scenario_id"], display_name=raw["display_name"],
            active_round_id=raw["active_round_id"], min_independent_families=families,
            required_discovery_tool_count=tools, compute_tiers=tiers,
            signal_extractors=tuple(dict(e) for e in extractors),
            excluded_baseline_ids=tuple(raw.get("excluded_baseline_ids", ())),
            privacy_require_rg01=True, transfer_metadata=dict(transfer),
        )


def load_scenario_config(path: Path) -> ScenarioConfig:
    with Path(path).open(encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, Mapping):
        raise ValueError("scenario config root must be an object")
    return ScenarioConfig.from_mapping(raw)
