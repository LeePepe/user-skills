# TaskGroup: first result versus structured scope exit

Source: `swift-taskgroup-cancellation-structured-concurrency.md` (TK19 K1–K14). Card 2 extension; gate `CS-014` in `audit-source` / `verify-swift62-migration`.

## Lifetime and race contract

- **K1–K3:** `group.next()` retrieves the next completed result, not the next input. Both `withTaskGroup` and `withThrowingTaskGroup` await **all** children before scope exit; fetching a winner is not completing cleanup, and children cannot outlive this scope.
- **K4, K8:** `cancelAll()` broadcasts cancellation; it never kills arbitrary synchronous work. Tail latency is approximately `t_first + t_slowest_cleanup` (remaining cleanup after first completion), **not** simply the minimum request latency. Cancel stragglers promptly and bound their cooperative exit.
- **K5, K10:** `addTaskUnlessCancelled` returns `Bool`: false means **not added**. Bind/check it and record a skipped count; never report nonexecution as success. Ordinary `addTask` after group cancellation still creates an immediately-cancelled task.
- **K6:** Use `withThrowingTaskGroup` when failures/`CancellationError` must propagate. Define first-completion versus **first-success** semantics: an early failure must not accidentally win a success race; collect failures or wrap child outcomes as `Result` as appropriate.
- **K7, K11:** Completion scheduling is nondeterministic. Assert winner rules/result sets, not submission order or arbitrary wall-clock sleeps.
- **K9, K12:** Test the desired lifetime first. Check `Task.checkCancellation()` / `Task.isCancelled` within child loops, pagination, recursion and batch work, and before/after suspension. Pass cancellation into the actual network library; recheck state after `await`.
- **K13:** Acceptance measures side-effect cessation, bounded cleanup, all children exited and diagnostic evidence, not just fast return.
- **K14:** [Apple TaskGroup](https://developer.apple.com/documentation/swift/taskgroup.md) and [TSPL Concurrency](https://docs.swift.org/swift-book/documentation/the-swift-programming-language/concurrency/) are authoritative; runtime-verify a network library's cancellation behavior.

```swift
return try await withThrowingTaskGroup(of: Outcome.self) { group in
    defer { group.cancelAll() } // Covers normal early exits and errors.
    for request in requests {
        let added = group.addTaskUnlessCancelled {
            try Task.checkCancellation()
            let result = try await request.run()
            try Task.checkCancellation()
            return result
        }
        if !added { recordSkippedRequest() }
    }
    while let result = try await group.next() {
        if result.isSuccess { return result }
    }
    throw AllRequestsFailed()
}
```

This outline assumes failures represented as nonthrowing `Outcome` are distinguished from truly throwing failures according to the product race policy. A thrown child error can end `next()` before another child succeeds; do not copy the outline without defining that policy. Resource-specific cleanup still belongs to each child; the `defer` is not proof of responsiveness.

## Controllable clock/latch three-path unit test contract

| Path | Arrange without scheduler assumptions | Assert before accepting return |
|---|---|---|
| First success | Start all children behind individual gates; release chosen success, keep losers pending | Correct winner/priority, losers observe cancellation, each cleanup latch signals, no later effects |
| All fail | Release controlled failures in variable orders | Defined aggregate/domain error; no unhandled child errors; every started child exited |
| Parent cancel | Wait for all starts; cancel parent before releasing work | `CancellationError`/documented cancellation result propagates; no new work admitted; all started children stopped |

Use a cancellation-aware fake clock/gate that releases suspended losers on cancellation; an unresponsive continuation can itself deadlock the test. Capture start/stop/side-effect counts with actor-safe instrumentation. Test cancelled-before-add (`added == false`) separately from started-then-cancelled. Repeat controlled release permutations; real time is only a generous hang watchdog, not the race oracle.

`CS-014` flags lexical `next()` early returns without cancellation and ignored/discarded `addTaskUnlessCancelled` results inside known group closures. Prefer a top-level `defer { group.cancelAll() }`: cancellation in only one branch is insufficient. Cross-function helpers, aliases, and control-flow-heavy returns require review and the tests above; this token scanner is not a path-sensitive Swift compiler.
