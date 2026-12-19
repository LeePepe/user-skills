"""Strict YAML parser and `runtime-profiles.yaml` canonical role extractor.

Uses a duplicate-key-rejecting PyYAML `SafeLoader` subclass when PyYAML is installed, and
otherwise runs a strict, fail-closed stdlib YAML parser. BOTH paths enforce:
  - Single-document YAML only (multi-document `---` / `...` streams are rejected).
  - Zero duplicate mapping keys at every nesting level (both block and flow mappings).
  - Rejection of malformed YAML syntax (unclosed quotes/brackets/braces, tab indentation,
    unexpected indentation, stray non-mapping lines, invalid flow entries, undefined aliases).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

_ROLE_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ANCHOR_PREFIX_RE = re.compile(r"^&([A-Za-z0-9_-]+)(?:\s+(.*))?$")
_ALIAS_RE = re.compile(r"^\*([A-Za-z0-9_-]+)$")
_BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*$")


class StrictYamlError(ValueError):
    """Raised when YAML syntax or schema validation fails."""


def _strip_comment_strict(raw_line: str, line_no: int) -> str:
    in_s = False
    in_d = False
    escaped = False
    out: list[str] = []
    for idx, ch in enumerate(raw_line):
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_d:
            out.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            out.append(ch)
        elif ch == '"' and not in_s:
            in_d = not in_d
            out.append(ch)
        elif ch == "#" and not in_s and not in_d:
            if idx == 0 or raw_line[idx - 1].isspace():
                break
            out.append(ch)
        else:
            out.append(ch)
    if escaped:
        raise StrictYamlError(f"line {line_no}: trailing backslash inside double-quoted string")
    if in_s:
        raise StrictYamlError(f"line {line_no}: unclosed single-quoted scalar")
    if in_d:
        raise StrictYamlError(f"line {line_no}: unclosed double-quoted scalar")
    return "".join(out).rstrip()


def _check_balanced_flow(text: str, line_no: int) -> None:
    stack: list[str] = []
    pairs = {"[": "]", "{": "}"}
    in_s = False
    in_d = False
    escaped = False
    for ch in text:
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
        elif not in_s and not in_d:
            if ch in pairs:
                stack.append(pairs[ch])
            elif ch in ("]", "}"):
                if not stack or stack[-1] != ch:
                    raise StrictYamlError(f"line {line_no}: unexpected closing delimiter '{ch}'")
                stack.pop()
    if in_s or in_d:
        raise StrictYamlError(f"line {line_no}: unclosed quote in flow expression")
    if stack:
        raise StrictYamlError(f"line {line_no}: unclosed flow delimiter, expected '{stack[-1]}'")


def _split_flow_items_strict(inner: str, line_no: int) -> list[str]:
    items: list[str] = []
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
            depth -= 1
            if depth < 0:
                raise StrictYamlError(f"line {line_no}: unmatched closing delimiter '{ch}'")
            buf.append(ch)
        elif ch == "," and not in_s and not in_d and depth == 0:
            part = "".join(buf).strip()
            if not part:
                raise StrictYamlError(f"line {line_no}: empty item in flow collection")
            items.append(part)
            buf = []
        else:
            buf.append(ch)
    if depth != 0:
        raise StrictYamlError(f"line {line_no}: unclosed nested flow delimiter")
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    elif items and inner.rstrip().endswith(","):
        raise StrictYamlError(f"line {line_no}: trailing comma in flow collection")
    return items


def _split_kv_strict(text: str, line_no: int) -> tuple[str, str] | None:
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
            depth -= 1
            if depth < 0:
                raise StrictYamlError(f"line {line_no}: unmatched closing delimiter '{ch}'")
        elif ch == ":" and not in_s and not in_d and depth == 0:
            nxt = text[idx + 1 : idx + 2]
            if nxt == "" or nxt.isspace():
                raw_key = text[:idx].strip()
                if not raw_key:
                    raise StrictYamlError(f"line {line_no}: empty mapping key")
                if raw_key[0] in "[{":
                    raise StrictYamlError(f"line {line_no}: complex mapping key unsupported")
                key = _parse_key_strict(raw_key, line_no)
                return key, text[idx + 1 :].strip()
    return None


def _parse_key_strict(raw_key: str, line_no: int) -> str:
    if raw_key.startswith('"'):
        if not raw_key.endswith('"') or len(raw_key) < 2:
            raise StrictYamlError(f"line {line_no}: malformed double-quoted key")
        try:
            val = json.loads(raw_key)
        except json.JSONDecodeError as exc:
            raise StrictYamlError(f"line {line_no}: invalid double-quoted key: {exc}") from exc
        if not isinstance(val, str) or not val:
            raise StrictYamlError(f"line {line_no}: key must be non-empty string")
        return val
    if raw_key.startswith("'"):
        if not raw_key.endswith("'") or len(raw_key) < 2:
            raise StrictYamlError(f"line {line_no}: malformed single-quoted key")
        return raw_key[1:-1].replace("''", "'")
    return raw_key


def _parse_scalar_strict(raw: str, line_no: int, anchors: dict[str, Any]) -> Any:
    val = raw.strip()
    if not val:
        return ""
    anchor_name: str | None = None
    m_anc = _ANCHOR_PREFIX_RE.match(val)
    if m_anc:
        anchor_name = m_anc.group(1)
        val = (m_anc.group(2) or "").strip()
        if not val:
            raise StrictYamlError(f"line {line_no}: anchor '&{anchor_name}' without value")
    m_alias = _ALIAS_RE.match(val)
    if m_alias:
        target = m_alias.group(1)
        if target not in anchors:
            raise StrictYamlError(f"line {line_no}: undefined YAML alias '*{target}'")
        parsed = anchors[target]
    else:
        parsed = _parse_value_body(val, line_no, anchors)
    if anchor_name is not None:
        anchors[anchor_name] = parsed
    return parsed


def _parse_value_body(val: str, line_no: int, anchors: dict[str, Any]) -> Any:
    if val[0] in "[{":
        _check_balanced_flow(val, line_no)
        if val.startswith("["):
            if not val.endswith("]"):
                raise StrictYamlError(f"line {line_no}: unclosed flow sequence")
            inner = val[1:-1].strip()
            return [] if not inner else [_parse_scalar_strict(p, line_no, anchors) for p in _split_flow_items_strict(inner, line_no)]
        if not val.endswith("}"):
            raise StrictYamlError(f"line {line_no}: unclosed flow mapping")
        inner = val[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for part in _split_flow_items_strict(inner, line_no):
            kv = _split_kv_strict(part, line_no)
            if kv is None:
                raise StrictYamlError(f"line {line_no}: invalid flow mapping entry {part!r}")
            k, v_raw = kv
            if not v_raw:
                raise StrictYamlError(f"line {line_no}: missing value for flow key {k!r}")
            if k in out:
                raise StrictYamlError(f"line {line_no}: duplicate mapping key {k!r}")
            out[k] = _parse_scalar_strict(v_raw, line_no, anchors)
        return out
    if val[0] in "]}":
        raise StrictYamlError(f"line {line_no}: unexpected closing delimiter '{val[0]}'")
    if val.startswith('"'):
        if not val.endswith('"') or len(val) < 2:
            raise StrictYamlError(f"line {line_no}: unclosed double-quoted string")
        try:
            return json.loads(val)
        except json.JSONDecodeError as exc:
            raise StrictYamlError(f"line {line_no}: invalid double-quoted string: {exc}") from exc
    if val.startswith("'"):
        if not val.endswith("'") or len(val) < 2:
            raise StrictYamlError(f"line {line_no}: unclosed single-quoted string")
        inner = val[1:-1].replace("''", "")
        if "'" in inner:
            raise StrictYamlError(f"line {line_no}: unescaped single quote inside single-quoted scalar")
        return val[1:-1].replace("''", "'")
    if any(ch in val for ch in "[]{}"):
        raise StrictYamlError(f"line {line_no}: unexpected flow delimiter in plain scalar {val!r}")
    if val in {"null", "Null", "NULL", "~"}:
        return None
    if val in {"true", "True", "TRUE"}:
        return True
    if val in {"false", "False", "FALSE"}:
        return False
    if re.fullmatch(r"[+-]?\d+", val):
        return int(val)
    if re.fullmatch(r"[+-]?\d+\.\d+", val):
        return float(val)
    return val


def _consume_block_scalar(raw_lines: list[tuple[int, int, str]], idx: int, parent_indent: int, style: str) -> tuple[str, int]:
    collected: list[str] = []
    block_indent: int | None = None
    while idx < len(raw_lines):
        _ln, indent, text = raw_lines[idx]
        if indent <= parent_indent:
            break
        if block_indent is None:
            block_indent = indent
        collected.append((" " * max(0, indent - block_indent)) + text)
        idx += 1
    sep = "\n" if style.startswith("|") else " "
    return sep.join(collected), idx


def _parse_block_strict(
    tokens: list[tuple[int, int, str]],
    start: int,
    expected_indent: int,
    anchors: dict[str, Any],
) -> tuple[Any, int]:
    idx = start
    if idx >= len(tokens):
        return {}, idx
    first_ln, first_indent, first_text = tokens[idx]
    if first_indent != expected_indent:
        raise StrictYamlError(f"line {first_ln}: unexpected indentation {first_indent} (expected {expected_indent})")

    if first_text == "-" or first_text.startswith("- "):
        items: list[Any] = []
        while idx < len(tokens):
            ln, indent, text = tokens[idx]
            if indent < expected_indent:
                break
            if indent > expected_indent:
                raise StrictYamlError(f"line {ln}: unexpected indentation {indent} inside sequence at indent {expected_indent}")
            if not (text == "-" or text.startswith("- ")):
                raise StrictYamlError(f"line {ln}: expected sequence item '-' at indent {expected_indent}")
            rest = text[2:].strip() if text.startswith("- ") else ""
            idx += 1
            if not rest:
                if idx < len(tokens) and tokens[idx][1] > expected_indent:
                    child, idx = _parse_block_strict(tokens, idx, tokens[idx][1], anchors)
                    items.append(child)
                else:
                    items.append(None)
                continue
            if rest[0] in "[{":
                items.append(_parse_scalar_strict(rest, ln, anchors))
                continue
            kv = _split_kv_strict(rest, ln)
            if kv is not None:
                entry: dict[str, Any] = {}
                key, val_raw = kv
                item_indent = expected_indent + 2
                if val_raw:
                    if _BLOCK_SCALAR_RE.fullmatch(val_raw):
                        entry[key], idx = _consume_block_scalar(tokens, idx, expected_indent, val_raw)
                    else:
                        entry[key] = _parse_scalar_strict(val_raw, ln, anchors)
                elif idx < len(tokens) and tokens[idx][1] > expected_indent:
                    child, idx = _parse_block_strict(tokens, idx, tokens[idx][1], anchors)
                    entry[key] = child
                else:
                    entry[key] = None
                while idx < len(tokens) and tokens[idx][1] > expected_indent:
                    c_ln, c_indent, c_text = tokens[idx]
                    if c_indent != item_indent:
                        raise StrictYamlError(f"line {c_ln}: unexpected indentation {c_indent} inside sequence mapping (expected {item_indent})")
                    c_kv = _split_kv_strict(c_text, c_ln)
                    if c_kv is None:
                        raise StrictYamlError(f"line {c_ln}: invalid mapping entry {c_text!r}")
                    c_key, c_val_raw = c_kv
                    if c_key in entry:
                        raise StrictYamlError(f"line {c_ln}: duplicate mapping key {c_key!r}")
                    idx += 1
                    if c_val_raw:
                        if _BLOCK_SCALAR_RE.fullmatch(c_val_raw):
                            entry[c_key], idx = _consume_block_scalar(tokens, idx, c_indent, c_val_raw)
                        else:
                            entry[c_key] = _parse_scalar_strict(c_val_raw, c_ln, anchors)
                    elif idx < len(tokens) and tokens[idx][1] > c_indent:
                        child, idx = _parse_block_strict(tokens, idx, tokens[idx][1], anchors)
                        entry[c_key] = child
                    else:
                        entry[c_key] = None
                items.append(entry)
            else:
                items.append(_parse_scalar_strict(rest, ln, anchors))
        return items, idx

    mapping: dict[str, Any] = {}
    while idx < len(tokens):
        ln, indent, text = tokens[idx]
        if indent < expected_indent:
            break
        if indent > expected_indent:
            raise StrictYamlError(f"line {ln}: unexpected indentation {indent} (expected {expected_indent})")
        if text == "-" or text.startswith("- "):
            raise StrictYamlError(f"line {ln}: unexpected sequence item '-' inside mapping at indent {expected_indent}")
        kv = _split_kv_strict(text, ln)
        if kv is None:
            raise StrictYamlError(f"line {ln}: expected 'key: value' mapping entry, got {text!r}")
        key, val_raw = kv
        if key in mapping:
            raise StrictYamlError(f"line {ln}: duplicate mapping key {key!r}")
        idx += 1
        if val_raw:
            if _BLOCK_SCALAR_RE.fullmatch(val_raw):
                mapping[key], idx = _consume_block_scalar(tokens, idx, expected_indent, val_raw)
            else:
                mapping[key] = _parse_scalar_strict(val_raw, ln, anchors)
        elif idx < len(tokens) and tokens[idx][1] > expected_indent:
            child, idx = _parse_block_strict(tokens, idx, tokens[idx][1], anchors)
            mapping[key] = child
        else:
            mapping[key] = None
    return mapping, idx


def _pyyaml_strict_load(raw_text: str, yaml_mod: Any) -> Any:
    """Parse single-document YAML with PyYAML while rejecting duplicate mapping keys and multi-doc streams."""
    class _UniqueKeySafeLoader(yaml_mod.SafeLoader):
        pass

    def _construct_mapping(loader: Any, node: Any, deep: bool = False) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                mark = getattr(key_node, "start_mark", None)
                loc = f"line {mark.line + 1}: " if mark is not None else ""
                raise StrictYamlError(f"{loc}duplicate mapping key {key!r}")
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _UniqueKeySafeLoader.add_constructor(
        yaml_mod.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _construct_mapping,
    )
    try:
        docs = list(yaml_mod.load_all(raw_text, Loader=_UniqueKeySafeLoader))
    except StrictYamlError:
        raise
    except Exception as exc:
        raise StrictYamlError(f"YAML syntax error: {exc}") from exc
    if not docs:
        raise StrictYamlError("YAML document is empty")
    if len(docs) > 1:
        raise StrictYamlError(f"multi-document YAML stream is forbidden (found {len(docs)} documents)")
    return docs[0]


def _stdlib_strict_load(raw_text: str) -> Any:
    """Fail-closed stdlib YAML parser rejecting multi-document markers (`---`/`...`) and duplicate keys."""
    tokens: list[tuple[int, int, str]] = []
    seen_content = False
    seen_doc_start = False
    seen_doc_end = False

    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]:
            raise StrictYamlError(f"line {line_no}: tab characters are forbidden in YAML indentation")
        cleaned = _strip_comment_strict(raw_line, line_no)
        stripped = cleaned.strip()
        if not stripped:
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        if indent == 0 and (stripped == "---" or stripped.startswith("--- ")):
            if seen_content or seen_doc_start or seen_doc_end:
                raise StrictYamlError(f"line {line_no}: multi-document YAML separator '---' is forbidden")
            seen_doc_start = True
            rest = stripped[3:].strip()
            if rest:
                raise StrictYamlError(f"line {line_no}: inline content after document marker '---' is forbidden")
            continue
        if indent == 0 and (stripped == "..." or stripped.startswith("... ")):
            if seen_doc_end or not seen_content:
                raise StrictYamlError(f"line {line_no}: unexpected YAML document end marker '...'")
            seen_doc_end = True
            continue
        if seen_doc_end:
            raise StrictYamlError(f"line {line_no}: multi-document YAML content after '...' is forbidden")
        seen_content = True
        tokens.append((line_no, indent, stripped))

    if not tokens:
        raise StrictYamlError("YAML document contains no entries")
    if tokens[0][1] != 0:
        raise StrictYamlError(f"line {tokens[0][0]}: top-level YAML entry must start at column 0")
    anchors: dict[str, Any] = {}
    parsed, next_idx = _parse_block_strict(tokens, 0, 0, anchors)
    if next_idx < len(tokens):
        ln, _ind, txt = tokens[next_idx]
        raise StrictYamlError(f"line {ln}: trailing unparsed YAML content {txt!r}")
    return parsed


def strict_safe_load_yaml(raw_text: str, *, force_stdlib: bool = False) -> Any:
    """Parse single-document YAML strictly, rejecting duplicate mapping keys and multi-document streams."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise StrictYamlError("YAML document is empty")
    if not force_stdlib:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError:
            yaml = None
        if yaml is not None:
            return _pyyaml_strict_load(raw_text, yaml)
    return _stdlib_strict_load(raw_text)


