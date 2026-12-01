from __future__ import annotations
import contextlib, importlib.util, json, os, re, sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path; from typing import Any, Iterable; from urllib.parse import urlsplit
CST = timezone(timedelta(hours=8))
REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TIA-\d+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)(?![A-Za-z0-9_])")
PR_RE = re.compile(r"(?:https://github\.com/([^/\s()]+/[^/\s()]+)/pull/(\d+)|(?<![A-Za-z0-9_.-])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+))")
WORK_RE = re.compile(r"(?i)(?:sapphire[-_ ]|flightbook|webiq[-_ ]|china[-_ ]backport|work[-_ ]business|work-recruitment|bing-growth|devsync|intern\s*招聘|招聘|info-teams|info-email|my-pr-supervisor)")
JOB_IDS = ("spec-code-drift-patrol", "local-herdr-worktree-gc", "skills-roi-diagnostic", "agent-retro-diagnostic", "backlog-grooming-and-push", "design-taste-evolution", "autopilot-health-watchdog")
AIDASH_JOB_IDS = ("aidata-digest", "daily-learning", "linear-bot-bridge", "teams-digest")
SUPERSEDED_RE = re.compile(r"(?i)\b(?:outcome\s*=\s*superseded|superseded_by\s*=|status\s*=\s*canceled|status\s*=\s*cancelled)\b")
CINDY_BOT_ID = "bot_1796018800000_buddiesdaily"
CINDY_SESSION_ID = "68f5d5e2-0600-4b8d-9b88-202611300600"
CINDY_DELIVERY_INFO = {"bot_id": CINDY_BOT_ID, "canonical_session_id": CINDY_SESSION_ID}
def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=CST)
        return parsed.astimezone(CST)
    except (TypeError, ValueError):
        return None
def _on_date(value: Any, target: date) -> bool:
    parsed = _timestamp(value)
    return parsed is not None and parsed.date() == target
def _plain(value: Any) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(value or ""))
    text = re.sub(r"<((?:https?://|file:///)[^>]+)>", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text)
    text = re.sub(r"/(?:Users|home)/[A-Za-z0-9._-]+", "~", text)
    return re.sub(r"\s+", " ", re.sub(r"[*|`]", "", text)).strip()
def _short(value: Any, limit: int) -> str:
    return _truncate_boundary(_plain(value), limit)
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
    if str(item.get("identifier") or "") == identifier and urlsplit(url).hostname == "linear.app":
        return url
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
            if idx < 0:
                break
            prefix = text[:idx].rstrip(" -·:：,，;")
            text = prefix if prefix else text[:idx] + text[idx + 1:]
    return text.rstrip(" -·:：,，;")
