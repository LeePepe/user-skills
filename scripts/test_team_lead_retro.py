#!/usr/bin/env python3
"""Positive + Counter-Case Replay tests for `team-lead` L2 script roadblock softening & L3 crystallization.

Verifies:
1. `goal-queue.py`:
   - Positive Replay: accepts subcommand aliases (`init` -> `init-goal`, `status`/`list` -> `next-wave`),
     flag aliases (`--handoff`/`--dir` -> `--handoff-dir`, `--task`/`--id` -> `--task-id`,
     `--dep` -> `--depends-on`, `--path` -> `--paths`, `--owner`/`--actor` on `enqueue`/`next-wave`/`set-status`,
     `--pr-ref`/`--head`/`--pr-head` on `set-status`, `--note` on `ack-spec`, `--json` global compatibility),
     and flags before subcommand.
   - Counter-Case Replay: rejects genuinely invalid subcommands or missing required fields with exit=2
     and emits concise `<=3`-line self-disclosing error pointers to `skills/team-lead/references/ledger.md`
     or `playbook.md`.
2. `herdr-dispatch.sh`:
   - Positive Replay: when `--name <val>` exceeds 32 chars (e.g. `skill-retro-my-designer-goal-tl-r1`),
     automatically truncates and hashes it deterministically to `<=32` chars (`<first-25-chars>-<6-char-sha256>`)
     with a soft stderr advisory note instead of failing with `exit 2`. Also supports `--dir`/`--worktree`,
     `--agent-name`, `--prompt-text`, `--role reviewer`/`tl`/`m2`, and `--add-dir` before `--`.
   - Counter-Case Replay: rejects malformed names with invalid characters (e.g. uppercase or spaces),
     missing required arguments, or V3 Round-1 `writer_escalated` with exit=2 and self-disclosing pointers
     to `skills/team-lead/references/bots-and-agents.md`.
3. `goal-supervisor.py`:
   - Positive Replay: `status --check --handoff-dir <dir>` and `--goal`/`--goal-id` on `status`/`scan`/`observe`/`watch`/`telemetry`
     resolve cleanly against `--handoff-root`.
   - Counter-Case Replay: invalid flags or missing required goal selectors exit with code 2 and emit self-disclosing
     pointers to `skills/team-lead/references/ledger.md`.
4. `ci-monitor.py`:
   - Positive Replay: positional PR number/URL, repo auto-inference, optional `--receipt` default, `--enable-auto` /
     `--enable-auto-merge` / `--auto-merge` / `--merge-method` / `--max-wait` / `--handoff-dir` / `--goal` / `--task` /
     `--no-cleanup-worktree` / `--json`, plus Layer-3 `checks` (`pr-checks`) soft-advisory subcommand (`exit=0`).
   - Counter-Case Replay: invalid flags or missing PR exit 2 with `<=3` lines pointing to `playbook.md` & `eval-cases.json`.
5. `linear-sync.py`, `feedback_guard.py`, and `git-gc.py`:
   - Positive Replay: `--json` compatibility, subcommand/flag aliases, positional `handoff_dir`, and `--head-ref`.
   - Counter-Case Replay: `exit=2` self-disclosing `<=3`-line pointers to `ledger.md`, `playbook.md`, and `eval-cases.json`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

os.environ.setdefault("GTT_LINEAR_SYNC", "0")

REPO_ROOT = Path(__file__).resolve().parents[1]
GOAL_QUEUE = REPO_ROOT / "skills" / "team-lead" / "scripts" / "goal-queue.py"
HERDR_DISPATCH = REPO_ROOT / "skills" / "team-lead" / "scripts" / "herdr-dispatch.sh"
GOAL_SUPERVISOR = REPO_ROOT / "skills" / "team-lead" / "scripts" / "goal-supervisor.py"
AUTOPILOT_WATCHDOG = REPO_ROOT / "skills" / "team-lead" / "scripts" / "autopilot_watchdog.py"
MULTICA_LOOP_RUNNER = REPO_ROOT / "skills" / "team-lead" / "scripts" / "multica_loop_runner.py"
CI_MONITOR = REPO_ROOT / "skills" / "team-lead" / "scripts" / "ci-monitor.py"
LINEAR_SYNC = REPO_ROOT / "skills" / "team-lead" / "scripts" / "linear-sync.py"
FEEDBACK_GUARD = REPO_ROOT / "skills" / "team-lead" / "scripts" / "feedback_guard.py"
GIT_GC = REPO_ROOT / "skills" / "team-lead" / "scripts" / "git-gc.py"


class TeamLeadRetroReplayTests(unittest.TestCase):
    def test_fresh_eyes_visual_traceback_receipts_preserve_ui_evidence_gates(self) -> None:
        spec = importlib.util.spec_from_file_location("ui_closeout_guard", HERDR_DISPATCH.with_name("ui_closeout_guard.py"))
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        evidence = "Snapshots: snapshots/screen.png\nWhitespace: check-whitespace-ratio PASS\n"
        for reviewer in ("magpie/group/designer", "Astra", "gpt-6-astra", "Fresh Eyes", "fresh_eyes", "fresh-eyes"):
            with self.subTest(reviewer=reviewer):
                receipt = evidence + f"Visual Traceback: {reviewer} review PASS — 0 [IMPL_BUG]\n"
                self.assertTrue(guard.inspect_ui_receipt_evidence(receipt)["ok"])
                self.assertFalse(guard.inspect_ui_receipt_evidence(receipt.replace("snapshots/screen.png", ""))["ok"])
                self.assertFalse(guard.inspect_ui_receipt_evidence(receipt.replace("check-whitespace-ratio PASS", ""))["ok"])
                self.assertFalse(guard.inspect_ui_receipt_evidence(receipt.replace("0 [IMPL_BUG]", "[IMPL_BUG] broken"))["ok"])
        for text in ("Astra review PASS", "Fresh Eyes review PASS", "Visual Traceback: astral PASS",
                     "Visual Traceback: refresh_eyesight PASS"):
            self.assertFalse(guard.inspect_ui_receipt_evidence(evidence + text)["ok"])

    def test_goal_queue_positive_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_dir = Path(tmp) / "handoff" / "demo-goal"
            handoff_dir.mkdir(parents=True)
            (handoff_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

            # Positive 1: `init` alias + `--dir` alias + `--json` flag
            init_res = subprocess.run(
                [sys.executable, str(GOAL_QUEUE), "init", "--dir", str(handoff_dir), "--intent", "deliver", "--json"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(init_res.returncode, 0, init_res.stderr)
            self.assertTrue(json.loads(init_res.stdout)["ok"])

            # Positive 2: `enqueue` with `--handoff`, `--task`, `--path`, `--dep` aliases
            enq1 = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "enqueue",
                    "--handoff",
                    str(handoff_dir),
                    "--task",
                    "T1",
                    "--title",
                    "First task",
                    "--path",
                    "skills/team-lead/scripts/goal-queue.py",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(enq1.returncode, 0, enq1.stderr)
            enq2 = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "enqueue",
                    "--dir",
                    str(handoff_dir),
                    "--id",
                    "T2",
                    "--title",
                    "Second task",
                    "--path",
                    "scripts/test_team_lead_retro.py",
                    "--dep",
                    "T1",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(enq2.returncode, 0, enq2.stderr)
            self.assertEqual(json.loads(enq2.stdout)["enqueued"][0]["depends_on"], ["T1"])

            # Positive 3: `--handoff-dir` BEFORE subcommand + `--owner` + `--json` on `next-wave`
            wave_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "--handoff-dir",
                    str(handoff_dir),
                    "next-wave",
                    "--mark-in-progress",
                    "--owner",
                    "demo-writer-r1",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(wave_res.returncode, 0, wave_res.stderr)
            wave_payload = json.loads(wave_res.stdout)
            self.assertEqual([t["task_id"] for t in wave_payload["wave"]], ["T1"])

            # Positive 4: `status` / `list` subcommand aliases + `ack-spec --note` + `set-status --pr-ref`
            status_alias = subprocess.run(
                [sys.executable, str(GOAL_QUEUE), "status", "--handoff-dir", str(handoff_dir)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(status_alias.returncode, 0, status_alias.stderr)
            self.assertEqual(json.loads(status_alias.stdout)["in_progress_count"], 1)

            ack_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "ack-spec",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--note",
                    "Owner mandate confirmed",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ack_res.returncode, 0, ack_res.stderr)

            done_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "set-status",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--id",
                    "T1",
                    "--status",
                    "done",
                    "--pr-ref",
                    "receipts/T1-r10.md",
                    "--owner",
                    "demo-writer-r1",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(done_res.returncode, 0, done_res.stderr)
            self.assertEqual(json.loads(done_res.stdout)["status"], "done")

            # Counter-Case Replay: invalid subcommand or missing required argument still fails with exit=2
            # and emits <=3-line self-disclosing pointer to skills/team-lead/references/ledger.md
            bad_cmd = subprocess.run(
                [sys.executable, str(GOAL_QUEUE), "nonexistent-subcmd", "--handoff-dir", str(handoff_dir)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_cmd.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_cmd.stderr)
            self.assertLessEqual(len(bad_cmd.stderr.strip().splitlines()), 3)

            bad_enq = subprocess.run(
                [sys.executable, str(GOAL_QUEUE), "enqueue", "--handoff-dir", str(handoff_dir)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_enq.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_enq.stderr)

    def test_herdr_dispatch_overlong_name_truncation_and_aliases_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            herdr = tmp_path / "herdr"
            herdr.write_text(
                """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["workspace", "create"]:
    print(json.dumps({"result": {"workspace": {"workspace_id": "w99"}, "root_pane": {"pane_id": "w99:p1"}}}))
