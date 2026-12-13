#!/usr/bin/env python3
"""Safely remove verified, retired RSI v1 home-directory clutter.

The default is a read-only plan.  Active RSI v2 and retro_core state is never
considered removable; only explicitly named legacy scratch artifacts qualify.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

_RSI_ROOT = Path(__file__).resolve().parents[1] / "packages" / "rsi"
if str(_RSI_ROOT) not in sys.path:
    sys.path.insert(0, str(_RSI_ROOT))
from rsi_evolution.legacy_cli_compat import _scrub_rg01_payload


LEGACY_ROOTS = (
    Path(".local") / "state" / "skill-retro",
    Path(".cache") / "skill-retro",
)
# These are the only legacy artifacts this command is allowed to remove.
ACTIVE_STATE_NAMES = frozenset(
    {
        "candidate-instincts.jsonl",
        "archived-deadwood.jsonl",
        "harvester-watermark.json",
        "freshness-watermarks.json",
    }
)
LEGACY_EXACT_NAMES = frozenset()


def _resolved(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _label(path: Path, home: Path) -> str:
    try:
        relative = path.relative_to(home)
    except ValueError:
        return "~"
    return "~" if not relative.parts else "~/" + relative.as_posix()


def _has_symlinked_ancestor(path: Path, home: Path) -> bool:
    """Reject every symlink directory component between home and path."""
    current = path.parent
    while current != home:
        if current.is_symlink():
            return True
        if not _inside(current, home) or current == current.parent:
            return True
        current = current.parent
    return False


def _is_protected_state(path: Path) -> bool:
    name = path.name.lower()
    return name in ACTIVE_STATE_NAMES or name in {f"{item}.lock" for item in ACTIVE_STATE_NAMES}


def _is_verified_legacy_artifact(path: Path) -> bool:
    name = path.name.lower()
    if name in LEGACY_EXACT_NAMES or name.endswith(".deprecated.json"):
        return True
    if name.startswith("skill-retro-probe") and name.endswith((".tmp", ".cache")):
        return True
    if name.startswith("multica-skills-autopilot") or name.startswith("skill-retro-diagnostic"):
        return True
    return name.startswith("legacy-") and name.endswith(".lock")


def _iter_legacy_files(home: Path, canonical: Path) -> tuple[list[Path], list[str]]:
    planned: list[Path] = []
    skipped: list[str] = [_label(canonical, home)]
    for relative_root in LEGACY_ROOTS:
        root = home / relative_root
        if _has_symlinked_ancestor(root, home) or root.is_symlink():
            skipped.append(_label(root, home))
            continue
        if not root.is_dir():
            continue
        for current, directories, filenames in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current)
            for directory in list(directories):
                candidate = current_path / directory
                if candidate.is_symlink() or _has_symlinked_ancestor(candidate, home):
                    skipped.append(_label(candidate, home))
                    directories.remove(directory)
            for filename in filenames:
                candidate = current_path / filename
                if candidate.is_symlink() or _has_symlinked_ancestor(candidate, home):
                    skipped.append(_label(candidate, home))
                    continue
                resolved_candidate = _resolved(candidate)
                if (
                    not _inside(candidate, home)
                    or not _inside(resolved_candidate, _resolved(home))
                    or _inside(resolved_candidate, canonical)
                    or _is_protected_state(candidate)
                ):
                    skipped.append(_label(candidate, home))
                    continue
                if candidate.is_file() and _is_verified_legacy_artifact(candidate):
                    planned.append(candidate)
    return sorted(set(planned)), sorted(set(skipped))


def clean_home(
    *,
    home_dir: Path | None = None,
    canonical_state_dir: Path | None = None,
    apply: bool = False,
) -> dict[str, object]:
    home = _resolved(home_dir or Path.home())
    canonical = _resolved(canonical_state_dir or (home / ".local" / "state" / "rsi-v2"))
    errors: list[str] = []
    if not home.is_dir():
        errors.append("home_dir must be an existing directory")
    if not _inside(canonical, home):
        errors.append("canonical_state_dir must remain inside home_dir")
    planned: list[Path] = []
    skipped: list[str] = []
    if not errors:
        planned, skipped = _iter_legacy_files(home, canonical)

    removed_count = 0
    if apply and not errors:
        resolved_home = _resolved(home)
        for path in planned:
            # Re-check the boundary and all ancestor components after planning.
            resolved_candidate = _resolved(path)
            if (
                not _inside(resolved_candidate, resolved_home)
                or _has_symlinked_ancestor(path, home)
                or path.is_symlink()
            ):
                skipped.append(_label(path, home))
                continue
            try:
                path.unlink()
                removed_count += 1
            except FileNotFoundError:
                continue
            except OSError:
                errors.append("remove_failed:" + _label(path, home))

    payload: dict[str, object] = {
        "ok": not errors,
        "mode": "apply" if apply else "dry-run",
        "home_dir": "~",
        "canonical_state_dir": _label(canonical, home),
        "planned_removals": [_label(path, home) for path in planned],
        "skipped_protected": sorted(set(skipped)),
        "removed_count": removed_count,
    }
    if errors:
        payload["errors"] = errors
    return _scrub_rg01_payload(payload)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Plan or apply bounded removal of verified legacy RSI home artifacts."
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Read-only plan (default).")
    modes.add_argument("--apply", action="store_true", help="Remove only verified legacy artifacts.")
    parser.add_argument("--home-dir", type=Path, default=None)
    parser.add_argument("--canonical-state-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="Emit one structured JSON object.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    payload = clean_home(home_dir=args.home_dir, canonical_state_dir=args.canonical_state_dir, apply=bool(args.apply))
    print(json.dumps(payload, ensure_ascii=False, indent=not args.json, sort_keys=True))
    return 0 if payload["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
