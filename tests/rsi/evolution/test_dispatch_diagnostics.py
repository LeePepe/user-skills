import json
import os
import tempfile
import unittest
from pathlib import Path
from rsi_evolution.dispatch_diagnostics import DispatchEvent, build_isolated_source_config, extract_cindy_dispatch_records, screen_l1_point_in_time
from rsi_evolution.dispatch_planner import build_l3_recommendations

class DispatchDiagnosticsTests(unittest.TestCase):
    def test_nested_and_status_dedup(self):
        events = extract_cindy_dispatch_records([
            {"sessionId":"s","createdAt":"2026-01-01T00:00:00Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"update remote schema"}}},
            {"sessionId":"s","createdAt":"2026-01-01T00:00:01Z","role":"tool_result","content":{"toolName":"dispatch","toolUseId":"c","isError":True}},
        ])
        self.assertEqual(len(events), 1); self.assertEqual(events[0].outcome_status, "failed")
        self.assertIsNone(events[0].actual_model)

    def test_prefix_and_structural_risk(self):
        mixed = extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","tool_name":"x","task":"alter remote board schema and fix local patrol script"}])
        self.assertEqual(screen_l1_point_in_time(mixed)[0]["verdict"], "split_required")
        self.assertEqual(screen_l1_point_in_time(mixed, cutoff_index=1), screen_l1_point_in_time(mixed + mixed, cutoff_index=1))

    def test_isolated_config_and_plan(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"input.jsonl"; p.write_text("{}\n")
            cfg=build_isolated_source_config(paths=[p]); self.assertEqual(cfg["files_discovered"],1)
            with self.assertRaises(ValueError): build_isolated_source_config(paths=[p], max_files_per_run=2)
        event=DispatchEvent("c","s",1,planes=("remote_schema_or_view","local_automation_infra"),write_surfaces=("remote_views_schema","patrol_automation"))
        l1=screen_l1_point_in_time([event]); plan=build_l3_recommendations(l1,{},[event])
        self.assertFalse(plan["replay_verification"]["has_cycle"]); self.assertEqual(plan["controlled_simulation"]["duplicate_writes_on_replay"],0)

if __name__ == "__main__": unittest.main()
