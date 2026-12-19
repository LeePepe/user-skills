"""Six isolated replay groups; all host effects are fixtures, not live dispatch.

Source rows: us-task-decomp E20-E22/E41-E43, voice-ux-loop T1
E32/E38/E47/E49/E138/E141/E146, and the VoxKit R9 10:57 review.
Paths, identities, commit/spec hashes and remote references are abstracted.
"""
import concurrent.futures
from contextlib import closing
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/team-lead/scripts"
QUEUE = SCRIPTS / "goal-queue.py"
SUPERVISOR = SCRIPTS / "goal-supervisor.py"
DISPATCH = SCRIPTS / "herdr-dispatch.sh"
PREFLIGHT = ROOT / "skills/m2-dispatcher/scripts/m2_preflight.py"
sys.path.insert(0, str(SCRIPTS))
import workflow_state as workflow  # noqa: E402

SPEC_OLD, SPEC_NEW = "a" * 64, "b" * 64
NOW = "2026-12-14T01:00:00+00:00"
DIAGNOSTICS = ("stalled", "stale_actor", "repeated_failure", "remaining_repair_rounds")
MONITOR_NOTE = "PR_407 opened; verify pending WORKFLOW_TIMEOUT; no PR_CHECK_FAILED evidence"
REPLAY_407 = [
    f"- 2026-12-13T18:40:00+08:00 | EVT=DISPATCHED | id=E19 | task=TK3 | actor=writer-old | spec_sha={SPEC_OLD}",
    "- 2026-12-13T18:43:00+08:00 | EVT=PR_MONITOR | id=E20 | task=TK3 | ref=receipts/ci-monitor-pr-407.md | note=" + MONITOR_NOTE,
    "- 2026-12-13T18:44:00+08:00 | EVT=GOAL_DONE | id=E21 | actor=tl-old | ref=receipt.md | note=tasks done; PR retained for Owner and CI closeout",
    f"- 2026-12-13T20:10:04+08:00 | EVT=DISPATCHED | id=E22 | task=TK3 | actor=writer-current | spec_sha={SPEC_NEW} | note=Reopened after premature GOAL_DONE: O1-O7 audit found missing skill routes, bounded replan/guard enforcement, M2 nonblocking proof, and JEV evaluation; CI failed on fixture cleanup.",
    f"- 2026-12-13T21:07:11+08:00 | EVT=TASK_BLOCKED | id=E41 | task=TK4 | spec_sha={SPEC_NEW} | note=Independent final V1-V5 review FAIL: M2 preflight accepts incomplete decomposition metadata; no further V3 round authorized.",
    f"- 2026-12-13T21:07:11+08:00 | EVT=TASK_BLOCKED | id=E42 | task=TK5 | spec_sha={SPEC_NEW} | note=Independent final V1-V5 review FAIL: simple-request guard bypass and replan limits bypassed when problem_id is omitted; no further V3 round authorized.",
    f"- 2026-12-13T21:07:11+08:00 | EVT=TASK_BLOCKED | id=E43 | task=TK6 | spec_sha={SPEC_NEW} | note=Independent final V1-V5 review FAIL: required 60/20/15/5 budget allocation and production JEV adapter are not implemented; no further V3 round authorized.",
]
T1_NOTES = {
    "E32": "Independent review has no P1/P0; two P2 remain for revised-prefix reconciliation and preserving final user mute choice. Repair requested before acceptance.",
    "E38": "Independent final review has no P1/P0; two P2 remain for same-length snapshot revision boundary detection and provisional dictionary retention before repeat threshold.",
    "E47": "Independent review found P1 learned source/replacement text entering remote customPrompt; P2 reducer ordering and conflicting dictionary mappings. Repair required; no PR.",
    "E49": "Independent review found P1 default streaming dictionary application missing, P1 fallback remote prompt privacy violation, and P2 unknown app focus fail-open. Repair requested; no PR.",
    "E138": "Required scripts/verify app-python failed: quick-record release probe fake lacks pending press app and setPressTimeApplication seam. Restore compatibility and rerun verify.",
    "E141": "verify rerun failed: quick_record_release probe lacks FocusedApplicationIdentity type; add minimal probe-compatible seam and rerun ./scripts/verify.",
    "E146": "verify failed: quick_record_release probe references unavailable MacOSAccessibilityService; add minimal probe-compatible seam and rerun ./scripts/verify.",
}


