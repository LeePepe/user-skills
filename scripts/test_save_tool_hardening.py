#!/usr/bin/env python3
"""Regression tests for save-tool Valve 1 hardening."""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skills" / "save-tool" / "scripts"
SEARCH_SCRIPT = SCRIPTS_DIR / "tool_vault_search.py"
AUDIT_SCRIPT = SCRIPTS_DIR / "tool_vault_audit.py"


def _load(name: str, path: Path):
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SEARCH = _load("test_save_tool_search_hardening", SEARCH_SCRIPT)
AUDIT = _load("test_save_tool_audit_hardening", AUDIT_SCRIPT)


class SaveToolHardeningTests(unittest.TestCase):
    def _write_valid_vault(self, root: Path) -> Path:
        vault = root / "collected-tools"
        vault.mkdir()
        (vault / "README.md").write_text(
            "# Collected Tools\n\n| file | kind | summary |\n|---|---|---|\n| alpha.md | library | Alpha |\n",
            encoding="utf-8",
        )
        (vault / "alpha.md").write_text(
            "# Alpha\n\n- link: https://github.com/Example/Alpha\n\n## 実際に使ったメモ\n\n- pending\n",
            encoding="utf-8",
        )
        return vault

    def test_canonicalize_github_url_and_external_urls(self) -> None:
        canonical = AUDIT.canonicalize_github_url
        expected = "https://github.com/Owner/Repo"
        self.assertEqual(canonical("https://github.com/Owner/Repo/tree/main/src"), expected)
        self.assertEqual(canonical("https://github.com/Owner/Repo/blob/main/README.md?plain=1#x"), expected)
        self.assertEqual(canonical("https://github.com/Owner/Repo.git"), expected)
        self.assertEqual(canonical("https://github.com/Owner/Repo/?tab=readme-ov-file#readme"), expected)
        self.assertEqual(canonical("https://example.com/docs///"), "https://example.com/docs")

    def test_validate_tool_vault_accepts_clean_indexed_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._write_valid_vault(Path(tmp))
            result = AUDIT.validate_tool_vault(vault, assert_dir_fn=SEARCH._assert_collected_tools_dir)
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "ok")
            self.assertTrue(result["zero_execution"])
            self.assertEqual(result["notes_checked"], 1)
            self.assertEqual(result["findings"], [])

    def test_validate_tool_vault_reports_all_safety_and_index_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = self._write_valid_vault(Path(tmp))
            (vault / "alpha.md").write_text(
                "# Alpha\n- link: https://github.com/Example/Alpha/tree/main\n"
                "- local: /" + "Users/alice/private/file" + "\n- setup: `npm install alpha`\n",
                encoding="utf-8",
            )
            (vault / "beta.md").write_text(
                "# Beta\n- link: https://github.com/example/alpha.git\n\n## 実際に使ったメモ\n",
                encoding="utf-8",
            )
            result = AUDIT.validate_tool_vault(vault, assert_dir_fn=SEARCH._assert_collected_tools_dir)
            self.assertFalse(result["ok"])
            codes = {item["code"] for item in result["findings"]}
            self.assertTrue({
                "duplicate_repo_url",
                "uncanonicalized_github_url",
                "unindexed_note",
                "missing_usage_notes_section",
                "local_path_leak",
                "forbidden_install_command",
            }.issubset(codes))

    def test_validate_tool_vault_rejects_cross_vault_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            design_dir = Path(tmp) / "design-studio" / "vault"
            design_dir.mkdir(parents=True)
            with self.assertRaises(SEARCH.VaultIsolationError):
                AUDIT.validate_tool_vault(design_dir, assert_dir_fn=SEARCH._assert_collected_tools_dir)

    def test_validate_cli_exit_codes_and_bounded_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = self._write_valid_vault(base)
            ok = subprocess.run(
                [sys.executable, str(SEARCH_SCRIPT), "validate", "--vault-dir", str(vault), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertLessEqual(len(ok.stdout.encode("utf-8")), 12_000)
            self.assertTrue(json.loads(ok.stdout)["ok"])

            for idx in range(120):
                (vault / f"noise-{idx:03d}.md").write_text("# Noise\n", encoding="utf-8")
            bad = subprocess.run(
                [sys.executable, str(SEARCH_SCRIPT), "validate", "--vault-dir", str(vault), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad.returncode, 1)
            self.assertLessEqual(len(bad.stdout.encode("utf-8")), 12_000)
            self.assertFalse(json.loads(bad.stdout)["ok"])

            isolated = base / "design-vault"
            isolated.mkdir()
            denied = subprocess.run(
                [sys.executable, str(SEARCH_SCRIPT), "validate", "--vault-dir", str(isolated), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(denied.returncode, 1)
            self.assertEqual(json.loads(denied.stdout)["status"], "vault_isolation_error")

    def test_zero_execution_ast_and_line_budgets(self) -> None:
        for path in (SEARCH_SCRIPT, AUDIT_SCRIPT):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imports = {
                alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.Import)
                for alias in node.names
            } | {
                node.module or ""
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
            }
            self.assertNotIn("subprocess", imports)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, {"system", "popen", "execv", "execve", "spawnv"})
        self.assertLessEqual(len(SEARCH_SCRIPT.read_text(encoding="utf-8").splitlines()), 200)
        for path in (SCRIPTS_DIR).rglob("*.py"):
            self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 500, str(path))


if __name__ == "__main__":
    unittest.main()
