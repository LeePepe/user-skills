#!/usr/bin/env python3
"""Canonical shared Swift kit and copy-paste drift audit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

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
    "worktree-archives", "build", "Build", "artifacts",
}
_BRIDGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"PreviewHost.*Bridge.*\.swift$", re.IGNORECASE),
    re.compile(r"PreviewHost.*Board.*\.swift$", re.IGNORECASE),
    re.compile(r"PreviewHost.*Main.*\.swift$", re.IGNORECASE),
)


def _redact_path(path: Path, dev_root: Path) -> str:
    text = str(path)
    root = str(dev_root)
    if root and root != "/":
        text = text.replace(root, "~/Development")
    home = str(Path.home())
    if home and home != "/":
        text = text.replace(home, "~")
    return text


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
        dirs[:] = sorted(name for name in dirs if name not in _DEDUP_IGNORED_DIRS and not name.startswith("."))
        current_path = Path(current)
        files.extend(
            current_path / name
            for name in sorted(names)
            if (current_path / name).is_file() and not (current_path / name).is_symlink()
        )
    return files


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(64 * 1024):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _package_snapshot(path: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for file_path in _iter_dedup_files(path):
        try:
            relative = file_path.relative_to(path).as_posix()
        except ValueError:
            continue
        snapshot[relative] = _sha256_file(file_path)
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
        if entry.name.startswith(".") or entry.name in {"handoff", "handoffs", "worktrees", "artifacts", "workflow-evidence"}:
            continue
        if entry.is_dir() and not entry.is_symlink() and not _is_dataless_or_external(entry):
            repos.append(entry.resolve())
    return repos


def build_shared_dedup_report(*, dev_root: Path | None = None) -> dict[str, Any]:
    """Audit canonical Swift kits, package forks, and local PreviewHost bridges."""
    root = (dev_root or Path.home() / "Development").expanduser().resolve()
    repos = _shared_dedup_repositories(root)
    repo_by_name = {repo.name: repo for repo in repos}
    canonical_sources: dict[str, dict[str, Any]] = {}
    for kit, canonical_repo in CANONICAL_SHARED_KITS.items():
        repo = repo_by_name.get(canonical_repo)
        relative_path = _CANONICAL_KIT_PATHS[kit]
        package_path = repo / relative_path if repo else None
        snapshot = _package_snapshot(package_path) if package_path and package_path.is_dir() else {}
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
        canonical_snapshot = _package_snapshot(canonical_path)
        for repo in repos:
            package_paths = sorted(
                path for path in repo.rglob(kit)
                if path.is_dir() and not any(part in _DEDUP_IGNORED_DIRS for part in path.parts)
                and _is_swift_package_root(path, repo, kit)
            )
            for duplicate_path in package_paths:
                if repo.name == canonical_repo and duplicate_path.resolve() == canonical_path.resolve():
                    continue
                duplicate_snapshot = _package_snapshot(duplicate_path)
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
    return {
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
    }


def render_shared_dedup_cli(argv: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="repo_gate_auditor.py shared-dedup")
    parser.add_argument("--dev-root", "--root", "--dir", dest="dev_root", type=Path, default=None)
    parser.add_argument("--json", action="store_true", default=True)
    args = parser.parse_args(argv)
    return json.dumps(build_shared_dedup_report(dev_root=args.dev_root), ensure_ascii=False, indent=2)
