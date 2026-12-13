"""Progressive L0 grey-zone owner cards and gold-label write-back."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
import json
from pathlib import Path
import time
from typing import Any

from rsi_warehouse import RSIWarehouse

from .owner_feedback import _validate_ingest_batch, _validated_shadow_evaluation

_DEFAULT_TUNING = Path(__file__).resolve().parents[3] / "rsi" / "config" / "tuning.json"


def _now_ms() -> int:
    return int(time.time() * 1000)


class FingerprintGreyZoneCardRenderer:
    """Read-only aggregate queue renderer with bounded owner adjudication cards."""

    def __init__(
        self,
        warehouse: RSIWarehouse,
        *,
        tuning_path: str | Path | None = None,
        falcon_callback: Callable[[Mapping[str, Any]], Any] | None = None,
    ) -> None:
        if not isinstance(warehouse, RSIWarehouse):
            raise TypeError("warehouse must be RSIWarehouse")
        if falcon_callback is not None and not callable(falcon_callback):
            raise TypeError("falcon_callback must be callable or None")
        path = Path(tuning_path) if tuning_path is not None else _DEFAULT_TUNING
        tuning = json.loads(path.read_text(encoding="utf-8"))
        cap = tuning["greyZoneCardBudget"]["maxCardsPerBatch"]
        if type(cap) is not int or not 1 <= cap <= 5:
            raise ValueError("greyZoneCardBudget.maxCardsPerBatch must be in 1..5")
        self._warehouse = warehouse
        self._store = warehouse.store
        self._max_cards = cap
        self._falcon_callback = falcon_callback

    @staticmethod
    def _cluster_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        clusters: dict[tuple[str, str, str], dict[str, Any]] = {}
        for raw in rows:
            fingerprint = str(raw.get("jev_fingerprint_sha256") or "")
            privacy_tier = str(raw.get("privacy_tier") or "")
            scope_id = str(raw.get("scope_id") or "")
            if not fingerprint or not privacy_tier or not scope_id:
                continue
            cluster = clusters.setdefault(
                (privacy_tier, scope_id, fingerprint),
                {
                    "jev_fingerprint_sha256": fingerprint,
                    "privacy_tier": privacy_tier,
                    "scope_id": scope_id,
                    "privacy_tiers": set(),
                    "scope_ids": set(),
                    "record_origins": set(),
                    "sources": set(),
                    "skills": set(),
                    "recurrence_count": 0,
                    "confidence_sum": 0.0,
                    "confidence_weight": 0,
                    "margin_sum": 0.0,
                    "margin_weight": 0,
                    "latest_occurred_at_utc_ms": 0,
                    "reference_ids": set(),
                },
            )
            if raw.get("privacy_tier"):
                cluster["privacy_tiers"].add(str(raw["privacy_tier"]))
            if raw.get("scope_id"):
                cluster["scope_ids"].add(str(raw["scope_id"]))
            if raw.get("record_origin"):
                cluster["record_origins"].add(str(raw["record_origin"]))
            if raw.get("source_or_scorer"):
                cluster["sources"].add(str(raw["source_or_scorer"]))
            if raw.get("skill_slug"):
                cluster["skills"].add(str(raw["skill_slug"]))
            recurrence = int(raw.get("recurrence_count", 1) or 1)
            cluster["recurrence_count"] += max(1, recurrence)
            for field, sum_name, weight_name in (
                ("avg_confidence", "confidence_sum", "confidence_weight"),
                ("avg_margin", "margin_sum", "margin_weight"),
            ):
                value = raw.get(field)
                if type(value) in (int, float):
                    cluster[sum_name] += float(value) * recurrence
                    cluster[weight_name] += recurrence
            cluster["latest_occurred_at_utc_ms"] = max(
                cluster["latest_occurred_at_utc_ms"],
                int(raw.get("latest_occurred_at_utc_ms", 0) or 0),
            )
            for field in ("latest_jev_request_id", "latest_evidence_bundle_id"):
                if raw.get(field):
                    cluster["reference_ids"].add(str(raw[field]))
        return list(clusters.values())

    def render_cards(
        self,
        *,
        audience_privacy_tier: str | None = None,
        filters: Mapping[str, Any] | None = None,
        limit: int = 500,
    ) -> tuple[dict[str, Any], ...]:
        result = self._warehouse.run_query(
            "v_ads_jev_grey_zone_queue", level="L1", filters=filters, limit=limit
        )
        rows = tuple(row for row in (result.get("rows", ()) if isinstance(result, Mapping) else ()) if isinstance(row, Mapping))
        if audience_privacy_tier is not None:
            if audience_privacy_tier not in ("work", "single_repo", "public"):
                raise ValueError("invalid audience_privacy_tier")
            rows = tuple(row for row in rows if row.get("privacy_tier") == audience_privacy_tier)
        clusters = self._cluster_rows(rows)
        clusters.sort(
            key=lambda c: (
                -c["recurrence_count"],
                -c["latest_occurred_at_utc_ms"],
                c["privacy_tier"],
                c["scope_id"],
                c["jev_fingerprint_sha256"],
            )
        )
        cards: list[dict[str, Any]] = []
        for cluster in clusters[: self._max_cards]:
            fingerprint = cluster["jev_fingerprint_sha256"]
            recurrence = int(cluster["recurrence_count"])
            confidence = (
                cluster["confidence_sum"] / cluster["confidence_weight"]
                if cluster["confidence_weight"]
                else None
            )
            margin = (
                cluster["margin_sum"] / cluster["margin_weight"]
                if cluster["margin_weight"]
                else None
            )
            tiers = sorted(cluster["privacy_tiers"])
            # A public-audience response is deliberately aggregate-only and must not contain work scopes.
            scopes = sorted(cluster["scope_ids"])
            if audience_privacy_tier == "public":
                scopes = [scope for scope in scopes if scope == "global_public"]
            l0 = [
                f"Jev grey-zone decision {fingerprint[:12]} — recurring {recurrence} time(s).",
                f"Skills: {', '.join(sorted(cluster['skills'])) or 'unspecified'}; confidence={confidence!s}, margin={margin!s}.",
                "One click: confirm, override with a label, or dismiss.",
            ]
            cards.append(
                {
                    "fingerprint_sha256": fingerprint,
                    "l0_lines": l0,
                    "l0": "\n".join(l0),
                    "l1": {
                        "recurrence_count": recurrence,
                        "avg_confidence": confidence,
                        "avg_margin": margin,
                        "privacy_tiers": tiers,
                        "scope_ids": scopes,
                        "record_origins": sorted(cluster["record_origins"]),
                        "sources": sorted(cluster["sources"]),
                    },
                    "l2": {"reference_ids": sorted(cluster["reference_ids"])},
                }
            )
        return tuple(cards)

    # Convenience name for direct callers.
    render = render_cards

    def record_owner_ruling(
        self,
        fingerprint_sha256: str,
        decision: str,
        override_label: str | None = None,
        *,
        privacy_tier: str,
        scope_id: str,
        occurred_at_utc_ms: int | None = None,
        shadow_eval_sk: int | None = None,
        ingest_batch_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(fingerprint_sha256, str) or len(fingerprint_sha256) != 64:
            raise ValueError("fingerprint_sha256 must be a 64-character digest")
        if privacy_tier not in ("work", "single_repo", "public"):
            raise ValueError(f"invalid privacy_tier: {privacy_tier!r}")
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be non-empty")
        if privacy_tier == "public" and scope_id != "global_public":
            raise ValueError("public ruling requires global_public scope")
        if privacy_tier != "public" and scope_id == "global_public":
            raise ValueError("non-public ruling cannot use global_public scope")
        normalized = str(decision).strip().lower().replace("-", "_")
        if normalized in ("confirm", "confirmed", "approve", "approved"):
            status, agreed, override = "confirmed", 1, None
        elif normalized in ("override", "overridden", "reject", "rejected"):
            if not isinstance(override_label, str) or not override_label.strip():
                raise ValueError("override/reject decisions require override_label")
            status, agreed, override = "overridden", 0, override_label.strip()
        elif normalized in ("dismiss", "dismissed"):
            status, agreed, override = "dismissed", None, None
        else:
            raise ValueError(f"unknown owner decision: {decision!r}")
        reviewed_at = _now_ms() if occurred_at_utc_ms is None else occurred_at_utc_ms
        if type(reviewed_at) is not int or reviewed_at < 0:
            raise ValueError("occurred_at_utc_ms must be a non-negative exact int")
        shadow_row = None
        if ingest_batch_id is not None or shadow_eval_sk is not None:
            batch_device_id = _validate_ingest_batch(self._store, ingest_batch_id, reviewed_at)
            if shadow_eval_sk is not None:
                shadow_row = _validated_shadow_evaluation(
                    self._store, shadow_eval_sk, privacy_tier, scope_id, batch_device_id,
                )
        with self._store.readonly_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM fact_jev_observation
                WHERE jev_fingerprint_sha256 = ?
                  AND privacy_tier = ?
                  AND scope_id = ?
                  AND owner_review_status = 'unreviewed'
                ORDER BY occurred_at_utc_ms, jev_obs_sk
                """,
                (fingerprint_sha256, privacy_tier, scope_id),
            ).fetchall()
        # Resolve every fallback batch before the first upsert, then keep both
        # kinds of write atomic even if a later SQLite constraint rejects them.
        for row in rows:
            _validate_ingest_batch(self._store, ingest_batch_id or str(row["ingest_batch_id"]), reviewed_at)
        transaction = self._store.transaction() if hasattr(self._store, "transaction") else nullcontext()
        updated = 0
        with transaction:
            for row in rows:
                batch = ingest_batch_id or str(row["ingest_batch_id"])
                self._store.upsert_jev_observation(
                    str(row["device_id"]), str(row["jev_request_id"]), str(row["question_id"]),
                    str(row["source_name"]), str(row["skill_slug"]), str(row["privacy_tier"]),
                    str(row["scope_id"]), str(row["jev_fingerprint_sha256"]), str(row["question_type"]),
                    str(row["jev_band"]), int(row["occurred_at_utc_ms"]), int(row["source_generation_id"]),
                    batch,
                    result_label=row["result_label"], confidence=row["confidence"], margin=row["margin"],
                    owner_review_status=status, owner_override_label=override, owner_agreed=agreed,
                    owner_reviewed_at_utc_ms=max(reviewed_at, int(row["occurred_at_utc_ms"])),
                    latency_ms=int(row["latency_ms"]), ingested_at_utc_ms=int(row["ingested_at_utc_ms"]),
                    event_date_cst=str(row["event_date_cst"]), source_question_key=row["source_question_key"],
                )
                updated += 1
            if shadow_row is not None:
                would_block = int(shadow_row["would_block"])
                shadow_tp = agreed if would_block == 1 else None
                shadow_fp = (1 - agreed) if would_block == 1 and agreed is not None else None
                missed_signal_flagged = int(would_block == 0 and status == "overridden")
                self._store.append_shadow_label_event(
                    shadow_eval_sk,
                    reviewed_at,
                    ingest_batch_id,
                    confirmed_true_positive=shadow_tp,
                    confirmed_false_positive=shadow_fp,
                    missed_signal_flagged=missed_signal_flagged,
                )
        callback_payload = {
            "jev_fingerprint_sha256": fingerprint_sha256,
            "decision": status,
            "override_label": override,
            "reviewed_at_utc_ms": reviewed_at,
            "updated_observations": updated,
        }
        if self._falcon_callback is not None:
            self._falcon_callback(callback_payload)
        return callback_payload


GreyZoneCardRenderer = FingerprintGreyZoneCardRenderer

__all__ = ["FingerprintGreyZoneCardRenderer", "GreyZoneCardRenderer"]
