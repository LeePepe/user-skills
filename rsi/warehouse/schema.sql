-- =============================================================================
-- RSI v2 Layered Data Warehouse DDL (SQLite 3 + WAL + Foreign Keys)
-- =============================================================================
-- Architecture: ODS -> DIM -> DWD -> DWS -> ADS
-- Principles:
--   1. Honest Grain (atomic DWD fact tables + immutable OutcomeLedger event log; no OBT)
--   2. Strict SCD Type 2 on dim_skill_version using INTEGER UTC-ms & (skill_slug, privacy_tier, scope_id)
--   3. Immutable ODS File Generations vs Mutable Ingest Watermarks (first_line_sha256; zero rotation-offset corruption)
--   4. Anti-Fan-Out & Exact Cross-Midnight Distinct Sessions (pre-aggregate before cross-grain joins)
--   5. Missing Collection Is Not Zero (dim_coverage_expectation + dws_collection_coverage_daily + deterministic as_of anchor)
--   6. Evidence-Complete Scoring & Dual-Axis OutcomeLedger (8 evaluation x 7 deployment states)
-- =============================================================================
-- PER-CONNECTION PRAGMA CONTRACT (CRITICAL):
--   `PRAGMA foreign_keys = ON` and `PRAGMA recursive_triggers = ON` are
--   PER-CONNECTION SQLite settings (NOT persisted in the database file header).
--   Every time `WarehouseStore` opens an existing SQLite database file, it MUST
--   execute BOTH pragmas AND read them back (`PRAGMA foreign_keys;`,
--   `PRAGMA recursive_triggers;`) asserting that both return `1`.
-- =============================================================================

PRAGMA foreign_keys = ON;
PRAGMA recursive_triggers = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;

-- =============================================================================
-- LAYER 2 (DECLARED FIRST FOR FK CLARITY): DIM — Conformed Dimensions
-- =============================================================================

CREATE TABLE IF NOT EXISTS dim_device (
    device_id             TEXT PRIMARY KEY,
    host_role             TEXT NOT NULL CHECK (host_role IN ('primary', 'auxiliary')),
    os_family             TEXT NOT NULL DEFAULT 'unknown',
    timezone_name         TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    collection_status     TEXT NOT NULL DEFAULT 'active'
                          CHECK (collection_status IN ('active', 'stale', 'degraded', 'offline')),
    last_heartbeat_utc_ms INTEGER CHECK (last_heartbeat_utc_ms IS NULL OR (typeof(last_heartbeat_utc_ms) = 'integer' AND last_heartbeat_utc_ms >= 0)),
    created_at_utc_ms     INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0),
    updated_at_utc_ms     INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

CREATE TABLE IF NOT EXISTS dim_agent_host (
    agent_host              TEXT PRIMARY KEY
                            CHECK (agent_host IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')),
    display_name            TEXT NOT NULL,
    log_format              TEXT NOT NULL,
    supports_skill_exposure INTEGER NOT NULL DEFAULT 1 CHECK (typeof(supports_skill_exposure) = 'integer' AND supports_skill_exposure IN (0, 1)),
    supports_token_usage    INTEGER NOT NULL DEFAULT 1 CHECK (typeof(supports_token_usage) = 'integer' AND supports_token_usage IN (0, 1)),
    created_at_utc_ms       INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0)
);

CREATE TABLE IF NOT EXISTS dim_repo (
    repo_id           TEXT PRIMARY KEY,
    repo_name         TEXT NOT NULL,
    privacy_tier      TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    default_branch    TEXT NOT NULL DEFAULT 'main',
    is_active         INTEGER NOT NULL DEFAULT 1 CHECK (typeof(is_active) = 'integer' AND is_active IN (0, 1)),
    created_at_utc_ms INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0),
    updated_at_utc_ms INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_dim_repo_tier_active
    ON dim_repo (privacy_tier, is_active);

CREATE TABLE IF NOT EXISTS dim_model_harness (
    model_harness_sk  INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_type      TEXT NOT NULL,
    model_id          TEXT NOT NULL,
    provider_family   TEXT NOT NULL,
    reasoning_level   TEXT NOT NULL DEFAULT 'default',
    created_at_utc_ms INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0),
    UNIQUE (harness_type, model_id, provider_family, reasoning_level)
);

-- SCD Type 2 Skill Version Dimension
-- Natural identity: (skill_slug, privacy_tier, scope_id)
--   * public      -> scope_id MUST be 'global_public'
--   * single_repo -> scope_id identifies the isolated repository (never 'global_public')
--   * work        -> scope_id identifies the work scope (never 'global_public')
-- All interval comparisons use strict INTEGER (typeof = 'integer') UTC epoch milliseconds.
CREATE TABLE IF NOT EXISTS dim_skill_version (
    skill_version_sk  INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_slug        TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier      TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id          TEXT NOT NULL CHECK (
                          length(trim(scope_id)) > 0
                          AND (
                              (privacy_tier = 'public' AND scope_id = 'global_public')
                              OR (privacy_tier != 'public' AND scope_id != 'global_public')
                          )
                          AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                      ),
    content_sha256    TEXT NOT NULL
                      CHECK (length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'),
    git_commit_sha    TEXT
                      CHECK (git_commit_sha IS NULL OR (length(git_commit_sha) = 40 AND git_commit_sha NOT GLOB '*[^0-9a-f]*')),
    token_budget_est  INTEGER CHECK (token_budget_est IS NULL OR (typeof(token_budget_est) = 'integer' AND token_budget_est >= 0)),
    valid_from_utc_ms INTEGER NOT NULL CHECK (typeof(valid_from_utc_ms) = 'integer' AND valid_from_utc_ms >= 0),
    valid_to_utc_ms   INTEGER CHECK (valid_to_utc_ms IS NULL OR (typeof(valid_to_utc_ms) = 'integer' AND valid_to_utc_ms > valid_from_utc_ms)),
    is_current        INTEGER NOT NULL CHECK (typeof(is_current) = 'integer' AND is_current IN (0, 1)),
    created_at_utc_ms INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0),
    CHECK (
        (is_current = 1 AND valid_to_utc_ms IS NULL)
        OR (is_current = 0 AND valid_to_utc_ms IS NOT NULL AND valid_to_utc_ms > valid_from_utc_ms)
    ),
    UNIQUE (skill_slug, privacy_tier, scope_id, valid_from_utc_ms),
    UNIQUE (skill_version_sk, privacy_tier, scope_id)
);

-- Enforce at most one active (current) version per (skill_slug, privacy_tier, scope_id)
CREATE UNIQUE INDEX IF NOT EXISTS uq_dim_skill_version_current
    ON dim_skill_version (skill_slug, privacy_tier, scope_id)
    WHERE is_current = 1;

-- Covering index for As-Of point-in-time joins
CREATE INDEX IF NOT EXISTS idx_dim_skill_version_asof
    ON dim_skill_version (skill_slug, privacy_tier, scope_id, valid_from_utc_ms, valid_to_utc_ms);

-- SCD Type 2 half-open interval [valid_from_utc_ms, valid_to_utc_ms) non-overlap guard (INSERT)
CREATE TRIGGER IF NOT EXISTS trg_dim_skill_version_no_overlap_insert
BEFORE INSERT ON dim_skill_version
FOR EACH ROW
WHEN EXISTS (
    SELECT 1
    FROM dim_skill_version AS existing
    WHERE existing.skill_slug = NEW.skill_slug
      AND existing.privacy_tier = NEW.privacy_tier
      AND existing.scope_id = NEW.scope_id
      AND existing.valid_from_utc_ms < COALESCE(NEW.valid_to_utc_ms, 9223372036854775807)
      AND NEW.valid_from_utc_ms < COALESCE(existing.valid_to_utc_ms, 9223372036854775807)
)
BEGIN
    SELECT RAISE(ABORT, 'SCD2 overlap detected on dim_skill_version (INSERT)');
END;

-- SCD Type 2 half-open interval [valid_from_utc_ms, valid_to_utc_ms) non-overlap guard (UPDATE)
CREATE TRIGGER IF NOT EXISTS trg_dim_skill_version_no_overlap_update
BEFORE UPDATE OF skill_slug, privacy_tier, scope_id, valid_from_utc_ms, valid_to_utc_ms, is_current ON dim_skill_version
FOR EACH ROW
WHEN EXISTS (
    SELECT 1
    FROM dim_skill_version AS existing
    WHERE existing.skill_version_sk != NEW.skill_version_sk
      AND existing.skill_slug = NEW.skill_slug
      AND existing.privacy_tier = NEW.privacy_tier
      AND existing.scope_id = NEW.scope_id
      AND existing.valid_from_utc_ms < COALESCE(NEW.valid_to_utc_ms, 9223372036854775807)
      AND NEW.valid_from_utc_ms < COALESCE(existing.valid_to_utc_ms, 9223372036854775807)
)
BEGIN
    SELECT RAISE(ABORT, 'SCD2 overlap detected on dim_skill_version (UPDATE)');
END;

CREATE TABLE IF NOT EXISTS dim_rule (
    rule_id              TEXT PRIMARY KEY,
    skill_slug           TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    rule_kind            TEXT NOT NULL
                         CHECK (rule_kind IN ('hard_gate', 'soft_guideline', 'anti_pattern', 'checklist', 'routing_rule')),
    privacy_tier         TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id             TEXT NOT NULL CHECK (
                             length(trim(scope_id)) > 0
                             AND (
                                 (privacy_tier = 'public' AND scope_id = 'global_public')
                                 OR (privacy_tier != 'public' AND scope_id != 'global_public')
                             )
                             AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                         ),
    active_flag          INTEGER NOT NULL DEFAULT 1 CHECK (typeof(active_flag) = 'integer' AND active_flag IN (0, 1)),
    introduced_at_utc_ms INTEGER NOT NULL CHECK (typeof(introduced_at_utc_ms) = 'integer' AND introduced_at_utc_ms >= 0),
    updated_at_utc_ms    INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0),
    UNIQUE (rule_id, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_dim_rule_skill_scope_active
    ON dim_rule (skill_slug, privacy_tier, scope_id, active_flag);

-- Explicit per-scope expected collection coverage matrix.
-- Replaces hardcoded host_role/agent_host assumptions so auxiliary local warehouses can register
-- their active work/single_repo/public sources and 30-day rule checks cover info_flow_event too.
CREATE TABLE IF NOT EXISTS dim_coverage_expectation (
    privacy_tier      TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id          TEXT NOT NULL CHECK (
                          length(trim(scope_id)) > 0
                          AND (
                              (privacy_tier = 'public' AND scope_id = 'global_public')
                              OR (privacy_tier != 'public' AND scope_id != 'global_public')
                          )
                          AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                      ),
    device_id         TEXT NOT NULL REFERENCES dim_device(device_id),
    source_kind       TEXT NOT NULL CHECK (source_kind IN (
                          'pi_session', 'cindy_session', 'copilot_cli_session',
                          'claude_code_session', 'codex_session',
                          'git_snapshot', 'pr_event', 'info_flow_event',
                          'benchmark_run', 'manual_entry', 'falcon_jev'
                      )),
    metric_family     TEXT NOT NULL CHECK (metric_family IN ('skill_exposure', 'rule_reference')),
    is_required       INTEGER NOT NULL DEFAULT 1 CHECK (typeof(is_required) = 'integer' AND is_required IN (0, 1)),
    created_at_utc_ms INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0),
    PRIMARY KEY (privacy_tier, scope_id, device_id, source_kind)
);

CREATE INDEX IF NOT EXISTS idx_dim_coverage_expectation_lookup
    ON dim_coverage_expectation (privacy_tier, scope_id, metric_family, is_required, device_id, source_kind);

-- =============================================================================
-- LAYER 1: ODS — Deterministic Clock, Trial Policy, Ingest Batches, Immutable Generations & Watermarks
-- =============================================================================

-- Single-row deterministic reference clock for ADS windowing and coverage verification.
-- When absent, ADS views fall back to the latest committed ods_ingest_batch timestamp.
CREATE TABLE IF NOT EXISTS ods_warehouse_clock (
    clock_id          INTEGER PRIMARY KEY CHECK (typeof(clock_id) = 'integer' AND clock_id = 1),
    as_of_utc_ms      INTEGER NOT NULL CHECK (typeof(as_of_utc_ms) = 'integer' AND as_of_utc_ms >= 0),
    as_of_date_cst    TEXT NOT NULL
                      CHECK (length(as_of_date_cst) = 10 AND as_of_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    updated_at_utc_ms INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

-- Monotonic-only persistent sealed replay watermark (strictly separate from rewindable ods_warehouse_clock query cursor).
-- Once sealed_utc_ms advances, it can NEVER decrease or be deleted, preventing label backfills into published replays.
CREATE TABLE IF NOT EXISTS ods_sealed_watermark (
    watermark_id      INTEGER PRIMARY KEY CHECK (typeof(watermark_id) = 'integer' AND watermark_id = 1),
    sealed_utc_ms     INTEGER NOT NULL CHECK (typeof(sealed_utc_ms) = 'integer' AND sealed_utc_ms >= 0),
    updated_at_utc_ms INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

CREATE TRIGGER IF NOT EXISTS trg_ods_sealed_watermark_monotonic
BEFORE UPDATE ON ods_sealed_watermark
FOR EACH ROW
WHEN NEW.sealed_utc_ms < OLD.sealed_utc_ms
BEGIN
    SELECT RAISE(ABORT, 'ods_sealed_watermark.sealed_utc_ms is strictly monotonic and cannot be rewound');
END;

CREATE TRIGGER IF NOT EXISTS trg_ods_sealed_watermark_no_delete
BEFORE DELETE ON ods_sealed_watermark
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_sealed_watermark cannot be deleted or replaced');
END;

-- Single-row authoritative trial policy lock.
-- Fail-closed: when absent or auto_merge_enabled = 0, fact_evolution_outcome refuses auto_merge_blocked_by_trial = 0.
CREATE TABLE IF NOT EXISTS ods_trial_policy (
    policy_id          INTEGER PRIMARY KEY CHECK (typeof(policy_id) = 'integer' AND policy_id = 1),
    trial_status       TEXT NOT NULL CHECK (trial_status IN ('active', 'graduated')),
    trial_period_days  INTEGER NOT NULL CHECK (typeof(trial_period_days) = 'integer' AND trial_period_days >= 1),
    auto_merge_enabled INTEGER NOT NULL CHECK (
                           typeof(auto_merge_enabled) = 'integer'
                           AND (
                               (trial_status = 'active' AND auto_merge_enabled = 0)
                               OR (trial_status = 'graduated' AND auto_merge_enabled IN (0, 1))
                           )
                       ),
    updated_at_utc_ms  INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

-- Single-row active Meta-RSI tuning snapshot synced from rsi/config/tuning.json (SSOT for Shadow/Jev SQL views)
CREATE TABLE IF NOT EXISTS ods_tuning_config (
    config_row_id        INTEGER PRIMARY KEY CHECK (typeof(config_row_id) = 'integer' AND config_row_id = 1),
    config_id            TEXT NOT NULL CHECK (length(trim(config_id)) > 0),
    jev_grey_low         REAL NOT NULL DEFAULT 0.30 CHECK (jev_grey_low >= 0.0 AND jev_grey_low < jev_grey_high),
    jev_grey_high        REAL NOT NULL DEFAULT 0.70 CHECK (jev_grey_high > jev_grey_low AND jev_grey_high <= 1.0),
    jev_min_margin       REAL NOT NULL DEFAULT 0.25 CHECK (jev_min_margin >= 0.0 AND jev_min_margin <= 1.0),
    min_shadow_days      INTEGER NOT NULL DEFAULT 7 CHECK (typeof(min_shadow_days) = 'integer' AND min_shadow_days >= 7),
    max_shadow_days      INTEGER NOT NULL DEFAULT 14 CHECK (typeof(max_shadow_days) = 'integer' AND max_shadow_days >= min_shadow_days AND max_shadow_days <= 30),
    min_shadow_samples   INTEGER NOT NULL DEFAULT 5 CHECK (typeof(min_shadow_samples) = 'integer' AND min_shadow_samples >= 1),
    min_shadow_precision REAL NOT NULL DEFAULT 0.85 CHECK (min_shadow_precision >= 0.0 AND min_shadow_precision <= 1.0),
    max_shadow_fp_rate   REAL NOT NULL DEFAULT 0.10 CHECK (max_shadow_fp_rate >= 0.0 AND max_shadow_fp_rate <= 1.0),
    demote_fp_rate       REAL NOT NULL DEFAULT 0.20 CHECK (demote_fp_rate >= max_shadow_fp_rate AND demote_fp_rate <= 1.0),
    demote_zero_hit_days INTEGER NOT NULL DEFAULT 30 CHECK (typeof(demote_zero_hit_days) = 'integer' AND demote_zero_hit_days >= 14),
    updated_at_utc_ms    INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0)
);

CREATE TABLE IF NOT EXISTS ods_ingest_batch (
    batch_id           TEXT PRIMARY KEY,
    device_id          TEXT NOT NULL REFERENCES dim_device(device_id),
    collector_name     TEXT NOT NULL,
    collector_version  TEXT NOT NULL,
    started_at_utc_ms  INTEGER NOT NULL CHECK (typeof(started_at_utc_ms) = 'integer' AND started_at_utc_ms >= 0),
    finished_at_utc_ms INTEGER CHECK (finished_at_utc_ms IS NULL OR (typeof(finished_at_utc_ms) = 'integer' AND finished_at_utc_ms >= started_at_utc_ms)),
    status             TEXT NOT NULL CHECK (status IN ('running', 'committed', 'failed', 'partial')),
    files_scanned      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(files_scanned) = 'integer' AND files_scanned >= 0),
    records_upserted   INTEGER NOT NULL DEFAULT 0 CHECK (typeof(records_upserted) = 'integer' AND records_upserted >= 0),
    error_summary      TEXT
);

CREATE INDEX IF NOT EXISTS idx_ods_ingest_batch_device_time
    ON ods_ingest_batch (device_id, collector_name, started_at_utc_ms DESC);

CREATE TRIGGER IF NOT EXISTS trg_ods_ingest_batch_start_immutable
BEFORE UPDATE OF batch_id, started_at_utc_ms ON ods_ingest_batch
FOR EACH ROW
WHEN NEW.batch_id IS NOT OLD.batch_id OR NEW.started_at_utc_ms IS NOT OLD.started_at_utc_ms
BEGIN
    SELECT RAISE(ABORT, 'ods_ingest_batch.batch_id and started_at_utc_ms are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_ods_ingest_batch_device_immutable
BEFORE UPDATE OF device_id ON ods_ingest_batch
FOR EACH ROW
WHEN NEW.device_id IS NOT OLD.device_id
BEGIN
    SELECT RAISE(ABORT, 'ods_ingest_batch.device_id is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_ods_ingest_batch_no_delete
BEFORE DELETE ON ods_ingest_batch
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_ingest_batch rows cannot be deleted or replaced');
END;

-- Immutable source file generation identity.
-- Uses stable first_line_sha256 (exact SHA-256 of the first complete line/record up to the first '\n')
-- + generation_token so short-file appends (e.g. 1KB -> 2KB) keep first_line_sha256 100% invariant
-- on the SAME generation while rotation or truncation opens a new generation.
-- Decoupled from agent_host (only *_session source_kinds require agent_host).
CREATE TABLE IF NOT EXISTS ods_source_generation (
    generation_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id             TEXT NOT NULL REFERENCES dim_device(device_id),
    source_kind           TEXT NOT NULL CHECK (source_kind IN (
                              'pi_session', 'cindy_session', 'copilot_cli_session',
                              'claude_code_session', 'codex_session',
                              'git_snapshot', 'pr_event', 'info_flow_event',
                              'benchmark_run', 'manual_entry', 'falcon_jev'
                          )),
    agent_host            TEXT REFERENCES dim_agent_host(agent_host),
    source_natural_key    TEXT NOT NULL CHECK (length(trim(source_natural_key)) > 0),
    first_line_sha256     TEXT NOT NULL
                          CHECK (length(first_line_sha256) = 64 AND first_line_sha256 NOT GLOB '*[^0-9a-f]*'),
    file_inode_token      TEXT NOT NULL DEFAULT 'inode-1' CHECK (length(trim(file_inode_token)) > 0),
    generation_token      TEXT NOT NULL DEFAULT 'gen-1' CHECK (length(trim(generation_token)) > 0),
    pointer_uri           TEXT NOT NULL CHECK (length(trim(pointer_uri)) > 0),
    last_known_size_bytes INTEGER NOT NULL DEFAULT 0
                          CHECK (typeof(last_known_size_bytes) = 'integer' AND last_known_size_bytes >= 0),
    first_seen_utc_ms     INTEGER NOT NULL
                          CHECK (typeof(first_seen_utc_ms) = 'integer' AND first_seen_utc_ms >= 0),
    retention_status      TEXT NOT NULL DEFAULT 'available'
                          CHECK (retention_status IN ('available', 'rotated', 'purged')),
    first_batch_id        TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (
        (source_kind = 'pi_session'             AND agent_host IS NOT NULL AND agent_host = 'pi')
        OR (source_kind = 'cindy_session'       AND agent_host IS NOT NULL AND agent_host = 'cindy')
        OR (source_kind = 'copilot_cli_session' AND agent_host IS NOT NULL AND agent_host = 'copilot_cli')
        OR (source_kind = 'claude_code_session' AND agent_host IS NOT NULL AND agent_host = 'claude_code')
        OR (source_kind = 'codex_session'       AND agent_host IS NOT NULL AND agent_host = 'codex')
        OR (source_kind IN ('git_snapshot', 'pr_event', 'info_flow_event', 'benchmark_run', 'manual_entry', 'falcon_jev')
            AND agent_host IS NULL)
    ),
    UNIQUE (device_id, source_kind, source_natural_key, first_line_sha256, generation_token),
    UNIQUE (generation_id, device_id, source_kind, source_natural_key)
);

CREATE INDEX IF NOT EXISTS idx_ods_source_generation_lookup
    ON ods_source_generation (device_id, source_kind, retention_status, first_seen_utc_ms);

-- Guard immutable identity columns of ods_source_generation (only monotonic last_known_size_bytes and retention_status may change).
CREATE TRIGGER IF NOT EXISTS trg_ods_source_generation_immutable
BEFORE UPDATE OF device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, first_seen_utc_ms, first_batch_id ON ods_source_generation
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_source_generation identity columns are immutable');
END;

-- Enforce monotonic growth on last_known_size_bytes; file truncation requires rotating and opening a new generation.
CREATE TRIGGER IF NOT EXISTS trg_ods_source_generation_monotonic_size
BEFORE UPDATE OF last_known_size_bytes ON ods_source_generation
FOR EACH ROW
WHEN NEW.last_known_size_bytes < OLD.last_known_size_bytes
BEGIN
    SELECT RAISE(ABORT, 'ods_source_generation.last_known_size_bytes must be monotonic; truncation requires a new generation');
END;

-- Enforce monotonic retention_status transitions: available -> rotated -> purged (never reversed).
CREATE TRIGGER IF NOT EXISTS trg_ods_source_generation_monotonic_retention
BEFORE UPDATE OF retention_status ON ods_source_generation
FOR EACH ROW
WHEN (OLD.retention_status = 'rotated' AND NEW.retention_status = 'available')
  OR (OLD.retention_status = 'purged' AND NEW.retention_status IN ('available', 'rotated'))
BEGIN
    SELECT RAISE(ABORT, 'ods_source_generation.retention_status is strictly monotonic (available -> rotated -> purged)');
END;

-- Block DELETE and same-generation_id INSERT OR REPLACE (enforced under PRAGMA recursive_triggers = ON).
CREATE TRIGGER IF NOT EXISTS trg_ods_source_generation_no_delete
BEFORE DELETE ON ods_source_generation
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_source_generation rows are immutable and cannot be deleted or replaced');
END;

-- Persistent append-only quarantine ledger for source generations ever associated with a quarantined session/child.
CREATE TABLE IF NOT EXISTS ods_generation_quarantine (
    generation_id            INTEGER PRIMARY KEY REFERENCES ods_source_generation(generation_id),
    first_quarantined_utc_ms INTEGER NOT NULL CHECK (typeof(first_quarantined_utc_ms) = 'integer' AND first_quarantined_utc_ms >= 0),
    reason                   TEXT NOT NULL CHECK (length(trim(reason)) > 0)
);

CREATE TRIGGER IF NOT EXISTS trg_ods_generation_quarantine_no_update
BEFORE UPDATE ON ods_generation_quarantine
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_generation_quarantine is append-only and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS trg_ods_generation_quarantine_no_delete
BEFORE DELETE ON ods_generation_quarantine
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'ods_generation_quarantine is append-only and cannot be deleted');
END;

-- Mutable per-source ingestion cursor pointing to the active immutable generation of the SAME source.
CREATE TABLE IF NOT EXISTS ods_ingest_watermark (
    device_id             TEXT NOT NULL REFERENCES dim_device(device_id),
    source_kind           TEXT NOT NULL CHECK (source_kind IN (
                              'pi_session', 'cindy_session', 'copilot_cli_session',
                              'claude_code_session', 'codex_session',
                              'git_snapshot', 'pr_event', 'info_flow_event',
                              'benchmark_run', 'manual_entry', 'falcon_jev'
                          )),
    source_natural_key    TEXT NOT NULL CHECK (length(trim(source_natural_key)) > 0),
    current_generation_id  INTEGER NOT NULL,
    watermark_byte_offset  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(watermark_byte_offset) = 'integer' AND watermark_byte_offset >= 0),
    consumed_prefix_sha256 TEXT
                           CHECK (consumed_prefix_sha256 IS NULL OR (length(consumed_prefix_sha256) = 64 AND consumed_prefix_sha256 NOT GLOB '*[^0-9a-f]*')),
    file_mtime_epoch_ms    INTEGER NOT NULL DEFAULT 0 CHECK (typeof(file_mtime_epoch_ms) = 'integer' AND file_mtime_epoch_ms >= 0),
    collection_status      TEXT NOT NULL DEFAULT 'ok'
                           CHECK (collection_status IN (
                               'ok', 'partial', 'missing', 'rotated', 'permission_denied', 'parse_error'
                           )),
    last_batch_id          TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    updated_at_utc_ms      INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0),
    CHECK (watermark_byte_offset = 0 OR consumed_prefix_sha256 IS NOT NULL),
    PRIMARY KEY (device_id, source_kind, source_natural_key),
    FOREIGN KEY (current_generation_id, device_id, source_kind, source_natural_key)
        REFERENCES ods_source_generation(generation_id, device_id, source_kind, source_natural_key)
);

CREATE INDEX IF NOT EXISTS idx_ods_ingest_watermark_status
    ON ods_ingest_watermark (device_id, source_kind, collection_status, updated_at_utc_ms);

-- =============================================================================
-- LAYER 3: DWD — Promoted Evidence Registry, Honest-Grain Atomic Facts & Immutable OutcomeLedger
-- =============================================================================

-- 0. dwd_evidence_bundle (Authoritative registry of PrivacyGuard-promoted EvidenceBundles)
CREATE TABLE IF NOT EXISTS dwd_evidence_bundle (
    evidence_bundle_id  TEXT PRIMARY KEY CHECK (length(trim(evidence_bundle_id)) > 0),
    eval_kind           TEXT NOT NULL CHECK (eval_kind IN (
                            'candidate_admission', 'skill_edit_review',
                            'pr_quality_review', 'benchmark_trial', 'info_flow_audit'
                        )),
    privacy_tier        TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id            TEXT NOT NULL CHECK (
                            length(trim(scope_id)) > 0
                            AND (
                                (privacy_tier = 'public' AND scope_id = 'global_public')
                                OR (privacy_tier != 'public' AND scope_id != 'global_public')
                            )
                            AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                        ),
    zero_pii_verified   INTEGER NOT NULL CHECK (typeof(zero_pii_verified) = 'integer' AND zero_pii_verified = 1),
    evidence_complete   INTEGER NOT NULL CHECK (typeof(evidence_complete) = 'integer' AND evidence_complete IN (0, 1)),
    scorable            INTEGER NOT NULL CHECK (typeof(scorable) = 'integer' AND scorable = evidence_complete),
    raw_pointer_count   INTEGER NOT NULL CHECK (
                            typeof(raw_pointer_count) = 'integer'
                            AND raw_pointer_count >= 0
                            AND ((evidence_complete = 1 AND raw_pointer_count >= 1) OR evidence_complete = 0)
                        ),
    bundle_sha256       TEXT NOT NULL
                        CHECK (length(bundle_sha256) = 64 AND bundle_sha256 NOT GLOB '*[^0-9a-f]*'),
    bundle_json         TEXT CHECK (bundle_json IS NULL OR (json_valid(bundle_json) AND json_type(bundle_json) = 'object')),
    assembled_at_utc_ms INTEGER NOT NULL CHECK (typeof(assembled_at_utc_ms) = 'integer' AND assembled_at_utc_ms >= 0),
    ingest_batch_id     TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    source_session_sk   INTEGER REFERENCES fact_session(session_sk),
    is_revoked          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_revoked) = 'integer' AND is_revoked IN (0, 1)),
    UNIQUE (evidence_bundle_id, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_dwd_evidence_bundle_scope_kind
    ON dwd_evidence_bundle (privacy_tier, scope_id, eval_kind, evidence_complete, scorable);

CREATE INDEX IF NOT EXISTS idx_dwd_evidence_bundle_source_session
    ON dwd_evidence_bundle (source_session_sk);

-- Promoted EvidenceBundles are immutable except one-way quarantine revocation (is_revoked: 0 -> 1);
-- revisions must publish a new evidence_bundle_id.
CREATE TRIGGER IF NOT EXISTS trg_dwd_evidence_bundle_no_update
BEFORE UPDATE ON dwd_evidence_bundle
FOR EACH ROW
WHEN NOT (
    OLD.is_revoked = 0
    AND NEW.is_revoked = 1
    AND NEW.evidence_bundle_id IS OLD.evidence_bundle_id
    AND NEW.eval_kind IS OLD.eval_kind
    AND NEW.privacy_tier IS OLD.privacy_tier
    AND NEW.scope_id IS OLD.scope_id
    AND NEW.zero_pii_verified IS OLD.zero_pii_verified
    AND NEW.evidence_complete IS OLD.evidence_complete
    AND NEW.scorable IS OLD.scorable
    AND NEW.raw_pointer_count IS OLD.raw_pointer_count
    AND NEW.bundle_sha256 IS OLD.bundle_sha256
    AND NEW.bundle_json IS OLD.bundle_json
    AND NEW.assembled_at_utc_ms IS OLD.assembled_at_utc_ms
    AND NEW.ingest_batch_id IS OLD.ingest_batch_id
    AND NEW.source_session_sk IS OLD.source_session_sk
)
BEGIN
    SELECT RAISE(ABORT, 'dwd_evidence_bundle is immutable except one-way quarantine revocation; publish a new evidence_bundle_id for revisions');
END;

CREATE TRIGGER IF NOT EXISTS trg_dwd_evidence_bundle_no_delete
BEFORE DELETE ON dwd_evidence_bundle
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'dwd_evidence_bundle is immutable; publish a new evidence_bundle_id for revisions');
END;

