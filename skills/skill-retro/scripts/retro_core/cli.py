"""Isolated CLI extension; legacy commands retain their existing facade."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from skill_runtime.cli_contract import SelfDisclosingArgumentParser, redact_payload, redact_text
from .effectiveness import effectiveness_audit
from .handoff_distill import DEFAULT_ARCHIVE_DIR, handoff_distill

COMMANDS = ("handoff-distill", "effectiveness-audit")


def dispatch(argv: list[str] | None = None) -> int | None:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"-h", "--help"}:
        print("Watermark subcommands: handoff-distill | effectiveness-audit\n")
    if not args or args[0] not in COMMANDS:
        return None
    parser = SelfDisclosingArgumentParser(prog=f"skill_retro.py {args[0]}")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON (also the default).")
    if args[0] == "handoff-distill":
        parser.add_argument("--handoff-root", type=Path, default=Path("~/Development/handoff"))
        parser.add_argument("--domain", default=None, help="Filter the next batch only; scan coverage stays 100%%.")
        parser.add_argument("--batch-size", type=int, default=20)
        parser.add_argument("--write-ledger", type=Path, default=None, help="Write full ledger; reload existing distilled statuses.")
        parser.add_argument("--archive-tier-c", action="store_true", default=False, help="Move idle (>24h, non-active) tier_c_ready_to_archive directories into --archive-dir.")
        parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR, help="Cold archive directory for --archive-tier-c.")
        parser.add_argument("--min-idle-hours", type=float, default=24.0, help="Minimum idle hours before archiving Tier C directories (default 24h).")
    else:
        parser.add_argument("--watermark-json", default=None, help="Inline rule array/object or path to a JSON file.")
    ns = parser.parse_args(args[1:])
    try:
        if args[0] == "handoff-distill":
            payload = handoff_distill(
                ns.handoff_root,
                domain=ns.domain,
                batch_size=ns.batch_size,
                write_ledger=ns.write_ledger,
                archive_tier_c=ns.archive_tier_c,
                archive_dir=ns.archive_dir,
                min_idle_hours=ns.min_idle_hours,
            )
        else:
            payload = effectiveness_audit(ns.watermark_json)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"[skill-retro] {redact_text(str(exc))}\n"
                         "Fix: pass valid input; see subcommand --help.\n"
                         "Reference: skills/skill-retro/references/progressive-evolution-playbook.md\n")
        return 2
    print(json.dumps(redact_payload(payload), ensure_ascii=False, separators=(",", ":")))
    return 0
