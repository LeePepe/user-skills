from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
ROUTER_PATH = ROOT / "skills/personal-m2-assistant/scripts/m2-router.py"


def load_router():
    spec = importlib.util.spec_from_file_location("personal_m2_router_param_trap", ROUTER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class M2RouterParamTrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = load_router()

    def test_rich_instruction_survives_plan_and_stdout_apply(self):
        instruction = (
            "Update skills/my-designer/SKILL.md, preserve the native preview boundary, "
            "and validate acceptance item 1 before reporting the result."
        )
        plan = self.router.build_plan(
            "fix it",
            [],
            targets_json={"targets": [{"topic": "my-designer", "instruction": instruction}]},
            transport="stdout",
        )
        self.assertEqual(plan["targets"][0]["sub_prompt"], instruction)
        with tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
            result = self.router.apply_plan(
                plan, approve=True, transport="stdout",
                state_file=Path(temp_dir) / "state.json",
                apply_receipt_file=Path(temp_dir) / "receipt.json",
            )
            self.assertTrue((Path(temp_dir) / "state.json").is_file())
            self.assertTrue((Path(temp_dir) / "receipt.json").is_file())
        self.assertEqual(
            result["receipts"][0]["prompt"],
            f"{instruction}\n\n<!-- herdr-origin:v1 kind=human_routed sender=m3 topic=skills-design -->",
        )

    def test_short_sub_prompt_and_rich_instruction_are_merged(self):
        instruction = "Inspect skills/personal-m2-assistant/scripts/m2_router_core/plan_builder.py and update acceptance item 1."
        plan = self.router.build_plan(
            "fix it",
            [],
            targets_json={"targets": [{
                "topic": "my-designer",
                "sub_prompt": "Update the route",
                "instruction": instruction,
            }]},
            transport="stdout",
        )
        prompt = plan["targets"][0]["sub_prompt"]
        self.assertIn("Update the route", prompt)
        self.assertIn(instruction, prompt)
        self.assertEqual(prompt.count(instruction), 1)

    def test_short_contextless_prompt_warns_and_strict_mode_rejects(self):
        plan = self.router.build_plan(
            "fix it",
            [],
            targets_json={"targets": [{"topic": "my-designer", "sub_prompt": "fix it"}]},
            transport="stdout",
        )
        self.assertEqual(plan["targets"][0]["prompt_completeness_warning"]["reason"], "under_specified_sub_prompt")
        self.assertTrue(plan["prompt_warnings"])
        self.assertIn("## ⚠️ Handoff Context Completeness Warnings", plan["preview_markdown"])
        with self.assertRaisesRegex(self.router.RouterError, "strict prompt completeness guard"):
            self.router.build_plan(
                "fix it",
                [],
                targets_json={"targets": [{"topic": "my-designer", "sub_prompt": "fix it"}]},
                transport="stdout",
                strict_prompts=True,
            )

    def test_phase0_discussion_is_exempt_from_prompt_warning(self):
        plan = self.router.build_plan(
            "先聊聊有哪些方案，不改代码",
            [],
            targets_json={"targets": [{"topic": "my-designer", "sub_prompt": "先聊聊有哪些方案，不改代码"}]},
            transport="stdout",
            strict_prompts=True,
        )
        self.assertTrue(plan["phase0_discussion_only"])
        self.assertEqual(plan["prompt_warnings"], [])

    def test_domain_aliases_map_to_authoritative_topics(self):
        cases = [
            ("domain_key", "my-designer", "skills-design", "skills-design", "user-skills"),
            ("space_name", "my-designer", "skills-design", "skills-design", "user-skills"),
            ("topic", "China bugs 修复", "sapphire-china-bugs", "China bugs 修复", "bing-growth-sapphire-app"),
            ("domain_key", "agent-retro", "skills-retro-story", "skills-retro-story", "user-skills"),
        ]
        for field, value, topic_id, space, target_repo in cases:
            with self.subTest(field=field, value=value):
                plan = self.router.build_plan(
                    "route work",
                    [],
                    targets_json={"targets": [{field: value, "instruction": "Inspect skills/agent-retro/SKILL.md and report acceptance item 1."}]},
                    transport="stdout",
                )
                target = plan["targets"][0]
                self.assertEqual(target["topic_id"], topic_id)
                self.assertEqual(target["space"], space)
                self.assertEqual(target["target_repo"], target_repo)
                self.assertEqual(target["domain_status"], "MAPPED_DOMAIN")


    def test_stdout_defaults_never_persist_or_sync(self):
        plan = self.router.build_plan(
            "Inspect skills/team-lead/SKILL.md and report acceptance item 1.", [],
            targets_json={"targets": [{"topic": "my-designer"}]}, transport="stdout",
        )
        for transport, with_plan_file in (("stdout", False), ("stdout", True), ("auto", False)):
            with self.subTest(transport=transport, with_plan_file=with_plan_file), tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
                with mock.patch.object(Path, "write_text", side_effect=AssertionError("unexpected write")), \
                     mock.patch.object(Path, "mkdir", side_effect=AssertionError("unexpected mkdir")), \
                     mock.patch.object(self.router, "_load_cross_device_cache") as load_cache, \
                     mock.patch.object(self.router, "_save_cross_device_cache") as save_cache, \
                     mock.patch.object(self.router, "sync_cross_device_hub") as sync_hub:
                    result = self.router.apply_plan(
                        plan, approve=True, transport=transport, sync_linear=True,
                        plan_file=Path(temp_dir) / "plan.json" if with_plan_file else None,
                    )
                    self.assertIsNone(result["supervision_state_path"])
                    self.assertIsNone(result["apply_receipt_path"])
                    self.assertIsNone(result["watchdog_cmd"])
                    self.assertEqual(result["watchdog_tasks"], [])
                    load_cache.assert_not_called()
                    save_cache.assert_not_called()
                    sync_hub.assert_not_called()
                self.assertEqual(list(Path(temp_dir).iterdir()), [])

    def test_rollup_removes_stdout_ghosts_but_preserves_remote_transports(self):
        slots = [
            {"slot_id": name, "transport": name, "status": "running", "target_repo": "test"}
            for name in ("stdout", "dsh", "cindy")
        ]
        board = self.router._compute_board_rollup({"slots": slots})
        self.assertEqual({slot["slot_id"] for slot in board["slots"]}, {"dsh", "cindy"})


class DispatchTrustIsolationTests(unittest.TestCase):
    def test_embedded_trust_registration_filters_ephemeral_and_preserves_config(self):
        script = (ROOT / "skills/team-lead/scripts/herdr-dispatch.sh").read_text()
        marker = "import json, os, pathlib, re, stat, sys, tempfile\n"
        code = marker + script.split(marker, 1)[1].split("\nPY\n", 1)[0]
        for kind in ("codex", "copilot"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
                home = Path(temp_dir)
                folder = home / f".{kind}"
                folder.mkdir()
                stable = home / "permanent"
                stable.mkdir()
                scratch = home / "validation-scratch"
                scratch.mkdir()
                alias = home / "scratch-alias"
                alias.symlink_to(scratch, target_is_directory=True)
                stale = ["/private/var/folders/old/test", "/var/folders/old/test", "/tmp/tmpfixture", "/private/tmp/tmpfixture", "/tmp/gone-wave23d-fixture", str(scratch)]
                preserved = 'notify = ["notify-helper"]\n[mcp_servers.fixture]\ntoken = "fixture-only"\n'
                if kind == "codex":
                    path = folder / "config.toml"
                    original = 'notify = ["notify-helper"]\n' + "".join(
                        f'[projects.{json.dumps(item)}]\ntrust_level = "trusted"\n' for item in stale
                    ) + '[mcp_servers.fixture]\ntoken = "fixture-only"\n'
                else:
                    path = folder / "config.json"
                    original = "// preserved comment\n" + json.dumps({"trustedFolders": stale, "trusted_folders": [str(alias)], "token": "fixture-only"})
                path.write_text(original)
                path.chmod(0o600)
                temp_handoff_goal = Path("/tmp/tmpfixture-handoff/handoff/ephemeral-goal")
                subprocess.run(
                    [os.sys.executable, "-c", code, kind, str(temp_handoff_goal), str(stable), "", "", "", ""],
                    env={**os.environ, "HOME": str(home), "HERDR_EXTRA_ADD_DIRS": str(alias)},
                    check=True, capture_output=True, text=True,
                )
                text = path.read_text()
                for item in stale + [str(alias), str(temp_handoff_goal), str(temp_handoff_goal.parent)]:
                    self.assertNotIn(item, text)
                self.assertIn(str(stable), text)
                self.assertIn('"fixture-only"', text)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                if kind == "codex":
                    self.assertTrue(text.startswith('notify = ["notify-helper"]\n'))
                    self.assertIn(preserved.split("\n", 1)[1], text)
                    self.assertEqual((folder / "config.toml.bak-wave23d").read_text(), original)
                else:
                    self.assertTrue(text.startswith("// preserved comment\n"))
                self.assertEqual(sorted(p.name for p in folder.iterdir()),
                                 ["config.toml", "config.toml.bak-wave23d"] if kind == "codex" else ["config.json"])

    def test_atomic_trust_write_failure_preserves_original_and_removes_scratch(self):
        script = (ROOT / "skills/team-lead/scripts/herdr-dispatch.sh").read_text()
        marker = "import json, os, pathlib, re, stat, sys, tempfile\n"
        code = marker + script.split(marker, 1)[1].split("\nPY\n", 1)[0]
        nodes = [node for node in ast.parse(code).body
                 if isinstance(node, ast.Import) or isinstance(node, ast.FunctionDef) and node.name == "atomic_write"]
        namespace = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<trust-write-test>", "exec"), namespace)
        with tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
            path = Path(temp_dir) / "config.toml"
            path.write_text('notify = ["original"]\n')
            with mock.patch.object(os, "replace", side_effect=OSError("fixture replace failure")):
                with self.assertRaises(OSError):
                    namespace["atomic_write"](path, 'notify = ["changed"]\n')
            self.assertEqual(path.read_text(), 'notify = ["original"]\n')
            self.assertEqual(list(Path(temp_dir).iterdir()), [path])


class SteeringDeliveryStatusTests(unittest.TestCase):
    def test_steer_reports_saved_only_success_and_failure_without_effects_replay(self):
        queue_path = ROOT / "skills/team-lead/scripts/goal-queue.py"
        spec = importlib.util.spec_from_file_location("goal_queue_t1", queue_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for requested, outcome, status in (
            (False, None, "not_delivered"),
            (True, subprocess.CompletedProcess([], 0), "delivered"),
            (True, subprocess.CompletedProcess([], 1), "failed"),
            (True, FileNotFoundError("herdr"), "failed"),
            (True, subprocess.TimeoutExpired("herdr", 10), "failed"),
            (True, None, "no_owner"),
        ):
            with self.subTest(status=status, outcome=outcome), tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
                handoff = Path(temp_dir)
                (handoff / "spec.md").write_text("Fixture mandate\n")
                (handoff / "queue.json").write_text(json.dumps({
                    "schema_version": 1,
                    "tasks": [{"task_id": "T1", "title": "fixture", "status": "in_progress", "owner": "fixture-writer", "paths": ["src/a"]}],
                }))
                if status == "no_owner":
                    data = json.loads((handoff / "queue.json").read_text())
                    data["tasks"][0]["owner"] = "—"
                    (handoff / "queue.json").write_text(json.dumps(data))
                args = argparse.Namespace(handoff_dir=handoff, task_id="T1", trigger_id="fresh-trigger", paths="", action="auto", message="new steering", deliver_herdr=requested)
                with mock.patch.object(module.subprocess, "run", side_effect=outcome if isinstance(outcome, Exception) else None,
                                       return_value=outcome) as deliver, \
                     mock.patch.dict(os.environ, {"GTT_LINEAR_SYNC": "0"}), \
                     mock.patch("sys.stderr"):
                    result = module.cmd_steer(args)
                self.assertEqual(result["delivery_status"], status)
                self.assertEqual(result["delivered_herdr"], status == "delivered")
                if requested and status != "no_owner":
                    deliver.assert_called_once()
                    self.assertIn("fresh-trigger", deliver.call_args.args[0][-1])
                else:
                    deliver.assert_not_called()
                    self.assertIn("delivery_warning", result)
                if status == "not_delivered":
                    self.assertIn("no automatic effects consumer", result["delivery_warning"])
                if status != "delivered":
                    self.assertIn("delivery_warning", result)


if __name__ == "__main__":
    unittest.main()
