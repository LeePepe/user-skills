"""Headless Instruments orchestration and deterministic xctrace export parsing."""
from __future__ import annotations

import copy
import json
import math
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

SUPPORTED_INSTRUMENTS_TEMPLATES = ("Animation Hitches", "SwiftUI", "Time Profiler", "Allocations")
_TABLES = {"hitches", "animation-hitches", "hitches-frame-lifetimes", "frame-lifetimes", "displayed-surfaces-interval", "potential-hangs", "hang-risks", "hangs", "time-profile", "swiftui-updates", "swiftui-view-body-updates", "swiftuifilteredupdates", "swiftui-update-groups", "ossignpostintervals", "os-signpost"}
_UNIT_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(ns|us|µs|μs|ms|s)\b", re.I)


def _templates(raw: str) -> list[str]:
    values = [part.strip() for part in str(raw or "Animation Hitches").split(",") if part.strip()]
    lookup = {name.casefold(): name for name in SUPPORTED_INSTRUMENTS_TEMPLATES}
    unknown = [value for value in values if value.casefold() not in lookup]
    if unknown:
        raise ValueError(f"unsupported Instruments template(s): {', '.join(unknown)}; supported: {', '.join(SUPPORTED_INSTRUMENTS_TEMPLATES)}")
    return [lookup[value.casefold()] for value in values] or [SUPPORTED_INSTRUMENTS_TEMPLATES[0]]


def _unit_ms(value: Any, *, fmt: str | None = None, unit: str | None = None, engineering: bool = True) -> float | None:
    unit = unit or ""
    if isinstance(value, Mapping):
        fmt = str(value.get("fmt") or value.get("format") or fmt or "")
        unit = str(value.get("unit") or unit or "")
        value = value.get("value", value.get("text", value.get("durationMs", value.get("weightMs", value.get("ms")))))
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if unit.casefold() in {"ns"} or (engineering and not unit and abs(number) >= 100_000):
            return number / 1_000_000.0
        if unit.casefold() in {"s", "sec", "seconds"}:
            return number * 1000.0
        if unit.casefold() in {"us", "µs", "μs"}:
            return number / 1000.0
        return number
    text = str(value).strip()
    if not text:
        return None
    source = str(fmt or text).strip()
    match = _UNIT_RE.search(source)
    if match:
        number, raw_unit = float(match.group(1)), match.group(2).casefold()
        return number * (1000.0 if raw_unit == "s" else 0.001 if raw_unit in {"us", "µs", "μs"} else 0.000001 if raw_unit == "ns" else 1.0)
    if re.fullmatch(r"\d+(?:\.\d+)?", source):
        number = float(source)
        if unit.casefold() == "ns" or (engineering and not unit and number >= 100_000):
            return number / 1_000_000.0
        return number
    clock = re.fullmatch(r"(?:(\d+):)?(\d{1,2})\.(\d{3})(?:\.(\d{3}))?", source)
    if clock:
        minutes = float(clock.group(1) or 0)
        seconds = float(clock.group(2))
        millis = float(clock.group(3))
        micros = float(clock.group(4) or 0) / 1000.0
        return (minutes * 60 + seconds) * 1000 + millis + micros
    return None


def _element_value(element: ET.Element, ids: Mapping[str, ET.Element], seen: set[str] | None = None) -> tuple[Any, str | None, str | None]:
    seen = seen or set()
    ref = element.attrib.get("ref")
    if ref and ref not in seen and ref in ids:
        return _element_value(ids[ref], ids, seen | {ref})
    text = "".join(element.itertext()).strip()
    return text, element.attrib.get("fmt"), element.attrib.get("unit")


