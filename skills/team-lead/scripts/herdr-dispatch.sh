#!/usr/bin/env bash
set -euo pipefail
die_usage() {
  local msg="$1"
  printf 'Error: %s\n  Fix: run `skills/team-lead/scripts/herdr-dispatch.sh --help` for required flags and role mappings.\n  Reference: skills/team-lead/references/bots-and-agents.md | skills/team-lead/references/playbook-herdr-sop.md | skills/team-lead/references/playbook-retro-loop.md | skills/team-lead/references/runtime-profiles.yaml | skills/team-lead/references/workflow-refine-roadmap.md\n' "$msg" >&2
  exit 2
}
usage() {
  cat >&2 <<'EOF'
Usage:
  herdr-dispatch.sh --name <agent-name> --kind <kind> --cwd <worktree-or-dir> --prompt <text> \
    [--pane <source-pane-id>] [--direction right|down] [--new-workspace] [--no-reuse-existing] [--workspace-label <label>] \
    [--role <role>] [--exclude-vendor <vendor>] [--gateway-mode auto|magpie|direct] \
    [--wait] [--timeout <ms>] [--summary] [-- <agent-args>...]
EOF
}
NAME=""; KIND=""; CWD=""; PROMPT=""; HANDOFF_DIR="${HERDR_HANDOFF_DIR:-}"
CALLER_AGENT_ROLE="${HERDR_AGENT_ROLE:-}"
SRC_PANE="${HERDR_PANE_ID:-}"
DIRECTION="right"
NEW_WORKSPACE=0; NO_REUSE_EXISTING=0; WORKSPACE_LABEL=""; NEW_WORKSPACE_ID=""; TARGET_WORKSPACE_ID=""; TAB_LABEL=""; NEW_TAB_ID=""
WAIT_FLAG=0; SUMMARY_FLAG=0
TIMEOUT_MS=""; ROLE=""
EXCLUDE_VENDOR=""
GATEWAY_MODE="${HERDR_GATEWAY_MODE:-auto}"
AGENT_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --name|--agent-name|--agent)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      NAME="$2"
      shift 2
      ;;
    --name=*|--agent-name=*|--agent=*)
      NAME="${1#*=}"
      shift
      ;;
    --kind)
      [[ $# -ge 2 ]] || die_usage "--kind requires a value"
      KIND="$2"
      shift 2
      ;;
    --kind=*)
      KIND="${1#*=}"
      shift
      ;;
    --cwd|--dir|--worktree|--workdir)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      CWD="$2"
      shift 2
      ;;
    --cwd=*|--dir=*|--worktree=*|--workdir=*)
      CWD="${1#*=}"
      shift
      ;;
    --prompt|--prompt-text|--message)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      PROMPT="$2"
      shift 2
      ;;
    --prompt=*|--prompt-text=*|--message=*)
      PROMPT="${1#*=}"
      shift
      ;;
    --pane|--source-pane)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      SRC_PANE="$2"
      shift 2
      ;;
    --pane=*|--source-pane=*)
      SRC_PANE="${1#*=}"
      shift
      ;;
    --direction)
      [[ $# -ge 2 ]] || die_usage "--direction requires a value"
      DIRECTION="$2"
      shift 2
      ;;
    --direction=*)
      DIRECTION="${1#*=}"
      shift
      ;;
    --new-workspace|--no-reuse-existing)
      if [[ "$1" == "--no-reuse-existing" ]]; then NO_REUSE_EXISTING=1; fi; NEW_WORKSPACE=1
      shift
      ;;
    --workspace)
      [[ $# -ge 2 ]] || die_usage "--workspace requires a value"
      TARGET_WORKSPACE_ID="$2"
      shift 2
      ;;
    --workspace=*)
      TARGET_WORKSPACE_ID="${1#*=}"
      shift
      ;;
    --tab-label)
      [[ $# -ge 2 ]] || die_usage "--tab-label requires a value"
      TAB_LABEL="$2"
      shift 2
      ;;
    --tab-label=*)
      TAB_LABEL="${1#*=}"
      shift
      ;;
    --workspace-label|--label)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      WORKSPACE_LABEL="$2"
      shift 2
      ;;
    --workspace-label=*|--label=*)
      WORKSPACE_LABEL="${1#*=}"
      shift
      ;;
    --wait)
      WAIT_FLAG=1
      shift
      ;;
    --summary) SUMMARY_FLAG=1; shift ;;
    --timeout)
      [[ $# -ge 2 ]] || die_usage "--timeout requires a value"
      TIMEOUT_MS="$2"
      shift 2
      ;;
    --timeout=*)
      TIMEOUT_MS="${1#*=}"
      shift
      ;;
    --role)
      [[ $# -ge 2 ]] || die_usage "--role requires a value"
      ROLE="$2"
      shift 2
      ;;
    --role=*)
      ROLE="${1#*=}"
      shift
      ;;
    --exclude-vendor)
      [[ $# -ge 2 ]] || die_usage "--exclude-vendor requires a value"
      EXCLUDE_VENDOR="$2"
      shift 2
      ;;
    --exclude-vendor=*)
      EXCLUDE_VENDOR="${1#*=}"
      shift
      ;;
    --gateway-mode)
      [[ $# -ge 2 ]] || die_usage "--gateway-mode requires a value"
      GATEWAY_MODE="$2"
      shift 2
      ;;
    --gateway-mode=*)
      GATEWAY_MODE="${1#*=}"
      shift
      ;;
    --handoff-dir) [[ $# -ge 2 ]] || die_usage "--handoff-dir requires a value"; HANDOFF_DIR="$2"; shift 2 ;;
    --handoff-dir=*) HANDOFF_DIR="${1#*=}"; shift ;;
    --add-dir|--extra-add-dir|--extra-add-dirs)
      [[ $# -ge 2 ]] || die_usage "$1 requires a value"
      AGENT_ARGS+=(--add-dir "$2")
      shift 2
      ;;
    --add-dir=*|--extra-add-dir=*|--extra-add-dirs=*)
      AGENT_ARGS+=(--add-dir "${1#*=}")
      shift
      ;;
    --json)
      shift
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    --)
      shift
      AGENT_ARGS=("${AGENT_ARGS[@]+"${AGENT_ARGS[@]}"}" "$@")
      break
      ;;
    *)
      die_usage "unknown option '$1'"
      ;;
  esac
done
if [[ "$NEW_WORKSPACE" -eq 1 && -n "$TARGET_WORKSPACE_ID" ]]; then
  die_usage "--workspace cannot be combined with --new-workspace"
fi
if [[ "$GATEWAY_MODE" != "auto" && "$GATEWAY_MODE" != "magpie" && "$GATEWAY_MODE" != "direct" ]]; then
  die_usage "--gateway-mode must be 'auto', 'magpie', or 'direct' (got '$GATEWAY_MODE')"
fi
RAW_ROLE="$ROLE"
case "$ROLE" in
  reviewer|code-reviewer|rev) ROLE="code_reviewer" ;;
  fresh-eyes|design_reviewer|designer_cross_reviewer) ROLE="fresh_eyes" ;;
  tl|team-lead|steering|m1_tl|m1-tl|m2|m2-dispatcher|m2_dispatcher) ROLE="team_lead" ;;
  pr-monitor|prmon) ROLE="pr_monitor" ;;
  writer_escalated|writer-escalated|coding-escalated|coding_escalated)
    die_usage "unsupported --role '$RAW_ROLE'; use --role writer" ;;
esac
ORIGINAL_NAME="$NAME"
case "$ROLE" in
  team_lead|arbitration) [[ -n "$KIND" ]] || KIND="claude" ;;
  planner|fresh_eyes) [[ -n "$KIND" ]] || KIND="codex" ;;
  writer|explorer|pr_monitor|mechanical|code_reviewer|planner_reviewer|designer|research_primary) [[ -n "$KIND" ]] || KIND="copilot" ;;
  research_co) [[ -n "$KIND" ]] || KIND="codex" ;;
