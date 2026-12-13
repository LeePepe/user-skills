from __future__ import annotations

from .core_common import *
from .core_eval import *
from .core_facts import *
from .core_routing import *
from .core_jev_calibrate import *
from .core_auto_loopback import *

def _add_output_flags(command: argparse.ArgumentParser) -> None:
    command.add_argument("--json", action="store_true", help="Emit machine-readable JSON (the default output format).")
    command.add_argument("--summary", "--compact", dest="compact", action="store_true", help="Bound output to a compact summary.")


def _add_repo_aliases(command: argparse.ArgumentParser, *, default: str | None = None, include_path: bool = True) -> None:
    flags = ("--repo", "--root", "--dir", "--target-dir", "--path") if include_path else ("--repo", "--root", "--dir", "--target-dir")
    command.add_argument(*flags, dest="repo", default=default)


def parser() -> argparse.ArgumentParser:
    root_parser = _SelfDisclosingContractParser()
    sub = root_parser.add_subparsers(dest="command", parser_class=_SelfDisclosingContractParser)

    init = sub.add_parser("init")
    init.add_argument("--skill", required=True)
    init.add_argument("--category", required=True)
    init.add_argument("--version", default="1.0.0", help="Semantic version X.Y.Z for .claude-plugin/plugin.json")
    init.add_argument("--design", action="store_true")
    _add_repo_aliases(init, default=None)
    _add_output_flags(init)

    sink = sub.add_parser("sink-rule")
    sink.add_argument("--skill", required=True)
    sink.add_argument("--kind", choices=["regex-gate", "case-card", "mental-model"], required=True)
    sink.add_argument("--id")
    sink.add_argument("--target-file")
    sink.add_argument("--replace-row", help="Explicitly replace this exact existing row; otherwise append safely.")
    sink.add_argument("--allow-replace-verified", action="store_true", help="Explicitly allow verified removal of protected existing value (never bypasses Zero-PII).")
    sink.add_argument("--section")
    sink.add_argument("--value", "--fact", "--rule", "--insight", dest="value", default="")
    sink.add_argument("--enforcement", default="", help="Optional enforcement detail for the incoming rule.")
    sink.add_argument("--platforms", default="desktop,mobile,web")
    sink.add_argument("--dimensions", default="")
    sink.add_argument("--containers", default="")
    sink.add_argument("--title", default="")
    sink.add_argument("--severity", default="Medium")
    sink.add_argument("--regex", default="")
    sink.add_argument("--remediation", default="")
    sink.add_argument("--bad-snippet", default=None)
    sink.add_argument("--good-snippet", default=None)
    _add_repo_aliases(sink, default=None)
    _add_output_flags(sink)

    add_p = sub.add_parser("add-case")
    add_p.add_argument("--skill", required=True)
    _add_repo_aliases(add_p, default=None)
    add_p.add_argument("--drawer", default="references/eval-cases.json")
    add_p.add_argument("--id", default="auto")
    add_p.add_argument("--title", required=True)
    add_p.add_argument("--tags", default="")
    add_p.add_argument("--routes", default="")
    add_p.add_argument("--layers", default="")
    add_p.add_argument("--platforms", default="")
    add_p.add_argument("--dimensions", default="")
    add_p.add_argument("--containers", default="")
    add_p.add_argument("--symptom", default="")
    add_p.add_argument("--fix-rule", default="")
    add_p.add_argument("--forbidden-regex", default="")
    add_p.add_argument("--bad-snippet", default=None)
    add_p.add_argument("--good-snippet", default=None)
    add_p.add_argument("--cmd", default="")
    add_p.add_argument("--expect-exit", type=int, default=0)
    add_p.add_argument("--expect-contains", default="")
    add_p.add_argument("--expect-json-subset", default="")
    add_p.add_argument("--file", default="")
    add_p.add_argument("--must-contain", default="")
    add_p.add_argument("--must-not-contain", default="")
    add_p.add_argument("--negative-cmd", default="", help="Standalone command self-test requiring a genuine nonzero exit")
    add_p.add_argument("--expect-fail-exit", type=int, default=None)
    add_p.add_argument("--negative-stdout-contains", default="")
    add_p.add_argument("--negative-stderr-contains", default="")
    _add_output_flags(add_p)

    eval_p = sub.add_parser("eval")
    eval_group = eval_p.add_mutually_exclusive_group(required=False)
    eval_group.add_argument("--all", action="store_true")
    eval_group.add_argument("--skill", action="append", default=None)
    eval_p.add_argument("--skills", action="append", default=None)
    eval_p.add_argument("target_arg", nargs="?")
    _add_repo_aliases(eval_p)
    eval_p.add_argument("--drawer", default=None)
    eval_p.add_argument("--jobs", type=int, default=None)
    eval_p.add_argument("--strict", action="store_true")
    eval_p.add_argument("--no-cache", action="store_true")
    _add_output_flags(eval_p)

    target_p = sub.add_parser("eval-target")
    target_p.add_argument("--skills", action="append", default=None, help="Comma-separated or repeatable skill names, or 'auto'")
    target_p.add_argument("--skill", action="append", default=None)
    target_p.add_argument("--worktree", default=None)
    target_p.add_argument("--handoff-dir", default=None)
    target_p.add_argument("--phase", choices=["spec", "code", "all"], default="all")
    target_p.add_argument("--receipt-out", default=None)
    _add_repo_aliases(target_p)
    target_p.add_argument("--strict", action="store_true")
    _add_output_flags(target_p)

    desc_p = sub.add_parser("description-eval")
    desc_group = desc_p.add_mutually_exclusive_group(required=False)
    desc_group.add_argument("--all", action="store_true")
    desc_group.add_argument("--skill", action="append", default=None)
    desc_p.add_argument("--skills", action="append", default=None)
    desc_p.add_argument("target_arg", nargs="?")
    _add_repo_aliases(desc_p)
    desc_p.add_argument("--mock-jev-json", default=None)
    desc_p.add_argument("--strict", action="store_true")
    _add_output_flags(desc_p)

    star_p = sub.add_parser("sync-jev-stars")
    star_group = star_p.add_mutually_exclusive_group(required=True)
    star_group.add_argument("--skill", default=None)
    star_group.add_argument("--all", action="store_true")
    _add_repo_aliases(star_p)
    star_p.add_argument("--db-path", "--falcon-db", dest="db_path", default=None)
    star_p.add_argument("--state-file", default=None)
    star_p.add_argument("--max-per-skill", type=int, default=15)
    star_p.add_argument("--source-name", default=None)
    star_p.add_argument("--cmd-template", default=None)
    star_p.add_argument("--include-anomalies", action="store_true")
    star_p.add_argument("--auto-harvest", action="store_true")
    star_p.add_argument("--dry-run", action="store_true")
    _add_output_flags(star_p)

    harvest_p = sub.add_parser("auto-harvest-jev")
    harvest_group = harvest_p.add_mutually_exclusive_group(required=False)
    harvest_group.add_argument("--all", action="store_true")
    harvest_group.add_argument("--skill", action="append", default=None)
    harvest_p.add_argument("--skills", action="append", default=None)
    _add_repo_aliases(harvest_p)
    harvest_p.add_argument("--db-path", "--falcon-db", dest="db_path", default=None)
    harvest_p.add_argument("--state-file", default=None)
    harvest_p.add_argument("--max-per-skill", type=int, default=15)
    harvest_p.add_argument("--dry-run", action="store_true")
    _add_output_flags(harvest_p)

    evo_p = sub.add_parser("enqueue-evolution")
    evo_p.add_argument("--skill", default=None)
    evo_p.add_argument("--reason", default="")
    evo_p.add_argument("--metric-key", default="degradation")
    evo_p.add_argument("--metric-value", type=float, default=0.0)
    evo_p.add_argument("--consecutive-breaches", type=int, default=2)
    evo_p.add_argument("--min-breaches", type=int, default=2)
    evo_p.add_argument("--action-scope", default="in_skill_autonomous", choices=["in_skill_autonomous", "create_new_skill", "retire_whole_skill"])
    evo_p.add_argument("--from-roi-report", default=None)
    evo_p.add_argument("--queue-path", default=None)
    _add_repo_aliases(evo_p)
    _add_output_flags(evo_p)

    precheck_p = sub.add_parser("precheck-evolution")
    precheck_p.add_argument("--queue-path", default=None)
    precheck_p.add_argument("--roi-snapshot", default=None)
    precheck_p.add_argument("--cindy-precheck", action="store_true")
    precheck_p.add_argument("--dry-run", action="store_true")
    _add_repo_aliases(precheck_p)
    _add_output_flags(precheck_p)

    claim_p = sub.add_parser("claim-evolution")
    claim_p.add_argument("--max-items", type=int, default=3)
    claim_p.add_argument("--lease-minutes", type=int, default=60)
    claim_p.add_argument("--skill", default=None)
    claim_p.add_argument("--queue-path", default=None)
    _add_repo_aliases(claim_p)
    _add_output_flags(claim_p)

    comp_p = sub.add_parser("complete-evolution")
    comp_p.add_argument("--skill", required=True)
    comp_p.add_argument("--dedup-key", default=None)
    comp_p.add_argument("--metric-key", default=None)
    comp_p.add_argument("--outcome", required=True, choices=["verifying_5_runs", "healed", "healthy_false_alarm"])
    comp_p.add_argument("--commit-sha", default=None)
    comp_p.add_argument("--before-summary", default=None)
    comp_p.add_argument("--after-summary", default=None)
    comp_p.add_argument("--agent-action", default=None)
    comp_p.add_argument("--queue-path", default=None)
    _add_repo_aliases(comp_p)
    _add_output_flags(comp_p)

    list_evo_p = sub.add_parser("list-evolution")
    list_evo_p.add_argument("--active-only", action="store_true")
    list_evo_p.add_argument("--queue-path", default=None)
    _add_repo_aliases(list_evo_p)
    _add_output_flags(list_evo_p)

    calibrate_p = sub.add_parser("calibrate-jev", aliases=["replay-jev"])
    calibrate_p.add_argument("--skill", default=None)
    _add_repo_aliases(calibrate_p)
    calibrate_p.add_argument("--db-path", "--falcon-db", dest="db_path", default=None)
    calibrate_p.add_argument("--source-name", default=None)
    calibrate_p.add_argument("--replay-json", default=None)
    calibrate_p.add_argument("--inject-eval", action="store_true")
    calibrate_p.add_argument("--limit", type=int, default=5)
    calibrate_p.add_argument("--min-samples", type=int, default=5)
    calibrate_p.add_argument("--grey-threshold", type=float, default=0.25)
    calibrate_p.add_argument("--dry-run", action="store_true")
    calibrate_p.add_argument("--strict", action="store_true")
    _add_output_flags(calibrate_p)

    uptake_p = sub.add_parser("uptake-eval")
    uptake_p.add_argument("--skill", "--skills", dest="skill", action="append", default=None)
    uptake_p.add_argument("--triggered-skills", default=None)
    uptake_p.add_argument("--target-dir", "--worktree", "--repo", "--root", "--dir", "--path", dest="target_dir", default=None)
    uptake_p.add_argument("--scenario", choices=["skills_unavailable", "skills_available_unmentioned", "skills_available_mentioned"], default="skills_available_unmentioned")
    uptake_p.add_argument("--uptake-map", dest="uptake_map_path", default=None)
    uptake_p.add_argument("--baseline-pct", type=float, default=None)
    uptake_p.add_argument("--skill-pct", type=float, default=None)
    uptake_p.add_argument("--build-success", action="store_true", default=None)
    uptake_p.add_argument("--strict", action="store_true")
    _add_output_flags(uptake_p)

    audit_parser = sub.add_parser("audit")
    group = audit_parser.add_mutually_exclusive_group(required=False)
    group.add_argument("--all", action="store_true")
    group.add_argument("--skill", action="append", default=None)
    audit_parser.add_argument("--skills", action="append", default=None)
    audit_parser.add_argument("target_arg", nargs="?")
    _add_repo_aliases(audit_parser)
    audit_parser.add_argument("--no-cache", action="store_true")
    audit_parser.add_argument("--strict", action="store_true")
    _add_output_flags(audit_parser)

    ver_parser = sub.add_parser("version")
    ver_parser.add_argument("--skill", action="append", default=None)
    ver_parser.add_argument("--skills", action="append", default=None)
    ver_parser.add_argument("--all", action="store_true")
    _add_repo_aliases(ver_parser)
    ver_parser.add_argument("--no-cache", action="store_true")
    _add_output_flags(ver_parser)

    vers_parser = sub.add_parser("versions")
    vers_parser.add_argument("--skill", action="append", default=None)
    vers_parser.add_argument("--skills", action="append", default=None)
    vers_parser.add_argument("--all", action="store_true", default=False)
    _add_repo_aliases(vers_parser)
    vers_parser.add_argument("--no-cache", action="store_true")
    _add_output_flags(vers_parser)

    hygiene = sub.add_parser("hygiene-facts", aliases=["facts", "inspect-json"])
    hygiene_group = hygiene.add_mutually_exclusive_group(required=False)
    hygiene_group.add_argument("--all", action="store_true")
    hygiene_group.add_argument("--skill", action="append", default=None)
    hygiene.add_argument("--skills", action="append", default=None)
    _add_repo_aliases(hygiene, include_path=False)
    hygiene.add_argument("--path", dest="path_alias", default=None)
    hygiene.add_argument("--json-file", "--inspect-json", "--file", dest="json_file", default=None)
    hygiene.add_argument("--key-path", "--query-key", dest="key_path", default=None)
    hygiene.add_argument("--include-worktrees", "--worktrees", dest="include_worktrees", action="store_true")
    hygiene.add_argument("target_arg", nargs="?")
    hygiene.add_argument("--check-diff", action=argparse.BooleanOptionalAction, default=True)
    hygiene.add_argument("--strict", action="store_true")
    hygiene.add_argument("--no-cache", action="store_true")
    _add_output_flags(hygiene)
    return root_parser


