#!/usr/bin/env python3
"""Regression tests for Elastic Skill Mount Tree, Role-Affinity Layering
(primary / reference / gate_first), m2-router role-aware reuse injection,
skill-contract role/attach_to physical locks, and cross-surface adoption telemetry.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOWTO_SCRIPTS = ROOT / "skills" / "howto" / "scripts"
HOWTO_FLOW = HOWTO_SCRIPTS / "howto_flow.py"
SKILL_TREE = HOWTO_SCRIPTS / "skill_tree.py"
ADOPTION_LOG = HOWTO_SCRIPTS / "skill_adoption_log.py"
SKILL_CONTRACT = ROOT / "skills" / "skill-contract" / "scripts" / "skill_contract.py"
M2_SCRIPTS = ROOT / "skills" / "personal-m2-assistant" / "scripts"

for p in (HOWTO_SCRIPTS, M2_SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import skill_tree  # noqa: E402
import skill_adoption_log  # noqa: E402
from m2_router_core.plan_builder import build_plan  # noqa: E402
from m2_router_core.tier_and_reuse import resolve_howto_reuse_manifest  # noqa: E402


class SkillTreeAndAdoptionTests(unittest.TestCase):
    # --- 1. 100% coverage of all 31 canonical skills + --tree CLI (text & JSON) ---
    def test_all_canonical_skills_covered_and_tree_cli_outputs_valid_views(self) -> None:
        canonical_dirs = sorted(
            p.name
            for p in (ROOT / "skills").iterdir()
            if p.is_dir() and (p / "SKILL.md").is_file()
        )
        self.assertGreaterEqual(len(canonical_dirs), 31)
        tree_skills = sorted(skill_tree.SKILL_TREE_METADATA.keys())
        self.assertEqual(tree_skills, canonical_dirs)

        # Zero hardcoded private product names in skill_tree.py
        tree_src = SKILL_TREE.read_text(encoding="utf-8").lower()
        for forbidden in ("voxpocket", "voxkit", "vitalstride", "sapphire", "cyclingapp"):
            self.assertNotIn(forbidden, tree_src)

        # --tree text mode
        proc_txt = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--tree"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_txt.returncode, 0, proc_txt.stderr)
        self.assertIn(f"Elastic Skill Mount Tree ({len(canonical_dirs)} canonical skills)", proc_txt.stdout)
        for branch in skill_tree.VALID_ATTACH_TO:
            self.assertIn(f"{branch} (", proc_txt.stdout)
        for sk in ("ios-concurrency-swiftui", "ios-architecture-testing", "my-designer", "skill-contract"):
            self.assertIn(sk, proc_txt.stdout)

        # --tree --json mode
        proc_json = subprocess.run(
            [sys.executable, str(HOWTO_FLOW), "--tree", "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
        payload = json.loads(proc_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "tree")
        self.assertEqual(payload["total_skills"], len(canonical_dirs))
        self.assertEqual(payload["branch_count"], len(skill_tree.VALID_ATTACH_TO))
        listed_in_branches = sorted(
            sk["skill"]
            for branch in payload["branches"]
            for sk in branch["skills"]
        )
        self.assertEqual(listed_in_branches, canonical_dirs)

    # --- 2. Role-affinity layering differences on the same Swift repository ---
    def test_role_layering_on_swift_repo_for_writer_designer_m2_planner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            swift_repo = Path(tmp) / "TmpSampleApp"
            swift_repo.mkdir()
            (swift_repo / "Package.swift").write_text("// swift-tools-version: 6.0\n", encoding="utf-8")

            # 2a. Backward compatibility: without --role, legacy fields remain intact and no role key injected
            base_proc = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    "加一个快捷键设置页",
                    "--repo-dir",
                    str(swift_repo),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(base_proc.returncode, 0, base_proc.stderr)
            base_payload = json.loads(base_proc.stdout)
            self.assertNotIn("role", base_payload)
            self.assertIn("must_reuse_skills", base_payload)
            self.assertIn("swift", base_payload["detected_stacks"])

            # 2b. --role writer -> primary_skills includes Swift implementation & CLI skills
            writer_proc = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    "加一个快捷键设置页",
                    "--role",
                    "writer",
                    "--repo-dir",
                    str(swift_repo),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(writer_proc.returncode, 0, writer_proc.stderr)
            writer_data = json.loads(writer_proc.stdout)
            self.assertEqual(writer_data["role"], "writer")
            writer_primary = {it["skill"] for it in writer_data["primary_skills"]}
            self.assertTrue(
                {"ios-concurrency-swiftui", "ios-architecture-testing", "xcode-cli"}.issubset(writer_primary)
            )
            writer_gates = {it["script"] for it in writer_data["gate_first_scripts"]}
            self.assertIn("skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py", writer_gates)
            self.assertIn("skills/ios-architecture-testing/scripts/audit_arch_testing.py", writer_gates)

            # 2c. --role designer -> primary_skills has my-designer; Swift expert skills appear in reference_index (1-line index)
            designer_proc = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    "设计一个快捷键设置页界面与动效",
                    "--role",
                    "designer",
                    "--repo-dir",
                    str(swift_repo),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(designer_proc.returncode, 0, designer_proc.stderr)
            designer_data = json.loads(designer_proc.stdout)
            self.assertEqual(designer_data["role"], "designer")
            designer_primary = {it["skill"] for it in designer_data["primary_skills"]}
            designer_ref = {it["skill"]: it for it in designer_data["reference_index"]}
            self.assertIn("my-designer", designer_primary)
            self.assertNotIn("ios-concurrency-swiftui", designer_primary)
            self.assertNotIn("ios-architecture-testing", designer_primary)
            self.assertNotIn("xcode-cli", designer_primary)
            self.assertIn("ios-concurrency-swiftui", designer_ref)
            self.assertIn("ios-architecture-testing", designer_ref)
            self.assertTrue(bool(designer_ref["ios-concurrency-swiftui"]["hint"]))
            self.assertTrue(bool(designer_ref["ios-concurrency-swiftui"]["l1_entry"]))
            self.assertIn("跨界能力轻索引", designer_data["reuse_manifest_markdown"])

            # --tree --role designer --repo-dir <swift_repo> highlights all 4 buckets
            tree_des = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--tree",
                    "--role",
                    "designer",
                    "--repo-dir",
                    str(swift_repo),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(tree_des.returncode, 0, tree_des.stderr)
            self.assertIn("primary", tree_des.stdout)
            self.assertIn("reference_index", tree_des.stdout)
            self.assertIn("gate_first", tree_des.stdout)
            self.assertIn("filtered_out", tree_des.stdout)
            self.assertIn("my-designer", tree_des.stdout)
            self.assertIn("ios-concurrency-swiftui", tree_des.stdout)

            # 2d. --role m2 & --role planner stay clean of low-level coding skills in primary_skills
            for mgmt_role in ("m2", "planner"):
                mgmt_proc = subprocess.run(
                    [
                        sys.executable,
                        str(HOWTO_FLOW),
                        "--reuse-manifest",
                        "加一个快捷键设置页",
                        "--role",
                        mgmt_role,
                        "--repo-dir",
                        str(swift_repo),
                        "--json",
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(mgmt_proc.returncode, 0, mgmt_proc.stderr)
                mgmt_data = json.loads(mgmt_proc.stdout)
                self.assertEqual(mgmt_data["role"], mgmt_role)
                mgmt_primary = {it["skill"] for it in mgmt_data["primary_skills"]}
                self.assertNotIn("xcode-cli", mgmt_primary)
                self.assertNotIn("ios-concurrency-swiftui", mgmt_primary)
                self.assertNotIn("ios-architecture-testing", mgmt_primary)
                self.assertNotIn("ios-debugging-performance", mgmt_primary)
                self.assertIn("downstream_handoff", mgmt_data)
                self.assertIn("透传给下游执行角色的清单", mgmt_data["reuse_manifest_markdown"])

            # 2e. m2-router build_plan passes role + repo-dir through to reuse_manifest & reuse_context_hint
            plan_design = build_plan(
                "先设计快捷键设置页的视觉布局和动效方案",
                [],
                targets_json=[
                    {
                        "topic_id": "tmp-sample-app",
                        "target_repo": "TmpSampleApp",
                        "cwd": str(swift_repo),
                        "sub_prompt": "设计快捷键设置页视觉布局与预览方案",
                    }
                ],
                transport="stdout",
                no_sync_linear=True,
            )
            rm_design = plan_design["reuse_manifest"]
            self.assertEqual(rm_design["role"], "designer")
            self.assertIn("my-designer", rm_design["primary_skills"])
            self.assertNotIn("xcode-cli", rm_design["primary_skills"])
            ref_slugs = {item["skill"] for item in rm_design["reference_index"]}
            self.assertIn("ios-concurrency-swiftui", ref_slugs)
            self.assertIn("Role: designer", plan_design["targets"][0]["reuse_context_hint"])

            # Custom subprocess runner receives both --repo-dir and --role
            seen_cmds: list[list[str]] = []

            def _fake_runner(cmd: list[str], timeout: float = 4.0):
                seen_cmds.append(list(cmd))
                return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False, timeout=timeout)

            sub_res = resolve_howto_reuse_manifest(
                "加一个快捷键设置页",
                targets=[{"cwd": str(swift_repo)}],
                role="designer",
                runner=_fake_runner,
            )
            self.assertTrue(sub_res["ok"])
            self.assertEqual(sub_res["role"], "designer")
            self.assertTrue(any("--role" in cmd and "designer" in cmd and "--repo-dir" in cmd for cmd in seen_cmds))

    # --- 3. skill_contract.py audit --all --strict blocks invalid role names & invalid attach_to ---
    def test_skill_contract_blocks_invalid_tree_role_and_attach_to(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-tree-lock-") as tmp:
            repo = Path(tmp)
            howto_dir = repo / "skills" / "howto"
            (howto_dir / "scripts").mkdir(parents=True)
            (howto_dir / ".claude-plugin").mkdir(parents=True)
            (howto_dir / "references").mkdir(parents=True)
            (howto_dir / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "howto", "description": "How-To fixture.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (howto_dir / "SKILL.md").write_text(
                '---\nname: howto\ndescription: "How-To fixture."\n---\n# How-To\n'
                + "\n".join(f"- Line {i} routing contract." for i in range(1, 17))
                + "\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (howto_dir / "references" / "eval-cases.json").write_text(
                json.dumps({
                    "schema": "skill-eval-cases/v1",
                    "version": 1,
                    "active_cases": [],
                    "trigger_evals": [
                        {"query": "route howto workflow", "should_trigger": True},
                        {"query": "unrelated cooking query", "should_trigger": False},
                    ],
                }),
                encoding="utf-8",
            )

            # Invalid role name & invalid attach_to must be caught by strict audit
            (howto_dir / "scripts" / "skill_tree.py").write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "unknown_branch",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("fake_ninja_role",),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "invalid_mode",\n'
                '    },\n'
                '}\n',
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
            payload = json.loads(blocked.stdout)
            codes = {f["code"] for f in payload["findings"]}
            self.assertIn("invalid-skill-tree-role", codes)
            self.assertIn("invalid-skill-tree-metadata", codes)

            # Fixing metadata to valid attach_to, trigger_mode, and authoritative roles clears audit
            (howto_dir / "scripts" / "skill_tree.py").write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("m2", "planner"),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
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

    # --- 4. Cross-surface adoption log & RSI summary (Zero-PII + 0600 permissions) ---
    def test_adoption_log_records_summarizes_and_excludes_raw_query_pii(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "skill-adoption.jsonl"
            synthetic_home = "/" + "Users" + "/alice_secret/PrivateProject"
            secret_query = f"重构 {synthetic_home}/SecretToken=sk-123456 快捷键设置页"
            fp = skill_adoption_log.compute_query_fingerprint(secret_query)
            self.assertEqual(len(fp), 12)

            # Record recommendation via API and via howto_flow CLI with SKILL_ADOPTION_LOG_PATH
            rec = skill_adoption_log.record_recommendation(
                surface="m2-router",
                role="designer",
                stacks=["swift", "apple"],
                primary_skills=["my-designer"],
                reference_skills=["ios-concurrency-swiftui", "ios-architecture-testing"],
                gate_scripts=["skills/my-designer/scripts/verify_design_cases.py"],
                query_fingerprint=secret_query,  # intentionally passing raw text to verify auto-hashing
                log_path=log_file,
            )
            self.assertTrue(rec["ok"])

            # Mode 0600 enforced
            mode = stat.S_IMODE(log_file.stat().st_mode)
            self.assertEqual(mode, 0o600)

            # Record actual usages: primary, cross-boundary reference pull, and gate_first catch
            u1 = skill_adoption_log.record_usage(
                surface="m2-router",
                role="designer",
                skill="my-designer",
                source="primary",
                gate_violations=0,
                log_path=log_file,
            )
            u2 = skill_adoption_log.record_usage(
                surface="orca",
                role="designer",
                skill="ios-concurrency-swiftui",
                source="reference_pull",
                gate_violations=0,
                log_path=log_file,
            )
            u3 = skill_adoption_log.record_usage(
                surface="herdr",
                role="writer",
                skill="ios-concurrency-swiftui",
                source="gate_first",
                gate_violations=3,
                log_path=log_file,
            )
            self.assertTrue(u1["ok"] and u2["ok"] and u3["ok"])

            # CLI howto_flow --reuse-manifest with SKILL_ADOPTION_LOG_PATH logs fail-open without leaking raw query
            env = {**os.environ, "SKILL_ADOPTION_LOG_PATH": str(log_file)}
            cli_flow = subprocess.run(
                [
                    sys.executable,
                    str(HOWTO_FLOW),
                    "--reuse-manifest",
                    secret_query,
                    "--role",
                    "writer",
                    "--json",
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cli_flow.returncode, 0, cli_flow.stderr)

            # Verify Zero-PII: raw query text, secret token, and username never appear in JSONL
            raw_jsonl = log_file.read_text(encoding="utf-8")
            self.assertNotIn("alice_secret", raw_jsonl)
            self.assertNotIn("sk-123456", raw_jsonl)
            self.assertNotIn("PrivateProject", raw_jsonl)
            self.assertIn(fp, raw_jsonl)

            # Verify CLI summarize --days 30 --json
            sum_proc = subprocess.run(
                [
                    sys.executable,
                    str(ADOPTION_LOG),
                    "summarize",
                    "--days",
                    "30",
                    "--log-path",
                    str(log_file),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sum_proc.returncode, 0, sum_proc.stderr)
            summary = json.loads(sum_proc.stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["recommendation_events"], 2)
            self.assertEqual(summary["usage_events"], 3)
            by_skill = {item["skill"]: item for item in summary["skills"]}
            self.assertEqual(by_skill["my-designer"]["used_total"], 1)
            self.assertEqual(by_skill["my-designer"]["recommended_primary"], 1)
            self.assertEqual(by_skill["ios-concurrency-swiftui"]["cross_boundary_pulls"], 1)
            self.assertEqual(by_skill["ios-concurrency-swiftui"]["gate_triggers"], 1)
            self.assertEqual(by_skill["ios-concurrency-swiftui"]["gate_violations"], 3)
            self.assertIn("ios-architecture-testing", summary["zero_invocation_candidates"])


if __name__ == "__main__":
    unittest.main()
