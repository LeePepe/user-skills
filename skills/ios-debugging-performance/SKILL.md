---
name: ios-debugging-performance
description: "Isolate reproducible iOS/macOS bugs with review swarms, profile SwiftUI hitches in Instruments, package signed/notarized pure-SwiftPM macOS MenuBar apps, and enforce App Store privacy rejection gates (iOS/macOS 缺陷定位、Instruments 掉帧性能剖析、SwiftPM 签名公证与上架隐私门禁). Not for SwiftData or Sendable design."
---

# ios-debugging-performance

Evidence-driven iOS/macOS debugging, Instruments performance engineering, pure-SwiftPM macOS `.app` packaging, and App Store pre-submission rejection gate skill distilling **4 `TIA-3` Knowledge Vault cards**.

## `/howto` P7 Global 5-Tuple

| Dimension | Contract |
|---|---|
| **Inbound** | Bug reproduction specs, Swift/macOS source files, Instruments baseline metrics, pure-SwiftPM macOS MenuBar bundle specs (`Info.plist`, `LSUIElement`, signing/notarization), or archive/IPA release-readiness manifests (`PrivacyInfo.xcprivacy` Required Reason APIs & `NSPrivacyCollectedDataTypes`/`NSPrivacyTracking` vs Nutrition Labels, contextual permission triggers, external links/Guideline `3.1.1`, account deletion, store metadata/screenshot parity). |
| **Internal** | `scripts/audit_debug_perf_release.py`: deterministic source & release-hygiene scanner (`audit-source`), MenuBar `.app` & App Store submission manifest verifier (`verify-bundle-spec`), 4-card catalog (`list-cards`), and 100% card-coverage checker (`check-card-coverage`). |
| **Calls** | Zero-token Layer-0 Python CLI (`audit_debug_perf_release.py`); pairs with `xcode-cli` for `swift build` / `xcodebuild` / `.xcresult` extraction and `code-review` for two-axis review. |
| **PointsTo** | Reproducible root-cause evidence chains (`file:line` + minimal proof experiment + fail-first regression test), single-variable Instruments delta reports, verified `.app` bundle layouts, and zero-surprise App Store submission checklists. |
| **Trigger & Notify** | Invoked on bug hunts, scroll/startup hitch investigations, `.xcodeproj`-less macOS MenuBar packaging, or App Store / TestFlight release readiness; exits `2` under `--strict` on blocking defects. |

## When-to-Read & Progressive Disclosure Routing

- **Layer 0 (Deterministic Gate First)**: Run `scripts/audit_debug_perf_release.py audit-source` or `verify-bundle-spec` before manual debugging or release sign-off.
- **Layer 1 (4-Card Playbooks, FAQs & Checklists)**: Read [`references/debugging-perf-release-cards.md`](references/debugging-perf-release-cards.md) for criminal-scene bug isolation, 5-bucket Instruments profiling, pure-SwiftPM `.app` assembly/notarization, and App Store privacy/rejection gates.
- **Layer 2 (Script-Only Regression Drawer)**: Run [`references/eval-cases.json`](references/eval-cases.json) through `skill_contract.py eval`; inspect only bounded fields when adding cases.
- **Headless QA-006 routing**: During live Simulator/macOS debugging, route action capture and deterministic QA-006 grading to `apple-qa-explorer --with-instruments --instruments-template ...`; in CI or replay use `--xctrace-input <trace.xml|trace.json|bundle.trace>`. This skill owns profiling methodology; the sibling skill owns xctrace orchestration and XML/JSON utilization.
- **Sibling Routing**:
  - Swift 6 `Sendable` / actor isolation, task cancellation ownership, SwiftUI `@Observable` state matrices, or spring/Liquid Glass feel -> `ios-concurrency-swiftui`.
  - State-driven navigation/deep links, SwiftData `VersionedSchema` migrations, characterization/snapshot test contracts, CloudKit/Push seams, or Apple Intelligence fallbacks -> `ios-architecture-testing`.

