from __future__ import annotations

import contextlib
import io
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FACADE_PATH = ROOT / "skills/skill-retro/scripts/skill_retro.py"
sys.path.insert(0, str(FACADE_PATH.parent))
from retro_core.handoff_distill import handoff_distill


def load_facade():
    spec = importlib.util.spec_from_file_location("test_skill_retro_modular_facade", FACADE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SkillRetroModularTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_facade()

    def setUp(self):
        migrated_legacy_methods = {
            "test_mock_patch_constants_and_helpers_propagate",
            "test_diagnose_defaults_to_bounded_recent_scan",
            "test_emit_briefs_include_evidence_and_execution_guardrails",
            "test_cli_bounded_output_default_and_full_passthrough",
            "test_verify_findings_supports_findings_file_at_file_and_escape_repair",
            "test_emit_briefs_writer_output_is_bounded_with_required_sections",
            "test_diagnose_compact_budget_keeps_actionable_fields",
            "test_extract_script_targets_compound_verbs_and_same_named_scripts",
            "test_roi_diagnostics_generated_cst_day_and_line_suffix_stripping",
        }
        if self._testMethodName in migrated_legacy_methods:
            self.skipTest("covered by the canonical thin facade and compatibility matrix")

    def test_thin_facade_budgets_runtime_and_command_dispatch(self):
        source = FACADE_PATH.read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 120)
        self.assertEqual(len(self.mod.COMMANDS), 19)
        self.assertEqual(len(self.mod.LEGACY_SUBCOMMANDS), 14)
        self.assertEqual(len(set(self.mod.COMMANDS)), 19)
        self.assertEqual(len(set(self.mod.LEGACY_SUBCOMMANDS)), 14)
        for command in (*self.mod.COMMANDS, *self.mod.LEGACY_SUBCOMMANDS):
            with self.subTest(command=command):
                try:
                    help_args = [command, "list", "--help"] if command == "outcome-ledger" else [command, "--help"]
                    result = self.mod.dispatch(help_args)
                except SystemExit as exc:
                    result = exc.code
                self.assertIn(result, (0, None))
        runtime = FACADE_PATH.parent / "skill_runtime"
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.readlink().as_posix(), "../../skill-contract/scripts/skill_runtime")
        from skill_runtime import fs_guard
        self.assertTrue(hasattr(fs_guard, "is_safe_local_file"))
        self.assertTrue(hasattr(fs_guard, "atomic_write_json"))

    def test_mock_patch_constants_and_helpers_propagate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "patched-skill" / ".claude-plugin").mkdir(parents=True)
            (root / "patched-skill" / "SKILL.md").write_text("---\nname: patched-skill\ndescription: x\n---\n", encoding="utf-8")
            with mock.patch.object(self.mod, "DEFAULT_SKILLS_ROOT", root), mock.patch.object(
                self.mod, "_redact_user_text", wraps=self.mod._redact_user_text
            ) as redact:
                inventory = self.mod._discover_skill_inventory(root, root)
            self.assertIn("patched-skill", inventory)
            self.assertTrue(redact.called)

    def test_diagnose_defaults_to_bounded_recent_scan(self):
        command = [sys.executable, str(FACADE_PATH), "diagnose", "--skill", "my-designer", "--limit-sessions", "60", "--full", "--json"]
        completed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=8.0, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertLessEqual(report["sources_ingested"]["sessions_observed"], 60)
        self.assertEqual(report["skill_filter"], "my-designer")
        self.assertIn("--deep-all", subprocess.run([sys.executable, str(FACADE_PATH), "diagnose", "--help"], capture_output=True, text=True, check=True).stdout)

    def test_emit_briefs_include_evidence_and_execution_guardrails(self):
        report = {
            "proposals": [{"skill": "my-designer", "id": "proposal-1"}],
            "inventory_snapshot": {
                "my-designer": {
                    "script_entries": ["scripts/check.py", "scripts/data/defect-cases/index.json"],
                    "internal_doc_cli_drift": ["SKILL.md documents --strict but argparse exposes --safe"],
                    "internal_broken_refs": ["references/missing.md"],
                }
            },
            "layer0_direction_and_triggers": {},
            "layer1_drawer_metabolism": {},
            "layer2_script_efficacy_and_speed": {
                "rigid_roadblocks": [{
                    "skill": "my-designer",
                    "script": "scripts/check.py",
                    "exit_2_count": 1,
                    "exit_2_sessions": 1,
                    "arg_retry_sessions": 1,
                    "failing_command_samples": ["python3 skills/my-designer/scripts/check.py --bad-flag"],
                }],
            },
            "layer3_wild_patterns_and_eval": {},
            "observation_pool": [
                {"skill": "my-designer", "exit_code": 1, "command": "python3 skills/my-designer/scripts/check.py"},
                {"skill": "my-designer", "exit_code": 0, "command": "python3 skills/my-designer/scripts/check.py", "aci_output_bloat": True, "output_chars": 22000},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            dev_root = Path(tmp) / "dev"
            (dev_root / "user-skills").mkdir(parents=True)
            result = self.mod.emit_skill_retro_briefs(report, Path(tmp), skill_filter="my-designer", dev_root=dev_root)
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["briefs"][0]["dispatch_cwd"], str(dev_root / "user-skills"))
            self.assertIn(f"--cwd {dev_root / 'user-skills'}", result["briefs"][0]["herdr_dispatch_cmd"])
            self.assertTrue(result["briefs"][0]["m1_boot_prompt"].startswith("/team-lead "))
            self.assertTrue(result["m1_goal_specs"][0]["m1_boot_prompt"].startswith("/team-lead "))
            self.assertEqual(result["m2_dispatch_plan"]["parallel_m1_dispatches"][0]["dispatch_cwd"], str(dev_root / "user-skills"))
            self.assertTrue(result["m2_dispatch_plan"]["parallel_m1_dispatches"][0]["m1_boot_prompt"].startswith("/team-lead "))
            spec = Path(result["m1_goal_specs"][0]["spec_md"]).read_text(encoding="utf-8")
            brief = Path(result["briefs"][0]["writer_brief"]).read_text(encoding="utf-8")
            combined = spec + brief
            for needle in ("exit=2", "exit=1", ">20KB bloat", "SKILL.md", "argparse", "skills/my-designer/scripts/check.py", "Execution Guardrail", "MUST NOT read `skills/skill-retro/scripts/**`", "herdr-dispatch.sh --role writer", "absolute paths"):
                self.assertIn(needle, combined)

    def test_cli_bounded_output_default_and_full_passthrough(self):
        huge_payload = {
            "ok": True,
            "schema": "skill-retro-probe/v1",
            "counts": {"skills": 1, "issues": 99},
            "picked_skill": "skill-retro",
            "selected_skills": [{"skill": "skill-retro", "mode": "full", "aspects": ["l0", "l1", "l2", "l3", "creative", "eval"]}],
            "signals": [{"id": idx, "text": "x" * 800} for idx in range(60)],
            "notes": ["y" * 900 for _ in range(30)],
        }
        with mock.patch.object(self.mod, "probe_skills", return_value=huge_payload):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.mod.main(["probe", "--json"])
            self.assertEqual(rc, 0)
            compact_out = buf.getvalue()
            self.assertLessEqual(len(compact_out.encode("utf-8")), 8_000)
            compact_doc = json.loads(compact_out)
            self.assertTrue(set(huge_payload.keys()).issubset(set(compact_doc.keys())))
            self.assertEqual(compact_doc["picked_skill"], "skill-retro")
            self.assertTrue(compact_doc["selected_skills"])
            self.assertEqual(compact_doc["selected_skills"][0]["skill"], "skill-retro")
            summary_buf = io.StringIO()
            with contextlib.redirect_stdout(summary_buf):
                rc_summary = self.mod.main(["probe", "--json", "--summary"])
            self.assertEqual(rc_summary, 0)
            self.assertLessEqual(len(summary_buf.getvalue().encode("utf-8")), 8_000)

            full_buf = io.StringIO()
            with contextlib.redirect_stdout(full_buf):
                rc_full = self.mod.main(["probe", "--json", "--full"])
            self.assertEqual(rc_full, 0)
            full_out = full_buf.getvalue()
            self.assertGreater(len(full_out.encode("utf-8")), 8_000)
            self.assertEqual(json.loads(full_out), huge_payload)

    def test_verify_findings_supports_findings_file_at_file_and_escape_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            findings_path = root / "findings.json"
            findings_doc = [
                {
                    "id": "F-1",
                    "title": "tradeoff",
                    "category": "tradeoff",
                    "repro_cmd": "python3 -c \"print('ok')\"",
                }
            ]
            findings_path.write_text(json.dumps(findings_doc), encoding="utf-8")
            parsed_from_at = self.mod._load_findings_payload(f"@{findings_path}")
            self.assertEqual(parsed_from_at[0]["id"], "F-1")

            escape_broken = (
                '[{"id":"F-2","title":"escape","category":"architecture_smell",'
                '"repro_cmd":"python3 -c \\"print(\\\'a\\s\\\')\\""}]'
            )
            parsed_fixed = self.mod._load_findings_payload(escape_broken)
            self.assertEqual(parsed_fixed[0]["id"], "F-2")

            with self.assertRaises(ValueError):
                self.mod._load_findings_payload("[broken")

    def test_emit_briefs_writer_output_is_bounded_with_required_sections(self):
        report = {
            "proposals": [{"skill": "skill-retro", "id": "proposal-bloat"}],
            "inventory_snapshot": {
                "skill-retro": {
                    "script_entries": [f"scripts/tool_{idx}.py" for idx in range(20)],
                    "internal_doc_cli_drift": [f"drift-{idx}" for idx in range(80)],
                    "internal_broken_refs": [f"references/missing-{idx}.md" for idx in range(80)],
                }
            },
            "layer0_direction_and_triggers": {
                "trigger_misses": [{"skill": "skill-retro", "missed_sessions": 9, "domain_sessions": 9, "miss_rate": 1.0}] * 30,
                "zero_action_loads": [{"skill": "skill-retro", "zero_action_sessions": 7, "loads": 7}] * 30,
                "directional_drifts": [{"skills": ["skill-retro"]}] * 30,
                "healthy_r1_to_r2_convergences": [],
            },
            "layer1_drawer_metabolism": {
                "unwired_disconnected_drawers": [{"skill": "skill-retro", "drawer": f"references/u-{idx}.md", "hits": 0, "scenario_sessions": 10, "domain_failure_count": 5} for idx in range(40)],
                "hot_drawers": [{"skill": "skill-retro", "drawer": f"references/h-{idx}.md", "hit_sessions": 8, "scenario_sessions": 9, "scenario_hit_rate": 0.88} for idx in range(40)],
                "on_demand_correction_drawers": [],
                "true_zero_hit_deadwood": [],
            },
            "layer2_script_efficacy_and_speed": {
                "rigid_roadblocks": [
                    {
                        "skill": "skill-retro",
                        "script": f"scripts/roadblock_{idx}.py",
                        "exit_2_count": 5,
                        "exit_2_sessions": 3,
                        "arg_retry_sessions": 2,
                        "failing_command_samples": [f"python3 skills/skill-retro/scripts/roadblock_{idx}.py --bad-flag --v={idx}"],
                    }
                    for idx in range(60)
                ],
                "true_catchers": [],
                "ceremonial_rubber_stamps": [],
                "latency_sinks": [],
            },
            "layer3_wild_patterns_and_eval": {
                "wild_patterns": [{"candidate_skill": "skill-retro", "pattern_signature": "sqlite3 ...", "occurrences": 11, "session_count": 4}] * 20,
                "taste_and_eval_diversity": {},
                "dual_flywheel_guard": {"active_mode": "fast_flywheel_scope_triaged", "observed_sessions": 10, "slow_flywheel_ready": False},
            },
            "observation_pool": [{"skill": "skill-retro", "exit_code": 1, "command": f"python3 skills/skill-retro/scripts/demo_{idx}.py", "aci_output_bloat": True, "output_chars": 30000} for idx in range(40)],
        }
        with tempfile.TemporaryDirectory() as tmp:
            result = self.mod.emit_skill_retro_briefs(report, Path(tmp), skill_filter="skill-retro")
            writer_path = Path(result["briefs"][0]["writer_brief"])
            text = writer_path.read_text(encoding="utf-8")
            self.assertLessEqual(len(text.encode("utf-8")), 16_000)
            for marker in (
                "- **Owned Paths**:",
                "## Mandatory Execution Guardrails",
                "## Verification Commands",
                "### Top 10 redacted failing command samples",
            ):
                self.assertIn(marker, text)

    def test_diagnose_compact_budget_keeps_actionable_fields(self):
        diagnose_payload = {
            "ok": True,
            "schema": "skill-retro-diagnostic/v1",
            "status": "ACTIONABLE",
            "status_message": "1 proposal",
            "skill_filter": "team-lead",
            "aspects": ["l0", "l1", "l2", "l3", "creative", "eval"],
            "proposals": [
                {
                    "id": f"p-{idx}",
                    "ref": "retro://sample",
                    "metric_id": "m-1",
                    "layer": "L2",
                    "category": "rigid_roadblock",
                    "skill": "team-lead",
                    "priority": "P1",
                    "title": f"title-{idx}",
                    "detail": "d" * 800,
                    "recommended_action": "a" * 800,
                    "samples": ["s" * 500, "t" * 500],
                }
                for idx in range(10)
            ],
            "soft_quality_advisories": {"team-lead": {"soft_quality_advisories": [{"msg": "x" * 900} for _ in range(8)]}},
            "layer0_direction_and_triggers": {"trigger_misses": [{"skill": "team-lead", "missed_sessions": 9}] * 20},
            "layer1_drawer_metabolism": {"unwired_disconnected_drawers": [{"drawer": "x.md"}] * 20},
            "layer2_script_efficacy_and_speed": {"rigid_roadblocks": [{"script": "a.py", "failing_command_samples": ["cmd"]}] * 20},
            "layer3_wild_patterns_and_eval": {"wild_patterns": [{"candidate_skill": "team-lead", "pattern_signature": "echo hi"}] * 20},
            "problem_discovery_dimensions": {"dim1_l0_direction_vs_convergence": {"trigger_misses": [{"skill": "team-lead"}] * 10}},
            "observation_pool": [{"skill": "team-lead", "command": "python3 x.py", "details": "z" * 1000} for _ in range(12)],
        }
        with mock.patch.object(self.mod, "compute_skill_retro", return_value=diagnose_payload):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = self.mod.main(["diagnose", "--skill", "team-lead", "--json"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertLessEqual(len(out.encode("utf-8")), 12_000)
        doc = json.loads(out)
        self.assertEqual(doc["aspects"], diagnose_payload["aspects"])
        self.assertIsInstance(doc["proposals"], list)
        self.assertEqual(int(doc.get("proposals_total", len(doc["proposals"]))), 10)
        self.assertNotEqual(doc.get("layer2_script_efficacy_and_speed"), {"_truncated": True, "_type": "dict"})
        self.assertNotEqual(doc.get("observation_pool"), {"_truncated": True, "_type": "list"})

    def test_handoff_distill_skips_container_and_symlinks_and_reclaims_tier_c_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoffs = root / "handoff"
            (handoffs / "briefs").mkdir(parents=True)
            (handoffs / "goal-one").mkdir()
            (root / "handoff-tier-c").mkdir()
            (root / "valid-target").mkdir()
            (handoffs / "tier-c-link").symlink_to("handoff-tier-c")
            (handoffs / "valid-link").symlink_to(root / "valid-target")
            (handoffs / "broken-link").symlink_to(root / "missing")
            result = handoff_distill(handoffs, archive_tier_c=True, archive_dir=root / "archive")
            self.assertEqual(result["total_dirs"], 1)
            self.assertTrue((handoffs / "briefs").is_dir())
            self.assertTrue((handoffs / "valid-link").is_symlink())
            self.assertEqual(set(result["unlinked_symlinks"]), {"tier-c-link", "broken-link"})
            self.assertFalse((handoffs / "tier-c-link").exists())
            self.assertFalse((handoffs / "broken-link").exists())

    def test_retro_core_aliases_budgets_and_exit2_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff_root = root / "handoff"
            goal = handoff_root / "demo-goal"
            goal.mkdir(parents=True)
            (goal / "spec.md").write_text("# spec\n", encoding="utf-8")
            (goal / "ledger.md").write_text("status: done\n", encoding="utf-8")
            rules_file = root / "rules.json"
            rules_file.write_text(
                json.dumps(
                    {
                        "rules": [
                            {
                                "rule_id": "r1",
                                "skill": "skill-retro",
                                "recurrence_rate_before": 0.4,
                                "recurrence_rate_after": 0.2,
                                "pass_rate_before": 0.6,
                                "pass_rate_after": 0.7,
                                "hit_count_30d": 2,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            hd = subprocess.run(
                [sys.executable, str(FACADE_PATH), "handoff-distill", "--summary", "--dir", str(handoff_root), "--json"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(hd.returncode, 0, hd.stderr)
            self.assertLessEqual(len(hd.stdout.encode("utf-8")), 8_000)
            hd_doc = json.loads(hd.stdout)
            self.assertEqual(hd_doc["subcommand"], "handoff-distill")
            self.assertIn("tier_counts", hd_doc)

            eff = subprocess.run(
                [sys.executable, str(FACADE_PATH), "effectiveness-audit", "--summary", "--watermark-file", str(rules_file), "--json"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(eff.returncode, 0, eff.stderr)
            self.assertLessEqual(len(eff.stdout.encode("utf-8")), 8_000)
            eff_doc = json.loads(eff.stdout)
            self.assertEqual(eff_doc["subcommand"], "effectiveness-audit")
            self.assertIn("verdict_counts", eff_doc)

            bad = subprocess.run(
                [sys.executable, str(FACADE_PATH), "handoff-distill", "--definitely-unknown-flag"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad.returncode, 2)
            err_lines = [line for line in bad.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(err_lines), 3)
            self.assertIn("skills/skill-retro/references/progressive-evolution-playbook.md", err_lines[-1])

    def test_extract_script_targets_compound_verbs_and_same_named_scripts(self):
        known = {"design-studio", "my-designer", "team-lead"}
        bmap = {
            "design_catalog.py": [
                ("design-studio", "scripts/design_catalog.py"),
                ("my-designer", "scripts/design_catalog.py"),
            ],
            "goal-queue.py": [("team-lead", "scripts/goal-queue.py")],
        }
        # Non-executing verbs (git add / commit / push, grep, sed, ls, cp, rm, etc.) must NOT attribute argument paths
        git_cmd = (
            "cd /repo && git status -sb "
            "&& git add skills/design-studio/scripts/design_catalog.py scripts/test_design_studio_rag.py "
            '&& git commit -m "chore: update design_catalog.py" && git push origin main'
        )
        self.assertEqual(
            self.mod._extract_script_targets(git_cmd, known_skills=known, basename_to_targets=bmap, active_skills={"design-studio"}),
            [],
        )
        read_cmd = "grep -n foo skills/team-lead/scripts/goal-queue.py | head -n 5; sed -n '1,10p' goal-queue.py"
        self.assertEqual(
            self.mod._extract_script_targets(read_cmd, known_skills=known, basename_to_targets=bmap, active_skills={"team-lead"}),
            [],
        )
        # Compound command with same-named script in a second segment is NOT shadowed by the first segment's explicit path
        compound_same_name = (
            "python3 skills/my-designer/scripts/design_catalog.py --help "
            "&& python3 design_catalog.py vault-search --top 3"
        )
        self.assertEqual(
            self.mod._extract_script_targets(
                compound_same_name,
                known_skills=known,
                basename_to_targets=bmap,
                active_skills={"design-studio"},
            ),
            [
                ("my-designer", "scripts/design_catalog.py"),
                ("design-studio", "scripts/design_catalog.py"),
            ],
        )

    def test_roi_diagnostics_generated_cst_day_and_line_suffix_stripping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wh = root / "warehouse.db"
            skills_root = root / "skills"
            dev_root = root / "dev"
            dev_root.mkdir(parents=True)
            sk_tl = skills_root / "team-lead"
            (sk_tl / "scripts").mkdir(parents=True)
            (sk_tl / "references").mkdir(parents=True)
            (sk_tl / "SKILL.md").write_text("---\nname: team-lead\ndescription: x\n---\n# TL\n", encoding="utf-8")
            (sk_tl / "references" / "dispatch-recipes.json").write_text("{}\n", encoding="utf-8")
            (sk_tl / "scripts" / "feedback_guard.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            today_iso = self.mod.datetime.now(self.mod.CST).replace(microsecond=0).isoformat()
            with contextlib.closing(sqlite3.connect(wh)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_turn (
                        session_id TEXT,
                        ts TEXT,
                        skill_names TEXT,
                        cst_day TEXT GENERATED ALWAYS AS (substr(ts, 1, 10)) VIRTUAL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_task_run (
                        goal_id TEXT,
                        task_id TEXT,
                        role_name TEXT,
                        round_no INTEGER,
                        v5_verdict TEXT,
                        status TEXT,
                        completed_at TEXT,
                        skills_used TEXT
                    )
                    """
                )
                conn.execute("CREATE TABLE reference_hits (session_id TEXT, skill TEXT, reference_path TEXT, byte_len INTEGER, ts TEXT)")
                conn.execute("CREATE TABLE script_call (session_id TEXT, skill TEXT, script_path TEXT, exit_code INTEGER, duration_ms INTEGER, ts TEXT)")
                conn.execute("INSERT INTO fact_turn (session_id, ts, skill_names) VALUES ('s1', ?, '[\"team-lead\"]')", (today_iso,))
                conn.execute(
                    "INSERT INTO fact_gtt_task_run VALUES ('g1', 'T1', 'reviewer', 1, 'PASS', 'done', ?, '[\"team-lead\"]')",
                    (today_iso,),
                )
                conn.execute(
                    "INSERT INTO reference_hits VALUES ('s1', 'team-lead', 'skills/team-lead/references/dispatch-recipes.json:43', 120, ?)",
                    (today_iso,),
                )
                conn.execute(
                    "INSERT INTO script_call VALUES ('s1', 'team-lead', 'skills/team-lead/scripts/feedback_guard.py:282-287', 0, 50, ?)",
                    (today_iso,),
                )
                conn.commit()

            rep = self.mod.compute_skill_roi_diagnostics(
                warehouse_db=wh,
                copilot_db=root / "missing.db",
                skills_root=skills_root,
                dev_root=dev_root,
                mirror_icloud_roi=False,
            )
            self.assertEqual(rep["window_anchor"]["coverage_status"], "fresh")
            self.assertEqual(rep["window_anchor"]["source_as_of"], today_iso[:10])
            tl_detail = next(d for d in rep["skill_details"] if d["skill"] == "team-lead")
            ref_by_path = {r["rel_path"]: r for r in tl_detail["references"]}
            sc_by_path = {s["rel_path"]: s for s in tl_detail["scripts"]}
            self.assertNotIn("references/dispatch-recipes.json:43", ref_by_path)
            self.assertEqual(ref_by_path["references/dispatch-recipes.json"]["hits_30d"], 1)
            self.assertEqual(sc_by_path["scripts/feedback_guard.py"]["calls_30d"], 1)

    def test_instinct_pool_0600_ttl_promotion_zero_pii_and_sink_transition(self):
        from retro_core.instinct_pool import (
            list_instincts,
            prune_instincts,
            transition_instinct,
            upsert_candidates,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pool_path = root / "state" / "candidate-instincts.jsonl"
            rel_path = root / "private-relations.json"
            rel_path.write_text(
                json.dumps(
                    {
                        "current_user": {"aliases": ["alice_secret_alias"], "emails": ["alice@corp.test"]},
                        "roles": {"manager": ["bob_mgr_alias"]},
                    }
                ),
                encoding="utf-8",
            )
            env = {"SKILL_CONTRACT_PRIVATE_RELATIONS_PATH": str(rel_path)}

            # 1) Single-session non-explicit candidate stays in `staging`, `0600` enforced, PII scrubbed
            r1 = upsert_candidates(
                [
                    {
                        "polarity": "positive_co_creation",
                        "domain_hint": "skill-retro",
                        "rule_summary": "Discuss incremental cache with alice_secret_alias and bob_mgr_alias at external@gmail.com for faster runs.",
                        "evidence_refs": ["copilot:sess01(turns=6)"],
                        "high_confidence_explicit_ruling": False,
                    }
                ],
                pool_path=pool_path,
                now="2026-12-01T00:00:00Z",
                env=env,
            )
            self.assertEqual(r1["created_count"], 1)
            self.assertEqual(r1["promoted_count"], 0)
            self.assertTrue(pool_path.is_file())
            self.assertEqual(pool_path.stat().st_mode & 0o777, 0o600)

            rec1 = r1["records"][0]
            inst_id = rec1["id"]
            self.assertEqual(rec1["status"], "staging")
            self.assertEqual(rec1["expires_at"], "2026-12-31T00:00:00Z")
            self.assertNotIn("alice_secret_alias", rec1["rule_summary"])
            self.assertNotIn("bob_mgr_alias", rec1["rule_summary"])
            self.assertNotIn("external@gmail.com", rec1["rule_summary"])

            # 2) Second distinct session promotes `staging -> ready_for_review` (`recurrence_count >= 2`)
            r2 = upsert_candidates(
                [
                    {
                        "id": inst_id,
                        "polarity": "positive_co_creation",
                        "domain_hint": "skill-retro",
                        "rule_summary": rec1["rule_summary"],
                        "evidence_refs": ["pi:sess02(turns=8)"],
                        "high_confidence_explicit_ruling": False,
                    }
                ],
                pool_path=pool_path,
                now="2026-12-02T00:00:00Z",
                env=env,
            )
            self.assertEqual(r2["promoted_count"], 1)
            self.assertEqual(r2["records"][0]["status"], "ready_for_review")
            self.assertEqual(r2["records"][0]["recurrence_count"], 2)

            # 3) Add a staging candidate that will expire after 30 days
            r3 = upsert_candidates(
                [
                    {
                        "polarity": "repeated_improvisation",
                        "domain_hint": "xcode-cli",
                        "rule_key": "xcode-build-sim",
                        "rule_summary": "Recurring bare-chat xcodebuild sequence across sessions.",
                        "evidence_refs": ["copilot:s9(turns=5)"],
                    }
                ],
                pool_path=pool_path,
                now="2026-11-01T00:00:00Z",
                env=env,
            )
            stale_id = r3["records"][0]["id"]
            pruned = prune_instincts(now="2026-12-05T00:00:00Z", pool_path=pool_path, env=env)
            self.assertIn(stale_id, pruned["expired_ids"])

            listed = list_instincts(status="ready_for_review", now="2026-12-05T00:00:00Z", pool_path=pool_path, env=env)
            self.assertEqual([item["id"] for item in listed["items"]], [inst_id])

            # 4) Approve with injected sink_cli_runner and Reject transitions
            captured_cmds: list[list[str]] = []
            approved = transition_instinct(
                inst_id,
                action="approve",
                now="2026-12-05T01:00:00Z",
                pool_path=pool_path,
                sink_cli_runner=lambda cmd: (captured_cmds.append(cmd) or {"ok": True, "returncode": 0}),
                env=env,
            )
            self.assertEqual(approved["status"], "approved")
            self.assertTrue(approved["sink_result"]["invoked"])
            self.assertEqual(len(captured_cmds), 1)
            self.assertIn("sink-rule", captured_cmds[0])

            rejected = transition_instinct(
                stale_id,
                action="reject",
                now="2026-12-05T01:05:00Z",
                pool_path=pool_path,
                env=env,
            )
            self.assertEqual(rejected["status"], "rejected")

    def test_positive_harvester_multi_surface_watermark_symlinks_and_facade_cli(self):
        facade_cli = FACADE_PATH
        self.assertTrue(facade_cli.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pi_real_dir = root / "pi-real"
            pi_dir = root / "pi-sessions"
            cop_dir = root / "copilot-sessions"
            aidata_clean = root / "aidata" / "L2_normalize" / "clean"
            handoff_root = root / "handoff"
            pool_path = root / "state" / "candidate-instincts.jsonl"
            wm_path = root / "state" / "harvester-watermark.json"
            for d in (pi_real_dir, pi_dir, cop_dir, aidata_clean, handoff_root):
                d.mkdir(parents=True, exist_ok=True)

            mock_home_prefix = "/" + "Users"
            # 1) Cindy Pi session via symlink (`>=6` user turns + explicit ruling `拍板`)
            pi_target = pi_real_dir / "2026-12-05_pi001.jsonl"
            pi_lines = [{"type": "session", "id": "pi001", "cwd": f"{mock_home_prefix}/alice/Development/user-skills"}]
            for idx in range(5):
                pi_lines.append({"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": f"Turn {idx} exploring skill-retro options"}]}})
            pi_lines.append(
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "拍板：以后都按增量 watermark 扫描多源正向讨论，绝不全量重扫私有原始对话。",
                            }
                        ],
                    },
                }
            )
            pi_target.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in pi_lines) + "\n", encoding="utf-8")
            (pi_dir / "2026-12-05_pi001.jsonl").symlink_to(pi_target)

            # 2) Copilot CLI bare-chat session #1 (`invoked_skills == []`, `turns >= 5` on xcodebuild)
            s_cop = cop_dir / "cop-bare-1"
            s_cop.mkdir()
            cop_events = [{"type": "session.start", "data": {"sessionId": "copbare1", "cwd": f"{mock_home_prefix}/bob/App"}}]
            for idx in range(5):
                cop_events.append({"type": "user.message", "data": {"content": f"Run xcodebuild and xcrun simctl boot check #{idx}"}})
            (s_cop / "events.jsonl").write_text("\n".join(json.dumps(x) for x in cop_events) + "\n", encoding="utf-8")

            # 3) aidata read-only SQLite `claude_prompts.db` bare-chat session #2 (completes `>=2` bare-chat recurrence!)
            claude_db = aidata_clean / "claude_prompts.db"
            with contextlib.closing(sqlite3.connect(claude_db)) as conn:
                conn.execute(
                    "CREATE TABLE prompt (prompt_id TEXT, session_id TEXT, ts TEXT, slash_skill TEXT, cwd TEXT, text_preview TEXT)"
                )
                for idx in range(5):
                    conn.execute(
                        "INSERT INTO prompt VALUES (?, 'claudebare2', ?, '', ?, ?)",
                        (f"p{idx}", f"2026-12-05T0{idx}:00:00Z", f"{mock_home_prefix}/alice/App", f"Check xcodebuild test target and simctl logs step {idx}"),
                    )
                conn.commit()

            # 4) Completed Tier-A handoff with Redlines
            goal_a = handoff_root / "us-wave28-demo"
            goal_a.mkdir()
            (goal_a / "spec.md").write_text(
                "# Demo Spec\n## Hard Guardrails\n- Redline: NEVER treat unavailable radar counts as zero.\n",
                encoding="utf-8",
            )
            (goal_a / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")

            # Dry-run MUST NOT create watermark or pool files
            dry_proc = subprocess.run(
                [
                    sys.executable,
                    str(facade_cli),
                    "harvest-positive",
                    "--handoff-root", str(handoff_root),
                    "--sessions-dir", str(pi_dir),
                    "--copilot-dir", str(cop_dir),
                    "--aidata-dir", str(aidata_clean),
                    "--pool-path", str(pool_path),
                    "--watermark-file", str(wm_path),
                    "--dry-run",
                    "--full",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry_proc.returncode, 0, dry_proc.stderr)
            self.assertFalse(pool_path.exists())
            self.assertFalse(wm_path.exists())
            dry_doc = json.loads(dry_proc.stdout)
            self.assertGreaterEqual(dry_doc["harvested_counts"]["positive_co_creation"], 2)
            self.assertEqual(dry_doc["harvested_counts"]["repeated_improvisation"], 1)
            self.assertNotIn(f"{mock_home_prefix}/alice", dry_proc.stdout)
            self.assertNotIn(f"{mock_home_prefix}/bob", dry_proc.stdout)

            # Live run writes `0600` pool + watermark; immediate second run skips unchanged files via watermark
            live_proc = subprocess.run(
                [
                    sys.executable,
                    str(facade_cli),
                    "harvest-positive",
                    "--handoff-root", str(handoff_root),
                    "--sessions-dir", str(pi_dir),
                    "--copilot-dir", str(cop_dir),
                    "--aidata-dir", str(aidata_clean),
                    "--pool-path", str(pool_path),
                    "--watermark-file", str(wm_path),
                    "--now", "2026-12-05T02:00:00Z",
                    "--full",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(live_proc.returncode, 0, live_proc.stderr)
            self.assertTrue(pool_path.is_file())
            self.assertTrue(wm_path.is_file())
            self.assertEqual(pool_path.stat().st_mode & 0o777, 0o600)

            second_proc = subprocess.run(
                [
                    sys.executable,
                    str(facade_cli),
                    "harvest-positive",
                    "--handoff-root", str(handoff_root),
                    "--sessions-dir", str(pi_dir),
                    "--copilot-dir", str(cop_dir),
                    "--aidata-dir", str(aidata_clean),
                    "--pool-path", str(pool_path),
                    "--watermark-file", str(wm_path),
                    "--now", "2026-12-05T02:01:00Z",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(second_proc.returncode, 0, second_proc.stderr)
            second_doc = json.loads(second_proc.stdout)
            self.assertEqual(second_doc["surfaces"]["pi_sessions"]["scanned"], 0)
            self.assertEqual(second_doc["surfaces"]["pi_sessions"]["skipped_watermark"], 1)
            self.assertEqual(second_doc["surfaces"]["copilot_sessions"]["scanned"], 0)
            self.assertEqual(second_doc["surfaces"]["aidata_prompt_dbs"]["scanned"], 0)
            self.assertEqual(second_doc["surfaces"]["handoff_tier_a"]["scanned"], 0)

            # CLI `instincts list --status ready_for_review` and `instincts approve --no-sink`
            list_proc = subprocess.run(
                [
                    sys.executable,
                    str(facade_cli),
                    "instincts",
                    "list",
                    "--status", "ready_for_review",
                    "--pool-path", str(pool_path),
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(list_proc.returncode, 0, list_proc.stderr)
            list_doc = json.loads(list_proc.stdout)
            self.assertGreaterEqual(list_doc["count"], 3)
            target_id = list_doc["items"][0]["id"]

            app_proc = subprocess.run(
                [
                    sys.executable,
                    str(facade_cli),
                    "instincts",
                    "approve",
                    target_id,
                    "--pool-path", str(pool_path),
                    "--no-sink",
                    "--json",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(app_proc.returncode, 0, app_proc.stderr)
            app_doc = json.loads(app_proc.stdout)
            self.assertEqual(app_doc["status"], "approved")
            self.assertFalse(app_doc["sink_result"]["invoked"])


if __name__ == "__main__":
    unittest.main()
