#!/usr/bin/env python3
"""Zero-dependency helper for 0-Token Cindy preRunHook receipt watching and M1 dispatch."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

GOAL_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DEFAULT_WORKTREE_ROOT = Path("~/Development/worktrees")
DEFAULT_HERDR_DISPATCH = Path("~/.agents/skills/team-lead/scripts/herdr-dispatch.sh")
DEFAULT_CRON_EXPR = "*/2 * * * *"


def _die_usage(message: str) -> None:
    sys.stderr.write(
        f"Error: {message}\n"
        "  Fix: run `python3 skills/m2-dispatcher/scripts/m2_receipt_watch.py "
        "--goal <slug> --repo <repo_dir> [--buddy-workspace <dir>] [--min-bytes 60] [--json]`.\n"
        "  Reference: skills/m2-dispatcher/SKILL.md | skills/m2-dispatcher/references/eval-cases.json\n"
    )
    raise SystemExit(2)


def _validate_goal(goal: str) -> str:
    cleaned = goal.strip()
    if not cleaned or not GOAL_SLUG_RE.match(cleaned) or ".." in cleaned:
        _die_usage(f"invalid --goal slug: {goal!r} (expected [A-Za-z0-9][A-Za-z0-9._-]{{0,127}}, no '..')")
    return cleaned


def _resolve_buddy_workspace(raw: str | None) -> Path:
    if raw:
        candidate = Path(raw).expanduser()
    elif os.environ.get("CINDY_BUDDY_WORKSPACE"):
        candidate = Path(os.environ["CINDY_BUDDY_WORKSPACE"]).expanduser()
    else:
        candidate = Path.cwd()
    return candidate.resolve(strict=False)


def _resolve_repo(raw: str) -> Path:
    text = raw.strip()
    if not text:
        _die_usage("--repo must be a non-empty path")
    return Path(text).expanduser().resolve(strict=False)


def _build_pre_run_hook_script(receipt_path: Path, min_bytes: int) -> str:
    receipt_literal = json.dumps(str(receipt_path))
    return "\n".join(
        [
            "import fs from 'node:fs';",
            f"const p = {receipt_literal};",
            f"if (!fs.existsSync(p) || fs.statSync(p).size <= {min_bytes}) {{",
            "  process.exit(2);",
            "}",
            "console.log('CINDY_PRECHECK_OK');",
        ]
    )


def _build_schedule_prompt(goal: str, receipt_path: Path, schedule_name: str) -> str:
    return (
        f"First tool call: schedule_delete scheduleName={schedule_name!r}. "
        f"Then read {receipt_path} for goal {goal}, close any temporary Herdr workspace recorded as "
        "`herdr_workspace_id` via `herdr workspace close <id>`, and report the verified summary."
    )


def _build_m1_dispatch_cmd(
    goal: str,
    repo_dir: Path,
    worktree_dir: Path,
    spec_path: Path,
    receipt_path: Path,
) -> str:
    branch_name = f"feat/{goal}"
    agent_name = f"{goal}-goal-tl-r1"
    repo_q = shlex.quote(str(repo_dir))
    wt_q = shlex.quote(str(worktree_dir))
    branch_q = shlex.quote(branch_name)
    prompt = (
        f"Load /team-lead. Execute Goal {goal} from the single M2 spec at {spec_path}. "
        f"Generate your own ledger.md and briefs/*.md inside {worktree_dir}, implement and pass all verification gates "
        f"and independent cross-vendor V1-V5 review, squash-merge PR via ci-monitor.py, "
        f"cd {repo_q} && git checkout main && git pull --ff-only origin main && "
        f"git worktree remove --force {wt_q} && git branch -D {branch_q}, "
        f"and as your final step write the delivery receipt (including commit SHA, verification summary, and "
        f"herdr_workspace_id from HERDR_WORKSPACE_ID or herdr pane get) to {receipt_path}."
    )
    herdr_dispatch_path = str(DEFAULT_HERDR_DISPATCH.expanduser())
    dispatch_parts = [
        herdr_dispatch_path,
        "--new-workspace",
        "--no-reuse-existing",
        "--role",
        "team_lead",
        "--name",
        agent_name,
        "--cwd",
        str(worktree_dir),
        "--prompt",
        prompt,
    ]
    prepare_worktree_cmd = (
        f"(if [ -e {wt_q} ]; then "
        f"test -f {wt_q}/.git && "
        f"test -n \"$(git -C {repo_q} rev-parse --path-format=absolute --git-common-dir 2>/dev/null)\" && "
        f"test \"$(git -C {wt_q} rev-parse --path-format=absolute --git-common-dir 2>/dev/null)\" = "
        f"\"$(git -C {repo_q} rev-parse --path-format=absolute --git-common-dir 2>/dev/null)\" && "
        f"test \"$(git -C {wt_q} rev-parse --path-format=absolute --show-toplevel 2>/dev/null)\" = {wt_q} && "
        f"test \"$(git -C {wt_q} branch --show-current 2>/dev/null)\" = {branch_q}; "
        f"elif git -C {repo_q} show-ref --verify --quiet refs/heads/{branch_q}; then "
        f"git -C {repo_q} worktree add {wt_q} {branch_q}; "
        f"else git -C {repo_q} worktree add -b {branch_q} {wt_q} origin/main; fi)"
    )
    return f"{prepare_worktree_cmd} && " + " ".join(shlex.quote(part) for part in dispatch_parts)


def build_payload(
    *,
    goal: str,
    repo: Path,
    buddy_workspace: Path,
    min_bytes: int,
    worktree_dir: Path | None = None,
) -> dict[str, Any]:
    handoff_dir = buddy_workspace / "handoff" / goal
    spec_path = handoff_dir / "spec.md"
    receipt_path = handoff_dir / "receipt.md"
    schedule_name = f"watch-{goal}-receipt"
    resolved_worktree = (
        worktree_dir.expanduser().resolve(strict=False)
        if worktree_dir is not None
        else (DEFAULT_WORKTREE_ROOT.expanduser() / goal).resolve(strict=False)
    )
    hook_script = _build_pre_run_hook_script(receipt_path, min_bytes)
    schedule_prompt = _build_schedule_prompt(goal, receipt_path, schedule_name)
    m1_dispatch_cmd = _build_m1_dispatch_cmd(goal, repo, resolved_worktree, spec_path, receipt_path)
    return {
        "ok": True,
        "goal": goal,
        "repo": str(repo),
        "buddy_workspace": str(buddy_workspace),
        "worktree_dir": str(resolved_worktree),
        "min_bytes": min_bytes,
        "spec_path": str(spec_path),
        "receipt_path": str(receipt_path),
        "pre_run_hook_args": {
            "scheduleName": schedule_name,
            "workingDir": str(buddy_workspace),
            "script": hook_script,
        },
        "schedule_create_args": {
            "name": schedule_name,
            "cronExpr": DEFAULT_CRON_EXPR,
            "recurring": True,
            "bindToCurrentSession": True,
            "prompt": schedule_prompt,
        },
        "m1_dispatch_cmd": m1_dispatch_cmd,
    }


class _BoundedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        _die_usage(message)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = _BoundedArgumentParser(
        prog="m2_receipt_watch.py",
        description="Emit 0-Token Cindy preRunHook, schedule_create, and headless Herdr M1 dispatch payloads.",
    )
    parser.add_argument("--goal", required=True, help="Goal slug (e.g., us-m2-prerunhook-receipt-watch)")
    parser.add_argument("--repo", required=True, help="Primary local repository directory")
    parser.add_argument(
        "--buddy-workspace",
        default=None,
        help="Cindy Buddy workspace root (defaults to CINDY_BUDDY_WORKSPACE or current working directory)",
    )
    parser.add_argument(
        "--worktree-dir",
        default=None,
        help="Optional explicit git worktree path (defaults to ~/Development/worktrees/<goal>)",
    )
    parser.add_argument(
        "--min-bytes",
        type=int,
        default=60,
        help="Minimum receipt.md byte size required to exit 0 (default: 60)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output (default when stdout is structured)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    goal = _validate_goal(args.goal)
    if args.min_bytes < 0:
        _die_usage(f"--min-bytes must be >= 0 (got {args.min_bytes})")
    repo_dir = _resolve_repo(args.repo)
    buddy_workspace = _resolve_buddy_workspace(args.buddy_workspace)
    worktree_dir = Path(args.worktree_dir) if args.worktree_dir else None
    payload = build_payload(
        goal=goal,
        repo=repo_dir,
        buddy_workspace=buddy_workspace,
        min_bytes=args.min_bytes,
        worktree_dir=worktree_dir,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"goal={payload['goal']}")
        print(f"spec_path={payload['spec_path']}")
        print(f"receipt_path={payload['receipt_path']}")
        print(f"schedule_name={payload['pre_run_hook_args']['scheduleName']}")
        print(f"cron_expr={payload['schedule_create_args']['cronExpr']}")
        print(f"m1_dispatch_cmd={payload['m1_dispatch_cmd']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
