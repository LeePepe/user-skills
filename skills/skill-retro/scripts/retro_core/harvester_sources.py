"""Surface-specific readers for Cindy Pi, Copilot CLI, and read-only aidata prompt DBs."""
from __future__ import annotations

from collections import defaultdict
import contextlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Mapping, Sequence

_RSI_PKG_ROOT = Path(__file__).resolve().parents[4] / "packages" / "rsi"
if _RSI_PKG_ROOT.is_dir() and str(_RSI_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_RSI_PKG_ROOT))
from rsi_warehouse.collectors.base import open_readonly_sqlite
from skill_runtime.cli_contract import (
    HERDR_ORIGIN_COMMENT_RE,
    parse_herdr_origin_tag,
    strip_herdr_origin_comments,
)

from .instinct_pool import distill_imperative_rule, scrub_zero_pii_text

CONVERGENCE_SIGNAL_RE = re.compile(
    r"(?:按这个方案|拍板|铁律|以后都按|定死|/grill-me|\bRedlines?\b|\bHard\s+Guardrails?\b"
    r"|\bIron\s+Laws?\b|选\s*(?:方向|方案|Option)\s*[A-D1-3]|(?:方向|方案|\bOption)\s*[A-D1-3]\s*(?:拍板|优先|胜出|定案))",
    re.I,
)
EXPLICIT_RULING_SIGNAL_RE = re.compile(
    r"(?:拍板|铁律|以后都按|定死|\bRedlines?\b|\bHard\s+Guardrails?\b|\bIron\s+Laws?\b)",
    re.I,
)
SKILL_MENTION_RE = re.compile(
    r"(?:<skill-context\s+name=[\"'](?P<ctx>[a-z0-9][a-z0-9_-]*)[\"']"
    r"|(?:^|[\s\"'/`])(?:\.agents/)?skills/(?P<path>[a-z0-9][a-z0-9_-]*)/(?:SKILL\.md|references/|scripts/)"
    r"|\bLoad\s+the\s+(?P<load>[a-z0-9][a-z0-9_-]*)\s+skill\b"
    r"|(?:^|\s)/(?P<slash>howto|grill-me|skill-retro|skill-contract|team-lead|linear-board|workflow-hub|"
    r"code-review|my-designer|design-studio|xcode-cli|repo-kit|retro-loop|story-craft|save-tool|deep-research|"
    r"agent-bootstrap|agent-retro|m2-dispatcher|personal-m2-assistant|aidash-metrics|apple-qa-explorer|"
    r"pr-auto-review|my-pr-supervisor|flightbook-program-status|snr-exp-pr-lifecycle|exp-platform|"
    r"wat-email|teams-send|workiq|sapphire|sapphire-telemetry-analysis|dsat-pipeline|"
    r"run-feedback-triage-task|review-qa-de-fix|bug-triage|triage-bug|feedback-query|work-decomposer|"
    r"trigger-verify-build)\b)",
    re.I,
)
CINDY_NOISE_MARKERS = (
    "<cindy-extra-",
    "[客户端说明]",
    "[Task delivery]",
    "[From Orca Lead]",
    "[系统]",
    "<system_notification>",
    "<system_reminder>",
)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "when", "then", "have",
        "will", "should", "need", "make", "check", "update", "using", "used", "only", "also",
        "true", "false", "none", "null", "json", "path", "file", "test", "code", "bash", "python",
        "python3", "users", "home", "development", "worktrees", "handoff", "main", "git",
    }
)
_BARE_TOPIC_BUCKETS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("xcode-build-sim", re.compile(r"\b(?:xcodebuild|simctl|swift\s+(?:build|test)|xcresult)\b", re.I), "xcode-cli"),
    ("git-pr-stack", re.compile(r"\b(?:gh\s+pr|git\s+worktree|git\s+rebase|pre-push)\b", re.I), "repo-kit"),
    ("sqlite-warehouse", re.compile(r"\b(?:sqlite3|duckdb|warehouse\.db|L1_raw|L2_clean|L4_serve)\b", re.I), "aidash-metrics"),
    ("swiftui-layout", re.compile(r"\b(?:SwiftUI|Liquid\s*Glass|PreviewHost|NavigationSplitView|AXUIElement)\b", re.I), "my-designer"),
    ("linear-triage", re.compile(r"\b(?:Linear|TIA-\d+|daily-brief|multica)\b", re.I), "linear-board"),
    ("portfolio-fund", re.compile(r"\b(?:ETF|Morningstar|AkShare|FIFO|调仓|哑铃|基金)\b", re.I), "portfolio-advisor"),
    ("skill-evolution", re.compile(r"\b(?:SKILL\.md|eval-cases\.json|skill_contract|sink-rule|instincts)\b", re.I), "skill-contract"),
)
DOMAIN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pr-auto-review", re.compile(r"\bpr[-_]auto[-_]review\b|review-authors\.json|dual-model\s+PR\s+review", re.I)),
    ("my-pr-supervisor", re.compile(r"\bmy[-_]pr[-_]supervisor\b|my-prs\.json|pr_eval_extractor", re.I)),
    ("flightbook-program-status", re.compile(r"\bflightbook[-_]program[-_]status\b|\bFlightBook\b|validate_exp\.py", re.I)),
    ("snr-exp-pr-lifecycle", re.compile(r"\bsnr[-_]exp[-_]pr[-_]lifecycle\b|snrcode", re.I)),
    ("exp-platform", re.compile(r"\bexp[-_]platform\b|msn~iceapps~sapphire|bing~coreuxvisualframework", re.I)),
    ("wat-email", re.compile(r"\bwat[-_]email\b|email-dsh-digest|wat_email\.py", re.I)),
    ("teams-send", re.compile(r"\bteams[-_]send\b|wat[-_]teams|teams-cli|coalesce_conversation_bursts", re.I)),
    ("sapphire-telemetry-analysis", re.compile(r"\bsapphire[-_]telemetry[-_]analysis\b|SapphireNotificationNRT|SapphireTelemetryProd", re.I)),
    ("sapphire", re.compile(r"\bbing-growth-sapphire-app\b|\bSapphireCDN\b", re.I)),
    ("dsat-pipeline", re.compile(r"\bdsat[-_]pipeline\b|AI\s+Feedback\s+Triage", re.I)),
    ("skill-retro", re.compile(r"\bskill[-_]retro\b|candidate-instincts|handoff-distill|harvest-positive|skillopt_mine", re.I)),
    ("skill-contract", re.compile(r"\bskill[-_]contract\b|sink-rule|eval-cases\.json|Zero-PII|core_facts", re.I)),
    ("agent-retro", re.compile(r"\bagent[-_]retro\b|trajectory\s+retro", re.I)),
    ("agent-bootstrap", re.compile(r"\bagent[-_]bootstrap\b|bootstrap_hub\.py|~/.agents", re.I)),
    ("m2-dispatcher", re.compile(r"\bm2[-_]dispatcher\b|m2_preflight\.py|m2_receipt_watch", re.I)),
    ("personal-m2-assistant", re.compile(r"\bpersonal[-_]m2[-_]assistant\b|m2_router", re.I)),
    ("howto", re.compile(r"\bhowto\b|how-to-nodes|howto_map_sink|howto_flow", re.I)),
    ("workflow-hub", re.compile(r"\bworkflow[-_]hub\b|capability-radar", re.I)),
    ("linear-board", re.compile(r"\blinear[-_]board\b|daily-brief|每日秘书|TIA-\d+", re.I)),
    ("team-lead", re.compile(r"\bteam[-_]lead\b|goal-supervisor|goal-queue|herdr-dispatch|feedback_guard", re.I)),
    ("my-designer", re.compile(r"\bmy[-_]designer\b|PreviewHost|Liquid\s*Glass|design\.md", re.I)),
    ("design-studio", re.compile(r"\bdesign[-_]studio\b|measure-palette|taxonomy-v2", re.I)),
    ("aidash-metrics", re.compile(r"\baidash\b|\baidata\b|warehouse\.db", re.I)),
    ("xcode-cli", re.compile(r"\bxcode[-_]cli\b|xcodebuild|simctl", re.I)),
    ("repo-kit", re.compile(r"\brepo[-_]kit\b|repo-contract\.json|repo_gate_auditor", re.I)),
)


