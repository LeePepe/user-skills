"""Deterministic, zero-token RSI v2 runtime runner."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Iterator, Mapping

from rsi_control.host_manifest import (
    HostRuntimeManifest,
    SOURCE_KINDS,
    bootstrap_host_manifest,
    load_host_manifest,
)
from rsi_control.evidence_models import EvidenceRef
from rsi_control.privacy_guard import PrivacyGuard, ResolvedEvidenceSlice
from rsi_evolution.cycles import build_cycle_plan, source_coverage_diagnostics
from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter, is_workflow_incident_candidate
from rsi_evolution.evidence_bridge import EvidenceBridge
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import AtomicFlockFileStoreAdapter, SQLiteStateStoreAdapter
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors import COLLECTOR_REGISTRY
from rsi_warehouse.collectors.base import (
    IngestWatermarkRecord,
    SourceGenerationRecord,
    build_logical_source_key,
    canonical_sqlite_json_bytes,
    open_readonly_sqlite,
)


_MODES = frozenset({"fast-heal", "daily", "weekly", "monthly"})
_CANDIDATE_ADMISSION_SCORER = {
    "name": "candidate-admission-deterministic",
    "scopeMode": "task",
    "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
    "passingScore": 0.8,
    "x-rules": [{"kind": "minLength", "field": "userIntent", "value": 8}],
}


def _now_ms() -> int:
    return int(time.time_ns() // 1_000_000)


def _safe_error(exc: BaseException) -> str:
    """Return a stable, redacted error code; paths and source text never enter output."""
    mapping = {
        FileNotFoundError: "source_missing",
        PermissionError: "source_permission_denied",
        sqlite3.DatabaseError: "source_database_error",
        ValueError: "invalid_configuration",
    }
    for error_type, code in mapping.items():
        if isinstance(exc, error_type):
            return code
    return type(exc).__name__


def _json_line(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    body = (_json_line(payload) + "\n").encode("utf-8")
    AtomicFlockFileStoreAdapter.atomic_write_bytes(path, body, mode=0o600)


@contextmanager
def _execution_lease(state_root: Path) -> Iterator[bool]:
    """Hold a non-blocking host-wide POSIX lease for the complete run."""
    state_root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(state_root, 0o700)
    lock_path = state_root / "runner.lock"
    if lock_path.is_symlink():
        raise ValueError("unsafe runner lease path")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _manifest_summary(manifest: HostRuntimeManifest, *, db_exists: bool) -> dict[str, Any]:
    return {
        "schema_version": manifest.schema_version,
        "host_role": manifest.host_role,
        "device_id": manifest.device_id,
        "warehouse_identity_sha256": manifest.warehouse_identity_sha256,
        "warehouse_exists": db_exists,
        "source_kinds": list(SOURCE_KINDS),
    }


def _known_public_skills(runtime_root: Path) -> frozenset[str]:
    skills: set[str] = set()
    root = runtime_root / "skills"
    if not root.is_dir():
        return frozenset()
    for skill_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            continue
        skill_file = skill_dir / "SKILL.md"
        if skill_file.is_file() and not skill_file.is_symlink():
            try:
                skill_file.read_bytes()
            except OSError:
                continue
            skills.add(skill_dir.name)
    return frozenset(skills)


def _sync_public_skill_versions(manifest: HostRuntimeManifest, wh: RSIWarehouse, now_ms: int) -> None:
    root = manifest.runtime_root / "skills"
    if not root.is_dir():
        return
    for skill_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if not skill_dir.is_dir() or skill_dir.is_symlink():
            continue
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file() or skill_file.is_symlink():
            continue
        try:
            digest = hashlib.sha256(skill_file.read_bytes()).hexdigest()
        except OSError:
            continue
        _, current_rows = wh.store.query_readonly(
            """SELECT skill_version_sk FROM dim_skill_version
               WHERE skill_slug = ? AND privacy_tier = 'public'
                 AND scope_id = 'global_public' AND is_current = 1""",
            (skill_dir.name,),
        )
        # The first observed public version is the baseline for historical raw
        # sessions; later content changes become ordinary SCD2 transitions.
        valid_from = now_ms if current_rows else 0
        wh.store.upsert_skill_version_scd2(
            skill_dir.name,
            "public",
            "global_public",
            digest,
            valid_from,
            now_utc_ms=now_ms,
        )


def _today_cst(now_ms: int) -> str:
    return datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc).astimezone(
        timezone(timedelta(hours=8))
    ).strftime("%Y-%m-%d")


_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


def _is_self_origin_jsonl(path: Path, markers: tuple[str, ...]) -> bool:
    """Check only bounded session headers and the first user prompt, never tool output."""
    if not markers:
        return False
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream):
                if line_number >= 5:
                    break
                try:
                    payload = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, Mapping):
                    continue
                metadata_values: list[str] = []
                for key in ("title", "session_title", "cwd", "working_dir"):
                    value = payload.get(key)
                    if isinstance(value, str):
                        metadata_values.append(value)
                    for container_name in ("metadata", "data"):
                        container = payload.get(container_name)
                        if isinstance(container, Mapping) and isinstance(container.get(key), str):
                            metadata_values.append(str(container[key]))
                if any(marker in value for marker in markers for value in metadata_values):
                    return True

                event_type = str(payload.get("type") or payload.get("event") or "").lower()
                role = str(payload.get("role") or "").lower()
                nested_message = payload.get("message")
                if isinstance(nested_message, Mapping):
                    role = role or str(nested_message.get("role") or "").lower()
                is_user = role == "user" or event_type in {"user", "user.message", "user_message"}
                if not is_user:
                    continue
                prompt_values: list[str] = []
                for container in (payload, payload.get("data"), nested_message):
                    if not isinstance(container, Mapping):
                        continue
                    for key in ("prompt", "content", "text"):
                        value = container.get(key)
                        if isinstance(value, str):
                            prompt_values.append(value)
                        elif isinstance(value, list):
                            for item in value:
                                if isinstance(item, Mapping) and item.get("type") in {None, "text"}:
                                    text = item.get("text")
                                    if isinstance(text, str):
                                        prompt_values.append(text)
                return any(marker in value for marker in markers for value in prompt_values)
    except (OSError, UnicodeError):
        return False
    return False


def _under_named_directory(path: Path, directory_name: str) -> bool:
    try:
        return directory_name in path.resolve().parts
    except OSError:
        return True


def _is_cindy_sqlite_name(name: str) -> bool:
    lowered = name.lower()
    return (lowered.startswith("cindy-") and lowered.endswith(".db")) or (
        lowered.startswith("cindy") and lowered.endswith((".sqlite", ".sqlite3"))
    )


def _file_allowed(kind: str, path: Path, explicit_file: bool) -> bool:
    name = path.name
    lowered = name.lower()
    if name.startswith(".bak") or ".bak" in lowered or lowered.endswith(("~", "-wal", "-shm")):
        return False
    suffix = path.suffix.lower()
    if kind == "cindy_session":
        if _under_named_directory(path, "pi-agent-home") or _under_named_directory(path, "Falcon"):
            return False
        if suffix in _SQLITE_SUFFIXES:
            return _is_cindy_sqlite_name(name)
        return suffix == ".jsonl"
    if kind == "copilot_cli_session":
        return suffix in _SQLITE_SUFFIXES or suffix == ".jsonl"
    if kind == "falcon_jev":
        return suffix in _SQLITE_SUFFIXES
    if kind == "info_flow_event":
        return suffix == ".jsonl" or name == "ledger.md"
    return suffix == ".jsonl"


def _under_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _iter_copilot_session_candidates(root: Path) -> list[tuple[int, Path]]:
    entries: list[tuple[int, Path]] = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                try:
                    if entry.is_file(follow_symlinks=False):
                        entries.append((entry.stat(follow_symlinks=False).st_mtime_ns, Path(entry.path)))
                    elif entry.is_dir(follow_symlinks=False):
                        events = Path(entry.path) / "events.jsonl"
                        try:
                            st = os.lstat(events)
                            if not os.path.islink(events):
                                entries.append((st.st_mtime_ns, events))
                                continue
                        except OSError:
                            pass
                        with os.scandir(entry.path) as sub_it:
                            for sub in sub_it:
                                if sub.is_file(follow_symlinks=False):
                                    entries.append((sub.stat(follow_symlinks=False).st_mtime_ns, Path(sub.path)))
                except OSError:
                    continue
    except OSError:
        return []
    return entries


def _resolve_source_files(kind: str, configured_paths: list[str], markers: tuple[str, ...], limit: int) -> list[Path]:
    max_limit = max(0, limit)
    if max_limit == 0:
        return []
    raw_candidates: list[tuple[int, Path, Path, bool]] = []
    for raw_root in configured_paths:
        root = Path(raw_root).expanduser()
        if root.is_symlink() or not root.exists():
            continue
        try:
            if root.is_file():
                containment_root = root.parent.resolve()
                raw_candidates.append((root.stat().st_mtime_ns, root, containment_root, True))
            elif root.is_dir():
                containment_root = root.resolve()
                if kind == "cindy_session":
                    for directory, dirs, names in os.walk(root, followlinks=False):
                        dirs[:] = [
                            name for name in dirs
                            if name.lower() not in {"pi-agent-home", "falcon", "backup", "backups"}
                            and ".bak" not in name.lower()
                            and not name.lower().startswith(("backup-", "backup_", ".backup"))
                            and not (Path(directory) / name).is_symlink()
                        ]
                        for name in names:
                            p = Path(directory) / name
                            if p.is_symlink() or not _file_allowed(kind, p, False):
                                continue
                            try:
                                raw_candidates.append((p.stat().st_mtime_ns, p, containment_root, False))
                            except OSError:
                                continue
                elif kind == "copilot_cli_session":
                    for mtime_ns, p in _iter_copilot_session_candidates(root):
                        raw_candidates.append((mtime_ns, p, containment_root, False))
                else:
                    for p in root.rglob("*"):
                        if p.is_file():
                            try:
                                raw_candidates.append((p.stat().st_mtime_ns, p, containment_root, False))
                            except OSError:
                                continue
        except OSError:
            continue

    # Sort newest-first BEFORE calling resolve() and bounded header self-origin checks,
    # stopping once `max_limit` valid files are selected (avoids opening thousands of old files).
    raw_candidates.sort(key=lambda item: (-item[0], item[1].as_posix()))
    selected: list[Path] = []
    seen: set[str] = set()
    for _, candidate, containment_root, explicit_file in raw_candidates:
        if len(selected) >= max_limit:
            break
        if not _file_allowed(kind, candidate, explicit_file):
            continue
        try:
            resolved = candidate.resolve(strict=True)
            resolved_str = str(resolved)
            if resolved_str in seen or not resolved.is_file() or not _under_root(resolved, containment_root):
                continue
            # Shared SQLite databases may contain multiple sessions. Their bytes
            # are never scanned for self-origin markers; JSONL gets only its
            # bounded header/first-user-prompt check.
            if resolved.suffix.lower() == ".jsonl" and _is_self_origin_jsonl(resolved, markers):
                continue
            seen.add(resolved_str)
            selected.append(resolved)
        except (OSError, UnicodeError):
            continue
    return selected


def _previous_records(store: Any, device_id: str, kind: str, natural_key: str) -> tuple[SourceGenerationRecord | None, IngestWatermarkRecord | None]:
    _, generation_rows = store.query_readonly(
        """
        SELECT g.* FROM ods_source_generation AS g
        WHERE g.device_id = ? AND g.source_kind = ? AND g.source_natural_key = ?
        ORDER BY g.generation_id DESC LIMIT 1
        """,
        (device_id, kind, natural_key),
    )
    _, watermark_rows = store.query_readonly(
        """
        SELECT * FROM ods_ingest_watermark
        WHERE device_id = ? AND source_kind = ? AND source_natural_key = ?
        LIMIT 1
        """,
        (device_id, kind, natural_key),
    )
    generation: SourceGenerationRecord | None = None
    watermark: IngestWatermarkRecord | None = None
    if generation_rows:
        row = generation_rows[0]
        generation = SourceGenerationRecord(
            device_id=str(row["device_id"]), source_kind=str(row["source_kind"]),
            agent_host=None if row["agent_host"] is None else str(row["agent_host"]),
            source_natural_key=str(row["source_natural_key"]), first_line_sha256=str(row["first_line_sha256"]),
            file_inode_token=str(row["file_inode_token"]), generation_token=str(row["generation_token"]),
            pointer_uri=str(row["pointer_uri"]), last_known_size_bytes=int(row["last_known_size_bytes"]),
            first_seen_utc_ms=int(row["first_seen_utc_ms"]), retention_status=str(row["retention_status"]),
            generation_id=int(row["generation_id"]),
        )
    if watermark_rows:
        row = watermark_rows[0]
        watermark = IngestWatermarkRecord(
            device_id=str(row["device_id"]), source_kind=str(row["source_kind"]),
            source_natural_key=str(row["source_natural_key"]), watermark_byte_offset=int(row["watermark_byte_offset"]),
            consumed_prefix_sha256=None if row["consumed_prefix_sha256"] is None else str(row["consumed_prefix_sha256"]),
            file_mtime_epoch_ms=int(row["file_mtime_epoch_ms"]), collection_status=str(row["collection_status"]),
            updated_at_utc_ms=int(row["updated_at_utc_ms"]), current_generation_id=int(row["current_generation_id"]),
        )
    return generation, watermark


def _collector(
    kind: str,
    known_skills: frozenset[str],
    *,
    trusted_public_repos: frozenset[str],
    trusted_public_scopes: frozenset[str],
    trusted_public_channels: frozenset[str],
) -> Any:
    collector_type = COLLECTOR_REGISTRY[kind]
    if kind == "falcon_jev":
        return collector_type(known_public_skills=known_skills)
    if kind == "info_flow_event":
        return collector_type(
            known_public_skills=known_skills,
            trusted_public_scopes=trusted_public_scopes,
            trusted_public_channels=trusted_public_channels,
        )
    return collector_type(
        known_public_skills=known_skills,
        trusted_public_repos=trusted_public_repos,
        trusted_public_scopes=trusted_public_scopes,
    )


def _record_source_coverage(
    manifest: HostRuntimeManifest,
    wh: RSIWarehouse,
    kind: str,
    status: str,
    files_discovered: int,
    files_processed: int,
    now_ms: int,
    today_cst: str,
) -> None:
    warehouse_status = {
        "enabled": "complete",
        "stale": "stale",
        "error": "partial",
        "partial": "partial",
        "unavailable": "missing",
        "disabled": "missing",
    }.get(status, "missing")
    wh.store.upsert_coverage_daily(
        today_cst,
        manifest.device_id,
        kind,
        "public",
        "global_public",
        warehouse_status,
        files_expected=max(files_discovered, 1 if status != "disabled" else 0),
        files_ingested=files_processed,
        last_ingested_at_utc_ms=now_ms if files_processed else None,
        refreshed_at_utc_ms=now_ms,
    )


def _harvest(manifest: HostRuntimeManifest, wh: RSIWarehouse, max_override: int | None, now_ms: int) -> tuple[dict[str, dict[str, Any]], int]:
    wh.store.upsert_device(manifest.device_id, manifest.host_role, now_utc_ms=now_ms)
    today_cst = _today_cst(now_ms)
    wh.store.set_warehouse_clock(now_ms, today_cst)
    tuning_path = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"
    wh.store.sync_tuning_config(json.loads(tuning_path.read_text(encoding="utf-8")), updated_at_utc_ms=now_ms)
    _sync_public_skill_versions(manifest, wh, now_ms)
    known_skills = _known_public_skills(manifest.runtime_root)
    _, before_exposures = wh.store.query_readonly(
        "SELECT COALESCE(MAX(skill_exposure_sk), 0) AS last_sk FROM fact_skill_exposure"
    )
    last_exposure_sk = int(before_exposures[0]["last_sk"])
    public_repos = frozenset({"user-skills", "rsi-v2-runtime"}) | frozenset(
        alias for alias, repo in manifest.allowed_delivery_repos.items()
        if repo["privacy_tier"] == "public"
    )
    coverage: dict[str, dict[str, Any]] = {}
    new_records_total = 0
    for kind in SOURCE_KINDS:
        cfg = manifest.sources[kind]
        if cfg["enabled"] is not True:
            coverage[kind] = {
                "status": "disabled", "files_discovered": 0, "files_processed": 0,
                "new_records": 0, "sessions_ingested": 0, "exposures_ingested": 0, "errors": [],
                "error_codes": [], "coverage_attention": False,
            }
            _record_source_coverage(manifest, wh, kind, "disabled", 0, 0, now_ms, today_cst)
            continue
        wh.store.register_coverage_expectation(
            "public", "global_public", manifest.device_id, kind,
            "rule_reference" if kind in {"info_flow_event", "falcon_jev"} else "skill_exposure",
            created_at_utc_ms=now_ms,
        )
        limit = int(cfg["max_files_per_run"])
        if max_override is not None:
            limit = min(limit, max_override)
        errors: list[str] = []
        files = _resolve_source_files(kind, list(cfg["paths"]), manifest.excluded_session_markers, limit)
        processed = sessions = exposures = turns = tool_events = new_records = up_to_date = 0
        partial = False
        adapter = _collector(
            kind, known_skills,
            trusted_public_repos=public_repos,
            trusted_public_scopes=frozenset({"global_public"}),
            trusted_public_channels=public_repos,
        )
        pending_outputs = []
        for source_path in files:
            natural_key = build_logical_source_key(kind, source_path)
            try:
                prev_generation, prev_watermark = _previous_records(wh.store, manifest.device_id, kind, natural_key)
                output = adapter.collect(
                    source_path,
                    device_id=manifest.device_id,
                    prev_generation=prev_generation,
                    prev_watermark=prev_watermark,
                    now_utc_ms=now_ms,
                )
                is_sqlite_source = source_path.suffix.lower() in _SQLITE_SUFFIXES
                sqlite_caught_up = (
                    is_sqlite_source
                    and prev_watermark is not None
                    and prev_watermark.consumed_prefix_sha256 is not None
                    and output.watermark.consumed_prefix_sha256 == prev_watermark.consumed_prefix_sha256
                )
                jsonl_caught_up = (
                    not is_sqlite_source
                    and prev_watermark is not None
                    and output.watermark.watermark_byte_offset >= output.generation.last_known_size_bytes
                )
                if (
                    output.watermark.collection_status == "ok"
                    and output.generation.retention_status == "available"
                    and (sqlite_caught_up or jsonl_caught_up)
                ):
                    up_to_date += 1
                output_is_noop = (
                    prev_generation is not None
                    and prev_watermark is not None
                    and not output.sessions
                    and not output.tool_events
                    and not output.skill_exposures
                    and not output.jev_observations
                    and not output.info_flow_events
                    and output.generation.generation_id == prev_generation.generation_id
                    and output.generation.retention_status == prev_generation.retention_status
                    and output.generation.last_known_size_bytes == prev_generation.last_known_size_bytes
                    and output.watermark.collection_status == prev_watermark.collection_status
                    and output.watermark.watermark_byte_offset == prev_watermark.watermark_byte_offset
                    and output.watermark.consumed_prefix_sha256 == prev_watermark.consumed_prefix_sha256
                )
                if not output_is_noop:
                    pending_outputs.append(output)
                partial = partial or output.watermark.collection_status not in {"ok", "rotated"}
                processed += 1
                sessions += len(output.sessions)
                exposures += len(output.skill_exposures)
                turns += sum(session.turn_count for session in output.sessions)
                tool_events += len(output.tool_events)
            except Exception as exc:
                # A single malformed, rotated, or unreadable source never aborts the seven-source run.
                errors.append(_safe_error(exc))
        if pending_outputs:
            try:
                receipt = wh.ingest(pending_outputs)
                new_records += int(receipt.inserted_rows)
            except Exception:
                for item in pending_outputs:
                    try:
                        receipt = wh.ingest([item])
                        new_records += int(receipt.inserted_rows)
                    except Exception as exc:
                        errors.append(_safe_error(exc))
        new_records_total += new_records
        if errors:
            status = "error" if processed else "unavailable"
        elif partial:
            status = "partial"
        elif not files:
            status = "unavailable"
        elif new_records or sessions or exposures or up_to_date == len(files):
            status = "enabled"
        else:
            status = "stale"
        coverage[kind] = {
            "status": status,
            "files_discovered": len(files),
            "files_processed": processed,
            "new_records": new_records,
            "sessions_ingested": sessions,
            "exposures_ingested": exposures,
            "turns_ingested": turns,
            "tool_events_ingested": tool_events,
            "errors": sorted(errors),
            "error_codes": sorted(errors),
            "coverage_attention": bool(
                errors
                or status in {"stale", "partial"}
                or (sessions > 0 and turns == 0 and tool_events == 0)
            ),
        }
        _record_source_coverage(manifest, wh, kind, status, len(files), processed, now_ms, today_cst)
    # Resolve newly observed local exposures, then materialize only touched dates.
    _, observed = wh.store.query_readonly(
        "SELECT DISTINCT skill_slug, privacy_tier, scope_id FROM fact_skill_exposure WHERE skill_version_sk IS NULL AND version_resolution_status = 'unknown_historical'"
    )
    affected_dates: set[str] = set()
    for row in observed:
        slug, tier, scope = str(row.get("skill_slug") or ""), str(row.get("privacy_tier") or ""), str(row.get("scope_id") or "")
        if slug not in known_skills or tier not in {"work", "single_repo"} or not scope:
            continue
        digest = hashlib.sha256(
            (manifest.runtime_root / "skills" / slug / "SKILL.md").read_bytes()
        ).hexdigest()
        _, versions = wh.store.query_readonly(
            """SELECT skill_version_sk FROM dim_skill_version
               WHERE skill_slug = ? AND privacy_tier = ? AND scope_id = ? AND is_current = 1""",
            (slug, tier, scope),
        )
        wh.store.upsert_skill_version_scd2(
            slug, tier, scope, digest, now_ms if versions else 0, now_utc_ms=now_ms,
        )
        affected_dates.update(wh.store.backfill_unknown_skill_exposures(slug, tier, scope))
    _, exposure_rows = wh.store.query_readonly(
        "SELECT DISTINCT event_date_cst FROM fact_skill_exposure WHERE skill_exposure_sk > ?",
        (last_exposure_sk,),
    )
    affected_dates.update(str(row["event_date_cst"]) for row in exposure_rows)
    if affected_dates:
        wh.store.refresh_dws_skill_daily(
            event_dates=sorted(affected_dates), refreshed_at_utc_ms=now_ms,
        )
    return coverage, new_records_total


def _read_handoff_packet(path: Path, status: str) -> tuple[int, Mapping[str, Any]] | None:
    try:
        packet = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(packet, Mapping):
        return None
    as_of_ms, handoff = packet.get("as_of_utc_ms"), packet.get("handoff")
    if (
        type(as_of_ms) is int
        and isinstance(handoff, Mapping)
        and handoff.get("owner_cycle") == "fast_heal"
        and handoff.get("status") == status
    ):
        return as_of_ms, handoff
    return None


def _pending_fast_heal_ids(state_root: Path) -> set[str]:
    packet_dir = state_root / "work-packets"
    preview = _read_handoff_packet(packet_dir / "latest-fast-heal-precheck.json", "preview")
    if preview is None:
        return set()
    preview_ms, preview_handoff = preview
    ids = preview_handoff.get("candidate_ids")
    pending = {item for item in ids if isinstance(item, str)} if isinstance(ids, list) else set()
    if pending:
        formal = _read_handoff_packet(packet_dir / "latest-fast-heal.json", "confirmed")
        if formal is not None and formal[0] > preview_ms:
            confirmed_ids = formal[1].get("claimed_candidate_ids")
            if isinstance(confirmed_ids, list):
                pending.difference_update(item for item in confirmed_ids if isinstance(item, str))
    return pending


def _discover(
    wh: RSIWarehouse,
    *,
    host_role: str,
    state_store: SQLiteStateStoreAdapter,
    max_items: int = 5,
    precheck: bool = False,
    owner_cycle: str | None = None,
    state_root: Path | None = None,
) -> tuple[list[dict[str, Any]], int]:
    owner_cycle = owner_cycle or "fast_heal"
    existing = {candidate.candidate_id: candidate for candidate in state_store.list_candidates()}
    new_candidates = [
        candidate for candidate in FastSQLDiscoveryAdapter(wh).discover(host_role=host_role)
        if candidate.candidate_id not in existing
    ]
    if owner_cycle == "daily":
        pending = _pending_fast_heal_ids(state_root) if state_root is not None else set()
        new_candidates = [
            replace(candidate, owner_cycle="daily")
            if (
                candidate.candidate_id not in pending
                and candidate.owner_cycle == "fast_heal"
                and is_workflow_incident_candidate(candidate)
            )
            else candidate
            for candidate in new_candidates
        ]
    if not precheck:
        machine = EvolutionStateMachine(state_store)
        for candidate in new_candidates:
            if candidate.owner_cycle != owner_cycle:
                continue
            machine.register_discovered(candidate)

    now_ms = _now_ms()
    if precheck:
        current = state_store.preview_pending_candidates(
            owner_cycle=owner_cycle, limit=5000, now_utc_ms=now_ms
        )
        current_ids = {candidate.candidate_id for candidate in current}
        eligible_new = [
            candidate for candidate in new_candidates
            if candidate.owner_cycle == owner_cycle and candidate.candidate_id not in current_ids
        ]
        candidates = tuple(current) + tuple(eligible_new)
        from rsi_evolution.state_store import _handoff_order

        actionable_candidates = sorted(
            candidates, key=lambda candidate: _handoff_order(candidate, now_ms)
        )[:max(0, max_items)]
    else:
        state_store.recover_candidate_handoff_claims(now_utc_ms=now_ms)
        actionable_candidates = list(
            state_store.preview_pending_candidates(
                owner_cycle=owner_cycle,
                limit=max(0, max_items),
                now_utc_ms=now_ms,
            )
        )
        if actionable_candidates:
            candidate_ids = tuple(candidate.candidate_id for candidate in actionable_candidates)
            batch_id = _handoff_batch_id(owner_cycle, candidate_ids)
            state_store.claim_candidate_handoff_batch(
                batch_id,
                owner_cycle,
                candidate_ids,
                now_utc_ms=now_ms,
            )
    return [candidate.to_wire_dict() for candidate in actionable_candidates], len(new_candidates)


def _handoff_batch_id(owner_cycle: str, candidate_ids: tuple[str, ...] | list[str]) -> str:
    digest = hashlib.sha256(
        (owner_cycle + "\x1f" + "\x1f".join(candidate_ids)).encode("utf-8")
    ).hexdigest()[:24]
    return f"handoff-{owner_cycle}-{digest}"


def _process_candidate_evidence(
    state_store: SQLiteStateStoreAdapter,
    candidate_ids: list[str] | tuple[str, ...],
    *,
    observations: Mapping[str, Mapping[str, Any]] | None = None,
    evidence_resolver: Any = None,
    scorer_specs: tuple[Mapping[str, Any], ...] = (),
    privacy_guard: PrivacyGuard | None = None,
) -> list[dict[str, Any]]:
    """Run only resolver-backed evidence through the canonical privacy/scoring bridge."""
    machine = EvolutionStateMachine(state_store)
    bridge = EvidenceBridge(
        machine,
        privacy_guard=privacy_guard or PrivacyGuard(),
        evidence_resolver=evidence_resolver,
        scorer_specs=scorer_specs,
    )
    results: list[dict[str, Any]] = []
    for candidate_id in candidate_ids:
        observation = None if observations is None else observations.get(candidate_id)
        result = bridge.process(candidate_id, observation)
        candidate = result.candidate
        results.append(
            {
                "candidate_id": candidate.candidate_id,
                "status": candidate.status,
                "evidence_bundle_id": candidate.evidence_bundle_id,
                "blocked_reason": result.blocked_reason,
                "next_action": candidate.next_action,
                "evidence_gaps": list(candidate.evidence_gaps),
            }
        )
    return results


def _grey_zone_summary(wh: RSIWarehouse) -> dict[str, Any]:
    try:
        result = wh.run_query("v_ads_jev_grey_zone_queue", level="L1", limit=50)
        rows = result.get("rows", ()) if isinstance(result, Mapping) else ()
    except (ValueError, RuntimeError, KeyError):
        rows = ()
    top: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        item = {
            "jev_band": "grey_zone",
            "count": int(row.get("recurrence_count", 1)),
        }
        top.append(item)
    top.sort(key=lambda item: (-item["count"], item["jev_band"]))
    return {"count": len(rows), "top": top[:2]}


def _ledger_reconciliation(state_store: SQLiteStateStoreAdapter, now_ms: int) -> dict[str, Any]:
    outcomes = state_store.list_outcomes()
    states = Counter(str(entry.evaluation_state) for entry in outcomes)
    terminal = {"verified", "inconclusive", "no_action"}
    active = [entry for entry in outcomes if str(entry.evaluation_state) not in terminal]
    pending = sum(
        max(0, int(entry.min_verification_samples) - int(entry.observed_samples))
        for entry in active
    )
    expired_trials = 0
    ready_for_verification = 0
    for entry in active:
        if (
            entry.deployment_state == "deployed"
            and entry.evaluation_state == "awaiting_exposure"
            and int(entry.observed_samples) >= int(entry.min_verification_samples)
        ):
            ready_for_verification += 1
        try:
            deadline = entry.trial_deadline.replace("Z", "+00:00")
            if datetime.fromisoformat(deadline).timestamp() * 1000 <= now_ms:
                expired_trials += 1
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    return {
        "open_count": len(active),
        "evaluation_states": dict(sorted(states.items())),
        "pending_verification_exposures": pending,
        "trial_deadlines_reached": expired_trials,
        "ready_for_verification": ready_for_verification,
    }


def _bounded_dossiers(wh: RSIWarehouse, *, limit: int = 50) -> tuple[Any, ...]:
    _, rows = wh.store.query_readonly(
        "SELECT session_sk FROM fact_session ORDER BY session_sk DESC LIMIT ?",
        (limit,),
    )
    dossiers: list[Any] = []
    for row in rows:
        try:
            dossiers.append(wh.build_dossier_draft(int(row["session_sk"])))
        except (KeyError, TypeError, ValueError, RuntimeError):
            continue
    return tuple(dossiers)


def _intent_from_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("content", "text", "prompt", "user_intent", "userIntent"):
            result = _intent_from_value(value.get(key))
            if result:
                return result
    if isinstance(value, (list, tuple)):
        parts = [
            result for result in (_intent_from_value(item) for item in value)
            if result
        ]
        return "\n".join(parts) if parts else None
    return None


def _is_user_message(row: Mapping[str, Any]) -> bool:
    message = row.get("message")
    role = row.get("role") or row.get("speaker")
    if not role and isinstance(message, Mapping):
        role = message.get("role") or message.get("speaker")
    event_type = str(row.get("type") or row.get("event") or "").lower()
    return str(role or "").lower() == "user" or event_type in {
        "user", "user.message", "user_message",
    }


class _LocalWarehouseEvidenceResolver:
    """Resolve warehouse pointers only from configured local sources and ingested rows."""

    _MAX_EVIDENCE_SLICE_BYTES = 1_048_576

    def __init__(self, manifest: HostRuntimeManifest, wh: RSIWarehouse) -> None:
        self._wh = wh
        self._paths: dict[tuple[str, str], Path] = {}
        for kind, config in manifest.sources.items():
            paths = _resolve_source_files(
                kind,
                list(config.get("paths", ())),
                manifest.excluded_session_markers,
                5000,
            )
            for path in paths:
                self._paths[(kind, build_logical_source_key(kind, path))] = path

    def _context(
        self, ref: EvidenceRef
    ) -> tuple[Mapping[str, Any], Mapping[str, Any], Path] | None:
        try:
            generation_id = int(ref.source_generation_id)
        except (TypeError, ValueError):
            return None
        _, generations = self._wh.store.query_readonly(
            "SELECT * FROM ods_source_generation WHERE generation_id = ?",
            (generation_id,),
        )
        if not generations:
            return None
        generation = generations[0]
        if (
            generation.get("retention_status") != "available"
            or generation.get("pointer_uri") != ref.pointer_uri
        ):
            return None
        path = self._paths.get(
            (str(generation.get("source_kind")), str(generation.get("source_natural_key")))
        )
        if path is None:
            return None
        session_id = None
        if ref.ref_id.startswith("session-"):
            try:
                session_id = int(ref.ref_id.removeprefix("session-"))
            except ValueError:
                pass
        if session_id is not None:
            _, sessions = self._wh.store.query_readonly(
                """
                SELECT * FROM fact_session
                WHERE session_sk = ? AND source_generation_id = ?
                """,
                (session_id, generation_id),
            )
        else:
            _, sessions = self._wh.store.query_readonly(
                """
                SELECT * FROM fact_session
                WHERE source_generation_id = ? AND device_id = ?
                  AND byte_offset_start = ? AND byte_offset_end = ?
                  AND excerpt_sha256 = ?
                """,
                (
                    generation_id,
                    generation.get("device_id"),
                    ref.byte_start,
                    ref.byte_end,
                    ref.content_sha256,
                ),
            )
        if not sessions:
            return None
        return generation, sessions[0], path

    @staticmethod
    def _sqlite_session_row(path: Path, source_kind: str, external_session_id: str) -> bytes | None:
        try:
            conn = open_readonly_sqlite(path)
        except (OSError, sqlite3.Error):
            return None
        try:
            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if source_kind == "copilot_cli_session":
                table_names = ("copilot_sessions",)
            else:
                table_names = ("sessions", "session", "session_records")
            table = next((name for name in table_names if name in tables), None)
            if table is None:
                return None
            for row in conn.execute(f"SELECT rowid AS _rowid, * FROM {table} ORDER BY rowid"):
                item = dict(row)
                identifier = next(
                    (
                        item.get(name)
                        for name in (
                            "session_id", "sessionId", "id", "session_uuid",
                            "conversation_id",
                        )
                        if item.get(name) is not None
                    ),
                    None,
                )
                if identifier is None:
                    identifier = f"cindy-sess-{item['_rowid']}"
                if str(identifier) == external_session_id:
                    return canonical_sqlite_json_bytes(item)
            return None
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def _source_bytes(
        self, generation: Mapping[str, Any], session: Mapping[str, Any], path: Path
    ) -> bytes | None:
        if path.suffix.lower() in _SQLITE_SUFFIXES:
            return self._sqlite_session_row(
                path,
                str(generation.get("source_kind")),
                str(session.get("external_session_id")),
            )
        return None

    @classmethod
    def _read_byte_slice(cls, path: Path, start: int, end: int) -> bytes | None:
        if end < start or end - start > cls._MAX_EVIDENCE_SLICE_BYTES:
            return None
        try:
            with path.open("rb") as stream:
                stream.seek(start)
                content = stream.read(end - start)
        except OSError:
            return None
        return content if len(content) == end - start else None

    def resolve(self, ref: EvidenceRef) -> ResolvedEvidenceSlice:
        context = self._context(ref)
        if context is None:
            return ResolvedEvidenceSlice(False, "missing")
        generation, session, path = context
        source = self._source_bytes(generation, session, path)
        if source is None or ref.byte_start is None or ref.byte_end is None:
            source = (
                self._read_byte_slice(path, ref.byte_start, ref.byte_end)
                if path.suffix.lower() not in _SQLITE_SUFFIXES
                and ref.byte_start is not None
                and ref.byte_end is not None
                else source
            )
        if source is None:
            return ResolvedEvidenceSlice(False, "missing")
        if path.suffix.lower() in _SQLITE_SUFFIXES:
            if ref.byte_end is None or ref.byte_end > len(source):
                return ResolvedEvidenceSlice(False, "missing")
            content = source[ref.byte_start:ref.byte_end]
        else:
            content = source
        return ResolvedEvidenceSlice(
            True,
            "available",
            content_bytes=content,
            actual_sha256=hashlib.sha256(content).hexdigest(),
            device_id=str(session["device_id"]),
            privacy_tier=str(session["privacy_tier"]),
            scope_id=str(session["scope_id"]),
        )

    def user_intent(self, ref: EvidenceRef, guard: PrivacyGuard) -> str | None:
        context = self._context(ref)
        if context is None:
            return None
        generation, session, path = context
        intent: str | None = None
        if path.suffix.lower() in _SQLITE_SUFFIXES:
            try:
                conn = open_readonly_sqlite(path)
            except (OSError, sqlite3.Error):
                return None
            try:
                tables = {
                    str(row[0])
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                message_table = next(
                    (name for name in ("turns", "messages") if name in tables),
                    None,
                )
                if message_table is not None:
                    for row in conn.execute(
                        f"SELECT * FROM {message_table} ORDER BY rowid"
                    ):
                        item = dict(row)
                        identifier = next(
                            (
                                item.get(name)
                                for name in (
                                    "session_id", "sessionId", "id",
                                    "session_uuid", "conversation_id",
                                )
                                if item.get(name) is not None
                            ),
                            None,
                        )
                        if (
                            identifier is None
                            or str(identifier) != str(session["external_session_id"])
                        ):
                            continue
                        if _is_user_message(item):
                            intent = _intent_from_value(
                                item.get("content", item.get("text", item.get("message")))
                            )
                            if intent:
                                break
            except sqlite3.Error:
                intent = None
            finally:
                conn.close()
            if intent is None:
                session_bytes = self._sqlite_session_row(
                    path,
                    str(generation.get("source_kind")),
                    str(session.get("external_session_id")),
                )
                if session_bytes is not None:
                    try:
                        session_payload = json.loads(session_bytes)
                    except (TypeError, ValueError):
                        session_payload = None
                    if isinstance(session_payload, Mapping):
                        intent = next(
                            (
                                value.strip()
                                for key in (
                                    "user_intent", "userIntent", "user_prompt",
                                    "userPrompt", "prompt", "initial_message",
                                )
                                if isinstance((value := session_payload.get(key)), str)
                                and value.strip()
                            ),
                            None,
                        )
        else:
            resolved = self.resolve(ref)
            if resolved.available and resolved.content_bytes is not None:
                for line in resolved.content_bytes.splitlines():
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(item, Mapping) or not _is_user_message(item):
                        continue
                    message = item.get("message")
                    intent = _intent_from_value(
                        item.get("content", item.get("text", message))
                    )
                    if intent:
                        break
        return intent if intent and guard.audit_text(intent).ok else None


def _assemble_candidate_observations(
    wh: RSIWarehouse,
    candidates: list[Mapping[str, Any]],
    resolver: _LocalWarehouseEvidenceResolver,
    guard: PrivacyGuard,
    now_ms: int,
) -> dict[str, Mapping[str, Any]]:
    _, sessions = wh.store.query_readonly(
        """
        SELECT session_sk FROM fact_session
        ORDER BY session_sk DESC LIMIT 5000
        """
    )
    event_sessions = {
        "event-" + hashlib.sha256(
            f"obs-session-{int(row['session_sk'])}".encode("utf-8")
        ).hexdigest()[:16]: int(row["session_sk"])
        for row in sessions
    }
    observations: dict[str, Mapping[str, Any]] = {}
    for candidate in candidates:
        if candidate.get("attributionStatus") != "confirmed":
            continue
        candidate_id = candidate.get("candidateId")
        summary = candidate.get("evidenceSummary")
        event_refs = summary.get("eventRefs", ()) if isinstance(summary, Mapping) else ()
        session_sk = next(
            (event_sessions[ref] for ref in event_refs if ref in event_sessions),
            None,
        )
        if not isinstance(candidate_id, str) or session_sk is None:
            continue
        try:
            initial = wh.export_evidence_draft(
                session_ref=session_sk,
                assembled_at_utc_ms=now_ms,
            )
            pointer_wire = initial.to_wire_dict()["artifacts"]["rawPointers"][0]
            pointer = EvidenceRef.from_wire_dict(pointer_wire)
            intent = resolver.user_intent(pointer, guard)
            draft = wh.export_evidence_draft(
                session_ref=session_sk,
                user_intent=intent,
                assembled_at_utc_ms=now_ms,
            )
        except (KeyError, IndexError, OSError, RuntimeError, TypeError, ValueError):
            continue
        wire = draft.to_wire_dict()
        dossier = wire.get("dossier")
        if not isinstance(dossier, Mapping):
            continue
        key = dossier.get("sessionKey")
        if not isinstance(key, Mapping):
            continue
        observations[candidate_id] = {
            "observation_id": draft.source_observation_ids[0],
            "device_id": draft.device_id,
            "agent_host": key.get("agentHost"),
            "session_id": key.get("externalSessionId"),
            "privacy_tier": draft.privacy_tier,
            "scope_id": draft.scope_id,
            "assembled_at_utc_ms": draft.assembled_at_utc_ms,
            "user_intent": draft.user_intent,
            "tool_summary": (
                dossier.get("toolSummary")
                if isinstance(dossier.get("toolSummary"), Mapping)
                else {}
            ),
            "skill_exposures": dossier.get("skillExposures", []),
            "raw_pointers": wire.get("artifacts", {}).get("rawPointers", []),
            "tool_events": wire.get("toolEvents", []),
            "skill_versions": wire.get("skillVersions", []),
        }
    return observations


def _view_rows(wh: RSIWarehouse, view: str, *, level: str = "L1", limit: int = 100) -> tuple[Mapping[str, Any], ...]:
    try:
        result = wh.run_query(view, level=level, limit=limit)
    except (ValueError, RuntimeError, KeyError):
        return ()
    rows = result.get("rows", ()) if isinstance(result, Mapping) else ()
    return tuple(row for row in rows if isinstance(row, Mapping))


def _stratified_dossiers(dossiers: tuple[Any, ...]) -> list[str]:
    if not dossiers:
        return []
    try:
        from rsi_evolution.discovery.slow_semantic import SlowSemanticDiscoveryAdapter

        tuning_path = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"
        sampling = json.loads(tuning_path.read_text(encoding="utf-8"))["slowTrackSampling"]
        target_count = math.ceil(len(dossiers) * float(sampling["stratifiedTargetRate"]))
        baseline_count = math.ceil(len(dossiers) * float(sampling["randomBaselineRate"]))
        anomalous = tuple(sorted(
            (item for item in dossiers if SlowSemanticDiscoveryAdapter._is_anomaly(item)),
            key=SlowSemanticDiscoveryAdapter._rank_key,
        ))
        baseline = tuple(sorted(
            (item for item in dossiers if not SlowSemanticDiscoveryAdapter._is_anomaly(item)),
            key=SlowSemanticDiscoveryAdapter._rank_key,
        ))
        selected = anomalous[:target_count] + baseline[:baseline_count]
        unique = {item.dossier_id: item for item in selected}
        return [
            "dossier-" + hashlib.sha256(dossier_id.encode("utf-8")).hexdigest()[:16]
            for dossier_id in sorted(
                unique,
                key=lambda key: SlowSemanticDiscoveryAdapter._rank_key(unique[key]),
            )
        ]
    except (KeyError, OSError, TypeError, ValueError):
        return []


def _last_formal_audit_ms(path: Path) -> int | None:
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(previous, Mapping):
        return None
    handoff = previous.get("handoff")
    if isinstance(handoff, Mapping) and handoff.get("status") in {"preview", "claimed"}:
        return None
    previous_ms = previous.get("last_formal_audit_utc_ms", previous.get("as_of_utc_ms"))
    return previous_ms if type(previous_ms) is int and previous_ms >= 0 else None


def _has_unreviewed_ingest(wh: RSIWarehouse, mode: str, last_audit_ms: int | None) -> bool:
    # A session can receive new turns without producing any new tool/exposure rows.
    facts = [
        ("fact_session", "updated_at_utc_ms"),
        ("fact_tool_event", "ingested_at_utc_ms"),
        ("fact_skill_exposure", "ingested_at_utc_ms"),
    ]
    if mode in {"weekly", "monthly"}:
        facts.extend((
            ("fact_info_flow_event", "ingested_at_utc_ms"),
            ("fact_jev_observation", "ingested_at_utc_ms"),
        ))
    clauses = " OR ".join(
        f"EXISTS (SELECT 1 FROM {table} WHERE {column} > ?)" for table, column in facts
    )
    after_ms = -1 if last_audit_ms is None else last_audit_ms
    _, rows = wh.store.query_readonly(f"SELECT {clauses} AS has_activity", (after_ms,) * len(facts))
    return bool(rows[0]["has_activity"])


def _cycle_artifact(
    wh: RSIWarehouse,
    mode: str,
    *,
    plan: Mapping[str, Any],
    candidates: list[dict[str, Any]],
    evidence_results: list[dict[str, Any]],
    ledger: Mapping[str, Any],
    source_diagnostics: Mapping[str, Any],
    state_store: SQLiteStateStoreAdapter | None = None,
    semantic_synthesizer: Any = None,
    skillopt_refiner: Any = None,
) -> dict[str, Any]:
    """Run bounded, local cycle-specific analyses and emit a sanitized artifact."""
    artifact: dict[str, Any] = {
        "name": plan["artifact"],
        "status": plan["status"],
        "responsibility": plan["responsibility"],
        "outputs": list(plan["outputs"]),
    }
    if plan["status"] == "not_owner_host":
        return artifact

    if mode == "fast-heal":
        unreferenced = _view_rows(wh, "v_ads_unobserved_rule_refs_30d", limit=1000)
        attributable_metrics: list[dict[str, int | float]] = []
        for item in candidates:
            if item.get("attributionStatus") != "confirmed":
                continue
            summary = item.get("evidenceSummary")
            if not isinstance(summary, Mapping):
                continue
            denominator = summary.get("denominator")
            sample_size = summary.get("sampleSize")
            failed_calls = summary.get("errorEventCount")
            if (
                type(denominator) is not int
                or type(sample_size) is not int
                or type(failed_calls) is not int
                or denominator <= 0
                or sample_size <= 0
                or failed_calls > sample_size
            ):
                continue
            attributable_metrics.append(
                {
                    "failed_call_count": failed_calls,
                    "denominator": denominator,
                    "sample_size": sample_size,
                    "attributable_failed_call_rate": failed_calls / denominator,
                }
            )
        artifact["metrics"] = {
            "candidate_count": len(candidates),
            "dispatch_runtime_anomalies": sum(
                item.get("attributionStatus") == "dispatch_runtime_anomaly"
                for item in candidates
            ),
            "confirmed_skill_regressions": sum(
                item.get("attributionStatus") == "confirmed"
                for item in candidates
            ),
            "parked_for_evidence": sum(
                item.get("status") in {"incomplete_evidence", "privacy_blocked"}
                for item in evidence_results
            ),
            "coverage_gaps": sum(
                item.get("status") in {"missing_coverage", "failed"}
                for item in source_diagnostics.get("sources", {}).values()
            ),
            "attributable_failure_metrics": attributable_metrics,
            "shared_telemetry": {
                "unreferenced_rule_count": sum(
                    int(row.get("unobserved_confirmed", 0) or 0) == 1
                    for row in unreferenced
                ),
                "priority": "low",
                "governance_cycle": "weekly",
            },
        }
        artifact["next_step"] = (
            "Review only confirmed, complete candidates; route unresolved evidence to L2."
        )
        return artifact

    if mode == "daily":
        dossiers = _bounded_dossiers(wh)
        grey_zone = _grey_zone_summary(wh)
        semantic_count = 0
        semantic_invoked = False
        sampled_dossiers = _stratified_dossiers(dossiers)
        semantic_ids: list[str] = []
        if callable(semantic_synthesizer):
            from rsi_evolution.discovery.slow_semantic import SlowSemanticDiscoveryAdapter

            semantic = SlowSemanticDiscoveryAdapter(semantic_synthesizer)
            discovered = semantic.discover(dossiers, cycle="daily")
            semantic_invoked = True
            semantic_count = len(discovered)
            if state_store is not None:
                machine = EvolutionStateMachine(state_store)
                for candidate in discovered:
                    saved = machine.register_discovered(replace(candidate, owner_cycle="daily"))
                    semantic_ids.append(saved.candidate_id)
        artifact["metrics"] = {
            "dossiers_examined": len(dossiers),
            "semantic_candidate_count": semantic_count,
            "semantic_adapter_status": (
                "configured_synthesizer" if semantic_invoked else "deterministic_packet_only"
            ),
            "semantic_adapter_invoked": semantic_invoked,
            "semantic_adapter_mode": (
                "configured_synthesizer" if semantic_invoked else "deterministic_packet_only"
            ),
            "stratified_sampled_dossier_ids": sampled_dossiers,
            "semantic_candidate_ids": semantic_ids,
            "causal_reconstruction_status": "not_configured_without_cross_event_evidence",
            "pending_outcomes": int(ledger.get("open_count", 0)),
            "ready_for_verification": int(ledger.get("ready_for_verification", 0)),
            "grey_zone_groups": grey_zone["count"],
            "grey_zone_inputs": grey_zone["top"],
        }
        artifact["adapter_mode"] = (
            "configured_synthesizer" if semantic_invoked else "deterministic_packet_only"
        )
        artifact["next_step"] = (
            "Resolve evidence gaps and causal links; retain explicit gaps when local evidence is insufficient."
        )
        return artifact

    if mode == "weekly":
        dossiers = _bounded_dossiers(wh)
        mined_count = 0
        skillopt_invoked = False
        sampled_dossiers = _stratified_dossiers(dossiers)
        skillopt_ids: list[str] = []
        if callable(skillopt_refiner):
            from rsi_evolution.discovery.skillopt import SkillOptDiscoveryAdapter

            skillopt = SkillOptDiscoveryAdapter(skillopt_refiner)
            discovered = skillopt.discover(dossiers, cycle="weekly")
            skillopt_invoked = True
            mined_count = len(discovered)
            if state_store is not None:
                machine = EvolutionStateMachine(state_store)
                for candidate in discovered:
                    saved = machine.register_discovered(replace(candidate, owner_cycle="weekly"))
                    skillopt_ids.append(saved.candidate_id)
        incidents = _view_rows(wh, "v_ads_workflow_incidents", limit=500)
        clusters: Counter[str] = Counter(
            str(row.get("anomaly_kind") or "unknown") for row in incidents
        )
        comparisons = _view_rows(wh, "v_ads_skill_version_comparison", limit=500)
        unobserved = _view_rows(wh, "v_ads_unobserved_rule_refs_30d", limit=500)
        recurrence_inputs = [
            {
                "anomaly_kind": kind,
                "occurrence_count": count,
            }
            for kind, count in sorted(clusters.items())
        ]
        unobserved_inputs = [
            {
                "rule_key": hashlib.sha256(
                    str(row.get("rule_id") or "rule").encode("utf-8")
                ).hexdigest()[:16],
                "unobserved_confirmed": int(row.get("unobserved_confirmed", 0) or 0),
            }
            for row in unobserved
        ]
        artifact["metrics"] = {
            "recurring_incident_groups": len(clusters),
            "recurrence_counts": dict(sorted(clusters.items())),
            "skillopt_candidate_count": mined_count,
            "skillopt_adapter_status": (
                "configured_synthesizer" if skillopt_invoked else "deterministic_packet_only"
            ),
            "skillopt_adapter_invoked": skillopt_invoked,
            "skillopt_adapter_mode": (
                "configured_synthesizer" if skillopt_invoked else "deterministic_packet_only"
            ),
            "stratified_sampled_dossier_ids": sampled_dossiers,
            "recurrence_inputs": recurrence_inputs,
            "unobserved_rule_inputs": unobserved_inputs,
            "skillopt_candidate_ids": skillopt_ids,
            "version_comparisons_available": len(comparisons),
            "benchmark_status": "not_configured",
        }
        artifact["adapter_mode"] = (
            "configured_synthesizer" if skillopt_invoked else "deterministic_packet_only"
        )
        artifact["next_step"] = (
            "Escalate recurrence and benchmark findings to L4 only when trend evidence is complete."
        )
        return artifact

    comparisons = _view_rows(wh, "v_ads_skill_version_comparison", limit=500)
    health = _view_rows(wh, "v_ads_rsi_meta_health", limit=100)
    artifact["metrics"] = {
        "version_comparisons_available": len(comparisons),
        "self_audit_rows_available": len(health),
        "lifecycle_recommendations": "not_computed_without_version_baseline",
        "requires_owner_decision_for_package_change": True,
    }
    artifact["next_step"] = (
        "Provide evidence-backed lifecycle recommendations to the Owner; do not change packages automatically."
    )
    return artifact


def _run(
    manifest: HostRuntimeManifest,
    mode: str,
    max_files: int | None,
    max_items: int = 5,
    *,
    precheck: bool = False,
    evidence_observations: Mapping[str, Mapping[str, Any]] | None = None,
    evidence_resolver: Any = None,
    scorer_specs: tuple[Mapping[str, Any], ...] | None = None,
    semantic_synthesizer: Any = None,
    skillopt_refiner: Any = None,
) -> dict[str, Any]:
    if mode not in _MODES:
        raise ValueError("unsupported run mode")
    now_ms = _now_ms()
    packet_dir = manifest.state_root / "work-packets"
    formal_packet = packet_dir / f"latest-{mode}.json"
    packet_path = packet_dir / f"latest-{mode}-precheck.json" if precheck else formal_packet
    # Read-only preflight prevents an existing zero-byte or non-RSI file from being initialized implicitly.
    with RSIWarehouse.open_readonly(manifest.warehouse_path) as probe:
        probe.run_query("dws_skill_daily", level="L0", limit=1)
    guard = PrivacyGuard()
    with RSIWarehouse(manifest.warehouse_path, promotion_verifier=guard.verify_promotion_proof) as wh:
        coverage, new_records = _harvest(manifest, wh, max_files, now_ms)
        state_store = SQLiteStateStoreAdapter(wh.store)
        actionable, candidate_count = _discover(
            wh,
            host_role=manifest.host_role,
            state_store=state_store,
            max_items=max_items,
            precheck=precheck,
            owner_cycle=mode.replace("-", "_"),
            state_root=manifest.state_root,
        )
        claimed_ids = tuple(str(candidate["candidateId"]) for candidate in actionable)
        batch_id = (
            _handoff_batch_id(mode.replace("-", "_"), claimed_ids)
            if claimed_ids and not precheck
            else None
        )
        try:
            local_resolver = _LocalWarehouseEvidenceResolver(manifest, wh)
            resolved_observations = (
                _assemble_candidate_observations(
                    wh, actionable, local_resolver, guard, now_ms,
                )
                if not precheck
                else {}
            )
            if evidence_observations:
                resolved_observations.update(evidence_observations)
            active_resolver = evidence_resolver or local_resolver
            active_scorers = (
                tuple(scorer_specs)
                if scorer_specs is not None
                else (_CANDIDATE_ADMISSION_SCORER,)
            )
            evidence_results = [] if precheck else _process_candidate_evidence(
                state_store,
                claimed_ids,
                observations=resolved_observations,
                evidence_resolver=active_resolver,
                scorer_specs=active_scorers,
                privacy_guard=guard,
            )
            if evidence_results:
                actionable = [
                    candidate.to_wire_dict()
                    for candidate_id in (str(item["candidate_id"]) for item in evidence_results)
                    if (candidate := state_store.get_candidate(candidate_id)) is not None
                ]
            ledger = _ledger_reconciliation(state_store, now_ms) if mode in {"daily", "weekly", "monthly"} else {
                "open_count": 0, "evaluation_states": {}, "pending_verification_exposures": 0,
                "trial_deadlines_reached": 0, "ready_for_verification": 0,
            }
            diagnostics = source_coverage_diagnostics(coverage, manifest.sources)
            candidate_ids = tuple(str(candidate["candidateId"]) for candidate in actionable)
            handoff_candidate_ids = (
                candidate_ids
                if precheck
                else tuple(
                    candidate_id
                    for candidate_id in candidate_ids
                    if not any(
                        previous_cycle != mode.replace("-", "_")
                        for previous_cycle in state_store.candidate_handoff_cycles(candidate_id)
                    )
                )
            )
            handoff = {
                "status": "preview" if precheck else "claimed" if batch_id else "empty",
                "owner_cycle": mode.replace("-", "_"),
                "batch_id": (
                    batch_id
                    or (
                        _handoff_batch_id(mode.replace("-", "_"), candidate_ids)
                        if precheck and candidate_ids
                        else None
                    )
                ),
                "candidate_ids": list(handoff_candidate_ids),
                "processed_candidate_ids": list(candidate_ids),
                "claimed_candidate_ids": list(claimed_ids),
            }
            grey_zone_summary = _grey_zone_summary(wh)
            due_grey_zone_items = (
                grey_zone_summary["count"] if mode == "daily" else 0
            )
            last_audit_ms = _last_formal_audit_ms(formal_packet) if mode != "fast-heal" else None
            audit_due = mode != "fast-heal" and _has_unreviewed_ingest(wh, mode, last_audit_ms)
            if mode in {"weekly", "monthly"}:
                interval_ms = (7 if mode == "weekly" else 30) * 24 * 60 * 60 * 1000
                audit_due = bool(
                    audit_due
                    or ledger["ready_for_verification"] > 0
                    or ledger["trial_deadlines_reached"] > 0
                    or candidate_ids
                    or (last_audit_ms is not None and now_ms - last_audit_ms >= interval_ms)
                )
            cycle_plan = build_cycle_plan(
                mode,
                host_role=manifest.host_role,
                candidate_count=len(actionable),
                pending_handoffs=len(actionable),
                due_verifications=ledger["ready_for_verification"],
                due_grey_zone_items=due_grey_zone_items,
                coverage_gaps=sum(
                    1 for item in diagnostics["sources"].values()
                    if item["status"] in {"missing_coverage", "failed"}
                ),
                audit_due=audit_due,
            )
            cycle_artifact = _cycle_artifact(
                wh,
                mode,
                plan=cycle_plan,
                candidates=actionable,
                evidence_results=evidence_results,
                ledger=ledger,
                source_diagnostics=diagnostics,
                state_store=None if precheck else state_store,
                semantic_synthesizer=None if precheck else semantic_synthesizer,
                skillopt_refiner=None if precheck else skillopt_refiner,
            )
            run_seed = f"{manifest.warehouse_identity_sha256}:{manifest.host_role}:{mode}:{now_ms}"
            run_id = "run-" + hashlib.sha256(run_seed.encode("utf-8")).hexdigest()[:24]
            packet: dict[str, Any] = {
                "run_id": run_id,
                "mode": mode,
                "host_role": manifest.host_role,
                "warehouse_identity_sha256": manifest.warehouse_identity_sha256,
                "as_of_utc_ms": now_ms,
                "source_coverage": coverage,
                "source_diagnostics": diagnostics,
                "handoff": handoff,
                "new_records_total": new_records,
                "cycle_plan": cycle_plan,
                "cycle_artifact": cycle_artifact,
                "actionable_candidates": actionable,
                "actionable_count": len(actionable),
                "candidate_evidence": evidence_results,
                "grey_zone_summary": grey_zone_summary,
                "ledger_reconciliation": ledger,
                "coverage_attention": (
                    any(item.get("coverage_attention") for item in coverage.values())
                    or diagnostics["coverage_attention"]
                ),
                "recommended_action": (
                    "wake_agent" if (
                        (precheck and actionable)
                        or cycle_plan["recommended_action"] == "wake_agent"
                        or ledger["ready_for_verification"] > 0
                        or ledger["trial_deadlines_reached"] > 0
                    )
                    else "coverage_attention" if (
                        any(item.get("coverage_attention") for item in coverage.values())
                        or diagnostics["coverage_attention"]
                    )
                    else "skip_idle"
                ),
            }
            if mode != "fast-heal":
                packet["last_formal_audit_utc_ms"] = (
                    now_ms
                    if not precheck and (
                        last_audit_ms is None
                        or (cycle_plan["status"] == "ready" and packet["recommended_action"] == "wake_agent")
                    )
                    else last_audit_ms
                )
            if not guard.audit_payload(packet).ok:
                raise ValueError("RG-01 work packet audit failed")
            _write_private_json(packet_path, packet)
            if batch_id is not None:
                state_store.confirm_candidate_handoff_batch(batch_id, now_utc_ms=now_ms)
                packet["handoff"]["status"] = "confirmed"
                _write_private_json(packet_path, packet)
            return packet
        except BaseException:
            if batch_id is not None:
                try:
                    state_store.release_candidate_handoff_batch(batch_id)
                except (KeyError, ValueError):
                    pass
            raise


def _coalesced_receipt(manifest: HostRuntimeManifest, mode: str) -> dict[str, Any]:
    configured_sources = tuple(
        kind for kind, config in manifest.sources.items() if config.get("enabled") is True
    )
    payload = {
        "status": "coalesced_lease_busy",
        "mode": mode,
        "host_role": manifest.host_role,
        "warehouse_identity_sha256": manifest.warehouse_identity_sha256,
        "actionable_count": 0,
        "recommended_action": "lease_busy",
        "error_code": "lease_busy",
        "source_diagnostics": source_coverage_diagnostics(
            {}, manifest.sources, busy_sources=configured_sources
        ),
    }
    _write_private_json(manifest.state_root / "receipts" / "latest-run.json", payload)
    return payload


def _run_cli(
    manifest: HostRuntimeManifest,
    mode: str,
    *,
    precheck: bool,
    max_files: int | None,
    as_json: bool,
    semantic_synthesizer: Any = None,
    skillopt_refiner: Any = None,
) -> int:
    with _execution_lease(manifest.state_root) as acquired:
        if not acquired:
            payload = _coalesced_receipt(manifest, mode)
            if as_json or precheck:
                print(_json_line(payload))
            if precheck:
                print("CINDY_PRECHECK_OK")
            return 2
        payload = _run(
            manifest,
            mode,
            max_files,
            precheck=precheck,
            semantic_synthesizer=semantic_synthesizer,
            skillopt_refiner=skillopt_refiner,
        )
    print(_json_line(payload))
    if precheck:
        print("CINDY_PRECHECK_OK")
        return 0 if payload.get("recommended_action") == "wake_agent" else 2
    return 0


def _build_parser() -> Any:
    import argparse

    class PrivateArgumentParser(argparse.ArgumentParser):
        def error(self, message: str) -> None:
            raise ValueError("invalid_arguments")

    parser = PrivateArgumentParser(prog="rsi_evolution.runner")
    sub = parser.add_subparsers(dest="command", required=True)
    bootstrap = sub.add_parser("bootstrap")
    bootstrap.add_argument("--host-role", choices=("primary", "auxiliary"), required=True)
    bootstrap.add_argument("--device-id")
    bootstrap.add_argument("--runtime-root")
    bootstrap.add_argument("--state-root")
    bootstrap.add_argument("--json", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--mode", choices=tuple(sorted(_MODES)), required=True)
    run.add_argument("--manifest")
    run.add_argument("--precheck", action="store_true")
    run.add_argument("--max-files-per-source", type=int)
    run.add_argument("--json", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--manifest")
    status.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
    except ValueError:
        print(_json_line({"status": "error", "error_code": "invalid_arguments"}))
        return 1
    try:
        if args.command == "bootstrap":
            bootstrap_device_id = args.device_id or f"rsi-{args.host_role}-host"

            def initialize_bootstrap_warehouse(path: Path) -> None:
                now_ms = _now_ms()
                tuning_path = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"
                tuning = json.loads(tuning_path.read_text(encoding="utf-8"))
                with RSIWarehouse(path) as wh:
                    wh.store.upsert_device(bootstrap_device_id, args.host_role, now_utc_ms=now_ms)
                    wh.store.set_warehouse_clock(now_ms, _today_cst(now_ms))
                    wh.store.sync_tuning_config(tuning, updated_at_utc_ms=now_ms)

            manifest = bootstrap_host_manifest(
                args.host_role,
                device_id=args.device_id,
                runtime_root=args.runtime_root,
                state_root=args.state_root,
                warehouse_initializer=initialize_bootstrap_warehouse,
            )
            payload = {"status": "bootstrapped", **_manifest_summary(manifest, db_exists=True)}
            print(_json_line(payload) if args.json else "bootstrapped")
            return 0
        if args.command == "status":
            manifest = load_host_manifest(args.manifest, require_existing_warehouse=False)
            payload = {"status": "ready" if manifest.warehouse_path.is_file() else "missing_warehouse", **_manifest_summary(manifest, db_exists=manifest.warehouse_path.is_file())}
            print(_json_line(payload) if args.json else _json_line(payload))
            return 0
        if args.max_files_per_source is not None and args.max_files_per_source < 0:
            raise ValueError("max-files-per-source must be non-negative")
        manifest = load_host_manifest(args.manifest, require_existing_warehouse=True)
        return _run_cli(
            manifest,
            args.mode,
            precheck=bool(args.precheck),
            max_files=args.max_files_per_source,
            as_json=bool(args.json),
        )
    except BaseException as exc:
        print(f"RSI runner error: {_safe_error(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
