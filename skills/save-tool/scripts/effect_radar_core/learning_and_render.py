"""Daily-learning confluence, digest rendering, and local radar artifact writes."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
from typing import Any

from .cindy_buddy import CINDY_BOT_ID, CINDY_SCHEDULE_ID, CINDY_SESSION_ID

CST = timezone(timedelta(hours=8))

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
