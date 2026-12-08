"""Modular engine package for `capability_radar.py` (`capability-radar/v1`)."""
from __future__ import annotations

from .bare_chat_probe import collect_bare_chat_gaps
from .graph_and_topics import build_nodes_and_edges, build_topic_join_matrix, read_proposals_jsonl
from .inventory_probe import collect_four_layer_inventory, resolve_host_profile
from .render_and_cli import (
    DEFAULT_COMPACT_JSON_MAX_BYTES,
    build_capability_radar,
    format_radar_json,
    render_radar_markdown,
    run_radar_cli,
)
from .sanitize_and_io import (
    DEFAULT_STATE_REL_PATH,
    SCHEMA_VERSION,
    RadarInputError,
    atomic_write_json,
    compute_host_scope,
    parse_utc_now,
    sanitize_radar_payload,
    sanitize_radar_text,
)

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
    "parse_utc_now",
    "read_proposals_jsonl",
    "render_radar_markdown",
    "resolve_host_profile",
    "run_radar_cli",
    "sanitize_radar_payload",
    "sanitize_radar_text",
]
