from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
QUEUE_PATH = ROOT / "skills/team-lead/scripts/goal-queue.py"
RETRO_CLI = ROOT / "skills/skill-retro/scripts/skill_retro.py"
STORY_ENGINE_PATH = ROOT / "skills/retro-loop/scripts/retro_story_engine.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))
from retro_core import freshness as FRESHNESS
from retro_core import outcome_ledger as OUTCOME


def record() -> dict:
    return {
        "unit": "ring5", "node_id": "E9", "grain": "task", "scope": "cross_stage",
        "key": {"goal_id": "goal-test", "spec_sha": "abcdef0123456789abcdef0123456789abcdef01", "pr": "example.test/repo#1@abcdef0123456789abcdef0123456789abcdef01", "release": None, "cohort": None},
        "finding": {"kind": "rework", "claim": "Add a deterministic preflight gate", "evidence_refs": ["test://example.test/evidence"]},
        "attribution": {"trigger": "ring5", "contributing": ["ring4"], "detect_gap": "L2", "recover_gap": None, "best_intervention_point": "ring5/L2"},
        "verdict_source": "deterministic", "confidence": "corroborated",
        "intervention": {"kind": "hard_gate", "target_path": "skills/example.py"},
        "exposure": {"min_samples": 5, "samples": 0, "as_of": None},
        "coverage": {"status": "complete", "as_of": "2026-12-08T00:00:00Z", "reason": None},
        "state_reason": "Record observed evidence before intervention",
    }


