"""Deterministic zero-token discovery from read-only warehouse aggregates."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rsi_warehouse import RSIWarehouse

from ..models import CandidateRecord
from .base import candidate_from_discovery, skill_target_ref


class FastSQLDiscoveryAdapter:
    """Mine confirmed unobserved rules and local error/retry-loop aggregates."""

    track_name = "fast_sql"

    def __init__(self, warehouse: RSIWarehouse, *, query_limit: int = 1000) -> None:
        if not isinstance(warehouse, RSIWarehouse):
            raise TypeError("warehouse must be RSIWarehouse")
        if type(query_limit) is not int or not 1 <= query_limit <= 5000:
            raise ValueError("query_limit must be in 1..5000")
        self._warehouse = warehouse
        self._query_limit = query_limit

    def _rows(self, view: str) -> tuple[Mapping[str, Any], ...]:
        result = self._warehouse.run_query(view, level="L1", limit=self._query_limit)
        rows = result.get("rows", ()) if isinstance(result, Mapping) else ()
        return tuple(row for row in rows if isinstance(row, Mapping))

    def _skill_slug(self, row: Mapping[str, Any]) -> str | None:
        slug = row.get("skill_slug")
        if isinstance(slug, str) and slug.strip():
            return slug.strip()
        version = row.get("skill_version_sk")
        if version is None:
            return None
        # DWS carries the version surrogate, not the slug. Resolve its scoped
        # DIM identity through the warehouse's existing connection only.
        conn = self._warehouse.store._conn
        version_row = conn.execute(
            "SELECT skill_slug FROM dim_skill_version "
            "WHERE skill_version_sk = ? AND privacy_tier = ? AND scope_id = ?",
            (version, row.get("privacy_tier"), row.get("scope_id")),
        ).fetchone()
        return str(version_row["skill_slug"]) if version_row is not None else None

    def discover(self, **_: Any) -> tuple[CandidateRecord, ...]:
        candidates: list[CandidateRecord] = []
        for row in self._rows("v_ads_unobserved_rule_refs_30d"):
            if int(row.get("unobserved_confirmed", 0) or 0) != 1:
                continue
            privacy_tier = str(row.get("privacy_tier") or "work")
            scope_id = str(row.get("scope_id") or "work_quarantine")
            skill_slug = row.get("skill_slug")
            candidates.append(
                candidate_from_discovery(
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    target_ref=skill_target_ref(privacy_tier, skill_slug),
                    imperative_rule=f"Review unobserved rule {row.get('rule_id', 'rule')} for retention or remediation.",
                    natural_key={
                        "rule_id": str(row.get("rule_id") or "rule"),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                )
            )
        for row in self._rows("session_grain_summary"):
            tool_events = int(row.get("tool_events", 0) or 0)
            error_events = int(row.get("tool_error_events", 0) or 0)
            if error_events <= 0 or tool_events <= 0:
                continue
            retry_ratio = error_events / tool_events
            if retry_ratio < 0.20 and error_events < 3:
                continue
            privacy_tier = str(row.get("privacy_tier") or "work")
            scope_id = str(row.get("scope_id") or "work_quarantine")
            candidates.append(
                candidate_from_discovery(
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    target_ref="AGENTS.md",
                    imperative_rule="Reduce deterministic tool retry and error-loop friction before the next run.",
                    natural_key={
                        "device_id": str(row.get("device_id") or ""),
                        "agent_host": str(row.get("agent_host") or ""),
                        "event_date_cst": str(row.get("event_date_cst") or ""),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                )
            )
        for row in self._rows("v_ads_workflow_incidents"):
            anomaly = str(row.get("anomaly_kind") or "")
            if anomaly not in {
                "authorization_overrun", "review_fail_storm", "goal_reopen_after_done",
                "simple_request_missing_intent", "ci_startup_failure", "full_review_fallback",
            }:
                continue
            privacy_tier = str(row.get("privacy_tier") or "work")
            scope_id = str(row.get("scope_id") or "work_quarantine")
            occurrence = str(row.get("flow_event_natural_id") or row.get("event_date_cst") or "window")
            candidates.append(
                candidate_from_discovery(
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    target_ref="AGENTS.md",
                    imperative_rule=f"Review deterministic workflow incident: {anomaly}.",
                    natural_key={
                        "incident_kind": anomaly,
                        "occurrence": occurrence,
                        "device_id": str(row.get("device_id") or ""),
                        "channel_name": str(row.get("channel_name") or ""),
                        "event_date_cst": str(row.get("event_date_cst") or ""),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                )
            )
        for row in self._rows("dws_skill_daily"):
            exposure_count = int(row.get("exposure_count", 0) or 0)
            error_count = int(row.get("error_count", 0) or 0)
            if error_count <= 0 or exposure_count <= 0 or error_count / exposure_count < 0.10:
                continue
            privacy_tier = str(row.get("privacy_tier") or "work")
            scope_id = str(row.get("scope_id") or "work_quarantine")
            skill_slug = self._skill_slug(row)
            skill_version = row.get("skill_version_sk")
            event_date = str(row.get("event_date_cst") or row.get("metric_date_cst") or "")
            candidates.append(
                candidate_from_discovery(
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    target_ref=skill_target_ref(privacy_tier, skill_slug),
                    imperative_rule="Add a scoped guard for the observed repeated skill-exposure error pattern.",
                    natural_key={
                        "event_date_cst": event_date,
                        "device_id": str(row.get("device_id") or ""),
                        "skill_version_sk": skill_version if skill_version is not None else skill_slug,
                        "model_harness_sk": row.get("model_harness_sk"),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                )
            )
        deduped = {candidate.candidate_id: candidate for candidate in candidates}
        return tuple(deduped[key] for key in sorted(deduped))


__all__ = ["FastSQLDiscoveryAdapter"]
