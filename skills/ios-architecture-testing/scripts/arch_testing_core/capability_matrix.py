"""Capability fallback, 5-platform input modality, unsupported-recovery, and work-package DAG validator."""
from __future__ import annotations

from typing import Any


def _paths_overlap(path_a: str, path_b: str) -> bool:
    a = path_a.strip("/").strip()
    b = path_b.strip("/").strip()
    if not a or not b:
        return True
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def check_capability_matrix(matrix: dict[str, Any]) -> dict[str, Any]:
    violations: list[dict[str, str]] = []

    def fail(rule_id: str, card_slug: str, code: str, detail: str) -> None:
        violations.append({"rule_id": rule_id, "card_slug": card_slug, "code": code, "detail": detail})

    raw_caps = matrix.get("capabilities")
    if raw_caps is not None and not isinstance(raw_caps, list):
        fail(
            "AT-010",
            "apple-intelligence-and-special-platforms",
            "invalid_capabilities_list",
            "`capabilities` must be a JSON array of capability objects.",
        )
        raw_caps = []

    for idx, cap in enumerate(raw_caps or []):
        if not isinstance(cap, dict):
            fail(
                "AT-010",
                "apple-intelligence-and-special-platforms",
                f"malformed_capability_entry:{idx}",
                f"`capabilities[{idx}]` must be a JSON object.",
            )
            continue
        raw_name = cap.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else f"<unnamed:{idx}>"
        if not isinstance(raw_name, str) or not raw_name.strip():
            fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_capability_name:{idx}", f"`capabilities[{idx}]` requires a non-empty string `name`.")
        if cap.get("availability_checked") is not True:
            fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_availability_check:{name}", f"Capability `{name}` must check OS/device/model availability (`availability_checked: true`) before invocation.")
        fallback = cap.get("fallback_mode")
        if not isinstance(fallback, str) or not fallback.strip():
            fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_fallback_mode:{name}", f"Capability `{name}` must define a non-empty string `fallback_mode` for unsupported hardware or disabled permissions.")
        if cap.get("permission_denied_handled") is not True:
            fail("AT-009", "feature-generators-and-apple-platform-integration", f"missing_permission_denied_path:{name}", f"Capability `{name}` must test and handle permission-denied / restricted states (`permission_denied_handled: true`).")
        timeout_ms = cap.get("offline_or_timeout_budget_ms")
        mem_mb = cap.get("memory_budget_mb")
        if not isinstance(timeout_ms, (int, float)) or isinstance(timeout_ms, bool) or timeout_ms <= 0:
            fail("AT-009", "feature-generators-and-apple-platform-integration", f"missing_timeout_budget:{name}", f"Capability `{name}` requires positive numeric `offline_or_timeout_budget_ms`.")
        if not isinstance(mem_mb, (int, float)) or isinstance(mem_mb, bool) or mem_mb <= 0:
            fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_memory_budget:{name}", f"Capability `{name}` requires positive numeric `memory_budget_mb`.")
        if "recovery_policy" in cap and (not isinstance(cap.get("recovery_policy"), str) or not str(cap.get("recovery_policy")).strip()):
            fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_task_recovery_policy:{name}", f"Capability `{name}` `recovery_policy` must declare a non-empty post-timeout/post-cancel recovery strategy (`K6`).")

    require_platform = matrix.get("require_platform_contract") is True
    modalities = matrix.get("platform_input_modalities")
    if modalities is not None or require_platform:
        required_families = ("iPhone", "iPad", "Mac", "Watch", "Vision")
        allowed_modalities = {"touch", "pointer", "watch", "spatial", "keyboard"}
        if not isinstance(modalities, dict):
            fail("AT-010", "apple-intelligence-and-special-platforms", "missing_platform_input_modalities", "Declare 5-platform `platform_input_modalities` (`iPhone`, `iPad`, `Mac`, `Watch`, `Vision` -> Touch/Pointer/Watch/Spatial).")
        else:
            for fam in required_families:
                spec = modalities.get(fam)
                if not isinstance(spec, str) or not spec.strip() or not any(tok in spec.lower() for tok in allowed_modalities):
                    fail("AT-010", "apple-intelligence-and-special-platforms", f"missing_platform_modality:{fam}", f"Platform `{fam}` must declare an explicit input modality adaptation (`Touch`, `Pointer`, `Watch`, or `Spatial`).")

    if "task_recovery_policy" in matrix or require_platform:
        trp = matrix.get("task_recovery_policy")
        if not isinstance(trp, str) or not trp.strip():
            fail("AT-010", "apple-intelligence-and-special-platforms", "missing_task_recovery_policy", "Declare non-empty `task_recovery_policy` specifying recovery/restart after timeout or cancellation (`K6`).")

    unsup = matrix.get("unsupported_recovery_scenarios")
    if unsup is not None or require_platform:
        if not isinstance(unsup, list) or len(unsup) < 1:
            fail("AT-010", "apple-intelligence-and-special-platforms", "missing_unsupported_recovery_scenarios", "Provide `>=1` executed `unsupported_recovery_scenarios` entry verifying `unsupported -> fallback -> recovery` (`K45/K46`).")
        else:
            for idx, item in enumerate(unsup):
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("scenario"), str)
                    or not item["scenario"].strip()
                    or item.get("fallback_verified") is not True
                    or item.get("recovery_verified") is not True
                    or not isinstance(item.get("test_evidence"), str)
                    or not item["test_evidence"].strip()
                ):
                    fail("AT-010", "apple-intelligence-and-special-platforms", f"incomplete_unsupported_recovery_scenario:{idx}", "`unsupported_recovery_scenarios` entries require `scenario`, `fallback_verified: true`, `recovery_verified: true`, and `test_evidence`.")

    if "authority" in matrix or require_platform:
        auth = matrix.get("authority")
        if (
            not isinstance(auth, dict)
            or auth.get("non_official_source_acknowledged") is not True
            or not isinstance(auth.get("sdk_version"), str)
            or not auth["sdk_version"].strip()
            or not isinstance(auth.get("sdk_doc_ref"), str)
            or not auth["sdk_doc_ref"].strip()
        ):
            fail("AT-010", "apple-intelligence-and-special-platforms", "missing_sdk_authority_boundary", "`authority` requires `non_official_source_acknowledged: true`, `sdk_version`, and `sdk_doc_ref` (`K47/K55`).")

    raw_packages = matrix.get("work_packages")
    if raw_packages is not None and not isinstance(raw_packages, list):
        fail("AT-007", "refactor-review-and-skill-audit", "invalid_work_packages_list", "`work_packages` must be a JSON array of work-package objects.")
        raw_packages = []

    packages: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, pkg in enumerate(raw_packages or []):
        if not isinstance(pkg, dict):
            fail("AT-007", "refactor-review-and-skill-audit", f"malformed_work_package:{idx}", f"`work_packages[{idx}]` must be a JSON object.")
            continue
        raw_id = pkg.get("id")
        pid = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else f"WP{idx+1}"
        if not isinstance(raw_id, str) or not raw_id.strip():
            fail("AT-007", "refactor-review-and-skill-audit", f"missing_package_id:{idx}", f"`work_packages[{idx}]` requires a non-empty string `id`.")
        elif pid in seen_ids:
            fail("AT-007", "refactor-review-and-skill-audit", f"duplicate_package_id:{pid}", f"Duplicate work package ID `{pid}`.")
        seen_ids.add(pid)
        packages.append({**pkg, "_pid": pid})

    dep_graph: dict[str, set[str]] = {}
    for pkg in packages:
        pid = pkg["_pid"]
        owned = pkg.get("owned_paths")
        if not isinstance(owned, list) or not owned or not all(isinstance(p, str) and p.strip() for p in owned):
            fail("AT-007", "refactor-review-and-skill-audit", f"empty_owned_paths:{pid}", f"Work package `{pid}` must declare non-empty string `owned_paths`.")
        verify_cmd = pkg.get("verify_cmd")
        if not isinstance(verify_cmd, str) or not verify_cmd.strip():
            fail("AT-007", "refactor-review-and-skill-audit", f"missing_verify_cmd:{pid}", f"Work package `{pid}` must declare a non-empty string `verify_cmd`.")
        raw_deps = pkg.get("depends_on") or []
        if not isinstance(raw_deps, list) or not all(isinstance(d, str) and d.strip() for d in raw_deps):
            fail("AT-007", "refactor-review-and-skill-audit", f"invalid_depends_on:{pid}", f"Work package `{pid}` `depends_on` must be a list of package IDs.")
            dep_graph[pid] = set()
        else:
            deps = {d.strip() for d in raw_deps}
            unknown = sorted(deps - seen_ids)
            if unknown:
                fail("AT-007", "refactor-review-and-skill-audit", f"unknown_dependency:{pid}", f"Work package `{pid}` depends on unknown package(s): {', '.join(unknown)}.")
            dep_graph[pid] = deps & seen_ids

    visiting: set[str] = set()
    visited: set[str] = set()
    ancestors: dict[str, set[str]] = {pid: set() for pid in dep_graph}
    has_cycle = False

    def dfs(node: str) -> set[str]:
        nonlocal has_cycle
        if node in visited:
            return ancestors[node]
        if node in visiting:
            has_cycle = True
            return set()
        visiting.add(node)
        reach: set[str] = set()
        for dep in dep_graph.get(node, ()):
            reach.add(dep)
            reach.update(dfs(dep))
        visiting.remove(node)
        visited.add(node)
        ancestors[node] = reach
        return reach

    for pid in dep_graph:
        dfs(pid)
    if has_cycle:
        fail("AT-007", "refactor-review-and-skill-audit", "dependency_cycle_detected", "`work_packages` contains a dependency cycle; refactor waves must form a strict DAG.")

    for i, pkg in enumerate(packages):
        pid = pkg["_pid"]
        owned = pkg.get("owned_paths") if isinstance(pkg.get("owned_paths"), list) else []
        for other in packages[i + 1 :]:
            oid = other["_pid"]
            if not has_cycle and (oid in ancestors.get(pid, set()) or pid in ancestors.get(oid, set())):
                continue
            other_owned = other.get("owned_paths") if isinstance(other.get("owned_paths"), list) else []
            for pa in owned:
                for pb in other_owned:
                    if isinstance(pa, str) and isinstance(pb, str) and _paths_overlap(pa, pb):
                        fail("AT-007", "refactor-review-and-skill-audit", f"parallel_path_overlap:{pid}:{oid}", f"Concurrent work packages `{pid}` and `{oid}` overlap on `{pa}` vs `{pb}` without DAG serialization.")

    if matrix.get("proposes_new_skill") is True and matrix.get("skill_audit_checked_existing") is not True:
        fail("AT-007", "refactor-review-and-skill-audit", "missing_skill_dedup_audit", "Creating a new skill requires `skill_audit_checked_existing = true` to prevent overlapping skill sprawl.")

    return {
        "ok": len(violations) == 0,
        "skill": "ios-architecture-testing",
        "violation_count": len(violations),
        "violations": violations,
    }
