"""Executable shared-token twins for every absorbed source/evidence contract."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from audit_concurrency_swiftui import audit_swift_source
from contract_evidence import verify_evidence
from source_contracts import audit_contracts


def rules(source: str) -> set[str]:
    return {item["rule_id"] for item in audit_contracts(source, "Twin.swift")}


def run_evidence() -> dict:
    return {"command": "swift test --filter LifecycleTests", "exit": 0,
            "evidence": "artifacts/lifecycle.log: observed cancellation before delivery"}


def migration_evidence() -> dict:
    snapshot = {"compiler": "Swift 6.2", "sdk": "iOS SDK 26", "default_isolation": "MainActor",
                "upcoming_features": ["NonisolatedNonsendingByDefault"], "compile": run_evidence()}
    return {"sdk_documentation": "https://www.swift.org/blog/swift-6.2-released/",
            "build": run_evidence(), "before": deepcopy(snapshot), "after": deepcopy(snapshot),
            "matrix": {axis: run_evidence() for axis in ("ui_actor", "background_delivery", "cancellation", "data_race_diagnostics")},
            "reviewed_fixits": "reviewed isolation migration diff; no suppressed warnings",
            "responsiveness": "same device trace: main actor p95 9ms -> 8ms"}


def view_evidence() -> dict:
    return {"sdk_documentation": "https://developer.apple.com/documentation/swiftui/view",
            "build": run_evidence(),
            "planes": {plane: {"owner": plane + " owner", "cancellation": "route change stops effects",
                                 "recovery": "retry preserves snapshot"} for plane in ("task", "data", "ui")},
            "admission_failure": "empty query -> idle, failure -> retry", "identity": "Item.ID",
            "dependencies": "injected repository protocol and action closures",
            "before_profile": "same scroll trace 100 updates, 55fps", "after_profile": "same scroll trace 20 updates, 60fps"}


class GeometryTests(unittest.TestCase):
    def test_raw_geometry_and_threshold_twins(self) -> None:
        for modifier, raw, expression in (("onGeometryChange", "CGRect", "$0.frame(in: .global)"),
                                          ("onScrollGeometryChange", "CGPoint", "$0.contentOffset")):
            with self.subTest(modifier=modifier):
                template = 'struct V: View { @State private var value = RAW.zero; var body: some View { Text("x").MOD(for: RAW.self) { EXPR } action: { value = $0 } } }'
                bad = template.replace("MOD", modifier).replace("RAW", raw).replace("EXPR", expression)
                self.assertIn("CS-011", rules(bad))
                good = bad.replace(raw + ".zero", "false").replace(raw + ".self", "Bool.self").replace(expression, "visibleHeight / frame.height > 0.75")
                self.assertNotIn("CS-011", rules(good))

    def test_raw_transform_is_not_state_write(self) -> None:
        self.assertNotIn("CS-011", rules('Text("x").onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { log($0) }'))

    def test_direct_proxy_state_write(self) -> None:
        bad = 'struct V: View { @State private var size = CGSize.zero; var body: some View { Text("x").onGeometryChange(for: Bool.self, of: { _ in true }, action: { value in size = proxy.size }) } }'
        self.assertIn("CS-011", rules(bad))

    def test_multiline_two_value_action(self) -> None:
        source = '''struct V: View {
@State private var size: CGSize = .zero
var body: some View { Text("x")
.onGeometryChange(for: CGSize.self) { proxy in proxy.size }
action: { old, new in self.size = new }
}}'''
        self.assertIn("CS-011", rules(source))


class StreamTests(unittest.TestCase):
    def test_explicit_buffering_twin(self) -> None:
        bad = 'let stream = AsyncStream<Int> { continuation in continuation.yield(1) }'
        good = bad.replace('AsyncStream<Int>', 'AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1))')
        self.assertIn("CS-012", rules(bad))
        self.assertNotIn("CS-012", rules(good))

    def test_external_lifecycle_twins(self) -> None:
        for registration, cleanup in (("center.addObserver(forName: name) { _ in }", "center.removeObserver(token)"),
                                      ("Timer.scheduledTimer(withTimeInterval: 1) { _ in }", "timer.invalidate()"),
                                      ("monitor.start()", "monitor.stop()")):
            with self.subTest(registration=registration):
                bad = f'AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1)) {{ continuation in let token = {registration} }}'
                good = bad[:-1] + f' continuation.onTermination = {{ _ in {cleanup} }} }}'
                self.assertIn("CS-012", rules(bad))
                self.assertNotIn("CS-012", rules(good))

    def test_cleanup_in_unrelated_stream_does_not_cover_leak(self) -> None:
        bad = '''let first = AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1)) { c in monitor.start() }
let second = AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1)) { c in c.onTermination = { _ in monitor.stop() } }'''
        self.assertIn("CS-012", rules(bad))

    def test_fake_cleanup_and_implicit_make_stream(self) -> None:
        self.assertIn("CS-012", rules('AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1)) { c in monitor.start(); c.onTermination = { _ in print("stop") } }'))
        self.assertIn("CS-012", rules('let pair = AsyncStream<Int>.makeStream()'))
        self.assertNotIn("CS-012", rules('let pair = AsyncStream<Int>.makeStream(bufferingPolicy: .bufferingOldest(4))'))

    def test_type_annotation_not_constructor(self) -> None:
        self.assertEqual(rules('let events: AsyncStream<Int>\nlet title = "hello"'), set())


class IsolationTests(unittest.TestCase):
    def test_nonisolated_async_decode_twin(self) -> None:
        bad = 'nonisolated func decode(data: Data) async throws -> DTO { try JSONDecoder().decode(DTO.self, from: data) }'
        good = bad.replace("nonisolated", "@concurrent")
        self.assertIn("CS-013", rules(bad))
        self.assertNotIn("CS-013", rules(good))
        self.assertNotIn("CS-013", rules(bad.replace(" async", "")))

    def test_concurrent_state_mutation(self) -> None:
        self.assertIn("CS-013", rules('@concurrent func decode() async { self.cache = value }'))
        self.assertNotIn("CS-013", rules('@concurrent func decode() async -> DTO { return value }'))

    def test_loop_and_pagination_checkpoints(self) -> None:
        bad = '@concurrent func pages() async throws { for page in pages { let value = try await fetch(page); consume(value) } }'
        good = bad.replace("let value", "try Task.checkCancellation(); let value")
        self.assertIn("CS-013", rules(bad))
        self.assertNotIn("CS-013", rules(good))


class GroupTests(unittest.TestCase):
    def test_first_winner_cancellation_twin(self) -> None:
        bad = 'withTaskGroup(of: Int.self) { group in return await group.next() }'
        good = bad.replace("group in", "group in defer { group.cancelAll() };")
        self.assertIn("CS-014", rules(bad))
        self.assertNotIn("CS-014", rules(good))

    def test_bound_winner_and_throwing_group(self) -> None:
        bad = 'withThrowingTaskGroup(of: Int.self) { tasks in let winner = try await tasks.next(); return winner }'
        good = bad.replace('return winner', 'tasks.cancelAll(); return winner')
        self.assertIn("CS-014", rules(bad))
        self.assertNotIn("CS-014", rules(good))

    def test_add_unless_cancelled_bool_twin(self) -> None:
        template = 'withTaskGroup(of: Int.self) { group in PREFIXgroup.addTaskUnlessCancelled { 1 } }'
        for prefix in ("", "_ = "):
            self.assertIn("CS-014", rules(template.replace("PREFIX", prefix)))
        for prefix in ("let added = ", "if ", "guard ", "return "):
            self.assertNotIn("CS-014", rules(template.replace("PREFIX", prefix)))

    def test_unrelated_group_cancellation_not_accepted(self) -> None:
        bad = 'withTaskGroup(of: Int.self) { group in other.cancelAll(); return await group.next() }'
        self.assertIn("CS-014", rules(bad))


class AnimatorTests(unittest.TestCase):
    def test_empty_phases_twin(self) -> None:
        for spelling in ('PhaseAnimator(phases: PHASES, trigger: state)', 'Text("x").phaseAnimator(PHASES, trigger: state)'):
            template = '@Environment(\\.accessibilityReduceMotion) var reduceMotion\n' + spelling + ' { content, phase in content.opacity(phase.opacity) }'
            self.assertIn("CS-015", rules(template.replace('PHASES', '[]')))
            self.assertNotIn("CS-015", rules(template.replace('PHASES', 'Phase.allCases')))

    def test_per_frame_work_twins(self) -> None:
        for work in ('let f = DateFormatter();', 'let f = NumberFormatter();', 'let x = items.sorted();',
                     'let x = try Data(contentsOf: url);', 'URLSession.shared.dataTask(with: url);',
                     'count += 1;', 'self.count = 1;', 'print(value);'):
            with self.subTest(work=work):
                template = '@Environment(\\.accessibilityReduceMotion) var reduceMotion\nText("x").keyframeAnimator(initialValue: 0, trigger: state) { content, value in WORK content.opacity(value) } keyframes: { _ in LinearKeyframe(1, duration: 0.2) }'
                self.assertIn("CS-015", rules(template.replace('WORK', work)))
                self.assertNotIn("CS-015", rules(template.replace('WORK', '')))

    def test_labeled_content_and_keyframes_separation(self) -> None:
        good = '@Environment(\\.accessibilityReduceMotion) var reduceMotion\nKeyframeAnimator(initialValue: 0, trigger: state, content: { value in Text("x").opacity(value) }, keyframes: { _ in let end = 1; LinearKeyframe(end, duration: 1) })'
        self.assertNotIn("CS-015", rules(good))
        self.assertIn("CS-015", rules(good.replace('Text("x").opacity(value)', 'count = 1; Text("x").opacity(value)')))

    def test_cheap_local_binding_is_not_state_mutation(self) -> None:
        source = '@Environment(\\.accessibilityReduceMotion) var reduceMotion\nText("x").keyframeAnimator(initialValue: 0, trigger: state) { content, value in let opacity = value.opacity; content.opacity(opacity) }'
        self.assertNotIn("CS-015", rules(source))

    def test_missing_reduce_motion(self) -> None:
        source = 'Text("x").keyframeAnimator(initialValue: 0, trigger: state) { content, value in content.opacity(value) }'
        self.assertIn("CS-015", rules(source))


class InteractionTests(unittest.TestCase):
    def test_micro_scale_and_bounce_twins(self) -> None:
        self.assertIn("CS-009", rules('Text("x").scaleEffect(0.5)'))
        self.assertNotIn("CS-009", rules('Text("x").scaleEffect(0.96)'))
        self.assertIn("CS-009", rules('.spring(duration: 0.28, bounce: 0.2)'))
        self.assertNotIn("CS-009", rules('.spring(duration: 0.28, bounce: 0.08)'))

    def test_vestibular_repeat_and_hit_lock(self) -> None:
        self.assertIn("CS-009", rules('.animation(.easeInOut(duration: 5).repeatForever(), value: active)'))
        self.assertIn("CS-009", rules('Text("x").allowsHitTesting(false).transition(.opacity)'))
        self.assertNotIn("CS-009", rules('Decoration().allowsHitTesting(false)'))

    def test_hover_guards_and_else(self) -> None:
        hover = 'Text("x").onHover { active in show = active }'
        self.assertIn("CS-009", rules(hover))
        self.assertNotIn("CS-009", rules('#if os(macOS)\n' + hover + '\n#endif'))
        self.assertNotIn("CS-009", rules('if supportsPointer { ' + hover + ' }'))
        self.assertIn("CS-009", rules('#if os(macOS)\nText("desktop")\n#else\n' + hover + '\n#endif'))
        self.assertIn("CS-009", rules('#if !os(macOS)\n' + hover + '\n#endif'))


class NativeTests(unittest.TestCase):
    def test_navigation_header_twin(self) -> None:
        header = 'struct V: View { var body: some View { HStack { BackButton(); Text("title") } MODIFIER } }'
        for hidden in ('.navigationBarHidden(true)', '.toolbar(.hidden, for: .navigationBar)'):
            self.assertIn("CS-016", rules(header.replace('MODIFIER', hidden)))
        self.assertNotIn("CS-016", rules(header.replace('MODIFIER', '.navigationTitle("title")')))

    def test_sheet_require_both_modifiers(self) -> None:
        bad = '.sheet(isPresented: $show) { Button { dismiss() } label: { Image(systemName: "xmark") } }'
        self.assertIn("CS-016", rules(bad))
        good = bad[:-1] + '.presentationDetents([.medium, .large]).presentationDragIndicator(.visible) }'
        self.assertNotIn("CS-016", rules(good))
        self.assertIn("CS-016", rules(good.replace('.presentationDragIndicator(.visible)', '')))

    def test_row_squish_twin(self) -> None:
        bad = 'List(items) { item in Row(item).scaleEffect(0.96) }'
        self.assertIn("CS-016", rules(bad))
        self.assertNotIn("CS-016", rules(bad.replace('.scaleEffect(0.96)', '.listRowBackground(highlight)')))
        self.assertNotIn("CS-016", rules('FloatingButton().scaleEffect(0.96)'))

    def test_stagger_and_safe_area_twins(self) -> None:
        self.assertIn("CS-016", rules('.animation(.easeIn.delay(Double(i) * 0.1), value: shown)'))
        self.assertIn("CS-016", rules('.padding(.top, 50).padding(.bottom, 34)'))
        self.assertNotIn("CS-016", rules('.safeAreaInset(edge: .bottom) { Toolbar() }.padding(.top, 16)'))


class MaskTests(unittest.TestCase):
    def test_nested_comments_raw_multiline_and_line_numbers(self) -> None:
        source = '''/* outer /* nested */ Text("x").padding(.top, 50) */
let text = #"Text("x").scaleEffect(0.5)"#
let multiline = """
Text("x").onHover { value in }
"""
Text("real").padding(.bottom, 34)
'''
        found = audit_contracts(source, "Mask.swift")
        self.assertEqual([(f["rule_id"], f["line"]) for f in found], [("CS-016", 6)])

    def test_comments_and_strings_cannot_satisfy_cleanup(self) -> None:
        source = '''AsyncStream<Int>(bufferingPolicy: .bufferingNewest(1)) { c in
monitor.start()
// c.onTermination = { _ in monitor.stop() }
let fake = "onTermination = { monitor.stop() }"
}'''
        self.assertIn("CS-012", rules(source))


class EvidenceTests(unittest.TestCase):
    def test_migration_complete_and_each_axis_required(self) -> None:
        data = migration_evidence()
        self.assertEqual(verify_evidence(data, 'verify-swift62-migration'), [])
        for axis in data['matrix']:
            bad = deepcopy(data)
            del bad['matrix'][axis]
            self.assertTrue(verify_evidence(bad, 'verify-swift62-migration'))

    def test_snapshot_and_real_exit_required(self) -> None:
        data = migration_evidence()
        del data['before']['compiler']
        data['after']['compile']['exit'] = False
        self.assertTrue(verify_evidence(data, 'verify-swift62-migration'))

    def test_view_three_plane_recovery_required(self) -> None:
        data = view_evidence()
        self.assertEqual(verify_evidence(data, 'verify-view-contract'), [])
        for plane in data['planes']:
            bad = deepcopy(data)
            del bad['planes'][plane]['recovery']
            self.assertTrue(verify_evidence(bad, 'verify-view-contract'))

    def test_evidence_invalid_types_and_placeholders(self) -> None:
        for data in (None, [], {}, {'build': {'exit': True}}, {'sdk_documentation': 'TBD'}):
            self.assertTrue(verify_evidence(data, 'verify-view-contract'))


class CLITests(unittest.TestCase):
    def invoke(self, command: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPTS / 'audit_concurrency_swiftui.py'), command, *args], capture_output=True, text=True)

    def test_scoped_commands_execute_and_filter(self) -> None:
        for command, bad, rule in (
            ('check-stream-contract', 'AsyncStream<Int> { _ in }', 'CS-012'),
            ('check-interaction-contract', 'Text("x").scaleEffect(0.5)', 'CS-009'),
            ('verify-swift62-migration', 'nonisolated func f() async { JSONDecoder().decode(DTO.self, from: data) }', 'CS-013'),
            ('verify-view-contract', 'Text("x").padding(.top, 50)', 'CS-016')):
            with self.subTest(command=command):
                negative = self.invoke(command, '--snippet', bad, '--strict')
                self.assertEqual(negative.returncode, 2, negative.stdout + negative.stderr)
                self.assertIn(rule, negative.stderr)
                clean = self.invoke(command, '--snippet', 'struct V: View { var body: some View { Text("ready") } }', '--strict')
                self.assertEqual(clean.returncode, 0, clean.stderr)
                self.assertFalse(json.loads(clean.stdout)['evidence_checked'])
        filtered = self.invoke('check-stream-contract', '--snippet', 'Task.detached { }', '--strict')
        self.assertEqual(filtered.returncode, 0, filtered.stderr)

    def test_missing_and_malformed_evidence_fail_closed(self) -> None:
        for command in ('verify-view-contract', 'verify-swift62-migration'):
            result = self.invoke(command, '--evidence', str(Path(__file__)), '--strict')
            self.assertEqual(result.returncode, 2)
            self.assertIn('cannot read evidence', result.stderr)
            result = self.invoke(command, '--evidence', str(Path(__file__).with_suffix('.nonexistent')), '--strict')
            self.assertEqual(result.returncode, 2)

    def test_evidence_cli_executes_positive_and_incomplete_matrices(self) -> None:
        for command, data in (('verify-view-contract', view_evidence()), ('verify-swift62-migration', migration_evidence())):
            path = Path(__file__).parent / f'.{command}-{os.getpid()}-evidence.json'
            try:
                path.write_text(json.dumps(data), encoding='utf-8')
                result = self.invoke(command, '--evidence', str(path), '--strict')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)['evidence_checked'])
                data.pop('build')
                path.write_text(json.dumps(data), encoding='utf-8')
                result = self.invoke(command, '--evidence', str(path), '--strict')
                self.assertEqual(result.returncode, 2)
                self.assertIn('build must record', result.stderr)
            finally:
                path.unlink(missing_ok=True)

    def test_geometry_and_upstream_debug_rule_keys_are_disjoint(self) -> None:
        source = 'final class DebugTuningStore {}\nstruct V: View { @State private var rect = CGRect.zero; var body: some View { Text("x").onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { rect = $0 } } }'
        keys = {item['diagnostic_key'] for item in audit_swift_source(source) if item['rule_id'] == 'CS-011'}
        self.assertEqual(keys, {'apple-design-and-game-feel:CS-011', 'apple-swiftui-geometry-change-threshold-contract:CS-011'})

    def test_legacy_clean_source_behavior(self) -> None:
        self.assertEqual(audit_swift_source('struct V: View { var body: some View { Text("ready") } }'), [])


if __name__ == '__main__':
    unittest.main()
