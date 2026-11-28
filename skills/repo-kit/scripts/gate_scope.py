"""Scenario-conditioned repository scope and self-provider classification."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import subprocess
from typing import Sequence

_INCREMENTAL_VERIFY_RE = re.compile(
    r"(?:--changed\b|VERIFY_BASE\b|git\s+diff\s+--name-only|detect_changed_files|verify_runner\.py)",
    re.MULTILINE,
)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _git_config(repo_dir: Path, key: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo_dir), "config", "--get", key],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _git_remote_url(repo_dir: Path, remote: str = "origin") -> str:
    configured = _git_config(repo_dir, f"remote.{remote}.url")
    if configured:
        return configured
    cfg = _read_text(repo_dir / ".git" / "config")
    section = re.escape(remote)
    match = re.search(
        rf'(?ms)^\[remote "{section}"\]\s*\n(?:\s*[^\n]*\n)*?\s*url\s*=\s*(\S+)',
        cfg,
    )
    return match.group(1).strip() if match else ""


def _github_remote_slug(remote_url: str) -> str:
    match = re.search(r"github\.com[/:]([^/\s:]+/[^/\s#?]+)", remote_url.strip(), re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).rstrip("/.,;:)").removesuffix(".git")


def _github_owner_repo(remote_url: str) -> tuple[str, str]:
    slug = _github_remote_slug(remote_url)
    if "/" not in slug:
        return "", ""
    owner, repo = slug.split("/", 1)
    return owner, repo


def _git_identity_values(repo_dir: Path) -> tuple[str, ...]:
    values = tuple(
        value
        for key in ("user.name", "user.email")
        if (value := _git_config(repo_dir, key))
    )
    if values:
        return values
    cfg = _read_text(repo_dir / ".git" / "config")
    match = re.search(r"(?ms)^\[user\]\s*\n(.*?)(?=^\[|\Z)", cfg)
    if not match:
        return ()
    return tuple(
        value.strip()
        for value in re.findall(r"(?m)^\s*(?:name|email)\s*=\s*(.+)$", match.group(1))
        if value.strip()
    )


def _identity_owners(identity_values: Sequence[str]) -> set[str]:
    owners: set[str] = set()
    for value in identity_values:
        raw = value.strip().lower()
        if re.fullmatch(r"[a-z0-9][a-z0-9._-]*", raw):
            owners.add(raw)
        noreply = re.search(r"(?:\+|^)([a-z0-9][a-z0-9._-]*)(?:\[bot\])?@users\.noreply\.github\.com$", raw)
        if noreply:
            owners.add(noreply.group(1))
    return owners


def _dominant_remote_owner(dev_root: Path | None, *, exclude: Path) -> str:
    if dev_root is None or not dev_root.is_dir():
        return ""
    owners: list[str] = []
    try:
        children = tuple(dev_root.iterdir())
    except OSError:
        return ""
    for child in children:
        if child.resolve() == exclude.resolve() or not (child / ".git").exists():
            continue
        owner, _ = _github_owner_repo(_git_remote_url(child))
        if owner:
            owners.append(owner.lower())
    counts = Counter(owners)
    if not counts:
        return ""
    owner, count = counts.most_common(1)[0]
    second_count = counts.most_common(2)[1][1] if len(counts) > 1 else 0
    return "" if count == second_count else owner


def _has_shared_ci_marker(repo_dir: Path, *, contract_marker: bool) -> bool:
    if contract_marker:
        return True
    candidates = [repo_dir / "AGENTS.md"]
    workflow_dir = repo_dir / ".github" / "workflows"
    try:
        candidates.extend(workflow_dir.glob("*.yml"))
        candidates.extend(workflow_dir.glob("*.yaml"))
    except OSError:
        pass
    return any("shared-ci" in _read_text(path).lower() for path in candidates)


_UPSTREAM_DOCS = ("README.md", "CONTRIBUTING.md", "SECURITY.md", "pyproject.toml", "package.json")
_PLACEHOLDER_OWNERS = {"your-org", "org", "example", "owner"}


def _documented_upstream(repo_dir: Path, *, origin_owner: str, origin_repo: str) -> bool:
    expected_repo = origin_repo.lower().removesuffix(".git")
    for name in _UPSTREAM_DOCS:
        text = _read_text(repo_dir / name)
        for match in re.finditer(r"github\.com[/:]([^/\s\"'<>)]+)/([^/\s\"'<>)]*)", text, re.IGNORECASE):
            owner = match.group(1).lower()
            repo = match.group(2).rstrip("/.,;:").removesuffix(".git").lower()
            if owner not in _PLACEHOLDER_OWNERS and owner != origin_owner.lower() and repo == expected_repo:
                return True
    return False


def _recent_authors(repo_dir: Path) -> tuple[str, ...]:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo_dir), "log", "-n", "20", "--format=%an%x09%ae"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(line.strip().lower() for line in proc.stdout.splitlines() if line.strip()) if proc.returncode == 0 else ()


def _has_owner_authored_commit(repo_dir: Path, *, owner: str, identity_values: Sequence[str]) -> bool:
    needles = {owner.lower(), *(value.lower() for value in identity_values if value.strip())}
    return any(needle in author for author in _recent_authors(repo_dir) for needle in needles)


def _has_tech_context(repo_dir: Path) -> bool:
    for candidate in (repo_dir / "tech-context.md", repo_dir / "docs" / "tech-context.md"):
        if candidate.is_file():
            return True
    try:
        return any(
            candidate.is_file()
            for candidate in repo_dir.rglob("tech-context.md")
            if ".git" not in candidate.parts and "node_modules" not in candidate.parts
        )
    except OSError:
        return False


def repo_scope(
    repo_dir: Path,
    *,
    has_ci_yml: bool,
    tracked_prepush_candidates: Sequence[Path],
    dev_root: Path | None = None,
) -> tuple[bool, str]:
    contract_marker = (repo_dir / ".github" / "repo-contract.json").is_file()
    hook_marker = (repo_dir / ".githooks").is_dir() or (repo_dir / "scripts" / "hooks").is_dir()
    context_marker = _has_tech_context(repo_dir)
    agents_marker = (repo_dir / "AGENTS.md").is_file()
    code_dirs = ("Packages", "Sources", "src", "lib", "app", "Apps", "Tests", "test")
    code_surface = any((repo_dir / name).is_dir() for name in code_dirs) or any(
        (repo_dir / name).is_file() for name in ("Package.swift", "pyproject.toml", "package.json", "go.mod", "Cargo.toml")
    )
    code_surface = code_surface or any(repo_dir.glob("*.py"))

    origin_owner, origin_repo = _github_owner_repo(_git_remote_url(repo_dir, "origin"))
    identity_values = _git_identity_values(repo_dir)
    known_owners = _identity_owners(identity_values)
    dominant_owner = _dominant_remote_owner(dev_root, exclude=repo_dir)
    if dominant_owner:
        known_owners.add(dominant_owner)
    origin_owner_mismatch = bool(origin_owner and known_owners and origin_owner.lower() not in known_owners)
    upstream_owner, upstream_repo = _github_owner_repo(_git_remote_url(repo_dir, "upstream"))
    upstream_remote_evidence = bool(
        origin_repo
        and upstream_repo.lower() == origin_repo.lower()
        and upstream_owner
        and upstream_owner.lower() != origin_owner.lower()
    )
    documented_evidence = bool(
        origin_owner
        and origin_repo
        and _documented_upstream(repo_dir, origin_owner=origin_owner, origin_repo=origin_repo)
        and not _has_owner_authored_commit(repo_dir, owner=origin_owner, identity_values=identity_values)
    )
    shared_ci_marker = _has_shared_ci_marker(repo_dir, contract_marker=contract_marker)
    personal_namespace_fork = bool(
        origin_owner
        and origin_repo
        and origin_owner.lower() in known_owners
        and not shared_ci_marker
        and (upstream_remote_evidence or documented_evidence)
    )
    third_party_upstream = bool((origin_owner_mismatch or personal_namespace_fork) and not shared_ci_marker)

    explicit_marker = contract_marker or hook_marker or context_marker or bool(tracked_prepush_candidates)
    owned_active_surface = has_ci_yml and code_surface and not third_party_upstream
    owned_context_surface = agents_marker and (has_ci_yml or code_surface) and not third_party_upstream
    if third_party_upstream:
        return False, "exempt_third_party_upstream"
    if explicit_marker or owned_active_surface or owned_context_surface:
        return True, "active_engineering"
    return False, "exempt_non_contract"


def is_self_provider_verify(repo_dir: Path, verify_code: str) -> bool:
    if repo_dir.name == "shared-ci":
        return True
    if not re.search(r"ThreadPoolExecutor|ProcessPoolExecutor|VERIFY_JOBS", verify_code):
        return False
    docs = "\n".join(_read_text(repo_dir / name) for name in ("README.md", "ai/README.md", "ai/repo-contract.md", "scripts/verify"))
    return bool(
        re.search(r"self[- ]provider", docs, re.IGNORECASE)
        and re.search(r"\bfast\b", docs, re.IGNORECASE)
        and not _INCREMENTAL_VERIFY_RE.search(verify_code)
    )
