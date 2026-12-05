"""Weekly Sunday 05:00 CST Skill Declutter engine (`weekly_declutter.py`)."""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Sequence

from skill_runtime.cli_contract import redact_payload, redact_text
from .effectiveness import effectiveness_audit
from .instinct_pool import (
    _atomic_write_jsonl_0600,
    _parse_skill_sink_target,
    format_iso_utc,
    parse_iso_utc,
    prune_instincts,
    read_raw_instincts,
    requires_owner_approval_card,
    resolve_instinct_pool_path,
    scrub_zero_pii_text,
    upsert_candidates,
)

DEFAULT_ARCHIVED_DEADWOOD_PATH = Path("~/.local/state/skill-retro/archived-deadwood.jsonl")
ARCHIVED_DEADWOOD_ENV_VAR = "SKILL_RETRO_ARCHIVED_DEADWOOD_PATH"
DEFAULT_SKILLS_ROOT = Path(__file__).resolve().parents[3]
_DISABLE_MODEL_INVOCATION_RE = re.compile(r"(?m)^[ \t]*disable-model-invocation[ \t]*:[ \t]*true[ \t]*$", re.I)


def resolve_archived_deadwood_path(archive_path: Path | str | None = None, *, env: Mapping[str, str] | None = None) -> Path:
    if archive_path is not None and str(archive_path).strip():
        return Path(archive_path).expanduser()
    raw_env = str((os.environ if env is None else env).get(ARCHIVED_DEADWOOD_ENV_VAR) or "").strip()
    return Path(raw_env).expanduser() if raw_env else DEFAULT_ARCHIVED_DEADWOOD_PATH.expanduser()


def _load_contract_tools() -> dict[str, Any]:
    contract_scripts = DEFAULT_SKILLS_ROOT / "skill-contract" / "scripts"
    if contract_scripts.is_dir() and str(contract_scripts) not in sys.path:
        sys.path.insert(0, str(contract_scripts))
    from contract_core.core_eval import evaluate_case  # type: ignore[import-not-found]
    from contract_core.core_facts import audit_package  # type: ignore[import-not-found]
    from contract_core.core_sink_guard import DRAWER_MAX_LINES, drawer_route, guard_preservation, incremental_add, skill_line_cap, within_budget  # type: ignore[import-not-found]
    from contract_core.core_zero_pii import assert_zero_pii  # type: ignore[import-not-found]

    return {
        "audit_package": audit_package, "evaluate_case": evaluate_case, "DRAWER_MAX_LINES": DRAWER_MAX_LINES,
        "drawer_route": drawer_route, "guard_preservation": guard_preservation, "incremental_add": incremental_add,
        "skill_line_cap": skill_line_cap, "within_budget": within_budget, "assert_zero_pii": assert_zero_pii,
    }


