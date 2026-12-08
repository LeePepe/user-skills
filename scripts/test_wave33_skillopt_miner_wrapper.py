"""Wave 33 regression coverage for the read-only SkillOpt miner wrapper."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "skills" / "skill-retro" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import skillopt_mine  # noqa: E402


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class SkillOptMinerWrapperTests(unittest.TestCase):
    def test_preferences_define_domain_isolation_tiers(self) -> None:
        for token in ("work-local skills", "AGENTS.md", "tech-context.md", "semantic roles", "RFC 2606", "public shared skills"):
            self.assertIn(token, skillopt_mine.PREFERENCES)

    def test_preferences_include_progressive_disclosure_budgets(self) -> None:
        for token in ("Progressive Disclosure & File Budgets", "<=180 lines", "<=160 lines", "<=25 lines", "One-In-One-Out"):
            self.assertIn(token, skillopt_mine.PREFERENCES)

    def test_preferences_require_evidence_backed_single_real_eval(self) -> None:
        for token in (
            "6. Evidence-Backed Single Real Eval (No Mock Pairing)",
            "real historical evidence",
            "add 1 real eval case",
            "active_cases <= 15",
            "One-In-One-Out",
            "do not fabricate synthetic mock positive/counter pairs or prose-echo tests",
        ):
            self.assertIn(token, skillopt_mine.PREFERENCES)

    def test_prepare_pi_strips_all_envelopes_and_preserves_tree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-pi-") as raw:
            root = Path(raw)
            sessions, output = root / "sessions", root / "clean"
            sessions.mkdir()
            header = {"type": "session", "version": 3, "id": "s1", "cwd": "/repo"}
            first = {"type": "message", "id": "m1", "parentId": None,
                     "message": {"role": "user", "content": [
                         {"type": "text", "text": (
                             "<cindy-extra-writable-directories>secret wrapper</cindy-extra-writable-directories>\n"
                             "[Session handoff · internal context]\nold context\n"
                             "== End of handoff note; the user's new message follows ==\n"
                             "[客户端说明]\nmetadata line\n\nImplement the requested feature."
                         )}]}}
            second = {"type": "message", "id": "m2", "parentId": "m1",
                      "message": {"role": "user", "content": (
                          "[消息来源]\nwrapper\n需要回复时再用 cindy_mcp_call_tool call\n\n"
                          "Keep this intent.\n\n---\n[Scheduled run context]\nnoise"
                      )}}
            third = {"type": "message", "id": "m3", "parentId": "m2",
                     "message": {"role": "assistant", "content": "unchanged"}}
            path = sessions / "s1.jsonl"
            path.write_text("\n".join(json.dumps(x) for x in (header, first, second, third)) + "\n")
            stale = output / "stale.jsonl"
            output.mkdir()
            stale.write_text("stale\n")

            report = skillopt_mine.prepare_pi_sessions(sessions, output, max_sessions=35, lookback_hours=168)

            self.assertTrue(report["ok"])
            self.assertFalse(stale.exists())
            cleaned = [json.loads(line) for line in (output / "s1.jsonl").read_text().splitlines()]
            self.assertEqual([r["id"] for r in cleaned if "id" in r], ["s1", "m1", "m2", "m3"])
            self.assertEqual(cleaned[2]["message"]["content"], "Keep this intent.")
            user_text = cleaned[1]["message"]["content"][0]["text"]
            self.assertTrue(user_text.startswith("Implement the requested feature."))
            self.assertLess(user_text.index("Implement"), 240)
            self.assertEqual(_mode(output), 0o700)
            self.assertEqual(_mode(output / "s1.jsonl"), 0o600)

    def test_enrich_tasks_buckets_valid_skills_and_scrubs_pii(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-enrich-") as raw:
            root = Path(raw)
            skills = root / "skills"
            for name in ("skill-contract", "skill-retro"):
                (skills / name).mkdir(parents=True)
                (skills / name / "SKILL.md").write_text("# Skill\n")
            email = "person@" + "gmail.com"
            payload = {"tasks": [
                {"id": "a", "intent": f"Use skills/skill-contract/SKILL.md to audit {email}",
                 "context_excerpt": f"Email {email}", "attempted_solution": "ran checks"},
                {"id": "b", "skill_hint": "not-a-skill", "intent": "unclassified weather task"},
                {"id": "c", "skill_hint": "skill-retro", "intent": "retain the valid hint"},
            ]}
            enriched = skillopt_mine.enrich_task_payload(payload, skills, sessions_dir=root / "none", copilot_db=root / "none.db")
            self.assertTrue(enriched["reviewed"])
            by_id = {task["id"]: task for task in enriched["tasks"]}
            self.assertEqual(by_id["a"]["skill_hint"], "skill-contract")
            self.assertEqual(by_id["b"]["skill_hint"], "")
            self.assertEqual(by_id["c"]["skill_hint"], "skill-retro")
            self.assertNotIn(email, json.dumps(enriched))
            self.assertEqual(enriched["bucket_counts"]["_unassigned"], 1)
            with self.assertRaises(ValueError):
                skillopt_mine.enrich_task_payload({"tasks": "wrong"}, skills)

    def test_precheck_reports_new_then_idle_with_watermark(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-precheck-") as raw:
            root = Path(raw)
            sessions = root / "sessions"
            sessions.mkdir()
            session = sessions / "s.jsonl"
            session.write_text('{"type":"session","id":"s"}\n')
            watermark = root / "state" / "watermark.json"
            db = root / "missing.db"
            result = skillopt_mine.check_precheck(sessions, db, watermark, lookback_hours=168)
            self.assertTrue(result["new_sessions"])
            skillopt_mine.advance_watermark(watermark, result)
            idle = skillopt_mine.check_precheck(sessions, db, watermark, lookback_hours=168)
            self.assertFalse(idle["new_sessions"])
            self.assertEqual(_mode(watermark), 0o600)
            time.sleep(0.01)
            session.write_text('{"type":"session","id":"s"}\n{"type":"message"}\n')
            os.utime(session, None)
            renewed = skillopt_mine.check_precheck(sessions, db, watermark, lookback_hours=168)
            self.assertTrue(renewed["new_sessions"])
            completed = subprocess.run(
                [sys.executable, str(SCRIPT_DIR / "skillopt_mine.py"), "precheck", "--cindy-precheck",
                 "--sessions-dir", str(sessions), "--copilot-db", str(db), "--watermark-file", str(watermark), "--json"],
                text=True, capture_output=True,
            )
            self.assertEqual(completed.returncode, 0)
            self.assertTrue(completed.stdout.startswith("CINDY_PRECHECK_OK\n"))

    def test_mock_run_stages_only_outside_project(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-run-") as raw:
            root = Path(raw)
            project, skills, sessions, staging, state = (root / n for n in ("repo", "skills", "sessions", "staging", "state"))
            project.mkdir(); sessions.mkdir(); skills.mkdir()
            (skills / "skill-contract").mkdir()
            (skills / "skill-contract" / "SKILL.md").write_text("# Skill contract\n")
            (sessions / "pi.jsonl").write_text(json.dumps({"type": "session", "id": "p1"}) + "\n")
            fake = root / "fake-skillopt"
            fake.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
args=sys.argv[1:]
if args[0] == 'harvest':
    out=pathlib.Path(args[args.index('--output')+1])
    source=args[args.index('--source')+1]
    task={'id':source, 'intent':'Use skills/skill-contract/SKILL.md to verify a change', 'source_sessions':[]}
    out.write_text(json.dumps({'tasks':[task]}))
    print(json.dumps({'tasks':[task]}))
else:
    print(json.dumps({'accepted':True, 'gate_no_regression':True, 'edits':[{'op':'add','content':'When auditing, run the verification gate.'}]}))
""", encoding="utf-8")
            fake.chmod(0o755)
            args = [
                str(SCRIPT_DIR / "skillopt_mine.py"), "run", "--sources", "pi,copilot_cli",
                "--backend", "mock", "--sessions-dir", str(sessions), "--copilot-db", str(root / "missing.db"),
                "--skills-root", str(skills), "--staging-root", str(staging), "--state-dir", str(state),
                "--skillopt-bin", str(fake), "--pi-clean-dir", str(root / "pi-clean"), "--project", str(project), "--json",
            ]
            completed = subprocess.run([sys.executable, *args], text=True, capture_output=True)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(completed.stdout)
            self.assertTrue(result["ok"])
            self.assertEqual(result["accepted_candidate_count"], 1)
            self.assertFalse((project / ".skillopt-sleep").exists())
            self.assertEqual(list(project.iterdir()), [])
            summary = Path(result["summary_path"]).expanduser()
            self.assertEqual(_mode(summary), 0o600)
            self.assertEqual(_mode(summary.parent), 0o700)
            self.assertTrue((state / "skillopt-latest-staging.json").is_file())
            self.assertTrue((state / "skillopt-mine-watermark.json").is_file())
            self.assertEqual(_mode(state / "skillopt-latest-staging.json"), 0o600)

    def test_discover_skills_follows_symlinks_and_routes_work_tasks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-symlinks-") as raw:
            root = Path(raw)
            user_repo = root / "user-skills" / "skills"
            job_repo = root / "job skills"
            agents_hub = root / ".agents" / "skills"
            agents_hub.mkdir(parents=True)
            for name in ("skill-retro", "my-designer"):
                (user_repo / name).mkdir(parents=True)
                (user_repo / name / "SKILL.md").write_text(f"# {name}\n")
                (agents_hub / name).symlink_to(user_repo / name)
            for name in ("pr-auto-review", "my-pr-supervisor"):
                (job_repo / name).mkdir(parents=True)
                (job_repo / name / "SKILL.md").write_text(f"# {name}\n")
                (agents_hub / name).symlink_to(job_repo / name)

            discovered = skillopt_mine.discover_skills(agents_hub)
            self.assertEqual(discovered, {"skill-retro", "my-designer", "pr-auto-review", "my-pr-supervisor"})

            payload = {
                "tasks": [
                    {
                        "id": "t_pra_1",
                        "project": "/tmp/worktrees/w7432878c",
                        "intent": "Read ~/Development/handoff/pr-auto-review/review-7432878-r4-gpt61-prompt.md; return the report",
                        "context_excerpt": "diff mentions design.md in another repo",
                    },
                    {
                        "id": "t_pra_2",
                        "project": "/tmp/handoff",
                        "intent": "Load the pr-auto-review skill. Read pending payload ~/Development/handoff/pr-auto-review/pending.json.",
                        "context_excerpt": "reviewing design.md changes",
                    },
                ]
            }
            enriched = skillopt_mine.enrich_task_payload(payload, agents_hub)
            by_id = {t["id"]: t for t in enriched["tasks"]}
            self.assertEqual(by_id["t_pra_1"]["skill_hint"], "pr-auto-review")
            self.assertEqual(by_id["t_pra_1"]["skill_tier"], "work")
            self.assertEqual(by_id["t_pra_2"]["skill_hint"], "pr-auto-review")
            self.assertEqual(by_id["t_pra_2"]["skill_tier"], "work")
            self.assertEqual(enriched["tier_bucket_counts"].get("work"), 2)

    def test_zero_pii_gate_rejects_residual_private_terms(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-pii-") as raw:
            root = Path(raw)
            skills = root / "skills"
            (skills / "demo").mkdir(parents=True)
            (skills / "demo" / "SKILL.md").write_text("# Demo\n")
            relations = root / "relations.json"
            relations.write_text(json.dumps({"current_user": {"display_names": ["SensitiveAlias"]}}))
            with mock.patch.dict(os.environ, {"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(relations)}):
                result = skillopt_mine.enrich_task_payload(
                    {"tasks": [{"id": "x", "skill_hint": "demo", "intent": "SensitiveAlias runs the audit"}]}, skills
                )
                self.assertNotIn("SensitiveAlias", result["tasks"][0]["intent"])
                self.assertIn("<role_user>", result["tasks"][0]["intent"])

    def test_run_follows_skill_symlinks_isolates_fanout_and_forwards_model(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave33-symlink-") as raw:
            root = Path(raw)
            project, sessions, skills, real_skills = (root / n for n in ("repo", "sessions", "skills", "physical-skills"))
            project.mkdir(); sessions.mkdir(); skills.mkdir(); (real_skills / "demo").mkdir(parents=True)
            (real_skills / "demo" / "SKILL.md").write_text("# Demo\n")
            (skills / "demo").symlink_to(real_skills / "demo", target_is_directory=True)
            (sessions / "pi.jsonl").write_text(json.dumps({"type": "session", "id": "p1"}) + "\n")
            self.assertIn("demo", skillopt_mine.discover_skills(skills))
            fake = root / "fake-skillopt"
            fake.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
args=sys.argv[1:]
with open(os.environ['SKILLOPT_TEST_LOG'], 'a') as out:
    out.write(json.dumps(args) + '\\n')
if args[0] == 'harvest':
    out=pathlib.Path(args[args.index('--output')+1])
    task={'id':'pi', 'intent':'Use skills/demo/SKILL.md to verify a change', 'source_sessions':[]}
    out.write_text(json.dumps({'tasks':[task]}))
    print(json.dumps({'tasks':[task]}))
else:
    print(json.dumps({'accepted':True, 'gate_no_regression':True, 'edits':[]}))
""", encoding="utf-8")
            fake.chmod(0o755)
            home = root / "home"
            home.mkdir()
            for model in ("gpt-test", ""):
                suffix = model or "default"
                log = root / f"calls-{suffix}.jsonl"
                args = [
                    sys.executable, str(SCRIPT_DIR / "skillopt_mine.py"), "run", "--sources", "pi",
                    "--lookback-hours", "168.0", "--backend", "mock", "--sessions-dir", str(sessions),
                    "--copilot-db", str(root / "missing.db"), "--skills-root", str(skills),
                    "--staging-root", str(root / f"staging-{suffix}"), "--state-dir", str(root / f"state-{suffix}"),
                    "--skillopt-bin", str(fake), "--pi-clean-dir", str(root / f"pi-clean-{suffix}"),
                    "--project", str(project), "--json",
                ]
                if model:
                    args += ["--model", model]
                env = dict(os.environ, SKILLOPT_TEST_LOG=str(log), HOME=str(home))
                completed = subprocess.run(args, text=True, capture_output=True, env=env)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                config = home / ".skillopt-sleep" / "config.json"
                self.assertEqual(_mode(config), 0o600)
                self.assertEqual(json.loads(config.read_text())["preferences"], skillopt_mine.PREFERENCES)
                calls = [json.loads(line) for line in log.read_text().splitlines()]
                harvest, mine = calls[0], calls[1]
                self.assertEqual(harvest[harvest.index("--preferences") + 1], skillopt_mine.PREFERENCES)
                self.assertEqual(mine[mine.index("--preferences") + 1], skillopt_mine.PREFERENCES)
                self.assertEqual(harvest[harvest.index("--lookback-hours") + 1], "168")
                target = (real_skills / "demo" / "SKILL.md").resolve()
                self.assertEqual(mine[mine.index("--target-skill-path") + 1], str(target))
                self.assertEqual(mine[mine.index("--skill-root") + 1], str(target.parent.parent))
                task_payload = json.loads(Path(mine[mine.index("--tasks-file") + 1]).read_text())
                self.assertEqual([task["skill_hint"] for task in task_payload["tasks"]], ["demo"])
                self.assertEqual([task["skill_tier"] for task in task_payload["tasks"]], ["single_repo"])
                expected_model = model or "gemini-4-neon"
                self.assertEqual(mine[mine.index("--model") + 1] if "--model" in mine else "", expected_model)


if __name__ == "__main__":
    unittest.main()