## Complete 4-Card Coverage Matrix (`TIA-3`)

| # | Knowledge Vault Card (`knowledge-vault/concepts/`) | Core Engineering Contract | Deterministic Script Rules |
|---|---|---|---|
| 6 | `ios-debugger-review-swarm.md` | Separate minimal repro + environment matrix, call-chain logs, minimal proof experiment, single-axis review swarm (`behavior`, `reliability/perf`, `security/privacy`, `test contract`), fail-first regression test | `DP-001` (`SILENT_TRY_OPTIONAL_SWALLOW`), `DP-002` (`FORCE_TRY_OR_FATAL_CRASH_PATH`) |
| 7 | `instruments-performance-and-swiftui-debugging.md` | Decompose hitches into 5 buckets (CPU, Allocations, Layout, I/O, View-Body update frequency), record baseline before single-variable change, enforce numeric regression thresholds | `DP-003` (`UNBOUNDED_CACHE_WITHOUT_COST_LIMIT`), `DP-004` (`MAIN_THREAD_SYNC_IMAGE_OR_DATA_IO`) |
| 8 | `macos-swiftpm-menubar-packaging.md` | Repeatable `swift build` -> `.app` bundle assembly -> `Info.plist` / `LSUIElement` / `NSPanel` fullscreen-space contract (`.nonactivatingPanel` + `.canJoinAllSpaces` + `.fullScreenAuxiliary`) / resource & arch check -> Developer ID `codesign` + notarization + stapling -> launch smoke test | `DP-005` (`CWD_ASSUMPTION_IN_MACOS_BUNDLE`), `DP-006` (`MENUBAR_BUNDLE_OR_NSPANEL_FULLSCREEN_SPEC_INCOMPLETE`) |
| 9 | `app-store-release-security-rejection-gates.md` | Audit final archive/IPA (never Debug): permission purpose strings & user-initiated trigger timing (`K6`, `K9`), Required Reason APIs & `NSPrivacyCollectedDataTypes`/`NSPrivacyTracking` vs Nutrition Labels (`K7`, `K8`), in-app account deletion (`5.1.1(v)`), HTTPS external links & Guideline `3.1.1` steering gate (`K9`), and store metadata/screenshot vs build capability parity (`K10`) | `DP-007` (`REQUIRED_REASON_API_WITHOUT_MANIFEST`), `DP-008` (`RELEASE_REJECTION_GATE_FAILED`), `DP-009` (`COLD_START_CONTEXTLESS_PERMISSION_PROMPT`), `DP-010` (`PRIVACY_NUTRITION_LABEL_DATA_MISMATCH`), `DP-011` (`EXTERNAL_LINK_PAYMENT_STEERING_OR_METADATA_DRIFT`), `DP-012` (`PRE_SUBMISSION_THREE_STEP_QA_INCOMPLETE`), `DP-013` (`ASC_AUTOMATION_OR_ICP_FILING_INCOMPLETE`) |

## Core Engineering Guardrails

1. **Criminal-Scene Bug Isolation**: Never patch by hunch. Lock down device/OS/input repro steps, run a minimal proof experiment that separates competing hypotheses, and keep a fail-first regression test.
2. **Profile Before Optimizing**: Record baseline launch, scroll, interaction, and peak memory metrics in Instruments (Time Profiler, Allocations, SwiftUI template). Change one variable at a time and verify cache hit rate vs memory pressure.
3. **Scripted SwiftPM `.app` Assembly**: Never hand-assemble macOS `.app` bundles in Finder. Validate `Contents/MacOS`, `Contents/Resources`, `Info.plist` (`LSUIElement`), universal/arm64 slices, `codesign --verify --deep --strict`, notarization staple, and non-repo-cwd launch smoke tests.
4. **End-to-End Archive Release Review**: Inspect the signed Release archive/IPA across all 3 stages (planning, mid-implementation review, pre-release acceptance) against current Apple SDK docs and real build artifacts: `NS*UsageDescription` completeness & contextual user-initiated trigger timing (`DP-008`, `DP-009`), `PrivacyInfo.xcprivacy` Required Reason APIs + `NSPrivacyCollectedDataTypes`/`NSPrivacyTracking` vs App Store Connect Nutrition Labels (`DP-007`, `DP-010`), account deletion parity, live HTTPS support/terms/privacy URLs without unentitled Guideline `3.1.1` external payment steering, and store description/screenshot vs enabled build capability parity (`DP-011`).

