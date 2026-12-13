#!/usr/bin/env python3
"""Focused regression tests for Falcon Jev probing, replay, and hot-append fixes."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "skill-retro" / "scripts"))
sys.path.insert(0, str(ROOT / "skills" / "skill-contract" / "scripts"))
sys.path.insert(0, str(ROOT / "packages" / "rsi"))

from rsi_warehouse.collectors.falcon_jev import FalconJevCollector
from skill_retro import main as skill_retro_main
from contract_core.core_jev_calibrate import calibrate_jev, diagnose_jev_sample
from contract_core.core_routing import sync_jev_stars


class FalconJevCalibrationTests(unittest.TestCase):
    def make_db(self) -> Path:
        handle, raw_path = tempfile.mkstemp(suffix=".sqlite")
        os.close(handle)
        path = Path(raw_path)
        con = sqlite3.connect(path)
        con.executescript(
            """
            CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE requests (
              id TEXT PRIMARY KEY, source_id TEXT, received_at REAL, status TEXT NOT NULL,
              review_state TEXT NOT NULL, question_count INTEGER, summary_json BLOB NOT NULL,
              received_request BLOB, effective_request BLOB, upstream_response BLOB
            );
            CREATE TABLE questions (
              request_id TEXT, question_id TEXT, type TEXT, result TEXT, confidence REAL,
              top_probability REAL, margin REAL, numeric_value REAL
            );
            """
        )
        con.executemany("INSERT INTO sources VALUES (?, ?)", [("s1", "fallback_source"), ("s2", "retro_loop")])
        rows = [
            ("reject-linear", "s1", "rejected", {"metadata": {"X-Falcon-Agent": "linear_board"}, "errorCode": "invalid_score"}, {"questions": {"score": {"type": "score"}}}, {}),
            ("reject-fallback", "s2", "rejected", {"metadata": {}, "errorCode": "unsupported_question"}, {"questions": {"bad": {"type": "number"}}}, {}),
        ]
        for index in range(5):
            rows.append((f"noul-{index}", "s1", "accepted", {"metadata": {"X-Falcon-Agent": "linear_board"}}, {"questions": {"noul_q": {"type": "noul"}}}, {"answers": {"noul_q": 0.5}}))
        rows.append(("choice-1", "s1", "accepted", {"metadata": {"X-Falcon-Agent": "linear_board"}}, {"questions": {"choice_q": {"type": "choice"}}}, {"answers": {"choice_q": {"probabilities": [0.55, 0.45], "confidence": 0.3}}}))
        for request_id, source_id, status, summary, received, response in rows:
            con.execute(
                "INSERT INTO requests VALUES (?, ?, 0, ?, 'new', ?, ?, ?, ?, ?)",
                (request_id, source_id, status, 0 if status == "rejected" else 1, json.dumps(summary).encode(), json.dumps(received), json.dumps(received), json.dumps(response)),
            )
        con.executemany("INSERT INTO questions VALUES (?, ?, ?, '', ?, ?, ?, ?)", [
            (f"noul-{index}", "noul_q", "noul", 0.5, 0.5, 0.5, 0.5) for index in range(5)
        ] + [("choice-1", "choice_q", "choice", 0.3, 0.55, 0.2, None)])
        con.commit()
        con.close()
        self.addCleanup(lambda: path.unlink(missing_ok=True))
        return path

    def test_health_aggregates_and_attribution(self) -> None:
        output = FalconJevCollector(known_public_skills=frozenset({"linear_board"})).collect(
            self.make_db(), device_id="fixture-device", now_utc_ms=1_000
        )
        self.assertEqual(len(output.jev_observations), 6)
        by_type = {item.question_type: item for item in output.jev_observations if item.question_id.startswith("orphan:")}
        self.assertEqual(by_type["noul"].jev_band, "grey_zone")
        self.assertEqual(by_type["choice"].jev_band, "grey_zone")
        self.assertTrue(all(item.privacy_tier == "work" for item in output.jev_observations))
        self.assertEqual(output.generation.retention_status, "available")

    def test_redaction_and_replay_diagnoses(self) -> None:
        sample = {"received_request": "/" + "Users/alice/file file://" + "/Volumes/private/x Bearer ghp_secret", "jev_questions": {
            "score": {"type": "score"},
            "unsupported": {"type": "number"},
            "grey": {"type": "noul"},
            "choice": {"type": "choice", "criteria": {"a": "A", "b": "B"}},
        }, "mock_jev_response": {"grey": 0.5, "choice": {"probabilities": [0.55, 0.45], "confidence": 0.3}}}
        kinds = {item.get("anomaly_kind") for item in diagnose_jev_sample(sample) if item.get("anomaly_kind")}
        self.assertEqual(kinds, {"rejected", "noul_grey_zone", "choice_low_discrimination"})
        output = FalconJevCollector().collect(
            self.make_db(), device_id="fixture-device", now_utc_ms=1_000
        )
        text = json.dumps([item.__dict__ for item in output.jev_observations], default=str)
        self.assertNotIn("/" + "Users/", text)
        self.assertNotIn("file://" + "/Volumes/", text)
        self.assertNotIn("ghp_", text)

    def test_missing_db_cli_status(self) -> None:
        missing = "/tmp/jev-falcon-calibrate-missing.sqlite"
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(skill_retro_main(["falcon-health", "--db-path", missing, "--json"]), 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "db_not_found")
        args = type("Args", (), {"replay_json": None, "db_path": missing, "source_name": None, "limit": 5, "skill": None, "repo": None, "inject_eval": False, "dry_run": False, "strict": False, "summary": False, "compact": False})()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(calibrate_jev(args), 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "db_not_found")

    def test_fifo_injection_and_hot_append_contract(self) -> None:
        personal_m2_diff_before = subprocess.run(
            ["git", "diff", "--", "skills/personal-m2-assistant"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        db = self.make_db()
        sync_args = type("Args", (), {"skill": "retro-loop", "repo": str(ROOT), "db_path": str(db), "source_name": "retro_loop", "cmd_template": None, "include_anomalies": True, "dry_run": True, "summary": False, "compact": False})()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(sync_jev_stars(sync_args), 0)
        self.assertGreater(json.loads(output.getvalue())["planned"], 0)
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            skill = repo / "skills" / "fixture"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: fixture\ndescription: Fixture\n---\n", encoding="utf-8")
            drawer = skill / "references"
            drawer.mkdir()
            active = [{"id": f"EV-{index:03d}", "title": "ordinary", "tags": ["fixture"], "registered_at": f"2020-01-{index + 1:02d}", "file": "SKILL.md", "must_contain": ["name: fixture"]} for index in range(14)]
            active.append({"id": "EV-GOLD", "title": "gold", "tags": ["jev-star"], "jev_starred_id": "gold", "jev_state": {}, "jev_questions": {"q": {}}, "mock_jev_response": {"q": 0}})
            (drawer / "eval-cases.json").write_text(json.dumps({"schema": "skill-eval-cases/v1", "version": 1, "active_cases": active}), encoding="utf-8")
            args = type("Args", (), {"replay_json": json.dumps({"request_id": "r1", "jev_questions": {"q": {"type": "noul"}}, "mock_jev_response": {"q": 0.5}}), "db_path": None, "source_name": None, "limit": 5, "skill": "fixture", "repo": str(repo), "inject_eval": True, "dry_run": False, "strict": False, "summary": False, "compact": False})()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(calibrate_jev(args), 0)
            document = json.loads((drawer / "eval-cases.json").read_text(encoding="utf-8"))
            self.assertEqual(len(document["active_cases"]), 15)
            self.assertTrue(any(item.get("id") == "EV-GOLD" for item in document["active_cases"]))
            self.assertTrue(document["archived_cases"])

        source = (ROOT / "skills" / "team-lead" / "scripts" / "jev_client.py").read_text(encoding="utf-8")
        self.assertIn('"agent-retro": ("team-lead", "goal-task")', source)
        self.assertIn('native["criteria"] = ["none", "low", "medium", "high"]', source)
        self.assertIn("def normalize_score", source)
        client_dir = {"__name__": "jev_client_test"}
        exec(compile(source, "jev_client.py", "exec"), client_dir, client_dir)
        self.assertEqual(client_dir["normalize_score"]("high"), 1.0)
        self.assertAlmostEqual(client_dir["normalize_score"](3), 1.0)
        with tempfile.TemporaryDirectory() as mig_tmp:
            mig_dir = Path(mig_tmp)
            mig_db = mig_dir / "falcon.sqlite"
            mig_cfg = mig_dir / "falcon-cfg"
            mig_cfg.mkdir(parents=True, exist_ok=True)
            existing_token = "falcon_test_preserved_token_1234567890"
            (mig_cfg / "source-keys.json").write_text(
                json.dumps({"personal-m2-assistant": existing_token}),
                encoding="utf-8",
            )
            con = sqlite3.connect(mig_db)
            con.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE upstream_profiles (id TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
                CREATE TABLE sources (
                  id TEXT PRIMARY KEY, name TEXT NOT NULL, profile_id TEXT NOT NULL,
                  enabled INTEGER NOT NULL, archived INTEGER NOT NULL, created_at REAL NOT NULL,
                  FOREIGN KEY (profile_id) REFERENCES upstream_profiles(id)
                );
                CREATE TABLE source_keys (
                  id TEXT PRIMARY KEY, source_id TEXT NOT NULL, digest BLOB NOT NULL,
                  suffix TEXT NOT NULL, created_at REAL NOT NULL, revoked_at REAL,
                  FOREIGN KEY (source_id) REFERENCES sources(id)
                );
                CREATE UNIQUE INDEX source_keys_active ON source_keys(source_id) WHERE revoked_at IS NULL;
                """
            )
            import hashlib as _hashlib

            con.execute("INSERT INTO upstream_profiles VALUES ('DCEEA28D-5712-474D-9FC5-4612EF59F42B', 1)")
            con.execute(
                "INSERT INTO sources VALUES ('2d4dd5b4-8645-4292-ba33-3534b6b75b57', 'personal-m2-assistant', 'DCEEA28D-5712-474D-9FC5-4612EF59F42B', 1, 0, 1.0)"
            )
            con.execute(
                "INSERT INTO source_keys VALUES ('bba84338-2418-42ab-b3da-e36ba82d0ba7', '2d4dd5b4-8645-4292-ba33-3534b6b75b57', ?, '7890', 1.0, NULL)",
                (_hashlib.sha256(existing_token.encode("utf-8")).digest(),),
            )
            con.commit()
            con.close()

            sync_res = client_dir["sync_falcon_source_keys"](mig_db, mig_cfg)
            self.assertTrue(sync_res["ok"])
            self.assertEqual(sync_res["migrated_sources"], 1)
            self.assertEqual(sync_res["migrated_keys"], 1)
            con = sqlite3.connect(mig_db)
            source_ids = [r[0] for r in con.execute("SELECT id FROM sources").fetchall()]
            key_rows = con.execute("SELECT id, source_id FROM source_keys").fetchall()
            con.close()
            self.assertEqual(len(source_ids), len(client_dir["FALCON_SKILL_SOURCES"]))
            self.assertTrue(all(sid == sid.upper() for sid in source_ids))
            self.assertTrue(all(kid == kid.upper() and sid == sid.upper() for kid, sid in key_rows))
            synced_keys = json.loads((mig_cfg / "source-keys.json").read_text(encoding="utf-8"))
            self.assertEqual(synced_keys["personal-m2-assistant"], existing_token)
        commands = (ROOT / "skills" / "agent-retro" / "scripts" / "agent_retro_core" / "commands.py").read_text(encoding="utf-8")
        self.assertIn('"noul": {"type": "noul"', commands)
        self.assertIn('agent_role="agent-retro"', commands)
        self.assertLessEqual(len(commands.splitlines()), 950)
        personal_m2_diff_after = subprocess.run(
            ["git", "diff", "--", "skills/personal-m2-assistant"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual(personal_m2_diff_after, personal_m2_diff_before)


if __name__ == "__main__":
    unittest.main()
