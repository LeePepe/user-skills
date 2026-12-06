from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
ROUTER_PATH = ROOT / "skills/personal-m2-assistant/scripts/m2-router.py"
JEV_CLIENT_PATH = ROOT / "skills/team-lead/scripts/jev_client.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROUTER_PATH), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _large_sessions_fixture() -> str:
    payload = {
        "sessions": [
            {
                "session_id": f"m2-session-{idx}",
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "title": f"AIDash Worker {idx}",
                "status": "idle",
                "source": "herdr",
                "workspace_id": "w-aidash",
                "workspace_label": "AIDash",
                "pane_id": f"w-aidash:p{idx}",
                "cwd": "~/Development/AIDash",
                "notes": "x" * 800,
                "recent_session_context": {"events": ["evt"] * 40, "details": "y" * 600},
            }
            for idx in range(1, 25)
        ],
        "workspaces": [{"workspace_id": "w-aidash", "label": "AIDash", "summary": "z" * 600}],
    }
    return json.dumps(payload, ensure_ascii=False)


def _large_targets_fixture() -> str:
    return json.dumps(
        {
            "targets": [
                {
                    "topic_id": f"aidash-topic-{idx}",
                    "target_repo": "AIDash",
                    "sub_prompt": f"更新 AIDash 指标卡片与快照 SQL 第 {idx} 轮，保留验收与回归验证。",
                    "wave_order": 1,
                }
                for idx in range(1, 120)
            ]
        },
        ensure_ascii=False,
    )


