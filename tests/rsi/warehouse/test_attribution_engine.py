from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from rsi_warehouse import RSIWarehouse, WarehouseStore
from rsi_warehouse.cli import build_smoke_fixture_batch
from rsi_warehouse.collectors.base import (
    SkillExposureRecord,
    ToolEventRecord,
    classify_exposure_evidence,
    encode_tool_call_natural_id,
    finalize_session_artifacts,
    extract_structured_skill_invocation,
)
from rsi_warehouse.collectors.copilot_cli import CopilotCLICollectorAdapter


def _sha(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def _exposure(
    natural_id: str,
    slug: str,
    *,
    evidence_kind: str,
    occurred_at: int = 1_000,
    path: str | None = None,
) -> SkillExposureRecord:
    return SkillExposureRecord(
        device_id="device",
        agent_host="copilot_cli",
        external_session_id="session",
        exposure_natural_id=natural_id,
        skill_slug=slug,
        privacy_tier="work",
        scope_id="repo",
        version_resolution_status="unknown_historical",
        rule_id=None,
        exposure_kind="script" if path and "/scripts/" in path else "skill_md",
        artifact_rel_path=path,
        occurred_at_utc_ms=occurred_at,
        ingested_at_utc_ms=occurred_at,
        event_date_cst="2026-04-01",
        post_exposure_errors=0,
        edit_churn_lines=0,
        exposure_tokens=0,
        byte_offset_start=0,
        byte_offset_end=32,
        excerpt_sha256=_sha(natural_id),
        exposure_evidence_kind=evidence_kind,
    )


def _tool(
    natural_id: str,
    *,
    occurred_at: int,
    is_error: int = 1,
    category: str | None = None,
    phase: str | None = None,
    scope: str | None = "root",
    parent: str | None = None,
    target: str | None = None,
    tool: str = "bash",
    exit_code: int | None = 1,
) -> ToolEventRecord:
    return ToolEventRecord(
        device_id="device",
        agent_host="copilot_cli",
        external_session_id="session",
        tool_call_natural_id=natural_id,
        occurred_at_utc_ms=occurred_at,
        ingested_at_utc_ms=occurred_at,
        event_date_cst="2026-04-01",
        tool_name=tool,
        command_category="execute" if tool == "bash" else "other",
        is_error=is_error,
        is_retry_loop=0,
        exit_code=exit_code,
        duration_ms=None,
        byte_offset_start=0,
        byte_offset_end=32,
        excerpt_sha256=_sha(natural_id),
        lifecycle_phase=phase,
        execution_scope=scope,
        parent_call_id=parent,
        target_artifact=target,
        failure_category=category,
    )


class TestAttributionEngine(unittest.TestCase):
    def test_v2_attribution_migration_is_additive_and_preserves_legacy_rows(self) -> None:
        with WarehouseStore(":memory:", auto_initialize=False) as store:
            store._conn.executescript(
                """
                CREATE TABLE fact_tool_event (tool_event_sk INTEGER PRIMARY KEY);
                CREATE TABLE fact_skill_exposure (
                    skill_exposure_sk INTEGER PRIMARY KEY,
                    post_exposure_errors INTEGER NOT NULL
                );
                CREATE TABLE dws_skill_daily (
                    event_date_cst TEXT PRIMARY KEY,
                    error_count INTEGER NOT NULL
                );
                INSERT INTO fact_skill_exposure VALUES (1, 7);
                INSERT INTO dws_skill_daily VALUES ('2026-04-01', 5);
                PRAGMA user_version = 2;
                """
            )
            store._migrate_attribution_columns()
            exposure = store._conn.execute(
                "SELECT post_exposure_errors, exposure_evidence_kind, attributable_error_count "
                "FROM fact_skill_exposure WHERE skill_exposure_sk = 1"
            ).fetchone()
            daily = store._conn.execute(
                "SELECT error_count, verified_execution_count FROM dws_skill_daily"
            ).fetchone()
            self.assertEqual(tuple(exposure), (7, "text_mention", 0))
            self.assertEqual(tuple(daily), (5, 0))
            self.assertEqual(store._conn.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_copilot_structured_invocation_and_script_failure_replay(self) -> None:
        t0 = 1_765_000_000_000
        rows = [
            {
                "type": "skill.invoked",
                "timestamp_utc_ms": t0,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "mention-session",
                    "name": "codebase-design",
                    "description": "Review skills/skill-contract/scripts/skill_contract.py eval",
                },
            }
        ]
        for idx in range(64):
            category = (
                "MaximumSubAgentDepth"
                if idx < 7
                else (None if idx < 14 else ("path_resolution" if idx < 19 else "runtime_error"))
            )
            rows.append(
                {
                    "type": "tool.execution_complete",
                    "timestamp_utc_ms": t0 + 43_200_000 + idx,
                    "privacy_tier": "work",
                    "scope_id": "repo",
                    "data": {
                        "sessionId": "mention-session",
                        "toolName": "task" if idx < 7 else ("subagent" if idx < 14 else "bash"),
                        "toolCallId": f"failure-{idx}",
                        "success": False,
                        "exitCode": 1,
                        "failureCategory": category,
                    },
                }
            )
        rows.append(
            {
                "type": "tool.execution_complete",
                "timestamp_utc_ms": t0 + 50_000_000,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "script-session",
                    "toolName": "bash",
                    "toolCallId": "verified-script-failure",
                    "arguments": {
                        "command": "python skills/skill-contract/scripts/skill_contract.py eval"
                    },
                    "success": False,
                    "exitCode": 2,
                },
            }
        )
        with tempfile.TemporaryDirectory() as workdir:
            trace = Path(workdir) / "trace.jsonl"
            trace.write_text(
                "\n".join(json.dumps(row) for row in rows) + "\n",
                encoding="utf-8",
            )
            output = CopilotCLICollectorAdapter().collect(
                trace,
                device_id="device",
                now_utc_ms=t0 + 60_000_000,
            )

        mentioned = {
            (item.external_session_id, item.skill_slug): item
            for item in output.skill_exposures
        }
        self.assertEqual(
            mentioned[("mention-session", "codebase-design")].exposure_evidence_kind,
            "skill_invocation",
        )
        self.assertEqual(
            mentioned[("mention-session", "skill-contract")].exposure_evidence_kind,
            "text_mention",
        )
        self.assertEqual(mentioned[("mention-session", "skill-contract")].attributable_error_count, 0)
        depth_failures = [
            event for event in output.tool_events
            if event.attribution_relation == "dispatch_runtime_anomaly"
        ]
        self.assertEqual(len(depth_failures), 14)
        self.assertTrue(all(event.attributed_skill_slug is None for event in depth_failures))
        script_exposure = mentioned[("script-session", "skill-contract")]
        self.assertEqual(script_exposure.exposure_evidence_kind, "script_execution")
        self.assertEqual(script_exposure.attributable_error_count, 1)

    def test_text_mention_and_twelve_hour_dispatch_failures_are_not_skill_failures(self) -> None:
        # A skill.invoked event mentions a script path in its description. The 64
        # later errors are session-correlated only; 14 are dispatch anomalies.
        exposures = [
            _exposure("invoked", "codebase-design", evidence_kind="skill_invocation"),
            _exposure(
                "mentioned",
                "skill-contract",
                evidence_kind="text_mention",
                path="skills/skill-contract/scripts/skill_contract.py",
            ),
        ]
        events = [
            *(
                _tool(f"depth-{idx}", occurred_at=43_201_000, category="dispatch_limit", tool="subagent")
                for idx in range(14)
            ),
            *(
                _tool(f"path-{idx}", occurred_at=43_202_000, category="path_resolution")
                for idx in range(5)
            ),
            *(
                _tool(f"other-{idx}", occurred_at=43_203_000, category="runtime_error")
                for idx in range(45)
            ),
        ]
        _, finalized_events, finalized_exposures = finalize_session_artifacts(
            sessions=[], tool_events=events, skill_exposures=exposures
        )

        by_slug = {item.skill_slug: item for item in finalized_exposures}
        self.assertEqual(by_slug["skill-contract"].exposure_evidence_kind, "text_mention")
        self.assertEqual(by_slug["skill-contract"].attributable_error_count, 0)
        self.assertEqual(by_slug["skill-contract"].unconfirmed_error_count, 0)
        self.assertEqual(by_slug["skill-contract"].post_exposure_errors, 0)
        self.assertEqual(by_slug["codebase-design"].attributable_error_count, 0)
        self.assertEqual(by_slug["codebase-design"].unconfirmed_error_count, 50)
        anomalies = [event for event in finalized_events if event.attribution_relation == "dispatch_runtime_anomaly"]
        self.assertEqual(len(anomalies), 14)
        self.assertTrue(all(event.attributed_skill_slug is None for event in anomalies))
        pending = [
            event for event in finalized_events
            if event.attribution_relation == "session_correlated_unconfirmed"
        ]
        self.assertEqual(len(pending), 50)
        self.assertTrue(all(event.attributed_skill_slug is None for event in pending))

    def test_verified_script_execution_has_one_owner_and_path_text_does_not(self) -> None:
        exposures = [
            _exposure(
                "script",
                "skill-contract",
                evidence_kind="script_execution",
                path="skills/skill-contract/scripts/skill_contract.py",
            ),
            _exposure("other", "codebase-design", evidence_kind="skill_invocation", occurred_at=900),
            _exposure(
                "mention",
                "unrelated-skill",
                evidence_kind="text_mention",
                path="skills/unrelated-skill/scripts/check.py",
            ),
        ]
        events = [
            _tool(
                "script-call",
                occurred_at=1_100,
                category="execution_failure",
                target="skills/skill-contract/scripts/skill_contract.py",
                tool="bash",
            )
        ]
        _, finalized_events, finalized_exposures = finalize_session_artifacts(
            sessions=[], tool_events=events, skill_exposures=exposures
        )

        self.assertEqual(finalized_events[0].attribution_relation, "direct_execution")
        self.assertEqual(finalized_events[0].attributed_skill_slug, "skill-contract")
        self.assertEqual(
            {item.skill_slug: item.attributable_error_count for item in finalized_exposures},
            {"skill-contract": 1, "codebase-design": 0, "unrelated-skill": 0},
        )

    def test_lifecycle_merge_preserves_scope_parent_retries_and_deduplicates_delivery(self) -> None:
        call_start = _tool("call-1", occurred_at=1_000, is_error=0, phase="start")
        call_end = _tool("call-1", occurred_at=2_000, phase="end", category="execution_failure")
        events = [
            call_end,
            call_start,
            call_start,
            _tool("call-1", occurred_at=2_100, phase="end", scope="child", parent="parent"),
            _tool("parallel-a", occurred_at=1_000, is_error=0, phase="start"),
            _tool("parallel-b", occurred_at=1_100, is_error=0, phase="start"),
            _tool("parallel-b", occurred_at=1_300, phase="end", category="execution_failure"),
            _tool("parallel-a", occurred_at=1_400, is_error=0, phase="end", exit_code=0),
            _tool("partial-scope", occurred_at=1_500, is_error=0, phase="start", scope=None),
            _tool("partial-scope", occurred_at=1_600, phase="end", scope="root"),
            _tool("retry-2", occurred_at=3_000, phase="end"),
            _tool("missing-a", occurred_at=4_000, phase="end", scope=None),
            _tool("missing-b", occurred_at=4_000, phase="end", scope=None),
        ]
        _, finalized_events, _ = finalize_session_artifacts(
            sessions=[], tool_events=events, skill_exposures=[]
        )
        by_id = {}
        for event in finalized_events:
            by_id.setdefault(event.tool_call_natural_id, []).append(event)

        self.assertEqual(len(by_id["call-1"]), 2)
        self.assertEqual(len(by_id["retry-2"]), 1)
        self.assertEqual(len(by_id["missing-a"]), 1)
        self.assertEqual(len(by_id["missing-b"]), 1)
        self.assertEqual(len(by_id["parallel-a"]), 1)
        self.assertEqual(len(by_id["parallel-b"]), 1)
        self.assertEqual(len(by_id["partial-scope"]), 1)
        self.assertEqual(by_id["parallel-a"][0].occurred_at_utc_ms, 1_000)
        self.assertEqual(by_id["parallel-b"][0].occurred_at_utc_ms, 1_100)
        self.assertEqual(by_id["parallel-b"][0].is_error, 1)
        self.assertEqual(by_id["parallel-a"][0].is_error, 0)
        self.assertEqual(by_id["partial-scope"][0].execution_scope, "root")
        root_call = next(event for event in by_id["call-1"] if event.execution_scope == "root")
        self.assertEqual(root_call.occurred_at_utc_ms, 1_000)
        self.assertEqual(root_call.is_error, 1)

    def test_parent_child_failure_is_owned_by_only_the_explicit_parent_skill(self) -> None:
        scope = ("work", "repo:one")
        exposure = _exposure(
            "parent-skill-run",
            "workflow-skill",
            evidence_kind="script_execution",
            occurred_at=500,
            path="skills/workflow-skill/scripts/run.py",
        )
        parent = _tool(
            encode_tool_call_natural_id("parent:call", scope),
            occurred_at=1_000,
            is_error=0,
            target="skills/workflow-skill/scripts/run.py",
            exit_code=0,
        )
        child = _tool(
            encode_tool_call_natural_id("child-call", scope),
            occurred_at=1_500,
            category="runtime_error",
            tool="subagent",
            parent="parent:call",
            target=None,
        )
        for parent_id, parent_session, expected in (
            (parent.tool_call_natural_id, "session", True),
            (encode_tool_call_natural_id("parent:call", scope, is_generated=True), "session", False),
            (encode_tool_call_natural_id("parent:call", scope, cross_scope_line=1), "session", False),
            (encode_tool_call_natural_id("parent:call", ("work", "repo:other")), "session", False),
            (parent.tool_call_natural_id, "other-session", False),
        ):
            with self.subTest(parent_id=parent_id, parent_session=parent_session):
                _, events, exposures = finalize_session_artifacts(
                    sessions=[],
                    tool_events=[replace(
                        parent, tool_call_natural_id=parent_id, external_session_id=parent_session
                    ), child],
                    skill_exposures=[exposure, replace(exposure, external_session_id="other-session")],
                )
                failed = next(event for event in events if event.is_error)
                self.assertEqual(
                    failed.attribution_relation,
                    "parent_child_task" if expected else "session_correlated_unconfirmed",
                )
                self.assertEqual(sum(item.attributable_error_count for item in exposures), int(expected))

    def test_collector_ingests_child_failure_linked_by_raw_call_id(self) -> None:
        t0 = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as workdir, RSIWarehouse(":memory:") as warehouse:
            source = Path(workdir) / "copilot.jsonl"
            rows = [
                {"toolCallId": "parent:call", "toolName": "bash", "success": True, "exitCode": 0,
                 "arguments": {"command": "python skills/workflow-skill/scripts/run.py"}},
                {"toolCallId": "child-call", "parentToolCallId": "parent:call", "toolName": "subagent",
                 "success": False, "exitCode": 1, "error": {"type": "runtime_error"}},
            ]
            source.write_text("".join(json.dumps({
                "type": "tool.execution_complete", "timestamp_utc_ms": t0 + idx,
                "privacy_tier": "work", "scope_id": "repo:one",
                "data": {"sessionId": "collector-session", **row},
            }) + "\n" for idx, row in enumerate(rows)), encoding="utf-8")
            warehouse.ingest(CopilotCLICollectorAdapter().collect(
                source, device_id="device", now_utc_ms=t0 + 1_000,
            ))
            _, failed = warehouse.store.query_readonly("""
                SELECT attribution_relation, attributed_skill_slug FROM fact_tool_event WHERE is_error
            """)
            self.assertEqual(failed, [{
                "attribution_relation": "parent_child_task", "attributed_skill_slug": "workflow-skill",
            }])
            _, exposures = warehouse.store.query_readonly(
                "SELECT exposure_evidence_kind, attributable_error_count FROM fact_skill_exposure"
            )
            self.assertEqual(exposures, [{
                "exposure_evidence_kind": "script_execution", "attributable_error_count": 1,
            }])

    def test_dws_separates_verified_executions_failed_calls_mentions_and_error_events(self) -> None:
        batch = build_smoke_fixture_batch()
        exposure = batch["skill_exposures"][0]
        exposure.update(
            exposure_evidence_kind="skill_invocation",
            attributable_error_count=1,
            unconfirmed_error_count=2,
            attribution_status="verified",
            attribution_version="v1",
        )
        mention = copy.deepcopy(exposure)
        mention.update(
            exposure_natural_id="exp-text-mention",
            exposure_kind="script",
            exposure_evidence_kind="text_mention",
            attributable_error_count=0,
            unconfirmed_error_count=0,
            attribution_status="unverified",
        )
        doc_read = copy.deepcopy(exposure)
        doc_read.update(
            exposure_natural_id="exp-doc-read",
            exposure_kind="reference",
            exposure_evidence_kind="doc_read",
            attributable_error_count=0,
            unconfirmed_error_count=0,
            attribution_status="unverified",
        )
        batch["skill_exposures"].extend([mention, doc_read])
        batch["tool_events"][1]["is_error"] = 1
        batch["tool_events"][1].update(
            parent_call_id="parent-call",
            execution_scope="skill:smoke-skill",
            target_artifact="skills/smoke-skill/scripts/run.py",
            failure_category="execution_failure",
            attribution_relation="direct_execution",
            attributed_skill_slug="smoke-skill",
            attribution_reason="explicit script execution failure",
            attribution_version="v1",
        )
        with RSIWarehouse(":memory:") as warehouse:
            warehouse.ingest(batch)
            _, rows = warehouse.store.query_readonly(
                "SELECT verified_execution_count, failed_execution_count, text_mention_count, "
                "doc_read_count, unconfirmed_error_count, error_count "
                "FROM dws_skill_daily"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["verified_execution_count"], 1)
            self.assertEqual(rows[0]["failed_execution_count"], 1)
            self.assertEqual(rows[0]["text_mention_count"], 1)
            self.assertEqual(rows[0]["doc_read_count"], 1)
            self.assertEqual(rows[0]["unconfirmed_error_count"], 2)
            self.assertEqual(rows[0]["error_count"], 3)
            _, tool_rows = warehouse.store.query_readonly(
                "SELECT parent_call_id, execution_scope, target_artifact, failure_category, "
                "attribution_relation, attributed_skill_slug, attribution_reason, attribution_version "
                "FROM fact_tool_event WHERE tool_call_natural_id = 'call-2'"
            )
            self.assertEqual(tool_rows[0]["attribution_relation"], "direct_execution")
            self.assertEqual(tool_rows[0]["attributed_skill_slug"], "smoke-skill")
            self.assertEqual(tool_rows[0]["parent_call_id"], "parent-call")
            self.assertEqual(
                warehouse.store._conn.execute("PRAGMA user_version").fetchone()[0],
                2,
            )

    def test_multiple_tool_errors_from_one_execution_count_as_one_failed_execution(self) -> None:
        batch = build_smoke_fixture_batch()
        exposure = batch["skill_exposures"][0]
        exposure.update(
            exposure_evidence_kind="skill_invocation",
            attribution_status="verified",
            attributable_error_count=2,
            attribution_version="v1",
        )
        with RSIWarehouse(":memory:") as warehouse:
            warehouse.ingest(batch)
            _, rows = warehouse.store.query_readonly(
                "SELECT verified_execution_count, failed_execution_count, error_count "
                "FROM dws_skill_daily"
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verified_execution_count"], 1)
        self.assertEqual(rows[0]["failed_execution_count"], 1)
        self.assertEqual(rows[0]["error_count"], 2)

    def test_structured_evidence_does_not_promote_descriptive_paths(self) -> None:
        invocation = {
            "type": "skill.invoked",
            "data": {
                "name": "codebase-design",
                "description": "Review skills/skill-contract/scripts/skill_contract.py eval",
            },
        }
        self.assertEqual(extract_structured_skill_invocation(invocation), "codebase-design")
        self.assertEqual(
            classify_exposure_evidence(
                invocation,
                skill_slug="skill-contract",
                artifact_rel_path="scripts/skill_contract.py",
            ),
            "text_mention",
        )
        self.assertEqual(
            classify_exposure_evidence(
                invocation,
                skill_slug="codebase-design",
                artifact_rel_path="SKILL.md",
            ),
            "skill_invocation",
        )
        self.assertEqual(
            classify_exposure_evidence(
                {
                    "type": "tool.execution_complete",
                    "data": {
                        "toolName": "read",
                        "arguments": {"file_path": "skills/codebase-design/SKILL.md"},
                    },
                },
                skill_slug="codebase-design",
                artifact_rel_path="SKILL.md",
            ),
            "doc_read",
        )
        self.assertEqual(
            classify_exposure_evidence(
                {
                    "type": "tool.execution_complete",
                    "data": {
                        "toolName": "bash",
                        "arguments": {"command": "python skills/skill-contract/scripts/skill_contract.py eval"},
                        "exitCode": 1,
                    },
                },
                skill_slug="skill-contract",
                artifact_rel_path="scripts/skill_contract.py",
            ),
            "script_execution",
        )
        for invocation in (
            {"type": "tool.execution_complete", "data": {
                "toolName": "skill", "arguments": {"skill": "codebase-design"}
            }},
            {"type": "function_call", "name": "Skill", "arguments": {"name": "codebase-design"}},
        ):
            self.assertEqual(
                extract_structured_skill_invocation(invocation),
                "codebase-design",
            )
            self.assertEqual(
                classify_exposure_evidence(invocation, skill_slug="codebase-design"),
                "skill_invocation",
            )


if __name__ == "__main__":
    unittest.main()
