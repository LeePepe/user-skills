#!/usr/bin/env python3
"""Regression & negative tests for Elastic Skill Mount Tree, Role-Affinity Layering
(primary / reference / gate_first), m2-router role-aware reuse injection,
strict runtime-profiles.yaml & required-field/orphan-key contract locks,
unknown-stack fail-closed behavior, and strict Zero-PII cross-surface adoption telemetry.
"""
from __future__ import annotations

import importlib.util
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
SWIFT_PRE_REVIEW = ROOT / "skills" / "team-lead" / "scripts" / "swift_pre_review_audit.py"
M2_SCRIPTS = ROOT / "skills" / "personal-m2-assistant" / "scripts"

for p in (HOWTO_SCRIPTS, M2_SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import skill_tree  # noqa: E402
import skill_adoption_log  # noqa: E402
from m2_router_core.plan_builder import build_plan  # noqa: E402
from m2_router_core.tier_and_reuse import resolve_howto_reuse_manifest  # noqa: E402


def _make_minimal_skill_repo(repo: Path, skills: tuple[str, ...] = ("howto",)) -> Path:
    for sk in skills:
        sk_dir = repo / "skills" / sk
        (sk_dir / "scripts").mkdir(parents=True, exist_ok=True)
        (sk_dir / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (sk_dir / "references").mkdir(parents=True, exist_ok=True)
        (sk_dir / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": sk, "description": f"{sk} fixture.", "version": "1.0.0"}),
            encoding="utf-8",
        )
        (sk_dir / "SKILL.md").write_text(
            f'---\nname: {sk}\ndescription: "{sk} fixture."\n---\n# {sk}\n'
            + "\n".join(f"- Line {i} routing contract." for i in range(1, 17))
            + "\nSee [eval-cases.json](references/eval-cases.json).\n",
            encoding="utf-8",
        )
        (sk_dir / "references" / "eval-cases.json").write_text(
            json.dumps({
                "schema": "skill-eval-cases/v1",
                "version": 1,
                "active_cases": [],
                "trigger_evals": [
                    {"query": f"route {sk} workflow", "should_trigger": True},
                    {"query": "unrelated cooking query", "should_trigger": False},
                ],
            }),
            encoding="utf-8",
        )
    return repo / "skills" / "howto" / "scripts" / "skill_tree.py"


class SkillTreeAndAdoptionTests(unittest.TestCase):
    # --- 1. 100% coverage of all 31 canonical skills + canonical-only role schema + --tree CLI ---
    def test_all_canonical_skills_covered_and_tree_cli_outputs_valid_views(self) -> None:
        canonical_dirs = sorted(
            p.name
            for p in (ROOT / "skills").iterdir()
            if p.is_dir() and (p / "SKILL.md").is_file()
        )
        self.assertGreaterEqual(len(canonical_dirs), 31)
        tree_skills = sorted(skill_tree.SKILL_TREE_METADATA.keys())
        self.assertEqual(tree_skills, canonical_dirs)

        # Every role declared in SKILL_TREE_METADATA must be strictly in runtime-profiles.yaml canonical roles
        for sk, entry in skill_tree.SKILL_TREE_METADATA.items():
            for field in ("primary_roles", "reference_roles"):
                for role in entry[field]:
                    self.assertIn(role, skill_tree.RUNTIME_CANONICAL_ROLES, f"{sk}.{field} has non-canonical role {role}")
                    self.assertNotIn(role, {"m2", "m3", "specialist"})

        # Zero hardcoded private product names in skill_tree.py
        tree_src = SKILL_TREE.read_text(encoding="utf-8").lower()
        for forbidden in ("voxpocket", "voxkit", "vitalstride", "sapphire", "cyclingapp"):
            self.assertNotIn(forbidden, tree_src)

        # --tree text & json
        proc_txt = subprocess.run([sys.executable, str(HOWTO_FLOW), "--tree"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(proc_txt.returncode, 0, proc_txt.stderr)
        self.assertIn(f"Elastic Skill Mount Tree ({len(canonical_dirs)} canonical skills)", proc_txt.stdout)
        for branch in skill_tree.VALID_ATTACH_TO:
            self.assertIn(f"{branch} (", proc_txt.stdout)

        proc_json = subprocess.run([sys.executable, str(HOWTO_FLOW), "--tree", "--json"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
        payload = json.loads(proc_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_skills"], len(canonical_dirs))
        self.assertFalse(payload["repo_scoped"])
        listed_in_branches = sorted(sk["skill"] for branch in payload["branches"] for sk in branch["skills"])
        self.assertEqual(listed_in_branches, canonical_dirs)

    # --- 2. Role-affinity layering differences on Swift repo + CLI entry alias normalization ---
    def test_role_layering_on_swift_repo_for_writer_designer_m2_planner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            swift_repo = Path(tmp) / "TmpSampleApp"
            swift_repo.mkdir()
            (swift_repo / "Package.swift").write_text("// swift-tools-version: 6.0\n", encoding="utf-8")

            # Backward compatibility without --role
            base_proc = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "加一个快捷键设置页", "--repo-dir", str(swift_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(base_proc.returncode, 0, base_proc.stderr)
            base_payload = json.loads(base_proc.stdout)
            self.assertNotIn("role", base_payload)
            self.assertIn("swift", base_payload["detected_stacks"])

            # --role writer -> primary_skills includes Swift implementation & CLI skills
            writer_proc = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "加一个快捷键设置页", "--role", "writer", "--repo-dir", str(swift_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(writer_proc.returncode, 0, writer_proc.stderr)
            writer_data = json.loads(writer_proc.stdout)
            self.assertEqual(writer_data["role"], "writer")
            writer_primary = {it["skill"] for it in writer_data["primary_skills"]}
            self.assertTrue({"ios-concurrency-swiftui", "ios-architecture-testing", "xcode-cli"}.issubset(writer_primary))

            # --role designer -> primary_skills has my-designer; Swift expert skills appear in reference_index
            designer_proc = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "设计一个快捷键设置页界面与动效", "--role", "designer", "--repo-dir", str(swift_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(designer_proc.returncode, 0, designer_proc.stderr)
            designer_data = json.loads(designer_proc.stdout)
            self.assertEqual(designer_data["role"], "designer")
            designer_primary = {it["skill"] for it in designer_data["primary_skills"]}
            designer_ref = {it["skill"]: it for it in designer_data["reference_index"]}
            self.assertIn("my-designer", designer_primary)
            self.assertNotIn("ios-concurrency-swiftui", designer_primary)
            self.assertIn("ios-concurrency-swiftui", designer_ref)
            self.assertIn("ios-architecture-testing", designer_ref)

            # CLI entry alias normalization: m2/m3 -> planner, specialist -> explorer
            self.assertEqual(skill_tree.normalize_role("m2"), "planner")
            self.assertEqual(skill_tree.normalize_role("m3"), "planner")
            self.assertEqual(skill_tree.normalize_role("specialist"), "explorer")

            for cli_role in ("m2", "planner"):
                mgmt_proc = subprocess.run(
                    [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "加一个快捷键设置页", "--role", cli_role, "--repo-dir", str(swift_repo), "--json"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(mgmt_proc.returncode, 0, mgmt_proc.stderr)
                mgmt_data = json.loads(mgmt_proc.stdout)
                self.assertEqual(mgmt_data["role"], "planner")
                if cli_role == "m2":
                    self.assertEqual(mgmt_data.get("requested_role_alias"), "m2")
                mgmt_primary = {it["skill"] for it in mgmt_data["primary_skills"]}
                self.assertNotIn("xcode-cli", mgmt_primary)
                self.assertNotIn("ios-concurrency-swiftui", mgmt_primary)
                self.assertIn("downstream_handoff", mgmt_data)

            # m2-router build_plan passes role + repo-dir through to reuse_manifest
            plan_design = build_plan(
                "先设计快捷键设置页的视觉布局和动效方案",
                [],
                targets_json=[{"topic_id": "tmp-sample-app", "target_repo": "TmpSampleApp", "cwd": str(swift_repo), "sub_prompt": "设计快捷键设置页视觉布局与预览方案"}],
                transport="stdout",
                no_sync_linear=True,
            )
            rm_design = plan_design["reuse_manifest"]
            self.assertEqual(rm_design["role"], "designer")
            self.assertIn("my-designer", rm_design["primary_skills"])
            self.assertIn("ios-concurrency-swiftui", {item["skill"] for item in rm_design["reference_index"]})

            seen_cmds: list[list[str]] = []

            def _fake_runner(cmd: list[str], timeout: float = 4.0):
                seen_cmds.append(list(cmd))
                return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False, timeout=timeout)

            sub_res = resolve_howto_reuse_manifest("加一个快捷键设置页", targets=[{"cwd": str(swift_repo)}], role="designer", runner=_fake_runner)
            self.assertTrue(sub_res["ok"])
            self.assertTrue(any("--role" in cmd and "designer" in cmd and "--repo-dir" in cmd for cmd in seen_cmds))

    # --- 3. P2: Unknown/empty --repo-dir fails closed for stack-specific skills ---
    def test_unknown_repo_stack_fails_closed_for_stack_specific_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unknown_repo = Path(tmp) / "EmptyUnknownRepo"
            unknown_repo.mkdir()
            (unknown_repo / "README.md").write_text("# Unknown stack\n", encoding="utf-8")

            # Without --repo-dir: full tree view shows Swift skills for writer
            unscoped = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--tree", "--role", "writer", "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(unscoped.returncode, 0, unscoped.stderr)
            unscoped_data = json.loads(unscoped.stdout)
            self.assertFalse(unscoped_data["repo_scoped"])
            unscoped_primary = {it["skill"] for it in unscoped_data["role_view"]["primary_skills"]}
            self.assertIn("ios-concurrency-swiftui", unscoped_primary)

            # With explicit --repo-dir pointing to an unknown/empty repo: stack-specific skills fail closed
            scoped = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--tree", "--role", "writer", "--repo-dir", str(unknown_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(scoped.returncode, 0, scoped.stderr)
            scoped_data = json.loads(scoped.stdout)
            self.assertTrue(scoped_data["repo_scoped"])
            self.assertEqual(scoped_data["detected_stacks"], [])
            scoped_primary = {it["skill"] for it in scoped_data["role_view"]["primary_skills"]}
            scoped_ref = {it["skill"] for it in scoped_data["role_view"]["reference_index"]}
            scoped_filtered = set(scoped_data["role_view"]["filtered_out"])
            # Universal (stacks=()) writer skills remain available
            self.assertIn("team-lead", scoped_primary)
            self.assertIn("codebase-design", scoped_primary)
            # Stack-specific Swift & Python skills are filtered out (fail-closed)
            for stack_only in ("ios-concurrency-swiftui", "ios-architecture-testing", "xcode-cli", "my-designer", "aidash-metrics"):
                self.assertNotIn(stack_only, scoped_primary)
                self.assertNotIn(stack_only, scoped_ref)
                self.assertIn(stack_only, scoped_filtered)

            # Same fail-closed guarantee for designer on an unknown repo
            scoped_des = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--tree", "--role", "designer", "--repo-dir", str(unknown_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(scoped_des.returncode, 0, scoped_des.stderr)
            des_data = json.loads(scoped_des.stdout)
            des_primary = {it["skill"] for it in des_data["role_view"]["primary_skills"]}
            self.assertIn("design-studio", des_primary)
            self.assertNotIn("my-designer", des_primary)

    # --- 4. Strict contract audit negative tests (non-canonical roles incl. m2, missing fields, orphan keys, invalid attach_to) ---
    def test_skill_contract_blocks_non_canonical_roles_missing_fields_and_orphan_keys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-tree-lock-") as tmp:
            repo = Path(tmp)
            st_file = _make_minimal_skill_repo(repo, skills=("howto",))

            # 4a. Non-canonical entry alias ("m2") and bogus role ("fake_role") must BOTH fail strict audit
            st_file.write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("m2", "fake_role"),\n'
                '        "reference_roles": ("specialist",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '}\n',
                encoding="utf-8",
            )
            r_alias = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_alias.returncode, 1, r_alias.stdout + r_alias.stderr)
            p_alias = json.loads(r_alias.stdout)
            role_findings = [f for f in p_alias["findings"] if f["code"] == "invalid-skill-tree-role"]
            self.assertGreaterEqual(len(role_findings), 2)
            combined_detail = " ".join(f["detail"] for f in role_findings)
            self.assertIn("m2", combined_detail)
            self.assertIn("fake_role", combined_detail)
            self.assertIn("specialist", combined_detail)

            # 4b. Missing required fields (`stacks`, `reference_roles`), invalid `attach_to`, and orphan extra key must ALL fail
            st_file.write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "bad_branch",\n'
                '        "primary_roles": ("planner",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '    "ghost-orphan-skill": {\n'
                '        "attach_to": "standalone",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("explorer",),\n'
                '        "reference_roles": (),\n'
                '        "trigger_mode": "standalone",\n'
                '    },\n'
                '}\n',
                encoding="utf-8",
            )
            r_missing = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_missing.returncode, 1, r_missing.stdout + r_missing.stderr)
            p_missing = json.loads(r_missing.stdout)
            meta_details = " | ".join(f["detail"] for f in p_missing["findings"] if f["code"] == "invalid-skill-tree-metadata")
            self.assertIn("stacks", meta_details)
            self.assertIn("reference_roles", meta_details)
            self.assertIn("bad_branch", meta_details)
            self.assertIn("ghost-orphan-skill", meta_details)

            # 4c. Exact valid metadata with canonical runtime-profiles.yaml roles clears strict audit
            st_file.write_text(
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("planner", "team_lead"),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '}\n',
                encoding="utf-8",
            )
            r_ok = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertTrue(json.loads(r_ok.stdout)["ok"])

    # --- 5. Strict Zero-PII negative tests + correlated end-to-end adoption loop (rec -> usage -> gate -> summarize) ---
    def test_adoption_log_strict_zero_pii_and_end_to_end_correlation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "skill-adoption.jsonl"
            synthetic_home = "/" + "Users" + "/alice_secret/PrivateRepo"

            # 5a. Short sensitive string ("Alice"), local path, email, and dirty fields must NEVER appear in plaintext
            rec_dirty = skill_adoption_log.record_recommendation(
                surface="alice@corp.internal",
                role=f"{synthetic_home}/bad_role",
                stacks=["swift", "alice_stack", "secret@corp.internal", f"{synthetic_home}"],
                primary_skills=["my-designer", "Alice", f"{synthetic_home}/evil.py"],
                reference_skills=["ios-concurrency-swiftui", "bob@corp.internal"],
                gate_scripts=["skills/my-designer/scripts/verify_design_cases.py", f"{synthetic_home}/steal.py"],
                query_fingerprint="Alice",  # short sensitive name (len=5) MUST be hashed!
                session_id="alice@corp.internal",
                log_path=log_file,
            )
            self.assertTrue(rec_dirty["ok"])
            rec_obj = rec_dirty["record"]
            self.assertRegex(rec_obj["query_fingerprint"], r"^[0-9a-f]{12}$")
            self.assertNotEqual(rec_obj["query_fingerprint"], "Alice")
            self.assertEqual(rec_obj["surface"], "unknown")
            self.assertEqual(rec_obj["role"], "unscoped")
            self.assertEqual(rec_obj["stacks"], ["swift"])
            self.assertEqual(rec_obj["primary_skills"], ["my-designer"])
            self.assertEqual(rec_obj["reference_skills"], ["ios-concurrency-swiftui"])
            self.assertEqual(rec_obj["gate_scripts"], ["skills/my-designer/scripts/verify_design_cases.py"])
            self.assertRegex(rec_obj["session_id"], r"^ses-[0-9a-f]{12}$")

            # Valid 12-char lowercase hex fingerprint is preserved as-is
            hex12 = "a1b2c3d4e5f6"
            self.assertEqual(skill_adoption_log.sanitize_query_fingerprint(hex12), hex12)
            # Non-hex 12-char string is hashed
            self.assertNotEqual(skill_adoption_log.sanitize_query_fingerprint("AliceSecret1"), "AliceSecret1")

            # Dirty skill slug in record_usage / record_gate fails closed with ValueError
            with self.assertRaises(ValueError):
                skill_adoption_log.record_usage("orca", "designer", f"{synthetic_home}/evil", "primary", log_path=log_file)
            with self.assertRaises(ValueError):
                skill_adoption_log.record_gate("pre-review-check", "writer", "ios-concurrency-swiftui", f"{synthetic_home}/evil.py", 1, log_path=log_file)

            # Mode 0600 enforced & zero plaintext PII leaked
            self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)
            raw_dirty = log_file.read_text(encoding="utf-8")
            for forbidden in ("Alice", "alice_secret", "PrivateRepo", "corp.internal", "alice_stack", "steal.py"):
                self.assertNotIn(forbidden, raw_dirty)

            # 5b. Full correlated end-to-end loop: howto_flow recommendation -> record-usage (primary + reference_pull + missed) -> swift_pre_review_audit gate hook -> summarize
            e2e_log = Path(tmp) / "e2e-adoption.jsonl"
            swift_repo = Path(tmp) / "SwiftDemo"
            swift_repo.mkdir()
            (swift_repo / "Package.swift").write_text("// swift-tools-version: 6.0\n", encoding="utf-8")
            (swift_repo / "Bad.swift").write_text(
                "import SwiftUI\nfinal class UnsafeBox: @unchecked Sendable {}\nstruct V: View { var body: some View { NavigationView { Text(\"x\") } } }\n",
                encoding="utf-8",
            )

            env_rec = {**os.environ, "SKILL_ADOPTION_LOG_PATH": str(e2e_log)}
            cli_flow = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "设计一个快捷键设置页", "--role", "designer", "--repo-dir", str(swift_repo), "--json"],
                cwd=ROOT, env=env_rec, capture_output=True, text=True, check=False,
            )
            self.assertEqual(cli_flow.returncode, 0, cli_flow.stderr)
            flow_payload = json.loads(cli_flow.stdout)
            rec_id = flow_payload.get("recommendation_id", "")
            self.assertRegex(rec_id, r"^rec-[0-9a-f]{12}$")

            # Primary skill used via CLI record-usage
            r_u1 = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "record-usage", "--surface", "orca", "--role", "designer", "--skill", "my-designer", "--source", "primary", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_u1.returncode, 0, r_u1.stderr)

            # Cross-boundary pull from reference_index via CLI record-usage
            r_u2 = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "record-usage", "--surface", "orca", "--role", "designer", "--skill", "ios-concurrency-swiftui", "--source", "reference_pull", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_u2.returncode, 0, r_u2.stderr)

            # Unrecommended manual usage -> counts as missed trigger (漏触发)
            r_u3 = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "record-usage", "--surface", "herdr", "--role", "designer", "--skill", "repo-kit", "--source", "manual", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_u3.returncode, 0, r_u3.stderr)

            # Real runtime gate hook in swift_pre_review_audit.py logs 0-token catches correlated to rec_id
            spec = importlib.util.spec_from_file_location("test_swift_pre_review_mod", SWIFT_PRE_REVIEW)
            assert spec is not None and spec.loader is not None
            spr = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(spr)
            old_env = {k: os.environ.get(k) for k in ("SKILL_ADOPTION_LOG_PATH", "SKILL_ADOPTION_RECOMMENDATION_ID")}
            try:
                os.environ["SKILL_ADOPTION_LOG_PATH"] = str(e2e_log)
                os.environ["SKILL_ADOPTION_RECOMMENDATION_ID"] = rec_id
                audit_summary, _violations = spr.run_swift_best_practice_audit(swift_repo, ["Bad.swift"])
                self.assertTrue(audit_summary["triggered"])
                self.assertGreaterEqual(audit_summary["blocking_count"], 2)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            # CLI record-gate also works standalone
            r_g = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "record-gate", "--surface", "pre-review-check", "--role", "writer", "--skill", "my-designer", "--gate-script", "skills/my-designer/scripts/verify_design_cases.py", "--violations", "0", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_g.returncode, 0, r_g.stderr)

            # Summarize aggregates adoption rate, missed triggers, over triggers, cross-boundary pulls, and gate catches
            sum_proc = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "summarize", "--days", "30", "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(sum_proc.returncode, 0, sum_proc.stderr)
            summary = json.loads(sum_proc.stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["recommendation_events"], 1)
            self.assertEqual(summary["usage_events"], 3)
            self.assertGreaterEqual(summary["gate_events"], 4)
            self.assertEqual(summary["correlated_recommendation_count"], 1)
            by_skill = {item["skill"]: item for item in summary["skills"]}
            self.assertEqual(by_skill["my-designer"]["correlated_uses"], 1)
            self.assertEqual(by_skill["my-designer"]["correlated_adoption_rate"], 1.0)
            self.assertEqual(by_skill["my-designer"]["over_triggers"], 0)
            self.assertEqual(by_skill["ios-concurrency-swiftui"]["cross_boundary_pulls"], 1)
            self.assertGreaterEqual(by_skill["ios-concurrency-swiftui"]["gate_violations"], 1)
            self.assertEqual(by_skill["repo-kit"]["missed_triggers"], 1)
            self.assertIn("repo-kit", summary["missed_trigger_candidates"])

            # Verify default opt-in safety: running without env/flag never creates ~/.local/state/workflow-hub/skill-adoption.jsonl if absent
            clean_env = {k: v for k, v in os.environ.items() if k not in {"SKILL_ADOPTION_LOG_PATH", "SKILL_ADOPTION_LOG_ENABLE"}}
            fake_home = Path(tmp) / "fake_home"
            fake_home.mkdir()
            clean_env["HOME"] = str(fake_home)
            r_optout = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--reuse-manifest", "加一个快捷键设置页", "--role", "writer", "--json"],
                cwd=ROOT, env=clean_env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_optout.returncode, 0, r_optout.stderr)
            self.assertFalse((fake_home / ".local" / "state" / "workflow-hub" / "skill-adoption.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