class ReplayHarness(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.handoff = self.root / "handoff"
        self.handoff.mkdir()
        self.agents = self.root / "agents.json"
        self.agents.write_text('{"agents":[]}', encoding="utf-8")
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("HERDR_", "GTT_"))}
        self.env.update(HOME=str(self.root / "home"), GTT_AUTO_NOTIFY="0", GTT_LINEAR_SYNC="0",
                        GTT_WORKTREE_GC="0", GOAL_SUPERVISOR_CACHE_TTL="0")
        Path(self.env["HOME"]).mkdir()

    def cli(self, script, *args, code=0, env=None):
        command = [str(script)] if script.suffix == ".sh" else [sys.executable, str(script)]
        result = subprocess.run([*command, *map(str, args)], cwd=ROOT, env=env or self.env,
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.strip().startswith("{") else result

    def goal(self, name="replay", rows=(), rounds=2):
        goal = self.handoff / name
        goal.mkdir()
        (goal / "spec.md").write_text("# Goal\nExercise the bounded workflow.\n", encoding="utf-8")
        self.write_rows(goal, rows)
        self.q(goal, "init-goal", "--authorized-rounds", rounds)
        return goal

    def write_rows(self, goal, rows):
        (goal / "ledger.md").write_text(
            f"# Goal: {goal.name}\n- TL: {goal.name}-goal-tl-r1\n## Tasks\n## Events\n"
            + "\n".join(rows) + "\n", encoding="utf-8")

    def q(self, goal, command, *args, code=0):
        return self.cli(QUEUE, command, "--handoff-dir", goal, *args, code=code)

    def s(self, goal, command, *args, code=0):
        flags = [] if command == "telemetry" else ["--herdr-json", self.agents, "--now", NOW]
        # telemetry has no clock flag; fixture times are deliberately older than its stall TTL.
        return self.cli(SUPERVISOR, command, "--handoff-dir", goal, *flags, *args, "--no-cache", "--json", code=code)

    def enqueue(self, goal, task="T1", **fields):
        return self.q(goal, "enqueue", "--batch-json", json.dumps([{
            "task_id": task, "repo": "example/replay", "paths": ["src/state.py"], **fields,
        }]))

    def queue(self, goal):
        return json.loads((goal / "queue.json").read_text(encoding="utf-8"))

    def status(self, goal, status, *args, task="T1", code=0):
        return self.q(goal, "set-status", "--task-id", task, "--status", status, *args, code=code)

    def start(self, goal, task="T1"):
        self.enqueue(goal, task)
        return self.q(goal, "next-wave", "--mark-in-progress")


class Replay407Tests(ReplayHarness):
    def test_e21_e22_e41_to_e43_and_late_callbacks_agree_at_every_cli(self):
        goal = self.goal("replay-407", REPLAY_407 + [
            f"- 2026-12-13T21:08:00+08:00 | EVT=DONE | task=TK4 | execution_epoch=0 | actor=writer-old | spec_sha={SPEC_OLD}",
            f"- 2026-12-13T21:09:00+08:00 | EVT=GOAL_DONE | actor=tl-old | spec_sha={SPEC_OLD}",
            f"- 2026-12-13T21:10:00+08:00 | EVT=DONE | task=TK5 | actor=writer-old",
            f"- 2026-12-13T21:11:00+08:00 | EVT=DONE | task=TK6 | spec_sha={SPEC_OLD}",
            "- 2026-12-13T21:12:00+08:00 | EVT=DONE | task=TK4",
        ])
        for command in ("status", "scan", "observe", "watch", "telemetry"):
            with self.subTest(command=command):
                result = self.s(goal, command)
                self.assertFalse(result["healthy"])
                self.assertEqual(result["status"], "blocked")
                self.assertTrue(result["stale_actor"])
                for key in DIAGNOSTICS:
                    self.assertIn(key, result)
        checked = self.s(goal, "status", "--check", code=1)
        self.assertEqual(checked["system"]["healthy_goals_count"], 0)
        reduced = checked["states"][0]
        self.assertEqual(reduced["epoch"], 1)
        self.assertEqual({row["event_id"] for row in reduced["unresolved_events"]}, {"E41", "E42", "E43"})
        self.assertEqual(len(reduced["stale_callbacks"]), 5)
        self.assertFalse(reduced["goal_is_done"])

    def test_pending_monitor_queue_and_evidence_all_block_false_closeout(self):
        goal = self.goal("pending-407", REPLAY_407[:3])
        initial = self.s(goal, "status")
        state = initial["states"][0]
        self.assertEqual(state["events"][1]["note"], MONITOR_NOTE)
        self.assertEqual((state["goal_is_done"], state["healthy"], state["status"]), (False, False, "needs_verification"))
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write("- 2026-12-13T19:00:00+08:00 | EVT=PR_CHECKS_GREEN | pr=example/replay#407\n")
        self.assertTrue(self.s(goal, "status", "--check")["healthy"])
        self.enqueue(goal)
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write("- 2026-12-13T19:02:00+08:00 | EVT=GOAL_DONE | execution_epoch=1\n")
        state = self.s(goal, "status", "--check", code=1)["states"][0]
        self.assertEqual(state["status"], "needs_verification")
        queue = self.queue(goal)
        queue["tasks"][0].update(status="done", acceptance_evidence=[])
        (goal / "queue.json").write_text(json.dumps(queue), encoding="utf-8")
        self.assertTrue(self.s(goal, "status", "--check", code=1)["states"][0]["diagnostics"]["queue"]["missing_evidence"])

    def test_resolution_is_scoped_and_success_clears_failure_and_pending(self):
        goal = self.goal("resolution")
        rows = [
            "- 2026-12-13T10:00:00Z | EVT=TASK_BLOCKED | id=E1 | problem_id=p1",
            "- 2026-12-13T10:01:00Z | EVT=TASK_BLOCKED | id=E2 | problem_id=p2",
            "- 2026-12-13T10:02:00Z | EVT=RESOLVED | id=E1 | problem_id=p1",
        ]
        state = workflow.reduce_events(goal, rows)
        self.assertEqual([row["problem_id"] for row in state.unresolved_events], ["p2"])
        rows += [
            "- 2026-12-13T10:03:00Z | EVT=RESOLVED | resolves=E2 | problem_id=p2",
            "- 2026-12-13T10:04:00Z | EVT=TEST_FAILED | task=T1",
            "- 2026-12-13T10:05:00Z | EVT=DONE | task=T1",
            "- 2026-12-13T10:06:00Z | EVT=PR_MONITOR | note=PR_407 pending",
            "- 2026-12-13T10:07:00Z | EVT=PR_MERGED | pr=example/replay#407",
            "- 2026-12-13T10:08:00Z | EVT=CANCELLED | task=T2",
            "- 2026-12-13T10:09:00Z | EVT=GOAL_DONE",
        ]
        self.write_rows(goal, rows)
        self.assertTrue(self.s(goal, "status", "--check")["states"][0]["goal_is_done"])
        self.assertEqual(self.s(goal, "watch")["reason"], "GOAL_DONE")

    def test_current_epoch_success_closes_but_old_queue_callback_cannot(self):
        goal = self.goal("current-epoch")
        self.start(goal)
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write(f"- 2026-12-14T00:00:00Z | EVT=GOAL_REOPENED | execution_epoch=1 | spec_sha={SPEC_NEW}\n"
                         f"- 2026-12-14T00:01:00Z | EVT=DISPATCHED | task=T1 | actor=writer-current | spec_sha={SPEC_NEW}\n")
        self.status(goal, "done", "--execution-epoch", "0", code=2)
        self.assertEqual(self.queue(goal)["tasks"][0]["status"], "in_progress")
        self.status(goal, "done", "--execution-epoch", "1")
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write(f"- 2026-12-14T00:02:00Z | EVT=GOAL_DONE | execution_epoch=1 | spec_sha={SPEC_NEW}\n")
        self.assertTrue(self.s(goal, "status", "--check")["states"][0]["goal_is_done"])


class ReplayLineageTests(ReplayHarness):
    def test_rename_supersede_restart_preserve_identity_and_spent_authorization(self):
        goal = self.goal("before-rename")
        self.start(goal)
        self.status(goal, "changes_requested", "--severity", "P1", "--pr", "example/replay#7")
        original = self.queue(goal)
        renamed = goal.with_name("after-rename")
        goal.rename(renamed)
        self.q(renamed, "init-goal")
        self.assertEqual(self.queue(renamed)["problem_id"], original["problem_id"])
        self.assertEqual(self.queue(renamed)["authorization_budget"], original["authorization_budget"])
        self.cli(PREFLIGHT, "supersede-goal", "--old-handoff", renamed, "--new-goal", "successor", "--apply", "--json")
        self.cli(PREFLIGHT, "supersede-goal", "--old-handoff", renamed, "--new-goal", "successor", "--apply", "--json")
        successor = renamed.parent / "successor"
        self.q(successor, "init-goal")
        inherited = self.queue(successor)
        self.assertEqual(inherited["problem_id"], original["problem_id"])
        self.assertEqual(inherited["authorization_budget"], original["authorization_budget"])
        self.assertEqual(inherited["execution_epoch"], 1)
        self.q(successor, "init-goal", "--authorized-rounds", "3", code=2)
        header = (successor / "ledger.md").read_text(encoding="utf-8").split("## Tasks")[0]
        self.assertIn(original["problem_id"], header)
        self.assertIn("authorization_budget:", header)
        with closing(sqlite3.connect(renamed / "state.sqlite")) as db:
            self.assertEqual(json.loads(db.execute("SELECT value FROM meta WHERE key='problem_id'").fetchone()[0]), original["problem_id"])
            self.assertEqual(db.execute("SELECT status FROM tasks WHERE task_id='T1'").fetchone()[0], "cancelled")

    def test_equivalent_replans_stop_and_only_two_substantive_replans_are_admitted(self):
        goal = self.goal("replan")
        self.start(goal)
        original = self.queue(goal)["authorization_budget"]
        duplicate = self.q(goal, "enqueue", "--task-id", "T-renamed", "--repo", "example/replay",
                           "--paths", "src/state.py", "--replacement-of", "T1", code=2)
        self.assertIn("equivalent_replan", duplicate.stderr)
        self.enqueue(goal, "T2", replacement_of="T1", approach="use a transaction")
        event = self.root / "event.json"
        event.write_text(json.dumps({
            "id": "T3", "source": "fixture", "actor": "current_user", "thread": "replan",
            "human": True, "addressed": "tl", "at": NOW, "text": "Split transaction ownership",
            "meta": {"replacement_of": "T2", "repo": "example/replay", "paths": ["src/state.py"], "approach": "separate transaction owner"},
        }), encoding="utf-8")
        self.q(goal, "receive", "--file", event)
        third = self.q(goal, "enqueue", "--batch-json", json.dumps([{
            "task_id": "T4", "replacement_of": "T3", "repo": "example/replay",
            "paths": ["src/state.py"], "approach": "a third new architecture",
        }]), code=2)
        self.assertIn("replan_budget_exhausted", third.stderr)
        budget = self.queue(goal)["authorization_budget"]
        self.assertEqual(budget["replan_rounds"], 2)
        for key in ("authorized_rounds", "repair_rounds_used", "remaining_repair_rounds"):
            self.assertEqual(budget[key], original[key])

    def test_callback_identity_binds_task_epoch_and_round_not_pr_url(self):
        goal = self.goal("same-pr")
        self.start(goal)
        first = self.status(goal, "changes_requested", "--pr", "example/replay#7", "--note", "P1 candidate blocked", "--event-id", "review")
        self.assertEqual(first["status"], "changes_requested")
        before = self.queue(goal)["authorization_budget"]
        duplicate = self.status(goal, "changes_requested", "--pr", "example/replay#7", "--note", "P1 candidate blocked", "--event-id", "review")
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(self.queue(goal)["authorization_budget"], before)
        self.status(goal, "in_progress")
        second = self.status(goal, "changes_requested", "--pr", "example/replay#7", "--note", "P1 candidate blocked", "--event-id", "review")
        self.assertEqual(second["event"], "AWAITING_AUTHORIZATION")
        self.assertEqual(second["status"], "blocked")
        stale = self.status(goal, "changes_requested", "--round-index", "1", "--execution-epoch", "0", code=2)
        self.assertIn("stale callback", stale.stderr)
        queue = {"authorization_budget": {"authorized_rounds": 4}}
        workflow.claim_initial_round(queue)
        self.assertTrue(workflow.consume_repair_round(queue, "T1", 0, "same", 1))
        self.assertTrue(workflow.consume_repair_round(queue, "T2", 0, "same", 1))
        self.assertTrue(workflow.consume_repair_round(queue, "T1", 1, "same", 1))
        self.assertEqual(queue["authorization_budget"]["remaining_repair_rounds"], 0)

    def test_omitting_replacement_hint_or_renaming_cannot_bypass_replan_guard(self):
        goal = self.goal("implicit-replan")
        self.start(goal)
        self.status(goal, "blocked", "--note", "required acceptance failed")
        result = self.q(goal, "enqueue", "--batch-json", json.dumps([{
            "task_id": "renamed", "title": "different words", "repo": "example/replay",
            "paths": ["src/state.py"],
        }]), code=2)
        self.assertIn("equivalent_replan", result.stderr)
        self.assertEqual(len(self.queue(goal)["tasks"]), 1)


class ReplaySingleRoundTests(ReplayHarness):
    def test_voxkit_r9_first_review_failure_stops_all_writer_entrypoints(self):
        goal = self.goal("voxkit-r9", rounds=1)
        wave = self.start(goal)
        self.assertEqual(wave["remaining_repair_rounds"], 0)
        self.assertTrue(self.queue(goal)["authorization_budget"]["initial_round_claimed"])
        result = self.status(goal, "changes_requested", "--pr", "example/replay#7",
                             "--note", "R9 10:57 independent review: changes_requested; 3 P1 findings")
        self.assertEqual((result["status"], result["event"]), ("blocked", "AWAITING_AUTHORIZATION"))
        self.assertIn("EVT=AWAITING_AUTHORIZATION", (goal / "ledger.md").read_text(encoding="utf-8"))
        self.status(goal, "in_progress", code=2)
        self.enqueue(goal, "unrelated-task", paths=["src/other.py"])
        self.assertEqual(self.q(goal, "next-wave", "--mark-in-progress")["selected_wave"], [])
        denied = self.cli(DISPATCH, "--role", "writer", "--name", "voxkit-r9-writer-r2",
                          "--cwd", self.root, "--prompt", "must not run", "--handoff-dir", goal,
                          env={**self.env, "HERDR_AGENT_ROLE": "m1"}, code=1)
        self.assertIn("AWAITING_AUTHORIZATION", denied.stderr)
        self.assertEqual(self.s(goal, "watch")["reason"], "NEED_DECISION")
        with closing(sqlite3.connect(goal / "state.sqlite")) as db:
            self.assertEqual(db.execute("SELECT is_active FROM tasks WHERE task_id='T1'").fetchone()[0], 0)

    def test_concurrent_initial_wave_claim_is_atomic_and_exhaustion_survives_supersede(self):
        goal = self.goal("atomic", rounds=1)
        self.enqueue(goal)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            waves = list(pool.map(lambda _: self.q(goal, "next-wave", "--mark-in-progress"), range(2)))
        self.assertEqual(sum(len(wave["selected_wave"]) for wave in waves), 1)
        self.assertEqual(self.queue(goal)["authorization_budget"]["remaining_repair_rounds"], 0)
        self.status(goal, "changes_requested", "--severity", "P0")
        self.cli(PREFLIGHT, "supersede-goal", "--old-handoff", goal, "--new-goal", "still-exhausted", "--apply", "--json")
        new_goal = goal.parent / "still-exhausted"
        self.q(new_goal, "init-goal")
        self.enqueue(new_goal)
        self.q(new_goal, "next-wave", "--mark-in-progress", code=2)
        self.assertEqual(self.queue(new_goal)["problem_id"], self.queue(goal)["problem_id"])

    def test_routine_owner_decision_does_not_grant_an_exhausted_repair_round(self):
        goal = self.goal("owner-no-reset", rounds=1)
        self.start(goal)
        self.status(goal, "changes_requested", "--severity", "P1")
        gate = ROOT / "skills/workflow-hub/scripts/owner_decision_gate.py"
        result = self.cli(gate, "evaluate", "--goal", goal.name, "--task", "T1", "--blocker-id", "naming",
                          "--title", "Choose internal helper name", "--options-json", '["one","two"]',
                          "--recommended", "one", "--handoff-dir", goal, "--json")
        self.assertFalse(result["unblock_receipt"]["invoked"])
        self.assertEqual(result["unblock_receipt"]["reason"], "requires_repair_authorization")
        self.assertEqual(self.queue(goal)["tasks"][0]["status"], "blocked")
        self.assertEqual(self.queue(goal)["authorization_budget"]["remaining_repair_rounds"], 0)


class ReplayVoxPocketTests(ReplayHarness):
    def test_t1_legacy_probe_failures_are_distinct_from_review_advice(self):
        for event_id in ("E138", "E141", "E146"):
            with self.subTest(event_id=event_id):
                goal = self.goal(event_id.lower(), [f"- 2026-12-12T20:00:00Z | EVT=REVIEW_FAIL | id={event_id} | task=T1 | note={T1_NOTES[event_id]}"])
                state = self.s(goal, "observe")
                self.assertEqual(state["unresolved_events"][0]["event"], "TEST_FAILED")
                self.assertFalse(state["healthy"])
                self.assertEqual(state["remaining_repair_rounds"], 2)
        for event_id in ("E32", "E38"):
            goal = self.goal(event_id.lower())
            self.start(goal)
            before = self.queue(goal)["authorization_budget"]
            result = self.status(goal, "changes_requested", "--note", T1_NOTES[event_id])
            self.assertEqual(result["status"], "in_review")
            self.assertEqual(self.queue(goal)["authorization_budget"], before)
            self.assertEqual(self.q(goal, "next-wave")["selected_wave"], [])
            self.status(goal, "in_progress", code=2)
            self.assertTrue(self.s(goal, "observe")["healthy"])

    def test_privacy_and_required_acceptance_override_nonblocking_p2(self):
        for index, note in enumerate((T1_NOTES["E47"], T1_NOTES["E49"], "required acceptance failed", "privacy violation")):
            goal = self.goal(f"blocking-{index}", rounds=1)
            self.start(goal)
            result = self.status(goal, "changes_requested", "--severity", "P2", "--blocking", "false", "--note", note)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["event"], "AWAITING_AUTHORIZATION")
            self.assertFalse(self.s(goal, "observe")["healthy"])

    def test_tool_retries_are_finite_independent_and_do_not_unlock_writer(self):
        goal = self.goal("tool-unavailable")
        self.start(goal)
        before = self.queue(goal)["authorization_budget"]
        for index in range(4):
            result = self.status(goal, "changes_requested", "--event-type", "TOOL_UNAVAILABLE",
                                 "--event-id", f"tool-attempt-{index}", "--note", "tool unavailable")
            self.assertEqual(result["event"], "TOOL_UNAVAILABLE" if index < 2 else "NEED_OWNER_DECISION")
            self.status(goal, "in_progress", code=2)
        task = self.queue(goal)["tasks"][0]
        self.assertEqual(task["tool_retry_count"], 2)
        self.assertEqual(self.queue(goal)["authorization_budget"], before)
        self.assertEqual(self.q(goal, "next-wave", "--mark-in-progress")["selected_wave"], [])
        probe_goal = self.goal("probe-cli")
        self.start(probe_goal)
        result = self.status(probe_goal, "changes_requested", "--note", T1_NOTES["E138"])
        self.assertEqual(result["event"], "TEST_FAILED")
        result = self.status(probe_goal, "changes_requested", "--event-type", "PR_CHECK_FAILED", "--note", "required CI failed")
        self.assertEqual(result["event"], "PR_CHECK_FAILED")
        self.status(probe_goal, "cancelled")
        state = self.s(probe_goal, "observe")
        self.assertTrue(state["healthy"])
        self.assertNotEqual(state["status"], "cancelled")
        self.assertIn("EVT=CANCELLED", (probe_goal / "ledger.md").read_text(encoding="utf-8"))
        self.cli(PREFLIGHT, "supersede-goal", "--old-handoff", goal, "--new-goal", "tool-successor", "--apply", "--json")
        successor = goal.parent / "tool-successor"
        self.q(successor, "init-goal")
        self.start(successor)
        result = self.status(successor, "changes_requested", "--event-type", "TOOL_UNAVAILABLE", "--note", "tool unavailable")
        self.assertEqual(result["event"], "NEED_OWNER_DECISION")
        self.assertEqual(self.queue(successor)["tasks"][0]["tool_retry_count"], 2)


