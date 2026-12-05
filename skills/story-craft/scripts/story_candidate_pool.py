#!/usr/bin/env python3
"""Idempotent local narrative candidate pool for `story-craft` (`TK-13`, Zero Auto-Publish)."""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from skill_runtime.cli_contract import SelfDisclosingArgumentParser, redact_payload, redact_text  # noqa: E402
from skill_runtime.hybrid_rag import ACI_MAX_BYTES, RagDoc, _read_bounded, _safe_root  # noqa: E402
from story_rag import DEFAULT_HANDOFF_ROOT, _PR_RE, _SHA_RE, _sanitize_doc, _scrub, extract_four_elements  # noqa: E402

DEFAULT_POOL_PATH = Path.home() / ".local" / "state" / "story-craft" / "candidates.jsonl"
DEFAULT_WATERMARK_PATH = Path.home() / ".local" / "state" / "story-craft" / "ingest-watermark.json"
_GOAL_DONE_EVENT_RE = re.compile(r"^\s*-\s*\d{4}-\d{2}-\d{2}T[^|\n]+\|\s*EVT=GOAL_DONE\b", re.IGNORECASE)
_TERMINAL_GOAL_EVENT_RE = re.compile(
    r"^\s*-\s*\d{4}-\d{2}-\d{2}T[^|\n]+\|\s*EVT=(?:GOAL_DONE|GOAL_CANCELLED|GOAL_CANCELED|GOAL_SUPERSEDED|GOAL_ABANDONED)\b",
    re.IGNORECASE,
)
_COMPLETION_EVENT_RE = re.compile(r"^\s*-\s*\d{4}-\d{2}-\d{2}T[^|\n]+\|\s*EVT=(?:GOAL_DONE|DONE|PR_MONITOR)\b", re.IGNORECASE)
_EXCLUDED_OUTCOME_RE = re.compile(
    r"(?:(?:outcome|status|result)\s*=\s*(?:superseded|cancelled|canceled|aborted|dropped|abandoned)\b|\b(?:cancelled|canceled|superseded|abandoned)\b)",
    re.IGNORECASE,
)
_BAD_RECEIPT_RE = re.compile(
    r"(?i)(?:\b(?:V5\s*=\s*FAIL|NOT\s+merged|no\s+evidence\s+yet|only\s+an\s+instruction|PR_CHECK_FAILED|WORKFLOW_FAILED|awaiting\s+review)\b|"
    r"\b(?:do\s+not|don't|never|cannot|must\s+not)\s+(?:record|mark|set|write|claim)\b|\bTODO\s*:)"
)
_ANCHORED_VERDICT_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:V5\s*=\s*PASS|(?:Verdict|Outcome|Status)\**\s*[:=]\s*`?(?:V5\s*=\s*PASS|PASS|PR_MERGED)`?)(?:\*\*)?\s*$"
)
_ANCHORED_PROVENANCE_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:Commit(?:\s+SHA)?|Merged\s+PR|PR\s+URL|Merge\s+Commit|Head\s+SHA|PR|SHA)\**\s*[:=]\s*"
    r"(?:`?([0-9a-f]{7,40})`?|(https?://\S+/pull/\d+|#\d+))"
)
_BARE_COMMIT_RE = re.compile(r"\b(?:merge_commit_sha|commit_sha|head_sha|merge_sha|commit|sha)\s*[=:]\s*`?([0-9a-f]{7,40})`?\b", re.IGNORECASE)
_RAW_PII_CHECK_RE = re.compile(
    r"(?i)(?:/(?:Users|home)/[^/\s\"'<>]+|/Volumes/[^/\s\"'<>]+|"
    r"\b(?:ghp_[A-Za-z0-9_-]{8,}|github_pat_[A-Za-z0-9_]{8,}|lin_api_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,})\b)"
)


class CandidatePoolParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        safe_msg, _ = _scrub(message, 180)
        sys.stderr.write(f"story_candidate_pool.py: {safe_msg}\n")
        sys.stderr.write("Usage: story_candidate_pool.py {ingest-completed-goals,list} [--json]\n")
        sys.stderr.write("Reference: skills/story-craft/SKILL.md\n")
        raise SystemExit(2)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ensure_private_parent(path: Path) -> Path:
    resolved = path.expanduser(); resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try: os.chmod(resolved.parent, 0o700)
    except OSError: pass
    return resolved


