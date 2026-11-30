"""Scenario-conditioned repository scope and self-provider classification."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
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


def _git_config_path(repo_dir: Path) -> Path | None:
    git_entry = repo_dir / ".git"
    if git_entry.is_dir():
        return git_entry / "config"
    if not git_entry.is_file():
        return None
    pointer = _read_text(git_entry).strip()
    if not pointer.lower().startswith("gitdir:"):
        return None
    git_dir = Path(pointer.split(":", 1)[1].strip())
    if not git_dir.is_absolute():
        git_dir = (repo_dir / git_dir).resolve()
    commondir = _read_text(git_dir / "commondir").strip()
    if commondir:
        common = Path(commondir)
        if not common.is_absolute():
            common = (git_dir / common).resolve()
        return common / "config"
    return git_dir / "config"


def _parse_git_config(repo_dir: Path) -> dict[str, str]:
    config_path = _git_config_path(repo_dir)
    if config_path is None:
        return {}
    values: dict[str, str] = {}
    section = ""
    try:
        lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        section_match = re.fullmatch(r'\[([^]]+)\]', stripped)
        if section_match:
            section = section_match.group(1).strip()
            quoted = re.fullmatch(r'(\w+)\s+"([^"]+)"', section)
            if quoted:
                section = f"{quoted.group(1)}.{quoted.group(2)}"
            continue
        if "=" not in stripped or not section:
            continue
        key, value = (part.strip() for part in stripped.split("=", 1))
        values[f"{section}.{key}"] = value
    return values


def _git_config(repo_dir: Path, key: str) -> str:
    local = _parse_git_config(repo_dir).get(key, "")
    if local or _git_config_path(repo_dir) is not None:
        return local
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


def local_git_config(repo_dir: Path, key: str) -> str:
    """Return a local config value without spawning git."""
    return _parse_git_config(repo_dir).get(key, "")


def _git_remote_url(repo_dir: Path, remote: str = "origin") -> str:
    return _git_config(repo_dir, f"remote.{remote}.url")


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


@lru_cache(maxsize=1)
def _global_git_identity_values() -> tuple[str, ...]:
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "config", "--global", "--get-regexp", r"^user\.(name|email)$"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if proc.returncode != 0:
        return ()
    return tuple(line.split(None, 1)[1].strip() for line in proc.stdout.splitlines() if " " in line)


def _git_identity_values(repo_dir: Path) -> tuple[str, ...]:
    local = _parse_git_config(repo_dir)
    values = tuple(local[key] for key in ("user.name", "user.email") if local.get(key))
    return values or _global_git_identity_values()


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


def _dev_root_fingerprint(dev_root: Path) -> tuple[tuple[str, int, int], ...]:
    try:
        children = sorted(dev_root.iterdir(), key=lambda path: path.name)
    except OSError:
        return ()
    result: list[tuple[str, int, int]] = []
    for child in children:
        config_path = _git_config_path(child)
        if config_path is None:
            continue
        try:
            stat = config_path.stat()
        except OSError:
            continue
        result.append((str(child.resolve()), stat.st_mtime_ns, stat.st_size))
    return tuple(result)


@lru_cache(maxsize=32)
def _remote_owner_counts(dev_root_key: str, fingerprint: tuple[tuple[str, int, int], ...]) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for child_name, _, _ in fingerprint:
        owner, _ = _github_owner_repo(_git_remote_url(Path(child_name)))
        if owner:
            counts[owner.lower()] += 1
    return tuple(sorted(counts.items()))


def _dominant_remote_owner(dev_root: Path | None, *, exclude: Path) -> str:
    if dev_root is None or not dev_root.is_dir():
        return ""
    counts = Counter(dict(_remote_owner_counts(str(dev_root.resolve()), _dev_root_fingerprint(dev_root))))
    excluded_owner, _ = _github_owner_repo(_git_remote_url(exclude))
    if excluded_owner:
        counts[excluded_owner.lower()] -= 1
        if counts[excluded_owner.lower()] <= 0:
            del counts[excluded_owner.lower()]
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
