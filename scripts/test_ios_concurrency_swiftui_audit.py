#!/usr/bin/env python3
"""Replay CLI compatibility and fail-closed behavior for the concurrency auditor."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDITOR = REPO_ROOT / "skills" / "ios-concurrency-swiftui" / "scripts" / "audit_concurrency_swiftui.py"
REFERENCE_DRAWER = "skills/ios-concurrency-swiftui/references/concurrency-and-swiftui-cards.md"


class IOSConcurrencySwiftUIAuditTests(unittest.TestCase):
    def run_audit(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(AUDITOR), "audit-source", *arguments],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )

    def test_positive_replay_accepts_multiple_positional_and_repeated_path_flags(self) -> None:
        clean = "struct CleanView: View { var body: some View { Text(\"ready\") } }\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            positional_a = root / "PositionalA.swift"
            positional_b = root / "PositionalB.swift"
            flagged_a = root / "FlaggedA.swift"
            flagged_b = root / "FlaggedB.swift"
            for path in (positional_a, positional_b, flagged_a, flagged_b):
                path.write_text(clean, encoding="utf-8")

            positional = self.run_audit(str(positional_a), str(positional_b), "--strict")
            self.assertEqual(positional.returncode, 0, positional.stderr)
            self.assertEqual(json.loads(positional.stdout)["files_scanned"], 2)

            repeated = self.run_audit(
                "--path",
                str(flagged_a),
                str(flagged_b),
                "--path",
                str(positional_a),
                "--paths",
                str(positional_b),
                "--strict",
            )
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            self.assertEqual(json.loads(repeated.stdout)["files_scanned"], 4)

    def test_counter_replay_fails_closed_with_self_disclosing_source_errors(self) -> None:
        invalid_invocation = self.run_audit("--not-a-source-option")
        self.assertEqual(invalid_invocation.returncode, 2)
        self.assertIn(REFERENCE_DRAWER, invalid_invocation.stderr)
        self.assertLessEqual(len(invalid_invocation.stderr.strip().splitlines()), 3)

        missing_input = self.run_audit("--strict")
        self.assertEqual(missing_input.returncode, 2)
        self.assertIn(REFERENCE_DRAWER, missing_input.stderr)
        self.assertLessEqual(len(missing_input.stderr.strip().splitlines()), 3)

        missing_path = self.run_audit("--path", "/definitely/not/a/swift/source.swift")
        self.assertEqual(missing_path.returncode, 2)
        self.assertIn("source path not found", missing_path.stderr)
        self.assertIn(REFERENCE_DRAWER, missing_path.stderr)
        self.assertLessEqual(len(missing_path.stderr.strip().splitlines()), 3)

    def test_counter_replay_preserves_clean_and_violating_snippet_behavior(self) -> None:
        clean = self.run_audit("--snippet", 'struct CleanView: View { var body: some View { Text("ready") } }', "--strict")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(json.loads(clean.stdout)["finding_count"], 0)

        violating = self.run_audit("--snippet", "Task.detached { self.reload() }", "--strict")
        self.assertEqual(violating.returncode, 2)
        payload = json.loads(violating.stderr)
        self.assertFalse(payload["ok"])
        self.assertIn("CS-003", {finding["rule_id"] for finding in payload["findings"]})

    def test_debug_tuning_guard_and_pattern_inspection(self) -> None:
        positive_cases = (
            "#if DEBUG\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if (DEBUG)\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if DEBUG && os(iOS)\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if os(iOS) && DEBUG\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if DEBUG\n#if os(iOS)\nlet platform = 1\n#endif\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if os(watchOS)\nlet watch = true\n#elseif DEBUG\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
        )
        for snippet in positive_cases:
            guarded = self.run_audit("--snippet", snippet, "--strict")
            self.assertEqual(guarded.returncode, 0, f"expected clean pass for:\n{snippet}\nstderr={guarded.stderr}")
            self.assertEqual(json.loads(guarded.stdout)["finding_count"], 0)

        negative_cases = (
            "@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n",
            "#if !DEBUG\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if DEBUG || RELEASE\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if RELEASE || DEBUG\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if DEBUG\nlet ok = 1\n#else\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
            "#if DEBUG\nlet ok = 1\n#elseif os(iOS)\n@Observable @MainActor final class DebugTuningStore { var response = 0.3 }\n#endif\n",
        )
        for snippet in negative_cases:
            unguarded = self.run_audit("--snippet", snippet, "--strict")
            self.assertEqual(unguarded.returncode, 2, f"expected CS-011 failure for:\n{snippet}")
            payload = json.loads(unguarded.stderr)
            self.assertIn("CS-011", {finding["rule_id"] for finding in payload["findings"]})

        for pattern in ("in-app-tune", "direct-manipulation"):
            proc = subprocess.run(
                [sys.executable, str(AUDITOR), "inspect-pattern", "--pattern", pattern],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["pattern"], pattern)


if __name__ == "__main__":
    unittest.main()