def file_sig(path: Path) -> str | None:
    """Resolve symlinks safely via `resolve()` / `is_file()` and return `mtime_ns:size`."""
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return None
        st = resolved.stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except (OSError, RuntimeError):
        return None


def infer_domain_hint(text: str, fallback_slug: str = "") -> str:
    combined = f"{fallback_slug}\n{text}"
    for dom, pat in DOMAIN_RULES:
        if pat.search(combined):
            return dom
    if fallback_slug.strip().lower().startswith("us-"):
        return "skill-retro"
    return "general"


def extract_skills_from_text(text: str) -> set[str]:
    found: set[str] = set()
    for match in SKILL_MENTION_RE.finditer(text):
        sk = match.group("ctx") or match.group("path") or match.group("load") or match.group("slash")
        if sk:
            found.add(sk.lower())
    return found


def clean_user_message(raw_text: str) -> str:
    stripped = strip_herdr_origin_comments(raw_text)
    lines = [
        s
        for line in stripped.splitlines()
        if (s := line.strip()) and not any(marker in s for marker in CINDY_NOISE_MARKERS)
    ]
    return "\n".join(lines).strip()


def distill_sentence_from_texts(
    texts: Sequence[str],
    *,
    pattern: re.Pattern[str],
    compiled_terms: Sequence[re.Pattern[str]],
) -> tuple[str, bool]:
    """Extract a redacted 1-sentence raw evidence snippet without dumping raw transcripts."""
    for block in reversed(list(texts)):
        for raw_line in block.splitlines():
            if raw_line.lstrip().startswith("#"):
                continue
            line = re.sub(r"^[\s>*#\-0-9.)`]+", "", raw_line).strip()
            if len(line) < 15 or any(marker in line for marker in CINDY_NOISE_MARKERS):
                continue
            if pattern.search(line):
                parts = re.split(r"(?<=[。！？!?；;])\s+|\n", line)
                chosen = next((p.strip() for p in parts if pattern.search(p) and len(p.strip()) >= 12), line)
                if not distill_imperative_rule(chosen, use_jev=False, compiled_terms=compiled_terms):
                    continue
                scrubbed = scrub_zero_pii_text(chosen, max_chars=220, compiled_terms=compiled_terms)
                if scrubbed:
                    return (scrubbed, bool(EXPLICIT_RULING_SIGNAL_RE.search(chosen)))
    return ("", False)


