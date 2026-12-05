"""Four-layer skill inventory + separated `linked_collected_tools` discovery."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import platform
import re
import socket
import subprocess
from typing import Any, Mapping, Sequence

from .sanitize_and_io import (
    RadarInputError,
    build_freshness_entry,
    file_mtime_utc,
    is_safe_regular_file,
    probe_readable_dir,
    sanitize_logical_path,
    sanitize_radar_text,
)

DEFAULT_CLI_TARGETS: tuple[str, ...] = (
    "~/.agents/skills",
    "~/.copilot/skills",
    "~/.codex/skills",
    "~/.claude/skills",
)
DEFAULT_HOST_MANAGED_REL_ROOTS: tuple[str, ...] = (
    ".codex/skills/.system",
    ".claude/skills/.system",
    ".agents/skills/.system",
    ".copilot/skills/.system",
)
_EXECUTABLE_SUFFIXES = frozenset({".py", ".sh", ".ts"})
_EXCLUDED_DEV_DIRS = frozenset(
    {
        "user-skills",
        "worktrees",
        "job skills",
        "Skills",
        "handoff",
        "artifacts",
        "vendor-cache",
    }
)


def _local_work_roots(
    dev_root: Path, home_dir: Path, job_skills_dirs: Sequence[Path | str] | None
) -> list[Path]:
    return ([Path(p).expanduser() for p in job_skills_dirs] if job_skills_dirs is not None else [
        dev_root / "job skills", dev_root / "Skills" / "skills", home_dir / "Work" / ".agents" / "skills",
    ])


def resolve_host_profile(
    requested_profile: str, *, dev_root: Path, home_dir: Path,
    job_skills_dirs: Sequence[Path | str] | None = None,
    hw_model: str | None = None, hostname: str | None = None,
) -> tuple[str, str]:
    """Resolve local host scope; explicit profiles never inspect work skill directories."""
    if requested_profile in {"personal", "work"}:
        return requested_profile, "explicit"
    if requested_profile != "auto":
        raise RadarInputError("--profile must be auto, personal, or work")
    for root in _local_work_roots(dev_root, home_dir, job_skills_dirs):
        if not probe_readable_dir(root):
            continue
        try:
            if any(not child.name.startswith(".") and probe_readable_dir(child)
                   and is_safe_regular_file(child / "SKILL.md") for child in root.iterdir()):
                return "work", "auto"
        except OSError:
            continue
    if hw_model is None and platform.system() == "Darwin":
        try:
            result = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True, text=True,
                                    timeout=2, check=False)
            hw_model = result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            hw_model = ""
    model = str(hw_model or "").lower()
    host = (hostname if hostname is not None else socket.gethostname()).lower()
    if ("macmini" in model or model in {"mac14,3", "mac14,12", "mac16,10", "mac16,11", "mac18,5"}
            or "mac-mini" in host or "macmini" in host):
        return "personal", "auto"
    if "macbook" in model or "mbp" in host or "macbook" in host:
        return "work", "auto"
    return "personal", "auto"


def _skill_dir_digest(skill_dir: Path) -> str:
    digest = hashlib.sha256()
    try:
        children = sorted(skill_dir.rglob("*"))
    except OSError:
        return ""
    for child in children:
        if ".git" in child.parts or "__pycache__" in child.parts:
            continue
        try:
            if child.is_file():
                digest.update(str(child.relative_to(skill_dir)).encode("utf-8"))
                digest.update(child.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()


def _skill_has_executable_scripts(skill_dir: Path) -> bool:
    scripts_dir = skill_dir / "scripts"
    if not scripts_dir.is_dir():
        return False
    try:
        for child in scripts_dir.rglob("*"):
            if child.is_symlink() or "__pycache__" in child.parts or "skill_runtime" in child.parts:
                continue
            if child.is_file() and child.suffix in _EXECUTABLE_SUFFIXES:
                return True
    except OSError:
        return False
    return False


def _skill_has_eval_drawer(skill_dir: Path) -> bool:
    for rel in (
        "references/eval-cases.json",
        "scripts/data/defect-cases/index.json",
        "references/defect-cases/index.json",
    ):
        if (skill_dir / rel).is_file():
            return True
    return False


def _load_marketplace_categories(repo_root: Path) -> dict[str, str]:
    mp_path = repo_root / ".claude-plugin" / "marketplace.json"
    if not mp_path.is_file():
        return {}
    try:
        doc = json.loads(mp_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[str, str] = {}
    for entry in doc.get("plugins", []) if isinstance(doc, Mapping) else []:
        if isinstance(entry, Mapping) and entry.get("name") and entry.get("category"):
            out[str(entry["name"])] = str(entry["category"])
    return out


def _read_skill_category(skill_dir: Path, marketplace_cats: Mapping[str, str]) -> str:
    pjson = skill_dir / ".claude-plugin" / "plugin.json"
    if pjson.is_file():
        try:
            doc = json.loads(pjson.read_text(encoding="utf-8"))
            if isinstance(doc, Mapping) and doc.get("category"):
                return str(doc["category"]).strip()
        except (OSError, json.JSONDecodeError):
            pass
    if skill_dir.name in marketplace_cats:
        return marketplace_cats[skill_dir.name]
    return "workflow" if skill_dir.name == "nas-smart-home" else "uncategorized"


def _resolve_cli_targets(
    target_dirs: Sequence[Path | str] | None,
    *,
    home_dir: Path,
) -> list[Path]:
    if target_dirs is not None:
        return [Path(p).expanduser() for p in target_dirs]
    candidates = [
        home_dir / ".agents" / "skills",
        home_dir / ".copilot" / "skills",
        home_dir / ".codex" / "skills",
        home_dir / ".claude" / "skills",
    ]
    existing = [p for p in candidates if probe_readable_dir(p)]
    return existing


def _check_cli_mirror_sync(
    skill_dir: Path,
    canonical_digest: str,
    targets: Sequence[Path],
) -> tuple[bool, list[str]]:
    if not targets:
        return True, []
    drift_targets: list[str] = []
    resolved_canonical = skill_dir.resolve()
    for target_root in targets:
        link = target_root / skill_dir.name
        label = target_root.parent.name if target_root.name == "skills" else target_root.name
        if not link.exists() and not link.is_symlink():
            drift_targets.append(f"{label}:MISSING")
            continue
        if link.is_symlink() and not link.exists():
            drift_targets.append(f"{label}:BROKEN_SYMLINK")
            continue
        try:
            resolved_target = link.resolve()
            if resolved_target == resolved_canonical:
                continue
            if canonical_digest and _skill_dir_digest(resolved_target) == canonical_digest:
                continue
            drift_targets.append(f"{label}:DRIFT")
        except OSError:
            drift_targets.append(f"{label}:UNREADABLE")
    return len(drift_targets) == 0, drift_targets


def _probe_layer1_canonical(
    repo_root: Path,
    *,
    now_dt: datetime,
    home_dir: Path,
    target_dirs: Sequence[Path | str] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    skills_dir = repo_root / "skills"
    marketplace_cats = _load_marketplace_categories(repo_root)
    cli_targets = _resolve_cli_targets(target_dirs, home_dir=home_dir)
    items: list[dict[str, Any]] = []
    latest_mtime: datetime | None = file_mtime_utc(skills_dir)

    for child in sorted(skills_dir.iterdir()) if skills_dir.is_dir() else []:
        skill_md = child / "SKILL.md"
        if not child.is_dir() or not skill_md.is_file():
            continue
        mtime = file_mtime_utc(skill_md)
        if mtime and (latest_mtime is None or mtime > latest_mtime):
            latest_mtime = mtime
        has_scripts = _skill_has_executable_scripts(child)
        has_eval = _skill_has_eval_drawer(child)
        digest = _skill_dir_digest(child) if cli_targets else ""
        synced, drift = _check_cli_mirror_sync(child, digest, cli_targets)
        entry: dict[str, Any] = {
            "skill_id": child.name,
            "category": _read_skill_category(child, marketplace_cats),
            "has_scripts": has_scripts,
            "has_eval_cases": has_eval,
            "cli_mirror_synced": synced,
        }
        if drift:
            entry["drift_targets"] = drift
        items.append(entry)

    as_of = latest_mtime or now_dt
    freshness = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=as_of,
        reason="canonical_repo_skills_scanned",
        stale_after_days=0,
    )
    payload = {
        "collection_status": "observed",
        "count": len(items),
        "cli_targets_checked": [
            sanitize_logical_path(t, home_dir=home_dir) for t in cli_targets
        ],
        "skills": items,
    }
    return payload, freshness


def _is_inside_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _probe_layer2_repo_local(
    dev_root: Path,
    *,
    canonical_repo_root: Path,
    now_dt: datetime,
    home_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not probe_readable_dir(dev_root):
        fresh = build_freshness_entry(
            status="unavailable",
            now_dt=now_dt,
            as_of_dt=None,
            reason="dev_root_unavailable",
        )
        return (
            {
                "collection_status": "unavailable",
                "count": None,
                "reason": "dev_root_unavailable",
                "skills": [],
            },
            fresh,
        )

    items: list[dict[str, Any]] = []
    scanned_repos = 0
    latest_mtime: datetime | None = file_mtime_utc(dev_root)
    seen_keys: set[tuple[str, str]] = set()

    for repo_dir in sorted(dev_root.iterdir()):
        if repo_dir.name.startswith(".") or repo_dir.name in _EXCLUDED_DEV_DIRS:
            continue
        if not probe_readable_dir(repo_dir):
            continue
        if _is_inside_root(repo_dir, canonical_repo_root):
            continue
        scanned_repos += 1
        for rel_container in ("skills", ".claude/skills"):
            container = repo_dir / rel_container
            if not probe_readable_dir(container):
                continue
            for skill_dir in sorted(container.iterdir()):
                if skill_dir.name.startswith(".") or not probe_readable_dir(skill_dir):
                    continue
                skill_md = skill_dir / "SKILL.md"
                if not is_safe_regular_file(skill_md):
                    continue
                if _is_inside_root(skill_md, canonical_repo_root):
                    continue
                rel_path = f"{rel_container}/{skill_dir.name}/SKILL.md"
                dedupe_key = (repo_dir.name, rel_path)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                mtime = file_mtime_utc(skill_md)
                if mtime and (latest_mtime is None or mtime > latest_mtime):
                    latest_mtime = mtime
                items.append(
                    {
                        "skill_id": sanitize_radar_text(skill_dir.name, home_dir=home_dir),
                        "repo_name": sanitize_radar_text(repo_dir.name, home_dir=home_dir),
                        "relative_path": rel_path,
                        "has_scripts": _skill_has_executable_scripts(skill_dir),
                        "has_eval_cases": _skill_has_eval_drawer(skill_dir),
                    }
                )

    freshness = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=latest_mtime or now_dt,
        reason=f"scanned_{scanned_repos}_sibling_repos",
        stale_after_days=0,
    )
    return (
        {
            "collection_status": "observed",
            "count": len(items),
            "scanned_repo_count": scanned_repos,
            "skills": items,
        },
        freshness,
    )


def _probe_layer3_work_job_skills(
    dev_root: Path,
    *,
    canonical_repo_root: Path,
    now_dt: datetime,
    home_dir: Path,
    job_skills_dirs: Sequence[Path | str] | None = None,
    profile: str = "personal",
) -> tuple[dict[str, Any], dict[str, Any]]:
    if profile == "personal":
        reason = "personal_profile_excludes_work_layer"
        return ({"collection_status": "excluded_by_profile", "count": None, "reason": reason, "skills": []},
                build_freshness_entry(status="excluded_by_profile", now_dt=now_dt, reason=reason))
    dir_candidates = _local_work_roots(dev_root, home_dir, job_skills_dirs)
    observed_items: list[dict[str, Any]] = []
    observed_roots: list[str] = []
    latest_mtime: datetime | None = None

    for root in dir_candidates:
        if not probe_readable_dir(root):
            continue
        observed_roots.append(sanitize_logical_path(root, home_dir=home_dir, dev_root=dev_root))
        search_roots = [root]
        if (root / "skills").is_dir():
            search_roots.append(root / "skills")
        seen_ids: set[str] = {it["skill_id"] for it in observed_items}
        for sr in search_roots:
            if not probe_readable_dir(sr):
                continue
            for child in sorted(sr.iterdir()):
                if child.name.startswith(".") or not probe_readable_dir(child):
                    continue
                skill_md = child / "SKILL.md"
                if not is_safe_regular_file(skill_md) or _is_inside_root(skill_md, canonical_repo_root):
                    continue
                if child.name in seen_ids:
                    continue
                seen_ids.add(child.name)
                mtime = file_mtime_utc(skill_md)
                if mtime and (latest_mtime is None or mtime > latest_mtime):
                    latest_mtime = mtime
                observed_items.append(
                    {
                        "skill_id": sanitize_radar_text(child.name, home_dir=home_dir),
                        "source_root": sanitize_logical_path(sr, home_dir=home_dir, dev_root=dev_root),
                        "has_scripts": _skill_has_executable_scripts(child),
                    }
                )

    if observed_roots:
        freshness = build_freshness_entry(
            status="observed",
            now_dt=now_dt,
            as_of_dt=latest_mtime or now_dt,
            reason="work_job_skills_dir_mounted",
            stale_after_days=0,
        )
        return (
            {
                "collection_status": freshness["status"],
                "count": len(observed_items),
                "reason": freshness["reason"],
                "sources": observed_roots,
                "skills": observed_items,
            },
            freshness,
        )

    freshness = build_freshness_entry(
        status="unavailable",
        now_dt=now_dt,
        as_of_dt=None,
        reason="local_work_skills_dir_absent",
    )
    return (
        {
            "collection_status": "unavailable",
            "count": None,
            "reason": "local_work_skills_dir_absent",
            "skills": [],
        },
        freshness,
    )


def _probe_layer4_host_managed(
    *,
    now_dt: datetime,
    home_dir: Path,
    host_managed_roots: Sequence[Path | str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    roots = (
        [Path(p).expanduser() for p in host_managed_roots]
        if host_managed_roots is not None
        else [home_dir / rel for rel in DEFAULT_HOST_MANAGED_REL_ROOTS]
    )
    items: list[dict[str, Any]] = []
    latest_mtime: datetime | None = None
    checked_roots: list[str] = []

    for root in roots:
        if not probe_readable_dir(root):
            continue
        logical_root = sanitize_logical_path(root, home_dir=home_dir)
        checked_roots.append(logical_root)
        host_label = root.parts[-3].lstrip(".") if len(root.parts) >= 3 else root.name.lstrip(".")
        for child in sorted(root.iterdir()):
            if child.name.startswith(".") or not probe_readable_dir(child):
                continue
            skill_md = child / "SKILL.md"
            if not is_safe_regular_file(skill_md):
                continue
            mtime = file_mtime_utc(skill_md)
            if mtime and (latest_mtime is None or mtime > latest_mtime):
                latest_mtime = mtime
            logical_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", child.name.strip()).strip("-")
            if logical_id:
                items.append(
                    {
                        "skill_id": logical_id,
                        "host_family": sanitize_radar_text(host_label, home_dir=home_dir),
                        "governed_by_skill_contract": False,
                    }
                )

    if not checked_roots:
        fresh = build_freshness_entry(
            status="unavailable",
            now_dt=now_dt,
            as_of_dt=None,
            reason="no_host_managed_skill_roots_present",
        )
        return (
            {
                "collection_status": "unavailable",
                "count": None,
                "reason": "no_host_managed_skill_roots_present",
                "governed_by_skill_contract": False,
                "skills": [],
            },
            fresh,
        )

    fresh = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=latest_mtime or now_dt,
        reason="host_managed_system_skills_scanned",
        stale_after_days=0,
    )
    return (
        {
            "collection_status": "observed",
            "count": len(items),
            "governed_by_skill_contract": False,
            "roots_scanned": checked_roots,
            "skills": items,
        },
        fresh,
    )


def _infer_tool_node_affinities(name: str, remote_url: str = "") -> list[str]:
    hay = f"{name} {remote_url}".lower()
    affinities = ["P4"]
    if any(tok in hay for tok in ("design", "ui", "ux", "taste", "impeccable", "shader", "glass", "icon", "font", "kowalski", "swiftui")):
        affinities.append("E7")
    if any(tok in hay for tok in ("skill", "agent", "eval", "contract", "pocock", "harness")):
        affinities.append("P7")
    if any(tok in hay for tok in ("swift", "apple", "ios", "expo", "shipswift")):
        affinities.append("E4")
    if len(affinities) == 1:
        affinities.append("P5")
    return affinities


def _probe_linked_collected_tools(
    dev_root: Path,
    *,
    now_dt: datetime,
    home_dir: Path,
    tools_manifest_path: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidates = (
        [Path(tools_manifest_path).expanduser()]
        if tools_manifest_path is not None
        else [
            dev_root / "Personal" / "tools" / "repos-manifest.json",
            home_dir / ".agents" / "vault" / "tools" / "repos-manifest.json",
        ]
    )
    chosen: Path | None = next((p for p in candidates if is_safe_regular_file(p)), None)
    if chosen is None:
        fresh = build_freshness_entry(
            status="unavailable",
            now_dt=now_dt,
            as_of_dt=None,
            reason="collected_tools_manifest_absent",
        )
        return (
            {
                "taxonomy_role": "reference_vault_non_executable",
                "zero_execution_enforced": True,
                "collection_status": "unavailable",
                "repo_count": None,
                "note_count": None,
                "reason": "collected_tools_manifest_absent",
                "candidate_node_affinities": {},
                "repos": [],
            },
            fresh,
        )

    try:
        doc = json.loads(chosen.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        fresh = build_freshness_entry(
            status="unavailable",
            now_dt=now_dt,
            as_of_dt=None,
            reason="collected_tools_manifest_malformed",
        )
        return (
            {
                "taxonomy_role": "reference_vault_non_executable",
                "zero_execution_enforced": True,
                "collection_status": "unavailable",
                "repo_count": None,
                "note_count": None,
                "reason": "collected_tools_manifest_malformed",
                "candidate_node_affinities": {},
                "repos": [],
            },
            fresh,
        )

    raw_repos = doc.get("repos", []) if isinstance(doc, Mapping) else (doc if isinstance(doc, list) else [])
    repos_out: list[dict[str, Any]] = []
    affinity_counts: dict[str, int] = {}

    for entry in raw_repos:
        if not isinstance(entry, Mapping):
            continue
        raw_name = str(entry.get("name") or "").strip()
        if not raw_name:
            continue
        remote_url = sanitize_radar_text(str(entry.get("remote_url") or "").strip(), home_dir=home_dir)
        affinities = _infer_tool_node_affinities(raw_name, remote_url)
        for nid in affinities:
            affinity_counts[nid] = affinity_counts.get(nid, 0) + 1
        repos_out.append(
            {
                "name": sanitize_radar_text(raw_name, home_dir=home_dir),
                "commit_sha_short": str(entry.get("commit_sha") or "")[:8] or None,
                "node_affinities": affinities,
            }
        )

    tools_dir = chosen.parent
    note_count = 0
    if probe_readable_dir(tools_dir):
        note_count = sum(
            1
            for md in tools_dir.glob("*.md")
            if md.name.lower() != "readme.md" and is_safe_regular_file(md)
        )
        notes_sub = tools_dir / "notes"
        if probe_readable_dir(notes_sub):
            note_count += sum(1 for md in notes_sub.glob("*.md") if is_safe_regular_file(md))

    as_of = file_mtime_utc(chosen) or now_dt
    fresh = build_freshness_entry(
        status="observed",
        now_dt=now_dt,
        as_of_dt=as_of,
        reason="repos_manifest_parsed_zero_exec",
        stale_after_days=0,
    )
    return (
        {
            "taxonomy_role": "reference_vault_non_executable",
            "zero_execution_enforced": True,
            "collection_status": "observed",
            "manifest_path": sanitize_logical_path(chosen, home_dir=home_dir, dev_root=dev_root),
            "repo_count": len(repos_out),
            "note_count": note_count,
            "candidate_node_affinities": dict(sorted(affinity_counts.items())),
            "repos": repos_out,
        },
        fresh,
    )


def collect_four_layer_inventory(
    *,
    repo_root: Path,
    dev_root: Path,
    now_dt: datetime,
    home_dir: Path,
    target_dirs: Sequence[Path | str] | None = None,
    job_skills_dirs: Sequence[Path | str] | None = None,
    profile: str = "personal",
    host_managed_roots: Sequence[Path | str] | None = None,
    tools_manifest_path: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Collect the 4 skill layers plus separated `linked_collected_tools`."""
    l1, f1 = _probe_layer1_canonical(
        repo_root, now_dt=now_dt, home_dir=home_dir, target_dirs=target_dirs
    )
    l2, f2 = _probe_layer2_repo_local(
        dev_root, canonical_repo_root=repo_root, now_dt=now_dt, home_dir=home_dir
    )
    l3, f3 = _probe_layer3_work_job_skills(
        dev_root,
        canonical_repo_root=repo_root,
        now_dt=now_dt,
        home_dir=home_dir,
        job_skills_dirs=job_skills_dirs,
        profile=profile,
    )
    l4, f4 = _probe_layer4_host_managed(
        now_dt=now_dt, home_dir=home_dir, host_managed_roots=host_managed_roots
    )
    tools, f_tools = _probe_linked_collected_tools(
        dev_root, now_dt=now_dt, home_dir=home_dir, tools_manifest_path=tools_manifest_path
    )
    inventory = {
        "layer1_canonical_skills": l1,
        "layer2_repo_local_skills": l2,
        "layer3_work_job_skills": l3,
        "layer4_host_managed_skills": l4,
        "linked_collected_tools": tools,
    }
    freshness = {
        "layer1_canonical_skills": f1,
        "layer2_repo_local_skills": f2,
        "layer3_work_job_skills": f3,
        "layer4_host_managed_skills": f4,
        "linked_collected_tools": f_tools,
    }
    return inventory, freshness