def _atomic_write_private(path: Path, content: str) -> None:
    target = _ensure_private_parent(path); tmp = target.parent / f".{target.name}.tmp.{os.getpid()}"
    try:
        with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, 0o600); os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _ledger_sections(ledger_text: str) -> tuple[list[str], list[list[str]]]:
    section = ""
    event_lines: list[str] = []
    task_rows: list[list[str]] = []
    has_events_hdr = bool(re.search(r"(?m)^##\s+Events\b", ledger_text))
    for raw_ln in ledger_text.splitlines():
        s = raw_ln.strip()
        if s.startswith("## "):
            hdr = s[3:].strip().lower()
            section = "tasks" if hdr.startswith("tasks") else ("events" if hdr.startswith("events") else "other")
            continue
        if section == "events" or not has_events_hdr:
            if s.startswith("-"):
                event_lines.append(raw_ln)
        if section == "tasks" and s.startswith("|"):
            cols = [c.strip() for c in s.strip("|").split("|")]
            if len(cols) >= 5 and cols[0] not in {"ID", ""} and not all(set(c) <= {"-", ":"} for c in cols):
                task_rows.append(cols)
    return event_lines, task_rows


def _has_valid_goal_done(ledger_text: str, goal_dir: Path | None = None) -> bool:
    header_part = re.split(r"(?m)^##\s+", ledger_text, maxsplit=1)[0]
    if re.search(
        r"(?im)^-\s*(?:status|goal_status|状态)\s*:\s*(?:planning|in_progress|accepting|blocked|cancelled|canceled|superseded|abandoned)\b",
        header_part,
    ):
        return False
    event_lines, task_rows = _ledger_sections(ledger_text)
    terminal_events = [
        ln for ln in event_lines
        if _TERMINAL_GOAL_EVENT_RE.match(ln) or re.match(r"^\s*-\s*\d{4}-\d{2}-\d{2}T[^|\n]+\|\s*EVT=GOAL_", ln, re.IGNORECASE)
    ]
    done_lines = [ln for ln in event_lines if _GOAL_DONE_EVENT_RE.match(ln)]
    last_terminal = terminal_events[-1] if terminal_events else (done_lines[-1] if done_lines else "")
    if not last_terminal or not _GOAL_DONE_EVENT_RE.match(last_terminal) or _EXCLUDED_OUTCOME_RE.search(last_terminal) or _BAD_RECEIPT_RE.search(last_terminal):
        return False
    for cols in task_rows:
        if cols[4].strip().lower() in {"in_progress", "planned", "ready", "blocked", "in_review", "changes_requested", "handback"}:
            return False
    if goal_dir is not None:
        qpath = goal_dir / "queue.json"
        if qpath.is_file() and not qpath.is_symlink():
            try:
                qdoc = json.loads(qpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            if isinstance(qdoc, Mapping):
                qstatus = str(qdoc.get("status") or "").strip().lower()
                if qstatus in {"planning", "in_progress", "accepting", "blocked", "cancelled", "canceled", "superseded", "abandoned"}:
                    return False
                qtasks = [t for t in (qdoc.get("tasks") or []) if isinstance(t, Mapping)]
                if any(str(t.get("status") or "").strip().lower() in {"in_progress", "planned", "ready", "blocked", "in_review", "changes_requested", "handback"} for t in qtasks):
                    return False
    return True


def _has_completion_evidence(goal_dir: Path, ledger_text: str, *, safe_root: Path | None = None) -> dict[str, Any]:
    root = safe_root or goal_dir.parent
    event_lines, task_rows = _ledger_sections(ledger_text)
    prs: list[str] = []
    shas: list[str] = []

    for ln in event_lines:
        if not _COMPLETION_EVENT_RE.match(ln) or _BAD_RECEIPT_RE.search(ln) or _EXCLUDED_OUTCOME_RE.search(ln):
            continue
        if "EVT=PR_MONITOR" in ln.upper() and "PR_MERGED" not in ln.upper():
            continue
        for m in _PR_RE.finditer(ln):
            if m.group(0) not in prs:
                prs.append(m.group(0))
        for m in (*_SHA_RE.finditer(ln), *_BARE_COMMIT_RE.finditer(ln)):
            tok = m.group(1)[:12]
            if not tok.isdigit() and tok not in shas:
                shas.append(tok)

    for cols in task_rows:
        if len(cols) >= 6 and cols[4].strip().lower() == "done":
            cell = cols[5].strip()
            if cell and cell not in {"—", "-", "N/A", "none"} and not _BAD_RECEIPT_RE.search(cell):
                for m in _PR_RE.finditer(cell):
                    if m.group(0) not in prs:
                        prs.append(m.group(0))
                for hm in re.finditer(r"\b([0-9a-f]{7,40})\b", cell, re.IGNORECASE):
                    tok = hm.group(1)[:12]
                    if not tok.isdigit() and tok not in shas:
                        shas.append(tok)

    rdir = goal_dir / "receipts"
    rfiles = [rf for rf in (sorted(rdir.glob("*.md")) if (not rdir.is_symlink() and rdir.is_dir()) else []) if not rf.is_symlink()]
    ordered_rfiles = sorted(rfiles, key=lambda p: (0 if p.name == "FINAL_REPORT.md" else 1, p.name))[:6]
    verified_receipts: list[str] = []
    for rf in ordered_rfiles:
        if not rf.is_file() or rf.stat().st_size <= 24:
            continue
        rtxt = _read_bounded(rf, root, 65536)
        if not rtxt.strip() or _BAD_RECEIPT_RE.search(rtxt):
            continue
        r_prs = [m.group(0) for m in _PR_RE.finditer(rtxt)]
        r_shas = [m.group(1)[:12] for m in (*_SHA_RE.finditer(rtxt), *_BARE_COMMIT_RE.finditer(rtxt)) if not m.group(1)[:12].isdigit()]
        prov_matches = list(_ANCHORED_PROVENANCE_RE.finditer(rtxt))
        for pm in prov_matches:
            if pm.group(1) and not pm.group(1)[:12].isdigit() and pm.group(1)[:12] not in r_shas:
                r_shas.append(pm.group(1)[:12])
            if pm.group(2) and pm.group(2) not in r_prs:
                r_prs.append(pm.group(2))
        has_provenance = bool(prov_matches or r_prs or r_shas or prs or shas)
        if (rf.name == "FINAL_REPORT.md" and has_provenance) or (_ANCHORED_VERDICT_RE.search(rtxt) and has_provenance) or prov_matches:
            verified_receipts.append(rf.name)
            for p in r_prs:
                if p not in prs:
                    prs.append(p)
            for tok in r_shas:
                if tok not in shas:
                    shas.append(tok)

    has_final_report = "FINAL_REPORT.md" in verified_receipts
    return {
        "verified": bool(prs or shas), "prs": [_scrub(p, 96)[0] for p in prs[:3]],
        "commits": shas[:3], "has_final_report": has_final_report,
        "receipt_files": [_scrub(name, 64)[0] for name in verified_receipts[:4]],
    }


def _build_goal_rag_doc(gdir: Path, safe_root: Path) -> tuple[RagDoc | None, str, list[Path]]:
    spec_p, ledger_p, rdir = gdir / "spec.md", gdir / "ledger.md", gdir / "receipts"
    ledger_txt = _read_bounded(ledger_p, safe_root)
    if not ledger_txt.strip():
        return None, "", []
    spec_txt = _read_bounded(spec_p, safe_root)
    rfiles = [rf for rf in (sorted(rdir.glob("*.md")) if (not rdir.is_symlink() and rdir.is_dir()) else []) if not rf.is_symlink()]
    ordered_rfiles = sorted(rfiles, key=lambda p: (0 if p.name == "FINAL_REPORT.md" else 1, p.name))[:6]
    rtexts = [_read_bounded(rf, safe_root, 65536) for rf in ordered_rfiles]
    combined = "\n".join(x for x in (spec_txt, ledger_txt, *rtexts) if x)
    if not combined.strip():
        return None, ledger_txt, ordered_rfiles
    title = next((ln.lstrip("# ").strip() for ln in combined.splitlines() if ln.startswith("# ")), gdir.name)
    owned = re.findall(r"`([A-Za-z0-9_./*-]+(?:/[A-Za-z0-9_./*-]+)+)`", spec_txt)
    evts = re.findall(r"EVT=([A-Z0-9_]+)", ledger_txt)
    summary = next((ln.strip("-* ").strip() for ln in (spec_txt or ledger_txt).splitlines() if ln.strip() and not ln.startswith("#")), title)[:240]
    paths = tuple(p.name for p in (spec_p, ledger_p, *ordered_rfiles) if not p.is_symlink() and p.is_file())
    mtime = str(int(ledger_p.stat().st_mtime)) if ledger_p.is_file() else "0"
    doc = RagDoc(
        f"handoff:{gdir.name}", "handoff", title, summary, combined[:16_000],
        tuple(dict.fromkeys([gdir.name, *evts[-4:], *owned[:8]])), paths, mtime,
        {"goal_id": gdir.name, "events": evts[-6:], "owned_paths": owned[:10]},
    )
    return doc, ledger_txt, ordered_rfiles


def _read_pool_records(pool_path: Path) -> list[dict[str, Any]]:
    if not pool_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in filter(str.strip, pool_path.read_text(encoding="utf-8").splitlines()):
        try:
            if isinstance(obj := json.loads(line), dict) and obj.get("candidate_id"):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def ingest_completed_goals(
    *, handoff_root: Path = DEFAULT_HANDOFF_ROOT, goal_filter: str = "",
    pool_path: Path = DEFAULT_POOL_PATH, watermark_path: Path = DEFAULT_WATERMARK_PATH,
) -> dict[str, Any]:
    safe_dir = _safe_root(Path(handoff_root), allow_external_volume=True)
    if safe_dir is None or not os.access(safe_dir, os.R_OK | os.X_OK):
        bad_root, _ = _scrub(str(handoff_root), 140)
        raise FileNotFoundError(f"handoff root not found or unsafe: {bad_root}")

    resolved_pool = _ensure_private_parent(pool_path)
    resolved_wm = _ensure_private_parent(watermark_path)
    wm_doc: dict[str, Any] = {"schema": "story-craft-ingest-watermark/v1", "ingested_goals": {}}
    if resolved_wm.is_file():
        try:
            loaded = json.loads(resolved_wm.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                wm_doc.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
    ingested_wm: dict[str, str] = dict(wm_doc.get("ingested_goals") or {})

    goal_dirs = [
        p for p in sorted(safe_dir.iterdir(), key=lambda d: d.name)
        if not p.is_symlink() and p.is_dir() and not p.name.startswith(("_", "."))
        and (not goal_filter or p.name == goal_filter)
    ]

    lock_fd = os.open(str(resolved_pool.parent / ".candidates.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    added: list[dict[str, Any]] = []
    deduplicated: list[str] = []
    skipped_incomplete: list[str] = []
    rejected_unsafe: list[str] = []

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        existing_rows = _read_pool_records(resolved_pool)
        existing_ids = {str(r["candidate_id"]) for r in existing_rows}

        fd = os.open(str(resolved_pool), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.chmod(resolved_pool, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            for gdir in goal_dirs:
                cid = f"story:{_scrub(gdir.name, 96)[0]}"
                if cid in existing_ids:
                    deduplicated.append(cid)
                    ingested_wm.setdefault(gdir.name, _now_iso())
                    continue

                raw_doc, ledger_txt, _rfiles = _build_goal_rag_doc(gdir, safe_dir)
                if raw_doc is None or not _has_valid_goal_done(ledger_txt, gdir):
                    skipped_incomplete.append(gdir.name)
                    continue

                evidence = _has_completion_evidence(gdir, ledger_txt, safe_root=safe_dir)
                if not evidence["verified"]:
                    skipped_incomplete.append(gdir.name)
                    continue

                clean_doc, doc_redactions = _sanitize_doc(raw_doc)
                elements = extract_four_elements(clean_doc, {"score": 1.0, "snippet": clean_doc.summary}, doc_redactions)
                candidate = redact_payload({
                    "schema": "story-craft-candidate/v1", "candidate_id": cid, "goal_id": elements["goal_id"],
                    "title": elements["title"], "ingested_at": _now_iso(), "status": "queued_local",
                    "auto_publish": False, "desensitized": True, "completion_evidence": evidence,
                    "provenance": elements["provenance"], "pivot": elements["pivot"], "delta": elements["delta"],
                    "takeaway": elements["takeaway"], "redactions_applied": elements["redactions_applied"],
                })
                serialized = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
                if _RAW_PII_CHECK_RE.search(serialized):
                    rejected_unsafe.append(cid)
                    continue
                fh.write(serialized + "\n")
                existing_ids.add(cid)
                ingested_wm[gdir.name] = candidate["ingested_at"]
                added.append(candidate)

        wm_doc["updated_at"] = _now_iso()
        wm_doc["ingested_goals"] = ingested_wm
        _atomic_write_private(resolved_wm, json.dumps(wm_doc, ensure_ascii=False, indent=2) + "\n")
    finally:
        try: fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally: os.close(lock_fd)

    return redact_payload({
        "ok": True, "schema": "story-craft-candidate-ingest/v1", "pool_path": redact_text(str(resolved_pool)),
        "watermark_path": redact_text(str(resolved_wm)), "auto_publish": False, "scanned_goals": len(goal_dirs),
        "added_count": len(added), "deduplicated_count": len(deduplicated),
        "skipped_incomplete_count": len(skipped_incomplete), "rejected_unsafe_count": len(rejected_unsafe),
        "added_ids": [c["candidate_id"] for c in added[:30]], "deduplicated_ids": deduplicated[:30],
    })


def list_candidates(*, status_filter: str = "queued_local", pool_path: Path = DEFAULT_POOL_PATH) -> dict[str, Any]:
    resolved = pool_path.expanduser()
    latest_by_id = {str(r["candidate_id"]): r for r in _read_pool_records(resolved)}
    items = [it for it in latest_by_id.values() if status_filter == "all" or str(it.get("status")) == status_filter]
    payload: dict[str, Any] = redact_payload({
        "ok": True, "schema": "story-craft-candidate-list/v1", "pool_path": redact_text(str(resolved)),
        "status_filter": status_filter, "total_count": len(items), "auto_publish": False, "candidates": items[:40],
    })
    while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > ACI_MAX_BYTES and payload["candidates"]:
        payload["candidates"].pop()
        payload["truncated"] = True
    return payload


def build_parser() -> CandidatePoolParser:
    p = CandidatePoolParser(prog="story_candidate_pool.py", description="Local sanitized narrative candidate pool.")
    sub = p.add_subparsers(dest="subcommand", required=True, parser_class=CandidatePoolParser)
    ing = sub.add_parser("ingest-completed-goals", help="Ingest completed goals with verified evidence.")
    ing.add_argument("--handoff-root", default=str(DEFAULT_HANDOFF_ROOT)); ing.add_argument("--goal", default="")
    ing.add_argument("--pool-path", default=str(DEFAULT_POOL_PATH)); ing.add_argument("--watermark-path", default=str(DEFAULT_WATERMARK_PATH))
    ing.add_argument("--json", action="store_true")
    lst = sub.add_parser("list", help="List sanitized local narrative candidates.")
    lst.add_argument("--status", choices=("queued_local", "all"), default="queued_local")
    lst.add_argument("--pool-path", default=str(DEFAULT_POOL_PATH)); lst.add_argument("--json", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        out = ingest_completed_goals(handoff_root=Path(args.handoff_root), goal_filter=args.goal, pool_path=Path(args.pool_path), watermark_path=Path(args.watermark_path)) if args.subcommand == "ingest-completed-goals" else list_candidates(status_filter=args.status, pool_path=Path(args.pool_path))
    except (OSError, ValueError) as exc:
        safe_err, _ = _scrub(str(exc), 180)
        err = {"ok": False, "skill": "story-craft", "error": safe_err, "reference": "skills/story-craft/SKILL.md"}
        sys.stderr.write(f"story_candidate_pool.py: {safe_err}\nReference: skills/story-craft/SKILL.md\n")
        if getattr(args, "json", False):
            print(json.dumps(err, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2 if getattr(args, "json", False) else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
