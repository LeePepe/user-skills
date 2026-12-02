# Debugging, Performance & Release Gate Cards (`TIA-3` Cards 6–9)

Distilled reference drawer for [`SKILL.md`](../SKILL.md). Every rule maps 1-to-1 to Cards 6–9 in `knowledge-vault/concepts/`.

---

## Card 6: `knowledge-vault/concepts/ios-debugger-review-swarm.md`
- **Source Lineage**: `dimillian-skills/ios-debugger-agent`, `bug-hunt-swarm`, `review-swarm`.
- **Essence**: Expert debugging separates reproduction, code path tracing, regression origin, and minimal proof experiments so another engineer can deterministically replay every conclusion.
- **Pain-Point FAQs**:
  - *Why does editing code immediately make bugs worse?* Without locking down trigger conditions (device, OS, input, expected vs actual) and regression boundaries, patches mask symptoms and introduce secondary regressions.
  - *How do parallel review swarms avoid noisy opinion dumps?* Assign one orthogonal axis per reviewer—(1) behavioral regression, (2) reliability/performance, (3) security/privacy, (4) test contract—and keep only findings backed by `file:line` and a proof path.
  - *What is a minimal proof experiment?* A fast binary check (e.g., freezing view identity, bypassing cache, or injecting a deterministic clock) that falsifies one of two competing root-cause hypotheses.
- **Immediate Checklist**:
  1. Record minimal reproduction steps + environment matrix before touching production code; eliminate silent `try?` swallowing on state/persistence paths.
  2. Run diff review, bug-hunt, and test-gap passes along independent axes.
  3. Ship a regression test that fails on the pre-fix code alongside the fastest local verification command.

---

## Cross-routing: automated QA-006 evidence

Keep product repositories limited to signposts, runtime snapshots, and command listeners. For a live Simulator/macOS repro, use `python3 skills/apple-qa-explorer/scripts/apple_qa_explorer.py explore --flow-steps select_tab:today --with-instruments --instruments-template "Animation Hitches,SwiftUI" --with-designer --strict`; for deterministic review, substitute `--xctrace-input <export.xml|export.json|bundle.trace>`. The sibling skill parses and grades the trace, while this card records the five-bucket profiling decision and regression budget.

## Card 7: `knowledge-vault/concepts/instruments-performance-and-swiftui-debugging.md`
- **Source Lineage**: `claude-code-apple-skills/skills/performance/profiling`, `performance/swiftui-debugging`, `dimillian-skills/swiftui-performance-audit`.
- **Essence**: Decompose frame drops and hangs into five measurable buckets—**CPU**, **Memory/Allocations**, **Layout**, **I/O**, and **SwiftUI View-Body Update Frequency**—before changing APIs.
- **Pain-Point FAQs**:
  - *Why can adding a cache make performance worse?* Unbounded caches (`NSCache` without `countLimit`/`totalCostLimit` or lock-contended dictionaries) raise memory pressure, eviction churn, and lock contention; always measure hit rate, allocations, and main-thread time together.
  - *How to diagnose excessive SwiftUI updates?* Inspect `Self._printChanges()` / SwiftUI Instruments template for view-body evaluations, unstable identity, and broad observation granularity, then cross-check Time Profiler and Allocations.
  - *When should you NOT optimize?* When the hotspot is off the user-critical path or complexity outweighs measurable frame-time/memory gains against target thresholds.
- **Immediate Checklist**:
  1. Record cold-start, scroll hitch, interaction latency, and peak memory baselines first.
  2. Modify exactly one variable per experiment and archive before/after trace numbers.
  3. Encode numeric regression budgets (frame budget `<= 16.6ms` / `8.3ms` ProMotion, peak memory ceiling) into automated checks.

---

## Card 8: `knowledge-vault/concepts/macos-swiftpm-menubar-packaging.md`
- **Source Lineage**: `dimillian-skills/macos-spm-app-packaging`, `macos-menubar-tuist-app`.
- **Essence**: Shipping a macOS MenuBar `.app` without `.xcodeproj` requires a deterministic pipeline: `swift build` -> `.app` bundle structure & resource copy -> `Info.plist` (`LSUIElement`) -> Developer ID signing + notarization + stapling -> launch smoke test.
- **Pain-Point FAQs**:
  - *Why does `swift run` work locally while double-clicking `.app` crashes?* Missing `Bundle.module` / `Contents/Resources` copy, missing `Info.plist`, single-arch mismatch, or code assuming `FileManager.default.currentDirectoryPath` points to the git repo.
  - *What do MenuBar apps miss most often?* `LSUIElement = true` (causing stray Dock icons), status-bar item retention lifecycle, menu keyboard/quit handling, and clean `Store / Client / View` separation.
  - *When should signing and notarization run?* Inside the same repeatable packaging script right after bundle assembly—never deferred until release day.
- **Immediate Checklist**:
  1. Automate `swift build -c release` -> bundle assembly -> non-repo-directory launch smoke test in one script.
  2. Verify `CFBundleIdentifier`, `CFBundleShortVersionString`, `LSUIElement`, copied resource bundles, and `lipo -archs`.
  3. Inject signing identity / notarization profile via environment variables so CI and local builds run identical gates.

---

