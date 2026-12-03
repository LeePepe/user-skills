from __future__ import annotations

from ._imports import *

def load_domain_map(path: str | Path | None = None) -> dict[str, Any]:
    """Load and flatten the checked-in topic map without mutating it."""
    map_path = Path(path).expanduser() if path else DEFAULT_DOMAIN_MAP_PATH
    try:
        value = json.loads(map_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RouterError(f"unable to load domain map {map_path}: {error}") from error
    if not isinstance(value, dict) or not isinstance(value.get("groups"), list):
        raise RouterError(f"invalid domain map {map_path}: expected groups")
    topics: list[dict[str, Any]] = []
    for group in value["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("topics"), list):
            continue
        for topic in group["topics"]:
            if not isinstance(topic, dict) or not _text(topic.get("topic_id")):
                continue
            item = dict(topic)
            item.setdefault("group", group.get("group", "unclassified"))
            item.setdefault("title", item["topic_id"])
            item["cwd"] = _expand_cwd(item.get("cwd"))
            item["target_repo"] = _text(item.get("target_repo")) or _repo_from(item)
            item.setdefault("keywords", [])
            item.setdefault("aliases", [])
            item["space"] = _text(item.get("space")) or item["target_repo"]
            item["space_aliases"] = list(item.get("space_aliases") or [])
            topics.append(item)
    if len(topics) < 23:
        raise RouterError(f"invalid domain map {map_path}: expected at least 23 topics, found {len(topics)}")
    return {"schema_version": value.get("schema_version", 1), "groups": value["groups"], "topics": topics, "path": str(map_path)}

def _topic_by_id(domain_map: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {topic["topic_id"]: topic for topic in domain_map.get("topics", [])}

def _topic_text(topic: dict[str, Any]) -> str:
    values = [topic.get("topic_id"), topic.get("title"), topic.get("target_repo"), topic.get("cwd")]
    values.extend(topic.get("keywords") or [])
    values.extend(topic.get("aliases") or [])
    return " ".join(_text(value) for value in values if _text(value)).casefold()

def _topic_match_score(text: str, topic: dict[str, Any]) -> int:
    haystack = text.casefold()
    score = 0
    for value in [topic.get("topic_id"), topic.get("title"), topic.get("target_repo"), *(topic.get("keywords") or []), *(topic.get("aliases") or [])]:
        candidate = _text(value).casefold()
        if candidate and candidate in haystack:
            score += 4 if candidate == _text(topic.get("target_repo")).casefold() else 2
    return score

def infer_session_topic_and_space(session: dict[str, Any], domain_map: dict[str, Any] | None) -> dict[str, Any]:
    """Infer a cached session's topic and canonical Space without repo-only guesses."""
    result = dict(session)
    topics = list((domain_map or {}).get("topics", []))
    if not topics:
        return result
    by_id = _topic_by_id(domain_map or {})
    topic_id = _text(result.get("topic_id") or result.get("topicId"))
    topic = by_id.get(topic_id)
    if topic is not None:
        result["topic_id"] = topic["topic_id"]
        if not _text(result.get("workspace_label") or result.get("workspaceLabel")):
            result["workspace_label"] = _text(topic.get("space"))
        return result

    label = _normalise_hint(result.get("workspace_label") or result.get("workspaceLabel"))
    if label:
        label_matches = [
            item for item in topics
            if label in {_normalise_hint(item.get("space")), *(_normalise_hint(alias) for alias in item.get("space_aliases") or [])}
        ]
        if len(label_matches) == 1:
            topic = label_matches[0]

    if topic is None:
        identity = " ".join(_text(result.get(key)) for key in (
            "session_id", "sessionId", "herdr_target", "herdrTarget", "name", "title"
        )).casefold()
        slug_matches = [item for item in topics if _text(item.get("topic_id")) and _normalise_hint(item["topic_id"]).replace(" ", "-") in identity.replace(" ", "-")]
        if len(slug_matches) == 1:
            topic = slug_matches[0]

    if topic is None:
        search_text = " ".join(_text(result.get(key)) for key in ("title", "summary", "herdr_target", "session_id"))
        scored: list[tuple[int, dict[str, Any]]] = []
        generic_terms = {"m2", "app", "agent", "copilot", "workflow", "linear", "session", "dsh"}
        for item in topics:
            score = 0
            for value in (item.get("title"), *(item.get("keywords") or []), *(item.get("aliases") or [])):
                candidate = _normalise_hint(value)
                if candidate in generic_terms or len(candidate) < 4:
                    continue
                if candidate and candidate in _normalise_hint(search_text):
                    score += 2 if candidate == _normalise_hint(item.get("title")) else 1
            if score > 0:
                scored.append((score, item))
        if scored:
            best = max(score for score, _ in scored)
            winners = [item for score, item in scored if score == best]
            if len(winners) == 1:
                topic = winners[0]

    if topic is not None:
        result["topic_id"] = topic["topic_id"]
        if not _text(result.get("workspace_label") or result.get("workspaceLabel")):
            result["workspace_label"] = _text(topic.get("space"))
    return result

def _normalise_hint(value: Any) -> str:
    return re.sub(r"[-_\s]+", " ", _text(value)).strip().casefold()

def _target_hint_values(target: dict[str, Any]) -> list[str]:
    keys = (
        "topic_id",
        "domain_key",
        "domain",
        "topic",
        "space_name",
        "space",
        "skill",
        "skill_name",
        "name",
        "target_repo",
        "title",
        "instruction",
        "instructions",
        "prompt",
        "detail",
        "details",
        "body",
        "sub_prompt",
        "rag_context_hint",
    )
    return [_text(target.get(key)) for key in keys if _text(target.get(key))]

def _topic_exact_match(topics: list[dict[str, Any]], values: list[str]) -> dict[str, Any] | None:
    wanted = {_normalise_hint(value) for value in values if _normalise_hint(value)}
    matches = []
    for topic in topics:
        candidates = [topic.get("space"), *(topic.get("space_aliases") or [])]
        if any(_normalise_hint(value) in wanted for value in candidates):
            matches.append(topic)
    return matches[0] if len(matches) == 1 else None

def _topic_keyword_match(topics: list[dict[str, Any]], values: list[str]) -> dict[str, Any] | None:
    wanted = {_normalise_hint(value) for value in values if _normalise_hint(value)}
    matches = []
    for topic in topics:
        candidates = [topic.get("title"), *(topic.get("keywords") or []), *(topic.get("aliases") or [])]
        if any(_normalise_hint(value) in wanted for value in candidates):
            matches.append(topic)
    return matches[0] if len(matches) == 1 else None

def _topic_has_explicit_hint(target: dict[str, Any], topic: dict[str, Any] | None, domain_map: dict[str, Any]) -> bool:
    if not topic:
        return False
    values = [
        _text(target.get(key))
        for key in ("topic_id", "domain_key", "domain", "topic", "space_name", "space", "skill", "skill_name", "name")
        if _text(target.get(key))
    ]
    topic_values = [
        topic.get("topic_id"),
        topic.get("title"),
        topic.get("space"),
        *(topic.get("space_aliases") or []),
        *(topic.get("keywords") or []),
        *(topic.get("aliases") or []),
    ]
    wanted = {_normalise_hint(value) for value in values}
    if any(_normalise_hint(value) in wanted for value in topic_values):
        return True
    repo = _normalise_hint(target.get("target_repo"))
    if not repo or repo != _normalise_hint(topic.get("target_repo")):
        return False
    return sum(_normalise_hint(item.get("target_repo")) == repo for item in domain_map.get("topics", [])) == 1

def _topic_for_target(target: dict[str, Any], message: str, domain_map: dict[str, Any], jev: dict[str, Any]) -> dict[str, Any] | None:
    by_id = _topic_by_id(domain_map)
    topics = list(domain_map.get("topics", []))
    explicit_hints = [
        _text(target.get(key))
        for key in ("topic_id", "domain_key", "domain", "topic", "space_name", "space", "skill", "skill_name", "name")
        if _text(target.get(key))
    ]
    hints = _target_hint_values(target)
    normalised_ids = {_normalise_hint(topic_id): topic_id for topic_id in by_id}
    for hint in explicit_hints:
        topic_id = normalised_ids.get(_normalise_hint(hint))
        if topic_id:
            return by_id[topic_id]
    explicit_space = _topic_exact_match(topics, explicit_hints)
    if explicit_space:
        return explicit_space
    explicit_keyword = _topic_keyword_match(topics, explicit_hints)
    if explicit_keyword:
        return explicit_keyword
    primary = jev.get("primary_topic")
    if isinstance(primary, dict):
        primary = primary.get("choice")
    primary_id = normalised_ids.get(_normalise_hint(primary))
    if len(jev.get("targets", [])) <= 1 and primary_id:
        return by_id[primary_id]
    repo = _clean_target_name(target.get("target_repo"))
    repo_topics = [topic for topic in topics if repo and _clean_target_name(topic.get("target_repo")).casefold() == repo.casefold()]
    if len(repo_topics) == 1:
        return repo_topics[0]
    pool = repo_topics if repo_topics else topics
    target_text = " ".join(hints)
    text = target_text if len(jev.get("targets", [])) > 1 else (target_text + " " + message)
    scored = sorted(((_topic_match_score(text, topic), topic) for topic in pool), key=lambda item: item[0], reverse=True)
    if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return None

def _new_topic_id(target: dict[str, Any], message: str) -> str:
    explicit = _clean_target_name(target.get("topic_id"))
    if explicit and explicit not in {NEW_UNMAPPED_DOMAIN}:
        return explicit
    repo_seed = _clean_target_name(target.get("target_repo"))
    seed = repo_seed or _clean_target_name(message.split()[0] if message.split() else "domain")
    slug = re.sub(r"[^a-z0-9]+", "-", seed.casefold()).strip("-") or "unmapped-domain"
    prop = target.get("proposed_domain") if isinstance(target.get("proposed_domain"), dict) else {}
    hint_text = " ".join(_text(x) for x in (prop.get("title"), target.get("title"), target.get("sub_prompt"), message) if _text(x)).strip()
    if repo_seed and hint_text and hint_text.casefold() != repo_seed.casefold():
        digest = hashlib.sha256(hint_text.casefold().encode("utf-8")).hexdigest()[:6]
        en_words = [
            w for w in re.findall(r"[a-z0-9]{2,}", hint_text.casefold())
            if w != slug and w not in {"m2", "session", "new", "create", "build", "fix", "update", "inspect", "implement", "the", "for", "and", "with"}
        ]
        if en_words:
            readable = "-".join(en_words[:2])[:10].rstrip("-")
            suffix = f"{readable}-{digest}"
        else:
            suffix = digest
        slug = f"{slug[:18].rstrip('-')}-{suffix}"
    return f"new-topic-{slug[:40].rstrip('-')}"

def _proposed_domain(target: dict[str, Any], message: str, domain_map: dict[str, Any]) -> dict[str, Any]:
    topic_id = _new_topic_id(target, message)
    title = _text(target.get("proposed_domain", {}).get("title") if isinstance(target.get("proposed_domain"), dict) else "")
    title = title or _text(target.get("title")) or topic_id.replace("-", " ").title()
    repo = _text(target.get("target_repo"), "unspecified")
    cwd = _expand_cwd(_text(target.get("cwd")) or f"~/Development/{repo}")
    keywords = target.get("keywords") if isinstance(target.get("keywords"), list) else []
    if not keywords:
        keywords = [word for word in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}", message)[:8]]
    return {"topic_id": topic_id, "group": _text(target.get("group"), "new-domain"), "title": title, "target_repo": repo, "cwd": cwd, "space": _text(target.get("space"), repo), "space_aliases": list(target.get("space_aliases") or []), "keywords": sorted(set(keywords)), "aliases": list(target.get("aliases") or [])}

def _matching_topic_sessions(
    target: dict[str, Any],
    topic: dict[str, Any] | None,
    sessions: list[dict[str, Any]],
    domain_map: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    repo = _clean_target_name(target.get("target_repo"))
    proposed = target.get("proposed_domain") if isinstance(target.get("proposed_domain"), dict) else {}
    mapped_space = _text((topic or {}).get("space") or proposed.get("space") or target.get("space"))
    if topic is None and _normalise_hint(mapped_space) == _normalise_hint(repo):
        mapped_space = ""
    aliases = [_text(value) for value in ((topic or {}).get("space_aliases") or proposed.get("space_aliases") or target.get("space_aliases") or []) if _text(value)]
    if topic is None:
        aliases = [value for value in aliases if _normalise_hint(value) != _normalise_hint(repo)]
    allowed_spaces = {value.casefold() for value in [mapped_space, *aliases] if value}
    if mapped_space.casefold() != "大总管":
        allowed_spaces.discard("大总管")
    target_workspace_id = _text(target.get("target_workspace_id"))
    effective_topic_id = _text((topic or {}).get("topic_id") or target.get("topic_id")).casefold()
    session_id = _text(target.get("session_id") or target.get("sessionId"))
    target_cwd = _expand_cwd(_text((topic or {}).get("cwd") or target.get("cwd"))).rstrip("/")
    proposed_terms = [
        proposed.get("title"), *(proposed.get("keywords") or []), *(proposed.get("aliases") or []),
    ]
    active_map = domain_map or {}
    explicit_unmapped = topic is None
    repo_token_set = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", repo.casefold()))
    topic_slug = _normalise_hint(target.get("topic_id"))
    inferred_shared_topic = bool(repo_token_set and any(
        _normalise_hint(item.get("topic_id")) != topic_slug
        and any(token in _normalise_hint(item.get("topic_id")) for token in repo_token_set)
        for item in sessions
    ))
    shared_repo = bool(repo and (
        sum(1 for item in active_map.get("topics", []) if _clean_target_name(item.get("target_repo")).casefold() == repo.casefold()) > 1
        or sum(1 for item in sessions if _clean_target_name(item.get("target_repo")).casefold() == repo.casefold()) > 1
        or inferred_shared_topic
    ))
    if explicit_unmapped and shared_repo:
        proposed_terms = [term for term in proposed_terms if _normalise_hint(term) not in repo_token_set]
    main_spaces = {
        _normalise_hint(item.get("space")): _text(item.get("topic_id"))
        for item in active_map.get("topics", []) if _normalise_hint(item.get("space"))
    }
    candidates = []
    new_domain_scored: list[tuple[int, int, dict[str, Any]]] = []
    for original in sessions:
        session = infer_session_topic_and_space(original, active_map)
        session_topic_id = _text(session.get("topic_id")).casefold()
        label = _text(session.get("workspace_label") or session.get("workspaceLabel")).casefold()
        explicit_identity = bool(session_id and session_id == _text(session.get("session_id")))
        if not explicit_identity and not explicit_unmapped and effective_topic_id not in {"", NEW_UNMAPPED_DOMAIN.lower()} and session_topic_id and session_topic_id != effective_topic_id:
            continue
        if not explicit_identity and label and label in main_spaces and main_spaces[label].casefold() != effective_topic_id:
            continue
        repo_match = bool(repo) and _clean_target_name(session.get("target_repo")).casefold() == repo.casefold()
        sess_cwd = _expand_cwd(_text(session.get("cwd"))).rstrip("/")
        cwd_match = bool(target_cwd and sess_cwd and sess_cwd.casefold() == target_cwd.casefold())
        ws_id = _text(session.get("workspace_id"))
        space_match = bool(label and label in allowed_spaces)
        workspace_match = bool(target_workspace_id and ws_id == target_workspace_id)
        if not explicit_identity and label and label not in allowed_spaces and not (session.get("source") == "cindy" and cwd_match) and (not explicit_unmapped or label in main_spaces):
            continue
        if not explicit_identity and target_workspace_id and ws_id and ws_id != target_workspace_id and not space_match:
            continue
        if explicit_unmapped:
            identity_match = bool(session_id and session_id == _text(session.get("session_id")))
            if identity_match:
                candidates.append(session)
                continue
            session_text = " ".join(_text(session.get(key)) for key in ("title", "summary", "workspace_label"))
            score = sum(1 for term in proposed_terms if _normalise_hint(term) and _normalise_hint(term) in _normalise_hint(session_text))
            if space_match:
                score += 1
            if score:
                new_domain_scored.append((score, int(bool(repo_match and not shared_repo)), session))
            continue
        if repo_match or cwd_match or space_match or workspace_match:
            candidates.append(session)
    if session_id:
        explicit_matches = [session for session in candidates if _text(session.get("session_id")) == session_id]
        if explicit_matches:
            return explicit_matches
    if explicit_unmapped:
        if candidates:
            return candidates
        if new_domain_scored:
            best = max((score, repo_priority) for score, repo_priority, _ in new_domain_scored)
            return [session for score, repo_priority, session in new_domain_scored if (score, repo_priority) == best]
        return []
    if effective_topic_id in {"", NEW_UNMAPPED_DOMAIN.lower()}:
        return candidates
    compatible = [session for session in candidates if not _text(session.get("topic_id")) or _text(session.get("topic_id")).casefold() == effective_topic_id]
    exact = [session for session in compatible if _text(session.get("topic_id")).casefold() == effective_topic_id]
    if exact:
        return exact
    repo_topics = [
        item for item in active_map.get("topics", [])
        if repo and _clean_target_name(item.get("target_repo")).casefold() == repo.casefold()
    ]
    repo_tokens = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", repo.casefold()))
    topic_values = [topic.get("topic_id"), topic.get("title"), *(topic.get("keywords") or []), *(topic.get("aliases") or [])]
    topic_terms = [
        term for term in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", " ".join(_text(value) for value in topic_values).casefold())
        if len(term) > 1 and term not in repo_tokens and term not in {"app", "ios", "macos", "web", "m2"}
    ]
    scored: list[tuple[int, dict[str, Any]]] = []
    for session in compatible:
        haystack = " ".join(_text(session.get(key)) for key in ("title", "summary", "workspace_label")).casefold()
        score = sum(1 for term in set(topic_terms) if term in haystack)
        if score > 0:
            scored.append((score, session))
    if scored:
        best = max(score for score, _ in scored)
        return [session for score, session in scored if score == best]
    return compatible if len(compatible) == 1 and len(repo_topics) <= 1 else []
