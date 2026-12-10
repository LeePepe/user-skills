import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ROUTER_PATH = ROOT / "skills" / "m2-dispatcher" / "scripts" / "m2-router.py"
CANONICAL_ROUTER_PATH = ROOT / "skills" / "personal-m2-assistant" / "scripts" / "m2-router.py"


def load_router(path=ROUTER_PATH):
    spec = importlib.util.spec_from_file_location("m2_router", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class M2RouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = load_router()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.test_root = Path(temp.name)
        env = patch.dict("os.environ", {
            "M2_SUPERVISION_STATE_FILE": str(self.test_root / "state.json"),
            "M2_HANDOFF_ROOT": str(self.test_root / "handoff"),
        })
        env.start()
        self.addCleanup(env.stop)

    def test_canonical_router_is_source_and_legacy_path_delegates(self):
        canonical = load_router(CANONICAL_ROUTER_PATH)
        self.assertEqual(self.router.SCHEMA_VERSION, canonical.SCHEMA_VERSION)
        self.assertEqual(self.router.DEFAULT_DOMAIN_MAP_PATH, canonical.DEFAULT_DOMAIN_MAP_PATH)
        self.assertIn("personal-m2-assistant", ROUTER_PATH.read_text(encoding="utf-8"))
        self.assertEqual(self.router.load_domain_map()["path"], canonical.load_domain_map()["path"])

    def test_discovery_normalizes_herdr_and_dsh_and_ignores_terminal_agents(self):
        herdr, warnings = self.router.discover_herdr(payload={"result": {"agents": [
            {"name": "repo-a-m2-r1", "agent_status": "working", "repo": "repo-a", "pane_id": "w1:p1"},
            {"name": "repo-a-goal-tl-r1", "agent_status": "working", "repo": "repo-a"},
            {"name": "repo-b-m2-r1", "agent_status": "done", "repo": "repo-b"},
        ]}})
        dsh, _ = self.router.discover_dsh(payload={"sessions": [
            {"sessionId": "dsh-a", "title": "[M2] Repo A", "goal": "repo-a", "status": "idle", "isDshSession": True},
        ]})
        self.assertEqual(warnings, None)
        self.assertEqual([item["session_id"] for item in herdr], ["repo-a-m2-r1"])
        self.assertEqual(herdr[0]["target_repo"], "repo-a")
        self.assertEqual(dsh[0]["source"], "dsh")

    def test_discovery_merges_panes_and_agents_and_excludes_background_worktrees(self):
        herdr, warning = self.router.discover_herdr(
            pane_payload={"panes": [
                {"pane_id": "w27:p1", "cwd": "/tmp/FlightBook", "agent": "copilot", "status": "working", "title": "FlightBook"},
                {"pane_id": "w9:p2", "cwd": "/tmp/worktrees/task", "agent": "copilot", "status": "working", "title": "task"},
                {"pane_id": "w10:p1", "cwd": "/tmp/repo", "agent": "copilot", "status": "working", "name": "repo-goal-tl-r1"},
            ]},
            agent_payload={"agents": [
                {"pane_id": "w27:p1", "name": "FlightBook", "agent_status": "working"},
                {"pane_id": "w55:p1", "cwd": "/tmp/AIDash", "agent": "claude", "agent_status": "idle", "name": "AIDash"},
            ]},
        )
        self.assertIsNone(warning)
        self.assertEqual({item["target_repo"] for item in herdr}, {"FlightBook", "AIDash"})
        self.assertEqual(herdr[0]["source"], "herdr")

    def test_deterministic_fallback_splits_sequential_and_parallel_targets(self):
        sessions = [
            {"session_id": "shared", "target_repo": "shared-ci", "title": "shared-ci", "status": "working", "cwd": "/repo/shared-ci", "source": "herdr", "herdr_target": "shared-ci", "pane_id": "w1:p1", "workspace_id": "w1"},
            {"session_id": "dash", "target_repo": "AIDash", "title": "AIDash", "status": "working", "cwd": "/repo/AIDash", "source": "herdr", "herdr_target": "AIDash", "pane_id": "w2:p1", "workspace_id": "w2"},
            {"session_id": "sapphire", "target_repo": "bing-growth-sapphire-app", "title": "Sapphire", "status": "working", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "Sapphire", "pane_id": "w3:p1", "workspace_id": "w3"},
        ]
        plan = self.router.build_plan(
            "先让 shared-ci 更新设计门禁，再让 AIDash 和 bing-growth-sapphire-app 同步接入",
            sessions,
            mock_jev={},
        )
        self.assertEqual([(item["target_repo"], item["wave_order"]) for item in plan["targets"]], [
            ("shared-ci", 1), ("AIDash", 2), ("bing-growth-sapphire-app", 2),
        ])
        self.assertEqual([item["m2_status"] for item in plan["targets"]], ["EXISTING_M2", "EXISTING_M2", "NEW_M2"])

    def test_falcon_boolean_noul_falls_back_to_deterministic_multi_target_plan(self):
        sessions = [
            {"session_id": "dash", "target_repo": "AIDash", "title": "AIDash", "status": "working", "cwd": "/repo/AIDash", "source": "herdr", "herdr_target": "AIDash", "pane_id": "w2:p1", "workspace_id": "w2"},
            {"session_id": "sapphire", "target_repo": "bing-growth-sapphire-app", "title": "Sapphire", "status": "working", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "Sapphire", "pane_id": "w3:p1", "workspace_id": "w3"},
        ]
        plan = self.router.build_plan(
            "先让 shared-ci 更新门禁，再让 AIDash 和 Sapphire 同步接入",
            sessions,
            mock_jev={"answers": {"route_mode": {"choice": "ROUTE_SINGLE"}, "targets": {"noul": True}}},
        )
        self.assertEqual(plan["decision"]["route"], "ROUTE_CROSS_SESSION")
        self.assertEqual(plan["decision"]["source"], "deterministic_fallback")
        self.assertEqual(
            [(item["target_repo"], item["wave_order"], item["m2_status"]) for item in plan["targets"]],
            [("shared-ci", 1, "NEW_M2"), ("AIDash", 2, "EXISTING_M2"), ("bing-growth-sapphire-app", 2, "NEW_M2")],
        )

    def test_plan_contains_owner_gate_status_and_jev_multi_target_contract(self):
        sessions, warnings = self.router.discover_sessions(
            herdr_payload={"agents": [{"name": "alpha-m2-r1", "agent_status": "working", "repo": "alpha"}]},
            dsh_payload={"sessions": [{"sessionId": "dsh-beta", "title": "[M2] Beta", "status": "idle", "target_repo": "beta"}]},
        )
        plan = self.router.build_plan(
            "同步 alpha 的结论到 beta，并保留上游上下文",
            sessions,
            warnings,
            mock_jev={"model": "test-jev", "answers": {
                "route_mode": {"choice": "ROUTE_CROSS_SESSION", "confidence": 0.94},
                "targets": [
                    {"target_repo": "alpha", "sub_prompt": "整理 alpha 结论", "wave_order": 1, "rag_context_hint": "alpha-summary"},
                    {"target_repo": "beta", "sub_prompt": "接收 alpha 结论", "wave_order": 2},
                ],
            }},
        )
        self.assertEqual(plan["schema_version"], 1)
        self.assertFalse(plan["approval"]["approved"])
        self.assertEqual(plan["decision"]["route"], "ROUTE_CROSS_SESSION")
        self.assertEqual([item["m2_status"] for item in plan["targets"]], ["EXISTING_M2", "EXISTING_M2"])
        self.assertEqual(plan["waves"], [1, 2])
        self.assertEqual(plan["targets"][0]["rag_context_hint"], "alpha-summary")

    def test_magpie_mock_semantically_rewrites_and_binds_targets(self):
        sessions = [{
            "session_id": "dash-session",
            "target_repo": "AIDash",
            "title": "AIDash",
            "status": "working",
            "cwd": "/repo/AIDash",
            "source": "herdr",
            "herdr_target": "AIDash",
            "pane_id": "w2:p1",
            "workspace_id": "w2",
        }]
        plan = self.router.build_plan(
            "把指标同步到 AIDash",
            sessions,
            mock_magpie={"route": "ROUTE_SINGLE", "reason": "明确命中活跃会话", "targets": [{
                "target_repo": "AIDash",
                "session_id": "dash-session",
                "sub_prompt": "在 AIDash 中接入该指标并验证卡片展示",
                "wave_order": 1,
                "rag_context_hint": None,
            }]},
        )
        self.assertEqual(plan["decision"]["source"], "mock-magpie")
        self.assertEqual(plan["decision"]["reason"], "明确命中活跃会话")
        self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertEqual(plan["targets"][0]["session_id"], "dash-session")
        self.assertIn("接入该指标", plan["targets"][0]["sub_prompt"])

    def test_targets_json_skips_magpie_request(self):
        with patch.object(self.router, "_request_magpie", side_effect=AssertionError("Magpie must be skipped")):
            plan = self.router.build_plan(
                "route this request",
                [],
                targets_json=[{"target_repo": "alpha", "sub_prompt": "inspect alpha", "wave_order": 1}],
            )
        self.assertEqual(plan["decision"]["source"], "targets-json")
        self.assertEqual(plan["targets"][0]["target_repo"], "alpha")
        self.assertEqual(plan["targets"][0]["m2_status"], "NEW_M2")

    def test_magpie_request_posts_one_step_contract(self):
        calls = []

        def poster(url, payload, **kwargs):
            calls.append((url, payload, kwargs))
            return {"choices": [{"message": {"content": json.dumps({
                "route": "ROUTE_SINGLE",
                "reason": "one active session",
                "targets": [{"target_repo": "alpha", "session_id": "alpha-session", "sub_prompt": "inspect alpha", "wave_order": 1, "rag_context_hint": None}],
            })}}]}

        with patch.object(self.router, "_post_json", side_effect=poster):
            decision = self.router._request_magpie(
                "inspect alpha",
                [{"session_id": "alpha-session", "target_repo": "alpha"}],
                base_url="http://127.0.0.1:3425/",
                model="group/steering",
            )
        self.assertEqual(calls[0][0], "http://127.0.0.1:3425/v1/chat/completions")
        self.assertEqual(calls[0][1]["model"], "group/steering")
        request_input = json.loads(calls[0][1]["messages"][1]["content"])
        self.assertEqual(request_input["user_message"], "inspect alpha")
        self.assertEqual(request_input["active_m2_sessions"][0]["session_id"], "alpha-session")
        self.assertEqual(decision["targets"][0]["sub_prompt"], "inspect alpha")

    def test_new_target_is_marked_new_without_dispatch_side_effects(self):
        plan = self.router.build_plan(
            "新建一个 M2 处理 gamma 发布任务",
            [],
            mock_jev={"answers": {"route_mode": {"choice": "CREATE_NEW_M2"}, "targets": [{"target_repo": "gamma", "sub_prompt": "处理发布任务"}]}},
            transport="stdout",
        )
        self.assertEqual(plan["targets"][0]["m2_status"], "NEW_M2")
        self.assertEqual(plan["targets"][0]["transport"], "stdout")
        self.assertIn("Owner approval required", self.router.preview_text(plan))

    def test_explicit_quantity_new_agents_never_bind_same_repo_old_session(self):
        sessions = [{
            "session_id": "smartbanner-old", "topic_id": "sapphire-smartbanner",
            "target_repo": "bing-growth-sapphire-app", "title": "SmartBanner drop forensics",
            "summary": "old SmartBanner debugging", "status": "working", "source": "herdr",
            "herdr_target": "smartbanner-old", "pane_id": "wC2:p1", "workspace_id": "wC2",
            "workspace_label": "SmartBanner",
        }]
        plan = self.router.build_plan(
            "开两个新的 agent，分别处理晋升材料整理和 China Bugs 排障",
            sessions,
            mock_jev={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"target_repo": "bing-growth-sapphire-app", "sub_prompt": "整理晋升材料"},
                {"target_repo": "bing-growth-sapphire-app", "sub_prompt": "排查 China Bugs"},
            ]},
            transport="stdout",
        )
        self.assertEqual([target["m2_status"] for target in plan["targets"]], ["NEW_M2", "NEW_M2"])
        self.assertEqual({target["m2_disposition"] for target in plan["targets"]}, {"NEW_M2_EXPLICIT"})
        self.assertNotIn("smartbanner-old", {target.get("session_id") for target in plan["targets"]})

    def test_new_domain_matching_ignores_shared_repo_and_session_identity(self):
        target = {
            "topic_id": "new-topic-promotion",
            "target_repo": "bing-growth-sapphire-app",
            "space": "bing-growth-sapphire-app",
            "proposed_domain": {
                "title": "Promotion packet",
                "space": "bing-growth-sapphire-app",
                "keywords": ["promotion packet"],
            },
        }
        old = {
            "session_id": "m2-sapphire-smartbanner-r1",
            "target_repo": "bing-growth-sapphire-app",
            "herdr_target": "m2-sapphire-smartbanner-r1",
            "title": "SmartBanner drop forensics",
            "summary": "old banner debugging",
            "workspace_label": "bing-growth-sapphire-app",
        }
        self.assertEqual(self.router._matching_topic_sessions(target, None, [old], self.router.load_domain_map()), [])
        evidence = {**old, "title": "Promotion packet", "summary": "promotion packet review", "workspace_label": "Promotion Space"}
        evidence_matches = self.router._matching_topic_sessions(target, None, [evidence], self.router.load_domain_map())
        self.assertEqual([item["session_id"] for item in evidence_matches], [evidence["session_id"]])
        explicit = {**target, "session_id": old["session_id"]}
        explicit_matches = self.router._matching_topic_sessions(explicit, None, [old], self.router.load_domain_map())
        self.assertEqual([item["session_id"] for item in explicit_matches], [old["session_id"]])

    def test_explicit_new_clears_model_session_id_without_owner_reuse_request(self):
        old = {
            "session_id": "model-picked-session", "target_repo": "alpha", "title": "Alpha old", "status": "working",
            "source": "herdr", "herdr_target": "model-picked-session", "pane_id": "w1:p1", "workspace_id": "w1",
        }
        plan = self.router.build_plan(
            "开一个新的 agent 处理 Alpha migration",
            [old],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{
                "target_repo": "alpha", "session_id": "model-picked-session", "sub_prompt": "处理 Alpha migration", "wave_order": 1,
            }]},
            transport="stdout",
        )
        target = plan["targets"][0]
        self.assertEqual(target["m2_disposition"], "NEW_M2_EXPLICIT")
        self.assertEqual(target["m2_status"], "NEW_M2")
        self.assertEqual(target["session_id"], "")
        self.assertNotIn("pane_id", target)
        self.assertNotIn("herdr_target", target)
        self.assertNotIn("workspace_id", target)

    def test_claimed_session_collision_forces_clean_topic_shift_target(self):
        old = {
            "session_id": "shared-session", "topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app",
            "title": "Notification", "status": "idle", "source": "herdr", "herdr_target": "shared-session",
            "pane_id": "w1:p1", "workspace_id": "w1",
        }
        plan = self.router.build_plan(
            "分别处理两项通知任务",
            [old],
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "处理通知开关", "wave_order": 1},
                {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "处理通知推送", "wave_order": 2},
            ]},
            transport="stdout",
        )
        first, second = plan["targets"]
        self.assertEqual(first["session_id"], "shared-session")
        self.assertEqual(second["m2_disposition"], "NEW_M2_TOPIC_SHIFT")
        self.assertEqual(second["m2_status"], "NEW_M2")
        for field in ("session_id", "pane_id", "herdr_target", "workspace_id"):
            self.assertEqual(second.get(field, ""), "")

    def test_explicit_session_id_bypasses_foreign_canonical_space_filter(self):
        topic = self.router._topic_by_id(self.router.load_domain_map())["sapphire-notification"]
        session = {
            "session_id": "china-session", "topic_id": "sapphire-china-bugs", "target_repo": "bing-growth-sapphire-app",
            "title": "China Bugs", "workspace_label": "China bugs 修复", "workspace_id": "w-china",
            "status": "idle", "source": "herdr", "herdr_target": "china-session", "pane_id": "w1:p1",
        }
        target = {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "session_id": "china-session", "target_workspace_id": "w-notif"}
        self.assertEqual(self.router._target_session(target, topic, [session], self.router.load_domain_map())["session_id"], "china-session")

    def test_explicit_new_ignores_jev_matched_session_without_user_session_id(self):
        old = {
            "session_id": "old-session", "target_repo": "alpha", "title": "Alpha old", "status": "working",
            "source": "herdr", "herdr_target": "old-session", "pane_id": "w1:p1", "workspace_id": "w1",
        }
        plan = self.router.build_plan(
            "开两个新的 agent 处理 Alpha migration",
            [old],
            mock_jev={"answers": {
                "route_mode": {"choice": "CREATE_NEW_M2"},
                "matched_session_id": {"choice": "old-session"},
                "targets": [{"target_repo": "alpha", "sub_prompt": "处理 Alpha migration"}],
            }},
            transport="stdout",
        )
        target = plan["targets"][0]
        self.assertEqual(target["m2_disposition"], "NEW_M2_EXPLICIT")
        self.assertEqual(target["m2_status"], "NEW_M2")
        self.assertEqual(target["session_id"], "")

    def test_ambiguous_shared_space_alias_does_not_choose_first_topic(self):
        topics = self.router.load_domain_map()["topics"]
        self.assertIsNone(self.router._topic_exact_match(topics, ["Sapphire"]))
        self.assertIsNone(self.router._topic_keyword_match(topics, ["Sapphire"]))
        self.assertEqual(self.router._topic_exact_match(topics, ["SmartBanner"])["topic_id"], "sapphire-smartbanner")

    def test_new_m2_apply_suffixes_existing_name_and_sets_no_reuse_lock(self):
        existing_target = {"target_repo": "alpha", "topic_id": "alpha", "agent_name": "m2-alpha-r1"}
        self.assertEqual(self.router._new_herdr_agent_name(existing_target, used_names={"m2-alpha-r1"}), "m2-alpha-r2")
        plan = {
            "schema_version": 1, "plan_id": "collision", "message": "new alpha", "approval": {"approved": False},
            "discovery": {"sessions": [{"name": "m2-alpha-r1"}]},
            "targets": [{"target_repo": "alpha", "topic_id": "alpha", "m2_status": "NEW_M2",
                          "m2_action": "NEW_M2_EXPLICIT", "transport": "herdr", "dispatch_script": "fake-dispatch",
                          "sub_prompt": "create a separate alpha M2", "wave_order": 1}],
        }
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout='{"ok":true,"reused_existing":false}', stderr="")
        result = self.router.apply_plan(plan, approve=True, runner=runner)
        dispatch = calls[0]
        self.assertEqual(dispatch[dispatch.index("--name") + 1], "m2-alpha-r2")
        self.assertIn("--no-reuse-existing", dispatch)
        self.assertFalse(result["receipts"][0]["receipt"]["reused_existing"])

    def test_topic_shift_preserves_active_old_window_and_replaces_completed_old_window(self):
        active = {"session_id": "old-active", "pane_id": "w9:p1", "title": "SmartBanner", "summary": "banner work"}
        continuity = self.router._evaluate_m2_context_continuity(
            {"topic_id": "sapphire-smartbanner", "target_repo": "bing-growth-sapphire-app"}, active,
            "整理晋升材料", mock_jev={"answers": {"is_same_goal_continuation": {"noul": 0.385}, "prior_context_value": {"choice": "noise_or_irrelevant"}}},
        )
        self.assertEqual(continuity["m2_action"], "NEW_M2_TOPIC_SHIFT")
        goal = self.test_root / "handoff" / "completed-goal"
        goal.mkdir(parents=True)
        (goal / "ledger.md").write_text("- status: done\\nEVT=GOAL_DONE\\n", encoding="utf-8")
        completed = {**active, "handoff_dir": str(goal)}
        replaced = self.router._evaluate_m2_context_continuity(
            {"topic_id": "sapphire-smartbanner", "target_repo": "bing-growth-sapphire-app"}, completed,
            "整理晋升材料", mock_jev={"answers": {"is_same_goal_continuation": {"noul": 0.385}, "prior_context_value": {"choice": "noise_or_irrelevant"}}},
        )
        self.assertEqual(replaced["m2_action"], "REPLACE_STALE_M2")

    def test_zero_core_overlap_overrides_reuse_disposition_for_active_and_completed_old_windows(self):
        target = {"topic_id": "sapphire-smartbanner", "target_repo": "bing-growth-sapphire-app"}
        semantic = {"answers": {
            "m2_disposition": {"choice": "REUSE_EXISTING_M2"},
            "is_same_goal_continuation": {"noul": 0.40},
            "prior_context_value": {"choice": "helpful"},
        }}
        active = {"session_id": "old-idle", "pane_id": "w9:p1", "title": "SmartBanner", "summary": "banner work", "status": "idle"}
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, active, "整理晋升材料", mock_jev=semantic)["m2_action"], "NEW_M2_TOPIC_SHIFT")
        goal = self.test_root / "handoff" / "completed-zero-overlap"
        goal.mkdir(parents=True)
        (goal / "ledger.md").write_text("- status: done\\nEVT=GOAL_DONE\\n", encoding="utf-8")
        completed = {**active, "handoff_dir": str(goal)}
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, completed, "整理晋升材料", mock_jev=semantic)["m2_action"], "REPLACE_STALE_M2")

    def test_issue_cache_infers_exact_space_topic_without_cross_topic_binding(self):
        state = {"devices": {"MacBook": {"spaces": [{"workspace_id": "w-smart", "label": "SmartBanner"}], "agents": [{
            "session_id": "m2-sapphire-smartbanner-r1", "target_repo": "bing-growth-sapphire-app",
            "title": "old banner session", "status": "idle", "workspace_id": "w-smart",
        }]}}}
        sessions, warnings = self.router.discover_sessions(
            prefer_issue_cache=True, cross_device_state=state, local_hostname="MacBook", no_sync_linear=True, include_dsh=False,
            domain_map=self.router.load_domain_map(),
        )
        self.assertEqual(warnings, [])
        self.assertEqual(sessions[0]["topic_id"], "sapphire-smartbanner")
        target = {"topic_id": "sapphire-smartbanner", "target_repo": "bing-growth-sapphire-app", "space": "SmartBanner"}
        self.assertEqual(self.router._target_session(target, self.router._topic_by_id(self.router.load_domain_map())["sapphire-smartbanner"], sessions)["session_id"], "m2-sapphire-smartbanner-r1")
        china = {"topic_id": "sapphire-china-bugs", "target_repo": "bing-growth-sapphire-app", "space": "China bugs 修复"}
        self.assertIsNone(self.router._target_session(china, self.router._topic_by_id(self.router.load_domain_map())["sapphire-china-bugs"], sessions))

    def test_apply_requires_explicit_owner_approval_and_preserves_wave_order(self):
        plan = self.router.build_plan(
            "send work",
            [],
            mock_jev={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"target_repo": "second", "sub_prompt": "second prompt", "wave_order": 2},
                {"target_repo": "first", "sub_prompt": "first prompt", "wave_order": 1},
            ]},
            transport="stdout",
        )
        with self.assertRaisesRegex(self.router.RouterError, "approval"):
            self.router.apply_plan(plan)
        result = self.router.apply_plan(plan, approve=True)
        self.assertEqual([receipt["target_repo"] for receipt in result["receipts"]], ["first", "second"])
        self.assertEqual(result["receipts"][0]["method"], "stdout")

    def test_apply_existing_herdr_uses_public_agent_prompt(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-test",
            "approval": {"approved": False},
            "targets": [{
                "target_repo": "alpha", "m2_status": "EXISTING_M2", "transport": "herdr",
                "herdr_target": "alpha-m2-r1", "sub_prompt": "continue alpha", "wave_order": 1,
            }],
        }
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout='{"ok":true}', stderr="")

        result = self.router.apply_plan(plan, approve=True, runner=runner)
        self.assertEqual(result["receipts"][0]["method"], "herdr.agent.prompt")
        self.assertEqual(calls[0][1:3], ["agent", "prompt"])
        self.assertEqual(calls[0][3:], [
            "alpha-m2-r1",
            "continue alpha\n\n<!-- herdr-origin:v1 kind=human_routed sender=m3 topic=alpha -->",
        ])

    def test_routed_prompt_sections_and_origin_watermark_are_explicit_and_idempotent(self):
        tag = "<!-- herdr-origin:v1 kind=human_routed sender=m3 topic=alpha -->"
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-routed",
            "message": "fallback message",
            "approval": {"approved": False},
            "targets": [{
                "target_repo": "alpha", "topic_id": "alpha", "m2_status": "NEW_M2", "transport": "stdout",
                "sub_prompt": f"先讨论方案\n\n{tag}", "rag_context_hint": "prior alpha decision", "wave_order": 1,
            }],
        }
        result = self.router.apply_plan(plan, approve=True, transport="stdout")
        prompt = result["receipts"][0]["prompt"]
        self.assertIn("[RAG/context hint]\nprior alpha decision\n\n[Dispatched instruction]\n先讨论方案", prompt)
        self.assertEqual(prompt.count("herdr-origin:v1"), 1)
        self.assertTrue(prompt.endswith(tag))
        self.assertNotIn("fallback message", prompt)

    def test_origin_comments_are_stripped_from_titles_summaries_and_hub_shards(self):
        tag = "<!-- herdr-origin:v1 kind=agent_dispatch role=writer sender=tl goal=alpha -->"
        session = self.router.normalize_session({
            "name": "alpha-m2-r1", "agent_status": "working", "title": f"Alpha title {tag}",
            "summary": f"Alpha summary {tag}", "cwd": "/repo/alpha", "pane_id": "w1:p1",
        }, "herdr")
        self.assertEqual(session["title"], "Alpha title")
        self.assertEqual(session["summary"], "Alpha summary")
        self.assertEqual(self.router._clean_single_line(f"visible text {tag}"), "visible text")
        self.assertNotIn("herdr-origin", self.router._summarize_visible_lines(f"visible text\n{tag}"))
        shard = self.router._build_local_device_shard({"slots": [{
            "status": "working", "slot_id": "alpha", "topic_id": "alpha", "visible_summary": f"running {tag}",
        }]}, now_iso="2026-11-28T20:00:00+08:00")
        self.assertEqual(shard["in_flight"][0]["summary"], "running")
        self.assertNotIn("herdr-origin", json.dumps(shard, ensure_ascii=False))

    def test_safety_allowlist_accepts_only_herdr_env_assignments(self):
        for command in (
            "HERDR_SPAWN_ORIGIN=agent_dispatch git status",
            "HERDR_AGENT_ROLE=writer HERDR_PARENT_PANE=w1:p1 herdr agent list",
            "HERDR_PANE_ID=w1:p1 env",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.router._is_whitelisted_command(command))
        for command in (
            "FOO=1 git status",
            "HERDR_AGENT_ROLE=writer FOO=1 git status",
            "env FOO=1 bash -c id",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.router._is_whitelisted_command(command))

    def test_dsh_existing_delivery_falls_back_to_omni_dispatch(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-test",
            "approval": {"approved": False},
            "targets": [{
                "target_repo": "beta", "m2_status": "EXISTING_M2", "transport": "dsh",
                "source": "dsh", "session_id": "dsh-beta", "base_url": "http://dsh.test",
                "sub_prompt": "continue beta", "wave_order": 1,
            }],
        }
        calls = []

        def poster(url, payload, **kwargs):
            calls.append((url, payload))
            if url.endswith("/dsh-session-sink/api/deliver"):
                raise self.router.RouterError("sink unavailable")
            return {"ok": True, "fallback": True}

        result = self.router.apply_plan(plan, approve=True, poster=poster)
        self.assertEqual(result["receipts"][0]["method"], "dsh.omni-hub.dispatch")
        self.assertTrue(calls[-1][0].endswith("/m2-omni-hub/api/dispatch"))

    def test_domain_map_has_four_groups_and_26_topics(self):
        domain_map = self.router.load_domain_map()
        self.assertEqual(len(domain_map["groups"]), 4)
        self.assertEqual(len(domain_map["topics"]), 32)
        self.assertEqual(
            {topic["topic_id"] for topic in domain_map["topics"]}
            & {"financial", "shared-design-system", "shared-swift-kits", "shared-telemetry", "cyclingapp", "work-recruitment"},
            {"financial", "shared-design-system", "shared-swift-kits", "shared-telemetry", "cyclingapp", "work-recruitment"},
        )
        self.assertEqual(next(topic for topic in domain_map["topics"] if topic["topic_id"] == "financial")["space"], "Financial")
        self.assertEqual(next(topic for topic in domain_map["topics"] if topic["topic_id"] == "shared-design-system")["space"], "shared-design-system")
        self.assertEqual(next(topic for topic in domain_map["topics"] if topic["topic_id"] == "shared-swift-kits")["space"], "shared-swift-kits")
        self.assertEqual(next(topic for topic in domain_map["topics"] if topic["topic_id"] == "shared-telemetry")["space"], "shared-telemetry")
        self.assertEqual(next(topic for topic in domain_map["topics"] if topic["topic_id"] == "cyclingapp")["space"], "CyclingApp")
        learning_topic = next(topic for topic in domain_map["topics"] if topic["topic_id"] == "learning-and-blog")
        self.assertIn("leepepe.github.io", learning_topic["keywords"])
        self.assertIn("leepepe.github.io", learning_topic["aliases"])
        self.assertTrue(all(topic.get("space") for topic in domain_map["topics"]))
        self.assertEqual(len({topic["space"].casefold() for topic in domain_map["topics"]}), len(domain_map["topics"]))
        self.assertNotIn("app-ios", {topic["topic_id"] for topic in domain_map["topics"]})
        self.assertEqual(domain_map["topics"][0]["topic_id"], "sapphire-notification")
        skills_debug = next(topic for topic in domain_map["topics"] if topic["topic_id"] == "skills-debug")
        self.assertEqual(skills_debug["keywords"], ["apple-qa-explorer", "qa-runtime-state", "simulator debug", "vision-audit", "visual occlusion", "QA-001", "QA-005", "QA-008"])

    def test_domain_map_local_non_cross_device_cwds_exist_and_avoid_handoff(self):
        raw_map = json.loads(self.router.DEFAULT_DOMAIN_MAP_PATH.read_text(encoding="utf-8"))
        topics = {topic["topic_id"]: topic for group in raw_map["groups"] for topic in group["topics"]}
        self.assertEqual(topics["info-teams"]["target_repo"], "dsh-personal-plugins")
        self.assertEqual(topics["info-teams"]["cwd"], "~/Development/dsh-personal-plugins")
        self.assertEqual(topics["pew-telemetry"]["cwd"], "~/Development/AIDash")
        self.assertEqual(topics["cyclingapp"]["group"], "personal-products-home")
        self.assertEqual(topics["cyclingapp"]["cwd"], "~/Development/CyclingApp")
        self.assertEqual(topics["shared-swift-kits"]["group"], "personal-core-gateways")
        self.assertEqual(topics["shared-swift-kits"]["cwd"], "~/Development/shared-swift-kits")
        self.assertEqual(topics["shared-telemetry"]["group"], "personal-core-gateways")
        self.assertEqual(topics["shared-telemetry"]["cwd"], "~/Development/shared-telemetry")
        cross_device_repos = {
            "bing-growth-sapphire-app",
            "WebIQSearch",
            "FlightBook",
            "Helix",
            "Davici",
            "Nas",
        }
        dev_root = Path("~/Development").expanduser()
        has_local_dev_workspace = (
            (dev_root / "user-skills").is_dir()
            and (dev_root / "AIDash").is_dir()
            and (dev_root / "shared-design-system").is_dir()
        )
        for topic_id, topic in topics.items():
            raw_cwd = topic["cwd"]
            self.assertTrue(raw_cwd.startswith("~/Development"), f"{topic_id}: unexpected cwd {raw_cwd}")
            self.assertFalse(
                raw_cwd.startswith("~/Development/handoff"),
                f"{topic_id}: cwd must not point to transient handoff directory ({raw_cwd})",
            )
            self.assertNotEqual(
                raw_cwd,
                "~/Development/Personal/teams-cli",
                f"{topic_id}: cwd points to removed Personal/teams-cli directory",
            )
            if has_local_dev_workspace and topic["target_repo"] not in cross_device_repos:
                expanded = Path(raw_cwd).expanduser()
                self.assertTrue(
                    expanded.is_dir(),
                    f"Local non-cross-device topic {topic_id} cwd does not exist: {raw_cwd}",
                )
                if raw_cwd != "~/Development":
                    self.assertTrue(
                        (expanded / ".git").exists(),
                        f"Local non-cross-device topic {topic_id} cwd is not a git repo: {raw_cwd}",
                    )

    def test_legacy_domain_map_matches_canonical_domain_map(self):
        legacy_path = ROOT / "skills" / "m2-dispatcher" / "references" / "m2-domain-map.json"
        canonical_path = ROOT / "skills" / "personal-m2-assistant" / "references" / "m2-domain-map.json"
        self.assertEqual(
            json.loads(legacy_path.read_text(encoding="utf-8")),
            json.loads(canonical_path.read_text(encoding="utf-8")),
        )

    def test_nas_aliases_route_to_home_domain(self):
        domain_map = self.router.load_domain_map()
        for query in (
            "检查 HomeConnect 状态", "inspect homeconnect topology",
            "检查夸克增量同步", "inspect Alist copy queue", "检查 NAS 扩容",
            "检查存储配置", "梳理智能家居拓扑", "inspect nas capacity",
        ):
            with self.subTest(query=query):
                plan = self.router.build_plan(
                    query, [], domain_map=domain_map, mock_jev={},
                    mock_magpie={"route": "ROUTE_SINGLE", "targets": []},
                )
                self.assertEqual(len(plan["targets"]), 1)
                target = plan["targets"][0]
                self.assertEqual(target["topic_id"], "nas-smart-home")
                self.assertEqual(target["target_repo"], "Nas")
                self.assertEqual(target["space"], "家庭智能")
                self.assertFalse(plan["approval"]["approved"])

    def test_pew_telemetry_routes_independently_from_aidash(self):
        domain_map = self.router.load_domain_map()
        raw_map = json.loads(self.router.DEFAULT_DOMAIN_MAP_PATH.read_text(encoding="utf-8"))
        topics = {topic["topic_id"]: topic for group in raw_map["groups"] for topic in group["topics"]}
        pew = topics["pew-telemetry"]
        self.assertEqual(pew["group"], "personal-core-gateways")
        self.assertEqual(pew["title"], "Pew CLI Telemetry")
        self.assertEqual(pew["target_repo"], "pew")
        self.assertEqual(pew["cwd"], "~/Development/AIDash")
        self.assertEqual(pew["space"], "pew")
        self.assertEqual(pew["keywords"], ["pew", "pew sync", "token upload", "accounting-queue"])
        self.assertNotIn("pew", topics["aidash-aidata"]["keywords"])
        for topic_id in ("pew-telemetry", "aidash-aidata"):
            topic = topics[topic_id]
            for keyword in topic["keywords"]:
                with self.subTest(keyword=keyword):
                    plan = self.router.build_plan(
                        f"检查 {keyword} 状态", [], domain_map=domain_map,
                        mock_jev={}, mock_magpie={"route": "ROUTE_SINGLE", "targets": []},
                    )
                    self.assertEqual(plan["decision"]["source"], "deterministic_fallback")
                    self.assertEqual(len(plan["targets"]), 1)
                    target = plan["targets"][0]
                    self.assertEqual(target["topic_id"], topic_id)
                    self.assertEqual(target["target_repo"], topic["target_repo"])
                    self.assertEqual(target["space"], topic["space"])
                    self.assertEqual(target["cwd"], str(Path(topic["cwd"]).expanduser()))
                    self.assertEqual(target["domain_status"], "MAPPED_DOMAIN")

    def test_topic_routing_distinguishes_same_repo_business_panes(self):
        sessions = [
            {"session_id": "notification", "target_repo": "bing-growth-sapphire-app", "title": "通知开关 M2", "summary": "气象单位设置", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "notification", "pane_id": "w1:p1", "workspace_id": "w1"},
            {"session_id": "china", "target_repo": "bing-growth-sapphire-app", "title": "中国区 bug M2", "summary": "反馈列表", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "china", "pane_id": "w1:p2", "workspace_id": "w1"},
        ]
        plan = self.router.build_plan(
            "同步 Notification Center 和 China Bugs 的状态",
            sessions,
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"target_repo": "bing-growth-sapphire-app", "sub_prompt": "处理 Push 通知开关和气象单位", "wave_order": 1},
                {"target_repo": "bing-growth-sapphire-app", "sub_prompt": "整理 China Bugs devsync Bug List", "wave_order": 1},
            ]},
        )
        self.assertEqual([target["topic_id"] for target in plan["targets"]], ["sapphire-notification", "sapphire-china-bugs"])
        self.assertEqual([target["domain_status"] for target in plan["targets"]], ["MAPPED_DOMAIN", "MAPPED_DOMAIN"])
        self.assertEqual([target["session_id"] for target in plan["targets"]], ["notification", "china"])

    def test_topic_map_covers_webiq_and_personal_product(self):
        webiq = self.router.build_plan("更新 WebIQSearch Query Lens", [], mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"target_repo": "WebIQSearch", "sub_prompt": "更新 Query Lens", "wave_order": 1}]})
        voxpocket = self.router.build_plan("修复 VoxPocket 语音输入", [], mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"target_repo": "VoxPocket", "sub_prompt": "修复语音输入", "wave_order": 1}]})
        self.assertEqual(webiq["targets"][0]["topic_id"], "webiq-search")
        self.assertEqual(webiq["targets"][0]["domain_status"], "MAPPED_DOMAIN")
        self.assertEqual(voxpocket["targets"][0]["topic_id"], "voxpocket")

    def test_unmapped_topic_is_previewed_and_can_be_registered_after_approval(self):
        plan = self.router.build_plan(
            "为新量化研究工具建立独立 M2",
            [],
            mock_jev={"answers": {"route_mode": {"choice": "CREATE_NEW_M2"}, "primary_topic": {"choice": "NEW_UNMAPPED_DOMAIN"}, "has_unmapped_domain": {"noul": True}}},
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{"target_repo": "QuantLab", "sub_prompt": "建立量化研究工具 M2", "wave_order": 1, "dispatch_script": "/tmp/fake-herdr-dispatch"}]},
        )
        self.assertEqual(plan["targets"][0]["domain_status"], "NEW_DOMAIN_CANDIDATE")
        self.assertTrue(plan["new_domain_candidates"])
        preview = self.router.preview_text(plan)
        self.assertIn("topic_id", preview)
        self.assertIn("NEW_DOMAIN_CANDIDATE", preview)
        with tempfile.TemporaryDirectory() as temp:
            map_path = Path(temp) / "map.json"
            map_path.write_text((ROOT / "skills/m2-dispatcher/references/m2-domain-map.json").read_text(), encoding="utf-8")
            result = self.router.apply_plan(
                plan,
                approve=True,
                register_new_domains=True,
                domain_map_file=map_path,
                runner=lambda args, **kwargs: SimpleNamespace(returncode=0, stdout='{"ok": true, "reused_existing": false}', stderr=""),
            )
            self.assertEqual(result["registered_new_domains"], [plan["targets"][0]["topic_id"]])
            registered = self.router.load_domain_map(map_path)
            new_domain_map = json.loads(map_path.read_text(encoding="utf-8"))
            self.assertEqual(len(registered["topics"]), 33)
            new_topic = next(topic for topic in registered["topics"] if topic["topic_id"] == plan["targets"][0]["topic_id"])
            self.assertTrue(len(new_topic["keywords"]) > 0)
            self.assertEqual(len(new_domain_map["groups"]), 5)

    def test_learning_and_blog_replaces_personal_digest_topic(self):
        plan = self.router.build_plan(
            "学习量子计算并把结果写成技术博客，归档到 knowledge-vault",
            [],
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"target_repo": "Personal", "sub_prompt": "学习并写博客", "wave_order": 1}]},
        )
        self.assertEqual(plan["targets"][0]["topic_id"], "learning-and-blog")
        self.assertEqual(plan["targets"][0]["domain_status"], "MAPPED_DOMAIN")

    def _learning_sessions(self):
        return [
            {"session_id": "learn-old", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客", "status": "idle", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-old", "pane_id": "w2:p1", "workspace_id": "w2"},
            {"session_id": "learn-duplicate", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客 (old)", "status": "idle", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-duplicate", "pane_id": "w2:p2", "workspace_id": "w2"},
            {"session_id": "learn-working", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客 (active)", "status": "working", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-working", "pane_id": "w2:p3", "workspace_id": "w2"},
        ]

    def test_plan_surfaces_idle_and_duplicate_cleanup_candidates(self):
        plan = self.router.build_plan(
            "写一篇技术博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
        )
        self.assertEqual({candidate["reason"] for candidate in plan["stale_m2_candidates"]}, {"idle_existing_m2", "duplicate_m2"})
        self.assertEqual(len(plan["targets"][0]["cleanup_candidates"]), 2)
        self.assertIn("Stale / Duplicate M2 Cleanup Candidates", self.router.preview_text(plan))
        self.assertNotIn("learn-working", {candidate["session_id"] for candidate in plan["stale_m2_candidates"]})

    def test_cleanup_duplicates_closes_only_duplicate_idle_panes(self):
        plan = self.router.build_plan(
            "写一篇技术博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
        )
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w2:p1", "status": "idle", "name": "learn-old"}, {"pane_id": "w2:p2", "status": "idle", "name": "learn-duplicate"}]}), stderr="")
            if args[1:3] == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w2:p1", "agent_status": "idle", "name": "learn-old"}, {"pane_id": "w2:p2", "agent_status": "idle", "name": "learn-duplicate"}]}), stderr="")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        result = self.router.apply_plan(plan, approve=True, cleanup_duplicates=True, runner=runner)
        self.assertEqual([item["pane_id"] for item in result["cleanup_receipts"]], ["w2:p2"])
        self.assertTrue(any(cmd[-3:] == ["pane", "close", "w2:p2"] for cmd in calls))
        self.assertEqual(len([cmd for cmd in calls if cmd[1:3] == ["agent", "prompt"]]), 1)

    def test_cleanup_protects_current_pane_and_w1_p1(self):
        sessions = [
            {"session_id": "learn-w1", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客 w1", "status": "idle", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-w1", "pane_id": "w1:p1", "workspace_id": "w1"},
            {"session_id": "learn-cur", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客 cur", "status": "idle", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-cur", "pane_id": "w9:p9", "workspace_id": "w9"},
            {"session_id": "learn-safe", "topic_id": "learning-and-blog", "target_repo": "Personal", "title": "学习与写博客 safe", "status": "idle", "cwd": "/repo/Personal", "source": "herdr", "herdr_target": "learn-safe", "pane_id": "w2:p2", "workspace_id": "w2"},
        ]
        with patch.dict("os.environ", {"HERDR_PANE_ID": "w9:p9"}):
            plan = self.router.build_plan(
                "写一篇技术博客",
                sessions,
                mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
            )
            self.assertEqual([c["pane_id"] for c in plan["stale_m2_candidates"]], ["w2:p2"])
            closed_res = self.router._close_herdr_pane({"pane_id": "w9:p9"})
            self.assertTrue(closed_res["skipped"])
            self.assertEqual(closed_res["reason"], "protected_pane")
            w1_res = self.router._close_herdr_pane({"pane_id": "w1:p1"})
            self.assertTrue(w1_res["skipped"])
            self.assertEqual(w1_res["reason"], "protected_pane")

    def test_replace_stale_m2_closes_idle_panes_and_spawns_fresh_target(self):
        plan = self.router.build_plan(
            "写一篇技术博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
        )
        plan["targets"][0]["dispatch_script"] = "/tmp/fake-herdr-dispatch"
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w2:p1", "status": "idle", "name": "learn-old"}, {"pane_id": "w2:p2", "status": "idle", "name": "learn-duplicate"}]}), stderr="")
            if args[1:3] == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w2:p1", "agent_status": "idle", "name": "learn-old"}, {"pane_id": "w2:p2", "agent_status": "idle", "name": "learn-duplicate"}]}), stderr="")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        result = self.router.apply_plan(plan, approve=True, replace_stale_m2=True, runner=runner)
        self.assertEqual({item["pane_id"] for item in result["cleanup_receipts"]}, {"w2:p1", "w2:p2"})
        dispatch = next(cmd for cmd in calls if cmd[0] == "/tmp/fake-herdr-dispatch")
        self.assertTrue("--new-workspace" in dispatch or "--pane" in dispatch)

    def test_m3_boundary_guard_cli_accepts_clean_trace_and_rejects_direct_m1(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            events = Path(temp_dir) / "events.jsonl"
            events.write_text(
                json.dumps({"toolName": "emit", "role": "m3", "message": "dispatch verified conclusion to Domain M2"}) + "\n",
                encoding="utf-8",
            )
            clean = subprocess.run(
                ["python3", str(CANONICAL_ROUTER_PATH), "--check-m3-boundary", "--events-jsonl", str(events),
                 "--sub-prompt", "请把已核实结论转给通知 M2，并等待回传。", "--json"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertEqual(json.loads(clean.stdout)["code"], "M3_BOUNDARY_OK")
            events.write_text(
                json.dumps({"type": "assistant.message", "content": "M3 dispatch herdr-dispatch.sh --role team_lead directly"}) + "\n",
                encoding="utf-8",
            )
            blocked = subprocess.run(
                ["python3", str(CANONICAL_ROUTER_PATH), "--check-m3-boundary", "--events-jsonl", str(events), "--json"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(blocked.returncode, 1, blocked.stderr)
            self.assertEqual(json.loads(blocked.stdout)["code"], "M3_BOUNDARY_VIOLATION")
            self.assertEqual(json.loads(blocked.stdout)["first_violation"]["code"], "M3_BYPASS_DELEGATION_CHAIN")
            events.write_text(json.dumps({"toolName": "grep", "arguments": {"pattern": "secret", "path": "business.log"}}) + "\n", encoding="utf-8")
            direct_read = subprocess.run(
                ["python3", str(CANONICAL_ROUTER_PATH), "--check-m3-boundary", "--events-jsonl", str(events), "--json"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(direct_read.returncode, 1)
            self.assertEqual(json.loads(direct_read.stdout)["first_violation"]["code"], "M3_DIRECT_SOURCE_INVESTIGATION")

            for nested_tool in ("view", "open", "read", "grep"):
                events.write_text(
                    json.dumps({"data": {"toolName": nested_tool, "arguments": {"path": "business.log"}}}) + "\n",
                    encoding="utf-8",
                )
                nested = subprocess.run(
                    ["python3", str(CANONICAL_ROUTER_PATH), "--check-m3-boundary", "--events-jsonl", str(events), "--json"],
                    cwd=ROOT, text=True, capture_output=True, check=False,
                )
                self.assertEqual(nested.returncode, 1, nested.stdout)
                self.assertEqual(json.loads(nested.stdout)["first_violation"]["code"], "M3_DIRECT_SOURCE_INVESTIGATION")

            for metadata_tool in ("view", "open", "read", "search"):
                events.write_text(
                    json.dumps({"data": {"toolName": metadata_tool, "arguments": {"path": "handoff/TIA-463/plan.json"}}}) + "\n",
                    encoding="utf-8",
                )
                metadata = subprocess.run(
                    ["python3", str(CANONICAL_ROUTER_PATH), "--check-m3-boundary", "--events-jsonl", str(events), "--json"],
                    cwd=ROOT, text=True, capture_output=True, check=False,
                )
                self.assertEqual(metadata.returncode, 0, metadata.stdout)
                self.assertEqual(json.loads(metadata.stdout)["code"], "M3_BOUNDARY_OK")

    def test_cindy_cli_plan_and_apply_reuse_runtime_advisor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "plan.json"
            plan_cmd = [
                "python3", str(CANONICAL_ROUTER_PATH), "--plan", "--message", "先讨论通知开关方案，不改代码",
                "--transport", "cindy", "--no-herdr", "--no-dsh", "--mock-jev-json", "{}",
                "--mock-cindy-mcp-json", '{"list_sessions":{"ok":true,"sessions":[]}}',
                "--plan-out", str(plan_path), "--json",
            ]
            planned = subprocess.run(plan_cmd, cwd=ROOT, text=True, capture_output=True, check=False)
            self.assertEqual(planned.returncode, 0, planned.stderr)
            planned_payload = json.loads(planned.stdout)
            self.assertEqual(planned_payload["cindy_runtime_advisor"]["adapter"], "cindy_helper.send_to_session")
            applied = subprocess.run(
                [
                    "python3", str(CANONICAL_ROUTER_PATH), "--apply", "--plan-file", str(plan_path), "--approve",
                    "--transport", "cindy", "--no-sync-linear", "--no-supervision", "--no-routine", "--json",
                    "--mock-cindy-mcp-json", '{"list_tools":{"send_to_session":{"ok":true}},"send_to_session":{"ok":true,"session_id":"cindy-m2-test"}}',
                ], cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual(json.loads(applied.stdout)["cindy_runtime_advisor"]["phase"], "apply")

    def test_cli_plan_outputs_json_without_dispatch_or_temp_markdown(self):
        fixture = {"agents": [{"name": "alpha-m2-r1", "agent_status": "working", "repo": "alpha"}]}
        with tempfile.TemporaryDirectory() as temp:
            fixture_path = Path(temp) / "agents.json"
            fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
            result = subprocess.run([
                str(ROUTER_PATH), "--plan", "--message", "inspect alpha", "--herdr-json", str(fixture_path),
                "--no-dsh", "--json",
                "--mock-jev-json", json.dumps({"route": "ROUTE_SINGLE", "targets": [{"target_repo": "alpha"}]}),
            ], capture_output=True, text=True, check=False)
            self.assertEqual(list(Path(temp).glob("*.md")), [])
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertIn("preview_markdown", payload)
        self.assertFalse(payload["approval"]["approved"])

    def test_apply_requires_explicit_approve_flag_even_if_plan_claims_approved(self):
        plan = self.router.build_plan(
            "send work",
            [],
            mock_jev={"route": "ROUTE_SINGLE", "targets": [{"target_repo": "first", "sub_prompt": "first prompt", "wave_order": 1}]},
            transport="stdout",
        )
        plan["approval"]["approved"] = True
        with self.assertRaisesRegex(self.router.RouterError, "approval"):
            self.router.apply_plan(plan, approve=False)

    def test_stdout_transport_simulates_cleanup_without_side_effects(self):
        plan = self.router.build_plan(
            "写一篇技术博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
            transport="stdout",
        )
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with tempfile.TemporaryDirectory() as temp:
            map_path = Path(temp) / "map.json"
            original_map = (ROOT / "skills/m2-dispatcher/references/m2-domain-map.json").read_text(encoding="utf-8")
            map_path.write_text(original_map, encoding="utf-8")
            result = self.router.apply_plan(
                plan,
                approve=True,
                cleanup_duplicates=True,
                register_new_domains=True,
                domain_map_file=map_path,
                transport="auto",
                runner=runner,
            )
            self.assertEqual(calls, [])
            self.assertTrue(result["cleanup_receipts"][0]["simulated"])
            self.assertFalse(result["receipts"][0]["created"])
            self.assertEqual(map_path.read_text(encoding="utf-8"), original_map)

    def test_cleanup_revalidates_live_status_and_skips_pane_that_became_working(self):
        plan = self.router.build_plan(
            "写一篇技术博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1}]},
        )
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w2:p2", "status": "working", "name": "learn-duplicate"}]}), stderr="")
            if args[1:3] == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w2:p2", "agent_status": "working", "name": "learn-duplicate"}]}), stderr="")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        result = self.router.apply_plan(plan, approve=True, cleanup_duplicates=True, runner=runner)
        self.assertTrue(result["cleanup_receipts"][0]["skipped"])
        self.assertIn("pane_not_idle", result["cleanup_receipts"][0]["reason"])
        self.assertFalse(any(cmd[1:3] == ["pane", "close"] for cmd in calls))

        empty_res = self.router.apply_plan(
            plan,
            approve=True,
            cleanup_duplicates=True,
            runner=lambda args, **kwargs: (
                SimpleNamespace(returncode=1, stdout="", stderr="err")
                if args[1:3] in (["pane", "list"], ["agent", "list"])
                else SimpleNamespace(returncode=0, stdout="ok", stderr="")
            ),
        )
        self.assertTrue(empty_res["cleanup_receipts"][0]["skipped"])
        self.assertEqual(empty_res["cleanup_receipts"][0]["reason"], "revalidation_inventory_unavailable")

        missing_pane_res = self.router.apply_plan(
            plan,
            approve=True,
            cleanup_duplicates=True,
            runner=lambda args, **kwargs: (
                SimpleNamespace(returncode=1, stdout="", stderr="err")
                if args[1:3] == ["pane", "list"]
                else SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"name": "learn-duplicate", "agent_status": "idle"}]}), stderr="")
                if args[1:3] == ["agent", "list"]
                else SimpleNamespace(returncode=0, stdout="ok", stderr="")
            ),
        )
        self.assertTrue(missing_pane_res["cleanup_receipts"][0]["skipped"])
        self.assertEqual(missing_pane_res["cleanup_receipts"][0]["reason"], "pane_identity_changed")

    def test_topic_routing_prefers_exact_topic_id_and_excludes_shared_repo_stem_conflicts(self):
        sessions = [
            {"session_id": "notification", "topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "title": "Sapphire Notification Center", "status": "idle", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "notification", "pane_id": "w1:p2", "workspace_id": "w1"},
            {"session_id": "china", "topic_id": "sapphire-china-bugs", "target_repo": "bing-growth-sapphire-app", "title": "Sapphire China Bugs", "status": "working", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "china", "pane_id": "w1:p3", "workspace_id": "w1"},
        ]
        plan = self.router.build_plan(
            "检查 Sapphire Notification 推送开关",
            sessions,
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [
                {"topic_id": "sapphire-notification", "session_id": "china", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "检查推送开关", "wave_order": 1},
            ]},
        )
        self.assertEqual(plan["targets"][0]["session_id"], "china")

        unrelated_single = self.router.build_plan(
            "检查 Sapphire Notification 推送开关",
            [{"session_id": "unrelated", "target_repo": "bing-growth-sapphire-app", "title": "Sapphire General", "status": "working", "cwd": "/repo/bing-growth-sapphire-app", "source": "herdr", "herdr_target": "unrelated", "pane_id": "w1:p4", "workspace_id": "w1"}],
            mock_magpie={"route": "ROUTE_SINGLE", "targets": [
                {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "检查推送开关", "wave_order": 1},
            ]},
        )
        self.assertEqual(unrelated_single["targets"][0]["m2_status"], "NEW_M2")

    def test_offline_deterministic_fallback_uses_checked_in_domain_map(self):
        with patch.object(self.router, "_request_magpie", side_effect=OSError("offline")), patch.object(self.router, "_jev_decision", return_value=None):
            plan = self.router.build_plan("先让 AIDash 检查指标，然后让 VoxPocket 修复语音输入", [])
        self.assertEqual([(t["topic_id"], t["target_repo"], t["wave_order"], t["domain_status"]) for t in plan["targets"]], [
            ("aidash-aidata", "AIDash", 1, "MAPPED_DOMAIN"),
            ("voxpocket", "VoxPocket", 2, "MAPPED_DOMAIN"),
        ])

    def test_conflicting_jev_single_route_does_not_truncate_multi_target_decomposition(self):
        plan = self.router.build_plan(
            "同时更新 AIDash 和 VoxPocket",
            [],
            mock_jev={"answers": {"route_mode": {"choice": "ROUTE_SINGLE"}}},
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"target_repo": "AIDash", "sub_prompt": "更新 AIDash", "wave_order": 1},
                {"target_repo": "VoxPocket", "sub_prompt": "更新 VoxPocket", "wave_order": 2},
            ]},
        )
        self.assertEqual(plan["decision"]["route"], "ROUTE_CROSS_SESSION")
        self.assertEqual(len(plan["targets"]), 2)

    def test_new_m2_herdr_uses_distinct_topic_agent_names_and_auto_transport_resolves_adapter(self):
        plan = self.router.build_plan(
            "同时新建 Sapphire Notification、Sapphire China Bugs 与两个 QuantLab 新话题会话",
            [],
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "通知任务", "wave_order": 1, "dispatch_script": "/tmp/fake-herdr-dispatch"},
                {"topic_id": "sapphire-china-bugs", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "中国区任务", "wave_order": 1, "dispatch_script": "/tmp/fake-herdr-dispatch"},
                {"topic_id": "new-topic-quantlab-risk", "target_repo": "QuantLab", "sub_prompt": "风控任务", "wave_order": 1, "dispatch_script": "/tmp/fake-herdr-dispatch"},
                {"topic_id": "new-topic-quantlab-trading", "target_repo": "QuantLab", "sub_prompt": "交易任务", "wave_order": 1, "dispatch_script": "/tmp/fake-herdr-dispatch"},
            ]},
        )
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout='{"ok": true, "reused_existing": false}', stderr="")

        result = self.router.apply_plan(plan, approve=True, runner=runner)
        names = [receipt["target"] for receipt in result["receipts"]]
        self.assertEqual(len(set(names)), 4)
        self.assertTrue(all(receipt["method"] == "herdr-dispatch" for receipt in result["receipts"]))
        self.assertTrue(all(receipt["created"] for receipt in result["receipts"]))

    def test_personal_m2_assistant_skill_links_resolve(self):
        skill_md = ROOT / "skills" / "personal-m2-assistant" / "SKILL.md"
        text = skill_md.read_text(encoding="utf-8")
        import re
        links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
        self.assertTrue(links)
        for rel in links:
            self.assertTrue((skill_md.parent / rel).resolve().exists(), f"broken link in personal-m2-assistant/SKILL.md: {rel}")

    def test_mixed_transport_plan_preserves_per_target_stdout_isolation(self):
        plan = self.router.build_plan(
            "同时处理学习和 AIDash",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "写博客", "wave_order": 1, "transport": "stdout"},
                {"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "看指标", "wave_order": 2, "transport": "herdr", "dispatch_script": "/tmp/fake-herdr-dispatch"},
            ]},
        )
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout='{"ok": true, "reused_existing": false}', stderr="")

        result = self.router.apply_plan(plan, approve=True, replace_stale_m2=True, runner=runner)
        self.assertTrue(all(item["simulated"] for item in result["cleanup_receipts"]))
        self.assertEqual(result["receipts"][0]["method"], "stdout")
        self.assertEqual(result["receipts"][1]["method"], "herdr-dispatch")
        self.assertFalse(any(cmd[1:3] == ["pane", "close"] for cmd in calls))

    def test_custom_domain_map_multi_topic_singleton_guard_and_long_topic_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            custom_map_path = Path(temp) / "custom-map.json"
            base_map = json.loads((ROOT / "skills/personal-m2-assistant/references/m2-domain-map.json").read_text(encoding="utf-8"))
            base_map["groups"].append({
                "group": "quant",
                "title": "Quant",
                "topics": [
                    {"topic_id": "quantlab-risk", "title": "QuantLab Risk", "target_repo": "QuantLab", "cwd": "~/Development/QuantLab", "keywords": ["风控"], "aliases": []},
                    {"topic_id": "quantlab-trading", "title": "QuantLab Trading", "target_repo": "QuantLab", "cwd": "~/Development/QuantLab", "keywords": ["交易"], "aliases": []},
                ],
            })
            custom_map_path.write_text(json.dumps(base_map, ensure_ascii=False, indent=2), encoding="utf-8")
            unrelated_plan = self.router.build_plan(
                "检查 QuantLab 风控",
                [{"session_id": "ql-general", "target_repo": "QuantLab", "title": "QuantLab General", "status": "working", "cwd": "/repo/QuantLab", "source": "herdr", "herdr_target": "ql-general", "pane_id": "w8:p1", "workspace_id": "w8"}],
                domain_map_file=custom_map_path,
                mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "quantlab-risk", "target_repo": "QuantLab", "sub_prompt": "检查风控", "wave_order": 1}]},
            )
            self.assertEqual(unrelated_plan["targets"][0]["m2_status"], "NEW_M2")

        name_a = self.router._new_herdr_agent_name({"topic_id": "new-topic-quantlab-portfolio-analysis-risk", "target_repo": "QuantLab"})
        name_b = self.router._new_herdr_agent_name({"topic_id": "new-topic-quantlab-portfolio-analysis-trading", "target_repo": "QuantLab"})
        self.assertNotEqual(name_a, name_b)
        self.assertLessEqual(len(name_a), 32)
        self.assertLessEqual(len(name_b), 32)

        unreg_conflict = self.router.build_plan(
            "QuantLab 交易",
            [{"session_id": "ql-risk", "topic_id": "new-topic-quantlab-risk", "target_repo": "QuantLab", "title": "QuantLab Risk", "status": "idle", "cwd": "/repo/QuantLab", "source": "herdr", "herdr_target": "ql-risk", "pane_id": "w8:p2", "workspace_id": "w8"}],
            targets_json=[{"topic_id": "new-topic-quantlab-trading", "target_repo": "QuantLab", "sub_prompt": "执行交易策略", "wave_order": 1}],
        )
        self.assertEqual(unreg_conflict["targets"][0]["m2_status"], "NEW_M2")
        self.assertEqual(unreg_conflict["stale_m2_candidates"], [])

        plan_risk = self.router.build_plan(
            "QuantLab 风控",
            [],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{"target_repo": "QuantLab", "sub_prompt": "处理风控", "wave_order": 1}]},
        )
        plan_trading = self.router.build_plan(
            "QuantLab 交易",
            [],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{"target_repo": "QuantLab", "sub_prompt": "执行交易策略", "wave_order": 1}]},
        )
        self.assertNotEqual(plan_risk["targets"][0]["topic_id"], plan_trading["targets"][0]["topic_id"])
        self.assertNotEqual(
            self.router._new_herdr_agent_name(plan_risk["targets"][0]),
            self.router._new_herdr_agent_name(plan_trading["targets"][0]),
        )

        en_risk = self.router.build_plan(
            "QuantLab risk dashboard",
            [],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{"target_repo": "QuantLab", "sub_prompt": "Implement the risk dashboard", "wave_order": 1}]},
        )
        en_trading = self.router.build_plan(
            "QuantLab trading dashboard",
            [],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{"target_repo": "QuantLab", "sub_prompt": "Implement the trading dashboard", "wave_order": 1}]},
        )
        self.assertNotEqual(en_risk["targets"][0]["topic_id"], en_trading["targets"][0]["topic_id"])
        self.assertNotEqual(
            self.router._new_herdr_agent_name(en_risk["targets"][0]),
            self.router._new_herdr_agent_name(en_trading["targets"][0]),
        )

    def test_default_model_context_and_tilde_cwd_expansion_across_pipeline(self):
        domain_map = self.router.load_domain_map()
        for topic in domain_map["topics"]:
            self.assertFalse(topic["cwd"].startswith("~"), f"unexpanded cwd in domain map: {topic}")
            self.assertTrue(topic["cwd"].startswith("/"))

        normalized = self.router.normalize_session({
            "session_id": "s1",
            "name": "aidash-m2-r1",
            "agent_status": "idle",
            "cwd": "~/Development/AIDash",
            "is_m2": True,
        }, "herdr")
        self.assertIsNotNone(normalized)
        self.assertEqual(normalized["cwd"], str(Path("~/Development/AIDash").expanduser()))

        with tempfile.TemporaryDirectory() as temp:
            preview_path = Path(temp) / "plan-preview.md"
            plan = self.router.build_plan(
                "在 AIDash 和新项目 AlphaX 中分别检查状态",
                [],
                mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                    {"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "检查 AIDash", "wave_order": 1, "dispatch_script": "/bin/echo"},
                    {"topic_id": "NEW_UNMAPPED_DOMAIN", "target_repo": "AlphaX", "cwd": "~/Development/AlphaX", "sub_prompt": "初始化 AlphaX", "wave_order": 2, "dispatch_script": "/bin/echo"},
                ]},
                preview_md_file=preview_path,
            )
            self.assertEqual(plan["default_model"], "gemini-4-argon")
            self.assertEqual(plan["default_context"], "long_context")
            self.assertEqual(plan["default_model_label"], "Gemini 4 Argon · 983K context")
            for target in plan["targets"]:
                self.assertEqual(target["model"], "gemini-4-argon")
                self.assertEqual(target["context"], "long_context")
                self.assertEqual(target["model_label"], "Gemini 4 Argon · 983K context")
                self.assertFalse(target["cwd"].startswith("~"))
                self.assertTrue(target["cwd"].startswith("/"))

            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                return SimpleNamespace(returncode=0, stdout='{"ok": true, "reused_existing": false, "pane_id": "w9:p1"}', stderr="")

            result = self.router.apply_plan(plan, approve=True, plan_file=Path(temp) / "plan.json", runner=runner)
            dispatch_calls = [call for call in calls if "--cwd" in call]
            self.assertEqual(len(dispatch_calls), 2)
            for call_args, receipt in zip(dispatch_calls, result["receipts"]):
                self.assertIn("--cwd", call_args)
                cwd_arg = call_args[call_args.index("--cwd") + 1]
                self.assertFalse(cwd_arg.startswith("~"))
                self.assertEqual( call_args[-5:], ["--", "--model", "gemini-4-argon", "--context", "long_context"])
                self.assertEqual(receipt["model"], "gemini-4-argon")
                self.assertEqual(receipt["context"], "long_context")
                self.assertEqual(receipt["model_label"], "Gemini 4 Argon · 983K context")
                self.assertEqual(receipt["cwd"], cwd_arg)
            self.assertEqual(result["watchdog_copilot_cli"]["mode"], "async")
            self.assertTrue(result["watchdog_copilot_cli"]["detach"])
            self.assertEqual(result["watchdog_copilot_cli"]["shellId"], f"watch-m2-{plan['plan_id']}")
            self.assertIn("--watch", result["watchdog_cmd"])

        dsh_calls = []

        def dsh_poster(url, payload, **kwargs):
            dsh_calls.append((url, payload))
            if url.endswith("/create-session"):
                return {"ok": True, "session": {"sessionId": "dsh-new-1"}}
            return {"ok": True}

        dsh_plan = {
            "schema_version": 1,
            "plan_id": "m2p-dsh",
            "approval": {"approved": False},
            "targets": [{
                "target_repo": "BetaRepo",
                "m2_status": "NEW_M2",
                "transport": "dsh",
                "base_url": "http://dsh.test",
                "cwd": "~/Development/BetaRepo",
                "sub_prompt": "start beta",
                "wave_order": 1,
            }],
        }
        dsh_res = self.router.apply_plan(dsh_plan, approve=True, poster=dsh_poster)
        self.assertEqual(dsh_calls[0][1]["cwd"], str(Path("~/Development/BetaRepo").expanduser()))
        self.assertEqual(dsh_res["receipts"][0]["cwd"], str(Path("~/Development/BetaRepo").expanduser()))

    def test_plan_renders_linear_markdown_and_terminal_preview_without_orca_or_temp_md(self):
        plan = self.router.build_plan(
            "先检查通知开关，再写学习博客",
            self._learning_sessions(),
            mock_magpie={"route": "ROUTE_CROSS_SESSION", "targets": [
                {"topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "sub_prompt": "检查通知开关详情\n包含多行说明", "rag_context_hint": "upstream-notif-hint", "wave_order": 1},
                {"topic_id": "learning-and-blog", "target_repo": "Personal", "sub_prompt": "整理学习博客", "wave_order": 2},
            ]},
        )
        self.assertNotIn("preview_markdown_path", plan)
        self.assertNotIn("preview_open", plan)
        markdown = plan["preview_markdown"]
        self.assertIn(f"# M2 Dispatch Plan · {plan['plan_id']} (ROUTE_CROSS_SESSION)", markdown)
        self.assertIn("Gemini 4 Argon · 983K context", markdown)
        self.assertIn("检查通知开关详情\n包含多行说明", markdown)
        self.assertIn("upstream-notif-hint", markdown)
        self.assertIn("## Stale / Duplicate M2 Cleanup Candidates", markdown)
        terminal = self.router.preview_text(plan)
        self.assertIn("wave | topic_id | space", terminal)
        self.assertIn("检查通知开关详情", terminal)
        self.assertIn("rag_context_hint: upstream-notif-hint", terminal)
        self.assertIn("upstream-notif-hint", markdown)

        with tempfile.TemporaryDirectory() as temp:
            explicit_path = Path(temp) / "linear-preview.md"
            exported = self.router.build_plan(
                "检查 AIDash",
                [],
                mock_magpie={"route": "ROUTE_SINGLE", "targets": [{"target_repo": "AIDash", "sub_prompt": "check", "wave_order": 1}]},
                preview_md_file=explicit_path,
            )
            self.assertTrue(explicit_path.is_file())
            self.assertEqual(exported["preview_markdown"], explicit_path.read_text(encoding="utf-8"))

    def test_watch_auto_unblocks_safe_allow_dialogs_and_settles_on_idle(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-watch-allow",
            "targets": [
                {
                    "wave_order": 1,
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "herdr_target": "m2-aidash-r1",
                    "pane_id": "w5:p1",
                    "transport": "herdr",
                    "cwd": "~/Development/AIDash",
                },
                {
                    "wave_order": 2,
                    "topic_id": "learning-and-blog",
                    "target_repo": "Personal",
                    "herdr_target": "m2-personal-r1",
                    "pane_id": "w6:p1",
                    "transport": "herdr",
                    "cwd": "~/Development/Personal",
                },
            ],
        }
        poll_state = {"step": 0}
        sent_keys = []

        def runner(args, **kwargs):
            cmd = args[1:3]
            step = poll_state["step"]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:pane:list", "result": {"panes": [
                    {"pane_id": "w5:p1", "name": "m2-aidash-r1"},
                    {"pane_id": "w6:p1", "name": "m2-personal-r1"},
                ]}}), stderr="")
            if cmd == ["agent", "list"]:
                if step == 0:
                    # Target 1 blocked on Allow path access, Target 2 blocked on Curate Memory
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:agent:list", "result": {"agents": [
                        {"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": "blocked", "completion_seq": 1},
                        {"pane_id": "w6:p1", "name": "m2-personal-r1", "agent_status": "needs_input", "completion_seq": 1},
                    ]}}), stderr="")
                if step == 1:
                    # Target 1 blocked on Confirm folder trust, Target 2 blocked on whitelisted CMD_CONFIRM
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:agent:list", "result": {"agents": [
                        {"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": "blocked", "completion_seq": 1},
                        {"pane_id": "w6:p1", "name": "m2-personal-r1", "agent_status": "blocked", "completion_seq": 1},
                    ]}}), stderr="")
                return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:agent:list", "result": {"agents": [
                    {"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": "idle", "completion_seq": 2},
                    {"pane_id": "w6:p1", "name": "m2-personal-r1", "agent_status": "idle", "completion_seq": 2},
                ]}}), stderr="")
            if cmd == ["agent", "read"]:
                target_name = args[3]
                if step == 0:
                    if target_name == "m2-aidash-r1":
                        return SimpleNamespace(returncode=0, stdout=(
                            "Allow path access to ~/Development/AIDash/aidata?\n"
                            "❯ 1. Yes\n"
                            "  2. Yes, and remember for the rest of the session\n"
                        ), stderr="")
                    return SimpleNamespace(returncode=0, stdout="Curate Memory: store_memory entry?\n❯ 1. Allow\n", stderr="")
                if step == 1:
                    if target_name == "m2-aidash-r1":
                        return SimpleNamespace(returncode=0, stdout="Confirm folder trust: Do you trust the files in this folder ~/Development/AIDash?\n❯ Yes, I trust\n", stderr="")
                    return SimpleNamespace(returncode=0, stdout=(
                        "CMD_CONFIRM: Do you want to run command?\n"
                        "Command: git status\n"
                        "❯ 1. Run once\n"
                        "  2. Always allow for this session\n"
                    ), stderr="")
                return SimpleNamespace(returncode=0, stdout=f"{target_name} completed all checks.", stderr="")
            if cmd == ["agent", "send-keys"]:
                sent_keys.append(args[3:])
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(f"unexpected command: {args}")

        def sleep_fn(_):
            poll_state["step"] += 1

        apply_receipt = {
            "ok": True,
            "plan_id": "m2p-watch-allow",
            "approved": True,
            "receipts": [
                {"wave_order": 1, "topic_id": "aidash-aidata", "target_repo": "AIDash", "ok": True, "method": "herdr-dispatch", "target": "m2-aidash-r1", "pane_id": "w5:p1"},
                {"wave_order": 2, "topic_id": "learning-and-blog", "target_repo": "Personal", "ok": True, "method": "herdr-dispatch", "target": "m2-personal-r1", "pane_id": "w6:p1"},
            ],
        }
        watch_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=apply_receipt,
            interval=0.01,
            max_wait=10.0,
            max_polls=5,
            herdr_bin="herdr",
            runner=runner,
            sleep_fn=sleep_fn,
        )
        self.assertTrue(watch_res["ok"])
        self.assertTrue(watch_res["auto_unblock_enabled"])
        self.assertFalse(watch_res["passive_only"])
        self.assertTrue(watch_res["all_settled"])
        self.assertFalse(watch_res["needs_owner_attention"])
        self.assertEqual(sent_keys, [
            ["m2-aidash-r1", "enter"],
            ["m2-personal-r1", "enter"],
            ["m2-aidash-r1", "enter"],
            ["m2-personal-r1", "enter"],
        ])
        aidash_report = watch_res["targets"][0]
        personal_report = watch_res["targets"][1]
        self.assertEqual([u["kind"] for u in aidash_report["auto_unblocked"]], ["allow_path_access", "confirm_folder_trust"])
        self.assertEqual([u["kind"] for u in personal_report["auto_unblocked"]], ["curate_memory", "whitelisted_cmd_confirm"])
        self.assertIn("completed all checks", aidash_report["visible_summary"])

    def test_watch_rejects_path_traversal_symlink_escape_and_unsafe_commands(self):
        safe_roots = self.router._safe_roots_for_target("~/Development/AIDash")
        self.assertFalse(self.router._path_is_under_safe_roots("~/Development/AIDash/../../.ssh/id_rsa", safe_roots))
        self.assertFalse(self.router._path_is_under_safe_roots("/tmp/../etc/passwd", safe_roots))
        self.assertTrue(self.router._path_is_under_safe_roots("~/Development/AIDash/aidata", safe_roots))

        # S1: Spaced/quoted/Unicode paths and symlinks inside a safe root pointing outside roots
        dev_root = Path("~/Development").expanduser()
        dev_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(dev_root)) as temp:
            spaced_link = Path(temp) / "review link"
            spaced_link.symlink_to("/etc")
            unicode_outside = "/etc/配置 机密/secret.txt"
            safe_spaced_dir = Path(temp) / "safe 文件夹"
            safe_spaced_dir.mkdir(parents=True, exist_ok=True)
            temp_safe_roots = [*safe_roots, str(Path(temp))]

            # Complete path extracted including space: <temp>/review link -> symlink to /etc -> rejected!
            extracted_spaced = self.router._extract_single_dialog_path(f'Allow path access to "{spaced_link}"?')
            self.assertEqual(extracted_spaced, str(spaced_link))
            self.assertFalse(self.router._path_is_under_safe_roots(extracted_spaced, temp_safe_roots))

            sent_for_symlink = []
            res_symlink = self.router._classify_and_unblock_dialog(
                f"Allow path access to {spaced_link}?\n❯ 1. Yes\n",
                target_ref="m2-test-r1",
                target_cwd=str(Path(temp)),
                live_status="blocked",
                auto_unblock_enabled=True,
                runner=lambda args, **kw: (sent_for_symlink.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
            )
            self.assertEqual(res_symlink["action"], "owner_decision")
            self.assertEqual(sent_for_symlink, [])

            res_unicode_outside = self.router._classify_and_unblock_dialog(
                f'Allow path access to "{unicode_outside}"?\n❯ 1. Yes\n',
                target_ref="m2-test-r1",
                target_cwd="~/Development/AIDash",
                live_status="blocked",
                auto_unblock_enabled=True,
                runner=lambda args, **kw: (sent_for_symlink.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
            )
            self.assertEqual(res_unicode_outside["action"], "owner_decision")
            self.assertEqual(sent_for_symlink, [])

            # Multi-path or wildcard dialog must be rejected
            res_multi = self.router._classify_and_unblock_dialog(
                f"Allow path access to {safe_spaced_dir} /etc/passwd?\n❯ 1. Yes\n",
                target_ref="m2-test-r1",
                target_cwd="~/Development/AIDash",
                live_status="blocked",
                auto_unblock_enabled=True,
                runner=lambda args, **kw: (sent_for_symlink.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
            )
            self.assertEqual(res_multi["action"], "owner_decision")
            self.assertEqual(sent_for_symlink, [])

            # Safe spaced/Unicode directory is extracted intact and allowed when under safe roots
            extracted_safe_unicode = self.router._extract_single_dialog_path(f'Allow path access to "{safe_spaced_dir}"?')
            self.assertEqual(extracted_safe_unicode, str(safe_spaced_dir))
            self.assertTrue(self.router._path_is_under_safe_roots(extracted_safe_unicode, temp_safe_roots))

        # S2: Unsafe command strings and argument forms must never be whitelisted
        unsafe_cmds = [
            "ls & bash -c id",
            "git status && python3 --version",
            "git status | head -n 5",
            "git status > ~/.ssh/authorized_keys",
            "git status >> /tmp/out",
            "git clean -fd",
            "git branch review-created",
            "git branch -D feat/x",
            "git branch -m old new",
            "git checkout main",
            "git switch main",
            "git stash",
            "git tag v1",
            "git config user.name x",
            "git apply patch.diff",
            "git cherry-pick abc",
            "git -c core.pager=sh status",
            "gh repo delete owner/repo --yes",
            "gh pr merge 123",
            "gh pr view 123 --web",
            "gh api -X POST /repos/o/r/issues",
            "herdr agent send-keys w1:p1 enter",
            "herdr agent prompt w1:p1 hi",
            "herdr pane close w2:p1",
            "herdr server stop",
            "orca file open /etc/passwd --focus",
            "orca file open /tmp/m2-plan-test.md",
            "orca file open /tmp/m2-plan-test.md --focus",
            "python3 -c 'import os'",
            "python3 -m http.server",
            "python3 arbitrary_script.py",
            "env FOO=1 bash -c id",
            "FOO=1 git status",
            "find . -fprint /tmp/x",
            "find . -exec id {} +",
            "rg --pre=sh foo",
            "jq -f /etc/passwd .",
        ]
        for bad_cmd in unsafe_cmds:
            with self.subTest(bad_cmd=bad_cmd):
                self.assertFalse(self.router._is_whitelisted_command(bad_cmd), f"unsafe command falsely whitelisted: {bad_cmd}")

        # Legitimate single-line read-only commands must be whitelisted
        safe_cmds = [
            "git status",
            "git --no-pager diff --stat",
            "git log -n 5 --oneline",
            "git branch --show-current",
            "git branch -a",
            "git branch -r",
            "git branch --list",
            "git worktree list",
            "gh pr view 127",
            "gh pr checks 127",
            "gh run list",
            "gh issue list",
            "herdr agent list",
            "herdr pane list",
            "herdr workspace list",
            "herdr agent get m2-aidash-r1",
            "herdr agent read m2-aidash-r1 --source visible --lines 40",
            "herdr agent wait m2-aidash-r1 --timeout 60000",
            "python3 --version",
            "python3 -m unittest scripts/test_m2_router.py",
            "env",
            "ls -la",
        ]
        for good_cmd in safe_cmds:
            with self.subTest(good_cmd=good_cmd):
                self.assertTrue(self.router._is_whitelisted_command(good_cmd), f"safe command rejected: {good_cmd}")

        # S2: Multiline command confirmation (`Command: git status` followed by trailing `touch /tmp/pwn`) must reject whole block
        multiline_cmd_dialog = (
            "CMD_CONFIRM: Do you want to run command?\n"
            "Command: git status\n"
            "touch /tmp/pwn\n"
            "❯ 1. Run once\n"
        )
        sent_multiline = []
        multiline_res = self.router._classify_and_unblock_dialog(
            multiline_cmd_dialog,
            target_ref="m2-multi-cmd",
            target_cwd="~/Development/AIDash",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent_multiline.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(multiline_res["action"], "owner_decision")
        self.assertEqual(multiline_res["kind"], "non_whitelisted_cmd")
        self.assertEqual(sent_multiline, [])

        # S3: Completed CMD_CONFIRM in scrollback followed by "Proceed with deployment?" must never send keys
        stale_scrollback_then_business = (
            "CMD_CONFIRM\n"
            "Command: git status\n"
            "Completed.\n"
            "Proceed with deployment?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
        )
        sent_stale = []
        stale_res = self.router._classify_and_unblock_dialog(
            stale_scrollback_then_business,
            target_ref="m2-stale-r1",
            target_cwd="~/Development/AIDash",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent_stale.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(stale_res["action"], "owner_decision")
        self.assertEqual(stale_res["blocked_reason"], "owner_decision_required")
        self.assertEqual(sent_stale, [])

        # S3: Non-blocked live_status (idle/working) must never trigger send-keys even if visible text has a dialog
        idle_res = self.router._classify_and_unblock_dialog(
            "CMD_CONFIRM: Do you want to run command?\nCommand: git status\n❯ 1. Run once\n",
            target_ref="m2-idle-r1",
            target_cwd="~/Development/AIDash",
            live_status="idle",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent_stale.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(idle_res["action"], "none")
        self.assertEqual(sent_stale, [])

        # Verify no-path folder trust fails closed when target_cwd is outside baseline roots
        no_path_outside = self.router._classify_and_unblock_dialog(
            "Confirm folder trust: Do you trust the files in this folder?\n❯ Yes, I trust",
            target_ref="m2-untrusted-r1",
            target_cwd="/etc/untrusted",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        self.assertEqual(no_path_outside["action"], "owner_decision")
        self.assertEqual(no_path_outside["blocked_reason"], "owner_decision_required")

    def test_watch_passive_without_verified_apply_receipt_and_exact_identity_binding(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-auth-check",
            "targets": [{
                "wave_order": 1,
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "herdr_target": "m2-aidash-old",
                "pane_id": "w5:p1",
                "transport": "herdr",
                "cwd": "~/Development/AIDash",
            }],
        }
        sent_keys = []

        def blocked_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:pane:list", "result": {"panes": [{"pane_id": "w5:p1", "name": "m2-aidash-old"}]}}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"id": "cli:agent:list", "result": {"agents": [{"pane_id": "w5:p1", "name": "m2-aidash-old", "agent_status": "blocked"}]}}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="CMD_CONFIRM: Confirm command\nCommand: git status\n❯ 1. Run once\n", stderr="")
            if cmd == ["agent", "send-keys"]:
                sent_keys.append(args)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(args)

        # 1) No apply_receipt -> passive mode only, never sends keys even on safe git status dialog
        no_receipt_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=None,
            interval=0.01,
            max_wait=1.0,
            max_polls=1,
            runner=blocked_runner,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(sent_keys, [])
        self.assertFalse(no_receipt_res["auto_unblock_enabled"])
        self.assertTrue(no_receipt_res["passive_only"])
        self.assertTrue(no_receipt_res["needs_owner_attention"])
        self.assertEqual(no_receipt_res["targets"][0]["blocked_reason"], "passive_watch_no_verified_apply_receipt")

        # 2) Mismatched plan_id or unapproved receipt -> passive mode only
        for bad_receipt in (
            {"ok": True, "approved": False, "plan_id": "m2p-auth-check", "receipts": [{"ok": True, "method": "herdr-dispatch", "target": "m2-aidash-old"}]},
            {"ok": True, "approved": True, "plan_id": "m2p-other-plan", "receipts": [{"ok": True, "method": "herdr-dispatch", "target": "m2-aidash-old"}]},
        ):
            res_bad = self.router.watch_dispatched_m2(
                plan,
                apply_receipt=bad_receipt,
                interval=0.01,
                max_wait=1.0,
                max_polls=1,
                runner=blocked_runner,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(sent_keys, [])
            self.assertFalse(res_bad["auto_unblock_enabled"])

        # 3) F2: apply_plan persists apply_receipt_path, includes --apply-receipt-file in watchdog_cmd,
        # and watch_dispatched_m2 binds exact replaced Herdr target + newly created dsh session ID (no repo fallback)
        with tempfile.TemporaryDirectory() as temp:
            receipt_file = Path(temp) / "apply-receipt.json"
            multi_plan = {
                "schema_version": 1,
                "plan_id": "m2p-f2-bind",
                "approval": {"approved": False},
                "targets": [
                    {
                        "wave_order": 1,
                        "topic_id": "learning-and-blog",
                        "target_repo": "Personal",
                        "m2_status": "EXISTING_M2",
                        "session_id": "learn-stale",
                        "herdr_target": "learn-stale",
                        "pane_id": "w2:p1",
                        "transport": "herdr",
                        "cwd": "~/Development/Personal",
                        "dispatch_script": "/bin/fake-herdr-dispatch",
                        "cleanup_candidates": [{"session_id": "learn-stale", "pane_id": "w2:p1", "reason": "idle_existing_m2"}],
                        "sub_prompt": "write blog",
                    },
                    {
                        "wave_order": 2,
                        "topic_id": "info-email",
                        "target_repo": "dsh-personal-plugins",
                        "m2_status": "NEW_M2",
                        "transport": "dsh",
                        "base_url": "http://dsh.test",
                        "cwd": "~/Development/dsh-personal-plugins",
                        "sub_prompt": "check email",
                    },
                ],
                "stale_m2_candidates": [{"session_id": "learn-stale", "pane_id": "w2:p1", "reason": "idle_existing_m2"}],
            }

            def apply_runner(args, **kwargs):
                if args[1:3] == ["pane", "list"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w2:p1", "status": "idle", "name": "learn-stale"}]}), stderr="")
                if args[1:3] == ["agent", "list"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w2:p1", "agent_status": "idle", "name": "learn-stale"}]}), stderr="")
                if args[1:3] == ["workspace", "list"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"workspaces": []}), stderr="")
                if args[1:3] == ["agent", "read"]:
                    return SimpleNamespace(returncode=0, stdout="completed", stderr="")
                if args[1:3] == ["pane", "close"]:
                    return SimpleNamespace(returncode=0, stdout="closed", stderr="")
                if args[0] == "/bin/fake-herdr-dispatch":
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "pane_id": "w9:p1", "agent": "m2-learning-and-blog-pe-9015cf-r1", "reused_existing": False}), stderr="")
                raise AssertionError(args)

            def apply_poster(url, payload, **kwargs):
                if url.endswith("/create-session"):
                    return {"ok": True, "session": {"sessionId": "dsh-created-99"}}
                return {"ok": True}

            apply_res = self.router.apply_plan(
                multi_plan,
                approve=True,
                replace_stale_m2=True,
                plan_file=Path(temp) / "plan.json",
                apply_receipt_file=receipt_file,
                runner=apply_runner,
                poster=apply_poster,
            )
            self.assertTrue(receipt_file.is_file())
            self.assertIn("--apply-receipt-file", apply_res["watchdog_cmd"])
            self.assertIn(str(receipt_file), apply_res["watchdog_copilot_cli"]["command"])
            persisted = json.loads(receipt_file.read_text(encoding="utf-8"))
            self.assertEqual(persisted["plan_id"], "m2p-f2-bind")
            self.assertTrue(persisted["approved"])
            spawned_target = persisted["receipts"][0]["target"]
            self.assertEqual(persisted["receipts"][0]["pane_id"], "w9:p1")
            self.assertEqual(persisted["receipts"][1]["target"], "dsh-created-99")

            # Watching with persisted receipt must match w9:p1 / spawned_target and dsh-created-99,
            # NOT an unrelated same-repo session ("other-personal-m2" or "dsh-other-same-repo")
            def watch_runner(args, **kwargs):
                cmd = args[1:3]
                if cmd == ["pane", "list"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"panes": [
                        {"pane_id": "w2:p9", "name": "other-personal-m2", "cwd": "~/Development/Personal"},
                        {"pane_id": "w9:p1", "name": spawned_target, "cwd": "~/Development/Personal"},
                    ]}}), stderr="")
                if cmd == ["agent", "list"]:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"agents": [
                        {"pane_id": "w2:p9", "name": "other-personal-m2", "agent_status": "working", "completion_seq": 1},
                        {"pane_id": "w9:p1", "name": spawned_target, "agent_status": "idle", "completion_seq": 5},
                    ]}}), stderr="")
                if cmd == ["agent", "read"]:
                    return SimpleNamespace(returncode=0, stdout=f"output from {args[3]}", stderr="")
                raise AssertionError(args)

            def watch_fetcher(url, **kwargs):
                return {"sessions": [
                    {"sessionId": "dsh-other-same-repo", "title": "[M2] Other", "target_repo": "dsh-personal-plugins", "status": "working", "isDshSession": True},
                    {"sessionId": "dsh-created-99", "title": "[M2] Created", "target_repo": "dsh-personal-plugins", "status": "idle", "summary": "email done", "isDshSession": True},
                ]}

            watch_bound = self.router.watch_dispatched_m2(
                multi_plan,
                apply_receipt=persisted,
                dsh_state_url="http://dsh.test/m2-omni-hub/api/state",
                interval=0.01,
                max_wait=5.0,
                max_polls=2,
                runner=watch_runner,
                fetcher=watch_fetcher,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(watch_bound["ok"])
            self.assertTrue(watch_bound["all_settled"])
            self.assertEqual(watch_bound["targets"][0]["target"], spawned_target)
            self.assertEqual(watch_bound["targets"][0]["pane_id"], "w9:p1")
            self.assertEqual(watch_bound["targets"][0]["status"], "idle")
            self.assertEqual(watch_bound["targets"][1]["target"], "dsh-created-99")
            self.assertEqual(watch_bound["targets"][1]["status"], "idle")

    def test_watch_missing_target_and_outage_recovery_behavior(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-f1-missing",
            "targets": [{
                "wave_order": 1,
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "herdr_target": "m2-aidash-r1",
                "pane_id": "w5:p1",
                "transport": "herdr",
                "cwd": "~/Development/AIDash",
            }],
        }
        # 1) Permanently missing target retries until max_polls and returns ok=False, all_settled=False, needs_owner_attention=True
        polls_seen = {"count": 0}

        def missing_runner(args, **kwargs):
            if args[1:3] in (["pane", "list"], ["agent", "list"]):
                return SimpleNamespace(returncode=1, stdout="", stderr="herdr daemon unavailable")
            raise AssertionError(args)

        missing_res = self.router.watch_dispatched_m2(
            plan,
            interval=0.01,
            max_wait=5.0,
            max_polls=3,
            runner=missing_runner,
            sleep_fn=lambda _: polls_seen.__setitem__("count", polls_seen["count"] + 1),
        )
        self.assertEqual(missing_res["polls"], 3)
        self.assertFalse(missing_res["ok"])
        self.assertFalse(missing_res["all_settled"])
        self.assertTrue(missing_res["needs_owner_attention"])
        self.assertEqual(missing_res["targets"][0]["status"], "missing")
        self.assertEqual(missing_res["targets"][0]["blocked_reason"], "target_missing_or_unreachable")

        # 2) Transient discovery outage on poll 0 followed by recovery on poll 1 -> working -> poll 2 idle succeeds
        step_state = {"poll": 0}

        def recovery_runner(args, **kwargs):
            p = step_state["poll"]
            cmd = args[1:3]
            if p == 0:
                return SimpleNamespace(returncode=1, stdout="", stderr="transient socket error")
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"panes": [{"pane_id": "w5:p1", "name": "m2-aidash-r1"}]}}), stderr="")
            if cmd == ["agent", "list"]:
                st = "working" if p == 1 else "idle"
                return SimpleNamespace(returncode=0, stdout=json.dumps({"result": {"agents": [{"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": st, "completion_seq": p}]}}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="recovered and done", stderr="")
            raise AssertionError(args)

        rec_res = self.router.watch_dispatched_m2(
            plan,
            interval=0.01,
            max_wait=5.0,
            max_polls=5,
            runner=recovery_runner,
            sleep_fn=lambda _: step_state.__setitem__("poll", step_state["poll"] + 1),
        )
        self.assertEqual(rec_res["polls"], 3)
        self.assertTrue(rec_res["ok"])
        self.assertTrue(rec_res["all_settled"])
        self.assertFalse(rec_res["needs_owner_attention"])
        self.assertEqual(rec_res["targets"][0]["status"], "idle")

    def test_watch_preserves_business_ask_user_and_non_whitelisted_commands_for_owner(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-watch-owner",
            "targets": [
                {
                    "wave_order": 1,
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "herdr_target": "m2-aidash-r1",
                    "pane_id": "w5:p1",
                    "transport": "herdr",
                    "cwd": "~/Development/AIDash",
                },
                {
                    "wave_order": 2,
                    "topic_id": "learning-and-blog",
                    "target_repo": "Personal",
                    "herdr_target": "m2-personal-r1",
                    "pane_id": "w6:p1",
                    "transport": "herdr",
                    "cwd": "~/Development/Personal",
                },
            ],
        }
        sent_keys = []

        def runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [
                    {"pane_id": "w5:p1", "name": "m2-aidash-r1"},
                    {"pane_id": "w6:p1", "name": "m2-personal-r1"},
                ]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [
                    {"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": "blocked"},
                    {"pane_id": "w6:p1", "name": "m2-personal-r1", "agent_status": "needs_input"},
                ]}), stderr="")
            if cmd == ["agent", "read"]:
                target_name = args[3]
                if target_name == "m2-aidash-r1":
                    return SimpleNamespace(returncode=0, stdout="ask_user: 请选择方案 A 或方案 B (Owner decision required)", stderr="")
                return SimpleNamespace(returncode=0, stdout="CMD_CONFIRM: Confirm command\nCommand: git push --force origin main\n", stderr="")
            if cmd == ["agent", "send-keys"]:
                sent_keys.append(args)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(f"unexpected command: {args}")

        watch_res = self.router.watch_dispatched_m2(
            plan,
            interval=0.01,
            max_wait=5.0,
            max_polls=2,
            herdr_bin="herdr",
            runner=runner,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(sent_keys, [])
        self.assertTrue(watch_res["all_settled"])
        self.assertTrue(watch_res["needs_owner_attention"])
        for t in watch_res["targets"]:
            self.assertTrue(t["needs_owner_attention"])
            self.assertEqual(t["blocked_reason"], "owner_decision_required")
            self.assertEqual(t["auto_unblocked"], [])
        self.assertIn("NEEDS OWNER (owner_decision_required)", watch_res["summary_markdown"])

    def test_watch_handles_initial_idle_race_before_declaring_settled(self):
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-watch-race",
            "targets": [{
                "wave_order": 1,
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "herdr_target": "m2-aidash-r1",
                "pane_id": "w5:p1",
                "transport": "herdr",
                "cwd": "~/Development/AIDash",
            }],
        }
        state = {"poll": 0}

        def runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w5:p1", "name": "m2-aidash-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                p = state["poll"]
                # Poll 0: still idle right after prompt; Poll 1: working; Poll 2: idle with completion_seq incremented
                status = "idle" if p == 0 else ("working" if p == 1 else "idle")
                seq = 10 if p < 2 else 11
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [
                    {"pane_id": "w5:p1", "name": "m2-aidash-r1", "agent_status": status, "completion_seq": seq},
                ]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout=f"poll-{state['poll']}-output", stderr="")
            raise AssertionError(args)

        watch_res = self.router.watch_dispatched_m2(
            plan,
            interval=0.01,
            max_wait=5.0,
            max_polls=5,
            herdr_bin="herdr",
            runner=runner,
            sleep_fn=lambda _: state.__setitem__("poll", state["poll"] + 1),
        )
        self.assertEqual(watch_res["polls"], 3)
        self.assertTrue(watch_res["all_settled"])
        self.assertEqual(watch_res["targets"][0]["status"], "idle")
        self.assertEqual(watch_res["targets"][0]["completion_seq"], 11)
        self.assertIn("poll-2-output", watch_res["targets"][0]["visible_summary"])

    def test_cli_watch_mode_outputs_structured_json(self):
        with tempfile.TemporaryDirectory() as temp:
            plan_path = Path(temp) / "plan.json"
            receipt_path = Path(temp) / "receipt.json"
            plan_path.write_text(json.dumps({
                "schema_version": 1,
                "plan_id": "m2p-cli-watch",
                "targets": [{
                    "wave_order": 1,
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "transport": "stdout",
                }],
            }), encoding="utf-8")
            receipt_path.write_text(json.dumps({
                "ok": True,
                "plan_id": "m2p-cli-watch",
                "receipts": [{
                    "wave_order": 1,
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "method": "stdout",
                    "target": "AIDash",
                    "prompt": "simulated prompt",
                }],
            }), encoding="utf-8")
            result = subprocess.run([
                str(ROUTER_PATH), "--watch", "--plan-file", str(plan_path),
                "--apply-receipt-file", str(receipt_path), "--max-polls", "1", "--json",
            ], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["all_settled"])
        self.assertEqual(payload["targets"][0]["status"], "done")


    def test_done_interactive_session_and_workspace_label_are_reusable(self):
        done = self.router.normalize_session({
            "name": "aidash-m2-r1", "agent_status": "done", "repo": "AIDash",
            "pane_id": "w1P:p1", "workspace_id": "w1P", "agent": "copilot", "cwd": "/repo/AIDash",
        }, "herdr", allow_interactive_herdr=True)
        self.assertIsNotNone(done)
        self.assertEqual(done["status"], "done")
        sessions, warning = self.router.discover_herdr(
            pane_payload={"panes": [{"pane_id": "w1P:p1", "workspace_id": "w1P", "agent": "copilot", "cwd": "/repo/AIDash", "agent_status": "done", "name": "AIDash"}]},
            workspace_payload={"workspaces": [{"workspace_id": "w1P", "label": "AIDash"}]},
        )
        self.assertIsNone(warning)
        self.assertEqual(sessions[0]["workspace_label"], "AIDash")

    def test_new_m2_always_creates_new_workspace_and_never_tab_or_caller_pane(self):
        calls = []
        plan = {"schema_version": 1, "plan_id": "m2p-space", "approval": {"approved": False}, "discovery": {"workspaces": [{"workspace_id": "w1P", "label": "AIDash"}]}, "targets": [{
            "wave_order": 1, "topic_id": "aidash-aidata", "target_repo": "AIDash", "space": "AIDash", "space_aliases": [],
            "target_workspace_id": "w1P", "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/AIDash", "sub_prompt": "start", "dispatch_script": "/tmp/fake-dispatch",
        }]}
        def runner(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["workspace", "list"]:
                return __import__("types").SimpleNamespace(returncode=0, stdout=json.dumps({"workspaces": [{"workspace_id": "w1P", "label": "AIDash"}]}), stderr="")
            return __import__("types").SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "workspace_id": "w-new-aidash", "pane_id": "w-new-aidash:p1"}), stderr="")
        with patch.dict("os.environ", {"HERDR_PANE_ID": "w2J:p1"}):
            result = self.router.apply_plan(plan, approve=True, runner=runner)
        dispatch = next(call for call in calls if call[0] == "/tmp/fake-dispatch")
        self.assertIn("--new-workspace", dispatch)
        self.assertEqual(dispatch[dispatch.index("--workspace-label") + 1], "AIDash")
        self.assertNotIn("--workspace", dispatch)
        self.assertNotIn("--tab-label", dispatch)
        self.assertNotIn("--pane", dispatch)
        self.assertNotIn("w2J:p1", dispatch)
        self.assertEqual(result["receipts"][0]["spawn_mode"], "new_workspace")
        self.assertEqual(result["receipts"][0]["workspace_id"], "w-new-aidash")

    def test_same_batch_multi_m2_always_creates_independent_new_spaces_never_tabs(self):
        calls = []
        targets = [
            {"wave_order": 1, "topic_id": "info-email", "target_repo": "dsh-personal-plugins", "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/dsh-personal-plugins", "sub_prompt": "email", "dispatch_script": "/tmp/fake-dispatch"},
            {"wave_order": 1, "topic_id": "info-teams", "target_repo": "dsh-personal-plugins", "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/teams-cli", "sub_prompt": "teams", "dispatch_script": "/tmp/fake-dispatch"},
            {"wave_order": 1, "topic_id": "new-a", "target_repo": "Alpha", "space": "Personal", "space_aliases": [], "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/Alpha", "sub_prompt": "a", "dispatch_script": "/tmp/fake-dispatch"},
            {"wave_order": 1, "topic_id": "new-b", "target_repo": "Beta", "space": "Personal", "space_aliases": [], "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/Beta", "sub_prompt": "b", "dispatch_script": "/tmp/fake-dispatch"},
        ]
        plan = {"schema_version": 1, "plan_id": "m2p-new-space", "approval": {"approved": False}, "discovery": {"workspaces": [{"workspace_id": "w-existing", "label": "dsh-personal-plugins"}]}, "targets": targets}
        ws_seq = 0
        def runner(args, **kwargs):
            nonlocal ws_seq
            calls.append(args)
            if args[1:3] == ["workspace", "list"]:
                return SimpleNamespace(returncode=0, stdout="[]", stderr="")
            ws_seq += 1
            return __import__("types").SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "workspace_id": f"w-new-{ws_seq}", "pane_id": f"w-new-{ws_seq}:p1"}), stderr="")
        result = self.router.apply_plan(plan, approve=True, runner=runner)
        dispatch_calls = [call for call in calls if call[0] == "/tmp/fake-dispatch"]
        self.assertEqual(len(dispatch_calls), 4)
        for idx, (call, expected_label) in enumerate(zip(dispatch_calls, ["info-email", "info-teams", "Personal", "Personal"]), start=1):
            self.assertIn("--new-workspace", call)
            self.assertEqual(call[call.index("--workspace-label") + 1], expected_label)
            self.assertNotIn("--workspace", call)
            self.assertNotIn("--tab-label", call)
            self.assertEqual(result["receipts"][idx - 1]["spawn_mode"], "new_workspace")
            self.assertEqual(result["receipts"][idx - 1]["workspace_id"], f"w-new-{idx}")

    def test_real_flow_preserves_embedded_workspaces_and_reuses_done_space_session(self):
        sessions, warnings = self.router.discover_sessions(
            herdr_payload={
                "panes": [
                    {"pane_id": "w-a:p1", "workspace_id": "w-a", "cwd": "/repo/other", "agent": "copilot", "name": "aidash-done", "agent_status": "done"},
                    {"pane_id": "w-o:p1", "workspace_id": "w-o", "cwd": "/repo/AIDash", "agent": "copilot", "name": "大总管", "agent_status": "working"},
                    {"pane_id": "w-g:p1", "workspace_id": "w-a", "cwd": "/repo/AIDash", "agent": "copilot", "name": "aidash-goal-tl-r1", "agent_status": "working"},
                    {"pane_id": "w-x:p1", "workspace_id": "w-a", "cwd": "/repo/AIDash", "agent": "copilot", "name": "aidash-exited", "agent_status": "exited"},
                ],
                "workspaces": [
                    {"workspace_id": "w-a", "label": "AIDash"},
                    {"workspace_id": "w-o", "label": "大总管"},
                ],
            },
            include_dsh=False,
        )
        self.assertEqual(warnings, [])
        self.assertEqual(sessions.workspaces[0]["workspace_id"], "w-a")
        self.assertIn("aidash-done", {item["session_id"] for item in sessions})
        self.assertNotIn("aidash-goal-tl-r1", {item["session_id"] for item in sessions})
        self.assertNotIn("aidash-exited", {item["session_id"] for item in sessions})
        plan = self.router.build_plan(
            "继续处理 AIDash 指标",
            sessions,
            targets_json={"route": "ROUTE_SINGLE", "targets": [{"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "continue"}]},
            write_preview_md=False,
        )
        self.assertEqual(plan["discovery"]["workspaces"][0]["label"], "AIDash")
        self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertEqual(plan["targets"][0]["session_id"], "aidash-done")

    def test_apply_revalidates_authoritative_space_and_ignores_stale_workspace_id(self):
        calls = []
        plan = {
            "schema_version": 1, "plan_id": "m2p-authority", "approval": {"approved": False},
            "discovery": {"workspaces": [{"workspace_id": "w-stale", "label": "AIDash"}]},
            "targets": [{
                "wave_order": 1, "topic_id": "aidash-aidata", "target_repo": "AIDash",
                "space": "Wrong Space", "space_aliases": ["Wrong Alias"], "target_workspace_id": "w-stale",
                "m2_status": "NEW_M2", "transport": "herdr", "cwd": "/repo/AIDash",
                "sub_prompt": "start", "dispatch_script": "/tmp/fake-dispatch",
            }],
        }

        def runner(args, **kwargs):
            calls.append(args)
            if args[1:3] == ["workspace", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"workspaces": [{"workspace_id": "w-live", "label": "AIDash"}]}), stderr="")
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "workspace_id": "w-new-aidash"}), stderr="")

        result = self.router.apply_plan(plan, approve=True, runner=runner)
        dispatch = next(call for call in calls if call[0] == "/tmp/fake-dispatch")
        self.assertIn("--new-workspace", dispatch)
        self.assertEqual(dispatch[dispatch.index("--workspace-label") + 1], "AIDash")
        self.assertNotIn("--workspace", dispatch)
        self.assertNotIn("--tab-label", dispatch)
        self.assertEqual(result["receipts"][0]["workspace_id"], "w-new-aidash")
        self.assertEqual(result["receipts"][0]["spawn_mode"], "new_workspace")

    def test_space_matching_and_markdown_include_alias_priority_and_workspace_state(self):
        workspaces = [
            {"workspace_id": "w-alias", "label": "Sapphire"},
            {"workspace_id": "w-canonical", "label": "bing-growth-sapphire-app"},
        ]
        target = {"target_repo": "bing-growth-sapphire-app", "topic_id": "sapphire-notification"}
        self.router.resolve_target_space(target, self.router._topic_by_id(self.router.load_domain_map())["sapphire-notification"], workspaces)
        self.assertEqual(target["target_workspace_id"], "w-canonical")
        sessions = [{
            "session_id": "space-session", "target_repo": "unrelated", "title": "Notification",
            "summary": "push notification", "status": "done", "source": "herdr",
            "herdr_target": "space-session", "pane_id": "w-canonical:p1",
            "workspace_id": "w-canonical", "workspace_label": "bing-growth-sapphire-app",
        }]
        self.assertEqual(self.router._target_session(target, self.router._topic_by_id(self.router.load_domain_map())["sapphire-notification"], sessions)["session_id"], "space-session")
        new_plan = {"plan_id": "m2p-preview", "decision": {"route": "ROUTE_SINGLE"}, "targets": [{**target, "m2_status": "NEW_M2"}]}
        new_markdown = self.router.render_preview_markdown(new_plan)
        self.assertIn("| Space |", new_markdown)
        self.assertIn("Sapphire Notification (new-space)", new_markdown)
        self.assertIn("- **Space**:", new_markdown)
        existing_plan = {"plan_id": "m2p-preview-existing", "decision": {"route": "ROUTE_SINGLE"}, "targets": [{**target, "m2_status": "EXISTING_M2", "workspace_id": "w-canonical"}]}
        existing_markdown = self.router.render_preview_markdown(existing_plan)
        self.assertIn("Sapphire Notification (w-canonical)", existing_markdown)

    def test_discovered_mixed_case_spaces_and_aliases_reuse_mapped_sessions(self):
        topics = self.router._topic_by_id(self.router.load_domain_map())
        for topic_id in ("sapphire-notification", "dsh-plugins", "nas-smart-home", "aidash-aidata"):
            topic = topics[topic_id]
            for label in [topic["space"], *topic.get("space_aliases", [])]:
                with self.subTest(topic=topic_id, label=label):
                    sessions, warnings = self.router.discover_sessions(
                        herdr_payload={
                            "panes": [{"pane_id": "w-topic:p1", "workspace_id": "w-topic", "name": "topic-m2",
                                       "agent": "copilot", "agent_status": "done", "cwd": "/repo/unrelated", "topic_id": topic_id}],
                            "workspaces": [{"workspace_id": "w-topic", "label": label.swapcase()}],
                        },
                        include_dsh=False,
                    )
                    plan = self.router.build_plan(
                        "continue", sessions, targets_json=[{"topic_id": topic_id}], write_preview_md=False,
                    )
                    self.assertEqual(warnings, [])
                    self.assertEqual(plan["targets"][0]["target_workspace_id"], "w-topic")
                    self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
                    self.assertEqual(plan["targets"][0]["session_id"], "topic-m2")

    def test_session_only_discovery_never_invents_workspace_inventory(self):
        for collection in ("panes", "agents", "sessions"):
            for workspace_label in ("", "AIDash"):
                with self.subTest(collection=collection, label=workspace_label):
                    record = {"pane_id": "w-a:p1", "workspace_id": "w-a", "name": "conversation-m2",
                              "title": "Conversation", "agent": "copilot", "agent_status": "done",
                              "cwd": "/repo/AIDash", "workspace_label": workspace_label}
                    sessions, warnings = self.router.discover_sessions(
                        herdr_payload={collection: [record]}, include_dsh=False,
                    )
                    self.assertEqual(warnings, [])
                    self.assertEqual(sessions.workspaces, [])
                    self.assertEqual(sessions[0]["workspace_label"], workspace_label)
                    plan = self.router.build_plan(
                        "continue", sessions, targets_json=[{"topic_id": "aidash-aidata"}], write_preview_md=False,
                    )
                    self.assertEqual(plan["discovery"]["workspaces"], [])
                    self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
                    self.assertEqual(plan["targets"][0]["session_id"], "conversation-m2")
                    for payload in ([record], {collection: [record]}, {"result": {collection: [record]}}):
                        self.assertEqual(self.router._workspace_records(payload), [])

    def test_workspace_inventory_shapes_and_explicit_empty_discovery(self):
        inventory = [{"workspace_id": "w-a", "label": "AIDash"}]
        for payload in (inventory, {"workspaces": inventory}, {"result": {"workspaces": inventory}}, []):
            with self.subTest(payload=payload):
                sessions, warnings = self.router.discover_sessions(
                    herdr_payload={
                        "panes": [{"pane_id": "w-a:p1", "workspace_id": "w-a", "name": "conversation-m2",
                                   "agent": "copilot", "agent_status": "done", "cwd": "/repo/AIDash"}],
                        "workspaces": [{"workspace_id": "w-old", "label": "Stale"}],
                    },
                    workspace_payload=payload, include_dsh=False,
                )
                expected = inventory if payload else []
                self.assertEqual(warnings, [])
                self.assertEqual([item["workspace_id"] for item in sessions.workspaces], [item["workspace_id"] for item in expected])
                self.assertEqual(sessions[0]["workspace_label"], "AIDash" if expected else "")
                plan = self.router.build_plan(
                    "continue", sessions, targets_json=[{"topic_id": "aidash-aidata"}], write_preview_md=False,
                )
                self.assertEqual(plan["discovery"]["workspaces"], sessions.workspaces)
                empty_plan = self.router.build_plan(
                    "continue", sessions, workspace_payload=[],
                    targets_json=[{"topic_id": "aidash-aidata"}], write_preview_md=False,
                )
                self.assertEqual(empty_plan["discovery"]["workspaces"], [])

    def test_unmapped_explicit_session_obeys_workspace_boundaries(self):
        for topic_id in ("", self.router.NEW_UNMAPPED_DOMAIN, "new-topic-quantlab-risk"):
            for label, workspace_id, expected in (
                ("大总管", "w-owner", True), ("Other", "w-other", True),
                ("", "w-other", True), ("QuantLab", "w-quant", True), ("", "w-quant", True),
            ):
                with self.subTest(topic=topic_id, label=label, workspace=workspace_id):
                    sessions, _ = self.router.discover_sessions(
                        herdr_payload={"panes": [{
                            "name": "quant-m2", "pane_id": f"{workspace_id}:p1", "workspace_id": workspace_id,
                            "workspace_label": label, "cwd": "/repo/QuantLab", "agent": "copilot", "agent_status": "done",
                        }]}, include_dsh=False,
                    )
                    target = {"topic_id": topic_id, "target_repo": "QuantLab", "space": "QuantLab",
                              "session_id": "quant-m2", "target_workspace_id": "w-quant"}
                    self.assertEqual(self.router._target_session(target, None, sessions) is not None, expected)
        unnamed = self.router.normalize_session({"session_id": "unlabelled", "target_repo": "QuantLab"}, "dsh")
        self.assertEqual(self.router._target_session({"session_id": "unlabelled"}, None, [unnamed]), unnamed)

    def test_apply_custom_domain_map_authority_and_new_domain_registration(self):
        original_map = self.router.load_domain_map()
        for mode in ("explicit", "plan_metadata", "default", "registration"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                map_path = Path(temp) / "custom-map.json"
                custom_map = json.loads(Path(original_map["path"]).read_text(encoding="utf-8"))
                for group in custom_map["groups"]:
                    for topic in group["topics"]:
                        if topic["topic_id"] == "aidash-aidata":
                            topic.update(space="Custom Space", space_aliases=["Custom Alias"])
                map_path.write_text(json.dumps(custom_map), encoding="utf-8")
                registration = mode == "registration"
                raw_target = {"topic_id": self.router.NEW_UNMAPPED_DOMAIN if registration else "aidash-aidata",
                              "target_repo": "QuantLab" if registration else "AIDash", "sub_prompt": "continue",
                              "space": "Registered Space", "space_aliases": ["Registered Alias"]}
                plan = self.router.build_plan(
                    "continue", [], targets_json=[raw_target], write_preview_md=False,
                    domain_map_file=map_path if mode == "plan_metadata" else None,
                )
                target = plan["targets"][0]
                target.update(space="Untrusted", space_aliases=["Untrusted"], transport="herdr", dispatch_script="/tmp/fake-dispatch")
                if registration:
                    target["proposed_domain"] = {**target["proposed_domain"], "space": "Untrusted", "space_aliases": ["Untrusted"]}
                expected_space = "Registered Space" if registration else "AIDash" if mode == "default" else "Custom Space"
                expected_alias = "Registered Alias" if registration else "AIDash" if mode == "default" else "Custom Alias"
                calls = []

                def runner(args, **kwargs):
                    calls.append(args)
                    stdout = {"workspaces": [{"workspace_id": "w-custom", "label": expected_alias}]} if args[1:3] == ["workspace", "list"] else {"ok": True, "workspace_id": "w-custom"}
                    return SimpleNamespace(returncode=0, stdout=json.dumps(stdout), stderr="")

                result = self.router.apply_plan(
                    plan, approve=True, register_new_domains=registration, runner=runner,
                    domain_map_file=map_path if mode in {"explicit", "registration"} else None,
                )
                dispatch = next(call for call in calls if call[0] == "/tmp/fake-dispatch")
                self.assertIn("--new-workspace", dispatch)
                self.assertEqual(dispatch[dispatch.index("--workspace-label") + 1], expected_space)
                self.assertNotIn("--workspace", dispatch)
                self.assertNotIn("--tab-label", dispatch)
                self.assertEqual(result["receipts"][0]["space"], expected_space)
                self.assertEqual(result["receipts"][0]["spawn_mode"], "new_workspace")
                if registration:
                    self.assertEqual(result["registered_new_domains"], [target["topic_id"]])
                    registered_topic = self.router._topic_by_id(self.router.load_domain_map(map_path))[target["topic_id"]]
                    self.assertEqual(registered_topic["space"], "Registered Space")
                    self.assertEqual(registered_topic["space_aliases"], ["Registered Alias"])

    def test_apply_always_spawns_new_workspace_regardless_of_live_workspace_inventory(self):
        canonical = {"workspace_id": "w-canonical", "label": "bing-growth-sapphire-app"}
        alias = {"workspace_id": "w-alias", "label": "Sapphire"}
        cases = [
            ("[]", ""), ('{"workspaces": []}', ""), ('{"result": {"workspaces": []}}', ""),
            (json.dumps([alias]), "w-alias"),
            (json.dumps({"workspaces": [canonical, alias]}), "w-canonical"),
            (json.dumps({"result": {"workspaces": [alias, canonical]}}), "w-canonical"),
            ('[{"workspace_id": "w-unnamed", "label": ""}]', ""),
            ('{"ok": true, "workspace_id": "w-receipt"}', "w-canonical"),
            ('{"ok": true, "result": []}', "w-canonical"),
            ('{"ok": false, "workspaces": []}', "w-canonical"),
            ('{"error": "unavailable"}', "w-canonical"), ("not json", "w-canonical"),
            ('{"workspaces": "invalid"}', "w-canonical"), ("[{}]", "w-canonical"),
            ('{"result": {"agents": [{"name": "wrong", "workspace_id": "w-receipt"}]}}', "w-canonical"),
        ]
        for stdout, _ in cases:
            with self.subTest(stdout=stdout):
                plan = self.router.build_plan(
                    "continue", [], workspace_payload=[alias, canonical],
                    targets_json=[{"topic_id": "sapphire-notification", "transport": "herdr", "dispatch_script": "/tmp/fake-dispatch"}],
                    write_preview_md=False,
                )
                calls = []

                def runner(args, **kwargs):
                    calls.append(args)
                    return SimpleNamespace(returncode=0, stdout=stdout if args[1:3] == ["workspace", "list"] else '{"ok": true, "workspace_id": "w-spawned"}', stderr="")

                result = self.router.apply_plan(plan, approve=True, runner=runner)
                dispatch = next(call for call in calls if call[0] == "/tmp/fake-dispatch")
                self.assertIn("--new-workspace", dispatch)
                self.assertEqual(dispatch[dispatch.index("--workspace-label") + 1], "Sapphire Notification")
                self.assertNotIn("--workspace", dispatch)
                self.assertNotIn("--tab-label", dispatch)
                self.assertEqual(result["receipts"][0]["spawn_mode"], "new_workspace")
                self.assertEqual(result["receipts"][0]["workspace_id"], "w-spawned")

    def test_per_m2_watchdog_tasks_and_rolling_cumulative_rollup_abc_d_a2(self):
        with tempfile.TemporaryDirectory() as temp:
            state_path = Path(temp) / "m2-supervision-state.json"
            plan1_path = Path(temp) / "plan1.json"
            receipt1_path = Path(temp) / "apply1.json"
            plan1 = {
                "schema_version": 1,
                "plan_id": "m2p-wave1-abc",
                "approval": {"approved": False},
                "targets": [
                    {"slot_id": "A", "topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "m2_status": "EXISTING_M2", "transport": "stdout", "sub_prompt": "Task A1", "wave_order": 1},
                    {"slot_id": "B", "topic_id": "info-email", "target_repo": "dsh-personal-plugins", "m2_status": "EXISTING_M2", "transport": "stdout", "sub_prompt": "Task B", "wave_order": 1},
                    {"slot_id": "C", "topic_id": "info-teams", "target_repo": "dsh-personal-plugins", "m2_status": "EXISTING_M2", "transport": "stdout", "sub_prompt": "Task C", "wave_order": 1},
                ],
            }
            plan1_path.write_text(json.dumps(plan1), encoding="utf-8")
            apply1 = self.router.apply_plan(
                plan1,
                approve=True,
                plan_file=plan1_path,
                apply_receipt_file=receipt1_path,
                state_file=state_path,
                transport="stdout",
            )
            self.assertEqual(len(apply1["watchdog_tasks"]), 3)
            for idx, expected_slot in enumerate(["A", "B", "C"]):
                task_meta = apply1["watchdog_tasks"][idx]
                self.assertEqual(task_meta["slot_id"], expected_slot)
                self.assertEqual(task_meta["run_seq"], 1)
                self.assertEqual(task_meta["run_label"], expected_slot)
                self.assertEqual(task_meta["watchdog_copilot_cli"]["mode"], "async")
                self.assertTrue(task_meta["watchdog_copilot_cli"]["detach"])
                self.assertIn(f"--watch-target {expected_slot}", task_meta["watchdog_cmd"])

            # 1) A completes -> reports A
            res_a = self.router.watch_dispatched_m2(
                plan1,
                apply_receipt=apply1,
                watch_target="A",
                state_file=state_path,
                max_polls=1,
            )
            self.assertEqual(res_a["just_settled_labels"], ["A"])
            self.assertEqual(res_a["completed_labels"], ["A"])
            self.assertEqual(res_a["completed_rollup_code"], "A")
            self.assertEqual(res_a["running_labels"], ["B", "C"])
            self.assertFalse(res_a["all_board_settled"])
            self.assertIn("Cumulative Completed Rollup**: `A`", res_a["summary_markdown"])

            # 2) B completes -> reports AB
            res_b = self.router.watch_dispatched_m2(
                plan1,
                apply_receipt=apply1,
                watch_target="B",
                state_file=state_path,
                max_polls=1,
            )
            self.assertEqual(res_b["just_settled_labels"], ["B"])
            self.assertEqual(res_b["completed_labels"], ["A", "B"])
            self.assertEqual(res_b["completed_rollup_code"], "AB")
            self.assertEqual(res_b["running_labels"], ["C"])
            self.assertFalse(res_b["all_board_settled"])
            self.assertIn("Cumulative Completed Rollup**: `AB`", res_b["summary_markdown"])

            # 3) Add D and continue A with new task (A2) while C is still running
            plan2_path = Path(temp) / "plan2.json"
            receipt2_path = Path(temp) / "apply2.json"
            plan2 = {
                "schema_version": 1,
                "plan_id": "m2p-wave2-da2",
                "approval": {"approved": False},
                "targets": [
                    {"slot_id": "D", "topic_id": "learning-and-blog", "target_repo": "Personal", "m2_status": "NEW_M2", "transport": "stdout", "sub_prompt": "Task D", "wave_order": 1},
                    {"slot_id": "A", "topic_id": "sapphire-notification", "target_repo": "bing-growth-sapphire-app", "m2_status": "EXISTING_M2", "transport": "stdout", "sub_prompt": "Task A2 follow-up", "wave_order": 1},
                ],
            }
            plan2_path.write_text(json.dumps(plan2), encoding="utf-8")
            apply2 = self.router.apply_plan(
                plan2,
                approve=True,
                plan_file=plan2_path,
                apply_receipt_file=receipt2_path,
                state_file=state_path,
                transport="stdout",
            )
            self.assertEqual(len(apply2["watchdog_tasks"]), 2)
            a2_meta = next(t for t in apply2["watchdog_tasks"] if t["slot_id"] == "A")
            self.assertEqual(a2_meta["run_seq"], 2)
            self.assertEqual(a2_meta["run_label"], "A2")
            self.assertEqual(apply2["board_rollup"]["completed_rollup_code"], "B")
            self.assertEqual(apply2["board_rollup"]["running_labels"], ["A2", "C", "D"])

            # Supersede guard: a stale run_seq=1 watch from plan1 for A must not overwrite A2's running state
            stale_a1 = self.router.watch_dispatched_m2(
                plan1,
                apply_receipt=apply1,
                watch_target="A",
                state_file=state_path,
                max_polls=1,
            )
            self.assertEqual(stale_a1["completed_rollup_code"], "B")
            self.assertIn("A2", stale_a1["running_labels"])

            # 4) C completes -> reports BC (since A is running A2 and D is running)
            res_c = self.router.watch_dispatched_m2(
                plan1,
                apply_receipt=apply1,
                watch_target="C",
                state_file=state_path,
                max_polls=1,
            )
            self.assertEqual(res_c["just_settled_labels"], ["C"])
            self.assertEqual(res_c["completed_labels"], ["B", "C"])
            self.assertEqual(res_c["completed_rollup_code"], "BC")
            self.assertEqual(res_c["running_labels"], ["A2", "D"])
            self.assertFalse(res_c["all_board_settled"])
            self.assertIn("Cumulative Completed Rollup**: `BC`", res_c["summary_markdown"])

            # 5) A2 completes -> reports A2BC
            res_a2 = self.router.watch_dispatched_m2(
                plan2,
                apply_receipt=apply2,
                watch_target="A",
                state_file=state_path,
                max_polls=1,
            )
            self.assertEqual(res_a2["just_settled_labels"], ["A2"])
            self.assertEqual(res_a2["completed_labels"], ["A2", "B", "C"])
            self.assertEqual(res_a2["completed_rollup_code"], "A2BC")
            self.assertEqual(res_a2["running_labels"], ["D"])
            self.assertFalse(res_a2["all_board_settled"])
            self.assertIn("Cumulative Completed Rollup**: `A2BC`", res_a2["summary_markdown"])

            # 6) D completes -> reports A2BCD via CLI --watch-target D
            cli_res = subprocess.run([
                str(ROUTER_PATH),
                "--watch",
                "--plan-file", str(plan2_path),
                "--apply-receipt-file", str(receipt2_path),
                "--state-file", str(state_path),
                "--watch-target", "D",
                "--max-polls", "1",
                "--json",
            ], capture_output=True, text=True, check=False)
            self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
            res_d = json.loads(cli_res.stdout)
            self.assertEqual(res_d["just_settled_labels"], ["D"])
            self.assertEqual(res_d["completed_labels"], ["A2", "B", "C", "D"])
            self.assertEqual(res_d["completed_rollup_code"], "A2BCD")
            self.assertEqual(res_d["running_labels"], [])
            self.assertTrue(res_d["all_board_settled"])
            self.assertIn("Cumulative Completed Rollup**: `A2BCD`", res_d["summary_markdown"])

    def test_watch_requires_true_quiescence_for_all_visible_activity_markers(self):
        markers = ["1 background /tasks", "2 background /tasks", "esc/ctrl+c to interrupt", "Working", "Thinking", "Running tests", "Waiting for reviewer"]
        plan = {"plan_id": "tail-watch", "targets": [{"slot_id": "A", "herdr_target": "m2-tail", "transport": "herdr", "pane_id": "w8:p1"}]}
        for marker in markers:
            with self.subTest(marker=marker):
                poll = [0]

                def runner(args, **kwargs):
                    if args[1:3] == ["pane", "list"]:
                        payload = {"panes": []}
                    elif args[1:3] == ["agent", "list"]:
                        payload = {"agents": [{"name": "m2-tail", "pane_id": "w8:p1", "agent_status": "idle"}]}
                    elif args[1:3] == ["agent", "read"]:
                        return SimpleNamespace(returncode=0, stdout=(marker + "\n" * 10) if poll[0] < 2 else "Delivered successfully", stderr="")
                    else:
                        self.fail(str(args))
                    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

                active = self.router.watch_dispatched_m2(plan, runner=runner, max_polls=1)
                self.assertFalse(active["all_settled"])
                target = active["targets"][0]
                self.assertEqual((target["raw_status"], target["status"]), ("working", "working"))
                self.assertFalse(target["quiescent"])
                self.assertTrue(target["seen_working"])
                settled = self.router.watch_dispatched_m2(plan, runner=runner, max_polls=4, interval=0, sleep_fn=lambda _: poll.__setitem__(0, poll[0] + 1))
                self.assertEqual(settled["polls"], 3)
                self.assertTrue(settled["all_settled"])
                self.assertIn("A", settled["just_settled_labels"])
        self.assertFalse(self.router._has_active_visible_tail("Working\n" + "\n".join(["finished"] * 8)))
        self.assertTrue(self.router._has_active_visible_tail("\x1b[32mThinking\x1b[0m"))

    def test_global_rollup_discovers_cross_plan_m2s_and_handoff_dependency_stages(self):
        root = self.test_root / "handoff"
        goal = root / "voxpocket-holistic"
        goal.mkdir(parents=True)
        (goal / "ledger.md").write_text(
            "# Goal: voxpocket-holistic\n- Linear: TIA-420 (Parent TIA-375)\n- TL: voxpocket-goal-tl-r3\n"
            "## Tasks\n| ID | 依赖 | 标题 | 负责 | 状态 | PR |\n"
            "| T4-rebuild | — | Stage 1 Designer -> Stage 2 Coding | writer-r1 | in_progress | — |\n"
            "## Events\n- EVT=IN_PROGRESS | Stage 1 Designer -> Stage 2 Coding\n", encoding="utf-8")
        state_path = self.test_root / "global.json"
        upstream_plan = {"schema_version": 1, "plan_id": "round-1", "targets": [
            {"slot_id": "A", "topic_id": "team-lead", "sub_prompt": "TIA-426", "transport": "stdout", "wave_order": 1},
            {"slot_id": "B", "topic_id": "my-designer", "sub_prompt": "TIA-424", "transport": "stdout", "wave_order": 1},
        ]}
        receipt = self.router.apply_plan(upstream_plan, approve=True, state_file=state_path, apply_receipt_file=self.test_root / "r1.json", transport="stdout")
        self.router.watch_dispatched_m2(upstream_plan, apply_receipt=receipt, watch_target="A", state_file=state_path, max_polls=1)
        current_plan = {"schema_version": 1, "plan_id": "round-2", "targets": [
            {"slot_id": "C", "topic_id": "VoxPocket", "sub_prompt": f"Parent TIA-375; Goal TIA-420 {goal}", "transport": "stdout", "wave_order": 2, "depends_on": ["TIA-426", "TIA-424"]},
        ]}
        receipt2 = self.router.apply_plan(current_plan, approve=True, state_file=state_path, apply_receipt_file=self.test_root / "r2.json", transport="stdout", handoff_root=root)
        self.assertIn("Wave 2: TIA-420", receipt2["wave_dependency_chain"])
        records = [
            {"name": "m2-voxpocket", "pane_id": "w9:p1", "topic_id": "VoxPocket", "agent_status": "idle", "terminal_title": "TIA-420", "visible": "Delivered\n1 background /tasks", "wave_order": 2, "depends_on": ["TIA-426", "TIA-424"]},
            {"name": "m2-linear", "pane_id": "w10:p1", "agent_status": "working", "terminal_title": "TIA-18", "visible": "Running bridge"},
            {"name": "other-writer-r1", "pane_id": "w11:p1", "agent_status": "working"},
        ]
        # Bind the live pane to the prior-plan slot, which was once misclassified idle.
        state = json.loads(state_path.read_text())
        slot = next(s for s in state["slots"] if s["slot_id"] == "C")
        slot.update(target="m2-voxpocket", pane_id="w9:p1", status="idle")
        state_path.write_text(json.dumps(state))
        result = self.router.supervision_status(state_file=state_path, agent_records=records, handoff_root=root)
        self.assertEqual([s["slot_id"] for s in result["in_flight_details"]], ["B", "C", "m2-linear"])
        vox = next(s for s in result["in_flight_details"] if s["slot_id"] == "C")
        self.assertEqual(vox["linear_issue"], "TIA-420")
        self.assertEqual(vox["parent_linear_issue"], "TIA-375")
        self.assertEqual(vox["raw_status"], "working")
        self.assertIn("T4-rebuild (in_progress, writer-r1)", vox["m1_progress"])
        self.assertIn("Stage 1 Designer -> Stage 2 Coding", vox["m1_progress"])
        chain = result["wave_dependency_chain"]
        self.assertIn("Wave 1: TIA-426 (team-lead) + TIA-424 (my-designer)", chain)
        self.assertIn("-> Wave 2: TIA-420 (VoxPocket: Stage 1 Designer -> Stage 2 Coding)", chain)
        md = result["unified_rollup_markdown"]
        for section in (
            "⏳ 进行中 & 🚨 待处理",
            "✅ 空闲待命",
            "🔗 Wave 依赖",
            "[TIA-420](https://linear.app/tianpeili/issue/TIA-420)",
            "[TIA-18](https://linear.app/tianpeili/issue/TIA-18)",
            "依赖 Wave 1: [TIA-426](https://linear.app/tianpeili/issue/TIA-426), [TIA-424](https://linear.app/tianpeili/issue/TIA-424)",
        ):
            self.assertIn(section, md)
        self.assertNotIn("w9:p1", md)
        self.assertEqual(vox["pane_id"], "w9:p1")
        self.assertNotIn("completed_rollup_code", md)
        self.assertNotIn("EVT=", md)
        self.assertEqual(json.loads(state_path.read_text())["slots"][2]["status"], "working")
        # A running handoff also keeps an idle M2 in-flight after its visible marker disappears.
        records[0]["visible"] = "Delivered"
        self.assertEqual(next(s for s in self.router.supervision_status(state_file=state_path, agent_records=records, handoff_root=root)["slots"] if s["slot_id"] == "C")["status"], "working")
        # A target watchdog that just verified true quiescence wins over stale ledger tasks.
        watch_plan = {"plan_id": "round-2", "targets": [{"slot_id": "C", "herdr_target": "m2-voxpocket", "pane_id": "w9:p1", "transport": "herdr", "handoff_dir": str(goal)}]}

        def runner(args, **kwargs):
            payload = {"agents": records} if args[1:3] == ["agent", "list"] else {"panes": []}
            if args[1:3] == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="Delivered", stderr="")
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

        completed = self.router.watch_dispatched_m2(watch_plan, watch_target="C", state_file=state_path, handoff_root=root, runner=runner, max_polls=1)
        self.assertIn("C", completed["completed_labels"])
        self.assertIn("m2-linear", completed["running_labels"])
        self.assertIn(completed["unified_rollup_markdown"], completed["summary_markdown"])

    def test_table_plus_bullets_layout_positive_and_empty_counter_case(self):
        board = self.router._compute_board_rollup({"slots": [
            {"slot_id": "active", "topic_id": "skills-workflow", "pane_id": "wactive:p1", "linear_issue": "TIA-463", "status": "working", "m1_progress": "T1 (in_progress) · Implementing rollup"},
            {"slot_id": "idle", "topic_id": "VoxPocket", "pane_id": "widle:p1", "linear_issue": "TIA-420", "status": "idle", "m1_progress": "Delivered"},
        ]})
        md = board["unified_rollup_markdown"]
        self.assertIn("| Space | 关联单据 | 当前阶段 |", md)
        self.assertIn("[TIA-463](https://linear.app/tianpeili/issue/TIA-463)", md)
        self.assertIn("- **VoxPocket**（[TIA-420](https://linear.app/tianpeili/issue/TIA-420)）：Delivered", md)
        self.assertNotIn("pane", md)
        empty = self.router._compute_board_rollup({"slots": []})["unified_rollup_markdown"]
        self.assertIn("#### ⏳ 进行中 & 🚨 待处理\n无", empty)
        self.assertIn("#### ✅ 空闲待命\n无", empty)
        self.assertNotIn("| Space |", empty)

    def test_rollup_human_noise_absence_and_machine_counter_case(self):
        board = self.router._compute_board_rollup({"slots": [{
            "slot_id": "slot-a", "run_label": "A", "topic_id": "skills-workflow", "pane_id": "w9:p1",
            "linear_issue": "TIA-463", "status": "working", "m1_progress": "TL: tl-r1 | EVT=IN_PROGRESS | active stage",
        }]})
        md = board["unified_rollup_markdown"]
        self.assertNotIn("w9:p1", md)
        self.assertNotIn("completed_rollup_code", md)
        self.assertNotIn("EVT=", md)
        self.assertEqual(board["in_flight_details"][0]["pane_id"], "w9:p1")
        self.assertEqual(board["completed_rollup_code"], "")

    def test_stale_archived_ledger_counter_case_and_active_goal_positive(self):
        root = self.test_root / "handoff"
        old = root / "archived-rollup"
        active = root / "active-rollup"
        old.mkdir(parents=True)
        active.mkdir(parents=True)
        (old / "ledger.md").write_text(
            "# Goal: archived-rollup\n- status: done\n- Linear: TIA-853\n"
            "## Events\n- 2026-11-08T09:00:00+08:00 | EVT=GOAL_DONE\n", encoding="utf-8")
        (active / "ledger.md").write_text(
            "# Goal: active-rollup\n- status: in_progress\n- Linear: TIA-854\n"
            "- TL: active-rollup-goal-tl-r1\n## Events\n- 2026-11-28T20:00:00+08:00 | EVT=IN_PROGRESS\n", encoding="utf-8")
        state_path = self.test_root / "stale-ledger.json"
        records = [
            {"name": "m2-archived", "pane_id": "wold:p1", "agent_status": "working", "visible": "Working on unrelated task"},
            {"name": "m2-active", "pane_id": "wnew:p1", "agent_status": "working", "visible": "Working on active-rollup"},
        ]
        result = self.router.supervision_status(state_file=state_path, agent_records=records, handoff_root=root)
        archived = next(slot for slot in result["slots"] if slot["slot_id"] == "m2-archived")
        current = next(slot for slot in result["slots"] if slot["slot_id"] == "m2-active")
        self.assertNotEqual(archived.get("linear_issue"), "TIA-853")
        self.assertEqual(current.get("linear_issue"), "TIA-854")

    def test_closed_herdr_space_ghost_counter_case_and_live_space_positive(self):
        state_path = self.test_root / "ghosts.json"
        state_path.write_text(json.dumps({"slots": [
            {"slot_id": "closed", "target": "m2-closed", "pane_id": "wclosed:p1", "transport": "herdr", "status": "working"},
            {"slot_id": "live", "target": "m2-live", "pane_id": "wlive:p1", "transport": "herdr", "status": "working"},
        ]}), encoding="utf-8")
        records = [{"name": "m2-live", "pane_id": "wlive:p1", "agent_status": "working", "visible": "Working"}]
        result = self.router.supervision_status(state_file=state_path, agent_records=records)
        self.assertNotIn("closed", {slot["slot_id"] for slot in result["slots"]})
        self.assertIn("live", {slot["slot_id"] for slot in result["slots"]})
        self.assertNotIn("closed", {slot["slot_id"] for slot in result["in_flight_details"]})

    def test_wave_dependency_conditional_positive_and_single_wave_counter_case(self):
        single = self.router._compute_board_rollup({"slots": [{"slot_id": "one", "topic_id": "one", "status": "working", "wave_order": 1}]})
        self.assertNotIn("🔗 Wave 依赖", single["unified_rollup_markdown"])
        multi = self.router._compute_board_rollup({"slots": [
            {"slot_id": "one", "topic_id": "one", "pane_id": "wone:p1", "linear_issue": "TIA-1", "status": "done", "wave_order": 1},
            {"slot_id": "two", "topic_id": "two", "pane_id": "wtwo:p1", "linear_issue": "TIA-2", "status": "working", "wave_order": 2, "depends_on": ["TIA-1"]},
        ]})
        self.assertIn("🔗 Wave 依赖", multi["unified_rollup_markdown"])
        self.assertIn("依赖 Wave 1: [TIA-1](https://linear.app/tianpeili/issue/TIA-1)", multi["unified_rollup_markdown"])

    def test_cross_device_long_quote_truncation_positive_and_short_counter_case(self):
        long_quote = "Teams/Email quote " + "很长的上下文 " * 20
        summary = {"cross_device_in_flight": [{"host": "MacBook", "topic_id": "info-teams", "pane_id": "w1:p1", "issue": "TIA-700", "summary": long_quote}], "cross_device_pending_decisions": []}
        lines = self.router._render_cross_device_rollup_lines(summary)
        self.assertLessEqual(len(lines[-1].split(" · ")[-1]), 60)
        hub = self.router.render_cross_device_hub_markdown({"updated_at": "2026-11-28T20:00:00+08:00", "devices": {"MacBook": {"updated_at": "2026-11-28T20:00:00+08:00", "in_flight": [{"topic_id": "info-email", "session_id": "m2-email-r1", "pane_id": "w1:p1", "issue": "TIA-701", "summary": long_quote}]}}}, local_hostname="Other")
        human = hub.split("<details>", 1)[0]
        self.assertNotIn("w1:p1", human)
        stage = next(line for line in human.splitlines() if "TIA-701" in line)
        self.assertLessEqual(len(stage.split("|")[4].strip()), 60)
        short = self.router._render_cross_device_rollup_lines({"cross_device_in_flight": [{"host": "MacBook", "topic_id": "info-email", "issue": "TIA-702", "summary": "Short quote"}], "cross_device_pending_decisions": []})
        self.assertIn("Short quote", short[-1])

    def test_visible_watchdog_goal_rebinds_stale_title_and_discovered_handoff(self):
        root = self.test_root / "handoff"
        old = root / "voxpocket-tenfold-r1"
        current = root / "voxpocket-holistic-redesign"
        for path, issue, task, status in ((old, "TIA-409", "T1-old", "done"), (current, "TIA-420", "T4-two-stage-rebuild", "in_progress")):
            path.mkdir(parents=True)
            tl = "voxpocket-holistic-goal-tl-r3" if path == current else f"{path.name}-goal-tl-r1"
            (path / "ledger.md").write_text(
                f"# Goal: {path.name}\n- Linear: {issue} (Parent TIA-375)\n- TL: {tl}\n"
                f"## Tasks\n| {task} | — | Rebuild via strict 2-stage Designer (--role designer) -> Coding (--role writer) pipeline | writer | {status} | — |\n"
                + ("## Events\n- EVT=GOAL_DONE\n" if status == "done" else ""), encoding="utf-8")
        record = {"name": "m2-voxpocket", "pane_id": "w9:p1", "agent_status": "idle", "terminal_title": f"RAG: {old}/r3/v02.html", "visible": "Working"}
        state_path = self.test_root / "rebind.json"
        initial = self.router.supervision_status(state_file=state_path, agent_records=[record], handoff_root=root)
        self.assertEqual(initial["slots"][0]["linear_issue"], "TIA-409")
        # Wide terminal padding and old RAG paths must not hide the current watchdog.
        record["visible"] = "\n".join([" " * 300 + "┃"] * 5 + ["Watchdog watch-voxpocket-holistic-t4 is active" + " " * 250 + "┃", "╻" + "▄" * 300, "╹" + "▀" * 300, "1 background /tasks" + " " * 280 + "┃"])
        refreshed = self.router.supervision_status(state_file=state_path, agent_records=[record], handoff_root=root)
        slot = refreshed["slots"][0]
        self.assertEqual(slot["linear_issue"], "TIA-420")
        self.assertEqual(slot["handoff_dir"], str(current))
        self.assertIn("T4-two-stage-rebuild (in_progress, writer)", slot["m1_progress"])
        self.assertEqual(slot["m1_stage_summary"], "Stage 1 Designer -> Stage 2 Coding")
        self.assertIn("watch-voxpocket-holistic-t4", slot["visible_summary"])
        # An Owner-declared binding is authoritative, unlike a discovered binding.
        record["handoff_dir"] = str(old)
        declared = self.router.supervision_status(state_file=state_path, agent_records=[record], handoff_root=root)
        self.assertEqual(declared["slots"][0]["linear_issue"], "TIA-409")

    def test_context_eviction_requires_effective_completion_and_both_jev_answers(self):
        goal = self.test_root / "handoff" / "old-goal"
        goal.mkdir(parents=True)
        (goal / "ledger.md").write_text("- status: done\n- Linear: TIA-999\n", encoding="utf-8")
        session = {"session_id": "old", "pane_id": "w9:p1", "title": "Old goal", "summary": "old", "handoff_dir": str(goal)}
        target = {"topic_id": "pew-telemetry"}
        session["summary"] = "Context 100%; different Issue TIA-123"
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, session, "feedback on old goal", mock_jev={"answers": {"is_same_goal_continuation": {"noul": 0.85}, "prior_context_value": {"choice": "helpful"}}})["m2_action"], "REUSE_EXISTING_M2")
        strict = self.router._evaluate_m2_context_continuity(target, session, "brand new task", mock_jev={"answers": {"is_same_goal_continuation": {"noul": 0.1}, "prior_context_value": {"choice": "noise_or_irrelevant"}}})
        self.assertEqual(strict["m2_action"], "REPLACE_STALE_M2")
        partial_cases = (
            ({"answers": {"is_same_goal_continuation": {"noul": 0.1}}}, "REPLACE_STALE_M2"),
            ({"answers": {"prior_context_value": {"choice": "noise_or_irrelevant"}}}, "REUSE_EXISTING_M2"),
            ({"answers": {"is_same_goal_continuation": {"noul": 0.1}, "prior_context_value": {"choice": "helpful"}}}, "REPLACE_STALE_M2"),
        )
        for partial, expected_action in partial_cases:
            self.assertEqual(self.router._evaluate_m2_context_continuity(target, session, "new", mock_jev=partial)["m2_action"], expected_action)
        (goal / "ledger.md").write_text("EVT=GOAL_DONE\nstatus: in_progress\n", encoding="utf-8")
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, session, "new", mock_jev={"answers": {"is_same_goal_continuation": {"noul": 0.1}, "prior_context_value": {"choice": "noise_or_irrelevant"}}})["m2_action"], "NEW_M2_TOPIC_SHIFT")

    def test_issue_cache_rejects_remote_records(self):
        found, warning = self.router.discover_from_issue_cache(
            local_hostname="Local-Mac",
            cross_device_state={"devices": {
                "Local-Mac": {"agents": [{"name": "m2-local", "pane_id": "w1:p1", "agent_status": "idle", "host": "Local-Mac"}]},
                "Other-Mac": {"agents": [{"name": "m2-remote", "pane_id": "w2:p1", "agent_status": "idle", "host": "Other-Mac"}]},
            }},
        )
        self.assertEqual({item["session_id"] for item in found}, {"m2-local"})
        self.assertIsNone(warning)

    def test_rollup_prunes_ghost_remote_and_clears_stale_attention(self):
        board = self.router._compute_board_rollup({"slots": [
            {"slot_id": "ghost", "status": "working"},
            {"slot_id": "remote", "pane_id": "w2:p1", "host": "Other-Mac", "status": "working"},
            {"slot_id": "local", "pane_id": "w1:p1", "host": "Local-Mac", "status": "working", "needs_owner_attention": True, "blocked_reason": "old"},
        ]}, local_hostname="Local-Mac")
        self.assertEqual([slot["slot_id"] for slot in board["slots"]], ["local"])
        self.assertFalse(board["slots"][0]["needs_owner_attention"])
        self.assertEqual(board["slots"][0]["blocked_reason"], "")

    def test_gc_dry_run_protects_active_and_owner_panes(self):
        records = [
            {"name": "old-goal-tl-r1", "pane_id": "w3:p1", "agent_status": "done", "visible": "done"},
            {"name": "m2-a", "pane_id": "w4:p1", "agent_status": "idle", "is_m2": True, "space": "pew"},
            {"name": "m2-b", "pane_id": "w5:p1", "agent_status": "idle", "is_m2": True, "space": "pew"},
            {"name": "active", "pane_id": "w1:p1", "agent_status": "working", "is_m2": True},
            {"name": "watching", "pane_id": "w6:p1", "agent_status": "idle", "is_m2": True, "visible": "1 background /tasks"},
        ]
        result = self.router.run_gc(records)
        self.assertTrue(result["dry_run"])
        self.assertNotIn("w1:p1", {item["pane_id"] for item in result["gc_candidates"]})
        self.assertNotIn("w6:p1", {item["pane_id"] for item in result["gc_candidates"]})
        self.assertIn("w5:p1", {item["pane_id"] for item in result["gc_candidates"]})

    def test_gc_protects_w2j_cindy_and_active_siblings_and_distinct_topics(self):
        records = [
            {"name": "old-goal-tl-r1", "pane_id": "w3:p1", "workspace_id": "w3", "agent_status": "done", "visible": "done"},
            {"name": "child", "pane_id": "w3:p2", "workspace_label": "space", "agent_status": "idle", "visible": "1 background /tasks"},
            {"name": "w2", "pane_id": "w2J:p1", "agent_status": "idle", "is_m2": True, "visible": "done"},
            {"name": "cindy", "pane_id": "w8:p1", "workspace_label": "Cindy", "agent_status": "idle", "is_m2": True, "visible": "done"},
            {"name": "a", "pane_id": "w9:p1", "agent_status": "idle", "is_m2": True, "space": "shared", "topic_id": "topic-a", "visible": "done"},
            {"name": "b", "pane_id": "w9:p2", "agent_status": "idle", "is_m2": True, "space": "shared", "topic_id": "topic-b", "visible": "done"},
        ]
        found = self.router.discover_gc_candidates(records)
        panes = {item["pane_id"] for item in found}
        self.assertNotIn("w3:p1", panes)
        self.assertNotIn("w2J:p1", panes)
        self.assertNotIn("w8:p1", panes)
        self.assertNotIn("w9:p2", panes)

    def test_context_boundary_and_numeric_companion_conflict_reuse(self):
        session = {"session_id": "old", "pane_id": "w9:p1", "goal_done": True, "summary": "done"}
        target = {"topic_id": "pew-telemetry"}
        boundary = {"answers": {"is_same_goal_continuation": {"noul": 0.50}, "prior_context_value": {"choice": "noise_or_irrelevant"}}}
        conflict = {"answers": {"is_same_goal_continuation": {"noul": 0.1}, "prior_context_value": {"choice": "noise_or_irrelevant"}, "prior_context_value_match": {"noul": 0.85}}}
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, session, "new", mock_jev=boundary)["m2_action"], "REPLACE_STALE_M2")
        self.assertEqual(self.router._evaluate_m2_context_continuity(target, session, "new", mock_jev=conflict)["m2_action"], "REPLACE_STALE_M2")

    def test_gc_approved_prunes_only_matching_slot_ids(self):
        state = self.test_root / "state.json"
        state.write_text(json.dumps({"slots": [{"slot_id": "closed", "pane_id": "w9:p1", "session_id": "old"}, {"slot_id": "keep", "pane_id": "w9:p2", "session_id": "other"}]}), encoding="utf-8")
        records = [{"name": "m2-old", "pane_id": "w9:p1", "session_id": "old", "agent_status": "idle", "is_m2": True, "space": "pew", "visible": "done", "goal_done": True}]
        def runner(args, **kwargs):
            if args[1:3] == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w9:p1", "status": "idle", "visible": "done"}]}), stderr="")
            if args[1:3] == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w9:p1", "agent_status": "idle", "name": "m2-old", "session_id": "old", "visible": "done"}]}), stderr="")
            if args[1:3] == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="done", stderr="")
            if args[1:3] == ["pane", "close"]:
                return SimpleNamespace(returncode=0, stdout="closed", stderr="")
            raise AssertionError(args)
        result = self.router.run_gc(records, approve=True, state_file=state, runner=runner)
        self.assertEqual(result["pruned_state_slots"], ["closed"])
        self.assertEqual([slot["slot_id"] for slot in json.loads(state.read_text())["slots"]], ["keep"])

    def test_status_cli_and_shared_default_state_paths(self):
        with patch.dict("os.environ", {"M2_SUPERVISION_STATE_FILE": ""}):
            for anchor in (None, "/tmp/plan-round1.json", "/private/tmp/plan-round2.json"):
                self.assertEqual(self.router._resolve_supervision_state_path(plan_file=anchor, persist_by_default=True), Path("/tmp/m2-supervision-state.json"))
            self.assertEqual(self.router._resolve_supervision_state_path(plan_file=self.test_root / "plan.json"), self.test_root / "m2-supervision-state.json")
        state_path = self.test_root / "cli-state.json"
        fixture = [{"name": "m2-cli", "agent_status": "done", "pane_id": "w17:p1", "terminal_title": "TIA-18", "visible": "1 background /tasks"}]
        cmd = [str(ROUTER_PATH), "--status", "--state-file", str(state_path), "--handoff-root", str(self.test_root / "handoff"), "--herdr-agent-json", json.dumps(fixture)]
        result = subprocess.run(cmd + ["--json"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["in_flight_details"][0]["linear_issue"], "TIA-18")
        self.assertEqual(payload["in_flight_details"][0]["raw_status"], "working")
        md = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertEqual(md.returncode, 0, md.stderr)
        self.assertIn("Unified M2 Rollup", md.stdout)

    def test_cross_device_shard_sync_merges_devices_preserves_rich_rows_and_is_idempotent(self):
        remote_desc = (
            "<!-- GTT-M2-SYNC-HUB:v1 -->\n\n"
            "## 🌐 跨设备 `/personal-m2-assistant` 监督与推进总账本\n\n"
            "### 1. 🚨 待拍板 / 跨设备待选型事项\n\n"
            "- [ ] [TIA-457](https://linear.app/tianpeili/issue/TIA-457) · 小红书「无线开关连空调」3 套 3:4 样张选型 · [在线预览](<https://leepepe.github.io/demos/xhs-study-switch-ac/>) (`leedeMac-Mini`)\n"
            "- [ ] [TIA-420](https://linear.app/tianpeili/issue/TIA-420) · VoxPocket「Todo 点击展开后」4 套新 Demo 选型 · [画廊入口](<https://leepepe.github.io/demos/voxpocket-holistic-redesign/>) (`leedeMac-Mini`)\n\n"
            "### 2. ⏳ 各设备在途监督（In-Flight by Device）\n\n"
            "| 设备 (`Host`) | M2 话题 (`Topic`) | 会话 / Pane | 关联单据 | 当前推进阶段 (`M1 Stage`) | 最近心跳 (`CST`) |\n"
            "| -- | -- | -- | -- | -- | -- |\n"
            "| `leedeMac-Mini` | `voxpocket` | `m2-voxpocket-r1` (`w29:p3D`) | [TIA-420](https://linear.app/tianpeili/issue/TIA-420) | **Track 1**: iOS 原生 SwiftUI&#10;**Track 2**: 4 套高精 HTML Demo | `2026-11-16 09:33` |\n\n"
            "### 3. ✅ 最近跨设备已完成（Recent Completed Rollup）\n\n"
            "| 设备 (`Host`) | 话题 / 仓库 | 单据 / PR | 一句话结果 |\n"
            "| -- | -- | -- | -- |\n"
            "| `leedeMac-Mini` | `AIDash` | [TIA-432](https://linear.app/tianpeili/issue/TIA-432) / [PR #312](<https://github.com/LeePepe/AIDash/pull/312>) | 定时脉搏分类玻璃收纳箱 + ROI 横滑全指标 |\n\n"
            "---\n\n"
            "<details>\n"
            "<summary>🤖 Machine-Readable Cross-Device State (M2-SYNC-STATE v1)</summary>\n\n"
            "<!-- M2-SYNC-STATE-START -->\n\n"
            "```json\n"
            + json.dumps({
                "schema": "m2-cross-device-sync/v1",
                "updated_at": "2026-11-16T09:33:00+08:00",
                "devices": {
                    "leedeMac-Mini": {
                        "updated_at": "2026-11-16T09:33:00+08:00",
                        "in_flight": [{
                            "slot_id": "voxpocket",
                            "topic_id": "voxpocket",
                            "session_id": "m2-voxpocket-r1",
                            "pane_id": "w29:p3D",
                            "issue": "TIA-420",
                            "summary": "Track 1 SwiftUI + Track 2 Expanded Todo 4-variant HTML Demo",
                        }],
                        "pending_decisions": ["TIA-457", "TIA-420"],
                        "recent_completed": ["TIA-432"],
                    }
                },
            }, ensure_ascii=False, indent=2)
            + "\n```\n\n"
            "<!-- M2-SYNC-STATE-END -->\n"
            "</details>\n\n"
            "<!-- GTT-LINEAR-SYNC:START -->\n## Tasks\n- [ ] **T1**: Hub sync\n<!-- GTT-LINEAR-SYNC:END -->\n"
        )
        remote_issue = {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "description": remote_desc}
        linear_calls = []

        def fake_linear_runner(args, **kwargs):
            linear_calls.append(args)
            if "get-issue" in args:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            if "update-issue" in args:
                desc_idx = args.index("--description") + 1
                remote_issue["description"] = args[desc_idx]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            raise AssertionError(f"Unexpected linear call: {args}")

        state_path = self.test_root / "macbook-state.json"
        cache_path = self.test_root / "m2-cross-device-sync-cache.json"
        macbook_slots = {
            "schema_version": 1,
            "slots": [
                {
                    "slot_id": "skills-workflow",
                    "run_label": "skills-workflow",
                    "topic_id": "skills-workflow",
                    "target_repo": "user-skills",
                    "target": "m2-skill-personal-m2-r1",
                    "pane_id": "w1:p1",
                    "linear_issue": "TIA-463",
                    "status": "working",
                    "m1_progress": "TL: m2-sync-hub-goal-tl-r1 | T1-m2-cross-device-sync-hub (in_progress)",
                },
                {
                    "slot_id": "financial",
                    "run_label": "financial",
                    "topic_id": "financial",
                    "target_repo": "financial",
                    "target": "m2-financial-r1",
                    "pane_id": "w2:p1",
                    "linear_issue": "TIA-430",
                    "status": "done",
                    "m1_progress": "Anchor balance verified",
                },
            ],
        }
        board = self.router._compute_board_rollup(macbook_slots)
        sync_res = self.router.sync_cross_device_hub(
            board,
            hub_issue="TIA-463",
            local_hostname="MacBook",
            cache_path=cache_path,
            linear_runner=fake_linear_runner,
            now_iso="2026-11-16T09:55:00+08:00",
        )
        self.assertTrue(sync_res["ok"])
        self.assertTrue(sync_res["updated"])
        self.assertEqual(len(linear_calls), 2)
        updated_desc = remote_issue["description"]
        # Verify rich rows remain parseable while human-facing cells are concise and pane-free.
        self.assertIn("[在线预览](<https://leepepe.github.io/demos/xhs-study-switch-ac/>) (`leedeMac-Mini`)", updated_desc)
        self.assertIn("[PR #312](<https://github.com/LeePepe/AIDash/pull/312>)", updated_desc)
        self.assertIn("<!-- GTT-LINEAR-SYNC:START -->", updated_desc)
        # Verify MacBook shard was added without exposing its pane ID.
        self.assertIn("| `MacBook` | `skills-workflow` | `m2-skill-personal-m2-r1` |", updated_desc)
        self.assertNotIn("m2-skill-personal-m2-r1` (`w1:p1`)", updated_desc)
        self.assertIn("| `MacBook` | `Financial` | [TIA-430](https://linear.app/tianpeili/issue/TIA-430) | Anchor balance verified |", updated_desc)
        parsed = self.router.parse_cross_device_hub_description(updated_desc)
        devices = parsed["state"]["devices"]
        self.assertIn("leedeMac-Mini", devices)
        self.assertIn("MacBook", devices)
        self.assertEqual(devices["leedeMac-Mini"]["pending_decisions"], ["TIA-457", "TIA-420"])
        self.assertEqual(devices["MacBook"]["in_flight"][0]["issue"], "TIA-463")

        # Second sync with only a newer timestamp must be idempotent (no update-issue call)
        linear_calls.clear()
        sync_res_2 = self.router.sync_cross_device_hub(
            board,
            hub_issue="TIA-463",
            local_hostname="MacBook",
            cache_path=cache_path,
            linear_runner=fake_linear_runner,
            now_iso="2026-11-16T10:02:00+08:00",
        )
        self.assertTrue(sync_res_2["ok"])
        self.assertFalse(sync_res_2["updated"])
        self.assertEqual(sync_res_2["skipped_reason"], "no_substantive_change")
        self.assertEqual(len(linear_calls), 1)  # only get-issue, no update-issue

        # Verify --status and --plan surface [Host: leedeMac-Mini] from cache
        state_path.write_text(json.dumps(macbook_slots), encoding="utf-8")
        status_out = self.router.supervision_status(
            state_file=state_path,
            discover=False,
            local_hostname="MacBook",
        )
        self.assertIn("leedeMac-Mini", status_out["remote_devices"])
        self.assertIn("[Host: leedeMac-Mini]", status_out["unified_rollup_markdown"])
        self.assertIn("[TIA-457](https://linear.app/tianpeili/issue/TIA-457), [TIA-420](https://linear.app/tianpeili/issue/TIA-420)", status_out["unified_rollup_markdown"])
        self.assertIn("VoxPocket", status_out["unified_rollup_markdown"])

        plan_out = self.router.build_plan(
            "检查 VoxPocket 最新状态",
            [],
            mock_jev={},
            state_file=state_path,
            local_hostname="MacBook",
        )
        self.assertIn("leedeMac-Mini", plan_out["remote_devices"])
        self.assertIn("[Host: leedeMac-Mini]", plan_out["preview_markdown"])
        self.assertIn("[TIA-457](https://linear.app/tianpeili/issue/TIA-457), [TIA-420](https://linear.app/tianpeili/issue/TIA-420)", plan_out["preview_markdown"])
        self.assertIn("[Host: leedeMac-Mini]", self.router.preview_text(plan_out))

    def test_cross_device_hub_splits_work_and_non_work_with_backlog_and_retained(self):
        remote_issue = {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "description": ""}

        def fake_linear_runner(args, **kwargs):
            if "get-issue" in args:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            if "update-issue" in args:
                remote_issue["description"] = args[args.index("--description") + 1]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            raise AssertionError(args)

        cache_path = self.test_root / "hub-split-cache.json"
        board = self.router._compute_board_rollup({
            "schema_version": 1,
            "slots": [
                {
                    "slot_id": "work-recruitment",
                    "run_label": "work-recruitment",
                    "topic_id": "work-recruitment",
                    "target_repo": "Personal",
                    "target": "w57:p1",
                    "pane_id": "w57:p1",
                    "status": "idle",
                    "retained": True,
                    "visible_summary": "保留并整理招聘信息",
                },
                {
                    "slot_id": "sapphire-smartbanner",
                    "run_label": "sapphire-smartbanner",
                    "topic_id": "sapphire-smartbanner",
                    "target_repo": "bing-growth-sapphire-app",
                    "target": "w10:p1",
                    "pane_id": "w10:p1",
                    "status": "idle",
                    "retained": True,
                    "visible_summary": "SmartBanner PR 与实验跟进",
                },
                {
                    "slot_id": "pew-telemetry",
                    "run_label": "pew-telemetry",
                    "topic_id": "pew-telemetry",
                    "target_repo": "pew",
                    "target": "w67:p1",
                    "pane_id": "w67:p1",
                    "status": "working",
                    "m1_progress": "继续本机 pew 修复与同步",
                },
                {
                    "slot_id": "skills-workflow",
                    "run_label": "skills-workflow",
                    "topic_id": "skills-workflow",
                    "target_repo": "user-skills",
                    "target": "w5T:p1",
                    "pane_id": "w5T:p1",
                    "linear_issue": "TIA-463",
                    "status": "done",
                    "m1_progress": "同单 Work/Non-Work 双分区升级完成",
                },
            ],
            "backlog": [
                {"topic_id": "info-teams", "summary": "Teams 获取、同步、整理与总结（暂缓执行）"},
                {"topic_id": "info-email", "summary": "Email 获取、同步、整理与总结（暂缓执行）"},
            ],
        })
        res = self.router.sync_cross_device_hub(
            board,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            cache_path=cache_path,
            linear_runner=fake_linear_runner,
            now_iso="2026-11-16T10:25:00+08:00",
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["updated"])
        desc = remote_issue["description"]
        work_part, non_work_part = desc.split("## 🛠️ Part 2 · Non-Work", 1)
        self.assertIn("## 💼 Part 1 · Work", work_part)
        self.assertIn("`Intern 招聘`", work_part)
        self.assertIn("`SmartBanner`", work_part)
        self.assertIn("⏸️ `info-teams`", work_part)
        self.assertIn("⏸️ `info-email`", work_part)
        self.assertNotIn("`pew-telemetry`", work_part)
        self.assertNotIn("`skills-workflow`", work_part)

        self.assertIn("`pew`", non_work_part.split("<details>", 1)[0])
        self.assertIn("`skills-workflow`", non_work_part.split("<details>", 1)[0])
        self.assertNotIn("`sapphire-smartbanner`", non_work_part.split("<details>", 1)[0])

        # Re-sync without explicit backlog in rollup preserves previous backlog idempotently
        board_no_backlog_key = self.router._compute_board_rollup({"schema_version": 1, "slots": board["slots"]})
        res2 = self.router.sync_cross_device_hub(
            board_no_backlog_key,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            cache_path=cache_path,
            linear_runner=fake_linear_runner,
            now_iso="2026-11-16T10:28:00+08:00",
        )
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["updated"])
        self.assertEqual(res2["skipped_reason"], "no_substantive_change")

        # Verify supervision_status persists backlog from state_file into TIA-463 sync
        st_file = self.test_root / "persisted-state.json"
        st_file.write_text(json.dumps({
            "schema_version": 1,
            "slots": board["slots"],
            "backlog": [
                {"topic_id": "info-teams", "summary": "Teams 获取、同步、整理与总结（暂缓执行）"},
                {"topic_id": "info-email", "summary": "Email 获取、同步、整理与总结（暂缓执行）"},
            ],
        }), encoding="utf-8")
        remote_issue["description"] = ""
        st_res = self.router.supervision_status(
            state_file=st_file,
            discover=False,
            sync_linear=True,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            linear_runner=fake_linear_runner,
        )
        self.assertTrue(st_res["linear_sync"]["ok"])
        self.assertIn("⏸️ `info-teams`", remote_issue["description"])
        self.assertIn("⏸️ `info-email`", remote_issue["description"])

    def test_watch_unblocks_real_copilot_cli_tui_boxed_path_prompts_and_rejects_unsafe_boxed_paths(self):
        boxed_aidash = (
            "╭──────────────────────────────────────────────────────╮\n"
            "│ Allow path access                                    │\n"
            "│ ──────────────────────────────────────────────────── │\n"
            "│ ╭──────────────────────────────────────────────────╮ │\n"
            "│ │ ~/Development/AIDash/                            │ │\n"
            "│ │ ~/Development/AIDash/aidata/                     │ │\n"
            "│ ╰──────────────────────────────────────────────────╯ │\n"
            "│ Do you want to allow this?                           │\n"
            "│ ❯ 1. Yes                                             │\n"
            "│   2. Yes, and remember these paths for this session  │\n"
            "│   3. No (Esc)                                        │\n"
            "╰──────────────────────────────────────────────────────╯\n"
        )
        sent = []
        res_ok = self.router._classify_and_unblock_dialog(
            boxed_aidash,
            target_ref="m2-aidash-r1",
            target_cwd="~/Development/AIDash",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(res_ok["action"], "auto_unblocked")
        self.assertEqual(res_ok["kind"], "allow_path_access")
        self.assertEqual(res_ok["keys"], ["down", "enter"])

        boxed_read_dir = (
            "╭──────────────────────────────────────────────────────╮\n"
            "│ Read access covers this directory and its descendants: │\n"
            "│   ~/Development/AIDash/aidata                        │\n"
            "│ Do you want to allow this?                           │\n"
            "│ ❯ 1. Yes                                             │\n"
            "│   2. Yes, and remember this path for this session    │\n"
            "╰──────────────────────────────────────────────────────╯\n"
        )
        res_read = self.router._classify_and_unblock_dialog(
            boxed_read_dir,
            target_ref="m2-pew-r1",
            target_cwd="~/Development",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(res_read["action"], "auto_unblocked")
        self.assertEqual(res_read["keys"], ["down", "enter"])

        boxed_unsafe = boxed_aidash.replace("~/Development/AIDash/aidata/", "/etc/passwd")
        res_bad = self.router._classify_and_unblock_dialog(
            boxed_unsafe,
            target_ref="m2-aidash-r1",
            target_cwd="~/Development/AIDash",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        self.assertEqual(res_bad["action"], "owner_decision")
        self.assertEqual(res_bad["blocked_reason"], "owner_decision_required")

    def test_plan_reads_events_jsonl_tail_64kb_injects_recent_context_and_falls_back_to_pane_read(self):
        session_uuid = "11111111-2222-3333-4444-555555555555"
        session_dir = self.test_root / "session-state" / session_uuid
        session_dir.mkdir(parents=True)
        events_path = session_dir / "events.jsonl"

        # Prepend >70KB of older turns so seek(-64KB) lands mid-file and skips any partial line
        padding_lines = [
            json.dumps({
                "type": "user.message",
                "timestamp": "2026-11-16T08:00:00Z",
                "data": {"content": "old-turn-0-" + ("x" * 600)},
            })
            for _ in range(120)
        ]
        recent_events = [
            {"type": "user.message", "timestamp": "2026-11-16T10:01:00Z", "data": {"content": "Step 1: 初始化 AIDash 看板指标"}},
            {"type": "assistant.message", "timestamp": "2026-11-16T10:02:00Z", "data": {"content": "Step 1 完成：已初始化基础指标表"}},
            {"type": "user.message", "timestamp": "2026-11-16T10:05:00Z", "data": {"content": "Step 2 (子窗格私聊): 把缓存口径改为 24h 滑动窗口"}},
            {"type": "assistant.message", "timestamp": "2026-11-16T10:06:00Z", "data": {"content": "正在调整 24h 窗口..."}},
            {"type": "assistant.message", "timestamp": "2026-11-16T10:06:30Z", "data": {"content": "Step 2 完成：24h 滑动窗口已生效"}},
            {"type": "user.message", "timestamp": "2026-11-16T10:10:00Z", "data": {"content": "Step 3 (子窗格私聊): 补充 p95 延迟分位数列"}},
            {"type": "assistant.message", "timestamp": "2026-11-16T10:11:15Z", "data": {"content": "Step 3 完成：p95 列已加入 L4_serve 视图"}},
            {"type": "hook.start", "timestamp": "2026-11-16T10:12:00Z", "data": {"hookType": "postToolUse"}},
        ]
        events_path.write_text(
            "\n".join(padding_lines + [json.dumps(e, ensure_ascii=False) for e in recent_events]) + "\n",
            encoding="utf-8",
        )
        self.assertGreater(events_path.stat().st_size, 65536)

        sessions, warnings = self.router.discover_sessions(
            herdr_payload={
                "agents": [{
                    "name": "m2-aidash-aidata-r1",
                    "pane_id": "w55:p2",
                    "workspace_id": "w55",
                    "cwd": "/repo/AIDash",
                    "agent": "copilot",
                    "agent_status": "idle",
                    "agent_session": {"agent": "copilot", "kind": "id", "value": session_uuid},
                }]
            },
            include_dsh=False,
        )
        self.assertEqual(warnings, [])
        self.assertEqual(sessions[0]["agent_session_id"], session_uuid)

        captured_magpie_payloads: list[dict] = []

        def fake_post_json(url, payload, **kwargs):
            captured_magpie_payloads.append(payload)
            user_input = json.loads(payload["messages"][1]["content"])
            ctx_map = user_input.get("recent_session_context") or {}
            aidash_ctx = ctx_map.get("m2-aidash-aidata-r1") or {}
            latest_a = aidash_ctx.get("latest_assistant_message", "")
            return {
                "route": "ROUTE_SINGLE",
                "reason": "incremental continuation from 2,3 -> 4",
                "targets": [{
                    "target_repo": "AIDash",
                    "session_id": "m2-aidash-aidata-r1",
                    "sub_prompt": f"基于最新进度（{latest_a}）继续执行 Step 4：导出快照并回归验证",
                    "wave_order": 1,
                    "rag_context_hint": None,
                }],
            }

        with patch.object(self.router, "_jev_decision", return_value={}), patch.object(self.router, "_post_json", side_effect=fake_post_json):
            plan = self.router.build_plan(
                "Step 4: 在 AIDash 导出快照并跑回归验证",
                sessions,
                session_state_dir=self.test_root / "session-state",
            )

        self.assertEqual(len(captured_magpie_payloads), 1)
        sys_msg = captured_magpie_payloads[0]["messages"][0]["content"]
        self.assertIn("recent_session_context", sys_msg)
        self.assertIn("step 4", sys_msg)

        target = plan["targets"][0]
        self.assertEqual(target["m2_status"], "EXISTING_M2")
        self.assertEqual(target["last_session_activity_at"], "2026-11-16T10:11:15Z")
        ctx = target["recent_session_context"]
        self.assertEqual(ctx["source"], "copilot_events_jsonl")
        self.assertEqual(ctx["bytes_read"], 65536)
        self.assertEqual(len(ctx["turns"]), 3)
        self.assertEqual(ctx["user_messages"], [
            "Step 1: 初始化 AIDash 看板指标",
            "Step 2 (子窗格私聊): 把缓存口径改为 24h 滑动窗口",
            "Step 3 (子窗格私聊): 补充 p95 延迟分位数列",
        ])
        self.assertEqual(ctx["assistant_messages"], [
            "Step 1 完成：已初始化基础指标表",
            "Step 2 完成：24h 滑动窗口已生效",
            "Step 3 完成：p95 列已加入 L4_serve 视图",
        ])
        self.assertIn("Step 3 完成：p95 列已加入 L4_serve 视图", target["sub_prompt"])
        self.assertIn("#### `recent_session_context`", plan["preview_markdown"])
        self.assertIn("Step 3 (子窗格私聊): 补充 p95 延迟分位数列", plan["preview_markdown"])
        self.assertIn("recent_session_context (2026-11-16T10:11:15Z):", self.router.preview_text(plan))

        # Fallback: when events.jsonl is missing, falls back to `herdr pane read <pane> --source recent-unwrapped --lines 50`
        pane_calls: list[list[str]] = []

        def fake_pane_runner(args, **kwargs):
            pane_calls.append(args)
            if args[1:3] == ["pane", "read"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=(
                        "❯ Step 2: 私聊排查通知开关\n"
                        "● 已定位 NotificationSwitchManager 默认值问题\n"
                        "❯ Step 3: 私聊补齐开关单测\n"
                        "● 单测 NotificationSwitchTests 全部通过\n"
                    ),
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        fallback_sessions = [{
            "session_id": "m2-sapphire-notif-r1",
            "topic_id": "sapphire-notification",
            "target_repo": "bing-growth-sapphire-app",
            "title": "Notification",
            "status": "idle",
            "cwd": "/repo/bing-growth-sapphire-app",
            "source": "herdr",
            "herdr_target": "m2-sapphire-notif-r1",
            "pane_id": "w10:p2",
            "workspace_id": "w10",
            "agent_session": {"agent": "copilot", "kind": "id", "value": "missing-uuid-0000"},
        }]
        fallback_plan = self.router.build_plan(
            "Step 4: 提交通知开关 PR",
            fallback_sessions,
            session_state_dir=self.test_root / "session-state",
            runner=fake_pane_runner,
            mock_jev={},
            mock_magpie={
                "route": "ROUTE_SINGLE",
                "reason": "pane fallback",
                "targets": [{
                    "topic_id": "sapphire-notification",
                    "target_repo": "bing-growth-sapphire-app",
                    "session_id": "m2-sapphire-notif-r1",
                    "sub_prompt": "Step 4: 基于 NotificationSwitchTests 通过结论提交 PR",
                    "wave_order": 1,
                }],
            },
        )
        self.assertTrue(any(c[1:4] == ["pane", "read", "w10:p2"] and "--source" in c and "recent-unwrapped" in c for c in pane_calls))
        fb_ctx = fallback_plan["targets"][0]["recent_session_context"]
        self.assertEqual(fb_ctx["source"], "herdr_pane_read")
        self.assertIn("Step 3: 私聊补齐开关单测", fb_ctx["user_messages"])
        self.assertIn("单测 NotificationSwitchTests 全部通过", fb_ctx["latest_assistant_message"])

    def test_status_newer_private_chat_timestamp_wins_over_stale_ledger_and_quiescent_settles_without_watch(self):
        handoff_root = self.test_root / "handoff"
        goal_dir = handoff_root / "aidash-old-goal"
        goal_dir.mkdir(parents=True)
        ledger_file = goal_dir / "ledger.md"
        ledger_file.write_text(
            "# Goal: aidash-old-goal\n"
            "- Linear: TIA-432 (Parent TIA-375)\n"
            "- TL: aidash-old-goal-tl-r1\n"
            "## Tasks\n"
            "| ID | 依赖 | 标题 | 负责 | 状态 | PR |\n"
            "| tk1 | — | 旧版看板修复 | writer-r1 | done | #312 |\n"
            "## Events\n"
            "- 2026-11-15T12:00:00+08:00 | EVT=GOAL_DONE | note=旧版 PR #312 已合并完结\n",
            encoding="utf-8",
        )

        session_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        sess_state_root = self.test_root / "copilot-sessions"
        sess_dir = sess_state_root / session_uuid
        sess_dir.mkdir(parents=True)
        (sess_dir / "events.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "type": "user.message",
                    "timestamp": "2026-11-16T16:20:00+08:00",
                    "data": {"content": "私聊追加 2, 3：直接重算 live actions.jsonl 并验证 580 条记录"},
                }, ensure_ascii=False),
                json.dumps({
                    "type": "assistant.message",
                    "timestamp": "2026-11-16T16:25:00+08:00",
                    "data": {"content": "最新私聊结论：live actions.jsonl 已全量解码 580 条并刷新快照"},
                }, ensure_ascii=False),
            ]) + "\n",
            encoding="utf-8",
        )

        state_path = self.test_root / "status-priority.json"
        # Seed slot as working (e.g., before turn finished) without any --watch process
        state_path.write_text(json.dumps({
            "schema_version": 1,
            "slots": [{
                "slot_id": "aidash-aidata",
                "base_label": "aidash-aidata",
                "run_seq": 1,
                "run_label": "aidash-aidata",
                "plan_id": "m2p-seed",
                "wave_order": 1,
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "target": "m2-aidash-aidata-r1",
                "pane_id": "w55:p2",
                "linear_issue": "TIA-432",
                "handoff_dir": str(goal_dir),
                "status": "working",
                "raw_status": "working",
            }],
        }), encoding="utf-8")

        live_records = [{
            "name": "m2-aidash-aidata-r1",
            "pane_id": "w55:p2",
            "topic_id": "aidash-aidata",
            "cwd": "/repo/AIDash",
            "agent": "copilot",
            "agent_status": "idle",
            "agent_session": {"agent": "copilot", "kind": "id", "value": session_uuid},
            "terminal_title": "TIA-432 aidash-old-goal",
            "visible": "● 最新私聊结论：live actions.jsonl 已全量解码 580 条并刷新快照",
        }]

        with patch.dict("os.environ", {"COPILOT_SESSION_STATE_DIR": str(sess_state_root)}):
            res = self.router.supervision_status(
                state_file=state_path,
                handoff_root=handoff_root,
                agent_records=live_records,
            )

        slot = res["slots"][0]
        # 1) Without --watch, quiescent idle pane settles from working -> idle
        self.assertEqual(slot["status"], "idle")
        self.assertTrue(slot["quiescent"])
        self.assertIn("aidash-aidata", res["completed_labels"])
        self.assertIn("aidash-aidata", res["just_settled_labels"])
        self.assertEqual(res["running_labels"], [])

        # 2) Newer private chat timestamp (2026-11-16T16:25) beats stale completed ledger.md (2026-11-15T12:00)
        self.assertEqual(slot["active_summary_source"], "session")
        self.assertIn("最新私聊结论：live actions.jsonl 已全量解码 580 条并刷新快照", slot["m1_progress"])
        self.assertNotIn("旧版 PR #312 已合并完结", res["unified_rollup_markdown"])
        self.assertIn("最新私聊结论：live actions.jsonl 已全量解码 580 条并刷新快照", res["unified_rollup_markdown"])

        # 3) If ledger.md subsequently gets a newer event (2026-11-16T17:00), ledger.md wins
        ledger_file.write_text(
            "# Goal: aidash-old-goal\n"
            "- Linear: TIA-432 (Parent TIA-375)\n"
            "- TL: aidash-old-goal-tl-r1\n"
            "## Tasks\n"
            "| ID | 依赖 | 标题 | 负责 | 状态 | PR |\n"
            "| tk2 | — | 新一轮 Goal TL 验证 | writer-r2 | done | #315 |\n"
            "## Events\n"
            "- 2026-11-16T17:00:00+08:00 | EVT=GOAL_DONE | note=新 Goal TL PR #315 已合入\n",
            encoding="utf-8",
        )
        with patch.dict("os.environ", {"COPILOT_SESSION_STATE_DIR": str(sess_state_root)}):
            res_newer_ledger = self.router.supervision_status(
                state_file=state_path,
                handoff_root=handoff_root,
                agent_records=live_records,
            )
        slot2 = res_newer_ledger["slots"][0]
        self.assertEqual(slot2["active_summary_source"], "ledger")
        self.assertIn("新 Goal TL PR #315 已合入", slot2["m1_progress"])

    def test_m2_board_hook_idempotent_install_preserves_existing_hooks_and_hash_debounce(self):
        hooks_dir = self.test_root / "hooks"
        hooks_dir.mkdir(parents=True)
        preserved_fixtures = {
            "orca.json": '{"version":1,"hooks":{"Stop":[]}}\n',
            "pew.json": '{"version":1,"hooks":{"agentStop":[]}}\n',
            "pew-copilot-hook.sh": "#!/bin/sh\necho pew\n",
            "herdr-agent-state.sh": "#!/bin/sh\necho herdr\n",
        }
        for fname, content in preserved_fixtures.items():
            (hooks_dir / fname).write_text(content, encoding="utf-8")

        # 1) First install creates m2-board.json and m2-board-hook.sh without touching sibling files
        install_1 = self.router.install_m2_board_hook(hooks_dir=hooks_dir)
        self.assertTrue(install_1["ok"])
        self.assertTrue(install_1["updated_json"])
        self.assertTrue(install_1["updated_script"])
        for fname, content in preserved_fixtures.items():
            self.assertEqual((hooks_dir / fname).read_text(encoding="utf-8"), content)

        board_json = json.loads((hooks_dir / "m2-board.json").read_text(encoding="utf-8"))
        self.assertIn("agentStop", board_json["hooks"])
        self.assertIn("sessionEnd", board_json["hooks"])
        self.assertTrue((hooks_dir / "m2-board-hook.sh").is_file())

        # 2) Second install is idempotent (no-op)
        install_2 = self.router.install_m2_board_hook(hooks_dir=hooks_dir)
        self.assertTrue(install_2["ok"])
        self.assertFalse(install_2["updated_json"])
        self.assertFalse(install_2["updated_script"])
        for fname, content in preserved_fixtures.items():
            self.assertEqual((hooks_dir / fname).read_text(encoding="utf-8"), content)

        # 3) Test m2-board-hook.sh execution, SHA-256 fingerprint dedup, and 60s cooldown gate
        hook_script = hooks_dir / "m2-board-hook.sh"
        state_file = self.test_root / "hook-supervision-state.json"
        hook_state_dir = self.test_root / "hook-state"
        agent_fixture_file = self.test_root / "herdr-agents.json"
        linear_log_file = self.test_root / "linear-calls.log"
        fake_linear_script = self.test_root / "fake-linear-sync.py"
        fake_linear_script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            f"log = pathlib.Path({str(linear_log_file)!r})\n"
            "with log.open('a', encoding='utf-8') as f:\n"
            "    f.write((sys.argv[1] if len(sys.argv) > 1 else 'unknown') + '\\n')\n"
            "if 'get-issue' in sys.argv:\n"
            "    print(json.dumps({'ok': True, 'issue': {'identifier': 'TIA-463', 'description': ''}}))\n"
            "elif 'update-issue' in sys.argv:\n"
            "    print(json.dumps({'ok': True, 'issue': {'identifier': 'TIA-463'}}))\n",
            encoding="utf-8",
        )
        fake_linear_script.chmod(0o755)

        state_file.write_text(json.dumps({
            "schema_version": 1,
            "slots": [{
                "slot_id": "pew-telemetry",
                "run_label": "pew-telemetry",
                "topic_id": "pew-telemetry",
                "target_repo": "pew",
                "target": "m2-pew-r1",
                "pane_id": "w67:p1",
                "linear_issue": "TIA-463",
                "status": "working",
                "raw_status": "working",
                "visible_summary": "Running pew sync...",
            }],
        }), encoding="utf-8")
        agent_fixture_file.write_text(json.dumps({
            "agents": [{
                "name": "m2-pew-r1",
                "pane_id": "w67:p1",
                "topic_id": "pew-telemetry",
                "cwd": "/repo/pew",
                "agent": "copilot",
                "agent_status": "idle",
                "visible": "● pew sync completed with 0 errors",
            }]
        }), encoding="utf-8")

        base_env = {
            **__import__("os").environ,
            "HERDR_ENV": "1",
            "M2_HOOK_FOREGROUND": "1",
            "M2_ROUTER_SCRIPT": str(CANONICAL_ROUTER_PATH),
            "M2_SUPERVISION_STATE_FILE": str(state_file),
            "M2_BOARD_HOOK_STATE_DIR": str(hook_state_dir),
            "M2_HOOK_HERDR_AGENT_JSON": str(agent_fixture_file),
            "M2_LINEAR_SYNC_SCRIPT": str(fake_linear_script),
            "M2_SYNC_HUB_ISSUE": "TIA-463",
            "M2_BOARD_HOOK_COOLDOWN_SEC": "60",
            "M2_HOOK_DEFER_ON_COOLDOWN": "1",
        }

        # Run 1: state transitions working -> idle; fingerprint changes -> syncs Linear once
        run1 = subprocess.run(
            ["sh", str(hook_script)],
            input='{"hook_event_name":"agentStop"}\n',
            capture_output=True,
            text=True,
            env=base_env,
            check=False,
        )
        self.assertEqual(run1.returncode, 0, run1.stderr)
        updated_state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(updated_state["slots"][0]["status"], "idle")
        self.assertTrue((hook_state_dir / "last-board.sha256").is_file())
        calls_after_1 = linear_log_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls_after_1), 2)  # get-issue + update-issue

        # Run 2: state unchanged -> SHA-256 fingerprint matches -> 0 new Linear calls
        run2 = subprocess.run(
            ["sh", str(hook_script)],
            input='{"hook_event_name":"agentStop"}\n',
            capture_output=True,
            text=True,
            env=base_env,
            check=False,
        )
        self.assertEqual(run2.returncode, 0, run2.stderr)
        calls_after_2 = linear_log_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls_after_2), 2)  # still 2 (0 new API calls!)

        # Run 3: state changes within 60s cooldown -> records dirty marker without network call when deferring
        agent_fixture_file.write_text(json.dumps({
            "agents": [{
                "name": "m2-pew-r1",
                "pane_id": "w67:p1",
                "topic_id": "pew-telemetry",
                "cwd": "/repo/pew",
                "agent": "copilot",
                "agent_status": "idle",
                "visible": "● pew sync round 2 completed",
            }]
        }), encoding="utf-8")
        run3 = subprocess.run(
            ["sh", str(hook_script)],
            input='{"hook_event_name":"agentStop"}\n',
            capture_output=True,
            text=True,
            env=base_env,
            check=False,
        )
        self.assertEqual(run3.returncode, 0, run3.stderr)
        self.assertTrue((hook_state_dir / "linear-sync.dirty").is_file())
        self.assertEqual(len(linear_log_file.read_text(encoding="utf-8").splitlines()), 2)

        # Run 4: cooldown elapsed -> dirty marker flushes to Linear and clears dirty file
        (hook_state_dir / "last-linear-sync.epoch").write_text("100\n", encoding="utf-8")
        run4 = subprocess.run(
            ["sh", str(hook_script)],
            input='{"hook_event_name":"sessionEnd"}\n',
            capture_output=True,
            text=True,
            env=base_env,
            check=False,
        )
        self.assertEqual(run4.returncode, 0, run4.stderr)
        self.assertFalse((hook_state_dir / "linear-sync.dirty").exists())
        self.assertEqual(len(linear_log_file.read_text(encoding="utf-8").splitlines()), 4)

    def test_is_grok_bot_caller_detects_cli_flags_env_vars_and_herdr_pane_model(self):
        # Baseline: no flags, no Grok env vars, no Grok pane
        with patch.dict("os.environ", {
            "M2_CALLER_BOT": "",
            "BOT_KIND": "",
            "GROK_BOT": "",
            "COPILOT_MODEL": "",
            "OPENAI_MODEL": "",
            "ANTHROPIC_MODEL": "",
            "DSH_MODEL": "",
            "HERDR_MODEL": "",
            "MODEL": "",
            "HERDR_PANE_ID": "",
        }, clear=False):
            self.assertFalse(self.router.is_grok_bot_caller(probe_herdr=False))

            # (a) Explicit CLI flags / kwargs
            self.assertTrue(self.router.is_grok_bot_caller(caller_bot="grok", probe_herdr=False))
            self.assertTrue(self.router.is_grok_bot_caller(caller_bot="Cindy-Grok-Bot", probe_herdr=False))
            self.assertTrue(self.router.is_grok_bot_caller(no_supervision=True, probe_herdr=False))
            self.assertTrue(self.router.is_grok_bot_caller(no_routine=True, probe_herdr=False))
            ns_args = SimpleNamespace(caller_bot="grok", no_supervision=False, no_routine=False, no_herdr=True)
            self.assertTrue(self.router.is_grok_bot_caller(ns_args))

            # (b) Environment variables
            for truthy in ("1", "true", "TRUE", "yes", "grok-bot"):
                with patch.dict("os.environ", {"GROK_BOT": truthy}):
                    self.assertTrue(self.router.is_grok_bot_caller(probe_herdr=False))
            for env_var in (
                "M2_CALLER_BOT",
                "BOT_KIND",
                "COPILOT_MODEL",
                "OPENAI_MODEL",
                "ANTHROPIC_MODEL",
                "DSH_MODEL",
                "HERDR_MODEL",
                "MODEL",
            ):
                with patch.dict("os.environ", {env_var: "magpie/grok/grok-4.7"}):
                    self.assertTrue(self.router.is_grok_bot_caller(probe_herdr=False), f"failed for {env_var}")

            # (c) Caller's HERDR_PANE_ID model in herdr agent list
            with patch.dict("os.environ", {"HERDR_PANE_ID": "w12:p1"}):
                self.assertTrue(self.router.is_grok_bot_caller(
                    agent_records=[{"pane_id": "w12:p1", "model": "grok-4.7"}],
                ))
                self.assertTrue(self.router.is_grok_bot_caller(
                    agent_records=[{"pane_id": "w12:p1", "resolved_model": "magpie/grok/grok-4.6"}],
                ))
                self.assertFalse(self.router.is_grok_bot_caller(
                    agent_records=[{"pane_id": "w12:p1", "model": "gemini-4-argon"}],
                ))

                # Probe via runner when agent_records is None
                def fake_runner(cmd, *, timeout=3.0):
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({"agents": [{"pane_id": "w12:p1", "resolved_model": "magpie/grok/grok-4.7"}]}),
                        stderr="",
                    )

                self.assertTrue(self.router.is_grok_bot_caller(runner=fake_runner, probe_herdr=True))

    def test_grok_bot_mode_disables_supervision_in_plan_apply_and_watch_unless_force_watch(self):
        sessions = [
            {
                "session_id": "shared-m2",
                "target_repo": "shared-ci",
                "title": "shared-ci",
                "status": "idle",
                "cwd": "/repo/shared-ci",
                "source": "herdr",
                "herdr_target": "shared-m2",
                "pane_id": "w1:p1",
                "workspace_id": "w1",
            },
        ]
        # 1) --plan marks quota_protection_mode = grok_bot_no_supervision and annotates preview_markdown & preview_text
        plan = self.router.build_plan(
            "检查 shared-ci 门禁状态",
            sessions,
            mock_jev={},
            transport="stdout",
            caller_bot="grok",
            no_sync_linear=True,
        )
        self.assertEqual(plan.get("quota_protection_mode"), "grok_bot_no_supervision")
        self.assertTrue(plan["quota_protection"]["active"])
        self.assertTrue(plan["quota_protection"]["supervision_disabled"])
        self.assertTrue(plan["quota_protection"]["routine_disabled"])
        self.assertIn("quota_protection_mode: grok_bot_no_supervision", plan["preview_markdown"])
        self.assertIn("quota_protection_mode: grok_bot_no_supervision", self.router.preview_text(plan))

        # 2) --apply dispatches normally but suppresses watchdog_tasks and watchdog_cmd
        plan_file = self.test_root / "grok-plan.json"
        receipt_file = self.test_root / "grok-apply.json"
        state_file = self.test_root / "grok-state.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")

        applied = self.router.apply_plan(
            plan,
            approve=True,
            plan_file=plan_file,
            apply_receipt_file=receipt_file,
            state_file=state_file,
            transport="stdout",
            no_sync_linear=True,
        )
        self.assertTrue(applied["ok"])
        self.assertEqual(len(applied["receipts"]), 1)
        self.assertIsNone(applied["receipts"][0]["watchdog_cmd"])
        self.assertIsNone(applied["receipts"][0]["watchdog_copilot_cli"])
        self.assertEqual(applied["watchdog_tasks"], [])
        self.assertIsNone(applied["watchdog_cmd"])
        self.assertIsNone(applied["watchdog_copilot_cli"])
        self.assertEqual(applied["quota_protection_mode"], "grok_bot_no_supervision")
        self.assertTrue(applied["quota_protection"]["active"])

        # 3) --watch short-circuits in 0s without calling sleep_fn or polling
        sleep_calls: list[float] = []
        watch_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=applied,
            state_file=state_file,
            no_sync_linear=True,
            sleep_fn=lambda sec: sleep_calls.append(sec),
        )
        self.assertTrue(watch_res["ok"])
        self.assertTrue(watch_res["all_settled"])
        self.assertTrue(watch_res["skipped"])
        self.assertEqual(watch_res["polls"], 0)
        self.assertEqual(watch_res["reason"], "grok_bot_supervision_disabled")
        self.assertEqual(watch_res["quota_protection_mode"], "grok_bot_no_supervision")
        self.assertEqual(sleep_calls, [])

        # 4) --force-watch overrides the Grok Bot short-circuit and runs normal watch
        forced_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=applied,
            state_file=state_file,
            force_watch=True,
            no_sync_linear=True,
            sleep_fn=lambda sec: sleep_calls.append(sec),
        )
        self.assertTrue(forced_res["ok"])
        self.assertFalse(forced_res.get("skipped", False))
        self.assertEqual(forced_res["polls"], 1)

    def test_m3_topic_only_forwarding_and_m2_goal_boundary_contract(self):
        calls = []

        def poster(url, payload, **kwargs):
            calls.append((url, payload, kwargs))
            return {"choices": [{"message": {"content": json.dumps({
                "route": "ROUTE_SINGLE",
                "reason": "route follow-up by topic to existing M2",
                "targets": [{
                    "target_repo": "AIDash",
                    "session_id": "aidash-m2-r1",
                    "sub_prompt": "新增跨端 iCloud AI 接单引擎",
                    "wave_order": 1,
                    "rag_context_hint": None,
                }],
            })}}]}

        with patch.object(self.router, "_post_json", side_effect=poster):
            self.router._request_magpie(
                "在 AIDash 新增跨端 iCloud AI 接单引擎",
                [{
                    "session_id": "aidash-m2-r1",
                    "target_repo": "AIDash",
                    "recent_session_context": {
                        "turns": [{"user": "调整卡片圆角", "assistant": "已完成微调"}],
                        "summary": "user: 调整卡片圆角 -> assistant: 已完成微调",
                    },
                }],
                base_url="http://127.0.0.1:3425/",
                model="group/steering",
            )

        system_prompt = calls[0][1]["messages"][0]["content"]
        self.assertIn("NEVER pre-package or rewrite a follow-up instruction as a Hot-Append", system_prompt)
        self.assertIn("handoff/<goal-2>/spec.md", system_prompt)
        self.assertIn("M2-Dispatcher", system_prompt)

        m3_skill = (ROOT / "skills" / "personal-m2-assistant" / "SKILL.md").read_text(encoding="utf-8")
        m2_skill = (ROOT / "skills" / "m2-dispatcher" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("M3 只管按业务话题直接转发", m3_skill)
        self.assertIn("handoff/<goal-2>/spec.md", m3_skill)
        self.assertIn("Goal 边界判定（微调 vs. 独立新 Feature）", m2_skill)
        self.assertIn("跨端 iCloud AI 接单引擎", m2_skill)
        self.assertIn("handoff/<goal-2>/spec.md", m2_skill)
        self.assertIn("严禁把两个不同 Feature 塞进同一个 `spec.md`", m2_skill)

    def test_classify_permission_prompt_unblocks_whitelisted_mcp_tools_and_blocks_dangerous_mcp_tools(self):
        # 1) Real Copilot CLI TUI boxed prompt for Linear "Save issue" (even with inner JSON containing "ask_user?" / "Proceed with")
        boxed_linear_save_issue = (
            "╭──────────────────────────────────────────────────────────────────────────────────────────────────╮\n"
            "│ Save issue                                                                                       │\n"
            "│ ──────────────────────────────────────────────────────────────────────────────────────────────── │\n"
            "│ ╭──────────────────────────────────────────────────────────────────────────────────────────────╮ │\n"
            "│ │ {                                                                                            │ │\n"
            "│ │   \"id\": \"TIA-566\",                                                                         │ │\n"
            "│ │   \"description\": \"严守 ask_user 与 Proceed with? 拦截红线，保持 owner_decision_required\" │ │\n"
            "│ │ }                                                                                            │ │\n"
            "│ ╰──────────────────────────────────────────────────────────────────────────────────────────────╯ │\n"
            "│                                                                                                  │\n"
            "│ Do you want to use this tool?                                                                    │\n"
            "│                                                                                                  │\n"
            "│ ❯ 1. Yes                                                                                         │\n"
            "│   2. Yes, and don't ask again for tool \"Save issue\" from \"linear\" in this repo (~/Development) │\n"
            "│   3. No, and tell Copilot what to do differently (Esc to stop)                                   │\n"
            "│                                                                                                  │\n"
            "│ ↑/↓ to navigate · enter to select · esc to cancel                                                │\n"
            "╰──────────────────────────────────────────────────────────────────────────────────────────────────╯\n"
        )
        sent: list[list[str]] = []
        res_save_issue = self.router._classify_permission_prompt(
            boxed_linear_save_issue,
            target_cwd="~/Development/user-skills",
            target_ref="m2-skills-r1",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(res_save_issue["action"], "auto_unblocked")
        self.assertEqual(res_save_issue["kind"], "whitelisted_mcp_tool")
        self.assertEqual(res_save_issue["mcp_server"], "linear")
        self.assertEqual(res_save_issue["keys"], ["down", "enter"])
        self.assertEqual(sent[-1], ["herdr", "agent", "send-keys", "m2-skills-r1", "down", "enter"])

        # 2) Linear board tools (Save comment, Get issue, List issues, List comments, List projects, List milestones) + read-only ADO/GitHub
        safe_mcp_cases = [
            ('2. Yes, and don\'t ask again for tool "Save comment" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "Get issue" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "List issues" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "List comments" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "List projects" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "List milestones" from "linear" in this repo', "linear"),
            ('2. Yes, and don\'t ask again for tool "wit_work_item" from "ado" in this repo', "ado"),
            ('2. Yes, and don\'t ask again for tool "repo_pull_request" from "ado-edge" in this repo', "ado-edge"),
            ('2. Yes, and don\'t ask again for tool "get_file_contents" from "github-mcp-server" in this repo', "github-mcp-server"),
            ('2. Yes, and don\'t ask again for tool "search_code" from "github-mcp-server" in this repo', "github-mcp-server"),
        ]
        for opt2_line, expected_server in safe_mcp_cases:
            with self.subTest(opt2_line=opt2_line):
                dialog = (
                    "Do you want to use this tool?\n"
                    "❯ 1. Yes\n"
                    f"  {opt2_line}\n"
                    "  3. No (Esc)\n"
                )
                res = self.router._classify_permission_prompt(dialog, target_cwd="~/Development/user-skills")
                self.assertEqual(res["action"], "auto_unblocked")
                self.assertEqual(res["kind"], "whitelisted_mcp_tool")
                self.assertEqual(res["mcp_server"], expected_server)
                self.assertEqual(res["keys"], ["down", "enter"])

        # Fallback to ["enter"] when option 2 is absent on a whitelisted MCP tool
        single_opt_dialog = (
            "Save comment (MCP: linear)\n"
            "Do you want to use this tool?\n"
            "❯ 1. Yes\n"
            "  3. No (Esc)\n"
        )
        res_single_opt = self.router._classify_permission_prompt(single_opt_dialog, target_cwd="~/Development/user-skills")
        self.assertEqual(res_single_opt["action"], "auto_unblocked")
        self.assertEqual(res_single_opt["keys"], ["enter"])

        # 3) Dangerous / write / delete / external-message / unknown MCP tools MUST be blocked
        dangerous_mcp_cases = [
            '2. Yes, and don\'t ask again for tool "Delete comment" from "linear" in this repo',
            '2. Yes, and don\'t ask again for tool "Delete attachment" from "linear" in this repo',
            '2. Yes, and don\'t ask again for tool "Share issue" from "linear" in this repo',
            '2. Yes, and don\'t ask again for tool "Merge diff" from "linear" in this repo',
            '2. Yes, and don\'t ask again for tool "wit_work_item_write" from "ado" in this repo',
            '2. Yes, and don\'t ask again for tool "wit_work_item_comment_write" from "ado" in this repo',
            '2. Yes, and don\'t ask again for tool "repo_pull_request_write" from "ado" in this repo',
            '2. Yes, and don\'t ask again for tool "pipelines_write" from "ado-edge" in this repo',
            '2. Yes, and don\'t ask again for tool "create_pull_request" from "github-mcp-server" in this repo',
            '2. Yes, and don\'t ask again for tool "send_message" from "teams" in this repo',
            '2. Yes, and don\'t ask again for tool "send_email" from "outlook" in this repo',
            '2. Yes, and don\'t ask again for tool "custom_exec" from "unknown-mcp" in this repo',
        ]
        sent_bad: list[list[str]] = []
        for bad_opt2 in dangerous_mcp_cases:
            with self.subTest(bad_opt2=bad_opt2):
                bad_dialog = (
                    "Do you want to use this tool?\n"
                    "❯ 1. Yes\n"
                    f"  {bad_opt2}\n"
                    "  3. No (Esc)\n"
                )
                res_bad = self.router._classify_and_unblock_dialog(
                    bad_dialog,
                    target_ref="m2-skills-r1",
                    target_cwd="~/Development/user-skills",
                    live_status="blocked",
                    auto_unblock_enabled=True,
                    runner=lambda args, **kw: (sent_bad.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
                )
                self.assertEqual(res_bad["action"], "owner_decision")
                self.assertEqual(res_bad["kind"], "non_whitelisted_mcp_tool")
                self.assertEqual(res_bad["blocked_reason"], "owner_decision_required")
                self.assertEqual(res_bad["keys"], [])
        self.assertEqual(sent_bad, [])

    def test_classify_permission_prompt_allows_homebrew_symlink_arrows_and_enforces_root_redlines(self):
        # 1) /opt/homebrew symlink -> /opt/homebrew/Cellar/... (boxed and inline) is allowed with ["down", "enter"]
        boxed_homebrew_symlink = (
            "╭──────────────────────────────────────────────────────────────────────────────────────╮\n"
            "│ Allow path access                                                                    │\n"
            "│ ──────────────────────────────────────────────────────────────────────────────────── │\n"
            "│ This action may read or write the following path outside the paths currently allowed │\n"
            "│ ╭──────────────────────────────────────────────────────────────────────────────────╮ │\n"
            "│ │ /opt/homebrew/bin/swiftlint -> /opt/homebrew/Cellar/swiftlint/0.63.2/bin/swiftlint │ │\n"
            "│ ╰──────────────────────────────────────────────────────────────────────────────────╯ │\n"
            "│ Do you want to allow this?                                                           │\n"
            "│ ❯ 1. Yes                                                                             │\n"
            "│   2. Yes, and remember this path for this session                                    │\n"
            "│   3. No (Esc)                                                                        │\n"
            "╰──────────────────────────────────────────────────────────────────────────────────────╯\n"
        )
        sent: list[list[str]] = []
        res_hb = self.router._classify_permission_prompt(
            boxed_homebrew_symlink,
            target_cwd="~/Development/Sapphire",
            target_ref="m2-sapphire-r1",
            live_status="blocked",
            auto_unblock_enabled=True,
            runner=lambda args, **kw: (sent.append(args), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        )
        self.assertEqual(res_hb["action"], "auto_unblocked")
        self.assertEqual(res_hb["kind"], "allow_path_access")
        self.assertEqual(res_hb["keys"], ["down", "enter"])
        self.assertEqual(sent[-1], ["herdr", "agent", "send-keys", "m2-sapphire-r1", "down", "enter"])

        # Relative symlink target under /opt/homebrew/bin -> ../Cellar/... and /opt/homebrew/opt & /usr/local/Cellar
        for safe_pkg_path in (
            "/opt/homebrew/bin/rg -> ../Cellar/ripgrep/14.1.1/bin/rg",
            "/opt/homebrew/opt/llvm/bin/clang",
            "/usr/local/Cellar/cmake/3.30.0/bin/cmake",
        ):
            with self.subTest(safe_pkg_path=safe_pkg_path):
                res_pkg = self.router._classify_permission_prompt(
                    f"Allow path access to {safe_pkg_path}?\n❯ 1. Yes\n  2. Yes, and remember this path for this session\n",
                    target_cwd="~/Development/user-skills",
                )
                self.assertEqual(res_pkg["action"], "auto_unblocked")
                self.assertEqual(res_pkg["kind"], "allow_path_access")
                self.assertEqual(res_pkg["keys"], ["down", "enter"])

        # 2) Non-negotiable red lines (/, /Volumes, user home root, ~, symlink escape to /etc/passwd or /tmp) MUST be blocked
        home_dir = str(Path.home())
        users_root = str(Path.home().parent)
        other_user_home = str(Path.home().parent / "other_user")
        redline_paths = [
            "/",
            "/Volumes",
            users_root,
            home_dir,
            other_user_home,
            "~",
            "/etc/passwd",
            "/opt/homebrew/bin/evil -> /etc/passwd",
            "/opt/homebrew/bin/evil -> ../../../etc/passwd",
            "/opt/homebrew/bin/evil -> /tmp/payload",
            "/opt/homebrew/etc/my.cnf",
        ]
        for forbidden_path in redline_paths:
            with self.subTest(forbidden_path=forbidden_path):
                boxed_forbidden = (
                    "╭──────────────────────────────────────────────────────╮\n"
                    "│ Allow path access                                    │\n"
                    "│ ──────────────────────────────────────────────────── │\n"
                    "│ ╭──────────────────────────────────────────────────╮ │\n"
                    f"│ │ {forbidden_path}                                 │ │\n"
                    "│ ╰──────────────────────────────────────────────────╯ │\n"
                    "│ Do you want to allow this?                           │\n"
                    "│ ❯ 1. Yes                                             │\n"
                    "│   2. Yes, and remember this path for this session    │\n"
                    "│   3. No (Esc)                                        │\n"
                    "╰──────────────────────────────────────────────────────╯\n"
                )
                res_redline = self.router._classify_permission_prompt(
                    boxed_forbidden,
                    target_cwd="~/Development/user-skills",
                )
                self.assertEqual(res_redline["action"], "owner_decision", f"redline path was not blocked: {forbidden_path}")
                self.assertEqual(res_redline["blocked_reason"], "owner_decision_required")
                self.assertEqual(res_redline["keys"], [])

    def test_plan_reads_spaces_and_agents_from_issue_cache_without_herdr_calls(self):
        # Populate Linear Hub Issue TIA-463 description with stored spaces + agents + in_flight
        remote_issue = {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "description": ""}

        def fake_linear_runner(args, **kwargs):
            if "get-issue" in args:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            if "update-issue" in args:
                remote_issue["description"] = args[args.index("--description") + 1]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            raise AssertionError(args)

        cache_path = self.test_root / "m2-cross-device-sync-cache.json"
        board = self.router._compute_board_rollup({
            "schema_version": 1,
            "slots": [
                {
                    "slot_id": "aidash-aidata",
                    "run_label": "aidash-aidata",
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "target": "m2-aidash-aidata-r1",
                    "pane_id": "wC7:p1",
                    "linear_issue": "TIA-616",
                    "status": "working",
                    "m1_progress": "T2-aidash-icloud-sync (in_progress)",
                }
            ],
        })
        sync_res = self.router.sync_cross_device_hub(
            board,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            cache_path=cache_path,
            linear_runner=fake_linear_runner,
            spaces=[
                {"workspace_id": "wC7", "label": "AIDash"},
                {"workspace_id": "w7N", "label": "Sapphire"},
            ],
            agents=[
                {
                    "session_id": "m2-aidash-aidata-r1",
                    "herdr_target": "m2-aidash-aidata-r1",
                    "pane_id": "wC7:p1",
                    "workspace_id": "wC7",
                    "workspace_label": "AIDash",
                    "topic_id": "aidash-aidata",
                    "target_repo": "AIDash",
                    "status": "working",
                    "cwd": "~/Development/AIDash",
                }
            ],
        )
        self.assertTrue(sync_res["ok"])
        parsed_state = self.router.parse_cross_device_hub_description(remote_issue["description"])["state"]
        mbp_shard = parsed_state["devices"]["MacBook-Pro"]
        self.assertEqual(len(mbp_shard["spaces"]), 2)
        self.assertEqual(mbp_shard["agents"][0]["session_id"], "m2-aidash-aidata-r1")

        # Now run discover_sessions & build_plan with prefer_issue_cache=True and a runner that fails if herdr is called
        def forbid_herdr_runner(args, **kwargs):
            raise AssertionError(f"herdr must NOT be called during cached --plan: {args}")

        sessions, warnings = self.router.discover_sessions(
            prefer_issue_cache=True,
            local_hostname="MacBook-Pro",
            include_dsh=False,
            runner=forbid_herdr_runner,
        )
        self.assertEqual(warnings, [])
        self.assertEqual(sessions.discovery_source, "issue_cache")
        self.assertEqual({w["workspace_id"] for w in sessions.workspaces}, {"wC7", "w7N"})
        self.assertEqual(sessions[0]["session_id"], "m2-aidash-aidata-r1")
        self.assertEqual(sessions[0]["pane_id"], "wC7:p1")

        plan = self.router.build_plan(
            "继续推进 AIDash 指标并新建 Sapphire 通知会话",
            sessions,
            local_hostname="MacBook-Pro",
            runner=forbid_herdr_runner,
            prefer_issue_cache=True,
            mock_magpie={
                "route": "ROUTE_CROSS_SESSION",
                "targets": [
                    {
                        "topic_id": "aidash-aidata",
                        "target_repo": "AIDash",
                        "session_id": "m2-aidash-aidata-r1",
                        "sub_prompt": "继续推进 AIDash 指标",
                        "wave_order": 1,
                    },
                    {
                        "topic_id": "sapphire-notification",
                        "target_repo": "bing-growth-sapphire-app",
                        "sub_prompt": "检查通知开关",
                        "wave_order": 2,
                    },
                ],
            },
        )
        self.assertEqual(plan["discovery"]["source"], "issue_cache")
        self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertEqual(plan["targets"][0]["session_id"], "m2-aidash-aidata-r1")
        self.assertEqual(plan["targets"][0]["target_workspace_id"], "wC7")
        self.assertEqual(plan["targets"][1]["m2_status"], "NEW_M2")
        self.assertEqual(plan["targets"][1]["target_workspace_id"], "w7N")

        # Also verify CLI --plan defaults to Issue cache and never invokes --herdr-bin
        cli_res = subprocess.run(
            [
                str(CANONICAL_ROUTER_PATH),
                "--plan",
                "--message", "继续推进 AIDash 指标",
                "--local-hostname", "MacBook-Pro",
                "--herdr-bin", "/nonexistent/herdr-must-not-be-called",
                "--no-dsh",
                "--no-sync-linear",
                "--mock-magpie-json", json.dumps({
                    "route": "ROUTE_SINGLE",
                    "targets": [{
                        "topic_id": "aidash-aidata",
                        "target_repo": "AIDash",
                        "session_id": "m2-aidash-aidata-r1",
                        "sub_prompt": "继续推进 AIDash",
                        "wave_order": 1,
                    }],
                }),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
        cli_plan = json.loads(cli_res.stdout)
        self.assertEqual(cli_plan["discovery"]["source"], "issue_cache")
        self.assertEqual(cli_plan["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertEqual(cli_plan["targets"][0]["session_id"], "m2-aidash-aidata-r1")
        self.assertEqual(cli_plan["targets"][0]["target_workspace_id"], "wC7")

    def test_apply_emits_background_sync_task_and_sync_herdr_to_issue_updates_tia463(self):
        remote_issue = {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "description": ""}
        linear_calls: list[list[str]] = []

        def fake_linear_runner(args, **kwargs):
            linear_calls.append(list(args))
            if "get-issue" in args:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            if "update-issue" in args:
                remote_issue["description"] = args[args.index("--description") + 1]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_issue}), stderr="")
            raise AssertionError(args)

        plan_file = self.test_root / "plan.json"
        receipt_file = self.test_root / "apply.json"
        state_file = self.test_root / "state.json"
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-bg-sync-01",
            "approval": {"approved": False},
            "discovery": {"workspaces": []},
            "targets": [{
                "wave_order": 1,
                "topic_id": "voxpocket",
                "target_repo": "VoxPocket",
                "space": "VoxPocket",
                "space_aliases": [],
                "m2_status": "NEW_M2",
                "transport": "herdr",
                "cwd": "~/Development/VoxPocket",
                "sub_prompt": "实现语音转写流式优化",
                "linear_issue": "TIA-565",
                "dispatch_script": "/tmp/fake-herdr-dispatch",
            }],
        }
        plan_file.write_text(json.dumps(plan), encoding="utf-8")

        def apply_runner(args, **kwargs):
            if args[1:3] == ["workspace", "list"]:
                return SimpleNamespace(returncode=0, stdout="[]", stderr="")
            if args[0] == "/tmp/fake-herdr-dispatch":
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"ok": True, "workspace_id": "wVox", "pane_id": "wVox:p1", "reused_existing": False}),
                    stderr="",
                )
            raise AssertionError(f"apply_plan must not block on extra herdr calls: {args}")

        applied = self.router.apply_plan(
            plan,
            approve=True,
            plan_file=plan_file,
            apply_receipt_file=receipt_file,
            state_file=state_file,
            local_hostname="MacBook-Pro",
            runner=apply_runner,
        )
        self.assertTrue(applied["ok"])
        self.assertIsNotNone(applied["post_apply_sync_cmd"])
        self.assertIn("--sync-herdr-to-issue", applied["post_apply_sync_cmd"])
        self.assertEqual(applied["post_apply_sync_task"]["tool"], "bash")
        self.assertEqual(applied["post_apply_sync_task"]["mode"], "async")
        self.assertTrue(applied["post_apply_sync_task"]["detach"])
        self.assertEqual(applied["post_apply_sync_task"]["shellId"], "sync-m2-issue-m2p-bg-sync-01")
        self.assertTrue(applied["linear_sync"].get("deferred_to_background_task"))
        self.assertEqual(linear_calls, [])

        # Now run the background task (`sync_herdr_inventory_to_issue`) which scans live Herdr spaces + agents and writes to TIA-463
        def bg_herdr_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [
                    {"pane_id": "wVox:p1", "workspace_id": "wVox", "name": "m2-voxpocket-r1", "agent": "copilot", "status": "working", "cwd": "~/Development/VoxPocket", "topic_id": "voxpocket"},
                ]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [
                    {"pane_id": "wVox:p1", "workspace_id": "wVox", "name": "m2-voxpocket-r1", "agent": "copilot", "agent_status": "working", "cwd": "~/Development/VoxPocket", "topic_id": "voxpocket", "visible": "Working on VoxPocket"},
                ]}), stderr="")
            if cmd == ["workspace", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"workspaces": [
                    {"workspace_id": "wVox", "label": "VoxPocket", "tab_count": 1, "pane_count": 1, "agent_status": "working"},
                ]}), stderr="")
            raise AssertionError(args)

        bg_sync_res = self.router.sync_herdr_inventory_to_issue(
            state_file=state_file,
            plan_file=plan_file,
            apply_receipt_file=receipt_file,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            linear_runner=fake_linear_runner,
            runner=bg_herdr_runner,
        )
        self.assertTrue(bg_sync_res["ok"])
        self.assertEqual(bg_sync_res["spaces_count"], 1)
        self.assertEqual(bg_sync_res["agents_count"], 1)
        self.assertTrue(bg_sync_res["linear_sync"]["ok"])
        self.assertTrue(bg_sync_res["linear_sync"]["updated"])
        self.assertNotIn("`wVox:p1`", remote_issue["description"])
        parsed_after = self.router.parse_cross_device_hub_description(remote_issue["description"])["state"]
        self.assertEqual(parsed_after["devices"]["MacBook-Pro"]["agents"][0]["pane_id"], "wVox:p1")
        self.assertEqual(parsed_after["devices"]["MacBook-Pro"]["spaces"][0]["workspace_id"], "wVox")
        self.assertEqual(parsed_after["devices"]["MacBook-Pro"]["agents"][0]["session_id"], "m2-voxpocket-r1")

    def test_watch_writes_completion_and_blocked_results_directly_to_target_issues(self):
        remote_hub = {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "description": ""}
        comments_posted: list[tuple[str, str]] = []
        ledger_syncs: list[str] = []

        def fake_linear_runner(args, **kwargs):
            if "get-issue" in args:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_hub}), stderr="")
            if "update-issue" in args:
                remote_hub["description"] = args[args.index("--description") + 1]
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "issue": remote_hub}), stderr="")
            if "comment" in args:
                cid = args[args.index("--id") + 1]
                cbody = args[args.index("--body") + 1]
                comments_posted.append((cid, cbody))
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "identifier": cid}), stderr="")
            if "sync-ledger" in args:
                hdir = args[args.index("--handoff-dir") + 1]
                ledger_syncs.append(hdir)
                return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
            raise AssertionError(args)

        handoff_dir = self.test_root / "handoff" / "wat-email-goal"
        handoff_dir.mkdir(parents=True)
        (handoff_dir / "ledger.md").write_text(
            "# Goal: wat-email-goal\n- status: done\n- Linear: TIA-373\n## Tasks\n| ID | 依赖 | 标题 | 负责 | 状态 | PR |\n| TK1 | — | Email Jev | writer | done | #12 |\n## Events\n- 2026-11-20T15:35:00+08:00 | EVT=GOAL_DONE | id=E9 | note=PR #12 merged\n",
            encoding="utf-8",
        )
        state_file = self.test_root / "watch-issue-state.json"
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-watch-writeback",
            "targets": [{
                "slot_id": "info-email",
                "wave_order": 1,
                "topic_id": "info-email",
                "target_repo": "dsh-personal-plugins",
                "herdr_target": "m2-info-email-r1",
                "pane_id": "w7J:p1",
                "transport": "herdr",
                "cwd": "~/Development/dsh-personal-plugins",
                "linear_issue": "TIA-373",
                "handoff_dir": str(handoff_dir),
                "sub_prompt": "完成 Email Jev 拆分并归档 TIA-373",
            }],
        }

        def watch_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w7J:p1", "name": "m2-info-email-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w7J:p1", "name": "m2-info-email-r1", "agent_status": "done", "completion_seq": 2}]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="● PR #12 merged and verified with 0 errors", stderr="")
            raise AssertionError(args)

        watch_res = self.router.watch_dispatched_m2(
            plan,
            watch_target="info-email",
            state_file=state_file,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            linear_runner=fake_linear_runner,
            runner=watch_runner,
            max_polls=1,
        )
        self.assertTrue(watch_res["ok"])
        self.assertTrue(watch_res["all_settled"])
        self.assertEqual(len(watch_res["target_issue_writes"]), 1)
        write_rec = watch_res["target_issue_writes"][0]
        self.assertTrue(write_rec["ok"])
        self.assertTrue(write_rec["updated"])
        self.assertEqual(write_rec["issue"], "TIA-373")
        self.assertEqual(write_rec["method"], "linear_comment")
        self.assertTrue(write_rec["ledger_synced"])
        self.assertEqual(len(comments_posted), 1)
        self.assertEqual(comments_posted[0][0], "TIA-373")
        self.assertIn("<!-- M2-WATCH-REPORT:m2p-watch-writeback:info-email:r1:done -->", comments_posted[0][1])
        self.assertIn("PR #12 merged and verified with 0 errors", comments_posted[0][1])
        self.assertEqual(len(ledger_syncs), 1)

        # Re-running watch on the same settled state is idempotent and does not duplicate comments on TIA-373
        watch_res_2 = self.router.watch_dispatched_m2(
            plan,
            watch_target="info-email",
            state_file=state_file,
            hub_issue="TIA-463",
            local_hostname="MacBook-Pro",
            linear_runner=fake_linear_runner,
            runner=watch_runner,
            max_polls=1,
        )
        self.assertTrue(watch_res_2["target_issue_writes"][0]["ok"])
        self.assertFalse(watch_res_2["target_issue_writes"][0]["updated"])
        self.assertEqual(watch_res_2["target_issue_writes"][0]["skipped_reason"], "already_reported")
        self.assertEqual(len(comments_posted), 1)

    def test_positive_and_counter_case_replay_self_disclosing_drawer_pointers(self):
        # Positive Case Replay: valid --board-fingerprint succeeds cleanly via m2-dispatcher wrapper
        pos_proc = subprocess.run(
            ["python3", str(ROUTER_PATH), "--board-fingerprint", "--state-file", str(self.test_root / "state.json"), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(pos_proc.returncode, 0, pos_proc.stderr)
        self.assertTrue(json.loads(pos_proc.stdout)["ok"])

        # Counter-Case Replay: missing mode flag or --apply without --plan-file emits self-disclosing pointers to bots-and-agents.md & pr-dag-auto-heal.md
        neg_mode = subprocess.run(
            ["python3", str(ROUTER_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(neg_mode.returncode, 2)
        self.assertIn("skills/m2-dispatcher/references/bots-and-agents.md", neg_mode.stderr)
        self.assertIn("skills/m2-dispatcher/references/pr-dag-auto-heal.md", neg_mode.stderr)
        self.assertIn("skills/team-lead/references/runtime-profiles.yaml", neg_mode.stderr)

        neg_apply = subprocess.run(
            ["python3", str(ROUTER_PATH), "--apply"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(neg_apply.returncode, 2)
        self.assertIn("skills/m2-dispatcher/references/bots-and-agents.md", neg_apply.stderr)
        self.assertIn("skills/m2-dispatcher/references/pr-dag-auto-heal.md", neg_apply.stderr)

    def test_howto_prompts_route_to_isolated_skills_howto_space(self):
        domain_map = self.router.load_domain_map()
        topics = {item["topic_id"]: item for item in domain_map["topics"]}
        self.assertIn("skills-howto", topics)
        self.assertEqual(topics["skills-howto"]["space"], "skills-howto")
        self.assertEqual(topics["skills-howto"]["target_repo"], "user-skills")
        self.assertNotIn("howto", [kw.lower() for kw in topics["skills-workflow"]["keywords"]])

        with patch.object(self.router, "_request_magpie", side_effect=OSError("offline")), patch.object(
            self.router, "_jev_decision", return_value=None
        ):
            plan = self.router.build_plan("/howto 细化：暗黑模式系统外观跟随与五元组校验", [])
        self.assertEqual(len(plan["targets"]), 1)
        self.assertEqual(plan["targets"][0]["topic_id"], "skills-howto")
        self.assertEqual(plan["targets"][0]["space"], "skills-howto")
        self.assertEqual(plan["targets"][0]["target_repo"], "user-skills")

    def test_m2p_00f95b6c8e_reproduction_and_end_to_end_cindy_return_bridge_fix(self):
        """Reproduce m2p-00f95b6c8e (learning-and-blog2 -> m2-learning-and-blog-d35b62-r1) and verify full fix."""
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        state_file = self.test_root / "m2p-00f95b6c8e-state.json"
        plan_file = self.test_root / "m2p-00f95b6c8e-plan.json"
        receipt_file = self.test_root / "m2p-00f95b6c8e-receipt.json"
        mock_cindy = {
            "send_to_session": {
                "ok": True,
                "wake_kind": "resumed",
                "delivery_state": "accepted",
                "target_session_id": source_sid,
                "sessionUrl": f"cindy://session/{source_sid}?device=local",
            }
        }
        plan = self.router.build_plan(
            "新的任务：单开一个 M2，负责 Swift / SwiftUI 学习文章与现有 Skills 的覆盖核对及去重并回传 M3。",
            [],
            targets_json=[{
                "topic_id": "learning-and-blog",
                "target_repo": "Personal",
                "space": "学习与写博客",
                "cwd": "~/Development/Personal",
                "sub_prompt": "负责 Swift / SwiftUI 学习文章与现有 Skills 的覆盖核对及去重，完成后回传 M3。",
                "wave_order": 1,
            }],
            transport="herdr",
            source_cindy_session_id=source_sid,
            source_cindy_device_id="local",
            source_cindy_workspace_kind="dialogue",
            verify_cindy_source=True,
            mock_cindy_mcp=mock_cindy,
            state_file=state_file,
            no_sync_linear=True,
        )
        plan["plan_id"] = "m2p-00f95b6c8e"
        self.assertEqual(plan["cindy_callback_status"], "configured")
        self.assertTrue(plan["cindy_callback"]["configured"])
        self.assertTrue(plan["cindy_callback"]["verified"])
        self.assertEqual(plan["cindy_callback"]["source_session_id"], source_sid)
        self.assertEqual(plan["cindy_callback"]["source_device_id"], "local")
        self.assertTrue(plan["cindy_callback"]["source_device_name"])
        self.assertEqual(plan["cindy_callback"]["workspace_kind"], "dialogue")
        self.assertIn("Cindy Callback**: `configured`", plan["preview_markdown"])
        # Explicit --transport herdr overrides auto_cindy_when_from_cindy for Herdr M2 + Cindy callback testing
        self.assertEqual(plan["targets"][0]["transport"], "herdr")
        plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

        dispatched_prompts: list[str] = []

        def apply_runner(args, **kwargs):
            if "--new-workspace" in args:
                p_idx = args.index("--prompt") + 1
                dispatched_prompts.append(args[p_idx])
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"ok": True, "workspace_id": "wKJ", "pane_id": "wKJ:p1", "reused_existing": False}),
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")

        with patch.dict("os.environ", {"HERDR_BIN": "herdr"}):
            applied = self.router.apply_plan(
                plan,
                approve=True,
                plan_file=plan_file,
                apply_receipt_file=receipt_file,
                state_file=state_file,
                no_sync_linear=True,
                mock_cindy_mcp=mock_cindy,
                runner=apply_runner,
            )
        self.assertTrue(applied["ok"])
        self.assertEqual(applied["cindy_callback_status"], "configured")
        self.assertEqual(len(dispatched_prompts), 1)
        self.assertIn("[Cindy callback contract]", dispatched_prompts[0])
        self.assertIn(f"source_cindy_session_id: {source_sid}", dispatched_prompts[0])
        self.assertIn("--deliver-cindy-report", dispatched_prompts[0])

        # Simulate m2p-00f95b6c8e watch:
        # Poll 0: herdr pane list & agent list return empty [], but herdr agent get m2-learning-and-blog-d35b62-r1 recovers it as working
        # Poll 1: herdr agent list returns idle with completion_seq=813 and summary
        poll_idx = {"n": 0}
        spawned_name = applied["receipts"][0]["target"]

        def watch_runner(args, **kwargs):
            cmd = args[1:3]
            p = poll_idx["n"]
            if p == 0 and cmd in (["pane", "list"], ["agent", "list"]):
                return SimpleNamespace(returncode=0, stdout="{}", stderr="")
            if cmd == ["agent", "get"] and args[3] == spawned_name:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({
                        "id": "cli:agent:get",
                        "result": {
                            "agent": {
                                "name": spawned_name,
                                "pane_id": "wKJ:p1",
                                "agent_status": "working" if p == 0 else "idle",
                                "completion_seq": 812 if p == 0 else 813,
                                "state_change_seq": 812 if p == 0 else 813,
                            },
                            "type": "agent_info",
                        },
                    }),
                    stderr="",
                )
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "wKJ:p1", "name": spawned_name}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"agents": [{"pane_id": "wKJ:p1", "name": spawned_name, "agent_status": "idle", "completion_seq": 813, "state_change_seq": 813}]}),
                    stderr="",
                )
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="已交付逐篇覆盖矩阵与独立 Skill 方案" if p >= 1 else "Working on matrix", stderr="")
            raise AssertionError(f"unexpected command: {args}")

        # Legacy receipt compatibility: even if receipt has no "transport" key, watch resolves "herdr" and never overwrites with "auto"
        legacy_receipt = json.loads(json.dumps(applied))
        legacy_receipt["receipts"][0].pop("transport", None)

        watch_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=legacy_receipt,
            state_file=state_file,
            no_sync_linear=True,
            mock_cindy_mcp=mock_cindy,
            runner=watch_runner,
            interval=0.01,
            max_wait=10.0,
            max_polls=4,
            sleep_fn=lambda _: poll_idx.__setitem__("n", poll_idx["n"] + 1),
        )
        self.assertTrue(watch_res["ok"])
        self.assertTrue(watch_res["all_settled"])
        self.assertFalse(watch_res["watch_timed_out"])
        self.assertTrue(watch_res["supervision_complete"])
        self.assertEqual(watch_res["polls"], 2)
        self.assertEqual(watch_res["targets"][0]["status"], "idle")
        self.assertEqual(watch_res["targets"][0]["missing_polls"], 0)
        self.assertEqual(len(watch_res["cindy_callbacks"]), 1)
        cb = watch_res["cindy_callbacks"][0]
        self.assertTrue(cb["ok"])
        self.assertEqual(cb["delivery_status"], "accepted")
        self.assertEqual(cb["wake_kind"], "resumed")
        self.assertTrue(cb["delivered_confirmed"])
        self.assertTrue(cb["processed_confirmed"])
        self.assertEqual(cb["target_session_id"], source_sid)
        self.assertEqual(cb["source_device_id"], "local")
        self.assertTrue(cb["sent"])
        self.assertFalse(cb["idempotent_skip"])

        # Re-running watch on the same settled completion event is idempotent and does not call send_to_session again
        send_calls_before = [c for c in mock_cindy["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(send_calls_before), 1)
        watch_res_2 = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=legacy_receipt,
            state_file=state_file,
            no_sync_linear=True,
            mock_cindy_mcp=mock_cindy,
            runner=watch_runner,
            interval=0.01,
            max_wait=10.0,
            max_polls=2,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(len(watch_res_2["cindy_callbacks"]), 1)
        self.assertTrue(watch_res_2["cindy_callbacks"][0]["idempotent_skip"])
        self.assertFalse(watch_res_2["cindy_callbacks"][0]["sent"])
        send_calls_after = [c for c in mock_cindy["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(send_calls_after), 1)

    def test_cindy_delivery_states_queued_failed_unknown_reconciliation_and_guards(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        # 1) Reject Herdr agent IDs, pane IDs, and placeholders as source_cindy_session_id
        for bad_id in ("m2-learning-and-blog-d35b62-r1", "m2-skills-workflow-us-96351a-r1", "us-m2-goal-tl-r1", "wK7:p1", "w2J", "unknown", "none"):
            val = self.router.validate_cindy_session_id(bad_id)
            self.assertFalse(val["valid"], bad_id)
            with self.assertRaises(self.router.RouterError):
                self.router.build_plan("检查任务", [], source_cindy_session_id=bad_id, transport="stdout", no_sync_linear=True)

        # 2) Device routing guard: local session never switches to remote client computer even if remote prefix passed with local device
        local_val = self.router.validate_cindy_session_id(
            f"afee36a34d11a21accad2907861ea77abc3a3dd43fc2beada23e5ffc517c56f0::{source_sid}",
            source_device_id="local",
        )
        self.assertTrue(local_val["valid"])
        self.assertEqual(local_val["target_session_id"], source_sid)
        self.assertEqual(local_val["source_device_id"], "local")
        self.assertTrue(local_val["source_device_name"])

        # Explicit cross-device session ID is preserved when source_device_id is not forcing local
        remote_sid = f"afee36a34d11a21accad2907861ea77abc3a3dd43fc2beada23e5ffc517c56f0::{source_sid}"
        remote_val = self.router.validate_cindy_session_id(remote_sid, source_device_id="afee36a34d11a21accad2907861ea77abc3a3dd43fc2beada23e5ffc517c56f0")
        self.assertTrue(remote_val["valid"])
        self.assertEqual(remote_val["target_session_id"], remote_sid)

        # 3) Unconfigured fallback when no source Cindy session is provided
        unconf_plan = self.router.build_plan("请直接修改代码并运行测试", [], mock_jev={}, transport="stdout", no_sync_linear=True)
        self.assertEqual(unconf_plan["cindy_callback_status"], "unconfigured")
        self.assertEqual(unconf_plan["cindy_callback"]["configured"], False)
        self.assertEqual(unconf_plan["cindy_callback"]["status"], "unconfigured")
        self.assertIn("- **Cindy Callback**: `unconfigured`", unconf_plan["preview_markdown"])

        # 4) Queued vs Accepted distinction
        state_path = self.test_root / "cindy-states.json"
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-cindy-states",
            "cindy_callback": {
                "configured": True,
                "status": "configured",
                "source_session_id": source_sid,
                "source_device_id": "local",
                "source_device_name": "lee的Mac Mini",
                "workspace_kind": "dialogue",
            },
            "targets": [{"slot_id": "slot-q", "topic_id": "skills-workflow", "target_repo": "user-skills", "status": "done"}],
        }
        queued_mock = {
            "send_to_session": {
                "ok": True,
                "wake_kind": "queued",
                "delivery_state": "pending",
                "target_session_id": source_sid,
                "sessionUrl": f"cindy://session/{source_sid}",
            }
        }
        q_res = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-q", "run_seq": 1, "status": "done", "visible_summary": "queued test"},
            state_path=state_path,
            mock_cindy_mcp=queued_mock,
        )
        self.assertTrue(q_res["ok"])
        self.assertEqual(q_res["delivery_status"], "queued")
        self.assertEqual(q_res["status"], "queued")
        self.assertEqual(q_res["wake_kind"], "queued")
        self.assertTrue(q_res["delivered_confirmed"])
        self.assertFalse(q_res["processed_confirmed"])
        self.assertEqual(q_res["status_note"], "queued_in_target_session_not_yet_processed")
        # Idempotent skip on queued entry
        q_res_again = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-q", "run_seq": 1, "status": "done", "visible_summary": "queued test"},
            state_path=state_path,
            mock_cindy_mcp=queued_mock,
        )
        self.assertTrue(q_res_again["idempotent_skip"])
        self.assertFalse(q_res_again["sent"])
        self.assertFalse(q_res_again["processed_confirmed"])

        # 5) Failed (retryable AGENT_NOT_READY vs non-retryable NOT_FOUND) and retry increment
        fail_then_ok_mock = {
            "send_to_session": [
                {"ok": False, "errorCode": "AGENT_NOT_READY", "message": "Target agent starting"},
                {"ok": True, "wake_kind": "already-active", "delivery_state": "accepted", "target_session_id": source_sid},
            ]
        }
        f_res1 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-f", "run_seq": 1, "status": "done", "visible_summary": "retry test"},
            state_path=state_path,
            mock_cindy_mcp=fail_then_ok_mock,
        )
        self.assertFalse(f_res1["ok"])
        self.assertEqual(f_res1["delivery_status"], "failed")
        self.assertTrue(f_res1["retryable"])
        self.assertFalse(f_res1["delivered_confirmed"])
        self.assertEqual(f_res1["attempts"], 1)

        f_res2 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-f", "run_seq": 1, "status": "done", "visible_summary": "retry test"},
            state_path=state_path,
            mock_cindy_mcp=fail_then_ok_mock,
        )
        self.assertTrue(f_res2["ok"])
        self.assertEqual(f_res2["delivery_status"], "accepted")
        self.assertEqual(f_res2["wake_kind"], "already-active")
        self.assertTrue(f_res2["processed_confirmed"])
        self.assertEqual(f_res2["attempts"], 2)

        not_found_mock = {"send_to_session": {"ok": False, "errorCode": "NOT_FOUND", "message": "Session not found"}}
        nf_res = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-nf", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=not_found_mock,
        )
        self.assertFalse(nf_res["ok"])
        self.assertEqual(nf_res["delivery_status"], "failed")
        self.assertFalse(nf_res["retryable"])

        # 6) DELIVERY_UNKNOWN reconciliation before resending:
        # Case 6a: Initially DELIVERY_UNKNOWN (and not yet in queue/history), then on next call found in list_session_queue -> reconciles without resending!
        unknown_mock_q = {
            "send_to_session": [
                {"ok": False, "errorCode": "DELIVERY_UNKNOWN", "message": "Ack timed out"},
                {"ok": True, "wake_kind": "resumed"},
            ],
            "list_session_queue": [
                {"ok": True, "queue": []},
                {"ok": True, "queue": [{"message": "<!-- M2-CINDY-REPORT:m2p-cindy-states:slot-uk-q:r1:done -->\nbody"}]},
            ],
            "get_chat_history": {"ok": True, "messages": []},
        }
        uk_q1 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-uk-q", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=unknown_mock_q,
        )
        self.assertFalse(uk_q1["ok"])
        self.assertEqual(uk_q1["delivery_status"], "unknown")
        self.assertTrue(uk_q1["retryable"])

        uk_q2 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-uk-q", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=unknown_mock_q,
        )
        self.assertTrue(uk_q2["ok"])
        self.assertEqual(uk_q2["delivery_status"], "queued")
        self.assertTrue(uk_q2["reconciled"])
        self.assertEqual(uk_q2["reconciled_via"], "list_session_queue")
        self.assertFalse(uk_q2["sent"])
        self.assertEqual(len([c for c in unknown_mock_q["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]), 1)

        # Case 6b: Initially DELIVERY_UNKNOWN, then on next call confirmed absent from both queue & history -> safely resends!
        unknown_mock_resend = {
            "send_to_session": [
                {"ok": False, "errorCode": "DELIVERY_UNKNOWN", "message": "Ack timed out"},
                {"ok": True, "wake_kind": "resumed", "delivery_state": "accepted", "target_session_id": source_sid},
            ],
            "list_session_queue": {"ok": True, "queue": []},
            "get_chat_history": {"ok": True, "messages": []},
        }
        uk_r1 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-uk-r", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=unknown_mock_resend,
        )
        self.assertEqual(uk_r1["delivery_status"], "unknown")
        uk_r2 = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-uk-r", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=unknown_mock_resend,
        )
        self.assertTrue(uk_r2["ok"])
        self.assertEqual(uk_r2["delivery_status"], "accepted")
        self.assertTrue(uk_r2["sent"])
        self.assertEqual(uk_r2["attempts"], 2)

        # Case 6c: Shared task with delivery_id reconciles via send_to_session(delivery_id=...)
        shared_mock = {
            "send_to_session": [
                {"ok": False, "errorCode": "DELIVERY_UNKNOWN", "delivery_id": "dlv-shared-99", "task_link": "cindy://shared/99"},
                {"ok": True, "wake_kind": "accepted", "delivery_state": "accepted", "delivery_id": "dlv-shared-99", "task_link": "cindy://shared/99"},
            ]
        }
        sh_res = self.router.deliver_cindy_completion_report(
            plan,
            target_report={"slot_id": "slot-shared", "run_seq": 1, "status": "done"},
            state_path=state_path,
            mock_cindy_mcp=shared_mock,
        )
        self.assertTrue(sh_res["ok"])
        self.assertTrue(sh_res["reconciled"])
        self.assertEqual(sh_res["reconciled_via"], "send_to_session_delivery_id")
        self.assertEqual(sh_res["delivery_id"], "dlv-shared-99")

    def test_watchdog_timeout_incomplete_flags_and_missing_target_cindy_alert(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        state_path = self.test_root / "watch-alert-state.json"
        plan = {
            "schema_version": 1,
            "plan_id": "m2p-watch-alert",
            "cindy_callback": {
                "configured": True,
                "status": "configured",
                "source_session_id": source_sid,
                "source_device_id": "local",
                "source_device_name": "lee的Mac Mini",
                "workspace_kind": "dialogue",
            },
            "targets": [{
                "slot_id": "slot-work",
                "topic_id": "skills-workflow",
                "target_repo": "user-skills",
                "herdr_target": "m2-skills-workflow-r1",
                "pane_id": "w9:p1",
                "transport": "herdr",
            }],
        }
        mock_cindy = {
            "send_to_session": {
                "ok": True,
                "wake_kind": "resumed",
                "delivery_state": "accepted",
                "target_session_id": source_sid,
            }
        }

        # 1) 1-poll probe while target is still working -> all_settled=False, watch_timed_out=True, supervision_complete=False, no premature completion callback
        def working_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "w9:p1", "name": "m2-skills-workflow-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "w9:p1", "name": "m2-skills-workflow-r1", "agent_status": "working"}]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="Working on T1", stderr="")
            raise AssertionError(args)

        probe_res = self.router.watch_dispatched_m2(
            plan,
            state_file=state_path,
            no_sync_linear=True,
            mock_cindy_mcp=mock_cindy,
            runner=working_runner,
            max_polls=1,
        )
        self.assertFalse(probe_res["all_settled"])
        self.assertTrue(probe_res["watch_timed_out"])
        self.assertTrue(probe_res["watch_incomplete"])
        self.assertFalse(probe_res["supervision_complete"])
        self.assertEqual(probe_res["cindy_callbacks"], [])

        # 2) Permanently missing target after retries sends structured missing alert to source Cindy session
        def missing_runner(args, **kwargs):
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        miss_res = self.router.watch_dispatched_m2(
            plan,
            state_file=state_path,
            no_sync_linear=True,
            mock_cindy_mcp=mock_cindy,
            runner=missing_runner,
            interval=0.01,
            max_wait=1.0,
            max_polls=3,
            sleep_fn=lambda _: None,
        )
        self.assertFalse(miss_res["all_settled"])
        self.assertTrue(miss_res["watch_timed_out"])
        self.assertEqual(miss_res["targets"][0]["status"], "missing")
        self.assertEqual(miss_res["targets"][0]["missing_polls"], 3)
        self.assertEqual(len(miss_res["cindy_callbacks"]), 1)
        self.assertEqual(miss_res["cindy_callbacks"][0]["terminal_status"], "missing")
        self.assertEqual(miss_res["cindy_callbacks"][0]["delivery_status"], "accepted")

    def test_status_subcommand_query_and_plan_short_circuit_with_linear_sync(self):
        for pos in (
            "status",
            "--status",
            "汇总",
            "查状态",
            "汇总状态",
            "状态汇总",
            "查看状态",
            "/personal-m2-assistant status",
            "/m2 汇总",
        ):
            self.assertTrue(self.router.is_status_subcommand_query(pos), pos)
        for neg in (
            "先检查通知开关",
            "先检查通知开关，再写篇学习博客",
            "更新非工作的状态并修复bug",
            "",
        ):
            self.assertFalse(self.router.is_status_subcommand_query(neg), neg)

        state_path = self.test_root / "status-subcommand-state.json"
        hub_fixture = json.dumps({"identifier": "TIA-463", "description": ""})

        subcmd_res = subprocess.run(
            [
                "python3",
                str(CANONICAL_ROUTER_PATH),
                "status",
                "--no-herdr",
                "--state-file",
                str(state_path),
                "--hub-issue-json",
                hub_fixture,
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(subcmd_res.returncode, 0, subcmd_res.stderr)
        subcmd_payload = json.loads(subcmd_res.stdout)
        self.assertTrue(subcmd_payload["ok"])
        self.assertEqual(subcmd_payload["command_style"], "subcommand_only")
        self.assertTrue(subcmd_payload["sync_linear_on_status"])
        self.assertTrue(subcmd_payload["linear_sync"]["ok"])
        self.assertIn("Unified M2 Rollup", subcmd_payload["unified_rollup_markdown"])
        self.assertNotIn("approval", subcmd_payload)

        plan_sc_res = subprocess.run(
            [
                "python3",
                str(CANONICAL_ROUTER_PATH),
                "--plan",
                "--message",
                "汇总",
                "--no-herdr",
                "--state-file",
                str(state_path),
                "--hub-issue-json",
                hub_fixture,
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(plan_sc_res.returncode, 0, plan_sc_res.stderr)
        plan_sc_payload = json.loads(plan_sc_res.stdout)
        self.assertTrue(plan_sc_payload["ok"])
        self.assertTrue(plan_sc_payload["short_circuited_from_plan"])
        self.assertEqual(plan_sc_payload["command_style"], "subcommand_only")
        self.assertTrue(plan_sc_payload["sync_linear_on_status"])
        self.assertTrue(plan_sc_payload["linear_sync"]["ok"])
        self.assertIn("Unified M2 Rollup", plan_sc_payload["unified_rollup_markdown"])
        self.assertNotIn("approval", plan_sc_payload)

    def test_auto_cindy_when_from_cindy_vs_non_cindy_default_and_explicit_overrides(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"

        # 1) Caller from Cindy via --source-cindy-session-id -> transport auto-resolves to "cindy"
        plan_from_cindy = self.router.build_plan(
            "先讨论一下 AIDash 新增指标架构方案，不改代码",
            [],
            mock_jev={},
            source_cindy_session_id=source_sid,
            mock_cindy_mcp={"list_sessions": {"ok": True, "sessions": []}},
            no_sync_linear=True,
        )
        self.assertEqual(plan_from_cindy["targets"][0]["transport"], "cindy")
        self.assertEqual(plan_from_cindy["targets"][0]["transport_resolution"], "auto_cindy_when_from_cindy")
        self.assertEqual(plan_from_cindy["targets"][0]["m2_status"], "NEW_M2")

        # 2) Caller from Cindy via env vars (CODEX_THREAD_ID + LIZI_MCP_TOKEN or CINDY_PI_SESSION_ID) -> "cindy"
        with patch.dict("os.environ", {"CODEX_THREAD_ID": "01a23431-2d74-7240-8e72-e42f812edd62", "LIZI_MCP_TOKEN": "tok-1"}):
            plan_env_codex = self.router.build_plan(
                "先讨论一下 user-skills 规则门禁，不改代码",
                [],
                mock_jev={},
                mock_cindy_mcp={"list_sessions": {"ok": True, "sessions": []}},
                no_sync_linear=True,
            )
        self.assertEqual(plan_env_codex["targets"][0]["transport"], "cindy")
        self.assertEqual(plan_env_codex["targets"][0]["transport_resolution"], "auto_cindy_when_from_cindy")

        with patch.dict("os.environ", {"CINDY_PI_SESSION_ID": "8899aa00-1122-3344-5566-778899aabbcc"}):
            plan_env_pi = self.router.build_plan(
                "先讨论一下 user-skills 规则门禁，不改代码",
                [],
                mock_jev={},
                mock_cindy_mcp={"list_sessions": {"ok": True, "sessions": []}},
                no_sync_linear=True,
            )
        self.assertEqual(plan_env_pi["targets"][0]["transport"], "cindy")

        # 3) Non-Cindy terminal caller -> keeps Herdr default resolution (never forced to cindy)
        herdr_sessions = [{
            "session_id": "m2-aidash-r1",
            "herdr_target": "m2-aidash-r1",
            "pane_id": "w7:p1",
            "workspace_id": "w7",
            "workspace_label": "AIDash",
            "topic_id": "aidash-aidata",
            "target_repo": "AIDash",
            "status": "idle",
            "cwd": "~/Development/AIDash",
            "source": "herdr",
        }]
        with patch.dict("os.environ", {
            "M2_SOURCE_CINDY_SESSION_ID": "",
            "CINDY_PI_MCP_BRIDGE": "",
            "CINDY_PI_SESSION_ID": "",
            "CODEX_THREAD_ID": "",
            "LIZI_MCP_TOKEN": "",
            "HERDR_BIN": "herdr",
        }):
            plan_non_cindy = self.router.build_plan(
                "继续检查 AIDash 指标",
                herdr_sessions,
                mock_jev={},
                no_sync_linear=True,
            )
            self.assertEqual(plan_non_cindy["targets"][0]["transport"], "herdr")
            self.assertEqual(plan_non_cindy["targets"][0]["m2_status"], "EXISTING_M2")
            new_non_cindy_resolved = self.router._resolve_target_transport(
                {"target_repo": "AIDash", "m2_status": "NEW_M2", "transport": "auto"},
                {"discovery": {"sessions": []}},
                "auto",
            )
            self.assertEqual(new_non_cindy_resolved, "herdr")

        # 4) Only Herdr session exists while caller is from Cindy -> does NOT reuse Herdr pane ID as Cindy session; creates clean NEW_M2 in Cindy
        plan_cindy_ignores_herdr = self.router.build_plan(
            "继续检查 AIDash 指标",
            herdr_sessions,
            mock_jev={},
            source_cindy_session_id=source_sid,
            mock_cindy_mcp={"list_sessions": {"ok": True, "sessions": []}},
            no_sync_linear=True,
        )
        t_cindy = plan_cindy_ignores_herdr["targets"][0]
        self.assertEqual(t_cindy["transport"], "cindy")
        self.assertEqual(t_cindy["m2_status"], "NEW_M2")
        self.assertEqual(t_cindy["session_id"], "")
        self.assertEqual(t_cindy.get("pane_id", ""), "")

        # 5) Explicit --transport cindy CLI works even without source_cindy_session_id
        cli_res = subprocess.run(
            [
                "python3",
                str(CANONICAL_ROUTER_PATH),
                "--plan",
                "--message",
                "先讨论 AIDash 指标，不改代码",
                "--transport",
                "cindy",
                "--mock-cindy-mcp-json",
                json.dumps({"list_sessions": {"ok": True, "sessions": []}}),
                "--no-herdr",
                "--no-dsh",
                "--no-sync-linear",
                "--mock-jev-json",
                "{}",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
        cli_plan = json.loads(cli_res.stdout)
        self.assertEqual(cli_plan["targets"][0]["transport"], "cindy")
        self.assertEqual(cli_plan["targets"][0]["transport_resolution"], "explicit_cli")

    def test_cindy_discovery_excludes_m3_and_supports_jev_context_eviction_with_archive_sessions(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        stale_cindy_sid = "66aa77bb-88cc-4999-a000-112233445566"
        new_cindy_sid = "ff001122-3344-4555-8666-778899aabbcc"
        handoff_dir = self.test_root / "handoff" / "ad-old-goal"
        handoff_dir.mkdir(parents=True, exist_ok=True)
        (handoff_dir / "ledger.md").write_text(
            "# Goal Ledger: ad-old-goal\n- Status: done\n\n## Tasks\n| ID | Title | Paths | Owner | Status |\n|---|---|---|---|---|\n| T1 | Old | a.py | w | done |\n\n## Events\n- 2026-12-01T10:00:00+08:00 EVT=GOAL_DONE\n",
            encoding="utf-8",
        )

        mock_cindy = {
            "list_sessions": {
                "ok": True,
                "sessions": [
                    # Originating M3 session (with local:: prefix) -> MUST be excluded even if working_dir matches!
                    {
                        "session_id": f"local::{source_sid}",
                        "title": "Workspace Chat",
                        "phase": "running",
                        "working_dir": "~/Development/AIDash",
                    },
                    # Another M3 title session -> MUST be excluded
                    {
                        "session_id": "22222222-3333-4444-8555-666666666666",
                        "title": "[M3] 大总管",
                        "phase": "finished",
                        "working_dir": "~/Development/AIDash",
                    },
                    # Archived Cindy M2 -> MUST be excluded
                    {
                        "session_id": "33333333-4444-4555-8666-777777777777",
                        "title": "[M2] AIDash",
                        "phase": "archived",
                        "archived": True,
                        "working_dir": "~/Development/AIDash",
                    },
                    # Valid idle Cindy M2 session on completed old goal
                    {
                        "session_id": stale_cindy_sid,
                        "title": "[M2] AIDash",
                        "phase": "finished",
                        "working_dir": "~/Development/AIDash",
                        "goal_id": "ad-old-goal",
                        "summary": "Completed ad-old-goal",
                        "sessionUrl": f"cindy://session/{stale_cindy_sid}",
                    },
                ],
            },
            "archive_sessions": {"ok": True, "archived": [stale_cindy_sid]},
            "send_to_session": {
                "ok": True,
                "wake_kind": "created",
                "target_session_id": new_cindy_sid,
                "sessionUrl": f"cindy://session/{new_cindy_sid}?device=local",
            },
        }

        # Jev says old goal is done and new request is unrelated -> REPLACE_STALE_M2
        plan = self.router.build_plan(
            "给 AIDash 新增一个完全独立的成本预算预警页面",
            [],
            source_cindy_session_id=source_sid,
            mock_cindy_mcp=mock_cindy,
            handoff_root=self.test_root / "handoff",
            mock_jev={
                "answers": {
                    "is_same_goal_continuation": {"noul": 0.08},
                    "prior_context_value": {"choice": "noise_or_irrelevant"},
                    "prior_context_value_match": {"noul": 0.12},
                }
            },
            no_sync_linear=True,
        )
        discovered_ids = [s["session_id"] for s in plan["discovery"]["sessions"]]
        self.assertEqual(discovered_ids, [stale_cindy_sid])
        self.assertNotIn(source_sid, discovered_ids)

        target = plan["targets"][0]
        self.assertEqual(target["transport"], "cindy")
        self.assertEqual(target["m2_action"], "REPLACE_STALE_M2")
        self.assertEqual(target["m2_status"], "NEW_M2")
        self.assertEqual(target["cleanup_candidates"][0]["session_id"], stale_cindy_sid)
        self.assertEqual(target["cleanup_candidates"][0]["source"], "cindy")

        herdr_calls: list[list[str]] = []

        def strict_no_herdr_close_runner(args, **kwargs):
            herdr_calls.append(list(args))
            if "close" in args:
                raise AssertionError(f"herdr pane close MUST NEVER be called for Cindy sessions: {args}")
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")

        state_path = self.test_root / "cindy-evict-state.json"
        applied = self.router.apply_plan(
            plan,
            approve=True,
            state_file=state_path,
            handoff_root=self.test_root / "handoff",
            no_sync_linear=True,
            mock_cindy_mcp=mock_cindy,
            runner=strict_no_herdr_close_runner,
        )
        self.assertTrue(applied["ok"])
        # Stale Cindy M2 archived via archive_sessions, never herdr pane close
        self.assertEqual(len(applied["cleanup_receipts"]), 1)
        self.assertEqual(applied["cleanup_receipts"][0]["method"], "cindy.archive_sessions")
        self.assertEqual(applied["cleanup_receipts"][0]["session_id"], stale_cindy_sid)
        archive_calls = [c for c in mock_cindy["_calls"] if c["operation"] == "call_tool" and c["name"] == "archive_sessions"]
        self.assertEqual(len(archive_calls), 1)
        self.assertEqual(archive_calls[0]["args"], {"session_ids": [stale_cindy_sid]})

        # Replacement spawned in create mode WITHOUT target_session_id
        rec = applied["receipts"][0]
        self.assertEqual(rec["method"], "cindy.send_to_session.create")
        self.assertTrue(rec["created"])
        self.assertEqual(rec["session_id"], new_cindy_sid)
        self.assertEqual(rec["wake_kind"], "created")
        self.assertEqual(rec["session_url"], f"cindy://session/{new_cindy_sid}?device=local")
        send_calls = [c for c in mock_cindy["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(send_calls), 1)
        self.assertNotIn("target_session_id", send_calls[0]["args"])
        self.assertEqual(send_calls[0]["args"]["title"], "[M2] AIDash")
        self.assertEqual(send_calls[0]["args"]["device"], "local")
        self.assertTrue(send_calls[0]["args"]["working_dir"].endswith("/Development/AIDash"))
        self.assertTrue(send_calls[0]["args"]["message"].startswith("/m2-dispatcher\n\n"))

    def test_apply_cindy_jump_mode_reconciliation_and_m3_self_dispatch_guard(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        existing_m2_sid = "9a77e120-4411-4b22-8f00-112233445566"

        # 1) EXISTING_M2 jump mode with DELIVERY_UNKNOWN reconciled via get_chat_history (no blind resend)
        mock_jump = {
            "list_sessions": {
                "ok": True,
                "sessions": [{
                    "session_id": existing_m2_sid,
                    "title": "[M2] skills-workflow",
                    "phase": "finished",
                    "working_dir": "~/Development/user-skills",
                    "sessionUrl": f"cindy://session/{existing_m2_sid}",
                }],
            },
            "send_to_session": [
                {"ok": False, "errorCode": "DELIVERY_UNKNOWN", "message": "ack timeout", "sessionUrl": f"cindy://session/{existing_m2_sid}"},
                {"ok": True, "wake_kind": "resumed"},
            ],
            "list_session_queue": {"ok": True, "queued_count": 0, "queue": []},
            "get_chat_history": {
                "ok": True,
                "messages": [{"role": "user", "content": "继续推进 skills-workflow 的 spec 讨论 <!-- herdr-origin:v1 kind=human_routed sender=m3 topic=skills-workflow -->"}],
            },
        }
        plan = self.router.build_plan(
            "继续推进 skills-workflow 的 spec 讨论",
            [],
            targets_json=[{
                "topic_id": "skills-workflow",
                "target_repo": "user-skills",
                "sub_prompt": "继续推进 skills-workflow 的 spec 讨论",
                "wave_order": 1,
            }],
            source_cindy_session_id=source_sid,
            mock_cindy_mcp=mock_jump,
            no_sync_linear=True,
        )
        self.assertEqual(plan["targets"][0]["m2_status"], "EXISTING_M2")
        self.assertEqual(plan["targets"][0]["session_id"], existing_m2_sid)
        self.assertEqual(plan["targets"][0]["transport"], "cindy")

        applied = self.router.apply_plan(
            plan,
            approve=True,
            state_file=self.test_root / "jump-state.json",
            no_sync_linear=True,
            mock_cindy_mcp=mock_jump,
        )
        rec = applied["receipts"][0]
        self.assertEqual(rec["method"], "cindy.send_to_session.jump")
        self.assertFalse(rec["created"])
        self.assertTrue(rec["reconciled"])
        self.assertEqual(rec["reconciled_via"], "get_chat_history")
        self.assertEqual(rec["session_id"], existing_m2_sid)
        self.assertEqual(rec["session_url"], f"cindy://session/{existing_m2_sid}")
        jump_calls = [c for c in mock_jump["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(jump_calls), 1)
        self.assertEqual(jump_calls[0]["args"]["target_session_id"], existing_m2_sid)
        self.assertFalse(jump_calls[0]["args"]["message"].startswith("/m2-dispatcher"))

        # 2) Guardrail: tampering target session_id to equal M3 source_cindy_session_id or Herdr ID is hard-rejected
        tampered_m3 = json.loads(json.dumps(plan))
        tampered_m3["targets"][0]["session_id"] = source_sid
        with self.assertRaisesRegex(self.router.RouterError, "originating Cindy M3"):
            self.router.apply_plan(
                tampered_m3,
                approve=True,
                state_file=self.test_root / "tampered-m3-state.json",
                no_sync_linear=True,
                mock_cindy_mcp={"send_to_session": {"ok": True}},
            )

        tampered_herdr = json.loads(json.dumps(plan))
        tampered_herdr["targets"][0]["session_id"] = "m2-skills-workflow-r1"
        with self.assertRaisesRegex(self.router.RouterError, "herdr_agent_id_rejected"):
            self.router.apply_plan(
                tampered_herdr,
                approve=True,
                state_file=self.test_root / "tampered-herdr-state.json",
                no_sync_linear=True,
                mock_cindy_mcp={"send_to_session": {"ok": True}},
            )

    def test_cindy_m2_watchdog_rollup_ghost_exemption_and_session_url_callback(self):
        source_sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        cindy_m2_sid = "778899aa-bbcc-4dde-8eff-001122334455"
        cindy_m2_url = f"cindy://session/{cindy_m2_sid}?device=local"
        state_file = self.test_root / "cindy-watch-state.json"
        plan_file = self.test_root / "cindy-watch-plan.json"
        receipt_file = self.test_root / "cindy-watch-apply.json"
        handoff_root = self.test_root / "handoff"
        goal_dir = handoff_root / "us-demo-goal"
        goal_dir.mkdir(parents=True, exist_ok=True)
        ledger_path = goal_dir / "ledger.md"
        ledger_path.write_text(
            "# Goal Ledger: us-demo-goal\n"
            "- TL: us-demo-goal-tl-r1\n"
            "- Status: in_progress\n\n"
            "## Tasks\n"
            "| ID | Title | Paths | Owner | Status |\n"
            "|---|---|---|---|---|\n"
            "| T1 | Impl | a.py | writer | in_progress |\n\n"
            "## Events\n"
            "- 2026-12-03T08:00:00+08:00 EVT=IN_PROGRESS\n",
            encoding="utf-8",
        )

        mock_apply = {
            "send_to_session": {
                "ok": True,
                "wake_kind": "provisioning",
                "target_session_id": cindy_m2_sid,
                "sessionUrl": cindy_m2_url,
            }
        }
        plan = self.router.build_plan(
            "新的任务：推进 us-demo-goal 的架构对齐与落地",
            [],
            targets_json=[{
                "slot_id": "A",
                "topic_id": "skills-workflow",
                "target_repo": "user-skills",
                "goal_id": "us-demo-goal",
                "sub_prompt": "推进 us-demo-goal 的架构对齐与落地",
                "wave_order": 1,
            }],
            source_cindy_session_id=source_sid,
            mock_cindy_mcp=mock_apply,
            state_file=state_file,
            handoff_root=handoff_root,
            no_sync_linear=True,
        )
        plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        applied = self.router.apply_plan(
            plan,
            approve=True,
            plan_file=plan_file,
            apply_receipt_file=receipt_file,
            state_file=state_file,
            handoff_root=handoff_root,
            no_sync_linear=True,
            mock_cindy_mcp=mock_apply,
        )
        # Verify rollup does NOT drop Cindy M2 slot without pane_id (ghost exemption)
        self.assertEqual(applied["board_rollup"]["running_labels"], ["A"])
        self.assertEqual(applied["board_rollup"]["slots"][0]["session_url"], cindy_m2_url)
        self.assertEqual(applied["board_rollup"]["slots"][0]["wake_kind"], "provisioning")

        # Poll 0: Cindy M2 finished its turn, queue=0, BUT Herdr M1 TL (us-demo-goal-tl-r1) is still working -> stays "working"
        # Poll 1: Herdr M1 TL finishes and ledger records EVT=GOAL_DONE -> Cindy M2 settles as "idle" and callbacks M3 with sessionUrl!
        poll_state = {"n": 0}

        def herdr_m1_runner(args, **kwargs):
            cmd = args[1:3]
            if poll_state["n"] == 0:
                tl_status = "working"
            else:
                tl_status = "done"
                ledger_path.write_text(
                    "# Goal Ledger: us-demo-goal\n"
                    "- TL: us-demo-goal-tl-r1\n"
                    "- Status: done\n\n"
                    "## Tasks\n"
                    "| ID | Title | Paths | Owner | Status |\n"
                    "|---|---|---|---|---|\n"
                    "| T1 | Impl | a.py | writer | done |\n\n"
                    "## Events\n"
                    "- 2026-12-03T08:30:00+08:00 EVT=GOAL_DONE\n",
                    encoding="utf-8",
                )
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "wM1:p1", "name": "us-demo-goal-tl-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{"pane_id": "wM1:p1", "name": "us-demo-goal-tl-r1", "agent_status": tl_status}]}), stderr="")
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        mock_watch = {
            "get_task_digest": {
                "ok": True,
                "session_id": cindy_m2_sid,
                "title": "[M2] skills-workflow",
                "phase": "finished",
                "sessionUrl": cindy_m2_url,
            },
            "list_session_queue": {"ok": True, "session_id": cindy_m2_sid, "queued_count": 0, "queue": []},
            "get_chat_history": {
                "ok": True,
                "messages": [
                    {"role": "assistant", "content": "已完成 us-demo-goal 验收，全部单测绿灯，请查收。"},
                    {"role": "user", "content": "/m2-dispatcher 推进 us-demo-goal"},
                ],
            },
            "send_to_session": {
                "ok": True,
                "wake_kind": "resumed",
                "delivery_state": "accepted",
                "target_session_id": source_sid,
            },
        }
        watch_res = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=applied,
            state_file=state_file,
            handoff_root=handoff_root,
            no_sync_linear=True,
            mock_cindy_mcp=mock_watch,
            runner=herdr_m1_runner,
            interval=0.01,
            max_wait=10.0,
            max_polls=4,
            sleep_fn=lambda _: poll_state.__setitem__("n", poll_state["n"] + 1),
        )
        self.assertTrue(watch_res["ok"])
        self.assertTrue(watch_res["all_settled"])
        self.assertEqual(watch_res["polls"], 2)
        self.assertEqual(watch_res["completed_rollup_code"], "A")
        self.assertEqual(len(watch_res["cindy_callbacks"]), 1)
        cb_calls = [c for c in mock_watch["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(cb_calls), 1)
        self.assertEqual(cb_calls[0]["args"]["target_session_id"], source_sid)
        self.assertIn(f"- **Cindy M2 会话链接 (`Session URL`)**: {cindy_m2_url}", cb_calls[0]["args"]["message"])
        self.assertIn("已完成 us-demo-goal 验收", cb_calls[0]["args"]["message"])

        # Blocked NEED_OWNER_DECISION detection in Cindy M2 chat history
        blocked_state_file = self.test_root / "cindy-blocked-state.json"
        mock_blocked = {
            "get_task_digest": {"ok": True, "session_id": cindy_m2_sid, "title": "[M2] skills-workflow", "phase": "finished", "sessionUrl": cindy_m2_url},
            "list_session_queue": {"ok": True, "session_id": cindy_m2_sid, "queued_count": 0, "queue": []},
            "get_chat_history": {"ok": True, "messages": [{"role": "assistant", "content": "EVT=NEED_OWNER_DECISION 请确认方案 A 或方案 B"}]},
            "send_to_session": {"ok": True, "wake_kind": "resumed", "delivery_state": "accepted", "target_session_id": source_sid},
        }
        blocked_watch = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=applied,
            state_file=blocked_state_file,
            no_sync_linear=True,
            mock_cindy_mcp=mock_blocked,
            runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="{}", stderr=""),
            max_polls=2,
        )
        self.assertTrue(blocked_watch["all_settled"])
        self.assertTrue(blocked_watch["needs_owner_attention"])
        self.assertEqual(blocked_watch["targets"][0]["status"], "blocked")
        self.assertEqual(blocked_watch["targets"][0]["blocked_reason"], "NEED_OWNER_DECISION")
        blocked_cb_calls = [c for c in mock_blocked["_calls"] if c["operation"] == "call_tool" and c["name"] == "send_to_session"]
        self.assertEqual(len(blocked_cb_calls), 1)
        self.assertIn(cindy_m2_url, blocked_cb_calls[0]["args"]["message"])

    def test_watch_empty_turn_auto_resume_exhaustion_and_normal_turn_preservation(self):
        session_uuid = "df1d1678-62e9-4af2-8925-08ac0325bbca"
        session_dir = self.test_root / "session-state" / session_uuid
        session_dir.mkdir(parents=True, exist_ok=True)
        events_path = session_dir / "events.jsonl"

        plan = {
            "schema_version": 1,
            "plan_id": "m2p-empty-turn-01",
            "targets": [{
                "slot_id": "flightbook",
                "wave_order": 1,
                "topic_id": "flightbook",
                "target_repo": "FlightBook",
                "herdr_target": "m2-flightbook-r1",
                "pane_id": "wFB:p1",
                "transport": "herdr",
                "cwd": "~/Development/FlightBook",
                "sub_prompt": "检查 FlightBook 实验结果并输出总结",
            }],
        }
        apply_receipt = {
            "ok": True,
            "approved": True,
            "plan_id": "m2p-empty-turn-01",
            "receipts": [{
                "ok": True,
                "wave_order": 1,
                "slot_id": "flightbook",
                "topic_id": "flightbook",
                "target_repo": "FlightBook",
                "target": "m2-flightbook-r1",
                "pane_id": "wFB:p1",
                "session_id": "m2-flightbook-r1",
                "transport": "herdr",
                "method": "herdr.agent.prompt",
                "cwd": "~/Development/FlightBook",
            }],
        }

        def write_events(lines_list: list[dict]) -> None:
            events_path.write_text(
                "\n".join(json.dumps(ev, ensure_ascii=False) for ev in lines_list) + "\n",
                encoding="utf-8",
            )

        # Case 1: Empty assistant.message after tool.execution_complete -> auto-resumes via herdr agent prompt and settles on non-empty reply
        write_events([
            {
                "type": "user.message",
                "timestamp": "2026-12-03T03:29:50Z",
                "data": {
                    "messageId": "dd3aba48-7770-4ef1-b874-a9c680eb82c1",
                    "interactionId": "15a0bf81-5c83-49bf-b787-7482aa2a8b27",
                    "turnId": "0",
                    "content": "检查 FlightBook 实验结果",
                },
            },
            {
                "type": "tool.execution_complete",
                "timestamp": "2026-12-03T03:30:01Z",
                "data": {
                    "interactionId": "15a0bf81-5c83-49bf-b787-7482aa2a8b27",
                    "turnId": "0",
                },
            },
            {
                "type": "assistant.message",
                "timestamp": "2026-12-03T03:30:05.960Z",
                "data": {
                    "messageId": "177b7400-45dc-4f1e-8ed9-da7efacf3bc4",
                    "originatingMessageId": "dd3aba48-7770-4ef1-b874-a9c680eb82c1",
                    "model": "gemini-4-argon",
                    "providerId": "copilot",
                    "content": "",
                    "toolRequests": [],
                    "interactionId": "15a0bf81-5c83-49bf-b787-7482aa2a8b27",
                    "turnId": "1",
                    "outputTokens": 6,
                },
            },
        ])
        prompt_calls: list[list[str]] = []

        def auto_resume_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "wFB:p1", "name": "m2-flightbook-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{
                    "pane_id": "wFB:p1",
                    "name": "m2-flightbook-r1",
                    "agent_status": "idle",
                    "completion_seq": len(prompt_calls) + 1,
                    "agent_session": {"agent": "copilot", "kind": "id", "value": session_uuid},
                }]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="● FlightBook check complete" if prompt_calls else "● Tool finished", stderr="")
            if cmd == ["agent", "prompt"]:
                prompt_calls.append(list(args))
                write_events([
                    {
                        "type": "user.message",
                        "timestamp": "2026-12-03T03:30:10Z",
                        "data": {
                            "messageId": "e46931ce-44bd-4c72-8e3f-9b7dbc9a0435",
                            "interactionId": "a21bbfed-3f7a-4a6c-bf36-3bb9a3da57a1",
                            "turnId": "0",
                            "content": self.router.EMPTY_TURN_AUTO_RESUME_PROMPT,
                        },
                    },
                    {
                        "type": "assistant.message",
                        "timestamp": "2026-12-03T03:30:25Z",
                        "data": {
                            "messageId": "07914d4c-11ee-4e55-abfb-8ee876a5198c",
                            "originatingMessageId": "e46931ce-44bd-4c72-8e3f-9b7dbc9a0435",
                            "interactionId": "a21bbfed-3f7a-4a6c-bf36-3bb9a3da57a1",
                            "turnId": "1",
                            "content": "FlightBook 实验结果核查完毕，全部指标正常。",
                            "toolRequests": [],
                            "outputTokens": 420,
                        },
                    },
                ])
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(args)

        res_resumed = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=apply_receipt,
            state_file=self.test_root / "empty-turn-state-1.json",
            session_state_dir=self.test_root / "session-state",
            no_sync_linear=True,
            runner=auto_resume_runner,
            interval=0.01,
            max_wait=5.0,
            max_polls=4,
            sleep_fn=lambda _: None,
        )
        self.assertTrue(res_resumed["ok"])
        self.assertTrue(res_resumed["all_settled"])
        self.assertEqual(res_resumed["polls"], 2)
        self.assertEqual(len(prompt_calls), 1)
        self.assertEqual(
            prompt_calls[0][1:],
            ["agent", "prompt", "m2-flightbook-r1", self.router.EMPTY_TURN_AUTO_RESUME_PROMPT],
        )
        t_rep = res_resumed["targets"][0]
        self.assertEqual(t_rep["status"], "idle")
        self.assertFalse(t_rep["needs_owner_attention"])
        self.assertEqual(len(t_rep["auto_resumed"]), 1)
        self.assertEqual(t_rep["auto_resumed"][0]["attempt"], 1)
        self.assertEqual(t_rep["auto_resumed"][0]["originating_message_id"], "dd3aba48-7770-4ef1-b874-a9c680eb82c1")
        self.assertEqual(t_rep["auto_resumed"][0]["interaction_id"], "15a0bf81-5c83-49bf-b787-7482aa2a8b27")
        self.assertIn("auto_resumed=`1`", res_resumed["summary_markdown"])

        # Case 2: Normal non-empty assistant.message does NOT trigger auto-resume
        normal_prompts: list[list[str]] = []

        def normal_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "wFB:p1", "name": "m2-flightbook-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{
                    "pane_id": "wFB:p1",
                    "name": "m2-flightbook-r1",
                    "agent_status": "done",
                    "completion_seq": 5,
                    "agent_session": {"agent": "copilot", "kind": "id", "value": session_uuid},
                }]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="● FlightBook 实验结果核查完毕", stderr="")
            if cmd == ["agent", "prompt"]:
                normal_prompts.append(list(args))
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(args)

        res_normal = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=apply_receipt,
            state_file=self.test_root / "empty-turn-state-2.json",
            session_state_dir=self.test_root / "session-state",
            no_sync_linear=True,
            runner=normal_runner,
            max_polls=2,
        )
        self.assertTrue(res_normal["ok"])
        self.assertTrue(res_normal["all_settled"])
        self.assertEqual(res_normal["polls"], 1)
        self.assertEqual(normal_prompts, [])
        self.assertEqual(res_normal["targets"][0]["auto_resumed"], [])

        # Case 3: Repeated empty assistant.message hits max_empty_turn_resumes=2 and stops with blocked_reason="empty_turn_auto_resume_exhausted"
        exhaust_prompts: list[list[str]] = []
        empty_seq = {"n": 0}

        def write_next_empty_turn():
            empty_seq["n"] += 1
            n = empty_seq["n"]
            write_events([
                {
                    "type": "user.message",
                    "timestamp": f"2026-12-03T04:00:0{n}Z",
                    "data": {
                        "messageId": f"orig-msg-{n}",
                        "interactionId": f"inter-{n}",
                        "turnId": "0",
                        "content": "继续完成本轮回复",
                    },
                },
                {
                    "type": "tool.execution_complete",
                    "timestamp": f"2026-12-03T04:00:1{n}Z",
                    "data": {"interactionId": f"inter-{n}", "turnId": "0"},
                },
                {
                    "type": "assistant.message",
                    "timestamp": f"2026-12-03T04:00:2{n}Z",
                    "data": {
                        "messageId": f"empty-asst-{n}",
                        "originatingMessageId": f"orig-msg-{n}",
                        "interactionId": f"inter-{n}",
                        "turnId": "1",
                        "content": "   ",
                        "toolRequests": [],
                        "outputTokens": 6,
                    },
                },
            ])

        write_next_empty_turn()

        def exhausted_runner(args, **kwargs):
            cmd = args[1:3]
            if cmd == ["pane", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"panes": [{"pane_id": "wFB:p1", "name": "m2-flightbook-r1"}]}), stderr="")
            if cmd == ["agent", "list"]:
                return SimpleNamespace(returncode=0, stdout=json.dumps({"agents": [{
                    "pane_id": "wFB:p1",
                    "name": "m2-flightbook-r1",
                    "agent_status": "idle",
                    "completion_seq": empty_seq["n"] + 10,
                    "agent_session": {"agent": "copilot", "kind": "id", "value": session_uuid},
                }]}), stderr="")
            if cmd == ["agent", "read"]:
                return SimpleNamespace(returncode=0, stdout="● Tool output", stderr="")
            if cmd == ["agent", "prompt"]:
                exhaust_prompts.append(list(args))
                write_next_empty_turn()
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")
            raise AssertionError(args)

        res_exhausted = self.router.watch_dispatched_m2(
            plan,
            apply_receipt=apply_receipt,
            state_file=self.test_root / "empty-turn-state-3.json",
            session_state_dir=self.test_root / "session-state",
            max_empty_turn_resumes=2,
            no_sync_linear=True,
            runner=exhausted_runner,
            interval=0.01,
            max_wait=5.0,
            max_polls=6,
            sleep_fn=lambda _: None,
        )
        self.assertTrue(res_exhausted["all_settled"])
        self.assertTrue(res_exhausted["needs_owner_attention"])
        self.assertEqual(len(exhaust_prompts), 2)
        ex_rep = res_exhausted["targets"][0]
        self.assertEqual(ex_rep["status"], "blocked")
        self.assertEqual(ex_rep["blocked_reason"], "empty_turn_auto_resume_exhausted")
        self.assertEqual(len(ex_rep["auto_resumed"]), 2)
        self.assertIn("NEEDS OWNER (empty_turn_auto_resume_exhausted)", res_exhausted["summary_markdown"])

    def test_wave21d_m2_dispatcher_role_and_cindy_bridge_concurrent_cache_and_dual_mac_hostnames(self):
        # 1) apply_engine._apply_herdr passes --role m2_dispatcher when spawning NEW_M2
        plan = self.router.build_plan(
            "新建一个 QuantLab 话题 M2",
            [],
            mock_magpie={"route": "CREATE_NEW_M2", "targets": [{
                "topic_id": "new-topic-quantlab",
                "target_repo": "QuantLab",
                "sub_prompt": "初始化 QuantLab 研究",
                "wave_order": 1,
                "dispatch_script": "/tmp/fake-herdr-dispatch",
            }]},
        )
        calls: list[list[str]] = []

        def fake_runner(args, **kwargs):
            calls.append(list(args))
            return SimpleNamespace(returncode=0, stdout='{"ok": true, "reused_existing": false, "workspace_id": "wQ1"}', stderr="")

        applied = self.router.apply_plan(plan, approve=True, no_sync_linear=True, runner=fake_runner)
        self.assertTrue(applied["ok"])
        dispatch_cmd = next(cmd for cmd in calls if cmd[0] == "/tmp/fake-herdr-dispatch")
        self.assertIn("--role", dispatch_cmd)
        role_idx = dispatch_cmd.index("--role")
        self.assertEqual(dispatch_cmd[role_idx + 1], "m2_dispatcher")

        # 2) MacBook Pro and dynamic socket.gethostname() are recognized as local Cindy devices (never misclassified as remote)
        sid = "1216bc8b-0dcb-448d-b394-289347b9455e"
        with patch("socket.gethostname", return_value="workstation-MacBook-Pro.local"):
            for local_tok in ("MacBook Pro", "MacBook-Pro", "workstation-MacBook-Pro.local", "local"):
                val = self.router.validate_cindy_session_id(f"{local_tok}::{sid}", source_device_id=local_tok)
                self.assertTrue(val["valid"], local_tok)
                self.assertEqual(val["source_device_id"], "local", local_tok)
                self.assertEqual(val["target_session_id"], sid, local_tok)
                self.assertEqual(val["source_device_name"], "workstation-MacBook-Pro", local_tok)

        # 3) discover_cindy_mcp_bridge uses 5-way concurrent probing with <=2.5s timeout and hits module cache on repeat discovery
        cb_mod = next(m for m in self.router._CORE_MODULES if m.__name__.endswith("cindy_bridge"))
        cb_mod._LAST_ACTIVE_CINDY_BRIDGE.clear()
        loc_root = self.test_root / "cindy-locs" / "acc1" / "thread-index" / "locations"
        loc_root.mkdir(parents=True, exist_ok=True)
        target_tid = "00000000-0000-4000-8000-000000000012"
        for i in range(15):
            tid = f"00000000-0000-4000-8000-{i:012d}"
            f_path = loc_root / f"loc-{i:02d}.json"
            f_path.write_text(json.dumps({"threadId": tid}), encoding="utf-8")

        probe_Calls: list[tuple[str, str, float]] = []

        def fake_mcp_post(url, *, token, method, params, mcp_session_id="", req_id=1, timeout=8.0):
            probe_Calls.append((method, (params.get("_meta") or {}).get("threadId", ""), timeout))
            if method == "initialize":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2024-11-05"}}, "mcp-sid-fast"
            tid = (params.get("_meta") or {}).get("threadId")
            if tid == target_tid:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "session_id": sid})}]},
                }, "mcp-sid-fast"
            return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": "NO_SESSION_CONTEXT"}]}}, "mcp-sid-fast"

        with patch.object(self.router, "_mcp_jsonrpc_post", side_effect=fake_mcp_post):
            first_bridge = self.router.discover_cindy_mcp_bridge(
                helper_url="http://127.0.0.1:56705/mcp/cindy_helper",
                token="tok-fast",
                locations_root=self.test_root / "cindy-locs",
                runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
                timeout=8.0,
            )
            self.assertTrue(first_bridge["ok"])
            self.assertEqual(first_bridge["thread_id"], target_tid)
            self.assertTrue(all(t <= 2.5 for _, _, t in probe_Calls))

            probe_Calls.clear()
            second_bridge = self.router.discover_cindy_mcp_bridge(
                helper_url="http://127.0.0.1:56705/mcp/cindy_helper",
                token="tok-fast",
                locations_root=self.test_root / "cindy-locs",
                runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
            )
            self.assertTrue(second_bridge["ok"])
            self.assertTrue(second_bridge.get("cache_hit"))
            self.assertEqual(len(probe_Calls), 1)
            self.assertEqual(probe_Calls[0][1], target_tid)
        cb_mod._LAST_ACTIVE_CINDY_BRIDGE.clear()


if __name__ == "__main__":
    unittest.main()
