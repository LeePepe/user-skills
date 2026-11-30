"""Facts-only collectors used by team-lead Layer-3 soft advisories."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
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


def _json_key_tokens(raw: str) -> list[str | int]:
    tokens: list[str | int] = []
    pattern = r"([^\.\[\]]+)|\[(?:'([^']+)'|\"([^\"]+)\"|(\d+))\]"
    for match in re.finditer(pattern, raw):
        value = next((item for item in match.groups() if item is not None), "")
        tokens.append(int(value) if value.isdigit() else value)
    if not tokens and raw:
        tokens.append(raw)
    return tokens


def _json_path(value: Any, raw: str) -> tuple[bool, Any]:
    current = value
    for token in _json_key_tokens(raw):
        if isinstance(token, int) and isinstance(current, list) and token < len(current):
            current = current[token]
        elif isinstance(token, str) and isinstance(current, dict) and token in current:
            current = current[token]
        else:
            return False, None
    return True, current


def _bounded_json(value: Any, limit: int = 20_000) -> Any:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) <= limit:
        return value
    if isinstance(value, dict):
        return {key: _bounded_json(item, max(256, limit // max(1, len(value)))) for key, item in list(value.items())[:20]}
    if isinstance(value, list):
        return [_bounded_json(item, max(256, limit // max(1, len(value)))) for item in value[:20]]
    return str(value)[:256] + "..."


def run_inspect_json(
    source: Path,
    key_paths: list[str],
    *,
    summary: bool = False,
) -> tuple[dict[str, Any] | None, int]:
    path = source.expanduser()
    if not path.is_file():
        return None, _error(f"JSON file does not exist: {path}", "skills/team-lead/references/ledger.md")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, _error(f"invalid JSON file {path}: {error}", "skills/team-lead/references/ledger.md")
    paths = [item.strip() for raw in key_paths for item in raw.split(",") if item.strip()]
    facts: list[dict[str, Any]] = []
    for key_path in paths:
        found, value = _json_path(payload, key_path)
        facts.append({
            "path": key_path, "found": found,
            "value": _bounded_json(value, 1_024 if summary else 20_000) if found else None,
        })
    result: dict[str, Any] = {
        "ok": True, "gate_tier": "soft_advisory_exit_0", "file": str(path),
        "found": True if not paths else all(item["found"] for item in facts),
        "facts": facts, "value": _bounded_json(payload) if not paths else None,
        "reference": "skills/team-lead/references/ledger.md",
    }
    if len(facts) == 1:
        result["found"] = facts[0]["found"]
        result["value"] = facts[0]["value"]
    if summary:
        result["facts"] = facts[:20]
        result["value"] = _bounded_json(result.get("value"))
        while len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 20_000 and result["facts"]:
            result["facts"].pop()
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 20_000:
            result["value"] = None
    return result, 0


def add_cli_parsers(sub: Any) -> None:
    p = sub.add_parser("worktree-list", aliases=["worktrees"], help="List git worktrees as soft facts")
    p.add_argument("target", nargs="?", type=Path, default=None)
    p.add_argument("--worktree", "--cwd", "--dir", dest="worktree", type=Path, default=None)
    p.add_argument("--json", action="store_true", default=True)
    p = sub.add_parser("inspect-json", aliases=["json-facts"], help="Inspect JSON facts without mutating the source")
    p.add_argument("file", nargs="?", type=Path, default=None)
    p.add_argument("--file", "--json-file", dest="json_file", type=Path, default=None)
    p.add_argument("--key", "--key-path", action="append", default=[])
    p.add_argument("--summary", action="store_true", default=False)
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
    if args.command in {"inspect-json", "json-facts"}:
        target = args.json_file or args.file
        if target is None:
            return None, _error("a JSON file is required via positional file or --file", "skills/team-lead/references/ledger.md")
        return run_inspect_json(target, args.key, summary=args.summary)
    return None
