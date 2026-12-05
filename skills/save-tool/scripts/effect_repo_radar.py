#!/usr/bin/env python3
"""Daily visual effect, icon, and font GitHub radar for Cindy 灵感猎手 Buddy (Zero Execution)."""
from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from effect_radar_core import (  # noqa: E402
    CINDY_BOT_ID,
    CINDY_SCHEDULE_ID,
    CINDY_SESSION_ID,
    collect_daily_learning_items,
    deliver_and_provision_cindy_buddy,
    discover_daily_repos,
    parse_target_date,
    render_digest_markdown,
    verify_visual_media_gate,
    write_local_job_artifacts,
)
from skill_runtime import (  # noqa: E402
    ACI_MAX_BYTES,
    SelfDisclosingArgumentParser,
    compact_json_dumps,
    redact_text,
)

REFERENCE_SKILL = "skills/save-tool/SKILL.md"
REFERENCE_EVAL = "skills/save-tool/references/eval-cases.json"
DEFAULT_CINDY_ROOT = Path.home() / "Library" / "Application Support" / "CindyGlobal"
DEFAULT_JOBS_ROOT = Path.home() / "Library" / "Application Support" / "AIDash" / "jobs"


class _EffectRadarArgumentParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(f"{self.prog}: {redact_text(message)}\n")
        sys.stderr.write("Try `python3 skills/save-tool/scripts/effect_repo_radar.py --help`.\n")
        sys.stderr.write(f"References: {REFERENCE_SKILL} | {REFERENCE_EVAL}\n")
        raise SystemExit(2)


