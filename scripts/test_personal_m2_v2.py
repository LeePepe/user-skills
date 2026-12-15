#!/usr/bin/env python3
"""Unit and CLI integration tests for personal-m2-assistant v2 (Phase 1 -> Phase 4)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
ROUTER_SCRIPT = REPO_ROOT / "skills" / "personal-m2-assistant" / "scripts" / "m2-router.py"
SCRIPTS_DIR = REPO_ROOT / "skills" / "personal-m2-assistant" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from m2_router_core.domain_map import load_domain_map
from m2_router_core.library_and_pow import (
    extract_proof_of_work,
    ingest_assignment_pow,
    render_inbox_view,
    render_library_view,
)
from m2_router_core.m2_store import (
    M2LedgerStore,
    PERSONAL_LANE,
    PERSONAL_SSOT_BOARD,
    WORK_LANE,
    WORK_SSOT_BOARD,
    assert_lane_isolation,
    resolve_board_lane,
    resolve_ledger_db_path,
    sync_work_board_cache,
)
from m2_router_core.m3_boundary_guard import check_boundary, check_round_budget
from m2_router_core.reactions import evaluate_reaction
from m2_router_core.space_tidy import run_space_tidy


class PersonalM2V2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "m2-cache.sqlite3"
        self.store = M2LedgerStore(self.db_path)
        self.domain_map = load_domain_map()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # --- Phase 1: Dual-lane SSOT & privacy wall ---
    def test_dual_lane_ssot_resolution_and_privacy_wall(self) -> None:
        self.assertEqual(resolve_board_lane("sapphire-notification", self.domain_map), (WORK_LANE, WORK_SSOT_BOARD))
        self.assertEqual(resolve_board_lane("voxpocket", self.domain_map), (PERSONAL_LANE, PERSONAL_SSOT_BOARD))
        self.assertEqual(resolve_board_lane("skills-workflow", self.domain_map), (PERSONAL_LANE, PERSONAL_SSOT_BOARD))

        with self.assertRaisesRegex(ValueError, "PRIVACY_WALL_VIOLATION"):
            assert_lane_isolation(PERSONAL_SSOT_BOARD, WORK_LANE)
        with self.assertRaisesRegex(ValueError, "PRIVACY_WALL_VIOLATION"):
            assert_lane_isolation(WORK_SSOT_BOARD, PERSONAL_LANE)
        with self.assertRaisesRegex(ValueError, "FORBIDDEN_DB_PATH"):
            resolve_ledger_db_path(self.tmp_dir / "cindy-state.db")

    def test_sync_work_board_cache_from_fixture(self) -> None:
        res = sync_work_board_cache(
            self.store,
            work_board_payload=[
                {"number": 42, "title": "[SmartBanner] Round 5 decision", "status": "⚡ Needs Me", "topic_id": "sapphire-smartbanner"},
                {"number": 43, "title": "[AutoQA] Weekly patrol", "status": "In Progress", "topic_id": "sapphire-dsat-qa-de"},
            ],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["synced_spaces"], 2)
        self.assertEqual(res["synced_decisions"], 1)
        decisions = self.store.list_decisions(lane=WORK_LANE)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["ssot_board"], WORK_SSOT_BOARD)
        self.assertEqual(decisions[0]["ssot_ref"], "work-board#42")

    # --- Phase 2: Proof-of-Work, Library, Inbox ---
    def test_pow_extraction_library_and_inbox(self) -> None:
        pow_obj = extract_proof_of_work({
            "summary": "Completed handoff/notify/spec.md and opened https://example.com/org/repo/pull/88 — all unit tests passed.",
            "sessionUrl": "cindy://session/abc",
        })
        self.assertEqual(pow_obj["verification"]["status"], "passed")
        kinds = {a["kind"] for a in pow_obj["artifacts"]}
        self.assertIn("spec", kinds)
        self.assertIn("pr", kinds)

        ingest_assignment_pow(
            self.store,
            assignment_id="a-work-1",
            space_id="sapphire-notification",
            topic_id="sapphire-notification",
            domain_map=self.domain_map,
            ssot_ref="work-board#10",
            session_url="cindy://session/work-1",
            pow_source={
                "summary": "Delivered https://example.com/pull/10 tests passed",
                "needs_owner_decision": True,
                "open_risks": ["Confirm 50% flight ramp"],
            },
        )
        ingest_assignment_pow(
            self.store,
            assignment_id="a-personal-1",
            space_id="voxpocket",
            topic_id="voxpocket",
            domain_map=self.domain_map,
            ssot_ref="TIA-500",
            session_url="cindy://session/pers-1",
            pow_source={"summary": "Updated handoff/voxpocket/design.md"},
        )

        lib = render_library_view(self.store)
        self.assertEqual(lib["work_count"], 1)
        self.assertEqual(lib["personal_count"], 1)
        self.assertIn("SSOT: `work-board`", lib["markdown"])
        self.assertIn("SSOT: `linear-board`", lib["markdown"])

        inbox = render_inbox_view(self.store)
        self.assertEqual(inbox["total"], 1)
        dec_id = inbox["decisions"][0]["decision_id"]
        resolved = self.store.resolve_decision(dec_id, "Approved 50% ramp")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(render_inbox_view(self.store)["total"], 0)

    # --- Phase 3: Declarative Reactions & Runtime Round-Budget ---
    def test_reactions_idempotency_grok_and_escalations(self) -> None:
        # Grok protection short-circuit
        grok = evaluate_reaction(
            {"kind": "empty_response", "space_id": "voxpocket", "plan_id": "p1", "slot_id": "s1"},
            store=self.store,
            domain_map=self.domain_map,
            grok_protected=True,
        )
        self.assertEqual(grok["action"], "skipped_grok_quota")

        # Readonly permission prompt with valid apply receipt -> auto_allow_readonly, second time -> skipped_dedup
        ev_perm = {
            "kind": "permission_prompt",
            "plan_id": "p1",
            "slot_id": "s1",
            "run_seq": 1,
            "space_id": "voxpocket",
            "prompt_text": "Allow path access to ~/Development/VoxPocket",
        }
        r1 = evaluate_reaction(ev_perm, store=self.store, domain_map=self.domain_map, has_valid_apply_receipt=True)
        self.assertEqual(r1["action"], "auto_allow_readonly")
        r1_dup = evaluate_reaction(ev_perm, store=self.store, domain_map=self.domain_map, has_valid_apply_receipt=True)
        self.assertEqual(r1_dup["action"], "skipped_dedup")
        self.assertTrue(r1_dup["deduplicated"])

        # CI failures route back to Domain M2 up to max_ci_retries, then escalate to Inbox
        for idx in range(1, 4):
            res = evaluate_reaction(
                {
                    "kind": "m1_ci_failed",
                    "plan_id": "p2",
                    "slot_id": "s2",
                    "run_seq": idx,
                    "assignment_id": "assign-ci",
                    "space_id": "skills-workflow",
                    "summary": f"CI failure attempt {idx}",
                },
                store=self.store,
                domain_map=self.domain_map,
                max_ci_retries=2,
            )
            if idx <= 2:
                self.assertEqual(res["action"], "route_back_to_domain_m2")
            else:
                self.assertEqual(res["action"], "escalate_to_inbox")
                self.assertIsNotNone(res["decision"])

        # assignment_done ingests PoW & marks space needs_tidy
        done_res = evaluate_reaction(
            {
                "kind": "assignment_done",
                "plan_id": "p3",
                "slot_id": "s3",
                "run_seq": 1,
                "space_id": "voxpocket",
                "summary": "Finished handoff/voxpocket/spec.md all tests passed",
            },
            store=self.store,
            domain_map=self.domain_map,
        )
        self.assertEqual(done_res["action"], "ingest_pow_and_schedule_tidy")
        self.assertTrue(self.store.get_space("voxpocket")["needs_tidy"])

    def test_m3_runtime_round_budget(self) -> None:
        events = [
            {"toolName": "bash", "command": "python3 m2-router.py --plan --message 'check'"},
            {"toolName": "list_sessions", "step_id": "step-1"},
            {"toolName": "get_task_digest", "step_id": "step-1"},
            {"toolName": "send_to_session", "target_session_id": "m2-vox"},
            {"toolName": "get_task_digest", "step_id": "step-2"},
        ]
        rb = check_round_budget(events, max_metadata_rounds=2)
        self.assertTrue(rb["ok"])
        self.assertEqual(rb["rounds_used"], 2)
        self.assertEqual(rb["free_calls"], 2)

        events.append({"toolName": "list_session_queue", "step_id": "step-3"})
        rb_over = check_round_budget(events, max_metadata_rounds=2)
        self.assertFalse(rb_over["ok"])
        self.assertEqual(rb_over["code"], "M3_ROUND_BUDGET_EXCEEDED")

        boundary = check_boundary(events, max_metadata_rounds=2, enforce_round_budget=True)
        self.assertFalse(boundary["ok"])
        self.assertEqual(boundary["first_violation"]["code"], "M3_ROUND_BUDGET_EXCEEDED")

    # --- Phase 4: Jev-driven optimistic-lock SpaceTidy ---
    def test_space_tidy_jev_and_three_publish_gates(self) -> None:
        original_summary = "\n".join([
            "## Locked",
            "- SSOT: linear-board (TIA-500)",
            "- Must keep Swift 6 strict concurrency",
            "",
            "## History",
            "- Checked issue 1",
            "- Checked issue 1",
            "- Checked issue 2",
            "- Checked issue 3",
            "- Checked issue 4",
            "- Checked issue 5",
        ])
        self.store.upsert_space(
            space_id="voxpocket",
            lane=PERSONAL_LANE,
            summary_md=original_summary,
            needs_tidy=True,
        )

        # Gate 1: stale revision rejected
        stale = run_space_tidy(
            self.store,
            "voxpocket",
            mock_jev={"answers": {"tidy_mode": {"choice": "COMPACT_HISTORY"}}},
            expected_revision_override=999,
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["code"], "TIDY_STALE_REVISION")

        # Gate 2: mutated locked section rejected
        mutated = run_space_tidy(
            self.store,
            "voxpocket",
            candidate_override="## Locked\n- CHANGED\n\n## History\n- Short",
        )
        self.assertFalse(mutated["ok"])
        self.assertIn("TIDY_LOCKED_SECTION_MUTATED", mutated["code"])

        # Gate 3: non-shrunk summary rejected
        bloated = run_space_tidy(
            self.store,
            "voxpocket",
            candidate_override=original_summary + "\n- extra bloat line",
        )
        self.assertFalse(bloated["ok"])
        self.assertEqual(bloated["code"], "TIDY_NOT_SHRUNK")

        # Jev SKIP_ALREADY_CONCISE respected
        skipped = run_space_tidy(
            self.store,
            "voxpocket",
            mock_jev={"answers": {"tidy_mode": {"choice": "SKIP_ALREADY_CONCISE"}}},
        )
        self.assertTrue(skipped["ok"])
        self.assertEqual(skipped["code"], "TIDY_SKIPPED_BY_JEV")

        # Valid Jev COMPACT_HISTORY publishes, increments revision, and archives old summary
        ok_res = run_space_tidy(
            self.store,
            "voxpocket",
            mock_jev={"answers": {"tidy_mode": {"choice": "COMPACT_HISTORY"}}},
        )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["code"], "TIDY_PUBLISHED")
        self.assertEqual(ok_res["revision"], 2)
        self.assertLess(ok_res["new_len"], ok_res["previous_len"])
        self.assertEqual(len(self.store.list_space_archives("voxpocket")), 1)
        updated = self.store.get_space("voxpocket")
        self.assertIn("- Must keep Swift 6 strict concurrency", updated["summary_md"])
        self.assertFalse(updated["needs_tidy"])

    # --- End-to-end CLI subcommands ---
    def test_cli_v2_subcommands_end_to_end(self) -> None:
        pow_payload = json.dumps({
            "assignment_id": "cli-a1",
            "space_id": "sapphire-notification",
            "topic_id": "sapphire-notification",
            "ssot_ref": "work-board#77",
            "summary": "Delivered https://example.com/pull/77 tests passed",
            "needs_owner_decision": True,
            "open_risks": ["Approve flight ramp"],
        })
        p1 = subprocess.run(
            [sys.executable, str(ROUTER_SCRIPT), "--record-pow", pow_payload, "--db-file", str(self.db_path), "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        self.assertEqual(json.loads(p1.stdout)["ssot_board"], WORK_SSOT_BOARD)

        p2 = subprocess.run(
            [sys.executable, str(ROUTER_SCRIPT), "library", "--db-file", str(self.db_path), "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(json.loads(p2.stdout)["work_count"], 1)

        p3 = subprocess.run(
            [sys.executable, str(ROUTER_SCRIPT), "inbox", "--db-file", str(self.db_path), "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        self.assertEqual(json.loads(p3.stdout)["total"], 1)

        p4 = subprocess.run(
            [sys.executable, str(ROUTER_SCRIPT), "space", "--db-file", str(self.db_path), "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(p4.returncode, 0, p4.stderr)
        self.assertEqual(json.loads(p4.stdout)["total"], 1)


if __name__ == "__main__":
    unittest.main()
