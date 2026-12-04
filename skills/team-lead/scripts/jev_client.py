#!/usr/bin/env python3
"""Small fail-open client for the Falcon/Raven Jev decision endpoint."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shlex
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any


AUTH_ENV_VARS = (
    "FALCON_SOURCE_KEY",
    "FALCON_API_KEY",
    "JEV_API_KEY",
    "RAVEN_API_KEY",
    "RAVEN_INTERNAL_API_KEY",
)
AUTH_KEY_NAMES = {
    "api_key",
    "apikey",
    "authorization",
    "bearer_token",
    "client_key",
    "key",
    "local_gateway_client_key",
    "source_key",
    "token",
}
DEFAULT_SCORE_CRITERIA = ("none", "low", "medium", "high")
FALCON_SKILL_SOURCES = (
    "personal-m2-assistant", "m2-dispatcher", "team-lead", "linear-board",
    "design-studio", "knowledge-digest", "retro-loop", "skill-retro", "howto", "codebase-design",
)


def _native_questions(questions: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Translate legacy option lists to Raven's native Choice criteria map."""
    formatted: dict[str, dict[str, Any]] = {}
    for name, question in questions.items():
        native = dict(question)
        if native.get("type") == "number":
            native["type"] = "noul"
        if native.get("type") == "score" and not native.get("criteria"):
            native["criteria"] = ["none", "low", "medium", "high"]
        if native.get("type") == "choice" and "criteria" not in native:
            choices = native.pop("options", native.pop("candidates", None))
            if isinstance(choices, list) and choices:
                native["instructions"] = native.get("instructions") or native.pop(
                    "prompt", "Choose one option."
                )
                native["criteria"] = {str(choice): str(choice) for choice in choices}
        formatted[name] = native
    return formatted


