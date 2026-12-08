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
        options = dict(repo_root=self.repo, dev_root=self.dev, home_dir=self.home, now_dt=NOW_DT, profile="work")
        options.update(overrides)
        return radar.collect_four_layer_inventory(**options)

    def snapshot(self, **overrides):
        # Checked-in graph/contracts are inputs under test; all host probes use the synthetic home.
        options = dict(repo_root=REPO_ROOT, dev_root=self.dev, home_dir=self.home,
                       now=NOW, hostname_override="synthetic-host", hw_model_override="",
                       profile="personal", no_aidata=True)
        options.update(overrides)
        return radar.build_capability_radar(**options)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(RADAR_SCRIPT), "--dev-root", str(self.dev),
             "--now", NOW, "--profile", "personal", *args],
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
                source="claude_jsonl", when=RECENT, summary=SECRET_PROMPT, tokens=100,
                goal="", role="writer", branch=""):
        conn.execute("INSERT INTO fact_session_work_summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, sid[:8], source, repo, branch, goal, role, when,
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
        snapshot = self.snapshot(no_aidata=False, profile="work")
        for section in (snapshot["inventory"]["layer3_work_job_skills"],
                        snapshot["bare_chat_gaps"]):
            self.assertEqual(section["collection_status"], "unavailable")
            self.assertIsNone(section["count"])
        self.assertEqual(snapshot["inventory"]["layer3_work_job_skills"]["reason"],
                         "local_work_skills_dir_absent")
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

    def test_remote_manifests_are_never_read_and_local_scans_stay_observed(self):
        for filename in ("job-skills-manifest.json", "remote-job-skills-manifest.json"):
            self.write_json(self.home / ".local/state/workflow-hub" / filename,
                            {"generated_at": NOW, "skills": ["remote-check"]})
        inv, fresh = self.inventory()
        self.assertEqual(inv["layer3_work_job_skills"]["collection_status"], "unavailable")
        self.assertIsNone(inv["layer3_work_job_skills"]["count"])
        skill_dir = self.skill(self.dev / "job skills", "work-check")
        timestamp = (NOW_DT - timedelta(days=31)).timestamp()
        os.utime(skill_dir / "SKILL.md", (timestamp, timestamp))
        inv, fresh = self.inventory()
        self.assertEqual(inv["layer3_work_job_skills"]["collection_status"], "observed")
        self.assertEqual(fresh["layer3_work_job_skills"]["status"], "observed")
        self.assertEqual([s["skill_id"] for s in inv["layer3_work_job_skills"]["skills"]], ["work-check"])


class ProfileTests(RadarFixture):
    def test_auto_detection_and_explicit_override_are_hermetic(self):
        for model, host, expected in (
            ("Mac18,5", "fixture", "personal"), ("Mac14,3", "fixture", "personal"),
            ("Mac14,12", "fixture", "personal"), ("Mac16,10", "fixture", "personal"),
            ("Mac16,11", "fixture", "personal"), ("Macmini9,1", "fixture", "personal"),
            ("MacBookPro18,3", "fixture", "work"), ("", "test-mbp", "work"),
            ("", "test-macbook", "work"), ("", "test-mac-mini", "personal"),
            ("", "test-macmini", "personal"), ("unknown", "fixture", "personal"),
        ):
            with self.subTest(model=model, host=host):
                snapshot = self.snapshot(profile="auto", hw_model_override=model, hostname_override=host)
                self.assertEqual((snapshot["host_scope"]["profile"], snapshot["host_scope"]["profile_source"]),
                                 (expected, "auto"))
        for profile in ("personal", "work"):
            scope = self.snapshot(profile=profile, hw_model_override="Mac18,5")["host_scope"]
            self.assertEqual((scope["profile"], scope["profile_source"]), (profile, "explicit"))
        with self.assertRaises(radar.RadarInputError):
            self.snapshot(profile="invalid")
        help_result = self.cli("--help")
        self.assertEqual(help_result.returncode, 0)
        self.assertIn(b"--profile {auto,personal,work}", help_result.stdout)

    def test_local_work_evidence_precedes_hardware_and_personal_never_scans_it(self):
        from radar_core.inventory_probe import _local_work_roots
        roots = _local_work_roots(self.dev, self.home, None)
        for root in roots:
            with self.subTest(root=root):
                root.mkdir(parents=True, exist_ok=True)
                self.write(root / "invalid/SKILL.txt", "not a skill")
                self.assertEqual(radar.resolve_host_profile("auto", dev_root=self.dev, home_dir=self.home,
                                                          hw_model="Mac18,5", hostname="fixture"),
                                 ("personal", "auto"))
                skill = self.skill(root, "work-check")
                self.assertEqual(self.snapshot(profile="auto", hw_model_override="Mac18,5")["host_scope"]["profile"],
                                 "work")
                shutil.rmtree(skill)
        override = self.skill(self.root / "local-work", "override-check").parent
        self.assertEqual(self.snapshot(profile="auto", job_skills_dirs=[override])["host_scope"]["profile"], "work")
        with patch("radar_core.inventory_probe._local_work_roots", side_effect=AssertionError("work probe")):
            snapshot = self.snapshot(profile="personal", job_skills_dirs=[override])
        job = snapshot["inventory"]["layer3_work_job_skills"]
        fresh = snapshot["coverage_and_freshness"]["layer3_work_job_skills"]
        self.assertEqual(job, {"collection_status": "excluded_by_profile", "count": None,
                              "reason": "personal_profile_excludes_work_layer", "skills": []})
        self.assertEqual(fresh, {"status": "excluded_by_profile", "as_of": None,
                                "reason": "personal_profile_excludes_work_layer"})

    def test_partition_recomputes_lamps_edges_and_topic_bindings(self):
        work_nodes = {"I1", "I2", "G2", "Q1", "Q2", "O1", "O2", "O3", "O4"}
        personal_nodes = {"P4", "P5", "P6", "O5", "O6"}
        work_edges = {"TK-08", "TK-09", "TK-10", "TK-14"}
        for profile, excluded, count, topics_count in (("personal", work_nodes, 31, 22),
                                                      ("work", personal_nodes, 35, 24)):
            with self.subTest(profile=profile):
                snap = self.snapshot(profile=profile)
                graph, topics = snap["nodes_and_edges"], snap["topic_join_matrix"]
                ids = {n["node_id"] for n in graph["nodes"]}
                self.assertFalse(ids & excluded)
                self.assertEqual(len(ids), count)
                self.assertEqual(graph["summary_counts"]["total_nodes"], count)
                self.assertEqual(set(graph["summary_counts"]["excluded_node_ids"]), excluded)
                self.assertEqual(sum(graph["summary_counts"]["by_lamp"].values()), count)
                self.assertEqual(topics["topic_count"], topics_count)
                self.assertEqual(topics["excluded_topic_count"], 32 - topics_count)
                for topic in topics["topics"]:
                    self.assertTrue(set(topic["mapped_node_ids"]) <= ids)
                    self.assertNotEqual(topic["group"], "work-business" if profile == "personal" else "personal-products-home")
                if profile == "personal":
                    self.assertIn("I6", ids)
                    self.assertEqual(graph["summary_counts"]["by_internal_readiness"]["unmapped_stub"], 0)
                    self.assertFalse({e["edge_id"] for e in graph["broken_edges"]} & work_edges)
                    for node in graph["nodes"]:
                        self.assertFalse(set(node["broken_edge_ids"]) & work_edges)
                        if not node["broken_edge_ids"]:
                            self.assertEqual(node["edge_status"], "healthy")
                            if node["internal_readiness"] == "closed_loop":
                                self.assertEqual(node["overall_lamp"], "green")
                output = self.cli("--profile", profile, "--no-aidata", "--json", "--summary")
                self.assertEqual(output.returncode, 0, output.stderr.decode())
                data = json.loads(output.stdout)
                self.assertEqual(data["host_scope"]["profile"], profile)
                self.assertEqual(data["nodes_and_edges"]["summary_counts"]["total_nodes"], count)
                self.assertLessEqual(len(output.stdout), 15000)


class GraphTests(RadarFixture):
    def test_readiness_and_lamps_are_evidence_backed(self):
        graph = self.snapshot()["nodes_and_edges"]
        nodes = {n["node_id"]: n for n in [*graph["nodes"],
                 *self.snapshot(profile="work")["nodes_and_edges"]["nodes"]]}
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
        for nid in ("I3", "I5", "P3", "P6"):
            self.assertEqual((nodes[nid]["internal_readiness"], nodes[nid]["edge_status"],
                              nodes[nid]["overall_lamp"]), ("closed_loop", "healthy", "green"))
            self.assertEqual(nodes[nid]["broken_edge_ids"], [])
        self.assertEqual(nodes["P1"]["broken_edge_ids"], ["TK-11"])
        for nid in ("E12", "G2", "Q1", "Q2"):
            self.assertEqual(nodes[nid]["overall_lamp"], "orange")
        self.assertEqual(graph["summary_counts"]["by_lamp"]["green"], 16)
        self.assertEqual(graph["summary_counts"]["broken_edges_open"], 9)
        self.assertEqual(sum(graph["summary_counts"]["by_lamp"].values()), 31)

    def test_synthetic_repo_without_loopback_engines_keeps_tk07_tk12_tk13_open(self):
        shutil.copy2(
            REPO_ROOT / "skills/workflow-hub/references/how-to-nodes.md",
            self.write(self.repo / "skills/workflow-hub/references/how-to-nodes.md", ""),
        )
        for sid in ("howto", "team-lead", "skill-contract", "linear-board", "personal-m2-assistant",
                    "issue-brief", "retro-loop", "agent-retro", "skill-retro", "story-craft"):
            self.skill(self.repo / "skills", sid, scripts=True, evals=True)
        inv, _ = self.inventory(profile="personal")
        graph, _ = radar.build_nodes_and_edges(
            repo_root=self.repo, dev_root=self.dev, home_dir=self.home, now_dt=NOW_DT,
            inventory=inv, profile="personal",
        )
        by_nid = {n["node_id"]: n for n in graph["nodes"]}
        for nid, expected_tk in (("I3", "TK-07"), ("I5", "TK-12"), ("P3", "TK-13"), ("P6", "TK-13")):
            self.assertEqual((by_nid[nid]["edge_status"], by_nid[nid]["overall_lamp"]),
                             ("broken_handoff", "yellow"))
            self.assertIn(expected_tk, by_nid[nid]["broken_edge_ids"])
        by_edge = {e["edge_id"]: e for e in graph["broken_edges"]}
        for tk_id in ("TK-07", "TK-12", "TK-13"):
            self.assertEqual(by_edge[tk_id]["probe_status"], "open")
        self.assertEqual(graph["summary_counts"]["broken_edges_open"], 12)

    def test_edges_subworkflows_loops_and_authoritative_topic_join(self):
        snapshot = self.snapshot()
        graph = snapshot["nodes_and_edges"]
        edges = graph["broken_edges"]
        self.assertEqual({e["edge_id"] for e in edges}, {f"TK-{i:02d}" for i in range(1, 17)} - {"TK-08", "TK-09", "TK-10", "TK-14"})
        self.assertEqual(len(edges), 12)
        for edge in edges:
            for field in ("edge_spec", "owned_paths", "acceptance_gate"):
                self.assertTrue(edge[field])
            self.assertIn(edge["probe_status"], {"open", "verified_closed"})
        by_edge = {e["edge_id"]: e for e in edges}
        for closed_tk in ("TK-07", "TK-12", "TK-13"):
            self.assertEqual(by_edge[closed_tk]["probe_status"], "verified_closed")
            self.assertTrue(by_edge[closed_tk].get("verification_evidence"))
        self.assertEqual({sw["id"] for sw in graph["sub_workflows"]}, {f"SW{i}" for i in range(6)})
        self.assertTrue(all(sw["status"] in {"implemented", "partial", "planned"}
                            for sw in graph["sub_workflows"]))
        loops = {lp["loop_id"]: lp for lp in graph["self_evolution_loops"]}
        self.assertEqual(set(loops), {f"l{i}" for i in range(1, 8)})
        for lid in ("l5", "l6", "l7"):
            self.assertEqual((loops[lid]["status"], loops[lid]["backlog_issue"]), ("backlog", "TIA-1174"))
        matrix = snapshot["topic_join_matrix"]
        source = json.loads((REPO_ROOT / "skills/personal-m2-assistant/references/m2-domain-map.json").read_text())
        expected_ids = {t["topic_id"] for group in source["groups"] for t in group["topics"]
                        if group["group"] != "work-business" and not t["topic_id"].startswith("work-")}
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

    def test_p0_5_six_stage_ladder_is_aligned_across_contract_docs(self):
        skill = (REPO_ROOT / "skills/workflow-hub/SKILL.md").read_text(encoding="utf-8")
        reference = (REPO_ROOT / "skills/workflow-hub/references/seven-rings-and-progressive-6dq.md").read_text(encoding="utf-8")
        nodes = (REPO_ROOT / "skills/workflow-hub/references/how-to-nodes.md").read_text(encoding="utf-8")
        for text in (skill, reference):
            for stage in ("D1", "L1", "L2", "G2", "L3", "R1"):
                self.assertIn(stage, text)
        self.assertIn("Release Readback", skill)
        self.assertIn("release_sync.py readback", skill)
        self.assertIn("TestFlight / Production Readback", skill)
        self.assertIn("D1→L1→L2→G2→L3→R1", nodes)

    def test_self_evolution_loops_require_fresh_readonly_watermarks(self):
        evidence_paths = (
            self.home / ".local/state/skill-contract/evolution-queue.json",
            self.home / ".local/share/falcon/falcon.sqlite",
            self.home / ".agents/vault/knowledge/index.md",
            self.dev / "AIDash/aidata/L5_apps/digest/state/proposals.jsonl",
        )
        for path in evidence_paths:
            self.write(path, "{}\n")
        self.write_json(evidence_paths[-1], {
            "goal_id": "goal-fresh", "ts": RECENT,
            "coverage": {"status": "complete", "as_of": RECENT, "reason": "ok"},
        })
        for path in evidence_paths:
            timestamp = (NOW_DT - timedelta(days=1)).timestamp()
            os.utime(path, (timestamp, timestamp))

        personal = self.snapshot(profile="personal")["nodes_and_edges"]
        loops = {loop["loop_id"]: loop for loop in personal["self_evolution_loops"]}
        for loop_id in ("l1", "l2", "l3", "l4"):
            self.assertEqual(loops[loop_id]["status"], "active")
            self.assertEqual(loops[loop_id]["reason"], "ok")
            self.assertTrue(loops[loop_id]["as_of"])
        self.assertEqual(personal["summary_counts"]["self_evolution_loops_active"], 4)
        self.assertEqual(personal["summary_counts"]["self_evolution_loops_unavailable"], 0)
        self.assertNotIn("🟢 已建成", json.dumps(personal["self_evolution_loops"], ensure_ascii=False))

        stale_time = (NOW_DT - timedelta(days=8)).timestamp()
        os.utime(evidence_paths[0], (stale_time, stale_time))
        stale = self.snapshot(profile="personal")["nodes_and_edges"]
        l1 = next(loop for loop in stale["self_evolution_loops"] if loop["loop_id"] == "l1")
        self.assertEqual((l1["status"], l1["reason"]), ("unavailable", "stale_evidence"))
        self.assertNotEqual(l1["status"], 0)

        work = self.snapshot(profile="work")["nodes_and_edges"]
        work_loops = {loop["loop_id"]: loop for loop in work["self_evolution_loops"]}
        self.assertEqual((work_loops["l4"]["status"], work_loops["l4"]["reason"]),
                         ("unavailable", "excluded_by_profile"))
        self.assertIsNone(work_loops["l4"]["as_of"])
        self.assertIn("unavailable=", radar.render_radar_markdown({"nodes_and_edges": work}))

    def test_missing_loop_evidence_and_work_profile_are_never_active_or_zero(self):
        for profile in ("personal", "work"):
            loops = self.snapshot(profile=profile)["nodes_and_edges"]["self_evolution_loops"]
            by_id = {loop["loop_id"]: loop for loop in loops}
            for loop_id in ("l1", "l2", "l3", "l4"):
                self.assertEqual(by_id[loop_id]["status"], "unavailable")
                self.assertIn(by_id[loop_id]["reason"], {"missing_evidence", "excluded_by_profile"})
                self.assertNotIn(by_id[loop_id]["status"], {0, "active", "🟢"})
            for loop_id in ("l5", "l6", "l7"):
                self.assertEqual(by_id[loop_id]["status"], "backlog")
                self.assertEqual(by_id[loop_id]["backlog_issue"], "TIA-1174")

    def test_read_proposals_jsonl_is_additive_tolerant_and_readonly(self):
        path = self.dev / "AIDash/aidata/L5_apps/digest/state/proposals.jsonl"
        self.write(path, "\n".join([
            json.dumps({"goal_id": "goal-1", "spec_sha": "abc123", "pr": 379,
                        "release": None, "cohort": "wave-1", "ts": RECENT,
                        "coverage": {"status": "complete", "as_of": RECENT, "reason": "ok"}}),
            "{malformed-json",
            json.dumps({"goal_id": "goal-2", "spec_sha": "def456", "pr": "#380",
                        "release": "v1.2.0", "cohort": None, "ts": RECENT,
                        "coverage": {"status": "partial", "as_of": RECENT, "reason": "pending-release"}}),
            json.dumps({"goal_id": "goal-3", "coverage": {"status": "unavailable",
                        "as_of": RECENT, "reason": "source-down"}}),
        ]) + "\n")
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        result = radar.read_proposals_jsonl(path, now_dt=NOW_DT, stale_after_days=7)
        self.assertEqual((result["record_count"], result["malformed_lines"]), (3, 1))
        self.assertEqual(result["coverage"]["status"], "partial")
        self.assertEqual(result["records"][0]["goal_id"], "goal-1")
        self.assertEqual(result["records"][0]["spec_sha"], "abc123")
        self.assertEqual(result["records"][0]["pr"], 379)
        self.assertIsNone(result["records"][0]["release"])
        self.assertEqual(result["records"][1]["coverage"]["status"], "partial")
        self.assertEqual(result["records"][2]["coverage"]["status"], "unavailable")
        self.assertIsNone(result["records"][2]["cohort"])
        self.assertEqual(result["join_keys_present"]["goal_id"], 3)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

        old_path = self.dev / "AIDash/state-old.jsonl"
        self.write_json(old_path, {"goal_id": "old", "ts": "2026-11-01T00:00:00Z"})
        stale = radar.read_proposals_jsonl(old_path, now_dt=NOW_DT, stale_after_days=7)
        self.assertEqual(stale["coverage"], {
            "status": "unavailable", "as_of": "2026-11-01T00:00:00Z",
            "reason": "stale_evidence",
        })
        missing = radar.read_proposals_jsonl(self.dev / "missing.jsonl", now_dt=NOW_DT)
        self.assertEqual(missing["coverage"], {
            "status": "unavailable", "as_of": None, "reason": "missing_evidence",
        })

        compact = json.loads(radar.format_radar_json(self.snapshot(), summary=True))
        for loop in compact["nodes_and_edges"]["self_evolution_loops"]:
            self.assertTrue({"loop_id", "status", "as_of", "reason", "backlog_issue"} <= set(loop))
        self.assertLessEqual(len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode()), 15000)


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

    def test_goal_bound_leaf_sessions_are_isolated_without_double_counting(self):
        with self.warehouse() as conn:
            for role in ("writer", " REVIEWER ", "designer", "explorer", "worker", "verifier"):
                sid = "leaf-" + role.strip().lower()
                self.session(conn, sid, repo="example.github.io", role=role, goal="voxpocket-demo", turns=4)
                self.turns(conn, sid, project="example.github.io", count=4)
            self.session(conn, "short-leaf", role="writer", goal="explicit-goal", turns=1)
            for index, goal in enumerate(("", " None ", "null", "unknown", "-")):
                self.session(conn, f"wild-{index}", role="writer", goal=goal)
            self.session(conn, "human-goal", role="human", goal="project-goal")
            self.session(conn, "attributed-leaf", role="writer", goal="project-goal", skills='["xcode-cli"]')
            self.session(conn, "secret-goal", role="writer", goal=RAW_USER_PATH + "/sk-secret123")
        bare, _ = self.probe()
        leaf = bare["delegated_leaf_execution"]
        self.assertEqual((leaf["session_count"], leaf["turn_count"], leaf["total_tokens"]), (8, 28, 800))
        self.assertEqual(leaf["by_role"], {"writer": 3, "reviewer": 1, "designer": 1,
                                         "explorer": 1, "worker": 1, "verifier": 1})
        self.assertEqual(bare["confirmed_bare_sessions"]["session_count"], 6)
        self.assertEqual(bare["confirmed_bare_sessions"]["measured_sessions_in_window"], 7)
        self.assertEqual(bare["confirmed_bare_sessions"]["delegated_leaf_sessions_filtered"], 8)
        self.assertEqual(sum(h["session_count"] for h in bare["hotspots"]), 6)
        self.assertNotIn(RAW_USER_PATH, json.dumps(bare))
        self.assertNotIn("sk-secret123", json.dumps(bare))
        self.assertIn("Delegated Leaf Sessions (Isolated)", radar.render_radar_markdown({"bare_chat_gaps": bare}))

    def test_blog_demo_goals_route_before_repo_alias_with_safe_unmapped_fallback(self):
        matrix = self.snapshot()["topic_join_matrix"]
        cases = (("voxpocket-demo", "voxpocket"), ("aidash-cards", "aidash-aidata"),
                 ("cards-redesign", "aidash-aidata"), ("vitalstride-ui", "vitalstride"),
                 ("vs-demo", "vitalstride"), ("cycling-demo", "cyclingapp"),
                 ("design-demo", "skills-design"), ("vault-live-demos", "skills-design"),
                 ("blog-draft", "learning-and-blog"))
        for use_branch in (False, True):
            with self.subTest(use_branch=use_branch):
                with self.warehouse() as conn:
                    for i, (hint, _) in enumerate(cases):
                        self.session(conn, f"demo-{i}", repo="example.github.io", role="human",
                                     branch=hint if use_branch else "", goal="" if use_branch else hint)
                bare, _ = self.probe(topic_join_matrix=matrix)
                by_id = {h["bucket_id"]: h for h in bare["hotspots"]}
                self.assertEqual(by_id["learning-and-blog"]["session_count"], 1)
                self.assertEqual(set(by_id), {tid for _, tid in cases})
                self.db.unlink()
        with self.warehouse() as conn:
            self.session(conn, "unmapped-demo", repo="example.github.io", role="human", goal="voxpocket-demo")
        bare, _ = self.probe(topic_join_matrix={"topics": [t for t in matrix["topics"]
                                                        if t["topic_id"] == "learning-and-blog"]})
        self.assertEqual(bare["hotspots"][0]["bucket_id"], "ui-demo-prototyping")
        self.assertEqual(bare["hotspots"][0]["bucket_kind"], "repo_slug")
        self.assertIsNone(bare["hotspots"][0]["mapped_topic_id"])

    def test_profile_filters_summary_and_turn_only_sessions(self):
        with self.warehouse() as conn:
            for i, slug in enumerate(("bing-growth-sapphire-app", "sapphire-test", "flightbook-test", "webiq-demo", "work-recruitment")):
                self.session(conn, f"work-{i}", repo=slug)
                self.turns(conn, f"work-{i}", project=slug)
            self.session(conn, "work-goal", repo="repo-alpha", goal="sapphire-goal", role="human")
            self.turns(conn, "work-ft", project="FlightBook")
            self.session(conn, "personal", repo="VoxPocket")
            self.turns(conn, "ft-vitalstride", project="VitalStride")
            self.session(conn, "shared", repo="user-skills")
            self.session(conn, "shared-demo", repo="example.github.io", goal="aidash-demo", role="human")
        personal, _ = self.probe(profile="personal")
        self.assertEqual(personal["excluded_other_profile_sessions"], 7)
        self.assertEqual(personal["confirmed_bare_sessions"]["session_count"], 4)
        work, _ = self.probe(profile="work")
        self.assertEqual(work["excluded_other_profile_sessions"], 2)
        self.assertEqual(work["confirmed_bare_sessions"]["session_count"], 9)

    def test_stale_warehouse_is_not_unavailable(self):
        with self.warehouse() as conn:
            self.session(conn, "bare-recent")
        timestamp = (NOW_DT - timedelta(days=15)).timestamp()
        os.utime(self.db, (timestamp, timestamp))
        bare, fresh = self.probe()
        self.assertEqual(bare["collection_status"], "stale")
        self.assertEqual(fresh["status"], "stale")
        self.assertEqual(bare["count"], 1)


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Optional DuckDB warehouse runtime not installed")
class DuckDBTests(RadarFixture):
    def test_default_duckdb_warehouse_is_readonly_and_isolates_leaf_sessions(self):
        import duckdb
        path = self.home / ".local/share/aidata/warehouse/aidata.duckdb"
        path.parent.mkdir(parents=True)
        conn = duckdb.connect(str(path))
        conn.execute("""CREATE TABLE fact_session_work_summary (
            session_uid VARCHAR, repo_name VARCHAR, goal_id VARCHAR, role_key VARCHAR,
            started_at TIMESTAMP, turn_count INTEGER, total_tokens INTEGER, skills_json VARCHAR
        )""")
        conn.execute("INSERT INTO fact_session_work_summary VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     ["duck-leaf", "example.github.io", "voxpocket-demo", "designer", RECENT, 5, 100, "[]"])
        conn.execute("INSERT INTO fact_session_work_summary VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     ["duck-human", "user-skills", "", "human", RECENT, 3, 20, "[]"])
        conn.execute("CREATE TABLE fact_request (ts VARCHAR, client VARCHAR)")
        conn.execute("INSERT INTO fact_request VALUES (?, ?)", [RECENT, "gateway"])
        conn.close()
        before = hashlib.sha256(path.read_bytes()).digest()
        snapshot = self.snapshot(no_aidata=False)
        bare = snapshot["bare_chat_gaps"]
        self.assertEqual(bare["confirmed_bare_sessions"]["session_count"], 1)
        self.assertEqual(bare["delegated_leaf_execution"]["session_count"], 1)
        self.assertEqual(bare["unattributed_telemetry"]["unattributed_request_count"], 1)
        self.assertEqual(bare["hotspots"][0]["bucket_id"], "skills-workflow")
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)
        self.assertFalse(path.with_suffix(".duckdb.wal").exists())


class DownstreamCompatibilityTests(RadarFixture):
    @unittest.skipUnless(os.environ.get("CAPABILITY_RADAR_BRIDGE_PATH"), "Optional downstream consumer source not provided")
    def test_real_downstream_projection_preserves_excluded_nulls_and_wild_counts(self):
        spec = importlib.util.spec_from_file_location("radar_consumer", os.environ["CAPABILITY_RADAR_BRIDGE_PATH"])
        bridge = importlib.util.module_from_spec(spec)
        consumer_path = Path(os.environ["CAPABILITY_RADAR_BRIDGE_PATH"])
        exec(compile(consumer_path.read_text(encoding="utf-8"), str(consumer_path), "exec"), bridge.__dict__)
        with self.warehouse() as conn:
            self.session(conn, "wild-session", repo="repo-alpha")
            self.session(conn, "leaf-session", repo="example.github.io", goal="voxpocket-demo", role="writer", turns=9)
        for profile, count, topics in (("personal", 31, 22), ("work", 35, 24)):
            with self.subTest(profile=profile):
                snapshot = self.snapshot(profile=profile, aidata_db=self.db, explicit_aidata_db=True, no_aidata=False)
                source = self.root / "source.json"
                radar.atomic_write_json(source, snapshot)
                result = bridge.load_capability_radar_summary(source, reference_now=NOW_DT)
                self.assertEqual(result["status"], "observed")
                self.assertEqual(result["workflow_readiness"]["total_nodes"], count)
                self.assertEqual(result["workflow_readiness"]["topics_count"], topics)
                self.assertEqual(result["bare_chat_30d"]["confirmed_bare_sessions"], 1)
                self.assertEqual(result["bare_chat_30d"]["confirmed_bare_turns"], 3)
                job = result["inventory_layers"]["work_job"]
                self.assertIsNone(job["count"])
                if profile == "personal":
                    self.assertEqual((job["status"], job["reason"]),
                                     ("excluded_by_profile", "personal_profile_excludes_work_layer"))
                else:
                    self.assertEqual((job["status"], job["reason"]), ("unavailable", "local_work_skills_dir_absent"))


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
                self.assertEqual(data["nodes_and_edges"]["summary_counts"]["total_nodes"], 31)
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
        for args in (("--window-days", "0"), ("--now", "not-a-clock"), ("--unknown",), ("--profile", "both")):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertLessEqual(len(result.stderr.splitlines()), 3)

    def test_explicit_corrupt_warehouse_fails_closed_without_creating_files(self):
        corrupt = self.write(self.root / "corrupt.duckdb", "not a warehouse")
        before = corrupt.read_bytes()
        result = self.cli("--aidata-db", str(corrupt), "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertLessEqual(len(result.stderr.splitlines()), 3)
        self.assertEqual(corrupt.read_bytes(), before)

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
        self.assertEqual(full["nodes_and_edges"]["summary_counts"]["total_nodes"], 31)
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