class OutcomeLedgerTests(unittest.TestCase):
    def test_all_legal_transitions_and_sample_lock_are_append_only(self) -> None:
        legal = {
            "observed": ("confirmed", "inconclusive", "no_action"),
            "confirmed": ("intervened", "retired"),
            "intervened": ("awaiting_exposure",),
            "awaiting_exposure": ("verified", "reverted", "inconclusive"),
            "no_action": ("retired",), "verified": ("retired",),
            "reverted": ("retired",), "inconclusive": ("retired",), "retired": (),
        }
        for start_state, targets in legal.items():
            for target_state in targets:
                if start_state == "confirmed" and target_state == "retired":
                    continue
                with self.subTest(start=start_state, target=target_state), tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "outcomes.jsonl"
                    row = OUTCOME.append_outcome(record(), path)
                    if start_state != "observed":
                        seeded = json.loads(json.dumps(row))
                        seeded["state"] = start_state
                        seeded["exposure"].update(samples=5, as_of="2026-12-08T00:00:00Z")
                        seeded["coverage"]["status"] = "complete"
                        with path.open("a", encoding="utf-8") as handle:
                            handle.write(json.dumps(seeded) + "\n")
                    final = OUTCOME.advance_outcome(
                        row["outcome_id"], target_state, path=path,
                        state_reason="Tested allowed transition", owner=(target_state == "retired"),
                        samples=5 if target_state == "verified" else None,
                        exposure_as_of="2026-12-08T00:00:00Z" if target_state == "verified" else None,
                    )
                    self.assertEqual(final["state"], target_state)
                    rows = [json.loads(line) for line in path.read_text().splitlines()]
                    self.assertEqual(len(rows), 3 if start_state != "observed" else 2)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_every_illegal_transition_is_rejected(self) -> None:
        for start_state in OUTCOME.STATES:
            allowed = OUTCOME.TRANSITIONS[start_state]
            for target_state in set(OUTCOME.STATES) - allowed:
                with self.subTest(start=start_state, target=target_state), tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "outcomes.jsonl"
                    row = OUTCOME.append_outcome(record(), path)
                    seeded = json.loads(json.dumps(row))
                    seeded["state"] = start_state
                    seeded["exposure"].update(samples=6, as_of="2026-12-08T00:00:00Z")
                    seeded["coverage"]["status"] = "complete"
                    with path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(seeded) + "\n")
                    before = path.read_text(encoding="utf-8")
                    with self.assertRaises(ValueError):
                        OUTCOME.advance_outcome(
                            row["outcome_id"], target_state, path=path, state_reason="Reject illegal transition", owner=True,
                            samples=6, exposure_as_of="2026-12-08T00:00:00Z",
                        )
                    self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_zero_pii_rejects_nested_persisted_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.jsonl"
            unsafe = record()
            unsafe["key"]["goal_id"] = "owner@example.invalid"
            with self.assertRaisesRegex(ValueError, "restricted identifying data"):
                OUTCOME.append_outcome(unsafe, path)
            unsafe = record()
            unsafe["intervention"]["target_path"] = "/" + "Users" + "/owner/private.md"
            with self.assertRaisesRegex(ValueError, "restricted identifying data"):
                OUTCOME.append_outcome(unsafe, path)
            row = OUTCOME.append_outcome(record(), path)
            with self.assertRaisesRegex(ValueError, "restricted identifying data"):
                OUTCOME.advance_outcome(
                    row["outcome_id"], "confirmed", path=path,
                    state_reason="owner@example.invalid",
                )

    def test_illegal_transition_and_minimum_sample_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.jsonl"
            row = OUTCOME.append_outcome(record(), path)
            with self.assertRaisesRegex(ValueError, "illegal transition"):
                OUTCOME.advance_outcome(row["outcome_id"], "intervened", path=path, state_reason="Skip state")
            for state in ("confirmed", "intervened", "awaiting_exposure"):
                row = OUTCOME.advance_outcome(row["outcome_id"], state, path=path, state_reason="Advance")
            with self.assertRaisesRegex(ValueError, "sample lock"):
                OUTCOME.advance_outcome(row["outcome_id"], "verified", path=path, state_reason="Too few samples", exposure_as_of="2026-12-08T00:00:00Z", samples=4)
            with self.assertRaisesRegex(ValueError, "may only be raised"):
                OUTCOME.advance_outcome(row["outcome_id"], "reverted", path=path, state_reason="Lower lock", min_samples=4)

    def test_exposure_empty_has_skip_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.jsonl"
            script = [sys.executable, str(RETRO_CLI), "precheck-exposure", "--path", str(path)]
            result = subprocess.run(script, capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(json.loads(result.stdout)["reason"], "no_awaiting_exposure")


class JoinKeyTests(unittest.TestCase):
    def test_new_and_legacy_event_fields_parse_and_write(self) -> None:
        queue = load_module("hub_p0_goal_queue", QUEUE_PATH)
        old = "- 2026-12-08T00:00:00Z | EVT=READY | id=E1 | task=TK1 | ref=briefs/TK1.md"
        parsed = queue._parse_ledger_event_fields(old)
        self.assertEqual(parsed[0]["EVT"], "READY")
        self.assertNotIn("spec_sha", parsed[0])
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "handoff" / "goal"
            handoff.mkdir(parents=True)
            (handoff / "spec.md").write_text("# frozen\n", encoding="utf-8")
            queue._sync_ledger(handoff, [], [{"evt": "READY", "task": "TK1", "spec_sha": "abcdef0123456789abcdef0123456789abcdef01", "pr": "example.test/repo#17@abcdef0123456789abcdef0123456789abcdef01"}])
            ledger = (handoff / "ledger.md").read_text()
            expected_sha = "abcdef0123456789abcdef0123456789abcdef01"
            expected_pr = f"example.test/repo#17@{expected_sha}"
            self.assertIn(f"spec_sha={expected_sha}", ledger)
            self.assertIn(f"pr={expected_pr}", ledger)
            row = queue._parse_ledger_event_fields(ledger)[0]
            self.assertEqual(row["spec_sha"], expected_sha)
            self.assertEqual(row["pr"], expected_pr)
            queue._sync_ledger(handoff, [], [{"evt": "READY", "task": "TK2", "spec_sha": "", "pr": ""}])
            final = (handoff / "ledger.md").read_text().splitlines()[-1]
            self.assertNotIn("spec_sha=", final)
            self.assertNotIn("pr=", final)


class ProposalCoverageTests(unittest.TestCase):
    def test_missing_join_keys_yield_partial_without_zero_values(self) -> None:
        engine = load_module("hub_p0_retro_story", STORY_ENGINE_PATH)
        with tempfile.TemporaryDirectory() as tmp:
            result = engine.route_retro_candidate({"id": "candidate-test", "title": "Test", "detail": "Evidence", "goal_id": "goal-test"}, proposals_path=Path(tmp) / "proposals.jsonl")
            proposal = result["proposal"]
            for key in ("goal_id", "spec_sha", "pr", "release", "cohort"):
                self.assertIn(key, proposal)
                self.assertNotIn(proposal[key], (0, "0"))
            self.assertEqual(proposal["coverage"]["status"], "partial")


class FreshnessTests(unittest.TestCase):
    def test_stale_source_unavailable_and_cli_skip_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {}
            for name in FRESHNESS.DEFAULT_PATHS:
                source = root / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("fresh\n", encoding="utf-8")
                paths[name] = source
            now = datetime.now(timezone.utc)
            stale = root / "capability-radar"
            stale.write_text("old\n", encoding="utf-8")
            os.utime(stale, (now.timestamp() - 27 * 3600, now.timestamp() - 27 * 3600))
            paths["capability_radar"] = stale
            report = FRESHNESS.check_freshness(paths, now=now, outcome_path=root / "outcomes.jsonl")
            self.assertEqual(report["sources"]["capability_radar"]["status"], "unavailable")
            self.assertEqual(report["coverage"]["status"], "unavailable")
            self.assertIn("as_of", report)
            good = root / "good"
            good.mkdir()
            for source in paths:
                file = good / source
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("fresh\n", encoding="utf-8")
            cmd = [sys.executable, str(RETRO_CLI), "precheck-freshness", "--outcome-path", str(root / "none.jsonl")]
            for name in FRESHNESS.DEFAULT_PATHS:
                cmd.extend([f"--{name.replace('_', '-')}", str(good / name)])
            result = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 2, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["action"], "skip")
            self.assertIn("as_of", payload)
            self.assertEqual(payload["coverage"]["status"], "complete")


if __name__ == "__main__":
    unittest.main()
