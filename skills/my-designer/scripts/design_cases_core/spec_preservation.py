"""Explicit spec redlines for independent materials, product copy, and scroll preservation."""
from __future__ import annotations

import re
from collections.abc import Iterator

DEBUG_JARGON_RE = re.compile(
    r"实测\s*⇄\s*强风演练|强风演练|模拟演练|演练模式|\b(?:Debug|Simulation)\s+Mode\b|\bMock\s*演练",
    re.IGNORECASE,
)
_UI_SURFACE_RE = re.compile(
    r"\b(?:user[- ]facing|navigation|nav|header|pills?|toggles?|pickers?|labels?|buttons?|copy|UI|Text)\b"
    r"|用户|导航|页头|标题|胶囊|切换|文案|显示|出现|展示|界面", re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(?:no|never|forbid(?:den|s)?|prohibit(?:ed|s)?|ban(?:ned|s)?|avoid|without|"
    r"do\s+not|don't|must\s+not|reject|anti-pattern|counter-case)\b"
    r"|严禁|禁止|避免|不要|不得|不允许|不显示|不出现|反例|错误", re.IGNORECASE,
)
_HUE = r"(?:green|blue|purple|red|orange|yellow|teal|mint|cyan|pink|emerald)"
_ROLE = r"(?:canvas|base|structure|secondary(?:\s+material)?)"
_TONE = r"(?:(?:light|pale|medium|soft|dark|accent)[- ]+)?"
_MATERIAL_RE = re.compile(
    rf"\b(?:accent[- ]tinted|{_HUE}[- ]tinted)\s+{_ROLE}\b"
    rf"|\b{_ROLE}\s*(?:(?:[:=]|is|uses?|with|in|as|fill(?:ed)?\s+with)\s*)?"
    rf"(?:(?:60|30)\s*%\s*)?{_TONE}(?:{_HUE}\b|accent[- ](?:tint(?:ed)?|hue))"
    r"|\b(?:monochrom(?:e|atic)\s+(?:accent[- ]tint(?:ed)?\s+)?(?:tint\s+)?soup|green\s+soup)\b"
    r"|(?:画布|底色|结构|次级材质)[：:为用采用\s]*(?:浅绿|中绿|强调色染色|绿色染色)"
    r"|单色汤|绿汤", re.IGNORECASE,
)
_SOUP_RE = re.compile(
    rf"60\s*%\s*(?:{_ROLE}\s*[:=]?\s*)?{_TONE}(?P<hue>{_HUE})\b"
    rf".{{0,100}}?30\s*%\s*(?:{_ROLE}\s*[:=]?\s*)?{_TONE}(?P=hue)\b"
    r"|60\s*%\s*浅绿.{0,60}?30\s*%\s*中绿", re.IGNORECASE,
)
_CEMENT_RE = re.compile(
    r"90\s*%\s*(?:dead\s+)?cement\s+gr[ae]y"
    r"|Color\s*\.\s*primary\s*\.\s*opacity\s*\(\s*0\.08\s*\)\s*(?:everywhere|for\s+(?:all|every))"
    r"|(?:canvas|structure|secondary\s+material).{0,70}?(?:dead\s+cement\s+gr[ae]y|Color\s*\.\s*primary\s*\.\s*opacity\s*\(\s*0\.08\s*\))",
    re.IGNORECASE,
)
_DESTRUCTIVE_RE = re.compile(
    r"\b(?:shrink\w*|reduc\w*|compress\w*|scale\s+down|resize\w*)\b.{0,70}?\b(?:hero|ring)\b"
    r"|\b(?:hero|ring)\b.{0,60}?\b(?:shrink\w*|reduc\w*|compress\w*|scaled?\s+down)\b"
    r"|\b(?:delet\w*|remov\w*|drop\w*|strip\w*|eliminat\w*)\b.{0,90}?\b(?:charts?|bullet[- ]?(?:progress|graph)?|data[- ]ink)\b"
    r"|\b(?:cram\w*|collaps\w*|squeez\w*|compress\w*)\b.{0,150}?(?:micro[- ]?bentos?|2[- ]column|bento|148\s*pt)"
    r"|(?:缩小|压缩|缩减).{0,50}?(?:Hero|主环|圆环)"
    r"|(?:删除|删掉|移除|去掉).{0,70}?(?:图表|chart|bullet|进度条)"
    r"|(?:挤|压|塞).{0,80}?(?:Bento|两列|2列|148\s*pt)", re.IGNORECASE,
)
_FIXED_FRAME_RE = re.compile(
    r"844\s*(?:pt|px)?\b|390\s*[x×]\s*844|\b(?:single[- ](?:screen|viewport)|non[- ]scrolling|fixed[- ]height)\b"
    r"|--check-edge-clipping|vision-audit|单屏|固定.{0,10}(?:快照|截图|视口)|无滚动", re.IGNORECASE,
)


def _clauses(text: str) -> Iterator[str]:
    for line in text.splitlines():
        if "design-contract-allow" in line:
            continue
        for sentence in re.split(r"[;。；!?]|\.(?=\s|$)|\b(?:but|however|yet|instead)\b|但是|然而", line, flags=re.I):
            ban_list = False
            for clause in sentence.split(","):
                if ban_list:
                    clause = "Never " + clause
                ban_list = ban_list or bool(re.search(
                    r"(?i)\b(?:never|forbid(?:den|s)?|do\s+not|don't|must\s+not)\b|严禁|禁止|不得|不要", clause,
                ))
                yield clause.strip()


def _unnegated(clause: str, pattern: re.Pattern[str]) -> bool:
    for match in pattern.finditer(clause):
        if _NEGATION_RE.search(clause[:match.start()]):
            continue
        if re.search(r"(?i)^.{0,80}?\b(?:is|are)\s+(?:forbidden|prohibited|banned)\b|^.{0,4}?(?:禁止|不得)", clause[match.end():]):
            continue
        return True
    return False


def material_separation_issue(text: str) -> str | None:
    for clause in _clauses(text):
        for pattern in (_MATERIAL_RE, _SOUP_RE, _CEMENT_RE):
            if _unnegated(clause, pattern):
                return clause[:200]
    return None


def debug_ui_issue(text: str) -> str | None:
    for clause in _clauses(text):
        if _UI_SURFACE_RE.search(clause) and _unnegated(clause, DEBUG_JARGON_RE):
            return clause[:200]
    return None


def compression_issue(text: str) -> str | None:
    # Preserve reason/action linkage across adjacent review bullets, not unrelated sections.
    for paragraph in re.split(r"\n\s*\n|(?m:^#{1,6}\s+)", text):
        clauses = list(_clauses(paragraph))
        if any(_unnegated(clause, _FIXED_FRAME_RE) for clause in clauses):
            for clause in clauses:
                if _unnegated(clause, _DESTRUCTIVE_RE):
                    return clause[:200]
    return None