def _resolve_repo_or_skill_path(raw: str | Path) -> tuple[str | None, str | None, str | None]:
    """Classify an existing path into (repo_path, skill_name, drawer_path)."""
    candidate = Path(raw).expanduser().resolve()
    if candidate.is_file():
        if candidate.name == "SKILL.md":
            pkg = candidate.parent
            return _normalize_repo_path(pkg.parent), pkg.name, None
        if candidate.suffix == ".json":
            return None, None, str(candidate)
        return _normalize_repo_path(candidate.parent), None, None
    if candidate.is_dir():
        if (candidate / "SKILL.md").is_file():
            return _normalize_repo_path(candidate.parent), candidate.name, None
        return _normalize_repo_path(candidate), None, None
    return None, None, None


def _normalize_argv(argv: list[str] | None = None) -> list[str]:
    values = list(sys.argv[1:] if argv is None else argv)
    if not values:
        return ["audit", "--all"]
    if values[0] in {"-h", "--help"}:
        return values
    if values[0].startswith("-"):
        has_selector = any(
            tok in {"--skill", "--skills", "--all", "--repo", "--root", "--dir", "--target-dir", "--path"}
            or tok.startswith(("--skill=", "--skills=", "--repo=", "--root=", "--dir=", "--target-dir=", "--path="))
            for tok in values
        )
        return ["audit", *values] if has_selector else ["audit", "--all", *values]
    return values