esac
ORIGIN_ROLE="writer"
if [[ "$RAW_ROLE" == "m2" || "$RAW_ROLE" == "m2-dispatcher" || "$RAW_ROLE" == "m2_dispatcher" || ( -z "$RAW_ROLE" && "$ORIGINAL_NAME" =~ ^m2- ) ]]; then ORIGIN_ROLE="m2"
elif [[ "$ROLE" == "team_lead" || "$ORIGINAL_NAME" =~ -goal-tl- ]]; then ORIGIN_ROLE="m1"
elif [[ "$ROLE" == "code_reviewer" || "$ROLE" == "planner_reviewer" || "$ROLE" == "fresh_eyes" || "$ORIGINAL_NAME" =~ -reviewer- ]]; then ORIGIN_ROLE="reviewer"
elif [[ "$ROLE" == "explorer" || "$ORIGINAL_NAME" =~ -explorer- ]]; then ORIGIN_ROLE="explorer"
elif [[ "$ROLE" == "pr_monitor" || "$ORIGINAL_NAME" =~ -pr-monitor- ]]; then ORIGIN_ROLE="pr_monitor"
elif [[ "$ROLE" == "designer" ]]; then ORIGIN_ROLE="designer"
fi
PARENT_PANE="${SRC_PANE:-${HERDR_PANE_ID:-}}"
ORIGIN_SENDER="${HERDR_ORIGIN_SENDER:-${HERDR_AGENT_NAME:-${PARENT_PANE:-${HERDR_AGENT_ROLE:-cli}}}}"
ORIGIN_GOAL="${HERDR_ORIGIN_GOAL:-${GOAL_NAME:-${WORKSPACE_LABEL:-${TAB_LABEL:-${ORIGINAL_NAME%-goal-tl-r*}}}}}"
ORIGIN_SENDER="$(printf '%s' "$ORIGIN_SENDER" | tr '[:space:]>' '-')"
ORIGIN_GOAL="$(printf '%s' "$ORIGIN_GOAL" | tr '[:space:]>' '-')"
export HERDR_SPAWN_ORIGIN="agent_dispatch" HERDR_AGENT_ROLE="$ORIGIN_ROLE" HERDR_PARENT_PANE="$PARENT_PANE"
USER_SKILLS_DIR="$HOME/Development/user-skills"; WORKTREES_ROOT="${HERDR_WORKTREES_ROOT:-$HOME/Development/worktrees}"; REQUESTED_CWD="$CWD"; INFERRED_GOAL_CONTEXT=0
if [[ "$ROLE" == "team_lead" && "$ORIGINAL_NAME" =~ ^([a-z0-9][a-z0-9_-]*)-goal-tl-r[0-9]+$ ]]; then
  GOAL_NAME="${BASH_REMATCH[1]}"
  HANDOFF_ROOT="${HERDR_HANDOFF_ROOT:-$HOME/Development/handoff}"
  GOAL_HANDOFF_DIR="$HANDOFF_ROOT/$GOAL_NAME"
  if [[ -f "$GOAL_HANDOFF_DIR/spec.md" ]]; then
    if [[ -z "$CWD" ]]; then
      if [[ -d "$WORKTREES_ROOT/$GOAL_NAME" ]]; then
        CWD="$WORKTREES_ROOT/$GOAL_NAME"
      elif [[ -d "$USER_SKILLS_DIR" ]] && { [[ "$GOAL_NAME" =~ ^(skill-retro|agent-retro|us|user-skills)- ]] || grep -qi 'user-skills' "$GOAL_HANDOFF_DIR/spec.md" "$GOAL_HANDOFF_DIR/ledger.md" 2>/dev/null; }; then CWD="$USER_SKILLS_DIR"
      else
        CWD="$GOAL_HANDOFF_DIR"
      fi
    fi
    if [[ -z "$PROMPT" ]]; then
      PROMPT="Read $GOAL_HANDOFF_DIR/spec.md and $GOAL_HANDOFF_DIR/ledger.md; execute Goal $GOAL_NAME in $WORKTREES_ROOT/$GOAL_NAME per team-lead contract and write R10 receipts under $GOAL_HANDOFF_DIR/receipts/."
    fi
    INFERRED_GOAL_CONTEXT=1
  fi
fi
# Engineering writes are TL-owned; fail closed before any Writer process starts.
if [[ "$ROLE" == "writer" ]]; then
  case "$CALLER_AGENT_ROLE" in ""|m1|team_lead|team-lead|tl|steering|m1_tl|m1-tl) ;; *) die_usage "writer dispatch must originate from team_lead, not $CALLER_AGENT_ROLE" ;; esac
  python3 "$(dirname "${BASH_SOURCE[0]}")/workflow_state.py" writer-guard "$HANDOFF_DIR" "${HERDR_HANDOFF_ROOT:-$HOME/Development/handoff}" "$ORIGIN_GOAL" "$NAME" "$PROMPT" "$CWD"
fi
if [[ "$INFERRED_GOAL_CONTEXT" -eq 1 ]]; then
  printf '[herdr-dispatch] Advisory: inferred --cwd/--prompt from %s/spec.md. See skills/team-lead/references/bots-and-agents.md\n' "$GOAL_HANDOFF_DIR" >&2
fi
if [[ -n "$CWD" && ! -d "$CWD" ]]; then REQUESTED_CWD="${REQUESTED_CWD:-$CWD}"; FALLBACK_CWD="$USER_SKILLS_DIR"; if [[ ! -d "$FALLBACK_CWD" ]]; then FALLBACK_CWD="$CWD"; while [[ ! -d "$FALLBACK_CWD" && "$FALLBACK_CWD" != "/" ]]; do FALLBACK_CWD="$(dirname "$FALLBACK_CWD")"; done; [[ "$FALLBACK_CWD" == "/" || "$FALLBACK_CWD" == "$HOME" || ! -d "$FALLBACK_CWD" ]] && FALLBACK_CWD="$HOME/Development"; fi; printf '[herdr-dispatch] Advisory: requested --cwd %s does not exist; using existing fallback %s. See skills/team-lead/references/bots-and-agents.md\n' "$CWD" "$FALLBACK_CWD" >&2; CWD="$FALLBACK_CWD"; fi; REQUESTED_CWD_PARENT="${REQUESTED_CWD:+$(dirname "$REQUESTED_CWD")}"
# Entry coordinators (normal CLI, Grok Bot local-exec-daemon, Cindy) launching a Goal Steering TL
# outside a Herdr pane automatically bootstrap a background Herdr workspace.
if [[ "$ROLE" == "team_lead" && -z "$TARGET_WORKSPACE_ID" && ( "${HERDR_ENV:-}" != "1" || -z "$SRC_PANE" ) ]]; then
  NEW_WORKSPACE=1
fi
if [[ "$NEW_WORKSPACE" -eq 0 && -z "$TARGET_WORKSPACE_ID" ]]; then
  if [[ "${HERDR_ENV:-}" != "1" ]]; then
    printf 'Error: HERDR_ENV=1 is required to run herdr-dispatch.sh (or pass --new-workspace / --role team_lead)\n  Fix: pass --new-workspace or --role team_lead when dispatching outside a Herdr pane.\n  Reference: skills/team-lead/references/bots-and-agents.md\n' >&2
    exit 1
  fi
  if [[ -z "$SRC_PANE" ]]; then
    printf 'Error: source pane ID is required (--pane, HERDR_PANE_ID, or --new-workspace)\n  Fix: pass --pane <pane-id> or --new-workspace.\n  Reference: skills/team-lead/references/bots-and-agents.md\n' >&2
    exit 1
  fi
