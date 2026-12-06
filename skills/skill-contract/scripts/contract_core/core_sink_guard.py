"""Non-destructive sink editing and graduated Markdown budget routing."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

SKILL_MD_MAX_LINES = 180
DESIGN_SKILL_MD_MAX_LINES = 80
DRAWER_MAX_LINES = 160
MARKDOWN_MAX_BYTES = 16 * 1024
# Wave 32 Spec: Hard Technical Assets only (do NOT full-line lock natural-language prose).
PATH_RE = re.compile(r"(?:[\w./-]*/)?(?:scripts|references)/[\w./*-]+\.(?:py|sh|ts|md)")
CLI_RE = re.compile(
    r"(?:\b(?:python3?|git|gh|swift|xcodebuild|curl|bash|node|herdr|copilot|codex|npm|npx|pip3?|uv|make|cargo|brew|simctl|sqlite3|sips|open)\b"
    r"|--[a-z0-9][a-z0-9-]*"
    r"|-[A-Za-z](?:\s|$)"
    r"|\.(?:py|sh|ts|md|json|ya?ml|toml|sql|swift)\b"
    r"|(?<![A-Za-z0-9])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])[a-z][a-z0-9]*(?:-[a-z0-9]+)+(?![A-Za-z0-9])"
    r"|(?:[\w.~-]+/)+[\w.*-]+)"
)


def protected_values(text: str) -> Counter[str]:
    values = [value for value in re.findall(r"(?<!`)`([^`\n]+)`(?!`)", text) if CLI_RE.search(value)]
    values.extend(PATH_RE.findall(text))
    return Counter(values)


def _semantic_text(text: str) -> str:
    try:
        doc = json.loads(text)
    except ValueError:
        return text
    def leaves(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from leaves(item)
        elif isinstance(value, list):
            for item in value:
                yield from leaves(item)
    return "\n".join(leaves(doc))


def preservation_score(before: str, after: str) -> float:
    before, after = _semantic_text(before), _semantic_text(after)
    old = protected_values(before)
    total = sum(old.values())
    if not total:
        return 1.0
    return sum(min(count, after.count(value)) for value, count in old.items()) / total


def guard_preservation(before: str, after: str, *, allow_replace_verified: bool = False) -> float:
    score = preservation_score(before, after)
    if score != 1.0 and not allow_replace_verified:
        raise ValueError("sink-rule blocked: preserves_existing_value != 1.0; existing CLI, flag, identifier, or path would be lost. "
                         "Use --allow-replace-verified only after verifying the replacement.")
    return score


def skill_line_cap(skill: str) -> int:
    return DESIGN_SKILL_MD_MAX_LINES if skill in {"my-designer", "design-studio"} else SKILL_MD_MAX_LINES


def within_budget(text: str, cap: int) -> bool:
    return len(text.splitlines()) <= cap and len(text.encode("utf-8")) <= MARKDOWN_MAX_BYTES


def section_bounds(text: str, section: str | None) -> tuple[int, int]:
    if not section:
        return 0, len(text)
    start = text.find(section)
    if start < 0:
        raise ValueError("section not found")
    if text.find(section, start + len(section)) >= 0:
        raise ValueError("section is ambiguous")
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    line_end = len(text) if line_end < 0 else line_end
    heading = re.match(r"(#{1,6})\s", text[line_start:line_end])
    level = len(heading.group(1)) if heading else 2
    next_heading = re.search(rf"(?m)^#{{1,{level}}}\s", text[line_end + 1:])
    end = line_end + 1 + next_heading.start() if next_heading else len(text)
    return line_start, end


def incremental_add(text: str, value: str, section: str | None) -> str:
    start, end = section_bounds(text, section)
    segment = text[start:end]
    rows = re.findall(r"(?m)^\|[^\n]+\|[ \t]*$", segment)
    bullets = re.findall(r"(?m)^[ \t]*([-*])\s+[^\n]+$", segment)
    value = value.strip()
    if not value:
        raise ValueError("sink-rule requires nonempty incoming value")
    if rows and not bullets and not value.startswith("|"):
        columns = len(re.split(r"(?<!\\)\|", rows[-1])) - 2
        value = "| " + value.replace("|", "\\|").replace("\n", " ") + " |" + " |" * (columns - 1)
    elif not value.startswith(("|", "- ", "* ")):
        marker = bullets[-1] if bullets else "-"
        value = "\n".join(f"{marker} {line}" for line in value.splitlines())
    prefix = text[:end]
    separator = "" if prefix.endswith("\n") else "\n"
    return prefix + separator + value + "\n" + ("\n" if end < len(text) else "") + text[end:]


def drawer_route(target: Path, source_text: str, value: str) -> tuple[Path, str, str]:
    """Prefer an already linked drawer; link a new one without growing L0 lines."""
    links = re.findall(r"references/[\w./-]+\.md", source_text)
    candidates = [target / link for link in dict.fromkeys(links)]
    for index in range(1, 101):
        suffix = "" if index == 1 else f"-{index}"
        candidates.append(target / f"references/distilled-rules{suffix}.md")
    for path in candidates:
        if not path.resolve().is_relative_to((target / "references").resolve()):
            continue
        before = path.read_text(encoding="utf-8") if path.exists() else "# Distilled rules\n\n"
        after = incremental_add(before, value, None)
        if not within_budget(after, DRAWER_MAX_LINES):
            continue
        rel = path.relative_to(target).as_posix()
        linked = source_text
        if rel not in source_text:
            headings = list(re.finditer(r"(?m)^#{1,6}\s+[^\n]+", source_text))
            if not headings:
                raise ValueError("cannot link overflow drawer without an existing SKILL.md heading")
            heading = headings[-1]
            linked = source_text[:heading.end()] + f" · [Distilled rules]({rel})" + source_text[heading.end():]
            if not within_budget(linked, skill_line_cap(target.name)):
                raise ValueError("SKILL.md has no byte budget for overflow drawer routing link")
        return path, after, linked
    raise ValueError("no drawer has room for the incremental rule")
