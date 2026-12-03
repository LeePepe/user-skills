"""Explicit spec redlines for independent materials, product copy, scroll preservation, and Saber T1 craft."""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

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
_STATIC_SLIDE_RE = re.compile(
    r"\bstatic\s+(?:image|sprite|icon|mascot|character|object)\s+(?:slid(?:e|es|ing)|translat(?:e|es|ing)|mov(?:e|es|ing))\b.{0,60}?\b(?:along\s+a\s+path|mechanically|from\s+A\s+to\s+B|without\s+pose\s+change)\b"
    r"|\b(?:slid(?:e|es|ing)|translat(?:e|es|ing)|mov(?:e|es|ing))\s+(?:a\s+)?static\s+(?:image|sprite|icon|mascot|character|object)\b.{0,70}?\b(?:mechanically|along\s+(?:a\s+)?path|from\s+A\s+to\s+B|without\s+pose\s+change)\b"
    r"|静态(?:图片|精灵|图标|吉祥物|角色).{0,30}?(?:沿路径)?机械平移|机械平移静态(?:图片|精灵|图标|吉祥物)",
    re.IGNORECASE,
)
_LOCOMOTION_RE = re.compile(
    r"\b(?:character|mascot|sprite|pet|avatar|creature|frog|bird|figure|object)\b.{0,80}?\b(?:jumps?|jumping|hops?|hopping|leaps?|leaping|travels?\s+across|drag[- ]to[- ]target|drops?\s+onto\s+target|flights?\s+across)\b"
    r"|\b(?:jumps?|jumping|hops?|hopping|leaps?|leaping|drag[- ]to[- ]target|drops?\s+onto\s+target)\b.{0,80}?\b(?:character|mascot|sprite|pet|avatar|creature|frog|bird|surface|pad|lilypad|target)\b"
    r"|(?:角色|吉祥物|精灵|宠物|青蛙).{0,40}?(?:跳跃|起跳|拖拽落位|跨区域位移)",
    re.IGNORECASE,
)
_FOUR_STAGE_POSE_RE = re.compile(
    r"(?i)\bprepare\b[\s\S]{0,160}?\bface\s+travel\s+direction\b[\s\S]{0,160}?\bleave\s+surface\b[\s\S]{0,160}?\blanding\s+response\b"
    r"|准备[\s\S]{0,80}?朝向(?:移动|行进)?方向[\s\S]{0,80}?离开表面[\s\S]{0,80}?落地反馈"
)
_ICON_MIX_RE = re.compile(
    r"\bmix(?:es|ed|ing)?\s+(?:line|outline|stroke)\s+and\s+(?:filled|solid)\s+icon(?:\s+famil(?:y|ies)|s)?\b"
    r"|\brandomly\s+mix(?:es|ed|ing)?\s+(?:SF\s+Symbols|Lucide|Hugeicons|line|filled|icon\s+famil(?:y|ies))\b"
    r"|\bmix(?:es|ed|ing)?\s+(?:SF\s+Symbols|Lucide|Hugeicons)\s+(?:and|with|/)\s+(?:SF\s+Symbols|Lucide|Hugeicons)\s+(?:randomly|across\s+ordinary)\b"
    r"|(?:随机|混用|混合).{0,25}?(?:线性|描边).{0,15}?(?:填充|实心).{0,15}?图标",
    re.IGNORECASE,
)
_CUSTOM_ICON_MASCOT_RE = re.compile(
    r"\bcustom\s+(?:icons?|mascots?|badges?|glyphs?)\b|自定义(?:图标|吉祥物|徽章)",
    re.IGNORECASE,
)
_DUAL_SCALE_CHECK_RE = re.compile(
    r"(?i)(?:\b16\s*[-–~]\s*28\s*(?:pt|px)\b|\bactual\s+(?:small\s+)?display\s+size\b|实际(?:显示)?尺寸)[\s\S]{0,160}?(?:\benlarged(?:\s+size)?\b|放大(?:尺寸|检查)|dual[- ]scale)"
    r"|\bdual[- ]scale\s+inspection\b"
)
_SCENE_ANTI_RE = re.compile(
    r"\brobotic\s+(?:uniform|even)\s+(?:grid\s+)?spacing\s+in\s+(?:illustrated\s+scenes?|scenes?|sticker\s+boards?|galleries)\b"
    r"|\b(?:giant|oversized)\s+teacup\s+towering\s+over\s+(?:a\s+)?chair\b"
    r"|\bmismatched\s+(?:isometric\s+vs\s+flat[- ]front|object\s+proportions?|perspectives?)\b"
    r"|\b(?:studio[- ]only\s+placeholders?|only\s+(?:clean\s+)?studio\s+placeholders?)\b.{0,80}?\b(?:user[- ]generated\s+photos?|user\s+photos?|real\s+photos?)\b"
    r"|机械均匀间距的场景|茶杯比椅子大|透视不一致|仅用摄影棚占位图",
    re.IGNORECASE,
)
_SPATIAL_SCENE_RE = re.compile(
    r"\b(?:illustrated\s+scenes?|sticker(?:/collectible)?\s+boards?|collectible\s+boards?|spatial\s+scene\s+galler(?:y|ies)|roomy\s+scenes?)\b"
    r"|插画场景|贴纸(?:板|墙)|藏品展架",
    re.IGNORECASE,
)
_EMPTY_SPARSE_FULL_RE = re.compile(
    r"(?i)\bempty\b.{0,40}?\bsparse\b.{0,40}?\bfull\b|空状态?.{0,20}?稀疏.{0,20}?满载"
)
_USER_PHOTO_BESIDE_RE = re.compile(
    r"\b(?:stickers?|frames?|illustrated\s+(?:assets?|overlays?)|custom\s+overlays?)\s+(?:sit(?:ting)?\s+)?(?:beside|next\s+to|over)\s+(?:user(?:-generated)?\s+photos?|user\s+avatars?|user\s+media)\b"
    r"|(?:贴纸|画框|插画挂件).{0,30}?(?:用户照片|真实照片|用户头像)",
    re.IGNORECASE,
)
_REAL_USER_PHOTO_CHECK_RE = re.compile(
    r"(?i)\bside[- ]by[- ]side\b.{0,80}?\breal\s+user\s+photos?\b|\breal\s+user\s+photos?\b.{0,80}?\bside[- ]by[- ]side\b|真实用户照片.{0,30}?并排"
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


def _first_unnegated(text: str, pattern: re.Pattern[str]) -> str | None:
    for clause in _clauses(text):
        if _unnegated(clause, pattern):
            return clause[:200]
    return None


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


def static_path_slide_issue(text: str) -> str | None:
    return _first_unnegated(text, _STATIC_SLIDE_RE)


def icon_family_mix_issue(text: str) -> str | None:
    for clause in _clauses(text):
        if re.search(r"(?i)\b(?:exception|silhouette|posture|workout|activity\s+glyph)\b|剪影|例外", clause) and not re.search(
            r"(?i)\brandomly\b|ordinary\s+(?:controls?|navigation|chrome)|随机", clause
        ):
            continue
        if _unnegated(clause, _ICON_MIX_RE):
            return clause[:200]
    return None


def scene_composition_issue(text: str) -> str | None:
    return _first_unnegated(text, _SCENE_ANTI_RE)


def collect_saber_t1_advisories(text: str, source: str = "<spec>") -> list[dict[str, Any]]:
    advisories: list[dict[str, Any]] = []
    locomotion = _first_unnegated(text, _LOCOMOTION_RE)
    if locomotion and not _FOUR_STAGE_POSE_RE.search(text):
        advisories.append({
            "dimension": "motion",
            "code": "SABER_POSE_CHANGE_THROUGH_MOVEMENT",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": f"Motion advisory: character/object locomotion detected without 4-stage pose sequence ('Prepare -> Face travel direction -> Leave surface -> Landing response'); forbid static image sliding along a path. Match: {locomotion}",
            "reference_drawer": "skills/my-designer/references/interaction-layering.md",
        })
    custom_icon = _first_unnegated(text, _CUSTOM_ICON_MASCOT_RE)
    if custom_icon and not _DUAL_SCALE_CHECK_RE.search(text):
        advisories.append({
            "dimension": "style_and_ref",
            "code": "SABER_ICON_FAMILY_AND_SCALE",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": f"Icon & Scale advisory: custom icons/mascots declared without dual-scale inspection at actual small display size (16-28pt) and enlarged size with inner frame breathing room. Match: {custom_icon}",
            "reference_drawer": "skills/my-designer/references/appearance-ledger.md",
        })
    scene_match = _first_unnegated(text, _SPATIAL_SCENE_RE)
    photo_beside = _first_unnegated(text, _USER_PHOTO_BESIDE_RE)
    missing_scene: list[str] = []
    if scene_match and not _EMPTY_SPARSE_FULL_RE.search(text):
        missing_scene.append("Empty / Sparse / Full density state check")
    if photo_beside and not _REAL_USER_PHOTO_CHECK_RE.search(text):
        missing_scene.append("side-by-side verification next to real user photos")
    if missing_scene:
        advisories.append({
            "dimension": "layout",
            "code": "SABER_ROOMY_SCENE_COMPOSITION",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Scene composition advisory: missing " + " and ".join(missing_scene) + " (vary gaps organically, enforce real-world relative proportions + shared perspective).",
            "reference_drawer": "skills/my-designer/references/breathing-and-clarity.md",
        })
    return advisories
