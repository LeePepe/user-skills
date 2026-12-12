"""CleanWorktreeManager (RG-04) for isolated ephemeral Git worktrees (W1-C leaf).

Strictly enforces 40-character lowercase hexadecimal commit SHAs (rejecting
short SHAs, uppercase hex, branch names, and floating refs like HEAD/main),
supports zero-write `dry_run=True` planning, verifies detached cleanliness,
and performs fail-safe teardown.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Literal


COMMIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


class InvalidCommitShaError(ValueError):
    """Raised when a commit_sha is not an exact 40-character lowercase hex SHA."""


class WorktreeError(RuntimeError):
    """Raised when a Git worktree operation or cleanliness verification fails."""


def validate_commit_sha(commit_sha: str) -> str:
    """Validate that commit_sha is strictly a 40-character lowercase hex SHA."""
    if not isinstance(commit_sha, str) or not COMMIT_SHA40_RE.fullmatch(commit_sha):
        raise InvalidCommitShaError(
            f"commit_sha must be an exact 40-character lowercase hex SHA, got {commit_sha!r}"
        )
    return commit_sha


@dataclass(frozen=True)
class WorktreePlan:
    """Deterministic command plan emitted by provision/teardown."""

    action: Literal["provision", "teardown"]
    repo_root: Path
    worktree_dir: Path
    commit_sha: str | None
    commands: tuple[tuple[str, ...], ...]
    dry_run: bool


@dataclass(frozen=True)
class WorktreeCleanlinessReport:
    """Result of verifying a worktree's Git cleanliness and detached HEAD state."""

    worktree_dir: Path
    is_clean: bool
    head_sha: str | None
    is_detached: bool
    dirty_entries: tuple[str, ...] = ()


@dataclass(frozen=True)
class CleanWorktreeReceipt:
    """Receipt returned by CleanWorktreeManager.provision()."""

    repo_root: Path
    worktree_dir: Path
    commit_sha: str
    dry_run: bool
    planned_commands: tuple[tuple[str, ...], ...]
    cleanliness: WorktreeCleanlinessReport | None = None


