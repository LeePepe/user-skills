#!/usr/bin/env python3
"""Unit tests for the `issue-brief` skill (`verify_issue_format.py`) and producer integrations."""

from __future__ import annotations

from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, rel_path: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ISSUE_BRIEF = _load_module("verify_issue_format_test", "skills/issue-brief/scripts/verify_issue_format.py")
AUTOPILOT = _load_module("autopilot_dual_zone_test", "skills/retro-loop/scripts/multica_skills_autopilot.py")
DIGEST = _load_module("digest_dual_zone_test", "skills/knowledge-digest/scripts/digest_vault.py")
DAILY_BRIEF = _load_module("daily_brief_dual_zone_test", "skills/linear-board/scripts/daily-brief.py")


class IssueBriefSkillTests(unittest.TestCase):
    def test_render_and_verify_dual_zone_roundtrip(self) -> None:
        md = ISSUE_BRIEF.render_dual_zone_issue(
            tldr="今日巡检发现 2 个高频技能存在重复打回风险，勾选对应项后即可自动下沉脚本检查。",
            items=[
                {"what": "为 `team-lead` 收敛常见漏检", "why": "将高频返工规则固化为确定性脚本检查"},
                {"what": "为 `knowledge-digest` 补齐防重断言", "why": "避免旧状态阻塞每日新选题推荐"},
            ],
            cursor="skills-roi-2026-11-19",
            extra_comments=["<!-- multica-skills-autopilot:skills-roi-2026-11-19 -->"],
            ai_context_md="## Telemetry\n\n| Metric | Value |\n|---|---|\n| `S10` | `0.0199` |\n| `EV-001` | `pass` |",
            ai_payload={"topic_key": "team-lead", "sample_size": 1420},
        )
        report = ISSUE_BRIEF.verify_dual_zone_issue(md)
        self.assertTrue(report["ok"], report)
        self.assertLessEqual(report["human_zone_lines"], 15)
        self.assertEqual(report["checkbox_count"], 2)
        self.assertEqual(report["cursor"], "skills-roi-2026-11-19")
        self.assertIn(ISSUE_BRIEF.CANONICAL_DETAILS_OPEN, md)
        self.assertIn('"sample_size": 1420', md)

    def test_verify_catches_human_zone_line_budget_and_noise_violations(self) -> None:
        noisy_lines = [
            "<!-- multica-cursor:bad-case -->",
            "",
            "**一句话结论**：S10 与 M2 指标告警，关联提交 a1b2c3d4 与 1a895cfa-3ed5-45f5-aaf1-a24b10b502fc。",
            "",
            "| Skill | Score |",
            "|---|---|",
            "| team-lead | EV-001 / DC-002 / H3 / R10 / V2 |",
            "",
            "```bash",
            "python3 skills/retro-loop/scripts/multica_skills_autopilot.py --dry-run",
            "```",
            *[f"- [ ] {idx}. 额外人类区噪音行 {idx} — 具体原因 #{idx}" for idx in range(1, 42)],
            "",
            ISSUE_BRIEF.CANONICAL_DETAILS_OPEN,
            "context",
            "</details>",
        ]
        report = ISSUE_BRIEF.verify_dual_zone_issue("\n".join(noisy_lines))
        self.assertFalse(report["ok"])
        codes = {v["code"] for v in report["violations"]}
        self.assertIn("human-zone-line-budget", codes)
        self.assertIn("human-zone-internal-code", codes)
        self.assertIn("human-zone-uuid", codes)
        self.assertIn("human-zone-fenced-code", codes)
        self.assertIn("human-zone-cli-command", codes)

        forbid_table_report = ISSUE_BRIEF.verify_dual_zone_issue(
            "\n".join(noisy_lines),
            allow_compact_table=False,
        )
        self.assertIn("human-zone-markdown-table", {v["code"] for v in forbid_table_report["violations"]})

    def test_verify_allows_rich_tia15_tables_and_rejects_duplicate_boilerplate_items(self) -> None:
        tia15_rich = (
            "<!-- multica-cursor:loop-financial-rebalance-pulse-2026-11-20 -->\n\n"
            "**核心结论**：当前组合**科技进攻仓位占比 83.39%（¥86,358.24，较目标 35% 超配 +48.39%）**，且 **8 天后（11月28日）有 3 笔 C 类份额满 30 天免赎回费解锁**。\n\n"
            "### 1. 全天候五象限仓位偏离表（实盘净值）\n"
            "| 象限 | 当前市值 (CNY) | 实际占比 | 目标占比 | 偏离度 |\n"
            "|---|---:|---:|---:|---:|\n"
            "| **科技进攻** | ¥86,358.24 | **83.39%** | 35.0% | **+48.39%** |\n"
            "| **宽基指数** | ¥17,198.75 | **16.61%** | 30.0% | -13.39% |\n\n"
            "### 2. 近期即将满期 0 赎回费解锁批次（FIFO 精确份额）\n"
            "| 基金代码 | 确认日期 | 剩余份额 | **0 费率解锁日** | 距离解锁 |\n"
            "|---|---|---:|---|---:|\n"
            "| **017811** | 2026-10-29 | **800.00 份** (≈¥1,969) | **2026-11-28** | **8 天** |\n\n"
            "### 3. 待你拍板的执行项\n"
            "- [ ] **1. 停投超配科技定投** — 将月度 ¥10,000 定投预算从科技进攻切换至黄金（15%）+ 红利低波（10%）\n"
            "- [ ] **2. 11月28日解锁批次预约提醒** — `017811`（800份）满 30 天免赎回费后评估调仓至防守象限\n\n"
            f"{ISSUE_BRIEF.CANONICAL_DETAILS_OPEN}\n"
            "- `source`: `Financial ledger`\n"
            "</details>\n"
        )
        rich_report = ISSUE_BRIEF.verify_dual_zone_issue(tia15_rich)
        self.assertTrue(rich_report["ok"], rich_report)
        self.assertEqual(rich_report["max_human_lines"], 45)
        self.assertLessEqual(rich_report["human_zone_lines"], 45)

        tia5_bad = (
            "<!-- multica-cursor:spec-code-drift-patrol-bad -->\n\n"
            "**一句话结论**：检测到漂移。\n\n"
            "- [ ] 1. 同步规格文档（VitalStride） — Specification references a path absent from the main snapshot\n"
            "- [ ] 2. 同步规格文档（VitalStride） — Specification references a path absent from the main snapshot\n\n"
            f"{ISSUE_BRIEF.CANONICAL_DETAILS_OPEN}\nctx\n</details>\n"
        )
        tia5_res = ISSUE_BRIEF.verify_dual_zone_issue(tia5_bad)
        self.assertFalse(tia5_res["ok"])
        self.assertIn("duplicate_boilerplate_items", {v["code"] for v in tia5_res["violations"]})

        tia14_bad = (
            "<!-- multica-cursor:skills-roi-bad -->\n\n"
            "**一句话结论**：检测到 3 个技能需优化。\n\n"
            "- [ ] 1. 收敛技能 team-lead 的触发与回归门禁 — 降低返工率与无效上下文消耗\n"
            "- [ ] 2. 收敛技能 howto 的触发与回归门禁 — 降低返工率与无效上下文消耗\n"
            "- [ ] 3. 收敛技能 update-swiftui-apis 的触发与回归门禁 — 降低返工率与无效上下文消耗\n\n"
            f"{ISSUE_BRIEF.CANONICAL_DETAILS_OPEN}\nctx\n</details>\n"
        )
        tia14_res = ISSUE_BRIEF.verify_dual_zone_issue(tia14_bad)
        self.assertFalse(tia14_res["ok"])
        self.assertIn("duplicate_boilerplate_items", {v["code"] for v in tia14_res["violations"]})

    def test_verify_catches_commit_sha_missing_cursor_and_unbalanced_details(self) -> None:
        bad_md = (
            "没有结论前缀，直接泄露 9d8cd4c9f012 提交号。\n\n"
            "<details><summary>🤖 AI 执行上下文与确定性证据（人无需展开）</summary>\n"
            "only open tag without closing tag\n"
        )
        report = ISSUE_BRIEF.verify_dual_zone_issue(bad_md)
        self.assertFalse(report["ok"])
        codes = {v["code"] for v in report["violations"]}
        self.assertIn("missing-cursor", codes)
        self.assertIn("missing-tldr", codes)
        self.assertIn("missing-checkable-items", codes)
        self.assertIn("unbalanced-details", codes)
        self.assertIn("human-zone-commit-sha", codes)

    def test_cli_render_and_verify_exit_codes(self) -> None:
        script = ROOT / "skills" / "issue-brief" / "scripts" / "verify_issue_format.py"
        with tempfile.TemporaryDirectory() as tmp:
            payload_path = Path(tmp) / "input.json"
            md_path = Path(tmp) / "rendered.md"
            payload_path.write_text(
                json.dumps(
                    {
                        "tldr": "今日新增 2 个待确认事项，勾选后即可由后台自动执行。",
                        "items": [
                            {"what": "清理过期分支工作树", "why": "释放本地磁盘并消除无意义巡检"},
                            {"what": "补齐技能契约回归用例", "why": "防止相同格式缺陷再次上线"},
                        ],
                        "cursor": "cli-test-2026-11-19",
                        "ai_context_md": "- `cmd`: `./scripts/verify`",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            render_proc = subprocess.run(
                [sys.executable, str(script), "render", "--input", str(payload_path), "--output", str(md_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(render_proc.returncode, 0, render_proc.stderr)
            verify_proc = subprocess.run(
                [sys.executable, str(script), "verify", str(md_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(verify_proc.returncode, 0, verify_proc.stdout)
            parsed = json.loads(verify_proc.stdout)
            self.assertTrue(parsed["ok"])

            bad_proc = subprocess.run(
                [sys.executable, str(script), "verify", "-"],
                input="Plain unformatted body without details or cursor\n",
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_proc.returncode, 2)
            bad_parsed = json.loads(bad_proc.stdout)
            self.assertFalse(bad_parsed["ok"])

    def test_cli_aliases_guidance_and_inspect_issue_soft_advisory(self) -> None:
        script = ROOT / "skills" / "issue-brief" / "scripts" / "verify_issue_format.py"
        valid_md = ISSUE_BRIEF.render_dual_zone_issue(
            tldr="待办事项已收敛，确认后即可继续执行。",
            items=[
                {"what": "修复格式契约", "why": "保持写入可验证", "checked": True},
                {"what": "补齐兼容参数", "why": "减少调用方摩擦"},
            ],
            cursor="inspect-cli-test",
            ai_context_md="- `source`: `TIA-137`",
        )
        invalid_md = "plain body without Dual-Zone fields\n"

        def run(*args: str, input_text: str | None = None):
            return subprocess.run(
                [sys.executable, str(script), *args],
                input=input_text,
                capture_output=True,
                text=True,
                check=False,
            )

        with tempfile.TemporaryDirectory() as tmp:
            valid_path = Path(tmp) / "valid.md"
            invalid_path = Path(tmp) / "invalid.md"
            valid_path.write_text(valid_md, encoding="utf-8")
            invalid_path.write_text(invalid_md, encoding="utf-8")

            for alias in ("--file", "--input", "-f", "-i"):
                proc = run("verify", alias, str(valid_path), "--json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(json.loads(proc.stdout)["ok"])
                self.assertEqual(proc.stderr, "")

            for alias in ("--file", "--input"):
                proc = run("verify", alias, str(invalid_path), "--json")
                self.assertEqual(proc.returncode, 2)
                self.assertFalse(json.loads(proc.stdout)["ok"])
                self.assertLessEqual(len(proc.stderr.splitlines()), 3)
                self.assertIn("skills/issue-brief/references/dual-zone-spec.md", proc.stderr)

            unknown = run("verify", "--definitely-unknown", str(valid_path))
            self.assertEqual(unknown.returncode, 2)
            self.assertLessEqual(len(unknown.stderr.splitlines()), 3)
            self.assertIn("skills/issue-brief/references/dual-zone-spec.md", unknown.stderr)

            issue = {
                "identifier": "TIA-137",
                "id": "tia-137-uuid",
                "title": "Keep issue inspection objective",
                "state": {"name": "Todo"},
                "priority": 2,
                "assignee": {"id": "assignee-1"},
                "description": valid_md,
            }
            issue_path = Path(tmp) / "issue.json"
            wrapped_path = Path(tmp) / "wrapped-issue.json"
            issue_path.write_text(json.dumps(issue), encoding="utf-8")
            wrapped_path.write_text(json.dumps({"issue": issue}), encoding="utf-8")

            for input_args, input_text in (
                (("--input", str(issue_path)), None),
                (("--input", "-"), json.dumps({"issue": issue})),
            ):
                proc = run("inspect-issue", *input_args, input_text=input_text)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                facts = json.loads(proc.stdout)
                self.assertTrue(facts["dual_zone_ok"])
                self.assertEqual(facts["identifier"], "TIA-137")
                self.assertEqual(facts["assignee_id"], "assignee-1")
                self.assertEqual(facts["checkbox_open_count"], 1)
                self.assertEqual(facts["checkbox_checked_count"], 1)
                self.assertEqual(facts["checkbox_total_count"], 2)
                self.assertEqual(proc.stderr, "")

            invalid_issue = dict(issue, description=invalid_md)
            wrapped_path.write_text(json.dumps({"issue": invalid_issue}), encoding="utf-8")
            advisory = run("inspect", "--input", str(wrapped_path), "--summary")
            self.assertEqual(advisory.returncode, 0)
            self.assertFalse(json.loads(advisory.stdout)["dual_zone_ok"])
            self.assertLessEqual(len(advisory.stderr.splitlines()), 3)
            self.assertIn("skills/issue-brief/references/dual-zone-spec.md", advisory.stderr)
            self.assertLessEqual(len(advisory.stdout.encode("utf-8")), 8192)

            missing = run("inspect-issue", "--input", str(Path(tmp) / "missing.json"))
            self.assertEqual(missing.returncode, 2)
            self.assertFalse(json.loads(missing.stdout)["ok"])
            self.assertLessEqual(len(missing.stderr.splitlines()), 3)
            self.assertIn("skills/issue-brief/references/dual-zone-spec.md", missing.stderr)

            invalid_json = run("inspect-issue", "--input", "-", input_text="not-json")
            self.assertEqual(invalid_json.returncode, 2)
            self.assertFalse(json.loads(invalid_json.stdout)["ok"])
            self.assertLessEqual(len(invalid_json.stderr.splitlines()), 3)

    def test_cli_inspect_issue_resolves_positional_file_stdin_and_live_id(self) -> None:
        script = ROOT / "skills" / "issue-brief" / "scripts" / "verify_issue_format.py"
        valid_md = ISSUE_BRIEF.render_dual_zone_issue(
            tldr="Issue facts can be inspected without argument roadblocks.",
            items=[{"what": "Verify issue file compatibility", "why": "Keep read-only collection deterministic"}],
            cursor="inspect-positional-cli-test",
            ai_context_md="- `source`: `test`",
        )
        issue = {"identifier": "TIA-144", "title": "CLI compatibility", "description": valid_md}
        issue_json = json.dumps(issue)

        def run(*args: str, input_text: str | None = None):
            return subprocess.run(
                [sys.executable, str(script), *args],
                input=input_text,
                capture_output=True,
                text=True,
                check=False,
            )

        with tempfile.TemporaryDirectory() as tmp:
            issue_path = Path(tmp) / "issue.json"
            issue_path.write_text(issue_json, encoding="utf-8")

            for args, input_text in (
                (("inspect-issue", str(issue_path), "--json"), None),
                (("inspect-issue", "--file", str(issue_path), "--json"), None),
                (("inspect-issue", "-", "--json"), issue_json),
                (("inspect-issue", "--json"), issue_json),
            ):
                proc = run(*args, input_text=input_text)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["identifier"], "TIA-144")
                self.assertEqual(proc.stderr, "")

            invocation_log = Path(tmp) / "multica-args.json"
            mock_multica = Path(tmp) / "mock-multica"
            mock_multica.write_text(
                "#!/usr/bin/env python3\n"
                "import json, pathlib, sys\n"
                f"pathlib.Path({str(invocation_log)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
                f"print({issue_json!r})\n",
                encoding="utf-8",
            )
            mock_multica.chmod(0o755)
            live = run("inspect-issue", "TIA-144", "--multica-bin", str(mock_multica), "--summary")
            self.assertEqual(live.returncode, 0, live.stderr)
            self.assertEqual(json.loads(live.stdout)["identifier"], "TIA-144")
            self.assertEqual(json.loads(invocation_log.read_text(encoding="utf-8")), ["issue", "get", "TIA-144", "--output", "json"])

            invocation_log.unlink()
            missing_path = Path(tmp) / "nonexistent" / "missing.json"
            missing = run("inspect-issue", str(missing_path), "--multica-bin", str(mock_multica), "--json")
            self.assertEqual(missing.returncode, 2)
            self.assertFalse(json.loads(missing.stdout)["ok"])
            self.assertFalse(invocation_log.exists())
            self.assertLessEqual(len(missing.stderr.splitlines()), 3)
            self.assertIn("skills/issue-brief/references/dual-zone-spec.md", missing.stderr)

            invalid_path = Path(tmp) / "invalid.json"
            invalid_path.write_text("not-json", encoding="utf-8")
            invalid = run("inspect-issue", str(invalid_path), "--multica-bin", str(mock_multica), "--json")
            self.assertEqual(invalid.returncode, 2)
            self.assertFalse(json.loads(invalid.stdout)["ok"])
            self.assertFalse(invocation_log.exists())
            self.assertLessEqual(len(invalid.stderr.splitlines()), 3)
            self.assertIn("skills/issue-brief/references/dual-zone-spec.md", invalid.stderr)

    def test_multica_skills_autopilot_renders_dual_zone_and_supports_update_issue_id(self) -> None:
        raw_skill_retro = {
            "ok": True,
            "schema": "skill-retro-diagnostic/v1",
            "wall_clock_date": "2026-11-21",
            "window_cst": "30d",
            "source_as_of": "2026-11-21T00:30:00+08:00",
            "sample_size": 68,
            "coverage_status": "healthy",
            "summary": {
                "trigger_miss_skills": 0,
                "directional_drifts": 1,
                "unwired_drawers_count": 1,
                "rigid_roadblock_scripts_count": 1,
                "slow_flywheel_ready": True,
                "observation_pool_count": 0,
            },
            "proposals": [
                {
                    "id": "skill-retro-l2-roadblock-team-lead-goal-queue-py",
                    "skill": "team-lead",
                    "layer": "L2",
                    "category": "rigid_roadblock",
                    "priority": "P1",
                    "title": "[Skill Retro L2] 柔化 `team-lead/goal-queue.py` 参数路障（`exit=2` 触发 4 次）",
                    "plain_reason": "`team-lead` 的脚本 `goal-queue.py` 发生 4 次参数报错，需补兼容参数与自解释提示",
                    "action": "Add compatible CLI flag aliases to `skills/team-lead/scripts/goal-queue.py`.",
                    "scope_triage": {"emit_proposal": True},
                }
            ],
            "observation_pool": [],
        }
        snap = AUTOPILOT.collect_skill_retro_snapshot(skill_retro_fn=lambda **_kw: raw_skill_retro)
        report = ISSUE_BRIEF.verify_dual_zone_issue(snap["markdown_brief"])
        self.assertTrue(report["ok"], report)
        self.assertLessEqual(report["human_zone_lines"], 15)

        calls: list[list[str]] = []

        def fake_runner(args: list[str], *, stdin_text: str | None = None, **_kw):
            calls.append(args)
            self.assertIsNotNone(stdin_text)
            self.assertTrue(ISSUE_BRIEF.verify_dual_zone_issue(stdin_text or "")["ok"])
            return subprocess.CompletedProcess(args, 0, json.dumps({"id": "tia-1-id", "identifier": "TIA-1"}), "")

        res = AUTOPILOT.file_actionable_issue(
            snap,
            update_issue_id="TIA-1",
            runner=fake_runner,
        )
        self.assertEqual(res["action"], "updated_existing")
        self.assertEqual(calls[0][:3], ["issue", "update", "TIA-1"])

    def test_digest_vault_dual_zone_digest_issue_passes_verifier(self) -> None:
        topics = [
            {
                "topic_key": "bama-agent-cli-story-verification",
                "title": "BAMA 如何把页面清单转为免 GUI 可验收用户故事？",
                "question": "BAMA 如何把页面清单转为免 GUI 可验收用户故事？",
                "source_id": "bama",
                "source_uri": "https://example.test/bama",
                "why_now": "自动化工作流与多角色验收门禁需要确定性故事切片",
                "track": "workflow",
            },
            {
                "topic_key": "swift-concurrency-isolation",
                "title": "Swift 并发隔离如何消除跨线程状态竞争？",
                "question": "Swift 并发隔离如何消除跨线程状态竞争？",
                "source_id": "dimillian-skills",
                "source_uri": "https://example.test/swift",
                "why_now": "近期客户端异步任务频繁涉及隔离边界校验",
                "track": "personal",
            },
            {
                "topic_key": "spring-interrupt-velocity",
                "title": "手势中途打断时如何保持弹簧动画速度连续？",
                "question": "手势中途打断时如何保持弹簧动画速度连续？",
                "source_id": "emil-skills",
                "source_uri": "https://example.test/motion",
                "why_now": "交互卡片切换需要零顿挫跟手过渡",
                "track": "personal",
            },
        ]
        for t in topics:
            t["learning_brief"] = DIGEST._learning_brief(t)
        md = DIGEST._daily_digest_markdown("2026-11-19", topics, dual_zone=True)
        report = ISSUE_BRIEF.verify_dual_zone_issue(md)
        self.assertTrue(report["ok"], report)
        self.assertLessEqual(report["human_zone_lines"], 15)
        self.assertEqual(report["checkbox_count"], 3)
        self.assertIn("**【板块一 · Workflow 相关学习】**", md)
        self.assertIn("**【板块二 · 个人成长与领域新能力】**", md)
        self.assertIn("- [ ] 1. [bama-agent-cli-story-verification]", md)
        self.assertIn("- [ ] 2. [swift-concurrency-isolation]", md)
        self.assertIn("- [ ] 3. [spring-interrupt-velocity]", md)
        self.assertIn("<!-- KD-DAILY-START:2026-11-19 -->", md)
        self.assertIn("<!-- KD-DAILY-END:2026-11-19 -->", md)
        self.assertEqual(
            DIGEST._daily_description_keys(md),
            {"bama-agent-cli-story-verification", "swift-concurrency-isolation", "spring-interrupt-velocity"},
        )

    def test_daily_brief_dual_zone_flag_and_verifier(self) -> None:
        sample_issues = [
            {
                "id": "TIA-10",
                "identifier": "TIA-10",
                "title": "确认新版色板方案",
                "url": "https://linear.app/tianpeili/issue/TIA-10",
                "description": "",
                "state": {"name": "Todo", "type": "unstarted"},
                "priority": 1,
                "project": {"name": "AIDash"},
                "team": {"id": "tia", "key": "TIA", "name": "Personal"},
                "parent": None,
                "labels": {"nodes": [{"name": "Needs Decision"}]},
            }
        ]
        plan_a_md, todos = DAILY_BRIEF.render_brief(date(2026, 11, 19), sample_issues, [], [], [])
        self.assertEqual(DAILY_BRIEF.validate_markdown(plan_a_md), [])

        dual_md = DAILY_BRIEF.render_dual_zone_brief(
            date(2026, 11, 19),
            plan_a_md,
            todos,
            rollup_counts={"linear": 0, "commits": 2, "prs": 1, "events": 0},
        )
        report = ISSUE_BRIEF.verify_dual_zone_issue(dual_md)
        self.assertTrue(report["ok"], report)
        self.assertLessEqual(report["human_zone_lines"], 15)
        self.assertIn("<!-- GTT-LINEAR-DEDUP:daily-brief-2026-11-19 -->", dual_md)

        with tempfile.TemporaryDirectory() as tmp:
            md_file = Path(tmp) / "dual-brief.md"
            md_file.write_text(dual_md, encoding="utf-8")
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = DAILY_BRIEF.main(["--dual-zone", "--verify-markdown", str(md_file)])
            self.assertEqual(rc, 0)
            self.assertIn("Markdown verification passed", out.getvalue())

    def test_verify_allows_static_skill_script_paths_and_apple_m_series_chips(self) -> None:
        md = ISSUE_BRIEF.render_dual_zone_issue(
            tldr="在 MacBook Pro M3 Max 与 Mac mini M4 环境下收敛 `skills/team-lead/scripts/goal-supervisor.py` 静态路径引用。",
            items=[
                {
                    "what": "对齐 `skills/linear-board/scripts/daily-brief.py` 与 M1 Max / M2 Ultra 硬件兼容说明",
                    "why": "允许静态脚本路径引用与 Apple M1..M4 芯片名，同时继续拦截带参长命令与裸阶段代号",
                }
            ],
            cursor="static-script-and-apple-m-2026-12-04",
            ai_context_md="- `verified`: `true`",
        )
        report = ISSUE_BRIEF.verify_dual_zone_issue(md)
        self.assertTrue(report["ok"], report)

        # Bare stage code M2 and real CLI invocation with flags must still be rejected
        bad_md = md.replace("Mac mini M4", "M2 阶段与 S10").replace(
            "`skills/linear-board/scripts/daily-brief.py`",
            "python3 skills/linear-board/scripts/daily-brief.py --dry-run",
        )
        bad_report = ISSUE_BRIEF.verify_dual_zone_issue(bad_md)
        self.assertFalse(bad_report["ok"])
        codes = {v["code"] for v in bad_report["violations"]}
        self.assertIn("human-zone-internal-code", codes)
        self.assertIn("human-zone-cli-command", codes)
        internal_tokens = {tok for v in bad_report["violations"] if v["code"] == "human-zone-internal-code" for tok in v.get("tokens", [])}
        self.assertIn("M2", internal_tokens)
        self.assertIn("S10", internal_tokens)
        self.assertNotIn("M3", internal_tokens)

        # Autopilot sanitizer keeps script basename in backticks instead of ghost words
        cleaned = AUTOPILOT._sanitize_human_zone_label(
            "运行 `python3 skills/team-lead/scripts/goal-supervisor.py --bad` 触发报错"
        )
        self.assertIn("`goal-supervisor.py`", cleaned)
        self.assertNotIn("该高频探针模式", cleaned)
        self.assertNotIn("脚本入口", cleaned)


if __name__ == "__main__":
    unittest.main()