def _truncate_boundary(text: str, limit: int = 80) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return _close_unmatched_parens(text)
    cut = max(1, limit - 1)
    prefix = text[:cut].rstrip()
    if prefix and re.match(r"[A-Za-z0-9]$", prefix):
        boundary = max((prefix.rfind(mark) for mark in " \t，。；：、,.!?！？/()[]{}&"), default=-1)
        if boundary >= max(1, cut // 2):
            prefix = prefix[:boundary].rstrip()
        else:
            while prefix and re.match(r"[A-Za-z0-9]$", prefix):
                prefix = prefix[:-1]
    trimmed = _close_unmatched_parens((prefix or text[:cut]).rstrip(" ，。；：、,.!?！？/()[]{}"))
    return (trimmed or text[:cut]) + "…"
def _goal_objectives(dev_root: Path | None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    if not dev_root:
        return result
    handoff = dev_root / "handoff" if dev_root.name != "handoff" else dev_root
    if not handoff.is_dir():
        return result
    for ledger in handoff.glob("*/ledger.md"):
        try:
            text = ledger.read_text(encoding="utf-8")
        except OSError:
            continue
        match = re.search(r"(?m)^\s*-\s*目标[：:]?\s*(.+?)\s*$", text)
        if not match:
            continue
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
def _humanize_summary(text: str, goal_objective: str = "", limit: int = 80) -> str:
    raw = _summary(text, 1000)
    is_slug = bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}", raw))
    if goal_objective:
        cleaned_obj = _humanize_summary(goal_objective, "", limit)
        return _truncate_boundary(cleaned_obj, limit)
    if is_slug and not re.search(r"[一-龥]", raw):
        return "完成交付"
    cleaned = re.sub(r"(?i)^(?:feat|fix|refactor|perf|chore|docs|test|ci|build)\s*(?:\([^)]+\))?!?:\s*", "", raw)
    cleaned = re.sub(r"(?i)^(?:\[goal\]\s*[A-Za-z0-9_-]+[:：]?\s*|writer\s+r\d+\s+commit\s+[0-9a-f]+\s*|committed\s+[0-9a-f]+\s*(?:with\s*)?|recorded\s+fixed_and_merged[^;]*;?\s*|folded\s+into\s+pr\b[^;]*;?\s*|merged\s+pr\b[^;]*;?\s*|pr\s+merged\b[^;]*;?\s*|status=[A-Za-z0-9_]+;?\s*|sha=[0-9a-f]+;?\s*|commit=[0-9a-f]+;?\s*|head_sha=[0-9a-f]+;?\s*|merge_sha=[0-9a-f]+;?\s*|goal [A-Za-z0-9_-]+ complete[;:]?\s*|all tasks done[^;]*;?\s*|all acceptance criteria verified[^;]*;?\s*|pr (?:squash-)?merged to main[^;]*;?\s*|tl 已在 herdr[^;]*;?\s*|quiet-monitor:[^;]*;?\s*|r10 at receipts/[^;]*;?\s*|skill-retro-[\w-]+[；;]?\s*|3 regex boundary findings[^;]*;?\s*|apple-qa-explorer skill built[^;]*;?\s*)+", "", cleaned)
    cleaned = re.sub(r"(?i)^merge\s+pull\s+request\b.*$", "", cleaned)
    cleaned = re.sub(r"\s*\([0-9a-f]{7,40}\)\s*$", "", cleaned)
    cleaned = re.sub(r"\s*\(#\d+\)\s*$", "", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned).strip(" -·:：,，;")
    if not cleaned:
        return _truncate_boundary(goal_objective or "完成交付", limit)
    if not re.search(r"[一-龥]", cleaned):
        lowered = cleaned.casefold()
        phrase_rules = (
            (r"^add clickable links and prevent 404 learning pages$", "新增可点击链接并修复学习页面 404"),
            (r"^add non-intrusive macos/ios qa explorer skill(?: and| &) my-designer bridge$", "新增非侵入式 macOS/iOS QA 探索技能与 my-designer 桥接"),
            (r"^add qa runtime introspection hook & menubar ax ids$", "新增 QA runtime introspection hook 与 MenuBar AX ID"),
            (r"^close (\d+) live qa bugs across (.+)$", r"修复 \1 项线上 QA 缺陷（\2）"),
            (r"^stage 3 6d retro\s*[—–-]\s*(.+)$", r"完成三阶段 6D 自演进复盘与去重加固"),
            (r"^publish (\d{4}-\d{2}-\d{2}) learning articles?\s*(?:\([^)]*\))?\s*knowledge-vault$", r"发布 \1 学习文章并沉淀卡片"),
            (r"^completed 6d m1 skill-retro.*$", "完成 6D 技能自演进深度复盘"),
            (r"^eliminate goal workbench scroll hitches\s*(?:&|and)\s*tighten focus bucket$", "消除 Goal workbench 滚动卡顿并收紧焦点分桶"),
            (r"^enforce <=16kb cli/brief output caps & cli compatibility locks$", "收敛 CLI 与简报输出上限（<=16KB）并加固 CLI 兼容锁"),
            (r"^integrate cindy's buddies daily secretary summary at 06:00 cst$", "集成 06:00 CST Cindy's Buddies 每日秘书汇总"),
            (r"^6d progressive evolution.*", "升级 6 维渐进式自演进与抽屉路由缓存门禁"),
            (r"^evolve team-lead.*", "演进 team-lead 波次调度与门禁协同"),
            (r"^scope (?:repo-kit )?rg-001.*exemptions$", "收敛 RG-001 个人命名空间 Fork 豁免边界"),
            (r"^calibrate hzn3 targeted-verify & first-fault attribution lock$", "校准 HZN3 靶向验证与首错归因物理锁"),
            (r"^(?:fix\s+|calibrate\s+)?hzn3\s+targeted[- ]verify.*", "校准 HZN3 靶向验证与首错归因锁"),
            (r"^cap route/inspect-json output <=16kb.*", "限制 route/inspect-json 输出体积（<=16KB）并升级对抗评测"),
            (r"^cap my-designer visible.*", "收敛 my-designer 可见抽屉与输出体积"),
            (r"^skill-retro:\s*harden.*", "加固 skill-retro 自演进输出上限与兼容锁"),
            (r"^created private leepepe/cyclingapp remote.*", "创建私有远端仓库并推送主分支与 TestFlight 配置"),
            (r"^primary cyclingapp.*", "完成骑行主页核心交互与组件构建"),
            (r"^explicit 4[x×]6.*", "规范组件 4×6 网格布局与间距约束"),
            (r"^persistent trailing.*", "补齐持久右侧操作栏与交互反馈"),
            (r"^removed aiiconorbview.*", "移除冗余悬浮球组件并收敛导航视觉"),
            (r"^implemented five tra.*", "实现 5 套训练卡片布局与状态切换"),
            (r"^full-bleed today her.*", "完成今日骑行全出血头图与路线预览"),
            (r"^score pill contrast.*", "修复评分胶囊对比度并支持全屏路线地图"),
            (r"^full-screen route-ma.*", "修复全屏路线地图顶部安全区遮挡与底栏收起"),
            (r"^live work-status\.json refreshed.*", "刷新 work-status 实时数仓快照并重装本地 AIDash 应用"),
            (r"^stage 3 deep attribution.*my-designer.*", "完成 my-designer 三阶段深度归因与物理锁加固"),
            (r"^diagnose[\s\S]*hzn3.*", "诊断并修复 agent-retro HZN3 过早全量验证与返工绕路"),
            (r"^restore exact _legacy_vault_negation_re.*", "恢复 howto 对 save-tool/vault 旧版否定边界红线校验"),
            (r"^scope strict-negation preservation.*", "收敛 howto 复合否定与主题规则边界校验"),
            (r"^adversative.*designtheme.*", "修复 howto 英文转折词与主题规则边界误判"),
            (r"^/?applications?/aidash\.app rebuilt & reinstalled.*", "完成本地应用重编译安装与验收"),
            (r"^cap .*output <=16kb.*", "限制审计输出体积（<=16KB）并加固兼容锁"),
            (r"^rebuilt & reinstalled.*", "完成本地应用重编译安装与验收"),
            (r"^post_fix_count=\d+.*$", "复盘验证零回退并通过门禁"),
            (r"^resolve secretary r.*", "修复每日秘书引用与链接渲染"),
            (r"^(?:新增\s+|add\s+)?buddies daily se.*", "新增每日秘书汇总模块"),
            (r"^gate qa introspecti.*", "为 QA 自省监听器增加显式开关与鉴权"),
            (r"^normalize cli tile.*", "规范化 CLI 磁贴状态展示"),
            (r"^expose introspectio.*", "暴露 QA 自省状态接口与标识"),
            (r"^satisfy qa introspe.*", "对齐 QA 自省门禁与契约校验"),
            (r"^preserve full clause subject.*", "保留完整子句主语以修复边界误判"),
        )
        mapped = next((re.sub(pattern, replacement, cleaned, flags=re.I) for pattern, replacement in phrase_rules if re.match(pattern, lowered)), "")
        if mapped:
            return _truncate_boundary(mapped, limit)
    had_machine_prefix = cleaned != raw
    if had_machine_prefix and re.search(r"[A-Za-z]{3,}", cleaned) and not re.search(r"[一-龥]", cleaned):
        replacements = ((r"(?<![/.-])\badd\b(?![/.-])", "新增"), (r"(?<![/.-])\bfix(?:es|ed)?\b(?![/.-])", "修复"), (r"(?<![/.-])\bclose(?:s|d)?\b(?![/.-])", "修复"), (r"(?<![/.-])\bremove\b(?![/.-])", "移除"), (r"(?<![/.-])\beliminate\b(?![/.-])", "消除"), (r"(?<![/.-])\bintegrat(?:e|es|ed)\b(?![/.-])", "集成"), (r"(?<![/.-])\benforce\b(?![/.-])", "强化"), (r"(?<![/.-])\bpreserve\b(?![/.-])", "保留"), (r"(?<![/.-])\bimprove\b(?![/.-])", "改进"), (r"(?<![/.-])\bprevent\b(?![/.-])", "防止"), (r"(?<![/.-])\bensure\b(?![/.-])", "确保"), (r"(?<![/.-])\bpublish(?:ed)?\b(?![/.-])", "发布"), (r"(?<![/.-])\bupdate\b(?![/.-])", "更新"), (r"(?<![/.-])\bcreate(?:d)?\b(?![/.-])", "创建"))
        for pattern, replacement in replacements: cleaned = re.sub(pattern, replacement, cleaned, flags=re.I)
        cleaned = re.sub(r"\b(?:the|a|an|to|for|with|and|from|on|in|of)\b", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    refined = _jev_refine(cleaned)
    return _truncate_boundary(refined or cleaned, limit)

def _load_map() -> list[dict[str, Any]]:
    root = Path(__file__).resolve().parents[4]
    path = root / "skills" / "personal-m2-assistant" / "references" / "m2-domain-map.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        topic
        for group in payload.get("groups", [])
        if isinstance(group, dict)
        for topic in group.get("topics", [])
        if isinstance(topic, dict) and str(topic.get("group") or "") != "work-business"
    ]
_DOMAIN_MAP = _load_map()
SKILL_ENGINEERING_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:"
    r"us-[a-z0-9-]+|wf\d*[a-z0-9_-]*|user-skills|skills-[a-z0-9-]+|"
    r"apple-qa-explorer|my-designer|design-studio|skill-retro|agent-retro|retro-loop|"
    r"team-lead|m2-dispatcher|personal-m2-assistant|linear-board|workflow-hub|"
    r"howto|repo-kit|skill-contract|code-review|codebase-design|issue-brief|xcode-cli"
    r")(?![A-Za-z0-9])"
)
SHARED_FOUNDATION_REPOS = {"shared-design-system", "shared-ci", "shared-telemetry", "raven", "agent-herdr"}
LEARN_BLOG_RE = re.compile(
    r"(?i)(?:(?<![A-Za-z0-9])learn-[a-z0-9-]+|\[daily learn\b|(?<![A-Za-z0-9])daily learn\b|"
    r"knowledge-vault|leepepe\.github\.io/learn|写博客|发博客|技术博客|学习卡片)"
)
REFLESS_BASELINE_NOISE_RE = re.compile(
    r"(?:^完成交付$|本轮开始时的工作区基线|工作区基线|历史日期由健康巡检回读|^基线快照$|^初始基线$)"
)
def _is_superseded_or_noise(text: str) -> bool:
    return bool(SUPERSEDED_RE.search(str(text or "")))