5. **Saber Lesson 7 — Pre-Submission 3-Step QA (`DP-012`)**: **01 Self-verify -> 02 Fresh eyes -> 03 Fix + recheck** on the signed Release candidate/device or simulator archive. Self-check core flows, cold-start permissions, offline/errors, purchase/restore, and account deletion. An independent zero-hint person or cross-vendor `fresh_eyes` + `apple-qa-explorer` No-Walkthrough 3s discoverability pass catches confusing copy, understated controls, and broken edge flows; never self-review. Fix every P0/P1 and recheck the exact candidate (`rechecked_on_candidate_build: true`, `open_findings: 0`).
6. **Saber Lesson 10 — Automated ASC + ICP Checklist (`DP-013`)**: Use Computer Use / browser/API automation for App Store Connect build attachment, export compliance, metadata/age rating/review notes/demo credentials, device screenshots, and `PrivacyInfo.xcprivacy` / Privacy Nutrition Label parity. **Submit for Review** stays blocked until QA and checklist pass. Mainland distribution (`china_mainland_storefront: true` or `CN` in `storefronts` / `regions`) additionally needs an approved/verified MIIT App ICP filing number (`ICP 备案 / App 备案号`) with matching entity/domain; reject missing, pending, `TBD`, or `办理中` evidence.

Card 9 documents the JSON contract: optional `pre_submission_qa` / `require_three_step_qa`, `asc_automation_checklist` (`asc_checklist` / `computer_use_asc` aliases), and conditional mainland ICP fields. `verify-bundle-spec` preserves existing payloads that omit them; supplied gates fail closed in `app_store` / `both`. Deterministic evidence checks reduce rejection risk, not guarantee approval.

## CLI Quick Reference

```bash
# List all 4 mapped TIA-3 cards and deterministic rule IDs
python3 skills/ios-debugging-performance/scripts/audit_debug_perf_release.py list-cards

# Verify 100% 4-card coverage across SKILL.md, references/, and script rules
python3 skills/ios-debugging-performance/scripts/audit_debug_perf_release.py check-card-coverage

# Audit Swift source for swallowed errors, main-thread sync I/O, cwd assumptions, or undeclared Required Reason APIs
python3 skills/ios-debugging-performance/scripts/audit_debug_perf_release.py audit-source --snippet 'let _ = try? save()' --strict

# Verify pure-SwiftPM macOS MenuBar bundle + App Store release-readiness spec JSON
python3 skills/ios-debugging-performance/scripts/audit_debug_perf_release.py verify-bundle-spec --spec-json '{"mode":"app_store","build_configuration":"Release","privacy_manifest_present":true,"required_reason_apis":["NSPrivacyAccessedAPICategoryUserDefaults"],"declared_reason_apis":["NSPrivacyAccessedAPICategoryUserDefaults"],"permissions_used":["NSCameraUsageDescription"],"info_plist":{"NSCameraUsageDescription":"Scan QR codes to pair your device."},"supports_account_creation":true,"supports_account_deletion":true,"privacy_policy_url":"https://example.com/privacy"}' --strict
```
## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| primary task | `references/debugging-perf-release-cards.md` | `python3 skills/ios-debugging-performance/scripts/audit_debug_perf_release.py --help` |
| verification | `references/debugging-perf-release-cards.md` | `skill_contract.py eval --skill ios-debugging-performance --strict` |
