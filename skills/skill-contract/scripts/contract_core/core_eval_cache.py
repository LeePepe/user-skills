"""Deterministic Per-Skill Concurrency & Content-Addressed SHA256 Eval Cache (`Wave 31`)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping

from .core_common import ROOT, VALVE_REFERENCE_BASE

DEFAULT_EVAL_CACHE_FILE = Path.home() / ".local" / "state" / "skill-contract" / "eval-cache.json"
EVAL_CACHE_ENV_VAR = "SKILL_CONTRACT_EVAL_CACHE_PATH"
EVAL_CACHE_SCHEMA = "skill-contract-eval-cache/v1"

# Longest-Processing-Time (LPT) priority weights so multi-second skills start first on the worker pool.
_HEAVY_SKILL_PRIORITY: dict[str, int] = {
    "my-designer": 1000,
    "code-review": 920,
    "team-lead": 880,
    "skill-retro": 820,
    "apple-qa-explorer": 780,
    "xcode-cli": 740,
    "personal-m2-assistant": 700,
    "skill-contract": 660,
    "howto": 620,
    "agent-retro": 580,
    "retro-loop": 540,
}

# Process-local case-level fast path. A cache entry is valid only for the full
# regular-file stat identity captured in one os.stat call. A post-read stat
# must match before bytes are admitted, closing the read/atomic-replace race.
_EVAL_CASE_HASH_CACHE: dict[tuple[int, int, int, int, int], tuple[str, bytes]] = {}


def eval_case_file_fingerprint(path: Path) -> tuple[int, int, int, int, int] | None:
    """Return full stat identity for a regular file, using exactly one os.stat call."""
    try:
        stat_result = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(stat_result.st_mode):
        return None
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
        stat_result.st_size,
    )


def _eval_case_file_bytes_fast_path(path: Path) -> bytes:
    fingerprint = eval_case_file_fingerprint(path)
    cached = _EVAL_CASE_HASH_CACHE.get(fingerprint) if fingerprint is not None else None
    if cached is not None:
        return cached[1]
    raw = path.read_bytes()
    post_stat = eval_case_file_fingerprint(path)
    if fingerprint is not None and post_stat == fingerprint:
        digest = hashlib.sha256(raw).hexdigest()
        _EVAL_CASE_HASH_CACHE[fingerprint] = (digest, raw)
    return raw


def hash_eval_case_file_sha256(path: Path) -> str:
    """Hash an eval case file, reusing only an exact full stat-identity hit."""
    fingerprint = eval_case_file_fingerprint(path)
    cached = _EVAL_CASE_HASH_CACHE.get(fingerprint) if fingerprint is not None else None
    if cached is not None:
        return cached[0]
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    post_stat = eval_case_file_fingerprint(path)
    if fingerprint is not None and post_stat == fingerprint:
        _EVAL_CASE_HASH_CACHE[fingerprint] = (digest, raw)
    return digest


_BATCH_WORKER_SCRIPT = """
import contextlib, io, json, os, runpy, shlex, subprocess, sys, tempfile
from pathlib import Path

payload = json.loads(sys.stdin.read())
repo_root = Path(payload["repo_root"]).resolve()
scratch_dir = Path(payload["scratch_dir"]).resolve()
os.chdir(repo_root)
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

_orig_mkdtemp = tempfile.mkdtemp
_orig_TemporaryDirectory = tempfile.TemporaryDirectory

def _redirect_cwd_dir(d):
    if isinstance(d, (str, os.PathLike)):
        rp = Path(d).resolve()
        if rp == repo_root or rp.is_relative_to(repo_root):
            return str(scratch_dir)
    return d

def _safe_mkdtemp(suffix=None, prefix=None, dir=None):
    return _orig_mkdtemp(suffix=suffix, prefix=prefix, dir=_redirect_cwd_dir(dir))

class _SafeTemporaryDirectory(_orig_TemporaryDirectory):
    def __init__(self, suffix=None, prefix=None, dir=None, **kwargs):
        super().__init__(suffix=suffix, prefix=prefix, dir=_redirect_cwd_dir(dir), **kwargs)

tempfile.mkdtemp = _safe_mkdtemp
tempfile.TemporaryDirectory = _SafeTemporaryDirectory

