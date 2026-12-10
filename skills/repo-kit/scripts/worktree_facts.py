#!/usr/bin/env python3
"""Facts-only Git worktree inspection for repo-kit."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Sequence

REFERENCE_DOC = "skills/repo-kit/references/repo-bound-skills-and-gates.md"
SCHEMA = "repo-kit-worktree-facts/v1"


def _redact_text(raw: Any) -> str:
    text = str(raw)
    home = str(Path.home())
    return text.replace(home, "~") if home and home != "/" else text


def _redact_path(path: Path) -> str:
    return _redact_text(path)


def build_worktree_error_report(exc: BaseException) -> dict[str, Any]:
    return {
        "ok": False,
        "schema": SCHEMA,
        "skill": "repo-kit",
        "error": _redact_text(str(exc)),
        "reference": REFERENCE_DOC,
    }


def _is_git_repo(repo: Path) -> bool:
    try:
        return repo.is_dir() and ((repo / ".git").is_dir() or (repo / ".git").is_file())
    except OSError:
        return False


def _parse_porcelain(output: str, repo: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in (*output.splitlines(), ""):
        if not line:
            if current and "path" in current:
                current.setdefault("head", "")
                current.setdefault("branch", None)
                current.setdefault("detached", False)
                current.setdefault("locked", False)
                current.setdefault("prunable", False)
                current.setdefault("bare", False)
                current["is_main"] = len(entries) == 0
                entries.append(current)
            current = None
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            if current:
                current.setdefault("head", "")
                entries.append(current)
            current = {"path": value}
        elif current is not None and key == "HEAD":
            current["head"] = value
        elif current is not None and key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif current is not None and key in {"detached", "locked", "prunable", "bare"}:
            current[key] = True
    return entries


def _compact(report: dict[str, Any], *, summary: bool) -> dict[str, Any]:
    if not summary and len(json.dumps(report, ensure_ascii=False).encode()) <= 20_000:
        return report
    compacted = dict(report)
    worktrees = list(compacted.get("worktrees", []))
    compacted["summary_compacted"] = True
    while worktrees and len(json.dumps(compacted, ensure_ascii=False).encode()) > 15_000:
        worktrees.pop()
        compacted["worktrees_truncated"] = report["worktrees_count"] - len(worktrees)
        compacted["worktrees"] = worktrees
    return compacted


def collect_worktree_facts(repo_dir: Path, *, summary: bool = False) -> dict[str, Any]:
    repo = repo_dir.expanduser().resolve()
    if not _is_git_repo(repo):
        raise ValueError(f"not a git repository: {_redact_path(repo)}")
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"unable to inspect worktrees: {exc}") from exc
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or "git worktree list failed")
    entries = _parse_porcelain(proc.stdout, repo)
    for entry in entries:
        entry["path"] = _redact_path(Path(str(entry["path"])))
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "ok": True,
        "skill": "repo-kit",
        "gate_tier": "soft_advisory_exit_0",
        "repo": _redact_path(repo),
        "worktrees_count": len(entries),
        "linked_worktrees_count": sum(not bool(item["is_main"]) for item in entries),
        "prunable_count": sum(bool(item["prunable"]) for item in entries),
        "locked_count": sum(bool(item["locked"]) for item in entries),
        "detached_count": sum(bool(item["detached"]) for item in entries),
        "bare_count": sum(bool(item["bare"]) for item in entries),
        "worktrees": entries,
        "advisories": [
            f"prunable worktree: {item['path']}"
            for item in entries
            if item["prunable"]
        ],
        "reference": REFERENCE_DOC,
    }
    return _compact(report, summary=summary)


class _SelfDisclosingParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[repo-kit] CLI error: {message}\n"
            "  Fix: run worktree-facts with --repo <dir> --json (or --summary/--full).\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    parser = _SelfDisclosingParser(description="Facts-only Git worktree inspection.")
    parser.add_argument("--repo", "--repo-dir", "--worktree", "--target-dir", type=Path, default=None)
    parser.add_argument("--cwd", type=Path, default=None)
    parser.add_argument("--summary", "--compact", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--no-cache", action="store_true", help="Compatibility flag; worktree facts are not cached.")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true", default=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    ns = _parser().parse_args(argv)
    repo = ns.repo or ns.cwd or Path.cwd()
    try:
        report = collect_worktree_facts(repo, summary=ns.summary and not ns.full)
    except ValueError as exc:
        report = build_worktree_error_report(exc)
        sys.stderr.write(
            f"[repo-kit] worktree-facts error: {report['error']}\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        if ns.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if ns.strict and report["prunable_count"]:
        sys.stderr.write(
            f"[repo-kit] {report['prunable_count']} prunable worktree(s) detected.\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