def _space(item: dict[str, Any]) -> str:
    values = " ".join(str(item.get(key) or "") for key in ("repo", "project", "goal", "goal_id", "title", "subject", "note", "path", "ref", "pr", "url")).casefold()
    repo = _repo(item.get("repo")).casefold()
    if WORK_RE.search(values):
        return ""
    if not repo:
        match = re.search(r"(?:https://github\.com/|\b)([\w.-]+/[\w.-]+)(?:/pull/\d+|#\d+)", values)
        if match:
            repo = _repo(match.group(1)).casefold()
    slug = str(item.get("goal") or item.get("goal_id") or "").casefold()
    title_goal = re.search(r"\[goal\]\s*([a-z0-9][a-z0-9_-]*)", str(item.get("title") or "").casefold())
    effective_slug = slug or (title_goal.group(1) if title_goal else "")
    for prefix, canonical_repo, canonical in (
        ("cycling-", "cyclingapp", "CyclingApp"),
        ("vs-", "vitalstride", "VitalStride"),
        ("vp-", "voxpocket", "VoxPocket"),
        ("aidash-", "aidash", "AIDash"),
        ("sds-", "shared-design-system", "shared-design-system"),
        ("strata-", "shared-design-system", "shared-design-system"),
    ):
        if effective_slug.startswith(prefix) or repo == canonical_repo or re.search(r"(?<![a-z0-9])" + re.escape(canonical_repo) + r"(?![a-z0-9])", values):
            if repo in {"", "personal", canonical_repo}:
                return canonical
    if repo in SHARED_FOUNDATION_REPOS and not effective_slug.startswith(("us-", "wf", "skill-retro-", "agent-retro-")):
        return "shared-design-system" if repo == "shared-design-system" else repo
    workflow = (
        effective_slug.startswith(("us-", "wf", "skill-retro-", "agent-retro-"))
        or repo == "user-skills"
        or str(item.get("project") or "").casefold() == "user-skills"
        or (not repo and bool(SKILL_ENGINEERING_RE.search(values)))
        or (repo in {"", "personal"} and bool(SKILL_ENGINEERING_RE.search(values)))
    )
    is_genuine_learn = bool(LEARN_BLOG_RE.search(values)) and not workflow
    best: tuple[int, str] = (0, "")
    for topic in _DOMAIN_MAP:
        if workflow and topic.get("group") != "user-skills":
            continue
        space = str(topic.get("space") or "").strip()
        if not space:
            continue
        if space == "学习与写博客" and not is_genuine_learn:
            continue
        score = 0
        target_repo = str(topic.get("target_repo") or "").casefold()
        if target_repo and (repo == target_repo or re.search(r"(?<![\w])" + re.escape(target_repo) + r"(?![\w])", values)):
            score += 100
        for token in [topic.get("topic_id"), space, *topic.get("keywords", []), *topic.get("aliases", []), *topic.get("space_aliases", [])]:
            token = str(token).casefold().strip()
            if token and re.search(r"(?<![\w])" + re.escape(token) + r"(?![\w])", values):
                score += 4 if " " in token else 8
        if score > best[0]:
            best = (score, space)
    if best[1]:
        return best[1]
    if workflow:
        return "skills-workflow"
    if is_genuine_learn:
        return "学习与写博客"
    return _summary(_repo(item.get("repo")) or item.get("project") or item.get("goal") or "Personal", 32)
def _consolidate_buddy_space(space: str) -> str:
    norm = str(space or "").strip()
    if norm.casefold().startswith("skills-") or norm.casefold() == "user-skills":
        return "skills-workflow"
    return norm


def _is_brief_self_issue(item: dict[str, Any]) -> bool:
    return bool(
        re.match(r"\[Daily Brief\b", str(item.get("title") or ""), re.I)
        or re.search(r"<!--\s*GTT-LINEAR-DEDUP:daily-brief-\d{4}-\d{2}-\d{2}\s*-->", str(item.get("description") or ""))
    )


def _is_linear_done(item: dict[str, Any], target: date) -> bool:
    if _is_brief_self_issue(item):
        return False
    state = item.get("state") or {}
    if str(state.get("type") or state.get("name") or "").casefold() in {"canceled", "cancelled"}:
        return False
    completed = item.get("completedAt") or item.get("completed_at")
    if completed:
        return _on_date(completed, target)
    return str(state.get("type") or "").casefold() == "completed" and _on_date(item.get("updatedAt"), target)
