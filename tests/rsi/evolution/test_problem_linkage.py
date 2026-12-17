import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.problem_linkage import _reject_path, run_isolated_problem_discovery
from rsi_warehouse.collectors.workflow_ledger import parse_ledger_metadata


class ProblemLinkageTests(unittest.TestCase):
    def test_metadata_contract_and_baseline(self):
        spec_sha = "a" * 64
        meta = parse_ledger_metadata(
            [
                "# Goal: g1",
                "合同版本: `team-lead@db13bf7` · Linear: TIA-1",
                f"- Mandate: `spec_sha={spec_sha}`",
                "Baseline: main · 合同版本: `team-lead@db13bf7`",
                "EVT=GO_RECORDED goal=g1 | note=contract=fake@1234567",
            ]
        )
        self.assertEqual(meta["skill_slug"], "team-lead")
        self.assertEqual(meta["skill_version"], "db13bf7")
        self.assertTrue(meta["skill_version_exact"])
        self.assertIsNone(meta["baseline_sha"])
        self.assertEqual(meta["spec_sha"], spec_sha)
        self.assertIsNone(parse_ledger_metadata(["合同版本: unknown"])["skill_slug"])
        self.assertEqual(
            parse_ledger_metadata(["contract: skills/goal-task/SKILL.md"])[
                "skill_slug"
            ],
            "goal-task",
        )
        self.assertFalse(
            parse_ledger_metadata(["合同版本: team-lead@HEAD"])["skill_version_exact"]
        )

    def test_end_to_end_4_goal_discovery_and_dedup(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            runtime = base / "runtime"
            (runtime / "skills/team-lead").mkdir(parents=True)
            (runtime / "skills/team-lead/SKILL.md").write_text("# team-lead\n")
            corpus = base / "corpus"
            goals = corpus / "goals"
            goals.mkdir(parents=True)
            (corpus / "corpus-manifest.json").write_text('{"synthetic":true}\n')
            self._write_goal(
                goals / "goal-a",
                "goal-a",
                [
                    ("TASK_BLOCKED", "2026-12-13T09:00:00Z", "TK0"),
                    ("GOAL_DONE", "2026-12-13T10:00:00Z", None),
                    ("DISPATCHED", "2026-12-13T11:30:00Z", None),
                    ("TASK_BLOCKED", "2026-12-13T11:45:00Z", "TK3"),
                    ("TASK_BLOCKED", "2026-12-13T12:00:00Z", "TK4"),
                    ("TASK_BLOCKED", "2026-12-13T12:15:00Z", "TK5"),
                ],
                contract=True,
            )
            self._write_goal(
                goals / "goal-b",
                "goal-b",
                [("GOAL_DONE", "2026-12-13T10:00:00Z", None)],
            )
            self._write_goal(
                goals / "goal-c",
                "goal-c",
                [("REVIEW_FAIL", f"2026-12-13T10:0{i}:00Z", None) for i in range(4)]
                + [
                    ("TASK_BLOCKED", "2026-12-13T11:00:00Z", "TC1"),
                    ("TASK_BLOCKED", "2026-12-13T11:01:00Z", "TC2"),
                ],
            )
            self._write_goal(
                goals / "goal-d",
                "goal-d",
                [
                    ("GOAL_DONE", "2026-12-13T10:00:00Z", None),
                    ("PR_MONITOR", "2026-12-13T10:01:00Z", None),
                    ("DISPATCHED", "2026-12-13T10:02:00Z", None),
                    ("DONE", "2026-12-13T10:03:00Z", None),
                    ("REVIEW_PASS", "2026-12-13T10:04:00Z", None),
                ],
            )
            out = base / "out"
            report = run_isolated_problem_discovery(
                corpus, runtime_root=runtime, out_dir=out, corpus_id="synthetic-r1b"
            )
            denominator = report["denominator"]
            self.assertEqual(
                {
                    k: denominator[k]
                    for k in (
                        "sources_total",
                        "sources_hit",
                        "sources_non_hit",
                        "raw_info_flow_events",
                        "raw_candidates",
                        "deduplicated_problems",
                    )
                },
                {
                    "sources_total": 4,
                    "sources_hit": 1,
                    "sources_non_hit": 3,
                    "raw_info_flow_events": 3,
                    "raw_candidates": 3,
                    "deduplicated_problems": 1,
                },
            )
            record = report["records"][0]
            self.assertEqual(len(record["problem"]["linked_candidate_ids"]), 3)
            observed = record["problem"]["observed_deviation"]
            impact = record["problem"]["impact_signals"]
            self.assertEqual(record["trace"]["task_ids"], ["TK3", "TK4", "TK5"])
            self.assertEqual(len(record["trace"]["byte_spans"]), 3)
            self.assertEqual(impact["reopen_delay_minutes"], 90.0)
            self.assertEqual(impact["post_reopen_duration_minutes"], 45.0)
            self.assertFalse(observed["has_review_pass_before_goal_done"])
            self.assertEqual(observed["pre_goal_done_blocked_count"], 1)
            self.assertEqual(record["feedback"]["status"], "missing")
            self.assertFalse(record["feedback"]["synthetic_preference_used"])
            self.assertEqual(record["evaluation"]["status"], "unassessed")
            self.assertEqual(
                record["evaluation"]["reason"],
                "discovery_only_no_post_intervention_evaluation",
            )
            self.assertEqual(
                denominator["counterexample_counts"],
                {
                    "normal_clean_closeout": 1,
                    "adjacent_churn_no_incident": 2,
                    "other_non_hit": 0,
                },
            )
            self.assertTrue(PrivacyGuard().audit_payload(report).ok)
            for name in (
                "raw-fast-heal.json",
                "raw-daily.json",
                "linked-problems.json",
            ):
                self.assertEqual((out / name).stat().st_mode & 0o777, 0o600)
            serialized = json.dumps(report, ensure_ascii=False)
            self.assertNotIn("/" + "Users/", serialized)
            self.assertNotIn("/" + "home/", serialized)

    def test_path_guards_and_symlink_safety(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            self.assertEqual(_reject_path(base, label="corpus"), base.resolve())
            for path in (
                base / ".." / "escape",
                base / ".copilot/state",
                base / ".local/state/rsi-v2",
            ):
                with self.assertRaisesRegex(ValueError, r"unsafe .* path"):
                    _reject_path(path, label="corpus")
            for label, target in (
                ("corpus", base / "corpus"),
                ("output", base / "out"),
            ):
                target.mkdir()
                link = base / f"{label}-link"
                link.symlink_to(target, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, r"unsafe .* symlink"):
                    _reject_path(link, label=label)
            for link_name, target, label, parent in (
                ("goals", base / "real-goals", "corpus", base / "real-corpus"),
                ("state", base / "real-state", "output", base / "real-out"),
                (
                    "corpus-manifest.json",
                    base / "real-manifest.json",
                    "corpus",
                    base / "real-corpus",
                ),
            ):
                parent.mkdir(exist_ok=True)
                if target.suffix:
                    target.write_text("{}")
                else:
                    target.mkdir()
                link = parent / link_name
                link.symlink_to(target, target_is_directory=target.is_dir())
                with self.assertRaisesRegex(ValueError, r"unsafe .* symlink"):
                    _reject_path(link, label=label)

    def test_cli_subprocess_json(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            corpus = base / "corpus"
            runtime = base / "runtime"
            out = base / "out"
            (corpus / "goals/goal-a").mkdir(parents=True)
            (runtime / "skills/team-lead").mkdir(parents=True)
            (runtime / "skills/team-lead/SKILL.md").write_text("# team-lead\n")
            (corpus / "corpus-manifest.json").write_text("{}\n")
            (corpus / "goals/goal-a/ledger.md").write_text(
                "# Goal: goal-a\n合同版本: team-lead@db13bf7\nEVT=GOAL_DONE goal=goal-a timestamp=2026-12-13T10:00:00Z event_id=E1\n"
            )
            env = dict(os.environ, PYTHONPATH="packages/rsi")
            command = [
                sys.executable,
                "-m",
                "rsi_evolution.problem_linkage",
                "run",
                "--corpus-dir",
                str(corpus),
                "--runtime-root",
                str(runtime),
                "--out-dir",
                str(out),
                "--corpus-id",
                "cli",
                "--json",
            ]
            completed = subprocess.run(
                command, cwd=Path.cwd(), env=env, capture_output=True, text=True
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(
                json.loads(completed.stdout)["schema_version"], "rsi-problem-linkage/v1"
            )
            symlink = base / "corpus-link"
            symlink.symlink_to(corpus, target_is_directory=True)
            command[command.index("--corpus-dir") + 1] = str(symlink)
            rejected = subprocess.run(
                command, cwd=Path.cwd(), env=env, capture_output=True, text=True
            )
            self.assertEqual(rejected.returncode, 1)

    @staticmethod
    def _write_goal(directory, goal_id, events, contract=False):
        directory.mkdir(parents=True, exist_ok=True)
        header = f"# Goal: {goal_id}\n" + (
            "合同版本: team-lead@db13bf7\n" if contract else ""
        )
        lines = [header]
        for index, (event, timestamp, task_id) in enumerate(events, 1):
            task = f" task={task_id}" if task_id else ""
            lines.append(
                f"EVT={event} goal={goal_id}{task} timestamp={timestamp} event_id=E{index}\n"
            )
        (directory / "ledger.md").write_text("".join(lines), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
