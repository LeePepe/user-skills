"""Non-destructive, version-isolated historical attribution rebuilds."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Mapping, Sequence

from .store import WarehouseStore

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TRUSTED_RELATIONS = frozenset(
    {"direct_execution", "owned_chain", "parent_child_task"}
)
_EXECUTION_EVIDENCE = frozenset({"skill_invocation", "script_execution"})
_SNAPSHOT_FIELDS = (
    "skill_exposure_sk",
    "source_attribution_version",
    "exposure_evidence_kind",
    "attribution_status",
    "verification_reason",
    "verified_execution_count",
    "failed_execution_count",
    "error_count",
    "unconfirmed_error_count",
)
_DWS_FIELDS = (
    "event_date_cst",
    "device_id",
    "skill_version_sk",
    "model_harness_sk",
    "privacy_tier",
    "scope_id",
    "exposure_count",
    "skill_md_exposure_count",
    "reference_exposure_count",
    "script_exposure_count",
    "verified_execution_count",
    "failed_execution_count",
    "text_mention_count",
    "doc_read_count",
    "unconfirmed_error_count",
    "error_count",
    "session_count",
    "edit_churn_lines_sum",
    "token_sum",
)


def _as_store(store: WarehouseStore | Any) -> WarehouseStore:
    nested = getattr(store, "store", None)
    if isinstance(nested, WarehouseStore):
        return nested
    if not isinstance(store, WarehouseStore):
        raise TypeError("store must be a WarehouseStore or RSIWarehouse")
    return store


def _validate_version(version: str) -> str:
    if not isinstance(version, str) or not version.strip():
        raise ValueError("target_version must be a non-empty string")
    return version.strip()


def _valid_provenance(row: Mapping[str, Any]) -> bool:
    return (
        not bool(row.get("source_quarantined"))
        and type(row.get("source_generation_id")) is int
        and int(row["source_generation_id"]) > 0
        and type(row.get("byte_offset_start")) is int
        and type(row.get("byte_offset_end")) is int
        and int(row["byte_offset_end"]) > int(row["byte_offset_start"])
        and isinstance(row.get("excerpt_sha256"), str)
        and _SHA256_RE.fullmatch(str(row["excerpt_sha256"])) is not None
    )


def _read_sources(store: WarehouseStore) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    with store.readonly_connection() as conn:
        exposures = [
            dict(row)
            for row in conn.execute(
                """
                SELECT
                    e.skill_exposure_sk, e.session_sk, e.device_id, e.skill_slug,
                    e.privacy_tier, e.scope_id, e.skill_version_sk, e.model_harness_sk,
                    e.exposure_kind, e.exposure_evidence_kind, e.attribution_version,
                    e.artifact_rel_path,
                    e.event_date_cst, e.occurred_at_utc_ms,
                    e.edit_churn_lines, e.exposure_tokens,
                    e.source_generation_id, e.byte_offset_start, e.byte_offset_end,
                    e.excerpt_sha256,
                    EXISTS (
                        SELECT 1 FROM ods_generation_quarantine AS q
                        WHERE q.generation_id = e.source_generation_id
                    ) AS source_quarantined
                FROM fact_skill_exposure AS e
                ORDER BY e.skill_exposure_sk
                """
            ).fetchall()
        ]
        tool_events = [
            dict(row)
            for row in conn.execute(
                """
                SELECT
                    t.session_sk, t.tool_call_natural_id, t.parent_call_id,
                    t.execution_scope, t.is_error, t.target_artifact,
                    t.attribution_relation, t.attributed_skill_slug, t.attribution_version,
                    t.source_generation_id, t.byte_offset_start, t.byte_offset_end,
                    t.excerpt_sha256,
                    EXISTS (
                        SELECT 1 FROM ods_generation_quarantine AS q
                        WHERE q.generation_id = t.source_generation_id
                    ) AS source_quarantined
                FROM fact_tool_event AS t
                WHERE EXISTS (
                    SELECT 1 FROM fact_skill_exposure AS e
                    WHERE e.session_sk = t.session_sk
                      AND e.skill_slug = t.attributed_skill_slug
                )
                ORDER BY t.session_sk, t.tool_call_natural_id
                """
            ).fetchall()
        ]
    return exposures, tool_events


def _has_rebuild_tables(store: WarehouseStore) -> bool:
    try:
        _, rows = store.query_readonly(
            """
            SELECT COUNT(*) AS table_count FROM sqlite_master
            WHERE type = 'table' AND name IN (
                'rsi_attribution_rebuild_run',
                'rsi_attribution_rebuild_snapshot',
                'rsi_attribution_rebuild_dws_snapshot',
                'rsi_attribution_rebuild_lineage',
                'rsi_attribution_active_version',
                'rsi_attribution_activation_history'
            )
            """
        )
    except sqlite3.Error:
        return False
    return int(rows[0]["table_count"]) == 6


def plan_rebuild(store: WarehouseStore | Any, *, target_version: str) -> dict[str, Any]:
    """Return a zero-write summary of retained rows eligible for isolated recomputation."""
    store = _as_store(store)
    target_version = _validate_version(target_version)
    exposures, tool_events = _read_sources(store)
    snapshots, _, _ = _recompute(exposures, tool_events)
    source_versions: dict[str, int] = {}
    for row in exposures:
        version = str(row.get("attribution_version") or "legacy_unknown")
        source_versions[version] = source_versions.get(version, 0) + 1
    unverified = sum(row["verification_reason"] == "legacy_unverified" for row in snapshots)
    ambiguous = sum(row["verification_reason"] == "ambiguous_target" for row in snapshots)
    existing = None
    if _has_rebuild_tables(store):
        existing = store.get_attribution_rebuild_run(target_version=target_version)
    return {
        "target_version": target_version,
        "exposure_count": len(exposures),
        "legacy_unverified_count": unverified,
        "ambiguous_count": ambiguous,
        "source_versions": dict(sorted(source_versions.items())),
        "existing_run_id": None if existing is None else existing["run_id"],
        "writes_performed": False,
        "production_rescan": False,
    }


def _source_version(exposures: Sequence[Mapping[str, Any]]) -> str:
    versions = sorted({str(row.get("attribution_version") or "legacy_unknown") for row in exposures})
    if not versions:
        return "legacy_unknown"
    if len(versions) == 1:
        return versions[0]
    return "mixed"


def _canonical_artifact_key(
    skill_slug: str,
    artifact_path: Any,
) -> tuple[str, str] | None:
    if not isinstance(artifact_path, str) or not artifact_path.strip():
        return None
    path = artifact_path.strip().replace("\\", "/")
    path = re.sub(r"^(?:\./)+", "", path)
    embedded_skill_path = re.search(r"(?:^|/)skills/([^/]+)/(.+)$", path)
    if embedded_skill_path is not None:
        if embedded_skill_path.group(1) != skill_slug:
            return None
        path = embedded_skill_path.group(2)
    elif path.startswith("/"):
        return None
    path = path.strip("/")
    if not path or any(part in {"", ".", ".."} for part in path.split("/")):
        return None
    return skill_slug, path


def _call_id_aliases(call_id: str) -> set[str]:
    aliases = {call_id}
    encoded = call_id
    if encoded.startswith("xscope:"):
        _, _, encoded = encoded.partition(":")
        _, _, encoded = encoded.partition(":")
    if encoded.startswith("raw:"):
        encoded = encoded[4:]
    elif encoded.startswith("gen:"):
        encoded = encoded[4:]
    framed = re.match(r"^\d+:([^:]+):(\d+):(.*)$", encoded)
    if framed is not None:
        scope_length = int(framed.group(2))
        scoped_payload = framed.group(3)
        if len(scoped_payload) > scope_length and scoped_payload[scope_length] == ":":
            aliases.add(scoped_payload[scope_length + 1 :])
    return aliases


def _recompute(
    exposures: Sequence[dict[str, Any]],
    tool_events: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    candidate_counts: dict[tuple[int, str, str], int] = defaultdict(int)
    target_exposures: dict[tuple[int, str, str], list[dict[str, Any]]] = defaultdict(list)
    candidates_by_owner: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in exposures:
        artifact_key = _canonical_artifact_key(
            str(row.get("skill_slug") or ""), row.get("artifact_rel_path")
        )
        if (
            row.get("exposure_evidence_kind") in _EXECUTION_EVIDENCE
            and _valid_provenance(row)
            and artifact_key is not None
        ):
            key = (int(row["session_sk"]), artifact_key[0], artifact_key[1])
            candidate_counts[key] += 1
            target_exposures[key].append(row)
            candidates_by_owner[(key[0], key[1])].append(row)

    failed_by_exposure: dict[int, set[str]] = defaultdict(set)
    owners_by_call: dict[tuple[int, str], set[int]] = defaultdict(set)
    exposure_by_id = {
        int(row["skill_exposure_sk"]): row
        for row in exposures
        if type(row.get("skill_exposure_sk")) is int
    }

    def valid_event(event: Mapping[str, Any]) -> bool:
        return (
            event.get("attribution_relation") in _TRUSTED_RELATIONS
            and bool(event.get("attributed_skill_slug"))
            and isinstance(event.get("tool_call_natural_id"), str)
            and bool(str(event.get("tool_call_natural_id")).strip())
            and bool(str(event.get("attribution_version") or "").strip())
            and str(event.get("attribution_version")) != "legacy_unknown"
            and _valid_provenance(event)
        )

    def direct_owner(event: Mapping[str, Any]) -> dict[str, Any] | None:
        slug = str(event.get("attributed_skill_slug") or "")
        artifact_key = _canonical_artifact_key(slug, event.get("target_artifact"))
        if artifact_key is not None:
            key = (int(event["session_sk"]), artifact_key[0], artifact_key[1])
            if candidate_counts.get(key) == 1:
                return target_exposures[key][0]
        if event.get("attribution_relation") != "owned_chain":
            return None
        scope = str(event.get("execution_scope") or "").replace("\\", "/")
        match = re.search(
            r"(?:^|[:/=])skills?[:/=]([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})(?:$|[/#])",
            scope,
        )
        if match is None or match.group(1) != slug:
            return None
        candidates = [
            row
            for row in candidates_by_owner.get((int(event["session_sk"]), slug), ())
            if candidate_counts[
                (
                    int(row["session_sk"]),
                    slug,
                    _canonical_artifact_key(slug, row.get("artifact_rel_path"))[1],
                )
            ] == 1
        ]
        return candidates[0] if len(candidates) == 1 else None

    for event in tool_events:
        if not valid_event(event):
            continue
        if event.get("attribution_relation") == "parent_child_task":
            continue
        target = direct_owner(event)
        if target is None:
            continue
        session_id = int(event["session_sk"])
        call_id = str(event["tool_call_natural_id"])
        for alias in _call_id_aliases(call_id):
            owners_by_call[(session_id, alias)].add(int(target["skill_exposure_sk"]))
        if bool(event.get("is_error")):
            failed_by_exposure[int(target["skill_exposure_sk"])].add(call_id)

    children_by_parent: dict[tuple[int, str], list[Mapping[str, Any]]] = defaultdict(list)
    for event in tool_events:
        parent_id = event.get("parent_call_id")
        if (
            valid_event(event)
            and event.get("attribution_relation") == "parent_child_task"
            and isinstance(parent_id, str)
            and parent_id.strip()
        ):
            children_by_parent[(int(event["session_sk"]), parent_id)].append(event)

    pending_parents = list(owners_by_call)
    visited_parents: set[tuple[int, str]] = set()
    while pending_parents:
        parent_key = pending_parents.pop()
        if parent_key in visited_parents:
            continue
        visited_parents.add(parent_key)
        parent_owners = owners_by_call.get(parent_key, set())
        for event in children_by_parent.get(parent_key, ()):
            slug = str(event.get("attributed_skill_slug") or "")
            owner_candidates = {
                exposure_sk
                for exposure_sk in parent_owners
                if str(exposure_by_id.get(exposure_sk, {}).get("skill_slug") or "") == slug
            }
            if len(owner_candidates) != 1:
                continue
            target_sk = next(iter(owner_candidates))
            call_id = str(event["tool_call_natural_id"])
            if bool(event.get("is_error")):
                failed_by_exposure[target_sk].add(call_id)
            for alias in _call_id_aliases(call_id):
                child_key = (int(event["session_sk"]), alias)
                if target_sk not in owners_by_call[child_key]:
                    owners_by_call[child_key].add(target_sk)
                    pending_parents.append(child_key)

    snapshots: list[dict[str, Any]] = []
    lineage: list[dict[str, Any]] = []
    for row in exposures:
        evidence_kind = str(row["exposure_evidence_kind"])
        artifact_key = _canonical_artifact_key(
            str(row.get("skill_slug") or ""), row.get("artifact_rel_path")
        )
        target_key = (
            int(row["session_sk"]),
            artifact_key[0] if artifact_key is not None else str(row["skill_slug"]),
            artifact_key[1] if artifact_key is not None else "",
        )
        complete = (
            evidence_kind in _EXECUTION_EVIDENCE
            and _valid_provenance(row)
            and bool(target_key[2])
        )
        ambiguous = complete and candidate_counts.get(target_key, 0) > 1
        if complete and not ambiguous:
            status = "verified"
            reason = None
            execution_count = 1
            failed_calls = failed_by_exposure.get(int(row["skill_exposure_sk"]), set())
            failed_count = int(bool(failed_calls))
            error_count = len(failed_calls)
        else:
            status = "unknown"
            reason = "ambiguous_target" if ambiguous else "legacy_unverified"
            execution_count = 0
            failed_count = 0
            error_count = 0
        snapshot = {
            "skill_exposure_sk": int(row["skill_exposure_sk"]),
            "source_attribution_version": str(row.get("attribution_version") or "legacy_unknown"),
            "exposure_evidence_kind": evidence_kind,
            "attribution_status": status,
            "verification_reason": reason,
            "verified_execution_count": execution_count,
            "failed_execution_count": failed_count,
            "unconfirmed_error_count": 0,
            "error_count": error_count,
        }
        snapshots.append(snapshot)
        lineage.append(
            {
                "skill_exposure_sk": snapshot["skill_exposure_sk"],
                "legacy_attribution_version": snapshot["source_attribution_version"],
                "attribution_status": status,
                "verification_reason": reason,
            }
        )

    snapshot_by_id = {row["skill_exposure_sk"]: row for row in snapshots}
    dws: dict[tuple[Any, ...], dict[str, Any]] = {}
    session_sets: dict[tuple[Any, ...], set[int]] = defaultdict(set)
    for row in exposures:
        if row.get("skill_version_sk") is None:
            continue
        key = (
            str(row["event_date_cst"]),
            str(row["device_id"]),
            int(row["skill_version_sk"]),
            int(row["model_harness_sk"]),
            str(row["privacy_tier"]),
            str(row["scope_id"]),
        )
        aggregate = dws.setdefault(
            key,
            {
                "event_date_cst": key[0],
                "device_id": key[1],
                "skill_version_sk": key[2],
                "model_harness_sk": key[3],
                "privacy_tier": key[4],
                "scope_id": key[5],
                "exposure_count": 0,
                "skill_md_exposure_count": 0,
                "reference_exposure_count": 0,
                "script_exposure_count": 0,
                "verified_execution_count": 0,
                "failed_execution_count": 0,
                "text_mention_count": 0,
                "doc_read_count": 0,
                "unconfirmed_error_count": 0,
                "error_count": 0,
                "session_count": 0,
                "edit_churn_lines_sum": 0,
                "token_sum": 0,
            },
        )
        stats = snapshot_by_id[int(row["skill_exposure_sk"])]
        aggregate["exposure_count"] += 1
        aggregate["skill_md_exposure_count"] += int(row.get("exposure_kind") == "skill_md")
        aggregate["reference_exposure_count"] += int(row.get("exposure_kind") == "reference")
        aggregate["script_exposure_count"] += int(row.get("exposure_kind") == "script")
        aggregate["verified_execution_count"] += stats["verified_execution_count"]
        aggregate["failed_execution_count"] += stats["failed_execution_count"]
        aggregate["text_mention_count"] += int(row["exposure_evidence_kind"] == "text_mention")
        aggregate["doc_read_count"] += int(row["exposure_evidence_kind"] == "doc_read")
        aggregate["unconfirmed_error_count"] += stats["unconfirmed_error_count"]
        aggregate["error_count"] += stats["error_count"]
        aggregate["edit_churn_lines_sum"] += int(row["edit_churn_lines"])
        aggregate["token_sum"] += int(row["exposure_tokens"])
        session_sets[key].add(int(row["session_sk"]))
    for key, aggregate in dws.items():
        aggregate["session_count"] = len(session_sets[key])
    return snapshots, [dws[key] for key in sorted(dws)], lineage


def _content_digest(
    snapshots: Sequence[Mapping[str, Any]], dws_rows: Sequence[Mapping[str, Any]]
) -> str:
    content = {
        "snapshots": [
            {field: row[field] for field in _SNAPSHOT_FIELDS}
            for row in snapshots
        ],
        "dws_rows": [
            {field: row[field] for field in _DWS_FIELDS}
            for row in dws_rows
        ],
    }
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _build_summary(
    *,
    run_id: str,
    target_version: str,
    source_version: str,
    snapshots: Sequence[Mapping[str, Any]],
    dws_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "target_version": target_version,
        "source_attribution_version": source_version,
        "status": "verified",
        "exposure_count": len(snapshots),
        "verified_count": sum(row["attribution_status"] == "verified" for row in snapshots),
        "legacy_unverified_count": sum(
            row["verification_reason"] == "legacy_unverified" for row in snapshots
        ),
        "ambiguous_count": sum(
            row["verification_reason"] == "ambiguous_target" for row in snapshots
        ),
        "failed_execution_count": sum(int(row["failed_execution_count"]) for row in snapshots),
        "unconfirmed_error_count": sum(
            int(row["unconfirmed_error_count"]) for row in snapshots
        ),
        "dws_row_count": len(dws_rows),
        "dws_error_count": sum(int(row["error_count"]) for row in dws_rows),
        "content_sha256": _content_digest(snapshots, dws_rows),
    }


def execute_isolated_rebuild(
    store: WarehouseStore | Any,
    *,
    target_version: str,
    run_id: str,
    now_utc_ms: int | None = None,
) -> dict[str, Any]:
    """Recompute retained evidence into additive, versioned snapshots without rewriting facts."""
    store = _as_store(store)
    target_version = _validate_version(target_version)
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    run_id = run_id.strip()
    created_at = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
    if type(created_at) is not int or created_at < 0:
        raise ValueError("now_utc_ms must be a non-negative integer")
    if not _has_rebuild_tables(store):
        raise RuntimeError("warehouse schema does not include additive attribution rebuild tables")

    existing = store.get_attribution_rebuild_run(target_version=target_version)
    if existing is not None:
        return verify_rebuild(store, run_id=str(existing["run_id"]))
    existing_run = store.get_attribution_rebuild_run(run_id=run_id)
    if existing_run is not None:
        if existing_run["target_attribution_version"] != target_version:
            raise ValueError(f"run_id {run_id!r} is already used by another attribution version")
        return verify_rebuild(store, run_id=run_id)

    exposures, tool_events = _read_sources(store)
    snapshots, dws_rows, lineage = _recompute(exposures, tool_events)
    summary = _build_summary(
        run_id=run_id,
        target_version=target_version,
        source_version=_source_version(exposures),
        snapshots=snapshots,
        dws_rows=dws_rows,
    )
    summary["plan"] = {
        "source_rows_read": len(exposures) + len(tool_events),
        "production_rescan": False,
    }
    # Keep the digest summary stable and minimal; source-read diagnostics do not affect its proof.
    content_sha256 = summary["content_sha256"]
    with store.transaction() as conn:
        existing = conn.execute(
            """
            SELECT run_id, target_attribution_version, summary_json
            FROM rsi_attribution_rebuild_run
            WHERE target_attribution_version = ? OR run_id = ?
            """,
            (target_version, run_id),
        ).fetchone()
        if existing is not None:
            if existing["target_attribution_version"] != target_version:
                raise ValueError(f"run_id {run_id!r} is already used by another attribution version")
            return json.loads(str(existing["summary_json"]))
        conn.execute(
            """
            INSERT INTO rsi_attribution_rebuild_run (
                run_id, target_attribution_version, source_attribution_version, status,
                exposure_count, verified_count, legacy_unverified_count,
                ambiguous_count, failed_execution_count, unconfirmed_error_count, dws_row_count,
                dws_error_count, content_sha256, summary_json, created_at_utc_ms
            ) VALUES (?, ?, ?, 'verified', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                target_version,
                summary["source_attribution_version"],
                summary["exposure_count"],
                summary["verified_count"],
                summary["legacy_unverified_count"],
                summary["ambiguous_count"],
                summary["failed_execution_count"],
                summary["unconfirmed_error_count"],
                summary["dws_row_count"],
                summary["dws_error_count"],
                content_sha256,
                json.dumps(summary, sort_keys=True, separators=(",", ":")),
                created_at,
            ),
        )
        conn.executemany(
            """
            INSERT INTO rsi_attribution_rebuild_snapshot (
                target_attribution_version, skill_exposure_sk,
                source_attribution_version, exposure_evidence_kind,
                attribution_status, verification_reason, verified_execution_count,
                failed_execution_count, unconfirmed_error_count, error_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    target_version,
                    row["skill_exposure_sk"],
                    row["source_attribution_version"],
                    row["exposure_evidence_kind"],
                    row["attribution_status"],
                    row["verification_reason"],
                    row["verified_execution_count"],
                    row["failed_execution_count"],
                    row["unconfirmed_error_count"],
                    row["error_count"],
                )
                for row in snapshots
            ],
        )
        conn.executemany(
            """
            INSERT INTO rsi_attribution_rebuild_dws_snapshot (
                target_attribution_version, event_date_cst, device_id,
                skill_version_sk, model_harness_sk, privacy_tier, scope_id,
                exposure_count, skill_md_exposure_count, reference_exposure_count,
                script_exposure_count, verified_execution_count, failed_execution_count,
                text_mention_count, doc_read_count, unconfirmed_error_count,
                error_count, session_count, edit_churn_lines_sum, token_sum
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    target_version,
                    row["event_date_cst"],
                    row["device_id"],
                    row["skill_version_sk"],
                    row["model_harness_sk"],
                    row["privacy_tier"],
                    row["scope_id"],
                    row["exposure_count"],
                    row["skill_md_exposure_count"],
                    row["reference_exposure_count"],
                    row["script_exposure_count"],
                    row["verified_execution_count"],
                    row["failed_execution_count"],
                    row["text_mention_count"],
                    row["doc_read_count"],
                    row["unconfirmed_error_count"],
                    row["error_count"],
                    row["session_count"],
                    row["edit_churn_lines_sum"],
                    row["token_sum"],
                )
                for row in dws_rows
            ],
        )
        conn.executemany(
            """
            INSERT INTO rsi_attribution_rebuild_lineage (
                run_id, target_attribution_version, skill_exposure_sk,
                legacy_attribution_version, rebuilt_attribution_version,
                attribution_status, verification_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    target_version,
                    row["skill_exposure_sk"],
                    row["legacy_attribution_version"],
                    target_version,
                    row["attribution_status"],
                    row["verification_reason"],
                )
                for row in lineage
            ],
        )
    return summary


def verify_rebuild(store: WarehouseStore | Any, *, run_id: str) -> dict[str, Any]:
    """Verify persisted snapshot counts and digest without modifying the database."""
    store = _as_store(store)
    run = store.get_attribution_rebuild_run(run_id=run_id)
    if run is None:
        raise ValueError(f"attribution rebuild run not found: {run_id}")
    rows = store.get_attribution_rebuild_rows(str(run["target_attribution_version"]))
    snapshots = rows["snapshots"]
    dws_rows = rows["dws_rows"]
    expected = json.loads(str(run["summary_json"]))
    actual_digest = _content_digest(snapshots, dws_rows)
    if actual_digest != str(run["content_sha256"]):
        raise RuntimeError("attribution rebuild content digest verification failed")
    checks = {
        "exposure_count": len(snapshots),
        "verified_count": sum(row["attribution_status"] == "verified" for row in snapshots),
        "legacy_unverified_count": sum(
            row["verification_reason"] == "legacy_unverified" for row in snapshots
        ),
        "ambiguous_count": sum(
            row["verification_reason"] == "ambiguous_target" for row in snapshots
        ),
        "failed_execution_count": sum(int(row["failed_execution_count"]) for row in snapshots),
        "unconfirmed_error_count": sum(int(row["unconfirmed_error_count"]) for row in snapshots),
        "dws_row_count": len(dws_rows),
        "dws_error_count": sum(int(row["error_count"]) for row in dws_rows),
    }
    for key, value in checks.items():
        if value != int(run[key]) or value != int(expected[key]):
            raise RuntimeError(f"attribution rebuild {key} verification failed")
    if actual_digest != expected["content_sha256"]:
        raise RuntimeError("attribution rebuild summary digest verification failed")
    return expected


def activate_attribution_version(
    store: WarehouseStore | Any,
    *,
    target_version: str,
    run_id: str,
    now_utc_ms: int | None = None,
) -> dict[str, Any]:
    """Make a verified isolated attribution version active for trusted downstream use."""
    store = _as_store(store)
    target_version = _validate_version(target_version)
    summary = verify_rebuild(store, run_id=run_id)
    if summary["target_version"] != target_version:
        raise ValueError("run_id does not match target_version")
    activated_at = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
    if type(activated_at) is not int or activated_at < 0:
        raise ValueError("now_utc_ms must be a non-negative integer")
    with store.transaction() as conn:
        active = conn.execute(
            """
            SELECT active_attribution_version, active_run_id
            FROM rsi_attribution_active_version WHERE singleton_id = 1
            """
        ).fetchone()
        if (
            active is not None
            and active["active_attribution_version"] == target_version
            and active["active_run_id"] == run_id
        ):
            return dict(active)
        prior_activation = conn.execute(
            "SELECT 1 FROM rsi_attribution_activation_history WHERE action = 'activate' AND run_id = ?",
            (run_id,),
        ).fetchone()
        if prior_activation is not None:
            raise ValueError("a rolled-back attribution version cannot be reactivated")
        previous_version = active["active_attribution_version"] if active is not None else None
        previous_run_id = active["active_run_id"] if active is not None else None
        conn.execute(
            """
            INSERT INTO rsi_attribution_activation_history (
                action, run_id, attribution_version, previous_attribution_version,
                previous_run_id, occurred_at_utc_ms
            ) VALUES ('activate', ?, ?, ?, ?, ?)
            """,
            (run_id, target_version, previous_version, previous_run_id, activated_at),
        )
        conn.execute(
            """
            UPDATE rsi_attribution_active_version
            SET active_attribution_version = ?, active_run_id = ?
            WHERE singleton_id = 1
            """,
            (target_version, run_id),
        )
    return {
        "active_attribution_version": target_version,
        "active_run_id": run_id,
    }


def rollback_attribution_version(
    store: WarehouseStore | Any,
    *,
    run_id: str,
    now_utc_ms: int | None = None,
) -> dict[str, Any]:
    """Restore the exact prior active-version pointer while retaining all rebuild evidence."""
    store = _as_store(store)
    rolled_back_at = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
    if type(rolled_back_at) is not int or rolled_back_at < 0:
        raise ValueError("now_utc_ms must be a non-negative integer")
    with store.transaction() as conn:
        latest = conn.execute(
            """
            SELECT action, attribution_version, previous_attribution_version, previous_run_id
            FROM rsi_attribution_activation_history
            WHERE run_id = ?
            ORDER BY activation_sk DESC LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if latest is None:
            raise ValueError(f"attribution rebuild {run_id!r} has not been activated")
        active = conn.execute(
            """
            SELECT active_attribution_version, active_run_id
            FROM rsi_attribution_active_version WHERE singleton_id = 1
            """
        ).fetchone()
        if str(latest["action"]) == "rollback":
            return dict(active) if active is not None else {
                "active_attribution_version": None,
                "active_run_id": None,
            }
        if active is None or active["active_run_id"] != run_id:
            raise ValueError("only the currently active attribution version can be rolled back")
        conn.execute(
            """
            INSERT INTO rsi_attribution_activation_history (
                action, run_id, attribution_version, previous_attribution_version,
                previous_run_id, occurred_at_utc_ms
            ) VALUES ('rollback', ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                latest["attribution_version"],
                active["active_attribution_version"],
                active["active_run_id"],
                rolled_back_at,
            ),
        )
        conn.execute(
            """
            UPDATE rsi_attribution_active_version
            SET active_attribution_version = ?, active_run_id = ?
            WHERE singleton_id = 1
            """,
            (latest["previous_attribution_version"], latest["previous_run_id"]),
        )
    return {
        "active_attribution_version": latest["previous_attribution_version"],
        "active_run_id": latest["previous_run_id"],
    }


def is_attribution_trusted_for_auto_heal(
    store: WarehouseStore | Any, *, target_version: str | None = None
) -> bool:
    """Fail closed unless a verified rebuild is the currently active attribution version."""
    store = _as_store(store)
    active = store.get_active_attribution_version()
    if active is None or not active.get("active_run_id") or not active.get("active_attribution_version"):
        return False
    if target_version is not None and active["active_attribution_version"] != target_version:
        return False
    try:
        summary = verify_rebuild(store, run_id=str(active["active_run_id"]))
    except (RuntimeError, ValueError, sqlite3.Error):
        return False
    return (
        summary["target_version"] == active["active_attribution_version"]
        and summary["status"] == "verified"
    )


def trusted_attribution_version(store: WarehouseStore | Any) -> str | None:
    """Return only the active verified version suitable for downstream version filters."""
    store = _as_store(store)
    if not is_attribution_trusted_for_auto_heal(store):
        return None
    active = store.get_active_attribution_version()
    return None if active is None else str(active["active_attribution_version"])


def get_trusted_attribution_dws(
    store: WarehouseStore | Any,
    *,
    filters: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """Read only the active verified version's DWS snapshot; None means fail-closed."""
    store = _as_store(store)
    version = trusted_attribution_version(store)
    if version is None:
        return None
    allowed_filters = {
        "event_date_cst",
        "device_id",
        "skill_version_sk",
        "model_harness_sk",
        "privacy_tier",
        "scope_id",
    }
    filters = {} if filters is None else dict(filters)
    unknown = set(filters) - allowed_filters
    if unknown:
        raise ValueError(f"unsupported attribution DWS filters: {sorted(unknown)}")
    clauses = ["target_attribution_version = ?"]
    params: list[Any] = [version]
    for column, value in sorted(filters.items()):
        clauses.append(f"{column} = ?")
        params.append(value)
    _, rows = store.query_readonly(
        "SELECT * FROM rsi_attribution_rebuild_dws_snapshot WHERE "
        + " AND ".join(clauses)
        + " ORDER BY event_date_cst, device_id, skill_version_sk, model_harness_sk",
        params,
    )
    return rows
