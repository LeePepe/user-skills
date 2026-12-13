#!/usr/bin/env python3
"""Regression tests for Goal `fix-pseudo-skill-skills`.

Covers:
1. `repo_gate_auditor.py` (`_compact_proposal` & `_maybe_compact_report`):
   - Preserves `skill == "repo-kit"`, `layer == "L2"`, `ref`, `metric_id`, and non-empty
     bounded `title` / `plain_reason` / `action` even under `minimal=True` and oversized
     multi-repo compaction, while keeping compacted JSON strictly `<= 15,000` bytes.
2. The RSI-v2 compatibility boundary:
   - Preserves observed reports without inventing pseudo-skill attribution.
   - Keeps bounded JSON rendering and blind-review classification deterministic.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RSI_PACKAGES = ROOT / "packages" / "rsi"
if str(RSI_PACKAGES) not in sys.path:
    sys.path.insert(0, str(RSI_PACKAGES))
AUDITOR_PATH = ROOT / "skills" / "repo-kit" / "scripts" / "repo_gate_auditor.py"
AGENT_RETRO_SCRIPTS = ROOT / "skills" / "agent-retro" / "scripts"
if str(AGENT_RETRO_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(AGENT_RETRO_SCRIPTS))
from rsi_evolution import legacy_cli_compat as COMPAT  # noqa: E402
from agent_retro_core import base as AGENT_BASE  # noqa: E402
from agent_retro_core import metrics as AGENT_METRICS  # noqa: E402


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


AUDITOR = _load_mod("test_fix_pseudo_auditor_mod", AUDITOR_PATH)


def _init_git_repo(repo_dir: Path, *, hooks_path: str | None = None) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / ".git").mkdir(parents=True, exist_ok=True)
    cfg_lines = ["[core]", "\trepositoryformatversion = 0"]
    if hooks_path:
        cfg_lines.append(f"\thooksPath = {hooks_path}")
    (repo_dir / ".git" / "config").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
    return repo_dir


def _write_exec(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class FixPseudoSkillSkillsTests(unittest.TestCase):
    def test_compact_proposal_minimal_and_oversized_report_stay_under_15kb_with_repo_kit_fields(self) -> None:
        raw_prop = {
            "id": "skill-retro-repo-kit-rg-001",
            "ref": "retro://skill-retro/repo-kit/rg-001",
            "metric_id": "repo-gate-rg-001",
            "rule_id": "RG-001",
            "category": "missing_verify_entrypoint",
            "priority": "P1",
            "speedup_angle": "angle_d_tiered_fast_fail",
            "affected_repos": [f"sample-repo-{i:02d}" for i in range(12)],
            "affected_repos_count": 12,
            "title": "[Repo Gate RG-001] Missing executable `scripts/verify` entrypoint " + ("x" * 160),
            "plain_reason": "跨 12 个仓库检测到 `RG-001`，可通过 `repo-kit` 模板统一收敛 " + ("y" * 160),
            "action": "Create executable `scripts/verify` supporting `[--changed|--all]` and wire hooks + CI " + ("z" * 160),
        }
        minimal_prop = AUDITOR._compact_proposal(raw_prop, minimal=True)
        self.assertEqual(minimal_prop["skill"], "repo-kit")
        self.assertEqual(minimal_prop["layer"], "L2")
        self.assertEqual(minimal_prop["ref"], "retro://skill-retro/repo-kit/rg-001")
        self.assertEqual(minimal_prop["metric_id"], "repo-gate-rg-001")
        for field in ("title", "plain_reason", "action"):
            self.assertTrue(minimal_prop[field])
            self.assertLessEqual(len(minimal_prop[field]), 140)

        with tempfile.TemporaryDirectory() as tmp:
            dev_root = Path(tmp) / "Development"
            for idx in range(45):
                repo = _init_git_repo(dev_root / f"drifted-service-repo-{idx:02d}", hooks_path=".git/hooks-local")
                if idx % 3 == 0:
                    _write_exec(repo / ".githooks" / "pre-push", "#!/usr/bin/env bash\necho push\n")
                else:
                    _write_exec(
                        repo / "scripts" / "verify",
                        "#!/usr/bin/env bash\nfor layer in $layers; do context run \"$layer\"; done\n",
                    )
                    _write_exec(
                        repo / ".githooks" / "pre-push",
                        "#!/usr/bin/env bash\nexec \"$REPO_ROOT/scripts/verify\" --all\n",
                    )

            report = AUDITOR.scan_repositories(dev_root=dev_root, flow_map=True, no_cache=True)
            serialized = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
            self.assertTrue(report.get("summary_compacted"))
            self.assertLessEqual(AUDITOR.COMPACT_JSON_BYTES, 15_000)
            self.assertLessEqual(len(serialized), 15_000)
            self.assertGreaterEqual(len(report["actionable_proposals"]), 3)
            for prop in report["actionable_proposals"]:
                self.assertEqual(prop["skill"], "repo-kit")
                self.assertEqual(prop["layer"], "L2")
                self.assertTrue(prop.get("ref"))
                self.assertTrue(prop.get("metric_id"))
                self.assertTrue(prop.get("title"))
                self.assertTrue(prop.get("plain_reason"))
                self.assertTrue(prop.get("action"))

    def test_error_heavy_and_bottleneck_oversized_reports_stay_under_15kb(self) -> None:
        raw_proposals = [
            {
                "id": f"skill-retro-repo-kit-{rid.lower()}",
                "ref": f"retro://skill-retro/repo-kit/{rid.lower()}",
                "metric_id": f"repo-gate-{rid.lower()}",
                "rule_id": rid,
                "layer": "L2",
                "category": meta["category"],
                "skill": "repo-kit",
                "priority": meta["severity"],
                "speedup_angle": meta["speedup_angle"],
                "affected_repos": [f"drifted-repo-{i:03d}" for i in range(25)],
                "affected_repos_count": 25,
                "title": f"[Repo Gate {rid}] {meta['title']} " + ("t" * 160),
                "plain_reason": f"跨 25 个仓库检测到 `{rid}` " + ("r" * 160),
                "action": "Apply `repo-kit` verification contract remediation " + ("a" * 160),
            }
            for rid, meta in AUDITOR.RULE_METADATA.items()
        ]
        oversized_payload = {
            "ok": True,
            "schema": "repo-gate-audit/v1",
            "skill": "repo-kit",
            "subcommand": "bottlenecks",
            "dev_root": "~/Development/" + ("nested-workspace/" * 20),
            "shared_ci_head": "abcdef012345",
            "repos_scanned": 160,
            "healthy_repos_count": 40,
            "drifted_repos_count": 20,
            "scan_errors_count": 100,
            "scan_errors": [
                {"repo": f"broken-repo-{i:03d}", "error": "PermissionError: " + ("E" * 240)}
                for i in range(100)
            ],
            "average_gate_health_score": 68.5,
            "total_findings": 60,
            "rule_counts": {rid: 10 for rid in AUDITOR.RULE_METADATA},
            "speedup_4_angles": {
                "angle_a_path_scoped": 20,
                "angle_b_watermark_cache": 10,
                "angle_c_parallel_dag": 15,
                "angle_d_tiered_fast_fail": 15,
            },
            "repos": [
                {
                    "repo": f"healthy-repo-with-long-name-{i:03d}",
                    "gate_health_score": 100,
                    "status": "healthy",
                    "triggered_rules": [],
                    "findings_count": 0,
                    "findings": [],
                }
                for i in range(40)
            ]
            + [
                {
                    "repo": f"drifted-repo-with-long-name-{i:03d}",
                    "gate_health_score": 35,
                    "status": "critical",
                    "triggered_rules": ["RG-002", "RG-003", "RG-004"],
                    "findings_count": 3,
                    "findings": [{"rule_id": "RG-002", "severity": "P1", "evidence": "v" * 200}],
                }
                for i in range(20)
            ]
            + [
                {
                    "repo": f"broken-repo-{i:03d}",
                    "gate_health_score": 100,
                    "status": "scan_error",
                    "triggered_rules": [],
                    "findings_count": 0,
                    "findings": [],
                }
                for i in range(100)
            ],
            "bottleneck_repos_count": 20,
            "bottleneck_repos": [
                {
                    "repo": f"drifted-repo-with-long-name-{i:03d}",
                    "gate_health_score": 35,
                    "status": "critical",
                    "triggered_rules": ["RG-002", "RG-003", "RG-004"],
                    "findings_count": 3,
                }
                for i in range(20)
            ],
            "actionable_proposals": raw_proposals,
            "reference": AUDITOR.REFERENCE_DOC,
            "flow_map": {"stages": ["stage-1", "stage-2", "stage-3"]},
        }

        compacted = AUDITOR._maybe_compact_report(oversized_payload, force=True)
        serialized = json.dumps(compacted, ensure_ascii=False, indent=2).encode("utf-8")
        self.assertLessEqual(len(serialized), 15_000)
        self.assertEqual(compacted["scan_errors_count"], 100)
        self.assertGreater(compacted.get("scan_errors_truncated", 0), 0)
        self.assertEqual(len(compacted["scan_errors"]) + compacted["scan_errors_truncated"], 100)
        self.assertEqual(len(compacted["actionable_proposals"]), 6)
        for prop in compacted["actionable_proposals"]:
            self.assertEqual(prop["skill"], "repo-kit")
            self.assertEqual(prop["layer"], "L2")
            self.assertTrue(prop["ref"])
            self.assertTrue(prop["metric_id"])
            self.assertTrue(prop["title"])
            self.assertTrue(prop["plain_reason"])
            self.assertTrue(prop["action"])

    def test_escaped_control_char_repo_names_six_rules_stay_under_15kb(self) -> None:
        escaped_repos = [("\x01" * 60) + str(i) for i in range(4)]
        synth_findings = [
            {
                "rule_id": rid,
                "repo": repo_name,
                "evidence": "\x01" * 180,
                "remediation": "\x02" * 180,
            }
            for repo_name in escaped_repos
            for rid in AUDITOR.RULE_METADATA
        ]
        repo_reports = [{"repo": r, "findings": [f for f in synth_findings if f["repo"] == r]} for r in escaped_repos]
        proposals = AUDITOR._synthesize_actionable_proposals(repo_reports)
        self.assertEqual(len(proposals), 6)
        payload = {
            "ok": True,
            "schema": "repo-gate-audit/v1",
            "skill": "repo-kit",
            "dev_root": "\x01" * 120,
            "shared_ci_head": "1234567890ab",
            "repos_scanned": 4,
            "healthy_repos_count": 0,
            "drifted_repos_count": 4,
            "scan_errors_count": 0,
            "scan_errors": [],
            "average_gate_health_score": 0.0,
            "total_findings": 24,
            "rule_counts": {rid: 4 for rid in AUDITOR.RULE_METADATA},
            "speedup_4_angles": dict.fromkeys(
                ("angle_a_path_scoped", "angle_b_watermark_cache", "angle_c_parallel_dag", "angle_d_tiered_fast_fail"),
                6,
            ),
            "repos": [
                {
                    "repo": r,
                    "gate_health_score": 0,
                    "status": "critical",
                    "triggered_rules": list(AUDITOR.RULE_METADATA),
                    "findings_count": 6,
                    "findings": [f for f in synth_findings if f["repo"] == r],
                }
                for r in escaped_repos
            ],
            "actionable_proposals": proposals,
            "reference": AUDITOR.REFERENCE_DOC,
            "flow_map": {"stages": ["1", "2", "3"]},
        }
        compacted = AUDITOR._maybe_compact_report(payload, force=True)
        serialized = json.dumps(compacted, ensure_ascii=False, indent=2).encode("utf-8")
        self.assertLessEqual(len(serialized), 15_000)
        self.assertGreaterEqual(len(compacted["actionable_proposals"]), 1)
        for prop in compacted["actionable_proposals"]:
            self.assertEqual(prop["skill"], "repo-kit")
            self.assertEqual(prop["layer"], "L2")
            self.assertTrue(prop["ref"])
            self.assertTrue(prop["metric_id"])
            self.assertTrue(prop["title"])
            self.assertTrue(prop["plain_reason"])
            self.assertTrue(prop["action"])

    def test_compat_snapshot_preserves_repo_gate_observations_without_pseudo_skill_inference(self) -> None:
        observed = {
            "ok": True,
            "schema": "repo-gate-audit/v1",
            "proposals": [
                {"id": "rg-001", "skill": "", "rule_id": "RG-001", "category": "missing_verify_entrypoint"},
                {"id": "rg-002", "skill": "skills", "rule_id": "RG-002", "category": "missing_incremental_verify"},
            ],
        }
        snapshot = COMPAT.collect_skill_retro_snapshot(skill_retro_fn=lambda **_kw: observed)
        self.assertEqual(snapshot["schema"], "rsi-v2-compat/v1")
        self.assertEqual(snapshot["observed_report"], observed)
        self.assertEqual(snapshot["observed_report"]["proposals"][1]["skill"], "skills")
        self.assertNotIn("top_findings", snapshot)

    def test_compat_review_and_bounded_json_keep_repo_gate_evidence_deterministic(self) -> None:
        finding = {
            "id": "rg-001",
            "title": "Verify entrypoint is missing",
            "category": "contract_breach",
            "repro_cmd": [sys.executable, "-c", "raise SystemExit(2)"],
            "expect_exit": 2,
        }
        result = COMPAT.verify_blind_review_findings([finding], cwd=ROOT, timeout_sec=1)
        self.assertEqual(result["counts"]["confirmed_auto_fix"], 1)
        self.assertEqual(result["confirmed_auto_fix"][0]["action"], "AUTO_FIX")

        rendered = COMPAT.render_json_payload({"ok": True, "proposals": [{"detail": "x" * 5000}]}, max_bytes=1024)
        self.assertLessEqual(len(rendered.encode("utf-8")), 1024)
        self.assertTrue(json.loads(rendered)["truncated"])

    def test_agent_retro_is_valid_skill_slug_rejects_pseudo_tokens_and_nested_paths(self) -> None:
        pseudo_tokens = (
            "skills", "skill", "scripts", "references", "tests", "test",
            "main", "unknown", "repo", "meta", "workflow", "design", "research",
        )
        for token in pseudo_tokens:
            self.assertFalse(AGENT_BASE.is_valid_skill_slug(token), f"{token} must be rejected with require_repo_dir=False")
            self.assertFalse(AGENT_BASE.is_valid_skill_slug(token, require_repo_dir=True))

        for real_skill in ("repo-kit", "retro-loop", "agent-retro", "team-lead", "skill-contract"):
            self.assertTrue(AGENT_BASE.is_valid_skill_slug(real_skill))
            self.assertTrue(AGENT_BASE.is_valid_skill_slug(real_skill, require_repo_dir=True))

        nested_pseudo_event = {
            "type": "tool.execution_complete",
            "data": {
                "toolName": "view",
                "arguments": {"path": "/tmp/Skills/skills/skills/references/guide.md"},
                "result": {"content": "ok"},
            },
        }
        self.assertIsNone(AGENT_METRICS._skill_from_tool_event(nested_pseudo_event, include_non_scripts=True))
        obs = AGENT_BASE._observation("I1_cold_start_greedy_drawer_read", "invoke", 3, ["s1: greedy"], skill="skills", sessions=1)
        self.assertEqual(obs["skill"], "agent-retro")
        self.assertNotEqual(obs["skill"], "skills")


if __name__ == "__main__":
    unittest.main()
