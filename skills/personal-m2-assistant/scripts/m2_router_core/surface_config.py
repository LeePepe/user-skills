"""Config-driven shared policy, surface capability declarations, and route rules for m2-router.

Resolution priority (first existing & valid file wins):
1. Explicit CLI flag (`--surface-config <path>`)
2. Environment variable (`M2_ROUTER_SURFACES_CONFIG`)
3. User default (`~/.config/m2-router/surfaces.yaml`)
4. Built-in defaults (zero-crash fallback when no file exists)

Stdlib-only: supports JSON and the canonical YAML subset used by `surfaces.yaml`
without requiring PyYAML.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
from typing import Any

DEFAULT_SURFACES_CONFIG_PATH = Path("~/.config/m2-router/surfaces.yaml")
SURFACES_CONFIG_ENV_VAR = "M2_ROUTER_SURFACES_CONFIG"

DEFAULT_SURFACES_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "policy": {
        "l0_direct_bypass": True,
        "router_max_lookup_rounds": 2,
        "auto_inject_reuse_manifest": True,
        "space_context_max_lines": 60,
        "ssot": {
            "work": "work-board",
            "personal": "linear",
            "privacy_wall": "one-way-work-board-never-leaks-out",
        },
    },
    "surfaces": {
        "orca": {
            "enabled": True,
            "ingress_bot": "全局视角",
            "space_binding": "bot_chat",
            "chat_title_prefix": "[Space] ",
            "ephemeral_primitive": "current_chat_direct",
            "gate_primitive": "orca_item",
            "async_wait_primitive": "orca_automation",
            "code_backend": "delegate:herdr",
            "code_backend_fallback": "orca_worker",
            "specialists": {
                "email": "bot:Email Digest",
                "teams": "bot:Teams message summary",
            },
        },
        "cindy": {
            "enabled": True,
            "space_binding": "cindy_session",
            "session_title_prefix": "[M2] ",
            "ephemeral_primitive": "cindy_subagent",
            "gate_primitive": "rich_ask_user",
            "async_wait_primitive": "cindy_scheduler",
            "code_backend": "delegate:herdr",
        },
        "herdr": {
            "enabled": True,
            "space_binding": "herdr_workspace",
            "ephemeral_primitive": "cli_oneshot",
            "gate_primitive": "cli_confirm",
            "async_wait_primitive": "launchd_precheck",
            "code_backend": "herdr_team_lead",
        },
    },
    "routes": [
        {
            "id": "l0-direct",
            "when": {"tier": "L0"},
            "action": {
                "surface": "current",
                "mode": "ephemeral_primitive",
                "load_global_context": False,
            },
        },
        {
            "id": "l1-specialist-email-teams",
            "when": {"tier": "L1", "domain": ["email", "teams"]},
            "action": {"surface": "orca", "mode": "specialist_bot"},
        },
        {
            "id": "l2-domain-space",
            "when": {"tier": "L2"},
            "action": {
                "surface": "current",
                "mode": "space_binding",
                "inject_space_context": True,
                "inject_reuse_manifest": True,
            },
        },
        {
            "id": "l3-global-rollup",
            "when": {"tier": "L3"},
            "action": {
                "surface": "current",
                "mode": "global_rollup",
                "read_only_fast_lookup": True,
            },
        },
        {
            "id": "m1-code-execution",
            "when": {"tier": "M1_code"},
            "action": {
                "surface": "herdr",
                "fallback_surface": "orca",
                "mode": "code_backend",
                "inject_reuse_manifest": True,
            },
        },
    ],
}


def _strip_yaml_comment(line: str) -> str:
    """Remove trailing `# ...` comments outside single/double quotes."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if val in {"null", "Null", "NULL", "~"}:
        return None
    if val in {"true", "True", "TRUE"}:
        return True
    if val in {"false", "False", "FALSE"}:
        return False
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if val[0] == '"':
            try:
                return json.loads(val)
            except ValueError:
                return val[1:-1]
        return val[1:-1].replace("''", "'")
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        try:
            return json.loads(val)
        except ValueError:
            parts: list[str] = []
            buf: list[str] = []
            in_s = False
            in_d = False
            for ch in inner:
                if ch == "'" and not in_d:
                    in_s = not in_s
                    buf.append(ch)
                elif ch == '"' and not in_s:
                    in_d = not in_d
                    buf.append(ch)
                elif ch == "," and not in_s and not in_d:
                    parts.append("".join(buf).strip())
                    buf = []
                else:
                    buf.append(ch)
            if buf:
                parts.append("".join(buf).strip())
            return [_parse_yaml_scalar(p) for p in parts if p]
    if val.startswith("{") and val.endswith("}"):
        try:
            return json.loads(val)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            pass
    return val


