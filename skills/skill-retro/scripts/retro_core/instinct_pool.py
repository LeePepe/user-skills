"""30-day staging pool (`candidate-instincts.jsonl`) with Zero-PII scrubbing and anti-pollution gate."""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence

from skill_runtime.cli_contract import redact_payload, redact_text
from skill_runtime.fs_guard import is_safe_local_dir

from .rule_distiller import distill_imperative_rule_text, is_valid_imperative_rule

DEFAULT_INSTINCT_POOL_PATH = Path("~/.local/state/skill-retro/candidate-instincts.jsonl")
INSTINCT_POOL_ENV_VAR = "SKILL_RETRO_INSTINCT_POOL_PATH"
INSTINCT_TTL_DAYS = 30

VALID_STATUSES = frozenset({"staging", "ready_for_review", "approved", "auto_applied", "rejected", "expired"})
VALID_POLARITIES = frozenset({"positive_co_creation", "repeated_improvisation"})
WHOLE_SKILL_APPROVAL_TIERS = frozenset({"tier_3_new_skill", "tier_3_new_skill_or_shared", "whole_skill_retire_merge"})


def requires_owner_approval_card(record: Mapping[str, Any]) -> bool:
    """Return True ONLY when a candidate proposes whole-skill creation or whole-skill deletion/merge."""
    if not isinstance(record, Mapping):
        return False
    if record.get("requires_owner_approval") is True:
        return True
    action_kind = str(record.get("action_kind") or "").strip().lower()
    tier_top = str(record.get("tier") or "").strip().lower()
    if action_kind in WHOLE_SKILL_APPROVAL_TIERS or tier_top in WHOLE_SKILL_APPROVAL_TIERS:
        return True
    verdict = record.get("sink_verdict")
    if isinstance(verdict, Mapping):
        if verdict.get("requires_owner_approval") is True:
            return True
        v_tier = str(verdict.get("tier") or "").strip().lower()
        v_action = str(verdict.get("action_kind") or "").strip().lower()
        if v_tier in WHOLE_SKILL_APPROVAL_TIERS or v_action in WHOLE_SKILL_APPROVAL_TIERS:
            return True
    return False

_WHITESPACE_RE = re.compile(r"\s+")
_NORM_KEY_STRIP_RE = re.compile(r"[^\w\u4e00-\u9fff/-]+")
_EMAIL_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])(?P<local>[A-Za-z0-9][A-Za-z0-9._%+-]*)"
    r"@(?P<domain>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+)"
    r"(?![A-Za-z0-9._%+-])"
)
_ALLOWED_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "example.invalid",
        "users.noreply.github.com",
        "noreply.github.com",
        "multica.local",
    }
)
_ALLOWED_EMAIL_SUFFIXES = (".example", ".invalid", ".test", ".localhost")
_NON_EMAIL_TLDS = frozenset({"service", "socket", "target", "timer", "mount", "path", "slice", "scope"})

_SKILL_TARGET_RE = re.compile(r"(?:^|/)(?:skills|\.agents/skills)/(?P<skill>[a-z0-9][a-z0-9_-]*)(?:/(?P<rel>.+))?$")


def distill_imperative_rule(
    raw_text: Any,
    *,
    use_jev: bool = False,
    max_chars: int = 220,
    env: Mapping[str, str] | None = None,
    compiled_terms: Sequence[re.Pattern[str]] | None = None,
    jev_rewriter: Callable[[str], Any] | None = None,
    mock_jev_response: Any = None,
) -> str:
    """Distill raw discussion text into a calm, single-sentence imperative specification rule."""
    return distill_imperative_rule_text(
        raw_text,
        scrub_fn=scrub_zero_pii_text,
        use_jev=use_jev,
        max_chars=max_chars,
        env=env,
        compiled_terms=compiled_terms,
        jev_rewriter=jev_rewriter,
        mock_jev_response=mock_jev_response,
    )


