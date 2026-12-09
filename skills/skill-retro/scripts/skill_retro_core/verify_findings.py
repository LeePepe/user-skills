from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import shlex
from .common import *

"""Layer C Automated Repro-Filter (`verify-findings`) for the 3-Gate Zero-Owner-Referee Flow."""

VALID_FINDING_CATEGORIES: frozenset[str] = frozenset({'contract_breach', 'architecture_smell', 'tradeoff'})
VERIFY_FINDINGS_MAX_TIMEOUT_SEC = 10.0
_SHELL_META_RE = re.compile(r'(\|\||&&|[|;<>`]|[$]\()')
_DESTRUCTIVE_REPRO_RE = re.compile(
    r'(?:^|[\s;|&])(?:rm\s+-rf\b|git\s+reset\s+--hard\b|git\s+clean\s+-fd|git\s+push\b|mkfs\b|dd\s+if=)'
)
_VALID_JSON_ESCAPE_CHARS = frozenset({'"', '\\', '/', 'b', 'f', 'n', 'r', 't', 'u'})


def _repair_invalid_json_escapes(raw_text: str) -> str:
    """Repair shell-escaped invalid JSON escape sequences inside JSON strings."""
    if '\\' not in raw_text:
        return raw_text
    buf: list[str] = []
    in_string = False
    repaired = False
    i = 0
    while i < len(raw_text):
        ch = raw_text[i]
        if not in_string:
            buf.append(ch)
            if ch == '"':
                in_string = True
            i += 1
            continue
        if ch == '\\':
            if i + 1 >= len(raw_text):
                buf.append('\\\\')
                repaired = True
                i += 1
                continue
            nxt = raw_text[i + 1]
            if nxt in _VALID_JSON_ESCAPE_CHARS:
                buf.append('\\')
                buf.append(nxt)
                i += 2
                if nxt == 'u':
                    hex_slice = raw_text[i : i + 4]
                    if len(hex_slice) == 4 and all((c in '0123456789abcdefABCDEF' for c in hex_slice)):
                        buf.append(hex_slice)
                        i += 4
                continue
            buf.append('\\\\')
            buf.append(nxt)
            repaired = True
            i += 2
            continue
        buf.append(ch)
        if ch == '"':
            in_string = False
        i += 1
    return ''.join(buf) if repaired else raw_text


def _loads_findings_json_text(raw_text: str) -> Any:
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as exc:
        if 'Invalid \\escape' not in exc.msg:
            raise ValueError(f'invalid JSON in --findings-json: {exc.msg}') from exc
        repaired = _repair_invalid_json_escapes(raw_text)
        if repaired == raw_text:
            raise ValueError(f'invalid JSON in --findings-json: {exc.msg}') from exc
        try:
            return json.loads(repaired)
        except json.JSONDecodeError as repaired_exc:
            raise ValueError(f'invalid JSON in --findings-json: {repaired_exc.msg}') from repaired_exc


