#!/usr/bin/env python3
"""Global Capability Radar (`capability-radar/v1`) deterministic zero-token CLI & API."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from radar_core import (  # noqa: E402
    DEFAULT_COMPACT_JSON_MAX_BYTES,
    DEFAULT_STATE_REL_PATH,
    SCHEMA_VERSION,
    RadarInputError,
    atomic_write_json,
    build_capability_radar,
    build_nodes_and_edges,
    build_topic_join_matrix,
    collect_bare_chat_gaps,
    collect_four_layer_inventory,
    compute_host_scope,
    format_radar_json,
    parse_utc_now,
    read_proposals_jsonl,
    render_radar_markdown,
    resolve_host_profile,
    run_radar_cli,
    sanitize_radar_payload,
    sanitize_radar_text,
)


def main(argv: Sequence[str] | None = None) -> int:
    """Execute `capability_radar.py` CLI."""
    return run_radar_cli(argv)


__all__ = [
    "DEFAULT_COMPACT_JSON_MAX_BYTES",
    "DEFAULT_STATE_REL_PATH",
    "RadarInputError",
    "SCHEMA_VERSION",
    "atomic_write_json",
    "build_capability_radar",
    "build_nodes_and_edges",
    "build_topic_join_matrix",
    "collect_bare_chat_gaps",
    "collect_four_layer_inventory",
    "compute_host_scope",
    "format_radar_json",
    "main",
    "parse_utc_now",
    "read_proposals_jsonl",
    "render_radar_markdown",
    "resolve_host_profile",
    "run_radar_cli",
    "sanitize_radar_payload",
    "sanitize_radar_text",
]


if __name__ == "__main__":
    raise SystemExit(main())
