"""Deterministic occlusion, Swift hit-target, and indirect debug-ID checks."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Iterable

from .shared import (
    DRAWER_GUIDANCE,
    EVIDENCE,
    _build_self_disclosing_guidance,
    _strip_preview_blocks,
)
from .semiotics_gates import _strip_swift_comments_preserve_strings

SPEC_ID_PREFIX_RE = re.compile(
    r"(?:\b[A-D][1-9]\s*[·:：\-—]|\bV(?:0[1-9]|10)(?:\s*[·:：\-—]|\b)|\bV[1-9]\s*[·:：\-—]|"
    r"已选原子\s*[:：]?|模式\s*[A-D](?:\s*[·:：\-—]|\b)|\[\s*\d+\s*/\s*\d+\s*格\s*\]|"
    r"\bPreset\s*[1-9]\d*\b|\bDemo\s*[RH]\d+\b)"
)
USER_FACING_PROPERTY_RE = re.compile(
    r"\b(?:var|let)\s+(?:title|displayName|label|subtitle|headerTitle|cardTitle|navigationTitle|badgeText|summaryTitle)\b"
)
_STRING_LITERAL_RE = re.compile(r'"""(?:.|\n)*?"""|"(?:\\.|[^"\\])*"', re.DOTALL)
_FRAME_RE = re.compile(r"\.frame\s*\(([^)]*)\)", re.DOTALL)
_CONTENT_SHAPE_RE = re.compile(r"\.contentShape\s*\(\s*Rectangle\s*\(", re.DOTALL)
_FAKE_CLIP_RE = re.compile(r"\bGeometryReader\b", re.DOTALL)
_BOTTOM_DOCK_RE = re.compile(r"\b(?:bottomDock|floatingDock|bottomBar|tabBar|toolbar|dock)\b", re.IGNORECASE)
_PREVIEW_FRAME_WIDTHS = {375, 390, 393, 402, 414, 428, 430, 440}
_PREVIEW_FRAME_HEIGHTS = {667, 812, 844, 852, 874, 896, 926, 932, 956}
_PREVIEW_FRAME_RE = re.compile(r"\.frame\s*\(([^)]*)\)", re.DOTALL)

def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1

def _finding(case_id: str, title: str, path: str, line: int, match: str, fix_rule: str) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "title": title,
        "file": path,
        "line": line,
        "match": match.replace("\n", " ")[:240],
        "reference_drawer": DRAWER_GUIDANCE["navigation"][0] if case_id in {"UI_HARDCODED_PREVIEW_DEVICE_FRAME", "VISUAL_HORIZONTAL_VIEWPORT_GUTTER"} else (DRAWER_GUIDANCE["interaction"][0] if case_id != "UI_SPEC_ID_DEBUG_LEAK" else DRAWER_GUIDANCE["breathing"][0]),
        "fix_rule": fix_rule,
    }

def _preview_blocks(source: str) -> Iterable[tuple[int, int, str]]:
    for preview in re.finditer(r"#Preview\b", source):
        cursor = preview.end()
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor < len(source) and source[cursor] == "(":
            cursor = _balanced_end(source, cursor, "(", ")")
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor < len(source) and source[cursor] == "{":
            end = _balanced_end(source, cursor)
            yield preview.start(), end, source[preview.start():end]

def _balanced_end(text: str, opening: int, left: str = "{", right: str = "}") -> int:
    depth = 1
    for index in range(opening + 1, len(text)):
        if text[index] == left:
            depth += 1
        elif text[index] == right:
            depth -= 1
            if depth == 0:
                return index + 1
    return len(text)

def _postfix_chain(source: str, start: int) -> str:
    cursor = start
    parts: list[str] = []
    while True:
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        modifier = re.match(r"\.[A-Za-z_]\w*", source[cursor:])
        if not modifier:
            break
        open_paren = cursor + modifier.end()
        while open_paren < len(source) and source[open_paren].isspace():
            open_paren += 1
        if open_paren >= len(source) or source[open_paren] != "(":
            break
        end = _balanced_end(source, open_paren, "(", ")")
        parts.append(source[cursor:end])
        cursor = end
    return "".join(parts)

def _button_postfixes(source: str) -> Iterable[tuple[int, str]]:
    for button in re.finditer(r"\bButton\b", source):
        cursor = button.end()
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor < len(source) and source[cursor] == "(":
            cursor = _balanced_end(source, cursor, "(", ")")
            while cursor < len(source) and source[cursor].isspace():
                cursor += 1
            if cursor < len(source) and source[cursor] == "{":
                cursor = _balanced_end(source, cursor)
                label = re.match(r"\s*label\s*:\s*\{", source[cursor:])
                if label:
                    label_open = cursor + label.end() - 1
                    cursor = _balanced_end(source, label_open)
        else:
            if cursor >= len(source) or source[cursor] != "{":
                continue
            cursor = _balanced_end(source, cursor)
            label = re.match(r"\s*label\s*:\s*\{", source[cursor:])
            if label:
                label_open = cursor + label.end() - 1
                cursor = _balanced_end(source, label_open)
        suffix = _postfix_chain(source, cursor)
        yield button.start(), suffix

def _mask_range(text: str, start: int, end: int) -> str:
    chars = list(text)
    for index in range(max(0, start), min(len(chars), end)):
        if chars[index] != "\n":
            chars[index] = " "
    return "".join(chars)

def _property_window(source: str, start: int, end: int) -> tuple[int, int]:
    cursor = end
    while cursor < len(source) and source[cursor] not in "={\n":
        cursor += 1
    if cursor < len(source) and source[cursor] == "{":
        return start, _balanced_end(source, cursor)
    line_end = source.find("\n", cursor)
    return start, len(source) if line_end < 0 else line_end

def _blind_frame(suffix: str) -> str | None:
    for match in _FRAME_RE.finditer(suffix):
        args = match.group(1)
        widths = [float(value) for value in re.findall(r"(?:minWidth|width)\s*:\s*(\d+(?:\.\d+)?)", args)]
        heights = [float(value) for value in re.findall(r"(?:minHeight|height)\s*:\s*(\d+(?:\.\d+)?)", args)]
        if widths and heights and any(28 <= width <= 48 for width in widths) and any(28 <= height <= 48 for height in heights):
            if _CONTENT_SHAPE_RE.search(suffix):
                return match.group(0)
    return None

def _is_macos_only_context(source: str, offset: int) -> bool:
    stack: list[str] = []
    for directive in re.finditer(r"(?m)^\s*#(if|elseif|else|endif)\b([^\n]*)", source[:offset]):
        kind, cond = directive.group(1), directive.group(2)
        if kind == "if":
            stack.append(cond)
        elif kind == "elseif":
            stack[-1:] = [cond]
        elif kind == "else":
            stack[-1:] = [f"!({stack[-1]})" if stack else ""]
        elif kind == "endif" and stack:
            stack.pop()
    return any("os(macOS)" in cond and "os(iOS)" not in cond and "os(iPadOS)" not in cond and not cond.startswith("!(") for cond in stack)

def scan_swift_defects(source: str, path: str, *, platform: str = "mobile") -> list[dict[str, Any]]:
    """Find indirect spec IDs, preview letterboxing, and structural UI anti-patterns."""
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    comment_free = _strip_swift_comments_preserve_strings(source)
    normalized_platform = (platform or "mobile").strip().lower()
    if normalized_platform in {"mobile", "ios", "ipados"}:
        for preview_start, _, preview in _preview_blocks(comment_free):
            if _is_macos_only_context(comment_free, preview_start) or (
                "#if os(macOS)" in preview and "#if os(iOS)" not in preview and "#if os(iPadOS)" not in preview
            ):
                continue
            for frame in _PREVIEW_FRAME_RE.finditer(preview):
                args = frame.group(1)
                widths = {int(value) for value in re.findall(r"(?:minWidth|width)\s*:\s*(\d+)", args)}
                heights = {int(value) for value in re.findall(r"(?:minHeight|height)\s*:\s*(\d+)", args)}
                if not (widths & _PREVIEW_FRAME_WIDTHS and heights & _PREVIEW_FRAME_HEIGHTS):
                    continue
                absolute = preview_start + frame.start()
                line = _line(source, absolute)
                key = ("UI_HARDCODED_PREVIEW_DEVICE_FRAME", line)
                if key not in seen:
                    seen.add(key)
                    findings.append(_finding(
                        "UI_HARDCODED_PREVIEW_DEVICE_FRAME", "Hardcoded Device-Sized Preview Frame", path, line,
                        frame.group(0), "Use .frame(maxWidth: .infinity, maxHeight: .infinity) or natural full-viewport layout in #Preview blocks so 402pt/440pt simulators render edge-to-edge without white side gutters.",
                    ))
    scan_source, _ = _strip_preview_blocks(comment_free, comment_free)
    property_source = _STRING_LITERAL_RE.sub(
        lambda match: "".join("\n" if char == "\n" else " " for char in match.group(0)), scan_source
    )
    if normalized_platform in {"mobile", "ios", "ipados"}:
        for hover_m in re.finditer(r"\.\s*onHover\s*(?:\(|\{)", property_source):
            if _is_macos_only_context(property_source, hover_m.start()):
                continue
            line = _line(source, hover_m.start())
            key = ("DC-022", line)
            if key not in seen:
                seen.add(key)
                findings.append(_finding(
                    "DC-022", "Unguarded Pointer .onHover Motion or Affordance Polluting Touch Surfaces (UI_HOVER_POLLUTES_TOUCH)", path, line,
                    scan_source[hover_m.start():min(len(scan_source), hover_m.start() + 140)],
                    "Split Touch / Keyboard / Pointer modalities: remove unguarded .onHover on mobile touch surfaces (or guard desktop-only pointer effects under #if os(macOS)) and expose touch-first primary state.",
                ))
    for prop in USER_FACING_PROPERTY_RE.finditer(property_source):
        start, end = _property_window(scan_source, prop.start(), prop.end())
        window = scan_source[start:end]
        for literal in _STRING_LITERAL_RE.finditer(window):
            for match in SPEC_ID_PREFIX_RE.finditer(literal.group(0)):
                absolute = start + literal.start() + match.start()
                line = _line(source, absolute)
                key = ("UI_SPEC_ID_DEBUG_LEAK", line)
                if key not in seen:
                    seen.add(key)
                    findings.append(_finding(
                        "UI_SPEC_ID_DEBUG_LEAK", "Internal Spec ID or Debug Chrome Rendered on User-Facing UI Surface", path, line,
                        match.group(0), "Strip internal A1/V01/Preset/Demo identifiers from user-facing title, label, and displayName strings.",
                    ))

    for match in _FAKE_CLIP_RE.finditer(scan_source):
        window = scan_source[match.start():match.start() + 1400]
        clipped = re.search(r"\.clipped\s*\(", window)
        if not clipped or re.search(r"\bScrollView\b|\.safeAreaInset\s*\(\s*edge\s*:\s*\.bottom", window):
            continue
        if not re.search(r"\bScrollContainer\b|\.frame\s*\([^)]*(?:height|maxHeight|minHeight)", scan_source[max(0, match.start() - 220):match.start() + clipped.end()]):
            continue
        line = _line(source, match.start())
        key = ("UI_FAKE_SCROLL_CLIP_CONTAINER", line)
        if key not in seen:
            seen.add(key)
            findings.append(_finding(
                "UI_FAKE_SCROLL_CLIP_CONTAINER", "Fake Fixed-Clip Scroll Container", path, line, window[:240],
                "Use a real ScrollView or a bounded layout with safeAreaInset(edge: .bottom); do not replace scrolling with GeometryReader + .clipped().",
            ))

    for dock in re.finditer(r"\bZStack\s*\(\s*alignment\s*:\s*\.bottom\b", scan_source):
        window = scan_source[dock.start():dock.start() + 1500]
        if ".safeAreaInset" in window or not _BOTTOM_DOCK_RE.search(window):
            continue
        line = _line(source, dock.start())
        key = ("UI_FAKE_SCROLL_CLIP_CONTAINER", line)
        if key not in seen:
            seen.add(key)
            findings.append(_finding(
                "UI_FAKE_SCROLL_CLIP_CONTAINER", "Bottom Dock Overlay Without Safe-Area Clearance", path, line, window[:240],
                "Place the floating bottom dock in safeAreaInset(edge: .bottom) so cards and controls are not occluded.",
            ))

    for button, suffix in _button_postfixes(scan_source):
        frame = _blind_frame(suffix)
        if not frame:
            continue
        line = _line(source, button)
        key = ("UI_BLIND_OUTER_FRAME_HIT_TARGET", line)
        if key not in seen:
            seen.add(key)
            findings.append(_finding(
                "UI_BLIND_OUTER_FRAME_HIT_TARGET", "Blind Outer Frame Hit-Target Inflation", path, line, frame,
                "Move outer padding inside the Button label closure and apply contentShape(Rectangle()) there; keep visual UI and card spacing unchanged.",
            ))
    return findings

def _frame(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, dict):
        return None
    try:
        return (
            float(value.get("x", value.get("minX", 0))), float(value.get("y", value.get("minY", 0))),
            float(value.get("width", 0)), float(value.get("height", 0)),
        )
    except (TypeError, ValueError):
        return None

def _walk_nodes(value: Any, parent: dict[str, Any] | None = None) -> Iterable[tuple[dict[str, Any], dict[str, Any] | None]]:
    if isinstance(value, dict):
        if isinstance(value.get("frame"), dict):
            yield value, parent
        for key in ("children", "nodes", "leafNodes", "samples"):
            child = value.get(key)
            if isinstance(child, list):
                for item in child:
                    yield from _walk_nodes(item, value)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_nodes(item, parent)


def _is_ancestor(node: dict[str, Any], possible_ancestor: dict[str, Any], parents: dict[int, dict[str, Any] | None]) -> bool:
    parent = parents.get(id(node))
    while parent is not None:
        if parent is possible_ancestor:
            return True
        parent = parents.get(id(parent))
    return False


def _geometry_occlusion(document: dict[str, Any]) -> list[str]:
    viewport = document.get("viewport") if isinstance(document.get("viewport"), dict) else {}
    width = float(document.get("viewportWidth", viewport.get("width", 0)) or 0)
    height = float(document.get("viewportHeight", viewport.get("height", 0)) or 0)
    nodes = list(_walk_nodes(document))
    parents = {id(node): parent for node, parent in nodes}
    docks: list[tuple[dict[str, Any], tuple[float, float, float, float]]] = []
    for node, _ in nodes:
        box = _frame(node.get("frame"))
        name = " ".join(str(node.get(key, "")) for key in ("id", "label", "role", "kind", "type"))
        if box and _BOTTOM_DOCK_RE.search(name) and ("bottom" in name.casefold() or (height and box[1] + box[3] >= height * 0.78)):
            docks.append((node, box))
    errors: list[str] = []
    for node, _ in nodes:
        name = " ".join(str(node.get(key, "")) for key in ("id", "label", "role", "kind", "type"))
        box = _frame(node.get("frame"))
        if not box:
            continue
        if node.get("clipped") or node.get("isClipped") or node.get("visibleFraction", 1) < 1:
            if re.search(r"header|title|heading|text|button|card|badge|numeric", name, re.I):
                errors.append("VISUAL_TOP_EDGE_OR_CONTENT_CLIPPING")
        for dock_node, dock_box in docks:
            if node is dock_node or _is_ancestor(node, dock_node, parents) or _is_ancestor(dock_node, node, parents):
                continue
            x, y, w, h = box
            dx, dy, dw, dh = dock_box
            overlap = min(x + w, dx + dw) > max(x, dx) and min(y + h, dy + dh) > max(y, dy)
            if overlap and not (node.get("role") in {"background", "container"} or node.get("isBackground")):
                errors.append("VISUAL_BOTTOM_DOCK_OCCLUSION")
    return list(dict.fromkeys(errors))


def _pixel_occlusion(image: Path) -> list[str]:
    try:
        width, height, rows, channels = EVIDENCE._decode_png(image.read_bytes())
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        return [f"{image.name}: invalid PNG for visual occlusion check: {error}"]
    if height < 40 or width < 40:
        return []

    def rgb(row: bytes, x: int) -> tuple[int, int, int]:
        base = x * channels
        return row[base], row[base + 1], row[base + 2]

    def diff(c1: tuple[int, int, int], c2: tuple[int, int, int], threshold: int = 18) -> bool:
        return max(abs(c1[0] - c2[0]), abs(c1[1] - c2[1]), abs(c1[2] - c2[2])) >= threshold

    def changed(first: bytes, second: bytes) -> float:
        step = max(1, width // 160)
        points = range(0, width, step)
        return sum(diff(rgb(first, x), rgb(second, x)) for x in points) / max(1, len(points))

    def horiz_transitions(row: bytes) -> int:
        step = max(1, width // 240)
        points = list(range(0, width, step))
        return sum(diff(rgb(row, points[i]), rgb(row, points[i + 1])) for i in range(len(points) - 1))

    def median(values: list[int]) -> int:
        values = sorted(values)
        return values[len(values) // 2]

    sample_ys = list(range(max(0, int(height * 0.25)), min(height, int(height * 0.75) + 1)))
    sample_ys = sample_ys[::max(1, len(sample_ys) // 160)]

    def edge_pixel(side: str, x: int) -> tuple[int, int, int]:
        return tuple(median([rgb(rows[y], x)[channel] for y in sample_ys]) for channel in range(3))

    def screen_edge(side: str) -> int:
        if not sample_ys:
            return 0 if side == "left" else width - 1
        edge = 0 if side == "left" else width - 1
        first = edge_pixel(side, edge)
        if max(first) > 135 or max(first) - min(first) > 18:
            return edge
        direction = 1 if side == "left" else -1
        cursor = edge
        saw_ring = False
        while 0 <= cursor < width:
            color = edge_pixel(side, cursor)
            if max(color) <= 25:
                saw_ring = True
            elif saw_ring and max(color) > 35:
                return cursor
            cursor += direction
        return edge

    def strip_stats(start: int, step: int, size: int) -> tuple[tuple[int, int, int], list[tuple[int, int, int]], list[int]]:
        row_colors: list[tuple[int, int, int]] = []
        row_deviation: list[int] = []
        for y in sample_ys:
            pixels = [rgb(rows[y], start + step * offset) for offset in range(size)]
            color = tuple(median([pixel[channel] for pixel in pixels]) for channel in range(3))
            row_colors.append(color)
            row_deviation.append(max(max(abs(pixel[channel] - color[channel]) for channel in range(3)) for pixel in pixels))
        column = tuple(median([color[channel] for color in row_colors]) for channel in range(3))
        return column, row_colors, row_deviation

    def has_horizontal_gutter() -> bool:
        lx, rx = screen_edge("left"), screen_edge("right")
        inner_width = rx - lx + 1
        max_gutter = min(28, int(inner_width * 0.045))
        if max_gutter < 2 or rx <= lx + 8:
            return False
        for left_size in range(2, max_gutter + 1):
            left_med, left_rows, left_dev = strip_stats(lx, 1, left_size)
            left_interior = [rgb(rows[y], min(rx, lx + left_size + 2)) for y in sample_ys]
            for right_size in range(max(2, left_size - 2), min(max_gutter, left_size + 2) + 1):
                right_med, right_rows, right_dev = strip_stats(rx, -1, right_size)
                if max(left_med) < 235 or max(right_med) < 235:
                    continue
                if min(left_med) < 235 or min(right_med) < 235:
                    continue
                if max(left_med) - min(left_med) > 8 or max(right_med) - min(right_med) > 8:
                    continue
                if max(abs(left_med[channel] - right_med[channel]) for channel in range(3)) > 8:
                    continue
                invariant_left = sum(max(abs(row[channel] - left_med[channel]) for channel in range(3)) <= 5 for row in left_rows) / max(1, len(left_rows))
                invariant_right = sum(max(abs(row[channel] - right_med[channel]) for channel in range(3)) <= 5 for row in right_rows) / max(1, len(right_rows))
                if invariant_left < 0.85 or invariant_right < 0.85:
                    continue
                stable_left = sum(deviation <= 8 for deviation in left_dev) / max(1, len(left_dev))
                stable_right = sum(deviation <= 8 for deviation in right_dev) / max(1, len(right_dev))
                if stable_left < 0.60 or stable_right < 0.60:
                    continue
                right_interior = [rgb(rows[y], max(lx, rx - right_size - 2)) for y in sample_ys]
                left_steps = [max(left_med[channel] - color[channel] for channel in range(3)) for color in left_interior]
                right_steps = [max(right_med[channel] - color[channel] for channel in range(3)) for color in right_interior]
                left_sum_steps = [sum(left_med) - sum(color) for color in left_interior]
                right_sum_steps = [sum(right_med) - sum(color) for color in right_interior]
                left_good = [step >= 7 and total > 12 for step, total in zip(left_steps, left_sum_steps)]
                right_good = [step >= 7 and total > 12 for step, total in zip(right_steps, right_sum_steps)]
                left_strong = sum(step >= 12 for step in left_steps) / max(1, len(left_steps))
                right_strong = sum(step >= 12 for step in right_steps) / max(1, len(right_steps))
                if sum(left_good) / max(1, len(left_good)) >= 0.60 and sum(right_good) / max(1, len(right_good)) >= 0.60 and left_strong >= 0.40 and right_strong >= 0.40:
                    return True
        return False

    errors: list[str] = []
    start = int(height * 0.70)
    for y in range(start, max(start, height - 12)):
        transition = changed(rows[y - 1], rows[y])
        stable = max(changed(rows[index], rows[index + 1]) for index in range(y, min(height - 1, y + 10)))
        immediate_activity = changed(rows[max(0, y - 2)], rows[y - 1])
        if transition > 0.55 and stable < 0.02 and immediate_activity > 0.25 and horiz_transitions(rows[y - 1]) >= 18:
            errors.append("VISUAL_BOTTOM_DOCK_OCCLUSION")
            break
    top_transition = changed(rows[0], rows[1])
    top_activity = max(changed(rows[index], rows[index + 1]) for index in range(1, min(12, height - 1)))
    if 0.05 < top_transition < 0.45 and top_activity > 0.25 and horiz_transitions(rows[0]) >= 8:
        errors.append("VISUAL_TOP_EDGE_OR_CONTENT_CLIPPING")
    if has_horizontal_gutter():
        errors.append("VISUAL_HORIZONTAL_VIEWPORT_GUTTER")
    return list(dict.fromkeys(errors))


def check_visual_occlusion(images: Iterable[Path], geometry_paths: Iterable[Path] = ()) -> tuple[list[str], list[dict[str, Any]]]:
    errors: list[str] = []
    metrics: list[dict[str, Any]] = []
    for image in images:
        image_errors = _pixel_occlusion(Path(image))
        errors.extend(image_errors)
        metrics.append({"file": str(image), "errors": image_errors, "ok": not image_errors})
    for raw_path in geometry_paths:
        path = Path(raw_path)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            geometry_errors = _geometry_occlusion(document) if isinstance(document, dict) else ["GEOM_INVALID: geometry root must be an object"]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            geometry_errors = [f"GEOM_INVALID: {error}"]
        errors.extend(f"{path.name}: {error}" for error in geometry_errors)
        metrics.append({"geometry": str(path), "errors": geometry_errors, "ok": not geometry_errors})
    return list(dict.fromkeys(errors)), metrics


def _targets(args: argparse.Namespace) -> list[Path]:
    raw: list[str] = []
    for value in (getattr(args, "path", None), getattr(args, "positional_paths", None)):
        if isinstance(value, list):
            raw.extend(str(item) for item in value if item)
        elif value:
            raw.append(str(value))
    files: list[Path] = []
    for item in raw:
        path = Path(item).expanduser()
        if path.is_file() and path.suffix.lower() == ".png":
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(path.rglob("*.png")))
    return list(dict.fromkeys(files))

def command_check_visual_occlusion(args: argparse.Namespace) -> int:
    images = _targets(args)
    geometry = [Path(item).expanduser() for item in (getattr(args, "geometry_json", None) or [])]
    if not geometry:
        candidates = [candidate for image in images for candidate in (image.with_suffix(".geometry.json"), image.parent / "geometry.json")]
        candidates += [Path(item).expanduser() / "geometry.json" for value in (getattr(args, "path", None), getattr(args, "positional_paths", None)) for item in (value if isinstance(value, list) else [value] if value else []) if Path(item).expanduser().is_dir()]
        geometry = list(dict.fromkeys(candidate for candidate in candidates if candidate.is_file()))
    errors, metrics = check_visual_occlusion(images, geometry)
    payload: dict[str, Any] = {"ok": not errors, "errors": errors, "metrics": metrics}
    if errors:
        payload["reference_drawers"], payload["guidance"] = _build_self_disclosing_guidance(
            ["navigation", "interaction"], ["Resolve horizontal viewport gutters, bottom-dock occlusion, and top-edge clipping before accepting screenshot evidence."]
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not errors else 1
