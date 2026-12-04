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

    def test_facade_and_core_budgets_and_runtime_symlink(self):
        self.assertLessEqual(len(FACADE_PATH.read_text(encoding="utf-8").splitlines()), 280)
        core_dir = FACADE_PATH.parent / "skill_retro_core"
        forbidden = ("base64.b64decode", "zlib.decompress", "exec(compile")
        for path in core_dir.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            self.assertLessEqual(len(source.splitlines()), 980, path)
            self.assertFalse(any(token in source for token in forbidden), path)
        runtime = FACADE_PATH.parent / "skill_runtime"
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.readlink().as_posix(), "../../skill-contract/scripts/skill_runtime")
        self.assertIs(self.mod.SF_DATALESS, self.mod.RUNTIME_SF_DATALESS)
        self.assertTrue(hasattr(self.mod, "redact_payload"))
        self.assertTrue(hasattr(self.mod, "read_copilot_sessions"))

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
            self.assertEqual(result["m2_dispatch_plan"]["parallel_m1_dispatches"][0]["dispatch_cwd"], str(dev_root / "user-skills"))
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


if __name__ == "__main__":
    unittest.main()
