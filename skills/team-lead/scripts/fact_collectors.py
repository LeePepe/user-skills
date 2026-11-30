"""Facts-only collectors used by team-lead Layer-3 soft advisories."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import time
from typing import Any


def _error(message: str, reference: str) -> int:
    sys.stderr.write(
        f"[feedback_guard] CLI error: {message}\n"
        "  Fix: check the command arguments and rerun the subcommand with --help.\n"
        f"  Reference: {reference} | skills/team-lead/references/playbook-narrative-extract.md | skills/team-lead/references/playbook-retro-loop.md | skills/team-lead/references/runtime-profiles.yaml | skills/team-lead/references/workflow-refine-roadmap.md\n"
    )
    return 2


def run_worktree_list(target: Path) -> tuple[dict[str, Any] | None, int]:
    worktree = target.expanduser().resolve()
    if not worktree.is_dir():
        return None, _error(f"invalid git worktree: {worktree}", "skills/team-lead/references/bots-and-agents.md")
    proc = subprocess.run(
        ["git", "-C", str(worktree), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode:
        return None, _error(proc.stderr.strip() or f"not a git repository: {worktree}", "skills/team-lead/references/bots-and-agents.md")
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            if current:
                records.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        if key in {"worktree", "HEAD", "branch"}:
            current[key] = value.strip()
    if current:
        records.append(current)
    return {
        "ok": True,
        "gate_tier": "soft_advisory_exit_0",
        "worktree": str(worktree),
        "worktree_count": len(records),
        "worktrees": records,
        "reference": "skills/team-lead/references/bots-and-agents.md",
    }, 0


def run_iso_now() -> tuple[dict[str, Any], int]:
    epoch = time.time()
    local = datetime.fromtimestamp(epoch).astimezone()
    value = local.isoformat(timespec="seconds")
    return {
        "ok": True,
        "gate_tier": "soft_advisory_exit_0",
        "timestamp": value,
        "local_iso8601": value,
        "utc_epoch": epoch,
    }, 0


def run_diff_stat(target: Path) -> tuple[dict[str, Any] | None, int]:
    worktree = target.expanduser().resolve()
    if not worktree.is_dir():
        return None, _error(f"invalid git worktree: {worktree}", "skills/team-lead/references/playbook.md")
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--numstat"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode:
        return None, _error(proc.stderr.strip() or f"not a git worktree: {worktree}", "skills/team-lead/references/playbook.md")
    files = insertions = deletions = binary_files = 0
    for line in proc.stdout.splitlines():
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        files += 1
        if fields[0] == "-" or fields[1] == "-":
            binary_files += 1
            continue
        try:
            insertions += int(fields[0])
            deletions += int(fields[1])
        except ValueError:
            continue
    return {
        "ok": True,
        "gate_tier": "soft_advisory_exit_0",
        "worktree": str(worktree),
        "files": files,
        "insertions": insertions,
        "deletions": deletions,
        "binary_files": binary_files,
        "file_count": files,
        "insertion_count": insertions,
        "deletion_count": deletions,
        "reference": "skills/team-lead/references/playbook.md",
    }, 0


def add_cli_parsers(sub: Any) -> None:
    p = sub.add_parser("worktree-list", aliases=["worktrees"], help="List git worktrees as soft facts")
    p.add_argument("target", nargs="?", type=Path, default=None)
    p.add_argument("--worktree", "--cwd", "--dir", dest="worktree", type=Path, default=None)
    p.add_argument("--json", action="store_true", default=True)
    p = sub.add_parser("iso-now", aliases=["timestamp"], help="Emit a local ISO-8601 timestamp and UTC epoch")
    p.add_argument("--json", action="store_true", default=True)
    p = sub.add_parser("diff-stat", help="Report git diff file and line counts as soft facts")
    p.add_argument("target", nargs="?", type=Path, default=None)
    p.add_argument("--worktree", "--cwd", "--dir", dest="worktree", type=Path, default=None)
    p.add_argument("--json", action="store_true", default=True)


def run_cli_command(args: argparse.Namespace) -> tuple[dict[str, Any] | None, int] | None:
    if args.command in {"worktree-list", "worktrees"}:
        return run_worktree_list(args.worktree or args.target or Path("."))
    if args.command in {"iso-now", "timestamp"}:
        return run_iso_now()
    if args.command == "diff-stat":
        return run_diff_stat(args.worktree or args.target or Path("."))
    return None
