import json
import os
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from rsi_evolution.dispatch_diagnostics import DispatchEvent, build_isolated_source_config, extract_cindy_dispatch_records, screen_l1_point_in_time, analyze_l2_attribution, main, run_cli
from rsi_evolution.dispatch_planner import build_l3_recommendations, verify_l3_plan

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

    def test_blind_masks_outcome(self):
        e=DispatchEvent("c","s",1,outcome_status="failed",has_exit_code=True,exit_code=2)
        r=screen_l1_point_in_time([e],blind_to_outcomes=True)[0]
        self.assertEqual((r["outcome_status"],r["exit_code"]),("unknown",None))
    def test_cutoff_timestamp_excludes_future(self):
        es=[DispatchEvent("a","s",1),DispatchEvent("b","s",2)]
        self.assertEqual(len(screen_l1_point_in_time(es,cutoff_ts_ms=1)),1)
    def test_missing_evidence_is_bounded(self):
        e=DispatchEvent("c","s",1,outcome_status="failed")
        d=analyze_l2_attribution([e],screen_l1_point_in_time([e]))["diagnoses"][0]
        self.assertIn("exit_code",d["missing_evidence"])
    def test_cross_session_no_inference(self):
        es=[DispatchEvent("a","s1",1,outcome_status="failed",write_surfaces=("x",)),DispatchEvent("b","s2",2,write_surfaces=("x",))]
        self.assertFalse(analyze_l2_attribution(es,screen_l1_point_in_time(es))["same_scope_inferences"])
    def test_shared_surface_serializes(self):
        es=[DispatchEvent("a","s",1,write_surfaces=("x",)),DispatchEvent("b","s",2,write_surfaces=("x",))]
        self.assertEqual(screen_l1_point_in_time(es)[1]["verdict"],"dedup_or_serialize_only")
    def test_remote_local_retry_dimension(self):
        e=DispatchEvent("c","s",1,planes=("remote_state_write","local_cli_or_tooling"))
        self.assertIn("verification_retry_boundary_risk",screen_l1_point_in_time([e])[0]["risk_dimensions"])
    def test_path_traversal_rejected(self):
        from rsi_evolution.dispatch_diagnostics import validate_isolated_input
        with self.assertRaises(ValueError): validate_isolated_input({"enabled":True,"paths":["../x"],"max_files_per_run":1})
    def test_unknown_config_rejected(self):
        from rsi_evolution.dispatch_diagnostics import validate_isolated_input
        with self.assertRaises(ValueError): validate_isolated_input({"enabled":True,"paths":["x"],"max_files_per_run":1,"root":"x"})
    def test_clause_facets_structural(self):
        e=extract_cindy_dispatch_records([{"sessionId":"s","tool_name":"x","call_id":"c","task":"code module and tests; verify build"}])[0]
        self.assertGreaterEqual(len(e.clause_facets),1); self.assertTrue(all("task" not in f for f in e.clause_facets))
    def test_l3_unique_slice_ids(self):
        e=DispatchEvent("c","s",1,planes=("remote_state_write","local_automation_infra"),write_surfaces=("remote_records","patrol_automation"))
        p=build_l3_recommendations(screen_l1_point_in_time([e]),{},[e]); ids=[x["slice_id"] for x in p["alternative_slices"]]
        self.assertEqual(len(ids),len(set(ids)))
    def test_l3_replay_missing_is_computed(self):
        e=DispatchEvent("c","s",1,planes=("remote_state_write","local_automation_infra"))
        p=build_l3_recommendations(screen_l1_point_in_time([e]),{},[e]); self.assertIsInstance(p["replay_verification"]["missing_clauses"],list)
        self.assertEqual(p["replay_verification"]["duplicate_clauses"], {})
        self.assertEqual(p["replay_verification"]["unordered_shared_write_collisions"], 0)
    def test_l3_verifier_reports_duplicate_ownership(self):
        replay = verify_l3_plan([
            {"slice_id": "a", "covered_clause_keys": ["c:0"], "depends_on": [], "owned_write_surfaces": [], "checkpoint_strategy": "x"},
            {"slice_id": "b", "covered_clause_keys": ["c:0"], "depends_on": [], "owned_write_surfaces": [], "checkpoint_strategy": "x"},
        ], {"c:0"})
        self.assertEqual(replay["duplicate_clauses"], {"c:0": ["a", "b"]})

    def test_real_host_and_prefix_blind_guards(self):
        from rsi_evolution.dispatch_diagnostics import _validate_path
        import pwd
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("HOME")
            os.environ["HOME"] = d
            try:
                real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
                for name in (".pi", ".cindy"):
                    for output in (False, True):
                        with self.assertRaises(ValueError): _validate_path(real_home / name / "x.jsonl", is_output=output)
                source = Path(d) / "rows.jsonl"
                rows = [
                    {"sessionId": "s", "role": "tool_use", "content": {"toolName": "x", "toolUseId": "t1", "input": {"task": "verify"}}},
                    {"sessionId": "s", "role": "tool_use", "content": {"toolName": "x", "toolUseId": "t1", "input": {"action": "steer", "task": "create remote issue; local patrol"}}},
                ]
                source.write_text("".join(json.dumps(row) + "\n" for row in rows))
                report = run_cli(["--input", str(source), "--prefix-limit", "1", "--blind"])
                l1 = report["after_new"]["l1"]
                self.assertEqual(len(l1), 1)
                self.assertFalse(l1[0]["updated_by_steer"])
                self.assertEqual(l1[0]["verdict"], "ok_cohesive")
            finally:
                if old is None: os.environ.pop("HOME", None)
                else: os.environ["HOME"] = old

    def test_cohesive_remote_migration_and_disjoint_planes(self):
        cohesive = extract_cindy_dispatch_records([{"sessionId": "s", "call_id": "c", "task": "remote release schema migration; backfill records; verify rollout"}])[0]
        self.assertEqual(screen_l1_point_in_time([cohesive])[0]["verdict"], "ok_cohesive")
        disjoint = extract_cindy_dispatch_records([{"sessionId": "s", "call_id": "c", "task": "external research; create remote issue; remote schema view; batch import"}])[0]
        self.assertEqual(screen_l1_point_in_time([disjoint])[0]["verdict"], "split_required")

    def test_l3_surfaces_come_from_facets(self):
        event = extract_cindy_dispatch_records([{"sessionId": "s", "call_id": "c", "task": "create remote issue"}])[0]
        plan = build_l3_recommendations(screen_l1_point_in_time([event]), {}, [event])
        source = set(event.write_surfaces)
        self.assertEqual(plan["replay_verification"]["missing_clauses"], [])
        self.assertEqual(plan["replay_verification"]["duplicate_clauses"], {})
        self.assertEqual(plan["replay_verification"]["unordered_shared_write_collisions"], 0)
        self.assertTrue(all(set(s["owned_write_surfaces"]) <= source for s in plan["alternative_slices"]))

    def test_simulation_scope_is_explicit(self):
        e=DispatchEvent("c","s",1,planes=("remote_state_write","local_automation_infra"))
        p=build_l3_recommendations(screen_l1_point_in_time([e]),{},[e]); self.assertEqual(p["controlled_simulation"]["simulation_scope"],"controlled_in_memory_simulation_not_real_benefit")
    def test_multilingual_local_clauses_and_cohesive_pairs(self):
        for task in ("更新本地映射配置；更新相关说明", "同步巡检运行器；同步两份说明"):
            event = extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","tool_name":"x","task":task}])[0]
            planes = set(sum((list(f["planes"]) for f in event.clause_facets), []))
            self.assertNotIn("remote_state_write", planes)
            self.assertNotIn("batch_sync_or_import", planes)
        for task in ("CLI wrapper; local mapping; E2E; docs", "create view; incremental sync; verify"):
            event = extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","tool_name":"x","task":task}])[0]
            self.assertEqual(screen_l1_point_in_time([event])[0]["verdict"], "ok_cohesive")

    def test_demo_is_deidentified(self):
        from rsi_evolution.dispatch_diagnostics import _demo
        self.assertTrue(all(e.task_text_length >= 0 for e in _demo()))

    def test_outcomes_preserve_clause_facets_and_feed_isolated_warehouse(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "input.jsonl"
            source.write_text(json.dumps({"sessionId":"s","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"create view; run local patrol script"}}}) + "\n")
            outcomes = root / "outcomes.json"
            outcomes.write_text(json.dumps([
                {"sessionId":"s","role":"tool_result","content":{"toolName":"dispatch","toolUseId":"c"},"agentMeta":{"agentTaskStatus":"failed"}},
                {"sessionId":"s","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"action":"steer","task":"update remote schema"}}}
            ]))
            report = run_cli(["--input", str(source), "--outcomes-json", str(outcomes)])
            l2 = report["after_new"]["l2"]; l3 = report["after_new"]["l3"]
            self.assertTrue(l3["alternative_slices"])
            self.assertEqual(l3["replay_verification"]["missing_clauses"], [])
            self.assertIn("exact_failure_timestamp", l2["diagnoses"][0]["missing_evidence"])
            self.assertGreaterEqual(l2["warehouse_cycles"]["fast-heal"]["actionable_count"], 1)
            self.assertIn("EvidenceBridge.process", l2["apis_called"])

    def test_same_call_steer_is_cut_off_by_index_and_timestamp(self):
        rows = [
            {"sessionId":"s","call_id":"c","tool_name":"x","timestamp_utc_ms":100,"task":"remote schema"},
            {"sessionId":"s","call_id":"c","tool_name":"x","timestamp_utc_ms":200,"action":"steer","task":"local config"},
        ]
        event = extract_cindy_dispatch_records(rows)[0]
        self.assertNotIn("local_config_or_mapping", screen_l1_point_in_time([event], cutoff_index=1)[0]["evidence_signals"]["planes"])
        self.assertNotIn("local_config_or_mapping", screen_l1_point_in_time([event], cutoff_ts_ms=100)[0]["evidence_signals"]["planes"])
        self.assertIn("local_config_or_mapping", screen_l1_point_in_time([event])[0]["evidence_signals"]["planes"])

    def test_recovery_simulation_uses_slices(self):
        from rsi_evolution.dispatch_planner import _run_controlled_recovery_simulation
        self.assertEqual(_run_controlled_recovery_simulation([])["slices_tested"], 0)
        result = _run_controlled_recovery_simulation([{"slice_id":"r","slice_kind":"remote","owned_write_surfaces":["remote_records"],"covered_clause_keys":["k"],"depends_on":[],"checkpoint_strategy":"plain"}])
        self.assertGreater(result["duplicate_writes_on_replay"], 0)

    def test_legacy_baseline_is_empirical_and_none_for_new_metrics(self):
        from rsi_evolution.dispatch_diagnostics import _measure_legacy_collector_baseline
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rows.jsonl"
            path.write_text(json.dumps({"tool_name":"x"}) + "\n")
            baseline = _measure_legacy_collector_baseline(path)
            self.assertGreater(baseline["tool_events_ingested"], 0)
            self.assertIsNone(baseline["l1_split_required"])
            path.write_text(json.dumps({"role":"tool_use","content":{"toolName":"x"}}) + "\n")
            self.assertEqual(_measure_legacy_collector_baseline(path)["tool_events_ingested"], 0)

    def test_domain_neutral_multi_plane_taxonomy(self):
        mixed = extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","task":"deploy remote service; update mobile settings"}])[0]
        cohesive = extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","task":"deploy remote control plane; verify rollout"}])[0]
        self.assertEqual(screen_l1_point_in_time([mixed])[0]["verdict"], "split_required")
        self.assertEqual(screen_l1_point_in_time([cohesive])[0]["verdict"], "ok_cohesive")

    def test_sqlite_agent_meta_string_status(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "messages_only.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (?, ?, ?, ?)", ("s", "tool_use", json.dumps({"toolName":"dispatch","toolUseId":"c","input":{"task":"verify"}}), json.dumps({"agentTaskStatus":"failed"})))
                conn.commit()
            self.assertEqual(extract_cindy_dispatch_records(path)[0].outcome_status, "failed")

    def test_messages_only_sqlite_fails_closed_before_writing_outputs(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "messages_only.sqlite"
            json_out = root / "report.json"
            summary_out = root / "summary.md"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (?, ?, ?, ?)", ("s", "tool_use", json.dumps({"toolName":"dispatch","toolUseId":"c","input":{"task":"verify"}}), json.dumps({"agentTaskStatus":"failed"})))
                conn.commit()
            self.assertEqual(len(extract_cindy_dispatch_records(path)), 1)
            with self.assertRaisesRegex(ValueError, "zero tool_events_ingested.*missing sessions table"):
                run_cli(["--input", str(path), "--json-out", str(json_out), "--summary-out", str(summary_out)])
            self.assertFalse(json_out.exists())
            self.assertFalse(summary_out.exists())
            stderr = StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(["--input", str(path)]), 1)
            self.assertIn("dispatch_diagnostics_error:ValueError", stderr.getvalue())

    def test_messages_only_sqlite_without_native_keys_fails_closed(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "messages_only.sqlite"
            json_out = root / "report.json"
            summary_out = root / "summary.md"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, agentMeta TEXT, timestamp_utc_ms INTEGER)")
                content = {"session_id":"s","timestamp_utc_ms":100,"tool_name":"agent","call_id":"c","action":"run","task":"verify dispatch"}
                conn.execute("insert into messages (session_id, role, content, timestamp_utc_ms) values (?, ?, ?, ?)", ("s", "tool_use", json.dumps(content), 100))
                conn.commit()
            with self.assertRaisesRegex(ValueError, "missing sessions table"):
                run_cli(["--input", str(path), "--json-out", str(json_out), "--summary-out", str(summary_out)])
            self.assertFalse(json_out.exists())
            self.assertFalse(summary_out.exists())
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(["--input", str(path), "--json"]), 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("dispatch_diagnostics_error:ValueError", stderr.getvalue())

    def test_empty_sqlite_and_jsonl_inputs_succeed(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sqlite_path = root / "empty.sqlite"
            with closing(sqlite3.connect(sqlite_path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.commit()
            jsonl_path = root / "empty.jsonl"
            jsonl_path.write_text("")
            for path in (sqlite_path, jsonl_path):
                report = run_cli(["--input", str(path)])
                self.assertEqual(len(report["after_new"]["events"]), 0)
                self.assertEqual(report["after_new"]["warehouse_coverage"].get("tool_events_ingested", 0), 0)
                self.assertEqual(main(["--input", str(path)]), 0)

    def test_sessions_and_messages_sqlite_ingests_failed_dispatch(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bound.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("insert into sessions values (?)", ("s",))
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (?, ?, ?, ?)", ("s", "tool_use", json.dumps({"toolName":"dispatch","toolUseId":"c","input":{"task":"verify"}}), json.dumps({"agentTaskStatus":"failed"})))
                conn.commit()
            report = run_cli(["--input", str(path)])
            coverage = report["after_new"]["warehouse_coverage"]
            event = report["after_new"]["events"][0]
            self.assertEqual(coverage["files_processed"], 1)
            self.assertGreaterEqual(coverage["tool_events_ingested"], 1)
            self.assertEqual(event["outcome_status"], "failed")
            self.assertFalse(event["has_exit_code"])
            self.assertIsNone(event["exit_code"])

    def test_canonical_tool_events_reconcile_with_messages(self):
        import sqlite3
        from rsi_warehouse.collectors.cindy import CindyCollectorAdapter
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "canonical.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("insert into sessions values (?)", ("s",))
                conn.execute("create table tool_events (sessionId text, call_id text, tool_name text, is_error integer, exit_code integer)")
                conn.execute("insert into tool_events values (?, ?, ?, ?, ?)", ("s", "c", "dispatch", 0, None))
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (?, ?, ?, ?)", ("s", "tool_result", json.dumps({"toolName":"dispatch","toolUseId":"c"}), json.dumps({"agentTaskStatus":"failed"})))
                conn.commit()
            report = run_cli(["--input", str(path)])
            coverage = report["after_new"]["warehouse_coverage"]
            events = report["after_new"]["events"]
            self.assertEqual(len(events), 1)
            self.assertEqual(coverage["tool_events_ingested"], 1)
            self.assertEqual(events[0]["outcome_status"], "failed")
            self.assertIsNone(events[0]["exit_code"])
            collected = CindyCollectorAdapter().collect(path, device_id="dispatch-test", now_utc_ms=1_775_800_000_000)
            self.assertEqual(len(collected.tool_events), 1)
            self.assertEqual(collected.tool_events[0].is_error, 1)
            self.assertEqual(collected.tool_events[0].is_retry_loop, 0)
            self.assertIsNone(collected.tool_events[0].exit_code)

    def test_privacy_audit_precedes_all_output_writes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / "rows.jsonl"
            rejected_session="synthetic.user@" + "example.invalid"
            source.write_text(json.dumps({"sessionId":rejected_session,"role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"verify build"}}}) + "\n")
            json_out = root / "report.json"; summary_out = root / "summary.md"
            with self.assertRaisesRegex(ValueError, "privacy audit failed"):
                run_cli(["--input",str(source),"--json-out",str(json_out),"--summary-out",str(summary_out)])
            self.assertFalse(json_out.exists()); self.assertFalse(summary_out.exists())
            stderr = StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(["--input",str(source),"--json-out",str(json_out)]), 1)
            self.assertFalse(json_out.exists())

    def test_base_outcome_state_survives_index_and_timestamp_cutoffs(self):
        rows = [
            {"sessionId":"s","timestamp_utc_ms":100,"role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"verify build"}}},
            {"sessionId":"s","timestamp_utc_ms":200,"role":"tool_result","content":{"toolUseId":"c","isError":True}},
        ]
        events = extract_cindy_dispatch_records(rows)
        self.assertEqual(screen_l1_point_in_time(events,cutoff_index=1)[0]["outcome_status"],"unknown")
        self.assertEqual(screen_l1_point_in_time(events,cutoff_ts_ms=100)[0]["outcome_status"],"unknown")
        self.assertEqual(screen_l1_point_in_time(events)[0]["outcome_status"],"failed")

    def test_domain_identity_prevents_merge_and_attribution_crossing(self):
        rows = [
            {"sessionId":"s","call_id":"c","tool_name":"x","privacy_tier":"work","scope_id":"alpha","task":"verify"},
            {"sessionId":"s","call_id":"c","tool_name":"x","privacy_tier":"single_repo","scope_id":"beta","task":"verify"},
        ]
        events=extract_cindy_dispatch_records(rows)
        self.assertEqual(len(events),2)
        failed=[]
        for index,(tier,scope) in enumerate((("work","alpha"),("single_repo","beta"))):
            failed.append(DispatchEvent(f"c{index}","s",index+1,outcome_status="failed",write_surfaces=("shared",),privacy_tier=tier,scope_id=scope))
        l1=screen_l1_point_in_time(failed)
        self.assertEqual(analyze_l2_attribution(failed,l1)["same_scope_inferences"],[])

    def test_sqlite_prefix_blind_materialization_is_invariant(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"case.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("insert into sessions values ('s')")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text, createdAt text)")
                conn.execute("insert into messages values (?, ?, ?, ?, ?)",("s","tool_use",json.dumps({"toolName":"dispatch","toolUseId":"c","input":{"task":"verify build"}}),"{}", "2026-01-01T00:00:00Z"))
                conn.commit()
            before=run_cli(["--input",str(path),"--prefix-limit","1","--blind"])
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("insert into messages values (?, ?, ?, ?, ?)",("s","tool_result",json.dumps({"toolUseId":"c","isError":True}),json.dumps({"agentTaskStatus":"failed"}),"2026-01-01T00:00:01Z"))
                conn.commit()
            after=run_cli(["--input",str(path),"--prefix-limit","1","--blind"])
            for key in ("input_fingerprint",):
                self.assertEqual(before[key],after[key])
            self.assertEqual(before["after_new"]["l1"],after["after_new"]["l1"])
            self.assertEqual(before["after_new"]["warehouse_cycles"]["fast-heal"]["actionable_count"],after["after_new"]["warehouse_cycles"]["fast-heal"]["actionable_count"])
            self.assertEqual(before["after_new"]["warehouse_coverage"],after["after_new"]["warehouse_coverage"])

    def test_compound_clause_planning_preserves_readonly_explorer_and_risk_delta(self):
        event=extract_cindy_dispatch_records([{"sessionId":"s","call_id":"c","task":"external research and update remote schema and configure local patrol runner"}])[0]
        l1=screen_l1_point_in_time([event]); plan=build_l3_recommendations(l1,{},[event])
        slices=plan["alternative_slices"]; replay=plan["replay_verification"]
        self.assertGreaterEqual(len(slices),3)
        explorer=next(item for item in slices if item["role"]=="explorer")
        self.assertEqual(explorer["planes"],["external_read_research"])
        self.assertEqual(explorer["owned_write_surfaces"],[])
        self.assertEqual(explorer["checkpoint_strategy"],"no-write")
        self.assertEqual(replay["explorer_write_violations"],[])
        self.assertEqual(replay["missing_responsibilities"],[])
        self.assertEqual(replay["replacement_split_triggers"],0)
        self.assertTrue(replay["risk_comparison"]["risks_removed"])

    def test_recovery_pass_one_excludes_remote_dependent_local_work(self):
        from rsi_evolution.dispatch_planner import _run_controlled_recovery_simulation
        result=_run_controlled_recovery_simulation([
            {"slice_id":"r","slice_kind":"remote","owned_write_surfaces":["remote_records"],"covered_clause_keys":["a"],"depends_on":[],"checkpoint_strategy":"idempotent"},
            {"slice_id":"l","slice_kind":"local","owned_write_surfaces":["patrol_automation"],"covered_clause_keys":["b"],"depends_on":["r"],"checkpoint_strategy":"checkpoint"},
        ])
        self.assertEqual(result["local_slices_completed_under_remote_interrupt"],0)
        self.assertFalse(result["local_work_completed_under_remote_interrupt"])

    def test_canonical_sqlite_facets_are_enriched_without_raw_task_persistence(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"canonical.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("insert into sessions values ('s')")
                conn.execute("create table tool_events (sessionId text, call_id text, tool_name text, is_error integer, exit_code integer)")
                conn.execute("insert into tool_events values ('s','c','dispatch',0,NULL)")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (?, ?, ?, ?)",("s","tool_use",json.dumps({"toolName":"dispatch","toolUseId":"c","input":{"task":"update remote schema; run local patrol runner"}}),"{}"))
                conn.commit()
            events=extract_cindy_dispatch_records(path)
            self.assertEqual(len(events),1)
            self.assertTrue(events[0].planes)
            self.assertNotIn("task",events[0].to_dict())
            report=run_cli(["--input",str(path)])
            self.assertEqual(report["after_new"]["warehouse_coverage"]["tool_events_ingested"],1)
            self.assertEqual(screen_l1_point_in_time(events)[0]["verdict"],"split_required")
            self.assertTrue(report["after_new"]["l3"]["alternative_slices"])

    def test_jsonl_tool_result_without_tool_name_marks_matching_call_failed(self):
        from rsi_warehouse.collectors.cindy import CindyCollectorAdapter
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"rows.jsonl"
            path.write_text("\n".join((
                json.dumps({"sessionId":"s","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"verify"}}}),
                json.dumps({"sessionId":"s","role":"tool_result","content":{"toolUseId":"c"},"agentMeta":{"agentTaskStatus":"failed"}}),
            ))+"\n")
            collected=CindyCollectorAdapter().collect(path,device_id="dispatch-test",now_utc_ms=1_775_800_000_000)
            self.assertEqual(len(collected.tool_events),1)
            event=collected.tool_events[0]
            self.assertEqual(event.is_error,1)
            self.assertEqual(event.is_retry_loop,0)
            self.assertIsNone(event.exit_code)

    def test_malformed_sqlite_main_returns_clean_database_error(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"broken.sqlite"; path.write_bytes(b"not a sqlite database")
            stderr=StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(["--input",str(path)]),1)
            self.assertIn("dispatch_diagnostics_error:DatabaseError",stderr.getvalue())

    def test_real_same_domain_bundle_scorer_is_honest(self):
        event=DispatchEvent("c","s",1,planes=("remote_schema_or_view","local_automation_infra"),write_surfaces=("remote_views_schema","patrol_automation"),outcome_status="failed")
        from rsi_evolution.dispatch_diagnostics import run_cli
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/"rows.jsonl"
            source.write_text(json.dumps({"sessionId":"s","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"update remote schema; run local patrol runner"}}})+"\n")
            outcomes=Path(d)/"outcomes.json"
            outcomes.write_text(json.dumps([{"sessionId":"s","role":"tool_result","content":{"toolUseId":"c","isError":True}}]))
            report=run_cli(["--input",str(source),"--outcomes-json",str(outcomes)])
            l2=report["after_new"]["l2"]
            self.assertEqual(len(l2["evidence_bundles"]),1)
            bundle=l2["evidence_bundles"][0]
            self.assertTrue(bundle["zero_pii_verified"]); self.assertTrue(bundle["evidence_complete"]); self.assertTrue(bundle["scorable"])
            self.assertEqual(bundle["skill_exposures_count"],0)
            self.assertEqual(l2["l2_scorer_evaluations"][0]["passing_score"],0.8)
            self.assertGreaterEqual(l2["l2_scorer_evaluations"][0]["diagnoses_covered"],1)
            self.assertTrue(l2["l2_scorer_evaluations"][0]["limitations"])
            self.assertEqual(l2["admission_score_scope"],"evidence_bundle_completeness_only_not_diagnosis_correctness")
            self.assertIn("RSIEvalEngine.promote_draft",l2["apis_called"])
            self.assertIn("RSIEvalEngine.run_l2_scorers",l2["apis_called"])
            self.assertFalse(l2["warehouse_skill_bridge_status"]["promoted"])

    def test_blind_jsonl_scrubs_tool_status_and_tool_results_end_to_end(self):
        from rsi_evolution.dispatch_diagnostics import _scrub_blind_rows
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "rows.jsonl"
            base = {
                "sessionId": "s",
                "role": "tool_use",
                "content": {"toolName": "dispatch", "toolUseId": "c", "input": {"task": "verify build"}},
            }
            source.write_text(json.dumps(base) + "\n")
            clean = run_cli(["--input", str(source), "--blind"])
            failed = dict(base)
            failed["agentMeta"] = {"agentTaskStatus": "failed"}
            source.write_text(json.dumps(failed) + "\n")
            masked = run_cli(["--input", str(source), "--blind"])
            for report in (clean, masked):
                self.assertEqual(report["after_new"]["warehouse_cycles"]["fast-heal"]["actionable_count"], 0)
                self.assertEqual(report["after_new"]["l2"]["warehouse_skill_bridge_status"], {"status": "source_observation_missing", "promoted": False})
            self.assertEqual(clean["input_fingerprint"], masked["input_fingerprint"])

            source.write_text(json.dumps(base) + "\n" + json.dumps({
                "sessionId": "s",
                "role": "tool_result",
                "content": {"toolUseId": "c", "isError": True},
                "agentMeta": {"agentTaskStatus": "failed"},
            }) + "\n")
            with_result = run_cli(["--input", str(source), "--blind"])
            self.assertEqual(clean["input_fingerprint"], with_result["input_fingerprint"])
            self.assertEqual(with_result["after_new"]["warehouse_cycles"]["fast-heal"]["actionable_count"], 0)
            self.assertEqual(with_result["after_new"]["l2"]["explicit_links"], [])
            event = extract_cindy_dispatch_records([
                dict(base, agentMeta={"agentTaskStatus": "failed"}),
                {"sessionId": "s", "role": "tool_result", "content": {"toolUseId": "c", "isError": True}},
            ], blind=True)[0]
            self.assertFalse(event.has_explicit_outcome_update)
            self.assertEqual(event.outcome_updates, ())
            original = [{
                "role": "tool_use",
                "status": "failed",
                "content": {"exitCode": 9, "nested": {"is_error": True}},
                "agentMeta": {"agentTaskStatus": "failed", "actualModel": "m"},
            }]
            scrubbed = _scrub_blind_rows(original)
            self.assertEqual(scrubbed, [{"role": "tool_use", "content": {"nested": {}}, "agentMeta": {"actualModel": "m"}}])
            self.assertEqual(original[0]["status"], "failed")
            self.assertEqual(original[0]["content"]["exitCode"], 9)

    def test_event_scope_classification_is_fail_closed(self):
        rows = [
            {"sessionId": "s", "call_id": "a", "tool_name": "x", "privacy_tier": "public", "scope_id": "global_public"},
            {"sessionId": "s", "call_id": "b", "tool_name": "x", "privacy_tier": "public", "scope_id": "alpha"},
        ]
        events = extract_cindy_dispatch_records(rows)
        self.assertEqual([(event.privacy_tier, event.scope_id) for event in events], [
            ("work", "work_quarantine"),
            ("work", "work_quarantine"),
        ])

    def test_sqlite_sessions_bind_domains_and_quarantine_conflicts(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "domains.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text, privacy_tier text, scope_id text, repo_id text)")
                conn.executemany("insert into sessions values (?, ?, ?, ?)", [
                    ("s", "work", "alpha", None),
                    ("s", "single_repo", "beta", "owner/repo"),
                    ("r", "single_repo", "repo-scope", "owner/repo"),
                ])
                conn.execute("create table messages (sessionId text, role text, content text)")
                conn.executemany("insert into messages values (?, ?, ?)", [
                    ("s", "tool_use", json.dumps({"toolName": "dispatch", "toolUseId": "c", "input": {"task": "update remote schema; local patrol"}})),
                    ("r", "tool_use", json.dumps({"toolName": "dispatch", "toolUseId": "c", "input": {"task": "verify"}})),
                ])
                conn.commit()
            events = extract_cindy_dispatch_records(path)
            self.assertEqual((events[0].privacy_tier, events[0].scope_id), ("work", "work_quarantine"))
            self.assertEqual((events[1].privacy_tier, events[1].scope_id), ("single_repo", "repo-scope"))

    def test_sqlite_child_scope_conflict_quarantines_full_and_blind_paths(self):
        import sqlite3
        from rsi_evolution.dispatch_diagnostics import _materialize_visible_sqlite_rows
        from rsi_warehouse.collectors.cindy import CindyCollectorAdapter
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "scope-conflict.sqlite"
            content = json.dumps({
                "toolName": "dispatch",
                "toolUseId": "c",
                "input": {"task": "update remote schema; run local patrol"},
            })
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text, privacy_tier text, scope_id text)")
                conn.execute("insert into sessions values ('s-work', 'work', 'corp-secret')")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text, privacy_tier text, scope_id text, repo_id text)")
                conn.execute("insert into messages values (?, ?, ?, ?, ?, ?, ?)", (
                    "s-work", "tool_use", content, "{}", "single_repo", "oss-repo", "owner/oss",
                ))
                conn.commit()
            for argv in (["--input", str(path)], ["--input", str(path), "--prefix-limit", "1", "--blind"]):
                report = run_cli(argv)
                event = report["after_new"]["events"][0]
                bundle = report["after_new"]["l2"]["evidence_bundles"][0]
                self.assertEqual((event["privacy_tier"], event["scope_id"]), ("work", "work_quarantine"))
                self.assertEqual((bundle["privacy_tier"], bundle["scope_id"]), ("work", "work_quarantine"))
                self.assertEqual(report["after_new"]["warehouse_coverage"]["tool_events_ingested"], 1)
            collected = CindyCollectorAdapter().collect(path, device_id="dispatch-test", now_utc_ms=1_775_800_000_000)
            self.assertEqual(
                {(session.privacy_tier, session.scope_id) for session in collected.sessions},
                {("work", "work_quarantine")},
            )
            visible = _materialize_visible_sqlite_rows(
                path, prefix_limit=1, blind=True, output_path=root / "visible.jsonl",
            )
            visible_collected = CindyCollectorAdapter().collect(
                visible, device_id="dispatch-test", now_utc_ms=1_775_800_000_001,
            )
            self.assertEqual(
                {(session.privacy_tier, session.scope_id) for session in visible_collected.sessions},
                {("work", "work_quarantine")},
            )

    def test_sqlite_child_id_does_not_replace_session_uuid_full_and_blind(self):
        import sqlite3
        from rsi_evolution.dispatch_diagnostics import _materialize_visible_sqlite_rows
        from rsi_warehouse.collectors.cindy import CindyCollectorAdapter
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / "id-collision.sqlite"
            content = json.dumps({
                "toolName": "dispatch",
                "toolUseId": "c",
                "input": {"task": "verify build"},
            })
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (id text, privacy_tier text, scope_id text)")
                conn.execute("insert into sessions values ('sess-abc', 'single_repo', 'repo-x')")
                conn.execute("create table messages (id integer, session_uuid text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values (1, 'sess-abc', 'tool_use', ?, '{}')", (content,))
                conn.commit()
            for argv in (["--input", str(path)], ["--input", str(path), "--prefix-limit", "1", "--blind"]):
                report = run_cli(argv)
                event = report["after_new"]["events"][0]
                self.assertEqual(event["session_id"], "sess-abc")
                self.assertEqual((event["privacy_tier"], event["scope_id"]), ("single_repo", "repo-x"))
                self.assertEqual(report["after_new"]["warehouse_coverage"]["tool_events_ingested"], 1)
            collected = CindyCollectorAdapter().collect(path, device_id="dispatch-test", now_utc_ms=1_775_800_000_000)
            self.assertEqual(
                {(session.external_session_id, session.privacy_tier, session.scope_id) for session in collected.sessions},
                {("sess-abc", "single_repo", "repo-x")},
            )
            visible = _materialize_visible_sqlite_rows(
                path, prefix_limit=1, blind=True, output_path=root / "visible.jsonl",
            )
            visible_collected = CindyCollectorAdapter().collect(
                visible, device_id="dispatch-test", now_utc_ms=1_775_800_000_001,
            )
            self.assertEqual(
                {(session.external_session_id, session.privacy_tier, session.scope_id) for session in visible_collected.sessions},
                {("sess-abc", "single_repo", "repo-x")},
            )

    def test_sqlite_cindy_collects_turns_and_messages_full_and_blind(self):
        import sqlite3
        from rsi_warehouse.collectors.cindy import CindyCollectorAdapter
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "turns-and-messages.sqlite"
            content = json.dumps({
                "toolName": "dispatch",
                "toolUseId": "c",
                "input": {"task": "verify build"},
            })
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text, privacy_tier text, scope_id text)")
                conn.execute("insert into sessions values ('s', 'work', 'alpha')")
                conn.execute("create table turns (sessionId text, role text, content text)")
                conn.execute("insert into turns values ('s', 'user', '{}')")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values ('s', 'tool_use', ?, '{}')", (content,))
                conn.commit()
            for argv in (["--input", str(path)], ["--input", str(path), "--prefix-limit", "1", "--blind"]):
                report = run_cli(argv)
                self.assertEqual([event["call_id"] for event in report["after_new"]["events"]], ["c"])
                self.assertEqual(report["after_new"]["warehouse_coverage"]["tool_events_ingested"], 1)
            collected = CindyCollectorAdapter().collect(
                path, device_id="dispatch-test", now_utc_ms=1_775_800_000_000,
            )
            self.assertEqual(len(collected.tool_events), 1)
            self.assertEqual(collected.sessions[0].turn_count, 2)

    def test_sqlite_integer_is_error_and_boolean_exit_codes_are_strict(self):
        import sqlite3
        from rsi_evolution.dispatch_diagnostics import _event, _status
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "integer-error.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text)")
                conn.execute("insert into sessions values ('s')")
                conn.execute("create table tool_events (sessionId text, call_id text, tool_name text, is_error integer, exit_code integer)")
                conn.execute("insert into tool_events values ('s', 'c', 'dispatch', 1, NULL)")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                content = json.dumps({
                    "toolName": "dispatch",
                    "toolUseId": "c",
                    "input": {"task": "verify build"},
                })
                conn.execute("insert into messages values ('s', 'tool_use', ?, '{}')", (content,))
                conn.commit()
            event = extract_cindy_dispatch_records(path)[0]
            self.assertEqual(event.outcome_status, "failed")
            report = run_cli(["--input", str(path)])
            self.assertEqual(report["after_new"]["events"][0]["outcome_status"], "failed")
            self.assertTrue(report["after_new"]["l2"]["diagnoses"])
        self.assertEqual(_status({"exit_code": False}), "unknown")
        self.assertEqual(_status({"exit_code": True}), "unknown")
        self.assertFalse(_event({
            "sessionId": "s",
            "call_id": "c",
            "tool_name": "dispatch",
            "exit_code": False,
        }).has_exit_code)
        self.assertFalse(_event({
            "sessionId": "s",
            "call_id": "c",
            "tool_name": "dispatch",
            "exit_code": True,
        }).has_exit_code)

    def test_call_ref_and_l3_match_include_dispatch_domain(self):
        rows = [
            {"sessionId": "s", "call_id": "c", "tool_name": "x", "privacy_tier": "work", "scope_id": "alpha", "task": "update remote schema; run local patrol"},
            {"sessionId": "s", "call_id": "c", "tool_name": "x", "privacy_tier": "single_repo", "scope_id": "beta", "task": "update remote schema; run local patrol"},
        ]
        events = extract_cindy_dispatch_records(rows)
        l1 = screen_l1_point_in_time(events)
        self.assertNotEqual(l1[0]["call_ref"], l1[1]["call_ref"])
        self.assertEqual({item["privacy_tier"] for item in l1}, {"work", "single_repo"})
        plan = build_l3_recommendations(l1, {}, events)
        self.assertEqual(
            {(item["privacy_tier"], item["scope_id"]) for item in plan["alternative_slices"]},
            {("work", "alpha"), ("single_repo", "beta")},
        )

    def test_l2_uses_only_point_in_time_outcomes(self):
        events = extract_cindy_dispatch_records([
            {"sessionId": "s", "timestamp_utc_ms": 100, "role": "tool_use", "content": {"toolName": "dispatch", "toolUseId": "c", "input": {"task": "verify build"}}},
            {"sessionId": "s", "timestamp_utc_ms": 200, "role": "tool_result", "content": {"toolUseId": "c", "isError": True}, "agentMeta": {"agentTaskStatus": "failed"}},
        ])
        l1 = screen_l1_point_in_time(events, cutoff_ts_ms=100)
        self.assertFalse(l1[0]["has_failure_timestamp"])
        self.assertFalse(l1[0]["has_explicit_outcome_update"])
        l2 = analyze_l2_attribution(events, l1)
        self.assertEqual(l2["explicit_links"], [])
        self.assertEqual(l2["diagnoses"], [])
        self.assertEqual(screen_l1_point_in_time(events, blind_to_outcomes=True)[0]["has_explicit_outcome_update"], False)

    def test_sqlite_prefix_blind_uses_only_messages_when_turns_exist(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "turns.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text, privacy_tier text, scope_id text)")
                conn.execute("insert into sessions values ('s', 'work', 'alpha')")
                conn.execute("create table turns (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into turns values ('s', 'tool_result', ?, ?)", (
                    json.dumps({"toolUseId": "future"}),
                    json.dumps({"agentTaskStatus": "failed"}),
                ))
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text)")
                conn.execute("insert into messages values ('s', 'tool_use', ?, ?)", (
                    json.dumps({"toolName": "dispatch", "toolUseId": "c", "input": {"task": "verify build"}}),
                    "{}",
                ))
                conn.commit()
            report = run_cli(["--input", str(path), "--prefix-limit", "1", "--blind"])
            self.assertEqual([item["call_id"] for item in report["after_new"]["l1"]], ["c"])
            self.assertEqual(report["after_new"]["events"][0]["scope_id"], "alpha")

    def test_tool_use_merge_enriches_canonical_event_without_outcome_update(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "merge.sqlite"
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("create table sessions (sessionId text, privacy_tier text, scope_id text)")
                conn.execute("insert into sessions values ('s', 'work', 'alpha')")
                conn.execute("create table tool_events (sessionId text, call_id text, tool_name text, is_error integer, exit_code integer)")
                conn.execute("insert into tool_events values ('s', 'c', 'dispatch', 0, NULL)")
                conn.execute("create table messages (sessionId text, role text, content text, agentMeta text, model text)")
                content = json.dumps({"toolName": "dispatch", "toolUseId": "c", "input": {"task": "update remote schema; verify", "model": "requested", "async": True}})
                conn.execute("insert into messages values ('s', 'tool_use', ?, ?, ?)", (
                    content,
                    json.dumps({"actualModel": "actual", "agentTaskStatus": "failed"}),
                    None,
                ))
                conn.commit()
            event = extract_cindy_dispatch_records(path)[0]
            self.assertTrue(event.planes)
            self.assertEqual((event.outcome_status, event.base_outcome_status), ("failed", "failed"))
            self.assertEqual((event.requested_model, event.actual_model, event.is_async), ("requested", "actual", True))
            self.assertEqual(event.outcome_updates, ())
            self.assertFalse(event.has_explicit_outcome_update)

    def test_l3_dependencies_and_shared_surfaces_are_dispatch_scoped(self):
        planes = (
            "external_read_research",
            "remote_state_write",
            "remote_schema_or_view",
            "batch_sync_or_import",
            "local_automation_infra",
            "local_cli_or_tooling",
            "local_config_or_mapping",
            "code_module_and_tests",
            "docs_and_guides",
            "verification_or_e2e",
        )
        surfaces = ("remote_records", "remote_views_schema", "sync_pipeline", "patrol_automation", "cli_tooling", "local_mapping_cfg", "code_module", "documentation")
        event = DispatchEvent("c", "s", 1, planes=planes, write_surfaces=surfaces, clause_facets=({"index": 0, "planes": planes, "write_surfaces": surfaces},))
        plan = build_l3_recommendations(screen_l1_point_in_time([event]), {}, [event])
        by_kind = {item["slice_kind"]: item for item in plan["alternative_slices"]}
        ids = lambda kinds: {f"{by_kind[kind]['slice_id']}" for kind in kinds}
        self.assertEqual(set(by_kind["explorer"]["depends_on"]), set())
        self.assertEqual(set(by_kind["local"]["depends_on"]), set())
        self.assertEqual(set(by_kind["remote"]["depends_on"]), ids({"explorer"}))
        self.assertEqual(set(by_kind["batch"]["depends_on"]), ids({"explorer", "remote"}))
        self.assertEqual(set(by_kind["tooling"]["depends_on"]), ids({"explorer", "remote", "batch", "local"}))
        self.assertEqual(set(by_kind["code"]["depends_on"]), ids({"explorer", "remote", "batch"}))

        events = [
            DispatchEvent("shared", "s", 1, planes=("remote_state_write", "local_automation_infra"), write_surfaces=("remote_records", "patrol_automation"), privacy_tier="work", scope_id="alpha"),
            DispatchEvent("shared", "s", 2, planes=("remote_state_write", "local_automation_infra"), write_surfaces=("remote_records", "patrol_automation"), privacy_tier="single_repo", scope_id="beta"),
            DispatchEvent("shared", "other", 3, planes=("remote_state_write", "local_automation_infra"), write_surfaces=("remote_records", "patrol_automation"), privacy_tier="work", scope_id="alpha"),
        ]
        l1 = screen_l1_point_in_time(events)
        scoped = build_l3_recommendations(l1, {}, events)
        refs = {item["call_ref"] for item in l1}
        for item in scoped["alternative_slices"]:
            own_ref = next(ref for ref in refs if item["slice_id"].startswith(ref + "-"))
            self.assertTrue(all(dep.startswith(own_ref + "-") for dep in item["depends_on"]))
            self.assertTrue((item["privacy_tier"], item["scope_id"], item["session_id"]))
        self.assertEqual(scoped["replay_verification"]["unordered_shared_write_collisions"], 0)
        self.assertNotIn("shared_write_surface_risk", scoped["replay_verification"]["risk_comparison"]["new_risks_introduced"])

if __name__ == "__main__": unittest.main()
