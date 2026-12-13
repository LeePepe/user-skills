"""Fixed, read-only public summary command channel for the auxiliary host.

The command in this module is intentionally narrower than the warehouse query
surface.  It is a source-side privacy boundary, not a general SQLite or SQL
transport.  The primary host may pull only the fixed public envelope emitted by
``serve-public-summary``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Literal

from rsi_control.privacy_guard import PrivacyGuard
from rsi_warehouse.warehouse import RSIWarehouse, _HEALTHY_COVERAGE_STATUSES, _aggregate_coverage_freshness

from .cross_host_reader import (
    AuxiliarySourcePrivacyGate,
    CrossHostPrivacyDeniedError,
    PrimaryCrossHostReader,
)
from .legacy_cli_compat import _scrub_rg01_payload


SCHEMA_VERSION = "rsi-cross-host-public/v1"
_OFFLINE_REASONS = frozenset({"auxiliary_unreachable", "timeout"})


def _json_object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("JSON value must be an object")
    return value


def _manifest_value(manifest: Mapping[str, Any], name: str) -> Any:
    """Read the canonical snake-case field, accepting wire camelCase as a courtesy."""
    if name in manifest:
        return manifest[name]
    camel = name.split("_")[0] + "".join(part.capitalize() for part in name.split("_")[1:])
    return manifest.get(camel)


def _reject_symlink_path(path: Path, label: str) -> Path:
    """Return an absolute lexical path, rejecting symlinks in every component."""
    try:
        candidate = Path(os.path.abspath(os.fspath(path.expanduser())))
        for component in (candidate, *candidate.parents):
            if component.is_symlink():
                raise CrossHostPrivacyDeniedError(f"{label} must not use symlinks")
    except CrossHostPrivacyDeniedError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise CrossHostPrivacyDeniedError(f"{label} cannot be inspected") from exc
    return candidate


def _canonical_warehouse_identity(path: Path, device_id: str, host_role: str) -> str:
    payload = {
        "device_id": device_id,
        "host_role": host_role,
        "warehouse_path": str(path.expanduser().resolve()),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _read_manifest(path: Path, warehouse_path: Path) -> dict[str, Any]:
    manifest_path = _reject_symlink_path(path, "host manifest")
    requested_path = _reject_symlink_path(warehouse_path, "warehouse path")
    if not requested_path.is_file():
        raise CrossHostPrivacyDeniedError("warehouse path is missing or not a regular file")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CrossHostPrivacyDeniedError("host manifest is unreadable or invalid JSON") from exc
    try:
        manifest = _json_object(raw)
    except (TypeError, ValueError) as exc:
        raise CrossHostPrivacyDeniedError("host manifest must be a JSON object") from exc

    host_role = manifest.get("host_role")
    if host_role != "auxiliary":
        raise CrossHostPrivacyDeniedError("cross-host public summaries require an auxiliary manifest")

    declared_path = _manifest_value(manifest, "warehouse_path")
    if not isinstance(declared_path, str) or not declared_path.strip():
        raise CrossHostPrivacyDeniedError("host manifest must declare warehouse_path")
    declared_path_value = _reject_symlink_path(Path(declared_path), "manifest warehouse path")
    if not declared_path_value.is_file():
        raise CrossHostPrivacyDeniedError("manifest warehouse path is missing or not a regular file")
    try:
        declared_resolved = declared_path_value.resolve(strict=True)
        requested_resolved = requested_path.resolve(strict=True)
    except OSError as exc:
        raise CrossHostPrivacyDeniedError("host manifest warehouse_path cannot be resolved") from exc
    if declared_resolved != requested_resolved:
        raise CrossHostPrivacyDeniedError("host manifest warehouse_path does not match --warehouse")

    runtime_sha = _manifest_value(manifest, "runtime_sha")
    identity_sha = _manifest_value(manifest, "warehouse_identity_sha256")
    if not isinstance(runtime_sha, str) or not runtime_sha:
        raise CrossHostPrivacyDeniedError("host manifest must declare runtime_sha")
    if not isinstance(identity_sha, str) or not identity_sha:
        raise CrossHostPrivacyDeniedError("host manifest must declare warehouse_identity_sha256")

    # HostRuntimeManifest uses a canonical path/device/role identity.  The
    # compact test/deployment manifest may instead bind the database bytes; in
    # either case an arbitrary identity is rejected.
    identity_matches = identity_sha == _sha256_file(requested_resolved)
    device_id = _manifest_value(manifest, "device_id")
    if isinstance(device_id, str) and device_id:
        identity_matches = identity_matches or identity_sha == _canonical_warehouse_identity(
            requested_resolved, device_id, host_role
        )
    if not identity_matches:
        raise CrossHostPrivacyDeniedError("host manifest warehouse identity does not match")

    return {
        "warehouse_path": str(declared_resolved),
        "host_role": host_role,
        "runtime_sha": runtime_sha,
        "warehouse_identity_sha256": identity_sha,
        "generation_id": _manifest_value(manifest, "generation_id"),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _local_metadata(warehouse: RSIWarehouse) -> tuple[int, str]:
    """Read only deterministic metadata through the warehouse's read-only API."""
    with warehouse.store.readonly_connection() as conn:
        clock = conn.execute(
            """
            SELECT COALESCE(
                (SELECT as_of_utc_ms FROM ods_warehouse_clock WHERE clock_id = 1),
                (SELECT MAX(finished_at_utc_ms) FROM ods_ingest_batch WHERE status = 'committed'),
                0
            ) AS as_of_utc_ms,
            COALESCE((SELECT MAX(generation_id) FROM ods_source_generation), 0) AS generation_id
            """
        ).fetchone()
    if clock is None:
        return 0, "0"
    as_of = clock["as_of_utc_ms"]
    generation = clock["generation_id"]
    if type(as_of) is not int or as_of < 0:
        raise ValueError("warehouse as_of_utc_ms is not a non-negative integer")
    if type(generation) is not int or generation < 0:
        raise ValueError("warehouse generation_id is not a non-negative integer")
    return as_of, str(generation)


