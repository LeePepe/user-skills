"""Pure-action imperative rule distillation helpers (offline deterministic + optional Jev rewrite)."""
from __future__ import annotations

import contextlib
import importlib.util
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

_WHITESPACE_RE = re.compile(r"\s+")
_INST_PREFIX_RE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?inst[-_][A-Za-z0-9_-]+(?:\*\*)?\s*[:：]\s*", re.I)
_RULING_PREFIX_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?(?:"
    r"拍板|以后都按|以后统一按|以后按|定死|定案|铁律|红线|硬约束|演进方向"
    r"|Hard\s+Guardrails?|Iron\s+Laws?|Redlines?|Crystallization|Ruling|Decision"
    r")(?:\*\*)?(?:\s*[:：—\-]+\s*|\s+|(?<=[\u4e00-\u9fff])(?=\S))",
    re.I,
)
_BACKTICK_TOKEN_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_TECHNICAL_SIGNAL_RE = re.compile(
    r"(?:`[^`\n]+`|--[a-z0-9][a-z0-9-]*|(?:skills|scripts|references)/[\w./-]+|\.(?:py|sh|ts|md|json|ya?ml)\b|"
    r"\b(?:current_user|manager|skip_manager|1:1_direct|run|use|pass|keep|route|sync|skip|emit|write|read|verify|check|call|load|return)\b|"
    r"(?:使用|执行|调用|保留|跳过|通过|输出|写入|读取|同步|路由|检查|校验|扫描|传入|禁止|不得|避免|采用|遵循|按))",
    re.I,
)
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[。！？!?;；])\s*")


def _load_jev_client_module() -> Any | None:
    """Load shared `skills/team-lead/scripts/jev_client.py` without duplicating gateway logic."""
    path = Path(__file__).resolve().parents[3] / "team-lead" / "scripts" / "jev_client.py"
    if not path.is_file():
        return None
    with contextlib.suppress(Exception):
        spec = importlib.util.spec_from_file_location("retro_instinct_jev_client", path)
        if spec and spec.loader:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


def _extract_jev_rewrite(payload: Any) -> str:
    if not isinstance(payload, Mapping):
        return ""
    answers = payload.get("answers") if isinstance(payload.get("answers"), Mapping) else payload
    if not isinstance(answers, Mapping):
        return ""
    for key in ("imperative_rule", "rewrite", "rule", "summary", "text"):
        val = answers.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, Mapping):
            for sub_key in ("text", "value", "rewrite", "imperative_rule"):
                sub_val = val.get(sub_key)
                if isinstance(sub_val, str) and sub_val.strip():
                    return sub_val.strip()
    return ""


def strip_distillation_prefixes(text: str) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", str(text or "").strip())
    while cleaned:
        updated = _INST_PREFIX_RE.sub("", cleaned).strip()
        updated = _RULING_PREFIX_RE.sub("", updated).strip()
        updated = re.sub(r"^[-*•]\s+", "", updated).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def deterministic_imperative_clean(raw_text: str) -> str:
    cleaned = strip_distillation_prefixes(raw_text)
    if not cleaned:
        return ""
    clauses = [seg.strip() for seg in _CLAUSE_SPLIT_RE.split(cleaned) if seg.strip()]
    if len(clauses) > 1:
        kept = [seg for seg in clauses if _TECHNICAL_SIGNAL_RE.search(seg)]
        if kept:
            cleaned = " ".join(kept)
    cleaned = strip_distillation_prefixes(cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def distill_imperative_rule_text(
    raw_text: Any,
    *,
    scrub_fn: Callable[..., str],
    use_jev: bool = False,
    max_chars: int = 220,
    env: Mapping[str, str] | None = None,
    compiled_terms: Sequence[re.Pattern[str]] | None = None,
    jev_rewriter: Callable[[str], Any] | None = None,
    mock_jev_response: Any = None,
) -> str:
    """Distill raw discussion text into a calm, single-sentence imperative specification rule."""
    scrubbed_raw = scrub_fn(raw_text, max_chars=max(max_chars, 320), env=env, compiled_terms=compiled_terms)
    if not scrubbed_raw:
        return ""
    baseline = deterministic_imperative_clean(scrubbed_raw)
    if not baseline:
        return ""
    required_backticks = _BACKTICK_TOKEN_RE.findall(baseline)

    candidate = baseline
    if use_jev or jev_rewriter is not None or mock_jev_response is not None:
        raw_rewritten = ""
        if jev_rewriter is not None:
            with contextlib.suppress(Exception):
                res = jev_rewriter(baseline)
                raw_rewritten = res.strip() if isinstance(res, str) else _extract_jev_rewrite(res)
        else:
            jev_mod = _load_jev_client_module()
            if jev_mod is not None and hasattr(jev_mod, "jev_decide"):
                instructions = (
                    "Rewrite into one calm, affirmative condition -> action specification sentence. "
                    "Preserve every backticked CLI command, flag, file path, and semantic role verbatim. "
                    "Omit conversational rationale, emphasis prefixes, and one-off historical events."
                )
                with contextlib.suppress(Exception):
                    res = jev_mod.jev_decide(
                        state={"raw_rule": baseline, "required_tokens": required_backticks},
                        questions={"imperative_rule": {"type": "text", "instructions": instructions}},
                        agent_role="skill-retro",
                        goal_id="imperative-rule-distillation",
                        timeout_sec=1.5,
                        falcon_only=True,
                        mock_response=mock_jev_response,
                    )
                    raw_rewritten = _extract_jev_rewrite(res)
        if raw_rewritten:
            cleaned_jev = strip_distillation_prefixes(
                scrub_fn(raw_rewritten, max_chars=max_chars, env=env, compiled_terms=compiled_terms)
            )
            if cleaned_jev and all(f"`{tok}`" in cleaned_jev for tok in required_backticks):
                candidate = cleaned_jev

    return scrub_fn(candidate, max_chars=max_chars, env=env, compiled_terms=compiled_terms)
