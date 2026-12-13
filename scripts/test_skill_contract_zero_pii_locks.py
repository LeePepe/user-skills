#!/usr/bin/env python3
"""Regression tests for the 4 Global Zero-PII Physical Locks in skill-contract, agent-bootstrap, and RSI prompts."""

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
CLI = ROOT / "skills" / "skill-contract" / "scripts" / "skill_contract.py"
BOOTSTRAP_CLI = ROOT / "skills" / "agent-bootstrap" / "scripts" / "bootstrap_hub.py"
SCRIPTS_DIR = ROOT / "skills" / "skill-contract" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from contract_core import core_common  # noqa: E402


def _run_contract(
    *args: str,
    cwd: Path = ROOT,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for k in list(env):
        if k.upper() == "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH":
            env.pop(k, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _create_synthetic_skill(repo: Path, name: str = "demo-skill") -> Path:
    pkg = repo / "skills" / name
    (pkg / ".claude-plugin").mkdir(parents=True)
    (pkg / "references").mkdir()
    (pkg / "scripts").mkdir()
    (pkg / "tests").mkdir()
    (pkg / "SKILL.md").write_text(
        f'---\nname: {name}\ndescription: "Synthetic demo skill for Zero-PII verification."\n---\n\n'
        f"# {name}\n\n"
        'Route when `sender.role == "manager"` or `chat_type == "1:1_direct"` for `@current_user`.\n'
        "See [guide](references/guide.md).\n",
        encoding="utf-8",
    )
    (pkg / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "description": "Synthetic demo skill", "version": "1.0.0", "category": "meta"})
        + "\n",
        encoding="utf-8",
    )
    (pkg / "references" / "guide.md").write_text(
        "# Guide\n\nUse synthetic fixture `mgr@example.com` and `alice@corp.test`.\n",
        encoding="utf-8",
    )
    (pkg / "scripts" / "router.py").write_text(
        'ROLE_SIGNAL = "skip_manager"\nCHAT_SIGNAL = "1:1_direct"\n',
        encoding="utf-8",
    )
    (pkg / "tests" / "test_router.py").write_text(
        'FIXTURE_EMAIL = "carol@example.org"\n',
        encoding="utf-8",
    )
    return pkg


