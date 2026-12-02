#!/usr/bin/env python3
"""Deterministic iOS architecture, SwiftData migration, test-contract, batch-refactor, capability-seam, and Apple Intelligence fallback auditor."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from arch_testing_core.capability_matrix import check_capability_matrix  # noqa: E402
from arch_testing_core.contracts import (  # noqa: E402
    check_navigation_acceptance,
    check_refactor_evidence,
    check_swiftdata_contract,
    check_test_contract,
    score_verify_assertions,
)

SKILL_DIR = Path(__file__).resolve().parents[1]

CARDS: tuple[dict[str, Any], ...] = (
    {
        "index": 10,
        "slug": "ios-architecture-navigation-migration",
        "concept_path": "knowledge-vault/concepts/ios-architecture-navigation-migration.md",
        "origin": "claude-code-apple-skills",
        "focus": "Pre-implementation admission/failure boundary, router state diagram before views/deep-links, macOS vs iOS navigation divergence, per-OS compile+runtime regression matrix, VoiceOver/Dynamic Type/keyboard/assistive-input acceptance",
        "rules": ["AT-001", "AT-002", "AT-011", "AT-014"],
    },
    {
        "index": 11,
        "slug": "swiftdata-persistence-and-migration",
        "concept_path": "knowledge-vault/concepts/swiftdata-persistence-and-migration.md",
        "origin": "claude-code-apple-skills",
        "focus": "Pre-change uniqueness/optionality/cycle/composition inventory, explicit @Relationship(deleteRule:), store-preserving retry recovery (ban deleteStore), per-version read+write migration fixtures",
        "rules": ["AT-003", "AT-004"],
    },
    {
        "index": 12,
        "slug": "test-contracts-and-regression-gates",
        "concept_path": "knowledge-vault/concepts/test-contracts-and-regression-gates.md",
        "origin": "claude-code-apple-skills",
        "focus": "Black-box behavior contracts, RED->minimal GREEN, Swift Testing @Test(arguments:) 5 boundary buckets & zip pairing, 1-Verify-1-Assertion anti-inflation, mutation/fault sensitivity",
        "rules": ["AT-005", "AT-006", "AT-012", "AT-013"],
    },
    {
        "index": 13,
        "slug": "refactor-review-and-skill-audit",
        "concept_path": "knowledge-vault/concepts/refactor-review-and-skill-audit.md",
        "origin": "dimillian-skills",
        "focus": "Bounded batch-refactor work packages (disjoint Owned Paths, DAG, verify commands), Simplify Review readability & pre/post performance baselines, skill deduplication & SDK authority",
        "rules": ["AT-007"],
    },
    {
        "index": 14,
        "slug": "feature-generators-and-apple-platform-integration",
        "concept_path": "knowledge-vault/concepts/feature-generators-and-apple-platform-integration.md",
        "origin": "claude-code-apple-skills",
        "focus": "CloudKit, Push, HKHealthStore (HealthKit), Deep Links, and Offline behind protocol seams with permission-denied, offline, and nil anti-fabrication sensor baseline guards",
        "rules": ["AT-008", "AT-009", "AT-015"],
    },
    {
        "index": 15,
        "slug": "apple-intelligence-and-special-platforms",
        "concept_path": "knowledge-vault/concepts/apple-intelligence-and-special-platforms.md",
        "origin": "claude-code-apple-skills",
        "focus": "Apple Intelligence, Core ML, and 5-platform (Touch/Pointer/Watch/Spatial) capability matrix, task recovery policy, >=1 unsupported->fallback->recovery test evidence, SDK authority",
        "rules": ["AT-010"],
    },
)


def _split_top_level_commas(expr: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_str: str | None = None
    escaped = False
    start = 0
    for idx, ch in enumerate(expr):
        if in_str is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in {'"', "'"}:
            in_str = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(expr[start:idx].strip())
            start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_test_blocks(source: str) -> list[tuple[int, str, str, str]]:
    """Return (line_no, func_name, attr_header, body) for XCTest `func test...` or Swift Testing `@Test... func ...`."""
    blocks: list[tuple[int, str, str, str]] = []
    pattern = re.compile(
        r"(?:(@Test(?:\s*\((?:[^()\"']|\"(?:\\.|[^\"\\])*\"|\([^()]*\))*\))?)\s+)?func\s+([A-Za-z0-9_]+)\s*\([^)]*\)\s*(?:async\s*)?(?:throws\s*)?\{"
    )
    offsets = [0]
    for ln in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(ln))

    def line_of(pos: int) -> int:
        lo, hi = 0, len(offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if offsets[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    for m in pattern.finditer(source):
        attr = m.group(1) or ""
        name = m.group(2)
        if not (name.startswith("test") or attr.startswith("@Test")):
            continue
        brace = source.find("{", m.start())
        if brace == -1:
            continue
        depth = 0
        idx = brace
        while idx < len(source):
            if source[idx] == "{":
                depth += 1
            elif source[idx] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append((line_of(m.start()), name, attr, source[brace : idx + 1]))
                    break
            idx += 1
    return blocks


def audit_source(source: str, label: str = "<snippet>") -> list[dict[str, Any]]:
    lines = source.splitlines()
    findings: list[dict[str, Any]] = []

    def add(rule_id: str, card_slug: str, severity: str, line_no: int, title: str, remediation: str) -> None:
        findings.append(
            {
                "file": label,
                "line": line_no,
                "rule_id": rule_id,
                "card_slug": card_slug,
                "severity": severity,
                "title": title,
                "remediation": remediation,
            }
        )

    for idx, raw_line in enumerate(lines, start=1):
        line = raw_line.split("//", 1)[0]
        if re.search(r"\bNavigationView\s*\{", line):
            add(
                "AT-001",
                "ios-architecture-navigation-migration",
                "high",
                idx,
                "Deprecated NavigationView prevents state-driven path & deep-link routing",
                "Migrate to `NavigationStack(path:)` or `NavigationSplitView` backed by an explicit value-type route state.",
            )
        if re.search(r"\bButton\s*\{[^}]*\}\s*label:\s*\{\s*Image\s*\(\s*systemName:", line) and "accessibilityLabel" not in source:
            add(
                "AT-002",
                "ios-architecture-navigation-migration",
                "medium",
                idx,
                "Icon-only Button without `.accessibilityLabel` breaks VoiceOver navigation",
                "Attach a localized `.accessibilityLabel(...)` describing the action intent.",
            )
        if "@Relationship" in line and "deleteRule:" not in line:
            add(
                "AT-003",
                "swiftdata-persistence-and-migration",
                "high",
                idx,
                "SwiftData `@Relationship` declared without explicit `deleteRule:`",
                "Specify `deleteRule:` (`.cascade`, `.nullify`, `.deny`) explicitly and cover deletion invariants in schema migration tests.",
            )
        if re.search(r"\btry!\s+ModelContainer\b", line):
            add(
                "AT-004",
                "swiftdata-persistence-and-migration",
                "high",
                idx,
                "Unconditional `try! ModelContainer` crashes user launches on store corruption or schema drift",
                "Catch `ModelContainer` initialization errors, preserve the existing user store, run `SchemaMigrationPlan`, and present a recoverable user error state.",
            )
        if re.search(r"\b(?:deleteStore|destroyPersistentStore)\b", line) or (
            re.search(r"FileManager\.default\.removeItem\s*\(", line)
            and re.search(r"(?:store|sqlite|ModelContainer|ModelConfiguration|persistence)", source, re.IGNORECASE)
        ):
            add(
                "AT-004",
                "swiftdata-persistence-and-migration",
                "high",
                idx,
                "Destructive `deleteStore` / `removeItem` used on persistence store path instead of store-preserving recovery",
                "Never delete user databases as automatic migration/open recovery; preserve the old store, surface a visible error state, and use a controlled retry state machine.",
            )
        if (
            re.search(r"\b(?:CKContainer\.default\s*\(\s*\)|UNUserNotificationCenter\.current\s*\(\s*\)|HKHealthStore\s*\(\s*\))", line)
            and "protocol " not in source
        ):
            add(
                "AT-008",
                "feature-generators-and-apple-platform-integration",
                "medium",
                idx,
                "Direct system capability singleton/store (`CKContainer` / `UNUserNotificationCenter` / `HKHealthStore`) without protocol seam",
                "Wrap CloudKit, Push Notifications, and HealthKit (`HKHealthStore`) behind an injected protocol adapter with deterministic permission-denied, offline, and missing-sample test doubles.",
            )
        if re.search(
            r"(?:\b(?:hrv\w*|heartRate\w*|restingHR\w*|sleep\w*|baseline\w*|vo2\w*|spo2\w*|cadence\w*|power\w*|sensor\w*|sample\w*)\b[^;\n]*\?\?\s*0(?:\.0)?\b)|(?:\bisFinite\s*\?[^:\n]+:\s*0(?:\.0)?\b)|(?:\bisNaN\s*\?\s*0(?:\.0)?\s*:)",
            line,
            re.IGNORECASE,
        ):
            add(
                "AT-015",
                "feature-generators-and-apple-platform-integration",
                "high",
                idx,
                "Sensor/HealthKit missing sample or non-finite baseline coerced to fake `0` / `0.0` reading",
                "Return explicit `nil` (`Optional`) or a typed `.insufficientBaseline` / `.noData` state when sensor baselines, `NaN`, or `!isFinite` values occur—never fabricate `0` readings.",
            )
        if (
            re.search(r"\.navigationDestination\s*\(\s*for\s*:", line)
            and "accessibilityIdentifier" not in source
        ):
            add(
                "AT-014",
                "ios-architecture-navigation-migration",
                "medium",
                idx,
                "Core `.navigationDestination(for:)` target lacks stable `.accessibilityIdentifier` hook",
                "Attach deterministic `.accessibilityIdentifier(...)` hooks to primary navigation destinations so accessibility-tree evaluators can assert transitions without coordinate taps.",
            )
        if re.search(r"\b(?:LanguageModelSession|SystemLanguageModel|VNCoreMLRequest)\b", line) and not re.search(
            r"(?:#available\b|\b(?:isAvailable|availability|fallback)\b)", source
        ):
            add(
                "AT-010",
                "apple-intelligence-and-special-platforms",
                "high",
                idx,
                "Apple Intelligence / Core ML invoked without availability check and non-AI fallback",
                "Gate with `#available` + runtime model `availability` check and provide a deterministic fallback path for unsupported devices.",
            )

    for line_no, func_name, attr_header, body in _extract_test_blocks(source):
        if not re.search(r"(?:\b(?:XCTAssert\w*|XCTFail|XCTUnwrap|withKnownIssue)\b|#(?:expect|require)\b)", body):
            add(
                "AT-005",
                "test-contracts-and-regression-gates",
                "high",
                line_no,
                f"Test `{func_name}` contains no behavioral assertion (`#expect` / `XCTAssert*`)",
                "Assert observable outputs, state transitions, or thrown error contracts rather than executing assertionless smoke calls.",
            )
        if re.search(r"\b(?:Task\.sleep|Thread\.sleep|usleep)\s*\(", body):
            add(
                "AT-006",
                "test-contracts-and-regression-gates",
                "medium",
                line_no,
                f"Test `{func_name}` relies on wall-clock sleep synchronization",
                "Inject a deterministic `Clock` / scheduler or await explicit `confirmation` / `XCTestExpectation` signals.",
            )
        if attr_header.startswith("@Test") and "arguments:" not in attr_header:
            if re.search(r"\bfor\s+[A-Za-z0-9_(),\s]+\s+in\s+[^{]+\{[\s\S]*?#(?:expect|require)\b", body):
                add(
                    "AT-012",
                    "test-contracts-and-regression-gates",
                    "high",
                    line_no,
                    f"Imperative `for ... in` assertion loop inside `@Test func {func_name}` swallows per-sample diagnostics",
                    "Hoist the boundary dataset into `@Test(arguments: cases)` (covering normal, empty, extreme, invalid, regression) and conform custom sample types to `CustomTestStringConvertible`.",
                )
        if "arguments:" in attr_header:
            arg_idx = attr_header.find("arguments:")
            tail_expr = attr_header[arg_idx + len("arguments:") :].strip()
            if tail_expr.endswith(")"):
                tail_expr = tail_expr[:-1].strip()
            arg_parts = _split_top_level_commas(tail_expr)
            non_trait_collections = [p for p in arg_parts if p and not p.startswith(".")]
            has_zip = any(p.startswith("zip(") or " zip(" in p for p in non_trait_collections)
            has_scale_budget = ".timeLimit(" in attr_header or "SCALE_BUDGET" in source
            if len(non_trait_collections) >= 2 and not has_zip and not has_scale_budget:
                add(
                    "AT-013",
                    "test-contracts-and-regression-gates",
                    "high",
                    line_no,
                    f"Unbounded multi-collection Cartesian product in `@Test(arguments:)` on `{func_name}` (`M × N` explosion)",
                    "Use `@Test(arguments: zip(a, b))` when 1-to-1 sample pairing is intended, or declare an explicit `.timeLimit(...)` / `// SCALE_BUDGET:` trait when full Cartesian coverage is required.",
                )

    uncommented_lines = [raw.split("//", 1)[0] for raw in lines]
    uncommented = "\n".join(uncommented_lines)
    dock_line = 0
    for idx, line in enumerate(uncommented_lines, start=1):
        if re.search(
            r"\b(?:bottomCapsule\w*|floatingCapsule\w*|floatingDock\w*|bottomDock\w*|FinAppRootShell)\b",
            line,
        ):
            dock_line = idx
            break
    if dock_line == 0:
        for idx, line in enumerate(uncommented_lines, start=1):
            window = "\n".join(uncommented_lines[max(0, idx - 4) : min(len(uncommented_lines), idx + 4)])
            if (
                re.search(r"\b(?:safeAreaInset\s*\(\s*edge\s*:\s*\.bottom|overlay\s*\(\s*alignment\s*:\s*\.bottom)\b", line)
                and re.search(r"\b(?:Capsule|glassEffect|GlassEffectContainer|dock|Tab)\b", window, re.IGNORECASE)
            ):
                dock_line = idx
                break
    if dock_line == 0:
        is_root_shell = bool(re.search(r"\b(?:RootShell|AppRoot|MainShell|RootNavigation)\w*\s*:\s*View\b", uncommented))
        if is_root_shell:
            for idx, line in enumerate(uncommented_lines, start=1):
                if re.search(r"\bTabView\b", line):
                    dock_line = idx
                    break

    if dock_line > 0:
        has_platform_split = bool(re.search(r"#if\s+os\s*\(\s*(?:macOS|iOS)\s*\)", uncommented))
        has_macos_desktop_nav = bool(
            re.search(r"\b(?:NavigationSplitView|ToolbarItem|CommandMenu|Commands)\b", uncommented)
            and re.search(r"\.keyboardShortcut\s*\(", uncommented)
        )
        macos_has_bottom_capsule = False
        active_os: str | None = None
        for line in uncommented_lines:
            stripped = line.strip()
            if re.match(r"^#if\s+os\s*\(\s*macOS\s*\)", stripped):
                active_os = "macOS"
            elif re.match(r"^#if\s+os\s*\(\s*iOS\s*\)", stripped):
                active_os = "iOS"
            elif re.match(r"^#elseif\s+os\s*\(\s*macOS\s*\)", stripped):
                active_os = "macOS"
            elif re.match(r"^#elseif\s+os\s*\(\s*iOS\s*\)", stripped):
                active_os = "iOS"
            elif stripped.startswith("#else"):
                active_os = "macOS" if active_os == "iOS" else ("iOS" if active_os == "macOS" else None)
            elif stripped.startswith("#endif"):
                active_os = None
            elif active_os == "macOS" and re.search(
                r"\b(?:bottomCapsule\w*|floatingCapsule\w*|floatingDock\w*|bottomDock\w*|safeAreaInset\s*\(\s*edge\s*:\s*\.bottom)\b",
                line,
            ):
                macos_has_bottom_capsule = True

        ios_only_guard = has_platform_split and not bool(re.search(r"os\s*\(\s*macOS\s*\)|#else\b", uncommented))
        if macos_has_bottom_capsule or (not ios_only_guard and (not has_platform_split or not has_macos_desktop_nav)):
            add(
                "AT-011",
                "ios-architecture-navigation-migration",
                "high",
                dock_line,
                "macos_ios_navigation_not_diverged: Cross-platform root/bottom-dock navigation lacks macOS vs iOS divergence (`#if os(macOS)` / `#if os(iOS)`)",
                "Split root navigation chrome by platform: iOS uses bottom floating glass capsule dock / bottom `TabView` + single-column `NavigationStack`; macOS uses `NavigationSplitView` or top Commander `ToolbarItem` + multi-column layout + `⌘1..⌘4` `.keyboardShortcut` with zero bottom mobile capsule dock.",
            )

    return findings


def _probe_arch_rule_fires(rule_id: str) -> bool:
    source_probes = {
        "AT-001": "struct V: View { var body: some View { NavigationView { Text(\"x\") } } }",
        "AT-002": "struct V: View { var body: some View { Button { } label: { Image(systemName: \"gear\") } } }",
        "AT-003": "@Model final class Folder { @Relationship var items: [Item] = [] }",
        "AT-004": "func boot() { _ = try! ModelContainer(for: Folder.self) }",
        "AT-005": "@Test func empty() { let x = 1; _ = x }",
        "AT-006": "@Test func sleepy() async throws { #expect(true); try await Task.sleep(for: .milliseconds(10)) }",
        "AT-008": "func sync() { _ = HKHealthStore() }",
        "AT-010": "func ask() { _ = LanguageModelSession() }",
        "AT-011": "struct AppRootShell: View { var body: some View { NavigationStack { Content() }.overlay(alignment: .bottom) { Capsule().glassEffect() } } }",
        "AT-012": "@Test func loopEval() { for sample in [1, 2] { #expect(sample > 0) } }",
        "AT-013": "@Test(arguments: [1, 2], [3, 4]) func cartesian(a: Int, b: Int) { #expect(a + b > 0) }",
        "AT-014": "struct Nav: View { var body: some View { NavigationStack { Text(\"Home\").navigationDestination(for: Int.self) { Text(\"\\($0)\") } } } }",
        "AT-015": "func calc() -> Double { let hrvBaseline: Double? = nil; return hrvBaseline ?? 0.0 }",
    }
    if rule_id in source_probes:
        return rule_id in {item["rule_id"] for item in audit_source(source_probes[rule_id])}
    matrix_report = check_capability_matrix(
        {
            "capabilities": [
                {
                    "name": "ai",
                    "availability_checked": False,
                    "fallback_mode": None,
                    "permission_denied_handled": False,
                    "offline_or_timeout_budget_ms": 0,
                    "memory_budget_mb": 0,
                }
            ],
            "work_packages": [
                {"id": "WP1", "owned_paths": ["Sources/Core"], "verify_cmd": "swift test"},
                {"id": "WP2", "owned_paths": ["Sources/Core/Sub"], "verify_cmd": "swift test"},
            ],
        }
    )
    return rule_id in {item["rule_id"] for item in matrix_report["violations"]}


def check_card_coverage() -> dict[str, Any]:
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    ref_md = (SKILL_DIR / "references" / "architecture-data-testing-cards.md").read_text(encoding="utf-8")

    missing: list[str] = []
    covered: list[dict[str, Any]] = []
    for card in CARDS:
        slug = card["slug"]
        in_skill = f"{slug}.md" in skill_md
        in_ref = card["concept_path"] in ref_md
        live_rules = all(_probe_arch_rule_fires(rule) for rule in card["rules"])
        ok = in_skill and in_ref and live_rules
        if not ok:
            missing.append(slug)
        covered.append(
            {
                "slug": slug,
                "concept_path": card["concept_path"],
                "in_skill_md": in_skill,
                "in_reference_md": in_ref,
                "in_script_rules": live_rules,
                "rules": card["rules"],
                "covered": ok,
            }
        )
    return {
        "ok": len(missing) == 0,
        "skill": "ios-architecture-testing",
        "expected_cards": len(CARDS),
        "covered_cards": sum(1 for item in covered if item["covered"]),
        "missing_cards": missing,
        "cards": covered,
    }


REFERENCE_PATH = "skills/ios-architecture-testing/references/architecture-data-testing-cards.md"


class _SelfDisclosingArchTestingParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(
            f"error: {message}\n"
            "remediation: choose a supported subcommand or provide a valid source/matrix target.\n"
            f"Reference: {REFERENCE_PATH}",
            file=sys.stderr,
        )
        raise SystemExit(2)


def _with_default_command(argv: list[str]) -> list[str]:
    if not argv:
        return ["check-card-coverage"]

    commands = {
        "list-cards",
        "cards",
        "check-card-coverage",
        "coverage",
        "check-coverage",
        "audit-source",
        "audit",
        "scan",
        "check-source",
        "check-capability-matrix",
        "check-matrix",
        "matrix",
        "audit-matrix",
        "check-navigation-acceptance",
        "navigation-acceptance",
        "check-swiftdata-contract",
        "swiftdata-contract",
        "check-test-contract",
        "test-contract",
        "check-refactor-evidence",
        "refactor-evidence",
    }
    if argv[0] in commands:
        return argv

    matrix_flags = ("--matrix-json", "--matrix", "--spec-json", "--json-file")
    source_flags = ("--path", "--root", "--dir", "--source", "--file", "--snippet")
    if any(arg == flag or arg.startswith(f"{flag}=") for arg in argv for flag in matrix_flags):
        return ["check-capability-matrix", *argv]
    if any(arg == flag or arg.startswith(f"{flag}=") for arg in argv for flag in source_flags):
        return ["audit-source", *argv]
    if argv == ["--json"]:
        return ["check-card-coverage", *argv]
    if not argv[0].startswith("-"):
        return ["audit-source", *argv]
    return argv


def _runtime_error(error: str, remediation: str, **fields: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "skill": "ios-architecture-testing",
        **fields,
        "error": error,
        "remediation": remediation,
        "reference": REFERENCE_PATH,
    }


def _print_runtime_error(error: str, remediation: str, **fields: Any) -> int:
    print(json.dumps(_runtime_error(error, remediation, **fields)), file=sys.stderr)
    return 2


def _load_json_payload(raw_arg: str | None, *, label: str) -> tuple[dict[str, Any] | None, int]:
    if not raw_arg:
        return None, _print_runtime_error(
            f"invalid_{label}_json:no {label} supplied",
            f"provide JSON inline, via @path/path, or `-` for stdin.",
            violation_count=0,
            violations=[],
        )
    arg_str = raw_arg[1:] if raw_arg.startswith("@") and len(raw_arg) > 1 else raw_arg
    try:
        if arg_str == "-":
            raw = sys.stdin.read()
        elif not arg_str.lstrip().startswith(("{", "[")) and Path(arg_str).is_file():
            raw = Path(arg_str).read_text(encoding="utf-8")
        else:
            raw = arg_str
        parsed = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        return None, _print_runtime_error(
            f"invalid_{label}_json:{exc}",
            "provide valid inline JSON or a readable JSON file path.",
            violation_count=0,
            violations=[],
        )
    if not isinstance(parsed, dict):
        return None, _print_runtime_error(
            f"{label}_must_be_object",
            f"provide a JSON object for {label}.",
            violation_count=0,
            violations=[],
        )
    return parsed, 0


def _add_json_manifest_subparser(
    sub: Any,
    name: str,
    *,
    aliases: list[str],
    flag: str,
    help_text: str,
) -> None:
    p = sub.add_parser(name, aliases=aliases, help=help_text)
    p.add_argument(flag, "--manifest-json", "--manifest", "--json-file", dest="payload_json", help="Inline JSON string, @file/file path, or `-` for stdin.")
    p.add_argument("payload_arg", nargs="?", help="Inline JSON string or path to a JSON file.")
    p.add_argument("--strict", action="store_true", help="Exit with code 2 when violations are non-empty.")
    p.add_argument("--json", action="store_true", help="Keep JSON output (the default).")


def _build_parser() -> argparse.ArgumentParser:
    parser = _SelfDisclosingArchTestingParser(
        description="Audit iOS architecture, SwiftData migrations, test contracts, batch refactors, and platform capabilities."
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_SelfDisclosingArchTestingParser)

    sub.add_parser("list-cards", aliases=["cards"], help="List the 6 mapped TIA-3 cards and deterministic rule IDs.").add_argument("--json", action="store_true")
    sub.add_parser("check-card-coverage", aliases=["coverage", "check-coverage"], help="Verify 6-card catalog plumbing across SKILL.md, references/, and script rules.").add_argument("--json", action="store_true")

    audit_p = sub.add_parser("audit-source", aliases=["audit", "scan", "check-source"], help="Scan Swift source/tests for navigation, SwiftData, test-contract, seam, and fallback defects.")
    audit_p.add_argument("--path", "--root", "--dir", "--source", "--file", dest="option_paths", action="append", default=[], help="Swift file or directory to scan.")
    audit_p.add_argument("paths", nargs="*", help="Swift files or directories to scan.")
    audit_p.add_argument("--snippet", default=None, help="Inline Swift snippet to scan.")
    audit_p.add_argument("--strict", action="store_true", help="Exit with code 2 when findings are non-empty.")
    audit_p.add_argument("--json", action="store_true", help="Keep JSON output (the default).")

    mat_p = sub.add_parser("check-capability-matrix", aliases=["check-matrix", "matrix", "audit-matrix"], help="Validate Apple Intelligence/5-platform fallback matrices and batch-refactor work packages.")
    mat_p.add_argument("--matrix-json", "--matrix", "--spec-json", "--json-file", dest="matrix_json", help="Inline JSON string or path to a JSON file.")
    mat_p.add_argument("matrix_arg", nargs="?", help="Inline JSON string or path to a JSON file.")
    mat_p.add_argument("--strict", action="store_true", help="Exit with code 2 when violations are non-empty.")
    mat_p.add_argument("--json", action="store_true", help="Keep JSON output (the default).")

    _add_json_manifest_subparser(
        sub,
        "check-navigation-acceptance",
        aliases=["navigation-acceptance"],
        flag="--navigation-json",
        help_text="Validate Card 10 navigation state-graph order, per-OS compile+runtime regressions, and per-flow assistive-input acceptance.",
    )
    _add_json_manifest_subparser(
        sub,
        "check-swiftdata-contract",
        aliases=["swiftdata-contract"],
        flag="--swiftdata-json",
        help_text="Validate Card 11 SwiftData store-preserving recovery, pre-change inventory, and per-version read+write migration fixtures.",
    )
    _add_json_manifest_subparser(
        sub,
        "check-test-contract",
        aliases=["test-contract"],
        flag="--contract-json",
        help_text="Validate Card 12 black-box seams, RED->minimal GREEN, parameterized 5-bucket/zip rules, 1:1 verify assertions, and mutation sensitivity.",
    )
    _add_json_manifest_subparser(
        sub,
        "check-refactor-evidence",
        aliases=["refactor-evidence"],
        flag="--evidence-json",
        help_text="Validate Card 13 Simplify-Review readability, pre/post performance baselines, and current SDK authority.",
    )
    return parser


def _emit_contract_report(report: dict[str, Any], *, strict: bool, reference: str = REFERENCE_PATH) -> int:
    if strict and not report["ok"]:
        report.update(
            reference=reference,
            remediation="fix the reported contract violations, then rerun without --strict to inspect the JSON report.",
        )
        print(json.dumps(report, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = _build_parser().parse_args(_with_default_command(raw_argv))
    if args.command in {"list-cards", "cards"}:
        print(json.dumps({"ok": True, "skill": "ios-architecture-testing", "count": len(CARDS), "cards": list(CARDS)}, indent=2))
        return 0

    if args.command in {"check-card-coverage", "coverage", "check-coverage"}:
        report = check_card_coverage()
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 2

    if args.command in {"check-capability-matrix", "check-matrix", "matrix", "audit-matrix"}:
        matrix_data, err = _load_json_payload(args.matrix_json or args.matrix_arg, label="matrix")
        if matrix_data is None:
            return err
        return _emit_contract_report(check_capability_matrix(matrix_data), strict=args.strict)

    contract_dispatch = {
        "check-navigation-acceptance": (check_navigation_acceptance, "skills/ios-architecture-testing/references/navigation-migration-acceptance.md"),
        "navigation-acceptance": (check_navigation_acceptance, "skills/ios-architecture-testing/references/navigation-migration-acceptance.md"),
        "check-swiftdata-contract": (check_swiftdata_contract, "skills/ios-architecture-testing/references/swiftdata-migration-contract.md"),
        "swiftdata-contract": (check_swiftdata_contract, "skills/ios-architecture-testing/references/swiftdata-migration-contract.md"),
        "check-test-contract": (check_test_contract, "skills/ios-architecture-testing/references/test-contract-and-regression-gates.md"),
        "test-contract": (check_test_contract, "skills/ios-architecture-testing/references/test-contract-and-regression-gates.md"),
        "check-refactor-evidence": (check_refactor_evidence, REFERENCE_PATH),
        "refactor-evidence": (check_refactor_evidence, REFERENCE_PATH),
    }
    if args.command in contract_dispatch:
        fn, ref_doc = contract_dispatch[args.command]
        payload_data, err = _load_json_payload(args.payload_json or args.payload_arg, label="manifest")
        if payload_data is None:
            return err
        return _emit_contract_report(fn(payload_data), strict=args.strict, reference=ref_doc)

    targets: list[tuple[str, str]] = []
    if args.snippet is not None:
        targets.append(("<snippet>", args.snippet))
    for raw in [*args.option_paths, *args.paths]:
        p = Path(raw)
        if not p.exists():
            return _print_runtime_error(
                f"path_not_found:{raw}",
                "provide an existing Swift file/directory, or use --snippet for inline source.",
                finding_count=0,
                findings=[],
            )
        if p.is_file():
            targets.append((str(p), p.read_text(encoding="utf-8", errors="replace")))
        else:
            for swift_file in sorted(p.rglob("*.swift")):
                targets.append((str(swift_file), swift_file.read_text(encoding="utf-8", errors="replace")))

    if not targets:
        return _print_runtime_error(
            "no_source_supplied",
            "provide a Swift path/positional target or use --snippet with inline source.",
            finding_count=0,
            findings=[],
        )

    findings: list[dict[str, Any]] = []
    for label, content in targets:
        findings.extend(audit_source(content, label=label))

    payload = {
        "ok": len(findings) == 0,
        "skill": "ios-architecture-testing",
        "files_scanned": len(targets),
        "finding_count": len(findings),
        "findings": findings,
    }
    if args.strict and findings:
        payload.update(
            reference=REFERENCE_PATH,
            remediation="fix the reported findings, then rerun the source audit to confirm a clean contract.",
        )
        print(json.dumps(payload, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