def _split_yaml_kv(text: str) -> tuple[str, str] | None:
    in_s = False
    in_d = False
    for idx, ch in enumerate(text):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == ":" and not in_s and not in_d:
            nxt = text[idx + 1 : idx + 2]
            if nxt == "" or nxt.isspace():
                key = text[:idx].strip().strip('"').strip("'")
                rest = text[idx + 1 :].strip()
                return key, rest
    return None


def _parse_yaml_block(lines: list[tuple[int, str]], start: int, min_indent: int) -> tuple[Any, int]:
    idx = start
    if idx >= len(lines):
        return {}, idx
    first_indent, first_text = lines[idx]
    if first_indent < min_indent:
        return {}, idx

    if first_text.startswith("- ") or first_text == "-":
        items: list[Any] = []
        list_indent = first_indent
        while idx < len(lines):
            indent, text = lines[idx]
            if indent < list_indent:
                break
            if indent > list_indent or not (text.startswith("- ") or text == "-"):
                break
            rest = text[2:].strip() if text.startswith("- ") else ""
            idx += 1
            if not rest:
                if idx < len(lines) and lines[idx][0] > list_indent:
                    child, idx = _parse_yaml_block(lines, idx, lines[idx][0])
                    items.append(child)
                else:
                    items.append(None)
                continue
            kv = _split_yaml_kv(rest)
            if kv is not None:
                entry: dict[str, Any] = {}
                key, val_raw = kv
                if val_raw:
                    entry[key] = _parse_yaml_scalar(val_raw)
                elif idx < len(lines) and lines[idx][0] > list_indent:
                    child, idx = _parse_yaml_block(lines, idx, lines[idx][0])
                    entry[key] = child
                else:
                    entry[key] = None
                while idx < len(lines) and lines[idx][0] > list_indent:
                    c_indent, c_text = lines[idx]
                    c_kv = _split_yaml_kv(c_text)
                    if c_kv is None:
                        break
                    c_key, c_val_raw = c_kv
                    idx += 1
                    if c_val_raw:
                        entry[c_key] = _parse_yaml_scalar(c_val_raw)
                    elif idx < len(lines) and lines[idx][0] > c_indent:
                        child, idx = _parse_yaml_block(lines, idx, lines[idx][0])
                        entry[c_key] = child
                    else:
                        entry[c_key] = None
                items.append(entry)
            else:
                items.append(_parse_yaml_scalar(rest))
        return items, idx

    mapping: dict[str, Any] = {}
    map_indent = first_indent
    while idx < len(lines):
        indent, text = lines[idx]
        if indent < map_indent:
            break
        if indent > map_indent:
            idx += 1
            continue
        kv = _split_yaml_kv(text)
        if kv is None:
            idx += 1
            continue
        key, val_raw = kv
        idx += 1
        if val_raw:
            mapping[key] = _parse_yaml_scalar(val_raw)
        elif idx < len(lines) and lines[idx][0] > map_indent:
            child, idx = _parse_yaml_block(lines, idx, lines[idx][0])
            mapping[key] = child
        else:
            mapping[key] = {}
    return mapping, idx


def parse_surface_config_text(raw_text: str) -> dict[str, Any]:
    """Parse YAML or JSON text into a dictionary using stdlib only."""
    stripped = (raw_text or "").strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        parsed_json = json.loads(stripped)
        if not isinstance(parsed_json, dict):
            raise ValueError("surfaces config JSON root must be an object")
        return parsed_json
    try:
        import yaml  # type: ignore[import-not-found]
        loaded = yaml.safe_load(stripped)
        return loaded if isinstance(loaded, dict) else {}
    except ImportError:
        pass
    tokens: list[tuple[int, str]] = []
    for raw_line in stripped.splitlines():
        cleaned = _strip_yaml_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, cleaned.strip()))
    if not tokens:
        return {}
    parsed, _ = _parse_yaml_block(tokens, 0, tokens[0][0])
    return parsed if isinstance(parsed, dict) else {}


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def resolve_surface_config_path(explicit_path: str | Path | None = None) -> tuple[Path | None, str]:
    """Return `(resolved_path, source_kind)` according to priority order."""
    if explicit_path:
        p = Path(str(explicit_path)).expanduser()
        return p, "cli_arg"
    env_val = str(os.environ.get(SURFACES_CONFIG_ENV_VAR) or "").strip()
    if env_val:
        return Path(env_val).expanduser(), "env"
    default_p = DEFAULT_SURFACES_CONFIG_PATH.expanduser()
    if default_p.is_file():
        return default_p, "user_default"
    return None, "builtin_default"


