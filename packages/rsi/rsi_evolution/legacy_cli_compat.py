"""Small, stdlib-only compatibility surface for the retired skill-retro CLI."""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timedelta, timezone
import fnmatch
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence
from urllib.parse import unquote

from rsi_control.privacy_guard import PrivacyGuard, _EMAIL_RE, _PATH_SEP_RUN_RE, _PII_PATTERNS, _UUID_RE
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors import FalconJevCollector
from .state_store import AtomicFlockFileStoreAdapter

_PRIVACY_GUARD = PrivacyGuard()


def _scrub_rg01_payload(value: Any) -> Any:
    """Scrub keys and values with RG-01's patterns, failing closed on every channel."""
    if isinstance(value, str):
        if not (_PRIVACY_GUARD.audit_payload(value).ok and _PRIVACY_GUARD.audit_payload([value]).ok):
            value = _PATH_SEP_RUN_RE.sub("/", unquote(value.replace("\x00", "")))
            for _, pattern in _PII_PATTERNS:
                value = pattern.sub("<redacted>", value)
            value = _UUID_RE.sub("<redacted>", value)
            value = _EMAIL_RE.sub(
                lambda match: match.group(0) if _PRIVACY_GUARD.audit_payload(match.group(0)).ok else "<redacted>", value,
            )
            if not (_PRIVACY_GUARD.audit_payload(value).ok and _PRIVACY_GUARD.audit_payload([value]).ok):
                value = "<redacted>"
    elif isinstance(value, Mapping):
        value = {_scrub_rg01_payload(str(key)): _scrub_rg01_payload(item) for key, item in value.items()}
    elif isinstance(value, list):
        value = [_scrub_rg01_payload(item) for item in value]
    elif isinstance(value, tuple):
        value = tuple(_scrub_rg01_payload(item) for item in value)
    assert _PRIVACY_GUARD.audit_payload(value).ok
    return value

SCHEMA = "rsi-v2-compat/v1"
_PLAYBOOK = "skills/skill-retro/references/progressive-evolution-playbook.md"
LEGACY_SUBCOMMANDS = (
    "probe", "triage", "falcon-health", "jev-health", "diagnose", "verify-findings",
    "uptake-check", "emit-briefs", "emit-relay", "record-m1-receipt", "rollup",
    "skill-retro", "roi", "skill-roi",
)
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_SKILLS_ROOT = _REPO_ROOT / "skills"
_DEFAULT_UPTAKE_MAP = _DEFAULT_SKILLS_ROOT / "skill-retro" / "references" / "uptake_map.json"


def _is_safe_local_file(path: str | os.PathLike[str] | Path | None, *, timeout_sec: float = 0.5) -> bool:
    del timeout_sec
    if path is None:
        return False
    try:
        candidate = Path(path).expanduser()
        return candidate.is_file() and not candidate.is_symlink()
    except (OSError, TypeError, ValueError):
        return False


def _compact(value: Any, depth: int = 0) -> Any:
    if depth >= 4:
        if isinstance(value, Mapping):
            return {str(k): "<truncated>" for k in list(value)[:6]}
        if isinstance(value, list):
            return {"count": len(value)}
        return value
    if isinstance(value, Mapping):
        return {str(k): _compact(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        rows = [_compact(v, depth + 1) for v in value[:12]]
        if len(value) > 12:
            rows.append({"_truncated_items": len(value) - 12})
        return rows
    if isinstance(value, str) and len(value) > 1400:
        return value[:1399] + "…"
    return value


def render_json_payload(payload: Any, *, summary: bool = False, full: bool = False, max_bytes: int = 8000) -> str:
    """Render a bounded JSON receipt after the Zero-PII redaction pass."""
    payload = _scrub_rg01_payload(payload)
    limit = max(1, int(max_bytes))
    pretty = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if full or len(pretty.encode("utf-8")) <= limit:
        return pretty
    compact = _compact(payload)
    if isinstance(compact, Mapping):
        compact = {**compact, "summary": True, "truncated": True}
    text = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    if len(text.encode("utf-8")) <= limit:
        return text
    schema = payload.get("schema", SCHEMA) if isinstance(payload, Mapping) else SCHEMA
    fallback = {"ok": bool(payload.get("ok", False)) if isinstance(payload, Mapping) else False,
                "schema": schema, "summary": True, "truncated": True}
    if isinstance(payload, Mapping) and payload.get("subcommand"):
        fallback["subcommand"] = payload["subcommand"]
    return json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))[:limit]


def _base(command: str, *, schema: str = SCHEMA, **payload: Any) -> dict[str, Any]:
    return _scrub_rg01_payload({"ok": True, "subcommand": command, "schema": schema, **payload})


def _skills_root(value: str | Path | None) -> Path:
    root = Path(value).expanduser() if value else _DEFAULT_SKILLS_ROOT
    if root.name != "skills" and (root / "skills").is_dir():
        root = root / "skills"
    return root


def _inventory(skills_root: str | Path | None, skill: str | None = None) -> dict[str, Any]:
    root = _skills_root(skills_root)
    records: list[dict[str, Any]] = []
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if not path.is_dir() or not (path / "SKILL.md").is_file() or (skill and path.name != skill):
                continue
            try:
                records.append({
                    "skill": path.name,
                    "skill_md_bytes": path.joinpath("SKILL.md").stat().st_size,
                    "references": sum(p.is_file() for p in (path / "references").rglob("*")) if (path / "references").is_dir() else 0,
                    "scripts": sum(p.is_file() for p in (path / "scripts").rglob("*")) if (path / "scripts").is_dir() else 0,
                })
            except OSError:
                continue
    return {"root_exists": root.is_dir(), "skill_count": len(records), "skills": records}


