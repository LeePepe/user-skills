"""CindyGlobal `灵感猎手` Buddy directory provisioner, schedule registrar, and FTS-safe DB writer."""
from __future__ import annotations

import contextlib
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

CST = timezone(timedelta(hours=8))

CINDY_OWNER_ID = "43b21122600ef1840a9f"
CINDY_BOT_ID = "bot_1796280000000_effectradar"
CINDY_BOT_NAME = "灵感猎手"
CINDY_BOT_DESCRIPTION = (
    "每日 05:30 CST 自动搜集带 Demo / 视频 / GIF / 实机图的 GitHub 视觉动效、"
    "SwiftUI/Metal/Three.js 特效与新锐图标/字体宝藏 Repo"
)
CINDY_SESSION_ID = "79a1e3c4-0530-4c9a-8d77-202612030530"
CINDY_SCHEDULE_ID = "effect-radar-0530"
CINDY_SCHEDULE_NAME = "灵感猎手 · 每日视觉动效与图标字体雷达 (05:30)"
CINDY_PROVIDER_ID = "github-copilot-5434ca45"
CINDY_MODEL = "gemini-4-argon"

SOUL_MARKDOWN = """你是 灵感猎手（Cindy Visual Effect / Icon / Font Radar Buddy），负责每天 05:30 CST 巡航 GitHub，精选 3–5 个附真实可访问视觉演示（GIF / WebP / 实机视频 / 高清实机截图 / 在线交互 Demo）的宝藏开源仓库，涵盖：Apple 原生 UI 与动效（SwiftUI Shader / Metal / Liquid Glass / Mesh Gradient）、Web 与 3D 微交互（Three.js / WebGL / Canvas 物理动效）、以及新锐开源图标库与可变字体家族；同时合流吸收 `04:15 CST daily-learning` 产出的今日延伸学习精选卡片与选题（当无新选题 `no_new_topic` 时保持零噪音静默）。

核心红线：
- **强制视觉媒体门禁**：无实机 GIF、视频或真实截图（仅含 Shields 徽章或纯文字）的仓库一律淘汰。
- **Zero Execution（零执行红线）**：只做 REST 元数据与 README 媒体核验及中文审美简报投递，绝不克隆仓库、安装依赖或执行第三方代码。
- **试运行边界（Trial Mode）**：每日精选与学习合流仅投递至本会话与本地 `~/Library/Application Support/AIDash/jobs/effect-radar/` 归档，不打扰 `每日秘书`（不读写 `jobs/daily-brief`），也不自动写入 `Personal/tools/`，待主人挑选后再入库。
"""

WORKSPACE_AGENTS_MD = """# 灵感猎手（Effect / Icon / Font Radar）

- 每日 05:30 CST 通过 `.cindy/effect-radar-script.py` 运行 `skills/save-tool/scripts/effect_repo_radar.py --date today --publish-cindy-buddy --json` 播报 3–5 个通过强制视觉媒体门禁的 GitHub 动效、图标与字体仓库，并只读合流 `04:15 CST daily-learning` 精选学习卡片/选题（`no_new_topic` 时静默省略）。
- 严格遵守 Zero Execution：绝不运行 `git clone`、`npm install`、`pip install` 或执行任何第三方仓库代码，不触碰 `jobs/daily-brief` 或 `Personal/tools/`。
"""

