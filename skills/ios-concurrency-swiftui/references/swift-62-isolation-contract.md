# Swift 6.2: explicit execution-context migration

Source: `swift-62-concurrency-isolation-contract.md` (TK16, all 35 points). Gate: `CS-013`, `verify-swift62-migration`. These are **configuration-dependent** language semantics, not an unconditional claim about every target compiled with a recent compiler.

## Migration point register

| Point | Contract |
|---|---|
| K1 | Treat departure from isolation as a deliberate API decision, not an automatic consequence of `async`. |
| K2 | Record exact target/package/compiler setting `-default-isolation MainActor`; scope it per target, not globally by assumption. |
| K3 | UI/script targets may adopt a MainActor baseline to reduce redundant explicit annotations. |
| K4 | Inventory which entry points still need explicit `@MainActor`, especially cross-module protocol and callback boundaries. |
| K5 | Record exact upcoming feature `NonisolatedNonsendingByDefault` and whether it is enabled. |
| K6 | With that feature's semantics enabled, `nonisolated async` inherits the caller's isolation instead of automatically hopping to the generic executor. |
| K7 | This avoids accidental actor crossings/context switches and unsafe value transfers; it does not provide free parallelism. |
| K8 | `async` is not a background-thread promise. |
| K9 | `await` permits suspension; neither executor placement nor a thread hop follows merely from its spelling. |
| K10 | `@concurrent` on an async function explicitly leaves caller actor isolation for concurrent-executor execution. |
| K11 | Apply it selectively to real heavy computation, decoding or heavy-I/O boundaries. |
| K12 | Keep expensive synchronous work off the UI actor; asynchronous network waiting itself is not blocking I/O. |
| K13 | Review pure `Sendable` input/output values (or compiler-proven safe transfer) at the boundary. |
| K14 | Do not capture/write actor-owned mutable caches or UI state off actor; copy values and return results to their owner. |
| K15 | Default MainActor establishes ownership; independent work may leave explicitly rather than serializing everything. |
| K16 | First capture baseline diagnostics, then enable upcoming-feature migration diagnostics in a separate reviewed step. |
| K17 | Review each fix-it/compatibility diff; no blind bulk migration of execution semantics. |
| K18 | Resolve isolation/Sendable warnings; don't disable diagnostics or blanket `@unchecked Sendable` to obtain green builds. |
| K19 | Cancellation is cooperative, not preemptive termination. |
| K20 | Work must actively invoke `Task.checkCancellation()` or a justified `Task.isCancelled` exit. |
| K21 | Put checkpoints inside long CPU/recursive/batch loops. |
| K22 | Check at pagination boundaries before and after each request suspension. |
| K23 | Check before and after decoding; split huge synchronous decode batches if cancellation latency is excessive. |
| K24 | Test legal UI/MainActor updates as a behavior axis. |
| K25 | Test background computation and correct actor delivery of its value. |
| K26 | Test cancellation/lifecycle boundaries and absence of post-cancel effects. |
| K27 | Keep isolation/data-race diagnostics as a distinct validation axis. |
| K28 | Require all four axes together in the migration matrix below. |
| K29 | Compilation alone is not concurrent behavior evidence. |
| K30 | UI state mutations occur only on its owning isolation domain. |
| K31 | Measure actual MainActor responsiveness under load; compare the baseline. |
| K32 | Thread count is **not** a success metric; responsiveness and legal state mutation are. |
| K33 | Make execution context readable: default isolation is the safety baseline; `@concurrent` is explicit performance intent. |
| K34 | Ground version-specific claims in the [Swift 6.2 release](https://www.swift.org/blog/swift-6.2-released/). |
| K35 | Check the current [nonisolated-nonsending migration diagnostic](https://docs.swift.org/latest/documentation/diagnostics/nonisolated-nonsending-by-default/). |

## Scope older advice explicitly

Older Swift 6.0 / SE-0338 advice that a **nonisolated async** function runs on the generic executor applies to the older semantics (without `NonisolatedNonsendingByDefault`). Do not reuse it as a Swift 6.2 background-work recipe when the feature is enabled. `nonisolated` **synchronous** functions are not background dispatch either. A dedicated actor serializes its state; it is not a guarantee of a separate OS thread. Both default isolation and the upcoming feature must be captured from real build settings.

SwiftPM settings are `.defaultIsolation(MainActor.self)` and `.enableUpcomingFeature("NonisolatedNonsendingByDefault")` for supported tools versions. Route edits to manifests/Xcode settings and actual builds through `xcode-cli`; do not infer settings from a source comment or compiler version alone.

```swift
@concurrent
func decodeBatch(_ data: Data) async throws -> Payload {
    try Task.checkCancellation()
    let value = try JSONDecoder().decode(Payload.self, from: data)
    try Task.checkCancellation()
    return value // Payload: Sendable, no captured UI/cache mutation
}
```

A synchronous decode cannot be interrupted in its middle by the two checks; measure and bound batch size. At every suspension, revalidate actor invariants/cancellation before accepting a result.

## Pre/post compile snapshots and four-axis regression

Capture **before** and **after** compiler version, SDK, target/default isolation, upcoming feature list, strict-concurrency diagnostics and exact compile command/exit/log artifact. Preserve the warning diff and fix-it review. Current SDK declarations and real builds outrank this local non-official skill.

| Axis | Required reproducible behavior |
|---|---|
| `ui_actor` | UI writes stay on MainActor through success/error/recovery; actor assertions stay valid |
| `background_delivery` | Heavy work doesn't stall UI; result returns through the legal owner with stale-result rejection |
| `cancellation` | Cancel before/during loops, pagination and decoding; bounded cleanup and no late side effects |
| `data_race_diagnostics` | Complete concurrency diagnostics + targeted TSan/stress run; no suppressed/new unsafe sharing |

## CLI evidence schema

Run `verify-swift62-migration --path Sources --evidence migration.json --strict`. It executes source gates and validates **recorded** evidence shape, not the truth of logs. Source-only runs report `evidence_checked: false` and cannot close migration acceptance. Each `Run` is an object with nonempty `command`, integer `exit: 0`, and concrete `evidence` (log path/hash + observed assertion/result). Do not use booleans as exit codes.

- Root: `sdk_documentation` (current SDK URL/version), `build: Run`, `before: Snapshot`, `after: Snapshot`, `reviewed_fixits` (reviewed diff/result), `responsiveness` (pre/post measured latency under load), `matrix`.
- Each `Snapshot`: `compiler`, `sdk`, `default_isolation` (e.g. `MainActor` or explicit `nonisolated`), `upcoming_features` (string array, empty allowed when disabled), `compile: Run` (includes diagnostic log).
- `matrix` has four required keys from the table; each value is a `Run` with actual behavioral evidence. No arbitrary thread-count target substitutes for an axis.
- Use real current SDK/build outputs; baseline flags may legitimately differ from post-migration flags. Keep the diff, rather than forcing identical settings.

`CS-013` identifies potentially caller-isolated `nonisolated async` heavy work, obvious `@concurrent` self mutation, and unchecked child loops. It cannot resolve inferred isolation, global state, interprocedural purity, arbitrary networking cancellation or build flags. It is a migration-risk heuristic: use diagnostics and the four-axis matrix to settle legality/performance, not lexical matches alone.
