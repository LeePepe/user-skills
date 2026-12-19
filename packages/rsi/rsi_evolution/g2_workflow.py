"""Unified declarative G2 workflow engine."""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from rsi_control import PrivacyGuard
from rsi_control.scenario_config import LANDING_DIMENSIONS, ScenarioConfig, load_scenario_config
from .g1_cycle_slice import BranchRecoveryLedger, validate_tool_investigation


@dataclass(frozen=True)
class G2WorkflowEngine:
    scenario: ScenarioConfig
    privacy_guard: PrivacyGuard | None = None

    def _admit(self, inputs: Mapping[str, Any]) -> None:
        audit = (self.privacy_guard or PrivacyGuard()).audit_text(json.dumps(inputs, sort_keys=True))
        if not audit.ok:
            raise ValueError("scenario input rejected by RG-01 PrivacyGuard")
        baseline_ids = set(inputs.get("baseline_ids", ()))
        if baseline_ids & set(self.scenario.excluded_baseline_ids):
            raise ValueError("scenario input overlaps excluded baseline ids")
        dev = set(inputs.get("dev_task_families", ()))
        holdout = set(inputs.get("holdout_task_families", ()))
        if dev & holdout:
            raise ValueError("dev/holdout family overlap")

    @staticmethod
    def _matches(rule: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
        expected = rule.get("when", rule.get("match", {}))
        return isinstance(expected, Mapping) and all(record.get(k) == v for k, v in expected.items())

    def discover(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        self._admit(inputs)
        records = inputs.get("records", {})
        if not isinstance(records, Mapping):
            raise ValueError("inputs.records must be an object")
        tools: dict[str, dict[str, Any]] = {}
        findings: dict[str, dict[str, Any]] = {}
        for index, rule in enumerate(self.scenario.signal_extractors):
            tool = str(rule["tool_name"])
            source = records.get(rule["source"], [])
            if not isinstance(source, Sequence) or isinstance(source, (str, bytes)):
                raise ValueError(f"source {rule['source']} must be a list")
            matches = [dict(row) for row in source if isinstance(row, Mapping) and self._matches(rule, row)]
            invocation = validate_tool_investigation({
                "tool_name": tool, "selection_rationale": "declarative scenario extractor",
                "tool_version": "scenario-config-v1", "input_basis": rule["source"],
                "output_summary": f"{len(matches)} matching records", "contribution": rule["finding_key"],
                "execution_kind": "deterministic_execution",
                "cost": {"monetary_cost_usd": 0.0, "cost_status": "verified_zero_local_deterministic"},
            })
            tools.setdefault(tool, {"tool": tool, "investigation": invocation, "matches": 0})["matches"] += len(matches)
            if matches:
                key = str(rule["finding_key"])
                item = findings.setdefault(key, {
                    "finding_key": key, "landing_dimension": rule["landing_dimension"],
                    "compute_tier": rule["compute_tier"], "title": rule.get("title", key),
                    "proposed_intervention": rule.get("proposed_intervention", "Review declarative evidence"),
                    "independent_families": set(), "tools": set(), "records": [],
                })
                item["tools"].add(tool)
                item["records"].extend(matches)
                for row in matches:
                    family = row.get("task_family", row.get("family"))
                    if family is not None: item["independent_families"].add(str(family))
        admitted, parked = [], []
        for item in findings.values():
            item["independent_family_count"] = len(item["independent_families"])
            item["tool_count"] = len(item["tools"])
            item.pop("independent_families")
            item["tools"] = sorted(item["tools"])
            if item["tool_count"] >= self.scenario.required_discovery_tool_count and item["independent_family_count"] >= self.scenario.min_independent_families:
                admitted.append(item)
            else:
                parked.append({**item, "status": "evidence_supplement"})
        return {"scenario_id": self.scenario.scenario_id, "tools": list(tools.values()), "admitted": admitted, "parked": parked}

    def validate_candidate(self, candidate: Mapping[str, Any]) -> dict[str, Any]:
        """Apply immutable rubric gates before a hypothesis can be scheduled."""
        if candidate.get("landing_dimension") == "eval_judge_config":
            if candidate.get("target_round_id") == self.scenario.active_round_id:
                raise ValueError("vetoed_by_hard_gate: current-round rubric mutation")
            if candidate.get("independent_historical_counterexample_verified") is not True:
                raise ValueError("vetoed_by_hard_gate: missing historical counterexample")
        return dict(candidate)

    def plan_hypothesis_waves(self, candidates: Sequence[Mapping[str, Any]]) -> list[list[dict[str, Any]]]:
        return self.plan_waves(candidates)

    def plan_waves(self, candidates: Sequence[Mapping[str, Any]]) -> list[list[dict[str, Any]]]:
        waves: list[list[dict[str, Any]]] = []
        for candidate in candidates:
            paths = set(candidate.get("owned_paths", ()))
            for wave in waves:
                occupied = {p for item in wave for p in item.get("owned_paths", ())}
                if not paths & occupied:
                    wave.append(dict(candidate)); break
            else: waves.append([dict(candidate)])
        return waves

    def recover(self, ledger: BranchRecoveryLedger, **kwargs: Any) -> dict[str, Any] | None:
        return ledger.recover(**kwargs)

    def build_g2_separate_ledger(self, *, offline_effective: bool, replay_kind: str, realized_benefit: str = "pending_verification", cost: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if replay_kind not in {"real_holdout_ab", "deterministic_holdout_ab", "mixed_replay_not_live_lift"}:
            raise ValueError("invalid replay_kind")
        if replay_kind == "mixed_replay_not_live_lift" and offline_effective:
            raise ValueError("mixed replay cannot claim empirical live lift")
        return {"pr_status": "NONE", "merged": False, "deployed": False, "live_exposure_samples": 0,
                "live_exposure_status": "pending_verification", "offline_effective": bool(offline_effective),
                "replay_kind": replay_kind, "realized_benefit": realized_benefit,
                "cost": dict(cost or {"monetary_cost_usd": None, "cost_status": "unknown_unit_price_not_zero"})}

    def run(self, inputs: Mapping[str, Any], recovery_ledger: Path | None = None) -> dict[str, Any]:
        result = self.discover(inputs)
        if recovery_ledger:
            ledger = BranchRecoveryLedger(recovery_ledger)
            for item in result["parked"]:
                ledger.persist({"candidate_id": item["finding_key"], "branch_id": "discovery", "stage": "problem_authenticity", "status": item["status"], "evidence_fingerprint": hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()})
        result["waves"] = self.plan_waves(result["admitted"])
        result["ledger"] = self.build_g2_separate_ledger(offline_effective=False, replay_kind="deterministic_holdout_ab")
        return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run-scenario")
    run.add_argument("--scenario", type=Path, required=True); run.add_argument("--inputs", type=Path, required=True); run.add_argument("--out", type=Path, required=True); run.add_argument("--recovery-ledger", type=Path)
    args = parser.parse_args(argv)
    if args.command == "run-scenario":
        result = G2WorkflowEngine(load_scenario_config(args.scenario)).run(json.loads(args.inputs.read_text(encoding="utf-8")), args.recovery_ledger)
        args.out.write_text(json.dumps(result, indent=2, sort_keys=True, default=list) + "\n", encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
