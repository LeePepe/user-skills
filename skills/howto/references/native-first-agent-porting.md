# Native-to-X · Build native. Port with agents.

## When to read / deterministic entry

For native port / cross-platform / port to HarmonyOS / port to Android / 跨平台移植 / 原生移植, run:

```bash
python3 skills/howto/scripts/howto_flow.py --lookup "native port" --json
python3 skills/howto/scripts/howto_flow.py --reuse-manifest "port to HarmonyOS" --json
python3 skills/howto/scripts/howto_flow.py --scaffold-tuple "port to Android" --json
python3 skills/howto/scripts/howto_guard.py validate-recipe --file <recipe.md>
```

This is a composite recipe using existing `E1` feature intake and `E7 -> E6 -> E4 -> E9` nodes from [workflow-hub](../../workflow-hub/references/how-to-nodes.md), not a new node or UI framework. `my-designer` owns pure visual/interaction specs; `team-lead` owns implementation dispatch and isolated Worktrees; `apple-qa-explorer` supplies runtime evidence. Designers never own build/compiler instructions.

## Principle: Native Master First, not framework compromise

For craft-sensitive consumer products, **never start with a lowest-common-denominator cross-platform UI wrapper** that sacrifices 120Hz physics, platform typography, haptics or safe-area ergonomics. Perfect one source, then translate its intent. Shared domain logic is welcome; flattening native interaction into the weakest platform's capabilities is not.

“Hours” is the bounded Agent porting iteration target after source acceptance, not a guarantee of production readiness or permission to skip verification. Track elapsed time, scope and blockers in the R10; missing device/API support blocks acceptance rather than weakening parity.

## Four stages · E7 -> E6 -> E4 -> E9

### 1 · E7: Perfect Single Native Source

Choose **one primary native master**: canonical iOS SwiftUI or a working interactive single-file HTML prototype. Polish hierarchy, springs, direct manipulation, haptics and touch/keyboard/pointer behavior until Owner taste passes. An HTML source must be interactive, not a static screenshot; it does not certify target-native haptics or 120Hz behavior. Keep the approved source implementation runnable and record its commit SHA. No simultaneous lowest-common-denominator redesign.

### 2 · E6: Freeze Baseline — three artifacts before any port

Freeze the three files/asset sets against that source SHA; record immutable paths and SHA256 hashes in the port brief. `my-designer` specifies appearance and motion using its [appearance ledger](../../my-designer/references/appearance-ledger.md), [interaction layering](../../my-designer/references/interaction-layering.md) and [navigation evidence contract](../../my-designer/references/navigation-evidence-contract.md).

| Frozen artifact key | Required content |
|---|---|
| `visual_tokens` | 60-30-10 semantic color roles, typography scale, spacing/radius tokens; one icon family plus documented domain exceptions; system appearance mapping |
| `state_machine` | Explicit Loading / Empty / Sparse / Full / Error / SWR states; events, guards, navigation/back/cancel transitions, edge-case fixtures; Prepare -> Face travel direction -> Leave surface -> Landing response poses and Reduce Motion fallback |
| `screenshot_baseline` | Golden screenshots **and video** for rendered states/transitions, viewport/scale/appearance/device metadata; approved platform adaptation delta list, not unreviewed drift |

Do not treat artifact names alone as proof: the Writer reads real frozen paths, verifies hashes, and reproduces the source state. The recipe guard checks declarations, not file existence, source quality or rendered parity. Baseline changes require Owner approval and a re-frozen bundle before resuming the port.

### 3 · E4: Port with Agents in Hours

`team-lead` passes **working source repository + source SHA + frozen three-artifact bundle** to an isolated Worktree Coding Agent Writer per target, with non-overlapping Owned Paths. Preserve domain logic, fixtures, state transitions and visual token meaning 1:1; do not copy source-platform chrome blindly. Reuse shared components only where they preserve these invariants.

| Target | Worker surface | Platform-idiomatic adaptation |
|---|---|---|
| HarmonyOS | ArkTS / ArkUI | Native back/gesture chrome, safe areas and device conventions |
| Web | Semantic HTML/CSS and viewport | Responsive semantic viewport, keyboard/focus, touch and pointer parity |
| macOS | AppKit / SwiftUI | NavigationSplitView/sidebar + toolbar, keyboard/pointer and window resizing; not an iOS tab bar clone |
| Android | Jetpack Compose | Native back/predictive-back and gesture/navigation chrome, insets and accessibility |

Brief acceptance lists source-to-target mapping, approved deltas, runtime/device matrix and missing native APIs. Preserve the source branch; each Writer returns changed paths, commit SHA, exact test commands, screenshots/video and R10. A port that cannot implement an approved interaction returns a blocker to the TL, not a silent fallback to a wrapper.

### 4 · E9: Per-Platform Parity & Worst-of-Platforms Gate

1. Replay identical fixtures/events on source and every requested target: compare states, edge cases, navigation, cancellation and SWR continuity.
2. Compare rendered screenshots side by side with the frozen golden baseline; review video for springs, pose changes, haptics proxies and Reduce Motion. Run native runtime checks via `apple-qa-explorer`, visual review via `my-designer`; rendered evidence is mandatory, regex-only checks are insufficient.
3. Score each requested platform against the same approved rubric. **Worst-of-Platforms = `min(platform_scores)`**, never an average. Missing evidence or a broken requested target blocks the whole port; never omit it from the denominator. Thresholds and zero-score vetoes remain the design contract's, not a new howto scoring system.
4. Return parity matrix, approved adaptation deltas, failed checks and source/target SHAs to `G1` / `I5` for Owner acceptance. Only then keep the port; never retroactively weaken the frozen source to hide a bad target.

## Copyable five-tuple recipe

- **Inbound**: E1 approved Native-to-X request; working native source repo and Owner taste receipt.
- **Internal**: Perfect one native master first; freeze visual_tokens + state_machine + screenshot_baseline before porting. Never start with a lowest-common-denominator cross-platform UI wrapper. Pin the source SHA and artifact hashes; adapt native navigation, not domain/state/token meaning.
- **Calls**: E7 -> E6 -> E4 -> E9; isolated Worktree Writer ports 1:1 to HarmonyOS / Web / macOS / Android; compare golden screenshots/video and state fixtures; gate on min(platform_scores).
- **PointsTo**: G1 / I5 with parity matrix, platform deltas and R10; any broken platform blocks acceptance.
- **Trigger & Notify**: Manual; source/bundle gaps or unsupported native behavior notify Owner P0; verified keep/merge receipt P1.

The guard deterministically rejects declared wrapper compromises, missing native master/freeze/artifacts, or explicit freezing bypasses. Keep the affirmative freeze-before-port contract in `Internal`; a prohibition such as “never skip screenshot_baseline” is not proof of a frozen baseline. The guard does not replace state tests, screenshot inspection or physical-device performance verification.
