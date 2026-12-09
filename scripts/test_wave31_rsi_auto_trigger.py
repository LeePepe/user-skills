#!/usr/bin/env python3
"""Regression tests for Wave 31 RSI 0-Token Evolution Queue Consumer, Eval Cache, and SW4 Ref Hygiene."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_CONTRACT = REPO_ROOT / "skills/skill-contract/scripts/skill_contract.py"


class Wave31RsiConsumerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.queue_path = self.home / ".local/state/skill-contract/evolution-queue.jsonl"
        self.roi_path = self.home / "skills-roi.json"
        self.cache_path = self.home / ".local/state/skill-contract/eval-cache.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, HOME=str(self.home), SKILL_CONTRACT_EVAL_CACHE_PATH=str(self.cache_path))
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(SKILL_CONTRACT), *args],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def write_queue_lines(self, items: list[dict]) -> None:
        self.queue_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.queue_path.parent, 0o700)
        text = "\n".join(json.dumps(it, ensure_ascii=False) for it in items) + "\n"
        self.queue_path.write_text(text, encoding="utf-8")
        os.chmod(self.queue_path, 0o600)

    def test_autonomy_redline_physical_lock_only_allows_owner_on_whole_skill_create_or_retire(self) -> None:
        # 1. Attempting to force requires_owner=True + needs_owner_decision on an in_skill_autonomous entry
        #    MUST be coerced back to requires_owner=False + queued_local!
        self.write_queue_lines([
            {
                "schema": "skill-evolution-candidate/v1",
                "dedup_key": "skill-evo:howto:latency_spike",
                "skill": "howto",
                "metric_key": "latency_spike",
                "metric_value": 45.0,
                "action_scope": "in_skill_autonomous",
                "requires_owner": True,
                "status": "needs_owner_decision",
                "reason": "Script latency spike",
            }
        ])
        r_pre = self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--json")
        self.assertEqual(r_pre.returncode, 0, r_pre.stderr)
        pre_doc = json.loads(r_pre.stdout)
        self.assertEqual(pre_doc["actionable_count"], 1)
        self.assertEqual(pre_doc["actionable_keys"], ["skill-evo:howto:latency_spike"])

        # 2. Enqueueing create_new_skill and retire_whole_skill sets requires_owner=True and status=needs_owner_decision,
        #    and cindy-precheck does NOT wake the autonomous fixer solely for owner-gated items.
        r_new = self.run_cli(
            "enqueue-evolution",
            "--skill", "brand-new-candidate-skill",
            "--metric-key", "missing_domain_skill",
            "--action-scope", "create_new_skill",
            "--reason", "Create whole new skill package",
            "--queue-path", str(self.queue_path),
            "--json",
        )
        self.assertEqual(r_new.returncode, 0, r_new.stderr)
        enq_new = json.loads(r_new.stdout)["enqueued"][0]
        self.assertTrue(enq_new["requires_owner"])
        self.assertEqual(enq_new["status"], "needs_owner_decision")

        r_retire = self.run_cli(
            "enqueue-evolution",
            "--skill", "howto",
            "--metric-key", "retire_proposal",
            "--action-scope", "retire_whole_skill",
            "--reason", "Retire whole skill package",
            "--queue-path", str(self.queue_path),
            "--json",
        )
        self.assertEqual(r_retire.returncode, 0, r_retire.stderr)
        enq_ret = json.loads(r_retire.stdout)["enqueued"][0]
        self.assertTrue(enq_ret["requires_owner"])
        self.assertEqual(enq_ret["status"], "needs_owner_decision")

        # Claim only claims the autonomous item, never requires_owner=True items
        r_claim = json.loads(self.run_cli("claim-evolution", "--max-items", "5", "--queue-path", str(self.queue_path), "--json").stdout)
        self.assertEqual(r_claim["claimed_count"], 1)
        self.assertEqual(r_claim["claimed"][0]["dedup_key"], "skill-evo:howto:latency_spike")
        self.assertFalse(r_claim["claimed"][0]["requires_owner"])

        # Now only fixing + needs_owner_decision remain -> --cindy-precheck must output CINDY_PRECHECK_OK and exit 2!
        r_cindy_idle = self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--cindy-precheck")
        self.assertEqual(r_cindy_idle.returncode, 2)
        self.assertEqual(r_cindy_idle.stdout.splitlines()[0], "CINDY_PRECHECK_OK")

    def test_precheck_silent_resolutions_lease_rollback_and_roi_ingestion(self) -> None:
        expired_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        self.write_queue_lines([
            {"dedup_key": "skill-evo:layered-data-warehouse:low_roi_proposal", "skill": "layered-data-warehouse", "metric_key": "low_roi_proposal", "status": "queued_local"},
            {"dedup_key": "skill-evo:grilling:low_roi_proposal", "skill": "grilling", "metric_key": "low_roi_proposal", "status": "queued_local"},
            {"dedup_key": "skill-evo:grill-me:low_roi_proposal", "skill": "grill-me", "metric_key": "low_roi_proposal", "status": "queued_local"},
            {"dedup_key": "skill-evo:team-lead:low_roi_proposal", "skill": "team-lead", "metric_key": "low_roi_proposal", "status": "queued_local"},
            {"dedup_key": "skill-evo:save-tool:stalled_fix", "skill": "save-tool", "metric_key": "stalled_fix", "status": "fixing", "lease_expires_at": expired_iso, "attempt": 1},
        ])
        # ROI snapshot with 1 healthy guardian (team-lead) and 1 real degraded skill (story-craft, N=8 >= 5, exit2=0.25)
        self.roi_path.write_text(json.dumps({
            "skill_version_evolution": [
                {
                    "skill": "team-lead",
                    "current_version": {"subtree_sha": "3cdad47", "sessions": 12, "script_call_count": 40, "exit2_error_rate": 0.02, "broken_drawer_count": 0},
                    "delta": {"regressed_dimensions": []},
                },
                {
                    "skill": "story-craft",
                    "current_version": {"subtree_sha": "9280d20", "sessions": 8, "script_call_count": 8, "exit2_error_rate": 0.25, "broken_drawer_count": 0},
                    "delta": {"regressed_dimensions": ["l2"]},
                },
                {
                    "skill": "deep-research",
                    "current_version": {"subtree_sha": "66fcead", "sessions": 2, "script_call_count": 2, "exit2_error_rate": 0.50, "broken_drawer_count": 1},
                    "delta": {"regressed_dimensions": ["l1"]},
                },
            ]
        }), encoding="utf-8")

        r_cindy = self.run_cli(
            "precheck-evolution",
            "--queue-path", str(self.queue_path),
            "--roi-snapshot", str(self.roi_path),
            "--cindy-precheck",
            "--json",
        )
        self.assertEqual(r_cindy.returncode, 0, r_cindy.stderr)
        lines = r_cindy.stdout.splitlines()
        self.assertEqual(lines[0], "CINDY_PRECHECK_OK")
        pre_doc = json.loads("\n".join(lines[1:]))
        # save-tool (rolled back from expired lease) + story-craft (auto-enqueued N=8>=5); deep-research ignored (N=2<5)
        self.assertEqual(sorted(pre_doc["actionable_keys"]), ["skill-evo:save-tool:stalled_fix", "skill-evo:story-craft:exit2_error_rate"])

        lst = json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)
        by_key = {it["dedup_key"]: it for it in lst["items"]}
        self.assertEqual(by_key["skill-evo:layered-data-warehouse:low_roi_proposal"]["status"], "archived_retired")
        self.assertEqual(by_key["skill-evo:grilling:low_roi_proposal"]["status"], "archived_retired")
        self.assertEqual(by_key["skill-evo:grill-me:low_roi_proposal"]["status"], "archived_retired")
        self.assertEqual(by_key["skill-evo:team-lead:low_roi_proposal"]["status"], "healthy_false_alarm")
        self.assertEqual(by_key["skill-evo:save-tool:stalled_fix"]["status"], "queued_local")
        self.assertEqual(stat.S_IMODE(self.queue_path.stat().st_mode), 0o600)

    def test_precheck_manual_slash_skill_uses_synthetic_repo(self) -> None:
        repo = self.root / "synthetic-repo"
        skill_dir = repo / "skills/manual-interview"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: manual-interview\ndescription: test manual skill\ndisable-model-invocation: true\n---\n# Manual Interview\n",
            encoding="utf-8",
        )
        self.write_queue_lines([
            {
                "dedup_key": "skill-evo:manual-interview:low_roi_proposal",
                "skill": "manual-interview",
                "metric_key": "low_roi_proposal",
                "status": "queued_local",
            }
        ])

        result = self.run_cli(
            "precheck-evolution",
            "--repo", str(repo),
            "--queue-path", str(self.queue_path),
            "--roi-snapshot", str(self.roi_path),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        items = json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"]
        self.assertEqual(items[0]["status"], "exempted_manual_slash")

    def test_complete_and_verifying_5_runs_healed_vs_requeue_and_escalation(self) -> None:
        # Enqueue + claim + complete -> verifying_5_runs with real git subtree sha
        self.run_cli("enqueue-evolution", "--skill", "howto", "--metric-key", "eval_latency", "--metric-value", "20.0", "--consecutive-breaches", "2", "--queue-path", str(self.queue_path), "--json")
        self.run_cli("claim-evolution", "--skill", "howto", "--queue-path", str(self.queue_path), "--json")
        comp = json.loads(self.run_cli(
            "complete-evolution",
            "--skill", "howto",
            "--outcome", "verifying_5_runs",
            "--before-summary", "20s",
            "--after-summary", "3s",
            "--queue-path", str(self.queue_path),
            "--json",
        ).stdout)
        rec = comp["records"][0]
        self.assertEqual(rec["status"], "verifying_5_runs")
        fixed_sha = rec["fixed_subtree_sha"]
        self.assertTrue(fixed_sha and len(fixed_sha) == 7)
        self.assertTrue(rec["fixed_commit_sha"])

        # Case A: 3 post-fix runs (<5) -> stays in verifying_5_runs with verified_samples=3
        self.roi_path.write_text(json.dumps({
            "skill_version_evolution": [{
                "skill": "howto",
                "current_version": {"subtree_sha": fixed_sha, "sessions": 3, "invocations": 3, "script_call_count": 2, "r1_total": 0, "exit2_error_rate": 0.0, "broken_drawer_count": 0},
                "delta": {"regressed_dimensions": []},
                "versions": [{"subtree_sha": fixed_sha, "sessions": 3, "invocations": 3, "script_call_count": 2, "r1_total": 0, "exit2_error_rate": 0.0, "broken_drawer_count": 0}],
            }]
        }), encoding="utf-8")
        self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--json")
        st_3 = json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"][0]
        self.assertEqual(st_3["status"], "verifying_5_runs")
        self.assertEqual(st_3["verified_samples"], 3)

        # Case B: 6 post-fix runs (>=5) AND clean -> transitions to healed!
        self.roi_path.write_text(json.dumps({
            "skill_version_evolution": [{
                "skill": "howto",
                "current_version": {"subtree_sha": fixed_sha, "sessions": 6, "invocations": 5, "script_call_count": 10, "r1_total": 1, "exit2_error_rate": 0.0, "broken_drawer_count": 0},
                "delta": {"regressed_dimensions": []},
                "versions": [{"subtree_sha": fixed_sha, "sessions": 6, "invocations": 5, "script_call_count": 10, "r1_total": 1, "exit2_error_rate": 0.0, "broken_drawer_count": 0}],
            }]
        }), encoding="utf-8")
        self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--json")
        st_healed = json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"][0]
        self.assertEqual(st_healed["status"], "healed")
        self.assertGreaterEqual(st_healed["verified_samples"], 6)

        # Case C: Regression persists after >=5 runs -> attempt 1->2 requeues to queued_local; attempt 3->escalated_after_retries
        self.write_queue_lines([
            {
                "dedup_key": "skill-evo:save-tool:broken_drawer_count",
                "skill": "save-tool",
                "metric_key": "broken_drawer_count",
                "status": "verifying_5_runs",
                "attempt": 1,
                "max_attempts": 3,
                "fixed_subtree_sha": "abc1234",
            },
            {
                "dedup_key": "skill-evo:asset-screener:broken_drawer_count",
                "skill": "asset-screener",
                "metric_key": "broken_drawer_count",
                "status": "verifying_5_runs",
                "attempt": 3,
                "max_attempts": 3,
                "fixed_subtree_sha": "def5678",
            },
        ])
        self.roi_path.write_text(json.dumps({
            "skill_version_evolution": [
                {
                    "skill": "save-tool",
                    "current_version": {"subtree_sha": "abc1234", "sessions": 5, "broken_drawer_count": 1, "exit2_error_rate": 0.0},
                    "delta": {"regressed_dimensions": ["l1"]},
                    "versions": [{"subtree_sha": "abc1234", "sessions": 5, "broken_drawer_count": 1, "exit2_error_rate": 0.0}],
                },
                {
                    "skill": "asset-screener",
                    "current_version": {"subtree_sha": "def5678", "sessions": 7, "broken_drawer_count": 1, "exit2_error_rate": 0.0},
                    "delta": {"regressed_dimensions": ["l1"]},
                    "versions": [{"subtree_sha": "def5678", "sessions": 7, "broken_drawer_count": 1, "exit2_error_rate": 0.0}],
                },
            ]
        }), encoding="utf-8")
        self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--json")
        by_k = {it["dedup_key"]: it for it in json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"]}
        self.assertEqual(by_k["skill-evo:save-tool:broken_drawer_count"]["status"], "queued_local")
        self.assertEqual(by_k["skill-evo:save-tool:broken_drawer_count"]["attempt"], 2)
        self.assertEqual(by_k["skill-evo:asset-screener:broken_drawer_count"]["status"], "escalated_after_retries")

    def test_eval_cache_hits_misses_invalidation_and_never_caches_failures(self) -> None:
        # Build a synthetic mini-repo with 2 skills (1 passing, 1 failing) to verify cache invariants deterministically
        fake_repo = self.root / "fake_repo"
        for sk_name, exit_code in (("alpha-skill", 0), ("beta-skill", 1)):
            sk_dir = fake_repo / "skills" / sk_name
            (sk_dir / "references").mkdir(parents=True)
            (sk_dir / ".claude-plugin").mkdir(parents=True)
            (sk_dir / "SKILL.md").write_text(f"---\nname: {sk_name}\ndescription: \"Synthetic {sk_name}\"\n---\n# {sk_name}\n", encoding="utf-8")
            (sk_dir / ".claude-plugin/plugin.json").write_text(json.dumps({"name": sk_name, "version": "1.0.0", "description": f"Synthetic {sk_name}"}), encoding="utf-8")
            (sk_dir / "references/eval-cases.json").write_text(json.dumps({
                "schema": "skill-eval-cases/v1",
                "version": 1,
                "active_cases": [{
                    "id": "EV-001",
                    "title": "Test cmd",
                    "tags": ["cli"],
                    "cmd": f"python3 -c 'import sys; sys.exit({exit_code})'",
                    "expect_exit": 0,
                }],
            }), encoding="utf-8")

        # 1. Run all on fake_repo -> alpha-skill passes (cached), beta-skill fails (MUST NOT be cached)
        r1 = self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json")
        self.assertEqual(r1.returncode, 1)
        d1 = json.loads(r1.stdout)
        self.assertEqual((d1["cache_hits"], d1["cache_misses"]), (0, 2))
        self.assertEqual([f["skill"] for f in d1["failures"]], ["beta-skill"])

        # 2. Second run -> alpha-skill hits cache (1 hit), beta-skill re-runs and still fails (1 miss)!
        r2 = self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json")
        self.assertEqual(r2.returncode, 1)
        d2 = json.loads(r2.stdout)
        self.assertEqual((d2["cache_hits"], d2["cache_misses"]), (1, 1))
        self.assertEqual([f["skill"] for f in d2["failures"]], ["beta-skill"])

        # 3. Fix beta-skill -> alpha-skill hits cache, beta-skill runs & passes -> 0 failures
        (fake_repo / "skills/beta-skill/references/eval-cases.json").write_text(json.dumps({
            "schema": "skill-eval-cases/v1",
            "version": 1,
            "active_cases": [{
                "id": "EV-001",
                "title": "Test cmd fixed",
                "tags": ["cli"],
                "cmd": "python3 -c 'import sys; sys.exit(0)'",
                "expect_exit": 0,
            }],
        }), encoding="utf-8")
        r3 = self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        d3 = json.loads(r3.stdout)
        self.assertEqual((d3["cache_hits"], d3["cache_misses"]), (1, 1))

        # 4. Third run -> both hit cache (2 hits, 0 misses), and --no-cache forces 0 hits, 2 misses
        d4 = json.loads(self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json").stdout)
        self.assertEqual((d4["cache_hits"], d4["cache_misses"]), (2, 0))
        d5 = json.loads(self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--no-cache", "--json").stdout)
        self.assertEqual((d5["cache_hits"], d5["cache_misses"]), (0, 2))

    def test_workflow_hub_sw4_has_no_dead_auto_review_merge_ref(self) -> None:
        spec_path = REPO_ROOT / "skills/workflow-hub/references/sub-workflow-specs.json"
        raw = spec_path.read_text(encoding="utf-8")
        self.assertNotIn("auto-review-merge", raw)
        doc = json.loads(raw)
        sw4 = next(item for item in doc["active_specs"] if item["id"] == "SW4")
        self.assertTrue(any("ci-monitor.py" in p for p in sw4["owned_paths"]))
        self.assertIn("ci-monitor.py", sw4["bootstrap_prompt"])

    def test_complete_evolution_never_clobbers_owner_gated_records_and_zero_pii_blocks_email_identifiers(self) -> None:
        # 1. Enqueue retire_whole_skill (owner-gated) for howto
        self.run_cli(
            "enqueue-evolution",
            "--skill", "howto",
            "--metric-key", "retire_proposal",
            "--action-scope", "retire_whole_skill",
            "--reason", "Retire whole skill",
            "--queue-path", str(self.queue_path),
            "--json",
        )
        # Explicit --dedup-key targeting owner-gated entry MUST reject with exit 2
        r_reject = self.run_cli(
            "complete-evolution",
            "--skill", "howto",
            "--dedup-key", "skill-evo:howto:retire_proposal",
            "--outcome", "verifying_5_runs",
            "--queue-path", str(self.queue_path),
            "--json",
        )
        self.assertEqual(r_reject.returncode, 2)
        # Unscoped --skill howto MUST NOT overwrite retire_proposal; it creates/updates an autonomous record instead
        r_auto = self.run_cli(
            "complete-evolution",
            "--skill", "howto",
            "--metric-key", "latency_fix",
            "--outcome", "verifying_5_runs",
            "--queue-path", str(self.queue_path),
            "--json",
        )
        self.assertEqual(r_auto.returncode, 0, r_auto.stderr)
        items = {it["dedup_key"]: it for it in json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"]}
        self.assertEqual(items["skill-evo:howto:retire_proposal"]["action_scope"], "retire_whole_skill")
        self.assertTrue(items["skill-evo:howto:retire_proposal"]["requires_owner"])
        self.assertEqual(items["skill-evo:howto:retire_proposal"]["status"], "needs_owner_decision")
        self.assertEqual(items["skill-evo:howto:latency_fix"]["status"], "verifying_5_runs")

        # 2. Non-example email in --metric-key or on-disk record must NEVER persist to disk or stdout
        r_pii = json.loads(self.run_cli(
            "enqueue-evolution",
            "--skill", "howto",
            "--metric-key", "leak.person@gmail.com",
            "--consecutive-breaches", "2",
            "--queue-path", str(self.queue_path),
            "--json",
        ).stdout)
        self.assertEqual(r_pii["enqueued_count"], 0)
        self.assertIn("rejected_pii_identifier", r_pii["below_threshold"])
        self.assertNotIn("leak.person@gmail.com", self.queue_path.read_text(encoding="utf-8"))

    def test_dry_run_leaves_fs_untouched_and_aged_out_versions_window_still_verifies(self) -> None:
        # 1. --dry-run on nonexistent dir must NOT create parent dir or .evolution-queue.lock
        missing_q = self.root / "nonexistent_state_dir/evolution-queue.jsonl"
        r_dry_missing = self.run_cli("precheck-evolution", "--queue-path", str(missing_q), "--roi-snapshot", str(self.roi_path), "--dry-run", "--json")
        self.assertEqual(r_dry_missing.returncode, 0)
        self.assertFalse(missing_q.parent.exists())

        # 2. --dry-run on existing queue must leave bytes 100% identical
        self.write_queue_lines([{
            "dedup_key": "skill-evo:grilling:low_roi_proposal",
            "skill": "grilling",
            "metric_key": "low_roi_proposal",
            "status": "queued_local",
        }])
        before_bytes = self.queue_path.read_bytes()
        r_dry_existing = json.loads(self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--dry-run", "--json").stdout)
        self.assertEqual(len(r_dry_existing["transitions"]), 1)
        self.assertEqual(self.queue_path.read_bytes(), before_bytes)

        # 3. Aged-out fixed_subtree_sha after >=5 newer commits after fixed_at still accumulates post-fix samples -> healed!
        self.write_queue_lines([{
            "dedup_key": "skill-evo:howto:eval_latency",
            "skill": "howto",
            "metric_key": "eval_latency",
            "status": "verifying_5_runs",
            "attempt": 1,
            "fixed_subtree_sha": "000old1",
            "fixed_at": "2026-12-05T10:00:00+00:00",
        }])
        self.roi_path.write_text(json.dumps({
            "skill_version_evolution": [{
                "skill": "howto",
                "current_version": {"subtree_sha": "new9995", "t_start": "2026-12-05T15:00:00+00:00", "sessions": 4, "broken_drawer_count": 0, "exit2_error_rate": 0.0},
                "delta": {"regressed_dimensions": []},
                "versions": [
                    {"subtree_sha": "new9991", "t_start": "2026-12-05T11:00:00+00:00", "sessions": 2, "broken_drawer_count": 0, "exit2_error_rate": 0.0},
                    {"subtree_sha": "new9995", "t_start": "2026-12-05T15:00:00+00:00", "sessions": 4, "broken_drawer_count": 0, "exit2_error_rate": 0.0},
                ],
            }]
        }), encoding="utf-8")
        self.run_cli("precheck-evolution", "--queue-path", str(self.queue_path), "--roi-snapshot", str(self.roi_path), "--json")
        rec = json.loads(self.run_cli("list-evolution", "--queue-path", str(self.queue_path), "--json").stdout)["items"][0]
        self.assertEqual(rec["status"], "healed")
        self.assertEqual(rec["verified_samples"], 6)

    def test_custom_drawer_invalidation_cross_script_invalidation_and_worker_module_isolation(self) -> None:
        fake_repo = self.root / "iso_repo"
        sk_a = fake_repo / "skills/sk-a"
        (sk_a / "scripts").mkdir(parents=True)
        (sk_a / "references").mkdir(parents=True)
        (sk_a / ".claude-plugin").mkdir(parents=True)
        (fake_repo / "scripts").mkdir(parents=True)
        (sk_a / "SKILL.md").write_text("---\nname: sk-a\ndescription: \"sk-a\"\n---\n# sk-a\n", encoding="utf-8")
        (sk_a / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "sk-a", "version": "1.0.0", "description": "sk-a"}), encoding="utf-8")

        # Two sub-packages in the same skill with identically named `helper_mod.py` AND checking `"unittest" not in sys.modules`
        for sub, val in (("one", "ONE"), ("two", "TWO")):
            d = sk_a / "scripts" / sub
            d.mkdir(parents=True)
            (d / "helper_mod.py").write_text(f"VALUE = {val!r}\n", encoding="utf-8")
            (d / "run.py").write_text(
                "import sys, helper_mod\n"
                "assert 'unittest' not in sys.modules, 'unittest leaked into CLI'\n"
                f"assert helper_mod.VALUE == {val!r}, helper_mod.VALUE\n"
                "print(helper_mod.VALUE)\n",
                encoding="utf-8",
            )
        shared_test = fake_repo / "scripts/test_shared_dep.py"
        shared_test.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
        (sk_a / "references/eval-cases.json").write_text(json.dumps({
            "schema": "skill-eval-cases/v1",
            "version": 1,
            "active_cases": [
                {"id": "EV-001", "title": "s1", "tags": ["cli"], "cmd": "python3 skills/sk-a/scripts/one/run.py", "expect_exit": 0, "expect_stdout_contains": ["ONE"]},
                {"id": "EV-002", "title": "s2", "tags": ["cli"], "cmd": "python3 skills/sk-a/scripts/two/run.py", "expect_exit": 0, "expect_stdout_contains": ["TWO"]},
                {"id": "EV-003", "title": "ut", "tags": ["cli"], "cmd": "python3 -m unittest scripts.test_shared_dep", "expect_exit": 0},
            ],
        }), encoding="utf-8")

        # Pass + populate cache
        r1 = self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json")
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        # Break root scripts/test_shared_dep.py -> MUST invalidate cache and fail!
        shared_test.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(False)\n", encoding="utf-8")
        r2 = self.run_cli("eval", "--repo", str(fake_repo), "--strict", "--json")
        self.assertEqual(r2.returncode, 1)

        # Custom --drawer outside skills/ -> editing custom drawer MUST invalidate cache!
        custom_drawer = self.root / "custom-eval.json"
        custom_drawer.write_text(json.dumps({
            "schema": "skill-eval-cases/v1",
            "version": 1,
            "active_cases": [{"id": "EV-001", "title": "custom", "tags": ["cli"], "cmd": "python3 -c 'import sys; sys.exit(0)'", "expect_exit": 0}],
        }), encoding="utf-8")
        self.assertEqual(self.run_cli("eval", "--drawer", str(custom_drawer), "--strict", "--json").returncode, 0)
        custom_drawer.write_text(json.dumps({
            "schema": "skill-eval-cases/v1",
            "version": 1,
            "active_cases": [{"id": "EV-001", "title": "custom fail", "tags": ["cli"], "cmd": "python3 -c 'import sys; sys.exit(1)'", "expect_exit": 0}],
        }), encoding="utf-8")
        self.assertEqual(self.run_cli("eval", "--drawer", str(custom_drawer), "--strict", "--json").returncode, 1)


if __name__ == "__main__":
    unittest.main()
