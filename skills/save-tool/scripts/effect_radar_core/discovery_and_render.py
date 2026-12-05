"""GitHub REST discovery, Chinese digest renderer, and local AIDash archive writer."""
from __future__ import annotations

import base64
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
import urllib.error
from urllib.parse import quote
import urllib.request

from .cindy_buddy import CINDY_BOT_ID, CINDY_SCHEDULE_ID, CINDY_SESSION_ID
from .media_gate import verify_visual_media_gate

CST = timezone(timedelta(hours=8))

STATIC_SEED_REPOS = frozenset({
    "ismnoiet/border-beam-ios", "lucide-icons/lucide", "vercel/geist-font",
    "google/fonts", "hugeicons/hugeicons-react", "nutlope/hallmark", "adrianpartain59/tenfold",
    "signerlabs/shipswift", "dickwu/apple-design-skill", "meliwat/awesome-ios-design-md",
    "voltagent/awesome-design-md", "twostraws/swiftui-agent-skill", "athevon/genjutsu",
    "avdlee/swiftui-agent-skill", "dimillian/skills", "rshankras/claude-code-apple-skills",
    "emilkowalski/skills", "pbakaus/impeccable", "leonxlnx/taste-skill",
    "nextlevelbuilder/ui-ux-pro-max-skill", "vercel-labs/agent-skills",
    "jcarterjohnson/vibecoded-design-tells", "expo/skills", "daveebbelaar/bama",
    "kzhrknt/awesome-design-md-jp",
})
NOISY_REPO_RE = re.compile(
    r"(?i)(?:^awesome-|-awesome$|awesome[-_]|leetcode|interview|cheatsheet|dotfiles|homework|bootcamp|tutorial-only|"
    r"agent[-_]?skills|claude[-_]?skills|cursor[-_]?rules|skill[-_]?library|colecciones|recursos)"
)
OFF_TOPIC_DESC_RE = re.compile(
    r"(?i)\b(?:status\s+monitoring|system\s+monitor|cpu\s+monitor|usb[- ]c\s+cable|vpn\s+client|ad[- ]?blocker|godot|"
    r"mcp\s+server|devtools|agent\s+skills?|skill\s+library|curated\s+list|colecci(?:o|ó)n|colecciones|recursos|awesome\s+list)\b"
)

BUCKET_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "apple_native_motion",
        "tag": "Apple Native 动效",
        "queries": (
            '"SwiftUI" "shader" in:name,description,topics language:Swift stars:>=2 fork:false archived:false',
            '"SwiftUI" "Metal" in:name,description,topics language:Swift stars:>=2 fork:false archived:false',
            '"SwiftUI" ("animation" OR "transition") in:name,description language:Swift stars:>=2 fork:false archived:false',
            '"liquid glass" SwiftUI in:name,description,topics language:Swift stars:>=2 fork:false archived:false',
            '"mesh gradient" SwiftUI in:name,description,topics language:Swift stars:>=2 fork:false archived:false',
            '("border beam" OR "interactive card") SwiftUI in:name,description,topics language:Swift stars:>=2 fork:false archived:false',
        ),
    },
    {
        "id": "web_3d_micro_interactions",
        "tag": "Web & 3D 微交互",
        "queries": (
            '"threejs" shader in:name,description,topics language:TypeScript stars:>=2 fork:false archived:false',
            '"webgl" effect in:name,description,topics stars:>=2 fork:false archived:false',
            '("canvas physics" OR "three.js shader") in:name,description,readme stars:>=2 fork:false archived:false',
            '("micro-interaction" OR "micro-interactions") ui in:name,description,topics stars:>=2 fork:false archived:false',
        ),
    },
    {
        "id": "icon_font_libraries",
        "tag": "图标与字体库",
        "queries": (
            '"animated icons" (react OR svg OR svelte OR vue) in:name,description,topics stars:>=2 fork:false archived:false',
            '"icon library" svg in:name,description,topics stars:>=2 fork:false archived:false',
            '"variable font" in:name,description,topics stars:>=2 fork:false archived:false',
            '"svg icons" (stroke OR animated OR pack) in:name,description,topics stars:>=2 fork:false archived:false',
        ),
    },
)


