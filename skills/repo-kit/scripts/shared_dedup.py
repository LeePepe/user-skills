#!/usr/bin/env python3
"""Canonical shared Swift kit and copy-paste drift audit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

REFERENCE_DOC = "skills/repo-kit/references/repo-bound-skills-and-gates.md"
COMPACT_JSON_BYTES = 15_000
CACHE_TTL_SECONDS = 60.0
CACHE_PATH = Path(tempfile.gettempdir()) / "repo-kit-shared-dedup-cache.json"

CANONICAL_SHARED_KITS: dict[str, str] = {
    "LokiKit": "shared-telemetry",
    "PreviewHostKit": "shared-swift-kits",
    "VoxPocketKit": "shared-swift-kits",
    "DesignKit": "shared-design-system",
    "Strata": "shared-design-system",
}
_CANONICAL_KIT_PATHS: dict[str, str] = {
    "LokiKit": "sdks/swift/Sources/LokiKit",
    "PreviewHostKit": "Sources/PreviewHostKit",
    "VoxPocketKit": "Sources/VoxPocketKit",
    "DesignKit": "Sources/Strata",
    "Strata": "Sources/Strata",
}
_DEDUP_IGNORED_DIRS = {
    ".build", ".git", ".swiftpm", "DerivedData", "node_modules", "worktrees",
    "worktree-archives", "build", "Build", "artifacts", ".venv", "venv", "target",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "Pods", "Carthage", "vendor",
    "data", "logs", "archive", "archives", "archived",
}
_BRIDGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"PreviewHost.*Bridge.*\.swift$", re.IGNORECASE),
    re.compile(r"PreviewHost.*Board.*\.swift$", re.IGNORECASE),
    re.compile(r"PreviewHost.*Main.*\.swift$", re.IGNORECASE),
)


def _redact_home(raw: Any) -> str:
    text = str(raw or "")
    home = str(Path.home())
    if home and home != "/":
        text = text.replace(home, "~")
    return text


def _redact_path(path: Path, dev_root: Path) -> str:
    text = str(path)
    root = str(dev_root)
    if root and root != "/":
        text = text.replace(root, "~/Development")
    return _redact_home(text)


def _is_dataless_or_external(path: Path) -> bool:
    try:
        return bool(getattr(path.stat(), "st_flags", 0) & 0x40000000) or path.is_mount()
    except OSError:
        return True


def _iter_dedup_files(root: Path) -> list[Path]:
    files: list[Path] = []
    if not root.is_dir():
        return files
    for current, dirs, names in os.walk(root, topdown=True):
        dirs[:] = sorted(
            name for name in dirs
            if name not in _DEDUP_IGNORED_DIRS
            and not name.startswith(".")
            and not name.endswith(("-archives", "-archived", "-worktrees"))
        )
        current_path = Path(current)
        files.extend(
            current_path / name
            for name in sorted(names)
            if (current_path / name).is_file() and not (current_path / name).is_symlink()
        )
    return files


def _iter_package_paths(repo: Path, kit: str) -> list[Path]:
    paths: list[Path] = []
    if not repo.is_dir():
        return paths
    for current, dirs, _ in os.walk(repo, topdown=True):
        dirs[:] = sorted(
            name for name in dirs
            if name not in _DEDUP_IGNORED_DIRS
            and not name.startswith(".")
            and not name.endswith(("-archives", "-archived", "-worktrees"))
        )
        current_path = Path(current)
        for name in dirs:
            if name == kit:
                candidate = current_path / name
                if _is_swift_package_root(candidate, repo, kit):
                    paths.append(candidate)
    return paths


def _load_cache(*, no_cache: bool) -> dict[str, Any]:
    if no_cache:
        return {"files": {}}
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if data.get("created_at", 0) + CACHE_TTL_SECONDS < time.time():
            return {"files": {}}
        return data if isinstance(data.get("files"), dict) else {"files": {}}
    except (OSError, ValueError, TypeError):
        return {"files": {}}


def _save_cache(cache: dict[str, Any], *, no_cache: bool) -> None:
    if no_cache:
        return
    cache = {"created_at": time.time(), "files": cache.get("files", {})}
    temporary = CACHE_PATH.with_suffix(f".{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
        temporary.replace(CACHE_PATH)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass


def _sha256_file(path: Path, cache: dict[str, Any] | None = None) -> str:
    try:
        stat = path.stat()
    except OSError:
        return ""
    key = str(path)
    cached = (cache or {}).get("files", {}).get(key)
    if cached and cached.get("mtime_ns") == stat.st_mtime_ns and cached.get("size") == stat.st_size:
        return str(cached.get("sha256", ""))
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(64 * 1024):
                digest.update(chunk)
    except OSError:
        return ""
    sha = digest.hexdigest()
    if cache is not None:
        cache.setdefault("files", {})[key] = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size, "sha256": sha}
    return sha


def _package_snapshot(path: Path, *, cache: dict[str, Any] | None = None) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for file_path in _iter_dedup_files(path):
        try:
            relative = file_path.relative_to(path).as_posix()
        except ValueError:
            continue
        snapshot[relative] = _sha256_file(file_path, cache)
    return snapshot


def _is_swift_package_root(path: Path, repo: Path, kit: str) -> bool:
    try:
        relative = path.relative_to(repo)
    except ValueError:
        return False
    parts = relative.parts
    lowered = {part.lower() for part in parts}
    if lowered & {".build", "docs", "fixtures", "deriveddata"}:
        return False
    if path.parent.name not in {"Sources", "Packages"}:
        return False
    if path.parent.name == "Sources" and path.parent.parent.name == kit:
        return False
    return True


def _shared_dedup_repositories(dev_root: Path) -> list[Path]:
    if not dev_root.is_dir():
        return []
    repos: list[Path] = []
    for entry in sorted(dev_root.iterdir(), key=lambda item: item.name.lower()):
        if (
            entry.name.startswith(".")
            or entry.name in {"handoff", "handoffs", "worktrees", "artifacts", "workflow-evidence"}
            or entry.name in {"archive", "archives", "archived"}
            or entry.name.endswith(("-archives", "-archived", "-worktrees"))
        ):
            continue
        if entry.is_dir() and not entry.is_symlink() and not _is_dataless_or_external(entry):
            repos.append(entry.resolve())
    return repos


def build_shared_dedup_report(*, dev_root: Path | None = None, no_cache: bool = False) -> dict[str, Any]:
    """Audit canonical Swift kits, package forks, and local PreviewHost bridges."""
    root_candidate = (dev_root or Path.home() / "Development").expanduser()
    if not root_candidate.exists():
        raise ValueError(f"development root does not exist: {root_candidate}")
    if not root_candidate.is_dir():
        raise ValueError(f"development root is not a directory: {root_candidate}")
    root = root_candidate.resolve()
    repos = _shared_dedup_repositories(root)
    cache = _load_cache(no_cache=no_cache)
    repo_by_name = {repo.name: repo for repo in repos}
    canonical_sources: dict[str, dict[str, Any]] = {}
    for kit, canonical_repo in CANONICAL_SHARED_KITS.items():
        repo = repo_by_name.get(canonical_repo)
        relative_path = _CANONICAL_KIT_PATHS[kit]
        package_path = repo / relative_path if repo else None
        snapshot = _package_snapshot(package_path, cache=cache) if package_path and package_path.is_dir() else {}
        canonical_sources[kit] = {
            "repo": canonical_repo,
            "path": relative_path,
            "exists": bool(package_path and package_path.is_dir()),
            "file_count": len(snapshot),
            "sha256": hashlib.sha256("".join(f"{name}:{sha}" for name, sha in sorted(snapshot.items())).encode()).hexdigest() if snapshot else None,
        }

    duplicate_packages: list[dict[str, Any]] = []
    for kit, canonical_repo in CANONICAL_SHARED_KITS.items():
        canonical = repo_by_name.get(canonical_repo)
        canonical_path = canonical / _CANONICAL_KIT_PATHS[kit] if canonical else None
        if not canonical_path or not canonical_path.is_dir():
            continue
        canonical_snapshot = _package_snapshot(canonical_path, cache=cache)
        for repo in repos:
            package_paths = sorted(_iter_package_paths(repo, kit))
            for duplicate_path in package_paths:
                if repo.name == canonical_repo and duplicate_path.resolve() == canonical_path.resolve():
                    continue
                duplicate_snapshot = _package_snapshot(duplicate_path, cache=cache)
                diverged_files = [
                    {"path": relative, "canonical_sha256": canonical_snapshot.get(relative), "duplicate_sha256": duplicate_snapshot.get(relative)}
                    for relative in sorted(set(canonical_snapshot) | set(duplicate_snapshot))
                    if canonical_snapshot.get(relative) != duplicate_snapshot.get(relative)
                ]
                duplicate_packages.append({
                    "kit": kit,
                    "canonical_repo": canonical_repo,
                    "canonical_path": _CANONICAL_KIT_PATHS[kit],
                    "repo": repo.name,
                    "path": duplicate_path.relative_to(repo).as_posix(),
                    "file_count": len(duplicate_snapshot),
                    "diverged_files_count": len(diverged_files),
                    "diverged_files": diverged_files,
                })

    local_bridge_copies: list[dict[str, Any]] = []
    for repo in repos:
        for file_path in _iter_dedup_files(repo):
            if any(pattern.search(file_path.name) for pattern in _BRIDGE_PATTERNS):
                local_bridge_copies.append({
                    "kit": "PreviewHostKit",
                    "repo": repo.name,
                    "path": file_path.relative_to(repo).as_posix(),
                    "sha256": _sha256_file(file_path),
                    "remediation": "replace local bridge with shared-swift-kits PreviewHostKit SPM dependency",
                })

    duplicate_packages.sort(key=lambda item: (item["repo"], item["kit"], item["path"]))
    local_bridge_copies.sort(key=lambda item: (item["repo"], item["path"]))
    base_steps: list[dict[str, Any]] = []
    seen_bases: set[str] = set()
    for kit, canonical_repo in CANONICAL_SHARED_KITS.items():
        if canonical_repo in seen_bases:
            continue
        seen_bases.add(canonical_repo)
        base_steps.append({
            "order": len(base_steps) + 1,
            "action": "converge_canonical_base",
            "repo": canonical_repo,
            "kits": [name for name, owner in CANONICAL_SHARED_KITS.items() if owner == canonical_repo],
            "instruction": "publish and pin the canonical package before consumer migrations",
        })
    migration_steps: list[dict[str, Any]] = []
    for item in duplicate_packages:
        migration_steps.append({
            "order": len(base_steps) + len(migration_steps) + 1,
            "action": "migrate_to_spm_dependency",
            "repo": item["repo"], "kit": item["kit"], "from_path": item["path"],
            "canonical_repo": item["canonical_repo"], "canonical_path": item["canonical_path"],
            "instruction": f"remove the local {item['kit']} copy and depend on {item['canonical_repo']} via SPM",
        })
    for item in local_bridge_copies:
        migration_steps.append({
            "order": len(base_steps) + len(migration_steps) + 1,
            "action": "migrate_to_spm_dependency",
            "repo": item["repo"], "kit": item["kit"], "from_path": item["path"],
            "canonical_repo": CANONICAL_SHARED_KITS[item["kit"]], "canonical_path": _CANONICAL_KIT_PATHS[item["kit"]],
            "instruction": "replace the local PreviewHost bridge with the canonical PreviewHostKit SPM dependency",
        })
    remediation_plan = base_steps + migration_steps
    report = {
        "ok": True,
        "schema": "repo-kit-shared-dedup/v1",
        "skill": "repo-kit",
        "subcommand": "shared-dedup",
        "dev_root": _redact_path(root, root),
        "canonical_shared_kits": dict(CANONICAL_SHARED_KITS),
        "canonical_sources": canonical_sources,
        "duplicate_packages": duplicate_packages,
        "local_bridge_copies": local_bridge_copies,
        "dedup_plan": remediation_plan,
        "remediation_plan": remediation_plan,
        "repos_scanned": len(repos),
        "duplicate_packages_count": len(duplicate_packages),
        "local_bridge_copies_count": len(local_bridge_copies),
        "reference": REFERENCE_DOC,
    }
    _save_cache(cache, no_cache=no_cache)
    return report


def _json_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def _compact_shared_dedup_report(
    payload: dict[str, Any], *, force: bool = False, full: bool = False
) -> dict[str, Any]:
    if full or (not force and _json_size(payload) <= COMPACT_JSON_BYTES):
        return payload
    compacted = dict(payload)
    compacted["summary_compacted"] = True
    raw_packages = list(payload.get("duplicate_packages", []))
    raw_plan = list(payload.get("dedup_plan", []))
    for limit in (32, 16, 8, 4, 0):
        packages = []
        for item in raw_packages:
            entry = dict(item)
            files = list(entry.get("diverged_files", []))
            entry["diverged_files_count"] = int(entry.get("diverged_files_count", len(files)))
            entry["diverged_files"] = files[:limit]
            if len(files) > limit:
                entry["diverged_files_truncated"] = len(files) - limit
            packages.append(entry)
        compacted["duplicate_packages"] = packages
        if len(raw_packages) > len(packages):
            compacted["duplicate_packages_truncated"] = len(raw_packages) - len(packages)
        if _json_size(compacted) <= COMPACT_JSON_BYTES:
            return compacted
    # Keep the contract keys while bounding plans and verbose bridge details.
    for limit in (32, 16, 8, 4, 0):
        compacted["dedup_plan"] = raw_plan[:limit]
        compacted["remediation_plan"] = raw_plan[:limit]
        compacted["dedup_plan_truncated"] = max(0, len(raw_plan) - limit)
        compacted["remediation_plan_truncated"] = max(0, len(raw_plan) - limit)
        if _json_size(compacted) <= COMPACT_JSON_BYTES:
            return compacted
    bridges = list(payload.get("local_bridge_copies", []))
    compacted["local_bridge_copies"] = bridges[:8]
    compacted["local_bridge_copies_truncated"] = max(0, len(bridges) - 8)
    return compacted


class _SelfDisclosingParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[repo-kit] CLI error: {_redact_home(message)}\n"
            "  Fix: run shared-dedup with --dev-root <dir> --json (or --summary/--full).\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        raise SystemExit(2)


def render_shared_dedup_cli(argv: list[str]) -> str:
    parser = _SelfDisclosingParser(prog="repo_gate_auditor.py shared-dedup")
    parser.add_argument("--dev-root", "--root", "--dir", dest="dev_root", type=Path, default=None)
    parser.add_argument("--summary", "--compact", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--json", action="store_true", default=True)
    args = parser.parse_args(argv)
    report = build_shared_dedup_report(dev_root=args.dev_root, no_cache=args.no_cache)
    return json.dumps(
        _compact_shared_dedup_report(report, force=args.summary, full=args.full),
        ensure_ascii=False,
        indent=2,
    )


def run_shared_dedup_cli(argv: list[str], *, redact: Any) -> int:
    try:
        print(render_shared_dedup_cli(argv))
        return 0
    except (OSError, ValueError) as exc:
        message = redact(str(exc))
        report = {
            "ok": False,
            "schema": "repo-kit-cli-error/v1",
            "skill": "repo-kit",
            "subcommand": "shared-dedup",
            "error": message,
            "reference": REFERENCE_DOC,
        }
        sys.stderr.write(
            f"[repo-kit] shared-dedup error: {message}\n"
            "  Fix: run shared-dedup with an existing --dev-root <dir> --json.\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    return run_shared_dedup_cli(
        list(sys.argv[1:] if argv is None else argv), redact=_redact_home
    )


if __name__ == "__main__":
    raise SystemExit(main())