def extract_canonical_roles_from_runtime_profiles(path: Path) -> set[str]:
    """Parse `runtime-profiles.yaml` with full YAML syntax & schema validation and return canonical roles.

    Validates:
      - File exists, is readable UTF-8, and parses as a single valid YAML mapping with zero duplicate keys.
      - `tiers` (when present) is a dict mapping tier names -> lists of valid canonical role strings.
      - `gateway.groups` (when present) is a dict whose entries with `roles` hold lists of valid
        canonical role strings.
      - At least one of `tiers` or `gateway.groups` yields a non-empty set of canonical roles.
    Raises `StrictYamlError` on any syntax or schema violation (strictly fail-closed).
    """
    if not path.is_file():
        raise StrictYamlError(f"Authoritative role catalog '{path}' is missing (fail-closed).")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise StrictYamlError(f"Authoritative role catalog '{path}' is unreadable: {exc}") from exc

    doc = strict_safe_load_yaml(raw_text)
    if not isinstance(doc, dict) or not doc:
        raise StrictYamlError(f"'{path}' root must be a non-empty YAML mapping (got {type(doc).__name__}).")

    roles: set[str] = set()

    if "tiers" in doc:
        tiers = doc["tiers"]
        if not isinstance(tiers, dict) or not tiers:
            raise StrictYamlError(f"'{path}' field 'tiers' must be a non-empty mapping.")
        for tier_name, tier_roles in tiers.items():
            if not isinstance(tier_name, str) or not tier_name.strip():
                raise StrictYamlError(f"'{path}' tier name must be a non-empty string.")
            if not isinstance(tier_roles, list) or not tier_roles:
                raise StrictYamlError(f"'{path}' tiers.{tier_name} must be a non-empty list of role names.")
            for r in tier_roles:
                if not isinstance(r, str) or not _ROLE_IDENT_RE.fullmatch(r):
                    raise StrictYamlError(f"'{path}' tiers.{tier_name} contains invalid role identifier {r!r}.")
                roles.add(r)

    if "gateway" in doc:
        gateway = doc["gateway"]
        if not isinstance(gateway, dict):
            raise StrictYamlError(f"'{path}' field 'gateway' must be a mapping.")
        if "groups" in gateway:
            groups = gateway["groups"]
            if not isinstance(groups, dict):
                raise StrictYamlError(f"'{path}' field 'gateway.groups' must be a mapping.")
            for gname, gspec in groups.items():
                if not isinstance(gspec, dict):
                    raise StrictYamlError(f"'{path}' gateway.groups.{gname} must be a mapping.")
                if "roles" in gspec:
                    g_roles = gspec["roles"]
                    if not isinstance(g_roles, list) or not g_roles:
                        raise StrictYamlError(f"'{path}' gateway.groups.{gname}.roles must be a non-empty list.")
                    for r in g_roles:
                        if not isinstance(r, str) or not _ROLE_IDENT_RE.fullmatch(r):
                            raise StrictYamlError(f"'{path}' gateway.groups.{gname}.roles contains invalid role {r!r}.")
                        roles.add(r)

    if not roles:
        raise StrictYamlError(f"'{path}' yielded zero canonical roles from 'tiers' / 'gateway.groups' (fail-closed).")
    return roles
