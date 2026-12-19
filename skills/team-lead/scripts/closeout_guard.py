#!/usr/bin/env python3
"""Deterministic, evidence-gated Goal closeout and contract traceability."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
from skill_runtime.git_version import resolve_skill_version
import workflow_state

_PRE_REVIEW_FAIL = re.compile(r"pre[-_ ]review(?:[-_ ]check)?[^|;.\n]*(?:exit\s*[=:]\s*1|remains?\s+blocked|\bblocked\b|\bfail(?:ed)?\b)", re.I)
_PRE_REVIEW_OK = re.compile(r"pre[-_ ]review(?:[-_ ]check)?[^|;.\n]*(?:exit\s*[=:]\s*0|\bok\b|\bpass(?:ed)?\b)", re.I)
_PR_RE = re.compile(r"(?:/pull/\d+|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+|\bpr[-_ ]?#?\d+\b)", re.I)


def _is_pr_field_value(value: object) -> bool:
    text = str(value or "").strip()
    if not text or text in {"—", "-"} or "local_only_not_pushed" in text.lower():
        return False
    return bool(_PR_RE.search(text) or re.fullmatch(r"#?\d+", text))


def _git_dir(skill_dir: Path) -> tuple[Path, Path] | None:
    for directory in (skill_dir, *skill_dir.parents):
        marker = directory / ".git"
        if marker.is_dir():
            return marker, marker
        if marker.is_file():
            content = marker.read_text(encoding="utf-8").strip()
            if content.startswith("gitdir:"):
                gitdir = Path(content.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (marker.parent / gitdir).resolve()
                common = gitdir / "commondir"
                if common.is_file():
                    value = Path(common.read_text(encoding="utf-8").strip())
                    common_dir = value if value.is_absolute() else (gitdir / value).resolve()
                else:
                    common_dir = gitdir
                return gitdir, common_dir
    return None


def _read_git_head_from_fs(skill_dir: Path) -> tuple[str | None, str | None]:
    found = _git_dir(skill_dir.resolve())
    if not found:
        return None, None
    gitdir, common = found
    head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
    if not head.startswith("ref:"):
        full = head if re.fullmatch(r"[0-9a-f]{40}", head, re.I) else None
    else:
        ref = head.split(":", 1)[1].strip()
        full = None
        for base in (gitdir, common):
            candidate = base / ref
            if candidate.is_file():
                value = candidate.read_text(encoding="utf-8").strip()
                if re.fullmatch(r"[0-9a-f]{40}", value, re.I):
                    full = value
                    break
        if not full:
            packed = common / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    value, _, name = line.partition(" ")
                    if name == ref and re.fullmatch(r"[0-9a-f]{40}", value):
                        full = value
                        break
    return (full[:8] if full else None), full


def _repo_root(path: Path) -> Path | None:
    for directory in (path.resolve(), *path.resolve().parents):
        if (directory / ".git").exists():
            return directory
    return None


def resolve_team_lead_contract_stamp(
    skill_dir: Path | None = None, *, allow_subprocess: bool = True
) -> dict[str, Any]:
    skill = (skill_dir or _SCRIPT_DIR.parent).resolve()
    skill_file = skill / "SKILL.md"
    runtime_sha = hashlib.sha256(skill_file.read_bytes()).hexdigest() if skill_file.is_file() else None
    baseline, full = _read_git_head_from_fs(skill)
    version = f"content@{runtime_sha[:12]}" if runtime_sha else "unknown"
    root = _repo_root(skill)
    real_skill_dirs = set()
    if root is not None:
        real_skill_dirs = {
            (root / "skills" / "team-lead").resolve(),
            (root / ".agents" / "skills" / "team-lead").resolve(),
        }
    if (
        allow_subprocess
        and getattr(subprocess.run, "__module__", "") == "subprocess"
        and root is not None
        and skill in real_skill_dirs
    ):
        try:
            resolved = resolve_skill_version(root, "team-lead")
            if resolved and resolved.version:
                version = resolved.version
        except (OSError, AttributeError, TypeError):
            pass
    declared = (
        f"team-lead@{baseline}"
        if baseline
        else (f"team-lead@{version}" if version != "unknown" else "team-lead@unknown")
    )
    return {
        "runtime_skill_sha256": runtime_sha,
        "repo_baseline_sha": baseline,
        "repo_baseline_full_sha": full,
        "skill_version": version,
        "declared_contract": declared,
        "version_known": runtime_sha is not None,
    }


def format_contract_header_line(skill_dir: Path | None = None) -> str:
    stamp = resolve_team_lead_contract_stamp(skill_dir)
    runtime = stamp["runtime_skill_sha256"] or "unknown"
    baseline = stamp["repo_baseline_sha"] or "unknown"
    return f"- 合同版本: {stamp['declared_contract']} · runtime_skill_sha256={runtime} · repo_baseline={baseline} · skill_version={stamp['skill_version']}"


def parse_contract_stamp(lines: Iterable[str]) -> dict[str, Any]:
    header = []
    for line in lines:
        if line.startswith("## "):
            break
        header.append(line)
    text = "\n".join(header)
    match = re.search(r"- 合同版本:\s*([^·\n]+)", text)
    declared = match.group(1).strip() if match else "team-lead@unknown"
    values = {key: value for key, value in re.findall(r"(runtime_skill_sha256|repo_baseline|skill_version)=([^·\s]+)", text)}
    runtime = values.get("runtime_skill_sha256")
    if runtime == "unknown": runtime = None
    baseline = values.get("repo_baseline")
    if baseline == "unknown": baseline = None
    return {"declared_contract": declared, "runtime_skill_sha256": runtime, "repo_baseline_sha": baseline,
            "skill_version": values.get("skill_version", "unknown"), "exact": bool(runtime and re.fullmatch(r"[0-9a-f]{64}", runtime, re.I))}


def ensure_safe_closeout_dir(raw_dir: str | Path) -> Path:
    candidate = Path(raw_dir).expanduser()
    if ".." in candidate.parts:
        raise ValueError("Refusing path traversal in closeout directory")
    if candidate.is_symlink():
        raise ValueError(f"Refusing symlinked closeout directory: {candidate}")
    current = Path(candidate.anchor) if candidate.is_absolute() else Path.cwd()
    for component in candidate.parts[1:] if candidate.is_absolute() else candidate.parts:
        current /= component
        if current.is_symlink() and str(current) not in {"/var", "/tmp", "/etc"}:
            raise ValueError(f"Refusing symlinked closeout path: {current}")
    resolved = candidate.resolve()
    if not resolved.is_dir():
        raise ValueError(f"Closeout directory does not exist: {resolved}")
    for name in (".queue.lock", "ledger.md", "queue.json", "state.sqlite"):
        if (resolved / name).is_symlink():
            raise ValueError(f"Refusing symlinked closeout artifact: {name}")
    return resolved


def _safe_read(path: Path) -> str:
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked closeout artifact: {path}")
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _event_has_pr(item: dict[str, Any]) -> bool:
    if "local_only_not_pushed" in str(item).lower():
        return False
    return bool(
        _is_pr_field_value(item.get("pr", ""))
        or _PR_RE.search(f"{item.get('ref', '')} {item.get('note', '')}")
        or item.get("event") in {"PR_MONITOR", "PR_CHECKS_GREEN", "PR_MERGED", "PR_CHECK_FAILED"}
    )


def _review_pass_is_valid(note: str) -> bool:
    cleaned = str(note)
    cleaned = re.sub(
        r"\b(?:no|zero|0|without)\s+(?:p[01]\s+)?(?:blocking|block(?:ed|ers?)?|fail(?:ed|ures?|s)?|findings?)\b",
        "",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(
        r"\b(?:non[-_ ]?blocking|unblock(?:ed|ing)?|fail[-_ ]closed|clear(?:s|ed|ing)?\s+review[-_ ]fail)\b",
        "",
        cleaned,
        flags=re.I,
    )
    return not bool(
        re.search(r"\b(?:v5\s*[:=]\s*fail|verdict\s*[:=]\s*fail|review[-_ ]fail|fail(?:ed)?|blocked)\b", cleaned, re.I)
    )


def evaluate_closeout_gate(handoff_dir: Path, *, require_review: bool | None = None, require_ci: bool | None = None,
                           allow_authorized_hold: bool = True, skill_dir: Path | None = None) -> dict[str, Any]:
    safe_dir = ensure_safe_closeout_dir(handoff_dir)
    ledger_path, queue_path = safe_dir / "ledger.md", safe_dir / "queue.json"
    _safe_read(ledger_path)
    queue = json.loads(_safe_read(queue_path)) if queue_path.is_file() else {}
    if queue and (
        not isinstance(queue, dict)
        or not isinstance(queue.get("tasks", []), list)
    ):
        raise ValueError("invalid queue.json")
    reduced = workflow_state.reduce_ledger(safe_dir)
    reasons: list[str] = []
    details: dict[str, Any] = {}
    gate = reduced.diagnostics.get("queue", {})
    incomplete = [
        str(t.get("task_id", ""))
        for t in queue.get("tasks", [])
        if str(t.get("status", "")).lower() not in workflow_state.TERMINAL
    ]
    if queue_path.is_file() and not gate.get("complete", not incomplete):
        reasons.append("incomplete_tasks")
        details["incomplete_tasks"] = incomplete
    if gate.get("missing_evidence"):
        reasons.append("missing_acceptance_evidence")
    if reduced.unresolved_events:
        reasons.append("unresolved_failures")
        details["unresolved_failures"] = sorted(
            {x.get("event") for x in reduced.unresolved_events}
        )
    if reduced.status == "needs_verification":
        reasons.append("unverified_reopen_closeout")
    epoch_events = [x for x in reduced.events if x.get("epoch") == reduced.epoch]
    authorized = any(
        x.get("event") in {"OWNER_DECISION", "GO_RECORDED", "DECISION"}
        and workflow_state.is_authorized_hold_note(x.get("note", ""))
        for x in epoch_events
    )
    authorized_hold = bool(authorized and allow_authorized_hold)
    effective_review = True if require_review is None else bool(require_review)
    passes = [
        x["event_seq"]
        for x in epoch_events
        if x.get("event") == "REVIEW_PASS" and _review_pass_is_valid(x.get("note", ""))
    ]
    fails = [
        x["event_seq"]
        for x in epoch_events
        if (x.get("event") == "REVIEW_FAIL" or x.get("EVT") == "REVIEW_FAIL")
        and workflow_state.review_is_blocking(
            x.get("note"), x.get("severity"), x.get("blocking")
        )
    ]
    if effective_review and (
        not passes or (fails and max(fails) >= max(passes))
    ):
        reasons.append("missing_required_review_pass")
    blocked = False
    for item in epoch_events:
        note = item.get("note", "")
        if _PRE_REVIEW_FAIL.search(note) and not re.search(r"exit\s*[=:]\s*0", note, re.I):
            blocked = True
        elif item.get("event") in {"RESOLVED", "REVIEW_PASS", "DONE", "TASK_DONE"}:
            if _PRE_REVIEW_OK.search(note) or (
                item.get("event") == "REVIEW_PASS"
                and _review_pass_is_valid(note)
                and not re.search(r"pre[-_ ]review", note, re.I)
            ):
                blocked = False
    if blocked:
        reasons.append("pre_review_blocked")
    has_pr = any(_is_pr_field_value(t.get("pr", "")) for t in queue.get("tasks", [])) or any(
        _event_has_pr(x) for x in epoch_events
    )
    effective_ci = (
        bool(has_pr or reduced.diagnostics.get("pr_monitor_pending") or "PR_CHECK_FAILED" in reduced.failures)
        if require_ci is None else bool(require_ci)
    )
    if effective_ci and not authorized_hold:
        if reduced.diagnostics.get("pr_monitor_pending"):
            reasons.append("ci_pending_or_timeout")
        if "PR_CHECK_FAILED" in reduced.failures:
            reasons.append("ci_check_failed")
    return {
        "ok": not reasons,
        "decision": "allow" if not reasons else "blocked",
        "reasons": reasons,
        "authorized_hold": authorized_hold,
        "has_pr": has_pr,
        "require_review": effective_review,
        "require_ci": effective_ci,
        "contract_stamp": resolve_team_lead_contract_stamp(
            skill_dir, allow_subprocess=True
        ),
        "details": details,
    }


def _append_goal_done(
    handoff_dir: Path, gate: dict[str, Any], *, note: str, ref: str, model: str,
    problem_id: str, execution_epoch: int
) -> None:
    path = handoff_dir / "ledger.md"
    text = _safe_read(path)
    stamp = gate["contract_stamp"]
    tag = (note + " " if note else "") + (
        "HOLD_AUTHORIZED" if gate["authorized_hold"] else ""
    )
    fields = [
        "EVT=GOAL_DONE",
        f"id=E{_next_id(text)}",
        f"problem_id={problem_id}",
        f"execution_epoch={execution_epoch}",
        f"ref={ref}",
        f"contract={stamp['declared_contract']}",
        f"runtime_skill_sha256={stamp['runtime_skill_sha256'] or 'unknown'}",
        f"repo_baseline={stamp['repo_baseline_sha'] or 'unknown'}",
        f"skill_version={stamp['skill_version']}",
    ]
    if model:
        fields.append(f"model={model}")
    if tag.strip():
        fields.append(f"note={tag.strip().replace('|', '/')}")
    line = datetime.now().astimezone().isoformat(timespec="seconds")
    workflow_state._atomic_text(
        path,
        text.rstrip() + "\n- " + line + " | " + " | ".join(fields) + "\n",
    )


def _next_id(text: str) -> int:
    nums = [int(x) for x in re.findall(r"\bid=E(\d+)\b", text)]
    return max(nums, default=0) + 1


def perform_goal_closeout(handoff_dir: Path, *, require_review: bool | None = None, require_ci: bool | None = None,
                          allow_authorized_hold: bool = True, note: str = "", ref: str = "receipt.md", model: str = "",
                          dry_run: bool = False, skill_dir: Path | None = None, **_: Any) -> dict[str, Any]:
    safe_dir = ensure_safe_closeout_dir(handoff_dir)
    gate = evaluate_closeout_gate(safe_dir, require_review=require_review, require_ci=require_ci, allow_authorized_hold=allow_authorized_hold, skill_dir=skill_dir)
    result = {**gate, "goal_done_written": False, "dry_run": dry_run}
    if not gate["ok"] or dry_run:
        return result
    _append_goal_done(
        safe_dir,
        gate,
        note=note,
        ref=ref,
        model=model,
        problem_id=workflow_state.reduce_ledger(safe_dir).problem_id,
        execution_epoch=workflow_state.reduce_ledger(safe_dir).epoch,
    )
    queue_path = safe_dir / "queue.json"
    if queue_path.is_file():
        queue = json.loads(_safe_read(queue_path))
        queue["status"] = "done"
        workflow_state._atomic_text(
            queue_path,
            json.dumps(queue, ensure_ascii=False, indent=2) + "\n",
        )
        try:
            from state_store import sync_to_sqlite
            sync_to_sqlite(safe_dir, queue, [{"evt": "GOAL_DONE", "ref": ref, "note": note}])
        except (ImportError, OSError):
            pass
    result["goal_done_written"] = True
    return result


def add_closeout_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser("closeout", aliases=["goal-done"], help="Gate and record Goal closeout.")
    parser.add_argument("--handoff-dir", "--handoff", "--dir", "--root", dest="handoff_dir", required=True)
    parser.add_argument("--no-review-required", action="store_true")
    parser.add_argument("--no-ci-required", action="store_true")
    parser.add_argument("--disallow-authorized-hold", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ref", default="receipt.md")
    parser.add_argument("--note", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--json", action="store_true", default=True)


def run_closeout_command(args: Any) -> int:
    result = perform_goal_closeout(
        Path(args.handoff_dir),
        require_review=not args.no_review_required,
        require_ci=None if not args.no_ci_required else False,
        allow_authorized_hold=not args.disallow_authorized_hold,
        note=args.note,
        ref=args.ref,
        model=args.model,
        dry_run=args.dry_run,
    )
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0 if result["ok"] else 1
