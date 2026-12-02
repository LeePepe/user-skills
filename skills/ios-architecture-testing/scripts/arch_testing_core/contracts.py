"""Deterministic validators for navigation/migration, SwiftData, test-contract, and simplify-refactor manifests."""
from __future__ import annotations

from typing import Any, Mapping

REQUIRED_BOUNDARY_BUCKETS = frozenset({"normal", "empty", "extreme", "invalid", "regression"})
SIMPLIFY_DIMENSIONS = ("duplication", "abstractions", "naming", "readability", "performance", "conventions")


def _nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _nonempty_list(val: Any) -> bool:
    return isinstance(val, list) and len(val) > 0 and all(_nonempty_str(x) if isinstance(x, str) else bool(x) for x in val)


def _check_lifecycle_planes(
    matrix: Any,
    *,
    rule_id: str,
    card_slug: str,
    fail_fn: Any,
) -> None:
    if not isinstance(matrix, Mapping):
        fail_fn(rule_id, card_slug, "missing_lifecycle_matrix", "Declare a `task`, `data`, and `ui` owner-cancel-recover matrix.")
        return
    for plane in ("task", "data", "ui"):
        row = matrix.get(plane)
        if not isinstance(row, Mapping):
            fail_fn(rule_id, card_slug, f"missing_lifecycle_plane:{plane}", f"Lifecycle plane `{plane}` must be an object.")
            continue
        owner = row.get("owner")
        cancel = row.get("cancel") or row.get("cancel_action") or row.get("cancel_path")
        recover = row.get("recover") or row.get("recovery") or row.get("recovery_action") or row.get("recovery_path")
        if not _nonempty_str(owner):
            fail_fn(rule_id, card_slug, f"missing_owner:{plane}", f"Lifecycle plane `{plane}` requires non-empty `owner`.")
        if not _nonempty_str(cancel):
            fail_fn(rule_id, card_slug, f"missing_cancel:{plane}", f"Lifecycle plane `{plane}` requires non-empty `cancel` policy.")
        if not _nonempty_str(recover):
            fail_fn(rule_id, card_slug, f"missing_recover:{plane}", f"Lifecycle plane `{plane}` requires non-empty `recover` policy (teardown alone is insufficient).")


def _check_authority_block(
    auth: Any,
    *,
    stage: str,
    rule_id: str,
    card_slug: str,
    fail_fn: Any,
    require_build: bool = True,
) -> None:
    if not isinstance(auth, Mapping):
        fail_fn(rule_id, card_slug, "missing_authority_block", "Declare `authority` acknowledging non-official source lineage and current Apple SDK docs.")
        return
    if auth.get("non_official_source_acknowledged") is not True:
        fail_fn(
            rule_id,
            card_slug,
            "missing_non_official_disclaimer",
            "Set `authority.non_official_source_acknowledged = true` (local skill syntheses are not official Apple API documentation).",
        )
    if not _nonempty_str(auth.get("sdk_version")) or not _nonempty_str(auth.get("sdk_doc_ref")):
        fail_fn(
            rule_id,
            card_slug,
            "missing_current_sdk_doc_authority",
            "Provide non-empty `authority.sdk_version` and `authority.sdk_doc_ref` grounding API behavior in current Apple SDK documentation.",
        )
    if require_build and stage in {"review", "release"} and not _nonempty_str(auth.get("build_test_evidence")):
        fail_fn(
            rule_id,
            card_slug,
            "missing_build_test_evidence",
            f"Stage `{stage}` requires non-empty `authority.build_test_evidence` from real xcode-cli execution.",
        )


