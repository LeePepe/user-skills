#!/usr/bin/env python3
"""Focused regressions for agent-bootstrap hub resolution and symlink checks."""
from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/agent-bootstrap/scripts/bootstrap_hub.py"


def _load_bootstrap():
    spec = importlib.util.spec_from_file_location("agent_bootstrap_hub_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class AgentBootstrapHubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bootstrap = _load_bootstrap()

    def _fixture(self, root: Path) -> tuple[Path, Path, Path]:
        home = root / "home"
        dev = root / "development"
        vault = root / "personal"
        home.mkdir(parents=True)
        dev.mkdir(parents=True)
        vault.mkdir(parents=True)
        return home, dev, vault

    @staticmethod
    def _skill(root: Path, name: str) -> Path:
        skill = root / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
        return skill

    def test_default_root_prefers_canonical_dev_tree_from_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home, dev, vault = self._fixture(Path(raw))
            canonical = dev / "user-skills"
            skill = self._skill(canonical, "alpha")

            mounted = self.bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
                sync_clients=False,
            )
            verified = self.bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
                require_mounted=True,
                sync_clients=False,
            )

            self.assertTrue(mounted["ok"], mounted["issues"])
            self.assertTrue(verified["ok"], verified["issues"])
            self.assertEqual(verified["canonical_skills_count"], 1)
            self.assertEqual((home / ".agents/skills/alpha").resolve(), skill.resolve())
            self.assertFalse((home / ".agents/skills/alpha").resolve().is_relative_to(self.bootstrap.REPO_ROOT))

    def test_explicit_root_overrides_and_missing_canonical_root_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            home, dev, vault = self._fixture(root)
            canonical = dev / "user-skills"
            self._skill(canonical, "alpha")
            override = root / "override"
            self._skill(override, "beta")

            self.assertEqual(
                self.bootstrap._resolve_user_skills_root(dev, override),
                override,
            )
            self.bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=override,
                personal_vault_root=vault,
                sync_clients=False,
            )
            self.assertTrue((home / ".agents/skills/beta").exists())
            self.assertFalse((home / ".agents/skills/alpha").exists())
            dev_without_canonical = root / "other-development"
            dev_without_canonical.mkdir()
            self.assertEqual(
                self.bootstrap._resolve_user_skills_root(dev_without_canonical, None),
                self.bootstrap.REPO_ROOT,
            )

    def test_custom_home_path_formats_agents_dir_without_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home, dev, vault = self._fixture(Path(raw) / "home-parent")
            canonical = dev / "user-skills"
            self._skill(canonical, "alpha")

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = self.bootstrap.main([
                    "verify",
                    "--home-dir", str(home),
                    "--dev-dir", str(dev),
                    "--personal-vault-root", str(vault),
                    "--no-sync-clients",
                    "--json",
                ])
            payload = json.loads(stdout.getvalue())

            self.assertEqual(exit_code, 0)
            self.assertEqual(payload["agents_dir"], "~/.agents")
            self.assertNotIn("~s", payload["agents_dir"])

    def test_broken_client_links_fail_verify_then_mount_heals_them(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home, dev, vault = self._fixture(Path(raw))
            canonical = dev / "user-skills"
            self._skill(canonical, "alpha")
            self.bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
            )

            copilot_link = home / ".copilot/skills/alpha"
            copilot_link.unlink()
            missing_target = dev / "missing-alpha"
            copilot_link.symlink_to(missing_target, target_is_directory=True)
            claude_profile = home / ".claude/CLAUDE.md"
            claude_profile.unlink()
            claude_profile.symlink_to(vault / "missing-profile")

            broken = self.bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
            )
            self.assertFalse(broken["ok"])
            self.assertEqual(
                broken["broken_client_links"],
                [".claude/CLAUDE.md", ".copilot/skills/alpha"],
            )
            self.assertTrue(any("broken client symlinks" in issue for issue in broken["issues"]))

            healed = self.bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
            )
            self.assertTrue(healed["ok"], healed["issues"])
            self.assertEqual(healed["broken_client_links"], [])
            self.assertTrue(copilot_link.exists())
            self.assertNotEqual(copilot_link.resolve(), missing_target.resolve(strict=False))
            self.assertTrue(claude_profile.exists())

    def test_no_sync_clients_skips_broken_links_and_preserves_external_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            home, dev, vault = self._fixture(Path(raw))
            self._skill(dev / "user-skills", "alpha")
            external = self._skill(Path(raw) / "external", "example")
            copilot_skills = home / ".copilot/skills"
            copilot_skills.mkdir(parents=True)
            (copilot_skills / "external").symlink_to(external, target_is_directory=True)
            (copilot_skills / "broken").symlink_to(dev / "missing", target_is_directory=True)

            skipped = self.bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
                sync_clients=False,
            )
            checked = self.bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                personal_vault_root=vault,
                sync_clients=True,
            )

            self.assertTrue(skipped["ok"], skipped["issues"])
            self.assertEqual(skipped["broken_client_links"], [])
            self.assertFalse(checked["ok"])
            self.assertEqual(checked["broken_client_links"], [".copilot/skills/broken"])
            self.assertTrue((copilot_skills / "external").is_symlink())
            self.assertTrue((copilot_skills / "external").exists())


if __name__ == "__main__":
    unittest.main()