def parse_target_date(raw: str | None) -> date:
    val = str(raw or "today").strip().lower()
    if not val or val == "today":
        return datetime.now(CST).date()
    return date.fromisoformat(val)


def _resolve_github_token() -> str:
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        tok = os.environ.get(env_key, "").strip()
        if tok:
            return tok
    try:
        out = subprocess.check_output(
            ["gh", "auth", "token"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=4,
        ).strip()
        return out
    except (OSError, subprocess.SubprocessError):
        return ""


def _github_api_get_json(url: str, *, token: str = "", timeout: float = 10.0) -> dict[str, Any] | None:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "CindyEffectRadar/1.1 (+https://github.com/LeePepe/user-skills)",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if int(getattr(resp, "status", 200) or 200) != 200:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        return None


def _fetch_repo_readme(full_name: str, *, token: str = "") -> tuple[str, str]:
    payload = _github_api_get_json(f"https://api.github.com/repos/{full_name}/readme", token=token, timeout=8.0)
    if not isinstance(payload, dict):
        return "", ""
    encoded = str(payload.get("content") or "")
    encoding = str(payload.get("encoding") or "").lower()
    readme_path = str(payload.get("path") or "README.md")
    readme_dir = str(Path(readme_path).parent).replace("\\", "/")
    if readme_dir == ".":
        readme_dir = ""
    if encoding == "base64" and encoded:
        try:
            text = base64.b64decode(encoded).decode("utf-8", errors="replace")
            return text, readme_dir
        except (ValueError, TypeError):
            return "", readme_dir
    return "", readme_dir


def load_fixture_candidates(fixtures_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(Path(fixtures_path).expanduser().read_text(encoding="utf-8"))
    items = (raw.get("candidates") or raw.get("repos") or []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    return [dict(item) for item in items if isinstance(item, dict)]


def _read_seen_repos(jobs_root: Path, *, target: date | None = None, force: bool = False) -> set[str]:
    state_path = Path(jobs_root).expanduser() / "effect-radar" / "state.json"
    seen = set(STATIC_SEED_REPOS)
    if state_path.is_file():
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8"))
            recollect = bool(force and target is not None and str(doc.get("lastDeliveredDate") or "") == target.isoformat())
            today_set = {str(s).strip().casefold() for s in (doc.get("last_delivered_repos") or []) if isinstance(s, str)}
            for slug in doc.get("seen_repos") or []:
                if isinstance(slug, str) and "/" in slug:
                    low = slug.strip().casefold()
                    if not (recollect and low in today_set):
                        seen.add(low)
        except (OSError, json.JSONDecodeError):
            pass
    return seen


def _build_chinese_craft_summary(repo: dict[str, Any], bucket_tag: str, media: dict[str, Any]) -> str:
    raw_desc = re.sub(r"\s+", " ", str(repo.get("description") or "").strip())
    topics = [str(t).strip() for t in (repo.get("topics") or []) if str(t).strip()][:5]
    lang = str(repo.get("language") or "").strip() or "跨端/Web"
    media_badge = (
        "实机 GIF 动图"
        if media.get("primary_kind") == "gif"
        else ("实机演示视频" if media.get("primary_kind") == "video" else "实机高清预览图")
    )
    demo_suffix = "，并附可直接体验的在线交互 Demo" if media.get("live_demo_url") else ""
    topic_hint = f"（核心标签：`{'` / `'.join(topics[:3])}`）" if topics else ""

    if raw_desc and re.search(r"[\u4e00-\u9fff]", raw_desc):
        core = raw_desc.rstrip("。.!！")
        return f"{core}{topic_hint}；仓库内含已核验的{media_badge}{demo_suffix}，适合拆解其视觉细节与交互手感。"
    if raw_desc:
        trimmed = raw_desc if len(raw_desc) <= 130 else raw_desc[:127].rstrip() + "..."
        return (
            f"基于 `{lang}` 构建的{bucket_tag}开源实现：{trimmed}{topic_hint}。"
            f"README 已通过视觉媒体门禁核验（含{media_badge}{demo_suffix}），可直接观察动效曲线、着色器光影或造型比例。"
        )
    return (
        f"基于 `{lang}` 的{bucket_tag}宝藏仓库{topic_hint}，"
        f"已核验包含{media_badge}{demo_suffix}，值得纳入设计灵感与微交互参考。"
    )


def discover_daily_repos(
    target: date,
    *,
    count: int = 4,
    jobs_root: Path,
    fixtures_json: Path | None = None,
    force: bool = False,
    probe_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Discover `count` (`3..5`) fresh visual-media-verified GitHub repos across the 3 buckets."""
    desired = max(3, min(5, int(count)))
    seen_slugs = _read_seen_repos(jobs_root, target=target, force=force)
    day_seed = int(hashlib.sha256(target.isoformat().encode("utf-8")).hexdigest()[:8], 16)

    scanned_count = 0
    rejected_count = 0
    bucket_accepted: dict[str, list[dict[str, Any]]] = {b["id"]: [] for b in BUCKET_SPECS}

    if fixtures_json is not None:
        candidates = load_fixture_candidates(fixtures_json)
        for item in candidates:
            full_name = str(item.get("full_name") or "").strip()
            if not full_name or "/" not in full_name:
                continue
            slug_low = full_name.casefold()
            if slug_low in seen_slugs:
                continue
            repo_name = full_name.split("/", 1)[1]
            desc_str = str(item.get("description") or "")
            b_id = str(item.get("bucket_id") or BUCKET_SPECS[0]["id"])
            lang_str = str(item.get("language") or "").strip()
            if (NOISY_REPO_RE.search(repo_name) or OFF_TOPIC_DESC_RE.search(desc_str)
                    or int(item.get("stargazers_count", 0) or 0) < 2
                    or (b_id == "apple_native_motion" and lang_str and lang_str.casefold() not in {"swift", "metal", "objective-c"})):
                rejected_count += 1
                continue
            scanned_count += 1
            readme_text = str(item.get("readme") or item.get("readme_markdown") or "")
            media = verify_visual_media_gate(
                item,
                readme_text,
                readme_dir=str(item.get("readme_dir") or ""),
                check_http=probe_fn is not None,
                probe_fn=probe_fn,
            )
            if not media["passed"]:
                rejected_count += 1
                continue
            b_id = str(item.get("bucket_id") or BUCKET_SPECS[0]["id"])
            if b_id not in bucket_accepted:
                b_id = BUCKET_SPECS[0]["id"]
            b_tag = next((b["tag"] for b in BUCKET_SPECS if b["id"] == b_id), BUCKET_SPECS[0]["tag"])
            seen_slugs.add(slug_low)
            bucket_accepted[b_id].append(_format_selected_repo(item, b_id, b_tag, media))
    else:
        token = _resolve_github_token()
        sorts = ("updated", "stars")
        for b_idx, bucket in enumerate(BUCKET_SPECS):
            queries = bucket["queries"]
            q_count = len(queries)
            start_offset = (day_seed + b_idx * 3) % q_count
            ordered_queries = [queries[(start_offset + i) % q_count] for i in range(min(2, q_count))]
            sort_mode = sorts[(day_seed + b_idx) % len(sorts)]
            for q_idx, query in enumerate(ordered_queries):
                if len(bucket_accepted[bucket["id"]]) >= 2 and sum(len(v) for v in bucket_accepted.values()) >= desired + 1:
                    break
                page = ((day_seed + q_idx) % 2) + 1
                api_url = (
                    f"https://api.github.com/search/repositories?q={quote(query)}"
                    f"&sort={sort_mode}&order=desc&per_page=10&page={page}"
                )
                search_res = _github_api_get_json(api_url, token=token, timeout=10.0)
                items = (search_res or {}).get("items") if isinstance(search_res, dict) else None
                if not items and page > 1:
                    p1_url = api_url.rsplit("&page=", 1)[0] + "&page=1"
                    search_res = _github_api_get_json(p1_url, token=token, timeout=10.0)
                    items = (search_res or {}).get("items") if isinstance(search_res, dict) else None
                filtered_candidates: list[dict[str, Any]] = []
                for raw_repo in items or []:
                    if not isinstance(raw_repo, dict):
                        continue
                    full_name = str(raw_repo.get("full_name") or "").strip()
                    if not full_name or "/" not in full_name or full_name.casefold() in seen_slugs:
                        continue
                    repo_name = full_name.split("/", 1)[1]
                    desc_str = str(raw_repo.get("description") or "")
                    lang_str = str(raw_repo.get("language") or "").strip()
                    if (raw_repo.get("fork") or raw_repo.get("archived") or int(raw_repo.get("stargazers_count", 0) or 0) < 2
                            or NOISY_REPO_RE.search(repo_name) or OFF_TOPIC_DESC_RE.search(desc_str)
                            or (bucket["id"] == "apple_native_motion" and lang_str.casefold() not in {"swift", "metal", "objective-c"})):
                        continue
                    seen_slugs.add(full_name.casefold())
                    filtered_candidates.append(raw_repo)

                def _eval_candidate(raw_repo: dict[str, Any]) -> dict[str, Any] | None:
                    full_name = str(raw_repo.get("full_name") or "").strip()
                    readme_text, readme_dir = _fetch_repo_readme(full_name, token=token)
                    if not readme_text.strip():
                        return None
                    media = verify_visual_media_gate(raw_repo, readme_text, readme_dir=readme_dir, check_http=True, probe_fn=probe_fn)
                    if not media["passed"]:
                        return None
                    return _format_selected_repo(raw_repo, bucket["id"], bucket["tag"], media)

                if filtered_candidates:
                    scanned_count += len(filtered_candidates)
                    with ThreadPoolExecutor(max_workers=min(5, len(filtered_candidates))) as ex:
                        evaluated = list(ex.map(_eval_candidate, filtered_candidates))
                    for res in evaluated:
                        if res is None:
                            rejected_count += 1
                        elif len(bucket_accepted[bucket["id"]]) < 3:
                            bucket_accepted[bucket["id"]].append(res)
            bucket_accepted[bucket["id"]].sort(
                key=lambda r: (
                    0 if r["media"]["primary_kind"] in {"gif", "video"} else 1,
                    0 if r["media"]["live_demo_url"] else 1,
                    -int(r["stars"]),
                )
            )

    selected: list[dict[str, Any]] = []
    round_idx = 0
    while len(selected) < desired:
        added_in_round = False
        for bucket in BUCKET_SPECS:
            pool = bucket_accepted[bucket["id"]]
            if round_idx < len(pool) and len(selected) < desired:
                selected.append(pool[round_idx])
                added_in_round = True
        if not added_in_round:
            break
        round_idx += 1

    return {
        "target_date": target.isoformat(),
        "scanned_count": scanned_count,
        "rejected_no_media_count": rejected_count,
        "passed_count": sum(len(v) for v in bucket_accepted.values()),
        "selected_repos": selected,
    }


def _format_selected_repo(raw_repo: dict[str, Any], bucket_id: str, bucket_tag: str, media: dict[str, Any]) -> dict[str, Any]:
    full_name = str(raw_repo.get("full_name") or "").strip()
    html_url = str(raw_repo.get("html_url") or f"https://github.com/{full_name}").strip()
    pushed_raw = str(raw_repo.get("pushed_at") or raw_repo.get("updated_at") or "").strip()
    return {
        "full_name": full_name,
        "html_url": html_url,
        "bucket_id": bucket_id,
        "category_tag": bucket_tag,
        "stars": int(raw_repo.get("stargazers_count", 0) or 0),
        "language": str(raw_repo.get("language") or "").strip() or "Multi-lang",
        "pushed_date": pushed_raw[:10] if len(pushed_raw) >= 10 else "近期更新",
        "description": str(raw_repo.get("description") or "").strip(),
        "cn_summary": _build_chinese_craft_summary(raw_repo, bucket_tag, media),
        "media": media,
    }


def _timestamp_cst(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=CST)).astimezone(CST)
    except (TypeError, ValueError):
        return None


def _on_target_date(value: Any, target: date) -> bool:
    parsed = _timestamp_cst(value)
    return parsed is not None and parsed.date() == target


def _safe_http_url(value: Any) -> str:
    text = str(value or "").strip()
    return text if re.match(r"^https?://[^\s<>]+$", text) else ""


def _clean_learning_tldr(raw: Any, limit: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip().strip("*").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip(" ，,、；;：:·-") + "…"
    for ch in ("`", "**"):
        if text.count(ch) % 2 == 1:
            idx = text.rfind(ch)
            text = (text[:idx] + text[idx + len(ch) :]).strip()
    return text


def _parse_frontmatter_and_body(text: str) -> tuple[dict[str, str], str]:
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", text, re.S)
    if not match:
        return {}, text
    front = {
        k.strip(): v.strip().strip("'\"")
        for line in match.group(1).splitlines()
        for k, sep, v in [line.partition(":")]
        if sep
    }
    return front, match.group(2)


def collect_daily_learning_items(
    target: date,
    *,
    jobs_root: Path,
    dev_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Read-only collector for 04:15 CST daily-learning curated topics and knowledge-vault cards."""
    rows: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    blog_root = (Path(dev_root).expanduser() / "leepepe.github.io" / "learn") if dev_root else None

    if dev_root is not None:
        vault_base = Path(dev_root).expanduser() / "Personal" / "knowledge-vault"
        for folder in ("concepts", "craft"):
            root = vault_base / folder
            if not root.is_dir():
                continue
            for path in sorted(root.glob("*.md")):
                try:
                    front, body = _parse_frontmatter_and_body(path.read_text(encoding="utf-8"))
                except OSError:
                    continue
                if front.get("updated") != target.isoformat():
                    continue
                title = (front.get("title") or path.stem.replace("-", " ").title()).strip()
                norm_title = re.sub(r"\s+", " ", title).casefold()
                if not norm_title or norm_title in seen_titles:
                    continue
                tldr_match = re.search(r"##\s*⚡\s*一句话本质（TL;DR）\s*\n(?:>\s*)?([^\n]+)", body)
                tldr = (tldr_match.group(1).strip() if tldr_match else "知识卡片已完成拆解沉淀")
                source_url = next(
                    (_safe_http_url(front.get(k)) for k in ("source_url", "source_repo", "source") if _safe_http_url(front.get(k))),
                    "",
                )
                is_pub = str(front.get("blog_published") or "").strip().casefold() == "true" and (
                    not (blog_root and blog_root.is_dir()) or (blog_root / path.stem / "index.html").is_file()
                )
                url = (
                    _safe_http_url(front.get("published_url") or front.get("url"))
                    or f"https://leepepe.github.io/learn/{path.stem}"
                ) if is_pub else source_url
                seen_titles.add(norm_title)
                rows.append(
                    {
                        "title": title[:80],
                        "url": url,
                        "tldr": _clean_learning_tldr(tldr, 120),
                        "category": "已发博客" if is_pub else f"知识卡片 · {folder}",
                        "source": "knowledge_vault",
                    }
                )
                if len(rows) >= 3:
                    return rows

    state_path = Path(jobs_root).expanduser() / "daily-learning" / "state.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = None
        if isinstance(state, dict):
            on_date = (
                _on_target_date(state.get("sourceAsOf"), target)
                if state.get("sourceAsOf")
                else any(_on_target_date(state.get(k), target) for k in ("lastRunAt", "updatedAt"))
            )
            if on_date:
                raw_items: list[dict[str, Any]] = [
                    it for it in (state.get("items") or []) if isinstance(it, dict)
                ] if isinstance(state.get("items"), list) else []
                ov_status = str(state.get("status") or "").strip().casefold()
                if not raw_items and isinstance(state.get("overviewMd"), str):
                    raw_ov = re.sub(r"\A\s*#[^\n]*\n+", "", state["overviewMd"]).strip()
                    try:
                        ov_doc = json.loads(raw_ov)
                    except (ValueError, TypeError):
                        ov_doc = {}
                    if isinstance(ov_doc, dict):
                        ov_status = str(ov_doc.get("status") or ov_status).strip().casefold()
                        if ov_status != "no_new_topic":
                            raw_items = [t for t in (ov_doc.get("topics") or []) if isinstance(t, dict)]
                if ov_status != "no_new_topic":
                    for item in raw_items:
                        title = str(item.get("title") or item.get("question") or "").strip()
                        if not title or title.casefold() in {"no_new_topic", "none"}:
                            continue
                        norm_title = re.sub(r"\s+", " ", title).casefold()
                        if norm_title in seen_titles:
                            continue
                        url = _safe_http_url(item.get("url"))
                        if (m := re.fullmatch(r"https://leepepe\.github\.io/learn/([^/?#]+)", url)) and not (
                            blog_root and blog_root.is_dir() and (blog_root / m.group(1) / "index.html").is_file()
                        ):
                            url = ""
                        url = url or _safe_http_url(item.get("source_uri") or item.get("source_url"))
                        brief = item.get("learning_brief") if isinstance(item.get("learning_brief"), dict) else {}
                        tldr = str(
                            item.get("tldr")
                            or item.get("summary")
                            or brief.get("why_now")
                            or item.get("why_now")
                            or brief.get("core_question")
                            or "今日延伸学习精选主题"
                        ).strip()
                        track = str(item.get("track") or item.get("category") or "Daily Learning").strip()
                        seen_titles.add(norm_title)
                        rows.append(
                            {
                                "title": title[:80],
                                "url": url,
                                "tldr": _clean_learning_tldr(tldr, 120),
                                "category": track[:40],
                                "source": "daily_learning_state",
                            }
                        )
                        if len(rows) >= 3:
                            break
    return rows


def render_digest_markdown(discovery: dict[str, Any], *, learning_items: list[dict[str, Any]] | None = None) -> str:
    target_str = str(discovery.get("target_date") or "")
    scanned = int(discovery.get("scanned_count", 0) or 0)
    passed = int(discovery.get("passed_count", 0) or 0)
    repos: list[dict[str, Any]] = list(discovery.get("selected_repos") or [])
    resolved_learning = [
        it for it in (learning_items if learning_items is not None else (discovery.get("learning_items") or []))
        if isinstance(it, dict) and str(it.get("title") or "").strip()
    ][:3]

    lines = [
        f"# ✨ 灵感猎手 · 每日视觉动效与图标字体雷达 ({target_str})",
        "",
        (
            f"> 🔍 **今日扫描与门禁统计**：候选扫描 **{scanned}** 个开源仓库 → **{passed}** 个通过强制视觉媒体门禁"
            f"（精选 **{len(repos)}** 个，100% 附可访问 GIF / 视频 / 实机截图预览）  \n"
            f"> 🛡️ **Trial 试运行边界**：当前仅投递 `灵感猎手` Cindy Buddy 会话与本地 `AIDash/jobs/effect-radar/` 归档，"
            f"零代码执行（Zero Execution），不打扰 `每日秘书`，亦不自动写入 `Personal/tools/`。"
        ),
        "",
    ]
    if not repos:
        lines.append("_今日暂无通过强制视觉媒体门禁的新增仓库。_")
    else:
        for idx, item in enumerate(repos, 1):
            media = item.get("media") or {}
            lines.append(
                f"## {idx}. [{item['full_name']}]({item['html_url']}) · `{item['category_tag']}`"
            )
            lines.append(
                f"- **指标**：⭐ `{item['stars']}` · 语言 `{item['language']}` · 最近推送 `{item['pushed_date']}`"
            )
            lines.append(f"- **视觉与交互看点**：{item['cn_summary']}")

            link_parts: list[str] = []
            if media.get("video_url"):
                link_parts.append(f"[🎬 观看实机演示视频]({media['video_url']})")
            if media.get("gifs"):
                link_parts.append(f"[🎞️ 查看实机 GIF 动图]({media['gifs'][0]})")
            elif media.get("screenshots"):
                link_parts.append(f"[🖼️ 查看实机高清截图]({media['screenshots'][0]})")
            if media.get("live_demo_url"):
                link_parts.append(f"[🌐 在线交互 Demo]({media['live_demo_url']})")
            if link_parts:
                lines.append(f"- **直达预览**：{' · '.join(link_parts)}")

            embed_url = str(media.get("embed_image_url") or "").strip()
            if embed_url:
                lines.extend(["", f"![{item['full_name']} preview]({embed_url})"])
            lines.append("")

    if resolved_learning:
        lines.extend(["## 📚 今日延伸学习精选（04:15 Daily Learning 合流）", ""])
        for item in resolved_learning:
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            cat = str(item.get("category") or "Daily Learning").strip()
            tldr = str(item.get("tldr") or "").strip()
            head = f"[{title}]({url})" if url else title
            lines.append(f"- **{head}** · `{cat}`：{tldr}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def write_local_job_artifacts(
    target: date,
    *,
    markdown: str,
    selected_repos: list[dict[str, Any]],
    jobs_root: Path,
    cindy_delivered: bool,
    learning_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write `latest-effect-radar.md`, `archive/<YYYY-MM-DD>.md`, and `state.json` under `effect-radar/`."""
    job_dir = Path(jobs_root).expanduser() / "effect-radar"
    archive_dir = job_dir / "archive"
    job_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    latest_path = job_dir / "latest-effect-radar.md"
    archive_path = archive_dir / f"{target.isoformat()}.md"
    state_path = job_dir / "state.json"

    prior_seen: list[str] = []
    if state_path.is_file():
        try:
            old_state = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(old_state.get("seen_repos"), list):
                prior_seen = [str(s) for s in old_state["seen_repos"] if str(s).strip()]
        except (OSError, json.JSONDecodeError):
            prior_seen = []

    seen_merged: list[str] = []
    seen_lower: set[str] = set()
    for slug in [*prior_seen, *(str(r.get("full_name") or "") for r in selected_repos)]:
        clean = slug.strip()
        if clean and clean.casefold() not in seen_lower:
            seen_lower.add(clean.casefold())
            seen_merged.append(clean)

    latest_path.write_text(markdown, encoding="utf-8")
    archive_path.write_text(markdown, encoding="utf-8")

    resolved_learning = list(learning_items or [])
    state_doc = {
        "lastResult": "success",
        "lastDeliveredDate": target.isoformat(),
        "delivered_count": len(selected_repos),
        "learning_count": len(resolved_learning),
        "last_delivered_repos": [str(r.get("full_name") or "").strip() for r in selected_repos if str(r.get("full_name") or "").strip()],
        "seen_repos": seen_merged,
        "route": "cindy_native_schedule",
        "cindyDelivered": bool(cindy_delivered),
        "bot_id": CINDY_BOT_ID,
        "canonical_session_id": CINDY_SESSION_ID,
        "schedule_id": CINDY_SCHEDULE_ID,
        "updatedAt": datetime.now(CST).isoformat(),
    }
    state_path.write_text(json.dumps(state_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "latest_path": str(latest_path),
        "archive_path": str(archive_path),
        "state_path": str(state_path),
        "seen_repos_total": len(seen_merged),
    }
