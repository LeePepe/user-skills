#!/usr/bin/env python3
"""In-process Swift best-practice audit hook for `feedback_guard.py pre-review-check`.

Runs the 3 zero-token Swift expert auditors (`ios-concurrency-swiftui`,
`ios-architecture-testing`, `ios-debugging-performance`) against changed `.swift`
files only. Non-Swift worktrees short-circuit in <1ms with zero imports.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import time
from typing import Any, Callable, Sequence

_SKILLS_ROOT = Path(__file__).resolve().parents[2]

_AUDITOR_SPECS: tuple[tuple[str, str, str, str], ...] = (
    (
        "ios-concurrency-swiftui",
        "skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py",
        "audit_swift_source",
        "CS",
    ),
    (
        "ios-architecture-testing",
        "skills/ios-architecture-testing/scripts/audit_arch_testing.py",
        "audit_source",
        "AT",
    ),
    (
        "ios-debugging-performance",
        "skills/ios-debugging-performance/scripts/audit_debug_perf_release.py",
        "audit_source",
        "DP",
    ),
)

_LOADED_AUDITORS: dict[str, Callable[..., list[dict[str, Any]]] | None] = {}
_BLOCKING_SEVERITIES = frozenset({"high", "error", "critical", "blocking"})


def _load_auditor_fn(
    skill_name: str,
    rel_script: str,
    fn_name: str,
) -> tuple[Callable[..., list[dict[str, Any]]] | None, str | None]:
    cache_key = f"{skill_name}:{fn_name}"
    if cache_key in _LOADED_AUDITORS:
        fn = _LOADED_AUDITORS[cache_key]
        return fn, (None if fn is not None else f"auditor_unavailable:{skill_name}")

    script_path = _SKILLS_ROOT.parent / rel_script
    if not script_path.is_file():
        _LOADED_AUDITORS[cache_key] = None
        return None, f"missing_auditor_script:{rel_script}"

    script_dir = str(script_path.parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    mod_name = f"swift_pre_review_auditor_{skill_name.replace('-', '_')}"
    try:
        spec = importlib.util.spec_from_file_location(mod_name, script_path)
        if spec is None or spec.loader is None:
            _LOADED_AUDITORS[cache_key] = None
            return None, f"invalid_auditor_spec:{rel_script}"
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, fn_name, None)
        if not callable(fn):
            _LOADED_AUDITORS[cache_key] = None
            return None, f"missing_auditor_symbol:{rel_script}:{fn_name}"
        _LOADED_AUDITORS[cache_key] = fn
        return fn, None
    except Exception as exc:
        _LOADED_AUDITORS[cache_key] = None
        return None, f"auditor_load_error:{skill_name}:{type(exc).__name__}"


def run_swift_best_practice_audit(
    worktree: Path,
    changed_files: Sequence[str],
    *,
    enabled: bool = True,
    blocking_mode: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Audit changed `.swift` files with the 3 Swift expert 0-token static scanners.

    Returns `(audit_summary_dict, pre_review_violations_list)`.
    Non-Swift diffs short-circuit immediately with `triggered=False` and `0` violations.
    """
    swift_files = [
        str(rel)
        for rel in changed_files
        if str(rel).lower().endswith(".swift")
    ]
    if not enabled or not swift_files:
        return (
            {
                "ok": True,
                "triggered": False,
                "skipped_reason": "disabled" if not enabled else "no_swift_files",
                "files_scanned": 0,
                "scanners": [],
                "blocking_count": 0,
                "advisory_count": 0,
                "finding_count": 0,
                "findings": [],
                "warnings": [],
                "duration_ms": 0.0,
            },
            [],
        )

    t0 = time.perf_counter()
    wt = Path(worktree).expanduser().resolve()
    scanners_used: list[str] = []
    warnings: list[str] = []
    loaded: list[tuple[str, str, Callable[..., list[dict[str, Any]]]]] = []

    for skill_name, rel_script, fn_name, _prefix in _AUDITOR_SPECS:
        fn, err = _load_auditor_fn(skill_name, rel_script, fn_name)
        if fn is None:
            if err:
                warnings.append(err)
            continue
        scanners_used.append(rel_script)
        loaded.append((skill_name, rel_script, fn))

    findings: list[dict[str, Any]] = []
    files_scanned = 0
    for rel in swift_files:
        target = wt / rel
        if not target.is_file():
            continue
        try:
            source = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            warnings.append(f"read_error:{rel}:{type(exc).__name__}")
            continue
        files_scanned += 1
        for skill_name, rel_script, fn in loaded:
            try:
                raw_hits = fn(source, label=rel)
            except Exception as exc:
                warnings.append(f"audit_error:{skill_name}:{rel}:{type(exc).__name__}")
                continue
            for hit in raw_hits or ():
                if not isinstance(hit, dict):
                    continue
                severity = str(hit.get("severity") or "medium").strip().lower()
                tier = "blocking" if severity in _BLOCKING_SEVERITIES else "advisory"
                findings.append(
                    {
                        "skill": skill_name,
                        "script": rel_script,
                        "rule_id": str(hit.get("rule_id") or ""),
                        "file": str(hit.get("file") or rel),
                        "line": int(hit.get("line") or 1),
                        "severity": severity,
                        "tier": tier,
                        "title": str(hit.get("title") or ""),
                        "remediation": str(hit.get("remediation") or ""),
                    }
                )

    blocking = [item for item in findings if item["tier"] == "blocking"]
    advisory = [item for item in findings if item["tier"] != "blocking"]
    violations: list[dict[str, Any]] = []
    if blocking_mode:
        for item in blocking:
            violations.append(
                {
                    "code": "swift_best_practice_violation",
                    "rule_id": item["rule_id"],
                    "skill": item["skill"],
                    "file": item["file"],
                    "line": item["line"],
                    "severity": item["severity"],
                    "detail": f"[{item['rule_id']}] {item['file']}:{item['line']} — {item['title']}",
                    "remediation": item["remediation"],
                }
            )

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    summary: dict[str, Any] = {
        "ok": len(blocking) == 0,
        "triggered": True,
        "files_scanned": files_scanned,
        "scanners": scanners_used,
        "blocking_count": len(blocking),
        "advisory_count": len(advisory),
        "finding_count": len(findings),
        "findings": findings,
        "warnings": warnings,
        "duration_ms": duration_ms,
    }
    _maybe_log_swift_gate_adoption(loaded, blocking)
    return summary, violations


