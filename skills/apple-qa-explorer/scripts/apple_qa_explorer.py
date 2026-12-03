#!/usr/bin/env python3
"""CLI facade for the non-intrusive macOS/iOS apple-qa-explorer."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Mapping

from qa_explorer_core import (AGENTIC_8_ACTIONS, RULES, audit_agentic_step_protocol,
    audit_behavior_state_machine, audit_first_time_discoverability,
    audit_interaction_closed_loop, audit_perf_metrics, audit_runtime_state,
    capture_simulator_screenshot, compute_worst_of_platforms,
    default_screenshots_path, default_state_path, discover_simulator_state_path,
    dispatch_timed_action, load_json_source, merge_xctrace_perf, post_app_qa_command,
    post_simulator_qa_command, query_macos_ax_snapshot, run_designer_bridge,
    run_instruments_xctrace)
from qa_explorer_core.driver_and_bridge import _discover_pngs, _synthetic_dead_space_png, merge_measured_perf

RULES_REFERENCE_DRAWER = "skills/apple-qa-explorer/references/qa-bug-rules.md"
DIMENSIONS = {"all": None, "func": "[FUNC_BUG]", "perf": "[PERF_BUG]", "behavior": "[BEHAVIOR_BUG]", "interaction": "[INTERACTION_BUG]", "discoverability": "[DISCOVERABILITY_BUG]", "ui": "[UI_DEFECT]"}
# Backward-compatible names retained for callers that imported the former facade helpers.
default_state_file_for_app = default_state_path
default_screenshots_dir_for_app = default_screenshots_path


def _audit(state: dict[str, Any]) -> list[dict[str, Any]]:
    return audit_runtime_state(state) + audit_perf_metrics(state) + audit_behavior_state_machine(state) + audit_interaction_closed_loop(state) + audit_first_time_discoverability(state)


def _filtered(findings: list[dict[str, Any]], dimension: str) -> list[dict[str, Any]]:
    kind = DIMENSIONS.get(dimension, DIMENSIONS["all"])
    return findings if kind is None else [item for item in findings if item.get("kind") == kind]


def _report(findings: list[dict[str, Any]], ui: list[dict[str, Any]], dimension: str) -> dict[str, Any]:
    visible = _filtered(findings + ui, dimension)
    counts = {str(item.get("rule_id", "UNKNOWN")): 0 for item in visible}
    for item in visible:
        counts[str(item.get("rule_id", "UNKNOWN"))] += 1
    by_kind = {kind: sum(item.get("kind") == kind for item in visible) for kind in DIMENSIONS.values() if kind}
    return {"functional_bug_count": by_kind.get("[FUNC_BUG]", 0), "ui_defect_count": by_kind.get("[UI_DEFECT]", 0), "perf_bug_count": by_kind.get("[PERF_BUG]", 0), "behavior_bug_count": by_kind.get("[BEHAVIOR_BUG]", 0), "interaction_bug_count": by_kind.get("[INTERACTION_BUG]", 0), "discoverability_bug_count": by_kind.get("[DISCOVERABILITY_BUG]", 0), "total_findings": len(visible), "counts_by_rule": counts, "findings": visible}


def command_list_rules(_args: argparse.Namespace) -> int:
    print(json.dumps({"ok": True, "skill": "apple-qa-explorer", "rule_count": len(RULES), "rules": list(RULES), "reference": RULES_REFERENCE_DRAWER}, ensure_ascii=False, indent=2))
    return 0


def _parse_flow_steps(raw: str | None) -> list[tuple[str, dict[str, str]]]:
    steps: list[tuple[str, dict[str, str]]] = []
    mapping = {
        "select_tab": "tab", "open_detail": "detail", "select_section": "section",
        "select_goal_filter": "filter", "expand_goal": "goal_id",
        "tap_element": "element", "fill_field": "field", "swipe": "direction",
        "assert_visible": "element", "assert_not_visible": "element",
        "record_soft_assertion": "evidence",
    }
    for item in (raw or "").split(","):
        value = item.strip()
        if not value:
            continue
        cmd, separator, target = value.partition(":")
        cmd = cmd.strip().lower()
        params: dict[str, str] = {}
        if separator and target.strip():
            target = target.strip()
            params[mapping.get(cmd, "target")] = target
            if cmd in {"select_tab", "open_detail"} or cmd in AGENTIC_8_ACTIONS:
                params["target"] = target
        if cmd:
            steps.append((cmd, params))
    return steps


def _flow_slug(cmd: str, params: dict[str, str], index: int) -> str:
    target = params.get("target") or next(iter(params.values()), "")
    raw = "-".join(part for part in (cmd, target) if part)
    safe = "".join(char if char.isalnum() or char in "-_" else "-" for char in raw).strip("-")
    return safe[:64] or f"step-{index:02d}"


def _runtime_state_is_populated(state: Mapping[str, Any]) -> bool:
    return bool(state.get("overall") or state.get("schema") == "qa-runtime-state/v1" or any(
        key in state for key in (
            "selectedTab", "readinessTotalScore", "isInActiveWorkoutSession", "activeWaypoints",
            "activeDetailDestination", "runtimeLogs", "consoleLogs", "consoleErrors",
            "platformScores", "platform_scores", "agenticSteps", "iosAgenticSteps",
            "discoverabilityAudit", "firstTimeObservation", "controls",
        )
    ))


def _load_state(args: argparse.Namespace, app: str) -> tuple[dict[str, Any], str | None, dict[str, Any] | None, dict[str, Any]]:
    explicit, source = load_json_source(args.state_file, args.spec_json)
    if explicit is not None:
        return dict(explicit), source, None, {}
    if getattr(args, "xctrace_input", None):
        return {}, f"xctrace:{args.xctrace_input}", {}, None
    path = default_state_path(app)
    if getattr(args, "sim_udid", None):
        discovered = discover_simulator_state_path(args.sim_udid, getattr(args, "bundle_id", None) or app)
        if discovered:
            path = discovered
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        state = dict(data) if isinstance(data, dict) else {}
        source = str(path)
    else:
        state, source = {}, "live-ax-only"
    ax = {} if args.no_ax else query_macos_ax_snapshot(app)
    state.setdefault("axSnapshot", ax)
    return state, source, ax, path


def _execute_flow(args: argparse.Namespace, app: str, screenshots_dir: Path | None) -> tuple[list[dict[str, Any]], list[str]]:
    if not getattr(args, "flow_steps", None) or getattr(args, "dry_run", False) or args.state_file or args.spec_json is not None:
        return [], []
    actions: list[dict[str, Any]] = []
    pngs: list[str] = []
    for index, (cmd, params) in enumerate(_parse_flow_steps(args.flow_steps), start=1):
        if args.sim_udid:
            result = post_simulator_qa_command(args.sim_udid, app, cmd, params, bundle_id=getattr(args, "bundle_id", None))
        elif args.measure_perf:
            result = dispatch_timed_action(app, cmd, params)
        else:
            result = post_app_qa_command(app, cmd, params)
        result.setdefault("action", cmd)
        result.setdefault("params", params)
        actions.append(result)
        time.sleep(0.25)
        if args.sim_udid and screenshots_dir:
            shot = capture_simulator_screenshot(args.sim_udid, screenshots_dir / f"sim-step-{index:02d}-{_flow_slug(cmd, params, index)}.png")
            if shot.get("ok"):
                pngs.append(shot["path"])
    return actions, pngs


def command_inspect_app(args: argparse.Namespace) -> int:
    app = (args.app or "AIDash").strip() or "AIDash"
    dispatched: list[dict[str, Any]] = list(getattr(args, "_measured_actions", []))
    flow_pngs: list[str] = []
    screenshots_dir = Path(args.screenshots_dir).expanduser() if args.screenshots_dir else (default_screenshots_path(app) if args.spec_json is None and args.state_file is None else None)
    active_instruments = bool(getattr(args, "with_instruments", False) or getattr(args, "xctrace_input", None))
    live_capture = active_instruments and not getattr(args, "xctrace_input", None) and not args.state_file and args.spec_json is None and not getattr(args, "dry_run", False)

    def action_window() -> None:
        nonlocal flow_pngs
        if getattr(args, "xctrace_input", None) or args.state_file or args.spec_json is not None:
            return
        flow_actions, flow_pngs = _execute_flow(args, app, screenshots_dir)
        dispatched.extend(flow_actions)
        if getattr(args, "_explore_steps", None):
            for cmd, params in args._explore_steps:
                dispatched.append(dispatch_timed_action(app, cmd, params) if args.measure_perf else post_app_qa_command(app, cmd, params))
                time.sleep(0.08)
        if args.trigger_actions and not getattr(args, "flow_steps", None) and not getattr(args, "_explore_steps", None):
            for cmd in ("snapshot", "open_statusbar", "render_live_surfaces", "close_statusbar"):
                dispatched.append(dispatch_timed_action(app, cmd) if args.measure_perf else post_app_qa_command(app, cmd))
            time.sleep(0.25)

    planned_actions = len(_parse_flow_steps(args.flow_steps)) if getattr(args, "flow_steps", None) else (
        len(args._explore_steps) if getattr(args, "_explore_steps", None) else (4 if args.trigger_actions else 0)
    )
    if live_capture:
        bridge = run_instruments_xctrace(
            app, template=args.instruments_template, duration_sec=args.instruments_duration,
            sim_udid=args.sim_udid, attach=getattr(args, "attach", None), launch_cmd=getattr(args, "launch_cmd", None),
            action_callback=action_window, dry_run=False, action_count=planned_actions,
        )
    else:
        action_window()
        bridge = run_instruments_xctrace(
            app, template=args.instruments_template, duration_sec=args.instruments_duration,
            sim_udid=args.sim_udid, attach=getattr(args, "attach", None), launch_cmd=getattr(args, "launch_cmd", None),
            xctrace_input=getattr(args, "xctrace_input", None), dry_run=getattr(args, "dry_run", False) or bool(args.state_file or args.spec_json),
            action_count=planned_actions or len(dispatched),
        ) if active_instruments else {"invoked": False, "template": args.instruments_template, "trace_path": None, "extracted_metrics": {}}
    try:
        state, source, ax, default_path = _load_state(args, app)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "app": app, "error": str(exc), "reference": RULES_REFERENCE_DRAWER}, indent=2)); return 2
    if not _runtime_state_is_populated(state) and ax is not None and not ax.get("running") and source == "live-ax-only":
        print(json.dumps({"ok": False, "app": app, "error": f"No runtime state file at {default_path} and process {app!r} is not running in System Events.", "hint": "Launch the app or pass --state-file / --spec-json for offline inspection."}, indent=2)); return 2
    measured = []
    if args.measure_perf:
        state, measured = merge_measured_perf(state, dispatched)
    if bridge.get("invoked") and bridge.get("ok"):
        state = merge_xctrace_perf(state, bridge, template=bridge.get("template", args.instruments_template), trace_path=bridge.get("trace_path"))
    ui_findings: list[dict[str, Any]] = []
    designer_bridge: dict[str, Any] = {"invoked": False}
    temp: tempfile.TemporaryDirectory[str] | None = None
    try:
        pngs = list(args.screenshots or []) + flow_pngs
        if args.synthetic_dead_space_png:
            temp = tempfile.TemporaryDirectory(prefix="apple-qa-synth-"); fixture = Path(temp.name) / "synthetic-dead-space.png"; fixture.write_bytes(_synthetic_dead_space_png()); pngs.append(str(fixture))
        if args.sim_udid and screenshots_dir and not flow_pngs:
            shot = capture_simulator_screenshot(args.sim_udid, screenshots_dir / f"sim-{args.sim_udid}.png")
            if shot.get("ok"): pngs.append(shot["path"])
        if args.with_designer:
            ui_findings, designer_bridge = run_designer_bridge(
                _discover_pngs(screenshots_dir, pngs), persona=args.persona, geometry_json=args.geometry_json,
                vision_mock_response=args.vision_mock_response, screenshots_dir=screenshots_dir,
            )
    finally:
        if temp: temp.cleanup()
    base_findings = _audit(state)
    bridge_failed = active_instruments and not bridge.get("ok", False)
    payload = {"ok": not _filtered(base_findings + ui_findings, args.dimension) and not bridge_failed, "app": app, "state_source": source, "dimension": args.dimension, "designer_bridge": designer_bridge, "instruments_bridge": {key: bridge.get(key) for key in ("invoked", "template", "trace_path", "extracted_metrics")}, "reference": RULES_REFERENCE_DRAWER}
    if bridge_failed: payload["instruments_bridge"]["error"] = bridge.get("error", "xctrace bridge failed")
    payload.update(_report(base_findings, ui_findings, args.dimension))
    if dispatched: payload["actions_dispatched"] = dispatched
    if args.measure_perf: payload.update({"measured_perf": {"actionLatencies": measured}, "measured_action_latencies": measured, "audited_state": state})
    if bridge.get("invoked"): payload["audited_state"] = state
    worst_platforms = compute_worst_of_platforms(state)
    if worst_platforms is not None: payload["worst_of_platforms"] = worst_platforms
    _, agentic_summary = audit_agentic_step_protocol(state)
    if agentic_summary is not None: payload["agentic_protocol"] = agentic_summary
    if ax is not None: payload["ax_summary"] = {"running": bool(ax.get("running")), "window_count": len(ax.get("windows") or []), "menubar_item_count": len(ax.get("menuBarItems") or [])}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 2 if bridge_failed or (args.strict and not payload["ok"]) else 0


def command_snapshot(args: argparse.Namespace) -> int:
    app = (args.app or "AIDash").strip() or "AIDash"; notif = None
    if not args.offline:
        notif = post_simulator_qa_command(args.sim_udid, app, "snapshot", bundle_id=args.bundle_id) if args.sim_udid else post_app_qa_command(app, "snapshot")
        if args.render_surfaces:
            if args.sim_udid:
                post_simulator_qa_command(args.sim_udid, app, "render_live_surfaces", bundle_id=args.bundle_id)
            else:
                post_app_qa_command(app, "render_live_surfaces")
        time.sleep(0.15)
    path = Path(args.state_file).expanduser() if args.state_file else (discover_simulator_state_path(args.sim_udid, args.bundle_id or app) if args.sim_udid else default_state_path(app)); data = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None
    ax = query_macos_ax_snapshot(app) if not args.offline else {"running": False, "windows": [], "menuBarItems": []}
    out = {"ok": isinstance(data, dict) or bool(ax.get("running")), "app": app, "state_file": str(path) if path and path.is_file() else None, "has_runtime_state": isinstance(data, dict), "ax": ax}
    if notif is not None: out["notification"] = notif
    if isinstance(data, dict): out.update({"runtime_state_keys": sorted(data), "runtime_state": data})
    if args.out:
        out_file = Path(args.out).expanduser(); out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2)); return 0 if out["ok"] else 2


def command_act(args: argparse.Namespace) -> int:
    app = (args.app or "AIDash").strip() or "AIDash"; cmd, params = args.action.strip(), {}
    if ":" in cmd:
        cmd, value = [part.strip() for part in cmd.split(":", 1)]; cmd = cmd.lower(); params[{"select_section": "section", "select_goal_filter": "filter", "expand_goal": "goal_id"}.get(cmd, "target")] = value
    cmd = cmd.lower()
    for attr, key in (("section", "section"), ("goal_filter", "filter"), ("goal_id", "goal_id")):
        if getattr(args, attr, None): params[key] = getattr(args, attr)
    out = {"ok": True, "dry_run": True, "app": app, "cmd": cmd, "params": params} if args.dry_run else (post_simulator_qa_command(args.sim_udid, app, cmd, params, bundle_id=args.bundle_id) if args.sim_udid else post_app_qa_command(app, cmd, params))
    print(json.dumps(out, ensure_ascii=False, indent=2)); return 0 if out.get("ok") else 2


def command_explore(args: argparse.Namespace) -> int:
    steps = (("select_section", {"section": "overview"}), ("select_section", {"section": "goalWorkStream"}), ("select_goal_filter", {"filter": "activeAndBlocked"}), ("select_goal_filter", {"filter": "all"}), ("open_statusbar", None), ("render_live_surfaces", None), ("snapshot", None), ("close_statusbar", None))
    args.trigger_actions = False
    args._measured_actions = []
    if not args.flow_steps and not args.state_file and args.spec_json is None and not args.dry_run:
        args._explore_steps = steps
    return command_inspect_app(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apple_qa_explorer.py", description="Drive macOS/iOS apps via AX + introspection hooks and audit QA-001..QA-009.")
    sub = parser.add_subparsers(dest="subcommand", required=True); rules = sub.add_parser("list-rules", help="List deterministic QA-001..QA-009 rules"); rules.add_argument("--json", action="store_true"); rules.set_defaults(func=command_list_rules)
    def inspect_flags(target: argparse.ArgumentParser) -> None:
        target.add_argument("--app", default="AIDash"); target.add_argument("--bundle-id"); target.add_argument("--state-file"); target.add_argument("--spec-json"); target.add_argument("--trigger-actions", action="store_true"); target.add_argument("--no-ax", action="store_true"); target.add_argument("--with-designer", action="store_true"); target.add_argument("--persona", default="compact", choices=["compact", "default", "breathing"]); target.add_argument("--screenshots-dir"); target.add_argument("--screenshot", dest="screenshots", action="append"); target.add_argument("--geometry-json"); target.add_argument("--vision-mock-response"); target.add_argument("--synthetic-dead-space-png", action="store_true"); target.add_argument("--sim-udid"); target.add_argument("--attach"); target.add_argument("--launch-cmd", nargs="+"); target.add_argument("--with-instruments", action="store_true"); target.add_argument("--instruments-template", default="Animation Hitches"); target.add_argument("--instruments-duration", type=float, default=5.0); target.add_argument("--xctrace-input"); target.add_argument("--flow-steps"); target.add_argument("--dimension", choices=tuple(DIMENSIONS), default="all"); target.add_argument("--measure-perf", action="store_true"); target.add_argument("--json", action="store_true"); target.add_argument("--strict", action="store_true")
    inspect = sub.add_parser("inspect-app", aliases=["audit-bugs"], help="Inspect runtime state for QA-001..QA-009"); inspect_flags(inspect); inspect.set_defaults(func=command_inspect_app)
    snap = sub.add_parser("snapshot"); snap.add_argument("--app", default="AIDash"); snap.add_argument("--bundle-id"); snap.add_argument("--sim-udid"); snap.add_argument("--state-file"); snap.add_argument("--render-surfaces", action="store_true"); snap.add_argument("--offline", action="store_true"); snap.add_argument("--out"); snap.add_argument("--json", action="store_true"); snap.set_defaults(func=command_snapshot)
    act = sub.add_parser("act"); act.add_argument("--app", default="AIDash"); act.add_argument("--bundle-id"); act.add_argument("--sim-udid"); act.add_argument("--action", required=True); act.add_argument("--section"); act.add_argument("--goal-filter"); act.add_argument("--goal-id"); act.add_argument("--dry-run", action="store_true"); act.add_argument("--json", action="store_true"); act.set_defaults(func=command_act)
    explore = sub.add_parser("explore"); inspect_flags(explore); explore.add_argument("--dry-run", action="store_true"); explore.set_defaults(func=command_explore)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv); return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