def classify_bare_topic(texts: Sequence[str], cwd_hint: str = "") -> tuple[str, str, str] | None:
    """Return `(topic_key, domain_hint, concise_rule_summary)` for bare-chat sessions."""
    joined = "\n".join([cwd_hint, *texts])
    for topic_key, pat, domain_hint in _BARE_TOPIC_BUCKETS:
        if pat.search(joined):
            summary = (
                f"Bare-chat recurring `{topic_key}` workflow executed across multiple >=5-turn sessions "
                f"without loading `{domain_hint}`; crystallize trigger routing or reusable helper."
            )
            return (topic_key, domain_hint, summary)

    token_counts: dict[str, int] = defaultdict(int)
    for tok in re.findall(r"[a-z][a-z0-9_-]{3,24}", joined.lower()):
        if tok not in _STOPWORDS and not tok.isdigit():
            token_counts[tok] += 1
    ranked = sorted(token_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    top_tokens = [tok for tok, cnt in ranked[:2] if cnt >= 2]
    if len(top_tokens) < 2:
        return None
    sig = "-".join(sorted(top_tokens))
    dom = infer_domain_hint(joined)
    summary = (
        f"Recurring bare-chat `{sig}` sequence (>=5 turns, 0 skills loaded); "
        f"evaluate L0 trigger coverage or deterministic script support."
    )
    return (f"topic-{sig}", dom, summary)


def _extract_pi_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, Mapping):
                itype = str(item.get("type") or "")
                if itype == "text" and item.get("text"):
                    chunks.append(str(item["text"]))
                elif itype == "toolCall":
                    chunks.append(json.dumps(item.get("arguments") or item, ensure_ascii=False))
        return "\n".join(chunks)
    if isinstance(content, Mapping):
        return str(content.get("text") or content.get("content") or "")
    return ""


