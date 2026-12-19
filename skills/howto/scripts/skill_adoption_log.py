#!/usr/bin/env python3
"""Lightweight, zero-dependency, cross-surface Skill adoption & RSI telemetry logger.

Default log path: `~/.local/state/workflow-hub/skill-adoption.jsonl` (mode 0600).
Override with `SKILL_ADOPTION_LOG_PATH` for offline tests or isolated runs.

Privacy invariant (Zero-PII):
  - NEVER persists raw user prompt text, usernames, paths, or secrets.
  - Only records SHA-256 query fingerprints (12-char hex), surface, canonical role,
    detected tech stacks, skill slugs, trigger/usage sources, and gate violation counts.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

DEFAULT_LOG_PATH = Path("~/.local/state/workflow-hub/skill-adoption.jsonl")
LOG_PATH_ENV_VAR = "SKILL_ADOPTION_LOG_PATH"
LOG_ENABLE_ENV_VAR = "SKILL_ADOPTION_LOG_ENABLE"


def _is_test_context() -> bool:
    """Detect unittest/pytest runs so automatic hooks never pollute the user's home directory."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if "unittest" in sys.modules:
        main_mod = sys.modules.get("__main__")
        main_file = str(getattr(main_mod, "__file__", "") or "")
        if "unittest" in main_file or Path(main_file).name.startswith("test_"):
            return True
    return False