def _load_findings_payload(findings_input: Any) -> list[dict[str, Any]]:
    if isinstance(findings_input, (str, Path)):
        raw_arg = str(findings_input).strip()
        if not raw_arg:
            raise ValueError('empty --findings-json input')
        if raw_arg == '-':
            raw_text = sys.stdin.read()
        elif raw_arg.startswith('@'):
            file_part = raw_arg[1:].strip()
            if not file_part:
                raise ValueError('findings @file path is empty')
            candidate = Path(file_part).expanduser()
            if not candidate.exists():
                raise ValueError(f'findings file not found: {candidate}')
            if not candidate.is_file():
                raise ValueError(f'findings path is not a regular file: {candidate}')
            raw_text = candidate.read_text(encoding='utf-8')
        else:
            candidate = Path(raw_arg).expanduser()
            if not raw_arg.startswith(('{', '[')) and candidate.exists():
                if not candidate.is_file():
                    raise ValueError(f'findings path is not a regular file: {candidate}')
                raw_text = candidate.read_text(encoding='utf-8')
            elif not raw_arg.startswith(('{', '[')) and ('/' in raw_arg or raw_arg.endswith('.json')):
                raise ValueError(f'findings file not found: {candidate}')
            else:
                raw_text = raw_arg
        parsed = _loads_findings_json_text(raw_text)
    else:
        parsed = findings_input

    if isinstance(parsed, Mapping):
        raw_list = parsed.get('findings')
        if not isinstance(raw_list, Sequence) or isinstance(raw_list, (str, bytes)):
            raise ValueError("findings JSON object must contain a 'findings' array")
    elif isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        raw_list = parsed
    else:
        raise ValueError('findings payload must be a JSON array or an object with "findings"')

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_list, 1):
        if not isinstance(item, Mapping):
            raise ValueError(f'finding #{idx} must be a JSON object')
        fid = str(item.get('id') or '').strip()
        title = str(item.get('title') or '').strip()
        category = str(item.get('category') or '').strip().lower()
        if not fid or not title:
            raise ValueError(f"finding #{idx} requires non-empty 'id' and 'title'")
        if category not in VALID_FINDING_CATEGORIES:
            allowed = ', '.join(sorted(VALID_FINDING_CATEGORIES))
            raise ValueError(f"finding {fid!r} has invalid category {category!r} (expected one of: {allowed})")
        normalized.append(dict(item, id=fid, title=title, category=category))
    return normalized


def _extract_repro_spec(finding: Mapping[str, Any]) -> tuple[str | list[str] | None, int | None, str | None]:
    raw_repro = finding.get('repro_cmd')
    if raw_repro is None:
        raw_repro = finding.get('repro_check')
    expect_exit_raw = finding.get('expect_exit', finding.get('repro_expect_exit'))
    expect_stdout_raw = finding.get('expect_stdout', finding.get('repro_stdout_contains'))

    if isinstance(raw_repro, Mapping):
        if expect_exit_raw is None:
            expect_exit_raw = raw_repro.get('expect_exit')
        if expect_stdout_raw is None:
            expect_stdout_raw = raw_repro.get('expect_stdout')
        raw_repro = raw_repro.get('cmd') or raw_repro.get('command')

    cmd: str | list[str] | None = None
    if isinstance(raw_repro, str):
        cmd = raw_repro.strip() or None
    elif isinstance(raw_repro, Sequence) and not isinstance(raw_repro, (str, bytes)):
        tokens = [str(tok) for tok in raw_repro if str(tok)]
        cmd = tokens or None

    expect_exit = int(expect_exit_raw) if expect_exit_raw is not None else None
    expect_stdout = str(expect_stdout_raw) if expect_stdout_raw is not None and str(expect_stdout_raw) != '' else None
    return (cmd, expect_exit, expect_stdout)