fi
missing_flags=()
[[ -z "$NAME" ]] && missing_flags+=("--name")
[[ -z "$KIND" ]] && missing_flags+=("--kind (or a known --role)")
[[ -z "$CWD" ]] && missing_flags+=("--cwd")
[[ -z "$PROMPT" ]] && missing_flags+=("--prompt")
if [[ ${#missing_flags[@]} -gt 0 ]]; then
  die_usage "missing required flag(s): ${missing_flags[*]}"
fi
ORIGIN_GOAL="${HERDR_ORIGIN_GOAL:-${GOAL_NAME:-${WORKSPACE_LABEL:-${TAB_LABEL:-${ORIGINAL_NAME%-goal-tl-r*}}}}}"
ORIGIN_GOAL="$(printf '%s' "$ORIGIN_GOAL" | tr '[:space:]>' '-')"
if [[ "$PROMPT" != *"<!-- herdr-origin:v1 "* ]]; then
  PROMPT="${PROMPT}"$'\n\n'"<!-- herdr-origin:v1 kind=agent_dispatch role=${ORIGIN_ROLE} sender=${ORIGIN_SENDER} goal=${ORIGIN_GOAL} -->"
fi
if [[ "${#NAME}" -gt 32 && "$NAME" =~ ^[a-z][a-z0-9_-]*$ ]]; then
  NAME_HASH="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode("utf-8")).hexdigest()[:6])' "$ORIGINAL_NAME")"
  NAME_PREFIX="${ORIGINAL_NAME:0:25}"
  NAME="${NAME_PREFIX}-${NAME_HASH}"
  printf "[herdr-dispatch] Advisory: --name '%s' (%d chars > 32) auto-truncated to '%s'. See skills/team-lead/references/bots-and-agents.md\n" "$ORIGINAL_NAME" "${#ORIGINAL_NAME}" "$NAME" >&2
fi
# Reject invalid names before pane split so a failed start cannot leave an orphan pane.
if [[ ! "$NAME" =~ ^[a-z][a-z0-9_-]{0,31}$ ]]; then
  die_usage "--name '$NAME' must match ^[a-z][a-z0-9_-]{0,31}$ (<=32 chars) before splitting pane"
fi
if [[ "$DIRECTION" != "right" && "$DIRECTION" != "down" ]]; then
  die_usage "--direction must be 'right' or 'down' (got '$DIRECTION')"
fi
  # Normalize cursor-agent alias
  if [[ "$KIND" == "cursor-agent" ]]; then
    KIND="cursor"
  fi
if [[ ${#AGENT_ARGS[@]} -gt 0 ]]; then
  case "${AGENT_ARGS[0]}" in
    codex|copilot|claude|cursor|cursor-agent)
      AGENT_ARGS=("${AGENT_ARGS[@]:1}")
      ;;
  esac
fi
ROLE_ROUTE=0
LOGICAL_GROUP=""
REQUESTED_MODEL=""
MODEL_INDEX=-1
MODEL_PREFIX=""
GATEWAY_ONLINE=0
for ((i = 0; i < ${#AGENT_ARGS[@]}; i++)); do
  case "${AGENT_ARGS[$i]}" in
    -m|--model)
      if [[ $((i + 1)) -lt ${#AGENT_ARGS[@]} ]]; then
        REQUESTED_MODEL="${AGENT_ARGS[$((i + 1))]}"
        MODEL_INDEX=$((i + 1))
      fi
      ;;
    --model=*)
      REQUESTED_MODEL="${AGENT_ARGS[$i]#--model=}"
      MODEL_INDEX=$i
      MODEL_PREFIX="--model="
      ;;
  esac
done
case "$ROLE" in
  "") ;;
  team_lead|m2|m2_dispatcher|arbitration|planner|research_arbiter) LOGICAL_GROUP="group/steering" ;;
  planner_reviewer|code_reviewer|research_primary|research_co)
    LOGICAL_GROUP="group/reviewing"
    [[ "$EXCLUDE_VENDOR" == "google" ]] && LOGICAL_GROUP="group/reviewing-openai"
    ;;
  writer|explorer|pr_monitor|mechanical) LOGICAL_GROUP="group/coding" ;;
  designer) LOGICAL_GROUP="group/designer" ;;
  fresh_eyes)
    DETECTED_MACHINE="${HERDR_MACHINE_PROFILE:-$(sysctl -n hw.model 2>/dev/null || hostname 2>/dev/null || true)}"
    case "$(printf '%s' "$DETECTED_MACHINE" | tr '[:upper:]' '[:lower:]')" in *macbook*) die_usage "fresh_eyes is supported on mac-mini only (got '$DETECTED_MACHINE')" ;; esac
    LOGICAL_GROUP="group/design-reviewing"; GATEWAY_MODE="direct"
    case "$KIND" in codex) REVIEW_VENDOR="openai"; REVIEW_MODEL="gpt-6-astra" ;; copilot) REVIEW_VENDOR="google"; REVIEW_MODEL="gemini-4-carbon"; if [[ "$EXCLUDE_VENDOR" == "google" ]]; then REVIEW_VENDOR="openai"; REVIEW_MODEL="gpt-6.1-sol"; fi ;; *) die_usage "fresh_eyes requires codex (Astra) or copilot (raven-local fallback)" ;; esac; if [[ "$REQUESTED_MODEL" == "grok-4.7" ]]; then [[ "$KIND" == "copilot" ]] || die_usage "fresh_eyes grok-4.7 requires --kind copilot"; REVIEW_VENDOR="xai"; REVIEW_MODEL="grok-4.7"; elif [[ "$KIND" == "copilot" && "$REQUESTED_MODEL" == "gpt-6.1-sol" ]]; then REVIEW_VENDOR="openai"; REVIEW_MODEL="gpt-6.1-sol"; elif [[ "$KIND" == "copilot" && "$REQUESTED_MODEL" == "gemini-4-carbon" ]]; then REVIEW_VENDOR="google"; REVIEW_MODEL="gemini-4-carbon"; fi
    [[ "$EXCLUDE_VENDOR" != "$REVIEW_VENDOR" ]] || die_usage "fresh_eyes vendor $REVIEW_VENDOR is excluded; choose an independent reviewer"
    [[ -z "$REQUESTED_MODEL" || "$REQUESTED_MODEL" == "$REVIEW_MODEL" || "$REQUESTED_MODEL" == "group/design-reviewing" || "$REQUESTED_MODEL" == "magpie/group/design-reviewing" ]] || die_usage "fresh_eyes requires $REVIEW_MODEL for $KIND"
    [[ "$KIND" != "codex" ]] || AGENT_ARGS+=(-c 'model_reasoning_effort="high"' -c model_context_window=1000000 -s read-only)
    ;;
  *) die_usage "unsupported --role '$ROLE'" ;;
esac
if [[ "$REQUESTED_MODEL" == "group/coding-escalated" || "$REQUESTED_MODEL" == "magpie/group/coding-escalated" ]]; then
  die_usage "unsupported --model '$REQUESTED_MODEL'; use group/coding"
