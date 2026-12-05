"""Hermetic capability-radar regressions: synthetic host assets and telemetry only."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
RADAR_SCRIPT = REPO_ROOT / "skills/workflow-hub/scripts/capability_radar.py"
_spec = importlib.util.spec_from_file_location("capability_radar_tests_api", RADAR_SCRIPT)
radar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(radar)
NOW = "2026-12-05T00:00:00Z"
NOW_DT = radar.parse_utc_now(NOW)
RECENT = "2026-12-04T00:00:00Z"
SECRET_PROMPT = "SECRET_PROMPT_DO_NOT_LEAK_9912"
RAW_USER_PATH = str(Path("/") / "Users" / "alice" / "Development" / "repo-alpha")


class RadarFixture(unittest.TestCase):
    def setUp(self):
        # *.pyc is already git-ignored, so parallel privacy scans never enumerate live fixtures.
        self.temp = tempfile.TemporaryDirectory(prefix="radar-fixture-", suffix=".pyc", dir=REPO_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "alice"
        self.dev = self.home / "Development"
        self.repo = self.dev / "user-skills"
        self.repo.mkdir(parents=True)
        self.db = self.root / "warehouse.db"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "CAPABILITY_RADAR_HOST_ID": "synthetic-host",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_json(self, path, value):
        return self.write(path, json.dumps(value))

    def skill(self, root, name, *, scripts=False, evals=False, category=None):
        skill_dir = root / name
        self.write(skill_dir / "SKILL.md", f"# {name}\nSynthetic fixture.\n")
        if scripts:
            self.write(skill_dir / "scripts/check.py", "raise SystemExit(0)\n")
        if evals:
            self.write_json(skill_dir / "references/eval-cases.json", {"active_cases": []})
        if category:
            self.write_json(skill_dir / ".claude-plugin/plugin.json", {"category": category})
        return skill_dir

    def inventory(self, **overrides):
        options = dict(repo_root=self.repo, dev_root=self.dev, home_dir=self.home, now_dt=NOW_DT)
        options.update(overrides)
        return radar.collect_four_layer_inventory(**options)

    def snapshot(self, **overrides):
        # Checked-in graph/contracts are inputs under test; all host probes use the synthetic home.
        options = dict(repo_root=REPO_ROOT, dev_root=self.dev, home_dir=self.home,
                       now=NOW, hostname_override="synthetic-host", no_aidata=True)
        options.update(overrides)
        return radar.build_capability_radar(**options)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(RADAR_SCRIPT), "--dev-root", str(self.dev),
             "--now", NOW, *args],
            cwd=REPO_ROOT, env=self.env, capture_output=True, timeout=30,
        )

    def warehouse(self):
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE fact_session_work_summary (
                session_uid TEXT, session_id_short TEXT, source TEXT, repo_name TEXT,
                branch_name TEXT, goal_id TEXT, role_key TEXT, started_at TEXT,
                turn_count INTEGER, total_tokens INTEGER, skills_json TEXT, summary_label TEXT
            );
            CREATE TABLE fact_turn (
                session_id TEXT, source TEXT, project TEXT, git_branch TEXT, ts TEXT,
                attribution_skill TEXT, skill_names TEXT, input_tokens INTEGER,
                output_tokens INTEGER, cache_read INTEGER, cache_creation INTEGER
            );
            CREATE TABLE fact_request (ts, client TEXT);
        """)
        return conn

    def session(self, conn, sid, *, repo="repo-alpha", turns=3, skills="[]",
                source="claude_jsonl", when=RECENT, summary=SECRET_PROMPT, tokens=100):
        conn.execute("INSERT INTO fact_session_work_summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, sid[:8], source, repo, "", "", "writer", when,
                      turns, tokens, skills, summary))

    def turns(self, conn, sid, *, count=3, project="repo-alpha", source="claude_jsonl",
              attr="", skills="[]", when=RECENT):
        conn.executemany("INSERT INTO fact_turn VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         [(sid, source, project, "", when, attr, skills, 10, 2, 3, 1)] * count)

    def probe(self, **overrides):
        options = dict(aidata_db=self.db, explicit_aidata_db=True, no_aidata=False,
                       window_days=30, now_dt=NOW_DT, home_dir=self.home,
                       topic_join_matrix={"topics": []}, nodes_and_edges={"nodes": []})
        options.update(overrides)
        return radar.collect_bare_chat_gaps(**options)


class InventoryTests(RadarFixture):
    def test_four_layers_and_collected_tools_remain_separate_and_zero_exec(self):
        canonical = self.skill(self.repo / "skills", "domain-check", scripts=True,
                               evals=True, category="repo")
        self.skill(self.repo / "skills", "reference-only")
        local = self.dev / "repo-alpha"
        self.skill(local / "skills", "alpha-local", scripts=True)
        self.skill(local / ".claude/skills", "alpha-agent", evals=True)
        (local / "skills/canonical-link").symlink_to(canonical, target_is_directory=True)
        self.skill(self.dev / "worktrees/skills", "excluded-worktree")
        self.skill(self.dev / "job skills", "work-skill", scripts=True)
        self.skill(self.home / ".codex/skills/.system", "skill-creator")
        targets = [self.home / client / "skills" for client in
                   (".agents", ".copilot", ".codex", ".claude")]
        for target in targets:
            target.mkdir(parents=True, exist_ok=True)
            for skill_dir in (self.repo / "skills").iterdir():
                (target / skill_dir.name).symlink_to(skill_dir, target_is_directory=True)
        tools_dir = self.dev / "Personal/tools"
        sentinel = self.root / "executed"
        script = self.write(tools_dir / "collected-repo/run.py",
                            f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n")
        self.write_json(tools_dir / "repos-manifest.json", {"repos": [
            {"name": "swift-ui-tool", "remote_url": "https://example.com/fixtures/ui",
             "commit_sha": "0123456789abcdef", "path": RAW_USER_PATH,
             "command": f"{sys.executable} {script}"},
            {"name": "contract-tool", "path": RAW_USER_PATH},
        ]})
        self.write(tools_dir / "README.md", "Excluded note.\n")
        self.write(tools_dir / "tool.md", "Synthetic note.\n")
        self.write(tools_dir / "notes/note.md", "Synthetic nested note.\n")
        with patch("subprocess.run", side_effect=AssertionError("external execution")), \
             patch("subprocess.Popen", side_effect=AssertionError("external execution")):
            inv, fresh = self.inventory()
        l1, l2, l3, l4 = (inv[f"layer{i}_{suffix}"] for i, suffix in enumerate(
            ("canonical_skills", "repo_local_skills", "work_job_skills", "host_managed_skills"), 1))
        self.assertEqual(l1["count"], 2)
        domain = next(s for s in l1["skills"] if s["skill_id"] == "domain-check")
        self.assertEqual(domain["category"], "repo")
        self.assertTrue(domain["has_scripts"] and domain["has_eval_cases"])
        self.assertTrue(all(s["cli_mirror_synced"] for s in l1["skills"]))
        self.assertEqual(l2["count"], 2)
        self.assertEqual({s["skill_id"] for s in l2["skills"]}, {"alpha-local", "alpha-agent"})
        self.assertEqual({s["repo_name"] for s in l2["skills"]}, {"repo-alpha"})
        self.assertEqual({s["relative_path"] for s in l2["skills"]},
                         {"skills/alpha-local/SKILL.md", ".claude/skills/alpha-agent/SKILL.md"})
        self.assertEqual((l3["collection_status"], l3["count"]), ("observed", 1))
        self.assertEqual(l3["skills"][0]["skill_id"], "work-skill")
        self.assertEqual(l4["count"], 1)
        self.assertFalse(l4["governed_by_skill_contract"])
        self.assertFalse(l4["skills"][0]["governed_by_skill_contract"])
        self.assertEqual(l4["skills"][0]["skill_id"], "skill-creator")
        tools = inv["linked_collected_tools"]
        self.assertEqual((tools["repo_count"], tools["note_count"]), (2, 2))
        self.assertEqual(tools["taxonomy_role"], "reference_vault_non_executable")
        self.assertTrue(tools["zero_execution_enforced"])
        self.assertIn("E7", tools["candidate_node_affinities"])
        self.assertFalse(sentinel.exists())
        serialized = json.dumps(inv)
        self.assertNotIn(RAW_USER_PATH, serialized)
        self.assertNotIn(str(self.home), serialized)
        self.assertNotIn("command", serialized)
        self.assertTrue(tools["manifest_path"].startswith("~/Development/"))
        self.assertTrue(all(entry["status"] == "observed" for entry in fresh.values()))

    def test_cli_mirror_reports_drift_and_broken_symlinks(self):
        canonical = self.skill(self.repo / "skills", "domain-check", scripts=True)
        target = self.home / ".agents/skills"
        self.skill(target, "domain-check")
        inv, _ = self.inventory(target_dirs=[target])
        entry = inv["layer1_canonical_skills"]["skills"][0]
        self.assertFalse(entry["cli_mirror_synced"])
        self.assertIn(".agents:DRIFT", entry["drift_targets"])
        shutil.rmtree(target / "domain-check")
        (target / "domain-check").symlink_to(canonical / "absent")
        inv, _ = self.inventory(target_dirs=[target])
        self.assertIn(".agents:BROKEN_SYMLINK",
                      inv["layer1_canonical_skills"]["skills"][0]["drift_targets"])

    def test_unavailable_is_null_but_observed_empty_is_zero(self):
        snapshot = self.snapshot(no_aidata=False)
        for section in (snapshot["inventory"]["layer3_work_job_skills"],
                        snapshot["bare_chat_gaps"]):
            self.assertEqual(section["collection_status"], "unavailable")
            self.assertIsNone(section["count"])
        self.assertEqual(snapshot["inventory"]["layer3_work_job_skills"]["reason"],
                         "work_host_offline_or_unmounted")
        self.assertIsNone(snapshot["bare_chat_gaps"]["confirmed_bare_sessions"])
        self.assertIsNone(snapshot["bare_chat_gaps"]["unattributed_telemetry"])
        for source in ("layer3_work_job_skills", "aidata_warehouse"):
            self.assertEqual(snapshot["coverage_and_freshness"][source]["status"], "unavailable")
            self.assertIsNone(snapshot["coverage_and_freshness"][source]["as_of"])
        (self.dev / "job skills").mkdir()
        inv, _ = self.inventory()
        self.assertEqual((inv["layer3_work_job_skills"]["collection_status"],
                          inv["layer3_work_job_skills"]["count"]), ("observed", 0))
        with self.warehouse() as conn:
            conn.commit()
        bare, _ = self.probe()
        self.assertEqual((bare["collection_status"], bare["count"]), ("observed", 0))

    def test_cached_job_manifest_freshness_and_observed_precedence(self):
        for filename in ("job-skills-manifest.json", "remote-job-skills-manifest.json"):
            with self.subTest(filename=filename):
                manifest = self.home / ".local/state/workflow-hub" / filename
                for age, status in ((14, "manifest_cached"), (15, "stale")):
                    as_of = (NOW_DT - timedelta(days=age)).isoformat()
                    self.write_json(manifest, {"generated_at": as_of, "skills": [
                        "remote-check", {"skill_id": "remote-domain", "has_scripts": True},
                    ]})
                    inv, fresh = self.inventory()
                    job = inv["layer3_work_job_skills"]
                    self.assertEqual((job["collection_status"], job["count"]), (status, 2))
                    self.assertEqual(fresh["layer3_work_job_skills"]["status"], status)
                    self.assertEqual({s["skill_id"] for s in job["skills"]},
                                     {"remote-check", "remote-domain"})
                    self.assertTrue(job["manifest_path"].startswith("~/"))
                manifest.unlink()
        self.write_json(manifest, {"generated_at": NOW, "skills": ["cached-check"]})
        self.skill(self.dev / "Skills/skills", "mounted-check")
        inv, _ = self.inventory()
        self.assertEqual(inv["layer3_work_job_skills"]["collection_status"], "observed")
        self.assertEqual(inv["layer3_work_job_skills"]["skills"][0]["skill_id"], "mounted-check")

    def test_mounted_work_skill_snapshot_becomes_stale(self):
        skill_dir = self.skill(self.dev / "job skills", "work-check")
        timestamp = (NOW_DT - timedelta(days=31)).timestamp()
        os.utime(skill_dir / "SKILL.md", (timestamp, timestamp))
        inv, fresh = self.inventory()
        self.assertEqual(inv["layer3_work_job_skills"]["collection_status"], "stale")
        self.assertEqual(fresh["layer3_work_job_skills"]["status"], "stale")


class GraphTests(RadarFixture):
    def test_readiness_and_lamps_are_evidence_backed(self):
        graph = self.snapshot()["nodes_and_edges"]
        nodes = {n["node_id"]: n for n in graph["nodes"]}
        self.assertEqual(len(nodes), 40)
        for nid in ("O5", "O6"):
            node = nodes[nid]
            self.assertEqual((node["internal_readiness"], node["edge_status"], node["overall_lamp"]),
                             ("partial", "healthy", "yellow"))
            self.assertEqual(node["broken_edge_ids"], [])
            for evidence in ("nas-smart-home/SKILL.md exists", "nas-smart-home/scripts/ is absent",
                             "how-to-nodes.md", "broken_edge='—'"):
                self.assertIn(evidence, node["evidence_note"])
        for nid in ("O1", "O2", "O3", "O4"):
            self.assertEqual(nodes[nid]["internal_readiness"], "unmapped_stub")
            self.assertEqual(nodes[nid]["overall_lamp"], "red")
            self.assertEqual(nodes[nid]["bound_skills"], [])
        self.assertEqual((nodes["E11"]["internal_readiness"], nodes["E11"]["edge_status"],
                          nodes["E11"]["overall_lamp"]), ("closed_loop", "healthy", "green"))
        self.assertEqual((nodes["I3"]["internal_readiness"], nodes["I3"]["edge_status"],
                          nodes["I3"]["overall_lamp"]), ("closed_loop", "broken_handoff", "yellow"))
        self.assertIn("TK-07", nodes["I3"]["broken_edge_ids"])
        for nid in ("E12", "G2", "Q1", "Q2"):
            self.assertEqual(nodes[nid]["overall_lamp"], "orange")
        self.assertEqual(sum(graph["summary_counts"]["by_lamp"].values()), 40)

    def test_edges_subworkflows_loops_and_authoritative_topic_join(self):
        snapshot = self.snapshot()
        graph = snapshot["nodes_and_edges"]
        edges = graph["broken_edges"]
        self.assertEqual({e["edge_id"] for e in edges}, {f"TK-{i:02d}" for i in range(1, 17)})
        self.assertEqual(len(edges), 16)
        for edge in edges:
            for field in ("edge_spec", "owned_paths", "acceptance_gate"):
                self.assertTrue(edge[field])
            self.assertIn(edge["probe_status"], {"open", "verified_closed"})
        self.assertEqual({sw["id"] for sw in graph["sub_workflows"]}, {f"SW{i}" for i in range(6)})
        self.assertTrue(all(sw["status"] in {"implemented", "partial", "planned"}
                            for sw in graph["sub_workflows"]))
        loops = {lp["loop_id"]: lp for lp in graph["self_evolution_loops"]}
        self.assertEqual(set(loops), {f"l{i}" for i in range(1, 8)})
        for lid in ("l5", "l6", "l7"):
            self.assertEqual((loops[lid]["status"], loops[lid]["backlog_issue"]), ("backlog", "TIA-1174"))
        matrix = snapshot["topic_join_matrix"]
        source = json.loads((REPO_ROOT / "skills/personal-m2-assistant/references/m2-domain-map.json").read_text())
        expected_ids = {t["topic_id"] for group in source["groups"] for t in group["topics"]}
        self.assertEqual(matrix["topic_count"], len(expected_ids))
        self.assertEqual({t["topic_id"] for t in matrix["topics"]}, expected_ids)
        self.assertEqual(sum(matrix["summary_by_coverage"].values()), len(expected_ids))
        node_ids = {n["node_id"] for n in graph["nodes"]}
        for topic in matrix["topics"]:
            self.assertTrue(set(topic["mapped_node_ids"]) <= node_ids)
            self.assertIn(topic["coverage_status"], {"covered", "repo_local_only", "workflow_only", "gap"})

    def test_29_topic_fixture_joins_repo_local_skills_without_fabricating_gap_coverage(self):
        self.skill(self.repo / "skills", "unrelated-check")
        self.skill(self.dev / "repo-alpha/skills", "alpha-domain")
        self.write_json(self.repo / "skills/personal-m2-assistant/references/m2-domain-map.json", {
            "groups": [{"group": "fixtures", "topics": [
                {"topic_id": "alpha-topic", "target_repo": "repo-alpha"},
                {"topic_id": "unknown-topic", "target_repo": "repo-beta"},
                *[{"topic_id": f"fixture-topic-{i:02d}", "target_repo": "repo-alpha"}
                  for i in range(27)],
            ]}],
        })
        inv, _ = self.inventory()
        matrix, _ = radar.build_topic_join_matrix(
            repo_root=self.repo, dev_root=self.dev, home_dir=self.home, now_dt=NOW_DT,
            inventory=inv, nodes_and_edges={"nodes": []})
        topics = {t["topic_id"]: t for t in matrix["topics"]}
        self.assertEqual(matrix["topic_count"], 29)
        self.assertEqual(len(topics), 29)
        self.assertEqual(matrix["summary_by_coverage"]["repo_local_only"], 28)
        self.assertEqual(matrix["summary_by_coverage"]["gap"], 1)
        self.assertEqual(topics["alpha-topic"]["repo_local_skills"], ["alpha-domain"])
        self.assertEqual(topics["alpha-topic"]["coverage_status"], "repo_local_only")
        self.assertEqual(topics["unknown-topic"]["coverage_status"], "gap")


class BareChatTests(RadarFixture):
    def test_confirmed_vs_unattributed_noise_filtering_and_no_prompt_leak(self):
        with self.warehouse() as conn:
            for i in range(3):
                self.session(conn, f"bare-{i:03d}", repo=RAW_USER_PATH)
            self.session(conn, "skilled-session", skills='["domain-check"]')
            self.session(conn, "short-session", turns=1)
            self.session(conn, "workspace-noise", turns=8, summary="Multica workspace synthetic heartbeat")
            self.session(conn, "workspace-stub", turns=1, summary="Multica workspace synthetic stub")
            self.session(conn, "null-skills", turns=4, skills=None)
            self.session(conn, "raw-state", turns=5, source="state_db")
            self.session(conn, "old-session", when="2026-10-01T00:00:00Z")
            self.session(conn, "future-session", when="2026-12-06T00:00:00Z")
            self.turns(conn, "bare-000", count=3, project=RAW_USER_PATH)
            self.turns(conn, "ft-only-bare", count=3, project=RAW_USER_PATH)
            self.turns(conn, "ft-one-turn", count=1)
            self.turns(conn, "ft-skilled", count=3, attr="domain-check")
            self.turns(conn, "ft-raw", count=2, source="raven", attr=None, skills=None)
            self.turns(conn, "ft-null", count=2, attr=None, skills=None)
            self.turns(conn, "ft-multica", count=3, project="Multica workspace synthetic")
            self.turns(conn, "ft-old", count=3, when="2026-10-01T00:00:00Z")
            conn.executemany("INSERT INTO fact_request VALUES (?,?)", [
                (RECENT, "raven"), (int(NOW_DT.timestamp() * 1000), "gateway"),
                ("2026-10-01T00:00:00Z", "raven"),
            ])
        before = hashlib.sha256(self.db.read_bytes()).digest()
        bare, fresh = self.probe()
        confirmed = bare["confirmed_bare_sessions"]
        self.assertEqual((confirmed["session_count"], confirmed["turn_count"], confirmed["total_tokens"]),
                         (4, 12, 348))
        self.assertEqual(confirmed["min_turns_threshold"], 3)
        self.assertEqual(confirmed["multica_boilerplate_filtered"], 5)
        unattributed = bare["unattributed_telemetry"]
        self.assertEqual(unattributed["unattributed_session_count"], 2)
        self.assertEqual(unattributed["unattributed_turn_count"], 13)
        self.assertEqual(unattributed["unattributed_request_count"], 2)
        self.assertIn("fact_request:raven", unattributed["sources"])
        self.assertEqual(fresh["status"], "observed")
        self.assertEqual(len(bare["hotspots"]), 1)
        hotspot = bare["hotspots"][0]
        self.assertEqual(hotspot["bucket_id"], "repo-alpha")
        self.assertEqual(hotspot["bound_skills_count"], 0)
        self.assertTrue(hotspot["orthogonal_candidate_signal"])
        snapshot = self.snapshot(aidata_db=self.db, explicit_aidata_db=True, no_aidata=False)
        for output in (json.dumps(snapshot), radar.format_radar_json(snapshot),
                       radar.format_radar_json(snapshot, full=True), radar.render_radar_markdown(snapshot)):
            self.assertNotIn(SECRET_PROMPT, output)
            self.assertNotIn(RAW_USER_PATH, output)
            self.assertNotIn(str(Path(RAW_USER_PATH).parents[1]), output)
            self.assertNotIn("bare-000", output)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).digest(), before)
        self.assertFalse(Path(str(self.db) + "-journal").exists())

    def test_candidate_signal_requires_repetition_and_domain_gap_or_weak_nodes(self):
        topics = []
        cases = (("zero-domain", 3, [], "green", True),
                 ("weak-orange", 3, ["domain-check"], "orange", True),
                 ("weak-red", 3, ["domain-check"], "red", True),
                 ("covered-green", 3, ["domain-check"], "green", False),
                 ("too-few", 2, [], "orange", False))
        nodes = []
        with self.warehouse() as conn:
            for topic, count, skills, lamp, _ in cases:
                topics.append({"topic_id": topic, "target_repo": topic,
                               "canonical_skills": ["team-lead", *skills],
                               "repo_local_skills": [], "mapped_node_ids": [topic]})
                nodes.append({"node_id": topic, "overall_lamp": lamp})
                for i in range(count):
                    self.session(conn, f"{topic}-{i}", repo=topic)
        bare, _ = self.probe(topic_join_matrix={"topics": topics}, nodes_and_edges={"nodes": nodes})
        hotspots = {h["bucket_id"]: h for h in bare["hotspots"]}
        for topic, count, skills, lamp, expected in cases:
            with self.subTest(topic=topic):
                h = hotspots[topic]
                self.assertEqual(h["mapped_topic_id"], topic)
                self.assertEqual(h["session_count"], count)
                self.assertEqual(h["bound_skills_count"], len(skills))
                self.assertEqual(h["hits_weak_node"], lamp in {"red", "orange"})
                self.assertEqual(h["orthogonal_candidate_signal"], expected)

    def test_stale_warehouse_is_not_unavailable(self):
        with self.warehouse() as conn:
            self.session(conn, "bare-recent")
        timestamp = (NOW_DT - timedelta(days=15)).timestamp()
        os.utime(self.db, (timestamp, timestamp))
        bare, fresh = self.probe()
        self.assertEqual(bare["collection_status"], "stale")
        self.assertEqual(fresh["status"], "stale")
        self.assertEqual(bare["count"], 1)