def load_surface_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load shared m2-router surface & policy configuration with zero-crash fallback.

    Returns a normalized config dict containing:
    `schema_version`, `policy`, `surfaces`, `routes`, `config_source`, `config_path`, `warnings`.
    """
    base = copy.deepcopy(DEFAULT_SURFACES_CONFIG)
    resolved_path, source_kind = resolve_surface_config_path(config_path)
    warnings: list[str] = []
    loaded: dict[str, Any] = {}

    if resolved_path is not None:
        if resolved_path.is_file():
            try:
                raw_text = resolved_path.read_text(encoding="utf-8")
                loaded = parse_surface_config_text(raw_text)
            except (OSError, ValueError) as exc:
                warnings.append(f"surface_config_parse_fallback:{exc}")
                source_kind = "builtin_default"
        else:
            if source_kind in {"cli_arg", "env"}:
                warnings.append(f"surface_config_not_found:{resolved_path}")
            source_kind = "builtin_default"

    merged = _deep_merge_dict(base, loaded) if loaded else base
    if "routes" in loaded and isinstance(loaded["routes"], list):
        merged["routes"] = copy.deepcopy(loaded["routes"])

    # Normalize policy types safely.
    policy = merged.setdefault("policy", {})
    policy["l0_direct_bypass"] = bool(policy.get("l0_direct_bypass", True))
    try:
        policy["router_max_lookup_rounds"] = max(0, int(policy.get("router_max_lookup_rounds", 2)))
    except (TypeError, ValueError):
        policy["router_max_lookup_rounds"] = 2
    policy["auto_inject_reuse_manifest"] = bool(policy.get("auto_inject_reuse_manifest", True))
    try:
        policy["space_context_max_lines"] = max(10, int(policy.get("space_context_max_lines", 60)))
    except (TypeError, ValueError):
        policy["space_context_max_lines"] = 60
    if not isinstance(policy.get("ssot"), dict):
        policy["ssot"] = copy.deepcopy(DEFAULT_SURFACES_CONFIG["policy"]["ssot"])

    merged["config_source"] = source_kind
    merged["config_path"] = str(resolved_path) if (resolved_path and source_kind != "builtin_default") else ""
    merged["warnings"] = warnings
    return merged


def get_surface_spec(surface_config: dict[str, Any] | None, surface_name: str) -> dict[str, Any]:
    """Return the normalized capability spec for a surface (`orca`, `cindy`, `herdr`)."""
    cfg = surface_config if isinstance(surface_config, dict) else DEFAULT_SURFACES_CONFIG
    surfaces = cfg.get("surfaces") if isinstance(cfg.get("surfaces"), dict) else {}
    raw = surfaces.get(str(surface_name or "").strip().lower())
    return copy.deepcopy(raw) if isinstance(raw, dict) else {}


def get_surface_primitives(surface_config: dict[str, Any] | None, surface_name: str) -> dict[str, Any]:
    """Extract surface primitive declarations for plan output."""
    spec = get_surface_spec(surface_config, surface_name)
    if not spec:
        return {}
    keys = (
        "enabled",
        "ingress_bot",
        "space_binding",
        "chat_title_prefix",
        "session_title_prefix",
        "ephemeral_primitive",
        "gate_primitive",
        "async_wait_primitive",
        "code_backend",
        "code_backend_fallback",
        "specialists",
    )
    return {k: spec[k] for k in keys if k in spec}


def match_route_rule(
    surface_config: dict[str, Any] | None,
    *,
    tier: str,
    domain: str = "",
) -> dict[str, Any]:
    """Find the first matching route entry in `routes` for `(tier, domain)`."""
    cfg = surface_config if isinstance(surface_config, dict) else DEFAULT_SURFACES_CONFIG
    routes = cfg.get("routes") if isinstance(cfg.get("routes"), list) else []
    tier_norm = str(tier or "").strip()
    domain_norm = str(domain or "").strip().lower()
    for rule in routes:
        if not isinstance(rule, dict):
            continue
        when = rule.get("when") if isinstance(rule.get("when"), dict) else {}
        rule_tier = str(when.get("tier") or "").strip()
        if rule_tier and rule_tier.casefold() != tier_norm.casefold():
            continue
        rule_domains = when.get("domain")
        if isinstance(rule_domains, list) and rule_domains:
            norm_list = [str(d).strip().lower() for d in rule_domains if str(d).strip()]
            if not domain_norm or domain_norm not in norm_list:
                continue
        elif isinstance(rule_domains, str) and rule_domains.strip():
            if domain_norm != rule_domains.strip().lower():
                continue
        return copy.deepcopy(rule)
    return {}
