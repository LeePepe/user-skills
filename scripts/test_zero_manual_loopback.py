"""Hermetic regression suite for Zero-Manual Unattended Closed-Loop (`TK-07`, `TK-12`, `TK-13`, `C4`)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
JEV_CLIENT = REPO_ROOT / "skills/team-lead/scripts/jev_client.py"
SKILL_CONTRACT = REPO_ROOT / "skills/skill-contract/scripts/skill_contract.py"
OWNER_GATE = REPO_ROOT / "skills/workflow-hub/scripts/owner_decision_gate.py"
STORY_POOL = REPO_ROOT / "skills/story-craft/scripts/story_candidate_pool.py"
GOAL_QUEUE = REPO_ROOT / "skills/team-lead/scripts/goal-queue.py"
RADAR_SCRIPT = REPO_ROOT / "skills/workflow-hub/scripts/capability_radar.py"
DOWNSTREAM_BRIDGE = Path(
    os.environ.get(
        "CAPABILITY_RADAR_BRIDGE_PATH",
        str(Path.home() / "Development/AIDash/aidata/L5_apps/digest/capability_radar_bridge.py"),
    )
).expanduser()
SYNTHETIC_USER_PATH = str(Path("/") / "Users" / "alice" / "secret" / "repo")
SYNTHETIC_USER_PREFIX = str(Path("/") / "Users" / "alice")
SYNTHETIC_SECRET_TOKEN = "sk-" + "proj-" + "1234567890abcdef"
SYNTHETIC_SECRET_PREFIX = "sk-" + "proj-"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ZeroManualFixture(unittest.TestCase):
    def setUp(self):
        # *.pyc suffix keeps scratch dirs git-ignored during parallel repo hygiene scans.
        self.temp = tempfile.TemporaryDirectory(prefix="zero-manual-test-", suffix=".pyc", dir=REPO_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "synthetic-home"
        self.home.mkdir(parents=True)
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "GTT_LINEAR_SYNC": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_cli(self, script: Path, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {**self.env, **(env_extra or {})}
        return subprocess.run(
            [sys.executable, "-B", str(script), *args],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )


class TK07JevOrthogonalAndAutoHarvestTests(ZeroManualFixture):
    def test_extract_orthogonal_tags_deterministic_bands_and_cli_flag(self):
        jev = _load_module("jev_ortho_test", JEV_CLIENT)
        high_payload = {
            "answers": {
                "sink_tier": {"type": "choice", "choice": "tier_2_skill_rule", "confidence": 0.92, "margin": 0.68},
                "valid": {"type": "noul", "noul": 0.94},
                "impact": {"type": "score", "score": 2.9, "confidence": 0.89},
            }
        }
        high = jev.extract_orthogonal_tags(high_payload, agent_role="personal_m2_assistant")
        self.assertEqual(high["agent_role"], "personal-m2-assistant")
        self.assertEqual(high["band"], "high_confidence")
        self.assertFalse(high["needs_fallback"])
        self.assertIn("sink_tier:tier_2_skill_rule", high["tags"])
        self.assertIn("valid:yes", high["tags"])
        self.assertIn("impact:high", high["tags"])
        self.assertGreaterEqual(high["confidence"], 0.85)

        grey_payload = {
            "answers": {
                "route": {"type": "choice", "choice": "howto", "confidence": 0.82, "probabilities": {"howto": 0.55, "team-lead": 0.45}},
                "valid": {"type": "noul", "noul": 0.52},
            }
        }
        grey = jev.extract_orthogonal_tags(grey_payload, agent_role="howto")
        self.assertEqual(grey["band"], "grey_zone")
        self.assertTrue(grey["needs_fallback"])

        cli_proc = self.run_cli(
            JEV_CLIENT,
            "--orthogonal-tags",
            "--agent-role",
            "team-lead",
            "--mock-jev-json",
            json.dumps(high_payload),
            "--json",
        )
        self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
        cli_out = json.loads(cli_proc.stdout)
        self.assertEqual(cli_out["agent_role"], "team-lead")
        self.assertEqual(cli_out["band"], "high_confidence")
        self.assertFalse(cli_out["needs_fallback"])

    def test_auto_harvest_jev_categories_zero_pii_cap_and_protect_hand_authored(self):
        fake_repo = self.root / "repo"
        for sname in ("howto", "team-lead"):
            sdir = fake_repo / "skills" / sname
            (sdir / "references").mkdir(parents=True)
            (sdir / "SKILL.md").write_text(f"---\nname: {sname}\ndescription: synthetic\n---\n# {sname}\n", encoding="utf-8")

        # Populate howto with 14 hand-authored cases + 1 old dynamic jev-auto case -> 15 active cases
        hand_cases = [
            {"id": f"HT-{i:03d}", "title": f"Hand case {i}", "tags": ["cli"], "file": "skills/howto/SKILL.md", "must_contain": ["name: howto"]}
            for i in range(1, 15)
        ]
        old_dynamic = {
            "id": "EV-001",
            "title": "Old dynamic Jev case",
            "jev_request_id": "req-old-dynamic",
            "tags": ["jev-auto", "golden_positive"],
            "registered_at": "2025-01-01",
            "file": "skills/howto/SKILL.md",
            "must_contain": ["name: howto"],
        }
        howto_drawer = fake_repo / "skills/howto/references/eval-cases.json"
        howto_drawer.write_text(json.dumps({"schema": "skill-eval-cases/v1", "active_cases": [*hand_cases, old_dynamic]}), encoding="utf-8")

        # Populate team-lead with 15 pure hand-authored cases (zero dynamic cases -> must NEVER evict)
        tl_hand_cases = [
            {"id": f"TL-{i:03d}", "title": f"TL hand case {i}", "tags": ["contract"], "file": "skills/team-lead/SKILL.md", "must_contain": ["name: team-lead"]}
            for i in range(1, 16)
        ]
        tl_drawer = fake_repo / "skills/team-lead/references/eval-cases.json"
        tl_drawer.write_text(json.dumps({"schema": "skill-eval-cases/v1", "active_cases": tl_hand_cases}), encoding="utf-8")

        db_path = self.root / "falcon.sqlite"
        con = sqlite3.connect(db_path)
        con.executescript("""
            CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE requests (
                id TEXT PRIMARY KEY, source_id TEXT, received_at REAL, status TEXT,
                review_state TEXT, summary_json TEXT, received_request TEXT, upstream_response TEXT
            );
            CREATE TABLE reviews (request_id TEXT, state TEXT, note TEXT);
        """)
        con.execute("INSERT INTO sources VALUES ('S1', 'goal-task'), ('S2', 'unknown-bot')")

        # 1. Golden positive mapped via X-Falcon-Agent='howto' (overrides source 'goal-task')
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-golden-1", "S1", 100.0, "succeeded", "unreviewed",
                json.dumps({"metadata": {"X-Falcon-Agent": "howto"}}),
                json.dumps({"state": {"q": "check nodes"}, "questions": {"route": {"type": "choice", "criteria": {"a": "A", "b": "B"}}, "noul": {"type": "noul"}}}),
                json.dumps({"answers": {"route": {"type": "choice", "choice": "a", "confidence": 0.93, "margin": 0.65}, "noul": {"type": "noul", "noul": 0.92}}}),
            ),
        )
        # 2. Boundary counterexample (grey zone) for howto -> since 15 full and req-golden-1 evicted EV-001, this will evict req-golden-1 or be tested on smaller cap
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-boundary-2", "S1", 101.0, "succeeded", "unreviewed",
                json.dumps({"metadata": {"X-Falcon-Agent": "howto"}}),
                json.dumps({"state": {"q": "ambiguous"}, "questions": {"noul": {"type": "noul"}}}),
                json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.50}}}),
            ),
        )
        # 3. Unsafe PII email in sample -> must be rejected by Zero-PII gate and never written
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-unsafe-pii", "S1", 102.0, "succeeded", "unreviewed",
                json.dumps({"metadata": {"X-Falcon-Agent": "howto"}}),
                json.dumps({"state": {"owner_email": "real.person@gmail.com"}, "questions": {"noul": {"type": "noul"}}}),
                json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.95}}}),
            ),
        )
        # 4. Starred request mapped via fallback source 'goal-task' -> 'team-lead' (which has 15 hand-authored cases!)
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-tl-star", "S1", 103.0, "succeeded", "starred",
                json.dumps({"starredAt": "2026-12-05", "metadata": {"X-Falcon-Agent": "writer"}}),
                json.dumps({"state": {"task": "T1"}, "questions": {"noul": {"type": "noul"}}}),
                json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.96}}}),
            ),
        )
        # 5. Unknown non-skill agent -> ignored
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-unknown", "S2", 104.0, "succeeded", "unreviewed",
                json.dumps({"metadata": {"X-Falcon-Agent": "random-external-daemon"}}),
                json.dumps({"state": "ok", "questions": {"noul": {"type": "noul"}}}),
                json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.95}}}),
            ),
        )
        con.commit()
        con.close()

        wm_path = self.home / ".local/state/skill-contract/jev-harvest-watermark.json"
        res = self.run_cli(
            SKILL_CONTRACT,
            "auto-harvest-jev",
            "--all",
            "--repo", str(fake_repo),
            "--db-path", str(db_path),
            "--state-file", str(wm_path),
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["ignored_unknown_agents"], 1)
        self.assertEqual(payload["rejected_unsafe_count"], 1)
        self.assertEqual(payload["rejected_unsafe"][0]["request_id"], "req-unsafe-pii")

        # Verify team-lead hand-authored 15 cases were 100% protected from eviction
        tl_after = json.loads(tl_drawer.read_text(encoding="utf-8"))
        self.assertEqual([c["id"] for c in tl_after["active_cases"]], [c["id"] for c in tl_hand_cases])
        self.assertEqual(payload["skills"]["team-lead"]["skipped_protected"], 1)
        self.assertEqual(payload["skills"]["team-lead"]["evicted"], [])

        # Verify howto kept all 14 hand-authored cases, evicted dynamic cases into archived_cases, and stayed <= 15
        howto_after = json.loads(howto_drawer.read_text(encoding="utf-8"))
        self.assertEqual(len(howto_after["active_cases"]), 15)
        active_ids = {c["id"] for c in howto_after["active_cases"]}
        for hc in hand_cases:
            self.assertIn(hc["id"], active_ids)
        self.assertNotIn("real.person@gmail.com", howto_drawer.read_text(encoding="utf-8"))
        self.assertTrue(wm_path.is_file())
        self.assertEqual(stat.S_IMODE(wm_path.parent.stat().st_mode), 0o700)

        # Verify sync-jev-stars --all --auto-harvest alias is idempotent via watermark
        res2 = self.run_cli(
            SKILL_CONTRACT,
            "sync-jev-stars",
            "--all",
            "--auto-harvest",
            "--repo", str(fake_repo),
            "--db-path", str(db_path),
            "--state-file", str(wm_path),
            "--json",
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(json.loads(res2.stdout)["total_added"], 0)

    def test_f3_f4_f5_inflight_reconsider_schema_validation_and_protected_jev_tags(self):
        fake_repo = self.root / "repo-f345"
        sdir = fake_repo / "skills" / "howto"
        (sdir / "references").mkdir(parents=True)
        (sdir / "SKILL.md").write_text("---\nname: howto\ndescription: synthetic\n---\n# howto\n", encoding="utf-8")

        # F5: 15 hand-authored cases INCLUDING tag-only 'jev-star' and 'jev-calibrate' without jev_request_id/jev_starred_id/jev-auto
        protected_15 = [
            {
                "id": "HAND-STAR", "title": "Hand Jev star contract", "tags": ["jev-star"],
                "jev_state": "hand", "jev_questions": {"q": {"type": "noul"}}, "mock_jev_response": {"q": {"noul": 0.9}},
                "file": "skills/howto/SKILL.md", "must_contain": ["name: howto"],
            },
            {"id": "HAND-CAL", "title": "Hand Jev calibrate contract", "tags": ["jev-calibrate"], "file": "skills/howto/SKILL.md", "must_contain": ["name: howto"]},
            *[
                {"id": f"HAND-{i:02d}", "title": f"Hand {i}", "tags": ["cli"], "file": "skills/howto/SKILL.md", "must_contain": ["name: howto"]}
                for i in range(3, 16)
            ],
        ]
        drawer = sdir / "references/eval-cases.json"
        drawer.write_text(json.dumps({"schema": "skill-eval-cases/v1", "active_cases": protected_15}), encoding="utf-8")

        db_path = self.root / "falcon-f345.sqlite"
        con = sqlite3.connect(db_path)
        con.executescript("""
            CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE requests (
                id TEXT PRIMARY KEY, source_id TEXT, received_at REAL, status TEXT,
                review_state TEXT, summary_json TEXT, received_request TEXT, upstream_response TEXT
            );
            CREATE TABLE reviews (request_id TEXT, state TEXT, note TEXT);
        """)
        con.execute("INSERT INTO sources VALUES ('S1', 'howto')")
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            (
                "req-valid-1", "S1", 10.0, "completed", "unreviewed",
                json.dumps({"metadata": {"X-Falcon-Agent": "howto"}}),
                json.dumps({"state": "s", "questions": {"noul": {"type": "noul"}}}),
                json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.92}}}),
            ),
        )
        con.commit()
        con.close()

        wm_path = self.home / ".local/state/skill-contract/wm-f345.json"
        r_f5 = json.loads(self.run_cli(
            SKILL_CONTRACT, "auto-harvest-jev", "--skill", "howto", "--repo", str(fake_repo),
            "--db-path", str(db_path), "--state-file", str(wm_path), "--json",
        ).stdout)
        self.assertEqual(r_f5["skills"]["howto"]["skipped_protected"], 1)
        self.assertEqual(r_f5["skills"]["howto"]["evicted"], [])
        self.assertEqual([c["id"] for c in json.loads(drawer.read_text())["active_cases"]], [c["id"] for c in protected_15])

        # Now reduce drawer to 2 cases to test F3 (in-flight -> completed -> downstream flagged supersede) & F4 (invalid noul/companion)
        drawer.write_text(json.dumps({"schema": "skill-eval-cases/v1", "active_cases": protected_15[:2]}), encoding="utf-8")
        wm_path.unlink(missing_ok=True)
        con = sqlite3.connect(db_path)
        con.execute("DELETE FROM requests")
        # F3: in-flight request (running, empty answers)
        con.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
            ("req-inflight", "S1", 20.0, "running", "unreviewed", '{"metadata":{"X-Falcon-Agent":"howto"}}', '{"state":"s","questions":{"noul":{"type":"noul"}}}', "{}"),
        )
        # F4: out-of-range noul 1.5, -0.5, choice mismatch, cross-type mismatch (choice answer for noul question & noul answer for choice question), and contradictory companion
        for rid, q_obj, ans_obj in (
            ("req-bad-hi", {"noul": {"type": "noul"}}, {"noul": {"type": "noul", "noul": 1.5}}),
            ("req-bad-lo", {"noul": {"type": "noul"}}, {"noul": {"type": "noul", "noul": -0.5}}),
            ("req-bad-crit", {"c": {"type": "choice", "criteria": {"a": "A", "b": "B"}}}, {"c": {"type": "choice", "choice": "z", "confidence": 0.95, "margin": 0.8}}),
            ("req-cross-noul-choice", {"valid": {"type": "noul"}}, {"valid": {"type": "choice", "choice": "yes", "confidence": 0.95, "margin": 0.8}}),
            ("req-cross-choice-noul", {"route": {"type": "choice", "criteria": {"a": "A", "b": "B"}}}, {"route": {"noul": 0.95}}),
            ("req-undeclared-qid", {"valid": {"type": "noul"}}, {"valid": {"type": "noul", "noul": 0.95}, "rogue": {"type": "noul", "noul": 0.95}}),
            ("req-contradict", {"c": {"type": "choice", "criteria": {"yes": "Y", "no": "N"}}, "noul": {"type": "noul"}},
             {"c": {"type": "choice", "choice": "yes", "confidence": 0.95, "margin": 0.8}, "noul": {"type": "noul", "noul": 0.10}}),
        ):
            con.execute(
                "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?)",
                (rid, "S1", 21.0, "completed", "unreviewed", '{"metadata":{"X-Falcon-Agent":"howto"}}',
                 json.dumps({"state": "s", "questions": q_obj}), json.dumps({"answers": ans_obj})),
            )
        con.commit()
        con.close()

        # Direct unit check on _validate_answer_schemas authority (r2 F4 reproduction)
        sys.path.insert(0, str(REPO_ROOT / "skills/skill-contract/scripts"))
        from contract_core.core_auto_loopback import _validate_answer_schemas
        self.assertIn(
            "answer_type_mismatch",
            _validate_answer_schemas(
                {"valid": {"type": "noul"}},
                {"valid": {"type": "choice", "choice": "yes", "confidence": 0.95, "margin": 0.8}},
            ),
        )
        self.assertTrue(
            _validate_answer_schemas(
                {"valid": {"type": "noul"}},
                {"valid": {"choice": "yes", "confidence": 0.95, "margin": 0.8}},
            )
        )
        self.assertEqual(
            _validate_answer_schemas(
                {"valid": {"type": "number"}},
                {"valid": {"type": "noul", "noul": 0.91}},
            ),
            [],
        )

        run1 = json.loads(self.run_cli(
            SKILL_CONTRACT, "auto-harvest-jev", "--skill", "howto", "--repo", str(fake_repo),
            "--db-path", str(db_path), "--state-file", str(wm_path), "--json",
        ).stdout)
        self.assertEqual(run1["total_added"], 0)
        self.assertEqual(run1["rejected_unsafe_count"], 6)
        wm_data = json.loads(wm_path.read_text(encoding="utf-8"))
        self.assertNotIn("req-inflight", wm_data.get("processed_versions", {}))
        self.assertNotIn("req-inflight", wm_data.get("processed_ids_by_skill", {}).get("howto", []))

        # Transition req-inflight -> completed golden_positive -> harvested on run 2
        con = sqlite3.connect(db_path)
        con.execute(
            "UPDATE requests SET status='completed', upstream_response=? WHERE id='req-inflight'",
            (json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.94}}}),),
        )
        con.commit()
        con.close()
        run2_proc = self.run_cli(
            SKILL_CONTRACT, "auto-harvest-jev", "--skill", "howto", "--repo", str(fake_repo),
            "--db-path", str(db_path), "--state-file", str(wm_path), "--json",
        )
        self.assertEqual(run2_proc.returncode, 0, f"stdout={run2_proc.stdout}\nstderr={run2_proc.stderr}")
        run2 = json.loads(run2_proc.stdout)
        self.assertIn("howto", run2.get("skills", {}), f"run2={run2}")
        self.assertEqual(run2["skills"]["howto"]["by_category"]["golden_positive"], 1)

        # Transition req-inflight -> downstream flagged with note & grey answer -> superseded in place on run 3
        con = sqlite3.connect(db_path)
        con.execute(
            "UPDATE requests SET review_state='flagged', upstream_response=? WHERE id='req-inflight'",
            (json.dumps({"answers": {"noul": {"type": "noul", "noul": 0.50}}}),),
        )
        con.execute("INSERT INTO reviews VALUES ('req-inflight', 'flagged', 'misclassified edge case')")
        con.commit()
        con.close()
        run3 = json.loads(self.run_cli(
            SKILL_CONTRACT, "auto-harvest-jev", "--skill", "howto", "--repo", str(fake_repo),
            "--db-path", str(db_path), "--state-file", str(wm_path), "--json",
        ).stdout)
        self.assertEqual(run3["skills"]["howto"]["updated"], 1)
        self.assertEqual(run3["skills"]["howto"]["by_category"]["boundary_counterexample"], 1)
        final_cases = json.loads(drawer.read_text())["active_cases"]
        self.assertEqual(len(final_cases), 3)
        refreshed = next(c for c in final_cases if c.get("jev_request_id") == "req-inflight")
        self.assertIn("boundary_counterexample", refreshed["tags"])


class TK12OwnerDecisionGateTests(ZeroManualFixture):
    def test_auto_safe_default_vs_cindy_single_exit_and_goal_queue_unblock(self):
        handoff_dir = self.root / "handoff" / "demo-goal"
        (handoff_dir / "briefs").mkdir(parents=True)
        (handoff_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")
        (handoff_dir / "briefs/T1.md").write_text("# Brief T1\n", encoding="utf-8")

        # Enqueue and block T1 in goal-queue
        self.assertEqual(
            self.run_cli(GOAL_QUEUE, "enqueue", "--handoff-dir", str(handoff_dir), "--task-id", "T1", "--title", "Task 1").returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(GOAL_QUEUE, "set-status", "--handoff-dir", str(handoff_dir), "--task-id", "T1", "--status", "blocked", "--note", "awaiting tie-breaker").returncode,
            0,
        )

        ledger_path = self.home / ".local/state/workflow-hub/owner-decision-ledger.jsonl"
        # 1. Routine 95% tie-breaker -> auto_safe_default + unblocks T1
        auto_res = self.run_cli(
            OWNER_GATE,
            "evaluate",
            "--goal", "demo-goal",
            "--task", "T1",
            "--blocker-id", "naming-tiebreak",
            "--title", "Choose helper module filename",
            "--summary", "Routine internal module naming with zero external impact.",
            "--options-json", '["core_auto_loopback.py", "auto_loopback.py"]',
            "--recommended", "core_auto_loopback.py",
            "--handoff-dir", str(handoff_dir),
            "--ledger-path", str(ledger_path),
            "--json",
        )
        self.assertEqual(auto_res.returncode, 0, auto_res.stderr)
        auto_doc = json.loads(auto_res.stdout)
        self.assertEqual((auto_doc["status"], auto_doc["mode"]), ("auto_resolved", "auto_safe_default"))
        self.assertEqual(auto_doc["selected_option"], "core_auto_loopback.py")
        self.assertTrue(auto_doc["unblock_receipt"]["invoked"])
        self.assertEqual(stat.S_IMODE(ledger_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(ledger_path.stat().st_mode), 0o600)

        q_after_auto = json.loads((handoff_dir / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(q_after_auto["tasks"][0]["status"], "in_progress")

        # 2. Block T1 again on a 5% redline fork -> pending_owner + cindy_single_exit + idempotent dedup
        self.run_cli(GOAL_QUEUE, "set-status", "--handoff-dir", str(handoff_dir), "--task-id", "T1", "--status", "blocked", "--note", "redline fork")
        fork_args = (
            "evaluate",
            "--goal", "demo-goal",
            "--task", "T1",
            "--blocker-id", "prod-blog-deploy",
            "--title", "Deploy public site article",
            "--summary", "Needs approval to push to leepepe.github.io",
            "--options-json", '["hold_local", "publish_now"]',
            "--recommended", "hold_local",
            "--handoff-dir", str(handoff_dir),
            "--ledger-path", str(ledger_path),
            "--json",
        )
        fork_res = self.run_cli(OWNER_GATE, *fork_args)
        self.assertEqual(fork_res.returncode, 0, fork_res.stderr)
        fork_doc = json.loads(fork_res.stdout)
        self.assertEqual((fork_doc["status"], fork_doc["mode"]), ("pending_owner", "cindy_single_exit"))
        self.assertIn("public_publish", fork_doc["redlines"])
        self.assertIn("owner_decision_gate.py resolve --event-id demo-goal:T1:prod-blog-deploy", fork_doc["unblock_cmd"])

        # Repeat evaluate -> deduplicated: True
        dup_doc = json.loads(self.run_cli(OWNER_GATE, *fork_args).stdout)
        self.assertTrue(dup_doc["deduplicated"])

        pending_doc = json.loads(self.run_cli(OWNER_GATE, "list-pending", "--ledger-path", str(ledger_path), "--json").stdout)
        self.assertEqual(len(pending_doc["items"]), 1)

        # 3. Resolve from Cindy single exit -> owner_resolved + unblocks T1
        resolve_res = self.run_cli(
            OWNER_GATE,
            "resolve",
            "--event-id", "demo-goal:T1:prod-blog-deploy",
            "--choice", "hold_local",
            "--handoff-dir", str(handoff_dir),
            "--ledger-path", str(ledger_path),
            "--json",
        )
        self.assertEqual(resolve_res.returncode, 0, resolve_res.stderr)
        res_doc = json.loads(resolve_res.stdout)
        self.assertEqual(res_doc["status"], "owner_resolved")
        self.assertEqual(res_doc["selected_option"], "hold_local")
        self.assertTrue(res_doc["unblock_receipt"]["invoked"])
        q_after_res = json.loads((handoff_dir / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(q_after_res["tasks"][0]["status"], "in_progress")

    def test_f1_f2_f6_clause_negation_option_redlines_zero_pii_and_herdr_delivery_retry(self):
        gate = _load_module("owner_gate_f126", OWNER_GATE)
        # F1: Unrelated negation in earlier clause or connector must NOT suppress redlines; domain dots preserved
        self.assertEqual(gate.detect_redlines(title="push to leepepe.github.io"), ["public_publish"])
        self.assertEqual(gate.detect_redlines(title="No downtime while npm publish"), ["public_publish"])
        self.assertEqual(gate.detect_redlines(title="No schema change; npm publish"), ["public_publish"])
        self.assertEqual(gate.detect_redlines(title="No downtime, rm -rf build_cache_prod"), ["destructive_mutation"])
        self.assertEqual(gate.detect_redlines(summary="Without delay; purchase license now"), ["external_spend"])
        self.assertEqual(gate.detect_redlines(summary="Never skip tests, rewrite core architecture"), ["cross_arch_pivot"])
        # Direct action negation remains safe
        self.assertEqual(gate.detect_redlines(title="Do not npm publish; keep local only"), [])
        self.assertEqual(gate.detect_redlines(title="Never push to leepepe.github.io"), [])

        # F1 r2 end-to-end reproduction: summary "push to leepepe.github.io" + recommended "publish_now" MUST stay pending_owner
        ledger_path = self.home / ".local/state/workflow-hub/f126-ledger.jsonl"
        dom_res = json.loads(self.run_cli(
            OWNER_GATE, "evaluate", "--goal", "g-dom", "--task", "T1", "--blocker-id", "b-dom",
            "--title", "Release decision", "--summary", "push to leepepe.github.io",
            "--options-json", '["hold_local", "publish_now"]', "--recommended", "publish_now",
            "--ledger-path", str(ledger_path), "--json",
        ).stdout)
        self.assertEqual((dom_res["status"], dom_res["mode"]), ("pending_owner", "cindy_single_exit"))
        self.assertEqual(dom_res["redlines"], ["public_publish"])

        # F1 + F2: Benign title/summary with dangerous option + raw email, Bearer token, AND secret in blocker_id/goal/task
        bearer_tok = "Bearer " + "syntheticcredential12345"
        raw_email = "owner.real" + "@" + "gmail.com"
        ghp_tok = "ghp_" + "ABCDEF1234567890ghijk"
        res_opt = self.run_cli(
            OWNER_GATE, "evaluate",
            "--goal", f"g1-{SYNTHETIC_USER_PATH}", "--task", f"T1-{ghp_tok}", "--blocker-id", f"b-{SYNTHETIC_SECRET_TOKEN}",
            "--title", f"Release step for {raw_email}",
            "--summary", f"Auth header {bearer_tok}",
            "--options-json", json.dumps([{"id": "publish", "label": "npm publish"}, {"id": "skip", "label": "hold"}]),
            "--recommended", "publish",
            "--ledger-path", str(ledger_path),
            "--json",
        )
        self.assertEqual(res_opt.returncode, 0, res_opt.stderr)
        opt_doc = json.loads(res_opt.stdout)
        self.assertEqual((opt_doc["status"], opt_doc["mode"]), ("pending_owner", "cindy_single_exit"))
        self.assertIn("public_publish", opt_doc["redlines"])
        self.assertIn("<secret>", opt_doc["event_id"])
        self.assertIn("<path>", opt_doc["event_id"])
        for text_surface in (res_opt.stdout, ledger_path.read_text(encoding="utf-8")):
            self.assertNotIn("syntheticcredential12345", text_surface)
            self.assertNotIn(SYNTHETIC_SECRET_PREFIX, text_surface)
            self.assertNotIn("ghp_", text_surface)
            self.assertNotIn(SYNTHETIC_USER_PREFIX, text_surface)
            self.assertNotIn(raw_email, text_surface)
            self.assertIn("<email>", text_surface)

        # F2 dedup check: normal safe IDs stay unchanged across evaluate & resolve
        safe_eval = json.loads(self.run_cli(
            OWNER_GATE, "evaluate", "--goal", "g1", "--task", "T1", "--blocker-id", "b1",
            "--title", "Safe tiebreak", "--options-json", '["opt_1", "opt_2"]', "--recommended", "opt_1",
            "--ledger-path", str(ledger_path), "--json",
        ).stdout)
        self.assertEqual(safe_eval["event_id"], "g1:T1:b1")
        safe_dup = json.loads(self.run_cli(
            OWNER_GATE, "evaluate", "--goal", "g1", "--task", "T1", "--blocker-id", "b1",
            "--title", "Safe tiebreak", "--options-json", '["opt_1", "opt_2"]', "--recommended", "opt_1",
            "--ledger-path", str(ledger_path), "--json",
        ).stdout)
        self.assertTrue(safe_dup["deduplicated"])
        self.assertEqual(safe_dup["event_id"], "g1:T1:b1")

        # F6: Active task owner requires actual herdr delivery; failed delivery stays retryable on duplicate evaluate!
        handoff_dir = self.root / "handoff" / "f6-goal"
        (handoff_dir / "briefs").mkdir(parents=True)
        (handoff_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")
        (handoff_dir / "briefs/T1.md").write_text("# Brief\n", encoding="utf-8")
        self.run_cli(GOAL_QUEUE, "enqueue", "--handoff-dir", str(handoff_dir), "--task-id", "T1", "--title", "Task 1", "--owner", "t1-writer-agent")
        self.run_cli(GOAL_QUEUE, "set-status", "--handoff-dir", str(handoff_dir), "--task-id", "T1", "--status", "blocked", "--note", "wait")

        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        herdr_stub = fake_bin / "herdr"
        # First run: herdr exits 1 -> steer_saved=True, herdr_delivered=False, invoked=False
        herdr_stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        herdr_stub.chmod(0o755)
        env_with_bin = {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}", "HERDR_SOCKET_PATH": str(self.root / "herdr.sock")}

        ev1 = json.loads(self.run_cli(
            OWNER_GATE, "evaluate", "--goal", "f6-goal", "--task", "T1", "--blocker-id", "b-retry",
            "--title", "Safe tiebreak", "--options-json", '["opt_a", "opt_b"]', "--recommended", "opt_a",
            "--handoff-dir", str(handoff_dir), "--deliver-herdr", "--ledger-path", str(ledger_path), "--json",
            env_extra=env_with_bin,
        ).stdout)
        self.assertEqual(ev1["status"], "auto_resolved")
        self.assertTrue(ev1["unblock_receipt"]["queue_updated"])
        self.assertEqual(ev1["unblock_receipt"]["status_transition"], "blocked->in_progress")
        self.assertTrue(ev1["unblock_receipt"]["steer_saved"])
        self.assertFalse(ev1["unblock_receipt"]["herdr_delivered"])
        self.assertFalse(ev1["unblock_receipt"]["invoked"])

        # Second run with working herdr stub on same event_id -> retries unblock and achieves herdr_delivered=True, invoked=True
        herdr_args_log = self.root / "herdr-args.txt"
        herdr_stub.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" > {str(herdr_args_log)!r}\nexit 0\n", encoding="utf-8")
        ev2 = json.loads(self.run_cli(
            OWNER_GATE, "evaluate", "--goal", "f6-goal", "--task", "T1", "--blocker-id", "b-retry",
            "--title", "Safe tiebreak", "--options-json", '["opt_a", "opt_b"]', "--recommended", "opt_a",
            "--handoff-dir", str(handoff_dir), "--deliver-herdr", "--ledger-path", str(ledger_path), "--json",
            env_extra=env_with_bin,
        ).stdout)
        self.assertTrue(ev2["deduplicated"])
        self.assertTrue(ev2["retried_unblock"])
        self.assertTrue(ev2["unblock_receipt"]["herdr_delivered"])
        self.assertTrue(ev2["unblock_receipt"]["invoked"])
        self.assertIn("agent prompt t1-writer-agent", herdr_args_log.read_text(encoding="utf-8"))


class TK13CandidatePoolsTests(ZeroManualFixture):
    def test_story_candidate_pool_ingests_only_verified_goal_done_and_never_publishes(self):
        handoff_root = self.root / "handoff"
        # Goal 1: Valid GOAL_DONE + PR + R10 + raw PII/secret to scrub
        g_valid = handoff_root / "goal-shipped"
        (g_valid / "receipts").mkdir(parents=True)
        (g_valid / "spec.md").write_text("# Shipped Feature\n- Owned: `skills/story-craft/SKILL.md`\n", encoding="utf-8")
        (g_valid / "ledger.md").write_text(
            "# Goal: goal-shipped\n"
            "- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | pr=https://github.com/LeePepe/user-skills/pull/999 | commit_sha=abcdef123456\n",
            encoding="utf-8",
        )
        (g_valid / "receipts/FINAL_REPORT.md").write_text(
            f"Root cause H2 fixed in {SYNTHETIC_USER_PATH} with token {SYNTHETIC_SECRET_TOKEN} and delta 12 -> 16 green nodes; contract lock added.\n",
            encoding="utf-8",
        )

        # Goal 2: GOAL_DONE with outcome=superseded -> must skip
        g_sup = handoff_root / "goal-superseded"
        (g_sup / "receipts").mkdir(parents=True)
        (g_sup / "ledger.md").write_text("- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | outcome=superseded | commit_sha=1111111\n", encoding="utf-8")
        (g_sup / "receipts/FINAL_REPORT.md").write_text("Superseded goal receipt content.\n", encoding="utf-8")

        # Goal 3: In-progress without GOAL_DONE -> must skip
        g_wip = handoff_root / "goal-wip"
        g_wip.mkdir(parents=True)
        (g_wip / "ledger.md").write_text("- 2026-12-05T10:00:00Z | EVT=DISPATCHED | commit_sha=2222222\n", encoding="utf-8")

        # Goal 4: GOAL_DONE without any PR, commit SHA, or non-empty receipt -> must skip
        g_no_ev = handoff_root / "goal-no-evidence"
        g_no_ev.mkdir(parents=True)
        (g_no_ev / "ledger.md").write_text("- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | note=claimed done without evidence\n", encoding="utf-8")

        # Goal 5 (F7): Prose instruction mentioning EVT=GOAL_DONE with status: accepting and planned PR in spec.md -> must skip
        g_instr = handoff_root / "goal-instruction-only"
        (g_instr / "receipts").mkdir(parents=True)
        (g_instr / "spec.md").write_text("# Planned\nTarget PR https://github.com/LeePepe/user-skills/pull/1234\n", encoding="utf-8")
        (g_instr / "ledger.md").write_text(
            "# Goal: goal-instruction-only\n- status: accepting\nAfter approval, record EVT=GOAL_DONE in ledger.\n"
            "## Events\n- 2026-12-05T10:00:00Z | EVT=DISPATCHED | task=T1\n",
            encoding="utf-8",
        )
        (g_instr / "receipts/GOAL_REVIEW-r1.md").write_text("Review result: V5=FAIL; PR #1234 NOT merged; all tests failed.\n", encoding="utf-8")

        # Goal 6 (F7): Real GOAL_DONE event line, but only unmerged spec PR + failed review receipt -> must skip
        g_failed_ev = handoff_root / "goal-unmerged-receipt"
        (g_failed_ev / "receipts").mkdir(parents=True)
        (g_failed_ev / "spec.md").write_text("# Spec\nPlanned https://github.com/LeePepe/user-skills/pull/5678\n", encoding="utf-8")
        (g_failed_ev / "ledger.md").write_text(
            "# Goal: goal-unmerged-receipt\n## Events\n- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | note=closed\n",
            encoding="utf-8",
        )
        (g_failed_ev / "receipts/R1.md").write_text("Verdict: V5=FAIL, PR NOT merged.\n", encoding="utf-8")

        # Goal 7 (F7 r2): Claimed GOAL_DONE without evidence + R10 receipt containing unstructured GOAL_DONE prose -> must skip
        g_todo_prose = handoff_root / "goal-todo-prose-receipt"
        (g_todo_prose / "receipts").mkdir(parents=True)
        (g_todo_prose / "ledger.md").write_text(
            "# Goal: goal-todo-prose-receipt\n## Events\n- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | note=claimed\n",
            encoding="utf-8",
        )
        (g_todo_prose / "receipts/R10.md").write_text(
            "TODO: add GOAL_DONE after actual completion succeeds; this is only an instruction and no evidence yet\n",
            encoding="utf-8",
        )

        # Goal 8 (F7 r2): Cancelled header `- status: cancelled` despite an older valid GOAL_DONE event -> must skip
        g_cancelled_hdr = handoff_root / "goal-cancelled-header"
        (g_cancelled_hdr / "receipts").mkdir(parents=True)
        (g_cancelled_hdr / "ledger.md").write_text(
            "# Goal: goal-cancelled-header\n- status: cancelled\n## Events\n"
            "- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | pr=https://github.com/LeePepe/user-skills/pull/777 | commit_sha=abcdef123456\n",
            encoding="utf-8",
        )
        (g_cancelled_hdr / "receipts/FINAL_REPORT.md").write_text("V5=PASS\nCommit SHA: abcdef123456\n", encoding="utf-8")

        # Goal 9 (F7 r2): Queue status `superseded` or later `EVT=GOAL_CANCELLED` after `EVT=GOAL_DONE` -> must skip
        g_later_cancel = handoff_root / "goal-later-cancelled"
        (g_later_cancel / "receipts").mkdir(parents=True)
        (g_later_cancel / "queue.json").write_text(json.dumps({"status": "superseded", "tasks": []}), encoding="utf-8")
        (g_later_cancel / "ledger.md").write_text(
            "# Goal: goal-later-cancelled\n## Events\n"
            "- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | commit_sha=abcdef123456\n"
            "- 2026-12-05T11:00:00Z | EVT=GOAL_CANCELLED | reason=reverted\n",
            encoding="utf-8",
        )
        (g_later_cancel / "receipts/FINAL_REPORT.md").write_text("V5=PASS\nCommit SHA: abcdef123456\n", encoding="utf-8")

        # Goal 10 (F7 r3): Negated instruction mentioning V5=PASS without completion provenance -> must skip
        g_neg_v5 = handoff_root / "goal-negated-v5-instruction"
        (g_neg_v5 / "receipts").mkdir(parents=True)
        (g_neg_v5 / "ledger.md").write_text(
            "# Goal: goal-negated-v5-instruction\n## Events\n- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | note=claimed complete\n",
            encoding="utf-8",
        )
        (g_neg_v5 / "receipts/R10.md").write_text(
            "Do not record V5=PASS until validation succeeds; the goal is awaiting review.\n",
            encoding="utf-8",
        )

        # Goal 11 (F7-R4 positive control): Canonical bold/backtick R10 Markdown SHA evidence with GOAL_DONE -> must ingest!
        g_r10_bold = handoff_root / "goal-r10-bold-sha"
        (g_r10_bold / "receipts").mkdir(parents=True)
        (g_r10_bold / "ledger.md").write_text(
            "# Goal: goal-r10-bold-sha\n## Events\n- 2026-12-05T10:00:00Z | EVT=GOAL_DONE | note=completed\n",
            encoding="utf-8",
        )
        (g_r10_bold / "receipts/R10.md").write_text(
            "**V5=PASS**\n- **Commit SHA**: `abcdef123456`\n",
            encoding="utf-8",
        )

        pool_path = self.home / ".local/state/story-craft/candidates.jsonl"
        wm_path = self.home / ".local/state/story-craft/ingest-watermark.json"
        ing1 = self.run_cli(
            STORY_POOL,
            "ingest-completed-goals",
            "--handoff-root", str(handoff_root),
            "--pool-path", str(pool_path),
            "--watermark-path", str(wm_path),
            "--json",
        )
        self.assertEqual(ing1.returncode, 0, ing1.stderr)
        p1 = json.loads(ing1.stdout)
        self.assertTrue(p1["ok"])
        self.assertFalse(p1["auto_publish"])
        self.assertEqual(p1["added_count"], 2)
        self.assertEqual(p1["added_ids"], ["story:goal-r10-bold-sha", "story:goal-shipped"])
        self.assertEqual(stat.S_IMODE(pool_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(pool_path.stat().st_mode), 0o600)

        raw_pool = pool_path.read_text(encoding="utf-8")
        self.assertNotIn(SYNTHETIC_USER_PREFIX, raw_pool)
        self.assertNotIn(SYNTHETIC_SECRET_PREFIX, raw_pool)

        # Idempotent re-run -> 0 added, 2 deduplicated
        ing2 = json.loads(self.run_cli(
            STORY_POOL, "ingest-completed-goals", "--handoff-root", str(handoff_root),
            "--pool-path", str(pool_path), "--watermark-path", str(wm_path), "--json",
        ).stdout)
        self.assertEqual((ing2["added_count"], ing2["deduplicated_count"]), (0, 2))

        lst = json.loads(self.run_cli(STORY_POOL, "list", "--status", "queued_local", "--pool-path", str(pool_path), "--json").stdout)
        self.assertEqual(lst["total_count"], 2)
        bold_cand = next(c for c in lst["candidates"] if c["candidate_id"] == "story:goal-r10-bold-sha")
        self.assertEqual(bold_cand["completion_evidence"]["commits"], ["abcdef123456"])
        cand = next(c for c in lst["candidates"] if c["candidate_id"] == "story:goal-shipped")
        self.assertFalse(cand["auto_publish"])
        self.assertTrue(cand["desensitized"])
        for k in ("provenance", "pivot", "delta", "takeaway"):
            self.assertTrue(cand[k])

    def test_skill_contract_enqueue_evolution_threshold_and_dedup(self):
        queue_path = self.home / ".local/state/skill-contract/evolution-queue.jsonl"
        # 1. Consecutive breaches = 1 (< min_breaches 2) -> below_threshold
        r_low = json.loads(self.run_cli(
            SKILL_CONTRACT, "enqueue-evolution",
            "--skill", "howto", "--metric-key", "token_bloat", "--metric-value", "1.4",
            "--consecutive-breaches", "1", "--min-breaches", "2",
            "--queue-path", str(queue_path), "--json",
        ).stdout)
        self.assertEqual(r_low["enqueued_count"], 0)
        self.assertEqual(r_low["below_threshold"], ["skill-evo:howto:token_bloat"])

        # 2. Consecutive breaches = 2 -> enqueued once, deduplicated on repeat
        args_ok = (
            "enqueue-evolution", "--skill", "howto", "--metric-key", "token_bloat",
            "--metric-value", "1.8", "--consecutive-breaches", "2", "--min-breaches", "2",
            "--queue-path", str(queue_path), "--json",
        )
        r_ok = json.loads(self.run_cli(SKILL_CONTRACT, *args_ok).stdout)
        self.assertEqual(r_ok["enqueued_count"], 1)
        self.assertEqual(stat.S_IMODE(queue_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(queue_path.stat().st_mode), 0o600)

        r_dup = json.loads(self.run_cli(SKILL_CONTRACT, *args_ok).stdout)
        self.assertEqual(r_dup["enqueued_count"], 0)
        self.assertEqual(r_dup["deduplicated"], ["skill-evo:howto:token_bloat"])

        # 3. ROI report ingestion
        roi_file = self.root / "skills-roi.json"
        roi_file.write_text(json.dumps({
            "low_roi_proposals": [{"skill": "story-craft", "metric_key": "uptake_drop", "metric_value": 0.12, "reason": "Low uptake"}],
        }), encoding="utf-8")
        r_roi = json.loads(self.run_cli(
            SKILL_CONTRACT, "enqueue-evolution", "--from-roi-report", str(roi_file),
            "--queue-path", str(queue_path), "--json",
        ).stdout)
        self.assertEqual(r_roi["enqueued_count"], 1)
        self.assertEqual(r_roi["enqueued"][0]["dedup_key"], "skill-evo:story-craft:uptake_drop")


class C4DownstreamRadarBridgeTests(ZeroManualFixture):
    @unittest.skipUnless(DOWNSTREAM_BRIDGE.is_file(), "Local AIDash capability_radar_bridge.py not mounted")
    def test_capability_radar_v1_is_100_percent_compatible_with_aidash_bridge(self):
        radar_mod = _load_module("radar_c4_test", RADAR_SCRIPT)
        bridge_mod = _load_module("aidash_bridge_c4_test", DOWNSTREAM_BRIDGE)
        snapshot = radar_mod.build_capability_radar(
            repo_root=REPO_ROOT, dev_root=self.root / "dev", home_dir=self.home,
            now="2026-12-05T00:00:00Z", hostname_override="mac-mini", profile="personal", no_aidata=True,
        )
        snap_path = self.root / "capability-radar.json"
        radar_mod.atomic_write_json(snap_path, snapshot)
        projected = bridge_mod.load_capability_radar_summary(
            snap_path, reference_now=radar_mod.parse_utc_now("2026-12-05T01:00:00Z"),
        )
        self.assertEqual(projected["status"], "observed")
        wf = projected["workflow_readiness"]
        self.assertEqual(wf["total_nodes"], 31)
        self.assertEqual(wf["by_lamp"]["green"], 16)
        self.assertEqual(wf["broken_edges_open"], 9)
        by_eid = {e["edge_id"]: e for e in wf["broken_edges"]}
        for tk in ("TK-07", "TK-12", "TK-13"):
            self.assertEqual(by_eid[tk]["probe_status"], "verified_closed")


if __name__ == "__main__":
    unittest.main()
