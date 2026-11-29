#!/usr/bin/env python3
"""Replay self-disclosing CLI failures and healthy knowledge-digest paths."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DIGEST_VAULT = ROOT / "skills" / "knowledge-digest" / "scripts" / "digest_vault.py"
RESEARCH_LOOP = ROOT / "skills" / "knowledge-digest" / "scripts" / "skill_agent_research_loop.py"
CONTRACT = ROOT / "skills" / "skill-contract" / "scripts" / "skill_contract.py"


def run_script(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class KnowledgeDigestRetroLockTests(unittest.TestCase):
    def test_positive_failure_replays_disclosing_json_and_parser_guidance(self) -> None:
        failed_precheck = run_script(
            DIGEST_VAULT,
            "precheck-card",
            "--file",
            "/tmp/nonexistent-tia2-card.md",
        )
        self.assertEqual(failed_precheck.returncode, 1, failed_precheck.stderr)
        payload = json.loads(failed_precheck.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("missing_card_file", failed_precheck.stdout)
        self.assertLessEqual(len(failed_precheck.stderr.splitlines()), 3)
        self.assertIn("skills/knowledge-digest/references/templates.md", failed_precheck.stderr)
        self.assertIn("skills/knowledge-digest/references/eval-cases.json", failed_precheck.stderr)

        bad_flag = run_script(RESEARCH_LOOP, "loop-check", "--unexpected-flag")
        self.assertEqual(bad_flag.returncode, 2)
        self.assertLessEqual(len(bad_flag.stderr.splitlines()), 3)
        self.assertIn("Reference: skills/knowledge-digest/references/templates.md", bad_flag.stderr)
        self.assertIn("skills/knowledge-digest/references/eval-cases.json", bad_flag.stderr)

    def test_counter_cases_preserve_success_schemas_and_clean_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            card = root / "card.md"
            card.write_text(
                "---\n"
                "title: Replay Card\n"
                "category: 工程与设计\n"
                "updated: 2026-11-30\n"
                "---\n\n"
                "## 一句话本质（TL;DR）\n\n"
                "> A deterministic replay card.\n\n"
                "## 核心痛点问答（FAQ）\n\n"
                "- Q: Why? A: Because.\n\n"
                "## 立即可用清单\n\n"
                "- Run the check.\n",
                encoding="utf-8",
            )
            archive = run_script(
                DIGEST_VAULT,
                "archive",
                "--slug",
                "replay-card",
                "--category",
                "工程与设计",
                "--title",
                "Replay Card",
                "--file",
                str(card),
                "--vault-dir",
                str(vault),
            )
            self.assertEqual(archive.returncode, 0, archive.stderr)
            self.assertEqual(archive.stderr, "")
            self.assertTrue(json.loads(archive.stdout)["ok"])

            precheck = run_script(
                DIGEST_VAULT,
                "precheck-card",
                "--file",
                str(vault / "concepts" / "replay-card.md"),
                "--vault-dir",
                str(vault),
                "--require-index",
            )
            self.assertEqual(precheck.returncode, 0, precheck.stderr)
            self.assertEqual(precheck.stderr, "")
            self.assertTrue(json.loads(precheck.stdout)["ok"])

            ledger = vault / "topic-ledger.json"
            ledger.write_text(
                json.dumps(
                    {
                        "topics": [
                            {
                                "topic_key": "replay-topic",
                                "source_uri": "https://example.com/replay",
                                "question": "How does replay work?",
                                "learning_state": "learned",
                                "source_fingerprint": "replay",
                                "aliases": [],
                                "coverage_refs": [],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            reconcile = run_script(
                DIGEST_VAULT,
                "reconcile-state",
                "--vault-dir",
                str(vault),
                "--proposals-path",
                str(root / "proposals.jsonl"),
            )
            self.assertEqual(reconcile.returncode, 0, reconcile.stderr)
            self.assertEqual(reconcile.stderr, "")
            self.assertTrue(json.loads(reconcile.stdout)["ok"])

            ledger_for_loop = root / "loop-ledger.json"
            ledger_for_loop.write_text(json.dumps({"topics": []}), encoding="utf-8")
            loop_check = run_script(
                RESEARCH_LOOP,
                "loop-check",
                "--vault-dir",
                str(root / "loop-vault"),
                "--topic-ledger-path",
                str(ledger_for_loop),
                "--collected-tools-dir",
                str(root / "empty-tools"),
                "--radar-path",
                str(root / "missing-radar.json"),
                "--top",
                "1",
            )
            self.assertEqual(loop_check.returncode, 0, loop_check.stderr)
            self.assertEqual(loop_check.stderr, "")
            loop_payload = json.loads(loop_check.stdout)
            self.assertTrue(loop_payload["ok"])
            self.assertIn("status", loop_payload)
            self.assertIn("selected", loop_payload)

        hygiene = subprocess.run(
            [
                sys.executable,
                str(CONTRACT),
                "hygiene-facts",
                "--skill",
                "knowledge-digest",
                "--json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(hygiene.returncode, 0, hygiene.stderr)
        facts = json.loads(hygiene.stdout)
        self.assertEqual(facts["advisory_counts"].get("fake-prose-echo-test", 0), 0)


if __name__ == "__main__":
    unittest.main()
