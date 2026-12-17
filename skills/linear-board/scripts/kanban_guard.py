#!/usr/bin/env python3
"""Deterministic Valve-1 guardrails for Linear Kanban cards, workflow projects, stale ideas, and 4-view setup."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cli_output import bounded_json  # noqa: E402

SCHEMA_VERSION = "linear-kanban-guard/v1"
DRAWER_REF = "skills/linear-board/references/kanban-layout-and-guards.md"
DEFAULT_BRIDGE_HOST = "http://127.0.0.1:18789"
DEFAULT_STALE_DAYS = 30

_HTML_DETAILS_RE = re.compile(r"<\s*/?\s*(?:details|summary)\b", re.IGNORECASE)
_RAW_CINDY_URI_RE = re.compile(r"cindy://session/([A-Za-z0-9-]+(?:\?[^\s)`\"'>]+)?)")
_FLIGHTBOOK_FORBID_RE = re.compile(r"gim-home/flights", re.IGNORECASE)
_ANCHOR_RE = re.compile(r"<!--\s*(?:topic-node|card-key)\s*:[^\s>]+?\s*-->")
_MERMAID_BLOCK_RE = re.compile(r"```mermaid\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_CHECKLIST_ITEM_RE = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+\S+", re.MULTILINE)
_JARGON_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("internal-script-name", re.compile(r"\b[a-z][a-z0-9_]*\.py\b", re.IGNORECASE)),
    ("internal-eval-json", re.compile(r"\bjev_eval_cases\b|\bdetectors\.py\b", re.IGNORECASE)),
    ("internal-matrix-shorthand", re.compile(r"\b\d+\s*Profiles\s*[x×]\s*\d+\s*Surfaces\b", re.IGNORECASE)),
    ("internal-lane-code", re.compile(r"\bLane\s+[A-C]\b")),
    ("internal-j-node-code", re.compile(r"\bJ[1-8]\b(?:\s*[–\-/·]\s*J[1-8]\b|\s+By-Design|\s+6桶|\s+视觉)")),
)
_DOWNGRADE_TARGETS = {"in progress", "todo", "backlog", "idea"}


def cindy_uri_to_bridge_url(uri: str, host: str = DEFAULT_BRIDGE_HOST) -> str:
    """Convert cindy://session/<id>[?device=...] into a Linear-clickable local HTTP redirect URL."""
    match = _RAW_CINDY_URI_RE.search(uri.strip())
    if not match:
        return uri
    base = host.rstrip("/")
    return f"{base}/cindy/{match.group(1)}"


def rewrite_cindy_uris_to_markdown(text: str, host: str = DEFAULT_BRIDGE_HOST, label: str = "打开 Cindy 会话") -> str:
    """Replace backticked or raw cindy://session/... strings with clickable Markdown links."""
    def _repl(match: re.Match[str]) -> str:
        url = f"{host.rstrip('/')}/cindy/{match.group(1)}"
        return f"[{label}]({url})"

    cleaned = re.sub(r"`\s*cindy://session/([A-Za-z0-9-]+(?:\?[^\s`]+)?)\s*`", _repl, text)
    return _RAW_CINDY_URI_RE.sub(_repl, cleaned)


