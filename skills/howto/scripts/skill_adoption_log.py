#!/usr/bin/env python3
"""Lightweight, zero-dependency, cross-surface Skill adoption & RSI telemetry logger.

Default log path: `~/.local/state/workflow-hub/skill-adoption.jsonl` (mode 0600).
Override with `SKILL_ADOPTION_LOG_PATH` for offline tests or isolated runs.
Enable automatic routing/gate hooks with `SKILL_ADOPTION_LOG_ENABLE=1` (or `--log-adoption`
/ `SKILL_ADOPTION_LOG_PATH`). Never writes to the repository or during unit tests unless
explicitly directed to a temp path.

Privacy invariant (strict Zero-PII, fail-closed):
  - `query_fingerprint`: preserved ONLY if strictly `^[0-9a-f]{12}$`; ALL other inputs
    (regardless of length, including short names, paths, emails) are SHA-256 hashed to 12-char hex.
  - `timestamp`: strictly parsed as ISO-8601 and normalized to canonical UTC `YYYY-MM-DDTHH:MM:SSZ`;
    malformed/dirty timestamps are never written raw (normalized/fallback to current UTC or rejected).
  - `surface`, `role`, `stacks`, `source`: validated against strict allowlists.
  - `skill` / `primary_skills` / `reference_skills`: validated strictly against canonical skill slugs
    from `skill_tree.py` (fail-closed when vocabulary cannot be loaded; zero permissive regex fallback).
  - `gate_scripts` / `gate_script`: validated strictly as repo-relative `skills/<canonical>/scripts/...`
    paths (fail-closed when canonical vocabulary is unavailable).
  - `recommendation_id` / `session_id`: strictly `rec-<12-hex>` / `ses-<12-hex>` (non-matching inputs hashed).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence
import uuid

DEFAULT_LOG_PATH = Path("~/.local/state/workflow-hub/skill-adoption.jsonl")
LOG_PATH_ENV_VAR = "SKILL_ADOPTION_LOG_PATH"
LOG_ENABLE_ENV_VAR = "SKILL_ADOPTION_LOG_ENABLE"

_STRICT_HEX12_RE = re.compile(r"^[0-9a-f]{12}$")
_REC_ID_RE = re.compile(r"^rec-[0-9a-f]{12}$")
_SESSION_ID_RE = re.compile(r"^ses-[0-9a-f]{12}$")
_RULE_ID_RE = re.compile(r"^[A-Z]{2,4}-\d{3}$")
_SAFE_GATE_SCRIPT_RE = re.compile(r"^skills/([a-z0-9]+(?:-[a-z0-9]+)*)/scripts/[a-zA-Z0-9_./-]+\.(?:py|sh|ts)$")
_STRICT_ISO_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:[Zz]|[+-]\d{2}:\d{2})$"
)

ALLOWED_SURFACES: frozenset[str] = frozenset({
    "howto", "m2-router", "orca", "cindy", "herdr", "pre-review-check", "cli", "unknown",
})
ALLOWED_STACKS: frozenset[str] = frozenset({
    "swift", "apple", "python", "node", "typescript", "rust", "go", "shell",
    "web", "macos", "ios", "android", "harmonyos",
})
ALLOWED_USAGE_SOURCES: frozenset[str] = frozenset({
    "primary", "reference_pull", "gate_first", "manual", "direct",
})
_SOURCE_ALIASES: dict[str, str] = {
    "reference": "reference_pull",
    "cross_boundary": "reference_pull",
    "gate": "gate_first",
    "pre_review_gate": "gate_first",
}
_CANONICAL_SKILLS_CACHE: frozenset[str] | None = None
_CANONICAL_ROLES_CACHE: frozenset[str] | None = None


def _get_canonical_vocab() -> tuple[frozenset[str], frozenset[str]]:
    """Lazily load authoritative canonical skill slugs and runtime roles from `skill_tree.py`.

    Fail-closed: returns empty sets if `skill_tree.py` or `runtime-profiles.yaml` cannot be loaded,
    ensuring unvalidated identifiers are NEVER accepted via permissive fallback regexes.
    """
    global _CANONICAL_SKILLS_CACHE, _CANONICAL_ROLES_CACHE
    if _CANONICAL_SKILLS_CACHE is not None and _CANONICAL_ROLES_CACHE is not None:
        return _CANONICAL_SKILLS_CACHE, _CANONICAL_ROLES_CACHE
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    try:
        import skill_tree
        skills = frozenset(str(k) for k in skill_tree.SKILL_TREE_METADATA.keys() if isinstance(k, str) and k)
        roles = frozenset(skill_tree.load_runtime_canonical_roles())
        _CANONICAL_SKILLS_CACHE = skills
        _CANONICAL_ROLES_CACHE = roles
        return skills, roles
    except Exception:
        return frozenset(), frozenset()


def resolve_log_path(log_path: str | Path | None = None) -> Path:
    if log_path is not None and str(log_path).strip():
        return Path(str(log_path)).expanduser()
    env_val = str(os.environ.get(LOG_PATH_ENV_VAR) or "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return DEFAULT_LOG_PATH.expanduser()


def should_auto_log(*, explicit_enable: bool = False, log_path: str | Path | None = None) -> bool:
    """Fail-open opt-in gating: writes only when explicitly enabled or configured via env/path."""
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
    """Compute a deterministic, non-reversible 12-char lowercase SHA-256 fingerprint."""
    normalized = " ".join(str(raw_query or "").strip().lower().split())
    if not normalized:
        return "000000000000"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def sanitize_query_fingerprint(raw: str | None) -> str:
    """Preserve `raw` ONLY if it strictly matches 12 lowercase hex chars; otherwise SHA-256 hash it."""
    text = str(raw or "").strip()
    if not text:
        return "000000000000"
    if _STRICT_HEX12_RE.fullmatch(text):
        return text
    return compute_query_fingerprint(text)


def generate_recommendation_id() -> str:
    return f"rec-{uuid.uuid4().hex[:12]}"


def sanitize_recommendation_id(raw: str | None, *, generate_if_empty: bool = False) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return generate_recommendation_id() if generate_if_empty else None
    if _REC_ID_RE.fullmatch(text):
        return text
    return f"rec-{compute_query_fingerprint(text)}"


def sanitize_session_id(raw: str | None) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if _SESSION_ID_RE.fullmatch(text):
        return text
    return f"ses-{compute_query_fingerprint(text)}"


def sanitize_surface(raw: str | None) -> str:
    cand = str(raw or "").strip().lower()
    return cand if cand in ALLOWED_SURFACES else "unknown"


def sanitize_role(raw: str | None) -> str:
    """Validate role strictly against canonical runtime-profiles roles (fail-closed -> 'unscoped')."""
    text = str(raw or "").strip().lower().replace("-", "_")
    if not text or text == "unscoped":
        return "unscoped"
    _skills, canonical_roles = _get_canonical_vocab()
    if not canonical_roles:
        return "unscoped"
    if text in canonical_roles:
        return text
    try:
        script_dir = str(Path(__file__).resolve().parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        import skill_tree
        resolved, _alias = skill_tree.resolve_cli_role_alias(text)
        return resolved if resolved in canonical_roles else "unscoped"
    except Exception:
        return "unscoped"


def sanitize_stacks(items: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = str(raw or "").strip().lower()
        if val in ALLOWED_STACKS and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def sanitize_skill_slug(raw: str | None) -> str | None:
    """Strictly allow ONLY known canonical skills (fail-closed when vocabulary is unavailable)."""
    val = str(raw or "").strip()
    if not val or any(ch in val for ch in ("/", "\\", "@", " ", "\t", "\n", "\r", "..")):
        return None
    canonical_skills, _roles = _get_canonical_vocab()
    if not canonical_skills:
        return None
    return val if val in canonical_skills else None


def sanitize_skill_list(items: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        clean = sanitize_skill_slug(raw)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def sanitize_gate_script(raw: str | None) -> str | None:
    """Strictly allow ONLY repo-relative `skills/<canonical>/scripts/...` paths (fail-closed)."""
    val = str(raw or "").strip()
    if not val or ".." in val or val.startswith(("/", "~")) or "@" in val or any(c.isspace() for c in val):
        return None
    match = _SAFE_GATE_SCRIPT_RE.fullmatch(val)
    if not match:
        return None
    canonical_skills, _roles = _get_canonical_vocab()
    if not canonical_skills or match.group(1) not in canonical_skills:
        return None
    return val


def sanitize_gate_scripts(items: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        clean = sanitize_gate_script(raw)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def sanitize_usage_source(raw: str | None) -> str:
    cand = str(raw or "").strip().lower()
    cand = _SOURCE_ALIASES.get(cand, cand)
    return cand if cand in ALLOWED_USAGE_SOURCES else "manual"


def sanitize_rule_ids(items: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = str(raw or "").strip().upper()
        if _RULE_ID_RE.fullmatch(val) and val not in seen:
            seen.add(val)
            out.append(val)
            if len(out) >= 16:
                break
    return out


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str) -> datetime | None:
    text = str(raw or "").strip()
    if not text or not _STRICT_ISO_TS_RE.fullmatch(text):
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def sanitize_timestamp(raw: str | None) -> str:
    """Validate and normalize ISO-8601 timestamp to canonical UTC `YYYY-MM-DDTHH:MM:SSZ`.

    Malformed, arbitrary, or PII-bearing timestamp inputs NEVER persist raw; they fall back
    safely to current UTC time.
    """
    if raw is None or not str(raw).strip():
        return _utc_now_iso()
    dt = _parse_iso_utc(str(raw))
    if dt is None:
        return _utc_now_iso()
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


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
    recommendation_id: str | None = None,
    session_id: str | None = None,
    log_path: str | Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Record one strictly Zero-PII Skill routing recommendation event."""
    rec_id = sanitize_recommendation_id(recommendation_id, generate_if_empty=True)
    ses_id = sanitize_session_id(session_id)
    record: dict[str, Any] = {
        "schema": "skill-adoption/v1",
        "event": "recommendation",
        "ts": sanitize_timestamp(timestamp),
        "recommendation_id": rec_id,
        **({"session_id": ses_id} if ses_id else {}),
        "surface": sanitize_surface(surface),
        "role": sanitize_role(role),
        "stacks": sanitize_stacks(stacks),
        "primary_skills": sanitize_skill_list(primary_skills),
        "reference_skills": sanitize_skill_list(reference_skills),
        "gate_scripts": sanitize_gate_scripts(gate_scripts),
        "query_fingerprint": sanitize_query_fingerprint(query_fingerprint),
    }
    written_to = _append_jsonl_record(record, log_path=log_path)
    return {
        "ok": written_to is not None,
        "recommendation_id": rec_id,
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
    recommendation_id: str | None = None,
    session_id: str | None = None,
    log_path: str | Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Record one actual Skill invocation event (optionally correlated to `recommendation_id`)."""
    clean_skill = sanitize_skill_slug(skill)
    if not clean_skill:
        raise ValueError("skill must be a valid canonical skill slug")
    rec_id = sanitize_recommendation_id(recommendation_id, generate_if_empty=False)
    ses_id = sanitize_session_id(session_id)
    record: dict[str, Any] = {
        "schema": "skill-adoption/v1",
        "event": "usage",
        "ts": sanitize_timestamp(timestamp),
        **({"recommendation_id": rec_id} if rec_id else {}),
        **({"session_id": ses_id} if ses_id else {}),
        "surface": sanitize_surface(surface),
        "role": sanitize_role(role),
        "skill": clean_skill,
        "source": sanitize_usage_source(source),
        "gate_violations": max(0, int(gate_violations or 0)),
    }
    written_to = _append_jsonl_record(record, log_path=log_path)
    return {
        "ok": written_to is not None,
        "log_path": str(written_to) if written_to else str(resolve_log_path(log_path)),
        "record": record,
    }


def record_gate(
    surface: str,
    role: str,
    skill: str,
    gate_script: str,
    gate_violations: int = 0,
    *,
    rule_ids: Sequence[str] | None = None,
    recommendation_id: str | None = None,
    session_id: str | None = None,
    log_path: str | Path | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Record one 0-Token gate execution event (pass or catch) with strict Zero-PII sanitization."""
    clean_skill = sanitize_skill_slug(skill)
    if not clean_skill:
        raise ValueError("skill must be a valid canonical skill slug")
    clean_script = sanitize_gate_script(gate_script)
    if not clean_script:
        raise ValueError("gate_script must be a valid repo-relative skills/<skill>/scripts/... path")
    rec_id = sanitize_recommendation_id(recommendation_id, generate_if_empty=False)
    ses_id = sanitize_session_id(session_id)
    violations = max(0, int(gate_violations or 0))
    clean_rules = sanitize_rule_ids(rule_ids)
    record: dict[str, Any] = {
        "schema": "skill-adoption/v1",
        "event": "gate",
        "ts": sanitize_timestamp(timestamp),
        **({"recommendation_id": rec_id} if rec_id else {}),
        **({"session_id": ses_id} if ses_id else {}),
        "surface": sanitize_surface(surface),
        "role": sanitize_role(role),
        "skill": clean_skill,
        "gate_script": clean_script,
        "passed": violations == 0,
        "gate_violations": violations,
        **({"rule_ids": clean_rules} if clean_rules else {}),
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
    """Aggregate recommendation, actual usage, gate catches, cross-boundary pulls,
    bounded [0, 1] `correlated_adoption_rate`, `usage_to_recommendation_ratio`,
    missed triggers (漏触发), and over triggers (过触发).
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
                "correlated_uses": 0,
                "cross_boundary_pulls": 0,
                "missed_triggers": 0,
                "gate_runs": 0,
                "gate_triggers": 0,
                "gate_violations": 0,
                "primary_rec_ids": set(),
                "all_rec_ids": set(),
                "used_rec_ids": set(),
                "surfaces": set(),
                "roles": set(),
            }
        return stats[sk]

    for sk in known_skills or ():
        clean_sk = sanitize_skill_slug(sk)
        if clean_sk:
            _slot(clean_sk)

    entries: list[dict[str, Any]] = []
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
            entries.append(entry)

    rec_index: dict[str, dict[str, set[str]]] = {}
    events_total = 0
    recommendation_events = 0
    usage_events = 0
    gate_events = 0
    surfaces_seen: set[str] = set()

    for entry in entries:
        events_total += 1
        surface = sanitize_surface(entry.get("surface"))
        role = sanitize_role(entry.get("role"))
        surfaces_seen.add(surface)
        ev = str(entry.get("event") or "").strip().lower()
        if ev != "recommendation":
            continue
        recommendation_events += 1
        rec_id = sanitize_recommendation_id(entry.get("recommendation_id"), generate_if_empty=False)
        pri_list = sanitize_skill_list(entry.get("primary_skills") or ())
        ref_list = sanitize_skill_list(entry.get("reference_skills") or ())
        if rec_id:
            rec_index[rec_id] = {"primary": set(pri_list), "reference": set(ref_list)}
        for sk in pri_list:
            slot = _slot(sk)
            slot["recommended_primary"] += 1
            slot["recommended_total"] += 1
            slot["surfaces"].add(surface)
            slot["roles"].add(role)
            if rec_id:
                slot["primary_rec_ids"].add(rec_id)
                slot["all_rec_ids"].add(rec_id)
        for sk in ref_list:
            slot = _slot(sk)
            slot["recommended_reference"] += 1
            slot["recommended_total"] += 1
            slot["surfaces"].add(surface)
            slot["roles"].add(role)
            if rec_id:
                slot["all_rec_ids"].add(rec_id)

    correlated_rec_ids: set[str] = set()
    for entry in entries:
        ev = str(entry.get("event") or "").strip().lower()
        if ev not in {"usage", "gate"}:
            continue
        surface = sanitize_surface(entry.get("surface"))
        role = sanitize_role(entry.get("role"))
        sk = sanitize_skill_slug(entry.get("skill"))
        if not sk:
            continue
        slot = _slot(sk)
        slot["surfaces"].add(surface)
        slot["roles"].add(role)
        rec_id = sanitize_recommendation_id(entry.get("recommendation_id"), generate_if_empty=False)
        rec_info = rec_index.get(rec_id) if rec_id else None

        if ev == "usage":
            usage_events += 1
            slot["used_total"] += 1
            src = sanitize_usage_source(entry.get("source"))
            if src == "reference_pull":
                slot["cross_boundary_pulls"] += 1
            gv = max(0, int(entry.get("gate_violations") or 0))
            if src == "gate_first" or gv > 0:
                slot["gate_runs"] += 1
                slot["gate_triggers"] += 1
                slot["gate_violations"] += gv
            if rec_info is not None:
                correlated_rec_ids.add(rec_id)  # type: ignore[arg-type]
                if sk in rec_info["primary"] or sk in rec_info["reference"]:
                    slot["correlated_uses"] += 1
                    slot["used_rec_ids"].add(rec_id)
                else:
                    slot["missed_triggers"] += 1
            elif src in {"manual", "direct"}:
                slot["missed_triggers"] += 1
        elif ev == "gate":
            gate_events += 1
            slot["gate_runs"] += 1
            gv = max(0, int(entry.get("gate_violations") or 0))
            if gv > 0:
                slot["gate_triggers"] += 1
                slot["gate_violations"] += gv
                if rec_info is not None:
                    correlated_rec_ids.add(rec_id)  # type: ignore[arg-type]
                    if sk in rec_info["primary"] or sk in rec_info["reference"]:
                        slot["used_rec_ids"].add(rec_id)
                    else:
                        slot["missed_triggers"] += 1
                else:
                    slot["missed_triggers"] += 1
            elif rec_info is not None and (sk in rec_info["primary"] or sk in rec_info["reference"]):
                correlated_rec_ids.add(rec_id)  # type: ignore[arg-type]

    per_skill: list[dict[str, Any]] = []
    zero_invocation_candidates: list[str] = []
    missed_trigger_candidates: list[str] = []
    over_trigger_candidates: list[str] = []

    for sk in sorted(stats):
        row = stats[sk]
        rec_total = int(row["recommended_total"])
        used_total = int(row["used_total"])
        usage_to_rec_ratio = round(used_total / rec_total, 4) if rec_total > 0 else (float(used_total) if used_total > 0 else 0.0)
        all_rids = row["all_rec_ids"]
        pri_rids = row["primary_rec_ids"]
        used_rids = row["used_rec_ids"]
        correlated_adoption_rate = round(len(all_rids & used_rids) / len(all_rids), 4) if all_rids else 0.0
        bounded_adoption_rate = correlated_adoption_rate if all_rids else (min(1.0, round(used_total / rec_total, 4)) if rec_total > 0 else 0.0)
        over_triggers = len(pri_rids - used_rids)
        missed_triggers = int(row["missed_triggers"])
        if used_total == 0 and row["gate_triggers"] == 0:
            zero_invocation_candidates.append(sk)
        if missed_triggers > 0:
            missed_trigger_candidates.append(sk)
        if over_triggers > 0:
            over_trigger_candidates.append(sk)
        per_skill.append({
            "skill": sk,
            "recommended_primary": row["recommended_primary"],
            "recommended_reference": row["recommended_reference"],
            "recommended_total": rec_total,
            "used_total": used_total,
            "correlated_uses": row["correlated_uses"],
            "adoption_rate": bounded_adoption_rate,
            "correlated_adoption_rate": correlated_adoption_rate,
            "usage_to_recommendation_ratio": usage_to_rec_ratio,
            "cross_boundary_pulls": row["cross_boundary_pulls"],
            "missed_triggers": missed_triggers,
            "over_triggers": over_triggers,
            "gate_runs": row["gate_runs"],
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
        "gate_events": gate_events,
        "correlated_recommendation_count": len(correlated_rec_ids),
        "surfaces": sorted(surfaces_seen),
        "skills_tracked": len(per_skill),
        "skills": per_skill,
        "missed_trigger_candidates": sorted(missed_trigger_candidates),
        "over_trigger_candidates": sorted(over_trigger_candidates),
        "zero_invocation_candidates": sorted(zero_invocation_candidates),
    }


def _format_summary_text(summary: Mapping[str, Any]) -> str:
    lines = [
        f"# Skill Adoption & RSI Summary (last {summary.get('days')}d)",
        f"- Log: {summary.get('log_path')}",
        f"- Events: {summary.get('events_total')} (rec={summary.get('recommendation_events')}, usage={summary.get('usage_events')}, gate={summary.get('gate_events')}) | Surfaces: {', '.join(summary.get('surfaces') or ['none'])}",
        "",
        "skill | rec(pri/ref) | used | corr_rate | use/rec | x-pull | missed | over | gate_viol",
        "------|--------------|------|-----------|---------|--------|--------|------|----------",
    ]
    for item in summary.get("skills") or []:
        lines.append(
            f"{item['skill']} | {item['recommended_total']}({item['recommended_primary']}/{item['recommended_reference']}) "
            f"| {item['used_total']} | {item['correlated_adoption_rate']:.2%} | {item['usage_to_recommendation_ratio']:.2f}x "
            f"| {item['cross_boundary_pulls']} | {item['missed_triggers']} | {item['over_triggers']} | {item['gate_violations']}"
        )
    for label, key in (
        ("Missed-trigger candidates", "missed_trigger_candidates"),
        ("Over-trigger candidates", "over_trigger_candidates"),
        ("Zero-invocation candidates", "zero_invocation_candidates"),
    ):
        vals = summary.get(key) or []
        if vals:
            lines.append(f"\n{label} ({len(vals)}): {', '.join(vals)}")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="skill_adoption_log.py",
        description="Cross-surface Skill routing recommendation, usage, gate & RSI telemetry logger (Zero-PII).",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_rec = sub.add_parser("record-recommendation", aliases=["record-rec"], help="Record one sanitized skill routing recommendation event.")
    p_rec.add_argument("--surface", required=True, help="Surface name (howto | m2-router | orca | cindy | herdr)")
    p_rec.add_argument("--role", default="unscoped", help="Canonical role name")
    p_rec.add_argument("--stacks", default="", help="Comma-separated tech stacks")
    p_rec.add_argument("--primary-skills", default="", help="Comma-separated canonical primary skill slugs")
    p_rec.add_argument("--reference-skills", default="", help="Comma-separated canonical reference skill slugs")
    p_rec.add_argument("--gate-scripts", default="", help="Comma-separated repo-relative gate script paths")
    p_rec.add_argument("--query-fingerprint", required=True, help="12-char lowercase hex fingerprint (all other inputs are SHA-256 hashed)")
    p_rec.add_argument("--recommendation-id", default=None, help="Optional rec-<12-hex> correlation ID")
    p_rec.add_argument("--session-id", default=None, help="Optional ses-<12-hex> session correlation ID")
    p_rec.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_rec.add_argument("--json", action="store_true", help="Emit JSON output")

    p_use = sub.add_parser("record-usage", help="Record one actual skill usage event.")
    p_use.add_argument("--surface", required=True, help="Surface name")
    p_use.add_argument("--role", default="unscoped", help="Canonical role name")
    p_use.add_argument("--skill", required=True, help="Canonical skill slug")
    p_use.add_argument("--source", default="primary", help="primary | reference_pull | gate_first | manual | direct")
    p_use.add_argument("--gate-violations", type=int, default=0, help="Optional count of 0-token gate violations caught")
    p_use.add_argument("--recommendation-id", default=None, help="Correlated rec-<12-hex> ID")
    p_use.add_argument("--session-id", default=None, help="Optional ses-<12-hex> session correlation ID")
    p_use.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_use.add_argument("--json", action="store_true", help="Emit JSON output")

    p_gate = sub.add_parser("record-gate", help="Record one 0-Token static gate run / violation event.")
    p_gate.add_argument("--surface", default="pre-review-check", help="Surface name (default: pre-review-check)")
    p_gate.add_argument("--role", default="writer", help="Canonical role name")
    p_gate.add_argument("--skill", required=True, help="Canonical skill slug owning the gate")
    p_gate.add_argument("--gate-script", required=True, help="Repo-relative skills/<skill>/scripts/... path")
    p_gate.add_argument("--violations", type=int, default=0, help="Blocking violation count (0 = clean pass)")
    p_gate.add_argument("--rule-ids", default="", help="Comma-separated rule IDs caught (e.g. CS-001,AT-001)")
    p_gate.add_argument("--recommendation-id", default=None, help="Correlated rec-<12-hex> ID")
    p_gate.add_argument("--session-id", default=None, help="Optional ses-<12-hex> session correlation ID")
    p_gate.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_gate.add_argument("--json", action="store_true", help="Emit JSON output")

    p_sum = sub.add_parser("summarize", help="Summarize adoption rate, missed/over triggers, gate catches, and zero-use candidates.")
    p_sum.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    p_sum.add_argument("--log-path", default=None, help="Override JSONL log path")
    p_sum.add_argument("--include-all-canonical", action="store_true", help="Include all canonical skills from skill_tree.py")
    p_sum.add_argument("--json", action="store_true", help="Emit JSON output")

    return p


def _split_csv(raw: str) -> list[str]:
    return [tok.strip() for tok in str(raw or "").split(",") if tok.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    ns = _build_parser().parse_args(argv)
    try:
        if ns.command in {"record-recommendation", "record-rec"}:
            res = record_recommendation(
                surface=ns.surface, role=ns.role, stacks=_split_csv(ns.stacks),
                primary_skills=_split_csv(ns.primary_skills), reference_skills=_split_csv(ns.reference_skills),
                gate_scripts=_split_csv(ns.gate_scripts), query_fingerprint=ns.query_fingerprint,
                recommendation_id=ns.recommendation_id, session_id=ns.session_id, log_path=ns.log_path,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2) if ns.json else f"recorded recommendation ({res['recommendation_id']}) -> {res['log_path']}")
            return 0 if res.get("ok") else 1
        if ns.command == "record-usage":
            res = record_usage(
                surface=ns.surface, role=ns.role, skill=ns.skill, source=ns.source,
                gate_violations=ns.gate_violations, recommendation_id=ns.recommendation_id,
                session_id=ns.session_id, log_path=ns.log_path,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2) if ns.json else f"recorded usage -> {res['log_path']}")
            return 0 if res.get("ok") else 1
        if ns.command == "record-gate":
            res = record_gate(
                surface=ns.surface, role=ns.role, skill=ns.skill, gate_script=ns.gate_script,
                gate_violations=ns.violations, rule_ids=_split_csv(ns.rule_ids),
                recommendation_id=ns.recommendation_id, session_id=ns.session_id, log_path=ns.log_path,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2) if ns.json else f"recorded gate -> {res['log_path']}")
            return 0 if res.get("ok") else 1
        known = sorted(_get_canonical_vocab()[0]) or None if ns.include_all_canonical else None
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
