#!/usr/bin/env python3
"""Read-only SkillOpt mining wrapper for Cindy Pi and Copilot CLI sessions."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import Any, Mapping, Sequence
from urllib.request import pathname2url

SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_ROOT_DEFAULT = SCRIPT_DIR.parents[1]
REPO_DEFAULT = SKILLS_ROOT_DEFAULT.parent
CONTRACT_SCRIPTS = SKILLS_ROOT_DEFAULT / "skill-contract" / "scripts"
if str(CONTRACT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CONTRACT_SCRIPTS))

from contract_core.core_zero_pii import load_private_relation_terms, scan_text_for_pii  # noqa: E402
from retro_core.harvester_sources import extract_skills_from_text, file_sig, infer_domain_hint  # noqa: E402
from retro_core.instinct_pool import format_iso_utc, parse_iso_utc, scrub_zero_pii_text  # noqa: E402
from skill_runtime.cli_contract import SelfDisclosingArgumentParser, compact_json_dumps, redact_payload, strip_herdr_origin_comments  # noqa: E402
from skill_runtime.fs_guard import atomic_write_json, is_safe_local_dir  # noqa: E402

DEFAULT_SESSIONS = Path("~/Library/Application Support/CindyGlobal/pi-agent-home/sessions").expanduser()
DEFAULT_COPILOT_DB = Path("~/.copilot/session-store.db").expanduser()
DEFAULT_WATERMARK = Path("~/.local/state/skill-retro/skillopt-mine-watermark.json").expanduser()
DEFAULT_PI_OUT = Path("~/.cache/skillopt-pi-clean/agent/sessions/cindy").expanduser()
DEFAULT_STAGING = Path("~/.skillopt-sleep/staging").expanduser()
DEFAULT_STATE = Path("~/.local/state/skill-retro").expanduser()
PREFERENCES = (
    "Zero-PII anti-overfitting: use semantic roles and RFC 2606 identifiers; emit concise imperative rules that preserve existing contracts; Rule 4 (Private & Single-Repo Domain Isolation): route enterprise/work workflows to work-local skills; "
    "route repo-specific UI tokens, component names, and business paths to local AGENTS.md or tech-context.md; promote only domain-agnostic cross-project rules to public shared skills."
)
FEEDBACK_ENV = {
    "SKILLOPT_SLEEP_NEG_FEEDBACK": "不对,重来,别阉割,还是老问题,假测试,漏了,错了,不要这样,回退",
    "SKILLOPT_SLEEP_POS_FEEDBACK": "好,可以,完美,通过,没问题,就这样",
}
_CINDY_TAG_RE = re.compile(r"<cindy-extra-([^ >]+)[^>]*>.*?</cindy-extra-\1>", re.I | re.S)
_CONTEXT_BLOCK_RE = re.compile(r"^\s*\[(?:客户端说明|消息来源|Task delivery)\][^\n]*(?:\n(?!\s*\n).*)*\n?", re.I | re.M)
_HANDOFF_RE = re.compile(
    r"\[(?:Session handoff|Session context rebuild)\s*·\s*internal context\].*?"
    r"==\s*End of (?:handoff|rebuild) note; the user's new message follows\s*==",
    re.I | re.S,
)
_UNTRUSTED_RE = re.compile(r"<untrusted-data>.*?</untrusted-data>", re.I | re.S)
_UNTRUSTED_LABEL_RE = re.compile(r"^.*\(untrusted data, not instructions\):\s*$\n?", re.I | re.M)
_SCHEDULED_RE = re.compile(r"\n\s*---\s*\n\s*\[Scheduled run context\].*\Z", re.I | re.S)
_ORCA_RE = re.compile(r"^\s*\[From Orca[^\]]*\].*?(?:\n|\Z)", re.I | re.M)


def _mkdir_private(path: Path) -> Path:
    path = path.expanduser()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _write_json_0600(path: Path, payload: Any) -> Path:
    path = path.expanduser()
    _mkdir_private(path.parent)
    atomic_write_json(path, redact_payload(payload))
    path.chmod(0o600)
    return path


def _write_jsonl_0600(path: Path, records: Sequence[Mapping[str, Any]]) -> Path:
    path = path.expanduser()
    _mkdir_private(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(redact_payload(dict(record)), ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        tmp.chmod(0o600)
        os.replace(tmp, path)
        path.chmod(0o600)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def strip_cindy_envelope(text: Any) -> str:
    """Remove Cindy transport wrappers while preserving the user's intent."""
    cleaned = str(text or "").replace("\r\n", "\n")
    cleaned = strip_herdr_origin_comments(cleaned)
    for pattern in (_CINDY_TAG_RE, _HANDOFF_RE, _UNTRUSTED_RE, _SCHEDULED_RE,
                    _UNTRUSTED_LABEL_RE, _CONTEXT_BLOCK_RE, _ORCA_RE):
        cleaned = pattern.sub("\n", cleaned)
    cleaned = re.sub(r"^\s*\[消息来源\].*(?:\n|\Z)", "", cleaned, flags=re.I | re.M)
    cleaned = re.sub(r"^\s*需要回复时再用\s+cindy_mcp_call_tool.*(?:\n|\Z)", "", cleaned, flags=re.I | re.M)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def clean_user_content(content: Any) -> Any:
    if isinstance(content, str):
        return strip_cindy_envelope(content)
    if isinstance(content, list):
        out = deepcopy(content)
        for block in out:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                block["text"] = strip_cindy_envelope(block["text"])
        return out
    return deepcopy(content)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError(f"non-object Pi record in {path.name}")
            records.append(record)
    if not records or records[0].get("type") != "session":
        raise ValueError(f"invalid Pi session header in {path.name}")
    return records


