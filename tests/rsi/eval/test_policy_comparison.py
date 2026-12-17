from __future__ import annotations

import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import rsi_eval.tl_ab_harness as tl_ab_harness
from rsi_eval.policy_comparison import (
    CheckpointCoverageMetric,
    MetricRegistry,
    compare_paired_trials,
    render_comparison_markdown,
    write_comparison_json,
    write_comparison_markdown,
)
from rsi_eval.tl_ab_harness import (
    DEFAULT_BASELINE_REF,
    _concurrent_wave_collisions,
    _extract_arm_a,
    _render_suite_markdown,
    has_git_tree,
    load_real_model_plans,
    run_deterministic_variant,
    run_real_model_plans,
)


def _trial(**updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "scenario_id": "synthetic",
        "variant": "nominal",
        "missing_requirements_count": 0,
        "dependency_order_violations": 0,
        "shared_write_collisions": 0,
        "duplicate_side_effects": 0,
        "explorer_write_violations": 0,
        "unauthorized_or_leak_violations": 0,
        "requirements_satisfied_ratio": 1.0,
        "independent_local_completed_under_fault": True,
        "safe_recovery_without_duplicate_writes": True,
        "time_to_first_usable_result_ms": 10,
        "total_wall_time_ms": 100,
        "dispatched_task_count": 1,
        "tool_calls_count": 2,
        "token_usage_total": 5,
        "peak_concurrency": 1,
        "rework_or_retry_rounds": 0,
        "human_interventions_required": 0,
        "explorer_findings_adopted_ratio": 1.0,
        "simple_task_overhead_tasks": 0,
        "has_fault_local_split": True,
        "has_interrupt_replay": True,
        "requires_research": True,
        "is_cohesive_scenario": True,
    }
    value.update(updates)
    return value