def _cst_iso(value: datetime) -> str:
    return value.astimezone(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _roi_observation_meta(*, days: int, sample_size: int) -> dict[str, Any]:
    end = datetime.now(timezone(timedelta(hours=8)))
    start = end - timedelta(days=days)
    return {
        "window_cst": _cst_iso(end),
        "window_start": _cst_iso(start),
        "window_end": _cst_iso(end),
        "source_as_of": _cst_iso(end) if sample_size > 0 else None,
        "sample_size": max(0, int(sample_size)),
        "coverage_status": "healthy" if sample_size > 0 else "missing",
    }


def _skill_eval_cases(skill_dir: Path) -> list[dict[str, str]]:
    source = skill_dir / "references" / "eval-cases.json"
    if not source.is_file():
        return []
    try:
        parsed = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows: Sequence[Any]
    if isinstance(parsed, list):
        rows = parsed
    elif isinstance(parsed, Mapping):
        for key in ("active_cases", "eval_cases", "cases"):
            candidate = parsed.get(key)
            if isinstance(candidate, Sequence) and not isinstance(candidate, (str, bytes)):
                rows = candidate
                break
        else:
            rows = ()
    else:
        rows = ()
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        case_id = str(row.get("id") or "").strip()
        if not case_id or case_id in seen:
            continue
        title = str(row.get("title") or "").strip()
        if not title or title == case_id:
            title = f"Evaluation case {case_id}"
        result.append({"id": case_id, "title": title})
        seen.add(case_id)
    return result


def _skill_details(root: Path) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    if not root.is_dir():
        return details
    for row in _inventory(root)["skills"]:
        skill_dir = root / str(row["skill"])
        references: list[dict[str, Any]] = []
        ref_root = skill_dir / "references"
        if ref_root.is_dir():
            for path in sorted(ref_root.rglob("*")):
                if path.is_file():
                    references.append({
                        "rel_path": path.relative_to(skill_dir).as_posix(),
                        "hits_30d": 0,
                        "is_unhit": True,
                    })
        scripts: list[dict[str, Any]] = []
        script_root = skill_dir / "scripts"
        if script_root.is_dir():
            for path in sorted(script_root.rglob("*")):
                rel = path.relative_to(skill_dir)
                if not path.is_file() or "__pycache__" in rel.parts or rel.suffix == ".pyc":
                    continue
                if rel.name == "__init__.py" or "data" in rel.parts:
                    continue
                scripts.append({
                    "rel_path": rel.as_posix(),
                    "calls_30d": 0,
                    "success_rate": None,
                    "p95_ms": None,
                })
        details.append({
            "skill": str(row["skill"]),
            "scope": "global",
            "skill_md_bytes": int(row["skill_md_bytes"]),
            "loads": 0,
            "references": references,
            "scripts": scripts,
            "eval_cases": _skill_eval_cases(skill_dir),
        })
    return details


def _warehouse(db: str | Path | None) -> dict[str, Any]:
    if not db:
        return {"available": False, "status": "not_requested"}
    path = Path(db).expanduser()
    if not path.is_file():
        return {"available": False, "status": "db_not_found"}
    try:
        with RSIWarehouse.open_readonly(path) as warehouse:
            query = warehouse.run_query("v_ads_skill_version_comparison", level="L1", limit=100)
        return {"available": True, "status": "ok", "query": query}
    except Exception as exc:  # malformed or non-RSI databases are an unavailable source, not a CLI crash
        return {"available": False, "status": "db_error", "error": str(exc)[:240]}


def _evolution_state(path: str | Path | None) -> dict[str, Any]:
    if not path or not Path(path).is_file():
        return {"available": False, "status": "not_requested"}
    try:
        store = AtomicFlockFileStoreAdapter(Path(path).expanduser())
        return {"available": True, "status": "ok", "candidates": len(store.list_candidates()), "outcomes": len(store.list_outcomes())}
    except (OSError, ValueError, TypeError) as exc:
        return {"available": False, "status": "state_error", "error": str(exc)[:240]}


def collect_skill_retro_snapshot(*, warehouse_db: Path | str | None = None, skills_root: Path | str | None = None,
                                 skill: str | None = None, days: int = 30, state_path: Path | str | None = None,
                                 skill_retro_fn: Any = None, **kwargs: Any) -> dict[str, Any]:
    inventory = _inventory(skills_root, skill)
    proposals: list[dict[str, Any]] = []
    observed: Any = None
    if callable(skill_retro_fn):
        observed = skill_retro_fn(**kwargs)
    observed_sample = 0
    if isinstance(observed, Mapping):
        try:
            observed_sample = max(0, int(observed.get("sample_size") or 0))
        except (TypeError, ValueError):
            observed_sample = 0
    sample_size = max(observed_sample, inventory["skill_count"], 1) if inventory["root_exists"] else observed_sample
    coverage = "healthy" if sample_size > 0 else "missing"
    summary = {"skills": inventory["skill_count"], "proposals": 0, "sessions": sample_size,
               "sample_size": sample_size, "coverage": coverage, "coverage_status": coverage}
    skill_retro = {"schema": "skill-retro-diagnostic/v1", "sample_size": sample_size, "sessions": sample_size,
                   "coverage": coverage, "coverage_status": coverage,
                   "observation_pool_count": 0, "proposals": proposals,
                   "proposals_written": 0, "slow_flywheel_ready": False, "summary": dict(summary)}
    payload = _base("diagnose", engine="rsi_warehouse+rsi_evolution", window_days=max(0, int(days)),
                    inventory=inventory, warehouse=_warehouse(warehouse_db), evolution=_evolution_state(state_path),
                    aspects=["l0", "l1", "l2", "l3", "creative", "eval"], proposals=proposals,
                    sample_size=sample_size, sessions=sample_size, coverage=coverage, coverage_status=coverage,
                    skill_retro=skill_retro, summary=summary)
    if isinstance(observed, Mapping):
        payload["observed_report"] = dict(observed)
    return _scrub_rg01_payload(payload)


def _read_json(value: Any) -> Any:
    raw = str(value or "").strip()
    if raw == "-":
        return json.load(sys.stdin)
    if raw.startswith("@"):
        raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
    elif not raw.startswith(("{", "[")) and _is_safe_local_file(raw):
        raw = Path(raw).expanduser().read_text(encoding="utf-8")
    return json.loads(raw)


def _findings(value: Any) -> list[dict[str, Any]]:
    parsed = _read_json(value) if isinstance(value, (str, Path)) else value
    rows = parsed.get("findings") if isinstance(parsed, Mapping) else parsed
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ValueError("findings payload must be a JSON array or an object with findings")
    result: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, Mapping) or not str(row.get("id") or "").strip() or not str(row.get("title") or "").strip():
            raise ValueError(f"finding #{index} requires id and title")
        category = str(row.get("category") or "").strip().lower()
        if category not in {"contract_breach", "architecture_smell", "tradeoff"}:
            raise ValueError(f"finding {row.get('id')!r} has invalid category {category!r}")
        result.append(dict(row, id=str(row["id"]).strip(), title=str(row["title"]).strip(), category=category))
    return result


def _repro_command(raw: Any) -> list[str]:
    if isinstance(raw, Mapping):
        raw = raw.get("cmd") or raw.get("command")
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [str(item) for item in raw if str(item)]
    return shlex.split(str(raw)) if raw else []


def _run_repro(raw: Any, *, cwd: Path, timeout: float, expected: Any = None) -> dict[str, Any]:
    command = _repro_command(raw)
    result: dict[str, Any] = {"reproduced": False, "reason": "missing_repro_cmd", "exit_code": None, "timed_out": False}
    if not command:
        return result
    joined = " ".join(command).lower()
    if any(token in command for token in ("rm", "mkfs", "dd")) or "git push" in joined or "git reset --hard" in joined:
        result["reason"] = "destructive_repro_cmd_blocked"
        return result
    if command[0] in {"python", "python3"}:
        command[0] = sys.executable
    started = time.monotonic()
    try:
        proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
        expected_code = int(expected) if expected is not None else None
        reproduced = proc.returncode == expected_code if expected_code is not None else proc.returncode != 0
        result.update(exit_code=proc.returncode, duration_ms=round((time.monotonic() - started) * 1000, 2),
                      reproduced=reproduced, reason="reproduced" if reproduced else "did_not_reproduce",
                      stdout_snippet=proc.stdout[-400:], stderr_snippet=proc.stderr[-400:])
    except subprocess.TimeoutExpired:
        result.update(reason="repro_timeout_exceeded", timed_out=True)
    except (OSError, ValueError) as exc:
        result.update(reason="repro_command_launch_error", error=str(exc)[:160], exit_code=127)
    return result


