"""Deterministic self-test runner for my-designer eval-cases.json regression cases."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from design_cases_core.vision_audit import ZERO_SCORE_VETO_SIGNATURES, aggregate_worst_of_platforms, validate_vision_response

_VERIFY = _SCRIPTS_DIR / "verify_design_cases.py"


def _run_verify(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(_VERIFY), *args], capture_output=True, text=True, check=False)


def run_eval_probe(name: str) -> int:
    tmp = Path(tempfile.mkdtemp(dir=str(_VERIFY.parent)))
    try:
        if name == "ev016-neg":
            r = _run_verify("audit-code", "--platform", "mobile", "--snippet", "VStack { unifiedTitleHeaderRow; if isExpanded { editableDescriptionBlock }; unifiedMetadataStatusPriorityTimestampRow; compactStatusCapsule(showLabel: isExpanded); inlineTagTrayPanel.transition(.opacity.combined(with: .move(edge: .top))) }")
            assert r.returncode == 1 and all(t in r.stdout for t in ("DC-016", "UI_EXPAND_STATE_MUTATION", "UI_HEADER_INTERLEAVED_INSERTION", "UI_UNCLIPPED_PANEL_OVERLAP")), r.stdout
            print(r.stdout)
            return 1
        if name == "ev019-pos":
            r = subprocess.run([sys.executable, "-m", "unittest", "scripts.test_my_designer_progressive_eval.SelfDisclosingGuidanceAndDualCasePersonaTests.test_failures_emit_exact_l1_reference_drawer_pointers_while_clean_runs_stay_quiet", "scripts.test_my_designer_progressive_eval.ManifestAndTriggerBoundaryReplayTests.test_design_vs_worker_skill_boundary_and_forbidden_build_tokens"], capture_output=True, text=True, check=False)
            assert r.returncode == 0, r.stdout + r.stderr
            print(r.stdout + r.stderr)
            return 0
        if name == "ev019-neg":
            r = _run_verify("--check-section-interactivity", "--snippet", "struct StaticBox: View { var body: some View { RoundedRectangle(cornerRadius: 8).fill(.blue) } }")
            assert r.returncode == 1 and "REJECT_STATIC_PLACEHOLDER" in r.stdout and "skills/my-designer/references/interaction-layering.md" in r.stdout, r.stdout
            print(r.stdout)
            return 1
        if name == "ev020-pos":
            v = tmp / "Good.swift"
            v.write_text('struct GoodView: View { var body: some View { Text("OK") } }\nstruct TokenTest { func check() { _ = Text("x").designTheme(t) /* design-contract-allow */ } }\n')
            s = tmp / "design.md"
            s.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\nAppearance tracks native OS appearance automatically; forbid custom in-app light/dark theme switchers.\n")
            r1, r2 = _run_verify("audit-code", "--platform", "mobile", str(v)), _run_verify("audit-spec", "--strict-spec-gaps", str(s))
            assert r1.returncode == 0 and json.loads(r1.stdout)["ok"] and r2.returncode == 0 and json.loads(r2.stdout)["ok"], r1.stdout + r2.stdout
            print(r1.stdout)
            return 0
        if name == "ev020-neg":
            s = tmp / "bad-design.md"
            s.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\nAdd an in-app light/dark theme toggle in the toolbar.\n")
            r1 = _run_verify("audit-code", "--platform", "mobile", "--snippet", "struct BadShell: View { var body: some View { ContentView().designTheme(theme).environment(\\.theme, Theme(isDark: true)) } }")
            r2 = _run_verify("audit-spec", "--strict-spec-gaps", str(s))
            assert r1.returncode == 1 and "UI_CUSTOM_THEME_PLUMBING" in r1.stdout and "appearance-ledger.md" in r1.stdout, r1.stdout
            assert r2.returncode == 1 and "SPEC_GAP_CUSTOM_THEME_TOGGLE" in r2.stdout and "appearance-ledger.md" in r2.stdout, r2.stdout
            print(r1.stdout, r2.stdout)
            return 1
        if name == "ev021-pos":
            r = _run_verify("audit-code", "--platform", "mobile", "--snippet", 'struct CleanCardMasterView: View { var body: some View { CyclingCardScaffold(title: "今日黄金骑行时间窗", icon: "sun.max.fill", iconTint: .orange, statusText: "最佳时段", primaryReadout: "14:00 - 16:30") { Text("19°C").font(.title2.monospacedDigit()) } } }')
            assert r.returncode == 0 and json.loads(r.stdout)["ok"], r.stdout
            print(r.stdout)
            return 0
        if name == "ev021-neg":
            r = _run_verify("audit-code", "--platform", "mobile", "--snippet", 'struct BadCJKTypographyView: View { var body: some View { VStack { Text("A5 · 今日黄金骑行时间窗").font(.system(size: 13, weight: .semibold, design: .monospaced)); Text("综合 86 分").font(.system(size: 14, weight: .bold, design: .rounded).monospacedDigit()) } } }')
            assert r.returncode == 1 and "UI_CJK_FONT_DESIGN_MISUSE" in r.stdout and "UI_SPEC_ID_DEBUG_LEAK" in r.stdout, r.stdout
            print(r.stdout)
            return 1
        if name == "ev022-pos":
            v = tmp / "OrthogonalView.swift"
            v.write_text('struct OrthogonalView: View { @State private var expanded = false; var body: some View { VStack { Text("86"); Text("极佳适宜 · 适合耐力拉练"); Text("环境 88 · 身体 84"); Text("19°C · 东北风 14km/h"); Text("睡眠 7.6h · 恢复 88%"); Text("昨骑 35.2km") } } }\n')
            s = tmp / "design.md"
            s.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\nSize L1 Hero to 55%–60% of the viewport so L2 Bento tiles peek at the bottom (Card Peek); 禁止写下拉查看分项指标提示。\n")
            r1, r2 = _run_verify("audit-code", "--platform", "mobile", str(v)), _run_verify("audit-spec", "--strict-spec-gaps", str(s))
            assert r1.returncode == 0 and json.loads(r1.stdout)["ok"] and r2.returncode == 0 and json.loads(r2.stdout)["ok"], r1.stdout + r2.stdout
            print(r1.stdout)
            return 0
        if name == "ev022-neg":
            s = tmp / "bad-design.md"
            s.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\nBetween L1 Hero and L2 Bento grid, render ⌄ 下拉查看分项指标与详情 and 点击卡片展开详情.\n")
            r1 = _run_verify("audit-code", "--platform", "mobile", "--snippet", 'struct BadEchoScreen: View { var body: some View { VStack { Text("86 · 19°C · 东北风 14km/h · 昨骑 35.2km · 恢复 88%"); Text("⌄ 下拉查看分项指标与详情"); Text("点击卡片展开详情"); Text("环境: 19°C · 东北风 14km/h"); Text("负荷: 昨骑 35.2km · 恢复 88%") } } }')
            r2 = _run_verify("audit-spec", "--strict-spec-gaps", str(s))
            assert r1.returncode == 1 and "UI_CROSS_LAYER_METRIC_ECHO" in r1.stdout and "UI_SCROLL_PROMPT_CLUTTER" in r1.stdout, r1.stdout
            assert r2.returncode == 1 and "SPEC_GAP_INSTRUCTIONAL_SCROLL_PROMPT" in r2.stdout and "interaction-layering.md" in r2.stdout, r2.stdout
            print(r1.stdout, r2.stdout)
            return 1
        if name == "ev023-saber-pos":
            r = subprocess.run([sys.executable, "-m", "unittest", "scripts.test_my_designer_retro.MyDesignerRetroTests.test_saber_9row_recipe_6dim_dual_track_8symptom_menu_and_3layer_funnel", "scripts.test_my_designer_retro.SaberContractReviewTests"], capture_output=True, text=True, check=False)
            assert r.returncode == 0, r.stdout + r.stderr
            regression = subprocess.run([sys.executable, str(_SCRIPTS_DIR / "tests" / "test_saber_preservation.py")], capture_output=True, text=True, check=False)
            assert regression.returncode == 0, regression.stdout + regression.stderr
            print(r.stdout + r.stderr + regression.stdout + regression.stderr)
            return 0
        if name == "ev023-saber-neg":
            s = tmp / "bad.md"
            s.write_text('# 9-Row Recipe\nSTYLE: Brutalist + Glassmorphic + Y2K\nUse full-screen mechanical linear easing.\nAnimate mascot jump as a static image sliding along a path.\nRandomly mix SF Symbols and Lucide across ordinary controls.\nUse robotic uniform grid spacing in illustrated scenes.\nUse 60% light green + 30% medium green + 10% dark green.\nAdd a navigation pill "实测 ⇄ 强风演练".\nShrink the Hero ring from 210pt to 152pt to fit a fixed 844pt snapshot.\n')
            r = _run_verify("audit-spec", str(s))
            codes = ("SABER_HARD_STYLE_MASHUP_CONFLICT", "SABER_HARD_FULLSCREEN_LINEAR_EASING", "SABER_HARD_MATERIAL_SEPARATION", "SABER_HARD_NO_DEBUG_JARGON_IN_UI", "SABER_HARD_NO_HERO_OR_CHART_COMPRESSION", "SABER_POSE_CHANGE_THROUGH_MOVEMENT", "SABER_ICON_FAMILY_AND_SCALE", "SABER_ROOMY_SCENE_COMPOSITION")
            assert r.returncode == 1 and all(code in r.stdout for code in codes), r.stdout
            print(r.stdout)
            return 1
        if name == "ev023-pos":
            s = tmp / "design.md"
            s.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error, Stale-While-Revalidate.\nDeprecated Test Clauses: N/A.\n| 动效 | 目的 | 可取消性 | Reduce Motion 替代表现 |\n|---|---|---|---|\n| Drawer | orientation | interruptible spring | 140ms crossfade + tint cue |\nLooping pulse: 频率 0.8Hz, 幅度 4%, 持续时间 2s, 关闭方式 tap-to-stop.\n")
            w = tmp / "ok.css"
            w.write_text("@media (hover: hover) and (pointer: fine) { .card:hover { transform: translateY(-4px); } } .popover { transform: scale(0.96); transition: 180ms cubic-bezier(0.22, 1, 0.36, 1); }")
            r1 = _run_verify("audit-spec", "--strict-spec-gaps", str(s))
            r2 = _run_verify("audit-code", "--platform", "web", str(w))
            r3 = _run_verify("route", "--platform", "mobile", "--dimensions", "motion-interaction")
            assert r1.returncode == 0 and json.loads(r1.stdout)["ok"], r1.stdout
            assert r2.returncode == 0 and json.loads(r2.stdout)["ok"], r2.stdout
            assert "motion.md" in r3.stdout, r3.stdout
            print(r1.stdout)
            return 0
        if name == "ev023-neg":
            bs = tmp / "bad.md"
            bs.write_text("Desktop NavigationSplitView; mobile NavigationStack.\nStates: empty, loading, error.\nDeprecated Test Clauses: N/A.\nPopover spring enters from scale(0.5) with 5s oscillation at 0.2 Hz; pull-to-refresh clears cached items to show spinner.\n")
            r1 = _run_verify("audit-spec", "--strict-spec-gaps", str(bs))
            r2 = _run_verify("audit-code", "--platform", "mobile", "--snippet", 'struct BadHover: View { var body: some View { Text("Tap").onHover { _ in } } }')
            r3 = _run_verify("audit-code", "--platform", "web", "--snippet", ".row:hover { transform: translateY(-4px); } .modal { transform: scale(0.5); }")
            for sig in ZERO_SCORE_VETO_SIGNATURES:
                ok_v, _, norm = validate_vision_response({"pass": True, "score": 95, "zero_score_vetoes": [sig], "defects": []})
                assert ok_v and norm["pass"] is False and norm["score"] == 0, sig
            w = aggregate_worst_of_platforms({"mobile": 35, "desktop": 96})
            assert w["overall_score"] == 35 and w["worst_platform"] == "mobile" and w["pass"] is False
            assert r1.returncode == 1 and all(c in r1.stdout for c in ("SPEC_GAP_MOTION_CONTRACT_COLUMNS", "SPEC_GAP_LOOP_OR_VESTIBULAR_HAZARD", "SPEC_GAP_HIGH_FREQ_OR_BALLOON_MOTION", "SPEC_GAP_SWR_SPINNER_WIPE")), r1.stdout
            assert r2.returncode == 1 and "DC-022" in r2.stdout and r3.returncode == 1 and "DC-022" in r3.stdout and "UI_MOTION_CHOREOGRAPHY_SLOP" in r3.stdout, r2.stdout + r3.stdout
            print(r1.stdout, r2.stdout, r3.stdout)
            return 1
        raise ValueError(f"unknown probe: {name}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(run_eval_probe(sys.argv[1]))
