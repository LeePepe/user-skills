"""Additional bounded source gates for geometry, streams, isolation and native UI."""
from __future__ import annotations

import re
from typing import Any

from swift_source import calls, closing, declaration_scope, mask_swift

GEOMETRY = "apple-swiftui-geometry-change-threshold-contract"
STREAM = "asyncstream-backpressure-lifecycle-contract"
ISOLATION = "swift-62-concurrency-isolation-contract"
GROUP = "swift-taskgroup-cancellation-structured-concurrency"
ANIMATOR = "swiftui-keyframe-phase-animator-contract"
NATIVE = "expo-visual-grader-and-web-to-native-false-friends"
MOTION = "apple-design-and-game-feel"


def audit_contracts(source: str, label: str) -> list[dict[str, Any]]:
    code = mask_swift(source)
    literals = mask_swift(source, strings=False)
    findings: list[dict[str, Any]] = []

    def add(rule: str, slug: str, at: int, title: str, fix: str) -> None:
        findings.append({"file": label, "line": code.count("\n", 0, at) + 1,
                         "rule_id": rule, "diagnostic_key": f"{slug}:{rule}", "card_slug": slug, "severity": "high",
                         "title": title, "remediation": fix})

    for call in calls(code, r"\bon(?:Scroll)?GeometryChange\b"):
        start, end = declaration_scope(code, call.start)
        scope = code[start:end]
        state_pattern = r"@State\b(?:\s*\([^)]*\))?\s*(?:(?:private|fileprivate)\s+)?var\s+(\w+)"
        state = set(re.findall(state_pattern, scope))
        continuous_state = set(re.findall(state_pattern + r"\s*(?::\s*(?:CGRect|CGSize|CGPoint)\b|=\s*(?:CGRect|CGSize|CGPoint)\b)", scope))
        raw_type = bool(re.search(r"\bfor\s*:\s*(?:CGRect|CGSize|CGPoint|GeometryProxy|ScrollGeometry)\s*\.self", call.arguments))
        for block in call.closures:
            text = block.text(code)
            writes = [m for m in re.finditer(r"(?<![\w.])(?:self\.)?(\w+)\s*(?:\.[A-Za-z_]\w*\s*)?=(?!=)", text) if m.group(1) in state]
            raw_value = re.search(r"\.(?:frame\s*\(|size\b|contentOffset\b|visibleRect\b|contentSize\b)", text)
            if writes and (raw_type or raw_value or any(m.group(1) in continuous_state for m in writes)):
                add("CS-011", GEOMETRY, block.start, "Continuous raw geometry written into @State",
                    "Project GeometryProxy/ScrollGeometry in transform into minimal Equatable & Sendable Bool/enum state (visibleHeight / frame.height > 0.75); keep action local and edge-triggered.")
                break

    stream_pattern = r"\bAsync(?:Throwing)?Stream\b(?:\s*<[^{};\n]*?>)?(?:\s*\.\s*makeStream\b)?"
    for call in calls(code, stream_pattern):
        if not call.closures and not call.arguments and not code[call.start:call.end].rstrip().endswith(")"):
            continue  # A type annotation, not a stream construction.
        text = code[call.start:call.end]
        if "bufferingPolicy" not in call.arguments:
            add("CS-012", STREAM, call.start, "AsyncStream missing explicit bufferingPolicy",
                "Classify events/commands/state/progress; select .unbounded only with a bounded rate, or .bufferingOldest(n)/.bufferingNewest(n), and test capacity plus YieldResult.")
        external = re.search(r"\b(?:addObserver|addListener|scheduledTimer|Timer|DispatchSource|subscribe|sink|observe)\b|\b\w+\.(?:start|startMonitoring|startUpdatingLocation)\s*\(", text)
        cleanup = re.search(r"\bonTermination\s*=\s*\{", text)
        cleanup_text = ""
        if cleanup:
            at = call.start + cleanup.end() - 1
            end = closing(code, at)
            cleanup_text = code[at:end] if end >= 0 else ""
        if external and not re.search(r"\b(?:stop\w*|removeObserver|removeListener|cancel|invalidate)\s*\(", cleanup_text):
            add("CS-012", STREAM, call.start, "External stream resource lacks onTermination cleanup",
                "Install idempotent onTermination cleanup before starting the producer; stop monitors, remove observers and invalidate timers through a Sendable synchronized owner. Test early exit and cancellation explicitly.")

    for call in calls(code, r"\bwith(?:Throwing)?TaskGroup\b"):
        if not call.closures:
            continue
        block = call.closures[0]
        body = block.text(code)
        head = re.match(r"\s*(\w+)\s+in\b", body)
        if not head:
            continue
        group = re.escape(head.group(1))
        nexts = list(re.finditer(rf"\b{group}\.next\s*\(", body))
        for ret in re.finditer(r"\breturn\b[^;\n}]*", body):
            prior = body[:ret.end()]
            if not any(n.start() < ret.end() for n in nexts):
                continue
            deferred = re.search(rf"\bdefer\s*\{{\s*{group}\.cancelAll\s*\(\s*\)\s*\}}", prior)
            cancelled = re.search(rf"\b{group}\.cancelAll\s*\(\s*\)", prior)
            if not (deferred or cancelled):
                add("CS-014", GROUP, block.start + 1 + ret.start(), "TaskGroup next() early return without cancelAll()",
                    "Use defer { group.cancelAll() } on every early-exit path; children must cooperatively check cancellation. Scope exit still waits for slowest cleanup.")
        for task in re.finditer(rf"\b{group}\.addTaskUnlessCancelled\b", body):
            prefix = body[:task.start()]
            line_prefix = re.split(r"[;\n{}]", prefix)[-1]
            consumed = re.search(r"(?:\b(?:let|var)\s+\w+\s*=|\b(?:if|guard|while|return)|[,(])\s*(?:!\s*)?$", line_prefix)
            if not consumed or re.search(r"\b_\s*=\s*$", line_prefix):
                add("CS-014", GROUP, block.start + 1 + task.start(), "Ignored addTaskUnlessCancelled Bool result",
                    "Bind/check added and record added == false as skipped, never succeeded; ordinary addTask creates an already-cancelled child after cancellation.")

    heavy = r"\b(?:JSONDecoder|PropertyListDecoder|Data\s*\(\s*contentsOf|Thread\.sleep)\b|\.(?:decode|sorted)\s*\("
    funcs = calls(code, r"\bfunc\s+\w+")
    for func in funcs:
        # Function return types, async/throws, and generic constraints sit between ')' and '{'.
        brace = code.find("{", func.end)
        if func.closures:
            brace = func.closures[0].start
        if brace < 0 or re.search(r"[;}\n]\s*(?:func|struct|class)\b", code[func.end:brace]):
            continue
        end = closing(code, brace)
        if end < 0:
            continue
        signature = code[func.start:brace]
        previous = re.split(r"[{};]", code[:func.start])[-1]
        annotations = previous[-240:]
        body = code[brace + 1:end]
        if "async" not in signature:
            continue
        concurrent = "@concurrent" in annotations
        if re.search(r"\bnonisolated\b", annotations) and not concurrent and re.search(heavy, body):
            add("CS-013", ISOLATION, func.start, "nonisolated async heavy work may inherit the UI caller in Swift 6.2",
                "Check target NonisolatedNonsendingByDefault settings: nonisolated async is not a background guarantee. Use an explicit @concurrent pure Sendable pipeline and verify responsiveness with the current compiler.")
        if concurrent and re.search(r"\bself\.\w+\s*(?:[+\-*/]?=)(?!=)", body):
            add("CS-013", ISOLATION, func.start, "@concurrent work mutates actor-owned self state",
                "Return Sendable values from a pure concurrent boundary; deliver results through the owning actor rather than sharing mutable UI/cache state.")
        if concurrent or re.search(r"\bnonisolated\b", annotations):
            for loop in calls(body, r"\b(?:for|while)\b[^{};]*"):
                for block in loop.closures:
                    if not re.search(r"Task\.(?:checkCancellation|isCancelled)\b", block.text(body)):
                        add("CS-013", ISOLATION, brace + 1 + loop.start, "Long-running concurrent loop lacks cooperative cancellation checkpoint",
                            "Check Task.checkCancellation() at loop/pagination boundaries and before/after await or large decoding batches; a cancelled handle cannot preempt arbitrary work.")

    animator_pattern = r"\b(?:keyframeAnimator|phaseAnimator|KeyframeAnimator|PhaseAnimator)\b"
    for call in calls(code, animator_pattern):
        start, end = declaration_scope(code, call.start)
        scope = code[start:end]
        if "accessibilityReduceMotion" not in scope:
            add("CS-015", ANIMATOR, call.start, "Animator lacks accessibilityReduceMotion fallback",
                "Use a static/low-motion branch or nil phase animation under Reduce Motion; preserve semantic state and availability fallback.")
        if re.search(r"(?:^\s*|\bphases\s*:\s*)\[\s*\]", call.arguments):
            add("CS-015", ANIMATOR, call.start, "PhaseAnimator phases must be non-empty",
                "Guarantee at least one phase in the model or use a static fallback; [] produces runtime and visual warnings, not a valid disabled animation.")
        content = next((b for b in call.closures if b.label == "content"), None)
        if content is None:
            content = next((b for b in call.closures if not b.label), None)
        if content:
            text = content.text(code)
            impure = re.search(r"\b(?:DateFormatter|NumberFormatter|ISO8601DateFormatter|URLSession|FileManager|print|NSLog|JSONDecoder|GeometryReader)\b|\bData\s*\(\s*contentsOf|\.(?:sorted|decode|write)\s*\(|\bonGeometryChange\b", text)
            if impure is None:
                for assignment in re.finditer(r"\b(?:self\.)?\w+(?:\.\w+)*\s*(?:[+\-*/]=|=(?!=))", text):
                    if not re.search(r"\b(?:let|var)\s+$", text[:assignment.start()]):
                        impure = assignment
                        break
            if impure:
                add("CS-015", ANIMATOR, content.start + 1 + impure.start(), "Per-frame animator content is not pure lightweight rendering",
                    "Move I/O, sorting, formatting, decoding, logging, measurement and mutation out of content into model/task seams; retain only modifier composition.")

    for match in re.finditer(r"\.scaleEffect\s*\(\s*(?:x\s*:\s*)?([0-9]+(?:\.[0-9]+)?)", code):
        value = float(match.group(1))
        if value < 0.90:
            add("CS-009", MOTION, match.start(), "Routine UI scale below 0.90 floor",
                "Use 0.95–0.97 (default 0.96 -> 1.0); large scale effects require an explicit non-routine interaction design and runtime review.")
    for match in re.finditer(r"\bspring\s*\([^)]*\bbounce\s*:\s*([0-9.]+)", code):
        if float(match.group(1)) > 0.12:
            add("CS-009", MOTION, match.start(), "Routine UI spring bounce exceeds 0.12",
                "Default to .spring(duration: 0.28, bounce: 0.08); reserve stronger bounce for measured gesture rebound, not routine chrome.")
    for match in re.finditer(r"\.(?:easeInOut|linear|spring)\s*\([^)]*\bduration\s*:\s*([0-9.]+)[^)]*\)\s*\.repeatForever\s*\(", code):
        if 4 <= float(match.group(1)) <= 6:
            add("CS-009", MOTION, match.start(), "4–6s repeatForever near vestibular 0.2 Hz risk",
                "Remove unnecessary/peripheral oscillation; record frequency, amplitude, duration and stop control, and test Reduce Motion. Autoreverse may double the complete period: measure runtime motion too.")
    for match in re.finditer(r"\.allowsHitTesting\s*\(\s*false\s*\)", code):
        chain = code[max(0, match.start() - 180):match.end() + 180]
        if re.search(r"\.(?:animation|transition)\s*\(|withAnimation", chain):
            add("CS-009", MOTION, match.start(), "Routine transition locks out input",
                "Keep routine transitions interruptible and retarget from current value/velocity; noninteractive decoration is a separate reviewed case.")
    for match in re.finditer(r"\.onHover\s*(?:\{|\()", code):
        directives = []
        for directive in re.finditer(r"^\s*#(if|elseif|else|endif)\b([^\n]*)", code[:match.start()], re.M):
            kind, condition = directive.groups()
            if kind == "if":
                directives.append(condition)
            elif kind in {"else", "elseif"} and directives:
                directives[-1] = condition if kind == "elseif" else ""
            elif kind == "endif" and directives:
                directives.pop()
        desktop = any(re.search(r"(?<!!)\bos\s*\(\s*macOS\s*\)", d) for d in directives)
        prefix = code[:match.start()]
        pointer = False
        for guard in re.finditer(r"\bif\s+(?:supportsPointer|hasPointer)\s*\{", prefix):
            pointer |= closing(code, guard.end() - 1) > match.start()
        if not (desktop or pointer):
            add("CS-009", MOTION, match.start(), "Unguarded mobile onHover",
                "Separate Touch/Keyboard/Pointer paths; guard hover with an explicit desktop or active pointer capability branch, never require hover for touch actions.")

    for call in calls(code, r"\bsheet\b"):
        for block in call.closures:
            content = literals[block.start:block.end]
            if re.search(r'\b(?:systemName|systemImage)\s*:\s*"xmark(?:\.[^"]*)?"', content):
                missing = [name for name in ("presentationDetents", "presentationDragIndicator") if name not in block.text(code)]
                if missing:
                    add("CS-016", NATIVE, call.start, "X-only sheet missing " + ", ".join(missing),
                        "Use native .sheet with .presentationDetents([.medium, .large]) and .presentationDragIndicator(.visible); test drag dismissal and keyboard avoidance.")
    for match in re.finditer(r"\.navigationBarHidden\s*\(\s*true\s*\)|\.toolbar\s*\(\s*\.hidden\s*,\s*for\s*:\s*\.navigationBar\s*\)", code):
        start, end = declaration_scope(code, match.start())
        header = literals[start:end]
        if re.search(r"\bHStack(?:\s*\([^{}]*\))?\s*\{", header) and re.search(r'\bBackButton\b|systemName\s*:\s*"(?:chevron|arrow)\.(?:left|backward)', header):
            add("CS-016", NATIVE, match.start(), "Hidden native navigation paired with a fake back header",
                "Keep NavigationStack, navigationTitle and toolbar for native back gestures, title collapse, status-bar behavior and material integration.")
    for call in calls(code, r"\b(?:List|ForEach)\b"):
        for block in call.closures:
            for match in re.finditer(r"\.scaleEffect\s*\(\s*0\.9\d*\s*\)", block.text(code)):
                add("CS-016", NATIVE, block.start + 1 + match.start(), "Full-width list row squish feedback",
                    "Use row background highlight; reserve 0.96 micro-scale for isolated floating buttons, not full-width List/ForEach rows.")
    for match in re.finditer(r"\.delay\s*\(\s*(?:Double\s*\(\s*\w+\s*\)|\b(?:i|index|offset)\b)\s*\*", code):
        add("CS-016", NATIVE, match.start(), "Routine index-based waterfall animation delay",
            "Present routine lists/tabs with zero delay; any first-run choreography belongs to an explicitly bounded onboarding flow.")
    for match in re.finditer(r"\.padding\s*\(\s*\.(?:top\s*,\s*50|bottom\s*,\s*34)(?:\.0+)?\s*\)", code):
        add("CS-016", NATIVE, match.start(), "Hardcoded safe-area compensation",
            "Use system navigation containers or safeAreaInset(edge:), not device-specific 50pt/34pt padding; verify rotation and split windows.")
    unique = {(f["rule_id"], f["line"], f["title"]): f for f in findings}
    return list(unique.values())