def _flat_element(element: ET.Element, ids: Mapping[str, ET.Element]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for child in list(element):
        key = child.tag.rsplit("}", 1)[-1].replace("_", "-").casefold()
        value, fmt, unit = _element_value(child, ids)
        if fmt:
            row[f"{key}__fmt"] = fmt
        if unit:
            row[f"{key}__unit"] = unit
        row[key] = value
        for attr, attr_value in child.attrib.items():
            if attr not in {"id", "ref", "fmt", "unit"}:
                row[f"{key}__{attr.casefold()}"] = attr_value
                if attr.casefold() in {"name", "key", "column"}:
                    row[str(attr_value).casefold()] = value
        if list(child):
            nested = _flat_element(child, ids)
            for nested_key, nested_value in nested.items():
                row.setdefault(f"{key}.{nested_key}", nested_value)
                if nested_key in {"name", "fmt", "text", "value"}:
                    row.setdefault(key, nested_value)
    for attr, value in element.attrib.items():
        if attr not in {"id", "ref"}:
            row.setdefault(attr.casefold(), value)
    return row


def _xml_tables(raw: str | bytes) -> tuple[dict[str, list[dict[str, Any]]], float | None, int | None]:
    root = ET.fromstring(raw)
    ids = {node.attrib["id"]: node for node in root.iter() if node.attrib.get("id")}
    tables: dict[str, list[dict[str, Any]]] = {}
    fps: int | None = None
    window: float | None = None
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1].casefold()
        if tag in {"refresh-rate", "fps", "target-fps"}:
            m_fps = re.search(r"(\d+(?:\.\d+)?)", node.attrib.get("fmt") or "".join(node.itertext()))
            if m_fps:
                fps = int(float(m_fps.group(1)))
        if tag not in {"table", "schema", "node"}:
            continue
        name = node.attrib.get("schema", node.attrib.get("name", "")).casefold()
        if not name and tag == "node":
            child_schema = next((c for c in list(node) if c.tag.rsplit("}", 1)[-1].casefold() == "schema"), None)
            name = (child_schema.attrib.get("name") or child_schema.attrib.get("schema") or "").casefold() if child_schema is not None else ""
        if not name:
            continue
        rows = [child for child in list(node) if child.tag.rsplit("}", 1)[-1].casefold() == "row"]
        if not rows and tag != "node":
            rows = [child for child in node.iter() if child.tag.rsplit("}", 1)[-1].casefold() == "row"]
        if rows or tag in {"table", "schema"}:
            tables.setdefault(name, []).extend(_flat_element(row, ids) for row in rows)
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1].casefold() == "summary":
            for child in node.iter():
                if child.tag.rsplit("}", 1)[-1].casefold() == "duration":
                    value, fmt, unit = _element_value(child, ids)
                    parsed = _unit_ms(value, fmt=fmt, unit=unit, engineering=True)
                    if parsed is not None:
                        window = parsed / 1000.0
    return tables, window, fps


def _name(value: Any) -> str:
    if isinstance(value, Mapping):
        return " ".join(str(value.get(key, "")) for key in ("name", "fmt", "text", "value"))
    return str(value or "")


def _field(row: Mapping[str, Any], names: Sequence[str]) -> Any:
    lowered = {str(key).casefold(): value for key, value in row.items()}
    for name in names:
        if name.casefold() in lowered:
            return lowered[name.casefold()]
    for key, value in lowered.items():
        if any(name.casefold() in key for name in names):
            return value
    return None


def _row_ms(row: Mapping[str, Any], names: Sequence[str] = ("duration", "weight", "frame-time", "hitch-duration", "latency")) -> float | None:
    value = _field(row, names)
    if value is None:
        return None
    fmt = _field(row, [f"{name}__fmt" for name in names])
    unit = _field(row, [f"{name}__unit" for name in names])
    return _unit_ms(value, fmt=str(fmt) if fmt else None, unit=str(unit) if unit else None)


def _is_main(row: Mapping[str, Any]) -> bool:
    text = " ".join(str(value) for key, value in row.items() if any(token in str(key).casefold() for token in ("thread", "process", "queue", "state"))).casefold()
    return not text or "main thread" in text or "(main thread)" in text or re.search(r"\bmain\b", text) is not None


