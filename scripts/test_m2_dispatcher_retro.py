from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/m2-dispatcher/scripts/m2_preflight.py"
RECEIPT_WATCH_SCRIPT = ROOT / "skills/m2-dispatcher/scripts/m2_receipt_watch.py"
REFERENCE = "skills/m2-dispatcher/references/pr-dag-auto-heal.md"


def run_cli(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True)


def run_receipt_watch(*args: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(RECEIPT_WATCH_SCRIPT), *args], cwd=cwd, env=env, capture_output=True, text=True)


def delta_output(result: subprocess.CompletedProcess[str], as_json: bool) -> dict:
    if as_json:
        return json.loads(result.stdout)
    return {key: json.loads(value) for key, value in (line.split("=", 1) for line in result.stdout.splitlines())}


class M2DispatcherRetroTests(unittest.TestCase):
    def test_check_dispatch_rejects_non_m1_roles_before_queue_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            (handoff / "queue.json").write_text(json.dumps({"tasks": []}), encoding="utf-8")
            for role in ("writer", "reviewer", "m2", "steering", "tl", ""):
                with self.subTest(role=role):
                    result = run_cli("check-dispatch", "--handoff-dir", str(handoff), "--dispatch-role", role, "--json")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["error_code"], "DISPATCH_ROLE_FORBIDDEN")
            for role in ("team_lead", "M1"):
                with self.subTest(role=role):
                    result = run_cli("check-dispatch", "--handoff-dir", str(handoff), "--dispatch-role", role, "--json")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["dispatch_role"], role.casefold())

    def test_check_dispatch_uses_real_queue_validation_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            (handoff / "queue.json").write_text(
                json.dumps({"tasks": [{"task_id": "T1", "status": "ready", "depends_on": ["UNKNOWN"]}]}),
                encoding="utf-8",
            )
            result = run_cli("check-dispatch", "--handoff-dir", str(handoff), "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["error_code"], "DISPATCH_QUEUE_INVALID")

    def test_skill_runtime_symlink_and_line_budget(self) -> None:
        runtime = ROOT / "skills/m2-dispatcher/scripts/skill_runtime"
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.readlink().as_posix(), "../../skill-contract/scripts/skill_runtime")
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertLessEqual(len(SCRIPT.read_text(encoding="utf-8").splitlines()), 350)
        plugin = json.loads((ROOT / "skills/m2-dispatcher/.claude-plugin/plugin.json").read_text())
        self.assertGreaterEqual(tuple(int(x) for x in plugin["version"].split(".")), (1, 1, 1))

    def test_ledger_delta_incremental_watermark_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            ledger = handoff / "ledger.md"
            ledger.write_text(
                "## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n| T1 | ready | writer | — |\n"
                "\n## Events\n- 2026-01-01T00:00:00+08:00 | EVT=READY | id=E0\n",
                encoding="utf-8",
            )
            first = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json")
            self.assertEqual(first.returncode, 0, first.stderr)
            first_doc = json.loads(first.stdout)
            self.assertTrue(first_doc["has_delta"])
            self.assertEqual(first_doc["tasks"][0]["task_id"], "T1")
            self.assertTrue((handoff / ".m2-ledger-watermark.json").is_file())
            second = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json")
            self.assertFalse(json.loads(second.stdout)["has_delta"])
            ledger.write_text(ledger.read_text() .replace("| ready |", "| in_progress |") + "- 2026-01-01T00:00:01+08:00 | EVT=STARTED | id=E1\n", encoding="utf-8")
            third = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json")
            third_doc = json.loads(third.stdout)
            self.assertEqual(len(third_doc["new_events"]), 1)
            self.assertIn("EVT=STARTED", third_doc["new_events"][0])
            explicit = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--since-line", "0", "--tail", "1", "--json")
            self.assertEqual(len(json.loads(explicit.stdout)["new_events"]), 1)
            huge = handoff / "huge.md"
            ledger.write_text("## Events\n" + "".join(f"- 2026-01-01T00:00:{i:02d}+08:00 | EVT=E | id=E{i}\n" for i in range(120)), encoding="utf-8")
            bounded = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--no-save", "--tail", "20", "--json")
            self.assertLess(len(bounded.stdout.encode()), 4096)
            self.assertTrue(huge.parent.is_dir())

    def test_text_delta_redacts_tasks_and_utf8_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            personal_path, token = "/" + "Users/alice/secret", "ghp_" + "SyntheticToken1234567890ABCD"
            (handoff / "ledger.md").write_text("## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n| T1 | ready | writer | — |\n\n## Events\n- 2026-01-01 | EVT=NOTE | id=E1 | note=" + personal_path + " " + token + " 中文" + "很长" * 1400 + "\n", encoding="utf-8")
            result = run_cli("ledger-delta", "--handoff-dir", str(handoff))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("tasks=", result.stdout)
            self.assertNotIn(personal_path, result.stdout)
            self.assertNotIn("ghp_", result.stdout)
            self.assertIn("~", result.stdout)
            self.assertIn("<redacted>", result.stdout)
            self.assertLess(len(result.stdout.encode("utf-8")), 4096)

    def test_supersede_repairs_queue_and_rejects_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "old-goal"
            handoff.mkdir()
            ledger = handoff / "ledger.md"
            ledger.write_text("# Goal\n- status: active\n\n## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n| T1 | in_progress | writer | — |\n\n## Events\n", encoding="utf-8")
            queue = handoff / "queue.json"
            queue.write_text(json.dumps({"tasks": [{"task_id": "T1", "status": "in_progress"}]}), encoding="utf-8")
            applied = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--apply", "--json")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            next_wave = subprocess.run([sys.executable, str(ROOT / "skills/team-lead/scripts/goal-queue.py"), "next-wave", "--handoff-dir", str(handoff), "--json"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(next_wave.returncode, 0, next_wave.stderr)
            self.assertTrue(json.loads(next_wave.stdout)["drained"])
            queue.write_text(json.dumps({"status": "in_progress", "tasks": [{"task_id": "T1", "status": "in_progress"}]}), encoding="utf-8")
            retry = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--apply", "--json")
            self.assertEqual(retry.returncode, 0, retry.stderr)
            self.assertEqual(json.loads(queue.read_text())["status"], "cancelled")
            self.assertEqual(ledger.read_text().count("EVT=GOAL_SUPERSEDED"), 1)
            before = ledger.read_text()
            queue.write_text("{broken", encoding="utf-8")
            corrupt = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "newer", "--apply")
            self.assertEqual(corrupt.returncode, 1)
            self.assertEqual(ledger.read_text(), before)

    def test_supersede_preserves_titles_and_historical_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "old-goal"
            handoff.mkdir()
            event = "- 2026-01-01T00:00:00+08:00 | EVT=RULING | id=E0 | note=status: active"
            ledger = handoff / "ledger.md"
            ledger.write_text("## Tasks\n| ID | Status | Title | Owner | PR |\n|---|---|---|---|---|\n| T1 | active | Build active planning view | writer | — |\n\n## Events\n" + event + "\n", encoding="utf-8")
            result = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--apply")
            self.assertEqual(result.returncode, 0, result.stderr)
            after = ledger.read_text()
            self.assertIn("Build active planning view", after)
            self.assertIn(event, after)

    def test_symlinked_handoff_root_cannot_authorize_repo_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            other_repo = Path(tmp) / "other-repo"
            (other_repo / ".git").mkdir(parents=True)
            (other_repo / "src.py").write_text("x = 1\n", encoding="utf-8")
            (cwd / "handoff").symlink_to(ROOT, target_is_directory=True)
            for path in ("skills/m2-dispatcher/SKILL.md", "handoff/skills/m2-dispatcher/SKILL.md"):
                result = run_cli("check-write-path", "--path", path, "--json", cwd=cwd)
                self.assertEqual(result.returncode, 1, (path, result.stdout, result.stderr))
                self.assertFalse(json.loads(result.stdout)["allowed"])
            (cwd / "handoff").unlink()
            (cwd / "handoff").symlink_to(other_repo, target_is_directory=True)
            ext = run_cli("check-write-path", "--path", "handoff/src.py", "--json", cwd=cwd)
            self.assertEqual(ext.returncode, 1, (ext.stdout, ext.stderr))
            self.assertFalse(json.loads(ext.stdout)["allowed"])

    def test_exact_event_ids_and_overflow_continue_from_watermark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            ledger = handoff / "ledger.md"
            ledger.write_text("## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n| T1 | ready | writer | — |\n\n## Events\n" + "\n".join(f"- 2026-01-01 | EVT=E | id=E{i}" for i in range(2)) + "\n", encoding="utf-8")
            self.assertEqual(run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json").returncode, 0)
            ledger.write_text(ledger.read_text() + "\n".join(f"- 2026-01-01 | EVT=E | id=E{i}" for i in range(2, 11)) + "\n", encoding="utf-8")
            delta = json.loads(run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json").stdout)
            self.assertEqual([event.split("id=")[1] for event in delta["new_events"]], [f"E{i}" for i in range(2, 11)])
            ledger.write_text(ledger.read_text() + "\n".join(f"- 2026-01-01 | EVT=E | id=E{i} | note={'中文' * 100}" for i in range(11, 36)) + "\n", encoding="utf-8")
            first = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--tail", "25", "--json")
            first_doc = json.loads(first.stdout)
            self.assertLess(len(first.stdout.encode("utf-8")), 4096)
            self.assertTrue(first_doc["tasks"] and first_doc["new_events"] and first_doc["truncated"])
            second = json.loads(run_cli("ledger-delta", "--handoff-dir", str(handoff), "--tail", "25", "--json").stdout)
            self.assertTrue(second["new_events"])

    def test_many_tasks_prioritize_active_and_page_without_consuming_events(self) -> None:
        for busy in (False, True):
            with self.subTest(busy=busy), tempfile.TemporaryDirectory() as tmp:
                handoff = Path(tmp) / "goal"
                handoff.mkdir()
                rows = "".join(f"| T{i} | {'BLOCKED' if i == 45 else 'done'} | writer | — |\n" for i in range(1, 46))
                events = "".join(f"- now | EVT=NOTE | id=E{i} | note={'load' * 550}\n" for i in range(8)) if busy else ""
                (handoff / "ledger.md").write_text("## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n" + rows + "\n## Events\n" + events, encoding="utf-8")
                first = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--json")
                self.assertEqual(first.returncode, 0, first.stderr)
                doc = json.loads(first.stdout)
                self.assertEqual(doc["tasks"][0]["task_id"], "T45")
                self.assertGreaterEqual(len(doc["tasks"]), 8)
                watermark = handoff / ".m2-ledger-watermark.json"
                before = watermark.read_bytes() if watermark.exists() else None
                seen = []
                for _ in range(10):
                    self.assertLessEqual(len(first.stdout.encode("utf-8")), 3851)
                    self.assertEqual(doc["total_tasks"], 45)
                    self.assertEqual(doc["task_counts"], {"done": 44, "blocked": 1})
                    self.assertEqual(doc["omitted_tasks"], 45 - len(doc["tasks"]))
                    self.assertEqual(doc["tasks_truncated"], len(doc["tasks"]) < 45)
                    if doc["tasks_truncated"]:
                        self.assertTrue(doc["truncated"])
                    seen.extend(task["task_id"] for task in doc["tasks"])
                    if doc["next_task_offset"] is None:
                        break
                    first = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--task-offset", str(doc["next_task_offset"]), "--no-save", "--json")
                    self.assertEqual(first.returncode, 0, first.stderr)
                    doc = json.loads(first.stdout)
                else:
                    self.fail("task paging did not terminate")
                self.assertEqual(len(seen), 45)
                self.assertEqual(set(seen), {f"T{i}" for i in range(1, 46)})
                self.assertEqual(watermark.read_bytes() if watermark.exists() else None, before)

    def test_long_event_continuation_is_lossless_in_both_formats(self) -> None:
        for as_json in (False, True):
            with self.subTest(as_json=as_json), tempfile.TemporaryDirectory() as tmp:
                handoff = Path(tmp) / "goal"
                handoff.mkdir()
                token = "ghp_" + "SyntheticToken1234567890ABCD"
                events = ["- now | EVT=NOTE | id=E0 | note=" + "中文" * 1250 + " " + token + " TAIL_0",
                          "- now | EVT=NOTE | id=E1 | note=" + "'\"" * 2200 + "TAIL_1"]
                (handoff / "ledger.md").write_text("## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n| T1 | ready | writer | — |\n\n## Events\n" + "\n".join(events) + "\n", encoding="utf-8")
                delivered, saw_clip, expected_replay = [], False, None
                for _ in range(20):
                    flags = ("--json",) if as_json else ()
                    result = run_cli("ledger-delta", "--handoff-dir", str(handoff), *flags)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertLessEqual(len(result.stdout.encode("utf-8")), 3851)
                    self.assertNotIn("ghp_", result.stdout)
                    doc = delta_output(result, as_json)
                    if expected_replay is not None:
                        self.assertEqual(doc, expected_replay)
                    if not doc["has_delta"]:
                        self.assertEqual(doc["remaining_events"], 0)
                        self.assertFalse(doc["truncated"])
                        break
                    self.assertTrue(doc["tasks"])
                    delivered.extend(doc["new_events"])
                    if doc["event_clipped"]:
                        saw_clip = True
                        self.assertTrue(doc["truncated"])
                        self.assertGreater(doc["remaining_events"], 0)
                        watermark = handoff / ".m2-ledger-watermark.json"
                        saved = watermark.read_bytes()
                        cursor = json.loads(saved)
                        self.assertGreater(cursor["event_char_offset"], 0)
                        self.assertEqual(cursor["current_event_id"], doc["current_event_id"])
                        expected_index = int(cursor["current_event_id"][1:])
                        self.assertEqual(cursor["last_event_idx"], expected_index)
                        self.assertEqual(cursor["last_event_id"], "E0" if expected_index else "")
                        replay = run_cli("ledger-delta", "--handoff-dir", str(handoff), "--no-save", *flags)
                        replay_doc = delta_output(replay, as_json)
                        self.assertEqual(watermark.read_bytes(), saved)
                    else:
                        replay_doc = None
                    expected_replay = replay_doc
                else:
                    self.fail("event continuation did not drain")
                self.assertTrue(saw_clip)
                self.assertEqual("".join(delivered), "".join(events).replace(token, "<redacted>"))
                cursor = json.loads((handoff / ".m2-ledger-watermark.json").read_text())
                self.assertEqual(cursor["last_event_id"], "E1")
                self.assertEqual(cursor["last_event_idx"], 2)
                self.assertEqual(cursor["event_char_offset"], 0)

    def test_quote_heavy_text_batches_deliver_every_tail_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "goal"
            handoff.mkdir()
            events = [f"- now | EVT=NOTE | id=E{i} | note=" + "'" * 500 + '"' + f"TAIL_MARKER_{i}" for i in range(8)]
            (handoff / "ledger.md").write_text("## Events\n" + "\n".join(events) + "\n", encoding="utf-8")
            delivered = []
            for _ in range(10):
                result = run_cli("ledger-delta", "--handoff-dir", str(handoff))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertLess(len(result.stdout.encode("utf-8")), 4096)
                doc = delta_output(result, False)
                if not doc["has_delta"]:
                    self.assertIn("has_delta=false", result.stdout)
                    break
                self.assertFalse(doc["event_clipped"])
                for event in doc["new_events"]:
                    self.assertIn(event, events)
                delivered.extend(doc["new_events"])
            else:
                self.fail("quote-heavy text continuation did not drain")
            self.assertEqual(delivered, events)
            self.assertEqual(sum(f"TAIL_MARKER_{i}" in event for i in range(8) for event in delivered), 8)

    def test_supersede_goal_dry_run_apply_and_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "old-goal"
            handoff.mkdir()
            ledger = handoff / "ledger.md"
            ledger.write_text(
                "# Goal\n- status: active\n\n## Tasks\n| ID | Status | Owner | PR |\n|---|---|---|---|\n"
                "| T1 | in_progress | writer | — |\n| T2 | planned | writer | — |\n| T3 | ready | writer | — |\n| T4 | done | writer | — |\n\n## Events\n",
                encoding="utf-8",
            )
            queue = handoff / "queue.json"
            queue.write_text(json.dumps({"tasks": [{"task_id": "T1", "status": "in_progress"}, {"task_id": "T4", "status": "done"}]}), encoding="utf-8")
            before_ledger, before_queue = ledger.read_text(), queue.read_text()
            dry = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--json")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertEqual(ledger.read_text(), before_ledger)
            self.assertEqual(queue.read_text(), before_queue)
            applied = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--apply", "--json")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            after = ledger.read_text()
            self.assertNotRegex(after, r"\b(?:in_progress|active|planning)\b")
            self.assertEqual(after.count("EVT=GOAL_SUPERSEDED"), 1)
            self.assertEqual(after.count("EVT=GOAL_DONE"), 1)
            self.assertEqual(json.loads(queue.read_text())["tasks"][0]["status"], "cancelled")
            repeat = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", "new-goal", "--apply", "--json")
            repeat_doc = json.loads(repeat.stdout)
            self.assertTrue(repeat_doc["already_superseded"])
            self.assertEqual(repeat_doc["events_appended"], [])
            for args in (("bad/slug",), ("old-goal",),):
                result = run_cli("supersede-goal", "--old-handoff", str(handoff), "--new-goal", args[0])
                self.assertEqual(result.returncode, 1)
                self.assertIn(REFERENCE, result.stderr)
            missing = run_cli("supersede-goal", "--old-handoff", str(handoff / "missing"), "--new-goal", "newer")
            self.assertEqual(missing.returncode, 1)
            self.assertIn(REFERENCE, missing.stderr)

    def test_check_write_path_positive_and_counter_cases(self) -> None:
        buddy_ws = "/" + "Users/alice/Library/Application Support/CindyGlobal/owners/o1/bots/bot_1/workspace"
        for path in (
            "handoff/retro-x/spec.md",
            "~/Development/handoff/retro-x/ledger.md",
            "/tmp/probe.json",
            ".copilot/session-state/s1/notes.md",
            f"{buddy_ws}/AGENTS.md",
            f"{buddy_ws}/.agents/skills/hand-off/SKILL.md",
            f"{buddy_ws}/MEMORY.md",
            f"{buddy_ws}/preview/gallery-v01.html",
        ):
            result = run_cli("check-write-path", "--path", path, "--json")
            self.assertEqual(result.returncode, 0, (path, result.stderr))
            self.assertTrue(json.loads(result.stdout)["allowed"])
        m1_ok = run_cli("check-write-path", "--path", "handoff/retro-x/spec.md", "--dispatch-role", "team_lead", "--json")
        self.assertEqual(m1_ok.returncode, 0, m1_ok.stderr)
        self.assertTrue(json.loads(m1_ok.stdout)["allowed"])
        for bad_role in ("writer", "reviewer", "code_reviewer"):
            bad = run_cli("check-write-path", "--path", "handoff/retro-x/spec.md", "--dispatch-role", bad_role, "--json")
            self.assertEqual(bad.returncode, 1, (bad_role, bad.stdout, bad.stderr))
            self.assertFalse(json.loads(bad.stdout)["allowed"])
            self.assertIn("M2 dispatch-boundary violation", bad.stderr + bad.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "escape"
            link.symlink_to(ROOT / "skills/m2-dispatcher/SKILL.md")
            paths = [
                "skills/m2-dispatcher/SKILL.md",
                "scripts/test_verify_skills.py",
                "handoff/x/../../skills/m2-dispatcher/SKILL.md",
                f"{buddy_ws}/../../../../../Development/user-skills/README.md",
                str(link),
            ]
            for path in paths:
                result = run_cli("check-write-path", "--path", path, "--json")
                self.assertEqual(result.returncode, 1, (path, result.stdout, result.stderr))
                self.assertFalse(json.loads(result.stdout)["allowed"])
                self.assertIn(REFERENCE, result.stderr + result.stdout)

    def test_cli_exit2_self_disclosing_contract(self) -> None:
        for args in (("--unknown-flag",), ("ledger-delta", "--json")):
            result = run_cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertLessEqual(len(result.stderr.splitlines()), 3)
            self.assertIn(REFERENCE, result.stderr)

    def test_check_skill_scope_healthy_progressive_disclosure_and_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / "session"
            session.mkdir()
            events = session / "events.jsonl"
            events.write_text(
                "\n".join(
                    [
                        json.dumps({"toolName": "skill", "arguments": {"skill": "m2-dispatcher"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "skills/m2-dispatcher/SKILL.md"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "skills/m2-dispatcher/references/pr-dag-auto-heal.md"}}),
                        json.dumps({"skill": {"invoked_ref": "skills/team-lead/SKILL.md"}}),
                        json.dumps({"toolName": "skill", "arguments_json": json.dumps({"skill": "howto"})}),
                    ]
                ) + "\n",
                encoding="utf-8",
            )
            result = run_cli("check-skill-scope", "--events-jsonl", str(events), "--max-skills", "3", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["skill_count"], 3)
            self.assertEqual(payload["skills"], ["m2-dispatcher", "team-lead", "howto"])
            self.assertEqual(payload["recommended_action"], "proceed")
            replay = run_cli("check-session-skills", "--session-dir", str(session), "--json")
            self.assertEqual(replay.returncode, 0, replay.stderr)
            self.assertEqual(json.loads(replay.stdout)["skill_count"], 3)
            split_input = run_cli("check-skill-scope", "--skills", "m2-dispatcher, team-lead", "--skills", "howto personal-m2-assistant", "--max-skills", "4", "--json")
            self.assertEqual(split_input.returncode, 0, split_input.stderr)
            self.assertEqual(json.loads(split_input.stdout)["skill_count"], 4)
            pre_summary = run_cli("--json", "--summary", "check-skill-scope")
            self.assertEqual(pre_summary.returncode, 0, pre_summary.stderr)
            self.assertEqual(json.loads(pre_summary.stdout)["code"], "R4_SCOPE_SUMMARY")
            pre_json = run_cli("--json", "check-skill-scope", "--skills", "m2-dispatcher")
            self.assertEqual(pre_json.returncode, 0, pre_json.stderr)
            self.assertTrue(json.loads(pre_json.stdout)["ok"])
            pre_dir = run_cli("--dir", str(session), "check-skill-scope", "--json")
            self.assertEqual(pre_dir.returncode, 0, pre_dir.stderr)
            self.assertEqual(json.loads(pre_dir.stdout)["skills"], ["m2-dispatcher", "team-lead", "howto"])

    def test_check_skill_scope_reads_skill_docs_from_view_and_bash_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "events.jsonl"
            events.write_text(
                "\n".join(
                    [
                        json.dumps({"toolName": "view", "arguments": {"path": "skills/m2-dispatcher/SKILL.md"}}),
                        json.dumps({"toolName": "view", "arguments_json": json.dumps({"path": "skills/howto/SKILL.md"})}),
                        json.dumps({"toolName": "bash", "arguments": {"command": "cat skills/team-lead/SKILL.md"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "skills/howto/references/guide.md"}}),
                    ]
                ) + "\n",
                encoding="utf-8",
            )
            result = run_cli("check-skill-scope", "--events-jsonl", str(events), "--max-skills", "3", "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["skills"], ["m2-dispatcher", "howto", "team-lead"])

    def test_check_skill_scope_pollution_and_roadblock(self) -> None:
        polluted = run_cli("check-skill-scope", "--skills", "m2-dispatcher,team-lead,howto,personal-m2-assistant", "--json")
        self.assertEqual(polluted.returncode, 1, polluted.stderr)
        payload = json.loads(polluted.stdout)
        self.assertEqual(payload["code"], "R4_SESSION_SKILL_POLLUTION")
        self.assertTrue(payload["polluted"])
        self.assertEqual(payload["excess_skills"], ["personal-m2-assistant"])
        self.assertEqual(payload["wave_split"], [["m2-dispatcher", "team-lead", "howto"], ["personal-m2-assistant"]])
        self.assertLessEqual(len(polluted.stderr.splitlines()), 3)
        self.assertIn("R4_SESSION_SKILL_POLLUTION", polluted.stderr)
        self.assertIn(REFERENCE, polluted.stderr)
        missing = run_cli("check-skill-scope", "--json")
        self.assertEqual(missing.returncode, 2)
        self.assertLessEqual(len(missing.stderr.splitlines()), 3)
        self.assertIn(REFERENCE, missing.stderr)
        summary = run_cli("check-skill-scope", "--summary", "--json")
        self.assertEqual(summary.returncode, 0, summary.stderr)
        self.assertEqual(json.loads(summary.stdout)["code"], "R4_SCOPE_SUMMARY")

    def test_check_read_budget_direct_reads_and_events_jsonl(self) -> None:
        within = run_cli("check-read-budget", "--direct-reads", "6", "--max-direct-reads", "8", "--json")
        self.assertEqual(within.returncode, 0, within.stderr)
        within_doc = json.loads(within.stdout)
        self.assertTrue(within_doc["ok"])
        self.assertEqual(within_doc["gate_tier"], "soft_advisory_exit_0")
        self.assertFalse(within_doc["exceeded"])
        self.assertEqual(within_doc["direct_read_count"], 6)
        self.assertEqual(within_doc["max_direct_reads"], 8)
        self.assertEqual(within_doc["recommendation"], "within_budget")

        exceeded = run_cli("check-context-read-budget", "--direct-reads", "9", "--max-direct-reads", "8", "--json")
        self.assertEqual(exceeded.returncode, 0, exceeded.stderr)
        exceeded_doc = json.loads(exceeded.stdout)
        self.assertTrue(exceeded_doc["ok"])
        self.assertEqual(exceeded_doc["gate_tier"], "soft_advisory_exit_0")
        self.assertTrue(exceeded_doc["exceeded"])
        self.assertEqual(exceeded_doc["direct_read_count"], 9)
        self.assertEqual(
            exceeded_doc["recommendation"],
            "Delegate >8 file explorations to fast read-only Explorer role via active runtime adapter",
        )
        self.assertNotIn("scout", exceeded.stdout)
        self.assertNotIn("cindy_subagent", exceeded.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp) / "session"
            session.mkdir()
            events = session / "events.jsonl"
            events.write_text(
                "\n".join(
                    [
                        json.dumps({"toolName": "skill", "arguments": {"skill": "m2-dispatcher"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "skills/m2-dispatcher/SKILL.md"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "handoff/demo-goal/spec.md"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "src/a.py"}}),
                        json.dumps({"toolName": "view", "arguments": {"path": "src/a.py"}}),
                        json.dumps({"toolName": "read", "arguments_json": json.dumps({"file_path": "src/b.py"})}),
                        json.dumps({"toolName": "bash", "arguments": {"command": "cat src/c.py"}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            small_res = run_cli("check-read-budget", "--events-jsonl", str(events), "--max-direct-reads", "8", "--json")
            self.assertEqual(small_res.returncode, 0, small_res.stderr)
            small_doc = json.loads(small_res.stdout)
            self.assertFalse(small_doc["exceeded"])
            self.assertEqual(small_doc["direct_read_count"], 3)
            self.assertEqual(small_doc["direct_read_paths"], ["src/a.py", "src/b.py", "src/c.py"])

            many_events = [
                json.dumps({"toolName": "view", "arguments": {"path": f"src/module_{i}.py"}})
                for i in range(1, 10)
            ]
            events.write_text("\n".join(many_events) + "\n", encoding="utf-8")
            dir_res = run_cli("check-context-read-budget", "--session-dir", str(session), "--json")
            self.assertEqual(dir_res.returncode, 0, dir_res.stderr)
            dir_doc = json.loads(dir_res.stdout)
            self.assertTrue(dir_doc["exceeded"])
            self.assertEqual(dir_doc["direct_read_count"], 9)
            self.assertEqual(
                dir_doc["recommendation"],
                "Delegate >8 file explorations to fast read-only Explorer role via active runtime adapter",
            )
            self.assertNotIn("scout", dir_res.stdout)
            self.assertNotIn("cindy_subagent", dir_res.stdout)

        for rel_skill in ("skills/personal-m2-assistant/SKILL.md", "skills/m2-dispatcher/SKILL.md"):
            skill_doc = (ROOT / rel_skill).read_text(encoding="utf-8")
            self.assertIn("Domain M2", skill_doc)
            self.assertIn("Explicit-M3-Only", skill_doc)
            self.assertIn("只有 Owner 明确指定为 `M3`", skill_doc)
            self.assertIn("Runtime Dispatch", skill_doc)
            self.assertIn("M1-in-Herdr", skill_doc)
            self.assertIn("herdr-dispatch.sh", skill_doc)
            self.assertIn("cindy_subagent", skill_doc)
            self.assertIn("cindy_orca", skill_doc)
            self.assertIn("target_session_id", skill_doc)
            self.assertIn("freehand", skill_doc)
            self.assertLessEqual(len(skill_doc.splitlines()), 180)
            self.assertLessEqual(len(skill_doc.encode("utf-8")), 12_288)

        m2_skill_doc = (ROOT / "skills/m2-dispatcher/SKILL.md").read_text(encoding="utf-8")
        role_contract_slice = m2_skill_doc.split("Runtime Dispatch Binding / Adapter", 1)[0]
        self.assertNotIn("cindy_subagent", role_contract_slice)
        self.assertIn("async: true, notify: false", m2_skill_doc)

        summary = run_cli("check-read-budget", "--summary", "--json")
        self.assertEqual(summary.returncode, 0, summary.stderr)
        self.assertEqual(json.loads(summary.stdout)["code"], "READ_BUDGET_SUMMARY")

        for bad_args in (
            ("check-read-budget", "--json"),
            ("check-read-budget", "--events-jsonl", "/nonexistent/events.jsonl", "--json"),
            ("check-read-budget", "--direct-reads", "-1", "--json"),
            ("check-read-budget", "--direct-reads", "3", "--max-direct-reads", "0", "--json"),
        ):
            bad_res = run_cli(*bad_args)
            self.assertEqual(bad_res.returncode, 2, bad_args)
            self.assertLessEqual(len(bad_res.stderr.splitlines()), 3)
            self.assertIn(REFERENCE, bad_res.stderr)

    def test_facts_positive_and_counter_cases(self) -> None:
        worktrees = run_cli("facts", "--worktrees", "--json")
        self.assertEqual(worktrees.returncode, 0, worktrees.stderr)
        worktree_doc = json.loads(worktrees.stdout)
        self.assertEqual(worktree_doc["gate_tier"], "soft_advisory_exit_0")
        self.assertGreaterEqual(worktree_doc["worktree_count"], 1)
        self.assertLessEqual(len(worktrees.stdout.encode()), 3850)
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp) / "facts.json"
            facts.write_text(json.dumps({"outer": {"answer": 42}}), encoding="utf-8")
            queried = run_cli("inspect-facts", "--json-file", str(facts), "--query-key", "outer/answer", "--json")
            self.assertEqual(queried.returncode, 0, queried.stderr)
            self.assertEqual(json.loads(queried.stdout)["value_preview"], "42")
        missing = run_cli("facts", "--json-file", str(Path(tmp) / "missing.json"), "--json")
        self.assertEqual(missing.returncode, 2)
        self.assertLessEqual(len(missing.stderr.splitlines()), 3)
        self.assertIn("skills/m2-dispatcher/references/eval-cases.json", missing.stderr)
        failed = run_cli("check-write-path", "--path", "skills/m2-dispatcher/SKILL.md")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("skills/m2-dispatcher/references/eval-cases.json", failed.stderr)

    def test_hygiene_facts_has_no_static_prose_echo(self) -> None:
        result = subprocess.run(
            [sys.executable, "skills/skill-contract/scripts/skill_contract.py", "hygiene-facts", "--skill", "m2-dispatcher", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document["advisory_counts"].get("fake-prose-echo-test", 0), 0)

    def test_eval_drawer_counter_case_ratio_and_public_contracts(self) -> None:
        contract = ROOT / "skills/skill-contract/scripts/skill_contract.py"
        eval_result = subprocess.run(
            [sys.executable, str(contract), "eval", "--skill", "m2-dispatcher", "--strict", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(eval_result.returncode, 0, eval_result.stdout + eval_result.stderr)
        audit_result = subprocess.run(
            [sys.executable, str(contract), "audit", "--skills", "m2-dispatcher", "--strict", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(audit_result.returncode, 0, audit_result.stdout + audit_result.stderr)
        self.assertIsInstance(json.loads(eval_result.stdout), dict)
        audit_doc = json.loads(audit_result.stdout)
        self.assertIsInstance(audit_doc, dict)
        drawer = json.loads((ROOT / "skills/m2-dispatcher/references/eval-cases.json").read_text())
        cases = drawer["active_cases"]
        self.assertTrue(8 <= len(cases) <= 16)
        counter_cases = [case for case in cases if "counter" in json.dumps(case, ensure_ascii=False).lower()]
        self.assertGreaterEqual(len(counter_cases) / len(cases), 0.33)

    def test_m2_receipt_watch_payload_pre_run_hook_and_counter_cases(self) -> None:
        self.assertTrue(os.access(RECEIPT_WATCH_SCRIPT, os.X_OK))
        self.assertLessEqual(len(RECEIPT_WATCH_SCRIPT.read_text(encoding="utf-8").splitlines()), 250)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_dir = root / "sample-repo"
            buddy_ws = root / "buddy-ws"
            res = run_receipt_watch(
                "--goal", "demo-watch",
                "--repo", str(repo_dir),
                "--buddy-workspace", str(buddy_ws),
                "--min-bytes", "60",
                "--json",
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(res.stdout)
            self.assertTrue(doc["ok"])
            self.assertEqual(doc["spec_path"], str(buddy_ws.resolve(strict=False) / "handoff/demo-watch/spec.md"))
            self.assertEqual(doc["receipt_path"], str(buddy_ws.resolve(strict=False) / "handoff/demo-watch/receipt.md"))

            hook = doc["pre_run_hook_args"]
            self.assertEqual(hook["scheduleName"], "watch-demo-watch-receipt")
            self.assertEqual(hook["workingDir"], str(buddy_ws.resolve(strict=False)))
            self.assertEqual(len(hook["script"].splitlines()), 6)
            self.assertIn("CINDY_PRECHECK_OK", hook["script"])
            self.assertIn("process.exit(2)", hook["script"])

            sched = doc["schedule_create_args"]
            self.assertEqual(sched["cronExpr"], "*/2 * * * *")
            self.assertTrue(sched["recurring"])
            self.assertTrue(sched["bindToCurrentSession"])
            self.assertTrue(sched["prompt"].startswith("First tool call: schedule_delete"))
            self.assertIn("herdr workspace close", sched["prompt"])
            self.assertIn(doc["receipt_path"], sched["prompt"])

            dispatch_cmd = doc["m1_dispatch_cmd"]
            self.assertIn("git -C", dispatch_cmd)
            self.assertIn("worktree add -b feat/demo-watch", dispatch_cmd)
            self.assertNotIn("worktree add -B", dispatch_cmd)
            self.assertIn("show-ref --verify --quiet refs/heads/feat/demo-watch", dispatch_cmd)
            self.assertIn("rev-parse --path-format=absolute --git-common-dir", dispatch_cmd)
            self.assertIn("herdr-dispatch.sh", dispatch_cmd)
            self.assertIn("--new-workspace --no-reuse-existing --role team_lead", dispatch_cmd)
            self.assertIn("demo-watch-goal-tl-r1", dispatch_cmd)
            self.assertIn("ci-monitor.py", dispatch_cmd)
            self.assertIn("git checkout main && git pull --ff-only origin main", dispatch_cmd)
            self.assertIn("git worktree remove --force", dispatch_cmd)
            self.assertIn("herdr_workspace_id", dispatch_cmd)

            # Verify generated worktree-preparation shell prefix against real git repos:
            # 1) creates new branch/worktree from origin/main
            # 2) reuses valid linked worktree on feat/<goal>
            # 3) fails closed on non-worktree directory or wrong-repo worktree
            # 4) preserves existing unmerged commits on feat/<goal> without resetting
            origin = root / "origin.git"
            subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
            subprocess.run(["git", "init", "-b", "main", str(repo_dir)], check=True, capture_output=True)
            for cmd in (
                ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
                ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
                ["git", "-C", str(repo_dir), "remote", "add", "origin", str(origin)],
            ):
                subprocess.run(cmd, check=True, capture_output=True)
            (repo_dir / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo_dir), "push", "-u", "origin", "main"], check=True, capture_output=True)

            wt_path = root / "wt-demo"
            wt_res = run_receipt_watch(
                "--goal", "demo-watch",
                "--repo", str(repo_dir),
                "--worktree-dir", str(wt_path),
                "--buddy-workspace", str(buddy_ws),
                "--json",
            )
            self.assertEqual(wt_res.returncode, 0, wt_res.stderr)
            prep_cmd = json.loads(wt_res.stdout)["m1_dispatch_cmd"].split(") && ", 1)[0] + ")"

            # 1) fresh creation from origin/main
            p1 = subprocess.run(["bash", "-c", prep_cmd], capture_output=True, text=True)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue((wt_path / ".git").is_file())
            # 2) idempotent reuse on valid linked worktree
            p2 = subprocess.run(["bash", "-c", prep_cmd], capture_output=True, text=True)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            # 3) preserve unmerged commit when worktree is removed and re-added
            (wt_path / "wip.txt").write_text("unmerged work\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt_path), "add", "wip.txt"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(wt_path), "commit", "-m", "wip"], check=True, capture_output=True)
            wip_sha = subprocess.run(["git", "-C", str(wt_path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            subprocess.run(["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(wt_path)], check=True, capture_output=True)
            p3 = subprocess.run(["bash", "-c", prep_cmd], capture_output=True, text=True)
            self.assertEqual(p3.returncode, 0, p3.stderr)
            readded_sha = subprocess.run(["git", "-C", str(wt_path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(readded_sha, wip_sha)
            # 4) fail closed if path is a plain directory instead of a linked worktree of repo_dir
            subprocess.run(["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(wt_path)], check=True, capture_output=True)
            wt_path.mkdir()
            p4 = subprocess.run(["bash", "-c", prep_cmd], capture_output=True, text=True)
            self.assertNotEqual(p4.returncode, 0)

            # Execute generated Node ESM preRunHook across missing, small, and ready states.
            hook_file = root / "hook.mjs"
            hook_file.write_text(hook["script"], encoding="utf-8")
            missing_run = subprocess.run(["node", str(hook_file)], capture_output=True, text=True)
            self.assertEqual(missing_run.returncode, 2)
            receipt_file = Path(doc["receipt_path"])
            receipt_file.parent.mkdir(parents=True, exist_ok=True)
            receipt_file.write_text("x" * 60, encoding="utf-8")
            small_run = subprocess.run(["node", str(hook_file)], capture_output=True, text=True)
            self.assertEqual(small_run.returncode, 2)
            receipt_file.write_text("x" * 61, encoding="utf-8")
            ready_run = subprocess.run(["node", str(hook_file)], capture_output=True, text=True)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertIn("CINDY_PRECHECK_OK", ready_run.stdout)

            # Default buddy workspace falls back to CINDY_BUDDY_WORKSPACE env var.
            env = dict(os.environ)
            env["CINDY_BUDDY_WORKSPACE"] = str(buddy_ws)
            env_res = run_receipt_watch("--goal", "demo-env", "--repo", str(repo_dir), "--json", env=env)
            self.assertEqual(env_res.returncode, 0, env_res.stderr)
            self.assertEqual(json.loads(env_res.stdout)["buddy_workspace"], str(buddy_ws.resolve(strict=False)))

            # Text mode emits compact key=value summary.
            text_res = run_receipt_watch("--goal", "demo-watch", "--repo", str(repo_dir), "--buddy-workspace", str(buddy_ws))
            self.assertEqual(text_res.returncode, 0, text_res.stderr)
            self.assertIn("schedule_name=watch-demo-watch-receipt", text_res.stdout)

            # Negative counterexamples: invalid goal slug, path traversal, negative min-bytes, missing --repo.
            for bad_args in (
                ("--goal", "../escape", "--repo", str(repo_dir), "--json"),
                ("--goal", "bad/slash", "--repo", str(repo_dir), "--json"),
                ("--goal", "demo-watch", "--repo", str(repo_dir), "--min-bytes", "-1", "--json"),
                ("--goal", "demo-watch", "--json"),
            ):
                bad_res = run_receipt_watch(*bad_args)
                self.assertEqual(bad_res.returncode, 2, bad_args)
                self.assertLessEqual(len(bad_res.stderr.splitlines()), 3)
                self.assertIn("skills/m2-dispatcher/SKILL.md", bad_res.stderr)

        # Verify canonical rules and byte/line budgets across all three SKILL.md files.
        team_lead_doc = (ROOT / "skills/team-lead/SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(team_lead_doc.splitlines()), 100)
        self.assertLessEqual(len(team_lead_doc.encode("utf-8")), 12_288)
        self.assertIn("git pull --ff-only", team_lead_doc)
        self.assertIn("handoff/<goal>/receipt.md", team_lead_doc)
        self.assertIn("herdr_workspace_id", team_lead_doc)

        bootstrap_doc = (ROOT / "skills/agent-bootstrap/SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(bootstrap_doc.splitlines()), 100)
        self.assertLessEqual(len(bootstrap_doc.encode("utf-8")), 12_288)
        self.assertIn("m2_receipt_watch.py", bootstrap_doc)
        self.assertIn("preRunHook", bootstrap_doc)


if __name__ == "__main__":
    unittest.main()