_BASE_MODULES = sys.modules.copy()

def _restore_modules():
    for name in list(sys.modules):
        if name not in _BASE_MODULES:
            sys.modules.pop(name, None)
    for name, mod in _BASE_MODULES.items():
        if sys.modules.get(name) is not mod:
            sys.modules[name] = mod

results = []

def _try_inprocess_unittest(argv):
    args = argv[3:]
    if not args:
        return None
    out_buf, err_buf = io.StringIO(), io.StringIO()
    old_cwd = os.getcwd()
    old_env = os.environ.copy()
    old_path = sys.path[:]
    try:
        import unittest
        loader = unittest.TestLoader()
        if args[0] == "discover":
            start_dir, pattern, k_pats = ".", "test*.py", []
            i = 1
            while i < len(args):
                if args[i] in {"-s", "--start-directory"} and i + 1 < len(args):
                    start_dir = args[i + 1]; i += 2
                elif args[i] in {"-p", "--pattern"} and i + 1 < len(args):
                    pattern = args[i + 1]; i += 2
                elif args[i] == "-k" and i + 1 < len(args):
                    k_pats.append(args[i + 1]); i += 2
                elif args[i] in {"-v", "-q", "-f", "-b"}:
                    i += 1
                else:
                    return None
            if k_pats:
                loader.testNamePatterns = [f"*{p}*" if "*" not in p else p for p in k_pats]
            suite = loader.discover(start_dir=start_dir, pattern=pattern, top_level_dir=str(repo_root))
        else:
            targets = []
            for tok in args:
                if tok.startswith("-"):
                    if tok in {"-v", "-q"}:
                        continue
                    return None
                if tok.endswith(".py") and "/" in tok:
                    tok = tok[:-3].replace("/", ".")
                targets.append(tok)
            if not targets:
                return None
            suite = loader.loadTestsFromNames(targets)
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            runner = unittest.TextTestRunner(stream=err_buf, verbosity=1)
            res = runner.run(suite)
        rc = 0 if res.wasSuccessful() else 1
        return {"returncode": rc, "stdout": out_buf.getvalue(), "stderr": err_buf.getvalue(), "launch_error": None}
    except BaseException:
        return None
    finally:
        os.chdir(old_cwd)
        os.environ.clear()
        os.environ.update(old_env)
        sys.path[:] = old_path
        _restore_modules()

def _exec_argv(argv):
    if not argv:
        return {"returncode": 127, "stdout": "", "stderr": "empty command", "launch_error": "empty command"}
    is_py = argv[0] in {"python", "python3", sys.executable}
    if is_py and len(argv) >= 3 and argv[1] == "-m" and argv[2] == "unittest":
        ut_res = _try_inprocess_unittest(argv)
        if ut_res is not None:
            return ut_res
    if is_py and len(argv) >= 2 and not argv[1].startswith("-"):
        script_path = (repo_root / argv[1]).resolve()
        if script_path.is_file() and script_path.suffix == ".py":
            out_buf, err_buf = io.StringIO(), io.StringIO()
            old_argv = sys.argv[:]
            old_cwd = os.getcwd()
            old_env = os.environ.copy()
            old_path = sys.path[:]
            try:
                sys.argv = [str(script_path), *argv[2:]]
                sdir = str(script_path.parent)
                if sdir not in sys.path:
                    sys.path.insert(0, sdir)
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    try:
                        runpy.run_path(str(script_path), run_name="__main__")
                        rc = 0
                    except SystemExit as exc:
                        if exc.code is None:
                            rc = 0
                        elif isinstance(exc.code, int):
                            rc = exc.code
                        else:
                            err_buf.write(str(exc.code) + "\\n")
                            rc = 1
                return {"returncode": rc, "stdout": out_buf.getvalue(), "stderr": err_buf.getvalue(), "launch_error": None}
            except BaseException:
                pass
            finally:
                sys.argv = old_argv
                os.chdir(old_cwd)
                os.environ.clear()
                os.environ.update(old_env)
                sys.path[:] = old_path
                _restore_modules()
    run_argv = [sys.executable, *argv[1:]] if is_py else list(argv)
    try:
        p = subprocess.run(run_argv, cwd=repo_root, capture_output=True, text=True, check=False)
        return {"returncode": p.returncode, "stdout": p.stdout, "stderr": p.stderr, "launch_error": None}
    except OSError as exc:
        return {"returncode": 127, "stdout": "", "stderr": str(exc), "launch_error": str(exc)}

