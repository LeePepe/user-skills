"""G-06 Wave 4: strict, hermetic contract CLI compatibility matrix."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PYTHON = os.environ.get("PYTHON", sys.executable)


def run_contract(*args: str, home: Path) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(ROOT / "packages" / "rsi")
    proc = subprocess.run(
        [PYTHON, "-B", "skills/skill-contract/scripts/skill_contract.py", *args],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


class G06W4CLICompatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        skill = self.root / "skills" / "demo"
        (skill / ".claude-plugin").mkdir(parents=True)
        (skill / "references").mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: demo\ndescription: \"Demo fixture\"\n---\n\n# Demo\n",
            encoding="utf-8",
        )
        (skill / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "demo", "description": "Demo", "version": "1.0.0"}),
            encoding="utf-8",
        )
        self.db = self.root / "falcon.sqlite"
        with sqlite3.connect(self.db) as conn:
            conn.executescript(
                """
                create table sources (id integer primary key, name text);
                create table requests (
                    id integer primary key, source_id integer, summary_json text,
                    review_state text, received_request text, upstream_response text,
                    status text, received_at text
                );
                create table reviews (request_id integer, state text, note text);
                """
            )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _json(self, *args: str, rc: int = 0) -> dict:
        actual, stdout, stderr = run_contract(*args, home=self.home)
        self.assertEqual(actual, rc, stderr)
        self.assertTrue(stdout.strip(), f"empty JSON stdout for {args!r}: {stderr}")
        payload = json.loads(stdout)
        self.assertTrue(payload, f"empty JSON payload for {args!r}")
        self.assertIsInstance(payload, dict)
        return payload

    def test_all_canonical_and_alias_commands_are_live(self) -> None:
        repo = str(self.root)
        queue = str(self.root / "queue.jsonl")
        state = str(self.root / "state.json")
        db = str(self.db)
        # Exactly the 19 canonical parser commands; aliases are exercised below.
        commands = [
            ("init", "--skill", "new-skill", "--category", "test", "--repo", repo),
            ("sink-rule", "--skill", "demo", "--kind", "regex-gate", "--value", "fixture", "--repo", repo),
            ("add-case", "--skill", "demo", "--title", "fixture", "--cmd", f'{PYTHON} -c "print(1)"', "--repo", repo),
            ("eval", "--all", "--repo", repo, "--no-cache"),
            ("eval-target", "--skills", "demo", "--repo", repo),
            ("description-eval", "--all", "--repo", repo),
            ("sync-jev-stars", "--skill", "demo", "--repo", repo, "--db-path", db, "--state-file", state, "--dry-run"),
            ("auto-harvest-jev", "--all", "--repo", repo, "--db-path", db, "--state-file", state, "--dry-run"),
            ("enqueue-evolution", "--skill", "demo", "--repo", repo, "--queue-path", queue),
            ("precheck-evolution", "--repo", repo, "--queue-path", queue, "--dry-run"),
            ("claim-evolution", "--repo", repo, "--queue-path", queue),
            ("complete-evolution", "--skill", "demo", "--outcome", "healthy_false_alarm", "--repo", repo, "--queue-path", queue),
            ("list-evolution", "--repo", repo, "--queue-path", queue),
            ("calibrate-jev", "--repo", repo, "--db-path", db, "--replay-json", "{}", "--dry-run"),
            ("uptake-eval", "--skill", "demo", "--target-dir", repo),
            ("audit", "--repo", repo, "--no-cache"),
            ("version", "--skill", "demo", "--repo", repo, "--no-cache"),
            ("versions", "--repo", repo, "--no-cache"),
            ("hygiene-facts", "--repo", repo),
        ]
        for command in commands:
            with self.subTest(command=command[0]):
                payload = self._json(*command)
                self.assertTrue(payload)

        # All three public aliases, including both hygiene aliases.
        self._json("replay-jev", "--repo", repo, "--db-path", db, "--replay-json", "{}", "--dry-run")
        self._json("facts", "--repo", repo)
        self._json("inspect-json", "--repo", repo)

    def test_sink_rule_repo_is_live_and_does_not_touch_real_repo(self) -> None:
        target = self.root / "skills" / "demo" / "references" / "regex-gates.json"
        before = (ROOT / "skills" / "demo").exists()
        self._json("sink-rule", "--skill", "demo", "--kind", "regex-gate", "--value", "fixture", "--repo", str(self.root))
        self.assertTrue(target.is_file())
        self.assertEqual(before, (ROOT / "skills" / "demo").exists())
        self.assertFalse((ROOT / "skills" / "demo" / "references" / "regex-gates.json").exists())

    def test_unknown_flags_remain_exit_two_with_stderr_and_default_is_hermetic(self) -> None:
        rc, stdout, stderr = run_contract("audit", "--not-a-real-flag", home=self.home)
        self.assertEqual(rc, 2)
        self.assertFalse(stdout.strip())
        self.assertTrue(stderr.strip())

        payload = self._json("--repo", str(self.root), "--no-cache")
        self.assertIsInstance(payload, dict)

    def test_shims_and_fs_guard_contracts(self) -> None:
        retro = ROOT / "skills/skill-retro/scripts/skill_retro.py"
        contract = ROOT / "skills/skill-contract/scripts/skill_contract.py"
        self.assertLessEqual(len(retro.read_text(encoding="utf-8").splitlines()), 120)
        self.assertLessEqual(len(contract.read_text(encoding="utf-8").splitlines()), 120)
        fs_guard = (ROOT / "skills/skill-contract/scripts/skill_runtime/fs_guard.py").read_text(encoding="utf-8")
        for symbol in (
            "_SF_DATALESS", "resolve_vendor_repos_root", "format_logical_vendor_repos_root",
            "is_safe_local_file", "is_safe_local_dir", "safe_read_text", "get_cached", "put_cached", "atomic_write_json",
        ):
            self.assertIn(symbol, fs_guard)


if __name__ == "__main__":
    unittest.main()
