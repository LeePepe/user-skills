from __future__ import annotations

from . import base as _base
globals().update({k: v for k, v in vars(_base).items() if not k.startswith("__")})

def _turn_number(event: dict[str, Any], fallback: int) -> int:
    value = _field(event, "turn", "turnIndex", "turn_index", "turnNumber")
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _explicit_turn_number(event: dict[str, Any]) -> int | None:
    value = _field(event, "turn", "turnIndex", "turn_index", "turnNumber")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _session_turn_positions(seq: list[dict[str, Any]]) -> tuple[list[int], int]:
    """Map raw events to conversational turns without counting transport noise."""
    has_turn_start = any(_event_type(event) == "assistant.turn_start" for event in seq)
    has_assistant_boundary = any(
        _event_type(event) in {"assistant.turn_start", "assistant.message", "assistant.turn", "assistant.response"}
        for event in seq
    )
    positions: list[int] = []
    current_turn = 0
    for event in seq:
        explicit_turn = _explicit_turn_number(event)
        if explicit_turn is not None:
            current_turn = max(current_turn, explicit_turn)
            positions.append(explicit_turn)
            continue
        event_type = _event_type(event)
        if event_type == "assistant.turn_start" or (
            not has_turn_start and event_type in {"assistant.message", "assistant.turn", "assistant.response"}
        ):
            current_turn += 1
        positions.append(max(1, current_turn))
    if not has_assistant_boundary and not any(_explicit_turn_number(event) is not None for event in seq):
        positions = list(range(1, len(seq) + 1))
    return positions, max(positions, default=0)


def _duration_seconds(seq: list[dict[str, Any]]) -> float:
    times = [_parse_time(e.get("timestamp") or _field(e, "timestamp", "createdAt")) for e in seq]
    valid = [x for x in times if x]
    return (max(valid) - min(valid)).total_seconds() if len(valid) > 1 else 0.0


def _event_stamp(event: Mapping[str, Any]) -> datetime | None:
    for key in ("timestamp", "ts", "started_at", "startedAt", "completed_at", "completedAt"):
        value = event.get(key) if isinstance(event, dict) else None
        parsed = _parse_time(value)
        if parsed:
            return parsed
    for key in ("timestamp", "ts", "started_at", "startedAt", "completed_at", "completedAt"):
        parsed = _parse_time(_field(dict(event), key))
        if parsed:
            return parsed
    return None


