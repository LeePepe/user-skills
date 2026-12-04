"""Focused regression tests for modular digest_vault facade, line budgets, CLI, and eval drawer."""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FACADE_PATH = ROOT / "skills" / "knowledge-digest" / "scripts" / "digest_vault.py"
CORE_DIR = FACADE_PATH.parent / "digest_vault_core"
EVAL_DRAWER_PATH = ROOT / "skills" / "knowledge-digest" / "references" / "eval-cases.json"
PLUGIN_PATH = ROOT / "skills" / "knowledge-digest" / ".claude-plugin" / "plugin.json"


def load_facade(module_name: str = "test_knowledge_digest_modular_facade"):
    spec = importlib.util.spec_from_file_location(module_name, FACADE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class KnowledgeDigestModularTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_facade()

    def test_facade_and_core_line_caps_and_anti_cheat_redlines(self) -> None:
        facade_source = FACADE_PATH.read_text(encoding="utf-8")
        self.assertLessEqual(len(facade_source.splitlines()), 90)
        self.assertIn("str(Path(__file__).resolve().parent)", facade_source)

        core_files = sorted(CORE_DIR.glob("*.py"))
        self.assertGreaterEqual(len(core_files), 5)

        forbidden_calls = {"zlib", "base64", "exec", "eval"}
        for py_file in [FACADE_PATH, *core_files]:
            source = py_file.read_text(encoding="utf-8")
            line_count = len(source.splitlines())
            self.assertLessEqual(line_count, 750, f"{py_file.name} exceeds 750 lines ({line_count})")
            # Anti-cheat: forbid zlib/base64/exec/eval imports or calls, and horizontal ';' statement packing
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden_calls, py_file.name)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], forbidden_calls, py_file.name)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"exec", "eval"}, py_file.name)
            for idx, raw_line in enumerate(source.splitlines(), 1):
                code_part = raw_line.split("#", 1)[0]
                if ";" in code_part and not any(q in code_part for q in ('"', "'")):
                    self.fail(f"Horizontal semicolon packing detected at {py_file.name}:{idx}")

    def test_skill_runtime_relative_symlink_and_plugin_version(self) -> None:
        runtime_link = FACADE_PATH.parent / "skill_runtime"
        self.assertTrue(runtime_link.is_symlink())
        self.assertEqual(runtime_link.readlink(), Path("../../skill-contract/scripts/skill_runtime"))
        self.assertIs(self.mod.SF_DATALESS, self.mod.RUNTIME_SF_DATALESS)
        self.assertTrue(hasattr(self.mod, "SelfDisclosingArgumentParser"))

        plugin = json.loads(PLUGIN_PATH.read_text(encoding="utf-8"))
        parts = [int(part) for part in str(plugin["version"]).split(".")]
        self.assertEqual(len(parts), 3)
        self.assertGreater(tuple(parts), (1, 0, 0))

    def test_importlib_symbol_compatibility_and_mock_patch_propagation(self) -> None:
        expected_symbols = (
            "archive_card",
            "discover_topics",
            "handle_learning_event",
            "publish_blog",
            "precheck_card",
            "reconcile_learning_state",
            "infer_topic_track",
            "load_card_templates",
            "render_concept_card_markdown",
            "render_dual_zone_digest_issue",
            "validate_dc006_to_008",
            "validate_proposal_record",
            "DAILY_LINEAR_FOOTER",
            "_append_valid_proposal",
            "_daily_description_keys",
            "_daily_digest_markdown",
            "_existing_vault_corpus",
            "_inspect_vault_coverage",
            "_learning_brief",
            "_legacy_automated_learning_brief",
            "_linear_transport_from_repo",
            "_load_helper_module",
            "_load_issue_brief_module",
            "_load_topic_ledger",
            "_merge_daily_digest_description",
            "_normalize_source_uri",
            "_reconcile_collected_tools_entities",
            "_rerank_candidates_r09",
            "_save_topic_ledger",
            "_scan_git_tech_stack_candidates",
            "_upsert_linear_daily_issue",
            "main",
        )
        for symbol in expected_symbols:
            self.assertTrue(hasattr(self.mod, symbol), f"missing re-exported symbol: {symbol}")

        core = self.mod._core
        canonical_discover = self.mod._CANONICAL["discover_topics"]
        canonical_corpus = self.mod._CANONICAL["_existing_vault_corpus"]

        with mock.patch.object(self.mod, "discover_topics", return_value={"ok": False, "error": "patched"}):
            self.assertEqual(self.mod.main(["discover-topics", "--no-git"]), 1)
            # Even inside the patch block, after main() returns, core bindings must already be restored!
            self.assertIs(core.discover_topics, canonical_discover)
            self.assertIs(core._cli.discover_topics, canonical_discover)

        # Direct core.main() after patch exit must run the real implementation, not a stale mock
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            tools = Path(tmp) / "tools"
            vault.mkdir()
            tools.mkdir()
            self.assertEqual(
                core.main([
                    "discover-topics",
                    "--no-git",
                    "--vault-dir",
                    str(vault),
                    "--collected-tools-dir",
                    str(tools),
                    "--proposals-path",
                    str(Path(tmp) / "proposals.jsonl"),
                ]),
                0,
            )

            # Exception path must also restore core/package bindings in finally
            with mock.patch.object(self.mod, "_existing_vault_corpus", side_effect=RuntimeError("unhandled_boom")):
                with self.assertRaisesRegex(RuntimeError, "unhandled_boom"):
                    self.mod.discover_topics(
                        top=1,
                        vault_dir=vault,
                        collected_tools_dir=tools,
                        git_roots=(),
                        proposals_path=Path(tmp) / "proposals.jsonl",
                    )
                self.assertIs(core._existing_vault_corpus, canonical_corpus)
                self.assertIs(core._discovery._existing_vault_corpus, canonical_corpus)
            self.assertIs(core._existing_vault_corpus, canonical_corpus)

            # Reentrant nested calls across two independently loaded spec_from_file_location facades
            facade_b = load_facade("test_knowledge_digest_modular_facade_b")
            observed: list[str] = []

            def outer_corpus(_vault_dir: Path) -> str:
                observed.append(f"before_inner:{core._existing_vault_corpus is active_mock}")
                # Unpatched facade_b re-enters core; it sees canonical corpus during its own call
                inner_res = facade_b.discover_topics(
                    top=1,
                    vault_dir=vault,
                    collected_tools_dir=tools,
                    git_roots=(),
                    proposals_path=Path(tmp) / "inner.jsonl",
                )
                observed.append(f"inner_status:{inner_res['status']}")
                # Once facade_b returns, outer facade's active patch binding must be restored!
                observed.append(f"after_inner:{core._existing_vault_corpus is active_mock}")
                return ""

            with mock.patch.object(self.mod, "_existing_vault_corpus", side_effect=outer_corpus) as active_mock:
                outer_res = self.mod.discover_topics(
                    top=1,
                    vault_dir=vault,
                    collected_tools_dir=tools,
                    git_roots=(),
                    proposals_path=Path(tmp) / "outer.jsonl",
                )
            self.assertTrue(outer_res["ok"])
            self.assertEqual(
                observed,
                ["before_inner:True", "inner_status:no_new_topic", "after_inner:True"],
            )
            self.assertIs(core._existing_vault_corpus, canonical_corpus)

    def test_cli_positive_and_counter_case_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "knowledge-vault"
            card = root / "sample-card.md"
            card.write_text(
                self.mod.render_concept_card_markdown(
                    {"slug": "modular-vault-smoke", "title": "Modular Vault Smoke", "category": "工程与设计", "excerpt": "smoke"},
                    updated_date="2026-11-25",
                ),
                encoding="utf-8",
            )
            arch = subprocess.run(
                [
                    sys.executable,
                    str(FACADE_PATH),
                    "archive",
                    "--slug",
                    "modular-vault-smoke",
                    "--category",
                    "工程与设计",
                    "--title",
                    "Modular Vault Smoke",
                    "--file",
                    str(card),
                    "--vault-dir",
                    str(vault),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(arch.returncode, 0, arch.stderr)
            archived_payload = json.loads(arch.stdout)
            self.assertTrue(archived_payload["ok"])

            precheck_ok = subprocess.run(
                [
                    sys.executable,
                    str(FACADE_PATH),
                    "precheck-card",
                    "--file",
                    archived_payload["card_path"],
                    "--vault-dir",
                    str(vault),
                    "--require-index",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(precheck_ok.returncode, 0, precheck_ok.stderr)
            self.assertTrue(json.loads(precheck_ok.stdout)["ok"])

            bad_quota = subprocess.run(
                [sys.executable, str(FACADE_PATH), "discover-topics", "--top", "0", "--no-git", "--vault-dir", str(vault)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_quota.returncode, 1)
            self.assertEqual(json.loads(bad_quota.stdout)["status"], "invalid_quota")

            bad_flag = subprocess.run(
                [sys.executable, str(FACADE_PATH), "--unknown-modular-flag"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_flag.returncode, 2)
            self.assertIn("skills/knowledge-digest/references/templates.md", bad_flag.stderr)

            # publish_blog persists new article entry to blog_repo/learn/articles-manifest.json on disk
            blog_repo = root / "blog"
            (blog_repo / "learn").mkdir(parents=True)
            (blog_repo / "assets").mkdir(parents=True)
            (blog_repo / "assets" / "blog.css").write_text(".prose { max-width: 68ch; }\n", encoding="utf-8")
            (blog_repo / "learn" / "articles-manifest.json").write_text("[]\n", encoding="utf-8")
            (blog_repo / "build_site.py").write_text(
                "from pathlib import Path\n"
                "REPO_ROOT = Path(__file__).resolve().parent\n"
                "LEARN_DIR = REPO_ROOT / 'learn'\n"
                "THOUGHTS_DIR = REPO_ROOT / 'thoughts'\n"
                "VAULT_DIR = REPO_ROOT / 'vault'\n"
                "VAULT_THOUGHTS_DIR = VAULT_DIR / 'thoughts'\n"
                "LEARN_ARTICLES = []\n"
                "def main():\n"
                "    for art in LEARN_ARTICLES:\n"
                "        out = LEARN_DIR / art['slug'] / 'index.html'\n"
                "        out.parent.mkdir(parents=True, exist_ok=True)\n"
                "        out.write_text('<!doctype html><html data-lp-theme=\"light\"><head><link rel=\"stylesheet\" href=\"/assets/colors.css\"><link rel=\"stylesheet\" href=\"/assets/strata-theme.css\"><link rel=\"stylesheet\" href=\"/assets/blog.css\"><script src=\"/assets/theme.js\"></script></head><body><header class=\"site-header shell\"><div class=\"site-header__bar\"><a href=\"/learn/\">Learn</a><button data-theme-option=\"light\">L</button><button data-theme-option=\"dark\">D</button><button data-theme-option=\"system\">S</button></div></header><main class=\"post-layout\"><article class=\"card article\"><div class=\"prose\"><p>ok</p></div></article><aside class=\"toc\"></aside></main></body></html>', encoding='utf-8')\n",
                encoding="utf-8",
            )
            pub_res = self.mod.publish_blog(slug="modular-vault-smoke", blog_repo=blog_repo, vault_dir=vault, mode="observe")
            self.assertTrue(pub_res["ok"])
            manifest_disk = json.loads((blog_repo / "learn" / "articles-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual([item["slug"] for item in manifest_disk], ["modular-vault-smoke"])

    def test_eval_drawer_cap_and_counter_case_ratio(self) -> None:
        doc = json.loads(EVAL_DRAWER_PATH.read_text(encoding="utf-8"))
        active = doc.get("active_cases", [])
        self.assertGreater(len(active), 0)
        self.assertLessEqual(len(active), 15)
        counter_cases = [
            c
            for c in active
            if "negative_cmd" in c
            or int(c.get("expect_exit", 0) or 0) != 0
            or "counter-case" in (c.get("tags") or [])
        ]
        self.assertGreaterEqual(len(counter_cases) / len(active), 0.25)


if __name__ == "__main__":
    unittest.main()
