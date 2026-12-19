"""Unified declarative G2 workflow engine."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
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
        if not isinstance(expected, Mapping):
            return False
        for key, value in expected.items():
            actual = record.get(key)
            if isinstance(value, Mapping):
                if "gte" in value and not (isinstance(actual, (int, float)) and not isinstance(actual, bool) and actual >= value["gte"]):
                    return False
                if "in" in value and actual not in value["in"]:
                    return False
                if not any(k in value for k in ("gte", "in")):
                    return False
            elif actual != value:
                return False
        return True

    def discover(self, inputs: Mapping[str, Any], *, require_recorded_invocations: bool = False) -> dict[str, Any]:
        self._admit(inputs)
        records = inputs.get("records", inputs)
        if not isinstance(records, Mapping):
            raise ValueError("inputs.records must be an object")
        raw_invocations = inputs.get("tool_invocations")
        require = require_recorded_invocations or inputs.get("require_recorded_invocations") is True
        if require and raw_invocations is None:
            raise ValueError("tool_invocations are required")
        inv_by_tool: dict[str, dict[str, Any]] = {}
        if raw_invocations is not None:
            values = raw_invocations.values() if isinstance(raw_invocations, Mapping) else raw_invocations
            if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                values = list(values)
            for raw in values:
                if not isinstance(raw, Mapping):
                    raise ValueError("tool_invocations must contain objects")
                inv = validate_tool_investigation(raw)
                if type(inv.get("exit_code", 0)) is not int or inv.get("exit_code", 0) != 0:
                    raise ValueError("tool invocation must complete successfully")
                if require and (not isinstance(inv.get("output_artifact_ref"), str) or not inv["output_artifact_ref"] or not isinstance(inv.get("output_sha256"), str) or not re.fullmatch(r"[0-9a-fA-F]{64}", inv["output_sha256"])):
                    raise ValueError("recorded tool invocation requires artifact ref and sha256")
                inv_by_tool[str(inv["tool_name"])] = dict(inv)
        tools: dict[str, dict[str, Any]] = {}
        findings: dict[str, dict[str, Any]] = {}
        for rule in self.scenario.signal_extractors:
            tool = str(rule["tool_name"])
            source = records.get(rule["source"], [])
            if not isinstance(source, Sequence) or isinstance(source, (str, bytes)):
                raise ValueError(f"source {rule['source']} must be a list")
            if raw_invocations is not None and source and tool not in inv_by_tool:
                raise ValueError(f"missing completed tool invocation: {tool}")
            matches = [dict(row) for row in source if isinstance(row, Mapping) and self._matches(rule, row)]
            if not source:
                continue
            invocation = inv_by_tool.get(tool)
            if invocation is None:
                invocation = validate_tool_investigation({"tool_name": tool, "selection_rationale": "declarative scenario extractor", "tool_version": "scenario-config-v1", "input_basis": rule["source"], "output_summary": f"{len(matches)} matching records", "contribution": rule["finding_key"], "execution_kind": "deterministic_execution", "cost": {"monetary_cost_usd": 0.0, "cost_status": "verified_zero_local_deterministic"}})
            tools.setdefault(tool, {"tool": tool, "investigation": invocation, "matches": 0})["matches"] += len(matches)
            if matches:
                key = str(rule["finding_key"])
                item = findings.setdefault(key, {"finding_key": key, "landing_dimension": rule["landing_dimension"], "compute_tier": rule["compute_tier"], "title": rule.get("title", key), "proposed_intervention": rule.get("proposed_intervention", "Review declarative evidence"), "independent_families": set(), "tools": set(), "records": []})
                item["tools"].add(tool)
                for owned_path in rule.get("owned_paths", ()):
                    normalized = os.path.normpath(owned_path)
                    if normalized not in item.setdefault("owned_paths", []): item["owned_paths"].append(normalized)
                item["records"].extend(matches)
                for row in matches:
                    family = row.get("family_id") or row.get("task_family") or row.get("family")
                    if family is not None: item["independent_families"].add(str(family))
        if len(tools) < self.scenario.required_discovery_tool_count:
            raise ValueError("insufficient distinct discovery tools")
        admitted, parked = [], []
        for item in findings.values():
            item["independent_family_count"] = len(item["independent_families"]); item["tool_count"] = len(item["tools"]); item.pop("independent_families"); item["tools"] = sorted(item["tools"])
            (admitted if item["independent_family_count"] >= self.scenario.min_independent_families else parked).append(item if item["independent_family_count"] >= self.scenario.min_independent_families else {**item, "status": "evidence_supplement"})
        result = {"scenario_id": self.scenario.scenario_id, "tools": list(tools.values()), "admitted": admitted, "parked": parked}
        if raw_invocations is not None: result["recorded_tool_invocations"] = [inv_by_tool[t] for t in sorted(inv_by_tool)]
        return result

    def execute_discovery_tools(self, tool_specs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        records: dict[str, list[Any]] = {}
        invocations = []
        for spec in tool_specs:
            started = time.monotonic(); command = spec.get("command")
            if not isinstance(spec.get("tool_name"), str) or not isinstance(command, list) or not all(isinstance(x, str) for x in command): raise ValueError("invalid tool spec")
            timeout = spec.get("timeout_sec", 60.0)
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0: raise ValueError("timeout_sec must be a positive finite number")
            try:
                completed = subprocess.run(command, cwd=spec.get("cwd"), env=({**os.environ, **spec["env"]} if isinstance(spec.get("env"), Mapping) else None), capture_output=True, text=True, check=False, timeout=float(timeout))
            except subprocess.TimeoutExpired as exc: raise RuntimeError(f"discovery tool timed out: {spec['tool_name']}") from exc
            if completed.returncode != 0: raise RuntimeError(f"discovery tool failed: {spec['tool_name']}")
            artifact = Path(str(spec["output_artifact_path"]))
            if spec.get("stdout_to_artifact"): artifact.write_text(completed.stdout, encoding="utf-8")
            if not artifact.is_file(): raise RuntimeError(f"missing discovery artifact: {artifact}")
            data = json.loads(artifact.read_text(encoding="utf-8")); wall = int((time.monotonic() - started) * 1000)
            for source, key in spec.get("records_from_json_key", {}).items():
                value = data
                for part in str(key).split("."): value = value[part]
                if not isinstance(value, list): raise ValueError("records mapping must resolve to a list")
                records[source] = value
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            invocations.append({"tool_name": spec["tool_name"], "selection_rationale": spec["selection_rationale"], "tool_version": spec["tool_version"], "input_basis": spec["input_basis"], "output_summary": spec["contribution"], "contribution": spec["contribution"], "execution_kind": "deterministic_execution", "cost": {"monetary_cost_usd": 0.0, "cost_status": "verified_zero_local_deterministic", "wall_clock_ms": wall}, "exit_code": 0, "wall_clock_ms": wall, "output_artifact_ref": spec["output_artifact_ref"], "output_sha256": digest})
        return {"records": records, "tool_invocations": invocations}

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
        normalized: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        for index, raw in enumerate(candidates):
            candidate = self.validate_candidate(raw)
            cid = str(candidate.get("candidate_id") or candidate.get("finding_key") or candidate.get("id") or f"cand-{index}")
            if not cid.strip() or cid in by_id:
                raise ValueError(f"duplicate candidate id: {cid}")
            candidate["candidate_id"] = cid
            candidate["depends_on"] = [str(dep) for dep in candidate.get("depends_on", ())]
            normalized.append(candidate)
            by_id[cid] = candidate
        for candidate in normalized:
            for dep in candidate["depends_on"]:
                if dep not in by_id:
                    raise ValueError(f"unknown dependency: {dep}")
        def overlap(left: str, right: str) -> bool:
            a, b = Path(os.path.normpath(left)), Path(os.path.normpath(right))
            if str(a) == os.sep or str(b) == os.sep:
                return str(a) == str(b)
            return a == b or a.is_relative_to(b) or b.is_relative_to(a)
        remaining = list(normalized)
        completed_ids: set[str] = set()
        waves: list[list[dict[str, Any]]] = []
        while remaining:
            ready = [c for c in remaining if set(c["depends_on"]) <= completed_ids]
            if not ready:
                raise ValueError("dependency cycle")
            wave: list[dict[str, Any]] = []
            occupied: list[str] = []
            for candidate in ready:
                paths = candidate.get("owned_paths", ())
                if not any(overlap(path, other) for path in paths for other in occupied):
                    wave.append(candidate)
                    occupied.extend(paths)
            if not wave:
                raise ValueError("dependency cycle")
            waves.append(wave)
            scheduled = {c["candidate_id"] for c in wave}
            completed_ids.update(scheduled)
            remaining = [c for c in remaining if c["candidate_id"] not in scheduled]
        return waves

    def recover(self, ledger: BranchRecoveryLedger, **kwargs: Any) -> dict[str, Any] | None:
        return ledger.recover(**kwargs)

    def build_g2_separate_ledger(self, *, offline_effective: bool, replay_kind: str, pr_status: str = "NONE", merged: bool = False, deployed: bool = False, live_exposure_samples: int = 0, realized_benefit: str = "pending_verification", cost: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if replay_kind not in {"discovery_only_no_ab", "real_holdout_ab", "deterministic_holdout_ab", "mixed_replay_not_live_lift"}:
            raise ValueError("invalid replay_kind")
        if replay_kind in {"discovery_only_no_ab", "mixed_replay_not_live_lift"} and offline_effective:
            raise ValueError("replay kind cannot claim offline effectiveness")
        if pr_status == "OPEN" and merged:
            raise ValueError("G2 hold policy forbids merge while PR is open")
        if live_exposure_samples > 0 and not deployed:
            raise ValueError("undeployed ledger cannot contain live exposure samples")
        chosen_cost = dict(cost or {"monetary_cost_usd": None, "cost_status": "unknown_unit_price_not_zero"})
        if chosen_cost.get("monetary_cost_usd") == 0 and "unknown" in str(chosen_cost.get("cost_status", "")):
            raise ValueError("unknown cost cannot be recorded as zero")
        return {"pr_status": pr_status, "merged": bool(merged), "deployed": bool(deployed), "live_exposure_samples": live_exposure_samples,
                "live_exposure_status": "observed" if live_exposure_samples else "pending_verification", "offline_effective": bool(offline_effective),
                "replay_kind": replay_kind, "realized_benefit": realized_benefit, "cost": chosen_cost}

    def run(self, inputs: Mapping[str, Any], recovery_ledger: Path | None = None, *, require_recorded_invocations: bool = False) -> dict[str, Any]:
        result = self.discover(inputs, require_recorded_invocations=require_recorded_invocations)
        if recovery_ledger:
            ledger = BranchRecoveryLedger(recovery_ledger)
            for item in result["parked"]:
                ledger.persist({"candidate_id": item["finding_key"], "branch_id": "discovery", "stage": "problem_authenticity", "status": item["status"], "evidence_fingerprint": hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()})
        result["waves"] = self.plan_waves(result["admitted"])
        result["ledger"] = self.build_g2_separate_ledger(offline_effective=False, replay_kind="discovery_only_no_ab")
        return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run-scenario")
    run.add_argument("--scenario", type=Path, required=True); run.add_argument("--inputs", type=Path, required=True); run.add_argument("--out", type=Path, required=True); run.add_argument("--recovery-ledger", type=Path)
    run.add_argument("--tool-specs", type=Path); run.add_argument("--require-recorded-invocations", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "run-scenario":
        inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
        if args.tool_specs:
            extracted = G2WorkflowEngine(load_scenario_config(args.scenario)).execute_discovery_tools(json.loads(args.tool_specs.read_text(encoding="utf-8")))
            merged_records = dict(inputs.get("records", {}))
            merged_records.update(extracted["records"])
            inputs.update({"records": merged_records, "tool_invocations": extracted["tool_invocations"]})
            args.require_recorded_invocations = True
        result = G2WorkflowEngine(load_scenario_config(args.scenario)).run(inputs, args.recovery_ledger, require_recorded_invocations=args.require_recorded_invocations)
        payload = (json.dumps(result, indent=2, sort_keys=True, default=list) + "\n").encode("utf-8")
        fd, temporary = tempfile.mkstemp(prefix=f".{args.out.name}.", dir=str(args.out.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, args.out)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