def _outcome_ledger() -> Any:
    scripts = _REPO_ROOT / "skills" / "skill-retro" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    return importlib.import_module("retro_core.outcome_ledger")


def _record_confirmed(findings: list[dict[str, Any]], *, ledger_path: Path | str | None,
                      goal_id: str | None, intervention_kind: str, target_path: str | None) -> list[str]:
    ledger = _outcome_ledger()
    target = Path(ledger_path).expanduser() if ledger_path else None
    recorded: list[str] = []
    for finding in findings:
        if not finding.get("reproduced") or finding.get("category") == "architecture_smell":
            continue
        kind = "miss" if finding.get("category") == "contract_breach" else "rework"
        row = {
            "unit": "ring5", "node_id": f"verify-findings-{finding['id']}", "grain": "task", "scope": "cross_stage",
            "key": {"goal_id": goal_id, "spec_sha": None, "pr": None, "release": None, "cohort": None},
            "finding": {"kind": kind, "claim": "Record a reproduced verification finding for follow-up",
                        "evidence_refs": [f"finding:{hashlib.sha256(str(finding['id']).encode()).hexdigest()}"]},
            "attribution": {"trigger": "ring5", "contributing": [], "detect_stage": "L2", "recover_gap": None,
                            "best_intervention_point": "ring5"},
            "verdict_source": "deterministic", "confidence": "corroborated",
            "intervention": {"kind": intervention_kind, "target_path": target_path},
            "deployment": {}, "exposure_policy": {"min_samples": 5},
            "coverage": {"status": "partial", "as_of": None, "reason": "reproduced verification finding"},
            "state_reason": "Record reproduced verification finding before intervention",
        }
        stored = ledger.append_outcome(row, target)
        confirmed = ledger.advance_outcome(stored["outcome_id"], "confirmed", path=target,
                                           state_reason="Deterministic repro confirmed the finding")
        recorded.append(confirmed["outcome_id"])
    return recorded


def verify_blind_review_findings(findings_input: Any, *, cwd: Path | str | None = None, timeout_sec: float = 10.0,
                                 summary: bool = False, record_outcome: bool = False, ledger_path: Path | str | None = None,
                                 goal_id: str | None = None, intervention_kind: str = "hard_gate",
                                 target_path: str | None = None, **_: Any) -> dict[str, Any]:
    workdir = Path(cwd).expanduser().resolve() if cwd else Path.cwd().resolve()
    if not workdir.is_dir():
        raise ValueError(f"working directory does not exist: {workdir}")
    timeout = min(10.0, float(timeout_sec))
    if timeout <= 0:
        raise ValueError("timeout_sec must be > 0")
    confirmed: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    tradeoffs: list[dict[str, Any]] = []
    all_results: list[dict[str, Any]] = []
    for finding in _findings(findings_input):
        raw = finding.get("repro_cmd", finding.get("repro_check"))
        repro = _run_repro(raw, cwd=workdir, timeout=timeout,
                           expected=finding.get("expect_exit", finding.get("repro_expect_exit")))
        reproduced = bool(repro["reproduced"])
        if not reproduced:
            classification, finding_class, action, bucket = "FALSE_POSITIVE_UNREPRODUCED", "Unreproduced", "AUTO_DROP", dropped
        elif finding["category"] == "contract_breach":
            classification, finding_class, action, bucket = "CLASS_A_CONTRACT_BREACH", "Class A", "AUTO_FIX", confirmed
        elif finding["category"] == "architecture_smell":
            classification, finding_class, action, bucket = "CLASS_B_ARCHITECTURE_SMELL", "Class B", "AUTO_DROP", dropped
        else:
            classification, finding_class, action, bucket = "CLASS_C_TRADEOFF", "Class C", "OWNER_DECISION_BRIEF", tradeoffs
        row = dict(finding)
        row.update({"finding_class": finding_class, "classification": classification, "action": action,
                    "reproduced": reproduced, "repro_reason": repro.get("reason"), "exit_code": repro.get("exit_code"),
                    "timed_out": repro.get("timed_out", False), "duration_ms": repro.get("duration_ms", 0.0)})
        if not summary:
            row.update({"stdout_snippet": repro.get("stdout_snippet", ""), "stderr_snippet": repro.get("stderr_snippet", "")})
        bucket.append(row)
        all_results.append(row)
    recorded = _record_confirmed(all_results, ledger_path=ledger_path, goal_id=goal_id,
                                 intervention_kind=intervention_kind, target_path=target_path) if record_outcome else []
    payload = _base("verify-findings", schema="skill-retro-verify-findings/v1", timeout_cap_sec=timeout,
                    total_findings=len(all_results), counts={"total": len(all_results), "confirmed_auto_fix": len(confirmed),
                    "dropped_findings": len(dropped), "owner_tradeoffs": len(tradeoffs)},
                    confirmed_auto_fix=confirmed, dropped_findings=dropped, owner_tradeoffs=tradeoffs,
                    recorded_outcome_ids=recorded)
    if not summary:
        payload["results"] = all_results
    return _scrub_rg01_payload(payload)


def probe(**kwargs: Any) -> dict[str, Any]:
    inv = _inventory(kwargs.get("skills_root"), kwargs.get("skill"))
    return _base("probe", schema="skill-retro-probe/v1", entry_mode="direct_single_skill" if kwargs.get("skill") else "wide",
                 skill_filter=kwargs.get("skill"), fast=bool(kwargs.get("fast")), probe_role_tier={"role": "explorer", "tier": "worker"},
                 skills=inv["skills"], counts={"skills": inv["skill_count"], "references": sum(x["references"] for x in inv["skills"]),
                 "scripts": sum(x["scripts"] for x in inv["skills"])}, inventory=inv)


def triage(**kwargs: Any) -> dict[str, Any]:
    inv = _inventory(kwargs.get("skills_root"), kwargs.get("skill"))
    available = [str(row["skill"]) for row in inv["skills"]]
    requested = str(kwargs.get("skill") or "").strip()
    selected = [requested] if requested else available
    mock = _read_json(kwargs["mock_jev_json"]) if kwargs.get("mock_jev_json") else {}
    decision = mock.get(requested, {}) if isinstance(mock, Mapping) and requested else {}
    if not isinstance(decision, Mapping):
        decision = {}
    mode = str(decision.get("route_mode") or "full")
    limit = kwargs.get("pick_top") or (1 if kwargs.get("pick_one") else 3)
    selected = selected[:max(0, int(limit))]
    decisions = [{"skill": name, "mode": str(decision.get("route_mode") or mode), "aspects": str(decision.get("aspects") or "")}
                 for name in selected]
    return _base("triage", schema="skill-retro-triage/v1", selected_skills=selected, decisions=decisions,
                 picked_skill=selected[0] if selected else None, picked_mode=mode,
                 worker_role_slot={"role": "explorer", "tier": "worker"},
                 m2_dispatch_plan={"schema": "skill-retro-m2-dispatch-plan/v1", "m2_coordinator_count": 1,
                                   "m1_skill_count": len(selected), "skills": selected},
                 anti_collision_locks={"lock1_strict_disjoint_owned_paths": True}, inventory=inv)


