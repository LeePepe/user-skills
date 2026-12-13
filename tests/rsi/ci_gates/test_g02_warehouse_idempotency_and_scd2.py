"""CI Gate G-02: Warehouse double-replay idempotency, SCD2 integrity, shadow replay, and WAL PRAGMA read-back."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from rsi_warehouse import RSIWarehouse, SessionKey, WarehouseStore
from rsi_warehouse.cli import build_smoke_fixture_batch


def _sha256(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _dump_all_warehouse_tables(store: WarehouseStore) -> dict[str, list[dict]]:
    _, tbl_rows = store.query_readonly(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name ASC"
    )
    snapshot: dict[str, list[dict]] = {}
    for row in tbl_rows:
        table = str(row["name"])
        _, rows = store.query_readonly(f"SELECT * FROM {table}")
        snapshot[table] = rows
    return snapshot


class TestG02WarehouseIdempotencyAndSCD2(unittest.TestCase):
    def test_double_replay_full_db_byte_identical_including_shadow_labels_and_update_counts(self) -> None:
        t0 = 1775005200000
        batch = copy.deepcopy(build_smoke_fixture_batch())
        rule_sha = _sha256("g02-rule-v1")
        batch["rules"] = [
            {
                "rule_id": "rule-g02",
                "skill_slug": "smoke-skill",
                "rule_kind": "soft_guideline",
                "privacy_tier": "public",
                "scope_id": "global_public",
            }
        ]
        batch["shadow_trials"] = [
            {
                "trial_id": "trial-g02-1",
                "rule_id": "rule-g02",
                "rule_version_sha256": rule_sha,
                "privacy_tier": "public",
                "scope_id": "global_public",
                "started_at_utc_ms": t0,
            }
        ]
        batch["shadow_evaluations"] = [
            {
                "shadow_eval_natural_id": "sev-g02-1",
                "rule_id": "rule-g02",
                "rule_version_sha256": rule_sha,
                "trial_id": "trial-g02-1",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "device_id": "dev-smoke-primary",
                "agent_host": "pi",
                "external_session_id": "smoke-sess-001",
                "would_block": 1,
                "occurred_at_utc_ms": t0 + 30_000,
            }
        ]
        batch["shadow_label_events"] = [
            {
                "shadow_eval_natural_id": "sev-g02-1",
                "recorded_at_utc_ms": t0 + 40_000,
                "confirmed_true_positive": 1,
                "label_seq": 1,
            }
        ]

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "g02_full_replay.sqlite"
            with RSIWarehouse(db_path) as wh:
                r1 = wh.ingest(batch)
                self.assertGreater(r1.inserted_rows, 0)
                self.assertEqual(r1.updated_rows, 0)

                snap1 = json.dumps(_dump_all_warehouse_tables(wh.store), sort_keys=True)
                skey = SessionKey("dev-smoke-primary", "pi", "smoke-sess-001")
                draft1 = json.dumps(
                    wh.export_evidence_draft(
                        session_ref=skey, user_intent="verify idempotent replay"
                    ).to_wire_dict(),
                    sort_keys=True,
                )

                # Second identical replay (including shadow_label_events!) -> 0 inserts, 0 updates, 0 byte drift
                r2 = wh.ingest(batch)
                self.assertEqual(r2.inserted_rows, 0)
                self.assertEqual(r2.updated_rows, 0)
                self.assertEqual(r2.skipped_duplicates, r2.scanned_records)
                snap2 = json.dumps(_dump_all_warehouse_tables(wh.store), sort_keys=True)
                draft2 = json.dumps(
                    wh.export_evidence_draft(
                        session_ref=skey, user_intent="verify idempotent replay"
                    ).to_wire_dict(),
                    sort_keys=True,
                )

                self.assertEqual(snap1, snap2)
                self.assertEqual(draft1, draft2)

                # Replay without explicit label_seq ALSO matches existing shadow label cleanly
                batch_no_seq = copy.deepcopy(batch)
                batch_no_seq["shadow_label_events"][0].pop("label_seq")
                r3 = wh.ingest(batch_no_seq)
                self.assertEqual(r3.inserted_rows, 0)
                self.assertEqual(r3.updated_rows, 0)
                self.assertEqual(
                    json.dumps(_dump_all_warehouse_tables(wh.store), sort_keys=True),
                    snap1,
                )

                # Mutating an existing session field reports accurate updated_rows > 0
                batch_update = copy.deepcopy(batch)
                batch_update["sessions"][0]["turn_count"] = 9
                r4 = wh.ingest(batch_update)
                self.assertEqual(r4.inserted_rows, 0)
                self.assertEqual(r4.updated_rows, 1)
                self.assertEqual(r4.skipped_duplicates, r4.scanned_records - 1)

    def test_scd2_noop_close_open_and_non_overlap_trigger(self) -> None:
        t1 = 1775005200000
        t2 = t1 + 3_600_000
        sha_v1 = _sha256("skill-content-v1")
        sha_v2 = _sha256("skill-content-v2")

        with WarehouseStore(":memory:") as store:
            sk1 = store.upsert_skill_version_scd2("skill-scd", "public", "global_public", sha_v1, t1)
            # No-Op on identical active hash even at later timestamp
            sk1_again = store.upsert_skill_version_scd2("skill-scd", "public", "global_public", sha_v1, t1 + 1000)
            self.assertEqual(sk1, sk1_again)

            # Different hash closes old at T2 and opens new at T2
            sk2 = store.upsert_skill_version_scd2("skill-scd", "public", "global_public", sha_v2, t2)
            self.assertNotEqual(sk1, sk2)
            # Replay of active v2 is No-Op
            sk2_again = store.upsert_skill_version_scd2("skill-scd", "public", "global_public", sha_v2, t2 + 500)
            self.assertEqual(sk2, sk2_again)

            _, rows = store.query_readonly(
                "SELECT skill_version_sk, content_sha256, valid_from_utc_ms, valid_to_utc_ms, is_current "
                "FROM dim_skill_version WHERE skill_slug = 'skill-scd' ORDER BY valid_from_utc_ms ASC"
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["valid_from_utc_ms"], t1)
            self.assertEqual(rows[0]["valid_to_utc_ms"], t2)
            self.assertEqual(rows[0]["is_current"], 0)
            self.assertEqual(rows[1]["valid_from_utc_ms"], t2)
            self.assertIsNone(rows[1]["valid_to_utc_ms"])
            self.assertEqual(rows[1]["is_current"], 1)

            # As-Of resolution picks exact version on half-open [valid_from, valid_to)
            self.assertEqual(store.resolve_skill_version_as_of("skill-scd", "public", "global_public", t1), sk1)
            self.assertEqual(store.resolve_skill_version_as_of("skill-scd", "public", "global_public", t2 - 1), sk1)
            self.assertEqual(store.resolve_skill_version_as_of("skill-scd", "public", "global_public", t2), sk2)
            self.assertIsNone(store.resolve_skill_version_as_of("skill-scd", "public", "global_public", t1 - 1))

            # Direct overlapping interval insert must be blocked by SQLite trigger
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    """
                    INSERT INTO dim_skill_version (
                        skill_slug, privacy_tier, scope_id, content_sha256,
                        valid_from_utc_ms, valid_to_utc_ms, is_current, created_at_utc_ms
                    ) VALUES ('skill-scd', 'public', 'global_public', ?, ?, ?, 0, ?)
                    """,
                    (_sha256("overlap"), t1 + 100, t2 + 100, t2),
                )

    def test_file_db_reopen_pragma_readback_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "g02_wal.sqlite"
            with RSIWarehouse(db_path) as wh:
                wh.ingest(build_smoke_fixture_batch())
                p1 = wh.store.verify_connection_pragmas()
                self.assertEqual(p1["foreign_keys"], 1)
                self.assertEqual(p1["recursive_triggers"], 1)
                self.assertEqual(p1["journal_mode"], "wal")

            with WarehouseStore(db_path, auto_initialize=False) as reopened:
                p2 = reopened.verify_connection_pragmas()
                self.assertEqual(p2["foreign_keys"], 1)
                self.assertEqual(p2["recursive_triggers"], 1)

            with WarehouseStore.open_readonly(db_path) as ro_store:
                p3 = ro_store.verify_connection_pragmas()
                self.assertEqual(p3["foreign_keys"], 1)
                self.assertEqual(p3["recursive_triggers"], 1)
                self.assertEqual(p3["query_only"], 1)


if __name__ == "__main__":
    unittest.main()
