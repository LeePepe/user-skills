"""W2-B scorer funnel and local Open-Factory benchmark contracts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from rsi_control.evidence_models import EvidenceBundle, ScorerResult
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.spec_validator import SpecValidator
from rsi_eval.benchmark_runner import GitCleanWorktreeBenchmarkRunner
from rsi_eval.eval_engine import RSIEvalEngine
from rsi_eval.models import BenchmarkVerdict
from rsi_eval.open_factory_profile import (
    OpenFactoryLocalProfile,
    OpenFactoryProfileError,
    parse_scorer_markdown,
)
from rsi_eval.scorer_port import DeterministicRuleJudgeAdapter, LLMJudgeAdapter, ScorerRunner


ROOT = Path(__file__).resolve().parents[3]
_TRACE = b'{"event":"tool_call","status":"ok"}\n'
_TRACE_SHA = hashlib.sha256(_TRACE).hexdigest()


def _pointer() -> dict:
    return {
        "kind": "raw_pointer",
        "refId": "ptr-smoke",
        "sourceGenerationId": "gen-smoke",
        "contentSha256": _TRACE_SHA,
        "pointerUri": "rsi-source://dev-smoke/gen-smoke/trace.jsonl",
        "byteStart": 0,
        "byteEnd": len(_TRACE),
    }


def _draft() -> dict:
    ptr = _pointer()
    return {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-smoke",
        "evalKind": "skill_edit_review",
        "deviceId": "dev-smoke",
        "privacyTier": "public",
        "scopeId": "global_public",
        "sourceObservationIds": ["obs-smoke"],
        "dossier": {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": "dossier-smoke",
            "sessionKey": {
                "deviceId": "dev-smoke",
                "agentHost": "pi",
                "externalSessionId": "session-smoke",
            },
            "privacyTier": "public",
            "scopeId": "global_public",
            "userIntent": "Check a bounded code structure change",
            "toolSummary": {"totalCalls": 1, "errorCalls": 0},
            "skillExposures": [{"skillSlug": "code-structure", "exposureCount": 1}],
            "rawPointers": [ptr],
            "zeroPiiVerified": False,
        },
        "userIntent": "Check a bounded code structure change",
        "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skillVersions": [],
        "artifacts": {
            "diff": "diff --git a/file b/file\n+bounded change\n",
            "verifyOutput": "OK",
            "rawPointers": [ptr],
        },
        "zeroPiiVerified": False,
        "scorable": False,
        "missingArtifacts": [],
        "assembledAtUtcMs": 1_760_000_000_000,
    }


def _bundle():
    resolver = InMemoryEvidenceResolver()
    resolver.register(
        "ptr-smoke",
        _TRACE,
        device_id="dev-smoke",
        privacy_tier="public",
        scope_id="global_public",
    )
    return PrivacyGuard().promote_draft(_draft(), evidence_resolver=resolver)


def _scorer_spec() -> dict:
    return {
        "name": "inline-scorer",
        "scopeMode": "task",
        "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
        "passingScore": 0.8,
        "x-rules": [{"kind": "minLength", "field": "diff", "value": 1}],
    }


class StubFastJudge:
    """Clean intra-wave L1.5 stub; never imports the W2-A implementation."""

    tier = "L1.5"

    def __init__(self, *, escalate: bool = False) -> None:
        self.escalate = escalate
        self.calls = 0

    def supports(self, scorer_spec) -> bool:
        return True

    def evaluate(self, bundle, scorer_spec) -> ScorerResult:
        self.calls += 1
        label = "grey_zone" if self.escalate else "pass"
        return ScorerResult(
            scorer_slug="stub-fast",
            verdict="scored",
            score=0.5 if self.escalate else 1.0,
            passing_score=float(scorer_spec["passingScore"]),
            passed=not self.escalate,
            label=label,
            evaluated_at_utc_ms=1,
            rationale="Grey zone requires escalation." if self.escalate else "High-confidence pass.",
        )


class NeverJudge(StubFastJudge):
    def evaluate(self, bundle, scorer_spec):
        raise AssertionError("RG-02 judge must not run for incomplete evidence")


class TestScorersAndBenchmarks(unittest.TestCase):
    def test_declarative_specs_and_tuning_validate(self) -> None:
        profile = OpenFactoryLocalProfile()
        for scorer in ("code-structure", "owner-taste"):
            metadata = parse_scorer_markdown(ROOT / "scorers" / scorer / "scorer.md")
            self.assertTrue(profile.validate_scorer(metadata).ok)
            self.assertFalse(metadata["x-blocking"])
        tuning = json.loads((ROOT / "rsi" / "config" / "tuning.json").read_text())
        self.assertTrue(SpecValidator().validate_document(tuning, "rsi-tuning-config.schema.json").ok)

    def test_profile_rejects_unknown_runner_uppercase_and_short_ref(self) -> None:
        profile = OpenFactoryLocalProfile()
        scorer = parse_scorer_markdown(ROOT / "scorers" / "code-structure" / "scorer.md")
        with self.assertRaises(OpenFactoryProfileError):
            profile.validate_scorer(dict(scorer, runner="cloud-shell"))
        task = json.loads((ROOT / "benchmarks" / "rsi-smoke" / "tasks" / "smoke-task.json").read_text())
        for bad_ref in ("github:o/r@ABCDEFAB", "github:o/r@" + "A" * 40, "github:o/r@main"):
            with self.subTest(bad_ref=bad_ref):
                invalid = dict(task, startingRepoRefs=[bad_ref])
                with self.assertRaises(OpenFactoryProfileError):
                    profile.validate_task_and_repo_refs(invalid)

    def test_scorer_markdown_requires_rubric_and_rejects_local_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            scorer_md = Path(tmp) / "scorer.md"
            frontmatter = json.dumps({
                "name": "rubric-scorer",
                "scopeMode": "task",
                "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
                "passingScore": 0.5,
            })
            scorer_md.write_text(f"---\n{frontmatter}\n---\n\n", encoding="utf-8")
            with self.assertRaises(OpenFactoryProfileError):
                parse_scorer_markdown(scorer_md)
            rubric = "# Review rubric\n\nRequire grounded evidence.\n"
            scorer_md.write_text(f"---\n{frontmatter}\n---\n{rubric}", encoding="utf-8")
            metadata = parse_scorer_markdown(scorer_md)
            self.assertEqual(metadata["prompt"], rubric.strip())
            self.assertEqual(metadata["x-rubricBody"], rubric.strip())

        profile = OpenFactoryLocalProfile()
        valid = parse_scorer_markdown(ROOT / "scorers" / "code-structure" / "scorer.md")
        for field in ("secrets", "mcpServers"):
            with self.subTest(field=field), self.assertRaises(OpenFactoryProfileError):
                profile.validate_scorer(dict(valid, **{field: {"token": "value"}}))

    def test_l2_rejects_empty_and_ungrounded_citations(self) -> None:
        spec = {
            "name": "citation-scorer",
            "scopeMode": "task",
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.8,
        }
        bundle = _bundle()
        for citations in ([''], ['hallucinated-ref']):
            with self.subTest(citations=citations):
                judge = LLMJudgeAdapter(lambda _bundle, _spec, values=citations: {
                    "score": 1.0,
                    "label": "pass",
                    "citations": values,
                })
                self.assertEqual(judge.evaluate(bundle, spec).verdict, "error")
        grounded = LLMJudgeAdapter(lambda _bundle, _spec: {
            "score": 1.0,
            "label": "pass",
            "citations": ["ptr-smoke", "diff", bundle.bundle_id],
        })
        self.assertEqual(grounded.evaluate(bundle, spec).verdict, "scored")

    def test_l1_failure_and_error_are_strict_short_circuits(self) -> None:
        spec = {
            "name": "strict-l1",
            "scopeMode": "task",
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.8,
            "x-requiresL2": True,
            "x-riskLevel": "high",
        }

        class FixedJudge:
            def __init__(self, tier: str, verdict: str, passed) -> None:
                self.tier = tier
                self.verdict = verdict
                self.passed = passed
                self.calls = 0

            def supports(self, scorer_spec) -> bool:
                return True

            def evaluate(self, bundle, scorer_spec) -> ScorerResult:
                self.calls += 1
                return ScorerResult(
                    scorer_slug="fixed",
                    verdict=self.verdict,
                    score=0.0 if self.passed is False else None,
                    passing_score=0.8,
                    passed=self.passed,
                    label="fail" if self.passed is False else None,
                    evaluated_at_utc_ms=1,
                    rationale="deterministic result",
                )

        l15 = FixedJudge("L1.5", "scored", True)
        l2 = FixedJudge("L2", "scored", True)
        failed_l1 = FixedJudge("L1", "scored", False)
        failed = ScorerRunner((failed_l1, l15, l2)).run(_bundle(), (spec,))
        self.assertEqual(failed.scorer_results[0].passed, False)
        self.assertEqual((l15.calls, l2.calls), (0, 0))

        l15_error_case = FixedJudge("L1.5", "scored", True)
        l2_error_case = FixedJudge("L2", "scored", True)
        error_l1 = FixedJudge("L1", "error", None)
        errored = ScorerRunner((error_l1, l15_error_case, l2_error_case)).run(_bundle(), (spec,))
        self.assertEqual(errored.scorer_results[0].verdict, "error")
        self.assertEqual((l15_error_case.calls, l2_error_case.calls), (0, 0))

    def test_evidence_bundle_subclass_is_repromoted(self) -> None:
        base = _bundle()

        class EvidenceBundleSubclass(EvidenceBundle):
            pass

        subclass = object.__new__(EvidenceBundleSubclass)
        for field in base.__dataclass_fields__:
            object.__setattr__(subclass, field, getattr(base, field))

        class TrackingGuard(PrivacyGuard):
            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            def promote_draft(self, draft, **kwargs):
                self.calls += 1
                self.asserted_type = type(draft)
                return base

        guard = TrackingGuard()
        report = ScorerRunner(
            (DeterministicRuleJudgeAdapter(),), privacy_guard=guard
        ).run(subclass, ({
            "name": "subclass-check",
            "scopeMode": "task",
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.5,
            "x-rules": [{"kind": "minLength", "field": "diff", "value": 1}],
        },))
        self.assertEqual(report.aggregate_status, "pass")
        self.assertEqual(guard.calls, 1)
        self.assertIs(guard.asserted_type, EvidenceBundleSubclass)

    def test_scoring_funnel_escalates_only_grey_zone_and_never_on_incomplete(self) -> None:
        spec = {
            "name": "test-scorer",
            "scopeMode": "task",
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.8,
            "x-rules": [{"kind": "minLength", "field": "diff", "value": 1}],
        }
        calls = []

        def llm(bundle, scorer_spec):
            calls.append(True)
            return {"label": "pass", "score": 1.0, "passed": True, "citations": ["ptr-smoke"]}

        fast = StubFastJudge(escalate=True)
        report = ScorerRunner(
            (DeterministicRuleJudgeAdapter(), fast, LLMJudgeAdapter(llm))
        ).run(_bundle(), (spec,))
        self.assertEqual(report.aggregate_status, "pass")
        self.assertEqual(len(calls), 1)

        incomplete = PrivacyGuard().promote_draft(_draft())
        never = NeverJudge()
        incomplete_report = ScorerRunner((DeterministicRuleJudgeAdapter(), never)).run(incomplete, (spec,))
        self.assertEqual(incomplete_report.aggregate_status, "incomplete_evidence")
        self.assertEqual(never.calls, 0)

    def test_benchmark_dry_run_is_zero_write_and_real_run_stays_clean(self) -> None:
        suite = json.loads((ROOT / "benchmarks" / "rsi-smoke" / "suite.json").read_text())
        task = json.loads((ROOT / "benchmarks" / "rsi-smoke" / "tasks" / "smoke-task.json").read_text())
        head_sha = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            text=True,
        ).strip()
        live_task = dict(task)
        live_task["startingRepoRefs"] = [
            f"{entry.split('@', 1)[0]}@{head_sha}" for entry in task["startingRepoRefs"]
        ]
        runner = GitCleanWorktreeBenchmarkRunner()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "worktree"
            verdict = runner.run(task, suite, repo_root=ROOT, target_dir=target, dry_run=True)
            self.assertFalse(target.exists())
            self.assertIsInstance(verdict, BenchmarkVerdict)
            self.assertEqual(verdict.status, "pass")
            real = runner.run(live_task, suite, repo_root=ROOT, target_dir=target, dry_run=False)
            self.assertEqual(real.status, "pass")
            self.assertFalse(target.exists())

    def test_eval_engine_accepts_valid_inline_and_named_scorers(self) -> None:
        spec = _scorer_spec()
        self.assertTrue(SpecValidator().validate_document(spec, "scorer.schema.json").ok)
        engine = RSIEvalEngine()
        bundle = _bundle()
        inline = engine.run_l2_scorers(bundle, scorer_specs=(spec,))
        self.assertEqual(inline.aggregate_status, "pass")
        named = engine.run_l2_scorers(
            bundle, scorer_ids=("code-structure",), scorers_root=ROOT / "scorers"
        )
        self.assertEqual(named.aggregate_status, "pass")

    def test_eval_engine_rejects_every_disallowed_inline_spec_before_running(self) -> None:
        runner = Mock(spec=ScorerRunner)
        engine = RSIEvalEngine(scorer_runner=runner)
        bundle = _bundle()
        valid = _scorer_spec()
        overrides = (
            {"secrets": {"fixture-key": "fixture-value"}},
            {"mcpServers": {"fixture-server": {"command": "false"}}},
            {"runner": "cloud-shell"},
        )
        for override in overrides:
            with self.subTest(field=next(iter(override))), self.assertRaises(OpenFactoryProfileError):
                engine.run_l2_scorers(bundle, scorer_specs=(valid, dict(valid, **override)))
        runner.run.assert_not_called()

    def test_eval_engine_rejects_invalid_scorer_ids_before_reading(self) -> None:
        runner = Mock(spec=ScorerRunner)
        engine = RSIEvalEngine(scorer_runner=runner)
        bundle = _bundle()
        invalid_ids = (
            "../outside", "a/b", "a\\b", "..", "", "has space", " leading",
            "trailing\n", "Uppercase", "under_score", "-leading", "trailing-", "a--b",
        )
        with tempfile.TemporaryDirectory() as tmp, patch(
            "rsi_eval.eval_engine.parse_scorer_markdown",
            side_effect=AssertionError("Invalid scorer paths must not be read"),
        ) as parse:
            for scorer_id in invalid_ids:
                with self.subTest(scorer_id=scorer_id), self.assertRaises(OpenFactoryProfileError):
                    engine.run_l2_scorers(bundle, scorer_ids=(scorer_id,), scorers_root=tmp)
            parse.assert_not_called()
        runner.run.assert_not_called()

    def test_eval_engine_rejects_scorer_symlinks_outside_root_before_reading(self) -> None:
        runner = Mock(spec=ScorerRunner)
        engine = RSIEvalEngine(scorer_runner=runner)
        bundle = _bundle()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "scorers"
            root.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "scorer.md").write_text("Outside scorer must not be read", encoding="utf-8")
            (root / "linked-directory").symlink_to(outside, target_is_directory=True)
            linked_file = root / "linked-file"
            linked_file.mkdir()
            (linked_file / "scorer.md").symlink_to(outside / "scorer.md")
            with patch(
                "rsi_eval.eval_engine.parse_scorer_markdown",
                side_effect=AssertionError("Escaped scorer paths must not be read"),
            ) as parse:
                for scorer_id in ("linked-directory", "linked-file"):
                    with self.subTest(scorer_id=scorer_id), self.assertRaises(OpenFactoryProfileError):
                        engine.run_l2_scorers(bundle, scorer_ids=(scorer_id,), scorers_root=root)
                parse.assert_not_called()
        runner.run.assert_not_called()

    def test_eval_engine_runs_tier1_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: test-skill\ndescription: Test skill\n---\n# Contract\n",
                encoding="utf-8",
            )
            cases = root / "cases.json"
            cases.write_text(json.dumps({"active_cases": [{"id": "case-1", "cmd": "true"}]}), encoding="utf-8")
            verdict = RSIEvalEngine().run_tier1_contract(skill, cases)
            self.assertEqual(verdict.status, "pass")


if __name__ == "__main__":
    unittest.main()
