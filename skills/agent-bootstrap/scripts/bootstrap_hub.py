#!/usr/bin/env python3
"""Verify and self-mount the canonical cross-agent hub (~/.agents/)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
SKILLS_RUNTIME_DIR = REPO_ROOT / "skills" / "skill-contract" / "scripts"
if str(SKILLS_RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_RUNTIME_DIR))

from skill_runtime.cli_contract import SelfDisclosingArgumentParser, redact_text  # noqa: E402

REFERENCE = "skills/agent-bootstrap/SKILL.md"
EVAL_REFERENCE = "skills/agent-bootstrap/references/eval-cases.json"
SHARED_REPOS = (
    "shared-ci",
    "shared-design-system",
    "shared-swift-kits",
    "shared-telemetry",
)
VAULT_CATEGORIES = (
    "taste",
    "materials",
    "knowledge",
    "tools",
    "archive",
    "scripts",
)


class _BootstrapParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(f"bootstrap_hub.py error: {redact_text(message)}\n")
        sys.stderr.write("  Fix: run `python3 skills/agent-bootstrap/scripts/bootstrap_hub.py verify --json` or `mount --json`.\n")
        sys.stderr.write(f"  References: {REFERENCE} · {EVAL_REFERENCE}\n")
        raise SystemExit(2)


def _default_Profile_text() -> str:
    return """# AGENT_PROFILE — Canonical Cross-Agent Hub (`~/.agents/`)

This file is the concise (`<50` lines) global routing & taste entry point for all CLI agents and ADEs (`Cindy`, `Claude Code`, `Codex`, `Copilot CLI`, `Cursor`). For full mounting and verification rules, load `skills/agent-bootstrap/SKILL.md`.

## 1. Canonical Hub Layout (`~/.agents/`)
- `~/.agents/AGENT_PROFILE.md`: Global routing & taste profile (`~/.claude/CLAUDE.md` symlinks here).
- `~/.agents/skills/`: 31 canonical `user-skills` symlinks plus independently installed external skills, all preserving valid `SKILL.md` targets.
- `~/.agents/shared/`: Symlinks to the 4 active shared repos (`shared-ci`, `shared-design-system`, `shared-swift-kits`, `shared-telemetry`). `shared-design-tokens` is deprecated and removed.
- `~/.agents/vault`: Symlink to `~/Development/Personal` (`LeePepe/personal-vault` private Git repo).

## 2. Three-Tier Asset Boundary & Precedence
1. **L2 Repo-Local Project Taste (Highest Precedence for Project Work)**:
   - Always check `<repo>/AGENTS.md`, `<repo>/tech-context.md`, `<repo>/docs/`, and active `handoff/<goal>/{spec.md,design.md}` first.
2. **L3 Global Personal Taste (`~/.agents/vault/taste/`)**:
   - Read `taste/global/taste-principles.md` and `taste/global/typography-density.md` when designing or reviewing UI/UX. Unassigned selection receipts live in `taste/inbox/`.
3. **L1 Public Engine (`~/.agents/skills/` & `~/.agents/shared/`)**:
   - Pure skill methodologies, schemas (`taxonomy-v2.json`, `catalog.json`), and shared kits. Never store personal taste history or private notes inside `user-skills`.

## 3. On-Demand Vault Categories (`~/.agents/vault/`)
- **Never preload the entire vault.** Query on demand via each skill's bounded CLI (`<=12KB` stdout):
  - `taste/`: Global aesthetic principles & selection inbox (`my-designer`).
  - `materials/`: Optional 8D UI inspiration cards in `materials/ui-vault/` (`design-studio` `design_catalog.py --rag-query`).
  - `knowledge/`: Concept/craft cards & `topic-ledger.json` (`knowledge-digest` `digest_vault.py search`, symlinked at `knowledge-vault`).
  - `tools/`: Saved tool notes & `repos-manifest.json` (`save-tool` `tool_vault_search.py search`, symlinked at `collected-tools`; cloned repos cached in `~/Development/vendor-cache/collected-tools-repos/`; Mac mini: `bootstrap_hub.py` auto-links `vendor-cache` to the external disk).
  - `archive/`: Lightweight text-only Goal archives (`<project>/<goal-id>/`) maintained by `scripts/archive_handoffs.py`.