def _queue_tasks(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read explicit queue tasks, with a small ledger fallback for old handoffs."""
    path = record.get("path")
    queue_path = Path(path) / "queue.json" if path else None
    payload: Any = None
    if queue_path and queue_path.is_file() and _external_path_safe(queue_path):
        try:
            payload = json.loads(queue_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
    raw_tasks = payload.get("tasks", payload.get("queue", payload)) if isinstance(payload, dict) else payload
    if isinstance(raw_tasks, dict):
        raw_tasks = list(raw_tasks.values())
    if not isinstance(raw_tasks, list):
        raw_tasks = []
    tasks: list[dict[str, Any]] = []
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        deps = item.get("depends_on", item.get("dependsOn", item.get("dependencies", [])))
        paths = item.get("paths", item.get("owned_paths", item.get("ownedPaths", item.get("path", []))))
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, list):
            paths = []
        tasks.append({"depends_on": deps, "paths": [str(x) for x in paths if str(x).strip()], "raw": item})
    if len(tasks) >= 2:
        return tasks
    ledger = str(record.get("ledger", ""))
    blocks = re.split(r"(?m)(?=^\s*(?:[-*]\s*)?(?:task|item)\b)", ledger)
    for block in blocks:
        dep = re.search(r"depends[_ ]on\s*:\s*(\[\s*\]|null|none)", block, re.I)
        path_match = re.search(r"(?:owned[_ ]paths?|paths?|path)\s*:\s*([^\n]+)", block, re.I)
        if dep and path_match:
            raw = {key: value for key, value in re.findall(
                r"(started_at|startedAt|completed_at|completedAt|timestamp)\s*:\s*([^\n]+)", block, re.I
            )}
            paths = [part.strip(" `[]'\"") for part in path_match.group(1).split(",") if part.strip(" `[]'\"")]
            tasks.append({"depends_on": [], "paths": paths, "raw": raw})
    return tasks


def _serial_independent_tasks(record: Mapping[str, Any], seq: list[dict[str, Any]],
                              tasks: list[dict[str, Any]] | None = None,
                              event_blobs: list[tuple[dict[str, Any], str]] | None = None) -> int:
    tasks = [task for task in (tasks if tasks is not None else _queue_tasks(record)) if not task["depends_on"] and task["paths"]]
    if len(tasks) < 2:
        return 0
    spans: list[tuple[datetime, datetime, set[str]]] = []
    needs_events = any(not any(_parse_time(task["raw"].get(key)) for key in ("timestamp", "started_at", "startedAt", "completed_at", "completedAt")) for task in tasks)
    if needs_events and event_blobs is None:
        event_blobs = [(event, _event_blob(event)) for event in seq]
    for task in tasks:
        raw = task["raw"]
        stamps = [_parse_time(raw.get(key)) for key in ("timestamp", "started_at", "startedAt", "completed_at", "completedAt")]
        stamps = [stamp for stamp in stamps if stamp]
        path_tokens = {path.lower() for path in task["paths"]}
        path_tokens.update(Path(path).name.lower() for path in task["paths"])
        if not stamps and event_blobs is not None:
            matched = [event for event, blob in event_blobs if any(token and token in blob for token in path_tokens)]
            stamps.extend(stamp for stamp in (_event_stamp(event) for event in matched) if stamp)
        if not stamps:
            return 0
        spans.append((min(stamps), max(stamps), path_tokens))
    spans.sort(key=lambda span: span[0])
    chain = 1
    best = 1
    for previous, current in zip(spans, spans[1:]):
        disjoint = previous[2].isdisjoint(current[2])
        if disjoint and previous[1] < current[0]:
            chain += 1
            best = max(best, chain)
        else:
            chain = 1
    return best if best >= 2 else 0


def _reasoning_text(event: dict[str, Any]) -> str:
    value = _field(event, "reasoningText", "reasoning_text", "reasoning")
    if isinstance(value, str):
        return value
    trace = _field(event, "copilot_trace", "copilotTrace", "trace")
    if isinstance(trace, dict):
        for key in ("reasoningText", "reasoning_text", "reasoning", "text"):
            if isinstance(trace.get(key), str):
                return trace[key]
    return ""


def _output_tokens(event: dict[str, Any]) -> int | None:
    value = _field(event, "outputTokens", "output_tokens", "usageOutputTokens")
    if value is None:
        usage = _field(event, "usage")
        if isinstance(usage, dict):
            value = usage.get("outputTokens", usage.get("output_tokens"))
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _mechanical_tool_sequence(associated: list[dict[str, Any]]) -> bool:
    if not associated:
        return False
    mechanical = re.compile(r"(?:read_bash(?:\s*\(|\b)|\b(?:ls|find|sleep)\b|git\s+status\b|herdr\s+(?:pane\s+read|agent\s+list)|gh\s+pr\s+view)", re.I)
    for tool in associated:
        name = _tool_name(tool)
        command = _command(tool)
        if name in {"view", "read", "cat", "edit", "create", "apply_patch", "write", "patch"}:
            return False
        if name not in {"read_bash", "bash", "shell", "terminal"} and not mechanical.search(command):
            return False
        if name in {"bash", "shell", "terminal"} and not mechanical.search(command):
            return False
    return True


def _is_hzn5_mechanical_turn(event: dict[str, Any], associated: list[dict[str, Any]]) -> tuple[bool, int, int | None]:
    reasoning = _reasoning_text(event)
    tokens = _output_tokens(event)
    shallow = len(reasoning) < 250 and (tokens is None or tokens < 120)
    if not shallow:
        return False, len(reasoning), tokens
    if associated:
        return _mechanical_tool_sequence(associated), len(reasoning), tokens
    # Preserve the legacy fixture contract while requiring a status/read-like turn.
    content = _text(_field(event, "content", "assistantContent", "message"))
    legacy_low = (tokens is None and len(content) < 300) or (tokens is not None and tokens < 80)
    return bool(legacy_low and re.search(r"\b(?:read|status|list|poll|check)\b", content, re.I)), len(reasoning), tokens


_HZN3_MUTATION_TOOLS = {"edit", "create", "apply_patch", "write", "patch"}
_HZN3_PATCH_PATH_RE = re.compile(r"^\*\*\*\s*(?:Update|Add|Delete)\s+File:\s*([^\n]+)", re.M)


def _hzn3_extract_paths(event: dict[str, Any]) -> list[str]:
    args = _arguments(event)
    candidates = [
        args.get("path"),
        args.get("file"),
        _field(event, "path", "file"),
    ]
    paths = [str(value).strip() for value in candidates if str(value or "").strip()]
    if paths:
        return paths
    blobs = [
        _command(event),
        _text(args.get("patch")),
        _text(args.get("diff")),
        _text(args.get("input")),
        _text(_field(event, "patch", "diff", "input")),
    ]
    extracted = [match.strip() for blob in blobs for match in _HZN3_PATCH_PATH_RE.findall(blob or "") if match.strip()]
    unique: list[str] = []
    seen: set[str] = set()
    for path in extracted:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def _hzn3_is_handoff_artifact(path: str) -> bool:
    normalized = str(path or "").strip().replace("\\", "/").lower()
    return bool(
        re.search(r"(?:^|/)handoff/", normalized)
        or re.search(r"(?:^|/)(?:ledger|spec|design)\.md$", normalized)
        or re.search(r"(?:^|/)briefs/[^/]+\.md$", normalized)
        or re.search(r"(?:^|/)receipts/[^/]+\.md$", normalized)
        or re.search(r"(?:^|/)queue\.json$", normalized)
    )


def _hzn3_is_targeted_verify(command: str) -> bool:
    return bool(
        re.search(r"\bunittest\b.*(?:\bdiscover\b.*-p\s+|scripts/test_|[A-Za-z0-9_.-]*test_)", command, re.I)
        or re.search(r"\bpytest\b\s+\S+", command, re.I)
        or re.search(r"\bswift\s+test\b.*--filter\b", command, re.I)
        or re.search(r"skill_contract\.py\s+(?:audit|eval)\b.*(?:--skill|--skills|--drawer)\b", command, re.I)
    )


def _hzn3_is_full_verify(command: str) -> bool:
    if re.search(r"(?:^|\s|\./)scripts/verify(?:\s|$)", command, re.I):
        return True
    if re.search(r"\bxcodebuild\b", command, re.I):
        return True
    if re.search(r"skill_contract\.py\s+(?:audit|eval)\b", command, re.I):
        if re.search(r"--all\b", command, re.I):
            return True
        if not re.search(r"--(?:skill|skills|drawer)\b", command, re.I):
            return True
    return False


def _hzn3_upstream_skill(seq: list[dict[str, Any]], top_path: str) -> str:
    match = re.search(r"(?:^|/)skills/([a-z0-9][a-z0-9_-]*)/", top_path.replace("\\", "/"), re.I)
    if match:
        candidate = match.group(1).lower()
        if is_valid_skill_slug(candidate, require_repo_dir=True):
            return candidate
    for event in seq:
        candidate = _event_skill(event)
        if candidate and is_valid_skill_slug(candidate, require_repo_dir=True):
            return candidate
    return "team-lead"


_HZN1_FILE_RE = re.compile(r"[A-Za-z0-9_.-]+\.(?:py|sh|swift|ts|tsx|js|json|ya?ml|md|sql|toml)\b", re.I)
_HZN1_SKILL_MOUNT_RE = re.compile(r"(?:^|/)skills/[a-z0-9][a-z0-9_-]*/skill\.md$", re.I)


def _hzn1_raw_path(event: dict[str, Any]) -> str:
    args = _arguments(event)
    return str(args.get("path") or args.get("file") or _field(event, "path", "file") or "")


def _hzn1_shell_id(event: dict[str, Any]) -> str:
    args = _arguments(event)
    value = str(args.get("shellId") or _field(event, "shellId") or "").strip()
    if value:
        return value
    match = re.search(r"<shellId:\s*([A-Za-z0-9_-]+)", _result_content(event), re.I)
    return match.group(1) if match else ""


def _hzn1_is_l0_skill_mount(event: dict[str, Any], size: int) -> bool:
    event_type = _event_type(event)
    tool_name = _tool_name(event)
    if event_type in {"skill.invoked", "skill.context_delivered_ref"} or tool_name == "skill":
        return True
    if is_valid_skill_slug(tool_name, require_repo_dir=True):
        return True
    normalized = _hzn1_raw_path(event).replace("\\", "/").lower()
    if not _HZN1_SKILL_MOUNT_RE.search(normalized):
        return False
    prefix = normalized.rsplit("/skills/", 1)[0]
    if re.search(r"/(?:\.copilot|\.agents|\.github)$", prefix):
        return True
    return size <= 16_384


def _hzn1_add_anchor(anchors: set[str], value: str, *, allow_short: bool = False) -> None:
    token = str(value or "").strip().lower()
    if token and (allow_short or len(token) >= 4 or "." in token):
        anchors.add(token)


def _hzn1_anchor_tokens(event: dict[str, Any]) -> tuple[set[str], set[str]]:
    anchors: set[str] = set()
    shell_ids: set[str] = set()
    _hzn1_add_anchor(anchors, _tool_call_id(event))
    raw_path = _hzn1_raw_path(event)
    if raw_path:
        _hzn1_add_anchor(anchors, Path(raw_path).name)
    command = _command(event)
    for match in _HZN1_FILE_RE.findall(command):
        _hzn1_add_anchor(anchors, match)
    shell_id = _hzn1_shell_id(event)
    if shell_id:
        shell_ids.add(shell_id.lower())
    if _tool_name(event) in {"grep", "rg", "glob"}:
        pattern = str(_arguments(event).get("pattern") or "")
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.-]{4,}", pattern):
            _hzn1_add_anchor(anchors, token)
        for match in _HZN1_FILE_RE.findall(_result_content(event))[:15]:
            _hzn1_add_anchor(anchors, match)
    return anchors, shell_ids


def _hzn1_reference_text(event: dict[str, Any]) -> str:
    return " ".join((
        _event_blob(event),
        _command(event),
        _hzn1_raw_path(event),
        _text(_arguments(event)),
        _result_content(event),
    )).lower()


def _hzn1_referenced_later(seq: list[dict[str, Any]], event_index: int, event: dict[str, Any]) -> bool:
    anchors, shell_ids = _hzn1_anchor_tokens(event)
    if _tool_name(event) == "read_bash" and shell_ids:
        for prior in reversed(seq[:event_index]):
            if _tool_name(prior) in {"bash", "shell", "terminal"} and _hzn1_shell_id(prior).lower() in shell_ids:
                prior_anchors, _ = _hzn1_anchor_tokens(prior)
                anchors.update(prior_anchors)
                break
    for later in seq[event_index + 1:]:
        later_shell_ids = {shell_id.lower() for shell_id in _hzn1_shell_id(later).split() if shell_id}
        if shell_ids & later_shell_ids and _tool_name(later) in {"read_bash", "stop_bash"}:
            return True
        later_text = _hzn1_reference_text(later)
        if any(anchor in later_text for anchor in anchors):
            return True
    return False


def _hzn1_originating_command(seq: list[dict[str, Any]], event_index: int, event: dict[str, Any]) -> str:
    shell_id = _hzn1_shell_id(event)
    if not shell_id or _tool_name(event) != "read_bash":
        return ""
    for prior in reversed(seq[:event_index]):
        if _tool_name(prior) in {"bash", "shell", "terminal"} and _hzn1_shell_id(prior).lower() == shell_id.lower():
            return _command(prior)
    return ""


def _hzn1_upstream_skill(seq: list[dict[str, Any]], event: dict[str, Any], originating_cmd: str = "") -> str:
    candidates = " ".join((
        _command(event),
        originating_cmd,
        _hzn1_raw_path(event),
        _text(_arguments(event)),
    ))
    for match in re.finditer(r"(?:^|[/\s])skills/([a-z0-9][a-z0-9_-]*)/", candidates, re.I):
        candidate = match.group(1).lower()
        if is_valid_skill_slug(candidate, require_repo_dir=True):
            return candidate
    for candidate in (_event_skill(item) for item in seq):
        if candidate and is_valid_skill_slug(candidate, require_repo_dir=True):
            return candidate
    return "team-lead"


def _horizon_profile(events: list[dict[str, Any]], handoffs: list[dict[str, Any]], *, min_turns: int = 40,
                     min_duration_min: float = 15.0,
                     eligible_sessions: set[str] | None = None) -> list[dict[str, Any]]:
    """Profile bounded long sessions selected by the outcome-first gate."""
    rows: list[dict[str, Any]] = []
    handoff_tasks = [(record, _queue_tasks(record)) for record in handoffs]
    for sid, seq in _session_groups(events).items():
        if eligible_sessions is not None and sid not in eligible_sessions:
            continue
        turn_positions, turns = _session_turn_positions(seq)
        duration = _duration_seconds(seq)
        if turns < min_turns and duration < min_duration_min * 60:
            continue
        tools = _tool_events(seq)
        assistant = [(i, e) for i, e in enumerate(seq) if _event_type(e) in {"assistant.message", "assistant.turn", "assistant.response"}]
        # HZN1 counts heavy unreferenced outputs, while retaining byte-turns as evidence.
        hits_by_skill: dict[str, tuple[int, int]] = {}
        for event_index, event in enumerate(seq):
            if not (_tool_name(event) or _event_type(event).startswith("tool.")):
                continue
            size = len(_result_content(event).encode("utf-8"))
            event_turn = turn_positions[event_index]
            remaining = max(0, turns - event_turn)
            if size < 8192 or remaining < 10 or size * remaining < 250_000:
                continue
            if _hzn1_is_l0_skill_mount(event, size) or _hzn1_referenced_later(seq, event_index, event):
                continue
            upstream_skill = _hzn1_upstream_skill(seq, event, _hzn1_originating_command(seq, event_index, event))
            heavy_hits, carry_byte_turns = hits_by_skill.get(upstream_skill, (0, 0))
            hits_by_skill[upstream_skill] = (heavy_hits + 1, carry_byte_turns + size * remaining)
        for upstream_skill, (heavy_hits, carry_byte_turns) in hits_by_skill.items():
            rows.append(_observation("HZN1_context_carry_tax", "horizon", heavy_hits,
                                     [f"{sid}: carry_byte_turns={carry_byte_turns}; heavy_outputs={heavy_hits}; offload to Explorer or --summary"],
                                     skill=upstream_skill, session_ids=[sid]))
        # HZN2 wakeup lag and explicit queue/ledger parallelism evidence.
        lags = []
        for index, event in enumerate(seq):
            if _event_type(event) not in {"subagent.completed", "evt=done", "receipt.written"} and "EVT=DONE" not in _text(event):
                continue
            stamp = _event_stamp(event)
            nxt = next((e for e in seq[index + 1:] if _event_type(e) in {"assistant.message", "assistant.turn", "assistant.response", "user.message"}), None)
            next_stamp = _event_stamp(nxt) if nxt else None
            if stamp and next_stamp and (next_stamp - stamp).total_seconds() > 180:
                lags.append(int((next_stamp - stamp).total_seconds()))
        event_blobs = None
        serial = 0
        for record, tasks in handoff_tasks:
            if len(tasks) < 2:
                continue
            serial = max(serial, _serial_independent_tasks(record, seq, tasks, event_blobs))
            if event_blobs is None and any(not any(_parse_time(task["raw"].get(key)) for key in ("timestamp", "started_at", "startedAt", "completed_at", "completedAt")) for task in tasks):
                event_blobs = [(event, _event_blob(event)) for event in seq]
        if lags or serial >= 2:
            rows.append(_observation("HZN2_wakeup_lag_and_missed_parallelism", "horizon", len(lags) + serial,
                                     [f"{sid}: wakeup_lag_sec={max(lags, default=0)}, missed_parallel_tasks={serial}"], skill="m2-dispatcher", session_ids=[sid]))
        # HZN3: edit churn and expensive verification before the end.
        path_counts: Counter[str] = Counter()
        mutation_indexes: list[int] = []
        targeted_indexes: list[int] = []
        full_verify_events: list[dict[str, Any]] = []
        heavy_full_count = 0
        unverified_streak: Counter[str] = Counter()
        max_unverified_churn = 0
        for index, event in enumerate(tools):
            name = _tool_name(event)
            if name in _HZN3_MUTATION_TOOLS:
                extracted_paths = [path for path in _hzn3_extract_paths(event) if path]
                code_paths = [path for path in extracted_paths if not _hzn3_is_handoff_artifact(path)]
                if code_paths:
                    mutation_indexes.append(index)
                    for path in code_paths:
                        path_counts[path] += 1
                        unverified_streak[path] += 1
                        max_unverified_churn = max(max_unverified_churn, unverified_streak[path])
            command = _command(event)
            if _hzn3_is_full_verify(command):
                raw_duration = _field(event, "durationMs", "duration_ms", "elapsedMs")
                try:
                    seconds = float(raw_duration or 0) / 1000
                except (TypeError, ValueError):
                    seconds = 0.0
                heavy = seconds >= 15
                if heavy:
                    heavy_full_count += 1
                full_verify_events.append({"index": index, "heavy": heavy})
            elif _hzn3_is_targeted_verify(command):
                targeted_indexes.append(index)
                unverified_streak.clear()
        churn = max(path_counts.values(), default=0)
        targeted_verifies = len(targeted_indexes)
        first_targeted_index = min(targeted_indexes) if targeted_indexes else None
        full_verify_total = len(full_verify_events)
        premature_full_verify = 0
        for item in full_verify_events:
            index = int(item["index"])
            before_any_targeted = first_targeted_index is None or index < first_targeted_index
            any_edits_after = any(mut > index for mut in mutation_indexes)
            heavy = bool(item["heavy"])
            heavy_bad = heavy and (heavy_full_count >= 3 or any_edits_after)
            mid_flight = any_edits_after or full_verify_total >= 3 or (before_any_targeted and full_verify_total >= 2)
            if heavy_bad or mid_flight:
                premature_full_verify += 1
        progressive_targeted = (
            premature_full_verify == 0
            and targeted_verifies >= 1
            and churn > 0
            and churn < 8
            and max_unverified_churn < 4
        )
        actionable = (
            premature_full_verify >= 1
            or (churn >= 4 and targeted_verifies == 0)
            or max_unverified_churn >= 4
            or churn >= 8
            or heavy_full_count >= 3
        )
        if actionable and not progressive_targeted:
            top_path = max(path_counts.items(), key=lambda item: item[1])[0] if path_counts else ""
            upstream_skill = _hzn3_upstream_skill(seq, top_path)
            rows.append(_observation("HZN3_rework_detour_and_premature_full_verify", "horizon", churn + premature_full_verify,
                                     [f"{sid}: edit_churn={churn}, targeted_verifies={targeted_verifies}, premature_full_verify={premature_full_verify}, heavy_full_verify={heavy_full_count}"],
                                     skill=upstream_skill, session_ids=[sid]))
        # HZN4 compares late failures and empty turns with no tool calls to early turns.
        late_indices = [index for index, event in enumerate(seq) if turn_positions[index] > 40]
        early = [event for index, event in enumerate(seq) if turn_positions[index] <= 25]
        late = [seq[index] for index in late_indices]
        def failure_rate(items: list[dict[str, Any]]) -> float:
            calls = [e for e in items if _event_type(e).startswith("tool.") or _tool_name(e)]
            return sum(_exit_code(e) not in (None, 0) for e in calls) / max(1, len(calls))
        def empty_rate(items: list[dict[str, Any]]) -> float:
            turns_here = [e for e in items if _event_type(e) in {"assistant.message", "assistant.turn", "assistant.response"}]
            empty = 0
            for event in turns_here:
                calls = _field(event, "toolCalls", "tool_calls", "tools")
                has_calls = isinstance(calls, (list, dict)) and bool(calls)
                empty += int(not _text(_field(event, "content", "assistantContent")) and not has_calls)
            return empty / max(1, len(turns_here))
        early_rate = failure_rate(early) + empty_rate(early)
        late_rate = failure_rate(late) + empty_rate(late)
        if late and late_rate >= max(0.01, early_rate * 2):
            inflection = min((turn_positions[index] for index in late_indices), default=41)
            rows.append(_observation("HZN4_context_fatigue_inflection", "horizon", 1,
                                     [f"{sid}: early_rate={early_rate:.2f}, late_rate={late_rate:.2f}, inflection_turn={inflection}"], skill="team-lead", session_ids=[sid]))
        # HZN5 only counts shallow steering turns doing repetitive mechanical work.
        span = best = 0
        shallow_evidence: list[str] = []
        for event_index, event in assistant:
            model = str(_field(event, "selectedModel", "model", "usageModel") or "").lower()
            next_assistant = next((idx for idx, _ in assistant if idx > event_index), len(seq))
            associated = seq[event_index + 1:next_assistant]
            read_only = not any(_tool_name(item) in {"edit", "create", "apply_patch", "write", "patch"} or re.search(r"\b(?:rm|mv|cp|git\s+(?:commit|push|reset))\b", _command(item), re.I) for item in associated)
            mechanical, reasoning_chars, output_tokens = _is_hzn5_mechanical_turn(event, associated)
            if "group/steering" in model and read_only and mechanical:
                span += 1
                best = max(best, span)
                shallow_evidence.append(f"turn={turn_positions[event_index]} reasoning_chars={reasoning_chars} output_tokens={output_tokens}")
            else:
                span = 0
        if best >= 5:
            rows.append(_observation("HZN5_steering_overkill_mechanical_span", "horizon", best,
                                     [f"{sid}: steering mechanical span={best}; " + "; ".join(shallow_evidence[:2]) + "; route mechanical or crystallize L0"], skill="team-lead", session_ids=[sid]))
    return rows
