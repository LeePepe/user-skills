"""Read-only git worktree fact collection."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .shared import DRAWER_GUIDANCE, _build_self_disclosing_guidance


def _inspect_worktrees_guidance(message: str) -> tuple[dict[str, Any], list[str]]:
    _, guidance = _build_self_disclosing_guidance(
        ["routing"],
        [f"Worktree probe unavailable: {message}."],
    )
    return {
        "ok": False,
        "mode": "soft_advisory",
        "gate_tier": "soft_advisory_exit_0",
        "error": message,
        "reference_drawer": DRAWER_GUIDANCE["routing"][0],
        "guidance": guidance,
    }, guidance


def command_inspect_worktrees(args: argparse.Namespace) -> int:
    target = Path(getattr(args, "worktree_path", None) or Path.cwd()).expanduser()
    if not target.exists():
        payload, guidance = _inspect_worktrees_guidance(f"target path does not exist: {target}")
        print(json.dumps(payload, ensure_ascii=False))
        sys.stderr.write("\n".join(guidance) + "\n")
        return 1
    if not target.is_dir():
        payload, guidance = _inspect_worktrees_guidance(f"target path is not a directory: {target}")
        print(json.dumps(payload, ensure_ascii=False))
        sys.stderr.write("\n".join(guidance) + "\n")
        return 1

    target = target.resolve()
    root_result = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if root_result.returncode != 0:
        detail = root_result.stderr.strip().splitlines()[-1] if root_result.stderr.strip() else "not a git repository"
        payload, guidance = _inspect_worktrees_guidance(f"{target}: {detail}")
        print(json.dumps(payload, ensure_ascii=False))
        sys.stderr.write("\n".join(guidance) + "\n")
        return 1

    repo_root = Path(root_result.stdout.strip()).resolve()
    result = subprocess.run(
        ["git", "-C", str(target), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "git worktree list failed"
        payload, guidance = _inspect_worktrees_guidance(f"{target}: {detail}")
        print(json.dumps(payload, ensure_ascii=False))
        sys.stderr.write("\n".join(guidance) + "\n")
        return 1

    worktrees: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            return
        branch = current.get("branch")
        worktrees.append({
            "path": current["path"],
            "head": current.get("head"),
            "branch": branch,
            "bare": bool(current.get("bare", False)),
            "detached": branch is None,
        })
        current = None

    for line in result.stdout.splitlines():
        if not line.strip():
            flush()
        elif line.startswith("worktree "):
            flush()
            current = {"path": line[len("worktree "):]}
        elif current is not None and line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):]
        elif current is not None and line.startswith("branch "):
            current["branch"] = line[len("branch "):].removeprefix("refs/heads/")
        elif current is not None and line == "bare":
            current["bare"] = True
    flush()

    print(json.dumps({
        "ok": True,
        "gate_tier": "soft_advisory_exit_0",
        "repo_root": str(repo_root),
        "worktree_count": len(worktrees),
        "worktrees": worktrees,
        "reference_drawer": DRAWER_GUIDANCE["routing"][0],
    }, ensure_ascii=False, indent=2))
    return 0
