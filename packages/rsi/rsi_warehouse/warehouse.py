"""RSIWarehouse Data Plane facade (zero upward imports to eval or control planes)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal

from .models import (
    SCHEMA_VERSION,
    DisclosureLevel,
    EvidenceDraft,
    EvidenceRef,
    IngestReceipt,
    QueryResult,
    SessionDossierDraft,
    SessionKey,
    SkillExposureSummary,
    ToolSummary,
)
from .store import (
    WarehouseStore,
    _parse_canonical_generation_id,
    _require_exact_int,
    utc_ms_to_cst_date,
)

_ALLOWED_VIEWS: frozenset[str] = frozenset(
    {
        "v_ads_skill_version_comparison",
        "v_ads_unobserved_rule_refs_30d",
        "v_ads_zombie_skills_60d",
        "v_ads_active_evolution_queue",
        "v_ads_rsi_meta_health",
        "v_ads_jev_grey_zone_queue",
        "v_ads_shadow_rule_readiness",
        "dws_skill_daily",
        "dws_collection_coverage_daily",
        "session_grain_summary",
        "v_ads_workflow_incidents",
    }
)

_ALLOWED_FILTER_COLUMNS: frozenset[str] = frozenset(
    {
        "privacy_tier",
        "scope_id",
        "skill_slug",
        "device_id",
        "rule_id",
        "event_date_cst",
        "coverage_state",
        "coverage_status",
        "shadow_status",
        "queue_lane",
        "source_kind",
    }
)

_TRACKED_COUNT_TABLES: tuple[str, ...] = (
    "dim_device",
    "dim_agent_host",
    "dim_repo",
    "dim_model_harness",
    "dim_skill_version",
    "dim_rule",
    "dim_coverage_expectation",
    "ods_source_generation",
    "ods_ingest_watermark",
    "fact_session",
    "fact_tool_event",
    "fact_skill_exposure",
    "fact_info_flow_event",
    "fact_jev_observation",
    "fact_candidate",
    "dim_shadow_trial",
    "fact_shadow_evaluation",
    "fact_shadow_label_event",
    "dws_collection_coverage_daily",
    "dws_skill_daily",
)

_SESSION_GRAIN_SUMMARY_SQL = """
WITH RECURSIVE session_dates AS (
    SELECT
        session_sk,
        event_date_cst,
        MAX(event_date_cst, COALESCE(
            date(ended_at_utc_ms / 1000.0, 'unixepoch', '+8 hours'), event_date_cst
        )) AS end_date_cst
    FROM fact_session
    UNION ALL
    SELECT session_sk, date(event_date_cst, '+1 day'), end_date_cst
    FROM session_dates
    WHERE event_date_cst < end_date_cst
),
tool_agg AS (
    SELECT
        t.session_sk,
        t.event_date_cst,
        COUNT(*) AS tool_events,
        SUM(t.is_error) AS tool_error_events
    FROM fact_tool_event AS t
    GROUP BY t.session_sk, t.event_date_cst
),
exp_session_agg AS (
    SELECT
        e.session_sk,
        e.event_date_cst,
        COUNT(*) AS total_exposures,
        SUM(CASE WHEN e.version_resolution_status = 'resolved' THEN 1 ELSE 0 END) AS resolved_exposures,
        SUM(
            CASE
                WHEN e.attributable_error_count + e.unconfirmed_error_count > 0
                    THEN e.attributable_error_count + e.unconfirmed_error_count
                ELSE e.post_exposure_errors
            END
        ) AS exposure_errors,
        SUM(e.exposure_tokens) AS exposure_tokens
    FROM fact_skill_exposure AS e
    GROUP BY e.session_sk, e.event_date_cst
),
activity_dates AS (
    SELECT session_sk, event_date_cst FROM session_dates
    UNION SELECT session_sk, event_date_cst FROM tool_agg
    UNION SELECT session_sk, event_date_cst FROM exp_session_agg
),
session_span AS (
    SELECT
        s.session_sk,
        s.device_id,
        s.agent_host,
        d.event_date_cst,
        s.privacy_tier,
        s.scope_id,
        1 AS span_days,
        COALESCE(ta.tool_events, 0) AS tool_events,
        COALESCE(ta.tool_error_events, 0) AS tool_error_events,
        COALESCE(es.total_exposures, 0) AS total_exposures,
        COALESCE(es.resolved_exposures, 0) AS resolved_exposures,
        COALESCE(es.exposure_errors, 0) AS exposure_errors,
        COALESCE(es.exposure_tokens, 0) AS exposure_tokens
    FROM fact_session AS s
    JOIN activity_dates AS d ON d.session_sk = s.session_sk
    LEFT JOIN tool_agg AS ta ON ta.session_sk = s.session_sk AND ta.event_date_cst = d.event_date_cst
    LEFT JOIN exp_session_agg AS es ON es.session_sk = s.session_sk AND es.event_date_cst = d.event_date_cst
)
SELECT
    device_id,
    agent_host,
    event_date_cst,
    privacy_tier,
    scope_id,
    COUNT(DISTINCT session_sk) AS distinct_session_count,
    SUM(span_days) AS session_days,
    SUM(tool_events) AS tool_events,
    SUM(tool_error_events) AS tool_error_events,
    SUM(total_exposures) AS total_exposures,
    SUM(resolved_exposures) AS resolved_exposures,
    SUM(exposure_errors) AS exposure_errors,
    SUM(exposure_tokens) AS exposure_tokens
