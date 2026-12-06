import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DISPATCH = ROOT / "skills" / "team-lead" / "scripts" / "herdr-dispatch.sh"
PROFILES = ROOT / "skills" / "team-lead" / "references" / "runtime-profiles.yaml"


class GatewayDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.herdr_source = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if os.environ.get("TEST_CAPTURE_ALL"):
    with open(os.environ["TEST_CAPTURE_ALL"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
if args[:2] == ["pane", "split"]:
    print(json.dumps({"result": {"pane": {"pane_id": "p99"}}}))
elif args[:2] == ["workspace", "create"]:
    print(json.dumps({
        "result": {
            "workspace": {"workspace_id": "w77"},
            "root_pane": {"pane_id": "w77:p1"},
        }
    }))
elif args[:2] == ["agent", "start"]:
    with open(os.environ["TEST_CAPTURE"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
    print(json.dumps({"ok": True}))
elif args[:2] == ["agent", "get"]:
    existing_status = os.environ.get("MOCK_EXISTING_TL_STATUS", "")
    if existing_status:
        print(json.dumps({
            "interactive_ready": True,
            "agent_status": existing_status,
            "pane_id": "w55:p1",
            "workspace_id": "w55",
        }))
    elif os.environ.get("MOCK_NO_EXISTING_TL") == "1" and not os.path.exists(os.environ["TEST_CAPTURE"]):
        sys.exit(1)
    else:
        print(json.dumps({"interactive_ready": True, "agent_status": "working"}))
elif args[:2] == ["agent", "prompt"]:
    print(json.dumps({"ok": True}))
"""

    def run_dispatch(
        self, role, kind="copilot", extra=(), agent_args=(), name="goal-tk1-writer-r2",
        online="0", mock_log=True,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            herdr = tmp / "herdr"
            herdr.write_text(self.herdr_source, encoding="utf-8")
            herdr.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{tmp}:{os.environ['PATH']}",
                "HERDR_ENV": "1",
                "HERDR_PANE_ID": "p1",
                "HERDR_MOCK_MAGPIE_ONLINE": online,
                "HERDR_PROMPT_IDLE_GRACE": "0",
                **({"MOCK_HERDR_LOG": str(tmp / "calls")} if mock_log else {}),
                "TEST_CAPTURE": str(tmp / "calls"),
            }
            result = subprocess.run(
                [
                    str(DISPATCH), "--name", name, *(("--kind", kind) if kind else ()), "--cwd", str(tmp),
                    "--prompt", "test", "--role", role, *extra, *(("--", *agent_args) if agent_args else ()),
                ],
                env=env, capture_output=True, text=True,
            )
            result.mock_log = (tmp / "calls").read_text(encoding="utf-8") if (tmp / "calls").exists() else ""
            return result

    def test_gateway_groups_and_cross_vendor_mapping(self):
        text = PROFILES.read_text(encoding="utf-8")
        for group in ("group/steering", "group/reviewing", "group/coding", "group/coding-escalated", "group/designer"):
            self.assertIn(group, text)
        self.assertIn('primary_models: [gemini-4-carbon, gemini-4-neon]', text)
        self.assertIn('fallback_models: {claude: "opus", copilot: "gemini-4-carbon"}', text)
        self.assertIn('fallback_models: {copilot: "gemini-4-neon"}', text)
        self.assertIn("gemini-4-carbon: google", text)
        self.assertIn("mai-code-2: microsoft", text)
        self.assertIn("grok-4.7: xai", text)  # Explicit user model compatibility remains.
        self.assertNotIn('fallback_models: {copilot: "gemini-4-argon", codex: "gpt-6.1-sol", cursor:', text)
        self.assertNotIn('fallback_models: {codex: "gpt-6-astra", copilot: "grok-4.7"}', text)
        self.assertIn("alt_by_excluded_vendor: {google: \"group/reviewing-openai\"", text)

    def test_steering_copilot_online_and_offline_fallback(self):
        online = self.run_dispatch("team_lead", kind="copilot", online="1", name="goal-tl-r1")
        self.assertEqual(online.returncode, 0, online.stderr)
        online_payload = json.loads(online.stdout)
        self.assertEqual(online_payload["logical_group"], "group/steering")
        self.assertEqual(online_payload["resolved_model"], "magpie/group/steering")
        offline = self.run_dispatch("team_lead", kind="copilot", online="0", name="goal-tl-r1")
        self.assertEqual(offline.returncode, 0, offline.stderr)
        offline_payload = json.loads(offline.stdout)
        self.assertEqual(offline_payload["logical_group"], "group/steering")
        self.assertEqual(offline_payload["resolved_model"], "gemini-4-carbon")
        self.assertEqual(offline_payload["gateway_mode"], "direct_fallback")
        self.assertIn('"--reasoning-effort", "high"', offline.mock_log)
        self.assertIn('"--context", "long_context"', offline.mock_log)
        for run in (online, offline):
            self.assertIn('"--allow-all"', run.mock_log)
            self.assertIn('"shell(rm -rf /:*)"', run.mock_log)
            self.assertIn('"shell(herdr server stop:*)"', run.mock_log)

        explicit_group = self.run_dispatch(
            "team_lead", kind="copilot", online="1", name="goal-tl-r1",
            agent_args=("--model", "magpie/group/steering"),
        )
        self.assertEqual(explicit_group.returncode, 0, explicit_group.stderr)
        explicit_payload = json.loads(explicit_group.stdout)
        self.assertEqual(explicit_payload["gateway_mode"], "magpie")
        self.assertEqual(explicit_payload["resolved_model"], "magpie/group/steering")
        self.assertIn('"--model", "magpie/group/steering"', explicit_group.mock_log)

    def test_magpie_probe_retries_transient_failure_and_offline_reviewing_fallback_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            herdr = tmp / "herdr"
            herdr.write_text(self.herdr_source, encoding="utf-8")
            herdr.chmod(0o755)
            curl_counter = tmp / "curl_attempts"
            curl_bin = tmp / "curl"
            curl_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, sys\n"
                "p = pathlib.Path(os.environ['CURL_COUNTER'])\n"
                "n = int(p.read_text()) + 1 if p.exists() else 1\n"
                "p.write_text(str(n))\n"
                "sys.exit(0 if n >= 2 else 28)\n",
                encoding="utf-8",
            )
            curl_bin.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{tmp}:{os.environ['PATH']}",
                "HERDR_ENV": "1",
                "HERDR_PANE_ID": "p1",
                "HERDR_MOCK_MAGPIE_ONLINE": "",
                "HERDR_COPILOT_MAGPIE_BYOK": "1",
                "HERDR_PROMPT_IDLE_GRACE": "0",
                "MOCK_HERDR_LOG": str(tmp / "calls"),
                "TEST_CAPTURE": str(tmp / "calls"),
                "CURL_COUNTER": str(curl_counter),
            }
            retried = subprocess.run(
                [
                    str(DISPATCH), "--name", "goal-tl-r1", "--kind", "copilot",
                    "--cwd", str(tmp), "--prompt", "test", "--role", "team_lead",
                ],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(retried.returncode, 0, retried.stderr)
            retried_payload = json.loads(retried.stdout)
            self.assertEqual(int(curl_counter.read_text(encoding="utf-8")), 2)
            self.assertEqual(retried_payload["gateway_mode"], "magpie")
            self.assertEqual(retried_payload["resolved_model"], "magpie/group/steering")

        reviewer_offline = self.run_dispatch(
            "code_reviewer", kind="copilot", online="0", extra=("--exclude-vendor", "openai"),
        )
        self.assertEqual(reviewer_offline.returncode, 0, reviewer_offline.stderr)
        rev_payload = json.loads(reviewer_offline.stdout)
        self.assertEqual(rev_payload["resolved_model"], "gemini-4-argon")
        self.assertIn('"--reasoning-effort", "high"', reviewer_offline.mock_log)
        self.assertIn('"--context", "long_context"', reviewer_offline.mock_log)

    def test_designer_online_and_offline_fallback(self):
        online = self.run_dispatch("designer", online="1")
        self.assertEqual(online.returncode, 0, online.stderr)
        online_payload = json.loads(online.stdout)
        self.assertEqual(online_payload["logical_group"], "group/designer")
        self.assertEqual(online_payload["resolved_model"], "magpie/group/designer")
        offline = self.run_dispatch("designer", online="0")
        self.assertEqual(offline.returncode, 0, offline.stderr)
        offline_payload = json.loads(offline.stdout)
        self.assertEqual(offline_payload["logical_group"], "group/designer")
        self.assertEqual(offline_payload["resolved_model"], "gemini-4-argon")
        self.assertIn('"--reasoning-effort", "high"', offline.mock_log)
        self.assertIn('"--context", "long_context"', offline.mock_log)

    def test_designer_codex_fallback_and_no_vendor_collision(self):
        result = self.run_dispatch("designer", kind="codex", online="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["logical_group"], "group/designer")
        self.assertEqual(payload["resolved_model"], "gpt-6.1-sol")
        self.assertNotIn("group/coding", result.stdout)

    def assert_reviewer_receipt_permissions(self, args):
        denied = {args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "--deny-tool"}
        self.assertIn("--allow-all", args)
        self.assertTrue({f"shell(git {verb}:*)" for verb in ("commit", "push", "merge", "rebase", "reset", "checkout")} <= denied)
        self.assertIn("shell(rm -rf /:*)", denied)
        self.assertIn("shell(herdr server stop:*)", denied)

    def test_primary_designer_profiles_and_fresh_eyes_routing(self):
        import re
        import shlex

        text = PROFILES.read_text(encoding="utf-8")
        group = text.split("    designer:\n", 1)[1].split("\ntiers:", 1)[0]
        self.assertIn("default_vendor_family: [google, xai]", group)
        self.assertIn("primary_models: [gemini-4-neon, grok-4.7]", group)
        blocks = re.findall(r"\n      designer:\n((?:        - [^\n]+\n)+)", text)
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            self.assertEqual(re.findall(r"model: ([^,]+),", block), ["gemini-4-neon", "grok-4.7"])
            for line in block.splitlines():
                self.assertIn("effort: high, context: long_context", line)
                self.assertIn("--reasoning-effort high --context long_context", line)
        self.assertEqual(text.count("fresh_eyes: {cli: codex, model: gpt-6-astra, vendor: openai"), 1)
        self.assertIn("machine_only: mac-mini", text)
        self.assertIn('fallback_models: {codex: "gpt-6-astra", copilot: "gemini-4-carbon"}', text)
        readonly = re.search(r'readonly_receipt_flags: &(\w+) ("[^\n]+")', text)
        self.assertIsNotNone(readonly)
        self.assert_reviewer_receipt_permissions(shlex.split(json.loads(readonly.group(2))))
        fallback_profiles = [line.split("fallback:", 1)[1] for line in text.splitlines() if "fresh_eyes: {cli: codex" in line]
        for fallback in fallback_profiles:
            self.assertIn("flags: *" + readonly.group(1), fallback)
        self.assertLess(PROFILES.stat().st_size, 34500)
        for role in ("fresh_eyes", "fresh-eyes", "design_reviewer", "designer_cross_reviewer"):
            with self.subTest(role=role):
                result = self.run_dispatch(role, kind=None, online="1", name="goal-design-eyes-r1")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["resolved_kind"], "codex")
                self.assertEqual(payload["logical_group"], "group/design-reviewing")
                self.assertEqual(payload["resolved_model"], "gpt-6-astra")
                self.assertIn('"model_reasoning_effort=\\"high\\""', result.mock_log)
                self.assertIn('"model_context_window=1000000"', result.mock_log)
                self.assertIn('"-s", "read-only"', result.mock_log)
                self.assertEqual(payload["agent_role"], "reviewer")
                self.assertNotIn('model_provider=', result.mock_log)

    def test_fresh_eyes_fallback_stays_cross_vendor_and_rejects_collisions(self):
        for online in ("0", "1"):
            for excluded_vendor, expected_model in (("google", "gpt-6.1-sol"), ("openai", "gemini-4-carbon")):
                with self.subTest(online=online, excluded_vendor=excluded_vendor):
                    result = self.run_dispatch("fresh_eyes", kind="copilot", online=online,
                                               extra=("--exclude-vendor", excluded_vendor),
                                               agent_args=("--allow-tool", "url") if online == "1" else ())
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["resolved_model"], expected_model)
                    self.assert_reviewer_receipt_permissions(json.loads(result.mock_log.splitlines()[0]))
                    self.assertIn('"--reasoning-effort", "high"', result.mock_log)
                    self.assertIn('"--context", "long_context"', result.mock_log)
            native = self.run_dispatch("fresh_eyes", kind="codex", online=online,
                                       agent_args=("--model", "magpie/group/design-reviewing"))
            self.assertEqual(native.returncode, 0, native.stderr)
            self.assertEqual(json.loads(native.stdout)["resolved_model"], "gpt-6-astra")
        result = self.run_dispatch("fresh_eyes", kind="codex", extra=("--exclude-vendor", "openai"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("is excluded", result.stderr)
        self.assertEqual(result.mock_log, "")
        explicit = self.run_dispatch("fresh_eyes", kind="copilot", agent_args=("--model", "grok-4.7"))
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertEqual(json.loads(explicit.stdout)["resolved_model"], "grok-4.7")
        self.assertIn('"--context", "long_context"', explicit.mock_log)
        for kind, extra in (("codex", ()), ("copilot", ("--exclude-vendor", "xai"))):
            rejected = self.run_dispatch("fresh_eyes", kind=kind, extra=extra, agent_args=("--model", "grok-4.7"))
            self.assertEqual(rejected.returncode, 2)
            self.assertEqual(rejected.mock_log, "")
        for model, vendor in (("gpt-6.1-sol", "openai"), ("gemini-4-carbon", "google")):
            accepted = self.run_dispatch("fresh_eyes", kind="copilot", agent_args=("--model", model))
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertEqual(json.loads(accepted.stdout)["resolved_model"], model)
            rejected = self.run_dispatch("fresh_eyes", kind="copilot", extra=("--exclude-vendor", vendor), agent_args=("--model", model))
            self.assertEqual(rejected.returncode, 2)
            self.assertEqual(rejected.mock_log, "")
        for kind, args in (("claude", ()), ("copilot", ("--model", "gemini-4-argon")),
                           ("codex", ("--model", "magpie/group/designer"))):
            result = self.run_dispatch("fresh_eyes", kind=kind, agent_args=args)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.mock_log, "")
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "HERDR_MACHINE_PROFILE": "macbook"}
            macbook_res = subprocess.run(
                [str(DISPATCH), "--name", "goal-eyes-r1", "--cwd", tmp, "--prompt", "test", "--role", "fresh_eyes"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(macbook_res.returncode, 2)
            self.assertIn("mac-mini only", macbook_res.stderr)

    def test_sync_gateway_config_compiles_profiles_to_magpie_copilot_raven_and_falcon(self):
        import importlib.util
        import sqlite3

        spec_mod = importlib.util.spec_from_file_location(
            "jev_client_sync_test", ROOT / "skills" / "team-lead" / "scripts" / "jev_client.py"
        )
        mod = importlib.util.module_from_spec(spec_mod)
        spec_mod.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            magpie_dir = tmp_path / "magpie"
            magpie_dir.mkdir()
            (magpie_dir / "providers.json").write_text(
                json.dumps(
                    {
                        "providers": [
                            {"id": "raven-local", "key": "secret-1", "models": ["gpt-5.6-luna"], "pickedFrom": ["gpt-5.6-luna"]},
                            {"id": "raven-decide", "key": "secret-2", "models": ["microsoft-decision-1"], "pickedFrom": ["microsoft-decision-1"]},
                        ],
                        "groups": [],
                    }
                ),
                encoding="utf-8",
            )
            (magpie_dir / "affinity.json").write_text('{"stale": true}\n', encoding="utf-8")
            cop_file = tmp_path / "copilot-providers.json"
            cop_file.write_text(
                json.dumps(
                    {
                        "models": [
                            {"id": "group/designer", "maxContextWindowTokens": 500000, "provider": "magpie"},
                            {"id": "raven-local/auto", "maxContextWindowTokens": 128000, "provider": "magpie"},
                        ],
                        "providers": [{"name": "magpie", "apiKey": "secret-3"}],
                    }
                ),
                encoding="utf-8",
            )
            raven_db = tmp_path / "raven.db"
            rconn = sqlite3.connect(raven_db)
            with rconn:
                rconn.execute("CREATE TABLE routing_rules (id TEXT PRIMARY KEY, default_chain TEXT)")
                rconn.execute(
                    "INSERT INTO routing_rules VALUES ('builtin:copilot', ?)",
                    (json.dumps([{"upstream_id": "builtin:copilot", "model": "gpt-5.6-sol"}]),),
                )
            rconn.close()
            falcon_db = tmp_path / "falcon.sqlite"
            fconn = sqlite3.connect(falcon_db)
            with fconn:
                fconn.execute("CREATE TABLE upstream_profiles (id TEXT PRIMARY KEY, default_model TEXT)")
                fconn.execute("INSERT INTO upstream_profiles VALUES ('P1', 'microsoft-decision-1')")
            fconn.close()

            check1 = mod.sync_gateway_config(
                magpie_dir=magpie_dir,
                copilot_providers_path=cop_file,
                raven_db=raven_db,
                falcon_db=falcon_db,
                check_only=True,
            )
            self.assertFalse(check1["ok"])
            self.assertFalse(check1["in_sync"])
            self.assertGreaterEqual(len(check1["drift"]), 4)

            applied = mod.sync_gateway_config(
                magpie_dir=magpie_dir,
                copilot_providers_path=cop_file,
                raven_db=raven_db,
                falcon_db=falcon_db,
                check_only=False,
            )
            self.assertTrue(applied["ok"])
            self.assertEqual(set(applied["updated_targets"]), {"magpie", "copilot", "raven", "falcon"})
            self.assertEqual(applied["jevs_default_model"], "gpt-6-luna-decisions")
            self.assertEqual(applied["falcon_default_model"], "microsoft-decision-1-1")
            self.assertEqual(applied["raven_default_chain"][0], "gpt-6-luna")
            self.assertEqual((magpie_dir / "affinity.json").read_text(encoding="utf-8").strip(), "{}")

            # Verify secrets are preserved and idempotent second check passes
            magpie_after = json.loads((magpie_dir / "providers.json").read_text(encoding="utf-8"))
            self.assertEqual(magpie_after["providers"][0]["key"], "secret-1")
            decide = next(p for p in magpie_after["providers"] if p["id"] == "raven-decide")
            self.assertEqual(decide["models"], ["microsoft-decision-1-1", "microsoft-decision-1"])
            steering = next(g for g in magpie_after["groups"] if g["id"] == "steering")
            self.assertEqual(steering["members"], ["raven-local/gemini-4-carbon:high", "raven-local/gemini-4-neon:high"])

            check2 = mod.sync_gateway_config(
                magpie_dir=magpie_dir,
                copilot_providers_path=cop_file,
                raven_db=raven_db,
                falcon_db=falcon_db,
                check_only=True,
            )
            self.assertTrue(check2["ok"])
            self.assertTrue(check2["in_sync"])
            self.assertEqual(check2["drift"], [])

    def test_research_co_defaults_to_raven_local_and_preserves_explicit_cursor(self):
        default = self.run_dispatch("research_co", kind=None, online="0")
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertEqual(json.loads(default.stdout)["resolved_kind"], "codex")
        self.assertEqual(json.loads(default.stdout)["resolved_model"], "gpt-6.1-sol")
        copilot = self.run_dispatch("research_co", kind="copilot", online="0")
        self.assertEqual(copilot.returncode, 0, copilot.stderr)
        self.assertEqual(json.loads(copilot.stdout)["resolved_model"], "gemini-4-argon")
        self.assert_reviewer_receipt_permissions(json.loads(copilot.mock_log.splitlines()[0]))
        explicit = self.run_dispatch("research_co", kind="cursor", online="0", agent_args=("--model", "kimi"))
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertEqual(json.loads(explicit.stdout)["resolved_kind"], "cursor")
        self.assertEqual(json.loads(explicit.stdout)["resolved_model"], "kimi")
        self.assertIn('"--model", "kimi"', explicit.mock_log)

    def test_writer_online_and_offline(self):
        online = self.run_dispatch("writer", online="1")
        self.assertEqual(online.returncode, 0, online.stderr)
        self.assertEqual(json.loads(online.stdout)["resolved_model"], "magpie/group/coding")
        self.assertIn('"--allow-all"', online.mock_log)
        offline = self.run_dispatch("writer", online="0")
        self.assertEqual(offline.returncode, 0, offline.stderr)
        self.assertEqual(json.loads(offline.stdout)["resolved_model"], "gpt-5.6-luna")
        self.assertIn('"--reasoning-effort", "high"', offline.mock_log)
        self.assertIn('"--context", "long_context"', offline.mock_log)
        self.assertIn('"--allow-all"', offline.mock_log)
        self.assertIn('"shell(rm -rf /:*)"', offline.mock_log)
        self.assertIn('"shell(herdr server stop:*)"', offline.mock_log)

    def test_pr_monitor_fallback(self):
        for online in ("0", "1"):
            with self.subTest(online=online):
                result = self.run_dispatch("pr_monitor", online=online)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["resolved_model"], "mai-code-2-flash")
                self.assertIn('"--reasoning-effort", "high"', result.mock_log)
                self.assertNotIn('"--context", "long_context"', result.mock_log)

    def test_reviewer_exclusion(self):
        google = self.run_dispatch("code_reviewer", extra=("--exclude-vendor", "openai"))
        self.assertEqual(json.loads(google.stdout)["logical_group"], "group/reviewing")
        self.assertEqual(json.loads(google.stdout)["resolved_model"], "gemini-4-argon")
        openai = self.run_dispatch("code_reviewer", extra=("--exclude-vendor", "google"))
        self.assertEqual(json.loads(openai.stdout)["logical_group"], "group/reviewing-openai")
        self.assertEqual(json.loads(openai.stdout)["resolved_model"], "gpt-6.1-sol")
        self.assertIn('"--reasoning-effort", "high"', openai.mock_log)
        self.assertIn('"--context", "long_context"', openai.mock_log)

    def test_round_one_escalation_is_rejected(self):
        result = self.run_dispatch("writer_escalated", name="goal-tk1-writer-r1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("strictly reserved", result.stderr)
        result = self.run_dispatch("writer_escalated")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_caller_allow_tool_is_preserved(self):
        result = self.run_dispatch("writer", agent_args=("--allow-tool=url",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--allow-tool=url", result.mock_log)

    def test_add_dir_pairs_are_filtered_as_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            valid = Path(tmp) / "valid"
            valid.mkdir()
            result = self.run_dispatch(
                "writer", agent_args=("--add-dir", str(valid), "--add-dir", str(valid / "missing")),
                mock_log=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(valid), result.mock_log)
            self.assertNotIn(str(valid / "missing"), result.mock_log)

    def test_team_lead_bootstrap_without_herdr_env_and_idempotent_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            herdr = tmp / "herdr"
            herdr.write_text(self.herdr_source, encoding="utf-8")
            herdr.chmod(0o755)
            handoff_goal = tmp / "handoff" / "demo-goal"
            handoff_goal.mkdir(parents=True)
            all_calls = tmp / "all_calls"

            # 1. Fresh team_lead spawn without HERDR_ENV or HERDR_PANE_ID (simulates Grok Bot / Cindy / plain CLI)
            env = {
                **os.environ,
                "PATH": f"{tmp}:{os.environ['PATH']}",
                "HERDR_ENV": "",
                "HERDR_PANE_ID": "",
                "HERDR_MOCK_MAGPIE_ONLINE": "1",
                "HERDR_PROMPT_IDLE_GRACE": "0",
                "MOCK_HERDR_LOG": str(tmp / "calls"),
                "TEST_CAPTURE": str(tmp / "calls"),
                "TEST_CAPTURE_ALL": str(all_calls),
                "MOCK_NO_EXISTING_TL": "1",
            }
            fresh = subprocess.run(
                [
                    str(DISPATCH), "--name", "demo-goal-tl-r1", "--kind", "claude",
                    "--cwd", str(handoff_goal), "--prompt", "Load /team-lead", "--role", "team_lead",
                ],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            payload = json.loads(fresh.stdout)
            self.assertEqual(payload["workspace_id"], "w77")
            self.assertEqual(payload["pane_id"], "w77:p1")
            self.assertEqual(payload["resolved_kind"], "claude")
            self.assertEqual(payload["logical_group"], "group/steering")
            self.assertEqual(payload["resolved_model"], "opus")
            self.assertEqual(payload["gateway_mode"], "claude_direct")
            self.assertIn(
                "goal-supervisor.py watch --handoff-dir ~/Development/handoff/demo --interval 15 --max-wait 600 --json",
                payload["watchdog_cmd"],
            )
            copilot_watch = payload["watchdog_copilot_cli"]
            self.assertEqual(copilot_watch["mode"], "async")
            self.assertTrue(copilot_watch["detach"])
            self.assertEqual(copilot_watch["shellId"], "watch-demo")
            self.assertIn("--max-wait 2400", copilot_watch["command"])
            recorded = [json.loads(line) for line in all_calls.read_text(encoding="utf-8").splitlines()]
            ws_creates = [c for c in recorded if c[:2] == ["workspace", "create"]]
            self.assertEqual(len(ws_creates), 1)
            self.assertIn("--label", ws_creates[0])
            self.assertIn("demo", ws_creates[0])

            # 2. Quota-exhausted / locked Claude skips directly to copilot + Magpie group/steering
            all_calls.write_text("", encoding="utf-8")
            (tmp / "calls").write_text("", encoding="utf-8")
            capped_env = {**env, "HERDR_CLAUDE_QUOTA_STATE": "quota_capped:5 hours=85%>=80%"}
            skipped = subprocess.run(
                [
                    str(DISPATCH), "--name", "demo-goal-tl-r1", "--kind", "claude",
                    "--cwd", str(handoff_goal), "--prompt", "Load /team-lead", "--role", "team_lead",
                    "--", "--model", "opus", "--allowedTools", "Bash", "Read", "Write",
                ],
                env=capped_env, capture_output=True, text=True,
            )
            self.assertEqual(skipped.returncode, 0, skipped.stderr)
            skipped_payload = json.loads(skipped.stdout)
            self.assertEqual(skipped_payload["resolved_kind"], "copilot")
            self.assertTrue(skipped_payload["skipped_claude"])
            self.assertEqual(skipped_payload["skipped_claude_reason"], "quota_capped:5 hours=85%>=80%")
            self.assertEqual(skipped_payload["logical_group"], "group/steering")
            self.assertEqual(skipped_payload["resolved_model"], "magpie/group/steering")
            self.assertEqual(skipped_payload["gateway_mode"], "magpie")
            start_calls = (tmp / "calls").read_text(encoding="utf-8")
            self.assertIn('"--kind", "copilot"', start_calls)
            self.assertNotIn("--allowedTools", start_calls)
            self.assertIn("magpie/group/steering", start_calls)

            # 3. Idempotent reuse when <goal>-goal-tl-r1 is already idle
            all_calls.write_text("", encoding="utf-8")
            reuse_env = {**env, "MOCK_EXISTING_TL_STATUS": "idle"}
            reused = subprocess.run(
                [
                    str(DISPATCH), "--name", "demo-goal-tl-r1", "--kind", "claude",
                    "--cwd", str(handoff_goal), "--prompt", "Wake up for hot append", "--role", "team_lead",
                ],
                env=reuse_env, capture_output=True, text=True,
            )
            self.assertEqual(reused.returncode, 0, reused.stderr)
            reused_payload = json.loads(reused.stdout)
            self.assertTrue(reused_payload["reused_existing"])
            self.assertEqual(reused_payload["workspace_id"], "w55")
            self.assertEqual(reused_payload["pane_id"], "w55:p1")
            self.assertIn(
                "goal-supervisor.py watch --handoff-dir ~/Development/handoff/demo --interval 15 --max-wait 600 --json",
                reused_payload["watchdog_cmd"],
            )
            reused_watch = reused_payload["watchdog_copilot_cli"]
            self.assertEqual(reused_watch["mode"], "async")
            self.assertTrue(reused_watch["detach"])
            self.assertEqual(reused_watch["shellId"], "watch-demo")
            self.assertIn("--max-wait 2400", reused_watch["command"])
            reuse_calls = [json.loads(line) for line in all_calls.read_text(encoding="utf-8").splitlines()]
            self.assertFalse(any(c[:2] == ["workspace", "create"] for c in reuse_calls))
            self.assertFalse(any(c[:2] == ["agent", "start"] for c in reuse_calls))
            self.assertTrue(any(c[:2] == ["agent", "prompt"] for c in reuse_calls))


if __name__ == "__main__":
    unittest.main()
