#!/usr/bin/env python3
"""Contract and diff-guard tests for AgentOpt (`skillopt-sleep`) and HarnessOpt dual-loop prompts."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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


def _extract_fenced_bash_block(text: str, needle: str) -> str:
    matches = [
        m.group(1)
        for m in re.finditer(r"```bash\n(.*?)```", text, re.DOTALL)
        if needle in m.group(1)
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected exactly 1 bash block containing {needle!r}, found {len(matches)}")
    return matches[0]


def _clean_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if extra:
        env.update(extra)
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        env=_clean_git_env(),
        capture_output=True,
        text=True,
        check=True,
    )


def _init_demo_repo(repo: Path, skill: str = "demo-skill") -> None:
    _git(repo, "init", "-q")
    for rel, content in (
        (f"skills/{skill}/SKILL.md", f"---\nname: {skill}\ndescription: Demo\n---\n# {skill}\n"),
        (f"skills/{skill}/references/eval-cases.json", '{"active_cases": []}\n'),
        (f"skills/{skill}/scripts/original.py", "VALUE = 1\n"),
        ("skills/skill-contract/SKILL.md", "---\nname: skill-contract\ndescription: Contract\n---\n"),
    ):
        fpath = repo / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "baseline")
    _git(repo, "tag", f"skill-opt/{skill}/baseline")
    _git(repo, "tag", f"skill-opt/{skill}/round-0-best")
    _git(repo, "tag", f"skill-opt/{skill}/round-1-before")
    _git(repo, "tag", f"harness-opt/{skill}/baseline")
    _git(repo, "tag", f"harness-opt/{skill}/round-0-best")
    _git(repo, "tag", f"harness-opt/{skill}/round-1-before")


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
        def cli_surface(script_path: Path, command: str | None = None) -> str:
            argv = [sys.executable, str(script_path)]
            if command:
                argv.append(command)
            argv.append("--help")
            result = subprocess.run(
                argv,
                cwd=REPO_ROOT, capture_output=True, text=True, check=False,
            )
            self.assertIn(result.returncode, (0, 2), f"{script_path}: {result.stderr}")
            return result.stdout + result.stderr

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
                tokens = tail.strip().split()
                surface = cli_surface(script_path, tokens[0] if tokens and not tokens[0].startswith("-") else None)
                self.assertTrue(surface.strip(), f"{script_path}: empty --help surface")
                if tokens and not tokens[0].startswith("-"):
                    self.assertIn(
                        tokens[0],
                        surface,
                        f"{prompt_path.name}: unknown subcommand {tokens[0]!r} for {script_path.name}",
                    )
                for flag_match in re.finditer(r"(?<![A-Za-z0-9_-])(--[A-Za-z0-9][A-Za-z0-9_-]*)", tail):
                    flag = flag_match.group(1)
                    self.assertIn(
                        flag,
                        surface,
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
        for prompt_path in (SKILLOPT_PROMPT, HARNESSOPT_PROMPT):
            for block in FENCED_CODE_RE.findall(prompt_path.read_text(encoding="utf-8")):
                self.assertLessEqual(
                    len(block.splitlines()),
                    25,
                    f"Fenced code block in {prompt_path.name} exceeds 25 lines",
                )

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
            13 * 1024,
            f"skills/skill-retro/SKILL.md ({skill_md_bytes} bytes) exceeds 13,312-byte budget",
        )
        skill_md_text = SKILL_RETRO_MD.read_text(encoding="utf-8")
        self.assertIn("references/agentopt-and-harnessopt-playbook.md", skill_md_text)

        manifest = json.loads(SKILL_RETRO_PLUGIN.read_text(encoding="utf-8"))
        self.assertRegex(str(manifest.get("version") or ""), r"^\d+\.\d+\.\d+$")

        contract = REPO_ROOT / "skills/skill-contract/scripts/skill_contract.py"
        reality_proc = subprocess.run(
            [sys.executable, str(contract), "audit", "--skill", "skill-retro", "--strict", "--json"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(reality_proc.returncode, 0, reality_proc.stdout + reality_proc.stderr)
        reality = json.loads(reality_proc.stdout)
        self.assertIsInstance(reality, dict)
        self.assertNotIn("internal_doc_cli_drift", json.dumps(reality))
        self.assertNotIn("internal_broken_refs", json.dumps(reality))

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

    def test_executable_hard_diff_guard_blocks_git_mv_renames_and_cleans_untracked(self) -> None:
        so_guard = _extract_fenced_bash_block(SKILLOPT_PROMPT.read_text(encoding="utf-8"), "HARD DIFF GUARD REJECT")
        ho_guard = _extract_fenced_bash_block(HARNESSOPT_PROMPT.read_text(encoding="utf-8"), "HARD DIFF GUARD REJECT")
        self.assertIn("--no-renames", so_guard)
        self.assertIn("--no-renames", ho_guard)

        # (a) SkillOpt counter-case: `git mv` from denylisted scripts/original.py -> allowlisted references/moved.md
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            _git(repo, "mv", "skills/demo-skill/scripts/original.py", "skills/demo-skill/references/moved.md")
            (repo / "stray_root_note.txt").write_text("untracked noise\n", encoding="utf-8")

            proc = subprocess.run(
                ["bash", "-c", so_guard],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, "SkillOpt guard must exit non-zero on denylist rename")
            self.assertIn("HARD DIFF GUARD REJECT", proc.stderr)
            self.assertTrue((repo / "skills/demo-skill/scripts/original.py").is_file(), "Denylisted script must be restored")
            self.assertFalse((repo / "skills/demo-skill/references/moved.md").exists(), "Renamed target must be removed")
            self.assertFalse((repo / "stray_root_note.txt").exists(), "Untracked root file must be cleaned")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            # SkillOpt positive twin: editing SKILL.md + adding a new references/*.md drawer passes
            (repo / "skills/demo-skill/SKILL.md").write_text("---\nname: demo-skill\ndescription: Updated\n---\n", encoding="utf-8")
            (repo / "skills/demo-skill/references/guide.md").write_text("# Guide\n", encoding="utf-8")
            ok_proc = subprocess.run(
                ["bash", "-c", so_guard],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            self.assertTrue((repo / "skills/demo-skill/references/guide.md").is_file())

        # (b) HarnessOpt counter-case: `git mv` from denylisted SKILL.md -> allowlisted scripts/moved.py + Round-0 baseline tag
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            _git(repo, "mv", "skills/demo-skill/SKILL.md", "skills/demo-skill/scripts/moved.py")

            proc = subprocess.run(
                ["bash", "-c", ho_guard],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, "HarnessOpt guard must exit non-zero on SKILL.md rename")
            self.assertIn("HARD DIFF GUARD REJECT", proc.stderr)
            self.assertTrue((repo / "skills/demo-skill/SKILL.md").is_file(), "SKILL.md must be restored")
            self.assertFalse((repo / "skills/demo-skill/scripts/moved.py").exists(), "Moved script must be removed")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            # Round-0 (`r=0`) fallback when `round-0-before` tag does NOT exist -> rolls back to `baseline`
            (repo / "skills/demo-skill/SKILL.md").write_text("mutated prose\n", encoding="utf-8")
            (repo / "skills/demo-skill/references/untracked.md").write_text("bad prose\n", encoding="utf-8")
            r0_proc = subprocess.run(
                ["bash", "-c", ho_guard],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "0"}),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r0_proc.returncode, 0)
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            # HarnessOpt positive twin: allowlist script + unit test pass cleanly
            (repo / "skills/demo-skill/scripts/original.py").write_text("VALUE = 2\n", encoding="utf-8")
            (repo / "scripts").mkdir(exist_ok=True)
            (repo / "scripts/test_demo_skill.py").write_text("pass\n", encoding="utf-8")
            ok_proc = subprocess.run(
                ["bash", "-c", ho_guard],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            self.assertTrue((repo / "scripts/test_demo_skill.py").is_file())

    def test_executable_rollback_and_best_restore_remove_untracked_candidates(self) -> None:
        so_text = SKILLOPT_PROMPT.read_text(encoding="utf-8")
        ho_text = HARNESSOPT_PROMPT.read_text(encoding="utf-8")

        so_rollback = _extract_fenced_bash_block(so_text, 'git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd')
        so_accept = _extract_fenced_bash_block(so_text, 'git commit -m "skill-opt(${SKILL})').replace(
            "<defect summary>", "add guide"
        )
        so_best_restore = _extract_fenced_bash_block(so_text, 'git reset --hard "${BEST_TAG}" && git clean -fd')

        ho_rollback = _extract_fenced_bash_block(ho_text, 'git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd')
        ho_best_restore = _extract_fenced_bash_block(ho_text, 'git reset --hard "${BEST_TAG}" && git clean -fd')

        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            (repo / "scripts").mkdir(exist_ok=True)
            verify_stub = repo / "scripts/verify"
            verify_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            verify_stub.chmod(0o755)
            _git(repo, "add", "scripts/verify")
            _git(repo, "commit", "-q", "-m", "add verify stub")
            _git(repo, "tag", "-f", "skill-opt/demo-skill/round-0-best")
            _git(repo, "tag", "-f", "skill-opt/demo-skill/round-1-before")

            # Reject/flat rollback must delete newly created allowed untracked drawer `new.md`
            new_md = repo / "skills/demo-skill/references/new.md"
            new_md.write_text("# Rejected candidate drawer\n", encoding="utf-8")
            (repo / "skills/demo-skill/SKILL.md").write_text("rejected edit\n", encoding="utf-8")

            rb_proc = subprocess.run(
                ["bash", "-e", "-c", so_rollback],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(rb_proc.returncode, 0, rb_proc.stderr)
            self.assertFalse(new_md.exists(), "Rejected untracked .md drawer must be removed on rollback")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            # Subsequent accept round stages ONLY verified CHANGED_FILES (never resurrected rejected files)
            accepted_md = repo / "skills/demo-skill/references/accepted.md"
            accepted_md.write_text("# Accepted drawer\n", encoding="utf-8")
            acc_proc = subprocess.run(
                ["bash", "-e", "-c", so_accept],
                cwd=repo,
                env=_clean_git_env(
                    {
                        "SKILL": "demo-skill",
                        "r": "2",
                        "CHANGED_FILES": "skills/demo-skill/references/accepted.md",
                        "GIT_AUTHOR_NAME": "Test",
                        "GIT_AUTHOR_EMAIL": "test@example.com",
                        "GIT_COMMITTER_NAME": "Test",
                        "GIT_COMMITTER_EMAIL": "test@example.com",
                    }
                ),
                capture_output=True,
                text=True,
            )
            self.assertEqual(acc_proc.returncode, 0, acc_proc.stderr)
            self.assertTrue(accepted_md.is_file())
            self.assertFalse(new_md.exists())

            # Final BEST_TAG restore also cleans any leftover untracked candidate file
            leftover_md = repo / "skills/demo-skill/references/leftover.md"
            leftover_md.write_text("# Leftover\n", encoding="utf-8")
            best_proc = subprocess.run(
                ["bash", "-e", "-c", so_best_restore],
                cwd=repo,
                env=_clean_git_env({"BEST_TAG": "skill-opt/demo-skill/round-0-best"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(best_proc.returncode, 0, best_proc.stderr)
            self.assertFalse(leftover_md.exists())
            self.assertFalse(accepted_md.exists())
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            (repo / "scripts").mkdir(exist_ok=True)
            verify_stub = repo / "scripts/verify"
            verify_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            verify_stub.chmod(0o755)
            contract_stub = repo / "skills/skill-contract/scripts/skill_contract.py"
            contract_stub.parent.mkdir(parents=True, exist_ok=True)
            contract_stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-q", "-m", "add stubs")
            _git(repo, "tag", "-f", "harness-opt/demo-skill/round-0-best")
            _git(repo, "tag", "-f", "harness-opt/demo-skill/round-1-before")

            new_py = repo / "skills/demo-skill/scripts/new.py"
            new_test = repo / "scripts/test_demo_skill_new.py"
            new_py.write_text("X = 1\n", encoding="utf-8")
            new_test.write_text("pass\n", encoding="utf-8")

            rb_proc = subprocess.run(
                ["bash", "-e", "-c", ho_rollback],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill", "r": "1"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(rb_proc.returncode, 0, rb_proc.stderr)
            self.assertFalse(new_py.exists(), "Rejected untracked script must be removed on rollback")
            self.assertFalse(new_test.exists(), "Rejected untracked test must be removed on rollback")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

            leftover_py = repo / "skills/demo-skill/scripts/leftover.py"
            leftover_py.write_text("Y = 2\n", encoding="utf-8")
            best_proc = subprocess.run(
                ["bash", "-e", "-c", ho_best_restore],
                cwd=repo,
                env=_clean_git_env({"BEST_TAG": "harness-opt/demo-skill/round-0-best"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(best_proc.returncode, 0, best_proc.stderr)
            self.assertFalse(leftover_py.exists())
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

    def test_executable_harnessopt_smoke_gate_propagates_first_failure(self) -> None:
        smoke_block = _extract_fenced_bash_block(HARNESSOPT_PROMPT.read_text(encoding="utf-8"), "SMOKE_RC=0")

        # (a) F3 counter-case: failing `scripts/test_demo_skill_fail.py` followed by passing `skills/demo-skill/tests/test_pass.py`
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            (repo / "scripts").mkdir(parents=True)
            (repo / "skills/demo-skill/tests").mkdir(parents=True)
            sentinel = repo / "second_suite_ran.marker"
            (repo / "scripts/test_demo_skill_fail.py").write_text(
                "import unittest\n"
                "class FailTest(unittest.TestCase):\n"
                "    def test_boom(self):\n"
                "        self.fail('smoke failure in first file')\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n",
                encoding="utf-8",
            )
            (repo / "skills/demo-skill/tests/test_pass.py").write_text(
                "import pathlib, unittest\n"
                "class PassTest(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                f"        pathlib.Path({str(sentinel)!r}).write_text('ran', encoding='utf-8')\n"
                "        self.assertTrue(True)\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", "-c", smoke_block],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill"}),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, "Smoke gate must exit non-zero when an earlier test file fails")
            self.assertFalse(sentinel.exists(), "Smoke gate must fail fast on the first failing test file")

        # (b) Reverse order: first passes, second fails -> still exits non-zero
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            (repo / "scripts").mkdir(parents=True)
            (repo / "skills/demo-skill/tests").mkdir(parents=True)
            (repo / "scripts/test_demo_skill_pass.py").write_text(
                "import unittest\n"
                "class PassFirst(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            (repo / "skills/demo-skill/tests/test_fail_second.py").write_text(
                "import unittest\n"
                "class FailSecond(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                ["bash", "-c", smoke_block],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo-skill"}),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)

        # (c) Single-word skill (`SKILL == SKILL_US`) runs passing test once and zero-test skill exits 0
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            (repo / "scripts").mkdir(parents=True)
            counter_file = repo / "runs.log"
            (repo / "scripts/test_demo.py").write_text(
                "import pathlib, unittest\n"
                "class SingleRunTest(unittest.TestCase):\n"
                "    def test_count(self):\n"
                f"        p = pathlib.Path({str(counter_file)!r})\n"
                "        p.write_text((p.read_text() if p.exists() else '') + '1\\n', encoding='utf-8')\n",
                encoding="utf-8",
            )
            ok_proc = subprocess.run(
                ["bash", "-c", smoke_block],
                cwd=repo,
                env=_clean_git_env({"SKILL": "demo"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            self.assertEqual(len(counter_file.read_text(encoding="utf-8").splitlines()), 1)

            empty_proc = subprocess.run(
                ["bash", "-c", smoke_block],
                cwd=repo,
                env=_clean_git_env({"SKILL": "untested-skill"}),
                capture_output=True,
                text=True,
            )
            self.assertEqual(empty_proc.returncode, 0, empty_proc.stderr)

    def test_same_shell_cross_round_transitions_rebind_rollback_target(self) -> None:
        so_text = SKILLOPT_PROMPT.read_text(encoding="utf-8")
        ho_text = HARNESSOPT_PROMPT.read_text(encoding="utf-8")
        self.assertNotIn("ROUND_BEFORE_TAG:-", so_text)
        self.assertNotIn("ROUND_BEFORE_TAG:-", ho_text)

        so_tag = _extract_fenced_bash_block(so_text, 'ROUND_BEFORE_TAG="skill-opt/${SKILL}/round-${r}-before"\ngit tag -f')
        so_guard = _extract_fenced_bash_block(so_text, "HARD DIFF GUARD REJECT")
        so_rollback = _extract_fenced_bash_block(so_text, 'git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd')
        so_accept = _extract_fenced_bash_block(so_text, 'git commit -m "skill-opt(${SKILL})').replace(
            "<defect summary>", "accepted round"
        )

        # (a) SkillOpt shared-shell: r=0 setup -> r=1 accept -> r=2 gate reject & diff-guard reject preserve r=1 HEAD
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            baseline_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            so_script = f"""
set -euo pipefail
SKILL="demo-skill"
r=0
ROUND_BEFORE_TAG="skill-opt/${{SKILL}}/baseline"
BEST_TAG="skill-opt/${{SKILL}}/round-0-best"
git tag -f "${{ROUND_BEFORE_TAG}}"
git tag -f "${{BEST_TAG}}"

