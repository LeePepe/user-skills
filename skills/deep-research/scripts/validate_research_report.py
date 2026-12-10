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
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
REF_RE = re.compile(r"^\s*(?:[-*+]\s*)?\[?(\d+)\]?(?:[.):]\s*|\s+)(.*)$")
BULLET_LABEL_RE = re.compile(r"^\s*[-*+]\s+(?:[^\w\s]+\s*)?\*{0,2}\[?(HIGH|MEDIUM|LOW|CONTESTED)\]?\*{0,2}\s*[:：\-—]")
TABLE_LABEL_CELL_RE = re.compile(r"^\s*(?:[^\w\s]+\s*)?\*{0,2}(HIGH|MEDIUM|LOW|CONTESTED)\*{0,2}\s*$")
TABLE_LABEL_PREFIX_RE = re.compile(r"^\s*(?:[^\w\s]+\s*)?\*{0,2}(HIGH|MEDIUM|LOW|CONTESTED)\*{0,2}\s*(?=[:：\-—]|\[\d+\])")
INDEPENDENT_COUNT_RE = re.compile(r"独立来源(?:数|数量)|independent\s+sources?\b|source\s+count\b", re.IGNORECASE)
NEGATED_UNVERIFIED_RE = re.compile(
    r"(?:\b(?:no|none|zero|0)\s+unverified\b|\bunverified(?:\s+claims)?\s*[:：]\s*(?:none|0)\b|无未核查|未核查(?:项|内容)?[:：]?\s*(?:无|0))", re.IGNORECASE
)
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
        if not match:
            continue
        level = len(line.lstrip().split(maxsplit=1)[0])
        if level >= 2:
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


def _reference_entries(
    lines: list[str], ranges: list[tuple[int, int, int]]
) -> tuple[dict[int, dict[str, Any]], list[tuple[int, int]]]:
    entries: dict[int, dict[str, Any]] = {}
    duplicates: list[tuple[int, int]] = []
    current: int | None = None
    for index, line in enumerate(lines):
        if not _in_ranges(index, ranges):
            continue
        match = REF_RE.match(line)
        if match:
            reference_id = int(match.group(1))
            if reference_id in entries:
                duplicates.append((reference_id, index + 1))
                current = None
                continue
            current = reference_id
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
    return entries, duplicates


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


def _contains_unverified_declaration(line: str) -> bool:
    if NEGATED_UNVERIFIED_RE.search(line):
        return False
    return any(pattern.search(line) for pattern in UNVERIFIED_RES)


def _is_unverified_report(
    lines: list[str], limitation_ranges: list[tuple[int, int, int]]
) -> bool:
    section_starts = [start for _, start, _, _ in _find_sections(lines)]
    metadata_end = min(section_starts, default=len(lines))
    if any(_contains_unverified_declaration(line) for line in lines[:metadata_end]):
        return True
    return any(
        _contains_unverified_declaration(lines[index])
        for _, start, end in limitation_ranges
        for index in range(start, end)
    )


def _table_cells(line: str) -> list[str]:
    if "|" not in line:
        return []
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _confidence_labels(line: str) -> list[str]:
    bullet = BULLET_LABEL_RE.match(line)
    if bullet:
        return [bullet.group(1)]
    labels: list[str] = []
    for cell in _table_cells(line):
        match = TABLE_LABEL_CELL_RE.match(cell) or TABLE_LABEL_PREFIX_RE.match(cell)
        if match:
            labels.append(match.group(1))
    return list(dict.fromkeys(labels))


def _confidence_source_counts(
    lines: list[str], ranges: list[tuple[int, int, int]]
) -> dict[int, int]:
    counts: dict[int, int] = {}
    for _, start, end in ranges:
        count_column: int | None = None
        for index in range(start, end):
            cells = _table_cells(lines[index])
            if not cells:
                count_column = None
                continue
            header_column = next(
                (
                    column
                    for column, cell in enumerate(cells)
                    if INDEPENDENT_COUNT_RE.search(cell)
                ),
                None,
            )
            if header_column is not None:
                count_column = header_column
                continue
            if count_column is None or count_column >= len(cells):
                continue
            match = re.fullmatch(r"\s*(\d+)\s*", cells[count_column])
            if match:
                counts[index] = int(match.group(1))
    return counts


