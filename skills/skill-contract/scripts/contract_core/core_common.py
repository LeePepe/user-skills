#!/usr/bin/env python3
"""Scaffold and audit progressive-disclosure skill packages."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from skill_runtime.cli_contract import SelfDisclosingArgumentParser

ROOT = Path(__file__).resolve().parents[4]
_RSI_ROOT = ROOT / "packages" / "rsi"
if _RSI_ROOT.is_dir() and str(_RSI_ROOT) not in sys.path:
    sys.path.insert(0, str(_RSI_ROOT))
from rsi_control.privacy_guard import PrivacyGuard

PRIVATE = re.compile(r"\b(?:progressRail|isUnilateral|DashboardL10n)\b")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
BUDGET_EXEMPTIONS: set[str] = set()
COORDINATE_KEYS = ("platforms", "dimensions", "containers", "tags", "routes", "layers")
DRAWERS = {
    "defect-cases/index.json": ("active_cases", ("platforms", "dimensions", "containers")),
    "eval-cases.json": ("active_cases", None),
    "review-smells.json": ("active_smells", ("languages", "layers")),
    "build-cases.json": ("active_cases", ("routes",)),
    "source-tiers.json": ("high_signal_tiers", ("topics", "patterns")),
    "card-templates.json": ("templates", ("tags",)),
}
EVAL_DRAWERS = (
    "references/eval-cases.json",
    "scripts/data/defect-cases/index.json",
    "references/defect-cases/index.json",
)
SCRIPT_SUFFIXES = {".py", ".sh", ".ts"}
REFERENCE_SUFFIXES = {".md", ".json", ".yaml", ".yml"}
VALVE_REFERENCE_BASE = "skills/skill-contract/references/valves-and-metabolism.md"
VALVE_FINDING_GUIDANCE: dict[str, tuple[str, str]] = {
    "private-identifier": (
        f"{VALVE_REFERENCE_BASE}#valve-1--sink-deterministic-checks",
        "Remove project-private symbols from global skills or scope via --repo (see Valve 1).",
    ),
    "private-relation-term": (
        f"{VALVE_REFERENCE_BASE}#zero-pii-role-abstraction-contract",
        "Replace hardcoded personal/colleague names, aliases, or emails with semantic roles (`current_user`, `manager`, `1:1_direct`) backed at runtime by ~/.local/state/wat-context/private-relations.json.",
    ),
    "non-example-email": (
        f"{VALVE_REFERENCE_BASE}#zero-pii-role-abstraction-contract",
        "Replace real corporate/personal emails with synthetic RFC fixtures (`mgr@example.com`, `alice@corp.test`) and resolve live emails at runtime from ~/.local/state/wat-context/private-relations.json.",
    ),
    "raw-regex-gates-in-markdown": (
        f"{VALVE_REFERENCE_BASE}#valve-1--sink-deterministic-checks",
        "Sink deterministic regex gates into executable scripts or JSON drawers instead of Markdown.",
    ),
    "custom-theme-plumbing": (
        f"{VALVE_REFERENCE_BASE}#valve-1--sink-deterministic-checks",
        "Remove manual .designTheme( / Theme(isDark: view-tree plumbing; rely on OS-native appearance and dynamic Color tokens (see skills/my-designer/references/appearance-ledger.md).",
    ),
    "invalid-drawer": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Ensure drawer JSON is valid UTF-8 JSON matching schema v1.",
    ),
    "drawer-not-list": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Drawer entries key (e.g. active_cases) must be a JSON array.",
    ),
    "top-3-disclosure-cap": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Keep active_cases <= 15; archive the oldest ordinary case via One-In-One-Out.",
    ),
    "invalid-case": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Each drawer entry must be a JSON object with id, coordinates, and zero-token assertions.",
    ),
    "missing-coordinate": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Add required coordinate arrays (e.g. tags, platforms, dimensions, containers, routes, or layers).",
    ),
    "missing-skill": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Create SKILL.md with valid YAML frontmatter (init --skill <name> --category <cat>).",
    ),
    "invalid-frontmatter": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Ensure SKILL.md starts with valid YAML frontmatter (--- ... ---) and double-quote scalar values containing ': ', trailing ':', ' #', or leading YAML indicators.",
    ),
    "duplicate-frontmatter": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep exactly one opening YAML frontmatter block in SKILL.md; merge or remove any second '---' frontmatter block.",
    ),
    "missing-trigger-evals": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Include >= 2 trigger_evals (at least 1 should_trigger: true and 1 should_trigger: false) in references/eval-cases.json unless disable-model-invocation: true is set.",
    ),
    "two-hop-skill-stub": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Inline the target skill protocol into SKILL.md or retire the <15-line scriptless 2-hop redirect stub ('Call the Skill tool with \"<other>\"').",
    ),
    "description-length": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep SKILL.md and plugin.json description non-empty and <= 320 characters.",
    ),
    "invalid-manifest": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Fix .claude-plugin/plugin.json syntax and ensure description <= 320 characters.",
    ),
    "missing-version": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Declare a valid semantic version (X.Y.Z) in .claude-plugin/plugin.json for every skill package.",
    ),
    "l0-lines": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep SKILL.md <= 180 lines (<= 80 for design skills); move deep details to references/.",
    ),
    "l0-bytes": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep SKILL.md <= 16KB; move detailed procedures into references/ or scripts/.",
    ),
    "l0-bytes-soft": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: keep SKILL.md at or below 12KB when practical; move deep procedures to L1/L2.",
    ),
    "l1-lines": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep each references/*.md drawer <= 160 lines; split or sink deterministic checks into scripts/.",
    ),
    "l1-bytes": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep each references/*.md drawer <= 16KB.",
    ),
    "l1-bytes-soft": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: keep each references/*.md drawer at or below 12KB when practical.",
    ),
    "data-drawer-bytes-soft": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Script-Only Data Drawer: query via the L2 CLI; never full-file view the machine/config drawer.",
    ),
    "script-lines-soft": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: keep executable drawers at or below 800 lines when practical; extract deep modules before 1,000.",
    ),
    "stale-legacy-cap": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: legacy script is now <= 800 lines; graduate it out of LEGACY_SCRIPT_LINE_CAPS so script-lines (<=1,000) protects it permanently.",
    ),
    "malformed-code-fence": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: split single-line triple-backtick code fences onto separate lines (opening ```lang, command lines, closing ```).",
    ),
    "ast-namespace-pollution": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Advisory: avoid globals().setdefault / __dict__.setdefault circular namespace injection and duplicate helper functions across sibling scripts/*_core/*.py modules.",
    ),
    "boilerplate-table-decay": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Advisory: avoid Markdown tables (>=8 rows) where >=50% of rows repeat identical >=20-char boilerplate cells; sink invariants into scripts or write distinct row contracts.",
    ),
    "vacuous-good-snippet": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Advisory: replace trivial placeholder good_snippet with a Shared-Token Adversarial Twin (sharing the same domain/syntax tokens as bad_snippet in a valid structural scope).",
    ),
    "fake-prose-echo-test": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Advisory: upgrade static Markdown prose-echo eval cases (file + must_contain only) to execute a CLI cmd, negative_cmd, or shared-token regex/snippet gate during periodic skill-retro + eval.",
    ),
    "fenced-code-lines": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep fenced code blocks in Markdown <= 25 lines; move longer code to scripts/.",
    ),
    "broken-symlink": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Use valid package-relative symlinks (never absolute paths or missing targets).",
    ),
    "orphan-reference": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Link every references/* file from SKILL.md, a sibling drawer, or archive unused drawers.",
    ),
    "missing-howto-registry": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Restore authoritative How-To routing/tree registry files under skills/howto/scripts/ (including skill_tree.py with SKILL_TREE_METADATA); strict canonical wiring audit fails closed when all registries are absent.",
    ),
    "unwired-canonical-skill": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Wire every canonical skills/*/SKILL.md into skills/howto/scripts/skill_tree.py (SKILL_TREE_METADATA) and skills/howto/scripts/howto_reuse_rules.py (REUSE_SKILL_RULES or STANDALONE_SKILL_ROUTES) so new skills cannot become silent orphans.",
    ),
    "invalid-skill-tree-metadata": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Ensure SKILL_TREE_METADATA keys exactly match canonical skills/*/SKILL.md (no missing or orphan keys) and every entry explicitly declares valid attach_to, stacks, primary_roles, reference_roles, and trigger_mode.",
    ),
    "invalid-skill-tree-role": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Use ONLY exact canonical role names from skills/team-lead/references/runtime-profiles.yaml in SKILL_TREE_METADATA primary_roles and reference_roles (never CLI entry aliases like m2/m3/specialist) with zero overlap.",
    ),
    "duplicate-skill": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Deduplicate identically named skill directories within the same root.",
    ),
    "script-lines": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Keep new or refactored scripts at or below 1,000 lines; extract a deep module instead of appending.",
    ),
    "script-monolith-growth": (
        f"{VALVE_REFERENCE_BASE}#valve-3--budgets",
        "Extract behavior before a listed legacy monolith exceeds its ratcheted line cap.",
    ),
    "duplicate-script-fork": (
        f"{VALVE_REFERENCE_BASE}#valve-4--sharing-and-metabolism",
        "Consolidate duplicate scripts into one canonical script and delegate via a <=25-line _CANONICAL_PATH wrapper.",
    ),
    "assertion-count-mismatch": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Enforce 1-Verify-1-Assertion: len(assertions) must equal len(verify_lines) (or verify_count) without splitting or dropping Verify lines.",
    ),
    "soft-assertion-missing-evidence": (
        f"{VALVE_REFERENCE_BASE}#valve-2--coordinate-and-eval-drawers",
        "Every soft assertion (severity='soft' or fatal=false) must include non-empty evidence and why_soft justification.",
    ),
}
FINDING_REMEDIATIONS = VALVE_FINDING_GUIDANCE
CACHE_TTL_SECONDS = 60.0
CACHE_DIR = Path(tempfile.gettempdir()) / "skill-contract-watermark-cache"


class _SelfDisclosingContractParser(SelfDisclosingArgumentParser):
    """Keep parser failures actionable without dumping argparse's long usage text."""

    def error(self, message: str) -> None:
        sys.stderr.write(f"skill-contract: {message}\n")
        sys.stderr.write("Try --help or an unscoped command (audit/eval default to --all).\n")
        sys.stderr.write(f"Reference: {VALVE_REFERENCE_BASE}\n")
        raise SystemExit(2)