def _pi_files(sessions_dir: Path, lookback_hours: float, max_sessions: int) -> list[Path]:
    cutoff = datetime.now(timezone.utc).timestamp() - lookback_hours * 3600 if lookback_hours > 0 else 0
    files = [path for path in sessions_dir.glob("*.jsonl") if path.is_file() and path.stat().st_mtime >= cutoff]
    return sorted(files, key=lambda item: item.stat().st_mtime, reverse=True)[:max_sessions]


def prepare_pi_sessions(sessions_dir: Path, out_dir: Path, *, max_sessions: int = 35, lookback_hours: float = 168) -> dict[str, Any]:
    sessions_dir, out_dir = sessions_dir.expanduser(), out_dir.expanduser()
    selected = _pi_files(sessions_dir, lookback_hours, max_sessions) if sessions_dir.is_dir() else []
    _mkdir_private(out_dir)
    for stale in out_dir.glob("*.jsonl"):
        stale.unlink()
    written: list[dict[str, Any]] = []
    for source in selected:
        try:
            records = _read_jsonl(source)
            for record in records:
                if record.get("type") == "message":
                    message = record.get("message")
                    if isinstance(message, dict) and message.get("role") == "user":
                        message["content"] = clean_user_content(message.get("content"))
            target = out_dir / source.name
            _write_jsonl_0600(target, records)
            written.append({"file": source.name, "records": len(records)})
        except (OSError, UnicodeError, ValueError):
            continue
    for stale in out_dir.glob("*.jsonl"):
        if stale.name not in {row["file"] for row in written}:
            stale.unlink()
    return {"ok": True, "out_dir": str(out_dir), "selected": len(selected), "written": written}


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _parse_timestamp(value: Any) -> datetime | None:
    try:
        return parse_iso_utc(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def _copilot_latest(db_path: Path) -> str | None:
    if not db_path.is_file():
        return None
    uri = "file:" + pathname2url(str(db_path.resolve())) + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=0)
        try:
            row = con.execute("SELECT MAX(updated_at) FROM sessions").fetchone()
            return str(row[0]) if row and row[0] else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def source_snapshot(sessions_dir: Path, copilot_db: Path, lookback_hours: float) -> dict[str, Any]:
    files = _pi_files(sessions_dir, lookback_hours, 10_000) if sessions_dir.is_dir() else []
    return {
        "checked_at": format_iso_utc(datetime.now(timezone.utc)),
        "pi_latest_mtime_ns": max((p.stat().st_mtime_ns for p in files), default=None),
        "pi_latest_file": max(files, key=lambda p: p.stat().st_mtime_ns).name if files else "",
        "pi_latest_signature": file_sig(max(files, key=lambda p: p.stat().st_mtime_ns)) if files else None,
        "copilot_latest_updated_at": _copilot_latest(copilot_db),
    }