-- 1. fact_session (Grain: 1 agent session)
CREATE TABLE IF NOT EXISTS fact_session (
    session_sk           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id            TEXT NOT NULL REFERENCES dim_device(device_id),
    agent_host           TEXT NOT NULL REFERENCES dim_agent_host(agent_host),
    external_session_id  TEXT NOT NULL CHECK (length(trim(external_session_id)) > 0),
    repo_id              TEXT REFERENCES dim_repo(repo_id),
    privacy_tier         TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id             TEXT NOT NULL CHECK (
                             length(trim(scope_id)) > 0
                             AND (
                                 (privacy_tier = 'public' AND scope_id = 'global_public')
                                 OR (privacy_tier != 'public' AND scope_id != 'global_public')
                             )
                             AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                         ),
    model_harness_sk     INTEGER NOT NULL REFERENCES dim_model_harness(model_harness_sk),
    started_at_utc_ms    INTEGER NOT NULL CHECK (typeof(started_at_utc_ms) = 'integer' AND started_at_utc_ms >= 0),
    ended_at_utc_ms      INTEGER CHECK (ended_at_utc_ms IS NULL OR (typeof(ended_at_utc_ms) = 'integer' AND ended_at_utc_ms >= started_at_utc_ms)),
    ingested_at_utc_ms   INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst       TEXT NOT NULL
                         CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    is_bare_chat         INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_bare_chat) = 'integer' AND is_bare_chat IN (0, 1)),
    topic_cluster        TEXT,
    turn_count           INTEGER NOT NULL DEFAULT 0 CHECK (typeof(turn_count) = 'integer' AND turn_count >= 0),
    total_input_tokens   INTEGER NOT NULL DEFAULT 0 CHECK (typeof(total_input_tokens) = 'integer' AND total_input_tokens >= 0),
    total_output_tokens  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(total_output_tokens) = 'integer' AND total_output_tokens >= 0),
    source_generation_id INTEGER NOT NULL REFERENCES ods_source_generation(generation_id),
    byte_offset_start    INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    span_truncated       INTEGER NOT NULL DEFAULT 0 CHECK (typeof(span_truncated) = 'integer' AND span_truncated IN (0, 1)),
    excerpt_sha256       TEXT NOT NULL
                         CHECK (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*'),
    ingest_batch_id      TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    updated_at_utc_ms    INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0),
    UNIQUE (device_id, agent_host, external_session_id),
    UNIQUE (session_sk, privacy_tier, scope_id),
    UNIQUE (session_sk, device_id, agent_host),
    UNIQUE (session_sk, device_id, agent_host, model_harness_sk)
);

-- Unconditional one-way guard: once a session is 'work' or 'work_quarantine', it can NEVER escalate
-- back to non-'work' or out of 'work_quarantine', even when zero child rows exist.
CREATE TRIGGER IF NOT EXISTS trg_fact_session_work_quarantine_one_way
BEFORE UPDATE OF privacy_tier, scope_id ON fact_session
FOR EACH ROW
WHEN (OLD.privacy_tier = 'work' AND NEW.privacy_tier != 'work')
  OR (OLD.scope_id = 'work_quarantine' AND NEW.scope_id != 'work_quarantine')
BEGIN
    SELECT RAISE(ABORT, 'fact_session cannot escalate out of work or work_quarantine');
END;

-- Immediate (non-deferrable) guard preventing reclassifying a session while exposures, scorer judgements, or shadow evaluations still bind its old scope
-- Permits ONLY one-way sticky quarantine downgrade (any non-quarantined scope -> ('work', 'work_quarantine')),
-- which WarehouseStore.upsert_session executes atomically alongside derived-reference detachment, child exposure downgrade, and DWS rebuild.
CREATE TRIGGER IF NOT EXISTS trg_fact_session_scope_immutable_with_exposures
BEFORE UPDATE OF privacy_tier, scope_id ON fact_session
FOR EACH ROW
WHEN (NEW.privacy_tier != OLD.privacy_tier OR NEW.scope_id != OLD.scope_id)
 AND NOT (
     OLD.scope_id != 'work_quarantine'
     AND NEW.privacy_tier = 'work'
     AND NEW.scope_id = 'work_quarantine'
 )
 AND (
     EXISTS (SELECT 1 FROM fact_scorer_judgement WHERE session_sk = OLD.session_sk)
     OR EXISTS (SELECT 1 FROM fact_shadow_evaluation WHERE session_sk = OLD.session_sk)
     OR EXISTS (SELECT 1 FROM fact_skill_exposure WHERE session_sk = OLD.session_sk)
 )
BEGIN
    SELECT RAISE(ABORT, 'cannot reclassify fact_session (privacy_tier, scope_id) while child exposures, scorer judgements, or shadow evaluations reference it');
END;

-- Immediate (non-deferrable) guard blocking surrogate PK mutation including SQLite rowid/_rowid_/oid aliases
CREATE TRIGGER IF NOT EXISTS trg_fact_session_pk_immutable
BEFORE UPDATE ON fact_session
FOR EACH ROW
WHEN NEW.session_sk IS NOT OLD.session_sk
BEGIN
    SELECT RAISE(ABORT, 'fact_session.session_sk is immutable');
END;

-- Immediate (non-deferrable) guard blocking natural-key mutation on fact_session
CREATE TRIGGER IF NOT EXISTS trg_fact_session_natural_key_immutable
BEFORE UPDATE OF device_id, agent_host, external_session_id ON fact_session
FOR EACH ROW
WHEN NEW.device_id != OLD.device_id
  OR NEW.agent_host != OLD.agent_host
  OR NEW.external_session_id != OLD.external_session_id
BEGIN
    SELECT RAISE(ABORT, 'fact_session natural key (device_id, agent_host, external_session_id) is immutable');
END;

-- Unconditional guard blocking DELETE or INSERT OR REPLACE on any 'work' or 'work_quarantine' session,
-- even when zero child rows exist, preventing INSERT OR REPLACE from replacing a childless work session with public.
CREATE TRIGGER IF NOT EXISTS trg_fact_session_protect_work_delete
BEFORE DELETE ON fact_session
FOR EACH ROW
WHEN OLD.privacy_tier = 'work' OR OLD.scope_id = 'work_quarantine'
BEGIN
    SELECT RAISE(ABORT, 'cannot delete or replace work or work_quarantine fact_session');
END;

-- Immediate (non-deferrable) guard blocking DELETE or INSERT OR REPLACE on any referenced session even under defer_foreign_keys
CREATE TRIGGER IF NOT EXISTS trg_fact_session_no_delete_referenced
BEFORE DELETE ON fact_session
FOR EACH ROW
WHEN EXISTS (SELECT 1 FROM fact_skill_exposure WHERE session_sk = OLD.session_sk)
  OR EXISTS (SELECT 1 FROM fact_tool_event WHERE session_sk = OLD.session_sk)
  OR EXISTS (SELECT 1 FROM fact_scorer_judgement WHERE session_sk = OLD.session_sk)
  OR EXISTS (SELECT 1 FROM fact_shadow_evaluation WHERE session_sk = OLD.session_sk)
  OR EXISTS (SELECT 1 FROM dwd_evidence_bundle WHERE source_session_sk = OLD.session_sk)
BEGIN
    SELECT RAISE(ABORT, 'cannot delete or replace fact_session while child exposures, tool events, scorer judgements, or shadow evaluations reference it');
END;

-- Generation ownership & source_kind backstop on fact_session
CREATE TRIGGER IF NOT EXISTS trg_fact_session_generation_insert
BEFORE INSERT ON fact_session
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_session.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_session_generation_update
BEFORE UPDATE OF device_id, agent_host, source_generation_id ON fact_session
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_session.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

CREATE INDEX IF NOT EXISTS idx_fact_session_date_slice
    ON fact_session (event_date_cst, device_id, privacy_tier, scope_id, is_bare_chat, model_harness_sk);

-- Automatically persist source_generation_id in ods_generation_quarantine whenever a session
-- is inserted or updated in work_quarantine (including direct SQL generation re-pointing G1 -> G2
-- and child-first deferred-FK inserts).
CREATE TRIGGER IF NOT EXISTS trg_fact_session_quarantine_gen_insert
AFTER INSERT ON fact_session
FOR EACH ROW
WHEN NEW.scope_id = 'work_quarantine'
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.updated_at_utc_ms, 'fact_session_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT DISTINCT te.source_generation_id, NEW.updated_at_utc_ms, 'fact_tool_event_quarantined_session'
    FROM fact_tool_event AS te
    WHERE te.session_sk = NEW.session_sk
      AND NOT EXISTS (
          SELECT 1 FROM ods_generation_quarantine WHERE generation_id = te.source_generation_id
      );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT DISTINCT se.source_generation_id, NEW.updated_at_utc_ms, 'fact_skill_exposure_quarantined_session'
    FROM fact_skill_exposure AS se
    WHERE se.session_sk = NEW.session_sk
      AND NOT EXISTS (
          SELECT 1 FROM ods_generation_quarantine WHERE generation_id = se.source_generation_id
      );
END;

-- Atomically revoke any active EvidenceBundle referencing a newly quarantined generation
-- (via source_session_sk or bundle_json rawPointers).
CREATE TRIGGER IF NOT EXISTS trg_ods_generation_quarantine_revoke_bundles
AFTER INSERT ON ods_generation_quarantine
FOR EACH ROW
BEGIN
    UPDATE dwd_evidence_bundle
    SET is_revoked = 1
    WHERE is_revoked = 0
      AND (
          (
              source_session_sk IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM fact_session AS s
                  WHERE s.session_sk = dwd_evidence_bundle.source_session_sk
                    AND s.source_generation_id = NEW.generation_id
              )
          )
          OR (
              source_session_sk IS NULL
              AND bundle_json IS NOT NULL
              AND json_type(bundle_json, '$.dossier.sessionKey') = 'object'
              AND EXISTS (
                  SELECT 1 FROM fact_session AS fs
                  WHERE fs.source_generation_id = NEW.generation_id
                    AND fs.device_id = json_extract(dwd_evidence_bundle.bundle_json, '$.dossier.sessionKey.deviceId')
                    AND fs.agent_host = json_extract(dwd_evidence_bundle.bundle_json, '$.dossier.sessionKey.agentHost')
                    AND fs.external_session_id = json_extract(dwd_evidence_bundle.bundle_json, '$.dossier.sessionKey.externalSessionId')
              )
          )
          OR (
              bundle_json IS NOT NULL
              AND (
                  (
                      json_type(bundle_json, '$.dossier.rawPointers') = 'array'
                      AND EXISTS (
                          SELECT 1
                          FROM json_each(
                              CASE
                                  WHEN json_type(dwd_evidence_bundle.bundle_json, '$.dossier.rawPointers') = 'array'
                                  THEN json_extract(dwd_evidence_bundle.bundle_json, '$.dossier.rawPointers')
                                  ELSE '[]'
                              END
                          ) AS je
                          WHERE je.type = 'object'
                            AND (
                                CASE
                                    WHEN je.type = 'object'
                                    THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                END
                            ) = CAST(NEW.generation_id AS TEXT)
                      )
                  )
                  OR (
                      json_type(bundle_json, '$.artifacts.rawPointers') = 'array'
                      AND EXISTS (
                          SELECT 1
                          FROM json_each(
                              CASE
                                  WHEN json_type(dwd_evidence_bundle.bundle_json, '$.artifacts.rawPointers') = 'array'
                                  THEN json_extract(dwd_evidence_bundle.bundle_json, '$.artifacts.rawPointers')
                                  ELSE '[]'
                              END
                          ) AS je
                          WHERE je.type = 'object'
                            AND (
                                CASE
                                    WHEN je.type = 'object'
                                    THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                END
                            ) = CAST(NEW.generation_id AS TEXT)
                      )
                  )
                  OR (
                      json_type(bundle_json, '$.rawPointers') = 'array'
                      AND EXISTS (
                          SELECT 1
                          FROM json_each(
                              CASE
                                  WHEN json_type(dwd_evidence_bundle.bundle_json, '$.rawPointers') = 'array'
                                  THEN json_extract(dwd_evidence_bundle.bundle_json, '$.rawPointers')
                                  ELSE '[]'
                              END
                          ) AS je
                          WHERE je.type = 'object'
                            AND (
                                CASE
                                    WHEN je.type = 'object'
                                    THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                END
                            ) = CAST(NEW.generation_id AS TEXT)
                      )
                  )
              )
          )
      );
END;

-- Atomically revoke existing complete/scorable bundles when fact_session.span_truncated transitions 0 -> 1.
CREATE TRIGGER IF NOT EXISTS trg_fact_session_truncated_revoke_bundles
AFTER UPDATE OF span_truncated ON fact_session
FOR EACH ROW
WHEN OLD.span_truncated = 0 AND NEW.span_truncated = 1
BEGIN
    UPDATE dwd_evidence_bundle
    SET is_revoked = 1
    WHERE is_revoked = 0
      AND (evidence_complete = 1 OR scorable = 1)
      AND (
          source_session_sk = NEW.session_sk
          OR (
              source_session_sk IS NULL
              AND bundle_json IS NOT NULL
              AND json_type(bundle_json, '$.dossier.sessionKey') = 'object'
              AND json_extract(bundle_json, '$.dossier.sessionKey.deviceId') = NEW.device_id
              AND json_extract(bundle_json, '$.dossier.sessionKey.agentHost') = NEW.agent_host
              AND json_extract(bundle_json, '$.dossier.sessionKey.externalSessionId') = NEW.external_session_id
          )
      );
END;

-- Atomically revoke BOTH source_session_sk and NULL-FK dossier.sessionKey bundles when a
-- session's source_generation_id moves to an ALREADY-quarantined generation.
CREATE TRIGGER IF NOT EXISTS trg_fact_session_move_to_quarantined_gen_revoke_bundles
AFTER UPDATE OF source_generation_id ON fact_session
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM ods_generation_quarantine
    WHERE generation_id = NEW.source_generation_id
)
BEGIN
    UPDATE dwd_evidence_bundle
    SET is_revoked = 1
    WHERE is_revoked = 0
      AND (
          source_session_sk = NEW.session_sk
          OR (
              source_session_sk IS NULL
              AND bundle_json IS NOT NULL
              AND json_type(bundle_json, '$.dossier.sessionKey') = 'object'
              AND json_extract(bundle_json, '$.dossier.sessionKey.deviceId') = NEW.device_id
              AND json_extract(bundle_json, '$.dossier.sessionKey.agentHost') = NEW.agent_host
              AND json_extract(bundle_json, '$.dossier.sessionKey.externalSessionId') = NEW.external_session_id
          )
      );
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_session_quarantine_gen_update
AFTER UPDATE ON fact_session
FOR EACH ROW
WHEN NEW.scope_id = 'work_quarantine' OR OLD.scope_id = 'work_quarantine'
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT OLD.source_generation_id, NEW.updated_at_utc_ms, 'fact_session_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = OLD.source_generation_id
    );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.updated_at_utc_ms, 'fact_session_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT DISTINCT te.source_generation_id, NEW.updated_at_utc_ms, 'fact_tool_event_quarantined_session'
    FROM fact_tool_event AS te
    WHERE te.session_sk = NEW.session_sk
      AND NOT EXISTS (
          SELECT 1 FROM ods_generation_quarantine WHERE generation_id = te.source_generation_id
      );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT DISTINCT se.source_generation_id, NEW.updated_at_utc_ms, 'fact_skill_exposure_quarantined_session'
    FROM fact_skill_exposure AS se
    WHERE se.session_sk = NEW.session_sk
      AND NOT EXISTS (
          SELECT 1 FROM ods_generation_quarantine WHERE generation_id = se.source_generation_id
      );
END;

CREATE INDEX IF NOT EXISTS idx_fact_session_source_ptr
    ON fact_session (source_generation_id, byte_offset_start, byte_offset_end);

-- 2. fact_tool_event (Grain: 1 tool/command invocation scoped to session_sk)
CREATE TABLE IF NOT EXISTS fact_tool_event (
    tool_event_sk        INTEGER PRIMARY KEY AUTOINCREMENT,
    session_sk           INTEGER NOT NULL,
    device_id            TEXT NOT NULL REFERENCES dim_device(device_id),
    agent_host           TEXT NOT NULL REFERENCES dim_agent_host(agent_host),
    tool_call_natural_id TEXT NOT NULL CHECK (length(trim(tool_call_natural_id)) > 0),
    occurred_at_utc_ms   INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms   INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst       TEXT NOT NULL
                         CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    tool_name            TEXT NOT NULL,
    command_category     TEXT,
    is_error             INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_error) = 'integer' AND is_error IN (0, 1)),
    is_retry_loop        INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_retry_loop) = 'integer' AND is_retry_loop IN (0, 1)),
    exit_code            INTEGER CHECK (exit_code IS NULL OR typeof(exit_code) = 'integer'),
    duration_ms          INTEGER CHECK (duration_ms IS NULL OR (typeof(duration_ms) = 'integer' AND duration_ms >= 0)),
    parent_call_id       TEXT,
    execution_scope      TEXT,
    target_artifact      TEXT,
    failure_category     TEXT,
    attribution_relation TEXT CHECK (
                              attribution_relation IS NULL
                              OR attribution_relation IN (
                                  'direct_execution', 'owned_chain', 'parent_child_task',
                                  'session_correlated_unconfirmed', 'dispatch_runtime_anomaly',
                                  'unattributed'
                              )
                          ),
    attributed_skill_slug TEXT,
    attribution_reason   TEXT,
    attribution_version  TEXT NOT NULL DEFAULT 'legacy_unknown',
    source_generation_id INTEGER NOT NULL REFERENCES ods_source_generation(generation_id),
    byte_offset_start    INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    excerpt_sha256       TEXT NOT NULL
                         CHECK (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*'),
    ingest_batch_id      TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    FOREIGN KEY (session_sk, device_id, agent_host)
        REFERENCES fact_session(session_sk, device_id, agent_host),
    UNIQUE (session_sk, tool_call_natural_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_tool_event_session
    ON fact_tool_event (session_sk, is_error, is_retry_loop, tool_name);

-- Generation ownership & source_kind backstop on fact_tool_event
CREATE TRIGGER IF NOT EXISTS trg_fact_tool_event_generation_insert
BEFORE INSERT ON fact_tool_event
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_tool_event.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_tool_event_generation_update
BEFORE UPDATE OF device_id, agent_host, source_generation_id ON fact_tool_event
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_tool_event.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

CREATE INDEX IF NOT EXISTS idx_fact_tool_event_date_tool
    ON fact_tool_event (event_date_cst, device_id, tool_name, is_error, is_retry_loop);
CREATE INDEX IF NOT EXISTS idx_fact_tool_event_attribution
    ON fact_tool_event (attribution_relation, attributed_skill_slug, event_date_cst);

-- Automatically persist source_generation_id in ods_generation_quarantine whenever a tool event
-- is associated with a quarantined parent session (INSERT or UPDATE).
CREATE TRIGGER IF NOT EXISTS trg_fact_tool_event_quarantine_gen_insert
AFTER INSERT ON fact_tool_event
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM fact_session AS s
    WHERE s.session_sk = NEW.session_sk AND s.scope_id = 'work_quarantine'
)
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.ingested_at_utc_ms, 'fact_tool_event_quarantined_session'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_tool_event_quarantine_gen_update
AFTER UPDATE ON fact_tool_event
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM fact_session AS s
    WHERE s.session_sk IN (OLD.session_sk, NEW.session_sk) AND s.scope_id = 'work_quarantine'
)
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT OLD.source_generation_id, NEW.ingested_at_utc_ms, 'fact_tool_event_quarantined_session'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = OLD.source_generation_id
    );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.ingested_at_utc_ms, 'fact_tool_event_quarantined_session'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