def _evaluate_session_turns(
    *,
    evidence_ptr: str,
    user_texts: Sequence[str],
    invoked_skills: set[str],
    cwd_hint: str,
    compiled_terms: Sequence[re.Pattern[str]],
    pos_out: list[dict[str, Any]],
    bare_out: list[dict[str, Any]],
) -> None:
    turns = len(user_texts)
    if turns >= 6:
        raw_evidence, explicit = distill_sentence_from_texts(
            user_texts,
            pattern=CONVERGENCE_SIGNAL_RE,
            compiled_terms=compiled_terms,
        )
        if raw_evidence:
            rule_summary = distill_imperative_rule(
                raw_evidence,
                use_jev=False,
                compiled_terms=compiled_terms,
            )
            if rule_summary:
                pos_out.append(
                    {
                        "polarity": "positive_co_creation",
                        "raw_evidence": raw_evidence,
                        "rule_summary": rule_summary,
                        "evidence_refs": [evidence_ptr],
                        "domain_hint": infer_domain_hint("\n".join(user_texts), cwd_hint),
                        "high_confidence_explicit_ruling": explicit,
                    }
                )
    if turns >= 5 and not invoked_skills:
        bare_info = classify_bare_topic(user_texts, cwd_hint)
        if bare_info is not None:
            topic_key, dom, summary = bare_info
            bare_out.append(
                {
                    "topic_key": topic_key,
                    "domain_hint": dom,
                    "rule_summary": summary,
                    "evidence_ref": evidence_ptr,
                }
            )


