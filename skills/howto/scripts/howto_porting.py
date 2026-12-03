"""Native-first porting route and deterministic recipe gates; no platform implementation."""

from __future__ import annotations

import re
from typing import Any, Callable

REFERENCE = "skills/howto/references/native-first-agent-porting.md"
ARTIFACTS = ["visual_tokens", "state_machine", "screenshot_baseline"]
PLATFORMS = ["HarmonyOS", "Web", "macOS", "Android"]
GUIDANCE = (
    "Build native. Port with agents. — Native-to-X Hour-Level Porting: E7 -> E6 -> E4 -> E9. "
    "Perfect one Owner-approved native master first (iOS SwiftUI or interactive single-file HTML); "
    "freeze visual_tokens + state_machine + screenshot_baseline before porting the working repo in isolated "
    "Worktree Writers to HarmonyOS / Web / macOS / Android in hours. Preserve 1:1 domain/state/token parity, "
    "adapt native navigation chrome, and gate on min(platform_scores), never an average. "
    f"Reference: {REFERENCE}"
)
ROUTE = {
    "id": "native-first-agent-porting",
    "keywords": (
        "native port", "native-first", "native-to-x", "cross-platform", "cross platform",
        "port to harmonyos", "port to android", "port to web", "port to macos",
        "build native", "port with agents", "跨平台移植", "跨端移植", "原生移植",
    ),
    "nodes": ["E7", "E6", "E4", "E9"],
    "skills": ["howto", "my-designer", "team-lead", "apple-qa-explorer"],
    "guidance": GUIDANCE,
    "cli_commands": ["python3 skills/howto/scripts/howto_guard.py validate-recipe --file <recipe.md>"],
}
_PORTING_RE = re.compile(
    r"(?i)native[- ](?:port|first|to[- ]x)|cross[- ]platform|port\s+to\s+(?:harmonyos|android|web|macos)"
    r"|build\s+native|port\s+with\s+agents|跨(?:平台|端)移植|原生移植"
)
_MASTER_RE = re.compile(
    r"(?i)native[- ]master|single[- ]native|(?:ios\s+)?swiftui|interactive\s+(?:single[- ]file\s+)?html"
    r"|单端原生|单一原生|原生母版|交互式单文件\s*html"
)
_FREEZE_RE = re.compile(r"(?i)\bfreez(?:e|es|ing)\b|\bfrozen\b|冻结|封板")
_ARTIFACT_RES = {
    "visual_tokens": re.compile(r"(?i)visual[_ -]tokens?|视觉\s*(?:tokens?|令牌)"),
    "state_machine": re.compile(r"(?i)state[_ -]machine|状态机"),
    "screenshot_baseline": re.compile(r"(?i)screenshot[_ -](?:baseline|golden)|截图基线"),
}
_COMPROMISE_RE = re.compile(
    r"(?i)lowest[- ]common[- ]denominator|cross[- ]platform\s+(?:UI\s+)?wrapper"
    r"|(?:compromise|sacrifice)[^\n.;。；]{0,40}(?:120\s*hz|physics|haptics|typography|safe[- ]area)"
    r"|最大公约数|跨(?:端|平台)(?:UI)?(?:框架妥协|包裹层)|牺牲[^\n。；]{0,20}(?:触感|排版|物理|安全区)"
)
_CLAUSES_RE = re.compile(
    r"[\n;；。!?！？]+|\.(?=\s|$)|\b(?:but|however|then)\b|但是|然而|然后"
    r"|\band\s+(?=(?:add|build|create|start|use|adopt)\b)", re.I,
)
_SKIP_RE = re.compile(r"(?i)\b(?:skip|omit|ignore|defer|without|unfrozen)\b|跳过|省略|不冻结|未冻结|无需|暂缓")
_NO_FREEZE_RE = re.compile(r"(?i)\b(?:do\s+not|don't|never)\s+freez\w*|不冻结|无需冻结")
_WRONG_ORDER_RE = re.compile(
    r"(?i)\bport(?:ing)?\b[^\n;。；]{0,60}\bbefore\b[^\n;。；]{0,30}freez\w*"
    r"|freez\w*[^\n;。；]{0,60}\bafter\b[^\n;。；]{0,30}\bport(?:ing)?\b"
    r"|先移植[^\n。；]{0,50}(?:再|后)冻结"
)


