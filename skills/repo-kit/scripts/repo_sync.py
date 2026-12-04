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

from gate_scope import _has_shared_ci_marker, repo_scope


REFERENCE_DOC = "skills/repo-kit/references/repo-bound-skills-and-gates.md"
DEFAULT_DEV_ROOT = Path("~/Development").expanduser()
DEFAULT_SHARED_CI_DIR = Path("~/Development/shared-ci").expanduser()
COMPACT_JSON_BYTES = 15_000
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


def _has_commit(repo: Path) -> bool:
    try:
        _git(repo, "rev-parse", "--verify", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return False
    return True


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


def _automatic_scope_classification(repo: Path, dev_root: Path) -> str:
    tracked_prepush = [
        path for path in (repo / ".githooks" / "pre-push", repo / "scripts" / "hooks" / "pre-push")
        if path.is_file()
    ]
    _, classification = repo_scope(
        repo,
        has_ci_yml=(repo / ".github" / "workflows" / "ci.yml").is_file(),
        tracked_prepush_candidates=tracked_prepush,
        dev_root=dev_root,
    )
    return classification


def _json_size(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def _compact_sync_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "repo": entry.get("repo"),
        "rules": list(entry.get("rules") or []),
        "planned_actions": [
            {key: action.get(key) for key in ("action", "target") if key in action}
            for action in (entry.get("planned_actions") or [])
            if isinstance(action, dict)
        ],
    }


def _compact_sync_report(report: dict[str, Any], *, force: bool = False, full: bool = False) -> dict[str, Any]:
    if full or (not force and _json_size(report) <= COMPACT_JSON_BYTES):
        return report
    raw_plan = list(report.get("sync_plan") or [])
    raw_synced = list(report.get("synced_repos") or [])
    raw_exempt = list(report.get("exempt_skipped_repos") or [])
    compacted = dict(report)
    compacted["summary_compacted"] = True
    compacted["sync_plan_total"] = len(raw_plan)
    compacted["sync_plan"] = [_compact_sync_entry(entry) for entry in raw_plan]
    compacted["sync_plan_truncated"] = 0
    compacted["synced_repos"] = raw_synced
    compacted["exempt_skipped_repos"] = raw_exempt
    compacted["exempt_skipped_repos_truncated"] = 0
    for plan_limit, synced_limit, exempt_limit in ((80, 80, 80), (32, 32, 32), (12, 12, 12), (4, 4, 4), (0, 0, 0)):
        compacted["sync_plan"] = compacted["sync_plan"][:plan_limit]
        compacted["sync_plan_truncated"] = max(0, len(raw_plan) - len(compacted["sync_plan"]))
        compacted["synced_repos"] = raw_synced[:synced_limit]
        compacted["exempt_skipped_repos"] = raw_exempt[:exempt_limit]
        compacted["exempt_skipped_repos_truncated"] = max(0, len(raw_exempt) - len(compacted["exempt_skipped_repos"]))
        if _json_size(compacted) <= COMPACT_JSON_BYTES:
            break
    return compacted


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
    # `--include-local-only` is an explicit local experimentation escape hatch;
    # preserve its legacy onboarding behavior while filtering normal root discovery.
    automatic_discovery = repos is None and not include_local_only
    exempt_skipped_repos: list[str] = []
    plan: list[dict[str, Any]] = []
    writes: list[tuple[Path, str, bytes, int | None]] = []
    for repo in targets:
        if not _git_repo(repo):
            raise ValueError(f"{repo.name}: sync target is not a git repository")

        # Preflight every target before scope filtering: malformed contracts and
        # symlinked gate paths must fail closed even for exempt repositories.
        target_paths = {
            dest: _safe_target(repo, dest)
            for dest in ("scripts/verify", ".githooks/pre-push", ".github/repo-contract.json")
        }
        contract_path = target_paths[".github/repo-contract.json"]
        contract_text = contract_path.read_text(encoding="utf-8") if contract_path.exists() else ""
        contract_data = (
            json.loads(contract_text, object_pairs_hook=_unique_object)
            if contract_path.exists() else None
        )
        if contract_path.exists() and not isinstance(contract_data, dict):
            raise ValueError(f"{repo.name}: repository contract must be a JSON object")

        if automatic_discovery:
            classification = _automatic_scope_classification(repo, root)
            if classification == "exempt_third_party_upstream":
                exempt_skipped_repos.append(repo.name)
                continue
            if classification == "exempt_non_contract" and _has_commit(repo):
                exempt_skipped_repos.append(repo.name)
                continue

        items, actions = [], []
        for dest in ("scripts/verify", ".githooks/pre-push"):
            path = target_paths[dest]
            if not path.exists():
                custom_hook = repo / "scripts" / "hooks" / "pre-push"
                if (
                    automatic_discovery
                    and dest == ".githooks/pre-push"
                    and custom_hook.is_file()
                    and not (repo / ".githooks").is_dir()
                ):
                    continue
                items.append({"rule_id": "RG-001", "path": dest, "reason": "missing"})
                actions.append({"action": "copy_missing", "target": dest, "template_source": _TEMPLATE_PATHS[dest], "mode": "0o755"})
                writes.append((repo, dest, templates[dest], 0o755))
            elif not os.access(path, os.X_OK):
                items.append({"rule_id": "RG-001", "path": dest, "reason": "not_executable"})
                actions.append({"action": "chmod", "target": dest, "mode": "0o755"})
                writes.append((repo, dest, path.read_bytes(), 0o755))

        contract_marker = contract_path.exists()
        data = contract_data if contract_data is not None else copy.deepcopy(contract_template)
        standalone_gate = (
            os.access(target_paths["scripts/verify"], os.X_OK)
            and (
                (repo / ".githooks").is_dir()
                or (repo / "scripts" / ".githooks").exists()
                or (repo / "scripts" / "hooks" / "pre-push").is_file()
            )
        )
        skip_standalone_contract = (
            automatic_discovery
            and not contract_marker
            and standalone_gate
            and not _has_shared_ci_marker(repo, contract_marker=False)
        )
        if not skip_standalone_contract and (not contract_text or data.get("shared_ci") != sha):
            dest = ".github/repo-contract.json"
            items.append({"rule_id": "RG-006", "path": dest, "reason": "missing" if not contract_text else "outdated_pin", "current_sha": data.get("shared_ci") if contract_text else None})
            actions.append({"action": "update_pin" if contract_text else "create_contract", "target": dest, "template_source": _TEMPLATE_PATHS[dest], "target_sha": sha})
            output = _contract_text(contract_text, data, sha) if contract_text else json.dumps({**data, "shared_ci": sha}, indent=2, ensure_ascii=False) + "\n"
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
        "shared_ci_dir": str(provider), "shared_ci_head_sha": sha,
        "repos_scanned": len(targets),
        "drift_count": len(plan), "needs_sync_count": len(plan), "sync_plan": plan,
        "applied": apply, "synced_count": len(plan) if apply else 0,
        "synced_repos": [entry["repo"] for entry in plan] if apply else [],
        "exempt_skipped_count": len(exempt_skipped_repos),
        "exempt_skipped_repos": sorted(exempt_skipped_repos),
    }


