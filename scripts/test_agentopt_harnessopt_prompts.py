#!/usr/bin/env python3
"""Contract and diff-guard tests for AgentOpt (`skillopt-sleep`) and HarnessOpt dual-loop prompts."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import sys
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = REPO_ROOT / ".github" / "prompts"
SKILLOPT_PROMPT = PROMPTS_DIR / "skillopt-loop.prompt.md"
HARNESSOPT_PROMPT = PROMPTS_DIR / "harnessopt-loop.prompt.md"
SKILL_RETRO_DIR = REPO_ROOT / "skills" / "skill-retro"
SKILL_RETRO_MD = SKILL_RETRO_DIR / "SKILL.md"
SKILL_RETRO_PLUGIN = SKILL_RETRO_DIR / ".claude-plugin" / "plugin.json"
PLAYBOOK_MD = SKILL_RETRO_DIR / "references" / "agentopt-and-harnessopt-playbook.md"

FENCED_CODE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def _parse_prompt_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise AssertionError(f"{path}: missing opening YAML frontmatter '---'")
    end_idx = next((idx for idx in range(1, len(lines)) if lines[idx].strip() == "---"), None)
    if end_idx is None:
        raise AssertionError(f"{path}: missing closing YAML frontmatter '---'")
    fields: dict[str, object] = {}
    for raw in lines[1:end_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw:
            raise AssertionError(f"{path}: invalid frontmatter line {raw!r}")
        key, val = raw.split(":", 1)
        val_str = val.strip()
        if val_str.startswith("[") and val_str.endswith("]"):
            fields[key.strip()] = ast.literal_eval(val_str)
        else:
            fields[key.strip()] = val_str.strip("\"'")
    body = "\n".join(lines[end_idx + 1 :])
    return fields, body


def _iter_markdown_links(markdown_text: str) -> list[str]:
    without_fences = FENCED_CODE_RE.sub("", markdown_text)
    without_inline = INLINE_CODE_RE.sub("", without_fences)
    return [m.group(1).strip() for m in MARKDOWN_LINK_RE.finditer(without_inline)]


def _extract_shell_var(text: str, var_name: str) -> list[str]:
    pattern = re.compile(rf'^\s*{re.escape(var_name)}="([^"]+)"\s*$', re.MULTILINE)
    return [m.group(1) for m in pattern.finditer(text)]


class AgentOptHarnessOptPromptTests(unittest.TestCase):
    """Verify `.github/prompts/{skillopt-loop,harnessopt-loop}.prompt.md` and `skill-retro` L1 playbook."""

    def test_prompt_frontmatter_inputs_and_cross_links_valid(self) -> None:
        self.assertTrue(SKILLOPT_PROMPT.is_file(), "Missing .github/prompts/skillopt-loop.prompt.md")
        self.assertTrue(HARNESSOPT_PROMPT.is_file(), "Missing .github/prompts/harnessopt-loop.prompt.md")

        so_meta, so_body = _parse_prompt_frontmatter(SKILLOPT_PROMPT)
        ho_meta, ho_body = _parse_prompt_frontmatter(HARNESSOPT_PROMPT)

        for label, meta, expected_hint in (
            ("skillopt-loop", so_meta, "skill=<name> rounds=3"),
            ("harnessopt-loop", ho_meta, "skill=<name> rounds=2"),
        ):
            with self.subTest(prompt=label):
                desc = str(meta.get("description") or "")
                self.assertTrue(desc, f"{label}: empty description")
                self.assertLessEqual(len(desc), 320, f"{label}: description exceeds 320 chars")
                self.assertEqual(meta.get("agent"), "agent")
                self.assertEqual(meta.get("argument-hint"), expected_hint)
                self.assertEqual(meta.get("tools"), ["codebase", "editFiles", "runCommands"])

        self.assertIn("${input:skill}", so_body)
        self.assertIn("${input:rounds:3}", so_body)
        self.assertIn("${input:skill}", ho_body)
        self.assertIn("${input:rounds:2}", ho_body)

        for prompt_path in (SKILLOPT_PROMPT, HARNESSOPT_PROMPT):
            for raw_target in _iter_markdown_links(prompt_path.read_text(encoding="utf-8")):
                target = raw_target.split()[0]
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                rel_part = target.split("#", 1)[0]
                if not rel_part:
                    continue
                resolved = (prompt_path.parent / rel_part).resolve()
                self.assertTrue(resolved.is_relative_to(REPO_ROOT), f"{prompt_path}: link {target!r} escapes repo")
                self.assertTrue(resolved.exists(), f"{prompt_path}: broken link {target!r}")

    def test_allowlist_denylist_disjointness_and_hard_diff_guard_regexes(self) -> None:
        so_text = SKILLOPT_PROMPT.read_text(encoding="utf-8")
        ho_text = HARNESSOPT_PROMPT.read_text(encoding="utf-8")

        so_allowed_raw = _extract_shell_var(so_text, "ALLOWED_RE")
        so_deny_raw = _extract_shell_var(so_text, "DENY_RE")
        self.assertEqual(len(so_allowed_raw), 1)
        self.assertEqual(len(so_deny_raw), 1)

        ho_allowed_raw = _extract_shell_var(ho_text, "ALLOWED_RE")
        ho_deny_raw = _extract_shell_var(ho_text, "DENY_RE")
        self.assertEqual(len(ho_allowed_raw), 1)
        self.assertEqual(len(ho_deny_raw), 2, "Expected skill-contract branch + default branch DENY_RE")

        def eval_skillopt_guard(skill: str, candidate_path: str) -> bool:
            allowed_re = re.compile(so_allowed_raw[0].replace("${SKILL}", re.escape(skill)))
            deny_re = re.compile(so_deny_raw[0].replace("${SKILL}", re.escape(skill)))
            return bool(allowed_re.search(candidate_path)) and not bool(deny_re.search(candidate_path))

        def eval_harnessopt_guard(skill: str, candidate_path: str) -> bool:
            skill_us = skill.replace("-", "_")
            allowed_pat = (
                ho_allowed_raw[0]
                .replace("${SKILL}", re.escape(skill))
                .replace("${SKILL_US}", re.escape(skill_us))
            )
            deny_pat = ho_deny_raw[0] if skill == "skill-contract" else ho_deny_raw[1]
            return bool(re.search(allowed_pat, candidate_path)) and not bool(re.search(deny_pat, candidate_path))

        # Positive allowlist cases for /skillopt-loop
        for valid_prose in (
            "skills/demo-skill/SKILL.md",
            "skills/demo-skill/references/playbook.md",
        ):
            self.assertTrue(eval_skillopt_guard("demo-skill", valid_prose), f"Expected allowed in skillopt: {valid_prose}")
            self.assertFalse(eval_harnessopt_guard("demo-skill", valid_prose), f"Expected denied in harnessopt: {valid_prose}")

        # Counter-cases for /skillopt-loop (eval-cases.json, scripts/**, skill-contract/**, other skills)
        for denied_prose in (
            "skills/demo-skill/references/eval-cases.json",
            "skills/demo-skill/references/uptake_map.json",
            "skills/demo-skill/scripts/runner.py",
            "skills/skill-contract/SKILL.md",
            "skills/skill-contract/scripts/skill_contract.py",
            "skills/other-skill/SKILL.md",
            "scripts/test_demo_skill.py",
        ):
            self.assertFalse(eval_skillopt_guard("demo-skill", denied_prose), f"Must reject in skillopt: {denied_prose}")

        # Positive allowlist cases for /harnessopt-loop
        for valid_code in (
            "skills/demo-skill/scripts/runner.py",
            "skills/demo-skill/scripts/demo_core/parser.py",
            "skills/demo-skill/tests/test_runner.py",
            "scripts/test_demo-skill.py",
            "scripts/test_demo_skill_locks.py",
            "tests/test_demo_skill.py",
        ):
            self.assertTrue(eval_harnessopt_guard("demo-skill", valid_code), f"Expected allowed in harnessopt: {valid_code}")
            self.assertFalse(eval_skillopt_guard("demo-skill", valid_code), f"Expected denied in skillopt: {valid_code}")

        # Counter-cases for /harnessopt-loop on normal skill vs skill-contract
        self.assertFalse(eval_harnessopt_guard("demo-skill", "skills/skill-contract/scripts/skill_contract.py"))
        self.assertTrue(eval_harnessopt_guard("skill-contract", "skills/skill-contract/scripts/skill_contract.py"))
        self.assertTrue(eval_harnessopt_guard("skill-contract", "scripts/test_skill_contract_retro_locks.py"))
        self.assertFalse(eval_harnessopt_guard("skill-contract", "skills/skill-contract/SKILL.md"))
        self.assertFalse(eval_harnessopt_guard("skill-contract", "skills/skill-contract/references/eval-cases.json"))

        # Both prompts must enforce git reset --hard rollback and local scratch-tag cleanup
        for text, tag_prefix in ((so_text, "skill-opt/"), (ho_text, "harness-opt/")):
            self.assertIn("git reset --hard", text)
            self.assertIn(tag_prefix, text)
            self.assertIn("git tag -d", text)

    def test_embodiskill_anti_castration_and_round0_briefing_gates(self) -> None:
        so_text = SKILLOPT_PROMPT.read_text(encoding="utf-8")
        ho_text = HARNESSOPT_PROMPT.read_text(encoding="utf-8")

        # EmbodiSkill SKILL_DEFECT vs EXECUTION_LAPSE discrimination contract in /skillopt-loop
        for required_token in (
            "SKILL_DEFECT",
            "EXECUTION_LAPSE",
            "do NOT delete or rewrite existing body rules",
            "python3 skills/skill-contract/scripts/skill_contract.py audit --skill",
            "python3 skills/skill-contract/scripts/skill_contract.py eval --skill",
            "python3 skills/skill-contract/scripts/skill_contract.py uptake-eval --skill",
            "--strict",
            "./scripts/verify",
        ):
            self.assertIn(required_token, so_text)

        # Round-0 User Briefing Gate + <=3 decisions + Owner approval pause in /harnessopt-loop
        for required_token in (
            "Round 0",
            "3–5 concrete script/harness defects",
            "<=3",
            "DECISION 1",
            "DECISION 2",
            "DECISION 3",
            "approve | approve with edits | skip <decision> | redesign | abort",
            "/skillopt-loop",
            "./scripts/verify",
            "python3 skills/skill-contract/scripts/skill_contract.py audit --strict",
        ):
            self.assertIn(required_token, ho_text)

        # Verify zero CLI subcommand/flag drift inside BOTH .github/prompts/*.prompt.md files
        sr_scripts = str(SKILL_RETRO_DIR / "scripts")
        if sr_scripts not in sys.path:
            sys.path.insert(0, sr_scripts)
        from skill_retro_core.reality_check import _extract_script_ast_cli_contract

        inv_re = re.compile(
            r"skills/(?P<skill>[A-Za-z0-9_-]+)/scripts/(?P<script>[A-Za-z0-9_./-]+\.py)(?P<tail>[^\n`\"|;&]*)"
        )
        for prompt_path in (SKILLOPT_PROMPT, HARNESSOPT_PROMPT):
            content = prompt_path.read_text(encoding="utf-8")
            matches = list(inv_re.finditer(content))
            self.assertGreaterEqual(len(matches), 2, f"Expected skill CLI invocations in {prompt_path.name}")
            for match in matches:
                target_skill = match.group("skill")
                script_rel = match.group("script")
                tail = re.sub(r"\$\{[^}]+\}|<[^>]+>", "placeholder", match.group("tail"))
                if any(ch in target_skill or ch in script_rel for ch in ("$", "<", ">", "*")):
                    continue
                script_path = REPO_ROOT / "skills" / target_skill / "scripts" / script_rel
                self.assertTrue(script_path.is_file(), f"{prompt_path.name}: missing script {script_path}")
                contract = _extract_script_ast_cli_contract(script_path)
                self.assertIsNotNone(contract)
                assert contract is not None
                tokens = tail.strip().split()
                if tokens and contract["has_subparsers"] and not tokens[0].startswith("-"):
                    self.assertIn(
                        tokens[0],
                        contract["subcommands"],
                        f"{prompt_path.name}: unknown subcommand {tokens[0]!r} for {script_path.name}",
                    )
                for flag_match in re.finditer(r"(?<![A-Za-z0-9_-])(--[A-Za-z0-9][A-Za-z0-9_-]*)", tail):
                    flag = flag_match.group(1)
                    self.assertIn(
                        flag,
                        contract["flags"],
                        f"{prompt_path.name}: unknown flag {flag!r} for {script_path.name}",
                    )

    def test_l1_playbook_budgets_wiring_and_s2_internal_reality_check(self) -> None:
        self.assertTrue(PLAYBOOK_MD.is_file(), "Missing skills/skill-retro/references/agentopt-and-harnessopt-playbook.md")
        pb_text = PLAYBOOK_MD.read_text(encoding="utf-8")
        pb_lines = pb_text.splitlines()
        self.assertLessEqual(len(pb_lines), 140, f"Playbook exceeds 140-line cap ({len(pb_lines)} lines)")
        self.assertLess(PLAYBOOK_MD.stat().st_size, 12 * 1024, "Playbook must stay below 12KB soft byte cap")

        for block in FENCED_CODE_RE.findall(pb_text):
            self.assertLessEqual(len(block.splitlines()), 25, "Fenced code block in L1 playbook exceeds 25 lines")

        for required_doc_item in (
            "~/.local/bin/skillopt-sleep",
            "harvest",
            "dry-run",
            "run",
            "status",
            "adopt",
            "evalkit",
            "--scope all|invoked",
            "copilot_cli",
            "--pi-home",
            "gate_no_regression",
            "gate_edit_ablation",
            "multi_skill_fanout",
            "SKILLOPT_SLEEP_NEG_FEEDBACK",
            "SKILLOPT_SLEEP_POS_FEEDBACK",
            "agent/sessions",
            "/skillopt-loop",
            "/harnessopt-loop",
        ):
            self.assertIn(required_doc_item, pb_text)

        for raw_target in _iter_markdown_links(pb_text):
            target = raw_target.split()[0].split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (PLAYBOOK_MD.parent / target).resolve()
            self.assertTrue(resolved.is_relative_to(REPO_ROOT))
            self.assertTrue(resolved.exists(), f"Broken relative link in playbook: {raw_target!r}")

        # Verify L0 SKILL.md 1-row pointer + <=12,288 byte budget
        skill_md_bytes = SKILL_RETRO_MD.stat().st_size
        self.assertLessEqual(
            skill_md_bytes,
            12 * 1024,
            f"skills/skill-retro/SKILL.md ({skill_md_bytes} bytes) exceeds 12,288-byte budget",
        )
        skill_md_text = SKILL_RETRO_MD.read_text(encoding="utf-8")
        self.assertIn("references/agentopt-and-harnessopt-playbook.md", skill_md_text)

        manifest = json.loads(SKILL_RETRO_PLUGIN.read_text(encoding="utf-8"))
        self.assertRegex(str(manifest.get("version") or ""), r"^\d+\.\d+\.\d+$")

        sr_scripts = str(SKILL_RETRO_DIR / "scripts")
        if sr_scripts not in sys.path:
            sys.path.insert(0, sr_scripts)
        from skill_retro_core.reality_check import internal_reality_check

        reality = internal_reality_check(SKILL_RETRO_DIR)
        self.assertTrue(reality["ok"], f"S2 internal_reality_check failed: {reality}")
        self.assertEqual(reality["internal_doc_cli_drift_count"], 0, reality["internal_doc_cli_drift"])
        self.assertEqual(reality["internal_broken_refs_count"], 0, reality["internal_broken_refs"])
        self.assertEqual(reality["soft_quality_advisories_count"], 0, reality["soft_quality_advisories"])

    def test_public_repo_hygiene_zero_personal_paths_or_internal_urls(self) -> None:
        # Build forbidden markers dynamically so this test file itself stays 100% free of literal personal prefixes.
        forbidden_checks: tuple[tuple[str, re.Pattern[str]], ...] = (
            ("macos_personal_home", re.compile("/" + "Users" + "/")),
            ("linux_personal_home", re.compile("/" + "home" + "/" + "lee" + r"\b")),
            ("personal_hostname", re.compile("leedeMac" + "-" + "Mini", re.IGNORECASE)),
            ("internal_ms_url", re.compile(r"https?://[^\s)\"']*\.(?:corp|internal|sharepoint)\.microsoft\.com", re.IGNORECASE)),
            ("raw_session_uuid_dump", re.compile(r"session-state/[0-9a-f]{8}-[0-9a-f]{4}-", re.IGNORECASE)),
        )
        owned_files = (
            SKILLOPT_PROMPT,
            HARNESSOPT_PROMPT,
            PLAYBOOK_MD,
            SKILL_RETRO_MD,
            SKILL_RETRO_PLUGIN,
            Path(__file__).resolve(),
        )
        violations: list[str] = []
        for fpath in owned_files:
            content = fpath.read_text(encoding="utf-8")
            rel = fpath.relative_to(REPO_ROOT)
            for label, pat in forbidden_checks:
                hit = pat.search(content)
                if hit is not None:
                    violations.append(f"{rel}: {label} matched {hit.group(0)!r}")
        self.assertEqual(violations, [], "Public hygiene violation(s):\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
