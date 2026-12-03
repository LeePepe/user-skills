"""Opt-in release QA, App Store Connect automation, and mainland App ICP gates."""
from __future__ import annotations

import re
from typing import Any

CARD_SLUG = "app-store-release-security-rejection-gates"
QA_STAGES = ("self_verify", "fresh_eyes", "fix_and_recheck")
ASC_KEYS = ("asc_automation_checklist", "asc_checklist", "computer_use_asc")
ASC_CHECKS = (
    "build_attached", "export_compliance_declared", "metadata_complete",
    "screenshots_attached", "privacy_manifest_verified",
)
APP_ICP_RE = re.compile(
    r"[京津冀晋蒙辽吉黑沪苏浙皖闽赣鲁豫鄂湘粤桂琼渝川贵黔云滇藏陕秦甘陇青宁新]"
    r"ICP备[0-9]{6,12}号-[1-9][0-9]*A", re.IGNORECASE,
)


def _text(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _passed(stage: Any) -> bool:
    return stage is True or (isinstance(stage, dict) and stage.get("passed") is True)


def _qa_errors(qa: Any, spec: dict[str, Any]) -> list[str]:
    if not isinstance(qa, dict):
        return ["pre_submission_qa must contain the three ordered stages"]
    errors = [f"{name} must pass" for name in QA_STAGES if not _passed(qa.get(name))]
    if "stage_order" in qa and qa["stage_order"] != list(QA_STAGES):
        errors.append("stage_order must be self_verify -> fresh_eyes -> fix_and_recheck")

    fresh = qa.get("fresh_eyes")
    fresh = fresh if isinstance(fresh, dict) else {}
    identities = [fresh, qa, spec]
    implementers = {_text(item.get("implementer")) for item in identities} - {""}
    reviewers = {_text(item.get(key)) for item in identities for key in ("reviewer", "agent")} - {""}
    if implementers & reviewers or fresh.get("independent") is False:
        errors.append("Fresh Eyes must not be the implementer or a self-review")
    if fresh and not reviewers and fresh.get("independent") is not True:
        errors.append("Fresh Eyes needs an independent reviewer/agent or independent:true attestation")

    fix = qa.get("fix_and_recheck")
    fix_obj = fix if isinstance(fix, dict) else {}
    evidence = [qa, fresh, fix_obj]
    counts = [item[key] for item in evidence for key in ("open_findings", "unresolved_findings") if key in item]
    if isinstance(fix, dict) and not counts:
        errors.append("fix_and_recheck must report open_findings:0 or unresolved_findings:0")
    if any(type(value) is not int or value != 0 for value in counts):
        errors.append("open_findings and unresolved_findings must be integer zero")
    found = [item["findings_found"] for item in evidence if "findings_found" in item]
    if any(type(value) is not int or value < 0 for value in found):
        errors.append("findings_found must be a non-negative integer")
    rechecks = [item["rechecked"] for item in (qa, fix_obj) if "rechecked" in item]
    candidate_checks = [item["rechecked_on_candidate_build"] for item in (qa, fix_obj)
                        if "rechecked_on_candidate_build" in item]
    if any(value is not True for value in [*rechecks, *candidate_checks]):
        errors.append("recheck must be completed on the exact candidate build")
    if any(type(value) is int and value > 0 for value in found) and not (
        fix is True or any(value is True for value in [*rechecks, *candidate_checks])
    ):
        errors.append("Fresh Eyes findings require a completed fix and candidate-build recheck")
    return errors


def _mainland_storefront(spec: dict[str, Any]) -> bool:
    if spec.get("china_mainland_storefront") is True:
        return True
    for key in ("storefronts", "regions"):
        regions = spec.get(key)
        if isinstance(regions, str):
            regions = [regions]
        if isinstance(regions, list) and any(_text(region) == "cn" for region in regions):
            return True
    return False


def _icp_errors(spec: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    number = spec.get("icp_filing_number")
    if not isinstance(number, str) or not APP_ICP_RE.fullmatch(number.strip()):
        errors.append("icp_filing_number must be a non-placeholder MIIT App ICP number, e.g. 沪ICP备2026012345号-1A")
    status = _text(spec.get("icp_filing_status"))
    if status not in {"approved", "verified"} and spec.get("icp_filing_verified") is not True:
        errors.append("App ICP filing must be approved/verified, not pending or missing")
    if (status and status not in {"approved", "verified"}) or (
        "icp_filing_verified" in spec and spec["icp_filing_verified"] is not True
    ):
        errors.append("ICP verification conflicts with filing status")
    combined = spec.get("icp_entity_domain_consistent") is True
    for key in ("icp_entity_matches", "icp_domain_matches"):
        if spec.get(key) is not True and (not combined or key in spec):
            errors.append(f"{key} must verify the filing entity/domain matches the submission")
    if "icp_entity_domain_consistent" in spec and not combined:
        errors.append("icp_entity_domain_consistent must be true when supplied")
    return errors


def verify_submission_gates(spec: dict[str, Any]) -> list[dict[str, str]]:
    """Return only new opt-in violations; the caller owns the App Store mode boundary."""
    violations: list[dict[str, str]] = []

    def fail(rule: str, code: str, errors: list[str]) -> None:
        if errors:
            violations.append({"rule_id": rule, "card_slug": CARD_SLUG, "code": code, "detail": "; ".join(errors)})

    if "pre_submission_qa" in spec or spec.get("require_three_step_qa") is True:
        fail("DP-012", "pre_submission_three_step_qa_incomplete", _qa_errors(spec.get("pre_submission_qa"), spec))
    for key in ASC_KEYS:
        if key not in spec:
            continue
        checklist = spec[key]
        missing = [check for check in ASC_CHECKS if not isinstance(checklist, dict) or checklist.get(check) is not True]
        fail("DP-013", "asc_automation_checklist_incomplete", [f"{key}.{check} must be true" for check in missing])
    if _mainland_storefront(spec):
        fail("DP-013", "icp_filing_incomplete", _icp_errors(spec))
    return violations
