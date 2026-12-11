"""Non-intrusive app driving, screenshot capture, and designer bridge helpers."""
from __future__ import annotations

import binascii
import copy
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from typing import Any
import zlib

from .rules_and_types import finding
from .xctrace_bridge import (
    SUPPORTED_INSTRUMENTS_TEMPLATES,
    merge_xctrace_perf,
    parse_xctrace_export,
    run_instruments_xctrace,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DESIGNER_VERIFY_SCRIPT = REPO_ROOT / "skills" / "my-designer" / "scripts" / "verify_design_cases.py"


def _app_support_dir(app_name: str) -> Path:
    clean = (app_name or "AIDash").strip() or "AIDash"
    return Path.home() / "Library" / "Application Support" / clean


def default_state_path(app_name: str) -> Path:
    base = _app_support_dir(app_name)
    top = base / "qa-runtime-state.json"
    nested = base / "qa" / "qa-runtime-state.json"
    return nested if nested.is_file() or (base / "qa").is_dir() and not top.exists() else top


def default_screenshots_path(app_name: str) -> Path:
    base = _app_support_dir(app_name)
    top = base / "qa-screenshots"
    nested = base / "qa" / "qa-screenshots"
    return nested if nested.exists() or (base / "qa").is_dir() and not top.exists() else top


def discover_qa_auth_token(app_name: str) -> str | None:
    base = _app_support_dir(app_name)
    for path in (base / "qa" / "qa-auth.token", base / "qa-auth.token"):
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if token:
            return token
    return None


def post_app_qa_command(
    app_name: str,
    cmd: str,
    params: Mapping[str, str] | None = None,
    *,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """Post a background DistributedNotificationCenter command without stealing user cursor focus."""
    payload: dict[str, str] = {"cmd": cmd, "action": cmd}
    if params:
        for key, val in params.items():
            if val is not None:
                payload[str(key)] = str(val)
    if "token" not in payload:
        token = discover_qa_auth_token(app_name)
        if token:
            payload["token"] = token
    names = [f"com.leepepe.{app_name}.qa.command"]
    if app_name == "AIDash":
        names.append("com.leepepe.AIDash.qa.inspect")
    swift_code = (
        "import Foundation\n"
        "let args = CommandLine.arguments\n"
        "let raw = (try? JSONSerialization.jsonObject(with: Data(args[1].utf8))) as? [String: String] ?? [:]\n"
        "let center = DistributedNotificationCenter.default()\n"
        "for name in args.dropFirst(2) {\n"
        "  center.postNotificationName(NSNotification.Name(name), object: nil, userInfo: raw, deliverImmediately: true)\n"
        "}\n"
        "RunLoop.current.run(until: Date().addingTimeInterval(0.05))\n"
    )
    try:
        proc = subprocess.run(
            ["swift", "-e", swift_code, json.dumps(payload), *names],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        return {
            "ok": proc.returncode == 0, "notifications": names, "payload": payload,
            "returncode": proc.returncode, "stderr": proc.stderr.strip()[:240] if proc.returncode != 0 else "",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "notifications": names, "payload": payload, "error": str(exc)}

def query_macos_ax_snapshot(app_name: str, *, timeout_sec: float = 5.0) -> dict[str, Any]:
    """Read live process windows & menu-bar items via System Events JXA without moving the mouse."""
    jxa = (
        "function run(argv) {"
        "  const t = argv[0], se = Application('System Events');"
        "  const ps = se.applicationProcesses.whose({ name: t })();"
        "  if (!ps || ps.length === 0) return JSON.stringify({ running: false, app: t, windows: [], menuBarItems: [] });"
        "  const p = ps[0], windows = [], menuBarItems = [];"
        "  try { const ws = p.windows(); for (let i = 0; i < ws.length; i++) {"
        "    let pos = [0, 0], sz = [0, 0], title = '', role = '', subrole = '';"
        "    try { title = ws[i].name() || ''; } catch (e) {}"
        "    try { pos = ws[i].position(); sz = ws[i].size(); } catch (e) {}"
        "    try { role = ws[i].role() || ''; subrole = ws[i].subrole() || ''; } catch (e) {}"
        "    windows.push({ index: i, title, role, subrole, frame: { x: pos[0], y: pos[1], width: sz[0], height: sz[1] } });"
        "  } } catch (e) {}"
        "  try { const mbs = p.menuBars(); for (let m = 0; m < mbs.length; m++) {"
        "    const items = mbs[m].menuBarItems();"
        "    for (let j = 0; j < items.length; j++) {"
        "      let name = '', desc = '', pos = [0, 0], sz = [0, 0];"
        "      try { name = items[j].name() || ''; desc = items[j].description() || ''; } catch (e) {}"
        "      try { pos = items[j].position(); sz = items[j].size(); } catch (e) {}"
        "      menuBarItems.push({ menuBarIndex: m, title: name, description: desc, frame: { x: pos[0], y: pos[1], width: sz[0], height: sz[1] } });"
        "    }"
        "  } } catch (e) {}"
        "  return JSON.stringify({ running: true, app: t, backgroundOnly: Boolean(p.backgroundOnly()), windows, menuBarItems });"
        "}"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa, app_name],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        if proc.returncode != 0:
            return {"running": False, "app": app_name, "axError": proc.stderr.strip()[:240], "windows": [], "menuBarItems": []}
        parsed = json.loads(proc.stdout.strip() or "{}")
        return parsed if isinstance(parsed, dict) else {"running": False, "app": app_name, "windows": [], "menuBarItems": []}
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {"running": False, "app": app_name, "axError": str(exc), "windows": [], "menuBarItems": []}

def _simulator_bundle_candidates(bundle_id_or_app: str) -> list[str]:
    value = (bundle_id_or_app or "").strip()
    if not value:
        return []
    app_name = value.rsplit(".", 1)[-1]
    candidates = [value] if "." in value else []
    candidates.extend([f"com.leepepe.{app_name.lower()}", f"com.leepepe.{app_name}"])
    return list(dict.fromkeys(candidates))


def _simulator_app_container(sim_udid: str, bundle_id_or_app: str, *, timeout_sec: float = 8.0) -> tuple[Path | None, list[str], str | None]:
    attempted: list[str] = []
    for bundle_id in _simulator_bundle_candidates(bundle_id_or_app):
        attempted.append(bundle_id)
        try:
            proc = subprocess.run(
                ["xcrun", "simctl", "get_app_container", sim_udid, bundle_id, "data"],
                capture_output=True, text=True, check=False, timeout=timeout_sec,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            raw = proc.stdout.strip().splitlines()
            if raw:
                container = Path(raw[-1].strip()).expanduser()
                if container.is_dir():
                    return container, attempted, None
    return None, attempted, "simulator app data container not found"


def discover_simulator_state_path(sim_udid: str, bundle_id_or_app: str) -> Path | None:
    """Find a simulator app's QA state, falling back to the host app-support path."""
    app_name = (bundle_id_or_app or "").strip().rsplit(".", 1)[-1] or "AIDash"
    container, _, _ = _simulator_app_container(sim_udid, bundle_id_or_app)
    if container:
        support = container / "Library" / "Application Support"
        candidates = (
            support / app_name / "qa" / "qa-runtime-state.json",
            support / app_name / "qa-runtime-state.json",
            support / "qa-runtime-state.json",
            container / "Documents" / "qa-runtime-state.json",
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    host = default_state_path(app_name)
    return host if host.is_file() else None


def post_simulator_qa_command(
    sim_udid: str,
    app_name: str,
    cmd: str,
    params: Mapping[str, str] | None = None,
    *,
    bundle_id: str | None = None,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """Write a simulator inbox envelope and wake the app with Darwin notifications."""
    payload_params = {str(key): str(value) for key, value in (params or {}).items() if value is not None}
    envelope = {
        "id": f"qa-{time.time_ns()}", "cmd": cmd, "action": cmd,
        "params": payload_params, "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    container, attempted, container_error = _simulator_app_container(sim_udid, bundle_id or app_name, timeout_sec=timeout_sec)
    inbox: Path | None = None
    write_error = None
    if container:
        inbox = container / "Library" / "Application Support" / app_name / "qa-command-inbox.json"
        try:
            inbox.parent.mkdir(parents=True, exist_ok=True)
            inbox.write_text(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            write_error = str(exc)
    names = [f"com.leepepe.{app_name}.qa.command"]
    if bundle_id:
        names.append(f"{bundle_id}.qa.command")
    notifications: list[dict[str, Any]] = []
    for name in dict.fromkeys(names):
        try:
            proc = subprocess.run(
                ["xcrun", "simctl", "spawn", sim_udid, "notifyutil", "-p", name],
                capture_output=True, text=True, check=False, timeout=timeout_sec,
            )
            notifications.append({"name": name, "ok": proc.returncode == 0, "returncode": proc.returncode, "stderr": proc.stderr.strip()[:240]})
        except (OSError, subprocess.SubprocessError) as exc:
            notifications.append({"name": name, "ok": False, "error": str(exc)})
    return {
        "ok": bool(inbox and inbox.is_file()) and any(item.get("ok") for item in notifications),
        "app": app_name, "sim_udid": sim_udid, "bundle_id": bundle_id,
        "cmd": cmd, "params": payload_params, "envelope": envelope,
        "inbox": str(inbox) if inbox else None, "bundle_candidates": attempted,
        "notifications": notifications, "error": write_error or (None if container else container_error),
    }


def capture_simulator_screenshot(sim_udid: str, out_png: Path, *, timeout_sec: float = 10.0) -> dict[str, Any]:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "io", sim_udid, "screenshot", str(out_png)],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        return {"ok": proc.returncode == 0 and out_png.is_file(), "path": str(out_png), "stderr": proc.stderr.strip()[:240]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "path": str(out_png), "error": str(exc)}


def enable_simulator_software_keyboard(sim_udid: str, *, timeout_sec: float = 8.0) -> dict[str, Any]:
    """Ensure the full iOS 26/27 Simulator software keyboard renders without DeviceHub/Simulator UI.

    iOS 26/27 reads AutomaticMinimizationEnabled from `com.apple.keyboard.preferences`
    (not `com.apple.Preferences`); writing false prevents the 55pt hardware-keyboard bar.
    """
    domain = "com.apple.keyboard.preferences"
    commands = (
        ["xcrun", "simctl", "spawn", sim_udid, "defaults", "write", domain, "AutomaticMinimizationEnabled", "-bool", "false"],
        ["xcrun", "simctl", "spawn", sim_udid, "defaults", "write", domain, "HardwareKeyboardLastSeen", "-bool", "false"],
    )
    results: list[dict[str, Any]] = []
    for cmd in commands:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout_sec)
            results.append({"cmd": cmd, "ok": proc.returncode == 0, "returncode": proc.returncode, "stderr": proc.stderr.strip()[:240]})
        except (OSError, subprocess.SubprocessError) as exc:
            results.append({"cmd": cmd, "ok": False, "error": str(exc)})
    return {"ok": all(item.get("ok") for item in results), "sim_udid": sim_udid, "domain": domain, "commands": results}


def simulator_record_video_command(sim_udid: str, out_mp4: Path, *, codec: str = "h264") -> list[str]:
    """Build the canonical `simctl io recordVideo` command (stop with SIGINT to finalize MP4 moov atom)."""
    return ["xcrun", "simctl", "io", sim_udid, "recordVideo", f"--codec={codec}", "--force", str(out_mp4)]


def simulator_locale_launch_args(
    *,
    language: str | None = None,
    locale: str | None = None,
    market: str | None = None,
    flights: Iterable[str] | str | None = None,
) -> list[str]:
    """Build canonical `xcrun simctl launch` arguments for Locale/RTL and ExP Flight overrides."""
    args: list[str] = []
    if language:
        clean_lang = language.strip()
        if clean_lang:
            args.extend(["-AppleLanguages", f"({clean_lang})"])
    if locale:
        clean_locale = locale.strip()
        if clean_locale:
            args.extend(["-AppleLocale", clean_locale])
    if market:
        clean_market = market.strip()
        if clean_market:
            args.extend(["--qa-market", clean_market])
    if flights is not None:
        if isinstance(flights, str):
            raw = flights.strip()
        else:
            tokens = [str(item).strip() for item in flights if str(item).strip()]
            raw = "-" if not tokens else "-," + ",".join(tokens)
        if raw:
            args.extend(["--qa-flights", raw])
    return args


def compute_flight_ab_attribution(
    control_status: str,
    treatment_status: str,
    *,
    flight_name: str,
) -> dict[str, Any]:
    """Classify Flight Control (OFF) vs Treatment (ON) differential verdict without blaming unreachable baselines."""
    ctrl = (control_status or "").strip().upper()
    treat = (treatment_status or "").strip().upper()
    valid = {"CLEAR", "DETECTED"}
    if ctrl not in valid or treat not in valid:
        verdict = "INCONCLUSIVE"
    elif ctrl == "CLEAR" and treat == "DETECTED":
        verdict = "FLIGHT_REGRESSION"
    elif ctrl == "DETECTED" and treat == "DETECTED":
        verdict = "BASELINE_ISSUE"
    elif ctrl == "DETECTED" and treat == "CLEAR":
        verdict = "FLIGHT_FIXED"
    else:
        verdict = "CLEAN"
    return {
        "flight": flight_name,
        "controlStatus": ctrl,
        "treatmentStatus": treat,
        "attribution": verdict,
    }

def _discover_pngs(screenshots_dir: Path | None, explicit_pngs: Iterable[str] = ()) -> list[Path]:
    found, seen = [], set()
    candidates: list[Path] = []
    for raw in explicit_pngs:
        p = Path(raw).expanduser()
        if p.is_file() and p.suffix.lower() == ".png":
            candidates.append(p)
        elif p.is_dir():
            candidates.extend(sorted(p.rglob("*.png")))
    if screenshots_dir and screenshots_dir.is_dir():
        candidates.extend(sorted(screenshots_dir.rglob("*.png")))
    for item in candidates:
        if item.is_file():
            rp = item.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(item)
    return found

def _discover_geometry_paths(
    png_files: Iterable[Path], screenshots_dir: Path | None, explicit_geometry: str | None,
) -> list[Path]:
    screenshots_dir = Path(screenshots_dir).expanduser() if screenshots_dir else None
    candidates: list[Path] = []
    if explicit_geometry:
        candidates.append(Path(explicit_geometry).expanduser())
    else:
        if screenshots_dir:
            candidates.append(screenshots_dir / "geometry.json")
        for png in png_files:
            candidates.append(png.with_suffix(".geometry.json"))
            candidates.append(png.parent / f"{png.stem}.geometry.json")
        if screenshots_dir and screenshots_dir.is_dir():
            candidates.extend(sorted(screenshots_dir.rglob("*.geometry.json")))
            candidates.extend(sorted(screenshots_dir.rglob("geometry.json")))
    found: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file() and resolved not in seen:
            seen.add(resolved)
            found.append(resolved)
    return found


def run_designer_bridge(
    png_files: list[Path], *, persona: str = "compact", geometry_json: str | None = None,
    vision_mock_response: str | None = None, screenshots_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Invoke skills/my-designer/scripts/verify_design_cases.py on captured screenshots/geometry."""
    geometry_paths = _discover_geometry_paths(png_files, screenshots_dir, geometry_json)
    meta: dict[str, Any] = {"invoked": False, "verifier": str(DESIGNER_VERIFY_SCRIPT), "images_checked": [str(p) for p in png_files], "persona": persona, "checks": {}, "geometry_discovered": [str(p) for p in geometry_paths]}
    findings: list[dict[str, Any]] = []
    if not DESIGNER_VERIFY_SCRIPT.is_file():
        meta["error"] = f"my-designer verifier not found: {DESIGNER_VERIFY_SCRIPT}"
        return findings, meta

    if png_files:
        meta["invoked"] = True
        ws_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "check-whitespace-ratio", "--persona", persona, *[str(p) for p in png_files]]
        proc = subprocess.run(ws_cmd, capture_output=True, text=True, check=False, timeout=30)
        ws_payload = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {"ok": proc.returncode == 0}
        meta["checks"]["whitespace_ratio"] = {"ok": bool(ws_payload.get("ok", proc.returncode == 0)), "returncode": proc.returncode, "errors": ws_payload.get("errors", []), "metrics": ws_payload.get("metrics", [])}
        for err in ws_payload.get("errors") or []:
            findings.append(finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "screenshots",
                                     "my-designer check-whitespace-ratio flagged excessive contiguous dead space", str(err),
                                     "Tighten container height/spacing or switch layout density per my-designer breathing-and-whitespace rules.",
                                     evidence={"persona": persona, "error": str(err)}))

        if vision_mock_response:
            v_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "vision-audit", "--platform", "desktop", "--mock-response", vision_mock_response, *[arg for p in png_files for arg in ("--image", str(p))]]
            v_proc = subprocess.run(v_cmd, capture_output=True, text=True, check=False, timeout=30)
            v_payload = json.loads(v_proc.stdout) if v_proc.stdout.strip().startswith("{") else {"ok": v_proc.returncode == 0}
            meta["checks"]["vision_audit"] = {"ok": bool(v_payload.get("ok", v_proc.returncode == 0)), "returncode": v_proc.returncode}
            if not v_payload.get("ok", v_proc.returncode == 0):
                for res in v_payload.get("results") or []:
                    for defect in res.get("defects") or []:
                        findings.append(finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(res.get("image") or "screenshots"),
                                                 f"my-designer vision-audit {defect.get('severity', 'P1')} {defect.get('category', 'visual')} defect",
                                                 str(defect.get("description") or "Visual defect detected"),
                                                 "Resolve visual alignment/overlap/clipping defect via my-designer Visual Traceback.", evidence=dict(defect)))

    for geom_path in geometry_paths:
        meta["invoked"] = True
        g_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "audit-geometry", "--platform", "desktop", str(geom_path)]
        g_proc = subprocess.run(g_cmd, capture_output=True, text=True, check=False, timeout=20)
        g_payload = json.loads(g_proc.stdout) if g_proc.stdout.strip().startswith("{") else {"ok": g_proc.returncode == 0}
        geometry_key = "audit_geometry" if len(geometry_paths) == 1 else f"audit_geometry:{geom_path.name}"
        meta["checks"][geometry_key] = {"ok": bool(g_payload.get("ok", g_proc.returncode == 0)), "returncode": g_proc.returncode, "errors": g_payload.get("errors", [])}
        for err in g_payload.get("errors") or []:
            findings.append(finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(geom_path),
                                     "my-designer audit-geometry detected AABB collision or bounds overflow", str(err),
                                     "Eliminate overlapping leaf frames or clipped fixed-width containers per my-designer navigation-evidence-contract.",
                                     evidence={"geometryJson": str(geom_path), "error": str(err)}))

    if png_files or geometry_paths:
        meta["invoked"] = True
        visual_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "check-visual-occlusion", *[str(p) for p in png_files]]
        for geom_path in geometry_paths:
            visual_cmd.extend(["--geometry-json", str(geom_path)])
        visual_proc = subprocess.run(visual_cmd, capture_output=True, text=True, check=False, timeout=30)
        visual_payload = json.loads(visual_proc.stdout) if visual_proc.stdout.strip().startswith("{") else {"ok": visual_proc.returncode == 0, "errors": []}
        meta["checks"]["visual_occlusion"] = {"ok": bool(visual_payload.get("ok", visual_proc.returncode == 0)), "returncode": visual_proc.returncode, "errors": visual_payload.get("errors", [])}
        for err in visual_payload.get("errors") or []:
            findings.append(finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(geometry_paths[0] if geometry_paths else (png_files[0] if png_files else "screenshots")),
                                     "my-designer check-visual-occlusion detected dock overlap or clipped content", str(err),
                                     "Resolve horizontal viewport gutters, bottom-dock safe-area clearance, and top-edge clipping before accepting screenshot evidence.",
                                     evidence={"error": str(err), "geometry": [str(path) for path in geometry_paths]}))

    return findings, meta

SNAPSHOT_TIME_KEYS = ("timestamp", "snapshotTimestamp", "updatedAt", "capturedAt", "generatedAt")


def _timing_read_snapshot(path: Path) -> tuple[dict[str, Any] | None, Any]:
    try:
        stamp = path.stat().st_mtime_ns
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state, (stamp, *(state.get(key) for key in SNAPSHOT_TIME_KEYS))
    except (OSError, ValueError):
        pass
    return None, None


def dispatch_timed_action(app_name: str, cmd_name: str, params: Mapping[str, str] | None = None, *, state_file: Path | str | None = None) -> dict[str, Any]:
    """Measure transport separately from a bounded runtime snapshot acknowledgement."""
    path = Path(state_file).expanduser() if state_file else default_state_path(app_name)
    before, before_stamp = _timing_read_snapshot(path)
    started = time.perf_counter()
    result = dict(post_app_qa_command(app_name, cmd_name, params))
    dispatched = time.perf_counter()
    result.update({"ok": result.get("ok") is True, "action": cmd_name, "params": dict(params or {}), "dispatchLatencyMs": (dispatched - started) * 1000.0})
    if not result["ok"]:
        return result
    deadline = dispatched + 0.3
    while True:
        after, after_stamp = _timing_read_snapshot(path)
        observed = time.perf_counter()
        if after is not None and after_stamp != before_stamp and observed <= deadline:
            result.update({"latencyMs": (observed - started) * 1000.0, "latencySource": "state_ack", "state_file": str(path), "after": after})
            if before is not None:
                result["before"] = before
                result["changed"] = {key: value for key, value in before.items() if key not in SNAPSHOT_TIME_KEYS} != {key: value for key, value in after.items() if key not in SNAPSHOT_TIME_KEYS}
            break
        remaining = deadline - observed
        if remaining <= 0:
            result.update({"latencyMs": result["dispatchLatencyMs"], "latencySource": "notification_roundtrip"})
            break
        time.sleep(min(0.02, remaining))
    if "changed" not in result:
        result["allowNoOp"] = True
    return result


def merge_measured_perf(state: dict[str, Any], dispatched: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    audited = copy.deepcopy(state)
    measured = [copy.deepcopy(item) for item in dispatched if item.get("ok") is True]
    for item in measured:
        if "changed" not in item:
            item["allowNoOp"] = True
    metrics = audited.get("perfMetrics")
    if not isinstance(metrics, dict):
        metrics = audited["perfMetrics"] = {}
    existing = metrics.get("actionLatencies", [])
    if isinstance(existing, Mapping):
        existing = [existing] if any(key in existing for key in ("latencyMs", "durationMs", "mainThreadBlockedMs")) else [{"action": key, "latencyMs": value} for key, value in existing.items()]
    metrics["actionLatencies"] = (list(existing) if isinstance(existing, list) else []) + measured
    if not isinstance(audited.get("interactionLog"), list):
        audited["interactionLog"] = []
    audited["interactionLog"].extend(copy.deepcopy(measured))
    return audited, measured


def _synthetic_dead_space_png(width: int = 400, height: int = 500, header_rows: int = 60) -> bytes:
    rows = [
        b"\x00" + (b"".join(bytes(((x * 7 + y * 13) % 200 + 30, 90, 160, 255)) for x in range(width)) if y < header_rows else b"\x18\x1a\x20\xff" * width)
        for y in range(height)
    ]
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", binascii.crc32(tag + body) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")