class ReplayWatchTests(ReplayHarness):
    def test_watch_and_root_watch_notify_once_per_goal_epoch_and_fingerprint(self):
        goal = self.goal("watch-once", REPLAY_407)
        one = self.s(goal, "watch")
        two = self.s(goal, "watch")
        self.assertEqual((one["notification_count"], two["notification_count"]), (3, 0))
        duplicate_row = REPLAY_407[-1].replace("E43", "E44")
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write(duplicate_row + "\n")
        self.assertFalse(self.s(goal, "watch")["notify"])
        root = self.cli(SUPERVISOR, "watch", "--handoff-root", self.handoff, "--herdr-json", self.agents, "--max-wait", "0", "--json")
        self.assertEqual(root["reason"], "NEED_ATTENTION")
        self.assertFalse(root["notify"])
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write("- 2026-12-14T00:00:00Z | EVT=GOAL_REOPENED | execution_epoch=2\n" +
                         REPLAY_407[-1].replace("E43", "E45") + " | execution_epoch=2\n")
        self.assertEqual(self.s(goal, "watch")["notification_count"], 1)
        self.goal("root-once", REPLAY_407)
        args = ("watch", "--handoff-root", self.handoff, "--herdr-json", self.agents, "--max-wait", "0", "--json")
        self.assertEqual(self.cli(SUPERVISOR, *args)["notification_count"], 3)
        self.assertEqual(self.cli(SUPERVISOR, *args)["notification_count"], 0)

    def test_four_diagnostics_use_time_active_streams_and_current_epoch(self):
        goal = self.goal("diagnostics")
        fresh = [
            "- 2026-12-14T00:59:59Z | EVT=DISPATCHED | task=T1",
            "- 2026-12-14T01:00:00Z | EVT=TASK_BLOCKED | task=T1 | note=one",
        ]
        self.assertFalse(workflow.reduce_events(goal, fresh, NOW).stalled)
        old_dispatch = ["- 2026-12-13T00:00:00Z | EVT=DISPATCHED | task=T1"]
        self.assertTrue(workflow.reduce_events(goal, old_dispatch, NOW).stalled)
        distinct = fresh + ["- 2026-12-14T01:00:00Z | EVT=TASK_BLOCKED | task=T2 | note=one"]
        self.assertFalse(workflow.reduce_events(goal, distinct, NOW).repeated_failure)
        repeated = fresh + ["- 2026-12-14T01:00:00Z | EVT=TASK_BLOCKED | task=T1 | note=two"]
        self.assertTrue(workflow.reduce_events(goal, repeated, NOW).repeated_failure)
        repeated += ["- 2026-12-14T01:00:00Z | EVT=GOAL_REOPENED | execution_epoch=1"]
        self.assertFalse(workflow.reduce_events(goal, repeated, NOW).repeated_failure)
        self.write_rows(goal, old_dispatch)
        for command in ("status", "scan", "observe", "telemetry"):
            self.assertTrue(self.s(goal, command)["stalled"])

    def test_bridge_deduplicates_repeated_host_events_and_watch_is_read_only_by_default(self):
        goal = self.goal("bridge")
        event = json.dumps({"type": "pane.agent_status_changed", "agent_name": "bridge-writer-r1", "status": "blocked"})
        args = ("notify-bridge", "--handoff-dir", goal, "--herdr-json", self.agents, "--event-json", event,
                "--visible-text", "Permission denied", "--mode", "auto", "--json")
        first = self.cli(SUPERVISOR, *args)
        second = self.cli(SUPERVISOR, *args)
        self.assertTrue(first["written"])
        self.assertFalse(second["written"])
        self.assertEqual(len(list((goal / "alerts").glob("*.md"))), 1)
        self.agents.write_text(json.dumps({"agents": [{
            "name": "bridge-writer-r1", "status": "blocked", "cwd": str(goal), "visible": "Permission denied",
        }]}), encoding="utf-8")
        self.assertFalse(self.s(goal, "watch")["notify"])
        self.agents.write_text(json.dumps({"agents": [{
            "name": "bridge-writer-r1", "status": "blocked", "cwd": str(goal),
            "visible": "Allow path access to /tmp/fixture?\n1. Yes",
        }]}), encoding="utf-8")
        result = self.s(goal, "watch")
        self.assertEqual(result["reason"], "ANOMALY")
        self.assertFalse(result["auto_unblocked"])

    def test_status_reads_ledger_once_for_all_consumers(self):
        goal = self.goal("single-read", REPLAY_407)
        spec = importlib.util.spec_from_file_location("replay_supervisor", SUPERVISOR)
        supervisor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(supervisor)
        args = supervisor.argparse.Namespace(handoff_dir=str(goal), handoff_root=str(self.handoff),
                                            herdr_json=str(self.agents), now=NOW, mode="observe", max_workers=3)
        original = Path.read_text
        reads = []
        def read(path, *args, **kwargs):
            if path == goal / "ledger.md":
                reads.append(path)
            return original(path, *args, **kwargs)
        with patch.object(Path, "read_text", read):
            supervisor.status(args)
        self.assertEqual(len(reads), 1)