# Round 1: accept prose drawer
r=1
{so_tag}
printf '# Accepted R1\\n' > skills/demo-skill/references/r1.md
{so_guard}
{so_accept}
R1_HEAD="$(git rev-parse HEAD)"

# Round 2a: gate reject in the SAME shell (must revert to R1_HEAD, NOT baseline)
r=2
{so_tag}
printf '# Rejected R2\\n' > skills/demo-skill/references/r2_bad.md
printf 'bad edit\\n' >> skills/demo-skill/SKILL.md
{so_guard}
{so_rollback}
AFTER_R2_GATE_REJECT="$(git rev-parse HEAD)"
test "${{AFTER_R2_GATE_REJECT}}" = "${{R1_HEAD}}"
test ! -e skills/demo-skill/references/r2_bad.md
test -f skills/demo-skill/references/r1.md

# Round 2b: hard-diff-guard reject in a subshell inheriting ROUND_BEFORE_TAG from r=1 if stale
printf 'illegal\\n' > skills/demo-skill/scripts/sneak.py
set +e
( {so_guard} )
GUARD_RC=$?
set -e
test "${{GUARD_RC}}" -ne 0
test "$(git rev-parse HEAD)" = "${{R1_HEAD}}"
test ! -e skills/demo-skill/scripts/sneak.py
test -f skills/demo-skill/references/r1.md
echo "R1_HEAD=${{R1_HEAD}}"
"""
            proc = subprocess.run(
                ["bash", "-c", so_script],
                cwd=repo,
                env=_clean_git_env(
                    {
                        "GIT_AUTHOR_NAME": "Test",
                        "GIT_AUTHOR_EMAIL": "test@example.com",
                        "GIT_COMMITTER_NAME": "Test",
                        "GIT_COMMITTER_EMAIL": "test@example.com",
                    }
                ),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"SkillOpt shared-shell failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            final_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            self.assertNotEqual(final_head, baseline_head, "Round-2 rejection must NOT undo Round-1 accepted commit")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")

        # (b) HarnessOpt shared-shell: r=0 bootstrap accept -> r=1 reject (keeps r=0) -> r=1 accept -> r=2 reject (keeps r=1)
        ho_tag = _extract_fenced_bash_block(ho_text, 'ROUND_BEFORE_TAG="harness-opt/${SKILL}/round-${r}-before"\ngit tag -f')
        ho_guard = _extract_fenced_bash_block(ho_text, "HARD DIFF GUARD REJECT")
        ho_rollback = _extract_fenced_bash_block(ho_text, 'git reset --hard "${ROUND_BEFORE_TAG}" && git clean -fd')
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            _init_demo_repo(repo)
            baseline_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            ho_script = f"""
