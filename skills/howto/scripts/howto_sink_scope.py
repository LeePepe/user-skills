"""Recognize shared Apple mechanisms without confusing repeated business policy."""
import re

SINK_TIER_VALID_CRITERIA = {
    "true": "Yes: the input describes a concrete engineering bug, state machine edge, static antipattern, cross-repo drift, UI/runtime defect, or one-off typo that belongs to tier_0_none, tier_1_repo_test, tier_2_skill_rule, or tier_3_qa_or_shared.",
    "false": "No: the input is casual chat, empty, or completely unrelated to software engineering.",
}


def is_cross_app_mechanism(text: str) -> bool:
    scope = re.search(
        r"(?i)跨\s*(?:app|应用)|(?:多个|两个|两款|[2-9])\s*(?:个|款)?\s*apps?|"
        r"(?:>=?\s*)?[2-9]\s*apps?\b|\b(?:multiple|two|cross[- ]?)\s*apps?\b|"
        r"across\s+(?:two|multiple|[2-9])\s+apps?", text,
    )
    mechanism = re.search(
        r"(?i)WatchConnectivity|WCSession|connectivity|\.unreachable\b|\bframework\b|"
        r"Apple\s*(?:框架|机制)|连接(?:机制|状态)|纯机制", text,
    )
    return bool(scope and mechanism)
