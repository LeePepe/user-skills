#!/usr/bin/env python3
"""Wave 4 full RSI v2 pipeline and hermetic home-cleanup tests."""

from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from urllib.parse import quote

from rsi_control import PrivacyGuard, RSIControl
from rsi_control.privacy_guard import InMemoryEvidenceResolver
from rsi_eval import DeterministicRuleJudgeAdapter, JevFastJudgeAdapter, LLMJudgeAdapter, ScorerRunner
from rsi_eval.jev_fast_judge import DeterministicJevClient
from rsi_evolution import (
    AuxiliarySourcePrivacyGate,
    CrossHostPrivacyDeniedError,
    DeliveryPolicy,
    DeliveryRouter,
    EvolutionStateMachine,
    PublicSkillsRepoPRAdapter,
    SQLiteStateStoreAdapter,
)
from rsi_evolution.models import DEPLOYMENT_STATES, EVALUATION_STATES
from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter
from rsi_warehouse.collectors import FalconJevCollector, PiCollectorAdapter
from rsi_warehouse.models import SessionKey
from rsi_warehouse.warehouse import RSIWarehouse


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "traces"
CLEANUP_SCRIPT = REPO_ROOT / "scripts" / "rsi_home_cleanup.py"


def _git_repo(path: Path) -> str:
    path.mkdir()
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "RSI Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)
    (path / "README.md").write_text("sanitized fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "fixture"], check=True, capture_output=True)
    return subprocess.check_output(
        ["git", "-C", str(path), "rev-parse", "HEAD"], text=True
    ).strip()


def _promote_public_draft(warehouse: RSIWarehouse, pi_output, raw: bytes, guard: PrivacyGuard):
    session = next(item for item in pi_output.sessions if item.privacy_tier == "public")
    draft = warehouse.export_evidence_draft(
        session_ref=SessionKey(session.device_id, session.agent_host, session.external_session_id),
        eval_kind="candidate_admission",
        assembled_at_utc_ms=1796947200000,
        user_intent="Verify a bounded public skill improvement",
    )
    wire = draft.to_wire_dict()
    resolver = InMemoryEvidenceResolver()
    pointers = list(wire["dossier"]["rawPointers"]) + list(wire["artifacts"]["rawPointers"])
    for pointer in pointers:
        content = raw[pointer["byteStart"] : pointer["byteEnd"]]
        resolver.register(
            pointer["refId"],
            content,
            device_id=wire["deviceId"],
            privacy_tier=wire["privacyTier"],
            scope_id=wire["scopeId"],
        )
    return guard.promote_draft(
        wire,
        bundle_id="bundle-w4-c1",
        evidence_resolver=resolver,
    )


class TestRSIV2FullPipeline(unittest.TestCase):
    def test_complete_real_sqlite_git_pipeline_and_privacy_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pi_path = tmp / "pi.jsonl"
            fixture_lines = FIXTURE_ROOT.joinpath("pi.jsonl").read_bytes().splitlines(keepends=True)
            extra_lines = b"".join(
                (
                    f'{{"type":"tool_call","session_id":"sess-pi-001",'
                    f'"tool_call_id":"extra-{index}","tool_name":"read",'
                    f'"arguments":{{"path":"skills/demo-skill/SKILL.md"}},'
                    f'"is_error":false,"exit_code":0,"duration_ms":10,'
                    f'"timestamp":"2026-04-10T01:01:{index:02d}Z"}}\n'
                ).encode("utf-8")
                for index in range(2)
            )
            pi_raw = b"".join(fixture_lines[:7]) + extra_lines + b"".join(fixture_lines[7:])
            pi_path.write_bytes(pi_raw)
            pi = PiCollectorAdapter(
                known_public_skills=frozenset({"demo-skill"}),
                trusted_public_repos=frozenset({"repo-demo"}),
                trusted_public_scopes=frozenset({"global_public"}),
            ).collect(pi_path, device_id="dev-primary", now_utc_ms=1796947200000)
            self.assertEqual(len(pi.skill_exposures), 7)
            falcon_db = tmp / "falcon.sqlite"
            from tests.rsi.fixtures.traces.falcon_sample import build_falcon_sample_db

            build_falcon_sample_db(falcon_db)
            falcon = FalconJevCollector(
                known_public_skills=frozenset({"public-demo-skill"})
            ).collect(falcon_db, device_id="dev-primary", now_utc_ms=1796947200000)
            guard = PrivacyGuard()

            with RSIWarehouse(tmp / "warehouse.sqlite", promotion_verifier=guard.verify_promotion_proof) as warehouse:
                first_pi = warehouse.ingest(pi)
                second_pi = warehouse.ingest(pi)
                first_falcon = warehouse.ingest(falcon)
                second_falcon = warehouse.ingest(falcon)
                self.assertGreater(first_pi.inserted_rows, 0)
                self.assertEqual(second_pi.inserted_rows, 0)
                self.assertGreater(first_falcon.inserted_rows, 0)
                self.assertEqual(second_falcon.inserted_rows, 0)

                bundle = _promote_public_draft(warehouse, pi, pi_raw, guard)
                canonical_json, promotion_proof = guard.issue_promotion_proof(bundle)
                warehouse.store.record_evidence_bundle(
                    canonical_json,
                    first_pi.batch_id,
                    promotion_proof=promotion_proof,
                )

                scorer = ScorerRunner(
                    judges=(
                        DeterministicRuleJudgeAdapter(),
                        JevFastJudgeAdapter(
                            client=DeterministicJevClient(
                                {"label": "pass", "confidence": 0.91, "margin": 0.58}
                            ),
                            tuning={
                                "shadowPolicy": {"minPrecision": 0.50},
                                "jev": {"greyLow": 0.30, "greyHigh": 0.70, "minMargin": 0.25},
                            },
                        ),
                        LLMJudgeAdapter(
                            lambda _bundle, _spec: {
                                "label": "pass",
                                "score": 1.0,
                                "citations": [_bundle.bundle_id],
                                "rationale": "Cited public evidence.",
                            }
                        ),
                    ),
                    privacy_guard=guard,
                )
                scorer_spec = {
                    "slug": "pipeline-contract",
                    "name": "Pipeline Contract",
                    "passingScore": 0.70,
                    "prompt": "Check the bounded public skill patch.",
                    "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
                    "x-requiresL2": True,
                }
                report = scorer.run(bundle, (scorer_spec,))
                self.assertEqual(report.aggregate_status, "pass")
                self.assertEqual(report.scorer_results[0].verdict, "scored")

                discovered = FastSQLDiscoveryAdapter(warehouse).discover()
                self.assertTrue(discovered, "the sanitized retry fixture must produce a SQL candidate")
                candidate = replace(
                    discovered[0],
                    candidate_id="candidate-w4-c1",
                    target_kind="public_skill",
                    target_ref="skills/demo-skill/SKILL.md",
                    action_scope="in_skill_autonomous",
                    privacy_tier="public",
                    scope_id="global_public",
                    requires_owner=False,
                )
                state_machine = EvolutionStateMachine(SQLiteStateStoreAdapter(warehouse.store))
                state_machine.register_discovered(candidate)
                state_machine.attach_draft_evidence(candidate.candidate_id, bundle.bundle_id)
                scored = state_machine.attach_evidence_and_score(
                    candidate.candidate_id, bundle, report.scorer_results[0]
                )
                self.assertEqual(scored.status, "scored_ready")

                repo_root = tmp / "git-repo"
                head_sha = _git_repo(repo_root)
                worktree = tmp / "git-worktree"
                from rsi_control.worktree_manager import CleanWorktreeManager

                manager = CleanWorktreeManager()
                receipt = manager.provision(repo_root, head_sha, worktree)
                try:
                    control = RSIControl()
                    decision = control.evaluate_gates(
                        scored,
                        bundle,
                        report,
                        requested_action="open_pr",
                        worktree_receipt=receipt,
                    )
                    self.assertTrue(decision.allowed)
                    self.assertFalse(decision.requires_human_approval)
                    self.assertTrue(all(result.passed for result in decision.hard_gate_results))
                    self.assertTrue(decision.soft_advisory_results)
                    self.assertTrue(
                        control.evaluate_gates(
                            scored,
                            bundle,
                            report,
                            requested_action="trial_pr_merge",
                            worktree_receipt=receipt,
                        ).requires_human_approval
                    )

                    opened: list[dict] = []

                    def open_pr(**kwargs):
                        opened.append(dict(kwargs))
                        return "https://example.invalid/rsi/pr/1"

                    router = DeliveryRouter((PublicSkillsRepoPRAdapter(pr_opener=open_pr),))
                    delivery = router.deliver(
                        scored,
                        bundle,
                        "--- a/skills/demo-skill/SKILL.md\n+++ b/skills/demo-skill/SKILL.md\n+Rule\n",
                        DeliveryPolicy(
                            host_role="primary",
                            trial_status="active",
                            auto_merge_enabled=True,
                            dry_run=False,
                        ),
                    )
                    self.assertEqual(delivery.status, "pr_opened")
                    self.assertFalse(delivery.auto_merge_enabled)
                    self.assertTrue(delivery.auto_merge_blocked_by_trial)
                    self.assertEqual(opened[0]["auto_merge"], False)

                    outcome = state_machine.create_outcome(
                        scored.candidate_id,
                        "outcome-w4-c1",
                        occurred_at_utc_ms=1796947200000,
                        min_verification_samples=5,
                    )
                    evidence_id = bundle.bundle_id
                    for evaluation, deployment in (
                        ("confirmed", "unchanged"),
                        ("intervened", "unchanged"),
                        ("awaiting_exposure", "unchanged"),
                        ("awaiting_exposure", "pr_opened"),
                        ("awaiting_exposure", "deployed"),
                    ):
                        outcome = state_machine.transition_outcome(
                            outcome.outcome_id,
                            evaluation,
                            deployment,
                            "rsi-v2-e2e",
                            evidence_id,
                            outcome.updated_at_utc_ms + 1,
                            "sanitized pipeline transition",
                        )
                    exposure_ids = [
                        exposure.exposure_natural_id
                        for exposure in pi.skill_exposures
                        if exposure.privacy_tier == "public"
                    ]
                    for exposure_id in exposure_ids:
                        outcome = state_machine.record_verification_exposure(
                            outcome.outcome_id, exposure_id
                        )
                    outcome = state_machine.transition_outcome(
                        outcome.outcome_id,
                        "preliminary",
                        "deployed",
                        "rsi-v2-e2e",
                        evidence_id,
                        outcome.updated_at_utc_ms + 1,
                        "seven verification exposures observed",
                        fixed_commit_sha=head_sha,
                    )
                    outcome = state_machine.transition_outcome(
                        outcome.outcome_id,
                        "verified",
                        "deployed",
                        "rsi-v2-e2e",
                        evidence_id,
                        outcome.updated_at_utc_ms + 1,
                        "verification threshold met",
                        fixed_commit_sha=head_sha,
                    )
                    self.assertEqual((len(EVALUATION_STATES), len(DEPLOYMENT_STATES)), (8, 7))
                    self.assertEqual(outcome.evaluation_state, "verified")
                    self.assertEqual(outcome.observed_samples, 7)
                    self.assertEqual(len(outcome.unique_exposure_ids), 7)
                finally:
                    manager.teardown(repo_root, worktree, force=True)

                auxiliary = AuxiliarySourcePrivacyGate(warehouse)
                self.assertIn(
                    auxiliary.query("dws_collection_coverage_daily", level="L0")["level"],
                    ("L0",),
                )
                public_l1 = auxiliary.query("dws_collection_coverage_daily", level="L1")
                self.assertEqual(public_l1["level"], "L1")
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    auxiliary.query("dws_collection_coverage_daily", level="L2")
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    auxiliary.query(
                        "dws_collection_coverage_daily",
                        level="L1",
                        privacy_tier="work",
                        scope_id="work_primary",
                    )


class TestWave4Regression(unittest.TestCase):
    @staticmethod
    def _pii_samples() -> list[str]:
        mac = "/" + "/".join(("Users", "synthetic-user", "secret"))
        private = "/" + "/".join(("private", "var", "folders", "synthetic"))
        return [
            private, mac, "/" + "/".join(("home", "synthetic-user", "secret")),
            "/" + "/".join(("Volumes", "synthetic", "secret")), mac.replace("/", "//"),
            "C:" + mac.replace("/", chr(92)), quote(mac, safe=""), quote(private, safe=""),
            "alice@" + "corp.com", "-".join(("12345678", "1234", "4234", "8234", "123456789abc")),
            "bot_" + "12345678901", ".".join(("10", "1", "2", "3")),
            ".".join(("172", "16", "2", "3")), ".".join(("192", "168", "2", "3")),
            json.dumps(mac).replace("/", r"\u002f"),
        ]

    def _cli(self, *args: str) -> tuple[dict, int]:
        from rsi_evolution import legacy_cli_compat as compat

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = compat.main(list(args) + ["--json", "--full"])
        payload = json.loads(stdout.getvalue())
        self.assertTrue(PrivacyGuard().audit_payload(payload).ok, "CLI output must pass RG-01")
        return payload, rc

    def test_live_cli_outputs_pass_rg01(self) -> None:
        from rsi_evolution import legacy_cli_compat as compat

        # Use the platform temp directory, including Darwin's resolved private temp root.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            if sys.platform == "darwin":
                self.assertEqual(root.resolve().parts[1:4], ("private", "var", "folders"))
            uptake, rc = self._cli("uptake-check", "--target-dir", str(root))
            self.assertEqual(rc, 0)
            self.assertIn("target_dir", uptake)
            receipt, rc = self._cli("record-m1-receipt", "--skill", "demo", "--status", "done", "--handoff-root", str(root))
            self.assertEqual(rc, 0)
            self.assertTrue(receipt["receipt_path"])
            snippets = " | ".join(self._pii_samples())
            findings = [{"id": "synthetic", "title": "Verify output privacy", "category": "contract_breach",
                         "repro_cmd": [sys.executable, "-c", "import sys; print(sys.argv[1]); print(sys.argv[1], file=sys.stderr); sys.exit(1)", snippets]}]
            verified, rc = self._cli("verify-findings", "--findings-json", json.dumps(findings), "--cwd", str(root))
            self.assertEqual(rc, 0)
            self.assertTrue(verified["results"][0]["reproduced"])
            db = root / "falcon.sqlite"
            db.write_bytes(b"not a database")
            with patch.object(compat.FalconJevCollector, "collect", side_effect=ValueError(snippets)):
                health, rc = self._cli("falcon-health", "--db", str(db))
            self.assertEqual(rc, 1)
            self.assertFalse(health["ok"])
            self.assertFalse(health["available"])

    def test_recursive_scrubbing_covers_keys_proposals_receipts_and_errors(self) -> None:
        from rsi_evolution import legacy_cli_compat as compat

        guard = PrivacyGuard()
        samples = self._pii_samples()
        raw = {value: {"value": value} for value in samples}
        allowed = "demo@example.com demo@example.org demo@example.net"
        raw["allowed"] = allowed
        scrubbed = compat._scrub_rg01_payload(raw)
        self.assertTrue(guard.audit_payload(scrubbed).ok)
        self.assertEqual(scrubbed["allowed"], allowed)
        mixed = compat._scrub_rg01_payload(samples[8] + " " + allowed)
        self.assertIn(allowed, mixed)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proposals = root / "proposals.jsonl"
            proposals.write_text(json.dumps(raw) + "\n", encoding="utf-8")
            receipt_dir = root / "receipt"
            receipt_dir.mkdir()
            (receipt_dir / "m1-receipt.json").write_text(json.dumps(raw), encoding="utf-8")
            reports = [compat.roi(proposals_path=proposals, skills_root=root), compat.rollup(handoff_root=root)]
            db = root / "warehouse.sqlite"
            db.touch()
            state = root / "state.json"
            state.write_text("invalid", encoding="utf-8")
            with patch.object(compat.RSIWarehouse, "open_readonly", side_effect=ValueError(samples[8])):
                reports.append(compat.collect_skill_retro_snapshot(warehouse_db=db, state_path=state, skills_root=root))
            for report in reports:
                self.assertTrue(guard.audit_payload(report).ok)
                self.assertTrue(guard.audit_payload(json.loads(compat.render_json_payload(report))).ok)

    def test_falcon_non_ok_watermark_fails_cli(self) -> None:
        from rsi_evolution import legacy_cli_compat as compat

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "falcon.sqlite"
            db.touch()
            for status in ("permission_denied", "missing"):
                with self.subTest(status=status), patch.object(compat.FalconJevCollector, "collect", return_value=SimpleNamespace(
                    watermark=SimpleNamespace(collection_status=status), jev_observations=(),
                )):
                    payload, rc = self._cli("falcon-health", "--db", str(db))
                self.assertEqual((payload["ok"], payload["available"], payload["status"], rc), (False, False, status, 1))

    def test_fresh_instinct_import_with_empty_terms_preserves_cjk_email_context(self) -> None:
        script = """
import importlib
from pathlib import Path
import sys
from unittest.mock import patch
root = Path(sys.argv[1])
contract = str(root / 'skills/skill-contract/scripts')
sys.path.insert(0, contract)
import skill_runtime
import skill_runtime.fs_guard
sys.path.insert(0, str(root / 'skills/skill-retro/scripts'))
sys.path.remove(contract)
assert 'contract_core.core_common' not in sys.modules
pool = importlib.import_module('retro_core.instinct_pool')
email = 'alice@' + 'gmail.com'
raw = '拍板：联系' + email + '执行 `skill_retro.py probe`'
expected = '拍板：联系<redacted_email>执行 `skill_retro.py probe`'
assert pool.scrub_zero_pii_text(raw, compiled_terms=[]) == expected
assert contract in sys.path
from contract_core import core_common
with patch.object(core_common, 'load_private_relation_terms', side_effect=AssertionError('unexpected disk read')):
    assert pool.scrub_zero_pii_text(raw, compiled_terms=[]) == expected
    assert pool.scrub_zero_pii_text('demo@example.com', compiled_terms=[]) == 'demo@example.com'
"""
        completed = subprocess.run([sys.executable, "-B", "-c", script, str(REPO_ROOT)], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, "fresh import / span replacement regression: " + completed.stderr)

    def test_story_none_paths_and_standalone_fs_write_on_linux(self) -> None:
        script = """
import os
from pathlib import Path
import stat
import sys
from unittest.mock import patch
root, target = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / 'skills/retro-loop/scripts'))
import retro_story_engine as story
from skill_runtime import fs_guard
assert story._is_safe_local_file(None) is False
assert story._safe_read_text(None) == ''
real_chmod = os.chmod
def linux_chmod(path, mode, **kwargs):
    assert 'follow_symlinks' not in kwargs
    return real_chmod(path, mode, **kwargs)
with patch.object(fs_guard, 'AtomicFlockFileStoreAdapter', None), patch.object(os, 'supports_follow_symlinks', set()), patch.object(os, 'chmod', side_effect=linux_chmod):
    fs_guard.atomic_write_json(target, {'ok': True})
assert stat.S_IMODE(os.lstat(target).st_mode) == 0o600
"""
        with tempfile.TemporaryDirectory() as td:
            completed = subprocess.run([sys.executable, "-B", "-c", script, str(REPO_ROOT), str(Path(td) / "state.json")], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, "None / Linux fallback regression: " + completed.stderr)


class TestRSIHomeCleanup(unittest.TestCase):
    def _run(self, home: Path, *flags: str) -> dict:
        completed = subprocess.run(
            [sys.executable, str(CLEANUP_SCRIPT), "--home-dir", str(home), "--json", *flags],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(completed.stdout)

    def test_dry_run_apply_protection_symlink_boundary_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            legacy_state = home / ".local" / "state" / "skill-retro"
            legacy_cache = home / ".cache" / "skill-retro"
            canonical = home / ".local" / "state" / "rsi-v2"
            legacy_state.mkdir(parents=True)
            legacy_cache.mkdir(parents=True)
            (canonical / "cutover").mkdir(parents=True)
            (canonical / "warehouse.sqlite").write_text("canonical\n", encoding="utf-8")
            (canonical / "rollback.json").write_text("protected\n", encoding="utf-8")
            (canonical / "cutover" / "snapshot.json").write_text("protected\n", encoding="utf-8")
            (legacy_state / "legacy-old.lock").write_text("legacy\n", encoding="utf-8")
            (legacy_state / "retired.deprecated.json").write_text("legacy\n", encoding="utf-8")
            (legacy_cache / "skill-retro-probe.tmp").write_text("legacy\n", encoding="utf-8")
            for name in (
                "candidate-instincts.jsonl",
                "freshness-watermarks.json",
                "archived-deadwood.jsonl",
                "harvester-watermark.json",
            ):
                (legacy_state / name).write_text("active\n", encoding="utf-8")
                (legacy_state / f"{name}.lock").write_text("active lock\n", encoding="utf-8")
            unrelated = home / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep.lock").write_text("keep\n", encoding="utf-8")
            outside = Path(td) / "outside.lock"
            outside.write_text("keep\n", encoding="utf-8")
            escaping_link = legacy_cache / "escape.lock"
            escaping_link.symlink_to(outside)

            dry_run = self._run(home, "--dry-run")
            self.assertTrue(dry_run["ok"])
            self.assertEqual(dry_run["mode"], "dry-run")
            self.assertEqual(dry_run["removed_count"], 0)
            self.assertGreaterEqual(len(dry_run["planned_removals"]), 3)
            self.assertTrue((legacy_state / "legacy-old.lock").exists())
            self.assertTrue((legacy_state / "candidate-instincts.jsonl").exists())
            self.assertTrue((legacy_state / "freshness-watermarks.json").exists())
            self.assertTrue((legacy_state / "archived-deadwood.jsonl").exists())
            self.assertTrue((legacy_state / "harvester-watermark.json").exists())
            self.assertTrue((canonical / "warehouse.sqlite").exists())
            self.assertTrue(escaping_link.is_symlink())

            applied = self._run(home, "--apply")
            self.assertTrue(applied["ok"])
            self.assertEqual(applied["removed_count"], 3)
            self.assertFalse((legacy_state / "legacy-old.lock").exists())
            self.assertFalse((legacy_state / "retired.deprecated.json").exists())
            self.assertFalse((legacy_cache / "skill-retro-probe.tmp").exists())
            for name in (
                "candidate-instincts.jsonl",
                "freshness-watermarks.json",
                "archived-deadwood.jsonl",
                "harvester-watermark.json",
            ):
                self.assertTrue((legacy_state / name).exists())
                self.assertTrue((legacy_state / f"{name}.lock").exists())
            self.assertTrue((canonical / "warehouse.sqlite").exists())
            self.assertTrue((canonical / "rollback.json").exists())
            self.assertTrue((canonical / "cutover" / "snapshot.json").exists())
            self.assertTrue((unrelated / "keep.lock").exists())
            self.assertTrue(escaping_link.is_symlink())
            self.assertTrue(outside.exists())
            self.assertNotIn(str(home), json.dumps(applied))

            second = self._run(home, "--apply")
            self.assertTrue(second["ok"])
            self.assertEqual(second["planned_removals"], [])
            self.assertEqual(second["removed_count"], 0)

    def test_symlinked_ancestor_is_rejected_without_touching_external_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            outside = root / "outside"
            home.mkdir()
            outside.mkdir()
            external = outside / "legacy-old.lock"
            external.write_text("must survive\n", encoding="utf-8")
            (home / ".local").symlink_to(outside, target_is_directory=True)

            completed = subprocess.run(
                [sys.executable, str(CLEANUP_SCRIPT), "--home-dir", str(home), "--json", "--apply"],
                check=False,
                capture_output=True,
                text=True,
            )
            result = json.loads(completed.stdout)
            self.assertEqual(completed.returncode, 2)
            self.assertFalse(result["ok"])
            self.assertEqual(result["planned_removals"], [])
            self.assertTrue(external.exists())
            self.assertNotIn(str(outside), json.dumps(result))

    def test_cleanup_stdout_passes_zero_pii_audit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            (home / ".cache" / "skill-retro").mkdir(parents=True)
            legacy = home / ".cache" / "skill-retro"
            uuid = "-".join(("12345678", "1234", "4234", "8234", "123456789abc"))
            (legacy / ("skill-retro-diagnostic-" + uuid + ".json")).write_text("x\n", encoding="utf-8")
            email_name = "report-alice@" + "corp.com" + ".tmp"
            (legacy / email_name).symlink_to(home / "missing")
            (legacy / ("skill-retro-diagnostic-" + email_name)).write_text("x\n", encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, str(CLEANUP_SCRIPT), "--home-dir", str(home), "--json"],
                check=True,
                capture_output=True,
                text=True,
            )
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["planned_removals"])
            self.assertTrue(payload["skipped_protected"])
            self.assertTrue(PrivacyGuard().audit_payload(payload).ok)
            self.assertNotIn(str(home), completed.stdout)


if __name__ == "__main__":
    unittest.main()
