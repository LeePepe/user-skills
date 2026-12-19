from __future__ import annotations

from ._imports import *

from skill_runtime.cli_contract import SelfDisclosingArgumentParser, redact_text

from skill_runtime.fs_guard import safe_read_text

from .constants_and_paths import _run_command
from .orca_bridge import summarize_orca_status
from .output_budget import COMPACT_JSON_MAX_BYTES, DEFAULT_JSON_MAX_BYTES, bounded_json_payload
from .surface_config import (
    init_surface_config,
    load_surface_config,
    resolve_pr_merge_policy,
    resolve_role_dispatch,
)

_M3_BOUNDARY_GUARD_PATH = Path(__file__).resolve().parent / "m3_boundary_guard.py"
_CINDY_ADVISOR_PATH = Path(__file__).resolve().parents[4] / "skills" / "cindy-runtime" / "scripts" / "cindy_runtime_advisor.py"


def _load_m3_boundary_guard() -> Any:
    spec = importlib.util.spec_from_file_location("personal_m2_m3_boundary_guard", _M3_BOUNDARY_GUARD_PATH)
    if spec is None or spec.loader is None:
        raise RouterError(f"M3 boundary guard unavailable: {_M3_BOUNDARY_GUARD_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_m3_boundary_check(
    events_jsonl: str | Path,
    sub_prompt: str = "",
    *,
    max_metadata_rounds: int | None = None,
    enforce_round_budget: bool = False,
    surface_config_file: str | Path | None = None,
    surface_config_dir: str | Path | None = None,
) -> dict[str, Any]:
    guard = _load_m3_boundary_guard()
    events, error = guard._load_events(events_jsonl)
    if error:
        raise RouterError(error)
    resolved_rounds = max_metadata_rounds
    if resolved_rounds is None:
        cfg = load_surface_config(surface_config_file, config_dir=surface_config_dir)
        resolved_rounds = int((cfg.get("policy") or {}).get("router_max_lookup_rounds", 2))
    return guard.check_boundary(
        events,
        sub_prompt,
        max_metadata_rounds=resolved_rounds,
        enforce_round_budget=enforce_round_budget,
    )


def _run_router_budget_check(
    *,
    events_jsonl: str | Path | None = None,
    message: str = "",
    max_lookup_rounds: int | None = None,
    surface_config_file: str | Path | None = None,
    surface_config_dir: str | Path | None = None,
) -> dict[str, Any]:
    guard = _load_m3_boundary_guard()
    events: list[dict[str, Any]] = []
    if events_jsonl:
        events, error = guard._load_events(events_jsonl)
        if error:
            raise RouterError(error)
    cfg = load_surface_config(surface_config_file, config_dir=surface_config_dir)
    return guard.check_router_budget(
        events=events,
        message=message,
        max_lookup_rounds=max_lookup_rounds,
        surface_config=cfg,
    )


def _audit_cindy_adapter(payload: dict[str, Any], *, phase: str = "") -> dict[str, Any]:
    if not _CINDY_ADVISOR_PATH.is_file():
        raise RouterError(f"Cindy runtime advisor not found: {_CINDY_ADVISOR_PATH}")
    adapter_payload = _cindy_adapter_audit_payload(payload, phase=phase) if "targets" in payload else payload
    result = subprocess.run(
        [sys.executable, str(_CINDY_ADVISOR_PATH), "audit-plan", "--input", "-", "--json"],
        input=json.dumps(adapter_payload, ensure_ascii=False), text=True, capture_output=True, check=False,
    )
    try:
        response = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise RouterError(f"Cindy runtime advisor returned invalid JSON: {exc}") from exc
    if result.returncode != 0 or not isinstance(response, dict) or response.get("ok") is not True:
        findings = response.get("findings") if isinstance(response, dict) else None
        raise RouterError(f"Cindy runtime advisor rejected adapter plan: {findings or response}")
    response["phase"] = phase
    response["adapter"] = "cindy_helper.send_to_session"
    return response


def _cindy_adapter_audit_payload(plan: dict[str, Any], *, phase: str) -> dict[str, Any]:
    """Project the actual Cindy target/adapter evidence without inventing safe fields."""
    targets = [item for item in (plan.get("targets") or []) if isinstance(item, dict)]
    projected = {
        k: v for k, v in plan.items()
        if k not in {"surface_primitives", "role_binding", "reuse_manifest", "cindy_runtime_advisor"}
    }
    projected["phase"] = phase
    projected["targets"] = targets
    projected["cindy_callback"] = plan.get("cindy_callback")
    return projected


def _write_json_file(path_value: str | Path, payload: dict[str, Any]) -> Path:
    target = Path(path_value).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target

def compute_board_fingerprint(state_or_path: dict[str, Any] | str | Path | None = None) -> str:
    """Compute a deterministic SHA-256 fingerprint of local supervision slot statuses and summaries."""
    if isinstance(state_or_path, dict):
        state = state_or_path
    else:
        state_path = _resolve_supervision_state_path(state_or_path, persist_by_default=True)
        state = {}
        if state_path and state_path.is_file():
            try:
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state = loaded
            except (OSError, ValueError):
                state = {}
    slots_payload: list[dict[str, Any]] = []
    for raw_slot in (state.get("slots") or []):
        if not isinstance(raw_slot, dict):
            continue
        summary = _text(raw_slot.get("m1_progress") or raw_slot.get("visible_summary") or raw_slot.get("sub_prompt"))
        slots_payload.append({
            "slot_id": _text(raw_slot.get("slot_id")),
            "run_label": _text(raw_slot.get("run_label")),
            "topic_id": _text(raw_slot.get("topic_id")),
            "target_repo": _text(raw_slot.get("target_repo")),
            "target": _text(raw_slot.get("target")),
            "pane_id": _text(raw_slot.get("pane_id")),
            "linear_issue": _text(raw_slot.get("linear_issue")),
            "status": _text(raw_slot.get("status")),
            "raw_status": _text(raw_slot.get("raw_status")),
            "retained": bool(raw_slot.get("retained")),
            "needs_owner_attention": bool(raw_slot.get("needs_owner_attention")),
            "blocked_reason": _text(raw_slot.get("blocked_reason")),
            "summary": summary,
            "active_summary_source": _text(raw_slot.get("active_summary_source")),
        })
    slots_payload.sort(key=lambda item: (item["slot_id"], item["pane_id"], item["target"]))
    backlog_payload = [
        {
            "topic_id": _text(b.get("topic_id") or b.get("id")),
            "issue": _text(b.get("issue")),
            "summary": _text(b.get("summary") or b.get("title")),
        }
        for b in (state.get("backlog") or [])
        if isinstance(b, dict)
    ]
    backlog_payload.sort(key=lambda item: (item["topic_id"], item["issue"], item["summary"]))
    canonical = {"slots": slots_payload, "backlog": backlog_payload}
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

