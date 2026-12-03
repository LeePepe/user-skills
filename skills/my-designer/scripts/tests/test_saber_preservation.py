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
POSE_MOVEMENT = "SABER_POSE_CHANGE_THROUGH_MOVEMENT"
ICON_FAMILY = "SABER_ICON_FAMILY_AND_SCALE"
ROOMY_SCENE = "SABER_ROOMY_SCENE_COMPOSITION"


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

    def test_t1_pose_change_through_movement_hard_and_soft_twins(self) -> None:
        for proposal in (
            "Animate mascot jump as a static image sliding along a path from pad A to pad B",
            "Slide a static sprite mechanically from A to B without pose change",
            "角色跳跃采用静态图片沿路径机械平移",
        ):
            with self.subTest(proposal=proposal):
                self.assert_codes(proposal, {POSE_MOVEMENT})
                self.assert_codes("Forbid " + proposal, set())
                self.assert_codes("严禁" + proposal, set())

        # Locomotion without 4-stage pose sequence -> soft advisory SABER_POSE_CHANGE_THROUGH_MOVEMENT pointing to interaction-layering.md
        missing_stages = audit_saber_dual_track("Mascot frog jumps across lilypads on tap.")
        self.assertEqual(missing_stages["hard_violations"], [])
        self.assertEqual({a["code"] for a in missing_stages["soft_advisories"]}, {POSE_MOVEMENT})
        self.assertEqual(
            missing_stages["soft_advisories"][0]["reference_drawer"],
            "skills/my-designer/references/interaction-layering.md",
        )

        # Locomotion with 4-stage pose sequence + negated static slide -> 0 hard violations, 0 soft advisories
        complete_pose = audit_saber_dual_track(
            "Mascot frog jumps across lilypads using 4-stage pose change: "
            "Prepare -> Face travel direction -> Leave surface -> Landing response "
            "(forbid static image sliding along a path; prefers-reduced-motion crossfade fallback)."
        )
        self.assertEqual(complete_pose["hard_violations"], [])
        self.assertEqual(complete_pose["soft_advisories"], [])

    def test_t1_icon_family_exceptions_and_dual_scale_inspection_twins(self) -> None:
        for proposal in (
            "Mix line and filled icon families across toolbar and card controls",
            "Randomly mix SF Symbols and Lucide across ordinary navigation controls",
            "在普通导航与卡片控件中随机混用线性与填充图标",
        ):
            with self.subTest(proposal=proposal):
                self.assert_codes(proposal, {ICON_FAMILY})
                self.assert_codes("Never " + proposal, set())

        # Useful domain silhouette exception while keeping 1 global icon family -> passes cleanly
        exception_ok = audit_saber_dual_track(
            "Lock 1 global icon family (SF Symbols) for ordinary controls; never mix line and filled icon families randomly. "
            "Keep useful workout posture silhouette exceptions for exercise cards, and inspect custom icons at actual small display size (16-28pt) and enlarged size."
        )
        self.assertEqual(exception_ok["hard_violations"], [])
        self.assertEqual(exception_ok["soft_advisories"], [])

        # Custom icons/mascots without 16-28pt + enlarged dual-scale check -> soft advisory SABER_ICON_FAMILY_AND_SCALE
        no_scale_check = audit_saber_dual_track("Design custom mascots and custom badges for achievement milestones.")
        self.assertEqual(no_scale_check["hard_violations"], [])
        self.assertEqual({a["code"] for a in no_scale_check["soft_advisories"]}, {ICON_FAMILY})
        self.assertEqual(
            no_scale_check["soft_advisories"][0]["reference_drawer"],
            "skills/my-designer/references/appearance-ledger.md",
        )

    def test_t1_roomy_scene_composition_proportions_and_real_user_photo_twins(self) -> None:
        for proposal in (
            "Use robotic uniform grid spacing in illustrated scenes",
            "Render a giant teacup towering over a chair with mismatched object proportions",
            "Verify sticker frames using studio-only placeholders beside user-generated photos",
            "采用机械均匀间距的场景，茶杯比椅子大，仅用摄影棚占位图测试用户照片",
        ):
            with self.subTest(proposal=proposal):
                self.assert_codes(proposal, {ROOMY_SCENE})
                self.assert_codes("Forbid " + proposal, set())
                self.assert_codes("严禁" + proposal, set())

        # Spatial scene / user-photo overlay missing Empty/Sparse/Full or real user photo side-by-side check -> soft advisory
        missing_scene_checks = audit_saber_dual_track(
            "Compose an illustrated scene and sticker board where custom stickers sit beside user photos."
        )
        self.assertEqual(missing_scene_checks["hard_violations"], [])
        self.assertEqual({a["code"] for a in missing_scene_checks["soft_advisories"]}, {ROOMY_SCENE})
        self.assertEqual(
            missing_scene_checks["soft_advisories"][0]["reference_drawer"],
            "skills/my-designer/references/breathing-and-clarity.md",
        )

        # Complete roomy scene spec -> 0 hard violations, 0 soft advisories
        clean_scene = audit_saber_dual_track(
            "Compose an illustrated scene and sticker board with varied organic grouping, believable real-world relative proportions, "
            "and shared perspective (forbid robotic uniform grid spacing in illustrated scenes). "
            "Verify Empty / Sparse / Full states, and when custom stickers sit beside user photos, run side-by-side verification next to real user photos."
        )
        self.assertEqual(clean_scene["hard_violations"], [])
        self.assertEqual(clean_scene["soft_advisories"], [])


if __name__ == "__main__":
    unittest.main()
