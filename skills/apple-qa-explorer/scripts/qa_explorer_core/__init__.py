"""Core implementation for the apple-qa-explorer CLI facade."""
from .driver_and_bridge import (
    capture_simulator_screenshot,
    default_screenshots_path,
    dispatch_timed_action,
    default_state_path,
    discover_qa_auth_token,
    discover_simulator_state_path,
    post_app_qa_command,
    post_simulator_qa_command,
    query_macos_ax_snapshot,
    run_designer_bridge,
    SUPPORTED_INSTRUMENTS_TEMPLATES,
    merge_xctrace_perf,
    parse_xctrace_export,
    run_instruments_xctrace,
)
from .perf_behavior_interaction import (
    audit_behavior_state_machine,
    audit_first_time_discoverability,
    audit_interaction_closed_loop,
    audit_perf_metrics,
)
from .rules_and_types import RULES, load_json_source
from .state_auditor import (
    AGENTIC_8_ACTIONS,
    audit_agentic_step_protocol,
    audit_runtime_state,
    compute_worst_of_platforms,
    normalize_runtime_state,
)

__all__ = [
    "AGENTIC_8_ACTIONS",
    "RULES",
    "audit_agentic_step_protocol",
    "audit_behavior_state_machine",
    "audit_first_time_discoverability",
    "audit_interaction_closed_loop",
    "audit_perf_metrics",
    "audit_runtime_state",
    "compute_worst_of_platforms",
    "normalize_runtime_state",
    "capture_simulator_screenshot",
    "default_screenshots_path",
    "default_state_path",
    "discover_qa_auth_token",
    "discover_simulator_state_path",
    "dispatch_timed_action",
    "load_json_source",
    "post_app_qa_command",
    "post_simulator_qa_command",
    "query_macos_ax_snapshot",
    "run_designer_bridge",
    "SUPPORTED_INSTRUMENTS_TEMPLATES",
    "merge_xctrace_perf",
    "parse_xctrace_export",
    "run_instruments_xctrace",
]
