"""Isolated CLI extension; legacy commands retain their existing facade."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from skill_runtime.cli_contract import SelfDisclosingArgumentParser, redact_payload, redact_text
from skill_retro_core.cli import _render_json_payload
from .effectiveness import effectiveness_audit
from .freshness import DEFAULT_PATHS as FRESHNESS_DEFAULT_PATHS, precheck_freshness
from .handoff_distill import DEFAULT_ARCHIVE_DIR, handoff_distill
from .outcome_ledger import (
    DEFAULT_OUTCOME_PATH,
    STATES as OUTCOME_STATES,
    advance_outcome,
    advance_deployment,
    append_outcome,
    attach_evidence,
    list_outcomes,
    precheck_exposure,
    record_exposure,
    rebuild_index,
)
from .instinct_pool import (
    VALID_STATUSES,
    list_instincts,
    prune_instincts,
    transition_instinct,
)
from .positive_harvester import (
    DEFAULT_AIDATA_CLEAN_DIR,
    DEFAULT_COPILOT_DIR,
    DEFAULT_HANDOFF_ROOT,
    DEFAULT_PI_SESSIONS_DIR,
    harvest_positive_discussions,
)
from .weekly_declutter import run_weekly_declutter
from .info_flow_retro import scan_info_flow
from .ring5_escape import classify_ring5_escape
from .ops_drill import list_drills, record_drill
from .tolerance_budget import evaluate_budget

COMMANDS = (
    "handoff-distill", "effectiveness-audit", "harvest-positive", "instincts", "weekly-declutter",
    "append", "advance", "list", "precheck-exposure", "precheck-freshness", "outcome-ledger",
    "info-flow-retro", "ring5-escape", "record-outcome", "record-exposure", "attach-evidence",
    "advance-deployment", "rebuild-outcome-index", "verify-findings-record-outcome", "ops-drill", "budget-eval",
)
_SUMMARY_MAX_BYTES = 8_000
_DEFAULT_MAX_BYTES = 8_000
_PLAYBOOK_REF = "skills/skill-retro/references/progressive-evolution-playbook.md"


class _RetroParser(SelfDisclosingArgumentParser):

    def error(self, message: str) -> None:
        sys.stderr.write(f"[skill-retro] CLI error: {message}\n")
        sys.stderr.write(
            "Fix: run `python3 skills/skill-retro/scripts/skill_retro.py <handoff-distill|effectiveness-audit|harvest-positive|instincts|weekly-declutter> --help`\n"
        )
        sys.stderr.write(f"Reference: {_PLAYBOOK_REF}\n")
        raise SystemExit(2)


def _add_common_output_flags(parser: _RetroParser) -> None:
    parser.add_argument("--summary", "--compact", action="store_true", default=False, help="Compact output with <=8KB UTF-8 budget.")
    parser.add_argument("--full", "--no-truncate", "--verbose", dest="full_output", action="store_true", default=False, help="Disable bounded output and print full payload.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON (also the default).")


def _dispatch_instincts(sub_args: list[str]) -> tuple[dict, bool, bool]:
    parser = _RetroParser(prog="skill_retro.py instincts")
    _add_common_output_flags(parser)
    sub = parser.add_subparsers(dest="instinct_action", parser_class=_RetroParser)

    p_list = sub.add_parser("list", help="List candidate instincts in the 30-day staging pool.")
    _add_common_output_flags(p_list)
    p_list.add_argument("--status", choices=sorted(VALID_STATUSES), default=None, help="Filter by status.")
    p_list.add_argument("--include-expired", action="store_true", default=False, help="Include expired records when --status is omitted.")
    p_list.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
    p_list.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")

    p_prune = sub.add_parser("prune", help="Auto-expire stale (>30d) staging/ready_for_review instincts.")
    _add_common_output_flags(p_prune)
    p_prune.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
    p_prune.add_argument("--dry-run", action="store_true", default=False)
    p_prune.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")

    p_approve = sub.add_parser("approve", help="Approve an instinct and optionally invoke skill_contract.py sink-rule.")
    _add_common_output_flags(p_approve)
    p_approve.add_argument("instinct_id", help="Instinct ID (e.g. inst-a1b2c3d4e5f6).")
    p_approve.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
    p_approve.add_argument("--no-sink", action="store_true", default=False, help="Mark approved without running sink-rule.")
    p_approve.add_argument("--sink", action="store_true", default=False, help="Explicitly invoke sink-rule (enabled by default unless --no-sink).")
    p_approve.add_argument("--dry-run", action="store_true", default=False)
    p_approve.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")

    p_reject = sub.add_parser("reject", help="Reject an instinct candidate.")
    _add_common_output_flags(p_reject)
    p_reject.add_argument("instinct_id", help="Instinct ID (e.g. inst-a1b2c3d4e5f6).")
    p_reject.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
    p_reject.add_argument("--dry-run", action="store_true", default=False)
    p_reject.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")

    ns = parser.parse_args(sub_args)
    if not ns.instinct_action:
        parser.error("missing instincts action (choose from: list, prune, approve, reject)")
    if ns.instinct_action == "list":
        payload = list_instincts(
            status=ns.status,
            include_expired=ns.include_expired,
            now=ns.now,
            pool_path=ns.pool_path,
        )
    elif ns.instinct_action == "prune":
        payload = prune_instincts(now=ns.now, pool_path=ns.pool_path, dry_run=ns.dry_run)
    elif ns.instinct_action == "approve":
        payload = transition_instinct(
            ns.instinct_id,
            action="approve",
            now=ns.now,
            pool_path=ns.pool_path,
            auto_sink=not ns.no_sink,
            dry_run=ns.dry_run,
        )
    else:
        payload = transition_instinct(
            ns.instinct_id,
            action="reject",
            now=ns.now,
            pool_path=ns.pool_path,
            auto_sink=False,
            dry_run=ns.dry_run,
        )
    return (payload, bool(ns.summary), bool(ns.full_output))


def _outcome_public_receipt(payload: object) -> object:
    if not isinstance(payload, dict):
        return payload
    if "outcomes" in payload and isinstance(payload["outcomes"], list):
        return {
            "schema": "outcome-ledger/v2", "as_of": payload.get("as_of"),
            "coverage": payload.get("coverage", {"status": "complete", "as_of": payload.get("as_of"), "reason": None}),
            "outcome_count": len(payload["outcomes"]),
            "outcomes": [_outcome_public_receipt(item) for item in payload["outcomes"]],
        }
    if "outcome_id" in payload:
        allowed = ("schema_version", "outcome_id", "created_at", "updated_at", "unit",
                   "evaluation_state", "evaluation_state_reason", "deployment_state",
                   "deployment_state_reason", "disposition", "control_flags", "scheduling_state",
                   "next_due_at", "coverage", "action", "reason", "dry_run", "exposure")
        result = {key: payload[key] for key in allowed if key in payload}
        if isinstance(result.get("exposure"), dict):
            exposure = result["exposure"]
            result["exposure"] = {key: exposure[key] for key in ("samples", "as_of") if key in exposure}
        if isinstance(result.get("coverage"), dict):
            coverage = result["coverage"]
            result["coverage"] = {key: coverage[key] for key in ("status", "as_of", "reason") if key in coverage}
        return result
    allowed = ("schema", "as_of", "action", "reason", "coverage", "outcome_count", "dry_run", "status")
    return {key: payload[key] for key in allowed if key in payload}


def dispatch(argv: list[str] | None = None) -> int | None:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"-h", "--help"}:
        print("skill_retro.py commands: probe | triage | diagnose | verify-findings | uptake-check | emit-briefs | emit-relay | record-m1-receipt | rollup | roi | handoff-distill | effectiveness-audit | harvest-positive | instincts | weekly-declutter | outcome-ledger | precheck-freshness | info-flow-retro | ring5-escape | record-outcome | record-exposure | attach-evidence | advance-deployment | rebuild-outcome-index | ops-drill | budget-eval\n")
        return 0
    if not args:
        return None
    if args[0] == "verify-findings":
        if "--record-outcome" not in args:
            return None
        args[0] = "verify-findings-record-outcome"
    if args[0] not in COMMANDS:
        return None
    try:
        exit_code = 0
        if args[0] == "instincts":
            payload, is_summary, is_full = _dispatch_instincts(args[1:])
        elif args[0] == "ops-drill":
            parser = _RetroParser(prog="skill_retro.py ops-drill")
            _add_common_output_flags(parser)
            sub = parser.add_subparsers(dest="drill_action", parser_class=_RetroParser)
            p_record = sub.add_parser("record", help="Record a local operational recovery drill.")
            _add_common_output_flags(p_record)
            from .ops_drill import _GAP_LABELS, _OBJECT_LABELS, _SCENARIOS
            p_record.add_argument("--object", dest="object_label", required=True, choices=sorted(_OBJECT_LABELS))
            p_record.add_argument("--scenario", required=True, choices=sorted(_SCENARIOS))
            p_record.add_argument("--duration-seconds", type=float, required=True)
            p_record.add_argument("--result", required=True, choices=("passed", "failed", "partial", "blocked"))
            p_record.add_argument("--gap", dest="gap_items", action="append", choices=sorted(_GAP_LABELS), default=[])
            p_record.add_argument("--drilled-at", default=None)
            p_record.add_argument("--pool-path", type=Path, default=None)
            p_list = sub.add_parser("list", help="Show allowlisted operational drill statistics.")
            _add_common_output_flags(p_list)
            p_list.add_argument("--pool-path", type=Path, default=None)
            ns = parser.parse_args(args[1:])
            if ns.drill_action == "record":
                payload = record_drill(object_label=ns.object_label, scenario=ns.scenario,
                                       duration_seconds=ns.duration_seconds, result=ns.result,
                                       gap_items=ns.gap_items, drilled_at=ns.drilled_at, pool_path=ns.pool_path)
            elif ns.drill_action == "list":
                payload = list_drills(pool_path=ns.pool_path)
            else:
                parser.error("ops-drill requires record or list")
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] == "budget-eval":
            parser = _RetroParser(prog="skill_retro.py budget-eval")
            _add_common_output_flags(parser)
            parser.add_argument("--input-json", required=True, help="JSON object, @file, or existing JSON file path.")
            parser.add_argument("--ledger-path", type=Path, default=None)
            parser.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")
            ns = parser.parse_args(args[1:])
            raw = ns.input_json
            if raw.startswith("@"):
                raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
            elif not raw.lstrip().startswith("{") and Path(raw).expanduser().is_file():
                raw = Path(raw).expanduser().read_text(encoding="utf-8")
            payload = evaluate_budget(json.loads(raw), now=ns.now, ledger_path=ns.ledger_path)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] == "verify-findings-record-outcome":
            parser = _RetroParser(prog="skill_retro.py verify-findings")
            group = parser.add_mutually_exclusive_group(required=True)
            group.add_argument("--findings-json", "--input", dest="findings_json")
            group.add_argument("--findings-file", type=Path, default=None)
            parser.add_argument("--cwd", "--worktree", "--repo", "--dir", "--root", "--target-dir", dest="cwd", type=Path, default=None)
            parser.add_argument("--timeout", dest="timeout_sec", type=float, default=10.0)
            parser.add_argument("--strict", action="store_true", default=False)
            parser.add_argument("--record-outcome", action="store_true", default=False)
            parser.add_argument("--ledger-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            parser.add_argument("--architecture-pool-path", type=Path, default=None)
            parser.add_argument("--project-id", default=None)
            parser.add_argument("--goal-id", default=None)
            parser.add_argument("--intervention-kind", choices=("hard_gate", "automation", "conditional_guidance", "adr", "preference_sample", "no_action"), default="hard_gate")
            parser.add_argument("--target-path", default=None)
            _add_common_output_flags(parser)
            ns = parser.parse_args(args[1:])
            from skill_retro_core.verify_findings import verify_blind_review_findings
            findings_input = ns.findings_json if ns.findings_json is not None else str(ns.findings_file)
            payload = verify_blind_review_findings(findings_input, cwd=ns.cwd, timeout_sec=ns.timeout_sec,
                                                   summary=ns.summary, record_outcome=True, ledger_path=ns.ledger_path,
                                                   architecture_pool_path=ns.architecture_pool_path, project_id=ns.project_id,
                                                   goal_id=ns.goal_id,
                                                   intervention_kind=ns.intervention_kind,
                                                   target_path=ns.target_path)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
            if ns.strict and (payload["confirmed_auto_fix"] or payload["owner_tradeoffs"]):
                exit_code = 1
            else:
                exit_code = 0
        elif args[0] == "info-flow-retro":
            parser = _RetroParser(prog="skill_retro.py info-flow-retro")
            _add_common_output_flags(parser)
            parser.add_argument("--email-dir", type=Path, default=None)
            parser.add_argument("--teams-dir", type=Path, default=None)
            parser.add_argument("--ledger-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            parser.add_argument("--reply-hours", type=float, default=24)
            parser.add_argument("--lookback-days", type=int, default=14, help="Limit missed-reply checks to this many days.")
            parser.add_argument("--duplicate-hours", type=float, default=24)
            parser.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")
            parser.add_argument("--dry-run", action="store_true", default=False)
            parser.add_argument("--report-path", type=Path, default=None, help="Optional private 0600 JSON report.")
            parser.add_argument("--goal-id", default=None)
            ns = parser.parse_args(args[1:])
            payload = scan_info_flow(email_dir=ns.email_dir, teams_dir=ns.teams_dir, ledger_path=ns.ledger_path,
                                     reply_hours=ns.reply_hours, lookback_days=ns.lookback_days,
                                     duplicate_hours=ns.duplicate_hours, now=ns.now,
                                     dry_run=ns.dry_run, report_path=ns.report_path, goal_id=ns.goal_id)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
            exit_code = 0 if payload.get("recorded_outcome_ids") or payload.get("new_anomalies", 0) else 2
        elif args[0] == "ring5-escape":
            parser = _RetroParser(prog="skill_retro.py ring5-escape")
            _add_common_output_flags(parser)
            parser.add_argument("--evidence-json", required=True, help="Evidence JSON object, @file, or existing JSON file path.")
            parser.add_argument("--ledger-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            parser.add_argument("--dry-run", action="store_true", default=False)
            parser.add_argument("--goal-id", default=None)
            ns = parser.parse_args(args[1:])
            raw = ns.evidence_json
            if raw.startswith("@"):
                raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
            elif not raw.lstrip().startswith("{") and Path(raw).expanduser().is_file():
                raw = Path(raw).expanduser().read_text(encoding="utf-8")
            payload = classify_ring5_escape(json.loads(raw), ledger_path=ns.ledger_path, dry_run=ns.dry_run, goal_id=ns.goal_id)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] in {"record-exposure", "attach-evidence", "advance-deployment", "rebuild-outcome-index"}:
            parser = _RetroParser(prog=f"skill_retro.py {args[0]}")
            _add_common_output_flags(parser)
            parser.add_argument("--ledger-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            if args[0] == "record-exposure":
                parser.add_argument("--outcome-id", required=True)
                parser.add_argument("--exposure-json", required=True)
                ns = parser.parse_args(args[1:])
                raw = ns.exposure_json
                if raw.startswith("@"):
                    raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
                payload = record_exposure(ns.outcome_id, json.loads(raw), path=ns.ledger_path)
            elif args[0] == "attach-evidence":
                parser.add_argument("--outcome-id", required=True)
                parser.add_argument("--evidence-json", required=True)
                ns = parser.parse_args(args[1:])
                raw = ns.evidence_json
                if raw.startswith("@"):
                    raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
                payload = attach_evidence(ns.outcome_id, json.loads(raw), path=ns.ledger_path)
            elif args[0] == "advance-deployment":
                parser.add_argument("--outcome-id", required=True)
                parser.add_argument("--state", required=True, choices=("unchanged", "change_requested", "deployed", "deploy_blocked", "rollback_requested", "rollback_blocked", "reverted"))
                parser.add_argument("--state-reason", required=True)
                parser.add_argument("--deployment-id", default=None)
                parser.add_argument("--intervention-id", default=None)
                parser.add_argument("--activated-at", default=None)
                parser.add_argument("--deactivated-at", default=None)
                parser.add_argument("--version", default=None)
                parser.add_argument("--consumer-readback-json", default=None)
                ns = parser.parse_args(args[1:])
                readbacks = json.loads(ns.consumer_readback_json) if ns.consumer_readback_json else None
                payload = advance_deployment(ns.outcome_id, ns.state, state_reason=ns.state_reason, path=ns.ledger_path,
                                             deployment_id=ns.deployment_id, intervention_id=ns.intervention_id,
                                             activated_at=ns.activated_at, deactivated_at=ns.deactivated_at,
                                             version=ns.version, consumer_readback=readbacks)
            else:
                ns = parser.parse_args(args[1:])
                payload = rebuild_index(ns.ledger_path)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] == "record-outcome":
            parser = _RetroParser(prog="skill_retro.py record-outcome")
            _add_common_output_flags(parser)
            parser.add_argument("--record-json", default=None, help="Outcome JSON object, @file, or existing JSON file path.")
            parser.add_argument("--ledger-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            parser.add_argument("--advance-id", default=None)
            parser.add_argument("--state", choices=OUTCOME_STATES, default=None)
            parser.add_argument("--state-reason", default=None)
            parser.add_argument("--samples", type=int, default=None)
            parser.add_argument("--exposure-as-of", default=None)
            parser.add_argument("--dry-run", action="store_true", default=False)
            ns = parser.parse_args(args[1:])
            if ns.advance_id:
                if not ns.state or not ns.state_reason:
                    raise ValueError("--advance-id requires --state and --state-reason")
                if ns.dry_run:
                    payload = {"dry_run": True, "outcome_id": ns.advance_id, "state": ns.state}
                else:
                    payload = advance_outcome(ns.advance_id, ns.state, state_reason=ns.state_reason,
                                              samples=ns.samples, exposure_as_of=ns.exposure_as_of, path=ns.ledger_path)
            else:
                if not ns.record_json:
                    raise ValueError("--record-json is required unless --advance-id is supplied")
                if ns.state or ns.samples is not None or ns.exposure_as_of:
                    raise ValueError("state/exposure options require --advance-id")
                raw = ns.record_json
                if raw.startswith("@"):
                    raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
                elif not raw.lstrip().startswith("{") and Path(raw).expanduser().is_file():
                    raw = Path(raw).expanduser().read_text(encoding="utf-8")
                record = json.loads(raw)
                payload = {"dry_run": True, "record": record} if ns.dry_run else append_outcome(record, ns.ledger_path)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] in {"append", "advance", "list", "precheck-exposure", "outcome-ledger"}:
            action_args = args[1:]
            if args[0] == "outcome-ledger":
                if not action_args or action_args[0] not in {"append", "advance", "list", "precheck-exposure"}:
                    raise ValueError("outcome-ledger requires append, advance, list, or precheck-exposure")
                command, action_args = action_args[0], action_args[1:]
            else:
                command = args[0]
            parser = _RetroParser(prog=f"skill_retro.py {command}")
            _add_common_output_flags(parser)
            parser.add_argument("--path", type=Path, default=DEFAULT_OUTCOME_PATH)
            if command == "append":
                parser.add_argument("--record-json", "--json-record", required=True, help="Outcome JSON object or path to a JSON file.")
            elif command == "advance":
                parser.add_argument("outcome_id")
                parser.add_argument("state", choices=OUTCOME_STATES)
                parser.add_argument("--state-reason", required=True)
                parser.add_argument("--owner", action="store_true", default=False)
                parser.add_argument("--samples", type=int, default=None)
                parser.add_argument("--min-samples", type=int, default=None)
                parser.add_argument("--exposure-as-of", default=None)
            elif command == "list":
                parser.add_argument("--state", choices=OUTCOME_STATES, default=None)
            ns = parser.parse_args(action_args)
            if command == "append":
                raw = ns.record_json
                if raw.startswith("@"):
                    raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
                elif not raw.lstrip().startswith("{") and Path(raw).expanduser().is_file():
                    raw = Path(raw).expanduser().read_text(encoding="utf-8")
                payload = append_outcome(json.loads(raw), ns.path)
            elif command == "advance":
                payload = advance_outcome(
                    ns.outcome_id, ns.state, state_reason=ns.state_reason, path=ns.path,
                    owner=ns.owner, samples=ns.samples, min_samples=ns.min_samples,
                    exposure_as_of=ns.exposure_as_of,
                )
            elif command == "list":
                now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                payload = {
                    "as_of": now,
                    "coverage": {"status": "complete", "as_of": now, "reason": None},
                    "outcomes": list_outcomes(ns.path, state=ns.state),
                }
            else:
                payload = precheck_exposure(ns.path)
            is_summary, is_full = bool(ns.summary), bool(ns.full_output)
        elif args[0] == "precheck-freshness":
            parser = _RetroParser(prog="skill_retro.py precheck-freshness")
            _add_common_output_flags(parser)
            for source, default_path in FRESHNESS_DEFAULT_PATHS.items():
                parser.add_argument(f"--{source.replace('_', '-')}", type=Path, default=default_path)
            parser.add_argument("--outcome-path", type=Path, default=DEFAULT_OUTCOME_PATH)
            ns = parser.parse_args(args[1:])
            paths = {source: getattr(ns, source) for source in FRESHNESS_DEFAULT_PATHS}
            payload, exit_code = precheck_freshness(paths, outcome_path=ns.outcome_path)
            _rendered = _render_json_payload(redact_payload(payload), summary=bool(ns.summary), force_full=bool(ns.full_output), max_bytes=_SUMMARY_MAX_BYTES if ns.summary else _DEFAULT_MAX_BYTES)
            print(_rendered)
            return exit_code
        else:
            parser = _RetroParser(prog=f"skill_retro.py {args[0]}")
            _add_common_output_flags(parser)
            if args[0] == "handoff-distill":
                parser.add_argument("--handoff-root", "--handoff-dir", "--dir", "--target-dir", "--cwd", "--repo", "--root", dest="handoff_root", type=Path, default=Path("~/Development/handoff"))
                parser.add_argument("--domain", default=None, help="Filter the next batch only; scan coverage stays 100%%.")
                parser.add_argument("--batch-size", type=int, default=20)
                parser.add_argument("--write-ledger", type=Path, default=None, help="Write full ledger; reload existing distilled statuses.")
                parser.add_argument("--archive-tier-c", action="store_true", default=False, help="Move idle (>24h, non-active) tier_c_ready_to_archive directories into --archive-dir.")
                parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR, help="Cold archive directory for --archive-tier-c.")
                parser.add_argument("--min-idle-hours", type=float, default=24.0, help="Minimum idle hours before archiving Tier C directories (default 24h).")
            elif args[0] == "harvest-positive":
                parser.add_argument("--handoff-root", "--handoff-dir", dest="handoff_root", type=Path, default=DEFAULT_HANDOFF_ROOT)
                parser.add_argument("--sessions-dir", "--pi-sessions-dir", dest="sessions_dir", type=Path, default=DEFAULT_PI_SESSIONS_DIR)
                parser.add_argument("--copilot-dir", type=Path, default=DEFAULT_COPILOT_DIR)
                parser.add_argument("--aidata-dir", type=Path, default=DEFAULT_AIDATA_CLEAN_DIR)
                parser.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
                parser.add_argument("--watermark-file", type=Path, default=None)
                parser.add_argument("--dry-run", action="store_true", default=False)
                parser.add_argument("--distill", action="store_true", default=False, help="Promote harvested explicit insights directly to ready_for_review.")
                parser.add_argument("--force", action="store_true", default=False, help="Ignore existing watermark mtime/size signatures.")
                parser.add_argument("--max-sessions", type=int, default=80)
                parser.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")
            elif args[0] == "weekly-declutter":
                parser.add_argument("--pool-path", "--instincts-pool", dest="pool_path", type=Path, default=None)
                parser.add_argument("--archive-path", "--deadwood-archive", dest="archive_path", type=Path, default=None)
                parser.add_argument("--watermark-json", "--watermark-file", "--input", "--file", dest="watermark_json", default=None)
                parser.add_argument("--skills-root", dest="skills_root", type=Path, default=None)
                parser.add_argument("--repo-root", "--repo", "--root", dest="repo_root", type=Path, default=None)
                parser.add_argument("--roi-path", "--skills-roi", dest="roi_path", type=Path, default=None)
                parser.add_argument("--usage-jsonl", dest="usage_jsonl", type=Path, default=None)
                parser.add_argument("--apply", action="store_true", default=True, help="Apply intra-skill refinements and deadwood archiving (default unless --dry-run).")
                parser.add_argument("--no-apply", dest="apply", action="store_false", help="Disable auto-applying intra-skill refinements.")
                parser.add_argument("--dry-run", action="store_true", default=False)
                parser.add_argument("--now", default=None, help="Optional ISO-8601 clock override.")
            else:
                parser.add_argument("--watermark-json", "--watermark-file", "--input", "--file", dest="watermark_json", default=None, help="Inline rule array/object or path to a JSON file.")
            ns = parser.parse_args(args[1:])
            is_summary = bool(ns.summary)
            is_full = bool(ns.full_output)
            if args[0] == "handoff-distill":
                payload = handoff_distill(
                    ns.handoff_root,
                    domain=ns.domain,
                    batch_size=ns.batch_size,
                    write_ledger=ns.write_ledger,
                    archive_tier_c=ns.archive_tier_c,
                    archive_dir=ns.archive_dir,
                    min_idle_hours=ns.min_idle_hours,
                )
            elif args[0] == "harvest-positive":
                payload = harvest_positive_discussions(
                    handoff_root=ns.handoff_root,
                    sessions_dir=ns.sessions_dir,
                    copilot_dir=ns.copilot_dir,
                    aidata_dir=ns.aidata_dir,
                    pool_path=ns.pool_path,
                    watermark_file=ns.watermark_file,
                    dry_run=ns.dry_run,
                    manual_distill=ns.distill,
                    force=ns.force,
                    max_sessions=ns.max_sessions,
                    now=ns.now,
                )
            elif args[0] == "weekly-declutter":
                payload = run_weekly_declutter(
                    pool_path=ns.pool_path,
                    archive_path=ns.archive_path,
                    watermark_json=ns.watermark_json,
                    skills_root=ns.skills_root,
                    repo_root=ns.repo_root,
                    roi_path=ns.roi_path,
                    usage_jsonl=ns.usage_jsonl,
                    apply=bool(ns.apply) and not bool(ns.dry_run),
                    dry_run=bool(ns.dry_run),
                    now=ns.now,
                )
            else:
                payload = effectiveness_audit(ns.watermark_json)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        message = str(exc)
        if isinstance(exc, OSError):
            message = "I/O operation failed; check the selected local source and permissions"
        sys.stderr.write(
            f"[skill-retro] {redact_text(message)}\n"
            "Fix: pass valid input; see subcommand --help.\n"
            f"Reference: {_PLAYBOOK_REF}\n"
        )
        return 2
    if args[0] in {"append", "advance", "list", "precheck-exposure", "outcome-ledger", "record-outcome",
                   "record-exposure", "attach-evidence", "advance-deployment", "rebuild-outcome-index"}:
        payload = _outcome_public_receipt(payload)
    max_bytes = _SUMMARY_MAX_BYTES if is_summary else _DEFAULT_MAX_BYTES
    print(_render_json_payload(redact_payload(payload), summary=is_summary, force_full=is_full, max_bytes=max_bytes))
    if args[0] in {"precheck-exposure", "outcome-ledger"} and isinstance(payload, dict) and payload.get("action") == "skip":
        return 2
    return exit_code
