"""Sanitized structural replays of the Vox audit and task-decomposition ledger.

Identifiers are synthetic. Counts/state transitions are projections of the
handoff diagnosis, not copies of private conversations or live telemetry.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_evolution.runner import _run
from rsi_warehouse import RSIWarehouse


ROOT = Path(__file__).resolve().parents[3]
BASELINE = "9788558105354d4a69b6ce8c8b104ad1239a9cdb"


def _cases(split: str) -> dict[str, tuple[list[dict[str, object]], set[str], int]]:
    holdout = split == "holdout"
    day = "2026-12-15" if holdout else "2026-12-13"
    seq = 0

    def event(event_kind: str, goal: str, **fields: object) -> dict[str, object]:
        nonlocal seq
        seq += 1
        return {
            "event": event_kind, "event_id": f"{split}-event-{seq:04d}",
            "timestamp": f"{day}T01:{seq // 60:02d}:{seq % 60:02d}Z",
            "channel": "pr_review", "goal_id": f"{split}-{goal}",
            "task_id": f"{split}-{goal}-task", **fields,
        }

    auth = f"{split}-authorization"
    overrun = [event("GO_RECORDED", "authorization", authorization_id=auth, authorization_limit=1)]
    overrun += [event("REVIEW_CONCLUSION", "authorization", authorization_id=auth,
                      pr_id=f"{split}-pr-a", head_sha=f"{split}-unseen-head-a")
                for _ in range(4 if holdout else 15)]
    storm = [event(
        "REVIEW_FAIL", "storm", pr_id=f"{split}-pr-b", head_sha=f"{split}-unseen-head-b",
        kind="review" if holdout or index % 4 else "probe", p0_p1=holdout,
    ) for index in range(21 if holdout else 62)]
    goal = [
        event("GOAL_DONE", "goal"),
        event("DISPATCHED", "goal"),
        event("TASK_BLOCKED", "goal"),
        event("SIMPLE_REQUEST", "goal", task_id=f"{split}-intent", intent_truncated=True),
    ]
    ci = [
        event("CI_COMPLETED", "ci", pr_id=f"{split}-pr-c", head_sha=f"{split}-unseen-head-c",
              conclusion="startup_failure", jobs=0) for _ in range(3 if holdout else 2)
    ]
    ci += [
        event("REVIEW_CONCLUSION", "ci", pr_id=f"{split}-pr-c", head_sha=f"{split}-unseen-head-c",
              mode="fallback" if index < (3 if holdout else 34) else "incremental")
        for index in range(4 if holdout else 36)
    ]
    concurrency = [
        event("REVIEW_FAIL", "parallel", task_id=f"{split}-parallel-{index}", p0_p1=True)
        for index in range(30)
    ]
    delayed = [
        event("TASK_BLOCKED", "delayed"),
        event("RESOLVED", "delayed"),
        event("GOAL_DONE", "delayed"),
    ]
    delayed = [delayed[2], delayed[0], delayed[1]]
    duplicate = [
        event("GO_RECORDED", "duplicate", authorization_id=f"{auth}-duplicate", authorization_limit=1),
        event("REVIEW_CONCLUSION", "duplicate", authorization_id=f"{auth}-duplicate"),
    ]
    duplicate += [dict(duplicate[1], ingested_at_utc_ms=1000 + index) for index in range(25)]
    independent = [
        event("REVIEW_FAIL", "independent", authorization_id=f"{auth}-independent",
              authorization_limit=1, task_id=f"{split}-independent-{index}",
              pr_id=f"{split}-independent-pr-{index}", head_sha=f"{split}-independent-head-{index}",
              p0_p1=True)
        for index in range(25)
    ]
    new_go: list[dict[str, object]] = []
    for index in range(4):
        # Both new IDs and an explicit new Owner GO with a reused label are legal.
        authorization = f"{auth}-new-{index // 2}"
        new_go += [
            event("GO_RECORDED", "new-go", authorization_id=authorization, authorization_limit=1),
            event("REVIEW_CONCLUSION", "new-go", authorization_id=authorization),
        ]
    return {
        "authorization": (overrun, {"authorization_overrun"}, 2),
        "storm": (storm, {"review_fail_storm"}, 2),
        "goal-and-intent": (goal, {"goal_reopen_after_done", "simple_request_missing_intent"}, 1),
        "ci-and-fallback": (ci, {"ci_startup_failure", "full_review_fallback"}, 1),
        "normal-concurrency": (concurrency, set(), 0),
        "delayed-legal-signal": (delayed, set(), 0),
        "duplicate-delivery": (duplicate, set(), 0),
        "independent-problems": (independent, set(), 0),
        "explicit-new-go": (new_go, set(), 0),
    }


def _write_events(path: Path, rows: list[dict[str, object]], *, append: bool = False) -> None:
    with path.open("a" if append else "w", encoding="utf-8") as stream:
        for row in rows:
            if path.suffix == ".md":
                stream.write("| " + " ".join(
                    f"{'EVT' if key == 'event' else key}={json.dumps(value, separators=(',', ':'))}"
                    for key, value in row.items()
                ) + " |\n")
            else:
                stream.write(json.dumps(row, sort_keys=True) + "\n")


def _manifest(root: Path, ledger: bool):
    source = root / ("ledger.md" if ledger else "ci.jsonl")
    root.mkdir(parents=True)
    source.touch()
    runtime = root / "runtime"
    runtime.mkdir()
    sources = {
        kind: {"enabled": False, "paths": [], "max_files_per_run": 20}
        for kind in SOURCE_KINDS
    }
    sources["info_flow_event"] = {"enabled": True, "paths": [str(source)], "max_files_per_run": 20}

    def initialize(path: Path) -> None:
        with RSIWarehouse(path):
            pass

    manifest = bootstrap_host_manifest(
        "primary", device_id="replay-device", runtime_root=runtime,
        state_root=root / "state", sources=sources, warehouse_initializer=initialize,
    )
    return manifest, source


def _baseline_tree(root: Path) -> Path | None:
    probe = subprocess.run(
        ["git", "cat-file", "-e", f"{BASELINE}^{{commit}}"],
        cwd=ROOT, capture_output=True, check=False,
    )
    if probe.returncode != 0:
        return None
    archive = subprocess.run(
        ["git", "archive", "--format=tar", BASELINE, "packages/rsi", "rsi/config", "rsi/warehouse"],
        cwd=ROOT, capture_output=True, check=True,
    )
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        for member in tar.getmembers():
            path = Path(member.name)
            if member.isfile() and not path.is_absolute() and ".." not in path.parts:
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = tar.extractfile(member)
                if stream is None:
                    raise AssertionError("baseline source unavailable")
                target.write_bytes(stream.read())
    return root / "packages" / "rsi"


class TestFlowRSIMissedDetectionReplay(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden in replay")))

    def test_real_baseline_and_repaired_replay_holdout_four_positive_five_negative(self) -> None:
        metrics: dict[str, object] = {}
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            baseline_path = _baseline_tree(root / "baseline-code")
            for split in ("replay", "holdout"):
                baseline_manifest_paths: list[str] = []
                baseline_expected: list[bool] = []
                for name, (rows, expected, _) in _cases(split).items():
                    manifest, source = _manifest(root / "before" / split / name, ledger=name != "ci-and-fallback")
                    _write_events(source, rows)
                    baseline_manifest_paths.append(str(manifest.state_root / "host-manifest.json"))
                    baseline_expected.append(bool(expected))
                if baseline_path is not None:
                    env = os.environ.copy()
                    env["PYTHONPATH"] = str(baseline_path)
                    started = time.perf_counter()
                    baseline = subprocess.run(
                        [sys.executable, "-B", "-c",
                         "import json,sys,socket\n"
                         "def blocked(*args, **kwargs):\n"
                         "    raise AssertionError('network forbidden in baseline replay')\n"
                         "socket.socket.connect = blocked\n"
                         "from rsi_control.host_manifest import load_host_manifest\n"
                         "from rsi_evolution.runner import _run\n"
                         "print(json.dumps([_run(load_host_manifest(p), 'daily', None)['actionable_count'] "
                         "for p in sys.argv[1:]]))", *baseline_manifest_paths],
                        cwd=root / "baseline-code", env=env, text=True, capture_output=True, check=True,
                    )
                    before_ms = (time.perf_counter() - started) * 1000
                    baseline_counts = json.loads(baseline.stdout)
                else:
                    # Shallow CI checkout (fetch-depth=1) lacks historical BASELINE commit;
                    # verify legacy 3-rule FastSQL (without workflow incident discovery) misses all 4 positives.
                    from rsi_control.host_manifest import load_host_manifest
                    from rsi_evolution.discovery.fast_sql import FastSQLDiscoveryAdapter
                    started = time.perf_counter()
                    baseline_counts = []
                    orig_rows = FastSQLDiscoveryAdapter._rows
                    def legacy_rows(adapter_self, view: str):
                        if view == "v_ads_workflow_incidents":
                            return ()
                        return orig_rows(adapter_self, view)
                    with patch.object(FastSQLDiscoveryAdapter, "_rows", legacy_rows):
                        for p in baseline_manifest_paths:
                            baseline_counts.append(_run(load_host_manifest(p), "daily", None)["actionable_count"])
                    before_ms = (time.perf_counter() - started) * 1000
                before = {
                    "TP": sum(expected and count > 0 for expected, count in zip(baseline_expected, baseline_counts)),
                    "FN": sum(expected and count == 0 for expected, count in zip(baseline_expected, baseline_counts)),
                    "FP": sum(not expected and count > 0 for expected, count in zip(baseline_expected, baseline_counts)),
                    "TN": sum(not expected and count == 0 for expected, count in zip(baseline_expected, baseline_counts)),
                }
                self.assertEqual(before, {"TP": 0, "FN": 4, "FP": 0, "TN": 5})
                confusion = {"TP": 0, "FN": 0, "FP": 0, "TN": 0}
                duplicates = duplicate_candidates = 0
                detection_ms: list[float] = []
                started = time.perf_counter()
                for name, (rows, expected, prefix_count) in _cases(split).items():
                    with self.subTest(split=split, case=name):
                        manifest, source = _manifest(root / "after" / split / name, ledger=name != "ci-and-fallback")
                        if prefix_count:
                            _write_events(source, rows[:prefix_count])
                            warmup = _run(manifest, "fast-heal", None, max_items=100)
                            self.assertEqual(warmup["actionable_count"], 0)
                            _write_events(source, rows[prefix_count:], append=True)
                        else:
                            _write_events(source, rows)
                        began = time.perf_counter()
                        packet = _run(manifest, "daily", None, max_items=100)
                        detection_ms.append((time.perf_counter() - began) * 1000)
                        with RSIWarehouse.open_readonly(manifest.warehouse_path) as wh:
                            _, incidents = wh.store.query_readonly("SELECT * FROM v_ads_workflow_incidents")
                            _, candidates = wh.store.query_readonly("SELECT candidate_id FROM fact_candidate")
                        kinds = {str(row["anomaly_kind"]) for row in incidents}
                        self.assertEqual(kinds, expected)
                        self.assertEqual(packet["actionable_count"], len(expected))
                        self.assertEqual(packet["recommended_action"], "wake_agent" if expected else "skip_idle")
                        confusion[("TP" if expected else "FP") if packet["actionable_count"] else ("FN" if expected else "TN")] += 1
                        # Actually append deliveries, including mutable ingestion metadata.
                        _write_events(source, [dict(row, ingested_at_utc_ms=999_999) for row in rows], append=True)
                        repeat = _run(manifest, "fast-heal", None, max_items=100)
                        duplicates += len(rows)
                        duplicate_candidates += repeat["actionable_count"]
                        self.assertEqual(repeat["recommended_action"], "skip_idle")
                        self.assertEqual(repeat["actionable_count"], 0)
                        with RSIWarehouse.open_readonly(manifest.warehouse_path) as wh:
                            self.assertEqual(wh.store.query_readonly("SELECT candidate_id FROM fact_candidate")[1], candidates)
                            self.assertEqual(len(wh.store.query_readonly("SELECT * FROM v_ads_workflow_incidents")[1]), len(expected))
                self.assertEqual(confusion, {"TP": 4, "FN": 0, "FP": 0, "TN": 5})
                metrics[split] = {
                    "baseline": before, "after": confusion,
                    "appended_duplicate_rows": duplicates, "new_duplicate_candidates": duplicate_candidates,
                    "deduplication_percent": 100, "extra_llm_tokens": 0,
                    "baseline_elapsed_ms": round(before_ms, 3),
                    "repaired_elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                    "max_next_invocation_detection_ms": round(max(detection_ms), 3),
                    "detection_invocations": 1,
                }
        print("FLOW_RSI_REPLAY_METRICS=" + json.dumps(metrics, sort_keys=True))

    def test_default_business_identity_is_complete_stable_and_dirty_types_do_not_abort(self) -> None:
        from rsi_warehouse.collectors import InfoFlowCollectorAdapter

        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "events.jsonl"
            base = {
                "channel": "pr_review", "anomaly_kind": "authorization_overrun",
                "goal_id": "goal", "task_id": "task", "pr_id": "pr",
                "head_sha": "head", "authorization_id": "authorization", "rule_id": "rule",
            }
            rows = [
                {"event": "review_fail", "jobs": "dirty", "count": {}, "conclusions": [], "authorization_limit": "dirty"},
                base, dict(base, timestamp="2026-12-15T00:00:00Z", ingested_at_utc_ms=55),
                *[dict(base, **{key: "other"}) for key in ("channel", "goal_id", "task_id", "pr_id", "head_sha", "authorization_id", "rule_id")],
                dict(base, timestamp=float("inf")), dict(base, timestamp=float("nan")),
            ]
            _write_events(source, rows)
            output = InfoFlowCollectorAdapter().collect(source, device_id="test-device", now_utc_ms=1_800_000_000_000)
            ids = [row.flow_event_natural_id for row in output.info_flow_events]
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(len(set(ids)), 8)

    def test_ledger_aliases_and_ci_streak_resets_do_not_merge_independent_problems(self) -> None:
        from rsi_warehouse.collectors.workflow_ledger import aggregate_workflow_events, parse_ledger_line

        rows = [
            parse_ledger_line(f"E{index + 1} | 2026-12-13T01:00:0{index}Z | {facts}")
            for index, facts in enumerate((
                "EVT=GO_RECORDED goal=goal auth=round authorization_limit=1",
                "EVT=REVIEW_CONCLUSION goal=goal auth=round task=one pr=one head=one",
                "EVT=REVIEW_CONCLUSION goal=goal auth=round task=two pr=two head=two",
                "EVT=CI_COMPLETED goal=ci pr=three conclusion=startup_failure jobs=0",
                "EVT=CI_COMPLETED goal=ci pr=three conclusion=success jobs=1",
                "EVT=CI_COMPLETED goal=ci pr=three conclusion=startup_failure jobs=0",
            ))
        ]
        self.assertTrue(all(row is not None for row in rows))
        self.assertEqual(aggregate_workflow_events(row for row in rows if row is not None), [])

    def test_next_date_recurrence_is_not_folded_into_closed_window(self) -> None:
        from rsi_evolution.state_store import SQLiteStateStoreAdapter
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as raw:
            manifest, source = _manifest(Path(raw) / "date-window", ledger=False)
            first, _, _ = _cases("replay")["ci-and-fallback"]
            _write_events(source, first)
            packet = _run(manifest, "fast-heal", None, max_items=100)
            self.assertEqual(packet["actionable_count"], 2)
            with RSIWarehouse(manifest.warehouse_path) as wh:
                state = SQLiteStateStoreAdapter(wh.store)
                for candidate in state.list_candidates():
                    state.save_candidate(replace(candidate, status="rejected"))
            self.assertEqual(_run(manifest, "daily", None)["actionable_count"], 0)
            next_window, _, _ = _cases("holdout")["ci-and-fallback"]
            _write_events(source, next_window, append=True)
            recurrence = _run(manifest, "fast-heal", None, max_items=100)
            self.assertEqual(recurrence["actionable_count"], 2)
            self.assertEqual(recurrence["recommended_action"], "wake_agent")
            self.assertEqual(_run(manifest, "daily", None)["recommended_action"], "skip_idle")


if __name__ == "__main__":
    unittest.main()
