#!/usr/bin/env python3
"""Deterministic iOS/macOS debugging hygiene, Instruments performance anti-pattern, SwiftPM MenuBar bundle, and App Store rejection gate checker."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))
from submission_gates import verify_submission_gates

CARDS: tuple[dict[str, Any], ...] = (
    {
        "index": 6,
        "slug": "ios-debugger-review-swarm",
        "concept_path": "knowledge-vault/concepts/ios-debugger-review-swarm.md",
        "origin": "dimillian-skills",
        "focus": "Reproducible bug isolation, minimal proof experiment, multi-role review/bug-hunt swarm, fail-first regression test",
        "rules": ["DP-001", "DP-002"],
    },
    {
        "index": 7,
        "slug": "instruments-performance-and-swiftui-debugging",
        "concept_path": "knowledge-vault/concepts/instruments-performance-and-swiftui-debugging.md",
        "origin": "claude-code-apple-skills + dimillian-skills",
        "focus": "5-bucket Instruments profiling (CPU, Allocations, Layout, I/O, View-Body updates), single-variable experiments, regression budgets",
        "rules": ["DP-003", "DP-004"],
    },
    {
        "index": 8,
        "slug": "macos-swiftpm-menubar-packaging",
        "concept_path": "knowledge-vault/concepts/macos-swiftpm-menubar-packaging.md",
        "origin": "dimillian-skills",
        "focus": "Pure SwiftPM macOS MenuBar .app assembly, Info.plist/LSUIElement/arch check, Developer ID codesign + notarization + launch smoke test",
        "rules": ["DP-005", "DP-006"],
    },
    {
        "index": 9,
        "slug": "app-store-release-security-rejection-gates",
        "concept_path": "knowledge-vault/concepts/app-store-release-security-rejection-gates.md",
        "origin": "claude-code-apple-skills",
        "focus": "Archive/IPA pre-submission gates: permission timing, privacy/Nutrition Label parity, account deletion, external links/3.1.1, metadata/screenshots, Self-verify -> Fresh eyes -> Fix + recheck, and Computer Use ASC/mainland App ICP readiness",
        "rules": ["DP-007", "DP-008", "DP-009", "DP-010", "DP-011", "DP-012", "DP-013"],
    },
)

REQUIRED_REASON_API_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NSPrivacyAccessedAPICategoryUserDefaults", re.compile(r"\bUserDefaults\.(?:standard|init)\b")),
    ("NSPrivacyAccessedAPICategoryFileTimestamp", re.compile(r"\.(?:creationDate|modificationDate|contentModificationDateKey)\b")),
    ("NSPrivacyAccessedAPICategorySystemBootTime", re.compile(r"\bProcessInfo\.processInfo\.systemUptime\b")),
    ("NSPrivacyAccessedAPICategoryDiskSpace", re.compile(r"\.(?:systemFreeSize|volumeAvailableCapacityForImportantUsageKey)\b")),
)

PERMISSION_REQUEST_RE = re.compile(
    r"(?:UNUserNotificationCenter\.current\(\)\.requestAuthorization|ATTrackingManager\.requestTrackingAuthorization|AVCaptureDevice\.requestAccess|requestWhenInUseAuthorization|requestAlwaysAuthorization|requestAuthorization\s*\()"
)
COLD_START_SCOPE_RE = re.compile(
    r"(?:\binit\s*\(\s*\)|\bapplication\s*\([^)]*didFinishLaunchingWithOptions|\.onAppear\s*\{)"
)
USER_CONTEXT_GUARD_RE = re.compile(
    r"\b(?:Button\s*\(|userInitiated|didTap|onTapGesture|hasConfirmedPrePermission|prePermissionApproved|userRequestedPermission)\b"
)
TRACKING_CALL_RE = re.compile(
    r"(?:ATTrackingManager\.requestTrackingAuthorization|ASIdentifierManager\.shared\(\)\.advertisingIdentifier)"
)
INSECURE_OR_PLACEHOLDER_URL_RE = re.compile(
    r'"(?P<url>http://[^"\s]+|https?://(?:(?:www\.)?example\.com|localhost|127\.0\.0\.1)[^"\s]*|https?://[^"\s]*(?:TODO|TBD)[^"\s]*)"',
    re.IGNORECASE,
)
EXTERNAL_PAYMENT_STEERING_RE = re.compile(
    r"(?:checkout\.stripe\.com|paypal\.me|buy\.stripe\.com|patreon\.com/checkout|subscribe\s+on\s+our\s+website|pay\s+on\s+our\s+website|purchase\s+outside\s+the\s+app)",
    re.IGNORECASE,
)
STOREFRONT_ENTITLEMENT_GUARD_RE = re.compile(
    r"\b(?:Storefront|ExternalPurchase|ExternalPurchaseLink|canMakeExternalPurchases|externalPurchaseEntitlementVerified|supportsExternalPurchase)\b"
)


def _strip_swift_comment(line: str) -> str:
    """Strip Swift `//` line comments without truncating `http://` or `https://` inside string literals."""
    in_quotes = False
    escaped = False
    for idx in range(len(line)):
        ch = line[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and line[idx : idx + 2] == "//":
            return line[:idx]
    return line


def _ColdStartPermissionVisitor(lines: list[str]) -> list[int]:
    """Return 1-based line numbers where permission APIs are called inside cold-start scopes without user context."""
    flagged_lines: list[int] = []
    in_app_struct = False
    cold_scope_depth: int | None = None
    brace_depth = 0
    scope_has_user_guard = False

    for idx, raw_line in enumerate(lines, start=1):
        stripped = _strip_swift_comment(raw_line)
        if re.search(r"@main\b|\bstruct\s+\w+\s*:\s*App\b|\bclass\s+\w+\s*:\s*(?:UIResponder|NSObject)\s*,\s*UIApplicationDelegate\b", stripped):
            in_app_struct = True

        if cold_scope_depth is None and COLD_START_SCOPE_RE.search(stripped):
            if "didFinishLaunchingWithOptions" in stripped or ".onAppear" in stripped or in_app_struct or "init()" in stripped:
                cold_scope_depth = brace_depth
                scope_has_user_guard = bool(USER_CONTEXT_GUARD_RE.search(stripped))

        if cold_scope_depth is not None:
            if USER_CONTEXT_GUARD_RE.search(stripped):
                scope_has_user_guard = True
            if PERMISSION_REQUEST_RE.search(stripped) and not scope_has_user_guard:
                flagged_lines.append(idx)

        brace_depth += stripped.count("{") - stripped.count("}")
        if cold_scope_depth is not None and brace_depth <= cold_scope_depth and "}" in stripped:
            cold_scope_depth = None
            scope_has_user_guard = False

    return flagged_lines


def audit_source(
    source: str,
    label: str = "<snippet>",
    has_privacy_manifest: bool = True,
    privacy_tracking_enabled: bool | None = None,
) -> list[dict[str, Any]]:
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

    cold_start_permission_lines = set(_ColdStartPermissionVisitor(lines))
    has_storefront_guard = bool(STOREFRONT_ENTITLEMENT_GUARD_RE.search(source))
    inline_tracking_false = bool(
        re.search(r"NSPrivacyTracking\s*(?:==|=|:)\s*false\b", source)
    ) or (privacy_tracking_enabled is False)

    for idx, line in enumerate(lines, start=1):
        stripped = _strip_swift_comment(line)
        if re.search(r"\b(?:let\s+_\s*=\s*try\?|_\s*=\s*try\?)", stripped) or re.search(
            r"\bcatch\s*\{\s*\}", stripped
        ):
            add(
                "DP-001",
                "ios-debugger-review-swarm",
                "high",
                idx,
                "Silent error swallowing (`_ = try?` or empty `catch {}`) destroys root-cause evidence chains",
                "Log structured failure context (`Logger`) or propagate typed errors so bug-hunt/repro traces remain observable.",
            )
        if re.search(r"\btry!\s+", stripped):
            add(
                "DP-002",
                "ios-debugger-review-swarm",
                "high",
                idx,
                "Unconditional `try!` crash path in production code",
                "Handle errors explicitly with recovery state or test-only `XCTUnwrap` / `#require`.",
            )
        if re.search(r"\bNSCache\s*<[^>]+>\s*\(\s*\)", stripped) and not re.search(
            r"\b(?:countLimit|totalCostLimit)\b", source
        ):
            add(
                "DP-003",
                "instruments-performance-and-swiftui-debugging",
                "medium",
                idx,
                "NSCache initialized without `countLimit` or `totalCostLimit` risks memory pressure & eviction churn",
                "Configure explicit `countLimit` and `totalCostLimit` and verify memory peak + hit rate in Instruments Allocations.",
            )
        if re.search(r"\b(?:UIImage|NSImage)\s*\(\s*contentsOfFile\s*:|\bData\s*\(\s*contentsOf\s*:", stripped):
            add(
                "DP-004",
                "instruments-performance-and-swiftui-debugging",
                "high",
                idx,
                "Synchronous file/network Data or image decoding risks main-thread hangs and scroll hitches",
                "Decode and downsample thumbnails asynchronously off the main thread and verify with Instruments Time Profiler.",
            )
        if re.search(r"\bFileManager\.default\.currentDirectoryPath\b", stripped):
            add(
                "DP-005",
                "macos-swiftpm-menubar-packaging",
                "high",
                idx,
                "Process working-directory assumption breaks double-clicked macOS `.app` bundles",
                "Resolve packaged resources through `Bundle.main` / `Bundle.module` or `URL.applicationSupportDirectory`.",
            )
        if re.search(r"\b(?:class\s+\w+\s*:\s*NSPanel\b|NSPanel\s*\(\s*contentRect\s*:)", stripped) and not (
            ".nonactivatingPanel" in source and ".canJoinAllSpaces" in source and ".fullScreenAuxiliary" in source
        ):
            add(
                "DP-006",
                "macos-swiftpm-menubar-packaging",
                "high",
                idx,
                "MenuBar custom `NSPanel` missing `.nonactivatingPanel`, `.canJoinAllSpaces`, or `.fullScreenAuxiliary` fails to overlay full-screen Spaces",
                "Include `.nonactivatingPanel` in `styleMask` and both `.canJoinAllSpaces` and `.fullScreenAuxiliary` in `collectionBehavior`.",
            )
        if not has_privacy_manifest:
            for category, pattern in REQUIRED_REASON_API_PATTERNS:
                if pattern.search(stripped):
                    add(
                        "DP-007",
                        "app-store-release-security-rejection-gates",
                        "high",
                        idx,
                        f"Required Reason API ({category}) used without PrivacyInfo.xcprivacy manifest",
                        f"Declare `{category}` with an approved reason code in `PrivacyInfo.xcprivacy` before archiving.",
                    )
        if idx in cold_start_permission_lines:
            add(
                "DP-009",
                "app-store-release-security-rejection-gates",
                "high",
                idx,
                "Cold-start contextless permission prompt inside `App.init()`, `didFinishLaunchingWithOptions`, or root launch `.onAppear`",
                "Defer permission prompts (`requestAuthorization`, `requestWhenInUseAuthorization`, `AVCaptureDevice.requestAccess`, `ATTrackingManager.requestTrackingAuthorization`) to an explicit user-initiated action or pre-permission sheet.",
            )
        if TRACKING_CALL_RE.search(stripped) and inline_tracking_false:
            add(
                "DP-010",
                "app-store-release-security-rejection-gates",
                "high",
                idx,
                "ATTrackingManager / advertising identifier used while `NSPrivacyTracking` is `false`",
                "Set `NSPrivacyTracking = true`, declare `NSPrivacyTrackingDomains` in `PrivacyInfo.xcprivacy`, and align App Store Connect Nutrition Labels.",
            )
        url_match = INSECURE_OR_PLACEHOLDER_URL_RE.search(stripped)
        if url_match is not None:
            bad_url = url_match.group("url")
            add(
                "DP-011",
                "app-store-release-security-rejection-gates",
                "high",
                idx,
                f"Insecure `http://` or placeholder/dead external link (`{bad_url}`) violates App Store release link hygiene",
                "Replace insecure or placeholder URLs (`http://`, `example.com`, `localhost`, `TODO`) with live production `https://` URLs.",
            )
        if EXTERNAL_PAYMENT_STEERING_RE.search(stripped) and not has_storefront_guard:
            add(
                "DP-011",
                "app-store-release-security-rejection-gates",
                "high",
                idx,
                "Unguarded external payment/checkout steering violates App Store Review Guideline 3.1.1",
                "Use StoreKit in-app purchase or gate external purchase links behind a verified `Storefront` / `ExternalPurchase` entitlement check.",
            )

    return findings


def verify_bundle_spec(spec: dict[str, Any]) -> dict[str, Any]:
    mode = str(spec.get("mode", "app_store")).strip().lower()
    violations: list[dict[str, str]] = []

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    if mode in {"macos_menubar", "both"}:
        plist = spec.get("info_plist") if isinstance(spec.get("info_plist"), dict) else {}
        for key in ("CFBundleIdentifier", "CFBundleName", "CFBundleShortVersionString", "CFBundleExecutable"):
            if not str(plist.get(key, "")).strip():
                fail("DP-006", "macos-swiftpm-menubar-packaging", f"missing_plist_{key}", f"Info.plist missing non-empty `{key}`.")
        if plist.get("LSUIElement") is not True:
            fail(
                "DP-006",
                "macos-swiftpm-menubar-packaging",
                "menubar_missing_lsuielement",
                "MenuBar `.app` must set `LSUIElement = true` to suppress unintended Dock icon / app-switcher artifacts.",
            )
        if not spec.get("executable_present", False):
            fail("DP-006", "macos-swiftpm-menubar-packaging", "missing_executable", "Bundle `Contents/MacOS/<Executable>` is missing.")
        if not spec.get("resources_copied", True):
            fail("DP-006", "macos-swiftpm-menubar-packaging", "missing_resources", "SwiftPM resource bundles were not copied into `Contents/Resources`.")
        archs = spec.get("architectures") or []
        if not isinstance(archs, list) or not archs:
            fail("DP-006", "macos-swiftpm-menubar-packaging", "missing_architectures", "At least one verified Mach-O architecture (`arm64`/`x86_64`) is required.")
        if spec.get("distribution", "direct") == "direct":
            if not spec.get("codesigned", False):
                fail("DP-006", "macos-swiftpm-menubar-packaging", "unsigned_bundle", "Developer ID `codesign` verification is required before distribution.")
            if not spec.get("notarized_and_stapled", False):
                fail("DP-006", "macos-swiftpm-menubar-packaging", "unnotarized_bundle", "Notarization + `xcrun stapler staple` is required for Gatekeeper launch.")
        if not spec.get("launch_smoke_tested", False):
            fail("DP-006", "macos-swiftpm-menubar-packaging", "missing_launch_smoke_test", "Run a non-repo-cwd `.app` launch smoke test before release.")
        panel_cfg = spec.get("menubar_panel") if isinstance(spec.get("menubar_panel"), dict) else None
        if panel_cfg is not None:
            styles = {str(s).lstrip(".") for s in (panel_cfg.get("style_mask") or [])}
            behaviors = {str(b).lstrip(".") for b in (panel_cfg.get("collection_behavior") or [])}
            if "nonactivatingPanel" not in styles or not {"canJoinAllSpaces", "fullScreenAuxiliary"}.issubset(behaviors):
                fail("DP-006", "macos-swiftpm-menubar-packaging", "menubar_panel_fullscreen_contract_incomplete", "MenuBar `NSPanel` requires `.nonactivatingPanel` and `[.canJoinAllSpaces, .fullScreenAuxiliary]`.")

    if mode in {"app_store", "both"}:
        if str(spec.get("build_configuration", "")).lower() != "release":
            fail(
                "DP-008",
                "app-store-release-security-rejection-gates",
                "non_release_archive",
                "App Store release review must inspect a `Release` archive/IPA, never a `Debug` build.",
            )
        if not spec.get("privacy_manifest_present", False):
            fail(
                "DP-007",
                "app-store-release-security-rejection-gates",
                "missing_privacy_manifest",
                "`PrivacyInfo.xcprivacy` must be bundled in the archive.",
            )
        used_apis = set(spec.get("required_reason_apis") or [])
        declared_apis = set(spec.get("declared_reason_apis") or [])
        undeclared = sorted(used_apis - declared_apis)
        if undeclared:
            fail(
                "DP-007",
                "app-store-release-security-rejection-gates",
                "undeclared_required_reason_apis",
                f"Required Reason APIs missing from PrivacyInfo.xcprivacy: {', '.join(undeclared)}",
            )
        plist = spec.get("info_plist") if isinstance(spec.get("info_plist"), dict) else {}
        for perm_key in spec.get("permissions_used") or []:
            purpose = str(plist.get(perm_key, "")).strip()
            if len(purpose) < 12 or purpose.lower() in {"access needed", "permission required", "tbd", "todo"}:
                fail(
                    "DP-008",
                    "app-store-release-security-rejection-gates",
                    f"invalid_permission_purpose_{perm_key}",
                    f"`{perm_key}` must explain concrete user-facing purpose (>=12 chars, non-placeholder).",
                )
        if spec.get("supports_account_creation", False) and not spec.get("supports_account_deletion", False):
            fail(
                "DP-008",
                "app-store-release-security-rejection-gates",
                "missing_account_deletion",
                "Apps supporting account creation must provide in-app account deletion (App Store Review Guideline 5.1.1(v)).",
            )
        privacy_url = str(spec.get("privacy_policy_url", "")).strip()
        if not privacy_url.startswith("https://"):
            fail(
                "DP-008",
                "app-store-release-security-rejection-gates",
                "invalid_privacy_policy_url",
                "A live `https://` privacy policy URL is required for App Store submission.",
            )

        # DP-009: Cold-start contextless permission prompts in spec
        cold_start_perms = spec.get("cold_start_permissions") or []
        if cold_start_perms or spec.get("permission_trigger_contextual", True) is False:
            fail(
                "DP-009",
                "app-store-release-security-rejection-gates",
                "cold_start_contextless_permission_prompt",
                "System permissions must be requested in user-initiated context, never on cold launch (`App.init()` / `didFinishLaunchingWithOptions` / root `.onAppear`).",
            )

        # DP-010: PrivacyInfo.xcprivacy vs App Store Connect Nutrition Labels reconciliation
        manifest_obj = spec.get("privacy_manifest") if isinstance(spec.get("privacy_manifest"), dict) else {}
        manifest_collected_raw = (
            spec.get("privacy_manifest_collected_data_types")
            if "privacy_manifest_collected_data_types" in spec
            else manifest_obj.get("NSPrivacyCollectedDataTypes")
        )
        nutrition_raw = (
            spec.get("nutrition_label_data_types")
            if "nutrition_label_data_types" in spec
            else spec.get("declared_nutrition_label_data_types")
        )
        observed_raw = spec.get("collected_data_types_in_code_or_sdks")

        def _norm_data_types(items: Any) -> set[str]:
            if not isinstance(items, list):
                return set()
            out: set[str] = set()
            for item in items:
                if isinstance(item, dict):
                    val = str(item.get("NSPrivacyCollectedDataType", "")).strip()
                    if val:
                        out.add(val)
                elif isinstance(item, str) and item.strip():
                    out.add(item.strip())
            return out

        if manifest_collected_raw is not None and nutrition_raw is not None:
            manifest_set = _norm_data_types(manifest_collected_raw)
            nutrition_set = _norm_data_types(nutrition_raw)
            if manifest_set != nutrition_set:
                drift = sorted(manifest_set ^ nutrition_set)
                fail(
                    "DP-010",
                    "app-store-release-security-rejection-gates",
                    "nutrition_label_data_type_drift",
                    f"PrivacyInfo.xcprivacy `NSPrivacyCollectedDataTypes` drifts from App Store Connect Nutrition Labels: {', '.join(drift)}",
                )
        if observed_raw is not None:
            observed_set = _norm_data_types(observed_raw)
            declared_union = _norm_data_types(manifest_collected_raw) | _norm_data_types(nutrition_raw)
            undeclared_flows = sorted(observed_set - declared_union)
            if undeclared_flows:
                fail(
                    "DP-010",
                    "app-store-release-security-rejection-gates",
                    "undeclared_collected_data_types",
                    f"Runtime/SDK collected data types missing from PrivacyInfo.xcprivacy / Nutrition Labels: {', '.join(undeclared_flows)}",
                )

        ns_privacy_tracking = (
            spec.get("ns_privacy_tracking")
            if "ns_privacy_tracking" in spec
            else manifest_obj.get("NSPrivacyTracking")
        )
        tracking_domains = (
            spec.get("ns_privacy_tracking_domains")
            if "ns_privacy_tracking_domains" in spec
            else manifest_obj.get("NSPrivacyTrackingDomains")
        )
        uses_tracking = bool(
            spec.get("uses_att_or_tracking_sdks", False)
            or spec.get("tracking_enabled", False)
            or spec.get("tracking_sdks")
        )
        if uses_tracking:
            if ns_privacy_tracking is not True:
                fail(
                    "DP-010",
                    "app-store-release-security-rejection-gates",
                    "tracking_enabled_with_nsprivacytracking_false",
                    "Tracking SDKs or `ATTrackingManager` used while `NSPrivacyTracking` is `false` in `PrivacyInfo.xcprivacy`.",
                )
            if not isinstance(tracking_domains, list) or not [d for d in tracking_domains if str(d).strip()]:
                fail(
                    "DP-010",
                    "app-store-release-security-rejection-gates",
                    "missing_tracking_domains",
                    "`NSPrivacyTrackingDomains` must list all tracking domains when tracking is enabled.",
                )
            att_purpose = str(plist.get("NSUserTrackingUsageDescription", "")).strip()
            if len(att_purpose) < 12:
                fail(
                    "DP-010",
                    "app-store-release-security-rejection-gates",
                    "missing_att_usage_description",
                    "`NSUserTrackingUsageDescription` must be present in `Info.plist` when tracking is enabled.",
                )
        if ns_privacy_tracking is True and (
            not isinstance(tracking_domains, list) or not [d for d in tracking_domains if str(d).strip()]
        ):
            fail(
                "DP-010",
                "app-store-release-security-rejection-gates",
                "missing_tracking_domains",
                "`NSPrivacyTracking == true` requires non-empty `NSPrivacyTrackingDomains` in `PrivacyInfo.xcprivacy`.",
            )
        missing_sdk_manifests = spec.get("third_party_sdks_missing_privacy_manifest") or []
        if missing_sdk_manifests:
            fail(
                "DP-010",
                "app-store-release-security-rejection-gates",
                "third_party_sdk_missing_privacy_manifest",
                f"Third-party SDKs missing PrivacyInfo.xcprivacy: {', '.join(str(s) for s in missing_sdk_manifests)}",
            )

        # DP-011: External links HTTPS/dead-link, Guideline 3.1.1 external payment steering, & store metadata/screenshot parity
        for key in ("support_url", "terms_of_service_url", "marketing_url"):
            if key in spec and spec.get(key) is not None:
                val = str(spec.get(key, "")).strip()
                if not val.startswith("https://") or INSECURE_OR_PLACEHOLDER_URL_RE.search(f'"{val}"'):
                    fail(
                        "DP-011",
                        "app-store-release-security-rejection-gates",
                        f"invalid_or_placeholder_{key}",
                        f"`{key}` (`{val}`) must be a live non-placeholder `https://` URL.",
                    )

        external_links = spec.get("external_links") or []
        spec_entitled = bool(spec.get("external_purchase_entitlement_verified", False))
        for raw_link in external_links:
            if isinstance(raw_link, dict):
                url_val = str(raw_link.get("url", "")).strip()
                is_payment = bool(
                    raw_link.get("is_external_payment_steering", False)
                    or raw_link.get("external_purchase_link", False)
                    or EXTERNAL_PAYMENT_STEERING_RE.search(url_val)
                )
                entitled = bool(raw_link.get("storefront_entitlement_gated", spec_entitled))
                reachable = raw_link.get("reachable", True)
            else:
                url_val = str(raw_link).strip()
                is_payment = bool(EXTERNAL_PAYMENT_STEERING_RE.search(url_val))
                entitled = spec_entitled
                reachable = True

            if (
                not url_val.startswith("https://")
                or INSECURE_OR_PLACEHOLDER_URL_RE.search(f'"{url_val}"')
                or reachable is False
            ):
                fail(
                    "DP-011",
                    "app-store-release-security-rejection-gates",
                    "insecure_or_dead_external_link",
                    f"External link `{url_val}` is insecure (`http://`), dead, or uses a placeholder domain (`example.com`/`localhost`/`TODO`).",
                )
            if is_payment and not entitled:
                fail(
                    "DP-011",
                    "app-store-release-security-rejection-gates",
                    "guideline_3_1_1_external_payment_steering",
                    f"External payment/checkout link `{url_val}` violates Guideline 3.1.1 without verified storefront entitlement gating.",
                )

        if spec.get("external_payment_steering_detected", False) and not spec_entitled:
            fail(
                "DP-011",
                "app-store-release-security-rejection-gates",
                "guideline_3_1_1_external_payment_steering",
                "Unguarded external payment/subscription steering violates App Store Review Guideline 3.1.1.",
            )

        store_meta = spec.get("store_metadata") if isinstance(spec.get("store_metadata"), dict) else {}
        promised_caps = set(
            spec.get("store_promised_capabilities")
            or store_meta.get("promised_capabilities")
            or []
        ) | set(
            spec.get("screenshot_claimed_capabilities")
            or store_meta.get("screenshot_capabilities")
            or []
        )
        if "enabled_build_capabilities" in spec or "enabled_build_capabilities" in store_meta or promised_caps:
            enabled_caps = set(
                spec.get("enabled_build_capabilities")
                or store_meta.get("enabled_build_capabilities")
                or []
            )
            unshipped_claims = sorted(promised_caps - enabled_caps)
            if unshipped_claims:
                fail(
                    "DP-011",
                    "app-store-release-security-rejection-gates",
                    "store_metadata_capability_mismatch",
                    f"Store description/screenshots claim capabilities not enabled in build: {', '.join(unshipped_claims)}",
                )
        description_copy = str(
            spec.get("store_description") or store_meta.get("description") or ""
        ).strip()
        if re.search(r"\b(?:TODO|TBD|lorem\s+ipsum|coming\s+soon|placeholder)\b", description_copy, re.IGNORECASE) or bool(
            spec.get("has_placeholder_store_copy", False) or store_meta.get("has_placeholder_copy", False)
        ):
            fail(
                "DP-011",
                "app-store-release-security-rejection-gates",
                "placeholder_store_metadata_copy",
                "Store metadata/screenshots contain placeholder copy (`TODO`, `TBD`, `Lorem ipsum`, `Coming soon`).",
            )
        violations.extend(verify_submission_gates(spec))
        if spec.get("store_metadata_parity_verified", True) is False:
            fail(
                "DP-011",
                "app-store-release-security-rejection-gates",
                "store_metadata_parity_unverified",
                "App Store description and screenshots must be reconciled against shipped Release build capabilities.",
            )

    if mode not in {"macos_menubar", "app_store", "both"}:
        fail("DP-008", "app-store-release-security-rejection-gates", "invalid_mode", f"Unsupported mode `{mode}`; expected `macos_menubar`, `app_store`, or `both`.")

    return {
        "ok": len(violations) == 0,
        "skill": "ios-debugging-performance",
        "mode": mode,
        "violation_count": len(violations),
        "violations": violations,
    }


def _probe_rule_fires(rule_id: str) -> bool:
    source_probes = {
        "DP-001": "func f() { let _ = try? save() }",
        "DP-002": "func f() { _ = try! save() }",
        "DP-003": "func f() { let c = NSCache<NSString, NSData>(); _ = c }",
        "DP-004": "func f(u: URL) throws { _ = try Data(contentsOf: u) }",
        "DP-005": "func f() { _ = FileManager.default.currentDirectoryPath }",
        "DP-007": "func f() { _ = UserDefaults.standard.string(forKey: \"k\") }",
        "DP-009": "@main struct MyApp: App { init() { UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in } } }",
        "DP-010": "func f() { let NSPrivacyTracking = false; ATTrackingManager.requestTrackingAuthorization { _ in } }",
        "DP-011": "func f() { _ = URL(string: \"https://checkout.stripe.com/pay\") }",
    }
    if rule_id in source_probes:
        source_ok = rule_id in {
            item["rule_id"]
            for item in audit_source(
                source_probes[rule_id],
                has_privacy_manifest=False,
                privacy_tracking_enabled=False if rule_id == "DP-010" else None,
            )
        }
        if rule_id in {"DP-009", "DP-010", "DP-011"}:
            spec_report = verify_bundle_spec(
                {
                    "mode": "app_store",
                    "build_configuration": "Release",
                    "privacy_manifest_present": True,
                    "privacy_policy_url": "https://myapp.io/privacy",
                    "cold_start_permissions": ["NSCameraUsageDescription"],
                    "privacy_manifest_collected_data_types": ["NSPrivacyCollectedDataTypeEmailAddress"],
                    "nutrition_label_data_types": ["NSPrivacyCollectedDataTypeUserID"],
                    "uses_att_or_tracking_sdks": True,
                    "ns_privacy_tracking": False,
                    "external_links": ["http://example.com/terms", "https://checkout.stripe.com/session"],
                    "store_promised_capabilities": ["offline_export"],
                    "enabled_build_capabilities": [],
                }
            )
            return source_ok and (rule_id in {item["rule_id"] for item in spec_report["violations"]})
        return source_ok
    spec_report = verify_bundle_spec(
        {
            "mode": "both",
            "build_configuration": "Debug",
            "privacy_manifest_present": False,
            "info_plist": {},
            "supports_account_creation": True,
            "supports_account_deletion": False,
            "require_three_step_qa": True,
            "asc_automation_checklist": {},
            "china_mainland_storefront": True,
        }
    )
    return rule_id in {item["rule_id"] for item in spec_report["violations"]}


def check_card_coverage() -> dict[str, Any]:
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    ref_md = (SKILL_DIR / "references" / "debugging-perf-release-cards.md").read_text(encoding="utf-8")

    missing: list[str] = []
    covered: list[dict[str, Any]] = []
    for card in CARDS:
        slug = card["slug"]
        in_skill = f"{slug}.md" in skill_md
        in_ref = card["concept_path"] in ref_md
        live_rules = all(_probe_rule_fires(rule) for rule in card["rules"])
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
        "skill": "ios-debugging-performance",
        "expected_cards": len(CARDS),
        "covered_cards": sum(1 for item in covered if item["covered"]),
        "missing_cards": missing,
        "cards": covered,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Audit iOS/macOS debugging, Instruments performance, SwiftPM MenuBar packaging, and App Store release gates.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-cards", help="List the 4 mapped TIA-3 cards and deterministic rule IDs.")
    sub.add_parser("check-card-coverage", help="Verify 100%% 4-card coverage across SKILL.md, references/, and script rules.")

    audit_p = sub.add_parser("audit-source", help="Scan Swift source for silent error swallowing, main-thread I/O, cwd bugs, cold-start permissions, tracking mismatch, or external link steering.")
    audit_p.add_argument("--path", action="append", default=[], help="Swift file or directory to scan.")
    audit_p.add_argument("--snippet", default=None, help="Inline Swift snippet to scan.")
    audit_p.add_argument("--missing-privacy-manifest", action="store_true", help="Flag Required Reason APIs when PrivacyInfo.xcprivacy is absent.")
    audit_p.add_argument("--privacy-tracking-disabled", action="store_true", help="Flag ATTrackingManager / advertisingIdentifier calls when NSPrivacyTracking is false.")
    audit_p.add_argument("--strict", action="store_true", help="Exit with code 2 when findings are non-empty.")

    spec_p = sub.add_parser("verify-bundle-spec", help="Validate pure-SwiftPM macOS MenuBar bundle or App Store release-readiness JSON.")
    spec_p.add_argument("--spec-json", required=True, help="Inline JSON string or path to a JSON file.")
    spec_p.add_argument("--strict", action="store_true", help="Exit with code 2 when violations are non-empty.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "list-cards":
        print(json.dumps({"ok": True, "skill": "ios-debugging-performance", "count": len(CARDS), "cards": list(CARDS)}, indent=2))
        return 0

    if args.command == "check-card-coverage":
        report = check_card_coverage()
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 2

    if args.command == "verify-bundle-spec":
        candidate = Path(args.spec_json)
        try:
            raw = candidate.read_text(encoding="utf-8") if candidate.is_file() else args.spec_json
            spec_data = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            print(json.dumps({"ok": False, "error": f"invalid_spec_json:{exc}"}), file=sys.stderr)
            return 2
        if not isinstance(spec_data, dict):
            print(json.dumps({"ok": False, "error": "spec_must_be_object"}), file=sys.stderr)
            return 2
        report = verify_bundle_spec(spec_data)
        if args.strict and not report["ok"]:
            print(json.dumps(report, indent=2), file=sys.stderr)
            return 2
        print(json.dumps(report, indent=2))
        return 0

    targets: list[tuple[str, str]] = []
    if args.snippet is not None:
        targets.append(("<snippet>", args.snippet))
    for raw in args.path:
        p = Path(raw)
        if not p.exists():
            print(json.dumps({"ok": False, "error": f"path_not_found:{raw}"}), file=sys.stderr)
            return 2
        if p.is_file():
            targets.append((str(p), p.read_text(encoding="utf-8", errors="replace")))
        else:
            for swift_file in sorted(p.rglob("*.swift")):
                targets.append((str(swift_file), swift_file.read_text(encoding="utf-8", errors="replace")))

    if not targets:
        print(json.dumps({"ok": False, "error": "no_source_supplied"}), file=sys.stderr)
        return 2

    findings: list[dict[str, Any]] = []
    for label, content in targets:
        findings.extend(
            audit_source(
                content,
                label=label,
                has_privacy_manifest=not args.missing_privacy_manifest,
                privacy_tracking_enabled=False if args.privacy_tracking_disabled else None,
            )
        )

    payload = {
        "ok": len(findings) == 0,
        "skill": "ios-debugging-performance",
        "files_scanned": len(targets),
        "finding_count": len(findings),
        "findings": findings,
    }
    if args.strict and findings:
        print(json.dumps(payload, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
