import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATROL_PATH = ROOT / "skills/team-lead/scripts/local_hygiene_patrol.py"
M2_SYMLINK_PATH = ROOT / "skills/m2-dispatcher/scripts/local_hygiene_patrol.py"
LOOP_RUNNER_PATH = ROOT / "skills/team-lead/scripts/multica_loop_runner.py"
ISSUE_BRIEF_PATH = ROOT / "skills/issue-brief/scripts/verify_issue_format.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


patrol = _load("test_local_hygiene_patrol_mod", PATROL_PATH)
loop_runner = _load("test_local_hygiene_loop_runner_mod", LOOP_RUNNER_PATH)
issue_brief = _load("test_local_hygiene_issue_brief_mod", ISSUE_BRIEF_PATH)


def _git(cmd, *, cwd=None, check=True):
    argv = [str(x) for x in cmd]
    exe = Path(argv[0]).name if argv else ""
    if exe not in {"git", Path(sys.executable).name, "python", "python3"}:
        raise AssertionError(f"Non-hermetic external command leaked into _git test helper: {argv}")
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(argv, cwd=cwd, env=clean_env, check=check, capture_output=True, text=True)


class LocalHygienePatrolTests(unittest.TestCase):
    _TEMPLATE_HOLDER: tempfile.TemporaryDirectory[str] | None = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._TEMPLATE_HOLDER = cls._create_raw_fixture_env()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._TEMPLATE_HOLDER is not None:
            cls._TEMPLATE_HOLDER.cleanup()
            cls._TEMPLATE_HOLDER = None
        super().tearDownClass()

    @classmethod
    def _create_raw_fixture_env(cls) -> tempfile.TemporaryDirectory[str]:
        holder = tempfile.TemporaryDirectory()
        base = Path(holder.name)
        dev_root = base / "Development"
        handoff_root = dev_root / "handoff"
        wt_root = dev_root / "worktrees"
        dev_root.mkdir(parents=True)
        handoff_root.mkdir(parents=True)
        wt_root.mkdir(parents=True)

        # Create bare remote + local core repo `user-skills`
        remote_bare = base / "remotes" / "user-skills.git"
        _git(["git", "init", "--bare", "-q", "-b", "main", str(remote_bare)])

        repo = dev_root / "user-skills"
        _git(["git", "init", "-q", "-b", "main", str(repo)])
        _git(["git", "-C", str(repo), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(repo), "config", "user.name", "Test"])
        _git(["git", "-C", str(repo), "remote", "add", "origin", str(remote_bare)])
        (repo / "README.md").write_text("initial\n", encoding="utf-8")
        _git(["git", "-C", str(repo), "add", "README.md"])
        _git(["git", "-C", str(repo), "commit", "-qm", "initial"])
        _git(["git", "-C", str(repo), "push", "-q", "-u", "origin", "main"])

        # 1) Clean already-merged worktree -> MUST BE RECLAIMED
        wt_clean_merged = wt_root / "goal-clean-merged"
        _git(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/clean-merged", str(wt_clean_merged), "main"])
        (wt_clean_merged / "merged.txt").write_text("merged feature\n", encoding="utf-8")
        _git(["git", "-C", str(wt_clean_merged), "add", "merged.txt"])
        _git(["git", "-C", str(wt_clean_merged), "commit", "-qm", "feat: merged"])
        # Merge into main and push
        _git(["git", "-C", str(repo), "merge", "--no-ff", "-qm", "Merge feat/clean-merged", "feat/clean-merged"])
        _git(["git", "-C", str(repo), "push", "-q", "origin", "main"])

        # 2) Dirty worktree (even though branch is ancestor of main) -> MUST BE PRESERVED
        wt_dirty = wt_root / "goal-dirty-wt"
        _git(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/dirty-wt", str(wt_dirty), "main"])
        (wt_dirty / "uncommitted.txt").write_text("wip work\n", encoding="utf-8")

        # 3) Unmerged clean worktree -> MUST BE PRESERVED
        wt_unmerged = wt_root / "goal-unmerged-wt"
        _git(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/unmerged-wt", str(wt_unmerged), "main"])
        (wt_unmerged / "unmerged.txt").write_text("ahead of main\n", encoding="utf-8")
        _git(["git", "-C", str(wt_unmerged), "add", "unmerged.txt"])
        _git(["git", "-C", str(wt_unmerged), "commit", "-qm", "feat: unmerged"])

        # 4) Held worktree (clean & merged, but goal ledger has EVT=NEED_GO / HOLD) -> MUST BE PRESERVED
        wt_held = wt_root / "goal-held-wt"
        _git(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/held-wt", str(wt_held), "main"])
        held_goal_dir = handoff_root / "goal-held-wt"
        held_goal_dir.mkdir(parents=True)
        (held_goal_dir / "ledger.md").write_text(
            "# Goal: goal-held-wt\n- TL: held-goal-tl-r1\n"
            "- 2026-11-19T10:00:00+08:00 | EVT=NEED_GO | id=E1 | note=Owner hold\n",
            encoding="utf-8",
        )

        # 5) Active pane worktree (clean & merged, but Herdr reports active pane) -> MUST BE PRESERVED
        wt_active = wt_root / "goal-active-pane"
        _git(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/active-pane", str(wt_active), "main"])

        # Completed Goal ledger (`EVT=GOAL_DONE`) for Herdr pane reclaim check
        done_goal_dir = handoff_root / "goal-clean-merged"
        done_goal_dir.mkdir(parents=True)
        (done_goal_dir / "ledger.md").write_text(
            "# Goal: goal-clean-merged\n- TL: clean-mrg-goal-tl-r1\n"
            "- 2026-11-19T09:00:00+08:00 | EVT=GOAL_DONE | id=E2 | note=merged\n",
            encoding="utf-8",
        )
        return holder

    def _build_fixture_env(self) -> tuple[tempfile.TemporaryDirectory[str], Path, Path]:
        assert self._TEMPLATE_HOLDER is not None
        src_base = Path(self._TEMPLATE_HOLDER.name)
        holder = tempfile.TemporaryDirectory()
        dst_base = Path(holder.name)
        shutil.copytree(src_base, dst_base, dirs_exist_ok=True)
        old_prefix = str(src_base)
        new_prefix = str(dst_base)
        old_res = str(src_base.resolve())
        new_res = str(dst_base.resolve())
        # Rewrite absolute worktree/remote gitdir pointers inside the cloned fixture
        repo_git = dst_base / "Development" / "user-skills" / ".git"
        for p in [repo_git / "config", *repo_git.glob("worktrees/*/gitdir"), *(dst_base / "Development" / "worktrees").glob("*/.git")]:
            if p.is_file():
                txt = p.read_text(encoding="utf-8")
                p.write_text(txt.replace(old_res, new_res).replace(old_prefix, new_prefix), encoding="utf-8")
        return holder, dst_base / "Development", dst_base / "Development" / "handoff"

    def _sample_herdr_snapshot(self, dev_root: Path) -> dict:
        wt_active = dev_root / "worktrees" / "goal-active-pane"
        return {
            "workspaces": [
                {"workspace_id": "w2J", "label": "大总管"},
                {"workspace_id": "wBV", "label": "user-skills"},
                {"workspace_id": "wC1", "label": "clean-mrg"},
                {"workspace_id": "wC2", "label": "active-goal"},
            ],
            "agents": [
                {
                    "pane_id": "w2J:p1",
                    "workspace_id": "w2J",
                    "agent_status": "idle",
                    "cwd": str(dev_root),
                },
                {
                    "pane_id": "wBV:p1",
                    "workspace_id": "wBV",
                    "name": "m2-skills-retro-story-r1",
                    "agent_status": "done",
                    "cwd": str(dev_root / "user-skills"),
                },
                {
                    "pane_id": "wC1:p1",
                    "workspace_id": "wC1",
                    "name": "clean-mrg-goal-tl-r1",
                    "agent_status": "done",
                    "cwd": str(dev_root / "user-skills"),
                },
                {
                    "pane_id": "wC1:p2",
                    "workspace_id": "wC1",
                    "name": "orphan-sub-writer-r1",
                    "agent_status": "done",
                    "cwd": str(dev_root),
                },
                {
                    "pane_id": "wC2:p1",
                    "workspace_id": "wC2",
                    "name": "active-goal-writer-r1",
                    "agent_status": "idle",
                    "cwd": str(wt_active),
                },
            ],
        }

    def test_default_core_repos_and_handoff_scan_exclude_non_goals(self):
        self.assertEqual(len(patrol.DEFAULT_CORE_REPOS), 13)
        self.assertEqual(set(patrol.DEFAULT_CORE_REPOS), {
            "user-skills", "AIDash", "VoxPocket", "VitalStride", "Financial", "shared-ci",
            "shared-design-system", "CyclingApp", "shared-swift-kits", "shared-telemetry", "VoxKit",
            "dsh-personal-plugins", "leepepe.github.io",
        })
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "briefs").mkdir()
            (root / "briefs" / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")
            (root / "goal").mkdir()
            (root / "goal" / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")
            (root / "target").mkdir()
            (root / "goal-link").symlink_to(root / "target")
            records = patrol._scan_handoff_ledgers(root)
            self.assertEqual(set(records), {"goal"})
            self.assertLessEqual(len(PATROL_PATH.read_text(encoding="utf-8").splitlines()), 1842)

    def test_relative_symlink_points_to_team_lead_canonical_script(self):
        self.assertTrue(M2_SYMLINK_PATH.is_symlink())
        raw_link = os.readlink(M2_SYMLINK_PATH)
        self.assertFalse(raw_link.startswith("/"), f"Expected relative symlink, got {raw_link}")
        self.assertEqual(raw_link, "../../team-lead/scripts/local_hygiene_patrol.py")
        self.assertEqual(M2_SYMLINK_PATH.resolve(), PATROL_PATH.resolve())

    def test_scan_and_safe_gc_reclaims_only_clean_merged_and_protects_dirty_unmerged_held_and_m2(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        herdr_snap = self._sample_herdr_snapshot(dev_root)
        repo_dir = dev_root / "user-skills"

        closed_pane_cmds: list[str] = []
        closed_ws_cmds: list[str] = []

        def fake_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] == ["herdr", "pane", "close"]:
                closed_pane_cmds.append(c[3])
                return subprocess.CompletedProcess(c, 0, stdout='{"ok":true}', stderr="")
            if c[:3] == ["herdr", "workspace", "close"]:
                closed_ws_cmds.append(c[3])
                return subprocess.CompletedProcess(c, 0, stdout='{"ok":true}', stderr="")
            if c[:3] == ["herdr", "pane", "list"]:
                return subprocess.CompletedProcess(c, 0, stdout='{"panes":[]}', stderr="")
            return _git(c, cwd=cwd, check=check)

        def local_merge_checker(r_path: Path, branch: str | None) -> bool:
            if not branch:
                return False
            # Only branches whose tip is an ancestor of main AND have at least one commit or explicit merge
            anc = _git(["git", "-C", str(r_path), "merge-base", "--is-ancestor", branch, "main"], check=False)
            return anc.returncode == 0

        scan_res = patrol.scan_environment(
            dev_root=dev_root,
            handoff_root=handoff_root,
            repos=("user-skills",),
            herdr_json=herdr_snap,
            runner=fake_runner,
            merge_checker=local_merge_checker,
        )
        reclaim_pane_ids = [p["pane_id"] for p in scan_res["herdr"]["reclaimable_panes"]]
        self.assertEqual(reclaim_pane_ids, ["wC1:p1", "wC1:p2"])
        # Protected w2J and M2 pane wBV:p1 must never be marked reclaimable
        self.assertNotIn("w2J:p1", reclaim_pane_ids)
        self.assertNotIn("wBV:p1", reclaim_pane_ids)
        self.assertNotIn("wC2:p1", reclaim_pane_ids)

        clean_wts = [Path(w["worktree"]).name for w in scan_res["worktrees"]["clean_merged_worktrees"]]
        preserved_by_name = {
            Path(w["worktree"]).name: w["preserve_reasons"]
            for w in scan_res["worktrees"]["preserved_worktrees"]
        }
        self.assertEqual(clean_wts, ["goal-clean-merged"])
        self.assertIn("dirty", preserved_by_name["goal-dirty-wt"])
        self.assertIn("unmerged", preserved_by_name["goal-unmerged-wt"])
        self.assertIn("held", preserved_by_name["goal-held-wt"])
        self.assertIn("active_pane", preserved_by_name["goal-active-pane"])

        gc_res = patrol.run_safe_gc(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            repos=("user-skills",),
            herdr_json=herdr_snap,
            dry_run=False,
            runner=fake_runner,
            merge_checker=local_merge_checker,
        )
        self.assertTrue(gc_res["ok"])
        self.assertEqual(closed_pane_cmds, ["wC1:p1", "wC1:p2"])
        self.assertEqual(closed_ws_cmds, ["wC1"])
        self.assertFalse((dev_root / "worktrees" / "goal-clean-merged").exists())
        # All 4 protected worktrees MUST still exist untouched on disk
        self.assertTrue((dev_root / "worktrees" / "goal-dirty-wt" / "uncommitted.txt").is_file())
        self.assertTrue((dev_root / "worktrees" / "goal-unmerged-wt" / "unmerged.txt").is_file())
        self.assertTrue((dev_root / "worktrees" / "goal-held-wt").is_dir())
        self.assertTrue((dev_root / "worktrees" / "goal-active-pane").is_dir())
        self.assertTrue(repo_dir.is_dir())

    def test_production_run_safe_gc_without_merge_checker_preserves_zero_commit_and_held_worktrees(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        herdr_snap = self._sample_herdr_snapshot(dev_root)

        # Also create a brand-new worktree branched from main with 0 commits and no active pane
        wt_zero = dev_root / "worktrees" / "goal-fresh-zero-commit"
        _git(["git", "-C", str(dev_root / "user-skills"), "worktree", "add", "-q", "-b", "feat/fresh-zero", str(wt_zero), "main"])

        def prod_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] in (["herdr", "pane", "close"], ["herdr", "workspace", "close"]):
                return subprocess.CompletedProcess(c, 0, stdout='{"ok":true}', stderr="")
            if c[:3] == ["herdr", "pane", "list"]:
                return subprocess.CompletedProcess(c, 0, stdout='{"panes":[]}', stderr="")
            if c[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(c, 0, stdout="[]", stderr="")
            return _git(c, cwd=cwd, check=check)

        # Call run_safe_gc with merge_checker=None and dry_run=False (production path)
        gc_res = patrol.run_safe_gc(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            repos=("user-skills",),
            herdr_json=herdr_snap,
            dry_run=False,
            runner=prod_runner,
            merge_checker=None,
        )
        self.assertTrue(gc_res["ok"])
        reclaimed_names = [Path(r["worktree"]).name for r in gc_res["reclaimed_worktrees"]]
        self.assertEqual(reclaimed_names, ["goal-clean-merged"])
        # Zero-commit brand-new worktree, held worktree, dirty worktree, unmerged worktree, and active-pane worktree MUST survive
        self.assertTrue(wt_zero.is_dir())
        self.assertTrue((dev_root / "worktrees" / "goal-held-wt").is_dir())
        self.assertTrue((dev_root / "worktrees" / "goal-dirty-wt").is_dir())
        self.assertTrue((dev_root / "worktrees" / "goal-unmerged-wt").is_dir())
        self.assertTrue((dev_root / "worktrees" / "goal-active-pane").is_dir())

    def test_loop_check_detects_dirty_main_and_behind_origin_and_emits_verified_dual_zone_alert(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        remote_bare = dev_root.parent / "remotes" / "user-skills.git"

        # Advance origin/main by 1 commit from a separate clone so main checkout is behind origin/main
        other_clone = dev_root.parent / "other-clone"
        _git(["git", "clone", "-q", str(remote_bare), str(other_clone)])
        _git(["git", "-C", str(other_clone), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(other_clone), "config", "user.name", "Test"])
        (other_clone / "upstream.txt").write_text("new upstream commit\n", encoding="utf-8")
        _git(["git", "-C", str(other_clone), "add", "upstream.txt"])
        _git(["git", "-C", str(other_clone), "commit", "-qm", "upstream advance"])
        _git(["git", "-C", str(other_clone), "push", "-q", "origin", "main"])
        _git(["git", "-C", str(repo_dir), "fetch", "-q", "origin"])

        # Dirty main checkout
        (repo_dir / "dirty_local.py").write_text("print('dirty')\n", encoding="utf-8")

        mock_jev = {
            "answers": {
                "hygiene_classification": {"choice": "ACTIONABLE_HYGIENE_DRIFT"},
                "actionable_confidence": {"noul": 0.91},
                "urgency_score": {"score": 0.78},
            }
        }

        payload = patrol.run_loop_check(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            target_date=date(2026, 11, 19),
            repos=("user-skills",),
            herdr_json={"workspaces": [], "agents": []},
            dry_run=True,
            mock_jev_json=mock_jev,
            merge_checker=lambda r_path, br: False,
        )
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["has_delta"])
        self.assertTrue(payload["actionable"])
        self.assertEqual(payload["jev"]["decision_source"], "jev_high_confidence")
        kinds = {a["kind"] for a in payload["scan"]["anomalies"]}
        self.assertIn("dirty_main_checkout", kinds)
        self.assertIn("behind_origin_main", kinds)

        alert = payload["alert_issue"]
        self.assertIsNotNone(alert)
        self.assertEqual(alert["assignee_email"], "lee@multica.local")
        self.assertEqual(alert["priority"], "medium")
        verify_res = issue_brief.verify_dual_zone_issue(alert["markdown"])
        self.assertTrue(verify_res["ok"], verify_res)
        self.assertLessEqual(verify_res["human_zone_lines"], 15)

    def test_jev_low_confidence_suppresses_benign_drift_and_fallback_handles_unavailable_jev(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        (repo_dir / "scratch.tmp").write_text("temp\n", encoding="utf-8")

        low_jev = {
            "answers": {
                "hygiene_classification": {"choice": "BENIGN_TRANSIENT_NOISE"},
                "actionable_confidence": {"noul": 0.18},
                "urgency_score": {"score": 0.10},
            }
        }
        suppressed = patrol.run_loop_check(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            target_date=date(2026, 11, 19),
            repos=("user-skills",),
            herdr_json={"workspaces": [], "agents": []},
            dry_run=True,
            mock_jev_json=low_jev,
            merge_checker=lambda r_path, br: False,
        )
        self.assertFalse(suppressed["actionable"])
        self.assertIsNone(suppressed["alert_issue"])
        self.assertEqual(suppressed["dual_zone_markdown"], "")

        # Deterministic fallback when Jev returns None (unavailable)
        fallback_res = patrol.run_loop_check(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            target_date=date(2026, 11, 19),
            repos=("user-skills",),
            herdr_json={"workspaces": [], "agents": []},
            dry_run=True,
            jev_fn=lambda *a, **kw: None,
            merge_checker=lambda r_path, br: False,
        )
        self.assertTrue(fallback_res["actionable"])
        self.assertEqual(fallback_res["jev"]["decision_source"], "deterministic_fallback_unavailable")
        self.assertIsNotNone(fallback_res["alert_issue"])

    def test_multica_loop_runner_registers_and_executes_local_herdr_worktree_gc(self):
        spec = loop_runner.resolve_loop_spec("local-herdr-worktree-gc")
        self.assertEqual(spec.loop_id, "local-herdr-worktree-gc")
        self.assertEqual(spec.default_priority, "medium")
        self.assertIn(spec, loop_runner.CANONICAL_LOOP_SPECS)

        dry_sync = loop_runner.sync_autopilots(dry_run=True)
        loop_ids = [row["loop_id"] for row in dry_sync["loops"]]
        self.assertIn("local-herdr-worktree-gc", loop_ids)

        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        (dev_root / "user-skills" / "dirty.txt").write_text("dirty\n", encoding="utf-8")

        collected = patrol.run_loop_check(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            target_date=date(2026, 11, 19),
            repos=("user-skills",),
            herdr_json={"workspaces": [], "agents": []},
            dry_run=True,
            jev_fn=lambda *a, **kw: None,
            merge_checker=lambda r_path, br: False,
        )

        with tempfile.TemporaryDirectory() as state_tmp:
            state_path = Path(state_tmp) / "watermarks.json"
            created_bodies: list[str] = []

            def fake_multica(args, *, stdin_text=None, **kwargs):
                if args[:2] == ["issue", "list"]:
                    return subprocess.CompletedProcess(["multica", *args], 0, stdout='{"issues":[]}', stderr="")
                if args[:2] == ["issue", "create"]:
                    created_bodies.append(stdin_text or "")
                    return subprocess.CompletedProcess(
                        ["multica", *args],
                        0,
                        stdout=json.dumps({"id": "hyg-1", "identifier": "TIA-602"}),
                        stderr="",
                    )
                return subprocess.CompletedProcess(["multica", *args], 0, stdout="{}", stderr="")

            mock_runner_jev = {
                "answers": {
                    "actionable_probability": {"noul": 0.89},
                    "delivery_route": {"choice": "dual_zone_issue"},
                    "delivery_route_match": {"noul": 0.94},
                    "urgency_score": {"score": 0.72},
                }
            }
            res = loop_runner.run_loop(
                "local-herdr-worktree-gc",
                target_date=date(2026, 11, 19),
                state_path=state_path,
                mock_jev_json=mock_runner_jev,
                collector_fn=lambda _spec, target_date: collected,
                runner=fake_multica,
            )
            self.assertEqual(res["status"], "ACTION_TAKEN")
            self.assertEqual(res["layer_reached"], 2)
            self.assertEqual(len(created_bodies), 1)
            self.assertTrue(issue_brief.verify_dual_zone_issue(created_bodies[0])["ok"])

    def test_cli_subcommands_scan_run_gc_and_loop_check(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        herdr_file = dev_root / "herdr.json"
        herdr_file.write_text(json.dumps({"workspaces": [], "agents": []}), encoding="utf-8")
        bin_dir = dev_root / "fake-bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        fake_gh = bin_dir / "gh"
        fake_gh.write_text("#!/usr/bin/env sh\necho '[]'\n", encoding="utf-8")
        fake_gh.chmod(0o755)
        cli_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "GTT_JEV_LIVE": "0"}

        for subcmd, extra in (
            ("scan", ["--no-cache"]),
            ("run-gc", ["--dry-run", "--state-dir", str(dev_root / ".gc-state")]),
            ("collect", ["--dry-run", "--date", "2026-11-19", "--state-dir", str(dev_root / ".gc-state")]),
            ("loop-check", ["--dry-run", "--date", "2026-11-19", "--state-dir", str(dev_root / ".gc-state")]),
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    str(M2_SYMLINK_PATH),
                    subcmd,
                    "--dev-root",
                    str(dev_root),
                    "--handoff-root",
                    str(handoff_root),
                    "--repos",
                    "user-skills",
                    "--herdr-json",
                    str(herdr_file),
                    *extra,
                ],
                env=cli_env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertTrue(parsed["ok"], subcmd)

    def test_collect_auto_excludes_runtime_caches_and_fast_forwards_behind_main(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        remote_bare = dev_root.parent / "remotes" / "user-skills.git"

        # Advance origin/main by 1 commit
        other_clone = dev_root.parent / "other-ff-clone"
        _git(["git", "clone", "-q", str(remote_bare), str(other_clone)])
        _git(["git", "-C", str(other_clone), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(other_clone), "config", "user.name", "Test"])
        (other_clone / "ff_update.txt").write_text("ff\n", encoding="utf-8")
        _git(["git", "-C", str(other_clone), "add", "ff_update.txt"])
        _git(["git", "-C", str(other_clone), "commit", "-qm", "ff commit"])
        _git(["git", "-C", str(other_clone), "push", "-q", "origin", "main"])
        _git(["git", "-C", str(repo_dir), "fetch", "-q", "origin"])

        # Add known runtime cache dir on main checkout + remove dirty fixture worktree so repo has 0 residual anomalies
        import shutil as _shutil
        _shutil.rmtree(dev_root / "worktrees" / "goal-dirty-wt")
        _git(["git", "-C", str(repo_dir), "worktree", "prune"])
        cache_dir = repo_dir / ".agents"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "local-state.json").write_text("{}", encoding="utf-8")

        res = patrol.run_loop_check(
            dev_root=dev_root,
            handoff_root=handoff_root,
            state_dir=dev_root / ".gc-state",
            target_date=date(2026, 11, 20),
            repos=("user-skills",),
            herdr_json={"workspaces": [], "agents": []},
            dry_run=False,
            runner=lambda cmd, **kw: _git(cmd, cwd=kw.get("cwd"), check=kw.get("check", False)),
            jev_fn=lambda *a, **kw: None,
            merge_checker=lambda _r, _b: False,
        )
        self.assertEqual(res["anomalies"], [])
        self.assertFalse(res["actionable"])
        self.assertEqual(len(res["auto_gc"]["fast_forwarded_repos"]), 1)
        self.assertEqual(len(res["auto_gc"]["excluded_runtime_cache_repos"]), 1)
        st = _git(["git", "-C", str(repo_dir), "status", "--porcelain"])
        self.assertEqual(st.stdout.strip(), "")

    def test_tl_short_marker_and_truncated_name_close_before_worktree_scan_in_single_pass(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        wt_root = dev_root / "worktrees"

        # Goal 1: `-tl-` agent name (e.g. `aidash-wave10-tl-r1`) blocking a squash-merged worktree
        g1 = "aidash-wave10-layer4-telemetry"
        wt1 = wt_root / g1
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g1}", str(wt1), "main"])
        (wt1 / "w10.txt").write_text("wave10 fix\n", encoding="utf-8")
        _git(["git", "-C", str(wt1), "add", "w10.txt"])
        _git(["git", "-C", str(wt1), "commit", "-qm", "feat: wave10"])
        (handoff_root / g1).mkdir(parents=True)
        (handoff_root / g1 / "ledger.md").write_text(
            f"# Goal: {g1}\n- TL: aidash-wave10-tl-r1\n## Events\n"
            "- 2029-12-05T12:00:00+08:00 | EVT=PR_MERGED | id=E1 | note=PR_MERGED squash-merged\n"
            "- 2029-12-05T12:01:00+08:00 | EVT=GOAL_DONE | id=E2 | note=done\n",
            encoding="utf-8",
        )

        # Goal 2: 32-char truncated herdr-dispatch name (`-<6hex>`) in dedicated workspace `wQ9`
        g2 = "aidash-zero-manual-loopback-engine"
        wt2 = wt_root / g2
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g2}", str(wt2), "main"])
        (handoff_root / g2).mkdir(parents=True)
        (handoff_root / g2 / "ledger.md").write_text(
            f"# Goal: {g2}\n- TL: {g2}-goal-tl-r1\n## Events\n"
            "- 2029-12-05T12:05:00+08:00 | EVT=GOAL_DONE | id=E1 | note=completed\n",
            encoding="utf-8",
        )

        herdr_snap = {
            "workspaces": [
                {"workspace_id": "w1", "label": "Owner"},
                {"workspace_id": "w2J", "label": "大总管"},
                {"workspace_id": "wM2X", "label": "skills-hub"},
                {"workspace_id": "wQ8", "label": g1},
                {"workspace_id": "wQ9", "label": g2},
            ],
            "agents": [
                {"pane_id": "w1:p1", "workspace_id": "w1", "name": "owner-tl-r1", "agent_status": "idle", "cwd": str(dev_root)},
                {"pane_id": "w2J:p1", "workspace_id": "w2J", "agent_status": "idle", "cwd": str(dev_root)},
                {"pane_id": "wM2X:p1", "workspace_id": "wM2X", "name": "m2-skills-hub-r1", "agent_status": "idle", "cwd": str(repo_dir)},
                {"pane_id": "wQ8:p1", "workspace_id": "wQ8", "name": "aidash-wave10-tl-r1", "agent_status": "idle", "cwd": str(wt1)},
                {"pane_id": "wQ9:p1", "workspace_id": "wQ9", "name": "aidash-zero-manual-loopba-837356", "agent_status": "idle", "cwd": str(wt2)},
            ],
        }

        closed_panes: list[str] = []
        closed_ws: list[str] = []

        def fake_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] == ["herdr", "pane", "close"]:
                closed_panes.append(c[3])
                return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
            if c[:3] == ["herdr", "workspace", "close"]:
                closed_ws.append(c[3])
                return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
            if c[:3] == ["herdr", "pane", "list"]:
                return subprocess.CompletedProcess(c, 0, '{"panes":[]}', "")
            if c[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(c, 0, "[]", "")
            return _git(c, cwd=cwd, check=check)

        # Before GC, scan_worktrees sees active panes on wt1 and wt2 -> preserved
        pre_scan = patrol.scan_environment(
            dev_root=dev_root, handoff_root=handoff_root, repos=("user-skills",),
            herdr_json=herdr_snap, runner=fake_runner, use_cache=False,
        )
        self.assertEqual([p["pane_id"] for p in pre_scan["herdr"]["reclaimable_panes"]], ["wQ8:p1", "wQ9:p1"])
        pre_clean = {Path(w["worktree"]).name for w in pre_scan["worktrees"]["clean_merged_worktrees"]}
        self.assertNotIn(g1, pre_clean)
        self.assertNotIn(g2, pre_clean)

        # Single-pass run_safe_gc closes wQ8:p1 & wQ9:p1 + empty workspaces wQ8 & wQ9 FIRST, then reclaims wt1 & wt2!
        gc_res = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json=herdr_snap, dry_run=False, runner=fake_runner,
        )
        self.assertEqual(closed_panes, ["wQ8:p1", "wQ9:p1"])
        self.assertEqual(closed_ws, ["wQ8", "wQ9"])
        reclaimed_wts = {Path(w["worktree"]).name for w in gc_res["reclaimed_worktrees"]}
        self.assertIn(g1, reclaimed_wts)
        self.assertIn(g2, reclaimed_wts)
        self.assertFalse(wt1.exists())
        self.assertFalse(wt2.exists())

    def test_reopened_goal_after_goal_done_protects_pane_and_worktree(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        g_reopened = "agent-retro-team-lead"
        wt_reopened = dev_root / "worktrees" / g_reopened
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/agent-retro-team-lead-e4-r3", str(wt_reopened), "main"])

        (handoff_root / g_reopened).mkdir(parents=True)
        (handoff_root / g_reopened / "ledger.md").write_text(
            "# Goal: agent-retro-team-lead\nstatus: in_progress\n- TL: agent-retro-team-lead-tl-r1\n## Events\n"
            "- 2026-12-04T07:14:21+08:00 | EVT=GOAL_DONE | id=E11 | status=FIXED_AND_MERGED | note=merged #342\n"
            "- 2026-12-05T04:50:12+08:00 | EVT=DISPATCHED | id=E12 | task=TK3 | note=reopened for TK3\n",
            encoding="utf-8",
        )
        ledgers = patrol._scan_handoff_ledgers(handoff_root)
        self.assertFalse(ledgers[g_reopened]["goal_done"])

        herdr_snap = {
            "workspaces": [{"workspace_id": "wRT", "label": g_reopened}],
            "agents": [{"pane_id": "wRT:p1", "workspace_id": "wRT", "name": "agent-retro-team-lead-tl-r1", "agent_status": "idle", "cwd": str(wt_reopened)}],
        }
        closed: list[str] = []

        def fake_runner(cmd, *, cwd=None, check=False):
            if list(cmd)[:3] == ["herdr", "pane", "close"]:
                closed.append(cmd[3])
                return subprocess.CompletedProcess(list(cmd), 0, "{}", "")
            if list(cmd)[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(list(cmd), 0, "[]", "")
            return _git(cmd, cwd=cwd, check=check)

        gc_res = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json=herdr_snap, dry_run=False, runner=fake_runner,
        )
        self.assertEqual(closed, [])
        self.assertTrue(wt_reopened.is_dir())
        reclaimed = {Path(w["worktree"]).name for w in gc_res["reclaimed_worktrees"]}
        self.assertNotIn(g_reopened, reclaimed)

    def test_squash_merged_and_zero_diff_retro_reclaimed_while_unpushed_post_done_superseded_and_symlinks_preserved(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        remote_bare = dev_root.parent / "remotes" / "user-skills.git"
        wt_root = dev_root / "worktrees"

        # 1) Patch-equivalent squash-merged branch in git (`git cherry` == `- `) -> RECLAIM via git_gc.is_merged
        wt_cherry = wt_root / "goal-cherry-squashed"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/cherry-squashed", str(wt_cherry), "main"])
        (wt_cherry / "cherry.txt").write_text("squash content\n", encoding="utf-8")
        _git(["git", "-C", str(wt_cherry), "add", "cherry.txt"])
        _git(["git", "-C", str(wt_cherry), "commit", "-qm", "feat: cherry item"])
        # Simulate GitHub Squash-Merge on main with a brand-new commit SHA
        (repo_dir / "cherry.txt").write_text("squash content\n", encoding="utf-8")
        _git(["git", "-C", str(repo_dir), "add", "cherry.txt"])
        _git(["git", "-C", str(repo_dir), "commit", "-qm", "feat: cherry item (#99)"])
        _git(["git", "-C", str(repo_dir), "push", "-q", "origin", "main"])
        git_gc_mod = patrol._load_git_gc()
        self.assertTrue(
            git_gc_mod.is_merged(
                repo_dir, branch="feat/cherry-squashed",
                runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "[]", "") if list(cmd)[:3] == ["gh", "pr", "list"] else _git(cmd, check=kw.get("check", True)),
            )
        )

        # 2) Multi-commit squash-merged Goal with ledger EVT=PR_MERGED + EVT=GOAL_DONE (not patch-single-commit) -> RECLAIM
        wt_multi_sq = wt_root / "goal-multi-squash"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/multi-squash", str(wt_multi_sq), "main"])
        (wt_multi_sq / "part1.txt").write_text("p1\n", encoding="utf-8")
        _git(["git", "-C", str(wt_multi_sq), "add", "part1.txt"])
        _git(["git", "-C", str(wt_multi_sq), "commit", "-qm", "part 1"])
        (wt_multi_sq / "part2.txt").write_text("p2\n", encoding="utf-8")
        _git(["git", "-C", str(wt_multi_sq), "add", "part2.txt"])
        _git(["git", "-C", str(wt_multi_sq), "commit", "-qm", "part 2"])
        (handoff_root / "goal-multi-squash").mkdir()
        (handoff_root / "goal-multi-squash" / "ledger.md").write_text(
            "# Goal: goal-multi-squash\n## Events\n"
            "- 2029-12-05T20:00:00+08:00 | EVT=PR_MERGED | id=E1 | note=PR_MERGED #101 squash-merged\n"
            "- 2029-12-05T20:01:00+08:00 | EVT=GOAL_DONE | id=E2 | note=done\n",
            encoding="utf-8",
        )

        # 3) Completed 0-diff `skill-retro-*` worktree (`HEALTHY_NO_ISSUES`, 0 commits ahead of origin/main) -> RECLAIM
        wt_retro_zero = wt_root / "skill-retro-demo"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "skill-retro-demo", str(wt_retro_zero), "main"])
        (handoff_root / "skill-retro-demo").mkdir()
        (handoff_root / "skill-retro-demo" / "ledger.md").write_text(
            "# Goal: skill-retro-demo\n## Events\n"
            "- 2029-12-05T06:00:00+08:00 | EVT=GOAL_DONE | id=E1 | status=HEALTHY_NO_ISSUES | note=clean\n",
            encoding="utf-8",
        )

        # 4) Unpushed local commit with `no push or PR` in ledger -> PRESERVE
        wt_nopush = wt_root / "agent-retro-nopush"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "agent-retro-nopush", str(wt_nopush), "main"])
        (wt_nopush / "local_only.py").write_text("x = 1\n", encoding="utf-8")
        _git(["git", "-C", str(wt_nopush), "add", "local_only.py"])
        _git(["git", "-C", str(wt_nopush), "commit", "-qm", "local lock"])
        (handoff_root / "agent-retro-nopush").mkdir()
        (handoff_root / "agent-retro-nopush" / "ledger.md").write_text(
            "# Goal: agent-retro-nopush\n## Events\n"
            "- 2029-12-05T06:00:00+08:00 | EVT=GOAL_DONE | id=E1 | note=FIXED_AND_MERGED; no push or PR per owner instruction\n",
            encoding="utf-8",
        )

        # 5) Post-GOAL_DONE commit (commit timestamp newer than goal_done_epoch + 300) -> PRESERVE
        wt_post_commit = wt_root / "goal-post-done-commit"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/post-done-commit", str(wt_post_commit), "main"])
        (wt_post_commit / "after.py").write_text("y = 2\n", encoding="utf-8")
        _git(["git", "-C", str(wt_post_commit), "add", "after.py"])
        _git(["git", "-C", str(wt_post_commit), "commit", "-qm", "new work after done"])
        (handoff_root / "goal-post-done-commit").mkdir()
        (handoff_root / "goal-post-done-commit" / "ledger.md").write_text(
            "# Goal: goal-post-done-commit\n## Events\n"
            "- 2020-01-01T00:00:00+08:00 | EVT=PR_MERGED | id=E1 | note=PR_MERGED #12\n"
            "- 2020-01-01T00:01:00+08:00 | EVT=GOAL_DONE | id=E2 | note=done long ago\n",
            encoding="utf-8",
        )

        # 6) Superseded unmerged Goal (`EVT=GOAL_SUPERSEDED` / `closed unmerged`) with unmerged commit -> PRESERVE
        wt_sup = wt_root / "goal-superseded-unmerged"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/superseded", str(wt_sup), "main"])
        (wt_sup / "abandoned.py").write_text("z = 3\n", encoding="utf-8")
        _git(["git", "-C", str(wt_sup), "add", "abandoned.py"])
        _git(["git", "-C", str(wt_sup), "commit", "-qm", "abandoned work"])
        (handoff_root / "goal-superseded-unmerged").mkdir()
        (handoff_root / "goal-superseded-unmerged" / "ledger.md").write_text(
            "# Goal: goal-superseded-unmerged\n## Events\n"
            "- 2029-12-05T13:00:00+08:00 | EVT=GOAL_SUPERSEDED | id=E1 | note=PR #525 closed unmerged\n"
            "- 2029-12-05T13:00:01+08:00 | EVT=GOAL_DONE | id=E2 | note=outcome=superseded\n",
            encoding="utf-8",
        )

        # 7) Symlink in worktrees (`shared-design-system`) -> PRESERVE
        sds_target = dev_root / "shared-design-system"
        sds_target.mkdir()
        sds_link = wt_root / "shared-design-system"
        sds_link.symlink_to(sds_target)

        def fake_runner(cmd, *, cwd=None, check=False):
            if list(cmd)[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(list(cmd), 0, "[]", "")
            if list(cmd)[:3] in (["herdr", "pane", "close"], ["herdr", "workspace", "close"]):
                return subprocess.CompletedProcess(list(cmd), 0, "{}", "")
            return _git(cmd, cwd=cwd, check=check)

        gc_res = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json={"workspaces": [], "agents": []},
            dry_run=False, runner=fake_runner, merge_checker=None,
        )
        reclaimed = {Path(w["worktree"]).name for w in gc_res["reclaimed_worktrees"]}
        self.assertTrue({"goal-cherry-squashed", "goal-multi-squash", "skill-retro-demo"} <= reclaimed)
        self.assertFalse(wt_cherry.exists())
        self.assertFalse(wt_multi_sq.exists())
        self.assertFalse(wt_retro_zero.exists())

        # Preserved counter-cases MUST remain intact
        self.assertTrue(wt_nopush.is_dir())
        self.assertTrue(wt_post_commit.is_dir())
        self.assertTrue(wt_sup.is_dir())
        self.assertTrue(sds_link.is_symlink() and sds_target.is_dir())

    def test_orphan_goal_steering_process_reclaimed_only_for_old_completed_non_protected_goals(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        (handoff_root / "goal-active").mkdir()
        (handoff_root / "goal-active" / "ledger.md").write_text(
            "# Goal: goal-active\nstatus: in_progress\n## Events\n- 2026-12-05T10:00:00+08:00 | EVT=DISPATCHED | id=E1\n",
            encoding="utf-8",
        )
        herdr_snap = {
            "workspaces": [{"workspace_id": "w2J", "label": "大总管"}],
            "agents": [{"pane_id": "w2J:p1", "workspace_id": "w2J", "tty": "ttys001", "agent_status": "idle"}],
        }
        ps_table = "\n".join([
            f"  50001 02:00:00 ttys031 copilot --allow-all --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  50002    15:00 ttys032 copilot --allow-all --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  50003 03:00:00 ttys033 copilot --allow-all --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-active",
            f"  50004 04:00:00 ttys001 copilot --allow-all --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
        ])

        def fake_ps(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:2] == ["ps", "-axo"]:
                return subprocess.CompletedProcess(c, 0, ps_table, "")
            if c[:2] == ["ps", "-p"]:
                pid_arg = c[2]
                env_str = "HERDR_WORKSPACE_ID=w2J HERDR_PANE_ID=w2J:p1" if pid_arg == "50004" else f"HERDR_WORKSPACE_ID=wZ{pid_arg[-1]} HERDR_PANE_ID=wZ{pid_arg[-1]}:p1"
                return subprocess.CompletedProcess(c, 0, env_str, "")
            if c[0] == "lsof":
                return subprocess.CompletedProcess(c, 0, "p50001\nn/tmp\n", "")
            return subprocess.CompletedProcess(c, 0, "", "")

        killed: list[tuple[int, int]] = []
        dry = patrol.reclaim_orphan_goal_processes(
            handoff_root=handoff_root, herdr_json=herdr_snap, dry_run=True,
            runner=fake_ps, ps_runner=fake_ps, kill_fn=lambda pid, sig: killed.append((pid, sig)),
        )
        self.assertEqual([r["pid"] for r in dry], [50001])
        self.assertEqual(killed, [])

        live = patrol.reclaim_orphan_goal_processes(
            handoff_root=handoff_root, herdr_json=herdr_snap, dry_run=False,
            runner=fake_ps, ps_runner=fake_ps, kill_fn=lambda pid, sig: killed.append((pid, sig)),
        )
        self.assertEqual([r["pid"] for r in live], [50001])
        self.assertEqual(len(killed), 1)
        self.assertEqual(killed[0][0], 50001)

    def test_v3_adversarial_counter_cases_f1_to_f6(self):
        holder, dev_root, handoff_root = self._build_fixture_env()
        self.addCleanup(holder.cleanup)
        repo_dir = dev_root / "user-skills"
        wt_root = dev_root / "worktrees"

        # F1: Reopened Goal whose old feature branch is patch-equivalent to a squash commit on main -> MUST PRESERVE!
        g_reop = "goal-reopened-patch-eq"
        wt_reop = wt_root / g_reop
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_reop}", str(wt_reop), "main"])
        (wt_reop / "reop.txt").write_text("squash v1\n", encoding="utf-8")
        _git(["git", "-C", str(wt_reop), "add", "reop.txt"])
        _git(["git", "-C", str(wt_reop), "commit", "-qm", "feat: reop v1"])
        (repo_dir / "reop.txt").write_text("squash v1\n", encoding="utf-8")
        _git(["git", "-C", str(repo_dir), "add", "reop.txt"])
        _git(["git", "-C", str(repo_dir), "commit", "-qm", "feat: reop v1 (#201)"])
        _git(["git", "-C", str(repo_dir), "push", "-q", "origin", "main"])
        (handoff_root / g_reop).mkdir()
        (handoff_root / g_reop / "ledger.md").write_text(
            f"# Goal: {g_reop}\n## Events\n"
            "- 2026-12-04T07:00:00+08:00 | EVT=GOAL_DONE | id=E1 | status=FIXED_AND_MERGED\n"
            "- 2026-12-05T08:00:00+08:00 | EVT=DISPATCHED | id=E2 | task=TK2 | note=reopened\n",
            encoding="utf-8",
        )

        # F2: Non-monotonic commit timestamps (newer 2026 parent + backdated 2019 tip) after 2020 GOAL_DONE -> MUST PRESERVE!
        g_backdate = "goal-nonmonotonic-backdate"
        wt_backdate = wt_root / g_backdate
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_backdate}", str(wt_backdate), "main"])
        (wt_backdate / "newer_parent.txt").write_text("new unmerged\n", encoding="utf-8")
        _git(["git", "-C", str(wt_backdate), "add", "newer_parent.txt"])
        _git(["git", "-C", str(wt_backdate), "commit", "-qm", "newer parent"])
        (wt_backdate / "backdated_tip.txt").write_text("backdated\n", encoding="utf-8")
        _git(["git", "-C", str(wt_backdate), "add", "backdated_tip.txt"])
        back_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        back_env["GIT_AUTHOR_DATE"] = "2019-01-01T00:00:00+00:00"
        back_env["GIT_COMMITTER_DATE"] = "2019-01-01T00:00:00+00:00"
        subprocess.run(["git", "-C", str(wt_backdate), "commit", "-qm", "backdated tip"], env=back_env, check=True, capture_output=True)
        (handoff_root / g_backdate).mkdir()
        (handoff_root / g_backdate / "ledger.md").write_text(
            f"# Goal: {g_backdate}\n## Events\n"
            "- 2020-01-02T00:00:00+00:00 | EVT=PR_MERGED | id=E1 | note=PR_MERGED #50\n"
            "- 2020-01-02T00:01:00+00:00 | EVT=GOAL_DONE | id=E2 | note=done\n",
            encoding="utf-8",
        )

        # F3: Historical MERGED PR on same branch name + newer unpushed local commit after GOAL_DONE -> MUST PRESERVE!
        g_hist_pr = "goal-historical-pr-new-commit"
        wt_hist_pr = wt_root / g_hist_pr
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_hist_pr}", str(wt_hist_pr), "main"])
        (wt_hist_pr / "post_pr.txt").write_text("new local work\n", encoding="utf-8")
        _git(["git", "-C", str(wt_hist_pr), "add", "post_pr.txt"])
        _git(["git", "-C", str(wt_hist_pr), "commit", "-qm", "post-PR commit"])
        (handoff_root / g_hist_pr).mkdir()
        (handoff_root / g_hist_pr / "ledger.md").write_text(
            f"# Goal: {g_hist_pr}\n## Events\n"
            "- 2020-01-02T00:00:00+00:00 | EVT=GOAL_DONE | id=E1 | note=merged old PR\n",
            encoding="utf-8",
        )

        def f123_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] in (["herdr", "pane", "close"], ["herdr", "workspace", "close"]):
                return subprocess.CompletedProcess(c, 0, "{}", "")
            if c[:3] == ["gh", "pr", "list"]:
                if f"feat/{g_hist_pr}" in c:
                    return subprocess.CompletedProcess(c, 0, '[{"number":12,"state":"MERGED","mergedAt":"2020-01-02T00:00:00Z","headRefOid":"0000000000000000000000000000000000000001"}]', "")
                return subprocess.CompletedProcess(c, 0, "[]", "")
            return _git(c, cwd=cwd, check=check)

        gc_res = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json={"workspaces": [], "agents": []},
            dry_run=False, runner=f123_runner, merge_checker=None,
        )
        reclaimed = {Path(w["worktree"]).name for w in gc_res["reclaimed_worktrees"]}
        self.assertNotIn(g_reop, reclaimed)
        self.assertNotIn(g_backdate, reclaimed)
        self.assertNotIn(g_hist_pr, reclaimed)
        self.assertTrue(wt_reop.is_dir())
        self.assertTrue(wt_backdate.is_dir())
        self.assertTrue(wt_hist_pr.is_dir())

        # F4: Wildcard `-m2-` including embedded `personal-m2` (`hub-personal-m2-writer-r1`) -> MUST BE PROTECTED!
        self.assertTrue(patrol._is_m2_agent_name("hub-personal-m2-writer-r1"))
        pane_scan = patrol.scan_herdr_panes(
            handoff_root=handoff_root,
            herdr_json={
                "workspaces": [{"workspace_id": "wMP", "label": "goal-clean-merged"}],
                "agents": [{"pane_id": "wMP:p1", "workspace_id": "wMP", "name": "hub-personal-m2-writer-r1", "agent_status": "idle", "cwd": str(dev_root / "worktrees" / "goal-clean-merged")}],
            },
        )
        self.assertEqual(pane_scan["reclaimable_panes"], [])
        self.assertEqual(pane_scan["protected_count"], 1)

        # F5 & R3-F1: Only exact `copilot` / `github-copilot-cli` argv0 accepted; shell wrappers & ALL `node ... cli.js` rejected!
        ps_wrappers = "\n".join([
            f"  60001 02:00:00 ttys041 /bin/zsh -c echo copilot --model magpie/group/steering --add-dir {handoff_root}/goal-clean-merged",
            f"  60002 02:00:00 ttys042 rg copilot --model magpie/group/steering {handoff_root}/goal-clean-merged",
            f"  60003 02:00:00 ttys043 copilot --model gemini-4-argon --prompt group/steering --add-dir {handoff_root}/goal-clean-merged",
            f"  60004 02:00:00 ttys044 /opt/homebrew/bin/copilot --model magpie/group/steering --add-dir {handoff_root}/goal-clean-merged",
            f"  60005 02:00:00 ttys045 node /tmp/github-copilot-dashboard/cli.js --model magpie/group/steering --add-dir {handoff_root}/goal-clean-merged",
        ])

        def fake_ps_f5(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:2] == ["ps", "-axo"]:
                return subprocess.CompletedProcess(c, 0, ps_wrappers, "")
            if c[:2] == ["ps", "-p"]:
                return subprocess.CompletedProcess(c, 0, "HERDR_WORKSPACE_ID=wZ9 HERDR_PANE_ID=wZ9:p1", "")
            if c[0] == "lsof":
                return subprocess.CompletedProcess(c, 0, "p60004\nn/tmp\n", "")
            return subprocess.CompletedProcess(c, 0, "", "")

        killed_f5: list[int] = []
        res_f5 = patrol.reclaim_orphan_goal_processes(
            handoff_root=handoff_root, herdr_json={"workspaces": [], "agents": []}, dry_run=False,
            runner=fake_ps_f5, ps_runner=fake_ps_f5, kill_fn=lambda pid, _sig: killed_f5.append(pid),
        )
        self.assertEqual([r["pid"] for r in res_f5], [60004])
        self.assertEqual(killed_f5, [60004])

        # R2-F1 / R3-F2: Standalone `side.txt` commit on main + separate `main_extra.txt` commit -> `git cherry origin/main feature` emits `- <sha>`,
        # while merge commit introduces `resolution-only.txt` -> `is_merged` MUST be False and worktree MUST be preserved!
        g_mrg_res = "goal-merge-resolution-only"
        wt_mrg_res = wt_root / g_mrg_res
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_mrg_res}", str(wt_mrg_res), "main"])
        (wt_mrg_res / "side.txt").write_text("side patch\n", encoding="utf-8")
        _git(["git", "-C", str(wt_mrg_res), "add", "side.txt"])
        _git(["git", "-C", str(wt_mrg_res), "commit", "-qm", "feat: side patch on feature"])
        wt_side = wt_root / "side-merge-branch"
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", "feat/side-merge", str(wt_side), "main"])
        (wt_side / "main_extra.txt").write_text("main extra\n", encoding="utf-8")
        _git(["git", "-C", str(wt_side), "add", "main_extra.txt"])
        _git(["git", "-C", str(wt_side), "commit", "-qm", "feat: main extra on side"])
        _git(["git", "-C", str(wt_mrg_res), "merge", "--no-ff", "--no-commit", "feat/side-merge"])
        (wt_mrg_res / "resolution-only.txt").write_text("unique unmerged resolution\n", encoding="utf-8")
        _git(["git", "-C", str(wt_mrg_res), "add", "resolution-only.txt"])
        _git(["git", "-C", str(wt_mrg_res), "commit", "-qm", "Merge side-merge with unique resolution"])
        _git(["git", "-C", str(repo_dir), "worktree", "remove", str(wt_side)])
        _git(["git", "-C", str(repo_dir), "branch", "-D", "feat/side-merge"])
        (repo_dir / "side.txt").write_text("side patch\n", encoding="utf-8")
        _git(["git", "-C", str(repo_dir), "add", "side.txt"])
        _git(["git", "-C", str(repo_dir), "commit", "-qm", "feat: side patch (#301)"])
        (repo_dir / "main_extra.txt").write_text("main extra\n", encoding="utf-8")
        _git(["git", "-C", str(repo_dir), "add", "main_extra.txt"])
        _git(["git", "-C", str(repo_dir), "commit", "-qm", "feat: main extra (#302)"])
        _git(["git", "-C", str(repo_dir), "push", "-q", "origin", "main"])
        cherry_pre = _git(["git", "-C", str(repo_dir), "cherry", "origin/main", f"feat/{g_mrg_res}"])
        cherry_lines = [ln.strip() for ln in cherry_pre.stdout.splitlines() if ln.strip()]
        self.assertTrue(cherry_lines and all(ln.startswith("- ") for ln in cherry_lines), cherry_lines)
        diff_pre = _git(["git", "-C", str(repo_dir), "diff", "--name-only", "origin/main", f"feat/{g_mrg_res}"])
        self.assertIn("resolution-only.txt", diff_pre.stdout)
        (handoff_root / g_mrg_res).mkdir()
        (handoff_root / g_mrg_res / "ledger.md").write_text(
            f"# Goal: {g_mrg_res}\n## Events\n"
            "- 2029-12-05T15:00:00+08:00 | EVT=GOAL_SUPERSEDED | id=E1 | note=closed unmerged\n",
            encoding="utf-8",
        )
        git_gc_mod = patrol._load_git_gc()
        self.assertFalse(git_gc_mod._is_patch_equivalent_merged(repo_dir, f"feat/{g_mrg_res}"))
        self.assertFalse(
            git_gc_mod.is_merged(
                repo_dir, branch=f"feat/{g_mrg_res}",
                runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "[]", "") if list(cmd)[:3] == ["gh", "pr", "list"] else _git(cmd, check=kw.get("check", True)),
            )
        )

        # R2-F2 / R3-F1: Accept ONLY `copilot` / `github-copilot-cli`; reject ALL `node ... cli.js` including github-copilot-* substrings!
        self.assertFalse(patrol._is_copilot_steering_command("/usr/local/bin/node /tmp/unrelated-tool/cli.js --model magpie/group/steering")[0])
        self.assertFalse(patrol._is_copilot_steering_command("/usr/local/bin/node /tmp/github-copilot-dashboard/cli.js --model magpie/group/steering")[0])
        self.assertTrue(patrol._is_copilot_steering_command("/opt/homebrew/bin/copilot --model magpie/group/steering")[0])
        self.assertTrue(patrol._is_copilot_steering_command("/usr/local/bin/github-copilot-cli --model group/steering")[0])

        # R2-F3: Duplicate short `-tl-` pane in a reopened Goal (`goal_done == False`) -> MUST NOT be marked reclaimable!
        pane_r2f3 = patrol.scan_herdr_panes(
            handoff_root=handoff_root,
            herdr_json={
                "workspaces": [{"workspace_id": "wRP", "label": g_reop}],
                "agents": [
                    {"pane_id": "wRP:p1", "workspace_id": "wRP", "name": f"{g_reop}-tl-r1", "agent_status": "working", "cwd": str(wt_reop)},
                    {"pane_id": "wRP:p2", "workspace_id": "wRP", "name": f"{g_reop}-tl-r1", "agent_status": "idle", "cwd": str(wt_reop)},
                ],
            },
        )
        self.assertEqual(pane_r2f3["reclaimable_panes"], [])

        # R2-F4: Post-GOAL_DONE commit merged ONLY into unpublished local main (ahead of origin/main) -> MUST PRESERVE!
        g_unpub = "goal-post-done-local-head-only"
        wt_unpub = wt_root / g_unpub
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_unpub}", str(wt_unpub), "main"])
        (wt_unpub / "local_unpub.txt").write_text("unpushed post-done\n", encoding="utf-8")
        _git(["git", "-C", str(wt_unpub), "add", "local_unpub.txt"])
        _git(["git", "-C", str(wt_unpub), "commit", "-qm", "post-done local commit"])
        _git(["git", "-C", str(repo_dir), "merge", "--no-ff", "-qm", "local unpublished merge", f"feat/{g_unpub}"])
        (handoff_root / g_unpub).mkdir()
        (handoff_root / g_unpub / "ledger.md").write_text(
            f"# Goal: {g_unpub}\n## Events\n"
            "- 2020-01-02T00:00:00+00:00 | EVT=GOAL_DONE | id=E1 | note=no push or PR\n",
            encoding="utf-8",
        )

        # R3-F3: Historical `EVT=PR_OPEN | note=unmerged` followed by `EVT=PR_MERGED` + `EVT=GOAL_DONE` -> MUST RECLAIM!
        g_hist_unm = "goal-hist-unmerged-then-merged"
        wt_hist_unm = wt_root / g_hist_unm
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_hist_unm}", str(wt_hist_unm), "origin/main"])
        (wt_hist_unm / "hist_sq.txt").write_text("squash merged later\n", encoding="utf-8")
        _git(["git", "-C", str(wt_hist_unm), "add", "hist_sq.txt"])
        _git(["git", "-C", str(wt_hist_unm), "commit", "-qm", "feat: hist sq"])
        hist_tip_sha = _git(["git", "-C", str(wt_hist_unm), "rev-parse", "HEAD"]).stdout.strip()
        (handoff_root / g_hist_unm).mkdir()
        (handoff_root / g_hist_unm / "ledger.md").write_text(
            f"# Goal: {g_hist_unm}\n## Events\n"
            "- 2029-12-05T10:00:00+08:00 | EVT=PR_OPEN | id=E1 | note=unmerged\n"
            "- 2029-12-05T10:15:00+08:00 | EVT=PR_MERGED | id=E2 | note=PR_MERGED #404 squash-merged\n"
            "- 2029-12-05T10:16:00+08:00 | EVT=GOAL_DONE | id=E3 | note=done\n",
            encoding="utf-8",
        )

        def r3_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] in (["herdr", "pane", "close"], ["herdr", "workspace", "close"]):
                return subprocess.CompletedProcess(c, 0, "{}", "")
            if c[:3] == ["herdr", "pane", "list"]:
                return subprocess.CompletedProcess(c, 0, '{"panes":[]}', "")
            if c[:3] == ["gh", "pr", "list"]:
                if f"feat/{g_hist_unm}" in c:
                    return subprocess.CompletedProcess(c, 0, json.dumps([{"number": 404, "state": "MERGED", "mergedAt": "2029-12-05T02:15:00Z", "headRefOid": hist_tip_sha}]), "")
                return f123_runner(c, cwd=cwd, check=check)
            return _git(c, cwd=cwd, check=check)

        # R4-F1 & R5-F1: Dot-bearing active Goal slug (`release.v2`) vs completed prefix (`release`) on BOTH cwd and title-only routes -> MUST NOT close!
        (handoff_root / "release").mkdir()
        (handoff_root / "release" / "ledger.md").write_text("# Goal: release\n## Events\n- 2029-12-05T01:00:00+08:00 | EVT=GOAL_DONE | id=E1\n", encoding="utf-8")
        (handoff_root / "release.v2").mkdir()
        (handoff_root / "release.v2" / "ledger.md").write_text("# Goal: release.v2\n## Events\n- 2029-12-05T02:00:00+08:00 | EVT=DISPATCHED | id=E1\n", encoding="utf-8")
        dot_closed: list[str] = []

        def dot_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] == ["herdr", "pane", "close"]:
                dot_closed.append(c[3])
                return subprocess.CompletedProcess(c, 0, "{}", "")
            return r3_runner(c, cwd=cwd, check=check)

        patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",),
            herdr_json={
                "workspaces": [{"workspace_id": "wRV2", "label": "scratch"}, {"workspace_id": "wRV3", "label": "scratch"}],
                "agents": [
                    {"pane_id": "wRV2:p1", "workspace_id": "wRV2", "name": "worker-writer-r1", "agent_status": "idle", "cwd": f"{dev_root}/worktrees/release.v2"},
                    {"pane_id": "wRV3:p1", "workspace_id": "wRV3", "name": "worker-writer-r2", "agent_status": "idle", "cwd": str(repo_dir), "terminal_title": "Goal 'release.v2'"},
                ],
            },
            dry_run=False, runner=dot_runner, merge_checker=lambda _r, _b: False,
        )
        self.assertEqual(dot_closed, [])

        # R4-F2: Historical `EVT=PR_CLOSED | note=closed unmerged` followed by `status=FIXED_AND_MERGED` + `EVT=GOAL_DONE` (actual multi-commit squash on origin/main via separate clone, no gh PR) -> MUST RECLAIM!
        g_closed_then_fixed = "goal-closed-then-fixed-merged"
        wt_closed_then_fixed = wt_root / g_closed_then_fixed
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_closed_then_fixed}", str(wt_closed_then_fixed), "origin/main"])
        (wt_closed_then_fixed / "c1.txt").write_text("c1\n", encoding="utf-8")
        _git(["git", "-C", str(wt_closed_then_fixed), "add", "c1.txt"])
        _git(["git", "-C", str(wt_closed_then_fixed), "commit", "-qm", "c1"])
        (wt_closed_then_fixed / "c2.txt").write_text("c2\n", encoding="utf-8")
        _git(["git", "-C", str(wt_closed_then_fixed), "add", "c2.txt"])
        _git(["git", "-C", str(wt_closed_then_fixed), "commit", "-qm", "c2"])
        sq_clone = dev_root.parent / "sq-clone"
        _git(["git", "clone", "-q", str(dev_root.parent / "remotes" / "user-skills.git"), str(sq_clone)])
        _git(["git", "-C", str(sq_clone), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(sq_clone), "config", "user.name", "Test"])
        (sq_clone / "c1.txt").write_text("c1\n", encoding="utf-8")
        (sq_clone / "c2.txt").write_text("c2\n", encoding="utf-8")
        _git(["git", "-C", str(sq_clone), "add", "c1.txt", "c2.txt"])
        _git(["git", "-C", str(sq_clone), "commit", "-qm", "feat: squash c1 + c2 (#11)"])
        _git(["git", "-C", str(sq_clone), "push", "-q", "origin", "main"])
        _git(["git", "-C", str(repo_dir), "fetch", "-q", "origin"])
        (handoff_root / g_closed_then_fixed).mkdir()
        (handoff_root / g_closed_then_fixed / "ledger.md").write_text(
            f"# Goal: {g_closed_then_fixed}\n## Events\n"
            "- 2029-12-05T09:00:00+08:00 | EVT=PR_CLOSED | id=E1 | note=PR #10 closed unmerged\n"
            "- 2029-12-05T10:20:00+08:00 | EVT=GOAL_DONE | id=E2 | status=FIXED_AND_MERGED | note=landed in #11\n",
            encoding="utf-8",
        )

        # R5-F2 & R6-F1: Two completed cycles where Cycle 1 had `EVT=GOAL_DONE` + backfilled `EVT=PR_MERGED` before `EVT=DISPATCHED` of Cycle 2,
        # and Cycle 2 committed unmerged `c2` and finished `EVT=GOAL_DONE | status=done` without integration -> MUST PRESERVE worktree and local branch!
        g_two_cyc = "goal-two-cycles-unmerged-second"
        wt_two_cyc = wt_root / g_two_cyc
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_two_cyc}", str(wt_two_cyc), "origin/main"])
        (wt_two_cyc / "cycle2_unmerged.txt").write_text("unmerged cycle 2 work\n", encoding="utf-8")
        _git(["git", "-C", str(wt_two_cyc), "add", "cycle2_unmerged.txt"])
        _git(["git", "-C", str(wt_two_cyc), "commit", "-qm", "feat: cycle 2 local commit"])
        (handoff_root / g_two_cyc).mkdir()
        (handoff_root / g_two_cyc / "ledger.md").write_text(
            f"# Goal: {g_two_cyc}\n## Events\n"
            "- 2020-01-01T10:00:00+08:00 | EVT=GOAL_DONE | id=E1 | status=FIXED_AND_MERGED\n"
            "- 2020-01-01T10:05:00+08:00 | EVT=PR_MERGED | id=E1b | task=TK1 | note=backfill receipt for cycle 1\n"
            "- 2029-12-05T09:00:00+08:00 | EVT=DISPATCHED | id=E2 | task=TK2\n"
            "- 2029-12-05T10:30:00+08:00 | EVT=GOAL_DONE | id=E3 | status=done | note=local checks finished\n",
            encoding="utf-8",
        )

        # R6-F2 & R7-F1: Fail closed when per-PID `ps -E` fails/times out, omits `HERDR_PANE_ID`, or has conflicting command+env `HERDR_*` IDs!
        ps_fail_closed = "\n".join([
            f"  61001 02:00:00 ttys091 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  61002 02:00:00 ttys092 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  61003 02:00:00 ttys093 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  61004 02:00:00 ttys094 copilot --model magpie/group/steering --prompt \"Historical HERDR_WORKSPACE_ID=wZ9 HERDR_PANE_ID=wZ9:p1 old\" --add-dir {dev_root}/worktrees/goal-clean-merged",
        ])

        def fake_ps_r6f2(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:2] == ["ps", "-axo"]:
                return subprocess.CompletedProcess(c, 0, ps_fail_closed, "")
            if c[:2] == ["ps", "-p"]:
                if c[2] == "61001":
                    return subprocess.CompletedProcess(c, 124, "", "command timed out")
                if c[2] == "61002":
                    return subprocess.CompletedProcess(c, 0, "PATH=/usr/bin", "")
                if c[2] == "61004":
                    return subprocess.CompletedProcess(
                        c, 0,
                        f"copilot --model magpie/group/steering --prompt \"Historical HERDR_WORKSPACE_ID=wZ9 HERDR_PANE_ID=wZ9:p1 old\" --add-dir {dev_root}/worktrees/goal-clean-merged PATH=/usr/bin HERDR_WORKSPACE_ID=w1 HERDR_PANE_ID=w1:p1",
                        "",
                    )
                return subprocess.CompletedProcess(
                    c, 0,
                    f"copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged PATH=/usr/bin HERDR_WORKSPACE_ID=wZ9 HERDR_PANE_ID=wZ9:p1",
                    "",
                )
            if c[0] == "lsof":
                return subprocess.CompletedProcess(c, 0, f"p{c[3]}\nn/tmp\n", "")
            return subprocess.CompletedProcess(c, 0, "", "")

        killed_r6f2: list[int] = []
        patrol.reclaim_orphan_goal_processes(
            handoff_root=handoff_root,
            herdr_json={
                "workspaces": [{"workspace_id": "w1", "label": "Owner"}, {"workspace_id": "wAct", "label": "release.v2"}],
                "agents": [
                    {"pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle"},
                    {"pane_id": "wAct:p1", "workspace_id": "wAct", "name": "release-v2-tl-r1", "agent_status": "idle", "cwd": f"{dev_root}/worktrees/release.v2"},
                ],
            },
            dry_run=False, runner=fake_ps_r6f2, ps_runner=fake_ps_r6f2, kill_fn=lambda pid, _sig: killed_r6f2.append(pid),
        )
        self.assertEqual(killed_r6f2, [61003])

        # R8-F1 & R9-F1: Abort process reclamation whenever Herdr workspace/agent census times out, returns malformed JSON,
        # or returns syntactically valid JSON with missing/null/corrupt schema (`{}`, `{"agents":null}`, `[null]`, `{}` workspace list),
        # while also proving valid active M1 / protected M2 censuses preserve their PIDs and valid empty census reclaims detached completed Goal PID!
        ps_r8 = "\n".join([
            f"  62001 02:00:00 ttys095 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  62002 02:00:00 ttys096 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
            f"  62003 02:00:00 ttys097 copilot --model magpie/group/steering --add-dir {dev_root}/worktrees/goal-clean-merged",
        ])

        def fake_ps_r8(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:2] == ["ps", "-axo"]:
                return subprocess.CompletedProcess(c, 0, ps_r8, "")
            if c[:2] == ["ps", "-p"]:
                env_id = {"62001": ("wAct", "wAct:p1"), "62002": ("wM2X", "wM2X:p1"), "62003": ("wDead", "wDead:p1")}[c[2]]
                return subprocess.CompletedProcess(c, 0, f"copilot --model magpie/group/steering PATH=/usr/bin HERDR_WORKSPACE_ID={env_id[0]} HERDR_PANE_ID={env_id[1]}", "")
            if c[0] == "lsof":
                return subprocess.CompletedProcess(c, 0, f"p{c[3]}\nn/tmp\n", "")
            return subprocess.CompletedProcess(c, 0, "", "")

        valid_ws_out = json.dumps({"result": {"workspaces": [{"workspace_id": "wAct", "label": "release.v2"}, {"workspace_id": "wM2X", "label": "skills-hub"}]}})
        valid_ag_out = json.dumps({"result": {"agents": [
            {"pane_id": "wAct:p1", "workspace_id": "wAct", "name": "release-v2-tl-r1", "agent_status": "idle", "cwd": f"{dev_root}/worktrees/release.v2"},
            {"pane_id": "wM2X:p1", "workspace_id": "wM2X", "name": "m2-skills-hub-r1", "agent_status": "idle"},
        ]}})
        for bad_ws_proc, bad_ag_proc in (
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 124, "", "command timed out")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, "{not-json", "")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, "{}", "")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, '{"agents":null}', "")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, "[null]", "")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, '{"workspaces":[{}]}', ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, valid_ag_out, "")),
            # R10-F1: Non-string / container `pane_id` or `workspace_id` inside accepted mapping records -> MUST REJECT census!
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, valid_ws_out, ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, '{"agents":[{"pane_id":["wM2X:p1"],"workspace_id":"wM2X","name":"m2-skills-hub-r1","agent_status":"idle"}]}', "")),
            (subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, '{"workspaces":[{"workspace_id":["wM2X"],"label":"skills-hub"}]}', ""), subprocess.CompletedProcess(["herdr", "agent", "list"], 0, valid_ag_out, "")),
        ):
            killed_r8: list[int] = []

            def census_fail_runner(cmd, *, cwd=None, check=False, _bws=bad_ws_proc, _bag=bad_ag_proc):
                c = list(cmd)
                if c[:3] == ["herdr", "workspace", "list"]:
                    return _bws
                if c[:3] == ["herdr", "agent", "list"]:
                    return _bag
                return r3_runner(c, cwd=cwd, check=check)

            self.assertEqual(
                patrol.reclaim_orphan_goal_processes(
                    handoff_root=handoff_root, herdr_json=None, dry_run=False,
                    runner=census_fail_runner, ps_runner=fake_ps_r8, kill_fn=lambda pid, _sig: killed_r8.append(pid),
                ),
                [],
            )
            patrol.run_safe_gc(
                dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
                repos=("user-skills",), herdr_json=None, dry_run=False,
                runner=census_fail_runner, merge_checker=lambda _r, _b: False,
                ps_runner=fake_ps_r8, kill_fn=lambda pid, _sig: killed_r8.append(pid),
            )
            self.assertEqual(killed_r8, [])

        # Positive contrast with valid census (including padded `" wAct "` normalization): active M1 (62001) and M2 (62002) survive; only detached completed Goal (62003) is terminated!
        padded_ws_out = json.dumps({"result": {"workspaces": [{"workspace_id": " wAct ", "id": "wAct", "label": "release.v2"}, {"workspace_id": "wM2X", "label": "skills-hub"}]}})
        killed_valid_census: list[int] = []

        def census_ok_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] == ["herdr", "workspace", "list"]:
                return subprocess.CompletedProcess(c, 0, padded_ws_out, "")
            if c[:3] == ["herdr", "agent", "list"]:
                return subprocess.CompletedProcess(c, 0, valid_ag_out, "")
            return r3_runner(c, cwd=cwd, check=check)

        patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json=None, dry_run=False,
            runner=census_ok_runner, merge_checker=lambda _r, _b: False,
            ps_runner=fake_ps_r8, kill_fn=lambda pid, _sig: killed_valid_census.append(pid),
        )
        self.assertEqual(killed_valid_census, [62003])

        # R11-F1: Malformed primary `workspace_id: ["wAct"]` alongside secondary `id: "wAct"` (or conflicting aliases) -> MUST REJECT census!
        for bad_alias_ws in (
            '{"workspaces":[{"workspace_id":["wAct"],"id":"wAct","label":"release.v2"}]}',
            '{"workspaces":[{"workspace_id":"wAct","id":"wOther","label":"release.v2"}]}',
        ):
            killed_r11f1: list[int] = []
            self.assertEqual(
                patrol.reclaim_orphan_goal_processes(
                    handoff_root=handoff_root, herdr_json=None, dry_run=False,
                    runner=lambda cmd, _w=bad_alias_ws, **kw: subprocess.CompletedProcess(cmd, 0, _w if list(cmd)[:3] == ["herdr", "workspace", "list"] else valid_ag_out, ""),
                    ps_runner=fake_ps_r8, kill_fn=lambda pid, _sig: killed_r11f1.append(pid),
                ),
                [],
            )
            self.assertEqual(killed_r11f1, [])

        # R11-F2: Initial `herdr workspace list` timeout/malformed schema while `herdr agent list` returns short `-tl-` pane in Owner workspace -> MUST NOT close pane!
        for bad_init_ws in (
            subprocess.CompletedProcess(["herdr", "workspace", "list"], 124, "", "command timed out"),
            subprocess.CompletedProcess(["herdr", "workspace", "list"], 0, '{"workspaces":null}', ""),
        ):
            owner_pane_closes: list[str] = []

            def init_ws_fail_runner(cmd, *, cwd=None, check=False, _bw=bad_init_ws, _pc=owner_pane_closes):
                c = list(cmd)
                if c[:3] == ["herdr", "workspace", "list"]:
                    return _bw
                if c[:3] == ["herdr", "agent", "list"]:
                    return subprocess.CompletedProcess(c, 0, '{"agents":[{"pane_id":"wOwner:p1","workspace_id":"wOwner","name":"goal-clean-merged-tl-r1","agent_status":"idle"}]}', "")
                if c[:3] == ["herdr", "pane", "close"]:
                    _pc.append(c[3])
                    return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
                return r3_runner(c, cwd=cwd, check=check)

            patrol.run_safe_gc(
                dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
                repos=("user-skills",), herdr_json=None, dry_run=False,
                runner=init_ws_fail_runner, merge_checker=lambda _r, _b: False,
            )
            self.assertEqual(owner_pane_closes, [])

        # R10-F2: Mixed M1+M2 workspace (`wDone:p1` completed M1 + `wDone:p2` protected M2):
        # if post-close `herdr agent list` fails/malforms, workspace `wDone` MUST NOT be closed!
        # And when empty workspace lacks `pane_count`, `herdr pane list --workspace` must confirm 0 panes before closing!
        ws_mixed = json.dumps({"workspaces": [{"workspace_id": "wDone", "label": "goal-clean-merged"}]})
        ag_mixed_pre = json.dumps({"agents": [
            {"pane_id": "wDone:p1", "workspace_id": "wDone", "name": "clean-mrg-goal-tl-r1", "agent_status": "idle"},
            {"pane_id": "wDone:p2", "workspace_id": "wDone", "name": "m2-skills-hub-r1", "agent_status": "idle"},
        ]})
        for post_ag_proc in (
            subprocess.CompletedProcess(["herdr", "agent", "list"], 124, "", "command timed out"),
            subprocess.CompletedProcess(["herdr", "agent", "list"], 0, '{"agents":null}', ""),
        ):
            ws_closes_fail: list[str] = []
            pane_closed_flag = {"done": False}

            def mixed_ws_fail_runner(cmd, *, cwd=None, check=False, _post=post_ag_proc, _st=pane_closed_flag, _wc=ws_closes_fail):
                c = list(cmd)
                if c[:3] == ["herdr", "workspace", "list"]:
                    return subprocess.CompletedProcess(c, 0, ws_mixed, "")
                if c[:3] == ["herdr", "agent", "list"]:
                    return _post if _st["done"] else subprocess.CompletedProcess(c, 0, ag_mixed_pre, "")
                if c[:3] == ["herdr", "pane", "close"]:
                    _st["done"] = True
                    return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
                if c[:3] == ["herdr", "workspace", "close"]:
                    _wc.append(c[3])
                    return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
                return r3_runner(c, cwd=cwd, check=check)

            patrol.run_safe_gc(
                dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
                repos=("user-skills",), herdr_json=None, dry_run=False,
                runner=mixed_ws_fail_runner, merge_checker=lambda _r, _b: False,
            )
            self.assertEqual(ws_closes_fail, [])

        # Positive contrast for R10-F2: dedicated completed Goal workspace becomes genuinely empty (`agents:[]` + `panes:[]`) -> closed!
        ws_closes_ok: list[str] = []
        empty_state = {"done": False}

        def empty_ws_ok_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c[:3] == ["herdr", "workspace", "list"]:
                return subprocess.CompletedProcess(c, 0, ws_mixed, "")
            if c[:3] == ["herdr", "agent", "list"]:
                out = '{"agents":[]}' if empty_state["done"] else json.dumps({"agents": [{"pane_id": "wDone:p1", "workspace_id": "wDone", "name": "clean-mrg-goal-tl-r1", "agent_status": "idle"}]})
                return subprocess.CompletedProcess(c, 0, out, "")
            if c[:3] == ["herdr", "pane", "close"]:
                empty_state["done"] = True
                return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
            if c[:3] == ["herdr", "pane", "list"]:
                return subprocess.CompletedProcess(c, 0, '{"panes":[]}', "")
            if c[:3] == ["herdr", "workspace", "close"]:
                ws_closes_ok.append(c[3])
                return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
            return r3_runner(c, cwd=cwd, check=check)

        patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json=None, dry_run=False,
            runner=empty_ws_ok_runner, merge_checker=lambda _r, _b: False,
        )
        self.assertEqual(ws_closes_ok, ["wDone"])

        # R12-F1 & R13-F1: Missing `"workspaces"` key, unjoined `"workspaces":[]`, or missing `"label"` on workspace row MUST NOT authorize pane closure,
        # while joined `"label":"Owner"` protects `wOwner:p1` and joined dedicated completed-Goal workspace closes cleanly!
        for incomplete_herdr in (
            {"agents": [{"pane_id": "wOwner:p1", "workspace_id": "wOwner", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}]},
            {"workspaces": [], "agents": [{"pane_id": "wOwner:p1", "workspace_id": "wOwner", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}]},
            {"workspaces": [{"workspace_id": "wOwner"}], "agents": [{"pane_id": "wOwner:p1", "workspace_id": "wOwner", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}]},
            {"workspaces": [{"workspace_id": "wOwner", "label": "Owner"}], "agents": [{"pane_id": "wOwner:p1", "workspace_id": "wOwner", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}]},
        ):
            ag_only_closes: list[str] = []
            patrol.run_safe_gc(
                dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
                repos=("user-skills",), herdr_json=incomplete_herdr, dry_run=False,
                runner=lambda cmd, _ac=ag_only_closes, **kw: (_ac.append(cmd[3]) or subprocess.CompletedProcess(cmd, 0, "{}", "")) if list(cmd)[:3] == ["herdr", "pane", "close"] else r3_runner(cmd, **kw),
                merge_checker=lambda _r, _b: False,
            )
            self.assertEqual(ag_only_closes, [])

        joined_done_closes: list[str] = []
        patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",),
            herdr_json={"workspaces": [{"workspace_id": "wG1", "label": "goal-clean-merged"}], "agents": [{"pane_id": "wG1:p1", "workspace_id": "wG1", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}]},
            dry_run=False,
            runner=lambda cmd, **kw: (joined_done_closes.append(cmd[3]) or subprocess.CompletedProcess(cmd, 0, "{}", "")) if list(cmd)[:3] == ["herdr", "pane", "close"] else r3_runner(cmd, **kw),
            merge_checker=lambda _r, _b: False,
        )
        self.assertEqual(joined_done_closes, ["wG1:p1"])

        # R14-F1: Non-dry-run snapshot (`herdr_json`) workspace close MUST verify zero remaining panes via `herdr pane list --workspace`
        # so a remaining raw shell pane (`wRaw:p2` when `pane_count: 2` or `pane_count` omitted) prevents closing the workspace!
        raw_shell_snap = {
            "workspaces": [{"workspace_id": "wRaw", "label": "goal-clean-merged", "pane_count": 2}],
            "agents": [{"pane_id": "wRaw:p1", "workspace_id": "wRaw", "name": "goal-clean-merged-tl-r1", "agent_status": "idle"}],
        }
        for pane_ls_out, expected_ws_closes in (
            ('{"panes":[{"pane_id":"wRaw:p2"}]}', []),
            ('{"panes":[]}', ["wRaw"]),
        ):
            raw_pane_closes: list[str] = []
            raw_ws_closes: list[str] = []

            def raw_shell_runner(cmd, *, cwd=None, check=False, _pls=pane_ls_out, _pc=raw_pane_closes, _wc=raw_ws_closes):
                c = list(cmd)
                if c[:3] == ["herdr", "pane", "close"]:
                    _pc.append(c[3])
                    return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
                if c[:3] == ["herdr", "pane", "list"]:
                    return subprocess.CompletedProcess(c, 0, _pls, "")
                if c[:3] == ["herdr", "workspace", "close"]:
                    _wc.append(c[3])
                    return subprocess.CompletedProcess(c, 0, '{"ok":true}', "")
                return r3_runner(c, cwd=cwd, check=check)

            patrol.run_safe_gc(
                dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
                repos=("user-skills",), herdr_json=raw_shell_snap, dry_run=False,
                runner=raw_shell_runner, merge_checker=lambda _r, _b: False,
            )
            self.assertEqual(raw_pane_closes, ["wRaw:p1"])
            self.assertEqual(raw_ws_closes, expected_ws_closes)

        # R13-F2: Repeated `EVT=GOAL_DONE` confirmations in the same cycle (without an intervening reopening event) MUST retain `EVT=PR_MERGED` squash provenance!
        g_rep_done = "goal-repeated-done-squash"
        wt_rep_done = wt_root / g_rep_done
        base_rep = _git(["git", "-C", str(repo_dir), "rev-parse", "origin/main"]).stdout.strip()
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_rep_done}", str(wt_rep_done), base_rep])
        (wt_rep_done / "rep1.txt").write_text("rep1\n", encoding="utf-8")
        _git(["git", "-C", str(wt_rep_done), "add", "rep1.txt"])
        _git(["git", "-C", str(wt_rep_done), "commit", "-qm", "rep 1"])
        (wt_rep_done / "rep2.txt").write_text("rep2\n", encoding="utf-8")
        _git(["git", "-C", str(wt_rep_done), "add", "rep2.txt"])
        _git(["git", "-C", str(wt_rep_done), "commit", "-qm", "rep 2"])
        rep_clone = dev_root.parent / "rep-clone"
        _git(["git", "clone", "-q", str(dev_root.parent / "remotes" / "user-skills.git"), str(rep_clone)])
        _git(["git", "-C", str(rep_clone), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(rep_clone), "config", "user.name", "Test"])
        (rep_clone / "rep1.txt").write_text("rep1\n", encoding="utf-8")
        (rep_clone / "rep2.txt").write_text("rep2\n", encoding="utf-8")
        _git(["git", "-C", str(rep_clone), "add", "rep1.txt", "rep2.txt"])
        _git(["git", "-C", str(rep_clone), "commit", "-qm", "feat: squash rep1+rep2 (#601)"])
        _git(["git", "-C", str(rep_clone), "push", "-q", "origin", "main"])
        _git(["git", "-C", str(repo_dir), "fetch", "-q", "origin"])
        (handoff_root / g_rep_done).mkdir()
        (handoff_root / g_rep_done / "ledger.md").write_text(
            f"# Goal: {g_rep_done}\n## Events\n"
            "- 2029-12-05T12:00:00+08:00 | EVT=PR_MERGED | id=E1 | note=squash-merged\n"
            "- 2029-12-05T12:01:00+08:00 | EVT=GOAL_DONE | id=E2 | note=done\n"
            "- 2029-12-05T12:02:00+08:00 | EVT=GOAL_DONE | id=E3 | note=completion confirmed\n",
            encoding="utf-8",
        )

        # R12-F2: Unavailable live Herdr census (`124` timeout) MUST veto production patch-equivalent worktree reclamation (`merge_checker=None`),
        # whereas valid active `w1` cwd preserves it and valid detached empty census reclaims it!
        g_r12_cherry = "goal-r12-cherry-active"
        wt_r12_cherry = wt_root / g_r12_cherry
        base_r12 = _git(["git", "-C", str(repo_dir), "rev-parse", "origin/main"]).stdout.strip()
        _git(["git", "-C", str(repo_dir), "worktree", "add", "-q", "-b", f"feat/{g_r12_cherry}", str(wt_r12_cherry), base_r12])
        (wt_r12_cherry / "r12_sq.txt").write_text("r12 squash\n", encoding="utf-8")
        _git(["git", "-C", str(wt_r12_cherry), "add", "r12_sq.txt"])
        _git(["git", "-C", str(wt_r12_cherry), "commit", "-qm", "feat: r12 sq"])
        r12_clone = dev_root.parent / "r12-clone"
        _git(["git", "clone", "-q", str(dev_root.parent / "remotes" / "user-skills.git"), str(r12_clone)])
        _git(["git", "-C", str(r12_clone), "config", "user.email", "test@example.com"])
        _git(["git", "-C", str(r12_clone), "config", "user.name", "Test"])
        (r12_clone / "r12_sq.txt").write_text("r12 squash\n", encoding="utf-8")
        _git(["git", "-C", str(r12_clone), "add", "r12_sq.txt"])
        _git(["git", "-C", str(r12_clone), "commit", "-qm", "feat: r12 sq (#501)"])
        _git(["git", "-C", str(r12_clone), "push", "-q", "origin", "main"])
        _git(["git", "-C", str(repo_dir), "fetch", "-q", "origin"])
        (handoff_root / g_r12_cherry).mkdir()
        (handoff_root / g_r12_cherry / "ledger.md").write_text(
            f"# Goal: {g_r12_cherry}\n## Events\n- 2029-12-05T18:00:00+08:00 | EVT=GOAL_DONE | id=E1 | note=done\n",
            encoding="utf-8",
        )

        def r12_herdr_timeout_runner(cmd, *, cwd=None, check=False):
            c = list(cmd)
            if c and c[0] == "herdr":
                return subprocess.CompletedProcess(c, 124, "", "command timed out")
            return r3_runner(c, cwd=cwd, check=check)

        gc_r12_timeout = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json=None, dry_run=False,
            runner=r12_herdr_timeout_runner, merge_checker=None,
        )
        self.assertEqual(gc_r12_timeout["reclaimed_worktrees"], [])
        self.assertTrue(wt_r12_cherry.is_dir())

        # Positive contrast 1: Valid census with protected `w1` pane rooted in `wt_r12_cherry` preserves `wt_r12_cherry` (using a scoped merge_checker for non-r12 worktrees so `g_hist_unm` & `g_closed_then_fixed` stay untouched until final GC)!
        patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",),
            herdr_json={
                "workspaces": [{"workspace_id": "w1", "label": "Owner"}],
                "agents": [{"pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle", "cwd": str(wt_r12_cherry)}],
            },
            dry_run=False, runner=r3_runner,
            merge_checker=lambda r_dir, br: patrol._is_positively_merged(r_dir, wt_r12_cherry, br, ledgers=patrol._scan_handoff_ledgers(handoff_root), git_gc=git_gc_mod, runner=r3_runner) if br == f"feat/{g_r12_cherry}" else False,
        )
        self.assertTrue(wt_r12_cherry.is_dir())

        # Positive contrast 2: Valid detached empty census reclaims `wt_r12_cherry` (along with `g_hist_unm` & `g_closed_then_fixed`) while preserving all counter-cases!
        killed_gc: list[int] = []
        gc_r2 = patrol.run_safe_gc(
            dev_root=dev_root, handoff_root=handoff_root, state_dir=dev_root / ".gc-state",
            repos=("user-skills",), herdr_json={"workspaces": [], "agents": []},
            dry_run=False, runner=r3_runner, merge_checker=None,
            ps_runner=fake_ps_f5, kill_fn=lambda pid, _sig: killed_gc.append(pid),
        )
        reclaimed_r2 = {Path(w["worktree"]).name for w in gc_r2["reclaimed_worktrees"]}
        self.assertIn(g_r12_cherry, reclaimed_r2)
        self.assertFalse(wt_r12_cherry.exists())
        self.assertIn(g_rep_done, reclaimed_r2)
        self.assertFalse(wt_rep_done.exists())
        self.assertIn(g_hist_unm, reclaimed_r2)
        self.assertIn(g_closed_then_fixed, reclaimed_r2)
        self.assertFalse(wt_hist_unm.exists())
        self.assertFalse(wt_closed_then_fixed.exists())
        self.assertNotIn(g_two_cyc, reclaimed_r2)
        self.assertTrue(wt_two_cyc.is_dir())
        self.assertEqual(killed_gc, [60004])
        self.assertNotIn(g_mrg_res, reclaimed_r2)
        self.assertNotIn(g_unpub, reclaimed_r2)
        self.assertTrue(wt_mrg_res.is_dir())
        self.assertTrue(wt_unpub.is_dir())


if __name__ == "__main__":
    unittest.main()