class CloseoutRegressionTests(ReplayHarness):
    def test_same_frozen_spec_reopen_rejects_task_callback_until_redispatched(self):
        for redispatched in (False, True):
            with self.subTest(redispatched=redispatched):
                rows = [
                    f"- 2026-12-14T00:00:00Z | EVT=DISPATCHED | task=T1 | actor=writer-old | execution_epoch=0 | spec_sha={SPEC_OLD}",
                    f"- 2026-12-14T00:01:00Z | EVT=GOAL_REOPENED | spec_sha={SPEC_OLD}",
                ]
                if redispatched:
                    rows.append(f"- 2026-12-14T00:02:00Z | EVT=DISPATCHED | task=T1 | actor=writer-current | spec_sha={SPEC_OLD}")
                rows.extend([
                    "- 2026-12-14T00:03:00Z | EVT=DONE | task=T1",
                    "- 2026-12-14T00:04:00Z | EVT=GOAL_DONE",
                ])
                goal = self.goal(f"same-spec-task-{redispatched}", rows)
                result = self.s(goal, "status", "--check", code=0 if redispatched else 1)
                self.assertEqual(result["healthy"], redispatched)
                state = result["states"][0]
                self.assertEqual((state["epoch"], state["spec_sha"]), (1, SPEC_OLD))
                self.assertEqual((state["healthy"], state["goal_is_done"]), (redispatched, redispatched))
                self.assertEqual(state["status"], "done" if redispatched else "needs_verification")
                self.assertEqual(
                    [(item["event"], item["task_id"]) for item in state["stale_callbacks"]],
                    [] if redispatched else [("DONE", "T1")],
                )

    def test_ledgerless_queue_blockers_and_spec_only_health_agree_at_every_cli(self):
        for blocked in (True, False):
            goal = self.handoff / ("queue-only-blocked" if blocked else "spec-only-healthy")
            goal.mkdir()
            (goal / "spec.md").write_text("# Goal\nWaiting for TL.\n", encoding="utf-8")
            if blocked:
                (goal / "queue.json").write_text(json.dumps({
                    "tasks": [{"task_id": "T1", "status": "blocked"}],
                }), encoding="utf-8")
            for command in ("status", "scan", "observe", "watch"):
                with self.subTest(blocked=blocked, command=command):
                    self.assertFalse((goal / "ledger.md").exists())
                    flags = ["--check"] if command == "status" else []
                    if command == "watch":
                        flags.extend(["--interval", "1", "--max-wait", "1"])
                    result = self.s(goal, command, *flags, code=1 if blocked and command == "status" else 0)
                    self.assertEqual(result["healthy"], not blocked)
                    self.assertEqual(result["status"], "blocked" if blocked else "active")
                    if command == "status":
                        state = result["states"][0]
                    elif command == "scan":
                        state = result["goals"][0]
                    else:
                        state = result
                    self.assertEqual(state["goal_id"], goal.name)
                    if blocked:
                        self.assertTrue(any(
                            item["event"] == "TASK_BLOCKED" and item["task_id"] == "T1" and item["ref"] == "queue.json"
                            for item in state["unresolved_events"]
                        ))
                    elif command == "watch":
                        self.assertEqual((state["reason"], state["events"]), ("WATCH_SLICE_TIMEOUT", 0))
                    else:
                        self.assertEqual(state["unresolved_events"], [])
                    self.assertFalse((goal / "ledger.md").exists())

    def test_same_frozen_spec_reopen_allows_new_epoch_done_without_stale_callbacks(self):
        spec = "f" * 64
        rows = [
            f"- 2026-12-14T00:00:00Z | EVT=DISPATCHED | task=old-task | actor=writer-old | spec_sha={spec}",
            f"- 2026-12-14T00:01:00Z | EVT=TASK_BLOCKED | task=old-task | spec_sha={spec}",
            f"- 2026-12-14T00:02:00Z | EVT=GOAL_REOPENED | spec_sha={spec}",
            f"- 2026-12-14T00:03:00Z | EVT=TASK_BLOCKED | task=new-task | spec_sha={spec}",
            "- 2026-12-14T00:04:00Z | EVT=DONE | task=new-task",
            "- 2026-12-14T00:05:00Z | EVT=GOAL_DONE",
        ]
        state = workflow.reduce_events(self.goal("same-spec"), rows, NOW)
        self.assertEqual((state.epoch, state.status, state.goal_is_done, state.healthy), (1, "done", True, True))
        self.assertEqual(state.stale_callbacks, [])
        self.assertEqual(state.unresolved_events, [])

    def test_superseded_goal_is_terminal_and_root_status_is_healthy(self):
        goal = self.goal("superseded", ["- 2026-12-14T00:00:00Z | EVT=TASK_BLOCKED | task=T1"])
        self.cli(PREFLIGHT, "supersede-goal", "--old-handoff", goal, "--new-goal", "replacement", "--apply", "--json")
        state = self.s(goal, "status")["states"][0]
        self.assertEqual((state["status"], state["healthy"], state["goal_is_done"]), ("superseded", True, True))
        root = self.cli(SUPERVISOR, "status", "--handoff-root", self.handoff, "--herdr-json", self.agents, "--now", NOW, "--no-cache", "--json")
        self.assertTrue(root["healthy"])

    def test_spec_only_goal_is_visible_to_all_supervisor_commands(self):
        goal = self.handoff / "spec-only"
        goal.mkdir()
        (goal / "spec.md").write_text("# Goal\nWaiting for TL.\n", encoding="utf-8")
        for command in ("status", "scan", "observe", "watch"):
            with self.subTest(command=command):
                flags = ["--herdr-json", self.agents, "--no-cache", "--json", "--now", NOW]
                if command == "watch":
                    flags.extend(["--interval", "1", "--max-wait", "1"])
                result = self.cli(SUPERVISOR, command, "--handoff-dir", goal, *flags)
                if command == "scan":
                    self.assertEqual(result["goals"][0]["goal_id"], "spec-only")
                else:
                    self.assertEqual(result["goal_id"], "spec-only")
        telemetry = self.cli(SUPERVISOR, "telemetry", "--handoff-dir", goal, "--json")
        self.assertEqual(telemetry["goal_id"], "spec-only")

    def test_root_watch_skips_healthy_notification_fingerprint_but_reports_later_alert(self):
        goal = self.goal("healthy-root")
        args = ("watch", "--handoff-root", self.handoff, "--herdr-json", self.agents, "--max-wait", "0", "--json", "--no-cache")
        healthy = self.cli(SUPERVISOR, *args)
        self.assertEqual((healthy["notify"], healthy["notification_count"]), (False, 0))
        self.assertFalse((goal / ".notifications.json").exists())
        with (goal / "ledger.md").open("a", encoding="utf-8") as handle:
            handle.write("- 2026-12-14T00:01:00Z | EVT=TASK_BLOCKED | task=T1 | note=real alert\\n")
        alert = self.cli(SUPERVISOR, *args)
        self.assertEqual(alert["notification_count"], 1)

    def test_writer_guard_fails_closed_and_recovers_from_prompt_or_cwd(self):
        with self.assertRaises(ValueError):
            workflow.writer_dispatch_guard(self.handoff / "missing", self.handoff, "", "missing-writer")
        goal = self.handoff / "guard-goal"
        goal.mkdir()
        (goal / "queue.json").write_text(json.dumps({"tasks": []}), encoding="utf-8")
        workflow.writer_dispatch_guard("", self.handoff, "", "guard-goal-t1-writer-r1", prompt=f"use {self.handoff}/guard-goal", cwd="")
        workflow.writer_dispatch_guard("", self.handoff, "", "guard-goal-t1-writer-r1", prompt="", cwd=str(goal))

    def test_persist_lineage_seeds_problem_from_ledger_without_queue(self):
        old = self.handoff / "ledger-only"
        old.mkdir()
        (old / "ledger.md").write_text("- problem_id: problem-from-ledger\n## Events\n", encoding="utf-8")
        workflow.persist_lineage(old, "successor", {})
        lineage = json.loads((self.handoff / "successor" / ".problem-lineage.json").read_text(encoding="utf-8"))
        self.assertEqual(lineage["problem_id"], "problem-from-ledger")