END;

-- 3. fact_skill_exposure (Grain: 1 Skill/Reference/Script load scoped to session_sk)
-- Allows unknown_historical version resolution without fabricating fake hashes.
CREATE TABLE IF NOT EXISTS fact_skill_exposure (
    skill_exposure_sk         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_sk                INTEGER NOT NULL,
    device_id                 TEXT NOT NULL REFERENCES dim_device(device_id),
    agent_host                TEXT NOT NULL REFERENCES dim_agent_host(agent_host),
    exposure_natural_id       TEXT NOT NULL CHECK (length(trim(exposure_natural_id)) > 0),
    skill_slug                TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier              TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                  TEXT NOT NULL CHECK (
                                  length(trim(scope_id)) > 0
                                  AND (
                                      (privacy_tier = 'public' AND scope_id = 'global_public')
                                      OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                  )
                                  AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                              ),
    skill_version_sk          INTEGER,
    version_resolution_status TEXT NOT NULL CHECK (version_resolution_status IN ('resolved', 'unknown_historical')),
    rule_id                   TEXT,
    model_harness_sk          INTEGER NOT NULL REFERENCES dim_model_harness(model_harness_sk),
    exposure_kind             TEXT NOT NULL CHECK (exposure_kind IN ('skill_md', 'reference', 'script')),
    exposure_evidence_kind    TEXT NOT NULL DEFAULT 'text_mention'
                              CHECK (exposure_evidence_kind IN ('text_mention', 'doc_read', 'skill_invocation', 'script_execution')),
    attribution_version       TEXT NOT NULL DEFAULT 'legacy_unknown',
    attribution_status        TEXT NOT NULL DEFAULT 'unknown'
                              CHECK (attribution_status IN ('verified', 'pending_verification', 'unverified', 'unknown')),
    attributable_error_count  INTEGER NOT NULL DEFAULT 0
                              CHECK (typeof(attributable_error_count) = 'integer' AND attributable_error_count >= 0),
    unconfirmed_error_count   INTEGER NOT NULL DEFAULT 0
                              CHECK (typeof(unconfirmed_error_count) = 'integer' AND unconfirmed_error_count >= 0),
    artifact_rel_path         TEXT,
    occurred_at_utc_ms        INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms        INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst            TEXT NOT NULL
                              CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    -- Legacy-compatible only; new attribution uses attributable/unconfirmed counters.
    post_exposure_errors      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(post_exposure_errors) = 'integer' AND post_exposure_errors >= 0),
    edit_churn_lines          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(edit_churn_lines) = 'integer' AND edit_churn_lines >= 0),
    exposure_tokens           INTEGER NOT NULL DEFAULT 0 CHECK (typeof(exposure_tokens) = 'integer' AND exposure_tokens >= 0),
    source_generation_id      INTEGER NOT NULL REFERENCES ods_source_generation(generation_id),
    byte_offset_start         INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end           INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    excerpt_sha256            TEXT NOT NULL
                              CHECK (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*'),
    ingest_batch_id           TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (
        (version_resolution_status = 'resolved' AND skill_version_sk IS NOT NULL)
        OR (version_resolution_status = 'unknown_historical' AND skill_version_sk IS NULL)
    ),
    FOREIGN KEY (session_sk, privacy_tier, scope_id)
        REFERENCES fact_session(session_sk, privacy_tier, scope_id)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (session_sk, device_id, agent_host, model_harness_sk)
        REFERENCES fact_session(session_sk, device_id, agent_host, model_harness_sk)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    FOREIGN KEY (rule_id, privacy_tier, scope_id)
        REFERENCES dim_rule(rule_id, privacy_tier, scope_id),
    UNIQUE (session_sk, exposure_natural_id),
    UNIQUE (skill_exposure_sk, privacy_tier, scope_id)
);

-- Immediate (non-deferrable) guard preventing cross-tier session binding on INSERT even under defer_foreign_keys
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_session_scope_insert
BEFORE INSERT ON fact_skill_exposure
FOR EACH ROW
WHEN NOT EXISTS (
         SELECT 1
         FROM fact_session AS s
         WHERE s.session_sk = NEW.session_sk
           AND s.privacy_tier = NEW.privacy_tier
           AND s.scope_id = NEW.scope_id
     )
BEGIN
    SELECT RAISE(ABORT, 'fact_skill_exposure INSERT violated immediate session scope invariant');
END;

-- Generation ownership & source_kind backstop on fact_skill_exposure
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_generation_insert
BEFORE INSERT ON fact_skill_exposure
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_skill_exposure.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_generation_update
BEFORE UPDATE OF device_id, agent_host, source_generation_id ON fact_skill_exposure
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind NOT IN ('falcon_jev', 'info_flow_event')
      AND (g.agent_host IS NULL OR g.agent_host = NEW.agent_host)
      AND (
          (NEW.agent_host = 'pi' AND g.source_kind = 'pi_session')
          OR (NEW.agent_host = 'cindy' AND g.source_kind = 'cindy_session')
          OR (NEW.agent_host = 'copilot_cli' AND g.source_kind = 'copilot_cli_session')
          OR (NEW.agent_host = 'claude_code' AND g.source_kind = 'claude_code_session')
          OR (NEW.agent_host = 'codex' AND g.source_kind = 'codex_session')
          OR (
              NEW.agent_host NOT IN ('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')
              AND g.source_kind NOT IN (
                  'pi_session', 'cindy_session', 'copilot_cli_session',
                  'claude_code_session', 'codex_session'
              )
          )
      )
)
BEGIN
    SELECT RAISE(ABORT, 'fact_skill_exposure.source_generation_id must reference a compatible session/collector generation on the same device_id and agent_host');
END;

-- Immediate (non-deferrable) guard preventing cross-tier session re-pointing or reclassification even under defer_foreign_keys
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_session_scope_immediate
BEFORE UPDATE OF session_sk, privacy_tier, scope_id ON fact_skill_exposure
FOR EACH ROW
WHEN NOT EXISTS (
         SELECT 1
         FROM fact_session AS s
         WHERE s.session_sk = NEW.session_sk
           AND s.privacy_tier = NEW.privacy_tier
           AND s.scope_id = NEW.scope_id
     )
  OR EXISTS (
         SELECT 1
         FROM fact_outcome_verification_exposure AS ve
         WHERE ve.skill_exposure_sk = OLD.skill_exposure_sk
           AND (ve.privacy_tier != NEW.privacy_tier OR ve.scope_id != NEW.scope_id)
     )
BEGIN
    SELECT RAISE(ABORT, 'fact_skill_exposure update violated immediate session or verification-outcome scope invariant');
END;

-- Immediate (non-deferrable) guard blocking surrogate PK mutation including SQLite rowid/_rowid_/oid aliases
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_pk_immutable
BEFORE UPDATE ON fact_skill_exposure
FOR EACH ROW
WHEN NEW.skill_exposure_sk IS NOT OLD.skill_exposure_sk
BEGIN
    SELECT RAISE(ABORT, 'fact_skill_exposure.skill_exposure_sk is immutable');
END;

-- Immediate (non-deferrable) guard blocking DELETE or INSERT OR REPLACE on an exposure linked to verification outcomes
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_no_delete_verified
BEFORE DELETE ON fact_skill_exposure
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM fact_outcome_verification_exposure WHERE skill_exposure_sk = OLD.skill_exposure_sk
)
BEGIN
    SELECT RAISE(ABORT, 'cannot delete or replace fact_skill_exposure while linked to fact_outcome_verification_exposure');
END;

CREATE INDEX IF NOT EXISTS idx_fact_skill_exposure_dws_cover
    ON fact_skill_exposure (event_date_cst, device_id, skill_version_sk, model_harness_sk, privacy_tier, scope_id, exposure_kind);

CREATE INDEX IF NOT EXISTS idx_fact_skill_exposure_skill_scope_date
    ON fact_skill_exposure (skill_slug, privacy_tier, scope_id, event_date_cst);

CREATE INDEX IF NOT EXISTS idx_fact_skill_exposure_rule_date
    ON fact_skill_exposure (rule_id, event_date_cst);

CREATE INDEX IF NOT EXISTS idx_fact_skill_exposure_session_ver
    ON fact_skill_exposure (skill_version_sk, version_resolution_status, session_sk);

-- Automatically persist source_generation_id in ods_generation_quarantine whenever a skill exposure
-- is quarantined or associated with a quarantined parent session (INSERT or UPDATE).
CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_quarantine_gen_insert
AFTER INSERT ON fact_skill_exposure
FOR EACH ROW
WHEN NEW.scope_id = 'work_quarantine'
  OR EXISTS (
      SELECT 1 FROM fact_session AS s
      WHERE s.session_sk = NEW.session_sk AND s.scope_id = 'work_quarantine'
  )
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.ingested_at_utc_ms, 'fact_skill_exposure_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_skill_exposure_quarantine_gen_update
AFTER UPDATE ON fact_skill_exposure
FOR EACH ROW
WHEN NEW.scope_id = 'work_quarantine'
  OR OLD.scope_id = 'work_quarantine'
  OR EXISTS (
      SELECT 1 FROM fact_session AS s
      WHERE s.session_sk IN (OLD.session_sk, NEW.session_sk) AND s.scope_id = 'work_quarantine'
  )
BEGIN
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT OLD.source_generation_id, NEW.ingested_at_utc_ms, 'fact_skill_exposure_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = OLD.source_generation_id
    );
    INSERT OR IGNORE INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason)
    SELECT NEW.source_generation_id, NEW.ingested_at_utc_ms, 'fact_skill_exposure_quarantined'
    WHERE NOT EXISTS (
        SELECT 1 FROM ods_generation_quarantine WHERE generation_id = NEW.source_generation_id
    );
END;

