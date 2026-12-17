import tempfile
import unittest
from pathlib import Path

from rsi_evolution.problem_linkage import _reject_path
from rsi_warehouse.collectors.workflow_ledger import parse_ledger_metadata


class ProblemLinkageTests(unittest.TestCase):
    def test_metadata_contract_and_baseline(self):
        meta = parse_ledger_metadata([
            "# Goal: g1",
            "合同版本: `team-lead@db13bf7` · Linear: TIA-1",
            "Baseline: feat/x @ 594ab8cb6",
            "## Tasks",
            "合同版本: prose@bad",
        ])
        self.assertEqual(meta["skill_slug"], "team-lead")
        self.assertEqual(meta["skill_version"], "db13bf7")
        self.assertTrue(meta["skill_version_exact"])
        self.assertEqual(meta["baseline_sha"], "594ab8cb6")

    def test_metadata_variants(self):
        self.assertFalse(parse_ledger_metadata(["合同版本: team-lead@HEAD"])["skill_version_exact"])
        self.assertEqual(parse_ledger_metadata(["contract: skills/goal-task/SKILL.md"])["skill_slug"], "goal-task")
        self.assertEqual(parse_ledger_metadata(["基线: origin/main 5588a33d"])["baseline_sha"], "5588a33d")
        missing = parse_ledger_metadata(["ordinary prose team-lead@HEAD"])
        self.assertIsNone(missing["skill_slug"])
        self.assertEqual(missing["skill_version"], "unknown")

    def test_path_guards(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            with self.assertRaises(ValueError):
                _reject_path(base / ".." / "escape", label="corpus")
            with self.assertRaises(ValueError):
                _reject_path(base / ".copilot" / "state", label="runtime")
            link = base / "link"
            link.symlink_to(base)
            with self.assertRaises(ValueError):
                _reject_path(link / "child", label="output")


if __name__ == "__main__":
    unittest.main()