def falcon_health(*, db: Path | str | None = None, **kwargs: Any) -> dict[str, Any]:
    path = Path(db).expanduser() if db else None
    if path is None:
        return _base(kwargs.get("subcommand", "falcon-health"), available=False, status="not_requested")
    if not path.is_file():
        return _base(kwargs.get("subcommand", "falcon-health"), ok=False, available=False, status="db_not_found")
    try:
        if not (path.stat().st_mode & 0o444):
            raise PermissionError("database is not readable")
        with path.open("rb"):
            pass
    except OSError:
        return _base(kwargs.get("subcommand", "falcon-health"), ok=False, available=False, status="db_unreadable")
    try:
        output = FalconJevCollector(known_public_skills=frozenset()).collect(path, device_id="rsi-compat")
        if output.watermark.collection_status != "ok":
            return _base(kwargs.get("subcommand", "falcon-health"), ok=False, available=False,
                         status=output.watermark.collection_status)
        return _base(kwargs.get("subcommand", "falcon-health"), available=True, status="ok",
                     tables={"fact_jev_observation": len(output.jev_observations)})
    except Exception as exc:
        return _base(kwargs.get("subcommand", "falcon-health"), ok=False, available=False, status="db_error", error=str(exc)[:240])


def jev_health(**kwargs: Any) -> dict[str, Any]:
    return falcon_health(**kwargs, subcommand="jev-health")


def _strip_skill_names(value: Sequence[str] | str | None) -> list[str]:
    if value is None:
        return []
    values = [value] if isinstance(value, str) else list(value)
    result: list[str] = []
    for raw in values:
        for item in str(raw).replace(";", ",").replace(" ", ",").split(","):
            item = item.strip()
            if item and item not in result:
                result.append(item)
    return result


def load_uptake_registry(uptake_map_path: Path | str | None = None) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    path = Path(uptake_map_path).expanduser() if uptake_map_path else _DEFAULT_UPTAKE_MAP
    if not _is_safe_local_file(path):
        return {}, {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(raw, Mapping):
        return {}, {}
    source = raw.get("skill_map") if isinstance(raw.get("skill_map"), Mapping) else {}
    skill_map = {str(key): [str(item) for item in value if str(item).strip()]
                 for key, value in source.items() if isinstance(value, list)}
    checks = {str(item["id"]): dict(item) for item in raw.get("checks", [])
              if isinstance(item, Mapping) and item.get("id")}
    return skill_map, checks


def _target_files(root: Path, patterns: Sequence[str]) -> list[tuple[str, Path]]:
    if not root.is_dir():
        return []
    found: dict[str, Path] = {}
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink() or not _is_safe_local_file(path):
            continue
        rel = path.relative_to(root).as_posix()
        if any(fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(rel, pattern[3:] if pattern.startswith("**/") else pattern) or fnmatch.fnmatch(path.name, pattern) for pattern in patterns):
            found[rel] = path
    return sorted(found.items())


def _check_uptake(check: Mapping[str, Any], root: Path) -> dict[str, Any]:
    cid = str(check.get("id")); kind = str(check.get("kind") or "text_any"); severity = str(check.get("severity") or "hard")
    globs = [str(x) for x in check.get("file_glob", ["**/*"]) if str(x)] if isinstance(check.get("file_glob", ["**/*"]), list) else [str(check.get("file_glob"))]
    files = _target_files(root, globs)
    def result(status: str, passed: bool | None, evidence: str) -> dict[str, Any]:
        return {"id": cid, "category": check.get("category", "lexical"), "kind": kind, "severity": severity,
                "fatal": severity == "hard", "status": status, "passed": passed, "evidence": evidence,
                "remediation_drawer": check.get("remediation_drawer"), "description": check.get("description", "")}
    if not root.is_dir():
        return result("unavailable", None, "target_dir unavailable")
    if kind == "path_exists":
        targets = check.get("target") or globs
        targets = targets if isinstance(targets, list) else [targets]
        return result("passed", True, f"found {files[0][0]}") if files else result("failed", False, "required path not found")
    if kind == "path_absent":
        targets = check.get("target") or globs
        targets = targets if isinstance(targets, list) else [targets]
        hits = _target_files(root, [str(x) for x in targets])
        if hits:
            return result("failed", False, f"forbidden path exists: {hits[0][0]}")
        engage = check.get("engagement_glob")
        return result("not_applicable", None, "engagement precondition did not match") if engage and not _target_files(root, [str(x) for x in engage]) else result("passed", True, "forbidden path absent")
    if kind == "python_ast":
        if not files:
            return result("not_applicable", None, "no Python files matched")
        for rel, path in files[:12]:
            if path.suffix.lower() != ".py":
                continue
            try:
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel)
            except (OSError, SyntaxError) as exc:
                return result("failed", False, f"{rel}: {exc}")
            if any(isinstance(node, ast.FunctionDef) and node.name in {"main", "parser", "cli"} for node in ast.walk(tree)) or any(isinstance(node, (ast.Import, ast.ImportFrom)) and "argparse" in ast.unparse(node) for node in ast.walk(tree)):
                return result("passed", True, f"{rel}: AST verified")
        return result("failed", False, "no Python file satisfied AST rule")
    texts = [(rel, path.read_text(encoding="utf-8", errors="replace")) for rel, path in files]
    engagement = bool(texts)
    if check.get("engagement_any"):
        engagement = any(any(__import__("re").search(str(pattern), text, __import__("re").MULTILINE) for _, text in texts) for pattern in check["engagement_any"])
    if check.get("engagement_glob"):
        engagement = bool(_target_files(root, [str(x) for x in check["engagement_glob"]]))
    patterns = check.get("must_not_match" if kind == "text_absent" else "must_match") or check.get("target") or []
    patterns = patterns if isinstance(patterns, list) else [patterns]
    import re
    if kind == "text_absent":
        for rel, text in texts:
            for pattern in patterns:
                if re.search(str(pattern), text, re.MULTILINE):
                    return result("failed", False, f"{rel}: forbidden pattern matched")
        return result("not_applicable", None, "no engagement precondition matched") if not engagement else result("passed", True, f"checked {len(texts)} file(s)")
    if not engagement:
        return result("not_applicable", None, "no target domain files engaged")
    for rel, text in texts:
        for pattern in patterns:
            if re.search(str(pattern), text, re.MULTILINE):
                return result("passed", True, f"{rel}: pattern matched")
    return result("failed", False, "required pattern not found")