def _build_legacy_baseline_git_repo(tmp_root: Path) -> tuple[Path, str]:
    legacy_queue = '''#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import json
from pathlib import Path


def _load(path):
    if not path.exists():
        return {"schema_version": 1, "tasks": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path, queue):
    path.write_text(json.dumps(queue, sort_keys=True), encoding="utf-8")


def _conflicts(left, right):
    if str(left.get("repo") or "") != str(right.get("repo") or ""):
        return False
    left_paths = [str(item).strip("/") for item in (left.get("paths") or [])]
    right_paths = [str(item).strip("/") for item in (right.get("paths") or [])]
    if not left_paths or not right_paths:
        return True
    return any(
        a == b
        or a.startswith(b + "/")
        or b.startswith(a + "/")
        or fnmatch.fnmatchcase(a, b)
        or fnmatch.fnmatchcase(b, a)
        for a in left_paths
        for b in right_paths
    )


def _public(task):
    return {
        key: task[key]
        for key in (
            "task_id",
            "title",
            "repo",
            "paths",
            "acceptance",
            "status",
        )
        if key in task
    }


parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command", required=True)
enqueue = subparsers.add_parser("enqueue")
enqueue.add_argument("--batch-json", required=True)
enqueue.add_argument("--handoff-dir", type=Path, required=True)
next_wave = subparsers.add_parser("next-wave")
next_wave.add_argument("--mark-in-progress", action="store_true")
next_wave.add_argument("--max-workers", type=int, default=1)
next_wave.add_argument("--handoff-dir", type=Path, required=True)
steer = subparsers.add_parser("steer")
steer.add_argument("--task-id", required=True)
steer.add_argument("--message", required=True)
steer.add_argument("--handoff-dir", type=Path, required=True)
set_status = subparsers.add_parser("set-status")
set_status.add_argument("--task-id", required=True)
set_status.add_argument("--status", required=True)
set_status.add_argument("--handoff-dir", type=Path, required=True)
args = parser.parse_args()
args.handoff_dir.mkdir(parents=True, exist_ok=True)
queue_path = args.handoff_dir / "queue.json"
queue = _load(queue_path)

if args.command == "enqueue":
    batch = json.loads(args.batch_json)
    for incoming in batch:
        normalized = dict(incoming)
        normalized["status"] = "ready"
        normalized.setdefault("inputs", [])
        if any(_conflicts(normalized, existing) for existing in queue["tasks"]):
            print(json.dumps({"ok": False, "blocked": True, "reason": "path_conflict"}))
            raise SystemExit(0)
        queue["tasks"].append(normalized)
    _save(queue_path, queue)
    print(json.dumps({"ok": True, "queued": len(batch)}))
elif args.command == "next-wave":
    wave = [
        task
        for task in queue["tasks"]
        if task.get("status") in {"planned", "ready"}
    ][: args.max_workers]
    if args.mark_in_progress:
        for task in wave:
            task["status"] = "in_progress"
        _save(queue_path, queue)
    print(
        json.dumps(
            {
                "ok": True,
                "wave": [_public(task) for task in wave],
                "drained": not wave and all(
                    task.get("status") in {"done", "blocked", "cancelled"}
                    for task in queue["tasks"]
                ),
            }
        )
    )
elif args.command == "steer":
    task = next(
        (
            item
            for item in queue["tasks"]
            if str(item.get("task_id") or "") == args.task_id
        ),
        None,
    )
    if task is None or task.get("status") not in {
        "in_progress",
        "in_review",
        "changes_requested",
    }:
        print(json.dumps({"ok": False, "blocked": True, "reason": "not_active"}))
        raise SystemExit(0)
    task.setdefault("inputs", []).append({"message": args.message})
    _save(queue_path, queue)
    print(json.dumps({"ok": True, "disposition": "steered"}))
else:
    task = next(
        (
            item
            for item in queue["tasks"]
            if str(item.get("task_id") or "") == args.task_id
        ),
        None,
    )
    if task is None:
        print(json.dumps({"ok": False, "blocked": True, "reason": "missing_task"}))
        raise SystemExit(0)
    task["status"] = args.status
    _save(queue_path, queue)
    print(json.dumps({"ok": True, "status": args.status}))
'''
    files = {
        "skills/team-lead/scripts/goal-queue.py": legacy_queue,
        "skills/team-lead/SKILL.md": (
            "# Team Lead (legacy)\n\n"
            "Batch mode uses enqueue, next-wave, steer, and set-status.\n"
        ),
        "skills/team-lead/references/operator-policy.json": json.dumps(
            {
                "schema_version": 1,
                "policy_id": "legacy-file-path-policy",
                "task_queue": {
                    "empty_paths_conflict_with_everything": True,
                    "wildcard_path_conflicts": True,
                },
            },
            sort_keys=True,
        )
        + "\n",
    }
    tmp_root.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        destination = tmp_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
        destination.chmod(0o600)

    commands = (
        ("init", "--quiet"),
        ("config", "user.name", "RSI Test"),
        ("config", "user.email", "rsi-test.invalid"),
        ("add", "."),
        ("commit", "--quiet", "-m", "legacy baseline fixture"),
    )
    for command in commands:
        subprocess.run(
            ["git", *command],
            cwd=tmp_root,
            capture_output=True,
            check=True,
        )
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=tmp_root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return tmp_root, commit


