#!/usr/bin/env python3
"""Thin RSI-v2 CLI forwarder for modular and frozen skill-retro commands."""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
for _path in (_SCRIPT_DIR, _REPO_ROOT / "packages" / "rsi"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from retro_core.cli import COMMANDS, dispatch as _modular_dispatch
from rsi_evolution.legacy_cli_compat import (
    LEGACY_SUBCOMMANDS,
    _discover_skill_inventory,
    _is_safe_local_file,
    build_issue_markdown,
    collect_skill_retro_snapshot,
    compute_skill_roi_diagnostics,
    compute_skill_retro,
    evaluate_skill_uptake,
    mirror_skills_to_icloud,
    load_uptake_registry,
    main as _legacy_main,
    render_json_payload,
    verify_blind_review_findings,
)


def dispatch(argv: list[str] | None = None) -> int:
    """Route modular commands first, then the frozen RSI-v2 legacy shim."""
    values = list(sys.argv[1:] if argv is None else argv)
    result = _modular_dispatch(values)
    if result is not None:
        return int(result)
    return int(_legacy_main(values))


def main(argv: list[str] | None = None) -> int:
    return dispatch(argv)


__all__ = [
    "main", "dispatch", "COMMANDS", "LEGACY_SUBCOMMANDS", "render_json_payload",
    "verify_blind_review_findings", "collect_skill_retro_snapshot", "load_uptake_registry",
    "evaluate_skill_uptake", "compute_skill_roi_diagnostics", "compute_skill_retro",
    "_discover_skill_inventory", "mirror_skills_to_icloud", "build_issue_markdown", "_is_safe_local_file",
]


if __name__ == "__main__":
    raise SystemExit(main())