def _normalize_args(args: argparse.Namespace) -> argparse.Namespace:
    cmd = getattr(args, "command", None)
    if cmd in {"hygiene-facts", "facts", "inspect-json"}:
        for attr in ("path_alias", "target_arg"):
            raw_val = getattr(args, attr, None)
            if not raw_val:
                continue
            if raw_val == "-":
                if not getattr(args, "json_file", None):
                    args.json_file = "-"
                continue
            cand = Path(raw_val).expanduser()
            if cand.is_dir() and not getattr(args, "repo", None):
                args.repo = _normalize_repo_path(cand)
            elif attr == "target_arg" and any(
                package.name == raw_val for package in _discover_packages(repo=getattr(args, "repo", None))
            ):
                current = getattr(args, "skill", None) or []
                if raw_val not in current:
                    args.skill = [*current, raw_val]
            elif not getattr(args, "json_file", None):
                args.json_file = raw_val
        if hasattr(args, "repo"):
            args.repo = _normalize_repo_path(getattr(args, "repo", None))
        return args

    raw_repo = getattr(args, "repo", None)
    if raw_repo:
        repo_resolved, skill_from_repo, drawer_from_repo = _resolve_repo_or_skill_path(raw_repo)
        if drawer_from_repo and hasattr(args, "drawer") and not getattr(args, "drawer", None):
            args.drawer = drawer_from_repo
            args.repo = None
        else:
            args.repo = repo_resolved or _normalize_repo_path(raw_repo)
            if skill_from_repo and hasattr(args, "skill") and not getattr(args, "skill", None) and not getattr(args, "skills", None):
                cur = getattr(args, "skill", None)
                args.skill = [skill_from_repo] if cur is None else [*cur, skill_from_repo]
    elif hasattr(args, "repo"):
        args.repo = _normalize_repo_path(None)

    target_arg = getattr(args, "target_arg", None)
    if target_arg:
        known = (ROOT / "skills" / target_arg / "SKILL.md").is_file()
        if known:
            cur = getattr(args, "skill", None)
            args.skill = [target_arg] if not cur else ([*cur, target_arg] if isinstance(cur, list) else [cur, target_arg])
        elif Path(target_arg).expanduser().exists():
            repo_resolved, skill_from_pos, drawer_from_pos = _resolve_repo_or_skill_path(target_arg)
            if drawer_from_pos and hasattr(args, "drawer") and not getattr(args, "drawer", None):
                args.drawer = drawer_from_pos
            else:
                if repo_resolved:
                    args.repo = repo_resolved
                if skill_from_pos and hasattr(args, "skill"):
                    cur = getattr(args, "skill", None)
                    args.skill = [skill_from_pos] if not cur else ([*cur, skill_from_pos] if isinstance(cur, list) else [cur, skill_from_pos])
        else:
            sys.stderr.write(f"skill-contract: unknown target: {target_arg}\n")
            sys.stderr.write("Pass a known skill name, repository/skill directory, or --help.\n")
            sys.stderr.write(f"Reference: {VALVE_REFERENCE_BASE}\n")
            raise SystemExit(2)
    return args


def main() -> int:
    args = _normalize_args(parser().parse_args(_normalize_argv()))
    return {
        "init": init_skill,
        "sink-rule": sink_rule,
        "add-case": add_case,
        "eval": run_eval,
        "eval-target": run_eval_target,
        "description-eval": description_eval,
        "sync-jev-stars": sync_jev_stars,
        "auto-harvest-jev": auto_harvest_jev,
        "enqueue-evolution": enqueue_evolution,
        "precheck-evolution": precheck_evolution,
        "claim-evolution": claim_evolution,
        "complete-evolution": complete_evolution,
        "list-evolution": list_evolution,
        "calibrate-jev": calibrate_jev,
        "replay-jev": calibrate_jev,
        "uptake-eval": uptake_eval,
        "audit": audit,
        "version": version_cmd,
        "versions": version_cmd,
        "hygiene-facts": hygiene_facts,
        "facts": hygiene_facts,
        "inspect-json": hygiene_facts,
    }[args.command](args)


__all__ = [name for name in globals() if not name.startswith("__")]
