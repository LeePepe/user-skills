"""Deterministic occlusion, Swift hit-target, and indirect debug-ID checks."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Iterable

from .shared import DRAWER_GUIDANCE, EVIDENCE, _build_self_disclosing_guidance

SPEC_ID_PREFIX_RE = re.compile(
    r"(?:\b[A-D]\d{1,2}(?:\s*[·:：-]|\b)|\bV(?:0?[1-9]|10)(?:\s*[·:：-]|\b)|"
    r"已选原子\s*[:：]?|模式\s*[A-D](?:\s*[·:：-]|\b)|\[\s*\d+\s*/\s*\d+\s*格\s*\]|"
    r"\bPreset\s*[1-9]\b|\bDemo\s+[RH]\d\b)", re.IGNORECASE
)
USER_FACING_PROPERTY_RE = re.compile(
    r"\b(?:title|displayName|label|subtitle|headerTitle|cardTitle|navigationTitle|badgeText|summaryTitle)\b"
)
_FRAME_RE = re.compile(r"\.frame\s*\(([^)]*)\)", re.DOTALL)
_CONTENT_SHAPE_RE = re.compile(r"\.contentShape\s*\(\s*Rectangle\s*\(", re.DOTALL)
_FAKE_CLIP_RE = re.compile(r"\bGeometryReader\b", re.DOTALL)
_BOTTOM_DOCK_RE = re.compile(r"\b(?:bottomDock|floatingDock|bottomBar|tabBar|toolbar|dock)\b", re.IGNORECASE)


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _finding(case_id: str, title: str, path: str, line: int, match: str, fix_rule: str) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "title": title,
        "file": path,
        "line": line,
        "match": match.replace("\n", " ")[:240],
        "reference_drawer": DRAWER_GUIDANCE["interaction"][0] if case_id != "UI_SPEC_ID_DEBUG_LEAK" else DRAWER_GUIDANCE["breathing"][0],
        "fix_rule": fix_rule,
    }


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


def _button_postfixes(source: str) -> Iterable[tuple[int, str]]:
    for button in re.finditer(r"\bButton\b", source):
        cursor = button.end()
        if cursor < len(source) and source[cursor] == "(":
            cursor = _balanced_end(source, cursor, "(", ")")
        while cursor < len(source) and source[cursor].isspace():
            cursor += 1
        if cursor >= len(source) or source[cursor] != "{":
            continue
        action_end = _balanced_end(source, cursor)
        chain_end = action_end
        label = re.match(r"\s*label\s*:\s*\{", source[action_end:])
        if label:
            label_open = action_end + label.end() - 1
            chain_end = _balanced_end(source, label_open)
        suffix = source[chain_end:chain_end + 900]
        stop = re.search(r"\n\s*(?:struct|enum|class|var\s+body|#Preview|Button)\b", suffix)
        if stop:
            suffix = suffix[:stop.start()]
        yield button.start(), suffix


def _blind_frame(suffix: str) -> str | None:
    for match in _FRAME_RE.finditer(suffix):
        args = match.group(1)
        widths = [float(value) for value in re.findall(r"(?:minWidth|width)\s*:\s*(\d+(?:\.\d+)?)", args)]
        heights = [float(value) for value in re.findall(r"(?:minHeight|height)\s*:\s*(\d+(?:\.\d+)?)", args)]
        if widths and heights and any(28 <= width <= 48 for width in widths) and any(28 <= height <= 48 for height in heights):
            if _CONTENT_SHAPE_RE.search(suffix):
                return match.group(0)
    return None


def scan_swift_defects(source: str, path: str) -> list[dict[str, Any]]:
    """Find indirect spec IDs and structural fake-scroll/hit-target anti-patterns."""
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for prop in USER_FACING_PROPERTY_RE.finditer(source):
        window = source[prop.start():prop.start() + 1400]
        next_prop = re.search(r"\n\s*(?:var|let)\s+\w+", window[1:])
        if next_prop:
            window = window[:next_prop.start() + 1]
        for match in SPEC_ID_PREFIX_RE.finditer(window):
            line = _line(source, prop.start() + match.start())
            key = ("UI_SPEC_ID_DEBUG_LEAK", line)
            if key not in seen:
                seen.add(key)
                findings.append(_finding(
                    "UI_SPEC_ID_DEBUG_LEAK", "Internal Spec ID or Debug Chrome Rendered on User-Facing UI Surface", path, line,
                    match.group(0), "Strip internal A1/V01/Preset/Demo identifiers from user-facing title, label, and displayName strings.",
                ))

    for match in _FAKE_CLIP_RE.finditer(source):
        window = source[match.start():match.start() + 1400]
        clipped = re.search(r"\.clipped\s*\(", window)
        if not clipped or re.search(r"\bScrollView\b|\.safeAreaInset\s*\(\s*edge\s*:\s*\.bottom", window):
            continue
        if not re.search(r"\bScrollContainer\b|\.frame\s*\([^)]*(?:height|maxHeight|minHeight)", source[max(0, match.start() - 220):match.start() + clipped.end()]):
            continue
        line = _line(source, match.start())
        key = ("UI_FAKE_SCROLL_CLIP_CONTAINER", line)
        if key not in seen:
            seen.add(key)
            findings.append(_finding(
                "UI_FAKE_SCROLL_CLIP_CONTAINER", "Fake Fixed-Clip Scroll Container", path, line, window[:240],
                "Use a real ScrollView or a bounded layout with safeAreaInset(edge: .bottom); do not replace scrolling with GeometryReader + .clipped().",
            ))

    for dock in re.finditer(r"\bZStack\s*\(\s*alignment\s*:\s*\.bottom\b", source):
        window = source[dock.start():dock.start() + 1500]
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

    for button, suffix in _button_postfixes(source):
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


def _geometry_occlusion(document: dict[str, Any]) -> list[str]:
    viewport = document.get("viewport") if isinstance(document.get("viewport"), dict) else {}
    width = float(document.get("viewportWidth", viewport.get("width", 0)) or 0)
    height = float(document.get("viewportHeight", viewport.get("height", 0)) or 0)
    nodes = list(_walk_nodes(document))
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
            if node is dock_node:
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

    def changed(first: bytes, second: bytes) -> float:
        step = max(1, width // 160)
        points = range(0, width, step)
        return sum(rgb(first, x) != rgb(second, x) for x in points) / max(1, len(range(0, width, step)))

    errors: list[str] = []
    start = int(height * 0.70)
    for y in range(start, max(start, height - 12)):
        transition = changed(rows[y - 1], rows[y])
        stable = max(changed(rows[index], rows[index + 1]) for index in range(y, min(height - 1, y + 10)))
        if transition > 0.55 and stable < 0.12 and changed(rows[max(0, y - 10)], rows[y - 1]) > 0.08:
            errors.append("VISUAL_BOTTOM_DOCK_OCCLUSION")
            break
    top_transition = changed(rows[0], rows[1])
    top_activity = max(changed(rows[index], rows[index + 1]) for index in range(1, min(12, height - 1)))
    # A sliced glyph usually changes only part of the first row; full-row gradients are normal content.
    if 0.05 < top_transition < 0.45 and top_activity > 0.25:
        errors.append("VISUAL_TOP_EDGE_OR_CONTENT_CLIPPING")
    return errors


def check_visual_occlusion(images: Iterable[Path], geometry_paths: Iterable[Path] = ()) -> tuple[list[str], list[dict[str, Any]]]:
    errors: list[str] = []
    metrics: list[dict[str, Any]] = []
    for image in images:
        image_errors = _pixel_occlusion(Path(image))
        errors.extend(f"{Path(image).name}: {error}" for error in image_errors)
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
    errors, metrics = check_visual_occlusion(images, geometry)
    payload: dict[str, Any] = {"ok": not errors, "errors": errors, "metrics": metrics}
    if errors:
        payload["reference_drawers"], payload["guidance"] = _build_self_disclosing_guidance(
            ["navigation", "interaction"], ["Resolve bottom-dock occlusion/top-edge clipping before accepting screenshot evidence."]
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not errors else 1
