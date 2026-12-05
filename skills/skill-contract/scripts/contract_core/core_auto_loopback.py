"""Unattended Falcon Jev auto-harvest and Skill Evolution Queue (`TK-07` & `TK-13`)."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping

from .core_common import ROOT, _discover_packages, _emit_json, _resolve_skill_dir
from .core_eval import _merge_skill_names, _next_case_id, evaluate_case
from .core_jev_calibrate import _calibration_choice_margin, _calibration_number, diagnose_jev_sample
from .core_routing import _json_value
from .core_zero_pii import scan_text_for_pii
from skill_runtime.cli_contract import redact_payload, redact_text

DEFAULT_FALCON_DB = Path.home() / "Library" / "Application Support" / "Falcon" / "falcon.sqlite"
DEFAULT_HARVEST_STATE = Path.home() / ".local" / "state" / "skill-contract" / "jev-harvest-watermark.json"
DEFAULT_EVOLUTION_QUEUE = Path.home() / ".local" / "state" / "skill-contract" / "evolution-queue.jsonl"
_RAW_PII_RE = re.compile(
    r"(?i)(?:/(?:Users|home)/[^/\s\"'<>]+|/Volumes/[^/\s\"'<>]+|"
    r"\b(?:ghp_[A-Za-z0-9_-]{8,}|github_pat_[A-Za-z0-9_]{8,}|lin_api_[A-Za-z0-9_-]{8,}|"
    r"sk-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{8,}|falcon_[A-Za-z0-9_-]{8,})\b|"
    r"Bearer\s+(?!<redacted>)[A-Za-z0-9._~+/-]{8,})"
)
_AGENT_ALIAS_TO_SKILL = {
    "goal-task": "team-lead", "goal-target-task": "team-lead", "writer": "team-lead",
    "reviewer": "team-lead", "explorer": "team-lead", "shared-ci": "repo-kit",
}


def _ensure_private_parent(path: Path) -> Path:
    parent = path.expanduser().parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    return path.expanduser()


def _atomic_write_private(path: Path, text: str) -> None:
    target = _ensure_private_parent(path)
    tmp = target.parent / f".{target.name}.tmp.{os.getpid()}"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _load_jev_client_module() -> Any:
    jev_path = ROOT / "skills" / "team-lead" / "scripts" / "jev_client.py"
    if not jev_path.is_file() or (spec := importlib.util.spec_from_file_location("auto_loopback_jev_client", jev_path)) is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_role_aliases(jev_mod: Any) -> dict[str, str]:
    aliases = dict(_AGENT_ALIAS_TO_SKILL)
    raw = getattr(jev_mod, "ROLE_SOURCE_KEY_FALLBACKS", {}) if jev_mod is not None else {}
    if isinstance(raw, Mapping):
        for role, fallbacks in raw.items():
            norm_role = str(role).strip().casefold().replace("_", "-")
            if norm_role not in aliases and isinstance(fallbacks, (list, tuple)) and fallbacks:
                norm_fb = str(fallbacks[0]).strip().casefold().replace("_", "-")
                aliases.setdefault(norm_role, aliases.get(norm_fb, norm_fb))
    return aliases


def _resolve_request_skill(
    summary_raw: Any, source_name_raw: Any, *, canonical_skills: set[str], role_aliases: Mapping[str, str],
) -> str | None:
    summary = _json_value(summary_raw)
    meta = summary.get("metadata") if isinstance(summary, Mapping) else {}
    candidates = [
        x for x in (
            str(meta.get("X-Falcon-Agent") or "").strip() if isinstance(meta, Mapping) else "",
            str(source_name_raw or "").strip(),
        ) if x
    ]
    for raw in candidates:
        norm = raw.casefold().replace("_", "-").replace(" ", "-")
        if norm in canonical_skills:
            return norm
        if (mapped := role_aliases.get(norm)) and mapped in canonical_skills:
            return mapped
        for suffix in ("-probe", "-agent", "-worker"):
            if norm.endswith(suffix) and norm[: -len(suffix)] in canonical_skills:
                return norm[: -len(suffix)]
    return None


def _is_dynamic_jev_case(case: Mapping[str, Any]) -> bool:
    tags = {str(t) for t in (case.get("tags") or [])}
    return bool(case.get("jev_starred_id") is not None or case.get("jev_request_id") is not None or (tags & {"jev-auto", "jev-star", "jev-calibrate"}))


def _passes_zero_pii_payload(payload: Any, *, raw_serialized: str = "") -> tuple[bool, list[str]]:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    reasons: list[str] = []
    if _RAW_PII_RE.search(serialized):
        reasons.append("raw_path_or_secret")
    for text_target in filter(None, (serialized, raw_serialized)):
        for item in scan_text_for_pii(text_target):
            code = str(item.get("code"))
            if code not in reasons:
                reasons.append(code)
    return (len(reasons) == 0, reasons)


def _classify_harvest_category(row: Mapping[str, Any], sample: Mapping[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    summary = _json_value(row.get("summary_json"))
    starred_at = summary.get("starredAt") if isinstance(summary, Mapping) else None
    rev_state = str(row.get("review_state_joined") or row.get("review_state") or "").strip().lower()
    rev_note = str(row.get("review_note_joined") or "").strip()
    status = str(row.get("status") or "").strip().lower()
    diagnoses = diagnose_jev_sample(sample)

    if starred_at is not None or rev_state == "starred":
        return "starred", diagnoses

    anomalies = [d for d in diagnoses if d.get("anomaly_kind")]
    if rev_state in {"rejected", "revised", "flagged"} or bool(rev_note) or status == "rejected" or bool(anomalies):
        return "boundary_counterexample", diagnoses

    if status in {"completed", "succeeded", "200", "ok"} and not anomalies:
        answers = sample.get("mock_jev_response")
        if isinstance(answers, Mapping) and answers:
            choice_high, noul_vals, choice_polarities = False, [], []
            for qid, ans in answers.items():
                if isinstance(ans, Mapping) and ("choice" in ans or str(ans.get("type") or "").lower() == "choice"):
                    conf, margin = _calibration_number(ans.get("confidence")), _calibration_choice_margin(ans)
                    if conf is not None and margin is not None and conf >= 0.85 and margin >= 0.35:
                        choice_high = True
                    ch_str = str(ans.get("choice") or "").strip().lower()
                    if ch_str in {"yes", "true", "pass", "allow", "approve"}:
                        choice_polarities.append(True)
                    elif ch_str in {"no", "false", "fail", "block", "reject"}:
                        choice_polarities.append(False)
                elif (isinstance(ans, Mapping) and ("noul" in ans or str(ans.get("type") or "").lower() == "noul")) or qid == "noul":
                    nv = _calibration_number(ans.get("noul", ans.get("value")) if isinstance(ans, Mapping) else ans)
                    if nv is not None:
                        noul_vals.append(nv)
            noul_extreme = bool(noul_vals) and all(v >= 0.85 or v <= 0.15 for v in noul_vals)
            consistent = not (
                noul_extreme and choice_polarities
                and ((all(v >= 0.85 for v in noul_vals) and any(not p for p in choice_polarities))
                     or (all(v <= 0.15 for v in noul_vals) and any(p for p in choice_polarities)))
            )
            if (choice_high or noul_extreme) and consistent:
                return "golden_positive", diagnoses
    return None, diagnoses


def _build_harvest_case(
    *, skill: str, req_id: Any, category: str, sample: Mapping[str, Any],
    diagnoses: list[dict[str, Any]], existing_all: list[dict[str, Any]], default_file: str,
    jev_mod: Any, repo_root: Path = ROOT,
) -> dict[str, Any]:
    req_str = str(req_id)
    case_id = _next_case_id(existing_all, "EV")
    questions_clean = sample.get("jev_questions") if isinstance(sample.get("jev_questions"), (dict, list)) else {}
    answers_clean = sample.get("mock_jev_response") if isinstance(sample.get("mock_jev_response"), dict) else {}
    ortho = (
        jev_mod.extract_orthogonal_tags({"answers": answers_clean}, agent_role=skill)
        if jev_mod is not None and hasattr(jev_mod, "extract_orthogonal_tags") and answers_clean
        else {"agent_role": skill, "tags": [], "confidence": 0.0, "band": "low_confidence", "needs_fallback": True}
    )
    tags = ["jev-auto", category, *(("jev-star",) if category == "starred" else ())]
    anomaly_kind = next((str(d["anomaly_kind"]) for d in diagnoses if d.get("anomaly_kind")), None)
    if anomaly_kind and anomaly_kind not in tags:
        tags.append(anomaly_kind)
    entry: dict[str, Any] = {
        "id": case_id, "title": f"Falcon Jev {category}: {req_str[:12]}", "jev_request_id": req_str,
        "tags": tags, "orthogonal_tags": ortho.get("tags", []), "jev_confidence": ortho.get("confidence", 0.0),
        "jev_band": ortho.get("band", "low_confidence"), "registered_at": date.today().isoformat(),
        "file": default_file, "must_contain": [f"name: {skill}"], "expect_exit": 0,
    }
    if category == "starred" and questions_clean and answers_clean:
        entry.update({"jev_starred_id": req_id, "jev_state": sample.get("jev_state"), "jev_questions": questions_clean, "mock_jev_response": answers_clean})
    has_sc = (repo_root / "skills/skill-contract/scripts/skill_contract.py").is_file()
    has_jc = (repo_root / "skills/team-lead/scripts/jev_client.py").is_file()
    if category == "boundary_counterexample" and anomaly_kind and has_sc:
        compact_sample = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
        entry["cmd"] = ["python3", "skills/skill-contract/scripts/skill_contract.py", "calibrate-jev", "--replay-json", compact_sample, "--json"]
        entry["expect_json_subset"] = {"ok": True, "anomaly_kind": anomaly_kind}
    elif answers_clean and has_jc:
        compact_ans = json.dumps({"answers": answers_clean}, ensure_ascii=False, separators=(",", ":"))
        entry["cmd"] = ["python3", "skills/team-lead/scripts/jev_client.py", "--orthogonal-tags", "--agent-role", skill, "--mock-jev-json", compact_ans, "--json"]
        entry["expect_json_subset"] = {"agent_role": skill, "band": ortho.get("band", "low_confidence")}
    elif has_sc:
        compact_sample = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
        entry["cmd"] = ["python3", "skills/skill-contract/scripts/skill_contract.py", "calibrate-jev", "--replay-json", compact_sample, "--json"]
        entry["expect_json_subset"] = {"ok": True}
    else:
        replay_payload = {"ok": True, "agent_role": skill, "category": category, "anomaly_kind": anomaly_kind, "sample": sample}
        compact_replay = json.dumps(replay_payload, ensure_ascii=False, separators=(",", ":"))
        entry["cmd"] = ["python3", "-c", "import json,sys; print(json.dumps(json.loads(sys.argv[1])))", compact_replay]
        entry["expect_json_subset"] = {"ok": True, "agent_role": skill, "category": category}
    return entry


def auto_harvest_jev(args: argparse.Namespace) -> int:
    repo_arg = getattr(args, "repo", None)
    repo_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
    packages = _discover_packages(repo=repo_root)
    pkg_by_name = {pkg.name: pkg for pkg in packages}
    selected_names = _merge_skill_names(getattr(args, "skill", None), getattr(args, "skills", None)) or sorted(pkg_by_name)
    unknown = [s for s in selected_names if s not in pkg_by_name]
    if unknown:
        _emit_json({"ok": False, "error": f"unknown skill(s): {', '.join(unknown)}"}, args)
        return 2

    db_path = Path(args.db_path).expanduser() if getattr(args, "db_path", None) else DEFAULT_FALCON_DB
    state_path = Path(getattr(args, "state_file", None) or DEFAULT_HARVEST_STATE).expanduser()
    max_cap, dry_run = max(1, min(15, int(getattr(args, "max_per_skill", 15) or 15))), bool(getattr(args, "dry_run", False))
    if not db_path.is_file():
        _emit_json({"ok": False, "status": "db_not_found", "db_path": redact_text(str(db_path)), "error": "Falcon SQLite database not found"}, args)
        return 1 if getattr(args, "db_path", None) else 0

    watermark_doc: dict[str, Any] = {"schema": "jev-harvest-watermark/v1", "processed_ids_by_skill": {}}
    if state_path.is_file():
        try:
            if isinstance(loaded := json.loads(state_path.read_text(encoding="utf-8")), dict):
                watermark_doc.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
    processed_map: dict[str, list[str]] = {
        str(k): [str(x) for x in v] if isinstance(v, list) else []
        for k, v in (watermark_doc.get("processed_ids_by_skill") or {}).items()
    }

    try:
        con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            tables = {str(r[0]) for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            src_join = "LEFT JOIN sources s ON r.source_id=s.id" if "sources" in tables else ""
            src_col = "s.name AS source_name" if "sources" in tables else "'' AS source_name"
            rev_join = "LEFT JOIN reviews rv ON rv.request_id=r.id" if "reviews" in tables else ""
            rev_cols = (
                "rv.state AS review_state_joined, rv.note AS review_note_joined"
                if "reviews" in tables
                else "NULL AS review_state_joined, NULL AS review_note_joined"
            )
            r_cols = {str(c[1]) for c in con.execute("PRAGMA table_info(requests)").fetchall()}
            order_col = "r.received_at ASC, r.rowid ASC" if "received_at" in r_cols else "r.rowid ASC"
            rows = [dict(r) for r in con.execute(f"SELECT r.*, {src_col}, {rev_cols} FROM requests r {src_join} {rev_join} ORDER BY {order_col}").fetchall()]
        finally:
            con.close()
    except sqlite3.Error as exc:
        _emit_json({"ok": False, "error": f"database query failed: {redact_text(str(exc))}"}, args)
        return 1

    jev_mod = _load_jev_client_module()
    role_aliases = _build_role_aliases(jev_mod)
    canonical_set = set(pkg_by_name)
    target_set = set(selected_names)

    rows_by_skill: dict[str, list[dict[str, Any]]] = {s: [] for s in selected_names}
    ignored_unknown_agents = 0
    for row in rows:
        skill = _resolve_request_skill(row.get("summary_json"), row.get("source_name"), canonical_skills=canonical_set, role_aliases=role_aliases)
        if skill is None:
            ignored_unknown_agents += 1
            continue
        if skill in target_set:
            rows_by_skill[skill].append(row)

    per_skill_summary: dict[str, Any] = {}
    total_added = 0
    total_evicted = 0
    rejected_unsafe: list[dict[str, Any]] = []

    for skill in selected_names:
        pkg_dir = pkg_by_name[skill]
        drawer = pkg_dir / "references" / "eval-cases.json"
        doc = json.loads(drawer.read_text(encoding="utf-8")) if drawer.is_file() else {"schema": "skill-eval-cases/v1", "version": 1, "active_cases": []}
        active = [dict(item) for item in doc.get("active_cases", []) if isinstance(item, Mapping)]
        archived = [dict(item) for item in doc.get("archived_cases", []) if isinstance(item, Mapping)]
        try:
            default_file = (pkg_dir / "SKILL.md").relative_to(repo_root).as_posix()
        except ValueError:
            default_file = f"skills/{skill}/SKILL.md"

        known_ids = {
            str(item.get("jev_request_id") or item.get("jev_starred_id"))
            for item in [*active, *archived]
            if item.get("jev_request_id") is not None or item.get("jev_starred_id") is not None
        }
        watermarked_ids = set(processed_map.get(skill, []))
        added_count = 0
        evicted_ids: list[str] = []
        skipped_protected = 0
        by_category = {"starred": 0, "golden_positive": 0, "boundary_counterexample": 0}
        dirty = False

        for row in rows_by_skill.get(skill, []):
            req_id = row.get("id")
            req_str = str(req_id)
            if req_str in known_ids or req_str in watermarked_ids:
                continue
            received = _json_value(row.get("received_request"))
            response = _json_value(row.get("upstream_response"))
            if not isinstance(received, Mapping):
                watermarked_ids.add(req_str)
                continue
            raw_blob = json.dumps({"req": received, "resp": response}, ensure_ascii=False)
            raw_answers = response.get("answers", response) if isinstance(response, Mapping) else {}
            redacted_sample = redact_payload({
                "request_id": req_str, "agent": skill, "status": str(row.get("status") or "completed"),
                "jev_state": received.get("state"),
                "jev_questions": received.get("questions") if isinstance(received.get("questions"), (dict, list)) else {},
                "mock_jev_response": raw_answers if isinstance(raw_answers, Mapping) else {},
            })
            category, diagnoses = _classify_harvest_category(row, redacted_sample)
            if category is None:
                watermarked_ids.add(req_str)
                continue

            pii_ok, pii_reasons = _passes_zero_pii_payload(redacted_sample, raw_serialized=raw_blob)
            if not pii_ok:
                rejected_unsafe.append({"skill": skill, "request_id": req_str, "reasons": pii_reasons})
                watermarked_ids.add(req_str)
                continue

            candidate = _build_harvest_case(
                skill=skill, req_id=req_id, category=category, sample=redacted_sample,
                diagnoses=diagnoses, existing_all=[*active, *archived], default_file=default_file,
                jev_mod=jev_mod, repo_root=repo_root,
            )
            cand_pii_ok, cand_pii_reasons = _passes_zero_pii_payload(candidate)
            eval_failures = evaluate_case(candidate, pkg_dir, repo_root) if cand_pii_ok else cand_pii_reasons
            if not cand_pii_ok or eval_failures:
                rejected_unsafe.append({"skill": skill, "request_id": req_str, "reasons": eval_failures})
                watermarked_ids.add(req_str)
                continue

            if len(active) >= max_cap:
                evictable = [(idx, item) for idx, item in enumerate(active) if _is_dynamic_jev_case(item)]
                if not evictable:
                    skipped_protected += 1
                    continue
                ev_idx, ev_item = min(evictable, key=lambda pair: (str(pair[1].get("registered_at") or ""), str(pair[1].get("id") or "")))
                active.pop(ev_idx)
                archived.append(ev_item)
                evicted_ids.append(str(ev_item.get("id")))

            active.append(candidate)
            known_ids.add(req_str)
            watermarked_ids.add(req_str)
            added_count += 1
            by_category[category] += 1
            dirty = True

        if dirty and not dry_run:
            drawer_errors: list[str] = []
            for case_item in active:
                drawer_errors.extend(evaluate_case(case_item, pkg_dir, repo_root))
            if drawer_errors:
                rejected_unsafe.append({"skill": skill, "request_id": "drawer_validation", "reasons": drawer_errors})
                continue
            doc["active_cases"] = active
            if archived or "archived_cases" in doc:
                doc["archived_cases"] = archived
            doc["updated"] = date.today().isoformat()
            drawer.parent.mkdir(parents=True, exist_ok=True)
            tmp_drawer = drawer.parent / f".{drawer.name}.tmp.{os.getpid()}"
            tmp_drawer.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp_drawer, drawer)

        processed_map[skill] = sorted(watermarked_ids)[-500:]
        total_added += added_count
        total_evicted += len(evicted_ids)
        per_skill_summary[skill] = {
            "added": added_count, "by_category": by_category, "evicted": evicted_ids,
            "skipped_protected": skipped_protected, "active_cases": len(active),
        }

    if not dry_run:
        watermark_doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        watermark_doc["processed_ids_by_skill"] = processed_map
        _atomic_write_private(state_path, json.dumps(watermark_doc, ensure_ascii=False, indent=2) + "\n")

    payload = {
        "ok": True, "schema": "skill-contract-auto-harvest-jev/v1", "dry_run": dry_run,
        "skills_scanned": len(selected_names), "total_added": total_added, "total_evicted": total_evicted,
        "ignored_unknown_agents": ignored_unknown_agents, "rejected_unsafe_count": len(rejected_unsafe),
        "rejected_unsafe": rejected_unsafe[:20], "state_file": redact_text(str(state_path)), "skills": per_skill_summary,
    }
    _emit_json(payload, args)
    return 0


def enqueue_evolution(args: argparse.Namespace) -> int:
    repo_arg = getattr(args, "repo", None)
    repo_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
    queue_path = _ensure_private_parent(Path(getattr(args, "queue_path", None) or DEFAULT_EVOLUTION_QUEUE))
    min_breaches = max(1, int(getattr(args, "min_breaches", 2) or 2))

    candidates: list[dict[str, Any]] = []
    roi_report = getattr(args, "from_roi_report", None)
    if roi_report:
        rpath = Path(roi_report).expanduser()
        if not rpath.is_file():
            _emit_json({"ok": False, "error": f"ROI report not found: {redact_text(str(rpath))}"}, args)
            return 2
        rdoc = json.loads(rpath.read_text(encoding="utf-8"))
        for prop in (rdoc.get("low_roi_proposals") if isinstance(rdoc, Mapping) and isinstance(rdoc.get("low_roi_proposals"), list) else []):
            if isinstance(prop, Mapping) and (sk := str(prop.get("skill") or prop.get("skill_id") or "").strip()):
                candidates.append({"skill": sk, "metric_key": str(prop.get("metric_key") or prop.get("metric") or "low_roi_proposal"),
                                   "metric_value": float(prop.get("metric_value") if prop.get("metric_value") is not None else 0.0),
                                   "consecutive_breaches": int(prop.get("consecutive_breaches") or min_breaches),
                                   "reason": str(prop.get("reason") or prop.get("summary") or "Verified low ROI proposal"), "roi_verified": True})
        for row in (rdoc.get("skills") if isinstance(rdoc, Mapping) and isinstance(rdoc.get("skills"), list) else []):
            if isinstance(row, Mapping) and (sk := str(row.get("skill") or row.get("skill_id") or "").strip()):
                breaches = int(row.get("consecutive_breaches") or 0)
                if bool(row.get("degraded")) or breaches >= min_breaches:
                    candidates.append({"skill": sk, "metric_key": str(row.get("metric_key") or "roi_degradation"),
                                       "metric_value": float(row.get("roi_score") if row.get("roi_score") is not None else 0.0),
                                       "consecutive_breaches": max(breaches, min_breaches),
                                       "reason": str(row.get("reason") or "ROI degradation threshold breached"), "roi_verified": True})

    if getattr(args, "skill", None):
        candidates.append({"skill": str(args.skill).strip(), "metric_key": str(getattr(args, "metric_key", None) or "degradation"),
                           "metric_value": float(args.metric_value) if getattr(args, "metric_value", None) is not None else 0.0,
                           "consecutive_breaches": int(getattr(args, "consecutive_breaches", 2) if getattr(args, "consecutive_breaches", None) is not None else 2),
                           "reason": str(getattr(args, "reason", None) or "Skill metric threshold breached"), "roi_verified": False})

    if not candidates:
        _emit_json({"ok": False, "error": "Provide --skill or --from-roi-report with actionable entries"}, args)
        return 2

    known_pkgs = {p.name for p in _discover_packages(repo=repo_root)}
    lock_path = queue_path.parent / ".evolution-queue.lock"
    enqueued, deduplicated, below_threshold = [], [], []
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        existing_keys: set[str] = set()
        if queue_path.is_file():
            for line in queue_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        item = json.loads(line)
                        if isinstance(item, Mapping) and item.get("dedup_key") and item.get("status") in {"queued_local", "pending", None}:
                            existing_keys.add(str(item["dedup_key"]))
                    except json.JSONDecodeError:
                        continue
        fd = os.open(str(queue_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.chmod(queue_path, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            for cand in candidates:
                sk = cand["skill"]
                if known_pkgs and sk not in known_pkgs and not (_resolve_skill_dir(sk, repo=repo_arg, create=False) / "SKILL.md").is_file():
                    below_threshold.append(f"{sk}:unknown_skill")
                    continue
                dedup_key = f"skill-evo:{sk}:{cand['metric_key']}"
                if not cand["roi_verified"] and int(cand["consecutive_breaches"]) < min_breaches:
                    below_threshold.append(dedup_key)
                    continue
                if dedup_key in existing_keys:
                    deduplicated.append(dedup_key)
                    continue
                record = redact_payload({
                    "schema": "skill-evolution-candidate/v1", "dedup_key": dedup_key, "ts": datetime.now(timezone.utc).isoformat(),
                    "skill": sk, "metric_key": cand["metric_key"], "metric_value": cand["metric_value"],
                    "consecutive_breaches": int(cand["consecutive_breaches"]), "min_breaches": min_breaches,
                    "reason": cand["reason"], "status": "queued_local",
                })
                fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                existing_keys.add(dedup_key)
                enqueued.append(record)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

    _emit_json({"ok": True, "schema": "skill-evolution-queue/v1", "queue_path": redact_text(str(queue_path)),
                "enqueued_count": len(enqueued), "enqueued": enqueued, "deduplicated": deduplicated, "below_threshold": below_threshold}, args)
    return 0


__all__ = ["auto_harvest_jev", "enqueue_evolution", "DEFAULT_HARVEST_STATE", "DEFAULT_EVOLUTION_QUEUE"]