class ReplayHostCliTests(ReplayHarness):
    def test_claimed_initial_round_is_allowed_through_a_mock_host_not_blocked_as_zero_extra_rounds(self):
        goal = self.goal("initial-writer", rounds=1)
        self.start(goal)
        binary = self.root / "herdr"
        binary.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            "with open(os.environ['MOCK_HERDR_LOG'], 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "print(json.dumps({'result': {'workspace': {'workspace_id': 'fixture'}, 'root_pane': {'pane_id': 'fixture:p1'}}})"
            " if sys.argv[1:3] == ['workspace', 'create'] else '{}')\n", encoding="utf-8")
        binary.chmod(0o755)
        log = self.root / "host-calls"
        env = {**self.env, "HERDR_AGENT_ROLE": "m1", "PATH": f"{self.root}:{self.env['PATH']}",
               "MOCK_HERDR_LOG": str(log), "HERDR_PROMPT_IDLE_GRACE": "0"}
        self.cli(DISPATCH, "--role", "writer", "--name", "initial-writer-writer-r1", "--new-workspace",
                 "--cwd", self.root, "--prompt", "fixture only", "--handoff-dir", goal, "--gateway-mode", "direct", env=env)
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(call[:2] == ["agent", "start"] for call in calls))
        self.assertEqual(self.queue(goal)["authorization_budget"]["remaining_repair_rounds"], 0)

    def test_role_guard_rejects_recursive_writer_and_m2_before_any_host_call(self):
        for role in ("writer", "m2", "m2_dispatcher", "reviewer", "explorer", "exp", "planner", "designer", "pr_monitor"):
            for target in ("writer",):
                denied = self.cli(DISPATCH, "--role", target, "--name", "isolated-writer-r1",
                                  "--cwd", self.root, "--prompt", "must not dispatch",
                                  env={**self.env, "HERDR_AGENT_ROLE": role}, code=2)
                if role in ("explorer", "exp"):
                    self.assertIn("strict read-only leaf", denied.stderr)
                else:
                    self.assertIn("must originate from team_lead", denied.stderr)
        for env_patch in (
            {"HERDR_DISPATCH_MANAGED": "1"},
            {"HERDR_DISPATCH_MANAGED": "1", "HERDR_AGENT_ROLE": ""},
            {"HERDR_DISPATCH_MANAGED": "1", "HERDR_AGENT_ROLE": "unknown"},
        ):
            denied = self.cli(DISPATCH, "--role", "writer", "--name", "managed-unknown-writer-r1",
                              "--cwd", self.root, "--prompt", "must fail closed",
                              env={**self.env, **env_patch}, code=2)
            self.assertIn("must originate from team_lead", denied.stderr)
        for leaf_role in ("explorer", "exp", "EXPLORER"):
            for target in ("explorer", "code_reviewer", "writer"):
                denied = self.cli(DISPATCH, "--role", target, "--name", "leaf-child-r1",
                                  "--cwd", self.root, "--prompt", "no nesting",
                                  env={**self.env, "HERDR_AGENT_ROLE": leaf_role}, code=2)
                self.assertIn("strict read-only leaf", denied.stderr)

    def test_guard_resolves_explicit_environment_origin_and_name_prefix_queues(self):
        goal = self.goal("host-goal", rounds=1)
        self.start(goal)
        self.status(goal, "changes_requested", "--severity", "P1")
        for extra, environment in (
            (["--handoff-dir", str(goal)], {}),
            ([], {"HERDR_HANDOFF_DIR": str(goal)}),
            ([], {"HERDR_ORIGIN_GOAL": goal.name}),
            ([], {}),
        ):
            denied = self.cli(DISPATCH, "--role", "writer", "--name", "host-goal-t1-writer-r2",
                              "--cwd", self.root, "--prompt", "must not dispatch", *extra,
                              env={**self.env, "HERDR_AGENT_ROLE": "m1", "HERDR_HANDOFF_ROOT": str(self.handoff), **environment}, code=1)
            self.assertIn("AWAITING_AUTHORIZATION", denied.stderr)

    def test_resource_budget_checkpoints_and_unknown_deadline_stage_handoff(self):
        goal = self.goal("resource")
        self.start(goal)
        for percent, checkpoint, phase in ((50, 50, "implementation"), (70, 70, "verification"),
                                           (85, 85, "recovery"), (95, 95, "handoff")):
            result = self.q(goal, "budget", "--set-total-sec", "100", "--elapsed-sec", str(percent))
            resource = result["resource"]
            self.assertIn(checkpoint, resource["checkpoints_reached"])
            self.assertEqual(resource["phase"], phase)
            self.assertEqual(resource["resource_budget"], {"implementation": 60, "verification": 20, "recovery": 15, "handoff": 5})
            state = self.s(goal, "status")["states"][0]
            self.assertEqual(state["diagnostics"]["budget"], resource)
        stopped = self.q(goal, "next-wave", "--mark-in-progress")
        self.assertEqual(stopped["stop_reason"], "handoff_to_handoff")
        self.q(goal, "budget", "--clear")
        self.status(goal, "in_review")
        resource = self.q(goal, "next-wave")["resource"]
        self.assertTrue(resource["stage_check_required"])
        self.assertEqual(resource["phase"], "verification")


if __name__ == "__main__":
    unittest.main()