## Card 9: `knowledge-vault/concepts/app-store-release-security-rejection-gates.md`
- **Source Lineage (`K1`)**: `claude-code-apple-skills/skills/app-store/rejection-handler/SKILL.md`, `skills/release-review/SKILL.md`, `skills/security/privacy-manifests/SKILL.md` (`[App-Store, Rejection, Privacy, Security, Release]`).
- **Essence & Mental Model (`K2`)**: App Store rejections rarely come from a single-line syntax bug; they come from mismatches across runtime feature behavior, `NS*UsageDescription` permission prompts (`权限用途是告示`), privacy disclosures/dialogs (`隐私弹窗是门卫`), account lifecycle flows, and App Store Connect screenshots/metadata (`商店截图是导览`). Treat App Review as a first-time user: if gatekeeper, notice, and tour guide contradict each other, the build is rejected.
- **Core Teaching Aids & Engineering Contracts (`K3`–`K5`)**:
  - **Boundary / Contract First (`边界 / 契约` —门卫、登机口、验收单, `K3`)**: Define who may enter and when failure triggers before writing implementation (`audit-source` & `verify-bundle-spec --strict` exit `2`).
  - **Lifecycle Ownership (`生命周期` —工单、搬家、出餐队列, `K4`)**: Every task, data flow, and UI state requires an explicit owner, cancellation path, and user-visible recovery path.
  - **Reproducible Evidence (`证据` —录像、指纹、profile, `K5`)**: Every release conclusion must be backed by reproducible build/archive/profile artifacts rather than subjective feel or verbal assurances.
- **Pain-Point FAQs (`K6`–`K11`)**:
  - *Q1: Why do working features still get rejected (`K6`, `K7`, `K10`)?* Permission purpose strings (`NS*UsageDescription`), `PrivacyInfo.xcprivacy`, App Store Connect Privacy Nutrition Label data collection declarations (`数据收集声明`), in-app account deletion (Guideline `5.1.1(v)`), and store description/screenshots (`商店描述` / `商店截图`) diverge from actual shipped runtime behavior.
  - *Q2: What privacy and security boundaries must align line-by-line (`K7`, `K8`, `K9`)?*
    1. **Required Reason APIs & Live Privacy Policy URL (`K8`, `DP-007`, `DP-008`)**: Declare every used `NSPrivacyAccessedAPITypes` category (`UserDefaults`, file timestamps, system boot time, disk space) with approved reason codes in `PrivacyInfo.xcprivacy`, and ship a live `https://` privacy policy URL.
    2. **SDK & First-Party Data Collection vs. Nutrition Labels (`K7`, `DP-010`)**: Reconcile `NSPrivacyCollectedDataTypes`, `NSPrivacyTracking`, `NSPrivacyTrackingDomains`, and third-party SDK `PrivacyInfo.xcprivacy` manifests against actual runtime/SDK data flows (`数据流`) and App Store Connect Nutrition Labels (`nutrition_label_data_types`). When tracking or `ATTrackingManager` is used (`K7`, `DP-010`), require `NSUserTrackingUsageDescription`, `NSPrivacyTracking == true`, and non-empty `NSPrivacyTrackingDomains`.
    3. **Contextual Permission Trigger Timing (`权限触发时机`, `K9`, `DP-009`)**: Never trigger `requestAuthorization`, `requestWhenInUseAuthorization`, `requestAlwaysAuthorization`, `AVCaptureDevice.requestAccess`, `ATTrackingManager.requestTrackingAuthorization`, or `UNUserNotificationCenter.current().requestAuthorization` on cold launch inside `App.init()`, `application(_:didFinishLaunchingWithOptions:)`, or root launch `.onAppear` without user-initiated context or pre-permission action.
    4. **Third-Party & External Links (`第三方链接`, `K9`, `DP-011`)**: Enforce `https://` on all outbound support/terms/privacy/web links (reject `http://` and placeholder/dead domains like `example.com`, `localhost`, `TODO`), and block unguarded external payment/checkout steering (`checkout.stripe.com`, `paypal.me`, `"subscribe on our website"`, etc. under Guideline `3.1.1` / `3.1.3`) unless gated by a verified storefront entitlement.
    5. **Store Metadata, Description & Screenshot Parity (`商店描述` / `商店截图` / `素材`, `K10`, `DP-011`)**: Reconcile every promised feature/capability in App Store description, promotional text, and screenshots against enabled build capabilities/routes (`enabled_build_capabilities`), rejecting placeholder copy (`TBD`, `Lorem ipsum`, `Coming soon`) or unshipped feature claims, and supply review demo credentials when login gates core flows (Guideline `2.1`).
  - *Q3: How to make release review repeatable (`K11`)?* Run deterministic checklist + `audit_debug_perf_release.py` against the real Release build artifact across all core flows instead of trusting `"it looks fine in my dev environment"`.
- **Immediate Actionable Checklist (`K12`–`K13`)**:
  1. **Final Archive/IPA Only (`K12`, `DP-008`)**: Run release review strictly against the exported `Release` `.xcarchive` / `.ipa`, never a `Debug` build.
  2. **5-Surface Cross-Check (`K6`–`K10`, `DP-007`–`DP-011`)**: Verify permission strings & trigger timing, `PrivacyInfo.xcprivacy` Required Reason APIs, `NSPrivacyCollectedDataTypes`/`NSPrivacyTracking` vs. Nutrition Labels, in-app account deletion, external links/payment steering, and store metadata/screenshots.
  3. **Risk Ledger & Owner Sign-Off (`K13`)**: Record every rejection risk, reproducible artifact evidence, and responsible remediation owner as a hard pre-submission release gate.
- **Source & Epistemic Boundary (`K14`–`K15`)**:
  - Distilled from local skill specs (`claude-code-apple-skills`) rather than official Apple API docs; concrete API behavior and rejection rules must be verified against current Apple SDK documentation, App Store Review Guidelines, and real build/archive outputs (`K14`).
  - Apply across all 3 lifecycle stages: pre-coding planning, mid-implementation review, and pre-release acceptance (`K15`).
