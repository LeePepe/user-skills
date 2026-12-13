"""Multi-surface incremental Positive Co-Creation & Repeated Improvisation Harvester."""
from __future__ import annotations

from collections import defaultdict
import contextlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from skill_runtime.cli_contract import redact_payload, redact_text
from skill_runtime.fs_guard import atomic_write_json

from .handoff_distill import _classify
from .harvester_sources import (
    distill_sentence_from_texts,
    infer_domain_hint,
    scan_aidata_prompt_dbs,
    scan_copilot_sessions,
    scan_pi_sessions,
)
from .instinct_pool import (
    _load_zero_pii_scrubbers,
    compute_instinct_id,
    distill_imperative_rule,
    resolve_instinct_pool_path,
    upsert_candidates,
)

DEFAULT_WATERMARK_PATH = Path("~/.local/state/skill-retro/harvester-watermark.json")
WATERMARK_ENV_VAR = "SKILL_RETRO_HARVESTER_WATERMARK_PATH"
DEFAULT_PI_SESSIONS_DIR = Path("~/Library/Application Support/CindyGlobal/pi-agent-home/sessions")
DEFAULT_COPILOT_DIR = Path("~/.copilot/session-state")
# Retained as a CLI/API compatibility symbol; aidata is opt-in and has no default source.
DEFAULT_AIDATA_CLEAN_DIR: Path | None = None
DEFAULT_HANDOFF_ROOT = Path("~/Development/handoff")
WATERMARK_SCHEMA_VERSION = 1

_HANDOFF_RULE_LINE_RE = re.compile(
    r"(?:铁律|严禁|\bMUST\s+NOT\b|\bNEVER\b|\bRedlines?\b|\bHard\s+Guardrails?\b|\bIron\s+Laws?\b"
    r"|拍板|以后都按|定死|演进方向|\bCrystallization\b)",
    re.I,
)


