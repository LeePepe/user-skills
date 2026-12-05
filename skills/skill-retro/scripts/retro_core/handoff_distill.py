"""Full-coverage Layer-0 classification; only stdout previews are bounded."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import shutil
import time

from skill_runtime.cli_contract import redact_payload, redact_text
from skill_runtime.fs_guard import atomic_write_json

DEFAULT_ARCHIVE_DIR = Path("~/Development/worktree-archives/handoff-tier-c")
ARCHIVE_MIN_IDLE_SECONDS = 24 * 3600.0
_ACTIVE_STATES = frozenset({
    "active", "ready", "in_progress", "in_review", "running", "dispatched", "pending",
    "blocked", "paused", "queued", "starting", "进行中", "待执行", "阻塞",
})
_ACTIVE_LEDGER_RE = re.compile(
    r"(?i)\b(?:active|ready|in_progress|in_review|running|dispatched|pending|blocked|paused|queued|starting)\b|进行中|待执行|阻塞"
)
_GOAL_STATE_RE = re.compile(
    r"(?im)^[\s>*-]*(?:\*\*)?(?:goal[ _-])?(?:state|status)(?:\*\*)?"
    r"[\s*`]*[:=][\s*`]*([\w-]+)"
)
_TERMINAL_GOAL_RE = re.compile(
    r"(?i)\bEVT=GOAL_(?:DONE|COMPLETE|COMPLETED|CANCELLED|CANCELED|SUPERSEDED|ARCHIVED)\b"
)

TIER_ALIASES = {
    "tier_a": "tier_a_design_arch",
    "tier_b": "tier_b_friction",
    "tier_c": "tier_c_smooth_or_empty",
}
QUADRANT_LOOPS = {"experience": [3, 4], "skill": [1], "tool_shared": [2, 5], "harness": [1, 6, 7]}
_FRICTION = re.compile(
    r"\b(?:REVIEW_FAIL|HOT_APPEND|RULING|TASK_BLOCKED|INPUT_BLOCKED|BLOCKED|CHANGES_REQUESTED|FAIL|FIX)\b"
)
_ZERO_AFTER = re.compile(r"^[`*\s]*(?:[:=|×x][`*\s]*)?0(?:\.0+)?(?![\w.])")
_ZERO_BEFORE = re.compile(r"(?<![\w.])0(?:\.0+)?\s*(?:[x×]\s*)?[`*]*$")
_ARCH_HEADING = re.compile(r"^#{1,6}\s+.*(?:\b(?:ADR|architecture|architectural)\b|架构)", re.I | re.M)
_OPTION_MATRIX_RE = re.compile(
    r"(?:(?:\bOption|\bPlan|\bApproach|方向|方案|备选)\s*[A-D1-3]\b.*(?:\bOption|\bPlan|\bApproach|方向|方案|备选)\s*[B-D2-4]\b)"
    r"|(?:^\s*\|[^\n]*(?:\btrade[- ]?offs?\b|\bpros?\b[^\n]*\bcons?\b|优缺点|取舍|对比|选型|维度)[^\n]*\|\s*$)",
    re.I | re.M | re.S,
)
_EXPLICIT_RULING_RE = re.compile(
    r"(?:\b(?:Redlines?|Hard\s+Guardrails?|Iron\s+Laws?|Crystallization)\b|铁律|拍板|演进方向|定死|以后都按)"
    r"|(?:^#{1,6}\s+.*(?:严禁|红线|守则|边界|Contract|Guardrail|Invariants?))",
    re.I | re.M,
)
_CONVERGED_CONTRACT_RE = re.compile(
    r"^#{1,6}\s+.*(?:\b(?:Converged\s+Contract|Architectural\s+Contract|Design\s+Decision|Trade[- ]?offs?|Comparison\s+Matrix|Decision\s+Matrix)\b|收敛契约|架构契约|方案选型|决策矩阵)",
    re.I | re.M,
)
_QUADRANT_HINTS = {
    "experience": re.compile(r"\b(?:product|ux|ui|cognitive|experience)\b|产品|认知|体验|审美", re.I),
    "skill": re.compile(r"skills/|references/|\b(?:skill|workflow)\b|技能|工作流", re.I),
    "tool_shared": re.compile(r"shared-[\w-]+|\b(?:Falcon|Jev|benchmark)\b|题库", re.I),
    "harness": re.compile(r"scripts/|\bverify\b|repo-kit|apple-qa-explorer|model.routing|模型路由|静态门禁|探针", re.I),
}
_RECEIPT_SUFFIXES = {".md", ".txt", ".json", ".jsonl", ".log"}
_PREVIEW_LIMIT = 3


def friction_signals(text: str) -> list[str]:
    found = set()
    for match in _FRICTION.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        before = text[start:match.start()]
        after = text[match.end():end if end >= 0 else len(text)]
        if _ZERO_BEFORE.search(before) or _ZERO_AFTER.match(after):
            continue
        found.add(match.group())
    return sorted(found)


def _text(path: Path) -> str:
    # Read entire evidence files: size caps would silently turn full coverage into sampling.
    return path.read_text(encoding="utf-8", errors="replace")


def _positive_crystallization_signals(texts: dict[str, str]) -> list[str]:
    """Detect positive co-creation crystallization signals across spec, design, briefs, and receipts."""
    signals: list[str] = []
    candidate_texts = [
        value
        for key, value in texts.items()
        if key in {"spec.md", "design.md"}
        or key.startswith("briefs/")
        or (key.startswith("receipts/") and key.lower().endswith(".md"))
    ]
    if not candidate_texts:
        return signals
    combined = "\n".join(candidate_texts)
    if _OPTION_MATRIX_RE.search(combined):
        signals.append("option_tradeoff_matrix")
    if _EXPLICIT_RULING_RE.search(combined):
        signals.append("explicit_ruling_or_redline")
    if _CONVERGED_CONTRACT_RE.search(combined):
        signals.append("converged_architectural_contract")
    if signals:
        signals.insert(0, "positive_co_creation_crystallization")
    return signals


def _classify(goal: Path) -> dict:
    files = {path.name: path for path in goal.iterdir()}
    texts = {name: _text(files[name]) for name in ("spec.md", "design.md", "ledger.md")
             if name in files and files[name].is_file()}
    briefs = files.get("briefs")
    brief_files = sorted(briefs.glob("*.md")) if briefs and briefs.is_dir() else []
    architecture = []
    if "design.md" in texts:
        architecture.append("design.md")
    if len(brief_files) >= 3:
        architecture.append("briefs>=3")
    for path in brief_files:
        texts[path.relative_to(goal).as_posix()] = _text(path)
    friction = friction_signals(texts.get("ledger.md", ""))
    receipts = files.get("receipts")
    # Friction needs one witness; quadrant projection and positive crystallization need every Markdown receipt,
    # even after a ledger/earlier receipt has already established the friction tier.
    if receipts and receipts.is_dir():
        for path in sorted(receipts.rglob("*.[mM][dD]")):
            if path.is_file():
                content = _text(path)
                texts[path.relative_to(goal).as_posix()] = content
                if not friction:
                    friction = friction_signals(content)
        if not friction:
            for path in sorted(receipts.rglob("*")):
                if path.suffix.lower() in _RECEIPT_SUFFIXES - {".md"} and path.is_file():
                    content = _text(path)
                    friction = friction_signals(content)
                    if friction:
                        texts[path.relative_to(goal).as_posix()] = content
                        break
    if any(_ARCH_HEADING.search(value) for key, value in texts.items()
           if key == "spec.md" or key.startswith("briefs/") or (key.startswith("receipts/") and key.lower().endswith(".md"))):
        architecture.append("architecture_or_ADR_section")
    for sig in _positive_crystallization_signals(texts):
        if sig not in architecture:
            architecture.append(sig)
    tier = "tier_a" if architecture else "tier_b" if friction else "tier_c"
    quadrants = []
    if tier != "tier_c":
        corpus = goal.name + "\n" + "\n".join(f"{key}\n{value}" for key, value in texts.items())
        quadrants = [key for key, pattern in _QUADRANT_HINTS.items()
                     if pattern.search(corpus) or (key == "experience" and "design.md" in texts)]
        # Unlabelled rulings still carry a cognitive/experience distillation candidate.
        if not quadrants:
            quadrants = ["experience"]
    return {
        "goal": goal.name, "domain": goal.name.split("-", 1)[0],
        "tier": tier, "tier_alias": TIER_ALIASES[tier],
        "architecture_signals": architecture, "friction_signals": friction,
        "quadrants": quadrants,
        "watermark_status": "tier_c_ready_to_archive" if tier == "tier_c" else "tier_ab_queued",
    }


def _previous_statuses(path: Path | None) -> dict[str, str]:
    if path is None or not path.exists():
        return {}
    previous = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(previous, dict) or previous.get("schema_version") != 1:
        raise ValueError("existing watermark ledger must have schema_version=1")
    entries = previous.get("entries", [])
    if not isinstance(entries, list) or not all(isinstance(item, dict) and "goal" in item for item in entries):
        raise ValueError("existing watermark ledger entries must be an array of goal records")
    return {item["goal"]: item.get("watermark_status", "") for item in entries}


def _tier_counts(entries: list[dict]) -> dict[str, int]:
    counts = Counter(item["tier"] for item in entries)
    return {key: counts[tier] for tier, alias in TIER_ALIASES.items() for key in (tier, alias)}


def _candidate(entry: dict) -> dict:
    return {key: entry[key] for key in ("goal", "tier")}


def _goal_last_modified_epoch(goal: Path) -> float:
    mtimes = [goal.stat().st_mtime]
    for child in goal.rglob("*"):
        mtimes.append(child.lstat().st_mtime)
    return max(mtimes)


def _is_goal_in_progress(goal: Path) -> bool:
    ledger_path = goal / "ledger.md"
    text = _text(ledger_path) if ledger_path.is_file() else ""
    for name in ("ledger.md", "spec.md"):
        path = goal / name
        source = text if name == "ledger.md" else _text(path) if path.is_file() else ""
        states = _GOAL_STATE_RE.findall(source)
        if states and states[-1].lower().replace("-", "_") in _ACTIVE_STATES:
            return True
    queue_path = goal / "queue.json"
    if queue_path.is_file():
        queue = json.loads(_text(queue_path))
        if not isinstance(queue, dict):
            return True
        if str(queue.get("status") or "").lower().replace("-", "_") in _ACTIVE_STATES:
            return True
    # A task receipt or EVT=DONE closes a task, never the whole goal.
    if _TERMINAL_GOAL_RE.search(text):
        return False
    return bool(_ACTIVE_LEDGER_RE.search(text))


def _safe_archive_goal_dir(goal: Path, dest_root: Path) -> Path:
    dest_root.mkdir(parents=True, exist_ok=True)
    candidate = dest_root / goal.name
    if candidate.exists() or candidate.is_symlink():
        suffix = 1
        while (dest_root / f"{goal.name}-{suffix}").exists() or (dest_root / f"{goal.name}-{suffix}").is_symlink():
            suffix += 1
        candidate = dest_root / f"{goal.name}-{suffix}"
    shutil.move(str(goal), str(candidate))
    return candidate


def handoff_distill(
    handoff_root: Path,
    *,
    domain: str | None = None,
    batch_size: int = 20,
    write_ledger: Path | None = None,
    archive_tier_c: bool = False,
    archive_dir: Path | str | None = None,
    min_idle_hours: float = 24.0,
) -> dict:
    if batch_size < 1:
        raise ValueError("batch-size must be positive")
    if not 24.0 <= float(min_idle_hours) < float("inf"):
        raise ValueError("min-idle-hours must be finite and at least 24")
    root = handoff_root.expanduser()
    if not root.is_dir():
        raise ValueError("handoff-root must be an existing directory")
    target = write_ledger.expanduser() if write_ledger else None
    previous = _previous_statuses(target)
    goals = sorted(path for path in root.iterdir()
                   if not path.name.startswith((".", "_")) and path.name != "briefs" and path.is_dir() and not path.is_symlink())
    entries = []
    goal_by_name: dict[str, Path] = {}
    for goal in goals:
        goal_by_name[goal.name] = goal
        entry = _classify(goal)
        if previous.get(goal.name) == "distilled":
            entry["watermark_status"] = "distilled"
        entries.append(entry)
    resolved_archive_dir = Path(archive_dir or DEFAULT_ARCHIVE_DIR).expanduser().resolve()
    if archive_tier_c and resolved_archive_dir.is_relative_to(root.resolve()):
        raise ValueError("archive-dir must be outside handoff-root")
    min_idle_sec = float(min_idle_hours) * 3600.0
    archived_dirs: list[str] = []
    skipped_active_dirs: list[str] = []
    unlinked_symlinks: list[str] = []
    if archive_tier_c:
        for sym in sorted(path for path in root.iterdir() if path.is_symlink()):
            try:
                raw_target = sym.readlink()
                resolved_target = sym.resolve()
                tier_c_target = "handoff-tier-c" in raw_target.parts or resolved_target.is_relative_to(resolved_archive_dir)
            except (OSError, RuntimeError):
                tier_c_target = False
                resolved_target = None
            if not sym.exists() or tier_c_target:
                try:
                    sym.unlink()
                    unlinked_symlinks.append(sym.name)
                except OSError:
                    pass
        now_epoch = time.time()
        for entry in entries:
            if entry["watermark_status"] != "tier_c_ready_to_archive":
                continue
            goal_path = goal_by_name.get(entry["goal"])
            if goal_path is None or not goal_path.is_dir():
                continue
            if goal_path.is_symlink():
                skipped_active_dirs.append(entry["goal"])
                continue
            last_mod = _goal_last_modified_epoch(goal_path)
            if now_epoch - last_mod <= min_idle_sec or _is_goal_in_progress(goal_path):
                skipped_active_dirs.append(entry["goal"])
                continue
            _safe_archive_goal_dir(goal_path, resolved_archive_dir)
            archived_dirs.append(entry["goal"])
    statuses = Counter(entry["watermark_status"] for entry in entries)
    status_counts = {key: statuses[key] for key in ("tier_c_ready_to_archive", "tier_ab_queued", "distilled")}
    ledger = {
        "schema_version": 1, "scanned_total": len(entries), "total_dirs": len(goals),
        "status_counts": status_counts, "entries": entries,
    }
    if target:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, redact_payload(ledger))
    domains: dict[str, list[dict]] = {}
    for entry in entries:
        domains.setdefault(entry["domain"], []).append(entry)
    queued = sorted((entry for entry in entries if entry["watermark_status"] == "tier_ab_queued"
                     and (domain is None or entry["domain"] == domain)),
                    key=lambda entry: (entry["tier"], entry["goal"]))
    quadrant_candidates = {}
    for quadrant, loops in QUADRANT_LOOPS.items():
        candidates = [entry for entry in entries if entry["tier"] != "tier_c" and quadrant in entry["quadrants"]]
        quadrant_candidates[quadrant] = {
            "count": len(candidates), "loops": loops,
            "candidates": [_candidate(entry) for entry in candidates[:_PREVIEW_LIMIT]],
            "omitted_count": max(0, len(candidates) - _PREVIEW_LIMIT),
        }
    return {
        "ok": True, "subcommand": "handoff-distill", "scanned_total": len(entries),
        "total_dirs": len(goals), "coverage_pct": 100,
        "scan_scope": "all immediate goal directories; dot/underscore-prefixed non-goal directories excluded",
        "tier_counts": _tier_counts(entries),
        "domain_breakdown": {key: {"total": len(items),
                                   **{tier: count for tier, count in _tier_counts(items).items() if tier in TIER_ALIASES}}
                             for key, items in sorted(domains.items())},
        "quadrant_candidates": quadrant_candidates, "domain_filter": domain,
        "next_batch": [_candidate(entry) for entry in queued[:batch_size]],
        "queued_in_scope": len(queued),
        "watermark_summary": {**status_counts, "tier_c_archived": statuses["tier_c_ready_to_archive"]},
        "archive_note": (
            f"archived {len(archived_dirs)} idle (>{min_idle_hours:g}h, non-active) tier_c_ready_to_archive goal dir(s) to {redact_text(str(resolved_archive_dir))}"
            if archive_tier_c
            else "tier_c_archived is a ready-to-archive alias, not a filesystem archive action"
        ),
        "archive_tier_c": bool(archive_tier_c),
        "archive_dir": redact_text(str(resolved_archive_dir)) if archive_tier_c else None,
        "archived_count": len(archived_dirs),
        "archived_dirs": archived_dirs,
        "unlinked_symlinks": unlinked_symlinks,
        "unlinked_symlinks_count": len(unlinked_symlinks),
        "skipped_active_dirs": skipped_active_dirs if archive_tier_c else [],
        "watermark_ledger": {**ledger, "entries": entries[:_PREVIEW_LIMIT],
                             "entries_total": len(entries), "entries_truncated": len(entries) > _PREVIEW_LIMIT},
        "ledger_written": str(target) if target else None,
    }