def _privacy_denial(reason: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "error_code": "privacy_denied",
        "reason": reason,
    }


def _safe_error_envelope(error_code: str, reason: str) -> dict[str, Any]:
    """Scrub and audit every error before it can cross the CLI boundary."""
    candidate = {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "error_code": error_code,
        "reason": reason,
    }
    try:
        scrubbed = _scrub_rg01_payload(candidate)
        audit = PrivacyGuard().audit_payload(scrubbed)
        if isinstance(scrubbed, dict) and audit.ok is True:
            return scrubbed
    except Exception:
        pass
    # These literals are deliberately boring and contain no exception text.
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "error_code": "internal_error",
        "reason": "privacy_denied",
    }


def _safe_denial_reason(reason: Any) -> str:
    return str(_safe_error_envelope("privacy_denied", str(reason)).get("reason", "privacy_denied"))


def _coverage_from_response(response: Mapping[str, Any], rows: Sequence[Any]) -> str:
    """Map only observed result metadata to coverage; missing is never complete."""
    summary = response.get("summary")
    if not isinstance(summary, Mapping):
        summary = {}
    row_count = response.get("row_count", summary.get("row_count"))
    if type(row_count) is not int:
        row_count = len(rows)
    metadata_statuses = {
        value
        for metadata in (response, summary)
        for column in ("freshness_status", "coverage_status", "coverage_state")
        if isinstance(value := metadata.get(column), str)
    }
    row_statuses = {
        str(row[column] or "unavailable")
        for row in rows if isinstance(row, Mapping)
        for column in ("coverage_status", "coverage_state") if column in row
    }
    # Optimistic summary metadata cannot overrule actual missing/stale rows.
    # Degraded summary metadata still constrains otherwise healthy rows.
    statuses = row_statuses | (metadata_statuses - _HEALTHY_COVERAGE_STATUSES)
    if not row_statuses:
        statuses |= metadata_statuses
    if statuses - _HEALTHY_COVERAGE_STATUSES - {"empty"}:
        freshness = _aggregate_coverage_freshness(statuses)
        return "unavailable" if freshness == "missing_coverage" else freshness
    if (row_count == 0 and not rows) or "empty" in statuses:
        return "empty"
    return "complete" if statuses else "unavailable"


