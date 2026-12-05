#!/usr/bin/env python3
"""Deterministic bidirectional spec/code drift patrol (Loop 4).

The scanner reads repository metadata and tracked ``main`` snapshots only.  It
never imports or executes anything found in a specification, and Jev receives
summaries rather than source contents.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Mapping, Sequence

SCRIPT_PATH = Path(__file__).resolve()
SKILL_DIR = SCRIPT_PATH.parents[1]
SKILLS_ROOT = SCRIPT_PATH.parents[2]
TEAM_LEAD_SCRIPTS = SKILLS_ROOT / "team-lead" / "scripts"
JEV_PATH = TEAM_LEAD_SCRIPTS / "jev_client.py"
ISSUE_BRIEF_PATH = SKILLS_ROOT / "issue-brief" / "scripts" / "verify_issue_format.py"
ARCH_AUDIT_PATH = SKILLS_ROOT / "ios-architecture-testing" / "scripts" / "audit_arch_testing.py"
DEFAULT_EVAL_CASES_FILE = SKILL_DIR / "references" / "eval-cases.json"
PHASE0_REF = "skills/codebase-design/references/PHASE0-PROPOSAL-CHECKPOINT.md"
CONTEXT_REF = "skills/codebase-design/references/CONTEXT-FORMAT.md"
ADR_REF = "skills/codebase-design/references/ADR-FORMAT.md"
DEEPENING_REF = "skills/codebase-design/references/DEEPENING.md"
DESIGN_TWICE_REF = "skills/codebase-design/references/DESIGN-IT-TWICE.md"
DATA_WAREHOUSE_REF = "skills/codebase-design/references/DATA-WAREHOUSE-MODELING.md"
DRAWER_REFS = (CONTEXT_REF, ADR_REF, PHASE0_REF, DEEPENING_REF, DESIGN_TWICE_REF, DATA_WAREHOUSE_REF)
L0_MAX_LINES = 180
L1_REF_MAX_LINES = 160
MAX_ACTIVE_CASES = 15
LOOP_ID = "spec-code-drift-patrol"
DEFAULT_REPOS = ("Financial", "VoxPocket", "VitalStride", "AIDash")
GIT_TIMEOUT_SEC = 3.0
MAX_TRACKED_PATHS = 20_000
MAX_TEXT_BLOB_BYTES = 2_000_000
TEXT_SUFFIXES = frozenset({
    ".c", ".cc", ".cpp", ".css", ".csv", ".go", ".h", ".hpp", ".html", ".java", ".js", ".json",
    ".jsx", ".kt", ".md", ".m", ".mm", ".py", ".rb", ".rs", ".sh", ".sql", ".swift", ".tds",
    ".toml", ".ts", ".tsx", ".txt", ".xml", ".yaml", ".yml",
})
PATH_RE = re.compile(r"(?<![A-Za-z0-9_./-])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+(?:\.[A-Za-z0-9_-]+)?")
BACKTICK_RE = re.compile(r"`([^`]+)`")
REPO_HEADER_RE = re.compile(
    r"(?im)^\s*(?:[-*+]\s*)?(?:>\s*)?(?:\*\*)?"
    r"(?:repository|repo|repos|target\s+repos?(?:itory)?|目标仓库)"
    r"(?:\*\*)?\s*[:：]\s*([^\n#]+)"
)
REPO_SLUGS = (("fin-", "Financial"), ("vox-", "VoxPocket"), ("vital-", "VitalStride"), ("vs-", "VitalStride"), ("aidash-", "AIDash"))
KNOWN_PATH_ROOTS = frozenset({"Apps", "Features", "Models", "Packages", "Resources", "Sources", "Tests", "Views", "aidata", "docs", "scripts", "src", "test", "tests"})
SEVERITY_HIGH = {"AT-011", "missing_contract_test", "missing_negative_assertion"}
ADR_SKIP_BASENAMES = frozenset({"readme.md", "template.md", "index.md"})
UNTRACKED_SINGLE_FILE_ARTIFACTS = frozenset({"Package.resolved"})
OWNS_PLACEHOLDERS = frozenset({"", "-", "—", "–", "*", "none", "(none)", "(无)", "无", "n/a", "tbd", "null", "~"})
BARE_REPO_DIR_ROOTS = KNOWN_PATH_ROOTS | frozenset({
    "Examples", "Fixtures", "Plugins", "Prototypes", "Public", "Schemas",
    "Services", "Targets", "Templates", "Tools", "agents", "ai", "app",
    "apps", "assets", "backend", "bin", "cli", "cmd", "config", "contracts",
    "core", "data", "db", "design", "dist", "doc", "examples", "fastlane",
    "features", "frontend", "include", "internal", "ios", "lib", "libs",
    "macos", "migrations", "models", "packages", "pkg", "plugins", "prototype",
    "public", "resources", "schemas", "sdks", "server", "services", "shared",
    "sources", "specs", "sql", "stack", "templates", "tokens", "tools", "ui",
    "views", "web", "workflows",
})


def _is_test_source(path: str) -> bool:
    parts = Path(path.replace("\\", "/")).parts
    return any(part.casefold() in {"tests", "uitests", "fixtures", "test", "specs"} for part in parts) or bool(parts and parts[-1].casefold().endswith(("tests.swift", "spec.swift")))


class _SelfDisclosingParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[codebase-design:spec_code_drift_patrol] CLI error: {message}\n"
            "  Fix: run `python3 skills/codebase-design/scripts/spec_code_drift_patrol.py {scan,collect,loop-check,flow-map} --help` or `--flow-map`.\n"
            f"  Reference: {CONTEXT_REF} · {ADR_REF} · {PHASE0_REF} · {DEEPENING_REF} · {DESIGN_TWICE_REF} · {DATA_WAREHOUSE_REF}\n"
        )
        raise SystemExit(2)


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _parse_repos(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_REPOS
    if isinstance(raw, str):
        return tuple(x.strip() for x in raw.split(",") if x.strip()) or DEFAULT_REPOS
    return tuple(str(x).strip() for x in raw if str(x).strip()) or DEFAULT_REPOS


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    path = Path(str(value)).expanduser()
    raw = path.read_text(encoding="utf-8") if path.is_file() else str(value)
    return json.loads(raw)


def _run_git(
    repo: Path,
    args: Sequence[str],
    *,
    text: bool = True,
    timeout: float = GIT_TIMEOUT_SEC,
) -> subprocess.CompletedProcess[Any]:
    command = ["git", "-C", str(repo), *args]
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=text,
            check=False,
            timeout=timeout,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except subprocess.TimeoutExpired:
        empty: str | bytes = "" if text else b""
        return subprocess.CompletedProcess(command, 124, empty, "git command timed out")
    except OSError as exc:
        empty = "" if text else b""
        return subprocess.CompletedProcess(command, 127, empty, str(exc))


def _main_ref(repo: Path) -> str | None:
    for ref in ("main", "origin/main", "master", "origin/master"):
        if _run_git(repo, ["rev-parse", "--verify", ref]).returncode == 0:
            return ref
    return None


def _is_text_path(name: str) -> bool:
    suffix = Path(name).suffix.lower()
    return not suffix or suffix in TEXT_SUFFIXES


def _tracked_snapshot(repo: Path) -> tuple[str | None, dict[str, str], dict[str, int]]:
    """Return tracked main paths and bounded UTF-8 text, tolerating binary blobs."""
    ref = _main_ref(repo)
    listed = _run_git(repo, ["ls-tree", "-r", "--name-only", ref] if ref else ["ls-files"])
    raw_names = listed.stdout.splitlines() if listed.returncode == 0 else []
    names = [str(x).strip() for x in raw_names if str(x).strip()]
    files: dict[str, str] = {name: "" for name in names}
    for name in names[:MAX_TRACKED_PATHS]:
        if not _is_text_path(name):
            continue
        shown = _run_git(repo, ["show", f"{ref}:{name}"] if ref else ["show", ":" + name], text=False)
        if shown.returncode != 0 or not isinstance(shown.stdout, (bytes, bytearray)):
            continue
        blob = bytes(shown.stdout)
        if len(blob) > MAX_TEXT_BLOB_BYTES:
            continue
        files[name] = blob.decode("utf-8", errors="replace")
    return ref, files, {name: text.count("\n") + 1 for name, text in files.items()}


def _line_number(text: str, needle: str) -> int:
    pos = text.find(needle)
    return text.count("\n", 0, max(0, pos)) + 1 if pos >= 0 else 1


def _declared_repositories(text: str, repo_names: Sequence[str]) -> tuple[set[str], bool]:
    matches = list(REPO_HEADER_RE.finditer(text))
    if not matches:
        return set(), False
    declared: set[str] = set()
    for match in matches:
        value = match.group(1).replace("\\", "/")
        for name in repo_names:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", value, re.I) or f"/{name}/" in f"/{value}/":
                declared.add(name)
    return declared, True


def _load_active_herdr_goals(handoff_root: Path) -> set[str]:
    active: set[str] = set()
    try:
        proc = subprocess.run(["herdr", "agent", "list"], capture_output=True, text=True, check=False, timeout=2.0)
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return active
        raw = json.loads(proc.stdout)
        result = raw.get("result", raw) if isinstance(raw, Mapping) else raw
        agents = result.get("agents", []) if isinstance(result, Mapping) else (raw if isinstance(raw, list) else [])
        for ag in agents:
            if not isinstance(ag, Mapping):
                continue
            status = str(ag.get("agent_status") or ag.get("status") or "").lower()
            if status not in {"active", "working", "idle", "blocked", "running"}:
                continue
            for field in ("cwd", "foreground_cwd", "terminal_title_stripped", "terminal_title"):
                val = str(ag.get(field) or "")
                for m in re.finditer(r"/(?:handoff|worktrees)/([A-Za-z0-9_.-]+)", val):
                    active.add(m.group(1))
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return active
    return active


def _parse_ledger_task_statuses(ledger_text: str) -> list[str]:
    statuses: list[str] = []
    in_tasks = False
    status_idx: int | None = None
    for raw_line in ledger_text.splitlines():
        stripped = raw_line.strip()
        if re.match(r"^##\s+Tasks\b", stripped, re.I):
            in_tasks = True
            status_idx = None
            continue
        if in_tasks and stripped.startswith("## "):
            break
        if not in_tasks or not stripped.startswith("|"):
            continue
        cells = [c.strip().strip("`").lower() for c in stripped.strip("|").split("|")]
        if not cells or all(not c or set(c) <= {"-", ":"} for c in cells):
            continue
        if status_idx is None:
            for idx, col in enumerate(cells):
                if col in {"status", "状态", "state"}:
                    status_idx = idx
                    break
            continue
        if status_idx < len(cells) and cells[0]:
            statuses.append(cells[status_idx].replace(" ", "_"))
    return statuses


def _is_historical_or_inactive_handoff(
    goal: Path,
    *,
    dev_root: Path,
    live_probe: bool,
    active_herdr_goals: set[str],
) -> str | None:
    """Return skip reason if goal handoff is completed, archived, or inactive."""
    queue_path = goal / "queue.json"
    ledger_path = goal / "ledger.md"
    wt_dir = dev_root / "worktrees" / goal.name
    has_open_worktree = wt_dir.is_dir() or any(
        p.is_dir() and p.name.startswith(goal.name + "-")
        for p in ((dev_root / "worktrees").iterdir() if (dev_root / "worktrees").is_dir() else ())
    )
    has_active_pane = goal.name in active_herdr_goals

    if queue_path.is_file():
        try:
            q_doc = json.loads(queue_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            q_doc = None
        if isinstance(q_doc, Mapping):
            if q_doc.get("drained") is True:
                return "queue.json marks drained=true"
            q_tasks = q_doc.get("tasks")
            if isinstance(q_tasks, list) and q_tasks:
                q_statuses = [str(t.get("status") or "").strip().lower() for t in q_tasks if isinstance(t, Mapping)]
                if q_statuses and all(st in {"done", "completed", "merged", "cancelled", "canceled"} for st in q_statuses):
                    return "all queue.json tasks are terminal"

    if not ledger_path.is_file():
        if live_probe and not has_open_worktree and not has_active_pane:
            return "archived legacy handoff without ledger.md, active pane, or worktree"
        return None

    ledger_text = ledger_path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"\bEVT=(?:GOAL_DONE|PR_MERGED)\b", ledger_text):
        return "ledger marks EVT=GOAL_DONE or EVT=PR_MERGED"
    if re.search(r"(?im)^\s*(?:[-*+]\s*)?(?:\*\*)?(?:status|state|状态)(?:\*\*)?\s*[:：]\s*`?(?:done|completed|merged|cancelled|canceled|abandoned|superseded)`?\b", ledger_text):
        return "ledger header marks terminal goal status"
    if re.search(r"\b(?:abandoned|superseded)\b", ledger_text, re.I):
        return "ledger marks abandoned or superseded goal"

    task_statuses = _parse_ledger_task_statuses(ledger_text)
    if task_statuses and all(st in {"done", "completed", "merged", "cancelled", "canceled"} for st in task_statuses):
        return "all ledger tasks are terminal"

    done_tasks = set(re.findall(r"\bEVT=(?:DONE|TASK_DONE)\b[^\n]*?\btask=([A-Za-z0-9_.-]+)", ledger_text))
    dispatched_tasks = set(re.findall(r"\bEVT=(?:READY|DISPATCHED|IN_PROGRESS)\b[^\n]*?\btask=([A-Za-z0-9_.-]+)", ledger_text))
    if not task_statuses and done_tasks and dispatched_tasks and dispatched_tasks <= done_tasks:
        return "all ledger event tasks completed"

    # In live workspace scans, legacy handoffs without queue.json, open worktree, or active Herdr pane are archived history
    if live_probe and not queue_path.is_file() and not has_open_worktree and not has_active_pane:
        return "inactive historical handoff without open worktree or active Herdr pane"
    return None


def _doc_records(
    handoff_root: Path,
    repo_names: Sequence[str],
    *,
    dev_root: Path | None = None,
    live_probe: bool = False,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[str]]:
    records: dict[str, list[dict[str, Any]]] = {name: [] for name in repo_names}
    unsupported: list[dict[str, Any]] = []
    skipped_historical: list[str] = []
    if not handoff_root.is_dir():
        return records, [{"kind": "missing_handoff_root", "path": str(handoff_root), "reason": "handoff root is not a directory"}], skipped_historical
    resolved_dev = (dev_root or handoff_root.parent).expanduser()
    active_herdr_goals = _load_active_herdr_goals(handoff_root) if live_probe else set()
    for goal in sorted(handoff_root.iterdir()):
        if not goal.is_dir() or goal.name.startswith("_"):
            continue
        skip_reason = _is_historical_or_inactive_handoff(
            goal,
            dev_root=resolved_dev,
            live_probe=live_probe,
            active_herdr_goals=active_herdr_goals,
        )
        if skip_reason is not None:
            skipped_historical.append(str(goal))
            continue
        use_in_progress = bool((goal / "ledger.md").is_file() or (goal / "queue.json").is_file())
        docs: list[dict[str, Any]] = []
        for filename in ("spec.md", "design.md", "CONTEXT.md"):
            path = goal / filename
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                unsupported.append({"kind": "unreadable_spec", "path": str(path), "reason": str(exc)})
                continue
            docs.append({"path": path, "text": text, "filename": filename, "goal": goal.name, "in_progress_goal": use_in_progress})
        if not docs:
            continue
        joined = "\n".join(d["text"] for d in docs)
        candidates, explicit = _declared_repositories(joined, repo_names)
        if not explicit:
            if goal.name in repo_names:
                candidates.add(goal.name)
            else:
                for prefix, name in REPO_SLUGS:
                    if goal.name.lower().startswith(prefix) and name in repo_names:
                        candidates.add(name)
                        break
        if not candidates:
            reason = "declared repository is external or not in scan set" if explicit else "no unique repository association"
            unsupported.append({"kind": "unassociated_handoff", "path": str(goal), "reason": reason})
            continue
        for repo in sorted(candidates):
            records[repo].extend(docs)
    return records, unsupported, skipped_historical


def _candidate_paths(
    text: str,
    *,
    repo: Path,
    tracked: Mapping[str, str],
    is_context_doc: bool = False,
    skip_deprecated_sections: bool = False,
) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    seen: set[str] = set()
    in_frontmatter = False
    in_fenced_code = False
    in_deprecated_manifest = False
    lines = text.splitlines()
    for line_no, line in enumerate(lines, 1):
        if is_context_doc and line_no == 1 and line.strip() == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if line.strip() == "---":
                in_frontmatter = False
            continue
        if re.match(r"^\s*(?:```|~~~)", line):
            in_fenced_code = not in_fenced_code
            continue
        if in_fenced_code:
            continue
        heading_match = re.match(r"^\s*#{1,6}\s+(.+)$", line)
        if heading_match:
            if skip_deprecated_sections:
                in_deprecated_manifest = bool(
                    re.search(r"deprecated\s+test\s+(?:assertions?|clauses?)|obsolete\s+test\s+manifest", heading_match.group(1), re.I)
                )
            continue
        if in_deprecated_manifest:
            continue
        if re.match(r"^\s*(?:generated_excludes|support_excludes)\s*:", line):
            continue
        if re.search(r"(?:未跟踪|untracked|gitignore|\.git/info/exclude|自动清理|删除|remove|exclude)", line, re.I) and "state/" in line:
            continue
        values = BACKTICK_RE.findall(line) + PATH_RE.findall(line)
        for raw in values:
            if "<" in raw or ">" in raw:
                continue
            value = raw.strip().strip(".,:;()[]{}<>\"'").replace("\\", "/")
            value = re.sub(r":\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$", "", value)
            tilde_dev_prefix = "~/" + "Development/"
            if value.startswith(tilde_dev_prefix):
                value = value[len(tilde_dev_prefix):]
                if not value.startswith(repo.name + "/"):
                    continue
                value = value[len(repo.name) + 1:]
            if (
                not value
                or "*" in value
                or ".." in value
                or "..." in value
                or value.startswith(("http://", "https://", "--", "/api/", "/howto/"))
                or " " in value
            ):
                continue
            if value.startswith("/"):
                marker = f"/{repo.name}/"
                if marker not in value:
                    continue
                value = value.split(marker, 1)[1]
            elif f"/{repo.name}/" in value:
                value = value.split(f"/{repo.name}/", 1)[1]
            if value.startswith(("skills/", "shared-ci/")) and repo.name != "user-skills":
                continue
            parts = value.lstrip("./").split("/")
            if len(parts) < 2 or any(part in {"", ".", ".."} for part in parts):
                continue
            if parts[0] not in KNOWN_PATH_ROOTS and parts[0] not in {Path(name).parts[0] for name in tracked if Path(name).parts}:
                continue
            if value.endswith("/") or ("." not in parts[-1] and value not in tracked and parts[0] not in KNOWN_PATH_ROOTS):
                continue
            if value in {"spec.md", "design.md", "CONTEXT.md", "README.md"}:
                continue
            if value not in seen:
                seen.add(value)
                found.append((value, line_no))
    return found


def _resolve_reference(
    repo: Path,
    value: str,
    tracked: Mapping[str, str],
    *,
    goal_worktrees: Sequence[Path] = (),
    in_progress_goal: bool = False,
) -> str | None:
    normalized = value.replace("\\", "/").lstrip("./")
    for candidate_norm in (
        normalized,
        normalized[len(repo.name) + 1 :] if normalized.startswith(repo.name + "/") else normalized,
    ):
        if candidate_norm in tracked:
            return candidate_norm
        if any(name.startswith(candidate_norm.rstrip("/") + "/") for name in tracked):
            return candidate_norm
        suffix_matches = [name for name in tracked if name.endswith("/" + candidate_norm)]
        if len(suffix_matches) == 1:
            return suffix_matches[0]
        for wt in goal_worktrees:
            if (wt / candidate_norm).exists():
                return candidate_norm
        if in_progress_goal:
            top_part = candidate_norm.split("/", 1)[0]
            if any(name.startswith(top_part + "/") for name in tracked):
                return candidate_norm
    return None


def _default_drawer_for_finding(code: str, file: str) -> str:
    norm_file = str(file or "").replace("\\", "/").lower()
    if code == "malformed_adr_heading" or "/adr/" in norm_file or norm_file.startswith("docs/adr/"):
        return ADR_REF
    if norm_file.endswith(("context.md", "tech-context.md", "context-map.md")):
        return CONTEXT_REF
    if code in {"missing_contract_test", "missing_negative_assertion", "AT-011"}:
        return DEEPENING_REF
    return PHASE0_REF


def _finding(
    repo: str,
    direction: str,
    code: str,
    title: str,
    *,
    file: str,
    line: int,
    evidence: str,
    remediation: str,
    action_type: str,
    reference_drawer: str | None = None,
) -> dict[str, Any]:
    stable = f"{repo}|{direction}|{code}|{file}|{line}|{evidence}"
    drawer = reference_drawer or _default_drawer_for_finding(code, file)
    return {
        "id": f"{direction[:3].upper()}-{hashlib.sha256(stable.encode()).hexdigest()[:10]}",
        "repo": repo,
        "direction": direction,
        "code": code,
        "title": title,
        "file": file,
        "line": int(line or 1),
        "evidence": evidence[:400],
        "remediation": remediation,
        "action_type": action_type,
        "reference_drawer": drawer,
    }


def _has_frontmatter_key(text: str, key_name: str) -> bool:
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if not match:
        return False
    return bool(re.search(rf"(?m)^\s*{re.escape(key_name)}\s*:", match.group(1)))


def _parse_frontmatter_path_lists(text: str) -> dict[str, list[tuple[str, int]]]:
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if not match:
        return {}
    lines = match.group(1).splitlines()
    out: dict[str, list[tuple[str, int]]] = {}
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        clean = raw.split("#", 1)[0].rstrip()
        if not clean.strip() or clean.startswith((" ", "\t", "-")) or ":" not in clean:
            idx += 1
            continue
        key, val = (part.strip() for part in clean.split(":", 1))
        if key in {"owns", "scope", "test_paths"}:
            entries: list[tuple[str, int]] = []
            if val.startswith("[") and val.endswith("]"):
                for part in val[1:-1].split(","):
                    cleaned_part = part.strip().strip("'\"")
                    if cleaned_part:
                        entries.append((cleaned_part, idx + 2))
                idx += 1
            elif not val:
                idx += 1
                while idx < len(lines):
                    child_raw = lines[idx]
                    child_clean = child_raw.split("#", 1)[0].rstrip()
                    if not child_clean.strip():
                        idx += 1
                        continue
                    if not child_raw.startswith((" ", "\t")) and not child_raw.lstrip().startswith("-"):
                        break
                    stripped = child_clean.strip()
                    if stripped.startswith("-"):
                        cleaned_part = stripped[1:].strip().strip("'\"")
                        if cleaned_part:
                            entries.append((cleaned_part, idx + 2))
                    idx += 1
            else:
                cleaned_part = val.strip("'\"")
                if cleaned_part:
                    entries.append((cleaned_part, idx + 2))
                idx += 1
            out[key] = entries
        else:
            idx += 1
    return out


def _scan_tech_context_and_adrs(
    repo_name: str,
    repo: Path,
    tracked: Mapping[str, str],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    seen_missing: set[tuple[str, str]] = set()
    root_tc_text = tracked.get("docs/architecture/tech-context.md") or tracked.get("tech-context.md") or ""
    repo_uses_repokit_layer_map = _has_frontmatter_key(root_tc_text, "layer")
    for rel_path in sorted(tracked):
        is_tech_context = rel_path == "tech-context.md" or rel_path.endswith("/tech-context.md")
        if is_tech_context:
            text = tracked[rel_path]
            full_path = str(repo / rel_path)
            is_legacy_prose_role_doc = (not repo_uses_repokit_layer_map) and _has_frontmatter_key(text, "role")
            for field, items in _parse_frontmatter_path_lists(text).items():
                for raw_entry, line_no in items:
                    norm = raw_entry.strip().replace("\\", "/").lstrip("./").rstrip("/")
                    if not norm or norm.lower() in OWNS_PLACEHOLDERS:
                        continue
                    if any(ch in norm for ch in ("*", "?", "[")):
                        prefix = re.split(r"[*?[]", norm, maxsplit=1)[0].rstrip("/")
                        if prefix and _resolve_reference(repo, prefix, tracked) is None and (full_path, raw_entry) not in seen_missing:
                            seen_missing.add((full_path, raw_entry))
                            findings.append(
                                _finding(
                                    repo_name,
                                    "spec_staleness",
                                    "missing_referenced_path",
                                    f"技术上下文 `{rel_path}` 声明的归属路径 `{raw_entry}` 在主线不存在",
                                    file=full_path,
                                    line=line_no,
                                    evidence=raw_entry,
                                    remediation=f"Synchronize `owns`/`scope`/`test_paths` in `{rel_path}` with tracked files (see {CONTEXT_REF}).",
                                    action_type="SYNC_SPEC_DOC",
                                    reference_drawer=CONTEXT_REF,
                                )
                            )
                    else:
                        is_bare_dir_root = (
                            "/" not in norm
                            and "." not in norm
                            and " " not in norm
                            and (
                                field in {"scope", "test_paths"}
                                or norm in BARE_REPO_DIR_ROOTS
                                or not is_legacy_prose_role_doc
                            )
                        )
                        is_explicit_path = (
                            ("/" in norm)
                            or (
                                "." in Path(norm).name
                                and Path(norm).suffix.lower() in TEXT_SUFFIXES
                                and norm not in UNTRACKED_SINGLE_FILE_ARTIFACTS
                            )
                            or is_bare_dir_root
                        )
                        exists_in_tracked = (
                            norm in tracked or any(t.startswith(f"{norm}/") for t in tracked)
                            if is_bare_dir_root
                            else _resolve_reference(repo, norm, tracked) is not None
                        )
                        if is_explicit_path and not exists_in_tracked and (full_path, raw_entry) not in seen_missing:
                            seen_missing.add((full_path, raw_entry))
                            findings.append(
                                _finding(
                                    repo_name,
                                    "spec_staleness",
                                    "missing_referenced_path",
                                    f"技术上下文 `{rel_path}` 声明的归属路径 `{raw_entry}` 在主线不存在",
                                    file=full_path,
                                    line=line_no,
                                    evidence=raw_entry,
                                    remediation=f"Synchronize `owns`/`scope`/`test_paths` in `{rel_path}` with tracked files (see {CONTEXT_REF}).",
                                    action_type="SYNC_SPEC_DOC",
                                    reference_drawer=CONTEXT_REF,
                                )
                            )

            lines = text.splitlines()
            in_fence = False
            idx = 0
            while idx < len(lines):
                raw_line = lines[idx]
                if re.match(r"^\s*(?:```|~~~)", raw_line):
                    in_fence = not in_fence
                    idx += 1
                    continue
                if in_fence:
                    idx += 1
                    continue
                stripped = raw_line.strip()
                if stripped.startswith("|") and idx + 1 < len(lines) and re.match(r"^\|?\s*:?-{3,}", lines[idx + 1].strip()):
                    headers = [c.strip().lower() for c in stripped.strip("|").split("|")]
                    path_cols = {ci for ci, h in enumerate(headers) if "tech-context" in h or h in {"path", "paths", "context"}}
                    if path_cols or any(h in {"layer", "层"} for h in headers):
                        row_idx = idx + 2
                        while row_idx < len(lines) and lines[row_idx].strip().startswith("|"):
                            cells = [c.strip() for c in lines[row_idx].strip().strip("|").split("|")]
                            for ci, cell in enumerate(cells):
                                tokens = BACKTICK_RE.findall(cell)
                                if ci in path_cols and not tokens:
                                    bare = cell.strip("` ").strip()
                                    if bare and not bare.startswith("(") and bare.lower() not in {"-", "—", "–", "none", "无", "n/a"}:
                                        tokens = [bare]
                                for tok in tokens:
                                    cand = tok.strip().strip(".,:;()[]{}<>\"'").replace("\\", "/").lstrip("./")
                                    if (
                                        not cand
                                        or any(ch in cand for ch in ("*", "?", "["))
                                        or " " in cand
                                        or cand.startswith(("@", "http://", "https://", "--"))
                                    ):
                                        continue
                                    looks_like_path = ("/" in cand and not re.fullmatch(r"[A-Z0-9_/-]+", cand)) or (
                                        ci in path_cols and cand.endswith(".md")
                                    )
                                    if looks_like_path and _resolve_reference(repo, cand, tracked) is None and (full_path, cand) not in seen_missing:
                                        seen_missing.add((full_path, cand))
                                        findings.append(
                                            _finding(
                                                repo_name,
                                                "spec_staleness",
                                                "missing_referenced_path",
                                                f"技术上下文 `{rel_path}` 表格引用的路径 `{cand}` 在主线不存在",
                                                file=full_path,
                                                line=row_idx + 1,
                                                evidence=cand,
                                                remediation=f"Update the layer table path in `{rel_path}` or add the missing leaf context (see {CONTEXT_REF}).",
                                                action_type="SYNC_SPEC_DOC",
                                                reference_drawer=CONTEXT_REF,
                                            )
                                        )
                            row_idx += 1
                        idx = row_idx
                        continue
                idx += 1

        if rel_path.startswith("docs/adr/") and rel_path.endswith(".md") and Path(rel_path).name.lower() not in ADR_SKIP_BASENAMES:
            adr_text = tracked[rel_path]
            adr_lines = adr_text.splitlines()
            in_fm = False
            in_fence = False
            has_title = False
            for line_idx, raw_adr in enumerate(adr_lines, 1):
                if line_idx == 1 and raw_adr.strip() == "---":
                    in_fm = True
                    continue
                if in_fm:
                    if raw_adr.strip() == "---":
                        in_fm = False
                    continue
                if re.match(r"^\s*(?:```|~~~)", raw_adr):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                if re.match(r"^#\s+\S+", raw_adr.strip()):
                    has_title = True
                    break
            if not has_title:
                findings.append(
                    _finding(
                        repo_name,
                        "spec_staleness",
                        "malformed_adr_heading",
                        f"架构决策记录 `{rel_path}` 缺少非空 `# Title` 一级标题",
                        file=str(repo / rel_path),
                        line=1,
                        evidence=rel_path,
                        remediation=f"Add a non-empty `# {{Short title}}` top-level heading per {ADR_REF}.",
                        action_type="SYNC_SPEC_DOC",
                        reference_drawer=ADR_REF,
                    )
                )
    return findings


def _refresh_doc_sha_if_present(text: str, filename: str) -> str:
    m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text.replace("\r\n", "\n").replace("\r", "\n"), re.DOTALL)
    if not m:
        return text
    sha_key = "design_sha" if "design" in filename.lower() else "spec_sha"
    if not re.search(rf"(?m)^\s*{re.escape(sha_key)}\s*:", m.group(1)):
        return text
    spec_gate_path = SCRIPT_PATH.with_name("spec_gate.py")
    if spec_gate_path.is_file():
        try:
            gate = _load_module("spec_drift_spec_gate", spec_gate_path)
            fields, body = gate.parse_document(text)
            if sha_key in fields:
                fields.pop(sha_key, None)
                stamped = gate.render_document(fields, body)
                fields[sha_key] = gate.canonical_spec_digest(stamped)
                return gate.render_document(fields, body)
        except Exception:
            pass
    return text


def _unique_basename_rename_match(value: str, tracked: Mapping[str, str]) -> str | None:
    basename = Path(value.replace("\\", "/")).name
    if not basename or "." not in basename:
        return None
    matches = [name for name in tracked if Path(name).name == basename]
    return matches[0] if len(matches) == 1 else None


def _scan_repo(
    repo_name: str,
    repo: Path,
    docs: Sequence[Mapping[str, Any]],
    *,
    dev_root: Path | None = None,
    auto_fix: bool = False,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    stale: list[dict[str, Any]] = []
    compliance: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    auto_fixed: list[dict[str, Any]] = []
    ref, tracked, _ = _tracked_snapshot(repo)
    if not tracked:
        unsupported.append({"kind": "missing_main_snapshot", "repo": repo_name, "path": str(repo), "reason": "no readable git main snapshot"})
        return stale, compliance, unsupported, auto_fixed
    source_text = "\n".join(tracked.values())
    test_files = {name: text for name, text in tracked.items() if re.search(r"(?:test|tests|spec)", name, re.I)}
    test_text = "\n".join(test_files.values())
    docs_to_scan = [dict(d) for d in docs]
    for root_doc in ("CONTEXT.md", "docs/design-contract.md", "spec.md", "design.md"):
        if root_doc in tracked and not any(Path(str(item["path"])).name == Path(root_doc).name for item in docs_to_scan):
            docs_to_scan.append({"path": repo / root_doc, "text": tracked[root_doc], "filename": root_doc})
    wt_root = (dev_root / "worktrees") if dev_root is not None else None
    for doc in docs_to_scan:
        path = Path(str(doc["path"]))
        text = str(doc["text"])
        filename = str(doc.get("filename") or path.name)
        goal_name = str(doc.get("goal") or "")
        in_prog = bool(doc.get("in_progress_goal"))
        is_repo_contract_doc = filename in {"CONTEXT.md", "docs/design-contract.md"}
        goal_wts: list[Path] = []
        if goal_name and wt_root is not None and wt_root.is_dir():
            for child in wt_root.iterdir():
                if child.is_dir() and (child.name == goal_name or child.name.startswith(goal_name + "-")):
                    goal_wts.append(child)
        doc_modified = False
        for value, line in _candidate_paths(
            text,
            repo=repo,
            tracked=tracked,
            is_context_doc=(filename == "CONTEXT.md"),
            skip_deprecated_sections=is_repo_contract_doc,
        ):
            if value.startswith(("http", "python", "git", "bash")):
                continue
            if _resolve_reference(repo, value, tracked, goal_worktrees=goal_wts, in_progress_goal=in_prog) is None:
                renamed_target = _unique_basename_rename_match(value, tracked) if auto_fix else None
                if renamed_target and path.is_file() and value in text:
                    text = text.replace(value, renamed_target)
                    doc_modified = True
                    auto_fixed.append(
                        {
                            "repo": repo_name,
                            "file": str(path),
                            "line": line,
                            "old_path": value,
                            "new_path": renamed_target,
                            "applied": not dry_run,
                        }
                    )
                    continue
                stale.append(_finding(repo_name, "spec_staleness", "missing_referenced_path", f"规格文档 `{path.name}` 引用了不存在的路径 `{value}`", file=str(path), line=line, evidence=value, remediation="Update the specification to the renamed path or restore the documented module.", action_type="SYNC_SPEC_DOC"))
        if doc_modified and not dry_run and path.is_file():
            text = _refresh_doc_sha_if_present(text, filename)
            try:
                path.write_text(text, encoding="utf-8")
            except OSError:
                pass
        lines = text.splitlines()
        in_deprecated = False
        in_fence = False
        in_deprecated_contract_sec = False
        for idx, raw in enumerate(lines, 1):
            if re.match(r"^\s*(?:```|~~~)", raw):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            if not is_repo_contract_doc and re.search(r"deprecated test clauses? to (?:remove|rewrite)", raw, re.I):
                in_deprecated = True
                continue
            if in_deprecated and re.match(r"^\s*#{1,6}\s+", raw):
                in_deprecated = False
            if in_deprecated and raw.strip() and not raw.strip().startswith(("<!--", "---")):
                stale.append(_finding(repo_name, "spec_staleness", "deprecated_test_clause", f"交接文档 `{path.name}` 仍残留待迁移的旧测试断言条款", file=str(path), line=idx, evidence=raw.strip(), remediation="Remove or rewrite the clause after confirming the migrated main test contract.", action_type="SYNC_SPEC_DOC"))
                break
        in_fence = False
        for idx, raw in enumerate(lines, 1):
            if re.match(r"^\s*(?:```|~~~)", raw):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            if not re.match(r"^\s*(?:[-*+]\s*)?(?:\*\*)?(?:route|model|dependency|depends on)(?:\*\*)?\s*[:：]", raw, re.I):
                continue
            declared = re.split(r"[:：]", raw, maxsplit=1)[-1].strip().strip("` ")
            if not declared or len(declared) > 160:
                continue
            path_hit = _resolve_reference(repo, declared, tracked, goal_worktrees=goal_wts, in_progress_goal=in_prog)
            symbol = Path(declared).stem if "/" in declared else declared.split()[0]
            if path_hit is None and not re.search(rf"\b{re.escape(symbol)}\b", source_text):
                stale.append(_finding(repo_name, "spec_staleness", "stale_route_or_model", f"文档 `{path.name}` 声明的路由或模型 `{declared[:48]}` 在主线不存在", file=str(path), line=idx, evidence=raw.strip(), remediation="Synchronize the route/model declaration with the tracked implementation.", action_type="SYNC_SPEC_DOC"))
        in_fence = False
        for idx, raw in enumerate(lines, 1):
            if re.match(r"^\s*(?:```|~~~)", raw):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            hdr = re.match(r"^\s*#{1,6}\s+(.+)$", raw)
            if hdr:
                in_deprecated_contract_sec = bool(
                    is_repo_contract_doc
                    and re.search(r"deprecated\s+test\s+(?:assertions?|clauses?)|obsolete\s+test\s+manifest", hdr.group(1), re.I)
                )
                continue
            if in_deprecated_contract_sec:
                continue
            if not re.search(r"contract\s+tests?|tests?\s+contract|regression\s+gate", raw, re.I):
                continue
            paths = _candidate_paths(raw, repo=repo, tracked=tracked, is_context_doc=(filename == "CONTEXT.md"))
            if paths and all(_resolve_reference(repo, value, tracked, goal_worktrees=goal_wts, in_progress_goal=in_prog) is None for value, _ in paths):
                compliance.append(_finding(repo_name, "code_compliance", "missing_contract_test", f"契约测试文件 `{paths[0][0]}` 尚未进入主线测试树", file=str(path), line=idx, evidence=raw.strip(), remediation="Add the named contract test to the main test tree or correct the specification.", action_type="FIX_CODE_BUG"))
            elif not paths and re.search(r"(?:required|must|missing|add)", raw, re.I) and not test_files:
                compliance.append(_finding(repo_name, "code_compliance", "missing_contract_test", f"规格 `{path.name}` 要求契约测试但仓库尚无跟踪测试文件", file=str(path), line=idx, evidence=raw.strip(), remediation="Add a tracked contract test covering the declared behavior.", action_type="FIX_CODE_BUG"))
        if re.search(r"negative\s+assert|negative\s+path|invalid\s+input|permission[- ]denied|rejection\s+case", text, re.I):
            if not test_text or not re.search(r"assert(?:Raises|Throws|False|Not)|#expect\s*\(\s*throws|negative|invalid|reject|error", test_text, re.I):
                line = next((idx for idx, raw in enumerate(lines, 1) if re.search(r"negative\s+assert|negative\s+path|invalid\s+input|permission[- ]denied|rejection\s+case", raw, re.I)), 1)
                compliance.append(_finding(repo_name, "code_compliance", "missing_negative_assertion", f"规格 `{path.name}` 第 {line} 行声明的负向断言在主线测试中缺失", file=str(path), line=line, evidence=lines[line - 1].strip(), remediation="Add an assertion for rejection, invalid input, permission denial, or the documented error contract.", action_type="FIX_CODE_BUG"))
        if re.search(r"geometry|screenshot|pixel|design[_ -]?contract|clipping", text, re.I):
            if not re.search(r"geometry|screenshot|pixel|design[_ -]?contract|clipping", test_text, re.I):
                line = next((idx for idx, raw in enumerate(lines, 1) if re.search(r"geometry|screenshot|pixel|design[_ -]?contract|clipping", raw, re.I)), 1)
                compliance.append(_finding(repo_name, "code_compliance", "missing_ui_geometry_contract", f"规格 `{path.name}` 第 {line} 行声明的几何/截图门禁在主线测试中缺失", file=str(path), line=line, evidence=lines[line - 1].strip(), remediation="Add a deterministic geometry/screenshot contract check and keep it in the main test tree.", action_type="FIX_CODE_BUG"))
    swift_files = {name: text for name, text in tracked.items() if name.endswith(".swift") and not _is_test_source(name)}
    if swift_files and any(re.search(r"macOS|iOS|Navigation|bottom.?dock|root.?shell|AT-011", str(d["text"]), re.I) for d in docs_to_scan):
        if ARCH_AUDIT_PATH.is_file():
            try:
                auditor = _load_module("spec_drift_arch_audit", ARCH_AUDIT_PATH)
                for name, text in swift_files.items():
                    for issue in auditor.audit_source(text, name):
                        if issue.get("rule_id") == "AT-011":
                            compliance.append(_finding(repo_name, "code_compliance", "AT-011", f"`{name}` 中 macOS 与 iOS 导航壳层未分离", file=name, line=int(issue.get("line") or 1), evidence=str(issue.get("title") or "AT-011"), remediation=str(issue.get("remediation") or "Split macOS and iOS navigation chrome."), action_type="FIX_CODE_BUG"))
            except (OSError, RuntimeError, TypeError, ValueError) as exc:
                unsupported.append({"kind": "architecture_audit_unavailable", "repo": repo_name, "reason": str(exc)})
        else:
            unsupported.append({"kind": "architecture_audit_unavailable", "repo": repo_name, "reason": "audit_arch_testing.py is not present"})
    stale.extend(_scan_tech_context_and_adrs(repo_name, repo, tracked))
    return stale, compliance, unsupported, auto_fixed


def scan(
    *,
    dev_root: Path | str | None = None,
    handoff_root: Path | str | None = None,
    repos: Sequence[str] | str | None = None,
    fixture_root: Path | str | None = None,
    auto_fix: bool = False,
    dry_run: bool = False,
    live_probe: bool | None = None,
) -> dict[str, Any]:
    default_dev = (Path.home() / "Development").expanduser()
    if fixture_root is not None:
        base = Path(fixture_root).expanduser()
        dev = Path(dev_root).expanduser() if dev_root else base
        handoff = Path(handoff_root).expanduser() if handoff_root else base / "handoff"
        use_live_probe = bool(live_probe) if live_probe is not None else False
    else:
        dev = Path(dev_root or default_dev).expanduser()
        handoff = Path(handoff_root or (dev / "handoff")).expanduser()
        use_live_probe = (dev.resolve() == default_dev.resolve()) if live_probe is None else bool(live_probe)
    repo_names = _parse_repos(repos)
    docs_by_repo, unsupported, skipped_historical = _doc_records(
        handoff,
        repo_names,
        dev_root=dev,
        live_probe=use_live_probe,
    )
    stale: list[dict[str, Any]] = []
    compliance: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    auto_fixed: list[dict[str, Any]] = []
    for name in repo_names:
        repo = dev / name
        if not repo.is_dir():
            missing.append({"repo": name, "path": str(repo), "reason": "repository directory is missing"})
            continue
        old_stale, old_compliance, old_unsupported, old_fixed = _scan_repo(
            name,
            repo,
            docs_by_repo.get(name, ()),
            dev_root=dev,
            auto_fix=auto_fix,
            dry_run=dry_run,
        )
        stale.extend(old_stale)
        compliance.extend(old_compliance)
        unsupported.extend(old_unsupported)
        auto_fixed.extend(old_fixed)
    findings = stale + compliance
    fingerprint_rows = [
        (f["id"], f["repo"], f["direction"], f["code"], f["file"], f["line"], f["evidence"])
        for f in findings
    ]
    fingerprint = hashlib.sha256(json.dumps(fingerprint_rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    non_benign_unsupported = [u for u in unsupported if u.get("kind") != "unassociated_handoff"]
    return {
        "ok": True,
        "loop_id": LOOP_ID,
        "dev_root": str(dev),
        "handoff_root": str(handoff),
        "repos": list(repo_names),
        "spec_stale_findings": stale,
        "code_compliance_findings": compliance,
        "findings": findings,
        "auto_fixed": auto_fixed,
        "skipped_historical_handoffs_count": len(skipped_historical),
        "missing_repositories": missing,
        "unsupported": unsupported,
        "scan_status": "degraded" if missing or non_benign_unsupported else "clean" if not findings else "drift",
        "clean": not findings and not missing and not non_benign_unsupported,
        "has_delta": bool(findings),
        "delta_count": len(findings),
        "watermark": f"{LOOP_ID}:{fingerprint}",
        "fingerprint": fingerprint,
    }


def _prob(value: Any, field: str = "noul") -> float | None:
    if isinstance(value, Mapping):
        value = value.get(field, value.get("value"))
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and 0 <= result <= 1 else None


def _fallback_for(finding: Mapping[str, Any]) -> tuple[bool, str, str]:
    action = str(finding.get("action_type") or "FIX_CODE_BUG")
    return True, "SPEC_OUTDATED_SYNC_DOC" if action == "SYNC_SPEC_DOC" else "CODE_VIOLATES_SPEC_BUG", action


def _mock_for(mock: Any, finding: Mapping[str, Any], index: int) -> Any:
    if isinstance(mock, list):
        return mock[index] if index < len(mock) else None
    if not isinstance(mock, Mapping) or "answers" in mock:
        return mock
    for key in (str(finding.get("id")), str(index + 1), str(finding.get("code")), str(finding.get("repo"))):
        if key in mock:
            return mock[key]
    return mock if any(k in mock for k in ("drift_classification", "severity_confidence", "confidence")) else None


def _mock_entries(mock: Any, findings: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    if isinstance(mock, Mapping) and ("answers" in mock or any(key in mock for key in ("drift_classification", "classification", "choice"))):
        if len(findings) != 1:
            raise ValueError("mock_jev_json requires one keyed answer per finding")
        entries = [mock]
    elif isinstance(mock, list):
        if len(mock) != len(findings):
            raise ValueError("mock_jev_json list must contain exactly one answer per finding")
        entries = mock
    elif isinstance(mock, Mapping):
        expected = [str(finding.get("id")) for finding in findings]
        if set(mock) != set(expected):
            raise ValueError("mock_jev_json keys must exactly match finding ids")
        entries = [mock[key] for key in expected]
    else:
        raise ValueError("mock_jev_json must be a JSON object or list")
    validated: list[Mapping[str, Any]] = []
    choices = {"SPEC_OUTDATED_SYNC_DOC", "CODE_VIOLATES_SPEC_BUG", "BENIGN_NOISE"}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("each Jev mock answer must be an object")
        answers = entry.get("answers", entry)
        if not isinstance(answers, Mapping):
            raise ValueError("each Jev mock answer requires an answers object")
        raw_choice = answers.get("drift_classification", answers.get("classification", answers.get("choice")))
        if isinstance(raw_choice, Mapping):
            raw_choice = raw_choice.get("choice")
        confidence = _prob(answers.get("severity_confidence"))
        if confidence is None:
            confidence = _prob(answers.get("severity", answers.get("confidence", answers.get("noul"))))
        if str(raw_choice) not in choices or confidence is None:
            raise ValueError("each Jev mock answer requires a valid choice and companion noul confidence")
        validated.append({"choice": str(raw_choice), "confidence": confidence})
    return validated


def triage_findings(findings: Sequence[Mapping[str, Any]], *, mock_jev_json: Any = None, jev_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    if not findings:
        return {"actionable": False, "actionable_findings": [], "decisions": [], "decision_source": "layer0_clean"}
    mock_supplied = mock_jev_json is not None
    supplied_mock: Any = None
    mock_answers: list[Mapping[str, Any]] | None = None
    if mock_supplied:
        try:
            supplied_mock = _json_value(mock_jev_json)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("mock_jev_json is invalid JSON") from exc
        mock_answers = _mock_entries(supplied_mock, findings)
    questions = {
        "drift_classification": {"type": "choice", "instructions": "Classify this deterministic drift finding.", "criteria": {"SPEC_OUTDATED_SYNC_DOC": "The handoff is stale and should be synchronized.", "CODE_VIOLATES_SPEC_BUG": "Main code or tests violate the declared contract.", "BENIGN_NOISE": "This is harmless noise and should not wake delivery."}},
        "severity_confidence": {"type": "noul", "instructions": "Confidence from 0.0 to 1.0 in the classification."},
    }
    decide = jev_fn or _load_module("spec_drift_jev", JEV_PATH).jev_decide
    decisions: list[dict[str, Any]] = []
    actionable: list[dict[str, Any]] = []
    for index, finding in enumerate(findings):
        if finding.get("code") == "AT-011" and _is_test_source(str(finding.get("file") or "")):
            decisions.append({"finding_id": finding.get("id"), "classification": "BENIGN_NOISE", "confidence": 1.0, "action_type": "NONE", "actionable": False, "decision_source": "layer0_test_stub"})
            continue
        fallback_actionable, fallback_class, fallback_action = _fallback_for(finding)
        source = "deterministic_fallback_unavailable"
        choice = fallback_class
        confidence: float | None = None
        if mock_answers is not None:
            choice = str(mock_answers[index]["choice"])
            confidence = float(mock_answers[index]["confidence"])
            source = "mock_jev"
        else:
            response = decide(state={"finding": {k: finding.get(k) for k in ("id", "repo", "direction", "code", "file", "line")}}, questions=questions, agent_role="team-lead", goal_id=f"{LOOP_ID}-{finding.get('id')}", timeout_sec=1.5, falcon_only=True, mock_response=None)
            if isinstance(response, Mapping) and not response.get("fallback_reason"):
                answers = response.get("answers", response)
                if isinstance(answers, Mapping):
                    raw_choice = answers.get("drift_classification", answers.get("classification", answers.get("choice")))
                    if isinstance(raw_choice, Mapping):
                        raw_choice = raw_choice.get("choice")
                    confidence = _prob(answers.get("severity_confidence"))
                    if confidence is None:
                        confidence = _prob(answers.get("severity", answers.get("confidence", answers.get("noul"))))
                    if str(raw_choice) in {"SPEC_OUTDATED_SYNC_DOC", "CODE_VIOLATES_SPEC_BUG", "BENIGN_NOISE"} and confidence is not None:
                        choice = str(raw_choice)
                        source = "jev_high_confidence" if confidence > 0.70 else "jev_grey_zone_fallback" if confidence >= 0.30 else "jev_low_confidence_reject"
        if choice == "BENIGN_NOISE":
            is_actionable = False if mock_answers is not None or (confidence is not None and confidence >= 0.40) else fallback_actionable
            action = "NONE" if not is_actionable else fallback_action
        elif confidence is not None and confidence < 0.30:
            is_actionable, choice, action = False, "BENIGN_NOISE", "NONE"
        elif confidence is not None and confidence > 0.70:
            is_actionable = True
            action = "SYNC_SPEC_DOC" if choice == "SPEC_OUTDATED_SYNC_DOC" else "FIX_CODE_BUG"
        else:
            is_actionable, choice, action = fallback_actionable, fallback_class, fallback_action
            source = "deterministic_fallback_grey" if confidence is not None else source
        decision = {"finding_id": finding.get("id"), "classification": choice, "confidence": confidence, "action_type": action, "actionable": is_actionable, "decision_source": source}
        decisions.append(decision)
        if is_actionable:
            actionable.append({**dict(finding), "classification": choice, "confidence": confidence, "action_type": action})
    return {"actionable": bool(actionable), "actionable_findings": actionable, "decisions": decisions, "decision_source": "mock" if mock_answers is not None else "mixed"}


def _sanitize_human_zone_token(raw: str) -> str:
    cleaned = re.sub(
        r"(?<![A-Za-z0-9_-])(?:S(?:1[0-2]|[1-9])|M[1-5]|EV-\d{1,4}|DC-\d{1,4}|H[1-5]|R10|V[1-5])(?![A-Za-z0-9_-])",
        "契约项",
        str(raw or ""),
    )
    cleaned = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "", cleaned)
    cleaned = re.sub(r"(?<![A-Za-z0-9_-])[0-9a-f]{7,40}(?![A-Za-z0-9_-])", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _format_drift_item(finding: Mapping[str, Any]) -> dict[str, str]:
    verb = "同步规格文档" if finding.get("action_type") == "SYNC_SPEC_DOC" else "修复主线契约实现"
    repo = _sanitize_human_zone_token(str(finding.get("repo") or "repo"))
    file_label = _sanitize_human_zone_token(Path(str(finding.get("file") or "spec.md")).name)
    line_no = int(finding.get("line") or 1)
    evidence = _sanitize_human_zone_token(str(finding.get("evidence") or ""))[:42]
    title = _sanitize_human_zone_token(str(finding.get("title") or "消除规格与代码漂移"))[:72]
    target_detail = f"{repo} `{file_label}:{line_no}`" + (f"（`{evidence}`）" if evidence else "")
    return {"what": f"{verb} {target_detail}", "why": title}


def _issue_payload(report: Mapping[str, Any], verdict: Mapping[str, Any], *, target_date: date) -> dict[str, Any]:
    issue_brief = _load_module("spec_drift_issue_brief", ISSUE_BRIEF_PATH)
    findings = list(verdict.get("actionable_findings") or [])
    actionable_stale = [finding for finding in findings if finding.get("action_type") == "SYNC_SPEC_DOC"]
    actionable_compliance = [finding for finding in findings if finding.get("action_type") == "FIX_CODE_BUG"]
    items: list[dict[str, str]] = []
    seen_whats: set[str] = set()
    for finding in findings:
        entry = _format_drift_item(finding)
        if entry["what"] in seen_whats:
            continue
        seen_whats.add(entry["what"])
        items.append(entry)
        if len(items) >= 6:
            break
    if not items:
        items = [{"what": "复核本次规格与代码巡检结果", "why": "保持产品契约与主线实现一致"}]
    summary = f"检测到 {len(findings)} 项规格与主线实现漂移，已按具体文档行号或契约模块分流。" if findings else "本次规格与主线实现巡检未发现可交付漂移。"
    actionable_ids = {str(finding.get("id")) for finding in findings}
    markdown = issue_brief.render_dual_zone_issue(tldr=summary, items=items, cursor=f"{LOOP_ID}-{report.get('fingerprint')}", ai_payload={"loop_id": LOOP_ID, "watermark": report.get("watermark"), "spec_stale_findings": actionable_stale, "code_compliance_findings": actionable_compliance, "auto_fixed": report.get("auto_fixed"), "triage": [decision for decision in verdict.get("decisions", []) if str(decision.get("finding_id")) in actionable_ids], "missing_repositories": report.get("missing_repositories"), "unsupported": report.get("unsupported")})
    checked = issue_brief.verify_dual_zone_issue(markdown)
    if not checked.get("ok"):
        raise ValueError(f"issue-brief verification failed: {checked.get('violations')}")
    date_str = target_date.isoformat()
    return {"title": f"[P3 / Priority 3][Spec-Code Drift] {date_str} 规格与代码一致性巡检清单", "priority": "medium", "status": "todo", "assignee_email": "lee@multica.local", "cursor": f"{LOOP_ID}-{report.get('fingerprint')}", "markdown": markdown, "dual_zone_ok": True}


def loop_check(
    *,
    dev_root: Path | str | None = None,
    handoff_root: Path | str | None = None,
    repos: Sequence[str] | str | None = None,
    fixture_root: Path | str | None = None,
    mock_jev_json: Any = None,
    jev_fn: Callable[..., Any] | None = None,
    target_date: date | None = None,
    auto_fix: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    report = scan(
        dev_root=dev_root,
        handoff_root=handoff_root,
        repos=repos,
        fixture_root=fixture_root,
        auto_fix=auto_fix,
        dry_run=dry_run,
    )
    verdict = triage_findings(report["findings"], mock_jev_json=mock_jev_json, jev_fn=jev_fn)
    severity = "high" if any(str(f.get("code")) in SEVERITY_HIGH for f in verdict.get("actionable_findings", [])) else "medium" if verdict.get("actionable_findings") else "low"
    date_str = (target_date or date.today()).isoformat()
    result = {
        **report,
        "date": date_str,
        "cursor": f"{LOOP_ID}-{report.get('fingerprint')}",
        "title": f"[P3 / Priority 3][Spec-Code Drift] {date_str} 规格与代码一致性巡检清单",
        "actionable": bool(verdict["actionable"]),
        "severity": severity,
        "jev": verdict,
        "summary": (
            f"巡检不完整：存在 {len(report['missing_repositories']) + len([u for u in report['unsupported'] if u.get('kind') != 'unassociated_handoff'])} 个仓库或工具诊断，未将缺口判定为干净。"
            if report.get("scan_status") == "degraded"
            else f"发现 {len(report['findings'])} 项规格与代码漂移。" if report["findings"] else "未发现规格与代码漂移。"
        ),
        "items": [],
        "dual_zone_markdown": "",
        "alert_issue": None,
    }
    seen_items: set[str] = set()
    for item in verdict.get("actionable_findings", []):
        entry = _format_drift_item(item)
        if entry["what"] in seen_items:
            continue
        seen_items.add(entry["what"])
        result["items"].append(entry)
        if len(result["items"]) >= 6:
            break
    if verdict["actionable"]:
        issue = _issue_payload(report, verdict, target_date=target_date or date.today())
        result["dual_zone_markdown"] = issue["markdown"]
        result["alert_issue"] = issue
    return result


def build_flow_map(cases_file: Path = DEFAULT_EVAL_CASES_FILE) -> dict[str, Any]:
    doc = json.loads(cases_file.read_text(encoding="utf-8")) if cases_file.is_file() else {"active_cases": []}
    active = doc.get("active_cases", []) if isinstance(doc.get("active_cases"), list) else []
    ref_dir = SKILL_DIR / "references"
    ref_line_counts = {
        path.relative_to(SKILL_DIR).as_posix(): len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted(ref_dir.glob("*.md"))
    }
    l0_lines = len((SKILL_DIR / "SKILL.md").read_text(encoding="utf-8").splitlines()) if (SKILL_DIR / "SKILL.md").is_file() else 0
    all_l1_within = all(lines <= L1_REF_MAX_LINES for lines in ref_line_counts.values())
    all_within_budget = (l0_lines <= L0_MAX_LINES) and all_l1_within and (len(active) <= MAX_ACTIVE_CASES)
    return {
        "ok": all_within_budget,
        "skill": "codebase-design",
        "architecture_ref": "skills/codebase-design/SKILL.md",
        "entry_a_phase0_lock": {
            "A1_spec_gate": "python3 skills/codebase-design/scripts/spec_gate.py {push,checkpoint,pop,status,stamp,verify-lock}",
            "A2_phase0_reference": PHASE0_REF,
            "A3_deepening_and_twice": [DEEPENING_REF, DESIGN_TWICE_REF],
        },
        "shared_tiers": {
            "tier_1_json_drawer": {
                "file": "skills/codebase-design/references/eval-cases.json",
                "active_case_count": len(active),
                "active_case_ids": [c.get("id") for c in active if isinstance(c, dict)],
            },
            "tier_2_l1_docs_line_counts": ref_line_counts,
            "tier_2_reference_drawers": list(DRAWER_REFS),
            "tier_3_executable_gates": [
                "skills/codebase-design/scripts/spec_code_drift_patrol.py",
                "skills/codebase-design/scripts/spec_gate.py",
            ],
        },
        "entry_b_drift_patrol": {
            "B1_scan": "python3 skills/codebase-design/scripts/spec_code_drift_patrol.py scan --repos <csv>",
            "B2_loop_check": "python3 skills/codebase-design/scripts/spec_code_drift_patrol.py loop-check --repos <csv>",
            "B3_context_and_adr_refs": [CONTEXT_REF, ADR_REF],
        },
        "anti_explosion_valves": {
            "valve_1_zero_token_drift_and_cas_gates": True,
            "valve_2_self_disclosing_drawer_pointers": list(DRAWER_REFS),
            "valve_3_top_k_and_line_caps": {
                "l0_doc_lines": l0_lines,
                "l0_doc_max_lines": L0_MAX_LINES,
                "l1_doc_max_lines": L1_REF_MAX_LINES,
                "active_cases_cap": MAX_ACTIVE_CASES,
            },
            "valve_4_one_in_one_out_compaction": True,
            "all_l1_docs_within_budget": all_within_budget,
        },
    }


def _parser() -> argparse.ArgumentParser:
    parser = _SelfDisclosingParser(description="Loop 4 deterministic spec/code drift patrol")
    parser.add_argument("--flow-map", action="store_true", help="emit drawer inventory and anti-explosion budget health JSON")
    sub = parser.add_subparsers(dest="command", required=False, parser_class=_SelfDisclosingParser)
    sub.add_parser("flow-map")
    for name in ("scan", "collect", "loop-check"):
        p = sub.add_parser(name)
        p.add_argument("--dev-root", type=Path, default=None)
        p.add_argument("--handoff-root", type=Path, default=None)
        p.add_argument("--fixture-root", type=Path, default=None)
        p.add_argument("--repos", default=None, help="comma-separated repository names")
        p.add_argument("--auto-fix", action="store_true", default=False)
        p.add_argument("--no-auto-fix", dest="auto_fix", action="store_false")
        p.add_argument("--mock-jev-json", default=None)
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--flow-map", action="store_true", help="emit drawer inventory and anti-explosion budget health JSON")
        p.add_argument("--json", action="store_true", help="emit JSON (the CLI is JSON by default)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    args = parser.parse_args(raw_argv)
    if getattr(args, "flow_map", False) or args.command == "flow-map":
        payload = build_flow_map()
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if payload.get("ok") else 1
    if not args.command:
        parser.error("the following arguments are required: command (scan, collect, loop-check, or --flow-map)")
    if args.command == "scan":
        result = scan(
            dev_root=args.dev_root,
            handoff_root=args.handoff_root,
            repos=args.repos,
            fixture_root=args.fixture_root,
            auto_fix=args.auto_fix,
            dry_run=args.dry_run,
        )
    else:
        result = loop_check(
            dev_root=args.dev_root,
            handoff_root=args.handoff_root,
            repos=args.repos,
            fixture_root=args.fixture_root,
            mock_jev_json=args.mock_jev_json,
            auto_fix=args.auto_fix,
            dry_run=args.dry_run,
        )
    if result.get("findings"):
        drawers = sorted({str(f.get("reference_drawer")) for f in result["findings"] if f.get("reference_drawer")})
        if drawers:
            sys.stderr.write(
                f"[codebase-design:spec_code_drift_patrol] {len(result['findings'])} drift finding(s) detected.\n"
                f"  Reference: {' · '.join(drawers)}\n"
            )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
