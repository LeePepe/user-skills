from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

from . import audit
from . import route
from . import shared
from . import vision_audit
from .audit import (
    audit_subtractive_spec_text,
    command_audit_code,
    command_audit_geometry,
    command_audit_spec,
    command_check_section_interactivity,
    command_check_whitespace_ratio,
    command_lookup_defect,
)
from .route import command_flow_map, command_register_case, command_route
from .occlusion_and_hit_targets import command_check_visual_occlusion
from .worktrees import command_inspect_worktrees
from .shared import (
    DEFAULT_CASES,
    DEFAULT_TAXONOMY,
    EVIDENCE,
    JEV,
    SelfDisclosingArgumentParser,
    TAXONOMY,
    _build_self_disclosing_guidance,
    _load_json,
    _load_taxonomy,
    _normalize_platform,
    _read_json,
)
from .vision_audit import command_vision_audit


def _jev_response(args, payload, platform):
    return JEV.response(args, payload, platform, TAXONOMY)


def _platform_errors(platform, text):
    return EVIDENCE.platform_errors(platform, text)


def _gallery_errors(root, manifest):
    return EVIDENCE.gallery_errors(root, manifest)


def command_jev_gate(args):
    plat = getattr(args, 'platform', None) or getattr(args, 'top_platform', None) or 'desktop'
    args.platform = _normalize_platform(plat)
    errors, evidence = [], []
    if args.stage == 'gallery':
        if not args.gallery_dir:
            errors.append('gallery stage requires --gallery-dir')
        else:
            root = Path(args.gallery_dir)
            manifest = shared._read_json(root / 'manifest.json')
            if not isinstance(manifest, dict):
                errors.append('missing or malformed manifest.json')
            else:
                if manifest.get('platform') != args.platform:
                    errors.append('manifest platform does not match gate platform')
                found, evidence = _gallery_errors(root, manifest)
                errors.extend(found)
    else:
        try:
            if not args.spec_file:
                raise ValueError('spec/traceback stage requires --spec-file')
            text = Path(args.spec_file).read_text(encoding='utf-8')
            if args.stage == 'spec':
                for token in ('Axis X', 'Axis Y', 'Axis Z'):
                    if token not in text:
                        errors.append(f'missing {token}')
                if not re.search(r'(?i)(single\s+P0|one\s+P0|唯一\s*P0|P0[^\n]{0,40}(?:primary|per viewport|唯一))', text):
                    errors.append('missing single P0 focal evidence')
                for sub_err in audit_subtractive_spec_text(text, str(args.spec_file)):
                    errors.append(f"{sub_err['rule']}: {sub_err['message']}")
                errors.extend(_platform_errors(args.platform, text))
                evidence = [{'spec_text': text, 'platform': args.platform}]
            else:
                found, evidence = EVIDENCE.traceback_errors(text, base_dir=Path(args.spec_file).resolve().parent, platform=args.platform)
                errors.extend(found)
        except (OSError, ValueError) as error:
            errors.append(str(error))
    try:
        taxonomy = _load_taxonomy(args.taxonomy)
        if not isinstance(taxonomy, dict):
            raise ValueError('taxonomy root must be an object')
    except (OSError, ValueError) as error:
        errors.append(f'invalid taxonomy: {error}')
        taxonomy = {}
    payload = {'platform': args.platform, 'stage': args.stage, 'evidence': evidence, 'deterministic_errors': errors}
    jev = JEV.response(args, payload, args.platform, taxonomy)
    ok = not errors and jev['status'] == 'PASS'
    result: dict[str, Any] = {'ok': ok, 'platform': args.platform, 'stage': args.stage,
              'status': 'PASS' if ok else 'REJECT_REVISE', 'errors': errors, 'evidence': evidence, 'jev': jev}
    if not ok:
        stage_drawers = ['architecture', 'appearance'] if args.stage == 'gallery' else (
            ['navigation', 'breathing', 'modernization'] if args.stage == 'spec' else ['architecture', 'navigation']
        )
        drawers, guidance = _build_self_disclosing_guidance(['eval', *stage_drawers])
        result['reference_drawers'] = drawers
        result['guidance'] = guidance
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _compact_case_metadata(cases: Any) -> list[dict[str, Any]]:
    if not isinstance(cases, list):
        return []
    fields = ('id', 'title', 'platforms', 'dimensions', 'containers', 'tags', 'registered_at')
    return [
        {key: case[key] for key in fields if key in case}
        for case in cases
        if isinstance(case, dict)
    ]