def _normalise_tables(payload: Any) -> tuple[dict[str, list[dict[str, Any]]], float | None, int | None, dict[str, Any]]:
    if isinstance(payload, Mapping):
        if "tables" in payload and isinstance(payload["tables"], Mapping):
            tables = {str(key).casefold(): [dict(row) for row in value] for key, value in payload["tables"].items() if isinstance(value, Sequence) and not isinstance(value, (str, bytes))}
        else:
            tables = {}
        summary = payload.get("summary") if isinstance(payload.get("summary"), Mapping) else {}
        duration_value = payload.get("duration", summary.get("duration", payload.get("durationSec", summary.get("durationSec"))))
        duration = _unit_ms(duration_value, engineering=False)
        if duration is not None and payload.get("durationSec") is None and summary.get("durationSec") is None:
            duration = float(duration_value) if isinstance(duration_value, (int, float)) else duration / 1000.0
        fps = payload.get("targetFps", summary.get("targetFps"))
        try:
            fps = int(fps) if fps is not None else None
        except (TypeError, ValueError):
            fps = None
        return tables, duration, fps, dict(payload)
    return {}, None, None, {}


def parse_xctrace_export(raw_or_payload: str | bytes | Path | Mapping[str, Any] | Sequence[str], *, action_count: int = 0, duration_sec: float | None = None, target_fps: int | None = None) -> dict[str, Any]:
    """Parse exported Instruments XML/JSON without depending on an installed Instruments GUI."""
    payload_meta: dict[str, Any] = {}
    if isinstance(raw_or_payload, Path) or (isinstance(raw_or_payload, str) and not raw_or_payload.lstrip().startswith(("<", "{", "[")) and Path(raw_or_payload).is_file()):
        path = Path(raw_or_payload)
        raw_or_payload = path.read_bytes()
    if isinstance(raw_or_payload, Mapping):
        tables, toc_duration, toc_fps, payload_meta = _normalise_tables(raw_or_payload)
    elif isinstance(raw_or_payload, Sequence) and not isinstance(raw_or_payload, (str, bytes, bytearray)):
        tables, toc_duration, toc_fps, payload_meta = {}, None, None, {}
        for item in raw_or_payload:
            if isinstance(item, Mapping):
                part_tables, part_dur, part_fps, part_meta = _normalise_tables(item)
                payload_meta.update(part_meta)
            else:
                item_text = item.decode() if isinstance(item, bytes) else str(item)
                if item_text.lstrip().startswith(("{", "[")):
                    part_tables, part_dur, part_fps, part_meta = _normalise_tables(json.loads(item_text))
                    payload_meta.update(part_meta)
                else:
                    part_tables, part_dur, part_fps = _xml_tables(item_text)
            for key, value in part_tables.items():
                tables.setdefault(key, []).extend(value)
            toc_duration = toc_duration if toc_duration is not None else part_dur
            toc_fps = toc_fps if toc_fps is not None else part_fps
    else:
        text = raw_or_payload.decode() if isinstance(raw_or_payload, bytes) else str(raw_or_payload)
        if text.lstrip().startswith("{") or text.lstrip().startswith("["):
            decoded = json.loads(text)
            return parse_xctrace_export(decoded, action_count=action_count, duration_sec=duration_sec, target_fps=target_fps)
        tables, toc_duration, toc_fps = _xml_tables(text)
    summary: dict[str, Any] = {}
    window_sec = duration_sec or toc_duration
    if not window_sec:
        timestamps = []
        for rows in tables.values():
            for row in rows:
                value = _row_ms(row, ("start-time", "sample-time", "event-time", "timestamp"))
                if value is not None:
                    timestamps.append(value)
        if len(timestamps) > 1:
            window_sec = max((max(timestamps) - min(timestamps)) / 1000.0, 0.001)
    window_sec = float(window_sec or 1.0)
    fps = target_fps or toc_fps
    hitch_tables = [name for name in ("hitches", "animation-hitches") if name in tables]
    hitch_rows = [row for name in hitch_tables for row in tables[name]]
    hitch_durations = [value for row in hitch_rows if (value := _row_ms(row)) is not None]
    frame_rows = [row for name in ("hitches-frame-lifetimes", "frame-lifetimes", "displayed-surfaces-interval") for row in tables.get(name, [])]
    frame_ms = [value for row in frame_rows if (value := _row_ms(row, ("duration", "frame-time", "lifetime", "interval"))) is not None]
    effective_fps = int(fps or 60)
    budget = 8.33 if effective_fps == 120 else 16.67
    metrics: dict[str, Any] = {}
    if hitch_tables:
        metrics["hitchCount"] = len(hitch_rows)
        metrics["hitchRateMsPerSec"] = round(sum(hitch_durations) / window_sec, 4) if hitch_rows else 0.0
    if frame_rows:
        ordered = sorted(frame_ms)
        rank = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
        metrics["p95FrameTimeMs"] = round(ordered[rank], 2) if ordered else 0.0
        late = 0
        for row, value in zip(frame_rows, frame_ms):
            flag = " ".join(str(item) for key, item in row.items() if any(word in str(key).casefold() for word in ("color", "severity", "status"))).casefold()
            late += int(value > budget or any(word in flag for word in ("drop", "late", "red", "yellow")))
        metrics["droppedFramePct"] = round(100.0 * late / len(frame_ms), 2) if frame_ms else 0.0
    hang_rows = [row for name in ("potential-hangs", "hang-risks", "hangs") for row in tables.get(name, []) if _is_main(row)]
    hang_values = [value for row in hang_rows if (value := _row_ms(row, ("duration", "hang-duration", "interval"))) is not None]
    profile_rows = [row for row in tables.get("time-profile", []) if _is_main(row)]
    profile_values = [value for row in profile_rows if (value := _row_ms(row, ("weight", "duration", "sample-time"))) is not None]
    cpu_total = round(sum(profile_values), 2) if profile_values else 0.0
    burst = 0.0
    current = 0.0
    previous_start: float | None = None
    for row, weight in sorted(((row, _row_ms(row, ("weight", "duration", "sample-time"))) for row in profile_rows), key=lambda item: _row_ms(item[0], ("start-time", "sample-time", "event-time")) or 0):
        if weight is None:
            continue
        start = _row_ms(row, ("start-time", "sample-time", "event-time"))
        if previous_start is None or start is None or start - previous_start <= 20.0:
            current += weight
        else:
            burst = max(burst, current)
            current = weight
        previous_start = start if start is not None else previous_start
    burst = max(burst, current) if previous_start is not None else (max(profile_values) if any(value > 100.0 for value in profile_values) else 0.0)
    signpost_rows = [row for name in ("ossignpostintervals", "os-signpost") for row in tables.get(name, [])]
    stall_values = [_row_ms(row) for row in signpost_rows if any(token in " ".join(map(str, row.values())).casefold() for token in ("qa.signpost", "qa.action", "stall", "hang"))]
    main_block = max([*hang_values, burst if burst > 100.0 else 0.0, *(value for value in stall_values if value is not None)], default=0.0)
    if hang_rows or profile_rows or signpost_rows:
        metrics["mainThreadBlockedMs"] = round(main_block, 2)
        summary["mainThreadCpuMs"] = cpu_total
    update_rows = [row for name in ("swiftui-updates", "swiftui-view-body-updates", "swiftuifilteredupdates") for row in tables.get(name, [])]
    total_updates = 0
    for row in update_rows:
        description = " ".join(str(value) for key, value in row.items() if any(token in str(key).casefold() for token in ("type", "description", "category", "name"))).casefold()
        if not description or any(token in description for token in ("viewbody", "view.body", "body")):
            count = _field(row, ("count", "evaluations", "evaluation-count"))
            try:
                total_updates += int(float(count)) if count is not None else 1
            except (TypeError, ValueError):
                total_updates += 1
    action_rows = [row for row in signpost_rows if any(token in " ".join(map(str, row.values())).casefold() for token in ("qa.action", "qa.signpost", "pointsofinterest"))]
    effective_actions = max(1, int(action_count or len(action_rows) or 1))
    if update_rows:
        metrics["viewBodyEvaluationsPerAction"] = round(total_updates / effective_actions, 2)
        summary.update({"totalViewBodyEvaluations": total_updates, "actionCount": effective_actions})
    if fps is not None:
        metrics["targetFps"] = int(fps)
    summary.update({"durationSec": window_sec, "targetFps": effective_fps})
    for key in ("hitchCount", "hitchRateMsPerSec", "p95FrameTimeMs", "droppedFramePct", "mainThreadBlockedMs", "viewBodyEvaluationsPerAction"):
        if key in payload_meta and isinstance(payload_meta[key], (int, float)):
            metrics[key] = payload_meta[key]
    return {**metrics, "ok": True, "extracted_metrics": dict(metrics), "summary": summary, "_tables": tables}


