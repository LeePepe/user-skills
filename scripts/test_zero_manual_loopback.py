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
        self.assertEqual(p1["added_count"], 1)
        self.assertEqual(p1["added_ids"], ["story:goal-shipped"])
        self.assertEqual(stat.S_IMODE(pool_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(pool_path.stat().st_mode), 0o600)

        raw_pool = pool_path.read_text(encoding="utf-8")
        self.assertNotIn(SYNTHETIC_USER_PREFIX, raw_pool)
        self.assertNotIn(SYNTHETIC_SECRET_PREFIX, raw_pool)

        # Idempotent re-run -> 0 added, 1 deduplicated
        ing2 = json.loads(self.run_cli(
            STORY_POOL, "ingest-completed-goals", "--handoff-root", str(handoff_root),
            "--pool-path", str(pool_path), "--watermark-path", str(wm_path), "--json",
        ).stdout)
        self.assertEqual((ing2["added_count"], ing2["deduplicated_count"]), (0, 1))

        lst = json.loads(self.run_cli(STORY_POOL, "list", "--status", "queued_local", "--pool-path", str(pool_path), "--json").stdout)
        self.assertEqual(lst["total_count"], 1)
        cand = lst["candidates"][0]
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
