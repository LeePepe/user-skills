"""Regression tests for Copilot CLI shell exit trailers."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rsi_warehouse.collectors import CopilotCLICollectorAdapter


class CopilotCLIShellExitCodeTests(unittest.TestCase):
    def _collect(self, events: list[dict]):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
            return CopilotCLICollectorAdapter().collect(
                path, device_id="test-device", now_utc_ms=1_775_800_000_000
            )

    def _paired_events(self, result: object, *, complete_data: dict | None = None) -> list[dict]:
        complete = {
            "toolCallId": "shell-call",
            "toolName": "bash",
            "success": True,
            "result": result,
        }
        if complete_data:
            complete.update(complete_data)
        return [
            {
                "type": "tool.execution_start",
                "sessionId": "shell-session",
                "data": {
                    "toolCallId": "shell-call",
                    "toolName": "bash",
                    "arguments": {
                        "command": "python3 skills/team-lead/scripts/goal-queue.py status"
                    },
                },
            },
            {
                "type": "tool.execution_complete",
                "sessionId": "shell-session",
                "data": complete,
            },
        ]

    def test_nonzero_shell_trailer_is_merged_as_error(self) -> None:
        output = self._collect(
            self._paired_events({"content": "failed\n<shellId: 7 completed with exit code 2>"})
        )
        self.assertEqual(len(output.tool_events), 1)
        event = output.tool_events[0]
        self.assertEqual(event.tool_name, "bash")
        self.assertEqual(event.exit_code, 2)
        self.assertEqual(event.is_error, 1)

    def test_zero_shell_trailer_is_success(self) -> None:
        output = self._collect(self._paired_events({"content": "<shellId: 8 completed with exit code 0>"}))
        self.assertEqual(len(output.tool_events), 1)
        self.assertEqual(output.tool_events[0].exit_code, 0)
        self.assertEqual(output.tool_events[0].is_error, 0)

    def test_last_shell_trailer_wins_over_quoted_output(self) -> None:
        result = {"detailedContent": "quoted <shellId: 1 completed with exit code 1>\nfinal <shellId: 2 completed with exit code 0>"}
        output = self._collect(self._paired_events(result))
        self.assertEqual(output.tool_events[0].exit_code, 0)
        self.assertEqual(output.tool_events[0].is_error, 0)

    def test_non_shell_tool_text_is_not_parsed_as_shell_exit_code(self) -> None:
        output = self._collect([
            {
                "type": "tool_call",
                "sessionId": "view-session",
                "data": {
                    "toolCallId": "view-call",
                    "toolName": "view",
                    "result": {"content": "<shellId: 9 completed with exit code 2>"},
                },
            }
        ])
        self.assertEqual(len(output.tool_events), 1)
        event = output.tool_events[0]
        self.assertEqual(event.tool_name, "view")
        self.assertEqual(event.is_error, 0)
        self.assertIsNone(event.exit_code)

    def test_explicit_exit_code_takes_precedence(self) -> None:
        output = self._collect(
            self._paired_events(
                {"content": "<shellId: 9 completed with exit code 2>"},
                complete_data={"exitCode": 0},
            )
        )
        self.assertEqual(output.tool_events[0].exit_code, 0)
        self.assertEqual(output.tool_events[0].is_error, 0)


if __name__ == "__main__":
    unittest.main()
