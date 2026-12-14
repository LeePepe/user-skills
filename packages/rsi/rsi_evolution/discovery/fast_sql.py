"""Deterministic zero-token discovery from read-only warehouse aggregates."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any

from rsi_warehouse import RSIWarehouse
from rsi_warehouse.rebuild import get_trusted_attribution_dws

from ..models import CandidateRecord
from .base import candidate_from_discovery, skill_target_ref


_SKILL_DAILY_GRAIN = (
    "event_date_cst", "device_id", "skill_version_sk", "model_harness_sk",
    "privacy_tier", "scope_id",
)
_WORKFLOW_INCIDENT_RULES = {
    kind: f"Review deterministic workflow incident: {kind}."
    for kind in (
        "authorization_overrun", "review_fail_storm", "goal_reopen_after_done",
        "simple_request_missing_intent", "ci_startup_failure", "full_review_fallback",
        "dispatch_runtime_anomaly",
    )
}


def is_workflow_incident_candidate(candidate: CandidateRecord) -> bool:
    return (
        candidate.origin_source == "fast_sql"
        and candidate.target_ref == "AGENTS.md"
        and candidate.imperative_rule in _WORKFLOW_INCIDENT_RULES.values()
    )


def _handoff_dedup_key(*parts: object) -> str:
    payload = "\x1f".join(str(part) for part in parts)
    return "event-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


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

    def _attribution_requires_trust(self) -> bool:
        """Require a verified snapshot for legacy data or any rebuild-managed warehouse."""
        try:
            _, rows = self._warehouse.store.query_readonly(
                """
                SELECT
                    EXISTS(
                        SELECT 1 FROM fact_skill_exposure
                        WHERE attribution_version IS NOT 'v1'
                    )
                    OR EXISTS(
                        SELECT 1 FROM fact_tool_event
                        WHERE attribution_version IS NOT 'v1'
                    ) AS has_legacy,
                    EXISTS(SELECT 1 FROM rsi_attribution_rebuild_run) AS has_rebuild
                """
            )
        except Exception:
            # Missing/partial attribution metadata must not turn raw aggregates
            # into trusted auto-heal evidence.
            return True
        if not rows:
            return True
        active = self._warehouse.store.get_active_attribution_version()
        has_active = bool(active and (active.get("active_attribution_version") or active.get("active_run_id")))
        return bool(rows[0].get("has_legacy") or rows[0].get("has_rebuild") or has_active)

    def _live_skill_rows_after_rebuild(self) -> list[dict[str, Any]]:
        # Snapshot membership identifies post-rebuild arrivals even when their
        # event date is historical. A mixed partition stays snapshot-only.
        _, rows = self._warehouse.store.query_readonly(
            """
            SELECT d.*
            FROM dws_skill_daily AS d, rsi_attribution_active_version AS active
            WHERE active.active_run_id IS NOT NULL AND active.active_attribution_version IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM fact_skill_exposure AS e
                  WHERE (e.event_date_cst, e.device_id, e.skill_version_sk, e.model_harness_sk,
                         e.privacy_tier, e.scope_id) =
                        (d.event_date_cst, d.device_id, d.skill_version_sk, d.model_harness_sk,
                         d.privacy_tier, d.scope_id)
                    AND e.version_resolution_status = 'resolved'
                    AND NOT EXISTS (
                        SELECT 1 FROM rsi_attribution_rebuild_snapshot AS s
                        WHERE s.target_attribution_version = active.active_attribution_version
                          AND s.skill_exposure_sk = e.skill_exposure_sk
                    )
              )
              AND NOT EXISTS (
                  SELECT 1 FROM fact_skill_exposure AS e
                  WHERE (e.event_date_cst, e.device_id, e.skill_version_sk, e.model_harness_sk,
                         e.privacy_tier, e.scope_id) =
                        (d.event_date_cst, d.device_id, d.skill_version_sk, d.model_harness_sk,
                         d.privacy_tier, d.scope_id)
                    AND (
                        e.attribution_version IS NOT 'v1'
                        OR EXISTS (
                            SELECT 1 FROM ods_generation_quarantine AS q
                            WHERE q.generation_id = e.source_generation_id
                        )
                        OR EXISTS (
                            SELECT 1 FROM fact_tool_event AS t
                            WHERE t.session_sk = e.session_sk
                              AND (t.attribution_version IS NOT 'v1' OR EXISTS (
                                  SELECT 1 FROM ods_generation_quarantine AS q
                                  WHERE q.generation_id = t.source_generation_id
                              ))
                        )
                    )
              )
            ORDER BY d.refreshed_at_utc_ms DESC, d.event_date_cst DESC, d.device_id,
                     d.skill_version_sk, d.model_harness_sk, d.privacy_tier, d.scope_id
            LIMIT ?
            """,
            (self._query_limit,),
        )
        return rows

    def _event_refs(self, row: Mapping[str, Any], *, confirmed: bool) -> list[str]:
        required = tuple(row.get(column) for column in _SKILL_DAILY_GRAIN)
        if any(value is None for value in required):
            return []
        version = row.get("target_attribution_version")
        if confirmed and version is not None:
            failures = """
              AND EXISTS (
                  SELECT 1 FROM rsi_attribution_rebuild_snapshot AS snapshot
                  WHERE snapshot.skill_exposure_sk = e.skill_exposure_sk
                    AND snapshot.target_attribution_version = ?
                    AND snapshot.failed_execution_count > 0
              )
            """
            required += (version,)
        elif confirmed:
            failures = """
              AND e.exposure_evidence_kind IN ('skill_invocation', 'script_execution')
              AND e.attributable_error_count > 0
            """
        else:
            failures = ""
        _, sessions = self._warehouse.store.query_readonly(
            f"""
            SELECT DISTINCT s.session_sk
            FROM fact_skill_exposure AS e
            INNER JOIN fact_session AS s ON s.session_sk = e.session_sk
            WHERE e.event_date_cst = ? AND e.device_id = ?
              AND e.skill_version_sk = ? AND e.model_harness_sk = ?
              AND e.privacy_tier = ? AND e.scope_id = ?
              {failures}
            ORDER BY s.session_sk
            """,
            required,
        )
        return [
            "event-" + hashlib.sha256(f"obs-session-{int(item['session_sk'])}".encode("utf-8")).hexdigest()[:16]
            for item in sessions
        ]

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
                    owner_cycle="weekly",
                    confidence="low",
                    attribution_status="legacy_unverified",
                    handoff_dedup_key=_handoff_dedup_key(
                        "rule",
                        row.get("rule_id"),
                        privacy_tier,
                        scope_id,
                    ),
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
                    owner_cycle="fast_heal",
                    confidence="low",
                    attribution_status="pending_verification",
                    evidence_summary={
                        "sampleSize": tool_events,
                        "denominator": tool_events,
                        "errorEventCount": error_events,
                    },
                    handoff_dedup_key=_handoff_dedup_key(
                        "tool-loop",
                        row.get("device_id"),
                        row.get("agent_host"),
                        row.get("event_date_cst"),
                        privacy_tier,
                        scope_id,
                    ),
                )
            )
        for row in self._rows("v_ads_workflow_incidents"):
            anomaly = str(row.get("anomaly_kind") or "")
            imperative = _WORKFLOW_INCIDENT_RULES.get(anomaly)
            if imperative is None:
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
                    imperative_rule=imperative,
                    natural_key={
                        "incident_kind": anomaly,
                        "occurrence": occurrence,
                        "device_id": str(row.get("device_id") or ""),
                        "channel_name": str(row.get("channel_name") or ""),
                        "event_date_cst": str(row.get("event_date_cst") or ""),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                    owner_cycle="fast_heal",
                    confidence="high",
                    attribution_status="dispatch_runtime_anomaly",
                    handoff_dedup_key=_handoff_dedup_key(
                        "workflow",
                        anomaly,
                        occurrence,
                        row.get("device_id"),
                        row.get("channel_name"),
                        privacy_tier,
                        scope_id,
                    ),
                )
            )
        require_trust = (
            self._attribution_requires_trust()
            if hasattr(self._warehouse, "store")
            else False
        )
        trusted_rows = get_trusted_attribution_dws(self._warehouse.store) if require_trust else None
        attribution_trusted = not require_trust or trusted_rows is not None
        if trusted_rows is None:
            skill_rows = self._rows("dws_skill_daily")
        else:
            # Prefer clean live rows over matching snapshots and give them room
            # in the bounded result even when rebuild history fills the limit.
            merged = {}
            for item in (*self._live_skill_rows_after_rebuild(), *trusted_rows):
                key = tuple(item.get(column) for column in _SKILL_DAILY_GRAIN)
                merged.setdefault(key, item)
            skill_rows = tuple(merged.values())[: self._query_limit]

        for row in skill_rows:
            verified_calls = int(row.get("verified_execution_count", 0) or 0)
            failed_calls = int(row.get("failed_execution_count", 0) or 0)
            unconfirmed_errors = int(row.get("unconfirmed_error_count", 0) or 0)
            legacy_errors = int(row.get("error_count", 0) or 0)
            if require_trust and not attribution_trusted:
                verified_calls = 0
                failed_calls = 0
            if verified_calls <= 0 and unconfirmed_errors <= 0 and legacy_errors <= 0:
                continue
            confirmed_failure = (
                verified_calls > 0
                and failed_calls > 0
                and failed_calls / verified_calls >= 0.10
            )
            if not confirmed_failure and unconfirmed_errors <= 0 and legacy_errors <= 0:
                continue
            privacy_tier = str(row.get("privacy_tier") or "work")
            scope_id = str(row.get("scope_id") or "work_quarantine")
            skill_slug = self._skill_slug(row)
            skill_version = row.get("skill_version_sk")
            event_date = str(row.get("event_date_cst") or row.get("metric_date_cst") or "")
            attribution_status = (
                "confirmed" if confirmed_failure
                else "pending_verification" if unconfirmed_errors > 0
                else "legacy_unverified"
            )
            if require_trust and not attribution_trusted:
                attribution_status = "legacy_unverified"
                confirmed_failure = False
            sample_size = verified_calls if confirmed_failure else max(unconfirmed_errors, 1)
            error_count = failed_calls if confirmed_failure else unconfirmed_errors
            imperative = (
                "Add a scoped guard for the verified attributable skill-exposure execution failure pattern."
                if confirmed_failure
                else "Review the unverified skill-exposure signal only after direct attribution evidence is available."
            )
            candidates.append(
                candidate_from_discovery(
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    target_ref=skill_target_ref(privacy_tier, skill_slug),
                    imperative_rule=imperative,
                    natural_key={
                        "event_date_cst": event_date,
                        "device_id": str(row.get("device_id") or ""),
                        "skill_version_sk": skill_version if skill_version is not None else skill_slug,
                        "model_harness_sk": row.get("model_harness_sk"),
                        "privacy_tier": privacy_tier,
                        "scope_id": scope_id,
                    },
                    owner_cycle="fast_heal" if confirmed_failure else "daily",
                    confidence=(
                        "high" if confirmed_failure and verified_calls >= 5
                        else "medium" if confirmed_failure
                        else "low"
                    ),
                    attribution_status=attribution_status,
                    evidence_summary={
                        "sampleSize": sample_size,
                        "denominator": sample_size,
                        "errorEventCount": error_count,
                        "eventRefs": self._event_refs(row, confirmed=confirmed_failure),
                    } if confirmed_failure or unconfirmed_errors > 0 else {},
                    handoff_dedup_key=_handoff_dedup_key(
                        "skill-execution",
                        event_date,
                        row.get("device_id"),
                        skill_version if skill_version is not None else skill_slug,
                        row.get("model_harness_sk"),
                        privacy_tier,
                        scope_id,
                    ),
                )
            )
        deduped = {candidate.candidate_id: candidate for candidate in candidates}
        return tuple(deduped[key] for key in sorted(deduped))


__all__ = ["FastSQLDiscoveryAdapter", "is_workflow_incident_candidate"]