def validate_card(
    body: str,
    *,
    current_state: str = "",
    target_state: str = "",
    current_assignee: str = "",
    owner_approved: bool = False,
    require_anchor: bool = False,
) -> dict[str, Any]:
    """Validate a Linear card body and state transition against Kanban guardrails."""
    violations: list[dict[str, str]] = []

    if _HTML_DETAILS_RE.search(body):
        violations.append({
            "code": "no-html-details",
            "message": "Linear does not render <details>/<summary> HTML; use pure Chinese 3-layer Markdown separated by ---.",
        })

    if _RAW_CINDY_URI_RE.search(body):
        violations.append({
            "code": "no-raw-cindy-uri",
            "message": "Raw cindy://session/... is not clickable in Linear; use http://127.0.0.1:18789/cindy/<id> Markdown link or card attachment.",
        })

    if _FLIGHTBOOK_FORBID_RE.search(body):
        violations.append({
            "code": "link-isolation-flightbook",
            "message": "Cross-system link isolation violated: never link FlightBook (gim-home/flights) inside Linear.",
        })

    cur = current_state.strip().casefold()
    tgt = target_state.strip().casefold()
    if cur in {"in review", "needs me"} and current_assignee.strip() and tgt in _DOWNGRADE_TARGETS and not owner_approved:
        violations.append({
            "code": "needs-me-downgrade-lock",
            "message": "Card is awaiting Owner decision (In Review with Assignee); pass --owner-approved only after explicit Owner approval.",
        })

    if require_anchor and not _ANCHOR_RE.search(body):
        violations.append({
            "code": "missing-idempotent-anchor",
            "message": "Open Idea/Backlog submission requires an idempotent <!-- topic-node:... --> or <!-- card-key:... --> anchor.",
        })

    return {
        "ok": len(violations) == 0,
        "schema": SCHEMA_VERSION,
        "mode": "check-card",
        "violation_count": len(violations),
        "violations": violations,
        "reference": DRAWER_REF,
    }


