"""Mandatory hard visual media gate & HTTP reachability verifier for effect_repo_radar."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import html
import posixpath
import re
from typing import Any
import urllib.error
from urllib.parse import unquote, urljoin, urlsplit
import urllib.request

BADGE_NOISE_RE = re.compile(
    r"(?i)(?:"
    r"img\.shields\.io|shields\.io|badgen\.net|badge\.fury\.io|/badge/|badges?\.|"
    r"travis-ci\.|circleci\.com|codecov\.io|coveralls\.io|sonarcloud\.io|"
    r"github\.com/[^/\s]+/[^/\s]+/actions/workflows/|github\.com/[^/\s]+/[^/\s]+/workflows/|"
    r"api\.star-history\.com|star-history\.com|contrib\.rocks|opencollective\.com|"
    r"buymeacoffee\.com|ko-fi\.com|patreon\.com|liberapay\.com|"
    r"avatars\.githubusercontent\.com|gravatar\.com|opengraph\.githubassets\.com|"
    r"(?:^|[/_.-])(?:badge|sponsor|sponsors|contributors|avatar|favicon|logo-small|"
    r"qr[-_]?code|qr|wechat|weixin|wx[-_]?qr|alipay|donate|banner|cover|header|social[-_]?preview)(?:[/_.-]|\.[a-z0-9]+$|$)"
    r")"
)
USER_ATTACHMENT_ASSET_RE = re.compile(
    r"^https?://github\.com/user-attachments/assets/[0-9a-fA-F-]{8,}(?:[/?#].*)?$"
)
USER_IMAGES_VIDEO_RE = re.compile(
    r"(?i)^https?://(?:private-)?user-images\.githubusercontent\.com/\S+\.(?:mp4|mov|webm)(?:[?#]\S*)?$"
)
ANIMATED_EXT_RE = re.compile(r"(?i)\.(?:gif|webp)(?:[?#].*)?$")
VIDEO_EXT_RE = re.compile(r"(?i)\.(?:mp4|mov|webm)(?:[?#].*)?$")
SCREENSHOT_EXT_RE = re.compile(r"(?i)\.(?:png|jpe?g)(?:[?#].*)?$")
USER_IMAGES_IMAGE_RE = re.compile(
    r"(?i)^https?://(?:private-)?user-images\.githubusercontent\.com/\S+\.(?:png|jpe?g|gif|webp)(?:[?#]\S*)?$"
)

MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^>\s)]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(\s*<?([^>\s)]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
HTML_MEDIA_ATTR_RE = re.compile(
    r"(?is)<(?:img|video|source)\b[^>]*?\b(?:src|poster)\s*=\s*[\"']([^\"']+)[\"'][^>]*>"
)
BARE_ASSET_URL_RE = re.compile(
    r"https?://(?:github\.com/user-attachments/assets/[0-9a-fA-F-]{8,}|"
    r"(?:private-)?user-images\.githubusercontent\.com/[^\s<>\"')]+)"
)

NON_DEMO_HOMEPAGE_HOSTS = frozenset(
    {
        "github.com",
        "www.github.com",
        "gist.github.com",
        "npmjs.com",
        "www.npmjs.com",
        "pypi.org",
        "crates.io",
        "pkg.go.dev",
        "cocoapods.org",
        "cocoadocs.org",
        "swiftpackageindex.com",
        "pub.dev",
        "rubygems.org",
        "packagist.org",
        "hex.pm",
        "twitter.com",
        "www.twitter.com",
        "x.com",
        "www.x.com",
        "medium.com",
        "youtube.com",
        "www.youtube.com",
        "youtu.be",
        "discord.gg",
        "discord.com",
        "t.me",
    }
)
TRUSTED_DEMO_HOST_SUFFIXES = (
    ".vercel.app",
    ".github.io",
    ".netlify.app",
    ".pages.dev",
    ".stackblitz.io",
    ".codesandbox.io",
    ".cloudflarepages.com",
    ".surge.sh",
    ".onrender.com",
    ".fly.dev",
    ".railway.app",
    ".framer.website",
    ".framer.app",
    ".webflow.io",
)


def is_badge_or_noise_url(url: str, alt_text: str = "") -> bool:
    clean = str(url or "").strip()
    if not clean or clean.startswith(("data:", "mailto:", "javascript:", "#")):
        return True
    if BADGE_NOISE_RE.search(clean):
        return True
    alt_low = str(alt_text or "").strip().casefold()
    if alt_low and any(
        tok in alt_low
        for tok in (
            "build status",
            "ci status",
            "coverage",
            "license",
            "npm version",
            "pod version",
            "spm compatible",
            "swift package manager",
            "star history",
            "contributors",
            "buy me a coffee",
            "sponsor",
            "wechat",
            "weixin",
            "qrcode",
            "qr code",
            "二维码",
            "微信",
            "赞赏",
            "打赏",
            "公众号",
        )
    ):
        return True
    path_low = urlsplit(clean).path.casefold()
    if path_low.endswith(".svg") and not any(k in path_low for k in ("demo", "preview", "showcase", "screenshot")):
        return True
    return False


def resolve_repo_media_url(raw_url: str, full_name: str, default_branch: str = "main", readme_dir: str = "") -> str:
    val = html.unescape(str(raw_url or "").strip())
    if not val or val.startswith(("data:", "mailto:", "javascript:", "#")):
        return ""
    branch = (default_branch or "main").strip() or "main"
    if val.startswith("//"):
        val = "https:" + val
    if re.match(r"^https?://", val, flags=re.I):
        blob_match = re.match(
            r"^https?://github\.com/([^/]+/[^/]+)/(?:blob|raw)/([^?#]+)(?:\?.*)?$",
            val,
            flags=re.I,
        )
        if blob_match:
            repo_slug, sub_path = blob_match.group(1), blob_match.group(2)
            return f"https://raw.githubusercontent.com/{repo_slug}/{sub_path}"
        return val
    rel = val.lstrip("/") if val.startswith("/") else posixpath.normpath(posixpath.join(readme_dir or "", val))
    rel = rel.lstrip("./")
    if not rel or rel.startswith(".."):
        return ""
    return f"https://raw.githubusercontent.com/{full_name}/{branch}/{rel}"


def extract_readme_media_urls(
    readme_text: str,
    *,
    full_name: str,
    default_branch: str = "main",
    readme_dir: str = "",
) -> list[tuple[str, str, str]]:
    """Return deduplicated `(resolved_url, alt_or_label, source_kind)` tuples from README."""
    text = str(readme_text or "")
    items: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def _add(raw_u: str, label: str, src_kind: str) -> None:
        resolved = resolve_repo_media_url(raw_u, full_name, default_branch, readme_dir)
        if not resolved or resolved in seen:
            return
        seen.add(resolved)
        items.append((resolved, label.strip(), src_kind))

    for match in MD_IMAGE_RE.finditer(text):
        _add(match.group(2), match.group(1), "md_image")
    for match in HTML_MEDIA_ATTR_RE.finditer(text):
        tag_text = match.group(0)
        alt_m = re.search(r"\balt\s*=\s*[\"']([^\"']*)[\"']", tag_text, flags=re.I)
        _add(match.group(1), alt_m.group(1) if alt_m else "", "html_media")
    for match in BARE_ASSET_URL_RE.finditer(text):
        _add(match.group(0), "", "bare_asset")
    for match in MD_LINK_RE.finditer(text):
        target = match.group(2)
        if VIDEO_EXT_RE.search(target) or ANIMATED_EXT_RE.search(target) or USER_ATTACHMENT_ASSET_RE.match(target):
            _add(target, match.group(1), "md_link")
    return items


def is_live_demo_homepage(homepage: str, full_name: str = "") -> str:
    url = str(homepage or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, flags=re.I):
        if re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/.*)?$", url):
            url = f"https://{url}"
        else:
            return ""
    parts = urlsplit(url)
    host = (parts.hostname or "").casefold()
    if not host or host in NON_DEMO_HOMEPAGE_HOSTS:
        return ""
    if full_name and full_name.casefold() in url.casefold() and host.endswith("github.com"):
        return ""
    if any(host.endswith(sfx) for sfx in TRUSTED_DEMO_HOST_SUFFIXES):
        return url
    return url


def probe_url_reachable(url: str, *, timeout: float = 4.0) -> tuple[bool, str]:
    """Perform a fast Range GET (`bytes=0-64`, fallback HEAD) returning `(reachable, content_type)`."""
    clean = str(url or "").strip()
    if not clean.startswith(("http://", "https://")):
        return False, ""
    headers = {
        "User-Agent": "CindyEffectRadar/1.1 (+https://github.com/LeePepe/user-skills)",
        "Range": "bytes=0-64",
        "Accept": "*/*",
    }
    for method in ("GET", "HEAD"):
        req_headers = dict(headers)
        if method == "HEAD":
            req_headers.pop("Range", None)
        req = urllib.request.Request(clean, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200) or 200)
                ctype = str(resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if code in {200, 206}:
                    return True, ctype
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and method == "GET":
                ctype = str(exc.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                return True, ctype
            if method == "GET" and exc.code in {403, 405}:
                continue
            return False, ""
        except (OSError, urllib.error.URLError, ValueError):
            return False, ""
    return False, ""


def _classify_media_url(url: str, source_kind: str, content_type: str = "") -> str:
    """Return `'gif'`, `'video'`, `'screenshot'`, or `''`."""
    ctype = (content_type or "").lower()
    if ctype.startswith("video/"):
        return "video"
    if ctype in {"image/gif", "image/webp"}:
        return "gif"
    if ctype in {"image/png", "image/jpeg", "image/jpg"}:
        return "screenshot"
    unquoted = unquote(url)
    if ANIMATED_EXT_RE.search(unquoted):
        return "gif"
    if VIDEO_EXT_RE.search(unquoted) or USER_IMAGES_VIDEO_RE.match(url):
        return "video"
    if USER_ATTACHMENT_ASSET_RE.match(url):
        return "screenshot" if source_kind in {"md_image", "html_media"} else "video"
    if SCREENSHOT_EXT_RE.search(unquoted) or USER_IMAGES_IMAGE_RE.match(url):
        return "screenshot"
    return ""


def verify_visual_media_gate(
    repo: dict[str, Any],
    readme_text: str,
    *,
    readme_dir: str = "",
    check_http: bool = True,
    probe_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Evaluate Hard Visual Media Gate on a candidate GitHub repository."""
    full_name = str(repo.get("full_name") or "").strip()
    default_branch = str(repo.get("default_branch") or "main").strip() or "main"
    homepage_raw = str(repo.get("homepage") or "").strip()
    probe = probe_fn or (lambda u: probe_url_reachable(u, timeout=4.0))

    raw_candidates = extract_readme_media_urls(
        readme_text,
        full_name=full_name,
        default_branch=default_branch,
        readme_dir=readme_dir,
    )

    gifs: list[str] = []
    videos: list[str] = []
    screenshots: list[str] = []

    eligible: list[tuple[str, str]] = []
    for url, label, src_kind in raw_candidates:
        if is_badge_or_noise_url(url, label):
            continue
        prelim_kind = _classify_media_url(url, src_kind)
        if not prelim_kind:
            continue
        eligible.append((url, src_kind))
        if len(eligible) >= 6:
            break

    probe_results: dict[str, tuple[bool, str]] = {}
    if check_http and eligible:
        urls_to_probe = [u for u, _ in eligible]
        if probe_fn is None and len(urls_to_probe) > 1:
            with ThreadPoolExecutor(max_workers=min(6, len(urls_to_probe))) as ex:
                for u, res in zip(urls_to_probe, ex.map(probe, urls_to_probe)):
                    probe_results[u] = res
        else:
            for u in urls_to_probe:
                probe_results[u] = probe(u)

    for url, src_kind in eligible:
        prelim_kind = _classify_media_url(url, src_kind)
        ctype = ""
        if check_http:
            ok, ctype = probe_results.get(url, (False, ""))
            if not ok:
                continue
            if ctype.startswith("text/html") and not USER_ATTACHMENT_ASSET_RE.match(url):
                continue
        final_kind = _classify_media_url(url, src_kind, ctype) or prelim_kind
        if final_kind == "gif" and url not in gifs:
            gifs.append(url)
        elif final_kind == "video" and url not in videos:
            videos.append(url)
        elif final_kind == "screenshot" and url not in screenshots:
            screenshots.append(url)

    live_demo = is_live_demo_homepage(homepage_raw, full_name)
    if live_demo and check_http:
        ok_demo, _ = probe(live_demo)
        if not ok_demo:
            live_demo = ""

    has_visual_asset = bool(gifs or videos or screenshots)
    passed = has_visual_asset
    primary_kind = "gif" if gifs else ("video" if videos else ("screenshot" if screenshots else ""))
    primary_url = gifs[0] if gifs else (videos[0] if videos else (screenshots[0] if screenshots else ""))
    embed_image = gifs[0] if gifs else (screenshots[0] if screenshots else "")
    video_url = videos[0] if videos else ""

    reason = (
        f"verified_{primary_kind}" + ("_plus_live_demo" if live_demo else "")
        if passed
        else ("live_demo_without_readme_visual_media" if live_demo else "no_verified_visual_media")
    )
    return {
        "passed": passed,
        "reason": reason,
        "primary_kind": primary_kind,
        "primary_media_url": primary_url,
        "embed_image_url": embed_image,
        "video_url": video_url,
        "live_demo_url": live_demo,
        "gifs": gifs[:3],
        "videos": videos[:2],
        "screenshots": screenshots[:3],
    }
