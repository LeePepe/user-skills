# Debugging, Performance & Release Gate Cards (`TIA-3` Cards 6–9)

Distilled reference drawer for [`SKILL.md`](../SKILL.md). Every rule maps 1-to-1 to Cards 6–9 in `knowledge-vault/concepts/`.

---

## Card 6: `knowledge-vault/concepts/ios-debugger-review-swarm.md`
- **Source Lineage**: `dimillian-skills/ios-debugger-agent`, `bug-hunt-swarm`, `review-swarm`.
- **Essence**: Separate reproduction, call-path tracing, regression origin, and minimal proof experiments for deterministic replay.
- **Pain-Point FAQs**:
  - *Why not patch first?* Without device/OS/input, expected-vs-actual, and regression boundaries, fixes mask causes.
  - *How to partition a swarm?* Assign behavior, reliability/perf, security/privacy, and test-contract axes; retain only `file:line` + proof findings.
  - *Minimal proof?* Freeze view identity, bypass cache, or inject a clock to falsify one competing hypothesis.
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
  - *Cache slowdown?* Unbounded `NSCache` (no `countLimit`/`totalCostLimit`) or contended dictionaries increase memory/eviction/locking costs. Measure hit rate, allocations, and main-thread time together.
  - *Excessive updates?* Use `Self._printChanges()` / SwiftUI Instruments for unstable identity or broad observation; cross-check Time Profiler and Allocations.
  - *When not to optimize?* Off-critical-path hotspots or complexity without measurable frame/memory gains.
- **Immediate Checklist**:
  1. Record cold-start, scroll hitch, interaction latency, and peak memory baselines first.
  2. Modify exactly one variable per experiment and archive before/after trace numbers.
  3. Encode numeric regression budgets (frame budget `<= 16.6ms` / `8.3ms` ProMotion, peak memory ceiling) into automated checks.

---

## Card 8: `knowledge-vault/concepts/macos-swiftpm-menubar-packaging.md`
- **Source Lineage**: `dimillian-skills/macos-spm-app-packaging`, `macos-menubar-tuist-app`.
- **Essence**: Shipping a `.xcodeproj`-less macOS MenuBar `.app`: `swift build` -> `.app` bundle & resources -> `Info.plist` (`LSUIElement`) -> custom `NSPanel` fullscreen contract (`.nonactivatingPanel` + `.canJoinAllSpaces` + `.fullScreenAuxiliary`) -> Developer ID signing + notarization + stapling -> smoke test.
- **Pain-Point FAQs**:
  - *Why does double-click fail when `swift run` works?* Missing `Bundle.module` / resources / `Info.plist`, wrong arch, or `currentDirectoryPath` assuming repo cwd.
  - *Why does clicking the MenuBar icon in a full-screen Space fail or switch desktops (`DP-006`)?* Custom `NSPanel` without `.nonactivatingPanel` in `styleMask` and `[.canJoinAllSpaces, .fullScreenAuxiliary]` in `collectionBehavior` steals activation instead of overlaying the full-screen app.
  - *When to sign/notarize?* In the packaging script immediately after assembly, not release day.
- **Immediate Checklist**:
  1. Automate `swift build -c release` -> bundle assembly -> non-repo-cwd launch smoke test.
  2. Verify `CFBundleIdentifier`, `CFBundleShortVersionString`, `LSUIElement`, resource bundles, and `lipo -archs`.
  3. Configure MenuBar `NSPanel` with `.nonactivatingPanel` and `[.canJoinAllSpaces, .fullScreenAuxiliary]` (`DP-006`), and inject signing/notarization via env vars.

---

## Card 9: `knowledge-vault/concepts/app-store-release-security-rejection-gates.md`
- **Source Lineage (`K1`)**: `claude-code-apple-skills/skills/app-store/rejection-handler/SKILL.md`, `skills/release-review/SKILL.md`, `skills/security/privacy-manifests/SKILL.md` (`[App-Store, Rejection, Privacy, Security, Release]`).
- **Mental Model (`K2`)**: Treat App Review as a first-time user: runtime behavior, `NS*UsageDescription` notices, privacy gatekeepers, account lifecycle, and store screenshot tours must agree.
- **Contracts (`K3`–`K5`)**: Define failure boundaries first (`audit-source` / `verify-bundle-spec --strict` exit `2`); give tasks/data/UI states an owner, cancellation and recovery path; retain reproducible archive/profile evidence, not verbal assurances.
- **Pain-Point FAQs (`K6`–`K11`)**:
  - *Why do working features get rejected (`K6`, `K7`, `K10`)?* Runtime behavior, permissions, privacy declarations, account deletion (`5.1.1(v)`), and store screenshots disagree.
  - *What must align (`K7`–`K10`)?*
    1. **Required Reason APIs (`K8`, `DP-007`, `DP-008`)**: Declare used `NSPrivacyAccessedAPITypes` (UserDefaults, file timestamps, boot time, disk space) with approved reasons in `PrivacyInfo.xcprivacy`; provide a live HTTPS privacy URL.
    2. **Data disclosures (`K7`, `DP-010`)**: Reconcile `NSPrivacyCollectedDataTypes`, `NSPrivacyTracking`, `NSPrivacyTrackingDomains`, and SDK manifests with runtime data flows and Nutrition Labels (`nutrition_label_data_types`). Tracking/`ATTrackingManager` requires `NSUserTrackingUsageDescription`, tracking true, and non-empty domains.
    3. **Permission timing (`K9`, `DP-009`)**: No contextless authorization request in `App.init()`, `application(_:didFinishLaunchingWithOptions:)`, or root `.onAppear`. Require user action/pre-permission context for location, camera, tracking, and notification prompts.
    4. **External links (`K9`, `DP-011`)**: Require live HTTPS support/terms/privacy links; reject `http://`, `example.com`, `localhost`, `TODO`. External checkout/payment steering requires a verified storefront entitlement (Guideline `3.1.1` / `3.1.3`).
    5. **Metadata parity (`K10`, `DP-011`)**: Match description/promotional text/screenshots to `enabled_build_capabilities`; reject unshipped claims and `TBD` / `Lorem ipsum` / `Coming soon`. Supply review demo credentials for login-gated flows (`2.1`).
  - *How is review repeatable (`K11`)?* Run deterministic checks against real Release artifacts, not a development build.