## 4. Zero-PII & Role-Abstraction Iron Law
- **Never hardcode PII**: Skills (`user-skills` & local job skills), prompts, scripts, and tests must NEVER hardcode real human names, account aliases, personal/colleague emails, or org-specific whitelists (use synthetic `alice`, `bob`, `mgr@example.com` in fixtures).
- **Semantic Role Signals**: Express routing and priority strictly via role/state signals (`sender.role == "manager"` / `"skip_manager"`, `chat_type == "1:1_direct"`, `@current_user`, `auth_token_expired`, `ci_gate_blocked`).
- **Local Relation Table**: Resolve live identities only at runtime from git-ignored `0600` `~/.local/state/wat-context/private-relations.json` (`0700` dir, graceful empty-set fallback when absent), enforced by `skill_contract.py audit --strict`.
"""


def _discover_canonical_skills(user_skills_root: Path) -> list[Path]:
    skills_dir = user_skills_root / "skills"
    if not skills_dir.is_dir():
        return []
    return sorted(
        p for p in skills_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (p / "SKILL.md").is_file()
    )


def _resolve_user_skills_root(dev_dir: Path, user_skills_root: Path | None) -> Path:
    if user_skills_root is not None:
        return user_skills_root
    canonical_root = dev_dir / "user-skills"
    if (canonical_root / "skills").is_dir():
        return canonical_root
    return REPO_ROOT


def _format_home_path(path: Path, home_dir: Path) -> str:
    try:
        relative = path.relative_to(home_dir)
    except ValueError:
        return redact_text(str(path))
    return "~" if relative == Path(".") else f"~/{relative.as_posix()}"


def mount_hub(
    *,
    home_dir: Path,
    dev_dir: Path,
    user_skills_root: Path | None = None,
    personal_vault_root: Path,
    sync_clients: bool = True,
    ssd_vendor_cache: Path | None = None,
) -> dict[str, Any]:
    user_skills_root = _resolve_user_skills_root(dev_dir, user_skills_root)
    agents_dir = home_dir / ".agents"
    agents_skills = agents_dir / "skills"
    agents_shared = agents_dir / "shared"
    agents_dir.mkdir(parents=True, exist_ok=True)
    agents_skills.mkdir(parents=True, exist_ok=True)
    agents_shared.mkdir(parents=True, exist_ok=True)

    vendor_cache = dev_dir / "vendor-cache"
    if ssd_vendor_cache is not None or dev_dir.resolve() == (home_dir / "Development").resolve():
        ssd_cache = ssd_vendor_cache if ssd_vendor_cache is not None else Path("/Volumes/SSD/Development/vendor-cache")
        if ssd_cache.is_dir() and not vendor_cache.exists() and not vendor_cache.is_symlink():
            dev_dir.mkdir(parents=True, exist_ok=True)
            vendor_cache.symlink_to(ssd_cache, target_is_directory=True)

    profile_path = agents_dir / "AGENT_PROFILE.md"
    if not profile_path.is_file():
        profile_path.write_text(_default_Profile_text(), encoding="utf-8")

    vault_link = agents_dir / "vault"
    if vault_link.is_symlink() or vault_link.is_file():
        vault_link.unlink()
    vault_link.symlink_to(personal_vault_root)

    for repo_name in SHARED_REPOS:
        target = dev_dir / repo_name
        link = agents_shared / repo_name
        if link.is_symlink() or link.is_file():
            link.unlink()
        link.symlink_to(target)

    # Remove any deprecated shared-design-tokens link if present
    deprecated_token_link = agents_shared / "shared-design-tokens"
    if deprecated_token_link.is_symlink() or deprecated_token_link.exists():
        if deprecated_token_link.is_symlink() or deprecated_token_link.is_file():
            deprecated_token_link.unlink()

    canonical_skills = _discover_canonical_skills(user_skills_root)
    canonical_names = {p.name for p in canonical_skills}

    target_skill_dirs = [agents_skills]
    if sync_clients:
        for client_rel in (".copilot/skills", ".codex/skills", ".claude/skills"):
            cdir = home_dir / client_rel
            cdir.mkdir(parents=True, exist_ok=True)
            target_skill_dirs.append(cdir)

    canonical_root = (user_skills_root / "skills").resolve(strict=False)
    for sdir in target_skill_dirs:
        for existing in list(sdir.iterdir()):
            if existing.name.startswith(".") or existing.name == "synced":
                continue
            if not existing.is_symlink():
                continue
            resolved = existing.resolve(strict=False)
            if not existing.exists():
                existing.unlink()
            elif existing.name in canonical_names:
                expected = (canonical_root / existing.name).resolve(strict=False)
                if resolved != expected:
                    existing.unlink()
            elif resolved.is_relative_to(canonical_root):
                existing.unlink()
        for skill_path in canonical_skills:
            link = sdir / skill_path.name
            if link.is_symlink() or link.is_file():
                link.unlink()
            elif link.is_dir():
                shutil.rmtree(link)
            link.symlink_to(skill_path.resolve(strict=False))

    if sync_clients:
        claude_dir = home_dir / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        claude_md = claude_dir / "CLAUDE.md"
        if claude_md.is_symlink() or claude_md.is_file():
            claude_md.unlink()
        claude_md.symlink_to(profile_path)

    return verify_hub(
        home_dir=home_dir,
        dev_dir=dev_dir,
        user_skills_root=user_skills_root,
        personal_vault_root=personal_vault_root,
        sync_clients=sync_clients,
    )


def verify_hub(
    *,
    home_dir: Path,
    dev_dir: Path,
    user_skills_root: Path | None = None,
    personal_vault_root: Path,
    require_mounted: bool = False,
    sync_clients: bool = True,
) -> dict[str, Any]:
    user_skills_root = _resolve_user_skills_root(dev_dir, user_skills_root)
    agents_dir = home_dir / ".agents"
    profile_path = agents_dir / "AGENT_PROFILE.md"
    agents_skills = agents_dir / "skills"
    agents_shared = agents_dir / "shared"
    vault_link = agents_dir / "vault"

    canonical_skills = _discover_canonical_skills(user_skills_root)
    canonical_names = [p.name for p in canonical_skills]

    profile_lines = len(profile_path.read_text(encoding="utf-8").splitlines()) if profile_path.is_file() else 0
    profile_ok = profile_path.is_file() and 0 < profile_lines < 50

    skill_links: list[str] = []
    broken_links: list[str] = []
    non_canonical_links: list[str] = []
    external_skills: list[str] = []
    canonical_root = (user_skills_root / "skills").resolve(strict=False)
    if agents_skills.is_dir():
        for entry in sorted(agents_skills.iterdir()):
            if entry.name.startswith(".") or entry.name == "synced":
                continue
            if entry.is_symlink():
                if not entry.exists():
                    broken_links.append(entry.name)
                    continue
                resolved = entry.resolve()
                if resolved.is_relative_to(canonical_root):
                    expected = (canonical_root / entry.name).resolve(strict=False)
                    if entry.name in canonical_names and resolved == expected:
                        skill_links.append(entry.name)
                    else:
                        non_canonical_links.append(entry.name)
                elif (resolved / "SKILL.md").is_file():
                    external_skills.append(entry.name)
                else:
                    non_canonical_links.append(entry.name)
            elif entry.is_dir() and (entry / "SKILL.md").is_file():
                external_skills.append(entry.name)

    broken_client_links: list[str] = []
    if sync_clients:
        claude_md = home_dir / ".claude/CLAUDE.md"
        if claude_md.is_symlink() and not claude_md.exists():
            broken_client_links.append(".claude/CLAUDE.md")
        for client_rel in (".claude/skills", ".copilot/skills", ".codex/skills"):
            client_dir = home_dir / client_rel
            if not client_dir.is_dir():
                continue
            for entry in sorted(client_dir.iterdir()):
                if entry.is_symlink() and not entry.exists():
                    broken_client_links.append(f"{client_rel}/{entry.name}")

    shared_links: list[str] = []
    if agents_shared.is_dir():
        for name in SHARED_REPOS:
            link = agents_shared / name
            if link.is_symlink():
                shared_links.append(name)

    vault_linked = vault_link.is_symlink() and Path(os.readlink(vault_link)).expanduser().resolve(strict=False) == personal_vault_root.expanduser().resolve(strict=False)
    vault_categories_present = [
        cat for cat in VAULT_CATEGORIES if (personal_vault_root / cat).is_dir()
    ]

    issues: list[str] = []
    if broken_client_links:
        issues.append(f"broken client symlinks: {broken_client_links}")
    if require_mounted:
        if not profile_ok:
            issues.append("AGENT_PROFILE.md missing or >= 50 lines")
        if broken_links:
            issues.append(f"broken skill symlinks: {broken_links}")
        if non_canonical_links:
            issues.append(f"non-canonical skill symlinks: {non_canonical_links}")
        if sorted(skill_links) != sorted(canonical_names):
            issues.append(f"skill count mismatch: linked={len(skill_links)} canonical={len(canonical_names)}")
        if sorted(shared_links) != sorted(SHARED_REPOS):
            issues.append(f"shared links mismatch: {shared_links}")
        if not vault_linked:
            issues.append("~/.agents/vault symlink missing or wrong target")

    return {
        "schema": "agent-bootstrap-hub/v1",
        "ok": len(issues) == 0,
        "agents_dir": _format_home_path(agents_dir, home_dir),
        "profile_exists": profile_path.is_file(),
        "profile_lines": profile_lines,
        "profile_within_50_lines": profile_ok,
        "canonical_skills_count": len(canonical_names),
        "linked_skills_count": len(skill_links),
        "broken_skill_links": broken_links,
        "broken_client_links": broken_client_links,
        "non_canonical_skill_links": non_canonical_links,
        "external_skills": sorted(external_skills),
        "external_skills_count": len(external_skills),
        "shared_links": shared_links,
        "vault_linked": vault_linked,
        "vendor_cache_ready": (dev_dir / "vendor-cache/collected-tools-repos").is_dir(),
        "vault_categories_present": vault_categories_present,
        "issues": issues,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = _BootstrapParser(description="Verify or mount the canonical ~/.agents cross-agent hub.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("verify", "Inspect ~/.agents hub topology and canonical skill/shared/vault links"),
        ("mount", "Create/heal ~/.agents/{AGENT_PROFILE.md,skills,shared,vault} and client symlinks"),
    ):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--home-dir", type=Path, default=Path.home())
        sp.add_argument("--dev-dir", type=Path, default=Path.home() / "Development")
        sp.add_argument("--user-skills-root", type=Path)
        sp.add_argument("--personal-vault-root", type=Path, default=Path.home() / "Development" / "Personal")
        sp.add_argument("--no-sync-clients", action="store_true")
        sp.add_argument("--require-mounted", action="store_true")
        sp.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "mount":
        payload = mount_hub(
            home_dir=args.home_dir.expanduser(),
            dev_dir=args.dev_dir.expanduser(),
            user_skills_root=args.user_skills_root.expanduser() if args.user_skills_root else None,
            personal_vault_root=args.personal_vault_root.expanduser(),
            sync_clients=not args.no_sync_clients,
        )
    else:
        payload = verify_hub(
            home_dir=args.home_dir.expanduser(),
            dev_dir=args.dev_dir.expanduser(),
            user_skills_root=args.user_skills_root.expanduser() if args.user_skills_root else None,
            personal_vault_root=args.personal_vault_root.expanduser(),
            require_mounted=args.require_mounted,
            sync_clients=not args.no_sync_clients,
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