def _normalize_repo_path(value: str | Path | None) -> str | None:
    if value is None:
        return None
    path = Path(value).expanduser().resolve()
    if path.name == "skills" and not (path / "SKILL.md").exists():
        return str(path.parent)
    return str(path)


PRIVATE_RELATIONS_DISPLAY_PATH = "~/.local/state/wat-context/private-relations.json"
PRIVATE_RELATIONS_PATH = PRIVATE_RELATIONS_DISPLAY_PATH
PRIVATE_RELATIONS_ENV_KEYS = ("SKILL_CONTRACT_PRIVATE_RELATIONS_PATH", "SKILL_CONTRACT_PRIVATE_RELations_PATH")
TEST_TEXT_SUFFIXES = {".py", ".sh", ".ts", ".md", ".json", ".yaml", ".yml", ".csv", ".txt"}
_BENIGN_PII_LITERALS = (
    "/Volumes",
    "git@github.com",
    "openvpn@server-udp.service",
    "openvpn@server-tcp.service",
    "00000000-0000-0000-0000-000000000000",
)


def resolve_private_relations_path(env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    for key, value in environ.items():
        if key.upper() == "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH" and str(value or "").strip():
            return Path(str(value).strip()).expanduser()
    return Path.home() / ".local" / "state" / "wat-context" / "private-relations.json"


def private_relations_fingerprint(env: Mapping[str, str] | None = None) -> str:
    path = resolve_private_relations_path(env)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "absent"
    except OSError:
        return "unreadable"


def _collect_relation_leaves(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.append(value.strip())
    elif isinstance(value, Mapping):
        for child in value.values():
            _collect_relation_leaves(child, out)
    elif isinstance(value, (list, tuple, set)):
        for child in value:
            _collect_relation_leaves(child, out)


def load_private_relation_terms(path: Path | None = None, *, env: Mapping[str, str] | None = None) -> list[str]:
    target = path or resolve_private_relations_path(env)
    try:
        doc = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(doc, Mapping):
        return []
    raw: list[str] = []
    current = doc.get("current_user")
    if isinstance(current, Mapping):
        for key in ("aliases", "emails", "display_names"):
            _collect_relation_leaves(current.get(key), raw)
    _collect_relation_leaves(doc.get("roles"), raw)
    _collect_relation_leaves(doc.get("sensitive_terms"), raw)
    seen: set[str] = set()
    return [item for item in raw if len(item) >= 3 and not (item.casefold() in seen or seen.add(item.casefold()))]


def _canonical_violation_line(text: str, violation: str) -> int:
    """Return the first exact source line that independently reproduces a violation."""
    target = violation.split(":", 1)[-1]
    for line_number, line in enumerate(text.splitlines(), 1):
        line_result = PrivacyGuard(
            allowed_email_domains=("example.com", "example.org", "example.net", "users.noreply.github.com", "noreply.github.com", "multica.local"),
        ).audit_text(line)
        if any(item == violation or item.endswith(target) for item in line_result.violations):
            return line_number
    return 1


def _canonical_pii_findings(text: str, *, allowed_literals: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    effective_allowances = tuple(dict.fromkeys((*_BENIGN_PII_LITERALS, *allowed_literals)))
    result = PrivacyGuard(
        allowed_literals=effective_allowances,
        allowed_email_domains=("example.com", "example.org", "example.net", "users.noreply.github.com", "noreply.github.com", "multica.local"),
    ).audit_text(text)
    findings_by_code: dict[str, dict[str, Any]] = {}
    for violation in result.violations:
        code = "non-example-email" if ":email_domain:" in violation else "private-identifier"
        if code == "non-example-email":
            domain = violation.rsplit(":", 1)[-1]
            if domain.endswith((".example", ".invalid", ".test", ".localhost")):
                continue
        line = _canonical_violation_line(text, violation)
        prior = findings_by_code.get(code)
        if prior is None or line < int(prior["line"]):
            findings_by_code[code] = {"code": code, "line": line}
    return list(findings_by_code.values())


def _relation_term_hit(text: str, term: str) -> int | None:
    folded, needle = text.casefold(), term.casefold()
    start = folded.find(needle)
    while start >= 0:
        before = folded[start - 1] if start else ""
        after_index = start + len(needle)
        after = folded[after_index] if after_index < len(folded) else ""
        if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
            return start
        start = folded.find(needle, start + 1)
    return None


def scan_text_for_pii(text: str, *, sensitive_terms: list[str] | None = None, env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    terms = load_private_relation_terms(env=env) if sensitive_terms is None else sensitive_terms
    private_findings = [
        {"code": "private-relation-term", "line": text.count("\n", 0, hit) + 1}
        for term in terms
        if term and (hit := _relation_term_hit(text, term)) is not None
    ]
    return private_findings + _canonical_pii_findings(text)


def assert_zero_pii(text: str, *, sensitive_terms: list[str] | None = None, env: Mapping[str, str] | None = None) -> None:
    findings = scan_text_for_pii(text, sensitive_terms=sensitive_terms, env=env)
    if findings:
        raise ValueError("Zero-PII sink blocked: " + ", ".join(str(item["code"]) for item in findings) + "; replace private values with semantic roles")


def _iter_skill_auditable_files(pkg_path: Path) -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for base_name in ("SKILL.md", "references", "scripts", "tests"):
        base = pkg_path / base_name
        candidates = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
        for path in candidates:
            if path.is_symlink() or not path.is_file() or path.suffix not in REFERENCE_SUFFIXES | SCRIPT_SUFFIXES | TEST_TEXT_SUFFIXES:
                continue
            files.append((path, str(path.relative_to(pkg_path))))
    return files


def scan_package_zero_pii(pkg_path: Path, *, sensitive_terms: list[str] | None = None, env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for path, relative in _iter_skill_auditable_files(pkg_path):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        terms = load_private_relation_terms(env=env) if sensitive_terms is None else sensitive_terms
        raw_findings = [{"code": "private-relation-term", "line": text.count("\n", 0, hit) + 1} for term in terms if term and (hit := _relation_term_hit(text, term)) is not None]
        raw_findings.extend(item for item in _canonical_pii_findings(text, allowed_literals=("/Volumes", "git@github.com", "ssh://", "openvpn@server-udp.service", "openvpn@server-tcp.service")) if item["code"] == "non-example-email")
        findings.extend(_enrich_finding({"skill": pkg_path.name, "code": finding["code"], "file": relative, "line": finding["line"], "source": PRIVATE_RELATIONS_DISPLAY_PATH}) for finding in raw_findings)
    return findings


def format_zero_pii_stderr(findings: list[dict[str, Any]], *, valve_reference: str) -> str:
    hits = [item for item in findings if item.get("code") in {"private-relation-term", "non-example-email", "private-identifier"}]
    if not hits:
        return ""
    first = hits[0]
    return (f"[skill-contract] {len(hits)} Zero-PII violation(s) detected (first at {first.get('file', '<skill>')}:{first.get('line', 1)}).\n"
            f"Fix: replace private values with semantic roles backed by {PRIVATE_RELATIONS_DISPLAY_PATH}.\n"
            f"Reference: {valve_reference}#zero-pii-role-abstraction-contract\n")


def _emit_json(payload: Mapping[str, Any], args: argparse.Namespace | None = None) -> None:
    compact = bool(args and (getattr(args, "summary", False) or getattr(args, "compact", False)))
    text = json.dumps(payload, ensure_ascii=False, indent=None if compact else 2)
    if len(text.encode("utf-8")) > 20 * 1024:
        summary: dict[str, Any] = {
            "ok": payload.get("ok"),
            "summary": True,
            "schema": payload.get("schema"),
            "gate_tier": payload.get("gate_tier"),
            "diff_clean": payload.get("diff_clean"),
            "diff_issues": payload.get("diff_issues"),
            "json_summary": payload.get("json_summary"),
            "legacy_monoliths": payload.get("legacy_monoliths"),
            "worktrees_count": payload.get("worktrees_count"),
            "worktrees": payload.get("worktrees"),
            "reference": payload.get("reference"),
            "count": payload.get("count"),
            "skills": payload.get("skills"),
            "total": payload.get("total"),
            "drawers_evaluated": payload.get("drawers_evaluated"),
            "cases_run": payload.get("cases_run"),
            "passed": payload.get("passed"),
            "precision": payload.get("precision"),
            "recall": payload.get("recall"),
            "skill_eval_summary": payload.get("skill_eval_summary"),
            "results": (
                [
                    {
                        k: item.get(k)
                        for k in ("skill", "ok", "exempt", "total", "passed", "precision", "recall")
                        if item.get(k) is not None
                    }
                    for item in payload["results"]
                    if isinstance(item, Mapping)
                ]
                if isinstance(payload.get("results"), list)
                else payload.get("results")
            ),
            "failures": payload.get("failures") if isinstance(payload.get("failures"), list) else payload.get("failures"),
            "findings": len(payload.get("findings", [])) if isinstance(payload.get("findings"), list) else payload.get("findings"),
            "advisories": len(payload.get("advisories", [])) if isinstance(payload.get("advisories"), list) else payload.get("advisories"),
            "advisory_counts": (
                {
                    code: sum(1 for item in payload["advisories"] if isinstance(item, Mapping) and item.get("code") == code)
                    for code in sorted({str(item.get("code")) for item in payload["advisories"] if isinstance(item, Mapping) and item.get("code")})
                }
                if isinstance(payload.get("advisories"), list)
                else None
            ),
        }
        text = json.dumps({key: value for key, value in summary.items() if value is not None}, ensure_ascii=False, separators=(",", ":"))
    print(text)


def _git_head_sha(path: Path) -> str:
    cur = path.resolve()
    while cur != cur.parent:
        git_dir = cur / ".git"
        if git_dir.is_dir():
            head = git_dir / "HEAD"
            try:
                value = head.read_text(encoding="utf-8").strip()
                if value.startswith("ref: "):
                    ref = git_dir / value[5:]
                    if ref.is_file():
                        return ref.read_text(encoding="utf-8").strip()
                    packed = git_dir / "packed-refs"
                    if packed.is_file():
                        for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                            if line and not line.startswith("#") and not line.startswith("^") and " " in line:
                                sha, name = line.split(" ", 1)
                                if name == value[5:]:
                                    return sha
                elif value:
                    return value
            except OSError:
                pass
            return ""
        cur = cur.parent
    return ""


def _watermark_fingerprint(repo: str | Path | None, mode: str, args_key: Mapping[str, Any]) -> str:
    roots = package_roots(repo=repo)
    base = Path(repo).expanduser().resolve() if repo else ROOT
    records: list[tuple[str, int, int, str]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() and not path.is_symlink():
                continue
            if (
                path.name != "SKILL.md"
                and path.name != "plugin.json"
                and not (path.parent.name == "references" and path.suffix in REFERENCE_SUFFIXES)
                and not ("scripts" in path.parts and (path.suffix in SCRIPT_SUFFIXES or path.suffix in {".json", ".md"}))
                and not ("tests" in path.parts and path.suffix in {".py", ".sh", ".ts", ".md", ".json", ".yaml", ".yml", ".csv", ".txt"})
            ):
                continue
            try:
                stat = path.stat()
                target = os.readlink(path) if path.is_symlink() else ""
                rel = str(path.relative_to(base)) if path.is_relative_to(base) else str(path)
                records.append((rel, stat.st_mtime_ns, stat.st_size, target))
            except OSError:
                records.append((str(path), -1, -1, "unreadable"))
    if repo:
        for sub in ("Apps", "Sources", "Packages"):
            sub_root = base / sub
            if not sub_root.is_dir():
                continue
            for swift in sorted(sub_root.rglob("*.swift")):
                if not swift.is_file():
                    continue
                try:
                    stat = swift.stat()
                    records.append((swift.relative_to(base).as_posix(), stat.st_mtime_ns, stat.st_size, ""))
                except OSError:
                    records.append((str(swift), -1, -1, "unreadable"))
    script_sha = hashlib.sha256(
        b"".join(p.read_bytes() for p in sorted([*Path(__file__).parent.glob("*.py"), *Path(__file__).parent.parent.glob("*.py")]) if p.is_file())
    ).hexdigest()
    relations_env_path = ""
    for _ek, _ev in os.environ.items():
        if _ek.upper() == "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH" and str(_ev or "").strip():
            relations_env_path = str(Path(str(_ev).strip()).expanduser())
            break
    relations_file = Path(relations_env_path) if relations_env_path else (Path.home() / ".local" / "state" / "wat-context" / "private-relations.json")
    try:
        relations_sha = hashlib.sha256(relations_file.read_bytes()).hexdigest() if relations_file.is_file() else "absent"
    except OSError:
        relations_sha = "unreadable"
    payload = {
        "script_sha256": script_sha,
        "relations_sha256": relations_sha,
        "mode": mode,
        "args": dict(args_key),
        "records": records,
        "git_head": _git_head_sha(base),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _cache_path(mode: str, repo: str | Path | None, args_key: Mapping[str, Any]) -> Path:
    identity = {"mode": mode, "repo": str(Path(repo).expanduser().resolve()) if repo else str(ROOT), "args": dict(args_key)}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{mode}-{digest}.json"


def _cache_read(mode: str, repo: str | Path | None, args_key: Mapping[str, Any], *, no_cache: bool = False) -> Any:
    if no_cache:
        return None
    path = _cache_path(mode, repo, args_key)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(doc.get("created", 0)) <= CACHE_TTL_SECONDS and doc.get("fingerprint") == _watermark_fingerprint(repo, mode, args_key):
            return doc.get("payload")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return None


def _cache_write(mode: str, repo: str | Path | None, args_key: Mapping[str, Any], payload: Any) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _cache_path(mode, repo, args_key)
        path.write_text(json.dumps({"created": time.time(), "fingerprint": _watermark_fingerprint(repo, mode, args_key), "payload": payload}, ensure_ascii=False), encoding="utf-8")
    except (OSError, TypeError, ValueError):
        pass


def _enrich_finding(finding: dict[str, Any]) -> dict[str, Any]:
    code = str(finding.get("code", ""))
    ref, hint = VALVE_FINDING_GUIDANCE.get(
        code,
        (VALVE_REFERENCE_BASE, "Inspect skills/skill-contract/references/valves-and-metabolism.md for contract limits."),
    )
    finding.setdefault("reference", ref)
    finding.setdefault("hint", hint)
    return finding


def package_roots(repo: str | Path | None = None) -> list[Path]:
    if repo is not None:
        repo_path = Path(repo).expanduser().resolve()
        if repo_path.name == "skills" and not (repo_path / "SKILL.md").exists():
            repo_path = repo_path.parent
        return [
            candidate
            for candidate in (repo_path / "skills", repo_path / ".agents" / "skills")
            if candidate.is_dir()
        ]
    roots = [ROOT / "skills"]
    for candidate in (
        ROOT / "Skills" / "skills" / "meta",
        ROOT / "Skills" / "skills" / "repo",
        ROOT.parent / "Skills" / "skills" / "meta",
        ROOT.parent / "Skills" / "skills" / "repo",
        ROOT.parent.parent / "Skills" / "skills" / "meta",
        ROOT.parent.parent / "Skills" / "skills" / "repo",
    ):
        if candidate.is_dir() and candidate not in roots:
            roots.append(candidate)
    return roots


def _resolve_skill_dir(skill: str, repo: str | Path | None = None, create: bool = False) -> Path:
    if repo is None:
        for root in package_roots():
            if (root / skill / "SKILL.md").is_file() or (root / skill).is_dir():
                return root / skill
        return ROOT / "skills" / skill
    repo_path = Path(repo).expanduser().resolve()
    candidates = [repo_path / "skills" / skill, repo_path / ".agents" / "skills" / skill]
    for base in (repo_path / "skills", repo_path / ".agents" / "skills"):
        if base.is_dir():
            candidates.extend(sub / skill for sub in sorted(base.iterdir()) if sub.is_dir())
    for candidate in candidates:
        if (candidate / "SKILL.md").is_file() or candidate.is_dir():
            return candidate
    if create:
        if (repo_path / ".agents" / "skills").is_dir() and not (repo_path / "skills").is_dir():
            return repo_path / ".agents" / "skills" / skill
        return repo_path / "skills" / skill
    return candidates[0]


THIRD_PARTY_AUTHOR_RE = re.compile(r'^\s*author\s*:\s*["\']?github-spec-kit["\']?\s*$')


def _is_third_party_managed_skill(pkg_dir: Path, repo_root: Path | None) -> bool:
    if repo_root is None:
        return False
    md = pkg_dir / "SKILL.md"
    try:
        lines = md.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None and any(THIRD_PARTY_AUTHOR_RE.match(ln) for ln in lines[1:end]):
            return True
    if not pkg_dir.name.startswith("speckit-"):
        return False
    integrations = repo_root / ".specify" / "integrations"
    if not integrations.is_dir():
        return False
    candidates = set()
    for cand in (md, md.resolve(), pkg_dir.resolve() / "SKILL.md"):
        try:
            candidates.add(cand.relative_to(repo_root).as_posix())
        except ValueError:
            continue
    if not candidates:
        return False
    for manifest in sorted(integrations.glob("*.manifest.json")):
        try:
            files = json.loads(manifest.read_text(encoding="utf-8")).get("files")
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
        if isinstance(files, Mapping) and any(str(rel).strip().removeprefix("./").lstrip("/") in candidates for rel in files):
            return True
    return False


def _discover_packages(skill: str | None = None, repo: str | Path | None = None) -> list[Path]:
    if skill:
        return [_resolve_skill_dir(skill, repo=repo, create=False)]
    repo_root = Path(_normalize_repo_path(repo)).resolve() if repo is not None else None
    seen: set[Path] = set()
    seen_names: set[str] = set()
    packages: list[Path] = []
    for root in package_roots(repo=repo):
        if not root.is_dir():
            continue
        for p in sorted(root.iterdir()):
            if p.is_dir() and (p / "SKILL.md").exists():
                if repo_root is not None and _is_third_party_managed_skill(p, repo_root):
                    continue
                resolved = p.resolve()
                if resolved not in seen and p.name not in seen_names:
                    seen.add(resolved)
                    seen_names.add(p.name)
                    packages.append(p)
    return packages


def _find_git_root_and_rel_path(pkg_dir: Path, repo: str | Path | None = None) -> tuple[Path | None, str]:
    target = pkg_dir.resolve()
    if repo is not None:
        cand_repo = Path(repo).expanduser().resolve()
        if (cand_repo / ".git").exists():
            try:
                return cand_repo, target.relative_to(cand_repo).as_posix()
            except ValueError:
                pass
    cur = target
    while cur != cur.parent:
        if (cur / ".git").exists():
            try:
                return cur, target.relative_to(cur).as_posix()
            except ValueError:
                break
        cur = cur.parent
    return None, f"skills/{pkg_dir.name}"


def _content_hash_subtree(pkg_dir: Path) -> str:
    h = hashlib.sha256()
    if pkg_dir.is_dir():
        for fpath in sorted(pkg_dir.rglob("*")):
            if not fpath.is_file() or "__pycache__" in fpath.parts or fpath.name.startswith("."):
                continue
            try:
                rel = fpath.relative_to(pkg_dir).as_posix()
                h.update(rel.encode("utf-8") + b"\0" + fpath.read_bytes() + b"\0")
            except OSError:
                continue
    return h.hexdigest()[:7]


def resolve_skill_version(
    skill_or_dir: str | Path,
    *,
    repo: str | Path | None = None,
) -> dict[str, Any]:
    """Compute deterministic per-skill version fingerprint `v<commit_count>@<subtree_sha>` + `plugin_version`."""
    if isinstance(skill_or_dir, Path):
        pkg_dir = skill_or_dir
        skill_name = pkg_dir.name
    else:
        skill_name = str(skill_or_dir).strip().lstrip("/")
        if skill_name in {"goal-target-task", "goal-task"}:
            skill_name = "team-lead"
        pkg_dir = _resolve_skill_dir(skill_name, repo=repo, create=False)

    plugin_version = "1.0.0"
    manifest_path = pkg_dir / ".claude-plugin" / "plugin.json"
    if manifest_path.is_file():
        try:
            mdoc = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(mdoc, Mapping):
                raw_ver = str(mdoc.get("version") or "").strip()
                if raw_ver:
                    plugin_version = raw_ver
        except (OSError, json.JSONDecodeError):
            pass

    git_root, rel_path = _find_git_root_and_rel_path(pkg_dir, repo=repo)
    commit_count = 0
    subtree_sha = ""
    last_modified_epoch: int | None = None
    source = "content_hash_fallback"

    if git_root is not None and pkg_dir.is_dir():
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        try:
            cnt_proc = subprocess.run(
                ["git", "--no-optional-locks", "rev-list", "--count", "HEAD", "--", rel_path],
                cwd=git_root,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if cnt_proc.returncode == 0 and cnt_proc.stdout.strip().isdigit():
                commit_count = int(cnt_proc.stdout.strip())
            tree_proc = subprocess.run(
                ["git", "--no-optional-locks", "rev-parse", "--short", f"HEAD:{rel_path}"],
                cwd=git_root,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if tree_proc.returncode == 0 and tree_proc.stdout.strip():
                subtree_sha = tree_proc.stdout.strip()
            ts_proc = subprocess.run(
                ["git", "--no-optional-locks", "log", "-1", "--format=%ct", "--", rel_path],
                cwd=git_root,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if ts_proc.returncode == 0 and ts_proc.stdout.strip().isdigit():
                last_modified_epoch = int(ts_proc.stdout.strip())
            if commit_count > 0 and subtree_sha:
                source = "git_subtree"
        except (OSError, subprocess.SubprocessError):
            pass

    if not subtree_sha:
        subtree_sha = _content_hash_subtree(pkg_dir)
    if commit_count <= 0:
        commit_count = 1 if pkg_dir.is_dir() else 0
    if last_modified_epoch is None and (pkg_dir / "SKILL.md").is_file():
        try:
            last_modified_epoch = int((pkg_dir / "SKILL.md").stat().st_mtime)
        except OSError:
            last_modified_epoch = None

    skill_version = f"v{commit_count}@{subtree_sha}"
    return {
        "ok": pkg_dir.is_dir() and (pkg_dir / "SKILL.md").is_file(),
        "skill": skill_name,
        "skill_version": skill_version,
        "commit_count": commit_count,
        "subtree_sha": subtree_sha,
        "plugin_version": plugin_version,
        "last_modified_epoch": last_modified_epoch,
        "source": source,
    }


def resolve_all_skill_versions(repo: str | Path | None = None, *, no_cache: bool = False) -> dict[str, dict[str, Any]]:
    repo = _normalize_repo_path(repo)
    args_key = {"repo": str(repo or ""), "all": True}
    cached = _cache_read("versions", repo, args_key, no_cache=no_cache)
    if isinstance(cached, dict):
        return cached
    packages = _discover_packages(skill=None, repo=repo)
    if len(packages) <= 1:
        values = [resolve_skill_version(pkg, repo=repo) for pkg in packages]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(packages))) as pool:
            values = list(pool.map(lambda pkg: resolve_skill_version(pkg, repo=repo), packages))
    result = {pkg.name: info for pkg, info in zip(packages, values)}
    _cache_write("versions", repo, args_key, result)
    return result


def version_cmd(args: argparse.Namespace) -> int:
    repo_arg = _normalize_repo_path(getattr(args, "repo", None))
    raw_skill = getattr(args, "skill", None)
    raw_skills = getattr(args, "skills", None)
    selected_names: list[str] = []
    for item in (raw_skills, raw_skill):
        if item is None:
            continue
        chunks = item if isinstance(item, (list, tuple)) else [item]
        for chunk in chunks:
            for part in str(chunk or "").split(","):
                tok = part.strip()
                if tok and tok not in selected_names:
                    selected_names.append(tok)
    if len(selected_names) == 1 and not getattr(args, "all", False):
        info = resolve_skill_version(selected_names[0], repo=repo_arg)
        _emit_json(info, args)
        return 0 if info["ok"] else 1
    if len(selected_names) > 1 and not getattr(args, "all", False):
        infos = {name: resolve_skill_version(name, repo=repo_arg) for name in selected_names}
        ok = all(item["ok"] for item in infos.values())
        payload = {
            "ok": ok,
            "count": len(infos),
            "skills": [infos[k] for k in sorted(infos)],
            "versions": {k: v["skill_version"] for k, v in sorted(infos.items())},
        }
        _emit_json(payload, args)
        return 0 if ok else 1
    versions_map = resolve_all_skill_versions(repo=repo_arg, no_cache=bool(getattr(args, "no_cache", False)))
    payload = {
        "ok": True,
        "count": len(versions_map),
        "skills": [versions_map[k] for k in sorted(versions_map)],
        "versions": {k: v["skill_version"] for k, v in sorted(versions_map.items())},
    }
    _emit_json(payload, args)
    return 0


def init_skill(args: argparse.Namespace) -> int:
    target = _resolve_skill_dir(args.skill, repo=getattr(args, "repo", None), create=True)
    target.mkdir(parents=True, exist_ok=True)
    for dirname in (".claude-plugin", "references", "scripts"):
        (target / dirname).mkdir(exist_ok=True)
    design = " Design skills use an 80-line L0 budget." if args.design else ""
    (target / "SKILL.md").write_text(
        f'---\nname: {args.skill}\ndescription: "{args.skill} skill."\n---\n\n'
        f"# {args.skill}\n\nProgressive disclosure entry point for the {args.category} category.{design}\n\n"
        "Read references on demand; keep deterministic checks in scripts.\n",
        encoding="utf-8",
    )
    version = str(getattr(args, "version", None) or "1.0.0").strip()
    if not SEMVER_RE.fullmatch(version):
        raise SystemExit(f"invalid semantic version: {version!r} (expected X.Y.Z)")
    manifest = {"name": args.skill, "description": f"{args.skill} skill", "version": version, "category": args.category}
    (target / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    _emit_json({"ok": True, "skill": args.skill, "path": str(target)}, args)
    return 0



__all__ = [name for name in globals() if not name.startswith("__")]
