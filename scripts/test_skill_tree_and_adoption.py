#!/usr/bin/env python3
"""Regression & negative tests for Elastic Skill Mount Tree, Role-Affinity Layering
(primary / reference / gate_first), m2-router role-aware reuse injection,
strict runtime-profiles.yaml & required-field/orphan-key/fail-closed contract locks,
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
from unittest.mock import patch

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


def _make_minimal_skill_repo(
    repo: Path,
    skills: tuple[str, ...] = ("howto",),
    *,
    include_runtime_profiles: bool = True,
) -> Path:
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
    if include_runtime_profiles:
        rp_dir = repo / "skills" / "team-lead" / "references"
        rp_dir.mkdir(parents=True, exist_ok=True)
        (rp_dir / "runtime-profiles.yaml").write_text(
            "tiers:\n  strong: [team_lead, arbitration]\n  mid: [planner, code_reviewer, designer, fresh_eyes]\n  worker: [writer, explorer, pr_monitor, mechanical]\n  research: [research_primary, research_co]\n",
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

        # Canonical roles come dynamically from runtime-profiles.yaml
        loaded_roles = skill_tree.load_runtime_canonical_roles()
        self.assertEqual(loaded_roles, skill_tree.RUNTIME_CANONICAL_ROLES)
        for sk, entry in skill_tree.SKILL_TREE_METADATA.items():
            for field in ("primary_roles", "reference_roles"):
                for role in entry[field]:
                    self.assertIn(role, loaded_roles, f"{sk}.{field} has non-canonical role {role}")
                    self.assertNotIn(role, {"m2", "m3", "specialist"})

        # Core resolvers strictly reject CLI aliases (m2/m3/specialist) — alias normalization lives only at CLI boundary
        for alias in ("m2", "m3", "specialist"):
            with self.assertRaises(ValueError):
                skill_tree.normalize_role(alias)
            with self.assertRaises(ValueError):
                skill_tree.resolve_role_skill_layers(alias)
            with self.assertRaises(ValueError):
                skill_tree.build_skill_tree(role=alias)
        self.assertEqual(skill_tree.resolve_cli_role_alias("m2"), ("planner", "m2"))
        self.assertEqual(skill_tree.resolve_cli_role_alias("m3"), ("planner", "m3"))
        self.assertEqual(skill_tree.resolve_cli_role_alias("specialist"), ("explorer", "specialist"))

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

            # CLI boundary alias normalization: --role m2 normalizes to planner at CLI boundary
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

            unscoped = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--tree", "--role", "writer", "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(unscoped.returncode, 0, unscoped.stderr)
            unscoped_data = json.loads(unscoped.stdout)
            self.assertFalse(unscoped_data["repo_scoped"])
            self.assertIn("ios-concurrency-swiftui", {it["skill"] for it in unscoped_data["role_view"]["primary_skills"]})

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
            self.assertIn("team-lead", scoped_primary)
            self.assertIn("codebase-design", scoped_primary)
            for stack_only in ("ios-concurrency-swiftui", "ios-architecture-testing", "xcode-cli", "my-designer", "aidash-metrics"):
                self.assertNotIn(stack_only, scoped_primary)
                self.assertNotIn(stack_only, scoped_ref)
                self.assertIn(stack_only, scoped_filtered)

            scoped_des = subprocess.run(
                [sys.executable, str(HOWTO_FLOW), "--tree", "--role", "designer", "--repo-dir", str(unknown_repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(scoped_des.returncode, 0, scoped_des.stderr)
            des_primary = {it["skill"] for it in json.loads(scoped_des.stdout)["role_view"]["primary_skills"]}
            self.assertIn("design-studio", des_primary)
            self.assertNotIn("my-designer", des_primary)

    # --- 4. Strict fail-closed contract audit negative tests ---
    def test_skill_contract_blocks_non_canonical_roles_missing_fields_orphan_keys_and_fail_closed_parse(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-tree-lock-") as tmp:
            repo = Path(tmp)
            st_file = _make_minimal_skill_repo(repo, skills=("howto",), include_runtime_profiles=True)
            (repo / "skills" / "howto" / "scripts" / "howto_reuse_rules.py").write_text(
                'REUSE_SKILL_RULES = ({"skill": "howto", "role": "howto", "pattern": r"howto"},)\n',
                encoding="utf-8",
            )

            # 4a. Public CLI audit --all --strict --repo on a repo with ONLY a single demo-skill
            #     (no skills/howto directory at all) MUST fail closed with missing-howto-registry!
            repo_only_demo = Path(tmp) / "only-demo-repo"
            _make_minimal_skill_repo(repo_only_demo, skills=("demo-skill",), include_runtime_profiles=False)
            r_only_demo = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--all", "--strict", "--repo", str(repo_only_demo), "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_only_demo.returncode, 1, r_only_demo.stdout + r_only_demo.stderr)
            p_only_demo = json.loads(r_only_demo.stdout)
            self.assertTrue(
                any(f["code"] == "missing-howto-registry" for f in p_only_demo["findings"]),
                f"expected missing-howto-registry for single demo-skill --all --repo, got {p_only_demo}",
            )

            # Removing ALL How-To registry files when skills/howto exists also fails closed
            repo_no_reg = Path(tmp) / "no-registry-repo"
            _make_minimal_skill_repo(repo_no_reg, skills=("howto",), include_runtime_profiles=True)
            r_no_reg = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo_no_reg), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_no_reg.returncode, 1, r_no_reg.stdout + r_no_reg.stderr)
            p_no_reg = json.loads(r_no_reg.stdout)
            self.assertTrue(any(f["code"] == "missing-howto-registry" for f in p_no_reg["findings"]))

            # 4b. Missing skill_tree.py when other howto registry exists MUST fail closed (never fake green)
            r_no_tree = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_no_tree.returncode, 1, r_no_tree.stdout + r_no_tree.stderr)
            p_no_tree = json.loads(r_no_tree.stdout)
            self.assertTrue(any(f["code"] == "invalid-skill-tree-metadata" and "missing" in f["detail"].lower() for f in p_no_tree["findings"]))

            # 4c. Unparseable skill_tree.py (syntax error) & missing SKILL_TREE_METADATA MUST fail closed
            st_file.write_text("SKILL_TREE_METADATA = { broken syntax\n", encoding="utf-8")
            r_syntax = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_syntax.returncode, 1, r_syntax.stdout + r_syntax.stderr)
            self.assertTrue(any(f["code"] == "invalid-skill-tree-metadata" for f in json.loads(r_syntax.stdout)["findings"]))

            st_file.write_text("OTHER_VAR = 123\n", encoding="utf-8")
            r_no_var = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_no_var.returncode, 1, r_no_var.stdout + r_no_var.stderr)
            self.assertTrue(any(f["code"] == "invalid-skill-tree-metadata" and "SKILL_TREE_METADATA" in f["detail"] for f in json.loads(r_no_var.stdout)["findings"]))

            # 4d. Valid skill_tree.py with missing, empty, OR YAML-syntax-broken runtime-profiles.yaml
            #     (even when a valid role line `mid: [planner]` is present!) MUST fail closed in BOTH
            #     skill_tree.load_runtime_canonical_roles() AND core_wiring strict audit.
            valid_tree_src = (
                'SKILL_TREE_METADATA = {\n'
                '    "howto": {\n'
                '        "attach_to": "orchestration",\n'
                '        "stacks": (),\n'
                '        "primary_roles": ("planner", "team_lead"),\n'
                '        "reference_roles": ("writer",),\n'
                '        "trigger_mode": "prompt_on_demand",\n'
                '    },\n'
                '}\n'
            )
            st_file.write_text(valid_tree_src, encoding="utf-8")
            rp_file = repo / "skills" / "team-lead" / "references" / "runtime-profiles.yaml"
            rp_backup = rp_file.read_text(encoding="utf-8")
            rp_file.unlink()
            r_no_rp = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_no_rp.returncode, 1, r_no_rp.stdout + r_no_rp.stderr)
            self.assertTrue(any(f["code"] == "invalid-skill-tree-role" and "runtime-profiles.yaml" in f["detail"] for f in json.loads(r_no_rp.stdout)["findings"]))

            rp_file.write_text("version: 2\nnotes: empty_no_roles\n", encoding="utf-8")
            r_bad_rp = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_bad_rp.returncode, 1, r_bad_rp.stdout + r_bad_rp.stderr)
            self.assertTrue(any(f["code"] == "invalid-skill-tree-role" and "zero canonical roles" in f["detail"] for f in json.loads(r_bad_rp.stdout)["findings"]))

            # Malformed YAML, duplicate mapping keys, AND multi-document YAML (containing valid role line `mid: [planner]`)
            # MUST fail closed on BOTH stdlib fallback AND PyYAML path (when installed), plus core_wiring strict audit.
            sc_scripts = str(ROOT / "skills" / "skill-contract" / "scripts")
            if sc_scripts not in sys.path:
                sys.path.insert(0, sc_scripts)
            from skill_runtime import strict_yaml

            real_rp = ROOT / "skills" / "team-lead" / "references" / "runtime-profiles.yaml"
            real_rp_text = real_rp.read_text(encoding="utf-8")
            stdlib_doc = strict_yaml.strict_safe_load_yaml(real_rp_text, force_stdlib=True)
            self.assertIsInstance(stdlib_doc, dict)
            self.assertIn("tiers", stdlib_doc)
            try:
                import yaml as _pyyaml  # type: ignore[import-not-found]
            except ImportError:
                _pyyaml = None
            if _pyyaml is not None:
                pyyaml_doc = strict_yaml.strict_safe_load_yaml(real_rp_text, force_stdlib=False)
                self.assertEqual(pyyaml_doc.get("tiers"), stdlib_doc.get("tiers"))

            bad_yaml_cases = (
                ("unclosed_bracket", "tiers:\n  mid: [planner]\nbroken: [unclosed\n"),
                ("bad_indent", "tiers:\n  mid: [planner]\n   bad_indent: [writer]\n"),
                ("duplicate_block_key", "tiers:\n  mid: [planner]\n  mid: [writer]\n"),
                ("duplicate_top_key", "tiers:\n  mid: [planner]\ntiers:\n  worker: [writer]\n"),
                ("duplicate_flow_key", "tiers:\n  mid: [planner]\ngateway:\n  groups:\n    g: {roles: [planner], roles: [writer]}\n"),
                ("multi_doc_sep", "tiers:\n  mid: [planner]\n---\ntiers:\n  worker: [writer]\n"),
                ("multi_doc_after_end", "tiers:\n  mid: [planner]\n...\ntiers:\n  worker: [writer]\n"),
            )
            for label, broken_yaml in bad_yaml_cases:
                with self.assertRaises(strict_yaml.StrictYamlError, msg=f"stdlib must reject {label}"):
                    strict_yaml.strict_safe_load_yaml(broken_yaml, force_stdlib=True)
                if _pyyaml is not None:
                    with self.assertRaises(strict_yaml.StrictYamlError, msg=f"pyyaml must reject {label}"):
                        strict_yaml.strict_safe_load_yaml(broken_yaml, force_stdlib=False)
                rp_file.write_text(broken_yaml, encoding="utf-8")
                skill_tree._RUNTIME_ROLES_CACHE.pop(str(rp_file.resolve()), None)
                with self.assertRaises(RuntimeError, msg=f"skill_tree must reject {label}"):
                    skill_tree.load_runtime_canonical_roles(rp_file)
                r_broken_yaml = subprocess.run(
                    [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(r_broken_yaml.returncode, 1, r_broken_yaml.stdout + r_broken_yaml.stderr)
                broken_findings = json.loads(r_broken_yaml.stdout)["findings"]
                self.assertTrue(
                    any(f["code"] == "invalid-skill-tree-role" and "YAML" in f["detail"] for f in broken_findings),
                    f"expected strict YAML finding for {label}, got {broken_findings}",
                )

            # Also verify _pyyaml_strict_load directly with a synthetic PyYAML-shaped loader shim if PyYAML is absent
            if _pyyaml is None:
                class _FakeMark:
                    def __init__(self, line: int) -> None:
                        self.line = line

                class _FakeNode:
                    def __init__(self, value: Any, line: int = 0) -> None:
                        self.value = value
                        self.start_mark = _FakeMark(line)

                class _FakeSafeLoader:
                    _ctors: dict[str, Any] = {}

                    @classmethod
                    def add_constructor(cls, tag: str, fn: Any) -> None:
                        cls._ctors[tag] = fn

                    def construct_object(self, node: Any, deep: bool = False) -> Any:
                        return node.value

                class _FakeYamlMod:
                    SafeLoader = _FakeSafeLoader

                    class resolver:
                        class BaseResolver:
                            DEFAULT_MAPPING_TAG = "tag:yaml.org,2002:map"

                    @staticmethod
                    def load_all(text: str, Loader: Any) -> Any:
                        if "---" in text:
                            return [{"tiers": {"mid": ["planner"]}}, {"tiers": {"worker": ["writer"]}}]
                        ctor = Loader._ctors["tag:yaml.org,2002:map"]
                        dup_node = _FakeNode([(_FakeNode("mid", 1), _FakeNode(["planner"])), (_FakeNode("mid", 2), _FakeNode(["writer"]))])
                        return [ctor(Loader(), dup_node)]

                with self.assertRaisesRegex(strict_yaml.StrictYamlError, "duplicate mapping key"):
                    strict_yaml._pyyaml_strict_load("tiers:\n  mid: [planner]\n  mid: [writer]\n", _FakeYamlMod)
                with self.assertRaisesRegex(strict_yaml.StrictYamlError, "multi-document"):
                    strict_yaml._pyyaml_strict_load("tiers:\n  mid: [planner]\n---\ntiers:\n  worker: [writer]\n", _FakeYamlMod)

            rp_file.write_text(rp_backup, encoding="utf-8")

            # 4d. Non-canonical entry alias ("m2", "specialist") & bogus role ("fake_role") fail strict audit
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
            combined_detail = " ".join(f["detail"] for f in json.loads(r_alias.stdout)["findings"] if f["code"] == "invalid-skill-tree-role")
            self.assertIn("m2", combined_detail)
            self.assertIn("fake_role", combined_detail)
            self.assertIn("specialist", combined_detail)

            # 4e. Missing required fields (`stacks`, `reference_roles`), invalid `attach_to`, and orphan extra key fail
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
            meta_details = " | ".join(f["detail"] for f in json.loads(r_missing.stdout)["findings"] if f["code"] == "invalid-skill-tree-metadata")
            for needle in ("stacks", "reference_roles", "bad_branch", "ghost-orphan-skill"):
                self.assertIn(needle, meta_details)

            # 4f. Exact valid metadata with canonical runtime-profiles.yaml clears strict audit
            st_file.write_text(valid_tree_src, encoding="utf-8")
            r_ok = subprocess.run(
                [sys.executable, str(SKILL_CONTRACT), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertTrue(json.loads(r_ok.stdout)["ok"])

    # --- 5. Strict Zero-PII (timestamp + vocab fail-closed) + correlated adoption loop & bounded summary rate ---
    def test_adoption_log_strict_zero_pii_and_end_to_end_correlation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "skill-adoption.jsonl"
            synthetic_home = "/" + "Users" + "/alice_secret/PrivateRepo"

            # 5a. Short sensitive string ("Alice"), local path, email, AND dirty timestamp MUST NEVER persist raw
            rec_dirty = skill_adoption_log.record_recommendation(
                surface="alice@corp.internal",
                role=f"{synthetic_home}/bad_role",
                stacks=["swift", "alice_stack", "secret@corp.internal", synthetic_home],
                primary_skills=["my-designer", "Alice", f"{synthetic_home}/evil.py"],
                reference_skills=["ios-concurrency-swiftui", "bob@corp.internal"],
                gate_scripts=["skills/my-designer/scripts/verify_design_cases.py", f"{synthetic_home}/steal.py"],
                query_fingerprint="Alice",
                session_id="alice@corp.internal",
                timestamp=f"Alice {synthetic_home}/leaked-ts",
                log_path=log_file,
            )
            self.assertTrue(rec_dirty["ok"])
            rec_obj = rec_dirty["record"]
            self.assertRegex(rec_obj["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            self.assertRegex(rec_obj["query_fingerprint"], r"^[0-9a-f]{12}$")
            self.assertNotEqual(rec_obj["query_fingerprint"], "Alice")
            self.assertEqual(rec_obj["surface"], "unknown")
            self.assertEqual(rec_obj["role"], "unscoped")
            self.assertEqual(rec_obj["stacks"], ["swift"])
            self.assertEqual(rec_obj["primary_skills"], ["my-designer"])
            self.assertEqual(rec_obj["reference_skills"], ["ios-concurrency-swiftui"])
            self.assertEqual(rec_obj["gate_scripts"], ["skills/my-designer/scripts/verify_design_cases.py"])
            self.assertRegex(rec_obj["session_id"], r"^ses-[0-9a-f]{12}$")

            # Valid ISO-8601 timestamp with offset normalizes cleanly to UTC Z format
            self.assertEqual(
                skill_adoption_log.sanitize_timestamp("2026-12-19T17:30:45+08:00"),
                "2026-12-19T09:30:45Z",
            )
            self.assertEqual(skill_adoption_log.sanitize_query_fingerprint("a1b2c3d4e5f6"), "a1b2c3d4e5f6")
            self.assertNotEqual(skill_adoption_log.sanitize_query_fingerprint("AliceSecret1"), "AliceSecret1")

            # Dirty timestamp on record_usage and record_gate also never persists raw
            u_ts = skill_adoption_log.record_usage("orca", "designer", "my-designer", "primary", timestamp=f"bad {synthetic_home}", log_path=log_file)
            g_ts = skill_adoption_log.record_gate("pre-review-check", "writer", "my-designer", "skills/my-designer/scripts/verify_design_cases.py", 0, timestamp=f"bad {synthetic_home}", log_path=log_file)
            self.assertRegex(u_ts["record"]["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            self.assertRegex(g_ts["record"]["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

            # 5b. Fail-closed when canonical vocabulary fails to load (monkeypatch _get_canonical_vocab -> empty)
            with patch.object(skill_adoption_log, "_get_canonical_vocab", return_value=(frozenset(), frozenset())):
                self.assertIsNone(skill_adoption_log.sanitize_skill_slug("my-designer"))
                self.assertIsNone(skill_adoption_log.sanitize_skill_slug("arbitrary-untrusted-slug"))
                self.assertIsNone(skill_adoption_log.sanitize_gate_script("skills/my-designer/scripts/verify_design_cases.py"))
                self.assertEqual(skill_adoption_log.sanitize_role("writer"), "unscoped")
                rec_empty_vocab = skill_adoption_log.record_recommendation(
                    surface="howto",
                    role="writer",
                    stacks=["swift"],
                    primary_skills=["my-designer", "secret-project-slug"],
                    reference_skills=["another-untrusted"],
                    gate_scripts=["skills/my-designer/scripts/verify_design_cases.py"],
                    query_fingerprint="a1b2c3d4e5f6",
                    log_path=log_file,
                )
                self.assertEqual(rec_empty_vocab["record"]["primary_skills"], [])
                self.assertEqual(rec_empty_vocab["record"]["reference_skills"], [])
                self.assertEqual(rec_empty_vocab["record"]["gate_scripts"], [])
                with self.assertRaises(ValueError):
                    skill_adoption_log.record_usage("orca", "writer", "secret-project-slug", "primary", log_path=log_file)
                with self.assertRaises(ValueError):
                    skill_adoption_log.record_gate("pre-review-check", "writer", "my-designer", "skills/my-designer/scripts/verify_design_cases.py", 1, log_path=log_file)

            self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)
            raw_dirty = log_file.read_text(encoding="utf-8")
            for forbidden in ("Alice", "alice_secret", "PrivateRepo", "corp.internal", "alice_stack", "steal.py", "leaked-ts", "secret-project-slug"):
                self.assertNotIn(forbidden, raw_dirty)

            # 5c. Full correlated end-to-end loop + repeated usage keeps bounded correlated_adoption_rate <= 100%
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
            rec_id = json.loads(cli_flow.stdout).get("recommendation_id", "")
            self.assertRegex(rec_id, r"^rec-[0-9a-f]{12}$")

            # Invoke my-designer TWICE for the same recommendation to verify bounded [0, 1] adoption_rate vs usage_to_recommendation_ratio
            for _ in range(2):
                r_u1 = subprocess.run(
                    [sys.executable, str(ADOPTION_LOG), "record-usage", "--surface", "orca", "--role", "designer", "--skill", "my-designer", "--source", "primary", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(r_u1.returncode, 0, r_u1.stderr)

            r_u2 = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "record-usage", "--surface", "orca", "--role", "designer", "--skill", "ios-concurrency-swiftui", "--source", "reference_pull", "--recommendation-id", rec_id, "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r_u2.returncode, 0, r_u2.stderr)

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

            sum_json = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "summarize", "--days", "30", "--log-path", str(e2e_log), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(sum_json.returncode, 0, sum_json.stderr)
            summary = json.loads(sum_json.stdout)
            by_skill = {item["skill"]: item for item in summary["skills"]}
            self.assertEqual(by_skill["my-designer"]["used_total"], 2)
            self.assertEqual(by_skill["my-designer"]["correlated_adoption_rate"], 1.0)
            self.assertEqual(by_skill["my-designer"]["adoption_rate"], 1.0)
            self.assertEqual(by_skill["my-designer"]["usage_to_recommendation_ratio"], 2.0)
            self.assertEqual(by_skill["ios-concurrency-swiftui"]["cross_boundary_pulls"], 1)
            self.assertGreaterEqual(by_skill["ios-concurrency-swiftui"]["gate_violations"], 1)
            self.assertEqual(by_skill["repo-kit"]["missed_triggers"], 1)

            # Text summary displays bounded correlated_adoption_rate (100.00%, never 200.00%) + explicit use/rec ratio
            sum_txt = subprocess.run(
                [sys.executable, str(ADOPTION_LOG), "summarize", "--days", "30", "--log-path", str(e2e_log)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(sum_txt.returncode, 0, sum_txt.stderr)
            self.assertIn("corr_rate", sum_txt.stdout)
            self.assertIn("100.00%", sum_txt.stdout)
            self.assertIn("2.00x", sum_txt.stdout)
            self.assertNotIn("200.00%", sum_txt.stdout)

            # Opt-in safety: clean env without SKILL_ADOPTION_* never writes to HOME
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