def _read_local_auth_values(directory: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not directory.is_dir():
        return values
    for path in directory.rglob("*"):
        if not path.is_file() or path.name.endswith((".lock", ".bak")):
            continue
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            if path.name in {"local-gateway-client-key", "api-key", "api_key", "token"}:
                values[path.name] = text
            continue
        stack: list[Any] = [parsed]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for key, value in item.items():
                    normalized = str(key).lower().replace("-", "_")
                    if normalized in AUTH_KEY_NAMES and isinstance(value, str) and value.strip():
                        values[normalized] = value.strip()
                    else:
                        stack.append(value)
            elif isinstance(item, list):
                stack.extend(item)
    return values


ROLE_SOURCE_KEY_FALLBACKS: dict[str, tuple[str, ...]] = {
    "team-lead": ("goal-task",),
    "personal-m2-assistant": ("team-lead", "goal-task"),
    "m2-dispatcher": ("team-lead", "goal-task"),
    "writer": ("team-lead", "goal-task"),
    "reviewer": ("team-lead", "goal-task"),
    "explorer": ("team-lead", "goal-task"),
    "knowledge-digest": ("deep-research",),
    "design-studio": ("my-designer",),
    "retro-loop": ("shared-ci", "team-lead", "goal-task"),
    "agent-retro": ("team-lead", "goal-task"),
}


def normalize_score(value: Any) -> float | None:
    """Normalize Falcon score tiers and 0..3 values to a 0..1 probability."""
    if isinstance(value, dict):
        value = value.get("score", value.get("value"))
    if isinstance(value, str):
        tiers = {"none": 0.0, "low": 1 / 3, "medium": 2 / 3, "high": 1.0}
        if value.strip().lower() in tiers:
            return tiers[value.strip().lower()]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 1.0 and number <= 3.0:
        number /= 3.0
    return number if 0.0 <= number <= 1.0 else None


def _normalize_role(role: str) -> str:
    return str(role or "").strip().casefold().replace("_", "-")


def _read_skill_source_key(directory: Path, agent_role: str) -> str | None:
    path = directory / "source-keys.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    normalized_role = _normalize_role(agent_role)
    candidates = tuple(dict.fromkeys((normalized_role, agent_role, *ROLE_SOURCE_KEY_FALLBACKS.get(normalized_role, ()), "team-lead", "goal-task")))
    for key in candidates:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _resolve_auth_token(
    base_url: str, source_key: str | None = None, *, agent_role: str = "team-lead"
) -> tuple[str | None, str | None]:
    """Resolve local Jev credentials without embedding secrets in the repository."""
    host_port = base_url.lower()
    is_falcon = ":19823" in host_port or "falcon" in host_port
    env = os.environ
    if is_falcon:
        token = next((env.get(name) for name in ("FALCON_API_KEY", "JEV_API_KEY") if env.get(name)), None)
        resolved_source_key = source_key or env.get("FALCON_SOURCE_KEY")
        falcon_dir = Path.home() / ".config" / "falcon"
        values = _read_local_auth_values(falcon_dir)
        token = token or values.get("api_key") or values.get("apikey") or values.get("token")
        resolved_source_key = resolved_source_key or values.get("source_key")
        resolved_source_key = resolved_source_key or _read_skill_source_key(falcon_dir, agent_role)
        token = token or resolved_source_key
        return token, resolved_source_key

    token = next(
        (env.get(name) for name in ("RAVEN_API_KEY", "RAVEN_INTERNAL_API_KEY", "JEV_API_KEY") if env.get(name)),
        None,
    )
    values = _read_local_auth_values(Path.home() / ".config" / "raven")
    token = token or values.get("api_key") or values.get("apikey") or values.get("local_gateway_client_key")
    token = token or values.get("client_key") or values.get("token")
    if token is None:
        magpie_values = _read_local_auth_values(Path.home() / ".config" / "magpie")
        token = magpie_values.get("api_key") or magpie_values.get("client_key") or magpie_values.get("token")
    return token, None


def _json_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    path = Path(value).expanduser()
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return json.loads(value)


def _unittest_active() -> bool:
    if any(name in sys.modules for name in ("unittest", "pytest", "_pytest")):
        return True
    try:
        parent = subprocess.run(
            ["ps", "-p", str(os.getppid()), "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    try:
        tokens = shlex.split(parent.stdout or "")
    except ValueError:
        return False
    if not tokens:
        return False
    for index, token in enumerate(tokens[:-1]):
        if token == "-m" and Path(tokens[index + 1]).name.casefold() in {"unittest", "pytest", "_pytest"}:
            return True
    executable = Path(tokens[0]).name.casefold()
    if executable in {"pytest", "py.test", "unittest"}:
        return True
    # Only the directly executed Python script may identify a test process;
    # ordinary prompt/argument text is deliberately ignored.
    if executable.startswith(("python", "pypy")):
        script = next((Path(token).name for token in tokens[1:] if token.endswith(".py")), "")
        return script.startswith("test_") or script.endswith("_test.py")
    return False


def _split_deterministic_choices(
    questions: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Resolve 1-option choice questions locally so Falcon never sees HTTP 400."""
    pending: dict[str, dict[str, Any]] = {}
    resolved: dict[str, dict[str, Any]] = {}
    for name, question in _native_questions(questions).items():
        criteria = question.get("criteria") if isinstance(question, dict) else None
        if question.get("type") == "choice" and isinstance(criteria, dict) and len(criteria) < 2:
            if len(criteria) == 1:
                only = str(next(iter(criteria.keys())))
                resolved[name] = {
                    "type": "choice",
                    "choice": only,
                    "confidence": 1.0,
                    "margin": 1.0,
                    "probabilities": {only: 1.0},
                }
            continue
        pending[name] = question
    return pending, resolved


def jev_decide(
    state: str | dict[str, Any] | list[Any],
    questions: dict[str, dict[str, Any]],
    *,
    source_key: str | None = None,
    agent_role: str = "team-lead",
    goal_id: str = "",
    model: str = "microsoft-decision-1",
    timeout_sec: float = 1.5,
    falcon_only: bool = False,
    mock_response: Any = None,
) -> dict[str, Any] | None:
    try:
        candidate = mock_response if mock_response is not None else os.environ.get("GTT_JEV_MOCK_JSON")
        if candidate:
            result = _json_value(candidate)
            return result if isinstance(result, dict) else None
    except (OSError, ValueError, TypeError):
        return None
    pending_questions, local_answers = _split_deterministic_choices(questions)
    if local_answers and not pending_questions:
        return {"model": "deterministic-single-choice", "answers": local_answers}
    if _unittest_active() and os.environ.get("GTT_JEV_LIVE") != "1":
        return None
    payload = {"model": model, "state": state, "questions": pending_questions}
    if source_key:
        payload["source_key"] = source_key
    headers = {
        "Content-Type": "application/json",
        "X-Falcon-Agent": agent_role,
        "X-Falcon-Run-ID": goal_id,
        "Authorization": "******",
    }
    bases = (os.environ.get("FALCON_BASE_URL", "http://127.0.0.1:19823"),)
    if not falcon_only:
        bases += (os.environ.get("RAVEN_BASE_URL", "http://127.0.0.1:7024"),)
    for base in bases:
        try:
            token, resolved_source_key = _resolve_auth_token(
                base, source_key, agent_role=agent_role
            )
            if not token:
                continue
            request_headers = dict(headers)
            request_headers["Authorization"] = f"Bearer {token}"
            if resolved_source_key:
                request_headers["X-Falcon-Source-Key"] = resolved_source_key
            request = urllib.request.Request(
                base.rstrip("/") + "/v1/systemone",
                data=json.dumps(payload).encode("utf-8"),
                headers=request_headers,
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=timeout_sec) as response:
                result = json.loads(response.read().decode("utf-8"))
            if isinstance(result, dict) and local_answers:
                merged = dict(result)
                answers = dict(merged.get("answers")) if isinstance(merged.get("answers"), dict) else {}
                for key, val in local_answers.items():
                    answers.setdefault(key, val)
                merged["answers"] = answers
                return merged
            return result if isinstance(result, dict) else None
        except (OSError, ValueError, TypeError):
            continue
    return None


def _migrate_uppercase_uuids(connection: sqlite3.Connection) -> tuple[int, int]:
    """Normalize any lowercase source or source_key UUIDs to uppercase in-place."""
    tables = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    migrated_sources = 0
    migrated_keys = 0
    if "sources" not in tables:
        return migrated_sources, migrated_keys

    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        with connection:
            source_rows = connection.execute(
                "SELECT id, name FROM sources ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            canonical_by_name: dict[str, str] = {}
            for raw_id, raw_name in source_rows:
                sid = str(raw_id)
                name = str(raw_name)
                if sid == sid.upper() and name not in canonical_by_name:
                    canonical_by_name[name] = sid
            for raw_id, raw_name in source_rows:
                sid = str(raw_id)
                name = str(raw_name)
                if name not in canonical_by_name:
                    canonical_by_name[name] = sid.upper()

            for raw_id, raw_name in source_rows:
                sid = str(raw_id)
                name = str(raw_name)
                target_id = canonical_by_name[name]
                if sid == target_id:
                    continue
                target_exists = (
                    connection.execute("SELECT 1 FROM sources WHERE id = ?", (target_id,)).fetchone()
                    is not None
                )
                if target_exists and sid.upper() != target_id:
                    if "source_keys" in tables:
                        if target_exists:
                            target_has_active = (
                                connection.execute(
                                    "SELECT 1 FROM source_keys WHERE source_id = ? AND revoked_at IS NULL LIMIT 1",
                                    (target_id,),
                                ).fetchone()
                                is not None
                            )
                            if target_has_active:
                                connection.execute(
                                    "UPDATE source_keys SET revoked_at = COALESCE(revoked_at, ?) WHERE source_id = ?",
                                    (time.time(), sid),
                                )
                        connection.execute(
                            "UPDATE source_keys SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                    if "source_icons" in tables:
                        connection.execute(
                            "DELETE FROM source_icons WHERE source_id = ? AND EXISTS (SELECT 1 FROM source_icons WHERE source_id = ?)",
                            (sid, target_id),
                        )
                        connection.execute(
                            "UPDATE source_icons SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                    if "requests" in tables:
                        connection.execute(
                            "UPDATE requests SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                    connection.execute("DELETE FROM sources WHERE id = ?", (sid,))
                else:
                    if target_exists and sid != target_id:
                        connection.execute("DELETE FROM sources WHERE id = ?", (sid,))
                    else:
                        connection.execute("UPDATE sources SET id = ? WHERE id = ?", (target_id, sid))
                    if "source_keys" in tables:
                        connection.execute(
                            "UPDATE source_keys SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                    if "source_icons" in tables:
                        connection.execute(
                            "UPDATE source_icons SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                    if "requests" in tables:
                        connection.execute(
                            "UPDATE requests SET source_id = ? WHERE source_id = ?",
                            (target_id, sid),
                        )
                migrated_sources += 1

            if "source_keys" in tables:
                key_rows = connection.execute("SELECT id, source_id FROM source_keys").fetchall()
                for raw_kid, raw_sid in key_rows:
                    kid = str(raw_kid)
                    sid = str(raw_sid)
                    upper_kid = kid.upper()
                    upper_sid = sid.upper()
                    if kid != upper_kid or sid != upper_sid:
                        connection.execute(
                            "UPDATE source_keys SET id = ?, source_id = ? WHERE id = ?",
                            (upper_kid, upper_sid, kid),
                        )
                        migrated_keys += 1
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
    return migrated_sources, migrated_keys


def sync_falcon_source_keys(
    falcon_db: str | Path | None = None,
    falcon_config_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Idempotently provision one Falcon source/key per core skill.

    The returned receipt contains counts and names only; key material is never returned.
    """
    db_path = Path(falcon_db or (Path.home() / "Library" / "Application Support" / "Falcon" / "falcon.sqlite")).expanduser()
    config_dir = Path(falcon_config_dir or (Path.home() / ".config" / "falcon")).expanduser()
    config_dir.mkdir(parents=True, exist_ok=True)
    key_path = config_dir / "source-keys.json"
    try:
        loaded = json.loads(key_path.read_text(encoding="utf-8")) if key_path.is_file() else {}
    except (OSError, ValueError, TypeError):
        loaded = {}
    source_keys = dict(loaded) if isinstance(loaded, dict) else {}
    db_path.parent.mkdir(parents=True, exist_ok=True)
    created_sources = 0
    issued_keys = 0
    now = time.time()
    connection = sqlite3.connect(db_path)
    migrated_sources, migrated_keys = _migrate_uppercase_uuids(connection)
    with connection:
        connection.execute("PRAGMA foreign_keys = ON")
        profile = connection.execute(
            "SELECT profile_id FROM sources WHERE enabled = 1 AND archived = 0 ORDER BY created_at LIMIT 1"
        ).fetchone()
        if profile is None:
            profile = connection.execute(
                "SELECT id FROM upstream_profiles WHERE enabled = 1 ORDER BY rowid LIMIT 1"
            ).fetchone()
        if profile is None:
            raise RuntimeError("Falcon has no enabled upstream profile for source registration")
        profile_id = str(profile[0]).upper()
        for name in FALCON_SKILL_SOURCES:
            row = connection.execute("SELECT id FROM sources WHERE name = ? LIMIT 1", (name,)).fetchone()
            if row is None:
                source_id = str(uuid.uuid4()).upper()
                connection.execute(
                    "INSERT INTO sources (id, name, profile_id, enabled, archived, created_at) VALUES (?, ?, ?, 1, 0, ?)",
                    (source_id, name, profile_id, now),
                )
                created_sources += 1
            else:
                source_id = str(row[0]).upper()
            token = source_keys.get(name)
            digest = hashlib.sha256(token.encode("utf-8")).digest() if isinstance(token, str) and token else None
            active = connection.execute(
                "SELECT id, digest FROM source_keys WHERE source_id = ? AND revoked_at IS NULL ORDER BY created_at DESC",
                (source_id,),
            ).fetchall()
            matching = next((item for item in active if bytes(item[1]) == digest), None) if digest else None
            if matching is None:
                token = "falcon_" + secrets.token_urlsafe(32)
                digest = hashlib.sha256(token.encode("utf-8")).digest()
                for key_id, _ in active:
                    connection.execute("UPDATE source_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (now, key_id))
                connection.execute(
                    "INSERT INTO source_keys (id, source_id, digest, suffix, created_at, revoked_at) VALUES (?, ?, ?, ?, ?, NULL)",
                    (str(uuid.uuid4()).upper(), source_id, digest, token[-4:], now),
                )
                source_keys[name] = token
                issued_keys += 1
            elif source_keys.get(name) != token:
                source_keys[name] = token
        connection.commit()
    connection.close()
    key_path.write_text(json.dumps(source_keys, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(key_path, 0o600)
    return {
        "ok": True,
        "falcon_db": str(db_path),
        "source_keys_file": str(key_path),
        "skills": list(FALCON_SKILL_SOURCES),
        "source_count": len(FALCON_SKILL_SOURCES),
        "created_sources": created_sources,
        "issued_keys": issued_keys,
        "migrated_sources": migrated_sources,
        "migrated_keys": migrated_keys,
        "mode": oct(key_path.stat().st_mode & 0o777),
    }


DEFAULT_RUNTIME_PROFILES = (
    Path(__file__).resolve().parents[1] / "references" / "runtime-profiles.yaml"
    if "__file__" in globals()
    else Path("skills/team-lead/references/runtime-profiles.yaml")
)
COPILOT_MODEL_METADATA: dict[str, tuple[str, int | None, int | None, int | None]] = {
    "gemini-4-neon": ("Gemini 4 Neon · raven-local", 1048576, 65536, 983040),
    "gpt-6.2-sol": ("GPT-6.2 Sol · raven-local", 1050000, 128000, 1050000),
    "microsoft-decision-1-1": ("Microsoft-Decision-1.1 · raven-local", None, None, None),
}


def _parse_inline_list(text: str, key: str) -> list[str]:
    m = re.search(rf"{re.escape(key)}:\s*\[([^\]]*)\]", text)
    if not m:
        return []
    return [item.strip().strip("\"'") for item in m.group(1).split(",") if item.strip()]


def parse_gateway_spec_from_profiles(profiles_path: str | Path | None = None) -> dict[str, Any]:
    """Extract canonical gateway groups and Raven default chain from runtime-profiles.yaml."""
    path = Path(profiles_path or DEFAULT_RUNTIME_PROFILES).expanduser()
    text = path.read_text(encoding="utf-8")
    raven_chain = _parse_inline_list(text, "raven_default_chain") or [
        "gpt-6-luna",
        "gpt-5.6-luna",
        "gpt-6.2-sol",
        "gpt-6.1-sol",
    ]
    groups_section = text.split("\n  groups:\n", 1)[1].split("\ntiers:\n", 1)[0] if "\n  groups:\n" in text else text

    def group_models(block_key: str, default: list[str]) -> list[str]:
        m = re.search(rf"(?ms)^    {re.escape(block_key)}:\s*(?:\{{([^\n]*)\}}|\n((?:      [^\n]+\n)+))", groups_section)
        return (_parse_inline_list(m.group(1) or m.group(2) or "", "primary_models") if m else []) or default

    jevs_models = group_models("jevs", ["microsoft-decision-1-1", "microsoft-decision-1"])
    steering_models = group_models("steering", ["gpt-6-luna", "gpt-5.6-luna", "gemini-4-carbon", "gemini-4-argon", "gpt-6.2-sol", "gpt-6.1-sol"])
    reviewing_models = group_models("reviewing", ["gemini-4-argon", "gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-sol"])
    reviewing_openai_models = group_models("reviewing_openai", ["gpt-6-luna", "gpt-5.6-luna", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra"])
    coding_models = group_models("coding", ["gpt-5.6-luna", "gpt-6-luna", "mai-code-2", "mai-code-2-flash"])
    coding_escalated_models = group_models("coding_escalated", ["gpt-6-luna", "gpt-6.2-sol", "gpt-6.1-sol"])
    designer_models = group_models("designer", ["gemini-4-argon", "gemini-4-neon"])
    magpie_groups = [
        {"id": "jevs", "name": "jevs", "members": [f"raven-local/{m}" for m in jevs_models], "routing": "order"},
        {"id": "steering", "name": "steering", "members": [f"raven-local/{m}:high" for m in steering_models], "affinity": "session", "classifier": "group/jevs", "effort": "auto"},
        {"id": "reviewing", "name": "reviewing", "members": [f"raven-local/{m}:high" for m in reviewing_models], "routing": "order", "affinity": "turn"},
        {"id": "reviewing-openai", "name": "reviewing-openai", "members": [f"raven-local/{m}:high" for m in reviewing_openai_models], "routing": "order", "affinity": "turn"},
        {"id": "coding", "name": "coding", "members": [f"raven-local/{m}" for m in coding_models], "rules": [{"use": "raven-local/mai-code-2-flash", "useEffort": "low", "intent": "a quick lookup"}], "classifier": "group/jevs", "effort": "auto"},
        {"id": "coding-escalated", "name": "coding-escalated", "members": [f"raven-local/{m}:high" for m in coding_escalated_models], "routing": "order", "affinity": "session"},
        {"id": "designer", "name": "designer", "members": [f"raven-local/{m}:high" for m in designer_models], "routing": "order", "affinity": "session"},
    ]
    all_referenced = list(dict.fromkeys([*raven_chain, *jevs_models, *steering_models, *reviewing_models, *reviewing_openai_models, *coding_models, *coding_escalated_models, *designer_models]))
    return {"profiles_path": str(path), "raven_default_chain": raven_chain, "jevs_models": jevs_models, "magpie_groups": magpie_groups, "all_referenced_models": all_referenced}


def sync_gateway_config(
    *,
    profiles_path: str | Path | None = None,
    magpie_dir: str | Path | None = None,
    copilot_providers_path: str | Path | None = None,
    raven_db: str | Path | None = None,
    falcon_db: str | Path | None = None,
    check_only: bool = False,
) -> dict[str, Any]:
    """Synchronize runtime-profiles.yaml into local Magpie, Copilot, Raven, and Falcon runtime state.

    Secret keys in providers.json and SQLite tables are strictly preserved in-place and never returned.
    """
    spec = parse_gateway_spec_from_profiles(profiles_path)
    resolved_magpie_dir = Path(magpie_dir or (Path.home() / ".config" / "magpie")).expanduser()
    resolved_copilot_path = Path(
        copilot_providers_path or (Path.home() / ".copilot" / "providers.json")
    ).expanduser()
    resolved_raven_db = Path(
        raven_db or (Path.home() / "Library" / "Application Support" / "raven" / "raven.db")
    ).expanduser()
    resolved_falcon_db = Path(
        falcon_db or (Path.home() / "Library" / "Application Support" / "Falcon" / "falcon.sqlite")
    ).expanduser()

    drift: list[str] = []
    updated_targets: list[str] = []

    magpie_prov_path = resolved_magpie_dir / "providers.json"
    if magpie_prov_path.is_file():
        pdata = json.loads(magpie_prov_path.read_text(encoding="utf-8"))
        current_groups = pdata.get("groups") or []
        if current_groups != spec["magpie_groups"]:
            drift.append("magpie.groups")
        for p in pdata.get("providers") or []:
            if isinstance(p, dict) and p.get("id") == "raven-local":
                models = list(p.get("models") or [])
                picked = list(p.get("pickedFrom") or [])
                missing = [m for m in spec["all_referenced_models"] if m not in models]
                if missing:
                    drift.append(f"magpie.raven-local.models:{','.join(missing)}")
                if not check_only:
                    for m in spec["all_referenced_models"]:
                        if m not in models:
                            models.append(m)
                        if m not in picked:
                            picked.append(m)
                    p["models"] = models
                    p["pickedFrom"] = picked
            elif isinstance(p, dict) and p.get("id") == "raven-decide":
                if p.get("models") != spec["jevs_models"]:
                    drift.append("magpie.raven-decide.models")
                if not check_only:
                    p["models"] = list(spec["jevs_models"])
                    p["pickedFrom"] = list(spec["jevs_models"])
        if not check_only and any(d.startswith("magpie.") for d in drift):
            pdata["groups"] = spec["magpie_groups"]
            magpie_prov_path.write_text(
                json.dumps(pdata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            aff_path = resolved_magpie_dir / "affinity.json"
            if aff_path.is_file():
                aff_path.write_text("{}\n", encoding="utf-8")
            updated_targets.append("magpie")

    if resolved_copilot_path.is_file():
        cdata = json.loads(resolved_copilot_path.read_text(encoding="utf-8"))
        cmodels = cdata.get("models") or []
        by_id = {m.get("id"): m for m in cmodels if isinstance(m, dict)}
        copilot_changed = False
        if isinstance(by_id.get("group/designer"), dict):
            if by_id["group/designer"].get("maxContextWindowTokens") != 1048576:
                drift.append("copilot.group/designer.context")
                if not check_only:
                    by_id["group/designer"]["maxContextWindowTokens"] = 1048576
                    by_id["group/designer"]["maxOutputTokens"] = 65536
                    by_id["group/designer"]["maxPromptTokens"] = 983040
                    copilot_changed = True
        if isinstance(by_id.get("raven-local/auto"), dict):
            if by_id["raven-local/auto"].get("maxContextWindowTokens") != 1050000:
                drift.append("copilot.raven-local/auto.context")
                if not check_only:
                    by_id["raven-local/auto"]["maxContextWindowTokens"] = 1050000
                    by_id["raven-local/auto"]["maxOutputTokens"] = 128000
                    by_id["raven-local/auto"]["maxPromptTokens"] = 922000
                    copilot_changed = True
        for mid, (label, ctx_win, max_out, max_prm) in COPILOT_MODEL_METADATA.items():
            full_id = f"raven-local/{mid}"
            if full_id not in by_id:
                drift.append(f"copilot.missing:{full_id}")
                if not check_only:
                    entry: dict[str, Any] = {"id": full_id, "name": label, "provider": "magpie"}
                    if ctx_win is not None:
                        entry["maxContextWindowTokens"] = ctx_win
                    if max_out is not None:
                        entry["maxOutputTokens"] = max_out
                    if max_prm is not None:
                        entry["maxPromptTokens"] = max_prm
                    cmodels.append(entry)
                    copilot_changed = True
        if not check_only and copilot_changed:
            cdata["models"] = cmodels
            resolved_copilot_path.write_text(
                json.dumps(cdata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            updated_targets.append("copilot")

    expected_chain = [{"upstream_id": "builtin:copilot", "model": m} for m in spec["raven_default_chain"]]
    if resolved_raven_db.is_file():
        rconn = sqlite3.connect(resolved_raven_db)
        try:
            row = rconn.execute(
                "SELECT default_chain FROM routing_rules WHERE id = 'builtin:copilot'"
            ).fetchone()
            current_chain = json.loads(row[0]) if row and row[0] else []
            if current_chain != expected_chain:
                drift.append("raven.builtin:copilot.default_chain")
                if not check_only:
                    with rconn:
                        rconn.execute(
                            "UPDATE routing_rules SET default_chain = ? WHERE id = 'builtin:copilot'",
                            (json.dumps(expected_chain),),
                        )
                    updated_targets.append("raven")
        finally:
            rconn.close()

    expected_jev_model = spec["jevs_models"][0]
    if resolved_falcon_db.is_file():
        fconn = sqlite3.connect(resolved_falcon_db)
        try:
            tables = {
                str(r[0])
                for r in fconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "upstream_profiles" in tables:
                rows = fconn.execute("SELECT default_model FROM upstream_profiles").fetchall()
                if any(str(r[0]) != expected_jev_model for r in rows):
                    drift.append("falcon.upstream_profiles.default_model")
                    if not check_only:
                        with fconn:
                            fconn.execute(
                                "UPDATE upstream_profiles SET default_model = ?",
                                (expected_jev_model,),
                            )
                        updated_targets.append("falcon")
        finally:
            fconn.close()

    return {
        "ok": len(drift) == 0 if check_only else True,
        "in_sync": len(drift) == 0,
        "check_only": check_only,
        "drift": drift,
        "updated_targets": updated_targets,
        "raven_default_chain": spec["raven_default_chain"],
        "jevs_default_model": expected_jev_model,
        "group_ids": [g["id"] for g in spec["magpie_groups"]],
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--state")
    parser.add_argument("--questions")
    parser.add_argument("--mock-jev-json")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--sync-source-keys", action="store_true")
    parser.add_argument("--sync-gateway-config", action="store_true")
    parser.add_argument("--check-gateway-config", action="store_true")
    parser.add_argument("--profiles-file")
    parser.add_argument("--magpie-dir")
    parser.add_argument("--copilot-providers-file")
    parser.add_argument("--raven-db")
    parser.add_argument("--falcon-db")
    parser.add_argument("--falcon-config-dir")
    args = parser.parse_args()
    if args.sync_source_keys:
        result = sync_falcon_source_keys(args.falcon_db, args.falcon_config_dir)
    elif args.sync_gateway_config or args.check_gateway_config:
        result = sync_gateway_config(
            profiles_path=args.profiles_file,
            magpie_dir=args.magpie_dir,
            copilot_providers_path=args.copilot_providers_file,
            raven_db=args.raven_db,
            falcon_db=args.falcon_db,
            check_only=bool(args.check_gateway_config and not args.sync_gateway_config),
        )
        print(json.dumps(result, sort_keys=True))
        if not result.get("ok", True):
            sys.exit(1)
        return
    else:
        if not args.state or not args.questions:
            parser.error("--state and --questions are required unless --sync-source-keys or --sync-gateway-config is used")
        result = jev_decide(args.state, _json_value(args.questions), mock_response=args.mock_jev_json)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
