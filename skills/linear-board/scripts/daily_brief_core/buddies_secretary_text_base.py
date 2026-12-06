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
def _on_date(value: Any) -> bool:
    raise NotImplementedError
