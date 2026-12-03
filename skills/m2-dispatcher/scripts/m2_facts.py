"""Bounded, read-only M2 facts collection."""
from __future__ import annotations
import argparse, json, re, subprocess
from pathlib import Path
from skill_runtime import is_safe_local_file, redact_text, safe_read_text
def add_compat(parser: argparse.ArgumentParser, suppress: bool = False) -> None:
    kwargs = {"dest": "_compat", "action": "store_true"}
    if suppress:
        kwargs["default"] = argparse.SUPPRESS
    else:
        kwargs["default"] = False
    parser.add_argument("--summary", "--compact", "--full", **kwargs)
def facts(args: argparse.Namespace, emit, cli_fail) -> int:
    cwd = Path(args.cwd or ".").expanduser()
    if not cwd.is_dir(): return cli_fail(f"invalid --cwd directory: {cwd}")
    payload = {"ok": True, "gate_tier": "soft_advisory_exit_0"}
    if args.worktrees or not args.json_file:
        proc = subprocess.run(["git", "-C", str(cwd), "worktree", "list", "--porcelain"], capture_output=True, text=True, check=False)
        records = [{key: redact_text(value.strip()) for key, _, value in (line.partition(" ") for line in block.splitlines()) if key in {"worktree", "HEAD", "branch"}} for block in proc.stdout.strip().split("\n\n") if proc.returncode == 0]
        root = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
        payload.update({"repo_root": redact_text(root.stdout.strip()) if root.returncode == 0 else None, "worktrees": records, "worktree_count": len(records)})
        if args.diff_stat:
            diff = subprocess.run(["git", "-C", str(cwd), "--no-pager", "diff", "--stat"], capture_output=True, text=True, check=False)
            payload["diff_stat"] = [redact_text(line) for line in diff.stdout.splitlines()[:20]]
    if args.json_file:
        path = Path(args.json_file).expanduser()
        if not is_safe_local_file(path): return cli_fail(f"missing or unreadable --json-file: {path}")
        try: value = json.loads(safe_read_text(path, default="") or "")
        except (json.JSONDecodeError, TypeError, UnicodeError): return cli_fail(f"invalid JSON in --json-file: {path}")
        queried, found = value, True
        for part in [part for part in re.split(r"[./]", args.key_path or "") if part]:
            if isinstance(queried, dict) and part in queried: queried = queried[part]
            elif isinstance(queried, list) and part.isdigit() and int(part) < len(queried): queried = queried[int(part)]
            else: found = False; break
        preview = redact_text(json.dumps(queried if found else None, ensure_ascii=False, separators=(",", ":")))
        payload.update({"json_file": redact_text(str(path)), "top_level_type": type(value).__name__, "top_level_keys": list(value)[:50] if isinstance(value, dict) else [], "queried_key_path": args.key_path, "found": found, "value_preview": preview[:1200]})
    emit(payload, args.json)
    return 0