- **Immediate Actionable Checklist (`K12`–`K13`)**:
  1. **Final Archive/IPA Only (`K12`, `DP-008`)**: Run release review strictly against the exported `Release` `.xcarchive` / `.ipa`, never a `Debug` build.
  2. **5-Surface Cross-Check (`K6`–`K10`, `DP-007`–`DP-011`)**: Verify permission strings & trigger timing, `PrivacyInfo.xcprivacy` Required Reason APIs, `NSPrivacyCollectedDataTypes`/`NSPrivacyTracking` vs. Nutrition Labels, in-app account deletion, external links/payment steering, and store metadata/screenshots.
  3. **Risk Ledger & Owner Sign-Off (`K13`)**: Record rejection risks, artifact evidence, and remediation owners before submission.

### Saber Lesson 7 — Pre-Submission 3-Step QA (`DP-012`)

Execute **01 Self-verify -> 02 Fresh eyes -> 03 Fix + recheck** in order:
1. **Self-verify** every core flow on the signed **Release** candidate, physical device or simulator archive: `audit-source`, `verify-bundle-spec`, cold-start permissions, offline/error recovery, purchase/restore, and account deletion.
2. **Fresh Eyes** must NOT be the implementer: use a zero-hint person or cross-vendor `fresh_eyes` agent plus `apple-qa-explorer` runtime/screenshot evidence. Run a **No-Walkthrough 3s discoverability** pass to catch confusing copy, understated controls, blind spots, and broken edge flows; never coach the reviewer.
3. **Fix + recheck** every P0/P1 finding on the **exact candidate build**; record `rechecked_on_candidate_build: true` and `open_findings: 0`. Retain build identity, reviewer, findings, and recheck evidence. Any candidate change invalidates prior acceptance.

JSON `pre_submission_qa` (or `require_three_step_qa: true`) opts into the gate. Each named stage accepts `true` as a completed-stage attestation, or `{ "passed": true, ... }`. Fresh Eyes objects require `reviewer`/`agent` or `independent: true`; self-review and explicit `independent: false` fail. Fix objects require integer-zero `open_findings` or `unresolved_findings`; any nonzero count fails. When `findings_found > 0`, require `rechecked: true` or `rechecked_on_candidate_build: true` (the stage boolean also attests recheck); explicit false rechecks always fail. Optional `stage_order` must match the three keys below.

### Saber Lesson 10 — Computer Use ASC + domestic ICP readiness (`DP-013`)

Use **Computer Use / browser/API automation** for repetitive App Store Connect plumbing. Keep final **Submit for Review** gated on QA, checklist pass, and owner sign-off; automation must not bypass acceptance.
- `asc_automation_checklist` (aliases `asc_checklist`, `computer_use_asc`) requires all five booleans true: `build_attached`, `export_compliance_declared`, `metadata_complete` (age rating, review notes/demo credentials included), `screenshots_attached` (device/screenshot parity), and `privacy_manifest_verified` (`PrivacyInfo.xcprivacy` vs Privacy Nutrition Labels). Every supplied alias is checked, so conflicting payloads cannot mask failure.
- **China Mainland App Store / ICP 备案 / App 备案号**: `china_mainland_storefront: true`, or `CN` in `storefronts` / `regions`, requires a verified **MIIT App ICP filing number** such as `沪ICP备2026012345号-1A` / `京ICP备2026012345号-2A`, not a website-only ICP number or `TBD`, `pending`, `办理中`. Require `icp_filing_status: "approved"` / `"verified"` or `icp_filing_verified: true`; contradictory pending/false evidence fails. Require `icp_entity_matches: true` AND `icp_domain_matches: true` (or `icp_entity_domain_consistent: true`), backed by filing/entity/domain evidence.

Merge this opt-in fragment into the existing Release spec, then run `verify-bundle-spec --strict`:
```json
{
  "pre_submission_qa": {
    "implementer": "writer",
    "self_verify": true,
    "fresh_eyes": {"passed": true, "reviewer": "independent-reviewer"},
    "fix_and_recheck": {"passed": true, "findings_found": 2, "open_findings": 0, "rechecked_on_candidate_build": true}
  },
  "asc_automation_checklist": {
    "build_attached": true, "export_compliance_declared": true,
    "metadata_complete": true, "screenshots_attached": true, "privacy_manifest_verified": true
  },
  "storefronts": ["CN"],
  "icp_filing_number": "沪ICP备2026012345号-1A", "icp_filing_status": "approved",
  "icp_entity_matches": true, "icp_domain_matches": true
}
```

Legacy payloads omitting the new opt-in keys remain unchanged. These gates apply to `app_store` and `both`, not direct `macos_menubar` distribution. The CLI validates supplied evidence, not live ASC/MIIT records; verify against current official requirements and retain automation read-back. Passing reduces rejection risk, never guarantees Apple approval.

- **Source Boundary (`K14`–`K15`)**: Local `claude-code-apple-skills` + Saber Lessons 7/10 are guidance, not official API docs. Verify current Apple SDK/Review Guidelines and archive evidence at planning, implementation review, and release acceptance.
