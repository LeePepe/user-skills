from __future__ import annotations
import contextlib, importlib.util, json, os, re, sqlite3, subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path; from typing import Any, Iterable; from urllib.parse import urlsplit
CST = timezone(timedelta(hours=8))
REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TIA-\d+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)(?![A-Za-z0-9_])")
PR_RE = re.compile(r"(?:https://github\.com/([^/\s()]+/[^/\s()]+)/pull/(\d+)|(?<![A-Za-z0-9_.-])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+))")
WORK_RE = re.compile(r"(?i)(?:sapphire[-_ ]|flightbook|webiq[-_ ]|china[-_ ]backport|work[-_ ]business|work-recruitment|bing-growth|devsync|intern\s*招聘|intern-recruiting|招聘|info-teams|info-email|teams-digest|pr-auto-review|my-pr-supervisor|\bmbp-[a-z0-9-]+|\bwat[-_ ]\w*|job[-_ ]skills|bingchina|微软必应|必应\s*itms)")
JOB_IDS = ("spec-code-drift-patrol", "local-herdr-worktree-gc", "skills-roi-diagnostic", "agent-retro-diagnostic", "backlog-grooming-and-push", "design-taste-evolution", "autopilot-health-watchdog")
AIDASH_JOB_IDS = ("aidata-digest", "daily-learning", "effect-radar", "linear-bot-bridge")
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
    text = re.sub(r"<!--[\s\S]*?-->", " ", str(value or ""))
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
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
    for open_ch, close_ch in (("(", ")"), ("（", "）"), ("[", "]")):
        while text.count(open_ch) > text.count(close_ch):
            idx = text.rfind(open_ch)
            if idx < 0: break
            prefix = text[:idx].rstrip(" -·:：,，;")
            text = prefix if prefix else text[:idx] + text[idx + 1:]
    return text.rstrip(" -·:：,，;")
_TRAILING_DANGLING_RE = re.compile(r"(?:[，。；：、,.!?！？/\[\]{}\s·—-]+|(?:(?<=[\u4e00-\u9fffA-Za-z0-9\s`*_)\]）])(?:将|把|对|为|在|从|向|与|和|及|或|并|以|由|通过|针对|关于|以及|并且|或者|的|地|得)|\b(?:and|or|with|to|for|from|in|on|of|by|via|into)\b)\s*)+$", re.I)
def _strip_dangling_tail(text: str) -> str:
    prev = None
    while text and text != prev:
        prev = text
        text = _TRAILING_DANGLING_RE.sub("", text).rstrip(" -·:：,，;；、")
    return _close_unmatched_parens(text)