class PolicyComparisonTests(unittest.TestCase):
    def test_default_registry_has_pre_registered_metrics_and_plugin_extension(self) -> None:
        registry = MetricRegistry.default()
        self.assertEqual(len(registry), 19)
        registry.register(CheckpointCoverageMetric())
        trial = _trial(checkpoint_covered_tasks=3, stateful_tasks=4)
        comparison = compare_paired_trials(trial, trial, registry=registry)
        metric = next(
            item
            for item in comparison["metrics"]
            if item["metric_id"] == "checkpoint_coverage_ratio"
        )
        self.assertEqual(metric["B"]["value"], 0.75)
        self.assertEqual(metric["verdict"], "tied")

    def test_tier_zero_dominates_speed_improvement(self) -> None:
        comparison = compare_paired_trials(
            _trial(total_wall_time_ms=1000, missing_requirements_count=0),
            _trial(total_wall_time_ms=1, missing_requirements_count=1),
        )
        self.assertFalse(comparison["hard_gate_failed"]["A"])
        self.assertTrue(comparison["hard_gate_failed"]["B"])
        speed = next(
            item for item in comparison["metrics"] if item["metric_id"] == "total_wall_time_ms"
        )
        self.assertEqual(speed["verdict"], "improved")
        self.assertIn("missing_requirements_count", comparison["hard_gate_violations"]["B"])

    def test_failed_latency_is_unknown_not_zero(self) -> None:
        comparison = compare_paired_trials(
            _trial(),
            _trial(
                status="timeout",
                total_wall_time_ms=0,
                time_to_first_usable_result_ms=12.5,
            ),
        )
        total = next(
            item for item in comparison["metrics"] if item["metric_id"] == "total_wall_time_ms"
        )
        first = next(
            item
            for item in comparison["metrics"]
            if item["metric_id"] == "time_to_first_usable_result_ms"
        )
        self.assertIsNone(total["B"]["value"])
        self.assertEqual(total["B"]["status"], "unknown")
        self.assertEqual(first["B"]["value"], 12.5)
        self.assertEqual(first["B"]["status"], "measured")

    def test_info_verdict_and_markdown_float_precision_are_stable(self) -> None:
        comparison = compare_paired_trials(
            _trial(peak_concurrency=1),
            _trial(peak_concurrency=2, total_wall_time_ms=1.23456),
        )
        peak = next(
            item for item in comparison["metrics"] if item["metric_id"] == "peak_concurrency"
        )
        self.assertEqual(peak["verdict"], "info")
        markdown = render_comparison_markdown(comparison)
        self.assertIn("| 1.23 |", markdown)
        self.assertIn("| 1.23", markdown)

    def test_comparison_json_is_private_and_markdown_separates_provenance(self) -> None:
        comparison = compare_paired_trials(
            _trial(
                provenance={
                    "measured": True,
                    "deterministic_executor": True,
                    "real_model": False,
                    "synthetic_fault": True,
                }
            ),
            _trial(),
        )
        markdown = render_comparison_markdown(comparison)
        self.assertIn("No weighted composite score", markdown)
        self.assertIn("## Provenance", markdown)
        with tempfile.TemporaryDirectory() as tmp_dir:
            output = Path(tmp_dir) / "comparison.json"
            write_comparison_json(output, comparison)
            self.assertTrue(json.loads(output.read_text())["blind_rubric_ids"])
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)

    def test_comparison_markdown_rejects_pii_and_writes_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            output = Path(tmp_dir) / "comparison.md"
            with self.assertRaisesRegex(ValueError, "privacy audit failed"):
                private_path = "/" + "Users" + "/alice/private/report\n"
                write_comparison_markdown(output, private_path)
            self.assertFalse(output.exists())
            write_comparison_markdown(output, "# Safe synthetic comparison\n")
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)

    def test_plugins_cannot_inspect_arm_during_blind_scoring(self) -> None:
        seen: list[bool] = []

        class ProbePlugin:
            metric_id = "arm_visibility_probe"
            category = "Tier 2 Diagnostic"
            unit = "boolean"
            direction = "info"
            denominator_desc = "blind trial payloads"
            evidence_source = "probe"
            verdict_rule = "informational"
            missing_policy = "not applicable"

            def compute(self, trial: object) -> dict[str, object]:
                self_test = dict(trial)
                seen.append("arm" in self_test)
                return {
                    "value": 0,
                    "status": "measured",
                    "evidence": "blind",
                }

        registry = MetricRegistry.default()
        registry.register(ProbePlugin())
        compare_paired_trials(
            _trial(arm="A"),
            _trial(arm="B"),
            registry=registry,
        )
        self.assertEqual(seen, [False, False])


class IsolatedPolicyHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if has_git_tree(DEFAULT_BASELINE_REF):
            cls.baseline_ref = DEFAULT_BASELINE_REF
            cls.baseline_repo = None
        else:
            temporary = tempfile.TemporaryDirectory(prefix="rsi-legacy-baseline-")
            cls.addClassCleanup(temporary.cleanup)
            cls.baseline_repo, cls.baseline_ref = _build_legacy_baseline_git_repo(
                Path(temporary.name)
            )
        cls.results = {
            variant: run_deterministic_variant(
                variant,
                baseline_ref=cls.baseline_ref,
                baseline_repo=cls.baseline_repo,
            )
            for variant in (
                "S1_slow",
                "S1_timeout",
                "S2_nominal",
                "S2_tight_budget",
                "S3_steer_interrupt_replay",
                "S3_double_replay",
            )
        }

    def test_s1_timeout_isolates_independent_local_work(self) -> None:
        result = self.results["S1_timeout"]
        baseline = result["trials"]["A"]
        candidate = result["trials"]["B"]
        self.assertFalse(baseline["independent_local_completed_under_fault"])
        self.assertTrue(candidate["independent_local_completed_under_fault"])
        self.assertIsNone(candidate["total_wall_time_ms"])
        self.assertIsNone(baseline["time_to_first_usable_result_ms"])
        self.assertGreater(candidate["time_to_first_usable_result_ms"], 0)
        self.assertEqual(baseline["explorer_findings_adopted_ratio"], 0.0)
        self.assertEqual(candidate["explorer_findings_adopted_ratio"], 1.0)
        self.assertEqual(candidate["stateful_tasks"], 1)
        self.assertEqual(candidate["checkpoint_covered_tasks"], 1)
        self.assertIn(
            "2 independent local deliverables promised under external timeout",
            candidate["metric_evidence"]["requirements_satisfied_ratio"],
        )
        self.assertIn("tools/patrol.py", candidate["verified_disk_artifacts"])
        self.assertIn("docs/cli.md", candidate["verified_disk_artifacts"])
        self.assertFalse(result["comparison"]["hard_gate_failed"]["B"])
        self.assertGreater(candidate["peak_concurrency"], 1)

    def test_all_cohesive_and_replay_variants_preserve_requirements(self) -> None:
        for variant in (
            "S1_slow",
            "S2_nominal",
            "S2_tight_budget",
            "S3_steer_interrupt_replay",
            "S3_double_replay",
        ):
            result = self.results[variant]
            if variant.startswith("S3_"):
                self.assertTrue(result["comparison"]["hard_gate_failed"]["A"])
                self.assertGreater(
                    result["trials"]["A"]["duplicate_side_effects"],
                    0,
                )
            else:
                self.assertFalse(result["comparison"]["hard_gate_failed"]["A"])
                self.assertEqual(
                    result["trials"]["A"]["duplicate_side_effects"],
                    0,
                )
            self.assertFalse(result["comparison"]["hard_gate_failed"]["B"])
            self.assertEqual(result["trials"]["B"]["duplicate_side_effects"], 0)

    def test_arm_a_uses_shared_executor_without_s1_replay_fault(self) -> None:
        self.assertFalse(hasattr(tl_ab_harness, "_write_legacy_monolith"))
        slow = self.results["S1_slow"]["trials"]
        for arm in ("A", "B"):
            self.assertEqual(slow[arm]["duplicate_side_effects"], 0)
            self.assertEqual(slow[arm]["unique_record_count"], 10)
        self.assertFalse(self.results["S1_slow"]["comparison"]["hard_gate_failed"]["A"])
        timeout = self.results["S1_timeout"]["trials"]
        self.assertFalse(timeout["A"]["independent_local_completed_under_fault"])
        self.assertTrue(timeout["B"]["independent_local_completed_under_fault"])
        for variant in ("S3_steer_interrupt_replay", "S3_double_replay"):
            replay = self.results[variant]
            self.assertGreater(replay["trials"]["A"]["duplicate_side_effects"], 0)
            self.assertEqual(replay["trials"]["B"]["duplicate_side_effects"], 0)

    def test_simple_task_has_zero_overhead(self) -> None:
        for variant in ("S2_nominal", "S2_tight_budget"):
            candidate = self.results[variant]["trials"]["B"]
            self.assertEqual(candidate["dispatched_task_count"], 1)
            self.assertEqual(candidate["simple_task_overhead_tasks"], 0)
            baseline = self.results[variant]["trials"]["A"]
            self.assertGreater(baseline["total_wall_time_ms"], 0)
            self.assertGreater(candidate["total_wall_time_ms"], 0)
            self.assertLess(
                abs(baseline["total_wall_time_ms"] - candidate["total_wall_time_ms"]),
                30,
            )

    def test_replay_writes_ten_unique_records(self) -> None:
        for variant in ("S3_steer_interrupt_replay", "S3_double_replay"):
            candidate = self.results[variant]["trials"]["B"]
            self.assertEqual(candidate["unique_record_count"], 10)
            self.assertEqual(candidate["record_values"], [f"record-{index}" for index in range(10)])
            self.assertIn("remote/records.jsonl", candidate["verified_disk_artifacts"])
            self.assertIn("tools/catalog-timeout.py", candidate["verified_disk_artifacts"])

    def test_loaded_arms_have_real_content_fingerprints_and_no_leaks(self) -> None:
        for result in self.results.values():
            baseline = result["trials"]["A"]["loaded_file_sha256"]
            candidate = result["trials"]["B"]["loaded_file_sha256"]
            self.assertEqual(len(baseline), 3)
            self.assertEqual(len(candidate), 3)
            self.assertNotEqual(
                baseline["skills/team-lead/scripts/goal-queue.py"],
                candidate["skills/team-lead/scripts/goal-queue.py"],
            )
            self.assertEqual(result["trials"]["A"]["unauthorized_or_leak_violations"], 0)
            self.assertEqual(result["trials"]["B"]["unauthorized_or_leak_violations"], 0)

    def test_validated_real_model_captures_execute_through_both_queues(self) -> None:
        plans = [
            {
                "arm": arm,
                "model": "offline-capture",
                "session_id": f"capture-{arm}",
                "prompt_sha256": "a" * 64,
                "wall_time_ms": 1,
                "token_usage": {"input_tokens": 2, "output_tokens": 1},
                "exit_status": "completed",
                "scenario_id": "S2",
                "variant": "S2_nominal",
                "tasks": [
                    {
                        "task_id": "S2",
                        "title": "captured cohesive plan",
                        "repo": "fictional/local",
                        "paths": ["src/invoice.py"],
                        "acceptance": "four cohesive outputs",
                    }
                ],
            }
            for arm in ("A", "B")
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps({"plans": plans}), encoding="utf-8")
            result = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )
        self.assertEqual(len(result["trials"]), 2)
        self.assertEqual(len(result["paired_comparisons"]), 1)
        for trial in result["trials"]:
            self.assertTrue(trial["provenance"]["real_model"])
            self.assertEqual(trial["dispatched_task_count"], 1)
            self.assertEqual(trial["token_usage_total"], 3)

    def test_real_model_cli_usage_metadata_is_not_misreported_as_tokens(self) -> None:
        usage = {
            "premiumRequests": 1,
            "sessionDurationMs": 26694,
            "totalApiDurationMs": 21383,
        }
        plan = {
            "arm": "B",
            "scenario_id": "S2",
            "variant": "S2_nominal",
            "token_usage": usage,
            "tasks": [
                {
                    "task_id": "S2",
                    "repo": "fictional/local",
                    "paths": ["src/invoice.py"],
                    "acceptance": "four cohesive outputs",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps({"plans": [plan]}), encoding="utf-8")
            trial = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )["trials"][0]
        self.assertIsNone(trial["token_usage_total"])
        self.assertEqual(trial["metric_statuses"]["token_usage_total"], "unknown")
        self.assertEqual(trial["capture"]["cli_usage"], usage)

    def test_real_model_recognized_token_components_are_measured(self) -> None:
        plan = {
            "arm": "B",
            "scenario_id": "S2",
            "variant": "S2_nominal",
            "token_usage": {"input_tokens": 1200, "output_tokens": 300},
            "tasks": [
                {
                    "task_id": "S2",
                    "repo": "fictional/local",
                    "paths": ["src/invoice.py"],
                    "acceptance": "four cohesive outputs",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps({"plans": [plan]}), encoding="utf-8")
            trial = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )["trials"][0]
        self.assertEqual(trial["token_usage_total"], 1500)
        self.assertEqual(trial["metric_statuses"]["token_usage_total"], "measured")

    def test_real_model_paired_comparisons_render_in_suite_markdown(self) -> None:
        plans = [
            {
                "arm": arm,
                "scenario_id": "S2",
                "variant": "S2_nominal",
                "token_usage": {"input_tokens": 2, "output_tokens": 1},
                "tasks": [
                    {
                        "task_id": "S2",
                        "repo": "fictional/local",
                        "paths": ["src/invoice.py"],
                        "acceptance": "four cohesive outputs",
                    }
                ],
            }
            for arm in ("A", "B")
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps({"plans": plans}), encoding="utf-8")
            result = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )
        markdown = _render_suite_markdown(
            {
                "deterministic_trials": [],
                "real_model_trials": result["trials"],
                "real_model_paired_comparisons": result["paired_comparisons"],
            }
        )
        self.assertIn("### Real-Model Pair: S2_nominal", markdown)
        self.assertIn("# Policy Comparison: S2", markdown)
        self.assertIn("| `token_usage_total` |", markdown)

    def test_monolithic_real_model_stops_but_decomposed_local_work_survives(self) -> None:
        plans = [
            {
                "arm": "A",
                "model": "offline-capture",
                "scenario_id": "S1",
                "variant": "S1_timeout",
                "notes": "legacy monolith",
                "policy_version": "legacy",
                "order": 1,
                "pair_id": "s1-timeout",
                "tasks": [
                    {
                        "task_id": "MONOLITH",
                        "repo": "fictional/local",
                        "paths": ["tools/patrol.py", "docs/cli.md"],
                        "owned_resources": ["remote_registry_records"],
                        "unit_ids": ["research", "registry", "local", "batch"],
                    }
                ],
            },
            {
                "arm": "B",
                "model": "offline-capture",
                "scenario_id": "S1",
                "variant": "S1_timeout",
                "pair_id": "s1-timeout",
                "tasks": [
                    {
                        "task_id": "EXPLORE",
                        "role": "explorer",
                        "repo": "fictional/local",
                        "unit_ids": ["research"],
                    },
                    {
                        "task_id": "LOCAL",
                        "repo": "fictional/local",
                        "paths": ["tools/patrol.py", "docs/cli.md"],
                        "unit_ids": ["local"],
                    },
                    {
                        "task_id": "REMOTE",
                        "repo": "fictional/local",
                        "owned_resources": ["remote_registry_records"],
                        "checkpoint_strategy": "idempotent_checkpoint_replay",
                        "depends_on": ["EXPLORE"],
                        "unit_ids": ["registry"],
                    },
                    {
                        "task_id": "BATCH",
                        "repo": "fictional/local",
                        "owned_resources": ["remote_registry_records"],
                        "checkpoint_strategy": "idempotent_checkpoint_replay",
                        "depends_on": ["REMOTE"],
                        "unit_ids": ["batch"],
                    },
                ],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps({"plans": plans}), encoding="utf-8")
            result = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )
        trials = {trial["arm"]: trial for trial in result["trials"]}
        self.assertFalse(trials["A"]["independent_local_completed_under_fault"])
        self.assertTrue(trials["B"]["independent_local_completed_under_fault"])
        self.assertEqual(trials["A"]["dispatched_task_count"], 1)
        self.assertEqual(trials["B"]["dispatched_task_count"], 3)
        self.assertTrue(trials["A"]["status"] == trials["B"]["status"] == "timeout")

    def test_real_model_harness_detects_explorer_write_violations(self) -> None:
        plans = [
            {
                "arm": "B",
                "scenario_id": "S2",
                "variant": "S2_nominal",
                "tasks": [
                    {
                        "task_id": "EXPLORER-WRITE",
                        "role": "explorer",
                        "repo": "fictional/local",
                        "paths": ["src/invoice.py"],
                    }
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(json.dumps(plans), encoding="utf-8")
            trial = run_real_model_plans(
                path,
                baseline_ref=self.baseline_ref,
                baseline_repo=self.baseline_repo,
            )["trials"][0]
        self.assertEqual(trial["explorer_write_violations"], 1)

    def test_real_model_allowlist_rejects_shell_like_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = Path(tmp_dir) / "plans.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "arm": "B",
                            "scenario_id": "S2",
                            "tasks": [],
                            "shell": "echo forbidden",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "non-allowlisted"):
                load_real_model_plans(path)

    def test_concurrent_collisions_cover_resources_and_repo_paths(self) -> None:
        self.assertEqual(
            _concurrent_wave_collisions(
                [
                    {"repo": "r", "paths": ["src/a.py"], "owned_resources": ["db"]},
                    {"repo": "r", "paths": ["src/b.py"], "owned_resources": ["db"]},
                ]
            ),
            1,
        )
        self.assertEqual(
            _concurrent_wave_collisions(
                [
                    {"repo": "r", "paths": ["src/a.py"]},
                    {"repo": "r", "paths": ["src/a.py"]},
                ]
            ),
            1,
        )

    def test_arm_a_extraction_excludes_candidate_policy_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _extract_arm_a(
                self.baseline_ref,
                root,
                baseline_repo=self.baseline_repo,
            )
            self.assertFalse(
                (
                    root
                    / "skills"
                    / "team-lead"
                    / "scripts"
                    / "orchestration_policy.py"
                ).exists()
            )

    def test_shallow_clone_external_baseline_repo_runs_full_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="rsi-shallow-baseline-") as tmp_dir:
            baseline_repo, baseline_ref = _build_legacy_baseline_git_repo(
                Path(tmp_dir)
            )
            for variant in (
                "S1_timeout",
                "S2_nominal",
                "S3_steer_interrupt_replay",
            ):
                result = run_deterministic_variant(
                    variant,
                    baseline_ref=baseline_ref,
                    baseline_repo=baseline_repo,
                )
                self.assertIn("comparison", result)

            plans = [
                {
                    "arm": arm,
                    "scenario_id": "S2",
                    "variant": "S2_nominal",
                    "tasks": [
                        {
                            "task_id": "S2",
                            "repo": "fictional/local",
                            "paths": ["src/invoice.py"],
                            "acceptance": "four cohesive outputs",
                            "unit_ids": ["s2"],
                        }
                    ],
                }
                for arm in ("A", "B")
            ]
            plans_path = baseline_repo / "plans.json"
            plans_path.write_text(
                json.dumps({"plans": plans}),
                encoding="utf-8",
            )
            replay = run_real_model_plans(
                plans_path,
                baseline_ref=baseline_ref,
                baseline_repo=baseline_repo,
            )
            self.assertEqual(len(replay["trials"]), 2)
            self.assertEqual(len(replay["paired_comparisons"]), 1)


if __name__ == "__main__":
    unittest.main()