def resolve_instinct_pool_path(
    pool_path: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve `candidate-instincts.jsonl` path with explicit arg > env override > default."""
    if pool_path is not None and str(pool_path).strip():
        return Path(pool_path).expanduser()
    environ = os.environ if env is None else env
    raw_env = str(environ.get(INSTINCT_POOL_ENV_VAR) or "").strip()
    if raw_env:
        return Path(raw_env).expanduser()
    return DEFAULT_INSTINCT_POOL_PATH.expanduser()


def parse_iso_utc(raw: str | datetime | None = None) -> datetime:
    """Parse an ISO-8601 timestamp (or None -> current UTC) into timezone-aware UTC."""
    if raw is None or raw == "":
        return datetime.now(timezone.utc).replace(microsecond=0)
    if isinstance(raw, datetime):
        dt = raw
    else:
        cleaned = str(raw).strip()
        if not cleaned:
            return datetime.now(timezone.utc).replace(microsecond=0)
        if cleaned.endswith(("Z", "z")):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0)


def format_iso_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _load_zero_pii_scrubbers(
    *,
    env: Mapping[str, str] | None = None,
) -> list[re.Pattern[str]]:
    """Load private-relations sensitive term patterns via skill-contract `core_zero_pii` when available."""
    contract_scripts = Path(__file__).resolve().parents[3] / "skill-contract" / "scripts"
    with contextlib.suppress(Exception):
        if contract_scripts.is_dir() and str(contract_scripts) not in sys.path:
            sys.path.insert(0, str(contract_scripts))
        from contract_core.core_zero_pii import (  # type: ignore[import-not-found]
            _compile_sensitive_term_regex,
            load_private_relation_terms,
        )

        terms = load_private_relation_terms(env=env)
        return [_compile_sensitive_term_regex(term) for term in terms]
    return []


def scrub_zero_pii_text(
    raw: Any,
    *,
    max_chars: int = 220,
    env: Mapping[str, str] | None = None,
    compiled_terms: Sequence[re.Pattern[str]] | None = None,
) -> str:
    """Apply `redact_text` + non-example email scrub + `private-relations.json` role-term scrub."""
    text = _WHITESPACE_RE.sub(" ", redact_text(str(raw or "")).strip())
    if not text:
        return ""
    patterns = list(_load_zero_pii_scrubbers(env=env) if compiled_terms is None else compiled_terms)
    for pat in patterns:
        text = pat.sub("<role_user>", text)

    def _replace_email(match: re.Match[str]) -> str:
        local = match.group("local")
        domain = match.group("domain").lower().strip(".")
        if local.lower() == "git" and domain == "github.com":
            return match.group(0)
        tld = domain.rsplit(".", 1)[-1] if "." in domain else domain
        if tld in _NON_EMAIL_TLDS or domain in _ALLOWED_EMAIL_DOMAINS:
            return match.group(0)
        if any(domain.endswith(sfx) for sfx in _ALLOWED_EMAIL_SUFFIXES):
            return match.group(0)
        return "<redacted_email>"

    text = _EMAIL_SCRUB_RE.sub(_replace_email, text)
    if max_chars > 8 and len(text) > max_chars:
        text = text[: max_chars - 3].rstrip(" ,;，；、") + "..."
    return text


def normalize_rule_key(rule_summary: str) -> str:
    """Create a deterministic normalized key from a concise rule summary."""
    folded = _WHITESPACE_RE.sub(" ", str(rule_summary or "").strip().casefold())
    cleaned = _NORM_KEY_STRIP_RE.sub(" ", folded)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()[:160]


def compute_instinct_id(
    *,
    polarity: str,
    domain_hint: str,
    rule_key_or_summary: str,
) -> str:
    """Compute deterministic content hash `inst-<sha256[:12]>`."""
    pol = str(polarity or "positive_co_creation").strip().casefold()
    dom = str(domain_hint or "general").strip().casefold() or "general"
    norm_key = normalize_rule_key(rule_key_or_summary)
    digest = hashlib.sha256(f"{pol}|{dom}|{norm_key}".encode("utf-8")).hexdigest()[:12]
    return f"inst-{digest}"


def _distinct_source_key(evidence_ref: str) -> str:
    """Extract canonical session/handoff identity from an evidence pointer."""
    raw = str(evidence_ref or "").strip()
    if not raw:
        return ""
    base = raw.split("#", 1)[0].split("(", 1)[0].strip()
    return base or raw


def _merge_evidence_refs(
    existing: Sequence[Any],
    incoming: Sequence[Any],
    *,
    compiled_terms: Sequence[re.Pattern[str]],
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*existing, *incoming]:
        cleaned = scrub_zero_pii_text(item, max_chars=120, compiled_terms=compiled_terms)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return merged


def _count_distinct_evidence_sources(evidence_refs: Sequence[str]) -> int:
    sources = {_distinct_source_key(ref) for ref in evidence_refs if _distinct_source_key(ref)}
    return len(sources)


def _atomic_write_jsonl_0600(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:
    """Atomically write JSONL records with `0700` parent dir and strict `0600` file mode."""
    target = path.expanduser()
    parent = target.parent
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(parent, 0o700)
    if not is_safe_local_dir(parent):
        raise OSError(f"unsafe local directory for instinct pool: {parent}")

    lines = [
        json.dumps(redact_payload(dict(rec)), ensure_ascii=False, sort_keys=True)
        for rec in records
    ]
    payload_text = ("\n".join(lines) + "\n") if lines else ""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload_text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
        os.chmod(target, 0o600)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return target


def read_raw_instincts(
    pool_path: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Read raw JSONL instinct records from disk; returns `[]` if absent."""
    target = resolve_instinct_pool_path(pool_path, env=env)
    if not target.is_file() or target.is_symlink():
        return []
    records: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and str(item.get("id") or "").strip():
            records.append(item)
    return records


def _apply_auto_expiry(records: list[dict[str, Any]], now_dt: datetime) -> int:
    """Mark `staging` / `ready_for_review` records as `expired` when `now_dt > expires_at`."""
    expired_now = 0
    now_iso = format_iso_utc(now_dt)
    for rec in records:
        status = str(rec.get("status") or "staging")
        if status not in {"staging", "ready_for_review"}:
            continue
        raw_exp = str(rec.get("expires_at") or "").strip()
        if not raw_exp:
            continue
        try:
            exp_dt = parse_iso_utc(raw_exp)
        except ValueError:
            continue
        if now_dt > exp_dt:
            rec["status"] = "expired"
            rec["updated_at"] = now_iso
            expired_now += 1
    return expired_now


def _infer_default_target_hint(domain_hint: str, raw_target_hint: str = "") -> str:
    cleaned = redact_text(str(raw_target_hint or "").strip())
    if cleaned:
        return cleaned
    dom = str(domain_hint or "general").strip().casefold()
    skills_dir = Path(__file__).resolve().parents[3]
    if dom and dom != "general" and (skills_dir / dom / "SKILL.md").is_file():
        refs_dir = skills_dir / dom / "references"
        md_refs = sorted(p.name for p in refs_dir.glob("*.md")) if refs_dir.is_dir() else []
        if md_refs:
            return f"skills/{dom}/references/{md_refs[0]}"
        return f"skills/{dom}/SKILL.md"
    return "skills/howto/references/how-to-nodes.md"


def upsert_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    pool_path: Path | str | None = None,
    now: str | datetime | None = None,
    manual_distill: bool = False,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Upsert harvested candidates into the 30-day `candidate-instincts.jsonl` pool."""
    target = resolve_instinct_pool_path(pool_path, env=env)
    now_dt = parse_iso_utc(now)
    now_iso = format_iso_utc(now_dt)
    expires_iso = format_iso_utc(now_dt + timedelta(days=INSTINCT_TTL_DAYS))
    compiled_terms = _load_zero_pii_scrubbers(env=env)

    existing_records = [dict(item) for item in read_raw_instincts(target, env=env)]
    auto_expired = _apply_auto_expiry(existing_records, now_dt)
    by_id: dict[str, dict[str, Any]] = {str(item["id"]): item for item in existing_records}
    order: list[str] = [str(item["id"]) for item in existing_records]

    created_ids: list[str] = []
    updated_ids: list[str] = []
    promoted_ids: list[str] = []
    touched_records: list[dict[str, Any]] = []

    for raw in candidates:
        polarity = str(raw.get("polarity") or "positive_co_creation").strip()
        if polarity not in VALID_POLARITIES:
            raise ValueError(f"invalid polarity: {polarity!r}")
        domain_hint = scrub_zero_pii_text(
            raw.get("domain_hint") or "general",
            max_chars=64,
            compiled_terms=compiled_terms,
        ) or "general"
        raw_evidence_input = raw.get("raw_evidence")
        raw_evidence = scrub_zero_pii_text(
            raw_evidence_input if raw_evidence_input is not None else raw.get("rule_summary") or "",
            max_chars=260,
            compiled_terms=compiled_terms,
        )
        rule_summary_source = raw.get("rule_summary") or raw_evidence
        if polarity == "positive_co_creation":
            rule_summary = distill_imperative_rule(
                rule_summary_source, use_jev=False, max_chars=220, compiled_terms=compiled_terms
            )
        else:
            rule_summary = scrub_zero_pii_text(rule_summary_source, max_chars=220, compiled_terms=compiled_terms)
        if not rule_summary:
            continue
        rule_key = str(raw.get("rule_key") or rule_summary)
        inst_id = str(raw.get("id") or "").strip() or compute_instinct_id(
            polarity=polarity,
            domain_hint=domain_hint,
            rule_key_or_summary=rule_key,
        )
        incoming_refs = raw.get("evidence_refs")
        refs_seq = incoming_refs if isinstance(incoming_refs, (list, tuple, set)) else ([incoming_refs] if incoming_refs else [])
        high_conf = bool(raw.get("high_confidence_explicit_ruling")) or bool(manual_distill)
        incoming_verdict = raw.get("sink_verdict") if isinstance(raw.get("sink_verdict"), Mapping) else None
        sanitized_verdict = redact_payload(dict(incoming_verdict)) if incoming_verdict is not None else None
        target_hint = scrub_zero_pii_text(
            _infer_default_target_hint(domain_hint, str(raw.get("target_hint") or "")),
            max_chars=160,
            compiled_terms=compiled_terms,
        )

        prev = by_id.get(inst_id)
        if prev is None:
            merged_refs = _merge_evidence_refs([], refs_seq, compiled_terms=compiled_terms)
            distinct_cnt = _count_distinct_evidence_sources(merged_refs)
            recurrence_count = max(int(raw.get("recurrence_count") or 0), distinct_cnt, 1)
            promote = high_conf or recurrence_count >= 2
            status = "ready_for_review" if promote else "staging"
            record: dict[str, Any] = {
                "id": inst_id,
                "created_at": now_iso,
                "updated_at": now_iso,
                "expires_at": expires_iso,
                "status": status,
                "polarity": polarity,
                "rule_summary": rule_summary,
                "raw_evidence": raw_evidence,
                "evidence_refs": merged_refs,
                "recurrence_count": recurrence_count,
                "domain_hint": domain_hint,
                "sink_verdict": sanitized_verdict,
                "target_hint": target_hint,
            }
            if raw.get("action_kind"):
                record["action_kind"] = str(raw["action_kind"]).strip()
            if raw.get("requires_owner_approval") is not None:
                record["requires_owner_approval"] = bool(raw["requires_owner_approval"])
            by_id[inst_id] = record
            order.append(inst_id)
            created_ids.append(inst_id)
            if status == "ready_for_review":
                promoted_ids.append(inst_id)
            touched_records.append(dict(record))
        else:
            prev_status = str(prev.get("status") or "staging")
            merged_refs = _merge_evidence_refs(
                prev.get("evidence_refs") or [],
                refs_seq,
                compiled_terms=compiled_terms,
            )
            distinct_cnt = _count_distinct_evidence_sources(merged_refs)
            recurrence_count = max(
                int(prev.get("recurrence_count") or 1),
                int(raw.get("recurrence_count") or 0),
                distinct_cnt,
                1,
            )
            prev["evidence_refs"] = merged_refs
            prev["recurrence_count"] = recurrence_count
            prev["updated_at"] = now_iso
            if raw_evidence and not prev.get("raw_evidence"):
                prev["raw_evidence"] = raw_evidence
            if sanitized_verdict is not None:
                prev["sink_verdict"] = sanitized_verdict
            if raw.get("action_kind"):
                prev["action_kind"] = str(raw["action_kind"]).strip()
            if raw.get("requires_owner_approval") is not None:
                prev["requires_owner_approval"] = bool(raw["requires_owner_approval"])
            if raw.get("target_hint"):
                prev["target_hint"] = target_hint
            if prev_status in {"staging", "expired"}:
                if prev_status == "expired":
                    prev["expires_at"] = expires_iso
                    prev["status"] = "staging"
                if high_conf or recurrence_count >= 2:
                    prev["status"] = "ready_for_review"
                    prev["expires_at"] = expires_iso
                    if prev_status != "ready_for_review":
                        promoted_ids.append(inst_id)
            elif prev_status == "ready_for_review":
                prev["expires_at"] = expires_iso
            updated_ids.append(inst_id)
            touched_records.append(dict(prev))

    final_records = [by_id[rid] for rid in order if rid in by_id]
    if not dry_run and (candidates or auto_expired > 0 or target.exists()):
        _atomic_write_jsonl_0600(target, final_records)

    status_counts: dict[str, int] = {st: 0 for st in sorted(VALID_STATUSES)}
    for rec in final_records:
        st = str(rec.get("status") or "staging")
        status_counts[st] = status_counts.get(st, 0) + 1

    return {
        "ok": True,
        "pool_path": redact_text(str(target)),
        "dry_run": bool(dry_run),
        "created_count": len(created_ids),
        "updated_count": len(updated_ids),
        "promoted_count": len(promoted_ids),
        "auto_expired_count": auto_expired,
        "created_ids": created_ids,
        "updated_ids": updated_ids,
        "promoted_ids": promoted_ids,
        "status_counts": status_counts,
        "records": touched_records,
    }


def prune_instincts(
    *,
    now: str | datetime | None = None,
    pool_path: Path | str | None = None,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Auto-expire stale (>30d) `staging` / `ready_for_review` records in `candidate-instincts.jsonl`."""
    target = resolve_instinct_pool_path(pool_path, env=env)
    now_dt = parse_iso_utc(now)
    records = [dict(item) for item in read_raw_instincts(target, env=env)]
    before_expired = {str(r["id"]) for r in records if r.get("status") == "expired"}
    expired_delta = _apply_auto_expiry(records, now_dt)
    newly_expired_ids = sorted(
        str(r["id"]) for r in records if r.get("status") == "expired" and str(r["id"]) not in before_expired
    )
    if not dry_run and (expired_delta > 0 or target.is_file()):
        _atomic_write_jsonl_0600(target, records)
    status_counts: dict[str, int] = {st: 0 for st in sorted(VALID_STATUSES)}
    for rec in records:
        st = str(rec.get("status") or "staging")
        status_counts[st] = status_counts.get(st, 0) + 1
    return {
        "ok": True,
        "subcommand": "instincts prune",
        "pool_path": redact_text(str(target)),
        "dry_run": bool(dry_run),
        "expired_now_count": expired_delta,
        "expired_ids": newly_expired_ids,
        "total_records": len(records),
        "status_counts": status_counts,
    }


def list_instincts(
    *,
    status: str | None = None,
    include_expired: bool = False,
    now: str | datetime | None = None,
    pool_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """List instincts from the pool (evaluating 30d expiry in-memory without mutating read-only callers)."""
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {sorted(VALID_STATUSES)}")
    target = resolve_instinct_pool_path(pool_path, env=env)
    now_dt = parse_iso_utc(now)
    records = [dict(item) for item in read_raw_instincts(target, env=env)]
    _apply_auto_expiry(records, now_dt)

    status_counts: dict[str, int] = {st: 0 for st in sorted(VALID_STATUSES)}
    for rec in records:
        st = str(rec.get("status") or "staging")
        status_counts[st] = status_counts.get(st, 0) + 1

    filtered: list[dict[str, Any]] = []
    for rec in records:
        st = str(rec.get("status") or "staging")
        if status is not None:
            if st != status:
                continue
        elif not include_expired and st == "expired":
            continue
        filtered.append(rec)

    filtered.sort(
        key=lambda item: (
            0 if item.get("status") == "ready_for_review" else 1,
            -int(item.get("recurrence_count") or 0),
            str(item.get("id") or ""),
        )
    )
    return {
        "ok": True,
        "subcommand": "instincts list",
        "pool_path": redact_text(str(target)),
        "exists": target.is_file(),
        "status_filter": status,
        "include_expired": bool(include_expired),
        "total_records": len(records),
        "count": len(filtered),
        "status_counts": status_counts,
        "items": filtered,
    }


def _parse_skill_sink_target(record: Mapping[str, Any]) -> tuple[str, str] | None:
    """Resolve `(skill_name, target_rel_file)` if `sink_verdict` or `target_hint` points to a skill package."""
    verdict = record.get("sink_verdict")
    candidates: list[str] = []
    if isinstance(verdict, Mapping):
        raw_tp = str(verdict.get("target_path") or "").strip()
        if raw_tp:
            candidates.append(raw_tp)
    raw_hint = str(record.get("target_hint") or "").strip()
    if raw_hint:
        candidates.append(raw_hint)

    skills_root = Path(__file__).resolve().parents[3]
    for raw in candidates:
        normalized = raw.replace("\\", "/").strip()
        match = _SKILL_TARGET_RE.search(normalized)
        if not match:
            continue
        skill = match.group("skill")
        rel = (match.group("rel") or "SKILL.md").strip("/")
        if not (skills_root / skill / "SKILL.md").is_file():
            continue
        if rel == "SKILL.md" or (rel.startswith("references/") and rel.endswith(".md")):
            return (skill, rel)
    dom = str(record.get("domain_hint") or "").strip().casefold()
    if dom and (skills_root / dom / "SKILL.md").is_file():
        refs_dir = skills_root / dom / "references"
        md_refs = sorted(p.name for p in refs_dir.glob("*.md")) if refs_dir.is_dir() else []
        if md_refs:
            return (dom, f"references/{md_refs[0]}")
        return (dom, "SKILL.md")
    return None


def build_sink_rule_command(
    record: Mapping[str, Any],
    *,
    skill_contract_script: Path | None = None,
    use_jev: bool = False,
    jev_rewriter: Callable[[str], Any] | None = None,
    mock_jev_response: Any = None,
    env: Mapping[str, str] | None = None,
) -> list[str] | None:
    """Construct `skill_contract.py sink-rule` command argv with a clean imperative bullet (no machine ID prefix)."""
    parsed = _parse_skill_sink_target(record)
    if parsed is None:
        return None
    skill, target_file = parsed
    script = skill_contract_script or (
        Path(__file__).resolve().parents[3] / "skill-contract" / "scripts" / "skill_contract.py"
    )
    raw_source = record.get("rule_summary") or record.get("raw_evidence") or ""
    imperative_rule = distill_imperative_rule(
        raw_source,
        use_jev=use_jev,
        max_chars=220,
        env=env,
        jev_rewriter=jev_rewriter,
        mock_jev_response=mock_jev_response,
    )
    if not imperative_rule:
        return None
    bullet = f"- {imperative_rule}"
    return [
        sys.executable,
        str(script),
        "sink-rule",
        "--skill",
        skill,
        "--kind",
        "mental-model",
        "--target-file",
        target_file,
        "--value",
        bullet,
        "--json",
    ]


def transition_instinct(
    instinct_id: str,
    *,
    action: str,
    now: str | datetime | None = None,
    pool_path: Path | str | None = None,
    auto_sink: bool = True,
    dry_run: bool = False,
    use_jev: bool = True,
    jev_rewriter: Callable[[str], Any] | None = None,
    mock_jev_response: Any = None,
    sink_cli_runner: Callable[[list[str]], Mapping[str, Any]] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Approve or reject an instinct by ID, distilling to imperative spec style before `skill_contract.py sink-rule`."""
    act = str(action or "").strip().lower()
    if act not in {"approve", "reject"}:
        raise ValueError(f"unsupported transition action: {action!r} (expected 'approve' or 'reject')")
    clean_id = str(instinct_id or "").strip()
    if not clean_id:
        raise ValueError("instinct_id is required")

    target = resolve_instinct_pool_path(pool_path, env=env)
    if not target.is_file():
        raise ValueError(f"instinct pool not found: {redact_text(str(target))}")

    now_dt = parse_iso_utc(now)
    now_iso = format_iso_utc(now_dt)
    records = [dict(item) for item in read_raw_instincts(target, env=env)]
    _apply_auto_expiry(records, now_dt)

    matched: dict[str, Any] | None = None
    for rec in records:
        if str(rec.get("id") or "") == clean_id:
            matched = rec
            break
    if matched is None:
        raise ValueError(f"instinct id not found: {clean_id}")

    previous_status = str(matched.get("status") or "staging")
    new_status = "approved" if act == "approve" else "rejected"
    matched["status"] = new_status
    matched["updated_at"] = now_iso

    sink_cmd: list[str] | None = None
    if act == "approve":
        distilled_rule = distill_imperative_rule(
            matched.get("raw_evidence") or matched.get("rule_summary") or "",
            use_jev=use_jev,
            max_chars=220,
            env=env,
            jev_rewriter=jev_rewriter,
            mock_jev_response=mock_jev_response,
        )
        if distilled_rule:
            matched["rule_summary"] = distilled_rule
        sink_cmd = build_sink_rule_command(matched, use_jev=False, env=env)
    sink_result: dict[str, Any] | None = None
    if act == "approve":
        if not auto_sink or dry_run:
            sink_result = {
                "invoked": False,
                "reason": "dry_run" if dry_run else "no_sink_requested",
                "instinct_id": clean_id,
                "command": [redact_text(tok) for tok in sink_cmd] if sink_cmd else None,
            }
        elif sink_cmd is None:
            sink_result = {
                "invoked": False,
                "reason": "non_skill_target_hint",
                "instinct_id": clean_id,
                "target_hint": matched.get("target_hint"),
            }
        elif sink_cli_runner is not None:
            raw_res = dict(sink_cli_runner(sink_cmd))
            sink_result = {"invoked": True, "instinct_id": clean_id, **redact_payload(raw_res)}
        else:
            proc = subprocess.run(
                sink_cmd,
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            sink_result = {
                "invoked": True,
                "instinct_id": clean_id,
                "returncode": proc.returncode,
                "ok": proc.returncode == 0,
                "command": [redact_text(tok) for tok in sink_cmd],
                "stdout": redact_text(proc.stdout.strip()[:500]),
                "stderr": redact_text(proc.stderr.strip()[:500]),
            }
        matched["sink_receipt"] = {
            "instinct_id": clean_id,
            "sunk_at": now_iso,
            "invoked": bool(sink_result.get("invoked")),
            "ok": sink_result.get("ok"),
        }

    if not dry_run:
        _atomic_write_jsonl_0600(target, records)

    return {
        "ok": True,
        "subcommand": f"instincts {act}",
        "id": clean_id,
        "previous_status": previous_status,
        "status": new_status,
        "dry_run": bool(dry_run),
        "pool_path": redact_text(str(target)),
        "record": dict(matched),
        "sink_result": sink_result,
    }


__all__ = [
    "DEFAULT_INSTINCT_POOL_PATH",
    "INSTINCT_POOL_ENV_VAR",
    "INSTINCT_TTL_DAYS",
    "VALID_POLARITIES",
    "VALID_STATUSES",
    "WHOLE_SKILL_APPROVAL_TIERS",
    "build_sink_rule_command",
    "compute_instinct_id",
    "distill_imperative_rule",
    "format_iso_utc",
    "is_valid_imperative_rule",
    "list_instincts",
    "normalize_rule_key",
    "parse_iso_utc",
    "prune_instincts",
    "read_raw_instincts",
    "requires_owner_approval_card",
    "resolve_instinct_pool_path",
    "scrub_zero_pii_text",
    "transition_instinct",
    "upsert_candidates",
]