fi
if [[ "$REQUESTED_MODEL" == group/* || "$REQUESTED_MODEL" == magpie/group/* ]]; then
  LOGICAL_GROUP="${REQUESTED_MODEL#magpie/}"
fi
SKIPPED_CLAUDE=0
SKIPPED_CLAUDE_REASON=""
if [[ "$KIND" == "claude" ]]; then
  CLAUDE_PREFLIGHT="$(
    python3 - "$NAME" "$NEW_WORKSPACE" <<'PY' || printf 'ok\tdirect\n'
import json, os, pathlib, subprocess, sys, time, urllib.error, urllib.request
agent_name, new_ws = sys.argv[1], sys.argv[2]
override = os.environ.get("HERDR_CLAUDE_QUOTA_STATE", "").strip()
if override:
    if override in ("ok", "direct", "available"):
        print("ok\tdirect")
    elif override == "magpie":
        print("ok\tmagpie")
    else:
        print(f"skip\t{override}")
    sys.exit(0)
if os.environ.get("MOCK_HERDR_LOG"):
    print("ok\tdirect")
    sys.exit(0)
if new_ws == "1":
    try:
        proc = subprocess.run(["herdr", "agent", "get", agent_name], capture_output=True, text=True, timeout=1.5)
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            def find_status(node):
                if isinstance(node, dict):
                    if "agent_status" in node and isinstance(node["agent_status"], str):
                        return node["agent_status"]
                    for v in node.values():
                        r = find_status(v)
                        if r:
                            return r
                elif isinstance(node, list):
                    for v in node:
                        r = find_status(v)
                        if r:
                            return r
                return ""
            if find_status(data) in ("working", "idle", "done"):
                print("ok\tdirect")
                sys.exit(0)
    except Exception:
        pass
home = pathlib.Path.home()
magpie_dir = home / ".config" / "magpie"
logins_path = magpie_dir / "logins.json"
quotas_path = magpie_dir / "quotas.json"
providers_path = magpie_dir / "providers.json"
try:
    logins = json.loads(logins_path.read_text(encoding="utf-8")) if logins_path.is_file() else []
except Exception:
    logins = []
claude_accounts = [
    x for x in logins
    if isinstance(x, dict) and x.get("agent") == "claude" and x.get("on") is not False and x.get("user")
]
if not claude_accounts:
    print("skip\tno_claude_account")
    sys.exit(0)
default_cap = float(os.environ.get("HERDR_CLAUDE_MAX_USED_PCT", "80"))
account_caps = {}
try:
    pdata = json.loads(providers_path.read_text(encoding="utf-8")) if providers_path.is_file() else {}
    for p in pdata.get("providers") or []:
        if isinstance(p, dict) and p.get("id") == "claude":
            for k, v in (p.get("accountCaps") or {}).items():
                account_caps[str(k)] = float(v)
except Exception:
    pass
try:
    quotas = json.loads(quotas_path.read_text(encoding="utf-8")) if quotas_path.is_file() else {}
except Exception:
    quotas = {}
cache_path = pathlib.Path(os.environ.get("TMPDIR", "/tmp")) / "herdr-claude-preflight.json"
cache_ttl = float(os.environ.get("HERDR_CLAUDE_PREFLIGHT_TTL_SEC", "60"))
now = time.time()
cache_data = {}
try:
    if cache_path.is_file():
        cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
except Exception:
    cache_data = {}
last_reason = "quota_unavailable"
for acc in claude_accounts:
    email = str(acc.get("user"))
    cap = account_caps.get(email, default_cap)
    qentry = (quotas.get(f"claude/{email}") or {}).get("quota") or {}
    windows = qentry.get("windows") or []
    if not windows:
        last_reason = f"quota_unread:{email}"
        continue
    capped_win = None
    for w in windows:
        if not isinstance(w, dict):
            continue
        used = float(w.get("used", 100.0))
        if used >= cap:
            capped_win = f"quota_capped:{w.get('name', 'window')}={used:g}%>={cap:g}%"
            break
    if capped_win:
        last_reason = capped_win
        continue
    token = (((acc.get("auth") or {}).get("claudeAiOauth") or {}).get("accessToken") or "").strip()
    if not token:
        print("ok\tdirect")
        sys.exit(0)
    cache_key = f"{email}:{token[:16]}"
    cached = cache_data.get(cache_key)
    if isinstance(cached, dict) and (now - float(cached.get("ts", 0))) < cache_ttl:
        if cached.get("ok"):
            print("ok\tdirect")
            sys.exit(0)
        last_reason = str(cached.get("reason") or "cached_failure")
        continue
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages?beta=true",
        data=json.dumps({
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "1"}],
        }).encode("utf-8"),
        headers={
            "authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "oauth-2025-04-20",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            if 200 <= resp.status < 300:
                cache_data[cache_key] = {"ok": True, "ts": now}
                try:
                    cache_path.write_text(json.dumps(cache_data), encoding="utf-8")
                except Exception:
                    pass
                print("ok\tdirect")
                sys.exit(0)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429, 529):
            last_reason = f"http_{exc.code}"
            cache_data[cache_key] = {"ok": False, "reason": last_reason, "ts": now}
            try:
                cache_path.write_text(json.dumps(cache_data), encoding="utf-8")
            except Exception:
                pass
            continue
        print("ok\tdirect")
        sys.exit(0)
    except Exception:
        print("ok\tdirect")
        sys.exit(0)
print(f"skip\t{last_reason}")
PY
  )"
  IFS=$'\t' read -r CLAUDE_STATUS CLAUDE_DETAIL <<< "$CLAUDE_PREFLIGHT"
  if [[ "$CLAUDE_STATUS" == "skip" ]]; then
    SKIPPED_CLAUDE=1
    SKIPPED_CLAUDE_REASON="${CLAUDE_DETAIL:-quota_unavailable}"
    KIND="${HERDR_CLAUDE_FALLBACK_KIND:-copilot}"
    [[ -n "$LOGICAL_GROUP" ]] || LOGICAL_GROUP="group/steering"
    # Strip Claude-specific CLI flags (--allowedTools, --permission-mode, Claude model args) before switching to fallback CLI.
    CLEANED_ARGS=()
    skip_next=0
    in_tool_list=0
    for arg in "${AGENT_ARGS[@]+"${AGENT_ARGS[@]}"}"; do
      if [[ "$skip_next" -eq 1 ]]; then
        skip_next=0
        continue
      fi
      if [[ "$in_tool_list" -eq 1 ]]; then
        if [[ "$arg" == -* ]]; then
          in_tool_list=0
        else
          continue
        fi
      fi
      case "$arg" in
        -m|--model|--permission-mode)
          skip_next=1
          ;;
        --model=*|--permission-mode=*|--dangerously-skip-permissions)
          ;;
        --allowedTools|--disallowedTools)
          in_tool_list=1
          ;;
        --allowedTools=*|--disallowedTools=*)
          ;;
        *)
          CLEANED_ARGS+=("$arg")
          ;;
      esac
    done
    AGENT_ARGS=("${CLEANED_ARGS[@]+"${CLEANED_ARGS[@]}"}")
    REQUESTED_MODEL=""
    MODEL_INDEX=-1
    MODEL_PREFIX=""
  fi
fi
magpie_health_online() {
  local cache="${TMPDIR:-/tmp}/herdr-magpie-health.cache"
  local ttl="${HERDR_MAGPIE_HEALTH_TTL_SEC:-10}"
  local now mtime
  now="$(date +%s)"
  if [[ -f "$cache" ]]; then
    mtime="$(stat -f %m "$cache" 2>/dev/null || stat -c %Y "$cache" 2>/dev/null || printf '0')"
    if [[ "$mtime" =~ ^[0-9]+$ ]] && (( now - mtime < ttl )); then
      return 0
    fi
  fi
  if curl -fsS --max-time 0.2 "${HERDR_MAGPIE_HEALTH_URL:-http://127.0.0.1:3425/api/hello}" >/dev/null 2>&1; then
    : > "$cache"
    return 0
  fi
  return 1
}
if [[ -n "$LOGICAL_GROUP" ]]; then
  ROLE_ROUTE=1
  if [[ "$ROLE" == "fresh_eyes" || "$ROLE" == "pr_monitor" || "$KIND" == "cursor" || ( "$KIND" == "claude" && "$GATEWAY_MODE" != "magpie" ) ]]; then
    GATEWAY_ONLINE=0
  elif [[ "$GATEWAY_MODE" == "magpie" || "${HERDR_MOCK_MAGPIE_ONLINE:-}" == "1" ]]; then
    GATEWAY_ONLINE=1
  elif [[ "$GATEWAY_MODE" == "direct" || "${HERDR_MOCK_MAGPIE_ONLINE:-}" == "0" ]]; then
    GATEWAY_ONLINE=0
  else
    GATEWAY_ONLINE=0
    for _probe_attempt in 1 2 3 4; do
      if magpie_health_online; then GATEWAY_ONLINE=1; break; fi
      [[ "$_probe_attempt" -lt 4 ]] && sleep 0.1
    done
  fi
  FALLBACK_MODEL=""
  case "$LOGICAL_GROUP" in
    group/steering) case "$KIND" in claude) FALLBACK_MODEL="opus" ;; copilot) FALLBACK_MODEL="gemini-4-carbon" ;; codex) FALLBACK_MODEL="gpt-6.1-sol" ;; esac ;;
    group/reviewing-openai) case "$KIND" in copilot|codex) FALLBACK_MODEL="gpt-6.1-sol" ;; esac ;;
    group/reviewing) case "$KIND" in copilot) FALLBACK_MODEL="gemini-4-argon" ;; codex) FALLBACK_MODEL="gpt-6.1-sol" ;; esac ;;
    group/coding) if [[ "$ROLE" == "pr_monitor" ]]; then [[ "$KIND" == "copilot" ]] && FALLBACK_MODEL="mai-code-2-flash"; else case "$KIND" in copilot|codex) FALLBACK_MODEL="gpt-5.6-luna" ;; esac; fi ;;
    group/design-reviewing) FALLBACK_MODEL="$REVIEW_MODEL" ;;
    group/designer) case "$KIND" in copilot) FALLBACK_MODEL="gemini-4-argon" ;; codex) FALLBACK_MODEL="gpt-6.1-sol" ;; esac ;;
  esac
  [[ -n "$FALLBACK_MODEL" ]] || FALLBACK_MODEL="$REQUESTED_MODEL"
  if [[ "$MODEL_INDEX" -ge 0 ]]; then
    if [[ "$REQUESTED_MODEL" == group/* || "$REQUESTED_MODEL" == magpie/group/* ]]; then
      if [[ "$GATEWAY_ONLINE" -eq 1 && "$KIND" == "copilot" ]]; then
        if [[ -f "$HOME/.copilot/providers.json" || "${HERDR_COPILOT_MAGPIE_BYOK:-0}" == "1" || "${HERDR_MOCK_MAGPIE_ONLINE:-}" == "1" ]]; then
          TARGET_GROUP_MODEL="magpie/$LOGICAL_GROUP"
        else
          TARGET_GROUP_MODEL="$FALLBACK_MODEL"
          GATEWAY_ONLINE=0
        fi
      elif [[ "$GATEWAY_ONLINE" -eq 1 ]]; then
        TARGET_GROUP_MODEL="$LOGICAL_GROUP"
      else
        TARGET_GROUP_MODEL="$FALLBACK_MODEL"
      fi
      if [[ "$MODEL_PREFIX" == "--model=" ]]; then
        AGENT_ARGS[$MODEL_INDEX]="--model=$TARGET_GROUP_MODEL"
      else
        AGENT_ARGS[$MODEL_INDEX]="$TARGET_GROUP_MODEL"
      fi
    fi
  elif [[ "$GATEWAY_ONLINE" -eq 1 ]]; then
    case "$KIND" in
      codex)
        AGENT_ARGS+=(-c 'model_provider="magpie"' -m "$LOGICAL_GROUP")
        ;;
      claude)
        AGENT_ARGS+=(--model "$LOGICAL_GROUP")
        ;;
      copilot)
        if [[ -f "$HOME/.copilot/providers.json" || "${HERDR_COPILOT_MAGPIE_BYOK:-0}" == "1" || "${HERDR_MOCK_MAGPIE_ONLINE:-}" == "1" ]]; then
          AGENT_ARGS+=(--model "magpie/$LOGICAL_GROUP")
        else
          AGENT_ARGS+=(--model "$FALLBACK_MODEL")
          GATEWAY_ONLINE=0
        fi
        ;;
      cursor)
        [[ -z "$FALLBACK_MODEL" ]] || AGENT_ARGS+=(--model "$FALLBACK_MODEL")
        GATEWAY_ONLINE=0
        ;;
    esac
  else
    case "$KIND" in
      copilot|codex|claude|cursor)
        [[ -z "$FALLBACK_MODEL" ]] || AGENT_ARGS+=(--model "$FALLBACK_MODEL")
        ;;
    esac
  fi
  RESOLVED_MODEL="$FALLBACK_MODEL"
  if [[ "$MODEL_INDEX" -ge 0 && "$REQUESTED_MODEL" != group/* && "$REQUESTED_MODEL" != magpie/group/* ]]; then
    RESOLVED_MODEL="$REQUESTED_MODEL"
  fi
  [[ "$GATEWAY_ONLINE" -eq 1 && "$KIND" != "copilot" ]] && RESOLVED_MODEL="$LOGICAL_GROUP"
  [[ "$GATEWAY_ONLINE" -eq 1 && "$KIND" == "copilot" && "${AGENT_ARGS[*]}" == *"magpie/$LOGICAL_GROUP"* ]] && RESOLVED_MODEL="magpie/$LOGICAL_GROUP"
else
  RESOLVED_MODEL="$REQUESTED_MODEL"
fi
if [[ "$KIND" == "copilot" && "$GATEWAY_ONLINE" -eq 0 && -n "$RESOLVED_MODEL" && "$RESOLVED_MODEL" != group/* && "$RESOLVED_MODEL" != magpie/group/* ]]; then
  HAS_REASONING_EFFORT=0
  HAS_CONTEXT_TIER=0
  for arg in "${AGENT_ARGS[@]+"${AGENT_ARGS[@]}"}"; do
    case "$arg" in
      --reasoning-effort|--reasoning-effort=*)
        HAS_REASONING_EFFORT=1
        ;;
      --context|--context=*)
        HAS_CONTEXT_TIER=1
        ;;
    esac
  done
  [[ "$HAS_REASONING_EFFORT" -eq 0 ]] && AGENT_ARGS+=(--reasoning-effort high)
  case "$RESOLVED_MODEL" in
    gemini-3.8-flash|gemini-4-carbon|gemini-4-argon|gemini-4-hydrogen|gemini-4-neon|gpt-6-astra|gpt-6.2-sol|gpt-6.1-sol|gpt-6.1-terra|gpt-6-sol|gpt-6-luna|gpt-5.6-luna|gpt-5.6-sol|gpt-5.6-sol-fast|grok-4.6|grok-4.7)
      [[ "$HAS_CONTEXT_TIER" -eq 0 ]] && AGENT_ARGS+=(--context long_context)
      ;;
  esac
fi
# Resolve the main checkout for worktrees so trust and session allowlists cover both roots.
MAIN_REPO_DIR=""
if [[ -d "$CWD" ]] && git -C "$CWD" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  COMMON_GIT_DIR="$(git -C "$CWD" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || git -C "$CWD" rev-parse --git-common-dir 2>/dev/null || true)"
  if [[ -n "$COMMON_GIT_DIR" ]]; then
    COMMON_GIT_DIR="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$COMMON_GIT_DIR" 2>/dev/null || printf '%s' "$COMMON_GIT_DIR")"
    [[ "$(basename "$COMMON_GIT_DIR")" == ".git" ]] && MAIN_REPO_DIR="$(dirname "$COMMON_GIT_DIR")"
  fi
fi
# Pre-register folder trust for CWD & shared roots so headless panes never block on startup folder-trust dialogs.
if [[ -d "$CWD" && "${HERDR_SKIP_GIT_AUTHOR:-0}" != "1" ]]; then
  if git -C "$CWD" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    ORIGIN_URL="$(git -C "$CWD" config --get remote.origin.url 2>/dev/null || true)"
    ORIGIN_LC="$(printf '%s' "$ORIGIN_URL" | tr '[:upper:]' '[:lower:]')"
    CWD_REAL="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$CWD" 2>/dev/null || printf '%s' "$CWD")"
    IS_ENTERPRISE_REMOTE=0
    case "$ORIGIN_LC" in
      *microsoft*|*bing-growth*|*visualstudio*|*azure*|*dev.azure.com*)
        IS_ENTERPRISE_REMOTE=1
        ;;
    esac
    SHOULD_SET_BOT_AUTHOR=0
    if [[ "$ORIGIN_LC" == *leepepe* ]]; then
      SHOULD_SET_BOT_AUTHOR=1
    elif [[ "$IS_ENTERPRISE_REMOTE" -eq 0 ]]; then
      case "$CWD:$CWD_REAL" in
        "$HOME/Development"/*|*/Development/*|/Volumes/SSD/*|/tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*)
          SHOULD_SET_BOT_AUTHOR=1
          ;;
      esac
    fi
    if [[ "$SHOULD_SET_BOT_AUTHOR" -eq 1 ]]; then
      git -C "$CWD" config user.name "leepepe-agent[bot]" >/dev/null 2>&1 || true
      git -C "$CWD" config user.email "333217946+leepepe-agent[bot]@users.noreply.github.com" >/dev/null 2>&1 || true
    fi
  fi
fi
if [[ -z "${MOCK_HERDR_LOG:-}" && "${HERDR_DISPATCH_SKIP_TRUST:-0}" != "1" ]]; then
  python3 - "$KIND" "$CWD" "$MAIN_REPO_DIR" "$USER_SKILLS_DIR" "$HOME/Library/Mobile Documents/com~apple~CloudDocs/AIDashSync" "$WORKTREES_ROOT" "$REQUESTED_CWD_PARENT" <<'PY' || true
import json, os, pathlib, re, stat, sys, tempfile
kind, cwd_arg, main_repo_arg, user_skills_arg, aidash_sync_arg, worktrees_arg, requested_parent_arg = sys.argv[1:]
home = pathlib.Path.home()
candidates = []
extra_env = [p for p in os.environ.get("HERDR_EXTRA_ADD_DIRS", "").split(":") if p.strip()]
def ephemeral(raw: str) -> bool:
    p = pathlib.Path(raw).expanduser()
    for value in (str(p), str(p.resolve())):
        if ("validation-scratch" in value or value.startswith(("/var/folders/", "/private/var/folders/", "/tmp/tmp", "/private/tmp/tmp"))
                or (value.startswith(("/tmp/", "/private/tmp/")) and not p.exists())):
            return True
    return False
def atomic_write(path: pathlib.Path, text: str) -> None:
    path = path.resolve()
    fd, scratch = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(scratch, path)
    finally:
        if os.path.exists(scratch):
            os.unlink(scratch)
def remember(raw: str) -> None:
    if raw and not ephemeral(raw):
        for value in (str(pathlib.Path(raw).expanduser()), str(pathlib.Path(raw).expanduser().resolve())):
            if value not in candidates:
                candidates.append(value)
for raw in (
    cwd_arg, main_repo_arg, user_skills_arg, aidash_sync_arg,
    str(home / "Development"), str(home / "Development" / "handoff"),
    str(home / "Development" / "worktrees"), worktrees_arg, requested_parent_arg,
    str(home / "orca"),
    str(home / "orca" / "workspaces"),
    "/tmp", "/private/tmp", "/var/folders", "/private/var/folders",
    "/Applications/Xcode.app",
    "/Volumes/SSD",
    "/opt/homebrew",
    *extra_env,
):
    remember(raw)
# Handoff siblings still need the trusted ancestor after realpath resolution.
probe = pathlib.Path(cwd_arg).expanduser()
for _ in range(8):
    if probe.name == "handoff":
        for value in (str(probe), str(probe.resolve())):
            remember(value)
        break
    if probe.parent == probe:
        break
    probe = probe.parent
if kind == "copilot":
    cfg_path = home / ".copilot" / "config.json"
    if cfg_path.is_file():
        lines = cfg_path.read_text(encoding="utf-8").splitlines()
        comments = [l for l in lines if l.startswith("//")]
        body = "\n".join(l for l in lines if not l.startswith("//"))
        data = json.loads(body) if body.strip() else {}
        legacy = [x for x in data.pop("trusted_folders", []) if x and not ephemeral(x)]
        original = data.get("trustedFolders", [])
        tf = data["trustedFolders"] = [item for item in original if not ephemeral(item)]
        for item in legacy + candidates:
            if item and item not in tf:
                tf.append(item)
        if legacy or tf != original:
            prefix = ("\n".join(comments) + "\n") if comments else ""
            atomic_write(cfg_path, prefix + json.dumps(data, indent=2) + "\n")
elif kind == "codex":
    toml_path = home / ".codex" / "config.toml"
    if toml_path.is_file():
        raw_text = toml_path.read_text(encoding="utf-8")
        seen_hdrs, cleaned_blocks = set(), []
        # Split every table so removing a project never consumes notify/MCP config.
        for part in re.split(r'(?m)(?=^[ \t]*\[[^\n]+\][ \t]*(?:#.*)?$)', raw_text):
            m = re.match(r'^\[projects\.("(?:[^"\\]|\\.)*")\][ \t]*(?:#.*)?(?:\r?\n|$)', part)
            if m:
                item = json.loads(m.group(1))
                if ephemeral(item) or item in seen_hdrs:
                    continue
                seen_hdrs.add(item)
            cleaned_blocks.append(part)
        text = "".join(cleaned_blocks)
        backup = toml_path.with_name("config.toml.bak-wave23d")
        if text != raw_text and not backup.exists():
            atomic_write(backup, raw_text)
        for item in candidates:
            if item not in seen_hdrs:
                seen_hdrs.add(item)
                text += f'\n[projects.{json.dumps(item, ensure_ascii=False)}]\ntrust_level = "trusted"\n'
        if text != raw_text:
            atomic_write(toml_path, text)
PY
fi
# For copilot subagents, auto-inject --allow-all + safety --deny-tool redlines + baseline --add-dir so background panes do not block.
if [[ "$KIND" == "copilot" ]]; then
  HAS_ALLOW_ALL=0; HAS_NO_ASK=0
  EXISTING_ADD_DIRS=()
  EXISTING_DENY_TOOLS=()
  SANITIZED_AGENT_ARGS=()
  prev_was_add_dir=0; prev_was_deny_tool=0
  for arg in "${AGENT_ARGS[@]+"${AGENT_ARGS[@]}"}"; do
    if [[ "$prev_was_add_dir" -eq 1 ]]; then
      [[ "$arg" == -* ]] && die_usage "--add-dir requires a directory path"
      if [[ -n "${MOCK_HERDR_LOG:-}" || -d "$arg" ]]; then
        already_present=0
        for ex_dir in "${EXISTING_ADD_DIRS[@]+"${EXISTING_ADD_DIRS[@]}"}"; do
          if [[ "$ex_dir" == "$arg" ]]; then
            already_present=1
            break
          fi
        done
        if [[ "$already_present" -eq 0 ]]; then
          EXISTING_ADD_DIRS+=("$arg")
          SANITIZED_AGENT_ARGS+=(--add-dir "$arg")
        fi
      fi
      prev_was_add_dir=0
      continue
    fi
    if [[ "$prev_was_deny_tool" -eq 1 ]]; then
      EXISTING_DENY_TOOLS+=("$arg")
      SANITIZED_AGENT_ARGS+=("$arg")
      prev_was_deny_tool=0
      continue
    fi
    case "$arg" in
      --allow-all) HAS_ALLOW_ALL=1; SANITIZED_AGENT_ARGS+=("$arg") ;;
      --deny-tool) prev_was_deny_tool=1; SANITIZED_AGENT_ARGS+=("$arg") ;;
      --deny-tool=*) EXISTING_DENY_TOOLS+=("${arg#--deny-tool=}"); SANITIZED_AGENT_ARGS+=("$arg") ;;
      --allow-tool|--allow-tool=*) SANITIZED_AGENT_ARGS+=("$arg") ;;
      --add-dir)
        prev_was_add_dir=1
        ;;
      --add-dir=*)
        caller_dir="${arg#--add-dir=}"
        if [[ -n "${MOCK_HERDR_LOG:-}" || -d "$caller_dir" ]]; then
          EXISTING_ADD_DIRS+=("$caller_dir")
          SANITIZED_AGENT_ARGS+=("$arg")
        fi
        ;;
      --no-ask-user)
        HAS_NO_ASK=1
        SANITIZED_AGENT_ARGS+=("$arg")
        ;;
      *) SANITIZED_AGENT_ARGS+=("$arg") ;;
    esac
  done
  [[ "$prev_was_add_dir" -eq 1 ]] && die_usage "--add-dir requires a directory path"
  AGENT_ARGS=("${SANITIZED_AGENT_ARGS[@]+"${SANITIZED_AGENT_ARGS[@]}"}")
  [[ "$HAS_ALLOW_ALL" -eq 1 ]] || AGENT_ARGS+=(--allow-all)
  REQUIRED_DENY_TOOLS=("shell(rm -rf /:*)" "shell(herdr server stop:*)")
  case "$ROLE" in
    code_reviewer|planner_reviewer|explorer|research_primary|research_co|fresh_eyes)
      REQUIRED_DENY_TOOLS=("shell(git commit:*)" "shell(git push:*)" "shell(git merge:*)" "shell(git rebase:*)" "shell(git reset:*)" "shell(git checkout:*)" "${REQUIRED_DENY_TOOLS[@]}") ;;
    pr_monitor) REQUIRED_DENY_TOOLS=("shell(git commit:*)" "shell(git push:*)" "shell(git reset:*)" "${REQUIRED_DENY_TOOLS[@]}") ;;
  esac
  for req_deny in "${REQUIRED_DENY_TOOLS[@]}"; do
    deny_present=0; for ex_deny in "${EXISTING_DENY_TOOLS[@]+"${EXISTING_DENY_TOOLS[@]}"}"; do [[ "$ex_deny" == "$req_deny" ]] && deny_present=1 && break; done
    [[ "$deny_present" -eq 1 ]] || AGENT_ARGS+=(--deny-tool "$req_deny")
  done
  # Keep static baseline + caller --add-dir + HERDR_EXTRA_ADD_DIRS (including /Volumes/SSD and symlink + /private temp pairs).
  BASELINE_ADD_DIRS=(
    "$CWD"
    "$MAIN_REPO_DIR"
    "$WORKTREES_ROOT" "$REQUESTED_CWD_PARENT" "$USER_SKILLS_DIR"
    "$HOME/Library/Mobile Documents/com~apple~CloudDocs/AIDashSync"
    "$HOME/Development"
    "$HOME/.copilot"
    "$HOME/.agents"
    "$HOME/.codex"
    "$HOME/orca"
    "/Volumes/SSD"
    "/Applications/Xcode.app"
    "/opt/homebrew"
    "/tmp"
    "/private/tmp"
    "/var/folders"
    "/private/var/folders"
  )
  if [[ -n "${HERDR_EXTRA_ADD_DIRS:-}" ]]; then
    IFS=':' read -r -a EXTRA_DIRS_ARR <<< "$HERDR_EXTRA_ADD_DIRS"
    for extra_d in "${EXTRA_DIRS_ARR[@]+"${EXTRA_DIRS_ARR[@]}"}"; do
      [[ -n "$extra_d" ]] && BASELINE_ADD_DIRS+=("$extra_d")
    done
  fi
  # If cwd is .../handoff/<goal> and that handoff directory's realpath is not
  # already under /Volumes/SSD, ~/Development, or ~/orca, add the realpath so
  # sibling goal dirs are inside the session allowlist (Parent ≥ Child).
  handoff_root=""
  probe="$CWD"
  for _ in 1 2 3 4 5 6 7 8; do
    [[ "$(basename "$probe")" == "handoff" ]] && handoff_root="$probe" && break
    next="$(dirname "$probe")"
    [[ "$next" == "$probe" ]] && break
    probe="$next"
  done
  if [[ -n "$handoff_root" ]]; then
    handoff_real="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$handoff_root" 2>/dev/null || true)"
    if [[ -n "$handoff_real" ]]; then
      covered=0
      for ancestor in "/Volumes/SSD" "$HOME/Development" "$HOME/orca"; do
        anc_real="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$ancestor" 2>/dev/null || true)"
        if [[ -n "$anc_real" && ( "$handoff_real" == "$anc_real" || "$handoff_real" == "$anc_real"/* ) ]]; then
          covered=1
          break
        fi
      done
      if [[ "$covered" -eq 0 ]]; then
        BASELINE_ADD_DIRS+=("$handoff_real")
      fi
    fi
  fi
  compact_dirs() { PYTHONPATH="$(dirname "${BASH_SOURCE[0]}")/../../../packages/rsi" python3 -c 'import sys; from rsi_control.dispatch_preflight import compact_add_dirs; print("\n".join(compact_add_dirs(sys.stdin.read().splitlines())))'; }
  mapfile -t BASELINE_ADD_DIRS < <(printf '%s\n' "${BASELINE_ADD_DIRS[@]}" "${EXISTING_ADD_DIRS[@]}" | compact_dirs)
  BASELINE_ADD_DIRS+=("$REQUESTED_CWD")
  for req_dir in "${BASELINE_ADD_DIRS[@]}"; do
    [[ -n "$req_dir" && ( -d "$req_dir" || -n "${MOCK_HERDR_LOG:-}" ) ]] || continue
    already_present=0; for ex_dir in "${EXISTING_ADD_DIRS[@]+"${EXISTING_ADD_DIRS[@]}"}"; do [[ "$ex_dir" == "$req_dir" ]] && already_present=1 && break; done
    [[ "$already_present" -eq 1 ]] || AGENT_ARGS+=(--add-dir "$req_dir")
  done
  if [[ "$HAS_NO_ASK" -eq 0 ]]; then
    AGENT_ARGS+=(--no-ask-user)
  fi
fi
pty_check() { local payload="$1"; PYTHONPATH="$(dirname "${BASH_SOURCE[0]}")/../../../packages/rsi" python3 -c 'import json,sys; a=json.loads(sys.argv[1]); line=" ".join([sys.argv[2],*a]); lines=[line]+([line+" "+sys.argv[3]] if sys.argv[4]=="1" else []); print(json.dumps({"ok":all(len(x.encode())<1024 for x in lines),"bytes":max(map(lambda x:len(x.encode()),lines))}))' "$payload" "$KIND" "$PROMPT" "${HERDR_ENFORCE_PTY_LIMIT:-0}"; }
pty_args=$(printf '%s\n' "${AGENT_ARGS[@]}" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().splitlines()))')
pty_result=$(pty_check "$pty_args")
if [[ "$(printf '%s' "$pty_result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["bytes"])')" -ge 1024 ]]; then
  pty_args=$(printf '%s' "$pty_args" | PYTHONPATH="$(dirname "${BASH_SOURCE[0]}")/../../../packages/rsi" python3 -c 'import json,sys; from rsi_control.dispatch_preflight import compact_add_dirs; a=json.load(sys.stdin); d=[a[i+1] for i,x in enumerate(a[:-1]) if x=="--add-dir"]; keep=set(compact_add_dirs(d)); print(json.dumps([x for i,x in enumerate(a) if x not in d or x in keep]))')
  mapfile -t AGENT_ARGS < <(printf '%s' "$pty_args" | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)))')
  pty_result=$(pty_check "$pty_args")
fi
if [[ "$(printf '%s' "$pty_result" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ok"])')" != "True" ]]; then
  printf '%s\n' 'Error: agent startup command exceeds 1024-byte canonical PTY limit' >&2
  exit 2
fi
if [[ "$NEW_WORKSPACE" -eq 1 || -n "$TARGET_WORKSPACE_ID" ]]; then
  if [[ "$NO_REUSE_EXISTING" -eq 1 ]]; then STEM="$(printf '%s' "$NAME" | sed -E 's/-r[0-9]+$//')"; REVISION=2; while herdr agent get "$NAME" >/dev/null 2>&1; do SUFFIX="-r${REVISION}"; MAX_STEM=$((32 - ${#SUFFIX})); NAME="${STEM:0:MAX_STEM}${SUFFIX}"; REVISION=$((REVISION + 1)); done; fi
  EXISTING_INFO="$(
    herdr agent get "$NAME" 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
def scalar(node, key):
    if isinstance(node, dict):
        if key in node and not isinstance(node[key], (dict, list)):
            return str(node[key])
        for v in node.values():
            r = scalar(v, key)
            if r is not None:
                return r
    elif isinstance(node, list):
        for v in node:
            r = scalar(v, key)
            if r is not None:
                return r
    return None
st = scalar(data, "agent_status") or ""
pane = scalar(data, "pane_id") or ""
ws = scalar(data, "workspace_id") or (pane.split(":")[0] if ":" in pane else "")
if st in ("working", "idle", "done") and pane:
    print(f"{st}\t{pane}\t{ws}")
else:
    sys.exit(1)
' || true
  )"
  if [[ -n "$EXISTING_INFO" ]]; then
    IFS=$'\t' read -r EXISTING_STATUS NEW_PANE_ID NEW_WORKSPACE_ID <<< "$EXISTING_INFO"
    if [[ "$EXISTING_STATUS" == "idle" || "$EXISTING_STATUS" == "done" ]]; then
      PROMPT_CMD=(herdr agent prompt "$NAME" "$PROMPT")
      [[ "$WAIT_FLAG" -eq 1 ]] && PROMPT_CMD+=(--wait)
      [[ -n "$TIMEOUT_MS" ]] && PROMPT_CMD+=(--timeout "$TIMEOUT_MS")
      if ! PROMPT_ERR="$("${PROMPT_CMD[@]}" 2>&1)"; then
        if [[ "$PROMPT_ERR" == *"agent_prompt_stalled"* ]]; then
          herdr agent send-keys "$NAME" enter >/dev/null 2>&1 || true
        else
          printf '%s\n' "$PROMPT_ERR" >&2
          exit 1
        fi
      fi
    fi
    WATCHDOG_GOAL="${WORKSPACE_LABEL:-${ORIGINAL_NAME%-goal-tl-r*}}"
    [[ -n "$WATCHDOG_GOAL" ]] || WATCHDOG_GOAL="<goal>"
    WATCHDOG_CMD="python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py watch --handoff-dir ~/Development/handoff/${WATCHDOG_GOAL} --interval 15 --max-wait 600 --json"
    python3 - "$NEW_PANE_ID" "$NAME" "$ROLE_ROUTE" "$LOGICAL_GROUP" "$RESOLVED_MODEL" "$GATEWAY_ONLINE" "$NEW_WORKSPACE_ID" "$EXISTING_STATUS" "$WATCHDOG_CMD" "$WATCHDOG_GOAL" "$KIND" "$ORIGINAL_NAME" "$ORIGIN_ROLE" "$ORIGIN_SENDER" "$PARENT_PANE" "$SUMMARY_FLAG" <<'PY'
import json, sys
payload = {
    "ok": True,
    "pane_id": sys.argv[1],
    "workspace_id": sys.argv[7],
    "agent": sys.argv[2],
    "reused_existing": True,
    "agent_status": sys.argv[8],
    "spawn_origin": "agent_dispatch",
    "agent_role": sys.argv[13],
    "parent_pane": sys.argv[15],
    "watchdog_cmd": sys.argv[9],
    "watchdog_copilot_cli": {
        "tool": "bash",
        "mode": "async",
        "detach": True,
        "shellId": f"watch-{sys.argv[10]}",
        "command": f"python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py watch --handoff-dir ~/Development/handoff/{sys.argv[10]} --interval 15 --max-wait 2400 --json",
    },
}
if sys.argv[12] != sys.argv[2]:
    payload["original_name"] = sys.argv[12]
    payload["name_truncated"] = True
if sys.argv[3] == "1":
    gw_mode = "magpie" if sys.argv[6] == "1" else ("claude_direct" if sys.argv[11] == "claude" else "direct_fallback")
    payload.update({
        "logical_group": sys.argv[4],
        "resolved_model": sys.argv[5],
        "gateway_mode": gw_mode,
    })
if sys.argv[16] == "1": payload = {key: payload[key] for key in ("ok", "pane_id", "workspace_id", "agent", "reused_existing", "agent_status", "name_truncated") if key in payload} | {"summary": True}
print(json.dumps(payload, separators=(",", ":")))
PY
    exit 0
  fi
  # Normalize handoff/<goal> cwd to shared parent root so Herdr groups the workspace cleanly.
  # Always create a new independent top-level Herdr Space (never a tab inside an existing workspace).
  WS_CWD="$CWD"
  if [[ "$(basename "$(dirname "$CWD")")" == "handoff" ]]; then
    if [[ "$CWD" == /Volumes/SSD/* ]]; then
      WS_CWD="$(dirname "$CWD")"
    else
      WS_CWD="$HOME/Development"
    fi
  fi; if [[ ! -d "$WS_CWD" || "$WS_CWD" == "$HOME" ]]; then [[ -d "$USER_SKILLS_DIR" ]] && WS_CWD="$USER_SKILLS_DIR" || WS_CWD="$HOME/Development"; fi
  WS_LABEL="${WORKSPACE_LABEL:-${TAB_LABEL:-${ORIGINAL_NAME%-goal-tl-r*}}}"
  WS_JSON="$(
    herdr workspace create \
      --cwd "$WS_CWD" \
      --label "$WS_LABEL" \
      --no-focus
  )"
  IFS=$'\t' read -r NEW_WORKSPACE_ID NEW_PANE_ID <<< "$(
    printf '%s' "$WS_JSON" | python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
res = d.get("result") or {}
ws = (res.get("workspace") or {}).get("workspace_id") or res.get("workspace_id") or ""
pane = ((res.get("root_pane") or {}).get("pane_id")
        or (res.get("pane") or {}).get("pane_id")
        or "")
if not isinstance(pane, str) or not pane.strip():
    sys.exit(1)
ws = ws.strip() if isinstance(ws, str) and ws.strip() else (pane.split(":")[0] if ":" in pane else "")
print(f"{ws}\t{pane.strip()}")
'
  )"
  CREATED_WS=1
else
  SPLIT_JSON="$(
    herdr pane split \
      --pane "$SRC_PANE" \
      --direction "$DIRECTION" \
      --cwd "$CWD" \
      --no-focus
  )"
  NEW_PANE_ID="$(
    printf '%s' "$SPLIT_JSON" | python3 -c '
import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
p = ((d.get("result") or {}).get("pane") or {}).get("pane_id", "")
if not isinstance(p, str) or not p.strip():
    sys.exit(1)
print(p.strip())
'
  )"
  CREATED_PANE=1
fi
test -n "$NEW_PANE_ID"
START_CMD=(herdr agent start "$NAME" --kind "$KIND" --pane "$NEW_PANE_ID")
if [[ ${#AGENT_ARGS[@]} -gt 0 ]]; then
  START_CMD+=(-- "${AGENT_ARGS[@]}")
fi
START_OK=0
START_ERR=""
for attempt in 1 2 3 4 5; do
  if START_ERR="$("${START_CMD[@]}" 2>&1 >/dev/null)"; then
    START_OK=1
    break
  fi
  if [[ "$START_ERR" == *"agent_pane_busy"* && "$attempt" -lt 5 ]]; then
    sleep "${HERDR_DISPATCH_RETRY_SLEEP:-1}"
    continue
  fi
  printf '%s\n' "$START_ERR" >&2
  [[ "${CREATED_PANE:-0}" -eq 1 && -n "$NEW_PANE_ID" ]] && herdr pane close "$NEW_PANE_ID" >/dev/null 2>&1 || true
  exit 1
done
if [[ "$START_OK" -ne 1 ]]; then
  printf '%s\n' "$START_ERR" >&2
  [[ "${CREATED_PANE:-0}" -eq 1 && -n "$NEW_PANE_ID" ]] && herdr pane close "$NEW_PANE_ID" >/dev/null 2>&1 || true
  exit 1
fi
# herdr agent get → one scalar field (interactive_ready / agent_status).
agent_json_field() {
  local field="$1"
  local raw
  raw="$(herdr agent get "$NAME" 2>/dev/null || true)"
  [[ -n "$raw" ]] || return 1
  printf '%s' "$raw" | python3 -c '
import json, sys
field = sys.argv[1]
try:
    data = json.loads(sys.stdin.read())
except Exception:
    sys.exit(1)
def walk(node):
    if isinstance(node, dict):
        if field in node and not isinstance(node[field], (dict, list)):
            return node[field]
        for value in node.values():
            found = walk(value)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = walk(value)
            if found is not None:
                return found
    return None
found = walk(data)
if found is None:
    sys.exit(1)
if isinstance(found, bool):
    print("true" if found else "false")
else:
    print(found)
' "$field"
}
# TUI must be interactive before prompt, or the text sits in the composer.
wait_for_interactive_ready() {
  local attempt
  for ((attempt = 1; attempt <= 20; attempt++)); do
    if [[ "$(agent_json_field interactive_ready || true)" == "true" ]]; then
      return 0
    fi
    if [[ "$attempt" -lt 20 ]]; then
      sleep 0.5
    fi
  done
  return 0
}
# One Enter submits a composer that prompt left unsent. Do not repeat.
submit_prompt_enter() {
  herdr agent send-keys "$NAME" enter >/dev/null 2>&1 \
    || herdr pane send-keys --pane "$NEW_PANE_ID" Enter >/dev/null 2>&1 \
    || herdr pane send-keys "$NEW_PANE_ID" enter >/dev/null 2>&1 \
    || true
}
agent_is_idle() {
  local status
  status="$(agent_json_field agent_status || true)"
  [[ "$status" == "idle" || "$status" == "done" ]]
}
wait_for_interactive_ready
PROMPT_CMD=(herdr agent prompt "$NAME" "$PROMPT")
if [[ "$WAIT_FLAG" -eq 1 ]]; then
  PROMPT_CMD+=(--wait)
fi
if [[ -n "$TIMEOUT_MS" ]]; then
  PROMPT_CMD+=(--timeout "$TIMEOUT_MS")
fi
if ! PROMPT_ERR="$("${PROMPT_CMD[@]}" 2>&1)"; then
  # --wait's ~5s initial-state check false-positives as agent_prompt_stalled.
  if [[ "$PROMPT_ERR" == *"agent_prompt_stalled"* ]]; then
    submit_prompt_enter
    if [[ "$WAIT_FLAG" -eq 1 ]]; then
      WAIT_CMD=(herdr agent wait "$NAME")
      if [[ -n "$TIMEOUT_MS" ]]; then
        WAIT_CMD+=(--timeout "$TIMEOUT_MS")
      fi
      "${WAIT_CMD[@]}" >/dev/null
    fi
  else
    printf '%s\n' "$PROMPT_ERR" >&2
    exit 1
  fi
elif [[ "$WAIT_FLAG" -eq 0 ]]; then
  sleep "${HERDR_PROMPT_IDLE_GRACE:-2}"
  if agent_is_idle; then
    submit_prompt_enter
  fi
fi
WATCHDOG_CMD=""
WATCHDOG_GOAL=""
if [[ "$ROLE" == "team_lead" || "$NEW_WORKSPACE" -eq 1 ]]; then
  WATCHDOG_GOAL="${WORKSPACE_LABEL:-${ORIGINAL_NAME%-goal-tl-r*}}"
  [[ -n "$WATCHDOG_GOAL" ]] || WATCHDOG_GOAL="<goal>"
  WATCHDOG_CMD="python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py watch --handoff-dir ~/Development/handoff/${WATCHDOG_GOAL} --interval 15 --max-wait 600 --json"
fi
python3 - "$NEW_PANE_ID" "$NAME" "$ROLE_ROUTE" "$LOGICAL_GROUP" "$RESOLVED_MODEL" "$GATEWAY_ONLINE" "${HERDR_INCLUDE_ROUTE_META:-0}" "$NEW_WORKSPACE_ID" "$NEW_TAB_ID" "$KIND" "$SKIPPED_CLAUDE" "$SKIPPED_CLAUDE_REASON" "$WATCHDOG_CMD" "$WATCHDOG_GOAL" "$ORIGINAL_NAME" "$ORIGIN_ROLE" "$ORIGIN_SENDER" "$PARENT_PANE" "$SUMMARY_FLAG" <<'PY'
import json, sys
payload = {"ok": True, "pane_id": sys.argv[1], "agent": sys.argv[2], "spawn_origin": "agent_dispatch", "agent_role": sys.argv[16], "parent_pane": sys.argv[18]}
if sys.argv[15] != sys.argv[2]:
    payload["original_name"] = sys.argv[15]
    payload["name_truncated"] = True
if sys.argv[8]:
    payload["workspace_id"] = sys.argv[8]
if sys.argv[9]:
    payload["tab_id"] = sys.argv[9]
if sys.argv[13]:
    payload["watchdog_cmd"] = sys.argv[13]
    payload["watchdog_copilot_cli"] = {
        "tool": "bash",
        "mode": "async",
        "detach": True,
        "shellId": f"watch-{sys.argv[14]}",
        "command": f"python3 ~/Development/user-skills/skills/team-lead/scripts/goal-supervisor.py watch --handoff-dir ~/Development/handoff/{sys.argv[14]} --interval 15 --max-wait 2400 --json",
    }
if sys.argv[3] == "1" or sys.argv[7] == "1":
    gw_mode = "magpie" if sys.argv[6] == "1" else ("claude_direct" if sys.argv[10] == "claude" else "direct_fallback")
    payload.update({
        "resolved_kind": sys.argv[10],
        "logical_group": sys.argv[4],
        "resolved_model": sys.argv[5],
        "gateway_mode": gw_mode,
    })
if sys.argv[11] == "1":
    payload["resolved_kind"] = sys.argv[10]
    payload["skipped_claude"] = True
    payload["skipped_claude_reason"] = sys.argv[12]
if sys.argv[19] == "1": payload = {key: payload[key] for key in ("ok", "pane_id", "workspace_id", "tab_id", "agent", "name_truncated") if key in payload} | {"summary": True}
print(json.dumps(payload, separators=(",", ":")))
PY