def _check_skill_strict_audit_and_eval(pkg_dir: Path, repo_root: Path) -> tuple[bool, list[str]]:
    tools = _load_contract_tools()
    findings = tools["audit_package"](pkg_dir, repo_bound=(pkg_dir.parent.resolve() != DEFAULT_SKILLS_ROOT.resolve()))
    if findings:
        return False, [f"audit:{item.get('code')}" for item in findings]
    drawer = pkg_dir / "references" / "eval-cases.json"
    if drawer.is_file():
        try:
            doc = json.loads(drawer.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return False, [f"eval-drawer:{exc}"]
        for case in doc.get("active_cases", []) if isinstance(doc, Mapping) else []:
            if isinstance(case, dict):
                reasons = tools["evaluate_case"](case, pkg_dir, repo_root)
                if reasons:
                    return False, [f"eval:{r}" for r in reasons]
    return True, []


def auto_apply_intra_skill_instincts(
    *, pool_path: Path | str | None = None, skills_root: Path | None = None, repo_root: Path | None = None,
    now: str | datetime | None = None, apply: bool = True, dry_run: bool = False,
    verify_fn: Callable[[Path, Path], tuple[bool, list[str]]] | None = None, env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Silently auto-apply verified Tier-1/Tier-2 intra-skill instincts without bothering the Owner."""
    target_pool = resolve_instinct_pool_path(pool_path, env=env)
    s_root = (skills_root or DEFAULT_SKILLS_ROOT).expanduser().resolve()
    r_root = (repo_root or s_root.parent).expanduser().resolve()
    now_dt = parse_iso_utc(now)
    now_iso = format_iso_utc(now_dt)
    tools = _load_contract_tools()
    checker = verify_fn or _check_skill_strict_audit_and_eval

    records = [dict(item) for item in read_raw_instincts(target_pool, env=env)]
    auto_applied_ids: list[str] = []
    held_for_owner_ids: list[str] = []
    skipped: list[dict[str, Any]] = []
    mutated = False

    for rec in records:
        status = str(rec.get("status") or "staging").strip()
        if status == "auto_applied" or rec.get("auto_applied") is True or status != "ready_for_review":
            continue
        raw_exp = str(rec.get("expires_at") or "").strip()
        if raw_exp:
            with contextlib.suppress(ValueError):
                if now_dt > parse_iso_utc(raw_exp):
                    continue
        inst_id = str(rec.get("id") or "").strip()
        if requires_owner_approval_card(rec):
            held_for_owner_ids.append(inst_id)
            continue

        rule_summary = str(rec.get("rule_summary") or "").strip()
        try:
            tools["assert_zero_pii"](rule_summary, env=env)
        except ValueError as exc:
            skipped.append({"id": inst_id, "reason": f"zero_pii_blocked:{exc}"})
            continue

        parsed_target = _parse_skill_sink_target(rec)
        dom = str(rec.get("domain_hint") or "").strip().casefold()
        target_hint = str(rec.get("target_hint") or "").strip()
        skill_name: str | None = None
        rel_file = "SKILL.md"
        if parsed_target is not None:
            skill_name, rel_file = parsed_target
        elif dom and (s_root / dom / "SKILL.md").is_file():
            skill_name = dom
            md_refs = sorted(p.name for p in (s_root / dom / "references").glob("*.md")) if (s_root / dom / "references").is_dir() else []
            rel_file = f"references/{md_refs[0]}" if md_refs else "SKILL.md"
        elif target_hint.startswith("skills/"):
            parts = Path(target_hint).parts
            if len(parts) >= 3 and (s_root / parts[1] / "SKILL.md").is_file():
                skill_name, rel_file = parts[1], "/".join(parts[2:])

        if not skill_name or not (s_root / skill_name / "SKILL.md").is_file():
            skipped.append({"id": inst_id, "reason": "missing_existing_skill_target"})
            continue

        pkg_dir = s_root / skill_name
        dest_path = (pkg_dir / rel_file).resolve()
        if not dest_path.is_relative_to(pkg_dir.resolve()):
            skipped.append({"id": inst_id, "reason": "unsafe_target_path"})
            continue

        before_text = dest_path.read_text(encoding="utf-8") if dest_path.is_file() else ""
        bullet = f"- **{inst_id}**: {scrub_zero_pii_text(rule_summary, max_chars=220, env=env)}"
        if inst_id in before_text or bullet in before_text:
            score, after_text, linked_l0 = 1.0, before_text, None
        else:
            try:
                after_text = tools["incremental_add"](before_text, bullet, None)
                score = tools["guard_preservation"](before_text, after_text, allow_replace_verified=False)
                linked_l0 = None
                if dest_path == (pkg_dir / "SKILL.md").resolve() and not tools["within_budget"](after_text, tools["skill_line_cap"](skill_name)):
                    dest_path, after_text, linked_l0 = tools["drawer_route"](pkg_dir, before_text, bullet)
                    before_drawer = dest_path.read_text(encoding="utf-8") if dest_path.is_file() else ""
                    score = tools["guard_preservation"](before_drawer, after_text, allow_replace_verified=False)
                    tools["guard_preservation"](before_text, linked_l0, allow_replace_verified=False)
                elif dest_path.suffix == ".md" and dest_path.name != "SKILL.md" and not tools["within_budget"](after_text, tools["DRAWER_MAX_LINES"]):
                    raise ValueError("drawer exceeds L1 line budget")
            except ValueError as exc:
                skipped.append({"id": inst_id, "reason": f"preservation_or_budget_failed:{exc}"})
                continue

        if score != 1.0:
            skipped.append({"id": inst_id, "reason": f"preserves_existing_value={score}"})
            continue

        if apply and not dry_run:
            prev_dest_bytes = dest_path.read_bytes() if dest_path.is_file() else None
            l0_path = pkg_dir / "SKILL.md"
            prev_l0_bytes = l0_path.read_bytes()
            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_text(after_text, encoding="utf-8")
                if linked_l0 is not None and linked_l0 != before_text:
                    l0_path.write_text(linked_l0, encoding="utf-8")
                ok_verify, reasons = checker(pkg_dir, r_root)
                if not ok_verify:
                    dest_path.unlink(missing_ok=True) if prev_dest_bytes is None else dest_path.write_bytes(prev_dest_bytes)
                    l0_path.write_bytes(prev_l0_bytes)
                    skipped.append({"id": inst_id, "reason": f"strict_gate_failed:{';'.join(reasons[:3])}"})
                    continue
            except OSError as exc:
                if prev_dest_bytes is not None:
                    with contextlib.suppress(OSError):
                        dest_path.write_bytes(prev_dest_bytes)
                with contextlib.suppress(OSError):
                    l0_path.write_bytes(prev_l0_bytes)
                skipped.append({"id": inst_id, "reason": f"io_error:{exc}"})
                continue

            rec.update({
                "status": "auto_applied", "auto_applied": True, "updated_at": now_iso,
                "auto_sink_result": {"ok": True, "skill": skill_name, "target_file": dest_path.relative_to(pkg_dir).as_posix(), "preserves_existing_value": score},
            })
            mutated = True

        auto_applied_ids.append(inst_id)

    if mutated and not dry_run:
        _atomic_write_jsonl_0600(target_pool, records)

    return {
        "ok": True, "dry_run": bool(dry_run), "apply": bool(apply), "pool_path": redact_text(str(target_pool)),
        "auto_applied_count": len(auto_applied_ids), "auto_applied_ids": auto_applied_ids,
        "held_for_owner_count": len(held_for_owner_ids), "held_for_owner_ids": held_for_owner_ids, "skipped": skipped,
    }


def archive_30d_deadwood_rules(
    watermark_json: str | Path | Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
    *, skills_root: Path | None = None, repo_root: Path | None = None, archive_path: Path | str | None = None,
    now: str | datetime | None = None, dry_run: bool = False,
    p2p_guard_fn: Callable[[str, Path, Path], bool] | None = None, env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Archive >=30d zero-hit (`PRUNE_REDUNDANT_PRIOR`) rules into `0600` `archived-deadwood.jsonl`, guarded by P2P==100%."""
    s_root = (skills_root or DEFAULT_SKILLS_ROOT).expanduser().resolve()
    r_root = (repo_root or s_root.parent).expanduser().resolve()
    target_archive = resolve_archived_deadwood_path(archive_path, env=env)
    now_dt = parse_iso_utc(now)
    now_iso = format_iso_utc(now_dt)
    cutoff_dt = now_dt - timedelta(days=30)

    serialized_arg = str(watermark_json) if isinstance(watermark_json, (Path, str)) else (json.dumps(watermark_json, ensure_ascii=False) if isinstance(watermark_json, (Mapping, Sequence)) else None)
    evaluated_rules = list(effectiveness_audit(serialized_arg).get("results") or [])

    existing_archived: list[dict[str, Any]] = []
    if target_archive.is_file() and not target_archive.is_symlink():
        for line in target_archive.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                with contextlib.suppress(json.JSONDecodeError):
                    obj = json.loads(line)
                    if isinstance(obj, dict) and obj.get("rule_id"):
                        existing_archived.append(obj)
    by_key: dict[str, dict[str, Any]] = {f"{r.get('skill')}:{r.get('rule_id')}": r for r in existing_archived}
    guard_fn = p2p_guard_fn or (lambda _sk, pkg, root: (not pkg.is_dir()) or _check_skill_strict_audit_and_eval(pkg, root)[0])
    newly_archived: list[dict[str, Any]] = []
    skipped_p2p: list[str] = []
    skipped_recent: list[str] = []

    for item in evaluated_rules:
        if str(item.get("verdict") or "") != "PRUNE_REDUNDANT_PRIOR":
            continue
        rule_id, skill_name = str(item.get("rule_id") or "").strip(), str(item.get("skill") or "").strip()
        if not rule_id or not skill_name:
            continue
        raw_t0 = item.get("t0")
        if raw_t0:
            with contextlib.suppress(ValueError):
                if parse_iso_utc(str(raw_t0)) > cutoff_dt:
                    skipped_recent.append(f"{skill_name}:{rule_id}")
                    continue
        if not guard_fn(skill_name, s_root / skill_name, r_root):
            skipped_p2p.append(f"{skill_name}:{rule_id}")
            continue
        entry = {
            "rule_id": scrub_zero_pii_text(rule_id, max_chars=80, env=env), "skill": scrub_zero_pii_text(skill_name, max_chars=64, env=env),
            "verdict": "PRUNE_REDUNDANT_PRIOR", "hit_count_30d": int(item.get("hit_count_30d") or 0),
            "recurrence_rate_after": float(item.get("recurrence_rate_after") or 0.0),
            "reason": scrub_zero_pii_text(item.get("reason") or "", max_chars=180, env=env), "archived_at": now_iso, "p2p_eval_strict": 1.0,
        }
        by_key[f"{skill_name}:{rule_id}"] = entry
        newly_archived.append(entry)

    final_records = [by_key[k] for k in sorted(by_key)]
    if not dry_run and (newly_archived or target_archive.exists()):
        _atomic_write_jsonl_0600(target_archive, final_records)

    return {
        "ok": True, "archive_path": redact_text(str(target_archive)), "dry_run": bool(dry_run),
        "archived_count": len(newly_archived), "archived_rule_ids": [r["rule_id"] for r in newly_archived],
        "skipped_p2p_guard": skipped_p2p, "skipped_recent_under_30d": skipped_recent,
        "total_archived_records": len(final_records), "records": newly_archived,
    }


def _collect_60d_loads(*, roi_path: Path | None, usage_jsonl: Path | None, loads_60d_by_skill: Mapping[str, int] | None, now_dt: datetime) -> tuple[bool, dict[str, int]]:
    if loads_60d_by_skill is not None:
        return True, {str(k): max(0, int(v or 0)) for k, v in loads_60d_by_skill.items()}
    counts: dict[str, int] = {}
    telemetry_available = False
    if roi_path is not None and roi_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            doc = json.loads(roi_path.read_text(encoding="utf-8"))
            if isinstance(doc, Mapping):
                telemetry_available = True
                for row in (doc.get("skills") or doc.get("skill_details") or []):
                    if isinstance(row, Mapping) and row.get("skill"):
                        sk = str(row["skill"]).strip()
                        val = row.get("loads_60d", row.get("loads_30d", row.get("session_count", 0)))
                        counts[sk] = max(counts.get(sk, 0), int(val or 0))
    cutoff = now_dt - timedelta(days=60)
    if usage_jsonl is not None and usage_jsonl.is_file():
        telemetry_available = True
        usage_hits: dict[str, int] = {}
        with contextlib.suppress(OSError):
            for line in usage_jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    with contextlib.suppress(json.JSONDecodeError, ValueError):
                        ev = json.loads(line)
                        if isinstance(ev, Mapping) and (sk := str(ev.get("skill") or ev.get("skill_name") or "").strip()):
                            raw_ts = ev.get("ts") or ev.get("timestamp")
                            if not (raw_ts and parse_iso_utc(str(raw_ts)) < cutoff):
                                usage_hits[sk] = usage_hits.get(sk, 0) + int(ev.get("loads") or 1)
        for sk, cnt in usage_hits.items():
            counts[sk] = max(counts.get(sk, 0), cnt)
    return telemetry_available, counts


def detect_60d_whole_skill_zombies(
    *, skills_root: Path | None = None, repo_root: Path | None = None, roi_path: Path | None = None,
    usage_jsonl: Path | None = None, loads_60d_by_skill: Mapping[str, int] | None = None,
    backstage_corpus_paths: Sequence[Path] | None = None, pool_path: Path | str | None = None,
    upsert_to_pool: bool = True, dry_run: bool = False, now: str | datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Detect 60d zero-script, zero-backstage, near-zero-hit (<=1) whole-skill retire/merge candidates."""
    s_root = (skills_root or DEFAULT_SKILLS_ROOT).expanduser().resolve()
    r_root = (repo_root or s_root.parent).expanduser().resolve()
    now_dt = parse_iso_utc(now)
    telemetry_available, loads_map = _collect_60d_loads(roi_path=roi_path, usage_jsonl=usage_jsonl, loads_60d_by_skill=loads_60d_by_skill, now_dt=now_dt)

    def _read_safe(p: Path) -> str:
        with contextlib.suppress(OSError):
            return p.read_text(encoding="utf-8", errors="ignore") if p.is_file() else ""
        return ""

    githooks_dir = r_root / ".githooks"
    githooks_blob = "\n".join(_read_safe(hp) for hp in sorted(githooks_dir.rglob("*"))) if githooks_dir.is_dir() else ""
    loop_runner_blob = _read_safe(s_root / "team-lead" / "scripts" / "multica_loop_runner.py")
    extra_backstage_blob = "\n".join(_read_safe(bp) for bp in (backstage_corpus_paths or ()))

    skill_dirs = sorted(p for p in s_root.iterdir() if p.is_dir() and not p.name.startswith(".") and (p / "SKILL.md").is_file()) if s_root.is_dir() else []
    sibling_blobs: dict[str, str] = {}
    symlink_targets: set[str] = set()
    for pkg in skill_dirs:
        chunks = [_read_safe(pkg / "SKILL.md")]
        for sub_name in ("scripts", "references"):
            sub_dir = pkg / sub_name
            if not sub_dir.is_dir():
                continue
            for item in sub_dir.rglob("*"):
                if item.is_symlink():
                    with contextlib.suppress(OSError):
                        raw_target = os.readlink(item)
                        symlink_targets.update(other.name for other in skill_dirs if other.name != pkg.name and f"{other.name}/" in raw_target)
                elif item.is_file() and item.suffix in {".py", ".sh", ".ts", ".md"}:
                    chunks.append(_read_safe(item))
        sibling_blobs[pkg.name] = "\n".join(chunks)

    zombie_candidates: list[dict[str, Any]] = []
    protected_skills: list[dict[str, Any]] = []
    for pkg in skill_dirs:
        sk = pkg.name
        reasons: list[str] = []
        if _DISABLE_MODEL_INVOCATION_RE.search(_read_safe(pkg / "SKILL.md")):
            reasons.append("disable_model_invocation")
        scripts_dir = pkg / "scripts"
        if scripts_dir.is_dir() and any(
            f.is_file() and not f.is_symlink() and f.suffix in {".py", ".sh", ".ts"} and f.name != "__init__.py"
            for f in scripts_dir.rglob("*") if "__pycache__" not in f.parts
        ):
            reasons.append("has_executable_scripts")
        pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(sk)}(?![A-Za-z0-9_-])")
        for label, blob in (("referenced_in_githooks", githooks_blob), ("referenced_in_multica_loop_runner", loop_runner_blob), ("referenced_in_aidata_or_cindy_schedule", extra_backstage_blob)):
            if pat.search(blob):
                reasons.append(label)
        if sk in symlink_targets or any(
            other_sk != sk and re.search(rf"(?:skills/{re.escape(sk)}\b|/{re.escape(sk)}\b|[\"']{re.escape(sk)}[\"'])", blob)
            for other_sk, blob in sibling_blobs.items()
        ):
            reasons.append("cross_skill_reference_or_symlink")

        loads_60d = int(loads_map.get(sk, 0))
        if reasons:
            protected_skills.append({"skill": sk, "loads_60d": loads_60d, "protected_reasons": reasons})
        elif telemetry_available and loads_60d <= 1:
            verdict = {
                "tier": "whole_skill_retire_merge", "action_kind": "whole_skill_retire_merge",
                "requires_owner_approval": True, "target_path": f"skills/{sk}/SKILL.md", "confidence": 0.92,
            }
            zombie_candidates.append({
                "skill": sk, "loads_60d": loads_60d, "action_kind": "whole_skill_retire_merge",
                "requires_owner_approval": True, "protected": False, "protected_reasons": [], "sink_verdict": verdict,
            })

    pool_upsert_result: dict[str, Any] | None = None
    if upsert_to_pool and zombie_candidates and pool_path is not None:
        pool_candidates = [
            {
                "id": f"inst-zombie-{item['skill']}", "polarity": "repeated_improvisation", "domain_hint": item["skill"],
                "rule_key": f"whole-skill-retire-merge-{item['skill']}",
                "rule_summary": f"60d whole-skill zombie candidate `{item['skill']}` (loads_60d={item['loads_60d']}, 0 executable scripts, 0 backstage bindings): propose retire or merge into neighbor skill.",
                "evidence_refs": [f"skills-roi:60d(loads={item['loads_60d']})", f"skills/{item['skill']}/SKILL.md"],
                "recurrence_count": 2, "high_confidence_explicit_ruling": True, "action_kind": "whole_skill_retire_merge",
                "requires_owner_approval": True, "sink_verdict": item["sink_verdict"], "target_hint": f"skills/{item['skill']}/SKILL.md",
            }
            for item in zombie_candidates
        ]
        pool_upsert_result = upsert_candidates(pool_candidates, pool_path=pool_path, now=now_dt, manual_distill=True, dry_run=dry_run, env=env)

    return {
        "ok": True, "telemetry_available": telemetry_available, "skills_scanned": len(skill_dirs),
        "protected_count": len(protected_skills), "zombie_count": len(zombie_candidates),
        "zombie_candidates": zombie_candidates, "protected_skills": protected_skills, "pool_upsert": pool_upsert_result,
    }


def run_weekly_declutter(
    *, pool_path: Path | str | None = None, archive_path: Path | str | None = None,
    watermark_json: str | Path | Sequence[Mapping[str, Any]] | Mapping[str, Any] | None = None,
    skills_root: Path | None = None, repo_root: Path | None = None, roi_path: Path | None = None,
    usage_jsonl: Path | None = None, loads_60d_by_skill: Mapping[str, int] | None = None,
    apply: bool = True, dry_run: bool = False, now: str | datetime | None = None, env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run Sunday 05:00 CST Weekly Skill Declutter (silent intra-skill auto-apply + deadwood archive + 60d zombie gate)."""
    target_pool = resolve_instinct_pool_path(pool_path, env=env)
    intra_res = auto_apply_intra_skill_instincts(pool_path=target_pool, skills_root=skills_root, repo_root=repo_root, now=now, apply=apply, dry_run=dry_run, env=env)
    deadwood_res = archive_30d_deadwood_rules(watermark_json=watermark_json, skills_root=skills_root, repo_root=repo_root, archive_path=archive_path, now=now, dry_run=dry_run, env=env)
    zombie_res = detect_60d_whole_skill_zombies(skills_root=skills_root, repo_root=repo_root, roi_path=roi_path, usage_jsonl=usage_jsonl, loads_60d_by_skill=loads_60d_by_skill, pool_path=target_pool, upsert_to_pool=True, dry_run=dry_run, now=now, env=env)
    prune_res = prune_instincts(now=now, pool_path=target_pool, dry_run=dry_run, env=env)
    owner_cards_count = int(intra_res.get("held_for_owner_count") or 0) + int(zombie_res.get("zombie_count") or 0)
    return redact_payload({
        "ok": True, "subcommand": "weekly-declutter", "schedule_cron": "0 5 * * 0",
        "autonomy_redline": "only_whole_skill_create_or_delete_asks_owner", "dry_run": bool(dry_run), "apply": bool(apply),
        "auto_applied_or_silent_count": int(intra_res.get("auto_applied_count") or 0) + int(deadwood_res.get("archived_count") or 0),
        "owner_approval_cards_count": owner_cards_count, "intra_skill_auto_apply": intra_res,
        "deadwood_archive": deadwood_res, "whole_skill_zombie_scan": zombie_res, "instinct_ttl_prune": prune_res,
    })
