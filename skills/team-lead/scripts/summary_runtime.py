"""Shared bounded summary serialization for team-lead CLIs."""

from __future__ import annotations

import json
import sys
from typing import Any, Mapping, Sequence
from skill_runtime.cli_contract import SelfDisclosingArgumentParser


def bounded_summary(
    payload: Mapping[str, Any],
    *,
    scalar_keys: Sequence[str],
    list_keys: Sequence[str],
    max_bytes: int = 20_000,
) -> dict[str, Any]:
    compact: dict[str, Any] = {"summary": True}
    for key in scalar_keys:
        if key in payload:
            compact[key] = payload[key]
    for key in list_keys:
        value = payload.get(key)
        if isinstance(value, list):
            compact[f"{key}_count"] = len(value)
            compact[key] = value[:20]
    encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    while len(encoded.encode("utf-8")) > max_bytes:
        candidates = [key for key in list_keys if isinstance(compact.get(key), list) and compact[key]]
        if not candidates:
            return {"summary": True, "truncated": True}
        compact[candidates[0]].pop()
        encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    return compact


def emit_json(payload: Mapping[str, Any], summary: bool, *, scalar_keys: Sequence[str], list_keys: Sequence[str]) -> None:
    output = bounded_summary(payload, scalar_keys=scalar_keys, list_keys=list_keys) if summary else payload
    print(json.dumps(output, ensure_ascii=False, indent=None if summary else 2))


def make_parser(*, prog: str, description: str, prefix: str, fix: str, reference: str) -> Any:
    class _Parser(SelfDisclosingArgumentParser):
        def error(self, message: str) -> None:
            sys.stderr.write(f"[{prefix}] CLI error: {message}\n  Fix: {fix}\n  Reference: {reference}\n")
            raise SystemExit(2)
    return _Parser(prog=prog, description=description)
