"""Fail-closed deterministic Tier-1 skill contract checks."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Mapping

from .models import EvalCheckResult, EvalVerdict
from .privacy_guard import PrivacyGuard

_FORBIDDEN_CASE_SUFFIX = Path("skills/codebase-design/references/eval-cases.json")
_REQUIRED_CASE_ACTION_KEYS = (
    "cmd",
    "negative_cmd",
    "file",
    "assertions",
    "regex",
    "forbidden_regex",
    "good_snippet",
    "bad_snippet",
)


def _check(name: str, passed: bool, message: str = "", missing: tuple[str, ...] = ()) -> EvalCheckResult:
    return EvalCheckResult(name=name, passed=passed, message=message, missing_artifacts=missing)


def _verdict(checks: list[EvalCheckResult], missing: tuple[str, ...], started: float) -> EvalVerdict:
    duration_ms = int((time.perf_counter() - started) * 1000)
    if missing:
        status = "incomplete_evidence"
    elif all(item.passed for item in checks):
        status = "pass"
    else:
        status = "fail"
    return EvalVerdict(status, tuple(checks), missing, duration_ms)


class Tier1ContractRunner:
    """Validate a skill contract and sanitized eval fixture without executing it."""

    def __init__(self, privacy_guard: PrivacyGuard | None = None) -> None:
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def run(self, skill_path: str | Path, cases_path: str | Path) -> EvalVerdict:
        started = time.perf_counter()
        skill_dir = Path(skill_path)
        fixture = Path(cases_path)
        checks: list[EvalCheckResult] = []
        missing: list[str] = []

        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            missing.append(str(skill_md))
            checks.append(_check("skill_md", False, "SKILL.md is required", (str(skill_md),)))
            return _verdict(checks, tuple(missing), started)

        try:
            skill_text = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            checks.append(_check("skill_md", False, f"SKILL.md is unreadable: {exc}"))
            return _verdict(checks, tuple(missing), started)

        lines = skill_text.splitlines()
        closing_index = next(
            (idx for idx, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
            None,
        )
        frontmatter_lines = lines[1:closing_index] if closing_index is not None else []
        frontmatter_ok = (
            bool(lines)
            and lines[0].strip() == "---"
            and closing_index is not None
            and any(line.startswith("name:") for line in frontmatter_lines)
            and any(line.startswith("description:") for line in frontmatter_lines)
        )
        checks.append(_check("skill_frontmatter", frontmatter_ok, "requires name and description frontmatter"))

        cap = 80 if skill_dir.name in {"my-designer", "design-studio"} else 180
        within_budget = len(lines) <= cap and skill_md.stat().st_size <= 16 * 1024
        checks.append(
            _check(
                "skill_budget",
                within_budget,
                f"SKILL.md must be <= {cap} lines and <= 16384 bytes",
            )
        )

        normalized = fixture.as_posix().replace("\\", "/")
        try:
            resolved_normalized = fixture.resolve().as_posix()
        except OSError:
            resolved_normalized = normalized
        if any(
            path.endswith(_FORBIDDEN_CASE_SUFFIX.as_posix())
            for path in (normalized, resolved_normalized)
        ):
            missing.append("sanitized_eval_cases")
            checks.append(
                _check(
                    "sanitized_eval_cases",
                    False,
                    "the prohibited raw fixture is never read",
                    ("sanitized_eval_cases",),
                )
            )
            return _verdict(checks, tuple(missing), started)
        if not fixture.is_file():
            missing.append(str(fixture))
            checks.append(_check("eval_cases", False, "eval fixture is required", (str(fixture),)))
            return _verdict(checks, tuple(missing), started)

        try:
            document: Any = json.loads(fixture.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            checks.append(_check("eval_cases_json", False, f"invalid eval fixture: {exc}"))
            return _verdict(checks, tuple(missing), started)

        audit = self._privacy_guard.audit_payload(document)
        checks.append(_check("eval_cases_zero_pii", audit.ok, "; ".join(audit.violations)))

        cases: Any = None
        if isinstance(document, Mapping):
            cases = document.get("active_cases", document.get("cases"))
        elif isinstance(document, list):
            cases = document
        if not isinstance(cases, list) or not cases:
            missing.append("active_cases")
            checks.append(_check("eval_case_coverage", False, "at least one active case is required", ("active_cases",)))
            return _verdict(checks, tuple(missing), started)

        assertions_ok = True
        assertion_messages: list[str] = []
        seen_ids: set[str] = set()
        for index, case in enumerate(cases):
            if not isinstance(case, Mapping):
                assertions_ok = False
                assertion_messages.append(f"case[{index}] is not an object")
                continue
            case_id = case.get("id")
            if not isinstance(case_id, str) or not case_id or case_id in seen_ids:
                assertions_ok = False
                assertion_messages.append(f"case[{index}] has a missing or duplicate id")
            else:
                seen_ids.add(case_id)
            if not any(key in case for key in _REQUIRED_CASE_ACTION_KEYS):
                assertions_ok = False
                assertion_messages.append(f"{case_id or index}: no executable assertion")
            assertions = case.get("assertions")
            if assertions is not None:
                if not isinstance(assertions, list):
                    assertions_ok = False
                else:
                    for assertion in assertions:
                        if isinstance(assertion, Mapping) and assertion.get("fatal") is True and assertion.get("passed") is False:
                            assertions_ok = False
                            assertion_messages.append(f"{case_id or index}: failed fatal assertion")
        checks.append(_check("eval_case_assertions", assertions_ok, "; ".join(assertion_messages)))
        return _verdict(checks, tuple(dict.fromkeys(missing)), started)


def run_tier1_contract(skill_path: str | Path, cases_path: str | Path) -> EvalVerdict:
    return Tier1ContractRunner().run(skill_path, cases_path)


__all__ = ["Tier1ContractRunner", "run_tier1_contract"]
