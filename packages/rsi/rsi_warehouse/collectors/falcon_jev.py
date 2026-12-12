"""Read-only Falcon/Jev SQLite observation collector (`source_kind = 'falcon_jev'`).

Strict contracts (Blueprint Section 3.6 & schema.sql `fact_jev_observation`):
- Opens Falcon SQLite strictly read-only (`file:<path>?mode=ro` + `PRAGMA query_only = ON`).
- Emits pure `JevObservationRecord` values only; NEVER forges `EvidenceBundle` objects.
- Computes `jev_band` (`high_confidence` / `grey_zone` / `low_confidence`) using injectable
  thresholds defaulting to `0.30 / 0.70 / 0.25`.
- Fail-closed domain isolation: any `source_name` not registered in `known_public_skills`
  is quarantined to `privacy_tier = "work"`, `scope_id = "work_quarantine"` (NEVER `"public"`).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .base import (
    EMPTY_SHA256,
    CollectorOutput,
    IngestWatermarkRecord,
    JevObservationRecord,
    SourceGenerationRecord,
    build_logical_pointer_uri,
    build_logical_source_key,
    build_sqlite_status_output,
    next_generation_token,
    now_epoch_utc_ms,
    open_readonly_sqlite,
    parse_timestamp_utc_ms,
    sha256_text,
    utc_ms_to_cst_date,
)

VALID_QUESTION_TYPES = frozenset({"noul", "choice", "score"})
VALID_REVIEW_STATUSES = frozenset({"unreviewed", "confirmed", "overridden", "dismissed"})
_ORPHAN_ID_PREFIX = "__rsi_orphan__:"


def compute_jev_band(
    confidence: float | None,
    margin: float | None,
    *,
    jev_grey_low: float = 0.30,
    jev_grey_high: float = 0.70,
    jev_min_margin: float = 0.25,
) -> str:
    """Classify a Falcon/Jev observation into `high_confidence`, `grey_zone`, or `low_confidence`."""
    if confidence is None:
        return "grey_zone"
    if confidence < jev_grey_low:
        return "low_confidence"
    if confidence >= jev_grey_high and (margin is None or margin >= jev_min_margin):
        return "high_confidence"
    return "grey_zone"


def _clamp_unit_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    if val < 0.0:
        return 0.0
    if val > 1.0:
        return 1.0
    return val


def _present_inline_value(val: Any) -> str | None:
    """Return exact string value if present (`val is not None` and `str(val) != ''`), else None."""
    if val is None:
        return None
    text = str(val)
    if text == "":
        return None
    return text


def _normalize_review(
    review_row: dict[str, Any] | None,
    *,
    result_label: str | None,
    occurred_at_utc_ms: int,
) -> tuple[str, str | None, int | None, int | None]:
    """Normalize Falcon review row to satisfy `fact_jev_observation` CHECK constraints."""
    if review_row is None:
        return ("unreviewed", None, None, None)

    raw_status = str(review_row.get("status") or review_row.get("review_status") or "").strip().lower()
    override_raw = review_row.get("override_label") or review_row.get("gold_label")
    override_label = str(override_raw).strip() if override_raw is not None and str(override_raw).strip() else None
    reviewed_ms = parse_timestamp_utc_ms(
        review_row.get("reviewed_at_utc_ms") or review_row.get("reviewed_at") or review_row.get("created_at"),
        fallback_utc_ms=occurred_at_utc_ms,
    )
    reviewed_ms = max(occurred_at_utc_ms, reviewed_ms)

    if raw_status in {"dismissed", "skip", "skipped"}:
        return ("dismissed", None, None, reviewed_ms)

    if raw_status in {"overridden", "override", "rejected", "disagree"}:
        final_override = override_label or "owner_override"
        return ("overridden", final_override, 0, reviewed_ms)

    if raw_status in {"confirmed", "confirm", "approved", "agree"}:
        return ("confirmed", None, 1, reviewed_ms)

    # Fallback inference when status is omitted but override_label is present
    if override_label is not None:
        if result_label is not None and override_label == result_label:
            return ("confirmed", None, 1, reviewed_ms)
        return ("overridden", override_label, 0, reviewed_ms)

    return ("unreviewed", None, None, None)


class FalconJevCollector:
    """Strictly read-only SQLite collector for Falcon/Jev observations."""

    source_kind: str = "falcon_jev"
    agent_host: str | None = None

    def __init__(
        self,
        *,
        known_public_skills: frozenset[str] = frozenset(),
        jev_grey_low: float = 0.30,
        jev_grey_high: float = 0.70,
        jev_min_margin: float = 0.25,
    ) -> None:
        if not (0.0 <= jev_grey_low < jev_grey_high <= 1.0):
            raise ValueError("Require 0.0 <= jev_grey_low < jev_grey_high <= 1.0")
        if not (0.0 <= jev_min_margin <= 1.0):
            raise ValueError("Require 0.0 <= jev_min_margin <= 1.0")
        self._known_public_skills = frozenset(s.strip() for s in known_public_skills if s.strip())
        self._jev_grey_low = float(jev_grey_low)
        self._jev_grey_high = float(jev_grey_high)
        self._jev_min_margin = float(jev_min_margin)

    def collect(
        self,
        source_path: Path,
        *,
        device_id: str,
        prev_generation: SourceGenerationRecord | None = None,
        prev_watermark: IngestWatermarkRecord | None = None,
        now_utc_ms: int | None = None,
        logical_source_key: str | None = None,
    ) -> CollectorOutput:
        ingested_at = now_utc_ms if now_utc_ms is not None else now_epoch_utc_ms()
        natural_key = build_logical_source_key(
            self.source_kind, source_path, logical_source_key=logical_source_key
        )
        pointer_uri = build_logical_pointer_uri(device_id, self.source_kind, natural_key)

        try:
            st = os.stat(source_path)
            inode_token = f"{st.st_dev}:{st.st_ino}"
            file_size = int(st.st_size)
            file_mtime_ms = int(st.st_mtime_ns // 1_000_000)

            conn = open_readonly_sqlite(source_path)
            try:
                conn.execute("BEGIN")
                try:
                    tables = {
                        str(r[0])
                        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                    }
                    all_sources = (
                        [
                            dict(r)
                            for r in conn.execute(
                                "SELECT rowid AS _srowid, * FROM sources ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if "sources" in tables
                        else []
                    )
                    all_requests = (
                        [
                            dict(r)
                            for r in conn.execute(
                                "SELECT rowid AS _rrowid, * FROM requests ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if "requests" in tables
                        else []
                    )
                    all_questions = (
                        [
                            dict(r)
                            for r in conn.execute(
                                "SELECT rowid AS _qcursor, * FROM questions ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if "questions" in tables
                        else []
                    )
                    all_reviews = (
                        [
                            dict(r)
                            for r in conn.execute(
                                "SELECT rowid AS _rv_rowid, * FROM reviews ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if "reviews" in tables
                        else []
                    )
                finally:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
            finally:
                conn.close()
        except FileNotFoundError:
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=None,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="missing",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )
        except PermissionError:
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=None,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="permission_denied",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )
        except sqlite3.OperationalError:
            try:
                still_exists = source_path.exists()
            except OSError:
                still_exists = True
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=None,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="permission_denied" if still_exists else "missing",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )

        first_sig = (
            sha256_text(f"falcon-sqlite:{all_questions[0]['_qcursor']}:{all_questions[0].get('id')}")
            if all_questions
            else EMPTY_SHA256
        )
        max_q_cursor = int(all_questions[-1]["_qcursor"]) if all_questions else 0
        max_rv_cursor = int(all_reviews[-1]["_rv_rowid"]) if all_reviews else 0
        max_cursor = max_q_cursor + max_rv_cursor
        snapshot_sha256 = (
            sha256_text(
                json.dumps(
                    {
                        "sources": all_sources,
                        "requests": all_requests,
                        "questions": all_questions,
                        "reviews": all_reviews,
                    },
                    sort_keys=True,
                    default=str,
                )
            )
            if max_cursor > 0
            else None
        )

        rotated = False
        rotation_reason: str | None = None
        gen_token = "gen-1"
        if prev_generation is not None and prev_generation.retention_status != "available":
            rotated = True
            rotation_reason = "prior_generation_retired"
        elif prev_generation is not None and prev_watermark is not None:
            if inode_token != prev_generation.file_inode_token:
                rotated = True
                rotation_reason = "inode_changed"
            elif (
                prev_generation.first_line_sha256 != EMPTY_SHA256
                and first_sig != prev_generation.first_line_sha256
            ):
                rotated = True
                rotation_reason = "first_line_changed"
            elif max_cursor < int(prev_watermark.watermark_byte_offset):
                rotated = True
                rotation_reason = "cursor_regressed"
            else:
                gen_token = prev_generation.generation_token

        if rotated and prev_generation is not None:
            gen_token = next_generation_token(prev_generation.generation_token)

        generation = SourceGenerationRecord(
            device_id=device_id,
            source_kind=self.source_kind,
            agent_host=None,
            source_natural_key=natural_key,
            first_line_sha256=first_sig,
            file_inode_token=inode_token,
            generation_token=gen_token,
            pointer_uri=pointer_uri,
            last_known_size_bytes=max(prev_generation.last_known_size_bytes, file_size)
            if (prev_generation is not None and not rotated)
            else file_size,
            first_seen_utc_ms=prev_generation.first_seen_utc_ms
            if (prev_generation is not None and not rotated)
            else ingested_at,
            retention_status="available",
            generation_id=prev_generation.generation_id if (prev_generation is not None and not rotated) else None,
        )
        watermark = IngestWatermarkRecord(
            device_id=device_id,
            source_kind=self.source_kind,
            source_natural_key=natural_key,
            watermark_byte_offset=max_cursor,
            consumed_prefix_sha256=snapshot_sha256,
            file_mtime_epoch_ms=file_mtime_ms,
            collection_status="rotated" if rotated else "ok",
            updated_at_utc_ms=ingested_at,
            current_generation_id=generation.generation_id,
        )

        # If nothing changed in sources/requests/questions/reviews, remain 100% idempotent.
        if (
            not rotated
            and prev_watermark is not None
            and prev_watermark.consumed_prefix_sha256 == snapshot_sha256
        ):
            return CollectorOutput(
                source_kind=self.source_kind,
                agent_host=None,
                generation=generation,
                watermark=watermark,
                rotated=False,
                rotation_reason=None,
            )

        # Build strict lookup maps from consistent snapshot.
        # Map `sources` strictly by exact SQLite key `sources.id -> sources.name` ONLY.
        # Preserve exact text equality (NO `.strip()` on keys!) and fail-closed on
        # duplicate/conflicting `sources.id` or `requests.id`.
        source_name_by_id: dict[str, str] = {}
        conflicting_source_ids: set[str] = set()
        for sd in all_sources:
            raw_sid = sd.get("id")
            sid = str(raw_sid) if raw_sid is not None else ""
            raw_sname = sd.get("name")
            sname = str(raw_sname) if raw_sname is not None else ""
            if not sid:
                continue
            if sid in conflicting_source_ids:
                continue
            if not sname.strip():
                conflicting_source_ids.add(sid)
                source_name_by_id.pop(sid, None)
                continue
            if sid in source_name_by_id:
                conflicting_source_ids.add(sid)
                source_name_by_id.pop(sid, None)
            else:
                source_name_by_id[sid] = sname

        requests_by_id: dict[str, dict[str, Any]] = {}
        conflicting_request_ids: set[str] = set()
        for rd in all_requests:
            raw_rid = rd.get("id")
            rid = str(raw_rid) if raw_rid is not None else ""
            if rid == "":
                continue
            if rid in conflicting_request_ids:
                continue
            if rid in requests_by_id:
                conflicting_request_ids.add(rid)
                requests_by_id.pop(rid, None)
            else:
                requests_by_id[rid] = rd

        reviews_by_question: dict[str, dict[str, Any]] = {}
        for rvd in all_reviews:
            raw_qid = rvd.get("question_id")
            qid = str(raw_qid) if raw_qid is not None else ""
            if qid != "":
                reviews_by_question[qid] = rvd

        seen_question_ids: set[str] = set()
        conflicting_question_ids: set[str] = set()
        for qd in all_questions:
            raw_qid = qd.get("id")
            qid = str(raw_qid) if (raw_qid is not None and str(raw_qid) != "") else ""
            if qid == "":
                continue
            if qid in seen_question_ids:
                conflicting_question_ids.add(qid)
            else:
                seen_question_ids.add(qid)

        observations: list[JevObservationRecord] = []
        for qd in all_questions:
            q_cursor = int(qd["_qcursor"])
            row_digest = sha256_text(
                json.dumps({"_qcursor": q_cursor, "row": qd}, sort_keys=True, default=str)
            )[:24]
            reserved_prefix_quarantine = False

            raw_qid = qd.get("id")
            real_qid = str(raw_qid) if (raw_qid is not None and str(raw_qid) != "") else None
            is_conflicting_q = real_qid is not None and real_qid in conflicting_question_ids
            source_question_key: str | None = None
            if real_qid is None:
                question_id = f"orphan:{q_cursor}:{row_digest}"
            elif real_qid.startswith(_ORPHAN_ID_PREFIX):
                reserved_prefix_quarantine = True
                question_id = f"quar:{q_cursor}:{row_digest}"
            elif is_conflicting_q:
                source_question_key = f"src:{real_qid}"
                question_id = f"quar:{q_cursor}:{row_digest}"
            else:
                # Always preserve stable `src:{real_qid}` identity for non-empty,
                # non-conflicting source question IDs even if `request_id` becomes
                # ambiguous and moves `jev_request_id` to `quar:...`.
                source_question_key = f"src:{real_qid}"
                question_id = f"src:{real_qid}"

            raw_q_rid = qd.get("request_id")
            real_req_id = str(raw_q_rid) if (raw_q_rid is not None and str(raw_q_rid) != "") else None
            is_conflicting_req = real_req_id is not None and real_req_id in conflicting_request_ids
            is_valid_req_join = (
                real_req_id is not None
                and not is_conflicting_req
                and real_req_id in requests_by_id
            )
            if real_req_id is None:
                request_id = f"orphan:{q_cursor}:{row_digest}"
                req = {}
            elif real_req_id.startswith(_ORPHAN_ID_PREFIX):
                reserved_prefix_quarantine = True
                request_id = f"quar:{q_cursor}:{row_digest}"
                req = requests_by_id[real_req_id] if is_valid_req_join else {}
            elif is_conflicting_req:
                request_id = f"quar:{q_cursor}:{row_digest}"
                req = {}
            elif is_valid_req_join:
                request_id = f"src:{real_req_id}"
                req = requests_by_id[real_req_id]
            else:
                request_id = f"orphan:{q_cursor}:{row_digest}"
                req = {}

            # Resolve source_name STRICTLY from `sources` joined on exact `requests.source_id = sources.id`.
            # NEVER allow inline `requests.skill_slug` or `questions.*` fields to override registration.
            raw_source_id = req.get("source_id") if is_valid_req_join else None
            source_id = str(raw_source_id) if raw_source_id is not None else ""
            registered_source_name = (
                source_name_by_id.get(source_id)
                if (
                    is_valid_req_join
                    and source_id != ""
                    and source_id not in conflicting_source_ids
                )
                else None
            )

            inline_req_source_name = _present_inline_value(req.get("source_name"))
            inline_q_source_name = _present_inline_value(qd.get("source_name"))
            inline_req_skill_slug = _present_inline_value(req.get("skill_slug"))
            inline_q_skill_slug = _present_inline_value(qd.get("skill_slug"))

            source_name = registered_source_name if registered_source_name else "unknown_source"
            inline_conflict = False
            if registered_source_name is not None:
                for inline_val in (
                    inline_req_skill_slug,
                    inline_q_skill_slug,
                    inline_req_source_name,
                    inline_q_source_name,
                ):
                    if inline_val is not None and inline_val != registered_source_name:
                        inline_conflict = True
                        break

            skill_slug = registered_source_name if registered_source_name else "unknown_source"

            # Strict fail-closed domain isolation:
            # Public requires registered source_id -> sources.name in known_public_skills
            # AND zero conflict with inline skill/source declarations
            # AND no reserved orphan-namespace prefix spoofing.
            if (
                registered_source_name is not None
                and registered_source_name in self._known_public_skills
                and not inline_conflict
                and not reserved_prefix_quarantine
                and not is_conflicting_q
            ):
                privacy_tier, scope_id = ("public", "global_public")
            else:
                privacy_tier, scope_id = ("work", "work_quarantine")

            q_type = str(qd.get("question_type") or qd.get("type") or "choice").strip().lower()
            if q_type not in VALID_QUESTION_TYPES:
                q_type = "choice"

            raw_label = qd.get("result_label") or qd.get("answer") or qd.get("label")
            result_label = str(raw_label).strip() if raw_label is not None and str(raw_label).strip() else None

            confidence = _clamp_unit_float(qd.get("confidence"))
            margin = _clamp_unit_float(qd.get("margin"))
            jev_band = compute_jev_band(
                confidence,
                margin,
                jev_grey_low=self._jev_grey_low,
                jev_grey_high=self._jev_grey_high,
                jev_min_margin=self._jev_min_margin,
            )

            occurred_ms = parse_timestamp_utc_ms(
                qd.get("occurred_at_utc_ms")
                or qd.get("created_at")
                or req.get("created_at"),
                fallback_utc_ms=ingested_at,
            )
            latency_raw = qd.get("latency_ms") if qd.get("latency_ms") is not None else req.get("latency_ms")
            latency_ms = max(0, int(latency_raw)) if isinstance(latency_raw, (int, float)) else 0

            fp_key = str(qd.get("fingerprint_key") or qd.get("prompt_key") or qd.get("question_key") or question_id)
            fingerprint_sha = sha256_text(f"{source_name}|{skill_slug}|{q_type}|{fp_key}")

            review_status, override_label, owner_agreed, reviewed_ms = _normalize_review(
                reviews_by_question.get(real_qid) if real_qid is not None else None,
                result_label=result_label,
                occurred_at_utc_ms=occurred_ms,
            )

            observations.append(
                JevObservationRecord(
                    device_id=device_id,
                    jev_request_id=request_id,
                    question_id=question_id,
                    source_name=source_name,
                    skill_slug=skill_slug,
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                    jev_fingerprint_sha256=fingerprint_sha,
                    question_type=q_type,
                    result_label=result_label,
                    confidence=confidence,
                    margin=margin,
                    jev_band=jev_band,
                    owner_review_status=review_status,
                    owner_override_label=override_label,
                    owner_agreed=owner_agreed,
                    owner_reviewed_at_utc_ms=reviewed_ms,
                    latency_ms=latency_ms,
                    occurred_at_utc_ms=occurred_ms,
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(occurred_ms),
                    source_question_key=source_question_key,
                )
            )

        return CollectorOutput(
            source_kind=self.source_kind,
            agent_host=None,
            generation=generation,
            watermark=watermark,
            jev_observations=tuple(observations),
            rotated=rotated,
            rotation_reason=rotation_reason,
        )
