"""Single-repository discovery orchestration for the code-review CLI."""

from __future__ import annotations

import json
from pathlib import Path
from types import ModuleType


def discover_one_repository(
    args,
    repo_input: str,
    smells_path: Path,
    path_filters: list[str],
    *,
    use_cache: bool,
    services: ModuleType,
) -> tuple[dict[str, object], Path | None]:
    repo = Path(services.git(Path(repo_input).expanduser().resolve(), "rev-parse", "--show-toplevel")).resolve()
    requested_base = args.base
    head_ref = args.head or "HEAD"
    committed_only = bool(args.committed_only)
    three_dot = True

    if args.pr is not None and not args.diff_range:
        requested_base, head_ref = services.resolve_pull_request_surface(
            repo,
            args.pr,
            requested_base=requested_base,
            requested_head=head_ref,
        )
        committed_only = True

    if args.diff_range:
        range_base, range_head, three_dot = services.parse_diff_range(args.diff_range)
        requested_base = range_base
        if range_head is not None:
            head_ref = range_head
            committed_only = True

    base_ref, merge_base = services.resolve_base(repo, requested_base, head_ref=head_ref, three_dot=three_dot)
    cache_args = {
        "base_ref": base_ref,
        "base_arg": args.base,
        "head_ref": head_ref,
        "diff_range": args.diff_range,
        "pr": args.pr,
        "spec": args.spec,
        "committed_only": committed_only,
        "three_dot": three_dot,
        "empty_ok": args.empty_ok,
        "strict_non_empty": args.strict_non_empty,
        "smells_file": str(smells_path),
        "summary": args.summary,
        "full": args.full,
        "max_bytes": args.max_bytes,
        "path_filters": path_filters,
    }
    cache_path: Path | None = None
    if use_cache and not args.no_cache:
        head_sha = services.git(repo, "rev-parse", "--verify", f"{head_ref}^{{commit}}")
        base_sha = services.git(repo, "rev-parse", "--verify", f"{base_ref}^{{commit}}")
        cache_path = services._discovery_cache_path(
            repo,
            json.dumps(cache_args, sort_keys=True, separators=(",", ":")),
            head_sha,
            base_sha,
            services._status_porcelain_sha256(repo),
            services._smells_mtime_ns(smells_path),
        )
        cached = services._read_discovery_cache(cache_path)
        if cached is not None:
            return {"__cached_rendered": cached}, cache_path

    changes = services.changed_files(
        repo,
        merge_base,
        committed_only,
        head_ref=head_ref,
        three_dot=three_dot,
        paths=path_filters,
    )
    fallback_base: str | None = None
    if not changes and not args.strict_non_empty and not args.base and not args.diff_range and args.pr is None:
        head_sha = services.git(repo, "rev-parse", "--verify", f"{head_ref}^{{commit}}", check=False)
        base_sha = services.git(repo, "rev-parse", "--verify", f"{base_ref}^{{commit}}", check=False)
        parent_sha = services.git(repo, "rev-parse", "--verify", f"{head_ref}~1^{{commit}}", check=False)
        if head_sha and base_sha and head_sha == base_sha and parent_sha:
            fallback_ref = "HEAD~1" if head_ref == "HEAD" else f"{head_ref}~1"
            fallback_changes = services.changed_files(
                repo,
                parent_sha,
                committed_only,
                head_ref=head_ref,
                three_dot=False,
                paths=path_filters,
            )
            if fallback_changes:
                changes = fallback_changes
                merge_base = parent_sha
                three_dot = False
                fallback_base = f"{fallback_ref} (HEAD == base_ref)"
    if not changes and not args.empty_ok:
        raise services.EmptyReviewSurfaceError("review surface is empty")

    branch = services.git(repo, "branch", "--show-current") or head_ref
    spec_kit = services.discover_specs(repo, branch, changes, args.spec)
    context, layers, unmapped = services.discover_context(repo, changes)
    commits = services.git(repo, "log", "--oneline", f"{merge_base}..{head_ref}").splitlines()
    gaps = []
    if not context["routing_indexes"]:
        gaps.append("no AGENTS.md/CLAUDE.md routing index")
    if not context["constitutions"]:
        gaps.append("no constitution source")
    if not spec_kit["active_feature_dir"]:
        gaps.append("no unambiguous active Spec Kit feature")
    if not layers:
        gaps.append("no layer tech-context frontmatter")
    if unmapped:
        gaps.append(f"{len(unmapped)} changed path(s) are unmapped")
    sep = "..." if three_dot else ".."
    diff_command = f"git diff {merge_base}{sep}{head_ref} --" if committed_only else f"git diff {merge_base} --"
    if path_filters:
        diff_command += " " + " ".join(path_filters)
    result: dict[str, object] = {
        "repository": str(repo),
        "branch": branch,
        "base_ref": base_ref,
        "fixed_point": merge_base,
        "mode": "committed-only" if committed_only else "worktree",
        "empty_surface": not bool(changes),
        "commits": commits,
        "diff_command": diff_command,
        "changed_files": changes,
        "context": context,
        "spec_kit": spec_kit,
        "layers": layers,
        "unmapped_files": unmapped,
        "coverage_gaps": gaps,
        "matched_review_smells": services.match_review_smells(changes, layers, smells_file=smells_path),
    }
    result.update(services.diff_metrics(repo, merge_base, committed_only, head_ref, three_dot, path_filters))
    if args.offset_lines or args.limit_lines:
        result["scoped_diff_pagination"] = {
            "offset_lines": max(0, args.offset_lines),
            "limit_lines": max(0, args.limit_lines),
            "hint": "Use --diff-file <path> with these bounds for progressive patch inspection.",
        }
    if fallback_base is not None:
        result["fallback_base"] = fallback_base
    return result, cache_path
