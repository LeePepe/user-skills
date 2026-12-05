"""Positive discussion nominations; deterministic locks own the final decision."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from typing import Any, Mapping

SKILLS_ROOT = Path(__file__).resolve().parents[2]
TIERS = (
    "tier_0_none", "tier_1_repo_agents_or_test",
    "tier_2_existing_skill_drawer", "tier_3_new_skill_or_shared",
)
RADAR_SCHEMA = "capability-radar/v1"
TRUISMS = (
    "write clean code", "add unit tests", "handle errors properly",
    "keep functions small", "follow best practices", "编写干净代码", "添加单元测试",
)
STOPWORDS = frozenset("a an the and or to of for in on with is are be must should use always all when only do not".split())


def blind_obviousness_check(text: str) -> bool:
    """Reject only complete generic advice, not a concrete rule containing it."""
    pieces = re.split(r"\band\b|\bor\b|\n|[;；。]", text.casefold())
    normalized = []
    for piece in pieces:
        piece = re.sub(r"[^\w\s]", " ", piece)
        piece = re.sub(r"\b(?:please|just|always|you|should|must)\b", " ", piece)
        normalized.append(" ".join(piece.split()))
    return all(not piece or piece in TRUISMS for piece in normalized) and any(normalized)


def _tokens(text: str) -> set[str]:
    words = set(re.findall(r"[a-z][a-z0-9_-]*", text.casefold())) - STOPWORDS
    for segment in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(segment[i:i + 2] for i in range(max(1, len(segment) - 1)))
    return words


def canonical_overlap(text: str, skills_root: Path = SKILLS_ROOT) -> tuple[str, float, str]:
    query = _tokens(text)
    ranked = []
    for entry in sorted(skills_root.glob("*/SKILL.md")):
        if not (entry.parent / ".claude-plugin/plugin.json").is_file():
            continue
        try:
            corpus = entry.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        score = len(query & _tokens(corpus + " " + entry.parent.name)) / max(1, len(query))
        drawers = sorted((entry.parent / "references").glob("*.md"))
        drawer = max(drawers, key=lambda p: len(query & _tokens(p.stem)), default=None)
        target = f"skills/{entry.parent.name}/references/{drawer.name if drawer else 'distilled-rules.md'}"
        ranked.append((score, entry.parent.name, target))
    if not ranked:
        return "howto", 0.0, "skills/howto/references/positive-discussion-distillation.md"
    score, skill, target = max(ranked, key=lambda item: (item[0], item[1] == "howto"))
    return skill, round(score, 4), target


def _walk(value: Any):
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def read_radar(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path or os.environ.get("WORKFLOW_HUB_CAPABILITY_RADAR_PATH") or
                  "~/.local/state/workflow-hub/capability-radar.json").expanduser()
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"radar_status": "missing", "gap_confirmed": False}
    if not isinstance(doc, dict) or doc.get("schema_version") != RADAR_SCHEMA:
        return {"radar_status": "degraded_unavailable", "gap_confirmed": False}
    degraded = any(
        node.get("collection_status") in {"unknown", "unavailable"} or
        node.get("status") in {"unknown", "unavailable"} for node in _walk(doc)
    )
    return {"radar_status": "degraded_unavailable" if degraded else "ok", "snapshot": doc}


def _radar_confirms_gap(radar: Mapping[str, Any], candidate: Mapping[str, Any], rule: str) -> bool:
    # Unknown collections cannot supply affirmative evidence, including count:null.
    if radar.get("radar_status") != "ok":
        return False
    snapshot = radar["snapshot"]
    query = _tokens(str(candidate.get("domain_hint") or candidate.get("topic") or rule))
    matrix = snapshot.get("topic_join_matrix", [])
    bare = snapshot.get("bare_chat_gaps")
    hotspots = bare.get("hotspots", []) if isinstance(bare, Mapping) else []
    for surface in (matrix, hotspots):
        for node in _walk(surface):
            signal = (node.get("join_state") in {"gap", "workflow_only"} or
                      node.get("status") in {"gap", "workflow_only"} or
                      node.get("coverage_status") in {"gap", "workflow_only"} or
                      node.get("orthogonal_candidate_signal") is True)
            label = " ".join(str(node.get(key) or "") for key in (
                "topic", "topic_id", "domain_hint", "label", "name", "title", "mapped_topic_id", "bucket_id"))
            if signal and query & _tokens(label):
                return True
    return False


def _falcon_nomination(candidate: Mapping[str, Any]) -> dict[str, Any] | None:
    from howto_map_sink import _load_jev_client
    client = _load_jev_client()
    if client._unittest_active() and os.environ.get("GTT_JEV_LIVE") != "1":
        return None
    payload = {"model": "microsoft-decision-1", "temperature": 0, "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content":
                   "Nominate one tier for a distilled positive discussion rule. Return JSON with tier. "
                   "Discard session-only context; repo-local invariants go to tier 1; reusable "
                   "methodology defaults to tier 2; orthogonal capability gaps may nominate tier 3. "
                   "Allowed tiers: " + ", ".join(TIERS)},
                   {"role": "user", "content": json.dumps(candidate, ensure_ascii=False)}]}
    headers = {"Content-Type": "application/json"}
    token, source_key = client._resolve_auth_token(
        "http://127.0.0.1:19823", agent_role="howto")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if source_key:
        headers["X-Falcon-Source-Key"] = source_key
    request = urllib.request.Request("http://127.0.0.1:19823/v1/chat/completions",
                                     data=json.dumps(payload).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=1.5) as response:
            result = json.load(response)
        content = result["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            return parsed
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            return None
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    if hasattr(client, "jev_decide"):
        raw = client.jev_decide(
            state=dict(candidate),
            questions={
                "tier": {
                    "type": "choice",
                    "instructions": (
                        "Nominate one tier for a distilled positive discussion rule. "
                        "Discard session-only context; repo-local invariants go to tier 1; "
                        "reusable methodology defaults to tier 2; orthogonal capability gaps may nominate tier 3."
                    ),
                    "criteria": {
                        "tier_0_none": "One-off session context or generic truism",
                        "tier_1_repo_agents_or_test": "Single-repo local invariant, domain rule, or test",
                        "tier_2_existing_skill_drawer": "Reusable cross-repo methodology, heuristic, or gate in an existing skill",
                        "tier_3_new_skill_or_shared": "Orthogonal capability gap across repositories",
                    },
                },
            },
            agent_role="howto",
            goal_id="howto-positive-sink",
            falcon_only=True,
        )
        if isinstance(raw, Mapping):
            answers = raw.get("answers") if isinstance(raw.get("answers"), Mapping) else raw
            tier_ans = answers.get("tier")
            choice = tier_ans.get("choice") if isinstance(tier_ans, Mapping) else tier_ans
            if choice in TIERS:
                return {"tier": choice}
    return None


def triage_positive_sink(raw_input: str | Mapping[str, Any], *, mock_jev_json: Any = None,
                         radar_json: Path | str | None = None, offline: bool = False,
                         skills_root: Path = SKILLS_ROOT) -> dict[str, Any]:
    from contract_core.core_zero_pii import assert_zero_pii
    if isinstance(raw_input, Mapping):
        candidate = dict(raw_input)
    else:
        try:
            parsed = json.loads(raw_input)
        except (ValueError, TypeError):
            parsed = raw_input
        candidate = dict(parsed) if isinstance(parsed, Mapping) else {"rule_summary": str(parsed)}
    assert_zero_pii(json.dumps(candidate, ensure_ascii=False))
    rule = str(candidate.get("rule_summary") or candidate.get("rule") or candidate.get("insight") or
               candidate.get("text") or candidate.get("anomaly") or "").strip()
    if not rule:
        raise ValueError("distill requires a nonempty rule_summary or text")
    rule = " ".join(rule.split())
    recurrence = candidate.get("recurrence_count", 1)
    if isinstance(recurrence, bool) or not isinstance(recurrence, int) or recurrence < 1:
        raise ValueError("recurrence_count must be a positive integer")
    skill, overlap, drawer = canonical_overlap(rule, skills_root)
    radar = read_radar(radar_json)
    gap = _radar_confirms_gap(radar, candidate, rule)
    obvious = blind_obviousness_check(rule)
    tier = TIERS[2]
    if candidate.get("scope") in {"session", "one_off"} or obvious:
        tier = TIERS[0]
    elif candidate.get("scope") in {"repo", "repo_local", "single_repo"} or candidate.get("repo"):
        tier = TIERS[1]
    elif candidate.get("capability_gap") is True or candidate.get("tier") == TIERS[3] or gap:
        tier = TIERS[3]
    nomination = None
    source = "deterministic_fallback"
    if tier != TIERS[0]:
        if mock_jev_json is not None:
            if isinstance(mock_jev_json, str):
                try:
                    nomination = json.loads(mock_jev_json)
                except ValueError:
                    nomination = json.loads(Path(mock_jev_json).read_text(encoding="utf-8"))
            else:
                nomination = mock_jev_json
            source = "mock"
        elif not offline:
            nomination = _falcon_nomination(candidate)
            if nomination:
                source = "falcon"
        if isinstance(nomination, Mapping) and nomination.get("tier") in TIERS:
            tier = nomination["tier"]
        # A model cannot widen an explicitly session-only or repo-local boundary.
        if candidate.get("scope") in {"repo", "repo_local", "single_repo"} or candidate.get("repo"):
            tier = TIERS[1]
    downgraded = tier == TIERS[3] and not (overlap < 0.35 and (recurrence >= 2 or gap))
    reason = ""
    if downgraded:
        tier = TIERS[2]
        reason = "canonical_overlap_not_low" if overlap >= 0.35 else "no_recurrence_or_available_matching_radar_gap"
    if tier == TIERS[0]:
        target = "discard (session-only context or obvious truism)"
    elif tier == TIERS[1]:
        repo = str(candidate.get("repo") or "<repo>").rstrip("/")
        target = f"{repo}/AGENTS.md or repo test"
    elif tier == TIERS[3]:
        target = "skills/<new-skill>/SKILL.md or shared-* (Owner approval required)"
    else:
        target = drawer
    ident = str(candidate.get("instinct_id") or candidate.get("id") or
                hashlib.sha256(rule.encode()).hexdigest()[:16])
    refs = candidate.get("evidence_refs", [])
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        raise ValueError("evidence_refs must be a list of compact evidence identifiers")
    evidence = ", ".join(" ".join(ref.split()) for ref in refs[:3]) or "讨论摘要"
    target = " ".join(target.split())
    card = {"instinct_id": ident, "tier": tier,
            "line1_rule": f"规则/能力：{rule}",
            "line2_evidence": f"来源证据：{recurrence} 次复现 / {evidence}",
            "line3_target": f"建议落点：{target}"}
    return {"ok": True, "mode": "positive-discussion", **card, "distillation_card": card,
            "recommended_target": target, "canonical_skill": skill, "overlap_score": overlap,
            "radar_status": radar["radar_status"], "radar_gap_confirmed": gap,
            "obvious_truism": obvious, "jev_source": source,
            "downgraded_from_tier_3": downgraded, "downgrade_reason": reason,
            "proposal_card_markdown": "\n".join(card[key] for key in ("line1_rule", "line2_evidence", "line3_target"))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Positive discussion and legacy anomaly sink cards.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--distill", metavar="TEXT_OR_JSON")
    modes.add_argument("--sink-triage", metavar="ANOMALY")
    parser.add_argument("--positive-discussion", nargs="?", const="", metavar="TEXT_OR_JSON")
    parser.add_argument("--radar-json", type=Path)
    parser.add_argument("--mock-jev-json")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    raw = args.distill if args.distill is not None else args.positive_discussion
    if args.positive_discussion is not None and args.sink_triage is not None:
        raw = args.sink_triage
    if not raw and args.sink_triage is None:
        parser.error("provide --distill, --positive-discussion text, or --sink-triage")
    try:
        if raw:
            result = triage_positive_sink(raw, mock_jev_json=args.mock_jev_json,
                                          radar_json=args.radar_json, offline=args.offline)
        else:
            from howto_map_sink import triage_anomaly_sink
            result = triage_anomaly_sink(args.sink_triage, mock_jev_json=args.mock_jev_json)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result["proposal_card_markdown"])
    return 0


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(SKILLS_ROOT / "skill-contract/scripts"))
    raise SystemExit(main())
