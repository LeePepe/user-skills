"""Single authoritative SQLite WAL 5-layer store for RSI v2 (ADR-0002)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal

_CST_TZ = timezone(timedelta(hours=8))
_CANONICAL_GEN_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "rsi" / "warehouse" / "schema.sql"
_RETENTION_RANK: dict[str, int] = {"available": 0, "rotated": 1, "purged": 2}
_REQUIRED_SCHEMA_VERSION = 2
_REQUIRED_WAVE1_COLUMNS: tuple[tuple[str, str], ...] = (
    ("dwd_evidence_bundle", "is_revoked"),
    ("dwd_evidence_bundle", "bundle_json"),
    ("fact_session", "span_truncated"),
    ("fact_scorer_judgement", "is_revoked"),
    ("fact_shadow_evaluation", "is_revoked"),
    ("fact_jev_observation", "source_question_key"),
    ("fact_candidate", "wire_payload_json"),
    ("ods_generation_quarantine", "generation_id"),
    ("fact_tool_event", "attribution_relation"),
    ("fact_tool_event", "attribution_version"),
    ("fact_skill_exposure", "exposure_evidence_kind"),
    ("fact_skill_exposure", "attributable_error_count"),
    ("dws_skill_daily", "verified_execution_count"),
    ("dws_skill_daily", "failed_execution_count"),
    ("dws_skill_daily", "text_mention_count"),
    ("dws_skill_daily", "doc_read_count"),
    ("dws_skill_daily", "unconfirmed_error_count"),
)
_REQUIRED_WAVE1_TRIGGERS: tuple[str, ...] = (
    "trg_fact_scorer_judgement_no_delete",
    "trg_fact_session_protect_work_delete",
    "trg_fact_session_natural_key_immutable",
    "trg_ods_generation_quarantine_no_update",
    "trg_ods_generation_quarantine_no_delete",
    "trg_ods_generation_quarantine_revoke_bundles",
    "trg_fact_session_quarantine_gen_insert",
    "trg_fact_session_quarantine_gen_update",
    "trg_fact_session_truncated_revoke_bundles",
    "trg_fact_session_move_to_quarantined_gen_revoke_bundles",
    "trg_fact_tool_event_quarantine_gen_insert",
    "trg_fact_tool_event_quarantine_gen_update",
    "trg_fact_skill_exposure_quarantine_gen_insert",
    "trg_fact_skill_exposure_quarantine_gen_update",
)
_SCHEMA_VERSION_ERROR_MSG = (
    "Unsupported warehouse schema version; rebuild from immutable raw sources"
)


def utc_ms_to_cst_date(utc_ms: int) -> str:
    """Convert non-negative integer UTC epoch milliseconds to CST (UTC+8) YYYY-MM-DD."""
    if not isinstance(utc_ms, int) or isinstance(utc_ms, bool) or utc_ms < 0:
        raise ValueError(f"utc_ms must be a non-negative int, got {utc_ms!r}")
    dt = datetime.fromtimestamp(utc_ms / 1000.0, tz=timezone.utc).astimezone(_CST_TZ)
    return dt.strftime("%Y-%m-%d")


def _now_utc_ms() -> int:
    return int(time.time() * 1000)


def _parse_canonical_generation_id(raw_val: object) -> int | None:
    """Accept ONLY exact int > 0 OR exact str matching ^[1-9][0-9]*$ (no leading zeros/whitespace)."""
    if type(raw_val) is int:
        return raw_val if raw_val > 0 else None
    if isinstance(raw_val, str) and _CANONICAL_GEN_ID_RE.fullmatch(raw_val):
        return int(raw_val)
    return None


def _require_exact_int(
    val: object,
    name: str,
    *,
    allow_none: bool = False,
    min_value: int | None = None,
) -> int | None:
    """Enforce exact `int` (rejecting bool, float, str, and int subclasses)."""
    if val is None:
        if allow_none:
            return None
        raise ValueError(f"{name} must be an exact int, got None")
    if type(val) is not int:
        raise ValueError(f"{name} must be an exact int, got {type(val).__name__}: {val!r}")
    if min_value is not None and val < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {val!r}")
    return val


def _revoke_bundles_for_generations(
    conn: sqlite3.Connection,
    generation_ids: set[int],
) -> None:
    """Revoke all active evidence bundles whose rawPointers reference any generation in generation_ids."""
    valid_gids = {g for g in generation_ids if type(g) is int and g > 0}
    if not valid_gids:
        return
    bundles_to_revoke: set[str] = set()
    for r in conn.execute(
        """
        SELECT evidence_bundle_id, bundle_json
        FROM dwd_evidence_bundle
        WHERE is_revoked = 0 AND bundle_json IS NOT NULL
        """
    ).fetchall():
        raw_bjson = r["bundle_json"]
        if not isinstance(raw_bjson, str) or not raw_bjson.strip():
            continue
        try:
            b_payload = json.loads(raw_bjson)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(b_payload, dict):
            continue
        b_dossier = b_payload.get("dossier")
        b_artifacts = b_payload.get("artifacts")
        ptr_lists = (
            b_dossier.get("rawPointers") if isinstance(b_dossier, dict) else None,
            b_artifacts.get("rawPointers") if isinstance(b_artifacts, dict) else None,
            b_payload.get("rawPointers"),
        )
        matched_gen = False
        for plist in ptr_lists:
            if not isinstance(plist, list):
                continue
            for ptr in plist:
                if not isinstance(ptr, dict):
                    continue
                p_gid = _parse_canonical_generation_id(ptr.get("sourceGenerationId"))
                if p_gid is not None and p_gid in valid_gids:
                    matched_gen = True
                    break
            if matched_gen:
                break
        if matched_gen:
            bundles_to_revoke.add(str(r["evidence_bundle_id"]))
    for bid in sorted(bundles_to_revoke):
        conn.execute(
            """
            UPDATE dwd_evidence_bundle
            SET is_revoked = 1
            WHERE evidence_bundle_id = ? AND is_revoked = 0
            """,
            (bid,),
        )


def _quarantine_generations(
    conn: sqlite3.Connection,
    generation_ids: set[int],
    *,
    quarantined_utc_ms: int,
    reason: str,
) -> None:
    """Persist generation quarantine permanently in ods_generation_quarantine and revoke active bundles."""
    valid_gids = {g for g in generation_ids if type(g) is int and g > 0}
    if not valid_gids:
        return
    ts = int(quarantined_utc_ms) if type(quarantined_utc_ms) is int and quarantined_utc_ms >= 0 else _now_utc_ms()
    for gid in sorted(valid_gids):
        conn.execute(
            """
            INSERT OR IGNORE INTO ods_generation_quarantine (
                generation_id, first_quarantined_utc_ms, reason
            ) VALUES (?, ?, ?)
            """,
            (gid, ts, reason),
        )
    _revoke_bundles_for_generations(conn, valid_gids)


class WarehouseStore:
    """Sole SQLite WAL warehouse store enforcing per-connection PRAGMA read-back contracts."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        schema_path: str | Path | None = None,
        auto_initialize: bool = True,
        read_only: bool = False,
        promotion_verifier: Callable[[str, object], bool] | None = None,
    ) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self._read_only = bool(read_only)
        self.db_path: str | Path = ":memory:" if self._is_memory else Path(db_path)
        self.schema_path = Path(schema_path) if schema_path is not None else _DEFAULT_SCHEMA_PATH
        self._savepoint_depth = 0
        self._promotion_verifier: Callable[[str, object], bool] | None = promotion_verifier

        if self._read_only:
            if self._is_memory:
                raise ValueError("WarehouseStore.open_readonly() requires a file-backed db_path, not ':memory:'")
            if not Path(self.db_path).exists():
                raise FileNotFoundError(f"Warehouse database file not found: {self.db_path}")
            self._conn = self._open_file_readonly_connection()
            try:
                if self._has_existing_schema(self._conn):
                    self._validate_schema_contract(self._conn)
            except Exception:
                self._conn.close()
                raise
            return

        if not self._is_memory:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = self._open_write_connection()
        try:
            if self._has_existing_schema(self._conn) and not auto_initialize:
                self._validate_schema_contract(self._conn)
            if auto_initialize:
                self.initialize_schema()
        except Exception:
            self._conn.close()
            raise

    @classmethod
    def open_readonly(cls, db_path: str | Path) -> WarehouseStore:
        """Open an existing file-backed warehouse in strict read-only mode with ZERO DDL."""
        return cls(db_path, auto_initialize=False, read_only=True)

    def set_promotion_verifier(
        self, verifier: Callable[[str, object], bool] | None
    ) -> None:
        """Install or clear the RG-01 promotion-proof verifier callback."""
        self._promotion_verifier = verifier

    def _enforce_write_pragmas(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA recursive_triggers = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        if not self._is_memory:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")

        fk_val = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        rt_val = conn.execute("PRAGMA recursive_triggers;").fetchone()[0]
        if fk_val != 1 or rt_val != 1:
            raise RuntimeError(
                "Per-connection PRAGMA read-back contract failed: "
                f"foreign_keys={fk_val!r}, recursive_triggers={rt_val!r}"
            )

    @staticmethod
    def _enforce_readonly_pragmas(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA recursive_triggers = ON;")
        conn.execute("PRAGMA query_only = ON;")
        fk_val = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        rt_val = conn.execute("PRAGMA recursive_triggers;").fetchone()[0]
        qo_val = conn.execute("PRAGMA query_only;").fetchone()[0]
        if fk_val != 1 or rt_val != 1 or qo_val != 1:
            raise RuntimeError(
                "Per-connection read-only PRAGMA read-back contract failed: "
                f"foreign_keys={fk_val!r}, recursive_triggers={rt_val!r}, query_only={qo_val!r}"
            )

    def _open_write_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            self._enforce_write_pragmas(conn)
        except Exception:
            conn.close()
            raise
        return conn

    def _open_file_readonly_connection(self) -> sqlite3.Connection:
        uri = f"{Path(self.db_path).resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            self._enforce_readonly_pragmas(conn)
        except Exception:
            conn.close()
            raise
        return conn

    @staticmethod
    def _has_existing_schema(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ods_ingest_batch'"
        ).fetchone()
        return row is not None

    @staticmethod
    def _validate_schema_contract(conn: sqlite3.Connection) -> None:
        user_ver_row = conn.execute("PRAGMA user_version;").fetchone()
        user_ver = int(user_ver_row[0]) if user_ver_row is not None else 0
        if user_ver != _REQUIRED_SCHEMA_VERSION:
            raise RuntimeError(_SCHEMA_VERSION_ERROR_MSG)
        table_cols_cache: dict[str, set[str]] = {}
        for table_name, col_name in _REQUIRED_WAVE1_COLUMNS:
            if table_name not in table_cols_cache:
                rows = conn.execute(f"PRAGMA table_info({table_name});").fetchall()
                table_cols_cache[table_name] = {str(r[1]) for r in rows}
            if col_name not in table_cols_cache[table_name]:
                raise RuntimeError(_SCHEMA_VERSION_ERROR_MSG)
        for trigger_name in _REQUIRED_WAVE1_TRIGGERS:
            t_row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = ?",
                (trigger_name,),
            ).fetchone()
            if t_row is None:
                raise RuntimeError(_SCHEMA_VERSION_ERROR_MSG)

    def _migrate_info_flow_event_check(self) -> None:
        """Rebuild the event table when an older database has the old CHECK enum."""
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='fact_info_flow_event'"
        ).fetchone()
        sql = str(row[0] or "") if row else ""
        if "authorization_overrun" in sql and "full_review_fallback" in sql:
            return
        if not row:
            return
        ddl = self.schema_path.read_text(encoding="utf-8")

        def statement(prefix: str, ending: str) -> str:
            start = ddl.index(prefix)
            end = ddl.index(ending, start) + len(ending)
            return ddl[start:end]

        with self.transaction() as conn:
            archive = "fact_info_flow_event_v1_archive"
            suffix = 0
            while conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (archive,)
            ).fetchone():
                suffix += 1
                archive = f"fact_info_flow_event_v1_archive_{suffix}"
            conn.execute("DROP TRIGGER IF EXISTS trg_fact_info_flow_event_generation_insert")
            conn.execute("DROP TRIGGER IF EXISTS trg_fact_info_flow_event_generation_update")
            conn.execute("DROP INDEX IF EXISTS idx_fact_info_flow_date_channel")
            conn.execute("DROP INDEX IF EXISTS idx_fact_info_flow_rule_date")
            # Keep dependent views bound to the canonical name, not the archive.
            conn.execute("PRAGMA legacy_alter_table = ON")
            try:
                conn.execute(f"ALTER TABLE fact_info_flow_event RENAME TO {archive}")
                conn.execute(statement("CREATE TABLE IF NOT EXISTS fact_info_flow_event (", "\n);"))
            finally:
                conn.execute("PRAGMA legacy_alter_table = OFF")
            columns = ["info_flow_event_sk","device_id","channel_name","flow_event_natural_id","anomaly_kind","severity","privacy_tier","scope_id","skill_version_sk","rule_id","occurred_at_utc_ms","ingested_at_utc_ms","event_date_cst","evidence_bundle_id","source_generation_id","byte_offset_start","byte_offset_end","excerpt_sha256","ingest_batch_id"]
            cols = ",".join(columns)
            conn.execute(f"INSERT INTO fact_info_flow_event ({cols}) SELECT {cols} FROM {archive}")
            conn.execute("CREATE INDEX idx_fact_info_flow_date_channel ON fact_info_flow_event (event_date_cst, channel_name, anomaly_kind, severity, privacy_tier, scope_id)")
            conn.execute("CREATE INDEX idx_fact_info_flow_rule_date ON fact_info_flow_event (rule_id, event_date_cst)")
            conn.execute(statement("CREATE TRIGGER IF NOT EXISTS trg_fact_info_flow_event_generation_insert", "\nEND;"))
            conn.execute(statement("CREATE TRIGGER IF NOT EXISTS trg_fact_info_flow_event_generation_update", "\nEND;"))
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("info-flow migration foreign key check failed")

    def _migrate_attribution_columns(self) -> None:
        """Add attribution columns in place; preserve all existing DWD/DWS rows."""
        version_row = self._conn.execute("PRAGMA user_version;").fetchone()
        version = int(version_row[0]) if version_row is not None else 0
        if version != 2:
            return

        additions: dict[str, tuple[tuple[str, str], ...]] = {
            "fact_tool_event": (
                ("parent_call_id", "TEXT"),
                ("execution_scope", "TEXT"),
                ("target_artifact", "TEXT"),
                ("failure_category", "TEXT"),
                (
                    "attribution_relation",
                    "TEXT CHECK (attribution_relation IS NULL OR attribution_relation IN "
                    "('direct_execution','owned_chain','parent_child_task',"
                    "'session_correlated_unconfirmed','dispatch_runtime_anomaly','unattributed'))",
                ),
                ("attributed_skill_slug", "TEXT"),
                ("attribution_reason", "TEXT"),
                ("attribution_version", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
            ),
            "fact_skill_exposure": (
                (
                    "exposure_evidence_kind",
                    "TEXT NOT NULL DEFAULT 'text_mention' CHECK "
                    "(exposure_evidence_kind IN ('text_mention','doc_read','skill_invocation','script_execution'))",
                ),
                ("attribution_version", "TEXT NOT NULL DEFAULT 'legacy_unknown'"),
                (
                    "attribution_status",
                    "TEXT NOT NULL DEFAULT 'unknown' CHECK "
                    "(attribution_status IN ('verified','pending_verification','unverified','unknown'))",
                ),
                (
                    "attributable_error_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(attributable_error_count) = 'integer' "
                    "AND attributable_error_count >= 0)",
                ),
                (
                    "unconfirmed_error_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(unconfirmed_error_count) = 'integer' "
                    "AND unconfirmed_error_count >= 0)",
                ),
            ),
            "dws_skill_daily": (
                (
                    "verified_execution_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(verified_execution_count) = 'integer' "
                    "AND verified_execution_count >= 0)",
                ),
                (
                    "failed_execution_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(failed_execution_count) = 'integer' "
                    "AND failed_execution_count >= 0)",
                ),
                (
                    "text_mention_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(text_mention_count) = 'integer' "
                    "AND text_mention_count >= 0)",
                ),
                (
                    "doc_read_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(doc_read_count) = 'integer' "
                    "AND doc_read_count >= 0)",
                ),
                (
                    "unconfirmed_error_count",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (typeof(unconfirmed_error_count) = 'integer' "
                    "AND unconfirmed_error_count >= 0)",
                ),
            ),
        }
        with self.transaction() as conn:
            for table, columns in additions.items():
                existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
                for column, definition in columns:
                    if column not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            conn.execute("PRAGMA user_version = 2")

    def initialize_schema(self) -> None:
        """Apply canonical rsi/warehouse/schema.sql DDL idempotently and re-verify PRAGMAs."""
        if self._read_only:
            raise sqlite3.OperationalError("Cannot initialize schema on a read-only WarehouseStore")
        if self._has_existing_schema(self._conn):
            self._migrate_info_flow_event_check()
            self._migrate_attribution_columns()
            self._validate_schema_contract(self._conn)
        ddl = self.schema_path.read_text(encoding="utf-8")
        self._conn.executescript(ddl)
        self._enforce_write_pragmas(self._conn)
        self._validate_schema_contract(self._conn)

    def verify_connection_pragmas(self) -> dict[str, Any]:
        """Read back and assert active connection PRAGMAs."""
        fk_val = self._conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        rt_val = self._conn.execute("PRAGMA recursive_triggers;").fetchone()[0]
        jm_val = self._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        qo_val = self._conn.execute("PRAGMA query_only;").fetchone()[0]
        if fk_val != 1 or rt_val != 1:
            raise RuntimeError(
                f"Active connection PRAGMA invariant broken: foreign_keys={fk_val!r}, "
                f"recursive_triggers={rt_val!r}"
            )
        if self._read_only and qo_val != 1:
            raise RuntimeError(
                f"Read-only connection PRAGMA invariant broken: query_only={qo_val!r}"
            )
        return {
            "foreign_keys": fk_val,
            "recursive_triggers": rt_val,
            "journal_mode": str(jm_val).lower(),
            "query_only": qo_val,
        }

    def close(self) -> None:
        """Close the active connection."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> WarehouseStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Atomic SQLite transaction context with nested savepoint support."""
        if self._read_only:
            raise sqlite3.OperationalError("Cannot begin write transaction on a read-only WarehouseStore")
        if self._savepoint_depth == 0:
            self._conn.execute("BEGIN IMMEDIATE;")
            self._savepoint_depth = 1
            try:
                yield self._conn
                self._conn.execute("COMMIT;")
            except BaseException:
                if self._conn.in_transaction:
                    try:
                        self._conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
                raise
            finally:
                self._savepoint_depth = 0
        else:
            prev_depth = self._savepoint_depth
            sp_name = f"sp_rsi_{prev_depth}"
            self._conn.execute(f"SAVEPOINT {sp_name};")
            self._savepoint_depth = prev_depth + 1
            try:
                yield self._conn
                self._conn.execute(f"RELEASE SAVEPOINT {sp_name};")
            except BaseException:
                if self._conn.in_transaction:
                    try:
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                        self._conn.execute(f"RELEASE SAVEPOINT {sp_name};")
                    except sqlite3.Error:
                        pass
                raise
            finally:
                self._savepoint_depth = prev_depth

    @contextmanager
    def readonly_connection(self) -> Iterator[sqlite3.Connection]:
        """Open a genuine isolated read-only connection pinned to a single SQLite read snapshot."""
        if self._read_only:
            started_tx = not self._conn.in_transaction
            if started_tx:
                self._conn.execute("BEGIN;")
            try:
                yield self._conn
            finally:
                if started_tx and self._conn.in_transaction:
                    try:
                        self._conn.execute("ROLLBACK;")
                    except sqlite3.Error:
                        pass
            return

        if self._is_memory:
            if self._conn.in_transaction:
                raise RuntimeError(
                    "Cannot open isolated in-memory readonly snapshot while a write transaction is active"
                )
            ro_conn = sqlite3.connect(":memory:", isolation_level=None)
            ro_conn.row_factory = sqlite3.Row
            try:
                self._conn.backup(ro_conn)
                self._enforce_readonly_pragmas(ro_conn)
                ro_conn.execute("BEGIN;")
                try:
                    yield ro_conn
                finally:
                    if ro_conn.in_transaction:
                        try:
                            ro_conn.execute("ROLLBACK;")
                        except sqlite3.Error:
                            pass
            finally:
                ro_conn.close()
        else:
            ro_conn = self._open_file_readonly_connection()
            try:
                ro_conn.execute("BEGIN;")
                try:
                    yield ro_conn
                finally:
                    if ro_conn.in_transaction:
                        try:
                            ro_conn.execute("ROLLBACK;")
                        except sqlite3.Error:
                            pass
            finally:
                ro_conn.close()

    def query_readonly(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Execute a read-only SQL query and return (columns, rows)."""
        with self.readonly_connection() as conn:
            cur = conn.execute(sql, params)
            columns = [desc[0] for desc in (cur.description or [])]
            rows = [dict(row) for row in cur.fetchall()]
            return columns, rows

    def get_attribution_rebuild_run(
        self, *, run_id: str | None = None, target_version: str | None = None
    ) -> dict[str, Any] | None:
        """Return persisted rebuild metadata without opening a second storage path."""
        if (run_id is None) == (target_version is None):
            raise ValueError("specify exactly one of run_id or target_version")
        key, value = (
            ("run_id", run_id) if run_id is not None
            else ("target_attribution_version", target_version)
        )
        try:
            _, rows = self.query_readonly(
                f"SELECT * FROM rsi_attribution_rebuild_run WHERE {key} = ?", (value,)
            )
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return None
            raise
        return rows[0] if rows else None

    def get_attribution_rebuild_rows(self, target_version: str) -> dict[str, list[dict[str, Any]]]:
        """Read a version's immutable attribution, DWS, and lineage snapshots."""
        with self.readonly_connection() as conn:
            snapshots = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM rsi_attribution_rebuild_snapshot
                    WHERE target_attribution_version = ?
                    ORDER BY skill_exposure_sk
                    """,
                    (target_version,),
                ).fetchall()
            ]
            dws_rows = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM rsi_attribution_rebuild_dws_snapshot
                    WHERE target_attribution_version = ?
                    ORDER BY event_date_cst, device_id, skill_version_sk,
                             model_harness_sk, privacy_tier, scope_id
                    """,
                    (target_version,),
                ).fetchall()
            ]
            lineage = [
                dict(row)
                for row in conn.execute(
                    """
                    SELECT * FROM rsi_attribution_rebuild_lineage
                    WHERE target_attribution_version = ?
                    ORDER BY skill_exposure_sk
                    """,
                    (target_version,),
                ).fetchall()
            ]
        return {"snapshots": snapshots, "dws_rows": dws_rows, "lineage": lineage}

    def get_active_attribution_version(self) -> dict[str, Any] | None:
        """Return the version gate used by trusted downstream discovery."""
        try:
            _, rows = self.query_readonly(
                "SELECT active_attribution_version, active_run_id "
                "FROM rsi_attribution_active_version WHERE singleton_id = 1"
            )
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return None
            raise
        return rows[0] if rows else None

    # =========================================================================
    # DIM Upserts
    # =========================================================================

    def ensure_device_if_absent(
        self,
        device_id: str,
        host_role: str = "primary",
        *,
        os_family: str = "unknown",
        timezone_name: str = "Asia/Shanghai",
        collection_status: str = "active",
        last_heartbeat_utc_ms: int | None = None,
        now_utc_ms: int | None = None,
    ) -> str:
        """Insert a device row ONLY if absent; never overwrite existing host_role or collection_status."""
        hb_ts = _require_exact_int(
            last_heartbeat_utc_ms, "last_heartbeat_utc_ms", allow_none=True, min_value=0
        )
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = _now_utc_ms() if now_opt is None else now_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO dim_device (
                    device_id, host_role, os_family, timezone_name,
                    collection_status, last_heartbeat_utc_ms,
                    created_at_utc_ms, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id,
                    host_role,
                    os_family,
                    timezone_name,
                    collection_status,
                    hb_ts,
                    ts,
                    ts,
                ),
            )
        return device_id

    def upsert_device(
        self,
        device_id: str,
        host_role: str | None = "primary",
        *,
        os_family: str | None = None,
        timezone_name: str | None = None,
        collection_status: str | None = None,
        last_heartbeat_utc_ms: int | None = None,
        now_utc_ms: int | None = None,
    ) -> str:
        hb_ts = _require_exact_int(
            last_heartbeat_utc_ms, "last_heartbeat_utc_ms", allow_none=True, min_value=0
        )
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = _now_utc_ms() if now_opt is None else now_opt
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT host_role, os_family, timezone_name, collection_status FROM dim_device WHERE device_id = ?",
                (device_id,),
            ).fetchone()
            eff_role = (
                host_role
                if host_role is not None
                else (str(existing["host_role"]) if existing is not None else "primary")
            )
            eff_os = (
                os_family
                if os_family is not None
                else (str(existing["os_family"]) if existing is not None else "unknown")
            )
            eff_tz = (
                timezone_name
                if timezone_name is not None
                else (str(existing["timezone_name"]) if existing is not None else "Asia/Shanghai")
            )
            eff_status = (
                collection_status
                if collection_status is not None
                else (str(existing["collection_status"]) if existing is not None else "active")
            )
            conn.execute(
                """
                INSERT INTO dim_device (
                    device_id, host_role, os_family, timezone_name,
                    collection_status, last_heartbeat_utc_ms,
                    created_at_utc_ms, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    host_role = excluded.host_role,
                    os_family = excluded.os_family,
                    timezone_name = excluded.timezone_name,
                    collection_status = excluded.collection_status,
                    last_heartbeat_utc_ms = COALESCE(excluded.last_heartbeat_utc_ms, dim_device.last_heartbeat_utc_ms),
                    updated_at_utc_ms = MAX(dim_device.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (
                    device_id,
                    eff_role,
                    eff_os,
                    eff_tz,
                    eff_status,
                    hb_ts,
                    ts,
                    ts,
                ),
            )
        return device_id

    def upsert_agent_host(
        self,
        agent_host: str,
        display_name: str,
        log_format: str = "jsonl",
        *,
        supports_skill_exposure: int = 1,
        supports_token_usage: int = 1,
        now_utc_ms: int | None = None,
    ) -> str:
        sup_skill = _require_exact_int(supports_skill_exposure, "supports_skill_exposure", min_value=0)
        sup_tok = _require_exact_int(supports_token_usage, "supports_token_usage", min_value=0)
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = _now_utc_ms() if now_opt is None else now_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO dim_agent_host (
                    agent_host, display_name, log_format,
                    supports_skill_exposure, supports_token_usage, created_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_host) DO UPDATE SET
                    display_name = excluded.display_name,
                    log_format = excluded.log_format,
                    supports_skill_exposure = excluded.supports_skill_exposure,
                    supports_token_usage = excluded.supports_token_usage
                """,
                (
                    agent_host,
                    display_name,
                    log_format,
                    sup_skill,
                    sup_tok,
                    ts,
                ),
            )
        return agent_host

    def upsert_repo(
        self,
        repo_id: str,
        repo_name: str,
        privacy_tier: str,
        *,
        default_branch: str = "main",
        is_active: int = 1,
        now_utc_ms: int | None = None,
    ) -> str:
        active_int = _require_exact_int(is_active, "is_active", min_value=0)
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = _now_utc_ms() if now_opt is None else now_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO dim_repo (
                    repo_id, repo_name, privacy_tier, default_branch,
                    is_active, created_at_utc_ms, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(repo_id) DO UPDATE SET
                    repo_name = excluded.repo_name,
                    privacy_tier = excluded.privacy_tier,
                    default_branch = excluded.default_branch,
                    is_active = excluded.is_active,
                    updated_at_utc_ms = MAX(dim_repo.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (repo_id, repo_name, privacy_tier, default_branch, active_int, ts, ts),
            )
        return repo_id

    def upsert_model_harness(
        self,
        harness_type: str,
        model_id: str,
        provider_family: str,
        *,
        reasoning_level: str = "default",
        now_utc_ms: int | None = None,
    ) -> int:
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = _now_utc_ms() if now_opt is None else now_opt
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT model_harness_sk
                FROM dim_model_harness
                WHERE harness_type = ? AND model_id = ?
                  AND provider_family = ? AND reasoning_level = ?
                """,
                (harness_type, model_id, provider_family, reasoning_level),
            ).fetchone()
            if row is not None:
                return int(row["model_harness_sk"])
            cur = conn.execute(
                """
                INSERT INTO dim_model_harness (
                    harness_type, model_id, provider_family, reasoning_level, created_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (harness_type, model_id, provider_family, reasoning_level, ts),
            )
            return int(cur.lastrowid)

    def upsert_skill_version_scd2(
        self,
        skill_slug: str,
        privacy_tier: str,
        scope_id: str,
        content_sha256: str,
        valid_from_utc_ms: int,
        *,
        git_commit_sha: str | None = None,
        token_budget_est: int | None = None,
        now_utc_ms: int | None = None,
    ) -> int:
        """Idempotent SCD Type 2 upsert: check active No-Op first, else close old at T and open new at T."""
        vf_ts = _require_exact_int(valid_from_utc_ms, "valid_from_utc_ms", min_value=0)
        assert vf_ts is not None
        tb_est = _require_exact_int(token_budget_est, "token_budget_est", allow_none=True, min_value=0)
        now_opt = _require_exact_int(now_utc_ms, "now_utc_ms", allow_none=True, min_value=0)
        ts = vf_ts if now_opt is None else now_opt
        valid_from_utc_ms = vf_ts
        token_budget_est = tb_est
        with self.transaction() as conn:
            # Step 1: Strict No-Op check on current active row
            active_same = conn.execute(
                """
                SELECT skill_version_sk
                FROM dim_skill_version
                WHERE skill_slug = ?
                  AND privacy_tier = ?
                  AND scope_id = ?
                  AND content_sha256 = ?
                  AND is_current = 1
                """,
                (skill_slug, privacy_tier, scope_id, content_sha256),
            ).fetchone()
            if active_same is not None:
                return int(active_same["skill_version_sk"])

            # Step 1b: Idempotent replay check for an already-closed exact historical version
            exact_hist = conn.execute(
                """
                SELECT skill_version_sk, content_sha256
                FROM dim_skill_version
                WHERE skill_slug = ?
                  AND privacy_tier = ?
                  AND scope_id = ?
                  AND valid_from_utc_ms = ?
                """,
                (skill_slug, privacy_tier, scope_id, valid_from_utc_ms),
            ).fetchone()
            if exact_hist is not None and exact_hist["content_sha256"] == content_sha256:
                return int(exact_hist["skill_version_sk"])

            # Step 2: Close existing current version at T, then open new version at T
            current_row = conn.execute(
                """
                SELECT skill_version_sk, valid_from_utc_ms
                FROM dim_skill_version
                WHERE skill_slug = ?
                  AND privacy_tier = ?
                  AND scope_id = ?
                  AND is_current = 1
                """,
                (skill_slug, privacy_tier, scope_id),
            ).fetchone()
            if current_row is not None:
                conn.execute(
                    """
                    UPDATE dim_skill_version
                    SET valid_to_utc_ms = ?, is_current = 0
                    WHERE skill_version_sk = ?
                    """,
                    (valid_from_utc_ms, int(current_row["skill_version_sk"])),
                )

            cur = conn.execute(
                """
                INSERT INTO dim_skill_version (
                    skill_slug, privacy_tier, scope_id, content_sha256,
                    git_commit_sha, token_budget_est,
                    valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?)
                """,
                (
                    skill_slug,
                    privacy_tier,
                    scope_id,
                    content_sha256,
                    git_commit_sha,
                    token_budget_est,
                    valid_from_utc_ms,
                    ts,
                ),
            )
            new_sk = int(cur.lastrowid)

            # Revalidate any exposures previously linked to the closed version at occurred_at >= valid_from
            if current_row is not None:
                old_sk = int(current_row["skill_version_sk"])
                affected = conn.execute(
                    """
                    SELECT DISTINCT event_date_cst
                    FROM fact_skill_exposure
                    WHERE skill_version_sk = ?
                      AND occurred_at_utc_ms >= ?
                    """,
                    (old_sk, valid_from_utc_ms),
                ).fetchall()
                if affected:
                    conn.execute(
                        """
                        UPDATE fact_skill_exposure
                        SET skill_version_sk = ?
                        WHERE skill_version_sk = ?
                          AND occurred_at_utc_ms >= ?
                        """,
                        (new_sk, old_sk, valid_from_utc_ms),
                    )
                    affected_dates = sorted(str(r["event_date_cst"]) for r in affected)
                    self.refresh_dws_skill_daily(
                        event_dates=affected_dates,
                        refreshed_at_utc_ms=ts,
                    )

            return new_sk

    def resolve_skill_version_as_of(
        self,
        skill_slug: str,
        privacy_tier: str,
        scope_id: str,
        occurred_at_utc_ms: int,
    ) -> int | None:
        """As-Of point-in-time join against dim_skill_version half-open interval [valid_from, valid_to)."""
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        row = self._conn.execute(
            """
            SELECT skill_version_sk
            FROM dim_skill_version
            WHERE skill_slug = ?
              AND privacy_tier = ?
              AND scope_id = ?
              AND valid_from_utc_ms <= ?
              AND (? < valid_to_utc_ms OR valid_to_utc_ms IS NULL)
            LIMIT 1
            """,
            (skill_slug, privacy_tier, scope_id, occ_ts, occ_ts),
        ).fetchone()
        return int(row["skill_version_sk"]) if row is not None else None

    def backfill_unknown_skill_exposures(
        self, skill_slug: str, privacy_tier: str, scope_id: str,
    ) -> list[str]:
        """Resolve only same-domain historical exposures within known version intervals."""
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT e.skill_exposure_sk, e.event_date_cst, v.skill_version_sk
                FROM fact_skill_exposure AS e
                JOIN dim_skill_version AS v
                  ON v.skill_slug = e.skill_slug
                 AND v.privacy_tier = e.privacy_tier AND v.scope_id = e.scope_id
                 AND v.valid_from_utc_ms <= e.occurred_at_utc_ms
                 AND (v.valid_to_utc_ms IS NULL OR e.occurred_at_utc_ms < v.valid_to_utc_ms)
                WHERE e.skill_slug = ? AND e.privacy_tier = ? AND e.scope_id = ?
                  AND e.skill_version_sk IS NULL
                  AND e.version_resolution_status = 'unknown_historical'
                """,
                (skill_slug, privacy_tier, scope_id),
            ).fetchall()
            conn.executemany(
                """UPDATE fact_skill_exposure
                   SET skill_version_sk = ?, version_resolution_status = 'resolved'
                   WHERE skill_exposure_sk = ?""",
                [(row["skill_version_sk"], row["skill_exposure_sk"]) for row in rows],
            )
            return sorted({str(row["event_date_cst"]) for row in rows})

    def upsert_rule(
        self,
        rule_id: str,
        skill_slug: str,
        rule_kind: str,
        privacy_tier: str,
        scope_id: str,
        *,
        active_flag: int = 1,
        introduced_at_utc_ms: int | None = None,
        updated_at_utc_ms: int | None = None,
    ) -> str:
        active_int = _require_exact_int(active_flag, "active_flag", min_value=0)
        intro_opt = _require_exact_int(
            introduced_at_utc_ms, "introduced_at_utc_ms", allow_none=True, min_value=0
        )
        intro_ts = _now_utc_ms() if intro_opt is None else intro_opt
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        upd_ts = intro_ts if upd_opt is None else upd_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO dim_rule (
                    rule_id, skill_slug, rule_kind, privacy_tier, scope_id,
                    active_flag, introduced_at_utc_ms, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    skill_slug = excluded.skill_slug,
                    rule_kind = excluded.rule_kind,
                    privacy_tier = excluded.privacy_tier,
                    scope_id = excluded.scope_id,
                    active_flag = excluded.active_flag,
                    updated_at_utc_ms = MAX(dim_rule.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (
                    rule_id,
                    skill_slug,
                    rule_kind,
                    privacy_tier,
                    scope_id,
                    active_int,
                    intro_ts,
                    upd_ts,
                ),
            )
        return rule_id

    def register_coverage_expectation(
        self,
        privacy_tier: str,
        scope_id: str,
        device_id: str,
        source_kind: str,
        metric_family: str,
        *,
        is_required: int = 1,
        created_at_utc_ms: int | None = None,
    ) -> None:
        req_int = _require_exact_int(is_required, "is_required", min_value=0)
        created_opt = _require_exact_int(
            created_at_utc_ms, "created_at_utc_ms", allow_none=True, min_value=0
        )
        ts = _now_utc_ms() if created_opt is None else created_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO dim_coverage_expectation (
                    privacy_tier, scope_id, device_id, source_kind,
                    metric_family, is_required, created_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(privacy_tier, scope_id, device_id, source_kind) DO UPDATE SET
                    metric_family = excluded.metric_family,
                    is_required = excluded.is_required
                """,
                (
                    privacy_tier,
                    scope_id,
                    device_id,
                    source_kind,
                    metric_family,
                    req_int,
                    ts,
                ),
            )

    def upsert_coverage_daily(
        self,
        event_date_cst: str,
        device_id: str,
        source_kind: str,
        privacy_tier: str,
        scope_id: str,
        coverage_status: str,
        *,
        files_expected: int = 1,
        files_ingested: int = 1,
        last_ingested_at_utc_ms: int | None = None,
        refreshed_at_utc_ms: int | None = None,
    ) -> None:
        f_exp = _require_exact_int(files_expected, "files_expected", min_value=0)
        f_ing = _require_exact_int(files_ingested, "files_ingested", min_value=0)
        last_ing = _require_exact_int(
            last_ingested_at_utc_ms, "last_ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ref_opt = _require_exact_int(
            refreshed_at_utc_ms, "refreshed_at_utc_ms", allow_none=True, min_value=0
        )
        ref_ts = (
            last_ing
            if ref_opt is None and last_ing is not None
            else (_now_utc_ms() if ref_opt is None else ref_opt)
        )
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO dws_collection_coverage_daily (
                    event_date_cst, device_id, source_kind, privacy_tier, scope_id,
                    coverage_status, files_expected, files_ingested,
                    last_ingested_at_utc_ms, refreshed_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_date_cst, device_id, source_kind, privacy_tier, scope_id) DO UPDATE SET
                    coverage_status = excluded.coverage_status,
                    files_expected = excluded.files_expected,
                    files_ingested = excluded.files_ingested,
                    last_ingested_at_utc_ms = COALESCE(
                        excluded.last_ingested_at_utc_ms,
                        dws_collection_coverage_daily.last_ingested_at_utc_ms
                    ),
                    refreshed_at_utc_ms = MAX(
                        dws_collection_coverage_daily.refreshed_at_utc_ms,
                        excluded.refreshed_at_utc_ms
                    )
                """,
                (
                    event_date_cst,
                    device_id,
                    source_kind,
                    privacy_tier,
                    scope_id,
                    coverage_status,
                    f_exp,
                    f_ing,
                    last_ing,
                    ref_ts,
                ),
            )

    # =========================================================================
    # ODS Clock, Watermark, Tuning, Batch & Generations
    # =========================================================================

    def sync_tuning_config(
        self,
        config: Mapping[str, Any],
        *,
        updated_at_utc_ms: int | None = None,
    ) -> str:
        """Sync tuning config (either flat SQL keys or rsi-tuning-config.schema.json structure) to ods_tuning_config."""
        jev_bounds = config.get("jevGreyZoneBounds", {})
        shadow = config.get("shadowPolicy", {})

        config_id = str(config.get("config_id") or config.get("configId") or "default-tuning")
        jev_grey_low = float(config.get("jev_grey_low", jev_bounds.get("low", 0.30)))
        jev_grey_high = float(config.get("jev_grey_high", jev_bounds.get("high", 0.70)))
        jev_min_margin = float(config.get("jev_min_margin", jev_bounds.get("minMargin", 0.25)))
        min_shadow_days = _require_exact_int(
            config.get("min_shadow_days", shadow.get("minShadowDays", 7)),
            "min_shadow_days",
            min_value=1,
        )
        max_shadow_days = _require_exact_int(
            config.get("max_shadow_days", shadow.get("maxShadowDays", 14)),
            "max_shadow_days",
            min_value=1,
        )
        min_shadow_samples = _require_exact_int(
            config.get("min_shadow_samples", shadow.get("minShadowSamples", 5)),
            "min_shadow_samples",
            min_value=1,
        )
        min_shadow_precision = float(config.get("min_shadow_precision", shadow.get("minPrecision", 0.85)))
        max_shadow_fp_rate = float(config.get("max_shadow_fp_rate", shadow.get("maxFalsePositiveRate", 0.10)))
        demote_fp_rate = float(config.get("demote_fp_rate", shadow.get("demoteFalsePositiveRate", 0.20)))
        demote_zero_hit_days = _require_exact_int(
            config.get("demote_zero_hit_days", shadow.get("demoteZeroHitDays", 30)),
            "demote_zero_hit_days",
            min_value=1,
        )
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        ts = (
            _require_exact_int(config["updatedAtUtcMs"], "updatedAtUtcMs", min_value=0)
            if upd_opt is None and "updatedAtUtcMs" in config
            else (_now_utc_ms() if upd_opt is None else upd_opt)
        )

        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ods_tuning_config (
                    config_row_id, config_id,
                    jev_grey_low, jev_grey_high, jev_min_margin,
                    min_shadow_days, max_shadow_days, min_shadow_samples,
                    min_shadow_precision, max_shadow_fp_rate,
                    demote_fp_rate, demote_zero_hit_days, updated_at_utc_ms
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(config_row_id) DO UPDATE SET
                    config_id = excluded.config_id,
                    jev_grey_low = excluded.jev_grey_low,
                    jev_grey_high = excluded.jev_grey_high,
                    jev_min_margin = excluded.jev_min_margin,
                    min_shadow_days = excluded.min_shadow_days,
                    max_shadow_days = excluded.max_shadow_days,
                    min_shadow_samples = excluded.min_shadow_samples,
                    min_shadow_precision = excluded.min_shadow_precision,
                    max_shadow_fp_rate = excluded.max_shadow_fp_rate,
                    demote_fp_rate = excluded.demote_fp_rate,
                    demote_zero_hit_days = excluded.demote_zero_hit_days,
                    updated_at_utc_ms = MAX(ods_tuning_config.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (
                    config_id,
                    jev_grey_low,
                    jev_grey_high,
                    jev_min_margin,
                    min_shadow_days,
                    max_shadow_days,
                    min_shadow_samples,
                    min_shadow_precision,
                    max_shadow_fp_rate,
                    demote_fp_rate,
                    demote_zero_hit_days,
                    ts,
                ),
            )
        return config_id

    def set_warehouse_clock(
        self,
        as_of_utc_ms: int,
        as_of_date_cst: str | None = None,
        *,
        updated_at_utc_ms: int | None = None,
    ) -> tuple[int, str]:
        as_of_ts = _require_exact_int(as_of_utc_ms, "as_of_utc_ms", min_value=0)
        assert as_of_ts is not None
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        date_cst = utc_ms_to_cst_date(as_of_ts) if as_of_date_cst is None else as_of_date_cst
        ts = as_of_ts if upd_opt is None else upd_opt
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ods_warehouse_clock (
                    clock_id, as_of_utc_ms, as_of_date_cst, updated_at_utc_ms
                ) VALUES (1, ?, ?, ?)
                ON CONFLICT(clock_id) DO UPDATE SET
                    as_of_utc_ms = excluded.as_of_utc_ms,
                    as_of_date_cst = excluded.as_of_date_cst,
                    updated_at_utc_ms = excluded.updated_at_utc_ms
                """,
                (as_of_ts, date_cst, ts),
            )
        return as_of_ts, date_cst

    def advance_sealed_watermark(
        self,
        sealed_utc_ms: int,
        *,
        updated_at_utc_ms: int | None = None,
    ) -> int:
        """Advance monotonic ods_sealed_watermark. Rewinding raises sqlite3.IntegrityError via trigger."""
        sealed_ts = _require_exact_int(sealed_utc_ms, "sealed_utc_ms", min_value=0)
        assert sealed_ts is not None
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        ts = sealed_ts if upd_opt is None else upd_opt
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT sealed_utc_ms FROM ods_sealed_watermark WHERE watermark_id = 1"
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO ods_sealed_watermark (watermark_id, sealed_utc_ms, updated_at_utc_ms)
                    VALUES (1, ?, ?)
                    """,
                    (sealed_ts, ts),
                )
            elif int(existing["sealed_utc_ms"]) == sealed_ts:
                return sealed_ts
            else:
                conn.execute(
                    """
                    UPDATE ods_sealed_watermark
                    SET sealed_utc_ms = ?, updated_at_utc_ms = ?
                    WHERE watermark_id = 1
                    """,
                    (sealed_ts, ts),
                )
        return sealed_ts

    def ensure_ingest_batch(
        self,
        batch_id: str,
        device_id: str,
        collector_name: str,
        collector_version: str,
        started_at_utc_ms: int,
        *,
        status: str = "running",
        finished_at_utc_ms: int | None = None,
        files_scanned: int = 0,
        records_upserted: int = 0,
        error_summary: str | None = None,
    ) -> str:
        """Idempotently create or update an ods_ingest_batch without mutating immutable start columns."""
        start_ts = _require_exact_int(started_at_utc_ms, "started_at_utc_ms", min_value=0)
        fin_ts = _require_exact_int(
            finished_at_utc_ms, "finished_at_utc_ms", allow_none=True, min_value=0
        )
        f_scanned = _require_exact_int(files_scanned, "files_scanned", min_value=0)
        rec_ups = _require_exact_int(records_upserted, "records_upserted", min_value=0)
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT batch_id, device_id FROM ods_ingest_batch WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO ods_ingest_batch (
                        batch_id, device_id, collector_name, collector_version,
                        started_at_utc_ms, finished_at_utc_ms, status,
                        files_scanned, records_upserted, error_summary
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        batch_id,
                        device_id,
                        collector_name,
                        collector_version,
                        start_ts,
                        fin_ts,
                        status,
                        f_scanned,
                        rec_ups,
                        error_summary,
                    ),
                )
            else:
                if str(existing["device_id"]) != str(device_id):
                    raise ValueError(
                        f"Ingest batch device_id mismatch for batch_id={batch_id!r}: "
                        f"existing={existing['device_id']!r} vs incoming={device_id!r}"
                    )
                conn.execute(
                    """
                    UPDATE ods_ingest_batch
                    SET finished_at_utc_ms = COALESCE(?, finished_at_utc_ms),
                        status = ?,
                        files_scanned = MAX(files_scanned, ?),
                        records_upserted = MAX(records_upserted, ?),
                        error_summary = COALESCE(?, error_summary)
                    WHERE batch_id = ?
                    """,
                    (
                        fin_ts,
                        status,
                        f_scanned,
                        rec_ups,
                        error_summary,
                        batch_id,
                    ),
                )
        return batch_id

    def register_source_generation(
        self,
        device_id: str,
        source_kind: str,
        source_natural_key: str,
        first_line_sha256: str,
        pointer_uri: str,
        first_batch_id: str,
        *,
        agent_host: str | None = None,
        file_inode_token: str = "inode-1",
        generation_token: str = "gen-1",
        last_known_size_bytes: int = 0,
        first_seen_utc_ms: int | None = None,
        retention_status: str = "available",
    ) -> int:
        size_bytes = _require_exact_int(last_known_size_bytes, "last_known_size_bytes", min_value=0)
        assert size_bytes is not None
        first_seen_opt = _require_exact_int(
            first_seen_utc_ms, "first_seen_utc_ms", allow_none=True, min_value=0
        )
        ts = _now_utc_ms() if first_seen_opt is None else first_seen_opt
        if retention_status not in _RETENTION_RANK:
            raise ValueError(f"Invalid retention_status: {retention_status!r}")
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT generation_id, last_known_size_bytes, retention_status
                FROM ods_source_generation
                WHERE device_id = ?
                  AND source_kind = ?
                  AND source_natural_key = ?
                  AND first_line_sha256 = ?
                  AND generation_token = ?
                """,
                (device_id, source_kind, source_natural_key, first_line_sha256, generation_token),
            ).fetchone()
            if row is not None:
                gen_id = int(row["generation_id"])
                existing_retention = str(row["retention_status"])
                if _RETENTION_RANK[retention_status] < _RETENTION_RANK[existing_retention]:
                    raise ValueError(
                        f"Cannot reverse retention_status from {existing_retention!r} to "
                        f"{retention_status!r} on generation_id={gen_id}"
                    )
                new_size = max(int(row["last_known_size_bytes"]), size_bytes)
                conn.execute(
                    """
                    UPDATE ods_source_generation
                    SET last_known_size_bytes = ?, retention_status = ?
                    WHERE generation_id = ?
                    """,
                    (new_size, retention_status, gen_id),
                )
                return gen_id

            cur = conn.execute(
                """
                INSERT INTO ods_source_generation (
                    device_id, source_kind, agent_host, source_natural_key,
                    first_line_sha256, file_inode_token, generation_token,
                    pointer_uri, last_known_size_bytes, first_seen_utc_ms,
                    retention_status, first_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id,
                    source_kind,
                    agent_host,
                    source_natural_key,
                    first_line_sha256,
                    file_inode_token,
                    generation_token,
                    pointer_uri,
                    size_bytes,
                    ts,
                    retention_status,
                    first_batch_id,
                ),
            )
            return int(cur.lastrowid)

    def upsert_ingest_watermark(
        self,
        device_id: str,
        source_kind: str,
        source_natural_key: str,
        current_generation_id: int,
        last_batch_id: str,
        *,
        watermark_byte_offset: int = 0,
        consumed_prefix_sha256: str | None = None,
        file_mtime_epoch_ms: int = 0,
        collection_status: str = "ok",
        updated_at_utc_ms: int | None = None,
    ) -> None:
        cur_gid = _require_exact_int(current_generation_id, "current_generation_id", min_value=1)
        assert cur_gid is not None
        wm_off = _require_exact_int(watermark_byte_offset, "watermark_byte_offset", min_value=0)
        assert wm_off is not None
        mtime_ms = _require_exact_int(file_mtime_epoch_ms, "file_mtime_epoch_ms", min_value=0)
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        ts = _now_utc_ms() if upd_opt is None else upd_opt
        with self.transaction() as conn:
            target_gen = conn.execute(
                """
                SELECT generation_id, retention_status
                FROM ods_source_generation
                WHERE generation_id = ?
                  AND device_id = ?
                  AND source_kind = ?
                  AND source_natural_key = ?
                """,
                (cur_gid, device_id, source_kind, source_natural_key),
            ).fetchone()
            if target_gen is None:
                raise ValueError(
                    f"Target source generation {cur_gid} not found for "
                    f"({device_id!r}, {source_kind!r}, {source_natural_key!r})"
                )
            target_retention = str(target_gen["retention_status"])

            existing_wm = conn.execute(
                """
                SELECT current_generation_id, watermark_byte_offset
                FROM ods_ingest_watermark
                WHERE device_id = ? AND source_kind = ? AND source_natural_key = ?
                """,
                (device_id, source_kind, source_natural_key),
            ).fetchone()

            if existing_wm is not None:
                prev_gen_id = int(existing_wm["current_generation_id"])
                prev_offset = int(existing_wm["watermark_byte_offset"])
                if prev_gen_id == cur_gid:
                    if wm_off < prev_offset:
                        raise ValueError(
                            f"Cannot rewind watermark_byte_offset from {prev_offset} to "
                            f"{wm_off} within generation_id={cur_gid}"
                        )
                else:
                    if cur_gid < prev_gen_id:
                        raise ValueError(
                            f"Cannot rewind watermark from generation_id={prev_gen_id} "
                            f"to older generation_id={cur_gid}"
                        )
                    if target_retention in ("rotated", "purged"):
                        raise ValueError(
                            f"Cannot switch watermark to retired generation_id={cur_gid} "
                            f"(retention_status={target_retention!r})"
                        )
                    # Atomically retire prior generation in the same transaction
                    conn.execute(
                        """
                        UPDATE ods_source_generation
                        SET retention_status = 'rotated'
                        WHERE generation_id = ? AND retention_status = 'available'
                        """,
                        (prev_gen_id,),
                    )
            else:
                if target_retention in ("rotated", "purged"):
                    raise ValueError(
                        f"Cannot initialize watermark on retired generation_id={cur_gid} "
                        f"(retention_status={target_retention!r})"
                    )

            conn.execute(
                """
                INSERT INTO ods_ingest_watermark (
                    device_id, source_kind, source_natural_key,
                    current_generation_id, watermark_byte_offset,
                    consumed_prefix_sha256, file_mtime_epoch_ms,
                    collection_status, last_batch_id, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, source_kind, source_natural_key) DO UPDATE SET
                    current_generation_id = excluded.current_generation_id,
                    watermark_byte_offset = excluded.watermark_byte_offset,
                    consumed_prefix_sha256 = excluded.consumed_prefix_sha256,
                    file_mtime_epoch_ms = excluded.file_mtime_epoch_ms,
                    collection_status = excluded.collection_status,
                    last_batch_id = excluded.last_batch_id,
                    updated_at_utc_ms = MAX(ods_ingest_watermark.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (
                    device_id,
                    source_kind,
                    source_natural_key,
                    cur_gid,
                    wm_off,
                    consumed_prefix_sha256,
                    mtime_ms,
                    collection_status,
                    last_batch_id,
                    ts,
                ),
            )

    def retire_source_generation_on_rotation(
        self,
        device_id: str,
        source_kind: str,
        source_natural_key: str,
        last_batch_id: str,
        *,
        updated_at_utc_ms: int | None = None,
    ) -> int:
        """Atomically retire any 'available' generation for a source upon rotation to an empty/partial file,
        without creating a provisional empty generation or rewinding the prior generation's watermark offset."""
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        ts = _now_utc_ms() if upd_opt is None else upd_opt
        with self.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ods_source_generation
                SET retention_status = 'rotated'
                WHERE device_id = ?
                  AND source_kind = ?
                  AND source_natural_key = ?
                  AND retention_status = 'available'
                """,
                (device_id, source_kind, source_natural_key),
            )
            retired_count = int(cur.rowcount)
            conn.execute(
                """
                UPDATE ods_ingest_watermark
                SET collection_status = 'rotated',
                    last_batch_id = ?,
                    updated_at_utc_ms = MAX(updated_at_utc_ms, ?)
                WHERE device_id = ?
                  AND source_kind = ?
                  AND source_natural_key = ?
                """,
                (last_batch_id, ts, device_id, source_kind, source_natural_key),
            )
            return retired_count

    def update_watermark_collection_status(
        self,
        device_id: str,
        source_kind: str,
        source_natural_key: str,
        collection_status: str,
        last_batch_id: str,
        *,
        updated_at_utc_ms: int | None = None,
    ) -> int:
        """Update ods_ingest_watermark.collection_status for an existing source without registering
        or reviving any generation (used when a source is missing, permission_denied, or retired)."""
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        ts = _now_utc_ms() if upd_opt is None else upd_opt
        with self.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ods_ingest_watermark
                SET collection_status = ?,
                    last_batch_id = ?,
                    updated_at_utc_ms = MAX(updated_at_utc_ms, ?)
                WHERE device_id = ?
                  AND source_kind = ?
                  AND source_natural_key = ?
                """,
                (collection_status, last_batch_id, ts, device_id, source_kind, source_natural_key),
            )
            return int(cur.rowcount)

    # =========================================================================
    # DWD Atomic Fact Upserts
    # =========================================================================

    def record_evidence_bundle(
        self,
        bundle_json: str,
        ingest_batch_id: str,
        *,
        promotion_proof: object | None = None,
        source_session_sk: int | None = None,
    ) -> str:
        """Register a PrivacyGuard-promoted EvidenceBundle with verified proof and live session check."""
        if (
            not isinstance(bundle_json, str)
            or not bundle_json.strip()
            or self._promotion_verifier is None
            or promotion_proof is None
            or self._promotion_verifier(bundle_json, promotion_proof) is not True
        ):
            raise PermissionError(
                "RG-01 promotion proof required and must verify against canonical bundle_json"
            )
        if source_session_sk is not None and (
            type(source_session_sk) is not int or source_session_sk <= 0
        ):
            raise ValueError(
                f"source_session_sk must be a positive exact int or None, got {source_session_sk!r}"
            )
        try:
            payload = json.loads(bundle_json)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ValueError(f"bundle_json must be a valid JSON object: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("bundle_json must decode to a JSON object")

        evidence_bundle_id = payload.get("bundleId")
        eval_kind = payload.get("evalKind")
        privacy_tier = payload.get("privacyTier")
        scope_id = payload.get("scopeId")
        bundle_device_id = payload.get("deviceId")
        assembled_at_utc_ms = payload.get("assembledAtUtcMs")

        for field_name, val in (
            ("bundleId", evidence_bundle_id),
            ("evalKind", eval_kind),
            ("privacyTier", privacy_tier),
            ("scopeId", scope_id),
            ("deviceId", bundle_device_id),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"bundle_json.{field_name} must be a non-empty string")
        if type(assembled_at_utc_ms) is not int or assembled_at_utc_ms < 0:
            raise ValueError(
                f"bundle_json.assembledAtUtcMs must be a non-negative exact int, got {assembled_at_utc_ms!r}"
            )

        zero_pii_verified = 1 if payload.get("zeroPiiVerified") is True else 0
        if zero_pii_verified != 1:
            raise PermissionError(
                "RG-01 promotion proof required: verified bundle_json must have zeroPiiVerified=True"
            )
        evidence_complete = 1 if payload.get("evidenceComplete") is True else 0
        scorable = 1 if payload.get("scorable") is True else 0

        artifacts = payload.get("artifacts")
        raw_ptrs = artifacts.get("rawPointers") if isinstance(artifacts, dict) else None
        raw_pointer_count = len(raw_ptrs) if isinstance(raw_ptrs, list) else 0
        bundle_sha256 = hashlib.sha256(bundle_json.encode("utf-8")).hexdigest()

        with self.transaction() as conn:
            batch_row = conn.execute(
                "SELECT device_id FROM ods_ingest_batch WHERE batch_id = ?",
                (ingest_batch_id,),
            ).fetchone()
            if batch_row is None:
                raise ValueError(f"Unknown ingest_batch_id: {ingest_batch_id!r}")
            if str(batch_row["device_id"]) != bundle_device_id:
                raise ValueError(
                    f"Bundle deviceId {bundle_device_id!r} does not match ingest_batch_id "
                    f"{ingest_batch_id!r} owner {batch_row['device_id']!r}"
                )

            resolved_session_sk = source_session_sk
            sess_row = None
            dossier = payload.get("dossier")
            if isinstance(dossier, dict) and dossier.get("sessionKey") is not None:
                skey = dossier.get("sessionKey")
                if not isinstance(skey, dict):
                    raise ValueError("bundle_json.dossier.sessionKey must be a JSON object")
                s_dev = skey.get("deviceId")
                s_host = skey.get("agentHost")
                s_ext = skey.get("externalSessionId")
                if not (
                    isinstance(s_dev, str)
                    and s_dev.strip()
                    and isinstance(s_host, str)
                    and s_host.strip()
                    and isinstance(s_ext, str)
                    and s_ext.strip()
                ):
                    raise ValueError(
                        "bundle_json.dossier.sessionKey requires non-empty deviceId, agentHost, and externalSessionId"
                    )
                s_row = conn.execute(
                    """
                    SELECT session_sk, device_id, privacy_tier, scope_id, span_truncated, source_generation_id
                    FROM fact_session
                    WHERE device_id = ? AND agent_host = ? AND external_session_id = ?
                    """,
                    (s_dev, s_host, s_ext),
                ).fetchone()
                if s_row is None:
                    raise ValueError(
                        f"Referenced source session ({s_dev!r}, {s_host!r}, {s_ext!r}) "
                        "does not exist in fact_session"
                    )
                dossier_session_sk = int(s_row["session_sk"])
                if resolved_session_sk is not None and resolved_session_sk != dossier_session_sk:
                    raise ValueError(
                        f"Explicit source_session_sk={resolved_session_sk} conflicts with "
                        f"dossier.sessionKey session_sk={dossier_session_sk}"
                    )
                resolved_session_sk = dossier_session_sk
                sess_row = s_row
            elif resolved_session_sk is not None:
                sess_row = conn.execute(
                    """
                    SELECT session_sk, device_id, privacy_tier, scope_id, span_truncated, source_generation_id
                    FROM fact_session
                    WHERE session_sk = ?
                    """,
                    (resolved_session_sk,),
                ).fetchone()
                if sess_row is None:
                    raise ValueError(
                        f"Referenced source_session_sk={resolved_session_sk} does not exist in fact_session"
                    )

            if sess_row is not None:
                sess_device_id = str(sess_row["device_id"])
                sess_privacy_tier = str(sess_row["privacy_tier"])
                sess_scope_id = str(sess_row["scope_id"])
                if (
                    sess_device_id != bundle_device_id
                    or sess_privacy_tier != privacy_tier
                    or sess_scope_id != scope_id
                ):
                    raise ValueError(
                        f"Source session classification no longer matches bundle {evidence_bundle_id!r}: "
                        f"session=({sess_device_id!r}, {sess_privacy_tier!r}, {sess_scope_id!r}) "
                        f"vs bundle=({bundle_device_id!r}, {privacy_tier!r}, {scope_id!r})"
                    )
                if int(sess_row["span_truncated"]) == 1 and (
                    evidence_complete == 1 or scorable == 1
                ):
                    raise ValueError(
                        f"Cannot register complete or scorable bundle {evidence_bundle_id!r} "
                        f"for truncated interleaved session {resolved_session_sk} (span_truncated=1)"
                    )

            # Validate pointer lineage across BOTH dossier.rawPointers AND artifacts.rawPointers
            pointer_containers: list[tuple[str, Any]] = []
            if isinstance(dossier, dict) and dossier.get("rawPointers") is not None:
                pointer_containers.append(("dossier.rawPointers", dossier.get("rawPointers")))
            if isinstance(artifacts, dict) and artifacts.get("rawPointers") is not None:
                pointer_containers.append(("artifacts.rawPointers", artifacts.get("rawPointers")))

            def _gen_shared_with_quarantined_session(gid: int) -> bool:
                q_perm = conn.execute(
                    "SELECT 1 FROM ods_generation_quarantine WHERE generation_id = ? LIMIT 1",
                    (gid,),
                ).fetchone()
                if q_perm is not None:
                    return True
                q_row = conn.execute(
                    """
                    SELECT 1
                    FROM fact_session AS s
                    WHERE s.scope_id = 'work_quarantine'
                      AND (
                          s.source_generation_id = ?
                          OR EXISTS (
                              SELECT 1 FROM fact_tool_event AS te
                              WHERE te.session_sk = s.session_sk
                                AND te.source_generation_id = ?
                          )
                          OR EXISTS (
                              SELECT 1 FROM fact_skill_exposure AS se
                              WHERE se.session_sk = s.session_sk
                                AND se.source_generation_id = ?
                          )
                      )
                    LIMIT 1
                    """,
                    (gid, gid, gid),
                ).fetchone()
                return q_row is not None

            allowed_gen_ids: set[int] = set()
            allowed_slices: set[tuple[int, int, int, str]] = set()
            allowed_gen_rows: dict[int, tuple[str, str, str]] = {}
            if resolved_session_sk is not None:
                for table_name in ("fact_session", "fact_tool_event", "fact_skill_exposure"):
                    for row in conn.execute(
                        f"""
                        SELECT source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256
                        FROM {table_name}
                        WHERE session_sk = ? AND source_generation_id IS NOT NULL
                        """,
                        (resolved_session_sk,),
                    ).fetchall():
                        gid = row["source_generation_id"]
                        b_start = row["byte_offset_start"]
                        b_end = row["byte_offset_end"]
                        if (
                            type(gid) is not int
                            or type(b_start) is not int
                            or type(b_end) is not int
                        ):
                            continue
                        allowed_gen_ids.add(gid)
                        allowed_slices.add(
                            (
                                gid,
                                b_start,
                                b_end,
                                str(row["excerpt_sha256"]),
                            )
                        )
                if allowed_gen_ids:
                    placeholders = ",".join("?" for _ in allowed_gen_ids)
                    for grow in conn.execute(
                        f"""
                        SELECT generation_id, device_id, pointer_uri, retention_status
                        FROM ods_source_generation
                        WHERE generation_id IN ({placeholders})
                        """,
                        tuple(sorted(allowed_gen_ids)),
                    ).fetchall():
                        gid = int(grow["generation_id"])
                        g_dev = str(grow["device_id"])
                        g_uri = str(grow["pointer_uri"])
                        g_ret = str(grow["retention_status"])
                        allowed_gen_rows[gid] = (g_dev, g_uri, g_ret)

            for container_name, ptr_list in pointer_containers:
                if not isinstance(ptr_list, list):
                    raise ValueError(
                        f"bundle_json.{container_name} must be a list of pointer objects"
                    )
                for ptr in ptr_list:
                    if not isinstance(ptr, dict):
                        raise ValueError(
                            f"bundle_json.{container_name} contains non-object pointer"
                        )
                    raw_gid = ptr.get("sourceGenerationId")
                    ptr_uri = ptr.get("pointerUri")
                    if resolved_session_sk is not None:
                        gen_int = _parse_canonical_generation_id(raw_gid)
                        if gen_int is None or gen_int not in allowed_gen_ids:
                            raise ValueError(
                                f"Cross-session pointer rejected in single-session evidence bundle "
                                f"{evidence_bundle_id!r}: {container_name} sourceGenerationId={raw_gid!r} "
                                f"does not belong to session_sk={resolved_session_sk}"
                            )
                        gen_info = allowed_gen_rows.get(gen_int)
                        if gen_info is None:
                            raise ValueError(
                                f"Cross-session pointer rejected in single-session evidence bundle "
                                f"{evidence_bundle_id!r}: generation {gen_int} not found in ods_source_generation"
                            )
                        gen_dev, gen_uri, gen_ret = gen_info
                        if gen_ret != "available":
                            raise ValueError(
                                f"Referenced pointer generation is no longer available "
                                f"(evidence_bundle_id={evidence_bundle_id!r}, {container_name}, "
                                f"generation_id={gen_int}, retention_status={gen_ret!r})"
                            )
                        if gen_dev != bundle_device_id:
                            raise ValueError(
                                f"Cross-session pointer rejected in single-session evidence bundle "
                                f"{evidence_bundle_id!r}: generation {gen_int} device_id {gen_dev!r} "
                                f"does not match bundle deviceId {bundle_device_id!r}"
                            )
                        if not isinstance(ptr_uri, str) or ptr_uri.strip() != gen_uri:
                            raise ValueError(
                                f"Cross-session pointer rejected in single-session evidence bundle "
                                f"{evidence_bundle_id!r}: {container_name} pointerUri={ptr_uri!r} "
                                f"does not match verified generation {gen_int} URI {gen_uri!r}"
                            )
                        if _gen_shared_with_quarantined_session(gen_int):
                            raise ValueError(
                                f"Cross-session pointer rejected in single-session evidence bundle "
                                f"{evidence_bundle_id!r}: generation {gen_int} is shared with a quarantined session"
                            )
                        byte_start = ptr.get("byteStart")
                        byte_end = ptr.get("byteEnd")
                        if byte_start is None or byte_end is None:
                            raise ValueError(
                                f"Line-only pointers are not permitted for session-bound evidence bundles "
                                f"({evidence_bundle_id!r}, {container_name}); byteStart and byteEnd are required"
                            )
                        content_sha = ptr.get("contentSha256")
                        if (
                            type(byte_start) is not int
                            or type(byte_end) is not int
                            or byte_start < 0
                            or byte_end < byte_start
                            or not isinstance(content_sha, str)
                            or (gen_int, byte_start, byte_end, content_sha) not in allowed_slices
                        ):
                            raise ValueError(
                                f"Pointer slice not owned by source session {resolved_session_sk} "
                                f"in evidence bundle {evidence_bundle_id!r}: {container_name} "
                                f"(gen={gen_int}, byteStart={byte_start!r}, byteEnd={byte_end!r}, "
                                f"contentSha256={content_sha!r})"
                            )
                        line_start = ptr.get("lineStart")
                        line_end = ptr.get("lineEnd")
                        if line_start is not None or line_end is not None:
                            raise ValueError(
                                f"Unverified line coordinates are not permitted on byte-verified "
                                f"session-bound pointers in evidence bundle {evidence_bundle_id!r}: "
                                f"{container_name} (lineStart={line_start!r}, lineEnd={line_end!r})"
                            )
                    elif isinstance(ptr_uri, str) and ptr_uri.startswith("rsi-source://"):
                        gen_int = _parse_canonical_generation_id(raw_gid)
                        if gen_int is None:
                            raise ValueError(
                                f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                f"rsi-source:// pointer contains non-canonical sourceGenerationId={raw_gid!r}"
                            )
                        g_row = conn.execute(
                            "SELECT device_id, pointer_uri, retention_status FROM ods_source_generation WHERE generation_id = ?",
                            (gen_int,),
                        ).fetchone()
                        if g_row is None:
                            raise ValueError(
                                f"Referenced rsi-source:// generation does not exist in ODS "
                                f"(evidence_bundle_id={evidence_bundle_id!r}, {container_name}, "
                                f"generation_id={gen_int})"
                            )
                        if str(g_row["device_id"]) != bundle_device_id:
                            raise ValueError(
                                f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                f"generation {gen_int} device_id {g_row['device_id']!r} "
                                f"does not match bundle deviceId {bundle_device_id!r}"
                            )
                        if str(g_row["pointer_uri"]) != ptr_uri:
                            raise ValueError(
                                f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                f"pointerUri={ptr_uri!r} does not match verified generation {gen_int} "
                                f"URI {g_row['pointer_uri']!r}"
                            )
                        if str(g_row["retention_status"]) != "available":
                            raise ValueError(
                                f"Referenced pointer generation is no longer available "
                                f"(evidence_bundle_id={evidence_bundle_id!r}, {container_name}, "
                                f"generation_id={gen_int}, retention_status={g_row['retention_status']!r})"
                            )
                        if _gen_shared_with_quarantined_session(gen_int):
                            raise ValueError(
                                f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                f"generation {gen_int} is shared with a quarantined session"
                            )
                    elif raw_gid is not None:
                        gen_int = _parse_canonical_generation_id(raw_gid)
                        if gen_int is None:
                            raise ValueError(
                                f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                f"contains non-canonical sourceGenerationId={raw_gid!r}"
                            )
                        g_row = conn.execute(
                            "SELECT device_id, retention_status FROM ods_source_generation WHERE generation_id = ?",
                            (gen_int,),
                        ).fetchone()
                        if g_row is not None:
                            if str(g_row["device_id"]) != bundle_device_id:
                                raise ValueError(
                                    f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                    f"generation {gen_int} device_id {g_row['device_id']!r} "
                                    f"does not match bundle deviceId {bundle_device_id!r}"
                                )
                            if str(g_row["retention_status"]) != "available":
                                raise ValueError(
                                    f"Referenced pointer generation is no longer available "
                                    f"(evidence_bundle_id={evidence_bundle_id!r}, {container_name}, "
                                    f"generation_id={gen_int}, retention_status={g_row['retention_status']!r})"
                                )
                            if _gen_shared_with_quarantined_session(gen_int):
                                raise ValueError(
                                    f"Evidence bundle {evidence_bundle_id!r} {container_name} "
                                    f"generation {gen_int} is shared with a quarantined session"
                                )

            if sess_row is not None and sess_row["source_generation_id"] is not None:
                sess_gen_id = int(sess_row["source_generation_id"])
                q_sess_gen = conn.execute(
                    "SELECT 1 FROM ods_generation_quarantine WHERE generation_id = ? LIMIT 1",
                    (sess_gen_id,),
                ).fetchone()
                if q_sess_gen is not None:
                    raise ValueError(
                        f"Bound session belongs to quarantined generation {sess_gen_id} "
                        f"(evidence_bundle_id={evidence_bundle_id!r}, session_sk={resolved_session_sk})"
                    )
                sess_gen_row = conn.execute(
                    "SELECT retention_status FROM ods_source_generation WHERE generation_id = ?",
                    (sess_gen_id,),
                ).fetchone()
                if sess_gen_row is None or str(sess_gen_row["retention_status"]) != "available":
                    ret_status = None if sess_gen_row is None else sess_gen_row["retention_status"]
                    raise ValueError(
                        f"Bound session generation is no longer available "
                        f"(evidence_bundle_id={evidence_bundle_id!r}, session_sk={resolved_session_sk}, "
                        f"generation_id={sess_gen_id}, retention_status={ret_status!r})"
                    )

            conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence_bundle_id,
                    eval_kind,
                    privacy_tier,
                    scope_id,
                    zero_pii_verified,
                    evidence_complete,
                    scorable,
                    raw_pointer_count,
                    bundle_sha256,
                    bundle_json,
                    assembled_at_utc_ms,
                    ingest_batch_id,
                    resolved_session_sk,
                ),
            )
            return evidence_bundle_id

    def upsert_session(
        self,
        device_id: str,
        agent_host: str,
        external_session_id: str,
        privacy_tier: str,
        scope_id: str,
        model_harness_sk: int,
        started_at_utc_ms: int,
        source_generation_id: int,
        excerpt_sha256: str,
        ingest_batch_id: str,
        *,
        repo_id: str | None = None,
        ended_at_utc_ms: int | None = None,
        ingested_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
        is_bare_chat: int = 0,
        topic_cluster: str | None = None,
        turn_count: int = 0,
        total_input_tokens: int = 0,
        total_output_tokens: int = 0,
        byte_offset_start: int = 0,
        byte_offset_end: int = 0,
        span_truncated: int = 0,
        updated_at_utc_ms: int | None = None,
    ) -> int:
        started_ts = _require_exact_int(started_at_utc_ms, "started_at_utc_ms", min_value=0)
        assert started_ts is not None
        mh_sk = _require_exact_int(model_harness_sk, "model_harness_sk", min_value=1)
        assert mh_sk is not None
        src_gen_id = _require_exact_int(source_generation_id, "source_generation_id", min_value=1)
        assert src_gen_id is not None
        model_harness_sk = mh_sk
        source_generation_id = src_gen_id
        ended_ts = _require_exact_int(
            ended_at_utc_ms, "ended_at_utc_ms", allow_none=True, min_value=0
        )
        ing_opt = _require_exact_int(
            ingested_at_utc_ms, "ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ing_ts = started_ts if ing_opt is None else ing_opt
        upd_opt = _require_exact_int(
            updated_at_utc_ms, "updated_at_utc_ms", allow_none=True, min_value=0
        )
        upd_ts = ing_ts if upd_opt is None else upd_opt
        bare_chat = _require_exact_int(is_bare_chat, "is_bare_chat", min_value=0)
        t_count = _require_exact_int(turn_count, "turn_count", min_value=0)
        in_tok = _require_exact_int(total_input_tokens, "total_input_tokens", min_value=0)
        out_tok = _require_exact_int(total_output_tokens, "total_output_tokens", min_value=0)
        b_start = _require_exact_int(byte_offset_start, "byte_offset_start", min_value=0)
        b_end = _require_exact_int(byte_offset_end, "byte_offset_end", min_value=0)
        s_trunc = _require_exact_int(span_truncated, "span_truncated", min_value=0)
        date_cst = utc_ms_to_cst_date(started_ts) if event_date_cst is None else event_date_cst
        with self.transaction() as conn:
            existing = conn.execute(
                """
                SELECT session_sk, privacy_tier, scope_id, model_harness_sk,
                       source_generation_id, span_truncated
                FROM fact_session
                WHERE device_id = ? AND agent_host = ? AND external_session_id = ?
                """,
                (device_id, agent_host, external_session_id),
            ).fetchone()
            is_quarantine_downgrade = False
            if existing is not None:
                ex_tier = str(existing["privacy_tier"])
                ex_scope = str(existing["scope_id"])
                if (ex_tier, ex_scope) != (privacy_tier, scope_id):
                    if (
                        ex_scope != "work_quarantine"
                        and privacy_tier == "work"
                        and scope_id == "work_quarantine"
                    ):
                        is_quarantine_downgrade = True
                        sess_sk_pre = int(existing["session_sk"])
                        # Collect ALL evidence_bundle_ids linked to this session BEFORE detaching
                        # derived rows, and atomically revoke them in the same transaction.
                        bundles_to_revoke: set[str] = set()
                        for r in conn.execute(
                            """
                            SELECT DISTINCT evidence_bundle_id
                            FROM fact_scorer_judgement
                            WHERE session_sk = ? AND evidence_bundle_id IS NOT NULL
                            """,
                            (sess_sk_pre,),
                        ).fetchall():
                            bundles_to_revoke.add(str(r["evidence_bundle_id"]))
                        for r in conn.execute(
                            """
                            SELECT DISTINCT evidence_bundle_id
                            FROM dwd_evidence_bundle
                            WHERE source_session_sk = ? AND is_revoked = 0
                            """,
                            (sess_sk_pre,),
                        ).fetchall():
                            bundles_to_revoke.add(str(r["evidence_bundle_id"]))
                        for r in conn.execute(
                            """
                            SELECT evidence_bundle_id, bundle_json
                            FROM dwd_evidence_bundle
                            WHERE is_revoked = 0 AND bundle_json IS NOT NULL
                            """
                        ).fetchall():
                            raw_bjson = r["bundle_json"]
                            if not isinstance(raw_bjson, str) or not raw_bjson.strip():
                                continue
                            try:
                                b_payload = json.loads(raw_bjson)
                            except (json.JSONDecodeError, TypeError, ValueError):
                                continue
                            if not isinstance(b_payload, dict):
                                continue
                            b_dossier = b_payload.get("dossier")
                            b_skey = b_dossier.get("sessionKey") if isinstance(b_dossier, dict) else None
                            if (
                                isinstance(b_skey, dict)
                                and b_skey.get("deviceId") == device_id
                                and b_skey.get("agentHost") == agent_host
                                and b_skey.get("externalSessionId") == external_session_id
                            ):
                                bundles_to_revoke.add(str(r["evidence_bundle_id"]))
                        for bid in sorted(bundles_to_revoke):
                            conn.execute(
                                """
                                UPDATE dwd_evidence_bundle
                                SET is_revoked = 1
                                WHERE evidence_bundle_id = ? AND is_revoked = 0
                                """,
                                (bid,),
                            )
                        # Collect ALL source_generation_ids owned by this session for
                        # belt-and-suspenders pointer-lineage bundle revocation.
                        quarantined_gen_ids: set[int] = set()
                        if type(source_generation_id) is int and source_generation_id > 0:
                            quarantined_gen_ids.add(source_generation_id)
                        for r in conn.execute(
                            "SELECT source_generation_id FROM fact_session WHERE session_sk = ?",
                            (sess_sk_pre,),
                        ).fetchall():
                            if r["source_generation_id"] is not None:
                                quarantined_gen_ids.add(int(r["source_generation_id"]))
                        for r in conn.execute(
                            """
                            SELECT DISTINCT source_generation_id
                            FROM fact_tool_event
                            WHERE session_sk = ? AND source_generation_id IS NOT NULL
                            """,
                            (sess_sk_pre,),
                        ).fetchall():
                            quarantined_gen_ids.add(int(r["source_generation_id"]))
                        for r in conn.execute(
                            """
                            SELECT DISTINCT source_generation_id
                            FROM fact_skill_exposure
                            WHERE session_sk = ? AND source_generation_id IS NOT NULL
                            """,
                            (sess_sk_pre,),
                        ).fetchall():
                            quarantined_gen_ids.add(int(r["source_generation_id"]))
                        _quarantine_generations(
                            conn,
                            quarantined_gen_ids,
                            quarantined_utc_ms=upd_ts,
                            reason="session_quarantine_downgrade",
                        )
                        # Atomically detach and revoke derived references before downgrading fact_session
                        # so neither composite FKs nor verification-link triggers block quarantine, and
                        # detached rows are permanently excluded from ADS & L2 disclosure.
                        conn.execute(
                            "UPDATE fact_scorer_judgement SET session_sk = NULL, is_revoked = 1 WHERE session_sk = ?",
                            (sess_sk_pre,),
                        )
                        conn.execute(
                            "UPDATE fact_shadow_evaluation SET session_sk = NULL, is_revoked = 1 WHERE session_sk = ?",
                            (sess_sk_pre,),
                        )
                        # If removing this session's verification exposures would drop any
                        # preliminary/verified outcome below min_verification_samples, append an
                        # audit-logged quarantine-invalidation transition to 'awaiting_exposure'
                        # BEFORE deleting the bridge rows so AFTER DELETE recount never trips CHECK.
                        affected_outcomes = conn.execute(
                            """
                            SELECT
                                eo.outcome_id,
                                eo.evaluation_state,
                                eo.deployment_state,
                                eo.evidence_bundle_id,
                                eo.min_verification_samples,
                                eo.observed_samples,
                                COUNT(*) AS removed_samples
                            FROM fact_outcome_verification_exposure AS ve
                            INNER JOIN fact_skill_exposure AS se
                                ON se.skill_exposure_sk = ve.skill_exposure_sk
                            INNER JOIN fact_evolution_outcome AS eo
                                ON eo.outcome_id = ve.outcome_id
                            WHERE se.session_sk = ?
                            GROUP BY eo.outcome_id
                            """,
                            (sess_sk_pre,),
                        ).fetchall()
                        for ao in affected_outcomes:
                            eval_state = str(ao["evaluation_state"])
                            remaining = int(ao["observed_samples"]) - int(ao["removed_samples"])
                            min_req = int(ao["min_verification_samples"])
                            if eval_state in ("preliminary", "verified") and remaining < min_req:
                                oid = str(ao["outcome_id"])
                                dep_state = str(ao["deployment_state"])
                                eb_id = ao["evidence_bundle_id"]
                                max_seq_row = conn.execute(
                                    "SELECT COALESCE(MAX(event_seq), 0) AS max_seq FROM fact_outcome_event WHERE outcome_id = ?",
                                    (oid,),
                                ).fetchone()
                                max_seq = int(max_seq_row["max_seq"]) if max_seq_row is not None else 0
                                next_seq = max_seq + 1
                                from_eval = None if next_seq == 1 else eval_state
                                from_dep = None if next_seq == 1 else dep_state
                                event_id = f"quarantine-invalidate:{oid}:seq{next_seq}"
                                conn.execute(
                                    """
                                    INSERT INTO fact_outcome_event (
                                        event_id, outcome_id, event_seq, actor,
                                        has_reason, reason,
                                        from_evaluation_state, to_evaluation_state,
                                        from_deployment_state, to_deployment_state,
                                        evidence_bundle_id, has_evidence_ref, evidence_ref_json,
                                        occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
                                    """,
                                    (
                                        event_id,
                                        oid,
                                        next_seq,
                                        "warehouse_quarantine",
                                        1,
                                        "verification exposure invalidated by session quarantine",
                                        from_eval,
                                        "awaiting_exposure",
                                        from_dep,
                                        dep_state,
                                        eb_id,
                                        upd_ts,
                                        upd_ts,
                                        ingest_batch_id,
                                    ),
                                )
                                if eval_state == "verified":
                                    conn.execute(
                                        "UPDATE fact_evolution_outcome SET verified_at_utc_ms = NULL WHERE outcome_id = ?",
                                        (oid,),
                                    )
                        conn.execute(
                            """
                            DELETE FROM fact_outcome_verification_exposure
                            WHERE skill_exposure_sk IN (
                                SELECT skill_exposure_sk FROM fact_skill_exposure WHERE session_sk = ?
                            )
                            """,
                            (sess_sk_pre,),
                        )
                    else:
                        raise ValueError(
                            f"Classification conflict on fact_session "
                            f"({device_id!r}, {agent_host!r}, {external_session_id!r}): "
                            f"existing=({ex_tier!r}, {ex_scope!r}) vs incoming=({privacy_tier!r}, {scope_id!r})"
                        )
            conn.execute(
                """
                INSERT INTO fact_session (
                    device_id, agent_host, external_session_id, repo_id,
                    privacy_tier, scope_id, model_harness_sk,
                    started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    is_bare_chat, topic_cluster, turn_count,
                    total_input_tokens, total_output_tokens,
                    source_generation_id, byte_offset_start, byte_offset_end,
                    span_truncated, excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, agent_host, external_session_id) DO UPDATE SET
                    repo_id = COALESCE(excluded.repo_id, fact_session.repo_id),
                    privacy_tier = excluded.privacy_tier,
                    scope_id = excluded.scope_id,
                    model_harness_sk = excluded.model_harness_sk,
                    ended_at_utc_ms = COALESCE(excluded.ended_at_utc_ms, fact_session.ended_at_utc_ms),
                    is_bare_chat = excluded.is_bare_chat,
                    topic_cluster = COALESCE(excluded.topic_cluster, fact_session.topic_cluster),
                    turn_count = excluded.turn_count,
                    total_input_tokens = excluded.total_input_tokens,
                    total_output_tokens = excluded.total_output_tokens,
                    source_generation_id = excluded.source_generation_id,
                    byte_offset_start = excluded.byte_offset_start,
                    byte_offset_end = excluded.byte_offset_end,
                    span_truncated = excluded.span_truncated,
                    excerpt_sha256 = excluded.excerpt_sha256,
                    ingest_batch_id = excluded.ingest_batch_id,
                    updated_at_utc_ms = MAX(fact_session.updated_at_utc_ms, excluded.updated_at_utc_ms)
                """,
                (
                    device_id,
                    agent_host,
                    external_session_id,
                    repo_id,
                    privacy_tier,
                    scope_id,
                    model_harness_sk,
                    started_ts,
                    ended_ts,
                    ing_ts,
                    date_cst,
                    bare_chat,
                    topic_cluster,
                    t_count,
                    in_tok,
                    out_tok,
                    source_generation_id,
                    b_start,
                    b_end,
                    s_trunc,
                    excerpt_sha256,
                    ingest_batch_id,
                    upd_ts,
                ),
            )
            row = conn.execute(
                """
                SELECT session_sk FROM fact_session
                WHERE device_id = ? AND agent_host = ? AND external_session_id = ?
                """,
                (device_id, agent_host, external_session_id),
            ).fetchone()
            sess_sk = int(row["session_sk"])
            if (
                existing is not None
                and int(existing["span_truncated"]) == 0
                and s_trunc == 1
            ):
                trunc_bundles_to_revoke: set[str] = set()
                for r in conn.execute(
                    """
                    SELECT evidence_bundle_id, bundle_json
                    FROM dwd_evidence_bundle
                    WHERE is_revoked = 0
                      AND (evidence_complete = 1 OR scorable = 1)
                      AND bundle_json IS NOT NULL
                    """
                ).fetchall():
                    raw_bjson = r["bundle_json"]
                    if not isinstance(raw_bjson, str) or not raw_bjson.strip():
                        continue
                    try:
                        b_payload = json.loads(raw_bjson)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if not isinstance(b_payload, dict):
                        continue
                    b_dossier = b_payload.get("dossier")
                    b_skey = b_dossier.get("sessionKey") if isinstance(b_dossier, dict) else None
                    if (
                        isinstance(b_skey, dict)
                        and b_skey.get("deviceId") == device_id
                        and b_skey.get("agentHost") == agent_host
                        and b_skey.get("externalSessionId") == external_session_id
                    ):
                        trunc_bundles_to_revoke.add(str(r["evidence_bundle_id"]))
                for bid in sorted(trunc_bundles_to_revoke):
                    conn.execute(
                        """
                        UPDATE dwd_evidence_bundle
                        SET is_revoked = 1
                        WHERE evidence_bundle_id = ? AND is_revoked = 0
                        """,
                        (bid,),
                    )
            if (
                existing is not None
                and int(existing["source_generation_id"]) != int(source_generation_id)
            ):
                new_gen_quarantined = conn.execute(
                    "SELECT 1 FROM ods_generation_quarantine WHERE generation_id = ? LIMIT 1",
                    (int(source_generation_id),),
                ).fetchone()
                if new_gen_quarantined is not None:
                    q_move_bundles: set[str] = set()
                    for r in conn.execute(
                        """
                        SELECT DISTINCT evidence_bundle_id
                        FROM dwd_evidence_bundle
                        WHERE source_session_sk = ? AND is_revoked = 0
                        """,
                        (sess_sk,),
                    ).fetchall():
                        q_move_bundles.add(str(r["evidence_bundle_id"]))
                    for r in conn.execute(
                        """
                        SELECT evidence_bundle_id, bundle_json
                        FROM dwd_evidence_bundle
                        WHERE is_revoked = 0 AND bundle_json IS NOT NULL
                        """
                    ).fetchall():
                        raw_bjson = r["bundle_json"]
                        if not isinstance(raw_bjson, str) or not raw_bjson.strip():
                            continue
                        try:
                            b_payload = json.loads(raw_bjson)
                        except (json.JSONDecodeError, TypeError, ValueError):
                            continue
                        if not isinstance(b_payload, dict):
                            continue
                        b_dossier = b_payload.get("dossier")
                        b_skey = b_dossier.get("sessionKey") if isinstance(b_dossier, dict) else None
                        if (
                            isinstance(b_skey, dict)
                            and b_skey.get("deviceId") == device_id
                            and b_skey.get("agentHost") == agent_host
                            and b_skey.get("externalSessionId") == external_session_id
                        ):
                            q_move_bundles.add(str(r["evidence_bundle_id"]))
                    for bid in sorted(q_move_bundles):
                        conn.execute(
                            """
                            UPDATE dwd_evidence_bundle
                            SET is_revoked = 1
                            WHERE evidence_bundle_id = ? AND is_revoked = 0
                            """,
                            (bid,),
                        )
            if privacy_tier == "work" and scope_id == "work_quarantine" and not is_quarantine_downgrade:
                q_gids = {source_generation_id}
                if existing is not None and existing["source_generation_id"] is not None:
                    q_gids.add(int(existing["source_generation_id"]))
                _quarantine_generations(
                    conn,
                    q_gids,
                    quarantined_utc_ms=upd_ts,
                    reason=(
                        "session_inserted_quarantined"
                        if existing is None
                        else "quarantined_session_generation"
                    ),
                )
            if existing is not None:
                harness_changed = int(existing["model_harness_sk"]) != int(model_harness_sk)
                if is_quarantine_downgrade:
                    affected_exp_dates = conn.execute(
                        "SELECT DISTINCT event_date_cst FROM fact_skill_exposure WHERE session_sk = ?",
                        (sess_sk,),
                    ).fetchall()
                    if affected_exp_dates:
                        conn.execute(
                            """
                            UPDATE fact_skill_exposure
                            SET privacy_tier = 'work',
                                scope_id = 'work_quarantine',
                                skill_version_sk = NULL,
                                version_resolution_status = 'unknown_historical',
                                rule_id = NULL,
                                model_harness_sk = ?
                            WHERE session_sk = ?
                            """,
                            (int(model_harness_sk), sess_sk),
                        )
                        self.refresh_dws_skill_daily(
                            event_dates=sorted(str(r["event_date_cst"]) for r in affected_exp_dates),
                            refreshed_at_utc_ms=upd_ts,
                        )
                elif harness_changed:
                    affected_exp_dates = conn.execute(
                        "SELECT DISTINCT event_date_cst FROM fact_skill_exposure WHERE session_sk = ?",
                        (sess_sk,),
                    ).fetchall()
                    if affected_exp_dates:
                        conn.execute(
                            "UPDATE fact_skill_exposure SET model_harness_sk = ? WHERE session_sk = ?",
                            (int(model_harness_sk), sess_sk),
                        )
                        self.refresh_dws_skill_daily(
                            event_dates=sorted(str(r["event_date_cst"]) for r in affected_exp_dates),
                            refreshed_at_utc_ms=upd_ts,
                        )
            return sess_sk

    def upsert_tool_event(
        self,
        session_sk: int,
        device_id: str,
        agent_host: str,
        tool_call_natural_id: str,
        occurred_at_utc_ms: int,
        tool_name: str,
        source_generation_id: int,
        excerpt_sha256: str,
        ingest_batch_id: str,
        *,
        ingested_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
        command_category: str | None = None,
        is_error: int = 0,
        is_retry_loop: int = 0,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        byte_offset_start: int = 0,
        byte_offset_end: int = 0,
        parent_call_id: str | None = None,
        execution_scope: str | None = None,
        target_artifact: str | None = None,
        failure_category: str | None = None,
        attribution_relation: str | None = None,
        attributed_skill_slug: str | None = None,
        attribution_reason: str | None = None,
        attribution_version: str = "v1",
    ) -> int:
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        assert occ_ts is not None
        sess_sk_in = _require_exact_int(session_sk, "session_sk", min_value=1)
        assert sess_sk_in is not None
        src_gen_id = _require_exact_int(source_generation_id, "source_generation_id", min_value=1)
        assert src_gen_id is not None
        session_sk = sess_sk_in
        source_generation_id = src_gen_id
        ing_opt = _require_exact_int(
            ingested_at_utc_ms, "ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ing_ts = occ_ts if ing_opt is None else ing_opt
        err_flag = _require_exact_int(is_error, "is_error", min_value=0)
        retry_flag = _require_exact_int(is_retry_loop, "is_retry_loop", min_value=0)
        ex_code = _require_exact_int(exit_code, "exit_code", allow_none=True)
        dur_ms = _require_exact_int(duration_ms, "duration_ms", allow_none=True, min_value=0)
        b_start = _require_exact_int(byte_offset_start, "byte_offset_start", min_value=0)
        b_end = _require_exact_int(byte_offset_end, "byte_offset_end", min_value=0)
        if attribution_relation is not None and attribution_relation not in {
            "direct_execution",
            "owned_chain",
            "parent_child_task",
            "session_correlated_unconfirmed",
            "dispatch_runtime_anomaly",
            "unattributed",
        }:
            raise ValueError(f"Unsupported attribution_relation: {attribution_relation!r}")
        if not isinstance(attribution_version, str) or not attribution_version.strip():
            raise ValueError("attribution_version must be a non-empty string")
        date_cst = utc_ms_to_cst_date(occ_ts) if event_date_cst is None else event_date_cst
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO fact_tool_event (
                    session_sk, device_id, agent_host, tool_call_natural_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    tool_name, command_category, is_error, is_retry_loop,
                    exit_code, duration_ms, parent_call_id, execution_scope,
                    target_artifact, failure_category, attribution_relation,
                    attributed_skill_slug, attribution_reason, attribution_version,
                    source_generation_id,
                    byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_sk, tool_call_natural_id) DO UPDATE SET
                    tool_name = excluded.tool_name,
                    command_category = excluded.command_category,
                    is_error = excluded.is_error,
                    is_retry_loop = excluded.is_retry_loop,
                    exit_code = excluded.exit_code,
                    duration_ms = excluded.duration_ms,
                    parent_call_id = excluded.parent_call_id,
                    execution_scope = excluded.execution_scope,
                    target_artifact = excluded.target_artifact,
                    failure_category = excluded.failure_category,
                    attribution_relation = excluded.attribution_relation,
                    attributed_skill_slug = excluded.attributed_skill_slug,
                    attribution_reason = excluded.attribution_reason,
                    attribution_version = excluded.attribution_version,
                    source_generation_id = excluded.source_generation_id,
                    byte_offset_start = excluded.byte_offset_start,
                    byte_offset_end = excluded.byte_offset_end,
                    excerpt_sha256 = excluded.excerpt_sha256,
                    ingest_batch_id = excluded.ingest_batch_id
                """,
                (
                    session_sk,
                    device_id,
                    agent_host,
                    tool_call_natural_id,
                    occ_ts,
                    ing_ts,
                    date_cst,
                    tool_name,
                    command_category,
                    err_flag,
                    retry_flag,
                    ex_code,
                    dur_ms,
                    parent_call_id,
                    execution_scope,
                    target_artifact,
                    failure_category,
                    attribution_relation,
                    attributed_skill_slug,
                    attribution_reason,
                    attribution_version,
                    source_generation_id,
                    b_start,
                    b_end,
                    excerpt_sha256,
                    ingest_batch_id,
                ),
            )
            row = conn.execute(
                """
                SELECT tool_event_sk FROM fact_tool_event
                WHERE session_sk = ? AND tool_call_natural_id = ?
                """,
                (session_sk, tool_call_natural_id),
            ).fetchone()
            sess_q = conn.execute(
                "SELECT privacy_tier, scope_id FROM fact_session WHERE session_sk = ?",
                (session_sk,),
            ).fetchone()
            if (
                sess_q is not None
                and str(sess_q["privacy_tier"]) == "work"
                and str(sess_q["scope_id"]) == "work_quarantine"
            ):
                _quarantine_generations(
                    conn,
                    {source_generation_id},
                    quarantined_utc_ms=ing_ts,
                    reason="quarantined_session_tool_event",
                )
            return int(row["tool_event_sk"])

    def upsert_skill_exposure(
        self,
        session_sk: int,
        device_id: str,
        agent_host: str,
        exposure_natural_id: str,
        skill_slug: str,
        privacy_tier: str,
        scope_id: str,
        model_harness_sk: int,
        exposure_kind: str,
        occurred_at_utc_ms: int,
        source_generation_id: int,
        excerpt_sha256: str,
        ingest_batch_id: str,
        *,
        skill_version_sk: int | None = None,
        version_resolution_status: str | None = None,
        rule_id: str | None = None,
        artifact_rel_path: str | None = None,
        ingested_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
        post_exposure_errors: int = 0,
        edit_churn_lines: int = 0,
        exposure_tokens: int = 0,
        byte_offset_start: int = 0,
        byte_offset_end: int = 0,
        exposure_evidence_kind: str = "text_mention",
        attribution_version: str = "v1",
        attribution_status: str = "unverified",
        attributable_error_count: int = 0,
        unconfirmed_error_count: int = 0,
    ) -> int:
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        assert occ_ts is not None
        sess_sk_in = _require_exact_int(session_sk, "session_sk", min_value=1)
        assert sess_sk_in is not None
        mh_sk_in = _require_exact_int(model_harness_sk, "model_harness_sk", min_value=1)
        assert mh_sk_in is not None
        src_gen_in = _require_exact_int(source_generation_id, "source_generation_id", min_value=1)
        assert src_gen_in is not None
        sv_sk_in = _require_exact_int(skill_version_sk, "skill_version_sk", allow_none=True, min_value=1)
        session_sk = sess_sk_in
        model_harness_sk = mh_sk_in
        source_generation_id = src_gen_in
        skill_version_sk = sv_sk_in
        ing_opt = _require_exact_int(
            ingested_at_utc_ms, "ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ing_ts = occ_ts if ing_opt is None else ing_opt
        post_err = _require_exact_int(post_exposure_errors, "post_exposure_errors", min_value=0)
        churn = _require_exact_int(edit_churn_lines, "edit_churn_lines", min_value=0)
        exp_tok = _require_exact_int(exposure_tokens, "exposure_tokens", min_value=0)
        attributable_errors = _require_exact_int(
            attributable_error_count, "attributable_error_count", min_value=0
        )
        unconfirmed_errors = _require_exact_int(
            unconfirmed_error_count, "unconfirmed_error_count", min_value=0
        )
        if exposure_evidence_kind not in {
            "text_mention",
            "doc_read",
            "skill_invocation",
            "script_execution",
        }:
            raise ValueError(f"Unsupported exposure_evidence_kind: {exposure_evidence_kind!r}")
        if attribution_status not in {
            "verified",
            "pending_verification",
            "unverified",
            "unknown",
        }:
            raise ValueError(f"Unsupported attribution_status: {attribution_status!r}")
        if not isinstance(attribution_version, str) or not attribution_version.strip():
            raise ValueError("attribution_version must be a non-empty string")
        b_start = _require_exact_int(byte_offset_start, "byte_offset_start", min_value=0)
        b_end = _require_exact_int(byte_offset_end, "byte_offset_end", min_value=0)
        date_cst = utc_ms_to_cst_date(occ_ts) if event_date_cst is None else event_date_cst

        with self.transaction() as conn:
            resolved_sk = skill_version_sk
            if resolved_sk is None and version_resolution_status in (None, "auto", "unknown_historical"):
                asof_row = conn.execute(
                    """
                    SELECT skill_version_sk
                    FROM dim_skill_version
                    WHERE skill_slug = ?
                      AND privacy_tier = ?
                      AND scope_id = ?
                      AND valid_from_utc_ms <= ?
                      AND (? < valid_to_utc_ms OR valid_to_utc_ms IS NULL)
                    LIMIT 1
                    """,
                    (skill_slug, privacy_tier, scope_id, occ_ts, occ_ts),
                ).fetchone()
                resolved_sk = int(asof_row["skill_version_sk"]) if asof_row is not None else None
            if resolved_sk is not None:
                status = "resolved"
            elif version_resolution_status in (None, "auto", "unknown_historical"):
                status = "unknown_historical"
            else:
                status = version_resolution_status

            sess_row = conn.execute(
                "SELECT model_harness_sk, privacy_tier, scope_id FROM fact_session WHERE session_sk = ?",
                (session_sk,),
            ).fetchone()
            if sess_row is None:
                raise ValueError(f"Parent fact_session not found for session_sk={session_sk}")
            parent_harness_sk = int(sess_row["model_harness_sk"])
            if int(model_harness_sk) != parent_harness_sk:
                raise ValueError(
                    f"fact_skill_exposure model_harness_sk={model_harness_sk} conflicts with "
                    f"parent fact_session.model_harness_sk={parent_harness_sk} for session_sk={session_sk}"
                )

            if skill_version_sk is not None:
                ver_row = conn.execute(
                    """
                    SELECT skill_slug, privacy_tier, scope_id, valid_from_utc_ms, valid_to_utc_ms
                    FROM dim_skill_version
                    WHERE skill_version_sk = ?
                    """,
                    (skill_version_sk,),
                ).fetchone()
                if ver_row is None:
                    raise ValueError(f"Unknown dim_skill_version skill_version_sk={skill_version_sk}")
                if (
                    str(ver_row["skill_slug"]) != skill_slug
                    or str(ver_row["privacy_tier"]) != privacy_tier
                    or str(ver_row["scope_id"]) != scope_id
                ):
                    raise ValueError(
                        f"skill_version_sk={skill_version_sk} belongs to "
                        f"({ver_row['skill_slug']!r}, {ver_row['privacy_tier']!r}, {ver_row['scope_id']!r}), "
                        f"not ({skill_slug!r}, {privacy_tier!r}, {scope_id!r})"
                    )
                v_from = int(ver_row["valid_from_utc_ms"])
                v_to = ver_row["valid_to_utc_ms"]
                if not (v_from <= occurred_at_utc_ms and (v_to is None or occurred_at_utc_ms < int(v_to))):
                    raise ValueError(
                        f"skill_version_sk={skill_version_sk} validity window [{v_from}, {v_to}) "
                        f"does not cover occurred_at_utc_ms={occurred_at_utc_ms}"
                    )

            if (
                str(sess_row["privacy_tier"]) == "work"
                and str(sess_row["scope_id"]) == "work_quarantine"
            ):
                _quarantine_generations(
                    conn,
                    {source_generation_id},
                    quarantined_utc_ms=ing_ts,
                    reason="quarantined_session_skill_exposure",
                )

            conn.execute(
                """
                INSERT INTO fact_skill_exposure (
                    session_sk, device_id, agent_host, exposure_natural_id,
                    skill_slug, privacy_tier, scope_id,
                    skill_version_sk, version_resolution_status, rule_id,
                    model_harness_sk, exposure_kind, exposure_evidence_kind,
                    attribution_version, attribution_status, attributable_error_count,
                    unconfirmed_error_count, artifact_rel_path,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    post_exposure_errors, edit_churn_lines, exposure_tokens,
                    source_generation_id, byte_offset_start, byte_offset_end,
                    excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_sk, exposure_natural_id) DO UPDATE SET
                    skill_slug = excluded.skill_slug,
                    skill_version_sk = excluded.skill_version_sk,
                    version_resolution_status = excluded.version_resolution_status,
                    rule_id = excluded.rule_id,
                    model_harness_sk = excluded.model_harness_sk,
                    exposure_kind = excluded.exposure_kind,
                    exposure_evidence_kind = excluded.exposure_evidence_kind,
                    attribution_version = excluded.attribution_version,
                    attribution_status = excluded.attribution_status,
                    attributable_error_count = excluded.attributable_error_count,
                    unconfirmed_error_count = excluded.unconfirmed_error_count,
                    artifact_rel_path = excluded.artifact_rel_path,
                    occurred_at_utc_ms = excluded.occurred_at_utc_ms,
                    event_date_cst = excluded.event_date_cst,
                    post_exposure_errors = excluded.post_exposure_errors,
                    edit_churn_lines = excluded.edit_churn_lines,
                    exposure_tokens = excluded.exposure_tokens,
                    source_generation_id = excluded.source_generation_id,
                    byte_offset_start = excluded.byte_offset_start,
                    byte_offset_end = excluded.byte_offset_end,
                    excerpt_sha256 = excluded.excerpt_sha256,
                    ingest_batch_id = excluded.ingest_batch_id
                """,
                (
                    session_sk,
                    device_id,
                    agent_host,
                    exposure_natural_id,
                    skill_slug,
                    privacy_tier,
                    scope_id,
                    resolved_sk,
                    status,
                    rule_id,
                    model_harness_sk,
                    exposure_kind,
                    exposure_evidence_kind,
                    attribution_version,
                    attribution_status,
                    attributable_errors,
                    unconfirmed_errors,
                    artifact_rel_path,
                    occ_ts,
                    ing_ts,
                    date_cst,
                    post_err,
                    churn,
                    exp_tok,
                    source_generation_id,
                    b_start,
                    b_end,
                    excerpt_sha256,
                    ingest_batch_id,
                ),
            )
            row = conn.execute(
                """
                SELECT skill_exposure_sk FROM fact_skill_exposure
                WHERE session_sk = ? AND exposure_natural_id = ?
                """,
                (session_sk, exposure_natural_id),
            ).fetchone()
            return int(row["skill_exposure_sk"])

    def upsert_info_flow_event(
        self,
        device_id: str,
        channel_name: str,
        flow_event_natural_id: str,
        anomaly_kind: str,
        severity: str,
        privacy_tier: str,
        scope_id: str,
        occurred_at_utc_ms: int,
        ingest_batch_id: str,
        *,
        skill_version_sk: int | None = None,
        rule_id: str | None = None,
        ingested_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
        evidence_bundle_id: str | None = None,
        source_generation_id: int | None = None,
        byte_offset_start: int = 0,
        byte_offset_end: int = 0,
        excerpt_sha256: str | None = None,
    ) -> int:
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        assert occ_ts is not None
        sv_sk_in = _require_exact_int(skill_version_sk, "skill_version_sk", allow_none=True, min_value=1)
        src_gen_in = _require_exact_int(
            source_generation_id, "source_generation_id", allow_none=True, min_value=1
        )
        skill_version_sk = sv_sk_in
        source_generation_id = src_gen_in
        ing_opt = _require_exact_int(
            ingested_at_utc_ms, "ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ing_ts = occ_ts if ing_opt is None else ing_opt
        b_start = _require_exact_int(byte_offset_start, "byte_offset_start", min_value=0)
        b_end = _require_exact_int(byte_offset_end, "byte_offset_end", min_value=0)
        date_cst = utc_ms_to_cst_date(occ_ts) if event_date_cst is None else event_date_cst
        with self.transaction() as conn:
            existing = conn.execute(
                """
                SELECT info_flow_event_sk, privacy_tier, scope_id
                FROM fact_info_flow_event
                WHERE device_id = ? AND channel_name = ? AND flow_event_natural_id = ?
                """,
                (device_id, channel_name, flow_event_natural_id),
            ).fetchone()
            if existing is not None:
                ex_tier = str(existing["privacy_tier"])
                ex_scope = str(existing["scope_id"])
                if (ex_tier, ex_scope) != (privacy_tier, scope_id):
                    raise ValueError(
                        f"Classification conflict on fact_info_flow_event "
                        f"({device_id!r}, {channel_name!r}, {flow_event_natural_id!r}): "
                        f"existing=({ex_tier!r}, {ex_scope!r}) vs incoming=({privacy_tier!r}, {scope_id!r})"
                    )
            conn.execute(
                """
                INSERT INTO fact_info_flow_event (
                    device_id, channel_name, flow_event_natural_id, anomaly_kind,
                    severity, privacy_tier, scope_id, skill_version_sk, rule_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    evidence_bundle_id, source_generation_id,
                    byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, channel_name, flow_event_natural_id) DO UPDATE SET
                    anomaly_kind = excluded.anomaly_kind,
                    severity = excluded.severity,
                    skill_version_sk = excluded.skill_version_sk,
                    rule_id = excluded.rule_id,
                    evidence_bundle_id = COALESCE(excluded.evidence_bundle_id, fact_info_flow_event.evidence_bundle_id),
                    source_generation_id = excluded.source_generation_id,
                    byte_offset_start = excluded.byte_offset_start,
                    byte_offset_end = excluded.byte_offset_end,
                    excerpt_sha256 = excluded.excerpt_sha256,
                    ingest_batch_id = excluded.ingest_batch_id
                """,
                (
                    device_id,
                    channel_name,
                    flow_event_natural_id,
                    anomaly_kind,
                    severity,
                    privacy_tier,
                    scope_id,
                    skill_version_sk,
                    rule_id,
                    occ_ts,
                    ing_ts,
                    date_cst,
                    evidence_bundle_id,
                    source_generation_id,
                    b_start,
                    b_end,
                    excerpt_sha256,
                    ingest_batch_id,
                ),
            )
            row = conn.execute(
                """
                SELECT info_flow_event_sk FROM fact_info_flow_event
                WHERE device_id = ? AND channel_name = ? AND flow_event_natural_id = ?
                """,
                (device_id, channel_name, flow_event_natural_id),
            ).fetchone()
            return int(row["info_flow_event_sk"])

    def upsert_jev_observation(
        self,
        device_id: str,
        jev_request_id: str,
        question_id: str,
        source_name: str,
        skill_slug: str,
        privacy_tier: str,
        scope_id: str,
        jev_fingerprint_sha256: str,
        question_type: str,
        jev_band: str,
        occurred_at_utc_ms: int,
        source_generation_id: int,
        ingest_batch_id: str,
        *,
        result_label: str | None = None,
        confidence: float | None = None,
        margin: float | None = None,
        owner_review_status: str = "unreviewed",
        owner_override_label: str | None = None,
        owner_agreed: int | None = None,
        owner_reviewed_at_utc_ms: int | None = None,
        latency_ms: int = 0,
        ingested_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
        source_question_key: str | None = None,
        on_sticky_quarantine_conflict: Literal["reject", "keep_quarantined"] = "reject",
    ) -> int:
        if on_sticky_quarantine_conflict not in ("reject", "keep_quarantined"):
            raise ValueError(
                f"Invalid on_sticky_quarantine_conflict: {on_sticky_quarantine_conflict!r}"
            )
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        assert occ_ts is not None
        src_gen_id = _require_exact_int(source_generation_id, "source_generation_id", min_value=1)
        assert src_gen_id is not None
        oa_int = _require_exact_int(owner_agreed, "owner_agreed", allow_none=True, min_value=0)
        or_ts = _require_exact_int(
            owner_reviewed_at_utc_ms, "owner_reviewed_at_utc_ms", allow_none=True, min_value=0
        )
        lat_ms = _require_exact_int(latency_ms, "latency_ms", min_value=0)
        ing_opt = _require_exact_int(
            ingested_at_utc_ms, "ingested_at_utc_ms", allow_none=True, min_value=0
        )
        ing_ts = occ_ts if ing_opt is None else ing_opt
        date_cst = utc_ms_to_cst_date(occ_ts) if event_date_cst is None else event_date_cst
        occurred_at_utc_ms = occ_ts
        source_generation_id = src_gen_id
        owner_agreed = oa_int
        owner_reviewed_at_utc_ms = or_ts
        with self.transaction() as conn:
            persisted_source_qkey = (
                source_question_key.strip()
                if (isinstance(source_question_key, str) and source_question_key.strip())
                else (question_id if question_id.startswith("src:") else None)
            )
            reconcile_key = (
                persisted_source_qkey
                if (persisted_source_qkey and persisted_source_qkey.startswith("src:"))
                else (question_id if question_id.startswith("src:") else None)
            )
            if reconcile_key is not None:
                peer_rows = conn.execute(
                    """
                    SELECT jev_obs_sk, jev_request_id, question_id, source_question_key, privacy_tier, scope_id
                    FROM fact_jev_observation
                    WHERE device_id = ?
                      AND (question_id = ? OR source_question_key = ?)
                      AND NOT (jev_request_id = ? AND question_id = ?)
                    """,
                    (device_id, reconcile_key, reconcile_key, jev_request_id, question_id),
                ).fetchall()
                if peer_rows:
                    if privacy_tier == "work" and scope_id == "work_quarantine":
                        conn.execute(
                            """
                            UPDATE fact_jev_observation
                            SET privacy_tier = 'work',
                                scope_id = 'work_quarantine',
                                ingest_batch_id = ?
                            WHERE device_id = ?
                              AND (question_id = ? OR source_question_key = ?)
                              AND NOT (jev_request_id = ? AND question_id = ?)
                              AND (privacy_tier != 'work' OR scope_id != 'work_quarantine')
                            """,
                            (
                                ingest_batch_id,
                                device_id,
                                reconcile_key,
                                reconcile_key,
                                jev_request_id,
                                question_id,
                            ),
                        )
                    elif privacy_tier != "work" and any(
                        str(r["privacy_tier"]) == "work" or str(r["scope_id"]) == "work_quarantine"
                        for r in peer_rows
                    ):
                        if on_sticky_quarantine_conflict == "keep_quarantined":
                            privacy_tier = "work"
                            scope_id = "work_quarantine"
                        else:
                            raise ValueError(
                                f"Classification conflict on fact_jev_observation for stable question "
                                f"({device_id!r}, {reconcile_key!r}): existing peer row is work/work_quarantine "
                                f"but incoming jev_request_id={jev_request_id!r} attempted ({privacy_tier!r}, {scope_id!r})"
                            )

            existing = conn.execute(
                """
                SELECT jev_obs_sk, privacy_tier, scope_id
                FROM fact_jev_observation
                WHERE device_id = ? AND jev_request_id = ? AND question_id = ?
                """,
                (device_id, jev_request_id, question_id),
            ).fetchone()

            if existing is not None:
                ex_tier = str(existing["privacy_tier"])
                ex_scope = str(existing["scope_id"])
                if (ex_tier, ex_scope) != (privacy_tier, scope_id):
                    # Fail-closed classification conflict handling:
                    # - Sticky quarantine during collector replay keeps ('work', 'work_quarantine').
                    # - Downgrading/quarantining into 'work' atomically quarantines the row.
                    # - Promoting 'work' -> 'public' or incompatible scope shifts are rejected.
                    if (
                        on_sticky_quarantine_conflict == "keep_quarantined"
                        and ex_tier == "work"
                        and ex_scope == "work_quarantine"
                        and privacy_tier != "work"
                    ):
                        privacy_tier = "work"
                        scope_id = "work_quarantine"
                    elif privacy_tier == "work" and (
                        ex_tier in ("public", "single_repo")
                        or (scope_id == "work_quarantine" and ex_scope != "work_quarantine")
                    ):
                        conn.execute(
                            """
                            UPDATE fact_jev_observation
                            SET privacy_tier = ?,
                                scope_id = ?,
                                source_question_key = COALESCE(source_question_key, ?),
                                result_label = ?,
                                confidence = ?,
                                margin = ?,
                                jev_band = ?,
                                owner_review_status = ?,
                                owner_override_label = ?,
                                owner_agreed = ?,
                                owner_reviewed_at_utc_ms = ?,
                                latency_ms = ?,
                                ingest_batch_id = ?
                            WHERE jev_obs_sk = ?
                            """,
                            (
                                privacy_tier,
                                scope_id,
                                persisted_source_qkey,
                                result_label,
                                confidence,
                                margin,
                                jev_band,
                                owner_review_status,
                                owner_override_label,
                                owner_agreed,
                                owner_reviewed_at_utc_ms,
                                lat_ms,
                                ingest_batch_id,
                                int(existing["jev_obs_sk"]),
                            ),
                        )
                        return int(existing["jev_obs_sk"])
                    else:
                        raise ValueError(
                            f"Classification conflict on fact_jev_observation "
                            f"({device_id!r}, {jev_request_id!r}, {question_id!r}): "
                            f"existing=({ex_tier!r}, {ex_scope!r}) vs incoming=({privacy_tier!r}, {scope_id!r})"
                        )

            conn.execute(
                """
                INSERT INTO fact_jev_observation (
                    device_id, jev_request_id, question_id, source_question_key,
                    source_name, skill_slug,
                    privacy_tier, scope_id, jev_fingerprint_sha256, question_type,
                    result_label, confidence, margin, jev_band,
                    owner_review_status, owner_override_label, owner_agreed, owner_reviewed_at_utc_ms,
                    latency_ms, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    source_generation_id, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id, jev_request_id, question_id) DO UPDATE SET
                    source_question_key = COALESCE(fact_jev_observation.source_question_key, excluded.source_question_key),
                    result_label = excluded.result_label,
                    confidence = excluded.confidence,
                    margin = excluded.margin,
                    jev_band = excluded.jev_band,
                    owner_review_status = excluded.owner_review_status,
                    owner_override_label = excluded.owner_override_label,
                    owner_agreed = excluded.owner_agreed,
                    owner_reviewed_at_utc_ms = excluded.owner_reviewed_at_utc_ms,
                    latency_ms = excluded.latency_ms,
                    ingest_batch_id = excluded.ingest_batch_id
                """,
                (
                    device_id,
                    jev_request_id,
                    question_id,
                    persisted_source_qkey,
                    source_name,
                    skill_slug,
                    privacy_tier,
                    scope_id,
                    jev_fingerprint_sha256,
                    question_type,
                    result_label,
                    confidence,
                    margin,
                    jev_band,
                    owner_review_status,
                    owner_override_label,
                    owner_agreed,
                    owner_reviewed_at_utc_ms,
                    lat_ms,
                    occurred_at_utc_ms,
                    ing_ts,
                    date_cst,
                    source_generation_id,
                    ingest_batch_id,
                ),
            )
            row = conn.execute(
                """
                SELECT jev_obs_sk FROM fact_jev_observation
                WHERE device_id = ? AND jev_request_id = ? AND question_id = ?
                """,
                (device_id, jev_request_id, question_id),
            ).fetchone()
            return int(row["jev_obs_sk"])

    def upsert_candidate(
        self,
        candidate_id: str,
        origin_source: str,
        discovery_method: str,
        skill_slug: str,
        privacy_tier: str,
        scope_id: str,
        target_kind: str,
        action_scope: str,
        requires_owner: int,
        status: str,
        discovered_at_utc_ms: int,
        ingest_batch_id: str,
        *,
        taste_scope: str | None = None,
        constraint_tier: str = "soft_advisory",
        jev_request_id: str | None = None,
        jev_band: str | None = None,
        owner_decision: str = "pending",
        evidence_bundle_id: str | None = None,
        outcome_id: str | None = None,
        duration_ms: int = 0,
        cost_usd: float = 0.0,
        token_count: int = 0,
        owner_decided_at_utc_ms: int | None = None,
        promoted_at_utc_ms: int | None = None,
        expired_at_utc_ms: int | None = None,
        event_date_cst: str | None = None,
    ) -> str:
        req_owner = _require_exact_int(requires_owner, "requires_owner", min_value=0)
        disc_ts = _require_exact_int(discovered_at_utc_ms, "discovered_at_utc_ms", min_value=0)
        assert disc_ts is not None
        dur_ms = _require_exact_int(duration_ms, "duration_ms", min_value=0)
        tok_cnt = _require_exact_int(token_count, "token_count", min_value=0)
        dec_ts = _require_exact_int(
            owner_decided_at_utc_ms, "owner_decided_at_utc_ms", allow_none=True, min_value=0
        )
        prom_ts = _require_exact_int(
            promoted_at_utc_ms, "promoted_at_utc_ms", allow_none=True, min_value=0
        )
        exp_ts = _require_exact_int(
            expired_at_utc_ms, "expired_at_utc_ms", allow_none=True, min_value=0
        )
        date_cst = utc_ms_to_cst_date(disc_ts) if event_date_cst is None else event_date_cst
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO fact_candidate (
                    candidate_id, origin_source, discovery_method, skill_slug,
                    privacy_tier, scope_id, target_kind, action_scope, requires_owner,
                    taste_scope, constraint_tier, status, jev_request_id, jev_band,
                    owner_decision, evidence_bundle_id, outcome_id,
                    duration_ms, cost_usd, token_count,
                    discovered_at_utc_ms, owner_decided_at_utc_ms,
                    promoted_at_utc_ms, expired_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET
                    taste_scope = COALESCE(excluded.taste_scope, fact_candidate.taste_scope),
                    constraint_tier = excluded.constraint_tier,
                    status = excluded.status,
                    jev_request_id = COALESCE(excluded.jev_request_id, fact_candidate.jev_request_id),
                    jev_band = COALESCE(excluded.jev_band, fact_candidate.jev_band),
                    owner_decision = excluded.owner_decision,
                    evidence_bundle_id = COALESCE(excluded.evidence_bundle_id, fact_candidate.evidence_bundle_id),
                    outcome_id = COALESCE(excluded.outcome_id, fact_candidate.outcome_id),
                    duration_ms = excluded.duration_ms,
                    cost_usd = excluded.cost_usd,
                    token_count = excluded.token_count,
                    owner_decided_at_utc_ms = COALESCE(fact_candidate.owner_decided_at_utc_ms, excluded.owner_decided_at_utc_ms),
                    promoted_at_utc_ms = COALESCE(fact_candidate.promoted_at_utc_ms, excluded.promoted_at_utc_ms),
                    expired_at_utc_ms = COALESCE(fact_candidate.expired_at_utc_ms, excluded.expired_at_utc_ms),
                    ingest_batch_id = excluded.ingest_batch_id
                """,
                (
                    candidate_id,
                    origin_source,
                    discovery_method,
                    skill_slug,
                    privacy_tier,
                    scope_id,
                    target_kind,
                    action_scope,
                    req_owner,
                    taste_scope,
                    constraint_tier,
                    status,
                    jev_request_id,
                    jev_band,
                    owner_decision,
                    evidence_bundle_id,
                    outcome_id,
                    dur_ms,
                    float(cost_usd),
                    tok_cnt,
                    disc_ts,
                    dec_ts,
                    prom_ts,
                    exp_ts,
                    date_cst,
                    ingest_batch_id,
                ),
            )
        return candidate_id

    # =========================================================================
    # Shadow Trial, Evaluation & Label Events
    # =========================================================================

    def record_shadow_trial(
        self,
        trial_id: str,
        rule_id: str,
        rule_version_sha256: str,
        privacy_tier: str,
        scope_id: str,
        started_at_utc_ms: int,
        ingest_batch_id: str,
    ) -> str:
        start_ts = _require_exact_int(started_at_utc_ms, "started_at_utc_ms", min_value=0)
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT trial_id FROM dim_shadow_trial WHERE trial_id = ?",
                (trial_id,),
            ).fetchone()
            if existing is not None:
                return trial_id
            conn.execute(
                """
                INSERT INTO dim_shadow_trial (
                    trial_id, rule_id, rule_version_sha256,
                    privacy_tier, scope_id, started_at_utc_ms, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trial_id,
                    rule_id,
                    rule_version_sha256,
                    privacy_tier,
                    scope_id,
                    start_ts,
                    ingest_batch_id,
                ),
            )
        return trial_id

    def record_shadow_evaluation(
        self,
        shadow_eval_natural_id: str,
        rule_id: str,
        rule_version_sha256: str,
        trial_id: str,
        privacy_tier: str,
        scope_id: str,
        session_sk: int,
        would_block: int,
        occurred_at_utc_ms: int,
        ingest_batch_id: str,
        *,
        event_date_cst: str | None = None,
    ) -> int:
        sess_sk_in = _require_exact_int(session_sk, "session_sk", min_value=1)
        assert sess_sk_in is not None
        wb_int = _require_exact_int(would_block, "would_block", min_value=0)
        occ_ts = _require_exact_int(occurred_at_utc_ms, "occurred_at_utc_ms", min_value=0)
        assert occ_ts is not None
        date_cst = utc_ms_to_cst_date(occ_ts) if event_date_cst is None else event_date_cst
        with self.transaction() as conn:
            batch_row = conn.execute(
                "SELECT device_id FROM ods_ingest_batch WHERE batch_id = ?",
                (ingest_batch_id,),
            ).fetchone()
            if batch_row is None:
                raise ValueError(f"Unknown ingest_batch_id: {ingest_batch_id!r}")
            incoming_device_id = str(batch_row["device_id"])
            existing = conn.execute(
                """
                SELECT
                    e.shadow_eval_sk,
                    e.session_sk,
                    ib.device_id AS batch_device_id,
                    e.privacy_tier,
                    e.scope_id,
                    e.would_block,
                    e.occurred_at_utc_ms,
                    e.event_date_cst,
                    e.is_revoked
                FROM fact_shadow_evaluation AS e
                INNER JOIN ods_ingest_batch AS ib
                    ON ib.batch_id = e.ingest_batch_id
                WHERE e.rule_id = ?
                  AND e.rule_version_sha256 = ?
                  AND e.trial_id = ?
                  AND e.shadow_eval_natural_id = ?
                """,
                (rule_id, rule_version_sha256, trial_id, shadow_eval_natural_id),
            ).fetchone()
            if existing is not None:
                stored_tuple = (
                    existing["session_sk"],
                    str(existing["batch_device_id"]),
                    str(existing["privacy_tier"]),
                    str(existing["scope_id"]),
                    int(existing["would_block"]),
                    int(existing["occurred_at_utc_ms"]),
                    str(existing["event_date_cst"]),
                    int(existing["is_revoked"]),
                )
                incoming_tuple = (
                    sess_sk_in,
                    incoming_device_id,
                    privacy_tier,
                    scope_id,
                    wb_int,
                    occ_ts,
                    date_cst,
                    0,
                )
                if stored_tuple != incoming_tuple:
                    raise ValueError(
                        f"Shadow evaluation replay conflict for "
                        f"({rule_id!r}, {rule_version_sha256!r}, {trial_id!r}, {shadow_eval_natural_id!r}): "
                        f"stored={stored_tuple!r} vs incoming={incoming_tuple!r}"
                    )
                return int(existing["shadow_eval_sk"])
            cur = conn.execute(
                """
                INSERT INTO fact_shadow_evaluation (
                    shadow_eval_natural_id, rule_id, rule_version_sha256, trial_id,
                    privacy_tier, scope_id, session_sk, would_block,
                    occurred_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    shadow_eval_natural_id,
                    rule_id,
                    rule_version_sha256,
                    trial_id,
                    privacy_tier,
                    scope_id,
                    sess_sk_in,
                    wb_int,
                    occ_ts,
                    date_cst,
                    ingest_batch_id,
                ),
            )
            return int(cur.lastrowid)

    def append_shadow_label_event(
        self,
        shadow_eval_sk: int,
        recorded_at_utc_ms: int,
        ingest_batch_id: str,
        *,
        confirmed_true_positive: int | None = None,
        confirmed_false_positive: int | None = None,
        missed_signal_flagged: int = 0,
        label_seq: int | None = None,
    ) -> int:
        if type(shadow_eval_sk) is not int or shadow_eval_sk <= 0:
            raise ValueError(
                f"shadow_eval_sk must be a positive exact int, got {shadow_eval_sk!r}"
            )
        rec_ts = _require_exact_int(recorded_at_utc_ms, "recorded_at_utc_ms", min_value=0)
        assert rec_ts is not None
        ctp_int = _require_exact_int(
            confirmed_true_positive, "confirmed_true_positive", allow_none=True, min_value=0
        )
        cfp_int = _require_exact_int(
            confirmed_false_positive, "confirmed_false_positive", allow_none=True, min_value=0
        )
        missed_int = _require_exact_int(
            missed_signal_flagged, "missed_signal_flagged", min_value=0
        )
        seq_opt = _require_exact_int(label_seq, "label_seq", allow_none=True, min_value=1)
        with self.transaction() as conn:
            eval_exists = conn.execute(
                "SELECT 1 FROM fact_shadow_evaluation WHERE shadow_eval_sk = ?",
                (shadow_eval_sk,),
            ).fetchone()
            if eval_exists is None:
                raise ValueError(f"Unknown shadow_eval_sk={shadow_eval_sk}")
            if seq_opt is not None:
                existing_seq = conn.execute(
                    """
                    SELECT label_event_sk, confirmed_true_positive, confirmed_false_positive,
                           missed_signal_flagged, recorded_at_utc_ms
                    FROM fact_shadow_label_event
                    WHERE shadow_eval_sk = ? AND label_seq = ?
                    """,
                    (shadow_eval_sk, seq_opt),
                ).fetchone()
                if existing_seq is not None:
                    if (
                        existing_seq["confirmed_true_positive"] == ctp_int
                        and existing_seq["confirmed_false_positive"] == cfp_int
                        and int(existing_seq["missed_signal_flagged"]) == missed_int
                        and int(existing_seq["recorded_at_utc_ms"]) == rec_ts
                    ):
                        return int(existing_seq["label_event_sk"])
                seq = seq_opt
            else:
                existing_exact = conn.execute(
                    """
                    SELECT label_event_sk
                    FROM fact_shadow_label_event
                    WHERE shadow_eval_sk = ?
                      AND confirmed_true_positive IS ?
                      AND confirmed_false_positive IS ?
                      AND missed_signal_flagged = ?
                      AND recorded_at_utc_ms = ?
                    ORDER BY label_seq ASC
                    LIMIT 1
                    """,
                    (
                        shadow_eval_sk,
                        ctp_int,
                        cfp_int,
                        missed_int,
                        rec_ts,
                    ),
                ).fetchone()
                if existing_exact is not None:
                    return int(existing_exact["label_event_sk"])
                row = conn.execute(
                    "SELECT COALESCE(MAX(label_seq), 0) AS max_seq FROM fact_shadow_label_event WHERE shadow_eval_sk = ?",
                    (shadow_eval_sk,),
                ).fetchone()
                seq = int(row["max_seq"]) + 1

            cur = conn.execute(
                """
                INSERT INTO fact_shadow_label_event (
                    shadow_eval_sk, label_seq,
                    confirmed_true_positive, confirmed_false_positive,
                    missed_signal_flagged, recorded_at_utc_ms, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    shadow_eval_sk,
                    seq,
                    ctp_int,
                    cfp_int,
                    missed_int,
                    rec_ts,
                    ingest_batch_id,
                ),
            )
            return int(cur.lastrowid)

    # =========================================================================
    # DWS Partition Refresh (Additive Numerators/Denominators Only)
    # =========================================================================

    def refresh_dws_skill_daily(
        self,
        *,
        event_dates: Sequence[str] | None = None,
        refreshed_at_utc_ms: int | None = None,
    ) -> int:
        """Atomically delete and rebuild dws_skill_daily partitions for touched CST dates."""
        ref_ts = _require_exact_int(
            refreshed_at_utc_ms, "refreshed_at_utc_ms", allow_none=True, min_value=0
        )
        if event_dates is not None and not event_dates:
            return 0
        with self.transaction() as conn:
            where_clause = "WHERE version_resolution_status = 'resolved' AND skill_version_sk IS NOT NULL"
            params: list[Any] = []
            if event_dates:
                unique_dates = sorted(set(event_dates))
                placeholders = ", ".join("?" for _ in unique_dates)
                conn.execute(
                    f"DELETE FROM dws_skill_daily WHERE event_date_cst IN ({placeholders})",
                    unique_dates,
                )
                where_clause += f" AND event_date_cst IN ({placeholders})"
                params.extend(unique_dates)
            else:
                conn.execute("DELETE FROM dws_skill_daily")

            ref_expr = "?" if ref_ts is not None else "MAX(ingested_at_utc_ms)"
            select_params: list[Any] = []
            if ref_ts is not None:
                select_params.append(ref_ts)
            select_params.extend(params)

            sql = f"""
                INSERT INTO dws_skill_daily (
                    event_date_cst, device_id, skill_version_sk, model_harness_sk,
                    privacy_tier, scope_id,
                    exposure_count, skill_md_exposure_count, reference_exposure_count,
                    script_exposure_count, verified_execution_count, failed_execution_count,
                    text_mention_count, doc_read_count, unconfirmed_error_count,
                    error_count, session_count,
                    edit_churn_lines_sum, token_sum, refreshed_at_utc_ms
                )
                SELECT
                    event_date_cst,
                    device_id,
                    skill_version_sk,
                    model_harness_sk,
                    privacy_tier,
                    scope_id,
                    COUNT(*) AS exposure_count,
                    SUM(CASE WHEN exposure_kind = 'skill_md' THEN 1 ELSE 0 END) AS skill_md_exposure_count,
                    SUM(CASE WHEN exposure_kind = 'reference' THEN 1 ELSE 0 END) AS reference_exposure_count,
                    SUM(CASE WHEN exposure_kind = 'script' THEN 1 ELSE 0 END) AS script_exposure_count,
                    SUM(CASE WHEN exposure_evidence_kind IN ('skill_invocation', 'script_execution') THEN 1 ELSE 0 END)
                        AS verified_execution_count,
                    SUM(
                        CASE
                            WHEN exposure_evidence_kind IN ('skill_invocation', 'script_execution')
                             AND attributable_error_count > 0
                                THEN 1
                            ELSE 0
                        END
                    ) AS failed_execution_count,
                    SUM(CASE WHEN exposure_evidence_kind = 'text_mention' THEN 1 ELSE 0 END)
                        AS text_mention_count,
                    SUM(CASE WHEN exposure_evidence_kind = 'doc_read' THEN 1 ELSE 0 END)
                        AS doc_read_count,
                    SUM(unconfirmed_error_count) AS unconfirmed_error_count,
                    SUM(
                        CASE
                            WHEN attributable_error_count + unconfirmed_error_count > 0
                                THEN attributable_error_count + unconfirmed_error_count
                            ELSE post_exposure_errors
                        END
                    ) AS error_count,
                    COUNT(DISTINCT session_sk) AS session_count,
                    SUM(edit_churn_lines) AS edit_churn_lines_sum,
                    SUM(exposure_tokens) AS token_sum,
                    {ref_expr} AS refreshed_at_utc_ms
                FROM fact_skill_exposure
                {where_clause}
                GROUP BY
                    event_date_cst, device_id, skill_version_sk,
                    model_harness_sk, privacy_tier, scope_id
            """
            cur = conn.execute(sql, select_params)
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    def refresh_dws_for_dates(
        self,
        event_dates: Sequence[str] | None = None,
        *,
        refreshed_at_utc_ms: int | None = None,
    ) -> int:
        """Alias for atomic date-partitioned DWS rebuild."""
        return self.refresh_dws_skill_daily(
            event_dates=event_dates,
            refreshed_at_utc_ms=refreshed_at_utc_ms,
        )


SQLiteWALStore = WarehouseStore
