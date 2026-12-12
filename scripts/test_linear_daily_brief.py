import contextlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("daily_brief", ROOT / "skills/linear-board/scripts/daily-brief.py")
daily_brief = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(daily_brief)
SYNC_SPEC = importlib.util.spec_from_file_location("brief_test_linear_sync", ROOT / "skills/team-lead/scripts/linear-sync.py")
linear_sync = importlib.util.module_from_spec(SYNC_SPEC)
assert SYNC_SPEC.loader
SYNC_SPEC.loader.exec_module(linear_sync)

TODAY = date(2026, 11, 15)
YESTERDAY = date(2026, 11, 14)
MARKER = "<!-- GTT-LINEAR-DEDUP:daily-brief-2026-11-15 -->"
TITLE = "[Daily Brief 2026-11-15] 昨日汇总 (11-14) 与今日 Todo (11-15)"
secretary = __import__(daily_brief.collect_and_render_buddies_secretary.__module__, fromlist=["*"])


def issue(identifier, title="Personal goal", state="Todo", state_type="unstarted", **kwargs):
    return {"id": identifier, "identifier": identifier, "title": title, "url": f"https://linear.app/test/{identifier}",
            "description": "", "state": {"name": state, "type": state_type}, "priority": 3,
            "project": None, "team": {"id": "tia", "key": "TIA", "name": "Personal"},
            "parent": None, "labels": {"nodes": []}, **kwargs}


class FakeClient:
    def __init__(self, issues=(), scopes=None):
        self.issues = list(issues)
        self.scopes = scopes or {}
        self.scope_calls = []
        self.list_calls = []
        self.mutations = []
        self.states = [{"id": "todo", "name": "Todo", "type": "unstarted"}]
        self.projects = [{"id": "proj-user-skills", "name": "user-skills"}]
        self.milestones = [{"id": "ms-skills-workflow", "name": "Skills Workflow"}]
        self.parent = issue("parent", "[Epic] Skills Workflow")
        self.read_error = None

    def list_issues(self, key, *, limit):
        self.list_calls.append((key, limit))
        if self.read_error: raise self.read_error
        return self.issues

    def issue_scope(self, identifier):
        self.scope_calls.append(identifier)
        value = self.scopes[identifier]
        if isinstance(value, Exception): raise value
        return value

    def team_metadata(self, key):
        if key != "TIA": raise AssertionError(key)
        return {"id": "tia", "key": "TIA", "states": {"nodes": self.states}, "projects": {"nodes": self.projects}}

    def project_milestones(self, project_id):
        if project_id != "proj-user-skills": return []
        return self.milestones

    def issue(self, identifier):
        if identifier != "TIA-375": raise AssertionError(identifier)
        return self.parent

    def create_issue(self, **kwargs):
        result = {"id": "created", **kwargs}
        self.mutations.append(("create", result))
        self.issues.append(issue("created", kwargs["title"], description=kwargs["description"]))
        return result

    def update_issue(self, identifier, **kwargs):
        result = {"id": identifier, **kwargs}
        self.mutations.append(("update", result))
        return result

    def find_issue_by_dedup_marker(self, *args):
        raise AssertionError("Unsafe closed-issue fallback")

    def find_issue_by_title(self, *args):
        raise AssertionError("Unsafe title fallback")


def ledger(root, name, text):
    path = root / name / "ledger.md"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    return path