def validate(
    text: str,
    mode: str = "standard",
    unverified: bool = False,
    verified: bool = False,
    strict: bool = False,
) -> dict[str, Any]:
    lines = text.splitlines()
    _ = strict
    sections: dict[str, list[tuple[int, int, int]]] = {
        "executive_summary": _section_ranges(lines, ("执行摘要", "executive summary")),
        "findings": _section_ranges(
            lines,
            ("生态矩阵", "ecosystem matrix")
            if mode == "landscape"
            else ("详细发现", "detailed findings"),
        ),
        "confidence": _section_ranges(lines, ("置信度总结", "置信度", "confidence")),
        "references": _section_ranges(lines, ("参考来源", "references", "sources")),
        "limitations": _section_ranges(lines, ("局限性", "信息缺口", "limitations")),
    }
    is_unverified = False if verified else (
        unverified or _is_unverified_report(lines, sections["limitations"])
    )
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def add(code: str, line: int, message: str, fix: str) -> None:
        violations.append({"code": code, "line": line, "message": message, "fix": fix})

    for name, ranges in sections.items():
        if not ranges:
            add("MISSING_REQUIRED_SECTION", 1, f"Missing required section: {name}", f"Add the required {name} heading and content.")

    references, duplicate_references = _reference_entries(lines, sections["references"])
    for citation_id, entry in references.items():
        if not entry["urls"] and not _has_local_path(entry["text"]):
            add("REFERENCE_MISSING_LOCATION", entry["line"], f"Reference [{citation_id}] lacks a URL or local path.", "Add an explicit URL or verifiable local path.")
    for citation_id, line in duplicate_references:
        add("DUPLICATE_REFERENCE_ID", line, f"Reference id [{citation_id}] is defined more than once.", "Use continuous, globally unique reference numbers.")

    for pattern in PLACEHOLDER_RES:
        for match in pattern.finditer(text):
            add("UNFILLED_PLACEHOLDER", _line_number(text, match.start()), f"Unfilled placeholder marker: {match.group(0)}", "Replace the placeholder with completed report content.")
    for index, line in enumerate(lines):
        stub = re.fullmatch(r"\s*(?:[-*+]\s*)?(?:\|\s*)?\.\.\.(?:\s*\|)?\s*", line)
        if stub and (_in_ranges(index, sections["confidence"]) or _in_ranges(index, sections["references"])):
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

    confidence_source_counts = _confidence_source_counts(
        lines, sections["confidence"]
    )
    reference_source_keys = {
        source
        for entry in references.values()
        for source in entry.get("urls", []) + entry.get("paths", [])
    }
    high_lines = 0
    claim_lines = 0
    section_indexes = sorted(
        {
            index
            for ranges in sections.values()
            for _, start, end in ranges
            for index in range(start, end)
        }
    )
    for index in section_indexes:
        line = lines[index]
        labels = _confidence_labels(line)
        if not labels:
            continue
        in_findings = _in_ranges(index, sections["findings"])
        in_confidence = _in_ranges(index, sections["confidence"])
        is_claim = bool(re.match(r"^\s*(?:[-*+]\s+|\|)", line))
        if is_claim and in_findings:
            claim_lines += 1
            if not _citation_ids(line) and not _line_sources(line):
                add("UNCITED_CONFIDENCE_CLAIM", index + 1, "Confidence-labelled finding has no citation or inline URL.", "Cite at least one numbered reference or inline URL.")
        if "CONTESTED" in labels and (is_claim or in_confidence):
            source_keys = {
                source
                for citation in _citation_ids(line)
                if citation in references
                for source in references[citation].get("urls", [])
                + references[citation].get("paths", [])
            }
            source_keys.update(_line_sources(line))
            rationale = bool(
                re.search(
                    r"A\s*方.*B\s*方|\bboth sides?\b|\bdisagree\w*\b|"
                    r"争议|分歧.*(?:原因|理由)",
                    line,
                    re.IGNORECASE,
                )
            )
            if len(source_keys) < 2 and not rationale:
                add(
                    "CONTESTED_WITHOUT_RATIONALE",
                    index + 1,
                    "CONTESTED finding lacks two sides or two sources.",
                    "Add citations for both sides or state their disagreement rationale.",
                )
        if "HIGH" not in labels or not (in_findings or in_confidence):
            continue
        high_lines += 1
        locations = [
            source
            for citation in _citation_ids(line)
            if citation in references
            for source in references[citation].get("urls", [])
            + references[citation].get("paths", [])
        ]
        source_keys = set(locations)
        source_keys.update(_line_sources(line))
        if len(locations) != len(set(locations)):
            add(
                "DUPLICATE_HIGH_SOURCE",
                index + 1,
                "HIGH confidence inflates independent sources with duplicate URLs.",
                "Replace duplicate references with distinct independent URLs.",
            )
        declared_count = confidence_source_counts.get(index, 0)
        has_direct_sources = len(source_keys) >= 2
        has_count_backing = (
            in_confidence
            and declared_count >= 2
            and len(reference_source_keys) >= 2
        )
        if not (has_direct_sources or has_count_backing):
            add(
                "HIGH_INSUFFICIENT_SOURCES",
                index + 1,
                "HIGH confidence has fewer than two independent cited sources.",
                "Cite at least two distinct independent sources or lower the grade.",
            )
        if is_unverified:
            add(
                "UNVERIFIED_HIGH",
                index + 1,
                "HIGH confidence is not allowed for an unverified report.",
                "Complete independent verification or downgrade the finding to MEDIUM or below.",
            )

    for index, line in enumerate(lines):
        if (
            _in_ranges(index, sections["confidence"])
            and re.search(r"\bREFUTED\b", line, re.IGNORECASE)
            and {"HIGH", "MEDIUM"}.intersection(_confidence_labels(line))
        ):
            add(
                "REFUTED_CONFIDENCE_TOO_HIGH",
                index + 1,
                "REFUTED verdict cannot be graded HIGH or MEDIUM.",
                "Use LOW or remove the incompatible verdict/grade pairing.",
            )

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
    result = validate(
        text,
        mode=args.mode,
        unverified=args.unverified,
        verified=args.verified,
        strict=args.strict,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