def _export_trace(trace_path: Path) -> list[str]:
    toc = subprocess.run(["xcrun", "xctrace", "export", "--input", str(trace_path), "--toc"], capture_output=True, text=True, check=False)
    payloads = [toc.stdout]
    schemas = set(re.findall(r'(?:schema|name)=["\']([^"\']+)', toc.stdout))
    schemas.update(_TABLES)
    for schema in sorted(schemas):
        proc = subprocess.run(["xcrun", "xctrace", "export", "--input", str(trace_path), "--xpath", f'/trace-toc/run[@number="1"]/data/table[@schema="{schema}"]'], capture_output=True, text=True, check=False)
        if proc.returncode == 0 and proc.stdout:
            payloads.append(proc.stdout)
    return payloads


def run_instruments_xctrace(app_name: str, *, template: str = "Animation Hitches", duration_sec: float = 5.0, sim_udid: str | None = None, attach: str | int | None = None, launch_cmd: Sequence[str] | None = None, xctrace_input: str | Path | None = None, output_path: str | Path | None = None, action_callback: Callable[[], None] | None = None, dry_run: bool = False, action_count: int = 0, target_fps: int | None = None) -> dict[str, Any]:
    try:
        templates = _templates(template)
    except ValueError as exc:
        return {"invoked": True, "ok": False, "mode": "validation", "template": str(template), "error": str(exc), "extracted_metrics": {}}
    if duration_sec <= 0:
        return {"invoked": True, "ok": False, "mode": "validation", "template": templates[0], "error": "instruments duration must be > 0", "extracted_metrics": {}}
    input_value = str(xctrace_input) if xctrace_input is not None else None
    if input_value:
        input_path = Path(input_value).expanduser() if input_value.lstrip().startswith(("<", "{", "[")) is False else None
        if input_path is not None and not input_path.exists():
            return {"invoked": True, "ok": False, "mode": "offline_input", "template": templates[0], "trace_path": input_value, "error": f"xctrace input not found: {input_value}", "extracted_metrics": {}}
        try:
            if input_path is not None and input_path.is_dir():
                payloads = _export_trace(input_path)
                parsed = parse_xctrace_export(payloads, action_count=action_count, duration_sec=None, target_fps=target_fps)
            elif input_path is not None and input_path.is_file():
                parsed = parse_xctrace_export(input_path, action_count=action_count, duration_sec=None, target_fps=target_fps)
            else:
                parsed = parse_xctrace_export(input_value, action_count=action_count, duration_sec=None, target_fps=target_fps)
            return {"invoked": True, "ok": bool(parsed.get("ok", True)), "mode": "offline_input", "template": templates[0], "templates": templates, "trace_path": input_value, "extracted_metrics": parsed.get("extracted_metrics", {}), "summary": parsed.get("summary", {})}
        except (OSError, ET.ParseError, json.JSONDecodeError, ValueError) as exc:
            return {"invoked": True, "ok": False, "mode": "offline_input", "template": templates[0], "trace_path": input_value, "error": str(exc), "extracted_metrics": {}}
    trace_path = Path(output_path).expanduser() if output_path else Path(tempfile.gettempdir()) / f"{re.sub(r'[^A-Za-z0-9_-]+', '-', app_name)}-xctrace.trace"
    device = sim_udid
    if sim_udid == "booted":
        try:
            proc = subprocess.run(["xcrun", "simctl", "list", "devices", "booted", "-j"], capture_output=True, text=True, check=False, timeout=8)
            data = json.loads(proc.stdout or "{}")
            device = next((udid for runtimes in data.get("devices", {}).values() for udid, item in runtimes.items() if item.get("state") == "Booted"), "booted")
        except (OSError, subprocess.SubprocessError, ValueError, StopIteration):
            device = "booted"
    cmd = ["xcrun", "xctrace", "record", "--template", templates[0]]
    if device and device != "host":
        cmd += ["--device", device]
    if launch_cmd:
        cmd += ["--launch", "--", *map(str, launch_cmd)]
    else:
        cmd += ["--attach", str(attach or app_name)]
    cmd += ["--time-limit", f"{duration_sec:g}s", "--no-prompt", "--output", str(trace_path)]
    if dry_run:
        return {"invoked": False, "dry_run": True, "ok": True, "mode": "dry_run", "template": templates[0], "templates": templates, "duration_sec": duration_sec, "trace_path": str(trace_path), "record_cmd": cmd, "extracted_metrics": {}}
    try:
        if action_callback:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.35)
            action_callback()
            proc.wait(timeout=duration_sec + 25.0)
            if proc.returncode:
                stderr = proc.stderr.read() if proc.stderr else ""
                return {"invoked": True, "ok": False, "mode": "live", "template": templates[0], "trace_path": str(trace_path), "record_cmd": cmd, "error": stderr.strip() or f"xctrace record exited {proc.returncode}", "extracted_metrics": {}}
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=duration_sec + 25.0)
            if proc.returncode:
                return {"invoked": True, "ok": False, "mode": "live", "template": templates[0], "trace_path": str(trace_path), "record_cmd": cmd, "error": proc.stderr.strip()[:500], "extracted_metrics": {}}
        parsed = parse_xctrace_export(_export_trace(trace_path), action_count=action_count, duration_sec=duration_sec, target_fps=target_fps)
        return {"invoked": True, "ok": True, "mode": "live", "template": templates[0], "templates": templates, "trace_path": str(trace_path), "record_cmd": cmd, "extracted_metrics": parsed.get("extracted_metrics", {}), "summary": parsed.get("summary", {})}
    except (OSError, subprocess.SubprocessError, ET.ParseError, ValueError) as exc:
        return {"invoked": True, "ok": False, "mode": "live", "template": templates[0], "trace_path": str(trace_path), "record_cmd": cmd, "error": str(exc), "extracted_metrics": {}}


def merge_xctrace_perf(state: Mapping[str, Any], extracted: Mapping[str, Any], *, template: str = "Animation Hitches", trace_path: str | None = None) -> dict[str, Any]:
    audited = copy.deepcopy(dict(state))
    metrics = audited.get("perfMetrics")
    if not isinstance(metrics, dict):
        metrics = audited["perfMetrics"] = {}
    source = extracted.get("extracted_metrics") if isinstance(extracted.get("extracted_metrics"), Mapping) else extracted
    for key in ("hitchCount", "hitchRateMsPerSec", "p95FrameTimeMs", "droppedFramePct", "mainThreadBlockedMs", "viewBodyEvaluationsPerAction"):
        value = source.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            existing = metrics.get(key)
            metrics[key] = max(existing, value) if isinstance(existing, (int, float)) and not isinstance(existing, bool) else value
    if "targetFps" in source and "targetFps" not in metrics:
        metrics["targetFps"] = source["targetFps"]
    raw_summary = extracted.get("summary") if isinstance(extracted.get("summary"), Mapping) else {k: v for k, v in extracted.items() if k != "_tables"}
    metrics.update({"source": "xctrace", "template": template, "tracePath": trace_path, "xctraceSummary": dict(raw_summary)})
    return audited
