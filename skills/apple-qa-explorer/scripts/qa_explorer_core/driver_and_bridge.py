"""Non-intrusive app driving, screenshot capture, and designer bridge helpers."""
from __future__ import annotations

import binascii
import json
from pathlib import Path
import struct
import subprocess
import sys
from collections.abc import Iterable, Mapping
from typing import Any
import zlib

from .rules_and_types import finding

REPO_ROOT = Path(__file__).resolve().parents[4]
DESIGNER_VERIFY_SCRIPT = REPO_ROOT / "skills" / "my-designer" / "scripts" / "verify_design_cases.py"


def default_state_path(app_name: str) -> Path:
    clean = (app_name or "AIDash").strip() or "AIDash"
    return Path.home() / "Library" / "Application Support" / clean / "qa-runtime-state.json"


def default_screenshots_path(app_name: str) -> Path:
    clean = (app_name or "AIDash").strip() or "AIDash"
    return Path.home() / "Library" / "Application Support" / clean / "qa-screenshots"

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

def run_designer_bridge(
    png_files: list[Path], *, persona: str = "compact", geometry_json: str | None = None, vision_mock_response: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Invoke skills/my-designer/scripts/verify_design_cases.py on captured screenshots/geometry."""
    meta: dict[str, Any] = {"invoked": False, "verifier": str(DESIGNER_VERIFY_SCRIPT), "images_checked": [str(p) for p in png_files], "persona": persona, "checks": {}}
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

    if geometry_json:
        geom_path = Path(geometry_json).expanduser()
        meta["invoked"] = True
        g_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "audit-geometry", "--platform", "desktop", str(geom_path)]
        g_proc = subprocess.run(g_cmd, capture_output=True, text=True, check=False, timeout=20)
        g_payload = json.loads(g_proc.stdout) if g_proc.stdout.strip().startswith("{") else {"ok": g_proc.returncode == 0}
        meta["checks"]["audit_geometry"] = {"ok": bool(g_payload.get("ok", g_proc.returncode == 0)), "returncode": g_proc.returncode, "errors": g_payload.get("errors", [])}
        for err in g_payload.get("errors") or []:
            findings.append(finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(geom_path),
                                     "my-designer audit-geometry detected AABB collision or bounds overflow", str(err),
                                     "Eliminate overlapping leaf frames or clipped fixed-width containers per my-designer navigation-evidence-contract.",
                                     evidence={"geometryJson": str(geom_path), "error": str(err)}))

    return findings, meta

def dispatch_timed_action(app_name: str, cmd_name: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Dispatch one background action and record wall-clock action latency."""
    import time
    started = time.perf_counter()
    result = post_app_qa_command(app_name, cmd_name, params)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    result["latencyMs"] = elapsed_ms
    result["action"] = cmd_name
    return result


def _synthetic_dead_space_png(width: int = 400, height: int = 500, header_rows: int = 60) -> bytes:
    rows = [
        b"\x00" + (b"".join(bytes(((x * 7 + y * 13) % 200 + 30, 90, 160, 255)) for x in range(width)) if y < header_rows else b"\x18\x1a\x20\xff" * width)
        for y in range(height)
    ]
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", binascii.crc32(tag + body) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")