def _unavailable_response(view_name: str, level: str, reason: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "coverage": "unavailable",
        "reason": reason,
        "view_name": view_name,
        "level": level,
        "rows": [],
    }


def _serve_public_summary(args: argparse.Namespace) -> int:
    warehouse_path = _reject_symlink_path(Path(args.warehouse), "warehouse path")
    if not warehouse_path.is_file():
        raise CrossHostPrivacyDeniedError("warehouse database file is missing")

    # Public serving is always manifest-bound; there is no manifestless mode.
    manifest = _read_manifest(Path(args.manifest), warehouse_path)

    # The fixed command has no SQL escape hatch.  Reject it before opening the
    # warehouse so a caller cannot accidentally turn the channel into a table
    # reader.  This is the source-side equivalent of the gate's allowlist.
    if args.raw_sql is not None:
        raise CrossHostPrivacyDeniedError("raw SQL is prohibited on the cross-host public channel")
    if args.privacy_tier != "public":
        raise CrossHostPrivacyDeniedError("cross-host queries are public-only")
    if args.scope_id != "global_public":
        raise CrossHostPrivacyDeniedError("cross-host queries require scope_id='global_public'")
    if args.level not in ("L0", "L1"):
        raise CrossHostPrivacyDeniedError("cross-host L2 raw pointers/artifacts are prohibited")

    filters: Mapping[str, Any] | None = None
    if args.filters_json is not None:
        try:
            parsed_filters = json.loads(args.filters_json)
        except json.JSONDecodeError as exc:
            raise CrossHostPrivacyDeniedError("filters_json must be a JSON object") from exc
        if not isinstance(parsed_filters, dict):
            raise CrossHostPrivacyDeniedError("filters_json must be a JSON object")
        filters = parsed_filters

    # RSIWarehouse.open_readonly() delegates to WarehouseStore's strict
    # file:...?...mode=ro connection and PRAGMA query_only=ON contract.
    with RSIWarehouse.open_readonly(warehouse_path) as warehouse:
        gate = AuxiliarySourcePrivacyGate(warehouse, host_role="auxiliary")
        response = gate.query(
            args.view,
            level=args.level,
            privacy_tier=args.privacy_tier,
            scope_id=args.scope_id,
            filters=filters,
            limit=args.limit,
        )
        as_of_utc_ms, generation_id = _local_metadata(warehouse)

    rows = response.get("rows", []) if isinstance(response, Mapping) else []
    if rows is None:
        rows = []
    if isinstance(rows, (str, bytes)) or not isinstance(rows, (list, tuple)):
        raise CrossHostPrivacyDeniedError("warehouse response rows must be a sequence")

    runtime_sha = str(manifest["runtime_sha"])
    identity_sha = str(manifest["warehouse_identity_sha256"])
    declared_generation = manifest.get("generation_id")
    if declared_generation is not None:
        generation_id = str(declared_generation)

    envelope: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ok": True,
        "host_role": "auxiliary",
        "runtime_sha": runtime_sha,
        "warehouse_identity_sha256": identity_sha,
        "as_of_utc_ms": as_of_utc_ms,
        "coverage": _coverage_from_response(response, rows),
        "view_name": args.view,
        "level": args.level,
        "generation_id": generation_id,
        # L0 is a summary-only transport: never turn its absence of rows into
        # a fabricated empty/complete result.
        "rows": [] if args.level == "L0" else [dict(row) for row in rows],
    }
    if args.level == "L0":
        envelope["summary"] = {
            key: response.get(key)
            for key in (
                "status",
                "headline",
                "metrics",
                "row_count",
                "sample_sufficient",
                "freshness_status",
            )
        }
    audit = PrivacyGuard().audit_payload(envelope)
    if audit.ok is not True:
        raise CrossHostPrivacyDeniedError(
            f"fixed cross-host envelope failed RG-01 audit: {audit.violations!r}"
        )
    print(json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Do not let argparse echo command lines, local paths, or raw parser
        # diagnostics to stderr.  main() emits the audited exit-3 envelope.
        raise CrossHostPrivacyDeniedError("invalid cross-host command")


def _build_parser() -> argparse.ArgumentParser:
    parser = _SafeArgumentParser(prog="rsi_evolution.cross_host_cli")
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_SafeArgumentParser
    )
    serve = commands.add_parser("serve-public-summary")
    serve.add_argument("--warehouse", required=True)
    serve.add_argument("--manifest", required=True)
    serve.add_argument("--view", required=True)
    serve.add_argument("--level", choices=("L0", "L1", "L2"), default="L1")
    serve.add_argument("--privacy-tier", default="public")
    serve.add_argument("--scope-id", default="global_public")
    serve.add_argument("--raw-sql")
    # These two options are transport details used by the adapter.  They do
    # not widen the source gate: limit is bounded and filters still go through
    # RSIWarehouse's allowlisted query surface.
    serve.add_argument("--filters-json")
    serve.add_argument("--limit", type=int, default=100)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
        if args.command == "serve-public-summary":
            return _serve_public_summary(args)
        raise ValueError("unsupported cross-host command")
    except CrossHostPrivacyDeniedError as exc:
        try:
            reason = str(exc)
        except Exception:
            reason = "privacy_denied"
        print(json.dumps(
            _safe_error_envelope("privacy_denied", reason),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ))
        return 3
    except Exception:
        # This includes sqlite3 errors, runtime errors, OS errors, and type
        # errors.  Never serialize their traceback or raw exception text.
        print(json.dumps(
            _safe_error_envelope("command_error", "internal_error"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ))
        return 2


class SubprocessCrossHostQueryAdapter:
    """Primary-side one-way subprocess/SSH transport for public summaries."""

    def __init__(
        self,
        command_prefix: Sequence[str] | str | Path | None = None,
        *,
        warehouse_path: str | Path | None = None,
        manifest_path: str | Path | None = None,
        timeout_seconds: float = 15.0,
        allow_offline_degrade: bool = False,
        runner: Callable[..., Any] = subprocess.run,
    ) -> None:
        # Accepting a path as the positional value keeps the local adapter
        # convenient while the normal form is
        # SubprocessCrossHostQueryAdapter(prefix, warehouse_path=...).
        if isinstance(command_prefix, (str, Path)) and warehouse_path is None:
            warehouse_path = command_prefix
            command_prefix = None
        self.command_prefix = tuple(
            command_prefix
            if command_prefix is not None
            else (sys.executable, "-B", "-m", "rsi_evolution.cross_host_cli")
        )
        if not self.command_prefix or any(not isinstance(part, str) or not part for part in self.command_prefix):
            raise ValueError("command_prefix must be a non-empty sequence of command strings")
        if warehouse_path is None:
            raise ValueError("warehouse_path is required")
        if type(timeout_seconds) not in (int, float) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.warehouse_path = str(warehouse_path)
        self.manifest_path = str(manifest_path) if manifest_path is not None else None
        self.timeout_seconds = float(timeout_seconds)
        self.allow_offline_degrade = bool(allow_offline_degrade)
        self._runner = runner

    def _degraded(self, view_name: str, level: str, reason: str) -> Mapping[str, Any]:
        return _unavailable_response(view_name, level, reason)

    def query(
        self,
        view_name: str,
        *,
        level: Literal["L0", "L1"] = "L1",
        filters: Mapping[str, Any] | None = None,
        privacy_tier: str = "public",
        scope_id: str = "global_public",
        raw_sql: str | None = None,
        limit: int = 100,
    ) -> Mapping[str, Any]:
        command = [
            *self.command_prefix,
            "serve-public-summary",
            "--warehouse",
            self.warehouse_path,
            "--view",
            view_name,
            "--level",
            level,
            "--privacy-tier",
            privacy_tier,
            "--scope-id",
            scope_id,
            "--limit",
            str(limit),
        ]
        if self.manifest_path is not None:
            command.extend(("--manifest", self.manifest_path))
        if filters is not None:
            try:
                command.extend(("--filters-json", json.dumps(dict(filters), separators=(",", ":"))))
            except (TypeError, ValueError) as exc:
                raise CrossHostPrivacyDeniedError("filters must be JSON-serializable") from exc
        if raw_sql is not None:
            command.extend(("--raw-sql", raw_sql))
        # The public command has no role override; auxiliary manifests are
        # mandatory regardless of this legacy constructor flag.

        try:
            completed = self._runner(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            if self.allow_offline_degrade:
                return self._degraded(view_name, level, "timeout")
            raise TimeoutError("auxiliary cross-host query timed out") from exc
        except FileNotFoundError as exc:
            if self.allow_offline_degrade:
                return self._degraded(view_name, level, "auxiliary_unreachable")
            raise RuntimeError("cross-host command executable is unavailable") from exc
        except OSError as exc:
            if self.allow_offline_degrade:
                return self._degraded(view_name, level, "auxiliary_unreachable")
            raise RuntimeError("auxiliary cross-host transport is unavailable") from exc

        return_code = int(getattr(completed, "returncode", 1))
        stdout = str(getattr(completed, "stdout", "") or "")
        stderr = str(getattr(completed, "stderr", "") or "")
        if return_code == 3:
            try:
                denied = _json_object(json.loads(stdout))
                reason = denied.get("reason", "source denied the cross-host query")
            except (json.JSONDecodeError, ValueError, TypeError):
                # stderr is an untrusted remote channel and may contain paths,
                # tracebacks, or host identifiers.  Never forward it.
                raise CrossHostPrivacyDeniedError("auxiliary_privacy_denied") from None
            raise CrossHostPrivacyDeniedError(_safe_denial_reason(reason))
        if return_code != 0:
            if self.allow_offline_degrade:
                reason = "auxiliary_unreachable"
                if return_code == 255:
                    reason = "auxiliary_unreachable"
                return self._degraded(view_name, level, reason)
            raise RuntimeError(f"cross-host command failed with exit code {return_code}")

        try:
            payload = _json_object(json.loads(stdout))
        except (json.JSONDecodeError, ValueError) as exc:
            if self.allow_offline_degrade:
                return self._degraded(view_name, level, "auxiliary_unreachable")
            raise RuntimeError("cross-host command returned invalid JSON") from exc
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("cross-host response has an unsupported schema_version")
        if payload.get("ok") is False:
            reason = _safe_denial_reason(payload.get("reason") or "cross-host command returned an error")
            if payload.get("error_code") == "privacy_denied":
                raise CrossHostPrivacyDeniedError(reason)
            if reason in _OFFLINE_REASONS:
                return payload
            raise RuntimeError(reason)
        if payload.get("ok") is not True:
            raise ValueError("cross-host response must contain boolean ok")
        if payload.get("view_name") != view_name or payload.get("level") != level:
            raise ValueError("cross-host response does not match the requested view and level")
        rows = payload.get("rows")
        if isinstance(rows, (str, bytes)) or not isinstance(rows, list):
            raise ValueError("cross-host response rows must be a JSON array")
        return payload


__all__ = [
    "SCHEMA_VERSION",
    "SubprocessCrossHostQueryAdapter",
    "AuxiliarySourcePrivacyGate",
    "CrossHostPrivacyDeniedError",
    "PrimaryCrossHostReader",
    "main",
]


if __name__ == "__main__":  # pragma: no cover - exercised by subprocess tests
    raise SystemExit(main())
