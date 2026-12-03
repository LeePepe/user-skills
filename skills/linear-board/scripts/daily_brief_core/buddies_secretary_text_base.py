from __future__ import annotations
import contextlib, importlib.util, json, os, re, sqlite3, subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path; from typing import Any, Iterable; from urllib.parse import urlsplit
CST = timezone(timedelta(hours=8))
REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TIA-\d+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)(?![A-Za-z0-9_])")
PR_RE = re.compile(r"(?:https://github\.com/([^/\s()]+/[^/\s()]+)/pull/(\d+)|(?<![A-Za-z0-9_.-])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+))")
WORK_RE = re.compile(r"(?i)(?:sapphire[-_ ]|flightbook|webiq[-_ ]|china[-_ ]backport|work[-_ ]business|work-recruitment|bing-growth|devsync|intern\s*招聘|招聘|info-teams|info-email|my-pr-supervisor)")
JOB_IDS = ("spec-code-drift-patrol", "local-herdr-worktree-gc", "skills-roi-diagnostic", "agent-retro-diagnostic", "backlog-grooming-and-push", "design-taste-evolution", "autopilot-health-watchdog")
AIDASH_JOB_IDS = ("aidata-digest", "daily-learning", "linear-bot-bridge", "teams-digest")
SUPERSEDED_RE = re.compile(r"(?i)(?:(?<![A-Za-z0-9_])(?:(?:outcome\s*=\s*supersed\w*|status\s*=\s*cancel(?:ed|led)?)(?![A-Za-z0-9_])|superseded_by\s*=)|historical\s+zombie\s+goal(?:\s+cleaned\s+up)?|zombie\s+goal\s+cleaned\s+up)")
CINDY_BOT_ID = "bot_1796018800000_buddiesdaily"
CINDY_SESSION_ID = "68f5d5e2-0600-4b8d-9b88-202611300600"
CINDY_DELIVERY_INFO = {"bot_id": CINDY_BOT_ID, "canonical_session_id": CINDY_SESSION_ID}
def _timestamp(value: Any) -> datetime | None:
    if not value: return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=CST)).astimezone(CST)
    except (TypeError, ValueError): return None
def _on_date(value: Any, target: date) -> bool:
    parsed = _timestamp(value)
    return parsed is not None and parsed.date() == target
def _plain(value: Any) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(value or ""))
    text = re.sub(r"<((?:https?://|file:///)[^>]+)>", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text)
    text = re.sub(r"/(?:Users|home)/[A-Za-z0-9._-]+", "~", text)
    return re.sub(r"\s+", " ", re.sub(r"[*|`]", "", text)).strip()
def _short(value: Any, limit: int) -> str: return _truncate_boundary(_plain(value), limit)
def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    return text if re.match(r"^(?:https?://|file:///)[^\s<>]+$", text) else ""
def _link(label: Any, url: Any) -> str:
    destination = _safe_url(url)
    return f"[{_plain(label)}]({destination})" if destination else ""
def _repo(value: Any) -> str:
    text = re.split(r"\s+", str(value or "").strip(), maxsplit=1)[0].rstrip("/")
    return text.rsplit("/", 1)[-1] if text else ""
def _issue_url(item: dict[str, Any], identifier: str) -> str:
    url = _safe_url(item.get("url"))
    if str(item.get("identifier") or "") == identifier and urlsplit(url).hostname == "linear.app": return url
    return f"https://linear.app/tianpeili/issue/{identifier}" if re.fullmatch(r"TIA-\d+", identifier) else ""