set -euo pipefail
SKILL="demo-skill"
r=0
ROUND_BEFORE_TAG="harness-opt/${{SKILL}}/baseline"
BEST_TAG="harness-opt/${{SKILL}}/baseline"
git tag -f "${{ROUND_BEFORE_TAG}}"

# Bootstrap (r=0) accepted commit
printf 'BOOT = 1\\n' > skills/demo-skill/scripts/boot.py
{ho_guard}
printf '%s\\n' "${{CHANGED_FILES}}" | grep -v '^$' | while IFS= read -r f; do git add -- "$f"; done
git commit -q -m "harness-opt bootstrap"
BEST_TAG="harness-opt/${{SKILL}}/round-0-best"
git tag -f "${{BEST_TAG}}"
BOOT_HEAD="$(git rev-parse HEAD)"

# Round 1: rejected after bootstrap in SAME shell (must preserve BOOT_HEAD, NOT revert to baseline!)
r=1
{ho_tag}
printf 'BAD_R1 = 1\\n' > skills/demo-skill/scripts/r1_bad.py
{ho_guard}
{ho_rollback}
test "$(git rev-parse HEAD)" = "${{BOOT_HEAD}}"
test -f skills/demo-skill/scripts/boot.py
test ! -e skills/demo-skill/scripts/r1_bad.py