class DailyBriefTests(unittest.TestCase):
    def test_render_has_populated_continuous_groups_and_only_open_todos(self):
        data = [issue("TIA-1", "Choose palette", labels={"nodes": [{"name": "Needs Decision"}]}),
                issue("TIA-2", "Implement", "In Progress", "started", project={"name": "Personal project"}),
                issue("TIA-3", "Ship", priority=2),
                issue("TIA-4", "[Daily Learn 2026-11-15] optics"),
                issue("TIA-5", "Needs Decision", "Done", "completed", completedAt="2026-11-14T01:00:00+08:00"),
                issue("TIA-6", "[Daily Learn 2026-11-15] finished", "Done", "completed"),
                issue("TIA-7", TITLE, "In Progress", "started"),
                issue("TIA-8", "Renamed brief", priority=1, description=MARKER),
                issue("TIA-9", "Blocked", "Canceled", "unstarted"),
                issue("TIA-10", "Blocked", "Done", "unstarted"),
                issue("TIA-11", "[Daily Learn 2026-11-14] old"),
                issue("TIA-12", "Earlier brief", description="<!-- GTT-LINEAR-DEDUP:daily-brief-2026-11-14 -->", labels={"nodes": [{"name": "Blocked"}]})]
        markdown, todos = daily_brief.render_brief(TODAY, data, [], [], [])
        self.assertTrue(markdown.startswith(MARKER))
        self.assertEqual(markdown.splitlines()[1], "## 🎯 今日 Todo（直接勾 `[x]` 或评论 `@bot 1, 2`）")
        self.assertIn("## 📊 昨日完成 (11-14 · 1 项 · workflow-hub 四大方向)", markdown)
        self.assertEqual([row["number"] for row in todos], list(range(1, len(todos) + 1)))
        original = [row for row in todos if row["group"] != "recommended"]
        self.assertEqual([re.search(r"TIA-\d+", row["text"])[0] for row in original], ["TIA-1", "TIA-2", "TIA-3", "TIA-4"])
        self.assertIn("[Personal project] https://linear.app/test/TIA-2", todos[1]["text"])
        self.assertIn("[TIA-5](https://linear.app/test/TIA-5) | Needs Decision |", markdown)
        self.assertEqual([row["group"] for row in original], ["needs", "active", "planned", "planned"])
        self.assertEqual(todos, original)
        self.assertIn("- [ ] **[2] Implement**", markdown)
        self.assertIn("- [ ] **[3] Ship**", markdown)
        self.assertEqual(sum(line.startswith("### ") for line in markdown.splitlines()), 4)
        self.assertNotIn("## 🤖", markdown)
        self.assertNotIn("# " + TITLE, markdown)

    def test_explicit_demo_decision_clauses_not_generic_narrative(self):
        data = [issue("TIA-1", "Gallery", description="Demo gallery awaiting Owner selection: v01 or v02"),
                issue("TIA-2", "Demo 待选 v01/v02"), issue("TIA-3", "选型：待拍板"),
                issue("TIA-4", "Waiting", state="Needs Decision"), issue("TIA-5", "Review", state="In Review"),
                issue("TIA-6", "Demo selected; gallery implementation finished"),
                issue("TIA-7", "Narrative", description="We once built a Demo gallery. Now write a story about selection."),
                issue("TIA-8", "Backlog pick", state="Backlog", priority=1)]
        markdown, todos = daily_brief.render_brief(TODAY, data, [], [], [])
        self.assertEqual(len(todos), 6)
        needs = str([row for row in todos if row["group"] == "needs"])
        for identifier in ("TIA-1", "TIA-2", "TIA-3", "TIA-4"): self.assertIn(identifier, needs)
        self.assertEqual([row["group"] for row in todos], ["needs"] * 4 + ["active", "planned"])
        self.assertNotIn("TIA-6", str(todos)); self.assertNotIn("TIA-7", str(todos))

    def test_plan_a_single_line_budgets_table_count_and_boilerplate_removal(self):
        long_title = "**这是一个非常长的标题用于验证严格压缩而不是输出多行背景说明**\n第二段 | 更多背景"
        data = [issue("TIA-1", long_title, "Blocked", description="Long explanation\nwith paragraphs", priority=1),
                issue("TIA-2", long_title, "Done", "completed", completedAt="2026-11-14", project={"name": "Learning | Stream"})]
        commits = [{"repo": "user-skills", "sha": "abc", "subject": "A long commit result. Multiple sentences\nwith | pipe"}]
        prs = [{"repo": "LeePepe/user-skills", "title": long_title, "url": "https://github.com/LeePepe/user-skills/pull/148", "additions": 100, "deletions": 30, "changed_files": 5}]
        events = [{"goal": "personal-ledger", "id": "E1", "EVT": "DONE", "ledger": "file:///tmp/ledger.md", "note": long_title}]
        active = [{"goal": "standalone", "task": "T1", "title": long_title, "state": "in_review", "stage": "Reviewer", "group": "active", "ledger": "file:///tmp/standalone/ledger.md"}]
        markdown, todos = daily_brief.render_brief(TODAY, data, commits, events, [], prs, active)
        lines = markdown.splitlines()
        self.assertEqual(lines[0], MARKER)
        self.assertEqual(lines[1], "## 🎯 今日 Todo（直接勾 `[x]` 或评论 `@bot 1, 2`）")
        self.assertLess(lines.index("---"), lines.index("## 📊 昨日完成 (11-14 · 3 项 · workflow-hub 四大方向)"))
        self.assertEqual([line for line in lines if line.startswith("## ")], [lines[1], "## 📊 昨日完成 (11-14 · 3 项 · workflow-hub 四大方向)", "## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · 11-15）"])
        todo_lines = [line for line in lines if line.startswith("- [ ]")]
        self.assertEqual(len(todo_lines), len(todos))
        for number, line in enumerate(todo_lines, 1):
            match = re.fullmatch(r"- \[ \] \*\*\[(\d+)\] (.+)\*\* · (.+) · (.+)", line)
            self.assertIsNotNone(match)
            self.assertEqual(int(match[1]), number); self.assertLessEqual(len(daily_brief._plain(match[2])), 25)
            self.assertLessEqual(len(re.findall(r"\]\(", match[3])), 1)
            action = match[3].removeprefix("源自昨日 ")
            self.assertTrue(action.startswith("[") or action.startswith("`"))
        self.assertIn("| 项目 | 单据 / PR | 一句话结果 |", markdown)
        rows = [line for line in lines if line.startswith("| **")]
        self.assertEqual(len(rows), 3)
        for row in rows:
            cells = row.strip("|").split("|")
            self.assertEqual(len(cells), 3)
            result = cells[2].strip()
            self.assertLessEqual(len(daily_brief._plain(result)), 56); self.assertNotIn("\n", result)
        self.assertIn("additions=100, deletions=30, changed_files=5", markdown)
        self.assertIn("T1: in_review/Reviewer", markdown)
        self.assertFalse(any(line.startswith(">") for line in lines))
        self.assertEqual(sum(line.startswith("### ") for line in lines), 4)
        self.assertNotIn("## 🤖", markdown); self.assertNotIn("统计口径", markdown)
        self.assertNotIn("Long explanation", markdown)

    def test_empty_plan_a_has_honest_zero_rows_and_no_placeholder_actions(self):
        markdown, todos = daily_brief.render_brief(TODAY, [], [], [], [])
        self.assertFalse(todos)
        self.assertIn("## 📊 昨日完成 (11-14 · 0 项 · workflow-hub 四大方向)", markdown)
        self.assertEqual(markdown.splitlines().count("_无_"), 7)
        self.assertNotIn("🌟", markdown)
        self.assertNotIn("| 项目 |", markdown)
        self.assertNotIn("- [ ]", markdown)
        self.assertNotIn("| **", markdown)

    def test_markdown_sink_rejects_malformed_links_budgets_numbers_and_counts(self):
        valid, _ = daily_brief.render_brief(TODAY, [issue("TIA-1", "Plan", priority=1)], [], [], [])
        self.assertEqual(daily_brief.validate_markdown(valid), [])
        malformed = valid.replace("[1] Plan", "[2] " + "x" * 26)
        malformed = malformed.replace("[TIA-1](https://linear.app/test/TIA-1)", "`[TIA-1](https://linear.app/test/TIA-1)`")
        malformed = malformed.replace("0 项", "1 项")
        errors = daily_brief.validate_markdown(malformed)
        self.assertTrue(any("numbering" in error for error in errors))
        self.assertTrue(any("25 visible" in error for error in errors))
        self.assertTrue(any("code spans" in error or "clickable" in error for error in errors))
        self.assertTrue(any("total" in error for error in errors))
        fenced = valid + "\n```markdown\n[TIA-9](https://linear.app/tianpeili/issue/TIA-9)\n```\n"
        self.assertTrue(any("fenced code" in error for error in daily_brief.validate_markdown(fenced)))

    def test_markdown_sink_accepts_real_stage_bearing_render(self):
        data = [issue("TIA-446", "[Goal] 新增每日 05:00 Linear「", state="Blocked", url="https://linear.app/tianpeili/issue/TIA-446/goal")]
        active = [{"identifier": "TIA-446", "goal": "linear-daily-brief", "task": "T6", "state": "in_progress", "stage": "Writer", "group": "needs"}]
        markdown, _ = daily_brief.render_brief(TODAY, data, [], [], [], ledger_active=active)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])

    def test_four_layers_classify_mixed_sources_and_generic_projects_by_intent(self):
        data = [issue("TIA-1", "Ship app", "Done", "completed", completedAt="2026-11-14", project={"name": "VoxPocket"}),
                issue("TIA-2", "[Daily Learn 2026-11-14] optics", "Done", "completed", completedAt="2026-11-14", project={"name": "Agent Workflow"})]
        commits = [{"repo": "shared-ci", "sha": "abc", "subject": "Fix verification"},
                   {"repo": "user-skills", "sha": "def", "subject": "Tighten linear-board"}]
        prs = [{"repo": "Other/leepepe.github.io", "title": "Blog Demos", "url": "https://github.com/Other/leepepe.github.io/pull/10"}]
        events = [{"goal": "vitalstride-gallery", "note": "Ship product", "id": "E1", "ledger": "file:///tmp/product/ledger.md"},
                  {"goal": "retro-loop-upgrade", "note": "Digest evidence", "id": "E2", "ledger": "file:///tmp/story/ledger.md"},
                  {"goal": "unknown-handoff", "note": "Validated", "id": "E3", "ledger": "file:///tmp/work/ledger.md"}]
        markdown, _ = daily_brief.render_brief(TODAY, data, commits, events, [], prs)
        headings = [line for line in markdown.splitlines() if line.startswith("### ")]
        self.assertEqual(headings, ["### 1. Products & Apps（产品与应用 · 2 项）", "### 2. Shared Foundations（共享底座 · 1 项）",
                                    "### 3. Engineering Workflows（工程工作流与技能 · 2 项）", "### 4. Knowledge & Narrative（知识沉淀与叙事 · 3 项）"])
        sections = re.split(r"### \d\. ", markdown)[1:]
        for section, projects in zip(sections, (("VoxPocket", "vitalstride-gallery"), ("shared-ci",), ("user-skills", "unknown-handoff"), ("Agent Workflow", "leepepe.github.io", "retro-loop-upgrade"))):
            for project in projects: self.assertIn(f"| **{project}** |", section)
        # All documented concrete destinations and hyphenated handoff slugs map consistently.
        for names, expected in ((("Financial", "AIDash", "WebIQSearch", "Nas", "NasControl"), 0),
                                (("shared-design-system", "DesignSystem", "shared-telemetry", "raven", "agent-herdr"), 1),
                                (("m2-dispatcher", "personal-m2-assistant", "team-lead", "my-designer", "design-studio", "code-review", "repo-kit", "skill-contract"), 2),
                                (("knowledge-digest", "story-craft", "save-tool", "Knowledge"), 3)):
            for name in names:
                with self.subTest(name=name):
                    rendered, _ = daily_brief.render_brief(TODAY, [], [], [{"goal": name + "-upgrade", "note": "Validated", "id": "E1"}], [])
                    self.assertIn(f"| **{name}-upgrade** |", re.split(r"### \d\. ", rendered)[expected + 1])
        explicit, _ = daily_brief.render_brief(TODAY, [], [{"repo": "shared-design-system", "sha": "xyz", "subject": "Support VoxPocket"}], [], [])
        self.assertIn("shared-design-system", explicit.split("### 2.")[1].split("### 3.")[0])

    def test_clickable_refs_in_todos_and_all_completed_sources_preserve_canonical_urls(self):
        canonical = "https://linear.app/custom/issue/TIA-1/goal"
        data = [issue("TIA-1", "TIA-1 fix #21", "In Progress", "started", url=canonical, project={"name": "VoxPocket"}),
                issue("TIA-2", "TIA-3 fix #22", "Done", "completed", completedAt="2026-11-14", url="", project={"name": "VoxPocket"})]
        active = [{"identifier": "TIA-1", "goal": "voxpocket", "task": "T1", "state": "in_review", "stage": "Reviewer", "group": "active"},
                  {"identifier": "TIA-9", "goal": "standalone", "title": "TIA-9 choose", "state": "blocked", "group": "needs", "ledger": "file:///tmp/ledger.md"}]
        commits = [{"repo": "VoxPocket", "sha": "abc", "subject": "TIA-4 #23 fix"},
                   {"repo": "user-skills", "sha": "def", "subject": "Long result beyond budget TIA-40 #230; see https://github.com/Other/Financial/pull/231"}]
        prs = [{"repo": "Other/shared-ci", "number": 24, "title": "TIA-5 #25 fix", "url": ""}]
        events = [{"identifier": "TIA-6", "goal": "delivery", "note": "TIA-7 merged #26", "ref": "https://github.com/Other/Financial/pull/26"}]
        markdown, todos = daily_brief.render_brief(TODAY, data, commits, events, [], prs, active)
        self.assertIn(f"[TIA-1]({canonical}) · `T1: in_review/Reviewer`", markdown)
        for number in (2, 3, 4, 5, 6, 7, 9, 40):
            self.assertIn(f"[TIA-{number}](https://linear.app/tianpeili/issue/TIA-{number})", markdown)
        for repo, numbers in (("LeePepe/VoxPocket", (21, 22, 23)), ("LeePepe/user-skills", (230,)), ("Other/shared-ci", (24, 25)), ("Other/Financial", (26, 231))):
            for number in numbers: self.assertIn(f"[#{number}](https://github.com/{repo}/pull/{number})", markdown)
        unlinked = re.sub(r"\[[^\]]+\]\([^)]*\)", "LINK", markdown)
        self.assertIsNone(re.search(r"\bTIA-\d+\b|(?<!\w)#\d+\b", unlinked))
        self.assertEqual(sum(row["group"] != "recommended" for row in todos), 2)
        self.assertIn("TIA-1", todos[1]["text"])
        for line in markdown.splitlines():
            if line.startswith("| **"): self.assertLessEqual(len(daily_brief._plain(line.strip("|").split("|")[2])), 56)
            if line.startswith("- [ ]"):
                summary = re.search(r"\*\*\[\d+\] (.*?)\*\*", line)[1]
                self.assertLessEqual(len(daily_brief._plain(summary)), 25)

    def test_ledger_repo_metadata_reaches_layer_and_pr_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger(root, "generic-delivery", "# Goal: Publish\n- Repo: Other/shared-ci\n## Tasks\n| ID | Title | Status |\n|---|---|---|\n| T1 | Repair #8 | in_progress |\n## Events\n- 2026-11-14 | EVT=PR_MERGED | id=E1 | note=Done #7\n")
            events, active, warnings = daily_brief.collect_handoff(root, TODAY)
            markdown, _ = daily_brief.render_brief(TODAY, [], [], events, warnings, ledger_active=active)
        self.assertFalse(warnings)
        self.assertIn("[#7](https://github.com/Other/shared-ci/pull/7)", markdown)
        self.assertIn("[#8](https://github.com/Other/shared-ci/pull/8)", markdown)
        self.assertIn("generic-delivery", markdown.split("### 2.")[1].split("### 3.")[0])

    def test_adjacent_and_explicit_pr_refs_link_to_their_qualified_repositories_beyond_truncation(self):
        commits = [{"repo": "user-skills", "sha": "abc",
                    "subject": "Fix PR#42 with TIA-7 and Other/Financial#27 after a long result " + "x" * 80}]
        markdown, _ = daily_brief.render_brief(TODAY, [], commits, [], [])
        self.assertIn("[#42](https://github.com/LeePepe/user-skills/pull/42)", markdown)
        self.assertIn("[#27](https://github.com/Other/Financial/pull/27)", markdown)
        self.assertNotIn("PR#42", markdown)
        self.assertNotIn("Other/Financial#27", markdown)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])

    def test_truncation_does_not_change_issue_or_pr_identity_and_unknown_repo_is_not_invented(self):
        commits = [{"repo": "VoxPocket", "sha": "abc", "subject": "A" * 51 + " TIA-123456"},
                   {"repo": "user-skills", "sha": "def", "subject": "A" * 52 + " #123456"}]
        events = [{"goal": "unknown", "id": "E1", "note": "Done #99"}]
        markdown, _ = daily_brief.render_brief(TODAY, [], commits, events, [])
        self.assertIn("[TIA-123456](https://linear.app/tianpeili/issue/TIA-123456)", markdown)
        self.assertIn("[#123456](https://github.com/LeePepe/user-skills/pull/123456)", markdown)
        self.assertNotIn("#99", markdown); self.assertNotIn("LeePepe/unknown", markdown)
        self.assertNotRegex(markdown, r"\[(?:TIA-12?|#12?)\]\(")
        self.assertEqual(sum(line.startswith("| **") for line in markdown.splitlines()), 3)

    def test_todo_action_buckets_cap_recommendations_and_keep_bridge_global_selection(self):
        data = [issue("TIA-1", "Need owner", state="Blocked"), issue("TIA-2", "Active turn", "In Progress", "started"),
                issue("TIA-3", "Plan work", priority=1),
                issue("TIA-4", "Demo gallery", "Done", "completed", completedAt="2026-11-14", project={"name": "VoxPocket"}),
                issue("TIA-5", "Story card", "Done", "completed", completedAt="2026-11-14", project={"name": "Knowledge"})]
        commits = [{"repo": "user-skills", "sha": "abc", "subject": "Scheduled job cutover completed"}]
        prs = [{"repo": "Other/shared-ci", "number": 8, "title": "Quality gates", "description": "Remaining: downstream adoption verification", "url": "https://github.com/Other/shared-ci/pull/8"}]
        markdown, todos = daily_brief.render_brief(TODAY, data, commits, [], [], prs)
        self.assertEqual([row["number"] for row in todos], [1, 2, 3, 4, 5, 6])
        self.assertEqual([row["group"] for row in todos], ["needs", "active", "planned"] + ["recommended"] * 3)
        buckets = [line for line in markdown.splitlines() if line.startswith("**") and line.endswith("**") and line[2:-2] in daily_brief.TODO_BUCKETS.values()]
        self.assertEqual(buckets, [f"**{label}**" for label in daily_brief.TODO_BUCKETS.values()])
        self.assertEqual([daily_brief._plain(row["summary"]) for row in todos[3:]], ["拍板 VoxPocket 画廊并进实现", "验证 shared-ci 下游接入与门禁", "实测 user-skills 首轮端到端链路"])
        for row in todos[3:]: self.assertTrue(row["action"].startswith("源自昨日 ["))
        self.assertIn("[#8](https://github.com/Other/shared-ci/pull/8)", markdown)
        bridge_spec = importlib.util.spec_from_file_location("brief_bucket_bridge", ROOT / "skills/linear-board/scripts/linear-bot-bridge.py")
        bridge = importlib.util.module_from_spec(bridge_spec); bridge_spec.loader.exec_module(bridge)
        selected = bridge.brief_selection({"title": TITLE, "description": markdown}, {"body": "@bot 1, 6"})
        self.assertEqual([line.split("]", 1)[0] for line in selected.splitlines()[1:]], ["[1", "[6"])
        self.assertIn("实测 user-skills", selected); self.assertNotIn("拍板 VoxPocket", selected)
        checked = bridge.brief_selection({"title": TITLE, "description": markdown.replace("- [ ] **[6]", "- [x] **[6]")})
        self.assertIn("[6]", checked); self.assertNotIn("[1]", checked)

    def test_clean_completions_never_manufacture_layer_or_multi_item_followups(self):
        offline = mock.Mock(return_value={"fallback_reason": "offline"})
        for project, title in (("VoxPocket", "Feature done"), ("shared-design-system", "Tokens done"),
                               ("linear-board", "Bridge done"), ("Knowledge", "Optics card")):
            with self.subTest(project=project):
                completed = issue("TIA-10", title, "Done", "completed", completedAt="2026-11-14", project={"name": project})
                _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=offline)
                self.assertEqual(todos, [])
        commits = [{"repo": "shared-ci", "sha": "first", "subject": "Gate one"}, {"repo": "shared-ci", "sha": "second", "subject": "Gate two"}]
        _, todos = daily_brief.render_brief(TODAY, [], commits, [], [], jev_runner=offline)
        self.assertEqual(todos, [])
        commits[1]["subject"] += "\nDeferred: write the technical blog"
        _, todos = daily_brief.render_brief(TODAY, [], commits, [], [], jev_runner=offline)
        self.assertEqual(len(todos), 1)
        self.assertEqual(todos[0]["next_hop_kind"], "story_or_retro")
        _, reversed_todos = daily_brief.render_brief(TODAY, [], list(reversed(commits)), [], [], jev_runner=offline)
        self.assertEqual(reversed_todos[0]["action"], todos[0]["action"])

    def test_live_distribution_and_explicit_deferred_scope_survive_offline(self):
        for title, description, expected in (
            ("TestFlight uploaded", "", "live_e2e_verify"),
            ("Scheduled job cutover completed", "", "live_e2e_verify"),
            ("Shared library merged", "Remaining: downstream adoption verification", "downstream_adopt"),
            ("Shared library merged", "- [ ] Verify downstream adoption", "downstream_adopt"),
            ("Skill merged", "Deferred: write a retro for the open discussion branch", "story_or_retro"),
        ):
            with self.subTest(title=title):
                completed = issue("TIA-10", title, "Done", "completed", completedAt="2026-11-14", description=description)
                _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=lambda **kwargs: None)
                self.assertEqual([row["next_hop_kind"] for row in todos], [expected])
        for description in ("Remaining: none", "- [x] downstream adoption verified", ""):
            completed = issue("TIA-10", "Library merged", "Done", "completed", completedAt="2026-11-14", description=description)
            _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=lambda **kwargs: None)
            self.assertEqual(todos, [])

    def test_recommendations_exclude_covered_issues_topics_non_yesterday_and_unusable_sources(self):
        data = [issue("TIA-1", "Active app", "In Progress", "started", project={"name": "VoxPocket"}),
                issue("TIA-2", "Demo gallery", "Done", "completed", completedAt="2026-11-14", project={"name": "VoxPocket"}),
                issue("TIA-3", "Skill planned", priority=1, project={"name": "linear-board"}),
                issue("TIA-4", "Bridge done", "Done", "completed", completedAt="2026-11-14", project={"name": "linear-board"}),
                issue("TIA-5", TITLE, "Done", "completed", completedAt="2026-11-14"),
                issue("TIA-6", "Work Business", "Done", "completed", completedAt="2026-11-14"),
                issue("TIA-7", "Future", "Done", "completed", completedAt="2026-11-15")]
        events = [{"goal": "voxpocket-gallery", "id": "E1", "ledger": "file:///tmp/gallery/ledger.md", "note": "Demo done"},
                  {"goal": "other-area", "identifier": "TIA-1", "note": "Covered issue"},
                  {"goal": "unknown", "id": "E2", "note": "No usable destination"}]
        commits = [{"repo": "shared-ci", "sha": "old", "subject": "Older", "timestamp": "2026-11-13"}]
        markdown, todos = daily_brief.render_brief(TODAY, data, commits, events, [])
        self.assertEqual([row["group"] for row in todos], ["active", "planned"])
        self.assertNotIn("**💡 昨日完结顺推（Recommended Next-Hop）**", markdown)
        self.assertNotIn("**🚨 待你拍板（Needs Decision）**", markdown)

    def test_jev_drops_terminal_low_actionability_and_has_no_layer_padding(self):
        completed = issue("TIA-10", "清理归档过期单据", "Done", "completed", completedAt="2026-11-14", project={"name": "user-skills"})
        runner = mock.Mock(return_value={"has_actionable_next_hop": {"noul": 0.49}})
        markdown, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=runner)
        self.assertFalse(todos); self.assertNotIn("**💡", markdown); runner.assert_called_once()
        completed = issue("TIA-11", "Library shipped", "Done", "completed", completedAt="2026-11-14", project={"name": "shared-ci"})
        runner.return_value = {"has_actionable_next_hop": {"noul": 0.50}, "next_hop_kind": {"choice": "gallery_pick"}, "next_hop_kind_match": {"noul": 0.49}, "next_hop_priority": {"score": 0.8}}
        _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=runner)
        self.assertEqual(todos, [])
        kwargs = runner.call_args.kwargs
        self.assertEqual(kwargs["agent_role"], "linear_board"); self.assertEqual(kwargs["timeout_sec"], 1.5)
        self.assertTrue(kwargs["falcon_only"])
        self.assertEqual(kwargs["questions"]["next_hop_kind"]["type"], "choice")
        self.assertEqual(kwargs["questions"]["next_hop_kind_match"]["type"], "noul")
        self.assertEqual(set(kwargs["questions"]), {"has_actionable_next_hop", "next_hop_kind", "next_hop_kind_match", "next_hop_priority"})

    def test_next_hop_requires_both_evidence_probabilities_at_point_fifty_five(self):
        completed = issue("TIA-10", "Library merged", "Done", "completed", completedAt="2026-11-14")
        for actionable, matched, accepted in ((0.55, 0.55, True), (0.549, 0.9, False), (0.9, 0.549, False), (None, 0.9, False)):
            with self.subTest(actionable=actionable, matched=matched):
                answers = {"has_actionable_next_hop": {"noul": actionable}, "next_hop_kind_match": {"noul": matched}, "next_hop_kind": "downstream_adopt"}
                judge = mock.Mock(return_value=answers)
                _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=judge)
                self.assertEqual(bool(todos), accepted)
                self.assertIn("false", judge.call_args.kwargs["questions"]["has_actionable_next_hop"]["criteria"])
        for title in ("TestFlight upload support merged", "Scheduled job cutover design", "TestFlight uploaded; live readback verified"):
            completed["title"] = title
            _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=lambda **kwargs: None)
            self.assertEqual(todos, [])

    def test_handoff_deferred_scope_is_supplied_to_next_hop_judgment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = ledger(root, "shared-ci-release", "# Goal: Delivery\n- Repo: shared-ci\n## Events\n- 2026-11-14 | EVT=GOAL_DONE | note=Library merged\n")
            path.with_name("spec.md").write_text("# Deferred scope\n- Verify downstream adoption\n- [x] Library merged\n# Completed\n- Old story archived\n", encoding="utf-8")
            events, active, warnings = daily_brief.collect_handoff(root, TODAY)
            judge = mock.Mock(return_value=None)
            _, todos = daily_brief.render_brief(TODAY, [], [], events, warnings, ledger_active=active, jev_runner=judge)
            self.assertEqual([row["next_hop_kind"] for row in todos], ["downstream_adopt"])
            self.assertEqual(judge.call_args.kwargs["state"]["unfinished_scope"], ["- Verify downstream adoption"])

    def test_jev_truth_table_maps_all_kinds_and_ranks_before_top_three_cap(self):
        completed = issue("TIA-10", "Evidence ready", "Done", "completed", completedAt="2026-11-14", project={"name": "linear-board"})
        for kind, expected in (("gallery_pick", "拍板 linear-board 画廊并进实现"), ("downstream_adopt", "验证 linear-board 下游接入与门禁"),
                               ("live_e2e_verify", "实测 linear-board 首轮端到端链路"), ("story_or_retro", "提炼 linear-board 复盘/技术博客")):
            with self.subTest(kind=kind):
                response = {"answers": {"has_actionable_next_hop": {"noul": 0.75}, "next_hop_kind": {"choice": kind}, "next_hop_kind_match": {"noul": 0.70}, "next_hop_priority": {"score": 0.9}}}
                _, todos = daily_brief.render_brief(TODAY, [completed], [], [], [], jev_runner=mock.Mock(return_value=response))
                self.assertEqual(todos[0]["summary"], expected); self.assertEqual(todos[0]["next_hop_kind"], kind)
        data = [issue(f"TIA-{n}", "Feature done", "Done", "completed", completedAt="2026-11-14", project={"name": project})
                for n, project in enumerate(("VoxPocket", "shared-ci", "linear-board", "Knowledge"), 1)]
        priorities = {"VoxPocket": 0.1, "shared-ci": 0.3, "linear-board": 0.9, "Knowledge": 0.7}
        def judge(**kwargs):
            return {"has_actionable_next_hop": {"noul": 0.8}, "next_hop_kind": {"choice": "live_e2e_verify"}, "next_hop_kind_match": {"noul": 0.9}, "next_hop_priority": {"score": priorities[kwargs["state"]["area"]]}}
        _, todos = daily_brief.render_brief(TODAY, data, [], [], [], jev_runner=judge)
        self.assertEqual([row["next_hop_priority"] for row in todos], [0.9, 0.7, 0.3])
        self.assertEqual([row["number"] for row in todos], [1, 2, 3])
        self.assertTrue(todos[0]["summary"].startswith("实测 linear-board"))

    def test_jev_offline_invalid_and_exception_fallback_is_deterministic_and_drops_pure_cleanup(self):
        data = [issue("TIA-1", "清理归档过期单据", "Done", "completed", completedAt="2026-11-14", project={"name": "user-skills"}),
                issue("TIA-2", "Demo gallery", "Done", "completed", completedAt="2026-11-14", project={"name": "VoxPocket"})]
        for response in (None, {"fallback_reason": "Falcon offline"}, {"answers": []}, {"has_actionable_next_hop": {"noul": float("nan")}}):
            with self.subTest(response=response):
                _, todos = daily_brief.render_brief(TODAY, data, [], [], [], jev_runner=mock.Mock(return_value=response))
                self.assertEqual(len(todos), 1); self.assertEqual(todos[0]["summary"], "拍板 VoxPocket 画廊并进实现")
                self.assertEqual(todos[0]["decision_source"], "deterministic_evidence")
        _, todos = daily_brief.render_brief(TODAY, data, [], [], [], jev_runner=mock.Mock(side_effect=TimeoutError("offline")))
        self.assertEqual(len(todos), 1)
        # A generic merged bridge is not proof of an unverified live deployment.
        commits = [{"repo": "user-skills", "sha": "a", "subject": "Cleanup stale tickets"}, {"repo": "user-skills", "sha": "b", "subject": "Ship bridge"}]
        _, todos = daily_brief.render_brief(TODAY, [], commits, [], [], jev_runner=mock.Mock(return_value={"fallback_reason": "offline"}))
        self.assertEqual(todos, [])

    def test_resolved_event_without_task_does_not_resurrect_blocked_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger(root, "personal", "## Tasks\n| ID | Title | Status |\n| --- | --- | --- |\n| T1 | Await approval | blocked |\n## Events\n- 2026-11-15T01:00:00+08:00 | EVT=NEED_GO | id=B1 | task=T1\n- 2026-11-15T02:00:00+08:00 | EVT=ACK | id=B1\n")
            _, active, warnings = daily_brief.collect_handoff(root, TODAY)
        self.assertFalse(active); self.assertFalse(warnings)

    def test_generate_uses_issue_title_not_first_visible_plan_a_heading(self):
        client = FakeClient([issue("TIA-1", priority=1)])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(daily_brief, "_proposal_lock", return_value=contextlib.nullcontext()):
            result = daily_brief.generate(TODAY, dev_root=Path(tmp), handoff_root=Path(tmp), client=client, propose_linear=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["title"], TITLE)
        self.assertEqual(client.mutations[0][1]["title"], TITLE)
        self.assertTrue(client.mutations[0][1]["description"].startswith(MARKER + "\n## 🎯 今日 Todo"))

    def test_cst_boundary_and_naive_timestamps_are_host_independent(self):
        self.addCleanup(time.tzset)
        for tz in ("UTC", "America/Los_Angeles"):
            with self.subTest(tz=tz), mock.patch.dict(os.environ, {"TZ": tz}):
                time.tzset()
                self.assertTrue(daily_brief._date_in("2026-11-13T16:00:00Z", YESTERDAY))
                self.assertFalse(daily_brief._date_in("2026-11-13T15:59:59Z", YESTERDAY))
                self.assertFalse(daily_brief._date_in("2026-11-14T16:00:00Z", YESTERDAY))
                self.assertTrue(daily_brief._date_in("2026-11-14", YESTERDAY))
                self.assertTrue(daily_brief._date_in("2026-11-14T23:59:59", YESTERDAY))
                self.assertEqual(daily_brief._timestamp("2026-11-14").isoformat(), "2026-11-14T00:00:00+08:00")

    def test_completion_boundary_and_fallback_not_cancellation(self):
        data = [issue("TIA-1", state="Done", state_type="completed", completedAt="2026-11-13T16:00:00Z", updatedAt="2026-11-15T01:00:00+08:00"),
                issue("TIA-2", state="Done", state_type="completed", updatedAt="2026-11-14T15:59:59Z"),
                issue("TIA-3", state="Done", state_type="completed", completedAt="2026-11-14T16:00:00Z"),
                issue("TIA-4", state="Canceled", state_type="canceled", completedAt="2026-11-14"),
                issue("TIA-5", state="In Progress", state_type="started", updatedAt="2026-11-14"),
                issue("TIA-6", state="Canceled", state_type="unstarted", completedAt="2026-11-14"),
                issue("TIA-7", state="Done", state_type="unstarted", updatedAt="2026-11-14")]
        self.assertEqual([daily_brief._issue_is_completed(row, YESTERDAY) for row in data], [True, True, False, False, False, False, True])

    def test_scope_personal_root_null_project_and_english_allowed(self):
        root = issue("root", "[Root] Personal learning", project=None)
        client = FakeClient([root, issue("child", "probing and describing ideas", parent=root)])
        rows, warnings = daily_brief.collect_linear(client, TODAY)
        self.assertEqual([row["id"] for row in rows], ["child"])
        self.assertFalse(warnings); self.assertFalse(client.scope_calls)
        self.assertEqual(client.list_calls, [("TIA", None)])

    def test_deep_ancestor_lookup_and_cache_excludes_work_grandparent(self):
        personal = issue("personal-root", "[Root] Personal")
        work = issue("work-root", "[Root] Work Business")
        client = FakeClient([issue("a", parent={"id": "middle"}), issue("b", parent={"id": "middle"})],
                            {"middle": issue("middle", parent={"id": "work-root"}), "work-root": work})
        rows, warnings = daily_brief.collect_linear(client, TODAY)
        self.assertFalse(rows); self.assertFalse(warnings)
        self.assertEqual(client.scope_calls, ["middle", "work-root"])
        client = FakeClient([issue("a", parent={"id": "middle"})], {"middle": issue("middle", parent={"id": "personal-root"}), "personal-root": personal})
        rows, warnings = daily_brief.collect_linear(client, TODAY)
        self.assertEqual(len(rows), 1); self.assertFalse(warnings)

    def test_scope_cycles_and_lookup_failures_fail_closed_with_sanitized_warning(self):
        for scopes in ({"b": issue("b", parent={"id": "a"})}, {"b": RuntimeError("secret-token server response")}, {"b": {"id": "b", "title": "Personal"}}):
            client = FakeClient([issue("a", parent={"id": "b"})], scopes)
            rows, warnings = daily_brief.collect_linear(client, TODAY)
            self.assertFalse(rows); self.assertTrue(warnings)
            self.assertNotIn("secret-token", str(warnings))
        self.assertTrue(daily_brief._excluded_issue(issue("a", parent={"id": "a"})))
        warnings = []
        self.assertTrue(daily_brief._excluded_issue(issue("a", parent={"title": "Unknown ancestor"}), warnings=warnings))
        self.assertTrue(warnings)

    def test_scope_uses_cached_complete_parent_even_without_client(self):
        root = issue("r", "[Root] Personal")
        client = FakeClient(scopes={"r": RuntimeError("offline")})
        self.assertFalse(daily_brief._excluded_issue(issue("a", parent={"id": "r"}), client, {"r": root}))
        self.assertFalse(client.scope_calls)

    def test_ledger_work_headers_prefixes_and_personal_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("bingDemo", "sapphireUI", "flightbook2", "webiqTools", "devsyncM1", "work-goal", "_watch"):
                ledger(root, name, "- 2026-11-14 | EVT=DONE | note=excluded\n")
            for index, header in enumerate(("- Project: Bing", "- Repo: /work/Workplace/project", "- Linear: Work Business", "* Project: Workplace", "+ Repo: LeePepe/sapphireUI", "# Goal: bingDemo UI", "- Repo: LeePepe/BingDemo")):
                ledger(root, f"neutral{index}", header + "\n- 2026-11-14 | EVT=DONE | note=excluded\n")
            ledger(root, "personal", "# Goal: Personal narrative\n- Project: Personal project\nDescription mentions Bing, but is personal.\n- 2026-11-14 | EVT=DONE | note=personal delivery\n")
            rows, warnings = daily_brief.collect_ledgers(root, YESTERDAY)
        self.assertEqual([row["goal"] for row in rows], ["personal"]); self.assertFalse(warnings)

    def test_ledger_only_event_timestamp_not_date_in_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger(root, "personal", "- 2026-11-13T15:59:00Z | EVT=DONE | note=2026-11-14\n- not-a-date | EVT=DONE | note=2026-11-14\n- narrative on 2026-11-14 | EVT=DONE\n- 2026-11-13T16:00:00Z | EVT=DONE | note=start\n- 2026-11-14T16:00:00Z | EVT=DONE | note=end\n- 2026-11-14 | EVT=DONE | note=CST date\n")
            rows, warnings = daily_brief.collect_ledgers(root, YESTERDAY)
        self.assertEqual([row["note"] for row in rows], ["start", "CST date"]); self.assertFalse(warnings)

    def test_blocker_reconciliation_namespaced_and_matching_resolution_only(self):
        events = [{"goal": goal, "EVT": "NEED_GO", "id": identifier, "task": task} for goal in ("alpha", "beta", "finished") for identifier, task in (("B1", "T1"), ("E1", "T2"))]
        events += [{"goal": "alpha", "EVT": "ACK", "id": "B1", "task": "T2"},
                   {"goal": "beta", "EVT": "REVIEW_PASS", "task": "T2"},
                   {"goal": "finished", "EVT": "GOAL_DONE", "id": "G1"}]
        active = daily_brief._active_events(events)
        self.assertEqual([(row["goal"], row["id"]) for row in active], [("alpha", "E1"), ("beta", "B1")])
        self.assertFalse(daily_brief._active_events(active + [{"goal": "alpha", "EVT": "RESOLVED", "id": "E1"}, {"goal": "beta", "EVT": "DONE", "task": "T1"}]))

    def test_active_tasks_stages_bound_goal_enrichment_and_completed_goal(self):
        tasks = "## Tasks\n| ID | Title | Status | Stage | Note | PR/head |\n| --- | --- | --- | --- | --- | --- |\n| T1 | Build feature | in_progress | Writer | implementing | receipts/writer.md |\n| T2 | Validate | in_review | Reviewer | checking | https://github.com/LeePepe/user-skills/pull/148 |\n| T3 | Later | ready | Writer | pending | |\n| T4 | Complete | done | Writer | finished | |\n## Events\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger(root, "alpha", "# Goal: Palette\n- Linear: TIA-10\n" + tasks + "- 2026-11-15T01:00:00+08:00 | EVT=NEED_OWNER_DECISION | id=B1 | task=T1 | note=Choose v01 or v02 | ref=design.md\n")
            ledger(root, "beta", tasks + "- 2026-11-15T01:00:00+08:00 | EVT=NEED_GO | id=B1 | task=T1 | note=Approve API\n- 2026-11-15T02:00:00+08:00 | EVT=RESOLVED | id=B1 | task=T1\n")
            ledger(root, "finished", tasks + "- 2026-11-14 | EVT=NEED_GO | id=B1 | task=T1\n- 2026-11-14T23:00:00+08:00 | EVT=GOAL_DONE | id=G1\n")
            data = [issue("TIA-10", "Palette", "In Progress", "started")]
            client = FakeClient(data)
            cache = {}; rows, _ = daily_brief.collect_linear(client, TODAY, scope_cache=cache)
            rollup, active, warnings = daily_brief.collect_handoff(root, TODAY, client=client, scope_cache=cache)
            markdown, todos = daily_brief.render_brief(TODAY, rows, [], rollup, warnings, ledger_active=active)
        self.assertFalse(warnings); self.assertFalse(client.scope_calls)
        original = [row for row in todos if row["group"] != "recommended"]
        self.assertEqual(len(original), 2)
        self.assertEqual(sum("TIA-10" in row["text"] for row in original), 1)
        self.assertIn("Choose v01 or v02", todos[0]["text"])
        self.assertIn("M1: in_review / Reviewer", todos[0]["text"])
        self.assertIn("ledger.md", todos[0]["text"])
        self.assertIn("beta", todos[1]["text"])
        self.assertNotIn("finished", str(original)); self.assertNotIn("Later", str(todos)); self.assertNotIn("Complete", str(todos))
        self.assertEqual(todos, original)
        self.assertIn("| **finished** |", markdown.split("## 📊 昨日完成")[1])
        self.assertNotIn("| **Handoff** |", markdown)
        self.assertIn("T2: in_review/Reviewer", markdown)

    def test_latest_task_event_and_goal_state_override_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks = "## Tasks\n| ID | Title | Status | Stage |\n| --- | --- | --- | --- |\n| T1 | Repair | in_progress | Writer |\n| T2 | Review | planned | Writer |\n## Events\n"
            ledger(root, "active", tasks + "- 2026-11-15T01:00:00+08:00 | EVT=DONE | task=T1\n- 2026-11-15T02:00:00+08:00 | EVT=TASK_STATE | task=T2 | state=in_review | stage=Reviewer\n")
            ledger(root, "complete", tasks + "- 2026-11-15 | EVT=GOAL_STATE | state=done\n")
            _, active, warnings = daily_brief.collect_handoff(root, TODAY)
        self.assertEqual([(row["goal"], row["task"], row["state"], row["stage"]) for row in active], [("active", "T2", "in_review", "Reviewer")])
        self.assertFalse(warnings)

    def test_bound_ledger_uses_personal_scope_and_lookup_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "- Linear: TIA-10\n## Tasks\n| ID | Title | Status |\n| --- | --- | --- |\n| T1 | Active | in_progress |\n"
            ledger(root, "bound", text)
            work = issue("TIA-10", parent={"id": "work"})
            client = FakeClient(scopes={"TIA-10": work, "work": issue("work", "[Root] Work Business")})
            rollup, active, warnings = daily_brief.collect_handoff(root, TODAY, client=client)
            self.assertFalse(rollup); self.assertFalse(active); self.assertFalse(warnings)
            client = FakeClient(scopes={"TIA-10": RuntimeError("secret-scope-error")})
            _, active, warnings = daily_brief.collect_handoff(root, TODAY, client=client)
            self.assertFalse(active); self.assertTrue(warnings); self.assertNotIn("secret", str(warnings))

    def test_paginated_pr_collection_filters_cst_and_fetches_only_matched_metrics(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            if "--paginate" in command:
                return json.dumps([[{"number": 1, "title": "start", "html_url": "https://github.com/LeePepe/user-skills/pull/1", "merged_at": "2026-11-13T11:00:00-05:00"}, {"number": 2, "merged_at": "2026-11-13T15:59:59Z"}],
                                   [{"number": 3, "merged_at": "2026-11-14T16:00:00Z"}, {"number": 4, "title": "late", "html_url": "pr4", "merged_at": "2026-11-15T00:59:59+09:00"}, {"number": 5, "merged_at": None}]])
            return json.dumps({"additions": 10, "deletions": 3, "changed_files": 2})
        rows, warnings = daily_brief.collect_prs(("LeePepe/user-skills",), YESTERDAY, runner=run)
        self.assertFalse(warnings)
        self.assertEqual([row["title"] for row in rows], ["start", "late"])
        self.assertEqual([call[0][-1] for call in calls[1:]], ["repos/LeePepe/user-skills/pulls/1", "repos/LeePepe/user-skills/pulls/4"])
        self.assertTrue(all(call[1]["timeout"] == 15 for call in calls))
        markdown, _ = daily_brief.render_brief(TODAY, [], [{"repo": "user-skills", "sha": "abc", "subject": "commit"}], [], [], rows)
        self.assertEqual(markdown.count("| **user-skills** |"), 1)
        self.assertIn("[#1](https://github.com/LeePepe/user-skills/pull/1)", markdown)
        self.assertIn("[#4](", markdown)
        self.assertNotIn("**LeePepe/user-skills**", markdown)
        self.assertIn("additions=10, deletions=3, changed_files=2", markdown)

    def test_source_failures_and_missing_pr_metrics_are_explicit_sanitized(self):
        def run(command, **kwargs):
            if "--paginate" in command: return json.dumps([[{"number": 1, "merged_at": "2026-11-14"}]])
            raise subprocess.TimeoutExpired(command, 15, output="secret-server-error")
        rows, warnings = daily_brief.collect_prs(("LeePepe/user-skills",), YESTERDAY, runner=run)
        self.assertEqual(len(rows), 1); self.assertIsNone(rows[0]["additions"])
        self.assertIn("PR metrics unavailable", str(warnings)); self.assertNotIn("secret", str(warnings))
        rows, warnings = daily_brief.collect_prs(("LeePepe/user-skills",), YESTERDAY, runner=lambda *a, **kw: "{bad json")
        self.assertFalse(rows); self.assertTrue(warnings)
        rows, warnings = daily_brief.collect_git(Path("/missing-brief-repositories"), YESTERDAY)
        self.assertFalse(rows); self.assertEqual(len(warnings), len(daily_brief.PERSONAL_REPOS))

    def test_git_exact_cst_half_open_committer_bounds_and_bounded_runner(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            return "a\tbefore\tbefore\t2026-11-13T15:59:59Z\nb\tstart\tstart\t2026-11-13T16:00:00Z\nc\tlate\tlate\t2026-11-14T15:59:59Z\nd\tend\tend\t2026-11-14T16:00:00Z\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / "user-skills" / ".git").mkdir(parents=True)
            with mock.patch.object(daily_brief, "PERSONAL_REPOS", ("user-skills",)):
                rows, warnings = daily_brief.collect_git(root, YESTERDAY, runner=run)
        self.assertEqual([row["sha"] for row in rows], ["start", "late"]); self.assertFalse(warnings)
        command, kwargs = calls[0]
        self.assertIn("--all", command); self.assertIn("--since-as-filter", command)
        self.assertEqual(command[command.index("--since-as-filter") + 1], "2026-11-14 00:00 +0800")
        self.assertEqual(command[command.index("--until") + 1], "2026-11-15 00:00 +0800")
        self.assertIn("%cI", command[-1]); self.assertNotIn("%aI", command[-1]); self.assertEqual(kwargs["timeout"], 15)

    def test_real_git_author_date_does_not_control_rollup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); repo = root / "user-skills"; repo.mkdir()
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
            subprocess.run(["git", "init", "--quiet", str(repo)], env=env, check=True, capture_output=True)
            for subject, stamp in (("before", "2026-11-13T15:59:59Z"), ("start", "2026-11-13T16:00:00Z"), ("late", "2026-11-14T15:59:59Z"), ("end", "2026-11-14T16:00:00Z")):
                commit_env = {**env, "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": stamp}
                subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", subject], env=commit_env, check=True, capture_output=True)
            with mock.patch.object(daily_brief, "PERSONAL_REPOS", ("user-skills",)):
                rows, warnings = daily_brief.collect_git(root, YESTERDAY)
        self.assertEqual([row["subject"] for row in rows], ["late", "start"]); self.assertFalse(warnings)

    def test_canonical_paginated_linear_collection_includes_closed_and_personal_children(self):
        class Paged(linear_sync.GraphQLClient):
            def __init__(self): self.requests = []
            def execute(self, query, variables):
                self.requests.append(variables)
                if variables["after"] is None:
                    return {"issues": {"nodes": [issue("done", state="Done", state_type="completed"), issue("root", "[Root] Personal")], "pageInfo": {"hasNextPage": True, "endCursor": "next"}}}
                return {"issues": {"nodes": [issue("child", parent={"id": "root"})], "pageInfo": {"hasNextPage": False}}}
        client = Paged()
        rows, warnings = daily_brief.collect_linear(client, TODAY)
        self.assertEqual([row["id"] for row in rows], ["done", "child"]); self.assertFalse(warnings)
        self.assertEqual([call["after"] for call in client.requests], [None, "next"])

    def test_propose_creates_then_updates_idempotently_with_correct_parent_owner(self):
        client = FakeClient()
        first = daily_brief.propose(client, TITLE, MARKER + "\nbody")
        second = daily_brief.propose(client, TITLE, MARKER + "\nupdated")
        self.assertEqual([kind for kind, _ in client.mutations], ["create", "update"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["team_id"], "tia"); self.assertEqual(first["state_id"], "todo")
        for row in (first, second):
            self.assertIsNone(row["parent_id"])
            self.assertEqual(row["project_id"], "proj-user-skills")
            self.assertEqual(row["project_milestone_id"], "ms-skills-workflow")
            self.assertEqual(row["assignee_id"], "0680d5e4-720a-4724-a1d4-b9660c0d1495")
        self.assertTrue(second["clear_parent"])
        self.assertNotIn("state_id", second)
        self.assertEqual(client.list_calls, [("TIA", None), ("TIA", None)])
        override = daily_brief.propose(client, TITLE, MARKER + "\nexplicit", "TIA-375")
        self.assertEqual(override["parent_id"], "parent")
        self.assertNotIn("clear_parent", override)

    def test_propose_auto_closes_and_unassigns_prior_daily_briefs(self):
        prior = issue(
            "prior-brief",
            "[Daily Brief 2026-11-14] 昨日汇总 (11-13) 与今日 Todo (11-14)",
            "Todo",
            "unstarted",
            description="<!-- GTT-LINEAR-DEDUP:daily-brief-2026-11-14 -->\nbody",
            assignee={"id": daily_brief.OWNER_ID},
        )
        client = FakeClient([prior])
        client.states.append({"id": "done", "name": "Done", "type": "completed"})
        created = daily_brief.propose(client, TITLE, MARKER + "\nbody")
        self.assertEqual(created["id"], "created")
        self.assertEqual(created["assignee_id"], daily_brief.OWNER_ID)
        self.assertEqual(
            client.mutations[0],
            ("update", {"id": "prior-brief", "assignee_id": None, "clear_assignee": True, "state_id": "done"}),
        )

    def test_exact_comment_not_prose_and_marker_preferred_over_title(self):
        prose = issue("TIA-446", "Implement generator", description="Mentions daily-brief-2026-11-15 in prose")
        title_only = issue("fallback", TITLE)
        marked = issue("marked", "Renamed", description=MARKER)
        client = FakeClient([prose, title_only, marked])
        result = daily_brief.propose(client, TITLE, MARKER)
        self.assertEqual(result["id"], "marked")
        self.assertEqual(client.mutations[0][0], "update")
        client = FakeClient([prose])
        self.assertEqual(daily_brief.propose(client, TITLE, MARKER)["id"], "created")

    def test_duplicate_preference_title_fallback_and_state_preservation(self):
        for state, state_type in (("In Progress", "started"), ("In Review", "started"), ("Done", "completed")):
            with self.subTest(state=state):
                canceled = issue("canceled", TITLE, "Canceled", "canceled", description=MARKER)
                active = issue("existing", TITLE, state, state_type, description=MARKER)
                client = FakeClient([canceled, active])
                result = daily_brief.propose(client, TITLE, MARKER)
                self.assertEqual(result["id"], "existing"); self.assertNotIn("state_id", result)
        client = FakeClient([issue("old", TITLE, "Canceled", "canceled"), issue("fallback", TITLE, "Done", "completed")])
        result = daily_brief.propose(client, TITLE, MARKER)
        self.assertEqual(result["id"], "fallback"); self.assertNotIn("state_id", result)
        client = FakeClient([issue("canceled-marker", "Old title", "Canceled", "unstarted", description=MARKER), issue("title-active", TITLE)])
        result = daily_brief.propose(client, TITLE, MARKER)
        self.assertEqual(result["id"], "canceled-marker"); self.assertEqual(result["state_id"], "todo")

    def test_wrong_or_unverifiable_parent_and_missing_todo_do_not_mutate(self):
        for team in ({"key": "OTHER", "id": "other"}, {}, {"id": "other"}):
            client = FakeClient(); client.parent["team"] = team
            with self.assertRaises(ValueError): daily_brief.propose(client, TITLE, MARKER, "TIA-375")
            self.assertFalse(client.mutations)
        for existing in ([], [issue("old", TITLE, "Canceled", "canceled", description=MARKER)]):
            client = FakeClient(existing); client.states = []
            with self.assertRaises(ValueError): daily_brief.propose(client, TITLE, MARKER)
            self.assertFalse(client.mutations)
        client = FakeClient([issue("done", TITLE, "Done", "completed", description=MARKER)]); client.states = []
        self.assertNotIn("state_id", daily_brief.propose(client, TITLE, MARKER))

    def test_candidate_enumeration_failure_never_uses_unsafe_fallback(self):
        client = FakeClient(); client.read_error = RuntimeError("secret-api-token")
        with self.assertRaises(RuntimeError): daily_brief.propose(client, TITLE, MARKER)
        self.assertFalse(client.mutations)

    def test_generate_publication_no_client_no_result_and_errors_fail_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for client, proposal in ((None, None), (FakeClient(), None), (FakeClient(), RuntimeError("secret-token"))):
                with self.subTest(client=client), mock.patch.object(daily_brief, "_proposal_lock", return_value=contextlib.nullcontext()), mock.patch.object(daily_brief, "propose", side_effect=proposal if isinstance(proposal, Exception) else None, return_value=proposal):
                    result = daily_brief.generate(TODAY, dev_root=root, handoff_root=root, client=client, propose_linear=True)
                self.assertFalse(result["ok"]); self.assertIn("publication failed", str(result["warnings"]))
                self.assertIn("Publication warning", result["markdown"]); self.assertNotIn("secret-token", json.dumps(result))

    def test_publish_buddy_brief_writes_native_snapshot_without_herdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            jobs = Path(tmp) / "jobs"
            runner = mock.Mock(side_effect=AssertionError("native delivery must not call Herdr"))
            markdown = "## 🎯 今日 Todo\n- [ ] **[1] 选择方案** · `echo ok` · [TIA-1](https://linear.app/tianpeili/issue/TIA-1)\n\n---\n\n## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · 11-30）\n秘书摘要"
            first = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown=markdown, linear_issue={"url": "https://linear.app/tianpeili/issue/TIA-1"}, jobs_root=jobs, runner=runner)
            self.assertTrue(first["ok"]); self.assertTrue(first["created"])
            self.assertEqual(first["route"], "cindy_native_schedule")
            self.assertTrue(first["herdr_spawn_disabled"])
            self.assertEqual((jobs / "daily-brief/latest-buddy-brief.md").read_text(), markdown)
            state = json.loads((jobs / "daily-brief/state.json").read_text())
            self.assertEqual(state["lastDeliveredDate"], TODAY.isoformat())
            self.assertEqual(state["route"], "cindy_native_schedule")
            self.assertTrue(state["herdr_spawn_disabled"])
            skipped = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown=markdown, jobs_root=jobs, runner=runner)
            self.assertEqual(skipped["skipped"], "already_delivered")
            forced = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown=markdown, jobs_root=jobs, runner=runner, force=True)
            self.assertTrue(forced["ok"])
            self.assertEqual(runner.call_count, 0)

    def test_publish_buddy_brief_delivers_idempotently_to_cindy_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cindy_root = root / "CindyGlobal"
            cindy_root.mkdir()
            db_path = cindy_root / "cindy-test.db"
            with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
                conn.executescript(
                    """
                    CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL, model TEXT NOT NULL,
                        effort TEXT NOT NULL, permission_mode TEXT NOT NULL, status TEXT NOT NULL,
                        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, agent_kind TEXT NOT NULL,
                        source TEXT NOT NULL, workspace_kind TEXT NOT NULL, last_activity_at INTEGER,
                        cleared_at INTEGER);
                    CREATE TABLE bot_profiles (id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
                        description TEXT NOT NULL, avatar TEXT NOT NULL, avatar_color TEXT NOT NULL,
                        status TEXT NOT NULL, current_version INTEGER NOT NULL, canonical_session_id TEXT,
                        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
                    CREATE TABLE bot_profile_versions (id TEXT PRIMARY KEY, bot_id TEXT NOT NULL,
                        version INTEGER NOT NULL, identity_source TEXT NOT NULL, capabilities_json TEXT NOT NULL,
                        created_at INTEGER NOT NULL, UNIQUE(bot_id, version));
                    CREATE TABLE bot_session_links (id TEXT PRIMARY KEY, bot_id TEXT NOT NULL,
                        session_id TEXT NOT NULL, profile_version INTEGER NOT NULL, role TEXT NOT NULL,
                        created_at INTEGER NOT NULL);
                    CREATE TABLE messages (id TEXT PRIMARY KEY, client_id TEXT NOT NULL, session_id TEXT NOT NULL,
                        role TEXT NOT NULL, content TEXT NOT NULL, created_at INTEGER NOT NULL,
                        agent_meta TEXT, rewind_at INTEGER, UNIQUE(session_id, client_id));
                    CREATE VIRTUAL TABLE messages_fts USING fts5(message_id UNINDEXED, session_id UNINDEXED, role UNINDEXED, content);
                    CREATE TABLE messages_fts_rows (fts_rowid INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, message_id TEXT NOT NULL UNIQUE);
                    CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages WHEN new.rewind_at IS NULL
                        BEGIN INSERT OR IGNORE INTO messages_fts_rows(message_id) VALUES (new.id);
                              INSERT OR REPLACE INTO messages_fts(rowid, message_id, session_id, role, content)
                              SELECT fts_rowid, new.id, new.session_id, new.role, new.content FROM messages_fts_rows WHERE message_id = new.id; END;
                    CREATE TRIGGER messages_fts_update AFTER UPDATE OF id, session_id, role, content, rewind_at ON messages
                        BEGIN DELETE FROM messages_fts WHERE rowid = (SELECT fts_rowid FROM messages_fts_rows WHERE message_id = old.id);
                              INSERT OR IGNORE INTO messages_fts_rows(message_id) SELECT new.id WHERE new.rewind_at IS NULL;
                              INSERT OR REPLACE INTO messages_fts(rowid, message_id, session_id, role, content)
                              SELECT fts_rowid, new.id, new.session_id, new.role, new.content FROM messages_fts_rows WHERE message_id = new.id AND new.rewind_at IS NULL; END;
                    CREATE TRIGGER trg_chat_rewind_clean_vec AFTER UPDATE OF rewind_at ON messages
                        BEGIN SELECT RAISE(ABORT, 'vec0 trigger must not fire'); END;
                    """
                )
            runner = mock.Mock(side_effect=AssertionError("native delivery must not call Herdr"))
            markdown = "# 每日秘书\n交付摘要"
            first = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown=markdown, jobs_root=root / "jobs", cindy_root=cindy_root, runner=runner)
            forced = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown=markdown + "\n更新", jobs_root=root / "jobs", cindy_root=cindy_root, force=True, runner=runner)
            self.assertTrue(first["cindy_delivered"])
            self.assertTrue(forced["cindy_delivered"])
            self.assertEqual(first["bot_id"], "bot_1796018800000_buddiesdaily")
            self.assertEqual(first["canonical_session_id"], "68f5d5e2-0600-4b8d-9b88-202611300600")
            self.assertEqual(runner.call_count, 0)
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                rows = conn.execute("SELECT role, content, rewind_at FROM messages ORDER BY role").fetchall()
                self.assertEqual(rows[0][0], "assistant")
                self.assertEqual(rows[0][1], markdown + "\n更新")
                self.assertEqual(json.loads(rows[1][1])["text"], f"[UI_ACTION_TRIGGER] 每日秘书 06:00 CST 自动汇总 ({TODAY.isoformat()})")
                self.assertTrue(all(rewind_at is None for _, _, rewind_at in rows))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM bot_profiles").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM bot_session_links").fetchone()[0], 1)

    def test_publish_buddy_brief_without_cindy_database_still_writes_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = secretary.publish_buddy_brief(TODAY, title=TITLE, markdown="summary", jobs_root=root / "jobs", cindy_root=root / "missing")
            self.assertTrue(result["ok"])
            self.assertFalse(result["cindy_delivered"])
            self.assertTrue((root / "jobs/daily-brief/latest-buddy-brief.md").exists())

    def test_generate_buddy_dry_run_has_no_herdr_calls_or_filesystem_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = mock.Mock(side_effect=AssertionError("dry-run must not call Herdr"))
            result = daily_brief.generate(TODAY, dev_root=root, handoff_root=root, client=FakeClient([issue("TIA-1", priority=1)]), publish_buddy=True, dry_run=True, buddy_runner=runner)
            self.assertTrue(result["ok"])
            self.assertEqual(result["buddy_delivery"]["dry_run"], True)
            self.assertEqual(runner.call_count, 0)
            self.assertEqual(list(root.rglob("*")), [])

    def test_main_missing_credentials_publication_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LINEAR_DAILY_BRIEF_DEV_ROOT": tmp, "LINEAR_DAILY_BRIEF_HANDOFF_ROOT": tmp}), mock.patch.object(daily_brief, "_load_linear_client", return_value=None), contextlib.redirect_stdout(io.StringIO()) as output:
            code = daily_brief.main(["--date", "2026-11-15", "--propose-linear", "--json"])
        self.assertEqual(code, 1); self.assertFalse(json.loads(output.getvalue())["ok"])

    def test_loader_dry_run_passes_no_refresh_and_reads_without_writes(self):
        client = FakeClient([issue("TIA-1", priority=1)])
        module = mock.Mock()
        module.load_api_key.return_value = "fixture-key"
        module.GraphQLClient.return_value = client
        with mock.patch.object(daily_brief.importlib.util, "module_from_spec", return_value=module), mock.patch.object(daily_brief.importlib.util, "spec_from_file_location") as spec:
            def execute_module(module):
                self.assertTrue(daily_brief.sys.dont_write_bytecode)
            spec.return_value.loader.exec_module.side_effect = execute_module
            with mock.patch.object(daily_brief.sys, "dont_write_bytecode", False):
                loaded = daily_brief._load_linear_client(dry_run=True)
                self.assertFalse(daily_brief.sys.dont_write_bytecode)
        module.GraphQLClient.assert_called_once_with("fixture-key", allow_refresh=False)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.dict(os.environ, {"LINEAR_DAILY_BRIEF_LOCK": str(root / "must-not-create" / "lock")}), mock.patch.object(daily_brief, "_proposal_lock", side_effect=AssertionError("Dry-run lock")), mock.patch.object(daily_brief, "propose", side_effect=AssertionError("Dry-run publication")):
                result = daily_brief.generate(TODAY, dev_root=root, handoff_root=root, client=loaded, propose_linear=True, dry_run=True)
            self.assertFalse(list(root.iterdir()))
        self.assertTrue(result["ok"]); self.assertIsNone(result["linear_issue"])
        self.assertEqual(len(result["todo_items"]), 1)
        self.assertEqual(client.list_calls, [("TIA", None)]); self.assertFalse(client.mutations)

    def test_email_action_pipeline_extracts_workiq_target_links_stages_plan_and_enters_daily_brief_needs_decision(self):
        pipeline_spec = importlib.util.spec_from_file_location(
            "email_action_pipeline", ROOT / "skills/linear-board/scripts/email-action-pipeline.py"
        )
        pipeline = importlib.util.module_from_spec(pipeline_spec)
        assert pipeline_spec.loader
        pipeline_spec.loader.exec_module(pipeline)

        raw_applink = (
            "https://outlook.office.com/mail/MBX%3A00000000-0000-4000-8000-000000000001%40"
            "00000000-0000-4000-8000-000000000002/applink/read/"
            "AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A6LMpo9Of7EymTgIos9RPlAAPt2c6RAAA/"
            "?ds=alice%40example.com&ai=OID%3A00000000-0000-4000-8000-000000000003%40"
            "00000000-0000-4000-8000-000000000002&as=alice%40example.com&au=alice"
        )
        workiq_payload = {
            "isError": False,
            "response": (
                "1. **[[EXTERNAL] The uploaded build for 微软必应 has one or more issues.]("
                + raw_applink
                + "&EntityRepresentationId=00000000-0000-4000-8000-000000000004)**\n"
                "   - **Sender:** App Store Connect `<no_reply@email.apple.com>`\n"
                "   - **Received:** Nov 17, **16:08**\n"
                "   - **What they want:** Correct **ITMS-90683** in a subsequent build by adding "
                "`NSLocationAlwaysAndWhenInUseUsageDescription` to the **BingChina.app Info.plist**.\n"
                "   - **Urgency:** Next-delivery fix.\n"
                "   - **Context:** It applies to 微软必应 version/build **34.6.441116001**. "
                f"[3]({raw_applink}#0a4909)\n"
                "2. **[Ignite week is here!](https://outlook.office.com/mail/MBX/applink/read/AAkALgFYI1234567890/)**\n"
                "   - **Sender:** Viva Engage\n"
                "   - **What they want:** **No action.** FYI announcement only. "
                "[4](https://outlook.office.com/mail/MBX/applink/read/AAkALgFYI1234567890/#763596)\n"
            ),
            "artifacts": [{
                "artifactId": "art-1",
                "parts": [
                    {"text": ""},
                    {"data": {
                        "0a4909": {"targetLink": raw_applink, "isCitedInResponse": True},
                        "763596": {"targetLink": "https://outlook.office.com/mail/MBX/applink/read/AAkALgFYI1234567890/", "isCitedInResponse": True},
                    }},
                ],
            }],
        }
        list_shaped_payload = {
            "response": workiq_payload["response"],
            "artifacts": [{
                "parts": [{"data": [
                    {"citationId": "0a4909", "targetLink": raw_applink, "isCitedInResponse": True},
                    {"citationId": "763596", "targetLink": "https://outlook.office.com/mail/MBX/applink/read/AAkALgFYI1234567890/"},
                ]}],
            }],
        }
        for payload in (workiq_payload, list_shaped_payload):
            emails = pipeline.extract_emails_from_workiq(payload)
            self.assertEqual(len(emails), 2)
            self.assertEqual(
                emails[0]["email_item_id"],
                "AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A6LMpo9Of7EymTgIos9RPlAAPt2c6RAAA",
            )
            self.assertEqual(emails[0]["target_link"], raw_applink)
            self.assertNotIn("#", emails[0]["target_link"])
            self.assertNotIn("EntityRepresentationId", emails[0]["target_link"])

        router_calls = []

        def fake_router(argv, _timeout):
            router_calls.append(argv)
            self.assertIn("--plan", argv)
            self.assertNotIn("--apply", argv)
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps({
                    "schema_version": 1,
                    "plan_id": "m2p-itms90683",
                    "targets": [{
                        "topic_id": "sapphire-china-bugs",
                        "target_repo": "bing-growth-sapphire-app",
                        "m2_status": "EXISTING_M2",
                        "herdr_target": "m2-sapphire-china-bugs",
                        "session_id": "m2-sapphire-china-bugs",
                        "sub_prompt": argv[argv.index("--message") + 1],
                        "wave_order": 1,
                    }],
                }),
                "",
            )

        with tempfile.TemporaryDirectory() as tmp:
            plans_dir = Path(tmp) / "email-action-plans"
            client = FakeClient()
            client.labels = [{"id": "lbl-needs", "name": "Needs Decision"}]
            orig_meta = client.team_metadata
            client.team_metadata = lambda key: {**orig_meta(key), "labels": {"nodes": client.labels}}

            synthetic_owner_id = "00000000-0000-4000-8000-000000000099"
            orig_owner_id = pipeline.OWNER_USER_ID
            pipeline.OWNER_USER_ID = synthetic_owner_id
            try:
                first_run = pipeline.ingest_workiq_payload(
                    workiq_payload,
                    plans_dir=plans_dir,
                    client=client,
                    propose_linear=True,
                    runner=fake_router,
                )
                self.assertTrue(first_run["ok"])
                self.assertEqual(first_run["actionable_count"], 1)
                self.assertEqual(first_run["skipped_count"], 1)
                item = first_run["actionable"][0]
                self.assertEqual(item["slug"], "bingchina-itms-90683")
                self.assertTrue(Path(item["plan_file"]).is_file())
                self.assertEqual(Path(item["plan_file"]).stat().st_mode & 0o777, 0o600)
                self.assertFalse(item["linear"]["deduplicated"])
                self.assertEqual(client.mutations[0][0], "create")
                self.assertEqual(client.mutations[0][1]["label_ids"], ["lbl-needs"])
                self.assertEqual(client.mutations[0][1]["assignee_id"], synthetic_owner_id)

                second_run = pipeline.ingest_workiq_payload(
                    workiq_payload,
                    plans_dir=plans_dir,
                    client=client,
                    propose_linear=True,
                    runner=fake_router,
                )
            finally:
                pipeline.OWNER_USER_ID = orig_owner_id
            self.assertTrue(second_run["actionable"][0]["linear"]["deduplicated"])
            self.assertEqual([m[0] for m in client.mutations], ["create", "update"])

            created_desc = client.mutations[0][1]["description"].replace(
                f'"email_url": "{raw_applink}"',
                f'"email_url": "[{raw_applink}](<{raw_applink}>)"',
            )
            created_issue = issue(
                "TIA-562",
                client.mutations[0][1]["title"],
                "Todo",
                "unstarted",
                description=created_desc,
                project={"name": "Work Business"},
                labels={"nodes": [{"name": "Needs Decision"}]},
            )
            prose_issue = issue(
                "TIA-561",
                "[Workflow] Bing doc with placeholder",
                "In Progress",
                "started",
                project={"name": "Work Business"},
                description='Prose mentions `<!-- GTT-EMAIL-ACTION:v1 {"email_item_id": "...", "plan_file": "..."} -->`',
            )
            eligible, warnings = daily_brief.collect_linear(FakeClient([created_issue, prose_issue]), TODAY)
            self.assertEqual([row["identifier"] for row in eligible], ["TIA-562"])
            self.assertFalse(warnings)

            markdown, todos = daily_brief.render_brief(TODAY, eligible, [], [], [])
            self.assertEqual(daily_brief.validate_markdown(markdown), [])
            self.assertEqual(len(todos), 1)
            self.assertEqual(todos[0]["group"], "needs")
            self.assertIn(f"[📧 打开原邮件]({raw_applink})", markdown)
            self.assertIn("[TIA-562](https://linear.app/test/TIA-562)", markdown)

    def test_render_dual_zone_brief_surfaces_skill_retro_digest_proposals_cleanly(self):
        plan_a, todos = daily_brief.render_brief(TODAY, [issue("TIA-1", "Ship gateway", priority=1)], [], [], [])
        patrol_digest = {
            "skills-roi-diagnostic": {
                "loop_id": "skills-roi-diagnostic",
                "date": TODAY.isoformat(),
                "actionable": True,
                "has_delta": True,
                "delta_count": 2,
                "summary": "四层技能自演进巡检发现 2 项高信号改进提案。",
                "items": [
                    {
                        "what": "消除脚本参数路障 `team-lead/goal-supervisor.py`",
                        "why": "`goal-supervisor.py` 触发 3 次参数报错，需补自解释提示",
                    }
                ],
                "skill_retro": {
                    "schema": "skill-retro-diagnostic/v1",
                    "sample_size": 62,
                    "slow_flywheel_ready": True,
                    "high_signal_proposals_count": 2,
                    "observation_pool_count": 1,
                    "proposals": [
                        {
                            "id": "skill-retro-l2-roadblock-team-lead",
                            "skill": "team-lead",
                            "layer": "L2",
                            "category": "rigid_roadblock",
                            "priority": "P1",
                            "title": "[Skill Retro L2] 消除脚本参数路障 `team-lead/goal-supervisor.py`（S10 / a1b2c3d4）",
                            "plain_reason": "运行 python3 skills/team-lead/scripts/goal-supervisor.py --bad 触发 3 次报错，需补自解释提示",
                            "action": "Emit valid flags on exit=2",
                        },
                        {
                            "id": "skill-retro-l1-unwired-my-designer",
                            "skill": "my-designer",
                            "layer": "L1",
                            "category": "unwired_disconnected_drawer",
                            "priority": "P2",
                            "human_what": "补齐断链抽屉 `my-designer/a11y.md` 的自解释路由",
                            "human_why": "`my-designer` 脚本报错后未引导读取对应抽屉",
                            "plain_reason": "`my-designer` 脚本报错后未引导读取对应抽屉",
                            "action": "Wire self-disclosing stderr pointer",
                        },
                    ],
                },
            }
        }
        dz_md = daily_brief.render_dual_zone_brief(
            TODAY,
            plan_a,
            todos,
            rollup_counts={"linear": 0, "commits": 0, "prs": 0, "events": 0},
            patrol_digest=patrol_digest,
        )
        dz_verify = daily_brief._load_issue_brief_module().verify_dual_zone_issue(dz_md)
        self.assertTrue(dz_verify["ok"], dz_verify)
        upper_zone = dz_md.split("<details>", 1)[0]
        lower_zone = dz_md.split("<details>", 1)[1]
        self.assertIn("含 2 项技能自演进提案", upper_zone)
        self.assertIn("goal-supervisor.py", upper_zone)
        self.assertIn("my-designer/a11y.md", upper_zone)
        self.assertNotIn("S10", upper_zone)
        self.assertNotIn("a1b2c3d4", upper_zone)
        self.assertIn("4-Layer Skill Retro Digest (`retro_story_engine.py skill-retro`)", lower_zone)
        self.assertIn("`slow_flywheel_ready=True`", lower_zone)
        self.assertEqual(daily_brief.validate_markdown(plan_a), [])


class BuddiesSecretaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.dev_root = self.root / "Development"
        self.jobs_root = self.root / "Library/Application Support/AIDash/jobs"
        self.target = date(2026, 11, 29)
        home_patch = mock.patch.object(Path, "home", return_value=self.root)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        original_read = secretary._read_json

        def guarded_read(path):
            if path is not None:
                self.assertTrue(path.is_relative_to(self.root), f"Non-hermetic read: {path}")
            return original_read(path)

        read_patch = mock.patch.object(secretary, "_read_json", side_effect=guarded_read)
        self.read_json = read_patch.start()
        self.addCleanup(read_patch.stop)

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def card(self, name, updated, folder="concepts", category="AIDash", blog_published=None, source_url=""):
        path = self.dev_root / "Personal/knowledge-vault" / folder / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        extra = (f"blog_published: {blog_published}\n" if blog_published is not None else "") + (f"source_url: '{source_url}'\n" if source_url else "")
        path.write_text(f"---\ntitle: '{name}'\nupdated: {updated}\nsource_repo: '{category}'\n{extra}---\n"
                        f"## ⚡ 一句话本质（TL;DR）\n> {name} takeaway TIA-800 #999\n", encoding="utf-8")
        return path

    def collect(self, **kwargs):
        kwargs.setdefault("dev_root", self.root / "fixture-dev")
        return secretary.collect_and_render_buddies_secretary(self.target, **kwargs)

    def assert_valid_section(self, section):
        markdown, _ = daily_brief.render_brief(self.target, [], [], [], [], buddies_section=section)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertEqual(sum(line.startswith("### ") for line in markdown.splitlines()), 4)
        self.assertFalse(any(line.startswith("| **") for line in section.splitlines()))
        unlinked = re.sub(r"\[[^\]]+\]\([^)]*\)", "", section)
        self.assertIsNone(re.search(r"\bTIA-\d+\b|(?<!\w)#\d+\b", unlinked))

    def test_issue_url_requires_exact_issue_and_linear_host(self):
        canonical = "https://linear.app/tianpeili/issue/TIA-1129/custom-slug"
        fallback = "https://linear.app/tianpeili/issue/TIA-1129"
        cases = [
            ({"identifier": "TIA-1129", "url": canonical}, canonical),
            ({"identifier": "TIA-1127", "url": canonical}, fallback),
            ({"url": canonical}, fallback),
            ({"identifier": "TIA-1129", "url": "https://github.com/LeePepe/AIDash/pull/351"}, fallback),
            ({"identifier": "TIA-1129", "url": "https://evil.example/linear.app/issue/TIA-1129"}, fallback),
            ({"identifier": "TIA-1129", "url": "https://linear.app.evil.example/issue/TIA-1129"}, fallback),
            ({"identifier": "TIA-1129", "url": "javascript:alert(1)"}, fallback),
        ]
        for item, expected in cases:
            with self.subTest(item=item):
                self.assertEqual(secretary._issue_url(item, "TIA-1129"), expected)
        section, payload = self.collect(prs=[{"repo": "LeePepe/AIDash", "number": 351,
            "title": "TIA-1129 TIA-1127 Fix pipeline", "merged_at": "2026-11-28T05:00:00+08:00",
            "url": "https://github.com/LeePepe/AIDash/pull/351"}])
        self.assertIn(f"[TIA-1129]({fallback})", section)
        self.assertIn("[TIA-1127](https://linear.app/tianpeili/issue/TIA-1127)", section)
        self.assertIn("[#351](https://github.com/LeePepe/AIDash/pull/351)", section)
        self.assertEqual(payload["highlights"][0]["summary"], "Fix pipeline")
        self.assert_valid_section(section)

    def test_yesterday_windows_for_all_four_completion_sources_and_buddies(self):
        for target in (date(2026, 11, 29), date(2026, 11, 28)):
            with self.subTest(target=target):
                self.target = target
                rows = {"linear": [], "prs": [], "commits": [], "events": []}
                for offset, label in ((-2, "Old"), (-1, "Yesterday"), (0, "Today")):
                    day = target + timedelta(days=offset)
                    stamp = f"{day.isoformat()}T00:00:00+08:00"
                    rows["linear"].append(issue(f"TIA-{offset + 10}", f"{label} issue", "Done", "completed", completedAt=stamp))
                    rows["prs"].append({"repo": "LeePepe/AIDash", "number": offset + 20, "title": f"{label} PR", "merged_at": stamp, "changed_files": 6})
                    rows["commits"].append({"repo": "VitalStride", "sha": f"abc{offset + 3}", "subject": f"{label} commit", "timestamp": stamp})
                    rows["events"].append({"goal": "cycling-ui-demo", "note": f"{label} event", "EVT": "GOAL_DONE", "timestamp": stamp})
                rows["linear"].append(issue("TIA-99", "Canceled issue", "Canceled", "canceled", completedAt=f"{target - timedelta(days=1)}T05:00:00+08:00"))
                rows["events"].append({"goal": "wf03", "note": "Not completed", "EVT": "TASK_STARTED", "timestamp": f"{target - timedelta(days=1)}T05:00:00+08:00"})
                section, payload = self.collect(**rows)
                # All 4 yesterday completion sources enter buddies, while highlights only surface high-threshold PR milestones
                self.assertEqual({row["space"] for row in payload["buddies"]}, {"AIDash", "VitalStride", "CyclingApp", "skills-workflow"})
                self.assertEqual([row["source"] for row in payload["highlights"]], ["pr"])
                self.assertEqual(len(payload["highlights"]), 1)
                self.assertEqual(payload["yesterday"], (target - timedelta(days=1)).isoformat())
                self.assertNotIn("Today", section)
                self.assertNotIn("Old", section)
                self.assertNotIn("Canceled", section)
                self.assert_valid_section(section)

    def test_utc_boundaries_top_three_high_threshold_ranking_and_deduplication(self):
        spaces = ("LeePepe/AIDash", "LeePepe/VitalStride", "LeePepe/VoxPocket", "LeePepe/user-skills")
        prs = [{"repo": spaces[number % len(spaces)], "number": number, "title": f"Delivery {number}",
                "merged_at": "2026-11-27T16:00:00Z", "changed_files": number} for number in range(1, 8)]
        prs += [dict(prs[-1]), {"repo": "LeePepe/AIDash", "number": 99, "title": "Today boundary", "merged_at": "2026-11-28T16:00:00Z"}]
        section, payload = self.collect(prs=prs, commits=[{"repo": "AIDash", "subject": "Low impact", "sha": "abc", "timestamp": "2026-11-28T15:59:59Z"}])
        self.assertEqual(len(payload["highlights"]), 3)
        self.assertEqual([row["summary"] for row in payload["highlights"]], ["Delivery 7", "Delivery 6", "Delivery 5"])
        self.assertEqual(len({row["space"] for row in payload["highlights"]}), 3)
        self.assertTrue(all(row["score"] >= 35 for row in payload["highlights"]))
        self.assertNotIn("Today boundary", section)
        self.assertTrue(all(row["source"] == "pr" for row in payload["highlights"]))
        self.assert_valid_section(section)

    def test_canonical_spaces_from_slugs_references_and_map_specializations(self):
        cases = [("us-5-ui-bug-eval-gates", "skills-workflow"), ("us-rag-knowledge-and-tools", "skills-workflow"),
                 ("us-my-designer-gates", "skills-design"), ("us-agent-retro-locks", "skills-retro-story"),
                 ("vs-row-harmony-1031", "VitalStride"), ("vs-tf-ssd-paths", "VitalStride"),
                 ("cycling-ui-demo", "CyclingApp"), ("wf03-prmon", "skills-workflow"), ("wf-bridge", "skills-workflow"),
                 ("wfbridge", "skills-workflow")]
        for slug, expected in cases:
            with self.subTest(slug=slug):
                self.assertEqual(secretary._space({"goal": slug}), expected)
        for field in ("ref", "pr", "url"):
            for reference in ("https://github.com/LeePepe/VitalStride/pull/12", "LeePepe/VitalStride#12"):
                with self.subTest(field=field, reference=reference):
                    self.assertEqual(secretary._space({"goal": "generic-delivery", field: reference}), "VitalStride")
        self.assertEqual(secretary._space({"repo": "user-skills", "title": "knowledge-digest implementation"}), "skills-research-knowledge")
        self.assertEqual(secretary._space({"repo": "Personal", "title": "Daily Learn"}), "学习与写博客")

    def test_buddy_aggregation_deduplicates_and_prefers_informative_notes(self):
        active = [{"goal": slug, "title": slug} for slug in ("cycling-ui-demo", "cycling-new-demo")]
        active += [{"goal": "us-5-ui-bug-eval-gates", "title": "us-5-ui-bug-eval-gates", "note": "编排门禁加固 TIA-46"},
                   {"goal": "wf03-prmon", "title": "wf03-prmon"}]
        active += [{"goal": "cycling-ui-demo", "title": "cycling-ui-demo", "note": "交付骑行预览 TIA-44", "repo": "CyclingApp"},
                   {"goal": "cycling-new-demo", "title": "cycling-new-demo", "note": "交付骑行预览 TIA-45", "repo": "CyclingApp"}]
        for excluded in ("sapphire-notification", "flightbook", "webiq-search", "work-recruitment"):
            active.append({"goal": excluded, "title": "Work business"})
        section, payload = self.collect(ledger_active=active)
        buddies = {row["space"]: row for row in payload["buddies"]}
        self.assertEqual(set(buddies), {"CyclingApp", "skills-workflow"})
        self.assertEqual(buddies["CyclingApp"]["summary"], "交付骑行预览")
        self.assertEqual(len(buddies["CyclingApp"]["refs"]), 2)
        self.assertEqual(section.count("| `CyclingApp` |"), 1)
        self.assertNotIn("cycling-ui-demo", section)
        self.assert_valid_section(section)

    def test_substantive_deliveries_drop_superseded_notes_and_order_refs(self):
        section, payload = self.collect(
            prs=[{"repo": "LeePepe/VitalStride", "number": 535, "title": "VitalStride delivery", "merged_at": "2026-11-28T12:00:00+08:00"}],
            events=[{"goal": "vs-route-cleanup", "note": "outcome=superseded TIA-924", "EVT": "DONE", "timestamp": "2026-11-28T13:00:00+08:00"}],
        )
        row = next(item for item in payload["buddies"] if item["space"] == "VitalStride")
        self.assertTrue(any(ref.startswith("[#535]") for ref in row["refs"]))
        self.assertNotIn("TIA-924", section)
        self.assertEqual(row["refs"][0], "[#535](https://github.com/LeePepe/VitalStride/pull/535)")
        self.assert_valid_section(section)

    def test_default_host_jobs_root_reads_state_and_aidata_work_status(self):
        self.write_json(self.jobs_root / "aidata-digest/state.json", {"status": "idle", "lastResult": "success", "sourceAsOf": "2026-11-29",
            "durationSec": 274, "overviewMd": "**数仓完成** TIA-71 #351"})
        self.write_json(self.jobs_root / "aidata-digest/work-status.json", {"goals": [
            {"goal_id": "vs-work-status", "title": "昨日步态产出", "latest_activity_at": "2026-11-28T12:00:00+08:00"},
            {"goal_id": "us-active", "title": "今晨编排进行中", "latest_activity_at": "2026-11-28T21:00:00Z"},
            {"goal_id": "cycling-old", "title": "过期 Goal", "latest_activity_at": "2026-11-27T12:00:00+08:00"},
            {"goal_id": "unassigned", "repo": "workdir", "is_unassigned_bucket": True, "latest_activity_at": "2026-11-29"}]})
        self.write_json(self.dev_root / "work-status.json", {"goals": [{"repo": "Financial", "title": "Wrong root", "latest_activity_at": "2026-11-29"}]})
        for options in ({"dev_root": self.dev_root}, {"use_host_sources": True}):
            with self.subTest(options=options):
                section, payload = self.collect(**options)
                self.assertTrue(payload["use_host_sources"])
                jobs = {row["job"]: row for row in payload["jobs"]}
                self.assertEqual(jobs["aidata-digest"]["summary"], "274s · 数仓完成")
                self.assertEqual(jobs["aidata-digest"]["status"], "✅ 成功")
                self.assertEqual({row["space"] for row in payload["buddies"]}, {"VitalStride", "skills-workflow"})
                self.assertNotIn("Wrong root", section)
                self.assertNotIn("过期 Goal", section)
                self.assert_valid_section(section)

    def test_fixture_sources_never_fall_through_to_default_host_paths(self):
        self.write_json(self.jobs_root / "aidata-digest/state.json", {"sourceAsOf": "2026-11-29", "overviewMd": "Host sentinel"})
        default_buffer = self.root / ".local/share/multica-loops/daily-digest-buffer.json"
        self.write_json(default_buffer, {"entries": {"2026-11-29": {"spec-code-drift-patrol": {"summary": "Host sentinel"}}}})
        explicit_buffer = self.write_json(self.root / "fixture-buffer.json", {"entries": {"2026-11-29": {"spec-code-drift-patrol": {"summary": "Fixture digest"}}}})
        for options in ({}, {"digest_buffer_path": explicit_buffer}, {"patrol_digest": {"skills-roi-diagnostic": {"summary": "Fixture patrol"}}},
                        {"aidash_jobs_root": self.root / "fixture-jobs"}, {"dev_root": self.dev_root, "use_host_sources": False}):
            with self.subTest(options=options):
                self.read_json.reset_mock()
                section, _ = self.collect(**options)
                self.assertNotIn("Host sentinel", section)
                for call in self.read_json.call_args_list:
                    if call.args[0]:
                        self.assertFalse(call.args[0].is_relative_to(self.jobs_root))
                        self.assertNotEqual(call.args[0], default_buffer)
                self.assert_valid_section(section)

    def test_jobs_exact_target_date_all_loops_and_healthy_actionable_outputs(self):
        for target in (date(2026, 11, 29), date(2026, 11, 28)):
            with self.subTest(target=target):
                self.target = target
                entries = {job: {"actionable": True, "coverage": "healthy", "summary": "完成 TIA-90 #12", "durationSec": 0} for job in secretary.JOB_IDS}
                entries["local-herdr-worktree-gc"]["items"] = [{"what": "Dirty worktree drift"}]
                entries["autopilot-health-watchdog"]["items"] = [{"what": "aidata repair", "why": "源采集降级"}]
                entries["spec-code-drift-patrol"]["status"] = "warning"
                buffer_path = self.write_json(self.root / "digest.json", {"entries": {
                    target.isoformat(): entries, (target - timedelta(days=1)).isoformat(): {"skills-roi-diagnostic": {"status": "failed", "summary": "Wrong day"}}}})
                section, payload = self.collect(digest_buffer_path=buffer_path)
                jobs = {row["job"]: row for row in payload["jobs"]}
                self.assertTrue(set(secretary.JOB_IDS).issubset(jobs))
                for job in ("skills-roi-diagnostic", "agent-retro-diagnostic", "backlog-grooming-and-push", "design-taste-evolution"):
                    self.assertEqual(jobs[job]["status"], "✅ 成功")
                    self.assertEqual(jobs[job]["summary"], "0s · 完成")
                for job in ("spec-code-drift-patrol", "local-herdr-worktree-gc", "autopilot-health-watchdog"):
                    self.assertEqual(jobs[job]["status"], "⚠️ 降级")
                self.assertEqual(jobs["aidata-digest"]["status"], "⚠️ 降级")
                self.assertEqual(jobs["daily-learning"]["status"], "✅ 成功")
                self.assertNotIn("Wrong day", section)
                self.assertIn(f"{target:%m-%d} 00:00–06:00 CST", section)
                self.assert_valid_section(section)

    def test_job_status_failure_degradation_and_summary_sanitization(self):
        for entry, expected in (({"status": "idle", "lastResult": "failure"}, "❌ 失败"), ({"ok": False}, "❌ 失败"),
                                ({"lastExitCode": 1}, "❌ 失败"), ({"status": "warning"}, "⚠️ 降级"),
                                ({"coverage": "degraded"}, "⚠️ 降级"), ({"drift": True}, "⚠️ 降级"),
                                ({"actionable": True, "coverage": "healthy", "severity": "high"}, "✅ 成功"),
                                ({"status": "idle", "lastResult": "success"}, "✅ 成功")):
            with self.subTest(entry=entry):
                self.assertEqual(secretary._status_label(entry), expected)
        summary = secretary._job_summary({"durationSec": 12.5, "overviewMd": "**完成** [TIA-12](https://linear.app/tianpeili/issue/TIA-12) PR#22 Other/Repo#33 " + "详细结果" * 30})
        self.assertTrue(summary.startswith("12.5s · 完成"))
        self.assertLessEqual(len(summary), 50)
        self.assertNotRegex(summary, r"TIA-\d+|#\d+")

    def test_aidash_state_dates_and_retro_issue_title_sanitization(self):
        states = {"aidata-digest": {"sourceAsOf": "2026-11-29", "durationSec": 10, "overviewMd": "Today's aidata"},
                  "daily-learning": {"lastRunAt": "2026-11-28T16:05:00Z", "summary": "Today's learning"},
                  "effect-radar": {"lastDeliveredDate": "2026-11-29", "delivered_count": 4, "lastResult": "success"},
                  "linear-bot-bridge": {"lastRunAt": "2026-11-28T15:59:59Z", "updatedAt": "2026-11-28T16:06:00Z", "summary": "Today's bridge"},
                  "teams-digest": {"sourceAsOf": "2026-11-29", "lastRunAt": "2026-11-29T02:00:00+08:00", "summary": "Work teams digest excluded"}}
        for job, state in states.items():
            self.write_json(self.jobs_root / job / "state.json", state)
        linear = [issue("TIA-30", "[Agent Retro 2026-11-29] Audit TIA-92 #90"),
                  issue("TIA-31", "[Skill Retro] 2026-11-29 Skill TIA-93 #91"),
                  issue("TIA-32", "[Agent Retro 2026-11-28] Wrong date")]
        section, payload = self.collect(aidash_jobs_root=self.jobs_root, linear=linear)
        jobs = {row["job"]: row for row in payload["jobs"]}
        self.assertEqual(set(jobs), {"aidata-digest", "daily-learning", "effect-radar", "linear-bot-bridge", "agent-retro-diagnostic", "skills-roi-diagnostic"})
        self.assertNotIn("teams-digest", jobs)
        self.assertIn("Audit", jobs["agent-retro-diagnostic"]["summary"])
        self.assertNotIn("Wrong", section)
        self.assert_valid_section(section)

    def test_historical_job_fallback_ignores_newer_states_and_uses_dated_evidence(self):
        self.target = date(2026, 11, 28)
        for job in secretary.AIDASH_JOB_IDS:
            self.write_json(self.jobs_root / job / "state.json", {"sourceAsOf": "2026-11-29", "summary": "Newer state"})
        self.write_json(self.jobs_root / "aidata-digest/work-status.json", {"time_series": [
            {"day": "2026-11-27", "goals_completed": 3}, {"day": "2026-11-28", "goals_completed": 7}, {"day": "2026-11-29", "goals_completed": 99}]})
        self.card("Historical learning", "2026-11-28")
        self.card("Newer learning", "2026-11-29")
        section, payload = self.collect(dev_root=self.dev_root, aidash_jobs_root=self.jobs_root)
        jobs = {row["job"]: row for row in payload["jobs"]}
        self.assertEqual(set(jobs), {"aidata-digest", "daily-learning"})
        self.assertIn("2026-11-28：完成 7 Goals", jobs["aidata-digest"]["summary"])
        self.assertIn("历史学习输出回读", jobs["daily-learning"]["summary"])
        self.assertNotIn("Newer", section)
        self.assert_valid_section(section)
        self.write_json(self.jobs_root / "aidata-digest/work-status.json", {"time_series": [{"day": "2026-11-27", "goals_completed": 3}]})
        _, payload = self.collect(aidash_jobs_root=self.jobs_root)
        self.assertIn("2026-11-27：完成 3 Goals", payload["jobs"][0]["summary"])
        _, payload = self.collect(aidash_jobs_root=self.jobs_root, patrol_digest={"autopilot-health-watchdog": {
            "items": [{"what": "aidata repair", "why": "源采集降级"}], "actionable": True}})
        self.assertEqual(next(row for row in payload["jobs"] if row["job"] == "aidata-digest")["status"], "⚠️ 降级")

    def test_learning_links_require_verified_blog_publication(self):
        target = self.target
        self.card("PublishedConcept", target.isoformat(), blog_published="true")
        blog_index = self.dev_root / "leepepe.github.io/learn/PublishedConcept/index.html"
        blog_index.parent.mkdir(parents=True, exist_ok=True); blog_index.write_text("ok", encoding="utf-8")
        self.card("Pending Craft", target.isoformat(), folder="craft", source_url="https://github.com/LeePepe/user-skills")
        self.card("Unverified", target.isoformat(), source_url="https://github.com/LeePepe/AIDash")
        self.write_json(self.jobs_root / "daily-learning/state.json", {"sourceAsOf": target.isoformat(), "items": [
            {"title": "Unverified lesson", "url": "https://leepepe.github.io/learn/unverified", "source_uri": "https://example.com/source", "tldr": "Job takeaway"}]})
        linear = [issue("TIA-100", f"[Daily Learn {target.isoformat()}] Learn topic", description="Linear takeaway")]
        section, payload = self.collect(dev_root=self.dev_root, aidash_jobs_root=self.jobs_root, linear=linear)
        rows = {row["title"]: row for row in payload["learning"]}
        self.assertEqual(rows["PublishedConcept"]["url"], "https://leepepe.github.io/learn/PublishedConcept")
        self.assertEqual(rows["PublishedConcept"]["category"], "已发博客")
        for name in ("Pending Craft", "Unverified"):
            self.assertNotIn(f"https://leepepe.github.io/learn/{name}", section)
        self.assertIn("[原文](https://github.com/LeePepe/user-skills)", section)
        self.assertIn("待发博客 · [原文](https://github.com/LeePepe/user-skills) / [TIA-100](https://linear.app/test/TIA-100)", section)
        self.assertIn("[Unverified lesson](https://example.com/source)", section)
        self.assertNotIn("https://leepepe.github.io/learn/unverified", section)
        self.assertIn("[PublishedConcept](https://leepepe.github.io/learn/PublishedConcept)", section)
        self.assert_valid_section(section)

    def test_secretary_markdown_links_tia_issue_and_direct_todo_url(self):
        markdown = secretary.build_secretary_markdown(
            "[Daily Brief 2026-11-29]", [
                {"group": "active", "number": 1, "summary": "选择方案", "ref": ["TIA-42 / [#343](https://github.com/x/y/pull/343)"]},
                {"group": "needs", "number": 2, "summary": "查看邮件", "ref": [], "url": "https://outlook.office.com/mail/id"},
            ], "秘书汇总", linear_issue={"identifier": "TIA-1143"},
            issue_urls={"TIA-1143": "https://linear.app/tianpeili/issue/TIA-1143/brief", "TIA-42": "https://linear.app/tianpeili/issue/TIA-42"})
        self.assertIn("```cindy-ui", markdown)
        self.assertIn("https://linear.app/tianpeili/issue/TIA-1143/brief", markdown)
        self.assertIn("https://github.com/x/y/pull/343", markdown)
        self.assertIn("https://outlook.office.com/mail/id", markdown)
        self.assertNotIn("Linear issue:", markdown)

    def test_secretary_preserves_comparisons_paths_and_bucket_spacing(self):
        self.assertEqual(secretary._plain("enforce <=16KB and >=44pt"), "enforce <=16KB and >=44pt")
        self.assertEqual(secretary._humanize_summary("fix: install-fix-build.sh"), "install-fix-build.sh")
        markdown = secretary.build_secretary_markdown("Brief", [
            {"group": "needs", "number": 1, "summary": "先看", "ref": []},
            {"group": "active", "number": 2, "summary": "再做", "ref": [], "action": "打开 file:///tmp/handoff.md"},
        ], "秘书")
        self.assertIn("```cindy-ui", markdown)
        self.assertIn('"label":"待拍板 (1)"', markdown)
        self.assertIn('"label":"今日跟进 (1)"', markdown)
        self.assertIn("file:///tmp/handoff.md", markdown)
        self.assertNotIn("()", markdown)

    def test_goal_objective_aliases_and_linear_chinese_title_enrich_pr(self):
        ledger = self.dev_root / "handoff/us-goal/ledger.md"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text("- 目标: 中文目标摘要 / 验收: tests\n- Linear: TIA-1137\n- PR: https://github.com/LeePepe/AIDash/pull/353\n", encoding="utf-8")
        other = self.dev_root / "handoff/other-repo-goal/ledger.md"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text("- 目标: 不应跨仓误匹配的旧目标\n- Repo: LeePepe/OtherRepo\n- PR: #281\n", encoding="utf-8")
        objective = secretary._goal_objectives(self.dev_root)
        self.assertEqual(objective["by_tia"]["TIA-1137"]["objective"], "中文目标摘要")
        self.assertEqual(objective["by_pr"]["aidash#353"]["objective"], "中文目标摘要")
        section, payload = self.collect(dev_root=self.dev_root, prs=[
            {"repo": "LeePepe/AIDash", "number": 353, "title": "fix: preserve full clause subject", "merged_at": "2026-11-28T05:00:00+08:00"},
            {"repo": "LeePepe/user-skills", "number": 281, "title": "fix(repo-kit): scope RG-001 personal-namespace fork exemptions", "merged_at": "2026-11-28T06:00:00+08:00"}],
            linear=[issue("TIA-1137", "[Goal] us-goal: AIDash 中文接入层")])
        self.assertIn("中文目标摘要", section)
        self.assertNotIn("不应跨仓误匹配的旧目标", section)
        self.assertIn("收敛 RG-001 个人命名空间 Fork 豁免边界", section)
        self.assertTrue(payload["highlights"])

    def test_goal_objective_and_humanized_summary_replace_machine_noise(self):
        ledger = self.dev_root / "handoff/us-goal/ledger.md"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text("- 目标: 让日报摘要可读并确保学习链接不再 404 / 验收: tests\n", encoding="utf-8")
        section, payload = self.collect(dev_root=self.dev_root, prs=[{"goal": "us-goal", "repo": "LeePepe/user-skills", "number": 9,
            "title": "feat(board): add clickable links and prevent 404 learning pages", "merged_at": "2026-11-28T05:00:00+08:00"}],
            events=[{"goal": "us-goal", "note": "All tasks done (1/1); PR merged to main", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T06:00:00+08:00"}])
        self.assertIn("让日报摘要可读并确保学习链接不再 404", section)
        self.assertTrue(any("让日报摘要可读并确保学习链接不再 404" in row["summary"] for row in payload["highlights"]))
        self.assertTrue(all(len(row["summary"]) <= 80 for row in payload["highlights"]))
        self.assertNotRegex(section, r"feat\(|All tasks done|PR merged to main")

    def test_generate_rebuilds_secretary_with_matching_linear_brief_issue(self):
        brief = issue("TIA-1143", daily_brief._brief_title(self.target), description="GTT-LINEAR-DEDUP:daily-brief-2026-11-29")
        client = FakeClient([brief])
        with mock.patch.object(daily_brief, "collect_git", return_value=([], [])), \
             mock.patch.object(daily_brief, "collect_prs", return_value=([], [])), \
             mock.patch.object(daily_brief, "collect_handoff", return_value=([], [], [])):
            result = daily_brief.generate(self.target, dev_root=self.dev_root, handoff_root=self.root / "handoff", client=client, dry_run=True, propose_linear=True)
        self.assertIn("TIA-1143", result["secretary_markdown"])
        self.assertIn("https://linear.app/test/TIA-1143", result["secretary_markdown"])
        self.assertEqual(result["secretary_markdown"], result["buddies_daily"]["secretary_markdown"])

    def test_custom_jobs_root_never_defaults_to_live_cindy_database(self):
        with mock.patch.object(secretary, "_deliver_to_cindy_buddy_db", side_effect=AssertionError("must not touch Cindy")) as deliver:
            result = secretary.publish_buddy_brief(self.target, title=TITLE, markdown="summary", jobs_root=self.root / "jobs")
        self.assertFalse(result["cindy_delivered"])
        deliver.assert_not_called()

    def test_tia_463_reads_only_structured_non_work_entries(self):
        description = '<!-- M2-SYNC-STATE-START -->{"in_flight":[{"scope":"personal","summary":"VitalStride active"},{"scope":"work","summary":"Intern 招聘"}],"recent_completed":[{"scope":"personal","summary":"skills-workflow delivered"}]}<!-- M2-SYNC-STATE-END -->'
        hub = issue("TIA-463", "[M2-Sync]", description=description)
        section, payload = self.collect(linear=[hub])
        self.assertEqual({row["space"] for row in payload["buddies"]}, {"VitalStride", "skills-workflow"})
        self.assertNotIn("Intern 招聘", section)
        self.assertIn("[TIA-463](https://linear.app/test/TIA-463)", section)
        self.assert_valid_section(section)

    def test_empty_or_malformed_fixture_sources_keep_all_three_subsections(self):
        self.write_json(self.jobs_root / "aidata-digest/state.json", [])
        malformed = self.root / "malformed.json"
        malformed.write_text("not json", encoding="utf-8")
        section, payload = self.collect(aidash_jobs_root=self.jobs_root, digest_buffer_path=malformed, linear=[None], commits=[None], events=[None], prs=[None])
        self.assertEqual([payload[key] for key in ("highlights", "buddies", "jobs", "learning")], [[], [], [], []])
        self.assertEqual(section.count("_无_"), 3)
        self.assertNotIn("🌟", section)
        self.assert_valid_section(section)

    def test_generate_nonempty_secretary_payload_and_markdown_remain_read_only(self):
        self.card("Integrated lesson", "2026-11-29")
        self.write_json(self.jobs_root / "aidata-digest/state.json", {"sourceAsOf": "2026-11-29", "durationSec": 9, "overviewMd": "Integrated job TIA-40 #40"})
        client = FakeClient([issue("TIA-40", "AIDash completed", "Done", "completed", completedAt="2026-11-28T12:00:00+08:00")])
        prs = [{"repo": "LeePepe/AIDash", "number": 40, "title": "AIDash milestone release", "merged_at": "2026-11-28T12:00:00+08:00", "changed_files": 6, "additions": 240, "deletions": 20, "url": "https://github.com/LeePepe/AIDash/pull/40"}]
        with mock.patch.object(daily_brief, "collect_git", return_value=([], [])), \
             mock.patch.object(daily_brief, "collect_prs", return_value=(prs, [])), \
             mock.patch.object(daily_brief, "collect_handoff", return_value=([], [], [])):
            result = daily_brief.generate(self.target, dev_root=self.dev_root, handoff_root=self.root / "handoff",
                client=client, dry_run=True, propose_linear=True, aidash_jobs_root=self.jobs_root, jev_runner=mock.Mock(return_value=None))
        self.assertTrue(result["ok"])
        self.assertEqual(client.mutations, [])
        self.assertEqual(daily_brief.validate_markdown(result["markdown"]), [])
        payload = result["buddies_daily"]
        self.assertTrue(all(payload[key] for key in ("highlights", "buddies", "jobs", "learning")))
        self.assertEqual(result["secretary_markdown"], payload["secretary_markdown"])
        self.assertIn("## 🗂️ 每日秘书汇总", result["markdown"])
        self.assertIn("```cindy-ui", result["secretary_markdown"])
        self.assertIn('"label":"昨日闭环"', result["secretary_markdown"])
        self.assertNotIn("<details", result["secretary_markdown"])
        self.assertIn("全部正常（2/2 项通过）", result["markdown"])
        self.assertEqual(payload["jobs"][0]["summary"], "9s · Integrated job")

    def test_validate_markdown_rejects_missing_reordered_and_unclickable_secretary_content(self):
        section, _ = self.collect(ledger_active=[{"goal": "vs-active", "note": "正在验证"}])
        markdown, _ = daily_brief.render_brief(self.target, [], [], [], [], buddies_section=section)
        heading = section.splitlines()[0]
        subsections = [line for line in section.splitlines() if line.startswith("**")]
        cases = [(markdown.replace(heading, ""), "missing Cindy's Buddies secretary heading"),
                 (markdown.replace(heading, "").replace("## 📊 昨日完成", heading + "\n## 📊 昨日完成", 1), "secretary section must follow completed section")]
        cases.extend((markdown.replace(subheading, ""), "secretary subsection missing") for subheading in subsections)
        cases.append((markdown.replace(subsections[0], "SWAP").replace(subsections[1], subsections[0]).replace("SWAP", subsections[1]), "secretary subsections must remain in fixed order"))
        cases.extend((markdown + suffix, reason) for suffix, reason in (
            ("\n- TIA-123 #99", "all displayed TIA/# references must be clickable"),
            ("\n- `[TIA-123](https://linear.app/tianpeili/issue/TIA-123)`", "code spans"),
            ("\n```\n[#99](https://github.com/LeePepe/AIDash/pull/99)\n```", "fenced code")))
        for candidate, expected in cases:
            with self.subTest(expected=expected):
                self.assertTrue(any(expected in error for error in daily_brief.validate_markdown(candidate)))

    def test_rollup_cross_source_deduplication_excludes_prior_brief_and_cleans_pr_pr_noise(self):
        prior_brief = issue(
            "TIA-1121",
            "[Daily Brief 2026-11-28] 昨日汇总 (11-27) 与今日 Todo (11-28)",
            "Done",
            "completed",
            completedAt="2026-11-28T06:05:00+08:00",
            project={"name": "user-skills"},
        )
        completed_issue = issue(
            "TIA-1137",
            "[Goal] aidash-qa-introspection-hook: AIDash 只读自省与 QA 接入层",
            "Done",
            "completed",
            completedAt="2026-11-28T23:17:00+08:00",
            project={"name": "AIDash"},
        )
        prs = [
            {
                "repo": "LeePepe/AIDash",
                "number": 353,
                "title": "feat(app): add QA runtime introspection hook & MenuBar AX IDs",
                "url": "https://github.com/LeePepe/AIDash/pull/353",
                "merged_at": "2026-11-28T23:16:00+08:00",
                "additions": 727,
                "deletions": 20,
                "changed_files": 11,
            }
        ]
        commits = [
            {"repo": "AIDash", "sha": "fbb0d66", "subject": "feat(app): add QA runtime introspection hook (#353)"},
            {"repo": "AIDash", "sha": "7780f49", "subject": "fix(security): gate listener TIA-1137"},
        ]
        events = [
            {"goal": "aidash-qa-introspection-hook", "identifier": "TIA-1137", "EVT": "DONE", "note": "PR #353 merged (fbb0d66)"},
            {"goal": "aidash-qa-introspection-hook", "identifier": "TIA-1137", "EVT": "GOAL_DONE", "note": "Goal aidash-qa-introspection-hook complete; PR #353 merged to main"},
            {"goal": "vs-picker-training-history-stats", "identifier": "TIA-1134", "EVT": "DONE", "ref": "PR #538 (2462f7f)", "note": "Merged PR #538; R10 at receipts/tk1.md"},
            {"goal": "vs-picker-training-history-stats", "identifier": "TIA-1134", "EVT": "GOAL_DONE", "note": "PR #538 merged (2462f7f); verified"},
            {"goal": "agent-retro-team-lead", "EVT": "GOAL_DONE", "note": "status=HEALTHY_NO_ISSUES; writers_spawned=0"},
        ]
        markdown, _ = daily_brief.render_brief(self.target, [prior_brief, completed_issue], commits, events, [], prs)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertNotIn("TIA-1121", markdown)
        self.assertNotIn("PR PR", markdown)
        self.assertNotIn("HEALTHY_NO_ISSUES", markdown)
        table_rows = [ln for ln in markdown.splitlines() if ln.startswith("| **")]
        # Per-Space summary stays <= 55 chars and humanizes PR #353 without repeating standalone 🌟 highlights
        self.assertEqual(len(table_rows), 2)
        self.assertIn("[#538](https://github.com/LeePepe/VitalStride/pull/538)", markdown)
        self.assertIn("新增 QA runtime introspection hook 与 MenuBar AX ID", markdown)
        self.assertNotIn("🌟", markdown)

    def test_on_demand_highlights_payload_empty_and_no_standalone_highlights_markdown(self):
        minor_prs = [{"repo": "LeePepe/AIDash", "number": 12, "title": "fix: minor typo", "merged_at": "2026-11-28T10:00:00+08:00", "changed_files": 1, "additions": 4}]
        commits = [{"repo": "user-skills", "sha": "abc1234", "subject": "chore: update comment", "timestamp": "2026-11-28T11:00:00+08:00"}]
        section, payload = self.collect(prs=minor_prs, commits=commits)
        self.assertEqual(payload["highlights"], [])
        self.assertNotIn("🌟", section)
        self.assertNotIn("今日以常规迭代与巡检为主，无重大里程碑亮点", section)
        self.assert_valid_section(section)

    def test_buddy_consolidation_merges_skills_subspaces_and_drops_refless_empty_shells(self):
        prs = [
            {"repo": "LeePepe/user-skills", "number": 284, "title": "fix(my-designer): cap visible drawers", "merged_at": "2026-11-28T10:00:00+08:00"},
            {"repo": "LeePepe/user-skills", "number": 281, "title": "fix(repo-kit): scope RG-001 exemptions", "merged_at": "2026-11-28T11:00:00+08:00"},
            {"repo": "LeePepe/user-skills", "number": 286, "title": "fix(agent-retro): calibrate HZN3 targeted-verify & first-fault attribution lock", "merged_at": "2026-11-28T12:00:00+08:00"},
            {"repo": "LeePepe/AIDash", "number": 352, "title": "perf: eliminate Goal workbench scroll hitches & tighten focus bucket", "merged_at": "2026-11-28T13:00:00+08:00"},
        ]
        events = [
            {"goal": "aidash-goal-scroll-smoothness", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T13:05:00+08:00", "note": "live work-status.json refreshed; /Applications/AIDash.app rebuilt & reinstalled"},
        ]
        self.write_json(self.jobs_root / "aidata-digest/work-status.json", {"goals": [
            {"goal_id": "raven-gateway", "repo": "raven", "title": "raven-gateway", "latest_activity_at": "2026-11-28T14:00:00+08:00"},
            {"goal_id": "knowledge-digest-maint", "repo": "user-skills", "title": "knowledge-digest", "latest_activity_at": "2026-11-28T15:00:00+08:00"},
        ]})
        section, payload = self.collect(prs=prs, events=events, aidash_jobs_root=self.jobs_root)
        spaces = {row["space"]: row for row in payload["buddies"]}
        self.assertEqual(set(spaces), {"AIDash", "skills-workflow"})
        self.assertNotIn("raven", spaces)
        self.assertNotIn("skills-design", spaces)
        self.assertNotIn("skills-repo-ci", spaces)
        self.assertNotIn("skills-retro-story", spaces)
        # High-tier PR feature summary outranks low-signal work-status/rebuild log
        self.assertIn("消除 Goal workbench 滚动卡顿并收紧焦点分桶", spaces["AIDash"]["summary"])
        self.assert_valid_section(section)

    def test_todo_excludes_work_terms_and_containers_and_closes_truncated_parentheses(self):
        raw_issues = [
            issue("TIA-981", "[Goal] webiq-sdk27-261125", "In Progress", "started"),
            issue("TIA-1111", "[Goal] china-backport-884-34-6", "In Progress", "started"),
            issue("TIA-483", "[Epic] 个人技术博客全站重设计", "In Progress", "started"),
            issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started"),
            issue("TIA-1153", "[Goal] us-qa-bridge: 落地 QA 桥接（含 Simulator 与 macOS 双端验收）", "In Progress", "started"),
        ]
        eligible, warnings = daily_brief.collect_linear(FakeClient(raw_issues), self.target)
        self.assertFalse(warnings)
        self.assertEqual([i["identifier"] for i in eligible], ["TIA-483", "TIA-463", "TIA-1153"])
        active_ledgers = [
            {"goal": "strata-goal-a", "title": "strata-goal-a（Goal A · TK2a 验收", "state": "blocked", "group": "needs", "ledger": "file:///tmp/strata/ledger.md"},
            {"goal": "vs-compact-density-impl", "title": "vs-compact-density-impl（V02 紧凑密度", "state": "blocked", "group": "needs", "ledger": "file:///tmp/vs/ledger.md"},
        ]
        markdown, todos = daily_brief.render_brief(self.target, eligible, [], [], [], ledger_active=active_ledgers)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        summaries = [row["summary"] for row in todos]
        todo_and_completed = markdown.split("## 🗂️", 1)[0]
        self.assertNotIn("TIA-483", todo_and_completed)
        self.assertNotIn("TIA-463", markdown)
        self.assertNotIn("TIA-981", markdown)
        self.assertNotIn("TIA-1111", markdown)
        self.assertIn("strata-goal-a", summaries)
        self.assertIn("vs-compact-density-impl", summaries)
        for s in summaries:
            self.assertEqual(s.count("（"), s.count("）"))
            self.assertEqual(s.count("("), s.count(")"))
        sec_md = secretary.build_secretary_markdown(
            "[Daily Brief 2026-11-30]",
            [
                *[{"group": "needs", "number": idx, "summary": f"待拍板 {idx}", "ref": [f"TIA-{idx}"]} for idx in range(1, 7)],
                {"group": "active", "number": 7, "summary": "在途实现", "ref": ["TIA-7"]},
            ],
            "",
        )
        self.assertIn('"label":"待拍板 (6)"', sec_md)
        self.assertIn("其余 1 项待拍板已收纳于 Linear 日报原单", sec_md)
        self.assertIn("在途实现", sec_md)

    def test_container_exclusion_across_decision_ledger_and_groomed_ingresses(self):
        decision_epic = issue("TIA-484", "[Epic] 新版画廊选型，待拍板", "In Review", "started", labels={"nodes": [{"name": "Needs Decision"}]})
        done_root = issue("TIA-485", "[Root] 退役父单", "Done", "completed", completedAt="2026-11-28T10:00:00+08:00")
        m2_sync = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started")
        active_ledgers = [
            {"identifier": "TIA-484", "goal": "gallery-epic", "title": "[Epic] 新版画廊选型，待拍板", "state": "blocked", "group": "needs", "ledger": "file:///tmp/epic/ledger.md"},
            {"goal": "orphan-epic", "title": "[Epic] 未绑定容器", "state": "blocked", "group": "needs", "ledger": "file:///tmp/orphan/ledger.md"},
        ]
        groomed_top3 = [
            {"identifier": "TIA-463", "title": "[M2-Sync] 跨设备总账本", "project": "user-skills", "ready_to_push": True},
            {"identifier": "TIA-999", "title": "[Epic] 未加载容器顺推", "project": "user-skills", "ready_to_push": True},
            {"identifier": "TIA-777", "title": "真正可执行高优事项", "project": "user-skills", "ready_to_push": True},
        ]
        markdown, todos = daily_brief.render_brief(
            self.target,
            [decision_epic, done_root, m2_sync],
            [],
            [],
            [],
            ledger_active=active_ledgers,
            groomed_top3=groomed_top3,
        )
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertEqual(len(todos), 1)
        self.assertIn("TIA-777", todos[0]["ref"])
        todo_section = markdown.split("---", 1)[0]
        for forbidden in ("TIA-484", "TIA-485", "TIA-463", "TIA-999", "orphan-epic"):
            self.assertNotIn(forbidden, todo_section)

    def test_goal_slug_stripping_handles_no_colon_and_slug_only_titles(self):
        data = [
            issue("TIA-201", "[Goal] vs-compact-density-impl 训练页面密度收敛", "In Progress", "started"),
            issue("TIA-202", "[Goal] pr-auto-review (Gemma 双模型评审)", "In Progress", "started"),
            issue("TIA-203", "[Goal] mydes-vis-261126", "In Progress", "started"),
        ]
        markdown, todos = daily_brief.render_brief(self.target, data, [], [], [])
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        by_ref = {row["ref"]: row["summary"] for row in todos}
        self.assertEqual(by_ref["TIA-201"], "训练页面密度收敛")
        self.assertEqual(by_ref["TIA-202"], "pr-auto-review")
        self.assertEqual(by_ref["TIA-203"], "mydes-vis-261126")

    def test_ordinary_english_result_truncates_on_word_boundary_with_ref_integrity(self):
        prs = [
            {"repo": "LeePepe/AIDash", "number": 360, "title": "Improve navigation performance across all workspace panels and inspector drawers", "url": "https://github.com/LeePepe/AIDash/pull/360"},
            {"repo": "LeePepe/AIDash", "number": 361, "title": "Improve TIA-888 navigation performance", "url": "https://github.com/LeePepe/AIDash/pull/361"},
        ]
        markdown, _ = daily_brief.render_brief(self.target, [], [], [], [], prs)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        completed_section = markdown.split("## 📊 昨日完成", 1)[1].split("## 🗂️", 1)[0]
        self.assertIn("| Improve navigation performance across all workspace… |", completed_section)
        self.assertNotIn("workspace pan", completed_section)
        self.assertIn("[TIA-888](https://linear.app/tianpeili/issue/TIA-888)", completed_section)

    def test_parenthesized_sha_event_bridges_pr_and_sha_only_commit_and_keeps_project_scope(self):
        # F4: isolated PR + parenthesized SHA event + SHA-only commit -> 1 deduplicated row
        prs = [{"repo": "LeePepe/VitalStride", "number": 538, "title": "Add picker training history stats", "url": "https://github.com/LeePepe/VitalStride/pull/538"}]
        events = [{"goal": "vs-picker-training-history-stats", "EVT": "DONE", "ref": "PR #538 (2462f7f)", "note": "Completed picker stats card"}]
        commits = [{"repo": "VitalStride", "sha": "2462f7f", "subject": "Update ExerciseCard subtitle layout"}]
        markdown, _ = daily_brief.render_brief(self.target, [], commits, events, [], prs)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        rows = [ln for ln in markdown.splitlines() if ln.startswith("| **")]
        self.assertEqual(len(rows), 1)
        # F5: two distinct repositories sharing coordination TIA-1137 stay in their own layer/project rows
        cross_prs = [
            {"repo": "LeePepe/AIDash", "number": 353, "title": "AIDash QA hook TIA-1137", "url": "https://github.com/LeePepe/AIDash/pull/353"},
            {"repo": "LeePepe/shared-design-system", "number": 49, "title": "SDS token export TIA-1137", "url": "https://github.com/LeePepe/shared-design-system/pull/49"},
        ]
        cross_md, _ = daily_brief.render_brief(self.target, [], [], [], [], cross_prs)
        self.assertEqual(daily_brief.validate_markdown(cross_md), [])
        self.assertIn("### 1. Products & Apps（产品与应用 · 1 项）", cross_md)
        self.assertIn("### 2. Shared Foundations（共享底座 · 1 项）", cross_md)
        self.assertIn("| **AIDash** |", cross_md)
        self.assertIn("| **shared-design-system** |", cross_md)

    def test_live_metrics_unavailable_pr_does_not_leak_into_highlights(self):
        def degraded_runner(command, **kwargs):
            if "--paginate" in command:
                return json.dumps([[{"number": 12, "title": "fix: minor typo", "html_url": "https://github.com/LeePepe/AIDash/pull/12", "merged_at": "2026-11-28T10:00:00+08:00"}]])
            raise subprocess.TimeoutExpired(command, 15)

        pr_rows, warnings = daily_brief.collect_prs(("LeePepe/AIDash",), date(2026, 11, 28), runner=degraded_runner)
        self.assertTrue(warnings)
        self.assertTrue(pr_rows[0]["_metrics_unavailable"])
        for host_mode in (False, True):
            section, payload = self.collect(prs=pr_rows, use_host_sources=host_mode, aidash_jobs_root=self.jobs_root)
            self.assertEqual(payload["highlights"], [])
            self.assertNotIn("🌟", section)
            self.assert_valid_section(section)

    def test_ultra_slim_s1_s4_no_highlights_dedup_strict_project_space_and_abnormal_only_jobs(self):
        # S1 + S2: cycling-* with repo, us-qa-* mentioning 学习/落地, ref-less baseline noise, and English titles
        prs = [
            {"repo": "LeePepe/AIDash", "number": 354, "title": "fix: close 7 live QA bugs across aidata work-status AIDashApp", "url": "https://github.com/LeePepe/AIDash/pull/354", "merged_at": "2026-11-28T14:00:00+08:00", "changed_files": 9, "additions": 210, "deletions": 45},
            {"repo": "LeePepe/CyclingApp", "number": 1, "goal": "cycling-qa-ui-fixes", "title": "fix: cycling-qa-ui-fixes TIA-1148", "url": "https://github.com/LeePepe/CyclingApp/pull/1", "merged_at": "2026-11-28T15:00:00+08:00", "changed_files": 10, "additions": 200, "deletions": 30},
            {"repo": "LeePepe/CyclingApp", "number": 2, "goal": "cycling-watch-nav-companion", "title": "feat: cycling-watch-nav-companion TIA-1147", "url": "https://github.com/LeePepe/CyclingApp/pull/2", "merged_at": "2026-11-28T16:00:00+08:00", "changed_files": 8, "additions": 300, "deletions": 20},
            {"repo": "LeePepe/user-skills", "number": 289, "title": "Stage 3 6D retro — inspect-worktrees, --summary, EV-020 twin & core dedup", "url": "https://github.com/LeePepe/user-skills/pull/289", "merged_at": "2026-11-28T17:00:00+08:00", "changed_files": 7, "additions": 180, "deletions": 60},
        ]
        events = [
            {"goal": "cycling-qa-ui-fixes", "repo": "LeePepe/CyclingApp", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T15:05:00+08:00", "note": "修复骑行状态与实图遮盖 TIA-1148"},
            {"goal": "cycling-watch-nav-companion", "repo": "LeePepe/CyclingApp", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T16:05:00+08:00", "note": "实现手表骑行导航伴侣 TIA-1147"},
            {"goal": "skill-retro-team-lead", "repo": "LeePepe/user-skills · 合同版本: team-lead@abc1234", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T17:10:00+08:00", "note": "Merged #289"},
        ]
        linear_rows = [
            issue("TIA-1153", "[Goal] us-qa-instruments-xctrace-bridge: 落地 apple-qa-explorer 学习与桥接", "Done", "completed", completedAt="2026-11-28T18:00:00+08:00", project={"name": "Personal"}),
            issue("TIA-1149", "[Daily Learn 2026-11-28] CSS @scope 样式隔离", "Done", "completed", completedAt="2026-11-28T09:00:00+08:00", project={"name": "Personal"}),
        ]
        self.write_json(self.jobs_root / "aidata-digest/work-status.json", {"goals": [
            {"goal_id": "blog-baseline", "repo": "leepepe.github.io", "title": "本轮开始时的工作区基线", "latest_activity_at": "2026-11-28T10:00:00+08:00"},
        ]})
        # S3: mix of healthy and degraded jobs -> fold healthy, render only abnormal in table
        patrol_mixed = {
            "spec-code-drift-patrol": {"status": "warning", "summary": "发现 1 项规格漂移"},
            "skills-roi-diagnostic": {"status": "success", "summary": "常规健康输出"},
            "agent-retro-diagnostic": {"status": "success", "summary": "轨迹健康输出"},
        }
        section, payload = self.collect(linear=linear_rows, prs=prs, events=events, aidash_jobs_root=self.jobs_root, patrol_digest=patrol_mixed)
        self.assert_valid_section(section)
        # S1: payload["highlights"] kept, standalone 🌟 section removed
        self.assertTrue(payload["highlights"])
        self.assertNotIn("🌟", section)
        # S2: strict 1:1 project spaces, no Goal slug leakage, TIA-1153 routed to skills-workflow, baseline noise dropped
        spaces = {row["space"]: row for row in payload["buddies"]}
        self.assertEqual(set(spaces), {"AIDash", "CyclingApp", "skills-workflow", "学习与写博客"})
        self.assertNotIn("cycling-qa-ui-fixes", spaces)
        self.assertNotIn("cycling-watch-nav-companion", spaces)
        self.assertNotIn("leepepe.github.io", spaces)
        self.assertIn("TIA-1153", " ".join(spaces["skills-workflow"]["refs"]))
        self.assertNotIn("TIA-1153", " ".join(spaces["学习与写博客"]["refs"]))
        self.assertIn("修复 7 项线上 QA 缺陷", spaces["AIDash"]["summary"])
        self.assertIn("完成三阶段 6D 自演进复盘与去重加固", spaces["skills-workflow"]["summary"])
        # S2 counter-cases: cycling-*/vs-*/vp-* with noncanonical & shared-foundation repos, plus skill-engineering text precedence
        self.assertEqual(secretary._space({"goal": "cycling-watch-nav-companion", "repo": "LeePepe/OtherSandbox", "title": "Watch nav"}), "CyclingApp")
        self.assertEqual(secretary._space({"repo": "LeePepe/OtherSandbox", "title": "cyclingApp route preview"}), "CyclingApp")
        self.assertEqual(secretary._space({"repo": "shared-ci", "title": "cyclingApp route preview"}), "CyclingApp")
        self.assertEqual(secretary._space({"repo": "shared-design-system", "title": "vitalstride active"}), "VitalStride")
        self.assertEqual(secretary._space({"repo": "shared-telemetry", "title": "voxpocket hotkey"}), "VoxPocket")
        self.assertEqual(secretary._space({"goal": "vs-qa-fixes", "repo": "LeePepe/OtherSandbox"}), "VitalStride")
        self.assertEqual(secretary._space({"goal": "vp-voice-hotkey", "repo": "LeePepe/OtherSandbox"}), "VoxPocket")
        self.assertEqual(secretary._consolidate_buddy_space(secretary._space({"repo": "shared-ci", "title": "repo-kit RG-001 contract gate"})), "skills-workflow")
        self.assertEqual(secretary._consolidate_buddy_space(secretary._space({"repo": "LeePepe/OtherSandbox", "title": "harden apple-qa-explorer learning bridge"})), "skills-workflow")
        # S3: abnormal-only table + all-healthy single-line mode
        self.assertEqual(len(payload["jobs"]), 3)
        self.assertIn("- ✅ **2/3 项正常**（仅列异常/降级项）：", section)
        self.assertIn("| `spec-code-drift-patrol` | ⚠️ 降级 |", section)
        self.assertNotIn("`skills-roi-diagnostic`", section)
        self.assertNotIn("`agent-retro-diagnostic`", section)
        all_ok_section, all_ok_payload = self.collect(patrol_digest={"skills-roi-diagnostic": {"status": "success", "summary": "ok"}, "agent-retro-diagnostic": {"status": "success", "summary": "ok"}})
        self.assertEqual(len(all_ok_payload["jobs"]), 2)
        self.assertIn("- ✅ **全部正常（2/2 项通过）**", all_ok_section)
        self.assertNotIn("| 定时任务 |", all_ok_section)
        # S4: Linear main brief completed table collapses same-layer project items into 1 row per project and caps visible clickable refs at <= 4
        many_skill_prs = prs + [
            {"repo": "LeePepe/user-skills", "number": num, "title": f"feat: skill improvement {num}", "url": f"https://github.com/LeePepe/user-skills/pull/{num}", "merged_at": "2026-11-28T19:00:00+08:00"}
            for num in (290, 291, 292, 293, 294)
        ]
        commits = [{"repo": "CyclingApp", "sha": "deadbee", "subject": "chore: minor tweak"}]
        markdown, _ = daily_brief.render_brief(self.target, linear_rows, commits, events, [], many_skill_prs, buddies_section=section)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertEqual(markdown.count("| **CyclingApp** |"), 1)
        self.assertEqual(markdown.count("| **user-skills** |"), 1)
        self.assertNotIn("`deadbee`", markdown)
        us_row = next(ln for ln in markdown.splitlines() if ln.startswith("| **user-skills** |"))
        us_ref_cell = us_row.strip("|").split("|")[1].strip()
        self.assertLessEqual(len(re.findall(r"\]\(", us_ref_cell)), 4)
        self.assertIn("`+2`", us_ref_cell)

    def test_m3_board_tia463_in_flight_replaces_stale_linear_in_progress_and_parses_devices_json(self):
        m3_state = {
            "schema": "m2-cross-device-sync/v1",
            "updated_at": "2026-11-29T05:55:00+08:00",
            "devices": {
                "leedeMac-Mini": {
                    "updated_at": "2026-11-29T05:55:00+08:00",
                    "in_flight": [
                        {
                            "slot_id": "vitalstride",
                            "topic_id": "vitalstride",
                            "session_id": "m2-vitalstride-r1",
                            "pane_id": "wHN:p1",
                            "issue": "TIA-1168",
                            "summary": "TK1 (in_progress) | 运动底栏",
                            "scope": "non-work",
                        },
                        {
                            "slot_id": "sapphire-notification",
                            "topic_id": "sapphire-notification",
                            "session_id": "bing-growth-sapphire-app",
                            "pane_id": "",
                            "issue": "TIA-990",
                            "summary": "检查通知开关",
                            "scope": "work",
                        },
                        {
                            "slot_id": "m2-saber-ios-design-r1",
                            "topic_id": "Personal",
                            "session_id": "m2-saber-ios-design-r1",
                            "pane_id": "wKY:p1",
                            "issue": "TIA-1167",
                            "summary": "T1 (in_review)",
                            "scope": "non-work",
                        },
                    ],
                    "recent_completed": [
                        {
                            "slot_id": "aidash-aidata",
                            "topic_id": "aidash-aidata",
                            "target_repo": "AIDash",
                            "issue": "TIA-1123",
                            "summary": "完成 AIDash 数仓快照修复",
                            "scope": "non-work",
                        },
                        {
                            "slot_id": "sapphire-done",
                            "topic_id": "bing-growth-sapphire-app",
                            "target_repo": "bing-growth-sapphire-app",
                            "issue": "TIA-78",
                            "summary": "Work completed",
                            "scope": "work",
                        },
                    ],
                },
                "MacBook-Pro": {
                    "updated_at": "2026-11-29T05:50:00+08:00",
                    "in_flight": [
                        {
                            "slot_id": "voxpocket",
                            "topic_id": "voxpocket",
                            "session_id": "m2-voxpocket-r1",
                            "pane_id": "wVP:p1",
                            "issue": "",
                            "summary": "收敛语音转写热键延迟",
                            "scope": "non-work",
                        },
                        {
                            "slot_id": "learning-and-blog",
                            "topic_id": "learning-and-blog",
                            "session_id": "m2-learning-r1",
                            "pane_id": "wKJ:p1",
                            "issue": "TIA-1164",
                            "summary": "TK1 (in_progress)",
                            "scope": "non-work",
                        },
                    ],
                },
            },
        }
        hub_desc = (
            "<!-- GTT-M2-SYNC-HUB:v1 -->\n\n"
            "<details>\n<summary>Machine-Readable Cross-Device State</summary>\n\n"
            "<!-- M2-SYNC-STATE-START -->\n\n```json\n"
            + json.dumps(m3_state, ensure_ascii=False, indent=2)
            + "\n```\n\n<!-- M2-SYNC-STATE-END -->\n</details>\n"
        )
        hub_issue = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started", description=hub_desc)
        bound_vs = issue("TIA-1168", "[Goal] vs-workout-bar: 运动底栏与心率实时联动", "In Progress", "started", project={"name": "VitalStride"})
        bound_saber = issue("TIA-1167", "[Goal] saber-design-skills-v1: Saber 设计体系沉淀", "In Review", "started", project={"name": "user-skills"})
        bound_learn = issue("TIA-1164", "[Goal] learn-swift-6: Swift 6 并发隔离实践", "Todo", "unstarted", priority=1, project={"name": "Personal"})
        stale_linear_1 = issue("TIA-1004", "[Goal] mydes-vis-261126", "In Progress", "started", project={"name": "user-skills"})
        stale_linear_2 = issue("TIA-974", "[Goal] pr-auto-review", "In Review", "started", project={"name": "user-skills"})
        needs_issue = issue("TIA-1150", "确认 VitalStride 配色方案", "In Review", "started", labels={"nodes": [{"name": "Needs Decision"}]})
        stale_ledger_active = [
            {"goal": "old-untracked-goal", "task": "T1", "title": "陈旧未关本地台账", "state": "in_progress", "stage": "Writer", "group": "active", "ledger": "file:///tmp/old/ledger.md"},
            {"goal": "blocked-handoff-goal", "task": "T2", "title": "台账待拍板项", "state": "blocked", "stage": "TL", "group": "needs", "ledger": "file:///tmp/blocked/ledger.md"},
        ]

        linear_rows = [hub_issue, bound_vs, bound_saber, bound_learn, stale_linear_1, stale_linear_2, needs_issue]
        section, sec_payload = self.collect(linear=linear_rows, ledger_active=stale_ledger_active)
        self.assert_valid_section(section)
        buddy_spaces = {row["space"]: row for row in sec_payload["buddies"]}
        self.assertIn("AIDash", buddy_spaces)
        self.assertIn("VitalStride", buddy_spaces)
        self.assertIn("VoxPocket", buddy_spaces)
        self.assertEqual(buddy_spaces["VoxPocket"]["summary"], "收敛语音转写热键延迟")
        self.assertNotIn("跨设备总账本", section)
        self.assertNotIn("检查通知开关", section)
        self.assertNotIn("Work completed", section)

        markdown, todos = daily_brief.render_brief(self.target, linear_rows, [], [], [], ledger_active=stale_ledger_active, buddies_section=section)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])

        needs_todos = [row for row in todos if row["group"] == "needs"]
        active_todos = [row for row in todos if row["group"] == "active"]
        planned_todos = [row for row in todos if row["group"] == "planned"]
        self.assertEqual(len(needs_todos), 2)
        self.assertEqual(len(active_todos), 4)
        self.assertEqual(len(planned_todos), 0)

        todo_section = markdown.split("---", 1)[0]
        self.assertNotIn("TIA-1004", todo_section)
        self.assertNotIn("mydes-vis-261126", todo_section)
        self.assertNotIn("TIA-974", todo_section)
        self.assertNotIn("pr-auto-review", todo_section)
        self.assertNotIn("old-untracked-goal", todo_section)
        self.assertNotIn("TIA-990", todo_section)
        self.assertIn("blocked-handoff-goal", str(needs_todos))

        active_refs = [row["ref"] for row in active_todos]
        self.assertTrue(any("TIA-1168" in ref for ref in active_refs))
        self.assertTrue(any("TIA-1167" in ref for ref in active_refs))
        self.assertTrue(any("TIA-1164" in ref for ref in active_refs))
        self.assertTrue(any("TIA-463" in ref for ref in active_refs))
        self.assertIn("`leedeMac-Mini · TK1 (in_progress) 运动底栏`", todo_section)
        self.assertIn("`leedeMac-Mini · T1 (in_review)`", todo_section)
        self.assertIn("`MacBook-Pro · 收敛语音转写热键延迟`", todo_section)

        sec_md = secretary.build_secretary_markdown(
            daily_brief._brief_title(self.target),
            todos,
            section,
            linear_issue=issue("TIA-1200", daily_brief._brief_title(self.target)),
            buddies_daily=sec_payload,
        )
        self.assertIn("```cindy-ui", sec_md)
        self.assertIn("运动底栏与心率实时联动", sec_md)
        self.assertIn("收敛语音转写热键延迟", sec_md)
        self.assertIn('"label":"待拍板 (2)"', sec_md)
        self.assertIn('"label":"今日跟进 (4)"', sec_md)
        self.assertNotIn("<details", sec_md)

    def test_m3_board_section_2_2_markdown_table_fallback_parses_non_work_rows_only(self):
        table_only_desc = (
            "<!-- GTT-M2-SYNC-HUB:v1 -->\n\n"
            "## 💼 Part 1 · Work（工作业务 M2）\n\n"
            "### 1.2 ⏳ Work 各设备在途与常驻监督（In-Flight & Retained）\n\n"
            "| 设备 (`Host`) | M2 话题 (`Topic`) | 会话 / Pane | 关联单据 | 当前推进阶段 (`M1 Stage`) | 最近心跳 (`CST`) |\n"
            "| -- | -- | -- | -- | -- | -- |\n"
            "| `MacBook-Pro` | `sapphire-china-bugs` | `m2-sapphire-r1` | [TIA-801](https://linear.app/tianpeili/issue/TIA-801) | `T1 (in_progress)` | `05:50` |\n\n"
            "---\n\n"
            "## 🛠️ Part 2 · Non-Work（非工作 / 个人与基建 M2）\n\n"
            "### 2.2 ⏳ Non-Work 各设备在途与继续推进（In-Flight & Continuing）\n\n"
            "| 设备 (`Host`) | M2 话题 (`Topic`) | 会话 / Pane | 关联单据 | 当前推进阶段 (`M1 Stage`) | 最近心跳 (`CST`) |\n"
            "| -- | -- | -- | -- | -- | -- |\n"
            "| `leedeMac-Mini` | `CyclingApp` | `m2-cycling-r1` | [TIA-1171](https://linear.app/tianpeili/issue/TIA-1171) | `TK2 (in_progress) · 路线海拔图` | `05:55` |\n"
            "| `MacBook-Pro` | `skills-workflow` | `m2-wf-r1` | — | `T1 (in_review)` | `05:52` |\n"
        )
        hub_issue = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started", description=table_only_desc)
        cycling_issue = issue("TIA-1171", "[Goal] cycling-elevation: 骑行路线海拔曲线", "In Progress", "started", project={"name": "CyclingApp"})
        stale_issue = issue("TIA-1005", "[Goal] stale-todo-item: 历史遗留未关单据", "In Progress", "started", project={"name": "AIDash"})

        markdown, todos = daily_brief.render_brief(self.target, [hub_issue, cycling_issue, stale_issue], [], [], [])
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        active_todos = [row for row in todos if row["group"] == "active"]
        self.assertEqual(len(active_todos), 2)
        todo_section = markdown.split("---", 1)[0]
        self.assertIn("[TIA-1171](https://linear.app/test/TIA-1171)", todo_section)
        self.assertIn("骑行路线海拔曲线", todo_section)
        self.assertIn("`leedeMac-Mini · TK2 (in_progress) · 路线海拔图`", todo_section)
        self.assertIn("`MacBook-Pro · T1 (in_review)`", todo_section)
        self.assertNotIn("TIA-801", todo_section)
        self.assertNotIn("TIA-1005", todo_section)

        # Authoritative empty structured JSON must NOT resurrect stale section-2.2 table rows
        empty_json_with_stale_table = (
            table_only_desc
            + "\n<details>\n<!-- M2-SYNC-STATE-START -->\n```json\n"
            + json.dumps({"schema": "m2-cross-device-sync/v1", "devices": {"leedeMac-Mini": {"in_flight": []}, "MacBook-Pro": {"in_flight": []}}})
            + "\n```\n<!-- M2-SYNC-STATE-END -->\n</details>\n"
        )
        empty_hub = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started", description=empty_json_with_stale_table)
        empty_md, empty_todos = daily_brief.render_brief(self.target, [empty_hub, cycling_issue, stale_issue], [], [], [])
        self.assertEqual(daily_brief.validate_markdown(empty_md), [])
        self.assertEqual([row for row in empty_todos if row["group"] == "active"], [])
        self.assertNotIn("TIA-1171", empty_md.split("---", 1)[0])

    def test_c1_personal_repos_transient_retry_and_zombie_superseded_blacklist(self):
        self.assertEqual(
            daily_brief.PERSONAL_REPOS,
            ("VitalStride", "CyclingApp", "VoxPocket", "AIDash", "Financial", "shared-design-system", "user-skills", "leepepe.github.io"),
        )
        # Transient retry on live GraphQLClient and subprocess.check_output
        attempts = {"linear": 0, "pr_list": 0}
        class GraphQLClient:
            def list_issues(self, key, *, limit):
                attempts["linear"] += 1
                if attempts["linear"] < 3:
                    raise TimeoutError("transient wake network blip")
                return [issue("TIA-1168", "VitalStride picker dock", "Done", "completed", completedAt="2026-11-28T10:00:00+08:00")]
        with mock.patch.object(daily_brief.time, "sleep") as sleep_mock:
            rows, warns = daily_brief.collect_linear(GraphQLClient(), self.target)
            self.assertEqual(len(rows), 1)
            self.assertFalse(warns)
            self.assertEqual(sleep_mock.call_count, 2)

            def flaky_check_output(cmd, **kwargs):
                if "pulls?" in cmd[-1]:
                    attempts["pr_list"] += 1
                    if attempts["pr_list"] < 2:
                        raise subprocess.TimeoutExpired(cmd, 20)
                    if cmd[-1].endswith("page=1"):
                        # 100 newer closed PRs on page 1 (all updated after target date) to force page 2 fetch
                        return json.dumps([
                            {"number": 600 + idx, "title": f"newer {idx}", "html_url": f"https://github.com/LeePepe/VitalStride/pull/{600 + idx}",
                             "merged_at": "2026-11-29T05:00:00+08:00", "updated_at": "2026-11-29T05:00:00+08:00"}
                            for idx in range(100)
                        ])
                    return json.dumps([
                        {"number": 545, "title": "feat: 4-orb dock", "html_url": "https://github.com/LeePepe/VitalStride/pull/545",
                         "merged_at": "2026-11-28T11:00:00+08:00", "updated_at": "2026-11-28T11:00:00+08:00"},
                        {"number": 540, "title": "older", "html_url": "https://github.com/LeePepe/VitalStride/pull/540",
                         "merged_at": "2026-11-25T11:00:00+08:00", "updated_at": "2026-11-25T11:00:00+08:00"},
                    ])
                return json.dumps({"additions": 120, "deletions": 20, "changed_files": 4})

            with mock.patch.object(daily_brief.subprocess, "check_output", flaky_check_output):
                pr_rows, pr_warns = daily_brief.collect_prs(("LeePepe/VitalStride",), date(2026, 11, 28))
            self.assertEqual([r["number"] for r in pr_rows], [545])
            self.assertFalse(pr_warns)

        self.assertEqual(daily_brief._LIVE_PR_MAX_PAGES, 50)
        cap_warning = "PR pagination cap reached (incomplete): LeePepe/VitalStride"
        first_page = [{"number": 1000 + index, "updated_at": "2026-11-29T05:00:00+08:00"} for index in range(100)]
        for label, item_count, updated_at, expected_warnings in (
            ("newer full page", 100, "2026-11-29T05:00:00+08:00", [cap_warning]),
            ("target-date full page", 100, "2026-11-28T11:00:00+08:00", [cap_warning]),
            ("missing update full page", 100, None, [cap_warning]),
            ("older full page", 100, "2026-11-27T23:59:59+08:00", []),
            ("short page", 99, "2026-11-29T05:00:00+08:00", []),
            ("empty page", 0, None, []),
        ):
            with self.subTest(pagination_boundary=label):
                last_page = [{"number": index, "updated_at": updated_at} for index in range(item_count)]
                with mock.patch.object(daily_brief, "_LIVE_PR_MAX_PAGES", 2), \
                     mock.patch.object(daily_brief.subprocess, "check_output", side_effect=[json.dumps(first_page), json.dumps(last_page)]) as live_runner:
                    pr_rows, pr_warns = daily_brief.collect_prs(("LeePepe/VitalStride",), date(2026, 11, 28))
                self.assertEqual(pr_rows, [])
                self.assertEqual(pr_warns, expected_warnings)
                self.assertEqual(
                    [call.args[0][-1] for call in live_runner.call_args_list],
                    [f"repos/LeePepe/VitalStride/pulls?state=closed&sort=updated&direction=desc&per_page=100&page={page}" for page in (1, 2)],
                )

        # Zombie cleanup, truncated outcome=supersed…, and immediate superseded_by=<val> blacklist across handoff, rollup, next-hop, buddies, and M3 in_flight
        zombie_event = {"goal": "sds-zombie", "repo": "LeePepe/shared-design-system", "EVT": "GOAL_DONE", "timestamp": "2026-11-28T12:00:00+08:00", "note": "Historical zombie goal cleaned up per Owner instruction"}
        superseded_by_event = {"goal": "vs-old-goal", "repo": "LeePepe/VitalStride", "EVT": "DONE", "timestamp": "2026-11-28T12:30:00+08:00", "note": "superseded_by=vs-new-goal TIA-925"}
        superseded_m3 = {
            "schema": "m2-cross-device-sync/v1",
            "devices": {
                "leedeMac-Mini": {
                    "in_flight": [
                        {"slot_id": "vitalstride", "topic_id": "vitalstride", "session_id": "m2-vs", "pane_id": "wHN:p1", "issue": "TIA-924", "summary": "2026-11-28T19:16:29+08:00 | id=E4 | note=outcome=supersed…", "scope": "non-work"},
                        {"slot_id": "vs-repl", "topic_id": "vitalstride", "session_id": "m2-vs2", "pane_id": "wHN:p2", "issue": "TIA-925", "summary": "superseded_by=TIA-1168", "scope": "non-work"},
                        {"slot_id": "done-slot", "topic_id": "user-skills", "session_id": "m2-us", "pane_id": "wKB:p1", "issue": "TIA-870", "summary": "T1-watchdog-aidata (done)", "scope": "non-work"},
                    ]
                }
            },
        }
        hub = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started", description=f"<!-- M2-SYNC-STATE-START -->```json\n{json.dumps(superseded_m3)}\n```<!-- M2-SYNC-STATE-END -->")
        stale_924 = issue("TIA-924", "[Goal] vs-old-runner: 旧版 Runner 封装", "In Progress", "started", project={"name": "VitalStride"})
        stale_925 = issue("TIA-925", "[Goal] vs-old-goal: 旧版目标", "In Progress", "started", project={"name": "VitalStride"})
        section, sec_payload = self.collect(linear=[hub, stale_924, stale_925], events=[zombie_event, superseded_by_event])
        self.assertEqual(sec_payload["buddies"], [])
        self.assertNotIn("Historical zombie goal", section)
        markdown, todos = daily_brief.render_brief(
            self.target, [hub, stale_924, stale_925], [], [zombie_event, superseded_by_event], [],
            buddies_section=section, jev_runner=mock.Mock(return_value=None)
        )
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertEqual(todos, [])
        self.assertNotIn("TIA-924", markdown)
        self.assertNotIn("TIA-925", markdown)
        self.assertNotIn("vs-new-goal", markdown)
        self.assertNotIn("Historical zombie goal", markdown)

    def test_c2_c3_actionable_todo_guides_readable_m3_titles_and_numbered_buddy_highlights(self):
        ledger_dir = self.dev_root / "handoff/swift-vault-skill-impl"
        ledger_dir.mkdir(parents=True, exist_ok=True)
        (ledger_dir / "ledger.md").write_text(
            "# Goal: swift-vault-skill-impl\n- 目标: 吸收 18 篇 Swift/Apple 知识库契约落盘技能包 / 验收: verify\n- Linear: TIA-1164\n",
            encoding="utf-8",
        )
        m3_state = {
            "schema": "m2-cross-device-sync/v1",
            "devices": {
                "leedeMac-Mini": {
                    "in_flight": [
                        {"slot_id": "learning-and-blog", "topic_id": "learning-and-blog", "session_id": "m2-learn", "pane_id": "wKJ:p1", "issue": "TIA-1164", "summary": "TK1 (in_progress)", "scope": "non-work"},
                        {"slot_id": "skills-design", "topic_id": "skills-design", "session_id": "user-skills", "pane_id": "wM5:p1", "issue": "", "summary": "Update skills/my-designer/SKILL.md, preserve the native pre…", "scope": "non-work"},
                    ]
                }
            },
        }
        hub = issue("TIA-463", "[M2-Sync] 跨设备总账本", "In Progress", "started", description=f"<!-- M2-SYNC-STATE-START -->```json\n{json.dumps(m3_state)}\n```<!-- M2-SYNC-STATE-END -->")
        slug_only_bound = issue("TIA-1164", "[Goal] swift-vault-skill-dedup", "In Progress", "started", project={"name": "user-skills"})
        mail_issue = issue(
            "TIA-574",
            "[Email Action] 修复必应 ITMS-90683 定位权限",
            "Todo",
            "unstarted",
            description='<!-- GTT-EMAIL-ACTION:v1 {"email_item_id": "item-1", "plan_file": "/tmp/a.plan.json", "email_url": "https://outlook.office.com/mail/applink/read/id1", "brief_summary": "修复必应 ITMS-90683"} -->',
            labels={"nodes": [{"name": "Needs Decision"}]},
        )
        personal_mail_issue = issue(
            "TIA-575",
            "[Email Action] 确认 TestFlight 个人签名证书续期",
            "Todo",
            "unstarted",
            description='<!-- GTT-EMAIL-ACTION:v1 {"email_item_id": "item-2", "plan_file": "/tmp/b.plan.json", "email_url": "https://outlook.office.com/mail/applink/read/id2", "brief_summary": "确认 TestFlight 个人签名证书续期"} -->',
            labels={"nodes": [{"name": "Needs Decision"}]},
        )
        prs = [
            {"repo": "LeePepe/user-skills", "number": 316, "title": "feat(skills): absorb 18 Apple/Swift/UX/QA vault contracts across per-skill isolated agents", "url": "https://github.com/LeePepe/user-skills/pull/316", "merged_at": "2026-11-28T15:00:00+08:00", "changed_files": 18, "additions": 600},
            {"repo": "LeePepe/user-skills", "number": 312, "title": "feat(personal-m2-assistant): Cindy Buddy return bridge, delivery state machine, and watchdog recovery", "url": "https://github.com/LeePepe/user-skills/pull/312", "merged_at": "2026-11-28T14:00:00+08:00", "changed_files": 8, "additions": 350},
            {"repo": "LeePepe/VitalStride", "number": 545, "title": "feat(workout,fastlane): single-row 4-orb picker dock & TestFlight Watch HR integration", "url": "https://github.com/LeePepe/VitalStride/pull/545", "merged_at": "2026-11-28T16:00:00+08:00", "changed_files": 11, "additions": 740},
            {"repo": "LeePepe/VitalStride", "number": 544, "title": "fix(workout): ExercisePickerView scroll hijack fix & dynamic system safe-area keyboard", "url": "https://github.com/LeePepe/VitalStride/pull/544", "merged_at": "2026-11-28T10:00:00+08:00", "changed_files": 4, "additions": 120},
        ]
        gate_event = {"goal": "swift-vault-skill-impl", "repo": "LeePepe/user-skills", "EVT": "DONE", "timestamp": "2026-11-28T15:05:00+08:00", "note": "Commit c6dfe20; pre-review-check, audit, eval, verify"}
        section, sec_payload = self.collect(dev_root=self.dev_root, use_host_sources=False, linear=[hub, slug_only_bound, mail_issue, personal_mail_issue], prs=prs, events=[gate_event])
        buddies = {row["space"]: row["summary"] for row in sec_payload["buddies"]}
        self.assertIn("① 🌟 亮点：吸收 18 项 Apple/Swift/UX/QA 知识库契约", buddies["skills-workflow"])
        self.assertIn("② 🌟 亮点：打通 Cindy Buddy 双向回传桥接", buddies["skills-workflow"])
        self.assertNotIn("pre-review-check", buddies["skills-workflow"])
        self.assertIn("① 🌟 亮点：落地单行 4-Orb 动作底栏并打通 TestFlight 手表心率", buddies["VitalStride"])
        self.assertIn("② 修复动作选择页滚动劫持与动态键盘安全区", buddies["VitalStride"])

        markdown, todos = daily_brief.render_brief(
            self.target, [hub, slug_only_bound, mail_issue, personal_mail_issue], [], [gate_event], [],
            prs=prs, buddies_section=section, dev_root=self.dev_root, jev_runner=mock.Mock(return_value=None)
        )
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        self.assertIn("TIA-574", markdown)
        sec_md = secretary.build_secretary_markdown(daily_brief._brief_title(self.target), todos, section, buddies_daily=sec_payload)
        self.assertNotIn("TIA-574", sec_md)
        self.assertNotIn("必应", sec_md)
        self.assertIn("TIA-575", sec_md)
        self.assertIn("确认 TestFlight 个人签名证书续期 · @bot 2", sec_md)
        self.assertIn("吸收 18 篇 Swift/Apple 知识库契约落盘技能包", sec_md)
        self.assertNotIn("learning-and-blog: TK1", sec_md)
        self.assertIn("Cindy「learning-and-blog」", sec_md)
        self.assertIn("my-designer (skills-design)", sec_md)
        self.assertIn("更新 my-designer 技能契约并守住原生预览边界", sec_md)
        self.assertNotIn("leedeMac-Mini", sec_md)
        self.assertNotRegex(sec_md, r"(?i)herdr")
        self.assertFalse(any(row["group"] == "recommended" for row in todos))

    def test_c4_workflow_hub_radar_staleness_backlog_matching_and_section_order(self):
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        for repo_name, stamp in (
            ("VitalStride", "2026-11-28T14:00:00+08:00"),
            ("AIDash", "2026-11-26T10:00:00+08:00"),
            ("VoxPocket", "2026-11-14T10:00:00+08:00"),
            ("Financial", "2026-11-19T10:00:00+08:00"),
        ):
            repo_dir = self.dev_root / repo_name
            repo_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "--quiet", str(repo_dir)], env=env, check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(repo_dir), "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "seed"],
                env={**env, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
                check=True,
                capture_output=True,
            )
        linear_rows = [
            issue("TIA-1158", "[Backlog] 训练分化偏好（三/四/五分化）智能推荐动作", "Backlog", "backlog", project={"name": "Personal Products & Home"}),
            issue("TIA-478", "[Epic] VoxPocket R4 全端重设计 & WatchKit 接入", "In Progress", "started", project={"name": "Personal Products & Home"}),
            issue("TIA-501", "[Backlog][VoxPocket] 接入系统提醒事项 EventKit 双向同步", "Backlog", "backlog", project={"name": "Personal Products & Home"}),
            issue("TIA-1174", "[Backlog] 扩展自演化回路 ⑤/⑥/⑦：Shared 跨仓组件下沉与路由调优", "Backlog", "backlog", project={"name": "user-skills"}),
        ]
        section, payload = self.collect(dev_root=self.dev_root, use_host_sources=False, linear=linear_rows)
        self.assert_valid_section(section)
        self.assertIn("**🧭 /workflow-hub 全域推进与 Backlog 雷达**", section)
        radar_by_id = {row["id"]: row for row in payload["workflow_hub_radar"]}
        self.assertEqual(len(radar_by_id), 7)
        self.assertIn("🔥 推进中", radar_by_id["vitalstride"]["status"])
        self.assertIn("[TIA-1158](https://linear.app/test/TIA-1158)", radar_by_id["vitalstride"]["next_step"])
        self.assertEqual(radar_by_id["aidash"]["status"], "⏳ 距上次推进 3 天")
        self.assertEqual(radar_by_id["voxpocket"]["status"], "❄️ 已停滞 15 天")
        self.assertIn("[TIA-478](https://linear.app/test/TIA-478)", radar_by_id["voxpocket"]["next_step"])
        self.assertIn("[TIA-501](https://linear.app/test/TIA-501)", radar_by_id["voxpocket"]["next_step"])
        self.assertEqual(radar_by_id["financial"]["status"], "❄️ 已停滞 10 天")
        self.assertIn("👉", radar_by_id["financial"]["next_step"])

        # F3 + F4 + F5: Linear-only activation (no git repos), unprefixed Todo handles, and completedAt delivery evidence (label-only updatedAt ignored)
        linear_only_section, linear_only_payload = self.collect(
            dev_root=self.root / "empty-no-git-dev",
            use_host_sources=False,
            linear=[
                issue("TIA-502", "VoxPocket EventKit 双向同步", "Todo", "unstarted", completedAt="2026-11-29T04:00:00+08:00", updatedAt="2026-11-29T04:00:00+08:00", project={"name": "Personal Products & Home"}),
            ],
        )
        self.assert_valid_section(linear_only_section)
        self.assertIn("**🧭 /workflow-hub 全域推进与 Backlog 雷达**", linear_only_section)
        lo_vox = next(r for r in linear_only_payload["workflow_hub_radar"] if r["id"] == "voxpocket")
        self.assertIn("🔥 推进中", lo_vox["status"])
        self.assertIn("[TIA-502](https://linear.app/test/TIA-502)", lo_vox["next_step"])

        # Partial git checkout (only user-skills has .git, VoxPocket has no .git, label-only updatedAt without completedAt must NOT trigger 🔥 推进中)
        partial_dev = self.root / "partial-git-dev"
        (partial_dev / "user-skills").mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--quiet", str(partial_dev / "user-skills")], env=env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(partial_dev / "user-skills"), "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "old"],
            env={**env, "GIT_AUTHOR_DATE": "2026-11-10T10:00:00+08:00", "GIT_COMMITTER_DATE": "2026-11-10T10:00:00+08:00"},
            check=True,
            capture_output=True,
        )
        partial_sec, partial_payload = self.collect(
            dev_root=partial_dev,
            use_host_sources=False,
            linear=[
                issue("TIA-503", "VoxPocket 热键状态同步", "Todo", "unstarted", updatedAt="2026-11-29T05:00:00+08:00", project={"name": "Personal Products & Home"}),
            ],
        )
        self.assert_valid_section(partial_sec)
        p_radar = {r["id"]: r for r in partial_payload["workflow_hub_radar"]}
        self.assertEqual(p_radar["voxpocket"]["status"], "⏸️ 待盘点")
        self.assertIn("[TIA-503](https://linear.app/test/TIA-503)", p_radar["voxpocket"]["next_step"])
        self.assertEqual(p_radar["workflows-and-blog"]["status"], "❄️ 已停滞 19 天")

        # Misordered radar section must be rejected by validate_markdown
        markdown, _ = daily_brief.render_brief(self.target, [], [], [], [], buddies_section=section)
        self.assertEqual(daily_brief.validate_markdown(markdown), [])
        misplaced = markdown.replace("**🧭 /workflow-hub 全域推进与 Backlog 雷达**", "TEMP_RADAR").replace(
            "**📚 今日学习链接", "**🧭 /workflow-hub 全域推进与 Backlog 雷达**\n\n**📚 今日学习链接"
        ).replace("TEMP_RADAR", "")
        self.assertTrue(any("workflow-hub radar subsection" in err for err in daily_brief.validate_markdown(misplaced)))

    def test_wave15_single_linear_fetch_strip_html_comments_overview_md_and_radar_dedup(self):
        # 1) HTML comments in Daily Learn issue description and local cards without source_url
        vault_dir = self.dev_root / "Personal" / "knowledge-vault" / "concepts"
        vault_dir.mkdir(parents=True, exist_ok=True)
        (vault_dir / "local-only-card.md").write_text(
            f"---\ntitle: Local Card No Source\nupdated: {self.target.isoformat()}\n---\n## ⚡ 一句话本质（TL;DR）\n> 本地沉淀无外链\n",
            encoding="utf-8",
        )
        learn_dir = self.jobs_root / "daily-learning"
        learn_dir.mkdir(parents=True, exist_ok=True)
        (learn_dir / "state.json").write_text(
            json.dumps({
                "lastRunAt": f"{self.target.isoformat()}T02:50:10Z",
                "overviewMd": "## Daily Learning\n" + json.dumps({
                    "ok": True,
                    "topics": [{"title": "OverviewMd Parsed Topic", "source_uri": "https://github.com/vercel-labs/agent-skills", "why_now": "消除布尔 Props 爆炸"}]
                }),
            }),
            encoding="utf-8",
        )
        learn_issue = issue(
            "TIA-1195",
            f"[Daily Learn {self.target.isoformat()}] 今日 1 个推荐学习主题",
            description=f"<!-- GTT-LINEAR-DEDUP:daily-learn-{self.target.isoformat()} -->\n<!-- multica-cursor:daily-learn-{self.target.isoformat()} -->\n真正的首行摘要内容",
        )
        cross_cutting_backlog = issue(
            "TIA-1199",
            "[Backlog] user-skills workflow-hub 与 AIDash 遥测看板联动",
            "Backlog",
            "backlog",
            description="涉及 user-skills workflow-hub skill-retro agent-retro 与 aidash",
            project={"name": "user-skills"},
        )
        sec, payload = self.collect(
            dev_root=self.dev_root,
            aidash_jobs_root=self.jobs_root,
            use_host_sources=True,
            linear=[learn_issue, cross_cutting_backlog],
        )
        self.assertNotIn("GTT-LINEAR-DEDUP", sec)
        self.assertNotIn("multica-cursor", sec)
        self.assertIn("真正的首行摘要内容", sec)
        self.assertIn("OverviewMd Parsed Topic", sec)
        local_card_row = next(r for r in payload["learning"] if r["title"] == "Local Card No Source")
        self.assertEqual(local_card_row["url"], "")
        self.assertEqual(local_card_row["category"], "待发博客 · 本地卡片")
        # Cross-cutting backlog issue TIA-1199 appears in at most 1 radar domain
        radar_hits = [r["id"] for r in payload["workflow_hub_radar"] if "TIA-1199" in r["next_step"]]
        self.assertEqual(len(radar_hits), 1)

    def test_truncate_markdown_safe_preserves_links_code_bold_and_strips_dangling_words(self):
        # 1) Never cut inside [label](url); drop link if label doesn't fit
        with_link = "处理 [TIA-435](https://linear.app/tianpeili/issue/TIA-435) 的后续回归验收任务"
        cut_link = secretary.truncate_markdown_safe(with_link, 12)
        self.assertIn("[TIA-435](https://linear.app/tianpeili/issue/TIA-435)", cut_link)
        self.assertNotIn("https:…", cut_link)

        tight_link = "先核对再推进 [TIA-435](https://linear.app/tianpeili/issue/TIA-435)"
        cut_tight = secretary.truncate_markdown_safe(tight_link, 8)
        self.assertNotIn("[TIA-435](https:", cut_tight)
        self.assertEqual(cut_tight.count("["), cut_tight.count("]"))

        leading_oversize = "[超长链接标签不该被切成半截文字](https://linear.app/tianpeili/issue/TIA-435) 后续说明"
        cut_leading = secretary.truncate_markdown_safe(leading_oversize, 8)
        self.assertNotIn("超长链接标签", cut_leading)
        self.assertIn("后续说明", cut_leading)
        self.assertEqual(secretary.truncate_markdown_safe("[超长链接标签](https://linear.app/tianpeili/issue/TIA-435)", 4), "")

        # 2) Never leave unclosed inline backticks or ** or parentheses
        unclosed_code = "清理 `otter-workspace.temp 临时目录与残留构建缓存"
        cut_code = secretary.truncate_markdown_safe(unclosed_code, 16)
        self.assertEqual(cut_code.count("`") % 2, 0)
        self.assertNotIn("`otter-workspace.temp", cut_code)

        mid_code = "修复模块 `buddies_secretary_text_base.py` 的边界截断逻辑"
        cut_mid = secretary.truncate_markdown_safe(mid_code, 12)
        self.assertEqual(cut_mid.count("`") % 2, 0)

        # 3) Strip trailing dangling particles/conjunctions
        dangling = "将 workflow-hub 与"
        self.assertEqual(secretary.truncate_markdown_safe(dangling, 20), "将 workflow-hub")

        # 4) Narrowed humanize regex preserves concrete module/app names
        self.assertIn("VoxPocket.app", secretary._humanize_summary("/Applications/VoxPocket.app rebuilt & reinstalled"))
        self.assertIn("agent-retro", secretary._humanize_summary("cap agent-retro output <=16KB and add lock"))

        # 5) render_dual_zone_brief does not repeat summary[:16] in why and preserves script basename in backticks
        plan_a, todos = daily_brief.render_brief(TODAY, [issue("TIA-1", "推进核心网关重构与全链路压测验收", priority=1)], [], [], [])
        dz_md = daily_brief.render_dual_zone_brief(TODAY, plan_a, todos, rollup_counts={"dedup": 0})
        upper = dz_md.split("<details>", 1)[0]
        self.assertNotIn("（推进核心网关重构", upper)
        cleaned_cmd = daily_brief._sanitize_human_zone_text("运行 `python3 skills/team-lead/scripts/goal-supervisor.py --bad` 报错")
        self.assertIn("`goal-supervisor.py`", cleaned_cmd)
        self.assertNotIn("该高频探针模式", cleaned_cmd)
        self.assertNotIn("脚本入口", cleaned_cmd)

    def test_wave21d_rollup_result_limit_56_no_boilerplate_and_email_brief_summary_56(self):
        # 1) Unmatched PR/Issue title preserves cleaned real delivery title up to 56 chars without degrading to "完成交付"
        real_pr_title = "feat(aidash): 实现多设备 M2 实时状态聚合与延迟探针告警面板"
        res = daily_brief._format_rollup_result(
            real_pr_title,
            {"title": real_pr_title, "repo": "LeePepe/AIDash"},
            "LeePepe/AIDash",
            {},
            {},
            {},
        )
        self.assertNotEqual(res, "完成交付")
        self.assertIn("实现多设备 M2 实时状态聚合与延迟探针告警面板", res)
        self.assertLessEqual(len(daily_brief._plain(res)), 56)

        slug_only_title = "feat: us-wave21d-custom-slug-only"
        res_slug = daily_brief._format_rollup_result(
            slug_only_title,
            {"title": slug_only_title, "repo": "LeePepe/user-skills"},
            "LeePepe/user-skills",
            {},
            {},
            {},
        )
        self.assertNotEqual(res_slug, "完成交付")
        self.assertIn("us-wave21d-custom-slug-only", res_slug)
        self.assertEqual(daily_brief._summarize_completed(""), "")

        # 2) email-action-pipeline.py relaxes brief_summary to 56 chars with safe truncation
        pipeline_spec = importlib.util.spec_from_file_location(
            "email_action_pipeline_w21d", ROOT / "skills/linear-board/scripts/email-action-pipeline.py"
        )
        pipeline = importlib.util.module_from_spec(pipeline_spec)
        assert pipeline_spec and pipeline_spec.loader
        pipeline_spec.loader.exec_module(pipeline)
        action = pipeline.classify_actionable_email({
            "email_item_id": "AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A6LMpo9Of7EymTgIos9RPlAAPt2c6R999",
            "target_link": "https://outlook.office.com/mail/MBX/applink/read/AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A6LMpo9Of7EymTgIos9RPlAAPt2c6R999",
            "subject": "TestFlight build warning on Package.swift entitlement configuration",
            "sender": "App Store Connect",
            "what_to_do": "请在独立 worktree 中更新 Package.swift 与 Info.plist 的后台推送权限配置并补充回归测试",
            "actionable_engineering": True,
        })
        self.assertIsNotNone(action)
        self.assertGreater(len(action["brief_summary"]), 25)
        self.assertLessEqual(len(action["brief_summary"]), 56)
        self.assertIn("Package.swift", action["brief_summary"])

    def test_wave28_proactive_distillation_zero_filler_silence_when_absent_empty_or_no_ready_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_pool = root / "missing-instincts.jsonl"
            empty_pool = root / "empty-instincts.jsonl"
            empty_pool.write_text("", encoding="utf-8")
            non_ready_pool = root / "non-ready.jsonl"
            non_ready_records = [
                {"id": "inst-staging1", "status": "staging", "rule_summary": "Staging item", "recurrence_count": 1},
                {"id": "inst-approved1", "status": "approved", "rule_summary": "Approved item", "recurrence_count": 3},
                {"id": "inst-rejected1", "status": "rejected", "rule_summary": "Rejected item", "recurrence_count": 2},
                {"id": "inst-expired-status", "status": "expired", "rule_summary": "Expired status", "recurrence_count": 4},
                {
                    "id": "inst-expired-ts",
                    "status": "ready_for_review",
                    "rule_summary": "Past timestamp expired item",
                    "recurrence_count": 5,
                    "expires_at": "2026-11-10T00:00:00+08:00",
                },
            ]
            non_ready_pool.write_text("\n".join(json.dumps(r) for r in non_ready_records) + "\n", encoding="utf-8")

            for label, pool_path in (("missing", missing_pool), ("empty", empty_pool), ("non_ready", non_ready_pool)):
                with self.subTest(case=label):
                    res = daily_brief.generate(
                        TODAY,
                        dev_root=root,
                        handoff_root=root,
                        client=FakeClient([issue("TIA-1", "Ship gateway", priority=1)]),
                        instincts_pool=pool_path,
                        dry_run=True,
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["proactive_distillation_cards"], [])
                    self.assertEqual(res["proactive_distillation_ready_count"], 0)
                    for doc in (res["markdown"], res["secretary_markdown"]):
                        self.assertNotIn("正向讨论主动沉淀候选", doc)
                        self.assertNotIn("暂无候选", doc)
                        self.assertNotIn("inst-", doc)
                    self.assertEqual(daily_brief.validate_markdown(res["markdown"]), [])

    def test_wave28_proactive_distillation_top3_cap_sorting_three_line_cards_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pool_path = root / "candidate-instincts.jsonl"
            private_prefix = "/" + "Users" + "/alice"
            fixture_rows = [
                {
                    "id": "inst-low-rec",
                    "status": "ready_for_review",
                    "polarity": "positive_co_creation",
                    "rule_summary": "低频高置信度整包候选不应挤掉高频复现项",
                    "evidence_refs": ["sess-a1"],
                    "recurrence_count": 2,
                    "domain_hint": "howto",
                    "sink_verdict": {"tier": "tier_3_new_skill", "target_path": "skills/new-howto-helper/SKILL.md", "confidence": 0.99},
                    "target_hint": "skills/new-howto-helper/SKILL.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-top-1",
                    "status": "ready_for_review",
                    "polarity": "positive_co_creation",
                    "rule_summary": f"正向共创收敛后提议独立新技能（来自 {private_prefix}/work 与 TIA-501）",
                    "evidence_refs": ["handoff/us-wave28", "sess-b2", "sess-b3"],
                    "recurrence_count": 4,
                    "domain_hint": "skill-retro",
                    "sink_verdict": {
                        "tier": "tier_3_new_skill",
                        "target_path": "skills/skill-retro-new/SKILL.md",
                        "confidence": 0.88,
                    },
                    "target_hint": "skills/skill-retro-new/SKILL.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-top-2",
                    "status": "ready_for_review",
                    "polarity": "repeated_improvisation",
                    "rule_summary": "60d 零脚本零后台绑定僵尸技能整包退休提案（附 ghp_secret123456）",
                    "evidence_refs": ["sess-c1", "sess-c2", "sess-c3"],
                    "recurrence_count": 3,
                    "confidence": 0.92,
                    "domain_hint": "skill-contract",
                    "action_kind": "whole_skill_retire_merge",
                    "requires_owner_approval": True,
                    "sink_verdict": None,
                    "target_hint": "skills/legacy-stub/SKILL.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-top-3",
                    "status": "ready_for_review",
                    "polarity": "positive_co_creation",
                    "rule_summary": "同复现次数下按 confidence 降序排列整包卡片（参考 LeePepe/user-skills#355 快照）",
                    "evidence_refs": ["sess-d1", "sess-d2"],
                    "recurrence_count": 3,
                    "domain_hint": "workflow-hub",
                    "sink_verdict": {
                        "tier": "tier_3_new_skill_or_shared",
                        "target_path": "skills/shared-hub-new/SKILL.md",
                        "confidence": 0.75,
                    },
                    "target_hint": "skills/shared-hub-new/SKILL.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-tier2-silent",
                    "status": "ready_for_review",
                    "polarity": "positive_co_creation",
                    "rule_summary": "Tier-2 既有技能抽屉增量沉淀全自动执行不打扰 Owner",
                    "evidence_refs": ["sess-t2a", "sess-t2b"],
                    "recurrence_count": 9,
                    "domain_hint": "skill-retro",
                    "sink_verdict": {
                        "tier": "tier_2_existing_skill_drawer",
                        "target_path": "skills/skill-retro/references/progressive-evolution-playbook.md",
                        "confidence": 0.99,
                    },
                    "target_hint": "skills/skill-retro/references/progressive-evolution-playbook.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-tier1-silent",
                    "status": "ready_for_review",
                    "polarity": "positive_co_creation",
                    "rule_summary": "Tier-1 仓库级规则增量沉淀全自动执行不打扰 Owner",
                    "evidence_refs": ["sess-t1a", "sess-t1b"],
                    "recurrence_count": 8,
                    "domain_hint": "workflow-hub",
                    "sink_verdict": {
                        "tier": "tier_1_repo_agents_or_test",
                        "target_path": "AGENTS.md",
                        "confidence": 0.98,
                    },
                    "target_hint": "AGENTS.md",
                    "expires_at": "2026-12-15T00:00:00+08:00",
                },
                {
                    "id": "inst-staging-ignored",
                    "status": "staging",
                    "polarity": "positive_co_creation",
                    "rule_summary": "单次暂存不进晨报",
                    "evidence_refs": ["sess-e1"],
                    "recurrence_count": 9,
                    "sink_verdict": {"confidence": 0.99},
                },
            ]
            pool_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in fixture_rows) + "\n", encoding="utf-8")
            original_bytes = pool_path.read_bytes()

            res = daily_brief.generate(
                TODAY,
                dev_root=root,
                handoff_root=root,
                client=FakeClient([issue("TIA-501", "Wave 28 tracker", priority=1)]),
                instincts_pool=pool_path,
                dual_zone=True,
                dry_run=True,
            )
            self.assertEqual(pool_path.read_bytes(), original_bytes, "instincts pool must be consumed strictly read-only")
            self.assertTrue(res["ok"])
            self.assertEqual(res["proactive_distillation_ready_count"], 4)
            cards = res["proactive_distillation_cards"]
            self.assertEqual(len(cards), 3)
            self.assertEqual([c["id"] for c in cards], ["inst-top-1", "inst-top-2", "inst-top-3"])

            plan_a = res["plan_a_markdown"]
            self.assertEqual(daily_brief.validate_markdown(plan_a), [])
            self.assertIn("## 正向讨论主动沉淀候选（Top-3/4 待拍板）", plan_a)
            self.assertNotIn("inst-low-rec", plan_a)
            self.assertNotIn("inst-tier2-silent", plan_a)
            self.assertNotIn("inst-tier1-silent", plan_a)
            self.assertNotIn("inst-staging-ignored", plan_a)
            self.assertNotIn(private_prefix, plan_a)
            self.assertNotIn("ghp_secret123456", plan_a)
            self.assertIn("<redacted>", plan_a)
            loaded_res = daily_brief.load_proactive_distillation_cards(pool_path, reference_now=TODAY)
            self.assertEqual(loaded_res.auto_applied_or_silent_count, 2)
            self.assertTrue(all(c.get("auto_applied_or_silent_count") == 2 for c in cards))

            for card in cards:
                self.assertEqual(len(card["lines"]), 3)
                self.assertTrue(card["lines"][0].startswith(f"- **[{card['id']}] 规则/能力**："))
                self.assertTrue(card["lines"][1].startswith("  - **来源证据**："))
                self.assertIn(f"{card['recurrence_count']} 次复现", card["lines"][1])
                self.assertTrue(card["lines"][2].startswith("  - **建议落点**：`"))
                self.assertIn(f"python3 skills/skill-retro/scripts/skill_retro_probe.py instincts approve {card['id']}", card["lines"][2])
                self.assertIn(f"instincts reject {card['id']}", card["lines"][2])
                for line in card["lines"]:
                    self.assertIn(line, plan_a)
                self.assertIn(card["id"], res["secretary_markdown"])

            dz_verify = daily_brief._load_issue_brief_module().verify_dual_zone_issue(res["markdown"])
            self.assertTrue(dz_verify["ok"], dz_verify)

            # Verify CLI --instincts-pool and SKILL_RETRO_INSTINCT_POOL_PATH env override
            env_vars = {
                **os.environ,
                "LINEAR_DAILY_BRIEF_DEV_ROOT": str(root),
                "LINEAR_DAILY_BRIEF_HANDOFF_ROOT": str(root),
                "SKILL_RETRO_INSTINCT_POOL_PATH": str(pool_path),
            }
            with mock.patch.dict(os.environ, env_vars), mock.patch.object(daily_brief, "_load_linear_client", return_value=FakeClient()), contextlib.redirect_stdout(io.StringIO()) as buf_env:
                rc_env = daily_brief.main(["--date", "2026-11-15", "--dry-run", "--json"])
            self.assertEqual(rc_env, 0)
            parsed_env = json.loads(buf_env.getvalue())
            self.assertEqual(parsed_env["proactive_distillation_ready_count"], 4)
            self.assertEqual(len(parsed_env["proactive_distillation_cards"]), 3)

            empty_override = root / "override-empty.jsonl"
            empty_override.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, env_vars), mock.patch.object(daily_brief, "_load_linear_client", return_value=FakeClient()), contextlib.redirect_stdout(io.StringIO()) as buf_cli:
                rc_cli = daily_brief.main(["--date", "2026-11-15", "--dry-run", "--instincts-pool", str(empty_override), "--json"])
            self.assertEqual(rc_cli, 0)
            parsed_cli = json.loads(buf_cli.getvalue())
            self.assertEqual(parsed_cli["proactive_distillation_ready_count"], 0)
            self.assertEqual(parsed_cli["proactive_distillation_cards"], [])

    def test_c1_c2_c3_secretary_4block_console_drawers_work_isolation_and_capability_radar(self):
        # Verify Level A collect_linear excludes TIA-1213 (mbp-wave24) & TIA-1214 (mbp-wave25) while keeping TIA-463
        mbp_24 = issue(
            "TIA-1213",
            "[Goal] mbp-wave24-email-avalanche-and-cache-fix: 邮件雪崩修复",
            "In Progress",
            "started",
            project={"name": "user-skills"},
            description="Fix wat_work_context.py and sapphire-telemetry-analysis",
        )
        mbp_25 = issue(
            "TIA-1214",
            "[Goal] mbp-wave25-private-relations-and-skillopt",
            "Done",
            "completed",
            completedAt="2026-11-28T10:00:00+08:00",
            project={"name": "Personal Core & Gateways"},
            description="job skills/Wat/邮件监督, intern-recruiting, private-relations.json",
        )
        hub_463 = issue(
            "TIA-463",
            "[M2-Sync] 跨设备总账本",
            "In Progress",
            "started",
            description="<!-- GTT-M2-SYNC-HUB:v1 -->\nPart 1 · Work wat_work_context\nPart 2 · Non-Work",
        )
        work_mail = issue(
            "TIA-574",
            "[Email Action] 修复微软必应 34.6.441116001 ITMS-90683（BingChina Info.plist）",
            "Todo",
            "unstarted",
            description='<!-- GTT-EMAIL-ACTION:v1 {"email_item_id": "id-574", "plan_file": "/tmp/574.plan.json", "email_url": "https://outlook.office.com/mail/id574", "brief_summary": "修复微软必应 ITMS-90683"} -->',
            labels={"nodes": [{"name": "Needs Decision"}]},
        )
        personal_done = issue(
            "TIA-1210",
            "[Goal] us-sec-console: 重构每日秘书四块渐进总控台",
            "Done",
            "completed",
            completedAt="2026-11-28T18:00:00+08:00",
            project={"name": "user-skills"},
        )
        eligible, warns = daily_brief.collect_linear(FakeClient([mbp_24, mbp_25, hub_463, work_mail, personal_done]), self.target)
        self.assertFalse(warns)
        eligible_ids = [i["identifier"] for i in eligible]
        self.assertNotIn("TIA-1213", eligible_ids)
        self.assertNotIn("TIA-1214", eligible_ids)
        self.assertIn("TIA-463", eligible_ids)
        self.assertIn("TIA-574", eligible_ids)
        self.assertIn("TIA-1210", eligible_ids)

        cap_path = self.write_json(
            self.root / ".local/state/workflow-hub/capability-radar.json",
            {"nodes_and_edges": {"summary_counts": {"total_nodes": 31, "by_lamp": {"green": 16, "yellow": 13, "orange": 2, "red": 0}}}},
        )
        for job_id in secretary.JOB_IDS:
            self.write_json(self.jobs_root / job_id / "state.json", {"sourceAsOf": "2026-11-29", "lastResult": "success"})
        for job_id in secretary.AIDASH_JOB_IDS:
            self.write_json(self.jobs_root / job_id / "state.json", {"lastDeliveredDate": "2026-11-29", "lastResult": "success", "delivered_count": 4})

        section, payload = self.collect(
            linear=eligible,
            aidash_jobs_root=self.jobs_root,
            use_host_sources=True,
            capability_radar_path=cap_path,
            patrol_digest={j: {"status": "success", "summary": "ok"} for j in secretary.JOB_IDS},
        )
        self.assertEqual(payload["capability_radar_summary"]["green"], 16)
        self.assertEqual(payload["capability_radar_summary"]["total_nodes"], 31)
        self.assertEqual(len(payload["jobs"]), 11)

        # Build secretary markdown with >5 items in active/closed to verify <=4 drawers, <=5 items/drawer, open/collapsed rules
        todos = [
            {"group": "needs", "number": 1, "summary": "修复微软必应 ITMS-90683", "ref": "TIA-574", "action": "[📧 打开原邮件](https://outlook.office.com/mail/id574)"},
            *[{"group": "active", "number": idx + 1, "summary": f"个人在途任务 {idx}", "ref": f"TIA-130{idx}", "m3_topic": f"topic-{idx}"} for idx in range(1, 7)],
            {"group": "planned", "number": 8, "summary": "顺推候选任务", "ref": "TIA-1309"},
        ]
        closed_many = [
            {"space": "skills-workflow", "summary": f"完成个人技能交付 {i}", "refs": [f"[TIA-120{i}](https://linear.app/test/TIA-120{i})"], "status": "已关单"}
            for i in range(1, 7)
        ]
        sec_md = secretary.build_secretary_markdown(
            daily_brief._brief_title(self.target),
            todos,
            section,
            linear_issue=issue("TIA-1299", daily_brief._brief_title(self.target)),
            buddies_daily={**payload, "closed_items": closed_many, "learning": [{"title": "Card 1"}]},
        )
        # TIA-574 Work email filtered out -> 0 needs items -> tab_needs omitted and default tab is tab_todo!
        self.assertTrue(sec_md.startswith("### 🗓️ 每日秘书 · 11-29 简报"))
        self.assertIn("```cindy-ui", sec_md)
        self.assertNotIn("TIA-574", sec_md)
        self.assertNotIn("微软必应", sec_md)
        self.assertNotIn("<details", sec_md)
        self.assertNotIn("|---|---|", sec_md)
        self.assertNotRegex(sec_md, r"(?i)herdr")
        ops = [json.loads(ln) for ln in sec_md.splitlines() if ln.startswith("{")]
        self.assertEqual([op["seq"] for op in ops], list(range(1, len(ops) + 1)))
        self.assertEqual(ops[0]["version"], 1)
        by_id = {op["id"]: op for op in ops}
        self.assertEqual(by_id["kpi_grid"]["props"]["columns"], 3)
        self.assertEqual(by_id["kpi_grid"]["props"]["mobileColumns"], 3)
        self.assertNotIn("stat_health", by_id)
        self.assertNotIn("定时通过率", sec_md)
        self.assertEqual(by_id["stat_needs"]["props"]["value"], 0)
        self.assertEqual(by_id["stat_active"]["props"]["label"], "今日在途")
        self.assertEqual(by_id["stat_active"]["props"]["value"], 7)
        self.assertEqual(by_id["stat_closed"]["props"]["value"], 6)
        self.assertEqual(by_id["main_tabs"]["props"]["default"], "tab_todo")
        self.assertNotIn("tab_needs", by_id)
        self.assertNotIn("tab_alerts", by_id)
        self.assertNotIn("tab_health", by_id)
        self.assertLessEqual(len(by_id["tbl_todo"]["props"]["rows"]), 5)
        self.assertIn("closed_overview_steps", by_id)
        self.assertLessEqual(len(by_id["tbl_closed"]["props"]["rows"]), 8)
        self.assertIn("todo_more_txt", by_id)
        self.assertIn("closed_more_txt", by_id)
        self.assertEqual(by_id["closed_open_btn"]["props"]["open"], "https://linear.app/test/TIA-1299")
        self.assertIn("quiet_footer", by_id)
        self.assertIn("灵感猎手", by_id["quiet_footer"]["props"]["text"])

        # When closed_items > 8, renders domain-grouped details drawers + overview steps, and when abnormal_jobs > 0 renders ⚠️ 后台提醒 Tab
        degraded_jobs = [
            *[{"job": j, "status": "⚠️ 降级", "summary": f"{j} 漂移"} for j in secretary.JOB_IDS[:6]],
            {"job": "effect-radar", "status": "✅ 成功", "summary": "精选 4 项"},
        ]
        closed_multi_domain = [
            *[{"space": "skills-workflow", "summary": f"技能交付 {i}", "refs": [f"[#35{i}](https://github.com/LeePepe/user-skills/pull/35{i})"]} for i in range(1, 6)],
            *[{"space": "AIDash", "summary": f"数仓交付 {i}", "refs": [f"[#36{i}](https://github.com/LeePepe/AIDash/pull/36{i})"]} for i in range(1, 4)],
            {"space": "VoxPocket", "summary": "retire 11 legacy speckit- wrappers", "refs": ["[#190](https://github.com/LeePepe/VoxPocket/pull/190)"]},
            {"space": "VitalStride", "summary": "你是重建后的 VitalStride 专属 M2（交互式编排入口）", "refs": ["[TIA-924](https://linear.app/test/TIA-924)"]},
            {"space": "cindy-freehand-harness", "summary": "d cleanly inside packages/cindy-freehand-harness", "refs": []},
        ]
        sec_md_open = secretary.build_secretary_markdown(
            daily_brief._brief_title(self.target),
            [{"group": "needs", "number": 1, "summary": "个人待拍板事项", "ref": "TIA-1288"}, *todos[1:3]],
            section,
            buddies_daily={**payload, "jobs": degraded_jobs, "closed_items": closed_multi_domain},
        )
        self.assertNotRegex(sec_md_open, r"(?i)herdr")
        self.assertNotIn("你是重建后的", sec_md_open)
        self.assertNotIn("d cleanly inside", sec_md_open)
        self.assertIn("完成 VitalStride 协同会话挂载与账本对齐", sec_md_open)
        self.assertIn("完成 cindy-freehand-harness 原生插件实现、单测与打包验收", sec_md_open)
        ops_open = {op["id"]: op for op in (json.loads(ln) for ln in sec_md_open.splitlines() if ln.startswith("{"))}
        self.assertEqual(ops_open["main_tabs"]["props"]["default"], "tab_needs")
        self.assertIn("tab_needs", ops_open)
        self.assertIn("tab_alerts", ops_open)
        self.assertIn("⚠️ 后台提醒", ops_open["tab_alerts"]["props"]["label"])
        self.assertIn("closed_det_skills", ops_open)
        self.assertIn("closed_det_aidash", ops_open)
        self.assertIn("closed_det_products", ops_open)
        self.assertIn("closed_det_cindy", ops_open)
        self.assertTrue(ops_open["closed_det_skills"]["props"]["open"])
        self.assertFalse(ops_open["closed_det_aidash"]["props"]["open"])
        self.assertLessEqual(len(ops_open["health_steps"]["props"]["items"]), 5)
        self.assertTrue(any("local-worktree-gc" in item["label"] for item in ops_open["health_steps"]["props"]["items"]))



if __name__ == "__main__":
    unittest.main()