def _reference_links(item: dict[str, Any], issue_urls: dict[str, str] | None = None) -> list[str]:
    issue_urls = issue_urls or {}
    values = " ".join(str(item.get(key) or "") for key in ("identifier", "ref", "pr", "note", "title", "subject", "url"))
    links: list[str] = []
    for match in REFERENCE_RE.finditer(values):
        token = match.group(0)
        if token.startswith("TIA-"):
            url = issue_urls.get(token) or _issue_url(item, token) or f"https://linear.app/tianpeili/issue/{token}"
            rendered = _link(token, url)
        else:
            repo = token.split("#", 1)[0] if "#" in token and "/" in token.split("#", 1)[0] else ""
            number = token.rsplit("#", 1)[-1]
            if not repo:
                repo = str(item.get("repo") or "")
                if repo and repo.count("/") != 1:
                    repo = ""
            rendered = _link(f"#{number}", f"https://github.com/{repo}/pull/{number}" if repo else "")
        if rendered and rendered not in links:
            links.append(rendered)
    for match in re.finditer(r"(?i)(?<![A-Za-z0-9_])(?:PR)?#(\d+)", values):
        number = match.group(1)
        repo = str(item.get("repo") or "")
        if repo.count("/") != 1: repo = ""
        rendered = _link(f"#{number}", f"https://github.com/{repo}/pull/{number}" if repo else "")
        if rendered and rendered not in links: links.append(rendered)
    for match in PR_RE.finditer(values):
        if match.group(1):
            rendered = _link(f"#{match.group(2)}", match.group(0))
            if rendered not in links: links.append(rendered)
    return links
def _commit_link(item: dict[str, Any]) -> str:
    sha = str(item.get("sha") or "").strip()
    repo = str(item.get("repo") or "").strip()
    if not sha or not repo:
        return ""
    owner_repo = repo if repo.count("/") == 1 else f"LeePepe/{_repo(repo)}"
    return _link(sha, f"https://github.com/{owner_repo}/commit/{sha}")
def _refs(item: dict[str, Any], issue_urls: dict[str, str]) -> list[str]:
    refs = _reference_links(item, issue_urls)
    if item.get("number") and item.get("repo"):
        repo = str(item["repo"])
        repo = repo if repo.count("/") == 1 else f"LeePepe/{_repo(repo)}"
        link = _link(f"#{item['number']}", f"https://github.com/{repo}/pull/{item['number']}")
        if link not in refs:
            refs.append(link)
    commit = _commit_link(item)
    if commit and not refs:
        refs.append(commit)
    return refs
