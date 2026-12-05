from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOWTO_FLOW = ROOT / "skills" / "howto" / "scripts" / "howto_flow.py"
HOWTO_GUARD = ROOT / "skills" / "howto" / "scripts" / "howto_guard.py"
SKILL_RETRO = ROOT / "skills" / "skill-retro" / "scripts" / "skill_retro.py"
HOWTO_SKILL_MD = ROOT / "skills" / "howto" / "SKILL.md"
WORKFLOW_HUB_SKILL_MD = ROOT / "skills" / "workflow-hub" / "SKILL.md"
HOWTO_NODES_MD = ROOT / "skills" / "workflow-hub" / "references" / "how-to-nodes.md"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class HowtoSystemThemeAndGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.flow = _load_module("test_howto_flow_apple_theme", HOWTO_FLOW)
        cls.guard = _load_module("test_howto_guard_apple_theme", HOWTO_GUARD)

    def test_semantic_catalog_restored_and_graph_neighbors_render(self) -> None:
        catalog = self.flow.parse_howto_catalog()
        self.assertGreaterEqual(catalog["node_count"], 30)
        self.assertEqual(catalog["broken_edge_count"], 16)
        for node in catalog["nodes"]:
            self.assertNotEqual(node["title"], node["id"], f"Node {node['id']} missing semantic title")
            self.assertNotIn("node-owned contract", node["inbound_internal"])
            self.assertNotIn("child evidence", node["calls"])
            self.assertNotIn("parent receipt", node["points_to"])
        for tk in catalog["broken_edges"]:
            self.assertNotEqual(tk["edge"], "restore declared edge")

        graph_proc = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--graph"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(graph_proc.returncode, 0, graph_proc.stderr)
        self.assertIn("L4–L1 四层控制论金字塔", graph_proc.stdout)
        self.assertIn("L4 人类掌舵层", graph_proc.stdout)
        self.assertIn("L3 熵减与自演进层", graph_proc.stdout)
        self.assertIn("L2 协同编排层", graph_proc.stdout)
        self.assertIn("L1 专项执行层", graph_proc.stdout)
        self.assertIn("How-To 5-Stage Macro Lifecycle Pipeline", graph_proc.stdout)
        self.assertLess(
            graph_proc.stdout.index("L4–L1 四层控制论金字塔"),
            graph_proc.stdout.index("How-To 5-Stage Macro Lifecycle Pipeline"),
        )
        self.assertIn("1. 信号与入口", graph_proc.stdout)
        self.assertIn("5. 个人数据飞轮", graph_proc.stdout)

        default_proc = subprocess.run(
            [sys.executable, str(HOWTO_FLOW)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(default_proc.returncode, 0, default_proc.stderr)
        for layer in ("L4 人类掌舵层", "L3 熵减与自演进层", "L2 协同编排层", "L1 专项执行层"):
            self.assertIn(layer, default_proc.stdout)

        pyramid_proc = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--pyramid", "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(pyramid_proc.returncode, 0, pyramid_proc.stderr)
        graph_json = json.loads(pyramid_proc.stdout)
        self.assertTrue(graph_json["ok"])
        self.assertEqual(list(graph_json["cybernetic_pyramid"].keys()), ["L4", "L3", "L2", "L1"])
        self.assertEqual(len(graph_json["cybernetic_pyramid"]["L4"]["responsibilities"]), 4)
        self.assertEqual(graph_json["cybernetic_pyramid"]["L4"]["human_gate_node_ids"], ["I5", "G1"])
        self.assertEqual(graph_json["cybernetic_pyramid"]["L3"]["node_ids"], ["P2", "P3", "P7", "P8"])
        self.assertEqual(graph_json["cybernetic_pyramid"]["L2"]["node_ids"], ["I7", "E6", "E10", "E11"])
        self.assertIn("E2", graph_json["cybernetic_pyramid"]["L1"]["node_ids"])
        self.assertEqual(len(graph_json["stages"]), 5)
        self.assertGreater(graph_json["calls_edge_count"], 25)
        self.assertGreater(graph_json["points_to_edge_count"], 40)

        nb_proc = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--neighbors", "E2"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(nb_proc.returncode, 0, nb_proc.stderr)
        self.assertIn("Local Neighborhood Card: E2 Bug List", nb_proc.stdout)
        self.assertIn("Cybernetic Layer (控制论层级)", nb_proc.stdout)
        self.assertIn("`L1`", nb_proc.stdout)
        self.assertIn("Upstream (被谁调用/流转自)", nb_proc.stdout)
        self.assertIn("E4a Triage Bug", nb_proc.stdout)
        self.assertIn("TK-02", nb_proc.stdout)

        nb_e2_json = self.flow.build_neighbors("E2")
        self.assertEqual(nb_e2_json["cybernetic_layer"], "L1")
        self.assertFalse(nb_e2_json["bridges_l4_human_gate"])

        nb_p3_proc = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--neighbors", "P3", "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(nb_p3_proc.returncode, 0, nb_p3_proc.stderr)
        nb_p3_json = json.loads(nb_p3_proc.stdout)
        self.assertEqual(nb_p3_json["cybernetic_layer"], "L3")
        self.assertIn("Agent Helping Agent Improve", nb_p3_json["cybernetic_label"])

        nb_i7_json = self.flow.build_neighbors("I7")
        self.assertEqual(nb_i7_json["cybernetic_layer"], "L2")
        nb_i5_json = self.flow.build_neighbors("I5")
        self.assertEqual(nb_i5_json["cybernetic_layer"], "L1")
        self.assertTrue(nb_i5_json["bridges_l4_human_gate"])

        bad_nb = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--neighbors", "E999"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_nb.returncode, 1)
        self.assertFalse(json.loads(bad_nb.stdout)["ok"])

    def test_lookup_surfaces_apple_system_appearance_without_web_css_framing(self) -> None:
        for query in (
            "dark mode system theme",
            "system theme",
            "designtheme",
            "nsappearance",
            "uitraitcollection",
            "暗黑模式 系统外观",
            "平行主题",
        ):
            with self.subTest(query=query):
                proc = subprocess.run(
                    [sys.executable, str(HOWTO_FLOW), "--lookup", query, "--json"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertTrue(payload["ok"])
                node_ids = [node["id"] for node in payload["matched_nodes"][:4]]
                self.assertEqual(node_ids, ["E7", "P7", "E4", "E9"])
                self.assertIn("my-designer", payload["target_skills"])
                self.assertIn("skill-contract", payload["target_skills"])
                guidance = payload.get("guidance", "")
                self.assertIn("Apple OS-Native Dynamic System Appearance", guidance)
                self.assertIn("NSAppearance", guidance)
                self.assertIn("UITraitCollection", guidance)
                self.assertIn("@Environment(\\.colorScheme)", guidance)
                self.assertNotIn("prefers-color-scheme", guidance)
                self.assertLess(len(proc.stdout.encode("utf-8")), 12288)

    def test_skill_retro_probes_report_post_fix_contracts(self) -> None:
        def run_isolated_probe(skill: str) -> subprocess.CompletedProcess[str]:
            with tempfile.TemporaryDirectory(prefix="howto-probe-") as home_dir:
                home = Path(home_dir)
                (home / "Development").mkdir()
                (home / "Development" / "user-skills").symlink_to(ROOT)
                env = os.environ.copy()
                env["HOME"] = home_dir
                return subprocess.run(
                    [sys.executable, str(SKILL_RETRO), "probe", "--skill", skill, "--fast", "--json"],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )

        howto_probe = run_isolated_probe("howto")
        self.assertEqual(howto_probe.returncode, 0, howto_probe.stderr)
        howto_signals = json.loads(howto_probe.stdout)["skills"][0]["signals"]
        self.assertEqual(howto_signals["l1_unwired_drawers"], 0)
        self.assertEqual(howto_signals["l2_exit2_post_fix"], 0)
        self.assertEqual(howto_signals["aci_output_bloat_count"], 0)
        self.assertEqual(howto_signals["internal_doc_cli_drift_count"], 0)

        workflow_probe = run_isolated_probe("workflow-hub")
        self.assertEqual(workflow_probe.returncode, 0, workflow_probe.stderr)
        workflow_signals = json.loads(workflow_probe.stdout)["skills"][0]["signals"]
        self.assertFalse(workflow_signals["eval_escape_gap"])
        self.assertGreaterEqual(workflow_signals["eval_counter_case_ratio"], 0.25)

    def test_validate_recipe_enforces_jev_falcon_redline_without_blocking_normal_http(self) -> None:
        bad_jev = (
            "- **Inbound**: Daily email pulse\n"
            "- **Internal**: POST directly to http://127.0.0.1:7024/v1/systemone for classification\n"
            "- **Calls**: I3, I4\n"
            "- **PointsTo**: I5\n"
            "- **Trigger & Notify**: Pulse P1\n"
        )
        bad_proc = subprocess.run(
            [sys.executable, str(HOWTO_GUARD), "validate-recipe", "--text", bad_jev],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bad_proc.returncode, 1)
        stderr_lines = [ln for ln in bad_proc.stderr.strip().splitlines() if ln.strip()]
        self.assertLessEqual(len(stderr_lines), 3)
        self.assertIn("skills/howto/references/jev-systemone-guide.md", bad_proc.stderr)

        for valid_recipe in (
            (
                "- **Inbound**: Release hook\n"
                "- **Internal**: Verify `/api/live` with `curl -fsSL https://example.com/api/live`\n"
                "- **Calls**: E9, E12\n"
                "- **PointsTo**: G2\n"
                "- **Trigger & Notify**: Hook P1\n"
            ),
            (
                "- **Inbound**: Daily email pulse\n"
                "- **Internal**: Route through Falcon 127.0.0.1:19823/v1/systemone (`FALCON_SOURCE_KEY`); never call 127.0.0.1:7024/v1/systemone directly\n"
                "- **Calls**: I3, I4\n"
                "- **PointsTo**: I5\n"
                "- **Trigger & Notify**: Pulse P1\n"
            ),
        ):
            with self.subTest(recipe=valid_recipe):
                ok_proc = subprocess.run(
                    [sys.executable, str(HOWTO_GUARD), "validate-recipe", "--text", valid_recipe],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)

    def test_validate_recipe_rejects_custom_and_parallel_theme_engines_with_3line_pointer(self) -> None:
        bad_recipes = (
            (
                "- **Inbound**: Product UI settings request\n"
                "- **Internal**: Add `.designTheme` modifier and persist theme state machine\n"
                "- **Calls**: E7, P7, E4, E9\n"
                "- **PointsTo**: G1, I5\n"
                "- **Trigger & Notify**: Manual P0/P1\n"
            ),
            (
                "- **Inbound**: iOS Settings\n"
                "- **Internal**: Persist @AppStorage(\"themeMode\") with an in-app theme toggle\n"
                "- **Calls**: E7, E4, E9\n"
                "- **PointsTo**: G1\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
            (
                "- **Inbound**: macOS UI task\n"
                "- **Internal**: Build a Web-CSS-style parallel theme engine for dark mode\n"
                "- **Calls**: E7, E4, E9\n"
                "- **PointsTo**: I5\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
            (
                "- **Inbound**: 桌面端设置页改版\n"
                "- **Internal**: 自建应用内暗黑模式开关与平行主题状态机\n"
                "- **Calls**: E7, E4, E9\n"
                "- **PointsTo**: I5\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
            (
                "- **Inbound**: UI migration\n"
                "- **Internal**: Never use .designTheme, but add an in-app theme switcher\n"
                "- **Calls**: E7, P7, E4, E9\n"
                "- **PointsTo**: G1\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
            (
                "- **Inbound**: UI cleanup\n"
                "- **Internal**: Remove .designTheme and wire an in-app theme toggle\n"
                "- **Calls**: E7, P7, E4, E9\n"
                "- **PointsTo**: G1\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
        )
        for recipe in bad_recipes:
            with self.subTest(recipe=recipe):
                proc = subprocess.run(
                    [sys.executable, str(HOWTO_GUARD), "validate-recipe", "--text", recipe],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 1, proc.stdout)
                payload = json.loads(proc.stdout)
                self.assertFalse(payload["ok"])
                codes = {v["code"] for v in payload["violations"]}
                self.assertIn("custom_theme_engine_violation", codes)
                stderr_lines = [ln for ln in proc.stderr.strip().splitlines() if ln.strip()]
                self.assertGreaterEqual(len(stderr_lines), 1)
                self.assertLessEqual(len(stderr_lines), 3, proc.stderr)
                self.assertTrue(stderr_lines[-1].startswith("Reference:"), proc.stderr)

    def test_validate_recipe_allows_apple_native_appearance_and_prohibition_clauses(self) -> None:
        good_recipes = (
            (
                "- **Inbound**: Apple UI appearance update\n"
                "- **Internal**: Follow Apple OS system appearance via NSAppearance / UITraitCollection / "
                "@Environment(\\.colorScheme) + semantic dynamic tokens; never build custom .designTheme, "
                "in-app theme switchers, or Web-CSS-style parallel theme engines.\n"
                "- **Calls**: E7, P7, E4, E9\n"
                "- **PointsTo**: G1, I5\n"
                "- **Trigger & Notify**: Manual P0/P1\n"
            ),
            (
                "- **Inbound**: Legacy cleanup\n"
                "- **Internal**: Remove .designTheme plumbing and use @Environment(\\.colorScheme) instead of custom theme switcher.\n"
                "- **Calls**: E7, E4, E9\n"
                "- **PointsTo**: G1\n"
                "- **Trigger & Notify**: Manual P1\n"
            ),
            HOWTO_SKILL_MD.read_text(encoding="utf-8"),
            HOWTO_NODES_MD.read_text(encoding="utf-8"),
        )
        for text in good_recipes:
            with self.subTest(sample=text[:60]):
                report = self.guard.validate_recipe(text)
                self.assertTrue(report["ok"], report)

        scaffold = self.flow.scaffold_tuple("replace .designTheme with system appearance")
        self.assertTrue(scaffold["ok"], scaffold)
        self.assertTrue(scaffold["guard_validation"]["ok"])

    def test_doc_budgets_and_no_web_css_parallel_theme_assumption(self) -> None:
        skill_text = HOWTO_SKILL_MD.read_text(encoding="utf-8")
        hub_text = WORKFLOW_HUB_SKILL_MD.read_text(encoding="utf-8")
        nodes_text = HOWTO_NODES_MD.read_text(encoding="utf-8")
        self.assertLessEqual(len(skill_text.splitlines()), 180)
        self.assertLess(len(skill_text.encode("utf-8")), 12_100)
        howto_dir = HOWTO_SKILL_MD.parent
        for reference in (howto_dir / "references").glob("*.md"):
            self.assertLess(reference.stat().st_size, 12_000, reference)
        for script in (howto_dir / "scripts").glob("*.py"):
            cap = 795 if script == HOWTO_FLOW else 800
            self.assertLessEqual(len(script.read_text().splitlines()), cap, script)
        eval_path = howto_dir / "references" / "eval-cases.json"
        self.assertLessEqual(eval_path.stat().st_size, 16_384)
        self.assertLessEqual(len(json.loads(eval_path.read_text())["active_cases"]), 15)
        self.assertLessEqual(len(hub_text.splitlines()), 180)
        self.assertLessEqual(len(hub_text.encode("utf-8")), 12 * 1024)
        self.assertLessEqual(len(nodes_text.splitlines()), 160)
        self.assertLessEqual(len(nodes_text.encode("utf-8")), 12 * 1024)
        for doc_text in (skill_text, hub_text, nodes_text):
            self.assertIn("L4", doc_text)
            self.assertIn("L3", doc_text)
            self.assertIn("L2", doc_text)
            self.assertIn("L1", doc_text)
        self.assertNotIn("prefers-color-scheme", skill_text)
        self.assertNotIn("prefers-color-scheme", nodes_text)


class NativePortingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.flow = _load_module("test_howto_native_porting_flow", HOWTO_FLOW)
        cls.guard = _load_module("test_howto_native_porting_guard", HOWTO_GUARD)

    @staticmethod
    def recipe(internal: str) -> str:
        return (
            "Inbound: Native-to-X cross-platform port request\n"
            f"Internal: {internal}\n"
            "Calls: E7 -> E6 -> E4 -> E9\n"
            "PointsTo: G1 / I5 with state/visual parity and min(platform_scores)\n"
            "Trigger & Notify: Manual P1\n"
        )

    def run_cli(self, path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], dict]:
        proc = subprocess.run(
            [sys.executable, str(path), *args], cwd=ROOT, capture_output=True, text=True, check=False,
        )
        return proc, json.loads(proc.stdout)

    def test_porting_lookup_and_reuse_manifest(self) -> None:
        for query in (
            "native port", "cross-platform", "port to HarmonyOS", "port to Android",
            "Build native. Port with agents", "跨平台移植", "原生移植",
        ):
            with self.subTest(query=query):
                proc, payload = self.run_cli(HOWTO_FLOW, "--lookup", query, "--json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertFalse(payload["unresolved"])
                self.assertEqual(payload["matched_scenario"], "native-first-agent-porting")
                self.assertEqual([n["id"] for n in payload["matched_nodes"][:4]], ["E7", "E6", "E4", "E9"])
                self.assertEqual(payload["porting_contract"]["frozen_artifacts"],
                                 ["visual_tokens", "state_machine", "screenshot_baseline"])
                self.assertEqual(payload["porting_contract"]["target_platforms"], ["HarmonyOS", "Web", "macOS", "Android"])
                self.assertIn("min(platform_scores)", payload["guidance"])
                self.assertTrue((ROOT / payload["reference_drawers"][0]).is_file())
                self.assertLess(len(proc.stdout.encode()), 12_288)
        for query in ("cross-platform", "跨平台移植"):
            proc, manifest = self.run_cli(HOWTO_FLOW, "--reuse-manifest", query, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue({"my-designer", "team-lead", "apple-qa-explorer"}.issubset(
                {item["skill"] for item in manifest["must_reuse_skills"]}))
            self.assertIn("Build native. Port with agents.", manifest["reuse_manifest_markdown"])
            self.assertIn("screenshot_baseline", manifest["reuse_manifest_markdown"])

    def test_porting_scaffold_is_executable_guarded_recipe(self) -> None:
        for query in ("native port", "port to HarmonyOS", "跨平台移植"):
            with self.subTest(query=query):
                proc, scaffold = self.run_cli(HOWTO_FLOW, "--scaffold-tuple", query, "--json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(scaffold["guard_validation"]["ok"])
                self.assertIn("E7, E6, E4, E9", scaffold["five_tuple"]["Calls"])
                self.assertIn("freeze visual_tokens + state_machine + screenshot_baseline before porting", scaffold["markdown"])
                checked, result = self.run_cli(HOWTO_GUARD, "validate-recipe", "--text", scaffold["markdown"])
                self.assertEqual(checked.returncode, 0, checked.stderr)
                self.assertTrue(result["ok"])

    def test_porting_recipe_rejects_compromise_missing_bundle_and_freeze_bypass(self) -> None:
        bundle = "Perfect a native master first; freeze visual_tokens + state_machine + screenshot_baseline before porting."
        bad = (
            ("Start with a lowest-common-denominator cross-platform UI wrapper.", "native_first_compromise_violation"),
            (bundle + " Then add a cross-platform UI wrapper.", "native_first_compromise_violation"),
            (bundle + " Never use a cross-platform UI wrapper and add a lowest-common-denominator wrapper.", "native_first_compromise_violation"),
            ("Use a native master and port immediately.", "native_porting_bundle_missing"),
            ("Native master; freeze visual_tokens + state_machine before porting.", "native_porting_bundle_missing"),
            ("Native master; visual_tokens + state_machine + screenshot_baseline.", "native_porting_bundle_missing"),
            ("Native master; freeze visual_tokens; skip state_machine and screenshot_baseline.", "native_porting_bundle_missing"),
            (bundle + " Skip screenshot_baseline.", "native_porting_freeze_bypass"),
            ("Native master; port to Android before freezing visual_tokens + state_machine + screenshot_baseline.", "native_porting_freeze_bypass"),
            (bundle + " Do not freeze the screenshot baseline.", "native_porting_freeze_bypass"),
            ("原生母版；先移植再冻结视觉 Token + 状态机 + 截图基线。", "native_porting_freeze_bypass"),
        )
        for internal, expected_code in bad:
            with self.subTest(internal=internal):
                proc, result = self.run_cli(HOWTO_GUARD, "validate-recipe", "--text", self.recipe(internal))
                self.assertEqual(proc.returncode, 1, proc.stdout)
                self.assertIn(expected_code, {v["code"] for v in result["violations"]})
                self.assertLessEqual(len(proc.stderr.strip().splitlines()), 3)
                self.assertIn("native-first-agent-porting.md", proc.stderr)

    def test_porting_recipe_accepts_frozen_native_source_and_unrelated_work(self) -> None:
        good = (
            "Perfect a native master first; freeze visual_tokens + state_machine + screenshot_baseline before porting; never use a lowest-common-denominator cross-platform UI wrapper.",
            "Perfect one native master; freeze visual tokens, state machine and screenshot baseline; never skip freezing; never port before freezing the bundle.",
            "先打磨原生母版；冻结视觉 Token + 状态机 + 截图基线；禁止最大公约数框架妥协；再移植。",
            "Polish iOS SwiftUI first; freeze visual tokens + state machine + screenshot baseline before porting without a cross-platform UI wrapper.",
            "Polish an interactive single-file HTML prototype first; freeze visual_tokens + state_machine + screenshot_baseline before porting.",
        )
        for internal in good:
            with self.subTest(internal=internal):
                result = self.guard.validate_recipe(self.recipe(internal))
                self.assertTrue(result["ok"], result)
        unrelated = self.recipe("Verify the existing release.").replace("Native-to-X cross-platform port request", "Release request")
        self.assertTrue(self.guard.validate_recipe(unrelated)["ok"])
        proc, result = self.run_cli(HOWTO_GUARD, "check-nodes")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(result["ok"])
        missing, _ = self.run_cli(HOWTO_GUARD, "validate-recipe")
        self.assertEqual(missing.returncode, 1)


class HowtoPositiveDistillationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.flow = _load_module("test_howto_positive_flow", HOWTO_FLOW)
        import howto_positive_sink
        cls.sink = howto_positive_sink

    def test_truism_filter_does_not_discard_specific_rules(self) -> None:
        from unittest.mock import patch
        with patch.object(self.sink, "_falcon_nomination", side_effect=AssertionError("no model for truisms")):
            for text in self.sink.TRUISMS + ("Please write clean code; add unit tests.",):
                payload = self.sink.triage_positive_sink(text)
                self.assertEqual(payload["tier"], "tier_0_none")
                self.assertTrue(payload["obvious_truism"])
        specific = self.sink.triage_positive_sink("Add unit tests for cancellation after an actor hop", offline=True)
        self.assertEqual(specific["tier"], "tier_2_existing_skill_drawer")
        one_off = self.sink.triage_positive_sink({"rule_summary": "Use the current session identifier", "scope": "session"}, offline=True)
        self.assertEqual(one_off["tier"], "tier_0_none")

    def test_both_cli_entrypoints_emit_exact_three_line_cards(self) -> None:
        candidate = json.dumps({"rule_summary": "Preserve import watermark ordering", "repo": "demo",
                                "id": "instinct-demo", "evidence_refs": ["session-a"], "recurrence_count": 2})
        for entry in (HOWTO_FLOW, HOWTO_FLOW.with_name("howto_map_sink.py")):
            for flags in (("--distill", candidate), ("--positive-discussion", candidate),
                          ("--sink-triage", candidate, "--positive-discussion")):
                proc = subprocess.run([sys.executable, str(entry), *flags, "--offline", "--json"],
                                      cwd=ROOT, text=True, capture_output=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                result = json.loads(proc.stdout)
                self.assertEqual(result["tier"], "tier_1_repo_agents_or_test")
                self.assertEqual(result["instinct_id"], "instinct-demo")
                self.assertIn("demo/AGENTS.md", result["line3_target"])
                self.assertEqual(len(result["proposal_card_markdown"].splitlines()), 3)
                self.assertEqual(result["distillation_card"]["line1_rule"], result["line1_rule"])

    def test_tier3_overlap_recurrence_and_unavailable_radar_locks(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT / "skills/howto/tests") as directory:
            base = Path(directory)
            package = base / "canonical"
            (package / ".claude-plugin").mkdir(parents=True)
            (package / "SKILL.md").write_text("actor cancellation watermark", encoding="utf-8")
            (package / ".claude-plugin/plugin.json").write_text("{}", encoding="utf-8")
            radar = base / "radar.json"
            candidate = {"rule_summary": "quasar spectroscopy calibration", "domain_hint": "spectroscopy",
                         "capability_gap": True, "recurrence_count": 1}
            def route(**extra):
                return self.sink.triage_positive_sink(candidate, skills_root=base, radar_json=radar,
                                                     offline=True, **extra)
            missing = route()
            self.assertEqual(missing["radar_status"], "missing")
            self.assertTrue(missing["downgraded_from_tier_3"])
            for signal in ({"topic": "spectroscopy", "join_state": "gap"},
                           {"topic": "spectroscopy", "status": "workflow_only"},
                           {"mapped_topic_id": "spectroscopy", "orthogonal_candidate_signal": True}):
                snapshot = {"schema_version": "capability-radar/v1", "topic_join_matrix": [signal],
                            "bare_chat_gaps": {"hotspots": [signal]}}
                radar.write_text(json.dumps(snapshot), encoding="utf-8")
                before = radar.read_bytes()
                self.assertEqual(route()["tier"], "tier_3_new_skill_or_shared")
                self.assertEqual(radar.read_bytes(), before)
                for key in ("status", "collection_status"):
                    for state in ("unknown", "unavailable"):
                        snapshot["surfaces"] = [{key: state, "count": None}]
                        radar.write_text(json.dumps(snapshot), encoding="utf-8")
                        degraded = route()
                        self.assertEqual(degraded["radar_status"], "degraded_unavailable")
                        self.assertEqual(degraded["tier"], "tier_2_existing_skill_drawer")
                        self.assertIsNone(self.sink.read_radar(radar)["snapshot"]["surfaces"][0]["count"])
            candidate["recurrence_count"] = 2
            self.assertEqual(route()["tier"], "tier_3_new_skill_or_shared")
            candidate["rule_summary"] = "actor cancellation watermark"
            self.assertEqual(route()["tier"], "tier_2_existing_skill_drawer")
            self.assertEqual(route()["downgrade_reason"], "canonical_overlap_not_low")
            radar.write_text('{"schema_version":"incorrect"}', encoding="utf-8")
            self.assertEqual(route()["radar_status"], "degraded_unavailable")

    def test_falcon_chat_transport_and_matching_radar_only(self) -> None:
        import io
        from unittest.mock import patch
        import howto_map_sink
        response = io.StringIO(json.dumps({"choices": [{"message": {"content": json.dumps({"tier": "tier_2_existing_skill_drawer"})}}]}))
        client = howto_map_sink._load_jev_client()
        with patch.object(howto_map_sink, "_load_jev_client", return_value=client), patch.object(client, "_unittest_active", return_value=False), patch.object(client, "_resolve_auth_token", return_value=("fixture", "fixture")), patch.object(self.sink.urllib.request, "urlopen", return_value=response) as transport:
            payload = self.sink.triage_positive_sink("Preserve cancellation identity before resuming an actor")
            self.assertEqual(payload["jev_source"], "falcon")
            self.assertEqual(payload["tier"], "tier_2_existing_skill_drawer")
            request = transport.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:19823/v1/chat/completions")
            self.assertIn("Preserve cancellation", json.loads(request.data)["messages"][-1]["content"])
        with tempfile.TemporaryDirectory(dir=ROOT / "skills/howto/tests") as directory:
            radar = Path(directory) / "radar.json"
            radar.write_text(json.dumps({"schema_version": "capability-radar/v1", "topic_join_matrix": [{"topic": "unrelated", "status": "gap"}]}), encoding="utf-8")
            with patch.dict(os.environ, {"WORKFLOW_HUB_CAPABILITY_RADAR_PATH": str(radar)}):
                payload = self.sink.triage_positive_sink({"rule_summary": "quasar spectroscopy calibration", "capability_gap": True}, offline=True)
                self.assertEqual(payload["radar_status"], "ok")
                self.assertFalse(payload["radar_gap_confirmed"])
                self.assertEqual(payload["tier"], "tier_2_existing_skill_drawer")

    def test_falcon_nomination_and_offline_fallback(self) -> None:
        from unittest.mock import patch
        candidate = {"rule_summary": "Preserve cancellation identity before resuming an actor", "scope": "repo"}
        with patch.object(self.sink, "_falcon_nomination", return_value={"tier": "tier_3_new_skill_or_shared"}):
            result = self.sink.triage_positive_sink(candidate)
            self.assertEqual(result["jev_source"], "falcon")
            self.assertEqual(result["tier"], "tier_1_repo_agents_or_test")
        with patch.object(self.sink.urllib.request, "urlopen", side_effect=OSError("offline")):
            result = self.sink.triage_positive_sink("Preserve cancellation identity before resuming an actor")
            self.assertEqual(result["jev_source"], "deterministic_fallback")
            self.assertEqual(result["tier"], "tier_2_existing_skill_drawer")


if __name__ == "__main__":
    unittest.main()
