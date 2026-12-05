"""Regression tests for Wave 29 T3: CJK bigram tokenizer, hygiene gates, /team-lead M1 prompts, and weekly_declutter."""
from __future__ import annotations

from datetime import date
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL_CONTRACT_SCRIPTS = ROOT / "skills" / "skill-contract" / "scripts"
SKILL_RETRO_SCRIPTS = ROOT / "skills" / "skill-retro" / "scripts"
AGENT_RETRO_SCRIPT = ROOT / "skills" / "agent-retro" / "scripts" / "agent_retro.py"
LOOP_RUNNER_SCRIPT = ROOT / "skills" / "team-lead" / "scripts" / "multica_loop_runner.py"
DAILY_BRIEF_SCRIPTS = ROOT / "skills" / "linear-board" / "scripts"

for _p in (SKILL_CONTRACT_SCRIPTS, SKILL_RETRO_SCRIPTS, DAILY_BRIEF_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from contract_core import core_cli, core_common, core_facts, core_hygiene, core_routing  # noqa: E402
from daily_brief_core import proactive_distillation  # noqa: E402
from retro_core import cli as retro_cli, harvester_sources, instinct_pool, weekly_declutter  # noqa: E402
import skill_retro  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


agent_retro = _load_module("wave29_agent_retro_mod", AGENT_RETRO_SCRIPT)
loop_runner = _load_module("wave29_loop_runner_mod", LOOP_RUNNER_SCRIPT)


class Wave29SkillContractAndDeclutterTests(unittest.TestCase):
    def test_cjk_bigram_tokenizer_and_colloquial_chinese_fallback_trigger(self) -> None:
        tokens_portfolio = core_routing._meaningful_tokens("帮我看看持仓怎么调仓")
        self.assertIn("持仓", tokens_portfolio)
        self.assertIn("调仓", tokens_portfolio)
        self.assertNotIn("帮我看看持仓怎么调仓", tokens_portfolio)

        tokens_retro = core_routing._meaningful_tokens("看一下昨天的agent retro和skill retro都做了什么")
        for expected in ("昨天", "agent", "retro"):
            self.assertIn(expected, tokens_retro)

        tokens_nas = core_routing._meaningful_tokens("查看当前NAS配置和智能家居优化方案")
        for expected in ("nas", "配置", "智能", "家居", "智能家居", "优化", "方案"):
            self.assertIn(expected, tokens_nas)

        tokens_acronyms = core_routing._meaningful_tokens("Check UI QA PR CI DB AI M1 M2 M3 testing")
        for acronym in ("ui", "qa", "pr", "ci", "db", "ai", "m1", "m2", "m3", "test"):
            self.assertIn(acronym, tokens_acronyms)

        # Positive Chinese fallback triggers
        self.assertTrue(
            core_routing._fallback_trigger(
                "Diagnose personal investment portfolios and generate rebalancing plans (持仓体检、资产配置调仓、定投、止盈赎回费率窗口). Not for ledgerless screening.",
                "帮我看看持仓怎么调仓",
            )
        )
        self.assertTrue(
            core_routing._fallback_trigger(
                "3-stage Skill Progressive Self-Evolution (技能复盘、查看昨天/近期 skill retro 做了什么、Skill 自演进与正向讨论沉淀). Not for crash telemetry.",
                "看一下昨天的agent retro和skill retro都做了什么",
            )
        )
        self.assertTrue(
            core_routing._fallback_trigger(
                "Sanitized operational reference for NAS (NAS 配置检查与扩容优化、夸克/Alist 增量媒体同步、智能家居拓扑与优化方案). Not private.",
                "查看当前NAS配置和智能家居优化方案",
            )
        )
        # Counter-case: unrelated Chinese query does not trigger
        self.assertFalse(
            core_routing._fallback_trigger(
                "Diagnose personal investment portfolios and generate rebalancing plans (持仓体检、资产配置调仓). Not for Xcode builds.",
                "帮我跑一下模拟器截图对比",
            )
        )

    def test_description_eval_supports_all_and_preserves_single_skill_compatibility(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave29-desc-eval-") as raw:
            repo = Path(raw)
            sk_a = repo / "skills" / "alpha"
            sk_b = repo / "skills" / "beta-exempt"
            for pkg in (sk_a, sk_b):
                (pkg / ".claude-plugin").mkdir(parents=True)
                (pkg / "references").mkdir(parents=True)
                (pkg / ".claude-plugin" / "plugin.json").write_text(
                    json.dumps({"name": pkg.name, "description": "持仓体检与资产配置调仓工具", "version": "1.0.0"}),
                    encoding="utf-8",
                )
            (sk_a / "SKILL.md").write_text(
                '---\nname: alpha\ndescription: "Diagnose portfolios (持仓体检、资产配置调仓). Not for Xcode."\n---\n'
                "# Alpha\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (sk_a / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [],
                        "trigger_evals": [
                            {"query": "帮我看看持仓怎么调仓", "should_trigger": True},
                            {"query": "run xcodebuild simulator test", "should_trigger": False},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (sk_b / "SKILL.md").write_text(
                '---\nname: beta-exempt\ndescription: "Explicit user interview skill."\ndisable-model-invocation: true\n---\n'
                "# Beta\nExplicit protocol body.\n",
                encoding="utf-8",
            )

            # 1) Single-skill backward-compatible payload
            single_proc = subprocess.run(
                [
                    sys.executable,
                    str(SKILL_CONTRACT_SCRIPTS / "skill_contract.py"),
                    "description-eval",
                    "--repo",
                    str(repo),
                    "--skill",
                    "alpha",
                    "--strict",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(single_proc.returncode, 0, single_proc.stderr)
            single_doc = json.loads(single_proc.stdout)
            self.assertTrue(single_doc["ok"])
            self.assertEqual(single_doc["skill"], "alpha")
            self.assertEqual(single_doc["total"], 2)
            self.assertEqual(single_doc["passed"], 2)

            # 2) Aggregate --all payload
            all_proc = subprocess.run(
                [
                    sys.executable,
                    str(SKILL_CONTRACT_SCRIPTS / "skill_contract.py"),
                    "description-eval",
                    "--repo",
                    str(repo),
                    "--all",
                    "--strict",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(all_proc.returncode, 0, all_proc.stderr)
            all_doc = json.loads(all_proc.stdout)
            self.assertTrue(all_doc["ok"])
            self.assertEqual(all_doc["skills"], 2)
            self.assertEqual(all_doc["total"], 2)
            self.assertEqual(all_doc["passed"], 2)
            self.assertEqual(all_doc["failures"], [])

    def test_duplicate_frontmatter_missing_trigger_evals_and_two_hop_stub_gates(self) -> None:
        for code in ("duplicate-frontmatter", "missing-trigger-evals", "two-hop-skill-stub"):
            self.assertIn(code, core_common.VALVE_FINDING_GUIDANCE)

        valves_md = (ROOT / "skills" / "skill-contract" / "references" / "valves-and-metabolism.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(valves_md.splitlines()), 160)
        for code in ("duplicate-frontmatter", "missing-trigger-evals", "two-hop-skill-stub"):
            self.assertIn(code, valves_md)

        with tempfile.TemporaryDirectory(prefix="wave29-gates-") as raw:
            root = Path(raw)
            pkg = root / "skills" / "sample-gate"
            (pkg / ".claude-plugin").mkdir(parents=True)
            (pkg / "references").mkdir(parents=True)
            (pkg / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "sample-gate", "description": "Sample gate skill.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            # 1) Duplicate frontmatter + 2-hop stub + missing trigger_evals
            (pkg / "SKILL.md").write_text(
                '---\nname: sample-gate\ndescription: "Sample gate skill."\n---\n'
                '---\nname: sample-gate\ndescription: "Duplicate frontmatter block."\n---\n\n'
                '# Sample\nCall the Skill tool with "grilling" to run.\n'
                "See [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (pkg / "references" / "eval-cases.json").write_text(
                json.dumps({"schema": "skill-eval-cases/v1", "version": 1, "active_cases": [], "trigger_evals": []}),
                encoding="utf-8",
            )
            findings = core_facts.audit_package(pkg, repo_bound=False)
            codes = {f["code"] for f in findings}
            self.assertIn("duplicate-frontmatter", codes)
            self.assertIn("two-hop-skill-stub", codes)
            self.assertIn("missing-trigger-evals", codes)

            # 2) Counter-case: single frontmatter, fenced --- example, >=15 non-empty lines, and valid trigger_evals
            body_lines = [f"- Step {i}: deterministic verification protocol line." for i in range(1, 17)]
            (pkg / "SKILL.md").write_text(
                '---\nname: sample-gate\ndescription: "Sample gate skill."\n---\n\n'
                "# Sample\n\n"
                "```markdown\n---\nname: example-inside-fence\ndescription: allowed\n---\n```\n\n"
                + "\n".join(body_lines)
                + "\nSee [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (pkg / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [],
                        "trigger_evals": [
                            {"query": "run sample gate skill verification", "should_trigger": True},
                            {"query": "rebalance ETF holdings", "should_trigger": False},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            clean_findings = core_facts.audit_package(pkg, repo_bound=False)
            self.assertEqual(clean_findings, [])

    def test_m1_dispatch_prompts_prefix_team_lead_and_retire_legacy_names(self) -> None:
        self.assertIn("grill-me", harvester_sources.CONVERGENCE_SIGNAL_RE.pattern)
        self.assertNotIn("grilling", harvester_sources.CONVERGENCE_SIGNAL_RE.pattern)
        self.assertIn("grill-me", harvester_sources.SKILL_MENTION_RE.pattern)
        self.assertNotIn("grilling", harvester_sources.SKILL_MENTION_RE.pattern)

        domain_hint_names = [name for name, _ in skill_retro._DOMAIN_HINTS]
        self.assertIn("codebase-design", domain_hint_names)
        self.assertNotIn("layered-data-warehouse", domain_hint_names)

        with tempfile.TemporaryDirectory(prefix="wave29-m1-prompts-") as raw:
            root = Path(raw)
            plan = skill_retro.build_m2_dispatch_plan(
                [{"skill": "skill-contract", "mode": "partial", "aspects": ["l0", "l2"]}],
                handoff_root=root / "handoff",
                dev_root=root / "dev",
            )
            dispatch_entry = plan["parallel_m1_dispatches"][0]
            self.assertTrue(dispatch_entry["m1_boot_prompt"].startswith("/team-lead Load /team-lead and /skill-retro."))
            self.assertIn("Execute the M1-TL brief at", dispatch_entry["m1_boot_prompt"])

            spec_txt, brief_txt, _ = agent_retro._brief_text(
                "team-lead",
                {"metric": "R3_m1_inline_overwork", "count": 2},
                root / "handoff" / "agent-retro-team-lead",
            )
            self.assertIn("/team-lead Load /team-lead and /agent-retro. Execute the M1-TL brief at", spec_txt)
            self.assertIn("/team-lead Load /team-lead and /agent-retro. Execute the M1-TL brief at", brief_txt)

    def test_weekly_declutter_auto_apply_deadwood_archive_60d_zombie_and_autonomy_gate(self) -> None:
        self.assertLessEqual(
            len((SKILL_RETRO_SCRIPTS / "retro_core" / "weekly_declutter.py").read_text(encoding="utf-8").splitlines()),
            450,
        )
        self.assertIn("weekly-declutter", retro_cli.COMMANDS)

        spec = loop_runner.resolve_loop_spec("weekly-skill-declutter")
        self.assertEqual(spec.loop_id, "weekly-skill-declutter")
        self.assertEqual(spec.cron, "0 5 * * 0")
        self.assertEqual(spec.delivery_mode, "auto_fix_and_digest_only")
        self.assertEqual(loop_runner.resolve_loop_spec("weekly-declutter").loop_id, "weekly-skill-declutter")

        with tempfile.TemporaryDirectory(prefix="wave29-declutter-") as raw:
            root = Path(raw)
            skills_root = root / "skills"
            pool_path = root / "state" / "candidate-instincts.jsonl"
            archive_path = root / "state" / "archived-deadwood.jsonl"

            # Skill 1: active skill with drawer & eval-cases.json (target for silent Tier-2 auto-apply)
            sk_active = skills_root / "active-skill"
            (sk_active / ".claude-plugin").mkdir(parents=True)
            (sk_active / "references").mkdir(parents=True)
            (sk_active / "scripts").mkdir(parents=True)
            (sk_active / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "active-skill", "description": "Active skill.", "version": "1.0.0"}),
                encoding="utf-8",
            )
            (sk_active / "SKILL.md").write_text(
                '---\nname: active-skill\ndescription: "Active skill."\n---\n\n'
                "# Active Skill\nSee [guide.md](references/guide.md) and [eval-cases.json](references/eval-cases.json).\n",
                encoding="utf-8",
            )
            (sk_active / "references" / "guide.md").write_text("# Guide\n\n- Keep existing rule.\n", encoding="utf-8")
            (sk_active / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v1",
                        "version": 1,
                        "active_cases": [],
                        "trigger_evals": [
                            {"query": "run active skill", "should_trigger": True},
                            {"query": "unrelated query", "should_trigger": False},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (sk_active / "scripts" / "tool.py").write_text("print('ok')\n", encoding="utf-8")

            # Skill 2: explicit user skill with disable-model-invocation: true (protected from zombie detector)
            sk_explicit = skills_root / "grill-me"
            (sk_explicit / "SKILL.md").parent.mkdir(parents=True)
            (sk_explicit / "SKILL.md").write_text(
                '---\nname: grill-me\ndescription: "Explicit skill."\ndisable-model-invocation: true\n---\n# Grill Me\n',
                encoding="utf-8",
            )

            # Skill 3: true 60d zero-script, zero-backstage, <=1 load zombie candidate
            sk_zombie = skills_root / "stale-wrapper"
            (sk_zombie / "SKILL.md").parent.mkdir(parents=True)
            (sk_zombie / "SKILL.md").write_text(
                '---\nname: stale-wrapper\ndescription: "Stale wrapper."\n---\n# Stale Wrapper\n',
                encoding="utf-8",
            )

            # Seed pool with 1 Tier-2 intra-skill candidate and 1 Tier-3 new-skill candidate
            instinct_pool.upsert_candidates(
                [
                    {
                        "id": "inst-intra-1",
                        "polarity": "positive_co_creation",
                        "domain_hint": "active-skill",
                        "rule_summary": "Prefer incremental watermark checks before full directory scans.",
                        "evidence_refs": ["s1", "s2"],
                        "recurrence_count": 2,
                        "high_confidence_explicit_ruling": True,
                        "sink_verdict": {
                            "tier": "tier_2_existing_skill_drawer",
                            "target_path": "skills/active-skill/references/guide.md",
                            "confidence": 0.91,
                        },
                        "target_hint": "skills/active-skill/references/guide.md",
                    },
                    {
                        "id": "inst-new-skill-1",
                        "polarity": "positive_co_creation",
                        "domain_hint": "general",
                        "rule_summary": "Propose brand-new standalone skill for multi-cloud hardware synthesis.",
                        "evidence_refs": ["s3", "s4"],
                        "recurrence_count": 3,
                        "high_confidence_explicit_ruling": True,
                        "sink_verdict": {
                            "tier": "tier_3_new_skill",
                            "target_path": "skills/cloud-synth/SKILL.md",
                            "confidence": 0.89,
                        },
                        "target_hint": "skills/cloud-synth/SKILL.md",
                    },
                ],
                pool_path=pool_path,
                now="2026-12-05T00:00:00Z",
            )

            rules_payload = {
                "rules": [
                    {
                        "rule_id": "dead-rule-30d",
                        "skill": "active-skill",
                        "t0": "2026-10-01T00:00:00Z",
                        "recurrence_rate_before": 0.2,
                        "recurrence_rate_after": 0.0,
                        "pass_rate_before": 0.8,
                        "pass_rate_after": 1.0,
                        "hit_count_30d": 0,
                        "base_model_blind_pass": True,
                        "is_prose_prior": True,
                    }
                ]
            }

            report = weekly_declutter.run_weekly_declutter(
                pool_path=pool_path,
                archive_path=archive_path,
                watermark_json=rules_payload,
                skills_root=skills_root,
                repo_root=root,
                loads_60d_by_skill={"active-skill": 15, "grill-me": 0, "stale-wrapper": 1},
                apply=True,
                dry_run=False,
                now="2026-12-05T05:00:00Z",
            )
            self.assertTrue(report["ok"])
            self.assertEqual(report["intra_skill_auto_apply"]["auto_applied_ids"], ["inst-intra-1"])
            self.assertEqual(report["intra_skill_auto_apply"]["held_for_owner_ids"], ["inst-new-skill-1"])
            self.assertIn("inst-intra-1", (sk_active / "references" / "guide.md").read_text(encoding="utf-8"))

            self.assertEqual(report["deadwood_archive"]["archived_rule_ids"], ["dead-rule-30d"])
            self.assertTrue(archive_path.is_file())
            self.assertEqual(archive_path.stat().st_mode & 0o777, 0o600)

            zombies = [z["skill"] for z in report["whole_skill_zombie_scan"]["zombie_candidates"]]
            protected = {p["skill"]: p["protected_reasons"] for p in report["whole_skill_zombie_scan"]["protected_skills"]}
            self.assertEqual(zombies, ["stale-wrapper"])
            self.assertIn("grill-me", protected)
            self.assertIn("disable_model_invocation", protected["grill-me"])
            self.assertIn("active-skill", protected)
            self.assertIn("has_executable_scripts", protected["active-skill"])

            # Verify Daily Brief filter only surfaces whole-skill cards (inst-new-skill-1 + inst-zombie-stale-wrapper)
            cards, ready_total = proactive_distillation.load_proactive_distillation_cards(
                pool_path,
                reference_now=date(2026, 12, 5),
            )
            self.assertEqual(ready_total, 2)
            self.assertEqual({c["id"] for c in cards}, {"inst-new-skill-1", "inst-zombie-stale-wrapper"})


if __name__ == "__main__":
    unittest.main()
