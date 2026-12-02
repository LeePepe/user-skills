# AsyncStream: admission, loss and external resource lifetime

Source: `asyncstream-backpressure-lifecycle-contract.md` (TK06, K1–K33). Gate: `CS-012`, `check-stream-contract`; all source flags match `audit-source`.

## Choose semantics before queue size

| Class | Default delivery contract | Policy and acceptance |
|---|---|---|
| Events | Every payment/notification event matters | Persist/ack or prove a bounded non-dropping rate; no silently lossy buffer |
| Commands | Every accepted command has a disposition | Durable queue + acknowledgement/rejection; distinguish admission from execution |
| State | Obsolete intermediate values may drop | `.bufferingNewest(1)`; a slow consumer eventually sees final state |
| Progress | Old progress may drop | `.bufferingNewest(1)` or explicit n; final completion/error is a separate reliable state |

`AsyncStream` is synchronous producer admission, **not suspending backpressure**. Bounded buffering alone does not slow the producer. Use an acknowledged actor/channel or persistence if loss is unacceptable. Explicit `.unbounded` is not proof of bounded memory.

## Complete TK06 point register

| Point | Required implementation / test contract |
|---|---|
| K1 | Adapting callbacks to `for await` is insufficient; assign both flow control and external resource ownership. |
| K2 | Pass explicit `bufferingPolicy:` to construction / `makeStream`; never rely on the unbounded default. |
| K3 | Test capacity `n=1` with a paused consumer: latest-state convergence differs from delivery of every event. |
| K4 | `.unbounded` has no ceiling; record peak queue/memory under bursts. |
| K5 | Permit unbounded only with a documented, controllable production rate and lifetime. |
| K6 | `.bufferingOldest(n)` drops the incoming/new value when full. |
| K7 | Oldest buffering preserves earlier retained values and their order within a finite window, not all events forever. |
| K8 | `.bufferingNewest(n)` evicts the oldest queued value; keeps the newest n. |
| K9 | Latest-value buffering suits UI state, location and sensor readings. |
| K10 | Switch over `YieldResult`: `.enqueued`, `.dropped`, `.terminated`; include `@unknown default` where required by SDK. |
| K11 | `.enqueued` means buffered or delivered to an awaiting iterator, **not processed**. |
| K12 | Process sequentially on the consumer side with `for await`; spawning unbounded tasks there defeats the bound. |
| K13 | Processing completion needs a separate ack/actor protocol with IDs, failure and cancellation disposition. |
| K14 | Classify payments as events versus temperatures as state before selecting loss behavior. |
| K15 | Record capacity n and expected retained/dropped sequence in the test contract. |
| K16 | `onTermination` handles stream termination/cancellation; explicit `finish()` is distinct from merely breaking a retained iterator. |
| K17 | Cancelling a consumer Task cannot automatically stop independently owned hardware/listeners. |
| K18 | Stop monitor/listener from termination cleanup. |
| K19 | Remove the exact notification observer token once. |
| K20 | Invalidate/cancel the external timer once; no further ticks may produce effects. |
| K21 | Apple's monitor example binds stop to `onTermination`; use that lifetime relationship, not a forever-running producer. |
| K22 | Decide whether drops are legal **before** interpreting a loss count. |
| K23 | Count/assert `.dropped(element)` and its identity; do not silently discard the result. |
| K24 | Count/assert `.terminated` yields; delivery after consumer shutdown must be observable. |
| K25 | For real-time UI assert final-state convergence even if obsolete frames disappear. |
| K26 | Business events need actual non-dropping transport or durable persistence/replay. |
| K27 | Increasing capacity is not a correction for semantically forbidden event loss. |
| K28 | Extend events/state classification to commands/progress as in the table above. |
| K29 | Cancellation tests prove start exactly once, eventual stop, and no post-stop effects. |
| K30 | Every adapter records semantics → buffer policy → drop observation → termination cleanup. |
| K31 | Apply that four-part template to search suggestions, notifications, sensors and pagination, below. |
| K32 | Preserve [Apple AsyncStream](https://developer.apple.com/documentation/swift/asyncstream) lineage, including its monitor cleanup example. |
| K33 | Use current [BufferingPolicy documentation](https://developer.apple.com/documentation/swift/asyncstream/continuation/bufferingpolicy) to verify eviction semantics. |

## Race-safe resource owner

Install `onTermination` before registration/start where possible. Termination can race with token registration or an immediate callback; an actor or lock-protected `Sendable` lifetime owner must remember its stopped state and immediately dispose any token registered after stop. `stop()` is idempotent on finish, cancellation and explicit teardown. Do not capture non-Sendable observer tokens unsafely in the termination closure or introduce a continuation/resource retain cycle.

`break` alone is not a reliable external teardown protocol if stream/continuation remains retained. Explicitly stop via the owning scope (`defer`), cancel the consumer, finish the continuation as appropriate, release retained references, and test the actual adapter. `onTermination` may run in a different context: dispatch cleanup through its legal executor without creating an unowned cleanup task.

## Four scenario walkthroughs

1. **Search suggestions (state):** classify the visible result set as latest state, `bufferingNewest(1)`; tag queries, cancel obsolete requests and reject stale IDs. Pause consumption during rapid typing, count evictions, resume and require the latest query/result pair; termination cancels the subscription and outstanding query work.
2. **Notifications (events):** choose explicit `.unbounded` only for a proven low-rate/bounded lifetime observer; otherwise persist events or reject explicitly. Admit IDs, assert sequential processing and separate ack, remove the exact observer on termination. A full `.bufferingOldest(n)` is still lossy and cannot promise payments will all arrive.
3. **Sensors (state/progress):** register a synchronized monitor owner, choose `.bufferingNewest(1)`, count dropped old samples and terminated yields, stop monitor on cancellation. Burst while consumer is latched, then require final reading and exactly one start/stop, including cancellation-before-registration race.
4. **Pagination (commands + state):** each accepted page request needs explicit completion/rejection and cancellation; don't collapse page commands into latest-only buffering. Publish assembled snapshot/progress through a separate newest-state stream. Check cancellation before/after each await, cancel on route change, and test persistence/retry without duplicate pages.

## Slow-consumer / lifecycle acceptance matrix

| Test with controllable latch/clock | Required observation |
|---|---|
| Consumer stalled; producer emits beyond n | Oldest drops new; newest drops old; assert exact identities and bounded retained count |
| Latest-state burst, then resume | Final state converges; `.enqueued` does not count as processing ack |
| Event/command saturation | No silent loss: durable replay/ack or explicit admission failure |
| Cancel before start / during registration / after first element | One start, eventual one stop; late registration disposed; no post-stop side effects |
| Producer `finish()` / consumer cancel / explicit early exit | Cleanup remains idempotent; terminated yields visible; retained-stream early exit covered |
| Producer/consumer repeated start-stop | No retained observer/timer cycle; teardown count equals successful registrations |

`CS-012` checks explicit policy and recognizes common observer/timer/monitor adapters lacking an in-builder cleanup closure. It cannot prove arbitrary wrapper ownership, ack semantics, rate bounds or exactly-once disposal. Cross-function `makeStream` continuation cleanup needs manual tracing plus these runtime tests; a clean source scan is not a lifecycle proof.
