#!/usr/bin/env python3
"""Deterministic, zero-execution validation for collected-tools stockpiles."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

_GITHUB_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^\s<>`'\")\],;]+)?", re.I)
_LOCAL_PATH_RE = re.compile(r"(?i)/(?:Users|home)/[A-Za-z0-9_.-]+/")
_FORBIDDEN_EXEC_RE = re.compile(r"(?i)(?:^|[\s`$])(?:npm|pip3?|brew)\s+install\b|(?:^|[\s`$])git\s+clone\b", re.M)
_MAX_FINDINGS = 80


def canonicalize_github_url(url: str) -> str:
    """Return a stable GitHub repository URL or a slash-trimmed external URL."""
    clean = str(url or "").strip()
    try:
        parts = urlsplit(clean)
    except ValueError:
        return clean.rstrip("/")
    host = (parts.hostname or "").casefold()
    if host != "github.com" or parts.scheme.casefold() not in {"http", "https"}:
        return clean.rstrip("/")
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2:
        return clean.rstrip("/")
    repo = segments[1][:-4] if segments[1].casefold().endswith(".git") else segments[1]
    return f"https://github.com/{segments[0]}/{repo}"


def _finding(code: str, note: str, *, line: int | None = None, detail: str = "") -> dict[str, Any]:
    item: dict[str, Any] = {"code": code, "note": note}
    if line is not None:
        item["line"] = line
    if detail:
        item["detail"] = detail[:180]
    return item


def _bounded_payload(findings: list[dict[str, Any]], notes_checked: int) -> dict[str, Any]:
    visible = findings[:_MAX_FINDINGS]
    truncated = len(findings) > len(visible)
    payload = {
        "ok": not findings,
        "status": "ok" if not findings else "validation_failed",
        "zero_execution": True,
        "corpus_scope": "collected-tools",
        "notes_checked": notes_checked,
        "finding_count": len(findings),
        "findings": visible,
    }
    if truncated:
        payload["truncated"] = True
    while len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 12_000 and payload["findings"]:
        payload["findings"].pop()
        payload["truncated"] = True
    return payload


def validate_tool_vault(vault_dir: Path, *, assert_dir_fn: Callable[[Path], Path]) -> dict[str, Any]:
    """Validate one local stockpile without importing or executing any saved content."""
    safe_dir = Path(assert_dir_fn(Path(vault_dir).expanduser()))
    if safe_dir.is_symlink() or not safe_dir.is_dir():
        return {
            "ok": False,
            "status": "invalid_vault_dir",
            "zero_execution": True,
            "corpus_scope": "collected-tools",
            "notes_checked": 0,
            "finding_count": 0,
            "findings": [],
        }

    readme_path = safe_dir / "README.md"
    try:
        readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() and not readme_path.is_symlink() else ""
        notes = sorted(
            p for p in safe_dir.iterdir()
            if p.suffix.casefold() == ".md" and p.name != "README.md" and not p.name.startswith(".") and not p.is_symlink()
        )
    except OSError:
        return {
            "ok": False,
            "status": "invalid_vault_dir",
            "zero_execution": True,
            "corpus_scope": "collected-tools",
            "notes_checked": 0,
            "finding_count": 0,
            "findings": [],
        }

    findings: list[dict[str, Any]] = []
    repo_owners: dict[str, str] = {}
    for note in notes:
        try:
            text = note.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            findings.append(_finding("unreadable_note", note.name))
            continue
        if note.name not in readme:
            findings.append(_finding("unindexed_note", note.name))
        if "実際に使ったメモ" not in text:
            findings.append(_finding("missing_usage_notes_section", note.name))
        for match in _LOCAL_PATH_RE.finditer(text):
            findings.append(_finding("local_path_leak", note.name, line=text.count("\n", 0, match.start()) + 1))
        for match in _FORBIDDEN_EXEC_RE.finditer(text):
            findings.append(_finding("forbidden_install_command", note.name, line=text.count("\n", 0, match.start()) + 1))
        for line_no, line in enumerate(text.splitlines(), 1):
            for match in _GITHUB_URL_RE.finditer(line):
                raw = match.group(0).rstrip("/.,;:)]}")
                canonical = canonicalize_github_url(raw)
                if canonical != raw:
                    findings.append(_finding("uncanonicalized_github_url", note.name, line=line_no, detail=canonical))
                key = urlsplit(canonical).path.casefold()
                previous = repo_owners.get(key)
                if previous is not None and previous != note.name:
                    findings.append(_finding("duplicate_repo_url", note.name, line=line_no, detail=canonical))
                else:
                    repo_owners[key] = note.name
    return _bounded_payload(findings, len(notes))
