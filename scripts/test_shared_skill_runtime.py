from __future__ import annotations

import contextlib
import importlib.util
from io import StringIO
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/skill-contract/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from skill_runtime.cli_contract import (
    HERDR_ORIGIN_KINDS,
    HERDR_ORIGIN_ROLES,
    HERDR_ORIGIN_SCHEMA,
    HERDR_SESSION_ENV_VARS,
    SelfDisclosingArgumentParser,
    append_herdr_origin_tag,
    compact_json_dumps,
    extract_dispatched_instruction,
    format_herdr_origin_tag,
    is_valid_skill_slug,
    normalize_herdr_agent_role,
    parse_herdr_origin_tag,
    redact_payload,
    redact_text,
    split_routed_prompt_sections,
    strip_herdr_origin_comments,
)
from skill_runtime.copilot_trace import read_copilot_sessions
from skill_runtime.fs_guard import atomic_write_json, get_cached, is_safe_local_dir, is_safe_local_file, put_cached, safe_read_text
from skill_runtime.git_version import resolve_skill_version, verify_commit_exists
import skill_contract


class SharedSkillRuntimeTests(unittest.TestCase):
    def test_vendor_repos_env_precedence_and_portable_format(self) -> None:
        from skill_runtime import format_logical_vendor_repos_root, resolve_vendor_repos_root

        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            primary = home / "custom/repos"
            env = {"VENDOR_REPOS_DIR": str(primary), "EXT_REPOS_ROOT": "/secondary/repos"}
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env=env), primary)
            self.assertEqual(format_logical_vendor_repos_root(home_dir=home, env=env), "~/custom/repos")
            env["VENDOR_REPOS_DIR"] = "  "
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env=env), Path("/secondary/repos"))
            self.assertEqual(format_logical_vendor_repos_root(home_dir=home, env=env), "/secondary/repos")
            env["EXT_REPOS_ROOT"] = "~/custom/repos"
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env=env), Path.home() / "custom/repos")

    def test_vendor_repos_manifest_logical_ssd_and_legacy_precedence(self) -> None:
        from skill_runtime import resolve_vendor_repos_root

        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            logical = home / "Development/vendor-cache/collected-tools-repos"
            manifest = home / ".agents/vault/tools/repos-manifest.json"
            manifest.parent.mkdir(parents=True)
            cached = home / "manifest-repos"
            ssd = home / "external/collected-tools-repos"
            legacy = home / "Development/Personal/collected-tools/repos"
            for path in (cached, ssd, legacy):
                path.mkdir(parents=True)
            manifest.write_text(json.dumps({"vendor_cache_root": str(cached)}))
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), cached)
            logical.parent.mkdir(parents=True)
            logical.symlink_to(ssd, target_is_directory=True)
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), logical)
            logical.unlink()
            for data in ({"vendor_cache_root": str(home / "missing")}, {"vendor_cache_root": 42}, [], None):
                with self.subTest(data=data):
                    manifest.write_text(json.dumps(data))
                    self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), ssd)
            manifest.write_text("{invalid")
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), ssd)
            ssd.rmdir()
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), legacy)
            legacy.rmdir()
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}, ssd_root=ssd), logical)

    def test_vendor_repos_fresh_mbp_never_defaults_to_unmounted_ssd(self) -> None:
        from skill_runtime import format_logical_vendor_repos_root, resolve_vendor_repos_root

        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            logical = home / "Development/vendor-cache/collected-tools-repos"
            self.assertEqual(resolve_vendor_repos_root(home_dir=home, env={}), logical)
            self.assertEqual(format_logical_vendor_repos_root(home_dir=home, env={}), "~/Development/vendor-cache/collected-tools-repos")
            original_is_dir = Path.is_dir
            def without_ssd(path):
                return False if str(path).startswith("/Volumes/SSD") else original_is_dir(path)
            with mock.patch("skill_runtime.fs_guard.Path.home", return_value=home), mock.patch.object(Path, "is_dir", without_ssd):
                self.assertEqual(resolve_vendor_repos_root(env={}), logical)

    def test_bootstrap_mounts_vendor_cache_without_replacing_existing_paths(self) -> None:
        spec = importlib.util.spec_from_file_location("vendor_bootstrap", ROOT / "skills/agent-bootstrap/scripts/bootstrap_hub.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            dev = home / "custom-dev"
            ssd = home / "external/vendor-cache"
            (ssd / "collected-tools-repos").mkdir(parents=True)
            skills_root = home / "user-skills"
            skill = skills_root / "skills/example"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Example\n")
            vault = home / "vault"
            vault.mkdir()
            kwargs = dict(home_dir=home, dev_dir=dev, user_skills_root=skills_root, personal_vault_root=vault, sync_clients=False)
            def host_path(value):
                return ssd if str(value) == "/Volumes/SSD/Development/vendor-cache" else Path(value)
            with mock.patch.object(bootstrap, "Path", side_effect=host_path) as paths:
                bootstrap.mount_hub(**kwargs)
                self.assertFalse((dev / "vendor-cache").is_symlink())
                self.assertNotIn(mock.call("/Volumes/SSD/Development/vendor-cache"), paths.call_args_list)
                canonical_dev = home / "Development"
                bootstrap.mount_hub(**{**kwargs, "dev_dir": canonical_dev})
                self.assertEqual((canonical_dev / "vendor-cache").readlink(), ssd)
            for _ in range(2):
                result = bootstrap.mount_hub(**kwargs, ssd_vendor_cache=ssd)
                self.assertTrue(result["ok"])
                self.assertTrue(result["vendor_cache_ready"])
                self.assertEqual((dev / "vendor-cache").readlink(), ssd)
                self.assertEqual((home / ".agents/skills/example").readlink(), skill)
            (dev / "vendor-cache").unlink()
            (dev / "vendor-cache").mkdir()
            bootstrap.mount_hub(**kwargs, ssd_vendor_cache=ssd)
            self.assertFalse((dev / "vendor-cache").is_symlink())
            (dev / "vendor-cache").rmdir()
            missing = home / "missing"
            (dev / "vendor-cache").symlink_to(missing)
            bootstrap.mount_hub(**kwargs, ssd_vendor_cache=ssd)
            self.assertEqual((dev / "vendor-cache").readlink(), missing)

    def test_bootstrap_preserves_external_skill_directories_and_client_symlinks(self) -> None:
        spec = importlib.util.spec_from_file_location("external_bootstrap", ROOT / "skills/agent-bootstrap/scripts/bootstrap_hub.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            dev = home / "dev"
            skills_root = home / "user-skills"
            canonical = skills_root / "skills/example"
            canonical.mkdir(parents=True)
            (canonical / "SKILL.md").write_text("# Example\n", encoding="utf-8")
            vault = home / "vault"
            vault.mkdir()
            agents_skills = home / ".agents/skills"
            for name in ("grilling", "grill-me"):
                external = agents_skills / name
                external.mkdir(parents=True)
                (external / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
            claude_skills = home / ".claude/skills"
            claude_skills.mkdir(parents=True)
            for name in ("grilling", "grill-me"):
                (claude_skills / name).symlink_to(agents_skills / name, target_is_directory=True)

            result = bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=skills_root,
                personal_vault_root=vault,
            )

            verified = bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=skills_root,
                personal_vault_root=vault,
                require_mounted=True,
            )
            self.assertTrue(result["ok"], result["issues"])
            self.assertTrue(verified["ok"], verified["issues"])
            self.assertEqual(verified["external_skills"], ["grill-me", "grilling"])
            self.assertEqual(verified["external_skills_count"], 2)
            self.assertEqual(verified["non_canonical_skill_links"], [])
            for name in ("grilling", "grill-me"):
                self.assertTrue((agents_skills / name / "SKILL.md").is_file())
                self.assertTrue((claude_skills / name).is_symlink())
                self.assertEqual((claude_skills / name).resolve(), (agents_skills / name).resolve())

    def test_bootstrap_reports_then_cleans_broken_retired_skill_links(self) -> None:
        spec = importlib.util.spec_from_file_location("broken_bootstrap", ROOT / "skills/agent-bootstrap/scripts/bootstrap_hub.py")
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        with tempfile.TemporaryDirectory(dir=ROOT) as raw:
            home = Path(raw)
            dev = home / "dev"
            skills_root = home / "user-skills"
            canonical = skills_root / "skills/example"
            canonical.mkdir(parents=True)
            (canonical / "SKILL.md").write_text("# Example\n", encoding="utf-8")
            vault = home / "vault"
            vault.mkdir()
            agents_skills = home / ".agents/skills"
            agents_skills.mkdir(parents=True)
            for name in ("grilling", "grill-me"):
                (agents_skills / name).symlink_to(skills_root / "skills" / name, target_is_directory=True)

            before = bootstrap.verify_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=skills_root,
                personal_vault_root=vault,
                require_mounted=True,
            )
            self.assertFalse(before["ok"])
            self.assertEqual(before["broken_skill_links"], ["grill-me", "grilling"])

            after = bootstrap.mount_hub(
                home_dir=home,
                dev_dir=dev,
                user_skills_root=skills_root,
                personal_vault_root=vault,
                sync_clients=False,
            )
            self.assertTrue(after["ok"], after["issues"])
            self.assertEqual(after["broken_skill_links"], [])
            self.assertFalse((agents_skills / "grilling").is_symlink())
            self.assertFalse((agents_skills / "grill-me").is_symlink())

    def test_herdr_origin_contract_helpers_positive_and_counter_cases(self) -> None:
        self.assertEqual(HERDR_ORIGIN_SCHEMA, "herdr-origin:v1")
        self.assertEqual(HERDR_ORIGIN_KINDS, ("agent_dispatch", "human_routed"))
        self.assertIn("writer", HERDR_ORIGIN_ROLES)
        self.assertEqual(HERDR_SESSION_ENV_VARS, ("HERDR_SPAWN_ORIGIN", "HERDR_AGENT_ROLE", "HERDR_PARENT_PANE"))
        self.assertEqual(normalize_herdr_agent_role("code-reviewer"), "reviewer")
        self.assertEqual(normalize_herdr_agent_role("", "goal-name-goal-tl-r1"), "m1")
        self.assertEqual(normalize_herdr_agent_role("unknown"), "writer")

        tag = format_herdr_origin_tag(kind="agent_dispatch", role="writer", sender="pane 1", goal="goal>one")
        self.assertEqual(tag, "<!-- herdr-origin:v1 kind=agent_dispatch role=writer sender=pane-1 goal=goal-one -->")
        prompt = append_herdr_origin_tag("[Dispatched instruction]\nship it", kind="human_routed", topic="topic one")
        self.assertEqual(append_herdr_origin_tag(prompt, kind="agent_dispatch", role="m1"), prompt)
        self.assertEqual(parse_herdr_origin_tag(prompt)["kind"], "human_routed")
        self.assertIsNone(parse_herdr_origin_tag("ordinary human text"))

        routed = "[RAG/context hint]\nprior decision\n\n[Dispatched instruction]\n先讨论方案\n\n" + prompt.rsplit("\n\n", 1)[1]
        sections = split_routed_prompt_sections(routed)
        self.assertEqual(sections["rag_context_hint"], "prior decision")
        self.assertEqual(sections["dispatched_instruction"], "先讨论方案")
        self.assertEqual(extract_dispatched_instruction(routed), "先讨论方案")
        self.assertNotIn("herdr-origin", strip_herdr_origin_comments(routed))

    def test_fs_guard_atomic_write_read_and_cache_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            target = root / "facts.json"
            self.assertTrue(is_safe_local_dir(root))
            atomic_write_json(target, {"ok": True})
            self.assertTrue(is_safe_local_file(target))
            self.assertEqual(json.loads(safe_read_text(target) or "{}"), {"ok": True})
            self.assertIsNone(safe_read_text(root / "missing"))
            mobile = root / "Mobile Documents" / "cloud.txt"
            mobile.parent.mkdir()
            mobile.write_text("cloud", encoding="utf-8")
            self.assertFalse(is_safe_local_file(mobile))
            target_link = root / "facts-link.json"
            target_link.symlink_to(target)
            self.assertFalse(is_safe_local_file(target_link))
            dir_link = root / "dir-link"
            dir_link.symlink_to(root, target_is_directory=True)
            self.assertFalse(is_safe_local_dir(dir_link))
            dataless = mock.Mock(st_flags=0x40000000, st_mode=stat.S_IFREG)
            with mock.patch("skill_runtime.fs_guard.os.lstat", return_value=dataless):
                self.assertFalse(is_safe_local_file(target))
            put_cached(target, {"cached": 1}, "facts")
            self.assertEqual(get_cached(target, "facts"), {"cached": 1})
            target.write_text('{"ok": false}\n', encoding="utf-8")
            self.assertIsNone(get_cached(target, "facts"))
            self.assertFalse(is_safe_local_file(Path("/Volumes/remote/facts.json")))

    def test_cli_redaction_slug_and_bounded_json(self) -> None:
        text = redact_text("/" + "Users/alice/project ghp_secret lin_api_token sk-secret Bearer abc.def")
        self.assertNotIn("alice", text)
        self.assertNotIn("ghp_secret", text)
        self.assertNotIn("abc.def", text)
        self.assertEqual(redact_payload({"nested": ["/" + "Users/bob"]}), {"nested": ["~"]})
        encoded = compact_json_dumps({"keep": "x", "large": "y" * 50_000}, max_bytes=500, preserve_keys=("keep",))
        self.assertLessEqual(len(encoded.encode()), 500)
        self.assertIn('"keep":"x"', encoded)
        self.assertTrue(is_valid_skill_slug("skill_runtime-2"))
        self.assertFalse(is_valid_skill_slug("Skill Runtime"))

    def test_parser_error_is_three_lines_and_referenced(self) -> None:
        parser = SelfDisclosingArgumentParser(prog="runtime")
        stderr = StringIO()
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(stderr):
            parser.error("bad flag")
        self.assertEqual(raised.exception.code, 2)
        lines = stderr.getvalue().splitlines()
        self.assertLessEqual(len(lines), 3)
        self.assertIn("Reference: skills/skill-contract/references/valves-and-metabolism.md", lines[-1])

    def test_copilot_trace_pairs_nested_and_flat_events(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            events = Path(raw) / "session" / "events.jsonl"
            events.parent.mkdir()
            rows = [
                {"type": "hook.start", "data": {}},
                {"type": "session.start", "data": {"cwd": "/tmp/work", "selectedModel": "test-model"}},
                {"type": "user.message", "content": "typed request"},
                {"type": "user.message", "content": "route request\n\n<!-- herdr-origin:v1 kind=human_routed sender=m3 topic=alpha -->"},
                {"type": "user.message", "content": "agent request\n\n<!-- herdr-origin:v1 kind=agent_dispatch role=writer sender=tl goal=alpha -->"},
                {"type": "tool.execution_start", "data": {"toolCallId": "call-1", "toolName": "bash", "arguments": {"command": "echo"}}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "call-1", "content": "<shellId: x completed with exit code 7>"}},
                {"type": "tool.execution_start", "data": {"toolCallId": "call-2", "toolName": "read", "arguments": {}}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "call-2", "content": "z" * 20_001}},
                {"type": "tool.execution_start", "data": {"toolCallId": "call-3", "toolName": "read", "arguments": {}}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "call-3", "content": "Output too large to read at once"}},
                {"type": "assistant.message", "content": "visible", "reasoningText": "think", "output_tokens": 4},
                {"type": "assistant.message", "content": "", "reasoningText": "tool-only reasoning"},
                {"type": "session.usage_record", "usage": {"output_tokens": 3}},
                {"type": "skill.invoked", "skillName": "skill-contract"},
                {"type": "subagent.completed", "agentName": "writer", "model": "m", "totalTokens": 9, "durationMs": 2},
            ]
            events.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
            sessions = read_copilot_sessions(raw, days=1, max_sessions=2)
            self.assertEqual(len(sessions), 1)
            session = sessions[0]
            self.assertEqual(session["selectedModel"], "test-model")
            self.assertEqual([turn["turn_origin"] for turn in session["user_turns"]], ["human_typed", "human_routed", "agent_dispatch"])
            self.assertEqual(session["tool_calls"][0]["exitCode"], 7)
            self.assertEqual(session["tool_calls"][0]["arguments"], {"command": "echo"})
            self.assertTrue(session["tool_calls"][1]["aci_output_bloat"])
            self.assertTrue(session["tool_calls"][2]["aci_output_bloat"])
            self.assertEqual(session["assistant_turns"][1]["content"], "")
            self.assertEqual(session["assistant_turns"][1]["reasoning_chars"], len("tool-only reasoning"))
            self.assertEqual(session["reasoning_chars"], 5 + len("tool-only reasoning"))
            self.assertEqual(session["output_tokens"], 7)
            self.assertEqual(session["skills"][0]["skillName"], "skill-contract")
            self.assertTrue(session["subagents"])

    def test_hygiene_facts_reports_legacy_monoliths_as_soft_advisory(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "skills/skill-contract/scripts/skill_contract.py"), "hygiene-facts", "--no-check-diff", "--json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        facts = json.loads(result.stdout)
        self.assertEqual(facts["gate_tier"], "soft_advisory_exit_0")
        self.assertTrue(facts["legacy_monoliths"])
        self.assertTrue(all(item["lines"] <= item["cap"] for item in facts["legacy_monoliths"]))

    def test_duplicate_fork_ignores_init_and_relative_directory_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            one = repo / "skills" / "one"
            two = repo / "skills" / "two"
            for package in (one, two):
                (package / "scripts").mkdir(parents=True)
                (package / "SKILL.md").write_text("---\ndescription: test\n---\n", encoding="utf-8")
                (package / "scripts" / "__init__.py").write_text(f"name = {package.name!r}\n", encoding="utf-8")
            (one / "scripts" / "skill_runtime").mkdir()
            (one / "scripts" / "skill_runtime" / "runtime.py").write_text("value = 1\n", encoding="utf-8")
            (two / "scripts" / "skill_runtime").symlink_to("../../one/scripts/skill_runtime", target_is_directory=True)
            result = subprocess.run(
                [sys.executable, str(ROOT / "skills/skill-contract/scripts/skill_contract.py"), "audit", "--repo", str(repo), "--all", "--strict", "--no-cache"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertNotIn("duplicate-script-fork", result.stdout)

    def test_git_version_and_commit_grounding(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw)
            (repo / "skills/demo").mkdir(parents=True)
            (repo / "skills/demo/SKILL.md").write_text("---\ndescription: demo\n---\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "demo"], cwd=repo, check=True)
            info = resolve_skill_version(repo, "demo")
            self.assertRegex(info.version, r"^v1@")
            self.assertGreater(info.commits, 0)
            self.assertTrue(verify_commit_exists(repo, "HEAD"))
            self.assertFalse(verify_commit_exists(repo, "not-a-sha"))

    def test_modularity_valve_positive_and_counter_cases(self) -> None:
        self.assertNotIn("skills/skill-contract/scripts/skill_contract.py", skill_contract.LEGACY_SCRIPT_LINE_CAPS)
        self.assertFalse(skill_contract.audit_package(ROOT / "skills/skill-contract"))
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "skills" / "demo"
            (package / "scripts").mkdir(parents=True)
            (package / "SKILL.md").write_text("---\ndescription: demo\n---\n", encoding="utf-8")
            (package / "scripts" / "new.py").write_text("pass\n" * 1001, encoding="utf-8")
            codes = {item["code"] for item in skill_contract.audit_package(package)}
            self.assertIn("script-lines", codes)
            key = "skills/demo/scripts/legacy.py"
            skill_contract.LEGACY_SCRIPT_LINE_CAPS[key] = 2
            try:
                (package / "scripts" / "legacy.py").write_text("pass\n" * 3, encoding="utf-8")
                codes = {item["code"] for item in skill_contract.audit_package(package)}
                self.assertIn("script-monolith-growth", codes)
            finally:
                skill_contract.LEGACY_SCRIPT_LINE_CAPS.pop(key, None)


if __name__ == "__main__":
    unittest.main()
