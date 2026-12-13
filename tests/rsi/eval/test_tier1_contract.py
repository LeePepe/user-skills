from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from rsi_eval.tier1_contract import run_tier1_contract


class Tier1ContractTests(unittest.TestCase):
    def _skill(self, root: Path) -> Path:
        skill = root / "demo-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: demo-skill\ndescription: Clean test skill.\n---\n\n# Demo\n",
            encoding="utf-8",
        )
        return skill

    def test_valid_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = self._skill(root)
            cases = root / "eval-cases.json"
            cases.write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "active_cases": [
                            {
                                "id": "EV-DEMO-001",
                                "file": "skills/demo-skill/SKILL.md",
                                "assertions": [{"fatal": True, "passed": True}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(run_tier1_contract(skill, cases).status, "pass")

    def test_missing_required_files_fail_closed_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            verdict = run_tier1_contract(Path(tmp) / "missing", Path(tmp) / "missing.json")
            self.assertEqual(verdict.status, "incomplete_evidence")
            self.assertTrue(verdict.missing_artifacts)

    def test_failed_fatal_assertion_is_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = self._skill(root)
            cases = root / "eval-cases.json"
            cases.write_text(
                json.dumps({"active_cases": [{"id": "x", "assertions": [{"fatal": True, "passed": False}]}]}),
                encoding="utf-8",
            )
            self.assertEqual(run_tier1_contract(skill, cases).status, "fail")


if __name__ == "__main__":
    unittest.main()
