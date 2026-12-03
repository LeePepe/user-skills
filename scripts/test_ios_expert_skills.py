#!/usr/bin/env python3
"""Regression tests for the 3 independent iOS skills promoted from the 15 TIA-3 cards."""
from __future__ import annotations

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
SKILLS_DIR: Path = REPO_ROOT / "skills"
SKILL_CONTRACT: Path = SKILLS_DIR / "skill-contract" / "scripts" / "skill_contract.py"

EXPECTED_CARD_MAP: dict[str, tuple[str, ...]] = {
    "ios-concurrency-swiftui": (
        "swift-concurrency-expert-coding",
        "swift-concurrency-memory-safety",
        "swiftui-architecture-and-performance",
        "swiftui-state-layout-and-view-structure",
        "apple-design-and-game-feel",
    ),
    "ios-debugging-performance": (
        "ios-debugger-review-swarm",
        "instruments-performance-and-swiftui-debugging",
        "macos-swiftpm-menubar-packaging",
        "app-store-release-security-rejection-gates",
    ),
    "ios-architecture-testing": (
        "ios-architecture-navigation-migration",
        "swiftdata-persistence-and-migration",
        "test-contracts-and-regression-gates",
        "refactor-review-and-skill-audit",
        "feature-generators-and-apple-platform-integration",
        "apple-intelligence-and-special-platforms",
    ),
}

