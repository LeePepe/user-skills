"""CI Gate G-01: Static ban on legacy references, DROP TABLE/VIEW, and upward warehouse imports."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGES_RSI_DIR = REPO_ROOT / "packages" / "rsi"
WAREHOUSE_DIR = PACKAGES_RSI_DIR / "rsi_warehouse"
WAREHOUSE_SQL_DIR = REPO_ROOT / "rsi" / "warehouse"
TESTS_RSI_DIR = REPO_ROOT / "tests" / "rsi"
_SELF_PATH = Path(__file__).resolve()

BANNED_LEGACY_RE = re.compile(
    r"\b("
    r"aidash|aidata|aidash_events|raven|gecko|hermes|multica|"
    r"skill_retro_core|skill_retro_probe|skill_retro_diagnostic|"
    r"multica_skills_autopilot|duckdb"
    r")\b",
    re.IGNORECASE,
)

BANNED_LEGACY_CASE_SENSITIVE_RE = re.compile(r"_BASELINE\b")

# Multiline-aware destructive DDL pattern for Python string literals (includes BOM whitespace)
BANNED_DROP_DDL_RE = re.compile(r"\bdrop[\s\ufeff]+(?:table|view)\b", re.IGNORECASE)

_SQLITE_WHITESPACE: frozenset[str] = frozenset({" ", "\t", "\n", "\r", "\f", "\v", "\ufeff"})

FORBIDDEN_WAREHOUSE_UPWARD_IMPORTS: frozenset[str] = frozenset(
    {"rsi_eval", "rsi_control", "rsi_evolution"}
)


def _iter_scan_files() -> list[Path]:
    files: list[Path] = []
    for base in (PACKAGES_RSI_DIR, WAREHOUSE_SQL_DIR, TESTS_RSI_DIR):
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if (
                p.is_file()
                and p.suffix in {".py", ".sql"}
                and "__pycache__" not in p.parts
                and p.resolve() != _SELF_PATH
            ):
                files.append(p)
    return files


def _tokenize_sql(text: str) -> list[tuple[str, str, int]]:
    """SQLite-aware lexer emitting (kind, value, lineno) tokens while stripping comments and quoted literals.

    Treats UTF-8 BOM (\\ufeff) alongside SQLite whitespace (space, \\t, \\n, \\r, \\f, \\v) as token
    separators so obfuscated DDL like `DROP\\ufeffTABLE` is tokenized as consecutive IDENT tokens.
    """
    tokens: list[tuple[str, str, int]] = []
    i = 0
    n = len(text)
    lineno = 1
    while i < n:
        ch = text[i]
        # Whitespace including UTF-8 BOM
        if ch in _SQLITE_WHITESPACE:
            if ch == "\n":
                lineno += 1
            i += 1
            continue
        # Line comment (-- ... \n)
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        # Block comment (/* ... */)
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    i += 2
                    break
                if text[i] == "\n":
                    lineno += 1
                i += 1
            continue
        # Single-quoted string literal ('...' with '' escapes)
        if ch == "'":
            start_line = lineno
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    lineno += 1
                if c == "'":
                    i += 1
                    if i < n and text[i] == "'":
                        i += 1
                        continue
                    break
                i += 1
            tokens.append(("QUOTED", "''", start_line))
            continue
        # Double-quoted identifier ("..." with "" escapes)
        if ch == '"':
            start_line = lineno
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    lineno += 1
                if c == '"':
                    i += 1
                    if i < n and text[i] == '"':
                        i += 1
                        continue
                    break
                i += 1
            tokens.append(("QUOTED", '""', start_line))
            continue
        # Backtick-quoted identifier (`...` with `` escapes)
        if ch == "`":
            start_line = lineno
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    lineno += 1
                if c == "`":
                    i += 1
                    if i < n and text[i] == "`":
                        i += 1
                        continue
                    break
                i += 1
            tokens.append(("QUOTED", "``", start_line))
            continue
        # Bracket-quoted identifier ([...])
        if ch == "[":
            start_line = lineno
            i += 1
            while i < n:
                c = text[i]
                if c == "\n":
                    lineno += 1
                if c == "]":
                    i += 1
                    break
                i += 1
            tokens.append(("QUOTED", "[]", start_line))
            continue
        # Bare identifier token
        if (ch.isalpha() or ch == "_") and ch not in _SQLITE_WHITESPACE:
            start = i
            start_line = lineno
            i += 1
            while i < n and (text[i].isalnum() or text[i] in ("_", "$")) and text[i] not in _SQLITE_WHITESPACE:
                i += 1
            tokens.append(("IDENT", text[start:i], start_line))
            continue
        # Any other punctuation/operator/number character
        tokens.append(("OTHER", ch, lineno))
        i += 1
    return tokens


def _find_destructive_drop_ddl(text: str) -> list[tuple[int, str]]:
    """Scan SQL text via SQLite token stream for destructive DROP TABLE / DROP VIEW DDL."""
    hits: list[tuple[int, str]] = []
    tokens = _tokenize_sql(text)
    for idx in range(len(tokens) - 1):
        kind1, val1, line1 = tokens[idx]
        kind2, val2, _ = tokens[idx + 1]
        if (
            kind1 == "IDENT"
            and val1.upper() == "DROP"
            and kind2 == "IDENT"
            and val2.upper() in {"TABLE", "VIEW"}
        ):
            hits.append((line1, f"{val1} {val2}"))
    return hits


def _has_destructive_drop_ddl(text: str) -> bool:
    return bool(_find_destructive_drop_ddl(text))


_MAX_CONST_EVAL_DEPTH = 8
_MAX_CONST_STR_LEN = 4096
_FORMAT_SPEC_RE = re.compile(
    r"^(?P<align>.?[<>=^])?(?P<sign>[+\- ])?(?P<z>z)?(?P<alt>#)?(?P<zero>0)?"
    r"(?P<width>\d+)?(?P<group>[_,])?(?:\.(?P<prec>\d+))?(?P<type>[bcdeEfFgGnosxX%])?\Z",
    re.DOTALL,
)


def _clamp_format_spec(spec: str, static_val: Any) -> str | None:
    """Clamp padding width (> 4) and over-budget precision in Python format_spec without dropping the expression."""
    if not re.search(r"\d", spec):
        return spec
    m = _FORMAT_SPEC_RE.match(spec)
    if m is None:
        return None
    width_str = m.group("width")
    prec_str = m.group("prec")
    if width_str is not None and int(width_str) > 4:
        safe_width = min(_MAX_CONST_STR_LEN, max(len(str(static_val)), 2) + 2)
        width_str = str(safe_width)
    if prec_str is not None and int(prec_str) > _MAX_CONST_STR_LEN:
        prec_str = str(_MAX_CONST_STR_LEN)
    return (
        (m.group("align") or "")
        + (m.group("sign") or "")
        + (m.group("z") or "")
        + (m.group("alt") or "")
        + (m.group("zero") or "")
        + (width_str or "")
        + (m.group("group") or "")
        + (f".{prec_str}" if prec_str is not None else "")
        + (m.group("type") or "")
    )
_MAX_CONST_NUM_MAGNITUDE = 10**9


def _eval_static_python_value(
    node: ast.AST, *, _depth: int = 0
) -> tuple[bool, object]:
    """Bounded constant-expression evaluator for f-string values and format specs."""
    if _depth > _MAX_CONST_EVAL_DEPTH:
        return (False, None)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str) and len(node.value) > _MAX_CONST_STR_LEN:
            return (False, None)
        return (True, node.value)
    if isinstance(node, ast.JoinedStr):
        s = _eval_static_python_str(node, _depth=_depth + 1)
        if s is not None:
            return (True, s)
        return (False, None)
    if isinstance(node, ast.UnaryOp):
        ok, operand = _eval_static_python_value(node.operand, _depth=_depth + 1)
        if not ok:
            return (False, None)
        if isinstance(node.op, ast.Not):
            return (True, not operand)
        if isinstance(operand, (int, float)) and not isinstance(operand, bool):
            if isinstance(node.op, ast.UAdd):
                return (True, +operand)
            if isinstance(node.op, ast.USub):
                return (True, -operand)
            if isinstance(node.op, ast.Invert) and type(operand) is int:
                return (True, ~operand)
        return (False, None)
    if isinstance(node, ast.BinOp):
        ok_l, left = _eval_static_python_value(node.left, _depth=_depth + 1)
        ok_r, right = _eval_static_python_value(node.right, _depth=_depth + 1)
        if not (ok_l and ok_r):
            return (False, None)
        if isinstance(left, str) and isinstance(right, str):
            if isinstance(node.op, ast.Add):
                combined = left + right
                if len(combined) <= _MAX_CONST_STR_LEN:
                    return (True, combined)
            return (False, None)
        if isinstance(node.op, ast.Mult):
            if isinstance(left, str) and type(right) is int:
                if 0 <= right <= _MAX_CONST_STR_LEN and len(left) * right <= _MAX_CONST_STR_LEN:
                    return (True, left * right)
                return (False, None)
            if type(left) is int and isinstance(right, str):
                if 0 <= left <= _MAX_CONST_STR_LEN and left * len(right) <= _MAX_CONST_STR_LEN:
                    return (True, left * right)
                return (False, None)
        if (
            isinstance(left, (int, float))
            and not isinstance(left, bool)
            and isinstance(right, (int, float))
            and not isinstance(right, bool)
        ):
            try:
                if isinstance(node.op, ast.Add):
                    res: int | float = left + right
                elif isinstance(node.op, ast.Sub):
                    res = left - right
                elif isinstance(node.op, ast.Mult):
                    res = left * right
                elif isinstance(node.op, ast.Div):
                    if right == 0:
                        return (False, None)
                    res = left / right
                elif isinstance(node.op, ast.FloorDiv):
                    if right == 0:
                        return (False, None)
                    res = left // right
                elif isinstance(node.op, ast.Mod):
                    if right == 0:
                        return (False, None)
                    res = left % right
                elif isinstance(node.op, ast.Pow):
                    if type(right) is int and 0 <= right <= 16 and abs(left) <= 1000:
                        res = left ** right
                    else:
                        return (False, None)
                elif type(left) is int and type(right) is int:
                    if isinstance(node.op, ast.BitAnd):
                        res = left & right
                    elif isinstance(node.op, ast.BitOr):
                        res = left | right
                    elif isinstance(node.op, ast.BitXor):
                        res = left ^ right
                    elif isinstance(node.op, ast.LShift) and 0 <= right <= 32:
                        res = left << right
                    elif isinstance(node.op, ast.RShift) and 0 <= right <= 32:
                        res = left >> right
                    else:
                        return (False, None)
                else:
                    return (False, None)
            except (ArithmeticError, OverflowError, TypeError, ValueError):
                return (False, None)
            if abs(res) <= _MAX_CONST_NUM_MAGNITUDE:
                return (True, res)
        return (False, None)
    return (False, None)


def _eval_static_python_str(node: ast.AST, *, _depth: int = 0) -> str | None:
    """Evaluate a bounded static Python string expression (Constant(str), JoinedStr, or BinOp)."""
    if _depth > _MAX_CONST_EVAL_DEPTH:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        total_len = 0
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                part = value.value
            elif isinstance(value, ast.FormattedValue):
                is_static, static_val = _eval_static_python_value(
                    value.value, _depth=_depth + 1
                )
                if is_static:
                    if value.conversion == 115:  # !s
                        static_val = str(static_val)
                    elif value.conversion == 114:  # !r
                        static_val = repr(static_val)
                    elif value.conversion == 97:  # !a
                        static_val = ascii(static_val)
                    spec = ""
                    if value.format_spec is not None:
                        eval_spec = _eval_static_python_str(
                            value.format_spec, _depth=_depth + 1
                        )
                        if eval_spec is None:
                            part = " __expr__ "
                        else:
                            clamped_spec = _clamp_format_spec(eval_spec, static_val)
                            if clamped_spec is None:
                                part = str(static_val)
                            else:
                                try:
                                    part = format(static_val, clamped_spec)
                                except (TypeError, ValueError):
                                    part = str(static_val)
                    else:
                        try:
                            part = format(static_val, spec)
                        except (TypeError, ValueError):
                            part = str(static_val)
                else:
                    part = " __expr__ "
            else:
                part = " __expr__ "
            part = re.sub(
                r"[ \t\r\n\f\v]+",
                lambda m: "\n" if "\n" in m.group(0) else " ",
                part,
            )
            total_len += len(part)
            if total_len > _MAX_CONST_STR_LEN:
                return None
            parts.append(part)
        return "".join(parts)
    if isinstance(node, ast.BinOp):
        ok, val = _eval_static_python_value(node, _depth=_depth)
        if ok and isinstance(val, str):
            return val
    return None


def _extract_python_string_expressions(source: str, rel: str) -> list[tuple[int, str]]:
    """Extract outermost Python string literals, f-strings, and statically joined strings."""
    tree = ast.parse(source, filename=rel)
    extracted: list[tuple[int, str]] = []

    def _visit(node: ast.AST) -> None:
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            static_str = _eval_static_python_str(node)
            if static_str is not None:
                extracted.append((getattr(node, "lineno", 1), static_str))
                # Still inspect any dynamic sub-expressions inside FormattedValue nodes
                if isinstance(node, ast.JoinedStr):
                    for v in node.values:
                        if isinstance(v, ast.FormattedValue):
                            if not _eval_static_python_value(v.value)[0]:
                                _visit(v.value)
                            if v.format_spec is not None and _eval_static_python_str(v.format_spec) is None:
                                _visit(v.format_spec)
                return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    return extracted


def scan_text_for_violations(text: str, rel: str) -> list[str]:
    """Scan a source file's text for banned legacy tokens and multiline DROP TABLE/VIEW DDL."""
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        m_legacy = BANNED_LEGACY_RE.search(line) or BANNED_LEGACY_CASE_SENSITIVE_RE.search(line)
        if m_legacy:
            violations.append(f"{rel}:{lineno}: banned legacy token {m_legacy.group(0)!r}")

    if rel.endswith(".sql"):
        for line1, snippet in _find_destructive_drop_ddl(text):
            violations.append(f"{rel}:{line1}: banned destructive DDL {snippet!r}")
    elif rel.endswith(".py"):
        seen_ddl_lines: set[tuple[int, str]] = set()
        for base_lineno, expr_text in _extract_python_string_expressions(text, rel):
            for rel_line, snippet in _find_destructive_drop_ddl(expr_text):
                abs_line = base_lineno + rel_line - 1
                key = (abs_line, snippet.upper())
                if key not in seen_ddl_lines:
                    seen_ddl_lines.add(key)
                    violations.append(
                        f"{rel}:{abs_line}: banned destructive DDL {snippet!r}"
                    )
    else:
        for match in BANNED_DROP_DDL_RE.finditer(text):
            lineno = text.count("\n", 0, match.start()) + 1
            snippet = " ".join(match.group(0).replace("\ufeff", " ").split())
            violations.append(f"{rel}:{lineno}: banned destructive DDL {snippet!r}")
    return violations


