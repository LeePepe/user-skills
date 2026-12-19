#!/usr/bin/env python3
"""Regression tests for filesystem stack-detected Swift expert skill wiring,
pre-review Swift static audit hook, and the `unwired-canonical-skill` physical lock.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOWTO_FLOW = ROOT / "skills" / "howto" / "scripts" / "howto_flow.py"
HOWTO_REUSE_RULES = ROOT / "skills" / "howto" / "scripts" / "howto_reuse_rules.py"
M2_ROUTER = ROOT / "skills" / "personal-m2-assistant" / "scripts" / "m2-router.py"
FEEDBACK_GUARD = ROOT / "skills" / "team-lead" / "scripts" / "feedback_guard.py"
SKILL_CONTRACT = ROOT / "skills" / "skill-contract" / "scripts" / "skill_contract.py"

M2_SCRIPTS = ROOT / "skills" / "personal-m2-assistant" / "scripts"
if str(M2_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(M2_SCRIPTS))

from m2_router_core.plan_builder import build_plan  # noqa: E402
from m2_router_core.tier_and_reuse import resolve_howto_reuse_manifest  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test Bot"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "bot@example.com"], check=True)
    (root / "Sources").mkdir(parents=True, exist_ok=True)
    (root / "Sources" / "Base.swift").write_text("struct Base {}\n", encoding="utf-8")
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", "initial"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "branch", "-M", "main"], check=True)
    subprocess.run(["git", "-C", str(root), "checkout", "-b", "feat/swift-audit"], check=True, capture_output=True)


class SwiftSkillsWiringAndLockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fg = _load_module("swift_lock_feedback_guard", FEEDBACK_GUARD)
        cls.rules = _load_module("swift_lock_howto_reuse_rules", HOWTO_REUSE_RULES)

    # --- 1. Zero hardcoded product names + dynamic filesystem stack detection ---
    def test_no_hardcoded_product_names_in_reuse_rules(self) -> None:
        rules_text = HOWTO_REUSE_RULES.read_text(encoding="utf-8")
        for forbidden in ("voxpocket", "voxkit", "vitalstride", "sapphire", "cyclingapp"):
            self.assertIsNone(
                re.search(rf"\b{forbidden}\b", rules_text, re.IGNORECASE),
                f"Product name '{forbidden}' must not be hardcoded in howto_reuse_rules.py",
            )

    def test_brand_new_repo_with_package_swift_auto_wires_swift_skills_and_scanners(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Brand-new fictional repo name with zero swift/ios/vox/vital tokens in name or prompt
            demo_repo = Path(tmp) / "TmpDemoApp"
            demo_repo.mkdir()
            (demo_repo / "Package.swift").write_text("// swift-tools-version: 6.0\n", encoding="utf-8")

            # 1a. Direct filesystem stack detector
            stacks = self.rules.detect_repo_stacks(demo_repo)
            self.assertIn("swift", stacks)
            self.assertIn("apple", stacks)

            # 1b. howto_flow.py --reuse-manifest --repo-dir <TmpDemoApp>
            plain_query = "加一个快捷键设置页"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    plain_query,
                    "--repo-dir",
                    str(demo_repo),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            manifest = json.loads(proc.stdout)
            self.assertIn("swift", manifest["detected_stacks"])
            skills = {item["skill"] for item in manifest["must_reuse_skills"]}
            scripts = {item["script"] for item in manifest["must_reuse_scripts"]}
            self.assertTrue({"xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing"}.issubset(skills))
            self.assertIn("skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py", scripts)
            self.assertIn("skills/ios-architecture-testing/scripts/audit_arch_testing.py", scripts)
            self.assertIn("skills/team-lead/scripts/feedback_guard.py", scripts)
            # Without perf/bug/release cues, ios-debugging-performance stays clean until needed
            self.assertNotIn("ios-debugging-performance", skills)

            # 1c. Same fictional repo + perf/MenuBar/privacy cue also brings in ios-debugging-performance + DP scanner
            perf_proc = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    "排查 MenuBar 内存泄漏与提审隐私清单",
                    "--repo-dir",
                    str(demo_repo),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(perf_proc.returncode, 0, perf_proc.stderr)
            perf_payload = json.loads(perf_proc.stdout)
            perf_skills = {item["skill"] for item in perf_payload["must_reuse_skills"]}
            perf_scripts = {item["script"] for item in perf_payload["must_reuse_scripts"]}
            self.assertIn("ios-debugging-performance", perf_skills)
            self.assertIn("skills/ios-debugging-performance/scripts/audit_debug_perf_release.py", perf_scripts)

            # 1d. m2-router build_plan passes target cwd via --repo-dir and auto-hits Swift skills without polluting sub_prompt
            plan = build_plan(
                plain_query,
                [],
                targets_json=[
                    {
                        "topic_id": "tmp-demo-app",
                        "target_repo": "TmpDemoApp",
                        "cwd": str(demo_repo),
                        "sub_prompt": plain_query,
                    }
                ],
                transport="stdout",
                no_sync_linear=True,
            )
            self.assertEqual(plan["targets"][0]["sub_prompt"], plain_query)
            rm = plan["reuse_manifest"]
            self.assertTrue(rm["ok"])
            self.assertIn("swift", rm["detected_stacks"])
            self.assertIn("xcode-cli", rm["must_reuse_skills"])
            self.assertIn("ios-concurrency-swiftui", rm["must_reuse_skills"])
            self.assertIn("ios-architecture-testing", rm["must_reuse_skills"])
            self.assertIn("skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py", rm["must_reuse_scripts"])
            self.assertIn("skills/ios-architecture-testing/scripts/audit_arch_testing.py", rm["must_reuse_scripts"])

            # 1e. Custom subprocess runner receives --repo-dir <target_cwd>
            seen_cmds: list[list[str]] = []

            def _fake_runner(cmd: list[str], timeout: float = 4.0):
                seen_cmds.append(list(cmd))
                return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False, timeout=timeout)

            sub_rm = resolve_howto_reuse_manifest(
                plain_query,
                targets=[{"cwd": str(demo_repo)}],
                runner=_fake_runner,
            )
            self.assertTrue(sub_rm["ok"])
            self.assertIn("swift", sub_rm["detected_stacks"])
            self.assertTrue(any("--repo-dir" in cmd and str(demo_repo) in cmd for cmd in seen_cmds))

            # 1f. Non-Swift repo (Python/Node) does NOT falsely trigger Swift skills
            py_repo = Path(tmp) / "TmpPyService"
            py_repo.mkdir()
            (py_repo / "pyproject.toml").write_text("[project]\nname='tmp-py'\n", encoding="utf-8")
            (py_repo / "package.json").write_text('{"name":"tmp-web"}\n', encoding="utf-8")
            py_stacks = self.rules.detect_repo_stacks(py_repo)
            self.assertIn("python", py_stacks)
            self.assertIn("node", py_stacks)
            self.assertNotIn("swift", py_stacks)
            py_rm = resolve_howto_reuse_manifest("更新接口文档", repo_dir=py_repo)
            self.assertNotIn("ios-concurrency-swiftui", py_rm["must_reuse_skills"])
            self.assertNotIn("ios-architecture-testing", py_rm["must_reuse_skills"])

            # 1g. L1 pyramid includes all 3 Swift expert skills
            pyr_proc = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--pyramid", "--json"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pyr_proc.returncode, 0, pyr_proc.stderr)
            l1_skills = set(json.loads(pyr_proc.stdout)["cybernetic_pyramid"]["L1"]["skills"])
            for sk in ("ios-concurrency-swiftui", "ios-architecture-testing", "ios-debugging-performance"):
                self.assertIn(sk, l1_skills)

    # --- 2. feedback_guard.py pre-review-check Swift best-practice static audit hook ---
    def test_pre_review_check_catches_cs_at_dp_on_swift_and_skips_non_swift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wt = base / "wt"
            wt.mkdir()
            _init_git_repo(wt)

            # 2a. Non-Swift change skips Swift audit with zero overhead
            (wt / "README.md").write_text("# Updated\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "commit", "-am", "docs only"], check=True, capture_output=True)
            brief_doc = base / "brief-doc.md"
            brief_doc.write_text("# Brief\n- **Owned Paths**: `README.md`\n", encoding="utf-8")
            doc_report = self.fg.run_pre_review_check(worktree=wt, brief_path=brief_doc)
            self.assertTrue(doc_report["ok"], doc_report)
            self.assertFalse(doc_report["swift_best_practice_audit"]["triggered"])
            self.assertEqual(doc_report["swift_best_practice_audit"]["skipped_reason"], "no_swift_files")
            self.assertEqual(doc_report["swift_best_practice_audit"]["files_scanned"], 0)

            # 2b. Clean Swift change passes pre-review-check with triggered=True and 0 blocking findings
            clean_swift = (
                "import SwiftUI\n"
                "struct ShortcutSettingsView: View {\n"
                "    var body: some View {\n"
                '        NavigationStack { Text("Shortcuts") }\n'
                "    }\n"
                "}\n"
            )
            (wt / "Sources" / "ShortcutSettingsView.swift").write_text(clean_swift, encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "add clean swift"], check=True, capture_output=True)
            brief_swift = base / "brief-swift.md"
            brief_swift.write_text(
                "# Brief\n- **Owned Paths**: `README.md`, `Sources/**`\n",
                encoding="utf-8",
            )
            clean_report = self.fg.run_pre_review_check(worktree=wt, brief_path=brief_swift)
            self.assertTrue(clean_report["ok"], clean_report)
            audit_clean = clean_report["swift_best_practice_audit"]
            self.assertTrue(audit_clean["triggered"])
            self.assertEqual(audit_clean["files_scanned"], 1)
            self.assertEqual(audit_clean["blocking_count"], 0)
            self.assertEqual(len(audit_clean["scanners"]), 3)
            self.assertLess(audit_clean["duration_ms"], 500.0)

            # 2c. Violating Swift change triggers CS-*, AT-*, and DP-* blocking findings
            bad_swift = (
                "import SwiftUI\n"
                "final class UnsafeBox: @unchecked Sendable {}\n"
                "struct BadSettingsView: View {\n"
                "    func launch() {\n"
                "        Task.detached { let _ = try? save() }\n"
                "    }\n"
                "    var body: some View {\n"
                '        NavigationView { Text("Bad") }\n'
                "    }\n"
                "}\n"
            )
            (wt / "Sources" / "ShortcutSettingsView.swift").write_text(bad_swift, encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "commit", "-am", "add bad swift"], check=True, capture_output=True)

            bad_proc = subprocess.run(
                [
                    sys.executable,
                    str(FEEDBACK_GUARD),
                    "pre-review-check",
                    "--worktree",
                    str(wt),
                    "--brief",
                    str(brief_swift),
                    "--no-cache",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_proc.returncode, 1, bad_proc.stdout + bad_proc.stderr)
            bad_report = json.loads(bad_proc.stdout)
            self.assertFalse(bad_report["ok"])
            swift_audit = bad_report["swift_best_practice_audit"]
            self.assertTrue(swift_audit["triggered"])
            self.assertGreaterEqual(swift_audit["blocking_count"], 4)
            rule_ids = {f["rule_id"] for f in swift_audit["findings"]}
            self.assertIn("CS-001", rule_ids)
            self.assertIn("CS-003", rule_ids)
            self.assertIn("AT-001", rule_ids)
            self.assertIn("DP-001", rule_ids)
            violation_rules = {
                v.get("rule_id")
                for v in bad_report["violations"]
                if v.get("code") == "swift_best_practice_violation"
            }
            self.assertTrue({"CS-001", "CS-003", "AT-001", "DP-001"}.issubset(violation_rules))

            # --skip-swift-audit explicitly bypasses the Swift static scanner hook
            skip_proc = subprocess.run(
                [
                    sys.executable,
                    str(FEEDBACK_GUARD),
                    "pre-review-check",
                    "--worktree",
                    str(wt),
                    "--brief",
                    str(brief_swift),
                    "--skip-swift-audit",
                    "--no-cache",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(skip_proc.returncode, 0, skip_proc.stdout + skip_proc.stderr)
            skip_report = json.loads(skip_proc.stdout)
            self.assertFalse(skip_report["swift_best_practice_audit"]["triggered"])

    # --- 3. skill_contract.py audit --all --strict anti-orphan physical lock ---
    def test_unwired_canonical_skill_lock_passes_repo_and_blocks_orphan_skill(self) -> None:
        live = subprocess.run(
            [sys.executable, str(SKILL_CONTRACT), "audit", "--all", "--strict", "--no-cache"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(live.returncode, 0, live.stdout + live.stderr)
        live_payload = json.loads(live.stdout)
        self.assertTrue(live_payload["ok"])
        self.assertGreaterEqual(live_payload["skills"], 31)
        self.assertEqual(live_payload["findings"], [])

        with tempfile.TemporaryDirectory(prefix="unwired-skill-lock-") as tmp:
            repo = Path(tmp)
            howto_scripts = repo / "skills" / "howto" / "scripts"
            howto_scripts.mkdir(parents=True)
            (repo / "skills" / "howto" / ".claude-plugin").mkdir(parents=True)
            (repo / "skills" / "howto" / "references").mkdir(parents=True)
            (repo / "skills" / "howto" / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "howto", "description": "How-To routing skill.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (repo / "skills" / "howto" / "SKILL.md").write_text(
                '---\nname: howto\ndescription: "How-To routing skill."\n---\n'
                "# How-To\n"
                + "\n".join(f"- Line {i} routing protocol contract." for i in range(1, 17))
                + "\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (repo / "skills" / "howto" / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [],
                        "trigger_evals": [
                            {"query": "route howto workflow", "should_trigger": True},
                            {"query": "unrelated gardening question", "should_trigger": False},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (howto_scripts / "howto_reuse_rules.py").write_text(
                'REUSE_SKILL_RULES = ({"skill": "howto", "role": "howto", "pattern": r"howto"},)\n'
                "STANDALONE_SKILL_ROUTES = {}\n",
                encoding="utf-8",
            )
            (howto_scripts / "skill_tree.py").write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("planner",),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '}\n',
                encoding="utf-8",
            )
            tp_refs = repo / "skills" / "team-lead" / "references"
            tp_refs.mkdir(parents=True, exist_ok=True)
            (tp_refs / "runtime-profiles.yaml").write_text(
                "tiers:\n  mid: [planner]\n  worker: [writer, explorer]\n",
                encoding="utf-8",
            )

            orphan = repo / "skills" / "brand-new-orphan"
            (orphan / ".claude-plugin").mkdir(parents=True)
            (orphan / "references").mkdir(parents=True)
            (orphan / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "brand-new-orphan", "description": "Orphan skill test fixture.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (orphan / "SKILL.md").write_text(
                '---\nname: brand-new-orphan\ndescription: "Orphan skill test fixture."\n---\n'
                "# Orphan\n"
                + "\n".join(f"- Line {i} orphan skill contract." for i in range(1, 17))
                + "\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (orphan / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [],
                        "trigger_evals": [
                            {"query": "use orphan skill fixture", "should_trigger": True},
                            {"query": "unrelated cooking recipe", "should_trigger": False},
                        ],
                    }
                ),
                encoding="utf-8",
            )

            blocked = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(blocked.returncode, 1, blocked.stdout + blocked.stderr)
            blocked_payload = json.loads(blocked.stdout)
            self.assertFalse(blocked_payload["ok"])
            unwired = [f for f in blocked_payload["findings"] if f["code"] == "unwired-canonical-skill"]
            self.assertEqual(len(unwired), 1)
            self.assertEqual(unwired[0]["skill"], "brand-new-orphan")
            self.assertIn("howto_reuse_rules.py", unwired[0]["hint"])

            (howto_scripts / "howto_reuse_rules.py").write_text(
                'REUSE_SKILL_RULES = ({"skill": "howto", "role": "howto", "pattern": r"howto"},)\n'
                'STANDALONE_SKILL_ROUTES = {"brand-new-orphan": "Explicit standalone route"}\n',
                encoding="utf-8",
            )
            (howto_scripts / "skill_tree.py").write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("planner",),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '    "brand-new-orphan": {\n'
                '        "attach_to": "standalone",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("explorer",),\n'
                '        "reference_roles": ("planner",),\n'
                '        "trigger_mode": "standalone",\n'
                '    },\n'
                '}\n',
                encoding="utf-8",
            )
            cleared = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cleared.returncode, 0, cleared.stdout + cleared.stderr)
            self.assertTrue(json.loads(cleared.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