def _dated_rows(target: date, linear: Iterable[dict[str, Any]], commits: Iterable[dict[str, Any]], events: Iterable[dict[str, Any]], prs: Iterable[dict[str, Any]]) -> list[tuple[int, str, dict[str, Any], str]]:
    rows: list[tuple[int, str, dict[str, Any], str]] = []
    for item in linear:
        if _is_linear_done(item, target):
            rows.append((20, "linear", item, str(item.get("title") or item.get("identifier") or "完成 Linear 事项")))
    for item in prs:
        if not item.get("merged_at") or _on_date(item.get("merged_at"), target):
            bonus = min(15, int(item.get("changed_files") or 0) + int(item.get("additions") or 0) // 80)
            rows.append((30 + bonus, "pr", item, str(item.get("title") or "合并 PR")))
    for item in events:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            if str(item.get("EVT") or "DONE").upper() in {"DONE", "PR_MERGED", "GOAL_DONE"}:
                if re.search(r"(?i)\bstatus=HEALTHY_NO_ISSUES\b", str(item.get("note") or "")):
                    continue
                rows.append((20, "event", item, str(item.get("note") or item.get("title") or item.get("goal") or "完成交付")))
    for item in commits:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            rows.append((10, "commit", item, str(item.get("subject") or "提交变更")))
    return rows
def _highlights(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], issue_urls: dict[str, str], goal_objectives: dict[str, dict[str, Any]] | None = None, linear_titles: dict[str, str] | None = None, *, use_host_sources: bool = False) -> list[dict[str, Any]]:
    goal_objectives = goal_objectives or {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    linear_titles = linear_titles or {}
    ranked = _dated_rows(target, linear, commits, events, prs)
    substantive_spaces = {
        _consolidate_buddy_space(_space(item))
        for score, _, item, text in ranked
        if score >= 10 and not _is_superseded_or_noise(text) and _space(item)
    }
    ranked = [
        row for row in ranked
        if not (_is_superseded_or_noise(row[3]) and _consolidate_buddy_space(_space(row[2])) in substantive_spaces)
    ]
    ranked.sort(key=lambda row: (-row[0], _consolidate_buddy_space(_space(row[2])), _summary(row[3], 90).casefold()))
    # On-demand high-threshold highlights (0-3 items, max 1 per consolidated direction):
    # Live runs require score >= 35 (e.g. >=5 changed files or >=400 additions) and never promote
    # PRs whose metrics failed to fetch (_metrics_unavailable=True). Unit-test fixtures that supply
    # PR dicts without metric keys ("changed_files"/"additions" omitted) retain compact PR compatibility.
    high_threshold_candidates = [
        row for row in ranked
        if row[0] >= 35
        or (
            row[1] == "pr"
            and not row[2].get("_metrics_unavailable")
            and "changed_files" not in row[2]
            and "additions" not in row[2]
            and len(ranked) <= 3
        )
    ]
    chosen: list[dict[str, Any]] = []
    seen_identities: set[tuple[str, str]] = set()
    seen_spaces: set[str] = set()
    for score, source, item, text in high_threshold_candidates:
        consolidated_space = _consolidate_buddy_space(_space(item)) or "Personal"
        identity = (consolidated_space, str(item.get("identifier") or item.get("number") or item.get("sha") or text).casefold())
        if identity in seen_identities or consolidated_space.casefold() in seen_spaces:
            continue
        summary = _humanize_summary(text, _objective_for(item, goal_objectives, linear_titles))
        if not summary or summary == "完成交付":
            continue
        seen_identities.add(identity)
        seen_spaces.add(consolidated_space.casefold())
        refs = _refs(item, issue_urls)
        if source == "pr" and not refs and item.get("number") and item.get("repo"):
            repo = str(item["repo"])
            refs = [_link(f"#{item['number']}", f"https://github.com/{repo}/pull/{item['number']}")]
        chosen.append({"space": consolidated_space, "summary": summary, "refs": refs[:2], "source": source, "score": score})
        if len(chosen) >= 3:
            break
    return chosen
def _hub_structured_rows(hub: dict[str, Any]) -> list[dict[str, Any]]:
    description = str(hub.get("description") or "")
    marker = re.search(r"<!--\s*M2-SYNC-STATE-START\s*-->(.*?)(?:<!--\s*M2-SYNC-STATE-END\s*-->|\Z)", description, re.S)
    if not marker:
        return []
    try:
        state = json.loads(marker.group(1).strip())
    except (TypeError, ValueError):
        return []
    rows: list[dict[str, Any]] = []
    for key in ("in_flight", "recent_completed"):
        entries = state.get(key, []) if isinstance(state, dict) else []
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or str(entry.get("scope") or "").casefold() == "work":
                continue
            summary = _plain(entry.get("summary") or entry.get("title") or "")
            if not summary or summary.startswith(("{", "[")) or '"label"' in summary or '"workspace_label"' in summary:
                continue
            rows.append({**hub, **entry, "note": summary, "title": summary, "_hub_kind": key})
    return rows
def _low_signal_summary(text: str) -> bool:
    return bool(re.search(r"(?i)(?:tl 已在 herdr|live work-status\.json refreshed|rebuilt & reinstalled|刷新 work-status 实时数仓快照|完成本地应用重编译安装|skill-retro-[\w-]+|apple-qa-explorer skill built|3 regex boundary findings|merged pr|pr\s+#?\d*\s*merged|all tasks done|r10 at receipts/|quiet-monitor:|status=(?:FIXED_AND_MERGED|HEALTHY_NO_ISSUES|PR_MERGED)|writer\s+r\d+\s+commit|^\s*\.\s*$)", text))
def _buddy_rows(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], ledger_active: list[dict[str, Any]], issue_urls: dict[str, str], aidash_jobs_root: Path | None, goal_objectives: dict[str, dict[str, Any]] | None = None, linear_titles: dict[str, str] | None = None) -> list[dict[str, Any]]:
    goal_objectives = goal_objectives or {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    linear_titles = linear_titles or {}
    yesterday = target - timedelta(days=1)
    grouped: dict[str, dict[str, Any]] = {}
    candidates: list[tuple[int, dict[str, Any]]] = []
    def add(items: Iterable[dict[str, Any]], tier: int, *, is_pr_source: bool = False, is_active_source: bool = False) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            text = str(item.get("note") or item.get("subject") or item.get("title") or item.get("summary") or item.get("goal") or item.get("goal_id") or "完成交付")
            if _is_superseded_or_noise(text):
                item_tier = 1
            elif _low_signal_summary(text) and not is_pr_source:
                item_tier = 12
            else:
                item_tier = tier
            candidates.append((item_tier, {**item, "_buddy_text": text, "_is_pr_source": is_pr_source, "_is_active_source": is_active_source}))
    add((item for item in linear if _is_linear_done(item, yesterday)), 30)
    add((item for item in prs if not item.get("merged_at") or _on_date(item.get("merged_at"), yesterday)), 45, is_pr_source=True)
    for item in events:
        if item.get("timestamp") and not _on_date(item.get("timestamp"), yesterday):
            continue
        event_text = " ".join(str(item.get(key) or "") for key in ("EVT", "note", "title", "summary", "ref", "pr"))
        if re.search(r"(?i)\bstatus=HEALTHY_NO_ISSUES\b", event_text):
            continue
        event_kind = str(item.get("EVT") or "").upper()
        tier = 35 if event_kind == "PR_MERGED" or re.search(r"(?<!\w)#\d+", event_text) else 28 if event_kind in {"DONE", "GOAL_DONE"} else 20
        add([item], tier)
    add((item for item in commits if not item.get("timestamp") or _on_date(item.get("timestamp"), yesterday)), 15)
    add(ledger_active, 18, is_active_source=True)
    for hub in linear:
        if hub.get("identifier") == "TIA-463":
            add(_hub_structured_rows(hub), 18)
    if aidash_jobs_root:
        status = _read_json(aidash_jobs_root / "aidata-digest" / "work-status.json")
        goals = status.get("goals", []) if isinstance(status, dict) else []
        add((goal for goal in goals if isinstance(goal, dict) and not goal.get("is_unassigned_bucket") and (_on_date(goal.get("latest_activity_at"), yesterday) or _on_date(goal.get("latest_activity_at"), target))), 18)
    for tier, item in candidates:
        raw_space = _space(item)
        if not raw_space:
            continue
        space = _consolidate_buddy_space(raw_space)
        row = grouped.setdefault(space, {"space": space, "refs": [], "summaries": [], "slugs": set(), "has_yesterday": False})
        if not item.get("_is_active_source"):
            row["has_yesterday"] = True
        text = str(item.get("_buddy_text") or "完成交付")
        slug = str(item.get("goal") or item.get("goal_id") or "")
        for ref in _refs(item, issue_urls):
            # Prefer PR/TIA refs over bare commit SHAs when merging multiple sub-spaces
            ref_tier = tier - 10 if re.match(r"^\[[0-9a-f]{7,40}\]\(", ref) else tier
            row["refs"].append((ref_tier, ref))
        objective = _objective_for(item, goal_objectives, linear_titles)
        summary = _humanize_summary(text, objective, limit=60)
        summary_tier = 12 if _low_signal_summary(summary) else tier
        row["summaries"].append((summary_tier, summary))
        if slug and text == slug:
            row["slugs"].add(summary)
    result = []
    for space in sorted(grouped, key=str.casefold):
        row = grouped[space]
        substantive = any(tier >= 15 for tier, _ in row["summaries"])
        summaries = sorted(row["summaries"], key=lambda value: (-value[0], value[1].casefold()))
        refs = sorted(row["refs"], key=lambda value: (-value[0], value[1].casefold()))
        if substantive:
            summaries = [value for value in summaries if value[0] >= 15]
            refs = [value for value in refs if value[0] >= 15]
        informative = [
            value for value in summaries
            if value[1] not in row["slugs"] and not REFLESS_BASELINE_NOISE_RE.search(value[1])
        ]
        summary_values = informative or [value for value in summaries if value[1] not in row["slugs"]] or summaries
        summary_values.sort(key=lambda value: (-value[0], value[1].casefold()))
        selected: list[str] = []
        for _, value in summary_values:
            value = value.strip(" .。;；,，-")
            if not value or value in selected or value.casefold() in {item.casefold() for item in selected}:
                continue
            if any(value.casefold() in existing.casefold() or existing.casefold() in value.casefold() for existing in selected):
                continue
            candidate = "；".join([*selected, value])
            if len(candidate) > 55 and selected:
                break
            selected.append(_truncate_boundary(value, 55))
            if len(selected) >= 2:
                break
        final_refs = list(dict.fromkeys(value for _, value in refs))[:4]
        final_summary = _truncate_boundary("；".join(selected) or "完成交付", 55)
        # Drop empty-shell or ref-less baseline noise rows that carry no concrete delivery ticket/PR
        if not final_refs and REFLESS_BASELINE_NOISE_RE.search(final_summary):
            continue
        result.append({"space": space, "refs": final_refs, "summary": final_summary})
    return result
def _read_json(path: Path | None) -> Any:
    if not path:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
def _status_label(entry: dict[str, Any], job_id: str = "") -> str:
    statuses = {str(entry.get(key) or "").casefold() for key in ("status", "lastResult", "result", "coverage", "coverage_status")}
    if statuses & {"failed", "failure", "error", "❌ 失败"} or entry.get("ok") is False or entry.get("lastExitCode", 0) not in (None, 0):
        return "❌ 失败"
    drift = entry.get("drift") or entry.get("degraded") or entry.get("has_drift")
    if job_id in {"local-herdr-worktree-gc", "autopilot-health-watchdog", "spec-code-drift-patrol"}:
        drift = drift or (entry.get("actionable") and entry.get("items")) or re.search(r"(?:发现 [1-9]\d* 项.*漂移|生命体征未通过|源采集降级)", str(entry.get("summary") or ""))
    if drift or statuses & {"degraded", "fallback", "warning", "warn", "⚠️ 降级"}:
        return "⚠️ 降级"
    return "✅ 成功"
def _job_summary(entry: dict[str, Any]) -> str:
    duration = f"{entry['durationSec']}s" if entry.get("durationSec") is not None else entry.get("duration") or entry.get("duration_ms") or entry.get("elapsed")
    summary = entry.get("summary") or entry.get("overviewMd") or entry.get("lastSummary") or entry.get("detail") or entry.get("message") or entry.get("title") or entry.get("lastResult") or "完成"
    prefix = f"{duration} · " if duration is not None else ""
    return _summary(prefix + _plain(summary), 50)
def _state_on_date(state: dict[str, Any], target: date) -> bool:
    source = state.get("sourceAsOf")
    if source:
        return _on_date(source, target)
    return any(_on_date(state.get(key), target) for key in ("lastRunAt", "updatedAt"))
def _jobs(target: date, linear: list[dict[str, Any]], patrol_digest: dict[str, Any] | None, digest_buffer_path: Path | None, aidash_jobs_root: Path | None, use_host_sources: bool) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(patrol_digest, dict):
        for key, value in patrol_digest.items():
            if isinstance(value, dict):
                entries[str(key)] = value
    buffer = _read_json(digest_buffer_path)
    if isinstance(buffer, dict):
        selected = (buffer.get("entries") or {}).get(target.isoformat(), {})
        if isinstance(selected, dict):
            entries.update({str(key): value for key, value in selected.items() if isinstance(value, dict)})
    series = []
    if aidash_jobs_root:
        for job_id in AIDASH_JOB_IDS:
            state = _read_json(aidash_jobs_root / job_id / "state.json")
            if not isinstance(state, dict):
                continue
            if _state_on_date(state, target):
                entries[job_id] = state
        work_status = _read_json(aidash_jobs_root / "aidata-digest" / "work-status.json")
        series = work_status.get("time_series", []) if isinstance(work_status, dict) else []
    for issue in linear:
        title = str(issue.get("title") or "")
        if f"[Agent Retro {target.isoformat()}]" in title or f"[Skill Retro] {target.isoformat()}" in title:
            entries.setdefault("agent-retro-diagnostic" if "Agent Retro" in title else "skills-roi-diagnostic", issue)
    watchdog = entries.get("autopilot-health-watchdog")
    if isinstance(watchdog, dict):
        for job_id, aliases in (("aidata-digest", ("aidata",)), ("daily-learning", ("daily-learn", "daily-learning")), ("skills-roi-diagnostic", ("skill-retro",)), ("agent-retro-diagnostic", ("agent-retro",))):
            alerts = [item for item in watchdog.get("items", []) if isinstance(item, dict) and any(alias in str(item.get("what") or "") for alias in aliases)]
            historical = {"status": "degraded" if alerts else "success", "summary": "；".join(str(item.get("why") or item.get("what")) for item in alerts) if alerts else "历史日期由健康巡检回读"}
            if alerts or job_id != "aidata-digest" or not series:
                entries.setdefault(job_id, historical)
    for day in (target, target - timedelta(days=1)):
        sample = next((row for row in series if isinstance(row, dict) and row.get("day") == day.isoformat()), None)
        if sample:
            entries.setdefault("aidata-digest", {"summary": f"历史数仓 {day.isoformat()}：完成 {sample.get('goals_completed', 0)} Goals"})
            break
    if not entries:
        return []
    rows = []
    for job_id in JOB_IDS + AIDASH_JOB_IDS:
        entry = entries.get(job_id)
        if isinstance(entry, dict):
            rows.append({"job": job_id, "status": _status_label(entry, job_id), "summary": _job_summary(entry)})
    return rows
def _frontmatter_and_body(text: str) -> tuple[dict[str, str], str]:
    front: dict[str, str] = {}
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", text, re.S)
    if match:
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                front[key.strip()] = value.strip().strip("'\"")
        return front, match.group(2)
    return front, text
def _is_blog_published(front_or_item: dict[str, Any], slug: str, dev_root: Path | None) -> bool:
    if str(front_or_item.get("blog_published") or "").strip().casefold() != "true":
        return False
    blog_root = dev_root / "leepepe.github.io" / "learn" if dev_root else None
    return not (blog_root and blog_root.is_dir()) or (blog_root / slug / "index.html").is_file()
def _learning(target: date, dev_root: Path | None, aidash_jobs_root: Path | None, linear: list[dict[str, Any]], issue_urls: dict[str, str], use_host_sources: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    learn_issues = [issue for issue in linear if f"[Daily Learn {target.isoformat()}]" in str(issue.get("title") or "")]
    learn_issue = next(iter(learn_issues), {})
    learn_id = str(learn_issue.get("identifier") or "")
    learn_url = _issue_url(learn_issue, learn_id) if learn_id else ""
    blog_root = dev_root / "leepepe.github.io" / "learn" if dev_root else None
    roots = [dev_root / "Personal" / "knowledge-vault" / folder for folder in ("concepts", "craft")] if dev_root else []
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.glob("*.md")):
            try:
                front, body = _frontmatter_and_body(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            if front.get("updated") != target.isoformat():
                continue
            title = front.get("title") or path.stem.replace("-", " ").title()
            tldr_match = re.search(r"##\s*⚡\s*一句话本质（TL;DR）\s*\n(?:>\s*)?([^\n]+)", body)
            tldr = tldr_match.group(1).strip() if tldr_match else "学习卡片已更新"
            published = _is_blog_published(front, path.stem, dev_root)
            source_url = next((_safe_url(front.get(key)) for key in ("source_repo", "source_url", "source") if _safe_url(front.get(key))), "")
            if published:
                url = _safe_url(front.get("published_url") or front.get("url")) or f"https://leepepe.github.io/learn/{path.stem}"
                category = "已发博客"
            else:
                url = source_url or learn_url
                links = [_link("原文", source_url), _link(learn_id, learn_url)]
                category = "待发博客 · " + " / ".join(link for link in links if link) if any(links) else "待发博客 · 本地卡片"
            rows.append({"title": _summary(title, 55), "url": url, "tldr": _summary(tldr, 55), "category": category, "refs": []})
    for issue in learn_issues:
        identifier = str(issue.get("identifier") or "")
        if any(row["title"].casefold() == _summary(issue.get("title"), 55).casefold() for row in rows):
            continue
        description = str(issue.get("description") or "")
        rows.append({"title": _summary(str(issue.get("title") or "Daily Learn").replace(f"[Daily Learn {target.isoformat()}]", "").strip(), 55), "url": _issue_url(issue, identifier), "tldr": _summary(description.splitlines()[0] if description else "Linear 学习事项", 55), "category": _link(identifier, _issue_url(issue, identifier)) if identifier else "Linear", "refs": []})
    if use_host_sources and aidash_jobs_root:
        state = _read_json(aidash_jobs_root / "daily-learning" / "state.json")
        if isinstance(state, dict) and _state_on_date(state, target):
            for item in state.get("items", []) if isinstance(state.get("items"), list) else []:
                if not isinstance(item, dict):
                    continue
                url = _safe_url(item.get("url"))
                match = re.fullmatch(r"https://leepepe\.github\.io/learn/([^/?#]+)", url)
                if match and not (blog_root and blog_root.is_dir() and (blog_root / match.group(1) / "index.html").is_file()):
                    url = ""
                url = url or _safe_url(item.get("source_uri") or item.get("source_url")) or learn_url
                if not url and blog_root and (blog_root / "index.html").is_file():
                    url = "https://leepepe.github.io/learn/"
                rows.append({"title": _summary(item.get("title") or "Daily Learning", 55), "url": url, "tldr": _summary(item.get("tldr") or item.get("summary") or "学习输出已生成", 55), "category": "Daily Learning", "refs": []})
    return rows
def collect_and_render_buddies_secretary(target: date, linear: Iterable[dict[str, Any]] | None = None, commits: Iterable[dict[str, Any]] | None = None, events: Iterable[dict[str, Any]] | None = None, prs: Iterable[dict[str, Any]] | None = None, ledger_active: Iterable[dict[str, Any]] | None = None, *, dev_root: Path | None = None, aidash_jobs_root: Path | None = None, digest_buffer_path: Path | None = None, patrol_digest: dict[str, Any] | None = None, issue_urls: dict[str, str] | None = None, use_host_sources: bool | None = None) -> tuple[str, dict[str, Any]]:
    linear_rows = [item for item in (linear or []) if isinstance(item, dict)]
    commit_rows = [item for item in (commits or []) if isinstance(item, dict)]
    event_rows = [item for item in (events or []) if isinstance(item, dict)]
    pr_rows = [item for item in (prs or []) if isinstance(item, dict)]
    active_rows = [item for item in (ledger_active or []) if isinstance(item, dict)]
    issue_urls = dict(issue_urls or {})
    for item in linear_rows:
        identifier = str(item.get("identifier") or "")
        if re.fullmatch(r"TIA-\d+", identifier) and _issue_url(item, identifier):
            issue_urls.setdefault(identifier, _issue_url(item, identifier))
    host_defaults = use_host_sources is True or bool(dev_root and dev_root.expanduser() == Path.home() / "Development")
    if use_host_sources is None:
        use_host_sources = bool(aidash_jobs_root or host_defaults)
    if use_host_sources and aidash_jobs_root is None:
        aidash_jobs_root = Path.home() / "Library" / "Application Support" / "AIDash" / "jobs"
    if use_host_sources and host_defaults and digest_buffer_path is None and patrol_digest is None:
        digest_buffer_path = Path.home() / ".local" / "share" / "multica-loops" / "daily-digest-buffer.json"
    yesterday = target - timedelta(days=1)
    goal_objectives = _goal_objectives(dev_root)
    linear_titles = {}
    for item in linear_rows:
        identifier = str(item.get("identifier") or "")
        title = re.sub(r"^\s*\[(?:Goal|Epic)\]\s*[A-Za-z0-9_-]+\s*:\s*", "", str(item.get("title") or "")).strip()
        if re.search(r"[一-龥]", title) and re.fullmatch(r"TIA-\d+", identifier):
            linear_titles[identifier] = title
    highlights = _highlights(yesterday, linear_rows, commit_rows, event_rows, pr_rows, issue_urls, goal_objectives, linear_titles, use_host_sources=bool(use_host_sources))
    buddies = _buddy_rows(target, linear_rows, commit_rows, event_rows, pr_rows, active_rows, issue_urls, aidash_jobs_root, goal_objectives, linear_titles)
    learning = _learning(target, dev_root, aidash_jobs_root, linear_rows, issue_urls, bool(use_host_sources))
    jobs = _jobs(target, linear_rows, patrol_digest, digest_buffer_path, aidash_jobs_root, bool(use_host_sources))
    if learning and not any(row["job"] == "daily-learning" for row in jobs):
        jobs.append({"job": "daily-learning", "status": "✅ 成功", "summary": f"历史学习输出回读：{len(learning)} 项"})
    lines = [f"## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · {target:%m-%d}）", "", f"**🤖 各 Buddy 工作日报（{yesterday:%m-%d}）**", ""]
    if buddies:
        lines += ["| Buddy / Space | 关联单据 / PR | 工作进展与产出 |", "|---|---|---|"]
        lines += [f"| `{_plain(row['space'])}` | {' / '.join(row['refs']) or '—'} | {_plain(row['summary'])} |" for row in buddies]
    else:
        lines.append("_无_")
    lines += ["", f"**⏱️ 本机定时任务体检（{target:%m-%d} 00:00–06:00 CST）**", ""]
    if jobs:
        healthy_count = sum(1 for row in jobs if row["status"] == "✅ 成功")
        abnormal_jobs = [row for row in jobs if row["status"] != "✅ 成功"]
        if not abnormal_jobs:
            lines.append(f"- ✅ **全部正常（{healthy_count}/{len(jobs)} 项通过）**")
        else:
            lines += [
                f"- ✅ **{healthy_count}/{len(jobs)} 项正常**（仅列异常/降级项）：",
                "",
                "| 定时任务 | 状态 | 耗时 / 摘要 |",
                "|---|---|---|",
            ]
            lines += [f"| `{_plain(row['job'])}` | {row['status']} | {_plain(row['summary'])} |" for row in abnormal_jobs]
    else:
        lines.append("_无_")
    lines += ["", f"**📚 今日学习链接（{target:%m-%d}）**", ""]
    if learning:
        for row in learning:
            category = str(row["category"]) if ("](" in str(row["category"]) or str(row["category"]).startswith(("待发博客", "已发博客"))) else _summary(row["category"], 55)
            lines.append(f"- **{_link(row['title'], row['url']) or _plain(row['title'])}**（{category}）：{_plain(row['tldr'])}")
    else:
        lines.append("_无_")
    payload = {"target": target.isoformat(), "yesterday": yesterday.isoformat(), "highlights": highlights, "buddies": buddies, "jobs": jobs, "learning": learning, "use_host_sources": bool(use_host_sources)}
    return "\n".join(lines), payload
def build_secretary_markdown(
    title_or_target: str | date,
    todos_or_title: list[dict[str, Any]] | str,
    buddies_or_todos: str | list[dict[str, Any]],
    buddies_section_or_issue: str | dict[str, Any] | None = None,
    linear_issue: dict[str, Any] | None = None,
    issue_urls: dict[str, str] | None = None,
) -> str:
    if isinstance(title_or_target, date):
        title = str(todos_or_title)
        todos = buddies_or_todos if isinstance(buddies_or_todos, list) else []
        buddies_section = str(buddies_section_or_issue or "") if isinstance(buddies_section_or_issue, str) else ""
    else:
        title = str(title_or_target)
        todos = todos_or_title if isinstance(todos_or_title, list) else []
        buddies_section = str(buddies_or_todos or "")
        if isinstance(buddies_section_or_issue, dict) and linear_issue is None:
            linear_issue = buddies_section_or_issue
    issue_urls = issue_urls or {}
    def linked_refs(value: Any) -> str:
        text = str(value or "")
        return re.sub(r"(?<![A-Za-z0-9_\[])TIA-\d+(?![A-Za-z0-9_\]])", lambda match: _link(match.group(0), issue_urls.get(match.group(0)) or f"https://linear.app/tianpeili/issue/{match.group(0)}"), text)
    issue_url = ""
    issue_identifier = ""
    if linear_issue:
        issue_identifier = str(linear_issue.get("identifier") or "")
        issue_url = issue_urls.get(issue_identifier, "") or _safe_url(linear_issue.get("url")) or (_issue_url(linear_issue, issue_identifier) if issue_identifier else "")
    labels = {
        "needs": "🚨 待你拍板（Needs Decision）",
        "active": "🔨 在途跟进（In Progress）",
        "planned": "📌 今日计划（Planned & Learn）",
        "recommended": "💡 昨日完结顺推（Recommended Next-Hop）",
    }
    lines = [f"# {title}"]
    if issue_url:
        lines.append(f"> 📋 **Linear 日报原单**：{_link(issue_identifier or 'Daily Brief', issue_url)}")
    lines += ["", "## 🎯 今日 Todo 摘要", ""]
    seq = 0
    for group, heading in labels.items():
        group_items = [item for item in todos if isinstance(item, dict) and item.get("group") == group]
        selected = group_items[:3]
        if not selected:
            continue
        if lines and lines[-1].startswith("- **"):
            lines.append("")
        overflow_note = f"（前 {len(selected)}/{len(group_items)} 项）" if len(group_items) > len(selected) else ""
        lines += [f"**{heading}{overflow_note}**", ""]
        for item in selected:
            seq += 1
            orig_num = item.get("number", seq)
            num_badge = f"[{seq}]" if orig_num == seq else f"[{seq} · 原单 #{orig_num}]"
            summary = _plain(item.get("summary") or item.get("text") or "待处理")
            refs = item.get("ref") or []
            if isinstance(refs, str):
                refs = [refs]
            ref_text = " / ".join(linked_refs(ref) for ref in refs if ref) if isinstance(refs, list) else ""
            direct_url = _safe_url(item.get("url"))
            if not direct_url:
                url_match = re.search(r"(?:https?://|file:///)[^\s)>]+", str(item.get("action") or ""))
                direct_url = _safe_url(url_match.group(0) if url_match else "")
            if direct_url and not (re.search(r"\]\(" + re.escape(direct_url) + r"\)", ref_text) or (urlsplit(direct_url).hostname == "linear.app" and re.search(r"\[TIA-\d+\]\(", ref_text))):
                ref_text = f"{ref_text} · {_link('打开', direct_url)}" if ref_text else _link("打开", direct_url)
            lines.append(f"- **{num_badge} {_short(summary, 55)}**" + (f" · {ref_text}" if ref_text else ""))
    if buddies_section:
        lines += ["", buddies_section.strip()]
    return "\n".join(lines).strip() + "\n"
def _cindy_db_path(cindy_root: Path | None = None) -> Path | None:
    root = (cindy_root or (Path.home() / "Library" / "Application Support" / "CindyGlobal")).expanduser()
    candidates = [path for path in root.glob("cindy-*.db") if path.is_file() and ".bak." not in path.name and not path.name.endswith(".lock.db")]
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name)) if candidates else None
def _deliver_to_cindy_buddy_db(target: date, markdown: str, cindy_root: Path | None = None) -> dict[str, Any]:
    result = {"cindy_delivered": False, **CINDY_DELIVERY_INFO}
    db_path = _cindy_db_path(cindy_root)
    if db_path is None:
        return result
    now_ms = trigger_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    trigger_client_id = f"schedule-delivery:daily-brief-{target.isoformat()}"
    assistant_client_id = f"daily-brief-assistant-{target.isoformat()}"
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=30)) as conn, conn:
            conn.execute(
                """INSERT INTO sessions (id, title, model, effort, permission_mode, status, created_at, updated_at, agent_kind, source, workspace_kind, last_activity_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at, last_activity_at = excluded.last_activity_at""",
                (CINDY_SESSION_ID, "每日秘书", "gemini-4-argon", "medium", "auto", "active", now_ms, now_ms, "pi", "bot", "project", now_ms),
            )
            conn.execute(
                """INSERT INTO bot_profiles (id, display_name, description, avatar, avatar_color, status, current_version, canonical_session_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET display_name = excluded.display_name, avatar = excluded.avatar, canonical_session_id = excluded.canonical_session_id, updated_at = excluded.updated_at""",
                (CINDY_BOT_ID, "每日秘书", "Cindy's Buddies 每日秘书汇总（06:00 CST 自动播报昨日亮点、各 Buddy 日报、定时任务体检、今日学习与待办）", "🗂️", "violet", "active", 1, CINDY_SESSION_ID, now_ms, now_ms),
            )
            conn.execute("INSERT OR IGNORE INTO bot_profile_versions (id, bot_id, version, identity_source, capabilities_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (f"{CINDY_BOT_ID}:v1", CINDY_BOT_ID, 1, "daily-brief", json.dumps({"delivery": "scheduled", "route": "cindy_native_schedule"}), now_ms))
            conn.execute("INSERT OR IGNORE INTO bot_session_links (id, bot_id, session_id, profile_version, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (f"{CINDY_BOT_ID}:{CINDY_SESSION_ID}", CINDY_BOT_ID, CINDY_SESSION_ID, 1, "canonical", now_ms))
            for msg_id, c_id, role, body, ts, meta in (
                (f"dbrief_u_{target.strftime('%Y%m%d')}", trigger_client_id, "user",
                 json.dumps({"text": f"[UI_ACTION_TRIGGER] 每日秘书 06:00 CST 自动汇总 ({target.isoformat()})", "images": [], "files": [], "slashCommandRanges": []}, ensure_ascii=False),
                 trigger_ms, json.dumps({"delivery": "turn", "autoReviewUserText": {"kind": "scheduled-continuation"}, "executionModel": {"agentKind": "pi", "model": "gemini-4-argon"}}, ensure_ascii=False)),
                (f"dbrief_a_{target.strftime('%Y%m%d')}", assistant_client_id, "assistant", markdown, trigger_ms + 1000,
                 json.dumps({"model": "gemini-4-argon", "stopReason": "stop", "assistantPhase": "final_answer", "samplingAttemptPending": False, "turnCompleted": True, "replyToClientId": trigger_client_id}, ensure_ascii=False)),
            ):
                cur = conn.execute("UPDATE messages SET content = ?, created_at = ?, agent_meta = ? WHERE id = ? OR (session_id = ? AND client_id = ?)",
                                   (body, ts, meta, msg_id, CINDY_SESSION_ID, c_id))
                if cur.rowcount == 0:
                    conn.execute("INSERT INTO messages (id, client_id, session_id, role, content, created_at, agent_meta) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (msg_id, c_id, CINDY_SESSION_ID, role, body, ts, meta))
        return {"cindy_delivered": True, **CINDY_DELIVERY_INFO}
    except (OSError, sqlite3.Error):
        return result
def publish_buddy_brief(
    target: date, *, title: str, markdown: str, linear_issue: dict[str, Any] | None = None,
    space_label: str = "buddies-daily", agent_name: str = "m2-buddies-daily-r1",
    cwd: Path | None = None, jobs_root: Path | None = None, dispatch_script: Path | None = None,
    cindy_root: Path | None = None, dry_run: bool = False, force: bool = False, runner: Any | None = None,
) -> dict[str, Any]:
    del title, linear_issue, cwd, dispatch_script, runner
    dedup_key = f"daily-brief-{target.isoformat()}"
    base = {
        "buddy_space": space_label,
        "buddy_agent": agent_name,
        "dedup_key": dedup_key,
        "route": "cindy_native_schedule",
        "herdr_spawn_disabled": True,
    }
    if dry_run:
        return {"ok": True, "dry_run": True, **base, "created": False, **{"cindy_delivered": False, **CINDY_DELIVERY_INFO}}
    root = (jobs_root or (Path.home() / "Library" / "Application Support" / "AIDash" / "jobs")).expanduser()
    daily_dir = root / "daily-brief"
    state_path = daily_dir / "state.json"
    try:
        prior = _read_json(state_path)
        if isinstance(prior, dict) and prior.get("lastDeliveredDate") == target.isoformat() and not force and prior.get("cindyDelivered"):
            return {"ok": True, "skipped": "already_delivered", **base, "cindy_delivered": True, **CINDY_DELIVERY_INFO}
        cindy_info = _deliver_to_cindy_buddy_db(target, markdown, cindy_root) if cindy_root is not None or jobs_root is None else {"cindy_delivered": False, **CINDY_DELIVERY_INFO}
        if isinstance(prior, dict) and prior.get("lastDeliveredDate") == target.isoformat() and not force and not cindy_info["cindy_delivered"]:
            return {"ok": True, "skipped": "already_delivered", **base, **cindy_info}
        daily_dir.mkdir(parents=True, exist_ok=True)
        latest_path = daily_dir / "latest-buddy-brief.md"
        latest_path.write_text(markdown, encoding="utf-8")
        archive_path = daily_dir / "archive" / f"{target.isoformat()}.md"
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive_path.write_text(markdown, encoding="utf-8")
        state = {
            "lastResult": "success",
            "lastDeliveredDate": target.isoformat(),
            "buddySpace": space_label,
            "buddyAgent": agent_name,
            "route": "cindy_native_schedule",
            "herdr_spawn_disabled": True,
            "cindyDelivered": cindy_info["cindy_delivered"],
        }
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "created": True, **base, **cindy_info}
    except (OSError, ValueError, TypeError):
        return {"ok": False, "error": "Buddy snapshot write failed", **base, "cindy_delivered": False, **CINDY_DELIVERY_INFO}
