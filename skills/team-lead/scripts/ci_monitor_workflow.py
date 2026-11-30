"""Workflow discovery helpers for the Layer-0 CI monitor."""

from __future__ import annotations

import subprocess
from typing import Any, Callable, Sequence


def discover_latest_run(
    *,
    repo: str,
    workflow: str,
    ref: str,
    run: Callable[[Sequence[str]], str],
) -> tuple[str | None, dict[str, Any] | None]:
    if not workflow:
        return None, {"status": "ERROR", "error": "workflow name is required"}
    command = [
        "gh", "run", "list", "--repo", repo, "--workflow", workflow,
        "--branch", ref, "--limit", "5",
        "--json", "databaseId,headSha,status,createdAt",
    ]
    try:
        listing = run(command)
        import json
        candidates = json.loads(listing)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        return None, {
            "status": "ERROR", "repo": repo, "workflow": workflow, "ref": ref,
            "error": str(error),
        }
    if not isinstance(candidates, list) or not candidates:
        return None, {
            "status": "NO_RUN_FOUND", "repo": repo, "workflow": workflow, "ref": ref,
        }
    run_id = candidates[0].get("databaseId")
    if not run_id:
        return None, {
            "status": "NO_RUN_FOUND", "repo": repo, "workflow": workflow, "ref": ref,
        }
    return str(run_id), None