class CliTests(RadarFixture):
    def test_fixed_clock_is_byte_identical_in_compact_and_full_json(self):
        for mode in (("--json",), ("--json", "--full")):
            with self.subTest(mode=mode):
                first, second = self.cli("--no-aidata", *mode), self.cli("--no-aidata", *mode)
                self.assertEqual(first.returncode, 0, first.stderr.decode())
                self.assertEqual(second.returncode, 0, second.stderr.decode())
                self.assertEqual(first.stdout, second.stdout)
                data = json.loads(first.stdout)
                self.assertEqual(data["generated_at"], NOW)
                self.assertEqual(data["nodes_and_edges"]["summary_counts"]["total_nodes"], 40)
                matrix = data["topic_join_matrix"]
                self.assertEqual(matrix["topic_count"], len(matrix["topics"]))
                if "--full" not in mode:
                    self.assertLessEqual(len(first.stdout), 15000)
                else:
                    self.assertIn("edge_spec", data["nodes_and_edges"]["broken_edges"][0])

    def test_nonexistent_explicit_inputs_fail_closed_with_bounded_stderr(self):
        for flag in ("--aidata-db", "--repo-root"):
            with self.subTest(flag=flag):
                absent = self.root / "does-not-exist"
                result = self.cli(flag, str(absent), "--json")
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertLessEqual(len(result.stderr.splitlines()), 3)
                self.assertIn(flag.encode(), result.stderr)
                self.assertFalse(absent.exists())
        for args in (("--window-days", "0"), ("--now", "not-a-clock"), ("--unknown",)):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertLessEqual(len(result.stderr.splitlines()), 3)

    def test_atomic_state_and_explicit_output_write_full_json(self):
        state = self.home / ".local/state/workflow-hub/capability-radar.json"
        state.parent.mkdir(parents=True, mode=0o755)
        state.parent.chmod(0o755)
        self.write(state, '{"old": true}\n')
        output = self.root / "output/snapshot.json"
        result = self.cli("--write-state", "--output", str(output), "--json", "--summary", "--no-aidata")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        full = json.loads(state.read_text())
        self.assertEqual(full, json.loads(output.read_text()))
        self.assertNotIn("stdout_mode", full)
        self.assertEqual(full["nodes_and_edges"]["summary_counts"]["total_nodes"], 40)
        self.assertLessEqual(len(result.stdout), 15000)
        self.assertEqual(stat.S_IMODE(state.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertEqual(list(state.parent.iterdir()), [state])
        self.assertEqual(list(output.parent.iterdir()), [output])
        again = self.cli("--write-state", "--json", "--summary", "--no-aidata")
        self.assertEqual(again.returncode, 0, again.stderr.decode())
        self.assertEqual(json.loads(state.read_text()), full)

    def test_atomic_replace_failure_preserves_old_snapshot_and_removes_staging_file(self):
        dest = self.root / "state/snapshot.json"
        self.write(dest, '{"old": true}\n')
        original = dest.read_bytes()
        with patch("radar_core.sanitize_and_io.os.replace", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                radar.atomic_write_json(dest, {"new": True}, private_parent=True)
        self.assertEqual(dest.read_bytes(), original)
        self.assertEqual(list(dest.parent.iterdir()), [dest])
        self.assertEqual(stat.S_IMODE(dest.parent.stat().st_mode), 0o700)

    def test_atomic_replace_never_exposes_partial_json(self):
        dest = self.root / "state/snapshot.json"
        self.write_json(dest, {"old": True})
        actual_replace = os.replace
        observed = []

        def inspect_replace(source, target):
            observed.append((json.loads(dest.read_text()), json.loads(Path(source).read_text())))
            actual_replace(source, target)

        with patch("radar_core.sanitize_and_io.os.replace", side_effect=inspect_replace):
            radar.atomic_write_json(dest, {"new": True}, private_parent=True)
        self.assertEqual(observed, [({"old": True}, {"new": True})])
        self.assertEqual(json.loads(dest.read_text()), {"new": True})

    def test_markdown_cli_does_not_leak_prompt_or_user_paths(self):
        with self.warehouse() as conn:
            self.session(conn, "bare-private", repo=RAW_USER_PATH)
        result = self.cli("--aidata-db", str(self.db), "--markdown")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"Confirmed Bare Sessions", result.stdout)
        self.assertNotIn(SECRET_PROMPT.encode(), result.stdout)
        self.assertNotIn(RAW_USER_PATH.encode(), result.stdout)


if __name__ == "__main__":
    unittest.main()