def scan_upward_imports(source: str, rel: str) -> list[str]:
    """Scan Python source AST for any upward imports (direct or namespace-qualified) from rsi_warehouse."""
    violations: list[str] = []
    tree = ast.parse(source, filename=rel)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if any(part in FORBIDDEN_WAREHOUSE_UPWARD_IMPORTS for part in parts):
                    violations.append(
                        f"{rel}:{node.lineno}: forbidden upward import {alias.name!r}"
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            mod_parts = mod.split(".") if mod else []
            if any(part in FORBIDDEN_WAREHOUSE_UPWARD_IMPORTS for part in mod_parts):
                violations.append(
                    f"{rel}:{node.lineno}: forbidden upward from-import {mod!r}"
                )
            else:
                for alias in node.names:
                    name_parts = alias.name.split(".")
                    if any(part in FORBIDDEN_WAREHOUSE_UPWARD_IMPORTS for part in name_parts):
                        violations.append(
                            f"{rel}:{node.lineno}: forbidden upward from-import {mod}.{alias.name!r}"
                        )
    return violations


class TestG01NoLegacyOrDrop(unittest.TestCase):
    def test_no_legacy_references_or_drop_ddl(self) -> None:
        files = _iter_scan_files()
        self.assertTrue(files, "Expected files under packages/rsi or rsi/warehouse to scan")

        violations: list[str] = []
        for path in files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            violations.extend(scan_text_for_violations(text, rel))

        self.assertEqual(violations, [], "\n".join(violations))

    def test_no_upward_imports_from_rsi_warehouse(self) -> None:
        py_files = sorted(
            p for p in WAREHOUSE_DIR.rglob("*.py") if "__pycache__" not in p.parts
        )
        self.assertTrue(py_files, "Expected python modules under packages/rsi/rsi_warehouse")

        violations: list[str] = []
        for path in py_files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            violations.extend(scan_upward_imports(path.read_text(encoding="utf-8"), rel))

        self.assertEqual(violations, [], "\n".join(violations))

    def test_negative_fixtures_catch_upward_imports_and_multiline_drop_ddl(self) -> None:
        bad_imports = (
            "import rsi_control.privacy_guard\n"
            "import rsi_evolution as evo\n"
            "from rsi_evolution.planner import plan\n"
            "from rsi_eval.scorer import score\n"
            "from packages.rsi import rsi_evolution\n"
            "import packages.rsi.rsi_control\n"
            "from packages.rsi.rsi_eval import scorer\n"
        )
        import_hits = scan_upward_imports(bad_imports, "synthetic_bad.py")
        self.assertEqual(len(import_hits), 7, f"Expected 7 upward import hits, got {import_hits}")

        bad_sql = (
            "SELECT 1;\n"
            "-- Never run DROP TABLE here (comment should be ignored)\n"
            "/* Do not DROP VIEW in comments */\n"
            "DROP\n"
            "  TABLE IF EXISTS fact_session;\n"
            "drop\n"
            "\tview v_ads_skill_version_comparison;\n"
            "DROP /* sneaky inline comment */ TABLE dim_device;\n"
            "DROP -- sneaky line comment\n"
            "VIEW v_ads_rsi_meta_health;\n"
            "SELECT '/*'; DROP TABLE x; SELECT '*/';\n"
            "SELECT 'it''s /* still string'; DROP VIEW y; SELECT '*/';\n"
            'SELECT "/*"; DROP TABLE z; SELECT "*/";\n'
            "SELECT `/*`; DROP VIEW w; SELECT `*/`;\n"
            "SELECT [/*]; DROP TABLE q; SELECT [*/];\n"
            "DROP\ufeffTABLE bom_t;\n"
            "DROP \ufeff VIEW bom_v;\n"
        )
        ddl_hits = scan_text_for_violations(bad_sql, "synthetic_bad.sql")
        self.assertEqual(
            len(ddl_hits),
            11,
            f"Expected 11 DROP DDL hits (ignoring comments, respecting SQLite quoting + BOM), got {ddl_hits}",
        )

        # Python string literals & statically concatenated SQL strings MUST run the same SQLite token check
        bad_py_sql = (
            'q1 = "DROP /* comment */ TABLE fact_session"\n'
            'q2 = "DROP " + "/* x */" + " TABLE t"\n'
            'q3 = f"DROP /* inline */ VIEW {vname}"\n'
            'q4 = f"{\'DROPx\':.4s} TABLE t"\n'
            'q5 = f"{\'DROPx\'!s:.4s} VIEW v"\n'
            'q6 = f"{\'DROPx\':.{2 + 2}s} TABLE t"\n'
            'ok = "SELECT 1 -- DROP TABLE ignored_in_sql_comment"\n'
        )
        py_ddl_hits = scan_text_for_violations(bad_py_sql, "synthetic_bad_sql.py")
        self.assertEqual(
            len(py_ddl_hits),
            6,
            f"Expected 6 Python SQL string DROP DDL hits (including static f-string format_spec/const-expr), got {py_ddl_hits}",
        )

        # Verify tests/rsi is actually included in the scanned surface
        scanned_rels = {p.relative_to(REPO_ROOT).as_posix() for p in _iter_scan_files()}
        self.assertTrue(
            any(r.startswith("tests/rsi/") for r in scanned_rels),
            "Expected tests/rsi/ files in G-01 scanned surface",
        )

    def test_huge_format_spec_width_bails_out_before_allocating(self) -> None:
        import time

        huge_width_src = 's = f"{\'x\':{10**9}}"\np = f"{1.0:.{10**9}f}"\n'
        t0 = time.monotonic()
        hits = scan_text_for_violations(huge_width_src, "synthetic_huge_spec.py")
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertEqual(hits, [])
        self.assertLess(
            elapsed_ms,
            500.0,
            f"Expected huge format_spec width/precision to clamp cleanly in milliseconds, took {elapsed_ms:.1f}ms",
        )

        # Exact-budget (4096) and over-budget (4097) padding widths around destructive SQL MUST still be caught,
        # including newline-filled and other whitespace-filled padding via {10:c}, {9:c}, {11:c}, {12:c}.
        for padded_drop_src in (
            'q = f"{\'DROP\':4096} TABLE t"\n',
            'q = f"{\'DROP\':4097} TABLE t"\n',
            'q = f"DROP{\'\':{10:c}<4096}TABLE t"\n',
            'q = f"DROP{\'\':{9:c}<4096}TABLE t"\n',
            'q = f"DROP{\'\':{11:c}<4096}TABLE t"\n',
            'q = f"DROP{\'\':{12:c}<4096}TABLE t"\n',
        ):
            t1 = time.monotonic()
            drop_hits = scan_text_for_violations(padded_drop_src, "synthetic_padded_drop.py")
            drop_elapsed_ms = (time.monotonic() - t1) * 1000.0
            self.assertEqual(
                len(drop_hits),
                1,
                f"Expected padded DROP TABLE f-string {padded_drop_src!r} to be caught, got {drop_hits}",
            )
            self.assertLess(drop_elapsed_ms, 500.0)

    def test_long_raw_string_literal_over_5000_chars_is_scanned_at_full_length(self) -> None:
        long_prefix = "SELECT 1; " * 600  # 6000 chars > _MAX_CONST_STR_LEN (4096)
        long_py_src = f'LONG_SQL = """{long_prefix}DROP TABLE fact_session;"""\n'
        self.assertGreater(len(long_py_src), 5000)
        hits = scan_text_for_violations(long_py_src, "synthetic_long_raw_str.py")
        self.assertEqual(
            len(hits),
            1,
            f"Expected >5000-char Python string literal containing DROP TABLE fact_session to be caught, got {hits}",
        )


if __name__ == "__main__":
    unittest.main()
