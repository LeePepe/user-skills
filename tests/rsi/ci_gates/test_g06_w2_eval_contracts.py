"""Wave 2 G-06 contracts owned by Track W2-A."""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

from rsi_control.privacy_guard import DraftPromotionError, PrivacyGuard as CanonicalPrivacyGuard
from rsi_eval.models import EvidenceArtifacts, EvidenceBundle
from rsi_eval.open_factory_profile import OpenFactoryLocalProfile, OpenFactoryProfileError
from rsi_eval.privacy_guard import PrivacyGuard as FacadePrivacyGuard
from rsi_eval.taste_classifier import JevTasteClassifier
from rsi_evolution.models import TrialPolicySnapshot

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_verify_runner():
    path = REPO_ROOT / "scripts" / "verify_runner.py"
    spec = importlib.util.spec_from_file_location("g06_verify_runner", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_g05_helpers():
    path = REPO_ROOT / "tests" / "rsi" / "ci_gates" / "test_g05_zero_pii_release_set.py"
    spec = importlib.util.spec_from_file_location("g06_zero_pii_helpers", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class GateG06Wave2EvalContracts(unittest.TestCase):
    def test_privacy_facade_has_no_duplicate_guard(self) -> None:
        self.assertIs(FacadePrivacyGuard, CanonicalPrivacyGuard)
        facade_path = REPO_ROOT / "packages" / "rsi" / "rsi_eval" / "privacy_guard.py"
        source = facade_path.read_text(encoding="utf-8")
        self.assertNotIn("def promote_draft", source)
        self.assertNotIn("audit_payload", source)

    def test_verify_runner_classifies_only_rsi_paths_to_independent_lane(self) -> None:
        runner = _load_verify_runner()
        mode, targets, _ = runner.classify_scope(
            [
                "packages/rsi/rsi_eval/models.py",
                "rsi/schemas/rsi-taste-rubric.schema.json",
                "tests/rsi/eval/test_tier1_contract.py",
            ],
            repo_root=REPO_ROOT,
        )
        self.assertEqual(mode, "rsi")
        self.assertEqual(targets, [])
        tier0, wave = runner.build_execution_plan(
            scope_mode=mode,
            target_skills=targets,
            jobs=4,
            repo_root=REPO_ROOT,
        )
        task_ids = {task.task_id for task in wave}
        self.assertEqual(task_ids, {"rsi-fast-tests", "rsi-fast-phase1", "rsi-fast-cli-smoke"})
        self.assertFalse(any("skill-retro" in task.task_id or "team-lead" in task.task_id for task in wave))
        self.assertTrue(all(task.task_id.startswith("rsi-") for task in wave))
        self.assertEqual([task.task_id for task in tier0], ["git-diff-check", "git-diff-cached-check", "skill-contract-audit"])

        mixed_mode, _, _ = runner.classify_scope(
            ["packages/rsi/rsi_eval/models.py", "skills/skill-retro/SKILL.md"],
            repo_root=REPO_ROOT,
        )
        self.assertEqual(mixed_mode, "all")

    def test_open_factory_profile_fails_closed_and_fingerprints_pinned_repo_refs(self) -> None:
        profile = OpenFactoryLocalProfile()
        valid_scorer = {
            "name": "g06-scorer",
            "scopeMode": "task",
            "labels": [
                {"value": "pass", "score": 1.0},
                {"value": "fail", "score": 0.0},
            ],
            "passingScore": 0.7,
            "runner": "local",
        }
        profile.validate_scorer(valid_scorer)
        invalid_scorers = (
            {**valid_scorer, "scopeMode": "workspace"},
            {**valid_scorer, "runner": "cloud"},
            {**valid_scorer, "workers": ["rogue"]},
            {**valid_scorer, "secrets": "token-name"},
            {**valid_scorer, "mcpServers": []},
        )
        for scorer in invalid_scorers:
            with self.subTest(keys=sorted(scorer)), self.assertRaises(OpenFactoryProfileError):
                profile.validate_scorer(scorer)

        sha_a = "a" * 40
        sha_b = "b" * 40
        task = {
            "title": "Pinned task",
            "prompt": "Run the checks",
            "successCriteria": "Checks pass",
            "startingRepoRefs": [
                f"github:org/repo-b@{sha_b}",
                f"github:org/repo-a@{sha_a}",
            ],
        }
        refs, fingerprint = profile.validate_task_and_repo_refs(task)
        expected = hashlib.sha256(
            f"github:org/repo-a@{sha_a}\ngithub:org/repo-b@{sha_b}".encode("utf-8")
        ).hexdigest()
        self.assertEqual(fingerprint, expected)
        self.assertEqual(tuple(ref.ref for ref in refs), (sha_a, sha_b))
        for invalid_ref in ("A" * 40, "abc123", "a" * 39):
            invalid = {**task, "startingRepoRefs": [f"github:org/repo-a@{invalid_ref}"]}
            with self.subTest(ref=invalid_ref), self.assertRaises(OpenFactoryProfileError):
                profile.validate_task_and_repo_refs(invalid)

    def test_evidence_draft_is_the_only_verified_bundle_mint_path(self) -> None:
        guard = CanonicalPrivacyGuard()
        with self.assertRaises(DraftPromotionError):
            guard.promote_draft({})

        draft = {
            "schemaVersion": "rsi-spec/v1",
            "draftId": "g06-draft",
            "evalKind": "candidate_admission",
            "deviceId": "dev-001",
            "privacyTier": "public",
            "scopeId": "global_public",
            "sourceObservationIds": ["obs-001"],
            "assembledAtUtcMs": 1,
            "zeroPiiVerified": False,
            "scorable": False,
        }
        bundle = guard.promote_draft(draft)
        self.assertIs(type(bundle), EvidenceBundle)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertFalse(bundle.scorable)
        self.assertTrue(bundle.missing_artifacts)

        with self.assertRaises(DraftPromotionError):
            guard.promote_draft({**draft, "zeroPiiVerified": True})
        with self.assertRaises(DraftPromotionError):
            guard.promote_draft({**draft, "scorable": True})
        with self.assertRaises(PermissionError):
            EvidenceBundle(
                bundle_id="bundle-direct-mint",
                eval_kind="candidate_admission",
                device_id="dev-001",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-001",),
                dossier=None,
                user_intent="Validate candidate admission",
                tool_events=(),
                skill_versions=(),
                artifacts=EvidenceArtifacts(),
                zero_pii_verified=True,
                evidence_complete=False,
                scorable=False,
                missing_artifacts=("dossier",),
                assembled_at_utc_ms=1,
            )

    def test_trial_policy_is_non_overridable_in_sql_and_snapshot(self) -> None:
        schema_sql = (REPO_ROOT / "rsi" / "warehouse" / "schema.sql").read_text(encoding="utf-8")
        self.assertIn("trg_fact_evolution_outcome_trial_lock_insert", schema_sql)
        self.assertIn("trg_fact_evolution_outcome_trial_lock_update", schema_sql)
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(schema_sql)
            conn.execute(
                "INSERT INTO ods_trial_policy "
                "(policy_id, trial_status, trial_period_days, auto_merge_enabled, updated_at_utc_ms) "
                "VALUES (1, 'active', 14, 0, 1)"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE ods_trial_policy SET auto_merge_enabled = 1 WHERE policy_id = 1")
        finally:
            conn.close()

        snapshot = TrialPolicySnapshot()
        self.assertTrue(snapshot.auto_merge_blocked_by_trial)
        self.assertEqual(snapshot.enforced_at_stage, "pre_merge")
        with self.assertRaises(ValueError):
            TrialPolicySnapshot(auto_merge_blocked_by_trial=False)

    def test_core_eval_cache_uses_full_stat_identity_fast_path(self) -> None:
        contract_scripts = REPO_ROOT / "skills" / "skill-contract" / "scripts"
        sys.path.insert(0, str(contract_scripts))
        try:
            from contract_core import core_eval_cache as cache
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            case_file = Path(tmp) / "eval-cases.json"
            case_file.write_text('{"active_cases":[]}', encoding="utf-8")
            cache._EVAL_CASE_HASH_CACHE.clear()
            original = Path.read_bytes
            first = cache.hash_eval_case_file_sha256(case_file)
            with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=original) as read:
                second = cache.hash_eval_case_file_sha256(case_file)
                self.assertEqual(first, second)
                read.assert_not_called()

            old_stat = case_file.stat()
            first_fingerprint = cache.eval_case_file_fingerprint(case_file)
            self.assertIsNotNone(first_fingerprint)
            self.assertEqual(len(first_fingerprint), 5)
            case_file.write_text('{"active_cases":[{}]}', encoding="utf-8")
            new_size = case_file.stat().st_size
            if new_size != old_stat.st_size:
                self.assertNotEqual(cache.hash_eval_case_file_sha256(case_file), first)
            else:
                os_time = old_stat.st_mtime_ns + 1_000_000
                import os

                os.utime(case_file, ns=(os_time, os_time))
                time.sleep(0.001)
                self.assertNotEqual(cache.hash_eval_case_file_sha256(case_file), first)

    def test_core_eval_cache_os_replace_inode_swap_invalidates_even_at_same_mtime_and_size(self) -> None:
        contract_scripts = REPO_ROOT / "skills" / "skill-contract" / "scripts"
        sys.path.insert(0, str(contract_scripts))
        try:
            from contract_core import core_eval_cache as cache
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "eval-cases.json"
            target.write_bytes(b'{"active":[] }')
            replacement = Path(tmp) / "replacement.json"
            replacement.write_bytes(b'{"active":[ ]}')
            original_stat = target.stat()
            os.utime(replacement, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            cache._EVAL_CASE_HASH_CACHE.clear()
            first = cache.hash_eval_case_file_sha256(target)
            self.assertEqual(replacement.stat().st_mtime_ns, original_stat.st_mtime_ns)
            self.assertEqual(replacement.stat().st_size, original_stat.st_size)
            replacement_inode = replacement.stat().st_ino
            os.replace(replacement, target)
            self.assertEqual(target.stat().st_ino, replacement_inode)
            self.assertNotEqual(target.stat().st_ino, original_stat.st_ino)
            self.assertNotEqual(cache.hash_eval_case_file_sha256(target), first)

    def test_zero_pii_audits_scorers_and_benchmarks(self) -> None:
        g05 = _load_g05_helpers()
        for target in ("scorers", "benchmarks"):
            self.assertIn(target, g05.SCAN_TARGETS)
        files = g05._iter_git_release_files(
            REPO_ROOT,
            targets=("scorers", "benchmarks"),
        )
        self.assertTrue(files)
        self.assertTrue(all(rel.startswith(("scorers/", "benchmarks/")) for rel, _ in files))
        self.assertEqual(
            g05.audit_release_set(REPO_ROOT, targets=("scorers", "benchmarks")),
            [],
        )

    def test_classifier_one_off_never_builds_rubric(self) -> None:
        from rsi_eval.jev_fast_judge import DeterministicJevClient

        classifier = JevTasteClassifier(
            client=DeterministicJevClient(
                {"label": "one_off_context", "confidence": 0.99, "margin": 0.8}
            )
        )
        result = classifier.classify("Only for this request.", "prose_spec")
        self.assertFalse(result.persistable_as_rubric)
        with self.assertRaises(PermissionError):
            classifier.build_rubric_document(
                result,
                rubric_id="one-request-only",
                display_name="One Request Only",
                principles=["Only apply to this request."],
            )


if __name__ == "__main__":
    unittest.main()
