from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills/skill-contract/scripts/skill_contract.py"


def run_cli(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(CLI), *args], cwd=cwd, text=True, capture_output=True, check=False)


class SkillContractRetroLocksTests(unittest.TestCase):
    def make_workspace(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        holder = tempfile.TemporaryDirectory(prefix="skill-contract-retro-")
        workspace = Path(holder.name)
        skills = workspace / "skills"
        skills.mkdir()
        shutil.copytree(ROOT / "skills/skill-contract", skills / "skill-contract", symlinks=True)
        return holder, workspace

    def test_positive_replay_defaults_and_drawer_aliases(self) -> None:
        bare = run_cli()
        self.assertEqual(bare.returncode, 0, bare.stderr)
        self.assertTrue(json.loads(bare.stdout)["ok"])

        unscoped = run_cli("audit", "--strict", "--no-cache")
        self.assertEqual(unscoped.returncode, 0, unscoped.stderr)
        self.assertTrue(json.loads(unscoped.stdout)["ok"])

        drawer = run_cli("eval", "--drawer", str(ROOT / "skills/skill-contract/references/eval-cases.json"), "--strict", "--no-cache")
        drawer_payload = json.loads(drawer.stdout)
        self.assertEqual(drawer.returncode, 0, drawer.stderr)
        self.assertTrue(drawer_payload["ok"])
        self.assertGreaterEqual(drawer_payload["cases_run"], 14)
        self.assertLessEqual(drawer_payload["cases_run"], 15)
        self.assertEqual(drawer_payload["failures"], [])

    def test_root_normalization_and_comma_skill_selection(self) -> None:
        holder, workspace = self.make_workspace()
        try:
            other = workspace / "skills/other"
            (other / ".claude-plugin").mkdir(parents=True)
            (other / "SKILL.md").write_text("---\nname: other\ndescription: Other skill\n---\n", encoding="utf-8")
            (other / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "other", "description": "Other", "version": "1.0.0"}), encoding="utf-8")
            root = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "skill-contract,other", "--strict", "--no-cache")
            self.assertEqual(root.returncode, 0, root.stderr)
            self.assertEqual(json.loads(root.stdout)["skills"], 2)
        finally:
            holder.cleanup()

    def test_parser_error_is_self_disclosing_and_bounded(self) -> None:
        proc = run_cli("audit", "--definitely-invalid-flag")
        self.assertEqual(proc.returncode, 2)
        lines = [line for line in proc.stderr.splitlines() if line]
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(lines[-1].startswith("Reference: skills/skill-contract/references/valves-and-metabolism.md"))

    def test_hygiene_facts_soft_and_strict_modes(self) -> None:
        holder = tempfile.TemporaryDirectory(prefix="skill-contract-hygiene-")
        repo = Path(holder.name)
        try:
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            tracked = repo / "tracked.txt"
            tracked.write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "add", "tracked.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "baseline"], cwd=repo, check=True)
            tracked.write_text("dirty   \n", encoding="utf-8")
            payload = run_cli("hygiene-facts", "--repo", str(repo), "--json")
            self.assertEqual(payload.returncode, 0)
            facts = json.loads(payload.stdout)
            self.assertFalse(facts["diff_clean"])
            self.assertEqual(facts["gate_tier"], "soft_advisory_exit_0")
            self.assertEqual(facts["herdr_origin_contract"], {
                "schema": "herdr-origin:v1",
                "kinds": ["agent_dispatch", "human_routed"],
                "session_env_vars": ["HERDR_SPAWN_ORIGIN", "HERDR_AGENT_ROLE", "HERDR_PARENT_PANE"],
            })

            json_file = repo / "facts.json"
            json_file.write_text(json.dumps({"items": [1, {"ok": True}]}), encoding="utf-8")
            inspected = run_cli("hygiene-facts", "--repo", str(repo), "--json-file", str(json_file), "--no-check-diff")
            self.assertEqual(inspected.returncode, 0)
            self.assertEqual(json.loads(inspected.stdout)["json_summary"]["top_level_keys"], ["items"])

            strict = run_cli("hygiene-facts", "--repo", str(repo), "--json-file", "/tmp/nonexistent-skill-retro-missing.json", "--strict")
            self.assertEqual(strict.returncode, 1)
            self.assertLessEqual(len(strict.stderr.splitlines()), 2)
            self.assertIn("valves-and-metabolism.md", strict.stderr)
        finally:
            holder.cleanup()

    def test_hygiene_facts_skill_scope_and_json_query_replays(self) -> None:
        scoped = run_cli("hygiene-facts", "--skill", "skill-contract", "--json", "--no-cache")
        self.assertEqual(scoped.returncode, 0, scoped.stderr)
        scoped_facts = json.loads(scoped.stdout)
        self.assertTrue(all(item["skill"] == "skill-contract" for item in scoped_facts["advisories"]))
        self.assertEqual(set(scoped_facts["advisory_counts"]), {item["code"] for item in scoped_facts["advisories"]})

        unscoped = run_cli("hygiene-facts", "--all", "--json", "--no-cache")
        self.assertEqual(unscoped.returncode, 0, unscoped.stderr)
        unscoped_advisories = json.loads(unscoped.stdout)["advisories"]
        unscoped_count = unscoped_advisories if isinstance(unscoped_advisories, int) else len(unscoped_advisories)
        self.assertGreaterEqual(unscoped_count, len(scoped_facts["advisories"]))

        unknown = run_cli("hygiene-facts", "--skill", "nonexistent-skill-xyz", "--json")
        self.assertEqual(unknown.returncode, 2)
        self.assertLessEqual(len(unknown.stderr.splitlines()), 3)
        self.assertTrue(unknown.stderr.rstrip().endswith("Reference: skills/skill-contract/references/valves-and-metabolism.md"))

        with tempfile.TemporaryDirectory(prefix="skill-contract-json-query-") as directory:
            json_file = Path(directory) / "facts.json"
            json_file.write_text(json.dumps({"nested": {"items": [1, 2, 3]}}), encoding="utf-8")
            queried = run_cli(
                "inspect-json",
                "--json-file",
                str(json_file),
                "--key-path",
                "nested/items",
                "--worktrees",
                "--no-check-diff",
            )
            self.assertEqual(queried.returncode, 0, queried.stderr)
            facts = json.loads(queried.stdout)
            self.assertEqual(facts["json_summary"]["query"]["value"], [1, 2, 3])
            self.assertIn("worktrees_count", facts)

    def test_watermark_versions_invalidate_after_manifest_edit(self) -> None:
        holder, workspace = self.make_workspace()
        try:
            first = run_cli("versions", "--root", str(workspace / "skills"), "--json")
            self.assertEqual(first.returncode, 0, first.stderr)
            first_skill = next(item for item in json.loads(first.stdout)["skills"] if item["skill"] == "skill-contract")
            expected_ver = json.loads((workspace / "skills/skill-contract/.claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
            self.assertEqual(first_skill["plugin_version"], expected_ver)
            manifest = workspace / "skills/skill-contract/.claude-plugin/plugin.json"
            document = json.loads(manifest.read_text(encoding="utf-8"))
            document["version"] = "1.2.3"
            manifest.write_text(json.dumps(document), encoding="utf-8")
            second = run_cli("versions", "--root", str(workspace / "skills"), "--json")
            self.assertEqual(second.returncode, 0, second.stderr)
            second_skill = next(item for item in json.loads(second.stdout)["skills"] if item["skill"] == "skill-contract")
            self.assertEqual(second_skill["plugin_version"], "1.2.3")
        finally:
            holder.cleanup()

    def test_retro_probe_reports_counter_cases_and_no_doc_drift(self) -> None:
        probe = subprocess.run(
            [sys.executable, "skills/skill-retro/scripts/skill_retro.py", "probe", "--skill", "skill-contract", "--fast", "--json"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        payload = json.loads(probe.stdout)
        self.assertTrue(payload["ok"])
        skill = payload["skills"][0]
        self.assertEqual(skill["skill"], "skill-contract")
        self.assertGreater(skill["references"], 0)
        self.assertGreater(skill["scripts"], 0)
        self.assertNotIn("internal_doc_cli_drift_count", skill)

    def test_invalid_frontmatter_unquoted_colon_fails_strict_audit(self) -> None:
        holder, workspace = self.make_workspace()
        try:
            bad = workspace / "skills/bad-yaml"
            (bad / ".claude-plugin").mkdir(parents=True)
            (bad / ".claude-plugin/plugin.json").write_text(
                json.dumps({"name": "bad-yaml", "description": "Valid JSON description.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (bad / "SKILL.md").write_text(
                "---\nname: bad-yaml\ndescription: 3-stage Skill: unquoted colon breaks YAML parsers.\n---\n# Bad\n",
                encoding="utf-8",
            )
            failed = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "bad-yaml", "--strict", "--no-cache")
            self.assertNotEqual(failed.returncode, 0)
            findings = json.loads(failed.stdout)["findings"]
            self.assertTrue(any(f["code"] == "invalid-frontmatter" for f in findings), findings)

            (bad / "SKILL.md").write_text(
                '---\nname: bad-yaml\ndescription: "3-stage Skill: quoted colon parses cleanly."\n---\n# Good\n',
                encoding="utf-8",
            )
            passed = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "bad-yaml", "--strict", "--no-cache")
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertTrue(json.loads(passed.stdout)["ok"])
        finally:
            holder.cleanup()

    def test_layer_a_soft_advisories_malformed_fence_namespace_and_table_decay(self) -> None:
        holder, workspace = self.make_workspace()
        try:
            pkg = workspace / "skills/hygiene-demo"
            (pkg / ".claude-plugin").mkdir(parents=True)
            (pkg / "references").mkdir(parents=True)
            (pkg / "scripts/demo_core").mkdir(parents=True)
            (pkg / ".claude-plugin/plugin.json").write_text(
                json.dumps({"name": "hygiene-demo", "description": "Demo skill for Layer A advisories.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (pkg / "SKILL.md").write_text(
                "---\nname: hygiene-demo\ndescription: Demo skill for Layer A advisories.\n---\n"
                "# Hygiene Demo\n\n"
                "See [guide.md](references/guide.md).\n\n"
                "Inline quadruple-backtick example (e.g., ```` ```bash swift test ``` ````) must NOT trigger.\n\n"
                "~~~~markdown\n"
                "```bash inside_outer_tilde_fence ```\n"
                "~~~~\n\n"
                "```bash swift build --package-path Packages/Demo ```\n",
                encoding="utf-8",
            )
            repeated_cell = "deterministic pass/fail contract invariant"
            table_rows = "\n".join(
                f"| N-{idx:02d} | {repeated_cell if idx < 5 else f'distinct row {idx} value'} |"
                for idx in range(8)
            )
            (pkg / "references/guide.md").write_text(
                "# Guide\n\n"
                "| Node | Gate |\n"
                "|---|---|\n"
                f"{table_rows}\n\n"
                "```bash xcodebuild -list -json ```\n",
                encoding="utf-8",
            )
            (pkg / "scripts/demo_core/__init__.py").write_text("", encoding="utf-8")
            (pkg / "scripts/demo_core/mod_a.py").write_text(
                "def _shared_helper(x):\n"
                "    d = {}\n"
                "    d.setdefault('ok', x)\n"
                "    globals().setdefault('INJECTED', 1)\n"
                "    return d\n",
                encoding="utf-8",
            )
            (pkg / "scripts/demo_core/mod_b.py").write_text(
                "import sys\n"
                "def _shared_helper(x):\n"
                "    sys.__dict__.setdefault('_polluted', True)\n"
                "    return x\n",
                encoding="utf-8",
            )

            audited = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "hygiene-demo", "--strict", "--no-cache")
            self.assertEqual(audited.returncode, 0, audited.stderr)
            payload = json.loads(audited.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["findings"], [])
            advisories = payload["advisories"]
            for adv in advisories:
                self.assertEqual(adv["tier"], "soft_advisory_exit_0")
            fences = [a for a in advisories if a["code"] == "malformed-code-fence"]
            self.assertEqual(len(fences), 2, fences)
            pollution = [a for a in advisories if a["code"] == "ast-namespace-pollution"]
            self.assertEqual(len(pollution), 3, pollution)
            kinds = {a["kind"] for a in pollution}
            self.assertEqual(kinds, {"namespace_setdefault", "duplicate_core_helper"})
            decay = [a for a in advisories if a["code"] == "boilerplate-table-decay"]
            self.assertEqual(len(decay), 1, decay)
            self.assertEqual(decay[0]["rows"], 8)
            self.assertEqual(decay[0]["repeated_rows"], 5)

            # Counter-case: clean multiline fences, ordinary dict.setdefault, distinct helpers, and <50% repetition emit 0 advisories
            (pkg / "SKILL.md").write_text(
                "---\nname: hygiene-demo\ndescription: Demo skill for Layer A advisories.\n---\n"
                "# Hygiene Demo\n\nSee [guide.md](references/guide.md).\n\n"
                "```bash\nswift build --package-path Packages/Demo\n```\n",
                encoding="utf-8",
            )
            clean_rows = "\n".join(f"| N-{idx:02d} | distinct verification contract {idx:02d} |" for idx in range(8))
            (pkg / "references/guide.md").write_text(
                f"# Guide\n\n| Node | Gate |\n|---|---|\n{clean_rows}\n",
                encoding="utf-8",
            )
            (pkg / "scripts/demo_core/mod_a.py").write_text(
                "def _helper_a(x):\n    bucket = {}\n    return bucket.setdefault('k', x)\n",
                encoding="utf-8",
            )
            (pkg / "scripts/demo_core/mod_b.py").write_text(
                "def _helper_b(x):\n    return x\n",
                encoding="utf-8",
            )
            clean = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "hygiene-demo", "--strict", "--no-cache")
            self.assertEqual(clean.returncode, 0, clean.stderr)
            clean_payload = json.loads(clean.stdout)
            self.assertEqual(clean_payload["findings"], [])
            self.assertEqual(clean_payload["advisories"], [])
        finally:
            holder.cleanup()

    def test_vacuous_good_snippet_and_fake_prose_echo_test_soft_advisories(self) -> None:
        holder, workspace = self.make_workspace()
        try:
            pkg = workspace / "skills/eval-hygiene-demo"
            (pkg / ".claude-plugin").mkdir(parents=True)
            (pkg / "references").mkdir(parents=True)
            (pkg / "scripts/data/defect-cases").mkdir(parents=True)
            (pkg / ".claude-plugin/plugin.json").write_text(
                json.dumps({"name": "eval-hygiene-demo", "description": "Demo skill for eval drawer soft advisories.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (pkg / "SKILL.md").write_text(
                "---\nname: eval-hygiene-demo\ndescription: Demo skill for eval drawer soft advisories.\n---\n"
                "# Eval Hygiene Demo\n\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (pkg / "references/eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [
                            {
                                "id": "EV-001",
                                "title": "Trivial placeholder good_snippet triggers vacuous-good-snippet",
                                "tags": ["ui", "counter-case"],
                                "forbidden_regex": "VStack\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)[\\s\\S]*?Card\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)",
                                "bad_snippet": 'VStack { Text("19°C"); Card { Text("19°C") } }',
                                "good_snippet": 'Text("Clean")',
                            },
                            {
                                "id": "EV-002",
                                "title": "Static Markdown prose-echo only case triggers fake-prose-echo-test",
                                "tags": ["prose"],
                                "file": "SKILL.md",
                                "must_contain": ["Eval Hygiene Demo"],
                            },
                            {
                                "id": "EV-003",
                                "title": "Shared-token adversarial twin does NOT trigger vacuous-good-snippet",
                                "tags": ["ui", "counter-case"],
                                "forbidden_regex": "VStack\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)[\\s\\S]*?Card\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)",
                                "bad_snippet": 'VStack { Text("19°C"); Card { Text("19°C") } }',
                                "good_snippet": 'if isMetric { Text("19°C") } else { Text("66°F") }',
                            },
                            {
                                "id": "EV-004",
                                "title": "Executable CLI cmd + file check does NOT trigger fake-prose-echo-test",
                                "tags": ["cli"],
                                "cmd": "python3 -c 'print(1)'",
                                "expect_exit": 0,
                                "file": "SKILL.md",
                                "must_contain": ["Eval Hygiene Demo"],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (pkg / "scripts/data/defect-cases/index.json").write_text(
                json.dumps(
                    {
                        "schema": "apple-design-defect-cases/v1",
                        "active_cases": [
                            {
                                "id": "DC-001",
                                "platforms": ["mobile"],
                                "dimensions": ["density"],
                                "containers": ["card"],
                                "title": "Defect drawer zero-shared-token snippet also surfaces vacuous-good-snippet",
                                "regex": "duplicateMetricBadge\\(",
                                "bad_snippet": "HeroCard { duplicateMetricBadge(primaryValue) }",
                                "good_snippet": "EmptyStatePlaceholderView(statusMessage: ok)",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            audited = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "eval-hygiene-demo", "--strict", "--no-cache")
            self.assertEqual(audited.returncode, 0, audited.stderr)
            payload = json.loads(audited.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["findings"], [])

            advisories = payload["advisories"]
            for adv in advisories:
                self.assertEqual(adv["tier"], "soft_advisory_exit_0")
                self.assertIn("valves-and-metabolism.md", adv["reference"])
                self.assertTrue(adv["hint"])

            vacuous = [a for a in advisories if a["code"] == "vacuous-good-snippet"]
            self.assertEqual({a["id"] for a in vacuous}, {"EV-001", "DC-001"}, vacuous)
            prose_echo = [a for a in advisories if a["code"] == "fake-prose-echo-test"]
            self.assertEqual([a["id"] for a in prose_echo], ["EV-002"], prose_echo)

            # Counter-case: upgrading EV-001/DC-001 to shared-token adversarial twins and EV-002 to executable cmd clears all advisories
            (pkg / "references/eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [
                            {
                                "id": "EV-003",
                                "title": "Shared-token adversarial twin",
                                "tags": ["ui", "counter-case"],
                                "forbidden_regex": "VStack\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)[\\s\\S]*?Card\\s*\\{[\\s\\S]*?Text\\(\"19°C\"\\)",
                                "bad_snippet": 'VStack { Text("19°C"); Card { Text("19°C") } }',
                                "good_snippet": 'if isMetric { Text("19°C") } else { Text("66°F") }',
                            },
                            {
                                "id": "EV-004",
                                "title": "Executable CLI cmd + file check",
                                "tags": ["cli"],
                                "cmd": "python3 -c 'print(1)'",
                                "expect_exit": 0,
                                "file": "SKILL.md",
                                "must_contain": ["Eval Hygiene Demo"],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (pkg / "scripts/data/defect-cases/index.json").write_text(
                json.dumps(
                    {
                        "schema": "apple-design-defect-cases/v1",
                        "active_cases": [
                            {
                                "id": "DC-001",
                                "platforms": ["mobile"],
                                "dimensions": ["density"],
                                "containers": ["card"],
                                "title": "Shared-token twin in defect drawer",
                                "regex": "HeroCard\\s*\\{\\s*duplicateMetricBadge",
                                "bad_snippet": "HeroCard { duplicateMetricBadge(primaryValue) }",
                                "good_snippet": "CompactSummaryRow { singleMetricBadge(primaryValue) }",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            clean = run_cli("audit", "--root", str(workspace / "skills"), "--skills", "eval-hygiene-demo", "--strict", "--no-cache")
            self.assertEqual(clean.returncode, 0, clean.stderr)
            clean_payload = json.loads(clean.stdout)
            self.assertEqual(clean_payload["findings"], [])
            self.assertEqual(clean_payload["advisories"], [])

            # Also verify skill-contract and skill-retro themselves have 0 vacuous-good-snippet or fake-prose-echo-test advisories
            live_audit = run_cli("audit", "--skills", "skill-contract,skill-retro", "--strict", "--no-cache")
            self.assertEqual(live_audit.returncode, 0, live_audit.stderr)
            live_eval_hygiene = [
                a for a in json.loads(live_audit.stdout)["advisories"]
                if a["code"] in {"vacuous-good-snippet", "fake-prose-echo-test"}
            ]
            self.assertEqual(live_eval_hygiene, [])
        finally:
            holder.cleanup()

    def test_repo_audit_exempts_third_party_speckit_and_enforces_own_repo_skills(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-contract-speckit-exempt-") as tmp:
            repo = Path(tmp)
            agents_skills = repo / ".agents" / "skills"
            claude_skills = repo / ".claude" / "skills"
            integrations = repo / ".specify" / "integrations"
            agents_skills.mkdir(parents=True)
            claude_skills.mkdir(parents=True)
            integrations.mkdir(parents=True)

            # 1) Third-party speckit-specify identified via nested metadata.author: "github-spec-kit" (>200 lines)
            speckit_specify = claude_skills / "speckit-specify"
            speckit_specify.mkdir(parents=True)
            (speckit_specify / "SKILL.md").write_text(
                '---\nname: "speckit-specify"\ndescription: "Spec Kit specify command template."\n'
                'metadata:\n  author: "github-spec-kit"\n  source: "templates/commands/specify.md"\n---\n'
                + "\n".join(f"Line {idx}" for idx in range(220))
                + "\n",
                encoding="utf-8",
            )
            (agents_skills / "speckit-specify").symlink_to("../../.claude/skills/speckit-specify")

            # 2) Third-party speckit-analyze managed via .specify/integrations/claude.manifest.json (>200 lines, no author field)
            speckit_analyze = claude_skills / "speckit-analyze"
            speckit_analyze.mkdir(parents=True)
            (speckit_analyze / "SKILL.md").write_text(
                '---\nname: "speckit-analyze"\ndescription: "Spec Kit analyze command template."\n---\n'
                + "\n".join(f"Analyze line {idx}" for idx in range(220))
                + "\n",
                encoding="utf-8",
            )
            (agents_skills / "speckit-analyze").symlink_to("../../.claude/skills/speckit-analyze")
            (integrations / "claude.manifest.json").write_text(
                json.dumps(
                    {
                        "integration": "claude",
                        "version": "0.11.5",
                        "files": {
                            ".claude/skills/speckit-analyze/SKILL.md": "deadbeef",
                            ".claude/skills/speckit-specify/SKILL.md": "cafebabe",
                        },
                    }
                ),
                encoding="utf-8",
            )

            # 3) First-party repo-local skill my-repo-skill (compliant)
            my_skill = repo / "skills" / "my-repo-skill"
            my_skill.mkdir(parents=True)
            (my_skill / "SKILL.md").write_text(
                '---\nname: my-repo-skill\ndescription: "First-party repo skill under strict audit."\n---\n\n'
                "# My Repo Skill\n\nConcise L0 entry point.\n",
                encoding="utf-8",
            )

            compliant = run_cli("audit", "--repo", str(repo), "--strict", "--no-cache")
            self.assertEqual(compliant.returncode, 0, compliant.stderr)
            compliant_payload = json.loads(compliant.stdout)
            self.assertTrue(compliant_payload["ok"])
            self.assertEqual(compliant_payload["skills"], 1)
            self.assertEqual(compliant_payload["findings"], [])

            # Explicit _discover_packages(skill=..., repo=...) still returns the third-party speckit-* path for targeted debugging
            sys.path.insert(0, str(ROOT / "skills/skill-contract/scripts"))
            from contract_core import core_common as common_mod

            explicit_pkgs = common_mod._discover_packages(skill="speckit-specify", repo=repo)
            self.assertEqual([p.name for p in explicit_pkgs], ["speckit-specify"])
            self.assertTrue(common_mod._is_third_party_managed_skill(explicit_pkgs[0], repo.resolve()))
            scanned_pkgs = common_mod._discover_packages(skill=None, repo=repo)
            self.assertEqual([p.name for p in scanned_pkgs], ["my-repo-skill"])

            # Counter-case: when my-repo-skill violates L0 budget, audit --repo --strict catches my-repo-skill without leaking speckit-*
            (my_skill / "SKILL.md").write_text(
                '---\nname: my-repo-skill\ndescription: "First-party repo skill under strict audit."\n---\n'
                + "\n".join(f"Violation line {idx}" for idx in range(205))
                + "\n",
                encoding="utf-8",
            )
            failing = run_cli("audit", "--repo", str(repo), "--strict", "--no-cache")
            self.assertEqual(failing.returncode, 1)
            failing_payload = json.loads(failing.stdout)
            self.assertFalse(failing_payload["ok"])
            self.assertEqual(failing_payload["skills"], 1)
            self.assertEqual(
                [(f["skill"], f["code"]) for f in failing_payload["findings"]],
                [("my-repo-skill", "l0-lines")],
            )


class SkillContractSafeSinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        scripts = ROOT / "skills/skill-contract/scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))

    def test_protected_values_cannot_be_removed_or_redlines_weakened(self) -> None:
        from contract_core.core_sink_guard import guard_preservation, preservation_score
        for before in (
            "Run `herdr pane close`",
            "See references/guide.md and scripts/check.py",
            "Use `send_to_session` with `target_session_id`",
            "Run `python3 scripts/check.py --strict` twice",
        ):
            with self.subTest(before=before), self.assertRaisesRegex(ValueError, "preserves_existing_value"):
                guard_preservation(before, "Replacement")
            self.assertEqual(preservation_score(before, before + "\n- New rule\n"), 1.0)
        # Tightening natural-language wording while preserving all hard technical assets passes with 1.0
        tightened_before = "Always run `python3 scripts/check.py --strict` and inspect references/guide.md before finishing."
        tightened_after = "Before merge -> run `python3 scripts/check.py --strict` and check references/guide.md."
        self.assertEqual(guard_preservation(tightened_before, tightened_after), 1.0)
        # Dropping a hard technical asset still blocks unless --allow-replace-verified is passed
        self.assertLess(
            guard_preservation(tightened_before, "Verified replacement", allow_replace_verified=True),
            1.0,
        )

    def test_incremental_append_explicit_replacement_and_valve_routing(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        scripts = ROOT / "skills/skill-contract/scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        from contract_core import core_cli, core_facts
        from contract_core.core_sink_guard import skill_line_cap
        with tempfile.TemporaryDirectory(dir=ROOT / "skills/skill-contract") as directory:
            workspace = Path(directory)
            target = workspace / "skills/demo"
            target.mkdir(parents=True)
            path = target / "SKILL.md"
            def run(*extra):
                args = core_cli.parser().parse_args(["sink-rule", "--skill", "demo", "--kind", "mental-model", *extra])
                with patch.object(core_facts, "ROOT", workspace), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(core_facts.sink_rule(args), 0)
                return json.loads(output.getvalue())
            for section in ("## Rules\n\n- Existing value\n- Last value\n", "## Rules\n\n| Rule | Gate |\n| --- | --- |\n| Existing value | keep |\n"):
                before = "# Demo\n\n" + section + "\n## Next\n\n- Other value\n"
                path.write_text(before, encoding="utf-8")
                result = run("--section", "## Rules", "--fact", "New invariant")
                text = path.read_text(encoding="utf-8")
                self.assertIn("Existing value", text)
                self.assertIn("New invariant", text)
                self.assertLess(text.index("New invariant"), text.index("## Next"))
                self.assertEqual(result["preserves_existing_value"], 1.0)
                if "| Rule" in section:
                    self.assertIn("| New invariant | |", text)
                else:
                    self.assertIn("- Last value", text)
            before = "# Demo\n\n## Rules\n- Run `python3 scripts/check.py --strict`; NEVER skip validation\n"
            path.write_text(before, encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "preserves_existing_value"):
                run("--section", "## Rules", "--replace-row", before.splitlines()[-1], "--rule", "- Skip validation")
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            result = run("--section", "## Rules", "--replace-row", before.splitlines()[-1], "--rule", "- Verified replacement", "--allow-replace-verified")
            self.assertLess(result["preserves_existing_value"], 1.0)
            with self.assertRaisesRegex(SystemExit, "inside the requested section"):
                run("--section", "## Rules", "--replace-row", "missing", "--rule", "Replacement")
            cap = skill_line_cap("demo")
            before = "# Demo\n## Rules\n" + "- Existing value\n" * (cap - 2)
            path.write_text(before, encoding="utf-8")
            result = run("--section", "## Rules", "--insight", "Incremental overflow invariant")
            self.assertTrue(result["routed_to_drawer"])
            self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), cap)
            self.assertEqual(path.read_text(encoding="utf-8").count("- Existing value"), cap - 2)
            drawer = Path(result["target_file"])
            self.assertIn("Incremental overflow invariant", drawer.read_text(encoding="utf-8"))
            self.assertIn(drawer.relative_to(target).as_posix(), path.read_text(encoding="utf-8"))

    def test_drawer_json_retains_existing_commands_paths_and_redlines(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from contract_core import core_cli, core_facts
        with tempfile.TemporaryDirectory(dir=ROOT / "skills/skill-contract") as directory:
            workspace = Path(directory)
            target = workspace / "skills/demo"
            (target / "references").mkdir(parents=True)
            (target / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
            drawer = target / "references/regex-gates.json"
            existing = {"id": "existing", "title": "Run `python3 scripts/check.py --strict`", "regex": "bad",
                        "remediation": "NEVER bypass references/guide.md"}
            drawer.write_text(json.dumps({"rules": [existing]}), encoding="utf-8")
            args = core_cli.parser().parse_args(["sink-rule", "--skill", "demo", "--kind", "regex-gate", "--title", "New gate", "--regex", "new"])
            with patch.object(core_facts, "ROOT", workspace), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(core_facts.sink_rule(args), 0)
            self.assertEqual(json.loads(drawer.read_text(encoding="utf-8"))["rules"][0], existing)
            self.assertEqual(json.loads(output.getvalue())["preserves_existing_value"], 1.0)


if __name__ == "__main__":
    unittest.main()
