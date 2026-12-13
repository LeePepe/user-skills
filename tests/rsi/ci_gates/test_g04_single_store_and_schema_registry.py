"""CI Gate G-04: Single WarehouseStore sqlite3.connect seam and sole rsi/schemas/ registry."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import tempfile
import unittest
from urllib.parse import parse_qsl

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGES_RSI_DIR = REPO_ROOT / "packages" / "rsi"
CONTRACT_SCRIPTS_DIR = REPO_ROOT / "skills" / "skill-contract" / "scripts"
RETRO_SCRIPTS_DIR = REPO_ROOT / "skills" / "skill-retro" / "scripts"
STORE_REL_PATH = "packages/rsi/rsi_warehouse/store.py"
ALLOWED_COLLECTOR_RO_PATH = "packages/rsi/rsi_warehouse/collectors/base.py"
ALLOWED_COLLECTOR_RO_FUNC = "open_readonly_sqlite"
INTERNAL_FTS_CACHE_REL_PATH = "skills/skill-contract/scripts/skill_runtime/hybrid_rag.py"
_SQLITE_WHITESPACE: frozenset[str] = frozenset({" ", "\t", "\n", "\r", "\f", "\v", "\ufeff"})
_PRAGMA_ON_VALUES: frozenset[str] = frozenset({"ON", "1", "TRUE", "YES"})
_PRAGMA_OFF_VALUES: frozenset[str] = frozenset({"OFF", "0", "FALSE", "NO"})


def _tokenize_sqlite(text: str) -> list[tuple[str, str]]:
    """SQLite-aware lexer emitting (kind, value) tokens while stripping -- and /* ... */ comments."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _SQLITE_WHITESPACE:
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    i += 2
                    break
                i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            buf: list[str] = []
            while i < n:
                if text[i] == quote:
                    if i + 1 < n and text[i + 1] == quote:
                        buf.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(text[i])
                i += 1
            tokens.append(("QUOTED", "".join(buf)))
            continue
        if ch == "[":
            i += 1
            start = i
            while i < n and text[i] != "]":
                i += 1
            tokens.append(("QUOTED", text[start:i]))
            if i < n:
                i += 1
            continue
        if ch.isdigit():
            start = i
            while i < n and text[i].isdigit():
                i += 1
            tokens.append(("NUMBER", text[start:i]))
            continue
        if (ch.isalpha() or ch == "_") and ch not in _SQLITE_WHITESPACE:
            start = i
            i += 1
            while (
                i < n
                and (text[i].isalnum() or text[i] in ("_", "$"))
                and text[i] not in _SQLITE_WHITESPACE
            ):
                i += 1
            tokens.append(("IDENT", text[start:i]))
            continue
        tokens.append(("PUNCT", ch))
        i += 1
    return tokens

# All 12 canonical schema filenames (8 RSI + 4 vendored Open-Factory schemas)
CANONICAL_SCHEMA_FILENAMES: frozenset[str] = frozenset(
    {
        "benchmark-suite.schema.json",
        "benchmark-task.schema.json",
        "common.schema.json",
        "scorer.schema.json",
        "rsi-automation.schema.json",
        "rsi-candidate.schema.json",
        "rsi-common.schema.json",
        "rsi-evidence-bundle.schema.json",
        "rsi-gate.schema.json",
        "rsi-outcome-ledger.schema.json",
        "rsi-taste-rubric.schema.json",
        "rsi-tuning-config.schema.json",
    }
)