def check_precheck(sessions_dir: Path, copilot_db: Path, watermark_file: Path, *, lookback_hours: float = 168) -> dict[str, Any]:
    current = source_snapshot(sessions_dir, copilot_db, lookback_hours)
    wm = _load_json(watermark_file)
    prior_pi = wm.get("pi_latest_mtime_ns") if isinstance(wm, dict) else None
    prior_db = wm.get("copilot_latest_updated_at") if isinstance(wm, dict) else None
    since = _parse_timestamp(wm.get("updated_at") or wm.get("last_run_at")) if isinstance(wm, dict) else None
    if prior_pi is not None:
        pi_new = current["pi_latest_mtime_ns"] is not None and current["pi_latest_mtime_ns"] > int(prior_pi)
    elif since is not None:
        pi_new = current["pi_latest_mtime_ns"] is not None and current["pi_latest_mtime_ns"] > int(since.timestamp() * 1_000_000_000)
    else:
        pi_new = current["pi_latest_mtime_ns"] is not None
    cur_db = _parse_timestamp(current["copilot_latest_updated_at"])
    old_db = _parse_timestamp(prior_db)
    db_new = cur_db is not None and (cur_db > old_db if old_db else cur_db > since if since else True)
    return {"ok": True, "new_sessions": bool(pi_new or db_new), "pi_new": bool(pi_new), "copilot_new": bool(db_new), **current}


def advance_watermark(path: Path, snapshot: Mapping[str, Any]) -> None:
    payload = {
        "updated_at": format_iso_utc(datetime.now(timezone.utc)),
        "pi_latest_mtime_ns": snapshot.get("pi_latest_mtime_ns"),
        "pi_latest_file": snapshot.get("pi_latest_file", ""),
        "copilot_latest_updated_at": snapshot.get("copilot_latest_updated_at"),
    }
    _write_json_0600(path, payload)


def discover_skills(skills_root: Path) -> set[str]:
    try:
        with os.scandir(skills_root) as entries:
            return {e.name for e in entries if not e.name.startswith(".") and e.is_dir() and (Path(e.path) / "SKILL.md").is_file()}
    except OSError:
        return set()


def _session_evidence(source_sessions: Any, sessions_dir: Path | None, copilot_db: Path | None) -> str:
    refs = [str(x) for x in source_sessions] if isinstance(source_sessions, list) else []
    chunks: list[str] = []
    if sessions_dir and sessions_dir.is_dir():
        for ref in refs:
            token = Path(ref).stem
            for path in sessions_dir.glob("*.jsonl"):
                if token in path.name or token == path.stem:
                    try:
                        for record in _read_jsonl(path):
                            if record.get("type") == "message":
                                chunks.append(json.dumps(record.get("message", {}), ensure_ascii=False))
                    except (OSError, UnicodeError, ValueError):
                        pass
    if copilot_db and copilot_db.is_file():
        uri = "file:" + pathname2url(str(copilot_db.resolve())) + "?mode=ro"
        try:
            con = sqlite3.connect(uri, uri=True, timeout=0)
            try:
                for ref in refs:
                    rows = con.execute(
                        "SELECT user_message, assistant_response FROM turns WHERE session_id=? ORDER BY turn_index",
                        (ref,),
                    ).fetchall()
                    chunks.extend(str(value) for row in rows for value in row if value)
                    rows = con.execute("SELECT file_path FROM session_files WHERE session_id=?", (ref,)).fetchall()
                    chunks.extend(str(row[0]) for row in rows)
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return "\n".join(chunks)