elif args[:2] == ["pane", "split"]:
    print(json.dumps({"result": {"pane": {"pane_id": "p99"}}}))
elif args[:2] == ["agent", "get"]:
    if not os.path.exists(os.environ["TEST_CAPTURE"]):
        sys.exit(1)
    print(json.dumps({"interactive_ready": True, "agent_status": "working"}))
elif args[:2] == ["agent", "start"]:
    with open(os.environ["TEST_CAPTURE"], "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\\n")
    print(json.dumps({"ok": True}))
elif args[:2] == ["agent", "prompt"]:
    print(json.dumps({"ok": True}))
else:
    print(json.dumps({"ok": True}))
""",
                encoding="utf-8",
            )
            herdr.chmod(0o755)
            capture = tmp_path / "calls.jsonl"
            env = {
                **os.environ,
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "HERDR_ENV": "1",
                "HERDR_PANE_ID": "p1",
                "HERDR_MOCK_MAGPIE_ONLINE": "1",
                "HERDR_PROMPT_IDLE_GRACE": "0",
                "MOCK_HERDR_LOG": str(capture),
                "TEST_CAPTURE": str(capture),
            }

            # Positive 1: --name > 32 chars is deterministically truncated to <first-25-chars>-<6-char-sha256> (32 chars)
            overlong_name = "skill-retro-my-designer-goal-tl-r1"
            self.assertGreater(len(overlong_name), 32)
            expected_hash = hashlib.sha256(overlong_name.encode("utf-8")).hexdigest()[:6]
            expected_truncated = f"{overlong_name[:25]}-{expected_hash}"
            self.assertEqual(len(expected_truncated), 32)

            res = subprocess.run(
                [
                    str(HERDR_DISPATCH),
                    "--new-workspace",
                    "--workspace-label",
                    "skill-retro-my-designer",
                    "--role",
                    "tl",
                    "--agent-name",
                    overlong_name,
                    "--kind",
                    "copilot",
                    "--worktree",
                    str(tmp_path),
                    "--prompt-text",
                    "hello world",
                    "--add-dir",
                    str(tmp_path),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Advisory:", res.stderr)
            self.assertIn("skills/team-lead/references/bots-and-agents.md", res.stderr)
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["agent"], expected_truncated)
            self.assertEqual(payload["original_name"], overlong_name)
            self.assertTrue(payload["name_truncated"])
            summary_res = subprocess.run(
                [
                    str(HERDR_DISPATCH), "--new-workspace", "--workspace-label", "skill-retro-my-designer",
                    "--role", "tl", "--agent-name", overlong_name, "--kind", "copilot", "--worktree", str(tmp_path),
                    "--prompt-text", "hello world", "--add-dir", str(tmp_path), "--summary",
                ], env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(summary_res.returncode, 0, summary_res.stderr)
            self.assertTrue(json.loads(summary_res.stdout)["summary"])
            self.assertLessEqual(len(summary_res.stdout.encode()), 20_000)

            # Positive 2: `--role reviewer` alias maps to `code_reviewer` (`group/reviewing`)
            if capture.exists():
                capture.unlink()
            rev_res = subprocess.run(
                [
                    str(HERDR_DISPATCH),
                    "--name",
                    "phoenix-langfuse-reviewer-r1",
                    "--kind",
                    "codex",
                    "--role",
                    "reviewer",
                    "--dir",
                    str(tmp_path),
                    "--prompt",
                    "review diff",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rev_res.returncode, 0, rev_res.stderr)
            rev_payload = json.loads(rev_res.stdout)
            self.assertEqual(rev_payload["logical_group"], "group/reviewing")

            # Counter-Case 1: invalid characters in --name (e.g. uppercase) still fail with exit=2 + self-disclosing pointer
            bad_name = subprocess.run(
                [
                    str(HERDR_DISPATCH),
                    "--name",
                    "Invalid_Uppercase_Name",
                    "--kind",
                    "copilot",
                    "--cwd",
                    str(tmp_path),
                    "--prompt",
                    "hello",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_name.returncode, 2)
            self.assertIn("skills/team-lead/references/bots-and-agents.md", bad_name.stderr)

            # Counter-Case 2: overlong Round 1 `-r1` name with `writer_escalated` is still rejected (never bypassed by truncation)
            bad_r1_escalated = subprocess.run(
                [
                    str(HERDR_DISPATCH),
                    "--name",
                    "very-long-goal-name-exceeding-32-chars-writer-r1",
                    "--kind",
                    "codex",
                    "--role",
                    "writer_escalated",
                    "--cwd",
                    str(tmp_path),
                    "--prompt",
                    "fix round 1",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_r1_escalated.returncode, 2)
            self.assertIn("strictly reserved for V3 Round 2+", bad_r1_escalated.stderr)
            self.assertIn("skills/team-lead/references/bots-and-agents.md", bad_r1_escalated.stderr)

    def test_goal_supervisor_status_handoff_dir_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "handoff"
            goal_clean = root / "clean-goal"
            goal_blocked = root / "other-blocked-goal"
            goal_clean.mkdir(parents=True)
            goal_blocked.mkdir(parents=True)

            (goal_clean / "ledger.md").write_text(
                "# Goal: clean-goal\n- TL: clean-goal-goal-tl-r1\n"
                "2026-11-22T01:00:00Z | EVT=DISPATCHED | id=E1 | task=T1\n",
                encoding="utf-8",
            )
            (goal_clean / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "T1", "status": "in_progress"}]}),
                encoding="utf-8",
            )
            (goal_blocked / "ledger.md").write_text(
                "# Goal: other-blocked-goal\n- TL: other-blocked-goal-tl-r1\n"
                "2026-11-22T01:00:00Z | EVT=NEED_GO | id=E1 | note=Approve migration\n",
                encoding="utf-8",
            )
            agents_file = Path(tmp) / "agents.json"
            agents_file.write_text(json.dumps({"agents": []}), encoding="utf-8")
            cache_env = {
                **os.environ,
                "GOAL_SUPERVISOR_CACHE_PATH": str(Path(tmp) / "goal-supervisor-cache.json"),
                "GOAL_SUPERVISOR_CACHE_TTL": "60",
            }

            # Positive 1: `status --check --handoff-dir <goal_clean>` scopes to `clean-goal` and exits 0
            clean_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--handoff-dir",
                    str(goal_clean),
                    "--herdr-json",
                    str(agents_file),
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=cache_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(clean_res.returncode, 0, clean_res.stderr)
            clean_payload = json.loads(clean_res.stdout)
            self.assertEqual(clean_payload["goal_id"], "clean-goal")
            self.assertEqual(clean_payload["needs_a_person_count"], 0)
            self.assertTrue(clean_payload["healthy"])

            # Counter-Case: queue.json changes invalidate a live cache entry just like ledger.md changes.
            (goal_clean / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "T1", "status": "blocked", "note": "stuck"}]}),
                encoding="utf-8",
            )
            queue_changed_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--handoff-dir",
                    str(goal_clean),
                    "--herdr-json",
                    str(agents_file),
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=cache_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(queue_changed_res.returncode, 1, queue_changed_res.stderr)
            queue_changed_payload = json.loads(queue_changed_res.stdout)
            self.assertEqual(queue_changed_payload["needs_a_person_count"], 1)
            self.assertFalse(queue_changed_payload.get("cache", {}).get("hit", False))
            (goal_clean / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "T1", "status": "in_progress"}]}),
                encoding="utf-8",
            )

            # Positive 2: `status --check --handoff-dir <goal_blocked>` scopes to `other-blocked-goal` and exits 1
            blocked_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--handoff-dir",
                    str(goal_blocked),
                    "--herdr-json",
                    str(agents_file),
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(blocked_res.returncode, 1)
            blocked_payload = json.loads(blocked_res.stdout)
            self.assertEqual(blocked_payload["goal_id"], "other-blocked-goal")
            self.assertEqual(blocked_payload["needs_a_person_count"], 1)

            # Positive 3: `status --check --handoff-dir <done-goal>` on a completed (GOAL_DONE) goal
            # with live agents in herdr-json exits cleanly with 0 without raising KeyError: 'ledger_names'
            goal_done = root / "done-goal"
            goal_done.mkdir(parents=True)
            (goal_done / "ledger.md").write_text(
                "# Goal: done-goal\n- TL: done-goal-goal-tl-r1\n"
                "2026-11-22T01:00:00Z | EVT=DISPATCHED | id=E1 | task=T1 | from=done-goal-goal-tl-r1 | to=done-goal-writer-r1\n"
                "2026-11-22T01:10:00Z | EVT=GOAL_DONE | id=E2 | from=done-goal-goal-tl-r1 | note=Completed\n",
                encoding="utf-8",
            )
            (goal_done / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "T1", "status": "done"}]}),
                encoding="utf-8",
            )
            agents_with_live = Path(tmp) / "agents-live.json"
            agents_with_live.write_text(
                json.dumps(
                    {
                        "agents": [
                            {"name": "unrelated-worker-r1", "status": "working", "cwd": "/tmp/unrelated"},
                            {"name": "done-goal-writer-r1", "status": "done", "cwd": "/tmp/done-goal"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            done_res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--handoff-dir",
                    str(goal_done),
                    "--herdr-json",
                    str(agents_with_live),
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(done_res.returncode, 0, done_res.stderr)
            done_payload = json.loads(done_res.stdout)
            self.assertEqual(done_payload["goal_id"], "done-goal")
            self.assertEqual(done_payload["needs_a_person_count"], 0)
            self.assertTrue(done_payload["healthy"])

            # Counter-Case: invalid flag on `goal-supervisor.py` exits 2 with self-disclosing pointer to ledger.md
            bad_sup = subprocess.run(
                [sys.executable, str(GOAL_SUPERVISOR), "status", "--definitely-invalid-flag"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_sup.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_sup.stderr)
            self.assertLessEqual(len(bad_sup.stderr.strip().splitlines()), 3)

            # Positive 4: `status --check --goal <goal-id>` and `observe/telemetry --goal <goal-id>` resolve via `--handoff-root`
            goal_flag_status = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--handoff-root",
                    str(root),
                    "--goal",
                    "clean-goal",
                    "--herdr-json",
                    str(agents_file),
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(goal_flag_status.returncode, 0, goal_flag_status.stderr)
            self.assertEqual(json.loads(goal_flag_status.stdout)["goal_id"], "clean-goal")

            goal_flag_observe = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "observe",
                    "--handoff-root",
                    str(root),
                    "--goal-id",
                    "clean-goal",
                    "--herdr-json",
                    str(agents_file),
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(goal_flag_observe.returncode, 0, goal_flag_observe.stderr)
            self.assertEqual(json.loads(goal_flag_observe.stdout)["goal_id"], "clean-goal")

            goal_flag_telemetry = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "telemetry",
                    "--handoff-root",
                    str(root),
                    "--goal",
                    "done-goal",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(goal_flag_telemetry.returncode, 0, goal_flag_telemetry.stderr)
            self.assertTrue(json.loads(goal_flag_telemetry.stdout)["goal_done"])

            # Counter-Case: `observe` without `--handoff-dir` or `--goal` exits 2 with <=3-line self-disclosing pointer
            missing_obs_goal = subprocess.run(
                [sys.executable, str(GOAL_SUPERVISOR), "observe", "--json"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(missing_obs_goal.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", missing_obs_goal.stderr)
            self.assertLessEqual(len(missing_obs_goal.stderr.strip().splitlines()), 3)

    def test_ci_monitor_positive_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gh_log = tmp_path / "gh_calls.jsonl"
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
if args[:2] == ["pr", "merge"]:
    print("auto-merge enabled")
    sys.exit(0)
if args[:2] == ["pr", "view"]:
    pr_arg = args[2]
    state_val = os.environ.get("FAKE_PR_STATE", "MERGED")
    if state_val == "OPEN_THEN_MERGED":
        marker = os.environ["GH_LOG"] + ".seen"
        if os.path.exists(marker):
            state_val = "MERGED"
        else:
            open(marker, "w").write("1")
            state_val = "OPEN"
    print(json.dumps({
        "number": int(pr_arg),
        "state": "MERGED" if state_val == "MERGED" else "OPEN",
        "mergedAt": "2026-11-23T00:00:00Z" if state_val == "MERGED" else None,
        "mergeCommit": {"oid": "abc1234def5678"},
        "mergeStateStatus": "CLEAN",
        "headRefOid": os.environ.get("FAKE_HEAD_OID", "abc1234def5678"),
        "headRefName": "feat/demo",
        "statusCheckRollup": [{"name": "verify", "conclusion": "SUCCESS", "state": "SUCCESS"}],
        "url": f"https://github.com/LeePepe/user-skills/pull/{pr_arg}",
    }))
    sys.exit(0)
sys.exit(1)
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            handoff_dir = tmp_path / "handoff" / "demo-ci-goal"
            handoff_dir.mkdir(parents=True)
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "GH_LOG": str(gh_log),
                "FAKE_PR_STATE": "OPEN_THEN_MERGED",
            }

            # Positive 1: positional PR number + optional `--receipt` (handoff-dir default) + `--enable-auto-merge`
            # + `--merge-method squash` + `--max-wait` + `--goal` + `--task` + `--no-cleanup-worktree` + `--json`
            pr_pos = subprocess.run(
                [
                    sys.executable,
                    str(CI_MONITOR),
                    "pr",
                    "226",
                    "--repo",
                    "LeePepe/user-skills",
                    "--enable-auto-merge",
                    "--merge-method",
                    "squash",
                    "--interval",
                    "0",
                    "--max-wait",
                    "600",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--goal",
                    "demo-ci-goal",
                    "--task",
                    "T1",
                    "--no-cleanup-worktree",
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pr_pos.returncode, 0, pr_pos.stderr)
            pr_payload = json.loads(pr_pos.stdout)
            self.assertEqual(pr_payload["status"], "PR_MERGED")
            self.assertEqual(pr_payload["pr"], 226)
            self.assertIsNone(pr_payload["gc_result"])
            expected_receipt = handoff_dir / "receipts" / "ci-monitor-pr-226.md"
            self.assertEqual(pr_payload["receipt"], str(expected_receipt))
            self.assertTrue(expected_receipt.is_file())
            logged_calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(
                any(
                    call[:2] == ["pr", "merge"]
                    and "--auto" in call
                    and "--squash" in call
                    and "--match-head-commit" in call
                    for call in logged_calls
                ),
                logged_calls,
            )

            # Positive 1b: bare `--auto-merge` respects `--merge-method rebase`, and `--head-sha` mismatch
            # aborts with `PR_HEAD_DRIFT` BEFORE invoking `gh pr merge`
            gh_log.write_text("", encoding="utf-8")
            seen_marker = Path(str(gh_log) + ".seen")
            if seen_marker.exists():
                seen_marker.unlink()
            rebase_res = subprocess.run(
                [
                    sys.executable,
                    str(CI_MONITOR),
                    "pr",
                    "226",
                    "--repo",
                    "LeePepe/user-skills",
                    "--auto-merge",
                    "--merge-method",
                    "rebase",
                    "--interval",
                    "0",
                    "--no-cleanup-worktree",
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rebase_res.returncode, 0, rebase_res.stderr)
            rebase_calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(
                any(call[:2] == ["pr", "merge"] and "--rebase" in call for call in rebase_calls),
                rebase_calls,
            )

            gh_log.write_text("", encoding="utf-8")
            if seen_marker.exists():
                seen_marker.unlink()
            drift_res = subprocess.run(
                [
                    sys.executable,
                    str(CI_MONITOR),
                    "pr",
                    "226",
                    "--repo",
                    "LeePepe/user-skills",
                    "--head-sha",
                    "deadbeef00000000",
                    "--enable-auto-merge",
                    "--no-cleanup-worktree",
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(drift_res.returncode, 1)
            self.assertEqual(json.loads(drift_res.stdout)["status"], "PR_HEAD_DRIFT")
            drift_calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertFalse(any(call[:2] == ["pr", "merge"] for call in drift_calls), drift_calls)

            # Positive 2: positional PR URL auto-extracts PR number + infers `--repo` + `--auto-merge squash` + pre-subcommand `--json`
            gh_log.write_text("", encoding="utf-8")
            if seen_marker.exists():
                seen_marker.unlink()
            pr_url_res = subprocess.run(
                [
                    sys.executable,
                    str(CI_MONITOR),
                    "--json",
                    "pr",
                    "https://github.com/LeePepe/user-skills/pull/226",
                    "--auto-merge",
                    "squash",
                    "--enable-auto",
                    "--interval",
                    "0",
                    "--no-cleanup-worktree",
                    "--out",
                    str(tmp_path / "url-receipt.md"),
                ],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pr_url_res.returncode, 0, pr_url_res.stderr)
            url_payload = json.loads(pr_url_res.stdout)
            self.assertEqual(url_payload["repo"], "LeePepe/user-skills")
            self.assertEqual(url_payload["pr"], 226)

            # Positive 3: Layer-3 soft-crystallized `checks` subcommand (and `pr-checks` alias) exits 0 with facts-only JSON
            env_open = {**env, "FAKE_PR_STATE": "OPEN"}
            checks_res = subprocess.run(
                [
                    sys.executable,
                    str(CI_MONITOR),
                    "checks",
                    "https://github.com/LeePepe/user-skills/pull/226",
                    "--json",
                ],
                cwd=tmp_path,
                env=env_open,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(checks_res.returncode, 0, checks_res.stderr)
            checks_payload = json.loads(checks_res.stdout)
            self.assertTrue(checks_payload["ok"])
            self.assertEqual(checks_payload["gate_tier"], "soft_advisory_exit_0")
            self.assertEqual(checks_payload["pr"], 226)
            self.assertEqual(checks_payload["repo"], "LeePepe/user-skills")
            self.assertEqual(len(checks_payload["checks"]), 1)

            alias_checks = subprocess.run(
                [sys.executable, str(CI_MONITOR), "pr-checks", "226", "--repo", "LeePepe/user-skills"],
                cwd=tmp_path,
                env=env_open,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(alias_checks.returncode, 0, alias_checks.stderr)
            self.assertEqual(json.loads(alias_checks.stdout)["gate_tier"], "soft_advisory_exit_0")

            # Counter-Case 1: invalid flag exits 2 with <=3 stderr lines pointing to playbook.md & eval-cases.json
            bad_flag = subprocess.run(
                [sys.executable, str(CI_MONITOR), "pr", "226", "--unknown-flag-xyz"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_flag.returncode, 2)
            self.assertIn("skills/team-lead/references/playbook.md", bad_flag.stderr)
            self.assertIn("skills/team-lead/references/eval-cases.json", bad_flag.stderr)
            self.assertLessEqual(len(bad_flag.stderr.strip().splitlines()), 3)

            # Counter-Case 2: missing PR number/URL exits 2 with <=3 stderr lines pointing to playbook.md
            missing_pr = subprocess.run(
                [sys.executable, str(CI_MONITOR), "pr", "--repo", "LeePepe/user-skills"],
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(missing_pr.returncode, 2)
            self.assertIn("skills/team-lead/references/playbook.md", missing_pr.stderr)
            self.assertLessEqual(len(missing_pr.stderr.strip().splitlines()), 3)

    def test_wave2_ci_summary_cache_and_drawer_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "gh-calls"
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env python3
import json, os
with open(os.environ['GH_CALLS'], 'a', encoding='utf-8') as fh:
    fh.write('1\\n')
print(json.dumps({'number': 7, 'state': 'OPEN', 'mergeStateStatus': 'CLEAN', 'statusCheckRollup': [{'name': 'verify', 'conclusion': 'SUCCESS'}], 'url': 'https://github.com/acme/demo/pull/7'}))
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "GH_CALLS": str(calls),
                "CI_MONITOR_CACHE_PATH": str(root / "checks-cache.json"),
                "CI_MONITOR_CACHE_TTL": "15",
            }
            first = subprocess.run(
                [sys.executable, str(CI_MONITOR), "checks", "7", "--repo", "acme/demo", "--summary"],
                cwd=root, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue(json.loads(first.stdout)["summary"])
            self.assertLessEqual(len(first.stdout.encode()), 20_000)
            second = subprocess.run(
                [sys.executable, str(CI_MONITOR), "checks", "7", "--repo", "acme/demo"],
                cwd=root, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertTrue(json.loads(second.stdout)["cache"]["hit"])
            bypass = subprocess.run(
                [sys.executable, str(CI_MONITOR), "checks", "7", "--repo", "acme/demo", "--no-cache"],
                cwd=root, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bypass.returncode, 0, bypass.stderr)
            self.assertFalse(json.loads(bypass.stdout)["cache"]["hit"])
            self.assertEqual(len(calls.read_text(encoding="utf-8").splitlines()), 2)

            for command, reference in (("worktree-list", "bots-and-agents.md"), ("diff-stat", "playbook.md")):
                invalid = subprocess.run(
                    [sys.executable, str(FEEDBACK_GUARD), command, "--worktree", str(root / "missing")],
                    cwd=REPO_ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(invalid.returncode, 2)
                self.assertIn(f"skills/team-lead/references/{reference}", invalid.stderr)
            timestamp = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "timestamp"],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(timestamp.returncode, 0, timestamp.stderr)
            timestamp_payload = json.loads(timestamp.stdout)
            self.assertRegex(timestamp_payload["local_iso8601"], r"[+-]\d{2}:\d{2}$")
            self.assertIn("utc_epoch", timestamp_payload)

    def test_wave2_contract_anchors_and_executable_eval_replay(self) -> None:
        skill_text = (REPO_ROOT / "skills/team-lead/SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(all(anchor in skill_text for anchor in ("spec.md", "design.md", "briefs/")))
        plugin = json.loads((REPO_ROOT / "skills/team-lead/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(tuple(int(x) for x in plugin["version"].split(".")), (1, 1, 10))
        cases = json.loads((REPO_ROOT / "skills/team-lead/references/eval-cases.json").read_text(encoding="utf-8"))["active_cases"]
        ev003 = next(case for case in cases if case["id"] == "EV-003")
        self.assertIn("cmd", ev003)
        self.assertIn("negative_cmd", ev003)
        self.assertNotIn("file", ev003)
        self.assertNotIn("must_contain", ev003)
        positive = subprocess.run(ev003["cmd"], cwd=REPO_ROOT, shell=True, capture_output=True, text=True, check=False)
        negative = subprocess.run(ev003["negative_cmd"], cwd=REPO_ROOT, shell=True, capture_output=True, text=True, check=False)
        self.assertEqual(positive.returncode, 0, positive.stderr)
        self.assertEqual(negative.returncode, 1)

    def test_wave3_summary_cache_and_drawer_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff" / "summary-goal"
            handoff.mkdir(parents=True)
            (handoff / "ledger.md").write_text(
                "# Goal: summary-goal\n- TL: summary-goal-goal-tl-r1\n"
                "2026-11-30T00:00:00Z | EVT=DISPATCHED | id=E1 | task=T1\n",
                encoding="utf-8",
            )
            agents = root / "agents.json"
            agents.write_text(json.dumps({"agents": []}), encoding="utf-8")
            cache = root / "goal-supervisor-cache.json"
            env = {**os.environ, "GOAL_SUPERVISOR_CACHE_PATH": str(cache), "GOAL_SUPERVISOR_CACHE_TTL": "60"}

            first = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "status", "--summary",
                    "--handoff-dir", str(handoff), "--herdr-json", str(agents),
                ],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            first_payload = json.loads(first.stdout)
            self.assertTrue(first_payload["summary"])
            self.assertLessEqual(len(first.stdout.encode()), 20_000)

            cached = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "status",
                    "--handoff-dir", str(handoff), "--herdr-json", str(agents), "--json",
                ],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertTrue(json.loads(cached.stdout)["cache"]["hit"])

            bypass = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "--no-cache", "status",
                    "--handoff-dir", str(handoff), "--herdr-json", str(agents), "--json",
                ],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bypass.returncode, 0, bypass.stderr)
            self.assertNotIn("cache", json.loads(bypass.stdout))

            (handoff / "ledger.md").write_text("# Goal: summary-goal\nchanged\n", encoding="utf-8")
            invalidated = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "status",
                    "--handoff-dir", str(handoff), "--herdr-json", str(agents), "--json",
                ],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(invalidated.returncode, 0, invalidated.stderr)
            self.assertNotIn("cache", json.loads(invalidated.stdout))

            for script, args, reference in (
                (AUTOPILOT_WATCHDOG, ["check", "--unknown-team-lead-flag"], "playbook-retro-loop.md"),
                (MULTICA_LOOP_RUNNER, ["verify-vpn", "--unknown-team-lead-flag"], "playbook-herdr-sop.md"),
            ):
                bad = subprocess.run(
                    [sys.executable, str(script), *args],
                    cwd=REPO_ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(bad.returncode, 2, bad.stderr)
                self.assertIn(f"skills/team-lead/references/{reference}", bad.stderr)
                self.assertLessEqual(len(bad.stderr.strip().splitlines()), 3)

            for path, drawer in (
                (REPO_ROOT / "skills/team-lead/scripts/herdr-dispatch.sh", "playbook-herdr-sop.md"),
                (REPO_ROOT / "skills/team-lead/scripts/goal-supervisor.py", "playbook-herdr-sop.md"),
                (REPO_ROOT / "skills/team-lead/scripts/multica_loop_runner.py", "playbook-herdr-sop.md"),
                (REPO_ROOT / "skills/team-lead/scripts/feedback_guard.py", "playbook-narrative-extract.md"),
                (REPO_ROOT / "skills/team-lead/scripts/fact_collectors.py", "playbook-narrative-extract.md"),
            ):
                self.assertIn(drawer, path.read_text(encoding="utf-8"))

    def test_linear_sync_positive_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_dir = Path(tmp) / "handoff" / "demo-linear-goal"
            handoff_dir.mkdir(parents=True)
            (handoff_dir / "ledger.md").write_text(
                "# Goal: demo-linear-goal\n- Owner: tianpei\n- Status: in_progress\n\n"
                "## Tasks\n| ID | 依赖 | 标题 | 负责 | 状态 | PR/head |\n"
                "|---|---|---|---|---|---|\n| T1 | — | Demo | writer | in_progress | — |\n",
                encoding="utf-8",
            )

            # Positive 1: `ensure-goal --handoff-dir ... --mode observe --json` + `ensure` alias + positional handoff_dir
            ens_res = subprocess.run(
                [
                    sys.executable,
                    str(LINEAR_SYNC),
                    "ensure-goal",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--project",
                    "user-skills",
                    "--mode",
                    "observe",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ens_res.returncode, 0, ens_res.stderr)
            self.assertTrue(json.loads(ens_res.stdout)["ok"])

            ens_alias = subprocess.run(
                [
                    sys.executable,
                    str(LINEAR_SYNC),
                    "--json",
                    "ensure",
                    str(handoff_dir),
                    "--issue-id",
                    "TIA-99",
                    "--mode",
                    "observe",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ens_alias.returncode, 0, ens_alias.stderr)
            self.assertEqual(json.loads(ens_alias.stdout)["identifier"], "TIA-99")

            # Positive 2: `sync-ledger --dir ... --json` and `sync` alias
            sync_res = subprocess.run(
                [
                    sys.executable,
                    str(LINEAR_SYNC),
                    "sync-ledger",
                    "--dir",
                    str(handoff_dir),
                    "--mode",
                    "observe",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_res.returncode, 0, sync_res.stderr)
            self.assertTrue(json.loads(sync_res.stdout)["ok"])

            sync_alias = subprocess.run(
                [sys.executable, str(LINEAR_SYNC), "sync", str(handoff_dir), "--mode", "observe", "--json"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_alias.returncode, 0, sync_alias.stderr)
            self.assertTrue(json.loads(sync_alias.stdout)["ok"])

            # Counter-Case 1: invalid subcommand/flag exits 2 with <=3 lines pointing to ledger.md
            bad_sub = subprocess.run(
                [sys.executable, str(LINEAR_SYNC), "nonexistent-cmd", "--json"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_sub.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_sub.stderr)
            self.assertLessEqual(len(bad_sub.stderr.strip().splitlines()), 3)

            # Counter-Case 2: `LinearSyncError` (missing handoff directory) exits 2 with Reference: skills/team-lead/references/ledger.md
            bad_dir = subprocess.run(
                [
                    sys.executable,
                    str(LINEAR_SYNC),
                    "ensure-goal",
                    "--handoff-dir",
                    str(Path(tmp) / "missing-handoff-dir"),
                    "--mode",
                    "observe",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_dir.returncode, 2)
            self.assertIn("Reference: skills/team-lead/references/ledger.md", bad_dir.stderr)
            self.assertLessEqual(len(bad_dir.stderr.strip().splitlines()), 3)

    def test_goal_queue_actor_and_head_aliases_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_dir = Path(tmp) / "handoff" / "actor-head-goal"
            handoff_dir.mkdir(parents=True)
            (handoff_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

            subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "enqueue",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--task-id",
                    "T1",
                    "--title",
                    "First",
                    "--paths",
                    "skills/team-lead/scripts/goal-queue.py",
                    "--actor",
                    "demo-writer-r1",
                ],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "enqueue",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--task-id",
                    "T2",
                    "--title",
                    "Second",
                    "--paths",
                    "scripts/test_team_lead_retro.py",
                ],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

            # Positive: `next-wave --actor <agent>` + `set-status --head <sha>` and `--pr-head <sha>` (including pre-subcommand)
            wave = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "next-wave",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--mark-in-progress",
                    "--actor",
                    "wave-actor-r1",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(wave.returncode, 0, wave.stderr)

            head_done = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "set-status",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--task-id",
                    "T1",
                    "--status",
                    "done",
                    "--actor",
                    "wave-actor-r1",
                    "--head",
                    "deadbeef1234",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(head_done.returncode, 0, head_done.stderr)

            pr_head_done = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "--pr-head",
                    "cafebabe5678",
                    "--actor",
                    "wave-actor-r1",
                    "set-status",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--task-id",
                    "T2",
                    "--status",
                    "done",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pr_head_done.returncode, 0, pr_head_done.stderr)

            queue_state = json.loads((handoff_dir / "queue.json").read_text(encoding="utf-8"))
            by_id = {item["task_id"]: item for item in queue_state["tasks"]}
            self.assertEqual(by_id["T1"]["pr"], "deadbeef1234")
            self.assertEqual(by_id["T1"]["owner"], "wave-actor-r1")
            self.assertEqual(by_id["T2"]["pr"], "cafebabe5678")

            # Counter-Case: invalid status value still fails with exit=2 and ledger.md pointer
            bad_status = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_QUEUE),
                    "set-status",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--task-id",
                    "T1",
                    "--status",
                    "not-a-valid-status",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_status.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_status.stderr)

    def test_feedback_guard_and_git_gc_positive_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wt = tmp_path / "wt"
            wt.mkdir()
            clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", str(wt)], env=clean_env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.name", "Bot"], env=clean_env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.email", "bot@example.com"], env=clean_env, check=True)
            (wt / "skills").mkdir()
            (wt / "skills" / "demo.py").write_text("X = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "-A"], env=clean_env, check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-qm", "init"], env=clean_env, check=True)
            subprocess.run(["git", "-C", str(wt), "branch", "-M", "main"], env=clean_env, check=True)
            subprocess.run(["git", "-C", str(wt), "checkout", "-qb", "feat/demo"], env=clean_env, check=True)
            (wt / "skills" / "demo.py").write_text("X = 2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "commit", "-qam", "feat"], env=clean_env, check=True)
            sha = subprocess.run(
                ["git", "-C", str(wt), "rev-parse", "HEAD"],
                env=clean_env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            brief = tmp_path / "brief.md"
            brief.write_text("# Brief\n- **Owned Paths**:\n  - `skills/**`\n", encoding="utf-8")
            receipt = tmp_path / "r10.md"
            receipt.write_text(
                f"# R10\n- Commit SHA: {sha}\n- Role / Model: writer / gpt-5.6-luna\n- V5 Verdict: PASS\n",
                encoding="utf-8",
            )

            # Positive 1: `feedback_guard.py pre-review-check` with `--cwd`, `--brief-file`, `--receipt-file`, `--head-ref HEAD`, `--json`
            fg_ok = subprocess.run(
                [
                    sys.executable,
                    str(FEEDBACK_GUARD),
                    "pre-review-check",
                    "--cwd",
                    str(wt),
                    "--brief-file",
                    str(brief),
                    "--receipt-file",
                    str(receipt),
                    "--head-ref",
                    "HEAD",
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=clean_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fg_ok.returncode, 0, fg_ok.stderr + fg_ok.stdout)
            fg_payload = json.loads(fg_ok.stdout)
            self.assertTrue(fg_payload["ok"])
            self.assertEqual(fg_payload["head_ref"], "HEAD")

            # Counter-Case 1: `feedback_guard.py` invalid flag exits 2 with <=3 lines pointing to eval-cases.json & playbook.md
            fg_bad = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "pre-review-check", "--unknown-flag"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fg_bad.returncode, 2)
            self.assertIn("skills/team-lead/references/eval-cases.json", fg_bad.stderr)
            self.assertIn("skills/team-lead/references/playbook.md", fg_bad.stderr)
            self.assertLessEqual(len(fg_bad.stderr.strip().splitlines()), 3)

            # Positive 2: `git-gc.py task-clean --dry-run --json` accepts `--json`
            gc_ok = subprocess.run(
                [
                    sys.executable,
                    str(GIT_GC),
                    "task-clean",
                    "--repo",
                    str(wt),
                    "--branch",
                    "feat/demo",
                    "--dry-run",
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=clean_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(gc_ok.returncode, 0, gc_ok.stderr)
            self.assertTrue(json.loads(gc_ok.stdout)["ok"])

            # Counter-Case 2: `git-gc.py` invalid flag exits 2 with <=3 lines pointing to playbook.md
            gc_bad = subprocess.run(
                [sys.executable, str(GIT_GC), "task-clean", "--invalid-gc-flag"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(gc_bad.returncode, 2)
            self.assertIn("skills/team-lead/references/playbook.md", gc_bad.stderr)
            self.assertLessEqual(len(gc_bad.stderr.strip().splitlines()), 3)

    def test_team_lead_role_defaults_and_goal_tl_inference_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff" / "demo"
            handoff.mkdir(parents=True)
            (handoff / "spec.md").write_text("# Demo\n", encoding="utf-8")
            (handoff / "ledger.md").write_text("# Ledger\n", encoding="utf-8")
            worktrees = root / "worktrees"
            worktrees.mkdir()
            mock = root / "herdr"
            mock.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                "import sys\n"
                "a = sys.argv[1:]\n"
                "if a[:2] == ['workspace', 'create']:\n"
                " print(json.dumps({'result': {'workspace': {'workspace_id': 'w9'}, 'root_pane': {'pane_id': 'w9:p'}}}))\n"
                "elif a[:2] == ['pane', 'split']:\n"
                " print(json.dumps({'result': {'pane': {'pane_id': 'w9:p'}}}))\n"
                "elif a[:2] == ['agent', 'get']:\n"
                " print(json.dumps({'interactive_ready': True, 'agent_status': 'working'}))\n"
                "else:\n"
                " print(json.dumps({'ok': True}))\n",
                encoding="utf-8",
            )
            mock.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "HERDR_ENV": "1",
                "HERDR_PANE_ID": "p0",
                "HERDR_HANDOFF_ROOT": str(root / "handoff"),
                "HERDR_WORKTREES_ROOT": str(worktrees),
                "HERDR_MOCK_MAGPIE_ONLINE": "1",
                "HERDR_PROMPT_IDLE_GRACE": "0",
            }

            inferred = subprocess.run(
                [str(HERDR_DISPATCH), "--new-workspace", "--role", "team_lead", "--name", "demo-goal-tl-r1"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(inferred.returncode, 0, inferred.stderr)
            inferred_payload = json.loads(inferred.stdout)
            self.assertEqual(inferred_payload["resolved_kind"], "claude")
            self.assertIn("inferred --cwd/--prompt", inferred.stderr)

            for role, expected_kind, name in (("writer", "copilot", "demo-writer"), ("writer_escalated", "codex", "demo-writer-r2")):
                result = subprocess.run(
                    [str(HERDR_DISPATCH), "--new-workspace", "--role", role, "--name", name, "--cwd", str(root), "--prompt", "run"],
                    cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["resolved_kind"], expected_kind)

            missing_spec = subprocess.run(
                [str(HERDR_DISPATCH), "--new-workspace", "--role", "team_lead", "--name", "other-goal-goal-tl-r1"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(missing_spec.returncode, 2)
            self.assertLessEqual(len(missing_spec.stderr.strip().splitlines()), 3)
            self.assertIn("skills/team-lead/references/bots-and-agents.md", missing_spec.stderr)

            missing_both = subprocess.run(
                [str(HERDR_DISPATCH), "--new-workspace", "--name", "demo"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(missing_both.returncode, 2)
            self.assertIn("--kind", missing_both.stderr)
            self.assertLessEqual(len(missing_both.stderr.strip().splitlines()), 3)

    def test_feedback_guard_soft_advisories_and_receipts_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wt = root / "repo"
            wt.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", str(wt)], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.name", "Bot"], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.email", "bot@example.com"], env=env, check=True)
            (wt / "file.txt").write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "file.txt"], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-qm", "init"], env=env, check=True)
            (wt / "file.txt").write_text("dirty  \n", encoding="utf-8")
            soft = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "diff-check", "--worktree", str(wt)],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(soft.returncode, 0, soft.stderr)
            self.assertFalse(json.loads(soft.stdout)["clean"])
            strict = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "diff-check", "--worktree", str(wt), "--strict"],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(strict.returncode, 1)
            receipt_dir = root / "receipts"
            receipt_dir.mkdir()
            (receipt_dir / "writer.md").write_text(
                "# R10\n- Commit SHA: abcdef1234567\n- Role: writer\n- Model: gpt-5.6-luna\n- V5 Verdict: PASS\n",
                encoding="utf-8",
            )
            listed = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "list-receipts", str(receipt_dir)],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(json.loads(listed.stdout)["receipt_count"], 1)
            bad = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "list-receipts", str(root / "missing")],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad.stderr)
            self.assertLessEqual(len(bad.stderr.strip().splitlines()), 3)

    def test_local_hygiene_cache_and_counter_case_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff" / "demo"
            handoff.mkdir(parents=True)
            ledger = handoff / "ledger.md"
            ledger.write_text("# Goal\n", encoding="utf-8")
            for name in ("one", "two"):
                repo = root / name
                repo.mkdir()
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Bot"], check=True)
                subprocess.run(["git", "-C", str(repo), "config", "user.email", "bot@example.com"], check=True)
                (repo / "file.txt").write_text("ok\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(repo), "add", "file.txt"], check=True)
                subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
            args = [sys.executable, str(REPO_ROOT / "skills/team-lead/scripts/local_hygiene_patrol.py"), "scan", "--dev-root", str(root), "--handoff-root", str(root / "handoff"), "--repos", "one,two"]
            uncached = subprocess.run(args + ["--no-cache"], capture_output=True, text=True, check=False)
            self.assertEqual(uncached.returncode, 0, uncached.stderr)
            cached = subprocess.run(args, capture_output=True, text=True, check=False)
            self.assertEqual(cached.returncode, 0, cached.stderr)
            cached_repeat = subprocess.run(args, capture_output=True, text=True, check=False)
            self.assertEqual(cached_repeat.returncode, 0, cached_repeat.stderr)
            ledger.write_text("# Goal\nchanged\n", encoding="utf-8")
            invalidated = subprocess.run(args, capture_output=True, text=True, check=False)
            self.assertEqual(invalidated.returncode, 0, invalidated.stderr)
            bad = subprocess.run(args + ["--unknown"], capture_output=True, text=True, check=False)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("skills/team-lead/references/bots-and-agents.md", bad.stderr)
            self.assertLessEqual(len(bad.stderr.strip().splitlines()), 3)

    def test_wave4_watch_workflow_json_and_pre_review_cache_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff"
            for name in ("g1", "g2"):
                goal = handoff / name
                goal.mkdir(parents=True)
                (goal / "ledger.md").write_text(f"# Goal: {name}\n", encoding="utf-8")
            agents = root / "agents.json"
            agents.write_text(json.dumps({"agents": []}), encoding="utf-8")
            root_watch = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "watch",
                    "--handoff-root", str(handoff), "--interval", "1", "--max-wait", "0",
                    "--herdr-json", str(agents), "--json", "--summary",
                ],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(root_watch.returncode, 0, root_watch.stderr)
            self.assertEqual(json.loads(root_watch.stdout)["goals_count"], 2)
            invalid_watch = subprocess.run(
                [
                    sys.executable, str(GOAL_SUPERVISOR), "watch",
                    "--handoff-dir", str(root / "missing-goal"), "--max-wait", "0", "--json",
                ],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(invalid_watch.returncode, 2)
            self.assertIn("Reference:", invalid_watch.stderr)
            self.assertLessEqual(len(invalid_watch.stderr.strip().splitlines()), 3)

            bin_dir = root / "bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:2] == ["run", "list"]:
    print(json.dumps([{"databaseId": 901, "headSha": "abc123", "status": "completed", "createdAt": "2026-12-01T00:00:00Z"}]))
elif args[:2] == ["run", "view"]:
    print(json.dumps({"status": "completed", "conclusion": "success", "jobs": [], "headSha": "abc123", "url": "https://github.com/acme/demo/actions/runs/901"}))
else:
    print("")
""",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            workflow = subprocess.run(
                [
                    sys.executable, str(CI_MONITOR), "workflow", "--repo", "acme/demo",
                    "--workflow", "ci.yml", "--ref", "feat/demo", "--interval", "0",
                    "--timeout", "0", "--no-cleanup-worktree",
                ],
                cwd=REPO_ROOT,
                env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(workflow.returncode, 0, workflow.stderr)
            self.assertEqual(json.loads(workflow.stdout)["status"], "WORKFLOW_SUCCESS")

            inspect = subprocess.run(
                [
                    sys.executable, str(FEEDBACK_GUARD), "inspect-json",
                    "--file", str(REPO_ROOT / "skills/team-lead/references/eval-cases.json"),
                    "--key", "active_cases[0].id",
                ],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(inspect.returncode, 0, inspect.stderr)
            self.assertTrue(json.loads(inspect.stdout)["found"])
            corrupt = root / "broken.json"
            corrupt.write_text("{", encoding="utf-8")
            bad_inspect = subprocess.run(
                [sys.executable, str(FEEDBACK_GUARD), "json-facts", "--file", str(corrupt)],
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad_inspect.returncode, 2)
            self.assertIn("skills/team-lead/references/ledger.md", bad_inspect.stderr)
            self.assertLessEqual(len(bad_inspect.stderr.strip().splitlines()), 3)

            wt = root / "repo"
            wt.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", str(wt)], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.name", "Bot"], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "config", "user.email", "bot@example.com"], env=env, check=True)
            (wt / "tracked.txt").write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "tracked.txt"], env=env, check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-qm", "base"], env=env, check=True)
            sha = subprocess.run(
                ["git", "-C", str(wt), "rev-parse", "HEAD"], env=env,
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            brief = root / "brief.md"
            brief.write_text("# Brief\n## Owned Paths\n- tracked.txt\n", encoding="utf-8")
            receipt = root / "receipt.md"
            receipt.write_text(
                f"# R10\n- Commit SHA: {sha}\n- Role / Model: writer / gpt-5.6-luna\n- V5 Verdict: PASS\n",
                encoding="utf-8",
            )
            cache_env = {**env, "FEEDBACK_GUARD_CACHE_PATH": str(root / "feedback-cache.json")}
            pre_args = [
                sys.executable, str(FEEDBACK_GUARD), "pre-review-check",
                "--worktree", str(wt), "--brief", str(brief), "--receipt", str(receipt),
                "--base-ref", "HEAD",
            ]
            first = subprocess.run(pre_args, env=cache_env, capture_output=True, text=True, check=False)
            self.assertEqual(first.returncode, 0, first.stderr)
            second = subprocess.run(pre_args, env=cache_env, capture_output=True, text=True, check=False)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertTrue(json.loads(second.stdout)["cache"]["hit"])
            (wt / "tracked.txt").write_text("dirty\n", encoding="utf-8")
            invalidated = subprocess.run(pre_args, env=cache_env, capture_output=True, text=True, check=False)
            self.assertEqual(invalidated.returncode, 1)
            self.assertFalse(json.loads(invalidated.stdout).get("cache", {}).get("hit", False))
            self.assertLessEqual(len(GOAL_SUPERVISOR.read_text(encoding="utf-8").splitlines()), 1595)
            self.assertLessEqual(len(CI_MONITOR.read_text(encoding="utf-8").splitlines()), 790)
            self.assertLessEqual(len(FEEDBACK_GUARD.read_text(encoding="utf-8").splitlines()), 1395)

    def test_wave8_goal_supervisor_symlink_skip_ghost_resolution_dedupe_and_real_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real_handoff = base / "real_handoff"
            real_handoff.mkdir()
            root_link = base / "handoff_link"
            root_link.symlink_to(real_handoff)

            # 1. Valid goal with out-of-order REVIEW_FAIL -> REVIEW_PASS -> REVIEW_FAIL -> DONE + Tasks table done
            goal_done_task = real_handoff / "aidata-cloud-sync-fast-skip"
            goal_done_task.mkdir()
            (goal_done_task / "ledger.md").write_text(
                "# Goal: aidata-cloud-sync-fast-skip\n"
                "- TL: aidata-cloud-sync-fix-tl-r1\n\n"
                "## Tasks\n"
                "| ID | 依赖 | 标题 | 负责 | 状态 | PR/head |\n"
                "|---|---|---|---|---|---|\n"
                "| T1-aidata-cloud-sync-and-stage3-fix | — | Fix cloud sync | tl | done | #356 |\n\n"
                "## Events\n"
                "- 2026-12-04T06:32:26+08:00 | EVT=REVIEW_FAIL | id=E7 | task=T1-aidata-cloud-sync-and-stage3-fix | note=V5=FAIL round 1\n"
                "- 2026-12-04T06:50:59+08:00 | EVT=REVIEW_PASS | id=E11 | task=T1-aidata-cloud-sync-and-stage3-fix | note=V5=PASS\n"
                "- 2026-12-04T06:33:43+08:00 | EVT=REVIEW_FAIL | id=E9 | task=T1-aidata-cloud-sync-and-stage3-fix | note=early out-of-order REVIEW_FAIL\n"
                "- 2026-12-04T06:56:34+08:00 | EVT=DONE | id=E12 | task=T1-aidata-cloud-sync-and-stage3-fix | note=Merged PR #356\n",
                encoding="utf-8",
            )
            (goal_done_task / "queue.json").write_text(
                json.dumps(
                    {
                        "tasks": [
                            {
                                "task_id": "T1-aidata-cloud-sync-and-stage3-fix",
                                "status": "done",
                                "mandate": {"accepted_at": "2026-12-04T05:32:42+08:00"},
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Symlink alias pointing to goal_done_task + briefs / underscore non-goal dirs (must be skipped)
            (real_handoff / "tia-464-xhs-ops").symlink_to(goal_done_task)
            for ignored in ("briefs", "_watch"):
                ig_dir = real_handoff / ignored
                ig_dir.mkdir()
                (ig_dir / "ledger.md").write_text(
                    "- 2026-12-04T01:00:00Z | EVT=NEED_GO | id=E1 | note=should be ignored\n",
                    encoding="utf-8",
                )

            # 2. Counter-case: REVIEW_FAIL -> REVIEW_PASS -> new REVIEW_FAIL on an in_progress task MUST remain active,
            #    and duplicate REVIEW_FAIL / TASK_BLOCKED + queue.json blocked must dedupe by (goal_id, task_id, action)
            #    with real non-zero age_sec fallback from file mtime / accepted_at.
            goal_active = real_handoff / "linear-bot-bridge"
            goal_active.mkdir()
            ledger_active = goal_active / "ledger.md"
            ledger_active.write_text(
                "# Goal: linear-bot-bridge\n"
                "- TL: linear-bot-bridge-goal-tl-r1\n"
                "- EVT=TASK_BLOCKED | task=T1-linear-bot-bridge | note=short note\n"
                "- 2026-12-04T01:00:00Z | EVT=REVIEW_FAIL | id=E1 | task=T2-review | note=first fail\n"
                "- 2026-12-04T01:10:00Z | EVT=REVIEW_PASS | id=E2 | task=T2-review | note=pass r1\n"
                "- 2026-12-04T01:20:00Z | EVT=REVIEW_FAIL | id=E3 | task=T2-review | note=new regression fail\n"
                "- 2026-12-04T01:25:00Z | EVT=REVIEW_FAIL | id=E4 | task=T2-review | note=new regression fail with richer summary details\n",
                encoding="utf-8",
            )
            queue_active = goal_active / "queue.json"
            queue_active.write_text(
                json.dumps(
                    {
                        "tasks": [
                            {
                                "task_id": "T1-linear-bot-bridge",
                                "status": "blocked",
                                "note": "Code accepted; live ingress rejected by Linear App user not valid",
                                "mandate": {"accepted_at": "2026-12-04T00:30:00Z"},
                            },
                            {
                                "task_id": "T2-review",
                                "status": "in_progress",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            past_epoch = 1796342400  # 2026-12-04T00:00:00Z
            os.utime(ledger_active, (past_epoch, past_epoch))
            os.utime(queue_active, (past_epoch, past_epoch))

            agents_file = base / "agents.json"
            agents_file.write_text(json.dumps({"agents": []}), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable,
                    str(GOAL_SUPERVISOR),
                    "status",
                    "--check",
                    "--no-cache",
                    "--handoff-root",
                    str(root_link),
                    "--herdr-json",
                    str(agents_file),
                    "--now",
                    "2026-12-04T02:00:00Z",
                    "--json",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 1, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["system"]["active_goals_count"], 2)
            needs = payload["needs_a_person"]
            goal_ids = {item["goal_id"] for item in needs}
            self.assertNotIn("tia-464-xhs-ops", goal_ids)
            self.assertNotIn("briefs", goal_ids)
            self.assertNotIn("_watch", goal_ids)

            # Completed task T1-aidata-cloud-sync-and-stage3-fix has zero ghost review items; only queue drained review remains
            aidata_items = [item for item in needs if item["goal_id"] == "aidata-cloud-sync-fast-skip"]
            self.assertEqual(len(aidata_items), 1, aidata_items)
            self.assertEqual(aidata_items[0]["task_id"], "")
            self.assertEqual(aidata_items[0]["action"], "review")
            self.assertGreater(aidata_items[0]["age_sec"], 0)

            # linear-bot-bridge T1 blocked is deduplicated to 1 entry and T2-review post-pass REVIEW_FAIL is preserved and deduplicated to 1 entry
            lbb_blocked = [
                item for item in needs if item["goal_id"] == "linear-bot-bridge" and item["task_id"] == "T1-linear-bot-bridge"
            ]
            self.assertEqual(len(lbb_blocked), 1, lbb_blocked)
            self.assertEqual(lbb_blocked[0]["action"], "blocked")
            self.assertIn("Code accepted; live ingress rejected", lbb_blocked[0]["summary"])
            self.assertGreater(lbb_blocked[0]["age_sec"], 0)

            lbb_review = [
                item for item in needs if item["goal_id"] == "linear-bot-bridge" and item["task_id"] == "T2-review"
            ]
            self.assertEqual(len(lbb_review), 1, lbb_review)
            self.assertEqual(lbb_review[0]["action"], "review")
            self.assertIn("richer summary details", lbb_review[0]["summary"])
            self.assertEqual(lbb_review[0]["age_sec"], 2100)


if __name__ == "__main__":
    unittest.main()