def scan_pi_sessions(
    sessions_dir: Path,
    prev_wm: Mapping[str, str],
    *,
    force: bool,
    max_sessions: int,
    compiled_terms: Sequence[re.Pattern[str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str], dict[str, int]]:
    """Scan Cindy Pi `*.jsonl` sessions safely resolving per-file symlinks."""
    pos_out: list[dict[str, Any]] = []
    bare_out: list[dict[str, Any]] = []
    next_wm = dict(prev_wm)
    stats = {"scanned": 0, "skipped_watermark": 0, "files_seen": 0}
    base = sessions_dir.expanduser()
    if not base.exists() or not base.is_dir():
        return (pos_out, bare_out, next_wm, stats)

    try:
        entries = list(base.glob("*.jsonl"))
    except OSError:
        return (pos_out, bare_out, next_wm, stats)

    valid_files: list[tuple[float, Path, Path, str]] = []
    for entry in entries:
        sig = file_sig(entry)
        if sig is None:
            continue
        with contextlib.suppress(OSError, RuntimeError):
            resolved = entry.resolve()
            valid_files.append((resolved.stat().st_mtime, entry, resolved, sig))

    valid_files.sort(key=lambda item: item[0], reverse=True)
    for _mtime, entry, resolved, sig in valid_files[: max(1, max_sessions)]:
        stats["files_seen"] += 1
        if not force and prev_wm.get(entry.name) == sig:
            stats["skipped_watermark"] += 1
            continue
        next_wm[entry.name] = sig
        stats["scanned"] += 1

        session_id = entry.stem.split("_")[-1][:16]
        cwd_hint = ""
        user_texts: list[str] = []
        invoked_skills: set[str] = set()
        is_agent_dispatched = False
        try:
            raw_lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in raw_lines:
            if not line.strip():
                continue
            with contextlib.suppress(json.JSONDecodeError):
                ev = json.loads(line)
                if not isinstance(ev, Mapping):
                    continue
                etype = str(ev.get("type") or "")
                if etype == "session":
                    session_id = str(ev.get("id") or session_id)[:16]
                    cwd_hint = str(ev.get("cwd") or "")
                elif etype == "message":
                    msg = ev.get("message")
                    if not isinstance(msg, Mapping):
                        continue
                    txt = _extract_pi_content_text(msg.get("content"))
                    invoked_skills.update(extract_skills_from_text(txt))
                    if str(msg.get("role") or "") == "user":
                        origin = parse_herdr_origin_tag(txt)
                        if origin and origin.get("kind") == "agent_dispatch":
                            is_agent_dispatched = True
                        cleaned = clean_user_message(txt)
                        if cleaned:
                            user_texts.append(cleaned)
        if not is_agent_dispatched:
            _evaluate_session_turns(
                evidence_ptr=f"pi:{session_id}(turns={len(user_texts)})",
                user_texts=user_texts,
                invoked_skills=invoked_skills,
                cwd_hint=cwd_hint,
                compiled_terms=compiled_terms,
                pos_out=pos_out,
                bare_out=bare_out,
            )
    return (pos_out, bare_out, next_wm, stats)


def scan_copilot_sessions(
    copilot_dir: Path,
    prev_wm: Mapping[str, str],
    *,
    force: bool,
    max_sessions: int,
    compiled_terms: Sequence[re.Pattern[str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str], dict[str, int]]:
    """Scan `~/.copilot/session-state/*/events.jsonl` incrementally."""
    pos_out: list[dict[str, Any]] = []
    bare_out: list[dict[str, Any]] = []
    next_wm = dict(prev_wm)
    stats = {"scanned": 0, "skipped_watermark": 0, "files_seen": 0}
    base = copilot_dir.expanduser()
    if not base.exists() or not base.is_dir():
        return (pos_out, bare_out, next_wm, stats)

    found_events: list[tuple[float, Path, str]] = []
    with contextlib.suppress(OSError):
        for child in base.iterdir():
            ev_file = child / "events.jsonl" if child.is_dir() else (child if child.name.endswith(".jsonl") else None)
            sig = file_sig(ev_file) if ev_file is not None else None
            if ev_file is not None and sig is not None:
                found_events.append((ev_file.resolve().stat().st_mtime, ev_file, sig))

    found_events.sort(key=lambda item: item[0], reverse=True)
    for _mtime, ev_file, sig in found_events[: max(1, max_sessions)]:
        stats["files_seen"] += 1
        wm_key = ev_file.parent.name if ev_file.name == "events.jsonl" else ev_file.stem
        if not force and prev_wm.get(wm_key) == sig:
            stats["skipped_watermark"] += 1
            continue
        next_wm[wm_key] = sig
        stats["scanned"] += 1

        session_id = wm_key[:16]
        cwd_hint = ""
        user_texts: list[str] = []
        invoked_skills: set[str] = set()
        is_agent_dispatched = False
        try:
            raw_lines = ev_file.resolve().read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in raw_lines:
            if not line.strip():
                continue
            with contextlib.suppress(json.JSONDecodeError):
                ev = json.loads(line)
                if not isinstance(ev, Mapping):
                    continue
                kind = str(ev.get("type") or ev.get("event") or "")
                data = ev.get("data") if isinstance(ev.get("data"), Mapping) else ev
                if kind == "session.start":
                    cwd_hint = str(data.get("cwd") or cwd_hint)
                    session_id = str(data.get("sessionId") or session_id)[:16]
                elif kind in {"skill.invoked", "skill.invoked_ref"}:
                    sk = str(data.get("skill") or data.get("skillName") or "").strip().lower()
                    if sk:
                        invoked_skills.add(sk)
                elif kind == "user.message":
                    raw_c = data.get("content") or data.get("transformedContent") or data.get("text") or ""
                    txt = str(raw_c.get("text") if isinstance(raw_c, Mapping) else raw_c)
                    invoked_skills.update(extract_skills_from_text(txt))
                    origin = parse_herdr_origin_tag(txt)
                    if origin and origin.get("kind") == "agent_dispatch":
                        is_agent_dispatched = True
                    cleaned = clean_user_message(txt)
                    if cleaned:
                        user_texts.append(cleaned)
                elif kind in {"tool.execution_start", "tool.execution_complete"}:
                    invoked_skills.update(extract_skills_from_text(json.dumps(data.get("arguments") or "", ensure_ascii=False)))
        if not is_agent_dispatched:
            _evaluate_session_turns(
                evidence_ptr=f"copilot:{session_id}(turns={len(user_texts)})",
                user_texts=user_texts,
                invoked_skills=invoked_skills,
                cwd_hint=cwd_hint,
                compiled_terms=compiled_terms,
                pos_out=pos_out,
                bare_out=bare_out,
            )
    return (pos_out, bare_out, next_wm, stats)


def scan_aidata_prompt_dbs(
    aidata_dir: Path | None,
    prev_wm: Mapping[str, str],
    *,
    force: bool,
    max_sessions: int,
    compiled_terms: Sequence[re.Pattern[str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str], dict[str, int]]:
    """Read-only scan of `claude_prompts.db` and `codex_prompts.db` (`?mode=ro`), graceful skip if absent."""
    pos_out: list[dict[str, Any]] = []
    bare_out: list[dict[str, Any]] = []
    next_wm = dict(prev_wm)
    stats = {"scanned": 0, "skipped_watermark": 0, "dbs_seen": 0}
    if aidata_dir is None:
        return (pos_out, bare_out, next_wm, stats)
    base = aidata_dir.expanduser()
    clean_dir = base / "L2_normalize" / "clean" if (base / "L2_normalize" / "clean").is_dir() else base
    if not clean_dir.is_dir():
        return (pos_out, bare_out, next_wm, stats)

    for source_label, db_name in (("claude", "claude_prompts.db"), ("codex", "codex_prompts.db")):
        db_path = clean_dir / db_name
        sig = file_sig(db_path)
        if sig is None:
            continue
        stats["dbs_seen"] += 1
        if not force and prev_wm.get(db_name) == sig:
            stats["skipped_watermark"] += 1
            continue
        try:
            with contextlib.closing(open_readonly_sqlite(db_path)) as conn:
                tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "prompt" not in tables:
                    next_wm[db_name] = sig
                    continue
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(prompt)").fetchall()}
                if not {"session_id", "text_preview"}.issubset(cols):
                    next_wm[db_name] = sig
                    continue
                skill_sessions: set[str] = set()
                if "skill_use" in tables:
                    su_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(skill_use)").fetchall()}
                    if {"session_id", "skill"}.issubset(su_cols):
                        skill_sessions = {
                            str(sid_val)
                            for (sid_val,) in conn.execute(
                                "SELECT DISTINCT session_id FROM skill_use WHERE skill IS NOT NULL AND skill != ''"
                            )
                            if sid_val
                        }
                slash_col = "slash_skill" if "slash_skill" in cols else "''"
                cwd_col = "cwd" if "cwd" in cols else "''"
                ts_col = "ts" if "ts" in cols else "rowid"
                rows = conn.execute(
                    f"SELECT session_id, {slash_col}, {cwd_col}, text_preview "
                    f"FROM prompt WHERE session_id IS NOT NULL AND session_id != '' "
                    f"ORDER BY {ts_col} DESC LIMIT ?",
                    (max(200, max_sessions * 15),),
                ).fetchall()
        except (sqlite3.Error, OSError):
            continue

        next_wm[db_name] = sig
        stats["scanned"] += 1
        grouped_texts: dict[str, list[str]] = defaultdict(list)
        grouped_skills: dict[str, set[str]] = defaultdict(set)
        grouped_cwd: dict[str, str] = {}
        ordered_sids: list[str] = []
        for raw_sid, raw_slash, raw_cwd, raw_preview in reversed(rows):
            sid = str(raw_sid or "").strip()
            if not sid:
                continue
            if sid not in grouped_texts:
                ordered_sids.append(sid)
            txt = str(raw_preview or "")
            if HERDR_ORIGIN_COMMENT_RE.search(txt):
                origin = parse_herdr_origin_tag(txt)
                if origin and origin.get("kind") == "agent_dispatch":
                    continue
            cleaned = clean_user_message(txt)
            if cleaned:
                grouped_texts[sid].append(cleaned)
            if raw_slash and str(raw_slash).strip():
                grouped_skills[sid].add(str(raw_slash).strip().lstrip("/").lower())
            if sid in skill_sessions:
                grouped_skills[sid].add("recorded_skill")
            grouped_skills[sid].update(extract_skills_from_text(txt))
            if raw_cwd and not grouped_cwd.get(sid):
                grouped_cwd[sid] = str(raw_cwd)

        for sid in ordered_sids[-max_sessions:]:
            texts = grouped_texts.get(sid, [])
            _evaluate_session_turns(
                evidence_ptr=f"{source_label}:{sid[:16]}(turns={len(texts)})",
                user_texts=texts,
                invoked_skills=grouped_skills.get(sid, set()),
                cwd_hint=grouped_cwd.get(sid, ""),
                compiled_terms=compiled_terms,
                pos_out=pos_out,
                bare_out=bare_out,
            )
    return (pos_out, bare_out, next_wm, stats)
