"""Zero-PII role-abstraction and local private-relations gate for skill-contract."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from .core_common import REFERENCE_SUFFIXES, SCRIPT_SUFFIXES, _enrich_finding

PRIVATE_RELATIONS_DISPLAY_PATH = "~/.local/state/wat-context/private-relations.json"
PRIVATE_RELATIONS_ENV_KEYS = (
    "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH",
    "SKILL_CONTRACT_PRIVATE_RELations_PATH",
)
TEST_TEXT_SUFFIXES = {".py", ".sh", ".ts", ".md", ".json", ".yaml", ".yml", ".csv", ".txt"}

EMAIL_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])(?P<local>[A-Za-z0-9][A-Za-z0-9._%+-]*)"
    r"@(?P<domain>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+)"
    r"(?![A-Za-z0-9._%+-])"
)

ALLOWED_EXACT_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "example.invalid",
        "users.noreply.github.com",
        "noreply.github.com",
        "multica.local",
    }
)
ALLOWED_EMAIL_DOMAIN_SUFFIXES = (
    ".example",
    ".invalid",
    ".test",
    ".localhost",
)
# Systemd template unit tokens like `openvpn@server-udp.service` are service names, not emails.
NON_EMAIL_TLDS = frozenset({"service", "socket", "target", "timer", "mount", "path", "slice", "scope"})

FORBIDDEN_CORPORATE_OR_PERSONAL_DOMAINS = frozenset(
    {
        "microsoft.com",
        "gmail.com",
        "googlemail.com",
        "qq.com",
        "163.com",
        "126.com",
        "foxmail.com",
        "icloud.com",
        "me.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "proton.me",
        "protonmail.com",
    }
)


def resolve_private_relations_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve local private-relations JSON path, honoring case-insensitive env overrides."""
    environ = os.environ if env is None else env
    for key in PRIVATE_RELATIONS_ENV_KEYS:
        raw = str(environ.get(key) or "").strip()
        if raw:
            return Path(raw).expanduser()
    for key, val in environ.items():
        if key.upper() == "SKILL_CONTRACT_PRIVATE_RELATIONS_PATH" and str(val or "").strip():
            return Path(str(val).strip()).expanduser()
    return Path.home() / ".local" / "state" / "wat-context" / "private-relations.json"


def private_relations_fingerprint(env: Mapping[str, str] | None = None) -> str:
    """Return a non-PII SHA-256 fingerprint of the active private-relations file (or 'absent')."""
    path = resolve_private_relations_path(env=env)
    try:
        if not path.is_file():
            return "absent"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def _collect_string_leaves(node: Any, out: list[str]) -> None:
    if isinstance(node, str):
        val = node.strip()
        if val:
            out.append(val)
    elif isinstance(node, (list, tuple, set)):
        for item in node:
            _collect_string_leaves(item, out)
    elif isinstance(node, Mapping):
        for val in node.values():
            _collect_string_leaves(val, out)


def load_private_relation_terms(path: Path | None = None, *, env: Mapping[str, str] | None = None) -> list[str]:
    """Load optional sensitive terms from private-relations.json; return [] cleanly when absent/unreadable."""
    target = path if path is not None else resolve_private_relations_path(env=env)
    try:
        if not target.is_file():
            return []
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(doc, Mapping):
        return []

    raw_terms: list[str] = []
    current_user = doc.get("current_user")
    if isinstance(current_user, Mapping):
        for field in ("aliases", "emails", "display_names"):
            _collect_string_leaves(current_user.get(field), raw_terms)

    roles = doc.get("roles")
    if isinstance(roles, Mapping):
        for role_val in roles.values():
            _collect_string_leaves(role_val, raw_terms)

    _collect_string_leaves(doc.get("sensitive_terms"), raw_terms)

    seen_lower: set[str] = set()
    normalized: list[str] = []
    for item in raw_terms:
        cleaned = item.strip()
        if len(cleaned) < 3:
            continue
        folded = cleaned.casefold()
        if folded not in seen_lower:
            seen_lower.add(folded)
            normalized.append(cleaned)
    return normalized