class CleanWorktreeManager:
    """Single canonical RG-04 ephemeral Git worktree lifecycle manager."""

    def __init__(self, *, worktree_root: str | Path | None = None) -> None:
        self._raw_worktree_root: Path | None = (
            Path(os.path.abspath(str(worktree_root))) if worktree_root is not None else None
        )
        self._worktree_root: Path | None = (
            Path(worktree_root).resolve() if worktree_root is not None else None
        )

    @property
    def worktree_root(self) -> Path | None:
        return self._worktree_root

    def _reject_symlink_components(
        self,
        raw_path: Path,
        managed_root: Path | None,
        *,
        repo_root: Path | None = None,
    ) -> None:
        """Fail closed on parent-traversal ('..') or symlink components in traversal order."""
        raw_path = Path(raw_path)
        if ".." in raw_path.parts:
            raise WorktreeError(
                f"Refusing parent-traversal ('..') component in worktree path: {raw_path}"
            )

        if os.path.lexists(raw_path) and raw_path.is_symlink():
            raise WorktreeError(f"Refusing symlink worktree target: {raw_path}")

        if raw_path.is_absolute():
            anchor_root = Path(raw_path.anchor) if raw_path.anchor else Path("/")
            components = raw_path.parts[1:]
        else:
            cwd = Path.cwd()
            anchor_root = Path(cwd.anchor) if cwd.anchor else Path("/")
            components = (*cwd.parts[1:], *raw_path.parts)

        target_lex_path = anchor_root.joinpath(*components)
        if os.path.islink(target_lex_path):
            raise WorktreeError(
                f"Refusing symlink component in worktree path: {target_lex_path} (from {raw_path})"
            )

        managed_anchors: list[Path] = []
        if managed_root is not None:
            managed_anchors.append(Path(os.path.abspath(str(managed_root))))
            managed_anchors.append(managed_root.resolve())
        if self._raw_worktree_root is not None and self._raw_worktree_root not in managed_anchors:
            managed_anchors.append(self._raw_worktree_root)
        if self._worktree_root is not None and self._worktree_root not in managed_anchors:
            managed_anchors.append(self._worktree_root)

        repo_anchors: list[Path] = []
        if repo_root is not None:
            repo_anchors.append(Path(os.path.abspath(str(repo_root))))
            repo_anchors.append(repo_root.resolve())

        lex_shared_anchors: list[Path] = [*managed_anchors, *repo_anchors]
        resolved_shared_anchors: list[Path] = [a.resolve() for a in lex_shared_anchors]
        resolved_shared_anchors.append(Path.cwd().resolve())

        temp_dir = Path(tempfile.gettempdir())
        resolved_temp_dir = temp_dir.resolve()

        # Walk every original non-collapsed component in strict traversal order
        current = anchor_root
        for part in components:
            current = current / part
            if not os.path.islink(current):
                continue
            if current == target_lex_path:
                raise WorktreeError(
                    f"Refusing symlink component in worktree path: {current} (from {raw_path})"
                )
            # Any symlink strictly below a managed worktree_root or repo_root is unconditionally forbidden
            for restricted_anchor in (*managed_anchors, *repo_anchors):
                if current != restricted_anchor and current.is_relative_to(restricted_anchor):
                    raise WorktreeError(
                        f"Refusing symlink component in worktree path: {current} (from {raw_path})"
                    )
            # Outside managed_root/repo_root: allow ONLY shared OS/workspace prefix ancestors
            is_shared_lexical_prefix = any(
                anchor.is_relative_to(current) for anchor in lex_shared_anchors
            )
            if is_shared_lexical_prefix:
                continue
            # Also allow top-level OS system root symlinks (e.g. macOS /var -> /private/var, /tmp -> /private/tmp)
            if len(current.parts) == 2:
                resolved_current = current.resolve()
                if any(anchor.is_relative_to(resolved_current) for anchor in resolved_shared_anchors):
                    continue
                if temp_dir.is_relative_to(current) or resolved_temp_dir.is_relative_to(resolved_current):
                    continue
                if resolved_current == Path("/private") / current.name:
                    continue
            raise WorktreeError(
                f"Refusing symlink component in worktree path: {current} (from {raw_path})"
            )

    @staticmethod
    def _run_git(cmd: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
        )

    def _assert_within_worktree_root(self, resolved_target: Path) -> None:
        if self._worktree_root is None:
            return
        if resolved_target == self._worktree_root or not resolved_target.is_relative_to(self._worktree_root):
            raise WorktreeError(
                f"Target path {resolved_target} is outside managed worktree_root {self._worktree_root}"
            )

    def _list_worktrees(self, git_dir: Path) -> tuple[Path, frozenset[Path]]:
        """Parse `git worktree list --porcelain` into (main_worktree, linked_worktrees)."""
        res = self._run_git(("git", "-C", str(git_dir), "worktree", "list", "--porcelain"))
        if res.returncode != 0:
            raise WorktreeError(
                f"git worktree list failed in {git_dir} (rc={res.returncode}): "
                f"{res.stderr.strip() or res.stdout.strip()}"
            )
        entries: list[Path] = []
        for line in res.stdout.splitlines():
            if line.startswith("worktree "):
                raw_path = line[len("worktree ") :].strip()
                if raw_path:
                    entries.append(Path(raw_path).resolve())
        if not entries:
            raise WorktreeError(f"git worktree list returned no worktrees for {git_dir}")
        return entries[0], frozenset(entries[1:])

    def provision(
        self,
        repo_root: str | Path,
        commit_sha: str,
        target_dir: str | Path,
        *,
        dry_run: bool = False,
    ) -> CleanWorktreeReceipt:
        """Create an isolated detached worktree at target_dir pinned to commit_sha.

        When dry_run=True, validates commit_sha and returns the exact planned
        commands with zero filesystem writes and zero subprocess execution.
        """
        validated_sha = validate_commit_sha(commit_sha)
        repo_path = Path(repo_root)
        raw_target = Path(target_dir)
        self._reject_symlink_components(raw_target, self._worktree_root, repo_root=repo_path)
        target_wt = raw_target.resolve()
        self._assert_within_worktree_root(target_wt)
        add_cmd: tuple[str, ...] = (
            "git",
            "-C",
            str(repo_path),
            "worktree",
            "add",
            "--detach",
            "--",
            str(target_wt),
            validated_sha,
        )

        if dry_run:
            return CleanWorktreeReceipt(
                repo_root=repo_path,
                worktree_dir=target_wt,
                commit_sha=validated_sha,
                dry_run=True,
                planned_commands=(add_cmd,),
                cleanliness=None,
            )

        if not repo_path.exists():
            raise WorktreeError(f"repo_root does not exist: {repo_path}")

        if target_wt.exists() or target_wt.is_symlink():
            raise WorktreeError(f"Refusing to provision over pre-existing target path: {target_wt}")

        main_wt, linked_wts = self._list_worktrees(repo_path)
        if target_wt == main_wt or target_wt in linked_wts:
            raise WorktreeError(f"Refusing to provision over already-registered worktree: {target_wt}")

        created = False
        res = self._run_git(add_cmd)
        if res.returncode != 0:
            raise WorktreeError(
                f"git worktree add failed (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
            )
        created = True

        try:
            report = self.verify_clean(target_wt)
            if not report.is_clean or not report.is_detached or report.head_sha != validated_sha:
                raise WorktreeError(
                    f"Provisioned worktree failed cleanliness/pin check: "
                    f"clean={report.is_clean}, detached={report.is_detached}, "
                    f"head={report.head_sha}, expected={validated_sha}"
                )
            return CleanWorktreeReceipt(
                repo_root=repo_path,
                worktree_dir=target_wt,
                commit_sha=validated_sha,
                dry_run=False,
                planned_commands=(add_cmd,),
                cleanliness=report,
            )
        except Exception:
            # Fail-safe cleanup ONLY for the worktree created by THIS call
            if created:
                self.teardown(repo_path, target_wt, dry_run=False, force=True)
            raise

    def verify_clean(self, worktree_dir: str | Path) -> WorktreeCleanlinessReport:
        """Verify that worktree_dir is an exact registered linked Git worktree root and check cleanliness."""
        wt_path = Path(worktree_dir)
        self._reject_symlink_components(wt_path, self._worktree_root)
        if not wt_path.exists() or not wt_path.is_dir():
            raise WorktreeError(f"worktree_dir does not exist or is not a directory: {wt_path}")

        resolved_wt = wt_path.resolve()

        top_res = self._run_git(("git", "-C", str(resolved_wt), "rev-parse", "--show-toplevel"))
        if top_res.returncode != 0:
            raise WorktreeError(
                f"git rev-parse --show-toplevel failed in {wt_path} (rc={top_res.returncode}): "
                f"{top_res.stderr.strip() or top_res.stdout.strip()}"
            )
        toplevel = Path(top_res.stdout.strip()).resolve()
        if toplevel != resolved_wt:
            raise WorktreeError(
                f"worktree_dir {resolved_wt} is not a Git worktree top-level root (toplevel={toplevel})"
            )

        main_wt, linked_wts = self._list_worktrees(resolved_wt)
        if resolved_wt == main_wt or resolved_wt not in linked_wts:
            raise WorktreeError(
                f"worktree_dir {resolved_wt} is not a registered linked Git worktree"
            )

        status_res = self._run_git(
            ("git", "-C", str(resolved_wt), "status", "--porcelain=v1", "--untracked-files=all")
        )
        if status_res.returncode != 0:
            raise WorktreeError(
                f"git status failed in {wt_path} (rc={status_res.returncode}): {status_res.stderr.strip()}"
            )
        dirty_entries = tuple(line for line in status_res.stdout.splitlines() if line.strip())

        head_res = self._run_git(("git", "-C", str(resolved_wt), "rev-parse", "HEAD"))
        if head_res.returncode != 0:
            raise WorktreeError(
                f"git rev-parse HEAD failed in {wt_path} (rc={head_res.returncode}): {head_res.stderr.strip()}"
            )
        head_sha = head_res.stdout.strip()

        sym_res = self._run_git(("git", "-C", str(resolved_wt), "symbolic-ref", "-q", "HEAD"))
        if sym_res.returncode == 0:
            is_detached = False
        elif sym_res.returncode == 1 and not sym_res.stderr.strip():
            is_detached = True
        else:
            raise WorktreeError(
                f"git symbolic-ref HEAD failed in {wt_path} (rc={sym_res.returncode}): {sym_res.stderr.strip()}"
            )

        return WorktreeCleanlinessReport(
            worktree_dir=wt_path,
            is_clean=(len(dirty_entries) == 0),
            head_sha=head_sha,
            is_detached=is_detached,
            dirty_entries=dirty_entries,
        )

    def teardown(
        self,
        repo_root: str | Path,
        worktree_dir: str | Path,
        *,
        dry_run: bool = False,
        force: bool = True,
    ) -> WorktreePlan:
        """Safely tear down a registered linked worktree and prune Git worktree metadata.

        Never falls back to shutil.rmtree, never removes the primary checkout,
        and strictly honors force=False.
        """
        repo_path = Path(repo_root)
        raw_wt = Path(worktree_dir)
        self._reject_symlink_components(raw_wt, self._worktree_root, repo_root=repo_path)
        resolved_wt = raw_wt.resolve()
        remove_cmd: tuple[str, ...] = (
            ("git", "-C", str(repo_path), "worktree", "remove", "--force", "--", str(resolved_wt))
            if force
            else ("git", "-C", str(repo_path), "worktree", "remove", "--", str(resolved_wt))
        )
        prune_cmd: tuple[str, ...] = ("git", "-C", str(repo_path), "worktree", "prune")
        plan = WorktreePlan(
            action="teardown",
            repo_root=repo_path,
            worktree_dir=resolved_wt,
            commit_sha=None,
            commands=(remove_cmd, prune_cmd),
            dry_run=dry_run,
        )
        if dry_run:
            return plan

        if not repo_path.exists():
            raise WorktreeError(f"repo_root does not exist: {repo_path}")

        self._assert_within_worktree_root(resolved_wt)

        main_wt, linked_wts = self._list_worktrees(repo_path)
        if resolved_wt == main_wt:
            raise WorktreeError(
                f"Refusing to tear down primary checkout / main worktree: {resolved_wt}"
            )
        if resolved_wt not in linked_wts:
            raise WorktreeError(
                f"Refusing to tear down unregistered path (not a linked worktree): {resolved_wt}"
            )

        rem_res = self._run_git(remove_cmd)
        if rem_res.returncode != 0:
            raise WorktreeError(
                f"git worktree remove failed (rc={rem_res.returncode}): "
                f"{rem_res.stderr.strip() or rem_res.stdout.strip()}"
            )

        prune_res = self._run_git(prune_cmd)
        if prune_res.returncode != 0:
            raise WorktreeError(
                f"git worktree prune failed (rc={prune_res.returncode}): "
                f"{prune_res.stderr.strip() or prune_res.stdout.strip()}"
            )
        return plan
