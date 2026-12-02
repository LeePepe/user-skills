#!/usr/bin/env python3
"""Focused unit tests for ios-architecture-testing TK2 expansions (AT-008/012/013/014/015 + 5 contract CLIs)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import audit_arch_testing as auditor  # noqa: E402

AUDITOR_PATH = SCRIPT_DIR / "audit_arch_testing.py"
REPO_ROOT = SCRIPT_DIR.parents[2]


class ArchTestingContractsTests(unittest.TestCase):
    def _run_cli(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(AUDITOR_PATH), *args],
            cwd=REPO_ROOT,
            input=stdin_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_parameterized_loop_and_cartesian_rules_vs_compliant_twins(self) -> None:
        bad = """
        @Test func boundarySweep() {
            for sample in BoundarySample.allCases {
                #expect(sample.isValid)
            }
        }
        @Test(arguments: Food.allCases, 1...100) func pairedCounts(food: Food, count: Int) async throws {
            #expect(count > 0)
        }
        """
        rule_ids = {f["rule_id"] for f in auditor.audit_source(bad)}
        self.assertIn("AT-012", rule_ids)
        self.assertIn("AT-013", rule_ids)

        good_zip_and_budget = """
        @Test(arguments: BoundarySample.allCases) func boundarySweep(sample: BoundarySample) {
            #expect(sample.isValid)
        }
        @Test(arguments: zip(Food.allCases, 1...5)) func pairedCounts(food: Food, count: Int) async throws {
            #expect(count > 0)
        }
        @Test(.timeLimit(.minutes(1)), arguments: Food.allCases, Mode.allCases) func intentionalMatrix(food: Food, mode: Mode) {
            #expect(food != .none || mode == .fallback)
        }
        """
        self.assertEqual(auditor.audit_source(good_zip_and_budget), [])

    def test_healthkit_seam_fake_zero_and_destructive_store_recovery_gates(self) -> None:
        bad = """
        struct WorkoutSync {
            func pull() {
                let store = HKHealthStore()
                _ = store
            }
            func computeBaseline(hrvBaseline: Double?, ef: Double) -> (Double, Double) {
                let cleanHRV = hrvBaseline ?? 0.0
                let cleanEF = ef.isFinite ? ef : 0
                return (cleanHRV, cleanEF)
            }
            func recoverPersistence(storeURL: URL) {
                try? FileManager.default.removeItem(at: storeURL)
            }
        }
        struct PlainNav: View {
            var body: some View {
                NavigationStack {
                    Text("Root").navigationDestination(for: String.self) { item in Text(item) }
                }
            }
        }
        """
        rule_ids = {f["rule_id"] for f in auditor.audit_source(bad)}
        self.assertEqual(rule_ids, {"AT-004", "AT-008", "AT-014", "AT-015"})

        good = """
        protocol HealthSampleReading: Sendable {
            func fetchHRVSamples() async throws -> [Double]
        }
        struct LiveHealthAdapter: HealthSampleReading {
            private let store = HKHealthStore()
            func fetchHRVSamples() async throws -> [Double] { [] }
        }
        func computeBaseline(hrvBaseline: Double?, ef: Double) -> (Double?, Double?) {
            guard let hrvBaseline, hrvBaseline.isFinite, hrvBaseline > 0 else { return (nil, nil) }
            return (hrvBaseline, ef.isFinite && ef > 0 ? ef : nil)
        }
        struct HookedNav: View {
            var body: some View {
                NavigationStack {
                    Text("Root")
                        .accessibilityIdentifier("root-screen")
                        .navigationDestination(for: String.self) { item in
                            Text(item).accessibilityIdentifier("detail-\\(item)")
                        }
                }
            }
        }
        """
        self.assertEqual(auditor.audit_source(good), [])

    def test_capability_matrix_platform_modalities_recovery_and_unsupported_flow(self) -> None:
        valid = {
            "require_platform_contract": True,
            "capabilities": [
                {
                    "name": "foundation_summary",
                    "availability_checked": True,
                    "fallback_mode": "extractive_first_sentence",
                    "permission_denied_handled": True,
                    "offline_or_timeout_budget_ms": 2500,
                    "memory_budget_mb": 96,
                    "recovery_policy": "cancel stale session and retry deterministic fallback",
                }
            ],
            "platform_input_modalities": {
                "iPhone": "Touch + Haptics",
                "iPad": "Touch + Pointer + Keyboard",
                "Mac": "Pointer + Keyboard shortcuts",
                "Watch": "Watch Digital Crown + Double Tap",
                "Vision": "Spatial eye + pinch indirect gestures",
            },
            "task_recovery_policy": "retry clean detached session after timeout or cancellation",
            "unsupported_recovery_scenarios": [
                {
                    "scenario": "iPhone_14_non_Apple_Intelligence_fallback_and_retry",
                    "fallback_verified": True,
                    "recovery_verified": True,
                    "test_evidence": "SummaryFallbackTests.testUnsupportedDeviceFallbackAndRetry exit=0",
                }
            ],
            "authority": {
                "non_official_source_acknowledged": True,
                "sdk_version": "iOS 18.2 / visionOS 2.2 SDK",
                "sdk_doc_ref": "Apple FoundationModels & CoreML documentation",
            },
        }
        self.assertTrue(auditor.check_capability_matrix(valid)["ok"])

        missing_watch_and_recovery = copy.deepcopy(valid)
        del missing_watch_and_recovery["platform_input_modalities"]["Watch"]
        missing_watch_and_recovery["unsupported_recovery_scenarios"] = [
            {"scenario": "fallback_only", "fallback_verified": True, "recovery_verified": False, "test_evidence": "x"}
        ]
        res = auditor.check_capability_matrix(missing_watch_and_recovery)
        self.assertFalse(res["ok"])
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("missing_platform_modality:Watch", codes)
        self.assertIn("incomplete_unsupported_recovery_scenario:0", codes)

    def test_navigation_swiftdata_test_and_refactor_subcommands_pass_and_fail_closed(self) -> None:
        nav_valid = {
            "stage": "release",
            "admission_failure_contract": {
                "entry_conditions": ["authenticated_user"],
                "failure_modes": ["unknown_route_redirects_to_inbox"],
                "resolution_owner": "AppRouter",
            },
            "lifecycle_matrix": {
                "task": {"owner": "RouteModel", "cancel": "cancel on pop", "recover": "restart on retry"},
                "data": {"owner": "NoteRepo", "cancel": "checkCancellation", "recover": "preserve snapshot + retry"},
                "ui": {"owner": "AppRouter", "cancel": "dismiss sheet", "recover": "restore parent focus"},
            },
            "router_graph": {"defined_before_views_and_deeplinks": True, "artifact": "spec.md#router"},
            "deployment_floor": "iOS 17.0",
            "supported_os_versions": ["iOS 17", "iOS 18"],
            "api_migrations": [{"legacy_api": "NavigationView", "replacement_api": "NavigationStack", "behavior_delta": "value path"}],
            "os_version_regressions": {
                "iOS 17": {"compile_passed": True, "runtime_behavior_passed": True, "evidence": "OS=17.5 exit=0"},
                "iOS 18": {"compile_passed": True, "runtime_behavior_passed": True, "evidence": "OS=18.2 exit=0"},
            },
            "accessibility_acceptance": {
                "layout_and_copy_upfront": True,
                "core_flows": ["open_note"],
                "flow_results": {
                    "open_note": {
                        "voiceover": True,
                        "dynamic_type": True,
                        "keyboard": True,
                        "assistive_input": "Voice Control + Switch Control",
                    }
                },
            },
            "authority": {
                "non_official_source_acknowledged": True,
                "sdk_version": "iOS 18.2 SDK",
                "sdk_doc_ref": "Apple NavigationStack docs",
                "build_test_evidence": "swift test exit=0",
            },
        }
        p_nav = self._run_cli("check-navigation-acceptance", "--strict", "--navigation-json", json.dumps(nav_valid))
        self.assertEqual(p_nav.returncode, 0, p_nav.stderr)

        nav_bad = copy.deepcopy(nav_valid)
        nav_bad["router_graph"]["defined_before_views_and_deeplinks"] = False
        nav_bad["os_version_regressions"]["iOS 17"]["runtime_behavior_passed"] = False
        nav_bad["accessibility_acceptance"]["flow_results"]["open_note"]["assistive_input"] = "cmd+1"
        p_nav_bad = self._run_cli("check-navigation-acceptance", "--strict", "--navigation-json", json.dumps(nav_bad))
        self.assertEqual(p_nav_bad.returncode, 2)
        self.assertIn("router_graph_not_frozen_before_views", p_nav_bad.stderr)
        self.assertIn("incomplete_os_regression:iOS 17", p_nav_bad.stderr)
        self.assertIn("missing_assistive_input:open_note", p_nav_bad.stderr)

        sd_valid = {
            "stage": "release",
            "store_recovery": {
                "store_owner": "PersistenceController",
                "preserves_old_store_on_failure": True,
                "visible_error_state": "MigrationRecoverySheet",
                "retry_state_machine": ["idle", "failed_preserved", "retrying", "ready"],
                "forbids_delete_store_recovery": True,
            },
            "pre_change_inventory": {
                "fields": [{"name": "Item.slug", "optionality": "non-optional backfilled", "uniqueness": "@Attribute(.unique)"}],
                "relationships": [{"name": "Folder.items", "delete_rule": ".cascade", "cycle_checked": True}],
                "inheritance_or_composition": {"strategy": "composition", "rationale": "decoupled schemas"},
            },
            "schema_versions": ["V1", "V2", "V3"],
            "transitions": [
                {
                    "from": "V1",
                    "to": "V2",
                    "fixture_path": "Fixtures/v1.store",
                    "fixture_sha256": "sha256:111",
                    "test_name": "testV1ToV2ReadWrite",
                    "post_migration_read_verified": True,
                    "post_migration_write_save_verified": True,
                    "relationship_and_nil_verified": True,
                },
                {
                    "from": "V2",
                    "to": "V3",
                    "fixture_path": "Fixtures/v2.store",
                    "fixture_sha256": "sha256:222",
                    "test_name": "testV2ToV3ReadWrite",
                    "post_migration_read_verified": True,
                    "post_migration_write_save_verified": True,
                    "relationship_and_nil_verified": True,
                },
            ],
            "authority": {
                "non_official_source_acknowledged": True,
                "sdk_version": "iOS 18.2 SDK",
                "sdk_doc_ref": "Apple SchemaMigrationPlan docs",
                "build_test_evidence": "swift test --filter MigrationTests exit=0",
            },
        }
        p_sd = self._run_cli("check-swiftdata-contract", "--strict", "--swiftdata-json", json.dumps(sd_valid))
        self.assertEqual(p_sd.returncode, 0, p_sd.stderr)

        sd_bad = copy.deepcopy(sd_valid)
        sd_bad["store_recovery"]["forbids_delete_store_recovery"] = False
        sd_bad["transitions"][1]["post_migration_write_save_verified"] = False
        p_sd_bad = self._run_cli("check-swiftdata-contract", "--strict", "--swiftdata-json", json.dumps(sd_bad))
        self.assertEqual(p_sd_bad.returncode, 2)
        self.assertIn("store_destruction_or_unpreserved_failure", p_sd_bad.stderr)
        self.assertIn("missing_dual_read_write_verification:V2->V3", p_sd_bad.stderr)

        tc_valid = {
            "stage": "release",
            "admission_failure_contract": {
                "accepted_inputs": ["app://item/1"],
                "rejected_inputs": ["app://item/-1"],
                "red_to_minimal_green_recorded": True,
            },
            "lifecycle_recovery": {
                "task": {"owner": "SyncActor", "cancel": "Task.checkCancellation()", "recover": "spawn clean retry"},
                "data": {"owner": "Store", "cancel": "rollback", "recover": "replay queue"},
                "ui": {"owner": "ViewModel", "cancel": "hide loading", "recover": "show retry banner"},
            },
            "black_box_seams": {"public_io_boundary": "Router.parse(_:)", "couples_to_private_views": False},
            "parameterized_eval": {
                "boundary_buckets": ["normal", "empty", "extreme", "invalid", "regression"],
                "uses_custom_test_string_convertible": True,
                "pairing_mode": "zip",
            },
            "sensitivity_and_flake": {
                "mutation_or_fault_cases": [{"seeded_defect": "invert guard", "caught_by_test": "RouterTests.rejectsNegative"}],
                "repeat_run_policy": "swift test --repeat-count 5",
            },
            "assertion_discipline": {
                "verify_lines": ["Detail visible", "(non-fatal) Timestamp shown"],
                "assertions": [
                    {"severity": "hard", "fatal": True, "passed": True, "check": "detail"},
                    {"severity": "soft", "fatal": False, "passed": False, "check": "ts", "evidence": "@e3 missing", "why_soft": "text"},
                ],
            },
            "stage_evidence": {"plan": "spec.md", "review": "pr-check exit=0", "release": "5x repeat exit=0"},
            "authority": {
                "non_official_source_acknowledged": True,
                "sdk_version": "Swift Testing 6.0",
                "sdk_doc_ref": "Apple testing/parameterizedtesting",
                "build_test_evidence": "swift test exit=0",
            },
        }
        p_tc = self._run_cli("check-test-contract", "--strict", "--contract-json", json.dumps(tc_valid))
        self.assertEqual(p_tc.returncode, 0, p_tc.stderr)

        tc_bad = copy.deepcopy(tc_valid)
        tc_bad["parameterized_eval"]["boundary_buckets"] = ["normal"]
        tc_bad["assertion_discipline"]["assertions"].append({"severity": "hard", "fatal": True, "passed": True})
        p_tc_bad = self._run_cli("check-test-contract", "--strict", "--contract-json", json.dumps(tc_bad))
        self.assertEqual(p_tc_bad.returncode, 2)
        self.assertIn("missing_boundary_buckets", p_tc_bad.stderr)
        self.assertIn("assertion_count_mismatch", p_tc_bad.stderr)

        ref_valid = {
            "simplify_review": {
                "duplication": {"status": "reviewed", "evidence": "merged duplicate URL parsers"},
                "abstractions": {"status": "reviewed", "evidence": "removed pass-through wrapper"},
                "naming": {"status": "reviewed", "evidence": "aligned RouterState terms"},
                "readability": {
                    "status": "reviewed",
                    "evidence": "flattened nested guard control flow",
                    "control_flow_and_cognitive_load_checked": True,
                },
                "performance": {
                    "status": "reviewed",
                    "evidence": "route parse p95 unchanged",
                    "pre_baseline": "0.18ms",
                    "post_baseline": "0.16ms",
                },
                "conventions": {"status": "reviewed", "evidence": "matches repo CONTEXT.md"},
            },
            "non_official_skill_disclaimer": True,
            "uses_apple_api": True,
            "sdk_version": "iOS 18.2 SDK",
            "sdk_doc_ref": "Apple Observation & NavigationStack docs",
            "build_command": "swift test",
            "build_exit": 0,
        }
        p_ref = self._run_cli("check-refactor-evidence", "--strict", "--evidence-json", "-", stdin_text=json.dumps(ref_valid))
        self.assertEqual(p_ref.returncode, 0, p_ref.stderr)

        ref_bad = copy.deepcopy(ref_valid)
        del ref_bad["simplify_review"]["performance"]["post_baseline"]
        ref_bad["simplify_review"]["readability"]["control_flow_and_cognitive_load_checked"] = False
        ref_bad["build_exit"] = True
        p_ref_bad = self._run_cli("check-refactor-evidence", "--strict", "--evidence-json", json.dumps(ref_bad))
        self.assertEqual(p_ref_bad.returncode, 2)
        self.assertIn("missing_perf_baseline_reconciliation", p_ref_bad.stderr)
        self.assertIn("missing_readability_cognitive_load_check", p_ref_bad.stderr)
        self.assertIn("missing_current_sdk_or_build_authority", p_ref_bad.stderr)


if __name__ == "__main__":
    unittest.main()