class SkillContractZeroPiiLocksTests(unittest.TestCase):
    """Verify Lock 1–4 across agent-bootstrap, skill_contract.py audit --strict, docs, and RSI loop prompts."""

    def test_lock1_agent_bootstrap_profile_template_and_iron_law(self) -> None:
        spec = importlib.util.spec_from_file_location("zero_pii_bootstrap_hub", BOOTSTRAP_CLI)
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)

        profile_template = bootstrap._default_Profile_text()
        profile_lines = profile_template.splitlines()
        self.assertLess(len(profile_lines), 50, f"AGENT_PROFILE template must stay <50 lines (got {len(profile_lines)})")
        for token in (
            "Zero-PII & Role-Abstraction Iron Law",
            'sender.role == "manager"',
            '"skip_manager"',
            'chat_type == "1:1_direct"',
            "@current_user",
            "~/.local/state/wat-context/private-relations.json",
        ):
            self.assertIn(token, profile_template)

        bootstrap_md = (ROOT / "skills" / "agent-bootstrap" / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "Zero-PII & Role-Abstraction Iron Law",
            "~/.local/state/wat-context/private-relations.json",
            "0700",
            "0600",
            "mgr@example.com",
        ):
            self.assertIn(token, bootstrap_md)

        with tempfile.TemporaryDirectory(prefix="bootstrap-zero-pii-") as raw:
            home = Path(raw) / "home"
            dev = home / "Development"
            vault = dev / "Personal"
            for cat in bootstrap.VAULT_CATEGORIES:
                (vault / cat).mkdir(parents=True, exist_ok=True)
            for repo_name in bootstrap.SHARED_REPOS:
                (dev / repo_name).mkdir(parents=True, exist_ok=True)
            mounted = bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=ROOT,
                personal_vault_root=vault,
                sync_clients=False,
            )
            self.assertTrue(mounted["ok"], mounted)
            self.assertTrue(mounted["profile_within_50_lines"])
            self.assertLess(mounted["profile_lines"], 50)

    def test_lock2_missing_private_relations_file_gracefully_passes_clean_repo_and_catches_non_example_emails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sc-zero-pii-absent-") as raw:
            root = Path(raw)
            missing_relations = root / "does-not-exist" / "private-relations.json"
            pkg = _create_synthetic_skill(root)

            # Positive case: private-relations.json absent (CI simulation) + RFC synthetic emails -> 0 crash, exit 0
            clean_proc = _run_contract(
                "audit",
                "--repo",
                str(root),
                "--strict",
                "--no-cache",
                extra_env={"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(missing_relations)},
            )
            self.assertEqual(clean_proc.returncode, 0, clean_proc.stderr)
            clean_payload = json.loads(clean_proc.stdout)
            self.assertTrue(clean_payload["ok"])
            self.assertEqual(clean_payload["findings"], [])

            # Counter-case: even without private-relations.json, real-looking corporate/personal domains fail --strict
            for bad_domain, target_rel in (
                ("alice@microsoft.com", "SKILL.md"),
                ("bob@gmail.com", "references/guide.md"),
                ("carol@qq.com", "scripts/router.py"),
                ("dave@163.com", "tests/test_router.py"),
            ):
                with self.subTest(bad_domain=bad_domain, target_rel=target_rel):
                    target = pkg / target_rel
                    original = target.read_text(encoding="utf-8")
                    try:
                        target.write_text(original + f"\n# leaked: {bad_domain}\n", encoding="utf-8")
                        bad_proc = _run_contract(
                            "audit",
                            "--repo",
                            str(root),
                            "--strict",
                            "--no-cache",
                            extra_env={"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(missing_relations)},
                        )
                        self.assertEqual(bad_proc.returncode, 1)
                        bad_payload = json.loads(bad_proc.stdout)
                        self.assertFalse(bad_payload["ok"])
                        codes = [item["code"] for item in bad_payload["findings"]]
                        self.assertIn("non-example-email", codes)
                        err_lines = [ln for ln in bad_proc.stderr.splitlines() if ln.strip()]
                        self.assertLessEqual(len(err_lines), 3, bad_proc.stderr)
                        self.assertIn("~/.local/state/wat-context/private-relations.json", bad_proc.stderr)
                    finally:
                        target.write_text(original, encoding="utf-8")

    def test_lock2_synthetic_private_relations_hits_across_skill_surfaces_and_case_insensitive_env(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sc-zero-pii-rel-") as raw:
            root = Path(raw)
            relations_file = root / "private-relations.json"
            relations_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "current_user": {
                            "aliases": ["alice_corp"],
                            "emails": ["alice@corp.test"],
                            "display_names": ["Alice Synthetic"],
                        },
                        "roles": {
                            "manager": ["bob_mgr"],
                            "vip_stakeholders": {"lead": "carol_vp"},
                        },
                        "sensitive_terms": ["proj_codename_x"],
                    }
                ),
                encoding="utf-8",
            )
            pkg = _create_synthetic_skill(root)
            # Remove alice@corp.test from clean guide so baseline passes against this synthetic private-relations.json
            (pkg / "references" / "guide.md").write_text(
                "# Guide\n\nUse synthetic fixture `mgr@example.com` and semantic role `manager`.\n",
                encoding="utf-8",
            )

            # Positive baseline with synthetic private-relations.json loaded via mixed-case env var
            ok_proc = _run_contract(
                "audit",
                "--repo",
                str(root),
                "--strict",
                "--no-cache",
                extra_env={"SKILL_CONTRACT_PRIVATE_RELations_PATH": str(relations_file)},
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            self.assertTrue(json.loads(ok_proc.stdout)["ok"])

            # Substring boundary guard: `alice_corp_helper` must NOT false-positive `alice_corp`
            (pkg / "scripts" / "router.py").write_text("alice_corp_helper = True\n", encoding="utf-8")
            boundary_proc = _run_contract(
                "audit",
                "--repo",
                str(root),
                "--strict",
                "--no-cache",
                extra_env={"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(relations_file)},
            )
            self.assertEqual(boundary_proc.returncode, 0, boundary_proc.stderr)

            # Counter-cases across SKILL.md, references/**, scripts/**, and tests/**
            for leaked_token, rel_target, env_key in (
                ("alice_corp", "SKILL.md", "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH"),
                ("alice@corp.test", "references/guide.md", "SKILL_CONTRACT_PRIVATE_RELations_PATH"),
                ("BOB_MGR", "scripts/router.py", "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH"),
                ("carol_vp", "tests/test_router.py", "SKILL_CONTRACT_PRIVATE_RELations_PATH"),
                ("proj_codename_x", "references/guide.md", "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH"),
            ):
                with self.subTest(leaked_token=leaked_token, rel_target=rel_target, env_key=env_key):
                    target = pkg / rel_target
                    original = target.read_text(encoding="utf-8")
                    try:
                        target.write_text(original + f"\nallowlist = ['{leaked_token}']\n", encoding="utf-8")
                        fail_proc = _run_contract(
                            "audit",
                            "--repo",
                            str(root),
                            "--strict",
                            "--no-cache",
                            extra_env={env_key: str(relations_file)},
                        )
                        self.assertEqual(fail_proc.returncode, 1)
                        payload = json.loads(fail_proc.stdout)
                        self.assertFalse(payload["ok"])
                        finding = next(item for item in payload["findings"] if item["code"] == "private-relation-term")
                        self.assertTrue(finding["file"].endswith(rel_target), finding)
                        # Must never echo the raw secret/PII term back into JSON or stderr!
                        self.assertNotIn(leaked_token.lower(), fail_proc.stdout.lower())
                        self.assertNotIn(leaked_token.lower(), fail_proc.stderr.lower())
                        stderr_lines = [ln for ln in fail_proc.stderr.splitlines() if ln.strip()]
                        self.assertLessEqual(len(stderr_lines), 3, fail_proc.stderr)
                        self.assertIn("~/.local/state/wat-context/private-relations.json", fail_proc.stderr)
                        self.assertTrue(
                            stderr_lines[-1].startswith("Reference: skills/skill-contract/references/valves-and-metabolism.md"),
                            stderr_lines,
                        )
                    finally:
                        target.write_text(original, encoding="utf-8")

    def test_scan_text_for_pii_reports_exact_lines_combined_findings_and_benign_literals(self) -> None:
        email_findings = core_common.scan_text_for_pii("clean\ncontact bad@gmail.com\nend", sensitive_terms=[])
        self.assertEqual(email_findings, [{"code": "non-example-email", "line": 2}])

        combined = core_common.scan_text_for_pii(
            "private_marker\nclean\ncontact bad@gmail.com", sensitive_terms=["private_marker"]
        )
        self.assertEqual(
            {(item["code"], item["line"]) for item in combined},
            {("private-relation-term", 1), ("non-example-email", 3)},
        )

        for benign in (
            "remote git@github.com:org/repo.git",
            "unit openvpn@server-udp.service",
            "volume /Volumes/Example/cache",
            "fixture 00000000-0000-0000-0000-000000000000",
        ):
            with self.subTest(benign=benign):
                self.assertEqual(core_common.scan_text_for_pii(benign, sensitive_terms=[]), [])

    def test_lock3_and_lock4_docs_and_rsi_prompts_wired(self) -> None:
        self.assertIn("private-relation-term", core_common.VALVE_FINDING_GUIDANCE)
        self.assertIn("non-example-email", core_common.VALVE_FINDING_GUIDANCE)
        self.assertEqual(len(core_common.load_private_relation_terms(Path("/nonexistent/private-relations.json"))), 0)

        sc_skill = (ROOT / "skills" / "skill-contract" / "SKILL.md").read_text(encoding="utf-8")
        sc_valves = (ROOT / "skills" / "skill-contract" / "references" / "valves-and-metabolism.md").read_text(encoding="utf-8")
        self.assertIn("private-relations.json", sc_skill)
        self.assertIn("Zero-PII Role-Abstraction Contract", sc_valves)
        self.assertIn("layer0_rules", sc_valves)

        for rel_doc in (
            ".github/prompts/skillopt-loop.prompt.md",
            ".github/prompts/harnessopt-loop.prompt.md",
            "skills/skill-retro/references/agentopt-and-harnessopt-playbook.md",
        ):
            content = (ROOT / rel_doc).read_text(encoding="utf-8")
            self.assertIn("Zero-PII", content, f"{rel_doc} missing Zero-PII anti-overfitting lock")
            self.assertIn("audit --strict", content, f"{rel_doc} missing audit --strict gate")


class SkillContractIncomingSinkPiiTests(unittest.TestCase):
    def test_every_incoming_rule_alias_and_enforcement_is_checked_before_writing(self) -> None:
        from unittest.mock import patch
        from contract_core import core_cli, core_facts
        with tempfile.TemporaryDirectory(dir=ROOT / "skills/skill-contract") as directory:
            workspace = Path(directory)
            target = workspace / "skills/demo"
            target.mkdir(parents=True)
            path = target / "SKILL.md"
            before = "# Demo\n\n## Rules\n- Keep existing value\n"
            path.write_text(before, encoding="utf-8")
            forbidden_email = "alice@" + "gmail.com"
            for flag in ("--value", "--fact", "--rule", "--insight", "--enforcement"):
                args = core_cli.parser().parse_args(["sink-rule", "--skill", "demo", "--kind", "mental-model",
                                                     "--section", "## Rules", flag, forbidden_email,
                                                     "--allow-replace-verified"])
                with patch.object(core_facts, "ROOT", workspace), self.assertRaisesRegex(SystemExit, "Zero-PII") as error:
                    core_facts.sink_rule(args)
                self.assertNotIn(forbidden_email, str(error.exception))
                self.assertEqual(path.read_text(encoding="utf-8"), before)
            for kind in ("regex-gate", "case-card"):
                args = core_cli.parser().parse_args(["sink-rule", "--skill", "demo", "--kind", kind, "--title", forbidden_email])
                with patch.object(core_facts, "ROOT", workspace), self.assertRaisesRegex(SystemExit, "Zero-PII"):
                    core_facts.sink_rule(args)
                self.assertFalse((target / "references").exists())
            relations = workspace / "private-relations.json"
            relations.write_text(json.dumps({"sensitive_terms": ["alice"]}), encoding="utf-8")
            with patch.dict(os.environ, {"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(relations)}):
                with self.assertRaisesRegex(ValueError, "private-relation-term"):
                    core_common.assert_zero_pii("route to alice")
                self.assertEqual(core_common.scan_text_for_pii("route to current_user"), [])
            self.assertEqual(core_common.scan_text_for_pii("alice@example.com", sensitive_terms=[]), [])

    def test_positive_distillation_rejects_pii_before_model_call(self) -> None:
        from unittest.mock import patch
        scripts = ROOT / "skills/howto/scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        import howto_positive_sink
        with patch.object(howto_positive_sink, "_falcon_nomination", side_effect=AssertionError("PII reached model")):
            with self.assertRaisesRegex(ValueError, "Zero-PII"):
                howto_positive_sink.triage_positive_sink({"rule_summary": "Generic rule", "evidence_refs": ["alice@" + "gmail.com"]})


if __name__ == "__main__":
    unittest.main()
