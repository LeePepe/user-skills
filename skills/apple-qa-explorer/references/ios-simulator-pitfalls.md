# iOS 26/27 Simulator Runtime Pitfalls & Bug-First Evidence

Hard-won runtime traps validated on iOS 26/27 Simulators (`DeviceHub.app` / `com.apple.dt.Devices` replaces legacy `Simulator.app` in Xcode 27).

## 1. Full Software Keyboard (`com.apple.keyboard.preferences`)
- Headless `xcrun simctl boot` defaults to the `55pt` minimized hardware-keyboard shortcut bar (`keyboardFrame.height <= 100`), hiding the rounded software keyboard.
- iOS 26/27 reads `AutomaticMinimizationEnabled` from **`com.apple.keyboard.preferences`** (NOT `com.apple.Preferences` or `com.apple.iphonesimulator` when GUI is closed).
- Always run `enable_simulator_software_keyboard(sim_udid)` before keyboard tests:
  ```bash
  xcrun simctl spawn <UDID> defaults write com.apple.keyboard.preferences AutomaticMinimizationEnabled -bool false
  xcrun simctl spawn <UDID> defaults write com.apple.keyboard.preferences HardwareKeyboardLastSeen -bool false
  ```
- Require `keyboardFrameHeight > 200` before grading any pass/bug keyboard verdict; otherwise stay `INCONCLUSIVE`.

## 2. Composited `simctl io screenshot` vs UIKit `drawHierarchy`
- `UIView.drawHierarchy` **omits** out-of-process system `UIKeyboard` windows AND can capture GPU-composited `WKWebView` layers as blank white (causing false-positive blank-page alerts on rendered pages).
- Always grade `blankSurfaceProbe` and `keyboardCornerProbe` on post-settle **`xcrun simctl io <udid> screenshot`** (`screenshotSource: "simctl_composited"`):
  - **Blank surface (`blankSurfaceProbe`)**: Flag `QA-005` only when `visibleWebViewLoading == false`, `compositedBodyUniformRatio >= 0.96`, `meaningfulNativeText == false` (sampled strictly in active `topViewController.view`, never hidden background VCs in `UIWindow`), and (`visibleWebViewCount == 0` or `visibleWebViewTextLength == 0`).
  - **Keyboard-corner light bleed (`keyboardCornerProbe`)**: On dark canvases (`L_bg < 0.25`) where SwiftUI `.environment(\.colorScheme, .dark)` sits inside a `.light` `UIHostingController`, flag `keyboard_corner_light_bleed` (`QA-005`) when `keyboardFrameHeight > 200` and `L_topLeft > 0.75` or `L_topRight > 0.75`; archive zoomed corner crops alongside full screenshots.

## 3. Web Components Shadow DOM (`el.shadowRoot`)
- Modern feeds (e.g. `superapp.msn.com/homepagefeed`) render cards and vertical `⋮` overflow menus inside **Shadow DOM**, where `document.querySelectorAll('a,button')` returns 0 even when cards are visibly rendered.
- Always traverse `el.shadowRoot` recursively when inspecting or clicking WebView feeds.

## 4. SwiftUI & UIKit Driver Traps
- **Never use private KVC (`UITapGestureRecognizer._targets`)**: crashes/hangs action dispatch on SwiftUI/UIKit views.
- **SwiftUI `TextField(.onSubmit)`**: `textField.insertText` + synchronous `textFieldShouldReturn` runs before SwiftUI flushes `@Binding`; dispatch `.editingChanged` + `textDidChangeNotification` (or a `#if DEBUG` submit hook invoking `viewModel.submit()`) and assert destination navigation.
- **SwiftUI hosted controls**: controls like camera mode selectors use SwiftUI `Button`s inside `UIHostingController`; walk SwiftUI accessibility elements or invoke the explicit mode switcher rather than UIKit-only subview scans.
- **Scene state serialization**: serialize `UIScene.ActivationState` as named strings (`"foregroundActive"`), never raw integers (`0`/`1`).

## 5. Honest 2×2 Matrix, Programmatic Receipts & Bug-First Proof
- **No inflated `Auto_PASS` (`qaMatrixAudit`)**: Failed actions (`actionSucceeded == false`), non-`foregroundActive` scenes, unauthenticated `requiresMSA` cases (`ENV_BLOCKED`), and minimized keyboards must stay out of `TP/FP/FN/TN`.
- **Explicit persistent-state reset**: Cold-launching an app does **not** reset persisted `UserDefaults` flags such as `InPrivate` mode; always send an explicit `toggle_private_mode: off` in Normal profiles so they never inherit stale Private mode from a prior cell.
- **Status bar invisibility (`statusBarContrastProbe`)**: Sample both the clock (`x: 10..30%`, `y: 1.5..5.5%`) and right icons (`x: 70..95%`, `y: 1.5..5.5%`) on composited PNGs; flag `dark_on_dark_status_bar` (`bg < 0.22`, `p98 < 0.28`, `p02 < 0.05`) or `light_on_light_status_bar` (`bg > 0.82`, `p02 > 0.75`).
- **Programmatic receipts**: Generate human `receipt.md` directly from `wave-findings.json` so counts and verdicts never contradict raw results.
- **Bug-First with Screenshot + MP4 Video**: Never auto-fix product code before verifying real visual proof. Record an H.264 MP4 repro video (`simulator_record_video_command`, stopped via `SIGINT` to flush the MP4 `moov` atom) plus step screenshots/crops, attach them to a filed Bug work item for human verification first, and fix only after explicit owner confirmation.

## 6. ExP Flight A/B Attribution & Locale/RTL Matrix Expansion
- **Flight injection (`--qa-flights` / `set_flights`)**: In `#if DEBUG` builds (e.g., Sapphire's `ExpFlightManager.updateFlights(with: ["setFlight": "-,<f1>,<f2>"])`), clear overrides with `"-"` for Control and inject `"-,<flight>"` for Treatment at launch before the first view renders, echoing active `expFeatures` back in the runtime snapshot.
- **A/B differential attribution (`compute_flight_ab_attribution` / `flightABProbe`)**: Run identical `(surface, theme, privacy, content_size, locale)` cells under Control (`OFF`) vs Treatment (`ON`):
  - `CLEAR -> DETECTED` = **`FLIGHT_REGRESSION`** (attach side-by-side OFF vs ON screenshots + MP4);
  - `DETECTED -> DETECTED` = **`BASELINE_ISSUE`** (never misattribute an existing bug to a new flight);
  - Any `UNREACHABLE` / `INCONCLUSIVE` arm = **`INCONCLUSIVE`** (never blame a flight without a clean Control).
- **Locale & RTL (`simulator_locale_launch_args`)**: Pass `-AppleLanguages "(ar)" -AppleLocale ar_SA` (RTL mirror), `de-DE` (long-word truncation), and `en-US` via `xcrun simctl launch` alongside `--qa-market` and `--qa-flights` in pairwise config-driven matrices.