def _compile_sensitive_term_regex(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive boundary-aware matcher for a >=3-char sensitive term or email."""
    escaped = re.escape(term)
    if "@" in term:
        return re.compile(rf"(?<![A-Za-z0-9._%+-]){escaped}(?![A-Za-z0-9._%+-])", re.IGNORECASE)
    starts_word = term[0].isalnum() or term[0] == "_"
    ends_word = term[-1].isalnum() or term[-1] == "_"
    prefix = r"(?<![A-Za-z0-9_])" if starts_word else ""
    suffix = r"(?![A-Za-z0-9_])" if ends_word else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def _is_forbidden_non_example_email(local: str, domain: str, text: str, start_idx: int) -> bool:
    """Return True when `local@domain` is a non-example personal/corporate email."""
    # Ignore SSH git remotes such as `git@github.com:owner/repo.git` or `ssh://git@github.com/...`
    if local.lower() == "git" and domain.lower() == "github.com":
        after_idx = start_idx + len(local) + 1 + len(domain)
        before = text[max(0, start_idx - 6) : start_idx].lower()
        if before.endswith("ssh://") or (after_idx < len(text) and text[after_idx] in {":", "/"}):
            return False

    dom = domain.lower().strip(".")
    tld = dom.rsplit(".", 1)[-1] if "." in dom else dom
    if tld in NON_EMAIL_TLDS:
        return False
    if dom in ALLOWED_EXACT_EMAIL_DOMAINS:
        return False
    if any(dom.endswith(sfx) for sfx in ALLOWED_EMAIL_DOMAIN_SUFFIXES):
        return False
    if dom in FORBIDDEN_CORPORATE_OR_PERSONAL_DOMAINS or any(
        dom.endswith("." + corp) for corp in FORBIDDEN_CORPORATE_OR_PERSONAL_DOMAINS
    ):
        return True
    # Any other concrete non-example email domain inside skill packages is also disallowed unless RFC-reserved.
    return True


def _iter_skill_auditable_files(pkg_path: Path) -> list[tuple[Path, str]]:
    """Collect SKILL.md, references/**, scripts/**, and tests/** files inside a skill package."""
    skill = pkg_path.name
    root_kind = "skills" if pkg_path.parent.name == "skills" else ".agents/skills"
    targets: list[tuple[Path, str]] = []

    md = pkg_path / "SKILL.md"
    if md.is_file() and not md.is_symlink():
        targets.append((md, f"{root_kind}/{skill}/SKILL.md"))

    refs = pkg_path / "references"
    if refs.is_dir():
        for ref in sorted(refs.rglob("*")):
            if ref.is_symlink() or not ref.is_file() or ref.suffix not in REFERENCE_SUFFIXES:
                continue
            targets.append((ref, f"{root_kind}/{skill}/references/{ref.relative_to(refs).as_posix()}"))

    scripts = pkg_path / "scripts"
    if scripts.is_dir():
        for sc in sorted(scripts.rglob("*")):
            if sc.is_symlink() or not sc.is_file() or "__pycache__" in sc.parts:
                continue
            if sc.suffix not in SCRIPT_SUFFIXES and sc.suffix not in {".json", ".md"}:
                continue
            targets.append((sc, f"{root_kind}/{skill}/scripts/{sc.relative_to(scripts).as_posix()}"))

    tests = pkg_path / "tests"
    if tests.is_dir():
        for tf in sorted(tests.rglob("*")):
            if tf.is_symlink() or not tf.is_file() or "__pycache__" in tf.parts:
                continue
            if tf.suffix not in TEST_TEXT_SUFFIXES:
                continue
            targets.append((tf, f"{root_kind}/{skill}/tests/{tf.relative_to(tests).as_posix()}"))

    return targets


def scan_text_for_pii(text: str, *, sensitive_terms: list[str] | None = None,
                      env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Scan incoming sink text using the same privacy policy as package auditing."""
    terms = load_private_relation_terms(env=env) if sensitive_terms is None else sensitive_terms
    findings: list[dict[str, Any]] = []
    for term in terms:
        hit = _compile_sensitive_term_regex(term).search(text)
        if hit:
            findings.append({"code": "private-relation-term", "line": text.count("\n", 0, hit.start()) + 1})
            break
    for match in EMAIL_CANDIDATE_RE.finditer(text):
        if _is_forbidden_non_example_email(match.group("local"), match.group("domain"), text, match.start()):
            findings.append({"code": "non-example-email", "line": text.count("\n", 0, match.start()) + 1})
            break
    return findings


def assert_zero_pii(text: str, *, sensitive_terms: list[str] | None = None,
                    env: Mapping[str, str] | None = None) -> None:
    findings = scan_text_for_pii(text, sensitive_terms=sensitive_terms, env=env)
    if findings:
        raise ValueError("Zero-PII sink blocked: " + ", ".join(item["code"] for item in findings) +
                         "; replace private values with semantic roles")


def scan_package_zero_pii(
    pkg_path: Path,
    *,
    sensitive_terms: list[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Scan a skill package for local private-relations terms and forbidden non-example emails."""
    skill = pkg_path.name
    terms = load_private_relation_terms(env=env) if sensitive_terms is None else sensitive_terms
    compiled_terms = [(term, _compile_sensitive_term_regex(term)) for term in terms]

    findings: list[dict[str, Any]] = []
    for file_path, rel_file in _iter_skill_auditable_files(pkg_path):
        try:
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        # 1. Local private-relations.json sensitive-term hits (report without echoing raw PII value)
        matched_term_line: int | None = None
        for _term, pattern in compiled_terms:
            hit = pattern.search(text)
            if hit is not None:
                lineno = text.count("\n", 0, hit.start()) + 1
                matched_term_line = lineno if matched_term_line is None else min(matched_term_line, lineno)
        if matched_term_line is not None:
            findings.append(
                _enrich_finding(
                    {
                        "skill": skill,
                        "code": "private-relation-term",
                        "file": rel_file,
                        "line": matched_term_line,
                        "source": PRIVATE_RELATIONS_DISPLAY_PATH,
                    }
                )
            )

        # 2. Generic non-example email hygiene (active even in CI when private-relations.json is absent)
        for match in EMAIL_CANDIDATE_RE.finditer(text):
            local = match.group("local")
            domain = match.group("domain")
            if _is_forbidden_non_example_email(local, domain, text, match.start()):
                lineno = text.count("\n", 0, match.start()) + 1
                findings.append(
                    _enrich_finding(
                        {
                            "skill": skill,
                            "code": "non-example-email",
                            "file": rel_file,
                            "line": lineno,
                            "domain": domain.lower(),
                            "source": PRIVATE_RELATIONS_DISPLAY_PATH,
                        }
                    )
                )
                break

    return findings


def format_zero_pii_stderr(findings: list[dict[str, Any]], *, valve_reference: str) -> str:
    """Format a <=3-line self-disclosing stderr message for Zero-PII violations."""
    pii_codes = {"private-relation-term", "non-example-email"}
    pii_hits = [item for item in findings if item.get("code") in pii_codes]
    if not pii_hits:
        return ""
    sample = pii_hits[0]
    loc = f"{sample.get('file', '<skill>')}:{sample.get('line', 1)}"
    return (
        f"[skill-contract] {len(pii_hits)} Zero-PII violation(s) detected (first at {loc}).\n"
        f"Fix: replace hardcoded names/aliases/emails with semantic roles (`current_user`, `manager`, `1:1_direct`) backed by {PRIVATE_RELATIONS_DISPLAY_PATH}.\n"
        f"Reference: {valve_reference}#zero-pii-role-abstraction-contract\n"
    )


__all__ = [name for name in globals() if not name.startswith("__")]
