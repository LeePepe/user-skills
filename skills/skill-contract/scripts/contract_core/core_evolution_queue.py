"""RSI 0-Token Evolution Queue State Machine & Consumer CLI (`Wave 31`)."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterator, Mapping

from .core_common import ROOT, _discover_packages, _emit_json, _resolve_skill_dir
from .core_eval import _frontmatter_fields
from .core_zero_pii import scan_text_for_pii
from skill_runtime.cli_contract import redact_payload, redact_text

DEFAULT_EVOLUTION_QUEUE = Path.home() / ".local" / "state" / "skill-contract" / "evolution-queue.jsonl"
DEFAULT_ROI_SNAPSHOT = Path.home() / "Library" / "Application Support" / "AIDash" / "snapshots" / "skills-roi.json"

OWNER_ONLY_SCOPES = frozenset({"create_new_skill", "retire_whole_skill"})
ALLOWED_ACTION_SCOPES = frozenset({"in_skill_autonomous", "create_new_skill", "retire_whole_skill"})
GUARDIAN_EXEMPT_SKILLS = frozenset({
    "skill-contract", "repo-kit", "skill-retro", "agent-retro", "retro-loop",
    "m2-dispatcher", "issue-brief", "code-review", "agent-bootstrap", "team-lead",
})
ACTIVE_EVOLUTION_STATUSES = frozenset({
    "queued_local", "fixing", "verifying_5_runs", "needs_owner_decision", "escalated_after_retries",
})
SILENT_RESOLVED_STATUSES = frozenset({
    "healed", "healthy_false_alarm", "archived_retired", "exempted_manual_slash", "exempted_guardian",
})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).astimezone(timezone.utc).isoformat()


def _parse_iso(raw: Any) -> datetime | None:
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _ensure_private_queue_path(raw: str | Path | None, *, create_dir: bool = True) -> Path:
    target = Path(raw or DEFAULT_EVOLUTION_QUEUE).expanduser()
    if create_dir:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
    return target


@contextmanager
def _locked_queue(queue_path: Path) -> Iterator[None]:
    lock_file = queue_path.parent / ".evolution-queue.lock"
    lock_fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_file, 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _enforce_autonomy_redline(record: dict[str, Any]) -> dict[str, Any]:
    """Physical Lock: ONLY create_new_skill / retire_whole_skill may set requires_owner=True."""
    raw_scope = str(record.get("action_scope") or "in_skill_autonomous").strip()
    scope = raw_scope if raw_scope in ALLOWED_ACTION_SCOPES else "in_skill_autonomous"
    record["action_scope"] = scope
    if scope in OWNER_ONLY_SCOPES:
        record["requires_owner"] = True
        if record.get("status") in {None, "", "pending", "queued_local", "fixing"}:
            record["status"] = "needs_owner_decision"
    else:
        record["requires_owner"] = False
        if record.get("status") == "needs_owner_decision":
            record["status"] = "queued_local"
        elif record.get("status") in {None, "", "pending"}:
            record["status"] = "queued_local"
    return record


def _normalize_record(raw: Mapping[str, Any], *, now_iso: str | None = None) -> dict[str, Any]:
    ts_default = now_iso or _iso_utc()
    skill = str(raw.get("skill") or "").strip()
    metric_key = str(raw.get("metric_key") or "degradation").strip() or "degradation"
    dedup_key = str(raw.get("dedup_key") or f"skill-evo:{skill}:{metric_key}").strip()
    ts_val = str(raw.get("ts") or ts_default)
    updated_val = str(raw.get("updated_at") or ts_val)
    attempt = max(0, int(raw.get("attempt") if raw.get("attempt") is not None else 0))
    max_attempts = max(1, int(raw.get("max_attempts") if raw.get("max_attempts") is not None else 3))
    target_samples = max(1, int(raw.get("target_samples") if raw.get("target_samples") is not None else 5))
    verified_samples = max(0, int(raw.get("verified_samples") if raw.get("verified_samples") is not None else 0))
    record: dict[str, Any] = {
        "schema": "skill-evolution-candidate/v1",
        "dedup_key": dedup_key,
        "ts": ts_val,
        "updated_at": updated_val,
        "skill": skill,
        "metric_key": metric_key,
        "metric_value": float(raw.get("metric_value") if raw.get("metric_value") is not None else 0.0),
        "consecutive_breaches": max(1, int(raw.get("consecutive_breaches") if raw.get("consecutive_breaches") is not None else 2)),
        "min_breaches": max(1, int(raw.get("min_breaches") if raw.get("min_breaches") is not None else 2)),
        "reason": str(raw.get("reason") or ""),
        "action_scope": str(raw.get("action_scope") or "in_skill_autonomous"),
        "requires_owner": bool(raw.get("requires_owner", False)),
        "status": str(raw.get("status") or "queued_local"),
        "attempt": attempt,
        "max_attempts": max_attempts,
        "before_summary": str(raw.get("before_summary") or ""),
        "after_summary": str(raw.get("after_summary") or ""),
        "agent_action": str(raw.get("agent_action") or ""),
        "fixed_subtree_sha": raw.get("fixed_subtree_sha"),
        "fixed_commit_sha": raw.get("fixed_commit_sha"),
        "fixed_at": raw.get("fixed_at"),
        "lease_expires_at": raw.get("lease_expires_at"),
        "verified_samples": verified_samples,
        "target_samples": target_samples,
    }
    _enforce_autonomy_redline(record)
    sanitized = redact_payload(record)
    serialized = json.dumps(sanitized, ensure_ascii=False, sort_keys=True)
    if scan_text_for_pii(serialized):
        id_changed = False
        for k, val in list(sanitized.items()):
            if k in {"schema", "ts", "updated_at", "fixed_at", "lease_expires_at", "action_scope", "status"}:
                continue
            if isinstance(val, str) and val and scan_text_for_pii(val):
                sanitized[k] = "redacted-pii" if k in {"skill", "metric_key"} else "<redacted-pii>"
                if k in {"skill", "metric_key", "dedup_key"}:
                    id_changed = True
        if id_changed:
            sanitized["dedup_key"] = f"skill-evo:{sanitized['skill']}:{sanitized['metric_key']}"
    return sanitized


def _load_deduped_queue(queue_path: Path) -> list[dict[str, Any]]:
    if not queue_path.is_file():
        return []
    ordered_keys: list[str] = []
    by_key: dict[str, dict[str, Any]] = {}
    for line in queue_path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, Mapping):
            continue
        norm = _normalize_record(raw)
        dkey = norm["dedup_key"]
        if dkey not in by_key:
            ordered_keys.append(dkey)
        by_key[dkey] = norm
    return [by_key[k] for k in ordered_keys]


def _atomic_save_queue(queue_path: Path, records: list[dict[str, Any]]) -> None:
    target = _ensure_private_queue_path(queue_path)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}"
    lines = [json.dumps(_normalize_record(r), ensure_ascii=False, sort_keys=True) for r in records]
    payload = ("\n".join(lines) + "\n") if lines else ""
    try:
        with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _is_truthy_frontmatter_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in {"true", "yes", "1"}


def _is_manual_slash_skill(skill: str, repo_root: Path) -> bool:
    candidates = [
        repo_root / "skills" / skill / "SKILL.md",
        Path.home() / ".claude" / "skills" / skill / "SKILL.md",
    ]
    for md in candidates:
        if md.is_file():
            fm = _frontmatter_fields(md)
            if _is_truthy_frontmatter_bool(fm.get("disable-model-invocation")):
                return True
    return False


def _skill_exists_in_repo(skill: str, repo_root: Path, known_pkgs: set[str]) -> bool:
    return skill in known_pkgs or (repo_root / "skills" / skill / "SKILL.md").is_file()


def _resolve_git_subtree_sha(repo_root: Path, skill: str, ref: str = "HEAD") -> str | None:
    try:
        proc = subprocess.run(["git", "-C", str(repo_root), "rev-parse", f"{ref}:skills/{skill}"], capture_output=True, text=True, check=False, timeout=5)
        return proc.stdout.strip()[:7] if proc.returncode == 0 and proc.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _resolve_git_commit_sha(repo_root: Path, ref: str = "HEAD") -> str | None:
    try:
        proc = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--short=7", ref], capture_output=True, text=True, check=False, timeout=5)
        return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _version_samples(ver: Mapping[str, Any] | None) -> int:
    if not isinstance(ver, Mapping):
        return 0
    return max(int(ver.get("sessions") or 0), int(ver.get("invocations") or 0), int(ver.get("script_call_count") or 0), int(ver.get("r1_total") or 0))


def _extract_version_degradation(evo_row: Mapping[str, Any]) -> tuple[bool, str, float, str, int]:
    """Return (is_degraded, metric_key, metric_value, reason, samples) for current_version when N >= 5."""
    cur = evo_row.get("current_version")
    cur_map = cur if isinstance(cur, Mapping) else evo_row
    delta = evo_row.get("delta") if isinstance(evo_row.get("delta"), Mapping) else {}
    samples = _version_samples(cur_map)
    regressed_raw = delta.get("regressed_dimensions")
    if not isinstance(regressed_raw, list):
        regressed_raw = cur_map.get("regressed_dimensions") if isinstance(cur_map.get("regressed_dimensions"), list) else []
    regressed = [str(x).strip() for x in regressed_raw if str(x).strip()]
    broken_drawers = int(cur_map.get("broken_drawer_count") or 0)
    exit2_rate = float(cur_map.get("exit2_error_rate") or 0.0)
    script_calls = int(cur_map.get("script_call_count") or 0)

    if samples < 5:
        return (False, "", 0.0, "", samples)
    if broken_drawers > 0:
        return (True, "broken_drawer_count", float(broken_drawers), f"检测到断链抽屉 ({broken_drawers})，实跑样本 N={samples}", samples)
    if exit2_rate > 0.10 and script_calls >= 5:
        return (True, "exit2_error_rate", round(exit2_rate, 4), f"脚本 exit=2 错误率过高 ({exit2_rate:.1%}, script_calls={script_calls})", samples)
    if regressed:
        dims = ",".join(regressed)
        return (True, f"version_regression:{regressed[0]}", float(len(regressed)), f"版本维度退化 ({dims})，实跑样本 N={samples}", samples)
    return (False, "", 0.0, "", samples)


def _skill_has_active_roi_degradation(evo_row: Mapping[str, Any] | None) -> bool:
    if not isinstance(evo_row, Mapping):
        return False
    cur_map = evo_row.get("current_version") if isinstance(evo_row.get("current_version"), Mapping) else evo_row
    delta = evo_row.get("delta") if isinstance(evo_row.get("delta"), Mapping) else {}
    regressed = delta.get("regressed_dimensions") or cur_map.get("regressed_dimensions") or []
    return bool(regressed) or int(cur_map.get("broken_drawer_count") or 0) > 0 or float(cur_map.get("exit2_error_rate") or 0.0) > 0.10


def _collect_post_fix_samples(evo_row: Mapping[str, Any], fixed_subtree_sha: str | None, fixed_at: str | None = None) -> tuple[int, bool]:
    """Return (samples_at_or_after_fix, has_active_degradation_on_observed_versions)."""
    versions_raw = evo_row.get("versions")
    versions: list[Mapping[str, Any]] = [v for v in versions_raw if isinstance(v, Mapping)] if isinstance(versions_raw, list) else []
    cur = evo_row.get("current_version")
    if isinstance(cur, Mapping):
        cur_sha = str(cur.get("subtree_sha") or "")
        if not any(str(v.get("subtree_sha") or "") == cur_sha for v in versions):
            versions.append(cur)

    target_sha = str(fixed_subtree_sha or "").strip()[:7]
    if not versions:
        return (_version_samples(evo_row), _skill_has_active_roi_degradation(evo_row))

    matched_idx: int | None = None
    if target_sha:
        for idx, ver in enumerate(versions):
            v_sha = str(ver.get("subtree_sha") or "").strip()[:7]
            if v_sha and v_sha == target_sha:
                matched_idx = idx
                break

    if matched_idx is None:
        if target_sha:
            fixed_dt = _parse_iso(fixed_at)
            if fixed_dt is not None:
                post_fix = [v for v in versions if (_parse_iso(v.get("t_start")) or datetime.min.replace(tzinfo=timezone.utc)) >= fixed_dt]
                if post_fix:
                    relevant = post_fix
                else:
                    return (0, False)
            else:
                return (0, False)
        else:
            relevant = [versions[-1]]
    else:
        relevant = versions[matched_idx:]

    total_samples = sum(_version_samples(v) for v in relevant)
    latest = relevant[-1]
    delta = evo_row.get("delta") if isinstance(evo_row.get("delta"), Mapping) else {}
    latest_matches_cur = isinstance(cur, Mapping) and str(latest.get("subtree_sha") or "") == str(cur.get("subtree_sha") or "")
    regressed = (delta.get("regressed_dimensions") if latest_matches_cur else None) or latest.get("regressed_dimensions") or []
    broken = int(latest.get("broken_drawer_count") or 0)
    exit2 = float(latest.get("exit2_error_rate") or 0.0)
    script_calls = int(latest.get("script_call_count") or 0)
    still_degraded = bool(regressed) or broken > 0 or (exit2 > 0.10 and script_calls >= 5)
    return (total_samples, still_degraded)


def enqueue_evolution(args: argparse.Namespace) -> int:
    repo_arg = getattr(args, "repo", None)
    repo_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
    queue_path = _ensure_private_queue_path(getattr(args, "queue_path", None))
    min_breaches = max(1, int(getattr(args, "min_breaches", 2) or 2))
    explicit_scope = str(getattr(args, "action_scope", None) or "in_skill_autonomous").strip()
    if explicit_scope not in ALLOWED_ACTION_SCOPES:
        _emit_json({"ok": False, "error": f"invalid --action-scope: {explicit_scope}"}, args)
        return 2

    candidates: list[dict[str, Any]] = []
    if roi_report := getattr(args, "from_roi_report", None):
        rpath = Path(roi_report).expanduser()
        if not rpath.is_file():
            _emit_json({"ok": False, "error": f"ROI report not found: {redact_text(str(rpath))}"}, args)
            return 2
        rdoc = json.loads(rpath.read_text(encoding="utf-8"))
        for prop in (rdoc.get("low_roi_proposals") if isinstance(rdoc, Mapping) and isinstance(rdoc.get("low_roi_proposals"), list) else []):
            if isinstance(prop, Mapping) and (sk := str(prop.get("skill") or prop.get("skill_id") or "").strip()):
                p_scope = str(prop.get("action_scope") or "in_skill_autonomous").strip()
                candidates.append({
                    "skill": sk,
                    "metric_key": str(prop.get("metric_key") or prop.get("metric") or "low_roi_proposal"),
                    "metric_value": float(prop.get("metric_value") or 0.0),
                    "consecutive_breaches": int(prop.get("consecutive_breaches") or min_breaches),
                    "reason": str(prop.get("reason") or prop.get("summary") or "Verified low ROI proposal"),
                    "action_scope": p_scope if p_scope in ALLOWED_ACTION_SCOPES else "in_skill_autonomous",
                    "roi_verified": True,
                })
        for row in (rdoc.get("skills") if isinstance(rdoc, Mapping) and isinstance(rdoc.get("skills"), list) else []):
            if isinstance(row, Mapping) and (sk := str(row.get("skill") or row.get("skill_id") or "").strip()):
                breaches = int(row.get("consecutive_breaches") or 0)
                if bool(row.get("degraded")) or breaches >= min_breaches:
                    r_scope = str(row.get("action_scope") or "in_skill_autonomous").strip()
                    candidates.append({
                        "skill": sk,
                        "metric_key": str(row.get("metric_key") or "roi_degradation"),
                        "metric_value": float(row.get("roi_score") or 0.0),
                        "consecutive_breaches": max(breaches, min_breaches),
                        "reason": str(row.get("reason") or "ROI degradation threshold breached"),
                        "action_scope": r_scope if r_scope in ALLOWED_ACTION_SCOPES else "in_skill_autonomous",
                        "roi_verified": True,
                    })
    if getattr(args, "skill", None):
        candidates.append({
            "skill": str(args.skill).strip(),
            "metric_key": str(getattr(args, "metric_key", None) or "degradation"),
            "metric_value": float(args.metric_value) if getattr(args, "metric_value", None) is not None else 0.0,
            "consecutive_breaches": int(getattr(args, "consecutive_breaches", 2) if getattr(args, "consecutive_breaches", None) is not None else 2),
            "reason": str(getattr(args, "reason", None) or "Skill metric threshold breached"),
            "action_scope": explicit_scope,
            "roi_verified": False,
        })
    if not candidates:
        _emit_json({"ok": False, "error": "Provide --skill or --from-roi-report with actionable entries"}, args)
        return 2

    known_pkgs = {p.name for p in _discover_packages(repo=repo_root)}
    now_iso = _iso_utc()
    enqueued: list[dict[str, Any]] = []
    deduplicated: list[str] = []
    below_threshold: list[str] = []

    with _locked_queue(queue_path):
        records = _load_deduped_queue(queue_path)
        idx_by_key = {r["dedup_key"]: i for i, r in enumerate(records)}
        dirty = False
        for cand in candidates:
            sk, scope, m_key, reason = cand["skill"], cand["action_scope"], cand["metric_key"], cand["reason"]
            if scan_text_for_pii(f"{sk}\n{m_key}"):
                below_threshold.append("rejected_pii_identifier")
                continue
            if scope != "create_new_skill" and known_pkgs and sk not in known_pkgs and not (_resolve_skill_dir(sk, repo=repo_arg, create=False) / "SKILL.md").is_file():
                below_threshold.append(f"{sk}:unknown_skill")
                continue
            if scope == "in_skill_autonomous" and cand["metric_key"] == "low_roi_proposal" and _is_manual_slash_skill(sk, repo_root):
                below_threshold.append(f"{sk}:exempted_manual_slash")
                continue
            dedup_key = f"skill-evo:{sk}:{cand['metric_key']}"
            if not cand["roi_verified"] and int(cand["consecutive_breaches"]) < min_breaches:
                below_threshold.append(dedup_key)
                continue
            if dedup_key in idx_by_key:
                existing = records[idx_by_key[dedup_key]]
                if existing.get("status") in ACTIVE_EVOLUTION_STATUSES | {"exempted_manual_slash", "archived_retired"}:
                    deduplicated.append(dedup_key)
                    continue
            new_rec = _normalize_record({
                "schema": "skill-evolution-candidate/v1",
                "dedup_key": dedup_key,
                "ts": now_iso,
                "updated_at": now_iso,
                "skill": sk,
                "metric_key": cand["metric_key"],
                "metric_value": cand["metric_value"],
                "consecutive_breaches": int(cand["consecutive_breaches"]),
                "min_breaches": min_breaches,
                "reason": cand["reason"],
                "action_scope": scope,
                "status": "needs_owner_decision" if scope in OWNER_ONLY_SCOPES else "queued_local",
            }, now_iso=now_iso)
            if dedup_key in idx_by_key:
                records[idx_by_key[dedup_key]] = new_rec
            else:
                idx_by_key[dedup_key] = len(records)
                records.append(new_rec)
            enqueued.append(new_rec)
            dirty = True
        if dirty:
            _atomic_save_queue(queue_path, records)
        elif not queue_path.is_file() and enqueued:
            _atomic_save_queue(queue_path, records)

    _emit_json({
        "ok": True,
        "schema": "skill-evolution-queue/v1",
        "queue_path": redact_text(str(queue_path)),
        "enqueued_count": len(enqueued),
        "enqueued": enqueued,
        "deduplicated": deduplicated,
        "below_threshold": below_threshold,
    }, args)
    return 0


def precheck_evolution(args: argparse.Namespace) -> int:
    repo_arg = getattr(args, "repo", None)
    repo_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
    dry_run = bool(getattr(args, "dry_run", False))
    queue_path = _ensure_private_queue_path(getattr(args, "queue_path", None), create_dir=not dry_run)
    roi_path = Path(getattr(args, "roi_snapshot", None) or DEFAULT_ROI_SNAPSHOT).expanduser()
    cindy_precheck = bool(getattr(args, "cindy_precheck", False))

    now_dt = _utc_now()
    now_iso = _iso_utc(now_dt)
    known_pkgs = {p.name for p in _discover_packages(repo=repo_root)}

    roi_by_skill: dict[str, Mapping[str, Any]] = {}
    roi_loaded = False
    if roi_path.is_file():
        try:
            roi_doc = json.loads(roi_path.read_text(encoding="utf-8"))
            if isinstance(roi_doc, Mapping):
                roi_loaded = True
                for row in (roi_doc.get("skill_version_evolution") or []):
                    if isinstance(row, Mapping) and (sk := str(row.get("skill") or "").strip()):
                        roi_by_skill[sk] = row
        except (OSError, json.JSONDecodeError):
            roi_loaded = False

    transitions: list[dict[str, str]] = []
    auto_enqueued: list[str] = []

    lock_ctx = nullcontext() if (dry_run and not queue_path.exists()) else _locked_queue(queue_path)
    with lock_ctx:
        records = _load_deduped_queue(queue_path)
        idx_by_key = {r["dedup_key"]: i for i, r in enumerate(records)}
        dirty = False

        for rec in records:
            before_snapshot = json.dumps(rec, sort_keys=True)
            sk = rec["skill"]
            status = rec["status"]
            metric_key = rec["metric_key"]
            scope = rec["action_scope"]
            _enforce_autonomy_redline(rec)

            # (1) Lease timeout rollback: fixing -> queued_local
            if rec["status"] == "fixing":
                lease_dt = _parse_iso(rec.get("lease_expires_at"))
                if lease_dt is not None and lease_dt <= now_dt:
                    rec["status"] = "queued_local"
                    rec["lease_expires_at"] = None
                    rec["updated_at"] = now_iso
                    rec["agent_action"] = "修复租约超时，已自动回退 queued_local 待重抢"
                    transitions.append({"dedup_key": rec["dedup_key"], "from": "fixing", "to": "queued_local", "reason": "lease_expired"})

            # (2) Retired skill / disable-model-invocation / guardian low-ROI false alarm silent resolution
            if rec["status"] in {"queued_local", "fixing"} and scope == "in_skill_autonomous":
                if not _skill_exists_in_repo(sk, repo_root, known_pkgs):
                    prev = rec["status"]
                    rec["status"] = "archived_retired"
                    rec["lease_expires_at"] = None
                    rec["updated_at"] = now_iso
                    rec["agent_action"] = "指向已退役/已合并技能目录，静默归档消解"
                    transitions.append({"dedup_key": rec["dedup_key"], "from": prev, "to": "archived_retired", "reason": "skill_dir_retired"})
                elif metric_key in {"low_roi_proposal", "low_auto_trigger", "uptake_drop"} and _is_manual_slash_skill(sk, repo_root):
                    prev = rec["status"]
                    rec["status"] = "exempted_manual_slash"
                    rec["lease_expires_at"] = None
                    rec["updated_at"] = now_iso
                    rec["agent_action"] = "手动斜杠技能 (disable-model-invocation: true)，豁免低自动触发告警"
                    transitions.append({"dedup_key": rec["dedup_key"], "from": prev, "to": "exempted_manual_slash", "reason": "disable_model_invocation"})
                elif metric_key == "low_roi_proposal" and sk in GUARDIAN_EXEMPT_SKILLS and not _skill_has_active_roi_degradation(roi_by_skill.get(sk)):
                    prev = rec["status"]
                    rec["status"] = "healthy_false_alarm"
                    rec["lease_expires_at"] = None
                    rec["updated_at"] = now_iso
                    rec["agent_action"] = "幕后守护/编排技能无真实版本指标退化，自动归入 healthy_false_alarm"
                    transitions.append({"dedup_key": rec["dedup_key"], "from": prev, "to": "healthy_false_alarm", "reason": "exempted_guardian"})

            # (4) Advance verifying_5_runs sample counter & >=5 run verification loop
            if rec["status"] == "verifying_5_runs" and sk in roi_by_skill:
                evo_row = roi_by_skill[sk]
                samples, still_degraded = _collect_post_fix_samples(evo_row, rec.get("fixed_subtree_sha"), rec.get("fixed_at"))
                rec["verified_samples"] = samples
                target_n = max(1, int(rec.get("target_samples") or 5))
                if samples >= target_n:
                    if not still_degraded:
                        rec["status"] = "healed"
                        rec["updated_at"] = now_iso
                        rec["agent_action"] = "满 5 次真实运行验效通过，已自愈闭环"
                        transitions.append({"dedup_key": rec["dedup_key"], "from": "verifying_5_runs", "to": "healed", "reason": f"verified_{samples}_runs"})
                    else:
                        cur_attempt = max(1, int(rec.get("attempt") or 1))
                        max_att = max(1, int(rec.get("max_attempts") or 3))
                        if cur_attempt < max_att:
                            rec["status"] = "queued_local"
                            rec["attempt"] = cur_attempt + 1
                            rec["verified_samples"] = 0
                            rec["lease_expires_at"] = None
                            rec["updated_at"] = now_iso
                            rec["agent_action"] = f"满 {samples} 次运行仍存在退化，自动打回第 {rec['attempt']} 轮深度修复"
                            transitions.append({"dedup_key": rec["dedup_key"], "from": "verifying_5_runs", "to": "queued_local", "reason": "regression_persisted_requeue"})
                        else:
                            rec["status"] = "escalated_after_retries"
                            rec["updated_at"] = now_iso
                            rec["agent_action"] = f"连续 {cur_attempt} 轮修复后满 {samples} 次运行仍退化，已升级告警"
                            transitions.append({"dedup_key": rec["dedup_key"], "from": "verifying_5_runs", "to": "escalated_after_retries", "reason": "max_attempts_exhausted"})

            if json.dumps(rec, sort_keys=True) != before_snapshot:
                dirty = True

        # (3) Scan read-only skills-roi.json for N >= 5 real version degradations
        for sk, evo_row in sorted(roi_by_skill.items()):
            if not _skill_exists_in_repo(sk, repo_root, known_pkgs):
                continue
            is_deg, m_key, m_val, m_reason, _ = _extract_version_degradation(evo_row)
            if not is_deg:
                continue
            dkey = f"skill-evo:{sk}:{m_key}"
            has_active_for_skill = any(
                r["skill"] == sk and r["status"] in {"queued_local", "fixing", "verifying_5_runs", "escalated_after_retries"}
                for r in records
            )
            if dkey in idx_by_key:
                existing = records[idx_by_key[dkey]]
                if existing["status"] in ACTIVE_EVOLUTION_STATUSES:
                    continue
            if has_active_for_skill:
                continue
            new_rec = _normalize_record({
                "schema": "skill-evolution-candidate/v1",
                "dedup_key": dkey,
                "ts": now_iso,
                "updated_at": now_iso,
                "skill": sk,
                "metric_key": m_key,
                "metric_value": m_val,
                "consecutive_breaches": 2,
                "min_breaches": 2,
                "reason": m_reason,
                "action_scope": "in_skill_autonomous",
                "requires_owner": False,
                "status": "queued_local",
            }, now_iso=now_iso)
            if dkey in idx_by_key:
                records[idx_by_key[dkey]] = new_rec
            else:
                idx_by_key[dkey] = len(records)
                records.append(new_rec)
            auto_enqueued.append(dkey)
            dirty = True

        if dirty and not dry_run:
            _atomic_save_queue(queue_path, records)

    actionable = [r for r in records if r.get("status") == "queued_local" and not r.get("requires_owner", False)]
    status_counts: dict[str, int] = {}
    for r in records:
        st = str(r.get("status") or "unknown")
        status_counts[st] = status_counts.get(st, 0) + 1

    payload = {
        "ok": True,
        "schema": "skill-evolution-precheck/v1",
        "dry_run": dry_run,
        "roi_snapshot_loaded": roi_loaded,
        "queue_path": redact_text(str(queue_path)),
        "total_records": len(records),
        "actionable_count": len(actionable),
        "actionable_keys": [r["dedup_key"] for r in actionable],
        "status_counts": status_counts,
        "transitions": transitions,
        "auto_enqueued": auto_enqueued,
    }

    if cindy_precheck:
        sys.stdout.write("CINDY_PRECHECK_OK\n")
        if getattr(args, "json", False):
            _emit_json(payload, args)
        return 0 if actionable else 2

    _emit_json(payload, args)
    return 0


def claim_evolution(args: argparse.Namespace) -> int:
    queue_path = _ensure_private_queue_path(getattr(args, "queue_path", None))
    max_items = max(1, int(getattr(args, "max_items", 3) or 3))
    lease_minutes = max(1, int(getattr(args, "lease_minutes", 60) or 60))
    skill_filter = str(getattr(args, "skill", None) or "").strip()

    now_dt = _utc_now()
    now_iso = _iso_utc(now_dt)
    lease_iso = _iso_utc(now_dt + timedelta(minutes=lease_minutes))
    claimed: list[dict[str, Any]] = []

    with _locked_queue(queue_path):
        records = _load_deduped_queue(queue_path)
        for rec in records:
            if len(claimed) >= max_items:
                break
            _enforce_autonomy_redline(rec)
            if rec.get("status") == "fixing":
                lease_dt = _parse_iso(rec.get("lease_expires_at"))
                if lease_dt is not None and lease_dt <= now_dt:
                    rec["status"] = "queued_local"
                    rec["lease_expires_at"] = None
            if rec.get("status") != "queued_local" or rec.get("requires_owner", False):
                continue
            if skill_filter and rec.get("skill") != skill_filter:
                continue
            rec["status"] = "fixing"
            rec["attempt"] = max(1, int(rec.get("attempt") or 0) if rec.get("attempt") else 1)
            rec["lease_expires_at"] = lease_iso
            rec["updated_at"] = now_iso
            if not rec.get("agent_action"):
                rec["agent_action"] = "Agent 已抢单自动修复中"
            claimed.append(_normalize_record(rec, now_iso=now_iso))
        if claimed:
            _atomic_save_queue(queue_path, records)

    _emit_json({
        "ok": True,
        "schema": "skill-evolution-claim/v1",
        "queue_path": redact_text(str(queue_path)),
        "claimed_count": len(claimed),
        "lease_minutes": lease_minutes,
        "claimed": claimed,
    }, args)
    return 0


def complete_evolution(args: argparse.Namespace) -> int:
    repo_arg = getattr(args, "repo", None)
    repo_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
    queue_path = _ensure_private_queue_path(getattr(args, "queue_path", None))
    skill = str(getattr(args, "skill", "") or "").strip()
    dedup_key_arg = str(getattr(args, "dedup_key", None) or "").strip()
    outcome = str(getattr(args, "outcome", "") or "").strip()
    if not skill:
        _emit_json({"ok": False, "error": "--skill is required"}, args)
        return 2
    if outcome not in {"verifying_5_runs", "healed", "healthy_false_alarm"}:
        _emit_json({"ok": False, "error": f"invalid --outcome: {outcome}"}, args)
        return 2

    now_iso = _iso_utc()
    commit_arg = str(getattr(args, "commit_sha", None) or "").strip()
    git_ref = commit_arg or "HEAD"
    resolved_commit = (commit_arg[:12] if commit_arg else None) or _resolve_git_commit_sha(repo_root, git_ref)
    resolved_subtree = _resolve_git_subtree_sha(repo_root, skill, git_ref) or _resolve_git_subtree_sha(repo_root, skill, "HEAD")

    before_summary = getattr(args, "before_summary", None)
    after_summary = getattr(args, "after_summary", None)
    agent_action = getattr(args, "agent_action", None)
    metric_key_arg = str(getattr(args, "metric_key", None) or "").strip()

    updated_records: list[dict[str, Any]] = []
    with _locked_queue(queue_path):
        records = _load_deduped_queue(queue_path)
        matched_indices: list[int] = []
        owner_gated_hit = False
        for idx, rec in enumerate(records):
            is_owner = rec.get("action_scope") in OWNER_ONLY_SCOPES or bool(rec.get("requires_owner", False))
            if dedup_key_arg and rec["dedup_key"] == dedup_key_arg:
                if is_owner:
                    owner_gated_hit = True
                else:
                    matched_indices.append(idx)
            elif not dedup_key_arg and not is_owner and rec["skill"] == skill and (not metric_key_arg or rec["metric_key"] == metric_key_arg):
                if rec["status"] in {"fixing", "queued_local", "verifying_5_runs"}:
                    matched_indices.append(idx)
        if owner_gated_hit:
            _emit_json({"ok": False, "error": "cannot complete owner-gated create_new_skill/retire_whole_skill entry via autonomous complete-evolution"}, args)
            return 2
        if not matched_indices and not dedup_key_arg:
            for idx, rec in enumerate(records):
                is_owner = rec.get("action_scope") in OWNER_ONLY_SCOPES or bool(rec.get("requires_owner", False))
                if not is_owner and rec["skill"] == skill and (not metric_key_arg or rec["metric_key"] == metric_key_arg):
                    matched_indices.append(idx)
                    break
        if not matched_indices:
            m_key = metric_key_arg or (dedup_key_arg.split(":", 2)[2] if dedup_key_arg.count(":") >= 2 else "degradation")
            dkey = dedup_key_arg or f"skill-evo:{skill}:{m_key}"
            records.append(_normalize_record({
                "dedup_key": dkey, "ts": now_iso, "updated_at": now_iso, "skill": skill, "metric_key": m_key,
                "reason": str(before_summary or "Autonomous RSI repair"), "action_scope": "in_skill_autonomous",
                "requires_owner": False, "status": "fixing", "attempt": 1,
            }, now_iso=now_iso))
            matched_indices = [len(records) - 1]

        default_actions = {
            "verifying_5_runs": "已完成自愈修复并合入 main，待满 5 次真实运行自动验效",
            "healed": "满 5 次真实运行验效通过，已自愈闭环",
            "healthy_false_alarm": "核实无真实退化，归入 healthy_false_alarm",
        }
        for idx in matched_indices:
            rec = records[idx]
            rec.update({
                "status": outcome, "action_scope": "in_skill_autonomous", "requires_owner": False,
                "lease_expires_at": None, "updated_at": now_iso, "attempt": max(1, int(rec.get("attempt") or 1)),
            })
            if before_summary is not None:
                rec["before_summary"] = str(before_summary)
            if after_summary is not None:
                rec["after_summary"] = str(after_summary)
            if agent_action is not None:
                rec["agent_action"] = str(agent_action)
            elif not rec.get("agent_action") and outcome in default_actions:
                rec["agent_action"] = default_actions[outcome]
            if outcome in {"verifying_5_runs", "healed"}:
                rec["fixed_subtree_sha"] = resolved_subtree
                rec["fixed_commit_sha"] = resolved_commit
                rec["fixed_at"] = now_iso
                if outcome == "verifying_5_runs":
                    rec["verified_samples"] = 0
            records[idx] = _normalize_record(rec, now_iso=now_iso)
            updated_records.append(records[idx])

        _atomic_save_queue(queue_path, records)

    _emit_json({
        "ok": True, "schema": "skill-evolution-complete/v1", "queue_path": redact_text(str(queue_path)),
        "updated_count": len(updated_records), "records": updated_records,
    }, args)
    return 0


def list_evolution(args: argparse.Namespace) -> int:
    queue_path = _ensure_private_queue_path(getattr(args, "queue_path", None))
    active_only = bool(getattr(args, "active_only", False))
    with _locked_queue(queue_path):
        records = _load_deduped_queue(queue_path)
    filtered = [r for r in records if r.get("status") in ACTIVE_EVOLUTION_STATUSES] if active_only else records
    status_counts: dict[str, int] = {}
    for r in records:
        st = str(r.get("status") or "unknown")
        status_counts[st] = status_counts.get(st, 0) + 1
    actionable_count = sum(1 for r in records if r.get("status") == "queued_local" and not r.get("requires_owner", False))
    _emit_json({
        "ok": True, "schema": "skill-evolution-list/v1", "queue_path": redact_text(str(queue_path)),
        "active_only": active_only, "total_count": len(records), "returned_count": len(filtered),
        "actionable_count": actionable_count, "status_counts": status_counts,
        "items": [redact_payload(r) for r in filtered],
    }, args)
    return 0


__all__ = [
    "DEFAULT_EVOLUTION_QUEUE", "DEFAULT_ROI_SNAPSHOT", "OWNER_ONLY_SCOPES", "ALLOWED_ACTION_SCOPES",
    "GUARDIAN_EXEMPT_SKILLS", "ACTIVE_EVOLUTION_STATUSES", "SILENT_RESOLVED_STATUSES",
    "enqueue_evolution", "precheck_evolution", "claim_evolution", "complete_evolution", "list_evolution",
]