def score_verify_assertions(block: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce `1 Verify = 1 Assertion` anti-inflation and Fatal-step zeroing (`TK08`)."""
    raw_verify = block.get("verify_lines")
    verify_lines = [str(v).strip() for v in raw_verify if str(v).strip()] if isinstance(raw_verify, list) else []
    raw_assertions = block.get("assertions")
    assertions = [dict(a) for a in raw_assertions if isinstance(a, Mapping)] if isinstance(raw_assertions, list) else []
    completed = block.get("completed", True) is not False
    max_points = int(block.get("points") if isinstance(block.get("points"), int) and not isinstance(block.get("points"), bool) else (len(verify_lines) or 1))
    violations: list[str] = []

    if len(verify_lines) != len(assertions):
        violations.append(
            f"assertion_count_mismatch: expected 1:1 mapping ({len(verify_lines)} verify_lines vs {len(assertions)} assertions)"
        )

    fatal_failed = not completed
    passed_count = 0
    for idx, item in enumerate(assertions):
        vline = verify_lines[idx] if idx < len(verify_lines) else str(item.get("check") or f"verify_{idx + 1}")
        non_fatal = "(non-fatal)" in vline.lower()
        sev = str(item.get("severity") or ("soft" if ("evidence" in item or "why_soft" in item) else "hard")).strip().lower()
        fatal = bool(item["fatal"]) if "fatal" in item and isinstance(item["fatal"], bool) else (not non_fatal)
        passed = item.get("passed") is True
        if sev in {"soft", "soft_advisory"}:
            if not _nonempty_str(item.get("evidence")) or not _nonempty_str(item.get("why_soft")):
                violations.append(f"soft_assertion_missing_evidence:{idx}")
                fatal_failed = True
        if passed:
            passed_count += 1
        elif fatal:
            fatal_failed = True

    if violations:
        fatal_failed = True
    earned = 0 if fatal_failed else (round(max_points * passed_count / len(assertions)) if assertions else max_points)
    return {
        "ok": not violations and not fatal_failed,
        "verify_count": len(verify_lines),
        "assertion_count": len(assertions),
        "fatal_failed": fatal_failed,
        "earned_points": earned,
        "max_points": max_points,
        "violations": violations,
    }


def check_navigation_acceptance(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate Card 10 (`TK12`) navigation, OS migration, and assistive-input acceptance manifest."""
    violations: list[dict[str, str]] = []
    slug = "ios-architecture-navigation-migration"

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    stage = str(manifest.get("stage") or "release").strip().lower()
    if stage not in {"planning", "plan", "review", "release"}:
        fail("NA-005", slug, "invalid_stage", "`stage` must be one of `planning`, `review`, or `release`.")
    norm_stage = "planning" if stage == "plan" else stage

    adm = manifest.get("admission_failure_contract")
    if not isinstance(adm, Mapping) or not _nonempty_list(adm.get("entry_conditions")) or not _nonempty_list(adm.get("failure_modes")) or not _nonempty_str(adm.get("resolution_owner")):
        fail("NA-001", slug, "missing_preimplementation_admission_contract", "Declare `admission_failure_contract` with non-empty `entry_conditions`, `failure_modes`, and `resolution_owner` before coding.")

    _check_lifecycle_planes(manifest.get("lifecycle_matrix"), rule_id="NA-002", card_slug=slug, fail_fn=fail)

    rg = manifest.get("router_graph")
    if not isinstance(rg, Mapping) or rg.get("defined_before_views_and_deeplinks") is not True or not _nonempty_str(rg.get("artifact")):
        fail("NA-003", slug, "router_graph_not_frozen_before_views", "Freeze router state diagram BEFORE screen/deep-link implementation (`router_graph.defined_before_views_and_deeplinks = true` + `artifact`).")

    if not _nonempty_str(manifest.get("deployment_floor")):
        fail("NA-004", slug, "missing_deployment_floor", "Declare non-empty `deployment_floor` for OS API migration tracking.")
    os_versions = manifest.get("supported_os_versions")
    if not _nonempty_list(os_versions) or not all(_nonempty_str(v) for v in os_versions):
        fail("NA-004", slug, "missing_supported_os_versions", "Declare non-empty `supported_os_versions` list.")
        os_versions = []
    api_migs = manifest.get("api_migrations")
    if not isinstance(api_migs, list) or not api_migs:
        fail("NA-004", slug, "missing_api_migrations_inventory", "Maintain non-empty `api_migrations` inventory (`legacy_api`, `replacement_api`, `behavior_delta`).")
    else:
        for idx, item in enumerate(api_migs):
            if not isinstance(item, Mapping) or not all(_nonempty_str(item.get(k)) for k in ("legacy_api", "replacement_api", "behavior_delta")):
                fail("NA-004", slug, f"incomplete_api_migration:{idx}", "`api_migrations` entries require `legacy_api`, `replacement_api`, and `behavior_delta`.")

    os_regs = manifest.get("os_version_regressions")
    if norm_stage in {"review", "release"}:
        if not isinstance(os_regs, Mapping):
            fail("NA-004", slug, "missing_os_version_regressions", "Provide `os_version_regressions` keyed by every declared OS version.")
        else:
            for ver in os_versions:
                res = os_regs.get(ver)
                if not isinstance(res, Mapping) or res.get("compile_passed") is not True or res.get("runtime_behavior_passed") is not True or not _nonempty_str(res.get("evidence")):
                    fail("NA-004", slug, f"incomplete_os_regression:{ver}", f"OS version `{ver}` requires BOTH `compile_passed: true` AND `runtime_behavior_passed: true` with `evidence`.")

    a11y = manifest.get("accessibility_acceptance")
    if not isinstance(a11y, Mapping):
        fail("NA-005", slug, "missing_accessibility_acceptance", "Provide `accessibility_acceptance` block.")
    else:
        if a11y.get("layout_and_copy_upfront") is not True:
            fail("NA-005", slug, "missing_layout_and_copy_rework_guard", "Set `accessibility_acceptance.layout_and_copy_upfront = true` (late accessibility forces both layout AND copy rework).")
        flows = a11y.get("core_flows")
        flow_res = a11y.get("flow_results")
        if not _nonempty_list(flows) or not all(_nonempty_str(f) for f in flows):
            fail("NA-005", slug, "missing_core_flows", "Declare non-empty `accessibility_acceptance.core_flows`.")
        elif norm_stage in {"review", "release"}:
            if not isinstance(flow_res, Mapping):
                fail("NA-005", slug, "missing_flow_results", "Provide per-flow `flow_results` for VoiceOver, Dynamic Type, keyboard, and assistive input.")
            else:
                for flow in flows:
                    f_entry = flow_res.get(flow)
                    if not isinstance(f_entry, Mapping):
                        fail("NA-005", slug, f"missing_flow_acceptance:{flow}", f"Missing accessibility acceptance results for flow `{flow}`.")
                        continue
                    for check_key in ("voiceover", "dynamic_type", "keyboard"):
                        if f_entry.get(check_key) is not True and not _nonempty_str(f_entry.get(check_key)):
                            fail("NA-005", slug, f"missing_{check_key}:{flow}", f"Flow `{flow}` requires `{check_key}` pass.")
                    assistive = f_entry.get("assistive_input")
                    if not _nonempty_str(assistive) or assistive.strip().lower() in {"cmd+1", "⌘1", "keyboard_only", "shortcuts_only"}:
                        fail("NA-005", slug, f"missing_assistive_input:{flow}", f"Flow `{flow}` requires explicit `assistive_input` evidence (e.g., Voice Control / Switch Control / AssistiveTouch), not keyboard shortcuts alone.")

    _check_authority_block(manifest.get("authority"), stage=norm_stage, rule_id="NA-006", card_slug=slug, fail_fn=fail)
    return {
        "ok": len(violations) == 0,
        "skill": "ios-architecture-testing",
        "subcommand": "check-navigation-acceptance",
        "stage": norm_stage,
        "violation_count": len(violations),
        "violations": violations,
    }


def check_swiftdata_contract(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate Card 11 (`TK21`) SwiftData store-preserving recovery, inventory, and per-version read+write fixtures."""
    violations: list[dict[str, str]] = []
    slug = "swiftdata-persistence-and-migration"

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    stage = str(manifest.get("stage") or "release").strip().lower()
    norm_stage = "planning" if stage == "plan" else stage

    rec = manifest.get("store_recovery")
    if not isinstance(rec, Mapping):
        fail("SDC-001", slug, "missing_store_recovery", "Declare `store_recovery` ownership and controlled retry state machine.")
    else:
        if not _nonempty_str(rec.get("store_owner")) or not _nonempty_str(rec.get("visible_error_state")):
            fail("SDC-001", slug, "missing_store_owner_or_error_ui", "`store_recovery` requires non-empty `store_owner` and `visible_error_state`.")
        if rec.get("preserves_old_store_on_failure") is not True or rec.get("forbids_delete_store_recovery") is not True:
            fail("SDC-002", slug, "store_destruction_or_unpreserved_failure", "Persistence failure MUST preserve the old store (`preserves_old_store_on_failure: true`) and forbid `deleteStore`/`removeItem` recovery (`forbids_delete_store_recovery: true`).")
        states = rec.get("retry_state_machine")
        if not _nonempty_list(states) or len(states) < 3:
            fail("SDC-002", slug, "incomplete_retry_state_machine", "`store_recovery.retry_state_machine` must list >=3 controlled states (e.g., failed_preserved -> retrying -> ready).")

    inv = manifest.get("pre_change_inventory")
    if not isinstance(inv, Mapping):
        fail("SDC-003", slug, "missing_pre_change_inventory", "Declare `pre_change_inventory` (fields optionality/uniqueness, relationships delete_rule/cycles, inheritance_or_composition).")
    else:
        fields = inv.get("fields")
        if not isinstance(fields, list) or not fields or not all(
            isinstance(f, Mapping) and _nonempty_str(f.get("name")) and _nonempty_str(f.get("optionality")) and _nonempty_str(f.get("uniqueness"))
            for f in fields
        ):
            fail("SDC-003", slug, "incomplete_field_inventory", "`pre_change_inventory.fields` must specify `name`, `optionality`, and `uniqueness` for each changed attribute.")
        rels = inv.get("relationships")
        if not isinstance(rels, list) or not all(
            isinstance(r, Mapping) and _nonempty_str(r.get("name")) and _nonempty_str(r.get("delete_rule")) and r.get("cycle_checked") is True
            for r in rels
        ):
            fail("SDC-003", slug, "incomplete_relationship_inventory", "`pre_change_inventory.relationships` entries require `name`, `delete_rule`, and `cycle_checked: true`.")
        inh = inv.get("inheritance_or_composition")
        if not isinstance(inh, Mapping) or inh.get("strategy") not in {"composition", "inheritance"} or not _nonempty_str(inh.get("rationale")):
            fail("SDC-003", slug, "missing_inheritance_vs_composition_decision", "Declare `inheritance_or_composition` (`strategy: composition|inheritance` + `rationale`).")
        elif inh.get("strategy") == "inheritance" and (inh.get("shared_query_semantics") is not True or not _nonempty_str(inh.get("migration_plan"))):
            fail("SDC-003", slug, "unjustified_model_inheritance", "`@Model` inheritance requires `shared_query_semantics: true` and a documented `migration_plan`.")

    versions = manifest.get("schema_versions")
    transitions = manifest.get("transitions")
    if not isinstance(versions, list) or len(versions) < 2 or not all(_nonempty_str(v) for v in versions):
        fail("SDC-005", slug, "invalid_schema_versions", "`schema_versions` must list at least 2 ordered schema versions (e.g., `['V1', 'V2']`).")
    elif not isinstance(transitions, list):
        fail("SDC-005", slug, "missing_transitions_list", "`transitions` must list migration fixtures for every historical schema transition.")
    else:
        by_pair = {
            (str(t.get("from")).strip(), str(t.get("to")).strip()): t
            for t in transitions
            if isinstance(t, Mapping)
        }
        for idx in range(len(versions) - 1):
            pair = (versions[idx].strip(), versions[idx + 1].strip())
            tr = by_pair.get(pair)
            label = f"{pair[0]}->{pair[1]}"
            if tr is None:
                fail("SDC-005", slug, f"missing_historical_transition:{label}", f"Every historical schema transition requires a fixture & test; missing `{label}`.")
                continue
            if not _nonempty_str(tr.get("fixture_path")) or not _nonempty_str(tr.get("fixture_sha256")) or not _nonempty_str(tr.get("test_name")):
                fail("SDC-005", slug, f"missing_transition_fixture:{label}", f"Transition `{label}` requires `fixture_path`, `fixture_sha256`, and `test_name`.")
            if norm_stage in {"review", "release"}:
                if tr.get("post_migration_read_verified") is not True or tr.get("post_migration_write_save_verified") is not True:
                    fail(
                        "SDC-004",
                        slug,
                        f"missing_dual_read_write_verification:{label}",
                        f"Transition `{label}` MUST verify BOTH `post_migration_read_verified: true` AND `post_migration_write_save_verified: true`.",
                    )
                if tr.get("relationship_and_nil_verified") is not True:
                    fail("SDC-004", slug, f"missing_relationship_nil_verification:{label}", f"Transition `{label}` requires `relationship_and_nil_verified: true`.")

    _check_authority_block(manifest.get("authority"), stage=norm_stage, rule_id="SDC-006", card_slug=slug, fail_fn=fail)
    return {
        "ok": len(violations) == 0,
        "skill": "ios-architecture-testing",
        "subcommand": "check-swiftdata-contract",
        "stage": norm_stage,
        "violation_count": len(violations),
        "violations": violations,
    }


def check_test_contract(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate Card 12 (`TK25` + `TK20` + `TK08`) test contract, parameterized evals, sensitivity, and 1:1 assertion gates."""
    violations: list[dict[str, str]] = []
    slug = "test-contracts-and-regression-gates"

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    stage = str(contract.get("stage") or "release").strip().lower()
    norm_stage = "planning" if stage in {"plan", "planning"} else stage

    adm = contract.get("admission_failure_contract")
    if not isinstance(adm, Mapping) or not _nonempty_list(adm.get("accepted_inputs")) or not _nonempty_list(adm.get("rejected_inputs")):
        fail("TC-001", slug, "missing_admission_failure_contract", "Declare `admission_failure_contract` with non-empty `accepted_inputs` and `rejected_inputs` before coding.")
    elif norm_stage in {"review", "release"} and adm.get("red_to_minimal_green_recorded") is not True:
        fail("TC-001", slug, "missing_red_to_minimal_green", "Record `red_to_minimal_green_recorded: true` proving fail-first RED -> minimal GREEN progression.")

    _check_lifecycle_planes(contract.get("lifecycle_recovery"), rule_id="TC-002", card_slug=slug, fail_fn=fail)

    seams = contract.get("black_box_seams")
    if not isinstance(seams, Mapping) or not _nonempty_str(seams.get("public_io_boundary")) or seams.get("couples_to_private_views") is not False:
        fail("TC-003", slug, "brittle_or_missing_black_box_seam", "Declare stable `black_box_seams.public_io_boundary` and `couples_to_private_views: false`.")

    param = contract.get("parameterized_eval")
    if param is not None:
        if not isinstance(param, Mapping):
            fail("AT-012", slug, "invalid_parameterized_eval", "`parameterized_eval` must be an object.")
        else:
            buckets = {str(b).strip().lower() for b in (param.get("boundary_buckets") or []) if isinstance(b, str)}
            missing_buckets = sorted(REQUIRED_BOUNDARY_BUCKETS - buckets)
            if missing_buckets:
                fail("AT-012", slug, "missing_boundary_buckets", f"Parameterized dataset missing boundary bucket(s): {', '.join(missing_buckets)}.")
            if param.get("uses_custom_test_string_convertible") is not True:
                fail("AT-012", slug, "missing_custom_test_string_convertible", "Require `uses_custom_test_string_convertible: true` (or enum labels) for sample diagnostics.")
            pairing = str(param.get("pairing_mode") or "").strip().lower()
            if pairing not in {"single_collection", "zip", "budgeted_cartesian"}:
                fail("AT-013", slug, "invalid_pairing_mode", "`parameterized_eval.pairing_mode` must be `single_collection`, `zip`, or `budgeted_cartesian`.")
            elif pairing == "budgeted_cartesian" and not _nonempty_str(param.get("scale_budget")):
                fail("AT-013", slug, "missing_cartesian_scale_budget", "`budgeted_cartesian` requires non-empty `scale_budget` (e.g., `.timeLimit(.minutes(1))`).")

    sens = contract.get("sensitivity_and_flake")
    if not isinstance(sens, Mapping):
        fail("TC-004", slug, "missing_sensitivity_and_flake", "Declare `sensitivity_and_flake` with mutation/fault cases and explicit `repeat_run_policy`.")
    else:
        muts = sens.get("mutation_or_fault_cases")
        if norm_stage in {"review", "release"} and (
            not isinstance(muts, list)
            or not muts
            or not all(isinstance(m, Mapping) and _nonempty_str(m.get("seeded_defect")) and _nonempty_str(m.get("caught_by_test")) for m in muts)
        ):
            fail("TC-004", slug, "missing_mutation_or_fault_sensitivity", "Record >=1 `mutation_or_fault_cases` item with `seeded_defect` and `caught_by_test` proving assertion sensitivity.")
        if not _nonempty_str(sens.get("repeat_run_policy")):
            fail("TC-004", slug, "missing_repeat_run_policy", "Declare explicit `repeat_run_policy` for flake/concurrency recurrence checks.")

    disc = contract.get("assertion_discipline")
    if disc is not None:
        if not isinstance(disc, Mapping):
            fail("TC-007", slug, "invalid_assertion_discipline", "`assertion_discipline` must be an object.")
        else:
            scored = score_verify_assertions(disc)
            for v in scored["violations"]:
                fail("TC-007", slug, v, "Enforce `1 Verify = 1 Assertion` cardinality and soft-assertion evidence discipline.")
            if scored["fatal_failed"] and not scored["violations"]:
                fail("TC-007", slug, "fatal_step_zeroed", "A fatal step assertion failed or timed out, zeroing the step score (`earned_points = 0`).")

    stages = contract.get("stage_evidence")
    required_stages = ("plan",) if norm_stage == "planning" else (("plan", "review") if norm_stage == "review" else ("plan", "review", "release"))
    if not isinstance(stages, Mapping) or any(not _nonempty_str(stages.get(s)) for s in required_stages):
        fail("TC-006", slug, "missing_three_stage_evidence", f"Stage `{norm_stage}` requires non-empty `stage_evidence` for: {', '.join(required_stages)}.")

    _check_authority_block(contract.get("authority"), stage=norm_stage, rule_id="TC-005", card_slug=slug, fail_fn=fail)
    return {
        "ok": len(violations) == 0,
        "skill": "ios-architecture-testing",
        "subcommand": "check-test-contract",
        "stage": norm_stage,
        "violation_count": len(violations),
        "violations": violations,
    }


def check_refactor_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Validate Card 13 (`TK15`) Simplify-Review readability, performance baseline, and SDK authority evidence."""
    violations: list[dict[str, str]] = []
    slug = "refactor-review-and-skill-audit"

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    simp = evidence.get("simplify_review")
    if not isinstance(simp, Mapping):
        fail("AT-007", slug, "missing_simplify_review", "Provide `simplify_review` covering duplication, abstractions, naming, readability, performance, and conventions.")
    else:
        for dim in SIMPLIFY_DIMENSIONS:
            item = simp.get(dim)
            if not isinstance(item, Mapping):
                fail("AT-007", slug, f"missing_simplify_dimension:{dim}", f"Simplify review must evaluate `{dim}` (`status: reviewed|not_applicable` + `evidence`).")
                continue
            status = str(item.get("status") or "").strip().lower()
            note = item.get("evidence") or item.get("reason")
            if status not in {"reviewed", "not_applicable"} or not _nonempty_str(note):
                fail("AT-007", slug, f"incomplete_simplify_dimension:{dim}", f"`simplify_review.{dim}` requires `status` (`reviewed`|`not_applicable`) and non-empty `evidence`/`reason`.")
        perf = simp.get("performance")
        if isinstance(perf, Mapping) and str(perf.get("status") or "").strip().lower() == "reviewed":
            if not _nonempty_str(perf.get("pre_baseline")) or not _nonempty_str(perf.get("post_baseline")):
                fail("AT-007", slug, "missing_perf_baseline_reconciliation", "Reviewed `simplify_review.performance` requires `pre_baseline` and `post_baseline` reconciliation.")
        read_item = simp.get("readability")
        if isinstance(read_item, Mapping) and str(read_item.get("status") or "").strip().lower() == "reviewed":
            if read_item.get("control_flow_and_cognitive_load_checked") is not True:
                fail("AT-007", slug, "missing_readability_cognitive_load_check", "`simplify_review.readability` requires `control_flow_and_cognitive_load_checked: true` (shorter diff alone is not clarity).")

    if evidence.get("non_official_skill_disclaimer") is not True:
        fail("AT-007", slug, "missing_third_party_skill_disclaimer", "Set `non_official_skill_disclaimer = true` acknowledging third-party skill digests are not official Apple API docs.")

    uses_apple = evidence.get("uses_apple_api", True)
    if uses_apple is True:
        build_exit = evidence.get("build_exit")
        if (
            not _nonempty_str(evidence.get("sdk_version"))
            or not _nonempty_str(evidence.get("sdk_doc_ref"))
            or not _nonempty_str(evidence.get("build_command"))
            or isinstance(build_exit, bool)
            or build_exit != 0
        ):
            fail("AT-007", slug, "missing_current_sdk_or_build_authority", "When `uses_apple_api = true`, provide `sdk_version`, `sdk_doc_ref`, `build_command`, and integer `build_exit = 0`.")
    elif uses_apple is False and not _nonempty_str(evidence.get("non_apple_reason")):
        fail("AT-007", slug, "missing_non_apple_reason", "When `uses_apple_api = false`, provide a non-empty `non_apple_reason`.")

    return {
        "ok": len(violations) == 0,
        "skill": "ios-architecture-testing",
        "subcommand": "check-refactor-evidence",
        "violation_count": len(violations),
        "violations": violations,
    }