def _execute_repro_command(
    cmd: str | list[str] | None,
    *,
    cwd: Path,
    timeout_sec: float,
    expect_exit: int | None=None,
    expect_stdout: str | None=None,
) -> dict[str, Any]:
    if cmd is None:
        return {
            'reproduced': False,
            'reason': 'missing_repro_cmd',
            'exit_code': None,
            'timed_out': False,
            'duration_ms': 0.0,
            'stdout_snippet': '',
            'stderr_snippet': '',
        }

    cmd_text = ' '.join(cmd) if isinstance(cmd, list) else cmd
    if _DESTRUCTIVE_REPRO_RE.search(cmd_text):
        return {
            'reproduced': False,
            'reason': 'destructive_repro_cmd_blocked',
            'exit_code': None,
            'timed_out': False,
            'duration_ms': 0.0,
            'stdout_snippet': '',
            'stderr_snippet': 'blocked destructive command in repro_cmd',
        }

    use_shell = False
    if isinstance(cmd, list):
        argv = list(cmd)
    elif _SHELL_META_RE.search(cmd):
        argv = ['/bin/sh', '-c', cmd]
        use_shell = True
    else:
        try:
            argv = shlex.split(cmd)
        except ValueError as exc:
            return {
                'reproduced': False,
                'reason': 'malformed_repro_cmd',
                'exit_code': None,
                'timed_out': False,
                'duration_ms': 0.0,
                'stdout_snippet': '',
                'stderr_snippet': str(exc)[:240],
            }
    if not argv:
        return {
            'reproduced': False,
            'reason': 'missing_repro_cmd',
            'exit_code': None,
            'timed_out': False,
            'duration_ms': 0.0,
            'stdout_snippet': '',
            'stderr_snippet': '',
        }
    if not use_shell and argv[0] in {'python', 'python3'}:
        argv[0] = sys.executable

    t0 = time.monotonic()
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout_sec)
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        rc = int(proc.returncode)
    except subprocess.TimeoutExpired:
        if proc is not None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.communicate(timeout=0.5)
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            'reproduced': False,
            'reason': 'repro_timeout_exceeded',
            'exit_code': None,
            'timed_out': True,
            'duration_ms': elapsed_ms,
            'stdout_snippet': '',
            'stderr_snippet': f'repro_cmd timed out after {timeout_sec:.2f}s',
        }
    except OSError as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            'reproduced': False,
            'reason': 'repro_command_launch_error',
            'exit_code': 127,
            'timed_out': False,
            'duration_ms': elapsed_ms,
            'stdout_snippet': '',
            'stderr_snippet': str(exc)[:240],
        }

    stdout_clean = redact_text((stdout_raw or '').strip())[:400]
    stderr_clean = redact_text((stderr_raw or '').strip())[:400]
    combined_out = f'{stdout_raw or ""}\n{stderr_raw or ""}'

    if rc in {126, 127} and expect_exit not in {126, 127}:
        return {
            'reproduced': False,
            'reason': 'repro_command_not_executable',
            'exit_code': rc,
            'timed_out': False,
            'duration_ms': elapsed_ms,
            'stdout_snippet': stdout_clean,
            'stderr_snippet': stderr_clean,
        }

    if expect_exit is not None:
        exit_matched = rc == expect_exit
    else:
        exit_matched = rc != 0

    stdout_matched = True if expect_stdout is None else (expect_stdout in combined_out)
    reproduced = bool(exit_matched and stdout_matched)
    return {
        'reproduced': reproduced,
        'reason': 'reproduced' if reproduced else 'did_not_reproduce',
        'exit_code': rc,
        'timed_out': False,
        'duration_ms': elapsed_ms,
        'stdout_snippet': stdout_clean,
        'stderr_snippet': stderr_clean,
    }