def install_m2_board_hook(
    *,
    hooks_dir: str | Path | None = None,
    hook_script_source: str | Path | None = None,
) -> dict[str, Any]:
    """Idempotently install m2-board.json and m2-board-hook.sh into ~/.copilot/hooks without touching sibling hooks."""
    target_dir = Path(hooks_dir or os.environ.get("COPILOT_HOOKS_DIR") or (Path.home() / ".copilot" / "hooks")).expanduser()
    source_script = Path(hook_script_source or DEFAULT_HOOK_SCRIPT_PATH).expanduser()
    if not source_script.is_file():
        raise RouterError(f"hook script source not found: {source_script}")
    target_dir.mkdir(parents=True, exist_ok=True)

    installed_script = target_dir / "m2-board-hook.sh"
    installed_json = target_dir / "m2-board.json"
    source_text = source_script.read_text(encoding="utf-8")

    updated_script = False
    existing_script_text = None
    if installed_script.is_file():
        try:
            existing_script_text = installed_script.read_text(encoding="utf-8")
        except OSError:
            existing_script_text = None
    if existing_script_text != source_text or not os.access(installed_script, os.X_OK):
        tmp_script = installed_script.with_suffix(f".{os.getpid()}.tmp")
        tmp_script.write_text(source_text, encoding="utf-8")
        tmp_script.chmod(0o755)
        tmp_script.replace(installed_script)
        installed_script.chmod(0o755)
        updated_script = True

    hook_cmd = f"sh '{installed_script}'"
    hook_config = {
        "version": 1,
        "hooks": {
            "agentStop": [
                {
                    "type": "command",
                    "bash": hook_cmd,
                    "timeoutSec": 5,
                }
            ],
            "sessionEnd": [
                {
                    "type": "command",
                    "bash": hook_cmd,
                    "timeoutSec": 5,
                }
            ],
        },
    }
    desired_json_text = json.dumps(hook_config, ensure_ascii=False, indent=2) + "\n"
    updated_json = False
    existing_json_text = None
    if installed_json.is_file():
        try:
            existing_json_text = installed_json.read_text(encoding="utf-8")
        except OSError:
            existing_json_text = None
    if existing_json_text != desired_json_text:
        tmp_json = installed_json.with_suffix(f".{os.getpid()}.tmp")
        tmp_json.write_text(desired_json_text, encoding="utf-8")
        tmp_json.replace(installed_json)
        updated_json = True

    preserved = sorted(
        p.name for p in target_dir.iterdir()
        if p.name not in {"m2-board.json", "m2-board-hook.sh"}
    )
    return {
        "ok": True,
        "hooks_dir": str(target_dir),
        "hook_json_path": str(installed_json),
        "hook_script_path": str(installed_script),
        "updated_json": updated_json,
        "updated_script": updated_script,
        "preserved_files": preserved,
    }

STATUS_SUBCOMMAND_TOKENS = frozenset({
    "status",
    "--status",
    "汇总",
    "查状态",
    "汇总状态",
    "状态汇总",
    "查看状态",
    "看状态",
    "状态",
})

