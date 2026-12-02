"""Offset-preserving Swift lexical masks and balanced call/closure extraction.

This is a bounded source heuristic, not SwiftSyntax or a type checker. String
interpolations are masked too; macro expansion and symbol resolution need builds.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


def mask_swift(source: str, *, strings: bool = True) -> str:
    chars = list(source)

    def blank(start: int, end: int) -> None:
        for i in range(start, end):
            if chars[i] not in "\r\n":
                chars[i] = " "

    i = 0
    while i < len(source):
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = len(source) if end < 0 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            start, depth = i, 1
            i += 2
            while i < len(source) and depth:
                if source.startswith("/*", i):
                    depth += 1
                    i += 2
                elif source.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            blank(start, i)
        elif match := re.match(r'(#+)?("""|")', source[i:]):
            start = i
            hashes, quote = match.group(1) or "", match.group(2)
            end_token = quote + hashes
            i += len(match.group())
            while i < len(source):
                if source.startswith("\\" + hashes, i):
                    i += len(hashes) + 2
                elif source.startswith(end_token, i):
                    i += len(end_token)
                    break
                else:
                    i += 1
            if strings:
                blank(start, min(i, len(source)))
        else:
            i += 1
    return "".join(chars)


def closing(code: str, start: int) -> int:
    pairs = {"(": ")", "{": "}", "[": "]"}
    stack: list[str] = []
    for i in range(start, len(code)):
        ch = code[i]
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in ")}]":
            if not stack or ch != stack.pop():
                return -1
            if not stack:
                return i
    return -1


@dataclass(frozen=True)
class Closure:
    label: str
    start: int
    end: int

    def text(self, code: str) -> str:
        return code[self.start + 1:self.end]


@dataclass(frozen=True)
class Call:
    name: str
    start: int
    end: int
    arguments: str
    closures: tuple[Closure, ...]


def calls(code: str, pattern: str) -> list[Call]:
    result = []
    for match in re.finditer(pattern, code):
        cursor = match.end()
        while cursor < len(code) and code[cursor].isspace():
            cursor += 1
        arguments = ""
        blocks: list[Closure] = []
        if cursor < len(code) and code[cursor] == "(":
            end = closing(code, cursor)
            if end < 0:
                continue
            arguments = code[cursor + 1:end]
            j = cursor + 1
            while j < end:
                if code[j] == "{":
                    stop = closing(code, j)
                    if stop < 0:
                        break
                    label = re.search(r"(\w+)\s*:\s*$", code[cursor + 1:j])
                    blocks.append(Closure(label.group(1) if label else "", j, stop))
                    j = stop + 1
                else:
                    j += 1
            cursor = end + 1
        while cursor < len(code):
            trailing = re.match(r"\s*(?:(\w+)\s*:\s*)?\{", code[cursor:])
            if not trailing:
                break
            start = cursor + trailing.end() - 1
            end = closing(code, start)
            if end < 0:
                break
            blocks.append(Closure(trailing.group(1) or "", start, end))
            cursor = end + 1
        result.append(Call(match.group(), match.start(), cursor, arguments, tuple(blocks)))
    return result


def declaration_scope(code: str, position: int) -> tuple[int, int]:
    scopes = []
    for match in re.finditer(r"\b(?:struct|class|enum|extension)\s+\w+[^{}]*\{", code):
        start = match.end() - 1
        end = closing(code, start)
        if start < position < end:
            scopes.append((start, end))
    return min(scopes, key=lambda span: span[1] - span[0]) if scopes else (0, len(code))
