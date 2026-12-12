"""Comprehensive RG-04 CleanWorktreeManager unit tests (real temp git repo + dry_run)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from rsi_control.worktree_manager import (
    CleanWorktreeManager,
    InvalidCommitShaError,
    WorktreeError,
    validate_commit_sha,
)


def _init_temp_git_repo(repo_dir: Path) -> str:
    """Create a real temporary git repo with one clean commit and return its 40-hex lowercase SHA."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "RSI Test"], check=True)
    (repo_dir / "README.md").write_text("# Temp Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "initial commit"], check=True, capture_output=True)
    res = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


class TestCleanWorktreeManager(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = CleanWorktreeManager()

    def test_validate_commit_sha_rejects_short_upper_and_floating_refs(self) -> None:
        valid = "0123456789abcdef" * 2 + "01234567"
        self.assertEqual(validate_commit_sha(valid), valid)

        for bad in (
            "HEAD",
            "main",
            "refs/heads/main",
            "0123456789abcdef",  # too short
            "A" * 40,  # uppercase
            "g" * 40,  # non-hex
            "0" * 41,  # too long
            "",
        ):
            with self.assertRaises(InvalidCommitShaError, msg=f"Should reject {bad!r}"):
                validate_commit_sha(bad)

    def test_dry_run_returns_exact_plan_with_zero_filesystem_writes(self) -> None:
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "nonexistent-repo"
            target_dir = Path(tmp) / "planned-wt"
            receipt = self.manager.provision(repo_dir, sha, target_dir, dry_run=True)
            self.assertTrue(receipt.dry_run)
            self.assertIsNone(receipt.cleanliness)
            self.assertEqual(
                receipt.planned_commands,
                (("git", "-C", str(repo_dir), "worktree", "add", "--detach", "--", str(target_dir.resolve()), sha),),
            )
            self.assertEqual(receipt.worktree_dir, target_dir.resolve())
            # Zero filesystem writes
            self.assertFalse(target_dir.exists())
            self.assertFalse(repo_dir.exists())

            teardown_plan = self.manager.teardown(repo_dir, target_dir, dry_run=True)
            self.assertTrue(teardown_plan.dry_run)
            self.assertEqual(len(teardown_plan.commands), 2)
            self.assertFalse(target_dir.exists())

    def test_real_git_repo_provision_verify_dirty_detection_and_teardown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            wt_dir = tmp_path / "wt-clean"
            commit_sha = _init_temp_git_repo(repo_dir)

            # Provision real detached worktree
            receipt = self.manager.provision(repo_dir, commit_sha, wt_dir, dry_run=False)
            self.assertFalse(receipt.dry_run)
            self.assertTrue(wt_dir.is_dir())
            self.assertIsNotNone(receipt.cleanliness)
            assert receipt.cleanliness is not None
            self.assertTrue(receipt.cleanliness.is_clean)
            self.assertTrue(receipt.cleanliness.is_detached)
            self.assertEqual(receipt.cleanliness.head_sha, commit_sha)

            # Dirtying the worktree is detected by verify_clean
            (wt_dir / "untracked.txt").write_text("dirty\n", encoding="utf-8")
            dirty_report = self.manager.verify_clean(wt_dir)
            self.assertFalse(dirty_report.is_clean)
            self.assertTrue(any("untracked.txt" in entry for entry in dirty_report.dirty_entries))

            # Teardown removes the worktree cleanly even when dirty
            plan = self.manager.teardown(repo_dir, wt_dir, dry_run=False, force=True)
            self.assertFalse(plan.dry_run)
            self.assertFalse(wt_dir.exists())

            # Provisioning with a nonexistent SHA fails closed
            with self.assertRaises(WorktreeError):
                self.manager.provision(repo_dir, "f" * 40, tmp_path / "wt-bad", dry_run=False)
            self.assertFalse((tmp_path / "wt-bad").exists())

    def test_teardown_refuses_primary_checkout_and_dirty_worktree_when_force_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            wt_dir = tmp_path / "wt-dirty"
            commit_sha = _init_temp_git_repo(repo_dir)

            # 1. Refuses primary checkout even with force=True and force=False, without deleting anything
            for force_flag in (False, True):
                with self.assertRaises(WorktreeError):
                    self.manager.teardown(repo_dir, repo_dir, dry_run=False, force=force_flag)
                self.assertTrue(repo_dir.is_dir())
                self.assertTrue((repo_dir / "README.md").is_file())

            # 2. Refuses unregistered arbitrary directory without deleting anything
            stray_dir = tmp_path / "not-a-worktree"
            stray_dir.mkdir()
            stray_file = stray_dir / "keep.txt"
            stray_file.write_text("precious\n", encoding="utf-8")
            with self.assertRaises(WorktreeError):
                self.manager.teardown(repo_dir, stray_dir, dry_run=False, force=True)
            self.assertTrue(stray_file.is_file())

            # 3. Provision real linked worktree, dirty it, and verify force=False refuses without deleting
            self.manager.provision(repo_dir, commit_sha, wt_dir, dry_run=False)
            dirty_file = wt_dir / "uncommitted.txt"
            dirty_file.write_text("unsaved work\n", encoding="utf-8")
            with self.assertRaises(WorktreeError):
                self.manager.teardown(repo_dir, wt_dir, dry_run=False, force=False)
            self.assertTrue(wt_dir.is_dir())
            self.assertTrue(dirty_file.is_file())

            # 4. Managed worktree_root enforcement refuses linked worktree outside root
            scoped_root = tmp_path / "managed-root"
            scoped_root.mkdir()
            scoped_manager = CleanWorktreeManager(worktree_root=scoped_root)
            with self.assertRaises(WorktreeError):
                scoped_manager.teardown(repo_dir, wt_dir, dry_run=False, force=True)
            self.assertTrue(wt_dir.is_dir())

            # Cleanup with force=True succeeds on registered linked worktree
            self.manager.teardown(repo_dir, wt_dir, dry_run=False, force=True)
            self.assertFalse(wt_dir.exists())

    def test_verify_clean_rejects_subdirectory_and_primary_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            sub_in_repo = repo_dir / "subdir"
            wt_dir = tmp_path / "wt-clean"
            commit_sha = _init_temp_git_repo(repo_dir)
            # Commit a clean subdirectory so both primary and linked worktrees contain it
            sub_in_repo.mkdir()
            (sub_in_repo / "file.txt").write_text("ok\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo_dir), "add", "subdir/file.txt"], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "add subdir"], check=True, capture_output=True)
            commit_sha = subprocess.run(
                ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            self.manager.provision(repo_dir, commit_sha, wt_dir, dry_run=False)

            # Clean subdirectory of a linked worktree must be rejected
            with self.assertRaises(WorktreeError):
                self.manager.verify_clean(wt_dir / "subdir")

            # Clean primary checkout (and its subdirectory) must be rejected
            with self.assertRaises(WorktreeError):
                self.manager.verify_clean(repo_dir)
            with self.assertRaises(WorktreeError):
                self.manager.verify_clean(sub_in_repo)

            # Exact linked worktree root succeeds
            report = self.manager.verify_clean(wt_dir)
            self.assertTrue(report.is_clean)
            self.assertTrue(report.is_detached)
            self.assertEqual(report.head_sha, commit_sha)

            self.manager.teardown(repo_dir, wt_dir, dry_run=False, force=True)

    def test_teardown_uses_exact_resolved_absolute_path_after_double_dash_under_relative_suffix_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            cwd_dir = tmp_path / "caller-cwd"
            cwd_dir.mkdir()
            commit_sha = _init_temp_git_repo(repo_dir)

            # Two registered linked worktrees sharing the exact same relative suffix "shared-wt":
            # one under caller's CWD, and one under repo_root.
            wt_under_cwd = cwd_dir / "shared-wt"
            wt_under_repo = repo_dir / "shared-wt"
            self.manager.provision(repo_dir, commit_sha, wt_under_cwd, dry_run=False)
            self.manager.provision(repo_dir, commit_sha, wt_under_repo, dry_run=False)
            self.assertTrue(wt_under_cwd.is_dir())
            self.assertTrue(wt_under_repo.is_dir())

            managed = CleanWorktreeManager(worktree_root=cwd_dir)
            prev_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                # Caller passes relative Path("shared-wt"): MUST remove ONLY cwd_dir/shared-wt,
                # NEVER repo_dir/shared-wt, and command must pass "--", str(resolved).
                plan = managed.teardown(repo_dir, Path("shared-wt"), dry_run=False, force=True)
                self.assertEqual(plan.commands[0][-2:], ("--", str(wt_under_cwd.resolve())))
                self.assertFalse(wt_under_cwd.exists())
                self.assertTrue(wt_under_repo.is_dir(), "repo_dir/shared-wt must remain untouched")

                # Now create an unowned non-worktree directory at cwd_dir/shared-wt while
                # repo_dir/shared-wt is still a registered linked worktree: teardown MUST refuse!
                wt_under_cwd.mkdir()
                keep_marker = wt_under_cwd / "keep.txt"
                keep_marker.write_text("unowned\n", encoding="utf-8")
                with self.assertRaises(WorktreeError):
                    managed.teardown(repo_dir, Path("shared-wt"), dry_run=False, force=True)
                self.assertTrue(keep_marker.is_file(), "unowned cwd_dir/shared-wt must not be deleted")
                self.assertTrue(wt_under_repo.is_dir(), "repo_dir/shared-wt must not be deleted")
            finally:
                os.chdir(prev_cwd)

            # Clean up remaining linked worktree under repo_dir
            self.manager.teardown(repo_dir, wt_under_repo, dry_run=False, force=True)
            self.assertFalse(wt_under_repo.exists())

    def test_provision_relative_path_to_existing_dirty_worktree_fails_closed_without_damage_or_strays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            cwd_dir = tmp_path / "caller-cwd"
            cwd_dir.mkdir()
            commit_sha = _init_temp_git_repo(repo_dir)

            # Create an existing linked worktree under caller-cwd and dirty it with unsaved work
            existing_wt = cwd_dir / "existing-wt"
            self.manager.provision(repo_dir, commit_sha, existing_wt, dry_run=False)
            dirty_file = existing_wt / "unsaved.txt"
            dirty_file.write_text("precious unsaved changes\n", encoding="utf-8")

            # Snapshot registered worktrees before the colliding provision() call
            before_list = subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout

            managed = CleanWorktreeManager(worktree_root=cwd_dir)
            prev_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                # Caller passes relative Path("existing-wt"): MUST fail closed BEFORE git worktree add,
                # MUST NOT touch or delete existing_wt, and MUST NOT create repo_dir/existing-wt!
                with self.assertRaises(WorktreeError):
                    managed.provision(repo_dir, commit_sha, Path("existing-wt"), dry_run=False)
            finally:
                os.chdir(prev_cwd)

            self.assertTrue(existing_wt.is_dir(), "Existing dirty worktree must remain intact")
            self.assertEqual(dirty_file.read_text(encoding="utf-8"), "precious unsaved changes\n")
            self.assertFalse((repo_dir / "existing-wt").exists(), "No stray worktree may be created under repo_dir")

            after_list = subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(after_list, before_list, "Registered git worktree list must be unchanged")

            # Clean up the pre-existing dirty worktree
            self.manager.teardown(repo_dir, existing_wt, dry_run=False, force=True)
            self.assertFalse(existing_wt.exists())

    def test_provision_rejects_dangling_target_symlink_inside_worktree_root_without_creating_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            wt_root = tmp_path / "managed-wt-root"
            wt_root.mkdir()
            commit_sha = _init_temp_git_repo(repo_dir)

            # Dangling symlink inside worktree_root pointing to an unused path also inside worktree_root
            unused_target = wt_root / "unused-real-target"
            dangling_link = wt_root / "dangling-wt-link"
            os.symlink(unused_target, dangling_link)
            self.assertTrue(dangling_link.is_symlink())
            self.assertFalse(dangling_link.exists())
            self.assertFalse(unused_target.exists())

            managed = CleanWorktreeManager(worktree_root=wt_root)
            for dry_run_flag in (False, True):
                with self.assertRaises(WorktreeError) as ctx:
                    managed.provision(repo_dir, commit_sha, dangling_link, dry_run=dry_run_flag)
                self.assertIn("symlink", str(ctx.exception).lower())

            # Neither the symlink target nor any git worktree may have been created
            self.assertFalse(unused_target.exists(), "provision() must NOT create the symlink's target")
            self.assertTrue(dangling_link.is_symlink(), "dangling symlink itself must remain untouched")
            wt_list = subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertNotIn("unused-real-target", wt_list)
            self.assertNotIn("dangling-wt-link", wt_list)

    def test_teardown_rejects_live_and_dangling_symlinks_leaving_target_worktree_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            wt_root = tmp_path / "managed-wt-root"
            wt_root.mkdir()
            commit_sha = _init_temp_git_repo(repo_dir)

            managed = CleanWorktreeManager(worktree_root=wt_root)
            real_wt = wt_root / "real-linked-wt"
            managed.provision(repo_dir, commit_sha, real_wt, dry_run=False)
            marker = real_wt / "precious.txt"
            marker.write_text("keep-me\n", encoding="utf-8")

            # Live symlink inside worktree_root pointing to the registered linked worktree inside worktree_root
            live_link = wt_root / "live-wt-link"
            os.symlink(real_wt, live_link)
            self.assertTrue(live_link.is_symlink())

            # Dangling symlink inside worktree_root
            dangling_link = wt_root / "dangling-wt-link"
            os.symlink(wt_root / "nonexistent-wt", dangling_link)
            self.assertTrue(dangling_link.is_symlink())

            for link_path in (live_link, dangling_link):
                for dry_run_flag in (False, True):
                    with self.assertRaises(WorktreeError) as ctx:
                        managed.teardown(repo_dir, link_path, dry_run=dry_run_flag, force=True)
                    self.assertIn("symlink", str(ctx.exception).lower())

            # Target linked worktree and its files MUST remain completely intact
            self.assertTrue(real_wt.is_dir(), "Target linked worktree must remain intact")
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep-me\n")
            self.assertTrue(live_link.is_symlink(), "Live symlink itself must remain untouched")

            # Teardown of the actual linked worktree path still works cleanly
            managed.teardown(repo_dir, real_wt, dry_run=False, force=True)
            self.assertFalse(real_wt.exists())

    def test_teardown_and_provision_reject_symlinked_ancestor_directories_beneath_worktree_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            managed_root = tmp_path / "managed"
            group_dir = managed_root / "group"
            group_dir.mkdir(parents=True)
            commit_sha = _init_temp_git_repo(repo_dir)

            managed = CleanWorktreeManager(worktree_root=managed_root)
            peer_wt = group_dir / "peer"
            managed.provision(repo_dir, commit_sha, peer_wt, dry_run=False)
            marker = peer_wt / "precious.txt"
            marker.write_text("do-not-delete\n", encoding="utf-8")

            # Create symlinked ancestor directory inside worktree_root: managed/alias -> managed/group
            alias_dir = managed_root / "alias"
            os.symlink(group_dir, alias_dir)
            self.assertTrue(alias_dir.is_symlink())

            aliased_peer = alias_dir / "peer"
            # 1. teardown(managed/alias/peer) MUST raise WorktreeError (both managed and unmanaged, dry_run True/False)
            for mgr in (managed, self.manager):
                for dry_run_flag in (False, True):
                    with self.assertRaises(WorktreeError) as ctx:
                        mgr.teardown(repo_dir, aliased_peer, dry_run=dry_run_flag, force=True)
                    self.assertIn("symlink", str(ctx.exception).lower())

            # Registered linked worktree managed/group/peer MUST remain completely intact
            self.assertTrue(peer_wt.is_dir(), "managed/group/peer must remain intact")
            self.assertEqual(marker.read_text(encoding="utf-8"), "do-not-delete\n")

            # 2. provision(managed/alias/new-wt) MUST also raise WorktreeError without creating anything
            aliased_new = alias_dir / "new-wt"
            for mgr in (managed, self.manager):
                for dry_run_flag in (False, True):
                    with self.assertRaises(WorktreeError) as ctx_prov:
                        mgr.provision(repo_dir, commit_sha, aliased_new, dry_run=dry_run_flag)
                    self.assertIn("symlink", str(ctx_prov.exception).lower())
            self.assertFalse((group_dir / "new-wt").exists(), "provision() must not create target via symlinked ancestor")

            # 3. Direct teardown of the real non-symlinked path managed/group/peer succeeds cleanly
            managed.teardown(repo_dir, peer_wt, dry_run=False, force=True)
            self.assertFalse(peer_wt.exists())

    def test_parent_traversal_through_symlink_rejected_in_teardown_provision_and_verify_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            managed_root = tmp_path / "managed"
            nested_dir = managed_root / "real" / "nested"
            nested_dir.mkdir(parents=True)
            commit_sha = _init_temp_git_repo(repo_dir)

            managed = CleanWorktreeManager(worktree_root=managed_root)
            target_wt = managed_root / "real" / "target"
            managed.provision(repo_dir, commit_sha, target_wt, dry_run=False)
            marker = target_wt / "precious.txt"
            marker.write_text("keep-target-intact\n", encoding="utf-8")

            # Create symlink managed/link -> managed/real/nested
            link_path = managed_root / "link"
            os.symlink(nested_dir, link_path)
            self.assertTrue(link_path.is_symlink())

            traversal_target = managed_root / "link" / ".." / "target"
            traversal_new = managed_root / "link" / ".." / "new-wt"

            # All three operations MUST reject parent-traversal ('..') before normalization/resolve
            for mgr in (managed, self.manager):
                for dry_run_flag in (False, True):
                    with self.assertRaises(WorktreeError) as ctx_td:
                        mgr.teardown(repo_dir, traversal_target, dry_run=dry_run_flag, force=True)
                    self.assertIn("parent-traversal", str(ctx_td.exception).lower())

                    with self.assertRaises(WorktreeError) as ctx_prov:
                        mgr.provision(repo_dir, commit_sha, traversal_new, dry_run=dry_run_flag)
                    self.assertIn("parent-traversal", str(ctx_prov.exception).lower())

                with self.assertRaises(WorktreeError) as ctx_vc:
                    mgr.verify_clean(traversal_target)
                self.assertIn("parent-traversal", str(ctx_vc.exception).lower())

            # managed/real/target and its contents MUST remain completely intact; no new-wt created
            self.assertTrue(target_wt.is_dir(), "managed/real/target must remain intact")
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep-target-intact\n")
            self.assertFalse((managed_root / "real" / "new-wt").exists())
            self.assertFalse((managed_root / "new-wt").exists())

            # verify_clean() also rejects direct symlinked ancestor without '..'
            real_alias = managed_root / "real-alias"
            os.symlink(managed_root / "real", real_alias)
            for mgr in (managed, self.manager):
                with self.assertRaises(WorktreeError) as ctx_sym_vc:
                    mgr.verify_clean(real_alias / "target")
                self.assertIn("symlink", str(ctx_sym_vc.exception).lower())

            # Direct operations on the real non-symlinked path managed/real/target still succeed
            report = managed.verify_clean(target_wt)
            self.assertFalse(report.is_clean)
            managed.teardown(repo_dir, target_wt, dry_run=False, force=True)
            self.assertFalse(target_wt.exists())


if __name__ == "__main__":
    unittest.main()