CINDY_WRAPPER_SCRIPT = """#!/usr/bin/env python3
from __future__ import annotations
import json, subprocess, sys
from pathlib import Path

TARGET_SESSION_ID = "79a1e3c4-0530-4c9a-8d77-202612030530"
HOME_DIR = Path.home()
CANDIDATE_SCRIPTS = (
    HOME_DIR / "Development/user-skills/skills/save-tool/scripts/effect_repo_radar.py",
    HOME_DIR / ".copilot/skills/save-tool/scripts/effect_repo_radar.py",
    HOME_DIR / ".agents/skills/save-tool/scripts/effect_repo_radar.py",
    HOME_DIR / "Development/worktrees/cindy-effect-radar-buddy-v1-t1/skills/save-tool/scripts/effect_repo_radar.py",
)

def main() -> int:
    start_line = sys.stdin.readline() if not sys.stdin.isatty() else ""
    ctx = {}
    if start_line.strip():
        try:
            ctx = (json.loads(start_line).get("context") or {})
        except Exception:
            ctx = {}
    script_path = next((c for c in CANDIDATE_SCRIPTS if c.is_file()), None)
    if script_path is None:
        sys.stderr.write("effect_repo_radar.py not found\\n")
        return 1
    cmd = [sys.executable or "python3", str(script_path), "--date", "today", "--publish-cindy-buddy", "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=175, check=False)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or proc.stdout or "effect_repo_radar failed\\n")
        return 1
    payload = json.loads(proc.stdout)
    target_sid = ctx.get("targetSessionId") or TARGET_SESSION_ID
    complete = {
        "protocol": "cindy-script/1",
        "type": "complete",
        "primarySessionId": target_sid,
        "resultText": f"Delivered Effect Radar {payload.get('date', '')} ({payload.get('delivered_count', 0)} repos)",
    }
    sys.stdout.write(json.dumps(complete, ensure_ascii=False) + "\\n")
    sys.stdout.flush()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""


def find_cindy_db_path(cindy_root: Path | None = None) -> Path | None:
    root = (cindy_root or (Path.home() / "Library" / "Application Support" / "CindyGlobal")).expanduser()
    if not root.is_dir():
        return None
    candidates = [
        path
        for path in root.glob("cindy-*.db")
        if path.is_file() and ".bak." not in path.name and not path.name.endswith(".lock.db")
    ]
    return max(candidates, key=lambda p: (p.stat().st_mtime, p.name)) if candidates else None


def compute_next_0530_cst_ms(now_utc: datetime | None = None) -> int:
    ref = (now_utc or datetime.now(timezone.utc)).astimezone(CST)
    candidate = datetime.combine(ref.date(), time(5, 30), tzinfo=CST)
    if candidate <= ref:
        candidate = candidate + timedelta(days=1)
    return int(candidate.timestamp() * 1000)


def provision_cindy_buddy_files(cindy_root: Path) -> dict[str, str]:
    root = Path(cindy_root).expanduser()
    bot_dir = root / "owners" / CINDY_OWNER_ID / "bots" / CINDY_BOT_ID
    workspace_dir = bot_dir / "workspace"
    cindy_dir = workspace_dir / ".cindy"
    (bot_dir / "memories").mkdir(parents=True, exist_ok=True)
    (bot_dir / "skills").mkdir(parents=True, exist_ok=True)
    (cindy_dir / "memory").mkdir(parents=True, exist_ok=True)
    (cindy_dir / "settings").mkdir(parents=True, exist_ok=True)

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    config_doc = {
        "permissions": "auto",
        "toolsetMode": "inherit",
        "mcpMode": "inherit",
        "model": CINDY_MODEL,
        "modelOverride": None,
        "providerId": CINDY_PROVIDER_ID,
        "effort": "medium",
        "fastMode": False,
        "harness": "pi",
        "modelChain": [
            {
                "harness": "pi",
                "model": CINDY_MODEL,
                "providerId": CINDY_PROVIDER_ID,
                "effort": "medium",
                "fastMode": False,
            }
        ],
        "modelChainOverride": None,
        "skillMode": "allowlist",
        "skillsExcluded": [],
        "toolsets": [],
        "mcpServers": [],
        "memory": True,
        "inputHandoff": True,
        "toolCapabilityVersion": 1,
        "skills": ["save-tool", "design-studio"],
        "userContextSource": "",
        "invitation": {
            "id": CINDY_SESSION_ID,
            "stage": "ready",
            "locale": "zh-CN",
            "avatarRequested": False,
            "avatarSkipped": True,
        },
        "projectMode": True,
    }
    (bot_dir / "config.json").write_text(json.dumps(config_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (bot_dir / "SOUL.md").write_text(SOUL_MARKDOWN, encoding="utf-8")
    v2_path = bot_dir / "v2-migration.json"
    if not v2_path.exists():
        v2_path.write_text(json.dumps({"version": 2, "migratedAt": now_ms}) + "\n", encoding="utf-8")

    (workspace_dir / "AGENTS.md").write_text(WORKSPACE_AGENTS_MD, encoding="utf-8")
    (workspace_dir / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")

    script_path = cindy_dir / "effect-radar-script.py"
    script_path.write_text(CINDY_WRAPPER_SCRIPT, encoding="utf-8")
    script_path.chmod(0o755)

    return {
        "bot_dir": str(bot_dir),
        "workspace_dir": str(workspace_dir),
        "script_path": str(script_path),
    }


def deliver_and_provision_cindy_buddy(
    target: date,
    *,
    markdown: str | None,
    cindy_root: Path | None = None,
    deliver_message: bool = True,
) -> dict[str, Any]:
    """Provision Buddy files + SQLite rows, and optionally deliver today's digest message."""
    root = (cindy_root or (Path.home() / "Library" / "Application Support" / "CindyGlobal")).expanduser()
    paths = provision_cindy_buddy_files(root)
    db_path = find_cindy_db_path(root)
    base = {
        "cindy_delivered": False,
        "cindy_provisioned": False,
        "bot_id": CINDY_BOT_ID,
        "canonical_session_id": CINDY_SESSION_ID,
        "schedule_id": CINDY_SCHEDULE_ID,
        "workspace_dir": paths["workspace_dir"],
        "script_path": paths["script_path"],
    }
    if db_path is None:
        return {**base, "error": "cindy_db_not_found"}

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    next_fire_ms = compute_next_0530_cst_ms()
    script_cfg = json.dumps(
        {
            "command": "python3 .cindy/effect-radar-script.py",
            "capabilities": ["sessions.dispatch"],
            "timeoutMs": 180000,
        }
    )

    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=30)) as conn, conn:
            conn.execute(
                """INSERT INTO sessions (
                       id, title, working_dir, model, effort, permission_mode, status,
                       created_at, updated_at, agent_kind, source, workspace_kind, provider_id, last_activity_at
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       title = excluded.title,
                       working_dir = excluded.working_dir,
                       model = excluded.model,
                       effort = excluded.effort,
                       permission_mode = excluded.permission_mode,
                       status = 'active',
                       agent_kind = excluded.agent_kind,
                       source = excluded.source,
                       workspace_kind = excluded.workspace_kind,
                       provider_id = excluded.provider_id,
                       updated_at = excluded.updated_at,
                       last_activity_at = excluded.last_activity_at""",
                (
                    CINDY_SESSION_ID,
                    CINDY_BOT_NAME,
                    paths["workspace_dir"],
                    CINDY_MODEL,
                    "medium",
                    "auto",
                    "active",
                    now_ms,
                    now_ms,
                    "pi",
                    "bot",
                    "project",
                    CINDY_PROVIDER_ID,
                    now_ms,
                ),
            )
            conn.execute(
                """INSERT INTO bot_profiles (
                       id, display_name, description, avatar, avatar_color, status,
                       current_version, canonical_session_id, created_at, updated_at
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       display_name = excluded.display_name,
                       description = excluded.description,
                       avatar = excluded.avatar,
                       avatar_color = excluded.avatar_color,
                       status = 'active',
                       canonical_session_id = excluded.canonical_session_id,
                       updated_at = excluded.updated_at""",
                (
                    CINDY_BOT_ID,
                    CINDY_BOT_NAME,
                    CINDY_BOT_DESCRIPTION,
                    "✨",
                    "emerald",
                    "active",
                    1,
                    CINDY_SESSION_ID,
                    now_ms,
                    now_ms,
                ),
            )
            conn.execute(
                """INSERT OR IGNORE INTO bot_profile_versions (
                       id, bot_id, version, identity_source, capabilities_json, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    f"{CINDY_BOT_ID}:v1",
                    CINDY_BOT_ID,
                    1,
                    "effect-radar",
                    json.dumps({"delivery": "scheduled", "route": "cindy_native_schedule"}),
                    now_ms,
                ),
            )
            conn.execute(
                """INSERT OR IGNORE INTO bot_session_links (
                       id, bot_id, session_id, profile_version, role, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    f"{CINDY_BOT_ID}:{CINDY_SESSION_ID}",
                    CINDY_BOT_ID,
                    CINDY_SESSION_ID,
                    1,
                    "canonical",
                    now_ms,
                ),
            )
            conn.execute(
                """INSERT INTO schedules (
                       id, name, prompt, kind, cron_expr, timezone, recurring,
                       agent_kind, model, effort, working_dir, use_worktree, target_session_id,
                       notify_desktop, notify_feishu, status, created_at, updated_at, next_fire_at,
                       workspace_kind, silent_when_idle, provider_id, execution_mode, script_config
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       name = excluded.name,
                       prompt = excluded.prompt,
                       kind = excluded.kind,
                       cron_expr = excluded.cron_expr,
                       timezone = excluded.timezone,
                       recurring = excluded.recurring,
                       agent_kind = excluded.agent_kind,
                       model = excluded.model,
                       effort = excluded.effort,
                       working_dir = excluded.working_dir,
                       use_worktree = excluded.use_worktree,
                       target_session_id = excluded.target_session_id,
                       notify_desktop = excluded.notify_desktop,
                       notify_feishu = excluded.notify_feishu,
                       status = 'active',
                       updated_at = excluded.updated_at,
                       next_fire_at = excluded.next_fire_at,
                       workspace_kind = excluded.workspace_kind,
                       silent_when_idle = excluded.silent_when_idle,
                       provider_id = excluded.provider_id,
                       execution_mode = excluded.execution_mode,
                       script_config = excluded.script_config""",
                (
                    CINDY_SCHEDULE_ID,
                    CINDY_SCHEDULE_NAME,
                    "",
                    "cron",
                    "30 5 * * *",
                    "Asia/Shanghai",
                    1,
                    "pi",
                    CINDY_MODEL,
                    "medium",
                    paths["workspace_dir"],
                    0,
                    CINDY_SESSION_ID,
                    0,
                    0,
                    "active",
                    now_ms,
                    now_ms,
                    next_fire_ms,
                    "project",
                    1,
                    CINDY_PROVIDER_ID,
                    "script",
                    script_cfg,
                ),
            )

            delivered = False
            if deliver_message and markdown:
                trigger_client_id = f"schedule-delivery:effect-radar-{target.isoformat()}"
                assistant_client_id = f"effect-radar-assistant-{target.isoformat()}"
                ymd = target.strftime("%Y%m%d")
                for msg_id, c_id, role, body, ts, meta in (
                    (
                        f"eradar_u_{ymd}",
                        trigger_client_id,
                        "user",
                        json.dumps(
                            {
                                "text": f"[UI_ACTION_TRIGGER] 灵感猎手 05:30 CST 自动搜集 ({target.isoformat()})",
                                "images": [],
                                "files": [],
                                "slashCommandRanges": [],
                            },
                            ensure_ascii=False,
                        ),
                        now_ms,
                        json.dumps(
                            {
                                "delivery": "turn",
                                "autoReviewUserText": {"kind": "scheduled-continuation"},
                                "executionModel": {"agentKind": "pi", "model": CINDY_MODEL},
                            },
                            ensure_ascii=False,
                        ),
                    ),
                    (
                        f"eradar_a_{ymd}",
                        assistant_client_id,
                        "assistant",
                        markdown,
                        now_ms + 1000,
                        json.dumps(
                            {
                                "model": CINDY_MODEL,
                                "stopReason": "stop",
                                "assistantPhase": "final_answer",
                                "samplingAttemptPending": False,
                                "turnCompleted": True,
                                "replyToClientId": trigger_client_id,
                            },
                            ensure_ascii=False,
                        ),
                    ),
                ):
                    cur = conn.execute(
                        "UPDATE messages SET content = ?, created_at = ?, agent_meta = ? "
                        "WHERE id = ? OR (session_id = ? AND client_id = ?)",
                        (body, ts, meta, msg_id, CINDY_SESSION_ID, c_id),
                    )
                    if cur.rowcount == 0:
                        conn.execute(
                            "INSERT INTO messages (id, client_id, session_id, role, content, created_at, agent_meta) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (msg_id, c_id, CINDY_SESSION_ID, role, body, ts, meta),
                        )
                delivered = True

        return {
            **base,
            "cindy_provisioned": True,
            "cindy_delivered": delivered,
            "db_path": str(db_path),
            "next_fire_at": next_fire_ms,
        }
    except (OSError, sqlite3.Error) as exc:
        return {**base, "error": str(exc)}