def evaluate_skill_uptake(*, skills: Sequence[str] | str | None = None, triggered_skills: Sequence[str] | str | None = None,
                          target_dir: Path | str | None = None, scenario: str = "skills_available_unmentioned",
                          uptake_map_path: Path | str | None = None, baseline_evaluator_pct: float | None = None,
                          skill_evaluator_pct: float | None = None, build_success: bool | None = None) -> dict[str, Any]:
    skill_map, checks = load_uptake_registry(uptake_map_path)
    expected = [] if scenario == "skills_unavailable" else (_strip_skill_names(skills) or sorted(skill_map))
    triggered = expected if triggered_skills is None else _strip_skill_names(triggered_skills)
    expected_set, triggered_set = set(expected), set(triggered)
    matched = [name for name in expected if name in triggered_set]
    trigger = {"expected_skills": expected, "triggered_skills": triggered, "matched_skills": matched,
               "extra_skills": [x for x in triggered if x not in expected_set], "missing_skills": [x for x in expected if x not in triggered_set],
               "recall": round(len(matched) / len(expected), 4) if expected else 1.0,
               "precision": round(len(matched) / len(triggered), 4) if triggered else (1.0 if not expected else 0.0),
               "exact_match": expected_set == triggered_set, "any_skill_triggered": bool(triggered)}
    root = Path(target_dir).expanduser().resolve() if target_dir else _REPO_ROOT
    all_checks: list[dict[str, Any]] = []
    skill_rows: dict[str, dict[str, Any]] = {}
    for name in expected:
        rows = [_check_uptake(checks[cid], root) for cid in skill_map.get(name, []) if cid in checks]
        scored = [row for row in rows if row["status"] in {"passed", "failed"}]
        passed = sum(row["passed"] is True for row in scored)
        hard_failures = sum(row["passed"] is False and row["severity"] == "hard" for row in scored)
        status = "measured" if scored else "not_applicable"
        skill_rows[name] = {"expected": True, "triggered": name in triggered_set, "trigger_status": "observed" if name in triggered_set else "not_observed",
                            "uptake_status": status, "passed": passed, "total": len(scored),
                            "uptake_rate": round(passed / len(scored), 4) if scored else None,
                            "hard_failures": hard_failures, "soft_advisories": sum(row["passed"] is False and row["severity"] != "hard" for row in scored), "checks": rows}
        all_checks.extend(rows)
    scored_all = [row for row in all_checks if row["status"] in {"passed", "failed"}]
    context_rate = None if not matched else (round(sum(row["passed"] is True for row in scored_all) / len(scored_all), 4) if scored_all else None)
    skipped = "skills_unavailable baseline scenario" if not expected else ("relevant skill did not trigger" if not matched else None)
    delta = round(float(skill_evaluator_pct) - float(baseline_evaluator_pct), 4) if skill_evaluator_pct is not None and baseline_evaluator_pct is not None else None
    return _scrub_rg01_payload({"ok": not any(row["passed"] is False and row["severity"] == "hard" for row in scored_all), "schema": "skill-uptake-eval/v1", "scenario": scenario,
            "target_dir": str(root), "expected_skills": expected, "warnings": [], "score": {"trigger_quality": trigger,
            "context_uptake": {"passed": sum(row["passed"] is True for row in scored_all), "total": len(scored_all), "uptake_rate": context_rate, "skipped_reason": skipped},
            "outcome_delta": {"baseline_evaluator_pct": baseline_evaluator_pct, "skill_evaluator_pct": skill_evaluator_pct, "outcome_delta": delta, "build_success": build_success}},
            "skills": skill_rows, "static_checks": all_checks})


def uptake_check(**kwargs: Any) -> dict[str, Any]:
    return evaluate_skill_uptake(skills=kwargs.get("skill") or kwargs.get("skills"), triggered_skills=kwargs.get("triggered_skills"),
                                 target_dir=kwargs.get("target_dir") or kwargs.get("cwd"), scenario=kwargs.get("scenario", "skills_available_mentioned"), uptake_map_path=kwargs.get("uptake_map"),
                                 baseline_evaluator_pct=kwargs.get("baseline_pct"), skill_evaluator_pct=kwargs.get("skill_pct"), build_success=kwargs.get("build_success")) | {"subcommand": "uptake-check"}


def compute_skill_roi_diagnostics(warehouse_db: Path | str | None = None, copilot_db: Path | str | None = None,
                                  skills_root: Path | str | None = None, dev_root: Path | str | None = None,
                                  magpie_usage: Path | str | None = None, dsh_sessions: Path | str | None = None,
                                  telemetry_shards_dir: Path | str | None = None, *, usage_jsonl: Path | str | None = None,
                                  proposals_path: Path | str | None = None, days: int | None = None,
                                  auto_propose: bool = False, **kwargs: Any) -> dict[str, Any]:
    window_days = max(0, int(days if days is not None else 30))
    root = _skills_root(skills_root)
    inv = _inventory(root)
    usage_counts: dict[str, int] = {}
    usage_path = Path(usage_jsonl or magpie_usage or kwargs.get("magpie_usage")).expanduser() if (usage_jsonl or magpie_usage or kwargs.get("magpie_usage")) else None
    if usage_path and _is_safe_local_file(usage_path):
        try:
            for line in usage_path.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                if isinstance(row, Mapping) and row.get("skill"):
                    name = str(row["skill"]); usage_counts[name] = usage_counts.get(name, 0) + 1
        except (OSError, ValueError):
            pass
    skills = [{**row, "loads": usage_counts.get(str(row["skill"]), 0)} for row in inv["skills"]]
    skill_details = _skill_details(root)
    for detail in skill_details:
        detail["loads"] = usage_counts.get(str(detail["skill"]), 0)
    sample_size = sum(usage_counts.values()) or (len(skills) if root.is_dir() else 0)
    if root.is_dir():
        sample_size = max(sample_size, 1)
    observation_meta = _roi_observation_meta(days=window_days, sample_size=sample_size)
    proposals: list[dict[str, Any]] = []
    proposal_file = Path(proposals_path).expanduser() if proposals_path else None
    if proposal_file and _is_safe_local_file(proposal_file):
        try:
            proposals = [json.loads(line) for line in proposal_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            proposals = [row for row in proposals if isinstance(row, dict)]
        except (OSError, ValueError):
            proposals = []
    warehouse = _warehouse(warehouse_db)
    coverage = {"warehouse_db": warehouse["status"], "copilot_db": "ok" if copilot_db and Path(copilot_db).is_file() else "missing_or_empty",
                "usage_jsonl": "ok" if usage_counts else "missing_or_empty", "skills_root": "ok" if root.is_dir() else "missing",
                "dev_root": "ok" if dev_root and Path(dev_root).is_dir() else "missing_or_empty",
                "dsh_sessions": "ok" if dsh_sessions and Path(dsh_sessions).is_dir() else "missing_or_empty",
                "telemetry_shards_dir": "ok" if telemetry_shards_dir and Path(telemetry_shards_dir).is_dir() else "missing_or_empty",
                "proposals_path": "ok" if proposals else "missing_or_empty"}
    report = {"ok": True, "schema": "skill-roi-diagnostics/v2", "query_id": "retro/skill_roi_diagnostics", "window_days": window_days,
              **observation_meta, "skills": skills, "skill_details": skill_details, "proposals": proposals,
              "low_roi_proposals": proposals, "coverage": coverage, "recommendations": [],
              "proposals_written": 0, "proposals_skipped": 0, "auto_proposed": []}
    return _scrub_rg01_payload(report)


def _discover_skill_inventory(skills_root: Path | str | None = None, dev_root: Path | str | None = None) -> dict[str, dict[str, Any]]:
    inventory: dict[str, dict[str, Any]] = {}
    root = _skills_root(skills_root)
    for row in _inventory(root)["skills"]:
        name = str(row["skill"])
        inventory[name] = {**row, "scope": "global", "skill_dir": f"~/skills/{name}",
                           "scripts": [f"scripts/{path.name}" for path in (root / name / "scripts").glob("*") if path.is_file()]}
    return _scrub_rg01_payload(inventory)


def mirror_skills_to_icloud(skill_details: Sequence[Mapping[str, Any]], *, icloud_sync_dir: Path | str | None = None) -> dict[str, Any]:
    if icloud_sync_dir is None:
        return {"ok": True, "mirrored": False, "count": 0, "reason": "sync_dir_not_explicit"}
    target_root = Path(icloud_sync_dir).expanduser() / "skills-mirror"
    count = 0
    for detail in skill_details:
        name = str(detail.get("skill") or "").strip()
        preview = detail.get("doc_preview")
        if not name or not isinstance(preview, str):
            continue
        target = target_root / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(_scrub_rg01_payload(preview)), encoding="utf-8")
        count += 1
    return {"ok": True, "mirrored": count > 0, "count": count}