def _summary(value: Any, limit: int) -> str:
    text = _plain(value)
    text = REFERENCE_RE.sub("", text)
    text = re.sub(r"(?i)(?:[A-Za-z0-9_.-]+/)?(?:PR)?#\d+", "", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -·:：,，")
    return _truncate_boundary(text or "完成交付", limit)
def _close_unmatched_parens(text: str) -> str:
    for open_ch, close_ch in (("(", ")"), ("（", "）")):
        while text.count(open_ch) > text.count(close_ch):
            idx = text.rfind(open_ch)
            if idx < 0: break
            prefix = text[:idx].rstrip(" -·:：,，;")
            text = prefix if prefix else text[:idx] + text[idx + 1:]
    return text.rstrip(" -·:：,，;")
def _truncate_boundary(text: str, limit: int = 80) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit: return _close_unmatched_parens(text)
    cut = max(1, limit - 1); prefix = text[:cut].rstrip()
    if prefix and re.match(r"[A-Za-z0-9]$", prefix):
        boundary = max((prefix.rfind(mark) for mark in " \t，。；：、,.!?！？/()[]{}&"), default=-1)
        if boundary >= max(1, cut // 2): prefix = prefix[:boundary].rstrip()
        else:
            while prefix and re.match(r"[A-Za-z0-9]$", prefix): prefix = prefix[:-1]
    trimmed = _close_unmatched_parens((prefix or text[:cut]).rstrip(" ，。；：、,.!?！？/()[]{}"))
    return (trimmed or text[:cut]) + "…"
def _goal_objectives(dev_root: Path | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    if not dev_root: return result
    handoff = dev_root / "handoff" if dev_root.name != "handoff" else dev_root
    if not handoff.is_dir(): return result
    for ledger in handoff.glob("*/ledger.md"):
        try: text = ledger.read_text(encoding="utf-8")
        except OSError: continue
        match = re.search(r"(?m)^\s*-\s*目标[：:]?\s*(.+?)\s*$", text)
        if not match: continue
        objective = re.split(r"\s*/\s*验收[：:]?", match.group(1), maxsplit=1)[0].strip()
        slug = ledger.parent.name
        repo_match = re.search(r"(?m)^\s*-\s*Repo[：:]\s*([^\s·]+)", text)
        repo_prefix = (repo_match.group(1).rsplit("/", 1)[-1].casefold() + "#") if repo_match else ""
        detail = {"slug": slug, "objective": objective, "text": text,
                  "tias": sorted(set(re.findall(r"\bTIA-\d+\b", text))),
                  "prs": sorted({f"{m[0].rsplit('/', 1)[-1].casefold()}#{m[1]}" for m in re.findall(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/pull/|#)(\d+)\b", text)} | ({f"{repo_prefix}{n}" for n in re.findall(r"(?<![A-Za-z0-9/])#(\d+)\b", text)} if repo_prefix else set()))}
        result["by_slug"][slug] = detail
        for tia in detail["tias"]: result["by_tia"][tia] = detail
        for pr_key in detail["prs"]: result["by_pr"][pr_key] = detail
    return result
def _objective_for(item: dict[str, Any], goal_objectives: dict[str, dict[str, Any]], linear_titles: dict[str, str] | None = None) -> str:
    linear_titles = linear_titles or {}
    values = " ".join(str(item.get(key) or "") for key in ("goal", "goal_id", "title", "subject", "note", "summary", "description", "ref", "pr", "url", "branch", "repo", "number"))
    by_slug = goal_objectives.get("by_slug", {})
    for slug, detail in by_slug.items():
        if slug and (str(item.get("goal") or "") == slug or re.search(r"(?<![A-Za-z0-9_-])" + re.escape(slug.casefold()) + r"(?![A-Za-z0-9_-])", values.casefold())):
            return str(detail.get("objective") or "")
    for tia in re.findall(r"\bTIA-\d+\b", values):
        detail = goal_objectives.get("by_tia", {}).get(tia)
        if detail and detail.get("objective"): return str(detail["objective"])
        if linear_titles.get(tia): return linear_titles[tia]
    repo_short = _repo(item.get("repo")).casefold()
    pr_keys = [f"{m[0].rsplit('/', 1)[-1].casefold()}#{m[1]}" for m in re.findall(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/pull/|#)(\d+)\b", values)]
    if repo_short:
        pr_keys += [f"{repo_short}#{n}" for n in re.findall(r"(?:/pull/|(?<![A-Za-z])#)(\d+)\b", values)]
        if item.get("number"): pr_keys.append(f"{repo_short}#{item['number']}")
    for pr_key in pr_keys:
        detail = goal_objectives.get("by_pr", {}).get(pr_key)
        if detail and detail.get("objective"): return str(detail["objective"])
    return ""
def _jev_refine(text: str) -> str:
    if os.environ.get("CINDY_BUDDIES_JEV") != "1": return ""
    try:
        path = Path(__file__).resolve().parents[2] / "team-lead/scripts/jev_client.py"; spec = importlib.util.spec_from_file_location("buddies_jev", path)
        if not spec or not spec.loader: return ""
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        result = module.jev_decide(state={"summary": text}, questions={"rewrite": {"type": "text", "instructions": "Rewrite as a concise natural Chinese work summary."}}, agent_role="linear_board", goal_id="buddies-secretary", timeout_sec=1.5, falcon_only=True); answer = result.get("answers", result) if isinstance(result, dict) else {}; value = answer.get("rewrite") if isinstance(answer, dict) else ""
        return _plain(value) if value else ""
    except Exception: return ""

__all__ = [name for name in globals() if not name.startswith("__")]