def verify_blind_review_findings(
    findings_input: Any,
    *,
    cwd: Path | str | None=None,
    timeout_sec: float=VERIFY_FINDINGS_MAX_TIMEOUT_SEC,
    summary: bool=False,
    record_outcome: bool=False,
    ledger_path: Path | str | None=None,
    architecture_pool_path: Path | str | None=None,
    project_id: str | None=None,
    goal_id: str | None=None,
    intervention_kind: str="hard_gate",
    target_path: str | None=None,
) -> dict[str, Any]:
    """Run the 3-Gate Zero-Owner-Referee Repro-Filter on blind-review findings.

    - Gate 1 (`No Repro, No Fix`): executes `repro_cmd` / `repro_check` (bounded `<=10s`).
      Unreproduced non-architecture findings classify as `FALSE_POSITIVE_UNREPRODUCED` (`action="AUTO_DROP"`).
    - Gate 2 (`Class A / B / C Triage`):
      - `Class A` (`contract_breach` + `reproduced == True`) -> `action="AUTO_FIX"`
      - `Class B` (`architecture_smell`) -> `action="ARCHIVE_ARCHITECTURE_SMELL"` in the project pool; unreproduced items remain marked unreproduced.
      - `Class C` (`tradeoff` + `reproduced == True`) -> `action="OWNER_DECISION_BRIEF"`
    """
    eff_cwd = Path(cwd).expanduser().resolve() if cwd is not None else Path.cwd().resolve()
    if not eff_cwd.is_dir():
        raise ValueError(f'working directory does not exist: {eff_cwd}')
    try:
        eff_timeout = float(timeout_sec)
    except (TypeError, ValueError) as exc:
        raise ValueError('timeout_sec must be a positive number') from exc
    if eff_timeout <= 0:
        raise ValueError('timeout_sec must be > 0')
    eff_timeout = min(VERIFY_FINDINGS_MAX_TIMEOUT_SEC, eff_timeout)

    findings = _load_findings_payload(findings_input)
    confirmed_auto_fix: list[dict[str, Any]] = []
    dropped_findings: list[dict[str, Any]] = []
    architecture_smell_pool: list[dict[str, Any]] = []
    owner_tradeoffs: list[dict[str, Any]] = []
    all_results: list[dict[str, Any]] = []

    for item in findings:
        fid = item['id']
        title = item['title']
        category = item['category']
        cmd, expect_exit, expect_stdout = _extract_repro_spec(item)
        repro_res = _execute_repro_command(
            cmd,
            cwd=eff_cwd,
            timeout_sec=eff_timeout,
            expect_exit=expect_exit,
            expect_stdout=expect_stdout,
        )
        reproduced = bool(repro_res['reproduced'])
        cmd_display = _redact_command_sample(
            ' '.join(cmd) if isinstance(cmd, list) else str(cmd or '')
        ) if cmd is not None else ''

        if category == 'architecture_smell':
            classification = 'CLASS_B_ARCHITECTURE_SMELL'
            finding_class = 'Class B'
            action = 'ARCHIVE_ARCHITECTURE_SMELL'
            target_bucket = architecture_smell_pool
        elif not reproduced:
            classification = 'FALSE_POSITIVE_UNREPRODUCED'
            finding_class = 'Unreproduced'
            action = 'AUTO_DROP'
            target_bucket = dropped_findings
        elif category == 'contract_breach':
            classification = 'CLASS_A_CONTRACT_BREACH'
            finding_class = 'Class A'
            action = 'AUTO_FIX'
            target_bucket = confirmed_auto_fix
        else:
            classification = 'CLASS_C_TRADEOFF'
            finding_class = 'Class C'
            action = 'OWNER_DECISION_BRIEF'
            target_bucket = owner_tradeoffs

        record: dict[str, Any] = {
            'id': fid,
            'title': title,
            'category': category,
            'finding_class': finding_class,
            'classification': classification,
            'action': action,
            'reproduced': reproduced,
            'repro_cmd': cmd_display,
            'repro_reason': repro_res['reason'],
            'exit_code': repro_res['exit_code'],
            'timed_out': repro_res['timed_out'],
            'duration_ms': repro_res['duration_ms'],
        }
        if not summary:
            record['stdout_snippet'] = repro_res['stdout_snippet']
            record['stderr_snippet'] = repro_res['stderr_snippet']
        target_bucket.append(record)
        all_results.append(record)

    recorded_pool_path: str | None = None
    if architecture_smell_pool:
        env_path = os.environ.get("SKILL_RETRO_ARCHITECTURE_SMELL_POOL", "").strip()
        pool_path = Path(architecture_pool_path).expanduser() if architecture_pool_path is not None else Path(env_path or "~/.local/state/skill-retro/architecture-smell-pool.jsonl").expanduser()
        if pool_path.is_symlink():
            raise ValueError("refusing symlinked architecture evidence pool")
        pool_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(pool_path.parent, 0o700)
        from retro_core.outcome_ledger import private_reference
        if pool_path.is_symlink():
            raise ValueError("refusing symlinked architecture evidence pool")
        if project_id is None:
            project_id = str(eff_cwd)
        project_key = private_reference(str(project_id), profile="architecture-project", path=pool_path)
        fd = os.open(pool_path, os.O_CREAT | os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.lseek(fd, 0, os.SEEK_SET)
            existing_data = b""
            while chunk := os.read(fd, 65536):
                existing_data += chunk
            known_keys = set()
            for line in existing_data.splitlines():
                with contextlib.suppress(json.JSONDecodeError):
                    existing = json.loads(line)
                    if isinstance(existing, dict) and existing.get("project_key") == project_key and existing.get("finding_key"):
                        known_keys.add(str(existing["finding_key"]))
            os.lseek(fd, 0, os.SEEK_END)
            for record in architecture_smell_pool:
                key = private_reference(f"{project_key}:{record['id']}", profile="architecture-finding", path=pool_path)
                if key in known_keys:
                    continue
                zero_pii = {
                    "schema": "architecture-smell-pool/v1", "project_key": project_key, "finding_key": key,
                    "claim_key": private_reference(str(record["title"]), profile="architecture-claim", path=pool_path),
                    "category": record["category"], "classification": record["classification"],
                    "action": record["action"], "reproduced": record["reproduced"],
                    "repro_reason": record["repro_reason"],
                }
                encoded = json.dumps(zero_pii, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                os.write(fd, encoded)
                os.fsync(fd)
                known_keys.add(key)
        finally:
            os.close(fd)
        recorded_pool_path = "architecture-smell-pool.jsonl"

    recorded_outcomes: list[str] = []
    if record_outcome:
        from retro_core import outcome_ledger
        ledger = Path(ledger_path).expanduser() if ledger_path is not None else None
        categories = {"contract_breach": "miss", "tradeoff": "rework"}
        for finding in all_results:
            if finding["category"] == "architecture_smell":
                continue
            if not finding["reproduced"]:
                continue
            outcome = outcome_ledger.append_outcome({
                "unit": "ring5", "node_id": f"verify-findings-{finding['id']}", "grain": "task", "scope": "cross_stage",
                "key": {"goal_id": goal_id, "spec_sha": None, "pr": None, "release": None, "cohort": None},
                "finding": {"kind": categories[finding["category"]],
                            "claim": "Record a reproduced verification finding for follow-up",
                            "evidence_refs": [f"finding:{hashlib.sha256(finding['id'].encode()).hexdigest()}"]},
                "attribution": {"trigger": "ring5", "contributing": [], "detect_gap": "ring5", "recover_gap": None,
                                "best_intervention_point": "ring5"},
                "verdict_source": "deterministic", "confidence": "corroborated",
                "intervention": {"kind": intervention_kind, "target_path": target_path},
                "exposure": {"min_samples": 5, "samples": 0, "as_of": None},
                "coverage": {"status": "complete", "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "reason": None},
                "state_reason": "Record reproduced verification finding before intervention",
            }, ledger)
            confirmed = outcome_ledger.advance_outcome(outcome["outcome_id"], "confirmed", path=ledger,
                                                       state_reason="Deterministic repro confirmed the finding")
            recorded_outcomes.append(confirmed["outcome_id"])

    payload: dict[str, Any] = {
        'ok': True,
        'schema': 'skill-retro-verify-findings/v1',
        'timeout_cap_sec': eff_timeout,
        'total_findings': len(all_results),
        'counts': {
            'total': len(all_results),
            'confirmed_auto_fix': len(confirmed_auto_fix),
            'dropped_findings': len(dropped_findings),
            'architecture_smell_pool': len(architecture_smell_pool),
            'owner_tradeoffs': len(owner_tradeoffs),
        },
        'confirmed_auto_fix': confirmed_auto_fix[:10] if summary else confirmed_auto_fix,
        'dropped_findings': dropped_findings[:10] if summary else dropped_findings,
        'architecture_smell_pool': architecture_smell_pool[:10] if summary else architecture_smell_pool,
        'architecture_pool_recorded': bool(recorded_pool_path),
        'owner_tradeoffs': owner_tradeoffs[:10] if summary else owner_tradeoffs,
        'recorded_outcome_ids': recorded_outcomes,
    }
    if not summary:
        payload['results'] = all_results
    return payload
