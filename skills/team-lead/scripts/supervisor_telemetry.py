#!/usr/bin/env python3
"""Runtime telemetry aggregation for Goal supervision."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
RSI_ROOT = REPO_ROOT / "packages" / "rsi"
for root in (REPO_ROOT, RSI_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from rsi_evolution.runtime_telemetry import (  # noqa: E402
    EVIDENCE_MODES,
    EvidenceMode,
    normalize_run_metrics,
    runtime_evidence,
)


def aggregate_runtime_evidence(
    goal_id: str, tasks: Sequence[Mapping[str, Any]], events: Sequence[str],
    *, evidence_mode: EvidenceMode = "unavailable",
) -> dict[str, Any]:
    records = [
        metric
        for task in tasks
        for metric in normalize_run_metrics(task.get("run_metrics"))
    ]
    return runtime_evidence(
        goal_id, records, status="done" if "GOAL_DONE" in events else "active",
        evidence_mode=evidence_mode,
    )
