"""Wave 32 regression tests for A1 (imperative rule distillation), B (specification style gates), and C (hard-asset sink guard)."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL_CONTRACT_SCRIPTS = ROOT / "skills" / "skill-contract" / "scripts"
SKILL_RETRO_SCRIPTS = ROOT / "skills" / "skill-retro" / "scripts"

for _path in (SKILL_CONTRACT_SCRIPTS, SKILL_RETRO_SCRIPTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from contract_core import core_sink_guard  # noqa: E402
from retro_core import harvester_sources, instinct_pool, positive_harvester, rule_distiller  # noqa: E402
from skill_retro_core import brief_emitter  # noqa: E402
import skillopt_mine  # noqa: E402


class Wave32ImperativeRuleDistillationTests(unittest.TestCase):
    def test_a1_raw_evidence_separation_and_offline_distillation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wave32-a1-harvest-") as raw:
            root = Path(raw)
            pi_dir = root / "pi-sessions"
            handoff_root = root / "handoff"
            pool_path = root / "state" / "candidate-instincts.jsonl"
            wm_path = root / "state" / "watermark.json"
            pi_dir.mkdir(parents=True)
            handoff_root.mkdir(parents=True)

            # 1) Pi session with ruling prefix + backticked CLI command
            pi_lines = [{"type": "session", "id": "pi32a", "cwd": "~/Development/user-skills"}]
            for idx in range(5):
                pi_lines.append(
                    {
                        "type": "message",
                        "message": {"role": "user", "content": [{"type": "text", "text": f"Discuss skill-retro step {idx}"}]},
                    }
                )
            pi_lines.append(
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "拍板：以后都按增量 watermark 扫描并运行 `python3 skills/skill-retro/scripts/skill_retro.py probe --fast`。",
                            }
                        ],
                    },
                }
            )
            (pi_dir / "2026-12-06_pi32a.jsonl").write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in pi_lines) + "\n",
                encoding="utf-8",
            )

            # 2) Tier-A handoff with Hard Guardrail prefix
            goal = handoff_root / "us-wave32-demo"
            goal.mkdir()
            (goal / "spec.md").write_text(
                "# Demo Spec\n- Hard Guardrail: Run `skill_contract.py audit --strict` before writing `references/guide.md`.\n",
                encoding="utf-8",
            )
            (goal / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")

            report = positive_harvester.harvest_positive_discussions(
                handoff_root=handoff_root,
                sessions_dir=pi_dir,
                copilot_dir=root / "missing-copilot",
                aidata_dir=root / "missing-aidata",
                pool_path=pool_path,
                watermark_file=wm_path,
                now="2026-12-06T12:00:00Z",
            )
            self.assertTrue(report["ok"])
            self.assertEqual(pool_path.stat().st_mode & 0o777, 0o600)
            stored = instinct_pool.read_raw_instincts(pool_path)
            self.assertEqual(len(stored), 2)

            by_ref = {rec["evidence_refs"][0]: rec for rec in stored}
            pi_rec = next(rec for ref, rec in by_ref.items() if ref.startswith("pi:"))
            ho_rec = next(rec for ref, rec in by_ref.items() if ref.startswith("handoff:"))

            # Raw evidence stays in local 0600 JSONL; rule_summary strips conversational ruling prefixes while keeping CLI tokens
            self.assertIn("拍板", pi_rec["raw_evidence"])
            self.assertFalse(pi_rec["rule_summary"].startswith(("拍板", "以后都按", "- **inst-")))
            self.assertIn("`python3 skills/skill-retro/scripts/skill_retro.py probe --fast`", pi_rec["rule_summary"])

            self.assertIn("Hard Guardrail", ho_rec["raw_evidence"])
            self.assertFalse(ho_rec["rule_summary"].startswith("Hard Guardrail"))
            self.assertIn("`skill_contract.py audit --strict`", ho_rec["rule_summary"])
            self.assertIn("`references/guide.md`", ho_rec["rule_summary"])

    def test_a1_distill_imperative_rule_jev_rewrite_and_fallback_and_clean_sink_bullet(self) -> None:
        raw = (
            "- **inst-deadbeef1234**: 拍板：以后都按增量扫描；"
            "在 `skill-retro` 采集时执行 `python3 skills/skill-retro/scripts/skill_retro.py harvest-positive --dry-run` 并将角色路由到 `current_user`。"
        )
        # Offline deterministic mode strips machine ID and ruling prefix while keeping backticked tokens
        offline = instinct_pool.distill_imperative_rule(raw, use_jev=False)
        self.assertNotIn("inst-deadbeef1234", offline)
        self.assertFalse(offline.startswith(("拍板", "以后都按", "- **")))
        self.assertIn("`python3 skills/skill-retro/scripts/skill_retro.py harvest-positive --dry-run`", offline)
        self.assertIn("`current_user`", offline)

        # Jev mock rewrite accepted when all backticked technical assets are preserved
        mock_valid = {
            "answers": {
                "imperative_rule": (
                    "When running `skill-retro` collection, execute "
                    "`python3 skills/skill-retro/scripts/skill_retro.py harvest-positive --dry-run` "
                    "and route to `current_user`."
                )
            }
        }
        rewritten = instinct_pool.distill_imperative_rule(raw, use_jev=True, mock_jev_response=mock_valid)
        self.assertTrue(rewritten.startswith("When running `skill-retro` collection"))
        self.assertIn("`python3 skills/skill-retro/scripts/skill_retro.py harvest-positive --dry-run`", rewritten)
        self.assertIn("`current_user`", rewritten)

        # Counter-case: if Jev rewrite drops a required backticked command, safely fall back to deterministic rule
        mock_lossy = {"answers": {"imperative_rule": "Run incremental collection and route to `current_user`."}}
        fallback = instinct_pool.distill_imperative_rule(raw, use_jev=True, mock_jev_response=mock_lossy)
        self.assertEqual(fallback, offline)

        # Clean sink-rule command emits `- <imperative_rule>` with NO `- **inst-...**:` prefix, keeping ID in receipt
        with tempfile.TemporaryDirectory(prefix="wave32-a1-sink-") as tmp:
            pool_path = Path(tmp) / "candidate-instincts.jsonl"
            up = instinct_pool.upsert_candidates(
                [
                    {
                        "polarity": "positive_co_creation",
                        "domain_hint": "skill-retro",
                        "raw_evidence": raw,
                        "rule_summary": raw,
                        "evidence_refs": ["copilot:s1(turns=6)", "pi:s2(turns=7)"],
                        "high_confidence_explicit_ruling": True,
                        "target_hint": "skills/skill-retro/references/progressive-evolution-playbook.md",
                    }
                ],
                pool_path=pool_path,
                now="2026-12-06T12:00:00Z",
            )
            inst_id = up["records"][0]["id"]
            captured: list[list[str]] = []
            approved = instinct_pool.transition_instinct(
                inst_id,
                action="approve",
                now="2026-12-06T12:05:00Z",
                pool_path=pool_path,
                use_jev=True,
                mock_jev_response=mock_valid,
                sink_cli_runner=lambda cmd: (captured.append(cmd) or {"ok": True, "returncode": 0}),
            )
            self.assertEqual(len(captured), 1)
            cmd = captured[0]
            val_idx = cmd.index("--value") + 1
            bullet = cmd[val_idx]
            self.assertTrue(bullet.startswith("- "))
            self.assertNotIn(inst_id, bullet)
            self.assertNotIn("**inst-", bullet)
            self.assertIn("`python3 skills/skill-retro/scripts/skill_retro.py harvest-positive --dry-run`", bullet)
            self.assertEqual(approved["sink_result"]["instinct_id"], inst_id)
            self.assertEqual(approved["record"]["sink_receipt"]["instinct_id"], inst_id)

    def test_a1_rejects_fragment_headers_and_noun_phrases_but_accepts_imperatives(self) -> None:
        invalid = (
            "Axis 2: Code Quality & Redlines",
            "Axis 1: Scope & Spec",
            "& CI gate",
            "| Metric | Threshold |",
            "## Review Checklist",
            "Phase 1: Discovery",
            "Cross-device telemetry snapshot",
        )
        valid = (
            "Run `skill_contract.py audit --strict` before committing changes.",
            "When aggregating devices -> preserve one record per `device_id`.",
            "多设备遥测聚合时，按 `device_id` 去重并生成快照。",
            "当审查完成 -> 执行 `scripts/verify` 并检查结果。",
        )
        for text in invalid:
            with self.subTest(invalid=text):
                self.assertFalse(rule_distiller.is_valid_imperative_rule(text))
                self.assertEqual(instinct_pool.distill_imperative_rule(text, use_jev=False), "")
        for text in valid:
            with self.subTest(valid=text):
                self.assertTrue(rule_distiller.is_valid_imperative_rule(text))
                self.assertTrue(instinct_pool.distill_imperative_rule(text, use_jev=False))

        raw = "After edits, run `scripts/check.py --strict`."
        invalid_jev = {"answers": {"imperative_rule": "& CI gate `scripts/check.py --strict`"}}
        self.assertEqual(instinct_pool.distill_imperative_rule(raw, use_jev=True, mock_jev_response=invalid_jev), raw)

        with tempfile.TemporaryDirectory(prefix="wave32-fragments-") as raw_dir:
            root = Path(raw_dir)
            handoff = root / "handoff"
            goal = handoff / "invalid-goal"
            goal.mkdir(parents=True)
            (goal / "spec.md").write_text(
                "# Demo\n- Hard Guardrail: Axis 2: Code Quality & Redlines\n",
                encoding="utf-8",
            )
            (goal / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")
            report = positive_harvester.harvest_positive_discussions(
                handoff_root=handoff,
                sessions_dir=root / "missing-pi",
                copilot_dir=root / "missing-copilot",
                aidata_dir=root / "missing-aidata",
                pool_path=root / "state" / "pool.jsonl",
                watermark_file=root / "state" / "watermark.json",
                now="2026-12-06T12:00:00Z",
            )
            self.assertEqual(report["harvested_counts"]["total"], 0)
            self.assertEqual(report["pool_upsert"]["created_count"], 0)

    def test_b_brief_emitter_prompt_and_skill_contract_imperative_style_gates(self) -> None:
        report = {
            "proposals": [{"skill": "skill-retro", "id": "p-style"}],
            "inventory_snapshot": {"skill-retro": {"script_entries": ["scripts/skill_retro.py"]}},
            "layer0_direction_and_triggers": {},
            "layer1_drawer_metabolism": {},
            "layer2_script_efficacy_and_speed": {},
            "layer3_wild_patterns_and_eval": {},
            "observation_pool": [],
        }
        with tempfile.TemporaryDirectory(prefix="wave32-b-briefs-") as tmp:
            out = brief_emitter.emit_skill_retro_briefs(report, Path(tmp), skill_filter="skill-retro")
            writer_path = Path(out["briefs"][0]["writer_brief"])
            reviewer_path = Path(out["briefs"][0]["reviewer_brief"])
            writer_md = writer_path.read_text(encoding="utf-8")
            reviewer_md = reviewer_path.read_text(encoding="utf-8")

            self.assertLessEqual(len(writer_md.encode("utf-8")), brief_emitter._EMITTED_BRIEF_MAX_BYTES)
            self.assertIn("Imperative Specification Style", writer_md)
            self.assertIn("Imperative Specification Style Gate", reviewer_md)
            self.assertIn("FAIL", reviewer_md)
            self.assertIn("Evidence-Backed Single Real Eval (No Mock Pairing)", skillopt_mine.PREFERENCES)
            for token in (
                "add 1 real eval case grounded in actual historical evidence",
                "active_cases <= 15",
                "One-In-One-Out",
                "do not fabricate synthetic mock positive/counter pairs or prose-echo tests",
                "Positive + Counter-Case Replay",
            ):
                self.assertIn(token.lower(), writer_md.lower())
            for token in (
                "Require 1 real executable eval case grounded in actual historical evidence",
                "active_cases <= 15",
                "One-In-One-Out",
                "do not fabricate synthetic mock positive/counter pairs or prose-echo tests",
                "Positive + Counter-Case Replay",
            ):
                self.assertIn(token.lower(), reviewer_md.lower())

            compact = brief_emitter._build_compact_writer_brief(
                skill="skill-retro",
                mode="full",
                aspects_csv="l0,l1,l2,l3,creative,eval",
                owned_paths=["skills/skill-retro/**"],
                emit_dir=Path(tmp),
                evidence_samples=[],
            )
            self.assertIn("Imperative Specification Style", compact)
            for token in (
                "add 1 real eval case grounded in actual historical evidence",
                "active_cases <= 15",
                "One-In-One-Out",
                "do not fabricate synthetic mock positive/counter pairs or prose-echo tests",
                "Positive + Counter-Case Replay",
            ):
                self.assertIn(token, compact)
            self.assertLessEqual(len(compact.encode("utf-8")), brief_emitter._EMITTED_BRIEF_MAX_BYTES)

        prompt_md = (ROOT / ".github" / "prompts" / "skillopt-loop.prompt.md").read_text(encoding="utf-8")
        self.assertIn("Imperative Specification Style", prompt_md)

        contract_l0 = (ROOT / "skills" / "skill-contract" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(contract_l0.splitlines()), 180)
        self.assertLess(len(contract_l0.encode("utf-8")), 12 * 1024)
        self.assertIn("hard technical assets", contract_l0)

    def test_c_core_sink_guard_locks_hard_assets_and_unlocks_prose_tightening(self) -> None:
        self.assertFalse(hasattr(core_sink_guard, "REDLINE_RE"))

        # Positive lock: dropping CLI command, flag, identifier, or relative path MUST raise
        positive_cases = [
            ("Run `herdr pane close` when finished.", "Close the pane when finished."),
            ("Run `python3 scripts/check.py --strict` before push.", "Run `python3 scripts/check.py` before push."),
            ("Pass `target_session_id` to `send_to_session`.", "Pass the session identifier to the sender."),
            ("Follow references/guide.md and scripts/check.py.", "Follow the guide and check script."),
            ("Use `--allow-replace-verified` only after review.", "Allow verified replacement only after review."),
        ]
        for before, after in positive_cases:
            with self.subTest(before=before):
                self.assertLess(core_sink_guard.preservation_score(before, after), 1.0)
                with self.assertRaisesRegex(ValueError, "preserves_existing_value"):
                    core_sink_guard.guard_preservation(before, after)

        # Counter-case unlock: tightening verbose prose / stripping emphasis prefixes while keeping all hard assets passes
        counter_cases = [
            (
                "Hard Guardrail: NEVER skip running `python3 scripts/check.py --strict` against references/guide.md after edits!",
                "After edits -> run `python3 scripts/check.py --strict` and verify references/guide.md.",
            ),
            (
                "严禁在未传 `target_session_id` 的情况下调用 `send_to_session`，因为历史上曾发生过串话。",
                "Before calling `send_to_session`, pass an explicit `target_session_id`.",
            ),
            (
                "铁律：收尾阶段执行 `herdr pane close` 清理临时窗格。",
                "On closeout -> run `herdr pane close` to close temporary panes.",
            ),
            (
                "NEVER ignore timeout budgets when running background tasks.",
                "When running background tasks -> enforce explicit timeout budgets.",
            ),
        ]
        for before, after in counter_cases:
            with self.subTest(before=before):
                self.assertEqual(core_sink_guard.preservation_score(before, after), 1.0)
                self.assertEqual(core_sink_guard.guard_preservation(before, after), 1.0)


if __name__ == "__main__":
    unittest.main()
