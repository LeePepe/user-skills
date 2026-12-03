"""Regression twins for Owner selection, material separation, and scroll preservation."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from design_cases_core.saber_gates import audit_saber_dual_track, build_three_layer_funnel, compact_saber_route_t3

VERIFY = SCRIPTS / "verify_design_cases.py"
MATERIAL = "SABER_HARD_MATERIAL_SEPARATION"
DEBUG = "SABER_HARD_NO_DEBUG_JARGON_IN_UI"
COMPRESSION = "SABER_HARD_NO_HERO_OR_CHART_COMPRESSION"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(VERIFY), *args], capture_output=True, text=True, check=False)


class SaberPreservationTests(unittest.TestCase):
    def assert_codes(self, text: str, expected: set[str]) -> None:
        report = audit_saber_dual_track(text)
        self.assertFalse(report["saber_mode_active"])
        self.assertEqual({row["code"] for row in report["hard_violations"]}, expected, report)

    def test_owner_gate_survives_layer2_bypass_and_compact_cli_routes(self) -> None:
        for skip in (False, True):
            with self.subTest(skip_layer2=skip):
                funnel = build_three_layer_funnel(skip_layer2_native_demo=skip)
                t3 = {"three_layer_prototype_funnel": funnel}
                compact_saber_route_t3(t3)
                gate = funnel["layer_1_owner_taste_gate"]
                self.assertEqual(gate["event"], "EVT=NEED_OWNER_DECISION")
                self.assertIn("Open the HTML comparison", gate["action"])
                self.assertIn("selected_layer1_variant", gate["resume_when"])
                self.assertIn("Owner", gate["resume_when"])
                self.assertFalse(gate["layer2_skip_bypasses_gate"])
                self.assertEqual(t3["three_layer_prototype_funnel"]["layer_1_owner_taste_gate"], gate)
                for command in ("route", "flow-map"):
                    args = [command, "--summary"]
                    if command == "route":
                        args += ["--platform", "mobile"]
                    if skip:
                        args += ["--skip-layer2-native-demo"]
                    result = run_cli(*args)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("EVT=NEED_OWNER_DECISION", result.stdout)
                    self.assertIn("selected_layer1_variant", result.stdout)

    def test_material_proposals_and_shared_token_negated_twins(self) -> None:
        for proposal in (
            "60% light green + 30% medium green + 10% dark green",
            "Use an accent-tinted canvas and accent-tinted structure",
            "Canvas: light green; Structure: medium green; Single Accent: dark green",
            "Use monochrome accent-tinted soup for the structure",
            "90% dead cement gray + 10% green",
            "Use Color.primary.opacity(0.08) everywhere",
            "Structure uses Color.primary.opacity(0.08)",
        ):
            with self.subTest(proposal=proposal):
                self.assert_codes(proposal, {MATERIAL})
                self.assert_codes("; ".join("Forbid " + clause for clause in proposal.split(";")), set())
        self.assert_codes(
            "Canvas: neutral warm ivory, 0% accent tint. Structure: independent Warm Sandstone. "
            "Single Accent: green for P0. Keep ordinary bars in Warm Stone.", set(),
        )

    def test_debug_copy_proposals_negated_twins_and_non_ui_documentation(self) -> None:
        for jargon in ("实测 ⇄ 强风演练", "强风演练", "模拟演练", "Debug Mode", "Mock 演练", "演练模式", "Simulation Mode"):
            with self.subTest(jargon=jargon):
                proposal = f'Add a user-facing navigation pill "{jargon}"'
                self.assert_codes(proposal, {DEBUG})
                self.assert_codes("Forbid " + proposal, set())
                self.assert_codes(f'Navigation pill "{jargon}" is forbidden', set())
        self.assert_codes("严禁出现强风演练。", set())
        self.assert_codes('User-facing "Debug Mode" navigation toggles are forbidden.', set())
        self.assert_codes('Document the "Simulation Mode" diagnostic protocol for maintainers.', set())
        self.assert_codes('Forbid "Debug Mode" in UI; but add "Simulation Mode" to the header.', {DEBUG})
        self.assert_codes('No truncation, add a "Debug Mode" toggle.', {DEBUG})

    def test_scrollable_preservation_redlines_and_shared_token_negated_twins(self) -> None:
        for action in (
            "shrink the 210pt Hero ring to 152pt",
            "delete the 4 Stephen Few bullet progress bars",
            "remove data-ink charts",
            "collapse 5 full-width cards into a 148pt 2-column micro-Bento",
            "缩小 Hero 圆环到152pt",
            "删除4个 bullet 进度条",
        ):
            with self.subTest(action=action):
                proposal = f"To fit a ScrollView dashboard into a fixed 390x844 snapshot, {action}."
                self.assert_codes(proposal, {COMPRESSION})
                self.assert_codes("Never " + proposal, set())
                self.assert_codes(f"Never {action} to fit a fixed 844pt non-scrolling snapshot.", set())
        self.assert_codes(
            "Scrollable mobile ScrollView: preserve the declared 210pt Hero ring and bullet bars. "
            "Use L2 Card Peek above the bottom dock or a full-height scrollable snapshot; "
            "never cram into a fixed 844pt non-scrolling frame for vision-audit.", set(),
        )
        self.assert_codes("To fit a fixed 844pt snapshot:\n- Shrink the Hero ring to 152pt.", {COMPRESSION})
        self.assert_codes("Fixed 844pt snapshot.\nShrinking Hero dimensions is forbidden.", set())
        self.assert_codes("Never shrink the Hero, delete charts, or cram cards into micro-bentos to fit 844pt.", set())
        self.assert_codes("Fixed 844pt screenshot evidence.\n\n## Unrelated chart editor\nRemove charts from the saved draft.", set())

    def test_audit_code_debug_controls_comments_and_scoped_waivers(self) -> None:
        for control, jargon in (
            ("Text", "实测 ⇄ 强风演练"), ("Label", "强风演练"), ("Button", "模拟演练"),
            ("Picker", "演练模式"), ("Toggle", "Debug Mode"), ("Text", "Mock 演练"), ("Label", "Simulation Mode"),
        ):
            with self.subTest(control=control, jargon=jargon):
                snippet = f'struct Screen: View {{ var body: some View {{ {control}("{jargon}") }} }}'
                result = run_cli("audit-code", "--platform", "mobile", "--snippet", snippet)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertTrue(any(f["case_id"] == "DC-014" and f.get("code") == DEBUG for f in report["findings"]), report)
                waived = run_cli("audit-code", "--platform", "mobile", "--snippet", snippet + " // design-contract-allow: fixture")
                self.assertEqual(waived.returncode, 0, waived.stdout + waived.stderr)
        for snippet in ('Text(verbatim: "Simulation Mode")', 'Text("向上滑动查看更多 · Debug Mode")'):
            with self.subTest(snippet=snippet):
                result = run_cli("audit-code", "--platform", "mobile", "--snippet", snippet)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(any(f.get("code") == DEBUG for f in json.loads(result.stdout)["findings"]), result.stdout)
        clean = run_cli("audit-code", "--platform", "mobile", "--snippet", 'Text("今日最佳时段") // Text("Debug Mode")')
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    def test_audit_spec_always_active_redlines_and_clean_evidence(self) -> None:
        baseline = "Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\n"
        proposal = (
            'Use 60% light green + 30% medium green + 10% dark green.\n'
            'Add a navigation pill "实测 ⇄ 强风演练".\n'
            'Shrink the 210pt Hero ring to 152pt to fit a fixed 844pt snapshot.\n'
        )
        with tempfile.TemporaryDirectory(prefix="saber-preservation-", dir=SCRIPTS) as directory:
            spec = Path(directory) / "design.md"
            spec.write_text(baseline + proposal, encoding="utf-8")
            result = run_cli("audit-spec", str(spec))
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual({f["code"] for f in report["saber_dual_track"]["hard_violations"]}, {MATERIAL, DEBUG, COMPRESSION})
            self.assertIn("navigation-evidence-contract.md", result.stdout)
            spec.write_text(baseline + "\n".join("Forbid " + line for line in proposal.splitlines()), encoding="utf-8")
            result = run_cli("audit-spec", "--strict-spec-gaps", str(spec))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(json.loads(result.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
