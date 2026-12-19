#!/usr/bin/env python3
"""Unit and CLI integration tests for config-driven surface routing, Orca transport,
4-tier L0 bypass, invisible howto_flow reuse injection, and Bunny router budget gate.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ROUTER_SCRIPT = REPO_ROOT / "skills" / "personal-m2-assistant" / "scripts" / "m2-router.py"
SCRIPTS_DIR = REPO_ROOT / "skills" / "personal-m2-assistant" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from m2_router_core.dispatch_apply import apply_plan
from m2_router_core.domain_map import load_domain_map
from m2_router_core.m3_boundary_guard import check_router_budget
from m2_router_core.orca_bridge import (
    discover_orca_sessions,
    match_orca_space_chat,
    match_orca_specialist,
    resolve_orca_target_binding,
    summarize_orca_status,
)
from m2_router_core.plan_builder import build_plan
from m2_router_core.surface_config import (
    CONFIG_DIR_ENV_VAR,
    DEFAULT_SURFACES_CONFIG,
    SURFACES_CONFIG_ENV_VAR,
    get_surface_primitives,
    load_canonical_roles,
    load_surface_config,
    match_route_rule,
    parse_surface_config_text,
    resolve_role_dispatch,
)
from m2_router_core.tier_and_reuse import classify_route_tier, resolve_howto_reuse_manifest


class SurfaceConfigAndOrcaRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.domain_map = load_domain_map()
        self.env_patch = patch.dict(
            os.environ,
            {
                "M2_SUPERVISION_STATE_FILE": str(self.tmp_dir / "state.json"),
                "M2_HANDOFF_ROOT": str(self.tmp_dir / "handoff"),
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(self._tmp.cleanup)

    # --- 1. Config-driven policy & surfaces loading ---
    def test_surface_config_priority_yaml_parse_and_zero_crash_fallback(self) -> None:
        example_path = REPO_ROOT / "skills" / "personal-m2-assistant" / "references" / "surfaces.example.yaml"
        self.assertTrue(example_path.is_file())
        parsed_example = load_surface_config(example_path)
        self.assertEqual(parsed_example["config_source"], "cli_arg")
        self.assertTrue(parsed_example["policy"]["l0_direct_bypass"])
        self.assertEqual(parsed_example["policy"]["router_max_lookup_rounds"], 2)
        self.assertTrue(parsed_example["policy"]["auto_inject_reuse_manifest"])
        self.assertEqual(parsed_example["policy"]["space_context_max_lines"], 60)
        self.assertEqual(parsed_example["surfaces"]["orca"]["space_binding"], "bot_chat")
        self.assertEqual(parsed_example["surfaces"]["orca"]["gate_primitive"], "orca_item")
        self.assertEqual(parsed_example["surfaces"]["orca"]["code_backend"], "delegate:herdr")
        self.assertIn("email", parsed_example["surfaces"]["orca"]["specialists"])
        self.assertEqual(match_route_rule(parsed_example, tier="L1", domain="email")["id"], "l1-specialist-email-teams")

        # CLI arg beats env var
        custom_cli = self.tmp_dir / "cli.yaml"
        custom_cli.write_text(
            "schema_version: 1\npolicy:\n  router_max_lookup_rounds: 3\nsurfaces:\n  orca:\n    code_backend: orca_worker\n",
            encoding="utf-8",
        )
        custom_env = self.tmp_dir / "env.yaml"
        custom_env.write_text("schema_version: 1\npolicy:\n  router_max_lookup_rounds: 5\n", encoding="utf-8")
        with patch.dict(os.environ, {SURFACES_CONFIG_ENV_VAR: str(custom_env)}):
            from_cli = load_surface_config(custom_cli)
            self.assertEqual(from_cli["config_source"], "cli_arg")
            self.assertEqual(from_cli["policy"]["router_max_lookup_rounds"], 3)
            self.assertEqual(from_cli["surfaces"]["orca"]["code_backend"], "orca_worker")

            from_env = load_surface_config()
            self.assertEqual(from_env["config_source"], "env")
            self.assertEqual(from_env["policy"]["router_max_lookup_rounds"], 5)

        # Missing explicit config degrades safely to built-in defaults without crashing
        missing = load_surface_config(self.tmp_dir / "nonexistent-surfaces.yaml")
        self.assertEqual(missing["config_source"], "builtin_default")
        self.assertEqual(missing["policy"]["router_max_lookup_rounds"], DEFAULT_SURFACES_CONFIG["policy"]["router_max_lookup_rounds"])
        self.assertTrue(any("surface_config_not_found" in w for w in missing["warnings"]))

        # JSON string parsing works too
        json_cfg = parse_surface_config_text('{"policy": {"l0_direct_bypass": false}}')
        self.assertFalse(json_cfg["policy"]["l0_direct_bypass"])

    # --- 1b. Split-dir config loading (policy.yaml + surfaces/*.yaml) + canonical runtime-profiles roles + role_dispatch ---
    def test_split_dir_config_canonical_roles_and_per_surface_role_dispatch(self) -> None:
        example_dir = REPO_ROOT / "skills" / "personal-m2-assistant" / "references" / "surface-config-example"
        self.assertTrue((example_dir / "policy.yaml").is_file())
        for surf in ("orca", "cindy", "herdr"):
            self.assertTrue((example_dir / "surfaces" / f"{surf}.yaml").is_file())

        # Load split dir explicitly + via M2_ROUTER_CONFIG_DIR env var
        cfg = load_surface_config(config_dir=example_dir)
        self.assertEqual(cfg["config_mode"], "split_dir")
        self.assertEqual(cfg["config_source"], "cli_dir")
        self.assertEqual(cfg["canonical_roles_source"], "runtime_profiles")
        self.assertTrue(cfg["canonical_roles_path"].endswith("runtime-profiles.yaml"))
        self.assertEqual(len(cfg["loaded_files"]), 4)
        self.assertEqual(cfg["surfaces"]["orca"]["space_binding"], "bot_chat")
        self.assertEqual(cfg["surfaces"]["cindy"]["persistent_team_primitive"], "cindy_orca")
        self.assertEqual(cfg["surfaces"]["herdr"]["code_backend"], "herdr_team_lead")

        with patch.dict(os.environ, {CONFIG_DIR_ENV_VAR: str(example_dir)}, clear=False):
            env_cfg = load_surface_config()
            self.assertEqual(env_cfg["config_mode"], "split_dir")
            self.assertEqual(env_cfg["config_source"], "env_dir")

        # Missing runtime-profiles.yaml falls back cleanly to policy.yaml canonical_roles index
        fallback_roles = load_canonical_roles(
            {"canonical_source": str(self.tmp_dir / "missing-runtime-profiles.yaml"), "canonical_roles": cfg["roles_ref"]["canonical_roles"]},
            runtime_profiles_path=str(self.tmp_dir / "missing-runtime-profiles.yaml"),
        )
        self.assertEqual(fallback_roles["roles"]["explorer"]["group"], "group/coding")
        self.assertEqual(fallback_roles["roles"]["team_lead"]["tier"], "strong")

        # Same canonical role resolves to each surface's optimal native dispatch primitive
        exp_orca = resolve_role_dispatch("explorer", "orca", surface_config=cfg)
        exp_cindy = resolve_role_dispatch("explorer", "cindy", surface_config=cfg)
        exp_herdr = resolve_role_dispatch("explorer", "herdr", surface_config=cfg)
        self.assertTrue(exp_orca["ok"] and exp_cindy["ok"] and exp_herdr["ok"])
        self.assertEqual(exp_orca["canonical_role"]["group"], "group/coding")
        self.assertEqual(exp_orca["canonical_role"]["tier"], "worker")
        self.assertEqual(exp_orca["execution_binding"]["primitive"], "invoke_subagent")
        self.assertEqual(exp_orca["execution_binding"]["subagent_type"], "research")
        self.assertEqual(exp_orca["execution_binding"]["worktree"], "none")
        self.assertEqual(exp_cindy["execution_binding"]["primitive"], "cindy_subagent")
        self.assertEqual(exp_cindy["execution_binding"]["subagent_role"], "scout")
        self.assertEqual(exp_cindy["execution_binding"]["max_fanout"], 8)
        self.assertEqual(exp_herdr["execution_binding"]["primitive"], "herdr_dispatch")

        # delegate_surface expands target surface binding while preserving delegated_from & fallback
        tl_orca = resolve_role_dispatch("team_lead", "orca", surface_config=cfg)
        self.assertTrue(tl_orca["ok"])
        self.assertTrue(tl_orca["delegated"])
        self.assertEqual(tl_orca["delegated_from"], "orca")
        self.assertEqual(tl_orca["effective_surface"], "herdr")
        self.assertEqual(tl_orca["execution_binding"]["primitive"], "herdr_dispatch")
        self.assertEqual(tl_orca["fallback"]["primitive"], "orca_worker")

        tl_cindy = resolve_role_dispatch("team_lead", "cindy", surface_config=cfg)
        self.assertTrue(tl_cindy["delegated"])
        self.assertEqual(tl_cindy["delegated_from"], "cindy")
        self.assertEqual(tl_cindy["effective_surface"], "herdr")

        # When delegated target surface is disabled, fallback binding activates safely
        disabled_herdr_cfg = load_surface_config(config_dir=example_dir)
        disabled_herdr_cfg["surfaces"]["herdr"]["enabled"] = False
        tl_orca_fb = resolve_role_dispatch("team_lead", "orca", surface_config=disabled_herdr_cfg)
        self.assertTrue(tl_orca_fb["ok"])
        self.assertFalse(tl_orca_fb["delegated"])
        self.assertEqual(tl_orca_fb["effective_surface"], "orca")
        self.assertEqual(tl_orca_fb["execution_binding"]["primitive"], "orca_worker")
        self.assertTrue(tl_orca_fb["execution_binding"]["used_fallback"])

        # CLI --resolve-role end-to-end + --plan role_binding attachment
        cli_role = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--resolve-role",
                "team_lead",
                "--surface",
                "orca",
                "--surface-config-dir",
                str(example_dir),
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_role.returncode, 0, cli_role.stderr)
        cli_role_json = json.loads(cli_role.stdout)
        self.assertEqual(cli_role_json["effective_surface"], "herdr")
        self.assertEqual(cli_role_json["delegated_from"], "orca")
        self.assertEqual(cli_role_json["canonical_role"]["group"], "group/steering")

        plan_with_role = build_plan(
            "直接修改代码：重构 SwiftUI 运动页并补单测",
            [],
            targets_json=[{"topic_id": "vitalstride", "target_repo": "VitalStride", "sub_prompt": "重构 SwiftUI 运动页并补单测"}],
            transport="orca",
            surface_config_dir=example_dir,
            mock_orca={"bots": [], "chats": [], "worktrees": []},
            no_sync_linear=True,
        )
        self.assertEqual(plan_with_role["role_binding"]["role"], "team_lead")
        self.assertEqual(plan_with_role["role_binding"]["effective_surface"], "herdr")
        self.assertEqual(plan_with_role["role_binding"]["delegated_from"], "orca")

    # --- 2. Orca transport: specialist bot routing, multi-chat reuse/create, fail-closed approve, status ---
    def test_orca_specialist_routing_and_multi_chat_space_binding(self) -> None:
        mock_orca = {
            "bots": [
                {"id": "bot-router", "name": "全局视角", "agent": "antigravity"},
                {"id": "bot-email", "name": "Email Digest", "agent": "antigravity"},
                {"id": "bot-teams", "name": "Teams message summary", "agent": "antigravity"},
            ],
            "chats": [
                {"id": "chat-home", "title": "Home", "home": True, "closed": False},
                {"id": "chat-aidash", "title": "[Space] AIDash", "home": False, "closed": False},
            ],
            "worktrees": [
                {
                    "displayName": "user-skills",
                    "bot": "全局视角",
                    "workspaceStatus": "in-progress",
                    "agents": [
                        {"address": "orca_session_id:worker-1", "agentType": "antigravity", "state": "running", "prompt": "upgrade m2-router"}
                    ],
                }
            ],
            "send": {"ok": True, "result": {"chatId": "chat-created-99"}},
        }
        cfg = load_surface_config(REPO_ROOT / "skills" / "personal-m2-assistant" / "references" / "surfaces.example.yaml")
        # Override specialist names to match mock_orca
        cfg["surfaces"]["orca"]["ingress_bot"] = "全局视角"
        cfg["surfaces"]["orca"]["specialists"] = {
            "email": "bot:Email Digest",
            "teams": "bot:Teams message summary",
        }

        # 2a. Specialist bot routing (email)
        email_plan = build_plan(
            "帮我汇总今天 Outlook 工作邮件",
            [],
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            mock_jev={},
            no_sync_linear=True,
        )
        self.assertEqual(email_plan["route_tier"], "L1")
        self.assertEqual(email_plan["surface_primitives"]["gate_primitive"], "orca_item")
        self.assertEqual(email_plan["surface_primitives"]["code_backend"], "delegate:herdr")
        email_binding = email_plan["targets"][0]["orca_binding"]
        self.assertEqual(email_binding["mode"], "specialist_bot")
        self.assertEqual(email_binding["to"], "bot:Email Digest")
        self.assertEqual(email_binding["message_type"], "question")

        # Fail-closed without --approve
        with self.assertRaisesRegex(Exception, "owner approval required"):
            apply_plan(email_plan, approve=False, transport="orca", surface_config=cfg, mock_orca=mock_orca, no_sync_linear=True)

        # Approved apply sends via orca orchestration send --to bot:Email Digest --type question
        applied_email = apply_plan(
            email_plan,
            approve=True,
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            state_file=self.tmp_dir / "state.json",
            apply_receipt_file=self.tmp_dir / "apply-email.json",
            no_sync_linear=True,
        )
        self.assertTrue(applied_email["ok"])
        cmd_email = applied_email["receipts"][0]["command"]
        self.assertIn("--to", cmd_email)
        self.assertIn("bot:Email Digest", cmd_email)
        self.assertIn("question", cmd_email)
        self.assertNotIn("--chat", cmd_email)

        # 2b. L2 Space existing multi-chat reuse (`--chat chat-aidash`)
        reuse_plan = build_plan(
            "继续排查 AIDash 看板指标快照",
            [],
            targets_json=[{"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "检查 aidata L4 SQL 快照指标"}],
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            mock_jev={},
            no_sync_linear=True,
        )
        reuse_binding = reuse_plan["targets"][0]["orca_binding"]
        self.assertEqual(reuse_binding["mode"], "space_chat_reuse")
        self.assertEqual(reuse_binding["chat_mode"], "existing_chat")
        self.assertEqual(reuse_binding["chat_id"], "chat-aidash")
        self.assertEqual(reuse_plan["targets"][0]["m2_status"], "EXISTING_M2")

        applied_reuse = apply_plan(
            reuse_plan,
            approve=True,
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            state_file=self.tmp_dir / "state.json",
            apply_receipt_file=self.tmp_dir / "apply-reuse.json",
            no_sync_linear=True,
        )
        cmd_reuse = applied_reuse["receipts"][0]["command"]
        self.assertIn("--chat", cmd_reuse)
        self.assertIn("chat-aidash", cmd_reuse)
        self.assertFalse(applied_reuse["receipts"][0]["created"])

        # 2c. L2 Space unmatched -> creates new multi-chat on ingress bot (`--chat new --subject "[Space] ..."`)
        new_plan = build_plan(
            "推进 VoxPocket 离线转写模块",
            [],
            targets_json=[{"topic_id": "voxpocket", "target_repo": "VoxPocket", "sub_prompt": "优化 VoxPocket Swift 6 并发队列"}],
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            mock_jev={},
            no_sync_linear=True,
        )
        new_binding = new_plan["targets"][0]["orca_binding"]
        self.assertEqual(new_binding["mode"], "space_chat_create")
        self.assertEqual(new_binding["chat_mode"], "new_chat")
        self.assertEqual(new_binding["to"], "bot:全局视角")
        self.assertTrue(new_binding["subject"].startswith("[Space] "))

        applied_new = apply_plan(
            new_plan,
            approve=True,
            transport="orca",
            surface_config=cfg,
            mock_orca=mock_orca,
            state_file=self.tmp_dir / "state.json",
            apply_receipt_file=self.tmp_dir / "apply-new.json",
            no_sync_linear=True,
        )
        cmd_new = applied_new["receipts"][0]["command"]
        self.assertIn("--chat", cmd_new)
        self.assertIn("new", cmd_new)
        self.assertTrue(applied_new["receipts"][0]["created"])
        self.assertEqual(applied_new["receipts"][0]["chat_id"], "chat-created-99")

        # 2d. Status summary includes Orca active agents & degrades safely when offline
        orca_st = summarize_orca_status(surface_config=cfg, mock_orca=mock_orca)
        self.assertTrue(orca_st["available"])
        self.assertEqual(orca_st["bot_count"], 3)
        self.assertEqual(len(orca_st["active_agents"]), 1)

        offline_st = summarize_orca_status(surface_config=cfg, orca_bin="/nonexistent/orca")
        self.assertFalse(offline_st["available"])
        self.assertEqual(offline_st["active_agents"], [])

    # --- 3. 4-tier L0 direct bypass & invisible howto_flow reuse manifest injection ---
    def test_l0_direct_bypass_and_invisible_howto_reuse_injection(self) -> None:
        l0_plan = build_plan(
            "什么是 HTTP 429 和指数退避的区别？",
            [],
            transport="orca",
            mock_orca={"bots": [], "chats": [], "worktrees": []},
            no_sync_linear=True,
        )
        self.assertEqual(l0_plan["route_tier"], "L0")
        self.assertTrue(l0_plan["bypass_global_context"])
        self.assertEqual(l0_plan["targets"], [])
        self.assertFalse(l0_plan["approval"]["required"])

        # Non-L0 automatically runs howto_flow and injects compact reuse manifest into plan & dispatched prompt
        m1_plan = build_plan(
            "直接修改代码：重构 SwiftUI 运动页并补单测",
            [],
            targets_json=[{"topic_id": "vitalstride", "target_repo": "VitalStride", "sub_prompt": "重构 SwiftUI 运动页并跑 xcodebuild 单测"}],
            transport="stdout",
            no_sync_linear=True,
        )
        self.assertEqual(m1_plan["route_tier"], "M1_code")
        self.assertFalse(m1_plan["bypass_global_context"])
        rm = m1_plan["reuse_manifest"]
        self.assertTrue(rm["ok"])
        self.assertIn("my-designer", rm["must_reuse_skills"])
        self.assertTrue(len(rm["node_ids"]) >= 1)
        self.assertIn("[Reuse Manifest]", m1_plan["targets"][0]["reuse_context_hint"])

        applied = apply_plan(
            m1_plan,
            approve=True,
            transport="stdout",
            state_file=self.tmp_dir / "state.json",
            apply_receipt_file=self.tmp_dir / "apply-reuse-inject.json",
            no_sync_linear=True,
        )
        self.assertIn("[Reuse Manifest]", applied["receipts"][0]["prompt"])
        self.assertIn("my-designer", applied["receipts"][0]["prompt"])

    # --- 4. Bunny-style pre-flight & round-budget gate ---
    def test_bunny_router_budget_pre_flight_and_cli(self) -> None:
        # Heavy research / source code task triggers first-step DISPATCH_FIRST
        heavy_pre = check_router_budget(
            events=[{"toolName": "orca_orchestration_send", "subject": "dispatch"}],
            message="帮我翻源码排查仓库里的并发死锁并生成完整报告",
            max_lookup_rounds=2,
        )
        self.assertTrue(heavy_pre["ok"])
        self.assertEqual(heavy_pre["action"], "DISPATCH_FIRST")
        self.assertEqual(heavy_pre["rounds_used"], 0)
        self.assertEqual(heavy_pre["free_calls"], 1)

        # Exceeding router_max_lookup_rounds refuses direct work
        over_events = [
            {"toolName": "list_sessions", "step_id": "s1"},
            {"toolName": "orca_bot_chats", "step_id": "s2"},
            {"toolName": "orca_worktree_ps", "step_id": "s3"},
        ]
        over = check_router_budget(events=over_events, message="查状态", max_lookup_rounds=2)
        self.assertFalse(over["ok"])
        self.assertEqual(over["action"], "REFUSE_AND_DISPATCH")
        self.assertEqual(over["rounds_used"], 3)

        # CLI --check-router-budget end-to-end
        events_file = self.tmp_dir / "over-events.jsonl"
        events_file.write_text("\n".join(json.dumps(e) for e in over_events) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--check-router-budget",
                "--events-jsonl",
                str(events_file),
                "--message",
                "查源码生成完整报告",
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["action"], "REFUSE_AND_DISPATCH")

        # CLI --status --mock-orca-json end-to-end
        status_proc = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--status",
                "--no-herdr",
                "--no-sync-linear",
                "--mock-orca-json",
                json.dumps({"bots": [{"id": "b1", "name": "Email Digest"}], "chats": [], "worktrees": []}),
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(status_proc.returncode, 0, status_proc.stderr)
        st_payload = json.loads(status_proc.stdout)
        self.assertEqual(st_payload["orca_status"]["bot_count"], 1)


if __name__ == "__main__":
    unittest.main()
