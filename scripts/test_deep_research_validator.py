#!/usr/bin/env python3
"""Contract tests for the deterministic deep-research report validator."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "skills/deep-research/scripts/validate_research_report.py"
HELPER = ROOT / "skills/deep-research/scripts/jev_research_helper.py"

STANDARD = """# Research report

> 核查方式: 跨模型独立核查

## Executive Summary
The result is supported by distinct primary sources.

## Detailed Findings
- HIGH: The main result is independently corroborated [1][2]
- MEDIUM: A secondary observation has one source [3]

## Confidence Summary
| Finding | Grade | Verdict | Sources |
|---|---|---|---|
| Main result | HIGH | CONFIRMED | [1][2] |

## References
1. [Primary A](https://a.example.org/report)
2. [Primary B](https://b.example.net/evidence)
3. [Supporting C](https://c.example.com/note)

## Limitations & Gaps
- Search coverage is limited to the listed channels.
"""

LANDSCAPE = """# Research landscape

## 执行摘要
The market separates into distinct tool categories.

## 生态矩阵
| Category | Tool | Signal |
|---|---|---|
| CLI | HIGH: Tool A is a leading option [1][2] | Active |

## 置信度总结
| Finding | Grade | Verdict | Sources |
|---|---|---|---|
| Leading option | HIGH | CONFIRMED | [1][2] |

## 参考来源
1. [Primary A](https://landscape-a.example.org/tool)
2. [Primary B](https://landscape-b.example.net/tool)

## 局限性
- The landscape is a dated snapshot.
"""

CHINESE_TEMPLATE_REPORT = """# 深度调研报告：示例

> 调研深度：standard
> 来源总数：2 · 核查方式：跨模型独立核查

## 📋 执行摘要
The primary finding is independently corroborated.

## 🔍 详细发现
- 🟢 HIGH: The primary finding is confirmed [1][2]

## ⚖️ 置信度总结
| 发现 | 置信度 | 独立来源数 | 核查 verdict | 备注 |
|---|---|---|---|---|
| Primary finding | HIGH | 3 | CONFIRMED | |

## 📚 参考来源
### Web
1. [Primary A](https://zh-a.example.org/source)
### GitHub
2. [Primary B](https://zh-b.example.net/source)

## ⚠️ 局限性 & 信息缺口
- Search coverage is limited to the listed channels.
"""


class ResearchReportValidatorTests(unittest.TestCase):
    def run_report(self, report: str, *args: str) -> tuple[int, dict[str, object]]:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.md"
            path.write_text(report, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(VALIDATOR), "--input", str(path), *args],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertTrue(proc.stdout.strip(), proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def codes(self, payload: dict[str, object]) -> set[str]:
        return {item["code"] for item in payload["violations"]}  # type: ignore[index]

    def test_valid_standard_report_passes(self):
        code, payload = self.run_report(STANDARD)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["schema"], "deep-research-report-validation/v1")

    def test_valid_landscape_report_passes(self):
        code, payload = self.run_report(LANDSCAPE, "--mode", "landscape")
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])

    def test_missing_required_sections_fail(self):
        report = STANDARD.replace("## Limitations & Gaps", "## Notes")
        code, payload = self.run_report(report)
        self.assertEqual(code, 1)
        self.assertIn("MISSING_REQUIRED_SECTION", self.codes(payload))
        missing_refs = STANDARD.replace("## References\n", "## Bibliography\n")
        code, payload = self.run_report(missing_refs)
        self.assertEqual(code, 1)
        self.assertIn("MISSING_REQUIRED_SECTION", self.codes(payload))

    def test_dangling_citation_and_uncited_claim_fail(self):
        report = STANDARD.replace("[1][2]", "[1][9]", 1).replace(
            "- MEDIUM: A secondary observation has one source [3]",
            "- MEDIUM: A secondary observation has no source",
        )
        code, payload = self.run_report(report)
        self.assertEqual(code, 1)
        self.assertIn("DANGLING_CITATION", self.codes(payload))
        self.assertIn("UNCITED_CONFIDENCE_CLAIM", self.codes(payload))

    def test_high_with_fewer_than_two_sources_fails(self):
        code, payload = self.run_report(STANDARD.replace("[1][2]", "[1]"))
        self.assertEqual(code, 1)
        self.assertIn("HIGH_INSUFFICIENT_SOURCES", self.codes(payload))

    def test_high_with_duplicate_url_fails(self):
        report = STANDARD.replace(
            "https://b.example.net/evidence",
            "https://a.example.org/report#duplicate",
        )
        code, payload = self.run_report(report)
        self.assertEqual(code, 1)
        codes = self.codes(payload)
        self.assertIn("DUPLICATE_HIGH_SOURCE", codes)
        self.assertIn("HIGH_INSUFFICIENT_SOURCES", codes)

    def test_unverified_high_fails(self):
        code, payload = self.run_report(STANDARD, "--unverified")
        self.assertEqual(code, 1)
        self.assertIn("UNVERIFIED_HIGH", self.codes(payload))
        code, payload = self.run_report(
            STANDARD.replace("跨模型独立核查", "未经独立核查")
        )
        self.assertEqual(code, 1)
        self.assertIn("UNVERIFIED_HIGH", self.codes(payload))

    def test_verified_and_unverified_detection_are_scoped(self):
        report = STANDARD.replace("跨模型独立核查", "未经独立核查")
        code, payload = self.run_report(report, "--verified")
        self.assertEqual(code, 0)
        self.assertFalse(payload["metrics"]["unverified"])  # type: ignore[index]

        report = STANDARD.replace(
            "- MEDIUM: A secondary observation has one source [3]",
            "- MEDIUM: A secondary observation has one source [3]\n"
            "- Compared single-model vs multi-agent latency [3]",
        ).replace(
            "- Search coverage is limited to the listed channels.",
            "- Unverified claims: none\n"
            "- Search coverage is limited to the listed channels.",
        )
        code, payload = self.run_report(report)
        self.assertEqual(code, 0)
        self.assertNotIn("UNVERIFIED_HIGH", self.codes(payload))

    def test_only_explicit_uppercase_confidence_labels_are_graded(self):
        report = STANDARD.replace(
            "- MEDIUM: A secondary observation has one source [3]",
            "- MEDIUM: The runtime achieves high throughput [3]\n"
            "- Latency remained low during peak load.",
        )
        code, payload = self.run_report(report)
        self.assertEqual(code, 0)
        self.assertNotIn("HIGH_INSUFFICIENT_SOURCES", self.codes(payload))
        self.assertNotIn("UNCITED_CONFIDENCE_CLAIM", self.codes(payload))

    def test_h1_title_cannot_supply_references_section(self):
        report = STANDARD.replace(
            "# Research report", "# Analysis of Primary Sources in AI"
        ).replace("## References\n", "")
        code, payload = self.run_report(report)
        self.assertEqual(code, 1)
        self.assertIn("MISSING_REQUIRED_SECTION", self.codes(payload))
        self.assertIn("DANGLING_CITATION", self.codes(payload))

    def test_chinese_template_schema_and_global_reference_ids(self):
        code, payload = self.run_report(CHINESE_TEMPLATE_REPORT)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])

        too_few = CHINESE_TEMPLATE_REPORT.replace(
            "| Primary finding | HIGH | 3 | CONFIRMED | |",
            "| Primary finding | HIGH | 1 | CONFIRMED | |",
        )
        code, payload = self.run_report(too_few)
        self.assertEqual(code, 1)
        self.assertIn("HIGH_INSUFFICIENT_SOURCES", self.codes(payload))

        duplicate = CHINESE_TEMPLATE_REPORT.replace(
            "2. [Primary B](https://zh-b.example.net/source)",
            "1. [Primary B](https://zh-b.example.net/source)",
        )
        code, payload = self.run_report(duplicate)
        self.assertEqual(code, 1)
        self.assertIn("DUPLICATE_REFERENCE_ID", self.codes(payload))

    def test_refuted_high_or_medium_fails(self):
        report = STANDARD.replace("| Main result | HIGH | CONFIRMED |", "| Main result | MEDIUM | REFUTED |")
        code, payload = self.run_report(report)
        self.assertEqual(code, 1)
        self.assertIn("REFUTED_CONFIDENCE_TOO_HIGH", self.codes(payload))

    def test_unfilled_placeholders_fail(self):
        code, payload = self.run_report(STANDARD.replace("Research report", "{topic}"))
        self.assertEqual(code, 1)
        self.assertIn("UNFILLED_PLACEHOLDER", self.codes(payload))
        code, payload = self.run_report(STANDARD + "\nTBD\n")
        self.assertEqual(code, 1)
        self.assertIn("UNFILLED_PLACEHOLDER", self.codes(payload))

    def test_missing_and_empty_input_fail_closed(self):
        proc = subprocess.run(
            [sys.executable, str(VALIDATOR), "--input", "/definitely/missing/report.md"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        proc = subprocess.run(
            [sys.executable, str(VALIDATOR), "--input", "-"],
            cwd=ROOT,
            input="",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)

    def test_flow_map_exposes_validator_gate(self):
        proc = subprocess.run(
            [sys.executable, str(HELPER), "flow-map"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        gates = payload["shared_tiers"]["tier_3_executable_gates"]
        self.assertIn("validate_research_report.py", gates)
        self.assertIn(
            "validate_research_report.py",
            payload["entry_b_consume"]["B4_validate_report"],
        )


if __name__ == "__main__":
    unittest.main()