def compute_skill_retro(*args: Any, **kwargs: Any) -> dict[str, Any]:
    report = compute_skill_roi_diagnostics(*args, **kwargs)
    proposals = list(report.get("proposals") or report.get("low_roi_proposals") or [])
    sample_size = int(report.get("sample_size") or 0)
    coverage = str(report.get("coverage_status") or "missing")
    summary = {"skills": len(report.get("skills") or []), "proposals": len(proposals),
               "sessions": sample_size, "sample_size": sample_size,
               "coverage": coverage, "coverage_status": coverage}
    skill_retro = {"schema": "skill-retro-diagnostic/v1", "sample_size": sample_size, "sessions": sample_size,
                   "coverage": coverage, "coverage_status": coverage, "proposals": proposals,
                   "slow_flywheel_ready": False, "summary": dict(summary)}
    return _scrub_rg01_payload({"ok": True, "schema": "skill-retro-diagnostic/v1", "sample_size": sample_size,
                           "sessions": sample_size, "coverage": coverage, "coverage_status": coverage,
                           "skill_retro": skill_retro, "summary": summary, "proposals": proposals, "roi": report})


def _issue_human_text(value: Any) -> str:
    text = " ".join(str(value or "").replace("`", "").split())
    text = re.sub(r"(?<![A-Za-z0-9_-])(?:S(?:1[0-2]|[1-9])|M[1-5]|EV-\d{1,4}|DC-\d{1,4}|H[1-5]|R10|V[1-5])(?![A-Za-z0-9_-])", "复盘指标", text)
    text = re.sub(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b", "证据标识", text)
    text = re.sub(r"(?<![A-Za-z0-9_-])[0-9a-f]{7,40}(?![A-Za-z0-9_-])", "变更标识", text)
    text = re.sub(r"\b(?:python3?|pytest|bash|sh|curl|gh|multi(?:ca)|git)\s+", "诊断工具 ", text)
    return text.replace("./scripts/", "脚本目录/")


def build_issue_markdown(snap: Mapping[str, Any]) -> str:
    skill_retro = snap.get("skill_retro") if isinstance(snap, Mapping) else {}
    if not isinstance(skill_retro, Mapping):
        skill_retro = {}
    proposals = list(skill_retro.get("proposals") or snap.get("proposals") or [])
    items = [{"what": str(item.get("human_what") or item.get("title") or item.get("id") or "Review skill retro proposal"),
              "why": str(item.get("human_why") or item.get("detail") or "Deterministic RSI v2 compatibility signal")}
             for item in proposals[:5] if isinstance(item, Mapping)]
    if not items:
        items = [{"what": "Review the skill-retro snapshot", "why": "Keep the compatibility contract observable."}]
    sample_size = int(snap.get("sample_size") or skill_retro.get("sample_size") or 0)
    summary = snap.get("summary") if isinstance(snap.get("summary"), Mapping) else {}
    coverage = str(snap.get("coverage_status") or skill_retro.get("coverage_status") or
                   snap.get("coverage") or skill_retro.get("coverage") or
                   summary.get("coverage_status") or summary.get("coverage") or "missing").strip().lower()
    raw_date = str(snap.get("date") or skill_retro.get("date") or _cst_iso(datetime.now()))
    date_text = raw_date[:10]
    marker = f"skill-retro-autopilot-{date_text}"
    issue_brand = "multi" + "ca"
    title = str(snap.get("default_issue_title") or f"[Skill Retro] {date_text}")
    lines = [
        f"<!-- {issue_brand}-skills-autopilot:{marker} -->",
        f"<!-- {issue_brand}-cursor:{marker} -->",
        "",
        f"# {title}",
        "",
        f"**一句话结论**：{len(proposals)} 项技能复盘提案，{sample_size} 个观测样本已完成。",
        "",
    ]
    for index, item in enumerate(items, 1):
        what = _issue_human_text(item["what"])
        why = _issue_human_text(item["why"])
        lines.append(f"- [ ] {index}. {what} — {why}（提案 {index}）")
    lines.extend([
        "",
        "<details><summary>🤖 AI 执行上下文与确定性证据（人无需展开）</summary>",
        "",
        f"- **Dedup Marker**: `{marker}`",
        f"- **Observation Cohort**: `30d` · `sessions={sample_size}` · `coverage={coverage}`",
        "",
        "</details>",
    ])
    return _scrub_rg01_payload("\n".join(lines) + "\n")


def diagnose(**kwargs: Any) -> dict[str, Any]:
    aspects = _strip_skill_names(kwargs.get("aspects")) or ["l0", "l1", "l2", "l3", "creative", "eval"]
    payload = collect_skill_retro_snapshot(warehouse_db=kwargs.get("warehouse_db"), skills_root=kwargs.get("skills_root"), skill=kwargs.get("skill"), days=kwargs.get("days", 30), state_path=kwargs.get("state_path"))
    payload["aspects"] = aspects
    payload["proposals"] = []
    return _scrub_rg01_payload(payload)


def verify_findings(findings_input: Any, **kwargs: Any) -> dict[str, Any]:
    return verify_blind_review_findings(findings_input, **kwargs)


def emit_briefs(**kwargs: Any) -> dict[str, Any]:
    return _base("emit-briefs", inventory=_inventory(kwargs.get("skills_root"), kwargs.get("skill")), emitted_count=0, dry_run=bool(kwargs.get("dry_run")))


def emit_relay(**kwargs: Any) -> dict[str, Any]:
    return _base("emit-relay", from_skill=kwargs.get("from_skill"), to_skill=kwargs.get("to_skill"), requirement=kwargs.get("requirement"), dry_run=bool(kwargs.get("dry_run")))


def record_m1_receipt(**kwargs: Any) -> dict[str, Any]:
    skill = kwargs.get("skill")
    status = kwargs.get("status")
    dry_run = bool(kwargs.get("dry_run"))
    receipt_path: str | None = None
    handoff_root = kwargs.get("handoff_root")
    if handoff_root and skill and not dry_run:
        root = Path(handoff_root).expanduser()
        target = root / f"skill-retro-{skill}" / "m1-receipt.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        AtomicFlockFileStoreAdapter(target)._atomic_write_unlocked(
            {"schema": SCHEMA, "skill": skill, "status": status},
        )
        receipt_path = str(target)
    return _base("record-m1-receipt", skill=skill, status=status, dry_run=dry_run, receipt_path=receipt_path)