def run_sync_cli(args: argparse.Namespace, *, redact: Any) -> int:
    try:
        report = sync_repositories(dev_root=args.dev_root, shared_ci_dir=args.shared_ci_dir,
                                   repos=args.repos, include_local_only=args.include_local_only, apply=args.apply)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report = {"ok": False, "subcommand": "sync-all", "applied": False, "error": redact(str(exc))}
        sys.stderr.write(
            f"[repo-kit] sync-all error: {redact(str(exc))}\n"
            "  Fix: run repo_sync.py with --dev-root <dir> and optionally --repos <csv> --json.\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"[repo-kit] sync-all: {redact(str(exc))}")
        return 2
    report = json.loads(redact(json.dumps(report, ensure_ascii=False)))
    report = _compact_sync_report(
    report,
    force=bool(getattr(args, "compact", False)),
    full=bool(getattr(args, "full", False)),
    )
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
    parser.add_argument("--dev-root", "--root", "--dir", dest="dev_root", type=Path, default=DEFAULT_DEV_ROOT)
    parser.add_argument("--shared-ci-dir", type=Path, default=DEFAULT_SHARED_CI_DIR)
    parser.add_argument("--repos")
    parser.add_argument("--include-local-only", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--summary", "--compact", dest="compact", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    return run_sync_cli(parser.parse_args(list(sys.argv[1:] if argv is None else argv)), redact=lambda value: value)


if __name__ == "__main__":
    raise SystemExit(main())
