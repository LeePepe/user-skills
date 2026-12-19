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
    init_surface_config,
    load_canonical_roles,
    load_operator_delivery_policy,
    load_surface_config,
    match_route_rule,
    parse_surface_config_text,
    resolve_pr_merge_policy,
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
        self.assertTrue(exp_orca["execution_binding"]["read_only"])
        self.assertTrue(exp_orca["execution_binding"]["leaf_only"])
        self.assertTrue(exp_orca["execution_binding"]["parallel"])
        self.assertEqual(exp_orca["execution_binding"]["max_fanout"], 4)
        self.assertNotIn("remote_repo_fallback", exp_orca["execution_binding"])
        self.assertEqual(exp_cindy["execution_binding"]["primitive"], "cindy_subagent")
        self.assertEqual(exp_cindy["execution_binding"]["subagent_role"], "scout")
        self.assertEqual(exp_cindy["execution_binding"]["max_fanout"], 8)
        self.assertEqual(exp_herdr["execution_binding"]["primitive"], "herdr_dispatch")

        # Orca research_primary/research_co, planner, planner_reviewer, code_reviewer, writer contracts
        for r_role in ("research_primary", "research_co"):
            r_disp = resolve_role_dispatch(r_role, "orca", surface_config=cfg)
            self.assertTrue(r_disp["ok"])
            self.assertTrue(r_disp["execution_binding"]["read_only"])
            self.assertTrue(r_disp["execution_binding"]["leaf_only"])
            self.assertTrue(r_disp["execution_binding"]["parallel"])

        planner_orca = resolve_role_dispatch("planner", "orca", surface_config=cfg)
        self.assertTrue(planner_orca["ok"])
        self.assertEqual(planner_orca["execution_binding"]["primitive"], "bot_chat")
        self.assertTrue(planner_orca["execution_binding"]["can_dispatch_readonly_explorer"])
        self.assertEqual(planner_orca["execution_binding"]["max_explorer_fanout"], 4)

        pr_orca = resolve_role_dispatch("planner_reviewer", "orca", surface_config=cfg)
        self.assertTrue(pr_orca["ok"])
        self.assertEqual(pr_orca["execution_binding"]["primitive"], "orca_worker")
        self.assertEqual(pr_orca["execution_binding"]["agent"], "codex")
        self.assertEqual(pr_orca["execution_binding"]["worktree"], "none")
        self.assertTrue(pr_orca["execution_binding"]["cross_vendor_from_runtime_profiles"])
        self.assertTrue(pr_orca["execution_binding"]["read_only"])

        cr_orca = resolve_role_dispatch("code_reviewer", "orca", surface_config=cfg)
        self.assertTrue(cr_orca["ok"])
        self.assertEqual(cr_orca["execution_binding"]["primitive"], "orca_worker")
        self.assertEqual(cr_orca["execution_binding"]["agent"], "codex")
        self.assertEqual(cr_orca["execution_binding"]["worktree"], "new-child")
        self.assertTrue(cr_orca["execution_binding"]["cross_vendor_from_runtime_profiles"])
        self.assertTrue(cr_orca["execution_binding"]["read_only"])

        writer_orca = resolve_role_dispatch("writer", "orca", surface_config=cfg)
        self.assertTrue(writer_orca["ok"])
        self.assertEqual(writer_orca["execution_binding"]["primitive"], "orca_worker")
        self.assertEqual(writer_orca["execution_binding"]["worktree"], "new-child")
        self.assertEqual(writer_orca["execution_binding"]["parallel_max"], 4)
        self.assertTrue(writer_orca["execution_binding"]["require_disjoint_owned_paths"])
        self.assertFalse(writer_orca["execution_binding"]["self_merge_allowed"])

        # Orca team_lead runs native orca_multi_role (not delegated) with advisory delegate_surface(herdr) fallback
        tl_orca = resolve_role_dispatch("team_lead", "orca", surface_config=cfg)
        self.assertTrue(tl_orca["ok"])
        self.assertFalse(tl_orca["delegated"])
        self.assertIsNone(tl_orca["delegated_from"])
        self.assertEqual(tl_orca["effective_surface"], "orca")
        self.assertEqual(tl_orca["execution_binding"]["primitive"], "orca_multi_role")
        self.assertEqual(tl_orca["execution_binding"]["plan_reviewer_agent"], "codex")
        self.assertEqual(tl_orca["execution_binding"]["code_reviewer_agent"], "codex")
        self.assertEqual(tl_orca["execution_binding"]["parallel_writers_max"], 4)
        self.assertEqual(tl_orca["fallback"], {"primitive": "delegate_surface", "target_surface": "herdr"})
        self.assertEqual(cfg["surfaces"]["orca"]["code_backend"], "orca_multi_role")
        self.assertEqual(cfg["surfaces"]["orca"]["code_backend_fallback"], "delegate:herdr")
        orca_prims = get_surface_primitives(cfg, "orca")
        self.assertEqual(orca_prims["bot_base_contract"], "~/.config/m2-router/surfaces/orca-bot-base.md")
        self.assertEqual(orca_prims["code_backend"], "orca_multi_role")
        self.assertEqual(orca_prims["code_backend_fallback"], "delegate:herdr")

        # delegate_surface still expands target surface binding on delegating routes (e.g., cindy team_lead, orca fresh_eyes)
        tl_cindy = resolve_role_dispatch("team_lead", "cindy", surface_config=cfg)
        self.assertTrue(tl_cindy["delegated"])
        self.assertEqual(tl_cindy["delegated_from"], "cindy")
        self.assertEqual(tl_cindy["effective_surface"], "herdr")
        self.assertEqual(tl_cindy["execution_binding"]["primitive"], "herdr_dispatch")

        fe_orca = resolve_role_dispatch("fresh_eyes", "orca", surface_config=cfg)
        self.assertTrue(fe_orca["ok"])
        self.assertTrue(fe_orca["delegated"])
        self.assertEqual(fe_orca["delegated_from"], "orca")
        self.assertEqual(fe_orca["effective_surface"], "herdr")

        # When herdr is disabled:
        # 1) Orca team_lead stays native orca_multi_role (advisory fallback is NOT auto-triggered)
        disabled_herdr_cfg = load_surface_config(config_dir=example_dir)
        disabled_herdr_cfg["surfaces"]["herdr"]["enabled"] = False
        tl_orca_herdr_off = resolve_role_dispatch("team_lead", "orca", surface_config=disabled_herdr_cfg)
        self.assertTrue(tl_orca_herdr_off["ok"])
        self.assertFalse(tl_orca_herdr_off["delegated"])
        self.assertEqual(tl_orca_herdr_off["effective_surface"], "orca")
        self.assertEqual(tl_orca_herdr_off["execution_binding"]["primitive"], "orca_multi_role")
        self.assertNotIn("used_fallback", tl_orca_herdr_off["execution_binding"])

        # 2) Delegating routes whose target surface is disabled still auto-activate their fallback
        #    (e.g., cindy specialist -> orca disabled -> read_headless_state, plus synthetic delegating team_lead -> herdr disabled)
        disabled_orca_cfg = load_surface_config(config_dir=example_dir)
        disabled_orca_cfg["surfaces"]["orca"]["enabled"] = False
        cindy_spec_fb = resolve_role_dispatch("specialist", "cindy", surface_config=disabled_orca_cfg)
        self.assertTrue(cindy_spec_fb["ok"])
        self.assertFalse(cindy_spec_fb["delegated"])
        self.assertEqual(cindy_spec_fb["effective_surface"], "cindy")
        self.assertEqual(cindy_spec_fb["execution_binding"]["primitive"], "read_headless_state")
        self.assertTrue(cindy_spec_fb["execution_binding"]["used_fallback"])
        self.assertEqual(cindy_spec_fb["execution_binding"]["delegation_unavailable_surface"], "orca")

        synth_delegate_dir = self.tmp_dir / "synth-delegate-cfg"
        (synth_delegate_dir / "surfaces").mkdir(parents=True)
        (synth_delegate_dir / "surfaces" / "cindy.yaml").write_text(
            "surface: cindy\nenabled: true\nrole_dispatch:\n  team_lead:\n    primitive: \"delegate_surface\"\n"
            "    target_surface: \"herdr\"\n    fallback:\n      primitive: \"cindy_orca\"\n",
            encoding="utf-8",
        )
        synth_cfg = load_surface_config(config_dir=synth_delegate_dir)
        synth_cfg["surfaces"]["herdr"]["enabled"] = False
        synth_tl_fb = resolve_role_dispatch("team_lead", "cindy", surface_config=synth_cfg)
        self.assertTrue(synth_tl_fb["ok"])
        self.assertFalse(synth_tl_fb["delegated"])
        self.assertEqual(synth_tl_fb["effective_surface"], "cindy")
        self.assertEqual(synth_tl_fb["execution_binding"]["primitive"], "cindy_orca")
        self.assertTrue(synth_tl_fb["execution_binding"]["used_fallback"])
        self.assertEqual(synth_tl_fb["execution_binding"]["delegation_unavailable_surface"], "herdr")

        # Built-in DEFAULT_SURFACES_CONFIG (no config dir) has 100% parity with raw unmerged surface-config-example
        raw_policy_tmpl = parse_surface_config_text((example_dir / "policy.yaml").read_text(encoding="utf-8"))
        raw_orca_tmpl = parse_surface_config_text((example_dir / "surfaces" / "orca.yaml").read_text(encoding="utf-8"))
        self.assertEqual(
            raw_policy_tmpl["policy"]["role_enforcement"],
            DEFAULT_SURFACES_CONFIG["policy"]["role_enforcement"],
        )
        self.assertEqual(
            raw_orca_tmpl["bot_base_contract"],
            DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["bot_base_contract"],
        )
        self.assertEqual(
            raw_orca_tmpl["ingress_bot"],
            DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["ingress_bot"],
        )
        self.assertEqual(
            raw_orca_tmpl["specialists"],
            DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["specialists"],
        )
        self.assertEqual(
            raw_orca_tmpl["primitives"],
            DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["primitives"],
        )
        for role_name in (
            "explorer",
            "research_primary",
            "research_co",
            "planner",
            "planner_reviewer",
            "code_reviewer",
            "team_lead",
            "writer",
        ):
            self.assertIn(role_name, raw_orca_tmpl["role_dispatch"])
            self.assertEqual(
                raw_orca_tmpl["role_dispatch"][role_name],
                DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["role_dispatch"][role_name],
                f"unmerged orca.yaml role_dispatch drift for '{role_name}'",
            )
        self.assertEqual(
            raw_orca_tmpl["role_dispatch"],
            DEFAULT_SURFACES_CONFIG["surfaces"]["orca"]["role_dispatch"],
        )

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(CONFIG_DIR_ENV_VAR, None)
            os.environ.pop(SURFACES_CONFIG_ENV_VAR, None)
            builtin_cfg = load_surface_config(config_dir=self.tmp_dir / "does-not-exist-config-dir")
        self.assertEqual(builtin_cfg["config_source"], "builtin_default")
        self.assertEqual(builtin_cfg["policy"], cfg["policy"])
        self.assertEqual(builtin_cfg["surfaces"], cfg["surfaces"])
        self.assertEqual(builtin_cfg["routes"], cfg["routes"])
        self.assertEqual(
            builtin_cfg["policy"]["role_enforcement"],
            {
                "strict_role_separation": True,
                "require_plan_review_before_code": True,
                "allow_parallel_writers_on_disjoint_paths": True,
                "require_independent_cross_vendor_reviewer": True,
                "writer_cannot_self_merge_without_review": True,
                "planner_can_dispatch_readonly_explorer": True,
                "planner_explorer_max_fanout": 4,
                "explorer_strict_leaf_no_nesting": True,
                "two_level_plan_contract": True,
            },
        )
        builtin_tl_orca = resolve_role_dispatch("team_lead", "orca", surface_config=builtin_cfg)
        self.assertFalse(builtin_tl_orca["delegated"])
        self.assertEqual(builtin_tl_orca["effective_surface"], "orca")
        self.assertEqual(builtin_tl_orca["execution_binding"]["primitive"], "orca_multi_role")
        self.assertEqual(builtin_cfg["surfaces"]["orca"]["code_backend_fallback"], "delegate:herdr")
        self.assertEqual(
            get_surface_primitives(builtin_cfg, "orca")["bot_base_contract"],
            "~/.config/m2-router/surfaces/orca-bot-base.md",
        )

        # policy.role_enforcement override & clamping (>= 1 for planner_explorer_max_fanout)
        clamp_dir = self.tmp_dir / "clamp-role-enforcement"
        clamp_dir.mkdir()
        (clamp_dir / "policy.yaml").write_text(
            "schema_version: 2\npolicy:\n  role_enforcement:\n    planner_explorer_max_fanout: 0\n"
            "    two_level_plan_contract: false\n",
            encoding="utf-8",
        )
        clamped_cfg = load_surface_config(config_dir=clamp_dir)
        self.assertEqual(clamped_cfg["policy"]["role_enforcement"]["planner_explorer_max_fanout"], 1)
        self.assertFalse(clamped_cfg["policy"]["role_enforcement"]["two_level_plan_contract"])
        self.assertTrue(clamped_cfg["policy"]["role_enforcement"]["strict_role_separation"])

        neg_dir = self.tmp_dir / "neg-role-enforcement"
        neg_dir.mkdir()
        (neg_dir / "policy.yaml").write_text(
            "schema_version: 2\npolicy:\n  role_enforcement:\n    planner_explorer_max_fanout: -7\n",
            encoding="utf-8",
        )
        neg_cfg = load_surface_config(config_dir=neg_dir)
        self.assertEqual(neg_cfg["policy"]["role_enforcement"]["planner_explorer_max_fanout"], 1)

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
        self.assertEqual(cli_role_json["effective_surface"], "orca")
        self.assertFalse(cli_role_json["delegated"])
        self.assertIsNone(cli_role_json["delegated_from"])
        self.assertEqual(cli_role_json["execution_binding"]["primitive"], "orca_multi_role")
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
        self.assertEqual(plan_with_role["role_binding"]["effective_surface"], "orca")
        self.assertFalse(plan_with_role["role_binding"]["delegated"])
        self.assertEqual(plan_with_role["role_binding"]["execution_binding"]["primitive"], "orca_multi_role")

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

    # --- 5. PR merge policy linkage (operator-policy.json + policy.yaml) + plan/apply injection ---
    def test_pr_merge_policy_resolution_cli_and_plan_dispatch_injection(self) -> None:
        example_dir = REPO_ROOT / "skills" / "personal-m2-assistant" / "references" / "surface-config-example"
        cfg = load_surface_config(config_dir=example_dir)
        self.assertEqual(cfg["operator_policy"]["source"], "operator_policy")
        self.assertTrue(cfg["operator_policy"]["path"].endswith("operator-policy.json"))
        self.assertTrue(cfg["operator_policy"]["delivery_requirements"]["auto_merge_when_checks_green"])

        # 5a. Personal repo via domain_map & sanitized owner/repo slug -> auto squash when gates green
        personal_res = resolve_pr_merge_policy(
            "alice/demo-repo",
            cfg,
            group="personal",
            domain_map=self.domain_map,
        )
        self.assertTrue(personal_res["ok"])
        self.assertEqual(personal_res["repo_scope"], "personal")
        self.assertEqual(personal_res["merge_mode"], "auto_squash_when_gates_green")
        self.assertTrue(personal_res["auto_merge_when_checks_green"])
        self.assertFalse(personal_res["require_owner_approval"])
        self.assertEqual(personal_res["gh_merge_command"], "gh pr merge --auto --squash --delete-branch")
        self.assertEqual(personal_res["gh_merge_direct_command"], "gh pr merge --squash --delete-branch")
        self.assertEqual(personal_res["required_gates"], ["ci_green", "cross_vendor_review", "r10_receipt"])
        self.assertEqual(personal_res["source"], "operator_policy+surface_policy")

        # 5b. Work shared repo via explicit group & via policy repo_patterns -> require_owner_approval
        work_res = resolve_pr_merge_policy(
            "corp/shared-repo",
            cfg,
            group="work-business",
            domain_map=self.domain_map,
        )
        self.assertEqual(work_res["repo_scope"], "work_shared")
        self.assertEqual(work_res["merge_mode"], "require_owner_approval")
        self.assertFalse(work_res["auto_merge_when_checks_green"])
        self.assertTrue(work_res["require_owner_approval"])
        self.assertIsNone(work_res["gh_merge_command"])
        self.assertIsNone(work_res["gh_merge_direct_command"])
        self.assertIn("owner_approval", work_res["required_gates"])
        self.assertIn("ci_green", work_res["required_gates"])
        self.assertEqual(work_res["source"], "operator_policy+surface_policy")

        # 5c. Inheriting operator-policy.json when auto_merge_when_checks_green is overridden to false
        custom_op = self.tmp_dir / "operator-policy-strict.json"
        custom_op.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "delivery_requirements": {
                        "auto_merge_when_checks_green": False,
                        "require_cross_vendor_review": False,
                        "require_r10_receipt": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        strict_dir = self.tmp_dir / "strict-cfg"
        strict_dir.mkdir()
        (strict_dir / "policy.yaml").write_text(
            f'schema_version: 2\npolicy:\n  operator_policy_ref: "{custom_op}"\n',
            encoding="utf-8",
        )
        strict_cfg = load_surface_config(config_dir=strict_dir)
        strict_personal = resolve_pr_merge_policy("alice/demo-repo", strict_cfg, group="personal")
        self.assertEqual(strict_personal["merge_mode"], "require_owner_approval")
        self.assertIsNone(strict_personal["gh_merge_command"])
        self.assertEqual(strict_personal["required_gates"], ["ci_green", "r10_receipt", "owner_approval"])

        # Missing operator-policy.json degrades safely without crashing
        missing_op = load_operator_delivery_policy(self.tmp_dir / "does-not-exist-operator-policy.json")
        self.assertEqual(missing_op["source"], "operator_policy")  # falls back to repo operator-policy.json

        # 5d. policy.yaml overrides repo_patterns & merge command
        override_dir = self.tmp_dir / "override-cfg"
        override_dir.mkdir()
        (override_dir / "policy.yaml").write_text(
            "\n".join(
                [
                    "schema_version: 2",
                    "policy:",
                    "  pr_merge:",
                    "    personal_owner_repos:",
                    '      gh_merge_command: "gh pr merge --squash --delete-branch"',
                    '      repo_patterns: ["alice/*"]',
                    "    work_shared_repos:",
                    '      repo_patterns: ["corp/*"]',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        ov_cfg = load_surface_config(config_dir=override_dir)
        ov_personal = resolve_pr_merge_policy("alice/demo-repo", ov_cfg)
        self.assertEqual(ov_personal["repo_scope"], "personal")
        self.assertEqual(ov_personal["matched_by"], "policy_repo_pattern")
        self.assertEqual(ov_personal["gh_merge_command"], "gh pr merge --squash --delete-branch")
        ov_work = resolve_pr_merge_policy("corp/shared-repo", ov_cfg)
        self.assertEqual(ov_work["repo_scope"], "work_shared")
        self.assertEqual(ov_work["matched_by"], "policy_repo_pattern")
        self.assertTrue(ov_work["require_owner_approval"])
        self.assertIsNone(ov_work["gh_merge_command"])

        # 5e. CLI --resolve-pr-merge end-to-end (personal vs work-business)
        cli_personal = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--resolve-pr-merge",
                "--repo",
                "alice/demo-repo",
                "--group",
                "personal",
                "--surface-config-dir",
                str(example_dir),
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_personal.returncode, 0, cli_personal.stderr)
        cli_p_json = json.loads(cli_personal.stdout)
        self.assertEqual(cli_p_json["repo_scope"], "personal")
        self.assertEqual(cli_p_json["merge_mode"], "auto_squash_when_gates_green")
        self.assertEqual(cli_p_json["gh_merge_command"], "gh pr merge --auto --squash --delete-branch")

        cli_work = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--resolve-pr-merge",
                "--repo",
                "corp/shared-repo",
                "--group",
                "work-business",
                "--surface-config-dir",
                str(example_dir),
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_work.returncode, 0, cli_work.stderr)
        cli_w_json = json.loads(cli_work.stdout)
        self.assertEqual(cli_w_json["repo_scope"], "work_shared")
        self.assertEqual(cli_w_json["merge_mode"], "require_owner_approval")
        self.assertIsNone(cli_w_json["gh_merge_command"])
        self.assertTrue(cli_w_json["require_owner_approval"])

        # 5f. --plan & --apply inject pr_merge_policy into target, dispatch_contract, and dispatched prompt
        personal_plan = build_plan(
            "直接修改代码：补充单元测试并开 PR",
            [],
            targets_json=[
                {
                    "topic_id": "skills-workflow",
                    "target_repo": "user-skills",
                    "sub_prompt": "补充路由单测并在门禁通过后提交 PR",
                }
            ],
            transport="stdout",
            surface_config_dir=example_dir,
            no_sync_linear=True,
        )
        t0 = personal_plan["targets"][0]
        self.assertEqual(t0["pr_merge_policy"]["repo_scope"], "personal")
        self.assertEqual(t0["pr_merge_policy"]["merge_mode"], "auto_squash_when_gates_green")
        self.assertEqual(t0["dispatch_contract"]["pr_merge_policy"]["repo_scope"], "personal")
        self.assertEqual(personal_plan["pr_merge_policy"]["repo_scope"], "personal")
        self.assertIn("[PR Merge Policy]", t0["pr_merge_policy_hint"])
        self.assertIn("gh pr merge --auto --squash --delete-branch", t0["pr_merge_policy_hint"])

        applied_personal = apply_plan(
            personal_plan,
            approve=True,
            transport="stdout",
            surface_config_dir=example_dir,
            state_file=self.tmp_dir / "state-pr.json",
            apply_receipt_file=self.tmp_dir / "apply-pr.json",
            no_sync_linear=True,
        )
        dispatched_prompt = applied_personal["receipts"][0]["prompt"]
        self.assertIn("[PR Merge Policy]", dispatched_prompt)
        self.assertIn("auto_squash_when_gates_green", dispatched_prompt)

        work_plan = build_plan(
            "直接修改代码：排查通知开关回归并开 PR",
            [],
            targets_json=[
                {
                    "topic_id": "sapphire-notification",
                    "target_repo": "bing-growth-sapphire-app",
                    "sub_prompt": "修复通知开关并等待评审",
                }
            ],
            transport="stdout",
            surface_config_dir=example_dir,
            no_sync_linear=True,
        )
        wt0 = work_plan["targets"][0]
        self.assertEqual(wt0["pr_merge_policy"]["repo_scope"], "work_shared")
        self.assertEqual(wt0["pr_merge_policy"]["merge_mode"], "require_owner_approval")
        self.assertTrue(wt0["pr_merge_policy"]["require_owner_approval"])
        self.assertIsNone(wt0["pr_merge_policy"]["gh_merge_command"])
        self.assertIn("require_owner_approval", wt0["pr_merge_policy_hint"])

    # --- 6. Idempotent --init-surface-config synchronization + Zero-PII check ---
    def test_init_surface_config_idempotent_dry_run_missing_keys_force_and_zero_pii(self) -> None:
        target_cfg_dir = self.tmp_dir / "user-m2-router-config"

        # 6a. --dry-run plans writes without touching disk (including surfaces/*.md)
        dry = init_surface_config(target_cfg_dir, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])
        self.assertIn("policy.yaml", dry["created"])
        self.assertIn("surfaces/orca.yaml", dry["created"])
        self.assertIn("surfaces/orca-bot-base.md", dry["created"])
        self.assertIn("surfaces/cindy.yaml", dry["created"])
        self.assertIn("surfaces/herdr.yaml", dry["created"])
        self.assertFalse(target_cfg_dir.exists())

        # 6b. First real init creates policy.yaml + surfaces/*.yaml + surfaces/orca-bot-base.md
        first = init_surface_config(target_cfg_dir)
        self.assertTrue(first["ok"])
        self.assertEqual(
            sorted(first["created"]),
            [
                "policy.yaml",
                "surfaces/cindy.yaml",
                "surfaces/herdr.yaml",
                "surfaces/orca-bot-base.md",
                "surfaces/orca.yaml",
            ],
        )
        self.assertEqual(first["skipped_existing"], [])
        self.assertEqual(first["missing_keys"], {})
        self.assertEqual(first["warnings"], [])
        self.assertTrue((target_cfg_dir / "policy.yaml").is_file())
        self.assertTrue((target_cfg_dir / "surfaces" / "orca.yaml").is_file())
        bot_base_path = target_cfg_dir / "surfaces" / "orca-bot-base.md"
        self.assertTrue(bot_base_path.is_file())

        # Verify M2_ROUTER_CONFIG_DIR loads the initialized config directory seamlessly (ignoring .md files)
        with patch.dict(os.environ, {CONFIG_DIR_ENV_VAR: str(target_cfg_dir)}, clear=False):
            loaded = load_surface_config()
            self.assertEqual(loaded["config_mode"], "split_dir")
            self.assertEqual(loaded["config_source"], "env_dir")
            self.assertIn("pr_merge", loaded["policy"])
            self.assertIn("role_enforcement", loaded["policy"])
            self.assertEqual(loaded["warnings"], [])

        # 6c. Existing user-customized policy.yaml and surfaces/orca-bot-base.md are NEVER overwritten without --force;
        #     missing_keys is reported for YAML, and .md is skipped cleanly with zero YAML parse warnings/errors
        custom_policy_path = target_cfg_dir / "policy.yaml"
        custom_policy_text = (
            "schema_version: 2\n"
            "policy:\n"
            "  l0_direct_bypass: false\n"
            "  router_max_lookup_rounds: 4\n"
            'surfaces_dir: "./surfaces"\n'
        )
        custom_policy_path.write_text(custom_policy_text, encoding="utf-8")
        custom_md_text = "# Custom Bot Shell\n- Keep my local override: [not: valid: yaml\n"
        bot_base_path.write_text(custom_md_text, encoding="utf-8")

        second = init_surface_config(target_cfg_dir)
        self.assertTrue(second["ok"])
        self.assertEqual(second["created"], [])
        self.assertEqual(second["overwritten"], [])
        self.assertIn("policy.yaml", second["skipped_existing"])
        self.assertIn("surfaces/orca-bot-base.md", second["skipped_existing"])
        self.assertEqual(custom_policy_path.read_text(encoding="utf-8"), custom_policy_text)
        self.assertEqual(bot_base_path.read_text(encoding="utf-8"), custom_md_text)
        self.assertEqual(second["warnings"], [])
        self.assertNotIn("surfaces/orca-bot-base.md", second["missing_keys"])
        self.assertTrue(second["has_missing_keys"])
        policy_missing = second["missing_keys"].get("policy.yaml", [])
        self.assertIn("policy.pr_merge", policy_missing)
        self.assertIn("policy.role_enforcement", policy_missing)
        self.assertIn("policy.operator_policy_ref", policy_missing)

        # 6d. --force overwrites existing YAML and Markdown files from template
        forced = init_surface_config(target_cfg_dir, force=True)
        self.assertTrue(forced["ok"])
        self.assertTrue(forced["force"])
        self.assertIn("policy.yaml", forced["overwritten"])
        self.assertIn("surfaces/orca-bot-base.md", forced["overwritten"])
        self.assertIn("pr_merge:", custom_policy_path.read_text(encoding="utf-8"))
        self.assertIn("Orca Bot Base Orchestration Contract", bot_base_path.read_text(encoding="utf-8"))

        # 6e. CLI --init-surface-config --dry-run and real write via M2_ROUTER_CONFIG_DIR
        cli_dir = self.tmp_dir / "cli-init-dir"
        cli_dry = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--init-surface-config",
                "--target-dir",
                str(cli_dir),
                "--dry-run",
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_dry.returncode, 0, cli_dry.stderr)
        self.assertTrue(json.loads(cli_dry.stdout)["dry_run"])
        self.assertFalse(cli_dir.exists())

        cli_real = subprocess.run(
            [
                sys.executable,
                str(ROUTER_SCRIPT),
                "--init-surface-config",
                "--target-dir",
                str(cli_dir),
                "--json",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli_real.returncode, 0, cli_real.stderr)
        self.assertTrue((cli_dir / "policy.yaml").is_file())
        self.assertTrue((cli_dir / "surfaces" / "orca-bot-base.md").is_file())

        # 6f. Zero-PII sanity check on template policy.yaml, surfaces/*.yaml, and surfaces/*.md
        sc_scripts = REPO_ROOT / "skills" / "skill-contract" / "scripts"
        if str(sc_scripts) not in sys.path:
            sys.path.insert(0, str(sc_scripts))
        from contract_core import core_common

        example_dir = REPO_ROOT / "skills" / "personal-m2-assistant" / "references" / "surface-config-example"
        template_assets = [
            example_dir / "policy.yaml",
            *sorted((example_dir / "surfaces").glob("*.yaml")),
            *sorted((example_dir / "surfaces").glob("*.md")),
        ]
        self.assertTrue(any(p.name == "orca-bot-base.md" for p in template_assets))
        forbidden_owner_tokens = ("leepepe", "mac mini", "voxpocket", "vitalstride", "全局视角", "tianpli")
        for tmpl_file in template_assets:
            text = tmpl_file.read_text(encoding="utf-8")
            self.assertEqual(core_common.scan_text_for_pii(text, sensitive_terms=[]), [], f"PII leak in {tmpl_file}")
            text_cf = text.casefold()
            self.assertNotIn("microsoft.com", text_cf)
            self.assertNotIn("gmail.com", text_cf)
            for token in forbidden_owner_tokens:
                self.assertNotIn(token, text_cf, f"Owner token '{token}' leaked in {tmpl_file}")


if __name__ == "__main__":
    unittest.main()
