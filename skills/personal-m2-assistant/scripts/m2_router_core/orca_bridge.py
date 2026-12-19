"""Native Orca CLI bridge for specialist bot routing, multi-chat Space binding, and status discovery."""
from __future__ import annotations

from ._imports import *
from .constants_and_paths import CommandRunner, RouterError, _parse_json_output, _run_command, _text
from .surface_config import get_surface_primitives, get_surface_spec, load_surface_config

DEFAULT_ORCA_INGRESS_BOT = "全局视角"
DEFAULT_ORCA_CHAT_PREFIX = "[Space] "


def _orca_binary(orca_bin: str | None = None) -> str:
    return _text(orca_bin or os.environ.get("ORCA_BIN") or shutil.which("orca"), "")


def _normalize_bot_address(raw: Any) -> tuple[str, str]:
    """Return `(bot_address, bare_bot_name)` e.g. `('bot:Email Digest', 'Email Digest')`."""
    cleaned = _text(raw)
    if not cleaned:
        return "", ""
    if cleaned.lower().startswith("bot:"):
        bare = _text(cleaned[4:])
        return (f"bot:{bare}", bare) if bare else ("", "")
    return f"bot:{cleaned}", cleaned


def _extract_orca_list(payload: Any, key: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    direct = payload.get(key)
    if isinstance(direct, list):
        return [item for item in direct if isinstance(item, dict)]
    nested = payload.get("result")
    if isinstance(nested, dict) and isinstance(nested.get(key), list):
        return [item for item in nested[key] if isinstance(item, dict)]
    return []


def _load_mock_orca(mock_orca: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if isinstance(mock_orca, dict):
        return mock_orca
    raw_env = _text(os.environ.get("M2_MOCK_ORCA_JSON"))
    if not raw_env:
        return None
    try:
        p = Path(raw_env).expanduser()
        parsed = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else json.loads(raw_env)
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _run_orca_json(
    args: list[str],
    *,
    orca_bin: str | None = None,
    runner: CommandRunner = _run_command,
    timeout: float = 4.0,
) -> tuple[Any, str | None]:
    binary = _orca_binary(orca_bin)
    if not binary:
        return None, "orca_cli_unavailable"
    try:
        res = runner([binary, *args], timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"orca_cli_error:{exc}"
    if getattr(res, "returncode", 1) != 0:
        err = _text(getattr(res, "stderr", "") or getattr(res, "stdout", ""), f"exit_{getattr(res, 'returncode', 1)}")
        return None, f"orca_cli_failed:{err[:180]}"
    parsed = _parse_json_output(getattr(res, "stdout", ""))
    if parsed is None:
        return None, "orca_cli_invalid_json"
    return parsed, None


def discover_orca_state(
    *,
    surface_config: dict[str, Any] | None = None,
    ingress_bot: str = "",
    orca_bin: str | None = None,
    mock_orca: dict[str, Any] | None = None,
    runner: CommandRunner = _run_command,
    include_worktrees: bool = True,
) -> dict[str, Any]:
    """Discover Orca bots, ingress bot chats (Spaces), and worktree agent status."""
    cfg = surface_config if isinstance(surface_config, dict) else load_surface_config()
    orca_spec = get_surface_spec(cfg, "orca")
    resolved_ingress = _text(ingress_bot or orca_spec.get("ingress_bot"), DEFAULT_ORCA_INGRESS_BOT)
    chat_prefix = str(orca_spec.get("chat_title_prefix") or DEFAULT_ORCA_CHAT_PREFIX)
    warnings: list[str] = []

    active_mock = _load_mock_orca(mock_orca)
    if active_mock is not None:
        bots = _extract_orca_list(active_mock.get("bots", active_mock.get("bot_list")), "bots")
        raw_chats = active_mock.get("chats", active_mock.get("bot_chats"))
        if isinstance(raw_chats, dict) and resolved_ingress in raw_chats:
            chats = _extract_orca_list(raw_chats[resolved_ingress], "chats")
        else:
            chats = _extract_orca_list(raw_chats, "chats")
        worktrees = _extract_orca_list(active_mock.get("worktrees", active_mock.get("worktree_ps")), "worktrees") if include_worktrees else []
        available = True
    else:
        binary = _orca_binary(orca_bin)
        if not binary:
            return {
                "available": False,
                "ingress_bot": resolved_ingress,
                "chat_title_prefix": chat_prefix,
                "bots": [],
                "chats": [],
                "worktrees": [],
                "warnings": ["orca_cli_unavailable"],
            }
        bots_payload, bots_warn = _run_orca_json(["bot", "list", "--json"], orca_bin=binary, runner=runner)
        if bots_warn:
            warnings.append(bots_warn)
        bots = _extract_orca_list(bots_payload, "bots")

        chats_args = ["bot", "chats", "--json"]
        if resolved_ingress:
            chats_args = ["bot", "chats", "--bot", resolved_ingress, "--json"]
        chats_payload, chats_warn = _run_orca_json(chats_args, orca_bin=binary, runner=runner)
        if chats_warn:
            warnings.append(chats_warn)
        chats = _extract_orca_list(chats_payload, "chats")

        worktrees = []
        if include_worktrees:
            wt_payload, wt_warn = _run_orca_json(["worktree", "ps", "--limit", "20", "--json"], orca_bin=binary, runner=runner)
            if wt_warn:
                warnings.append(wt_warn)
            worktrees = _extract_orca_list(wt_payload, "worktrees")
        available = bool(bots or chats or worktrees) or not warnings

    return {
        "available": available,
        "ingress_bot": resolved_ingress,
        "chat_title_prefix": chat_prefix,
        "bots": bots,
        "chats": chats,
        "worktrees": worktrees,
        "warnings": warnings,
    }


def _normalize_space_chat_status(chat: dict[str, Any]) -> str:
    if chat.get("closed") is True:
        return "closed"
    raw = _text(chat.get("status") or chat.get("state"), "idle").lower()
    if raw in {"running", "working", "in-progress", "in_progress", "active"}:
        return "working"
    if raw in {"blocked", "needs_input"}:
        return raw
    return "idle"


def discover_orca_sessions(
    *,
    surface_config: dict[str, Any] | None = None,
    ingress_bot: str = "",
    orca_bin: str | None = None,
    mock_orca: dict[str, Any] | None = None,
    runner: CommandRunner = _run_command,
    domain_map: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Discover Orca chats as M2 Space sessions for routing & matching."""
    state = discover_orca_state(
        surface_config=surface_config,
        ingress_bot=ingress_bot,
        orca_bin=orca_bin,
        mock_orca=mock_orca,
        runner=runner,
        include_worktrees=True,
    )
    prefix = state["chat_title_prefix"]
    bot_name = state["ingress_bot"]
    sessions: list[dict[str, Any]] = []
    for chat in state["chats"]:
        if chat.get("closed") is True or chat.get("self") is True:
            continue
        chat_id = _text(chat.get("id") or chat.get("chat_id"))
        if not chat_id:
            continue
        title = _text(chat.get("title"), chat_id)
        is_home = bool(chat.get("home")) or title.casefold() == "home"
        if is_home and not title.startswith(prefix):
            # Never reuse the ingress bot's Home Chat as a Space session.
            continue
        space_label = _text(title[len(prefix):]) if prefix and title.startswith(prefix) else title
        norm: dict[str, Any] = {
            "session_id": chat_id,
            "chat_id": chat_id,
            "bot_name": bot_name,
            "bot_address": f"bot:{bot_name}" if bot_name else "",
            "topic_id": _text(chat.get("topic_id") or chat.get("topicId")),
            "target_repo": _text(chat.get("target_repo") or chat.get("repo")),
            "title": title,
            "status": _normalize_space_chat_status(chat),
            "cwd": "",
            "workspace_id": chat_id,
            "workspace_label": space_label,
            "space": space_label,
            "pane_id": "",
            "herdr_target": "",
            "source": "orca",
            "transport": "orca",
            "summary": _text(chat.get("lastSaid") or chat.get("lastAsked") or chat.get("summary"))[:800],
            "base_url": "",
        }
        if domain_map:
            from .domain_map import infer_session_topic_and_space
            norm = infer_session_topic_and_space(norm, domain_map)
        sessions.append(norm)
    return sessions, list(state["warnings"]), state


def match_orca_specialist(
    message: str,
    target: dict[str, Any] | None = None,
    *,
    surface_config: dict[str, Any] | None = None,
    discovered_bots: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Match an L1 specialist domain (e.g., email/teams) to an Orca specialist bot."""
    cfg = surface_config if isinstance(surface_config, dict) else load_surface_config()
    orca_spec = get_surface_spec(cfg, "orca")
    specialists = orca_spec.get("specialists") if isinstance(orca_spec.get("specialists"), dict) else {}
    if not specialists:
        return None

    tgt = target if isinstance(target, dict) else {}
    haystack = " ".join(
        _text(v)
        for v in (
            message,
            tgt.get("topic_id"),
            tgt.get("space"),
            tgt.get("sub_prompt"),
            tgt.get("target_repo"),
        )
        if _text(v)
    ).casefold()

    domain_patterns: dict[str, re.Pattern[str]] = {
        "email": re.compile(r"(?:\b(?:email|mail|outlook|inbox|workiq|email-digest)\b|邮件|收件箱|发邮件|看邮件|邮件摘要)", re.I),
        "teams": re.compile(r"(?:\b(?:teams|teams-cli|wat-teams|info-teams)\b|群聊消息|teams\s*消息|消息摘要)", re.I),
    }

    matched_domain = ""
    matched_addr = ""
    for domain_key, raw_addr in specialists.items():
        dom = _text(domain_key).lower()
        if not dom:
            continue
        pat = domain_patterns.get(dom) or re.compile(rf"(?<![a-z0-9]){re.escape(dom)}(?![a-z0-9])", re.I)
        if pat.search(haystack):
            matched_domain = dom
            matched_addr = _text(raw_addr)
            break
    if not matched_domain or not matched_addr:
        return None

    bot_addr, bot_name = _normalize_bot_address(matched_addr)
    bot_exists = None
    bot_id = ""
    if discovered_bots is not None:
        hit = next(
            (
                b for b in discovered_bots
                if isinstance(b, dict)
                and (
                    _text(b.get("name")).casefold() == bot_name.casefold()
                    or _text(b.get("id")).casefold() == bot_name.casefold()
                )
            ),
            None,
        )
        bot_exists = hit is not None
        if isinstance(hit, dict):
            bot_id = _text(hit.get("id"))
    return {
        "domain": matched_domain,
        "bot_address": bot_addr,
        "bot_name": bot_name,
        "bot_id": bot_id,
        "bot_discovered": bot_exists,
        "mode": "specialist_bot",
        "message_type": "question" if re.search(r"(?:\?|？|查|看|汇总|总结|摘要|有哪些|有没有|status|check|summary|digest)", haystack, re.I) else "handoff",
    }


def match_orca_space_chat(
    space_name: str,
    chats: list[dict[str, Any]],
    *,
    chat_title_prefix: str = DEFAULT_ORCA_CHAT_PREFIX,
    space_aliases: list[str] | None = None,
) -> dict[str, Any] | None:
    """Find an existing non-closed Orca chat for `[Space] <space_name>` (or aliases)."""
    clean_space = _text(space_name)
    if not clean_space or not chats:
        return None
    wanted_labels = [clean_space, *(_text(a) for a in (space_aliases or []) if _text(a))]
    wanted_titles = {f"{chat_title_prefix}{lbl}".strip().casefold() for lbl in wanted_labels}
    wanted_bare = {lbl.casefold() for lbl in wanted_labels}

    for chat in chats:
        if not isinstance(chat, dict) or chat.get("closed") is True or chat.get("self") is True:
            continue
        chat_id = _text(chat.get("id") or chat.get("chat_id"))
        title = _text(chat.get("title"))
        if not chat_id or not title:
            continue
        if bool(chat.get("home")) and not title.startswith(chat_title_prefix):
            continue
        title_cf = title.casefold()
        if title_cf in wanted_titles:
            return chat
        if chat_title_prefix and title.startswith(chat_title_prefix):
            bare = _text(title[len(chat_title_prefix):]).casefold()
            if bare in wanted_bare:
                return chat
    return None


def resolve_orca_target_binding(
    target: dict[str, Any],
    *,
    message: str = "",
    route_tier: str = "L2",
    surface_config: dict[str, Any] | None = None,
    orca_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute Orca-native binding metadata (specialist bot vs multi-chat Space binding)."""
    cfg = surface_config if isinstance(surface_config, dict) else load_surface_config()
    orca_spec = get_surface_spec(cfg, "orca")
    ingress_bot = _text(orca_spec.get("ingress_bot"), DEFAULT_ORCA_INGRESS_BOT)
    chat_prefix = str(orca_spec.get("chat_title_prefix") or DEFAULT_ORCA_CHAT_PREFIX)
    space_binding = _text(orca_spec.get("space_binding"), "bot_chat")
    state = orca_state if isinstance(orca_state, dict) else {}
    bots = state.get("bots") if isinstance(state.get("bots"), list) else []
    chats = state.get("chats") if isinstance(state.get("chats"), list) else []

    specialist = match_orca_specialist(
        message or _text(target.get("sub_prompt")),
        target,
        surface_config=cfg,
        discovered_bots=bots if state else None,
    )
    if specialist and route_tier in {"L1", "L2"}:
        return {
            "surface": "orca",
            "mode": "specialist_bot",
            "domain": specialist["domain"],
            "to": specialist["bot_address"],
            "bot_name": specialist["bot_name"],
            "bot_id": specialist["bot_id"],
            "bot_discovered": specialist["bot_discovered"],
            "chat_mode": "home_chat",
            "chat_id": "",
            "subject": f"[{specialist['domain']}] {_text(target.get('space') or target.get('topic_id') or specialist['bot_name'])}",
            "message_type": specialist["message_type"],
            "surface_primitives": get_surface_primitives(cfg, "orca"),
        }

    space_label = _text(target.get("space") or target.get("target_repo") or target.get("topic_id"), "M2")
    aliases = [str(a) for a in (target.get("space_aliases") or []) if _text(a)]
    subject = f"{chat_prefix}{space_label}".strip()
    matched_chat = (
        match_orca_space_chat(space_label, chats, chat_title_prefix=chat_prefix, space_aliases=aliases)
        if space_binding == "bot_chat"
        else None
    )
    ingress_addr, ingress_name = _normalize_bot_address(ingress_bot)
    if matched_chat:
        chat_id = _text(matched_chat.get("id") or matched_chat.get("chat_id"))
        return {
            "surface": "orca",
            "mode": "space_chat_reuse",
            "space_binding": space_binding,
            "to": ingress_addr,
            "bot_name": ingress_name,
            "chat_mode": "existing_chat",
            "chat_id": chat_id,
            "chat_title": _text(matched_chat.get("title"), subject),
            "subject": _text(matched_chat.get("title"), subject),
            "message_type": "handoff",
            "surface_primitives": get_surface_primitives(cfg, "orca"),
        }

    return {
        "surface": "orca",
        "mode": "space_chat_create",
        "space_binding": space_binding,
        "to": ingress_addr,
        "bot_name": ingress_name,
        "chat_mode": "new_chat",
        "chat_id": "new",
        "chat_title": subject,
        "subject": subject,
        "message_type": "handoff",
        "surface_primitives": get_surface_primitives(cfg, "orca"),
    }


def _apply_orca(
    target: dict[str, Any],
    plan: dict[str, Any],
    prompt: str,
    *,
    surface_config: dict[str, Any] | None = None,
    orca_bin: str | None = None,
    mock_orca: dict[str, Any] | None = None,
    runner: CommandRunner = _run_command,
) -> dict[str, Any]:
    """Dispatch an approved target through native Orca CLI (`orca orchestration send`)."""
    cfg = surface_config if isinstance(surface_config, dict) else load_surface_config()
    binding = target.get("orca_binding") if isinstance(target.get("orca_binding"), dict) else None
    if not binding:
        orca_state = discover_orca_state(
            surface_config=cfg,
            orca_bin=orca_bin,
            mock_orca=mock_orca,
            runner=runner,
            include_worktrees=False,
        )
        binding = resolve_orca_target_binding(
            target,
            message=_text(plan.get("message")),
            route_tier=_text(plan.get("route_tier"), "L2"),
            surface_config=cfg,
            orca_state=orca_state,
        )

    to_addr = _text(binding.get("to"))
    if not to_addr:
        raise RouterError("Orca dispatch target missing bot address (`to`)")
    msg_type = _text(binding.get("message_type"), "handoff")
    if msg_type not in {"question", "handoff"}:
        msg_type = "handoff"
    subject = _text(binding.get("subject") or target.get("space") or target.get("topic_id"), "[Space] M2")
    chat_mode = _text(binding.get("chat_mode"), "home_chat")
    chat_id = _text(binding.get("chat_id"))

    cmd_args = [
        "orchestration",
        "send",
        "--to",
        to_addr,
        "--type",
        msg_type,
        "--subject",
        subject,
        "--body",
        prompt,
        "--json",
    ]
    if chat_mode == "existing_chat" and chat_id:
        cmd_args.extend(["--chat", chat_id])
    elif chat_mode == "new_chat":
        cmd_args.extend(["--chat", "new"])

    active_mock = _load_mock_orca(mock_orca)
    if active_mock is not None:
        calls = active_mock.setdefault("_calls", [])
        if isinstance(calls, list):
            calls.append({"cmd": ["orca", *cmd_args], "binding": dict(binding)})
        send_resp = active_mock.get("send") if isinstance(active_mock.get("send"), dict) else {}
        if send_resp.get("ok") is False:
            raise RouterError(f"Orca send failed: {_text(send_resp.get('error') or send_resp.get('message'), 'mock_send_failed')}")
        created = chat_mode == "new_chat"
        resolved_chat_id = _text(
            send_resp.get("chat_id")
            or (send_resp.get("result") or {}).get("chatId")
            or (chat_id if chat_id and chat_id != "new" else f"orca-chat-{uuid.uuid4().hex[:8]}")
        )
        return {
            "ok": True,
            "method": f"orca.orchestration.send.{binding.get('mode', 'handoff')}",
            "target": f"{to_addr}:{resolved_chat_id}" if chat_mode != "home_chat" else to_addr,
            "session_id": resolved_chat_id if chat_mode != "home_chat" else to_addr,
            "chat_id": resolved_chat_id if chat_mode != "home_chat" else "",
            "to": to_addr,
            "message_type": msg_type,
            "subject": subject,
            "created": created,
            "orca_mode": _text(binding.get("mode")),
            "space": _text(target.get("space")),
            "command": ["orca", *cmd_args],
            "receipt": send_resp or {"ok": True, "mock": True, "chatId": resolved_chat_id},
        }

    binary = _orca_binary(orca_bin)
    if not binary:
        raise RouterError("Orca CLI binary (`orca`) not found in PATH; install Orca CLI or pass --orca-bin")
    res = runner([binary, *cmd_args], timeout=15.0)
    if getattr(res, "returncode", 1) != 0:
        raise RouterError(f"Orca send failed for {to_addr}: {_text(getattr(res, 'stderr', '') or getattr(res, 'stdout', ''))}")
    parsed = _parse_json_output(getattr(res, "stdout", ""))
    result_obj = parsed.get("result") if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict) else (parsed if isinstance(parsed, dict) else {})
    created = chat_mode == "new_chat"
    resolved_chat_id = _text(result_obj.get("chatId") or result_obj.get("chat_id") or (chat_id if chat_id != "new" else ""))
    return {
        "ok": True,
        "method": f"orca.orchestration.send.{binding.get('mode', 'handoff')}",
        "target": f"{to_addr}:{resolved_chat_id}" if (chat_mode != "home_chat" and resolved_chat_id) else to_addr,
        "session_id": resolved_chat_id if (chat_mode != "home_chat" and resolved_chat_id) else to_addr,
        "chat_id": resolved_chat_id if chat_mode != "home_chat" else "",
        "to": to_addr,
        "message_type": msg_type,
        "subject": subject,
        "created": created,
        "orca_mode": _text(binding.get("mode")),
        "space": _text(target.get("space")),
        "receipt": parsed or _text(getattr(res, "stdout", "")),
    }


def summarize_orca_status(
    *,
    surface_config: dict[str, Any] | None = None,
    orca_bin: str | None = None,
    mock_orca: dict[str, Any] | None = None,
    runner: CommandRunner = _run_command,
) -> dict[str, Any]:
    """Build an optional, fail-safe Orca in-flight summary for `--status`."""
    state = discover_orca_state(
        surface_config=surface_config,
        orca_bin=orca_bin,
        mock_orca=mock_orca,
        runner=runner,
        include_worktrees=True,
    )
    active_agents: list[dict[str, Any]] = []
    for wt in state.get("worktrees") or []:
        if not isinstance(wt, dict):
            continue
        wt_name = _text(wt.get("displayName") or wt.get("repo") or wt.get("worktreeId"))
        wt_bot = _text(wt.get("bot"))
        wt_status = _text(wt.get("workspaceStatus") or wt.get("status"))
        for ag in wt.get("agents") or []:
            if not isinstance(ag, dict):
                continue
            ag_state = _text(ag.get("state") or ag.get("status"), "idle").lower()
            if ag_state in {"running", "working", "in_progress", "blocked", "needs_input"}:
                active_agents.append({
                    "worktree": wt_name,
                    "bot": wt_bot,
                    "address": _text(ag.get("address") or ag.get("orcaSessionId")),
                    "agent_type": _text(ag.get("agentType")),
                    "state": ag_state,
                    "workspace_status": wt_status,
                    "prompt": _text(ag.get("prompt"))[:120],
                })
    space_chats = [
        {
            "chat_id": _text(c.get("id") or c.get("chat_id")),
            "title": _text(c.get("title")),
            "home": bool(c.get("home")),
            "closed": bool(c.get("closed")),
        }
        for c in (state.get("chats") or [])
        if isinstance(c, dict) and not c.get("closed")
    ]
    return {
        "available": bool(state.get("available")),
        "ingress_bot": state.get("ingress_bot", DEFAULT_ORCA_INGRESS_BOT),
        "bot_count": len(state.get("bots") or []),
        "chat_count": len(space_chats),
        "space_chats": space_chats,
        "worktree_count": len(state.get("worktrees") or []),
        "active_agents": active_agents,
        "warnings": list(state.get("warnings") or []),
    }
