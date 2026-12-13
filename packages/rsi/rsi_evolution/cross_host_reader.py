"""Source-enforced, read-only public aggregate access across RSI hosts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Protocol

from rsi_control.privacy_guard import PrivacyGuard
from rsi_warehouse.warehouse import RSIWarehouse


class CrossHostPrivacyDeniedError(ValueError):
    """Raised at the source when a cross-host query exceeds the public allowlist."""


class CrossHostQueryPort(Protocol):
    def query(
        self,
        view_or_slice: str,
        *,
        privacy_tier: str = "public",
        scope_id: str = "global_public",
        level: Literal["L0", "L1"] = "L1",
        limit: int = 100,
        filters: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]: ...


class AuxiliarySourcePrivacyGate:
    """Auxiliary-side source gate; only public DWS/ADS L0/L1 aggregates may leave."""

    ALLOWED_PUBLIC_AGGREGATES: frozenset[str] = frozenset(
        {
            "v_ads_skill_version_comparison",
            "v_ads_rsi_meta_health",
            "v_ads_active_evolution_queue",
            "v_ads_jev_grey_zone_queue",
            "v_ads_shadow_rule_readiness",
            "v_ads_unobserved_rule_refs_30d",
            "dws_skill_daily",
            "dws_collection_coverage_daily",
        }
    )

    def __init__(
        self,
        warehouse: RSIWarehouse,
        *,
        host_role: Literal["auxiliary", "primary"] = "auxiliary",
        privacy_guard: PrivacyGuard | None = None,
    ) -> None:
        if host_role not in ("auxiliary", "primary"):
            raise ValueError("host_role must be 'auxiliary' or 'primary'")
        self.warehouse = warehouse
        self.host_role = host_role
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def query(
        self,
        view_or_slice: str,
        *,
        privacy_tier: str = "public",
        scope_id: str = "global_public",
        level: Literal["L0", "L1", "L2"] = "L1",
        limit: int = 100,
        filters: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        if type(view_or_slice) is not str or view_or_slice not in self.ALLOWED_PUBLIC_AGGREGATES:
            raise CrossHostPrivacyDeniedError(
                f"cross-host view is not on the strict DWS/ADS public aggregate allowlist: {view_or_slice!r}"
            )
        if privacy_tier != "public":
            raise CrossHostPrivacyDeniedError("cross-host queries are public-only")
        if scope_id != "global_public":
            raise CrossHostPrivacyDeniedError("cross-host queries require scope_id='global_public'")
        if level not in ("L0", "L1"):
            raise CrossHostPrivacyDeniedError("cross-host L2 raw pointers/artifacts are prohibited")
        if filters is not None and not isinstance(filters, Mapping):
            raise CrossHostPrivacyDeniedError("filters must be a mapping")
        for key, required in (("privacy_tier", "public"), ("scope_id", "global_public")):
            if filters is not None and key in filters and filters[key] != required:
                raise CrossHostPrivacyDeniedError(
                    f"cross-host filter {key} must be exactly {required!r}"
                )

        effective_filters = dict(filters or {})
        effective_filters["privacy_tier"] = "public"
        effective_filters["scope_id"] = "global_public"
        response = self.warehouse.run_query(
            view_or_slice,
            level=level,
            filters=effective_filters,
            limit=limit,
        )
        self._validate_response(response)
        return response

    def read(self, *args: Any, **kwargs: Any) -> Mapping[str, Any]:
        return self.query(*args, **kwargs)

    def _validate_response(self, response: Any) -> None:
        if not isinstance(response, Mapping):
            raise CrossHostPrivacyDeniedError("cross-host response must be a mapping")
        rows = response.get("rows")
        if rows is not None:
            if isinstance(rows, (str, bytes)) or not isinstance(rows, (list, tuple)):
                raise CrossHostPrivacyDeniedError("cross-host response rows must be a sequence")
            for row in rows:
                if not isinstance(row, Mapping):
                    raise CrossHostPrivacyDeniedError("cross-host row must be a mapping")
                if row.get("privacy_tier") != "public" or row.get("scope_id") != "global_public":
                    raise CrossHostPrivacyDeniedError(
                        "cross-host response contains a non-public or non-global row"
                    )
        audit = self._privacy_guard.audit_payload(response)
        if audit.ok is not True:
            raise CrossHostPrivacyDeniedError(
                f"cross-host response failed RG-01 audit: {audit.violations!r}"
            )


class PrimaryCrossHostReader:
    """Primary-side monthly/on-demand facade with independent response re-audit."""

    ALLOWED_PUBLIC_AGGREGATES = AuxiliarySourcePrivacyGate.ALLOWED_PUBLIC_AGGREGATES

    def __init__(self, transport: CrossHostQueryPort, *, privacy_guard: PrivacyGuard | None = None) -> None:
        self.transport = transport
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def query(
        self,
        view_or_slice: str,
        *,
        privacy_tier: str = "public",
        scope_id: str = "global_public",
        level: Literal["L0", "L1", "L2"] = "L1",
        limit: int = 100,
        filters: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        if type(view_or_slice) is not str or view_or_slice not in self.ALLOWED_PUBLIC_AGGREGATES:
            raise CrossHostPrivacyDeniedError(
                f"primary cross-host view is not allowlisted: {view_or_slice!r}"
            )
        if level not in ("L0", "L1"):
            raise CrossHostPrivacyDeniedError("primary cross-host reader permits only public L0/L1")
        if privacy_tier != "public" or scope_id != "global_public":
            raise CrossHostPrivacyDeniedError("primary cross-host reader permits only public/global_public")
        if filters is not None and not isinstance(filters, Mapping):
            raise CrossHostPrivacyDeniedError("filters must be a mapping")
        for key, required in (("privacy_tier", "public"), ("scope_id", "global_public")):
            if filters is not None and key in filters and filters[key] != required:
                raise CrossHostPrivacyDeniedError(
                    f"cross-host filter {key} must be exactly {required!r}"
                )

        response = self.transport.query(
            view_or_slice,
            privacy_tier="public",
            scope_id="global_public",
            level=level,
            limit=limit,
            filters=filters,
        )
        if not isinstance(response, Mapping):
            raise CrossHostPrivacyDeniedError("transport response must be a mapping")
        if response.get("level") not in ("L0", "L1"):
            raise CrossHostPrivacyDeniedError("transport response must be an L0/L1 aggregate")
        for key in ("raw_pointers", "verified_artifacts", "evidence_pointers"):
            if key in response:
                raise CrossHostPrivacyDeniedError(f"transport response contains prohibited L2 key: {key}")
        rows = response.get("rows", ())
        if rows is None or isinstance(rows, (str, bytes)) or not isinstance(rows, (list, tuple)):
            raise CrossHostPrivacyDeniedError("transport response rows must be a sequence")
        for row in rows:
            if not isinstance(row, Mapping):
                raise CrossHostPrivacyDeniedError("cross-host row must be a mapping")
            if "privacy_tier" in row or "scope_id" in row:
                if row.get("privacy_tier") != "public" or row.get("scope_id") != "global_public":
                    raise CrossHostPrivacyDeniedError(
                        "transport response contains a non-public or non-global row"
                    )
        audit = self._privacy_guard.audit_payload(response)
        if audit.ok is not True:
            raise CrossHostPrivacyDeniedError(
                f"primary reader rejected RG-01 transport response: {audit.violations!r}"
            )
        return response

    def read(self, *args: Any, **kwargs: Any) -> Mapping[str, Any]:
        return self.query(*args, **kwargs)


__all__ = [
    "AuxiliarySourcePrivacyGate",
    "CrossHostPrivacyDeniedError",
    "CrossHostQueryPort",
    "PrimaryCrossHostReader",
]
