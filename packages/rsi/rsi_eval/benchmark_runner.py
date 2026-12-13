"""Tier-2 Open-Factory benchmark execution in isolated clean Git worktrees."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
from typing import Any, Mapping, Sequence

from rsi_control.worktree_manager import CleanWorktreeManager, WorktreeCleanlinessReport

from .models import BenchmarkVerdict
from .open_factory_profile import OpenFactoryLocalProfile, OpenFactoryProfileError


class GitCleanWorktreeBenchmarkRunner:
    """Validate, provision, execute, verify, and tear down a benchmark worktree."""

    def __init__(
        self,
        *,
        profile: OpenFactoryLocalProfile | None = None,
        worktree_manager: CleanWorktreeManager | None = None,
    ) -> None:
        self.profile = profile or OpenFactoryLocalProfile()
        self.worktree_manager = worktree_manager or CleanWorktreeManager()

    @staticmethod
    def _command_from(task: Mapping[str, Any], command: Sequence[str] | str | None) -> tuple[str, ...]:
        raw = command if command is not None else task.get("x-command", task.get("x-verifyCommand"))
        if raw is None:
            return ()
        if isinstance(raw, str):
            parts = tuple(shlex.split(raw))
        elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
            if not all(isinstance(item, str) and item for item in raw):
                raise OpenFactoryProfileError("Benchmark command must contain only non-empty strings")
            parts = tuple(raw)
        else:
            raise OpenFactoryProfileError("Benchmark command must be a string or string sequence")
        if not parts:
            raise OpenFactoryProfileError("Benchmark command must not be empty")
        return parts

    def run(
        self,
        task: Mapping[str, Any],
        suite: Mapping[str, Any],
        *,
        repo_root: str | Path,
        target_dir: str | Path,
        task_slug: str | None = None,
        command: Sequence[str] | str | None = None,
        dry_run: bool = False,
        timeout_seconds: int = 300,
    ) -> BenchmarkVerdict:
        self.profile.validate_benchmark_suite(suite)
        refs, fingerprint = self.profile.validate_task_and_repo_refs(task)
        selected_slug = task_slug or str(task.get("x-slug", "benchmark-task"))
        if not selected_slug.strip():
            raise OpenFactoryProfileError("task_slug must be non-empty")
        argv = self._command_from(task, command)
        if len(refs) != 1 and not dry_run:
            raise OpenFactoryProfileError(
                "Real local execution currently requires exactly one startingRepoRef; "
                "all refs remain validated and fingerprinted"
            )

        primary_ref = refs[0]
        receipt = self.worktree_manager.provision(
            repo_root,
            primary_ref.ref,
            target_dir,
            dry_run=dry_run,
        )
        if dry_run:
            return BenchmarkVerdict(
                task_slug=selected_slug,
                repo_refs_fingerprint_sha256=fingerprint,
                status="pass" if argv else "incomplete_evidence",
                metrics={
                    "dryRun": True,
                    "repoRefCount": len(refs),
                    "commandConfigured": bool(argv),
                },
                worktree_receipt=receipt,
            )
        if not argv:
            self.worktree_manager.teardown(repo_root, target_dir, force=True)
            return BenchmarkVerdict(
                task_slug=selected_slug,
                repo_refs_fingerprint_sha256=fingerprint,
                status="incomplete_evidence",
                metrics={"dryRun": False, "repoRefCount": len(refs), "commandConfigured": False},
                worktree_receipt=receipt,
            )

        command_rc = 1
        timed_out = False
        stdout_size = 0
        stderr_size = 0
        cleanliness: WorktreeCleanlinessReport | None = None
        try:
            command_env = os.environ.copy()
            for variable in (
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_INDEX_FILE",
                "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            ):
                command_env.pop(variable, None)
            completed = subprocess.run(
                list(argv),
                cwd=str(receipt.worktree_dir),
                check=False,
                capture_output=True,
                text=True,
                timeout=max(1, int(timeout_seconds)),
                env=command_env,
            )
            command_rc = completed.returncode
            stdout_size = len(completed.stdout.encode("utf-8"))
            stderr_size = len(completed.stderr.encode("utf-8"))
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            stdout = exc.stdout or b""
            stderr = exc.stderr or b""
            if isinstance(stdout, str):
                stdout = stdout.encode("utf-8")
            if isinstance(stderr, str):
                stderr = stderr.encode("utf-8")
            stdout_size = len(stdout)
            stderr_size = len(stderr)
        finally:
            try:
                cleanliness = self.worktree_manager.verify_clean(receipt.worktree_dir)
            finally:
                self.worktree_manager.teardown(repo_root, receipt.worktree_dir, force=True)

        clean = (
            cleanliness is not None
            and cleanliness.is_clean
            and cleanliness.is_detached
            and cleanliness.head_sha == primary_ref.ref
        )
        return BenchmarkVerdict(
            task_slug=selected_slug,
            repo_refs_fingerprint_sha256=fingerprint,
            status="pass" if command_rc == 0 and clean and not timed_out else "fail",
            metrics={
                "dryRun": False,
                "repoRefCount": len(refs),
                "commandReturnCode": command_rc,
                "timedOut": timed_out,
                "stdoutBytes": stdout_size,
                "stderrBytes": stderr_size,
                "cleanAfterExecution": clean,
            },
            worktree_receipt=receipt,
        )

    execute = run


BenchmarkWorktreeRunner = GitCleanWorktreeBenchmarkRunner
