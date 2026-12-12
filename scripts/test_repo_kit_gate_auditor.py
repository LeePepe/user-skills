#!/usr/bin/env python3
"""Unit tests for `skills/repo-kit/scripts/repo_gate_auditor.py` & `skill-retro` self-driven loop."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AUDITOR_PATH = ROOT / "skills" / "repo-kit" / "scripts" / "repo_gate_auditor.py"
SKILL_RETRO_PATH = ROOT / "skills" / "skill-retro" / "scripts" / "skill_retro.py"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


AUDITOR = _load_mod("test_repo_gate_auditor_mod", AUDITOR_PATH)
WORKTREE = sys.modules["worktree_facts"]
SHARED_DEDUP = sys.modules["shared_dedup"]
PR_FACTS = sys.modules["pr_facts"]
REPO_SYNC = sys.modules["repo_sync"]
SKILL_RETRO = _load_mod("test_repo_kit_skill_retro_mod", SKILL_RETRO_PATH)


def _init_git_repo(repo_dir: Path, *, hooks_path: str | None = None) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / ".git").mkdir(parents=True, exist_ok=True)
    cfg_lines = ["[core]", "\trepositoryformatversion = 0"]
    if hooks_path:
        cfg_lines.append(f"\thooksPath = {hooks_path}")
    (repo_dir / ".git" / "config").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
    return repo_dir


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _init_real_git_repo(repo_dir: Path, origin: str) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "testowner"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "testowner@users.noreply.github.com"],
        check=True,
    )
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", origin], check=True)
    return repo_dir


def _commit_as(repo_dir: Path, *, name: str, email: str) -> None:
    (repo_dir / "seed.txt").write_text(f"{name}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "seed.txt"], check=True)
    env = os.environ | {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "seed"], check=True, env=env)


class RepoKitGateAuditorTests(unittest.TestCase):
    def _assert_cli_path_failure(self, command: list[str | Path]) -> None:
        proc = subprocess.run(
            [sys.executable, *(str(part) for part in command)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2, (command, proc.stdout, proc.stderr))
        self.assertLessEqual(len(proc.stderr.splitlines()), 3, (command, proc.stderr))
        self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["error"])
        self.assertEqual(
            payload["reference"],
            "skills/repo-kit/references/repo-bound-skills-and-gates.md",
        )

    def test_detects_all_six_rg_rules_and_computes_speedup_angles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dev_root = Path(tmp) / "Development"
            dev_root.mkdir(parents=True, exist_ok=True)

            # 0. Healthy repo (counter-case: 100 score, 0 findings)
            healthy = _init_git_repo(dev_root / "healthy-app", hooks_path=".githooks")
            _write_exec(
                healthy / "scripts" / "verify",
                "#!/usr/bin/env bash\n"
                "base=\"${VERIFY_BASE:-origin/main}\"\n"
                "changed=\"$(git diff --name-only \"$base\" HEAD)\"\n"
                "python3 -c 'from concurrent.futures import ThreadPoolExecutor'\n"
                "context run $layers --mode local\n",
            )
            _write_exec(
                healthy / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\n"
                "if [ \"${VERIFY_ALL:-0}\" = \"1\" ]; then exec \"$REPO_ROOT/scripts/verify\" --all; fi\n"
                "exec \"$REPO_ROOT/scripts/verify\"\n",
            )
            (healthy / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
            (healthy / ".github" / "workflows" / "ci.yml").write_text(
                "name: CI\non: [push]\njobs:\n  verify:\n    runs-on: ubuntu-latest\n    steps:\n      - run: ./scripts/verify --all\n",
                encoding="utf-8",
            )
            (healthy / ".github" / "repo-contract.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "guide": "docs/development.md",
                        "shared_ci": "a" * 40,
                        "dependencies": {},
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            # 1. RG-001: missing_verify_entrypoint
            rg1 = _init_git_repo(dev_root / "rg1-no-verify", hooks_path=".githooks")
            _write_exec(rg1 / ".githooks" / "pre-push", "#!/usr/bin/env bash\necho push\n")

            # 2. RG-002 & RG-003 & RG-004 & RG-005 & RG-006 combined drifted repo
            drifted = _init_git_repo(dev_root / "drifted-monolith", hooks_path=".git/hooks-local")
            _write_exec(
                drifted / "scripts" / "verify",
                "#!/usr/bin/env bash\n"
                "layers=\"Core UI\"\n"
                "for layer in $layers; do\n"
                "  context run \"$layer\" --mode local\n"
                "done\n",
            )
            # Tracked .githooks/pre-push forces --all AND core.hooksPath points elsewhere (.git/hooks-local)
            _write_exec(
                drifted / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
            )
            (drifted / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
            (drifted / ".github" / "workflows" / "ci.yml").write_text(
                "name: CI\non: [push]\njobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo lint-only\n",
                encoding="utf-8",
            )
            (drifted / "AGENTS.md").write_text(
                "# AGENTS\nSee https://github.com/org/shared-ci/blob/"
                + ("b" * 40)
                + "/ai/agent-protocol.md\n",
                encoding="utf-8",
            )

            healthy_rep = AUDITOR.inspect_single_repo(
                healthy, dev_root=dev_root, shared_ci_head="a" * 40
            )
            self.assertEqual(healthy_rep["gate_health_score"], 100)
            self.assertEqual(healthy_rep["triggered_rules"], [])
            for angle_val in healthy_rep["speedup_recommendations"].values():
                self.assertEqual(angle_val, "configured")

            rg1_rep = AUDITOR.inspect_single_repo(rg1, dev_root=dev_root, shared_ci_head="a" * 40)
            self.assertIn("RG-001", rg1_rep["triggered_rules"])

            drifted_rep = AUDITOR.inspect_single_repo(
                drifted, dev_root=dev_root, shared_ci_head="a" * 40
            )
            for expected_rule in ("RG-002", "RG-003", "RG-004", "RG-005", "RG-006"):
                self.assertIn(expected_rule, drifted_rep["triggered_rules"])
            self.assertLess(drifted_rep["gate_health_score"], 50)

            scan_out = AUDITOR.scan_repositories(dev_root=dev_root, flow_map=True)
            self.assertTrue(scan_out["ok"])
            self.assertEqual(scan_out["repos_scanned"], 3)
            self.assertEqual(scan_out["healthy_repos_count"], 1)
            self.assertEqual(scan_out["drifted_repos_count"], 2)
            self.assertGreaterEqual(len(scan_out["actionable_proposals"]), 5)
            self.assertIn("flow_map", scan_out)

    def test_cli_subcommands_and_self_disclosing_error_on_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = _init_git_repo(Path(tmp) / "sample-repo", hooks_path=".githooks")
            _write_exec(
                repo_dir / "scripts" / "verify",
                "#!/usr/bin/env bash\ngit diff --name-only origin/main HEAD\n",
            )
            _write_exec(
                repo_dir / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\"\n",
            )

            for subcmd in ("scan", "bottlenecks", "loop-check"):
                proc = subprocess.run(
                    [sys.executable, str(AUDITOR_PATH), subcmd, "--repo", str(repo_dir), "--json"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["repos_scanned"], 1)

            # Default scan when invoked directly with --repo
            proc_default = subprocess.run(
                [sys.executable, str(AUDITOR_PATH), "--repo", str(repo_dir), "--json"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_default.returncode, 0, proc_default.stderr)
            self.assertEqual(json.loads(proc_default.stdout)["schema"], "repo-gate-audit/v1")

            proc_summary = subprocess.run(
                [
                    sys.executable,
                    str(AUDITOR_PATH),
                    "check",
                    "--target-dir",
                    str(repo_dir),
                    "--summary",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_summary.returncode, 0, proc_summary.stderr)
            summary_payload = json.loads(proc_summary.stdout)
            self.assertTrue(summary_payload["ok"])
            self.assertEqual(summary_payload["schema"], "repo-gate-audit/v1")

            proc_bad_flag = subprocess.run(
                [sys.executable, str(AUDITOR_PATH), "--unknown-flag-xyz"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad_flag.returncode, 2)
            self.assertLessEqual(len(proc_bad_flag.stderr.splitlines()), 3)
            self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc_bad_flag.stderr)

            # Negative case: invalid subcommand exits 2 with pointer to repo-bound-skills-and-gates.md
            proc_bad = subprocess.run(
                [sys.executable, str(AUDITOR_PATH), "bad-subcmd"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 2)
            self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc_bad.stderr)

    def test_nonexistent_and_file_targets_fail_closed_across_repo_kit_clis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            regular_file = root / "README.md"
            regular_file.write_text("not a directory\n", encoding="utf-8")
            missing = root / "missing-target"

            empty_root = root / "empty-root"
            empty_root.mkdir()
            positive = subprocess.run(
                [
                    sys.executable, str(AUDITOR_PATH), "scan",
                    "--dev-root", str(empty_root), "--json",
                ],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(positive.returncode, 0, positive.stderr)
            self.assertTrue(json.loads(positive.stdout)["ok"])
            self.assertEqual(json.loads(positive.stdout)["repos_scanned"], 0)
            provider = _init_real_git_repo(
                root / "shared-ci", "https://github.com/testowner/shared-ci.git"
            )
            for relative, content in {
                "templates/scripts/verify": "#!/usr/bin/env bash\n",
                "templates/githooks/pre-push": "#!/usr/bin/env bash\n",
                "templates/repo-contract.json": '{"schema": 1, "shared_ci": "PLACEHOLDER"}\n',
            }.items():
                path = provider / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            subprocess.run(["git", "-C", str(provider), "add", "."], check=True)
            subprocess.run(["git", "-C", str(provider), "commit", "-qm", "templates"], check=True)
            sync_positive = REPO_SYNC.sync_repositories(
                dev_root=empty_root, shared_ci_dir=provider
            )
            self.assertTrue(sync_positive["ok"])
            self.assertEqual(sync_positive["repos_scanned"], 0)
            dedup_positive = SHARED_DEDUP.build_shared_dedup_report(dev_root=empty_root)
            self.assertTrue(dedup_positive["ok"])
            self.assertEqual(dedup_positive["repos_scanned"], 0)

            for subcmd in ("scan", "check", "audit", "bottlenecks", "loop-check"):
                for option in ("--repo", "--dev-root"):
                    for target in (missing, regular_file):
                        self._assert_cli_path_failure([
                            AUDITOR_PATH, subcmd, option, target, "--strict", "--json",
                        ])
            for subcmd, alias in (("scan", "--cwd"), ("check", "--target-dir")):
                for target in (missing, regular_file):
                    self._assert_cli_path_failure([
                        AUDITOR_PATH, subcmd, alias, target, "--json",
                    ])

            sync_scripts: list[list[str | Path]] = [
                [AUDITOR_PATH, "sync-all"],
                [ROOT / "skills/repo-kit/scripts/repo_sync.py"],
            ]
            for prefix in sync_scripts:
                for target in (missing, regular_file):
                    self._assert_cli_path_failure([
                        *prefix, "--dev-root", target, "--json",
                    ])
                for explicit in (missing.name, regular_file):
                    self._assert_cli_path_failure([
                        *prefix, "--dev-root", empty_root, "--repos", explicit, "--json",
                    ])

            dedup_scripts: list[list[str | Path]] = [
                [AUDITOR_PATH, "shared-dedup"],
                [ROOT / "skills/repo-kit/scripts/shared_dedup.py"],
            ]
            for prefix in dedup_scripts:
                for target in (missing, regular_file):
                    self._assert_cli_path_failure([
                        *prefix, "--dev-root", target, "--json",
                    ])

    def test_repos_selectors_are_bounded_and_empty_values_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dev"
            root.mkdir()
            selected = _init_git_repo(root / "selected")
            other = _init_git_repo(root / "other")
            outside = _init_git_repo(Path(tmp) / "outside")
            (root / "linked-outside").symlink_to(outside, target_is_directory=True)

            valid_prefixes = [
                [AUDITOR_PATH, "scan"],
                [AUDITOR_PATH, "check"],
                [AUDITOR_PATH, "audit"],
                [AUDITOR_PATH, "bottlenecks"],
                [AUDITOR_PATH, "loop-check"],
            ]
            for prefix in valid_prefixes:
                proc = subprocess.run(
                    [sys.executable, *(str(part) for part in prefix),
                     "--dev-root", str(root), "--repos", selected.name, "--json"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, (prefix, proc.stderr))
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["repos_scanned"], 1)
                self.assertEqual(payload["repos"][0]["repo"], selected.name)

            invalid_selectors = (
                "../outside", "nested/repo", r"nested\repo", str(outside),
                ".", "..", "linked-outside",
            )
            scan_prefixes = [
                *valid_prefixes,
                [AUDITOR_PATH, "sync-all"],
                [ROOT / "skills/repo-kit/scripts/repo_sync.py"],
            ]
            for prefix in scan_prefixes:
                for selector in invalid_selectors:
                    self._assert_cli_path_failure([
                        *prefix, "--dev-root", root, "--repos", selector, "--json",
                    ])

            for empty in ("", " , ", ",", "; ;"):
                for prefix in scan_prefixes:
                    self._assert_cli_path_failure([
                        *prefix, "--dev-root", root, "--repos", empty, "--json",
                    ])

            self.assertTrue((other / ".git").exists())

    def test_worktree_facts_errors_are_json_and_home_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            fake_home.mkdir()
            missing = fake_home / "Development" / "missing-repo"
            prefixes = [
                [AUDITOR_PATH, "worktree-facts"],
                [AUDITOR_PATH, "worktrees"],
                [ROOT / "skills/repo-kit/scripts/worktree_facts.py"],
            ]
            for prefix in prefixes:
                proc = subprocess.run(
                    [sys.executable, *(str(part) for part in prefix),
                     "--repo", str(missing), "--json"],
                    cwd=ROOT,
                    env=os.environ | {"HOME": str(fake_home)},
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 2, (prefix, proc.stdout, proc.stderr))
                self.assertLessEqual(len(proc.stderr.splitlines()), 3, proc.stderr)
                self.assertNotIn(str(fake_home), proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["schema"], "repo-kit-worktree-facts/v1")
                self.assertEqual(payload["skill"], "repo-kit")
                self.assertFalse(payload["ok"])
                self.assertTrue(payload["error"])
                self.assertIn("~/Development/missing-repo", payload["error"])
                self.assertNotIn(str(fake_home), payload["error"])
                self.assertEqual(payload["reference"],
                                 "skills/repo-kit/references/repo-bound-skills-and-gates.md")

    def test_cwd_single_repo_scope_and_standalone_no_cache_replays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dev_root = Path(tmp) / "Development"
            dev_root.mkdir()
            repo_a = _init_real_git_repo(
                dev_root / "repo-a", "https://github.com/testowner/repo-a.git"
            )
            repo_b = _init_real_git_repo(
                dev_root / "repo-b", "https://github.com/testowner/repo-b.git"
            )

            standalone = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "skills/repo-kit/scripts/worktree_facts.py"),
                    "--repo", str(repo_a),
                    "--no-cache",
                    "--json",
                ],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(standalone.returncode, 0, standalone.stderr)
            self.assertEqual(
                json.loads(standalone.stdout)["schema"], "repo-kit-worktree-facts/v1"
            )

            for subcmd in ("scan", "check", "audit", "bottlenecks", "loop-check"):
                proc = subprocess.run(
                    [
                        sys.executable, str(AUDITOR_PATH), subcmd,
                        "--cwd", str(repo_a),
                        "--no-cache",
                        "--json",
                    ],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, (subcmd, proc.stderr))
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["repos_scanned"], 1, subcmd)
                self.assertEqual(payload["repos"][0]["repo"], repo_a.name, subcmd)

            bogus = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "skills/repo-kit/scripts/worktree_facts.py"),
                    "--repo", str(repo_a),
                    "--bogus-flag",
                ],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bogus.returncode, 2)
            self.assertLessEqual(len(bogus.stderr.splitlines()), 3)
            self.assertIn(
                "skills/repo-kit/references/repo-bound-skills-and-gates.md",
                bogus.stderr,
            )

            all_repos = subprocess.run(
                [
                    sys.executable, str(AUDITOR_PATH), "scan",
                    "--dev-root", str(dev_root),
                    "--no-cache",
                    "--json",
                ],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(all_repos.returncode, 0, all_repos.stderr)
            all_payload = json.loads(all_repos.stdout)
            self.assertEqual(all_payload["repos_scanned"], 2)
            self.assertEqual(
                {entry["repo"] for entry in all_payload["repos"]},
                {repo_a.name, repo_b.name},
            )

            explicit_repo = subprocess.run(
                [
                    sys.executable, str(AUDITOR_PATH), "scan",
                    "--repo", str(repo_b),
                    "--cwd", str(repo_a),
                    "--no-cache",
                    "--json",
                ],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(explicit_repo.returncode, 0, explicit_repo.stderr)
            explicit_payload = json.loads(explicit_repo.stdout)
            self.assertEqual(explicit_payload["repos_scanned"], 1)
            self.assertEqual(explicit_payload["repos"][0]["repo"], repo_b.name)

    def test_skill_retro_discovers_repo_kit_and_ingests_cross_repo_gate_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_root = root / "dev"
            drifted = _init_git_repo(dev_root / "slow-repo", hooks_path=".githooks")
            _write_exec(
                drifted / "scripts" / "verify",
                "#!/usr/bin/env bash\nfor layer in $layers; do context run \"$layer\"; done\n",
            )
            _write_exec(
                drifted / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
            )

            probe = SKILL_RETRO.probe_skills(
                skill="repo-kit",
                skills_root=ROOT / "skills",
                dev_root=dev_root,
                fast=True,
            )
            self.assertTrue(probe["ok"])
            self.assertEqual(probe["skills_probed"], 1)
            self.assertEqual(probe["skills"][0]["skill"], "repo-kit")
            self.assertEqual(probe["skills"][0]["signals"]["internal_doc_cli_drift_count"], 0)
            self.assertGreaterEqual(probe["skills"][0]["signals"]["eval_counter_case_ratio"], 0.25)
            self.assertIn("cross_repo_gate_health", probe)
            self.assertGreaterEqual(probe["cross_repo_gate_health"]["total_findings"], 2)

            diag = SKILL_RETRO.compute_skill_retro(
                skill="repo-kit",
                skills_root=ROOT / "skills",
                dev_root=dev_root,
                mirror_roi_snapshot=False,
                isolated_fixtures=True,
            )
            self.assertTrue(diag["ok"])
            self.assertEqual(diag["skill_filter"], "repo-kit")
            self.assertEqual(diag["status"], "ACTIONABLE")
            self.assertGreaterEqual(diag["cross_repo_gate_health"]["total_findings"], 2)
            self.assertTrue(any(p["skill"] == "repo-kit" for p in diag["proposals"]))

    def test_delegating_hook_replays_counter_case_without_rg004(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_root = root / "dev"
            repo = _init_git_repo(dev_root / "delegating", hooks_path=".git/hooks-local")
            _write_exec(
                repo / "scripts" / "verify",
                "#!/usr/bin/env bash\n"
                "git diff --name-only origin/main HEAD\n",
            )
            _write_exec(
                repo / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\"\n",
            )
            _write_exec(
                repo / ".git" / "hooks-local" / "pre-push",
                "#!/usr/bin/env bash\n"
                "for delegate in \"$REPO_ROOT/scripts/hooks/pre-push\" \"$REPO_ROOT/.githooks/pre-push\"; do\n"
                "  if [[ -x \"$delegate\" ]]; then exec \"$delegate\" \"$@\"; fi\n"
                "done\n",
            )

            delegated = AUDITOR.inspect_single_repo(repo, dev_root=dev_root)
            self.assertNotIn("RG-004", delegated["triggered_rules"])

            _write_exec(
                repo / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
            )
            forcing = AUDITOR.inspect_single_repo(repo, dev_root=dev_root)
            self.assertIn("RG-004", forcing["triggered_rules"])

            _write_exec(
                repo / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\n"
                "for layer in $layers; do context run \"$layer\"; done\n"
                "exec \"$REPO_ROOT/scripts/verify\"\n",
            )
            serial = AUDITOR.inspect_single_repo(repo, dev_root=dev_root)
            self.assertIn("RG-003", serial["triggered_rules"])

    def test_summary_compaction_and_full_output_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_root = root / "dev"
            for index in range(25):
                repo = _init_git_repo(dev_root / f"repo-{index:02d}", hooks_path=".githooks")
                _write_exec(
                    repo / "scripts" / "verify",
                    "#!/usr/bin/env bash\n"
                    "for layer in $layers; do context run \"$layer\"; done\n",
                )
                _write_exec(
                    repo / ".githooks" / "pre-push",
                    "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
                )

            compact = AUDITOR.scan_repositories(dev_root=dev_root, no_cache=True)
            compact_json = json.dumps(compact, ensure_ascii=False, indent=2)
            self.assertTrue(compact["summary_compacted"])
            self.assertLess(len(compact_json.encode("utf-8")), 18_000)
            self.assertEqual(compact["repos_scanned"], 25)

            full = AUDITOR.scan_repositories(dev_root=dev_root, full=True, no_cache=True)
            full_json = json.dumps(full, ensure_ascii=False, indent=2)
            self.assertNotIn("summary_compacted", full)
            self.assertGreater(len(full_json.encode("utf-8")), 20_000)

            single = AUDITOR.scan_repositories(repo=dev_root / "repo-00", no_cache=True)
            self.assertNotIn("summary_compacted", single)

    def test_watermark_cache_hit_and_gate_file_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_root = root / "dev"
            repo = _init_git_repo(dev_root / "cached", hooks_path=".githooks")
            _write_exec(
                repo / "scripts" / "verify",
                "#!/usr/bin/env bash\ngit diff --name-only origin/main HEAD\n",
            )
            _write_exec(
                repo / ".githooks" / "pre-push",
                "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\"\n",
            )

            original = AUDITOR.inspect_single_repo
            with mock.patch.object(AUDITOR, "inspect_single_repo", wraps=original) as inspected:
                AUDITOR.scan_repositories(dev_root=dev_root)
                AUDITOR.scan_repositories(dev_root=dev_root)
                self.assertEqual(inspected.call_count, 1)

                _write_exec(
                    repo / "scripts" / "verify",
                    "#!/usr/bin/env bash\n"
                    "git diff --name-only origin/main HEAD\n"
                    "echo changed\n",
                )
                AUDITOR.scan_repositories(dev_root=dev_root)
                self.assertEqual(inspected.call_count, 2)

                _write_exec(
                    repo / ".githooks" / "pre-push",
                    "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
                )
                AUDITOR.scan_repositories(dev_root=dev_root)
                self.assertEqual(inspected.call_count, 3)

    def test_external_hooks_path_outside_repo_dir_and_scan_repos_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_root = root / "dev"
            external_hooks_dir = root / "global-git-hooks"
            _write_exec(
                external_hooks_dir / "pre-push",
                "#!/usr/bin/env bash\n"
                "for layer in $layers; do context run \"$layer\"; done\n"
                "exec \"$REPO_ROOT/scripts/verify\" --all\n",
            )
            repo_ext = _init_git_repo(dev_root / "ext-hooks-repo", hooks_path=str(external_hooks_dir))
            _write_exec(
                repo_ext / "scripts" / "verify",
                "#!/usr/bin/env bash\ngit diff --name-only origin/main HEAD\n",
            )

            rep = AUDITOR.inspect_single_repo(repo_ext, dev_root=dev_root)
            self.assertIn("RG-003", rep["triggered_rules"])
            self.assertIn("RG-004", rep["triggered_rules"])
            self.assertTrue(any("global-git-hooks/pre-push" in f["evidence"] for f in rep["findings"]))

            scan_out = AUDITOR.scan_repos(dev_root=dev_root)
            self.assertTrue(scan_out["ok"])
            self.assertEqual(scan_out["repos_scanned"], 1)
            self.assertEqual(scan_out["scan_errors_count"], 0)

    def test_shared_provider_rg002_exemption_has_consumer_counter_case(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _init_git_repo(root / "shared-ci")
            _write_exec(
                provider / "scripts" / "verify",
                "#!/usr/bin/env bash\n"
                "# Fast self-provider mode runs all suites in parallel.\n"
                "VERIFY_JOBS=${VERIFY_JOBS:-4}\n"
                "python3 -c 'from concurrent.futures import ThreadPoolExecutor'\n",
            )
            (provider / "README.md").write_text("Fast self-provider mode runs all suites.\n", encoding="utf-8")
            provider_report = AUDITOR.inspect_single_repo(provider)
            self.assertNotIn("RG-002", provider_report["triggered_rules"])

            consumer = _init_git_repo(root / "consumer")
            _write_exec(consumer / "scripts" / "verify", "#!/usr/bin/env bash\npytest\n")
            consumer_report = AUDITOR.inspect_single_repo(consumer)
            self.assertIn("RG-002", consumer_report["triggered_rules"])

    def test_scope_conditioned_rg001_exempts_upstream_but_catches_owned_engineering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sibling = _init_git_repo(root / "sibling-owned")
            (sibling / ".git" / "config").write_text(
                "[core]\n\trepositoryformatversion = 0\n[remote \"origin\"]\n\turl = https://github.com/testowner/sibling-owned.git\n",
                encoding="utf-8",
            )
            upstream = _init_git_repo(root / "falcon")
            (upstream / ".github" / "workflows").mkdir(parents=True)
            (upstream / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (upstream / "src").mkdir()
            (upstream / ".git" / "config").write_text(
                "[core]\n\trepositoryformatversion = 0\n[remote \"origin\"]\n\turl = https://github.com/nocoo/falcon.git\n",
                encoding="utf-8",
            )
            upstream_report = AUDITOR.inspect_single_repo(upstream, dev_root=root)
            self.assertNotIn("RG-001", upstream_report["triggered_rules"])
            self.assertEqual(upstream_report["scope_classification"], "exempt_third_party_upstream")

            owned = _init_git_repo(root / "owned-app")
            (owned / ".github" / "workflows").mkdir(parents=True)
            (owned / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (owned / "AGENTS.md").write_text("# Engineering repo\n", encoding="utf-8")
            owned_report = AUDITOR.inspect_single_repo(owned, dev_root=root)
            self.assertIn("RG-001", owned_report["triggered_rules"])

    def test_personal_namespace_fork_requires_upstream_evidence_and_unmodified_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            fork = _init_real_git_repo(root / "cool-agent", "https://github.com/testowner/cool-agent.git")
            (fork / ".github" / "workflows").mkdir(parents=True)
            (fork / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (fork / "src").mkdir()
            (fork / "README.md").write_text(
                "Upstream: https://github.com/UpstreamOrg/cool-agent\n", encoding="utf-8"
            )
            _commit_as(fork, name="upstream-dev", email="dev@upstream.org")
            fork_report = AUDITOR.inspect_single_repo(fork, dev_root=root)
            self.assertEqual(fork_report["scope_classification"], "exempt_third_party_upstream")
            self.assertNotIn("RG-001", fork_report["triggered_rules"])

            owner_commit = _init_real_git_repo(
                root / "owner-commit", "https://github.com/testowner/owner-commit.git"
            )
            (owner_commit / ".github" / "workflows").mkdir(parents=True)
            (owner_commit / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (owner_commit / "src").mkdir()
            (owner_commit / "README.md").write_text(
                "Upstream: https://github.com/UpstreamOrg/owner-commit\n", encoding="utf-8"
            )
            _commit_as(owner_commit, name="testowner", email="testowner@users.noreply.github.com")
            owner_report = AUDITOR.inspect_single_repo(owner_commit, dev_root=root)
            self.assertEqual(owner_report["scope_classification"], "active_engineering")
            self.assertIn("RG-001", owner_report["triggered_rules"])

            contract_fork = _init_real_git_repo(
                root / "contract-fork", "https://github.com/testowner/contract-fork.git"
            )
            (contract_fork / ".github" / "workflows").mkdir(parents=True)
            (contract_fork / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (contract_fork / ".github" / "repo-contract.json").write_text("{}\n", encoding="utf-8")
            (contract_fork / "src").mkdir()
            (contract_fork / "README.md").write_text(
                "Upstream: https://github.com/UpstreamOrg/contract-fork\n", encoding="utf-8"
            )
            contract_report = AUDITOR.inspect_single_repo(contract_fork, dev_root=root)
            self.assertEqual(contract_report["scope_classification"], "active_engineering")
            self.assertIn("RG-001", contract_report["triggered_rules"])

            owned = _init_real_git_repo(root / "owned-app", "https://github.com/testowner/owned-app.git")
            (owned / ".github" / "workflows").mkdir(parents=True)
            (owned / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (owned / "AGENTS.md").write_text("# Engineering repo\n", encoding="utf-8")
            owned_report = AUDITOR.inspect_single_repo(owned, dev_root=root)
            self.assertEqual(owned_report["scope_classification"], "active_engineering")
            self.assertIn("RG-001", owned_report["triggered_rules"])

    def test_scan_repositories_reuses_local_config_and_preserves_scope_classes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dev_root = Path(tmp) / "dev"
            dev_root.mkdir()
            for index in range(25):
                repo = _init_git_repo(dev_root / f"repo-{index:02d}")
                owner = "nocoo" if index == 1 else "testowner"
                (repo / ".git" / "config").write_text(
                    "[core]\n\trepositoryformatversion = 0\n"
                    f"[remote \"origin\"]\n\turl = https://github.com/{owner}/repo.git\n"
                    "[user]\n\tname = testowner\n",
                    encoding="utf-8",
                )
                (repo / ".github" / "workflows").mkdir(parents=True)
                (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
                (repo / "src").mkdir()
            owned = dev_root / "repo-00"
            (owned / ".git" / "config").write_text(
                "[core]\n\trepositoryformatversion = 0\n"
                "[remote \"origin\"]\n\turl = https://github.com/testowner/repo-00.git\n"
                "[user]\n\tname = testowner\n",
                encoding="utf-8",
            )
            calls: list[list[str]] = []
            real_run = AUDITOR.subprocess.run
            with mock.patch.object(AUDITOR.subprocess, "run", wraps=real_run) as run:
                report = AUDITOR.scan_repositories(dev_root=dev_root, no_cache=True)
                calls = [call.args[0] for call in run.call_args_list if call.args]
            self.assertLessEqual(len(calls), 10)
            self.assertEqual(report["repos_scanned"], 25)
            self.assertEqual(
                AUDITOR.inspect_single_repo(owned, dev_root=dev_root)["scope_classification"],
                "active_engineering",
            )
            self.assertEqual(
                AUDITOR.inspect_single_repo(dev_root / "repo-01", dev_root=dev_root)["scope_classification"],
                "exempt_third_party_upstream",
            )
            self.assertIn("RG-001", AUDITOR.inspect_single_repo(owned, dev_root=dev_root)["triggered_rules"])

    def test_worktree_facts_positive_alias_and_invalid_counter_case(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_real_git_repo(Path(tmp) / "repo", "https://github.com/testowner/repo.git")
            porcelain = (
                f"worktree {repo}\nHEAD {'a' * 40}\nbranch refs/heads/main\n\n"
                f"worktree {repo / 'linked'}\nHEAD {'b' * 40}\ndetached\nprunable stale\n\n"
            )
            completed = subprocess.CompletedProcess(["git"], 0, porcelain, "")
            with mock.patch.object(WORKTREE.subprocess, "run", return_value=completed):
                facts = WORKTREE.collect_worktree_facts(repo)
            self.assertEqual(facts["schema"], "repo-kit-worktree-facts/v1")
            self.assertEqual(facts["worktrees_count"], 2)
            self.assertEqual(facts["linked_worktrees_count"], 1)
            self.assertEqual(facts["prunable_count"], 1)
            self.assertEqual(facts["detached_count"], 1)
            self.assertEqual(facts["gate_tier"], "soft_advisory_exit_0")

            proc = subprocess.run(
                [sys.executable, str(AUDITOR_PATH), "worktrees", "--repo", str(repo), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["schema"], "repo-kit-worktree-facts/v1")
            bad = subprocess.run(
                [sys.executable, str(AUDITOR_PATH), "worktree-facts", "--repo", str(Path(tmp) / "missing")],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertLessEqual(len(bad.stderr.splitlines()), 3)
            self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", bad.stderr)

    def test_shared_dedup_positive_compaction_and_full_counter_case(self) -> None:
        diverged = [
            {"path": f"Sources/file-{index}.swift", "canonical_sha256": "a" * 64, "duplicate_sha256": "b" * 64}
            for index in range(300)
        ]
        payload = {
            "ok": True,
            "schema": "repo-kit-shared-dedup/v1",
            "skill": "repo-kit",
            "subcommand": "shared-dedup",
            "dev_root": "~/Development",
            "canonical_shared_kits": {"LokiKit": "shared-telemetry"},
            "canonical_sources": {},
            "duplicate_packages": [{
                "kit": "LokiKit", "canonical_repo": "shared-telemetry", "canonical_path": "Sources/LokiKit",
                "repo": "consumer", "path": "Packages/LokiKit", "file_count": 300,
                "diverged_files_count": len(diverged), "diverged_files": diverged,
            }],
            "local_bridge_copies": [], "dedup_plan": [], "remediation_plan": [],
            "repos_scanned": 1, "duplicate_packages_count": 1, "local_bridge_copies_count": 0,
            "reference": SHARED_DEDUP.REFERENCE_DOC,
        }
        compact = SHARED_DEDUP._compact_shared_dedup_report(payload)
        self.assertTrue(compact["summary_compacted"])
        self.assertLessEqual(len(json.dumps(compact, ensure_ascii=False, indent=2).encode()), 15_000)
        self.assertEqual(compact["duplicate_packages"][0]["diverged_files_count"], 300)
        self.assertGreater(compact["duplicate_packages"][0]["diverged_files_truncated"], 0)
        full = SHARED_DEDUP._compact_shared_dedup_report(payload, full=True)
        self.assertEqual(len(full["duplicate_packages"][0]["diverged_files"]), 300)
        self.assertNotIn("summary_compacted", full)

    def test_standalone_cli_positive_aliases_and_unknown_flag_counter_case(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shared = subprocess.run(
                [sys.executable, str(ROOT / "skills/repo-kit/scripts/shared_dedup.py"), "--dev-root", str(root), "--summary", "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(shared.returncode, 0, shared.stderr)
            self.assertTrue(json.loads(shared.stdout).get("summary_compacted"))
            for script in ("shared_dedup.py", "worktree_facts.py", "pr_facts.py", "repo_sync.py"):
                proc = subprocess.run(
                    [sys.executable, str(ROOT / "skills/repo-kit/scripts" / script), "--unexpected-flag"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 2, (script, proc.stderr))
                self.assertLessEqual(len(proc.stderr.splitlines()), 3, (script, proc.stderr))
                self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc.stderr)

    def test_shared_dedup_standalone_redacts_home_and_preserves_cli_parity(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".repo-kit-dedup-") as tmp:
            root = Path(tmp)
            missing = root / "missing-development-root"
            regular_file = root / "README.md"
            regular_file.write_text("not a directory\n", encoding="utf-8")
            standalone = [sys.executable, str(ROOT / "skills/repo-kit/scripts/shared_dedup.py")]
            wrapper = [sys.executable, str(AUDITOR_PATH), "shared-dedup"]

            for target in (missing, regular_file):
                proc = subprocess.run(
                    [*standalone, "--dev-root", str(target), "--json"],
                    cwd=ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertLessEqual(len(proc.stderr.splitlines()), 3, proc.stderr)
                self.assertNotIn(str(Path.home()), proc.stdout)
                self.assertNotIn(str(Path.home()), proc.stderr)
                self.assertIn("~", proc.stdout)
                payload = json.loads(proc.stdout)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["schema"], "repo-kit-cli-error/v1")
                self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc.stderr)

            standalone_ok = subprocess.run(
                [*standalone, "--dev-root", str(root), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            wrapper_ok = subprocess.run(
                [*wrapper, "--dev-root", str(root), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(standalone_ok.returncode, 0, standalone_ok.stderr)
            self.assertEqual(wrapper_ok.returncode, 0, wrapper_ok.stderr)
            self.assertEqual(json.loads(standalone_ok.stdout), json.loads(wrapper_ok.stdout))

    def test_pr_facts_conflicting_and_valid_selectors_have_subprocess_parity(self) -> None:
        gh_payload = {
            "number": 42,
            "title": "Facts only",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "mergedAt": None,
            "mergeCommit": None,
            "headRefName": "feature/facts",
            "headRefOid": "a" * 40,
            "url": "https://github.com/org/repo/pull/42",
            "statusCheckRollup": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            gh = bin_dir / "gh"
            gh.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                f"print(json.dumps({gh_payload!r}))\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            env = os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            commands = [
                [sys.executable, str(ROOT / "skills/repo-kit/scripts/pr_facts.py")],
                [sys.executable, str(AUDITOR_PATH), "pr-facts"],
            ]

            for prefix in commands:
                conflict = subprocess.run(
                    [*prefix, "1", "--pr", "392", "--repo", "org/repo", "--json"],
                    cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                )
                self.assertEqual(conflict.returncode, 2, conflict.stderr)
                self.assertLessEqual(len(conflict.stderr.splitlines()), 3, conflict.stderr)
                self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", conflict.stderr)
                payload = json.loads(conflict.stdout)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["schema"], "repo-kit/pr-facts/v1")
                self.assertEqual(payload["gate_tier"], "soft_advisory_exit_0")
                self.assertEqual(payload["error"]["code"], "ambiguous_selector")

            successful = [
                subprocess.run(
                    [*prefix, "--pr", "42", "--repo", "org/repo", "--json"],
                    cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                )
                for prefix in commands
            ]
            self.assertTrue(all(proc.returncode == 0 for proc in successful), successful)
            self.assertEqual(
                json.loads(successful[0].stdout),
                json.loads(successful[1].stdout),
            )

            gh.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "import sys\n"
                "print('failed under ' + os.environ['HOME'], file=sys.stderr)\n"
                "raise SystemExit(1)\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            for prefix in commands:
                failed = subprocess.run(
                    [*prefix, "--pr", "42", "--repo", "org/repo", "--json"],
                    cwd=ROOT, env=env, capture_output=True, text=True, check=False,
                )
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertNotIn(str(Path.home()), failed.stdout)
                self.assertNotIn(str(Path.home()), failed.stderr)
                self.assertEqual(json.loads(failed.stdout)["error"]["code"], "gh_query_failed")

    def test_sync_all_scope_exemptions_and_explicit_repo_counter_case(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dev"
            root.mkdir()
            provider = _init_real_git_repo(root / "shared-ci", "https://github.com/testowner/shared-ci.git")
            for relative, content in {
                "templates/scripts/verify": "#!/usr/bin/env bash\n",
                "templates/githooks/pre-push": "#!/usr/bin/env bash\n",
                "templates/repo-contract.json": '{"schema": 1, "shared_ci": "PLACEHOLDER"}\n',
            }.items():
                path = provider / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            subprocess.run(["git", "-C", str(provider), "add", "."], check=True)
            subprocess.run(["git", "-C", str(provider), "commit", "-qm", "templates"], check=True)
            _init_real_git_repo(root / "exempt-upstream", "https://github.com/external/exempt-upstream.git")
            committed_exempt = _init_real_git_repo(root / "exempt-non-contract", "https://github.com/testowner/exempt-non-contract.git")
            _commit_as(committed_exempt, name="testowner", email="testowner@users.noreply.github.com")
            standalone = _init_real_git_repo(root / "user-skills", "https://github.com/testowner/user-skills.git")
            _write_exec(standalone / "scripts" / "verify", "#!/usr/bin/env bash\necho verify\n")
            _write_exec(standalone / "scripts" / "hooks" / "pre-push", "#!/usr/bin/env bash\necho push\n")
            _commit_as(standalone, name="testowner", email="testowner@users.noreply.github.com")
            owned = _init_real_git_repo(root / "owned-app", "https://github.com/testowner/owned-app.git")
            (owned / ".github" / "workflows").mkdir(parents=True)
            (owned / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            (owned / "src").mkdir()
            report = REPO_SYNC.sync_repositories(dev_root=root, shared_ci_dir=provider)
            self.assertEqual(report["exempt_skipped_count"], 2)
            self.assertEqual(
                report["exempt_skipped_repos"],
                ["exempt-non-contract", "exempt-upstream"],
            )
            self.assertEqual([entry["repo"] for entry in report["sync_plan"]], ["owned-app"])

            explicit = REPO_SYNC.sync_repositories(
                dev_root=root, shared_ci_dir=provider, repos="exempt-upstream"
            )
            self.assertEqual(explicit["exempt_skipped_count"], 0)
            self.assertEqual([entry["repo"] for entry in explicit["sync_plan"]], ["exempt-upstream"])

    def test_sync_all_compaction_preserves_metadata_and_full_counter_case(self) -> None:
        payload = {
            "ok": True,
            "schema": "repo-kit-sync-all/v1",
            "skill": "repo-kit",
            "subcommand": "sync-all",
            "shared_ci_dir": "/development/shared-ci",
            "shared_ci_head_sha": "a" * 40,
            "repos_scanned": 400,
            "drift_count": 400,
            "needs_sync_count": 400,
            "needs_adopt_count": 60,
            "needs_adopt": [
                {
                    "repo": f"legacy-{index}",
                    "repo_path": "/development/" + ("y" * 120),
                    "reason": "missing_v1_contract_guide",
                    "guide": "docs/repository-guide.md",
                    "remediation": "run repo-kit adopt first",
                }
                for index in range(60)
            ],
            "applied": False,
            "synced_count": 0,
            "synced_repos": [],
            "exempt_skipped_count": 0,
            "exempt_skipped_repos": [],
            "sync_plan": [
                {
                    "repo": f"repo-{index}",
                    "repo_path": "/development/" + ("x" * 120),
                    "rules": ["RG-001", "RG-006"],
                    "planned_actions": [{"action": "copy_missing", "target": "scripts/verify", "template_source": "x" * 120}],
                    "target_sha": "b" * 40,
                }
                for index in range(400)
            ],
        }
        compact = REPO_SYNC._compact_sync_report(payload)
        self.assertTrue(compact["summary_compacted"])
        self.assertLessEqual(len(json.dumps(compact, ensure_ascii=False, indent=2).encode()), 15_000)
        for key in (
            "ok", "schema", "skill", "subcommand", "shared_ci_dir", "shared_ci_head_sha",
            "repos_scanned", "drift_count", "needs_sync_count", "needs_adopt_count",
            "needs_adopt", "applied", "synced_count", "synced_repos",
        ):
            self.assertIn(key, compact)
        self.assertEqual(compact["sync_plan_total"], 400)
        self.assertEqual(compact["needs_adopt_count"], 60)
        self.assertGreater(compact["sync_plan_truncated"], 0)
        self.assertGreater(compact["needs_adopt_truncated"], 0)
        full = REPO_SYNC._compact_sync_report(payload, full=True)
        self.assertEqual(len(full["sync_plan"]), 400)
        self.assertEqual(len(full["needs_adopt"]), 60)
        self.assertNotIn("summary_compacted", full)

    def test_sync_all_needs_adopt_guard_and_v1_atomic_linkage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dev"
            root.mkdir()
            provider = _init_real_git_repo(root / "shared-ci", "https://github.com/LeePepe/shared-ci.git")
            old_verify = (
                "#!/usr/bin/env bash\n"
                'shared_ci="${SHARED_CI:-$root/.shared-ci}"\n'
                'context() { python3 -I -B "$shared_ci/scripts/context/_context.py" "$@"; }\n'
                'for layer in $layers; do\n'
                '    context run "$layer" --mode "$mode"\n'
                "done\n"
            )
            new_verify = (
                "#!/usr/bin/env bash\n"
                'shared_ci="${SHARED_CI:-$root/.shared-ci}"\n'
                'context() { python3 -I -B "$shared_ci/scripts/context/_context.py" "$@"; }\n'
                'if [ -n "$layers" ]; then\n'
                '    context run $layers --mode "$mode"\n'
                "fi\n"
            )
            for relative, content in {
                "templates/scripts/verify": old_verify,
                "templates/githooks/pre-push": '#!/usr/bin/env bash\nexec "$(git rev-parse --show-toplevel)/scripts/verify"\n',
                "templates/repo-contract.json": '{"schema": 1, "guide": "docs/repository-guide.md", "shared_ci": "<40-char-sha>", "dependencies": {}}\n',
            }.items():
                path = provider / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            subprocess.run(["git", "-C", str(provider), "add", "."], check=True)
            subprocess.run(["git", "-C", str(provider), "commit", "-qm", "old-templates"], check=True)
            old_sha = subprocess.check_output(["git", "-C", str(provider), "rev-parse", "HEAD"], text=True).strip()

            (provider / "templates/scripts/verify").write_text(new_verify, encoding="utf-8")
            subprocess.run(["git", "-C", str(provider), "add", "templates/scripts/verify"], check=True)
            subprocess.run(["git", "-C", str(provider), "commit", "-qm", "parallel-verify"], check=True)
            new_sha = subprocess.check_output(["git", "-C", str(provider), "rev-parse", "HEAD"], text=True).strip()
            self.assertNotEqual(old_sha, new_sha)

            # 1. Unmigrated legacy repo (AGENTS.md + workflows, no contract or guide) -> needs_adopt, zero writes
            legacy = _init_real_git_repo(root / "legacy-app", "https://github.com/LeePepe/legacy-app.git")
            (legacy / "AGENTS.md").write_text("# Legacy instructions\n", encoding="utf-8")
            (legacy / ".github" / "workflows").mkdir(parents=True)
            (legacy / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
            _commit_as(legacy, name="testowner", email="testowner@users.noreply.github.com")

            # 2. Adopted v1 contract repo -> atomic update of contract, workflows, AGENTS.md, managed verify & .shared-ci
            adopted = _init_real_git_repo(root / "adopted-kit", "https://github.com/LeePepe/adopted-kit.git")
            (adopted / "docs").mkdir(parents=True)
            (adopted / "docs" / "repository-guide.md").write_text("# Guide\n", encoding="utf-8")
            (adopted / ".github" / "workflows").mkdir(parents=True)
            (adopted / ".github" / "repo-contract.json").write_text(
                json.dumps(
                    {"schema": 1, "guide": "docs/repository-guide.md", "shared_ci": old_sha, "dependencies": {}},
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            (adopted / ".github" / "workflows" / "ci.yml").write_text(
                f"jobs:\n  quality:\n    uses: LeePepe/shared-ci/.github/workflows/quality.yml@{old_sha}\n",
                encoding="utf-8",
            )
            (adopted / ".github" / "workflows" / "review.yaml").write_text(
                f"jobs:\n  codex:\n    uses: leepepe/shared-ci/.github/workflows/codex-review.yml@{old_sha}\n",
                encoding="utf-8",
            )
            (adopted / "AGENTS.md").write_text(
                f"- Protocol: [Agent protocol](https://github.com/LeePepe/shared-ci/blob/{old_sha}/ai/agent-protocol.md)\n"
                f"- Pin: LeePepe/shared-ci@{old_sha}\n",
                encoding="utf-8",
            )
            _write_exec(adopted / "scripts" / "verify", old_verify)
            _write_exec(
                adopted / ".githooks" / "pre-push",
                '#!/usr/bin/env bash\nexec "$(git rev-parse --show-toplevel)/scripts/verify"\n',
            )
            _commit_as(adopted, name="testowner", email="testowner@users.noreply.github.com")
            local_shared_ci = adopted / ".shared-ci"
            local_shared_ci.mkdir()
            subprocess.run(["git", "-C", str(local_shared_ci), "init", "-q"], check=True)
            subprocess.run(
                ["git", "-C", str(local_shared_ci), "fetch", "-q", "--depth=1", str(provider), old_sha],
                check=True,
            )
            subprocess.run(["git", "-C", str(local_shared_ci), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)

            # 3. Adopted repo with custom scripts/verify and dirty .shared-ci -> preserves both
            custom_adopted = _init_real_git_repo(root / "custom-adopted", "https://github.com/LeePepe/custom-adopted.git")
            (custom_adopted / "docs").mkdir(parents=True)
            (custom_adopted / "docs" / "repository-guide.md").write_text("# Guide\n", encoding="utf-8")
            (custom_adopted / ".github").mkdir(parents=True)
            (custom_adopted / ".github" / "repo-contract.json").write_text(
                json.dumps(
                    {"schema": 1, "guide": "docs/repository-guide.md", "shared_ci": old_sha, "dependencies": {}},
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            custom_verify = "#!/usr/bin/env bash\necho custom-verify\n"
            _write_exec(custom_adopted / "scripts" / "verify", custom_verify)
            _write_exec(
                custom_adopted / ".githooks" / "pre-push",
                '#!/usr/bin/env bash\nexec "$(git rev-parse --show-toplevel)/scripts/verify"\n',
            )
            dirty_cache = custom_adopted / ".shared-ci"
            dirty_cache.mkdir()
            subprocess.run(["git", "-C", str(dirty_cache), "init", "-q"], check=True)
            subprocess.run(
                ["git", "-C", str(dirty_cache), "fetch", "-q", "--depth=1", str(provider), old_sha],
                check=True,
            )
            subprocess.run(["git", "-C", str(dirty_cache), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
            (dirty_cache / "untracked.txt").write_text("dirty\n", encoding="utf-8")

            dry = REPO_SYNC.sync_repositories(dev_root=root, shared_ci_dir=provider, apply=False)
            self.assertEqual(dry["needs_adopt_count"], 1)
            self.assertEqual(dry["needs_adopt"][0]["repo"], "legacy-app")
            self.assertEqual(dry["needs_adopt"][0]["reason"], "missing_v1_contract_guide")
            self.assertEqual({item["repo"] for item in dry["sync_plan"]}, {"adopted-kit", "custom-adopted"})

            applied = REPO_SYNC.sync_repositories(dev_root=root, shared_ci_dir=provider, apply=True)
            self.assertEqual(applied["needs_adopt_count"], 1)
            self.assertFalse((legacy / ".github" / "repo-contract.json").exists())
            self.assertFalse((legacy / "scripts" / "verify").exists())

            self.assertEqual(
                json.loads((adopted / ".github" / "repo-contract.json").read_text(encoding="utf-8"))["shared_ci"],
                new_sha,
            )
            self.assertIn(f"quality.yml@{new_sha}", (adopted / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
            self.assertIn(
                f"leepepe/shared-ci/.github/workflows/codex-review.yml@{new_sha}",
                (adopted / ".github" / "workflows" / "review.yaml").read_text(encoding="utf-8"),
            )
            agents_updated = (adopted / "AGENTS.md").read_text(encoding="utf-8")
            self.assertNotIn(old_sha, agents_updated)
            self.assertEqual(agents_updated.count(new_sha), 2)
            self.assertEqual((adopted / "scripts" / "verify").read_text(encoding="utf-8"), new_verify)
            self.assertEqual((adopted / "scripts" / "verify").stat().st_mode & 0o777, 0o755)
            synced_head = subprocess.check_output(
                ["git", "-C", str(local_shared_ci), "rev-parse", "HEAD"], text=True
            ).strip()
            self.assertEqual(synced_head, new_sha)

            # Custom verify & dirty .shared-ci preserved untouched
            self.assertEqual((custom_adopted / "scripts" / "verify").read_text(encoding="utf-8"), custom_verify)
            dirty_head = subprocess.check_output(
                ["git", "-C", str(dirty_cache), "rev-parse", "HEAD"], text=True
            ).strip()
            self.assertEqual(dirty_head, old_sha)
            custom_entry = next(item for item in applied["sync_plan"] if item["repo"] == "custom-adopted")
            self.assertEqual(custom_entry.get("shared_ci_checkout_note"), "preserved_dirty_local_shared_ci")

            # Idempotent second run
            second = REPO_SYNC.sync_repositories(dev_root=root, shared_ci_dir=provider, apply=False)
            self.assertEqual(second["sync_plan"], [])
            self.assertEqual(second["needs_adopt_count"], 1)

    def test_pr_facts_and_sync_all_cli_flag_parity_counter_cases(self) -> None:
        commands = [
            [str(AUDITOR_PATH), "pr-facts", "--pr", "not-a-number", "--worktree", str(ROOT), "--summary", "--full", "--no-cache", "--json"],
            [str(ROOT / "skills/repo-kit/scripts/pr_facts.py"), "--pr", "not-a-number", "--worktree", str(ROOT), "--summary", "--full", "--no-cache", "--json"],
            [str(AUDITOR_PATH), "sync-all", "--root", str(ROOT), "--summary", "--full", "--no-cache", "--json"],
            [str(ROOT / "skills/repo-kit/scripts/repo_sync.py"), "--dir", str(ROOT), "--summary", "--full", "--no-cache", "--json"],
            [str(ROOT / "skills/repo-kit/scripts/repo_sync.py"), "--dir", str(ROOT), "--shared-ci-dir", "/nonexistent", "--json"],
        ]
        for command in commands:
            proc = subprocess.run([sys.executable, *command], cwd=ROOT, capture_output=True, text=True, check=False)
            self.assertIn(proc.returncode, (0, 1, 2), (command, proc.stderr))
            self.assertLessEqual(len(proc.stderr.splitlines()), 3, (command, proc.stderr))
            if proc.returncode == 2:
                self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc.stderr)

    def test_pr_facts_positive_and_invalid_counter_case(self) -> None:
        gh_payload = {
            "number": 42,
            "title": "Facts only",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "mergedAt": None,
            "mergeCommit": None,
            "headRefName": "feature/facts",
            "headRefOid": "a" * 40,
            "url": "https://github.com/org/repo/pull/42",
            "statusCheckRollup": [
                {"name": "unit", "conclusion": "SUCCESS"},
                {"name": "lint", "conclusion": "FAILURE"},
                {"name": "build", "status": "IN_PROGRESS"},
            ],
        }
        completed = subprocess.CompletedProcess(["gh"], 0, json.dumps(gh_payload), "")
        with mock.patch.object(AUDITOR.subprocess, "run", return_value=completed):
            report, exit_code, stderr = AUDITOR.build_pr_facts_report(pr="42", repo="org/repo")
        self.assertEqual(exit_code, 0)
        self.assertIsNone(stderr)
        self.assertEqual(report["check_counts"], {"total": 3, "passed": 1, "failed": 1, "pending": 1})
        self.assertEqual(report["failed_checks"], ["lint"])
        self.assertLessEqual(len(json.dumps(report).encode("utf-8")), 20_000)

        proc = subprocess.run(
            [sys.executable, str(AUDITOR_PATH), "pr-facts", "--pr", "not-a-number", "--repo", "org/repo"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertLessEqual(len(proc.stderr.splitlines()), 3)
        self.assertIn("skills/repo-kit/references/repo-bound-skills-and-gates.md", proc.stderr)


if __name__ == "__main__":
    unittest.main()