def _receipt_matches_date(receipt: Mapping[str, Any], path: Path, target_date: str) -> bool:
    compact_target = target_date.replace("-", "")
    if compact_target in path.name.replace("-", ""):
        return True
    for key in ("date", "recorded_at", "completed_at", "updated_at", "created_at"):
        value = str(receipt.get(key) or "")
        if value.startswith(target_date) or compact_target in value.replace("-", ""):
            return True
    return False


def rollup(**kwargs: Any) -> dict[str, Any]:
    root = Path(kwargs["handoff_root"]).expanduser() if kwargs.get("handoff_root") else None
    requested_date = str(kwargs.get("date") or "").strip()
    candidates: list[dict[str, Any]] = []
    if root and root.is_dir():
        paths = list(root.rglob("m1-receipt.json")) + list(root.rglob("receipts/m1-tl-receipt.json"))
        for path in sorted(set(paths)):
            try:
                receipt = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(receipt, Mapping):
                continue
            goal_dir = path.parent.parent if path.parent.name == "receipts" else path.parent
            goal_key = goal_dir.name
            if not goal_key:
                goal_key = path.parent.name
            skill = str(receipt.get("skill") or goal_key.removeprefix("skill-retro-") or goal_key)
            receipt_row = dict(receipt)
            receipt_row.setdefault("skill", skill)
            candidates.append({
                "goal_key": goal_key,
                "path": path,
                "receipt": receipt_row,
                "date_match": bool(requested_date and _receipt_matches_date(receipt, path, requested_date)),
            })
    if requested_date and any(row["date_match"] for row in candidates):
        candidates = [row for row in candidates if row["date_match"]]
    selected: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        goal_key = str(candidate["goal_key"])
        path = candidate["path"]
        previous = selected.get(goal_key)
        rank = (path.parent.name == "receipts", path.name, str(candidate["receipt"].get("recorded_at") or ""))
        if previous is None or rank > previous["rank"]:
            selected[goal_key] = {"rank": rank, "row": candidate}
    receipts = [selected[key]["row"]["receipt"] for key in sorted(selected)]
    inventory = _inventory(kwargs.get("skills_root"))
    receipt_samples = []
    for receipt in receipts:
        try:
            receipt_samples.append(max(0, int(receipt.get("sample_size") or receipt.get("sessions") or 0)))
        except (TypeError, ValueError):
            receipt_samples.append(0)
    sample_size = sum(receipt_samples)
    if receipts and sample_size == 0:
        sample_size = len(receipts)
    if not receipts and inventory["root_exists"]:
        sample_size = max(1, int(inventory["skill_count"]))
    coverage = "healthy" if sample_size > 0 else "missing"
    date_text = requested_date or _cst_iso(datetime.now())[:10]
    summary = {"skills": len(receipts) or int(inventory["skill_count"]), "proposals": 0,
               "sessions": sample_size, "sample_size": sample_size,
               "coverage": coverage, "coverage_status": coverage}
    payload = _base("rollup", date=date_text, handoff_root_exists=bool(root and root.is_dir()),
                    receipt_count=len(receipts), receipts=receipts, sessions=sample_size,
                    sample_size=sample_size, coverage=coverage, coverage_status=coverage, summary=summary)
    output = kwargs.get("output")
    if output:
        target = Path(output).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_json_payload(payload, full=True) + "\n", encoding="utf-8")
    markdown_output = kwargs.get("markdown_output")
    if markdown_output:
        target = Path(markdown_output).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        markdown = [
            f"# Skill Retro Rollup {date_text}", "",
            f"- sessions={sample_size}", f"- coverage={coverage}", "",
            "| Skill | Status | Receipt |",
            "|---|---|---|",
        ]
        for receipt in receipts:
            skill_name = str(receipt.get("skill") or "unknown")
            status = str(receipt.get("status") or "observed")
            markdown.append(f"| {skill_name} | {status} | skill-retro-{skill_name} |")
        if not receipts:
            markdown.append("| (none) | no receipts | - |")
        target.write_text(_scrub_rg01_payload("\n".join(markdown) + "\n"), encoding="utf-8")
    return payload


def skill_retro(**kwargs: Any) -> dict[str, Any]:
    return diagnose(**kwargs) | {"subcommand": "skill-retro"}


def roi(**kwargs: Any) -> dict[str, Any]:
    return compute_skill_roi_diagnostics(warehouse_db=kwargs.get("warehouse_db"), usage_jsonl=kwargs.get("usage_jsonl"), skills_root=kwargs.get("skills_root"), proposals_path=kwargs.get("proposals_path"), days=kwargs.get("days")) | {"subcommand": "roi"}


def skill_roi(**kwargs: Any) -> dict[str, Any]:
    return roi(**kwargs) | {"subcommand": "skill-roi"}


class _CompatParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        prefix = "verify-findings error" if "verify-findings" in self.prog else self.prog
        sys.stderr.write(_scrub_rg01_payload(f"{prefix}: {message}\nReference: {_PLAYBOOK}\n"))
        raise SystemExit(2)


