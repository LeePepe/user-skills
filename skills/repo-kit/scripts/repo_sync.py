"""Active repository discovery and conservative shared-ci gate synchronization."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Sequence


REFERENCE_DOC = "skills/repo-kit/references/repo-bound-skills-and-gates.md"
DEFAULT_DEV_ROOT = Path("~/Development").expanduser()
DEFAULT_SHARED_CI_DIR = Path("~/Development/shared-ci").expanduser()
_SKIP_DEV_DIRS = {
    "handoff", "handoffs", "worktrees", "worktree-archives", "user-skills-worktrees",
    "artifacts", "workflow-evidence", ".ruff_cache",
}
_TEMPLATE_PATHS = {
    "scripts/verify": "templates/scripts/verify",
    ".githooks/pre-push": "templates/githooks/pre-push",
    ".github/repo-contract.json": "templates/repo-contract.json",
}


def _git_repo(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


def _archived(path: Path) -> bool:
    return (path.name in _SKIP_DEV_DIRS
            or path.name.endswith(("-archives", "-archived", "-worktrees"))
            or path.name in {"archive", "archives", "archived"})


def _has_origin(path: Path) -> bool:
    # Git handles include/includeIf, quoted values and linked worktree configs.
    proc = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(path), "config", "--get", "remote.origin.url"],
        capture_output=True, text=True, timeout=3, check=False,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def discover_target_repos(
    *, repo: Path | None = None, dev_root: Path | None = None,
    repos_csv: str | Sequence[str] | None = None, include_local_only: bool = False,
) -> tuple[list[Path], Path]:
    if repo is not None:
        resolved = repo.expanduser().resolve()
        return [resolved], (dev_root.expanduser().resolve() if dev_root else resolved.parent)
    root = (dev_root or DEFAULT_DEV_ROOT).expanduser().resolve()
    names = re.split(r"[,;\s]+", repos_csv) if isinstance(repos_csv, str) else list(repos_csv or [])
    names = [name for item in names for name in re.split(r"[,;\s]+", str(item)) if name]
    if names:
        # Explicit selectors retain the single-repository audit escape hatch.
        paths = [Path(name).expanduser() for name in names]
        return list(dict.fromkeys((path if path.is_absolute() else root / path).resolve()
                                  for path in paths if (path if path.is_absolute() else root / path).is_dir())), root
    if not root.is_dir():
        return [], root
    selected = []
    try:
        entries = sorted(root.iterdir(), key=lambda entry: entry.name.lower())
    except OSError:
        return [], root
    for path in entries:
        if path.name.startswith(".") or _archived(path) or path.is_symlink():
            continue
        try:
            if getattr(path.stat(), "st_flags", 0) & 0x40000000 or path.is_mount():
                continue
            if _git_repo(path) and (include_local_only or _has_origin(path)):
                selected.append(path)
        except (OSError, subprocess.SubprocessError):
            continue
    return selected, root


def _git(provider: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(provider), *args],
        text=True, stderr=subprocess.PIPE, timeout=10,
    ).strip()


def _safe_target(repo: Path, relative: str) -> Path:
    target = repo / relative
    for path in [target, *target.parents]:
        if path == repo:
            break
        if path.is_symlink():
            raise ValueError(f"{repo.name}: refusing symlink target {relative}")
    if target.exists() and not target.is_file():
        raise ValueError(f"{repo.name}: expected regular file {relative}")
    return target


def _contract_text(text: str, data: dict[str, Any], sha: str) -> str:
    if "shared_ci" not in data:
        data = {**data, "shared_ci": sha}
        indent_match = re.search(r"\n([ \t]+)\"", text)
        return json.dumps(data, ensure_ascii=False, indent=indent_match.group(1) if indent_match else 2) + "\n"
    # Replace only the top-level value; preserve all other bytes and indentation.
    decoder = json.JSONDecoder()
    offset = text.index("{") + 1
    while True:
        while offset < len(text) and text[offset] in " \t\r\n,":
            offset += 1
        key, end = decoder.raw_decode(text, offset)
        offset = end
        while text[offset] in " \t\r\n:":
            offset += 1
        _, end = decoder.raw_decode(text, offset)
        if key == "shared_ci":
            return (text[:offset] + json.dumps(sha) + text[end:]).rstrip("\r\n") + "\n"
        offset = end


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def sync_repositories(
    *, dev_root: Path | None = None, shared_ci_dir: Path | None = None,
    repos: str | Sequence[str] | None = None, include_local_only: bool = False,
    apply: bool = False,
) -> dict[str, Any]:
    provider = (shared_ci_dir or DEFAULT_SHARED_CI_DIR).expanduser().resolve()
    sha = _git(provider, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("shared-ci HEAD must resolve to a 40-character SHA")
    # Read committed templates at this exact SHA, never uncommitted provider edits.
    templates = {dest: subprocess.check_output(
        ["git", "-C", str(provider), "show", f"{sha}:{source}"], stderr=subprocess.PIPE, timeout=10,
    ) for dest, source in _TEMPLATE_PATHS.items()}
    contract_template = json.loads(templates[".github/repo-contract.json"], object_pairs_hook=_unique_object)
    if not isinstance(contract_template, dict) or "shared_ci" not in contract_template:
        raise ValueError("shared-ci contract template must be an object with shared_ci")
    targets, root = discover_target_repos(dev_root=dev_root, repos_csv=repos, include_local_only=include_local_only)
    targets = [path for path in targets if path.resolve() != provider]
    plan: list[dict[str, Any]] = []
    writes: list[tuple[Path, str, bytes, int | None]] = []
    for repo in targets:
        if not _git_repo(repo):
            raise ValueError(f"{repo.name}: sync target is not a git repository")
        items, actions = [], []
        for dest in ("scripts/verify", ".githooks/pre-push"):
            path = _safe_target(repo, dest)
            if not path.exists():
                items.append({"rule_id": "RG-001", "path": dest, "reason": "missing"})
                actions.append({"action": "copy_missing", "target": dest, "template_source": _TEMPLATE_PATHS[dest], "mode": "0o755"})
                writes.append((repo, dest, templates[dest], 0o755))
            elif not os.access(path, os.X_OK):
                items.append({"rule_id": "RG-001", "path": dest, "reason": "not_executable"})
                actions.append({"action": "chmod", "target": dest, "mode": "0o755"})
                writes.append((repo, dest, path.read_bytes(), 0o755))
        dest = ".github/repo-contract.json"
        path = _safe_target(repo, dest)
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        data = json.loads(text, object_pairs_hook=_unique_object) if path.exists() else copy.deepcopy(contract_template)
        if not isinstance(data, dict):
            raise ValueError(f"{repo.name}: repository contract must be a JSON object")
        if not text or data.get("shared_ci") != sha:
            items.append({"rule_id": "RG-006", "path": dest, "reason": "missing" if not text else "outdated_pin", "current_sha": data.get("shared_ci") if text else None})
            actions.append({"action": "update_pin" if text else "create_contract", "target": dest, "template_source": _TEMPLATE_PATHS[dest], "target_sha": sha})
            output = _contract_text(text, data, sha) if text else json.dumps({**data, "shared_ci": sha}, indent=2, ensure_ascii=False) + "\n"
            writes.append((repo, dest, output.encode("utf-8"), None))
        if items:
            plan.append({"repo": repo.name, "repo_path": str(repo), "rules": sorted({item["rule_id"] for item in items}), "items": items, "planned_actions": actions, "target_sha": sha})
    # Validate the entire plan before the first write. Existing custom entrypoints are never replaced.
    if apply:
        for repo, relative, content, mode in writes:
            path = _safe_target(repo, relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and mode is not None:
                path.chmod(mode)
            elif mode is not None:
                with path.open("xb") as handle:
                    handle.write(content)
                path.chmod(mode)
            else:
                path.write_bytes(content)
    return {
        "ok": True, "schema": "repo-kit-sync-all/v1", "skill": "repo-kit", "subcommand": "sync-all",
        "shared_ci_dir": str(provider), "shared_ci_head_sha": sha, "repos_scanned": len(targets),
        "drift_count": len(plan), "needs_sync_count": len(plan), "sync_plan": plan,
        "applied": apply, "synced_count": len(plan) if apply else 0,
        "synced_repos": [entry["repo"] for entry in plan] if apply else [],
    }


def run_sync_cli(args: argparse.Namespace, *, redact: Any) -> int:
    try:
        report = sync_repositories(dev_root=args.dev_root, shared_ci_dir=args.shared_ci_dir,
                                   repos=args.repos, include_local_only=args.include_local_only, apply=args.apply)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report = {"ok": False, "subcommand": "sync-all", "applied": False, "error": redact(str(exc))}
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"[repo-kit] sync-all: {redact(str(exc))}")
        return 2
    report = json.loads(redact(json.dumps(report, ensure_ascii=False)))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[repo-kit] sync-all: scanned={report['repos_scanned']} needs_sync={report['needs_sync_count']} applied={args.apply}")
        print(f"shared-ci {report['shared_ci_head_sha']} ({report['shared_ci_dir']})")
        for entry in report["sync_plan"]:
            print(f"  {entry['repo']}: {', '.join(entry['rules'])}")
            for action in entry["planned_actions"]:
                print(f"    {action['action']} {action['target']}")
    return 0


class _SelfDisclosingParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[repo-kit] CLI error: {message}\n"
            "  Fix: run repo_sync.py with --dev-root <dir> and optionally --repos <csv> --json.\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        raise SystemExit(2)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _SelfDisclosingParser(prog="repo_sync.py", description="Conservative shared-ci gate synchronization.")
    parser.add_argument("--dev-root", type=Path, default=DEFAULT_DEV_ROOT)
    parser.add_argument("--shared-ci-dir", type=Path, default=DEFAULT_SHARED_CI_DIR)
    parser.add_argument("--repos")
    parser.add_argument("--include-local-only", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    return run_sync_cli(parser.parse_args(list(sys.argv[1:] if argv is None else argv)), redact=lambda value: value)


if __name__ == "__main__":
    raise SystemExit(main())