SCRIPT_PATHS: dict[str, Path] = {
    "ios-concurrency-swiftui": SKILLS_DIR / "ios-concurrency-swiftui" / "scripts" / "audit_concurrency_swiftui.py",
    "ios-debugging-performance": SKILLS_DIR / "ios-debugging-performance" / "scripts" / "audit_debug_perf_release.py",
    "ios-architecture-testing": SKILLS_DIR / "ios-architecture-testing" / "scripts" / "audit_arch_testing.py",
}


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IOSExpertSkillsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.concurrency = _load_module("ios_concurrency_swiftui_mod", SCRIPT_PATHS["ios-concurrency-swiftui"])
        cls.debugging = _load_module("ios_debugging_performance_mod", SCRIPT_PATHS["ios-debugging-performance"])
        cls.architecture = _load_module("ios_architecture_testing_mod", SCRIPT_PATHS["ios-architecture-testing"])

    def test_fifteen_tia3_cards_partitioned_exhaustively_across_three_skills(self) -> None:
        all_slugs: list[str] = []
        for skill, expected_slugs in EXPECTED_CARD_MAP.items():
            script = SCRIPT_PATHS[skill]
            proc = subprocess.run(
                [sys.executable, str(script), "check-card-coverage"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"], payload)
            self.assertEqual(payload["expected_cards"], len(expected_slugs))
            self.assertEqual(payload["covered_cards"], len(expected_slugs))
            actual_slugs = tuple(item["slug"] for item in payload["cards"])
            self.assertEqual(actual_slugs, expected_slugs)
            all_slugs.extend(actual_slugs)

        self.assertEqual(len(all_slugs), 15)
        self.assertEqual(len(set(all_slugs)), 15)

        # Ensure Topics 3 (emilkowalski-skills) and 4 (Kinsoku Shori) were NOT consumed as card sources
        for skill in EXPECTED_CARD_MAP:
            for md_file in (SKILLS_DIR / skill).rglob("*.md"):
                text = md_file.read_text(encoding="utf-8")
                self.assertNotIn("emilkowalski-skills", text)
                self.assertNotIn("Kinsoku Shori", text)

    def test_concurrency_swiftui_source_auditor_catches_and_clears_expected_patterns(self) -> None:
        bad = """
        final class TokenStore: @unchecked Sendable {}
        @MainActor
        final class FeedModel {
            func load(url: URL) throws -> Data { try Data(contentsOf: url) }
        }
        struct FeedView: View {
            let items: [String]
            var body: some View {
                GeometryReader { _ in
                    let formatter = DateFormatter()
                    ForEach(items.indices, id: \\.self) { idx in
                        Text(items[idx])
                            .animation(.spring(duration: 0.3), value: idx)
                            .onAppear {
                                Task.detached { [unowned self] in _ = formatter }
                            }
                    }
                }
            }
        }
        """
        findings = self.concurrency.audit_swift_source(bad)
        rules = {item["rule_id"] for item in findings}
        self.assertTrue({"CS-001", "CS-002", "CS-003", "CS-004", "CS-005", "CS-006", "CS-007", "CS-009"}.issubset(rules), rules)

        good = """
        // SAFETY: OSAllocatedUnfairLock serializes all mutable access.
        final class LockedBox: @unchecked Sendable {}
        @MainActor
        final class ScreenModel {
            var title = "Ready"
            nonisolated func decodeOffMain(url: URL) throws -> Data {
                try Data(contentsOf: url)
            }
        }
        struct Coordinator {
            @MainActor var badgeText: String = ""
            func backgroundRead(url: URL) throws -> Data {
                try Data(contentsOf: url)
            }
        }
        actor DiskStore {
            func read(url: URL) throws -> Data { try Data(contentsOf: url) }
        }
        struct ItemRow: View {
            @Environment(\\.accessibilityReduceMotion) private var reduceMotion
            let items: [FeedItem]
            var body: some View {
                ForEach(items) { item in
                    Text(item.title)
                        .animation(reduceMotion ? nil : .spring(duration: 0.25), value: item.isUnread)
                }
            }
        }
        """
        self.assertEqual(self.concurrency.audit_swift_source(good), [])

    def test_debugging_perf_release_auditor_and_bundle_gates(self) -> None:
        bad_swift = """
        func loadAvatar(path: String) {
            let _ = try? riskyWrite()
            let _ = try! mustWork()
            let cache = NSCache<NSString, NSData>()
            let data = try? Data(contentsOf: URL(fileURLWithPath: FileManager.default.currentDirectoryPath))
            _ = UserDefaults.standard.string(forKey: path)
            _ = (cache, data)
        }
        """
        findings = self.debugging.audit_source(bad_swift, has_privacy_manifest=False)
        rules = {item["rule_id"] for item in findings}
        self.assertEqual(rules, {"DP-001", "DP-002", "DP-003", "DP-004", "DP-005", "DP-007"})

        bad_bundle = self.debugging.verify_bundle_spec(
            {
                "mode": "both",
                "build_configuration": "Debug",
                "executable_present": False,
                "resources_copied": False,
                "architectures": [],
                "distribution": "direct",
                "codesigned": False,
                "notarized_and_stapled": False,
                "launch_smoke_tested": False,
                "privacy_manifest_present": False,
                "required_reason_apis": ["NSPrivacyAccessedAPICategoryUserDefaults"],
                "declared_reason_apis": [],
                "permissions_used": ["NSCameraUsageDescription"],
                "info_plist": {"NSCameraUsageDescription": "TBD"},
                "supports_account_creation": True,
                "supports_account_deletion": False,
                "privacy_policy_url": "http://example.com",
            }
        )
        self.assertFalse(bad_bundle["ok"])
        codes = {item["code"] for item in bad_bundle["violations"]}
        self.assertIn("menubar_missing_lsuielement", codes)
        self.assertIn("undeclared_required_reason_apis", codes)
        self.assertIn("missing_account_deletion", codes)

    def _release_spec(self, **updates) -> dict:
        return {
            "mode": "app_store", "build_configuration": "Release",
            "privacy_manifest_present": True, "privacy_policy_url": "https://myapp.io/privacy",
            **updates,
        }

    def _three_step_qa(self) -> dict:
        return {
            "implementer": "writer", "self_verify": {"passed": True},
            "fresh_eyes": {"passed": True, "reviewer": "independent-reviewer"},
            "fix_and_recheck": {
                "passed": True, "findings_found": 2, "open_findings": 0,
                "rechecked": True, "rechecked_on_candidate_build": True,
            },
        }

    def _asc_checklist(self) -> dict:
        return dict.fromkeys((
            "build_attached", "export_compliance_declared", "metadata_complete",
            "screenshots_attached", "privacy_manifest_verified",
        ), True)

    def _icp_filing(self) -> dict:
        return {
            "icp_filing_number": "沪ICP备2026012345号-1A", "icp_filing_status": "approved",
            "icp_entity_matches": True, "icp_domain_matches": True,
        }

    def test_pre_submission_three_step_qa_completes_and_rejects_blind_spots(self) -> None:
        for qa in (self._three_step_qa(), dict.fromkeys(("self_verify", "fresh_eyes", "fix_and_recheck"), True)):
            with self.subTest(valid_qa=qa):
                self.assertTrue(self.debugging.verify_bundle_spec(self._release_spec(pre_submission_qa=qa))["ok"])
        variants = [None, False, [], {}, {"self_verify": True, "fresh_eyes": True}]
        for stage in ("self_verify", "fresh_eyes", "fix_and_recheck"):
            for invalid in (False, "true", {"passed": 1}):
                qa = self._three_step_qa()
                qa[stage] = invalid
                variants.append(qa)
        for patch in ({"reviewer": " WRITER "}, {"agent": "writer", "reviewer": "other"}, {"independent": False}):
            qa = self._three_step_qa()
            qa["fresh_eyes"].update(patch)
            variants.append(qa)
        qa = self._three_step_qa()
        qa["fresh_eyes"] = {"passed": True}
        variants.append(qa)
        for patch in (
            {"open_findings": 1}, {"unresolved_findings": 1}, {"open_findings": False},
            {"open_findings": "0"}, {"rechecked": False}, {"rechecked_on_candidate_build": False},
            {"findings_found": -1},
        ):
            qa = self._three_step_qa()
            qa["fix_and_recheck"].update(patch)
            variants.append(qa)
        for fix in ({"passed": True}, {"passed": True, "open_findings": 0, "findings_found": 2}):
            qa = self._three_step_qa()
            qa["fix_and_recheck"] = fix
            variants.append(qa)
        qa = self._three_step_qa()
        qa["open_findings"] = 1
        variants.append(qa)
        qa = self._three_step_qa()
        qa["stage_order"] = ["fresh_eyes", "self_verify", "fix_and_recheck"]
        variants.append(qa)
        for qa in variants:
            with self.subTest(invalid_qa=qa):
                report = self.debugging.verify_bundle_spec(self._release_spec(pre_submission_qa=qa))
                self.assertEqual({v["rule_id"] for v in report["violations"]}, {"DP-012"}, report)
        report = self.debugging.verify_bundle_spec(self._release_spec(require_three_step_qa=True))
        self.assertEqual({v["rule_id"] for v in report["violations"]}, {"DP-012"})

    def test_asc_automation_aliases_require_every_check_and_reject_conflicts(self) -> None:
        for alias in ("asc_automation_checklist", "asc_checklist", "computer_use_asc"):
            with self.subTest(alias=alias):
                self.assertTrue(self.debugging.verify_bundle_spec(self._release_spec(**{alias: self._asc_checklist()}))["ok"])
            for invalid in (None, True, [], {}, {**self._asc_checklist(), "build_attached": "true"}):
                report = self.debugging.verify_bundle_spec(self._release_spec(**{alias: invalid}))
                self.assertEqual({v["rule_id"] for v in report["violations"]}, {"DP-013"}, report)
            for key in self._asc_checklist():
                for value in (False, None):
                    checklist = self._asc_checklist()
                    if value is None:
                        del checklist[key]
                    else:
                        checklist[key] = value
                    with self.subTest(alias=alias, check=key, value=value):
                        report = self.debugging.verify_bundle_spec(self._release_spec(**{alias: checklist}))
                        self.assertEqual({v["rule_id"] for v in report["violations"]}, {"DP-013"}, report)
        report = self.debugging.verify_bundle_spec(self._release_spec(
            asc_checklist=self._asc_checklist(), computer_use_asc={"build_attached": False},
        ))
        self.assertFalse(report["ok"])

    def test_china_mainland_requires_verified_app_icp_and_consistent_entity_domain(self) -> None:
        for market in ({"china_mainland_storefront": True}, {"storefronts": ["US", "CN"]}, {"regions": ["cn"]}):
            for approval in ({"icp_filing_status": "verified"}, {"icp_filing_status": "approved"},
                             {"icp_filing_status": None, "icp_filing_verified": True}):
                with self.subTest(market=market, approval=approval):
                    spec = self._release_spec(**market, **{**self._icp_filing(), **approval})
                    self.assertTrue(self.debugging.verify_bundle_spec(spec)["ok"])
            for patch in (
                {"icp_filing_number": None}, {"icp_filing_number": ""}, {"icp_filing_number": "TBD"},
                {"icp_filing_number": "pending"}, {"icp_filing_number": "办理中"},
                {"icp_filing_number": "沪ICP备2026012345号"}, {"icp_filing_status": "pending"},
                {"icp_filing_status": "pending", "icp_filing_verified": True},
                {"icp_filing_verified": False}, {"icp_entity_matches": False}, {"icp_domain_matches": False},
            ):
                with self.subTest(market=market, invalid_filing=patch):
                    spec = self._release_spec(**market, **{**self._icp_filing(), **patch})
                    report = self.debugging.verify_bundle_spec(spec)
                    self.assertEqual({v["rule_id"] for v in report["violations"]}, {"DP-013"}, report)
            self.assertFalse(self.debugging.verify_bundle_spec(self._release_spec(**market))["ok"])
        spec = self._release_spec(china_mainland_storefront=True, icp_filing_number="京ICP备2026012345号-2A",
                                  icp_filing_verified=True)
        self.assertFalse(self.debugging.verify_bundle_spec(spec)["ok"])
        spec["icp_entity_domain_consistent"] = True
        self.assertTrue(self.debugging.verify_bundle_spec(spec)["ok"])

    def test_submission_gates_preserve_legacy_specs_and_non_store_mode(self) -> None:
        for updates in ({}, {"require_three_step_qa": False}, {"storefronts": ["US"], "icp_filing_number": "TBD"}):
            self.assertTrue(self.debugging.verify_bundle_spec(self._release_spec(**updates))["ok"])
        ignored = self._release_spec(mode="macos_menubar", pre_submission_qa=False,
                                     asc_checklist=False, china_mainland_storefront=True)
        self.assertNotIn("DP-012", {v["rule_id"] for v in self.debugging.verify_bundle_spec(ignored)["violations"]})
        self.assertNotIn("DP-013", {v["rule_id"] for v in self.debugging.verify_bundle_spec(ignored)["violations"]})
        both = self.debugging.verify_bundle_spec(self._release_spec(
            mode="both", pre_submission_qa=False, china_mainland_storefront=True,
        ))
        self.assertTrue({"DP-012", "DP-013"}.issubset({v["rule_id"] for v in both["violations"]}))

    def test_submission_gates_cli_strict_exit_codes(self) -> None:
        good = self._release_spec(pre_submission_qa=self._three_step_qa(), asc_automation_checklist=self._asc_checklist(),
                                  china_mainland_storefront=True, **self._icp_filing())
        for patch, rule in (({}, None), ({"pre_submission_qa": {}}, "DP-012"),
                            ({"asc_automation_checklist": {}}, "DP-013"), ({"icp_filing_number": "TBD"}, "DP-013")):
            with self.subTest(patch=patch):
                proc = subprocess.run(
                    [sys.executable, str(SCRIPT_PATHS["ios-debugging-performance"]), "verify-bundle-spec",
                     "--strict", "--spec-json", json.dumps({**deepcopy(good), **patch}, ensure_ascii=False)],
                    cwd=REPO_ROOT, capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 2 if rule else 0, proc.stderr)
                report = json.loads(proc.stderr if rule else proc.stdout)
                self.assertEqual({v["rule_id"] for v in report["violations"]}, {rule} if rule else set())

    def test_architecture_testing_auditor_and_capability_matrix(self) -> None:
        bad_arch = """
        struct LegacyRoot: View {
            var body: some View {
                NavigationView {
                    Button { } label: { Image(systemName: "bell") }
                }
            }
        }
        @Model final class Bucket {
            @Relationship var notes: [Note] = []
        }
        func setup() {
            _ = try! ModelContainer(for: Bucket.self)
            _ = CKContainer.default()
            _ = LanguageModelSession()
        }
        @Test func emptyCheck() async throws {
            try await Task.sleep(for: .milliseconds(20))
        }
        """
        findings = self.architecture.audit_source(bad_arch)
        rules = {item["rule_id"] for item in findings}
        self.assertEqual(rules, {"AT-001", "AT-002", "AT-003", "AT-004", "AT-005", "AT-006", "AT-008", "AT-010"})

        valid_swift_testing = """
        @Test func routerResolvesDeepLink() throws {
            let route = try #require(Router.parse("app://item/42"))
            #expect(route == .detail(42))
        }
        """
        self.assertEqual(self.architecture.audit_source(valid_swift_testing), [])

        undiverged_root_shell = """
        struct FinAppRootShell: View {
            var body: some View {
                NavigationStack {
                    OverviewScreen()
                }
                .overlay(alignment: .bottom) {
                    floatingCapsuleDock
                }
            }
        }
        """
        nav_findings = self.architecture.audit_source(undiverged_root_shell)
        self.assertIn("AT-011", {item["rule_id"] for item in nav_findings})

        macos_with_bottom_capsule = """
        #if os(macOS)
        struct MacShell: View {
            var body: some View {
                NavigationSplitView { Sidebar() } detail: { Detail() }
                    .safeAreaInset(edge: .bottom) { bottomCapsuleDock }
                    .toolbar { ToolbarItem { Button("1") {}.keyboardShortcut("1", modifiers: .command) } }
            }
        }
        #elseif os(iOS)
        struct IOSShell: View {
            var body: some View {
                NavigationStack { OverviewScreen() }
                    .safeAreaInset(edge: .bottom) { bottomCapsuleDock }
            }
        }
        #endif
        """
        self.assertIn("AT-011", {item["rule_id"] for item in self.architecture.audit_source(macos_with_bottom_capsule)})

        diverged_root_shell = """
        struct FinAppRootShell: View {
            var body: some View {
                #if os(macOS)
                NavigationSplitView {
                    SidebarList()
                } detail: {
                    DetailColumns()
                }
                .toolbar {
                    ToolbarItem {
                        Button("Overview") {}
                            .keyboardShortcut("1", modifiers: .command)
                    }
                }
                #elseif os(iOS)
                NavigationStack {
                    OverviewScreen()
                }
                .safeAreaInset(edge: .bottom) {
                    Capsule().glassEffect()
                }
                #endif
            }
        }
        """
        self.assertEqual(self.architecture.audit_source(diverged_root_shell), [])

        serialized = self.architecture.check_capability_matrix(
            {
                "capabilities": [
                    {
                        "name": "on_device_summary",
                        "availability_checked": True,
                        "fallback_mode": "plain_excerpt",
                        "permission_denied_handled": True,
                        "offline_or_timeout_budget_ms": 2000,
                        "memory_budget_mb": 80,
                    }
                ],
                "work_packages": [
                    {"id": "WP1", "owned_paths": ["Sources/Core"], "verify_cmd": "swift test --filter CoreTests"},
                    {
                        "id": "WP2",
                        "owned_paths": ["Sources/Feature"],
                        "depends_on": ["WP1"],
                        "verify_cmd": "swift test --filter FeatureTests",
                    },
                    {
                        "id": "WP3",
                        "owned_paths": ["Sources/Core/Sub"],
                        "depends_on": ["WP2"],
                        "verify_cmd": "swift test --filter SubTests",
                    },
                ],
                "proposes_new_skill": True,
                "skill_audit_checked_existing": True,
            }
        )
        self.assertTrue(serialized["ok"], serialized)

        null_and_cycle = self.architecture.check_capability_matrix(
            {
                "capabilities": [
                    None,
                    {
                        "name": "broken_ai",
                        "availability_checked": True,
                        "fallback_mode": None,
                        "permission_denied_handled": True,
                        "offline_or_timeout_budget_ms": 1000,
                        "memory_budget_mb": 64,
                    },
                ],
                "work_packages": [
                    {"id": "A", "owned_paths": ["Sources/Shared"], "depends_on": ["B"], "verify_cmd": "swift test"},
                    {"id": "B", "owned_paths": ["Sources/Shared"], "depends_on": ["A"], "verify_cmd": "swift test"},
                ],
            }
        )
        self.assertFalse(null_and_cycle["ok"])
        codes = {item["code"] for item in null_and_cycle["violations"]}
        self.assertIn("malformed_capability_entry:0", codes)
        self.assertIn("missing_fallback_mode:broken_ai", codes)
        self.assertIn("dependency_cycle_detected", codes)

    def test_skill_contract_audit_eval_and_offline_description_eval_pass_for_all_three(self) -> None:
        for skill in EXPECTED_CARD_MAP:
            drawer = json.loads((SKILLS_DIR / skill / "references" / "eval-cases.json").read_text(encoding="utf-8"))
            mock_table = [bool(item["should_trigger"]) for item in drawer["trigger_evals"]]
            for subcmd in (
                ["audit", "--skill", skill, "--strict"],
                ["eval", "--skill", skill, "--strict"],
                ["description-eval", "--skill", skill, "--mock-jev-json", json.dumps(mock_table), "--strict"],
            ):
                proc = subprocess.run(
                    [sys.executable, str(SKILL_CONTRACT), *subcmd],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"{skill} {' '.join(subcmd)} failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