def bundle_contract() -> dict[str, Any]:
    return {
        "reference_drawers": [REFERENCE],
        "porting_contract": {
            "flow": list(ROUTE["nodes"]),
            "frozen_artifacts": list(ARTIFACTS),
            "target_platforms": list(PLATFORMS),
            "quality_gate": "min(platform_scores)",
        },
    }


def enrich_lookup(result: dict[str, Any], routes: list[dict[str, Any]]) -> None:
    if any(route["id"] == ROUTE["id"] for route in routes):
        contract = bundle_contract()
        result["reference_drawers"] = list(dict.fromkeys([*result.get("reference_drawers", []), REFERENCE]))
        result["porting_contract"] = contract["porting_contract"]


def enrich_scaffold(tuple_dict: dict[str, str], lookup: dict[str, Any]) -> None:
    if "porting_contract" in lookup:
        tuple_dict["Internal"] = (
            "Native-to-X: perfect one Owner-approved native master first (iOS SwiftUI or interactive single-file HTML); "
            "freeze visual_tokens + state_machine + screenshot_baseline before porting the working repo; "
            "never start with a lowest-common-denominator cross-platform UI wrapper. "
            "E7 -> E6 -> E4 -> E9: isolated Worktree Writer ports 1:1 to HarmonyOS / Web / macOS / Android "
            "with platform-idiomatic navigation; verify state/visual parity and min(platform_scores). "
            f"See {REFERENCE}."
        )


def enrich_manifest(manifest: dict[str, Any], lookup: dict[str, Any]) -> dict[str, Any]:
    if "porting_contract" in lookup:
        manifest.update(bundle_contract())
        manifest["guidance"] = GUIDANCE
        manifest["reuse_manifest_markdown"] += f"\n- **Native-to-X**: {GUIDANCE}"
    return manifest


def check_porting_redlines(
    text: str, *, is_negated: Callable[..., bool],
) -> list[dict[str, str]]:
    if not _PORTING_RE.search(text):
        return []
    violations: list[dict[str, str]] = []
    positive: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        for raw in _CLAUSES_RE.split(line):
            clause = raw.strip()
            if not clause:
                continue
            for match in _COMPROMISE_RE.finditer(clause):
                if not is_negated(clause, match, lookback=100, allow_removal=True):
                    violations.append({
                        "code": "native_first_compromise_violation", "line": str(number),
                        "detail": "Perfect a single native master first; never trade craft for a lowest-common-denominator wrapper.",
                        "pointer": REFERENCE,
                    })
                    break
            # Preserve affirmative evidence before a bypass/prohibition, not its object.
            evidence_end = len(clause)
            bypass = False
            for skip in _SKIP_RE.finditer(clause):
                tail = clause[skip.end():]
                if _FREEZE_RE.search(tail) or any(p.search(tail) for p in _ARTIFACT_RES.values()):
                    evidence_end = min(evidence_end, skip.start())
                    bypass |= not is_negated(clause, skip, lookback=40)
            no_freeze = _NO_FREEZE_RE.search(clause)
            if no_freeze:
                evidence_end = min(evidence_end, no_freeze.start())
            positive.append(clause[:evidence_end])
            order = _WRONG_ORDER_RE.search(clause)
            if bypass or no_freeze or (order and not is_negated(clause, order, lookback=40)):
                violations.append({
                    "code": "native_porting_freeze_bypass", "line": str(number),
                    "detail": "Do not skip/defer freezing any of the three source artifacts before porting.",
                    "pointer": REFERENCE,
                })
    evidence = "\n".join(positive)
    master = _MASTER_RE.search(evidence)
    freeze = _FREEZE_RE.search(evidence)
    missing = [key for key, pattern in _ARTIFACT_RES.items() if not pattern.search(evidence)]
    if not master or not freeze or missing:
        violations.append({
            "code": "native_porting_bundle_missing",
            "detail": "Require a single native master and freeze visual_tokens + state_machine + screenshot_baseline before porting. "
                      f"Missing: {', '.join(missing or ([] if master and freeze else ['native_master/freeze']))}.",
            "pointer": REFERENCE,
        })
    return violations