def resolve_watermark_path(
    watermark_file: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    if watermark_file is not None and str(watermark_file).strip():
        return Path(watermark_file).expanduser()
    environ = os.environ if env is None else env
    raw_env = str(environ.get(WATERMARK_ENV_VAR) or "").strip()
    if raw_env:
        return Path(raw_env).expanduser()
    return DEFAULT_WATERMARK_PATH.expanduser()


def _load_watermark(path: Path) -> dict[str, dict[str, str]]:
    empty = {"pi": {}, "copilot": {}, "aidata": {}, "handoff": {}}
    if not path.is_file() or path.is_symlink():
        return empty
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(doc, Mapping) or doc.get("schema_version") != WATERMARK_SCHEMA_VERSION:
        return empty
    surfaces = doc.get("surfaces")
    if not isinstance(surfaces, Mapping):
        return empty
    out: dict[str, dict[str, str]] = {}
    for key in ("pi", "copilot", "aidata", "handoff"):
        sub = surfaces.get(key)
        out[key] = {str(k): str(v) for k, v in sub.items()} if isinstance(sub, Mapping) else {}
    return out


def _save_watermark(path: Path, surfaces: Mapping[str, Mapping[str, str]]) -> None:
    target = path.expanduser()
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(target.parent, 0o700)
    payload = {
        "schema_version": WATERMARK_SCHEMA_VERSION,
        "surfaces": redact_payload({k: dict(v) for k, v in surfaces.items()}),
    }
    atomic_write_json(target, payload)
    with contextlib.suppress(OSError):
        os.chmod(target, 0o600)


def _goal_dir_sig(goal_dir: Path) -> str | None:
    try:
        if not goal_dir.is_dir() or goal_dir.is_symlink():
            return None
        max_mtime = goal_dir.stat().st_mtime_ns
        total_size = 0
        file_count = 0
        for child in goal_dir.rglob("*"):
            if child.is_symlink():
                continue
            cst = child.stat()
            if cst.st_mtime_ns > max_mtime:
                max_mtime = cst.st_mtime_ns
            if child.is_file():
                total_size += cst.st_size
                file_count += 1
        return f"{max_mtime}:{file_count}:{total_size}"
    except OSError:
        return None


def _scan_tier_a_handoffs(
    handoff_root: Path,
    prev_wm: Mapping[str, str],
    *,
    force: bool,
    compiled_terms: Sequence[re.Pattern[str]],
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, int]]:
    """Scan completed/crystallized `tier_a` handoffs for positive co-creation rulings."""
    pos_candidates: list[dict[str, Any]] = []
    next_wm = dict(prev_wm)
    stats = {"scanned": 0, "skipped_watermark": 0, "tier_a_matched": 0}

    base = handoff_root.expanduser()
    if not base.exists() or not base.is_dir():
        return (pos_candidates, next_wm, stats)

    try:
        goals = sorted(
            p
            for p in base.iterdir()
            if p.is_dir() and not p.is_symlink() and not p.name.startswith((".", "_")) and p.name != "briefs"
        )
    except OSError:
        return (pos_candidates, next_wm, stats)

    for goal in goals:
        sig = _goal_dir_sig(goal)
        if sig is None:
            continue
        if not force and prev_wm.get(goal.name) == sig:
            stats["skipped_watermark"] += 1
            continue
        next_wm[goal.name] = sig
        stats["scanned"] += 1

        try:
            info = _classify(goal)
        except OSError:
            continue
        if info.get("tier") != "tier_a":
            continue
        stats["tier_a_matched"] += 1

        doc_sources: list[tuple[str, str]] = []
        for rel_name in ("spec.md", "design.md"):
            fp = goal / rel_name
            if fp.is_file() and not fp.is_symlink():
                with contextlib.suppress(OSError):
                    doc_sources.append((rel_name.removesuffix(".md"), fp.read_text(encoding="utf-8", errors="replace")))
        rec_dir = goal / "receipts"
        if rec_dir.is_dir() and not rec_dir.is_symlink():
            for rp in sorted(rec_dir.glob("*.md")):
                if rp.is_file() and not rp.is_symlink():
                    with contextlib.suppress(OSError):
                        doc_sources.append((f"receipts/{rp.stem}", rp.read_text(encoding="utf-8", errors="replace")))

        for doc_tag, body in doc_sources:
            raw_evidence, explicit = distill_sentence_from_texts(
                [body],
                pattern=_HANDOFF_RULE_LINE_RE,
                compiled_terms=compiled_terms,
            )
            if raw_evidence:
                rule_summary = distill_imperative_rule(
                    raw_evidence,
                    use_jev=False,
                    compiled_terms=compiled_terms,
                )
                if not rule_summary:
                    continue
                dom = infer_domain_hint(body, goal.name)
                pos_candidates.append(
                    {
                        "polarity": "positive_co_creation",
                        "raw_evidence": raw_evidence,
                        "rule_summary": rule_summary,
                        "evidence_refs": [f"handoff:{goal.name}#{doc_tag}"],
                        "domain_hint": dom,
                        "high_confidence_explicit_ruling": bool(
                            explicit or "positive_co_creation_crystallization" in info.get("architecture_signals", [])
                        ),
                    }
                )
                break

    return (pos_candidates, next_wm, stats)


