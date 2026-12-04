#!/usr/bin/env python3
"""Manage the design-studio tool and interaction-pattern catalog."""

import argparse
import base64
import datetime as dt
from functools import lru_cache
from html import escape
import json
import importlib.util
import math
import os
import re
import shutil
import struct
import subprocess
import zlib
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from skill_runtime import resolve_vendor_repos_root  # noqa: E402
from skill_runtime.hybrid_rag import VaultIsolationError, hybrid_search, load_design_vault_corpus  # noqa: E402


def _load_sibling_module(cache_name: str, path: Path):
    cached = sys.modules.get(cache_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(cache_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[cache_name] = module
    spec.loader.exec_module(module)
    return module


NAVIGATION = _load_sibling_module("design_studio_navigation_demo", ROOT / "scripts" / "navigation_demo.py")
CHOOSER = _load_sibling_module("design_studio_gallery_chooser", ROOT / "scripts" / "gallery_chooser.py")
PROMPTS = _load_sibling_module("design_studio_gallery_prompts", ROOT / "scripts" / "gallery_prompts.py")
RAG = _load_sibling_module("design_studio_rag", ROOT / "scripts" / "design_rag.py")
SABER = _load_sibling_module("design_studio_saber_palette_scaffold", ROOT / "scripts" / "saber_palette_scaffold.py")
DEFAULT_CATALOG = ROOT / "scripts" / "data" / "catalog.json"
DEFAULT_MARKDOWN = ROOT / "references" / "toolchain-20-matrix.md"
DEFAULT_EVAL_CASES = ROOT / "references" / "eval-cases.json"
DEFAULT_TAXONOMY = ROOT / "scripts" / "data" / "taxonomy-v2.json"
DEFAULT_VAULT_DIR = RAG.resolve_default_design_vault_dir(ROOT / "scripts" / "data" / "vault")
PLATFORMS = {"desktop", "web", "mobile", "shared"}
VAULT_PLATFORMS = {"desktop", "mobile", "web"}
DIMENSIONS = {
    "color-palette", "visual-style", "component", "chart-dataviz",
    "glass-material", "motion-interaction", "layout-navigation", "typography-copy",
}
DIMENSION_PREFIXES = {
    "color-palette": "CL",
    "visual-style": "VS",
    "component": "CP",
    "chart-dataviz": "DV",
    "glass-material": "GM",
    "motion-interaction": "MI",
    "layout-navigation": "LN",
    "typography-copy": "TC",
}
SURFACE_MODES = {"Operate", "Read", "Persuade", "Experience", "Video/Offline"}
CATEGORIES = {
    "code-to-video", "core-ui-motion", "3d-physics", "audio-beat",
    "asset-export", "gesture-physical", "confirmation-safety",
    "spatial-navigation", "micro-feedback-social", "drag-drop-choreography",
    "data-linkage", "filter-sort-recovery", "master-detail-flow", "layout-craft",
    "typography-foundation", "iconography-system", "inspiration-portal",
}
INGEST_PROFILES = {
    "drag-drop-choreography": (
        ("drag and drop", "drag-drop", "drop target", "拖放", "拖入", "拖拽", "文件夹"),
        "idle -> drag -> target_preview -> drop_commit/cancel -> settle",
        "Motion pointer drag with hit testing and a keyboard move action.",
        "SwiftUI draggable/dropDestination with StrataMotion and an accessible move action.",
        "Keep source data and counts unchanged until a valid drop commits.",
    ),
    "confirmation-safety": (
        ("confirm", "confirmation", "destructive", "delete", "undo", "确认", "删除", "撤销"),
        "idle -> intent -> confirmation -> commit/cancel -> recoverable_result",
        "Explicit confirmation state with accessible buttons and pending/error recovery.",
        "SwiftUI confirmationDialog with pending/error state and SensoryFeedback on commit.",
        "Commit once after confirmation; never use motion as the sole safety signal.",
    ),
    "master-detail-flow": (
        ("master-detail", "detail pane", "detail panel", "详情", "主从"),
        "list_ready -> select_record -> detail_loading -> detail_ready/error -> list_ready",
        "Stable selectedId and keyed master list with in-place detail loading/error states.",
        "SwiftUI NavigationSplitView or compact detail sheet preserving selection and scroll.",
        "Preserve list order, filters, and scroll; expose the selected record clearly.",
    ),
    "data-linkage": (
        ("linked", "linkage", "cross-filter", "chart", "summary", "联动", "图表", "汇总", "统计"),
        "ready -> update_shared_state -> recompute_views_and_metrics -> synced -> reset",
        "Shared state with pure derived selectors for linked views and Basalt numeric readouts.",
        "SwiftUI observable state with computed summaries and numericText transitions.",
        "Use one source of truth; preserve independent query, sort, and selection context.",
    ),
    "filter-sort-recovery": (
        ("filter", "sort", "search", "empty state", "no results", "筛选", "排序", "搜索", "无结果", "恢复"),
        "ready -> filter_search_sort -> results/empty/error -> scoped_reset -> restored",
        "Independent query/filter/sort state, derived results, and scoped reset controls.",
        "SwiftUI searchable and sort descriptors with contextual ContentUnavailableView recovery.",
        "Reset only the requested constraint; preserve other filters and sort order.",
    ),
    "spatial-navigation": (
        ("navigation", "navigate", "toolbar", "scrub", "parallax", "导航", "工具栏", "滑选", "视差"),
        "idle -> focus_preview -> destination_commit/cancel -> transition -> settled",
        "Motion shared-layout focus and navigation transitions with keyboard navigation.",
        "SwiftUI navigation state with matchedGeometryEffect and StrataMotion.",
        "Keep focus and destination labels visible; preserve a clear return path.",
    ),
    "micro-feedback-social": (
        ("reaction", "feedback", "like", "badge", "反馈", "表情", "点赞", "气泡", "徽标"),
        "idle -> press -> feedback_preview -> commit/cancel -> acknowledged -> idle",
        "Motion press feedback and Basalt semantic badges with accessible status announcements.",
        "SwiftUI SensoryFeedback and StrataMotion with numericText for changing counts.",
        "Keep counts derived from committed state; feedback must not depend on color alone.",
    ),
    "gesture-physical": (
        ("gesture", "swipe", "peel", "spring", "drag", "pull", "手势", "滑动", "揭角", "拉绳", "弹簧", "拖动"),
        "idle -> gesture -> threshold -> commit/cancel -> spring_settle -> idle",
        "Motion pointer tracking with bounded transforms and tokenized spring settling.",
        "SwiftUI DragGesture with StrataMotion and SensoryFeedback at the commit threshold.",
        "Bound displacement and trigger once per gesture; provide a non-gesture alternative.",
    ),
    "layout-craft": (
        ("layout", "grid", "spacing", "responsive", "alignment", "布局", "网格", "间距", "响应式", "对齐"),
        "ready -> container_or_content_change -> measure -> reflow -> stable",
        "Container queries and CSS grid/flex with Basalt spacing and typography tokens.",
        "SwiftUI Layout/ViewThatFits with DesignTokens spacing and Dynamic Type support.",
        "Use container-driven width budgets; prevent overlap and numeric truncation.",
    ),
}
IP_CATEGORIES = {"data-linkage", "filter-sort-recovery", "master-detail-flow", "layout-craft"}


def load(path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def words(value):
    return set(re.findall(r"[\w]+", str(value).casefold(), re.UNICODE))


def grams(value, size=3):
    value = re.sub(r"\s+", "", str(value).casefold())
    return {value[i:i + size] for i in range(max(0, len(value) - size + 1))}


def similarity(query, candidate):
    query = str(query).casefold().strip()
    candidate = str(candidate).casefold().strip()
    if not query or not candidate:
        return 0.0
    if query in candidate:
        return 1.0
    a, b = words(query), words(candidate)
    token_score = len(a & b) / max(1, len(a | b))
    ag, bg = grams(query), grams(candidate)
    gram_score = len(ag & bg) / max(1, len(ag | bg))
    return round(max(token_score, gram_score), 4)


def searchable(item):
    return " ".join(
        str(item.get(key, ""))
        for key in ("id", "name", "aliases", "source_prompt_zh", "canonical_prompt", "category")
    )


def validate(catalog):
    if not isinstance(catalog, dict) or catalog.get("schema_version") != 1:
        raise ValueError("catalog must be an object with schema_version 1")
    for collection, prefix in (("tools", "T-"), ("patterns", ("MP-", "IP-"))):
        if not isinstance(catalog.get(collection), list):
            raise ValueError(f"{collection} must be a list")
        for item in catalog[collection]:
            required = {"id", "name", "aliases", "category", "platforms", "surface_modes",
                        "motion_tier", "usage_count", "rating", "last_used_at", "usage_history"}
            missing = required - item.keys()
            if missing:
                raise ValueError(f"{item.get('id', '?')} missing {sorted(missing)}")
            valid_prefix = prefix if isinstance(prefix, tuple) else (prefix,)
            if not str(item["id"]).startswith(valid_prefix):
                raise ValueError(f"invalid {collection} id: {item['id']}")
            if not set(item["platforms"]) <= PLATFORMS:
                raise ValueError(f"invalid platforms for {item['id']}")
            if not set(item["surface_modes"]) <= SURFACE_MODES:
                raise ValueError(f"invalid surface modes for {item['id']}")
            if item["motion_tier"] not in {"M1", "M2", "M3", "M4"}:
                raise ValueError(f"invalid motion tier for {item['id']}")
            if item["rating"] not in {"liked", "neutral", "disliked", "unrated"}:
                raise ValueError(f"invalid rating for {item['id']}")
            if not isinstance(item["usage_count"], int) or item["usage_count"] < 0:
                raise ValueError(f"invalid usage count for {item['id']}")
    return catalog


def all_items(catalog, kind="all"):
    if kind == "tool":
        return catalog["tools"]
    if kind == "pattern":
        return catalog["patterns"]
    return catalog["tools"] + catalog["patterns"]


def matches(catalog, query, kind="all", platform=None, surface_mode=None, threshold=0.25):
    result = []
    for item in all_items(catalog, kind):
        if platform and platform not in item["platforms"]:
            continue
        if surface_mode and surface_mode not in item["surface_modes"]:
            continue
        score = similarity(query, searchable(item))
        if score >= threshold:
            result.append({"id": item["id"], "name": item["name"], "score": score,
                           "kind": "tool" if item["id"].startswith("T-") else "pattern"})
    result.sort(key=lambda item: (-item["score"], item["id"]))
    return {"matches": result, "has_duplicate": any(item["score"] >= threshold for item in result)}


def csv_values(value):
    return [part.strip() for part in value.split(",") if part.strip()]


def duplicate(catalog, candidate, collection, threshold=0.55):
    fields = ("name", "aliases", "source_prompt_zh", "canonical_prompt") if collection == "patterns" else (
        "name", "aliases", "category")
    for item in catalog[collection]:
        if item["id"] == candidate["id"]:
            continue
        for field in fields:
            candidate_value = candidate.get(field, "")
            existing_value = item.get(field, "")
            if candidate_value and existing_value and similarity(candidate_value, existing_value) >= threshold:
                return item
    return None


def classify_prompt(text):
    def score(profile):
        return sum(
            bool(re.search(r"(?<!\w)" + re.escape(keyword) + r"(?!\w)", text.casefold()))
            if keyword.isascii() else keyword in text
            for keyword in profile[0]
        )

    category = max(INGEST_PROFILES, key=lambda key: score(INGEST_PROFILES[key]))
    return category if score(INGEST_PROFILES[category]) else "layout-craft"


ITEM_START = re.compile(r"^\s*(?:[-*+•]\s+|(?:\d{1,3}[.)、]|[①②③④⑤⑥⑦⑧⑨⑩]|\(\d{1,3}\))\s*)(.+)$")
BOLD_ITEM = re.compile(r"^\s*\*\*(.+?)\*\*\s*[:：]\s*(.+?)\s*$", re.DOTALL)


def split_segments(text):
    """Split itemized prompts while dropping prose before and after the list."""
    lines = text.splitlines()
    segments = []
    current = None
    for line in lines:
        match = ITEM_START.match(line)
        bold = BOLD_ITEM.match(line)
        if match:
            if current:
                segments.append(" ".join(current).strip())
            current = [match.group(1).strip()]
        elif bold:
            if current:
                segments.append(" ".join(current).strip())
            current = [f"{bold.group(1).strip()}: {bold.group(2).strip()}"]
        elif current and line[:1].isspace() and line.strip():
            current.append(line.strip())
    if current:
        segments.append(" ".join(current).strip())
    return [segment for segment in segments if segment]


def jev_result(text, args):
    if args.no_jev:
        return {}
    payload = json.dumps({"text": text, "task": "design_catalog_ingest"}).encode("utf-8")
    request = urllib.request.Request(args.jev_url, data=payload,
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=1.5) as response:
            value = json.loads(response.read().decode("utf-8"))
        if isinstance(value, dict):
            value = value.get("result", value.get("data", value))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return {}


def classify_segment(text, args):
    result = jev_result(text, args)
    noul = result.get("noul", 1.0)
    try:
        if float(noul) < 0.40 or result.get("is_design_pattern") is False:
            return None
    except (TypeError, ValueError):
        pass
    category = args.category or classify_prompt(text)
    category_confidence = result.get("category_confidence", result.get("categoryConfidence", 0))
    motion_confidence = result.get("motion_confidence", result.get("motionConfidence", 0))
    try:
        category_confidence, motion_confidence = float(category_confidence), float(motion_confidence)
    except (TypeError, ValueError):
        category_confidence = motion_confidence = 0
    if (not args.category and category_confidence >= 0.55
            and result.get("category") in INGEST_PROFILES):
        category = result["category"]
    motion = args.motion_tier or ("M1" if category in IP_CATEGORIES else "M2")
    if not args.motion_tier and motion_confidence >= 0.60 and result.get("motion_tier") in {"M1", "M2", "M3", "M4"}:
        motion = result["motion_tier"]
    return category, motion, result


def next_pattern_id(catalog, category, reserved=None):
    prefix = "IP" if category in IP_CATEGORIES else "MP"
    reserved = reserved or set()
    numbers = [int(match.group(1)) for item in catalog["patterns"]
               if (match := re.fullmatch(rf"{prefix}-(\d+)", item["id"]))]
    number = max(numbers, default=0) + 1
    while f"{prefix}-{number:03d}" in reserved:
        number += 1
    return f"{prefix}-{number:03d}"


def make_pattern(text, category, motion, pattern_id, args):
    _, state, web, mobile, guardrails = INGEST_PROFILES[category]
    normalized = " ".join(text.split())
    prefix = pattern_id.split("-", 1)[0]
    return {
        "id": pattern_id, "name": normalized[:80], "aliases": [], "category": category,
        "platforms": args.platforms, "surface_modes": args.surface_modes, "motion_tier": motion,
        "source_prompt_zh": text, "canonical_prompt": normalized, "state_machine": state,
        "web_implementation": web, "mobile_implementation": mobile,
        "token_guardrails": (f"{guardrails} Reuse DesignTokens/StrataMotion/Basalt tokens; support Light/Dark, "
                              ">=44x44pt hit targets, and prefers-reduced-motion / Reduce Motion without spatial motion."),
        "usage_count": 0, "rating": "unrated", "last_used_at": None, "usage_history": [],
    }


def compact_line(kind, item):
    return f"{kind}: {item['id']} [{item['category']}/{item['motion_tier']}] {item['name']}"


def ocr_image(path, runner=None):
    """Extract Chinese/English text locally with macOS Vision; runner is injectable."""
    runner = runner or subprocess.run
    script = r'''import Foundation
import Vision
import ImageIO
let url = URL(fileURLWithPath: CommandLine.arguments[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil), let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { exit(2) }
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
let handler = VNImageRequestHandler(cgImage: image, options: [:])
try handler.perform([request])
for observation in request.results ?? [] { if let candidate = observation.topCandidates(1).first { print(candidate.string) } }
'''
    try:
        completed = runner(["swift", "-e", script, str(path)], check=True,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"OCR failed for image: {path}") from error
    extracted = completed.stdout.strip()
    if not extracted:
        raise ValueError(f"OCR returned no text for image: {path}")
    return extracted


BAMA_MEASURE_SWIFT = resolve_vendor_repos_root() / "bama/skills/design/design-from-app/scripts/measure.swift"


def _parse_png_palette(path, top=6):
    """Deterministic pure-Python PNG RGB/RGBA palette fallback with full 5-filter unfiltering."""
    raw = Path(path).read_bytes()
    if len(raw) < 33 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        return []
    pos = 8
    width = height = bit_depth = color_type = comp = filt = interlace = 0
    idat = bytearray()
    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        chunk_type = raw[pos + 4:pos + 8]
        chunk_end = pos + 8 + length
        if chunk_end + 4 > len(raw):
            return []
        chunk_data = raw[pos + 8:chunk_end]
        pos = chunk_end + 4
        if chunk_type == b"IHDR" and len(chunk_data) >= 13:
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", chunk_data[:13])
        elif chunk_type == b"IDAT":
            idat.extend(chunk_data)
        elif chunk_type == b"IEND":
            break
    if width <= 0 or height <= 0 or bit_depth != 8 or color_type not in (2, 6) or comp != 0 or filt != 0 or interlace != 0 or not idat:
        return []
    bpp = 3 if color_type == 2 else 4
    try:
        decompressed = zlib.decompress(bytes(idat))
    except zlib.error:
        return []
    row_bytes = width * bpp
    stride = 1 + row_bytes
    prior = bytearray(row_bytes)
    counts = {}
    total = 0
    for y in range(height):
        row_start = y * stride
        if row_start + stride > len(decompressed):
            break
        filter_type = decompressed[row_start]
        row = bytearray(decompressed[row_start + 1:row_start + stride])
        if filter_type == 1:
            for i in range(bpp, row_bytes):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif filter_type == 2:
            for i in range(row_bytes):
                row[i] = (row[i] + prior[i]) & 255
        elif filter_type == 3:
            for i in range(row_bytes):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prior[i]) >> 1)) & 255
        elif filter_type == 4:
            for i in range(row_bytes):
                a = row[i - bpp] if i >= bpp else 0
                b = prior[i]
                c = prior[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        elif filter_type != 0:
            return []
        prior = row
        for x in range(width):
            px = x * bpp
            r, g, b = row[px], row[px + 1], row[px + 2]
            hx = f"#{(r // 4) * 4:02X}{(g // 4) * 4:02X}{(b // 4) * 4:02X}"
            counts[hx] = counts.get(hx, 0) + 1
            total += 1
    if not total:
        return []
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    return [{"hex": hx, "pct": round(cnt * 100.0 / total, 1)} for hx, cnt in ranked]


def measure_image_palette(path, top=6, runner=None):
    """Extract dominant hex palette from a screenshot via BAMA measure.swift, PNG fallback, or hex swatch spec."""
    if SABER.looks_like_palette_spec(path):
        return SABER.parse_palette_spec(path)[:top]
    img_path = Path(path).expanduser()
    if not img_path.is_file():
        raise ValueError(f"image not found for palette measurement: {path}")
    if runner is not None or BAMA_MEASURE_SWIFT.is_file():
        run_fn = runner or subprocess.run
        try:
            completed = run_fn(
                ["swift", str(BAMA_MEASURE_SWIFT), "palette", str(img_path)],
                check=True, capture_output=True, text=True, timeout=30,
            )
            entries = [
                {"hex": m.group(1).upper(), "pct": float(m.group(2))}
                for line in completed.stdout.splitlines()
                if (m := re.match(r"^\s*(#[0-9A-Fa-f]{6})\s+([0-9.]+)%", line))
            ]
            if entries:
                return entries[:top]
        except (OSError, subprocess.SubprocessError):
            pass
    return _parse_png_palette(img_path, top=top)


def ingest(args, catalog, catalog_path, markdown_path):
    if args.text is not None:
        text = args.text.strip()
    elif args.file is not None:
        text = Path(args.file).read_text(encoding="utf-8").strip()
    else:
        text = ocr_image(args.image).strip()
    if not text:
        raise ValueError("input prompt must not be empty")
    segments = [text] if args.no_split else (split_segments(text) or [text])
    if args.id and len(segments) != 1:
        raise ValueError("--id requires a single ingest segment")
    created_items, duplicate_items, skipped_items, reserved = [], [], [], set()
    forced_matches = []
    working = {"patterns": list(catalog["patterns"])}
    for segment in segments:
        classified = classify_segment(segment, args)
        if classified is None:
            skipped_items.append({"text": segment, "reason": "jev_noise"})
            continue
        category, motion, jev = classified
        prefix = "IP" if category in IP_CATEGORIES else "MP"
        candidate_id = args.id or next_pattern_id(catalog, category, reserved)
        if not candidate_id.startswith(prefix + "-"):
            raise ValueError(f"{category} requires an {prefix}- prefixed id")
        if any(item["id"] == candidate_id for item in all_items(catalog)):
            raise ValueError(f"catalog id already exists: {candidate_id}")
        item = make_pattern(segment, category, motion, candidate_id, args)
        found = [{"id": existing["id"], "name": existing["name"]}
                 for existing in working["patterns"] if duplicate({"patterns": [existing]}, item, "patterns")]
        if found and not args.force:
            duplicate_items.append({"id": found[0]["id"], "name": found[0]["name"],
                                     "category": category, "motion_tier": motion,
                                     "duplicate_matches": found, "jev": jev})
        else:
            reserved.add(candidate_id)
            created_items.append(item)
            working["patterns"].append(item)
            if found:
                forced_matches = found
    if created_items and not args.dry_run:
        catalog["patterns"].extend(created_items)
        validate(catalog)
        save(catalog_path, catalog)
        markdown_path.write_text(render(catalog), encoding="utf-8")
    single = len(segments) == 1 and not skipped_items
    if single:
        item = created_items[0] if created_items else None
        dup = duplicate_items[0] if duplicate_items else None
        result = {"pattern": item or {"id": dup["id"], "name": dup["name"], "category": dup["category"], "motion_tier": dup["motion_tier"]},
                  "classification": {"prefix": (item or dup)["id"].split("-", 1)[0], "category": (item or dup)["category"],
                                     "source": "override" if args.category else "automatic"},
                  "duplicate_matches": (dup or {}).get("duplicate_matches", forced_matches),
                  "duplicate_decision": "blocked" if dup else ("forced" if forced_matches else "unique"),
                  "dry_run": args.dry_run, "created": bool(item) and not args.dry_run,
                  "paths": {"catalog": str(catalog_path), "markdown": str(markdown_path)},
                  "actions": (["write_catalog", "render_markdown"] if item and not args.dry_run else [])}
    else:
        result = {"created_items": [{"id": item["id"], "name": item["name"], "category": item["category"], "motion_tier": item["motion_tier"]} for item in created_items],
                  "duplicate_items": duplicate_items, "skipped_items": skipped_items, "dry_run": args.dry_run,
                  "paths": {"catalog": str(catalog_path), "markdown": str(markdown_path)},
                  "actions": (["write_catalog", "render_markdown"] if created_items and not args.dry_run else [])}
    if args.compact:
        for item in result.get("created_items", []): print(compact_line("created", item))
        for item in result.get("duplicate_items", []): print(compact_line("duplicate", item))
        if single: print(compact_line("created" if created_items else "duplicate", item or dup))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if duplicate_items and not created_items else 0


def render_matrix_markdown(catalog):
    lines = [
        "# Design Studio Reference Catalog & Toolchain Matrix",
        "",
        "Generated from `catalog.json`; full per-pattern prompts, Web/Mobile implementations, and guardrails live in `catalog.json` (query on demand via `design_catalog.py search|recommend`).",
        "",
        "## M1–M4 Expressiveness Decision Table",
        "",
        "| Tier | Intent | Typical surfaces | Guardrail |",
        "|---|---|---|---|",
        "| M1 | Micro-feedback | Operate, Read | 100–150ms press, numeric transition, reduced-motion fallback |",
        "| M2 | Spatial & gesture choreography | Operate, Read, Experience | Deterministic state machine, spring settle, 44pt hit targets |",
        "| M3 | Narrative / 3D hero | Persuade, Experience | Tokenized timeline, progressive fallback, no dense-form usage |",
        "| M4 | Code-to-video | Video/Offline, Persuade | Deterministic frame render and reproducible export |",
        "",
        "## Extensible Toolchain (`T-*`)",
        "",
        "| ID | Tool | Category | Platforms | Surface modes | Tier | Rating (Uses) |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in catalog["tools"]:
        lines.append("| {id} | {name} | {category} | {platforms} | {surface_modes} | {tier} | {rating} ({uses}) |".format(
            id=item["id"], name=item["name"], category=item["category"],
            platforms=", ".join(item["platforms"]), surface_modes=", ".join(item["surface_modes"]),
            tier=item["motion_tier"], rating=item["rating"], uses=item["usage_count"]))
    lines += [
        "",
        "## Interactive Pattern Catalog (`IP-*` / `MP-*`)",
        "",
        "| ID | Pattern | Category | Platforms | Tier | State machine | Rating (Uses) |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in catalog["patterns"]:
        lines.append("| {id} | {name} | {category} | {platforms} | {tier} | `{state}` | {rating} ({uses}) |".format(
            id=item["id"], name=item["name"], category=item["category"],
            platforms=", ".join(item["platforms"]), tier=item["motion_tier"],
            state=item["state_machine"], rating=item["rating"], uses=item["usage_count"]))
    lines += [
        "",
        "## CLI Recipes (`Top-3` On-Demand Retrieval)",
        "",
        "- **Saber 60-30-10 Material Separation & Cross-Domain Refs**: `--measure-palette` classifies `canvas` (~60% neutral base `#FAF8F5`/`#0E0D0C`), `structure` (~30% independent secondary material such as Warm Sandstone `#F2EFE9`/`#E2DDD3` + Charcoal `#272522` or Warm Basalt `#181614`/`#221F1C` + Warm Stone `#A8A096`), and `single_accent` (~10%) with `soft_advisory_exit_0` advisories (`palette-monochrome-tint-soup`, `palette-missing-secondary-contrast`); `--ref-role composition|surface_color` tags physical/non-app `Ref A` vs `Ref B`; `--platform html-explore` scaffolds single-file `v01..v04` Layer 1 prototypes.",
        "",
        "```bash",
        'python3 skills/design-studio/scripts/design_catalog.py search --query "滑动确认"',
        "python3 skills/design-studio/scripts/design_catalog.py recommend --platform web --surface-mode Operate",
        'python3 skills/design-studio/scripts/design_catalog.py record-use --id MP-002 --context "checkout" --rating liked',
        'python3 skills/design-studio/scripts/design_catalog.py --measure-palette "#FAF8F5:60,#E2DDD3:30,#1E7A46:10"',
        'python3 skills/design-studio/scripts/design_catalog.py vault-ingest --text "Swiss museum catalogue grid" --ref-role composition --no-jev --dry-run',
        "python3 skills/design-studio/scripts/design_catalog.py scaffold-gallery --platform html-explore --goal <goal>",
        "```",
        "",
    ]
    return "\n".join(lines)


def render(catalog):
    return render_matrix_markdown(catalog)


def catalog_paths(args):
    return Path(args.catalog), Path(args.markdown)


def _kw_match(text, keyword):
    kw = str(keyword).strip()
    if not kw:
        return False
    if kw.isascii():
        return bool(re.search(r"(?<!\w)" + re.escape(kw.casefold()) + r"(?!\w)", text.casefold()))
    return kw.casefold() in text.casefold()


def _jev_classify_v2_request(text, taxonomy, args):
    if getattr(args, "mock_jev_json", None):
        return json.loads(args.mock_jev_json)
    if getattr(args, "no_jev", False):
        return {}
    questions = {
        "is_design_inspiration": {
            "type": "noul",
            "instructions": "Does this text describe a UI/UX design inspiration, color palette, visual style, component, chart, material, motion, layout, or interface copy?",
            "criteria": {"true": "Design or UI/UX related.", "false": "Unrelated noise."},
        }
    }
    for plat, rule in taxonomy.get("platform_rules", {}).items():
        q = rule.get("jev_question", {})
        if q.get("id"):
            questions[q["id"]] = {
                "type": "noul",
                "instructions": q.get("instructions", f"Is this for {plat}?"),
                "criteria": q.get("criteria", {"true": "Yes", "false": "No"}),
            }
    for dim in taxonomy.get("dimensions", []):
        q = dim.get("jev_question", {})
        if q.get("id"):
            questions[q["id"]] = {
                "type": "noul",
                "instructions": q.get("instructions", f"Is this {dim['id']}?"),
                "criteria": q.get("criteria", {"true": "Yes", "false": "No"}),
            }
    if "unittest" in sys.modules and os.environ.get("GTT_JEV_LIVE") != "1":
        return {}
    try:
        parent = subprocess.run(["ps", "-p", str(os.getppid()), "-o", "command="], capture_output=True, text=True, check=False)
        if "unittest" in parent.stdout and os.environ.get("GTT_JEV_LIVE") != "1":
            return {}
    except OSError:
        pass
    source_key = os.environ.get("FALCON_SOURCE_KEY") or os.environ.get("FALCON_API_KEY") or ""
    if not source_key:
        try:
            sk_data = json.loads((Path.home() / ".config" / "falcon" / "source-keys.json").read_text(encoding="utf-8"))
            if isinstance(sk_data, dict):
                for key in ("design-studio", "my-designer", "team-lead", "goal-task"):
                    if isinstance(sk_data.get(key), str) and sk_data[key].strip():
                        source_key = sk_data[key].strip()
                        break
        except (OSError, ValueError, TypeError):
            source_key = ""
    payload = json.dumps({
        "model": "microsoft-decision-1",
        "state": {"text": text, "task": "design_taxonomy_v2_classify"},
        "questions": questions,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Falcon-Agent": "design-studio"}
    if source_key:
        headers["Authorization"] = f"Bearer {source_key}"
        headers["X-Falcon-Source-Key"] = source_key
    req = urllib.request.Request(
        getattr(args, "jev_url", "http://127.0.0.1:19823/v1/systemone"),
        data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            val = json.loads(resp.read().decode("utf-8"))
        if isinstance(val, dict):
            val = val.get("answers", val.get("result", val.get("data", val)))
        return val if isinstance(val, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError):
        return {}


def _extract_noul(jev_data, key):
    if not isinstance(jev_data, dict):
        return None
    entry = jev_data.get(key)
    if isinstance(entry, dict) and "noul" in entry:
        try:
            return float(entry["noul"])
        except (TypeError, ValueError):
            return None
    if isinstance(entry, (int, float)):
        return float(entry)
    return None


def classify_v2_segment(text, taxonomy, args):
    jev = _jev_classify_v2_request(text, taxonomy, args)
    noise_noul = _extract_noul(jev, "is_design_inspiration")
    if noise_noul is None and "noul" in jev:
        try:
            noise_noul = float(jev["noul"])
        except (TypeError, ValueError):
            noise_noul = None
    if (noise_noul is not None and noise_noul < 0.40) or jev.get("is_design_pattern") is False:
        return {"status": "noise_skipped", "text": text, "noul": noise_noul or 0.0}

    learned_plat = taxonomy.get("learned_keywords", {}).get("platforms", {})
    plat_scores = {}
    for plat in ("desktop", "mobile", "web"):
        rule = taxonomy.get("platform_rules", {}).get(plat, {})
        pos_kws = list(rule.get("positive_keywords_zh_en", [])) + list(learned_plat.get(plat, []))
        neg_kws = list(rule.get("negative_keywords_zh_en", []))
        pos_hits = [kw for kw in pos_kws if _kw_match(text, kw)]
        neg_hits = [kw for kw in neg_kws if _kw_match(text, kw)]
        kw_conf = min(0.95, 0.45 + 0.18 * len(pos_hits) - 0.12 * len(neg_hits)) if pos_hits else 0.0
        q_id = rule.get("jev_question", {}).get("id", f"q_platform_{plat}")
        jev_noul = _extract_noul(jev, q_id)
        if jev_noul is not None:
            score = round(max(kw_conf, jev_noul) if pos_hits else jev_noul, 3)
        else:
            score = round(max(0.0, kw_conf), 3)
        plat_scores[plat] = {"score": score, "matched_keywords": pos_hits}

    active_plats = [p for p, info in plat_scores.items() if info["score"] >= 0.60]
    if not active_plats:
        best_plat = max(plat_scores, key=lambda p: plat_scores[p]["score"])
        if plat_scores[best_plat]["score"] > 0.0:
            active_plats = [best_plat]
            plat_confidence = plat_scores[best_plat]["score"]
        else:
            # Default Apple-First dual platform when no explicit platform cue is stated
            active_plats = ["desktop", "mobile"]
            plat_confidence = 0.55
    else:
        plat_confidence = max(plat_scores[p]["score"] for p in active_plats)

    learned_dim = taxonomy.get("learned_keywords", {}).get("dimensions", {})
    dim_scores = {}
    dim_by_id = {d["id"]: d for d in taxonomy.get("dimensions", [])}
    for dim in taxonomy.get("dimensions", []):
        did = dim["id"]
        kws = list(dim.get("keywords_zh_en", [])) + list(learned_dim.get(did, []))
        hits = [kw for kw in kws if _kw_match(text, kw)]
        kw_conf = min(0.96, 0.52 + 0.16 * len(hits)) if hits else 0.0
        q_id = dim.get("jev_question", {}).get("id", f"q_dim_{did.replace('-', '_')}")
        jev_noul = _extract_noul(jev, q_id)
        if jev_noul is not None:
            score = round(max(kw_conf, jev_noul) if hits else jev_noul, 3)
        else:
            score = round(kw_conf, 3)
        sub_slug = dim["sub_categories"][0]["slug"] if dim.get("sub_categories") else "general"
        for sub in dim.get("sub_categories", []):
            for token in (sub.get("slug", ""), sub.get("label_zh", ""), sub.get("label_en", "")):
                if token and _kw_match(text, token):
                    sub_slug = sub["slug"]
                    break
        dim_scores[did] = {"score": score, "matched_keywords": hits, "sub_category": sub_slug}

    ranked_dims = sorted(dim_scores.items(), key=lambda kv: (-kv[1]["score"], kv[0]))
    strong_dims = [did for did, info in ranked_dims if info["score"] >= 0.65]
    primary_dim = ranked_dims[0][0] if ranked_dims and ranked_dims[0][1]["score"] > 0 else "visual-style"
    dim_confidence = ranked_dims[0][1]["score"] if ranked_dims else 0.0
    secondary_dims = [did for did in strong_dims if did != primary_dim][:2]

    is_compound = len(strong_dims) >= 2
    low_confidence = plat_confidence < 0.70 or dim_confidence < 0.70
    needs_llm_fallback = (not getattr(args, "no_llm_fallback", False)) and (
        getattr(args, "llm_fallback", False) or low_confidence or is_compound
    )

    fallback_reasons = []
    if plat_confidence < 0.70:
        fallback_reasons.append("low_platform_confidence")
    if dim_confidence < 0.70:
        fallback_reasons.append("low_dimension_confidence")
    if is_compound:
        fallback_reasons.append("compound_multi_dimension_prompt")

    cards = []
    learned_updates = {"platforms": {}, "dimensions": {}}
    if needs_llm_fallback:
        cards, learned_updates = llm_decompose_inspiration(
            text, taxonomy, active_plats, strong_dims or [primary_dim], dim_scores, args
        )
        route_stage = "stage2_llm_fallback"
    else:
        d_meta = dim_by_id.get(primary_dim, {})
        cards = [
            _build_atomic_card(
                text=text,
                platforms=active_plats,
                primary_dim=primary_dim,
                secondary_dims=secondary_dims,
                sub_category=dim_scores[primary_dim]["sub_category"],
                d_meta=d_meta,
            )
        ]
        route_stage = "stage1_jev_fast_path"

    return {
        "status": "classified",
        "route_stage": route_stage,
        "needs_llm_fallback": needs_llm_fallback,
        "fallback_reasons": fallback_reasons,
        "platforms": active_plats,
        "platform_confidence": round(plat_confidence, 3),
        "primary_dimension": primary_dim,
        "secondary_dimensions": secondary_dims,
        "dimension_confidence": round(dim_confidence, 3),
        "cards": cards,
        "learned_keywords_candidate": learned_updates,
    }


def _build_atomic_card(text, platforms, primary_dim, secondary_dims, sub_category, d_meta,
                       measured_palette=None, archetype_ref=None):
    normalized = " ".join(text.split())
    primitives = d_meta.get("apple_native_primitives", ["SwiftUI", "SF Symbols"])
    hig_routes = d_meta.get("hig_routes", ["design-principles.md", "layout.md"])
    card = {
        "name": normalized[:80],
        "platforms": platforms,
        "primary_dimension": primary_dim,
        "secondary_dimensions": secondary_dims,
        "sub_category": sub_category,
        "prefix": DIMENSION_PREFIXES.get(primary_dim, "VS"),
        "source_prompt_zh": text,
        "canonical_prompt": normalized,
        "apple_native_primitives": primitives[:5],
        "hig_routes": hig_routes,
        "desktop_macos_implementation": (
            f"macOS Native ({', '.join(primitives[:3])}): pointer/hover feedback, keyboard shortcut support, "
            f"and standard window/popover materials per {', '.join(hig_routes[:2])}."
        ),
        "mobile_ios_implementation": (
            f"iOS/iPadOS Native ({', '.join(primitives[:3])}): >=44x44pt touch targets, Size Class adaptive layout, "
            f"and Dynamic Type scaling per {', '.join(hig_routes[:2])}."
        ),
        "native_guardrails": (
            "Apple HIG baseline: semantic Light/Dark colors (>=4.5:1 contrast), Liquid Glass restricted to "
            "floating functional chrome, Reduce Motion & Reduce Transparency respected."
        ),
    }
    if measured_palette:
        card["measured_palette"] = measured_palette
    if archetype_ref:
        card["archetype_ref"] = archetype_ref
    return card


def llm_decompose_inspiration(text, taxonomy, active_plats, target_dims, dim_scores, args):
    if getattr(args, "mock_llm_json", None):
        mock = json.loads(args.mock_llm_json)
        return mock.get("cards", []), mock.get("new_keywords_to_learn", {"platforms": {}, "dimensions": {}})

    dim_by_id = {d["id"]: d for d in taxonomy.get("dimensions", [])}
    clauses = [
        c.strip()
        for c in re.split(r"[；;。！？\n]+|(?:\s+并且\s+|\s+同时\s+|\s+以及\s+|\s+配\s+|\s+with\s+|\s+and\s+)", text)
        if c.strip()
    ]
    cards = []
    if len(target_dims) >= 2:
        for idx, did in enumerate(target_dims):
            d_meta = dim_by_id.get(did, {})
            sub_cat = dim_scores.get(did, {}).get("sub_category", "general")
            clause_text = clauses[idx] if idx < len(clauses) else text
            others = [other for other in target_dims if other != did][:2]
            cards.append(_build_atomic_card(clause_text, active_plats, did, others, sub_cat, d_meta))
    else:
        did = target_dims[0] if target_dims else "visual-style"
        d_meta = dim_by_id.get(did, {})
        sub_cat = dim_scores.get(did, {}).get("sub_category", "general")
        cards.append(_build_atomic_card(text, active_plats, did, [], sub_cat, d_meta))

    # Extract concise candidate domain tokens for self-learning writeback
    candidate_tokens = [
        tok for tok in re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z][A-Za-z0-9_-]{3,20}", text)
        if tok.casefold() not in {"这个", "一个", "需要", "可以", "设计", "支持", "with", "that", "from", "this"}
    ][:3]
    primary_dim = target_dims[0] if target_dims else "visual-style"
    learned = {
        "platforms": {p: candidate_tokens[:1] for p in active_plats if len(active_plats) == 1},
        "dimensions": {primary_dim: candidate_tokens[:2]} if candidate_tokens else {},
    }
    return cards, learned


def _apply_learned_keywords(taxonomy, taxonomy_path, learned_updates):
    changed = False
    lk = taxonomy.setdefault("learned_keywords", {"platforms": {}, "dimensions": {}})
    for plat, toks in learned_updates.get("platforms", {}).items():
        bucket = lk.setdefault("platforms", {}).setdefault(plat, [])
        existing = set(bucket) | set(taxonomy.get("platform_rules", {}).get(plat, {}).get("positive_keywords_zh_en", []))
        for tok in toks:
            if tok and tok not in existing:
                bucket.append(tok)
                existing.add(tok)
                changed = True
    for dim_id, toks in learned_updates.get("dimensions", {}).items():
        bucket = lk.setdefault("dimensions", {}).setdefault(dim_id, [])
        dim_obj = next((d for d in taxonomy.get("dimensions", []) if d["id"] == dim_id), {})
        existing = set(bucket) | set(dim_obj.get("keywords_zh_en", []))
        for tok in toks:
            if tok and tok not in existing:
                bucket.append(tok)
                existing.add(tok)
                changed = True
    if changed:
        save(taxonomy_path, taxonomy)
    return changed


def _next_vault_id(vault_dir, prefix, reserved):
    max_num = 0
    for vf in ("desktop-macos.json", "mobile-ios.json", "web.json"):
        vpath = vault_dir / vf
        if vpath.is_file():
            vdata = load(vpath)
            for item in vdata.get("inspirations", []):
                m = re.fullmatch(rf"{re.escape(prefix)}-(\d+)", str(item.get("id", "")))
                if m:
                    max_num = max(max_num, int(m.group(1)))
    num = max_num + 1
    while f"{prefix}-{num:03d}" in reserved:
        num += 1
    return f"{prefix}-{num:03d}"


def command_classify(args):
    taxonomy_path = Path(args.taxonomy)
    taxonomy = load(taxonomy_path)
    text = _read_ingest_source(args)
    segments = [text] if args.no_split else (split_segments(text) or [text])
    platform_override = getattr(args, "platform", None)
    results = []
    learned_written = False
    for seg in segments:
        res = classify_v2_segment(seg, taxonomy, args)
        if platform_override and res.get("status") == "classified":
            res["platforms"] = [platform_override]
            for card in res.get("cards", []):
                card["platforms"] = [platform_override]
        if args.learn and res.get("status") == "classified":
            if _apply_learned_keywords(taxonomy, taxonomy_path, res.get("learned_keywords_candidate", {})):
                learned_written = True
        results.append(res)
    payload = {
        "schema": "design-classify-result/v2",
        "segment_count": len(segments),
        "learned_keywords_updated": learned_written,
        "results": results,
    }
    if platform_override:
        payload["platform_filter"] = platform_override
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def command_vault_ingest(args):
    taxonomy_path = Path(args.taxonomy)
    vault_dir = Path(args.vault_dir)
    taxonomy = load(taxonomy_path)
    if getattr(args, "image", None):
        image_path = Path(args.image).expanduser()
        if not image_path.is_file():
            raise ValueError(f"image not found: {args.image}")

    palette_target = None
    if getattr(args, "measure_palette", None):
        palette_target = args.image if args.measure_palette is True else args.measure_palette
        if not palette_target:
            raise ValueError("--measure-palette requires --image or an explicit screenshot path")
    raw_palette = measure_image_palette(palette_target) if palette_target else None
    palette_analysis = SABER.classify_palette_roles(raw_palette) if palette_target else None
    measured_palette = palette_analysis["annotated_palette"] if palette_analysis else None
    archetype_ref = getattr(args, "archetype_ref", None)
    ref_meta = SABER.ref_role_descriptor(getattr(args, "ref_role", None))

    try:
        sources = []
        if args.text is not None:
            sources.append(args.text.strip())
        if getattr(args, "file", None) is not None:
            sources.append(Path(args.file).read_text(encoding="utf-8").strip())
        if getattr(args, "image", None) is not None and not sources:
            try:
                sources.append(ocr_image(args.image).strip())
            except ValueError:
                if not measured_palette:
                    raise
        text = "\n".join(source for source in sources if source)
        if not text:
            raise ValueError("input prompt must not be empty")
    except ValueError:
        if measured_palette:
            hex_list = ", ".join(item["hex"] for item in measured_palette[:5])
            text = f"Screenshot measured color palette ({hex_list}) for {archetype_ref or 'AppTheme'}"
        elif getattr(args, "url", []) or getattr(args, "source_url", []):
            urls = (getattr(args, "url", []) or []) + (getattr(args, "source_url", []) or [])
            text = "Web design inspiration: " + ", ".join(part for url in urls for part in csv_values(url))
        else:
            raise
    source_urls = []
    for raw_url in (getattr(args, "url", []) or []) + (getattr(args, "source_url", []) or []):
        source_urls.extend(csv_values(raw_url))
    source_urls = list(dict.fromkeys(source_urls))
    html_recipe_ref = getattr(args, "html_recipe_ref", None)
    optical_source = " ".join([text, html_recipe_ref or "", *source_urls]).casefold()
    web_only_optics = any(marker in optical_source for marker in (
        "gm-004", "fedisplacementmap", "apple_liquid_glass_web", "apple-liquid-glass-html-recipe",
    ))
    image_assets = [str(Path(args.image).expanduser())] if getattr(args, "image", None) else []
    segments = [text] if args.no_split else (split_segments(text) or [text])

    vault_files = {
        "desktop": vault_dir / "desktop-macos.json",
        "mobile": vault_dir / "mobile-ios.json",
        "web": vault_dir / "web.json",
    }
    vaults = {}
    for plat, vpath in vault_files.items():
        vaults[plat] = load(vpath) if vpath.is_file() else {
            "schema": "design-vault-platform/v2",
            "platform": plat,
            "status": "backlog-frozen" if plat == "web" else "active-primary",
            "tools": [],
            "inspirations": [],
        }

    created_cards = []
    skipped_segments = []
    reserved = set()
    learned_written = False

    for seg in segments:
        res = classify_v2_segment(seg, taxonomy, args)
        if res.get("status") != "classified":
            skipped_segments.append(res)
            continue
        for card in res["cards"]:
            cid = _next_vault_id(vault_dir, card["prefix"], reserved)
            reserved.add(cid)
            entry = {
                "id": cid,
                **card,
                "route_stage": res["route_stage"],
                "usage_count": 0,
                "rating": "unrated",
                "last_used_at": None,
            }
            if measured_palette:
                entry["measured_palette"] = measured_palette
            if palette_analysis:
                entry["palette_roles"] = palette_analysis["palette_roles"]
                entry["measured_ratio"] = palette_analysis["measured_ratio"]
                entry["sample_coverage_pct"] = palette_analysis["sample_coverage_pct"]
                entry["material_separation"] = palette_analysis["material_separation"]
            if archetype_ref:
                entry["archetype_ref"] = archetype_ref
            if ref_meta:
                entry.update(ref_meta)
            if image_assets:
                entry["image_assets"] = image_assets
            if source_urls:
                entry["source_urls"] = source_urls
            if html_recipe_ref:
                entry["html_recipe_ref"] = html_recipe_ref
            if web_only_optics:
                entry.update(platforms=["web"], platforms_v2=["web"],
                             html_recipe_ref=html_recipe_ref or "~/Development/handoff/apple-liquid-glass-html-recipe/",
                             web_implementation="Use the linked HTML/CSS/inline SVG optical recipe for Web demos only.",
                             token_guardrails="Keep the WebKit/Gecko fallback; never expose Web shader details to native routing.")
                for key in ("apple_native_primitives", "hig_routes", "desktop_macos_implementation",
                            "mobile_ios_implementation", "native_guardrails"):
                    entry.pop(key, None)
            created_cards.append(entry)
            if not args.dry_run:
                for plat in entry["platforms"]:
                    if plat in vaults:
                        vaults[plat]["inspirations"].append(entry)
        if not args.dry_run and not web_only_optics and res.get("needs_llm_fallback"):
            if _apply_learned_keywords(taxonomy, taxonomy_path, res.get("learned_keywords_candidate", {})):
                learned_written = True

    if created_cards and not args.dry_run:
        for plat, vpath in vault_files.items():
            save(vpath, vaults[plat])

    out = {"schema": "design-vault-ingest/v2", "dry_run": args.dry_run, "created_count": len(created_cards),
           "created_cards": created_cards, "skipped_segments": skipped_segments, "learned_keywords_updated": learned_written}
    if measured_palette is not None:
        out.update(measured_palette=measured_palette, palette_roles=palette_analysis["palette_roles"],
                   measured_ratio=palette_analysis["measured_ratio"], measured_percentages=palette_analysis["measured_percentages"],
                   sample_coverage_pct=palette_analysis["sample_coverage_pct"],
                   material_separation=palette_analysis["material_separation"], advisories=palette_analysis["advisories"])
    if archetype_ref:
        out["archetype_ref"] = archetype_ref
    if ref_meta:
        out.update(ref_meta)
    for k, v in (("image_assets", image_assets), ("source_urls", source_urls), ("html_recipe_ref", html_recipe_ref)):
        if v:
            out[k] = v
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _json_or_csv(value, *, kind):
    if value is None or not str(value).strip():
        return [] if kind == "anti" else {}
    raw = str(value).strip()
    if raw[:1] in "[{":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON for {kind}") from error
        if kind == "anti" and (not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed)):
            raise ValueError("--session-anti-patterns JSON must be an array of strings")
        if kind == "style":
            if not isinstance(parsed, dict):
                raise ValueError("--style-overrides JSON must be an object")
            for key in ("density", "surface"):
                if key in parsed and not isinstance(parsed[key], str):
                    raise ValueError(f"--style-overrides {key} must be a string")
        return parsed
    if kind == "style":
        raise ValueError("--style-overrides must be a JSON object")
    return csv_values(raw)


def _safe_goal(goal):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", goal) or ".." in goal:
        raise ValueError("--goal must be a safe slug (letters, numbers, ., _ or -)")
    return goal


def _gallery_paths(goal, round_number, category=''):
    _safe_goal(goal)
    if round_number < 1 or round_number > 99:
        raise ValueError("--round must be between 1 and 99")
    if category and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,31}', category):
        raise ValueError('--category must be a safe slug')
    root = (Path.home() / "Development" / "handoff").resolve()
    if (root / goal).is_symlink():
        raise ValueError("gallery goal must not be a symlink")
    suffix = f'-{category}' if category else ''
    return root / goal / f"r{round_number}{suffix}"


def _blog_repo(args):
    explicit = getattr(args, "blog_repo", None)
    value = explicit or os.environ.get("DESIGN_DEMO_BLOG_REPO")
    if not value:
        value = str(Path.home() / "Development" / "leepepe.github.io")
    path = Path(value).expanduser()
    if path.exists() and path.is_symlink():
        raise ValueError("blog repo must not be a symlink")
    if not path.exists() and not explicit and not os.environ.get("DESIGN_DEMO_BLOG_REPO"):
        return None
    return path.resolve()


def _blog_manifest(args, manifest):
    if getattr(args, "no_blog_mount", False):
        return None
    blog_repo = _blog_repo(args)
    if blog_repo is None:
        return None
    blog_goal = blog_repo / "demos" / args.goal
    if blog_goal.exists() and blog_goal.is_symlink():
        raise ValueError("blog demo goal must not be a symlink")
    manifest["blog_demo_dir"] = str(blog_goal)
    suffix = f"-{getattr(args, 'category', '')}" if getattr(args, 'category', '') else ""
    manifest["blog_demo_url"] = f"https://leepepe.github.io/demos/{args.goal}/r{args.round}{suffix}/"
    return blog_repo, blog_goal


def _mount_blog(destination, args, manifest):
    prepared = _blog_manifest(args, manifest)
    if prepared is None:
        return None
    blog_repo, blog_goal = prepared
    suffix = f"-{getattr(args, 'category', '')}" if getattr(args, 'category', '') else ""
    blog_round = blog_goal / f"r{args.round}{suffix}"
    if blog_round.exists() or blog_round.is_symlink():
        raise ValueError(f"blog demo round already exists or is unsafe: {blog_round}")
    blog_round.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(destination, blog_round)
    save(blog_round / "manifest.json", manifest)
    _update_goal_portal(destination.parent, args.goal, blog_goal)
    _update_demos_hub(blog_repo)
    if getattr(args, "push_blog", False) and (blog_repo / ".git").exists():
        subprocess.run(["git", "-C", str(blog_repo), "add", "-A", f"demos/{args.goal}", "demos/index.html"], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        subprocess.run(["git", "-C", str(blog_repo), "commit", "--only", "-m",
                        f"chore(demos): mount ephemeral demo {args.goal} r{args.round}", "-m",
                        "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
                        "--", f"demos/{args.goal}", "demos/index.html"], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        subprocess.run(["git", "-C", str(blog_repo), "push"], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return manifest


def _reject_symlinks(root, label):
    if root.is_symlink():
        raise ValueError(f"refusing symlink {label}: {root}")
    if not root.exists():
        return
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in dirs + files:
            path = current_path / name
            if path.is_symlink():
                raise ValueError(f"refusing symlink {label}: {path}")


def _cleanup_paths(args):
    _safe_goal(args.goal)
    handoff_root = Path(args.handoff_root).expanduser()
    raw_blog_repo = Path(args.blog_repo).expanduser() if args.blog_repo else None
    if raw_blog_repo is not None and raw_blog_repo.is_symlink():
        raise ValueError("blog repo must not be a symlink")
    blog_repo = raw_blog_repo.resolve() if raw_blog_repo else _blog_repo(args)
    blog_goal = blog_repo / "demos" / args.goal if blog_repo else None
    goal_root = handoff_root / args.goal
    if goal_root.is_symlink():
        raise ValueError("handoff goal must not be a symlink")
    if blog_goal and blog_goal.exists():
        _reject_symlinks(blog_goal, "blog demo tree")
    rounds = []
    if goal_root.is_dir():
        for child in goal_root.iterdir():
            if re.fullmatch(r"(?:r|app-nav-r)\d+(?:-[A-Za-z0-9._-]+)?|demos", child.name):
                _reject_symlinks(child, "handoff demo tree")
                rounds.append(child)
    return blog_repo, blog_goal, goal_root, rounds


def command_cleanup_demo(args):
    blog_repo, blog_goal, goal_root, rounds = _cleanup_paths(args)
    removed_blog = []
    if blog_goal and blog_goal.exists():
        removed_blog = [str(path.relative_to(blog_repo)) for path in blog_goal.rglob("*") if path.is_file()]
        removed_blog.append(str(blog_goal.relative_to(blog_repo)))
    removed_rounds = [str(path) for path in rounds]
    portal = goal_root / 'index.html'
    if portal.is_symlink():
        raise ValueError('refusing symlink handoff portal')
    remove_portal = portal.is_file() and 'id="gallery-config"' in portal.read_text(encoding='utf-8')
    preserved = []
    if goal_root.is_dir():
        for path in goal_root.iterdir():
            if path.name not in {item.name for item in rounds} and not (remove_portal and path == portal):
                preserved.append(str(path))
    receipt = {"ok": True, "goal": args.goal, "removed_blog_paths": removed_blog,
               "removed_handoff_rounds": removed_rounds, "preserved_handoff_files": preserved,
               "blog_committed": False, "removed_handoff_portal": str(portal) if remove_portal else None}
    if args.dry_run:
        print(json.dumps(receipt, ensure_ascii=False, indent=2)); return 0
    for path in rounds:
        shutil.rmtree(path)
    if remove_portal:
        portal.unlink()
    if blog_goal and blog_goal.exists():
        shutil.rmtree(blog_goal)
    _update_demos_hub(blog_repo)
    if blog_repo and (blog_repo / ".git").exists():
        check = subprocess.run(["git", "-C", str(blog_repo), "status", "--porcelain", "--", "demos/index.html", f"demos/{args.goal}"],
                                check=True, stdout=subprocess.PIPE, text=True)
        if check.stdout.strip():
            subprocess.run(["git", "-C", str(blog_repo), "add", "-A", f"demos/{args.goal}", "demos/index.html"], check=True)
            subprocess.run(["git", "-C", str(blog_repo), "commit", "--only", "-m",
                            f"chore(demos): cleanup ephemeral demo {args.goal}", "-m",
                            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
                            "--", f"demos/{args.goal}", "demos/index.html"], check=True)
            receipt["blog_committed"] = True
            if args.push_blog:
                subprocess.run(["git", "-C", str(blog_repo), "push"], check=True)
    print(json.dumps(receipt, ensure_ascii=False, indent=2)); return 0


def _infer_preview_selection_round(receipts_dir: Path, explicit_round: int | None = None) -> int:
    if explicit_round is not None:
        if explicit_round < 1 or explicit_round > 999:
            raise ValueError("--round must be an integer between 1 and 999")
        return explicit_round
    parent_name = receipts_dir.parent.name if receipts_dir.parent else ""
    existing_rounds = []
    if receipts_dir.is_dir():
        for child in receipts_dir.iterdir():
            m = re.fullmatch(r"preview-selection-r(\d+)(?:-archived)?\.json", child.name)
            if m:
                existing_rounds.append(int(m.group(1)))
    if existing_rounds:
        return max(existing_rounds) + 1
    m_parent = re.search(r"(?:^|[-_])r(\d+)(?:[-_]|$)", parent_name)
    if m_parent:
        return max(1, int(m_parent.group(1)))
    return 1


def _clean_preview_selection_payload(previous: dict | None = None) -> dict:
    base = dict(previous) if isinstance(previous, dict) else {}
    clean: dict = {
        "schema": base.get("schema", 1) if isinstance(base.get("schema"), int) else 1,
        "selectedVariantID": "",
        "starredVariantIDs": [],
        "notesByVariant": {},
        "updatedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for passthrough in ("appearance", "allExpanded", "speedMultiplier"):
        if passthrough in base:
            clean[passthrough] = base[passthrough]
    if "variants" in base:
        clean["variants"] = {}
    return clean


def command_reset_preview_selection(args):
    raw_dir = Path(args.receipts_dir).expanduser()
    if raw_dir.is_symlink():
        raise ValueError("receipts-dir must not be a symlink")
    receipts_dir = raw_dir.resolve()
    if receipts_dir.exists() and not receipts_dir.is_dir():
        raise ValueError(f"receipts-dir is not a directory: {receipts_dir}")
    target_file = receipts_dir / "preview-selection.json"
    if target_file.is_symlink():
        raise ValueError("refusing symlink preview-selection.json")

    round_num = _infer_preview_selection_round(receipts_dir, getattr(args, "round", None))
    archive_file = receipts_dir / f"preview-selection-r{round_num}.json"
    if archive_file.is_symlink():
        raise ValueError(f"refusing symlink archive file: {archive_file}")
    if archive_file.exists() and not getattr(args, "force", False):
        raise ValueError(f"archive already exists (pass --force or explicit --round): {archive_file}")

    previous_data = None
    archived = False
    if target_file.is_file():
        previous_data = load(target_file)
        if not isinstance(previous_data, dict):
            raise ValueError(f"preview-selection.json must contain a JSON object: {target_file}")
        archived = True

    clean_payload = _clean_preview_selection_payload(previous_data)
    receipt = {
        "ok": True,
        "receipts_dir": str(receipts_dir),
        "round": round_num,
        "archived": archived,
        "archive_file": str(archive_file) if archived else None,
        "selection_file": str(target_file),
        "reset_state": {
            "selectedVariantID": clean_payload["selectedVariantID"],
            "starredVariantIDs": clean_payload["starredVariantIDs"],
            "notesByVariant": clean_payload["notesByVariant"],
        },
    }
    if getattr(args, "dry_run", False):
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0

    receipts_dir.mkdir(parents=True, exist_ok=True)
    if archived:
        shutil.copy2(target_file, archive_file)
    save(target_file, clean_payload)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


def command_check_preview_selection(args):
    target_file = Path(args.file).expanduser()
    violations = []
    if target_file.is_symlink():
        violations.append("symlink_forbidden")
    elif not target_file.is_file():
        violations.append("file_not_found")
    else:
        try:
            data = load(target_file)
        except (OSError, json.JSONDecodeError) as exc:
            violations.append(f"invalid_json:{exc}")
            data = None
        if not isinstance(data, dict):
            if data is not None:
                violations.append("payload_must_be_object")
        else:
            sel = data.get("selectedVariantID", "")
            if sel not in ("", None):
                violations.append(f"stale_selectedVariantID:{sel}")
            stars = data.get("starredVariantIDs")
            if not isinstance(stars, list) or len(stars) > 0:
                violations.append("stale_or_invalid_starredVariantIDs")
            notes = data.get("notesByVariant")
            if not isinstance(notes, dict) or any(str(v).strip() for v in notes.values()) or len(notes) > 0:
                violations.append("stale_or_invalid_notesByVariant")
            variants = data.get("variants")
            if isinstance(variants, dict):
                for vid, vstate in variants.items():
                    if isinstance(vstate, dict) and (
                        vstate.get("isSelected") is True
                        or vstate.get("isStarred") is True
                        or str(vstate.get("notes", "")).strip()
                    ):
                        violations.append(f"stale_variant_entry:{vid}")
            if getattr(args, "require_archive", False):
                archives = list(target_file.parent.glob("preview-selection-r*.json"))
                if not archives:
                    violations.append("missing_round_archive")

    report = {
        "ok": len(violations) == 0,
        "file": str(target_file),
        "violation_count": len(violations),
        "violations": violations,
    }
    if not report["ok"]:
        print(json.dumps(report, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


@lru_cache(maxsize=8)
def _gallery_map_png(width, height):
    """Encode a rounded-rectangle lens: inward Snell offsets in RG, signed light in B."""
    radius = min(28, min(width, height) / 2 - 1)
    bezel = min(12, radius / 2)
    direction_radius = min(radius + bezel, min(width, height) / 2 - .5)

    def profile(depth):
        if depth >= bezel:
            return 0.0, .04
        t = max(.0001, depth / bezel)
        q = 1 - t
        height_factor = (1 - q ** 4) ** .25
        slope = q ** 3 / (1 - q ** 4) ** .75
        alpha = math.atan(slope)
        beta = math.asin(math.sin(alpha) / 1.5)
        offset = (4 + bezel * height_factor) * math.tan(alpha - beta)
        ca, cb = math.cos(alpha), math.cos(beta)
        fresnel = (((ca - 1.5 * cb) / (ca + 1.5 * cb)) ** 2
                   + ((1.5 * ca - cb) / (1.5 * ca + cb)) ** 2) / 2
        return offset, fresnel

    def distance(x, y, r):
        qx, qy = abs(x) - (width / 2 - r), abs(y) - (height / 2 - r)
        return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r

    rows = bytearray()
    for row in range(height):
        rows.append(0)
        y = row + .5 - height / 2
        for column in range(width):
            x = column + .5 - width / 2
            depth = -distance(x, y, radius)
            if depth <= 0 or depth >= bezel:
                rows.extend((128, 128, 128, 255))
                continue
            # A wider direction field prevents diagonal seams near rounded corners.
            qx = max(abs(x) - (width / 2 - direction_radius), 0)
            qy = max(abs(y) - (height / 2 - direction_radius), 0)
            length = math.hypot(qx, qy)
            nx = math.copysign(qx / length, x)
            ny = math.copysign(qy / length, y)
            offset, fresnel = profile(depth)
            magnitude = min(offset / 12, 1)
            before, after = max(.0001, depth - .05), min(bezel, depth + .05)
            derivative = (profile(after)[0] - profile(before)[0]) / (after - before)
            transmission = max(.25, min(1, 1 + derivative)) ** (1 / 2.2)
            facing = -(nx + ny) / math.sqrt(2)
            illumination = max(facing, 0) + .38 * max(-facing, 0)
            light = .8 * fresnel * illumination - .65 * (1 - transmission)
            values = (128 - 127 * nx * magnitude, 128 - 127 * ny * magnitude,
                      128 + 127 * light)
            rows.extend((*[max(0, min(255, round(v))) for v in values], 255))

    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('!2I5B', width, height, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(rows))) + chunk(b'IEND', b''))


def _gallery_svg(width=342, height=72):
    encoded = base64.b64encode(_gallery_map_png(width, height)).decode()
    return f'''<svg class="optical-defs" aria-hidden="true" focusable="false" width="0" height="0" xmlns="http://www.w3.org/2000/svg">
  <filter id="apple-liquid-glass" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">
    <feImage href="data:image/png;base64,{encoded}" x="0" y="0" width="100%" height="100%" preserveAspectRatio="none" result="squircle-map" />
    <feGaussianBlur in="SourceGraphic" stdDeviation="0.55" result="soft" />
    <feColorMatrix in="soft" values="1 0 0 0 0 0 1 0 0 0 0 0 1 0 0 0 0 0 0 1" result="opaque" />
    <feDisplacementMap in="opaque" in2="squircle-map" scale="22.8" xChannelSelector="R" yChannelSelector="G" result="red-offset" />
    <feDisplacementMap in="opaque" in2="squircle-map" scale="24" xChannelSelector="R" yChannelSelector="G" result="green-offset" />
    <feDisplacementMap in="opaque" in2="squircle-map" scale="25.2" xChannelSelector="R" yChannelSelector="G" result="blue-offset" />
    <feColorMatrix in="red-offset" values="1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0" result="red-channel" />
    <feColorMatrix in="green-offset" values="0 0 0 0 0 0 1 0 0 0 0 0 0 0 0 0 0 0 1 0" result="green-channel" />
    <feColorMatrix in="blue-offset" values="0 0 0 0 0 0 0 0 0 0 0 0 1 0 0 0 0 0 0 1 0" result="blue-channel" />
    <feComposite in="red-channel" in2="green-channel" operator="arithmetic" k2="1" k3="1" result="rg" />
    <feComposite in="rg" in2="blue-channel" operator="arithmetic" k2="1" k3="1" result="rgb" />
    <feColorMatrix in="rgb" type="saturate" values="1.35" result="saturated" />
    <feColorMatrix in="squircle-map" values="0 0 2 0 0 0 0 2 0 0 0 0 2 0 0 0 0 0 0 1" result="transmission" />
    <feBlend in="saturated" in2="transmission" mode="multiply" result="caustic" />
    <feColorMatrix in="squircle-map" values="0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 0 0 2 0 -1" result="fresnel" />
    <feComposite in="fresnel" in2="caustic" operator="over" />
  </filter>
</svg>'''


def _gallery_tokens():
    colors = {
        "paper": "#f5f5f0", "surface": "#fff", "inset": "#eeefea",
        "text": "#242822", "secondary": "#62685e", "line": "#dcded6",
        "accent": "#31694b", "accent-soft": "#e5eee4", "agent": "#795e78", "ring": "#31694b",
        "ink": "#242822", "muted": "#62685e", "focus": "#31694b",
        "shadow-faint": "#1f294812", "shadow-soft": "#1f294819",
        "shadow-solid": "#1f294826", "shadow-glass": "#1f29482b",
        "action": "#31694b", "eyebrow": "#62685e", "divider": "#dcded6",
        "border-control": "#dcded6", "border-strong": "#c5c8be", "border": "#dcded6",
        "wallpaper-cool": "#93b7f5", "wallpaper-warm": "#f4bca7",
        "gallery-canvas": "#f5f5f0", "canvas": "#f5f5f0",
        "white": "#fff", "mask-opaque": "#000", "glass-clear": "#ffffff12",
        "caustic-inset": "#ffffff30", "glass-veil": "#ffffff38", "rim-dim": "#ffffff40",
        "rim-bounce": "#ffffff66", "rim-secondary": "#ffffffad",
        "glass-button": "#ffffffb8", "rim-primary": "#ffffffed",
        "paper-warm": "#fffaf2", "paper-dark": "#171b18",
        "ink-inverse": "#edf1e9", "muted-inverse": "#abb4a5",
        "traffic-red": "#ef4444", "traffic-yellow": "#f59e0b", "traffic-green": "#22c55e",
        "archetype-005": "var(--focus)", "archetype-006": "#a84b29",
        "archetype-007": "#187160", "archetype-008": "#7145bc",
        "glass": "var(--glass-veil)", "radius": "28px",
    }
    return ":root {\n" + "\n".join(f"  --{name}: {value};" for name, value in colors.items()) + "\n}\n"


def _gallery_html(title, variant, platform, metadata, anti_patterns, overrides):
    width, height = (390, 844) if platform == "mobile" else (1280, 800)
    p0, fold, archetype = metadata["p0"], metadata["axis_y"], metadata["archetype"]
    content = metadata.get('content') or 'Keep the next meaningful step in focus.'
    palettes = {
        'v01': ('#f7f1e8', '#b94f45'), 'v02': ('#eef5f2', '#187160'),
        'v03': ('#f0eef9', '#7145bc'), 'v04': ('#edf4fb', '#3568d4'),
        'v05': ('#fff3e5', '#a84b29'), 'v06': ('#eef7fa', '#1d7185'),
        'v07': ('#f6f0e9', '#b44774'), 'v08': ('#eff4ea', '#557c3e'),
        'v09': ('#f3f0e8', '#66543a'), 'v10': ('#f7edf2', '#9d3f72'),
    }
    surface_hex, accent = palettes.get(variant, ('#f8fafc', '#3568d4'))
    fold_markup = {
        "accordion": '<details open><summary>Next steps</summary><p>One clear action, with supporting detail on demand.</p></details><details><summary>Recent context</summary><p>Earlier activity stays secondary.</p></details>',
        "segmented-lens": '<div class="lens" role="tablist" aria-label="Context lens"><button role="tab" id="tab-focus" aria-selected="true" aria-controls="panel-focus">Focus</button><button role="tab" id="tab-detail" aria-selected="false" aria-controls="panel-detail" tabindex="-1">Breakdown</button></div><div role="tabpanel" id="panel-focus" aria-labelledby="tab-focus">One next step, ready when you are.</div><div role="tabpanel" id="panel-detail" aria-labelledby="tab-detail" hidden>Three supporting signals, shown only on request.</div>',
        "swwallet": '<div class="stack" aria-label="Context pockets"><button data-depth="0">Front pocket · next step</button><button data-depth="1" tabindex="-1">Middle pocket · context</button><button data-depth="2" tabindex="-1">Back pocket · history</button></div><button id="next-pocket">Next pocket</button>',
    }[fold]
    metric, label = {"next-action": ("08:30", "Your next action"), "timeline": ("3", "Moments to explore"),
                     "context": ("82%", "Your context signal"), "recovery": ("Ready", "A clear way forward")}.get(p0, ("Now", "Your current direction"))
    layout = metadata.get('layout', 'hero-top')
    whitespace = metadata.get('whitespace', 'balanced')
    glass_geometry = metadata.get('glass_geometry', 'wide')
    density = {"airy": "20px", "compact": "12px"}.get(overrides.get("density"), {"tight": "12px", "balanced": "16px", "open": "24px"}[whitespace])
    morphologies = {
        'v01': ('bento-grid', '<div class="bento-grid"><article>Signal</article><article>Next step</article></div>'),
        'v02': ('timeline-rail', '<ol class="timeline-rail"><li>Captured</li><li>Reviewed</li><li>Ready</li></ol>'),
        'v03': ('pulse-matrix', '<div class="pulse-matrix"><span>Now</span><span>Later</span><span>Done</span></div>'),
        'v04': ('ring-gauge', '<div class="ring-gauge" role="img" aria-label="Progress 82 percent">82%</div>'),
        'v05': ('master-detail', '<div class="master-detail"><nav>Items</nav><article>Selected item</article></div>'),
        'v06': ('split-workbench', '<div class="split-workbench"><aside>Inputs</aside><section>Workspace</section></div>'),
        'v07': ('floating-island', '<div class="floating-island"><button>Primary island action</button></div>'),
        'v08': ('pocket-deck', '<div class="pocket-deck"><div>Front</div><div>Context</div><div>History</div></div>'),
        'v09': ('command-stage', '<div class="command-stage"><label>Command</label><kbd>⌘K</kbd></div>'),
        'v10': ('editorial-poster', '<figure class="editorial-poster"><figcaption>Today\'s direction</figcaption></figure>'),
    }
    topology, topology_markup = morphologies.get(variant, ('reference-stage', '<div class="reference-stage">Current direction</div>'))
    config = {'schema': 'screen-page/v3', 'id': variant, 'platform': platform, 'metadata': metadata,
              'session_anti_patterns': anti_patterns, 'style_overrides': overrides}
    surface = surface_hex
    ink = "var(--ink-inverse)" if overrides.get("surface") == "dark" else "var(--ink)"
    muted = "var(--muted-inverse)" if overrides.get("surface") == "dark" else "var(--muted)"
    anti = escape(" ".join(str(item) for item in anti_patterns))
    script = '''const tabs=[...document.querySelectorAll('[role=tab]')];
function activate(i){tabs.forEach((tab,j)=>{tab.setAttribute('aria-selected',j===i);tab.tabIndex=j===i?0:-1;document.getElementById(tab.getAttribute('aria-controls')).hidden=j!==i;});}
tabs.forEach((tab,i)=>{tab.onclick=()=>activate(i);tab.onkeydown=e=>{let j;if(e.key==='ArrowRight')j=(i+1)%tabs.length;else if(e.key==='ArrowLeft')j=(i+tabs.length-1)%tabs.length;else if(e.key==='Home')j=0;else if(e.key==='End')j=tabs.length-1;else return;e.preventDefault();activate(j);tabs[j].focus();};});
const pockets=[...document.querySelectorAll('.stack button')];let front=0;
function pocket(i){front=i;pockets.forEach((card,j)=>{const depth=(j-i+pockets.length)%pockets.length;card.dataset.depth=depth;card.tabIndex=depth===0?0:-1;card.setAttribute('aria-label',`Pocket ${j+1} of ${pockets.length}${depth===0?', front':''}`);});}
if(pockets.length){pocket(0);document.querySelector('#next-pocket').onclick=()=>pocket((front+1)%pockets.length);pockets.forEach(card=>card.onclick=()=>pocket((front+1)%pockets.length));}
const details=[...document.querySelectorAll('details')];details.forEach(item=>item.addEventListener('toggle',()=>{if(item.open)details.filter(other=>other!==item).forEach(other=>other.open=false);}));
document.querySelector('#reset-view').onclick=()=>{if(tabs.length)activate(0);if(pockets.length)pocket(0);details.forEach((item,i)=>item.open=i===0);document.querySelector('#action-state').textContent='View reset';};
document.querySelector('#continue').onclick=()=>document.querySelector('#action-state').textContent='Direction selected';
if(/(?:Chrome|Chromium|Edg|OPR)\\//.test(navigator.userAgent)&&!/(?:Firefox|FxiOS|EdgiOS|CriOS)/.test(navigator.userAgent))document.querySelector('.glass-card').style.setProperty('--lg-backdrop-filter','url(#apple-liquid-glass) blur(2.5px) saturate(135%)');'''
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title><link rel="stylesheet" href="tokens.css"><link rel="stylesheet" href="screen.css"></head>
<body class="preview"><main class="mockup topology-{topology} archetype-{archetype.lower()} fold-{fold} layout-{layout} whitespace-{whitespace} glass-{glass_geometry}" style="--frame-width:{width}px;--frame-height:{height}px;--variant-accent:{accent};--space:{density};--content-surface:{surface};--content-ink:{ink};--content-muted:{muted}" data-p0="{p0}" data-axis-y="{fold}" data-archetype="{archetype}" data-session-anti-patterns="{anti}">
{_gallery_svg(342 if platform == 'mobile' else 560, 72)}
<header><span class="eyebrow">{variant} · {archetype}</span><h1>{p0.replace('-', ' ').title()}</h1></header>
<section class="content"><div class="hero"><span class="metric">{metric}</span><strong>{label}</strong><p>{escape(content)}</p></div>{topology_markup}<div class="fold-panel">{fold_markup}</div><div class="secondary"><span>History · yesterday</span><span>Ambient context</span></div></section>
<nav class="glass-card" aria-label="Actions"><button id="reset-view">Reset view</button><span id="action-state" role="status">Choose a direction</span><button id="continue">Continue</button></nav>
</main><script id="page-config" type="application/json">{NAVIGATION.json_script(config)}</script><script>{script}</script></body></html>'''


def _frame_mode(manifest):
    return manifest.get('frame_mode') or ('mobile' if manifest.get('platform') == 'mobile' else 'web' if manifest.get('platform') == 'web' else 'macos')


def _gallery_index(manifest, prefix=""):
    return CHOOSER.render(manifest["goal"], [manifest], _gallery_tokens(), prefix=prefix)


def _render_goal_portal_index(goal, manifests):
    return CHOOSER.render(goal, manifests, _gallery_tokens(), portal=True)


def _portal_manifests(root, goal):
    manifests = []
    for child in sorted(root.iterdir() if root.is_dir() else [], key=lambda p: p.name):
        path = child / 'manifest.json'
        if child.is_symlink() or not child.is_dir() or path.is_symlink() or not path.is_file():
            continue
        try:
            item = load(path)
            if not isinstance(item, dict) or item.get('goal') != goal:
                continue
            if item.get('schema') not in {'tenfold-gallery/v1', 'design-gallery/v2'}:
                continue
            _safe_goal(item.get('category') or f'r{item["round"]}')
            if type(item.get('round')) is not int or not 1 <= item['round'] <= 99:
                continue
            if item.get('platform') not in {'mobile', 'desktop', 'web'}:
                continue
            if not re.fullmatch(r'(?:r\d+(?:-[A-Za-z0-9._-]+)?|[A-Za-z0-9][A-Za-z0-9._-]{0,63})', child.name):
                continue
            if item.get('mode') == 'app-nav':
                expected = {f'app{i:02d}' for i in range(1, 5)}
            else:
                count = item.get('count', len(item.get('variants', [])))
                expected = {f'v{i:02d}' for i in range(1, count + 1)} if count in {4, 10} else set()
                if len(item.get('variants', [])) not in {4, 10}:
                    expected = set()
            if {v['id'] for v in item['variants']} != expected:
                continue
            item['_path'] = child.name
            item['_root_dir'] = str(child)
            CHOOSER.cards_for(item, child.name + '/', reference=False, root_dir=child)
            manifests.append(item)
        except (OSError, ValueError, TypeError, KeyError, StopIteration):
            continue
    return manifests


def _update_goal_portal(goal_root, goal, blog_goal=None):
    for root in (goal_root, blog_goal):
        if root is None:
            continue
        manifests = _portal_manifests(root, goal)
        if manifests:
            (root / "index.html").write_text(_render_goal_portal_index(goal, manifests), encoding="utf-8")


def _update_demos_hub(blog_repo):
    if blog_repo is None:
        return None
    blog_root = Path(blog_repo).resolve()
    demos = blog_root / 'demos'
    demos.mkdir(parents=True, exist_ok=True)
    hub = demos / 'index.html'
    builder = blog_root / 'build_site.py'
    if builder.is_symlink() or (builder.exists() and not builder.is_file()):
        return hub if hub.is_file() else None
    if builder.is_file():
        subprocess.run([sys.executable, str(builder)], cwd=str(blog_root), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return hub
    hub.write_text(CHOOSER.render_demos_hub(demos, _gallery_tokens()), encoding='utf-8')
    return hub



def _load_app_flows(args):
    return NAVIGATION.load_schemes(args)


def _app_nav_html(scheme, app_index, platform, anti_patterns=None, overrides=None):
    return NAVIGATION.app_html(scheme, app_index, platform, _gallery_svg(), anti_patterns, overrides)


def command_scaffold_app_nav(args):
    schemes = _load_app_flows(args)
    destination = _gallery_paths(args.goal, args.round, getattr(args, 'category', ''))
    anti_patterns = _json_or_csv(args.session_anti_patterns, kind='anti')
    overrides = _json_or_csv(args.style_overrides, kind='style')
    NAVIGATION.presentation(overrides)
    NAVIGATION.session_contract(anti_patterns, overrides)
    if args.platform not in {'mobile', 'ios', 'ipados', 'desktop', 'macos', 'web'}:
        raise ValueError('app-nav platform must be mobile, desktop/macos, or web')
    platform = 'desktop' if args.platform == 'macos' else ('mobile' if args.platform in {'ios', 'ipados'} else args.platform)
    if destination.exists() or destination.is_symlink(): raise ValueError(f'gallery round already exists or is unsafe: {destination}')
    manifest={'schema':'design-gallery/v2','mode':'app-nav','goal':args.goal,'round':args.round,'platform':platform,'frame_mode':('macos' if platform == 'desktop' else platform),'category':getattr(args,'category','') or f'r{args.round}','category_title':getattr(args,'category_title','') or '', 'frame':{'width':390,'height':844} if platform == 'mobile' else {'width':1280,'height':800},'app_context':schemes[0]['context'],'session_anti_patterns':anti_patterns,'style_overrides':overrides,'schemes':schemes,'variants':[{'id':x['id'],'title':x['title'],'navigation_model':x['navigation_model'],'screens':[p['id'] for p in x['screens']], **({k: x[k] for k in ('summary', 'one_liner', 'summary_zh') if k in x})} for x in schemes]}
    for variant, scheme in zip(manifest['variants'], schemes):
        variant['summary'] = CHOOSER._summary_for(manifest, variant, scheme)
    prompts = PROMPTS.prepare(manifest, getattr(args, 'prompts_dir', None))
    _blog_manifest(args, manifest)
    destination.mkdir(parents=True)
    PROMPTS.write(destination, prompts)
    for i,scheme in enumerate(schemes,1): (destination/f'app{i:02d}.html').write_text(_app_nav_html(scheme,i,platform,anti_patterns,overrides),encoding='utf-8')
    (destination/'current.html').write_text(_app_nav_html(schemes[0],0,platform,anti_patterns,overrides),encoding='utf-8')
    (destination/'tokens.css').write_text(_gallery_tokens(),encoding='utf-8')
    (destination/'screen.css').write_text((ROOT/'assets'/'tenfold-gallery.css').read_text(encoding='utf-8'),encoding='utf-8')
    (destination/'index.html').write_text(_gallery_index(manifest),encoding='utf-8')
    save(destination/'manifest.json', manifest)
    _mount_blog(destination, args, manifest)
    _update_goal_portal(destination.parent, args.goal, Path(manifest['blog_demo_dir']) if manifest.get('blog_demo_dir') else None)
    print(json.dumps({'gallery':str(destination),'mode':'app-nav','files':sum(p.is_file() for p in destination.rglob('*')),'manifest':manifest, **{k: manifest[k] for k in ('blog_demo_dir','blog_demo_url') if k in manifest}},ensure_ascii=False,indent=2)); return 0

def command_scaffold_gallery(args):
    if getattr(args, 'mode', 'screen') == 'app-nav':
        return command_scaffold_app_nav(args)
    anti_patterns = _json_or_csv(args.session_anti_patterns, kind="anti")
    overrides = _json_or_csv(args.style_overrides, kind="style")
    NAVIGATION.presentation(overrides)
    NAVIGATION.session_contract(anti_patterns, overrides)
    if getattr(args, 'direction', '') and args.direction not in {'VS-005', 'VS-006', 'VS-007', 'VS-008'}:
        raise ValueError('supported depth directions: VS-005..VS-008')
    destination = _gallery_paths(args.goal, args.round, getattr(args, 'category', ''))
    if destination.is_symlink() or destination.exists():
        raise ValueError(f"gallery round already exists or is unsafe: {destination}")
    folds = ["accordion", "segmented-lens", "swwallet"]
    archetypes = [args.direction] if getattr(args, 'direction', '') else ["VS-005", "VS-006", "VS-007", "VS-008"]
    focal = ["next-action", "timeline", "context", "recovery"]
    codebook = [(2, 0, 3), (3, 1, 2), (0, 2, 3), (1, 2, 2), (1, 1, 1), (0, 0, 1), (3, 2, 1), (1, 0, 0), (0, 1, 0), (2, 2, 0)]
    # Preserve the distance-two code over focal/fold/layout even when archetype is fixed.
    layouts = ['hero-top', 'hero-inline', 'hero-bottom', 'hero-center']
    whitespace = ['tight', 'balanced', 'open']
    geometry = ['wide', 'compact', 'rail', 'lifted']
    count = getattr(args, 'count', 4)
    codebook = codebook[:count]
    variants = [{"id": f"v{i:02d}", "p0": focal[p], "axis_y": folds[fold],
                 "layout": layouts[arch], "whitespace": whitespace[(p + fold) % 3],
                 "glass_geometry": geometry[(arch + p) % 4],
                 "archetype": archetypes[arch % len(archetypes)],
                 "content": getattr(args, 'screen_content', '') or f'{args.goal} key screen · {focal[p]}',
                 "selected": False, "starred": False, "notes": ""}
                for i, (p, fold, arch) in enumerate(codebook, 1)]
    is_html_explore = args.platform == 'html-explore'
    platform = 'web' if is_html_explore else ('desktop' if args.platform == 'macos' else ('mobile' if args.platform in {'ios', 'ipados'} else args.platform))
    if is_html_explore:
        SABER.enrich_html_explore_variants(variants)
    manifest = {"schema": "tenfold-gallery/v1", "mode": "screen", "count": count, "goal": args.goal, "round": args.round, "platform": platform, "frame_mode": ('macos' if platform == 'desktop' else platform), **({"funnel_layer": "layer1-html-explore", "requested_platform": "html-explore", "quota_formula": "2+1+1", "single_file_html": True, "threejs_ready": True} if is_html_explore else {}), "category": getattr(args,'category','') or f'r{args.round}', "category_title": getattr(args,'category_title','') or '', "frame": {"width": 390, "height": 844} if platform == "mobile" else {"width": 1280, "height": 800}, "session_anti_patterns": anti_patterns, "style_overrides": overrides, "direction": getattr(args, "direction", "") or "", "screen_content": getattr(args, "screen_content", "") or "", "variants": variants}
    for variant in variants:
        variant['summary'] = CHOOSER._summary_for(manifest, variant)
    prompts = PROMPTS.prepare(manifest, getattr(args, 'prompts_dir', None))
    _blog_manifest(args, manifest)
    destination.mkdir(parents=True, exist_ok=False)
    PROMPTS.write(destination, prompts)
    save(destination / "manifest.json", manifest)
    tokens_css = _gallery_tokens()
    (destination / "tokens.css").write_text(tokens_css, encoding="utf-8")
    css = (ROOT / "assets" / "tenfold-gallery.css").read_text(encoding="utf-8")
    (destination / "screen.css").write_text(css, encoding="utf-8")
    current_meta = {"p0": "current", "axis_y": "accordion", "archetype": (archetypes[0] if archetypes else "VS-005"), "content": getattr(args, 'screen_content', '') or f'{args.goal} key screen'}
    cur_html = _gallery_html(f"{args.goal} current", "current", platform, current_meta, anti_patterns, overrides)
    (destination / "current.html").write_text(SABER.render_single_file_html_explore(cur_html, tokens_css=tokens_css, screen_css=css, variant=current_meta) if is_html_explore else cur_html, encoding="utf-8")
    for variant in variants:
        var_html = _gallery_html(f"{args.goal} {variant['id']}", variant["id"], platform, variant, anti_patterns, overrides)
        (destination / f"{variant['id']}.html").write_text(SABER.render_single_file_html_explore(var_html, tokens_css=tokens_css, screen_css=css, variant=variant) if is_html_explore else var_html, encoding="utf-8")
    index = _gallery_index(manifest)
    (destination / "index.html").write_text(index, encoding="utf-8")
    _mount_blog(destination, args, manifest)
    save(destination / "manifest.json", manifest)
    _update_goal_portal(destination.parent, args.goal, Path(manifest['blog_demo_dir']) if manifest.get('blog_demo_dir') else None)
    payload = {"gallery": str(destination), "files": sum(p.is_file() for p in destination.rglob('*')), "manifest": manifest}
    payload.update({key: manifest[key] for key in ("blog_demo_dir", "blog_demo_url") if key in manifest})
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def command_query(args):
    catalog_path = Path(args.catalog)
    catalog = validate(load(catalog_path))
    ranked = []
    for item in all_items(catalog):
        if args.platform and args.platform not in item.get('platforms', []):
            continue
        if getattr(args, 'surface_mode', None) and args.surface_mode not in item.get('surface_modes', []):
            continue
        if args.dimension and args.dimension not in str(item.get('category', '')) and args.dimension not in searchable(item):
            continue
        score = similarity(args.query, searchable(item))
        if score >= 0.15:
            ranked.append({'source': 'catalog', 'id': item['id'], 'name': item['name'], 'score': score,
                           'kind': 'tool' if item['id'].startswith('T-') else 'pattern',
                           'platforms': item.get('platforms', []), 'dimension': item.get('category', '')})
    vault_dir = Path(args.vault_dir)
    vault_files = {'desktop': vault_dir / 'desktop-macos.json', 'mobile': vault_dir / 'mobile-ios.json', 'web': vault_dir / 'web.json'}
    platforms = [args.platform] if args.platform in VAULT_PLATFORMS else list(vault_files)
    for platform in platforms:
        vpath = vault_files[platform]
        if not vpath.is_file():
            continue
        for item in load(vpath).get('inspirations', []):
            if args.dimension and args.dimension not in {item.get('primary_dimension'), *item.get('secondary_dimensions', [])}:
                continue
            blob = ' '.join(str(item.get(key, '')) for key in ('id', 'name', 'source_prompt_zh', 'canonical_prompt', 'primary_dimension', 'sub_category'))
            score = similarity(args.query, blob)
            if score >= 0.15:
                ranked.append({'source': 'vault', 'id': item.get('id'), 'name': item.get('name', ''), 'score': score,
                               'kind': 'inspiration', 'platform': platform, 'dimension': item.get('primary_dimension')})
    ranked.sort(key=lambda item: (-item['score'], item['source'], item['id'] or ''))
    print(json.dumps({'ok': True, 'query': args.query, 'top': args.top, 'matches': ranked[:max(1, args.top)]}, ensure_ascii=False, indent=2))
    return 0


def command_vault_search(args):
    vault_dir = Path(args.vault_dir)
    taxonomy = load(Path(args.taxonomy))
    platforms = [args.platform] if args.platform else ["desktop", "mobile"]
    vault_files = {
        "desktop": vault_dir / "desktop-macos.json",
        "mobile": vault_dir / "mobile-ios.json",
        "web": vault_dir / "web.json",
    }
    seen = {}
    for plat in platforms:
        vpath = vault_files.get(plat)
        if not vpath or not vpath.is_file():
            continue
        vdata = load(vpath)
        for item in vdata.get("inspirations", []):
            if args.dimension and item.get("primary_dimension") != args.dimension and args.dimension not in item.get("secondary_dimensions", []):
                continue
            if getattr(args, "ref_role", None) and item.get("ref_role") not in {args.ref_role, "both"}:
                continue
            blob = " ".join(str(item.get(k, "")) for k in ("id", "name", "source_prompt_zh", "canonical_prompt", "primary_dimension", "sub_category", "ref_role", "ref_slot"))
            score = similarity(args.query, blob) if args.query else 1.0
            if score >= args.threshold:
                existing = seen.get(item["id"])
                if not existing or score > existing["score"]:
                    seen[item["id"]] = {
                        "id": item["id"],
                        "name": item["name"],
                        "platforms": item.get("platforms_v2", item.get("platforms", [plat])),
                        "primary_dimension": item.get("primary_dimension"),
                        "sub_category": item.get("sub_category"),
                        "score": score,
                        "desktop_macos_implementation": item.get("desktop_macos_implementation", ""),
                        "mobile_ios_implementation": item.get("mobile_ios_implementation", item.get("mobile_implementation", "")),
                        "native_guardrails": item.get("native_guardrails", item.get("token_guardrails", "")),
                        **({k: item[k] for k in ("ref_role", "ref_slot", "palette_roles", "measured_ratio") if k in item}),
                        **({"web_implementation": item.get("web_implementation", ""), "html_recipe_ref": item.get("html_recipe_ref", "")} if plat == "web" else {}),
                    }
    ranked = sorted(seen.values(), key=lambda x: (-x["score"], x["id"]))[: args.top]
    active_dims = {r["primary_dimension"] for r in ranked if r.get("primary_dimension")}
    if args.dimension:
        active_dims.add(args.dimension)
    hig_routes = []
    native_primitives = []
    for dim in taxonomy.get("dimensions", []):
        if dim["id"] in active_dims:
            for h in dim.get("hig_routes", []):
                if h not in hig_routes:
                    hig_routes.append(h)
            for p in dim.get("apple_native_primitives", []):
                if p not in native_primitives:
                    native_primitives.append(p)
    print(json.dumps({
        "schema": "design-vault-search/v2",
        "platforms_queried": platforms,
        "dimension_filter": args.dimension,
        **({"ref_role_filter": args.ref_role} if getattr(args, "ref_role", None) else {}),
        "progressive_disclosure": {
            "hig_files_to_load": hig_routes[:8],
            "apple_native_primitives": native_primitives[:10],
        },
        "matches": ranked,
    }, ensure_ascii=False, indent=2))
    return 0


def _read_ingest_source(args):
    if args.text is not None:
        text = args.text.strip()
    elif args.file is not None:
        text = Path(args.file).read_text(encoding="utf-8").strip()
    else:
        text = ocr_image(args.image).strip()
    if not text:
        raise ValueError("input prompt must not be empty")
    return text


def command_stats(args):
    catalog_path = Path(getattr(args, "catalog", DEFAULT_CATALOG))
    taxonomy_path = Path(getattr(args, "taxonomy", DEFAULT_TAXONOMY))
    vault_dir = Path(getattr(args, "vault_dir", DEFAULT_VAULT_DIR))
    eval_cases_path = Path(getattr(args, "eval_cases", DEFAULT_EVAL_CASES))
    payload = RAG.build_stats_payload(
        catalog=validate(load(catalog_path)) if catalog_path.is_file() else {"tools": [], "patterns": []},
        taxonomy=load(taxonomy_path) if taxonomy_path.is_file() else {"dimensions": []},
        eval_doc=load(eval_cases_path) if eval_cases_path.is_file() else {"active_cases": []},
        vault_dir=vault_dir,
        platform_filter=getattr(args, "platform", None),
        dim_prefixes=DIMENSION_PREFIXES,
        load_fn=load,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _resolve_cli_aliases(args, root_parser=None):
    surface_arg = getattr(args, "surface_arg", None)
    if surface_arg is not None:
        kind, norm = surface_arg
        if kind == "platform" and getattr(args, "platform", None) is None:
            args.platform = norm
        elif kind == "surface_mode" and getattr(args, "surface_mode", None) is None:
            args.surface_mode = norm
    if getattr(args, "command", None) == "vault-search" and not getattr(args, "query", ""):
        if getattr(args, "query_pos", None):
            args.query = args.query_pos
    if getattr(args, "command", None) == "search":
        if getattr(args, "rag_query", None) and not getattr(args, "query", None):
            args.query = args.rag_query
        if not getattr(args, "query", None):
            if getattr(args, "query_pos", None):
                args.query = args.query_pos
            elif root_parser is not None:
                root_parser.error("search requires --query/-q or a positional <query>")
            else:
                raise ValueError("search requires --query/-q or a positional <query>")
    return args


def command_rag_query(args, query_override=None):
    q = query_override if query_override is not None else getattr(args, "rag_query", None) or getattr(args, "query", None)
    top_k = getattr(args, "top_k", None) or getattr(args, "top", 5) or 5
    payload = RAG.run_design_vault_rag(
        q, vault_dir=Path(getattr(args, "vault_dir", DEFAULT_VAULT_DIR)), dim_prefixes=DIMENSION_PREFIXES,
        platform=getattr(args, "platform", None), dimension=getattr(args, "dimension", None),
        ref_role=getattr(args, "ref_role", None), top_k=top_k,
        use_jev=bool(getattr(args, "use_jev", False)), corpus_scope=getattr(args, "corpus_scope", "design-vault"),
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def command(args):
    _resolve_cli_aliases(args)
    if getattr(args, "stats", False) or args.command in {"stats", "inspect-vault"}:
        return command_stats(args)
    if args.command == "measure-palette" or (args.command is None and getattr(args, "measure_palette", None)):
        target = getattr(args, "target", None) or getattr(args, "measure_palette", None) or getattr(args, "image", None)
        print(json.dumps(SABER.run_measure_palette_target(target, image_loader=measure_image_palette), ensure_ascii=False, indent=2))
        return 0
    if args.command is None and getattr(args, "rag_query", None) is not None:
        return command_rag_query(args, args.rag_query)
    if args.command is None and args.query:
        return command_query(args)
    if args.command == "classify":
        return command_classify(args)
    if args.command == "vault-ingest":
        if not any((args.text, args.file, args.image, args.url, args.source_url)):
            raise ValueError("vault-ingest requires --text, --file, --image, or --url")
        if args.measure_palette is not None and not (args.image or args.measure_palette is not True):
            raise ValueError("--measure-palette requires --image or an explicit screenshot path")
        return command_vault_ingest(args)
    if args.command == "scaffold-gallery":
        return command_scaffold_gallery(args)
    if args.command == "cleanup-demo":
        return command_cleanup_demo(args)
    if args.command == "reset-preview-selection":
        return command_reset_preview_selection(args)
    if args.command == "check-preview-selection":
        return command_check_preview_selection(args)
    if args.command == "vault-search":
        return command_vault_search(args)
    catalog_path, markdown_path = catalog_paths(args)
    catalog = validate(load(catalog_path))
    if args.command == "ingest":
        return ingest(args, catalog, catalog_path, markdown_path)
    elif args.command == "search":
        if any((getattr(args, "json", False), getattr(args, "rag_query", None), getattr(args, "use_jev", False),
                getattr(args, "top_k", None) is not None, getattr(args, "corpus_scope", "design-vault") != "design-vault")):
            return command_rag_query(args, getattr(args, "rag_query", None) or args.query)
        print(json.dumps(matches(catalog, args.query, args.kind, args.platform,
                                 args.surface_mode, args.threshold), ensure_ascii=False, indent=2))
    elif args.command == "render":
        rendered = render(catalog)
        if args.check:
            if markdown_path.read_text(encoding="utf-8") != rendered:
                raise ValueError(f"{markdown_path} is out of sync; run render")
        else:
            markdown_path.write_text(rendered, encoding="utf-8")
    elif args.command in {"add-pattern", "add-tool"}:
        collection = "patterns" if args.command == "add-pattern" else "tools"
        item = vars(args).copy()
        item.pop("command", None)
        item.pop("catalog", None)
        item.pop("markdown", None)
        item.pop("force", None)
        for key in ("platforms", "surface_modes", "aliases"):
            if key in item:
                item[key] = csv_values(item[key])
        item.update({
            "web_implementation": item.pop("web_impl", ""),
            "mobile_implementation": item.pop("mobile_impl", ""),
            "token_guardrails": item.pop("guardrails", ""),
        })
        item["usage_count"], item["rating"], item["last_used_at"], item["usage_history"] = 0, "unrated", None, []
        found = duplicate(catalog, item, collection)
        if found and not args.force:
            print(f"duplicate: {found['id']} {found['name']}", file=sys.stderr)
            return 2
        catalog[collection].append(item)
        save(catalog_path, catalog)
        markdown_path.write_text(render(catalog), encoding="utf-8")
    elif args.command == "record-use":
        found = next((item for item in all_items(catalog) if item["id"] == args.id), None)
        if not found:
            raise ValueError(f"unknown catalog id: {args.id}")
        found["usage_count"] += 1
        found["last_used_at"] = dt.date.today().isoformat()
        if args.rating:
            found["rating"] = args.rating
        found["usage_history"].append({"timestamp": dt.datetime.now().isoformat(timespec="seconds"),
                                        "context": args.context, "rating": args.rating or found["rating"],
                                        "notes": args.notes or ""})
        save(catalog_path, catalog)
        markdown_path.write_text(render(catalog), encoding="utf-8")
    elif args.command == "recommend":
        result = []
        for item in all_items(catalog, args.kind):
            if item["rating"] == "disliked":
                continue
            if args.platform and args.platform not in item["platforms"]:
                continue
            if args.surface_mode and args.surface_mode not in item["surface_modes"]:
                continue
            if args.motion_tier and item["motion_tier"] != args.motion_tier:
                continue
            result.append(item)
        result.sort(key=lambda item: (0 if item["rating"] == "liked" else 1, -item["usage_count"], item["id"]))
        print(json.dumps({"recommendations": result}, ensure_ascii=False, indent=2))
    return 0


def pattern_id(value):
    if not re.fullmatch(r"(IP|MP)-[0-9]+", value):
        raise argparse.ArgumentTypeError("id must be IP-<number> or MP-<number>")
    return value


def normalize_platform(value):
    val = str(value).strip().lower()
    val = "desktop" if val == "macos" else ("mobile" if val in {"ios", "ipados"} else val)
    if val not in PLATFORMS:
        raise argparse.ArgumentTypeError(f"expected platform in {sorted(PLATFORMS)} (or macos/ios)")
    return val


def normalize_vault_platform(value):
    val = str(value).strip().lower()
    val = "desktop" if val == "macos" else ("mobile" if val in {"ios", "ipados"} else val)
    if val not in VAULT_PLATFORMS:
        raise argparse.ArgumentTypeError(f"expected vault platform in {sorted(VAULT_PLATFORMS)} (or macos/ios)")
    return val


def normalize_surface_mode(value):
    val = str(value).strip()
    if val.lower() in {"video", "remotion", "video/offline"}:
        return "Video/Offline"
    for mode in SURFACE_MODES:
        if mode.lower() == val.lower():
            return mode
    raise argparse.ArgumentTypeError(f"expected surface mode in {sorted(SURFACE_MODES)} (or video)")


def normalize_surface_or_platform(value):
    try:
        return ("surface_mode", normalize_surface_mode(value))
    except argparse.ArgumentTypeError:
        pass
    try:
        return ("platform", normalize_platform(value))
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError(
            f"expected surface mode in {sorted(SURFACE_MODES)} (or video) or platform in {sorted(PLATFORMS)} (or macos/ios)"
        )


def csv_choices(value, choices):
    raw_parts = csv_values(value)
    values = []
    for part in raw_parts:
        if choices == PLATFORMS and part.lower() == "macos":
            values.append("desktop")
        elif choices == PLATFORMS and part.lower() in {"ios", "ipados"}:
            values.append("mobile")
        elif choices == SURFACE_MODES and part.lower() in {"video", "remotion", "video/offline"}:
            values.append("Video/Offline")
        else:
            matched = next((c for c in choices if str(c).lower() == part.lower()), part)
            values.append(matched)
    if not values or not set(values) <= choices:
        raise argparse.ArgumentTypeError(f"expected comma-separated values from {', '.join(sorted(choices))}")
    return values


class _SelfDisclosingDesignParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"design_catalog.py error: {message}\n"
            "  Fix: run `python3 skills/design-studio/scripts/design_catalog.py --help` (use `--query <kw>`, `--stats`, or subcommands `search`, `vault-search`, `classify`, `vault-ingest`, `scaffold-gallery`, `recommend`, `render`, `stats`).\n"
            "  References: skills/design-studio/references/toolchain-20-matrix.md · skills/design-studio/references/remotion-video.md · skills/design-studio/references/eval-cases.json\n"
        )
        raise SystemExit(2)


def parser():
    common = _SelfDisclosingDesignParser(add_help=False)
    common.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    common.add_argument("--markdown", default=str(DEFAULT_MARKDOWN))
    root = _SelfDisclosingDesignParser()
    root.add_argument("--query", "-q", dest="query", default=None, help="Top-level query across catalog and vault")
    root.add_argument("--rag-query", dest="rag_query", default=None, help="Hybrid RAG query across design-vault cards")
    root.add_argument("--measure-palette", dest="measure_palette", default=None, help="Measure 60-30-10 roles and hue-independence from an image or hex spec")
    root.add_argument("--stats", action="store_true", help="Emit L3 soft JSON summary facts across catalog, vault, and 2+1+1 archetypes")
    root.add_argument("--top", "-k", dest="top", type=int, default=3)
    root.add_argument("--top-k", dest="top_k", type=int, default=None, help="Top-K Hybrid RAG inspirations (default: 5)")
    root.add_argument("--use-jev", dest="use_jev", action="store_true", help="Enable optional Jev System One reranking")
    root.add_argument("--corpus-scope", dest="corpus_scope", default="design-vault")
    root.add_argument("--json", action="store_true", help="Emit structured JSON output")
    root.add_argument("--platform", type=normalize_platform, default=None)
    root.add_argument("--dimension", choices=sorted(DIMENSIONS), default=None)
    root.add_argument("--ref-role", type=SABER.normalize_ref_role, default=None)
    root.add_argument("--surface-mode", dest="surface_mode", type=normalize_surface_mode, default=None)
    root.add_argument("--surface", dest="surface_arg", type=normalize_surface_or_platform, default=None)
    root.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    root.add_argument("--taxonomy", default=str(DEFAULT_TAXONOMY))
    root.add_argument("--vault-dir", default=str(DEFAULT_VAULT_DIR))
    root.add_argument("--eval-cases", default=str(DEFAULT_EVAL_CASES))
    sub = root.add_subparsers(dest="command", required=False, parser_class=_SelfDisclosingDesignParser)
    intake = sub.add_parser("ingest", parents=[common])
    source = intake.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", "--prompt", dest="text")
    source.add_argument("--file")
    source.add_argument("--image")
    intake.add_argument("--id", type=pattern_id)
    intake.add_argument("--category", choices=sorted(INGEST_PROFILES))
    intake.add_argument("--platforms", type=lambda value: csv_choices(value, PLATFORMS),
                        default="web,mobile,shared")
    intake.add_argument("--surface-modes", type=lambda value: csv_choices(value, SURFACE_MODES),
                        default="Operate,Read")
    intake.add_argument("--motion-tier", choices=["M1", "M2", "M3", "M4"])
    intake.add_argument("--force", action="store_true")
    intake.add_argument("--dry-run", action="store_true")
    intake.add_argument("--no-split", action="store_true")
    intake.add_argument("--jev-url", default="http://127.0.0.1:19823/v1/systemone")
    intake.add_argument("--no-jev", action="store_true")
    intake.add_argument("--compact", action="store_true")
    search = sub.add_parser("search", parents=[common])
    search.add_argument("query_pos", nargs="?", default=None, help="Optional positional query")
    search.add_argument("--query", "-q", dest="query", default=None)
    search.add_argument("--rag-query", dest="rag_query", default=None)
    search.add_argument("--kind", choices=["all", "tool", "pattern"], default="all")
    search.add_argument("--platform", type=normalize_platform)
    search.add_argument("--dimension", choices=sorted(DIMENSIONS), default=None)
    search.add_argument("--ref-role", type=SABER.normalize_ref_role, default=None)
    search.add_argument("--surface-mode", dest="surface_mode", type=normalize_surface_mode)
    search.add_argument("--surface", dest="surface_arg", type=normalize_surface_or_platform, default=None)
    search.add_argument("--threshold", type=float, default=0.25)
    search.add_argument("--top-k", dest="top_k", type=int, default=None)
    search.add_argument("--use-jev", dest="use_jev", action="store_true")
    search.add_argument("--vault-dir", default=str(DEFAULT_VAULT_DIR))
    search.add_argument("--corpus-scope", dest="corpus_scope", default="design-vault")
    search.add_argument("--json", action="store_true")
    render_parser = sub.add_parser("render", parents=[common])
    render_parser.add_argument("--check", action="store_true")
    for name in ("add-pattern", "add-tool"):
        add = sub.add_parser(name, parents=[common])
        add.add_argument("--id", required=True)
        add.add_argument("--name", required=True)
        add.add_argument("--category", required=True, choices=sorted(CATEGORIES))
        add.add_argument("--platforms", required=True)
        add.add_argument("--surface-modes", required=True)
        add.add_argument("--motion-tier", required=True, choices=["M1", "M2", "M3", "M4"])
        add.add_argument("--aliases", default="")
        add.add_argument("--force", action="store_true")
        if name == "add-pattern":
            for flag in ("source-prompt-zh", "canonical-prompt", "state-machine", "web-impl", "mobile-impl", "guardrails"):
                add.add_argument("--" + flag, required=True)
        else:
            add.add_argument("--automation-mode", required=True,
                             choices=["direct-code", "mcp-cli", "dev-only", "human-gui-only"])
            add.add_argument("--token-integration", required=True)
    use = sub.add_parser("record-use", parents=[common])
    use.add_argument("--id", required=True)
    use.add_argument("--context", required=True)
    use.add_argument("--rating", choices=["liked", "neutral", "disliked"])
    use.add_argument("--notes")
    rec = sub.add_parser("recommend", parents=[common])
    rec.add_argument("--platform", type=normalize_platform)
    rec.add_argument("--surface-mode", dest="surface_mode", type=normalize_surface_mode)
    rec.add_argument("--surface", dest="surface_arg", type=normalize_surface_or_platform, default=None)
    rec.add_argument("--motion-tier", choices=["M1", "M2", "M3", "M4"])
    rec.add_argument("--kind", choices=["all", "tool", "pattern"], default="all")

    v2_common = _SelfDisclosingDesignParser(add_help=False)
    v2_common.add_argument("--taxonomy", default=str(DEFAULT_TAXONOMY))
    v2_common.add_argument("--vault-dir", default=str(DEFAULT_VAULT_DIR))
    v2_common.add_argument("--jev-url", default="http://127.0.0.1:19823/v1/systemone")
    v2_common.add_argument("--no-jev", action="store_true")
    v2_common.add_argument("--mock-jev-json")
    v2_common.add_argument("--mock-llm-json")
    v2_common.add_argument("--llm-fallback", action="store_true")
    v2_common.add_argument("--no-llm-fallback", action="store_true")

    cls_parser = sub.add_parser("classify", parents=[v2_common])
    cls_source = cls_parser.add_mutually_exclusive_group(required=True)
    cls_source.add_argument("--text", "--prompt", dest="text")
    cls_source.add_argument("--file")
    cls_source.add_argument("--image")
    cls_parser.add_argument("--platform", "--surface", dest="platform", type=normalize_vault_platform, default=None)
    cls_parser.add_argument("--no-split", action="store_true")
    cls_parser.add_argument("--learn", action="store_true")

    vingest = sub.add_parser("vault-ingest", parents=[v2_common])
    vingest.add_argument("--text", "--prompt", dest="text")
    vingest.add_argument("--file")
    vingest.add_argument("--image")
    vingest.add_argument("--url", action="append", default=[])
    vingest.add_argument("--source-url", action="append", default=[])
    vingest.add_argument("--measure-palette", nargs="?", const=True, default=None,
                         help="Measure screenshot hex palette via BAMA measure.swift or PNG fallback")
    vingest.add_argument("--archetype-ref", default=None,
                         help="Optional style archetype or cross-domain remix reference (e.g. VS-005)")
    vingest.add_argument("--ref-role", type=SABER.normalize_ref_role, default=None,
                         help="Cross-domain reference role: composition (Ref A) | surface_color (Ref B) | both")
    vingest.add_argument("--html-recipe-ref", default=None)
    vingest.add_argument("--no-split", action="store_true")
    vingest.add_argument("--dry-run", action="store_true")

    gallery = sub.add_parser("scaffold-gallery")
    gallery.add_argument("--goal", "--goal-id", dest="goal", required=True)
    gallery.add_argument("--round", "-r", dest="round", type=int, default=1)
    gallery.add_argument("--platform", "--surface", dest="platform",
                         choices=["desktop", "macos", "mobile", "ios", "ipados", "web", "html-explore"], required=True)
    gallery.add_argument("--category", default="")
    gallery.add_argument("--category-title", default="")
    gallery.add_argument("--prompts-dir", help="Directory of exact Designer-authored <variant>-prompt.md files; validated before writes")
    gallery.add_argument("--mode", choices=["screen", "app-nav"], default="screen", help="screen: four high-craft variants by default; app-nav: four bespoke graph-driven full-app schemes tailored to the target App")
    gallery.add_argument("--count", type=int, choices=[4, 10], default=4, help="screen candidate count (default: 4; explicit 10 remains supported)")
    gallery.add_argument("--app-flows-json", help="Path or JSON object defining exactly four bespoke app navigation graphs")
    gallery.add_argument("--app-screens", default="", help="Domain inventory; requires --app-flows-json, never guessed architectures")
    gallery.add_argument("--app-context", default="", help="Domain context; requires four complete --app-flows-json architectures")
    gallery.add_argument("--session-anti-patterns", default="[]")
    gallery.add_argument("--style-overrides", default="{}")
    gallery.add_argument("--direction", default="", help="Known VS-* archetype for depth exploration")
    gallery.add_argument("--screen-content", default="", help="Domain content consumed by every screen variant")
    gallery.add_argument("--blog-repo", default=None)
    gallery.add_argument("--no-blog-mount", action="store_true")
    gallery.add_argument("--push-blog", action="store_true")

    cleanup = sub.add_parser("cleanup-demo")
    cleanup.add_argument("--goal", "--goal-id", dest="goal", required=True)
    cleanup.add_argument("--handoff-root", "--handoff-dir", dest="handoff_root", default=str(Path.home() / "Development" / "handoff"))
    cleanup.add_argument("--blog-repo", default=None)
    cleanup.add_argument("--push-blog", action="store_true")
    cleanup.add_argument("--dry-run", action="store_true")

    reset_sel = sub.add_parser("reset-preview-selection", help="Archive receipts/preview-selection.json to preview-selection-r<N>.json and reset selection/stars/notes.")
    reset_sel.add_argument("--receipts-dir", required=True, help="Path to handoff/<goal>/receipts directory")
    reset_sel.add_argument("--round", "-r", dest="round", type=int, default=None, help="Round number N for preview-selection-r<N>.json (inferred if omitted)")
    reset_sel.add_argument("--force", action="store_true", help="Overwrite existing preview-selection-r<N>.json archive if present")
    reset_sel.add_argument("--dry-run", action="store_true")

    check_sel = sub.add_parser("check-preview-selection", help="Verify preview-selection.json has clean reset state (empty selectedVariantID, starredVariantIDs, notesByVariant).")
    check_sel.add_argument("--file", required=True, help="Path to preview-selection.json")
    check_sel.add_argument("--require-archive", action="store_true", help="Require at least one sibling preview-selection-r<N>.json archive")

    vsearch = sub.add_parser("vault-search", parents=[v2_common])
    vsearch.add_argument("query_pos", nargs="?", default=None, help="Optional positional query")
    vsearch.add_argument("--query", "-q", dest="query", default="")
    vsearch.add_argument("--platform", "--surface", dest="platform", type=normalize_vault_platform)
    vsearch.add_argument("--dimension", choices=sorted(DIMENSIONS))
    vsearch.add_argument("--ref-role", type=SABER.normalize_ref_role, default=None)
    vsearch.add_argument("--threshold", type=float, default=0.15)
    vsearch.add_argument("--top", "-k", dest="top", type=int, default=5)

    for stats_cmd in ("stats", "inspect-vault"):
        sp = sub.add_parser(stats_cmd, help="L3 soft fact collector across catalog, vault, taxonomy, and 2+1+1 spectrum")
        sp.add_argument("--taxonomy", default=str(DEFAULT_TAXONOMY))
        sp.add_argument("--vault-dir", default=str(DEFAULT_VAULT_DIR))
        sp.add_argument("--catalog", default=str(DEFAULT_CATALOG))
        sp.add_argument("--eval-cases", default=str(DEFAULT_EVAL_CASES))
        sp.add_argument("--platform", "--surface", dest="platform", type=normalize_vault_platform, default=None)
        sp.add_argument("--json", action="store_true")
    mp = sub.add_parser("measure-palette", help="Measure 60-30-10 roles and hue-independence from an image or hex spec")
    mp.add_argument("target", nargs="?", default=None)
    mp.add_argument("--image", "--spec", dest="measure_palette", default=None)
    mp.add_argument("--json", action="store_true")
    return root


def main(argv=None) -> int:
    root_parser = parser()
    args = root_parser.parse_args(sys.argv[1:] if argv is None else argv)
    _resolve_cli_aliases(args, root_parser)
    if args.command is None and not any((args.query, getattr(args, "rag_query", None), getattr(args, "stats", False), getattr(args, "measure_palette", None))):
        root_parser.error(
            "the following arguments are required: --query/-q, --rag-query, --measure-palette, --stats, or command "
            "(search, vault-search, classify, vault-ingest, measure-palette, scaffold-gallery, recommend, render, stats)"
        )
    try:
        return command(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(
            f"error: {error}\n"
            "  Reference: skills/design-studio/references/toolchain-20-matrix.md · skills/design-studio/references/remotion-video.md · skills/design-studio/references/eval-cases.json",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
