"""Legacy six-value CHECK upgrades preserve live views and atomicity."""

from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from rsi_warehouse import WarehouseStore


SCHEMA = Path(__file__).resolve().parents[3] / "rsi" / "warehouse" / "schema.sql"
NEW_KINDS = (
    "authorization_overrun", "review_fail_storm", "goal_reopen_after_done",
    "simple_request_missing_intent", "ci_startup_failure", "full_review_fallback",
)


class TestInfoFlowMigration(unittest.TestCase):
    def _legacy_store(self, root: Path) -> WarehouseStore:
        # The fact table's original six-value CHECK is the 9788558 contract.
        ddl = re.sub(
            r"CHECK \(anomaly_kind IN \(.*?\)\)",
            "CHECK (anomaly_kind IN ('missed_reply','duplicate_push','summary_mismatch',"
            "'ring5_escape','routing_miss','stale_feed'))",
            SCHEMA.read_text(encoding="utf-8"), count=1, flags=re.DOTALL,
        )
        legacy = root / "legacy.sql"
        legacy.write_text(ddl, encoding="utf-8")
        store = WarehouseStore(root / "warehouse.sqlite", schema_path=legacy)
        store.schema_path = SCHEMA
        store.upsert_device("migration-device", "primary", now_utc_ms=1)
        store.ensure_ingest_batch("migration-batch", "migration-device", "migration", "1", 1)
        store.set_warehouse_clock(1_797_206_400_000, "2026-12-13")
        store._conn.execute(
            """INSERT INTO fact_info_flow_event
               (device_id, channel_name, flow_event_natural_id, anomaly_kind, severity,
                privacy_tier, scope_id, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id)
               VALUES ('migration-device','pr_review','old','stale_feed','p2',
                       'work','work_quarantine',1,1,'2026-12-13','migration-batch')"""
        )
        return store

    def test_six_value_check_view_bindings_archive_collision_and_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            with self._legacy_store(Path(raw)) as store:
                store._conn.execute("CREATE TABLE fact_info_flow_event_v1_archive (marker TEXT)")
                store._conn.execute("INSERT INTO fact_info_flow_event_v1_archive VALUES ('preserved')")
                for index in range(6):
                    store.upsert_rule(
                        f"rule-{index}", "demo-skill", "soft_guideline", "work", "work_quarantine",
                        introduced_at_utc_ms=1, updated_at_utc_ms=1,
                    )
                self.assertEqual(len(store.query_readonly("SELECT * FROM v_ads_unobserved_rule_refs_30d")[1]), 6)
                store.initialize_schema()
                store.initialize_schema()
                for index, kind in enumerate(NEW_KINDS):
                    store._conn.execute(
                        """INSERT INTO fact_info_flow_event
                           (device_id, channel_name, flow_event_natural_id, anomaly_kind, severity,
                            privacy_tier, scope_id, rule_id, occurred_at_utc_ms,
                            ingested_at_utc_ms, event_date_cst, ingest_batch_id)
                           VALUES ('migration-device','pr_review',?,?,'p1','work','work_quarantine',
                                   ?,2,2,'2026-12-13','migration-batch')""",
                        (f"new-{index}", kind, f"rule-{index}"),
                    )
                self.assertEqual(store.query_readonly("SELECT * FROM v_ads_unobserved_rule_refs_30d")[1], [])
                self.assertEqual(len(store.query_readonly("SELECT * FROM v_ads_workflow_incidents")[1]), 6)
                self.assertEqual(store._conn.execute("SELECT COUNT(*) FROM fact_info_flow_event").fetchone()[0], 7)
                self.assertEqual(store._conn.execute("SELECT COUNT(*) FROM fact_info_flow_event_v1_archive_1").fetchone()[0], 1)
                self.assertEqual(store._conn.execute("SELECT marker FROM fact_info_flow_event_v1_archive").fetchone()[0], "preserved")
                self.assertEqual(store._conn.execute("PRAGMA legacy_alter_table").fetchone()[0], 0)
                self.assertEqual(store._conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_trigger_creation_failure_rolls_back_whole_migration(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            with self._legacy_store(Path(raw)) as store:
                def deny_update_trigger(action, name, _table, _db, _source):
                    if action == sqlite3.SQLITE_CREATE_TRIGGER and name == "trg_fact_info_flow_event_generation_update":
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                store._conn.set_authorizer(deny_update_trigger)
                with self.assertRaises(sqlite3.DatabaseError):
                    store.initialize_schema()
                store._conn.set_authorizer(None)
                self.assertFalse(store._conn.in_transaction)
                self.assertEqual(store._conn.execute("PRAGMA legacy_alter_table").fetchone()[0], 0)
                self.assertIsNone(store._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='fact_info_flow_event_v1_archive'"
                ).fetchone())
                self.assertEqual(store._conn.execute("SELECT COUNT(*) FROM fact_info_flow_event").fetchone()[0], 1)
                store.initialize_schema()