def is_status_subcommand_query(raw: str) -> bool:
    """Return whether raw input is a pure status/rollup subcommand query."""
    cleaned = strip_herdr_origin_comments(_text(raw))
    if not cleaned:
        return False
    cleaned = re.sub(
        r"^\s*/(?:skill:)?(?:personal-m2-assistant|m2)(?=$|\s)\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    normalized = cleaned.strip(" \t\r\n`\"'“”‘’。，,.;；!！?？:：()（）[]【】").casefold()
    return normalized in STATUS_SUBCOMMAND_TOKENS

def supervision_status(
    *, state_file: str | Path | None = None, plan_file: str | Path | None = None,
    apply_receipt_file: str | Path | None = None, handoff_root: str | Path | None = None,
    agent_records: list[dict[str, Any]] | None = None, herdr_bin: str | None = None,
    runner: CommandRunner = _run_command, discover: bool = True,
    sync_linear: bool = False, no_sync_linear: bool = False,
    hub_issue: str | None = None, local_hostname: str | None = None,
    cross_device_state: dict[str, Any] | None = None,
    linear_runner: CommandRunner | None = None,
    hub_issue_payload: dict[str, Any] | None = None,
    include_orca: bool = False,
    orca_bin: str | None = None,
    mock_orca: dict[str, Any] | None = None,
    surface_config_file: str | Path | None = None,
    surface_config_dir: str | Path | None = None,
) -> dict[str, Any]:
    state_path = _resolve_supervision_state_path(state_file, plan_file=plan_file, apply_receipt_file=apply_receipt_file, persist_by_default=True)
    binary = _text(herdr_bin or os.environ.get("HERDR_BIN") or shutil.which("herdr"), "herdr")
    records = agent_records if agent_records is not None else (_live_agent_records(binary, runner=runner) if discover else [])
    settled_in_status: list[str] = []

    def refresh(state: dict[str, Any]) -> dict[str, Any]:
        if discover or agent_records is not None:
            _discover_and_enrich_global_m2_slots(
                state,
                agent_records=records,
                runner=runner,
                herdr_bin=binary,
                handoff_root=handoff_root,
                allow_quiescent_settle=True,
                local_hostname=local_hostname,
                settled_slot_ids_out=settled_in_status,
            )
        state["slots"] = _compute_board_rollup(state, just_settled_slots=settled_in_status, local_hostname=local_hostname)["slots"]
        return state

    state = _with_locked_supervision_state(state_path, refresh)
    board = _compute_board_rollup(state, just_settled_slots=settled_in_status, local_hostname=local_hostname)
    cache_path = _resolve_cross_device_cache_path(state_file, plan_file=plan_file, apply_receipt_file=apply_receipt_file)
    sync_linear_enabled = not bool(no_sync_linear)
    should_sync, sync_reason = _should_trigger_linear_sync(
        sync_linear=bool(sync_linear) and sync_linear_enabled,
        no_sync_linear=no_sync_linear,
        auto_trigger=sync_linear_enabled,
        state_path=state_path,
        linear_runner=linear_runner,
        hub_issue_payload=hub_issue_payload,
    )
    linear_sync_result: dict[str, Any] | None = None
    if should_sync:
        linear_sync_result = sync_cross_device_hub(
            board,
            hub_issue=hub_issue,
            local_hostname=local_hostname,
            cache_path=cache_path,
            linear_runner=linear_runner,
            hub_issue_payload=hub_issue_payload,
        )
        if cross_device_state is None and isinstance(linear_sync_result.get("state"), dict):
            cross_device_state = linear_sync_result["state"]
    elif sync_linear or no_sync_linear:
        linear_sync_result = {"ok": False, "updated": False, "skipped_reason": sync_reason}
    _attach_cross_device_to_rollup(
        board,
        cross_device_state,
        local_hostname=local_hostname,
        cache_path=cache_path,
    )
    out: dict[str, Any] = {
        "ok": True,
        "command_style": "subcommand_only",
        "sync_linear_on_status": sync_linear_enabled,
        "supervision_state_path": str(state_path),
        **board,
        "board_rollup": board,
        "summary_markdown": board["unified_rollup_markdown"],
    }
    if linear_sync_result is not None:
        out["linear_sync"] = linear_sync_result
    if include_orca or mock_orca is not None:
        orca_status = summarize_orca_status(
            surface_config=load_surface_config(surface_config_file, config_dir=surface_config_dir),
            orca_bin=orca_bin,
            mock_orca=mock_orca,
            runner=runner,
        )
        out["orca_status"] = orca_status
    return out

class _SelfDisclosingRouterParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"m2-router: {message}\n"
            "  Fix: run `python3 skills/personal-m2-assistant/scripts/m2-router.py --help` and pass a supported mode/flag.\n"
            "  Reference: skills/personal-m2-assistant/SKILL.md\n"
        )
        raise SystemExit(2)

def _parser() -> argparse.ArgumentParser:
    parser = _SelfDisclosingRouterParser(description="Plan and owner-gated dispatch for a unified M2 ingress")
    parser.add_argument("subcommand", nargs="?", default=None, help="optional subcommand (status | space | library | inbox | 汇总 | 查状态 | 汇总状态)")
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument("--plan", action="store_true", help="build and print a dispatch preview")
    mode.add_argument("--rag-query", help="search historical handoff specs/ledgers/receipts via Hybrid RAG (<=12KB)")
    mode.add_argument("--apply", action="store_true", help="apply a previously saved plan")
    mode.add_argument("--watch", action="store_true", help="watch dispatched target M2 sessions until quiescent")
    mode.add_argument("--status", action="store_true", help="refresh the cross-round unified M2 rollup")
    mode.add_argument("--space", action="store_true", help="inspect or Jev-tidy cached M2 Spaces (/m2 space)")
    mode.add_argument("--library", action="store_true", help="inspect unified deliverables separated by Work/Personal SSOT (/m2 library)")
    mode.add_argument("--inbox", action="store_true", help="inspect or resolve pending Owner decisions (/m2 inbox)")
    mode.add_argument("--record-pow", help="record structured Proof-of-Work JSON into local cache & Library")
    mode.add_argument("--evaluate-reaction", help="evaluate a supervision event JSON via declarative Reactions")
    mode.add_argument("--sync-herdr-to-issue", "--post-apply-sync", dest="sync_herdr_to_issue", action="store_true", help="scan live Herdr spaces/agents in background and write back to Linear Issue TIA-463")
    mode.add_argument("--gc", action="store_true", help="preview or owner-approved safe global cleanup")
    mode.add_argument("--board-fingerprint", action="store_true", help="print SHA-256 fingerprint of local supervision state")
    mode.add_argument("--install-hook", action="store_true", help="idempotently install m2-board.json and m2-board-hook.sh into ~/.copilot/hooks")
    mode.add_argument("--check-m3-boundary", action="store_true", help="check the explicit-M3 orchestration boundary against an events JSONL trace")
    mode.add_argument("--check-router-budget", action="store_true", help="Bunny-style pre-flight & runtime router lookup round budget gate")
    mode.add_argument("--resolve-role", metavar="ROLE", help="resolve canonical runtime-profiles role + surface role_dispatch binding")
    mode.add_argument("--resolve-pr-merge", action="store_true", help="resolve PR merge delivery policy from operator-policy.json + policy.yaml")
    mode.add_argument("--init-surface-config", action="store_true", help="idempotently initialize/sync ~/.config/m2-router/ from surface-config-example")
    parser.add_argument("--surface", default="orca", help="target surface for --resolve-role (orca | cindy | herdr)")
    parser.add_argument("--repo", default="", help="target repository slug (owner/repo or repo name) for --resolve-pr-merge")
    parser.add_argument("--group", default="", help="optional domain group override (personal | work-business) for --resolve-pr-merge")
    parser.add_argument("--target-dir", default=None, help="target config directory for --init-surface-config (default: M2_ROUTER_CONFIG_DIR or ~/.config/m2-router)")
    parser.add_argument("--dry-run", action="store_true", help="preview --init-surface-config operations without writing to disk")
    parser.add_argument("--force", action="store_true", help="overwrite existing files during --init-surface-config")
    parser.add_argument("--events-jsonl", help="session events JSONL for --check-m3-boundary or --check-router-budget")
    parser.add_argument("--sub-prompt", default="", help="exact target sub_prompt for --check-m3-boundary")
    parser.add_argument("--max-metadata-rounds", type=int, default=None, help="M3 metadata round budget override (defaults to surface policy router_max_lookup_rounds)")
    parser.add_argument("--enforce-round-budget", action="store_true", help="fail --check-m3-boundary when M3 metadata round budget is exceeded")
    parser.add_argument("--surface-config-dir", help="optional split config directory containing policy.yaml and surfaces/*.yaml")
    parser.add_argument("--surface-config", help="optional single-file surfaces.yaml / surfaces.json shared policy config")
    parser.add_argument("--mock-orca-json", help="offline Orca CLI fixture (bots/chats/worktrees/send) for --transport orca or --status")
    parser.add_argument("--include-orca", action="store_true", help="include live Orca bot/chat/worktree status in --status rollup")
    parser.add_argument("--db-file", help="optional SQLite runtime cache path (default: ~/.agents/state/m2-ledger-cache.sqlite3)")
    parser.add_argument("--lane", choices=("all", "work", "personal"), default="all", help="filter by board SSOT lane (work -> work-board, personal -> linear-board)")
    parser.add_argument("--space-id", default="", help="optional Space ID filter for --space / --library / --tidy")
    parser.add_argument("--tidy", action="store_true", help="run Jev-guided optimistic-lock SpaceTidy for --space")
    parser.add_argument("--work-board-json", help="offline /work-board pull JSON fixture for work-lane cache sync")
    parser.add_argument("--sync-work-board", action="store_true", help="refresh work-lane local cache via local work_board_cli.py")
    parser.add_argument("--resolve-decision", default="", help="decision_id to mark resolved in --inbox")
    parser.add_argument("--resolution", default="", help="Owner resolution text for --resolve-decision")
    parser.add_argument("--deliver-cindy-report", action="store_true", help="deliver completion or alert report back to verified source Cindy session via cindy_helper")
    parser.add_argument("--source-cindy-session-id", default=os.environ.get("M2_SOURCE_CINDY_SESSION_ID", ""), help="verified originating Cindy Buddy session ID")
    parser.add_argument("--source-cindy-device-id", default=os.environ.get("M2_SOURCE_CINDY_DEVICE_ID", "local"), help="originating Cindy host device ID (default: local)")
    parser.add_argument("--source-cindy-workspace-kind", default=os.environ.get("M2_SOURCE_CINDY_WORKSPACE_KIND", "dialogue"), help="originating Cindy workspace kind (default: dialogue)")
    parser.add_argument("--auto-detect-cindy-source", action="store_true", help="auto-detect bound Cindy session ID via cindy_helper.get_current_session_id")
    parser.add_argument("--verify-cindy-source", action="store_true", help="verify source Cindy session via cindy_helper get_task_digest + list_history_devices")
    parser.add_argument("--cindy-report-message", default="", help="explicit report message for --deliver-cindy-report")
    parser.add_argument("--cindy-report-file", help="explicit report markdown file for --deliver-cindy-report")
    parser.add_argument("--no-cindy-callback", action="store_true", help="disable automatic Cindy callback at the end of --watch")
    parser.add_argument("--mock-cindy-mcp-json", help="offline Cindy MCP helper fixture")
    parser.add_argument("--use-jev", action="store_true", help="enable Jev/Falcon reranking for --rag-query or --plan handoff RAG")
    parser.add_argument("--rag-top-k", "--top-k", dest="rag_top_k", type=int, default=5, help="max historical handoff hits to return for --rag-query (default: 5)")
    parser.add_argument("--hooks-dir", help="target hooks directory for --install-hook (default: ~/.copilot/hooks)")
    parser.add_argument("--sync-linear", action="store_true", help="bidirectional per-device shard sync with Linear cross-device M2 hub (TIA-463)")
    parser.add_argument("--no-sync-linear", action="store_true", help="explicitly disable automatic Linear cross-device hub sync")
    parser.add_argument("--hub-issue", default=os.environ.get("M2_SYNC_HUB_ISSUE", DEFAULT_M2_SYNC_HUB_ISSUE), help="Linear cross-device M2 sync hub issue identifier (default: TIA-463)")
    parser.add_argument("--hub-issue-json", help="offline Linear hub issue JSON fixture for --plan / --sync-herdr-to-issue")
    parser.add_argument("--target-issue", default="", help="explicit Linear issue identifier to write watchdog result into")
    parser.add_argument("--live-herdr", "--refresh-herdr", dest="live_herdr", action="store_true", help="force live Herdr pane/agent/workspace scan during --plan instead of reading Issue cache")
    parser.add_argument("--spawn-post-apply-sync", action="store_true", help="spawn detached background --sync-herdr-to-issue process during --apply")
    parser.add_argument("--local-hostname", default=os.environ.get("M2_LOCAL_HOSTNAME", ""), help="override local device hostname shard key")
    parser.add_argument("--handoff-root", help="Goal ledger root (default: M2_HANDOFF_ROOT or ~/Development/handoff)")
    parser.add_argument("--dir", "--handoff-dir", dest="handoff_dir", help="alias of --handoff-root")
    parser.add_argument("--message")
    parser.add_argument("--message-file")
    parser.add_argument("--plan-file")
    parser.add_argument("--plan-out", "--output", dest="plan_out", help="write full --plan JSON to file")
    parser.add_argument("--apply-receipt-file", help="optional apply receipt JSON file for --watch")
    parser.add_argument("--state-file", help="optional supervision state JSON file for per-M2 cumulative rollup")
    parser.add_argument("--reset-state", action="store_true", help="reset supervision state ledger before --apply")
    parser.add_argument("--watch-target", "--target-id", dest="watch_target", default="", help="watch a single M2 target/slot and update cumulative rollup immediately on completion")
    parser.add_argument("--preview-md-file", help="optional explicit markdown export path for --plan preview")
    parser.add_argument("--no-open-preview", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--orca-bin", help=argparse.SUPPRESS)
    parser.add_argument("--interval", type=float, default=15.0, help="polling interval in seconds for --watch")
    parser.add_argument("--max-wait", type=float, default=2400.0, help="max wait in seconds for --watch")
    parser.add_argument("--max-polls", type=int, default=None, help="optional max poll iterations for --watch")
    parser.add_argument("--sessions-json", help="combined discovery fixture")
    parser.add_argument("--herdr-json", help="combined Herdr discovery fixture")
    parser.add_argument("--herdr-pane-json", "--pane-json", dest="herdr_pane_json", help="Herdr pane list fixture")
    parser.add_argument("--herdr-agent-json", "--agent-json", dest="herdr_agent_json", help="Herdr agent list fixture")
    parser.add_argument("--herdr-workspace-json", dest="herdr_workspace_json", help="Herdr workspace list fixture")
    parser.add_argument("--dsh-state-json")
    parser.add_argument("--dsh-state-url", default=os.environ.get("DSH_M2_STATE_URL", ""))
    parser.add_argument("--herdr-bin")
    parser.add_argument("--dsh-token", default=os.environ.get("DSH_M2_TOKEN", ""))
    parser.add_argument("--transport", choices=("auto", "herdr", "cindy", "orca", "dsh", "stdout"), default="auto")
    parser.add_argument("--magpie-url", default=os.environ.get("MAGPIE_BASE_URL", MAGPIE_BASE_URL))
    parser.add_argument("--magpie-model", default=os.environ.get("MAGPIE_MODEL", MAGPIE_DEFAULT_MODEL))
    parser.add_argument("--domain-map-file", default=str(DEFAULT_DOMAIN_MAP_PATH))
    parser.add_argument("--register-new-domains", action="store_true", help="register approved new domain candidates during --apply")
    parser.add_argument("--cleanup-duplicates", action="store_true", help="close safe duplicate idle Herdr panes during --apply")
    parser.add_argument("--replace-stale-m2", action="store_true", help="close safe idle stale panes and spawn a fresh M2 during --apply")
    parser.add_argument("--targets-json", help="target list/object supplied by an outer CLI model")
    parser.add_argument("--strict-prompts", action="store_true", help="fail --plan when target instructions lack actionable context")
    parser.add_argument("--mock-magpie-json", help="offline Magpie response fixture")
    parser.add_argument("--mock-jev-json", help="legacy Jev fixture alias")
    parser.add_argument("--approve", "--yes", action="store_true", help="explicitly approve dispatch")
    parser.add_argument("--caller-bot", default=os.environ.get("M2_CALLER_BOT", ""), help="caller bot kind (e.g. grok) for quota-protection routing")
    parser.add_argument("--no-supervision", action="store_true", help="disable background --watch watchdog tasks for quota-sensitive callers")
    parser.add_argument("--no-routine", action="store_true", help="disable periodic routine polling for quota-sensitive callers")
    parser.add_argument("--force-watch", action="store_true", help="force --watch polling even when Grok Bot quota protection is active")
    parser.add_argument("--summary", "--compact", dest="summary", action="store_true", help="compact --json output (default <=4KB)")
    parser.add_argument("--full", action="store_true", help="disable JSON stdout budget compaction")
    parser.add_argument("--max-bytes", type=int, default=None, help="override --json stdout budget (>=1)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument("--no-herdr", action="store_true")
    parser.add_argument("--no-dsh", action="store_true")
    return parser

def _message(args: argparse.Namespace) -> str:
    if args.message is not None:
        return args.message
    if args.message_file:
        value = safe_read_text(args.message_file)
        if value is None:
            raise OSError(f"unable to safely read message file: {args.message_file}")
        return value
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""

def _cindy_report_text(args: argparse.Namespace) -> str:
    if _text(getattr(args, "cindy_report_message", "")):
        return _text(args.cindy_report_message)
    if getattr(args, "cindy_report_file", None):
        value = safe_read_text(args.cindy_report_file)
        if value is None:
            raise OSError(f"unable to safely read cindy report file: {args.cindy_report_file}")
        return value
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.handoff_root is None and _text(getattr(args, "handoff_dir", "")):
        args.handoff_root = args.handoff_dir
    if args.max_bytes is not None and int(args.max_bytes) < 1:
        parser.error("--max-bytes must be >= 1")
    if args.summary and args.full:
        parser.error("--summary/--compact cannot be combined with --full")

    has_v2_mode = bool(args.space or args.library or args.inbox or args.record_pow or args.evaluate_reaction)
    if args.subcommand is not None:
        sub_norm = _text(args.subcommand).casefold()
        if sub_norm in {"space", "spaces"} and not has_v2_mode:
            args.space = True
            has_v2_mode = True
        elif sub_norm in {"library", "lib"} and not has_v2_mode:
            args.library = True
            has_v2_mode = True
        elif sub_norm == "inbox" and not has_v2_mode:
            args.inbox = True
            has_v2_mode = True
        elif is_status_subcommand_query(args.subcommand):
            if not (
                args.plan
                or args.rag_query is not None
                or args.apply
                or args.watch
                or args.deliver_cindy_report
                or args.sync_herdr_to_issue
                or args.gc
                or args.board_fingerprint
                or args.install_hook
                or args.check_m3_boundary
                or args.check_router_budget
                or args.resolve_role
                or args.resolve_pr_merge
                or args.init_surface_config
                or has_v2_mode
            ):
                args.status = True
        else:
            parser.error(f"unrecognized arguments: {args.subcommand}")
    if not (args.plan or args.rag_query is not None or args.apply or args.watch or args.deliver_cindy_report or args.status or args.sync_herdr_to_issue or args.gc or args.board_fingerprint or args.install_hook or args.check_m3_boundary or args.check_router_budget or args.resolve_role or args.resolve_pr_merge or args.init_surface_config or has_v2_mode):
        if args.sync_linear:
            args.status = True
        else:
            parser.error("one of the arguments --plan --rag-query --apply --watch --deliver-cindy-report --status --space --library --inbox --record-pow --evaluate-reaction --sync-herdr-to-issue --gc --sync-linear --board-fingerprint --install-hook --check-m3-boundary --check-router-budget --resolve-role --resolve-pr-merge --init-surface-config is required")
    try:
        if args.resolve_pr_merge:
            cfg = load_surface_config(args.surface_config, config_dir=args.surface_config_dir)
            dm = load_domain_map(args.domain_map_file) if args.domain_map_file else None
            pr_res = resolve_pr_merge_policy(args.repo or args.group, cfg, group=args.group, domain_map=dm)
            print(json.dumps(pr_res, ensure_ascii=False, sort_keys=True) if args.json else f"{pr_res['repo_scope']} -> {pr_res['merge_mode']} ({pr_res['gh_merge_command'] or 'owner_approval'})")
            return 0
        if args.init_surface_config:
            init_res = init_surface_config(args.target_dir, dry_run=bool(args.dry_run), force=bool(args.force))
            print(json.dumps(init_res, ensure_ascii=False, sort_keys=True) if args.json else f"target={init_res.get('target_dir')} created={len(init_res.get('created', []))} skipped={len(init_res.get('skipped_existing', []))}")
            return 0 if init_res.get("ok") else 1
        if args.resolve_role:
            resolved_role = resolve_role_dispatch(
                args.resolve_role,
                args.surface,
                config_path=args.surface_config,
                config_dir=args.surface_config_dir,
            )
            if args.json:
                print(json.dumps(resolved_role, ensure_ascii=False, sort_keys=True))
            else:
                if resolved_role.get("ok"):
                    eb = resolved_role.get("execution_binding") or {}
                    print(f"{resolved_role['role']} @ {resolved_role['requested_surface']} -> {resolved_role['effective_surface']} ({eb.get('primitive', '')})")
                else:
                    print(f"error: {resolved_role.get('error', 'unable to resolve role')}")
            return 0 if resolved_role.get("ok") else 1
        if args.check_m3_boundary:
            boundary = _run_m3_boundary_check(
                args.events_jsonl,
                args.sub_prompt,
                max_metadata_rounds=args.max_metadata_rounds,
                enforce_round_budget=args.enforce_round_budget,
                surface_config_file=args.surface_config,
                surface_config_dir=args.surface_config_dir,
            )
            if args.json:
                print(json.dumps(boundary, ensure_ascii=False, sort_keys=True))
            else:
                print(boundary["code"] if boundary.get("ok") else f"{boundary['code']}: {boundary['first_violation']['message']}")
            return 0 if boundary.get("ok") else 1
        if args.check_router_budget:
            budget_res = _run_router_budget_check(
                events_jsonl=args.events_jsonl,
                message=_text(args.message),
                max_lookup_rounds=args.max_metadata_rounds,
                surface_config_file=args.surface_config,
                surface_config_dir=args.surface_config_dir,
            )
            if args.json:
                print(json.dumps(budget_res, ensure_ascii=False, sort_keys=True))
            else:
                print(f"{budget_res['code']} ({budget_res['action']}): {budget_res['advice']}" if budget_res.get("advice") else budget_res["code"])
            return 0 if budget_res.get("ok") else 1
        if has_v2_mode:
            v2_domain_map = load_domain_map(args.domain_map_file) if args.domain_map_file else None
            handled, v2_output = dispatch_v2_command(args, domain_map=v2_domain_map)
            if handled:
                if args.json and isinstance(v2_output, dict):
                    v2_output = bounded_json_payload(
                        v2_output,
                        max_bytes=args.max_bytes,
                        compact_mode=bool(args.summary),
                        full=bool(args.full),
                    )
                print(json.dumps(v2_output, ensure_ascii=False, indent=None if args.json else 2, sort_keys=True) if isinstance(v2_output, dict) else v2_output)
                return 0
        hub_issue_payload = _json_value(args.hub_issue_json) if getattr(args, "hub_issue_json", None) else None
        mock_cindy_mcp = _json_value(args.mock_cindy_mcp_json) if getattr(args, "mock_cindy_mcp_json", None) else None
        mock_orca = _json_value(args.mock_orca_json) if getattr(args, "mock_orca_json", None) else None
        if args.rag_query is not None:
            rag_res = query_handoff_rag(
                args.rag_query,
                handoff_root=args.handoff_root,
                top_k=args.rag_top_k,
                use_jev=args.use_jev,
                mock_jev=_json_value(args.mock_jev_json) if args.mock_jev_json else None,
            )
            if args.json:
                print(json.dumps(
                    bounded_json_payload(
                        rag_res,
                        max_bytes=args.max_bytes,
                        compact_mode=bool(args.summary),
                        full=bool(args.full),
                    ),
                    ensure_ascii=False,
                    sort_keys=True,
                ))
            else:
                print(format_rag_query_text(rag_res))
            return 0
        if args.board_fingerprint:
            fp = compute_board_fingerprint(args.state_file)
            output: Any = {"ok": True, "fingerprint": fp} if args.json else fp
        elif args.install_hook:
            output = install_m2_board_hook(hooks_dir=args.hooks_dir)
        elif args.sync_herdr_to_issue:
            herdr_payload = _json_value(args.herdr_json) if args.herdr_json else (_json_value(args.sessions_json) if args.sessions_json else None)
            herdr_pane_payload = _json_value(args.herdr_pane_json) if args.herdr_pane_json else None
            herdr_agent_payload = _json_value(args.herdr_agent_json) if args.herdr_agent_json else None
            herdr_workspace_payload = _json_value(args.herdr_workspace_json) if args.herdr_workspace_json else None
            sync_res = sync_herdr_inventory_to_issue(
                state_file=args.state_file,
                plan_file=args.plan_file,
                apply_receipt_file=args.apply_receipt_file,
                handoff_root=args.handoff_root,
                herdr_payload=herdr_payload,
                herdr_pane_payload=herdr_pane_payload,
                herdr_agent_payload=herdr_agent_payload,
                herdr_workspace_payload=herdr_workspace_payload,
                herdr_bin=args.herdr_bin,
                hub_issue=args.hub_issue,
                local_hostname=args.local_hostname or None,
                hub_issue_payload=hub_issue_payload,
                no_sync_linear=args.no_sync_linear,
            )
            output = sync_res if args.json else sync_res["summary_markdown"]
        elif args.plan:
            plan_msg = _message(args)
            if is_status_subcommand_query(plan_msg) or (not _text(plan_msg) and is_status_subcommand_query(args.subcommand or "")):
                result = supervision_status(
                    state_file=args.state_file,
                    plan_file=args.plan_file,
                    apply_receipt_file=args.apply_receipt_file,
                    handoff_root=args.handoff_root,
                    herdr_bin=args.herdr_bin,
                    discover=not args.no_herdr,
                    agent_records=_records(_json_value(args.herdr_agent_json or args.herdr_json)) if (args.herdr_agent_json or args.herdr_json) else None,
                    sync_linear=args.sync_linear,
                    no_sync_linear=args.no_sync_linear,
                    hub_issue=args.hub_issue,
                    local_hostname=args.local_hostname or None,
                    hub_issue_payload=hub_issue_payload,
                )
                result["short_circuited_from_plan"] = True
                result["command_style"] = "subcommand_only"
                result["sync_linear_on_status"] = not args.no_sync_linear
                output = result if args.json else result["unified_rollup_markdown"]
            else:
                payload = _json_value(args.sessions_json) if args.sessions_json else None
                herdr_payload = _json_value(args.herdr_json) if args.herdr_json else payload
                herdr_pane_payload = _json_value(args.herdr_pane_json) if args.herdr_pane_json else None
                herdr_agent_payload = _json_value(args.herdr_agent_json) if args.herdr_agent_json else None
                herdr_workspace_payload = _json_value(args.herdr_workspace_json) if args.herdr_workspace_json else None
                dsh_payload = _json_value(args.dsh_state_json) if args.dsh_state_json else payload
                has_herdr_fixture = any(
                    val is not None
                    for val in (herdr_payload, herdr_pane_payload, herdr_agent_payload, herdr_workspace_payload)
                )
                use_issue_cache = not bool(args.live_herdr or has_herdr_fixture)
                sessions, warnings = discover_sessions(
                    herdr_payload=herdr_payload,
                    herdr_pane_payload=herdr_pane_payload,
                    herdr_agent_payload=herdr_agent_payload,
                    workspace_payload=herdr_workspace_payload,
                    dsh_payload=dsh_payload,
                    cindy_payload=payload,
                    herdr_bin=args.herdr_bin,
                    dsh_state_url=args.dsh_state_url,
                    dsh_token=args.dsh_token,
                    include_herdr=not args.no_herdr,
                    include_dsh=not args.no_dsh,
                    source_cindy_session_id=args.source_cindy_session_id,
                    mock_cindy_mcp=mock_cindy_mcp,
                    prefer_issue_cache=use_issue_cache,
                    state_file=args.state_file,
                    hub_issue=args.hub_issue,
                    local_hostname=args.local_hostname or None,
                    hub_issue_payload=hub_issue_payload,
                    domain_map_file=args.domain_map_file,
                    sync_linear=args.sync_linear,
                    no_sync_linear=args.no_sync_linear,
                )
                raw_gc_records = _merge_herdr_records(_records(herdr_pane_payload), _records(herdr_agent_payload))
                if not raw_gc_records and herdr_payload is not None:
                    raw_gc_records = _records(herdr_payload)
                plan = build_plan(
                    plan_msg,
                    sessions,
                    warnings,
                    domain_map_file=args.domain_map_file,
                    workspace_payload=herdr_workspace_payload,
                    mock_magpie=_json_value(args.mock_magpie_json) if args.mock_magpie_json else None,
                    targets_json=_json_value(args.targets_json) if args.targets_json else None,
                    magpie_url=args.magpie_url,
                    magpie_model=args.magpie_model,
                    mock_jev=_json_value(args.mock_jev_json) if args.mock_jev_json else None,
                    transport=args.transport,
                    preview_md_file=args.preview_md_file,
                    state_file=args.state_file,
                    sync_linear=args.sync_linear,
                    no_sync_linear=args.no_sync_linear,
                    hub_issue=args.hub_issue,
                    local_hostname=args.local_hostname or None,
                    hub_issue_payload=hub_issue_payload,
                    herdr_bin=args.herdr_bin,
                    caller_bot=args.caller_bot,
                    no_supervision=args.no_supervision,
                    no_routine=args.no_routine,
                    strict_prompts=args.strict_prompts,
                    agent_records=raw_gc_records if raw_gc_records else ([] if (args.no_herdr or use_issue_cache) else None),
                    prefer_issue_cache=use_issue_cache,
                    handoff_root=args.handoff_root,
                    scan_default_handoff=True,
                    use_jev_rag=args.use_jev,
                    source_cindy_session_id=args.source_cindy_session_id,
                    source_cindy_device_id=args.source_cindy_device_id,
                    source_cindy_workspace_kind=args.source_cindy_workspace_kind,
                    auto_detect_cindy_source=args.auto_detect_cindy_source,
                    verify_cindy_source=args.verify_cindy_source,
                    mock_cindy_mcp=mock_cindy_mcp,
                    surface_config_file=args.surface_config,
                    surface_config_dir=args.surface_config_dir,
                    orca_bin=args.orca_bin,
                    mock_orca=mock_orca,
                )
                if raw_gc_records:
                    plan["gc_candidates"] = discover_gc_candidates(raw_gc_records, handoff_root=args.handoff_root)
                if args.transport == "cindy" or any(_text(item.get("transport")) == "cindy" for item in plan.get("targets", []) if isinstance(item, dict)):
                    plan["cindy_runtime_advisor"] = _audit_cindy_adapter(plan, phase="plan")
                if args.dsh_state_url:
                    plan["discovery"]["dsh_state_url"] = args.dsh_state_url
                plan_out_path = _text(args.plan_out or args.plan_file)
                if plan_out_path:
                    saved_plan = _write_json_file(plan_out_path, plan)
                    plan["plan_file"] = str(saved_plan)
                output = plan if args.json else preview_text(plan)
        elif args.gc:
            agent_payload = _json_value(args.herdr_agent_json) if args.herdr_agent_json else (_json_value(args.herdr_json) if args.herdr_json else None)
            pane_payload = _json_value(args.herdr_pane_json) if args.herdr_pane_json else None
            workspace_payload = _json_value(args.herdr_workspace_json) if args.herdr_workspace_json else None
            if agent_payload is None and pane_payload is None:
                records = _live_agent_records(_text(args.herdr_bin or os.environ.get("HERDR_BIN") or shutil.which("herdr"), "herdr"))
            else:
                records = _merge_herdr_records(_records(pane_payload), _records(agent_payload))
            workspace_rows = _workspace_inventory(workspace_payload) or []
            labels = {_text(w.get("workspace_id")): _text(w.get("label") or w.get("workspace_label")) for w in workspace_rows if _text(w.get("workspace_id"))}
            for rec in records:
                ws = _text(rec.get("workspace_id") or rec.get("workspaceId"))
                if ws and labels.get(ws):
                    rec["workspace_label"] = labels[ws]
            output = run_gc(
                records,
                approve=args.approve,
                state_file=args.state_file,
                handoff_root=args.handoff_root,
                sync_linear=args.sync_linear,
                no_sync_linear=args.no_sync_linear,
                hub_issue=args.hub_issue,
                local_hostname=args.local_hostname or None,
            )
        elif args.status:
            result = supervision_status(
                state_file=args.state_file, plan_file=args.plan_file, apply_receipt_file=args.apply_receipt_file,
                handoff_root=args.handoff_root, herdr_bin=args.herdr_bin, discover=not args.no_herdr,
                agent_records=_records(_json_value(args.herdr_agent_json or args.herdr_json)) if (args.herdr_agent_json or args.herdr_json) else None,
                sync_linear=args.sync_linear, no_sync_linear=args.no_sync_linear,
                hub_issue=args.hub_issue, local_hostname=args.local_hostname or None,
                hub_issue_payload=hub_issue_payload,
                include_orca=bool(args.include_orca or args.transport == "orca"),
                orca_bin=args.orca_bin,
                mock_orca=mock_orca,
                surface_config_file=args.surface_config,
                surface_config_dir=args.surface_config_dir,
            )
            result["command_style"] = "subcommand_only"
            result["sync_linear_on_status"] = not args.no_sync_linear
            output = result if args.json else result["unified_rollup_markdown"]
        elif args.apply:
            if not args.plan_file:
                raise RouterError("--apply requires --plan-file")
            plan = _json_value(args.plan_file)
            if not isinstance(plan, dict):
                raise RouterError("plan file must contain a JSON object")
            if args.transport == "cindy" or any(_text(item.get("transport")) == "cindy" for item in plan.get("targets", []) if isinstance(item, dict)):
                plan["cindy_runtime_advisor"] = _audit_cindy_adapter(plan, phase="apply")
            output = apply_plan(
                plan,
                approve=args.approve,
                register_new_domains=args.register_new_domains,
                cleanup_duplicates=args.cleanup_duplicates,
                replace_stale_m2=args.replace_stale_m2,
                domain_map_file=args.domain_map_file,
                plan_file=args.plan_file,
                apply_receipt_file=args.apply_receipt_file,
                state_file=args.state_file,
                reset_state=args.reset_state,
                handoff_root=args.handoff_root,
                agent_records=_records(_json_value(args.herdr_agent_json)) if args.herdr_agent_json else ([] if args.no_herdr else None),
                transport=args.transport,
                sync_linear=args.sync_linear,
                no_sync_linear=args.no_sync_linear,
                hub_issue=args.hub_issue,
                local_hostname=args.local_hostname or None,
                hub_issue_payload=hub_issue_payload,
                caller_bot=args.caller_bot,
                no_supervision=args.no_supervision,
                no_routine=args.no_routine,
                spawn_background_sync=bool(getattr(args, "spawn_post_apply_sync", False)),
                source_cindy_session_id=args.source_cindy_session_id,
                source_cindy_device_id=args.source_cindy_device_id,
                source_cindy_workspace_kind=args.source_cindy_workspace_kind,
                auto_detect_cindy_source=args.auto_detect_cindy_source,
                verify_cindy_source=args.verify_cindy_source,
                mock_cindy_mcp=mock_cindy_mcp,
                surface_config_file=args.surface_config,
                surface_config_dir=args.surface_config_dir,
                orca_bin=args.orca_bin,
                mock_orca=mock_orca,
            )
        elif args.deliver_cindy_report and not args.watch:
            if not args.plan_file and not _text(args.source_cindy_session_id):
                raise RouterError("--deliver-cindy-report requires --plan-file or --source-cindy-session-id")
            plan = _json_value(args.plan_file) if args.plan_file else {"schema_version": SCHEMA_VERSION, "plan_id": "m2p-direct-callback", "targets": []}
            if not isinstance(plan, dict):
                raise RouterError("plan file must contain a JSON object")
            apply_receipt = _json_value(args.apply_receipt_file) if args.apply_receipt_file and Path(args.apply_receipt_file).expanduser().is_file() else None
            resolved_state = _resolve_supervision_state_path(args.state_file, plan_file=args.plan_file, apply_receipt_file=args.apply_receipt_file, apply_receipt=apply_receipt if isinstance(apply_receipt, dict) else None, persist_by_default=True)
            output = deliver_cindy_completion_report(
                plan,
                apply_receipt=apply_receipt if isinstance(apply_receipt, dict) else None,
                watch_target=args.watch_target,
                state_path=resolved_state,
                explicit_message=_cindy_report_text(args),
                source_cindy_session_id=args.source_cindy_session_id,
                source_cindy_device_id=args.source_cindy_device_id,
                source_cindy_workspace_kind=args.source_cindy_workspace_kind,
                mock_cindy_mcp=mock_cindy_mcp,
            )
        else:
            if not args.plan_file:
                raise RouterError("--watch requires --plan-file")
            plan = _json_value(args.plan_file)
            if not isinstance(plan, dict):
                raise RouterError("plan file must contain a JSON object")
            apply_receipt = _json_value(args.apply_receipt_file) if args.apply_receipt_file else None
            if apply_receipt is not None and not isinstance(apply_receipt, dict):
                raise RouterError("apply receipt file must contain a JSON object")
            watch_result = watch_dispatched_m2(
                plan,
                apply_receipt=apply_receipt,
                watch_target=args.watch_target,
                state_file=_resolve_supervision_state_path(args.state_file, plan_file=args.plan_file, apply_receipt_file=args.apply_receipt_file, apply_receipt=apply_receipt, persist_by_default=True),
                handoff_root=args.handoff_root,
                interval=args.interval,
                max_wait=args.max_wait,
                max_polls=args.max_polls,
                herdr_bin=args.herdr_bin,
                dsh_state_url=args.dsh_state_url,
                dsh_token=args.dsh_token,
                sync_linear=args.sync_linear,
                no_sync_linear=args.no_sync_linear,
                hub_issue=args.hub_issue,
                target_issue=args.target_issue or None,
                local_hostname=args.local_hostname or None,
                hub_issue_payload=hub_issue_payload,
                caller_bot=args.caller_bot,
                no_supervision=args.no_supervision,
                no_routine=args.no_routine,
                force_watch=args.force_watch,
                source_cindy_session_id=args.source_cindy_session_id,
                source_cindy_device_id=args.source_cindy_device_id,
                source_cindy_workspace_kind=args.source_cindy_workspace_kind,
                no_cindy_callback=args.no_cindy_callback,
                mock_cindy_mcp=mock_cindy_mcp,
                agent_records=_records(_json_value(args.herdr_agent_json or args.herdr_json)) if (args.herdr_agent_json or args.herdr_json) else ([] if args.no_herdr else None),
            )
            output = watch_result if args.json else watch_result["summary_markdown"]
        if args.json and isinstance(output, dict):
            output = bounded_json_payload(
                output,
                max_bytes=args.max_bytes,
                compact_mode=bool(args.summary),
                full=bool(args.full),
            )
        print(json.dumps(output, ensure_ascii=False, indent=None if args.json else 2, sort_keys=True) if isinstance(output, dict) else output)
        return 0
    except (OSError, ValueError, RouterError, json.JSONDecodeError) as error:
        ref_hint = (
            "skills/personal-m2-assistant/references/eval-cases.json · "
            "skills/m2-dispatcher/references/bots-and-agents.md · "
            "skills/m2-dispatcher/references/pr-dag-auto-heal.md · "
            "skills/m2-dispatcher/references/runtime-profiles.yaml"
        )
        safe_error = redact_text(str(error))
        if args.json:
            print(json.dumps({"ok": False, "error": safe_error, "reference": redact_text(ref_hint)}, ensure_ascii=False))
        else:
            print(f"m2-router: {safe_error}\n  Reference: {redact_text(ref_hint)}", file=sys.stderr)
        return 2