# Round 1 retry: accepted commit -> Round 2 rejected (must preserve R1_HEAD, NOT BOOT_HEAD or baseline!)
printf 'GOOD_R1 = 2\\n' > skills/demo-skill/scripts/r1_good.py
{ho_guard}
printf '%s\\n' "${{CHANGED_FILES}}" | grep -v '^$' | while IFS= read -r f; do git add -- "$f"; done
git commit -q -m "harness-opt r1"
BEST_TAG="harness-opt/${{SKILL}}/round-1-best"
git tag -f "${{BEST_TAG}}"
R1_HEAD="$(git rev-parse HEAD)"

r=2
{ho_tag}
printf 'prose violation\\n' >> skills/demo-skill/SKILL.md
set +e
( {ho_guard} )
GUARD_RC=$?
set -e
test "${{GUARD_RC}}" -ne 0
test "$(git rev-parse HEAD)" = "${{R1_HEAD}}"
test -f skills/demo-skill/scripts/r1_good.py
"""
            proc = subprocess.run(
                ["bash", "-c", ho_script],
                cwd=repo,
                env=_clean_git_env(
                    {
                        "GIT_AUTHOR_NAME": "Test",
                        "GIT_AUTHOR_EMAIL": "test@example.com",
                        "GIT_COMMITTER_NAME": "Test",
                        "GIT_COMMITTER_EMAIL": "test@example.com",
                    }
                ),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"HarnessOpt shared-shell failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            final_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
            self.assertNotEqual(final_head, baseline_head)
            self.assertEqual(_git(repo, "status", "--porcelain").stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