def command_inspect_json(args):
    path = Path(args.inspect_path).expanduser()
    try:
        data = _load_json(path)
    except (OSError, ValueError) as error:
        drawers, guidance = _build_self_disclosing_guidance(['routing', 'eval'])
        print(json.dumps({'ok': False, 'mode': 'soft_advisory', 'error': f'invalid JSON artifact: {error}',
                          'reference_drawers': drawers, 'guidance': guidance}, ensure_ascii=False))
        sys.stderr.write('\n'.join(guidance) + '\n')
        return 1
    kind = 'generic-json'
    if isinstance(data, dict):
        summary = {'keys': sorted(data), 'key_count': len(data),
                   'counts': {k: len(v) for k, v in data.items() if isinstance(v, (dict, list))}}
        if path.name.startswith('preview-selection') or 'selectedVariantID' in data:
            kind = 'preview-selection'
            summary.update({k: data.get(k) for k in ('selectedVariantID', 'starredVariantIDs', 'notesByVariant')})
        elif data.get('schema') == 'visual-traceback/v1':
            kind = 'visual-traceback/v1'
            summary.update({'findings': data.get('findings', []), 'rendered_evidence': data.get('rendered_evidence', [])})
        elif data.get('schema') == 'skill-eval-cases/v1' or 'active_cases' in data:
            kind = data.get('schema') or 'defect-cases/index'
            summary['active_cases'] = (
                data.get('active_cases', []) if getattr(args, 'full', False)
                else _compact_case_metadata(data.get('active_cases', []))
            )
            summary['active_case_count'] = len(data.get('active_cases', [])) if isinstance(data.get('active_cases'), list) else 0
    else:
        summary = {'type': type(data).__name__, 'count': len(data) if isinstance(data, list) else 1}
    result = {'ok': True, 'mode': 'soft_advisory', 'artifact_kind': kind, 'summary': summary}
    if getattr(args, 'full', False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(shared.compact_json_dumps(result, max_bytes=16000))
    return 0


def build_parser(*, flag_targets: bool = False) -> argparse.ArgumentParser:
    common = SelfDisclosingArgumentParser(add_help=False)
    common.add_argument("--cases-file", default=str(DEFAULT_CASES))
    common.add_argument("--taxonomy", default=str(DEFAULT_TAXONOMY))
    common.add_argument("--json", action="store_true", help="Emit JSON output (default)")
    common.add_argument("--summary", action="store_true", default=argparse.SUPPRESS, help="Emit bounded JSON output")
    common.add_argument("--compact", action="store_true", default=argparse.SUPPRESS, help="Alias for --summary")
    parser = SelfDisclosingArgumentParser(description=__doc__, parents=[common])
    parser.add_argument("--check-whitespace-ratio", dest="top_whitespace_path", nargs="*", action="extend", default=None, metavar="PNG_OR_DIR")
    parser.add_argument("--check-visual-occlusion", dest="top_visual_occlusion", nargs="*", action="extend", default=None, metavar="PNG_OR_DIR")
    parser.add_argument("--path", "--dir", dest="top_path_alias", nargs="+", action="extend", default=None, metavar="PATH")
    parser.add_argument("--max-dead-space", "--max-ratio", dest="top_max_dead_space", type=float, default=None)
    parser.add_argument("--persona", dest="top_persona", default=None, help="Tier 2 Product Persona scope (compact|default|breathing)")
    parser.add_argument("--dimensions", "--dimension", dest="top_dimensions", default="")
    parser.add_argument("--container", "--containers", dest="top_container", default=None)
    parser.add_argument("--audit-geometry", dest="top_geometry_path", default=None, metavar="GEOMETRY_JSON")
    parser.add_argument("--check-section-interactivity", dest="top_interactivity_path", nargs="*", action="extend", default=None, metavar="SWIFT_OR_DIR")
    parser.add_argument("--audit-code", dest="top_audit_code", nargs="*", action="extend", default=None, metavar="PATH")
    parser.add_argument("--paths", "--files", dest="top_extra_paths", nargs="+", action="extend", default=None, metavar="PATH")
    parser.add_argument("--root", dest="top_root_dir", default=None)
    parser.add_argument("--ui-path", dest="top_ui_path", default=None)
    parser.add_argument("--spec-file", "--spec", dest="top_spec_files_list", nargs="+", action="extend", default=None, metavar="SPEC_MD")
    parser.add_argument("--audit-spec", dest="top_audit_spec", nargs="*", action="extend", default=None, metavar="SPEC_MD")
    parser.add_argument("--strict-spec-gaps", dest="top_strict_spec_gaps", action="store_true")
    parser.add_argument("--saber-gates", "--saber", "--strict-saber", dest="top_saber_gates", action="store_true")
    parser.add_argument("--skip-layer2-native-demo", dest="top_skip_layer2_native_demo", action="store_true")
    parser.add_argument("--snippet", dest="top_snippet", default=None)
    parser.add_argument("--lookup-defect", dest="top_lookup_defect", default=None, metavar="KEYWORD")
    parser.add_argument("--inspect-json", dest="top_inspect_json", nargs="?", const="__PATH_REQUIRED__", default=None, metavar="JSON_PATH")
    parser.add_argument("--route", dest="top_route", action="store_true")
    parser.add_argument("--flow-map", dest="top_flow_map", action="store_true")
    parser.add_argument("--collision-threshold", type=float, default=2.0)
    parser.add_argument("--platform", "--surface", dest="top_platform", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    parser.add_argument("--full", "--verbose", dest="top_full", action="store_true", help="Emit the uncompacted payload")
    parser.add_argument("--inspect-worktrees", dest="top_inspect_worktrees", nargs="?", const="__PATH_REQUIRED__",
                        default=None, metavar="REPO_OR_DIR", help="Read-only git worktree fact collector")
    if flag_targets:
        parser.add_argument("top_positional_paths", nargs="*", metavar="PATH")
        parser.set_defaults(command=None)
        return parser
    sub = parser.add_subparsers(dest="command", required=False)

    fmap = sub.add_parser("flow-map", parents=[common])
    fmap.add_argument("--skip-layer2-native-demo", action="store_true", help="Bypass Layer 2 iOS Native PreviewHostKit/#Preview demo when Layer 1 -> Layer 3 conversion is sufficient")
    inspect = sub.add_parser("inspect-json", parents=[common], help="Read-only JSON fact collector; never certifies evidence")
    inspect.add_argument("inspect_path", nargs="*", metavar="JSON_PATH")
    inspect.add_argument("--path", "--dir", dest="inspect_path_flag", nargs="+", action="extend", default=None, metavar="JSON_PATH")
    inspect.add_argument("--full", "--verbose", dest="full", action="store_true", help="Emit the uncompacted payload")
    route = sub.add_parser("route", parents=[common])
    route.add_argument("--platform", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    route.add_argument("--dimensions", "--dimension", default="")
    route.add_argument("--container", "--containers", default=None)
    route.add_argument("--persona", default=None, help="Tier 2 Product Persona scope (compact|default|breathing)")
    route.add_argument("--archetype", default=None, help="Alias for --persona / style archetype hint")
    route.add_argument("--surface", default=None, help="Platform alias; with --platform, may be a UI surface hint")
    route.add_argument("--path", default=None, help="Optional target source path hint")
    route.add_argument("--skip-layer2-native-demo", action="store_true", help="Bypass Layer 2 iOS Native PreviewHostKit/#Preview demo when Layer 1 -> Layer 3 conversion is sufficient")
    route.add_argument("--full", "--verbose", dest="full", action="store_true", help="Emit the uncompacted payload")

    audit = sub.add_parser(
        "audit-code",
        aliases=["audit-swift", "check-code", "audit"],
        parents=[common],
        help="Scan Swift/Web source against active defect cases and instructional clutter",
    )
    audit.add_argument("positional_paths", nargs="*", default=[], metavar="PATH")
    audit.add_argument("--platform", "--surface", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    audit.add_argument("--path", "--paths", "--files", "--dir", dest="path", nargs="+", action="extend", default=None)
    audit.add_argument("--root", dest="root_dir", default=None)
    audit.add_argument("--ui-path", dest="ui_path", default=None)
    audit.add_argument("--snippet", default=None)
    audit.add_argument("--spec-file", "--spec", dest="spec_files_list", action="append", default=None, metavar="SPEC_MD")
    audit.add_argument("--check-whitespace-ratio", default=None, metavar="PNG_OR_DIR")
    audit.add_argument("--max-dead-space", "--max-ratio", dest="max_dead_space", type=float, default=None)
    audit.add_argument("--persona", default=None)
    audit.add_argument("--audit-geometry", default=None, metavar="GEOMETRY_JSON")
    audit.add_argument("--collision-threshold", type=float, default=2.0)

    spec_audit = sub.add_parser("audit-spec", parents=[common], help="Audit design.md/spec.md for subtractive Negative DOM/View Assertions and concrete Obsolete Test Manifest")
    spec_audit.add_argument("positional_specs", nargs="*", default=[], metavar="SPEC_MD")
    spec_audit.add_argument("--spec-file", "--spec", "--file", "--path", "--dir", dest="spec_files_list", nargs="+", action="extend", default=None, metavar="SPEC_MD")
    spec_audit.add_argument("--strict-spec-gaps", action="store_true", help="Fail when pre-implementation [SPEC_GAP] warnings are present")
    spec_audit.add_argument("--saber-gates", "--saber", "--strict-saber", dest="saber_gates", action="store_true", help="Enforce Saber 6-Dimension Dual-Track Verification (Hard Structural Gate vs Soft Ratio Advisory)")
    spec_audit.add_argument("--skip-layer2-native-demo", action="store_true", help="Bypass Layer 2 iOS Native PreviewHostKit/#Preview demo when Layer 1 -> Layer 3 conversion is sufficient")

    ws = sub.add_parser("check-whitespace-ratio", parents=[common], help="Reject full-viewport screenshots with excessive bottom contiguous dead space")
    ws.add_argument("positional_paths", nargs="*", default=[], metavar="PNG_OR_DIR")
    ws.add_argument("--platform", "--surface", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    ws.add_argument("--path", "--dir", "--file", "--image", "--png-or-dir", "--check-whitespace-ratio", dest="path", nargs="+", action="extend", default=None, metavar="PNG_OR_DIR")
    ws.add_argument("--max-dead-space", "--max-ratio", dest="max_dead_space", type=float, default=None)
    ws.add_argument("--persona", default=None, help="Context-scoped Tier 2 persona: compact (0.25), default (0.40), breathing (0.55 + >=0.12 advisory)")

    occlusion = sub.add_parser("check-visual-occlusion", parents=[common], help="Reject screenshot or geometry evidence with dock/header occlusion")
    occlusion.add_argument("positional_paths", nargs="*", default=[], metavar="PNG_OR_DIR")
    occlusion.add_argument("--path", "--dir", dest="path", nargs="+", action="extend", default=None, metavar="PNG_OR_DIR")
    occlusion.add_argument("--geometry-json", "--geometry", dest="geometry_json", action="append", default=None, metavar="GEOMETRY_JSON")

    vision = sub.add_parser("vision-audit", parents=[common], help="Fail-closed pixel defect audit for exported PNG screenshots")
    vision.add_argument("--dir", dest="directories", action="append", default=None, metavar="PNG_DIR")
    vision.add_argument("--image", dest="images", action="append", default=None, metavar="PNG")
    vision.add_argument("--platform", "--surface", choices=["desktop", "macos", "mobile", "ios", "web"], default="mobile")
    vision.add_argument("--platforms", dest="platforms", action="append", default=None, metavar="CSV", help="Cross-platform Worst-of-Platforms list (e.g. mobile,desktop)")
    vision.add_argument("--platform-dir", dest="platform_dirs", action="append", default=None, metavar="PLATFORM=DIR", help="Per-platform screenshot directory for Worst-of-Platforms")
    vision.add_argument("--out", default=None, metavar="REPORT_JSON")
    vision.add_argument("--mock-response", default=None, metavar="JSON_FILE")
    vision.add_argument("--provider", choices=["auto", "openai", "magpie"], default="auto")
    vision.add_argument("--full", "--verbose", dest="full", action="store_true", help="Emit the uncompacted payload")

    geom = sub.add_parser("audit-geometry", parents=[common], help="Audit subtree leaf AABB collisions (>2pt^2 -> GEOM_TEXT_COLLISION) and layout bounds")
    geom.add_argument("positional_paths", nargs="*", default=[], metavar="GEOMETRY_JSON")
    geom.add_argument("--path", "--file", "--audit-geometry", dest="path", action="append", default=None, metavar="GEOMETRY_JSON")
    geom.add_argument("--platform", "--surface", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    geom.add_argument("--collision-threshold", type=float, default=2.0)

    interactivity = sub.add_parser("check-section-interactivity", parents=[common], help="Reject static SwiftUI section/preview placeholders")
    interactivity.add_argument("positional_paths", nargs="*", default=[], metavar="SWIFT_OR_DIR")
    interactivity.add_argument("--path", "--file", "--dir", dest="interactivity_path", nargs="+", action="extend", default=None, metavar="SWIFT_OR_DIR")
    interactivity.add_argument("--snippet", default=None)

    lookup = sub.add_parser("lookup-defect", parents=[common], help="Query the deterministic defect-case index")
    lookup.add_argument("positional_query", nargs="*", default=[], metavar="KEYWORD")
    lookup.add_argument("--query", "--keyword", dest="query", default=None)
    lookup.set_defaults(lookup_defect=None)

    gate = sub.add_parser("jev-gate", parents=[common], help="Fail-closed structural and Jev truth-table gate")
    gate.add_argument("--platform", "--surface", choices=["desktop", "macos", "mobile", "ios", "web"], default=None)
    gate.add_argument("--stage", choices=["gallery", "spec", "traceback"], required=True)
    gate.add_argument("--gallery-dir", "--dir", dest="gallery_dir", default=None)
    gate.add_argument("--spec-file", "--spec", "--file", dest="spec_file", default=None)
    gate.add_argument("--no-jev", action="store_true")
    gate.add_argument("--mock-jev-json")
    gate.add_argument("--jev-url", default="http://127.0.0.1:19823/v1/systemone")
    gate.add_argument("--jev-timeout", type=float, default=1.5)

    reg = sub.add_parser("register-case", parents=[common])
    reg.add_argument("--id", default="auto", help="Case ID (e.g. DC-005) or 'auto' to assign the next sequential DC-00N")
    reg.add_argument("--auto-id", action="store_true", help="Automatically assign the next sequential DC-00N ID")
    reg.add_argument("--title", required=True)
    reg.add_argument("--platforms", default="desktop,mobile")
    reg.add_argument("--dimensions", default="")
    reg.add_argument("--containers", default="")
    reg.add_argument("--symptom", required=True)
    reg.add_argument("--fix-rule", required=True)
    reg.add_argument("--forbidden-regex", default=None)
    worktrees = sub.add_parser("inspect-worktrees", parents=[common], help="Read-only git worktree fact collector")
    worktrees.add_argument("worktree_target", nargs="?", metavar="REPO_OR_DIR")
    worktrees.add_argument("--repo", "--path", "--dir", dest="worktree_path", default=None, metavar="REPO_OR_DIR")
    return parser


def _merge_targets(*values) -> list[str]:
    targets: list[str] = []
    for value in values:
        if isinstance(value, list):
            targets.extend(str(item) for item in value if item)
        elif value:
            targets.append(str(value))
    return targets


def _summary_requested(args: argparse.Namespace) -> bool:
    return bool(
        getattr(args, "summary", False)
        or getattr(args, "compact", False)
        or getattr(args, "top_summary", False)
    )


def _invoke_bounded(command, args: argparse.Namespace) -> int:
    if not _summary_requested(args):
        return command(args)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = command(args)
    text = output.getvalue()
    if not text:
        return status
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        print(text, end="")
    else:
        print(shared.compact_json_dumps(payload, max_bytes=20000))
    return status


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    # Flag-mode targets may straddle options; argparse cannot intermix subparsers.
    selectors = {'--audit-code', '--audit-spec', '--check-section-interactivity', '--check-whitespace-ratio',
                 '--check-visual-occlusion', '--inspect-worktrees'}
    flag_index = next((i for i, arg in enumerate(raw_argv) if arg.split('=', 1)[0] in selectors), None)
    subcommands = {'flow-map', 'inspect-json', 'inspect-worktrees', 'route', 'audit-code', 'audit-swift', 'check-code', 'audit',
                   'audit-spec', 'check-whitespace-ratio', 'check-visual-occlusion', 'audit-geometry', 'check-section-interactivity',
                   'lookup-defect', 'vision-audit', 'jev-gate', 'register-case'}
    flag_targets = flag_index is not None and not any(arg in subcommands for arg in raw_argv[:flag_index])
    parser = build_parser(flag_targets=flag_targets)
    if "--audit-spec" in raw_argv:
        for flag in ("--strict-spec-gaps", "--saber-gates", "--saber", "--strict-saber", "--skip-layer2-native-demo"):
            if flag in raw_argv:
                audit_index = raw_argv.index("--audit-spec")
                f_index = raw_argv.index(flag)
                if f_index == audit_index + 1:
                    raw_argv[f_index], raw_argv[audit_index] = raw_argv[audit_index], raw_argv[f_index]
    args = parser.parse_intermixed_args(raw_argv) if flag_targets else parser.parse_args(raw_argv)
    platform = getattr(args, "platform", None) or getattr(args, "top_platform", None)
    if args.command == "route" and getattr(args, "surface", None) and not platform:
        if args.surface not in {"ios", "macos", "mobile", "desktop", "web"}:
            parser.error("--surface UI hints require --platform; otherwise use ios|macos|mobile|desktop|web")
        platform = args.surface
    args.platform = _normalize_platform(platform or "desktop")

    if args.command == "inspect-worktrees" or getattr(args, "top_inspect_worktrees", None) is not None:
        targets = _merge_targets(
            getattr(args, "worktree_target", None),
            getattr(args, "worktree_path", None),
            None if getattr(args, "top_inspect_worktrees", None) == "__PATH_REQUIRED__" else getattr(args, "top_inspect_worktrees", None),
            getattr(args, "top_path_alias", None),
            getattr(args, "top_positional_paths", None),
        )
        if len(targets) > 1:
            parser.error("inspect-worktrees accepts at most one REPO_OR_DIR")
        args.worktree_path = targets[0] if targets else None
        return _invoke_bounded(command_inspect_worktrees, args)
    if args.command == "inspect-json" or args.top_inspect_json is not None:
        targets = _merge_targets(
            getattr(args, "inspect_path", None), getattr(args, "inspect_path_flag", None),
            None if args.top_inspect_json == "__PATH_REQUIRED__" else args.top_inspect_json,
            getattr(args, "top_path_alias", None),
        )
        if not targets:
            parser.error("inspect-json requires a JSON_PATH or --path/--dir JSON_PATH")
        if len(targets) > 1:
            parser.error("inspect-json accepts exactly one JSON_PATH")
        args.inspect_path = targets[0]
        if not hasattr(args, "full"):
            args.full = bool(getattr(args, "top_full", False))
        return _invoke_bounded(command_inspect_json, args)
    if args.command == "flow-map" or args.top_flow_map:
        args.skip_layer2_native_demo = bool(getattr(args, "skip_layer2_native_demo", False) or getattr(args, "top_skip_layer2_native_demo", False))
        return _invoke_bounded(route.command_flow_map, args)
    if args.command == "route" or args.top_route:
        if args.command != "route":
            args.dimensions = getattr(args, "top_dimensions", "")
            args.container = getattr(args, "top_container", None)
            args.persona = getattr(args, "top_persona", None)
            args.full = bool(getattr(args, "top_full", False))
        args.skip_layer2_native_demo = bool(getattr(args, "skip_layer2_native_demo", False) or getattr(args, "top_skip_layer2_native_demo", False))
        return _invoke_bounded(route.command_route, args)

    if args.command in {"audit-code", "audit-swift", "check-code", "audit"}:
        args.path = _merge_targets(getattr(args, "path", None), getattr(args, "top_path_alias", None), getattr(args, "top_extra_paths", None))
        args.positional_paths = _merge_targets(getattr(args, "positional_paths", None))
        args.root_dir = getattr(args, "root_dir", None) or getattr(args, "top_root_dir", None)
        args.ui_path = getattr(args, "ui_path", None) or getattr(args, "top_ui_path", None)
        args.spec_files_list = _merge_targets(getattr(args, "spec_files_list", None), getattr(args, "top_spec_files_list", None))
        args.snippet = getattr(args, "snippet", None) or getattr(args, "top_snippet", None)
        args.max_dead_space = getattr(args, "max_dead_space", None) or getattr(args, "top_max_dead_space", None)
        args.persona = getattr(args, "persona", None) or getattr(args, "top_persona", None)
        return _invoke_bounded(command_audit_code, args)
    if args.command == "audit-spec":
        args.spec_files_list = _merge_targets(getattr(args, "spec_files_list", None), getattr(args, "top_path_alias", None), getattr(args, "top_spec_files_list", None))
        args.positional_specs = _merge_targets(getattr(args, "positional_specs", None))
        args.strict_spec_gaps = bool(getattr(args, "strict_spec_gaps", False) or getattr(args, "top_strict_spec_gaps", False))
        args.saber_gates = bool(getattr(args, "saber_gates", False) or getattr(args, "top_saber_gates", False))
        args.skip_layer2_native_demo = bool(getattr(args, "skip_layer2_native_demo", False) or getattr(args, "top_skip_layer2_native_demo", False))
        return _invoke_bounded(command_audit_spec, args)
    if args.command == "check-whitespace-ratio":
        args.path = _merge_targets(getattr(args, "path", None), getattr(args, "top_path_alias", None))
        args.positional_paths = _merge_targets(getattr(args, "positional_paths", None))
        args.max_dead_space = getattr(args, "max_dead_space", None) or getattr(args, "top_max_dead_space", None)
        args.persona = getattr(args, "persona", None) or getattr(args, "top_persona", None)
        return _invoke_bounded(command_check_whitespace_ratio, args)
    if args.command == "check-visual-occlusion":
        args.path = _merge_targets(getattr(args, 'path', None), getattr(args, 'positional_paths', None), getattr(args, 'top_path_alias', None))
        return _invoke_bounded(command_check_visual_occlusion, args)
    if args.command == "audit-geometry":
        args.path = _merge_targets(getattr(args, "path", None), getattr(args, "top_path_alias", None))
        args.positional_paths = _merge_targets(getattr(args, "positional_paths", None))
        return _invoke_bounded(command_audit_geometry, args)
    if args.command == "check-section-interactivity":
        args.interactivity_path = _merge_targets(getattr(args, "interactivity_path", None), getattr(args, "top_path_alias", None))
        args.positional_paths = _merge_targets(getattr(args, "positional_paths", None))
        args.snippet = getattr(args, "snippet", None) or getattr(args, "top_snippet", None)
        return _invoke_bounded(command_check_section_interactivity, args)
    if args.command == "lookup-defect":
        return _invoke_bounded(command_lookup_defect, args)
    if args.command == "vision-audit":
        return _invoke_bounded(command_vision_audit, args)
    if args.command == "register-case":
        return _invoke_bounded(command_register_case, args)
    if args.command == "jev-gate":
        return _invoke_bounded(command_jev_gate, args)

    if args.top_audit_code is not None:
        args.path = _merge_targets(args.top_audit_code, getattr(args, "top_path_alias", None), getattr(args, "top_extra_paths", None), getattr(args, "top_positional_paths", None))
        args.positional_paths = []
        args.root_dir = getattr(args, "top_root_dir", None)
        args.ui_path = getattr(args, "top_ui_path", None)
        args.spec_files_list = _merge_targets(getattr(args, "top_spec_files_list", None))
        args.snippet = args.top_snippet
        ws_targets = _merge_targets(getattr(args, "top_whitespace_path", None))
        args.check_whitespace_ratio = ws_targets[0] if ws_targets else None
        args.max_dead_space = getattr(args, "top_max_dead_space", None)
        args.persona = getattr(args, "top_persona", None)
        args.audit_geometry = getattr(args, "top_geometry_path", None)
        args.platform = _normalize_platform(getattr(args, "top_platform", None) or "desktop")
        return _invoke_bounded(command_audit_code, args)
    if args.top_audit_spec is not None:
        args.spec_files_list = _merge_targets(args.top_audit_spec, getattr(args, "top_path_alias", None), getattr(args, "top_spec_files_list", None), getattr(args, "top_positional_paths", None))
        args.positional_specs = []
        args.strict_spec_gaps = bool(getattr(args, "top_strict_spec_gaps", False))
        args.saber_gates = bool(getattr(args, "top_saber_gates", False))
        args.skip_layer2_native_demo = bool(getattr(args, "top_skip_layer2_native_demo", False))
        return _invoke_bounded(command_audit_spec, args)
    if args.top_interactivity_path is not None:
        args.interactivity_path = _merge_targets(args.top_interactivity_path, args.top_path_alias, getattr(args, "top_positional_paths", None))
        args.positional_paths = []
        args.snippet = args.top_snippet
        return _invoke_bounded(command_check_section_interactivity, args)
    if args.top_lookup_defect is not None:
        args.lookup_defect = args.top_lookup_defect
        args.query = None
        args.positional_query = []
        return _invoke_bounded(command_lookup_defect, args)
    if args.top_visual_occlusion is not None:
        args.path = _merge_targets(args.top_visual_occlusion, args.top_path_alias, getattr(args, "top_positional_paths", None))
        args.positional_paths = []
        args.geometry_json = []
        return _invoke_bounded(command_check_visual_occlusion, args)
    if args.top_whitespace_path is not None or args.top_geometry_path:
        if args.top_whitespace_path is not None:
            args.path = _merge_targets(args.top_whitespace_path, args.top_path_alias, getattr(args, "top_positional_paths", None))
            if not args.path:
                parser.error("--check-whitespace-ratio requires a PNG_OR_DIR or --path/--dir PNG_OR_DIR")
            args.positional_paths = []
            args.persona = args.top_persona
            args.max_dead_space = args.top_max_dead_space
            return _invoke_bounded(command_check_whitespace_ratio, args)
        args.path = _merge_targets(args.top_geometry_path, getattr(args, "top_path_alias", None))
        args.positional_paths = []
        return _invoke_bounded(command_audit_geometry, args)
    parser.error("a subcommand or --route / --flow-map / --audit-code / --audit-spec / --check-whitespace-ratio / --check-visual-occlusion / --audit-geometry / --check-section-interactivity / --lookup-defect is required")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
