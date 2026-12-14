"""RSI v2 Warehouse SourceCollector Adapters (7 real adapters + single-FD reader)."""

from __future__ import annotations

from .base import (
    EMPTY_SHA256,
    CollectorOutput,
    IncrementalReadResult,
    InfoFlowEventRecord,
    IngestWatermarkRecord,
    JevObservationRecord,
    SessionRecord,
    SkillExposureRecord,
    SourceCollector,
    SourceGenerationRecord,
    ToolEventRecord,
    classify_exposure_evidence,
    classify_privacy_scope,
    extract_skill_exposures_from_text,
    extract_structured_skill_invocation,
    merge_tool_call_lifecycle,
    open_readonly_sqlite,
    read_incremental_file,
    sha256_bytes,
    sha256_text,
    tool_event_attribution_metadata,
    utc_ms_to_cst_date,
)
from .cindy import CindyCollectorAdapter
from .claude_code import ClaudeCodeCollectorAdapter
from .codex import CodexCollectorAdapter
from .copilot_cli import CopilotCLICollectorAdapter
from .falcon_jev import FalconJevCollector, compute_jev_band
from .info_flow import InfoFlowCollectorAdapter, normalize_info_flow_channel
from .pi import PiCollectorAdapter

COLLECTOR_REGISTRY: dict[str, type[SourceCollector]] = {
    "pi_session": PiCollectorAdapter,
    "cindy_session": CindyCollectorAdapter,
    "copilot_cli_session": CopilotCLICollectorAdapter,
    "claude_code_session": ClaudeCodeCollectorAdapter,
    "codex_session": CodexCollectorAdapter,
    "info_flow_event": InfoFlowCollectorAdapter,
    "falcon_jev": FalconJevCollector,
}

__all__ = [
    "COLLECTOR_REGISTRY",
    "EMPTY_SHA256",
    "CindyCollectorAdapter",
    "ClaudeCodeCollectorAdapter",
    "CodexCollectorAdapter",
    "CollectorOutput",
    "CopilotCLICollectorAdapter",
    "FalconJevCollector",
    "IncrementalReadResult",
    "InfoFlowCollectorAdapter",
    "InfoFlowEventRecord",
    "IngestWatermarkRecord",
    "JevObservationRecord",
    "PiCollectorAdapter",
    "SessionRecord",
    "SkillExposureRecord",
    "SourceCollector",
    "SourceGenerationRecord",
    "ToolEventRecord",
    "classify_exposure_evidence",
    "classify_privacy_scope",
    "compute_jev_band",
    "extract_skill_exposures_from_text",
    "extract_structured_skill_invocation",
    "merge_tool_call_lifecycle",
    "normalize_info_flow_channel",
    "open_readonly_sqlite",
    "read_incremental_file",
    "sha256_bytes",
    "sha256_text",
    "tool_event_attribution_metadata",
    "utc_ms_to_cst_date",
]