def _maybe_log_swift_gate_adoption(
    loaded: Sequence[tuple[str, str, Callable[..., list[dict[str, Any]]]]],
    blocking: Sequence[dict[str, Any]],
) -> None:
    """Opt-in fail-open 0-Token gate telemetry hook for `skill_adoption_log.py`."""
    try:
        howto_scripts = str(_SKILLS_ROOT / "howto" / "scripts")
        if howto_scripts not in sys.path:
            sys.path.insert(0, howto_scripts)
        import skill_adoption_log  # noqa: E402

        if not skill_adoption_log.should_auto_log():
            return
        import os
        rec_id = os.environ.get("SKILL_ADOPTION_RECOMMENDATION_ID") or None
        session_id = os.environ.get("SKILL_ADOPTION_SESSION_ID") or None
        by_skill: dict[str, list[str]] = {}
        for item in blocking:
            sk = str(item.get("skill") or "")
            if sk:
                by_skill.setdefault(sk, []).append(str(item.get("rule_id") or ""))
        for skill_name, rel_script, _fn in loaded:
            rules = [r for r in by_skill.get(skill_name, []) if r]
            skill_adoption_log.record_gate(
                surface="pre-review-check",
                role="writer",
                skill=skill_name,
                gate_script=rel_script,
                gate_violations=len(rules),
                rule_ids=rules,
                recommendation_id=rec_id,
                session_id=session_id,
            )
    except Exception:
        pass