def validate_project(
    overview_md: str,
    *,
    template_type: str = "workflow",
    milestones: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Validate Project Overview and Milestone descriptions."""
    violations: list[dict[str, str]] = []
    tpl = template_type.strip().casefold()

    if _HTML_DETAILS_RE.search(overview_md):
        violations.append({
            "code": "no-html-details",
            "message": "Overview must not contain raw <details>/<summary> HTML tags.",
        })
    if _RAW_CINDY_URI_RE.search(overview_md):
        violations.append({
            "code": "no-raw-cindy-uri",
            "message": "Overview must use clickable local Cindy bridge URLs instead of raw cindy:// strings.",
        })
    if _FLIGHTBOOK_FORBID_RE.search(overview_md):
        violations.append({
            "code": "link-isolation-flightbook",
            "message": "Overview must not link FlightBook (gim-home/flights).",
        })

    if tpl == "workflow":
        m = _MERMAID_BLOCK_RE.search(overview_md)
        if not m:
            violations.append({
                "code": "workflow-mermaid-required",
                "message": "Workflow template Overview requires a plain-language Mermaid flowchart block.",
            })
        else:
            diagram = m.group(1)
            has_human_highlight = ("classDef human" in diagram) and ("{{" in diagram or "👤" in diagram)
            if not has_human_highlight:
                violations.append({
                    "code": "human-gate-highlight-required",
                    "message": "Workflow Mermaid diagram must highlight human judgment nodes with hexagonal {{...}} / 👤 and classDef human.",
                })
            for jargon_code, pat in _JARGON_PATTERNS:
                hit = pat.search(diagram)
                if hit:
                    violations.append({
                        "code": f"diagram-jargon:{jargon_code}",
                        "message": f"Keep Mermaid diagram in plain language; remove internal jargon '{hit.group(0)}'.",
                    })

    for idx, ms in enumerate(milestones):
        name = str(ms.get("name") or f"milestone#{idx + 1}")
        desc = str(ms.get("description") or "")
        if not _CHECKLIST_ITEM_RE.search(desc):
            violations.append({
                "code": "milestone-checklist-required",
                "message": f"Milestone '{name}' description must include Markdown checklist items (- [ ] / - [x]).",
            })
        if "**" not in desc:
            violations.append({
                "code": "milestone-style-required",
                "message": f"Milestone '{name}' description should use bold headings (e.g., **目标** / **过关清单**) for scannability.",
            })

    return {
        "ok": len(violations) == 0,
        "schema": SCHEMA_VERSION,
        "mode": "check-project",
        "template_type": tpl,
        "violation_count": len(violations),
        "violations": violations,
        "reference": DRAWER_REF,
    }


def _parse_iso_dt(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def find_stale_ideas(
    issues: Sequence[Mapping[str, Any]],
    *,
    days: int = DEFAULT_STALE_DAYS,
    now_iso: str = "",
) -> dict[str, Any]:
    """Identify Idea/Backlog issues older than `days` without promotion for cold archival to local ledger."""
    now = _parse_iso_dt(now_iso) if now_iso else datetime.now(timezone.utc)
    if now is None:
        raise ValueError(f"Invalid --now timestamp: {now_iso}")
    cutoff = now - timedelta(days=max(1, int(days)))

    stale: list[dict[str, Any]] = []
    active_ideas = 0
    for item in issues:
        state_obj = item.get("state")
        state_name = str(state_obj.get("name") if isinstance(state_obj, Mapping) else state_obj or "").strip().casefold()
        state_type = str(state_obj.get("type") if isinstance(state_obj, Mapping) else "").strip().casefold()
        if state_name not in {"backlog", "idea"} and state_type != "backlog":
            continue
        active_ideas += 1
        ref_raw = str(item.get("idea_entered_at") or item.get("updatedAt") or item.get("createdAt") or "")
        ref_dt = _parse_iso_dt(ref_raw)
        if ref_dt is None:
            continue
        if ref_dt <= cutoff:
            age_days = int((now - ref_dt).total_seconds() // 86400)
            stale.append({
                "identifier": str(item.get("identifier") or item.get("id") or ""),
                "title": str(item.get("title") or ""),
                "age_days": age_days,
                "last_activity": ref_dt.isoformat(),
                "recommended_action": "archive_to_local_ledger",
            })

    stale.sort(key=lambda r: (-r["age_days"], r["identifier"]))
    return {
        "ok": True,
        "schema": SCHEMA_VERSION,
        "mode": "check-stale-ideas",
        "threshold_days": max(1, int(days)),
        "active_idea_count": active_ideas,
        "stale_count": len(stale),
        "stale_ideas": stale,
        "reference": DRAWER_REF,
    }


def build_four_views_plan(config: Mapping[str, Any]) -> dict[str, Any]:
    """Build idempotent GraphQL CustomView payloads for the 4 canonical top-level views."""
    team_id = str(config.get("team_id") or "").strip()
    owner_id = str(config.get("owner_id") or "").strip()
    in_review_state_id = str(config.get("in_review_state_id") or "").strip()
    workflow_ids = [str(x) for x in (config.get("workflow_project_ids") or []) if str(x).strip()]
    feature_ids = [str(x) for x in (config.get("feature_project_ids") or []) if str(x).strip()]
    missing = [k for k, v in (
        ("team_id", team_id),
        ("owner_id", owner_id),
        ("in_review_state_id", in_review_state_id),
    ) if not v]
    if missing:
        return {
            "ok": False,
            "schema": SCHEMA_VERSION,
            "mode": "setup-views",
            "error": f"Missing required config keys: {', '.join(missing)}",
            "reference": DRAWER_REF,
        }

    views = [
        {
            "name": "⚡ Needs Me",
            "description": "每日必看第 1 屏：跨全领域汇总待 Owner 拍板（In Review + Assignee = Owner），按 Priority 排序",
            "shared": True,
            "filterData": {
                "team": {"id": {"eq": team_id}},
                "state": {"id": {"eq": in_review_state_id}},
                "assignee": {"id": {"eq": owner_id}},
            },
        },
        {
            "name": "⚙️ 工作流",
            "description": "系统与工作流演进类项目视图",
            "shared": True,
            "filterData": {
                "team": {"id": {"eq": team_id}},
                "state": {"type": {"in": ["backlog", "unstarted", "started", "completed"]}},
                **({"project": {"id": {"in": workflow_ids}}} if workflow_ids else {}),
            },
        },
        {
            "name": "📦 项目 / Feature",
            "description": "业务特性与产品交付类项目视图",
            "shared": True,
            "filterData": {
                "team": {"id": {"eq": team_id}},
                "state": {"type": {"in": ["backlog", "unstarted", "started", "completed"]}},
                **({"project": {"id": {"in": feature_ids}}} if feature_ids else {}),
            },
        },
        {
            "name": "🗂️ 其他",
            "description": "未归属 Project 的单据、临时杂项与例行沉淀",
            "shared": True,
            "filterData": {
                "team": {"id": {"eq": team_id}},
                "state": {"type": {"in": ["backlog", "unstarted", "started"]}},
                "project": {"null": True},
            },
        },
    ]
    return {
        "ok": True,
        "schema": SCHEMA_VERSION,
        "mode": "setup-views",
        "view_count": len(views),
        "views": views,
        "reference": DRAWER_REF,
    }


def _apply_views_live(plan: Mapping[str, Any], *, creds_path: Path) -> dict[str, Any]:
    creds = json.loads(creds_path.read_text(encoding="utf-8"))
    headers = {
        str(creds.get("headerName") or "Authorization"): str(creds.get("headerValue") or creds.get("key") or ""),
        "Content-Type": "application/json",
    }
    api_url = os.environ.get("LINEAR_API_URL", "https://api.linear.app/graphql")

    def _gql(query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"query": query}
        if variables is not None:
            payload["variables"] = dict(variables)
        req = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("errors"):
            raise RuntimeError(str(data["errors"]))
        return data["data"]

    existing = _gql("query { customViews(first: 50) { nodes { id name slugId } } }")["customViews"]["nodes"]
    by_name = {v["name"]: v for v in existing}
    applied: list[dict[str, str]] = []
    for view in plan["views"]:
        name = view["name"]
        if name in by_name:
            vid = by_name[name]["id"]
            res = _gql(
                "mutation($id: String!, $input: CustomViewUpdateInput!) { customViewUpdate(id: $id, input: $input) { success customView { id name slugId } } }",
                {"id": vid, "input": {"description": view["description"], "filterData": view["filterData"], "shared": True}},
            )["customViewUpdate"]["customView"]
            applied.append({"action": "updated", "name": res["name"], "slugId": res["slugId"]})
        else:
            res = _gql(
                "mutation($input: CustomViewCreateInput!) { customViewCreate(input: $input) { success customView { id name slugId } } }",
                {"input": view},
            )["customViewCreate"]["customView"]
            applied.append({"action": "created", "name": res["name"], "slugId": res["slugId"]})
    return {
        "ok": True,
        "schema": SCHEMA_VERSION,
        "mode": "setup-views-apply",
        "applied": applied,
        "reference": DRAWER_REF,
    }


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    parser.add_argument("--summary", action="store_true", help="Emit bounded summary JSON.")
    parser.add_argument("--max-bytes", type=int, default=15_500, help="Output byte budget.")
    parser.add_argument("--full", action="store_true", help="Disable JSON truncation.")
    parser.add_argument("--limit", "--head", dest="limit", type=int, default=50, help="Row limit.")
    parser.add_argument("--dir", "--handoff-dir", "--handoff-root", dest="handoff_dir", default="", help="Compatible path flag.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kanban_guard.py",
        description="Deterministic Valve-1 guardrails for Linear Kanban cards, workflow overviews, milestones, stale ideas, and 4-view setup.",
    )
    _add_common_flags(parser)
    sub = parser.add_subparsers(dest="command")

    p_card = sub.add_parser("check-card", help="Validate card Markdown body and Needs Me downgrade lock.")
    _add_common_flags(p_card)
    p_card.add_argument("--file", default="-", help="Card Markdown path or '-' for stdin.")
    p_card.add_argument("--current-state", default="", help="Current Linear state name.")
    p_card.add_argument("--target-state", default="", help="Desired Linear state name.")
    p_card.add_argument("--current-assignee", default="", help="Current assignee display name/id.")
    p_card.add_argument("--owner-approved", action="store_true", help="Explicit Owner approval to leave In Review.")
    p_card.add_argument("--require-anchor", action="store_true", help="Require <!-- topic-node:... --> or <!-- card-key:... -->.")

    p_proj = sub.add_parser("check-project", help="Validate Workflow/Feature Project Overview and Milestone checklists.")
    _add_common_flags(p_proj)
    p_proj.add_argument("--overview-file", required=True, help="Overview Markdown path.")
    p_proj.add_argument("--milestones-json", default="", help="Optional JSON file listing [{name, description}].")
    p_proj.add_argument("--template", choices=("workflow", "feature"), default="workflow", help="Project template type.")

    p_stale = sub.add_parser("check-stale-ideas", help="Find Idea/Backlog items older than N days for cold archival.")
    _add_common_flags(p_stale)
    p_stale.add_argument("--input-json", required=True, help="JSON list (or {issues:[...]}) of Linear issues.")
    p_stale.add_argument("--days", type=int, default=DEFAULT_STALE_DAYS, help="Stale threshold in days (default: 30).")
    p_stale.add_argument("--now", default="", help="Override current UTC ISO timestamp (for deterministic tests).")

    p_views = sub.add_parser("setup-views", help="Generate (or apply) the 4 canonical Linear Custom Views.")
    _add_common_flags(p_views)
    p_views.add_argument("--config-json", required=True, help="JSON mapping with team_id, owner_id, in_review_state_id, project IDs.")
    p_views.add_argument("--apply", action="store_true", help="Apply live mutations via Linear GraphQL API (default: dry-run).")
    p_views.add_argument("--credentials-file", default="~/.config/linear/credentials.json", help="Linear credentials JSON path.")

    return parser


def _emit(result: dict[str, Any], args: argparse.Namespace) -> int:
    print(bounded_json(result, max_bytes=args.max_bytes, full=args.full, keep=("schema", "mode", "reference")))
    return 0 if result.get("ok") else 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 2:
            sys.stderr.write(f"Reference: {DRAWER_REF}\n")
        return int(exc.code) if isinstance(exc.code, int) else 2

    if not args.command:
        if args.summary:
            return _emit({"ok": True, "schema": SCHEMA_VERSION, "mode": "summary", "commands": ["check-card", "check-project", "check-stale-ideas", "setup-views"], "reference": DRAWER_REF}, args)
        parser.print_help()
        return 0

    if args.command == "check-card":
        body = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        res = validate_card(
            body,
            current_state=args.current_state,
            target_state=args.target_state,
            current_assignee=args.current_assignee,
            owner_approved=args.owner_approved,
            require_anchor=args.require_anchor,
        )
        return _emit(res, args)

    if args.command == "check-project":
        overview_md = Path(args.overview_file).read_text(encoding="utf-8")
        milestones: list[Mapping[str, Any]] = []
        if args.milestones_json:
            raw = json.loads(Path(args.milestones_json).read_text(encoding="utf-8"))
            milestones = raw.get("milestones", raw) if isinstance(raw, Mapping) else list(raw)
        res = validate_project(overview_md, template_type=args.template, milestones=milestones)
        return _emit(res, args)

    if args.command == "check-stale-ideas":
        raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        issues = raw.get("issues", raw) if isinstance(raw, Mapping) else list(raw)
        res = find_stale_ideas(issues, days=args.days, now_iso=args.now)
        if args.limit > 0:
            res["stale_ideas"] = res["stale_ideas"][: args.limit]
        return _emit(res, args)

    if args.command == "setup-views":
        cfg = json.loads(Path(args.config_json).read_text(encoding="utf-8"))
        plan = build_four_views_plan(cfg)
        if not plan.get("ok") or not args.apply:
            return _emit(plan, args)
        res = _apply_views_live(plan, creds_path=Path(args.credentials_file).expanduser())
        return _emit(res, args)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