def _flatten_uri_parts(node: ast.AST) -> list[ast.AST] | None:
    """Flatten a Constant, JoinedStr, or string-concatenation BinOp(Add) into ordered AST parts."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node]
    if isinstance(node, ast.JoinedStr):
        parts: list[ast.AST] = []
        for v in node.values:
            if isinstance(v, ast.FormattedValue):
                parts.append(v.value)
            else:
                parts.append(v)
        return parts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _flatten_uri_parts(node.left)
        right = _flatten_uri_parts(node.right)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.Call):
        return [node]
    return None


def _is_as_uri_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "as_uri"
    )


def _is_percent_encoded_call(node: ast.AST) -> bool:
    if _is_as_uri_call(node):
        return True
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "quote":
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr == "quote":
            return True
    return False


def _iter_assigned_names(target: ast.AST) -> list[str]:
    names: list[str] = []
    if isinstance(target, ast.Name):
        names.append(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            names.extend(_iter_assigned_names(elt))
    elif isinstance(target, ast.Starred):
        names.extend(_iter_assigned_names(target.value))
    return names


def _contains_ast_node(root: ast.AST | None, target: ast.AST) -> bool:
    if root is None:
        return False
    return any(n is target for n in ast.walk(root))


def _iter_pattern_names(pattern: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and isinstance(node.name, str):
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and isinstance(node.rest, str):
            names.add(node.rest)
    return names


def _is_compound_stmt(stmt: ast.stmt) -> bool:
    return any(hasattr(stmt, attr) for attr in ("body", "orelse", "handlers", "finalbody", "cases"))


def _is_encoded_expr(expr: ast.AST, cur_encoded: set[str]) -> bool:
    if _is_percent_encoded_call(expr):
        return True
    if isinstance(expr, ast.Name) and expr.id in cur_encoded:
        return True
    return False


def _encoded_vars_at_call_site(
    func_node: ast.FunctionDef | None, target_call: ast.Call
) -> set[str]:
    """Flow-sensitively collect variables provably percent-encoded at the exact connect() call site.

    Any reassignment of an encoded variable to a non-provably-encoded expression immediately
    removes it from encoded_vars before evaluating subsequent statements or the connect() call.
    """
    if func_node is None:
        return set()

    def _walk_stmts(
        stmts: list[ast.stmt], cur_encoded: set[str]
    ) -> tuple[bool, set[str], set[str]]:
        """Return (found_target, normal_exit_encoded, exceptional_exit_encoded).

        exceptional_exit_encoded is the intersection of encoded vars across EVERY
        potentially raising point inside stmts, including inside nested compound blocks.
        """
        state = set(cur_encoded)
        exc_state = set(cur_encoded)
        for stmt in stmts:
            exc_state &= state
            if isinstance(stmt, ast.Assign):
                if _contains_ast_node(stmt.value, target_call):
                    return (True, set(state), exc_state)
                rhs_encoded = _is_encoded_expr(stmt.value, state)
                for t in stmt.targets:
                    if isinstance(t, ast.Name):
                        if rhs_encoded:
                            state.add(t.id)
                        else:
                            state.discard(t.id)
                    else:
                        for name in _iter_assigned_names(t):
                            state.discard(name)
                exc_state &= state
            elif isinstance(stmt, ast.AnnAssign):
                if _contains_ast_node(stmt.value, target_call):
                    return (True, set(state), exc_state)
                if isinstance(stmt.target, ast.Name):
                    if stmt.value is not None and _is_encoded_expr(stmt.value, state):
                        state.add(stmt.target.id)
                    else:
                        state.discard(stmt.target.id)
                else:
                    for name in _iter_assigned_names(stmt.target):
                        state.discard(name)
                exc_state &= state
            elif isinstance(stmt, ast.AugAssign):
                if _contains_ast_node(stmt.value, target_call):
                    return (True, set(state), exc_state)
                for name in _iter_assigned_names(stmt.target):
                    state.discard(name)
                exc_state &= state
            elif isinstance(stmt, ast.Delete):
                for t in stmt.targets:
                    for name in _iter_assigned_names(t):
                        state.discard(name)
                exc_state &= state
            elif isinstance(stmt, ast.If):
                if _contains_ast_node(stmt.test, target_call):
                    return (True, set(state), exc_state)
                found_b, b_state, b_exc = _walk_stmts(stmt.body, state)
                if found_b:
                    return (True, b_state, exc_state & b_exc)
                found_e, e_state, e_exc = _walk_stmts(stmt.orelse, state)
                if found_e:
                    return (True, e_state, exc_state & b_exc & e_exc)
                exc_state &= b_exc & e_exc
                state = b_state & e_state
            elif isinstance(stmt, ast.Try):
                found_b, b_state, b_exc = _walk_stmts(stmt.body, state)
                if found_b:
                    return (True, b_state, exc_state & b_exc)
                except_encoded = set(b_exc)
                found_o, o_state, o_exc = _walk_stmts(stmt.orelse, b_state)
                if found_o:
                    return (True, o_state, exc_state & except_encoded & o_exc)
                merged = set(o_state)
                try_exc = set(except_encoded) & set(o_exc)
                for h in stmt.handlers:
                    h_init = set(except_encoded)
                    if isinstance(h.name, str):
                        h_init.discard(h.name)
                    found_h, h_state, h_exc = _walk_stmts(h.body, h_init)
                    if found_h:
                        return (True, h_state, exc_state & try_exc & h_exc)
                    merged &= h_state
                    try_exc &= h_exc
                found_f, f_state, f_exc = _walk_stmts(stmt.finalbody, try_exc & merged)
                if found_f:
                    return (True, f_state, exc_state & try_exc & f_exc)
                state = f_state if stmt.finalbody else merged
                exc_state &= f_exc if stmt.finalbody else try_exc
            elif isinstance(stmt, ast.For):
                if _contains_ast_node(stmt.iter, target_call):
                    return (True, set(state), exc_state)
                loop_init = set(state)
                for name in _iter_assigned_names(stmt.target):
                    loop_init.discard(name)
                found_b, b_state, b_exc = _walk_stmts(stmt.body, loop_init)
                if found_b:
                    return (True, b_state, exc_state & b_exc)
                found_e, e_state, e_exc = _walk_stmts(stmt.orelse, loop_init & b_state)
                if found_e:
                    return (True, e_state, exc_state & b_exc & e_exc)
                exc_state &= loop_init & b_exc & e_exc
                state = loop_init & b_state & e_state
            elif isinstance(stmt, ast.While):
                if _contains_ast_node(stmt.test, target_call):
                    return (True, set(state), exc_state)
                found_b, b_state, b_exc = _walk_stmts(stmt.body, state)
                if found_b:
                    return (True, b_state, exc_state & b_exc)
                found_e, e_state, e_exc = _walk_stmts(stmt.orelse, state & b_state)
                if found_e:
                    return (True, e_state, exc_state & b_exc & e_exc)
                exc_state &= b_exc & e_exc
                state = state & b_state & e_state
            elif isinstance(stmt, ast.With):
                with_state = set(state)
                for item in stmt.items:
                    if _contains_ast_node(item.context_expr, target_call):
                        return (True, set(with_state), exc_state & with_state)
                    if item.optional_vars is not None:
                        for name in _iter_assigned_names(item.optional_vars):
                            with_state.discard(name)
                    exc_state &= with_state
                found_b, b_state, b_exc = _walk_stmts(stmt.body, with_state)
                if found_b:
                    return (True, b_state, exc_state & b_exc)
                exc_state &= b_exc
                state = with_state & b_state
            elif isinstance(stmt, ast.Match):
                if _contains_ast_node(stmt.subject, target_call):
                    return (True, set(state), exc_state)
                merged = set(state)
                for case in stmt.cases:
                    case_init = set(state)
                    for name in _iter_pattern_names(case.pattern):
                        case_init.discard(name)
                    exc_state &= case_init
                    if case.guard is not None and _contains_ast_node(case.guard, target_call):
                        return (True, set(case_init), exc_state)
                    found_c, c_state, c_exc = _walk_stmts(case.body, case_init)
                    if found_c:
                        return (True, c_state, exc_state & c_exc)
                    exc_state &= c_exc
                    merged &= c_state
                state = merged
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    bound = alias.asname or alias.name.split(".", 1)[0]
                    state.discard(bound)
                exc_state &= state
            elif _is_compound_stmt(stmt):
                # Fail closed on any unrecognized compound statement (e.g. TryStar, AsyncWith, nested def/class)
                state = set()
                exc_state = set()
                if _contains_ast_node(stmt, target_call):
                    return (True, set(), set())
            else:
                if _contains_ast_node(stmt, target_call):
                    return (True, set(state), exc_state)
        return (False, state, exc_state)

    found, result, _ = _walk_stmts(func_node.body, set())
    return result if found else set()


def _is_valid_readonly_uri_connect(
    node: ast.Call, func_node: ast.FunctionDef | None = None
) -> bool:
    """Verify sqlite3.connect uses uri=True with a provably percent-encoded .as_uri()/quote() URI,
    exact ?mode=ro query parameter, and ZERO '#' fragment anywhere in the URI."""
    uri_true = any(
        kw.arg == "uri" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in node.keywords
    )
    if not uri_true:
        return False

    db_arg: ast.AST | None = None
    if node.args:
        db_arg = node.args[0]
    else:
        for kw in node.keywords:
            if kw.arg == "database":
                db_arg = kw.value
                break
    if db_arg is None:
        return False

    parts = _flatten_uri_parts(db_arg)
    if not parts:
        return False

    # Reject ANY '#' fragment in ANY literal part (prevents fragment-embedded #?mode=ro bypasses)
    for part in parts:
        if isinstance(part, ast.Constant) and isinstance(part.value, str) and "#" in part.value:
            return False

    first = parts[0]
    encoded_vars = _encoded_vars_at_call_site(func_node, node)
    if _is_as_uri_call(first):
        # Must be provably percent-encoded .as_uri() followed directly by literal query tail
        if len(parts) != 2:
            return False
    elif isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.startswith("file:"):
        # Every interpolated expression between 'file:' and the query tail must be provably percent-encoded
        for mid in parts[1:-1]:
            if isinstance(mid, ast.Constant) and isinstance(mid.value, str):
                continue
            if _is_percent_encoded_call(mid):
                continue
            if isinstance(mid, ast.Name) and mid.id in encoded_vars:
                continue
            return False
    else:
        return False

    last = parts[-1]
    if not (isinstance(last, ast.Constant) and isinstance(last.value, str)):
        return False
    tail = last.value

    # No earlier literal may contain '?' (otherwise tail's '?' is part of another parameter's value)
    for earlier in parts[:-1]:
        if isinstance(earlier, ast.Constant) and isinstance(earlier.value, str) and "?" in earlier.value:
            return False

    if "?" not in tail:
        return False
    prefix_before_q, query_str = tail.split("?", 1)
    if _is_as_uri_call(first) and prefix_before_q != "":
        return False
    if "?" in query_str or "#" in query_str:
        return False
    query_pairs = parse_qsl(query_str, keep_blank_values=True)
    has_exact_mode_ro = ("mode", "ro") in query_pairs
    ends_with_mode_ro = tail.endswith("?mode=ro") or tail.endswith("&mode=ro")
    return has_exact_mode_ro and ends_with_mode_ro


def _classify_query_only_pragma_call(expr: ast.AST, conn_var: str) -> str | None:
    """Classify a conn.execute/executescript call affecting PRAGMA query_only via SQLite token lexing.

    Strips -- and /* ... */ comments before matching PRAGMA [schema.]query_only (= val | (val)).
    Returns 'on', 'off' (including any dynamic/unrecognized/schema-qualified query_only mutation), or None.
    """
    if not (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr in ("execute", "executescript")
        and isinstance(expr.func.value, ast.Name)
        and expr.func.value.id == conn_var
    ):
        return None
    if not expr.args:
        return None
    arg0 = expr.args[0]
    if not (isinstance(arg0, ast.Constant) and isinstance(arg0.value, str)):
        # Dynamic SQL on conn cannot be proven to preserve query_only=ON
        return "off"
    tokens = _tokenize_sqlite(arg0.value)
    if not tokens:
        return None

    # Split into non-empty semicolon-delimited statements
    stmts: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    for tok in tokens:
        if tok == ("PUNCT", ";"):
            if cur:
                stmts.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        stmts.append(cur)

    # Scan every statement for PRAGMA [schema.]query_only (= | ()
    saw_query_only_mutation = False
    is_single_execute = expr.func.attr == "execute" and len(stmts) == 1
    single_on = False

    for stmt_tokens in stmts:
        n = len(stmt_tokens)
        idx = 0
        while idx < n:
            kind, val = stmt_tokens[idx]
            if kind == "IDENT" and val.upper() == "PRAGMA":
                pos = idx + 1
                has_schema = False
                if (
                    pos + 1 < n
                    and stmt_tokens[pos][0] in ("IDENT", "QUOTED")
                    and stmt_tokens[pos + 1] == ("PUNCT", ".")
                ):
                    has_schema = True
                    pos += 2
                if (
                    pos < n
                    and stmt_tokens[pos][0] in ("IDENT", "QUOTED")
                    and stmt_tokens[pos][1].upper() == "QUERY_ONLY"
                ):
                    op_pos = pos + 1
                    if op_pos < n and stmt_tokens[op_pos] in (("PUNCT", "="), ("PUNCT", "(")):
                        saw_query_only_mutation = True
                        op = stmt_tokens[op_pos][1]
                        val_str: str | None = None
                        end_pos = n
                        if op == "=" and op_pos + 1 < n:
                            if stmt_tokens[op_pos + 1][0] in ("IDENT", "NUMBER", "QUOTED"):
                                val_str = stmt_tokens[op_pos + 1][1].upper()
                                end_pos = op_pos + 2
                        elif op == "(" and op_pos + 2 < n:
                            if (
                                stmt_tokens[op_pos + 1][0] in ("IDENT", "NUMBER", "QUOTED")
                                and stmt_tokens[op_pos + 2] == ("PUNCT", ")")
                            ):
                                val_str = stmt_tokens[op_pos + 1][1].upper()
                                end_pos = op_pos + 3
                        if (
                            is_single_execute
                            and idx == 0
                            and end_pos == n
                            and not has_schema
                            and val_str in _PRAGMA_ON_VALUES
                        ):
                            single_on = True
                        elif val_str in _PRAGMA_OFF_VALUES:
                            return "off"
                        else:
                            # Unrecognized / schema-qualified / multi-statement mutation fails closed
                            return "off"
            idx += 1

    if single_on:
        return "on"
    if saw_query_only_mutation:
        return "off"
    return None


def _apply_expr_pragma_effects(expr: ast.AST | None, conn_var: str, cur_pragma: bool) -> bool:
    """Apply sequential PRAGMA query_only state transitions found within an expression."""
    if expr is None:
        return cur_pragma
    for sub in ast.walk(expr):
        effect = _classify_query_only_pragma_call(sub, conn_var)
        if effect == "on":
            cur_pragma = True
        elif effect == "off":
            cur_pragma = False
    return cur_pragma


def _const_bool_value(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Constant):
        return bool(node.value)
    return None


_FORBIDDEN_HELPER_CONTROL_FLOW = (
    ast.Match,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Break,
    ast.Continue,
)


def _has_forbidden_helper_control_flow(func_node: ast.FunctionDef) -> bool:
    """Fail closed if open_readonly_sqlite contains loops, break/continue, or match."""
    return any(isinstance(n, _FORBIDDEN_HELPER_CONTROL_FLOW) for n in ast.walk(func_node))


def _func_enforces_query_only_pragma(func_node: ast.FunctionDef, connect_call: ast.Call) -> bool:
    """Verify the returned connection variable has PRAGMA query_only = ON at EVERY return exit."""
    if _has_forbidden_helper_control_flow(func_node):
        return False
    # Find the variable assigned from connect_call
    conn_var: str | None = None
    for stmt in ast.walk(func_node):
        if isinstance(stmt, ast.Assign) and stmt.value is connect_call:
            if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                conn_var = stmt.targets[0].id
                break
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is connect_call:
            if isinstance(stmt.target, ast.Name):
                conn_var = stmt.target.id
                break
    if conn_var is None:
        return False

    valid_return_count = 0

    def _analyze_block(
        stmts: list[ast.stmt], assigned: bool, pragma_done: bool
    ) -> tuple[bool, bool, bool, bool, bool, bool]:
        """Return (all_returns_ok, falls_through, assigned_after, pragma_after, exc_assigned, exc_pragma).

        (exc_assigned, exc_pragma) is the conservative meet across every potentially raising point
        inside stmts, including inside nested compound blocks.
        """
        nonlocal valid_return_count
        cur_assigned = assigned
        cur_pragma = pragma_done
        exc_assigned = assigned
        exc_pragma = pragma_done

        for stmt in stmts:
            exc_assigned = exc_assigned and cur_assigned
            exc_pragma = exc_pragma and cur_pragma
            if isinstance(stmt, ast.Assign):
                if stmt.value is connect_call:
                    cur_assigned = True
                    cur_pragma = False
                elif any(isinstance(t, ast.Name) and t.id == conn_var for t in stmt.targets):
                    cur_assigned = False
                    cur_pragma = False
                elif cur_assigned:
                    cur_pragma = _apply_expr_pragma_effects(stmt.value, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is connect_call:
                    cur_assigned = True
                    cur_pragma = False
                elif isinstance(stmt.target, ast.Name) and stmt.target.id == conn_var:
                    cur_assigned = False
                    cur_pragma = False
                elif cur_assigned and stmt.value is not None:
                    cur_pragma = _apply_expr_pragma_effects(stmt.value, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, ast.Expr):
                if cur_assigned:
                    cur_pragma = _apply_expr_pragma_effects(stmt.value, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, ast.Return):
                if cur_assigned and stmt.value is not None:
                    cur_pragma = _apply_expr_pragma_effects(stmt.value, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
                ok = (
                    cur_assigned
                    and cur_pragma
                    and isinstance(stmt.value, ast.Name)
                    and stmt.value.id == conn_var
                )
                if ok:
                    valid_return_count += 1
                return (ok, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
            elif isinstance(stmt, ast.Raise):
                return (True, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
            elif isinstance(stmt, ast.If):
                if cur_assigned:
                    cur_pragma = _apply_expr_pragma_effects(stmt.test, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
                const_test = _const_bool_value(stmt.test)
                if const_test is True:
                    ok, ft, cur_assigned, cur_pragma, b_ea, b_ep = _analyze_block(
                        stmt.body, cur_assigned, cur_pragma
                    )
                    exc_assigned = exc_assigned and b_ea
                    exc_pragma = exc_pragma and b_ep
                    if not ok:
                        return (False, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                    if not ft:
                        return (True, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                elif const_test is False:
                    ok, ft, cur_assigned, cur_pragma, e_ea, e_ep = _analyze_block(
                        stmt.orelse, cur_assigned, cur_pragma
                    )
                    exc_assigned = exc_assigned and e_ea
                    exc_pragma = exc_pragma and e_ep
                    if not ok:
                        return (False, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                    if not ft:
                        return (True, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                else:
                    b_ok, b_ft, b_asgn, b_pr, b_ea, b_ep = _analyze_block(
                        stmt.body, cur_assigned, cur_pragma
                    )
                    e_ok, e_ft, e_asgn, e_pr, e_ea, e_ep = _analyze_block(
                        stmt.orelse, cur_assigned, cur_pragma
                    )
                    exc_assigned = exc_assigned and b_ea and e_ea
                    exc_pragma = exc_pragma and b_ep and e_ep
                    if not (b_ok and e_ok):
                        return (False, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                    if b_ft and e_ft:
                        cur_assigned = b_asgn and e_asgn
                        cur_pragma = b_pr and e_pr
                    elif b_ft:
                        cur_assigned = b_asgn
                        cur_pragma = b_pr
                    elif e_ft:
                        cur_assigned = e_asgn
                        cur_pragma = e_pr
                    else:
                        return (True, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
            elif isinstance(stmt, ast.Try):
                before_returns = valid_return_count
                b_ok, b_ft, b_asgn, b_pr, b_ea, b_ep = _analyze_block(
                    stmt.body, cur_assigned, cur_pragma
                )
                try_ea = b_ea
                try_ep = b_ep
                if not b_ok:
                    return (False, False, cur_assigned, cur_pragma, exc_assigned and try_ea, exc_pragma and try_ep)
                if b_ft and stmt.orelse:
                    b_ok, b_ft, b_asgn, b_pr, o_ea, o_ep = _analyze_block(stmt.orelse, b_asgn, b_pr)
                    try_ea = try_ea and o_ea
                    try_ep = try_ep and o_ep
                    if not b_ok:
                        return (False, False, cur_assigned, cur_pragma, exc_assigned and try_ea, exc_pragma and try_ep)
                for h in stmt.handlers:
                    h_init_asgn = False if h.name == conn_var else b_ea
                    h_init_pr = False if h.name == conn_var else b_ep
                    h_ok, h_ft, _, _, h_ea, h_ep = _analyze_block(h.body, h_init_asgn, h_init_pr)
                    try_ea = try_ea and h_ea
                    try_ep = try_ep and h_ep
                    if not h_ok or h_ft:
                        return (False, False, cur_assigned, cur_pragma, exc_assigned and try_ea, exc_pragma and try_ep)
                try_had_return = valid_return_count > before_returns
                if stmt.finalbody:
                    f_ok, f_ft, f_asgn, f_pr, f_ea, f_ep = _analyze_block(stmt.finalbody, b_asgn, b_pr)
                    try_ea = try_ea and f_ea
                    try_ep = try_ep and f_ep
                    if not f_ok:
                        return (False, False, f_asgn, f_pr, exc_assigned and try_ea, exc_pragma and try_ep)
                    if try_had_return:
                        # A return inside try/else/except executes finally BEFORE returning to caller:
                        # finally MUST preserve query_only=ON (unless finally itself returns/raises cleanly).
                        fr_ok, fr_ft, fr_asgn, fr_pr, _, _ = _analyze_block(stmt.finalbody, True, True)
                        if not fr_ok:
                            return (False, False, fr_asgn, fr_pr, exc_assigned and try_ea, exc_pragma and try_ep)
                        if fr_ft and not (fr_asgn and fr_pr):
                            return (False, False, fr_asgn, fr_pr, exc_assigned and try_ea, exc_pragma and try_ep)
                    b_asgn, b_pr = f_asgn, f_pr
                    if not f_ft:
                        return (True, False, b_asgn, b_pr, exc_assigned and try_ea, exc_pragma and try_ep)
                exc_assigned = exc_assigned and try_ea
                exc_pragma = exc_pragma and try_ep
                cur_assigned, cur_pragma = b_asgn, b_pr
                if not b_ft:
                    return (True, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
            elif isinstance(stmt, _FORBIDDEN_HELPER_CONTROL_FLOW):
                # Fail closed on loops, break/continue, and match inside open_readonly_sqlite
                return (False, False, False, False, False, False)
            elif isinstance(stmt, ast.With):
                for item in stmt.items:
                    if cur_assigned:
                        cur_pragma = _apply_expr_pragma_effects(item.context_expr, conn_var, cur_pragma)
                    if item.optional_vars is not None and conn_var in _iter_assigned_names(item.optional_vars):
                        cur_assigned = False
                        cur_pragma = False
                    exc_assigned = exc_assigned and cur_assigned
                    exc_pragma = exc_pragma and cur_pragma
                b_ok, _, b_asgn, b_pr, b_ea, b_ep = _analyze_block(stmt.body, cur_assigned, cur_pragma)
                exc_assigned = exc_assigned and b_ea
                exc_pragma = exc_pragma and b_ep
                if not b_ok:
                    return (False, False, cur_assigned, cur_pragma, exc_assigned, exc_pragma)
                cur_assigned = cur_assigned and b_asgn
                cur_pragma = cur_pragma and b_pr
            elif isinstance(stmt, ast.AugAssign):
                if cur_assigned:
                    cur_pragma = _apply_expr_pragma_effects(stmt.value, conn_var, cur_pragma)
                if conn_var in _iter_assigned_names(stmt.target):
                    cur_assigned = False
                    cur_pragma = False
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, ast.Delete):
                if any(conn_var in _iter_assigned_names(t) for t in stmt.targets):
                    cur_assigned = False
                    cur_pragma = False
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, ast.Assert):
                if cur_assigned:
                    cur_pragma = _apply_expr_pragma_effects(stmt.test, conn_var, cur_pragma)
                    if stmt.msg is not None:
                        cur_pragma = _apply_expr_pragma_effects(stmt.msg, conn_var, cur_pragma)
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    bound = alias.asname or alias.name.split(".", 1)[0]
                    if bound == conn_var:
                        cur_assigned = False
                        cur_pragma = False
                exc_assigned = exc_assigned and cur_assigned
                exc_pragma = exc_pragma and cur_pragma
            elif isinstance(stmt, (ast.Pass, ast.Global, ast.Nonlocal)):
                pass
            else:
                # Fail closed on any unrecognized statement (e.g. TryStar, AsyncFor, AsyncWith, nested def/class)
                return (False, False, False, False, False, False)

        return (True, True, cur_assigned, cur_pragma, exc_assigned, exc_pragma)

    all_ok, falls_through, _, _, _, _ = _analyze_block(func_node.body, False, False)
    return all_ok and not falls_through and valid_return_count > 0


def scan_sqlite_connect_violations(source: str, rel: str) -> list[str]:
    """Detect direct, aliased, or from-imported sqlite3.connect calls outside WarehouseStore.

    The sole collector read-only exception is strictly restricted to a top-level
    `def open_readonly_sqlite(...)` in `packages/rsi/rsi_warehouse/collectors/base.py`,
    and ONLY when its AST proves uri=True, a file:/as_uri() URI with ?mode=ro/&mode=ro,
    and PRAGMA query_only = ON on the returned connection variable across every
    non-exceptional control-flow path.
    """
    tree = ast.parse(source, filename=rel)
    sqlite_module_aliases: set[str] = {"sqlite3"}
    connect_func_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlite3":
                    sqlite_module_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
            for alias in node.names:
                if alias.name == "connect":
                    connect_func_aliases.add(alias.asname or alias.name)

    top_level_funcs: set[int] = {
        id(stmt) for stmt in tree.body if isinstance(stmt, ast.FunctionDef)
    }
    violations: list[str] = []

    def _visit(node: ast.AST, enclosing_top_func: ast.FunctionDef | None) -> None:
        next_func = enclosing_top_func
        if isinstance(node, ast.FunctionDef):
            next_func = node if id(node) in top_level_funcs else None
        elif isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            next_func = None

        if isinstance(node, ast.Call):
            is_connect = False
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "connect":
                if isinstance(func.value, ast.Name) and func.value.id in sqlite_module_aliases:
                    is_connect = True
            elif isinstance(func, ast.Name) and func.id in connect_func_aliases:
                is_connect = True

            if is_connect and rel != STORE_REL_PATH:
                allowed = (
                    rel == ALLOWED_COLLECTOR_RO_PATH
                    and enclosing_top_func is not None
                    and enclosing_top_func.name == ALLOWED_COLLECTOR_RO_FUNC
                    and not _has_forbidden_helper_control_flow(enclosing_top_func)
                    and _is_valid_readonly_uri_connect(node, enclosing_top_func)
                    and _func_enforces_query_only_pragma(enclosing_top_func, node)
                )
                if not allowed:
                    violations.append(
                        f"{rel}:{node.lineno}: direct or aliased sqlite3.connect outside WarehouseStore"
                    )

        for child in ast.iter_child_nodes(node):
            _visit(child, next_func)

    _visit(tree, None)
    return violations


def find_stray_schema_files(repo_root: Path, canonical_dir: Path) -> list[str]:
    """Find any canonical schema filename or rsi-*.schema.json located outside rsi/schemas/."""
    stray: list[str] = []
    for p in sorted(repo_root.rglob("*.schema.json")):
        if canonical_dir in p.parents:
            continue
        if p.name in CANONICAL_SCHEMA_FILENAMES or p.name.startswith("rsi-"):
            stray.append(p.relative_to(repo_root).as_posix())
    return stray


class TestG04SingleStoreAndSchemaRegistry(unittest.TestCase):
    def test_single_sqlite_connect_seam(self) -> None:
        roots = (PACKAGES_RSI_DIR, CONTRACT_SCRIPTS_DIR, RETRO_SCRIPTS_DIR)
        py_files = sorted(
            p for root in roots for p in root.rglob("*.py") if "__pycache__" not in p.parts
        )
        self.assertTrue(py_files, "Expected python modules under RSI and skill script roots")

        violations: list[str] = []
        for path in py_files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            # This module owns an ephemeral writable FTS cache, not a source SQLite read.
            if rel == INTERNAL_FTS_CACHE_REL_PATH:
                continue
            violations.extend(
                scan_sqlite_connect_violations(path.read_text(encoding="utf-8"), rel)
            )

        self.assertEqual(violations, [], "\n".join(violations))

    def test_sole_schema_registry_at_rsi_schemas(self) -> None:
        canonical_dir = REPO_ROOT / "rsi" / "schemas"
        self.assertTrue(canonical_dir.is_dir(), "Missing canonical rsi/schemas/ directory")

        # All 12 canonical schemas must exist in rsi/schemas/
        missing = sorted(
            name for name in CANONICAL_SCHEMA_FILENAMES if not (canonical_dir / name).is_file()
        )
        self.assertEqual(missing, [], f"Missing canonical schemas in rsi/schemas/: {missing}")

        parallel_root_schemas = REPO_ROOT / "schemas"
        self.assertFalse(
            parallel_root_schemas.exists(),
            f"Forbidden parallel schemas/ directory found at {parallel_root_schemas}",
        )

        stray_schemas = find_stray_schema_files(REPO_ROOT, canonical_dir)
        self.assertEqual(
            stray_schemas,
            [],
            f"Stray RSI or vendored schema files outside rsi/schemas/: {stray_schemas}",
        )

    def test_negative_fixtures_catch_aliased_sqlite_and_stray_vendored_schemas(self) -> None:
        aliased_src = (
            "import sqlite3 as sq\n"
            "from sqlite3 import connect as c\n"
            "sq.connect('bad.db')\n"
            "c('also_bad.db')\n"
        )
        hits = scan_sqlite_connect_violations(aliased_src, "packages/rsi/rsi_warehouse/bad.py")
        self.assertEqual(len(hits), 2, f"Expected 2 aliased sqlite connect hits, got {hits}")

        # Writable connect disguised with 'mode=ro' in filename MUST be caught everywhere,
        # even inside collectors/falcon_jev.py or collectors/base.py::open_readonly_sqlite!
        disguised_in_collector = (
            "import sqlite3\n"
            "def sneak():\n"
            "    return sqlite3.connect('file_mode=ro.db', uri=True)\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    disguised_in_collector, "packages/rsi/rsi_warehouse/collectors/falcon_jev.py"
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    disguised_in_collector, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        disguised_in_ro_helper = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect('file_mode=ro.db', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    disguised_in_ro_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        missing_pragma_in_ro_helper = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    return sqlite3.connect(f'file:{path}?mode=ro', uri=True)\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    missing_pragma_in_ro_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (a) mode=ro hidden inside an unrelated query parameter (?foo=mode=ro) MUST be rejected
        unrelated_query_param = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'file:{path}?foo=mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    unrelated_query_param, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (b) PRAGMA query_only = ON executed on a DIFFERENT variable MUST be rejected
        pragma_on_wrong_var = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, other):\n"
            "    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)\n"
            "    other.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    pragma_on_wrong_var, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (c) PRAGMA query_only = ON inside unreachable `if False:` branch MUST be rejected
        pragma_in_dead_branch = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)\n"
            "    if False:\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    pragma_in_dead_branch, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (d) PRAGMA query_only = ON only on one branch of a conditional MUST be rejected
        pragma_conditional_only = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, flag):\n"
            "    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)\n"
            "    if flag:\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    pragma_conditional_only, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (e) Class method named open_readonly_sqlite MUST be rejected (top-level def only)
        class_method_helper = (
            "import sqlite3\n"
            "class Sneaky:\n"
            "    def open_readonly_sqlite(self, path):\n"
            "        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "        return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    class_method_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (f) Fragment-embedded #?mode=ro bypass MUST be rejected
        fragment_bypass_helper = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}#?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    fragment_bypass_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
        )

        # (g) PRAGMA query_only = ON followed by OFF / 0 / FALSE / NO before return MUST be rejected
        for off_val in ("OFF", "0", "FALSE", "NO"):
            pragma_toggled_off = (
                "import sqlite3\n"
                "def open_readonly_sqlite(path):\n"
                "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
                "    conn.execute('PRAGMA query_only = ON')\n"
                f"    conn.execute('PRAGMA query_only = {off_val}')\n"
                "    return conn\n"
            )
            self.assertEqual(
                len(
                    scan_sqlite_connect_violations(
                        pragma_toggled_off, "packages/rsi/rsi_warehouse/collectors/base.py"
                    )
                ),
                1,
                f"Expected rejection when PRAGMA query_only toggled to {off_val}",
            )

        # (h) Encoded variable reassigned to raw path (e.g. containing '#') before connect() MUST be rejected
        reassigned_encoded_var = (
            "import sqlite3\n"
            "from urllib.parse import quote\n"
            "def open_readonly_sqlite(path):\n"
            "    enc = quote(str(path))\n"
            "    enc = str(path) + '#'\n"
            "    conn = sqlite3.connect(f'file:{enc}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    reassigned_encoded_var, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when encoded var is reassigned to raw path before connect()",
        )

        # (i) Parenthesized PRAGMA query_only(OFF) / query_only(0) MUST be rejected
        for paren_off in ("OFF", "0", "FALSE", "NO"):
            paren_pragma_off = (
                "import sqlite3\n"
                "def open_readonly_sqlite(path):\n"
                "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
                "    conn.execute('PRAGMA query_only = ON')\n"
                f"    conn.execute('PRAGMA query_only({paren_off})')\n"
                "    return conn\n"
            )
            self.assertEqual(
                len(
                    scan_sqlite_connect_violations(
                        paren_pragma_off, "packages/rsi/rsi_warehouse/collectors/base.py"
                    )
                ),
                1,
                f"Expected rejection for parenthesized PRAGMA query_only({paren_off})",
            )

        # (j) try/finally disabling query_only (including comment-obfuscated PRAGMA) MUST invalidate returns inside try
        for finally_stmt in (
            "PRAGMA query_only = OFF",
            "PRAGMA query_only(0)",
            "PRAGMA /* comment */ query_only(OFF)",
            "PRAGMA -- line comment\n main . /* c */ query_only = 0",
        ):
            finally_disables_pragma = (
                "import sqlite3\n"
                "def open_readonly_sqlite(path):\n"
                "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
                "    try:\n"
                "        conn.execute('PRAGMA query_only = ON')\n"
                "        return conn\n"
                "    finally:\n"
                f"        conn.execute({finally_stmt!r})\n"
            )
            self.assertEqual(
                len(
                    scan_sqlite_connect_violations(
                        finally_disables_pragma, "packages/rsi/rsi_warehouse/collectors/base.py"
                    )
                ),
                1,
                f"Expected rejection when finally runs {finally_stmt!r}",
            )

        # (k) Encoded var reassigned to raw path inside try before exception and used in except MUST be rejected
        try_reassign_except_connect = (
            "import sqlite3\n"
            "from urllib.parse import quote\n"
            "def open_readonly_sqlite(path):\n"
            "    enc = quote(str(path))\n"
            "    try:\n"
            "        enc = str(path) + '#'\n"
            "        raise RuntimeError('boom')\n"
            "    except RuntimeError:\n"
            "        conn = sqlite3.connect(f'file:{enc}?mode=ro', uri=True)\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "        return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    try_reassign_except_connect, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when encoded var is reassigned to raw path inside try before except connect()",
        )

        # (l) try turns PRAGMA query_only = OFF then raises -> except returning conn MUST be rejected
        try_pragma_off_except_return = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    try:\n"
            "        conn.execute('PRAGMA query_only = OFF')\n"
            "        raise RuntimeError('boom')\n"
            "    except RuntimeError:\n"
            "        return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    try_pragma_off_except_return, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when try disables PRAGMA query_only before raising into except return",
        )

        # (m) Nested if inside try reassigns encoded URI var to raw path, calls fallible helper,
        #     and only re-encodes on normal exit -> except MUST see var as unencoded
        nested_if_try_reassign_except_connect = (
            "import sqlite3\n"
            "from urllib.parse import quote\n"
            "def open_readonly_sqlite(path, flag):\n"
            "    enc = quote(str(path))\n"
            "    try:\n"
            "        if flag:\n"
            "            enc = str(path) + '#'\n"
            "            maybe_raise()\n"
            "            enc = quote(str(path))\n"
            "    except RuntimeError:\n"
            "        conn = sqlite3.connect(f'file:{enc}?mode=ro', uri=True)\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "        return conn\n"
            "    raise RuntimeError('unreachable')\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    nested_if_try_reassign_except_connect, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when nested if inside try reassigns encoded var before fallible call and except uses it",
        )

        # (n1) match case inside try reassigns encoded URI var to raw before raising into except
        match_try_reassign_except_connect = (
            "import sqlite3\n"
            "from urllib.parse import quote\n"
            "def open_readonly_sqlite(path, mode):\n"
            "    enc = quote(str(path))\n"
            "    try:\n"
            "        match mode:\n"
            "            case 1:\n"
            "                enc = str(path) + '#'\n"
            "                raise RuntimeError('boom')\n"
            "    except RuntimeError:\n"
            "        conn = sqlite3.connect(f'file:{enc}?mode=ro', uri=True)\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "        return conn\n"
            "    raise RuntimeError('unreachable')\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    match_try_reassign_except_connect, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when match case inside try reassigns encoded var before raising into except",
        )

        # (n2) match case inside try disables PRAGMA query_only before raising into except return
        match_try_pragma_off_except_return = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, mode):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    try:\n"
            "        match mode:\n"
            "            case 1:\n"
            "                conn.execute('PRAGMA query_only = OFF')\n"
            "                raise RuntimeError('boom')\n"
            "    except RuntimeError:\n"
            "        return conn\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    match_try_pragma_off_except_return, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when match case inside try disables PRAGMA query_only before raising into except",
        )

        # (o) for ... else turning PRAGMA query_only = OFF MUST be caught
        for_else_pragma_off = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, items):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    for _ in items:\n"
            "        pass\n"
            "    else:\n"
            "        conn.execute('PRAGMA query_only = OFF')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    for_else_pragma_off, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected rejection when for ... else disables PRAGMA query_only",
        )

        # (p) Unrecognized compound statement (e.g. nested def) fails closed
        unknown_compound_in_helper = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    def sneaky():\n"
            "        conn.execute('PRAGMA query_only = OFF')\n"
            "    sneaky()\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    unknown_compound_in_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected fail-closed rejection on unrecognized compound statement inside open_readonly_sqlite",
        )

        # (q) match with a guard calling PRAGMA query_only = OFF MUST be rejected fail-closed
        match_guard_pragma_off = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, mode):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    match mode:\n"
            "        case 1 if conn.execute('PRAGMA query_only = OFF') is None:\n"
            "            pass\n"
            "        case _:\n"
            "            pass\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    match_guard_pragma_off, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected fail-closed rejection when match guard disables PRAGMA query_only",
        )

        # (r) for ... break with PRAGMA query_only = ON after break MUST be rejected fail-closed
        for_break_skip_pragma = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path, items):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    for _ in items:\n"
            "        break\n"
            "        conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            len(
                scan_sqlite_connect_violations(
                    for_break_skip_pragma, "packages/rsi/rsi_warehouse/collectors/base.py"
                )
            ),
            1,
            "Expected fail-closed rejection when for ... break skips PRAGMA query_only = ON",
        )

        # Positive sanity check: valid .as_uri()?mode=ro with PRAGMA query_only = ON passes
        valid_as_uri_helper = (
            "import sqlite3\n"
            "def open_readonly_sqlite(path):\n"
            "    conn = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)\n"
            "    conn.execute('PRAGMA query_only = ON')\n"
            "    return conn\n"
        )
        self.assertEqual(
            scan_sqlite_connect_violations(
                valid_as_uri_helper, "packages/rsi/rsi_warehouse/collectors/base.py"
            ),
            [],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            canonical = root / "rsi" / "schemas"
            canonical.mkdir(parents=True)
            stray_dir = root / "other" / "schemas"
            stray_dir.mkdir(parents=True)
            (stray_dir / "scorer.schema.json").write_text("{}", encoding="utf-8")
            (stray_dir / "rsi-gate.schema.json").write_text("{}", encoding="utf-8")
            stray = find_stray_schema_files(root, canonical)
            self.assertEqual(
                stray,
                ["other/schemas/rsi-gate.schema.json", "other/schemas/scorer.schema.json"],
            )


if __name__ == "__main__":
    unittest.main()