def harvest_positive_discussions(
    *,
    handoff_root: Path | str | None = None,
    sessions_dir: Path | str | None = None,
    copilot_dir: Path | str | None = None,
    aidata_dir: Path | str | None = None,
    pool_path: Path | str | None = None,
    watermark_file: Path | str | None = None,
    dry_run: bool = False,
    manual_distill: bool = False,
    force: bool = False,
    max_sessions: int = 80,
    now: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Incrementally harvest Path A (`positive_co_creation`) and Path B (`repeated_improvisation`) candidates."""
    wm_path = resolve_watermark_path(watermark_file, env=env)
    resolved_pool = resolve_instinct_pool_path(pool_path, env=env)
    prev_surfaces = _load_watermark(wm_path)
    compiled_terms = _load_zero_pii_scrubbers(env=env)

    pi_root = Path(sessions_dir).expanduser() if sessions_dir is not None else DEFAULT_PI_SESSIONS_DIR.expanduser()
    cop_root = Path(copilot_dir).expanduser() if copilot_dir is not None else DEFAULT_COPILOT_DIR.expanduser()
    aid_root = Path(aidata_dir).expanduser() if aidata_dir is not None else None
    ho_root = Path(handoff_root).expanduser() if handoff_root is not None else DEFAULT_HANDOFF_ROOT.expanduser()

    pi_pos, pi_bare, next_pi_wm, pi_stats = scan_pi_sessions(
        pi_root, prev_surfaces["pi"], force=force, max_sessions=max_sessions, compiled_terms=compiled_terms
    )
    cop_pos, cop_bare, next_cop_wm, cop_stats = scan_copilot_sessions(
        cop_root, prev_surfaces["copilot"], force=force, max_sessions=max_sessions, compiled_terms=compiled_terms
    )
    aid_pos, aid_bare, next_aid_wm, aid_stats = scan_aidata_prompt_dbs(
        aid_root, prev_surfaces["aidata"], force=force, max_sessions=max_sessions, compiled_terms=compiled_terms
    )
    ho_pos, next_ho_wm, ho_stats = _scan_tier_a_handoffs(
        ho_root, prev_surfaces["handoff"], force=force, compiled_terms=compiled_terms
    )

    merged_by_id: dict[str, dict[str, Any]] = {}
    for cand in [*ho_pos, *pi_pos, *cop_pos, *aid_pos]:
        cid = compute_instinct_id(
            polarity="positive_co_creation",
            domain_hint=str(cand.get("domain_hint") or "general"),
            rule_key_or_summary=str(cand.get("rule_summary") or ""),
        )
        existing = merged_by_id.get(cid)
        if existing is None:
            merged_by_id[cid] = {**cand, "id": cid}
        else:
            refs = list(existing.get("evidence_refs") or [])
            for ref in cand.get("evidence_refs") or []:
                if ref not in refs:
                    refs.append(ref)
            existing["evidence_refs"] = refs
            if not existing.get("raw_evidence") and cand.get("raw_evidence"):
                existing["raw_evidence"] = cand["raw_evidence"]
            existing["high_confidence_explicit_ruling"] = bool(
                existing.get("high_confidence_explicit_ruling") or cand.get("high_confidence_explicit_ruling")
            )

    bare_by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in [*pi_bare, *cop_bare, *aid_bare]:
        bare_by_topic[str(item["topic_key"])].append(item)

    path_b_count = 0
    for topic_key, occurrences in sorted(bare_by_topic.items()):
        distinct_refs: list[str] = []
        for occ in occurrences:
            ref = str(occ["evidence_ref"])
            if ref not in distinct_refs:
                distinct_refs.append(ref)
        if len(distinct_refs) < 2:
            continue
        sample = occurrences[0]
        cid = compute_instinct_id(
            polarity="repeated_improvisation",
            domain_hint=str(sample["domain_hint"]),
            rule_key_or_summary=topic_key,
        )
        merged_by_id[cid] = {
            "id": cid,
            "polarity": "repeated_improvisation",
            "rule_key": topic_key,
            "rule_summary": str(sample["rule_summary"]),
            "evidence_refs": distinct_refs,
            "recurrence_count": len(distinct_refs),
            "domain_hint": str(sample["domain_hint"]),
            "high_confidence_explicit_ruling": False,
        }
        path_b_count += 1

    harvested_list = list(merged_by_id.values())
    pool_result = upsert_candidates(
        harvested_list,
        pool_path=resolved_pool,
        now=now,
        manual_distill=manual_distill,
        dry_run=dry_run,
        env=env,
    )

    if not dry_run:
        _save_watermark(
            wm_path,
            {
                "pi": next_pi_wm,
                "copilot": next_cop_wm,
                "aidata": next_aid_wm,
                "handoff": next_ho_wm,
            },
        )

    return redact_payload(
        {
            "ok": True,
            "subcommand": "harvest-positive",
            "dry_run": bool(dry_run),
            "distill_mode": bool(manual_distill),
            "watermark_file": redact_text(str(wm_path)),
            "pool_path": redact_text(str(resolved_pool)),
            "surfaces": {
                "pi_sessions": pi_stats,
                "copilot_sessions": cop_stats,
                "aidata_prompt_dbs": aid_stats,
                "handoff_tier_a": ho_stats,
            },
            "harvested_counts": {
                "total": len(harvested_list),
                "positive_co_creation": len(harvested_list) - path_b_count,
                "repeated_improvisation": path_b_count,
            },
            "candidates": pool_result["records"],
            "pool_upsert": {
                key: pool_result[key]
                for key in (
                    "created_count",
                    "updated_count",
                    "promoted_count",
                    "auto_expired_count",
                    "status_counts",
                )
            },
        }
    )


__all__ = [
    "DEFAULT_AIDATA_CLEAN_DIR",
    "DEFAULT_COPILOT_DIR",
    "DEFAULT_HANDOFF_ROOT",
    "DEFAULT_PI_SESSIONS_DIR",
    "DEFAULT_WATERMARK_PATH",
    "WATERMARK_ENV_VAR",
    "harvest_positive_discussions",
    "resolve_watermark_path",
]
