#!/usr/bin/env python3
"""Deterministic completion gate for synthesized deep-research reports."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

SCHEMA = "deep-research-report-validation/v1"
CITATION_RE = re.compile(r"\[(\d+)\]")
URL_RE = re.compile(r"https?://[^\s)>\]]+")
LABEL_RE = re.compile(r"\b(HIGH|MEDIUM|LOW|CONTESTED)\b", re.IGNORECASE)
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
REF_RE = re.compile(r"^\s*(?:[-*+]\s*)?\[?(\d+)\]?(?:[.):]\s*|\s+)(.*)$")
PLACEHOLDER_RES = (
    re.compile(r"\b(?:TODO|TBD)\b", re.IGNORECASE),
    re.compile(r"\{(?:topic|结论)\}", re.IGNORECASE),
    re.compile(r"\{\s*\.\.\.\s*\}"),
    re.compile(r"^\s*\|\s*\.\.\.\s*\|", re.MULTILINE),
    re.compile(r"\]\(\s*\)"),
    re.compile(r"https?://\.\.\.", re.IGNORECASE),
)
UNVERIFIED_RES = (
    re.compile(r"未经独立(?:核查|验证)"),
    re.compile(r"未核查"),
    re.compile(r"\bunverified\b", re.IGNORECASE),
    re.compile(r"skip_phase2_adversarial", re.IGNORECASE),
    re.compile(r"单模型自查"),
    re.compile(r"single[- ]model", re.IGNORECASE),
    re.compile(r"skipped\s+(?:independent\s+)?verification", re.IGNORECASE),
)


def _line_number(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _heading_title(raw: str) -> str:
    title = re.sub(r"[^\w\s&]", " ", raw, flags=re.UNICODE)
    return re.sub(r"\s+", " ", title).strip().lower()


def _find_sections(lines: list[str]) -> list[tuple[str, int, int, int]]:
    headings: list[tuple[str, int, int]] = []
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if match:
            level = len(line.lstrip().split(maxsplit=1)[0])
            headings.append((_heading_title(match.group(1)), index, level))
    sections = []
    for pos, (title, start, level) in enumerate(headings):
        end = len(lines)
        for _, next_start, next_level in headings[pos + 1:]:
            if next_level <= level:
                end = next_start
                break
        sections.append((title, start, level, end))
    return sections


def _section_ranges(lines: list[str], labels: tuple[str, ...]) -> list[tuple[int, int, int]]:
    ranges = []
    for title, start, _, end in _find_sections(lines):
        if any(label in title for label in labels):
            ranges.append((start, start + 1, end))
    return ranges


def _in_ranges(index: int, ranges: list[tuple[int, int, int]]) -> bool:
    return any(start <= index < end for _, start, end in ranges)


def _normalize_url(raw: str) -> str:
    value = raw.rstrip(".,;:")
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    path = re.sub(r"/+", "/", parsed.path.rstrip("/")) or "/"
    try:
        parsed_port = parsed.port
    except ValueError:
        parsed_port = None
    port = f":{parsed_port}" if parsed_port else ""
    return urlunsplit((parsed.scheme.lower(), f"{host}{port}", path, "", ""))


def _line_sources(line: str) -> list[str]:
    return [_normalize_url(match.group(0)) for match in URL_RE.finditer(line)]


def _reference_entries(lines: list[str], ranges: list[tuple[int, int, int]]) -> dict[int, dict[str, Any]]:
    entries: dict[int, dict[str, Any]] = {}
    current: int | None = None
    for index, line in enumerate(lines):
        if not _in_ranges(index, ranges):
            continue
        match = REF_RE.match(line)
        if match:
            current = int(match.group(1))
            entries[current] = {
                "line": index + 1,
                "text": match.group(2),
                "urls": _line_sources(match.group(2)),
                "paths": _local_paths(match.group(2)),
            }
        elif current is not None and line.strip() and not HEADING_RE.match(line):
            entries[current]["text"] += " " + line.strip()
            entries[current]["urls"].extend(_line_sources(line))
            entries[current]["paths"].extend(_local_paths(line))
    return entries


def _citation_ids(text: str) -> list[int]:
    return list(dict.fromkeys(int(value) for value in CITATION_RE.findall(text)))


def _local_paths(text: str) -> list[str]:
    paths = re.findall(r"(?:\./|\.\./)[^\s)>]+", text)
    targets = re.findall(r"\[[^\]]*\]\(([^)]+)\)", text)
    for target in targets:
        if (
            target
            and target.lower() not in {"url", "tbd", "todo"}
            and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target)
            and (target.startswith(("./", "../", "/")) or "/" in target or target.lower().endswith((".md", ".txt", ".pdf", ".json", ".csv", ".html")))
        ):
            paths.append(target)
    normalized = [value for path in paths if (value := re.sub(r"[?#].*$", "", path).rstrip("/."))]
    return list(dict.fromkeys(normalized))


def _has_local_path(text: str) -> bool:
    return bool(_local_paths(text))


def validate(text: str, mode: str = "standard", unverified: bool = False, strict: bool = False) -> dict[str, Any]:
    lines = text.splitlines()
    is_unverified = unverified or any(pattern.search(text) for pattern in UNVERIFIED_RES)
    _ = strict  # Reserved for future strict-only checks without weakening standard validation.
    sections: dict[str, list[tuple[int, int, int]]] = {
        "executive_summary": _section_ranges(lines, ("执行摘要", "executive summary")),
        "findings": _section_ranges(lines, ("生态矩阵", "ecosystem matrix") if mode == "landscape" else ("详细发现", "detailed findings")),
        "confidence": _section_ranges(lines, ("置信度总结", "置信度", "confidence")),
        "references": _section_ranges(lines, ("参考来源", "references", "sources")),
        "limitations": _section_ranges(lines, ("局限性", "信息缺口", "limitations")),
    }
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def add(code: str, line: int, message: str, fix: str) -> None:
        violations.append({"code": code, "line": line, "message": message, "fix": fix})

    for name, ranges in sections.items():
        if not ranges:
            add("MISSING_REQUIRED_SECTION", 1, f"Missing required section: {name}", f"Add the required {name} heading and content.")

    references = _reference_entries(lines, sections["references"])
    for citation_id, entry in references.items():
        if not entry["urls"] and not _has_local_path(entry["text"]):
            add("REFERENCE_MISSING_LOCATION", entry["line"], f"Reference [{citation_id}] lacks a URL or local path.", "Add an explicit URL or verifiable local path.")

    for pattern in PLACEHOLDER_RES:
        for match in pattern.finditer(text):
            add("UNFILLED_PLACEHOLDER", _line_number(text, match.start()), f"Unfilled placeholder marker: {match.group(0)}", "Replace the placeholder with completed report content.")
    for index, line in enumerate(lines):
        if (_in_ranges(index, sections["confidence"]) or _in_ranges(index, sections["references"])) and re.fullmatch(r"\s*(?:[-*+]\s*)?(?:\|\s*)?\.\.\.(?:\s*\|)?\s*", line):
            add("UNFILLED_PLACEHOLDER", index + 1, "Stub ellipsis row is unfilled.", "Replace the stub row with completed content.")

    citations: list[int] = []
    for index, line in enumerate(lines):
        if not _in_ranges(index, sections["references"]):
            citations.extend(_citation_ids(line))
    for citation_id in sorted(set(citations) - set(references)):
        for index, line in enumerate(lines):
            if f"[{citation_id}]" in line and not _in_ranges(index, sections["references"]):
                add("DANGLING_CITATION", index + 1, f"Citation [{citation_id}] has no matching reference entry.", f"Add reference [{citation_id}] or remove the citation.")
                break

    high_lines = 0
    claim_lines = 0
    for index in sorted(set(i for ranges in sections.values() for _, start, end in ranges for i in range(start, end))):
        line = lines[index]
        labels = [value.upper() for value in LABEL_RE.findall(line)]
        is_bullet = bool(re.match(r"^\s*(?:[-*+]\s+|\|)", line))
        if not labels:
            continue
        if is_bullet and _in_ranges(index, sections["findings"]):
            claim_lines += 1
            ids = _citation_ids(line)
            if not ids and not _line_sources(line):
                add("UNCITED_CONFIDENCE_CLAIM", index + 1, "Confidence-labelled finding has no citation or inline URL.", "Cite at least one numbered reference or inline URL.")
        if "CONTESTED" in labels and (is_bullet or _in_ranges(index, sections["confidence"])):
            ids = _citation_ids(line)
            source_keys = {
                source
                for citation in ids if citation in references
                for source in references[citation].get("urls", []) + references[citation].get("paths", [])
            }
            source_keys.update(_line_sources(line))
            rationale = bool(re.search(r"A\s*方.*B\s*方|\bboth sides?\b|\bdisagree\w*\b|争议|分歧.*(?:原因|理由)", line, re.IGNORECASE))
            if len(source_keys) < 2 and not rationale:
                add("CONTESTED_WITHOUT_RATIONALE", index + 1, "CONTESTED finding lacks two sides or two sources.", "Add citations for both sides or state their disagreement rationale.")
        if "HIGH" not in labels:
            continue
        if _in_ranges(index, sections["findings"]) or _in_ranges(index, sections["confidence"]):
            high_lines += 1
            ids = _citation_ids(line)
            locations = [
                source
                for citation in ids if citation in references
                for source in references[citation].get("urls", []) + references[citation].get("paths", [])
            ]
            source_keys = set(locations)
            source_keys.update(_line_sources(line))
            if len(locations) != len(set(locations)):
                add("DUPLICATE_HIGH_SOURCE", index + 1, "HIGH confidence inflates independent sources with duplicate URLs.", "Replace duplicate references with distinct independent URLs.")
            if len(source_keys) < 2:
                add("HIGH_INSUFFICIENT_SOURCES", index + 1, "HIGH confidence has fewer than two independent cited sources.", "Cite at least two distinct independent sources or lower the grade.")
            if is_unverified:
                add("UNVERIFIED_HIGH", index + 1, "HIGH confidence is not allowed for an unverified report.", "Complete independent verification or downgrade the finding to MEDIUM or below.")

    for index, line in enumerate(lines):
        if _in_ranges(index, sections["confidence"]) and re.search(r"\bREFUTED\b", line, re.IGNORECASE) and re.search(r"\b(?:HIGH|MEDIUM)\b", line, re.IGNORECASE):
            add("REFUTED_CONFIDENCE_TOO_HIGH", index + 1, "REFUTED verdict cannot be graded HIGH or MEDIUM.", "Use LOW or remove the incompatible verdict/grade pairing.")

    violations.sort(key=lambda item: (item["line"], item["code"]))
    return {
        "schema": SCHEMA,
        "ok": not violations,
        "mode": mode,
        "summary": f"{len(violations)} violation(s), {len(warnings)} warning(s)",
        "metrics": {
            "section_count": sum(bool(value) for value in sections.values()),
            "reference_count": len(references),
            "citation_count": len(citations),
            "confidence_claim_count": claim_lines,
            "high_claim_count": high_lines,
            "unverified": is_unverified,
        },
        "violations": violations,
        "warnings": warnings,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", help="report Markdown file, or - for stdin")
    parser.add_argument("--input", dest="input_path", help="report Markdown file, or - for stdin")
    parser.add_argument("--mode", choices=("standard", "landscape"), default="standard")
    verification = parser.add_mutually_exclusive_group()
    verification.add_argument("--verified", action="store_true", help="force verified mode")
    verification.add_argument("--unverified", action="store_true", help="force downgraded unverified mode")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true", help="emit JSON (JSON is always emitted)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.report and args.input_path:
        parser.error("provide the report either positionally or with --input, not both")
    source = args.input_path or args.report or "-"
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(json.dumps({"schema": SCHEMA, "ok": False, "error": f"Unable to read input: {exc}"}, ensure_ascii=False))
        return 2
    if not text.strip():
        print(json.dumps({"schema": SCHEMA, "ok": False, "error": "Input is empty"}, ensure_ascii=False))
        return 2
    unverified = args.unverified and not args.verified
    result = validate(text, mode=args.mode, unverified=unverified, strict=args.strict)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
