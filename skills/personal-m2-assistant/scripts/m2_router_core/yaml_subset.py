"""Stdlib-only YAML/JSON subset parser for m2-router surface configs and runtime-profiles.yaml."""
from __future__ import annotations

import json
import re
from typing import Any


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


def _split_top_level_commas(inner: str) -> list[str]:
    """Split a YAML flow collection body on top-level commas (respecting quotes and nesting)."""
    parts: list[str] = []
    buf: list[str] = []
    in_s = False
    in_d = False
    escaped = False
    depth = 0
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_d:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            buf.append(ch)
        elif ch == '"' and not in_s:
            in_d = not in_d
            buf.append(ch)
        elif not in_s and not in_d and ch in "[{":
            depth += 1
            buf.append(ch)
        elif not in_s and not in_d and ch in "]}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and not in_s and not in_d and depth == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_yaml_kv(text: str) -> tuple[str, str] | None:
    in_s = False
    in_d = False
    escaped = False
    depth = 0
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_d:
            escaped = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif not in_s and not in_d and ch in "[{":
            depth += 1
        elif not in_s and not in_d and ch in "]}":
            depth = max(0, depth - 1)
        elif ch == ":" and not in_s and not in_d and depth == 0:
            nxt = text[idx + 1 : idx + 2]
            if nxt == "" or nxt.isspace():
                key = text[:idx].strip().strip('"').strip("'")
                rest = text[idx + 1 :].strip()
                return key, rest
    return None


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if val.startswith("&") and " " in val:
        val = val.split(" ", 1)[1].strip()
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
            return [_parse_yaml_scalar(p) for p in _split_top_level_commas(inner)]
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        if not inner:
            return {}
        try:
            parsed_obj = json.loads(val)
            if isinstance(parsed_obj, dict):
                return parsed_obj
        except ValueError:
            pass
        result: dict[str, Any] = {}
        for part in _split_top_level_commas(inner):
            kv = _split_yaml_kv(part)
            if kv is not None:
                k, v_raw = kv
                result[k] = _parse_yaml_scalar(v_raw)
        return result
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
            if indent < list_indent or indent > list_indent or not (text.startswith("- ") or text == "-"):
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
            if rest.startswith("{") and rest.endswith("}"):
                items.append(_parse_yaml_scalar(rest))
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
