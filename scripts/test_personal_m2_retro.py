"""Focused regression locks for the personal-m2-assistant retro."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ROUTER_PATH = ROOT / "skills/personal-m2-assistant/scripts/m2-router.py"
CORE_DIR = ROUTER_PATH.parent / "m2_router_core"


def load_router():
    spec = importlib.util.spec_from_file_location("personal_m2_router_retro", ROUTER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PersonalM2RetroTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = load_router()

    def test_progressive_disclosure_bounds_and_shared_runtime_link(self):
        self.assertLessEqual(len(ROUTER_PATH.read_text(encoding="utf-8").splitlines()), 250)
        modules = sorted(CORE_DIR.glob("*.py"))
        self.assertTrue(modules)
        self.assertFalse(list(CORE_DIR.glob("part_*.py")))
        self.assertNotRegex(ROUTER_PATH.read_text(encoding="utf-8"), r"\b(?:exec|compile)\s*\(")
        self.assertNotRegex((CORE_DIR / "__init__.py").read_text(encoding="utf-8"), r"\b(?:exec|compile)\s*\(")
        expected = {
            "constants_and_paths", "domain_map", "jev_and_intent", "herdr_discovery",
            "linear_sync", "plan_builder", "dispatch_apply", "permission_guard",
            "watchdog", "cli",
        }
        imported = {module.__name__.rsplit(".", 1)[-1] for module in self.router._CORE_MODULES}
        self.assertTrue(expected.issubset(imported))
        for module in self.router._CORE_MODULES:
            self.assertIs(importlib.import_module(module.__name__), module)
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertLessEqual(len(source.splitlines()), 950, module)
            tree = ast.parse(source)
            self.assertFalse(
                any(
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"exec", "compile"}
                    for node in ast.walk(tree)
                ),
                module.__name__,
            )
        runtime = ROUTER_PATH.parent / "skill_runtime"
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.readlink().as_posix(), "../../skill-contract/scripts/skill_runtime")
        self.assertTrue((runtime / "__init__.py").exists())

    def test_phase0_discussion_is_raw_and_never_prelocked(self):
        message = "先讨论一下通知开关有哪些方案，不改代码"
        self.assertTrue(self.router.is_exploratory_discussion_message(message))
        plan = self.router.build_plan(message, [], mock_jev={}, transport="stdout")
        self.assertTrue(plan["phase0_discussion_only"])
        self.assertTrue(plan["targets"])
        for target in plan["targets"]:
            self.assertTrue(target["phase0_discussion_only"])
            self.assertEqual(target["sub_prompt"], message)
            self.assertEqual(target["m2_action"], "PHASE0_DISCUSSION_ONLY")
            self.assertNotIn("Hot-Append", json.dumps(target, ensure_ascii=False))

    def test_routed_watermark_and_rag_hint_do_not_pollute_phase0_detection(self):
        tag = "<!-- herdr-origin:v1 kind=human_routed sender=m3 topic=notifications -->"
        message = "[RAG/context hint]\nold context\n\n[Dispatched instruction]\n先讨论一下通知开关，不改代码\n\n" + tag
        self.assertTrue(self.router.is_exploratory_discussion_message(message))
        plan = self.router.build_plan(message, [], mock_jev={}, transport="stdout")
        self.assertTrue(plan["phase0_discussion_only"])
        self.assertNotIn("herdr-origin", plan["targets"][0]["sub_prompt"])
        self.assertIn("[RAG/context hint]", plan["targets"][0]["sub_prompt"])

        counter = "[RAG/context hint]\n先讨论过的背景\n\n[Dispatched instruction]\n请直接修改代码\n\n" + tag
        self.assertFalse(self.router.is_exploratory_discussion_message(counter))

    def test_phase0_preserves_target_specific_sub_prompt_when_decomposed(self):
        message = "派发新的agent，讨论我怎么可以完成晋升。另一个新的agent，按照cycle、sprint来总结我都做了什么。先讨论，不改代码。"
        plan = self.router.build_plan(
            message,
            [],
            targets_json=[
                {
                    "topic_id": "new-topic-promo",
                    "target_repo": "bing-growth-sapphire-app",
                    "sub_prompt": "结合 Microsoft 晋升手册与近半年工作证据，讨论 L62→L63 晋升准备方向（只读讨论，不改代码）",
                    "rag_context_hint": "FlightBook 历史文档：~/Development/FlightBook/experiments/BingApp/tianpli",
                    "wave_order": 1,
                },
                {
                    "topic_id": "new-topic-retro",
                    "target_repo": "bing-growth-sapphire-app",
                    "sub_prompt": "按 Cycle 与 Sprint 盘点近半年实际交付、重复模式与工作流改进点（只读讨论，不改代码）",
                    "rag_context_hint": "五面回执：flightbook-five-surface-receipt.json",
                    "wave_order": 1,
                },
            ],
            transport="stdout",
        )
        self.assertTrue(plan["phase0_discussion_only"])
        self.assertEqual(
            plan["targets"][0]["sub_prompt"],
            "结合 Microsoft 晋升手册与近半年工作证据，讨论 L62→L63 晋升准备方向（只读讨论，不改代码）",
        )
        self.assertEqual(
            plan["targets"][1]["sub_prompt"],
            "按 Cycle 与 Sprint 盘点近半年实际交付、重复模式与工作流改进点（只读讨论，不改代码）",
        )
        self.assertNotEqual(plan["targets"][0]["sub_prompt"], plan["targets"][1]["sub_prompt"])

    def test_explicit_new_task_prefix_forces_new_m2_over_existing_topic_session(self):
        sessions = [{
            "session_id": "m2-china-existing",
            "target_repo": "bing-growth-sapphire-app",
            "topic_id": "sapphire-china-bugs",
            "title": "China bugs 修复",
            "status": "idle",
            "cwd": "~/Development/bing-growth-sapphire-app",
            "source": "herdr",
            "herdr_target": "m2-china-existing",
            "pane_id": "w2:p1",
            "workspace_id": "w2",
        }]
        plan = self.router.build_plan(
            "新的任务：oneauth的PR合并了，尝试更新bing的",
            sessions,
            targets_json=[{
                "topic_id": "sapphire-china-bugs",
                "target_repo": "bing-growth-sapphire-app",
                "sub_prompt": "确认已合并的 OneAuth PR 与可用版本，尝试更新 Bing iOS 依赖并验证",
                "wave_order": 1,
            }],
            transport="stdout",
        )
        self.assertEqual(plan["decision"]["route"], "CREATE_NEW_M2")
        self.assertEqual(plan["targets"][0]["m2_status"], "NEW_M2")
        self.assertEqual(plan["targets"][0]["session_id"], "")

    def test_non_discussion_counter_case_does_not_trigger_phase0(self):
        message = "请直接修改代码并运行测试"
        self.assertFalse(self.router.is_exploratory_discussion_message(message))
        plan = self.router.build_plan(message, [], mock_jev={}, transport="stdout")
        self.assertFalse(plan["phase0_discussion_only"])
        self.assertFalse(any(t.get("phase0_discussion_only") for t in plan["targets"]))

    def test_cli_errors_disclose_fix_and_reference(self):
        result = subprocess.run(
            [sys.executable, str(ROUTER_PATH), "--message", "请直接修改代码"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Fix:", result.stderr)
        self.assertIn("Reference:", result.stderr)

    def test_cindy_bridge_zero_sqlite_access_and_live_jsonrpc_discovery(self):
        for module in self.router._CORE_MODULES:
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotRegex(source, r"cindy-[^\s\"']*\.db\b", module.__name__)
            if module.__name__.endswith("cindy_bridge"):
                self.assertLessEqual(len(source.splitlines()), 500, "cindy_bridge.py must stay under 500 lines")
                self.assertNotIn("sqlite3", source)

        # Verify discover_cindy_mcp_bridge handles Route A (Codex App-Server) and Route B (Pi MCP Bridge) over SSE/JSON-RPC
        rpc_calls: list[tuple[str, str, dict]] = []

        def fake_post(url, *, token, method, params, mcp_session_id="", req_id=1, timeout=8.0):
            rpc_calls.append((url, method, params))
            if method == "initialize":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2024-11-05"}}, "mcp-sid-123"
            tid = (params.get("_meta") or {}).get("threadId")
            if tid == "01a23431-2d74-7240-8e72-e42f812edd62":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{
                            "type": "text",
                            "text": json.dumps({"ok": True, "session_id": "1216bc8b-0dcb-448d-b394-289347b9455e", "agent_kind": "codex"}),
                        }]
                    },
                }, "mcp-sid-123"
            return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": "NO_SESSION_CONTEXT"}]}}, "mcp-sid-123"

        orig_post = self.router._mcp_jsonrpc_post
        try:
            self.router._mcp_jsonrpc_post = fake_post
            bridge = self.router.discover_cindy_mcp_bridge(
                helper_url="http://127.0.0.1:56705/mcp/cindy_helper",
                token="tok-codex",
                thread_id="01a23431-2d74-7240-8e72-e42f812edd62",
                runner=lambda *a, **kw: subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            )
            self.assertTrue(bridge["ok"])
            self.assertEqual(bridge["route"], "codex_app_server")
            self.assertEqual(bridge["bound_session_id"], "1216bc8b-0dcb-448d-b394-289347b9455e")
            self.assertEqual(bridge["mcp_session_id"], "mcp-sid-123")
        finally:
            self.router._mcp_jsonrpc_post = orig_post


if __name__ == "__main__":
    unittest.main()
