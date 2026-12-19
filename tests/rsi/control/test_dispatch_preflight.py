from __future__ import annotations

import unittest

from rsi_control.dispatch_preflight import (
    compact_add_dirs,
    evaluate_dispatch_preflight,
    plan_conflict_safe_waves,
    reconcile_post_split_start,
)


class TestDispatchPreflight(unittest.TestCase):
    def test_compacts_ancestors_without_collapsing_root_or_siblings(self) -> None:
        self.assertEqual(
            compact_add_dirs(["/tmp/x/.local", "/tmp/x/.local/share/uv/tools/skillopt", "/"]),
            ("/tmp/x/.local", "/"),
        )
        self.assertEqual(compact_add_dirs(["skills/a", "skills/b", "skills/a"]), ("skills/a", "skills/b"))

    def test_pty_limit_is_checked_after_compaction(self) -> None:
        long_child = "/tmp/" + "x" * 980
        rejected = evaluate_dispatch_preflight(
            agent_name="writer-1", role="writer", serialized_command="herdr pane split",
            add_dirs=["/tmp", long_child],
        )
        self.assertTrue(rejected.allowed)
        oversized = evaluate_dispatch_preflight(
            agent_name="writer-1", role="writer", serialized_command="x" * 1000,
        )
        self.assertEqual(oversized.reason, "pty_canonical_line_limit_exceeded")

    def test_blocks_escalation_round_and_vendor_conflict(self) -> None:
        self.assertEqual(evaluate_dispatch_preflight(agent_name="writer", role="writer_escalated", serialized_command="x").reason, "forbidden_escalated_writer")
        self.assertEqual(evaluate_dispatch_preflight(agent_name="writer", role="writer", serialized_command="x", writer_round=3).reason, "writer_round_budget_exceeded")
        self.assertEqual(evaluate_dispatch_preflight(agent_name="writer", role="writer", serialized_command="x", exclude_vendor="a", resolved_vendor="a").reason, "vendor_exclusion_conflict")

    def test_rolls_back_orphan_pane(self) -> None:
        self.assertEqual(reconcile_post_split_start(split_pane_id="p1", start_exit_code=1), {"ok": False, "cleanup_pane_id": "p1", "cleanup_command": ["herdr", "pane", "close", "p1"]})

    def test_parallel_and_conflicting_waves(self) -> None:
        hypotheses = [
            {"id": "a", "owned_paths": ["skills/a"]},
            {"id": "b", "owned_paths": ["skills/b"]},
            {"id": "c", "owned_paths": ["skills/a/SKILL.md"]},
            {"id": "d", "owned_paths": ["skills/d"], "depends_on": ["b"]},
        ]
        self.assertEqual(plan_conflict_safe_waves(hypotheses), [["a", "b"], ["c", "d"]])


if __name__ == "__main__":
    unittest.main()