def _count_type(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer value: {raw!r}") from exc
    if val < 3 or val > 5:
        raise argparse.ArgumentTypeError("--count must be between 3 and 5")
    return val


def _read_prior_state(jobs_root: Path) -> dict[str, Any]:
    state_path = Path(jobs_root).expanduser() / "effect-radar" / "state.json"
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def run_effect_radar(
    *,
    date_arg: str = "today",
    count: int = 4,
    publish_cindy_buddy: bool = False,
    provision_only: bool = False,
    cindy_root: Path = DEFAULT_CINDY_ROOT,
    jobs_root: Path = DEFAULT_JOBS_ROOT,
    dev_root: Path | None = None,
    fixtures_json: Path | None = None,
    dry_run: bool = False,
    force: bool = False,
    probe_fn: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    target = parse_target_date(date_arg)
    if int(count) < 3 or int(count) > 5:
        return {
            "ok": False,
            "status": "invalid_count",
            "error": "--count must be in 3..5",
            "zero_execution": True,
        }

    base_meta = {
        "date": target.isoformat(),
        "route": "cindy_native_schedule",
        "trial_mode": True,
        "zero_execution": True,
        "bot_id": CINDY_BOT_ID,
        "canonical_session_id": CINDY_SESSION_ID,
        "schedule_id": CINDY_SCHEDULE_ID,
    }

    if provision_only:
        if dry_run:
            return {
                "ok": True,
                "status": "provision_dry_run",
                "dry_run": True,
                "cindy_provisioned": False,
                "cindy_delivered": False,
                **base_meta,
            }
        cindy_res = deliver_and_provision_cindy_buddy(
            target,
            markdown=None,
            cindy_root=cindy_root,
            deliver_message=False,
        )
        ok_prov = bool(cindy_res.get("cindy_provisioned"))
        return {
            "ok": ok_prov,
            "status": "provisioned" if ok_prov else "cindy_provision_error",
            "dry_run": False,
            **base_meta,
            **cindy_res,
        }

    prior_state = _read_prior_state(jobs_root)
    already_delivered = (
        not dry_run
        and not force
        and prior_state.get("lastDeliveredDate") == target.isoformat()
        and (not publish_cindy_buddy or bool(prior_state.get("cindyDelivered")))
    )
    if already_delivered:
        if publish_cindy_buddy:
            deliver_and_provision_cindy_buddy(
                target,
                markdown=None,
                cindy_root=cindy_root,
                deliver_message=False,
            )
        return {
            "ok": True,
            "status": "skipped_already_delivered",
            "skipped": "already_delivered",
            "dry_run": False,
            "delivered_count": int(prior_state.get("delivered_count", 0) or 0),
            "cindy_delivered": bool(prior_state.get("cindyDelivered")),
            **base_meta,
        }

    discovery = discover_daily_repos(
        target,
        count=int(count),
        jobs_root=jobs_root,
        fixtures_json=fixtures_json,
        force=force,
        probe_fn=probe_fn,
    )
    resolved_dev_root = (
        dev_root
        if dev_root is not None
        else (
            Path.home() / "Development"
            if (Path(jobs_root).expanduser() == DEFAULT_JOBS_ROOT.expanduser() and fixtures_json is None)
            else None
        )
    )
    learning_items = collect_daily_learning_items(target, jobs_root=jobs_root, dev_root=resolved_dev_root)
    discovery["learning_items"] = learning_items
    selected = discovery["selected_repos"]
    markdown = render_digest_markdown(discovery, learning_items=learning_items)

    if len(selected) < 3:
        return {
            "ok": False,
            "status": "insufficient_verified_media_repos",
            "error": f"expected at least 3 verified visual-demo repos, found {len(selected)}",
            "dry_run": bool(dry_run),
            "scanned_count": discovery["scanned_count"],
            "rejected_no_media_count": discovery["rejected_no_media_count"],
            "delivered_count": len(selected),
            "cindy_delivered": False,
            "repos": [
                {
                    "full_name": r["full_name"],
                    "category_tag": r["category_tag"],
                    "primary_media_url": r["media"]["primary_media_url"],
                }
                for r in selected
            ],
            **base_meta,
        }

    repo_summaries = [
        {
            "full_name": r["full_name"],
            "html_url": r["html_url"],
            "category_tag": r["category_tag"],
            "stars": r["stars"],
            "language": r["language"],
            "primary_kind": r["media"]["primary_kind"],
            "primary_media_url": r["media"]["primary_media_url"],
            "live_demo_url": r["media"]["live_demo_url"],
        }
        for r in selected
    ]

    if dry_run:
        return {
            "ok": True,
            "status": "dry_run",
            "dry_run": True,
            "scanned_count": discovery["scanned_count"],
            "rejected_no_media_count": discovery["rejected_no_media_count"],
            "delivered_count": len(selected),
            "learning_count": len(learning_items),
            "learning_items": learning_items,
            "cindy_delivered": False,
            "repos": repo_summaries,
            "markdown_preview": markdown[:1400],
            **base_meta,
        }

    cindy_info: dict[str, Any] = {"cindy_delivered": False, "cindy_provisioned": False}
    if publish_cindy_buddy:
        cindy_info = deliver_and_provision_cindy_buddy(
            target,
            markdown=markdown,
            cindy_root=cindy_root,
            deliver_message=True,
        )
        if not cindy_info.get("cindy_delivered"):
            return {
                "ok": False,
                "status": "cindy_delivery_failed",
                "error": redact_text(str(cindy_info.get("error") or "failed to write CindyGlobal DB")),
                "dry_run": False,
                "delivered_count": len(selected),
                "learning_count": len(learning_items),
                "learning_items": learning_items,
                "cindy_delivered": False,
                **base_meta,
            }

    artifacts = write_local_job_artifacts(
        target,
        markdown=markdown,
        selected_repos=selected,
        jobs_root=jobs_root,
        cindy_delivered=bool(cindy_info.get("cindy_delivered")),
        learning_items=learning_items,
    )
    return {
        "ok": True,
        "status": "delivered",
        "dry_run": False,
        "scanned_count": discovery["scanned_count"],
        "rejected_no_media_count": discovery["rejected_no_media_count"],
        "delivered_count": len(selected),
        "learning_count": len(learning_items),
        "learning_items": learning_items,
        "cindy_delivered": bool(cindy_info.get("cindy_delivered")),
        "cindy_provisioned": bool(cindy_info.get("cindy_provisioned")),
        "repos": repo_summaries,
        **artifacts,
        **base_meta,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = _EffectRadarArgumentParser(
        description="Cindy 灵感猎手 Zero Execution daily visual effect / icon / font GitHub repo radar"
    )
    parser.add_argument("--date", default="today", help="Target date YYYY-MM-DD or 'today' (Asia/Shanghai CST)")
    parser.add_argument("--count", type=_count_type, default=4, help="Number of repos to surface (3..5, default 4)")
    parser.add_argument(
        "--publish-cindy-buddy",
        dest="publish_cindy_buddy",
        action="store_true",
        help="Provision 灵感猎手 Buddy + effect-radar-0530 schedule and deliver digest into CindyGlobal DB",
    )
    parser.add_argument(
        "--provision-only",
        dest="provision_only",
        action="store_true",
        help="Upsert 灵感猎手 Buddy files and effect-radar-0530 schedule without fetching GitHub or posting a message",
    )
    parser.add_argument("--cindy-root", dest="cindy_root", type=Path, default=DEFAULT_CINDY_ROOT)
    parser.add_argument("--jobs-root", dest="jobs_root", type=Path, default=DEFAULT_JOBS_ROOT)
    parser.add_argument(
        "--fixtures-json",
        dest="fixtures_json",
        type=Path,
        default=None,
        help="Deterministic offline candidate JSON file for zero-network tests/evals",
    )
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Skip DB and state.json writes")
    parser.add_argument("--force", action="store_true", help="Re-collect and re-deliver even if already delivered today")
    parser.add_argument("--json", action="store_true", help="Emit bounded <=12KB JSON summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        payload = run_effect_radar(
            date_arg=args.date,
            count=args.count,
            publish_cindy_buddy=args.publish_cindy_buddy,
            provision_only=args.provision_only,
            cindy_root=args.cindy_root,
            jobs_root=args.jobs_root,
            fixtures_json=args.fixtures_json,
            dry_run=args.dry_run,
            force=args.force,
        )
    except ValueError as exc:
        err = {
            "ok": False,
            "status": "invalid_arguments",
            "error": redact_text(str(exc)),
            "zero_execution": True,
        }
        print(compact_json_dumps(err, max_bytes=ACI_MAX_BYTES, preserve_keys=("ok", "status", "error", "zero_execution")))
        return 1

    preserve = (
        "ok",
        "status",
        "date",
        "route",
        "zero_execution",
        "cindy_delivered",
        "schedule_id",
        "bot_id",
        "canonical_session_id",
        "delivered_count",
        "repos",
    )
    if args.json:
        out = compact_json_dumps(payload, max_bytes=ACI_MAX_BYTES, preserve_keys=preserve)
    else:
        out = json.dumps(payload, ensure_ascii=False, indent=2)
        if len(out.encode("utf-8")) > ACI_MAX_BYTES:
            out = compact_json_dumps(payload, max_bytes=ACI_MAX_BYTES, preserve_keys=preserve)
    print(out)
    return 0 if payload.get("ok") else 1


__all__ = [
    "collect_daily_learning_items",
    "render_digest_markdown",
    "run_effect_radar",
    "verify_visual_media_gate",
]


if __name__ == "__main__":
    raise SystemExit(main())