def truncate_markdown_safe(text: str, limit: int = 80) -> str:
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw or limit <= 0: return ""
    raw = re.sub(r"\[[^\]]*\]\([^)\s]*$", "", raw).rstrip()
    if raw.count("`") % 2 == 1:
        idx = raw.rfind("`")
        raw = (raw[:idx].rstrip() or raw[:idx] + raw[idx + 1:]).strip()
    if raw.count("**") % 2 == 1:
        idx = raw.rfind("**")
        raw = (raw[:idx] + raw[idx + 2:]).strip()
    if len(_plain(raw)) <= limit:
        return _strip_dangling_tail(raw) or _close_unmatched_parens(raw)
    token_re = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+|file:///[^\s)]+)\)|`[^`\n]+`|\*\*[^*\n]+\*\*")
    out: list[str] = []; vis = 0; pos = 0; truncated = False
    for m in token_re.finditer(raw):
        if m.start() > pos:
            seg = raw[pos:m.start()]
            if vis + len(seg) > max(1, limit - 1):
                rem = max(1, limit - 1) - vis; cut_seg = seg[:rem].rstrip()
                if cut_seg and re.match(r"[A-Za-z0-9]$", cut_seg) and rem < len(seg) and re.match(r"[A-Za-z0-9]", seg[rem:rem + 1]):
                    b = max((cut_seg.rfind(ch) for ch in " \t，。；：、,.!?！？/()[]{}&"), default=-1)
                    cut_seg = cut_seg[:b].rstrip() if b >= max(1, rem // 2) else re.sub(r"[A-Za-z0-9]+$", "", cut_seg).rstrip()
                out.append(cut_seg); truncated = True; pos = len(raw); break
            out.append(seg); vis += len(seg)
        tok = m.group(0)
        tok_vis = len(_plain(m.group(1))) if tok.startswith("[") else len(tok.strip("`*"))
        if vis + tok_vis > max(1, limit - 1):
            if tok.startswith("["):
                truncated = True; pos = m.end(); continue
            if not out:
                inner = tok.strip("`*"); wrapper = "`" if tok.startswith("`") else "**"
                out.append(f"{wrapper}{inner[:max(1, limit - 1)]}{wrapper}")
            truncated = True; pos = len(raw); break
        out.append(tok); vis += tok_vis; pos = m.end()
    if pos < len(raw):
        seg = raw[pos:]
        if vis + len(seg) > max(1, limit - 1):
            rem = max(1, limit - 1) - vis; cut_seg = seg[:rem].rstrip()
            if cut_seg and re.match(r"[A-Za-z0-9]$", cut_seg) and rem < len(seg) and re.match(r"[A-Za-z0-9]", seg[rem:rem + 1]):
                b = max((cut_seg.rfind(ch) for ch in " \t，。；：、,.!?！？/()[]{}&"), default=-1)
                cut_seg = cut_seg[:b].rstrip() if b >= max(1, rem // 2) else re.sub(r"[A-Za-z0-9]+$", "", cut_seg).rstrip()
            out.append(cut_seg); truncated = True
        else: out.append(seg)
    joined = _strip_dangling_tail("".join(out).strip())
    if not joined:
        non_link = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+|file:///[^\s)]+)\)", "", raw).strip()
        joined = _close_unmatched_parens(_plain(non_link)[:max(1, limit - 1)].strip()) if non_link else ""
    return (joined + "…") if truncated and joined and not joined.endswith("…") else joined
def _truncate_boundary(text: str, limit: int = 80) -> str:
    return truncate_markdown_safe(text, limit)
def _goal_objectives(dev_root: Path | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    if not dev_root: return result
    handoff = dev_root / "handoff" if dev_root.name != "handoff" else dev_root
    if not handoff.is_dir(): return result
    for ledger in handoff.glob("*/ledger.md"):
        try: text = ledger.read_text(encoding="utf-8")
        except OSError: continue
        match = re.search(r"(?im)^\s*-\s*(?:\*\*)?(?:目标|Goal|Objective)(?:\*\*)?[：:]\s*(.+?)\s*$", text)
        if not match: continue
        objective = re.sub(r"^在\s+~/Development/[A-Za-z0-9_./-]+\s*", "", re.split(r"\s*/\s*验收[：:]?", match.group(1), maxsplit=1)[0].strip())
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
def list_issues_fast(client: Any, team_key: str = "TIA", *, limit: int | None = None, include_comments: bool = False) -> list[dict[str, Any]]:
    try: return client.list_issues(team_key, limit=limit, include_comments=include_comments)
    except TypeError: return client.list_issues(team_key, limit=limit)
def collect_git_parallel(repos: tuple[str, ...], dev_root: Path, target: date, *, run_fn: Callable[..., str], date_in_fn: Callable[[str, date], bool], noise_fn: Callable[[str], bool], use_threads: bool = True) -> tuple[list[dict[str, str]], list[str]]:
    start, end = f"{target} 00:00 +0800", f"{target + timedelta(days=1)} 00:00 +0800"
    def _one(name: str) -> tuple[list[dict[str, str]], list[str]]:
        repo = dev_root / name
        if not (repo / ".git").exists(): return [], [f"Git source unavailable: {name}"]
        try: out = run_fn(["git", "-C", str(repo), "log", "--all", "--since-as-filter", start, "--until", end, "--format=%H%x09%h%x09%s%x09%cI"])
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired): return [], [f"Git source unavailable: {name}"]
        return [{"repo": name, "sha": p[1], "subject": p[2], "timestamp": p[3]} for ln in out.splitlines() if len(p := ln.split("\t", 3)) == 4 and date_in_fn(p[3], target) and not noise_fn(p[2])], []
    if use_threads and len(repos) > 1:
        with ThreadPoolExecutor(max_workers=min(6, len(repos))) as ex: results = list(ex.map(_one, repos))
    else: results = [_one(r) for r in repos]
    return [row for r, _ in results for row in r], [w for _, ws in results for w in ws]
def prefetch_handoff_scopes(handoff_root: Path, target: date, client: Any, cache: dict[str, Any]) -> None:
    if client is None or type(client).__name__ != "GraphQLClient" or not handoff_root.exists(): return
    missing: set[str] = set()
    yday_str = (target - timedelta(days=1)).isoformat()
    for p in handoff_root.glob("*/ledger.md"):
        try: text = p.read_text(encoding="utf-8")
        except OSError: continue
        m = re.search(r"(?im)^\s*(?:[-*+]\s*)?linear(?: issue)?\s*:\s*.*?\b(TIA-\d+)\b", text)
        if not m or (ident := m.group(1)) in cache: continue
        inferred_done = bool(re.search(r"(?im)^\s*(?:[-*+]\s*)?(?:state|status)\s*:\s*(?:done|completed|canceled|cancelled)\b", "\n".join(text.splitlines()[:15])) or "EVT=GOAL_DONE" in text or re.search(r"EVT=GOAL_STATE\b.*\b(?:done|completed|canceled|cancelled)\b", text, re.I))
        if inferred_done and yday_str not in text: continue
        missing.add(ident)
    if len(missing) > 1:
        def _fetch(ident: str) -> None:
            with contextlib.suppress(Exception):
                sc = client.issue_scope(ident)
                if isinstance(sc, dict):
                    for k in (ident, sc.get("id"), sc.get("identifier")):
                        if k: cache[str(k)] = sc
        with ThreadPoolExecutor(max_workers=min(8, len(missing))) as ex: list(ex.map(_fetch, sorted(missing)))
def collect_sources_parallel(target: date, yesterday: date, dev_root: Path, handoff_root: Path, repos: tuple[str, ...], *, linear_fn: Callable[[], Any], git_fn: Callable[[], Any], prs_fn: Callable[[], Any], handoff_fn: Callable[[], Any], parallel: bool = True) -> tuple[Any, Any, Any, Any]:
    del target, yesterday, dev_root, handoff_root, repos
    if not parallel:
        return linear_fn(), git_fn(), prs_fn(), handoff_fn()
    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_git = ex.submit(git_fn)
        fut_prs = ex.submit(prs_fn)
        lin = linear_fn()
        hnd = handoff_fn()
        return lin, fut_git.result(), fut_prs.result(), hnd
def collect_prs_parallel(repos: tuple[str, ...], target: date, *, live: bool, run_fn: Callable[..., str], retry_fn: Callable[..., Any], ts_fn: Callable[[str], datetime | None], date_in_fn: Callable[[str, date], bool], max_pages: int = 50) -> tuple[list[dict[str, Any]], list[str]]:
    def _one(repo: str) -> tuple[list[dict[str, Any]], list[str]]:
        r_rows, r_warn = [], []
        try:
            if live:
                data, page = [], 1
                while True:
                    page_items = json.loads(retry_fn(lambda p=page: run_fn(["gh", "api", f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100&page={p}"], timeout=20), enabled=True))
                    if not isinstance(page_items, list) or any(not isinstance(pr, dict) for pr in page_items): raise ValueError("Invalid PR pages")
                    data.extend(page_items)
                    if len(page_items) < 100 or ((last_upd := ts_fn(page_items[-1].get("updated_at"))) is not None and last_upd.date() < target): break
                    if page >= max_pages: r_warn.append(f"PR pagination cap reached (incomplete): {repo}"); break
                    page += 1
            else:
                data = json.loads(run_fn(["gh", "api", "--paginate", "--slurp", f"repos/{repo}/pulls?state=closed&per_page=100"]))
                if isinstance(data, list) and data and all(isinstance(page, list) for page in data): data = [item for page in data for item in page]
                if not isinstance(data, list) or any(not isinstance(pr, dict) for pr in data): raise ValueError("Invalid PR pages")
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError): return [], [f"PR source unavailable: {repo}"]
        seen, matched = set(), []
        for pr in data:
            if not date_in_fn(pr.get("merged_at"), target) or (number := pr.get("number")) in seen: continue
            seen.add(number); matched.append((pr, number))
        def _fetch_detail(item: tuple[dict[str, Any], Any]) -> tuple[dict[str, Any], str | None]:
            pr, number = item
            try:
                if not isinstance(number, int): raise ValueError("Missing PR number")
                detail = json.loads(retry_fn(lambda n=number: run_fn(["gh", "api", f"repos/{repo}/pulls/{n}"], timeout=20 if live else 15), enabled=live))
                if not isinstance(detail, dict) or any(detail.get(k) is None for k in ("additions", "deletions", "changed_files")): raise ValueError("Missing PR metrics")
                return {**detail, "_pr": pr, "_number": number}, None
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
                return {"_metrics_unavailable": True, "_pr": pr, "_number": number}, f"PR metrics unavailable: {repo}"
        if live and len(matched) > 1:
            with ThreadPoolExecutor(max_workers=min(10, len(matched))) as ex: details = list(ex.map(_fetch_detail, matched))
        else: details = [_fetch_detail(m) for m in matched]
        for detail, warn in details:
            if warn: r_warn.append(warn)
            pr, number = detail["_pr"], detail["_number"]
            r_rows.append({"repo": repo, "number": number, "title": pr.get("title", ""), "url": pr.get("html_url", ""), "_metrics_unavailable": bool(detail.get("_metrics_unavailable")), **{k: detail.get(k) for k in ("additions", "deletions", "changed_files")}})
        return r_rows, r_warn
    if live and len(repos) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(repos))) as ex: results = list(ex.map(_one, repos))
    else: results = [_one(r) for r in repos]
    return [row for r, _ in results for row in r], [w for _, ws in results for w in ws]

__all__ = [name for name in globals() if not name.startswith("__")]