-- 4. fact_info_flow_event (Grain: 1 information-flow / automation patrol anomaly)
CREATE TABLE IF NOT EXISTS fact_info_flow_event (
    info_flow_event_sk    INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id             TEXT NOT NULL REFERENCES dim_device(device_id),
    channel_name          TEXT NOT NULL
                          CHECK (channel_name IN ('email_digest', 'teams', 'pr_review', 'daily_brief', 'issue_sync', 'other')),
    flow_event_natural_id TEXT NOT NULL CHECK (length(trim(flow_event_natural_id)) > 0),
    anomaly_kind          TEXT NOT NULL
                          CHECK (anomaly_kind IN (
                              'missed_reply', 'duplicate_push', 'summary_mismatch',
                             'ring5_escape', 'routing_miss', 'stale_feed',
                             'authorization_overrun', 'review_fail_storm', 'goal_reopen_after_done',
                             'simple_request_missing_intent', 'ci_startup_failure', 'full_review_fallback'
                          )),
    severity              TEXT NOT NULL CHECK (severity IN ('p0', 'p1', 'p2', 'info')),
    privacy_tier          TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id              TEXT NOT NULL CHECK (
                              length(trim(scope_id)) > 0
                              AND (
                                  (privacy_tier = 'public' AND scope_id = 'global_public')
                                  OR (privacy_tier != 'public' AND scope_id != 'global_public')
                              )
                              AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                          ),
    skill_version_sk      INTEGER,
    rule_id               TEXT,
    occurred_at_utc_ms    INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms    INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst        TEXT NOT NULL
                          CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    evidence_bundle_id    TEXT,
    source_generation_id  INTEGER REFERENCES ods_source_generation(generation_id),
    byte_offset_start     INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end       INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    excerpt_sha256        TEXT
                          CHECK (excerpt_sha256 IS NULL OR (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*')),
    ingest_batch_id       TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (source_generation_id IS NULL OR excerpt_sha256 IS NOT NULL),
    FOREIGN KEY (skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    FOREIGN KEY (rule_id, privacy_tier, scope_id)
        REFERENCES dim_rule(rule_id, privacy_tier, scope_id),
    FOREIGN KEY (evidence_bundle_id, privacy_tier, scope_id)
        REFERENCES dwd_evidence_bundle(evidence_bundle_id, privacy_tier, scope_id),
    UNIQUE (device_id, channel_name, flow_event_natural_id)
);

-- Enforce that whenever fact_info_flow_event.source_generation_id IS NOT NULL,
-- it references an ods_source_generation row with matching device_id and source_kind = 'info_flow_event'.
CREATE TRIGGER IF NOT EXISTS trg_fact_info_flow_event_generation_insert
BEFORE INSERT ON fact_info_flow_event
FOR EACH ROW
WHEN NEW.source_generation_id IS NOT NULL
 AND NOT EXISTS (
     SELECT 1
     FROM ods_source_generation AS g
     WHERE g.generation_id = NEW.source_generation_id
       AND g.device_id = NEW.device_id
       AND g.source_kind = 'info_flow_event'
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_info_flow_event.source_generation_id must reference an info_flow_event generation on the same device_id');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_info_flow_event_generation_update
BEFORE UPDATE OF device_id, source_generation_id ON fact_info_flow_event
FOR EACH ROW
WHEN NEW.source_generation_id IS NOT NULL
 AND NOT EXISTS (
     SELECT 1
     FROM ods_source_generation AS g
     WHERE g.generation_id = NEW.source_generation_id
       AND g.device_id = NEW.device_id
       AND g.source_kind = 'info_flow_event'
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_info_flow_event.source_generation_id must reference an info_flow_event generation on the same device_id');
END;

CREATE INDEX IF NOT EXISTS idx_fact_info_flow_date_channel
    ON fact_info_flow_event (event_date_cst, channel_name, anomaly_kind, severity, privacy_tier, scope_id);

CREATE INDEX IF NOT EXISTS idx_fact_info_flow_rule_date
    ON fact_info_flow_event (rule_id, event_date_cst);

-- 5. fact_scorer_judgement (Grain: 1 scorer.md judge evaluation; anti-unbacked-score)
CREATE TABLE IF NOT EXISTS fact_scorer_judgement (
    scorer_judgement_sk    INTEGER PRIMARY KEY AUTOINCREMENT,
    judgement_natural_id   TEXT NOT NULL CHECK (length(trim(judgement_natural_id)) > 0),
    scorer_slug            TEXT NOT NULL CHECK (length(trim(scorer_slug)) > 0),
    skill_slug             TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier           TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id               TEXT NOT NULL CHECK (
                               length(trim(scope_id)) > 0
                               AND (
                                   (privacy_tier = 'public' AND scope_id = 'global_public')
                                   OR (privacy_tier != 'public' AND scope_id != 'global_public')
                               )
                               AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                           ),
    skill_version_sk       INTEGER,
    session_sk             INTEGER,
    device_id              TEXT NOT NULL REFERENCES dim_device(device_id),
    judge_model_harness_sk INTEGER NOT NULL REFERENCES dim_model_harness(model_harness_sk),
    judge_tier             TEXT NOT NULL DEFAULT 'L2_llm'
                           CHECK (judge_tier IN ('L1_deterministic', 'L15_jev', 'L2_llm')),
    verdict                TEXT NOT NULL CHECK (verdict IN ('scored', 'incomplete_evidence', 'error')),
    label                  TEXT NOT NULL,
    score                  REAL,
    passed                 INTEGER CHECK (passed IS NULL OR (typeof(passed) = 'integer' AND passed IN (0, 1))),
    evidence_complete      INTEGER NOT NULL CHECK (typeof(evidence_complete) = 'integer' AND evidence_complete IN (0, 1)),
    evidence_bundle_id     TEXT NOT NULL REFERENCES dwd_evidence_bundle(evidence_bundle_id)
                           CHECK (length(trim(evidence_bundle_id)) > 0),
    jev_request_id         TEXT CHECK (jev_request_id IS NULL OR length(trim(jev_request_id)) > 0),
    jev_fingerprint_sha256 TEXT CHECK (jev_fingerprint_sha256 IS NULL OR (length(jev_fingerprint_sha256) = 64 AND jev_fingerprint_sha256 NOT GLOB '*[^0-9a-f]*')),
    jev_confidence         REAL CHECK (jev_confidence IS NULL OR (jev_confidence >= 0.0 AND jev_confidence <= 1.0)),
    jev_margin             REAL CHECK (jev_margin IS NULL OR (jev_margin >= 0.0 AND jev_margin <= 1.0)),
    jev_band               TEXT CHECK (jev_band IS NULL OR jev_band IN ('high_confidence', 'grey_zone', 'low_confidence')),
    owner_review_status    TEXT NOT NULL DEFAULT 'unreviewed'
                           CHECK (owner_review_status IN ('unreviewed', 'confirmed', 'overridden', 'dismissed')),
    owner_override_label   TEXT CHECK (owner_override_label IS NULL OR length(trim(owner_override_label)) > 0),
    owner_agreed           INTEGER CHECK (owner_agreed IS NULL OR (typeof(owner_agreed) = 'integer' AND owner_agreed IN (0, 1))),
    owner_reviewed_at_utc_ms INTEGER CHECK (owner_reviewed_at_utc_ms IS NULL OR (typeof(owner_reviewed_at_utc_ms) = 'integer' AND owner_reviewed_at_utc_ms >= occurred_at_utc_ms)),
    latency_ms             INTEGER NOT NULL DEFAULT 0 CHECK (typeof(latency_ms) = 'integer' AND latency_ms >= 0),
    cost_usd               REAL NOT NULL DEFAULT 0.0 CHECK (cost_usd >= 0.0),
    token_count            INTEGER NOT NULL DEFAULT 0 CHECK (typeof(token_count) = 'integer' AND token_count >= 0),
    occurred_at_utc_ms     INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms     INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst         TEXT NOT NULL
                           CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    source_generation_id   INTEGER REFERENCES ods_source_generation(generation_id),
    byte_offset_start      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end        INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    excerpt_sha256         TEXT
                           CHECK (excerpt_sha256 IS NULL OR (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*')),
    ingest_batch_id        TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    is_revoked             INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_revoked) = 'integer' AND is_revoked IN (0, 1)),
    CHECK (
        (verdict = 'scored' AND evidence_complete = 1 AND score IS NOT NULL AND score >= 0.0 AND score <= 1.0 AND passed IS NOT NULL AND passed IN (0, 1))
        OR (verdict = 'incomplete_evidence' AND evidence_complete = 0 AND score IS NULL AND passed IS NULL)
        OR (verdict = 'error' AND evidence_complete IN (0, 1) AND score IS NULL AND passed IS NULL)
    ),
    CHECK (judge_tier != 'L15_jev' OR (jev_request_id IS NOT NULL AND jev_band IS NOT NULL)),
    CHECK (
        (owner_review_status = 'unreviewed' AND owner_override_label IS NULL AND owner_agreed IS NULL AND owner_reviewed_at_utc_ms IS NULL)
        OR (owner_review_status = 'confirmed' AND owner_agreed IS 1 AND owner_reviewed_at_utc_ms IS NOT NULL)
        OR (owner_review_status = 'overridden' AND owner_override_label IS NOT NULL AND owner_agreed IS 0 AND owner_reviewed_at_utc_ms IS NOT NULL)
        OR (owner_review_status = 'dismissed' AND owner_reviewed_at_utc_ms IS NOT NULL)
    ),
    CHECK (source_generation_id IS NULL OR excerpt_sha256 IS NOT NULL),
    FOREIGN KEY (session_sk, privacy_tier, scope_id)
        REFERENCES fact_session(session_sk, privacy_tier, scope_id),
    FOREIGN KEY (skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    UNIQUE (scorer_slug, judgement_natural_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_scorer_date_slice
    ON fact_scorer_judgement (event_date_cst, scorer_slug, skill_slug, privacy_tier, scope_id, verdict, label);

CREATE INDEX IF NOT EXISTS idx_fact_scorer_evidence
    ON fact_scorer_judgement (evidence_bundle_id);

CREATE INDEX IF NOT EXISTS idx_fact_scorer_jev_grey_zone
    ON fact_scorer_judgement (jev_band, owner_review_status, jev_fingerprint_sha256, privacy_tier, scope_id);

-- Immediate (non-deferrable) session scope check for fact_scorer_judgement INSERT/UPDATE
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_session_scope_insert
BEFORE INSERT ON fact_scorer_judgement
FOR EACH ROW
WHEN NEW.session_sk IS NOT NULL
 AND NOT EXISTS (
     SELECT 1 FROM fact_session AS s
     WHERE s.session_sk = NEW.session_sk
       AND s.privacy_tier = NEW.privacy_tier
       AND s.scope_id = NEW.scope_id
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement.session_sk must match (privacy_tier, scope_id)');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_session_scope_update
BEFORE UPDATE OF session_sk, privacy_tier, scope_id ON fact_scorer_judgement
FOR EACH ROW
WHEN NEW.session_sk IS NOT NULL
 AND NOT EXISTS (
     SELECT 1 FROM fact_session AS s
     WHERE s.session_sk = NEW.session_sk
       AND s.privacy_tier = NEW.privacy_tier
       AND s.scope_id = NEW.scope_id
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement.session_sk must match (privacy_tier, scope_id)');
END;

-- Enforce promoted EvidenceBundle scope match, completeness/scorability, and live generation availability before scoring (INSERT)
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_bundle_insert
BEFORE INSERT ON fact_scorer_judgement
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement requires a matching-scope promoted dwd_evidence_bundle (and zero_pii_verified=1, evidence_complete=1, scorable=1 for verdict=scored)')
    WHERE NOT EXISTS (
        SELECT 1
        FROM dwd_evidence_bundle AS b
        WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
          AND b.privacy_tier = NEW.privacy_tier
          AND b.scope_id = NEW.scope_id
          AND b.is_revoked = 0
          AND (
              NEW.verdict != 'scored'
              OR (b.zero_pii_verified = 1 AND b.evidence_complete = 1 AND b.scorable = 1)
          )
    );
    SELECT RAISE(ABORT, 'fact_scorer_judgement cannot score bundle with retired/purged/absent source generation')
    WHERE NEW.verdict = 'scored'
      AND (
          (
              NEW.source_generation_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM ods_source_generation AS g
                  WHERE g.generation_id = NEW.source_generation_id
                    AND g.retention_status = 'available'
              )
          )
          OR (
              NEW.session_sk IS NOT NULL
              AND (
                  SELECT g.retention_status
                  FROM fact_session AS fs
                  INNER JOIN ods_source_generation AS g
                      ON g.generation_id = fs.source_generation_id
                  WHERE fs.session_sk = NEW.session_sk
              ) IS NOT 'available'
          )
          OR (
              (SELECT b.source_session_sk FROM dwd_evidence_bundle AS b WHERE b.evidence_bundle_id = NEW.evidence_bundle_id) IS NOT NULL
              AND (
                  SELECT g.retention_status
                  FROM dwd_evidence_bundle AS b
                  INNER JOIN fact_session AS fs
                      ON fs.session_sk = b.source_session_sk
                  INNER JOIN ods_source_generation AS g
                      ON g.generation_id = fs.source_generation_id
                  WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
              ) IS NOT 'available'
          )
          OR EXISTS (
              SELECT 1
              FROM dwd_evidence_bundle AS b
              WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
                AND b.bundle_json IS NOT NULL
                AND (
                    (
                        json_type(b.bundle_json, '$.dossier.rawPointers') = 'array'
                        AND EXISTS (
                            SELECT 1
                            FROM json_each(
                                CASE
                                    WHEN json_type(b.bundle_json, '$.dossier.rawPointers') = 'array'
                                    THEN json_extract(b.bundle_json, '$.dossier.rawPointers')
                                    ELSE '[]'
                                END
                            ) AS je
                            WHERE je.type = 'object'
                              AND (
                                  EXISTS (
                                      SELECT 1
                                      FROM ods_source_generation AS g
                                      WHERE CAST(g.generation_id AS TEXT) = (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                          END
                                      )
                                        AND g.retention_status != 'available'
                                  )
                                  OR (
                                      (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN json_extract(je.value, '$.pointerUri')
                                          END
                                      ) LIKE 'rsi-source://%'
                                      AND NOT EXISTS (
                                          SELECT 1
                                          FROM ods_source_generation AS g
                                          WHERE CAST(g.generation_id AS TEXT) = (
                                              CASE
                                                  WHEN je.type = 'object'
                                                  THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                              END
                                          )
                                            AND g.retention_status = 'available'
                                      )
                                  )
                              )
                        )
                    )
                    OR (
                        json_type(b.bundle_json, '$.artifacts.rawPointers') = 'array'
                        AND EXISTS (
                            SELECT 1
                            FROM json_each(
                                CASE
                                    WHEN json_type(b.bundle_json, '$.artifacts.rawPointers') = 'array'
                                    THEN json_extract(b.bundle_json, '$.artifacts.rawPointers')
                                    ELSE '[]'
                                END
                            ) AS je
                            WHERE je.type = 'object'
                              AND (
                                  EXISTS (
                                      SELECT 1
                                      FROM ods_source_generation AS g
                                      WHERE CAST(g.generation_id AS TEXT) = (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                          END
                                      )
                                        AND g.retention_status != 'available'
                                  )
                                  OR (
                                      (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN json_extract(je.value, '$.pointerUri')
                                          END
                                      ) LIKE 'rsi-source://%'
                                      AND NOT EXISTS (
                                          SELECT 1
                                          FROM ods_source_generation AS g
                                          WHERE CAST(g.generation_id AS TEXT) = (
                                              CASE
                                                  WHEN je.type = 'object'
                                                  THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                              END
                                          )
                                            AND g.retention_status = 'available'
                                      )
                                  )
                              )
                        )
                    )
                )
          )
      );
END;

-- Enforce promoted EvidenceBundle scope match, completeness/scorability, and live generation availability before scoring (UPDATE)
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_bundle_update
BEFORE UPDATE OF evidence_bundle_id, verdict, privacy_tier, scope_id, session_sk, source_generation_id ON fact_scorer_judgement
FOR EACH ROW
WHEN NEW.is_revoked = 0
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement requires a matching-scope promoted dwd_evidence_bundle (and zero_pii_verified=1, evidence_complete=1, scorable=1 for verdict=scored)')
    WHERE NOT EXISTS (
        SELECT 1
        FROM dwd_evidence_bundle AS b
        WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
          AND b.privacy_tier = NEW.privacy_tier
          AND b.scope_id = NEW.scope_id
          AND b.is_revoked = 0
          AND (
              NEW.verdict != 'scored'
              OR (b.zero_pii_verified = 1 AND b.evidence_complete = 1 AND b.scorable = 1)
          )
    );
    SELECT RAISE(ABORT, 'fact_scorer_judgement cannot score bundle with retired/purged/absent source generation')
    WHERE NEW.verdict = 'scored'
      AND (
          (
              NEW.source_generation_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM ods_source_generation AS g
                  WHERE g.generation_id = NEW.source_generation_id
                    AND g.retention_status = 'available'
              )
          )
          OR (
              NEW.session_sk IS NOT NULL
              AND (
                  SELECT g.retention_status
                  FROM fact_session AS fs
                  INNER JOIN ods_source_generation AS g
                      ON g.generation_id = fs.source_generation_id
                  WHERE fs.session_sk = NEW.session_sk
              ) IS NOT 'available'
          )
          OR (
              (SELECT b.source_session_sk FROM dwd_evidence_bundle AS b WHERE b.evidence_bundle_id = NEW.evidence_bundle_id) IS NOT NULL
              AND (
                  SELECT g.retention_status
                  FROM dwd_evidence_bundle AS b
                  INNER JOIN fact_session AS fs
                      ON fs.session_sk = b.source_session_sk
                  INNER JOIN ods_source_generation AS g
                      ON g.generation_id = fs.source_generation_id
                  WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
              ) IS NOT 'available'
          )
          OR EXISTS (
              SELECT 1
              FROM dwd_evidence_bundle AS b
              WHERE b.evidence_bundle_id = NEW.evidence_bundle_id
                AND b.bundle_json IS NOT NULL
                AND (
                    (
                        json_type(b.bundle_json, '$.dossier.rawPointers') = 'array'
                        AND EXISTS (
                            SELECT 1
                            FROM json_each(
                                CASE
                                    WHEN json_type(b.bundle_json, '$.dossier.rawPointers') = 'array'
                                    THEN json_extract(b.bundle_json, '$.dossier.rawPointers')
                                    ELSE '[]'
                                END
                            ) AS je
                            WHERE je.type = 'object'
                              AND (
                                  EXISTS (
                                      SELECT 1
                                      FROM ods_source_generation AS g
                                      WHERE CAST(g.generation_id AS TEXT) = (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                          END
                                      )
                                        AND g.retention_status != 'available'
                                  )
                                  OR (
                                      (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN json_extract(je.value, '$.pointerUri')
                                          END
                                      ) LIKE 'rsi-source://%'
                                      AND NOT EXISTS (
                                          SELECT 1
                                          FROM ods_source_generation AS g
                                          WHERE CAST(g.generation_id AS TEXT) = (
                                              CASE
                                                  WHEN je.type = 'object'
                                                  THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                              END
                                          )
                                            AND g.retention_status = 'available'
                                      )
                                  )
                              )
                        )
                    )
                    OR (
                        json_type(b.bundle_json, '$.artifacts.rawPointers') = 'array'
                        AND EXISTS (
                            SELECT 1
                            FROM json_each(
                                CASE
                                    WHEN json_type(b.bundle_json, '$.artifacts.rawPointers') = 'array'
                                    THEN json_extract(b.bundle_json, '$.artifacts.rawPointers')
                                    ELSE '[]'
                                END
                            ) AS je
                            WHERE je.type = 'object'
                              AND (
                                  EXISTS (
                                      SELECT 1
                                      FROM ods_source_generation AS g
                                      WHERE CAST(g.generation_id AS TEXT) = (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                          END
                                      )
                                        AND g.retention_status != 'available'
                                  )
                                  OR (
                                      (
                                          CASE
                                              WHEN je.type = 'object'
                                              THEN json_extract(je.value, '$.pointerUri')
                                          END
                                      ) LIKE 'rsi-source://%'
                                      AND NOT EXISTS (
                                          SELECT 1
                                          FROM ods_source_generation AS g
                                          WHERE CAST(g.generation_id AS TEXT) = (
                                              CASE
                                                  WHEN je.type = 'object'
                                                  THEN CAST(json_extract(je.value, '$.sourceGenerationId') AS TEXT)
                                              END
                                          )
                                            AND g.retention_status = 'available'
                                      )
                                  )
                              )
                        )
                    )
                )
          )
      );
END;

-- Enforce session_sk <-> dwd_evidence_bundle.source_session_sk match (INSERT)
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_bundle_session_insert
BEFORE INSERT ON fact_scorer_judgement
FOR EACH ROW
WHEN NEW.session_sk IS NOT NULL
 AND (SELECT source_session_sk FROM dwd_evidence_bundle WHERE evidence_bundle_id = NEW.evidence_bundle_id) IS NOT NEW.session_sk
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement session_sk must match dwd_evidence_bundle.source_session_sk');
END;

-- Enforce session_sk <-> dwd_evidence_bundle.source_session_sk match (UPDATE)
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_bundle_session_update
BEFORE UPDATE OF evidence_bundle_id, session_sk ON fact_scorer_judgement
FOR EACH ROW
WHEN NEW.session_sk IS NOT NULL
 AND (SELECT source_session_sk FROM dwd_evidence_bundle WHERE evidence_bundle_id = NEW.evidence_bundle_id) IS NOT NEW.session_sk
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement session_sk must match dwd_evidence_bundle.source_session_sk');
END;

-- Immutable append-only scorer judgements: permits ONLY one-way quarantine revocation
-- (OLD.is_revoked = 0 -> NEW.is_revoked = 1, NEW.session_sk IS NULL, all other columns identical)
CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_immutable_update
BEFORE UPDATE ON fact_scorer_judgement
FOR EACH ROW
WHEN NOT (
    OLD.is_revoked = 0
    AND NEW.is_revoked = 1
    AND NEW.session_sk IS NULL
    AND NEW.scorer_judgement_sk IS OLD.scorer_judgement_sk
    AND NEW.judgement_natural_id IS OLD.judgement_natural_id
    AND NEW.scorer_slug IS OLD.scorer_slug
    AND NEW.skill_slug IS OLD.skill_slug
    AND NEW.privacy_tier IS OLD.privacy_tier
    AND NEW.scope_id IS OLD.scope_id
    AND NEW.skill_version_sk IS OLD.skill_version_sk
    AND NEW.device_id IS OLD.device_id
    AND NEW.judge_model_harness_sk IS OLD.judge_model_harness_sk
    AND NEW.judge_tier IS OLD.judge_tier
    AND NEW.verdict IS OLD.verdict
    AND NEW.label IS OLD.label
    AND NEW.score IS OLD.score
    AND NEW.passed IS OLD.passed
    AND NEW.evidence_complete IS OLD.evidence_complete
    AND NEW.evidence_bundle_id IS OLD.evidence_bundle_id
    AND NEW.jev_request_id IS OLD.jev_request_id
    AND NEW.jev_fingerprint_sha256 IS OLD.jev_fingerprint_sha256
    AND NEW.jev_confidence IS OLD.jev_confidence
    AND NEW.jev_margin IS OLD.jev_margin
    AND NEW.jev_band IS OLD.jev_band
    AND NEW.owner_review_status IS OLD.owner_review_status
    AND NEW.owner_override_label IS OLD.owner_override_label
    AND NEW.owner_agreed IS OLD.owner_agreed
    AND NEW.owner_reviewed_at_utc_ms IS OLD.owner_reviewed_at_utc_ms
    AND NEW.latency_ms IS OLD.latency_ms
    AND NEW.cost_usd IS OLD.cost_usd
    AND NEW.token_count IS OLD.token_count
    AND NEW.occurred_at_utc_ms IS OLD.occurred_at_utc_ms
    AND NEW.ingested_at_utc_ms IS OLD.ingested_at_utc_ms
    AND NEW.event_date_cst IS OLD.event_date_cst
    AND NEW.source_generation_id IS OLD.source_generation_id
    AND NEW.byte_offset_start IS OLD.byte_offset_start
    AND NEW.byte_offset_end IS OLD.byte_offset_end
    AND NEW.excerpt_sha256 IS OLD.excerpt_sha256
    AND NEW.ingest_batch_id IS OLD.ingest_batch_id
)
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement rows are immutable except one-way quarantine revocation');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_scorer_judgement_no_delete
BEFORE DELETE ON fact_scorer_judgement
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_scorer_judgement is append-only and cannot be deleted');
END;

-- 6. fact_benchmark_trial (Grain: 1 multi-repo Ref-Set SHA-locked benchmark trial)
CREATE TABLE IF NOT EXISTS fact_benchmark_trial (
    benchmark_trial_sk           INTEGER PRIMARY KEY AUTOINCREMENT,
    trial_natural_id             TEXT NOT NULL CHECK (length(trim(trial_natural_id)) > 0),
    suite_slug                   TEXT NOT NULL CHECK (length(trim(suite_slug)) > 0),
    task_slug                    TEXT NOT NULL CHECK (length(trim(task_slug)) > 0),
    config_name                  TEXT NOT NULL CHECK (length(trim(config_name)) > 0),
    starting_repo_refs_json      TEXT NOT NULL CHECK (
                                     json_valid(starting_repo_refs_json) = 1
                                     AND json_type(starting_repo_refs_json) = 'array'
                                     AND json_array_length(starting_repo_refs_json) >= 1
                                 ),
    repo_refs_fingerprint_sha256 TEXT NOT NULL
                                 CHECK (length(repo_refs_fingerprint_sha256) = 64 AND repo_refs_fingerprint_sha256 NOT GLOB '*[^0-9a-f]*'),
    primary_commit_sha           TEXT NOT NULL
                                 CHECK (length(primary_commit_sha) = 40 AND primary_commit_sha NOT GLOB '*[^0-9a-f]*'),
    device_id                    TEXT NOT NULL REFERENCES dim_device(device_id),
    repo_id                      TEXT REFERENCES dim_repo(repo_id),
    privacy_tier                 TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                     TEXT NOT NULL CHECK (
                                     length(trim(scope_id)) > 0
                                     AND (
                                         (privacy_tier = 'public' AND scope_id = 'global_public')
                                         OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                     )
                                     AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                                 ),
    model_harness_sk             INTEGER NOT NULL REFERENCES dim_model_harness(model_harness_sk),
    skill_version_sk             INTEGER,
    passed                       INTEGER NOT NULL CHECK (typeof(passed) = 'integer' AND passed IN (0, 1)),
    score                        REAL NOT NULL CHECK (score >= 0.0 AND score <= 1.0),
    cost_usd                     REAL NOT NULL DEFAULT 0.0 CHECK (cost_usd >= 0.0),
    duration_ms                  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(duration_ms) = 'integer' AND duration_ms >= 0),
    occurred_at_utc_ms           INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms           INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst               TEXT NOT NULL
                                 CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    evidence_bundle_id           TEXT REFERENCES dwd_evidence_bundle(evidence_bundle_id),
    source_generation_id         INTEGER REFERENCES ods_source_generation(generation_id),
    byte_offset_start            INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_start) = 'integer' AND byte_offset_start >= 0),
    byte_offset_end              INTEGER NOT NULL DEFAULT 0 CHECK (typeof(byte_offset_end) = 'integer' AND byte_offset_end >= byte_offset_start),
    excerpt_sha256               TEXT
                                 CHECK (excerpt_sha256 IS NULL OR (length(excerpt_sha256) = 64 AND excerpt_sha256 NOT GLOB '*[^0-9a-f]*')),
    ingest_batch_id              TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (source_generation_id IS NULL OR excerpt_sha256 IS NOT NULL),
    FOREIGN KEY (skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    UNIQUE (suite_slug, task_slug, config_name, repo_refs_fingerprint_sha256, trial_natural_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_benchmark_suite_refs
    ON fact_benchmark_trial (suite_slug, task_slug, repo_refs_fingerprint_sha256, config_name, passed);

CREATE INDEX IF NOT EXISTS idx_fact_benchmark_date_harness
    ON fact_benchmark_trial (event_date_cst, suite_slug, model_harness_sk);

-- 7. fact_evolution_outcome (Current Projection Snapshot of Dual-Axis OutcomeLedger)
-- 100% aligned with rsi-outcome-ledger.schema.json (8 evaluation_state x 7 deployment_state)
CREATE TABLE IF NOT EXISTS fact_evolution_outcome (
    outcome_id                TEXT PRIMARY KEY CHECK (length(trim(outcome_id)) > 0),
    candidate_id              TEXT NOT NULL UNIQUE CHECK (length(trim(candidate_id)) > 0),
    origin_source             TEXT NOT NULL
                              CHECK (origin_source IN ('fast_sql', 'slow_semantic', 'skillopt_mine', 'info_flow', 'manual')),
    skill_slug                TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier              TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                  TEXT NOT NULL CHECK (
                                  length(trim(scope_id)) > 0
                                  AND (
                                      (privacy_tier = 'public' AND scope_id = 'global_public')
                                      OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                  )
                                  AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                              ),
    target_kind               TEXT NOT NULL CHECK (target_kind IN (
                                  'public_skill', 'private_work_skill', 'repo_agents_md',
                                  'whole_skill_create', 'whole_skill_retire'
                              )),
    action_scope              TEXT NOT NULL CHECK (action_scope IN (
                                  'in_skill_autonomous', 'create_new_skill', 'retire_whole_skill'
                              )),
    requires_owner            INTEGER NOT NULL CHECK (typeof(requires_owner) = 'integer' AND requires_owner IN (0, 1)),
    baseline_skill_version_sk INTEGER,
    target_skill_version_sk   INTEGER,
    rule_id                   TEXT,
    evaluation_state          TEXT NOT NULL CHECK (evaluation_state IN (
                                  'observed', 'confirmed', 'intervened', 'awaiting_exposure',
                                  'preliminary', 'verified', 'inconclusive', 'no_action'
                              )),
    deployment_state          TEXT NOT NULL CHECK (deployment_state IN (
                                  'unchanged', 'pr_opened', 'deployed', 'rollback_requested',
                                  'reverted', 'deploy_blocked', 'rollback_blocked'
                              )),
    priority_rank             INTEGER NOT NULL DEFAULT 50 CHECK (typeof(priority_rank) = 'integer' AND priority_rank >= 1 AND priority_rank <= 100),
    min_verification_samples  INTEGER NOT NULL DEFAULT 5 CHECK (typeof(min_verification_samples) = 'integer' AND min_verification_samples >= 5),
    observed_samples          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(observed_samples) = 'integer' AND observed_samples >= 0),
    fixed_commit_sha          TEXT
                              CHECK (fixed_commit_sha IS NULL OR (length(fixed_commit_sha) = 40 AND fixed_commit_sha NOT GLOB '*[^0-9a-f]*')),
    auto_merge_blocked_by_trial INTEGER NOT NULL DEFAULT 1 CHECK (typeof(auto_merge_blocked_by_trial) = 'integer' AND auto_merge_blocked_by_trial IN (0, 1)),
    evidence_bundle_id        TEXT
                              CHECK (evidence_bundle_id IS NULL OR length(trim(evidence_bundle_id)) > 0),
    event_date_cst            TEXT NOT NULL
                              CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    observed_at_utc_ms        INTEGER NOT NULL CHECK (typeof(observed_at_utc_ms) = 'integer' AND observed_at_utc_ms >= 0),
    deployed_at_utc_ms        INTEGER CHECK (deployed_at_utc_ms IS NULL OR (typeof(deployed_at_utc_ms) = 'integer' AND deployed_at_utc_ms >= 0)),
    trial_deadline_utc_ms     INTEGER CHECK (trial_deadline_utc_ms IS NULL OR (typeof(trial_deadline_utc_ms) = 'integer' AND trial_deadline_utc_ms >= observed_at_utc_ms)),
    trial_deadline_rfc3339    TEXT CHECK (trial_deadline_rfc3339 IS NULL OR length(trim(trial_deadline_rfc3339)) > 0),
    trial_period_days         INTEGER NOT NULL DEFAULT 14 CHECK (typeof(trial_period_days) = 'integer' AND trial_period_days >= 1),
    evidence_refs_json        TEXT CHECK (
                                  evidence_refs_json IS NULL
                                  OR (json_valid(evidence_refs_json) = 1 AND json_type(evidence_refs_json) = 'array')
                              ),
    notes                     TEXT CHECK (notes IS NULL OR length(trim(notes)) > 0),
    verified_at_utc_ms        INTEGER CHECK (verified_at_utc_ms IS NULL OR (typeof(verified_at_utc_ms) = 'integer' AND verified_at_utc_ms >= 0)),
    closed_at_utc_ms          INTEGER CHECK (closed_at_utc_ms IS NULL OR (typeof(closed_at_utc_ms) = 'integer' AND closed_at_utc_ms >= 0)),
    ingest_batch_id           TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    updated_at_utc_ms         INTEGER NOT NULL CHECK (typeof(updated_at_utc_ms) = 'integer' AND updated_at_utc_ms >= 0),
    CHECK (
        (target_kind = 'public_skill'       AND privacy_tier = 'public' AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'private_work_skill' AND privacy_tier = 'work'   AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'repo_agents_md'     AND privacy_tier IN ('single_repo', 'work', 'public') AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'whole_skill_create' AND privacy_tier IN ('work', 'single_repo', 'public') AND action_scope = 'create_new_skill' AND requires_owner = 1)
        OR (target_kind = 'whole_skill_retire' AND privacy_tier IN ('work', 'single_repo', 'public') AND action_scope = 'retire_whole_skill' AND requires_owner = 1)
    ),
    CHECK (
        evaluation_state NOT IN ('confirmed', 'intervened', 'awaiting_exposure', 'preliminary', 'verified')
        OR evidence_bundle_id IS NOT NULL
    ),
    CHECK (
        evaluation_state NOT IN ('preliminary', 'verified')
        OR (
            deployment_state = 'deployed'
            AND fixed_commit_sha IS NOT NULL
            AND observed_samples >= min_verification_samples
        )
    ),
    FOREIGN KEY (baseline_skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    FOREIGN KEY (target_skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id),
    FOREIGN KEY (rule_id, privacy_tier, scope_id)
        REFERENCES dim_rule(rule_id, privacy_tier, scope_id),
    FOREIGN KEY (evidence_bundle_id, privacy_tier, scope_id)
        REFERENCES dwd_evidence_bundle(evidence_bundle_id, privacy_tier, scope_id),
    UNIQUE (outcome_id, privacy_tier, scope_id),
    UNIQUE (outcome_id, candidate_id, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_evolution_queue_cover
    ON fact_evolution_outcome (evaluation_state, deployment_state, privacy_tier, scope_id, priority_rank);

CREATE INDEX IF NOT EXISTS idx_fact_evolution_skill_date
    ON fact_evolution_outcome (skill_slug, privacy_tier, scope_id, event_date_cst);

-- Fail-closed trial policy lock on fact_evolution_outcome (INSERT)
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_trial_lock_insert
BEFORE INSERT ON fact_evolution_outcome
FOR EACH ROW
WHEN NEW.auto_merge_blocked_by_trial = 0
 AND NOT EXISTS (
     SELECT 1
     FROM ods_trial_policy
     WHERE policy_id = 1
       AND trial_status = 'graduated'
       AND auto_merge_enabled = 1
 )
BEGIN
    SELECT RAISE(ABORT, 'auto_merge_blocked_by_trial cannot be 0 while ods_trial_policy is absent or auto_merge_enabled = 0');
END;

-- Fail-closed trial policy lock on fact_evolution_outcome (UPDATE)
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_trial_lock_update
BEFORE UPDATE OF auto_merge_blocked_by_trial ON fact_evolution_outcome
FOR EACH ROW
WHEN NEW.auto_merge_blocked_by_trial = 0
 AND NOT EXISTS (
     SELECT 1
     FROM ods_trial_policy
     WHERE policy_id = 1
       AND trial_status = 'graduated'
       AND auto_merge_enabled = 1
 )
BEGIN
    SELECT RAISE(ABORT, 'auto_merge_blocked_by_trial cannot be 0 while ods_trial_policy is absent or auto_merge_enabled = 0');
END;

-- Prevent bypassing fact_outcome_verification_exposure by seeding non-zero observed_samples on INSERT
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_init_samples
BEFORE INSERT ON fact_evolution_outcome
FOR EACH ROW
WHEN NEW.observed_samples != 0
BEGIN
    SELECT RAISE(ABORT, 'fact_evolution_outcome.observed_samples must be 0 on INSERT; record samples via fact_outcome_verification_exposure');
END;

-- Prevent manually forging observed_samples on UPDATE; must match deduplicated bridge count
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_sync_samples
BEFORE UPDATE OF observed_samples ON fact_evolution_outcome
FOR EACH ROW
WHEN NEW.observed_samples != (
    SELECT COUNT(*)
    FROM fact_outcome_verification_exposure
    WHERE outcome_id = NEW.outcome_id
)
BEGIN
    SELECT RAISE(ABORT, 'fact_evolution_outcome.observed_samples must equal deduplicated count in fact_outcome_verification_exposure');
END;

-- Enforce event-sourced projection invariant: every state transition on fact_evolution_outcome
-- MUST be preceded in the same transaction by a matching latest append-only fact_outcome_event.
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_require_event
BEFORE UPDATE OF evaluation_state, deployment_state ON fact_evolution_outcome
FOR EACH ROW
WHEN (NEW.evaluation_state != OLD.evaluation_state OR NEW.deployment_state != OLD.deployment_state)
 AND NOT EXISTS (
     SELECT 1
     FROM fact_outcome_event AS ev
     WHERE ev.outcome_id = NEW.outcome_id
       AND ev.event_seq = (
           SELECT MAX(event_seq)
           FROM fact_outcome_event
           WHERE outcome_id = NEW.outcome_id
       )
       AND ev.to_evaluation_state = NEW.evaluation_state
       AND ev.to_deployment_state = NEW.deployment_state
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_evolution_outcome state transition requires a matching latest fact_outcome_event in the same transaction');
END;

-- Prevent deleting or INSERT OR REPLACE-ing an active outcome with existing events or verification exposures
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_no_delete_active
BEFORE DELETE ON fact_evolution_outcome
FOR EACH ROW
WHEN EXISTS (
    SELECT 1 FROM fact_outcome_event WHERE outcome_id = OLD.outcome_id
) OR EXISTS (
    SELECT 1 FROM fact_outcome_verification_exposure WHERE outcome_id = OLD.outcome_id
)
BEGIN
    SELECT RAISE(ABORT, 'cannot delete or replace active fact_evolution_outcome with existing events or verification exposures');
END;

-- Prevent changing parent outcome (privacy_tier, scope_id) when existing events bind a different-scope evidence bundle
CREATE TRIGGER IF NOT EXISTS trg_fact_evolution_outcome_scope_event_guard
BEFORE UPDATE OF privacy_tier, scope_id ON fact_evolution_outcome
FOR EACH ROW
WHEN (NEW.privacy_tier != OLD.privacy_tier OR NEW.scope_id != OLD.scope_id)
 AND EXISTS (
     SELECT 1
     FROM fact_outcome_event AS ev
     INNER JOIN dwd_evidence_bundle AS b
         ON b.evidence_bundle_id = ev.evidence_bundle_id
     WHERE ev.outcome_id = NEW.outcome_id
       AND (b.privacy_tier != NEW.privacy_tier OR b.scope_id != NEW.scope_id)
 )
BEGIN
    SELECT RAISE(ABORT, 'cannot change fact_evolution_outcome (privacy_tier, scope_id) when existing fact_outcome_event references a different-scope evidence_bundle_id');
END;

-- 7b. fact_outcome_event (Append-Only Immutable State Transition Event Log; lossless JSON <-> SQL audit replay)
CREATE TABLE IF NOT EXISTS fact_outcome_event (
    outcome_event_sk      INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id              TEXT NOT NULL UNIQUE CHECK (length(trim(event_id)) > 0),
    outcome_id            TEXT NOT NULL REFERENCES fact_evolution_outcome(outcome_id),
    event_seq             INTEGER NOT NULL CHECK (typeof(event_seq) = 'integer' AND event_seq >= 1),
    actor                 TEXT NOT NULL CHECK (length(trim(actor)) > 0),
    has_reason            INTEGER NOT NULL DEFAULT 0 CHECK (typeof(has_reason) = 'integer' AND has_reason IN (0, 1)),
    reason                TEXT CHECK (reason IS NULL OR length(trim(reason)) > 0),
    from_evaluation_state TEXT CHECK (from_evaluation_state IS NULL OR from_evaluation_state IN (
                              'observed', 'confirmed', 'intervened', 'awaiting_exposure',
                              'preliminary', 'verified', 'inconclusive', 'no_action'
                          )),
    to_evaluation_state   TEXT NOT NULL CHECK (to_evaluation_state IN (
                              'observed', 'confirmed', 'intervened', 'awaiting_exposure',
                              'preliminary', 'verified', 'inconclusive', 'no_action'
                          )),
    from_deployment_state TEXT CHECK (from_deployment_state IS NULL OR from_deployment_state IN (
                              'unchanged', 'pr_opened', 'deployed', 'rollback_requested',
                              'reverted', 'deploy_blocked', 'rollback_blocked'
                          )),
    to_deployment_state   TEXT NOT NULL CHECK (to_deployment_state IN (
                              'unchanged', 'pr_opened', 'deployed', 'rollback_requested',
                              'reverted', 'deploy_blocked', 'rollback_blocked'
                          )),
    evidence_bundle_id    TEXT REFERENCES dwd_evidence_bundle(evidence_bundle_id)
                          CHECK (evidence_bundle_id IS NULL OR length(trim(evidence_bundle_id)) > 0),
    has_evidence_ref      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(has_evidence_ref) = 'integer' AND has_evidence_ref IN (0, 1)),
    evidence_ref_json     TEXT CHECK (
                              evidence_ref_json IS NULL
                              OR (json_valid(evidence_ref_json) = 1 AND json_type(evidence_ref_json) = 'object')
                          ),
    occurred_at_utc_ms    INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms    INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    ingest_batch_id       TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (has_reason = 1 OR reason IS NULL),
    CHECK (has_evidence_ref = 1 OR evidence_ref_json IS NULL),
    CHECK (
        to_evaluation_state NOT IN ('confirmed', 'intervened', 'awaiting_exposure', 'preliminary', 'verified')
        OR evidence_bundle_id IS NOT NULL
    ),
    UNIQUE (outcome_id, event_seq)
);

CREATE INDEX IF NOT EXISTS idx_fact_outcome_event_outcome_time
    ON fact_outcome_event (outcome_id, occurred_at_utc_ms);

-- Enforce strictly contiguous monotonic event_seq, valid seq-1 initialization (both from_* NULL),
-- matching current from-state for seq > 1, and verification preconditions BEFORE inserting event.
CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_event_seq_and_from_guard
BEFORE INSERT ON fact_outcome_event
FOR EACH ROW
WHEN NOT EXISTS (
         SELECT 1 FROM fact_evolution_outcome WHERE outcome_id = NEW.outcome_id
     )
  OR NEW.event_seq != COALESCE(
         (SELECT MAX(event_seq) FROM fact_outcome_event WHERE outcome_id = NEW.outcome_id),
         0
     ) + 1
  OR (
      NEW.event_seq = 1
      AND (NEW.from_evaluation_state IS NOT NULL OR NEW.from_deployment_state IS NOT NULL)
  )
  OR (
      NEW.event_seq > 1
      AND NOT EXISTS (
          SELECT 1
          FROM fact_evolution_outcome AS eo
          WHERE eo.outcome_id = NEW.outcome_id
            AND eo.evaluation_state = NEW.from_evaluation_state
            AND eo.deployment_state = NEW.from_deployment_state
      )
  )
  OR (
      NEW.to_evaluation_state IN ('preliminary', 'verified')
      AND NOT EXISTS (
          SELECT 1
          FROM fact_evolution_outcome AS eo
          WHERE eo.outcome_id = NEW.outcome_id
            AND NEW.to_deployment_state = 'deployed'
            AND eo.fixed_commit_sha IS NOT NULL
            AND eo.observed_samples >= eo.min_verification_samples
      )
  )
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_event violated sequence, from-state, or verification sample preconditions');
END;

-- Atomically project fact_evolution_outcome with explicit OR ABORT so outer INSERT OR IGNORE cannot split event and snapshot
CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_event_project_snapshot
AFTER INSERT ON fact_outcome_event
FOR EACH ROW
BEGIN
    UPDATE OR ABORT fact_evolution_outcome
    SET evaluation_state   = NEW.to_evaluation_state,
        deployment_state   = NEW.to_deployment_state,
        evidence_bundle_id = COALESCE(NEW.evidence_bundle_id, evidence_bundle_id),
        updated_at_utc_ms  = MAX(updated_at_utc_ms, NEW.ingested_at_utc_ms)
    WHERE outcome_id = NEW.outcome_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_event_bundle_scope
BEFORE INSERT ON fact_outcome_event
FOR EACH ROW
WHEN NEW.evidence_bundle_id IS NOT NULL
 AND NOT EXISTS (
     SELECT 1
     FROM fact_evolution_outcome AS eo
     INNER JOIN dwd_evidence_bundle AS b
         ON b.evidence_bundle_id = NEW.evidence_bundle_id
        AND b.privacy_tier = eo.privacy_tier
        AND b.scope_id = eo.scope_id
     WHERE eo.outcome_id = NEW.outcome_id
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_event.evidence_bundle_id must match parent fact_evolution_outcome (privacy_tier, scope_id)');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_event_no_update
BEFORE UPDATE ON fact_outcome_event
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_event is append-only and immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_event_no_delete
BEFORE DELETE ON fact_outcome_event
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_event is append-only and cannot be deleted');
END;

-- 7c. fact_outcome_verification_exposure (Deduplicated Verification Exposure Table)
-- Replaying the same (outcome_id, exposure_id) N times counts strictly once.
CREATE TABLE IF NOT EXISTS fact_outcome_verification_exposure (
    outcome_id         TEXT NOT NULL,
    exposure_id        TEXT NOT NULL CHECK (length(trim(exposure_id)) > 0),
    skill_exposure_sk  INTEGER NOT NULL,
    privacy_tier       TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id           TEXT NOT NULL CHECK (
                           length(trim(scope_id)) > 0
                           AND (
                               (privacy_tier = 'public' AND scope_id = 'global_public')
                               OR (privacy_tier != 'public' AND scope_id != 'global_public')
                           )
                           AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                       ),
    occurred_at_utc_ms INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    ingest_batch_id    TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    PRIMARY KEY (outcome_id, exposure_id),
    UNIQUE (outcome_id, skill_exposure_sk),
    FOREIGN KEY (outcome_id, privacy_tier, scope_id)
        REFERENCES fact_evolution_outcome(outcome_id, privacy_tier, scope_id),
    FOREIGN KEY (skill_exposure_sk, privacy_tier, scope_id)
        REFERENCES fact_skill_exposure(skill_exposure_sk, privacy_tier, scope_id)
);

-- Unconditionally enforce same (privacy_tier, scope_id) between every verification exposure and parent outcome
CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_verif_exp_scope_guard
BEFORE INSERT ON fact_outcome_verification_exposure
FOR EACH ROW
WHEN NOT EXISTS (
     SELECT 1
     FROM fact_evolution_outcome AS eo
     INNER JOIN fact_skill_exposure AS se
         ON se.skill_exposure_sk = NEW.skill_exposure_sk
        AND se.privacy_tier = eo.privacy_tier
        AND se.scope_id = eo.scope_id
     WHERE eo.outcome_id = NEW.outcome_id
       AND eo.privacy_tier = NEW.privacy_tier
       AND eo.scope_id = NEW.scope_id
 )
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_verification_exposure must match both parent outcome and skill_exposure (privacy_tier, scope_id)');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_verif_exp_no_update
BEFORE UPDATE ON fact_outcome_verification_exposure
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_outcome_verification_exposure rows are immutable; delete and re-insert instead');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_verif_exp_sync_insert
AFTER INSERT ON fact_outcome_verification_exposure
FOR EACH ROW
BEGIN
    UPDATE fact_evolution_outcome
    SET observed_samples = (
            SELECT COUNT(*)
            FROM fact_outcome_verification_exposure
            WHERE outcome_id = NEW.outcome_id
        ),
        updated_at_utc_ms = MAX(updated_at_utc_ms, NEW.ingested_at_utc_ms)
    WHERE outcome_id = NEW.outcome_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_outcome_verif_exp_sync_delete
AFTER DELETE ON fact_outcome_verification_exposure
FOR EACH ROW
BEGIN
    UPDATE fact_evolution_outcome
    SET observed_samples = (
            SELECT COUNT(*)
            FROM fact_outcome_verification_exposure
            WHERE outcome_id = OLD.outcome_id
        )
    WHERE outcome_id = OLD.outcome_id;
END;

-- 8. fact_candidate (Grain: 1 discovered Candidate lifecycle snapshot for Meta-RSI funnel observability)
CREATE TABLE IF NOT EXISTS fact_candidate (
    candidate_id         TEXT PRIMARY KEY NOT NULL CHECK (length(trim(candidate_id)) > 0),
    origin_source        TEXT NOT NULL CHECK (origin_source IN ('fast_sql', 'slow_semantic', 'skillopt_mine', 'info_flow', 'manual')),
    discovery_method     TEXT NOT NULL CHECK (discovery_method IN ('deterministic_sql', 'semantic_dossier_miner', 'skillopt_readonly', 'info_flow_scanner', 'human_manual')),
    skill_slug           TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier         TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id             TEXT NOT NULL CHECK (
                             length(trim(scope_id)) > 0
                             AND (
                                 (privacy_tier = 'public' AND scope_id = 'global_public')
                                 OR (privacy_tier != 'public' AND scope_id != 'global_public')
                             )
                             AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                         ),
    target_kind          TEXT NOT NULL CHECK (target_kind IN (
                             'public_skill', 'private_work_skill', 'repo_agents_md',
                             'whole_skill_create', 'whole_skill_retire'
                         )),
    action_scope         TEXT NOT NULL CHECK (action_scope IN (
                             'in_skill_autonomous', 'create_new_skill', 'retire_whole_skill'
                         )),
    requires_owner       INTEGER NOT NULL CHECK (typeof(requires_owner) = 'integer' AND requires_owner IN (0, 1)),
    taste_scope          TEXT CHECK (taste_scope IS NULL OR taste_scope IN ('universal_taste', 'product_taste', 'one_off_context')),
    constraint_tier      TEXT NOT NULL DEFAULT 'soft_advisory'
                         CHECK (constraint_tier IN ('hard_baseline', 'soft_advisory', 'shadow_trial')),
    status               TEXT NOT NULL CHECK (status IN (
                             'discovered', 'draft_evidence', 'incomplete_evidence', 'scored_ready',
                             'needs_owner_decision', 'promoted_to_outcome', 'rejected', 'expired'
                         )),
    jev_request_id       TEXT CHECK (jev_request_id IS NULL OR length(trim(jev_request_id)) > 0),
    jev_band             TEXT CHECK (jev_band IS NULL OR jev_band IN ('high_confidence', 'grey_zone', 'low_confidence')),
    owner_decision       TEXT NOT NULL DEFAULT 'pending'
                         CHECK (owner_decision IN ('pending', 'merged', 'approved', 'rejected', 'expired', 'ignored')),
    evidence_bundle_id   TEXT CHECK (evidence_bundle_id IS NULL OR length(trim(evidence_bundle_id)) > 0),
    outcome_id           TEXT CHECK (outcome_id IS NULL OR length(trim(outcome_id)) > 0),
    duration_ms          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(duration_ms) = 'integer' AND duration_ms >= 0),
    cost_usd             REAL NOT NULL DEFAULT 0.0 CHECK (cost_usd >= 0.0),
    token_count          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(token_count) = 'integer' AND token_count >= 0),
    discovered_at_utc_ms    INTEGER NOT NULL CHECK (typeof(discovered_at_utc_ms) = 'integer' AND discovered_at_utc_ms >= 0),
    owner_decided_at_utc_ms INTEGER CHECK (owner_decided_at_utc_ms IS NULL OR (typeof(owner_decided_at_utc_ms) = 'integer' AND owner_decided_at_utc_ms >= discovered_at_utc_ms)),
    promoted_at_utc_ms      INTEGER CHECK (promoted_at_utc_ms IS NULL OR (typeof(promoted_at_utc_ms) = 'integer' AND promoted_at_utc_ms >= discovered_at_utc_ms)),
    expired_at_utc_ms       INTEGER CHECK (expired_at_utc_ms IS NULL OR (typeof(expired_at_utc_ms) = 'integer' AND expired_at_utc_ms >= discovered_at_utc_ms)),
    event_date_cst          TEXT NOT NULL
                            CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    ingest_batch_id         TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    wire_payload_json       TEXT CHECK (
                                wire_payload_json IS NULL
                                OR (json_valid(wire_payload_json) = 1 AND json_type(wire_payload_json) = 'object')
                            ),
    CHECK (
        (target_kind = 'public_skill'       AND privacy_tier = 'public' AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'private_work_skill' AND privacy_tier = 'work'   AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'repo_agents_md'     AND privacy_tier IN ('single_repo', 'work', 'public') AND action_scope = 'in_skill_autonomous' AND requires_owner = 0)
        OR (target_kind = 'whole_skill_create' AND privacy_tier IN ('work', 'single_repo', 'public') AND action_scope = 'create_new_skill' AND requires_owner = 1)
        OR (target_kind = 'whole_skill_retire' AND privacy_tier IN ('work', 'single_repo', 'public') AND action_scope = 'retire_whole_skill' AND requires_owner = 1)
    ),
    CHECK (
        taste_scope IS NULL
        OR (taste_scope = 'universal_taste' AND privacy_tier = 'public' AND scope_id = 'global_public')
        OR (taste_scope = 'product_taste'   AND privacy_tier != 'public' AND scope_id != 'global_public')
        OR (taste_scope = 'one_off_context')
    ),
    CHECK (status NOT IN ('scored_ready', 'promoted_to_outcome') OR evidence_bundle_id IS NOT NULL),
    CHECK (
        (status = 'promoted_to_outcome' AND outcome_id IS NOT NULL AND promoted_at_utc_ms IS NOT NULL)
        OR (status != 'promoted_to_outcome' AND outcome_id IS NULL AND promoted_at_utc_ms IS NULL)
    ),
    CHECK (
        (status = 'expired' AND expired_at_utc_ms IS NOT NULL)
        OR (status != 'expired' AND expired_at_utc_ms IS NULL)
    ),
    CHECK (
        (owner_decision != 'pending' AND owner_decided_at_utc_ms IS NOT NULL)
        OR (owner_decision = 'pending' AND owner_decided_at_utc_ms IS NULL)
    ),
    FOREIGN KEY (evidence_bundle_id, privacy_tier, scope_id)
        REFERENCES dwd_evidence_bundle(evidence_bundle_id, privacy_tier, scope_id),
    FOREIGN KEY (outcome_id, candidate_id, privacy_tier, scope_id)
        REFERENCES fact_evolution_outcome(outcome_id, candidate_id, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_candidate_funnel
    ON fact_candidate (privacy_tier, scope_id, origin_source, status, owner_decision, event_date_cst);

-- Guard immutable candidate identity and write-once milestone timestamps (blocks UPDATE, DELETE, and INSERT OR REPLACE)
CREATE TRIGGER IF NOT EXISTS trg_fact_candidate_immutable_milestones
BEFORE UPDATE ON fact_candidate
FOR EACH ROW
WHEN NEW.candidate_id IS NOT OLD.candidate_id
  OR NEW.discovered_at_utc_ms IS NOT OLD.discovered_at_utc_ms
  OR (OLD.owner_decided_at_utc_ms IS NOT NULL AND NEW.owner_decided_at_utc_ms IS NOT OLD.owner_decided_at_utc_ms)
  OR (OLD.promoted_at_utc_ms IS NOT NULL AND NEW.promoted_at_utc_ms IS NOT OLD.promoted_at_utc_ms)
  OR (OLD.expired_at_utc_ms IS NOT NULL AND NEW.expired_at_utc_ms IS NOT OLD.expired_at_utc_ms)
BEGIN
    SELECT RAISE(ABORT, 'fact_candidate identity and recorded milestone timestamps are write-once immutable');
END;

-- Block DELETE and INSERT OR REPLACE on any recorded candidate (protects discovered_at_utc_ms and all milestones)
CREATE TRIGGER IF NOT EXISTS trg_fact_candidate_no_delete_with_milestones
BEFORE DELETE ON fact_candidate
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_candidate rows are immutable against DELETE/REPLACE once discovered');
END;

-- 8b. fact_jev_observation (Grain: 1 sanitized external Falcon/Jev question observation — preserves legacy/external Falcon telemetry without forging EvidenceBundles; unknown scope quarantines to host-local 'work', NEVER 'public')
CREATE TABLE IF NOT EXISTS fact_jev_observation (
    jev_obs_sk               INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id                TEXT NOT NULL REFERENCES dim_device(device_id),
    jev_request_id           TEXT NOT NULL CHECK (length(trim(jev_request_id)) > 0),
    question_id              TEXT NOT NULL CHECK (length(trim(question_id)) > 0),
    source_question_key      TEXT CHECK (source_question_key IS NULL OR length(trim(source_question_key)) > 0),
    source_name              TEXT NOT NULL CHECK (length(trim(source_name)) > 0),
    skill_slug               TEXT NOT NULL CHECK (length(trim(skill_slug)) > 0),
    privacy_tier             TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                 TEXT NOT NULL CHECK (
                                 length(trim(scope_id)) > 0
                                 AND (
                                     (privacy_tier = 'public' AND scope_id = 'global_public')
                                     OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                 )
                                 AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                             ),
    jev_fingerprint_sha256   TEXT NOT NULL
                             CHECK (length(jev_fingerprint_sha256) = 64 AND jev_fingerprint_sha256 NOT GLOB '*[^0-9a-f]*'),
    question_type            TEXT NOT NULL CHECK (question_type IN ('noul', 'choice', 'score')),
    result_label             TEXT CHECK (result_label IS NULL OR length(trim(result_label)) > 0),
    confidence               REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    margin                   REAL CHECK (margin IS NULL OR (margin >= 0.0 AND margin <= 1.0)),
    jev_band                 TEXT NOT NULL CHECK (jev_band IN ('high_confidence', 'grey_zone', 'low_confidence')),
    owner_review_status      TEXT NOT NULL DEFAULT 'unreviewed'
                             CHECK (owner_review_status IN ('unreviewed', 'confirmed', 'overridden', 'dismissed')),
    owner_override_label     TEXT CHECK (owner_override_label IS NULL OR length(trim(owner_override_label)) > 0),
    owner_agreed             INTEGER CHECK (owner_agreed IS NULL OR (typeof(owner_agreed) = 'integer' AND owner_agreed IN (0, 1))),
    owner_reviewed_at_utc_ms INTEGER CHECK (owner_reviewed_at_utc_ms IS NULL OR (typeof(owner_reviewed_at_utc_ms) = 'integer' AND owner_reviewed_at_utc_ms >= occurred_at_utc_ms)),
    latency_ms               INTEGER NOT NULL DEFAULT 0 CHECK (typeof(latency_ms) = 'integer' AND latency_ms >= 0),
    occurred_at_utc_ms       INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    ingested_at_utc_ms       INTEGER NOT NULL CHECK (typeof(ingested_at_utc_ms) = 'integer' AND ingested_at_utc_ms >= 0),
    event_date_cst           TEXT NOT NULL
                             CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    source_generation_id     INTEGER NOT NULL REFERENCES ods_source_generation(generation_id),
    ingest_batch_id          TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (
        (owner_review_status = 'unreviewed' AND owner_override_label IS NULL AND owner_agreed IS NULL AND owner_reviewed_at_utc_ms IS NULL)
        OR (owner_review_status = 'confirmed' AND owner_agreed IS 1 AND owner_reviewed_at_utc_ms IS NOT NULL)
        OR (owner_review_status = 'overridden' AND owner_override_label IS NOT NULL AND owner_agreed IS 0 AND owner_reviewed_at_utc_ms IS NOT NULL)
        OR (owner_review_status = 'dismissed' AND owner_reviewed_at_utc_ms IS NOT NULL)
    ),
    UNIQUE (device_id, jev_request_id, question_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_jev_obs_grey_zone
    ON fact_jev_observation (jev_band, owner_review_status, jev_fingerprint_sha256, privacy_tier, scope_id, occurred_at_utc_ms);

CREATE INDEX IF NOT EXISTS idx_fact_jev_obs_device_source_qkey
    ON fact_jev_observation (device_id, source_question_key);

CREATE TRIGGER IF NOT EXISTS trg_fact_jev_observation_generation_insert
BEFORE INSERT ON fact_jev_observation
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind = 'falcon_jev'
)
BEGIN
    SELECT RAISE(ABORT, 'fact_jev_observation.source_generation_id must reference a falcon_jev generation on the same device_id');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_jev_observation_generation_update
BEFORE UPDATE OF device_id, source_generation_id ON fact_jev_observation
FOR EACH ROW
WHEN NOT EXISTS (
    SELECT 1
    FROM ods_source_generation AS g
    WHERE g.generation_id = NEW.source_generation_id
      AND g.device_id = NEW.device_id
      AND g.source_kind = 'falcon_jev'
)
BEGIN
    SELECT RAISE(ABORT, 'fact_jev_observation.source_generation_id must reference a falcon_jev generation on the same device_id');
END;

-- 9a. dim_shadow_trial (Immutable trial start anchor; CST start date derived directly from started_at_utc_ms in views)
CREATE TABLE IF NOT EXISTS dim_shadow_trial (
    trial_id            TEXT PRIMARY KEY NOT NULL CHECK (length(trim(trial_id)) > 0),
    rule_id             TEXT NOT NULL,
    rule_version_sha256 TEXT NOT NULL
                        CHECK (length(rule_version_sha256) = 64 AND rule_version_sha256 NOT GLOB '*[^0-9a-f]*'),
    privacy_tier        TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id            TEXT NOT NULL CHECK (
                            length(trim(scope_id)) > 0
                            AND (
                                (privacy_tier = 'public' AND scope_id = 'global_public')
                                OR (privacy_tier != 'public' AND scope_id != 'global_public')
                            )
                            AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                        ),
    started_at_utc_ms   INTEGER NOT NULL CHECK (typeof(started_at_utc_ms) = 'integer' AND started_at_utc_ms >= 0),
    ingest_batch_id     TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    FOREIGN KEY (rule_id, privacy_tier, scope_id)
        REFERENCES dim_rule(rule_id, privacy_tier, scope_id),
    UNIQUE (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id)
);

CREATE TRIGGER IF NOT EXISTS trg_dim_shadow_trial_immutable_update
BEFORE UPDATE ON dim_shadow_trial
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'dim_shadow_trial is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_dim_shadow_trial_immutable_delete
BEFORE DELETE ON dim_shadow_trial
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'dim_shadow_trial is immutable and cannot be deleted or replaced');
END;

-- 9b. fact_shadow_evaluation (Grain: 1 immutable non-blocking Shadow Mode observation scoped by dim_shadow_trial)
CREATE TABLE IF NOT EXISTS fact_shadow_evaluation (
    shadow_eval_sk         INTEGER PRIMARY KEY AUTOINCREMENT,
    shadow_eval_natural_id TEXT NOT NULL CHECK (length(trim(shadow_eval_natural_id)) > 0),
    rule_id                TEXT NOT NULL,
    rule_version_sha256    TEXT NOT NULL
                           CHECK (length(rule_version_sha256) = 64 AND rule_version_sha256 NOT GLOB '*[^0-9a-f]*'),
    trial_id               TEXT NOT NULL CHECK (length(trim(trial_id)) > 0),
    privacy_tier           TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id               TEXT NOT NULL CHECK (
                               length(trim(scope_id)) > 0
                               AND (
                                   (privacy_tier = 'public' AND scope_id = 'global_public')
                                   OR (privacy_tier != 'public' AND scope_id != 'global_public')
                               )
                               AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                           ),
    session_sk             INTEGER,
    would_block            INTEGER NOT NULL CHECK (typeof(would_block) = 'integer' AND would_block IN (0, 1)),
    occurred_at_utc_ms     INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0),
    event_date_cst         TEXT NOT NULL
                           CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    ingest_batch_id        TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    is_revoked             INTEGER NOT NULL DEFAULT 0 CHECK (typeof(is_revoked) = 'integer' AND is_revoked IN (0, 1)),
    FOREIGN KEY (trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id)
        REFERENCES dim_shadow_trial(trial_id, rule_id, rule_version_sha256, privacy_tier, scope_id),
    FOREIGN KEY (rule_id, privacy_tier, scope_id)
        REFERENCES dim_rule(rule_id, privacy_tier, scope_id),
    FOREIGN KEY (session_sk, privacy_tier, scope_id)
        REFERENCES fact_session(session_sk, privacy_tier, scope_id),
    UNIQUE (rule_id, rule_version_sha256, trial_id, shadow_eval_natural_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_shadow_eval_rule_date
    ON fact_shadow_evaluation (rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id, event_date_cst);

CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_eval_scope_insert
BEFORE INSERT ON fact_shadow_evaluation
FOR EACH ROW
WHEN NEW.session_sk IS NULL
  OR NOT EXISTS (
         SELECT 1
         FROM dim_rule AS r
         WHERE r.rule_id = NEW.rule_id
           AND r.privacy_tier = NEW.privacy_tier
           AND r.scope_id = NEW.scope_id
     )
  OR NOT EXISTS (
         SELECT 1
         FROM fact_session AS s
         WHERE s.session_sk = NEW.session_sk
           AND s.privacy_tier = NEW.privacy_tier
           AND s.scope_id = NEW.scope_id
     )
  OR NOT EXISTS (
         SELECT 1
         FROM dim_shadow_trial AS st
         WHERE st.trial_id = NEW.trial_id
           AND NEW.occurred_at_utc_ms >= st.started_at_utc_ms
     )
  OR (SELECT device_id FROM ods_ingest_batch WHERE batch_id = NEW.ingest_batch_id)
     IS NOT (SELECT device_id FROM fact_session WHERE session_sk = NEW.session_sk)
BEGIN
    SELECT CASE
        WHEN NEW.session_sk IS NOT NULL
         AND (SELECT device_id FROM ods_ingest_batch WHERE batch_id = NEW.ingest_batch_id)
             != (SELECT device_id FROM fact_session WHERE session_sk = NEW.session_sk)
        THEN RAISE(ABORT, 'fact_shadow_evaluation batch device_id must match fact_session.device_id')
    END;
    SELECT RAISE(ABORT, 'fact_shadow_evaluation INSERT violated immediate scope binding or pre-trial start lower bound');
END;

-- Immutable append-only observations (blocks would_block mutation, PK/rowid mutation, and REPLACE;
-- permits ONLY one-way atomic quarantine revocation: session_sk -> NULL and is_revoked 0 -> 1 with all other columns identical)
CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_eval_immutable_update
BEFORE UPDATE ON fact_shadow_evaluation
FOR EACH ROW
WHEN NOT (
    OLD.is_revoked = 0
    AND NEW.is_revoked = 1
    AND OLD.session_sk IS NOT NULL
    AND NEW.session_sk IS NULL
    AND NEW.shadow_eval_sk IS OLD.shadow_eval_sk
    AND NEW.shadow_eval_natural_id IS OLD.shadow_eval_natural_id
    AND NEW.rule_id IS OLD.rule_id
    AND NEW.rule_version_sha256 IS OLD.rule_version_sha256
    AND NEW.trial_id IS OLD.trial_id
    AND NEW.privacy_tier IS OLD.privacy_tier
    AND NEW.scope_id IS OLD.scope_id
    AND NEW.would_block IS OLD.would_block
    AND NEW.occurred_at_utc_ms IS OLD.occurred_at_utc_ms
    AND NEW.event_date_cst IS OLD.event_date_cst
    AND NEW.ingest_batch_id IS OLD.ingest_batch_id
)
BEGIN
    SELECT RAISE(ABORT, 'fact_shadow_evaluation observations are append-only and immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_eval_immutable_delete
BEFORE DELETE ON fact_shadow_evaluation
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_shadow_evaluation observations cannot be deleted or replaced');
END;

-- 9c. fact_shadow_label_event (Append-only immutable truth-label revisions gated by monotonic recorded_at_utc_ms!)
CREATE TABLE IF NOT EXISTS fact_shadow_label_event (
    label_event_sk           INTEGER PRIMARY KEY AUTOINCREMENT,
    shadow_eval_sk           INTEGER NOT NULL REFERENCES fact_shadow_evaluation(shadow_eval_sk),
    label_seq                INTEGER NOT NULL CHECK (typeof(label_seq) = 'integer' AND label_seq >= 1),
    confirmed_true_positive  INTEGER CHECK (confirmed_true_positive IS NULL OR (typeof(confirmed_true_positive) = 'integer' AND confirmed_true_positive IN (0, 1))),
    confirmed_false_positive INTEGER CHECK (confirmed_false_positive IS NULL OR (typeof(confirmed_false_positive) = 'integer' AND confirmed_false_positive IN (0, 1))),
    missed_signal_flagged    INTEGER NOT NULL DEFAULT 0 CHECK (typeof(missed_signal_flagged) = 'integer' AND missed_signal_flagged IN (0, 1)),
    recorded_at_utc_ms       INTEGER NOT NULL CHECK (typeof(recorded_at_utc_ms) = 'integer' AND recorded_at_utc_ms >= 0),
    ingest_batch_id          TEXT NOT NULL REFERENCES ods_ingest_batch(batch_id),
    CHECK (NOT (COALESCE(confirmed_true_positive, 0) = 1 AND COALESCE(confirmed_false_positive, 0) = 1)),
    UNIQUE (shadow_eval_sk, label_seq)
);

-- Enforce monotonic label_seq, non-backfillable recorded_at_utc_ms (> monotonic ods_sealed_watermark,
-- >= global log high-water mark, and matching an ALREADY-EXISTING batch with started_at_utc_ms <= recorded_at_utc_ms),
-- plus would_block=1 precondition
CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_label_event_guard
BEFORE INSERT ON fact_shadow_label_event
FOR EACH ROW
WHEN NEW.label_seq != COALESCE((SELECT MAX(label_seq) FROM fact_shadow_label_event WHERE shadow_eval_sk = NEW.shadow_eval_sk), 0) + 1
  OR NEW.recorded_at_utc_ms < COALESCE((SELECT MAX(recorded_at_utc_ms) FROM fact_shadow_label_event), 0)
  OR NEW.recorded_at_utc_ms <= COALESCE((SELECT sealed_utc_ms FROM ods_sealed_watermark WHERE watermark_id = 1), -1)
  OR NOT EXISTS (
      SELECT 1
      FROM ods_ingest_batch AS b
      WHERE b.batch_id = NEW.ingest_batch_id
        AND b.started_at_utc_ms <= NEW.recorded_at_utc_ms
  )
  OR NOT EXISTS (
      SELECT 1
      FROM fact_shadow_evaluation AS se
      JOIN ods_ingest_batch AS se_b ON se_b.batch_id = se.ingest_batch_id
      JOIN ods_ingest_batch AS lbl_b ON lbl_b.batch_id = NEW.ingest_batch_id
      WHERE se.shadow_eval_sk = NEW.shadow_eval_sk
        AND se_b.device_id = lbl_b.device_id
  )
  OR (
      (NEW.confirmed_true_positive IS NOT NULL OR NEW.confirmed_false_positive IS NOT NULL)
      AND NOT EXISTS (
          SELECT 1 FROM fact_shadow_evaluation WHERE shadow_eval_sk = NEW.shadow_eval_sk AND would_block = 1
      )
  )
BEGIN
    SELECT RAISE(ABORT, 'fact_shadow_label_event violated monotonic seq, monotonic ods_sealed_watermark, existing batch start bound, device ownership, or would_block=1 precondition');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_label_event_immutable_update
BEFORE UPDATE ON fact_shadow_label_event
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_shadow_label_event is append-only and immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_fact_shadow_label_event_immutable_delete
BEFORE DELETE ON fact_shadow_label_event
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'fact_shadow_label_event is append-only and cannot be deleted or replaced');
END;

-- =============================================================================
-- LAYER 4: DWS — Reusable Multi-Dimensional Aggregates & Daily Coverage Matrix
-- =============================================================================

-- Grain: event_date_cst x device_id x source_kind x privacy_tier x scope_id
CREATE TABLE IF NOT EXISTS dws_collection_coverage_daily (
    event_date_cst          TEXT NOT NULL
                            CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    device_id               TEXT NOT NULL REFERENCES dim_device(device_id),
    source_kind             TEXT NOT NULL CHECK (source_kind IN (
                                'pi_session', 'cindy_session', 'copilot_cli_session',
                                'claude_code_session', 'codex_session',
                                'git_snapshot', 'pr_event', 'info_flow_event',
                                'benchmark_run', 'manual_entry', 'falcon_jev'
                            )),
    privacy_tier            TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                TEXT NOT NULL CHECK (
                                length(trim(scope_id)) > 0
                                AND (
                                    (privacy_tier = 'public' AND scope_id = 'global_public')
                                    OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                )
                                AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                            ),
    coverage_status         TEXT NOT NULL CHECK (coverage_status IN ('complete', 'partial', 'missing', 'stale')),
    files_expected          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(files_expected) = 'integer' AND files_expected >= 0),
    files_ingested          INTEGER NOT NULL DEFAULT 0 CHECK (typeof(files_ingested) = 'integer' AND files_ingested >= 0),
    last_ingested_at_utc_ms INTEGER CHECK (last_ingested_at_utc_ms IS NULL OR (typeof(last_ingested_at_utc_ms) = 'integer' AND last_ingested_at_utc_ms >= 0)),
    refreshed_at_utc_ms     INTEGER NOT NULL CHECK (typeof(refreshed_at_utc_ms) = 'integer' AND refreshed_at_utc_ms >= 0),
    PRIMARY KEY (event_date_cst, device_id, source_kind, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_dws_coverage_scope_date
    ON dws_collection_coverage_daily (privacy_tier, scope_id, event_date_cst, device_id, coverage_status);

-- Grain: event_date_cst x device_id x skill_version_sk x model_harness_sk x privacy_tier x scope_id
-- error_count is raw linked-error volume (with a legacy fallback); failed_execution_count is the
-- verified failed-call numerator and verified_execution_count is its explicit denominator.
CREATE TABLE IF NOT EXISTS dws_skill_daily (
    event_date_cst           TEXT NOT NULL
                             CHECK (length(event_date_cst) = 10 AND event_date_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    device_id                TEXT NOT NULL REFERENCES dim_device(device_id),
    skill_version_sk         INTEGER NOT NULL,
    model_harness_sk         INTEGER NOT NULL REFERENCES dim_model_harness(model_harness_sk),
    privacy_tier             TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                 TEXT NOT NULL CHECK (
                                 length(trim(scope_id)) > 0
                                 AND (
                                     (privacy_tier = 'public' AND scope_id = 'global_public')
                                     OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                 )
                                 AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                             ),
    exposure_count           INTEGER NOT NULL DEFAULT 0 CHECK (typeof(exposure_count) = 'integer' AND exposure_count >= 0),
    skill_md_exposure_count  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(skill_md_exposure_count) = 'integer' AND skill_md_exposure_count >= 0),
    reference_exposure_count INTEGER NOT NULL DEFAULT 0 CHECK (typeof(reference_exposure_count) = 'integer' AND reference_exposure_count >= 0),
    script_exposure_count    INTEGER NOT NULL DEFAULT 0 CHECK (typeof(script_exposure_count) = 'integer' AND script_exposure_count >= 0),
    verified_execution_count INTEGER NOT NULL DEFAULT 0 CHECK (typeof(verified_execution_count) = 'integer' AND verified_execution_count >= 0),
    failed_execution_count   INTEGER NOT NULL DEFAULT 0 CHECK (typeof(failed_execution_count) = 'integer' AND failed_execution_count >= 0),
    text_mention_count       INTEGER NOT NULL DEFAULT 0 CHECK (typeof(text_mention_count) = 'integer' AND text_mention_count >= 0),
    doc_read_count           INTEGER NOT NULL DEFAULT 0 CHECK (typeof(doc_read_count) = 'integer' AND doc_read_count >= 0),
    unconfirmed_error_count  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(unconfirmed_error_count) = 'integer' AND unconfirmed_error_count >= 0),
    error_count              INTEGER NOT NULL DEFAULT 0 CHECK (typeof(error_count) = 'integer' AND error_count >= 0),
    session_count            INTEGER NOT NULL DEFAULT 0 CHECK (typeof(session_count) = 'integer' AND session_count >= 0),
    edit_churn_lines_sum     INTEGER NOT NULL DEFAULT 0 CHECK (typeof(edit_churn_lines_sum) = 'integer' AND edit_churn_lines_sum >= 0),
    token_sum                INTEGER NOT NULL DEFAULT 0 CHECK (typeof(token_sum) = 'integer' AND token_sum >= 0),
    refreshed_at_utc_ms      INTEGER NOT NULL CHECK (typeof(refreshed_at_utc_ms) = 'integer' AND refreshed_at_utc_ms >= 0),
    PRIMARY KEY (event_date_cst, device_id, skill_version_sk, model_harness_sk, privacy_tier, scope_id),
    FOREIGN KEY (skill_version_sk, privacy_tier, scope_id)
        REFERENCES dim_skill_version(skill_version_sk, privacy_tier, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_dws_skill_daily_ver_date
    ON dws_skill_daily (skill_version_sk, event_date_cst);

-- Grain: week_start_cst x device_id x privacy_tier x scope_id x topic_cluster
CREATE TABLE IF NOT EXISTS dws_bare_gap_weekly (
    week_start_cst      TEXT NOT NULL
                        CHECK (length(week_start_cst) = 10 AND week_start_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    device_id           TEXT NOT NULL REFERENCES dim_device(device_id),
    privacy_tier        TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id            TEXT NOT NULL CHECK (
                            length(trim(scope_id)) > 0
                            AND (
                                (privacy_tier = 'public' AND scope_id = 'global_public')
                                OR (privacy_tier != 'public' AND scope_id != 'global_public')
                            )
                            AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                        ),
    topic_cluster       TEXT NOT NULL,
    bare_session_count  INTEGER NOT NULL DEFAULT 0 CHECK (typeof(bare_session_count) = 'integer' AND bare_session_count >= 0),
    total_session_count INTEGER NOT NULL DEFAULT 0 CHECK (typeof(total_session_count) = 'integer' AND total_session_count >= 0),
    bare_turn_sum       INTEGER NOT NULL DEFAULT 0 CHECK (typeof(bare_turn_sum) = 'integer' AND bare_turn_sum >= 0),
    bare_token_sum      INTEGER NOT NULL DEFAULT 0 CHECK (typeof(bare_token_sum) = 'integer' AND bare_token_sum >= 0),
    refreshed_at_utc_ms INTEGER NOT NULL CHECK (typeof(refreshed_at_utc_ms) = 'integer' AND refreshed_at_utc_ms >= 0),
    PRIMARY KEY (week_start_cst, device_id, privacy_tier, scope_id, topic_cluster)
);

CREATE INDEX IF NOT EXISTS idx_dws_bare_gap_weekly_scope_week
    ON dws_bare_gap_weekly (privacy_tier, scope_id, week_start_cst, topic_cluster);

-- Grain: week_start_cst x scorer_slug x skill_slug x privacy_tier x scope_id x label
-- Strictly separates scored_count from incomplete_evidence_count and error_count.
CREATE TABLE IF NOT EXISTS dws_scorer_trend_weekly (
    week_start_cst            TEXT NOT NULL
                              CHECK (length(week_start_cst) = 10 AND week_start_cst GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    scorer_slug               TEXT NOT NULL,
    skill_slug                TEXT NOT NULL,
    privacy_tier              TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                  TEXT NOT NULL CHECK (
                                  length(trim(scope_id)) > 0
                                  AND (
                                      (privacy_tier = 'public' AND scope_id = 'global_public')
                                      OR (privacy_tier != 'public' AND scope_id != 'global_public')
                                  )
                                  AND (scope_id != 'work_quarantine' OR privacy_tier = 'work')
                              ),
    label                     TEXT NOT NULL,
    scored_count              INTEGER NOT NULL DEFAULT 0 CHECK (typeof(scored_count) = 'integer' AND scored_count >= 0),
    passed_count              INTEGER NOT NULL DEFAULT 0 CHECK (typeof(passed_count) = 'integer' AND passed_count >= 0 AND passed_count <= scored_count),
    incomplete_evidence_count INTEGER NOT NULL DEFAULT 0 CHECK (typeof(incomplete_evidence_count) = 'integer' AND incomplete_evidence_count >= 0),
    error_count               INTEGER NOT NULL DEFAULT 0 CHECK (typeof(error_count) = 'integer' AND error_count >= 0),
    score_sum                 REAL NOT NULL DEFAULT 0.0 CHECK (score_sum >= 0.0),
    refreshed_at_utc_ms       INTEGER NOT NULL CHECK (typeof(refreshed_at_utc_ms) = 'integer' AND refreshed_at_utc_ms >= 0),
    PRIMARY KEY (week_start_cst, scorer_slug, skill_slug, privacy_tier, scope_id, label)
);

CREATE INDEX IF NOT EXISTS idx_dws_scorer_trend_weekly_skill
    ON dws_scorer_trend_weekly (skill_slug, scorer_slug, privacy_tier, scope_id, week_start_cst);

-- =============================================================================
-- LAYER 5: ADS — Read-Only Consumption Views (Anti-Fan-Out, Coverage- & Clock-Gated)
-- =============================================================================

-- 1. Skill version comparison (resolved versions only; exact cross-midnight session dedup; coverage-gated)
CREATE VIEW IF NOT EXISTS v_ads_skill_version_comparison AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_date_cst FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT date(MAX(finished_at_utc_ms) / 1000.0, 'unixepoch', '+8 hours')
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            date('now', '+8 hours')
        ) AS as_of_date_cst
),
daily_agg AS (
    SELECT
        d.skill_version_sk,
        COUNT(DISTINCT d.event_date_cst)         AS active_days,
        SUM(d.exposure_count)                    AS total_exposures,
        SUM(d.error_count)                       AS total_errors,
        SUM(d.session_count)                     AS session_days,
        SUM(d.edit_churn_lines_sum)              AS total_edit_churn_lines,
        SUM(d.token_sum)                         AS total_tokens
    FROM dws_skill_daily AS d
    CROSS JOIN warehouse_as_of AS clk
    WHERE d.event_date_cst <= clk.as_of_date_cst
    GROUP BY d.skill_version_sk
),
exact_sessions AS (
    SELECT
        e.skill_version_sk,
        COUNT(DISTINCT e.session_sk) AS distinct_session_count,
        COUNT(DISTINCT (CAST(e.session_sk AS TEXT) || '|' || e.event_date_cst)) AS exact_session_days
    FROM fact_skill_exposure AS e
    CROSS JOIN warehouse_as_of AS clk
    WHERE e.version_resolution_status = 'resolved'
      AND e.skill_version_sk IS NOT NULL
      AND e.event_date_cst <= clk.as_of_date_cst
    GROUP BY e.skill_version_sk
),
expected_skill_scope AS (
    SELECT
        exp.privacy_tier,
        exp.scope_id,
        COUNT(*) AS expected_device_source_pairs,
        SUM(CASE WHEN dev.collection_status != 'active' THEN 1 ELSE 0 END) AS non_active_expected_pairs
    FROM dim_coverage_expectation AS exp
    INNER JOIN dim_device AS dev
        ON dev.device_id = exp.device_id
    WHERE exp.metric_family = 'skill_exposure'
      AND exp.is_required = 1
    GROUP BY exp.privacy_tier, exp.scope_id
),
version_coverage AS (
    SELECT
        v.skill_version_sk,
        MAX(
            1,
            CAST(
                julianday(
                    MIN(
                        COALESCE(date(v.valid_to_utc_ms / 1000.0, 'unixepoch', '+8 hours'), clk.as_of_date_cst),
                        clk.as_of_date_cst
                    )
                ) - julianday(date(v.valid_from_utc_ms / 1000.0, 'unixepoch', '+8 hours'))
                AS INTEGER
            ) + 1
        ) AS expected_days,
        SUM(CASE WHEN c.coverage_status = 'complete' THEN 1 ELSE 0 END)  AS complete_device_source_day_slots,
        SUM(CASE WHEN c.coverage_status != 'complete' THEN 1 ELSE 0 END) AS non_complete_coverage_rows
    FROM dim_skill_version AS v
    CROSS JOIN warehouse_as_of AS clk
    LEFT JOIN dws_collection_coverage_daily AS c
        ON c.privacy_tier = v.privacy_tier
       AND c.scope_id = v.scope_id
       AND EXISTS (
               SELECT 1
               FROM dim_coverage_expectation AS exp
               INNER JOIN dim_device AS dev
                   ON dev.device_id = exp.device_id
               WHERE exp.privacy_tier = c.privacy_tier
                 AND exp.scope_id = c.scope_id
                 AND exp.device_id = c.device_id
                 AND exp.source_kind = c.source_kind
                 AND exp.metric_family = 'skill_exposure'
                 AND exp.is_required = 1
                 AND dev.collection_status = 'active'
           )
       AND c.event_date_cst >= date(v.valid_from_utc_ms / 1000.0, 'unixepoch', '+8 hours')
       AND c.event_date_cst <= MIN(
               COALESCE(date(v.valid_to_utc_ms / 1000.0, 'unixepoch', '+8 hours'), clk.as_of_date_cst),
               clk.as_of_date_cst
           )
    GROUP BY v.skill_version_sk
)
SELECT
    v.skill_version_sk,
    v.skill_slug,
    v.privacy_tier,
    v.scope_id,
    v.content_sha256,
    v.git_commit_sha,
    v.valid_from_utc_ms,
    v.valid_to_utc_ms,
    v.is_current,
    clk.as_of_date_cst,
    COALESCE(da.active_days, 0)              AS active_days,
    COALESCE(da.total_exposures, 0)          AS total_exposures,
    COALESCE(da.total_errors, 0)             AS total_errors,
    COALESCE(es.exact_session_days, da.session_days, 0) AS session_days,
    COALESCE(es.distinct_session_count, 0)   AS distinct_session_count,
    COALESCE(da.total_edit_churn_lines, 0)   AS total_edit_churn_lines,
    COALESCE(da.total_tokens, 0)             AS total_tokens,
    CASE
        WHEN COALESCE(da.total_exposures, 0) > 0
        THEN CAST(da.total_errors AS REAL) / da.total_exposures
        ELSE NULL
    END                                      AS error_per_exposure_rate,
    CASE
        WHEN COALESCE(da.total_exposures, 0) > 0
        THEN CAST(da.total_edit_churn_lines AS REAL) / da.total_exposures
        ELSE NULL
    END                                      AS churn_per_exposure,
    CASE
        WHEN COALESCE(da.total_exposures, 0) >= 5 THEN 1
        ELSE 0
    END                                      AS sample_sufficient,
    CASE
        WHEN COALESCE(ess.expected_device_source_pairs, 0) > 0
         AND COALESCE(ess.non_active_expected_pairs, 0) = 0
         AND COALESCE(vc.non_complete_coverage_rows, 0) = 0
         AND COALESCE(vc.complete_device_source_day_slots, 0) = COALESCE(ess.expected_device_source_pairs, 0) * vc.expected_days
        THEN 'covered'
        ELSE 'missing_coverage'
    END                                      AS coverage_state,
    CASE
        WHEN COALESCE(da.total_exposures, 0) >= 5 THEN 'sufficient'
        WHEN COALESCE(da.total_exposures, 0) > 0  THEN 'insufficient_n_lt_5'
        WHEN COALESCE(ess.expected_device_source_pairs, 0) > 0
         AND COALESCE(ess.non_active_expected_pairs, 0) = 0
         AND COALESCE(vc.non_complete_coverage_rows, 0) = 0
         AND COALESCE(vc.complete_device_source_day_slots, 0) = COALESCE(ess.expected_device_source_pairs, 0) * vc.expected_days
        THEN 'confirmed_zero_exposures'
        ELSE 'missing_coverage'
    END                                      AS sample_sufficiency_status
FROM dim_skill_version AS v
CROSS JOIN warehouse_as_of AS clk
LEFT JOIN expected_skill_scope AS ess
    ON ess.privacy_tier = v.privacy_tier
   AND ess.scope_id = v.scope_id
LEFT JOIN daily_agg AS da
    ON da.skill_version_sk = v.skill_version_sk
LEFT JOIN exact_sessions AS es
    ON es.skill_version_sk = v.skill_version_sk
LEFT JOIN version_coverage AS vc
    ON vc.skill_version_sk = v.skill_version_sk;

-- 2. 30-day unobserved rule references (OBSERVATIONAL ONLY — NEVER USE FOR AUTO-RETIREMENT)
-- Strict 30-day CST closed window [as_of_date_cst - 29d, as_of_date_cst] (excludes future dates).
-- Verifies ALL required (device_id, source_kind) pairs in dim_coverage_expectation for
-- metric_family IN ('skill_exposure', 'rule_reference') (all session sources + info_flow_event).
CREATE VIEW IF NOT EXISTS v_ads_unobserved_rule_refs_30d AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_date_cst FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT date(MAX(finished_at_utc_ms) / 1000.0, 'unixepoch', '+8 hours')
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            date('now', '+8 hours')
        ) AS as_of_date_cst
),
window_bounds AS (
    SELECT
        date(as_of_date_cst, '-29 days') AS window_start_cst,
        as_of_date_cst                   AS window_end_cst
    FROM warehouse_as_of
),
exposure_refs_30d AS (
    SELECT
        e.rule_id,
        COUNT(*) AS ref_count
    FROM fact_skill_exposure AS e
    CROSS JOIN window_bounds AS wb
    WHERE e.rule_id IS NOT NULL
      AND e.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY e.rule_id
),
info_flow_refs_30d AS (
    SELECT
        f.rule_id,
        COUNT(*) AS ref_count
    FROM fact_info_flow_event AS f
    CROSS JOIN window_bounds AS wb
    WHERE f.rule_id IS NOT NULL
      AND f.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY f.rule_id
),
expected_rule_scope AS (
    SELECT
        exp.privacy_tier,
        exp.scope_id,
        COUNT(*) AS expected_device_source_pairs,
        SUM(CASE WHEN dev.collection_status != 'active' THEN 1 ELSE 0 END) AS non_active_expected_pairs
    FROM dim_coverage_expectation AS exp
    INNER JOIN dim_device AS dev
        ON dev.device_id = exp.device_id
    WHERE exp.metric_family IN ('skill_exposure', 'rule_reference')
      AND exp.is_required = 1
    GROUP BY exp.privacy_tier, exp.scope_id
),
per_device_source_scope_cov_30d AS (
    SELECT
        c.privacy_tier,
        c.scope_id,
        c.device_id,
        c.source_kind,
        COUNT(DISTINCT CASE WHEN c.coverage_status = 'complete' THEN c.event_date_cst END) AS complete_days_30d,
        SUM(CASE WHEN c.coverage_status != 'complete' THEN 1 ELSE 0 END)                   AS non_complete_rows_30d
    FROM dws_collection_coverage_daily AS c
    INNER JOIN dim_coverage_expectation AS exp
        ON exp.privacy_tier = c.privacy_tier
       AND exp.scope_id = c.scope_id
       AND exp.device_id = c.device_id
       AND exp.source_kind = c.source_kind
       AND exp.metric_family IN ('skill_exposure', 'rule_reference')
       AND exp.is_required = 1
    INNER JOIN dim_device AS dev
        ON dev.device_id = exp.device_id
       AND dev.collection_status = 'active'
    CROSS JOIN window_bounds AS wb
    WHERE c.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY c.privacy_tier, c.scope_id, c.device_id, c.source_kind
),
scope_coverage_30d AS (
    SELECT
        privacy_tier,
        scope_id,
        SUM(CASE WHEN complete_days_30d = 30 AND non_complete_rows_30d = 0 THEN 1 ELSE 0 END) AS full_complete_device_source_pairs_30d,
        SUM(non_complete_rows_30d)                                                            AS total_non_complete_rows_30d
    FROM per_device_source_scope_cov_30d
    GROUP BY privacy_tier, scope_id
)
SELECT
    r.rule_id,
    r.skill_slug,
    r.rule_kind,
    r.privacy_tier,
    r.scope_id,
    r.introduced_at_utc_ms,
    wb.window_start_cst,
    wb.window_end_cst,
    COALESCE(e.ref_count, 0) + COALESCE(f.ref_count, 0)      AS observed_refs_30d,
    COALESCE(ers.expected_device_source_pairs, 0)            AS expected_device_source_pairs,
    COALESCE(sc.full_complete_device_source_pairs_30d, 0)    AS full_30d_complete_device_source_pairs,
    CASE
        WHEN COALESCE(ers.expected_device_source_pairs, 0) > 0
         AND COALESCE(ers.non_active_expected_pairs, 0) = 0
         AND COALESCE(sc.full_complete_device_source_pairs_30d, 0) = COALESCE(ers.expected_device_source_pairs, 0)
         AND COALESCE(sc.total_non_complete_rows_30d, 0) = 0
        THEN 'complete_30d'
        ELSE 'unknown_insufficient_coverage'
    END                                                      AS coverage_status,
    CASE
        WHEN COALESCE(ers.expected_device_source_pairs, 0) > 0
         AND COALESCE(ers.non_active_expected_pairs, 0) = 0
         AND COALESCE(sc.full_complete_device_source_pairs_30d, 0) = COALESCE(ers.expected_device_source_pairs, 0)
         AND COALESCE(sc.total_non_complete_rows_30d, 0) = 0
        THEN 1
        ELSE 0
    END                                                      AS unobserved_confirmed,
    0                                                        AS auto_retire_eligible,
    'observational_only_do_not_auto_retire'                  AS retirement_guard_note
FROM dim_rule AS r
CROSS JOIN window_bounds AS wb
LEFT JOIN expected_rule_scope AS ers
    ON ers.privacy_tier = r.privacy_tier
   AND ers.scope_id = r.scope_id
LEFT JOIN exposure_refs_30d AS e
    ON e.rule_id = r.rule_id
LEFT JOIN info_flow_refs_30d AS f
    ON f.rule_id = r.rule_id
LEFT JOIN scope_coverage_30d AS sc
    ON sc.privacy_tier = r.privacy_tier
   AND sc.scope_id = r.scope_id
WHERE r.active_flag = 1
  AND COALESCE(e.ref_count, 0) + COALESCE(f.ref_count, 0) = 0;

-- 3. 60-day zombie skill candidates
-- Aggregated across ALL historical versions of (skill_slug, privacy_tier, scope_id).
-- Requires first appearance older than 60 days from as_of_utc_ms and full 60-day coverage across
-- all required (device_id, source_kind) pairs in dim_coverage_expectation (metric_family = 'skill_exposure').
CREATE VIEW IF NOT EXISTS v_ads_zombie_skills_60d AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_date_cst FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT date(MAX(finished_at_utc_ms) / 1000.0, 'unixepoch', '+8 hours')
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            date('now', '+8 hours')
        ) AS as_of_date_cst,
        COALESCE(
            (SELECT as_of_utc_ms FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT MAX(finished_at_utc_ms)
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)
        ) AS as_of_utc_ms
),
window_bounds AS (
    SELECT
        date(as_of_date_cst, '-59 days')      AS window_start_cst,
        as_of_date_cst                        AS window_end_cst,
        as_of_utc_ms - (60 * 86400000)        AS min_age_cutoff_utc_ms
    FROM warehouse_as_of
),
skill_identity AS (
    SELECT
        v.skill_slug,
        v.privacy_tier,
        v.scope_id,
        MIN(v.valid_from_utc_ms)                                            AS first_seen_valid_from_utc_ms,
        MAX(v.is_current)                                                   AS has_current_version,
        MAX(CASE WHEN v.is_current = 1 THEN v.skill_version_sk END)         AS current_skill_version_sk,
        MAX(CASE WHEN v.is_current = 1 THEN v.content_sha256 END)           AS current_content_sha256,
        COUNT(*)                                                            AS total_version_count
    FROM dim_skill_version AS v
    GROUP BY v.skill_slug, v.privacy_tier, v.scope_id
),
dws_usage_60d AS (
    SELECT
        v.skill_slug,
        v.privacy_tier,
        v.scope_id,
        SUM(d.exposure_count) AS dws_exposures_60d,
        MAX(d.event_date_cst) AS last_dws_exposure_date_cst
    FROM dws_skill_daily AS d
    INNER JOIN dim_skill_version AS v
        ON v.skill_version_sk = d.skill_version_sk
    CROSS JOIN window_bounds AS wb
    WHERE d.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY v.skill_slug, v.privacy_tier, v.scope_id
),
dwd_usage_60d AS (
    SELECT
        e.skill_slug,
        e.privacy_tier,
        e.scope_id,
        COUNT(*)              AS dwd_exposures_60d,
        MAX(e.event_date_cst) AS last_dwd_exposure_date_cst
    FROM fact_skill_exposure AS e
    CROSS JOIN window_bounds AS wb
    WHERE e.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY e.skill_slug, e.privacy_tier, e.scope_id
),
expected_skill_scope AS (
    SELECT
        exp.privacy_tier,
        exp.scope_id,
        COUNT(*) AS expected_device_source_pairs,
        SUM(CASE WHEN dev.collection_status != 'active' THEN 1 ELSE 0 END) AS non_active_expected_pairs
    FROM dim_coverage_expectation AS exp
    INNER JOIN dim_device AS dev
        ON dev.device_id = exp.device_id
    WHERE exp.metric_family = 'skill_exposure'
      AND exp.is_required = 1
    GROUP BY exp.privacy_tier, exp.scope_id
),
per_device_source_scope_cov_60d AS (
    SELECT
        c.privacy_tier,
        c.scope_id,
        c.device_id,
        c.source_kind,
        COUNT(DISTINCT CASE WHEN c.coverage_status = 'complete' THEN c.event_date_cst END) AS complete_days_60d,
        SUM(CASE WHEN c.coverage_status != 'complete' THEN 1 ELSE 0 END)                   AS non_complete_rows_60d
    FROM dws_collection_coverage_daily AS c
    INNER JOIN dim_coverage_expectation AS exp
        ON exp.privacy_tier = c.privacy_tier
       AND exp.scope_id = c.scope_id
       AND exp.device_id = c.device_id
       AND exp.source_kind = c.source_kind
       AND exp.metric_family = 'skill_exposure'
       AND exp.is_required = 1
    INNER JOIN dim_device AS dev
        ON dev.device_id = exp.device_id
       AND dev.collection_status = 'active'
    CROSS JOIN window_bounds AS wb
    WHERE c.event_date_cst BETWEEN wb.window_start_cst AND wb.window_end_cst
    GROUP BY c.privacy_tier, c.scope_id, c.device_id, c.source_kind
),
scope_coverage_60d AS (
    SELECT
        privacy_tier,
        scope_id,
        SUM(CASE WHEN complete_days_60d = 60 AND non_complete_rows_60d = 0 THEN 1 ELSE 0 END) AS full_complete_device_source_pairs_60d,
        SUM(non_complete_rows_60d)                                                            AS total_non_complete_rows_60d
    FROM per_device_source_scope_cov_60d
    GROUP BY privacy_tier, scope_id
)
SELECT
    si.skill_slug,
    si.privacy_tier,
    si.scope_id,
    si.current_skill_version_sk,
    si.current_content_sha256,
    si.total_version_count,
    si.first_seen_valid_from_utc_ms,
    wb.window_start_cst,
    wb.window_end_cst,
    MAX(COALESCE(du.dws_exposures_60d, 0), COALESCE(eu.dwd_exposures_60d, 0)) AS exposures_60d,
    COALESCE(du.last_dws_exposure_date_cst, eu.last_dwd_exposure_date_cst)    AS last_exposure_date_cst,
    COALESCE(ess.expected_device_source_pairs, 0)                             AS expected_device_source_pairs,
    COALESCE(sc.full_complete_device_source_pairs_60d, 0)                     AS full_60d_complete_device_source_pairs,
    CASE
        WHEN COALESCE(ess.expected_device_source_pairs, 0) > 0
         AND COALESCE(ess.non_active_expected_pairs, 0) = 0
         AND COALESCE(sc.full_complete_device_source_pairs_60d, 0) = COALESCE(ess.expected_device_source_pairs, 0)
         AND COALESCE(sc.total_non_complete_rows_60d, 0) = 0
        THEN 1
        ELSE 0
    END                                                                       AS freshness_gate_passed,
    CASE
        WHEN COALESCE(ess.expected_device_source_pairs, 0) > 0
         AND COALESCE(ess.non_active_expected_pairs, 0) = 0
         AND COALESCE(sc.full_complete_device_source_pairs_60d, 0) = COALESCE(ess.expected_device_source_pairs, 0)
         AND COALESCE(sc.total_non_complete_rows_60d, 0) = 0
        THEN 'confirmed_zombie_60d'
        ELSE 'unknown_insufficient_coverage'
    END                                                                       AS zombie_candidate_status
FROM skill_identity AS si
CROSS JOIN window_bounds AS wb
LEFT JOIN expected_skill_scope AS ess
    ON ess.privacy_tier = si.privacy_tier
   AND ess.scope_id = si.scope_id
LEFT JOIN dws_usage_60d AS du
    ON du.skill_slug = si.skill_slug
   AND du.privacy_tier = si.privacy_tier
   AND du.scope_id = si.scope_id
LEFT JOIN dwd_usage_60d AS eu
    ON eu.skill_slug = si.skill_slug
   AND eu.privacy_tier = si.privacy_tier
   AND eu.scope_id = si.scope_id
LEFT JOIN scope_coverage_60d AS sc
    ON sc.privacy_tier = si.privacy_tier
   AND sc.scope_id = si.scope_id
WHERE si.has_current_version = 1
  AND si.first_seen_valid_from_utc_ms <= wb.min_age_cutoff_utc_ms
  AND COALESCE(du.dws_exposures_60d, 0) = 0
  AND COALESCE(eu.dwd_exposures_60d, 0) = 0;

-- 4. Active evolution queue (100% aligned with 8 evaluation_state x 7 deployment_state dual axis)
CREATE VIEW IF NOT EXISTS v_ads_active_evolution_queue AS
SELECT
    eo.outcome_id,
    eo.candidate_id,
    eo.origin_source,
    eo.skill_slug,
    eo.privacy_tier,
    eo.scope_id,
    ib.device_id                                            AS device_id,
    eo.target_kind,
    eo.action_scope,
    eo.requires_owner,
    eo.rule_id,
    eo.evaluation_state,
    eo.deployment_state,
    CASE
        WHEN eo.requires_owner = 1                                                               THEN 'needs_decision'
        WHEN eo.deployment_state IN ('deploy_blocked', 'rollback_blocked', 'rollback_requested') THEN 'needs_decision'
        WHEN eo.evaluation_state IN ('observed', 'confirmed')                                    THEN 'needs_fix'
        WHEN eo.evaluation_state IN ('intervened', 'awaiting_exposure', 'preliminary')           THEN 'needs_verification'
        ELSE 'needs_decision'
    END                                                     AS queue_lane,
    eo.priority_rank,
    eo.min_verification_samples,
    eo.observed_samples,
    CASE
        WHEN eo.min_verification_samples > eo.observed_samples
        THEN eo.min_verification_samples - eo.observed_samples
        ELSE 0
    END                                                     AS samples_remaining,
    CASE
        WHEN eo.deployment_state = 'deployed'
         AND eo.fixed_commit_sha IS NOT NULL
         AND eo.observed_samples >= eo.min_verification_samples
        THEN 1
        ELSE 0
    END                                                     AS verification_ready,
    eo.fixed_commit_sha,
    eo.auto_merge_blocked_by_trial,
    eo.evidence_bundle_id,
    bv.content_sha256                                       AS baseline_sha256,
    tv.content_sha256                                       AS target_sha256,
    eo.observed_at_utc_ms,
    eo.deployed_at_utc_ms,
    eo.trial_deadline_utc_ms,
    eo.trial_deadline_rfc3339,
    eo.trial_period_days,
    eo.verified_at_utc_ms,
    eo.updated_at_utc_ms
FROM fact_evolution_outcome AS eo
LEFT JOIN dwd_evidence_bundle AS b
    ON b.evidence_bundle_id = eo.evidence_bundle_id
LEFT JOIN ods_ingest_batch AS ib
    ON ib.batch_id = b.ingest_batch_id
LEFT JOIN dim_skill_version AS bv
    ON bv.skill_version_sk = eo.baseline_skill_version_sk
LEFT JOIN dim_skill_version AS tv
    ON tv.skill_version_sk = eo.target_skill_version_sk
WHERE eo.closed_at_utc_ms IS NULL
  AND eo.evaluation_state != 'no_action'
  AND NOT (
      eo.evaluation_state = 'verified'
      AND eo.deployment_state = 'deployed'
  )
  AND NOT (
      eo.evaluation_state = 'inconclusive'
      AND eo.deployment_state = 'reverted'
  );

-- 5. Meta-RSI Self-Observability Health View (Strict UTC-ms as_of replay; separate pre-aggregated CTEs per fact grain)
CREATE VIEW IF NOT EXISTS v_ads_rsi_meta_health AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_utc_ms FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT MAX(finished_at_utc_ms)
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            0
        ) AS as_of_utc_ms,
        COALESCE(
            (SELECT as_of_date_cst FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT date(MAX(finished_at_utc_ms) / 1000.0, 'unixepoch', '+8 hours')
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            '1970-01-01'
        ) AS as_of_date_cst
),
scopes AS (
    SELECT privacy_tier, scope_id FROM fact_candidate
    UNION
    SELECT privacy_tier, scope_id FROM fact_evolution_outcome
    UNION
    SELECT j.privacy_tier, j.scope_id
    FROM fact_scorer_judgement AS j
    JOIN dwd_evidence_bundle AS b ON b.evidence_bundle_id = j.evidence_bundle_id
    WHERE j.is_revoked = 0 AND b.is_revoked = 0
    UNION
    SELECT privacy_tier, scope_id FROM fact_jev_observation
),
cand_agg AS (
    SELECT
        c.privacy_tier,
        c.scope_id,
        COUNT(*)                                                                                       AS total_candidates,
        SUM(CASE WHEN c.promoted_at_utc_ms IS NOT NULL AND c.promoted_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS promoted_candidates,
        SUM(CASE WHEN c.owner_decision IN ('merged', 'approved') AND c.owner_decided_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS accepted_candidates,
        SUM(CASE WHEN c.owner_decision = 'rejected' AND c.owner_decided_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS rejected_candidates,
        SUM(CASE WHEN c.expired_at_utc_ms IS NOT NULL AND c.expired_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS expired_candidates,
        SUM(c.duration_ms)                                                                             AS candidate_duration_ms_sum,
        SUM(c.cost_usd)                                                                                AS candidate_cost_usd_sum,
        SUM(c.token_count)                                                                             AS candidate_token_sum
    FROM fact_candidate AS c
    CROSS JOIN warehouse_as_of AS clk
    WHERE c.discovered_at_utc_ms <= clk.as_of_utc_ms
    GROUP BY c.privacy_tier, c.scope_id
),
outcome_as_of_state AS (
    -- Reconstruct historical Outcome state strictly from immutable initial state ('observed'/'unchanged') + fact_outcome_event <= as_of_utc_ms (NEVER falls back to mutable current snapshot!)
    SELECT
        eo.outcome_id,
        eo.privacy_tier,
        eo.scope_id,
        COALESCE(
            (
                SELECT ev.to_evaluation_state
                FROM fact_outcome_event AS ev
                WHERE ev.outcome_id = eo.outcome_id
                  AND ev.occurred_at_utc_ms <= clk.as_of_utc_ms
                ORDER BY ev.event_seq DESC
                LIMIT 1
            ),
            'observed'
        ) AS eval_state_as_of,
        COALESCE(
            (
                SELECT ev.to_deployment_state
                FROM fact_outcome_event AS ev
                WHERE ev.outcome_id = eo.outcome_id
                  AND ev.occurred_at_utc_ms <= clk.as_of_utc_ms
                ORDER BY ev.event_seq DESC
                LIMIT 1
            ),
            'unchanged'
        ) AS deploy_state_as_of
    FROM fact_evolution_outcome AS eo
    CROSS JOIN warehouse_as_of AS clk
    WHERE eo.observed_at_utc_ms <= clk.as_of_utc_ms
),
outcome_agg AS (
    SELECT
        os.privacy_tier,
        os.scope_id,
        COUNT(*)                                                                                   AS total_outcomes,
        SUM(CASE WHEN os.deploy_state_as_of IN ('deployed', 'reverted') THEN 1 ELSE 0 END)         AS ever_deployed_outcomes,
        SUM(CASE WHEN os.deploy_state_as_of = 'reverted' THEN 1 ELSE 0 END)                        AS reverted_outcomes,
        SUM(CASE WHEN os.eval_state_as_of = 'verified' AND os.deploy_state_as_of = 'deployed' THEN 1 ELSE 0 END) AS verified_outcomes
    FROM outcome_as_of_state AS os
    GROUP BY os.privacy_tier, os.scope_id
),
judge_agg AS (
    SELECT
        j.privacy_tier,
        j.scope_id,
        COUNT(*)                                                                 AS total_judgements,
        SUM(CASE WHEN j.judge_tier = 'L15_jev' THEN 1 ELSE 0 END)                AS jev_judgements,
        SUM(CASE WHEN j.judge_tier = 'L15_jev' AND j.jev_band = 'grey_zone' THEN 1 ELSE 0 END) AS grey_zone_jev_judgements,
        SUM(CASE WHEN j.owner_review_status IN ('confirmed', 'overridden') AND j.owner_reviewed_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS owner_reviewed_judgements,
        SUM(CASE WHEN j.owner_review_status = 'confirmed' AND j.owner_reviewed_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS owner_agreed_judgements,
        SUM(j.latency_ms)                                                        AS judge_latency_ms_sum,
        SUM(j.cost_usd)                                                          AS judge_cost_usd_sum,
        SUM(j.token_count)                                                       AS judge_token_sum
    FROM fact_scorer_judgement AS j
    JOIN dwd_evidence_bundle AS b ON b.evidence_bundle_id = j.evidence_bundle_id
    CROSS JOIN warehouse_as_of AS clk
    WHERE j.occurred_at_utc_ms <= clk.as_of_utc_ms
      AND j.is_revoked = 0
      AND b.is_revoked = 0
    GROUP BY j.privacy_tier, j.scope_id
),
jev_obs_agg AS (
    SELECT
        o.privacy_tier,
        o.scope_id,
        COUNT(*)                                                                 AS ext_jev_observations,
        SUM(CASE WHEN o.jev_band = 'grey_zone' THEN 1 ELSE 0 END)                AS ext_grey_zone_observations,
        SUM(CASE WHEN o.owner_review_status IN ('confirmed', 'overridden') AND o.owner_reviewed_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS ext_owner_reviewed,
        SUM(CASE WHEN o.owner_review_status = 'confirmed' AND o.owner_reviewed_at_utc_ms <= clk.as_of_utc_ms THEN 1 ELSE 0 END) AS ext_owner_agreed
    FROM fact_jev_observation AS o
    CROSS JOIN warehouse_as_of AS clk
    WHERE o.occurred_at_utc_ms <= clk.as_of_utc_ms
    GROUP BY o.privacy_tier, o.scope_id
)
SELECT
    s.privacy_tier,
    s.scope_id,
    clk.as_of_utc_ms,
    clk.as_of_date_cst,
    COALESCE(ca.total_candidates, 0)                                             AS total_candidates,
    COALESCE(ca.promoted_candidates, 0)                                          AS promoted_candidates,
    COALESCE(ca.accepted_candidates, 0)                                          AS accepted_candidates,
    COALESCE(ca.rejected_candidates, 0)                                          AS rejected_candidates,
    COALESCE(ca.expired_candidates, 0)                                           AS expired_candidates,
    CASE
        WHEN COALESCE(ca.accepted_candidates, 0) + COALESCE(ca.rejected_candidates, 0) > 0
        THEN CAST(ca.accepted_candidates AS REAL) / (ca.accepted_candidates + ca.rejected_candidates)
        ELSE NULL
    END                                                                          AS candidate_acceptance_rate,
    COALESCE(oa.ever_deployed_outcomes, 0)                                       AS ever_deployed_outcomes,
    COALESCE(oa.reverted_outcomes, 0)                                            AS reverted_outcomes,
    COALESCE(oa.verified_outcomes, 0)                                            AS verified_outcomes,
    CASE
        WHEN COALESCE(oa.ever_deployed_outcomes, 0) > 0
        THEN CAST(oa.reverted_outcomes AS REAL) / oa.ever_deployed_outcomes
        ELSE NULL
    END                                                                          AS deployment_rollback_rate,
    COALESCE(ja.total_judgements, 0)                                             AS total_judgements,
    COALESCE(ja.jev_judgements, 0) + COALESCE(jo.ext_jev_observations, 0)        AS jev_judgements,
    COALESCE(ja.grey_zone_jev_judgements, 0) + COALESCE(jo.ext_grey_zone_observations, 0) AS grey_zone_judgements,
    CASE
        WHEN COALESCE(ja.jev_judgements, 0) + COALESCE(jo.ext_jev_observations, 0) > 0
        THEN CAST(COALESCE(ja.grey_zone_jev_judgements, 0) + COALESCE(jo.ext_grey_zone_observations, 0) AS REAL)
             / (COALESCE(ja.jev_judgements, 0) + COALESCE(jo.ext_jev_observations, 0))
        ELSE NULL
    END                                                                          AS grey_zone_escalation_rate,
    COALESCE(ja.owner_reviewed_judgements, 0) + COALESCE(jo.ext_owner_reviewed, 0) AS owner_reviewed_judgements,
    CASE
        WHEN COALESCE(ja.owner_reviewed_judgements, 0) + COALESCE(jo.ext_owner_reviewed, 0) > 0
        THEN CAST(COALESCE(ja.owner_agreed_judgements, 0) + COALESCE(jo.ext_owner_agreed, 0) AS REAL)
             / (COALESCE(ja.owner_reviewed_judgements, 0) + COALESCE(jo.ext_owner_reviewed, 0))
        ELSE NULL
    END                                                                          AS owner_judge_agreement_rate,
    COALESCE(ca.candidate_duration_ms_sum, 0) + COALESCE(ja.judge_latency_ms_sum, 0) AS total_duration_ms,
    COALESCE(ca.candidate_cost_usd_sum, 0.0) + COALESCE(ja.judge_cost_usd_sum, 0.0)  AS total_cost_usd,
    COALESCE(ca.candidate_token_sum, 0) + COALESCE(ja.judge_token_sum, 0)        AS total_tokens
FROM scopes AS s
CROSS JOIN warehouse_as_of AS clk
LEFT JOIN cand_agg AS ca
    ON ca.privacy_tier = s.privacy_tier AND ca.scope_id = s.scope_id
LEFT JOIN outcome_agg AS oa
    ON oa.privacy_tier = s.privacy_tier AND oa.scope_id = s.scope_id
LEFT JOIN judge_agg AS ja
    ON ja.privacy_tier = s.privacy_tier AND ja.scope_id = s.scope_id
LEFT JOIN jev_obs_agg AS jo
    ON jo.privacy_tier = s.privacy_tier AND jo.scope_id = s.scope_id;

-- 6. Jev Grey-Zone Queue (Strict as_of_utc_ms replay; unions RSI judgements + external Falcon observations; explicit owner_review_status dequeue)
CREATE VIEW IF NOT EXISTS v_ads_jev_grey_zone_queue AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_utc_ms FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT MAX(finished_at_utc_ms)
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            0
        ) AS as_of_utc_ms
),
unreviewed_grey AS (
    SELECT
        'rsi_scorer_judgement' AS record_origin,
        j.privacy_tier,
        j.scope_id,
        j.jev_fingerprint_sha256,
        j.scorer_slug          AS source_or_scorer,
        j.skill_slug,
        j.jev_confidence       AS confidence,
        j.jev_margin           AS margin,
        j.occurred_at_utc_ms,
        j.jev_request_id,
        j.evidence_bundle_id
    FROM fact_scorer_judgement AS j
    JOIN dwd_evidence_bundle AS b ON b.evidence_bundle_id = j.evidence_bundle_id
    CROSS JOIN warehouse_as_of AS clk
    WHERE j.is_revoked = 0
      AND b.is_revoked = 0
      AND j.judge_tier = 'L15_jev'
      AND j.jev_band = 'grey_zone'
      AND j.jev_fingerprint_sha256 IS NOT NULL
      AND j.occurred_at_utc_ms <= clk.as_of_utc_ms
      AND (j.owner_review_status = 'unreviewed' OR j.owner_reviewed_at_utc_ms > clk.as_of_utc_ms)
    UNION ALL
    SELECT
        'external_falcon_jev'  AS record_origin,
        o.privacy_tier,
        o.scope_id,
        o.jev_fingerprint_sha256,
        o.source_name          AS source_or_scorer,
        o.skill_slug,
        o.confidence,
        o.margin,
        o.occurred_at_utc_ms,
        o.jev_request_id,
        NULL                   AS evidence_bundle_id
    FROM fact_jev_observation AS o
    CROSS JOIN warehouse_as_of AS clk
    WHERE o.jev_band = 'grey_zone'
      AND o.occurred_at_utc_ms <= clk.as_of_utc_ms
      AND (o.owner_review_status = 'unreviewed' OR o.owner_reviewed_at_utc_ms > clk.as_of_utc_ms)
)
SELECT
    u.record_origin,
    u.privacy_tier,
    u.scope_id,
    u.jev_fingerprint_sha256,
    u.source_or_scorer,
    u.skill_slug,
    COUNT(*)                        AS recurrence_count,
    AVG(u.confidence)               AS avg_confidence,
    AVG(u.margin)                   AS avg_margin,
    MAX(u.occurred_at_utc_ms)       AS latest_occurred_at_utc_ms,
    (
        SELECT u2.jev_request_id
        FROM unreviewed_grey AS u2
        WHERE u2.record_origin = u.record_origin
          AND u2.privacy_tier = u.privacy_tier
          AND u2.scope_id = u.scope_id
          AND u2.jev_fingerprint_sha256 = u.jev_fingerprint_sha256
          AND u2.source_or_scorer = u.source_or_scorer
          AND u2.skill_slug = u.skill_slug
        ORDER BY u2.occurred_at_utc_ms DESC, u2.jev_request_id DESC
        LIMIT 1
    )                               AS latest_jev_request_id,
    (
        SELECT u2.evidence_bundle_id
        FROM unreviewed_grey AS u2
        WHERE u2.record_origin = u.record_origin
          AND u2.privacy_tier = u.privacy_tier
          AND u2.scope_id = u.scope_id
          AND u2.jev_fingerprint_sha256 = u.jev_fingerprint_sha256
          AND u2.source_or_scorer = u.source_or_scorer
          AND u2.skill_slug = u.skill_slug
        ORDER BY u2.occurred_at_utc_ms DESC, u2.jev_request_id DESC
        LIMIT 1
    )                               AS latest_evidence_bundle_id
FROM unreviewed_grey AS u
GROUP BY u.record_origin, u.privacy_tier, u.scope_id, u.jev_fingerprint_sha256, u.source_or_scorer, u.skill_slug
ORDER BY recurrence_count DESC, latest_occurred_at_utc_ms DESC;

-- 7. Shadow Rule Readiness View (Live-policy evaluator against active ods_tuning_config & active rules; strict as_of_utc_ms time-travel over immutable observations & monotonic recorded_at_utc_ms labels; CST start & bounded graduation window derived from immutable dim_shadow_trial.started_at_utc_ms)
CREATE VIEW IF NOT EXISTS v_ads_shadow_rule_readiness AS
WITH warehouse_as_of AS (
    SELECT
        COALESCE(
            (SELECT as_of_utc_ms FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT MAX(finished_at_utc_ms)
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            0
        ) AS as_of_utc_ms,
        COALESCE(
            (SELECT as_of_date_cst FROM ods_warehouse_clock WHERE clock_id = 1),
            (SELECT date(MAX(finished_at_utc_ms) / 1000.0, 'unixepoch', '+8 hours')
             FROM ods_ingest_batch
             WHERE status = 'committed' AND finished_at_utc_ms IS NOT NULL),
            '1970-01-01'
        ) AS as_of_date_cst
),
label_as_of AS (
    SELECT
        le.shadow_eval_sk,
        le.confirmed_true_positive,
        le.confirmed_false_positive,
        le.missed_signal_flagged
    FROM fact_shadow_label_event AS le
    CROSS JOIN warehouse_as_of AS clk
    WHERE le.recorded_at_utc_ms <= clk.as_of_utc_ms
      AND le.label_seq = (
          SELECT MAX(le2.label_seq)
          FROM fact_shadow_label_event AS le2
          WHERE le2.shadow_eval_sk = le.shadow_eval_sk
            AND le2.recorded_at_utc_ms <= clk.as_of_utc_ms
      )
),
trial_bounds AS (
    SELECT
        st.trial_id,
        st.rule_id,
        st.rule_version_sha256,
        st.privacy_tier,
        st.scope_id,
        st.started_at_utc_ms,
        date(st.started_at_utc_ms / 1000.0, 'unixepoch', '+8 hours') AS started_date_cst,
        date(st.started_at_utc_ms / 1000.0, 'unixepoch', '+8 hours', '+' || (cfg.max_shadow_days - 1) || ' days') AS max_window_end_cst
    FROM dim_shadow_trial AS st
    INNER JOIN ods_tuning_config AS cfg
        ON cfg.config_row_id = 1
),
shadow_obs AS (
    SELECT
        se.shadow_eval_sk,
        se.trial_id,
        se.would_block,
        se.occurred_at_utc_ms,
        date(se.occurred_at_utc_ms / 1000.0, 'unixepoch', '+8 hours') AS obs_date_cst
    FROM fact_shadow_evaluation AS se
    CROSS JOIN warehouse_as_of AS clk
    WHERE se.occurred_at_utc_ms <= clk.as_of_utc_ms
      AND se.is_revoked = 0
),
shadow_agg AS (
    SELECT
        so.trial_id,
        -- Graduation evidence strictly bounded to BOTH lower and upper bounds [started_date_cst, max_window_end_cst]
        COUNT(DISTINCT CASE WHEN so.obs_date_cst BETWEEN tb.started_date_cst AND tb.max_window_end_cst THEN so.obs_date_cst END) AS grad_shadow_days,
        SUM(CASE WHEN so.obs_date_cst BETWEEN tb.started_date_cst AND tb.max_window_end_cst THEN so.would_block ELSE 0 END) AS grad_would_block_count,
        SUM(CASE WHEN so.obs_date_cst BETWEEN tb.started_date_cst AND tb.max_window_end_cst AND so.would_block = 1 AND la.confirmed_true_positive = 1 THEN 1 ELSE 0 END) AS grad_tp_count,
        SUM(CASE WHEN so.obs_date_cst BETWEEN tb.started_date_cst AND tb.max_window_end_cst AND so.would_block = 1 AND la.confirmed_false_positive = 1 THEN 1 ELSE 0 END) AS grad_fp_count,
        SUM(CASE WHEN so.obs_date_cst BETWEEN tb.started_date_cst AND tb.max_window_end_cst AND COALESCE(la.missed_signal_flagged, 0) = 1 THEN 1 ELSE 0 END) AS grad_missed_signal_count,
        -- Full-lifetime & rolling zero-hit telemetry for continuous demotion checks (starting at or after started_date_cst)
        COUNT(DISTINCT CASE WHEN so.obs_date_cst >= tb.started_date_cst THEN so.obs_date_cst END) AS shadow_days,
        COUNT(*)                                                                 AS total_observations,
        SUM(so.would_block)                                                      AS would_block_count,
        SUM(CASE WHEN so.would_block = 1 AND la.confirmed_true_positive = 1 THEN 1 ELSE 0 END) AS tp_count,
        SUM(CASE WHEN so.would_block = 1 AND la.confirmed_false_positive = 1 THEN 1 ELSE 0 END) AS fp_count,
        SUM(CASE WHEN so.would_block = 1 AND la.confirmed_true_positive = 1 AND so.obs_date_cst >= tb.started_date_cst AND so.obs_date_cst >= date(clk.as_of_date_cst, '-' || (cfg.demote_zero_hit_days - 1) || ' days') THEN 1 ELSE 0 END) AS rolling_tp_count,
        COUNT(DISTINCT CASE WHEN so.obs_date_cst >= tb.started_date_cst AND so.obs_date_cst >= date(clk.as_of_date_cst, '-' || (cfg.demote_zero_hit_days - 1) || ' days') THEN so.obs_date_cst END) AS rolling_observed_days,
        SUM(CASE WHEN COALESCE(la.missed_signal_flagged, 0) = 1 THEN 1 ELSE 0 END) AS missed_signal_count
    FROM shadow_obs AS so
    INNER JOIN trial_bounds AS tb
        ON tb.trial_id = so.trial_id
    CROSS JOIN warehouse_as_of AS clk
    INNER JOIN ods_tuning_config AS cfg
        ON cfg.config_row_id = 1
    LEFT JOIN label_as_of AS la
        ON la.shadow_eval_sk = so.shadow_eval_sk
    WHERE so.occurred_at_utc_ms >= tb.started_at_utc_ms
    GROUP BY so.trial_id
)
SELECT
    tb.rule_id,
    r.skill_slug,
    r.rule_kind,
    tb.rule_version_sha256,
    tb.trial_id,
    tb.privacy_tier,
    tb.scope_id,
    clk.as_of_utc_ms,
    clk.as_of_date_cst,
    tb.started_date_cst,
    MAX(0, CAST(julianday(clk.as_of_date_cst) - julianday(tb.started_date_cst) AS INTEGER) + 1) AS elapsed_calendar_days,
    COALESCE(sa.shadow_days, 0)                                                  AS shadow_days,
    COALESCE(sa.total_observations, 0)                                           AS total_observations,
    COALESCE(sa.would_block_count, 0)                                            AS would_block_count,
    COALESCE(sa.tp_count, 0)                                                     AS tp_count,
    COALESCE(sa.fp_count, 0)                                                     AS fp_count,
    COALESCE(sa.rolling_tp_count, 0)                                             AS rolling_tp_count,
    COALESCE(sa.rolling_observed_days, 0)                                        AS rolling_observed_days,
    COALESCE(sa.missed_signal_count, 0)                                          AS missed_signal_count,
    CASE
        WHEN (COALESCE(sa.tp_count, 0) + COALESCE(sa.fp_count, 0)) > 0
        THEN CAST(sa.tp_count AS REAL) / (sa.tp_count + sa.fp_count)
        ELSE NULL
    END                                                                          AS precision_rate,
    CASE
        WHEN (COALESCE(sa.tp_count, 0) + COALESCE(sa.fp_count, 0)) > 0
        THEN CAST(sa.fp_count AS REAL) / (sa.tp_count + sa.fp_count)
        ELSE NULL
    END                                                                          AS false_positive_rate,
    CASE
        WHEN (
             COALESCE(sa.shadow_days, 0) >= cfg.min_shadow_days
             AND (COALESCE(sa.tp_count, 0) + COALESCE(sa.fp_count, 0)) >= cfg.min_shadow_samples
             AND (CAST(sa.fp_count AS REAL) / (sa.tp_count + sa.fp_count)) > cfg.demote_fp_rate
         )
         OR (
             COALESCE(sa.rolling_observed_days, 0) >= cfg.demote_zero_hit_days
             AND COALESCE(sa.rolling_tp_count, 0) = 0
         )
        THEN 'demote_candidate'
        -- Initial graduation strictly evaluates ONLY observations within [started_date_cst, max_window_end_cst]
        WHEN COALESCE(sa.grad_shadow_days, 0) >= cfg.min_shadow_days
         AND COALESCE(sa.grad_would_block_count, 0) >= cfg.min_shadow_samples
         AND (COALESCE(sa.grad_tp_count, 0) + COALESCE(sa.grad_fp_count, 0)) >= cfg.min_shadow_samples
         AND (CAST(sa.grad_tp_count AS REAL) / (sa.grad_tp_count + sa.grad_fp_count)) >= cfg.min_shadow_precision
         AND (CAST(sa.grad_fp_count AS REAL) / (sa.grad_tp_count + sa.grad_fp_count)) <= cfg.max_shadow_fp_rate
         AND COALESCE(sa.grad_missed_signal_count, 0) = 0
        THEN 'promote_ready'
        WHEN MAX(0, CAST(julianday(clk.as_of_date_cst) - julianday(tb.started_date_cst) AS INTEGER) + 1) >= cfg.max_shadow_days
        THEN 'demote_candidate'
        ELSE 'keep_shadow'
    END                                                                          AS shadow_status
FROM trial_bounds AS tb
INNER JOIN dim_rule AS r
    ON r.rule_id = tb.rule_id
   AND r.privacy_tier = tb.privacy_tier
   AND r.scope_id = tb.scope_id
CROSS JOIN warehouse_as_of AS clk
INNER JOIN ods_tuning_config AS cfg
    ON cfg.config_row_id = 1
LEFT JOIN shadow_agg AS sa
    ON sa.trial_id = tb.trial_id
WHERE r.active_flag = 1
  AND tb.started_at_utc_ms <= clk.as_of_utc_ms;

-- Deterministic workflow/CI incident facts are sourced from sanitized info-flow events.
-- One row per natural event; occurrence identity remains available to the discovery layer.
CREATE VIEW IF NOT EXISTS v_ads_workflow_incidents AS
SELECT
    device_id,
    flow_event_natural_id,
    anomaly_kind,
    severity,
    privacy_tier,
    scope_id,
    event_date_cst,
    occurred_at_utc_ms,
    ingested_at_utc_ms,
    evidence_bundle_id,
    channel_name,
    rule_id
FROM fact_info_flow_event
WHERE anomaly_kind IN (
    'authorization_overrun', 'review_fail_storm', 'goal_reopen_after_done',
    'simple_request_missing_intent', 'ci_startup_failure', 'full_review_fallback'
);

-- Isolated attribution rebuilds are append-only snapshots. Canonical facts and DWS stay untouched.
CREATE TABLE IF NOT EXISTS rsi_attribution_rebuild_run (
    run_id                       TEXT PRIMARY KEY CHECK (length(trim(run_id)) > 0),
    target_attribution_version   TEXT NOT NULL UNIQUE CHECK (length(trim(target_attribution_version)) > 0),
    source_attribution_version   TEXT NOT NULL,
    status                       TEXT NOT NULL CHECK (status IN ('verified')),
    exposure_count               INTEGER NOT NULL CHECK (typeof(exposure_count) = 'integer' AND exposure_count >= 0),
    verified_count               INTEGER NOT NULL CHECK (typeof(verified_count) = 'integer' AND verified_count >= 0),
    legacy_unverified_count      INTEGER NOT NULL CHECK (typeof(legacy_unverified_count) = 'integer' AND legacy_unverified_count >= 0),
    ambiguous_count              INTEGER NOT NULL CHECK (typeof(ambiguous_count) = 'integer' AND ambiguous_count >= 0),
    failed_execution_count       INTEGER NOT NULL CHECK (typeof(failed_execution_count) = 'integer' AND failed_execution_count >= 0),
    unconfirmed_error_count      INTEGER NOT NULL CHECK (typeof(unconfirmed_error_count) = 'integer' AND unconfirmed_error_count >= 0),
    dws_row_count                INTEGER NOT NULL CHECK (typeof(dws_row_count) = 'integer' AND dws_row_count >= 0),
    dws_error_count              INTEGER NOT NULL CHECK (typeof(dws_error_count) = 'integer' AND dws_error_count >= 0),
    content_sha256               TEXT NOT NULL CHECK (length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'),
    summary_json                 TEXT NOT NULL CHECK (json_valid(summary_json) = 1 AND json_type(summary_json) = 'object'),
    created_at_utc_ms            INTEGER NOT NULL CHECK (typeof(created_at_utc_ms) = 'integer' AND created_at_utc_ms >= 0)
);

CREATE TABLE IF NOT EXISTS rsi_attribution_rebuild_snapshot (
    target_attribution_version TEXT NOT NULL REFERENCES rsi_attribution_rebuild_run(target_attribution_version),
    skill_exposure_sk          INTEGER NOT NULL REFERENCES fact_skill_exposure(skill_exposure_sk),
    source_attribution_version TEXT NOT NULL,
    exposure_evidence_kind     TEXT NOT NULL CHECK (exposure_evidence_kind IN ('text_mention', 'doc_read', 'skill_invocation', 'script_execution')),
    attribution_status         TEXT NOT NULL CHECK (attribution_status IN ('verified', 'unknown')),
    verification_reason        TEXT CHECK (verification_reason IS NULL OR verification_reason IN ('legacy_unverified', 'ambiguous_target')),
    verified_execution_count   INTEGER NOT NULL CHECK (typeof(verified_execution_count) = 'integer' AND verified_execution_count >= 0),
    failed_execution_count     INTEGER NOT NULL CHECK (typeof(failed_execution_count) = 'integer' AND failed_execution_count >= 0),
    unconfirmed_error_count    INTEGER NOT NULL CHECK (typeof(unconfirmed_error_count) = 'integer' AND unconfirmed_error_count >= 0),
    error_count                INTEGER NOT NULL CHECK (typeof(error_count) = 'integer' AND error_count >= 0),
    PRIMARY KEY (target_attribution_version, skill_exposure_sk),
    CHECK (
        (attribution_status = 'verified' AND verification_reason IS NULL)
        OR (attribution_status = 'unknown' AND verification_reason IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS rsi_attribution_rebuild_dws_snapshot (
    target_attribution_version   TEXT NOT NULL REFERENCES rsi_attribution_rebuild_run(target_attribution_version),
    event_date_cst               TEXT NOT NULL,
    device_id                    TEXT NOT NULL,
    skill_version_sk             INTEGER NOT NULL,
    model_harness_sk             INTEGER NOT NULL,
    privacy_tier                 TEXT NOT NULL CHECK (privacy_tier IN ('work', 'single_repo', 'public')),
    scope_id                     TEXT NOT NULL,
    exposure_count               INTEGER NOT NULL CHECK (typeof(exposure_count) = 'integer' AND exposure_count >= 0),
    skill_md_exposure_count      INTEGER NOT NULL CHECK (typeof(skill_md_exposure_count) = 'integer' AND skill_md_exposure_count >= 0),
    reference_exposure_count     INTEGER NOT NULL CHECK (typeof(reference_exposure_count) = 'integer' AND reference_exposure_count >= 0),
    script_exposure_count        INTEGER NOT NULL CHECK (typeof(script_exposure_count) = 'integer' AND script_exposure_count >= 0),
    verified_execution_count     INTEGER NOT NULL CHECK (typeof(verified_execution_count) = 'integer' AND verified_execution_count >= 0),
    failed_execution_count       INTEGER NOT NULL CHECK (typeof(failed_execution_count) = 'integer' AND failed_execution_count >= 0),
    text_mention_count           INTEGER NOT NULL CHECK (typeof(text_mention_count) = 'integer' AND text_mention_count >= 0),
    doc_read_count               INTEGER NOT NULL CHECK (typeof(doc_read_count) = 'integer' AND doc_read_count >= 0),
    unconfirmed_error_count      INTEGER NOT NULL CHECK (typeof(unconfirmed_error_count) = 'integer' AND unconfirmed_error_count >= 0),
    error_count                  INTEGER NOT NULL CHECK (typeof(error_count) = 'integer' AND error_count >= 0),
    session_count                INTEGER NOT NULL CHECK (typeof(session_count) = 'integer' AND session_count >= 0),
    edit_churn_lines_sum         INTEGER NOT NULL CHECK (typeof(edit_churn_lines_sum) = 'integer' AND edit_churn_lines_sum >= 0),
    token_sum                    INTEGER NOT NULL CHECK (typeof(token_sum) = 'integer' AND token_sum >= 0),
    PRIMARY KEY (
        target_attribution_version, event_date_cst, device_id, skill_version_sk,
        model_harness_sk, privacy_tier, scope_id
    )
);

CREATE TABLE IF NOT EXISTS rsi_attribution_rebuild_lineage (
    run_id                       TEXT NOT NULL REFERENCES rsi_attribution_rebuild_run(run_id),
    target_attribution_version   TEXT NOT NULL,
    skill_exposure_sk            INTEGER NOT NULL REFERENCES fact_skill_exposure(skill_exposure_sk),
    legacy_attribution_version   TEXT NOT NULL,
    rebuilt_attribution_version  TEXT NOT NULL,
    attribution_status           TEXT NOT NULL CHECK (attribution_status IN ('verified', 'unknown')),
    verification_reason          TEXT CHECK (verification_reason IS NULL OR verification_reason IN ('legacy_unverified', 'ambiguous_target')),
    PRIMARY KEY (run_id, skill_exposure_sk),
    FOREIGN KEY (target_attribution_version, skill_exposure_sk)
        REFERENCES rsi_attribution_rebuild_snapshot(target_attribution_version, skill_exposure_sk)
);

CREATE TABLE IF NOT EXISTS rsi_attribution_active_version (
    singleton_id                 INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    active_attribution_version   TEXT,
    active_run_id                TEXT REFERENCES rsi_attribution_rebuild_run(run_id)
);

INSERT OR IGNORE INTO rsi_attribution_active_version (singleton_id, active_attribution_version, active_run_id)
VALUES (1, NULL, NULL);

CREATE TABLE IF NOT EXISTS rsi_attribution_activation_history (
    activation_sk                INTEGER PRIMARY KEY AUTOINCREMENT,
    action                       TEXT NOT NULL CHECK (action IN ('activate', 'rollback')),
    run_id                       TEXT NOT NULL REFERENCES rsi_attribution_rebuild_run(run_id),
    attribution_version          TEXT NOT NULL,
    previous_attribution_version TEXT,
    previous_run_id              TEXT,
    occurred_at_utc_ms           INTEGER NOT NULL CHECK (typeof(occurred_at_utc_ms) = 'integer' AND occurred_at_utc_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_rsi_attribution_activation_run
    ON rsi_attribution_activation_history (run_id, activation_sk);

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_run_no_update
BEFORE UPDATE ON rsi_attribution_rebuild_run
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild runs are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_run_no_delete
BEFORE DELETE ON rsi_attribution_rebuild_run
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild runs are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_snapshot_no_update
BEFORE UPDATE ON rsi_attribution_rebuild_snapshot
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild snapshots are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_snapshot_no_delete
BEFORE DELETE ON rsi_attribution_rebuild_snapshot
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild snapshots are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_dws_no_update
BEFORE UPDATE ON rsi_attribution_rebuild_dws_snapshot
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution DWS snapshots are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_dws_no_delete
BEFORE DELETE ON rsi_attribution_rebuild_dws_snapshot
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution DWS snapshots are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_lineage_no_update
BEFORE UPDATE ON rsi_attribution_rebuild_lineage
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild lineage is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_rebuild_lineage_no_delete
BEFORE DELETE ON rsi_attribution_rebuild_lineage
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution rebuild lineage is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_activation_history_no_update
BEFORE UPDATE ON rsi_attribution_activation_history
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution activation history is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsi_attribution_activation_history_no_delete
BEFORE DELETE ON rsi_attribution_activation_history
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'attribution activation history is append-only');
END;

PRAGMA user_version = 2;