def _task_payload(raw: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    if isinstance(raw, list):
        return [deepcopy(x) for x in raw if isinstance(x, dict)], None
    if isinstance(raw, dict):
        tasks = raw.get("tasks")
        if isinstance(tasks, list):
            return [deepcopy(x) for x in tasks if isinstance(x, dict)], deepcopy(raw)
    raise ValueError("tasks file must be a list or an object containing a tasks list")


def enrich_task_payload(raw: Any, skills_root: Path, *, sessions_dir: Path | None = None, copilot_db: Path | None = None) -> dict[str, Any]:
    tasks, wrapper = _task_payload(raw)
    valid_skills = discover_skills(skills_root)
    terms = load_private_relation_terms()
    buckets: dict[str, list[dict[str, Any]]] = {}
    scrub_fields = ("intent", "context_excerpt", "attempted_solution", "reference", "rubric")
    for task in tasks:
        combined = "\n".join(str(task.get(key, "")) for key in scrub_fields + ("title", "source", "project"))
        evidence = _session_evidence(task.get("source_sessions"), sessions_dir, copilot_db)
        existing = str(task.get("skill_hint") or "").strip().lower()
        mentioned = sorted(extract_skills_from_text(combined + "\n" + evidence) & valid_skills)
        inferred = infer_domain_hint(combined + "\n" + evidence, str(task.get("project") or task.get("id") or ""))
        hint = existing if existing in valid_skills else (mentioned[0] if mentioned else inferred if inferred in valid_skills else "")
        task["skill_hint"] = hint
        for field in scrub_fields:
            if field in task:
                task[field] = scrub_zero_pii_text(task[field], max_chars=2000)
        findings = scan_text_for_pii(json.dumps(task, ensure_ascii=False), sensitive_terms=terms)
        if findings:
            raise ValueError("Zero-PII validation failed after scrubbing: " + ",".join(x["code"] for x in findings))
        buckets.setdefault(hint or "_unassigned", []).append(task)
    result = wrapper if wrapper is not None else {}
    result["tasks"] = tasks
    result["reviewed"] = True
    result["skill_buckets"] = buckets
    result["bucket_counts"] = {name: len(rows) for name, rows in buckets.items()}
    return result


def _binary(raw: str | None) -> str:
    if raw:
        candidate = str(Path(raw).expanduser())
        if Path(candidate).is_file():
            return candidate
        raise FileNotFoundError(candidate)
    local = Path("~/.local/bin/skillopt-sleep").expanduser()
    return str(local) if local.is_file() else str(shutil.which("skillopt-sleep") or "skillopt-sleep")


def _run_process(cmd: list[str], *, project: Path, env: Mapping[str, str], expect_code: int | None = 0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, cwd=project, env=dict(env), text=True, capture_output=True, check=False)
    if expect_code is not None and proc.returncode != expect_code:
        raise RuntimeError(f"command failed exit={proc.returncode}: {proc.stderr.strip()[:240] or proc.stdout.strip()[:240]}")
    return proc


def _parse_stdout(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    try:
        value = json.loads(proc.stdout)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    project, skills_root = args.project.expanduser().resolve(), args.skills_root.expanduser()
    sessions_dir, copilot_db = args.sessions_dir.expanduser(), args.copilot_db.expanduser()
    state_dir, staging_root = args.state_dir.expanduser(), args.staging_root.expanduser()
    _mkdir_private(state_dir); _mkdir_private(staging_root)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
    run_dir = _mkdir_private(staging_root / run_id)
    artifacts = _mkdir_private(run_dir / "artifacts")
    runtime_project = _mkdir_private(run_dir / "runtime-project")
    env = dict(os.environ)
    for key, value in FEEDBACK_ENV.items():
        env.setdefault(key, value)
    sources = [x.strip() for x in str(args.sources).split(",") if x.strip()]
    if not sources or any(x not in {"pi", "copilot_cli"} for x in sources):
        raise ValueError("--sources must be a comma-separated subset of pi,copilot_cli")
    pi_home = args.pi_clean_dir.expanduser() if args.pi_clean_dir else DEFAULT_PI_OUT.parent.parent.parent
    pi_out = pi_home / "agent" / "sessions" / "cindy"
    if "pi" in sources:
        prepare_pi_sessions(sessions_dir, pi_out, max_sessions=args.max_sessions, lookback_hours=args.lookback_hours)
    harvested: dict[str, list[dict[str, Any]]] = {}
    merged: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    binary = _binary(args.skillopt_bin)
    for source in sources:
        output = artifacts / f"harvest-{source}.json"
        cmd = [binary, "harvest", "--project", str(project), "--source", source, "--scope", "all",
               "--lookback-hours", str(max(0, int(round(float(args.lookback_hours))))), "--max-sessions", str(args.max_sessions),
               "--max-tasks", str(args.max_tasks), "--output", str(output), "--json"]
        if source == "pi": cmd += ["--pi-home", str(pi_home)]
        else:
            cmd += ["--copilot-cli-session-store", str(copilot_db)]
        proc = _run_process(cmd, project=runtime_project, env=env)
        payload = _load_json(output) or _parse_stdout(proc)
        tasks, _ = _task_payload(payload)
        harvested[source] = tasks
        for task in tasks:
            key = str(task.get("id") or hashlib.sha256(compact_json_dumps(task).encode()).hexdigest())
            if key not in by_id:
                by_id[key] = task
                merged.append(task)
    enriched = enrich_task_payload({"tasks": merged[: args.max_tasks]}, skills_root, sessions_dir=sessions_dir, copilot_db=copilot_db)
    buckets = enriched["skill_buckets"]
    _write_json_0600(artifacts / "tasks-reviewed.json", enriched)
    results: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for skill, tasks in buckets.items():
        if skill == "_unassigned" or skill not in discover_skills(skills_root):
            continue
        target_skill_md = (skills_root / skill / "SKILL.md").resolve()
        if not target_skill_md.is_file():
            continue
        single_tasks = [{**task, "skill_hint": ""} for task in tasks]
        task_file = artifacts / f"tasks-{skill}.json"
        _write_json_0600(task_file, {"tasks": single_tasks, "reviewed": True, "multi_skill_fanout": False, "multi_skill_report": False})
        subcommand = "dry-run" if args.dry_run or args.backend == "mock" else "run"
        cmd = [binary, subcommand, "--project", str(runtime_project), "--scope", "all", "--backend", args.backend,
               "--max-tasks", str(args.max_tasks), "--target-skill-path", str(target_skill_md),
               "--skill-root", str(target_skill_md.parent.parent), "--tasks-file", str(task_file), "--preferences", PREFERENCES, "--json"]
        if model := str(getattr(args, "model", "") or "").strip():
            cmd += ["--model", model]
        raw_outcome = _parse_stdout(_run_process(cmd, project=runtime_project, env=env))
        pii_findings = scan_text_for_pii(json.dumps(raw_outcome, ensure_ascii=False), sensitive_terms=load_private_relation_terms())
        outcome = {"accepted": False, "gate_action": "pii_blocked", "pii_codes": [x["code"] for x in pii_findings]} if pii_findings else raw_outcome
        gate_ok = bool(outcome.get("accepted")) and not bool(outcome.get("holdout_leaked"))
        gate_ok = gate_ok and outcome.get("gate_no_regression", True) is not False
        edits = outcome.get("edits") if isinstance(outcome.get("edits"), list) else []
        row = {"skill": skill, "accepted": gate_ok, "outcome": outcome}
        results.append(row)
        if gate_ok:
            candidates.extend({"skill": skill, "edit": edit} for edit in edits)
    snapshot = source_snapshot(sessions_dir, copilot_db, args.lookback_hours)
    summary = {
        "ok": True, "run_id": run_id, "dry_run": bool(args.dry_run), "sources": sources,
        "harvested": {name: len(rows) for name, rows in harvested.items()},
        "task_count": len(enriched["tasks"]), "bucket_counts": enriched["bucket_counts"],
        "accepted_candidate_count": len(candidates), "candidates": candidates, "results": results,
        "watermark_advanced": not args.dry_run,
    }
    _write_json_0600(run_dir / "summary.json", summary)
    _write_json_0600(state_dir / "skillopt-latest-staging.json", summary)
    if not args.dry_run:
        advance_watermark(state_dir / "skillopt-mine-watermark.json", snapshot)
    return {**summary, "summary_path": str(run_dir / "summary.json")}


def build_parser() -> SelfDisclosingArgumentParser:
    parser = SelfDisclosingArgumentParser(description="Read-only SkillOpt miner wrapper")
    sub = parser.add_subparsers(dest="command", required=True)
    pre = sub.add_parser("precheck")
    pre.add_argument("--lookback-hours", type=float, default=168)
    pre.add_argument("--sessions-dir", type=Path, default=DEFAULT_SESSIONS)
    pre.add_argument("--copilot-db", type=Path, default=DEFAULT_COPILOT_DB)
    pre.add_argument("--watermark-file", type=Path, default=DEFAULT_WATERMARK)
    pre.add_argument("--cindy-precheck", action="store_true")
    pre.add_argument("--json", action="store_true")
    prep = sub.add_parser("prepare-pi")
    prep.add_argument("--sessions-dir", type=Path, default=DEFAULT_SESSIONS)
    prep.add_argument("--out-dir", type=Path, default=DEFAULT_PI_OUT)
    prep.add_argument("--max-sessions", type=int, default=35)
    prep.add_argument("--lookback-hours", type=float, default=168)
    prep.add_argument("--json", action="store_true")
    enrich = sub.add_parser("enrich-tasks")
    enrich.add_argument("--tasks-file", type=Path, required=True)
    enrich.add_argument("--out-file", type=Path)
    enrich.add_argument("--skills-root", type=Path, default=SKILLS_ROOT_DEFAULT)
    enrich.add_argument("--sessions-dir", type=Path, default=DEFAULT_SESSIONS)
    enrich.add_argument("--copilot-db", type=Path, default=DEFAULT_COPILOT_DB)
    enrich.add_argument("--json", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--sources", default="pi,copilot_cli")
    run.add_argument("--lookback-hours", type=float, default=168)
    run.add_argument("--max-sessions", type=int, default=30)
    run.add_argument("--max-tasks", type=int, default=8)
    run.add_argument("--backend", choices=("copilot", "mock"), default="copilot")
    run.add_argument("--model", default="")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--json", action="store_true")
    run.add_argument("--sessions-dir", type=Path, default=DEFAULT_SESSIONS)
    run.add_argument("--copilot-db", type=Path, default=DEFAULT_COPILOT_DB)
    run.add_argument("--pi-clean-dir", type=Path)
    run.add_argument("--skills-root", type=Path, default=SKILLS_ROOT_DEFAULT)
    run.add_argument("--staging-root", type=Path, default=DEFAULT_STAGING)
    run.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    run.add_argument("--skillopt-bin", default=None)
    run.add_argument("--project", type=Path, default=REPO_DEFAULT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "precheck":
            result = check_precheck(args.sessions_dir, args.copilot_db, args.watermark_file, lookback_hours=args.lookback_hours)
            if args.cindy_precheck:
                print("CINDY_PRECHECK_OK")
            if args.json or not args.cindy_precheck:
                print(compact_json_dumps(result))
            return 0 if result["new_sessions"] else 2
        if args.command == "prepare-pi":
            result = prepare_pi_sessions(args.sessions_dir, args.out_dir, max_sessions=args.max_sessions, lookback_hours=args.lookback_hours)
            print(compact_json_dumps(result))
            return 0
        if args.command == "enrich-tasks":
            raw = json.loads(args.tasks_file.read_text(encoding="utf-8"))
            result = enrich_task_payload(raw, args.skills_root, sessions_dir=args.sessions_dir, copilot_db=args.copilot_db)
            if args.out_file:
                _write_json_0600(args.out_file, result)
            print(compact_json_dumps(result))
            return 0
        if args.command == "run":
            result = run_pipeline(args)
            print(compact_json_dumps(result))
            return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"skillopt_mine: {exc}\n")
        sys.stderr.write("Run with a valid local SkillOpt input or inspect the subcommand --help.\n")
        sys.stderr.write("Reference: skills/skill-retro/references/agentopt-and-harnessopt-playbook.md\n")
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