def resolve_log_path(log_path: str | Path | None = None) -> Path:
    if log_path is not None and str(log_path).strip():
        return Path(str(log_path)).expanduser()
    env_val = str(os.environ.get(LOG_PATH_ENV_VAR) or "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return DEFAULT_LOG_PATH.expanduser()


def should_auto_log(*, explicit_enable: bool = False, log_path: str | Path | None = None) -> bool:
    """Fail-open gating: write only when explicitly enabled or configured via env/path.

    Avoids polluting a developer's real `~/.local/state/workflow-hub/skill-adoption.jsonl`
    during unit tests, eval subprocesses, or ad-hoc dry-run inspections.
    """
    if explicit_enable or (log_path is not None and str(log_path).strip()):
        return True
    env_enable = str(os.environ.get(LOG_ENABLE_ENV_VAR) or "").strip().lower()
    if env_enable in {"0", "false", "no", "off"}:
        return False
    if env_enable in {"1", "true", "yes", "on"}:
        return True
    if str(os.environ.get(LOG_PATH_ENV_VAR) or "").strip():
        return True
    return False


def compute_query_fingerprint(raw_query: str) -> str:
    """Compute a deterministic, non-reversible 12-char SHA-256 fingerprint for a query."""
    normalized = " ".join(str(raw_query or "").strip().lower().split())
    if not normalized:
        return "empty"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _clean_slugs(items: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _append_jsonl_record(record: Mapping[str, Any], *, log_path: str | Path | None = None) -> Path | None:
    """Append a single JSONL record with 0600 permissions; fail-open on filesystem errors."""
    target = resolve_log_path(log_path)
    line = json.dumps(dict(record), ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        fd = os.open(str(target), flags, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target
    except OSError:
        return None


def record_recommendation(
    surface: str,
    role: str,
    stacks: Sequence[str],
    primary_skills: Sequence[str],
    reference_skills: Sequence[str],
    gate_scripts: Sequence[str],
    query_fingerprint: str,
    *,
    log_path: str | Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Record one sanitized Skill routing recommendation event."""
    fp = str(query_fingerprint or "").strip()
    if len(fp) > 32 or " " in fp:
        fp = compute_query_fingerprint(fp)
    record: dict[str, Any] = {
        "schema": "skill-adoption/v1",
        "event": "recommendation",
        "ts": timestamp or _utc_now_iso(),
        "surface": str(surface or "unknown").strip().lower(),
        "role": str(role or "unscoped").strip().lower(),
        "stacks": _clean_slugs([str(s).lower() for s in (stacks or ())]),
        "primary_skills": _clean_slugs(primary_skills),
        "reference_skills": _clean_slugs(reference_skills),
        "gate_scripts": _clean_slugs(gate_scripts),
        "query_fingerprint": fp or "empty",
    }
    written_to = _append_jsonl_record(record, log_path=log_path)
    return {
        "ok": written_to is not None,
        "log_path": str(written_to) if written_to else str(resolve_log_path(log_path)),
        "record": record,
    }


def record_usage(
    surface: str,
    role: str,
    skill: str,
    source: str,
    gate_violations: int = 0,
    *,
    log_path: str | Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Record one actual Skill invocation or 0-token gate catch event.

    `source` values include: `"primary"`, `"reference_pull"`, `"gate_first"`, `"manual"`, `"direct"`.
    """
    clean_skill = str(skill or "").strip()
    if not clean_skill:
        raise ValueError("skill must be non-empty")
    record: dict[str, Any] = {
        "schema": "skill-adoption/v1",
        "event": "usage",
        "ts": timestamp or _utc_now_iso(),
        "surface": str(surface or "unknown").strip().lower(),
        "role": str(role or "unscoped").strip().lower(),
        "skill": clean_skill,
        "source": str(source or "primary").strip().lower(),
        "gate_violations": max(0, int(gate_violations or 0)),
    }
    written_to = _append_jsonl_record(record, log_path=log_path)
    return {
        "ok": written_to is not None,
        "log_path": str(written_to) if written_to else str(resolve_log_path(log_path)),
        "record": record,
    }


def summarize_adoption(
    *,
    days: int = 30,
    log_path: str | Path | None = None,
    known_skills: Sequence[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate recommendation, actual usage, adoption rate, gate catches, cross-boundary pulls,
    and zero-invocation candidates across all surfaces within the last `days` days.
    """
    target = resolve_log_path(log_path)
    window_days = max(1, int(days))
    ref_now = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    cutoff = ref_now - timedelta(days=window_days)

    stats: dict[str, dict[str, Any]] = {}

    def _slot(sk: str) -> dict[str, Any]:
        if sk not in stats:
            stats[sk] = {
                "skill": sk,
                "recommended_primary": 0,
                "recommended_reference": 0,
                "recommended_total": 0,
                "used_total": 0,
                "cross_boundary_pulls": 0,
                "gate_triggers": 0,
                "gate_violations": 0,
                "surfaces": set(),
                "roles": set(),
            }
        return stats[sk]

    for sk in known_skills or ():
        if str(sk).strip():
            _slot(str(sk).strip())

    events_total = 0
    recommendation_events = 0
    usage_events = 0
    surfaces_seen: set[str] = set()

    if target.is_file():
        try:
            raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            raw_lines = []
        for line in raw_lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            ts = _parse_iso_utc(str(entry.get("ts") or ""))
            if ts is not None and ts < cutoff:
                continue
            events_total += 1
            surface = str(entry.get("surface") or "unknown").strip().lower()
            role = str(entry.get("role") or "unscoped").strip().lower()
            surfaces_seen.add(surface)
            ev = str(entry.get("event") or "").strip().lower()

            if ev == "recommendation":
                recommendation_events += 1
                for sk in _clean_slugs(entry.get("primary_skills") or ()):
                    slot = _slot(sk)
                    slot["recommended_primary"] += 1
                    slot["recommended_total"] += 1
                    slot["surfaces"].add(surface)
                    slot["roles"].add(role)
                for sk in _clean_slugs(entry.get("reference_skills") or ()):
                    slot = _slot(sk)
                    slot["recommended_reference"] += 1
                    slot["recommended_total"] += 1
                    slot["surfaces"].add(surface)
                    slot["roles"].add(role)
            elif ev == "usage":
                usage_events += 1
                sk = str(entry.get("skill") or "").strip()
                if not sk:
                    continue
                slot = _slot(sk)
                slot["used_total"] += 1
                slot["surfaces"].add(surface)
                slot["roles"].add(role)
                src = str(entry.get("source") or "").strip().lower()
                if src in {"reference", "reference_pull", "cross_boundary"}:
                    slot["cross_boundary_pulls"] += 1
                gv = max(0, int(entry.get("gate_violations") or 0))
                if src in {"gate", "gate_first", "pre_review_gate"} or gv > 0:
                    slot["gate_triggers"] += 1
                    slot["gate_violations"] += gv

    per_skill: list[dict[str, Any]] = []
    zero_invocation_candidates: list[str] = []
    for sk in sorted(stats):
        row = stats[sk]
        rec_total = int(row["recommended_total"])
        used_total = int(row["used_total"])
        adoption_rate = round(used_total / rec_total, 4) if rec_total > 0 else (1.0 if used_total > 0 else 0.0)
        if used_total == 0:
            zero_invocation_candidates.append(sk)
        per_skill.append({
            "skill": sk,
            "recommended_primary": row["recommended_primary"],
            "recommended_reference": row["recommended_reference"],
            "recommended_total": rec_total,
            "used_total": used_total,
            "adoption_rate": adoption_rate,
            "cross_boundary_pulls": row["cross_boundary_pulls"],
            "gate_triggers": row["gate_triggers"],
            "gate_violations": row["gate_violations"],
            "surfaces": sorted(row["surfaces"]),
            "roles": sorted(row["roles"]),
        })

    per_skill.sort(key=lambda item: (-item["used_total"], -item["recommended_total"], item["skill"]))
    return {
        "ok": True,
        "schema": "skill-adoption-summary/v1",
        "log_path": str(target),
        "days": window_days,
        "events_total": events_total,
        "recommendation_events": recommendation_events,
        "usage_events": usage_events,
        "surfaces": sorted(surfaces_seen),
        "skills_tracked": len(per_skill),
        "skills": per_skill,
        "zero_invocation_candidates": sorted(zero_invocation_candidates),
    }


def _format_summary_text(summary: Mapping[str, Any]) -> str:
    lines = [
        f"# Skill Adoption & RSI Summary (last {summary.get('days')}d)",
        f"- Log: {summary.get('log_path')}",
        f"- Events: {summary.get('events_total')} (recommendations={summary.get('recommendation_events')}, usage={summary.get('usage_events')}) | Surfaces: {', '.join(summary.get('surfaces') or ['none'])}",
        "",
        "skill | rec(pri/ref) | used | rate | x-pull | gate_viol",
        "------|--------------|------|------|--------|----------",
    ]
    for item in summary.get("skills") or []:
        lines.append(
            f"{item['skill']} | {item['recommended_total']}({item['recommended_primary']}/{item['recommended_reference']}) "
            f"| {item['used_total']} | {item['adoption_rate']:.2%} | {item['cross_boundary_pulls']} | {item['gate_violations']}"
        )
    zeros = summary.get("zero_invocation_candidates") or []
    if zeros:
        lines.append("")
        lines.append(f"Zero-invocation candidates ({len(zeros)}): {', '.join(zeros)}")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="skill_adoption_log.py",
        description="Cross-surface Skill routing recommendation & adoption telemetry logger (Zero-PII).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_rec = sub.add_parser("record-rec", help="Record one sanitized skill routing recommendation event.")
    p_rec.add_argument("--surface", required=True, help="Surface name (howto | m2-router | orca | cindy | herdr)")
    p_rec.add_argument("--role", default="unscoped", help="Canonical role name")
    p_rec.add_argument("--stacks", default="", help="Comma-separated tech stacks")
    p_rec.add_argument("--primary-skills", default="", help="Comma-separated primary skill slugs")
    p_rec.add_argument("--reference-skills", default="", help="Comma-separated reference skill slugs")
    p_rec.add_argument("--gate-scripts", default="", help="Comma-separated gate script paths")
    p_rec.add_argument("--query-fingerprint", required=True, help="12-char query fingerprint (raw text is hashed)")
    p_rec.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_rec.add_argument("--json", action="store_true", help="Emit JSON output")

    p_use = sub.add_parser("record-usage", help="Record one actual skill usage or gate catch event.")
    p_use.add_argument("--surface", required=True, help="Surface name")
    p_use.add_argument("--role", default="unscoped", help="Canonical role name")
    p_use.add_argument("--skill", required=True, help="Skill slug")
    p_use.add_argument("--source", default="primary", help="primary | reference_pull | gate_first | manual")
    p_use.add_argument("--gate-violations", type=int, default=0, help="Count of 0-token gate violations caught")
    p_use.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_use.add_argument("--json", action="store_true", help="Emit JSON output")

    p_sum = sub.add_parser("summarize", help="Summarize adoption rate, gate catches, cross-boundary pulls, and zero-use candidates.")
    p_sum.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    p_sum.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_sum.add_argument("--include-all-canonical", action="store_true", help="Include all 31 canonical skills from skill_tree.py")
    p_sum.add_argument("--json", action="store_true", help="Emit JSON output")

    return p


def _split_csv(raw: str) -> list[str]:
    return [tok.strip() for tok in str(raw or "").split(",") if tok.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    ns = parser.parse_args(argv)
    try:
        if ns.command == "record-rec":
            res = record_recommendation(
                surface=ns.surface,
                role=ns.role,
                stacks=_split_csv(ns.stacks),
                primary_skills=_split_csv(ns.primary_skills),
                reference_skills=_split_csv(ns.reference_skills),
                gate_scripts=_split_csv(ns.gate_scripts),
                query_fingerprint=ns.query_fingerprint,
                log_path=ns.log_path,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2) if ns.json else f"recorded recommendation -> {res['log_path']}")
            return 0 if res.get("ok") else 1
        if ns.command == "record-usage":
            res = record_usage(
                surface=ns.surface,
                role=ns.role,
                skill=ns.skill,
                source=ns.source,
                gate_violations=ns.gate_violations,
                log_path=ns.log_path,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2) if ns.json else f"recorded usage -> {res['log_path']}")
            return 0 if res.get("ok") else 1
        known: list[str] | None = None
        if ns.include_all_canonical:
            try:
                script_dir = str(Path(__file__).resolve().parent)
                if script_dir not in sys.path:
                    sys.path.insert(0, script_dir)
                from skill_tree import SKILL_TREE_METADATA
                known = sorted(SKILL_TREE_METADATA.keys())
            except Exception:
                known = None
        summary = summarize_adoption(days=ns.days, log_path=ns.log_path, known_skills=known)
        if ns.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(_format_summary_text(summary))
        return 0
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
