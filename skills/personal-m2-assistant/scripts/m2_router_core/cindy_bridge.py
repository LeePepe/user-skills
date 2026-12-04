"""Host-supported Cindy MCP HTTP bridge, source session guard, and delivery state machine."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from ._imports import *
from .constants_and_paths import CommandRunner, RouterError, _run_command, _text, strip_herdr_origin_comments
from .rollup_state import _cst_now_iso

CINDY_REPORT_MARKER_PREFIX = "<!-- M2-CINDY-REPORT:"
DEFAULT_CINDY_DEVICE_ID = "local"
DEFAULT_CINDY_DEVICE_NAME = "lee的Mac Mini"
DEFAULT_CINDY_WORKSPACE_KIND = "dialogue"
CINDY_DELIVERY_TOOL_SPEC = 'cindy_helper.call_tool(name="send_to_session")'

_HERDR_AGENT_ID_RE = re.compile(r"^(?:m2-[a-z0-9_-]*-r\d+|.*-(?:goal-tl|writer|reviewer|explorer|pr-monitor)-r\d+|m2-[a-z0-9_-]+)$", re.I)
_HERDR_PANE_ID_RE = re.compile(r"^w[A-Za-z0-9]+(?::[pt]\d+)?$")
_INVALID_CINDY_PLACEHOLDERS = {"unknown", "none", "null", "todo", "n/a", "unspecified", "false", "true"}
_LOCAL_DEVICE_TOKENS = {"", "local", "localhost", "lee的mac mini", "leedemac-mini", "mac-mini", "macmini", "macbook pro", "macbook-pro", "macbookpro", "lee的macbook pro", "tianpli"}
_NON_RETRYABLE_CINDY_ERRORS = {"NOT_FOUND", "DELETED", "UNSUPPORTED_CAPABILITY", "INVALID_ARGS"}
_CINDY_M3_TITLE_RE = re.compile(r"(?:\[\s*M3\s*\]|(?:^|\b)M3(?:\b|[\s_:-])|M3\s*总管|大总管|(?:^|[\s\b])总管(?:$|[\s\b]))", re.I)
_CINDY_M2_SPACE_RE = re.compile(r"\[\s*M2\s*\]\s*([^\n\r]+)", re.I)
_LAST_ACTIVE_CINDY_BRIDGE: dict[str, str] = {}


def _local_hostname_tokens() -> set[str]:
    try:
        host = _text(socket.gethostname()).casefold()
    except Exception:
        host = ""
    short = host.split(".", 1)[0].strip() if host else ""
    return {tok for tok in (host, short, short.replace("-", " "), short.replace(" ", "-")) if tok}


def _resolve_local_cindy_device_name(local_device_name: Any = "") -> str:
    explicit = _text(local_device_name)
    if explicit and explicit != DEFAULT_CINDY_DEVICE_NAME:
        return explicit
    try:
        host = _text(socket.gethostname()).split(".", 1)[0].strip()
    except Exception:
        host = ""
    return host if (host and any(tok in host.casefold() for tok in ("macbook", "tianpli"))) else (explicit or DEFAULT_CINDY_DEVICE_NAME)


def strip_cindy_device_prefix(session_id: Any) -> str:
    raw = _text(session_id)
    return _text(raw.split("::", 1)[1]) if "::" in raw and not raw.startswith(("cindy://", "https://", "http://")) else raw


def is_cindy_m3_session(value: dict[str, Any], *, source_cindy_session_id: Any = "") -> bool:
    cand_sid = strip_cindy_device_prefix(_text(value.get("session_id") or value.get("sessionId") or value.get("id")))
    src_sid = strip_cindy_device_prefix(source_cindy_session_id)
    if cand_sid and src_sid and cand_sid.casefold() == src_sid.casefold():
        return True
    return bool(_CINDY_M3_TITLE_RE.search(" ".join(_text(value.get(k)) for k in ("title", "name", "workspace_label", "workspaceLabel", "role"))))


def is_from_cindy_caller(*, cindy_callback: dict[str, Any] | None = None, source_cindy_session_id: Any = "", auto_detect_cindy_source: bool = False) -> bool:
    return bool(
        (isinstance(cindy_callback, dict) and cindy_callback.get("configured") is True)
        or _text(source_cindy_session_id) or _text(os.environ.get("M2_SOURCE_CINDY_SESSION_ID"))
        or auto_detect_cindy_source
        or _text(os.environ.get("CINDY_PI_MCP_BRIDGE")) or _text(os.environ.get("CINDY_PI_SESSION_ID"))
        or (_text(os.environ.get("CODEX_THREAD_ID")) and _text(os.environ.get("LIZI_MCP_TOKEN")))
    )


def _is_local_cindy_device(device_id: Any, *, local_device_name: Any = "") -> bool:
    raw = _text(device_id).casefold().split(".", 1)[0].strip()
    if raw in _LOCAL_DEVICE_TOKENS or raw in _local_hostname_tokens():
        return True
    local_name_cf = _resolve_local_cindy_device_name(local_device_name).casefold()
    return bool(local_name_cf and raw == local_name_cf)


def validate_cindy_session_id(session_id: Any, *, source_device_id: Any = DEFAULT_CINDY_DEVICE_ID, local_device_name: Any = "") -> dict[str, Any]:
    """Validate source Cindy session ID and enforce the local device routing guard."""
    raw, raw_dev = _text(session_id), _text(source_device_id, DEFAULT_CINDY_DEVICE_ID)
    resolved_dev_name = _resolve_local_cindy_device_name(local_device_name)
    norm_dev = DEFAULT_CINDY_DEVICE_ID if _is_local_cindy_device(raw_dev, local_device_name=resolved_dev_name) else raw_dev

    def _res(valid: bool, sid: str, target_sid: str, reason: str, dev: str = norm_dev) -> dict[str, Any]:
        return {"valid": valid, "session_id": sid, "target_session_id": target_sid, "source_device_id": dev, "source_device_name": resolved_dev_name if dev == DEFAULT_CINDY_DEVICE_ID else dev, "reason": reason}

    if not raw or raw.casefold() in _INVALID_CINDY_PLACEHOLDERS:
        return _res(False, raw, "", "placeholder_session_id" if raw else "empty_session_id")
    if raw.startswith(("cindy://", "https://", "http://")):
        return _res(True, raw, raw, "ok")
    dev_prefix, inner_sid = (_text(p) for p in raw.split("::", 1)) if "::" in raw else ("", raw)
    if not inner_sid or inner_sid.casefold() in _INVALID_CINDY_PLACEHOLDERS:
        return _res(False, raw, "", "placeholder_session_id")
    if _HERDR_PANE_ID_RE.match(inner_sid) or _HERDR_AGENT_ID_RE.match(inner_sid):
        return _res(False, raw, "", "herdr_pane_id_rejected" if _HERDR_PANE_ID_RE.match(inner_sid) else "herdr_agent_id_rejected")
    explicit_local = bool(_text(source_device_id)) and _is_local_cindy_device(source_device_id, local_device_name=resolved_dev_name)
    if dev_prefix and not (_is_local_cindy_device(dev_prefix, local_device_name=resolved_dev_name) or explicit_local):
        return _res(True, inner_sid, f"{dev_prefix}::{inner_sid}", "ok", dev=dev_prefix)
    return _res(True, inner_sid, inner_sid, "ok", dev=DEFAULT_CINDY_DEVICE_ID)


def _parse_mcp_http_body(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    for cand in ([text] if text.startswith("{") else [l.strip()[5:].strip() for l in reversed(text.splitlines()) if l.strip().startswith("data:")]):
        if cand.startswith("{"):
            try:
                if isinstance(parsed := json.loads(cand), dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return {}


def _unwrap_cindy_mcp_result(rpc_body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(rpc_body, dict):
        return {"ok": False, "errorCode": "INVALID_RPC_RESPONSE", "message": "non-object JSON-RPC response"}
    if isinstance(rpc_body.get("error"), dict):
        return {"ok": False, "errorCode": _text(rpc_body["error"].get("code"), "RPC_ERROR"), "message": _text(rpc_body["error"].get("message"), "JSON-RPC error")}
    result = rpc_body.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "errorCode": "EMPTY_RPC_RESULT", "message": "missing JSON-RPC result"}
    is_error, content = bool(result.get("isError")), result.get("content")
    text = _text(content[0].get("text")) if isinstance(content, list) and content and isinstance(content[0], dict) else ""
    if text.startswith("{"):
        try:
            if isinstance(parsed := json.loads(text), dict):
                if is_error and parsed.get("ok") is not False:
                    parsed["ok"] = False
                return parsed
        except json.JSONDecodeError:
            pass
    code_match = re.search(r"\b(NO_SESSION_CONTEXT|DELIVERY_UNKNOWN|CREATED_NOT_DELIVERED|NOT_FOUND|AGENT_NOT_READY|HOST_NOT_READY|INVALID_ARGS|UNSUPPORTED_CAPABILITY|ARCHIVED|DELETED)\b", text)
    return {"ok": not is_error and bool(text), "errorCode": code_match.group(1) if code_match else ("MCP_TOOL_ERROR" if is_error else ""), "message": text or ("MCP tool call failed" if is_error else "")}


def _mcp_jsonrpc_post(url: str, *, token: str, method: str, params: dict[str, Any], mcp_session_id: str = "", req_id: int = 1, timeout: float = 8.0) -> tuple[dict[str, Any], str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **({"Authorization": f"Bearer {token}"} if token else {}), **({"Mcp-Session-Id": mcp_session_id} if mcp_session_id else {})}
    req = urllib.request.Request(url, data=json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return _parse_mcp_http_body(resp.read().decode("utf-8", errors="replace")), _text(resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id") or mcp_session_id)


def _extract_pi_helper_url(bridge_obj: dict[str, Any], *, session_id: str = "", instance_id: str = "") -> str:
    servers = bridge_obj.get("servers")
    if isinstance(servers, list):
        for item in servers:
            if isinstance(item, dict) and _text(item.get("name")) == "cindy_helper" and _text(item.get("url")):
                return _text(item.get("url"))
        for item in servers:
            if isinstance(item, dict) and "/mcp/" in _text(item.get("url")):
                return re.sub(r"/mcp/[^?]+", "/mcp/cindy_helper", _text(item.get("url")), count=1)
    elif isinstance(servers, dict) and isinstance(servers.get("cindy_helper"), dict):
        return _text(servers["cindy_helper"].get("url"))
    port = _text(bridge_obj.get("port"))
    return (f"http://127.0.0.1:{port}/mcp/cindy_helper?session={session_id}" + (f"&instance={instance_id}" if instance_id else "")) if (port and session_id) else ""


def discover_cindy_mcp_bridge(*, helper_url: str = "", token: str = "", thread_id: str = "", pi_bridge: str | dict[str, Any] | None = None, pi_session_id: str = "", runner: CommandRunner = _run_command, locations_root: str | Path | None = None, timeout: float = 2.5) -> dict[str, Any]:
    """Discover a live bound Cindy MCP HTTP bridge on this host without touching SQLite."""
    probe_timeout = min(float(timeout or 2.5), 2.5)
    init_params = {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "personal-m2-assistant", "version": "1.0.0"}}

    def _probe_codex_thread(c_url: str, c_tok: str, cand_tid: str, mcp_sid: str = "") -> dict[str, Any] | None:
        try:
            active_sid = mcp_sid or _mcp_jsonrpc_post(c_url, token=c_tok, method="initialize", params=init_params, req_id=1, timeout=probe_timeout)[1]
            rpc_res, active_sid = _mcp_jsonrpc_post(c_url, token=c_tok, method="tools/call", params={"name": "call_tool", "arguments": {"name": "get_current_session_id", "args": {}}, "_meta": {"threadId": cand_tid}}, mcp_session_id=active_sid, req_id=2, timeout=probe_timeout)
            unwrapped = _unwrap_cindy_mcp_result(rpc_res)
            if unwrapped.get("ok") is True and _text(unwrapped.get("session_id")):
                _LAST_ACTIVE_CINDY_BRIDGE.update({"route": "codex_app_server", "url": c_url, "token": c_tok, "thread_id": cand_tid, "mcp_session_id": active_sid})
                return {"ok": True, "route": "codex_app_server", "url": c_url, "token": c_tok, "thread_id": cand_tid, "mcp_session_id": active_sid, "bound_session_id": _text(unwrapped.get("session_id")), "current_session": unwrapped}
        except Exception:
            return None
        return None

    c_url_cache, c_tok_cache, c_tid_cache = _text(_LAST_ACTIVE_CINDY_BRIDGE.get("url")), _text(_LAST_ACTIVE_CINDY_BRIDGE.get("token")), _text(_LAST_ACTIVE_CINDY_BRIDGE.get("thread_id"))
    if c_url_cache and c_tok_cache and c_tid_cache and (not helper_url or _text(helper_url) == c_url_cache) and (not thread_id or _text(thread_id) == c_tid_cache):
        if hit := _probe_codex_thread(c_url_cache, c_tok_cache, c_tid_cache, _text(_LAST_ACTIVE_CINDY_BRIDGE.get("mcp_session_id"))):
            return {**hit, "cache_hit": True}

    codex_endpoints, thread_ids, pi_endpoints = [], [], []
    env_url, env_tok, env_tid = _text(helper_url or os.environ.get("CINDY_MCP_HELPER_URL")), _text(token or os.environ.get("LIZI_MCP_TOKEN")), _text(thread_id or os.environ.get("CODEX_THREAD_ID"))
    if env_tid:
        thread_ids.append(env_tid)
    if env_url and env_tok:
        (pi_endpoints if "session=" in env_url else codex_endpoints).append((env_url, env_tok))
    raw_pi = pi_bridge if pi_bridge is not None else os.environ.get("CINDY_PI_MCP_BRIDGE")
    env_pi_sid, env_pi_inst = _text(pi_session_id or os.environ.get("CINDY_PI_SESSION_ID")), _text(os.environ.get("CINDY_PI_INSTANCE_ID"))
    if raw_pi:
        try:
            if isinstance(pi_obj := (raw_pi if isinstance(raw_pi, dict) else json.loads(str(raw_pi))), dict):
                pi_tok, pi_u = _text(pi_obj.get("token") or env_tok), _extract_pi_helper_url(pi_obj, session_id=env_pi_sid, instance_id=env_pi_inst)
                if pi_u and pi_tok and (pi_u, pi_tok) not in pi_endpoints:
                    pi_endpoints.append((pi_u, pi_tok))
        except (ValueError, TypeError):
            pass

    try:
        ps_res = runner(["ps", "eww", "-ax"], timeout=probe_timeout)
        ps_out = getattr(ps_res, "stdout", "") if getattr(ps_res, "returncode", 1) == 0 else ""
    except Exception:
        ps_out = ""

    for line in ps_out.splitlines():
        m_tok, m_url, m_tid = re.search(r"LIZI_MCP_TOKEN=([^\s\"']+)", line), re.search(r"(http://127\.0\.0\.1:\d+/mcp/cindy_helper)(?=[\s\"']|$)", line), re.search(r"CODEX_THREAD_ID=([0-9a-fA-F-]{36})", line)
        if m_tid and m_tid.group(1) not in thread_ids:
            thread_ids.append(m_tid.group(1))
        if m_url and m_tok and (m_url.group(1), m_tok.group(1)) not in codex_endpoints:
            codex_endpoints.append((m_url.group(1), m_tok.group(1)))
        if m_pi := re.search(r"CINDY_PI_MCP_BRIDGE=(\{.*?\})(?=\s+[A-Z_]+=|$)", line):
            try:
                p_obj = json.loads(m_pi.group(1))
                m_psid, m_pinst = re.search(r"CINDY_PI_SESSION_ID=([^\s\"']+)", line), re.search(r"CINDY_PI_INSTANCE_ID=([^\s\"']+)", line)
                p_tok, p_url = _text(p_obj.get("token")), _extract_pi_helper_url(p_obj, session_id=m_psid.group(1) if m_psid else "", instance_id=m_pinst.group(1) if m_pinst else "")
                if p_url and p_tok and (p_url, p_tok) not in pi_endpoints:
                    pi_endpoints.append((p_url, p_tok))
            except (ValueError, TypeError):
                pass

    loc_base = Path(locations_root).expanduser() if locations_root else (Path.home() / "Library" / "Application Support" / "CindyGlobal" / "codex-accounts")
    if loc_base.is_dir():
        for loc_file in sorted(loc_base.glob("*/thread-index/locations/*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)[:15]:
            try:
                if (cand_tid := _text(json.loads(loc_file.read_text(encoding="utf-8")).get("threadId"))) and cand_tid not in thread_ids:
                    thread_ids.append(cand_tid)
            except (OSError, ValueError):
                continue

    for c_url, c_tok in codex_endpoints:
        try:
            _, mcp_sid = _mcp_jsonrpc_post(c_url, token=c_tok, method="initialize", params=init_params, req_id=1, timeout=probe_timeout)
        except Exception:
            continue
        cand_threads = thread_ids[:15]
        if len(cand_threads) == 1:
            if hit := _probe_codex_thread(c_url, c_tok, cand_threads[0], mcp_sid):
                return hit
        elif cand_threads:
            with ThreadPoolExecutor(max_workers=min(5, len(cand_threads))) as pool:
                fut_map = {pool.submit(_probe_codex_thread, c_url, c_tok, tid, mcp_sid): idx for idx, tid in enumerate(cand_threads)}
                if hits := [(fut_map[fut], res) for fut in as_completed(fut_map) if (res := fut.result())]:
                    return min(hits, key=lambda pair: pair[0])[1]

    for p_url, p_tok in pi_endpoints:
        try:
            _, mcp_sid = _mcp_jsonrpc_post(p_url, token=p_tok, method="initialize", params=init_params, req_id=1, timeout=probe_timeout)
            rpc_res, mcp_sid = _mcp_jsonrpc_post(p_url, token=p_tok, method="tools/call", params={"name": "call_tool", "arguments": {"name": "get_current_session_id", "args": {}}}, mcp_session_id=mcp_sid, req_id=2, timeout=probe_timeout)
            if (unwrapped := _unwrap_cindy_mcp_result(rpc_res)).get("ok") is True:
                _LAST_ACTIVE_CINDY_BRIDGE.update({"route": "pi_mcp_bridge", "url": p_url, "token": p_tok, "thread_id": "", "mcp_session_id": mcp_sid})
                return {"ok": True, "route": "pi_mcp_bridge", "url": p_url, "token": p_tok, "thread_id": "", "mcp_session_id": mcp_sid, "bound_session_id": _text(unwrapped.get("session_id")), "current_session": unwrapped}
        except Exception:
            continue
    return {"ok": False, "errorCode": "BRIDGE_UNAVAILABLE", "message": "No bound Cindy MCP helper bridge discovered on local host"}


def _invoke_cindy_mcp(operation: str, tool_name: str, tool_args: dict[str, Any] | None = None, *, bridge: dict[str, Any] | None = None, cindy_mcp_caller: Callable[..., dict[str, Any]] | None = None, mock_cindy_mcp: dict[str, Any] | None = None, runner: CommandRunner = _run_command, timeout: float = 8.0) -> dict[str, Any]:
    """Execute list_tools or call_tool against cindy_helper via caller, mock fixture, or live MCP bridge."""
    args_dict = dict(tool_args or {})
    if callable(cindy_mcp_caller):
        res = cindy_mcp_caller(operation, tool_name, args_dict)
        return res if isinstance(res, dict) else {"ok": False, "errorCode": "INVALID_CALLER_RESULT"}
    active_mock = mock_cindy_mcp
    if active_mock is None and _text(os.environ.get("M2_MOCK_CINDY_MCP_JSON")):
        try:
            raw_env_mock = os.environ["M2_MOCK_CINDY_MCP_JSON"]
            p_mock = Path(raw_env_mock).expanduser()
            active_mock = json.loads(p_mock.read_text(encoding="utf-8")) if p_mock.is_file() else json.loads(raw_env_mock)
        except (OSError, ValueError):
            active_mock = None
    if isinstance(active_mock, dict):
        calls_log = active_mock.setdefault("_calls", [])
        if isinstance(calls_log, list):
            calls_log.append({"operation": operation, "name": tool_name, "args": copy.deepcopy(args_dict)})
        if operation == "list_tools":
            lt = active_mock.get("list_tools")
            if isinstance(lt, dict) and tool_name in lt and isinstance(lt[tool_name], dict):
                return copy.deepcopy(lt[tool_name])
            if isinstance(lt, dict) and lt.get("ok") is not None:
                return copy.deepcopy(lt)
            return {"ok": True, "tool": {"name": tool_name, "inputSchema": {"type": "object", "properties": {"target_session_id": {"type": "string"}, "message": {"type": "string"}, "delivery_id": {"type": "string"}}, "required": ["message"]}}}
        tool_entry = active_mock.get(tool_name)
        if isinstance(tool_entry, list) and tool_entry:
            item = tool_entry.pop(0) if len(tool_entry) > 1 else tool_entry[0]
            if isinstance(item, dict):
                return copy.deepcopy(item)
        if isinstance(tool_entry, dict):
            return copy.deepcopy(tool_entry)
        defaults = {
            "list_history_devices": {"ok": True, "devices": [{"deviceId": "local", "deviceName": DEFAULT_CINDY_DEVICE_NAME, "local": True, "available": True}]},
            "list_sessions": {"ok": True, "sessions": []},
            "archive_sessions": {"ok": True, "archived": list(args_dict.get("session_ids") or [])},
            "list_session_queue": {"ok": True, "session_id": _text(args_dict.get("session_id")), "queued_count": 0, "queue": []},
            "get_chat_history": {"ok": True, "sessions": [], "messages": [], "hasMore": False},
            "get_task_digest": {"ok": True, "session_id": _text(args_dict.get("session_id")), "title": "M3 总管", "phase": "finished"},
        }
        return copy.deepcopy(defaults.get(tool_name, {"ok": False, "errorCode": "MOCK_UNCONFIGURED", "message": f"unconfigured mock tool: {tool_name}"}))
    active_bridge = bridge if (isinstance(bridge, dict) and bridge.get("ok")) else discover_cindy_mcp_bridge(runner=runner, timeout=timeout)
    if not active_bridge.get("ok"):
        return {"ok": False, "errorCode": _text(active_bridge.get("errorCode"), "BRIDGE_UNAVAILABLE"), "message": _text(active_bridge.get("message"), "Cindy MCP bridge unavailable")}
    params: dict[str, Any] = {"name": "list_tools", "arguments": {"name": tool_name}} if operation == "list_tools" else {"name": "call_tool", "arguments": {"name": tool_name, "args": args_dict}}
    if _text(active_bridge.get("thread_id")):
        params["_meta"] = {"threadId": _text(active_bridge["thread_id"])}
    try:
        rpc_res, new_sid = _mcp_jsonrpc_post(_text(active_bridge["url"]), token=_text(active_bridge["token"]), method="tools/call", params=params, mcp_session_id=_text(active_bridge.get("mcp_session_id")), req_id=3, timeout=timeout)
        if new_sid:
            active_bridge["mcp_session_id"] = new_sid
        return _unwrap_cindy_mcp_result(rpc_res)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "errorCode": "TRANSPORT_TIMEOUT", "transport_error": True, "message": str(exc)}


def build_cindy_callback_cli(*, plan_id: str = "", plan_file: str | Path | None = None, apply_receipt_file: str | Path | None = None, slot_id: str = "") -> str:
    safe_plan_id = re.sub(r"[^a-zA-Z0-9_.-]+", "-", _text(plan_id, "m2p-plan")).strip("-") or "m2p-plan"
    p_file, r_file = _text(plan_file, f"/tmp/m2-plan-{safe_plan_id}.json"), _text(apply_receipt_file, f"/tmp/m2-apply-{safe_plan_id}.json")
    target_arg = f" --watch-target {shlex.quote(_text(slot_id))}" if _text(slot_id) else ""
    return f"python3 ~/Development/user-skills/skills/personal-m2-assistant/scripts/m2-router.py --deliver-cindy-report --plan-file {shlex.quote(p_file)} --apply-receipt-file {shlex.quote(r_file)}{target_arg} --json"


def resolve_cindy_callback_config(*, source_cindy_session_id: Any = "", source_cindy_device_id: Any = "", source_cindy_workspace_kind: Any = "", auto_detect_cindy_source: bool = False, verify_cindy_source: bool = False, existing_callback: dict[str, Any] | None = None, plan_id: str = "", plan_file: str | Path | None = None, apply_receipt_file: str | Path | None = None, slot_id: str = "", cindy_mcp_caller: Callable[..., dict[str, Any]] | None = None, mock_cindy_mcp: dict[str, Any] | None = None, runner: CommandRunner = _run_command) -> dict[str, Any]:
    """Resolve and optionally verify source Cindy session metadata for M2 callback routing."""
    prev = existing_callback if isinstance(existing_callback, dict) else {}
    raw_sid = _text(source_cindy_session_id or os.environ.get("M2_SOURCE_CINDY_SESSION_ID") or (prev.get("source_session_id") if prev.get("configured") else ""))
    raw_dev = _text(source_cindy_device_id or os.environ.get("M2_SOURCE_CINDY_DEVICE_ID") or prev.get("source_device_id"), DEFAULT_CINDY_DEVICE_ID)
    raw_kind = _text(source_cindy_workspace_kind or os.environ.get("M2_SOURCE_CINDY_WORKSPACE_KIND") or prev.get("workspace_kind"), DEFAULT_CINDY_WORKSPACE_KIND)
    local_dev_name = _resolve_local_cindy_device_name(prev.get("source_device_name"))
    if not raw_sid and auto_detect_cindy_source:
        curr = _invoke_cindy_mcp("call_tool", "get_current_session_id", {}, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
        if curr.get("ok") is True and _text(curr.get("session_id")):
            raw_sid = _text(curr.get("session_id"))
        else:
            return {"configured": False, "status": "unconfigured", "reason": "no_verified_source_cindy_session"}
    if not raw_sid:
        return {"configured": False, "status": "unconfigured", "reason": "no_verified_source_cindy_session"}
    val = validate_cindy_session_id(raw_sid, source_device_id=raw_dev, local_device_name=local_dev_name)
    if not val["valid"]:
        raise RouterError(f"invalid source_cindy_session_id {raw_sid!r}: {val['reason']} (Herdr agent/pane IDs or placeholders cannot be used as Cindy session IDs)")
    verified_meta: dict[str, Any] = {}
    if verify_cindy_source:
        bridge_cache = discover_cindy_mcp_bridge(runner=runner) if (cindy_mcp_caller is None and mock_cindy_mcp is None and not _text(os.environ.get("M2_MOCK_CINDY_MCP_JSON"))) else None
        devs = _invoke_cindy_mcp("call_tool", "list_history_devices", {}, bridge=bridge_cache, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
        if isinstance(devs.get("devices"), list):
            local_entry = next((d for d in devs["devices"] if isinstance(d, dict) and (d.get("local") is True or _text(d.get("deviceId")) == "local")), None)
            if isinstance(local_entry, dict) and _text(local_entry.get("deviceName")):
                local_dev_name = _text(local_entry.get("deviceName"))
        digest = _invoke_cindy_mcp("call_tool", "get_task_digest", {"session_id": val["target_session_id"]}, bridge=bridge_cache, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
        if digest.get("ok") is False and _text(digest.get("errorCode")) in {"NOT_FOUND", "DELETED", "INVALID_ARGS"}:
            raise RouterError(f"source Cindy session verification failed for {val['target_session_id']!r}: {_text(digest.get('errorCode'))}")
        if digest.get("ok") is True:
            verified_meta = {"verified": True, "session_title": _text(digest.get("title")), "session_phase": _text(digest.get("phase"))}
    return {"configured": True, "status": "configured", "source_session_id": val["target_session_id"], "source_device_id": val["source_device_id"], "source_device_name": local_dev_name if val["source_device_id"] == DEFAULT_CINDY_DEVICE_ID else val["source_device_id"], "workspace_kind": raw_kind or DEFAULT_CINDY_WORKSPACE_KIND, "delivery_tool": CINDY_DELIVERY_TOOL_SPEC, "callback_cli": build_cindy_callback_cli(plan_id=plan_id, plan_file=plan_file, apply_receipt_file=apply_receipt_file, slot_id=slot_id), **verified_meta}


def format_cindy_callback_prompt_section(cindy_callback: dict[str, Any] | None) -> str:
    if not isinstance(cindy_callback, dict) or not cindy_callback.get("configured"):
        return ""
    sid, dev_id = _text(cindy_callback.get("source_session_id")), _text(cindy_callback.get("source_device_id"), DEFAULT_CINDY_DEVICE_ID)
    dev_name, ws_kind, cb_cli = _text(cindy_callback.get("source_device_name"), DEFAULT_CINDY_DEVICE_NAME), _text(cindy_callback.get("workspace_kind"), DEFAULT_CINDY_WORKSPACE_KIND), _text(cindy_callback.get("callback_cli"))
    return (
        "[Cindy callback contract]\n"
        f"- source_cindy_session_id: {sid}\n"
        f"- source_cindy_device_id: {dev_id} ({dev_name}; local host routing, never switch to remote client computer)\n"
        f"- source_cindy_workspace_kind: {ws_kind}\n"
        f'- delivery_tool: cindy_helper.list_tools(name="send_to_session") -> cindy_helper.call_tool(name="send_to_session", args={{"target_session_id": "{sid}", "message": "<completion_report>"}})\n'
        f"- callback_cli: {cb_cli}"
    )


def _message_matches_event(candidate_text: Any, *, marker: str, event_key: str, message_sha256: str = "") -> bool:
    raw = _text(candidate_text)
    return bool(raw and (marker in raw or event_key in raw or (bool(message_sha256) and hashlib.sha256(raw.encode("utf-8")).hexdigest() == message_sha256)))


def _reconcile_cindy_delivery(*, target_session_id: str, marker: str, event_key: str, message_text: str, message_sha256: str, delivery_id: str = "", bridge: dict[str, Any] | None = None, cindy_mcp_caller: Callable[..., dict[str, Any]] | None = None, mock_cindy_mcp: dict[str, Any] | None = None, runner: CommandRunner = _run_command) -> dict[str, Any]:
    """Reconcile an unknown delivery via delivery_id query, list_session_queue, and get_chat_history."""
    if delivery_id:
        probe = _invoke_cindy_mcp("call_tool", "send_to_session", {"target_session_id": target_session_id, "message": message_text, "delivery_id": delivery_id}, bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
        if probe.get("ok") is True:
            wk, ds = _text(probe.get("wake_kind")).lower(), _text(probe.get("delivery_state")).lower()
            is_queued = wk in {"queued", "provisioning"} or ds == "pending"
            return {"found": True, "reconciled": True, "reconciled_via": "send_to_session_delivery_id", "delivery_status": "queued" if is_queued else "accepted", "status": "queued" if is_queued else (wk or "accepted"), "wake_kind": wk or ("queued" if is_queued else "accepted"), "delivery_state": ds or ("pending" if is_queued else "accepted"), "delivered_confirmed": True, "processed_confirmed": wk in {"resumed", "already-active"}, "status_note": "queued_in_target_session_not_yet_processed" if is_queued else "reconciled_via_delivery_id", "session_url": _text(probe.get("sessionUrl") or probe.get("task_link")), "delivery_id": _text(probe.get("delivery_id") or delivery_id)}
        return {"found": False, "reconciled": False, "keep_unknown": True, "reconciled_via": "send_to_session_delivery_id"}

    q_res = _invoke_cindy_mcp("call_tool", "list_session_queue", {"session_id": target_session_id}, bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
    if q_res.get("ok") is True and isinstance(q_res.get("queue"), list):
        for item in q_res["queue"]:
            if _message_matches_event(_text(item.get("message") or item.get("content") or item.get("text")) if isinstance(item, dict) else _text(item), marker=marker, event_key=event_key, message_sha256=message_sha256):
                return {"found": True, "reconciled": True, "reconciled_via": "list_session_queue", "delivery_status": "queued", "status": "queued", "wake_kind": "queued", "delivery_state": "pending", "delivered_confirmed": True, "processed_confirmed": False, "status_note": "queued_in_target_session_not_yet_processed"}

    h_res = _invoke_cindy_mcp("call_tool", "get_chat_history", {"session_ids": [target_session_id], "include_rewound": False, "include_full_history": False, "limit": 10, "order": "desc"}, bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
    if h_res.get("ok") is True:
        for msg in (h_res.get("messages") if isinstance(h_res.get("messages"), list) else (h_res.get("items") or [])):
            if _message_matches_event(_text(msg.get("content") or msg.get("message") or msg.get("text")) if isinstance(msg, dict) else _text(msg), marker=marker, event_key=event_key, message_sha256=message_sha256):
                return {"found": True, "reconciled": True, "reconciled_via": "get_chat_history", "delivery_status": "accepted", "status": "accepted", "wake_kind": "accepted", "delivery_state": "accepted", "delivered_confirmed": True, "processed_confirmed": True, "status_note": "reconciled_in_chat_history"}

    both_ok = q_res.get("ok") is True and h_res.get("ok") is True
    return {"found": False, "reconciled": both_ok, "confirmed_absent": both_ok, "keep_unknown": not both_ok}


def _format_default_cindy_report(*, marker: str, plan_id: str, target_report: dict[str, Any]) -> str:
    slot_id = _text(target_report.get("slot_id") or target_report.get("topic_id"), "m2")
    run_label, topic_id, status = _text(target_report.get("run_label"), slot_id), _text(target_report.get("topic_id"), slot_id), _text(target_report.get("status"), "done")
    target_name, pane_id, target_repo = _text(target_report.get("target") or target_report.get("session_id"), slot_id), _text(target_report.get("pane_id")), _text(target_report.get("target_repo"), "unspecified")
    session_url, blocked_reason, m1_prog = _text(target_report.get("session_url") or target_report.get("sessionUrl") or target_report.get("task_link")), _text(target_report.get("blocked_reason")), _text(target_report.get("m1_progress"), "—")
    vis_summary = strip_herdr_origin_comments(_text(target_report.get("visible_summary"), "—"))
    icon, label = ("✅", "M2 完成回传") if status in {"idle", "done"} else ("🚨", "M2 监督异常/阻塞告警")
    lines = [marker, f"### {icon} {label} · `{run_label}` (`{topic_id}` · `{plan_id}`)", f"- **状态 (`Status`)**: `{status}` (`quiescent={bool(target_report.get('quiescent'))}`)", f"- **会话 / 窗格 (`Session / Pane`)**: `{target_name}`" + (f" (`{pane_id}`)" if pane_id else ""), f"- **关联仓库 (`Target Repo`)**: `{target_repo}`"]
    if session_url:
        lines.append(f"- **Cindy M2 会话链接 (`Session URL`)**: {session_url}")
    if blocked_reason:
        lines.append(f"- **异常/阻塞原因 (`Blocked Reason`)**: `{blocked_reason}`")
    if m1_prog and m1_prog != "—":
        lines.append(f"- **M1 进度 (`M1 Progress`)**: {m1_prog}")
    lines.extend(["- **最新摘要 (`Summary`)**:", "```text", vis_summary[:1200], "```"])
    return "\n".join(lines)


def deliver_cindy_completion_report(plan: dict[str, Any], *, target_report: dict[str, Any] | None = None, apply_receipt: dict[str, Any] | None = None, watch_target: str = "", state_path: Path | None = None, explicit_message: str = "", source_cindy_session_id: str = "", source_cindy_device_id: str = "", source_cindy_workspace_kind: str = "", cindy_mcp_caller: Callable[..., dict[str, Any]] | None = None, mock_cindy_mcp: dict[str, Any] | None = None, runner: CommandRunner = _run_command) -> dict[str, Any]:
    """Deliver a completion or alert report to the verified source Cindy session with reconciliation and idempotence."""
    from .apply_engine import _with_locked_supervision_state

    plan_id, rep = _text(plan.get("plan_id"), "m2p-plan"), dict(target_report or {})
    if not rep:
        candidates = [dict(x) for x in (((apply_receipt or {}).get("receipts") or []) + (plan.get("targets") or [])) if isinstance(x, dict)]
        wf = _text(watch_target).casefold()
        rep = next((item for item in candidates if not wf or wf in {_text(item.get(k)).casefold() for k in ("slot_id", "run_label", "topic_id", "target", "target_repo")} - {""}), candidates[0] if candidates else {})

    slot_id, run_seq, terminal_status = _text(rep.get("slot_id") or rep.get("topic_id") or rep.get("target_repo") or watch_target, "m2-1"), int(rep.get("run_seq") or 1), _text(rep.get("status"), "done")
    if terminal_status in {"running", "working", "unknown"}:
        terminal_status = "done"

    existing_cb = next((c for c in (rep.get("cindy_callback"), (apply_receipt or {}).get("cindy_callback"), plan.get("cindy_callback")) if isinstance(c, dict)), {})
    cb_cfg = resolve_cindy_callback_config(source_cindy_session_id=source_cindy_session_id, source_cindy_device_id=source_cindy_device_id, source_cindy_workspace_kind=source_cindy_workspace_kind, existing_callback=existing_cb, plan_id=plan_id, slot_id=slot_id, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
    if not cb_cfg.get("configured"):
        return {"ok": True, "configured": False, "status": "unconfigured", "delivery_status": "unconfigured", "sent": False, "idempotent_skip": False, "reconciled": False, "delivered_confirmed": False, "processed_confirmed": False, "plan_id": plan_id, "slot_id": slot_id, "run_seq": run_seq, "terminal_status": terminal_status, "reason": _text(cb_cfg.get("reason"), "no_verified_source_cindy_session")}

    target_sid, source_dev_id, source_dev_name = _text(cb_cfg["source_session_id"]), _text(cb_cfg.get("source_device_id"), DEFAULT_CINDY_DEVICE_ID), _text(cb_cfg.get("source_device_name"), DEFAULT_CINDY_DEVICE_NAME)
    event_key, marker = f"{plan_id}:{slot_id}:r{run_seq}:{terminal_status}", f"<!-- M2-CINDY-REPORT:{plan_id}:{slot_id}:r{run_seq}:{terminal_status} -->"
    raw_msg = _text(explicit_message)
    report_with_marker = (raw_msg if marker in raw_msg else f"{marker}\n{raw_msg}") if raw_msg else _format_default_cindy_report(marker=marker, plan_id=plan_id, target_report=rep)
    message_sha256, current_ledger = hashlib.sha256(report_with_marker.encode("utf-8")).hexdigest(), {}
    if state_path and state_path.is_file():
        try:
            if isinstance(loaded_st := json.loads(state_path.read_text(encoding="utf-8")), dict) and isinstance(loaded_st.get("cindy_delivery_ledger"), dict):
                current_ledger = loaded_st["cindy_delivery_ledger"]
        except (OSError, ValueError):
            current_ledger = {}

    existing_entry = current_ledger.get(event_key) if isinstance(current_ledger.get(event_key), dict) else None
    attempts = int((existing_entry or {}).get("attempts") or 0)

    def _persist_entry(entry: dict[str, Any]) -> dict[str, Any]:
        if state_path is not None:
            def _mut(st: dict[str, Any]) -> dict[str, Any]:
                led = dict(st.get("cindy_delivery_ledger") or {}) if isinstance(st.get("cindy_delivery_ledger"), dict) else {}
                led[event_key] = dict(entry)
                st["cindy_delivery_ledger"] = led
                return st
            _with_locked_supervision_state(state_path, _mut)
        return entry

    if existing_entry:
        prev_status = _text(existing_entry.get("delivery_status"))
        if prev_status in {"accepted", "queued"}:
            return {**existing_entry, "ok": True, "configured": True, "event_key": event_key, "idempotent_skip": True, "sent": False}
        if prev_status == "unknown":
            rec_res = _reconcile_cindy_delivery(target_session_id=target_sid, marker=marker, event_key=event_key, message_text=_text(existing_entry.get("message"), report_with_marker), message_sha256=_text(existing_entry.get("message_sha256"), message_sha256), delivery_id=_text(existing_entry.get("delivery_id")), cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
            if rec_res.get("found"):
                return _persist_entry({**existing_entry, "ok": True, "configured": True, "event_key": event_key, "delivery_status": rec_res["delivery_status"], "status": rec_res["status"], "wake_kind": rec_res["wake_kind"], "delivery_state": rec_res["delivery_state"], "delivered_confirmed": bool(rec_res["delivered_confirmed"]), "processed_confirmed": bool(rec_res["processed_confirmed"]), "status_note": _text(rec_res.get("status_note")), "reconciled": True, "reconciled_via": _text(rec_res.get("reconciled_via")), "idempotent_skip": True, "sent": False, "retryable": False, "updated_at": _cst_now_iso()})
            if rec_res.get("keep_unknown"):
                return {**existing_entry, "ok": False, "configured": True, "event_key": event_key, "reconciled": False, "idempotent_skip": True, "sent": False}

    attempts += 1
    bridge = discover_cindy_mcp_bridge(runner=runner) if (cindy_mcp_caller is None and mock_cindy_mcp is None and not _text(os.environ.get("M2_MOCK_CINDY_MCP_JSON"))) else None
    base_entry: dict[str, Any] = {"configured": True, "event_key": event_key, "plan_id": plan_id, "slot_id": slot_id, "run_seq": run_seq, "terminal_status": terminal_status, "target_session_id": target_sid, "source_device_id": source_dev_id, "source_device_name": source_dev_name, "session_url": "", "delivery_id": None, "message_sha256": message_sha256, "attempts": attempts, "sent": False, "idempotent_skip": False, "reconciled": False}
    schema_res = _invoke_cindy_mcp("list_tools", "send_to_session", {}, bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
    if schema_res.get("ok") is False:
        err_code = _text(schema_res.get("errorCode"), "BRIDGE_UNAVAILABLE")
        return _persist_entry({**base_entry, "ok": False, "delivery_status": "failed", "status": "failed", "wake_kind": "", "delivery_state": "", "delivered_confirmed": False, "processed_confirmed": False, "retryable": err_code not in _NON_RETRYABLE_CINDY_ERRORS, "error_code": err_code, "error": _text(schema_res.get("message"), "list_tools(send_to_session) failed"), "updated_at": _cst_now_iso()})

    send_res = _invoke_cindy_mcp("call_tool", "send_to_session", {"target_session_id": target_sid, "message": report_with_marker}, bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
    if send_res.get("ok") is True:
        wake_kind, delivery_state = _text(send_res.get("wake_kind")).lower(), _text(send_res.get("delivery_state")).lower()
        is_queued = wake_kind in {"queued", "provisioning"} or delivery_state == "pending"
        processed_confirmed = (not is_queued) and (wake_kind in {"resumed", "already-active"})
        return _persist_entry({**base_entry, "ok": True, "schema_validated": True, "delivery_status": "queued" if is_queued else "accepted", "status": "queued" if is_queued else (wake_kind or "accepted"), "wake_kind": wake_kind or ("queued" if is_queued else "accepted"), "delivery_state": delivery_state or ("pending" if is_queued else "accepted"), "delivered_confirmed": True, "processed_confirmed": processed_confirmed, "status_note": "queued_in_target_session_not_yet_processed" if is_queued else ("delivered_and_woken" if processed_confirmed else "accepted_by_target_session"), "retryable": False, "target_session_id": _text(send_res.get("target_session_id"), target_sid), "session_url": _text(send_res.get("sessionUrl") or send_res.get("task_link")), "delivery_id": _text(send_res.get("delivery_id")) or None, "sent": True, "updated_at": _cst_now_iso()})

    err_code = _text(send_res.get("errorCode") or send_res.get("error_code"), "DELIVERY_FAILED")
    if err_code in {"DELIVERY_UNKNOWN", "CREATED_NOT_DELIVERED", "TRANSPORT_TIMEOUT"} or bool(send_res.get("transport_error")):
        probe_res = _reconcile_cindy_delivery(target_session_id=_text(send_res.get("target_session_id"), target_sid), marker=marker, event_key=event_key, message_text=report_with_marker, message_sha256=message_sha256, delivery_id=_text(send_res.get("delivery_id")), bridge=bridge, cindy_mcp_caller=cindy_mcp_caller, mock_cindy_mcp=mock_cindy_mcp, runner=runner)
        if probe_res.get("found"):
            return _persist_entry({**base_entry, "ok": True, "schema_validated": True, "delivery_status": probe_res["delivery_status"], "status": probe_res["status"], "wake_kind": probe_res["wake_kind"], "delivery_state": probe_res["delivery_state"], "delivered_confirmed": bool(probe_res["delivered_confirmed"]), "processed_confirmed": bool(probe_res["processed_confirmed"]), "status_note": _text(probe_res.get("status_note")), "retryable": False, "target_session_id": _text(send_res.get("target_session_id"), target_sid), "session_url": _text(probe_res.get("session_url") or send_res.get("sessionUrl") or send_res.get("task_link")), "delivery_id": _text(probe_res.get("delivery_id") or send_res.get("delivery_id")) or None, "sent": True, "reconciled": True, "reconciled_via": _text(probe_res.get("reconciled_via")), "updated_at": _cst_now_iso()})
        return _persist_entry({**base_entry, "ok": False, "schema_validated": True, "delivery_status": "unknown", "status": "unknown", "wake_kind": "unknown", "delivery_state": "unknown", "delivered_confirmed": False, "processed_confirmed": False, "status_note": "delivery_unknown_reconcile_before_resend", "retryable": True, "error_code": err_code, "error": _text(send_res.get("message") or send_res.get("error"), err_code), "target_session_id": _text(send_res.get("target_session_id"), target_sid), "session_url": _text(send_res.get("sessionUrl") or send_res.get("task_link")), "delivery_id": _text(send_res.get("delivery_id")) or None, "message": report_with_marker, "updated_at": _cst_now_iso()})

    return _persist_entry({**base_entry, "ok": False, "schema_validated": True, "delivery_status": "failed", "status": "failed", "wake_kind": "", "delivery_state": "", "delivered_confirmed": False, "processed_confirmed": False, "status_note": f"delivery_failed:{err_code}", "retryable": err_code not in _NON_RETRYABLE_CINDY_ERRORS, "error_code": err_code, "error": _text(send_res.get("message") or send_res.get("error"), err_code), "updated_at": _cst_now_iso()})