for raw_cmd in payload["commands"]:
    try:
        argv = list(raw_cmd) if isinstance(raw_cmd, list) else shlex.split(str(raw_cmd))
    except ValueError as exc:
        results.append({"returncode": 127, "stdout": "", "stderr": str(exc), "launch_error": str(exc)})
        continue
    results.append(_exec_argv(argv))

sys.stdout.write(json.dumps(results))
"""


def resolve_eval_cache_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_override = os.environ.get(EVAL_CACHE_ENV_VAR, "").strip()
    if env_override:
        return Path(env_override).expanduser()
    return Path.home() / ".local" / "state" / "skill-contract" / "eval-cache.json"


def hash_tree_sha256(root_dir: Path) -> str:
    """Compute a deterministic SHA256 over relative paths and contents under root_dir."""
    digest = hashlib.sha256()
    if not root_dir.exists():
        digest.update(b"<missing>")
        return digest.hexdigest()
    if root_dir.is_file():
        digest.update(root_dir.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(root_dir.read_bytes())
        return digest.hexdigest()

    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in {"__pycache__", ".git", ".pytest_cache"})
        cur_dir = Path(dirpath)
        for dname in dirnames:
            dpath = cur_dir / dname
            if dpath.is_symlink():
                rel = dpath.relative_to(root_dir).as_posix()
                entries.append((rel, dpath))
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")) or fname.startswith(".DS_Store"):
                continue
            fpath = cur_dir / fname
            rel = fpath.relative_to(root_dir).as_posix()
            entries.append((rel, fpath))

    for rel, path in sorted(entries, key=lambda x: x[0]):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        try:
            if path.is_symlink():
                digest.update(b"symlink:")
                digest.update(os.readlink(path).encode("utf-8", errors="replace"))
            elif path.is_file():
                digest.update(b"file:")
                if path.name == "eval-cases.json":
                    # Preserve the historical tree-hash input bytes while
                    # avoiding a redundant read/hash on an unchanged Case file.
                    digest.update(_eval_case_file_bytes_fast_path(path))
                else:
                    digest.update(path.read_bytes())
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\n")
    return digest.hexdigest()


def compute_shared_runtime_sha256(repo_root: Path = ROOT) -> str:
    digest = hashlib.sha256()
    candidates = [
        repo_root / "scripts" / "skill_runtime",
        repo_root / "skills" / "skill-contract" / "scripts" / "skill_runtime",
        ROOT / "skills" / "skill-contract" / "scripts" / "skill_runtime",
        ROOT / "skills" / "skill-contract" / "scripts" / "contract_core" / "core_eval.py",
        ROOT / "skills" / "skill-contract" / "scripts" / "contract_core" / "core_eval_cache.py",
    ]
    seen: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if not resolved.exists() or resolved in seen:
            continue
        seen.add(resolved)
        digest.update(hash_tree_sha256(resolved).encode("ascii"))
    return digest.hexdigest()


_REF_SIBLING_SKILL_RE = re.compile(r"skills/([A-Za-z0-9_-]+)/")
_REF_REPO_PATH_RE = re.compile(r"\b((?:scripts|tests)/[A-Za-z0-9_./-]+)")
_REF_DOTTED_SCRIPT_RE = re.compile(r"\b(scripts\.[A-Za-z0-9_]+)")


def _collect_external_dependency_paths(
    skill_dir: Path,
    drawers: list[tuple[str, list[dict[str, Any]]]],
    drawer_paths: list[Path],
    repo_root: Path,
) -> list[Path]:
    """Discover custom drawers, root scripts/test_*.py, and cross-referenced sibling skills."""
    deps: set[Path] = set()
    skill_resolved = skill_dir.resolve()
    for dp in drawer_paths:
        try:
            rp = dp.resolve()
        except OSError:
            continue
        if rp.exists() and not rp.is_relative_to(skill_resolved):
            deps.add(rp)

    blob_parts: list[str] = []
    for _, cases in drawers:
        for c in cases:
            if not isinstance(c, Mapping):
                continue
            for key in ("cmd", "negative_cmd", "file"):
                val = c.get(key)
                if val:
                    blob_parts.append(json.dumps(val, ensure_ascii=False) if isinstance(val, list) else str(val))
            f_ref = c.get("file")
            if isinstance(f_ref, str) and f_ref.strip():
                cand = (repo_root / f_ref.strip()).resolve()
                if cand.exists() and not cand.is_relative_to(skill_resolved):
                    deps.add(cand)
    corpus = "\n".join(blob_parts)
    for other_skill in set(_REF_SIBLING_SKILL_RE.findall(corpus)):
        if other_skill != skill_dir.name:
            other_dir = (repo_root / "skills" / other_skill).resolve()
            if other_dir.exists():
                deps.add(other_dir)
    for rel_match in set(_REF_REPO_PATH_RE.findall(corpus)):
        cand = (repo_root / rel_match).resolve()
        if cand.exists() and not cand.is_relative_to(skill_resolved):
            deps.add(cand)
    for dotted in set(_REF_DOTTED_SCRIPT_RE.findall(corpus)):
        parts = dotted.split(".")
        for end in range(len(parts), 1, -1):
            py_cand = (repo_root / ("/".join(parts[:end]) + ".py")).resolve()
            if py_cand.is_file():
                deps.add(py_cand)
                break
    return sorted(deps, key=lambda p: p.as_posix())


def compute_skill_eval_cache_key(
    skill_dir: Path,
    *,
    shared_runtime_sha: str,
    drawer_Selector: str = "*",
    extra_paths: list[Path] | None = None,
) -> str:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    skill_sha = hash_tree_sha256(skill_dir)
    extra_digest = hashlib.sha256()
    for p in extra_paths or ():
        extra_digest.update(p.as_posix().encode("utf-8"))
        extra_digest.update(b"\0")
        extra_digest.update(hash_tree_sha256(p).encode("ascii"))
    raw = f"v2|{py_ver}|{shared_runtime_sha}|{skill_dir.name}|{drawer_Selector}|{skill_sha}|{extra_digest.hexdigest()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_eval_cache(cache_path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = resolve_eval_cache_path(cache_path)
    if not target.is_file():
        return {}
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(doc, Mapping) or doc.get("schema") != EVAL_CACHE_SCHEMA:
        return {}
    entries = doc.get("entries")
    return {str(k): dict(v) for k, v in entries.items() if isinstance(v, Mapping)} if isinstance(entries, Mapping) else {}


def save_eval_cache_entries(
    new_entries: Mapping[str, Mapping[str, Any]],
    cache_path: Path | None = None,
) -> None:
    if not new_entries:
        return
    target = resolve_eval_cache_path(cache_path)
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)
    except OSError:
        return
    lock_path = parent / ".eval-cache.lock"
    try:
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        merged = load_eval_cache(target)
        for k, v in new_entries.items():
            # Strictly forbid caching failed runs!
            if not isinstance(v, Mapping) or not v.get("ok") or v.get("failures"):
                continue
            merged[str(k)] = dict(v)
        # Keep bounded most recent 500 cache entries
        if len(merged) > 500:
            items_sorted = sorted(merged.items(), key=lambda kv: str(kv[1].get("cached_at") or ""))
            merged = dict(items_sorted[-500:])
        doc = {
            "schema": EVAL_CACHE_SCHEMA,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "entries": merged,
        }
        tmp = parent / f".{target.name}.tmp.{os.getpid()}"
        try:
            with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
                fh.write(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _run_skill_batch_commands(commands: list[Any], repo_root: Path) -> list[subprocess.CompletedProcess[str]] | None:
    if not commands:
        return []
    with tempfile.TemporaryDirectory() as raw_td:
        home_dir = str(Path(raw_td, "home").resolve())
        tmp_dir = str(Path(raw_td, "tmp").resolve())
        scratch_dir = str(Path(raw_td, "scratch").resolve())
        os.makedirs(home_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        os.makedirs(scratch_dir, exist_ok=True)
        env = dict(os.environ, HOME=home_dir, TMPDIR=tmp_dir, TEMP=tmp_dir, TMP=tmp_dir)
        try:
            proc = subprocess.run(
                [sys.executable, "-c", _BATCH_WORKER_SCRIPT],
                input=json.dumps({"repo_root": str(repo_root), "scratch_dir": scratch_dir, "commands": commands}),
                cwd=repo_root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return None
        if proc.returncode != 0 or not proc.stdout:
            return None
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, list) or len(parsed) != len(commands):
            return None
        results: list[subprocess.CompletedProcess[str]] = []
        for raw_cmd, item in zip(commands, parsed):
            cp = subprocess.CompletedProcess(
                raw_cmd,
                int(item.get("returncode", 127)),
                str(item.get("stdout", "")),
                str(item.get("stderr", "")),
            )
            if item.get("launch_error"):
                cp.launch_error = str(item["launch_error"])
            results.append(cp)
        return results


def evaluate_skill_unit(
    skill_name: str,
    pkg_dir: Path,
    drawers: list[tuple[str, list[dict[str, Any]]]],
    repo_root: Path,
    evaluate_case_fn: Callable[..., list[str]],
) -> dict[str, Any]:
    """Evaluate all drawers/cases of a single skill deterministically using an isolated sandbox worker."""
    commands: list[Any] = []
    for _, cases in drawers:
        for case in cases:
            if not isinstance(case, dict):
                continue
            has_assertion = bool(
                (case.get("forbidden_regex") or case.get("regex"))
                and (case.get("bad_snippet") is not None or case.get("good_snippet") is not None)
                or case.get("cmd")
                or case.get("negative_cmd")
                or case.get("file")
                or case.get("assertions")
            )
            if not has_assertion:
                continue
            if case.get("cmd"):
                commands.append(case["cmd"])
            if "negative_cmd" in case:
                commands.append(case.get("negative_cmd") if case.get("negative_cmd") is not None else "")

    precomputed = _run_skill_batch_commands(commands, repo_root) if commands else []
    cmd_iter = iter(precomputed) if precomputed is not None else None

    cases_run = 0
    passed = 0
    failures: list[dict[str, Any]] = []
    for rel_drawer, cases in drawers:
        for case in cases:
            if not isinstance(case, dict):
                continue
            has_assertion = bool(
                (case.get("forbidden_regex") or case.get("regex"))
                and (case.get("bad_snippet") is not None or case.get("good_snippet") is not None)
                or case.get("cmd")
                or case.get("negative_cmd")
                or case.get("file")
                or case.get("assertions")
            )
            if not has_assertion:
                if rel_drawer.endswith("eval-cases.json"):
                    cases_run += 1
                    failures.append({
                        "skill": skill_name,
                        "drawer": rel_drawer,
                        "id": case.get("id"),
                        "reasons": ["eval case has no executable assertion"],
                        "reference": f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
                    })
                continue
            cases_run += 1
            pre_cmd = next(cmd_iter) if (cmd_iter is not None and case.get("cmd")) else None
            pre_neg = next(cmd_iter) if (cmd_iter is not None and "negative_cmd" in case) else None
            reasons = evaluate_case_fn(
                case,
                pkg_dir,
                repo_root,
                _precomputed_cmd=pre_cmd,
                _precomputed_neg_cmd=pre_neg,
            )
            if reasons:
                failures.append({
                    "skill": skill_name,
                    "drawer": rel_drawer,
                    "id": case.get("id"),
                    "reasons": reasons,
                    "reference": f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
                })
            else:
                passed += 1

    return {
        "skill": skill_name,
        "ok": len(failures) == 0,
        "drawers_evaluated": len(drawers),
        "cases_run": cases_run,
        "passed": passed,
        "failures": failures,
    }


def run_skills_concurrent_with_cache(
    skill_units: list[tuple[str, Path, list[tuple[str, list[dict[str, Any]]]], str, list[Path]]],
    *,
    repo_root: Path,
    evaluate_case_fn: Callable[..., list[str]],
    max_workers: int,
    use_cache: bool,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """Execute per-skill units concurrently with LPT scheduling, deterministic skill-sorted output, and SHA256 cache."""
    shared_sha = compute_shared_runtime_sha256(repo_root) if use_cache else ""
    cache_entries = load_eval_cache(cache_path) if use_cache else {}
    cached_results: dict[str, dict[str, Any]] = {}
    to_execute: list[tuple[int, str, Path, list[tuple[str, list[dict[str, Any]]]], str]] = []

    for skill_name, pkg_dir, drawers, drawer_selector, drawer_paths in sorted(skill_units, key=lambda x: x[0]):
        extra_deps = _collect_external_dependency_paths(pkg_dir, drawers, drawer_paths, repo_root) if use_cache else []
        cache_key = (
            compute_skill_eval_cache_key(
                pkg_dir,
                shared_runtime_sha=shared_sha,
                drawer_Selector=drawer_selector,
                extra_paths=extra_deps,
            )
            if use_cache
            else ""
        )
        hit = cache_entries.get(cache_key) if use_cache else None
        if hit and hit.get("ok") is True and not hit.get("failures"):
            cached_results[skill_name] = {
                "skill": skill_name,
                "ok": True,
                "drawers_evaluated": int(hit.get("drawers_evaluated", len(drawers))),
                "cases_run": int(hit.get("cases_run", 0)),
                "passed": int(hit.get("passed", 0)),
                "failures": [],
                "cached": True,
            }
            continue
        cmd_count = sum(
            1
            for _, cases in drawers
            for c in cases
            if isinstance(c, dict) and (c.get("cmd") or "negative_cmd" in c)
        )
        priority = _HEAVY_SKILL_PRIORITY.get(skill_name, 0) + cmd_count
        to_execute.append((priority, skill_name, pkg_dir, drawers, cache_key))

    fresh_results: dict[str, dict[str, Any]] = {}
    new_cache_writes: dict[str, dict[str, Any]] = {}

    if to_execute:
        dispatch_order = sorted(to_execute, key=lambda item: (-item[0], item[1]))
        if max_workers <= 1 or len(dispatch_order) == 1:
            outcomes = [
                (item[1], item[4], evaluate_skill_unit(item[1], item[2], item[3], repo_root, evaluate_case_fn))
                for item in dispatch_order
            ]
        else:
            with ThreadPoolExecutor(max_workers=min(max_workers, len(dispatch_order))) as pool:
                outcomes = list(
                    pool.map(
                        lambda item: (
                            item[1],
                            item[4],
                            evaluate_skill_unit(item[1], item[2], item[3], repo_root, evaluate_case_fn),
                        ),
                        dispatch_order,
                    )
                )
        now_iso = datetime.now(timezone.utc).isoformat()
        for skill_name, cache_key, res in outcomes:
            fresh_results[skill_name] = res
            if use_cache and cache_key and res["ok"] and not res["failures"]:
                new_cache_writes[cache_key] = {
                    "skill": skill_name,
                    "ok": True,
                    "drawers_evaluated": res["drawers_evaluated"],
                    "cases_run": res["cases_run"],
                    "passed": res["passed"],
                    "failures": [],
                    "cached_at": now_iso,
                }

    if use_cache and new_cache_writes:
        save_eval_cache_entries(new_cache_writes, cache_path)

    # Deterministic merge sorted by skill name
    drawers_evaluated = 0
    cases_run = 0
    passed = 0
    failures: list[dict[str, Any]] = []
    cache_hits = 0
    for skill_name, _, _, _, _ in sorted(skill_units, key=lambda x: x[0]):
        res = cached_results.get(skill_name) or fresh_results[skill_name]
        if res.get("cached"):
            cache_hits += 1
        drawers_evaluated += res["drawers_evaluated"]
        cases_run += res["cases_run"]
        passed += res["passed"]
        failures.extend(res["failures"])

    return {
        "drawers_evaluated": drawers_evaluated,
        "cases_run": cases_run,
        "passed": passed,
        "failures": failures,
        "cache_hits": cache_hits,
        "cache_misses": len(to_execute),
    }


__all__ = [
    "DEFAULT_EVAL_CACHE_FILE",
    "EVAL_CACHE_ENV_VAR",
    "EVAL_CACHE_SCHEMA",
    "resolve_eval_cache_path",
    "hash_tree_sha256",
    "eval_case_file_fingerprint",
    "hash_eval_case_file_sha256",
    "compute_shared_runtime_sha256",
    "compute_skill_eval_cache_key",
    "load_eval_cache",
    "save_eval_cache_entries",
    "evaluate_skill_unit",
    "run_skills_concurrent_with_cache",
]