FROM session_span
GROUP BY device_id, agent_host, event_date_cst, privacy_tier, scope_id
"""


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CANONICAL_GEN_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _parse_canonical_gen_id(val: object) -> int | None:
    """Non-throwing strict ASCII positive-int generation ID parser (1..19 digits)."""
    if type(val) is int:
        return val if 0 < val <= 9_999_999_999_999_999_999 else None
    if isinstance(val, str) and _CANONICAL_GEN_ID_RE.fullmatch(val):
        return int(val)
    return None
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CANONICAL_URI_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_FORBIDDEN_HOST_HOME_RE = re.compile(
    r"(?:^|/)(?:users|home|volumes|private/var)/|(?:^|/)[a-z]:/users/",
    re.IGNORECASE,
)

_HOST_TO_SOURCE_KIND: dict[str, str] = {
    "pi": "pi_session",
    "cindy": "cindy_session",
    "copilot_cli": "copilot_cli_session",
    "claude_code": "claude_code_session",
    "codex": "codex_session",
}

_SESSION_COLLECTOR_SOURCE_KINDS: frozenset[str] = frozenset(
    {
        "pi_session",
        "cindy_session",
        "copilot_cli_session",
        "claude_code_session",
        "codex_session",
        "git_snapshot",
        "pr_event",
        "benchmark_run",
        "manual_entry",
    }
)


def _is_valid_pointer_uri(uri: Any, *, expected_device: str | None = None) -> bool:
    """Validate canonical rsi-source://<device_id>/<source_kind>/<logical_id> URI or safe repo-relative path.

    Aligned with PrivacyGuard / evidence_models.validate_logical_pointer_uri: rejects host-home
    segments, file://, percent-encoding, backslashes, NUL, '..' traversal, and non-canonical chars.
    When expected_device is provided and uri starts with 'rsi-source://', requires the URI's
    device segment to match expected_device exactly.
    """
    if not isinstance(uri, str) or not uri or uri != uri.strip():
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in uri):
        return False
    if "\x00" in uri or "\\" in uri or "%" in uri or ".." in uri:
        return False
    normalized = re.sub(r"/+", "/", uri.replace("\\", "/"))
    if _FORBIDDEN_HOST_HOME_RE.search(normalized):
        return False

    if uri.startswith("rsi-source://"):
        body = uri[len("rsi-source://") :]
        if not body or body.startswith("/") or body.endswith("/"):
            return False
        segments = body.split("/")
        if len(segments) < 3:
            return False
        if _FORBIDDEN_HOST_HOME_RE.search(re.sub(r"/+", "/", body)):
            return False
        if not all(
            seg
            and seg not in (".", "..")
            and ".." not in seg
            and bool(_CANONICAL_URI_SEGMENT_RE.fullmatch(seg))
            for seg in segments
        ):
            return False
        if expected_device is not None and segments[0] != expected_device:
            return False
        return True

    if "://" in uri or ":" in uri or uri.startswith(("/", "~")) or uri.endswith("/"):
        return False
    if _WIN_DRIVE_RE.match(uri):
        return False
    segments = uri.split("/")
    return all(
        seg
        and seg not in (".", "..")
        and ".." not in seg
        and bool(_CANONICAL_URI_SEGMENT_RE.fullmatch(seg))
        for seg in segments
    )


def _require_sha256(value: Any, *, context: str) -> str:
    """Validate that a real 64-char lowercase hex SHA-256 was provided; never fabricate hashes."""
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(
            f"{context} requires a real 64-char lowercase hex SHA-256, got {value!r}"
        )
    return value


_HEALTHY_COVERAGE_STATUSES = frozenset({"complete", "complete_30d", "covered", "fresh", "ok"})


def _aggregate_coverage_freshness(statuses: set[str], *, healthy_status: str = "ok") -> str:
    """Reduce observed coverage signals without letting healthy rows mask gaps."""
    degraded = statuses - _HEALTHY_COVERAGE_STATUSES
    if not degraded:
        return healthy_status
    if statuses & _HEALTHY_COVERAGE_STATUSES or degraded & {"partial", "degraded"}:
        return "partial"
    if "stale" in degraded:
        return "stale"
    return "missing_coverage"


class RSIWarehouse:
    """High-level facade over WarehouseStore for ingestion, draft export, and L0/L1/L2 queries."""

    def __init__(
        self,
        db_path_or_store: str | Path | WarehouseStore = ":memory:",
        *,
        schema_path: str | Path | None = None,
        promotion_verifier: Callable[[str, object], bool] | None = None,
    ) -> None:
        if isinstance(db_path_or_store, WarehouseStore):
            self.store = db_path_or_store
            self._owns_store = False
            if promotion_verifier is not None:
                self.store.set_promotion_verifier(promotion_verifier)
        else:
            self.store = WarehouseStore(
                db_path_or_store,
                schema_path=schema_path,
                promotion_verifier=promotion_verifier,
            )
            self._owns_store = True

    def set_promotion_verifier(
        self, verifier: Callable[[str, object], bool] | None
    ) -> None:
        """Install or clear the RG-01 promotion-proof verifier callback on the underlying store."""
        self.store.set_promotion_verifier(verifier)

    @classmethod
    def open_readonly(cls, db_path: str | Path) -> RSIWarehouse:
        """Open an existing file-backed warehouse in strict read-only mode with ZERO DDL."""
        store = WarehouseStore.open_readonly(db_path)
        wh = cls(store)
        wh._owns_store = True
        return wh

    def close(self) -> None:
        if self._owns_store:
            self.store.close()

    def __enter__(self) -> RSIWarehouse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _snapshot_table_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in _TRACKED_COUNT_TABLES:
            row = self.store._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
            counts[table] = int(row["cnt"])
        return counts

    def _snapshot_table_rows(self) -> dict[str, dict[tuple[Any, ...], tuple[Any, ...]]]:
        snapshot: dict[str, dict[tuple[Any, ...], tuple[Any, ...]]] = {}
        for table in _TRACKED_COUNT_TABLES:
            info = self.store._conn.execute(f"PRAGMA table_info({table})").fetchall()
            pk_cols = [
                str(r["name"])
                for r in sorted((r for r in info if int(r["pk"]) > 0), key=lambda r: int(r["pk"]))
            ]
            rows = self.store._conn.execute(f"SELECT * FROM {table}").fetchall()
            table_map: dict[tuple[Any, ...], tuple[Any, ...]] = {}
            for r in rows:
                pk_key = tuple(r[c] for c in pk_cols)
                table_map[pk_key] = tuple(r)
            snapshot[table] = table_map
        return snapshot

    @staticmethod
    def _is_collector_output(obj: Any) -> bool:
        return (
            is_dataclass(obj)
            and hasattr(obj, "source_kind")
            and hasattr(obj, "generation")
            and hasattr(obj, "watermark")
            and hasattr(obj, "sessions")
            and hasattr(obj, "jev_observations")
        )

    @classmethod
    def _collector_outputs_to_batch(cls, outputs: Sequence[Any]) -> dict[str, Any]:
        batch: dict[str, Any] = {
            "devices": [],
            "agent_hosts": [],
            "repos": [],
            "model_harnesses": [],
            "skill_versions": [],
            "rules": [],
            "coverage_expectations": [],
            "source_generations": [],
            "watermarks": [],
            "sessions": [],
            "tool_events": [],
            "skill_exposures": [],
            "info_flow_events": [],
            "jev_observations": [],
            "candidates": [],
            "shadow_trials": [],
            "shadow_evaluations": [],
            "shadow_label_events": [],
            "coverage_daily": [],
        }
        seen_devices: set[str] = set()
        seen_hosts: set[str] = set()
        seen_repos: set[str] = set()
        seen_rules: set[str] = set()
        seen_harnesses: set[tuple[str, str, str, str]] = set()
        timestamps: list[int] = []

        for out in outputs:
            gen = asdict(out.generation)
            wm = asdict(out.watermark)
            dev_id = str(gen["device_id"])
            if dev_id not in seen_devices:
                seen_devices.add(dev_id)
                batch["devices"].append(
                    {"device_id": dev_id, "host_role": "primary", "_auto_registered": True}
                )
            if out.agent_host and out.agent_host not in seen_hosts:
                seen_hosts.add(out.agent_host)
                batch["agent_hosts"].append({"agent_host": out.agent_host, "display_name": out.agent_host})
            if gen.get("first_seen_utc_ms") is not None:
                fs_ts = _require_exact_int(
                    gen["first_seen_utc_ms"], "generation.first_seen_utc_ms", min_value=0
                )
                assert fs_ts is not None
                timestamps.append(fs_ts)
            if wm.get("updated_at_utc_ms") is not None:
                wm_ts = _require_exact_int(
                    wm["updated_at_utc_ms"], "watermark.updated_at_utc_ms", min_value=0
                )
                assert wm_ts is not None
                timestamps.append(wm_ts)

            nat_key = gen["source_natural_key"]
            gen_token = gen.get("generation_token", "gen-1")
            src_kind = gen["source_kind"]
            wm_status = str(wm.get("collection_status", "ok"))
            gen_retention = str(gen.get("retention_status", "available"))
            if wm_status in ("missing", "permission_denied") or gen_retention != "available":
                # Never register or revive a generation for a missing/denied/retired source;
                # only emit the watermark status update for any existing watermark row.
                wm_clean = {
                    k: v for k, v in wm.items() if k != "current_generation_id" or v is not None
                }
                wm_clean["generation_token"] = gen_token
                batch["watermarks"].append(wm_clean)
                continue
            has_records = bool(
                out.sessions
                or out.tool_events
                or out.skill_exposures
                or out.info_flow_events
                or out.jev_observations
            )
            is_provisional_empty = (
                gen.get("first_line_sha256") == _EMPTY_SHA256
                and _require_exact_int(
                    wm.get("watermark_byte_offset", 0), "watermark.watermark_byte_offset", min_value=0
                ) == 0
                and not has_records
            )
            if is_provisional_empty:
                is_rotated_empty = bool(getattr(out, "rotated", False)) or str(
                    wm.get("collection_status", "")
                ) in ("rotated", "partial")
                if not is_rotated_empty:
                    continue
                gen_rot = dict(gen)
                gen_rot["rotated"] = True
                batch["source_generations"].append(gen_rot)
                wm_clean = {
                    k: v for k, v in wm.items() if k != "current_generation_id" or v is not None
                }
                wm_clean["generation_token"] = gen_token
                batch["watermarks"].append(wm_clean)
                continue
            batch["source_generations"].append(gen)
            wm_clean = {k: v for k, v in wm.items() if k != "current_generation_id" or v is not None}
            wm_clean["generation_token"] = gen_token
            batch["watermarks"].append(wm_clean)

            for s in out.sessions:
                sd = asdict(s)
                repo_id = sd.get("repo_id")
                if repo_id and repo_id not in seen_repos:
                    seen_repos.add(str(repo_id))
                    batch["repos"].append(
                        {
                            "repo_id": str(repo_id),
                            "repo_name": str(repo_id),
                            "privacy_tier": sd["privacy_tier"],
                        }
                    )
                mh_key = (
                    sd.pop("harness_type"),
                    sd.pop("model_id"),
                    sd.pop("provider_family"),
                    sd.pop("reasoning_level", "default"),
                )
                if mh_key not in seen_harnesses:
                    seen_harnesses.add(mh_key)
                    batch["model_harnesses"].append(
                        {
                            "harness_type": mh_key[0],
                            "model_id": mh_key[1],
                            "provider_family": mh_key[2],
                            "reasoning_level": mh_key[3],
                        }
                    )
                sd["model_harness"] = {
                    "harness_type": mh_key[0],
                    "model_id": mh_key[1],
                    "provider_family": mh_key[2],
                    "reasoning_level": mh_key[3],
                }
                sd["source_natural_key"] = nat_key
                sd["source_kind"] = src_kind
                sd["generation_token"] = gen_token
                batch["sessions"].append(sd)

            for t in out.tool_events:
                td = asdict(t)
                td["source_natural_key"] = nat_key
                td["source_kind"] = src_kind
                td["generation_token"] = gen_token
                batch["tool_events"].append(td)

            for e in out.skill_exposures:
                ed = asdict(e)
                if ed.get("privacy_tier") == "work" and ed.get("scope_id") == "work_quarantine":
                    ed["rule_id"] = None
                rule_id = ed.get("rule_id")
                if rule_id and rule_id not in seen_rules:
                    seen_rules.add(str(rule_id))
                    batch["rules"].append(
                        {
                            "rule_id": str(rule_id),
                            "skill_slug": ed["skill_slug"],
                            "rule_kind": "soft_guideline",
                            "privacy_tier": ed["privacy_tier"],
                            "scope_id": ed["scope_id"],
                        }
                    )
                ed["source_natural_key"] = nat_key
                ed["source_kind"] = src_kind
                ed["generation_token"] = gen_token
                batch["skill_exposures"].append(ed)

            for inf in out.info_flow_events:
                infd = asdict(inf)
                infd.pop("source_alias", None)
                if infd.get("privacy_tier") == "work" and infd.get("scope_id") == "work_quarantine":
                    infd["rule_id"] = None
                rule_id = infd.get("rule_id")
                if rule_id and rule_id not in seen_rules:
                    seen_rules.add(str(rule_id))
                    batch["rules"].append(
                        {
                            "rule_id": str(rule_id),
                            "skill_slug": f"channel-{infd['channel_name']}",
                            "rule_kind": "soft_guideline",
                            "privacy_tier": infd["privacy_tier"],
                            "scope_id": infd["scope_id"],
                        }
                    )
                infd["source_natural_key"] = nat_key
                infd["source_kind"] = src_kind
                infd["generation_token"] = gen_token
                batch["info_flow_events"].append(infd)

            for jo in out.jev_observations:
                jod = asdict(jo)
                jod["source_natural_key"] = nat_key
                jod["source_kind"] = src_kind
                jod["generation_token"] = gen_token
                batch["jev_observations"].append(jod)

        if outputs:
            first = outputs[0]
            batch["device_id"] = first.generation.device_id
            batch["collector_name"] = f"collector_{first.source_kind}"
            batch["source_id"] = first.generation.source_natural_key
            base_ts = min(timestamps) if timestamps else 1700000000000
            end_ts = max(timestamps) if timestamps else base_ts
            batch["started_at_utc_ms"] = base_ts
            batch["finished_at_utc_ms"] = end_ts
            digest = hashlib.sha256(
                "|".join(
                    f"{o.generation.device_id}:{o.source_kind}:{o.generation.source_natural_key}:{o.generation.generation_token}:{o.watermark.watermark_byte_offset}"
                    for o in outputs
                ).encode("utf-8")
            ).hexdigest()[:16]
            batch["batch_id"] = f"batch-{digest}"
        batch["_collector_replay"] = True
        return batch

    def _normalize_batch(
        self, records: Any
    ) -> dict[str, Any]:
        if self._is_collector_output(records):
            return self._collector_outputs_to_batch([records])
        if isinstance(records, Mapping):
            normalized = dict(records)
            normalized.pop("_collector_replay", None)
            return normalized
        if isinstance(records, Sequence) and records and all(self._is_collector_output(x) for x in records):
            return self._collector_outputs_to_batch(records)
        batch: dict[str, Any] = {
            "devices": [],
            "agent_hosts": [],
            "repos": [],
            "model_harnesses": [],
            "skill_versions": [],
            "rules": [],
            "coverage_expectations": [],
            "source_generations": [],
            "watermarks": [],
            "sessions": [],
            "tool_events": [],
            "skill_exposures": [],
            "info_flow_events": [],
            "jev_observations": [],
            "candidates": [],
            "shadow_trials": [],
            "shadow_evaluations": [],
            "shadow_label_events": [],
            "coverage_daily": [],
        }
        kind_map = {
            "device": "devices",
            "agent_host": "agent_hosts",
            "repo": "repos",
            "model_harness": "model_harnesses",
            "skill_version": "skill_versions",
            "rule": "rules",
            "coverage_expectation": "coverage_expectations",
            "source_generation": "source_generations",
            "watermark": "watermarks",
            "session": "sessions",
            "tool_event": "tool_events",
            "skill_exposure": "skill_exposures",
            "info_flow_event": "info_flow_events",
            "jev_observation": "jev_observations",
            "candidate": "candidates",
            "shadow_trial": "shadow_trials",
            "shadow_evaluation": "shadow_evaluations",
            "shadow_label_event": "shadow_label_events",
            "coverage_daily": "coverage_daily",
        }
        for item in records:
            kind = str(item.get("kind", "")).strip()
            if kind == "tuning_config":
                batch["tuning_config"] = {k: v for k, v in item.items() if k != "kind"}
            elif kind == "warehouse_clock":
                batch["warehouse_clock"] = {k: v for k, v in item.items() if k != "kind"}
            elif kind == "sealed_watermark":
                batch["sealed_watermark"] = {k: v for k, v in item.items() if k != "kind"}
            elif kind in kind_map:
                batch[kind_map[kind]].append({k: v for k, v in item.items() if k != "kind"})
            else:
                raise ValueError(f"Unsupported record kind: {kind!r}")
        return batch

    def ingest(
        self, records: Mapping[str, Any] | Sequence[Mapping[str, Any]]
    ) -> IngestReceipt:
        """Incrementally and idempotently ingest a structured batch or sequence of records."""
        if (
            isinstance(records, Sequence)
            and not isinstance(records, (str, bytes))
            and records
            and all(self._is_collector_output(x) for x in records)
        ):
            grouped_by_device: dict[str, list[Any]] = {}
            for out in records:
                dev_id = str(out.generation.device_id)
                grouped_by_device.setdefault(dev_id, []).append(out)
            if len(grouped_by_device) > 1:
                t0_multi = time.monotonic()
                receipts: list[IngestReceipt] = []
                with self.store.transaction():
                    for dev_outputs in grouped_by_device.values():
                        receipts.append(self.ingest(dev_outputs))
                combined_batch_id = "multi-" + hashlib.sha256(
                    "|".join(r.batch_id for r in receipts).encode("utf-8")
                ).hexdigest()[:16]
                return IngestReceipt(
                    batch_id=combined_batch_id,
                    source_id=",".join(dict.fromkeys(r.source_id for r in receipts)),
                    scanned_records=sum(r.scanned_records for r in receipts),
                    inserted_rows=sum(r.inserted_rows for r in receipts),
                    updated_rows=sum(r.updated_rows for r in receipts),
                    skipped_duplicates=sum(r.skipped_duplicates for r in receipts),
                    watermark_byte_offset=max((r.watermark_byte_offset for r in receipts), default=0),
                    elapsed_ms=max(0, int((time.monotonic() - t0_multi) * 1000)),
                )

        t0 = time.monotonic()
        batch = self._normalize_batch(records)

        started_at_utc_ms = _require_exact_int(
            batch.get("started_at_utc_ms", 1700000000000), "batch.started_at_utc_ms", min_value=0
        )
        assert started_at_utc_ms is not None
        finished_at_utc_ms = _require_exact_int(
            batch.get("finished_at_utc_ms", started_at_utc_ms), "batch.finished_at_utc_ms", min_value=0
        )
        assert finished_at_utc_ms is not None
        batch_id = str(batch.get("batch_id", "batch-default"))
        collector_name = str(batch.get("collector_name", "rsi_warehouse_ingest"))
        collector_version = str(batch.get("collector_version", "1.0.0"))
        source_id = str(batch.get("source_id", collector_name))

        devices = list(batch.get("devices", []))
        if "device" in batch and isinstance(batch["device"], Mapping):
            devices.insert(0, dict(batch["device"]))
        default_device_id = (
            str(batch["device_id"])
            if "device_id" in batch
            else (str(devices[0]["device_id"]) if devices else "dev-primary")
        )

        # Reject mixed-device structured batches BEFORE starting any writes.
        _DEVICE_OWNED_SECTIONS = (
            "source_generations",
            "watermarks",
            "sessions",
            "tool_events",
            "skill_exposures",
            "info_flow_events",
            "jev_observations",
            "coverage_expectations",
            "coverage_daily",
            "evidence_bundles",
            "candidates",
            "shadow_trials",
            "shadow_evaluations",
            "shadow_label_events",
        )
        for sec in _DEVICE_OWNED_SECTIONS:
            for rec in batch.get(sec, ()):
                if isinstance(rec, Mapping):
                    rec_dev = rec.get("device_id")
                    if rec_dev is not None and str(rec_dev) != default_device_id:
                        raise ValueError(
                            f"Mixed-device structured batch rejected: section {sec!r} specifies "
                            f"device_id={str(rec_dev)!r} != batch owner {default_device_id!r}"
                        )

        # Preflight surrogate session_sk ownership check BEFORE starting any writes.
        _SESSION_SK_SECTIONS = (
            "shadow_evaluations",
            "tool_events",
            "skill_exposures",
            "scorer_judgements",
        )
        for sec in _SESSION_SK_SECTIONS:
            for rec in batch.get(sec, ()):
                if isinstance(rec, Mapping) and "session_sk" in rec and rec["session_sk"] is not None:
                    raw_sk = rec["session_sk"]
                    if type(raw_sk) is not int or raw_sk <= 0:
                        raise ValueError(
                            f"session_sk must be a positive exact int, got {raw_sk!r}"
                        )
                    sess_row = self.store._conn.execute(
                        "SELECT device_id FROM fact_session WHERE session_sk = ?",
                        (raw_sk,),
                    ).fetchone()
                    if sess_row is not None and str(sess_row["device_id"]) != default_device_id:
                        raise ValueError(
                            f"Mixed-device structured batch rejected: section {sec!r} "
                            f"session_sk={raw_sk} belongs to device_id={sess_row['device_id']!r} "
                            f"!= batch owner {default_device_id!r}"
                        )

        # Preflight shadow_label_events device ownership check BEFORE starting any writes.
        _preflight_shadow_keys = (
            "rule_id",
            "rule_version_sha256",
            "trial_id",
            "shadow_eval_natural_id",
        )
        same_batch_shadow_nat_ids = {
            str(sev["shadow_eval_natural_id"])
            for sev in batch.get("shadow_evaluations", ())
            if isinstance(sev, Mapping) and sev.get("shadow_eval_natural_id") is not None
        }
        for sle in batch.get("shadow_label_events", ()):
            if not isinstance(sle, Mapping):
                continue
            supplied_keys = [k for k in _preflight_shadow_keys if sle.get(k) is not None]
            if "shadow_eval_sk" in sle and sle["shadow_eval_sk"] is not None:
                raw_sk = sle["shadow_eval_sk"]
                if type(raw_sk) is not int or raw_sk <= 0:
                    raise ValueError(
                        f"shadow_label_event shadow_eval_sk must be a positive exact int, got {raw_sk!r}"
                    )
                se_row = self.store._conn.execute(
                    """
                    SELECT b.device_id
                    FROM fact_shadow_evaluation AS se
                    JOIN ods_ingest_batch AS b ON b.batch_id = se.ingest_batch_id
                    WHERE se.shadow_eval_sk = ?
                    """,
                    (raw_sk,),
                ).fetchone()
                if se_row is not None and str(se_row["device_id"]) != default_device_id:
                    raise ValueError(
                        f"Mixed-device structured batch rejected: shadow_label_event "
                        f"shadow_eval_sk={raw_sk} belongs to device_id={se_row['device_id']!r} "
                        f"!= batch owner {default_device_id!r}"
                    )
            elif len(supplied_keys) == 4:
                se_row = self.store._conn.execute(
                    """
                    SELECT b.device_id
                    FROM fact_shadow_evaluation AS se
                    JOIN ods_ingest_batch AS b ON b.batch_id = se.ingest_batch_id
                    WHERE se.rule_id = ?
                      AND se.rule_version_sha256 = ?
                      AND se.trial_id = ?
                      AND se.shadow_eval_natural_id = ?
                    """,
                    (
                        str(sle["rule_id"]),
                        str(sle["rule_version_sha256"]),
                        str(sle["trial_id"]),
                        str(sle["shadow_eval_natural_id"]),
                    ),
                ).fetchone()
                if se_row is not None and str(se_row["device_id"]) != default_device_id:
                    raise ValueError(
                        f"Mixed-device structured batch rejected: shadow_label_event "
                        f"for ({sle['rule_id']!r}, {sle['shadow_eval_natural_id']!r}) belongs to "
                        f"device_id={se_row['device_id']!r} != batch owner {default_device_id!r}"
                    )
            elif supplied_keys == ["shadow_eval_natural_id"]:
                nat_id = str(sle["shadow_eval_natural_id"])
                se_rows = self.store._conn.execute(
                    """
                    SELECT se.shadow_eval_sk, b.device_id
                    FROM fact_shadow_evaluation AS se
                    JOIN ods_ingest_batch AS b ON b.batch_id = se.ingest_batch_id
                    WHERE se.shadow_eval_natural_id = ?
                    """,
                    (nat_id,),
                ).fetchall()
                if len(se_rows) == 1 and str(se_rows[0]["device_id"]) != default_device_id:
                    raise ValueError(
                        f"Mixed-device structured batch rejected: shadow_label_event "
                        f"shadow_eval_natural_id={nat_id!r} belongs to "
                        f"device_id={se_rows[0]['device_id']!r} != batch owner {default_device_id!r}"
                    )
                if (
                    len(se_rows) > 1
                    and nat_id not in same_batch_shadow_nat_ids
                    and all(str(r["device_id"]) != default_device_id for r in se_rows)
                ):
                    raise ValueError(
                        f"Mixed-device structured batch rejected: shadow_label_event "
                        f"shadow_eval_natural_id={nat_id!r} belongs only to non-owner devices "
                        f"!= batch owner {default_device_id!r}"
                    )

        scanned = 0
        max_watermark_offset = 0
        harness_map: dict[tuple[str, str, str, str], int] = {}
        gen_map: dict[tuple[str, str, str, str], int] = {}
        gen_by_source: dict[tuple[str, str, str], list[int]] = {}
        gen_explicit_tokens: dict[tuple[str, str, str], set[int]] = {}
        gen_by_nat_key: dict[str, list[int]] = {}
        provisional_empty_sources: set[tuple[str, str, str]] = set()
        unavailable_sources: set[tuple[str, str, str]] = set()
        session_map: dict[tuple[str, str, str], int] = {}
        session_harness_map: dict[int, int] = {}
        shadow_eval_full_map: dict[tuple[str, str, str, str], int] = {}
        shadow_eval_by_nat_id: dict[str, list[int]] = {}
        touched_dates: set[str] = set()

        with self.store.transaction():
            before_rows = self._snapshot_table_rows()

            # 1. Devices & Agent Hosts & Repos & Harnesses
            if not devices:
                self.store.ensure_device_if_absent(
                    default_device_id, "primary", now_utc_ms=started_at_utc_ms
                )
            for dev in devices:
                scanned += 1
                if dev.get("_auto_registered"):
                    self.store.ensure_device_if_absent(
                        dev["device_id"],
                        dev.get("host_role", "primary"),
                        os_family=dev.get("os_family", "unknown"),
                        timezone_name=dev.get("timezone_name", "Asia/Shanghai"),
                        collection_status=dev.get("collection_status", "active"),
                        last_heartbeat_utc_ms=dev.get("last_heartbeat_utc_ms"),
                        now_utc_ms=_require_exact_int(
                            dev.get("now_utc_ms", started_at_utc_ms), "device.now_utc_ms", min_value=0
                        ),
                    )
                else:
                    self.store.upsert_device(
                        dev["device_id"],
                        dev["host_role"] if "host_role" in dev else None,
                        os_family=dev["os_family"] if "os_family" in dev else None,
                        timezone_name=dev["timezone_name"] if "timezone_name" in dev else None,
                        collection_status=dev["collection_status"] if "collection_status" in dev else None,
                        last_heartbeat_utc_ms=dev.get("last_heartbeat_utc_ms"),
                        now_utc_ms=_require_exact_int(
                            dev.get("now_utc_ms", started_at_utc_ms), "device.now_utc_ms", min_value=0
                        ),
                    )

            for host in batch.get("agent_hosts", []):
                scanned += 1
                self.store.upsert_agent_host(
                    host["agent_host"],
                    host.get("display_name", host["agent_host"]),
                    host.get("log_format", "jsonl"),
                    supports_skill_exposure=_require_exact_int(
                        host.get("supports_skill_exposure", 1),
                        "agent_host.supports_skill_exposure",
                        min_value=0,
                    ),
                    supports_token_usage=_require_exact_int(
                        host.get("supports_token_usage", 1),
                        "agent_host.supports_token_usage",
                        min_value=0,
                    ),
                    now_utc_ms=_require_exact_int(
                        host.get("now_utc_ms", started_at_utc_ms), "agent_host.now_utc_ms", min_value=0
                    ),
                )

            for repo in batch.get("repos", []):
                scanned += 1
                self.store.upsert_repo(
                    repo["repo_id"],
                    repo.get("repo_name", repo["repo_id"]),
                    repo["privacy_tier"],
                    default_branch=repo.get("default_branch", "main"),
                    is_active=_require_exact_int(
                        repo.get("is_active", 1), "repo.is_active", min_value=0
                    ),
                    now_utc_ms=_require_exact_int(
                        repo.get("now_utc_ms", started_at_utc_ms), "repo.now_utc_ms", min_value=0
                    ),
                )

            for mh in batch.get("model_harnesses", []):
                scanned += 1
                key = (
                    mh["harness_type"],
                    mh["model_id"],
                    mh["provider_family"],
                    mh.get("reasoning_level", "default"),
                )
                harness_map[key] = self.store.upsert_model_harness(
                    key[0],
                    key[1],
                    key[2],
                    reasoning_level=key[3],
                    now_utc_ms=_require_exact_int(
                        mh.get("now_utc_ms", started_at_utc_ms), "model_harness.now_utc_ms", min_value=0
                    ),
                )

            # 2. ODS Batch
            self.store.ensure_ingest_batch(
                batch_id,
                default_device_id,
                collector_name,
                collector_version,
                started_at_utc_ms,
                status="running",
            )

            # 3. Tuning config / clock / sealed watermark
            if "tuning_config" in batch and batch["tuning_config"] is not None:
                scanned += 1
                self.store.sync_tuning_config(
                    batch["tuning_config"],
                    updated_at_utc_ms=_require_exact_int(
                        batch["tuning_config"].get("updated_at_utc_ms", finished_at_utc_ms),
                        "tuning_config.updated_at_utc_ms",
                        min_value=0,
                    ),
                )
            if "warehouse_clock" in batch and batch["warehouse_clock"] is not None:
                scanned += 1
                clk = batch["warehouse_clock"]
                self.store.set_warehouse_clock(
                    _require_exact_int(clk["as_of_utc_ms"], "warehouse_clock.as_of_utc_ms", min_value=0),
                    clk.get("as_of_date_cst"),
                    updated_at_utc_ms=_require_exact_int(
                        clk.get("updated_at_utc_ms", finished_at_utc_ms),
                        "warehouse_clock.updated_at_utc_ms",
                        min_value=0,
                    ),
                )
            if "sealed_watermark" in batch and batch["sealed_watermark"] is not None:
                scanned += 1
                wm = batch["sealed_watermark"]
                self.store.advance_sealed_watermark(
                    _require_exact_int(wm["sealed_utc_ms"], "sealed_watermark.sealed_utc_ms", min_value=0),
                    updated_at_utc_ms=_require_exact_int(
                        wm.get("updated_at_utc_ms", finished_at_utc_ms),
                        "sealed_watermark.updated_at_utc_ms",
                        min_value=0,
                    ),
                )

            # 4. Skill versions (SCD2), Rules, Coverage Expectations
            for sv in batch.get("skill_versions", []):
                scanned += 1
                sv_vf = _require_exact_int(
                    sv["valid_from_utc_ms"], "skill_version.valid_from_utc_ms", min_value=0
                )
                assert sv_vf is not None
                self.store.upsert_skill_version_scd2(
                    sv["skill_slug"],
                    sv["privacy_tier"],
                    sv["scope_id"],
                    sv["content_sha256"],
                    sv_vf,
                    git_commit_sha=sv.get("git_commit_sha"),
                    token_budget_est=sv.get("token_budget_est"),
                    now_utc_ms=_require_exact_int(
                        sv.get("now_utc_ms", sv_vf), "skill_version.now_utc_ms", min_value=0
                    ),
                )

            for rule in batch.get("rules", []):
                scanned += 1
                self.store.upsert_rule(
                    rule["rule_id"],
                    rule["skill_slug"],
                    rule["rule_kind"],
                    rule["privacy_tier"],
                    rule["scope_id"],
                    active_flag=_require_exact_int(
                        rule.get("active_flag", 1), "rule.active_flag", min_value=0
                    ),
                    introduced_at_utc_ms=_require_exact_int(
                        rule.get("introduced_at_utc_ms", started_at_utc_ms),
                        "rule.introduced_at_utc_ms",
                        min_value=0,
                    ),
                    updated_at_utc_ms=_require_exact_int(
                        rule.get("updated_at_utc_ms", finished_at_utc_ms),
                        "rule.updated_at_utc_ms",
                        min_value=0,
                    ),
                )

            for exp in batch.get("coverage_expectations", []):
                scanned += 1
                self.store.register_coverage_expectation(
                    exp["privacy_tier"],
                    exp["scope_id"],
                    exp.get("device_id", default_device_id),
                    exp["source_kind"],
                    exp["metric_family"],
                    is_required=_require_exact_int(
                        exp.get("is_required", 1), "coverage_expectation.is_required", min_value=0
                    ),
                    created_at_utc_ms=_require_exact_int(
                        exp.get("created_at_utc_ms", started_at_utc_ms),
                        "coverage_expectation.created_at_utc_ms",
                        min_value=0,
                    ),
                )

            # 5. Source Generations & Watermarks
            wm_offsets: dict[tuple[str, str, str], int] = {}
            wm_statuses: dict[tuple[str, str, str], set[str]] = {}
            wm_updated_ts: dict[tuple[str, str, str], int] = {}
            for wm in batch.get("watermarks", []):
                w_key = (
                    str(wm.get("device_id", default_device_id)),
                    str(wm["source_kind"]),
                    str(wm["source_natural_key"]),
                )
                w_off = _require_exact_int(
                    wm.get("watermark_byte_offset", 0), "watermark.watermark_byte_offset", min_value=0
                )
                assert w_off is not None
                wm_offsets[w_key] = max(wm_offsets.get(w_key, 0), w_off)
                wm_statuses.setdefault(w_key, set()).add(str(wm.get("collection_status", "ok")))
                w_upd = _require_exact_int(
                    wm.get("updated_at_utc_ms", finished_at_utc_ms),
                    "watermark.updated_at_utc_ms",
                    min_value=0,
                )
                assert w_upd is not None
                wm_updated_ts[w_key] = max(
                    wm_updated_ts.get(w_key, finished_at_utc_ms),
                    w_upd,
                )

            for gen in batch.get("source_generations", []):
                scanned += 1
                g_dev = str(gen.get("device_id", default_device_id))
                g_kind = str(gen["source_kind"])
                g_nat = str(gen["source_natural_key"])
                g_key = (g_dev, g_kind, g_nat)
                g_wm_off = wm_offsets.get(
                    g_key,
                    _require_exact_int(
                        gen.get("watermark_byte_offset", 0),
                        "source_generation.watermark_byte_offset",
                        min_value=0,
                    ),
                )
                g_statuses = wm_statuses.get(g_key, set())
                g_retention = str(gen.get("retention_status", "available"))
                if (g_statuses & {"missing", "permission_denied"}) or g_retention != "available":
                    unavailable_sources.add(g_key)
                    continue
                if gen.get("first_line_sha256") == _EMPTY_SHA256 and g_wm_off == 0:
                    provisional_empty_sources.add(g_key)
                    is_rotated_empty = bool(gen.get("rotated")) or bool(
                        wm_statuses.get(g_key, set()) & {"rotated", "partial"}
                    )
                    if is_rotated_empty:
                        self.store.retire_source_generation_on_rotation(
                            g_dev,
                            g_kind,
                            g_nat,
                            batch_id,
                            updated_at_utc_ms=wm_updated_ts.get(g_key, finished_at_utc_ms),
                        )
                    continue
                has_explicit_token = "generation_token" in gen and gen["generation_token"] is not None
                g_tok = str(gen["generation_token"]) if has_explicit_token else "gen-1"
                gid = self.store.register_source_generation(
                    g_dev,
                    g_kind,
                    g_nat,
                    gen["first_line_sha256"],
                    gen["pointer_uri"],
                    batch_id,
                    agent_host=gen.get("agent_host"),
                    file_inode_token=gen.get("file_inode_token", "inode-1"),
                    generation_token=g_tok,
                    last_known_size_bytes=_require_exact_int(
                        gen.get("last_known_size_bytes", 0),
                        "source_generation.last_known_size_bytes",
                        min_value=0,
                    ),
                    first_seen_utc_ms=_require_exact_int(
                        gen.get("first_seen_utc_ms", started_at_utc_ms),
                        "source_generation.first_seen_utc_ms",
                        min_value=0,
                    ),
                    retention_status=gen.get("retention_status", "available"),
                )
                key4 = (g_dev, g_kind, g_nat, g_tok)
                if key4 in gen_map and gen_map[key4] != gid:
                    raise ValueError(
                        f"Conflicting source generations for {key4!r}: "
                        f"existing generation_id={gen_map[key4]} vs new generation_id={gid}"
                    )
                gen_map[key4] = gid
                src_key = (g_dev, g_kind, g_nat)
                gen_by_source.setdefault(src_key, [])
                gen_explicit_tokens.setdefault(src_key, set())
                if has_explicit_token:
                    gen_explicit_tokens[src_key].add(gid)
                if gid not in gen_by_source[src_key]:
                    gen_by_source[src_key].append(gid)
                if len(gen_by_source[src_key]) > 1 and len(gen_explicit_tokens[src_key]) < len(gen_by_source[src_key]):
                    raise ValueError(
                        f"Conflicting source generations for {src_key!r} without explicit "
                        "generation_token disambiguation"
                    )
                gen_by_nat_key.setdefault(g_nat, [])
                if gid not in gen_by_nat_key[g_nat]:
                    gen_by_nat_key[g_nat].append(gid)

            def _validate_generation_row(
                gid: int,
                expected_device_id: str,
                allowed_source_kinds: frozenset[str] | None,
                *,
                expected_agent_host: str | None = None,
                expected_source_kind: str | None = None,
                expected_source_natural_key: str | None = None,
                expected_generation_token: str | None = None,
            ) -> int:
                row = self.store._conn.execute(
                    """
                    SELECT device_id, source_kind, agent_host, source_natural_key, generation_token
                    FROM ods_source_generation
                    WHERE generation_id = ?
                    """,
                    (gid,),
                ).fetchone()
                if row is None:
                    raise ValueError(f"Unknown source_generation_id={gid}")
                actual_dev = str(row["device_id"])
                actual_kind = str(row["source_kind"])
                actual_host = row["agent_host"]
                actual_nat = str(row["source_natural_key"])
                actual_tok = str(row["generation_token"])
                if actual_dev != expected_device_id:
                    raise ValueError(
                        f"source_generation_id={gid} belongs to device_id={actual_dev!r}, "
                        f"not {expected_device_id!r}"
                    )
                if allowed_source_kinds is not None and actual_kind not in allowed_source_kinds:
                    raise ValueError(
                        f"source_generation_id={gid} has incompatible source_kind={actual_kind!r}; "
                        f"allowed={sorted(allowed_source_kinds)!r}"
                    )
                if expected_source_kind is not None and actual_kind != expected_source_kind:
                    raise ValueError(
                        f"source_generation_id={gid} has source_kind={actual_kind!r}, "
                        f"not {expected_source_kind!r}"
                    )
                if expected_source_natural_key is not None and actual_nat != expected_source_natural_key:
                    raise ValueError(
                        f"source_generation_id={gid} has source_natural_key={actual_nat!r}, "
                        f"not {expected_source_natural_key!r}"
                    )
                if expected_generation_token is not None and actual_tok != expected_generation_token:
                    raise ValueError(
                        f"source_generation_id={gid} has generation_token={actual_tok!r}, "
                        f"not {expected_generation_token!r}"
                    )
                if expected_agent_host is not None:
                    if actual_host is not None and str(actual_host) != expected_agent_host:
                        raise ValueError(
                            f"source_generation_id={gid} has agent_host={actual_host!r}, "
                            f"not {expected_agent_host!r}"
                        )
                    mapped_kind = _HOST_TO_SOURCE_KIND.get(expected_agent_host)
                    if mapped_kind is not None and actual_kind != mapped_kind:
                        raise ValueError(
                            f"source_generation_id={gid} has source_kind={actual_kind!r}, "
                            f"which does not match agent_host={expected_agent_host!r} "
                            f"(expected {mapped_kind!r})"
                        )
                return gid

            def _resolve_generation(
                rec: Mapping[str, Any],
                *,
                default_source_kind: str | None = None,
                allowed_source_kinds: frozenset[str] | None = None,
                expected_agent_host: str | None = None,
                required: bool = True,
            ) -> int | None:
                dev_id = str(rec.get("device_id", default_device_id))
                eff_agent_host = (
                    str(rec["agent_host"])
                    if rec.get("agent_host") is not None
                    else expected_agent_host
                )
                if "source_generation_id" in rec and rec["source_generation_id"] is not None:
                    raw_gid = rec["source_generation_id"]
                    if type(raw_gid) is not int or raw_gid <= 0:
                        raise ValueError(
                            f"source_generation_id must be a positive exact int, got {raw_gid!r}"
                        )
                    return _validate_generation_row(
                        raw_gid,
                        dev_id,
                        allowed_source_kinds,
                        expected_agent_host=eff_agent_host,
                        expected_source_kind=(
                            str(rec["source_kind"]) if rec.get("source_kind") is not None else None
                        ),
                        expected_source_natural_key=(
                            str(rec["source_natural_key"])
                            if rec.get("source_natural_key") is not None
                            else None
                        ),
                        expected_generation_token=(
                            str(rec["generation_token"])
                            if rec.get("generation_token") is not None
                            else None
                        ),
                    )
                nat_key = rec.get("source_natural_key")
                if nat_key is not None:
                    src_kind = rec.get("source_kind") or default_source_kind
                    if src_kind is None and eff_agent_host is not None:
                        src_kind = _HOST_TO_SOURCE_KIND.get(eff_agent_host)
                    gen_tok = rec.get("generation_token")

                    if src_kind is not None and gen_tok is not None:
                        exact_key = (dev_id, str(src_kind), str(nat_key), str(gen_tok))
                        if exact_key in gen_map:
                            return _validate_generation_row(
                                gen_map[exact_key],
                                dev_id,
                                allowed_source_kinds,
                                expected_agent_host=eff_agent_host,
                            )
                        raise ValueError(
                            f"Unknown source generation for key {exact_key!r}"
                        )
                    if src_kind is not None:
                        matches = gen_by_source.get((dev_id, str(src_kind), str(nat_key)), [])
                        if len(matches) == 1:
                            return _validate_generation_row(
                                matches[0],
                                dev_id,
                                allowed_source_kinds,
                                expected_agent_host=eff_agent_host,
                            )
                        if len(matches) > 1:
                            raise ValueError(
                                f"Ambiguous source generation for {(dev_id, str(src_kind), str(nat_key))!r}; "
                                "specify generation_token"
                            )
                        raise ValueError(
                            f"Unknown source generation for {(dev_id, str(src_kind), str(nat_key))!r}"
                        )
                    nat_matches = gen_by_nat_key.get(str(nat_key), [])
                    if len(nat_matches) == 1:
                        return _validate_generation_row(
                            nat_matches[0],
                            dev_id,
                            allowed_source_kinds,
                            expected_agent_host=eff_agent_host,
                        )
                    if len(nat_matches) > 1:
                        raise ValueError(
                            f"Ambiguous source generation for source_natural_key={nat_key!r}; "
                            "specify device_id, source_kind, and generation_token"
                        )
                    raise ValueError(
                        f"Unknown source generation for source_natural_key={nat_key!r}"
                    )
                if not required:
                    return None
                raise ValueError(
                    "Record requires source_generation_id or registered source_natural_key"
                )

            for wm in batch.get("watermarks", []):
                scanned += 1
                wm_dev = str(wm.get("device_id", default_device_id))
                wm_kind = str(wm["source_kind"])
                wm_nat = str(wm["source_natural_key"])
                wm_key = (wm_dev, wm_kind, wm_nat)
                wm_status = str(wm.get("collection_status", "ok"))
                offset = _require_exact_int(
                    wm.get("watermark_byte_offset", 0), "watermark.watermark_byte_offset", min_value=0
                )
                assert offset is not None
                wm_upd_ts = _require_exact_int(
                    wm.get("updated_at_utc_ms", finished_at_utc_ms),
                    "watermark.updated_at_utc_ms",
                    min_value=0,
                )
                if wm_status in ("missing", "permission_denied") or wm_key in unavailable_sources:
                    self.store.update_watermark_collection_status(
                        wm_dev,
                        wm_kind,
                        wm_nat,
                        wm_status,
                        batch_id,
                        updated_at_utc_ms=wm_upd_ts,
                    )
                    continue
                if wm_key in provisional_empty_sources and offset == 0:
                    continue
                if "current_generation_id" in wm and wm["current_generation_id"] is not None:
                    gid_req = _require_exact_int(
                        wm["current_generation_id"], "watermark.current_generation_id", min_value=1
                    )
                    assert gid_req is not None
                    gid = gid_req
                else:
                    gid_resolved = _resolve_generation(
                        wm, default_source_kind=wm_kind, required=True
                    )
                    assert gid_resolved is not None
                    gid = gid_resolved
                max_watermark_offset = max(max_watermark_offset, offset)
                self.store.upsert_ingest_watermark(
                    wm_dev,
                    wm_kind,
                    wm_nat,
                    gid,
                    batch_id,
                    watermark_byte_offset=offset,
                    consumed_prefix_sha256=wm.get("consumed_prefix_sha256"),
                    file_mtime_epoch_ms=_require_exact_int(
                        wm.get("file_mtime_epoch_ms", 0), "watermark.file_mtime_epoch_ms", min_value=0
                    ),
                    collection_status=wm.get("collection_status", "ok"),
                    updated_at_utc_ms=wm_upd_ts,
                )

            # Helper to resolve harness
            def _resolve_harness(rec: Mapping[str, Any]) -> int:
                if "model_harness_sk" in rec and rec["model_harness_sk"] is not None:
                    mh_req = _require_exact_int(rec["model_harness_sk"], "model_harness_sk", min_value=1)
                    assert mh_req is not None
                    return mh_req
                mh = rec.get("model_harness")
                if isinstance(mh, Mapping):
                    key = (
                        mh["harness_type"],
                        mh["model_id"],
                        mh["provider_family"],
                        mh.get("reasoning_level", "default"),
                    )
                    if key not in harness_map:
                        harness_map[key] = self.store.upsert_model_harness(
                            key[0], key[1], key[2], reasoning_level=key[3], now_utc_ms=started_at_utc_ms
                        )
                    return harness_map[key]
                if harness_map:
                    return next(iter(harness_map.values()))
                return self.store.upsert_model_harness(
                    "default", "default-model", "default-provider", now_utc_ms=started_at_utc_ms
                )

            def _resolve_session_harness_sk(sess_sk: int) -> int:
                if sess_sk in session_harness_map:
                    return session_harness_map[sess_sk]
                row = self.store._conn.execute(
                    "SELECT model_harness_sk FROM fact_session WHERE session_sk = ?",
                    (sess_sk,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Parent session not found for session_sk={sess_sk}")
                mh_sk = int(row["model_harness_sk"])
                session_harness_map[sess_sk] = mh_sk
                return mh_sk

            # 6. DWD Sessions
            for sess in batch.get("sessions", []):
                scanned += 1
                dev_id = sess.get("device_id", default_device_id)
                host = sess["agent_host"]
                ext_id = sess["external_session_id"]
                mh_sk = _resolve_harness(sess)
                gen_id = _resolve_generation(
                    sess,
                    default_source_kind=_HOST_TO_SOURCE_KIND.get(host),
                    allowed_source_kinds=_SESSION_COLLECTOR_SOURCE_KINDS,
                    expected_agent_host=host,
                    required=True,
                )
                assert gen_id is not None
                excerpt_sha = _require_sha256(
                    sess.get("excerpt_sha256"), context="session.excerpt_sha256"
                )
                sess_started = _require_exact_int(
                    sess["started_at_utc_ms"], "session.started_at_utc_ms", min_value=0
                )
                assert sess_started is not None
                sess_ing = _require_exact_int(
                    sess.get("ingested_at_utc_ms", finished_at_utc_ms),
                    "session.ingested_at_utc_ms",
                    min_value=0,
                )
                sess_upd = _require_exact_int(
                    sess.get("updated_at_utc_ms", finished_at_utc_ms),
                    "session.updated_at_utc_ms",
                    min_value=0,
                )
                sess_sk = self.store.upsert_session(
                    dev_id,
                    host,
                    ext_id,
                    sess["privacy_tier"],
                    sess["scope_id"],
                    mh_sk,
                    sess_started,
                    gen_id,
                    excerpt_sha,
                    batch_id,
                    repo_id=sess.get("repo_id"),
                    ended_at_utc_ms=_require_exact_int(
                        sess.get("ended_at_utc_ms"),
                        "session.ended_at_utc_ms",
                        allow_none=True,
                        min_value=0,
                    ),
                    ingested_at_utc_ms=sess_ing,
                    event_date_cst=sess.get("event_date_cst"),
                    is_bare_chat=_require_exact_int(
                        sess.get("is_bare_chat", 0), "session.is_bare_chat", min_value=0
                    ),
                    topic_cluster=sess.get("topic_cluster"),
                    turn_count=_require_exact_int(
                        sess.get("turn_count", 0), "session.turn_count", min_value=0
                    ),
                    total_input_tokens=_require_exact_int(
                        sess.get("total_input_tokens", 0),
                        "session.total_input_tokens",
                        min_value=0,
                    ),
                    total_output_tokens=_require_exact_int(
                        sess.get("total_output_tokens", 0),
                        "session.total_output_tokens",
                        min_value=0,
                    ),
                    byte_offset_start=_require_exact_int(
                        sess.get("byte_offset_start", 0),
                        "session.byte_offset_start",
                        min_value=0,
                    ),
                    byte_offset_end=_require_exact_int(
                        sess.get("byte_offset_end", 0),
                        "session.byte_offset_end",
                        min_value=0,
                    ),
                    span_truncated=_require_exact_int(
                        sess.get("span_truncated", 0),
                        "session.span_truncated",
                        min_value=0,
                    ),
                    updated_at_utc_ms=sess_upd,
                )
                session_map[(dev_id, host, ext_id)] = sess_sk
                session_harness_map[sess_sk] = mh_sk

            def _resolve_session_sk(
                rec: Mapping[str, Any], *, expected_device_id: str | None = None
            ) -> int:
                if "session_sk" in rec and rec["session_sk"] is not None:
                    raw_sk = rec["session_sk"]
                    if type(raw_sk) is not int or raw_sk <= 0:
                        raise ValueError(
                            f"session_sk must be a positive exact int, got {raw_sk!r}"
                        )
                    row = self.store._conn.execute(
                        """
                        SELECT
                            session_sk, device_id, agent_host, external_session_id,
                            privacy_tier, scope_id, model_harness_sk
                        FROM fact_session
                        WHERE session_sk = ?
                        """,
                        (raw_sk,),
                    ).fetchone()
                    if row is None:
                        raise ValueError(f"Unknown session_sk={raw_sk}")
                    if expected_device_id is not None and str(row["device_id"]) != expected_device_id:
                        raise ValueError(
                            f"session_sk={raw_sk} belongs to device_id={row['device_id']!r}, "
                            f"not {expected_device_id!r}"
                        )
                    for field in (
                        "device_id",
                        "agent_host",
                        "external_session_id",
                        "privacy_tier",
                        "scope_id",
                    ):
                        if rec.get(field) is not None and str(row[field]) != str(rec[field]):
                            raise ValueError(
                                f"session_sk={raw_sk} conflicts with {field}={rec[field]!r} "
                                f"(db has {row[field]!r})"
                            )
                    session_harness_map[raw_sk] = int(row["model_harness_sk"])
                    return raw_sk
                dev_id = rec.get("device_id", default_device_id)
                host = rec["agent_host"]
                ext_id = rec["external_session_id"]
                key = (dev_id, host, ext_id)
                if key in session_map:
                    return session_map[key]
                row = self.store._conn.execute(
                    """
                    SELECT session_sk, model_harness_sk FROM fact_session
                    WHERE device_id = ? AND agent_host = ? AND external_session_id = ?
                    """,
                    key,
                ).fetchone()
                if row is None:
                    raise KeyError(f"Session not found for key {key!r}")
                sess_sk_val = int(row["session_sk"])
                session_map[key] = sess_sk_val
                session_harness_map[sess_sk_val] = int(row["model_harness_sk"])
                return sess_sk_val

            # 7. DWD Tool Events
            for te in batch.get("tool_events", []):
                scanned += 1
                dev_id = te.get("device_id", default_device_id)
                sess_sk = _resolve_session_sk(te, expected_device_id=str(dev_id))
                gen_id = _resolve_generation(
                    te,
                    default_source_kind=_HOST_TO_SOURCE_KIND.get(te["agent_host"]),
                    allowed_source_kinds=_SESSION_COLLECTOR_SOURCE_KINDS,
                    expected_agent_host=str(te["agent_host"]),
                    required=True,
                )
                assert gen_id is not None
                excerpt_sha = _require_sha256(
                    te.get("excerpt_sha256"), context="tool_event.excerpt_sha256"
                )
                te_occ = _require_exact_int(
                    te["occurred_at_utc_ms"], "tool_event.occurred_at_utc_ms", min_value=0
                )
                assert te_occ is not None
                self.store.upsert_tool_event(
                    sess_sk,
                    dev_id,
                    te["agent_host"],
                    te["tool_call_natural_id"],
                    te_occ,
                    te["tool_name"],
                    gen_id,
                    excerpt_sha,
                    batch_id,
                    ingested_at_utc_ms=_require_exact_int(
                        te.get("ingested_at_utc_ms", finished_at_utc_ms),
                        "tool_event.ingested_at_utc_ms",
                        min_value=0,
                    ),
                    event_date_cst=te.get("event_date_cst"),
                    command_category=te.get("command_category"),
                    is_error=_require_exact_int(
                        te.get("is_error", 0), "tool_event.is_error", min_value=0
                    ),
                    is_retry_loop=_require_exact_int(
                        te.get("is_retry_loop", 0), "tool_event.is_retry_loop", min_value=0
                    ),
                    exit_code=_require_exact_int(
                        te.get("exit_code"), "tool_event.exit_code", allow_none=True
                    ),
                    duration_ms=_require_exact_int(
                        te.get("duration_ms"),
                        "tool_event.duration_ms",
                        allow_none=True,
                        min_value=0,
                    ),
                    byte_offset_start=_require_exact_int(
                        te.get("byte_offset_start", 0),
                        "tool_event.byte_offset_start",
                        min_value=0,
                    ),
                    byte_offset_end=_require_exact_int(
                        te.get("byte_offset_end", 0),
                        "tool_event.byte_offset_end",
                        min_value=0,
                    ),
                    parent_call_id=te.get("parent_call_id"),
                    execution_scope=te.get("execution_scope"),
                    target_artifact=te.get("target_artifact"),
                    failure_category=te.get("failure_category"),
                    attribution_relation=te.get("attribution_relation"),
                    attributed_skill_slug=te.get("attributed_skill_slug"),
                    attribution_reason=te.get("attribution_reason"),
                    attribution_version=te.get("attribution_version", "v1"),
                )

            # 8. DWD Skill Exposures
            for se in batch.get("skill_exposures", []):
                scanned += 1
                dev_id = se.get("device_id", default_device_id)
                sess_sk = _resolve_session_sk(se, expected_device_id=str(dev_id))
                occ = _require_exact_int(
                    se["occurred_at_utc_ms"], "skill_exposure.occurred_at_utc_ms", min_value=0
                )
                assert occ is not None
                date_cst = se.get("event_date_cst") or utc_ms_to_cst_date(occ)
                metric_columns = (
                    "event_date_cst, device_id, skill_version_sk, model_harness_sk, "
                    "privacy_tier, scope_id, version_resolution_status, exposure_kind, "
                    "exposure_evidence_kind, attribution_version, attribution_status, "
                    "attributable_error_count, unconfirmed_error_count, "
                    "post_exposure_errors, edit_churn_lines, exposure_tokens"
                )
                prev_exp = self.store._conn.execute(
                    f"SELECT {metric_columns} FROM fact_skill_exposure WHERE session_sk = ? AND exposure_natural_id = ?",
                    (sess_sk, se["exposure_natural_id"]),
                ).fetchone()

                if (
                    ("model_harness_sk" in se and se["model_harness_sk"] is not None)
                    or isinstance(se.get("model_harness"), Mapping)
                ):
                    exp_harness_sk = _resolve_harness(se)
                else:
                    exp_harness_sk = _resolve_session_harness_sk(sess_sk)

                gen_id = _resolve_generation(
                    se,
                    default_source_kind=_HOST_TO_SOURCE_KIND.get(se["agent_host"]),
                    allowed_source_kinds=_SESSION_COLLECTOR_SOURCE_KINDS,
                    expected_agent_host=str(se["agent_host"]),
                    required=True,
                )
                assert gen_id is not None
                excerpt_sha = _require_sha256(
                    se.get("excerpt_sha256"), context="skill_exposure.excerpt_sha256"
                )
                se_rule_id = (
                    None
                    if (se["privacy_tier"] == "work" and se["scope_id"] == "work_quarantine")
                    else se.get("rule_id")
                )
                self.store.upsert_skill_exposure(
                    sess_sk,
                    dev_id,
                    se["agent_host"],
                    se["exposure_natural_id"],
                    se["skill_slug"],
                    se["privacy_tier"],
                    se["scope_id"],
                    exp_harness_sk,
                    se.get("exposure_kind", "skill_md"),
                    occ,
                    gen_id,
                    excerpt_sha,
                    batch_id,
                    skill_version_sk=se.get("skill_version_sk"),
                    version_resolution_status=se.get("version_resolution_status"),
                    rule_id=se_rule_id,
                    artifact_rel_path=se.get("artifact_rel_path"),
                    ingested_at_utc_ms=_require_exact_int(
                        se.get("ingested_at_utc_ms", finished_at_utc_ms),
                        "skill_exposure.ingested_at_utc_ms",
                        min_value=0,
                    ),
                    event_date_cst=date_cst,
                    post_exposure_errors=_require_exact_int(
                        se.get("post_exposure_errors", 0),
                        "skill_exposure.post_exposure_errors",
                        min_value=0,
                    ),
                    edit_churn_lines=_require_exact_int(
                        se.get("edit_churn_lines", 0),
                        "skill_exposure.edit_churn_lines",
                        min_value=0,
                    ),
                    exposure_tokens=_require_exact_int(
                        se.get("exposure_tokens", 0),
                        "skill_exposure.exposure_tokens",
                        min_value=0,
                    ),
                    byte_offset_start=_require_exact_int(
                        se.get("byte_offset_start", 0),
                        "skill_exposure.byte_offset_start",
                        min_value=0,
                    ),
                    byte_offset_end=_require_exact_int(
                        se.get("byte_offset_end", 0),
                        "skill_exposure.byte_offset_end",
                        min_value=0,
                    ),
                    exposure_evidence_kind=se.get("exposure_evidence_kind", "text_mention"),
                    attribution_version=se.get("attribution_version", "v1"),
                    attribution_status=se.get("attribution_status", "unverified"),
                    attributable_error_count=_require_exact_int(
                        se.get("attributable_error_count", 0),
                        "skill_exposure.attributable_error_count",
                        min_value=0,
                    ),
                    unconfirmed_error_count=_require_exact_int(
                        se.get("unconfirmed_error_count", 0),
                        "skill_exposure.unconfirmed_error_count",
                        min_value=0,
                    ),
                )
                current_exp = self.store._conn.execute(
                    f"SELECT {metric_columns} FROM fact_skill_exposure WHERE session_sk = ? AND exposure_natural_id = ?",
                    (sess_sk, se["exposure_natural_id"]),
                ).fetchone()
                if current_exp is None:
                    raise RuntimeError("skill exposure upsert did not persist its metric row")
                if prev_exp is None or tuple(prev_exp) != tuple(current_exp):
                    if prev_exp is not None:
                        touched_dates.add(str(prev_exp["event_date_cst"]))
                    touched_dates.add(date_cst)

            # 9. Info Flow Events, Jev Observations, Candidates, Shadow
            for ife in batch.get("info_flow_events", []):
                scanned += 1
                ife_gen_id = _resolve_generation(
                    ife,
                    default_source_kind="info_flow_event",
                    allowed_source_kinds=frozenset({"info_flow_event"}),
                    required=False,
                )
                ife_sha = ife.get("excerpt_sha256")
                if ife_gen_id is not None or ife_sha is not None:
                    ife_sha = _require_sha256(
                        ife_sha, context="info_flow_event.excerpt_sha256"
                    )
                ife_rule_id = (
                    None
                    if (ife["privacy_tier"] == "work" and ife["scope_id"] == "work_quarantine")
                    else ife.get("rule_id")
                )
                ife_occ = _require_exact_int(
                    ife["occurred_at_utc_ms"],
                    "info_flow_event.occurred_at_utc_ms",
                    min_value=0,
                )
                assert ife_occ is not None
                self.store.upsert_info_flow_event(
                    ife.get("device_id", default_device_id),
                    ife["channel_name"],
                    ife["flow_event_natural_id"],
                    ife["anomaly_kind"],
                    ife["severity"],
                    ife["privacy_tier"],
                    ife["scope_id"],
                    ife_occ,
                    batch_id,
                    skill_version_sk=ife.get("skill_version_sk"),
                    rule_id=ife_rule_id,
                    ingested_at_utc_ms=_require_exact_int(
                        ife.get("ingested_at_utc_ms", finished_at_utc_ms),
                        "info_flow_event.ingested_at_utc_ms",
                        min_value=0,
                    ),
                    event_date_cst=ife.get("event_date_cst"),
                    evidence_bundle_id=ife.get("evidence_bundle_id"),
                    source_generation_id=ife_gen_id,
                    byte_offset_start=_require_exact_int(
                        ife.get("byte_offset_start", 0),
                        "info_flow_event.byte_offset_start",
                        min_value=0,
                    ),
                    byte_offset_end=_require_exact_int(
                        ife.get("byte_offset_end", 0),
                        "info_flow_event.byte_offset_end",
                        min_value=0,
                    ),
                    excerpt_sha256=ife_sha,
                )

            sticky_quarantine_mode: Literal["reject", "keep_quarantined"] = (
                "keep_quarantined" if batch.get("_collector_replay") is True else "reject"
            )
            for jo in batch.get("jev_observations", []):
                scanned += 1
                jo_gen_id = _resolve_generation(
                    jo,
                    default_source_kind="falcon_jev",
                    allowed_source_kinds=frozenset({"falcon_jev"}),
                    required=True,
                )
                assert jo_gen_id is not None
                self.store.upsert_jev_observation(
                    jo.get("device_id", default_device_id),
                    jo["jev_request_id"],
                    jo["question_id"],
                    jo["source_name"],
                    jo["skill_slug"],
                    jo["privacy_tier"],
                    jo["scope_id"],
                    jo["jev_fingerprint_sha256"],
                    jo["question_type"],
                    jo["jev_band"],
                    _require_exact_int(
                        jo["occurred_at_utc_ms"], "jev_observation.occurred_at_utc_ms", min_value=0
                    ),
                    jo_gen_id,
                    batch_id,
                    result_label=jo.get("result_label"),
                    confidence=jo.get("confidence"),
                    margin=jo.get("margin"),
                    owner_review_status=jo.get("owner_review_status", "unreviewed"),
                    owner_override_label=jo.get("owner_override_label"),
                    owner_agreed=jo.get("owner_agreed"),
                    owner_reviewed_at_utc_ms=jo.get("owner_reviewed_at_utc_ms"),
                    latency_ms=_require_exact_int(
                        jo.get("latency_ms", 0), "jev_observation.latency_ms", min_value=0
                    ),
                    ingested_at_utc_ms=_require_exact_int(
                        jo.get("ingested_at_utc_ms", finished_at_utc_ms),
                        "jev_observation.ingested_at_utc_ms",
                        min_value=0,
                    ),
                    event_date_cst=jo.get("event_date_cst"),
                    source_question_key=jo.get("source_question_key"),
                    on_sticky_quarantine_conflict=sticky_quarantine_mode,
                )

            for cand in batch.get("candidates", []):
                scanned += 1
                self.store.upsert_candidate(
                    cand["candidate_id"],
                    cand["origin_source"],
                    cand["discovery_method"],
                    cand["skill_slug"],
                    cand["privacy_tier"],
                    cand["scope_id"],
                    cand["target_kind"],
                    cand["action_scope"],
                    _require_exact_int(
                        cand["requires_owner"], "candidate.requires_owner", min_value=0
                    ),
                    cand["status"],
                    _require_exact_int(
                        cand["discovered_at_utc_ms"], "candidate.discovered_at_utc_ms", min_value=0
                    ),
                    batch_id,
                    taste_scope=cand.get("taste_scope"),
                    constraint_tier=cand.get("constraint_tier", "soft_advisory"),
                    jev_request_id=cand.get("jev_request_id"),
                    jev_band=cand.get("jev_band"),
                    owner_decision=cand.get("owner_decision", "pending"),
                    evidence_bundle_id=cand.get("evidence_bundle_id"),
                    outcome_id=cand.get("outcome_id"),
                    duration_ms=_require_exact_int(
                        cand.get("duration_ms", 0), "candidate.duration_ms", min_value=0
                    ),
                    cost_usd=float(cand.get("cost_usd", 0.0)),
                    token_count=_require_exact_int(
                        cand.get("token_count", 0), "candidate.token_count", min_value=0
                    ),
                    owner_decided_at_utc_ms=cand.get("owner_decided_at_utc_ms"),
                    promoted_at_utc_ms=cand.get("promoted_at_utc_ms"),
                    expired_at_utc_ms=cand.get("expired_at_utc_ms"),
                    event_date_cst=cand.get("event_date_cst"),
                )

            for st in batch.get("shadow_trials", []):
                scanned += 1
                self.store.record_shadow_trial(
                    st["trial_id"],
                    st["rule_id"],
                    st["rule_version_sha256"],
                    st["privacy_tier"],
                    st["scope_id"],
                    _require_exact_int(
                        st["started_at_utc_ms"], "shadow_trial.started_at_utc_ms", min_value=0
                    ),
                    batch_id,
                )

            for sev in batch.get("shadow_evaluations", []):
                scanned += 1
                sk = self.store.record_shadow_evaluation(
                    sev["shadow_eval_natural_id"],
                    sev["rule_id"],
                    sev["rule_version_sha256"],
                    sev["trial_id"],
                    sev["privacy_tier"],
                    sev["scope_id"],
                    _resolve_session_sk(sev, expected_device_id=default_device_id),
                    _require_exact_int(
                        sev["would_block"], "shadow_evaluation.would_block", min_value=0
                    ),
                    _require_exact_int(
                        sev["occurred_at_utc_ms"], "shadow_evaluation.occurred_at_utc_ms", min_value=0
                    ),
                    batch_id,
                    event_date_cst=sev.get("event_date_cst"),
                )
                full_key = (
                    str(sev["rule_id"]),
                    str(sev["rule_version_sha256"]),
                    str(sev["trial_id"]),
                    str(sev["shadow_eval_natural_id"]),
                )
                shadow_eval_full_map[full_key] = sk
                nat_id = str(sev["shadow_eval_natural_id"])
                shadow_eval_by_nat_id.setdefault(nat_id, [])
                if sk not in shadow_eval_by_nat_id[nat_id]:
                    shadow_eval_by_nat_id[nat_id].append(sk)

            _shadow_key_fields = (
                "rule_id",
                "rule_version_sha256",
                "trial_id",
                "shadow_eval_natural_id",
            )
            for sle in batch.get("shadow_label_events", []):
                scanned += 1
                supplied_keys = [k for k in _shadow_key_fields if sle.get(k) is not None]
                if "shadow_eval_sk" in sle and sle["shadow_eval_sk"] is not None:
                    raw_sk = sle["shadow_eval_sk"]
                    if type(raw_sk) is not int or raw_sk <= 0:
                        raise ValueError(
                            f"shadow_label_event shadow_eval_sk must be a positive exact int, got {raw_sk!r}"
                        )
                    sk = raw_sk
                    db_row = self.store._conn.execute(
                        """
                        SELECT rule_id, rule_version_sha256, trial_id, shadow_eval_natural_id
                        FROM fact_shadow_evaluation
                        WHERE shadow_eval_sk = ?
                        """,
                        (sk,),
                    ).fetchone()
                    if db_row is None:
                        raise ValueError(f"Unknown shadow_eval_sk={sk}")
                    for k in supplied_keys:
                        if str(db_row[k]) != str(sle[k]):
                            raise ValueError(
                                f"shadow_label_event shadow_eval_sk={sk} conflicts with "
                                f"{k}={sle[k]!r} (db has {db_row[k]!r})"
                            )
                elif len(supplied_keys) == 4:
                    full_key = (
                        str(sle["rule_id"]),
                        str(sle["rule_version_sha256"]),
                        str(sle["trial_id"]),
                        str(sle["shadow_eval_natural_id"]),
                    )
                    if full_key in shadow_eval_full_map:
                        sk = shadow_eval_full_map[full_key]
                    else:
                        row = self.store._conn.execute(
                            """
                            SELECT shadow_eval_sk FROM fact_shadow_evaluation
                            WHERE rule_id = ?
                              AND rule_version_sha256 = ?
                              AND trial_id = ?
                              AND shadow_eval_natural_id = ?
                            """,
                            full_key,
                        ).fetchone()
                        if row is None:
                            raise KeyError(f"Unknown shadow evaluation for full key {full_key!r}")
                        sk = int(row["shadow_eval_sk"])
                elif supplied_keys == ["shadow_eval_natural_id"]:
                    nat_id = str(sle["shadow_eval_natural_id"])
                    db_rows = self.store._conn.execute(
                        "SELECT shadow_eval_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id = ?",
                        (nat_id,),
                    ).fetchall()
                    matches = sorted(
                        {int(r["shadow_eval_sk"]) for r in db_rows}
                        | set(shadow_eval_by_nat_id.get(nat_id, []))
                    )
                    if len(matches) == 1:
                        sk = matches[0]
                    elif len(matches) > 1:
                        raise ValueError(
                            f"Ambiguous shadow_eval_natural_id {nat_id!r}: matched {len(matches)} "
                            "shadow evaluations; specify (rule_id, rule_version_sha256, trial_id, "
                            "shadow_eval_natural_id) or shadow_eval_sk"
                        )
                    else:
                        raise KeyError(f"Unknown shadow_eval_natural_id {nat_id!r}")
                elif supplied_keys:
                    raise ValueError(
                        f"Partial shadow composite key {supplied_keys!r} is not allowed; "
                        f"supply all 4 of {_shadow_key_fields!r}, shadow_eval_natural_id alone, "
                        "or shadow_eval_sk"
                    )
                else:
                    raise ValueError(
                        "shadow_label_event requires shadow_eval_sk or shadow_eval_natural_id"
                    )
                self.store.append_shadow_label_event(
                    sk,
                    _require_exact_int(
                        sle["recorded_at_utc_ms"], "shadow_label_event.recorded_at_utc_ms", min_value=0
                    ),
                    batch_id,
                    confirmed_true_positive=sle.get("confirmed_true_positive"),
                    confirmed_false_positive=sle.get("confirmed_false_positive"),
                    missed_signal_flagged=_require_exact_int(
                        sle.get("missed_signal_flagged", 0),
                        "shadow_label_event.missed_signal_flagged",
                        min_value=0,
                    ),
                    label_seq=sle.get("label_seq"),
                )

            # 10. Coverage Daily & DWS Skill Daily Refresh
            for cov in batch.get("coverage_daily", []):
                scanned += 1
                self.store.upsert_coverage_daily(
                    cov["event_date_cst"],
                    cov.get("device_id", default_device_id),
                    cov["source_kind"],
                    cov["privacy_tier"],
                    cov["scope_id"],
                    cov["coverage_status"],
                    files_expected=_require_exact_int(
                        cov.get("files_expected", 1), "coverage_daily.files_expected", min_value=0
                    ),
                    files_ingested=_require_exact_int(
                        cov.get("files_ingested", 1), "coverage_daily.files_ingested", min_value=0
                    ),
                    last_ingested_at_utc_ms=cov.get("last_ingested_at_utc_ms", finished_at_utc_ms),
                    refreshed_at_utc_ms=_require_exact_int(
                        cov.get("refreshed_at_utc_ms", finished_at_utc_ms),
                        "coverage_daily.refreshed_at_utc_ms",
                        min_value=0,
                    ),
                )

            if touched_dates:
                self.store.refresh_dws_for_dates(
                    event_dates=sorted(touched_dates),
                    refreshed_at_utc_ms=finished_at_utc_ms,
                )

            # 11. Commit Batch
            self.store.ensure_ingest_batch(
                batch_id,
                default_device_id,
                collector_name,
                collector_version,
                started_at_utc_ms,
                status="committed",
                finished_at_utc_ms=finished_at_utc_ms,
                files_scanned=len(batch.get("source_generations", [])),
                records_upserted=scanned,
            )

            after_rows = self._snapshot_table_rows()
            inserted = 0
            updated = 0
            for t in _TRACKED_COUNT_TABLES:
                b_map = before_rows[t]
                a_map = after_rows[t]
                inserted += len(a_map.keys() - b_map.keys())
                for pk_key in (a_map.keys() & b_map.keys()):
                    if a_map[pk_key] != b_map[pk_key]:
                        updated += 1

        elapsed_ms = max(0, int((time.monotonic() - t0) * 1000))
        skipped = max(0, scanned - inserted - updated)
        return IngestReceipt(
            batch_id=batch_id,
            source_id=source_id,
            scanned_records=scanned,
            inserted_rows=inserted,
            updated_rows=updated,
            skipped_duplicates=skipped,
            watermark_byte_offset=max_watermark_offset,
            elapsed_ms=elapsed_ms,
        )

    # =========================================================================
    # Draft Export (Unverified Drafts Only — zeroPiiVerified=False, scorable=False)
    # =========================================================================

    def _fetch_session_row(
        self,
        session_ref: int | SessionKey,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        if conn is None:
            with self.store.readonly_connection() as ro_conn:
                return self._fetch_session_row(session_ref, conn=ro_conn)
        if isinstance(session_ref, int):
            row = conn.execute(
                """
                SELECT s.*, d.host_role, g.pointer_uri, g.generation_token
                FROM fact_session AS s
                INNER JOIN dim_device AS d ON d.device_id = s.device_id
                INNER JOIN ods_source_generation AS g ON g.generation_id = s.source_generation_id
                WHERE s.session_sk = ?
                """,
                (session_ref,),
            ).fetchone()
        elif isinstance(session_ref, SessionKey):
            row = conn.execute(
                """
                SELECT s.*, d.host_role, g.pointer_uri, g.generation_token
                FROM fact_session AS s
                INNER JOIN dim_device AS d ON d.device_id = s.device_id
                INNER JOIN ods_source_generation AS g ON g.generation_id = s.source_generation_id
                WHERE s.device_id = ?
                  AND s.agent_host = ?
                  AND s.external_session_id = ?
                """,
                (
                    session_ref.device_id,
                    session_ref.agent_host,
                    session_ref.external_session_id,
                ),
            ).fetchone()
        else:
            raise TypeError(f"session_ref must be int or SessionKey, got {type(session_ref).__name__}")
        if row is None:
            raise KeyError(f"Session not found: {session_ref!r}")
        return dict(row)

    def build_dossier_draft(
        self,
        session_ref: int | SessionKey,
        *,
        user_intent: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> SessionDossierDraft:
        """Assemble an unverified SessionDossierDraft from a single read-only WAL snapshot."""
        if conn is None:
            with self.store.readonly_connection() as ro_conn:
                return self.build_dossier_draft(session_ref, user_intent=user_intent, conn=ro_conn)

        sess = self._fetch_session_row(session_ref, conn=conn)
        session_sk = int(sess["session_sk"])
        skey = SessionKey(
            device_id=str(sess["device_id"]),
            agent_host=str(sess["agent_host"]),
            external_session_id=str(sess["external_session_id"]),
        )

        tool_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_calls,
                COALESCE(SUM(is_error), 0) AS error_calls
            FROM fact_tool_event
            WHERE session_sk = ?
            """,
            (session_sk,),
        ).fetchone()
        tool_names = [
            str(r["tool_name"])
            for r in conn.execute(
                """
                SELECT DISTINCT tool_name
                FROM fact_tool_event
                WHERE session_sk = ?
                ORDER BY tool_name ASC
                """,
                (session_sk,),
            ).fetchall()
        ]
        exp_rows = conn.execute(
            """
            SELECT
                e.skill_slug,
                e.skill_version_sk,
                COUNT(*) AS exposure_count,
                v.git_commit_sha AS commit_sha,
                v.content_sha256 AS content_sha256
            FROM fact_skill_exposure AS e
            LEFT JOIN dim_skill_version AS v ON v.skill_version_sk = e.skill_version_sk
            WHERE e.session_sk = ?
            GROUP BY e.skill_slug, e.skill_version_sk, v.git_commit_sha, v.content_sha256
            ORDER BY e.skill_slug ASC, (e.skill_version_sk IS NULL) ASC, e.skill_version_sk ASC
            """,
            (session_sk,),
        ).fetchall()

        tool_summary = ToolSummary(
            total_calls=int(tool_row["total_calls"]),
            error_calls=int(tool_row["error_calls"]),
            timeout_calls=0,
            distinct_tools=tuple(tool_names),
        )
        skill_exposures = tuple(
            SkillExposureSummary(
                skill_slug=str(r["skill_slug"]),
                exposure_count=int(r["exposure_count"]),
                commit_sha=r["commit_sha"],
                content_sha256=r["content_sha256"],
            )
            for r in exp_rows
        )
        raw_pointer = EvidenceRef(
            kind="raw_pointer",
            ref_id=f"session-{session_sk}",
            source_generation_id=str(sess["source_generation_id"]),
            content_sha256=str(sess["excerpt_sha256"]),
            pointer_uri=str(sess["pointer_uri"]),
            byte_start=int(sess["byte_offset_start"]),
            byte_end=int(sess["byte_offset_end"]),
            captured_at_utc_ms=int(sess["started_at_utc_ms"]),
        )
        # Never fabricate user_intent from topic_cluster or external_session_id
        explicit_intent = (
            user_intent if isinstance(user_intent, str) and user_intent.strip() else None
        )
        return SessionDossierDraft(
            schema_version=SCHEMA_VERSION,
            dossier_id=f"dossier-draft-{skey.device_id}-{skey.agent_host}-{skey.external_session_id}",
            session_key=skey,
            host_role=str(sess["host_role"]),
            privacy_tier=str(sess["privacy_tier"]),
            scope_id=str(sess["scope_id"]),
            user_intent=explicit_intent,
            tool_summary=tool_summary,
            skill_exposures=skill_exposures,
            raw_pointers=(raw_pointer,),
            started_at_utc_ms=int(sess["started_at_utc_ms"]),
            ended_at_utc_ms=sess["ended_at_utc_ms"],
            turn_count=int(sess["turn_count"]),
            observation_ids=(f"obs-session-{session_sk}",),
            zero_pii_verified=False,
        )

    def export_evidence_draft(
        self,
        *,
        session_ref: int | SessionKey,
        eval_kind: str = "candidate_admission",
        draft_id: str | None = None,
        user_intent: str | None = None,
        diff: str | None = None,
        verify_output: str | None = None,
        assembled_at_utc_ms: int | None = None,
    ) -> EvidenceDraft:
        """Assemble an unverified EvidenceDraft (zeroPiiVerified=False, scorable=False) from a single WAL snapshot."""
        explicit_intent = (
            user_intent if isinstance(user_intent, str) and user_intent.strip() else None
        )
        with self.store.readonly_connection() as conn:
            dossier = self.build_dossier_draft(
                session_ref, user_intent=explicit_intent, conn=conn
            )
            sess = self._fetch_session_row(session_ref, conn=conn)
            session_sk = int(sess["session_sk"])
            te_rows = conn.execute(
                """
                SELECT tool_name, is_error, occurred_at_utc_ms, duration_ms, exit_code, command_category
                FROM fact_tool_event
                WHERE session_sk = ?
                ORDER BY occurred_at_utc_ms ASC, tool_event_sk ASC
                """,
                (session_sk,),
            ).fetchall()

        tool_events = tuple(
            {
                "sequence": idx,
                "toolName": str(r["tool_name"]),
                "status": "error" if int(r["is_error"]) == 1 else "ok",
                "timestampUtcMs": int(r["occurred_at_utc_ms"]),
                **({"durationMs": int(r["duration_ms"])} if r["duration_ms"] is not None else {}),
                **({"exitCode": int(r["exit_code"])} if r["exit_code"] is not None else {}),
            }
            for idx, r in enumerate(te_rows)
        )
        skill_versions = tuple(
            {
                "skillSlug": item.skill_slug,
                **({"commitSha": item.commit_sha} if item.commit_sha else {}),
                **({"contentSha256": item.content_sha256} if item.content_sha256 else {}),
            }
            for item in dossier.skill_exposures
        )
        raw_pointers_wire = [ptr.to_wire_dict() for ptr in dossier.raw_pointers]

        missing: list[str] = []
        if explicit_intent is None:
            missing.append("userIntent")
        if not raw_pointers_wire:
            missing.append("rawPointers")
        if int(sess.get("span_truncated", 0)) == 1:
            missing.append("truncated_interleaved_session_span")
        if eval_kind in ("skill_edit_review", "pr_quality_review"):
            if not diff:
                missing.append("diff")
            if not verify_output:
                missing.append("verifyOutput")

        ts = int(sess["updated_at_utc_ms"]) if assembled_at_utc_ms is None else assembled_at_utc_ms
        return EvidenceDraft(
            schema_version=SCHEMA_VERSION,
            draft_id=draft_id or f"evidence-draft-{session_sk}-{eval_kind}",
            eval_kind=eval_kind,
            device_id=dossier.session_key.device_id,
            privacy_tier=dossier.privacy_tier,
            scope_id=dossier.scope_id,
            source_observation_ids=dossier.observation_ids or (f"obs-session-{session_sk}",),
            dossier=dossier,
            user_intent=explicit_intent,
            tool_events=tool_events,
            skill_versions=skill_versions,
            artifacts={
                "diff": diff,
                "verifyOutput": verify_output,
                "rawPointers": raw_pointers_wire,
            },
            missing_artifacts=tuple(missing),
            assembled_at_utc_ms=ts,
            zero_pii_verified=False,
            scorable=False,
        )

    # =========================================================================
    # Read-Only Progressive Disclosure Query (L0 / L1 / L2)
    # =========================================================================

    def run_query(
        self,
        view_or_slice: str = "v_ads_skill_version_comparison",
        *,
        level: DisclosureLevel = "L1",
        filters: Mapping[str, Any] | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Execute a read-only progressive-disclosure query (L0 / L1 / L2) against ADS/DWS."""
        if view_or_slice not in _ALLOWED_VIEWS:
            raise ValueError(
                f"Unsupported view_or_slice {view_or_slice!r}; allowed: {sorted(_ALLOWED_VIEWS)}"
            )
        if level not in ("L0", "L1", "L2"):
            raise ValueError(f"Unsupported disclosure level {level!r}; expected L0, L1, or L2")
        if limit < 1 or limit > 5000:
            raise ValueError(f"limit must be between 1 and 5000, got {limit}")

        where_parts: list[str] = []
        params: list[Any] = []
        if filters:
            for col, val in sorted(filters.items()):
                if val is None:
                    continue
                if col not in _ALLOWED_FILTER_COLUMNS:
                    raise ValueError(f"Unsupported filter column {col!r}")
                where_parts.append(f"{col} = ?")
                params.append(val)

        base_source = (
            f"({_SESSION_GRAIN_SUMMARY_SQL}) AS q"
            if view_or_slice == "session_grain_summary"
            else f"{view_or_slice} AS q"
        )
        where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
        sql = f"SELECT * FROM {base_source}{where_sql} LIMIT ?"
        params.append(int(limit))

        with self.store.readonly_connection() as conn:
            cur = conn.execute(sql, params)
            columns = [desc[0] for desc in (cur.description or [])]
            rows = [dict(row) for row in cur.fetchall()]

            summary = self._build_summary(view_or_slice, rows, conn=conn)
            sample_sufficient = bool(summary.get("sample_sufficient", len(rows) > 0))
            freshness_status = str(summary.get("freshness_status", "unknown"))

            if level == "L0":
                return {
                    "level": "L0",
                    "view": view_or_slice,
                    "status": summary["status"],
                    "headline": summary["headline"],
                    "metrics": summary["metrics"],
                    "row_count": len(rows),
                    "sample_sufficient": sample_sufficient,
                    "freshness_status": freshness_status,
                    "grain_verified": True,
                }

            raw_pointers: tuple[dict[str, Any], ...] = ()
            verified_artifacts: tuple[dict[str, Any], ...] = ()
            l2_status: str | None = None
            if level == "L2":
                verified_ptrs, verified_arts = self._load_verified_l2_lineage_with_artifacts(
                    view_or_slice, rows, conn=conn, filters=filters, limit=limit
                )
                raw_pointers = tuple(verified_ptrs)
                verified_artifacts = tuple(verified_arts)
                l2_status = (
                    "verified_evidence_available"
                    if raw_pointers
                    else "unavailable_unverified_evidence"
                )

        result = QueryResult(
            level=level,
            view=view_or_slice,
            columns=tuple(columns),
            rows=tuple(rows),
            row_count=len(rows),
            summary=summary,
            sample_sufficient=sample_sufficient,
            freshness_status=freshness_status,
            grain_verified=True,
            raw_pointers=raw_pointers,
            verified_artifacts=verified_artifacts,
            l2_status=l2_status,
        )
        return result.to_dict()

    def _build_summary(
        self,
        view_or_slice: str,
        rows: list[dict[str, Any]],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        if not rows:
            return {
                "status": "yellow",
                "headline": f"[{view_or_slice}] 0 rows matched (no observations in slice).",
                "metrics": {"row_count": 0},
                "sample_sufficient": False,
                "freshness_status": "empty",
            }

        coverage_signals = {
            str(row[column] or "unavailable")
            for row in rows
            for column in ("coverage_status", "coverage_state")
            if column in row
        }
        freshness = _aggregate_coverage_freshness(coverage_signals)

        if view_or_slice == "v_ads_skill_version_comparison":
            total_exp = sum(int(r.get("total_exposures") or 0) for r in rows)
            total_err = sum(int(r.get("total_errors") or 0) for r in rows)
            # Never sum per-version distinct counts in L0; compute exact unioned distinct sessions/session-days
            version_sks = sorted(
                {int(r["skill_version_sk"]) for r in rows if r.get("skill_version_sk") is not None}
            )
            as_of_date = rows[0].get("as_of_date_cst")
            if version_sks:
                placeholders = ", ".join("?" for _ in version_sks)
                params_s: list[Any] = list(version_sks)
                date_clause = ""
                if as_of_date:
                    date_clause = " AND event_date_cst <= ?"
                    params_s.append(as_of_date)
                exact_sql = f"""
                    SELECT
                        COUNT(DISTINCT session_sk) AS distinct_session_count,
                        COUNT(DISTINCT (CAST(session_sk AS TEXT) || '|' || event_date_cst)) AS session_days
                    FROM fact_skill_exposure
                    WHERE version_resolution_status = 'resolved'
                      AND skill_version_sk IN ({placeholders})
                      {date_clause}
                    """
                if conn is not None:
                    exact_rows = [dict(r) for r in conn.execute(exact_sql, params_s).fetchall()]
                else:
                    _, exact_rows = self.store.query_readonly(exact_sql, params_s)
                distinct_sess = int(exact_rows[0]["distinct_session_count"] or 0)
                sess_days = int(exact_rows[0]["session_days"] or 0)
            else:
                distinct_sess = 0
                sess_days = 0
            covered = all(r.get("coverage_state") == "covered" for r in rows)
            sufficient = any(int(r.get("sample_sufficient") or 0) == 1 for r in rows)
            status = "green" if (covered and total_err == 0) else ("yellow" if covered else "red")
            return {
                "status": status,
                "headline": (
                    f"[{view_or_slice}] status={status.upper()} | versions={len(rows)} "
                    f"exposures={total_exp} distinct_sessions={distinct_sess} errors={total_err}"
                ),
                "metrics": {
                    "versions": len(rows),
                    "total_exposures": total_exp,
                    "total_errors": total_err,
                    "distinct_session_count": distinct_sess,
                    "session_days": sess_days,
                },
                "sample_sufficient": sufficient,
                "freshness_status": _aggregate_coverage_freshness(coverage_signals, healthy_status="covered"),
            }

        if view_or_slice == "session_grain_summary":
            distinct_sess = sum(int(r.get("distinct_session_count") or 0) for r in rows)
            sess_days = sum(int(r.get("session_days") or 0) for r in rows)
            tool_events = sum(int(r.get("tool_events") or 0) for r in rows)
            total_exp = sum(int(r.get("total_exposures") or 0) for r in rows)
            tool_errors = sum(int(r.get("tool_error_events") or 0) for r in rows)
            status = "green" if tool_errors == 0 else "yellow"
            return {
                "status": status,
                "headline": (
                    f"[session_grain_summary] status={status.upper()} | "
                    f"sessions={distinct_sess} session_days={sess_days} "
                    f"tools={tool_events} exposures={total_exp}"
                ),
                "metrics": {
                    "distinct_session_count": distinct_sess,
                    "session_days": sess_days,
                    "tool_events": tool_events,
                    "tool_error_events": tool_errors,
                    "total_exposures": total_exp,
                },
                "sample_sufficient": distinct_sess >= 1,
                "freshness_status": _aggregate_coverage_freshness(coverage_signals, healthy_status="complete"),
            }

        status = "green" if freshness == "ok" else "yellow"
        return {
            "status": status,
            "headline": f"[{view_or_slice}] status={status.upper()} | rows={len(rows)}",
            "metrics": {"row_count": len(rows)},
            "sample_sufficient": len(rows) > 0,
            "freshness_status": freshness,
        }

    @staticmethod
    def _validate_raw_pointer_item(
        item: Any,
        *,
        bundle_id: str,
        privacy_tier: str,
        scope_id: str,
        expected_device: str | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        kind = item.get("kind")
        ref_id = item.get("refId")
        gen_id = item.get("sourceGenerationId")
        sha = item.get("contentSha256")
        uri = item.get("pointerUri")
        if not (
            isinstance(kind, str)
            and kind.strip()
            and isinstance(ref_id, str)
            and ref_id.strip()
            and isinstance(gen_id, str)
            and gen_id.strip()
            and isinstance(sha, str)
            and _SHA256_RE.fullmatch(sha)
            and _is_valid_pointer_uri(uri, expected_device=expected_device)
        ):
            return None

        has_byte = ("byteStart" in item and item["byteStart"] is not None) or (
            "byteEnd" in item and item["byteEnd"] is not None
        )
        has_line = ("lineStart" in item and item["lineStart"] is not None) or (
            "lineEnd" in item and item["lineEnd"] is not None
        )
        valid_byte = (
            type(item.get("byteStart")) is int
            and type(item.get("byteEnd")) is int
            and 0 <= item["byteStart"] <= item["byteEnd"]
        )
        valid_line = (
            type(item.get("lineStart")) is int
            and type(item.get("lineEnd")) is int
            and 1 <= item["lineStart"] <= item["lineEnd"]
        )
        if (has_byte and not valid_byte) or (has_line and not valid_line):
            return None
        if not (valid_byte or valid_line):
            return None

        captured_at = item.get("capturedAtUtcMs")
        if captured_at is not None and not (type(captured_at) is int and captured_at >= 0):
            return None

        ptr: dict[str, Any] = {
            "bundleId": bundle_id,
            "privacyTier": privacy_tier,
            "scopeId": scope_id,
            "kind": kind,
            "refId": ref_id,
            "sourceGenerationId": gen_id,
            "contentSha256": sha,
            "pointerUri": uri,
        }
        if valid_byte:
            ptr["byteStart"] = item["byteStart"]
            ptr["byteEnd"] = item["byteEnd"]
        if valid_line:
            ptr["lineStart"] = item["lineStart"]
            ptr["lineEnd"] = item["lineEnd"]
        if captured_at is not None:
            ptr["capturedAtUtcMs"] = captured_at
        return ptr

    @classmethod
    def _extract_verified_bundle_lineage(
        cls,
        bundle_row: Mapping[str, Any],
        *,
        expected_device: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Extract strictly validated rawPointers and verified artifacts (diff, verifyOutput, toolEvents)
        from a canonical verified dwd_evidence_bundle.bundle_json payload.

        Fail-closed: requires explicit zeroPiiVerified=True, evidenceComplete=True, a trusted non-empty
        expected_device, exact envelope identity match (bundleId, deviceId, privacyTier, scopeId),
        and canonical dossier/artifacts containers with zero malformed fields or pointer objects.
        Non-canonical top-level rawPointers is unconditionally rejected even alongside valid nested pointers.
        """
        if bundle_row.get("is_revoked", 0) != 0:
            return ([], None)
        raw_json = bundle_row.get("bundle_json")
        if not isinstance(raw_json, str) or not raw_json.strip():
            return ([], None)
        try:
            payload = json.loads(raw_json)
        except (json.JSONDecodeError, TypeError, ValueError):
            return ([], None)
        if not isinstance(payload, dict):
            return ([], None)

        # Unconditionally reject non-canonical top-level rawPointers even if nested containers are also present
        if "rawPointers" in payload:
            return ([], None)

        if not (
            type(payload.get("zeroPiiVerified")) is bool
            and payload["zeroPiiVerified"] is True
            and type(payload.get("evidenceComplete")) is bool
            and payload["evidenceComplete"] is True
        ):
            return ([], None)

        bundle_id = str(bundle_row["evidence_bundle_id"])
        privacy_tier = str(bundle_row["privacy_tier"])
        scope_id = str(bundle_row["scope_id"])
        expected_dev = expected_device if expected_device is not None else bundle_row.get("device_id")
        if not isinstance(expected_dev, str) or not expected_dev.strip():
            return ([], None)
        payload_dev = payload.get("deviceId")
        if not isinstance(payload_dev, str) or not payload_dev.strip() or payload_dev != expected_dev:
            return ([], None)
        if (
            payload.get("bundleId") != bundle_id
            or payload.get("privacyTier") != privacy_tier
            or payload.get("scopeId") != scope_id
        ):
            return ([], None)

        candidate_items: list[Any] = []

        # 1. Canonical dossier.rawPointers (when dossier is present)
        if "dossier" in payload and payload["dossier"] is not None:
            dossier = payload["dossier"]
            if not isinstance(dossier, dict):
                return ([], None)
            if not (
                type(dossier.get("zeroPiiVerified")) is bool
                and dossier["zeroPiiVerified"] is True
                and dossier.get("privacyTier") == privacy_tier
                and dossier.get("scopeId") == scope_id
            ):
                return ([], None)
            dossier_dev_ok = False
            if "sessionKey" in dossier:
                skey = dossier["sessionKey"]
                if not isinstance(skey, dict) or skey.get("deviceId") != payload_dev:
                    return ([], None)
                dossier_dev_ok = True
            if "deviceId" in dossier:
                if dossier["deviceId"] != payload_dev:
                    return ([], None)
                dossier_dev_ok = True
            if not dossier_dev_ok:
                return ([], None)
            d_ptrs = dossier.get("rawPointers")
            if d_ptrs is not None:
                if not isinstance(d_ptrs, list):
                    return ([], None)
                candidate_items.extend(d_ptrs)

        # 2. Canonical artifacts.rawPointers (fail closed if ANY field in artifacts is malformed)
        artifacts_obj: dict[str, Any] = {}
        if "artifacts" in payload:
            artifacts = payload["artifacts"]
            if not isinstance(artifacts, dict):
                return ([], None)
            for text_key in ("diff", "verifyOutput", "summary", "stderr", "stdout", "transcript"):
                if text_key in artifacts:
                    val = artifacts[text_key]
                    if val is not None and not isinstance(val, str):
                        return ([], None)
            if "rawPointers" in artifacts:
                a_ptrs = artifacts["rawPointers"]
                if not isinstance(a_ptrs, list):
                    return ([], None)
                candidate_items.extend(a_ptrs)
            artifacts_obj = artifacts

        # 3. Validate optional toolEvents chain (fail closed if malformed)
        verified_tool_events: list[dict[str, Any]] = []
        if "toolEvents" in payload and payload["toolEvents"] is not None:
            te_raw = payload["toolEvents"]
            if not isinstance(te_raw, list) or not all(isinstance(ev, dict) for ev in te_raw):
                return ([], None)
            verified_tool_events = [dict(ev) for ev in te_raw]

        if not candidate_items:
            return ([], None)

        is_session_bound = (
            bundle_row.get("source_session_sk") is not None
            or (
                isinstance(payload.get("dossier"), dict)
                and payload["dossier"].get("sessionKey") is not None
            )
        )

        extracted: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for item in candidate_items:
            ptr = cls._validate_raw_pointer_item(
                item,
                bundle_id=bundle_id,
                privacy_tier=privacy_tier,
                scope_id=scope_id,
                expected_device=expected_dev,
            )
            if ptr is None:
                return ([], None)
            if is_session_bound and (
                ptr.get("byteStart") is None
                or ptr.get("byteEnd") is None
                or ptr.get("lineStart") is not None
                or ptr.get("lineEnd") is not None
            ):
                return ([], None)
            dedup_key = (
                ptr["refId"],
                ptr["sourceGenerationId"],
                ptr["contentSha256"],
                ptr["pointerUri"],
                ptr.get("byteStart"),
                ptr.get("byteEnd"),
                ptr.get("lineStart"),
                ptr.get("lineEnd"),
            )
            if dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                extracted.append(ptr)

        verified_artifact: dict[str, Any] = {
            "bundleId": bundle_id,
            "privacyTier": privacy_tier,
            "scopeId": scope_id,
            "diff": artifacts_obj.get("diff"),
            "verifyOutput": artifacts_obj.get("verifyOutput"),
            "toolEvents": verified_tool_events,
        }
        return (extracted, verified_artifact)

    @classmethod
    def _extract_verified_raw_pointers(
        cls,
        bundle_row: Mapping[str, Any],
        *,
        expected_device: str | None = None,
    ) -> list[dict[str, Any]]:
        """Extract strictly validated rawPointers from a canonical verified dwd_evidence_bundle.bundle_json payload."""
        ptrs, _ = cls._extract_verified_bundle_lineage(
            bundle_row, expected_device=expected_device
        )
        return ptrs

    def _load_verified_l2_lineage(
        self,
        view_or_slice: str,
        rows: list[dict[str, Any]],
        *,
        conn: sqlite3.Connection | None = None,
        filters: Mapping[str, Any] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fail-closed L2 lineage: return ONLY verified rawPointers from dwd_evidence_bundle.bundle_json
        that contributed to the exact returned rows in the same read-only snapshot."""
        ptrs, _ = self._load_verified_l2_lineage_with_artifacts(
            view_or_slice, rows, conn=conn, filters=filters, limit=limit
        )
        return ptrs

    def _load_verified_l2_lineage_with_artifacts(
        self,
        view_or_slice: str,
        rows: list[dict[str, Any]],
        *,
        conn: sqlite3.Connection | None = None,
        filters: Mapping[str, Any] | None = None,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Fail-closed L2 lineage: return BOTH verified rawPointers and verified artifacts (diff, verifyOutput, toolEvents)
        from dwd_evidence_bundle.bundle_json that contributed to the exact returned rows in the same read-only snapshot."""
        if not rows:
            return ([], [])

        def _query(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
            if conn is not None:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
            _, fetched = self.store.query_readonly(sql, params)
            return fetched

        quarantined_gen_ids: set[int] = {
            int(r["generation_id"])
            for r in _query("SELECT generation_id FROM ods_generation_quarantine", ())
            if type(r.get("generation_id")) is int
        }
        available_gen_ids: set[int] = {
            int(r["generation_id"])
            for r in _query(
                "SELECT generation_id FROM ods_source_generation WHERE retention_status = 'available'",
                (),
            )
            if type(r.get("generation_id")) is int
        }
        device_filter = filters.get("device_id") if filters else None
        seen_keys: set[tuple[Any, ...]] = set()
        seen_artifact_keys: set[tuple[str, str, str]] = set()
        results: list[dict[str, Any]] = []
        artifacts_out: list[dict[str, Any]] = []
        bundles_emitted = 0
        session_row_cache: dict[int, dict[str, Any] | None] = {}
        session_slices_cache: dict[int, set[tuple[int, str, str, int, int, str]]] = {}

        def _get_session_row_by_sk(session_sk: int) -> dict[str, Any] | None:
            if session_sk not in session_row_cache:
                fetched = _query(
                    """
                    SELECT s.session_sk, s.device_id, s.source_generation_id,
                           s.privacy_tier, s.scope_id, s.span_truncated,
                           g.retention_status AS gen_retention_status
                    FROM fact_session AS s
                    INNER JOIN ods_source_generation AS g
                        ON g.generation_id = s.source_generation_id
                    WHERE s.session_sk = ?
                    """,
                    (session_sk,),
                )
                session_row_cache[session_sk] = fetched[0] if fetched else None
            return session_row_cache[session_sk]

        def _get_session_owned_slices(
            session_sk: int,
        ) -> set[tuple[int, str, str, int, int, str]]:
            if session_sk not in session_slices_cache:
                slice_rows = _query(
                    """
                    SELECT
                        s.source_generation_id AS gen_id,
                        g.device_id AS gen_device_id,
                        g.pointer_uri AS pointer_uri,
                        s.byte_offset_start AS byte_start,
                        s.byte_offset_end AS byte_end,
                        s.excerpt_sha256 AS excerpt_sha256
                    FROM fact_session AS s
                    INNER JOIN ods_source_generation AS g
                        ON g.generation_id = s.source_generation_id
                    WHERE s.session_sk = ?
                      AND g.retention_status = 'available'
                    UNION ALL
                    SELECT
                        te.source_generation_id AS gen_id,
                        g.device_id AS gen_device_id,
                        g.pointer_uri AS pointer_uri,
                        te.byte_offset_start AS byte_start,
                        te.byte_offset_end AS byte_end,
                        te.excerpt_sha256 AS excerpt_sha256
                    FROM fact_tool_event AS te
                    INNER JOIN ods_source_generation AS g
                        ON g.generation_id = te.source_generation_id
                    WHERE te.session_sk = ?
                      AND g.retention_status = 'available'
                    UNION ALL
                    SELECT
                        se.source_generation_id AS gen_id,
                        g.device_id AS gen_device_id,
                        g.pointer_uri AS pointer_uri,
                        se.byte_offset_start AS byte_start,
                        se.byte_offset_end AS byte_end,
                        se.excerpt_sha256 AS excerpt_sha256
                    FROM fact_skill_exposure AS se
                    INNER JOIN ods_source_generation AS g
                        ON g.generation_id = se.source_generation_id
                    WHERE se.session_sk = ?
                      AND g.retention_status = 'available'
                    """,
                    (session_sk, session_sk, session_sk),
                )
                session_slices_cache[session_sk] = {
                    (
                        r["gen_id"],
                        str(r["gen_device_id"]),
                        str(r["pointer_uri"]),
                        r["byte_start"],
                        r["byte_end"],
                        str(r["excerpt_sha256"]),
                    )
                    for r in slice_rows
                    if type(r.get("gen_id")) is int
                    and r.get("gen_device_id") is not None
                    and r.get("pointer_uri") is not None
                    and type(r.get("byte_start")) is int
                    and type(r.get("byte_end")) is int
                    and r.get("excerpt_sha256") is not None
                }
            return session_slices_cache[session_sk]

        def _append_from_bundles(bundle_rows: list[dict[str, Any]]) -> None:
            nonlocal bundles_emitted
            for b in bundle_rows:
                if bundles_emitted >= limit:
                    return
                expected_dev = b.get("device_id")
                if not isinstance(expected_dev, str) or not expected_dev.strip():
                    continue
                ptrs, artifact = self._extract_verified_bundle_lineage(
                    b, expected_device=expected_dev
                )
                if not ptrs:
                    continue
                # Verify every pointer carries a strict canonical positive-int generation ID
                # that is NOT quarantined and IS currently available in the same read snapshot.
                # Never throws on Unicode digits (e.g. "²") or oversized strings.
                ptrs_gen_valid = True
                for ptr in ptrs:
                    canon_gid = _parse_canonical_gen_id(ptr.get("sourceGenerationId"))
                    if (
                        canon_gid is None
                        or canon_gid in quarantined_gen_ids
                        or canon_gid not in available_gen_ids
                    ):
                        ptrs_gen_valid = False
                        break
                if not ptrs_gen_valid:
                    continue

                # Session-bound L2 ownership + quarantine + retention + truncation + classification check
                # executed in the SAME read snapshot.
                raw_bjson = b.get("bundle_json")
                try:
                    b_payload = json.loads(raw_bjson) if isinstance(raw_bjson, str) else None
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if not isinstance(b_payload, dict):
                    continue
                dossier_obj = b_payload.get("dossier")
                skey_obj = (
                    dossier_obj.get("sessionKey")
                    if isinstance(dossier_obj, dict)
                    else None
                )
                raw_source_sk = b.get("source_session_sk")
                if raw_source_sk is not None or skey_obj is not None:
                    resolved_sk: int | None = None
                    sess_row: dict[str, Any] | None = None
                    if skey_obj is not None:
                        if not isinstance(skey_obj, dict):
                            continue
                        s_dev = skey_obj.get("deviceId")
                        s_host = skey_obj.get("agentHost")
                        s_ext = skey_obj.get("externalSessionId")
                        if not (
                            isinstance(s_dev, str)
                            and s_dev.strip()
                            and isinstance(s_host, str)
                            and s_host.strip()
                            and isinstance(s_ext, str)
                            and s_ext.strip()
                        ):
                            continue
                        s_rows = _query(
                            """
                            SELECT s.session_sk, s.device_id, s.source_generation_id,
                                   s.privacy_tier, s.scope_id, s.span_truncated,
                                   g.retention_status AS gen_retention_status
                            FROM fact_session AS s
                            INNER JOIN ods_source_generation AS g
                                ON g.generation_id = s.source_generation_id
                            WHERE s.device_id = ? AND s.agent_host = ? AND s.external_session_id = ?
                            """,
                            (s_dev, s_host, s_ext),
                        )
                        if not s_rows:
                            continue
                        sess_row = s_rows[0]
                        resolved_sk = int(sess_row["session_sk"])
                        session_row_cache[resolved_sk] = sess_row
                        if raw_source_sk is not None and int(raw_source_sk) != resolved_sk:
                            continue
                    else:
                        resolved_sk = int(raw_source_sk)
                        sess_row = _get_session_row_by_sk(resolved_sk)
                        if sess_row is None:
                            continue

                    # Reject if bound session's own source_generation_id is quarantined or not available
                    sess_gen_id = sess_row.get("source_generation_id")
                    if (
                        type(sess_gen_id) is not int
                        or sess_gen_id in quarantined_gen_ids
                        or sess_row.get("gen_retention_status") != "available"
                        or sess_gen_id not in available_gen_ids
                    ):
                        continue
                    # Reject if bound session is truncated (complete/scorable bundles only reach here)
                    if int(sess_row.get("span_truncated", 0)) == 1:
                        continue
                    # Reject if bound session's current classification or device mismatches the bundle
                    if (
                        str(sess_row.get("device_id")) != expected_dev
                        or str(sess_row.get("privacy_tier")) != str(b.get("privacy_tier"))
                        or str(sess_row.get("scope_id")) != str(b.get("scope_id"))
                    ):
                        continue

                    owned_slices = _get_session_owned_slices(resolved_sk)
                    all_ptrs_owned = True
                    for ptr in ptrs:
                        canon_gid = _parse_canonical_gen_id(ptr.get("sourceGenerationId"))
                        b_start = ptr.get("byteStart")
                        b_end = ptr.get("byteEnd")
                        if (
                            canon_gid is None
                            or canon_gid in quarantined_gen_ids
                            or canon_gid not in available_gen_ids
                            or type(b_start) is not int
                            or type(b_end) is not int
                        ):
                            all_ptrs_owned = False
                            break
                        ptr_tuple = (
                            canon_gid,
                            expected_dev,
                            str(ptr.get("pointerUri") or ""),
                            b_start,
                            b_end,
                            str(ptr.get("contentSha256") or ""),
                        )
                        if ptr_tuple not in owned_slices:
                            all_ptrs_owned = False
                            break
                    if not all_ptrs_owned:
                        continue
                new_ptrs: list[dict[str, Any]] = []
                new_keys: list[tuple[Any, ...]] = []
                for ptr in ptrs:
                    dedup_key = (
                        ptr["bundleId"],
                        ptr["refId"],
                        ptr["sourceGenerationId"],
                        ptr["contentSha256"],
                        ptr["pointerUri"],
                        ptr.get("byteStart"),
                        ptr.get("byteEnd"),
                        ptr.get("lineStart"),
                        ptr.get("lineEnd"),
                    )
                    if dedup_key not in seen_keys and dedup_key not in new_keys:
                        new_keys.append(dedup_key)
                        new_ptrs.append(ptr)
                if not new_ptrs:
                    continue
                for k in new_keys:
                    seen_keys.add(k)
                results.extend(new_ptrs)
                bundles_emitted += 1
                if artifact is not None:
                    art_key = (
                        str(artifact["bundleId"]),
                        str(artifact["privacyTier"]),
                        str(artifact["scopeId"]),
                    )
                    if art_key not in seen_artifact_keys:
                        seen_artifact_keys.add(art_key)
                        artifacts_out.append(artifact)
                if bundles_emitted >= limit:
                    return

        # 1a. Active evolution queue: bind authoritative device_id projected from
        #     dwd_evidence_bundle -> ods_ingest_batch (rows without an authoritative device_id fail closed).
        if view_or_slice == "v_ads_active_evolution_queue":
            for row in rows:
                bid = row.get("evidence_bundle_id")
                tier = row.get("privacy_tier")
                scope = row.get("scope_id")
                expected_dev = row.get("device_id")
                if (
                    not bid
                    or not tier
                    or not scope
                    or not isinstance(expected_dev, str)
                    or not expected_dev.strip()
                ):
                    continue
                if device_filter is not None and expected_dev != device_filter:
                    continue
                b_rows = _query(
                    """
                    SELECT
                        b.evidence_bundle_id, b.privacy_tier, b.scope_id,
                        ib.device_id AS device_id, b.bundle_json, b.is_revoked,
                        b.source_session_sk
                    FROM dwd_evidence_bundle AS b
                    INNER JOIN ods_ingest_batch AS ib
                        ON ib.batch_id = b.ingest_batch_id
                    WHERE b.evidence_bundle_id = ?
                      AND b.privacy_tier = ?
                      AND b.scope_id = ?
                      AND ib.device_id = ?
                      AND b.is_revoked = 0
                      AND b.zero_pii_verified = 1
                      AND b.evidence_complete = 1
                      AND b.scorable = 1
                      AND b.bundle_json IS NOT NULL
                    """,
                    (bid, tier, scope, expected_dev),
                )
                _append_from_bundles(b_rows)
                if bundles_emitted >= limit:
                    break
            return (results, artifacts_out)

        # 1b. Jev grey-zone queue: bind authoritative device_id directly from contributing fact_scorer_judgement
        if view_or_slice == "v_ads_jev_grey_zone_queue":
            for row in rows:
                bid = row.get("latest_evidence_bundle_id")
                tier = row.get("privacy_tier")
                scope = row.get("scope_id")
                jev_req_id = row.get("latest_jev_request_id")
                fp_sha = row.get("jev_fingerprint_sha256")
                scorer_slug = row.get("source_or_scorer")
                skill_slug = row.get("skill_slug")
                if not bid or not tier or not scope or not jev_req_id or not fp_sha or not scorer_slug or not skill_slug:
                    continue
                q_params: list[Any] = [bid, tier, scope, jev_req_id, fp_sha, scorer_slug, skill_slug]
                dev_cond = ""
                if isinstance(device_filter, str) and device_filter.strip():
                    dev_cond = "AND j.device_id = ?"
                    q_params.append(device_filter)
                b_rows = _query(
                    f"""
                    SELECT DISTINCT
                        b.evidence_bundle_id, b.privacy_tier, b.scope_id,
                        j.device_id AS device_id,
                        b.bundle_json, b.is_revoked, b.source_session_sk
                    FROM dwd_evidence_bundle AS b
                    INNER JOIN fact_scorer_judgement AS j
                        ON j.evidence_bundle_id = b.evidence_bundle_id
                       AND j.privacy_tier = b.privacy_tier
                       AND j.scope_id = b.scope_id
                       AND (j.session_sk IS NULL OR b.source_session_sk = j.session_sk)
                    WHERE b.evidence_bundle_id = ?
                      AND b.privacy_tier = ?
                      AND b.scope_id = ?
                      AND b.is_revoked = 0
                      AND j.is_revoked = 0
                      AND j.jev_request_id = ?
                      AND j.jev_fingerprint_sha256 = ?
                      AND j.scorer_slug = ?
                      AND j.skill_slug = ?
                      {dev_cond}
                      AND b.zero_pii_verified = 1
                      AND b.evidence_complete = 1
                      AND b.scorable = 1
                      AND b.bundle_json IS NOT NULL
                    """,
                    q_params,
                )
                _append_from_bundles(b_rows)
                if bundles_emitted >= limit:
                    break
            return (results, artifacts_out)

        # 2. Skill-version / DWS daily views -> join strictly via exact contributing fact_skill_exposure
        #    -> exact non-NULL session_sk -> fact_scorer_judgement -> verified dwd_evidence_bundle
        if view_or_slice in ("v_ads_skill_version_comparison", "dws_skill_daily"):
            for row in rows:
                tier = row.get("privacy_tier")
                scope = row.get("scope_id")
                ver_sk = row.get("skill_version_sk")
                if not tier or not scope or ver_sk is None:
                    continue

                slug = row.get("skill_slug")
                row_date = row.get("event_date_cst") or row.get("metric_date_cst")
                row_harness = row.get("model_harness_sk")
                row_dev = row.get("device_id") or device_filter
                as_of_date = row.get("as_of_date_cst")

                conds = [
                    "e.version_resolution_status = 'resolved'",
                    "e.skill_version_sk = ?",
                    "e.privacy_tier = ?",
                    "e.scope_id = ?",
                    "j.is_revoked = 0",
                    "j.session_sk IS NOT NULL",
                    "j.session_sk = e.session_sk",
                    "j.privacy_tier = e.privacy_tier",
                    "j.scope_id = e.scope_id",
                    "(j.skill_version_sk IS NULL OR j.skill_version_sk = e.skill_version_sk)",
                    "b.evidence_bundle_id = j.evidence_bundle_id",
                    "b.privacy_tier = j.privacy_tier",
                    "b.scope_id = j.scope_id",
                    "b.source_session_sk = j.session_sk",
                    "b.is_revoked = 0",
                    "b.zero_pii_verified = 1",
                    "b.evidence_complete = 1",
                    "b.scorable = 1",
                    "b.bundle_json IS NOT NULL",
                ]
                qparams: list[Any] = [int(ver_sk), tier, scope]
                if slug is not None:
                    conds.append("e.skill_slug = ?")
                    qparams.append(str(slug))
                if row_date is not None:
                    conds.append("e.event_date_cst = ?")
                    qparams.append(str(row_date))
                if row_harness is not None:
                    conds.append("e.model_harness_sk = ?")
                    qparams.append(int(row_harness))
                if row_dev is not None:
                    conds.append("e.device_id = ?")
                    qparams.append(str(row_dev))
                if as_of_date is not None:
                    conds.append("e.event_date_cst <= ?")
                    qparams.append(str(as_of_date))
                qparams.append(int(limit))

                b_rows = _query(
                    f"""
                    SELECT DISTINCT
                        b.evidence_bundle_id, b.privacy_tier, b.scope_id,
                        e.device_id AS device_id,
                        b.bundle_json, b.is_revoked, b.source_session_sk,
                        b.assembled_at_utc_ms
                    FROM fact_skill_exposure AS e
                    INNER JOIN fact_scorer_judgement AS j
                        ON j.session_sk = e.session_sk
                    INNER JOIN dwd_evidence_bundle AS b
                        ON b.evidence_bundle_id = j.evidence_bundle_id
                    WHERE {' AND '.join(conds)}
                    ORDER BY b.assembled_at_utc_ms DESC, b.evidence_bundle_id ASC
                    LIMIT ?
                    """,
                    qparams,
                )
                _append_from_bundles(b_rows)
                if bundles_emitted >= limit:
                    break
            return (results, artifacts_out)

        # 3a. 30-day rule view -> strictly bounded to the view's exact 30-day window and (rule_id, privacy_tier, scope_id)
        #     with authoritative device_id bound from each contributing fact row.
        if view_or_slice == "v_ads_unobserved_rule_refs_30d":
            for row in rows:
                rule_id = row.get("rule_id")
                tier = row.get("privacy_tier")
                scope = row.get("scope_id")
                win_start = row.get("window_start_cst")
                win_end = row.get("window_end_cst")
                if not rule_id or not tier or not scope or not win_start or not win_end:
                    continue
                has_dev_filter = isinstance(device_filter, str) and bool(device_filter.strip())
                dev_cond_f = "AND f.device_id = ?" if has_dev_filter else ""
                dev_cond_e = "AND e.device_id = ?" if has_dev_filter else ""
                q_params_3a: list[Any] = [rule_id, tier, scope, win_start, win_end]
                if has_dev_filter:
                    q_params_3a.append(device_filter)
                q_params_3a.extend([rule_id, tier, scope, win_start, win_end])
                if has_dev_filter:
                    q_params_3a.append(device_filter)
                q_params_3a.extend([tier, scope, int(limit)])
                b_rows = _query(
                    f"""
                    SELECT DISTINCT
                        b.evidence_bundle_id, b.privacy_tier, b.scope_id,
                        src.device_id AS device_id,
                        b.bundle_json, b.is_revoked, b.source_session_sk,
                        b.assembled_at_utc_ms
                    FROM (
                        SELECT f.evidence_bundle_id, f.device_id, NULL AS session_sk
                        FROM fact_info_flow_event AS f
                        WHERE f.rule_id = ?
                          AND f.privacy_tier = ?
                          AND f.scope_id = ?
                          AND f.event_date_cst BETWEEN ? AND ?
                          AND f.evidence_bundle_id IS NOT NULL
                          {dev_cond_f}
                        UNION
                        SELECT j.evidence_bundle_id, e.device_id, j.session_sk AS session_sk
                        FROM fact_skill_exposure AS e
                        INNER JOIN fact_scorer_judgement AS j
                            ON j.session_sk = e.session_sk
                           AND j.session_sk IS NOT NULL
                           AND j.is_revoked = 0
                           AND j.privacy_tier = e.privacy_tier
                           AND j.scope_id = e.scope_id
                           AND j.device_id = e.device_id
                        WHERE e.rule_id = ?
                          AND e.privacy_tier = ?
                          AND e.scope_id = ?
                          AND e.event_date_cst BETWEEN ? AND ?
                          {dev_cond_e}
                    ) AS src
                    INNER JOIN dwd_evidence_bundle AS b
                        ON b.evidence_bundle_id = src.evidence_bundle_id
                       AND (src.session_sk IS NULL OR b.source_session_sk = src.session_sk)
                    WHERE b.privacy_tier = ?
                      AND b.scope_id = ?
                      AND b.is_revoked = 0
                      AND b.zero_pii_verified = 1
                      AND b.evidence_complete = 1
                      AND b.scorable = 1
                      AND b.bundle_json IS NOT NULL
                    ORDER BY b.assembled_at_utc_ms DESC, b.evidence_bundle_id ASC
                    LIMIT ?
                    """,
                    q_params_3a,
                )
                _append_from_bundles(b_rows)
                if bundles_emitted >= limit:
                    break
            return (results, artifacts_out)

        # 3b. Shadow rule readiness -> fail closed: fact_shadow_evaluation does not carry a
        #     trial-scoped evidence_bundle_id, so NEVER attach session-scoped scorer bundles
        #     that could contaminate across concurrent trials evaluating the same session.
        if view_or_slice == "v_ads_shadow_rule_readiness":
            return ([], [])

        # 4. Session-grain summary -> ONLY match bundles linked to exact non-NULL session_sk of returned rows
        if view_or_slice == "session_grain_summary":
            for row in rows:
                dev = row.get("device_id")
                tier = row.get("privacy_tier")
                scope = row.get("scope_id")
                if not dev or not tier or not scope:
                    continue
                b_rows = _query(
                    """
                    SELECT DISTINCT
                        b.evidence_bundle_id, b.privacy_tier, b.scope_id,
                        s.device_id AS device_id,
                        b.bundle_json, b.is_revoked, b.source_session_sk,
                        b.assembled_at_utc_ms
                    FROM fact_session AS s
                    INNER JOIN fact_scorer_judgement AS j
                        ON j.session_sk = s.session_sk
                       AND j.session_sk IS NOT NULL
                       AND j.is_revoked = 0
                       AND j.privacy_tier = s.privacy_tier
                       AND j.scope_id = s.scope_id
                    INNER JOIN dwd_evidence_bundle AS b
                        ON b.evidence_bundle_id = j.evidence_bundle_id
                       AND b.privacy_tier = j.privacy_tier
                       AND b.scope_id = j.scope_id
                       AND b.source_session_sk = j.session_sk
                    WHERE s.device_id = ?
                      AND s.privacy_tier = ?
                      AND s.scope_id = ?
                      AND b.is_revoked = 0
                      AND b.zero_pii_verified = 1
                      AND b.evidence_complete = 1
                      AND b.scorable = 1
                      AND b.bundle_json IS NOT NULL
                    ORDER BY b.assembled_at_utc_ms DESC, b.evidence_bundle_id ASC
                    LIMIT ?
                    """,
                    (dev, tier, scope, int(limit)),
                )
                _append_from_bundles(b_rows)
                if bundles_emitted >= limit:
                    break
            return (results, artifacts_out)

        # 5. Aggregate views lacking exact row-level bundle keys (including v_ads_rsi_meta_health,
        #    v_ads_zombie_skills_60d, dws_collection_coverage_daily) -> fail closed with []
        return ([], [])