class PersonalM2AssistantRetroLocksTests(unittest.TestCase):
    def test_positive_plan_and_apply_round_trip_stays_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            plan_path = root / "plan.json"
            apply_receipt = root / "apply-receipt.json"
            sessions_json = _large_sessions_fixture()

            plan_proc = _run(
                "--plan",
                "--message",
                "继续检查 AIDash 指标并补齐回执",
                "--sessions-json",
                sessions_json,
                "--targets-json",
                json.dumps({"targets": [{"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "检查指标"}]}),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--plan-out",
                str(plan_path),
                "--json",
            )
            self.assertEqual(plan_proc.returncode, 0, plan_proc.stderr)
            self.assertLessEqual(len(plan_proc.stdout.encode("utf-8")), 12_288)
            compact_plan = json.loads(plan_proc.stdout)
            self.assertIn("targets", compact_plan)
            self.assertTrue(plan_path.is_file())

            apply_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--apply-receipt-file",
                str(apply_receipt),
                "--json",
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)
            self.assertLessEqual(len(apply_proc.stdout.encode("utf-8")), 12_288)
            apply_payload = json.loads(apply_proc.stdout)
            self.assertTrue(apply_payload.get("ok"))
            self.assertTrue(apply_receipt.is_file())

            summary_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--summary",
                "--json",
            )
            self.assertEqual(summary_proc.returncode, 0, summary_proc.stderr)
            self.assertLessEqual(len(summary_proc.stdout.encode("utf-8")), 4_096)

            alias_proc = _run(
                "--plan",
                "--message",
                "先讨论一下方案，不改代码",
                "--dir",
                str(root / "handoff"),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--json",
            )
            self.assertEqual(alias_proc.returncode, 0, alias_proc.stderr)
            alias_proc_2 = _run(
                "--plan",
                "--message",
                "先讨论一下方案，不改代码",
                "--handoff-dir",
                str(root / "handoff"),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--json",
            )
            self.assertEqual(alias_proc_2.returncode, 0, alias_proc_2.stderr)

    def test_counter_cases_full_missing_approve_and_invalid_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            plan_path = root / "big-plan.json"
            large_plan = {
                "schema_version": 1,
                "plan_id": "m2p-large",
                "message": "bulk apply",
                "targets": json.loads(_large_targets_fixture())["targets"],
            }
            plan_path.write_text(json.dumps(large_plan, ensure_ascii=False, indent=2), encoding="utf-8")

            full_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--full",
                "--json",
            )
            self.assertEqual(full_proc.returncode, 0, full_proc.stderr)
            self.assertGreater(len(full_proc.stdout.encode("utf-8")), 12_288)

            deny_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--transport",
                "stdout",
                "--json",
            )
            self.assertNotEqual(deny_proc.returncode, 0)

            bad_budget = _run(
                "--plan",
                "--message",
                "test",
                "--no-herdr",
                "--no-dsh",
                "--json",
                "--max-bytes",
                "0",
            )
            self.assertEqual(bad_budget.returncode, 2)
            lines = [line for line in bad_budget.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(lines), 3)
            self.assertIn("skills/personal-m2-assistant/SKILL.md", bad_budget.stderr)

    def test_jev_client_single_option_choice_guard_skips_or_merges_without_http_400(self) -> None:
        jev_client = _load_module("jev_client_wave27", JEV_CLIENT_PATH)
        with patch.object(jev_client, "_unittest_active", return_value=False), patch.object(
            jev_client.urllib.request, "urlopen", side_effect=AssertionError("HTTP must be skipped")
        ):
            short = jev_client.jev_decide(
                {"msg": "empty sessions"},
                {
                    "matched_session_id": {
                        "type": "choice",
                        "instructions": "Choose session",
                        "criteria": {"NONE_NEW_SPACE": "NONE_NEW_SPACE"},
                    }
                },
            )
        self.assertIsNotNone(short)
        assert short is not None
        self.assertEqual(short["answers"]["matched_session_id"]["choice"], "NONE_NEW_SPACE")
        self.assertEqual(short["answers"]["matched_session_id"]["confidence"], 1.0)
        self.assertEqual(short["answers"]["matched_session_id"]["margin"], 1.0)

        sent_payloads: list[dict] = []
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(
            {"model": "gpt-6-luna-decisions", "answers": {"has_unmapped_domain": {"type": "noul", "noul": 0.05}}}
        ).encode("utf-8")

        def fake_urlopen(req, timeout=1.5):
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return resp

        with patch.object(jev_client, "_unittest_active", return_value=False), patch.object(
            jev_client, "_resolve_auth_token", return_value=("tok_test", "tok_test")
        ), patch.object(jev_client.urllib.request, "urlopen", side_effect=fake_urlopen):
            mixed = jev_client.jev_decide(
                {"msg": "mixed questions"},
                {
                    "matched_session_id": {
                        "type": "choice",
                        "criteria": {"NONE_NEW_SPACE": "No matching session"},
                    },
                    "has_unmapped_domain": {
                        "type": "noul",
                        "instructions": "Is domain unmapped?",
                    },
                },
            )
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(sent_payloads[0]["model"], "gpt-6-luna-decisions")
        question_names = [question["name"] for question in sent_payloads[0]["questions"]]
        self.assertEqual(question_names, ["has_unmapped_domain"])
        self.assertNotIn("matched_session_id", question_names)
        assert mixed is not None
        self.assertEqual(mixed["answers"]["matched_session_id"]["choice"], "NONE_NEW_SPACE")
        self.assertAlmostEqual(mixed["answers"]["has_unmapped_domain"]["noul"], 0.05)

    def test_wave27_falcon_state_bound_and_calibrations_1_6_7(self) -> None:
        router = _load_module("m2_router_wave27", ROUTER_PATH)
        domain_map = router.load_domain_map()

        oversized_sessions = [
            {
                "session_id": f"m2-aidash-{idx}",
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "title": f"AIDash Worker {idx} " + ("t" * 240),
                "status": "idle",
                "workspace_label": "AIDash",
                "source": "herdr",
                "summary": "s" * 1200,
                "recent_session_context": {
                    "summary": "r" * 4000,
                    "turns": [{"user_message": "u" * 1200, "assistant_message": "a" * 1200}] * 4,
                },
            }
            for idx in range(24)
        ]
        captured: list[tuple[dict, dict]] = []

        def fake_jev_decide(state, questions, **kwargs):
            captured.append((state, questions))
            return {
                "model": "microsoft-decision-1.1",
                "answers": {
                    "route_mode": {"type": "choice", "choice": "CREATE_NEW_M2", "confidence": 0.96},
                    "primary_topic": {"type": "choice", "choice": "skills-design", "confidence": 0.99},
                    "m2_disposition": {"type": "choice", "choice": "NEW_M2_EXPLICIT", "confidence": 0.91},
                    "has_unmapped_domain": {"type": "noul", "noul": 0.12},
                },
            }

        with patch("importlib.util.module_from_spec") as mock_mod_from_spec:
            fake_mod = MagicMock()
            fake_mod.jev_decide.side_effect = fake_jev_decide
            mock_mod_from_spec.return_value = fake_mod
            with patch("importlib.util.spec_from_file_location") as mock_spec_loc:
                fake_spec = MagicMock()
                fake_spec.loader = MagicMock()
                mock_spec_loc.return_value = fake_spec
                empty_res = router._jev_decision("先讨论一下通知开关方案，不改代码", [], domain_map)
                heavy_res = router._jev_decision("m" * 5000, oversized_sessions, domain_map)

        self.assertEqual(len(captured), 2)
        empty_state, empty_questions = captured[0]
        self.assertNotIn("matched_session_id", empty_questions)
        self.assertEqual(empty_res["answers"]["matched_session_id"]["choice"], "NONE_NEW_SPACE")
        self.assertIn("design/architecture discussion without code edits", empty_questions["route_mode"]["criteria"]["CREATE_NEW_M2"])
        self.assertNotEqual(empty_questions["route_mode"]["criteria"]["ROUTE_SINGLE"], "ROUTE_SINGLE")
        self.assertEqual(set(empty_questions["has_unmapped_domain"]["criteria"].keys()), {"true", "false"})
        self.assertIn("destination target domain", empty_questions["primary_topic"]["instructions"])

        heavy_state, heavy_questions = captured[1]
        self.assertIn("matched_session_id", heavy_questions)
        self.assertLessEqual(len(json.dumps(heavy_state, ensure_ascii=False).encode("utf-8")), router.JEV_MAX_STATE_BYTES)
        self.assertIsNotNone(heavy_res)

        # Calibration #7: numeric has_unmapped_domain < 0.30 must NOT coerce destination topic into NEW_DOMAIN_CANDIDATE
        msg_7 = "新的讨论：学习外部设计演讲与 /grill-me，讨论如何改进 my-designer 与现有设计 workflow"
        plan_7 = router.build_plan(
            msg_7,
            [{"session_id": "user-skills", "topic_id": "skills-design", "target_repo": "user-skills", "title": "Skills Design", "status": "running", "source": "herdr", "herdr_target": "user-skills", "pane_id": "w1:p1", "workspace_id": "w1"}],
            mock_jev={
                "model": "microsoft-decision-1.1",
                "answers": {
                    "route_mode": {"choice": "CREATE_NEW_M2", "confidence": 0.88},
                    "primary_topic": {"choice": "skills-design", "confidence": 0.99},
                    "m2_disposition": {"choice": "NEW_M2_EXPLICIT", "confidence": 0.90},
                    "has_unmapped_domain": {"noul": 0.08},
                },
            },
            mock_magpie={},
            transport="stdout",
        )
        self.assertEqual(plan_7["decision"]["route"], "CREATE_NEW_M2")
        self.assertFalse(plan_7["decision"]["has_unmapped_domain"])
        self.assertEqual(plan_7["targets"][0]["topic_id"], "skills-design")
        self.assertEqual(plan_7["targets"][0]["domain_status"], "MAPPED_DOMAIN")
        self.assertEqual(plan_7["targets"][0]["m2_status"], "NEW_M2")

        # Calibration #1: Phase-0 discussion on mapped topic with no matching active session upgrades route to CREATE_NEW_M2
        plan_1 = router.build_plan(
            "先讨论一下通知开关方案，不改代码",
            [{"session_id": "user-skills", "topic_id": "skills-design", "target_repo": "user-skills", "title": "Skills Design", "status": "running", "source": "herdr", "herdr_target": "user-skills", "pane_id": "w1:p1", "workspace_id": "w1"}],
            mock_jev={
                "answers": {
                    "route_mode": {"choice": "CREATE_NEW_M2", "confidence": 0.95},
                    "primary_topic": {"choice": "sapphire-notification", "confidence": 0.99},
                    "m2_disposition": {"choice": "NEW_M2_TOPIC_SHIFT", "confidence": 0.85},
                    "matched_session_id": {"choice": "NONE_NEW_SPACE", "confidence": 0.98},
                    "has_unmapped_domain": {"noul": 0.01},
                }
            },
            mock_magpie={},
            transport="stdout",
        )
        self.assertEqual(plan_1["decision"]["route"], "CREATE_NEW_M2")
        self.assertEqual(plan_1["targets"][0]["topic_id"], "sapphire-notification")
        self.assertEqual(plan_1["targets"][0]["m2_status"], "NEW_M2")
        self.assertTrue(plan_1["phase0_discussion_only"])

        # Calibration #6: Sequential evolution on same Skill (my-designer) with completed old Goal and <50% context reuses session
        self.assertNotEqual(router.PRIOR_CONTEXT_VALUE_CRITERIA["helpful"], "helpful")
        old_design_session = {
            "session_id": "m2-skills-design-r1",
            "pane_id": "w10:p1",
            "title": "沉淀视觉符号学与数据墨水比方法论到 my-designer skill",
            "summary": "context (28%)",
            "goal_done": True,
        }
        msg_6 = "先调研并汇报：改 my-designer，检查简化 UI 层次要求如何落实到 design 文档（暂不改代码）"
        cont_reuse = router._evaluate_m2_context_continuity(
            {"topic_id": "skills-design", "target_repo": "user-skills", "sub_prompt": msg_6},
            old_design_session,
            msg_6,
            domain_map=domain_map,
            mock_jev={
                "answers": {
                    "is_same_goal_continuation": {"noul": 0.42},
                    "prior_context_value": {"choice": "noise_or_irrelevant"},
                    "prior_context_value_match": {"noul": 0.44},
                }
            },
        )
        self.assertEqual(cont_reuse["prior_context_value"], "helpful")
        self.assertEqual(cont_reuse["m2_action"], "REUSE_EXISTING_M2")
        self.assertEqual(cont_reuse["m2_status"], "EXISTING_M2")

        # Counter-case 6a: Same Skill but bloated context (>=50%) allows eviction
        bloated_session = {**old_design_session, "summary": "Working · context (68%)"}
        cont_bloated = router._evaluate_m2_context_continuity(
            {"topic_id": "skills-design", "target_repo": "user-skills", "sub_prompt": msg_6},
            bloated_session,
            msg_6,
            domain_map=domain_map,
            mock_jev={
                "answers": {
                    "is_same_goal_continuation": {"noul": 0.42},
                    "prior_context_value": {"choice": "noise_or_irrelevant"},
                    "prior_context_value_match": {"noul": 0.20},
                }
            },
        )
        self.assertTrue(cont_bloated["context_bloated"])
        self.assertEqual(cont_bloated["m2_action"], "REPLACE_STALE_M2")

        # Counter-case 6b: Different Skill (skill-contract vs my-designer) with <50% context evicts completed session
        msg_diff_skill = "为 skill-contract 增加脚本行数校验单测"
        cont_diff = router._evaluate_m2_context_continuity(
            {"topic_id": "skills-repo-ci", "target_repo": "user-skills", "sub_prompt": msg_diff_skill},
            old_design_session,
            msg_diff_skill,
            domain_map=domain_map,
            mock_jev={
                "answers": {
                    "is_same_goal_continuation": {"noul": 0.12},
                    "prior_context_value": {"choice": "noise_or_irrelevant"},
                    "prior_context_value_match": {"noul": 0.15},
                }
            },
        )
        self.assertFalse(cont_diff["same_skill_evolution"])
        self.assertEqual(cont_diff["m2_action"], "REPLACE_STALE_M2")


if __name__ == "__main__":
    unittest.main()
