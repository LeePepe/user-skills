#!/usr/bin/env python3
"""Cross-Repo Gate, Slow Script & Hook Drift Detector (`repo-kit`).
Detects 6 classes of cross-repo verification/gate drift and speed bottlenecks:
  - RG-001 (missing_verify_entrypoint): Repo has CI workflows or git hooks (.githooks / scripts/hooks)
            or product packages/sources but lacks an executable `scripts/verify`.
  - RG-002 (missing_incremental_verify): `scripts/verify` exists but lacks incremental path-scoped
            selection (`--changed`, `VERIFY_BASE`, `git diff --name-only`, or `detect_changed_files`).
  - RG-003 (serial_layer_or_suite_runner): `scripts/verify` or gate script executes layers/suites in a
            serial loop (`for layer in $layers; do ... context run "$layer"` instead of passing all
            `$layers` at once to `context run $layers` which runs `_topological_waves` + `ThreadPoolExecutor`,
            or running multiple test suites sequentially without a worker pool).
  - RG-004 (prepush_forces_full_or_bypasses_verify): Active `pre-push` hook unconditionally forces
            `scripts/verify --all` (without a `VERIFY_ALL=1` guard) or fails to invoke `scripts/verify`
            when `scripts/verify` exists.
  - RG-005 (hook_path_or_ci_drift): `git config core.hooksPath` is unset or points to a directory where
            `pre-push` is missing/non-executable while `.githooks/pre-push` or `scripts/hooks/pre-push`
            exists, or `.github/workflows/ci.yml` does not invoke `scripts/verify` / `shared-ci/quality.yml`.
  - RG-006 (shared_ci_pin_drift): Repo pins an outdated `shared-ci` SHA compared to local `shared-ci` HEAD
            or uses legacy inline `AGENTS.md` pin without `.github/repo-contract.json`.
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping, Sequence
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
from pr_facts import REFERENCE_DOC as PR_FACTS_REFERENCE, build_pr_facts_report
from gate_scope import is_self_provider_verify as _is_self_provider_verify
from gate_scope import local_git_config as _local_git_config
from gate_scope import repo_scope as _repo_scope
from worktree_facts import build_worktree_error_report, collect_worktree_facts
from repo_sync import discover_target_repos as _discover_target_repos, run_sync_cli
from shared_dedup import CANONICAL_SHARED_KITS, build_shared_dedup_report, run_shared_dedup_cli
DEFAULT_DEV_ROOT = Path.home() / "Development"
REFERENCE_DOC = "skills/repo-kit/references/repo-bound-skills-and-gates.md"
CACHE_DIR = Path(tempfile.gettempdir()) / "repo-kit-gate-audit-cache"
CACHE_TTL_SECONDS = 60.0
MAX_JSON_BYTES = 15_000
COMPACT_JSON_BYTES = 15_000
UF_DATALESS = 0x40000000
RULE_METADATA: dict[str, dict[str, str]] = {
    "RG-001": {
        "category": "missing_verify_entrypoint",
        "severity": "P1",
        "speedup_angle": "angle_d_tiered_fast_fail",
        "title": "Missing executable `scripts/verify` entrypoint",
    },
    "RG-002": {
        "category": "missing_incremental_verify",
        "severity": "P1",
        "speedup_angle": "angle_a_path_scoped",
        "title": "`scripts/verify` lacks incremental path-scoped selection",
    },
    "RG-003": {
        "category": "serial_layer_or_suite_runner",
        "severity": "P2",
        "speedup_angle": "angle_c_parallel_dag",
        "title": "Serial layer or test-suite loop in `scripts/verify` / hook",
    },
    "RG-004": {
        "category": "prepush_forces_full_or_bypasses_verify",
        "severity": "P1",
        "speedup_angle": "angle_a_path_scoped",
        "title": "`pre-push` forces `--all` or bypasses `scripts/verify`",
    },
    "RG-005": {
        "category": "hook_path_or_ci_drift",
        "severity": "P2",
        "speedup_angle": "angle_d_tiered_fast_fail",
        "title": "`core.hooksPath` or `.github/workflows/ci.yml` drift",
    },
    "RG-006": {
        "category": "shared_ci_pin_drift",
        "severity": "P2",
        "speedup_angle": "angle_b_watermark_cache",
        "title": "Outdated `shared-ci` SHA pin or missing `.github/repo-contract.json`",
    },
}
RULE_PENALTIES: dict[str, int] = {
    "RG-001": 30,
    "RG-002": 20,
    "RG-003": 15,
    "RG-004": 20,
    "RG-005": 15,
    "RG-006": 10,
}

_USER_HOME_PREFIX = "/" + "Users/"
_LINUX_HOME_PREFIX = "/" + "home/"
_USER_HOME_PATH_RE = re.compile(
    r"(?:" + _USER_HOME_PREFIX + r"|" + _LINUX_HOME_PREFIX + r")[^/\s\"'<>`|)]+"
)

_SERIAL_CONTEXT_LOOP_RE = re.compile(
    r"(?:for\s+\w+\s+in\s+[^;\n]+;\s*do|while\s+[^\n]*read\s+[^\n]*;\s*do)[\s\S]{0,260}?"
    r"(?:context\s+run|run_layer|scripts/context/run|\$\{?context\[@\]\}?\s+run)\b",
    re.MULTILINE,
)
_INCREMENTAL_VERIFY_RE = re.compile(
    r"(?:--changed\b|VERIFY_BASE\b|git\s+diff\s+--name-only|detect_changed_files|verify_runner\.py)",
    re.MULTILINE,
)
_PREPUSH_FORCE_ALL_RE = re.compile(
    r"^\s*(?:exec\s+)?(?:\"\$REPO_ROOT/|\$\(git rev-parse --show-toplevel\)/|\./)?scripts/verify\"?\s+--all\b",
    re.MULTILINE,
)
_PREPUSH_CALLS_VERIFY_RE = re.compile(r"(?:^|[\s\"'/])scripts/verify\b", re.MULTILINE)
_SHARED_CI_PIN_RE = re.compile(r"shared-ci(?:@|/blob/|/[^@\s]+@)([0-9a-f]{7,40})")

def _prepush_forces_all(code: str) -> bool:
    lines = code.splitlines()
    for index, line in enumerate(lines):
        if _PREPUSH_FORCE_ALL_RE.search(line):
            context = "\n".join(lines[max(0, index - 3) : index + 1])
            if "VERIFY_ALL" not in context:
                return True
    return False

class _SelfDisclosingRepoKitParser(argparse.ArgumentParser):
    """ArgumentParser that prints a <=3 line fix + pointer to repo-bound-skills-and-gates.md on exit=2."""

    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[repo-kit] CLI error: {message}\n"
            "  Fix: run `python3 skills/repo-kit/scripts/repo_gate_auditor.py {scan,check,audit,bottlenecks,loop-check,shared-dedup,sync-all,worktree-facts,pr-facts} [--repo <dir> | --dev-root <dir>] --json`\n"
            f"  Reference: {REFERENCE_DOC} | skills/repo-kit/references/eval-cases.json\n"
        )
        raise SystemExit(2)

def _redact_path(raw: str | Path, *, dev_root: Path | None = None) -> str:
    text = str(raw or "")
    home_str = str(Path.home())
    if dev_root is not None:
        for cand in {str(dev_root), str(dev_root.resolve())}:
            if cand and cand != "/":
                text = text.replace(cand, "~/Development")
    if home_str and home_str != "/":
        text = text.replace(home_str, "~")
    text = _USER_HOME_PATH_RE.sub("~", text)
    return text

def _display_rel_path(path: Path | None, repo_dir: Path, *, dev_root: Path | None = None) -> str:
    """Safely format a path relative to repo_dir, falling back without raising ValueError when outside repo_dir."""
    if path is None:
        return "pre-push"
    for cand_path, cand_repo in ((path, repo_dir), (path.resolve(), repo_dir.resolve())):
        try:
            return cand_path.relative_to(cand_repo).as_posix()
        except ValueError:
            continue
    if path.parent.name:
        return f"{path.parent.name}/{path.name}"
    return _redact_path(path.name or str(path), dev_root=dev_root)

def _is_git_repo(path: Path) -> bool:
    try:
        return path.is_dir() and ((path / ".git").is_dir() or (path / ".git").is_file())
    except OSError:
        return False


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _gate_file_paths(repo_dir: Path) -> list[Path]:
    paths = [
        repo_dir / "scripts" / "verify",
        repo_dir / "scripts" / "verify_runner.py",
        repo_dir / ".githooks" / "pre-push",
        repo_dir / "scripts" / "hooks" / "pre-push",
        repo_dir / ".git" / "config",
        repo_dir / ".git" / "hooks-local" / "pre-push",
        repo_dir / ".github" / "repo-contract.json",
        repo_dir / "AGENTS.md",
    ]
    workflow_dir = repo_dir / ".github" / "workflows"
    with contextlib.suppress(OSError):
        paths.extend(sorted(workflow_dir.glob("*.yml")))
        paths.extend(sorted(workflow_dir.glob("*.yaml")))
    return list(dict.fromkeys(paths))


def _gate_fingerprint(repo_dir: Path, shared_ci_head: str) -> str:
    digest = hashlib.sha256()
    digest.update(shared_ci_head.encode("utf-8"))
    for path in _gate_file_paths(repo_dir):
        try:
            stat_result = path.stat()
        except OSError:
            digest.update(f"{path}:missing".encode("utf-8"))
            continue
        digest.update(
            f"{path}:{stat_result.st_mtime_ns}:{stat_result.st_size}:"
            f"{stat_result.st_mode & 0o7777}".encode("utf-8")
        )
        if path.is_file():
            try:
                with path.open("rb") as handle:
                    while chunk := handle.read(64 * 1024):
                        digest.update(chunk)
            except OSError:
                digest.update(b"unreadable")
    return digest.hexdigest()


def _cache_path(repo_dir: Path) -> Path:
    key = hashlib.sha256(str(repo_dir.resolve()).encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{key}.json"


def _load_cached_report(
    repo_dir: Path,
    *,
    dev_root: Path | None,
    shared_ci_head: str,
) -> dict[str, Any] | None:
    path = _cache_path(repo_dir)
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        created_at = float(cached.get("created_at", 0.0))
        if time.time() - created_at > CACHE_TTL_SECONDS:
            return None
        if cached.get("fingerprint") != _gate_fingerprint(repo_dir, shared_ci_head):
            return None
        report = cached.get("report")
        if not isinstance(report, dict):
            return None
        report["repo_path"] = _redact_path(repo_dir, dev_root=dev_root)
        return report
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _store_cached_report(repo_dir: Path, report: Mapping[str, Any], shared_ci_head: str) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "created_at": time.time(),
            "fingerprint": _gate_fingerprint(repo_dir, shared_ci_head),
            "report": dict(report),
        }
        tmp_path = CACHE_DIR / f".{_cache_path(repo_dir).name}.{os.getpid()}.tmp"
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, _cache_path(repo_dir))
    except OSError:
        pass


def _git_config_hooks_path(repo_dir: Path) -> str:
    return _local_git_config(repo_dir, "core.hooksPath")


def _resolve_shared_ci_head(dev_root: Path | None) -> str:
    if dev_root is None:
        return ""
    shared_ci_dir = dev_root / "shared-ci"
    if not _is_git_repo(shared_ci_dir):
        return ""
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(shared_ci_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            if re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _strip_shell_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def _extract_shared_ci_pin_info(repo_dir: Path) -> dict[str, Any]:
    contract_json = repo_dir / ".github" / "repo-contract.json"
    has_contract_json = contract_json.is_file()
    pinned_sha = ""
    pin_source = None

    if has_contract_json:
        with contextlib.suppress(OSError, json.JSONDecodeError):
            data = json.loads(_read_text(contract_json))
            if isinstance(data, Mapping) and isinstance(data.get("shared_ci"), str):
                pinned_sha = data["shared_ci"].strip()
                pin_source = ".github/repo-contract.json"

    shared_ci_file = repo_dir / ".shared-ci"
    if not pinned_sha and shared_ci_file.is_file():
        m = re.search(r"\b([0-9a-f]{40})\b", _read_text(shared_ci_file))
        if m:
            pinned_sha = m.group(1)
            pin_source = ".shared-ci"

    agents_md = repo_dir / "AGENTS.md"
    has_legacy_agents_pin = False
    if agents_md.is_file():
        m_ag = _SHARED_CI_PIN_RE.search(_read_text(agents_md))
        if m_ag:
            has_legacy_agents_pin = True
            if not pinned_sha:
                pinned_sha = m_ag.group(1)
                pin_source = "AGENTS.md"

    verify_script = repo_dir / "scripts" / "verify"
    if not pinned_sha and verify_script.is_file():
        v_txt = _read_text(verify_script)
        m_v = re.search(r"\bpin=['\"]?([0-9a-f]{40})['\"]?", v_txt) or _SHARED_CI_PIN_RE.search(v_txt)
        if m_v:
            pinned_sha = m_v.group(1)
            pin_source = "scripts/verify"

    wf_dir = repo_dir / ".github" / "workflows"
    if not pinned_sha and wf_dir.is_dir():
        for wf in sorted(wf_dir.glob("*.yml")):
            m_wf = _SHARED_CI_PIN_RE.search(_read_text(wf))
            if m_wf:
                pinned_sha = m_wf.group(1)
                pin_source = f".github/workflows/{wf.name}"
                break

    return {
        "pinned_sha": pinned_sha,
        "pin_source": pin_source,
        "has_repo_contract_json": has_contract_json,
        "has_legacy_agents_pin": has_legacy_agents_pin,
    }


def _delegated_hook_paths(repo_dir: Path, active_hook: Path, hook_code: str) -> list[Path]:
    """Resolve tracked pre-push wrappers without treating a plain path mention as delegation."""
    delegated: list[Path] = []
    invocation = re.compile(
        r"(?:\b(?:exec|source|bash|sh)\b[^\n]*|(?:exec\s+)?[\"']?\$(?:\{)?(?:delegate|hook|prepush))",
        re.IGNORECASE,
    )
    for candidate in (
        repo_dir / ".githooks" / "pre-push",
        repo_dir / "scripts" / "hooks" / "pre-push",
    ):
        if candidate == active_hook or not candidate.is_file():
            continue
        rel = candidate.relative_to(repo_dir).as_posix()
        aliases = (
            rel,
            f"$REPO_ROOT/{rel}",
            f"${{REPO_ROOT}}/{rel}",
            f"$(git rev-parse --show-toplevel)/{rel}",
            str(candidate),
        )
        if not any(alias in hook_code for alias in aliases):
            continue
        if invocation.search(hook_code):
            delegated.append(candidate)
    return delegated


def _effective_prepush_code(repo_dir: Path, active_hook: Path | None, prepush_code: str) -> str:
    if active_hook is None:
        return prepush_code
    effective = [prepush_code]
    visited = {active_hook.resolve()}
    pending = _delegated_hook_paths(repo_dir, active_hook, prepush_code)
    while pending:
        delegated = pending.pop(0)
        resolved = delegated.resolve()
        if resolved in visited:
            continue
        visited.add(resolved)
        delegated_code = _strip_shell_comments(_read_text(delegated))
        effective.append(delegated_code)
        pending.extend(_delegated_hook_paths(repo_dir, delegated, delegated_code))
    return "\n".join(effective)


def inspect_single_repo(
    repo_dir: Path,
    *,
    dev_root: Path | None = None,
    shared_ci_head: str = "",
) -> dict[str, Any]:
    """Audit a single repository for RG-001..RG-006 gate drift & 4-Angle speedup opportunities."""
    repo_name = repo_dir.name
    verify_path = repo_dir / "scripts" / "verify"
    verify_runner_py = repo_dir / "scripts" / "verify_runner.py"
    has_verify_file = verify_path.is_file()
    has_verify_exec = _is_executable(verify_path)
    verify_raw = _read_text(verify_path) if has_verify_file else ""
    verify_code = _strip_shell_comments(verify_raw)
    if verify_runner_py.is_file():
        verify_code_with_runner = verify_code + "\n" + _read_text(verify_runner_py)
    else:
        verify_code_with_runner = verify_code

    ci_yml = repo_dir / ".github" / "workflows" / "ci.yml"
    has_ci_yml = ci_yml.is_file()
    ci_raw = _read_text(ci_yml) if has_ci_yml else ""

    githooks_prepush = repo_dir / ".githooks" / "pre-push"
    scripts_hooks_prepush = repo_dir / "scripts" / "hooks" / "pre-push"
    tracked_prepush_candidates = [
        p for p in (githooks_prepush, scripts_hooks_prepush) if p.is_file()
    ]
    hooks_path_cfg = _git_config_hooks_path(repo_dir)
    active_prepush: Path | None = None
    if hooks_path_cfg:
        cfg_dir = Path(hooks_path_cfg) if Path(hooks_path_cfg).is_absolute() else (repo_dir / hooks_path_cfg)
        cand_prepush = cfg_dir / "pre-push"
        if cand_prepush.is_file():
            active_prepush = cand_prepush
    if active_prepush is None and tracked_prepush_candidates:
        active_prepush = tracked_prepush_candidates[0]

    prepush_raw = _read_text(active_prepush) if active_prepush is not None else ""
    prepush_code = _strip_shell_comments(prepush_raw)
    effective_prepush_code = _effective_prepush_code(repo_dir, active_prepush, prepush_code)

    has_product_or_gate_surface, scope_classification = _repo_scope(
        repo_dir,
        has_ci_yml=has_ci_yml,
        tracked_prepush_candidates=tracked_prepush_candidates,
        dev_root=dev_root,
    )

    findings: list[dict[str, Any]] = []

    def add_finding(rule_id: str, evidence: str, remediation: str) -> None:
        meta = RULE_METADATA[rule_id]
        findings.append(
            {
                "rule_id": rule_id,
                "category": meta["category"],
                "severity": meta["severity"],
                "speedup_angle": meta["speedup_angle"],
                "repo": repo_name,
                "title": meta["title"],
                "evidence": evidence,
                "remediation": remediation,
                "reference": REFERENCE_DOC,
            }
        )

    # RG-001: missing_verify_entrypoint
    if has_product_or_gate_surface and not has_verify_exec:
        detail = (
            "`scripts/verify` exists but is not executable (`chmod +x scripts/verify` required)"
            if has_verify_file
            else "Repo has CI/hooks/code surface but lacks `scripts/verify` entrypoint"
        )
        add_finding(
            "RG-001",
            detail,
            "Create executable `scripts/verify` supporting `[--changed|--all]` and wire `.githooks/pre-push` + CI to it.",
        )

    # RG-002: missing_incremental_verify
    has_incremental_verify = False
    if has_verify_file:
        has_incremental_verify = bool(_INCREMENTAL_VERIFY_RE.search(verify_code_with_runner))
        if not has_incremental_verify and not _is_self_provider_verify(repo_dir, verify_code_with_runner):
            add_finding(
                "RG-002",
                "`scripts/verify` does not reference `--changed`, `VERIFY_BASE`, `git diff --name-only`, or `detect_changed_files`",
                "Add incremental path-scoped selection (`git diff --name-only` / `context layers --stdin` or `detect_changed_files`) as default mode.",
            )

    # RG-003: serial_layer_or_suite_runner
    serial_verify_loop = bool(has_verify_file and _SERIAL_CONTEXT_LOOP_RE.search(verify_code))
    serial_hook_loop = bool(active_prepush is not None and _SERIAL_CONTEXT_LOOP_RE.search(effective_prepush_code))
    serial_unittest_calls = len(re.findall(r"(?m)^\s*(?:python3|python|\$python)\b[^\n]*\bunittest\b", verify_code))
    has_parallel_pool = bool(
        re.search(r"ThreadPoolExecutor|ProcessPoolExecutor|concurrent\.futures|xargs\s+-P", verify_code_with_runner)
    )
    if serial_verify_loop or serial_hook_loop or (serial_unittest_calls >= 3 and not has_parallel_pool):
        where = (
            "scripts/verify"
            if (serial_verify_loop or serial_unittest_calls >= 3)
            else _display_rel_path(active_prepush, repo_dir, dev_root=dev_root)
        )
        add_finding(
            "RG-003",
            f"`{where}` runs layers/suites in a serial loop instead of batch topological wave or parallel worker pool",
            "Pass all layers at once (`context run $layers --mode \"$mode\"`) or dispatch suites via `ThreadPoolExecutor`.",
        )

    # RG-004: prepush_forces_full_or_bypasses_verify
    if active_prepush is not None:
        prepush_label = _display_rel_path(active_prepush, repo_dir, dev_root=dev_root)
        forces_all = _prepush_forces_all(effective_prepush_code)
        calls_verify = bool(_PREPUSH_CALLS_VERIFY_RE.search(effective_prepush_code))
        if forces_all:
            add_finding(
                "RG-004",
                f"`{prepush_label}` unconditionally runs `scripts/verify --all` on every push",
                "Run `scripts/verify --all` only when `VERIFY_ALL=1` is set; default to incremental `exec \"$REPO_ROOT/scripts/verify\"`.",
            )
        elif has_verify_exec and not calls_verify:
            add_finding(
                "RG-004",
                f"`{prepush_label}` bypasses `scripts/verify` despite `scripts/verify` existing",
                "Delegate `pre-push` verification to `exec \"$REPO_ROOT/scripts/verify\"` so local and CI gates never drift.",
            )

    # RG-005: hook_path_or_ci_drift
    hook_drift_reasons: list[str] = []
    if tracked_prepush_candidates:
        expected_dirs = {_display_rel_path(p.parent, repo_dir, dev_root=dev_root) for p in tracked_prepush_candidates}
        norm_cfg = hooks_path_cfg.rstrip("/")
        if not norm_cfg:
            hook_drift_reasons.append(
                f"`core.hooksPath` is unset while `{_display_rel_path(tracked_prepush_candidates[0], repo_dir, dev_root=dev_root)}` exists"
            )
        else:
            cfg_dir = Path(norm_cfg) if Path(norm_cfg).is_absolute() else (repo_dir / norm_cfg)
            cfg_prepush = cfg_dir / "pre-push"
            if not _is_executable(cfg_prepush):
                hook_drift_reasons.append(
                    f"`core.hooksPath={_redact_path(norm_cfg, dev_root=dev_root)}` has no executable `pre-push` while `{sorted(expected_dirs)[0]}/pre-push` exists"
                )
    if has_ci_yml and has_verify_exec:
        ci_calls_verify_or_shared = bool(
            re.search(r"scripts/verify\b|shared-ci/\.github/workflows/quality\.yml|verify_runner\.py", ci_raw)
        )
        if not ci_calls_verify_or_shared:
            hook_drift_reasons.append("`.github/workflows/ci.yml` does not invoke `scripts/verify` or `shared-ci/quality.yml`")
    if hook_drift_reasons:
        add_finding(
            "RG-005",
            "; ".join(hook_drift_reasons),
            "Set `git config core.hooksPath .githooks` (or `scripts/hooks`) and ensure `.github/workflows/ci.yml` invokes `scripts/verify` / `shared-ci/quality.yml`.",
        )

    # RG-006: shared_ci_pin_drift
    pin_info = _extract_shared_ci_pin_info(repo_dir)
    pinned_sha = pin_info["pinned_sha"]
    pin_drift_reasons: list[str] = []
    if pinned_sha and repo_name != "shared-ci":
        if shared_ci_head and not shared_ci_head.startswith(pinned_sha) and not pinned_sha.startswith(shared_ci_head):
            pin_drift_reasons.append(
                f"pinned `shared-ci@{pinned_sha[:12]}` ({pin_info['pin_source']}) lags `shared-ci` HEAD `{shared_ci_head[:12]}`"
            )
        if pin_info["has_legacy_agents_pin"] and not pin_info["has_repo_contract_json"]:
            pin_drift_reasons.append(
                "uses legacy inline `AGENTS.md` `shared-ci` pin without `.github/repo-contract.json`"
            )
    if pin_drift_reasons:
        add_finding(
            "RG-006",
            "; ".join(pin_drift_reasons),
            "Record `shared_ci` SHA in `.github/repo-contract.json` and align workflow callers to current `shared-ci` HEAD.",
        )

    deducted = sum(RULE_PENALTIES.get(f["rule_id"], 10) for f in findings)
    health_score = max(0, 100 - deducted)
    triggered_rules = [f["rule_id"] for f in findings]

    has_watermark = bool(
        re.search(r"watermark|content[_-]hash|sha256|cache", verify_code_with_runner, re.IGNORECASE)
        or pin_info["has_repo_contract_json"]
    )
    speedup_recommendations = {
        "angle_a_path_scoped": (
            "configured"
            if (has_incremental_verify and "RG-002" not in triggered_rules and "RG-004" not in triggered_rules)
            else "Scope default `scripts/verify` and `pre-push` to `git diff --name-only` changed layers/skills; reserve `--all` for `VERIFY_ALL=1` or shared root edits."
        ),
        "angle_b_watermark_cache": (
            "configured"
            if (has_watermark and "RG-006" not in triggered_rules)
            else "Pin deterministic `.github/repo-contract.json` SHA and cache unchanged layer/artifact hashes."
        ),
        "angle_c_parallel_dag": (
            "configured"
            if (has_parallel_pool or (has_verify_file and "RG-003" not in triggered_rules))
            else "Replace serial `for layer in $layers; do context run \"$layer\"` loops with single-call `context run $layers` or `ThreadPoolExecutor`."
        ),
        "angle_d_tiered_fast_fail": (
            "configured"
            if (has_verify_exec and "RG-001" not in triggered_rules and "RG-005" not in triggered_rules)
            else "Enforce Tier-0 syntax/contract check (<2s) before Tier-1 unit tests in `scripts/verify`, wired identically in `core.hooksPath` and CI."
        ),
    }

    return {
        "repo": repo_name,
        "repo_path": _redact_path(repo_dir, dev_root=dev_root),
        "scope_classification": scope_classification,
        "gate_health_score": health_score,
        "status": "healthy" if not findings else ("degraded" if health_score >= 60 else "critical"),
        "has_verify_entrypoint": has_verify_exec,
        "has_incremental_verify": has_incremental_verify,
        "has_parallel_runner": has_parallel_pool or (has_verify_file and "RG-003" not in triggered_rules),
        "hooks_path": hooks_path_cfg or None,
        "shared_ci_pin": pinned_sha[:12] if pinned_sha else None,
        "has_repo_contract_json": pin_info["has_repo_contract_json"],
        "triggered_rules": triggered_rules,
        "findings_count": len(findings),
        "findings": findings,
        "speedup_recommendations": speedup_recommendations,
    }


def _synthesize_actionable_proposals(
    repo_reports: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_rule: dict[str, list[Mapping[str, Any]]] = {}
    for rep in repo_reports:
        for f in rep.get("findings") or []:
            if isinstance(f, Mapping):
                by_rule.setdefault(str(f["rule_id"]), []).append(f)

    proposals: list[dict[str, Any]] = []
    for rule_id in sorted(by_rule.keys()):
        items = by_rule[rule_id]
        meta = RULE_METADATA[rule_id]
        affected_repos = sorted({str(x.get("repo") or "") for x in items if x.get("repo")})
        sample_ev = str(items[0].get("evidence") or "")
        sample_rem = str(items[0].get("remediation") or "")
        proposals.append(
            {
                "id": f"skill-retro-repo-kit-{rule_id.lower()}",
                "ref": f"retro://skill-retro/repo-kit/{rule_id.lower()}",
                "metric_id": f"repo-gate-{rule_id.lower()}",
                "rule_id": rule_id,
                "layer": "L2",
                "category": meta["category"],
                "skill": "repo-kit",
                "priority": meta["severity"],
                "speedup_angle": meta["speedup_angle"],
                "affected_repos": affected_repos,
                "affected_repos_count": len(affected_repos),
                "title": f"[Repo Gate {rule_id}] {meta['title']} ({len(affected_repos)} repo(s): {', '.join(affected_repos[:4])})",
                "detail": (
                    f"rule={rule_id} | category={meta['category']} | skill=repo-kit | "
                    f"repos={','.join(affected_repos)} | angle={meta['speedup_angle']} | sample={sample_ev}"
                ),
                "action": sample_rem,
                "plain_reason": (
                    f"跨 {len(affected_repos)} 个仓库（{', '.join(affected_repos[:3])}）检测到 `{rule_id}` ({meta['category']})，"
                    f"可通过 `{meta['speedup_angle']}` 与 `repo-kit` 模板统一收敛"
                ),
            }
        )
    return proposals


def _json_size(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def _compact_repo_report(report: Mapping[str, Any], *, minimal: bool = False) -> dict[str, Any]:
    keep = (
        "repo", "repo_path", "gate_health_score", "status", "has_verify_entrypoint",
        "has_incremental_verify", "has_parallel_runner", "hooks_path", "shared_ci_pin",
        "has_repo_contract_json", "triggered_rules", "findings_count",
    )
    compact: dict[str, Any] = {k: report.get(k) for k in keep if k in report}
    findings = []
    for finding in report.get("findings") or []:
        if not isinstance(finding, Mapping):
            continue
        item = {"rule_id": finding.get("rule_id"), "severity": finding.get("severity")}
        if not minimal:
            item["category"] = finding.get("category")
            item["evidence"] = str(finding.get("evidence") or "")[:180]
        findings.append(item)
    compact["findings"] = findings
    return compact


def _json_str_cap(value: Any, max_json_bytes: int, fallback: str = "") -> str:
    text = str(value or "") or fallback
    budget = max(16, max_json_bytes)
    lo, hi = 0, len(text)
    if len(json.dumps(text, ensure_ascii=False).encode("utf-8")) <= budget:
        return text
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(json.dumps(text[:mid], ensure_ascii=False).encode("utf-8")) <= budget:
            lo = mid
        else:
            hi = mid - 1
    out = text[:lo]
    if not out and fallback:
        return fallback[: max(1, budget // 6)]
    return out


def _compact_proposal(
    proposal: Mapping[str, Any],
    *,
    minimal: bool = False,
    text_cap: int | None = None,
    text_byte_cap: int | None = None,
    repo_limit: int | None = None,
    repo_name_cap: int = 60,
) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, bcap in (("id", 96), ("ref", 128), ("metric_id", 96), ("rule_id", 32), ("category", 64), ("priority", 16), ("speedup_angle", 48)):
        if key in proposal:
            val = proposal.get(key)
            compact[key] = _json_str_cap(val, bcap) if val is not None else None
    if "affected_repos_count" in proposal:
        compact["affected_repos_count"] = proposal.get("affected_repos_count")
    compact["skill"] = _json_str_cap(proposal.get("skill") or "repo-kit", 48, "repo-kit")
    compact["layer"] = _json_str_cap(proposal.get("layer") or "L2", 16, "L2")
    eff_repo_limit = (4 if minimal else 8) if repo_limit is None else max(0, repo_limit)
    compact["affected_repos"] = [
        _json_str_cap(r, max(24, repo_name_cap)) for r in (proposal.get("affected_repos") or [])[:eff_repo_limit]
    ]
    cap = (120 if minimal else 140) if text_cap is None else max(24, text_cap)
    b_limit = text_byte_cap if text_byte_cap is not None else (260 if minimal else 320)
    for field in ("title", "plain_reason", "action"):
        fallback = f"{compact.get('rule_id') or 'RG'} {field}"
        trimmed = (str(proposal.get(field) or "") or fallback)[:cap]
        compact[field] = _json_str_cap(trimmed, b_limit, fallback)
    return compact


def _slim_repo_entry(repo: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "repo": _json_str_cap(repo.get("repo"), 80),
        "gate_health_score": repo.get("gate_health_score"),
        "status": repo.get("status"),
        "triggered_rules": repo.get("triggered_rules", []),
        "findings_count": repo.get("findings_count", 0),
    }


def _compact_scan_errors(errors: Sequence[Mapping[str, Any]], *, limit: int, err_cap: int = 120) -> list[dict[str, str]]:
    return [
        {"repo": _json_str_cap(e.get("repo"), 60), "error": _json_str_cap(e.get("error"), err_cap)}
        for e in list(errors)[:limit]
        if isinstance(e, Mapping)
    ]


def _maybe_compact_report(
    payload: dict[str, Any],
    *,
    force: bool = False,
    full: bool = False,
) -> dict[str, Any]:
    if full or (not force and _json_size(payload) <= MAX_JSON_BYTES):
        return payload

    raw_repos = list(payload.get("repos") or [])
    raw_errors = list(payload.get("scan_errors") or [])
    raw_healthy = [
        _json_str_cap(repo.get("repo"), 80)
        for repo in raw_repos
        if repo.get("findings_count") == 0 and repo.get("status") != "scan_error"
    ]
    total_repos = int(payload.get("repos_scanned") or len(raw_repos))
    total_errors = int(payload.get("scan_errors_count") or len(raw_errors))
    total_bottlenecks = int(payload.get("bottleneck_repos_count") or len(payload.get("bottleneck_repos") or []))

    compacted = dict(payload)
    compacted["repos"] = [_compact_repo_report(repo) for repo in raw_repos]
    compacted["actionable_proposals"] = [
        _compact_proposal(proposal) for proposal in payload.get("actionable_proposals") or []
    ]
    compacted["scan_errors"] = _compact_scan_errors(raw_errors, limit=20, err_cap=160)
    if total_errors > len(compacted["scan_errors"]):
        compacted["scan_errors_truncated"] = total_errors - len(compacted["scan_errors"])
    compacted["healthy_repo_names"] = list(raw_healthy)
    compacted["summary_compacted"] = True
    if "bottleneck_repos" in payload:
        compacted["bottleneck_repos"] = [_slim_repo_entry(r) for r in payload.get("bottleneck_repos") or []]

    if _json_size(compacted) > COMPACT_JSON_BYTES:
        compacted["repos"] = [_compact_repo_report(repo, minimal=True) for repo in raw_repos]
        compacted["actionable_proposals"] = [
            _compact_proposal(proposal, minimal=True)
            for proposal in payload.get("actionable_proposals") or []
        ]
        compacted["scan_errors"] = _compact_scan_errors(raw_errors, limit=10, err_cap=120)
        if total_errors > len(compacted["scan_errors"]):
            compacted["scan_errors_truncated"] = total_errors - len(compacted["scan_errors"])
    if _json_size(compacted) > COMPACT_JSON_BYTES:
        compacted["repos"] = [_slim_repo_entry(r) for r in raw_repos]
    if _json_size(compacted) > COMPACT_JSON_BYTES:
        drifted = [r for r in compacted["repos"] if r.get("findings_count", 0) > 0 or r.get("status") == "scan_error"]
        for r_lim, e_lim, h_lim, b_lim in ((25, 8, 20, 12), (15, 6, 12, 8), (8, 4, 8, 4), (4, 2, 4, 2), (0, 0, 0, 0)):
            compacted["repos"] = drifted[:r_lim]
            compacted["repos_truncated"] = max(0, total_repos - len(compacted["repos"]))
            compacted["scan_errors"] = _compact_scan_errors(raw_errors, limit=e_lim, err_cap=90)
            compacted["scan_errors_truncated"] = max(0, total_errors - len(compacted["scan_errors"]))
            compacted["healthy_repo_names"] = raw_healthy[:h_lim]
            compacted["healthy_repo_names_truncated"] = max(0, len(raw_healthy) - len(compacted["healthy_repo_names"]))
            if "bottleneck_repos" in compacted:
                compacted["bottleneck_repos"] = compacted["bottleneck_repos"][:b_lim]
                compacted["bottleneck_repos_truncated"] = max(0, total_bottlenecks - len(compacted["bottleneck_repos"]))
            if _json_size(compacted) <= COMPACT_JSON_BYTES:
                break
    if _json_size(compacted) > COMPACT_JSON_BYTES:
        raw_props = list(payload.get("actionable_proposals") or [])
        compacted["dev_root"] = _json_str_cap(compacted.get("dev_root"), 96)
        compacted["repos"], compacted["repos_truncated"] = [], total_repos
        compacted["scan_errors"], compacted["scan_errors_truncated"] = [], total_errors
        compacted["healthy_repo_names"], compacted["healthy_repo_names_truncated"] = [], len(raw_healthy)
        if "bottleneck_repos" in compacted:
            compacted["bottleneck_repos"], compacted["bottleneck_repos_truncated"] = [], total_bottlenecks
        if _json_size(compacted) > COMPACT_JSON_BYTES:
            compacted.pop("flow_map", None)
        if _json_size(compacted) > COMPACT_JSON_BYTES:
            for t_cap, b_cap, r_lim, rn_cap in ((96, 180, 2, 48), (64, 120, 1, 32), (40, 80, 0, 24), (24, 48, 0, 24)):
                compacted["actionable_proposals"] = [
                    _compact_proposal(p, minimal=True, text_cap=t_cap, text_byte_cap=b_cap, repo_limit=r_lim, repo_name_cap=rn_cap)
                    for p in raw_props[:6]
                ]
                if len(raw_props) > len(compacted["actionable_proposals"]):
                    compacted["actionable_proposals_truncated"] = len(raw_props) - len(compacted["actionable_proposals"])
                if _json_size(compacted) <= COMPACT_JSON_BYTES:
                    break
        core_keys = {
            "ok", "schema", "skill", "subcommand", "repos_scanned", "healthy_repos_count", "drifted_repos_count",
            "scan_errors_count", "average_gate_health_score", "total_findings", "rule_counts", "repos",
            "repos_truncated", "scan_errors", "scan_errors_truncated", "healthy_repo_names",
            "healthy_repo_names_truncated", "bottleneck_repos", "bottleneck_repos_count", "bottleneck_repos_truncated",
            "actionable_proposals", "actionable_proposals_truncated", "summary_compacted", "reference",
        }
        while _json_size(compacted) > COMPACT_JSON_BYTES:
            extra_keys = [k for k in compacted if k not in core_keys]
            if extra_keys:
                compacted.pop(extra_keys[-1], None)
            elif len(compacted["actionable_proposals"]) > 1:
                compacted["actionable_proposals"] = compacted["actionable_proposals"][:-1]
                compacted["actionable_proposals_truncated"] = max(0, len(raw_props) - len(compacted["actionable_proposals"]))
            else:
                break
    return compacted


def scan_repositories(
    *,
    repo: Path | None = None,
    dev_root: Path | None = None,
    repos: str | Sequence[str] | None = None,
    flow_map: bool = False,
    summary: bool = False,
    compact: bool = False,
    full: bool = False,
    no_cache: bool = False,
    include_local_only: bool = True,
) -> dict[str, Any]:
    """Scan RG-001..RG-006; embedded callers retain local-only discovery unless opted out."""
    target_repos, eff_dev_root = _discover_target_repos(
        repo=repo, dev_root=dev_root, repos_csv=repos, include_local_only=include_local_only
    )
    shared_ci_head = _resolve_shared_ci_head(eff_dev_root)
    reports: list[dict[str, Any]] = []
    scan_errors: list[dict[str, str]] = []
    for r in target_repos:
        try:
            cached_report = None if no_cache else _load_cached_report(
                r, dev_root=eff_dev_root, shared_ci_head=shared_ci_head
            )
            if cached_report is not None:
                reports.append(cached_report)
                continue
            report = inspect_single_repo(r, dev_root=eff_dev_root, shared_ci_head=shared_ci_head)
            reports.append(report)
            if not no_cache:
                _store_cached_report(r, report, shared_ci_head)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {_redact_path(str(exc), dev_root=eff_dev_root)}"
            scan_errors.append({"repo": r.name, "error": err_msg})
            reports.append(
                {
                    "repo": r.name,
                    "repo_path": _redact_path(r, dev_root=eff_dev_root),
                    "gate_health_score": 100,
                    "status": "scan_error",
                    "scan_error": err_msg,
                    "has_verify_entrypoint": False,
                    "has_incremental_verify": False,
                    "has_parallel_runner": False,
                    "hooks_path": None,
                    "shared_ci_pin": None,
                    "has_repo_contract_json": False,
                    "triggered_rules": [],
                    "findings_count": 0,
                    "findings": [],
                    "speedup_recommendations": dict.fromkeys(
                        (
                            "angle_a_path_scoped",
                            "angle_b_watermark_cache",
                            "angle_c_parallel_dag",
                            "angle_d_tiered_fast_fail",
                        ),
                        "configured",
                    ),
                }
            )
    all_findings = [f for r in reports for f in r["findings"]]
    rule_counts: dict[str, int] = {rid: 0 for rid in RULE_METADATA}
    for f in all_findings:
        rule_counts[f["rule_id"]] = rule_counts.get(f["rule_id"], 0) + 1

    avg_score = round(sum(r["gate_health_score"] for r in reports) / max(1, len(reports)), 1) if reports else 100.0
    actionable_proposals = _synthesize_actionable_proposals(reports)

    payload: dict[str, Any] = {
        "ok": True,
        "schema": "repo-gate-audit/v1",
        "skill": "repo-kit",
        "dev_root": _redact_path(eff_dev_root, dev_root=eff_dev_root),
        "canonical_shared_kits": dict(CANONICAL_SHARED_KITS),
        "shared_ci_head": shared_ci_head[:12] if shared_ci_head else None,
        "repos_scanned": len(reports),
        "healthy_repos_count": sum(1 for r in reports if r["findings_count"] == 0 and r.get("status") != "scan_error"),
        "drifted_repos_count": sum(1 for r in reports if r["findings_count"] > 0),
        "scan_errors_count": len(scan_errors),
        "scan_errors": scan_errors,
        "average_gate_health_score": avg_score,
        "total_findings": len(all_findings),
        "rule_counts": rule_counts,
        "speedup_4_angles": {
            "angle_a_path_scoped": sum(1 for f in all_findings if f["speedup_angle"] == "angle_a_path_scoped"),
            "angle_b_watermark_cache": sum(1 for f in all_findings if f["speedup_angle"] == "angle_b_watermark_cache"),
            "angle_c_parallel_dag": sum(1 for f in all_findings if f["speedup_angle"] == "angle_c_parallel_dag"),
            "angle_d_tiered_fast_fail": sum(1 for f in all_findings if f["speedup_angle"] == "angle_d_tiered_fast_fail"),
        },
        "repos": reports,
        "actionable_proposals": actionable_proposals,
        "reference": REFERENCE_DOC,
    }
    if flow_map:
        payload["flow_map"] = {
            "stages": [
                "1. repo_gate_auditor.py scan/bottlenecks -> detect RG-001..RG-006 + 4-Angle speedup recommendations",
                "2. skill_retro.py probe/triage/diagnose --skill repo-kit -> ingest cross_repo_gate_health & actionable_proposals",
                "3. M1-TL -> Writer -> Reviewer -> apply repo-kit templates (.githooks/pre-push, scripts/verify, .github/repo-contract.json)",
            ]
        }
    return _maybe_compact_report(payload, force=summary or compact, full=full)


scan_repos = scan_repositories


def build_bottlenecks_report(**kwargs: Any) -> dict[str, Any]:
    force = bool(kwargs.pop("summary", False) or kwargs.pop("compact", False))
    full = bool(kwargs.pop("full", False))
    base = scan_repositories(**kwargs, full=True)
    bottleneck_repos = [
        r for r in base["repos"] if any(rid in r["triggered_rules"] for rid in ("RG-002", "RG-003", "RG-004"))
    ]
    report = {
        **base,
        "subcommand": "bottlenecks",
        "bottleneck_repos_count": len(bottleneck_repos),
        "bottleneck_repos": bottleneck_repos,
    }
    return _maybe_compact_report(report, force=force, full=full)


def build_loop_check_report(**kwargs: Any) -> dict[str, Any]:
    force = bool(kwargs.pop("summary", False) or kwargs.pop("compact", False))
    full = bool(kwargs.pop("full", False))
    kwargs.setdefault("flow_map", True)
    base = scan_repositories(**kwargs, full=True)
    report = {
        **base,
        "subcommand": "loop-check",
        "self_driven_loop_ready": True,
        "target_skill": "repo-kit",
        "next_stage_commands": [
            "python3 skills/skill-retro/scripts/skill_retro.py probe --skill repo-kit --fast --json",
            "python3 skills/skill-retro/scripts/skill_retro.py diagnose --skill repo-kit --mode full --json",
        ],
    }
    return _maybe_compact_report(report, force=force, full=full)


def _render_path_error(*, subcommand: str, exc: BaseException) -> int:
    message = _redact_path(str(exc))
    report = {
        "ok": False,
        "schema": "repo-kit-cli-error/v1",
        "skill": "repo-kit",
        "subcommand": subcommand,
        "error": message,
        "reference": REFERENCE_DOC,
    }
    sys.stderr.write(
        f"[repo-kit] {subcommand} error: {message}\n"
        f"  Fix: pass an existing directory via --repo/--dev-root or --repos.\n"
        f"  Reference: {REFERENCE_DOC}\n"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo", "--repo-dir", "--worktree", "--target-dir",
        dest="repo", type=Path, default=None, help="Single target repository or worktree directory to audit.",
    )
    parser.add_argument(
        "--dev-root", "--root", "--dir",
        dest="dev_root", type=Path, default=None, help="Development root containing multiple repositories (default ~/Development).",
    )
    parser.add_argument(
        "--cwd", dest="cwd", type=Path, default=None,
        help="Single target repository alias (also retained for worktree-facts/pr-facts parity).",
    )
    parser.add_argument("--include-local-only", action="store_true", help="Include no-origin repositories during root discovery.")
    parser.add_argument("--repos", dest="repos", default=None, help="Comma-separated repository names under --dev-root to scan.")
    parser.add_argument("--flow-map", dest="flow_map", action="store_true", default=False, help="Include repo-kit -> skill-retro flow map.")
    parser.add_argument("--strict", action="store_true", default=False, help="Exit 1 when any RG-001..RG-006 finding is detected.")
    parser.add_argument("--json", action="store_true", default=True, help="Output structured JSON report (default True).")
    parser.add_argument("--summary", "--compact", dest="compact", action="store_true", help="Force report compaction.")
    parser.add_argument("--full", action="store_true", help="Always emit the full, uncompacted report.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass the 60-second file-stat/SHA watermark cache.")


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    valid_subcommands = {"scan", "check", "audit", "bottlenecks", "loop-check", "shared-dedup", "sync-all", "worktree-facts", "worktrees", "pr-facts", "pr-status"}

    if not args_list or args_list[0] in {"-h", "--help"}:
        top = _SelfDisclosingRepoKitParser(
            prog="repo_gate_auditor.py",
            description="Deterministic Cross-Repo Gate, Slow Script & Hook Drift Detector (RG-001..RG-006).",
        )
        top.add_argument(
            "command",
            nargs="?",
            choices=sorted(valid_subcommands),
            help="Subcommand: scan | check | audit | bottlenecks | loop-check | shared-dedup | sync-all | worktree-facts (alias worktrees) | pr-facts (alias pr-status).",
        )
        _add_common_args(top)
        top.parse_args(args_list)
        out = scan_repositories(include_local_only=False)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    first = args_list[0]
    if first.startswith("-"):
        subcmd = "scan"
        rest = args_list
    elif first in valid_subcommands:
        subcmd = first
        rest = args_list[1:]
    else:
        sys.stderr.write(
            f"[repo-kit] Unknown subcommand: {first!r} (choose from: scan, check, audit, bottlenecks, loop-check, shared-dedup, sync-all, worktree-facts, pr-facts)\n"
            "  Fix: run `python3 skills/repo-kit/scripts/repo_gate_auditor.py {scan,check,audit,bottlenecks,loop-check,shared-dedup,sync-all,worktree-facts,pr-facts} [--repo <dir> | --dev-root <dir>] --json`\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
        raise SystemExit(2)

    if subcmd == "sync-all":
        sync_parser = _SelfDisclosingRepoKitParser(prog="repo_gate_auditor.py sync-all")
        sync_parser.add_argument("--dev-root", "--root", "--dir", dest="dev_root", type=Path, default=DEFAULT_DEV_ROOT)
        sync_parser.add_argument("--shared-ci-dir", type=Path, default=Path("~/Development/shared-ci").expanduser())
        sync_parser.add_argument("--repos")
        sync_parser.add_argument("--include-local-only", action="store_true")
        sync_parser.add_argument("--apply", action="store_true")
        sync_parser.add_argument("--json", action="store_true")
        sync_parser.add_argument("--summary", "--compact", dest="compact", action="store_true")
        sync_parser.add_argument("--full", action="store_true")
        sync_parser.add_argument("--no-cache", action="store_true")
        return run_sync_cli(sync_parser.parse_args(rest), redact=_redact_path)

    if subcmd in {"pr-facts", "pr-status"}:
        pr_parser = _SelfDisclosingRepoKitParser(prog=f"repo_gate_auditor.py {subcmd}")
        pr_parser.add_argument("pr_number", nargs="?", help="Positive PR number (alternative to --pr or --url).")
        pr_parser.add_argument("--pr", dest="pr", help="Positive PR number.")
        pr_parser.add_argument("--url", help="GitHub pull request URL.")
        pr_parser.add_argument("--repo", "--repo-dir", "--worktree", "--target-dir", "--cwd", dest="repo", help="owner/repo or a local git directory; inferred when omitted.")
        pr_parser.add_argument("--strict", action="store_true", help="Exit 1 when the PR has failing checks.")
        pr_parser.add_argument("--json", action="store_true", default=True)
        pr_parser.add_argument("--summary", "--compact", dest="compact", action="store_true")
        pr_parser.add_argument("--full", action="store_true")
        pr_parser.add_argument("--no-cache", action="store_true")
        ns = pr_parser.parse_args(rest)
        if ns.pr is not None and ns.pr_number is not None:
            pr_parser.error("provide PR number once, via --pr or positional argument")
        selector = ns.pr if ns.pr is not None else ns.pr_number
        report, exit_code, stderr_message = build_pr_facts_report(
            pr=selector,
            url=ns.url,
            repo=ns.repo,
            strict=ns.strict,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if stderr_message:
            sys.stderr.write(f"[repo-kit] {stderr_message}\n  Reference: {PR_FACTS_REFERENCE}\n")
        return exit_code

    if subcmd == "shared-dedup":
        return run_shared_dedup_cli(rest, redact=_redact_path)

    sub_parser = _SelfDisclosingRepoKitParser(prog=f"repo_gate_auditor.py {subcmd}")
    _add_common_args(sub_parser)
    ns = sub_parser.parse_args(rest)
    common_kw = {
        "repo": ns.repo or ns.cwd,
        "dev_root": ns.dev_root,
        "repos": ns.repos,
        "compact": ns.compact,
        "full": ns.full,
        "no_cache": ns.no_cache,
        "include_local_only": ns.include_local_only,
    }
    if subcmd in {"worktree-facts", "worktrees"}:
        try:
            report = collect_worktree_facts(ns.repo or ns.cwd or Path.cwd(), summary=ns.compact and not ns.full)
        except ValueError as exc:
            report = build_worktree_error_report(exc)
            sys.stderr.write(
                f"[repo-kit] worktree-facts error: {report['error']}\n"
                f"  Reference: {REFERENCE_DOC}\n"
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if ns.strict and report["prunable_count"]:
            sys.stderr.write(f"[repo-kit] {report['prunable_count']} prunable worktree(s) detected.\n  Reference: {REFERENCE_DOC}\n")
            return 1
        return 0
    try:
        if subcmd == "bottlenecks":
            report = build_bottlenecks_report(**common_kw, flow_map=ns.flow_map)
        elif subcmd == "loop-check":
            report = build_loop_check_report(**common_kw, flow_map=True if not ns.flow_map else ns.flow_map)
        else:
            report = scan_repositories(**common_kw, flow_map=ns.flow_map)
    except (OSError, ValueError) as exc:
        return _render_path_error(subcommand=subcmd, exc=exc)

    if report["total_findings"] > 0 and ns.strict:
        sys.stderr.write(
            f"[repo-kit] {report['total_findings']} cross-repo gate finding(s) detected across {report['drifted_repos_count']} repo(s).\n"
            "  Fix: apply `repo-kit` incremental verify, batch layer runner, or `core.hooksPath` remediation.\n"
            f"  Reference: {REFERENCE_DOC}\n"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if (ns.strict and report["total_findings"] > 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