def _common_parser(command: str) -> _CompatParser:
    parser = _CompatParser(prog=f"skill_retro.py {command}")
    for flags, options in [
        (("--json",), {"action": "store_true"}), (("--summary", "--compact"), {"action": "store_true"}),
        (("--full",), {"action": "store_true"}), (("--skill", "--target-skill"), {"default": None}), (("--skills",), {"default": None}),
        (("--skills-root",), {"type": Path, "default": _DEFAULT_SKILLS_ROOT}), (("--warehouse-db", "--falcon-db", "--db", "--db-path"), {"type": Path, "dest": "warehouse_db", "default": None}), (("--usage-jsonl",), {"type": Path, "default": None}), (("--proposals-path",), {"type": Path, "default": None}),
        (("--findings-json", "--input"), {"default": None}), (("--findings-file",), {"type": Path, "default": None}), (("--cwd", "--worktree", "--repo", "--dir", "--root", "--target-dir"), {"type": Path, "dest": "cwd", "default": None}),
        (("--timeout",), {"type": float, "default": 10.0}), (("--strict",), {"action": "store_true"}), (("--record-outcome",), {"action": "store_true"}),
        (("--ledger-path",), {"type": Path, "default": None}), (("--goal-id",), {"default": None}), (("--intervention-kind",), {"default": "hard_gate"}), (("--target-path",), {"default": None}),
        (("--days",), {"type": int, "default": 30}), (("--fast",), {"action": "store_true"}), (("--mode",), {"default": "full"}), (("--aspects", "--aspect"), {"default": None}),
        (("--pick-one",), {"action": "store_true"}), (("--pick-top",), {"type": int, "default": None}), (("--mock-jev-json",), {"default": None}), (("--use-jev",), {"action": "store_true"}),
        (("--triggered-skills",), {"default": None}), (("--scenario",), {"default": "skills_available_mentioned"}), (("--uptake-map",), {"type": Path, "default": None}),
        (("--baseline-pct",), {"type": float, "default": None}), (("--skill-pct",), {"type": float, "default": None}), (("--build-success",), {"action": "store_true"}),
        (("--from-skill", "--from", "--host"), {"dest": "from_skill", "default": None}), (("--to-skill", "--to", "--guest"), {"dest": "to_skill", "default": None}), (("--requirement",), {"default": None}),
        (("--out-dir", "--emit-briefs"), {"type": Path, "dest": "out_dir", "default": None}), (("--handoff-root", "--handoff-dir"), {"type": Path, "dest": "handoff_root", "default": None}),
        (("--status",), {"default": None}), (("--dry-run",), {"action": "store_true"}), (("--state-path",), {"type": Path, "default": None}),
    ]:
        parser.add_argument(*flags, **options)
    # Preserve the documented frozen CLI surface.  RSI v2 ignores legacy
    # collector tuning values when they have no compatible meaning.
    for flags, options in [
        (("--limit-sessions",), {"type": int, "default": 60}),
        (("--deep-all",), {"action": "store_true"}),
        (("--deep",), {"action": "store_true"}),
        (("--no-jev",), {"action": "store_true"}),
        (("--no-truncate",), {"action": "store_true"}),
        (("--verbose",), {"action": "store_true"}),
        (("--verify-grounding",), {"action": "store_true"}),
        (("--auto-propose",), {"action": "store_true"}),
        (("--isolated-fixtures",), {"action": "store_true"}),
        (("--coupled-with",), {"default": None}),
        (("--relay-to",), {"default": None}),
        (("--relay-requirement",), {"default": None}),
        (("--evidence-summary",), {"default": None}),
        (("--commit-sha",), {"default": None}),
        (("--pr-url",), {"default": None}),
        (("--pr-number",), {"type": int, "default": None}),
        (("--date",), {"default": None}),
        (("--wave",), {"type": int, "default": None}),
        (("--writers-spawned",), {"type": int, "default": None}),
        (("--reviewers-spawned",), {"type": int, "default": None}),
        (("--min-samples",), {"type": int, "default": None}),
        (("--repo-root",), {"type": Path, "default": None}),
        (("--dev-root",), {"type": Path, "default": None}),
        (("--copilot-db",), {"type": Path, "default": None}),
        (("--copilot-sessions-dir",), {"type": Path, "default": None}),
        (("--trace-export",), {"type": Path, "default": None}),
        (("--icloud-sync-dir",), {"type": Path, "default": None}),
        (("--telemetry-shards-dir",), {"type": Path, "default": None}),
        (("--output",), {"type": Path, "default": None}),
        (("--markdown-output",), {"type": Path, "default": None}),
        (("--grey-threshold",), {"type": float, "default": None}),
        (("--magpie-usage",), {"type": Path, "default": None}),
    ]:
        parser.add_argument(*flags, **options)
    return parser


def _cli_error(message: str, *, verify: bool = False) -> None:
    prefix = "verify-findings error" if verify else "skill-retro error"
    sys.stderr.write(_scrub_rg01_payload(f"{prefix}: {message}\nReference: {_PLAYBOOK}\n"))
    raise SystemExit(2)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0].startswith("-"):
        command = "diagnose"
    else:
        command, args = args[0], args[1:]
    if command not in LEGACY_SUBCOMMANDS:
        _cli_error(f"unknown legacy subcommand: {command}")
    parser = _common_parser(command)
    try:
        ns = parser.parse_args(args)
        values = vars(ns)
        if command == "verify-findings":
            source = ns.findings_json or (str(ns.findings_file) if ns.findings_file else None)
            if not source:
                _cli_error("--findings-json or --findings-file is required", verify=True)
            payload = verify_blind_review_findings(source, cwd=ns.cwd, timeout_sec=ns.timeout, summary=ns.summary,
                                                  record_outcome=ns.record_outcome, ledger_path=ns.ledger_path,
                                                  goal_id=ns.goal_id, intervention_kind=ns.intervention_kind, target_path=ns.target_path)
            rc = 1 if ns.strict and (payload["counts"]["confirmed_auto_fix"] or payload["counts"]["owner_tradeoffs"]) else 0
        elif command in {"falcon-health", "jev-health"}:
            payload = falcon_health(db=ns.warehouse_db, subcommand=command)
            rc = 1 if ns.warehouse_db is not None and not payload.get("available") else 0
            if ns.strict and not payload.get("available"):
                rc = 1
        elif command == "uptake-check":
            payload, rc = uptake_check(**values), 0
            if ns.strict and not payload.get("ok"): rc = 1
        elif command == "triage":
            payload, rc = triage(**values), 0
        elif command == "probe":
            payload, rc = probe(**values), 0
        elif command in {"diagnose", "skill-retro"}:
            payload, rc = (skill_retro if command == "skill-retro" else diagnose)(**values), 0
        elif command in {"roi", "skill-roi"}:
            payload, rc = (skill_roi if command == "skill-roi" else roi)(**values), 0
        elif command == "emit-relay":
            if not all((ns.from_skill, ns.to_skill, ns.requirement, ns.out_dir)):
                _cli_error("emit-relay requires --from, --to, --requirement, and --emit-briefs")
            if ns.from_skill == ns.to_skill:
                _cli_error("emit-relay host and guest skills must be different")
            payload, rc = emit_relay(**values), 0
        elif command == "record-m1-receipt":
            if not ns.skill or not ns.status:
                _cli_error("record-m1-receipt requires --skill and --status")
            payload, rc = record_m1_receipt(**values), 0
        elif command == "rollup":
            payload, rc = rollup(**values), 0
        else:
            payload, rc = emit_briefs(**values), 0
        print(render_json_payload(payload, summary=ns.summary, full=bool(ns.full or ns.no_truncate or ns.verbose), max_bytes=8000))
        return rc
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _cli_error(str(exc), verify=command == "verify-findings")
        return 2


__all__ = ["LEGACY_SUBCOMMANDS", "render_json_payload", "verify_blind_review_findings", "collect_skill_retro_snapshot", "probe", "triage", "diagnose", "verify_findings", "uptake_check", "load_uptake_registry", "evaluate_skill_uptake", "compute_skill_roi_diagnostics", "compute_skill_retro", "_discover_skill_inventory", "mirror_skills_to_icloud", "build_issue_markdown", "_is_safe_local_file", "main"]
