"""Privacy-isolated GitHub/Falcon owner feedback ingestion."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
import time
from typing import Any

from rsi_warehouse import RSIWarehouse

_VALID_EVENTS = frozenset(("approved", "review_comment", "rejected", "manual_edit_diff"))
_VALID_TIERS = frozenset(("work", "single_repo", "public"))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _read_store_row(store: Any, query: str, params: tuple[Any, ...]) -> Any | None:
    conn = getattr(store, "_conn", None)
    if conn is not None:
        return conn.execute(query, params).fetchone()
    with store.readonly_connection() as read_conn:
        return read_conn.execute(query, params).fetchone()


def _validate_ingest_batch(store: Any, batch_id: str | None, at_ms: int) -> str:
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise ValueError("ingest_batch_id must be non-empty")
    row = _read_store_row(
        store, "SELECT device_id, started_at_utc_ms FROM ods_ingest_batch WHERE batch_id = ?", (batch_id,)
    )
    if row is None or int(row["started_at_utc_ms"]) > at_ms:
        raise ValueError(f"Unknown or not-yet-started ingest_batch_id: {batch_id!r}")
    return str(row["device_id"])


def _validated_shadow_evaluation(
    store: Any, shadow_eval_sk: int, privacy_tier: str, scope_id: str, batch_device_id: str,
) -> Any:
    if type(shadow_eval_sk) is not int or shadow_eval_sk <= 0:
        raise ValueError("shadow_eval_sk must be a positive exact int")
    row = _read_store_row(
        store,
        "SELECT se.privacy_tier, se.scope_id, se.would_block, b.device_id AS batch_device_id "
        "FROM fact_shadow_evaluation AS se JOIN ods_ingest_batch AS b ON b.batch_id = se.ingest_batch_id "
        "WHERE se.shadow_eval_sk = ?",
        (shadow_eval_sk,),
    )
    if row is None or (str(row["privacy_tier"]), str(row["scope_id"])) != (privacy_tier, scope_id):
        raise ValueError(f"Unknown or cross-tier/scope shadow_eval_sk: {shadow_eval_sk!r}")
    if str(row["batch_device_id"]) != batch_device_id:
        raise ValueError("shadow_eval_sk and ingest_batch_id must belong to the same device")
    return row


class GitHubAndFalconFeedbackIngestor:
    """Persist owner decisions without allowing cross-domain feedback leakage."""

    def __init__(self, warehouse_or_store: Any, *, taste_classifier: Any | None = None) -> None:
        candidate = warehouse_or_store.store if isinstance(warehouse_or_store, RSIWarehouse) else warehouse_or_store
        if candidate is None:
            raise TypeError("warehouse_or_store is required")
        self._store = candidate
        self._taste_classifier = taste_classifier

    @staticmethod
    def _validate_privacy(
        privacy_tier: str,
        scope_id: str,
        *,
        destination_privacy_tier: str | None = None,
        destination_scope_id: str | None = None,
    ) -> None:
        if privacy_tier not in _VALID_TIERS:
            raise ValueError(f"invalid privacy_tier: {privacy_tier!r}")
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be non-empty")
        if privacy_tier == "public" and scope_id != "global_public":
            raise ValueError("public feedback requires global_public scope")
        if privacy_tier != "public" and scope_id == "global_public":
            raise ValueError("non-public feedback cannot use global_public scope")
        if destination_privacy_tier is not None and destination_privacy_tier != privacy_tier:
            raise ValueError("feedback cannot be routed across PrivacyTier domains")
        if destination_scope_id is not None and destination_scope_id != scope_id:
            raise ValueError("feedback cannot be routed across scope_id domains")

    @staticmethod
    def _label_flags(event_type: str) -> tuple[int | None, int | None, str]:
        normalized = event_type.strip().lower().replace("-", "_")
        if normalized == "approved":
            return 1, 0, "confirmed"
        if normalized in ("rejected", "manual_edit_diff"):
            return 0, 1, "overridden"
        if normalized == "review_comment":
            return None, None, "dismissed"
        raise ValueError(f"unknown owner PR event: {event_type!r}")

    def _calibrate(self, payload: Mapping[str, Any]) -> None:
        classifier = self._taste_classifier
        if classifier is None:
            return
        method = getattr(classifier, "record_calibration", None) or getattr(classifier, "ingest_feedback", None)
        if callable(method):
            method(dict(payload))

    def _upsert_jev_feedback(
        self,
        observation: Mapping[str, Any],
        *,
        privacy_tier: str,
        scope_id: str,
        status: str,
        owner_agreed: int | None,
        ingest_batch_id: str,
        occurred_at_utc_ms: int,
        override_label: str | None,
    ) -> int | None:
        if not observation:
            return None
        get = lambda snake, camel, default=None: observation.get(snake, observation.get(camel, default))
        if str(get("privacy_tier", "privacyTier", privacy_tier)) != privacy_tier:
            raise ValueError("Jev observation privacy_tier conflicts with feedback privacy tier")
        if str(get("scope_id", "scopeId", scope_id)) != scope_id:
            raise ValueError("Jev observation scope_id conflicts with feedback scope")
        reviewed_at = max(int(occurred_at_utc_ms), int(get("occurred_at_utc_ms", "occurredAtUtcMs", 0)))
        return self._store.upsert_jev_observation(
            str(get("device_id", "deviceId")),
            str(get("jev_request_id", "jevRequestId")),
            str(get("question_id", "questionId")),
            str(get("source_name", "sourceName", "github_owner_feedback")),
            str(get("skill_slug", "skillSlug", "AGENTS")),
            privacy_tier,
            scope_id,
            str(get("jev_fingerprint_sha256", "jevFingerprintSha256")),
            str(get("question_type", "questionType", "noul")),
            str(get("jev_band", "jevBand", "grey_zone")),
            int(get("occurred_at_utc_ms", "occurredAtUtcMs", occurred_at_utc_ms)),
            int(get("source_generation_id", "sourceGenerationId")),
            str(get("ingest_batch_id", "ingestBatchId", ingest_batch_id)),
            result_label=get("result_label", "resultLabel"),
            confidence=get("confidence", "confidence"),
            margin=get("margin", "margin"),
            owner_review_status=status,
            owner_override_label=override_label if status == "overridden" else None,
            owner_agreed=owner_agreed,
            owner_reviewed_at_utc_ms=reviewed_at,
            latency_ms=int(get("latency_ms", "latencyMs", 0)),
        )

    def ingest_pr_event(
        self,
        event_type: str,
        privacy_tier: str,
        scope_id: str,
        *,
        ingest_batch_id: str,
        occurred_at_utc_ms: int | None = None,
        shadow_eval_sk: int | None = None,
        jev_observation: Mapping[str, Any] | None = None,
        override_label: str | None = None,
        destination_privacy_tier: str | None = None,
        destination_scope_id: str | None = None,
        **metadata: Any,
    ) -> dict[str, Any]:
        self._validate_privacy(
            privacy_tier,
            scope_id,
            destination_privacy_tier=destination_privacy_tier,
            destination_scope_id=destination_scope_id,
        )
        if event_type not in _VALID_EVENTS:
            raise ValueError(f"event_type must be one of {sorted(_VALID_EVENTS)!r}")
        if not isinstance(ingest_batch_id, str) or not ingest_batch_id:
            raise ValueError("ingest_batch_id must be non-empty")
        at_ms = _now_ms() if occurred_at_utc_ms is None else occurred_at_utc_ms
        if type(at_ms) is not int or at_ms < 0:
            raise ValueError("occurred_at_utc_ms must be a non-negative exact int")
        owner_agreed, shadow_fp, status = self._label_flags(event_type)
        shadow_tp = owner_agreed
        missed_signal_flagged = 0
        if status == "overridden" and not override_label:
            override_label = event_type
        batch_device_id = _validate_ingest_batch(self._store, ingest_batch_id, at_ms)
        if shadow_eval_sk is not None:
            shadow_row = _validated_shadow_evaluation(
                self._store, shadow_eval_sk, privacy_tier, scope_id, batch_device_id,
            )
            if int(shadow_row["would_block"]) == 0:
                shadow_tp = None
                shadow_fp = None
                missed_signal_flagged = int(event_type in ("rejected", "manual_edit_diff"))
        if jev_observation:
            get = lambda snake, camel, default=None: jev_observation.get(snake, jev_observation.get(camel, default))
            self._validate_privacy(
                privacy_tier, scope_id,
                destination_privacy_tier=str(get("privacy_tier", "privacyTier", privacy_tier)),
                destination_scope_id=str(get("scope_id", "scopeId", scope_id)),
            )
            _validate_ingest_batch(
                self._store, get("ingest_batch_id", "ingestBatchId", ingest_batch_id), at_ms,
            )
        # Store writes have their own transactions; nest them so a later validation
        # or CHECK/trigger failure cannot leave a partially committed feedback pair.
        transaction = self._store.transaction() if hasattr(self._store, "transaction") else nullcontext()
        with transaction:
            label_event_sk = None
            if shadow_eval_sk is not None:
                label_event_sk = self._store.append_shadow_label_event(
                    shadow_eval_sk,
                    at_ms,
                    ingest_batch_id,
                    confirmed_true_positive=shadow_tp,
                    confirmed_false_positive=shadow_fp,
                    missed_signal_flagged=missed_signal_flagged,
                )
            jev_obs_sk = self._upsert_jev_feedback(
                jev_observation or {},
                privacy_tier=privacy_tier,
                scope_id=scope_id,
                status=status,
                owner_agreed=owner_agreed,
                ingest_batch_id=ingest_batch_id,
                occurred_at_utc_ms=at_ms,
                override_label=override_label,
            )
        receipt = {
            "event_type": event_type,
            "privacy_tier": privacy_tier,
            "scope_id": scope_id,
            "label_event_sk": label_event_sk,
            "jev_obs_sk": jev_obs_sk,
            "owner_review_status": status,
            "occurred_at_utc_ms": at_ms,
            "metadata_keys": sorted(metadata),
        }
        self._calibrate(receipt)
        return receipt

    def ingest_grey_zone_ruling(
        self,
        fingerprint_sha256: str,
        decision: str,
        override_label: str | None,
        privacy_tier: str,
        scope_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        event_type = {
            "confirm": "approved",
            "confirmed": "approved",
            "approved": "approved",
            "override": "manual_edit_diff",
            "overridden": "manual_edit_diff",
            "reject": "rejected",
            "rejected": "rejected",
            "dismiss": "review_comment",
        }.get(decision.strip().lower().replace("-", "_"))
        if event_type is None:
            raise ValueError(f"unknown grey-zone decision: {decision!r}")
        kwargs.setdefault("override_label", override_label)
        observation = dict(kwargs.pop("jev_observation", {}) or {})
        if fingerprint_sha256:
            observation.setdefault("jev_fingerprint_sha256", fingerprint_sha256)
        return self.ingest_pr_event(
            event_type,
            privacy_tier,
            scope_id,
            jev_observation=observation,
            **kwargs,
        )

    def ingest(self, event: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(event, Mapping):
            raise TypeError("event must be a mapping")
        data = dict(event)
        event_type = str(data.pop("event_type", data.pop("eventType", "")))
        privacy_tier = str(data.pop("privacy_tier", data.pop("privacyTier", "")))
        scope_id = str(data.pop("scope_id", data.pop("scopeId", "")))
        return self.ingest_pr_event(event_type, privacy_tier, scope_id, **data)


OwnerFeedbackIngestor = GitHubAndFalconFeedbackIngestor

__all__ = ["GitHubAndFalconFeedbackIngestor", "OwnerFeedbackIngestor"]
