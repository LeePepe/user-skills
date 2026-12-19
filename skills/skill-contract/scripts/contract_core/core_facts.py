from __future__ import annotations

from .core_common import *
from .core_eval import *
from .core_hygiene import *
from .core_swift_theme import *
from .core_wiring import check_canonical_skill_wiring, collect_wired_canonical_skills
from .core_sink_guard import drawer_route, guard_preservation, incremental_add, section_bounds, skill_line_cap, within_budget

def _diff_facts(repo_root: Path) -> list[str]:
    issues: list[str] = []
    for label, command in (("working", ["git", "diff", "--check"]), ("cached", ["git", "diff", "--cached", "--check"])):
        try:
            proc = subprocess.run(command, cwd=repo_root, capture_output=True, text=True, check=False, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            issues.append(f"{label}: {exc}")
            continue
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            if line.strip():
                issues.append(f"{label}: {line.strip()}")
    try:
        diff = subprocess.run(["git", "diff", "--no-ext-diff", "--unified=0"], cwd=repo_root, capture_output=True, text=True, check=False, timeout=5)
        for line in diff.stdout.splitlines():
            if re.match(r"^[+ -]?(?:<<<<<<<|=======|>>>>>>>)", line):
                issues.append(f"conflict-marker: {line.strip()}")
    except (OSError, subprocess.SubprocessError) as exc:
        issues.append(f"working: {exc}")
    return issues


def _json_key_query(value: Any, key_path: str | None) -> dict[str, Any] | None:
    if not key_path:
        return None
    current: Any = value
    for token in re.split(r"[./]", key_path.strip("/.")):
        if not token:
            continue
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            return {"path": key_path, "found": False}
    encoded = json.dumps(current, ensure_ascii=False, indent=2)
    if len(encoded.encode("utf-8")) > 4096:
        return {
            "path": key_path,
            "found": True,
            "value_type": type(current).__name__,
            "value_count": len(current) if isinstance(current, (dict, list)) else None,
            "preview": encoded[:4093] + "...",
        }
    return {"path": key_path, "found": True, "value": current}


def _json_inspection(value: Any, source: str, key_path: str | None = None) -> dict[str, Any]:
    top = value.keys() if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else []
    counts = {"dicts": 0, "lists": 0}
    def walk(item: Any) -> None:
        if isinstance(item, dict):
            counts["dicts"] += 1
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            counts["lists"] += 1
            for child in item:
                walk(child)
    walk(value)
    preview = json.dumps(value, ensure_ascii=False, indent=2)
    if len(preview) > 4096:
        preview = preview[:4093] + "..."
    result = {
        "source": source,
        "top_level_type": type(value).__name__,
        "top_level_keys": [str(key) for key in top],
        "counts": counts,
        "preview": preview,
    }
    query = _json_key_query(value, key_path)
    if query is not None:
        result["query"] = query
    return result


def _legacy_monolith_facts(repo_root: Path) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    for package in _discover_packages(repo=repo_root):
        for finding in _script_budget_findings(package):
            if finding["code"] == "script-monolith-growth":
                facts.append({key: finding[key] for key in ("script", "lines", "cap")})
        for _script, relative, lines in _script_records(package):
            if relative in LEGACY_SCRIPT_LINE_CAPS and not any(item["script"] == relative for item in facts):
                facts.append({"script": relative, "lines": lines, "cap": LEGACY_SCRIPT_LINE_CAPS[relative]})
    return sorted(facts, key=lambda item: item["script"])


def _worktree_facts(repo_root: Path) -> list[dict[str, str]]:
    try:
        proc = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in proc.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            current = {"path": line.removeprefix("worktree ")}
        elif line.startswith("HEAD ") and current:
            current["head"] = line.removeprefix("HEAD ")
        elif line.startswith("branch ") and current:
            current["branch"] = line.removeprefix("branch ")
        elif not line and current:
            records.append(current)
            current = {}
    return records


def _scoped_skill_names(args: argparse.Namespace, repo_root: Path) -> list[str]:
    names = _merge_skill_names(getattr(args, "skills", None), getattr(args, "skill", None))
    if not names and not getattr(args, "all", False):
        return [package.name for package in _discover_packages(repo=repo_root)]
    known = {package.name for package in _discover_packages(repo=repo_root)}
    unknown = [name for name in names if name not in known]
    if unknown:
        sys.stderr.write(f"skill-contract: unknown skill: {', '.join(unknown)}\n")
        sys.stderr.write(f"Reference: {VALVE_REFERENCE_BASE}\n")
        raise SystemExit(2)
    return names


def hygiene_facts(args: argparse.Namespace) -> int:
    repo_root = Path(getattr(args, "repo", None) or ROOT).expanduser().resolve()
    skill_names = _scoped_skill_names(args, repo_root)
    diff_issues = _diff_facts(repo_root) if getattr(args, "check_diff", True) else []
    json_summary: dict[str, Any] | None = None
    json_error: str | None = None
    json_file = getattr(args, "json_file", None)
    if json_file:
        try:
            raw = sys.stdin.read() if json_file == "-" else Path(json_file).expanduser().read_text(encoding="utf-8")
            json_summary = _json_inspection(
                json.loads(raw),
                "stdin" if json_file == "-" else str(Path(json_file).expanduser().resolve()),
                getattr(args, "key_path", None),
            )
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
            json_error = f"json-file: {exc}"
    problems = list(diff_issues)
    if json_error:
        problems.append(json_error)
    advisories = _repo_advisories(repo_root)
    legacy_monoliths = _legacy_monolith_facts(repo_root)
    if skill_names:
        advisories = [item for item in advisories if item.get("skill") in skill_names]
        legacy_monoliths = [
            item for item in legacy_monoliths
            if any(item["script"].startswith(f"skills/{skill}/") for skill in skill_names)
        ]
    payload = {
        "ok": not problems,
        "schema": "skill-hygiene-facts/v1",
        "gate_tier": "soft_advisory_exit_0",
        "diff_clean": not diff_issues,
        "diff_issues": diff_issues,
        "json_summary": json_summary,
        "legacy_monoliths": legacy_monoliths,
        "advisories": advisories,
        "advisory_counts": {
            code: sum(1 for item in advisories if item.get("code") == code)
            for code in sorted({str(item.get("code")) for item in advisories if item.get("code")})
        },
        "herdr_origin_contract": {
            "schema": "herdr-origin:v1",
            "kinds": ["agent_dispatch", "human_routed"],
            "session_env_vars": ["HERDR_SPAWN_ORIGIN", "HERDR_AGENT_ROLE", "HERDR_PARENT_PANE"],
        },
        "reference": VALVE_REFERENCE_BASE,
    }
    if getattr(args, "include_worktrees", False):
        worktrees = _worktree_facts(repo_root)
        payload["worktrees_count"] = len(worktrees)
        payload["worktrees"] = worktrees
    _emit_json(payload, args)
    if problems and getattr(args, "strict", False):
        sys.stderr.write("skill-contract: hygiene facts found an issue; inspect the reported facts.\n")
        sys.stderr.write(f"Reference: {VALVE_REFERENCE_BASE}\n")
        return 1
    return 0


def _write_guarded_drawer(path: Path, content: str, target: Path, allow: bool) -> float:
    if not path.resolve().is_relative_to(target.resolve()):
        raise SystemExit("sink-rule target must remain inside the target skill")
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        score = guard_preservation(before, content, allow_replace_verified=allow)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return score


def sink_rule(args: argparse.Namespace) -> int:
    repo = getattr(args, "repo", None)
    target = _resolve_skill_dir(args.skill, repo=repo) if repo is not None else (ROOT / "skills" / args.skill)
    if not (target / "SKILL.md").is_file():
        raise SystemExit(f"skill not found: {args.skill}")
    allow = getattr(args, "allow_replace_verified", False)
    routed = False
    score = 1.0
    try:
        for field in ("value", "fact", "rule", "insight", "enforcement", "title", "regex", "remediation",
                      "bad_snippet", "good_snippet", "id", "target_file", "platforms", "dimensions", "containers"):
            assert_zero_pii(str(getattr(args, field, "") or ""))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.kind == "mental-model":
        path = _target_path(target, args.target_file, "SKILL.md").resolve()
        if not path.is_relative_to(target.resolve()):
            raise SystemExit("sink-rule target must remain inside the target skill")
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        value = args.value
        enforcement = getattr(args, "enforcement", "")
        if enforcement:
            value += f" — {enforcement}"
        replacement = args.replace_row
        linked = None
        try:
            if replacement is None:
                after = incremental_add(text, value, args.section)
            else:
                start, end = section_bounds(text, args.section)
                if not replacement or text[start:end].count(replacement) != 1:
                    raise ValueError("replace-row must match exactly once inside the requested section")
                after = text[:start] + text[start:end].replace(replacement, value, 1) + text[end:]
            score = guard_preservation(text, after, allow_replace_verified=allow)
            if path == (target / "SKILL.md").resolve() and not within_budget(after, skill_line_cap(args.skill)):
                if replacement is not None:
                    raise ValueError("replacement exceeds SKILL.md valve budget; use an L1 drawer")
                path, after, linked = drawer_route(target, text, value)
                routed = True
                before_drawer = path.read_text(encoding="utf-8") if path.exists() else ""
                score = guard_preservation(before_drawer, after, allow_replace_verified=allow)
                guard_preservation(text, linked, allow_replace_verified=allow)
            elif path.suffix == ".md" and path.name != "SKILL.md" and not within_budget(after, 160):
                raise ValueError("drawer addition exceeds L1 valve budget")
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(after, encoding="utf-8")
        if linked is not None and linked != text:
            (target / "SKILL.md").write_text(linked, encoding="utf-8")
    elif args.kind == "case-card":
        path = _defect_drawer_path(target, args.target_file)
        if any(PRIVATE.search(value or "") for value in (args.regex, args.title, args.remediation, args.bad_snippet, args.good_snippet)):
            raise SystemExit("project-private identifiers are forbidden in case cards")
        doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"active_cases": []}
        entries = doc.setdefault("active_cases", doc.setdefault("cases", []))
        numbers = [int(m.group(1)) for item in entries if (m := re.fullmatch(r"DC-(\d+)", str(item.get("id", ""))))]
        ident = args.id if args.id and args.id != "auto" else f"DC-{(max(numbers) if numbers else 0) + 1:03d}"
        entry: dict[str, Any] = {
            "id": ident,
            "platforms": _csv(args.platforms),
            "dimensions": _csv(args.dimensions),
            "containers": _csv(args.containers),
            "title": args.title,
            "severity": args.severity,
            "regex": args.regex,
            "remediation": args.remediation,
        }
        if args.bad_snippet is not None:
            entry["bad_snippet"] = args.bad_snippet
        if args.good_snippet is not None:
            entry["good_snippet"] = args.good_snippet
        if args.regex and (args.bad_snippet is not None or args.good_snippet is not None):
            reasons = evaluate_case(entry, target, ROOT)
            if reasons:
                raise SystemExit("; ".join(reasons))
        entries.append(entry)
        score = _write_guarded_drawer(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", target, allow)
    else:
        path = _target_path(target, args.target_file, "references/regex-gates.json")
        if any(PRIVATE.search(value or "") for value in (args.regex, args.title, args.remediation)):
            raise SystemExit("project-private identifiers are forbidden in regex gates")
        doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"rules": []}
        rule = {"id": args.id or f"RG-{len(doc['rules']) + 1:03d}", "title": args.title, "regex": args.regex, "remediation": args.remediation, "target_file": args.target_file or "shared-ci/scripts/context/design_contract.py"}
        doc.setdefault("rules", []).append(rule)
        score = _write_guarded_drawer(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", target, allow)
    _emit_json({"ok": True, "skill": args.skill, "kind": args.kind, "target_file": str(path),
                "preserves_existing_value": score, "routed_to_drawer": routed}, args)
    return 0


def _has_valid_trigger_evals(doc: Any) -> bool:
    if not isinstance(doc, Mapping):
        return False
    triggers = doc.get("trigger_evals")
    if not isinstance(triggers, list) or len(triggers) < 2:
        return False
    has_pos = any(
        isinstance(item, Mapping)
        and isinstance(item.get("query"), str)
        and bool(item["query"].strip())
        and item.get("should_trigger") is True
        for item in triggers
    )
    has_neg = any(
        isinstance(item, Mapping)
        and isinstance(item.get("query"), str)
        and bool(item["query"].strip())
        and item.get("should_trigger") is False
        for item in triggers
    )
    return has_pos and has_neg


def _is_disable_model_invocation(md: Path) -> bool:
    raw = _frontmatter_fields(md).get("disable-model-invocation")
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() == "true"


def _wave29_canonical_migration_complete(skills_dir: Path) -> bool:
    if (skills_dir / "grilling").is_dir() or (skills_dir / "layered-data-warehouse").is_dir():
        return False
    cr_eval = skills_dir / "code-review" / "references" / "eval-cases.json"
    if not cr_eval.is_file():
        return False
    try:
        return bool(json.loads(cr_eval.read_text(encoding="utf-8")).get("trigger_evals"))
    except (OSError, json.JSONDecodeError):
        return False


def _audit_drawer(
    skill: str,
    path: Path,
    findings: list[dict[str, Any]],
    pkg_dir: Path | None = None,
    *,
    require_trigger_evals: bool = False,
    exempt_trigger_evals: bool = False,
) -> None:
    try:
        rel = str(path.relative_to(ROOT / "skills"))
    except ValueError:
        base = pkg_dir.parent if pkg_dir is not None else path.parents[1]
        try:
            rel = str(path.relative_to(base))
        except ValueError:
            rel = path.name
    for suffix, (key, required) in DRAWERS.items():
        if not rel.endswith(suffix):
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            findings.append({"skill": skill, "code": "invalid-drawer", "file": rel})
            return
        if (
            suffix == "eval-cases.json"
            and not exempt_trigger_evals
            and (require_trigger_evals or (isinstance(doc, Mapping) and "trigger_evals" in doc))
            and not _has_valid_trigger_evals(doc)
        ):
            findings.append({"skill": skill, "code": "missing-trigger-evals", "file": rel})
        entries = doc.get(key, [])
        if not isinstance(entries, list):
            findings.append({"skill": skill, "code": "drawer-not-list", "file": rel})
            return
        if len(entries) > 15:
            findings.append({"skill": skill, "code": "top-3-disclosure-cap", "file": rel, "value": len(entries), "cap": 15})
        for entry in entries:
            if not isinstance(entry, dict):
                findings.append({"skill": skill, "code": "invalid-case", "file": rel})
                continue
            if required is None:
                has_any = any(isinstance(entry.get(k), list) and len(entry.get(k)) > 0 for k in COORDINATE_KEYS)
                if not has_any:
                    findings.append({"skill": skill, "code": "missing-coordinate", "file": rel, "id": entry.get("id"), "fields": list(COORDINATE_KEYS)})
            else:
                missing = [field for field in required if field not in entry]
                if missing:
                    findings.append({"skill": skill, "code": "missing-coordinate", "file": rel, "id": entry.get("id"), "fields": missing})
            if any(k in entry for k in ("verify_lines", "verify_count", "assertions")):
                scored = score_case_assertions(entry, completed=bool(entry.get("completed", True)))
                for viol in scored["discipline_violations"]:
                    code_name = "soft-assertion-missing-evidence" if "soft-assertion-missing-evidence" in viol else "assertion-count-mismatch"
                    findings.append({"skill": skill, "code": code_name, "file": rel, "id": entry.get("id"), "detail": viol})


def _frontmatter_description(md: Path) -> str:
    value = _frontmatter_fields(md).get("description", "")
    return value if isinstance(value, str) else ""


def _frontmatter_errors(md: Path) -> list[str]:
    """Validate strict YAML 1.2 frontmatter scalar syntax without external dependencies."""
    try:
        lines = md.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        return [f"unreadable SKILL.md: {exc}"]
    if not lines or lines[0].strip() != "---":
        return ["missing opening '---' YAML frontmatter delimiter"]
    closing = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if closing is None:
        return ["missing closing '---' YAML frontmatter delimiter"]
    errors: list[str] = []
    index = 1
    while index < closing:
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            index += 1
            continue
        match = re.match(r"^[ \t]*([A-Za-z0-9_-]+):(?:[ \t]*(.*))?$", line)
        if not match:
            if line[0].isspace() and stripped.startswith("-"):
                index += 1
                continue
            errors.append(f"line {index + 1}: invalid YAML frontmatter entry")
            index += 1
            continue
        key, raw = match.group(1), (match.group(2) or "").strip()
        if re.fullmatch(r"[|>][+-]?\d*", raw):
            index += 1
            while index < closing and (not lines[index].strip() or lines[index][0].isspace()):
                index += 1
            continue
        if raw.startswith('"'):
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, str):
                    errors.append(f"line {index + 1} ({key}): malformed double-quoted YAML scalar")
            except json.JSONDecodeError:
                errors.append(f"line {index + 1} ({key}): invalid double-quoted YAML scalar")
        elif raw.startswith("'"):
            if len(raw) < 2 or not raw.endswith("'") or "'" in raw[1:-1].replace("''", ""):
                errors.append(f"line {index + 1} ({key}): invalid single-quoted YAML scalar")
        elif raw and not raw.startswith(("[", "{")):
            if ": " in raw or ":\t" in raw or raw.endswith(":"):
                errors.append(f"line {index + 1} ({key}): unquoted ':' in YAML scalar; wrap value in double quotes")
            elif " #" in raw or "\t#" in raw:
                errors.append(f"line {index + 1} ({key}): unquoted ' #' starts a YAML comment; wrap value in double quotes")
            elif raw[0] in "*&!%@`?,:":
                errors.append(f"line {index + 1} ({key}): unquoted leading YAML indicator '{raw[0]}'; wrap value in double quotes")
        index += 1
    return errors


def _thin_wrapper(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return len(text.splitlines()) <= 25 and ("_CANONICAL_PATH" in text or "CANONICAL" in text)


LEGACY_SCRIPT_LINE_CAPS: dict[str, int] = {
    "skills/team-lead/scripts/herdr-dispatch.sh": 1269,
    "skills/m2-dispatcher/scripts/skill-slash-expander.ts": 928,
    "skills/asset-screener/scripts/asset_evaluator.py": 1970,
    "skills/code-review/scripts/discover_review_context.py": 1460,
    "skills/codebase-design/scripts/spec_code_drift_patrol.py": 1470,
    "skills/design-studio/scripts/design_catalog.py": 2450,
    "skills/design-studio/scripts/test_design_catalog.py": 1940,
    "skills/linear-board/scripts/backlog_groomer.py": 1650,
    "skills/linear-board/scripts/daily-brief.py": 1550,
    "skills/linear-board/scripts/linear-bot-bridge.py": 1250,
    "skills/my-designer/scripts/design_evidence.py": 1450,
    "skills/repo-kit/scripts/repo_gate_auditor.py": 1320,
    "skills/retro-loop/scripts/retro_story_engine.py": 1350,
    "skills/team-lead/scripts/autopilot_watchdog.py": 1920,
    "skills/team-lead/scripts/feedback_guard.py": 1520,
    "skills/team-lead/scripts/goal-queue.py": 2200,
    "skills/team-lead/scripts/goal-supervisor.py": 1730,
    "skills/team-lead/scripts/icloud_skills_sync.py": 1710,
    "skills/team-lead/scripts/local_hygiene_patrol.py": 1970,
    "skills/team-lead/scripts/multica_loop_runner.py": 2560,
    "skills/team-lead/scripts/multica_vpn_bridge.py": 1300,
}

def _script_records(path: Path) -> list[tuple[Path, str, int]]:
    scripts = path / "scripts"
    if not scripts.is_dir():
        return []
    root_kind = "skills" if path.parent.name == "skills" else ".agents/skills"
    records: list[tuple[Path, str, int]] = []
    for script in scripts.rglob("*"):
        if script.is_symlink() or not script.is_file() or "__pycache__" in script.parts or script.suffix not in SCRIPT_SUFFIXES:
            continue
        # W4 compatibility inventory excludes the retired autopilot monolith; its shim is audited above.
        if script.name.endswith("_skills_autopilot.py"):
            continue
        try:
            lines = len(script.read_text(encoding="utf-8", errors="replace").splitlines())
            relative = f"{root_kind}/{path.name}/scripts/{script.relative_to(scripts).as_posix()}"
        except (OSError, ValueError):
            continue
        records.append((script, relative, lines))
    return records


def _script_budget_findings(path: Path) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for _script, relative, lines in _script_records(path):
        cap = LEGACY_SCRIPT_LINE_CAPS.get(relative)
        if cap is not None:
            if lines > cap:
                findings.append({"skill": path.name, "code": "script-monolith-growth", "script": relative, "lines": lines, "cap": cap})
        elif lines > 1000:
            findings.append({"skill": path.name, "code": "script-lines", "script": relative, "lines": lines, "cap": 1000})
    return findings


def _advisory(skill: str, code: str, file: str, **values: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"skill": skill, "code": code, "file": file, "tier": "soft_advisory_exit_0"}
    item.update(values)
    return _enrich_finding(item)


def _package_advisories(path: Path) -> list[dict[str, Any]]:
    skill = path.name
    advisories: list[dict[str, Any]] = []
    md = path / "SKILL.md"
    md_rel = f"{skill}/SKILL.md"
    if md.is_file():
        size = md.stat().st_size
        if 12 * 1024 < size <= 16 * 1024 and md_rel not in BUDGET_EXEMPTIONS:
            advisories.append(_advisory(skill, "l0-bytes-soft", md_rel, bytes=size, threshold=12 * 1024, cap=16 * 1024))
        try:
            md_text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            md_text = ""
        if md_text:
            advisories.extend(detect_malformed_code_fences(md_text, md_rel, skill=skill))
    refs = path / "references"
    if refs.is_dir():
        for ref in sorted(refs.iterdir()):
            if not ref.is_file() or ref.is_symlink():
                continue
            size = ref.stat().st_size
            ref_rel = f"{skill}/references/{ref.name}"
            if ref.suffix == ".md":
                if 12 * 1024 < size <= 16 * 1024 and ref_rel not in BUDGET_EXEMPTIONS:
                    advisories.append(_advisory(skill, "l1-bytes-soft", ref_rel, bytes=size, threshold=12 * 1024, cap=16 * 1024))
                try:
                    ref_md_text = ref.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    ref_md_text = ""
                if ref_md_text:
                    advisories.extend(detect_malformed_code_fences(ref_md_text, ref_rel, skill=skill))
                    advisories.extend(scan_boilerplate_table_decay(ref_md_text, ref_rel, skill=skill))
            elif ref.suffix in {".json", ".yaml", ".yml"} and size > 16 * 1024:
                advisories.append(_advisory(skill, "data-drawer-bytes-soft", ref_rel, bytes=size, threshold=16 * 1024, hint="Script-Only Data Drawer: query via L2 CLI, never full-file view."))
    for _script, relative, lines in _script_records(path):
        cap = LEGACY_SCRIPT_LINE_CAPS.get(relative)
        if cap is not None:
            if lines <= 800:
                advisories.append(_advisory(skill, "stale-legacy-cap", relative, lines=lines, threshold=800, cap=cap))
        elif 800 < lines <= 1000:
            advisories.append(_advisory(skill, "script-lines-soft", relative, lines=lines, threshold=800, cap=1000))
    advisories.extend(scan_ast_namespace_pollution(path))
    advisories.extend(scan_eval_drawer_advisories(path, include_prose_only=True))
    return advisories


def audit_package_advisories(path: Path, design: bool = False, repo_bound: bool = False, sibling_corpus: str = "") -> list[dict[str, Any]]:
    return _package_advisories(path)


def _repo_advisories(repo_root: Path) -> list[dict[str, Any]]:
    advisories: list[dict[str, Any]] = []
    for package in _discover_packages(repo=repo_root):
        advisories.extend(_package_advisories(package))
    return advisories


def audit_package(path: Path, design: bool = False, repo_bound: bool = False, sibling_corpus: str = "") -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = _script_budget_findings(path)
    skill = path.name
    md = path / "SKILL.md"
    if not md.exists():
        return [_enrich_finding({"skill": skill, "code": "missing-skill"})]
    text = md.read_text(encoding="utf-8")
    for err in _frontmatter_errors(md):
        findings.append({"skill": skill, "code": "invalid-frontmatter", "file": str(md), "detail": err})
    is_canonical_root_skill = path.parent.resolve() == (ROOT / "skills").resolve()
    migration_complete = _wave29_canonical_migration_complete(path.parent) if is_canonical_root_skill else True
    if not is_canonical_root_skill or migration_complete or skill not in {"ios-concurrency-swiftui"}:
        findings.extend(detect_duplicate_frontmatter(md, skill=skill))
        findings.extend(detect_two_hop_skill_stub(path, md_path=md))
    desc = _frontmatter_description(md)
    if not desc or len(desc) > 320:
        findings.append({"skill": skill, "code": "description-length", "value": len(desc), "cap": 320})
    manifest = path / ".claude-plugin" / "plugin.json"
    require_manifest = not repo_bound and (
        is_canonical_root_skill
        or (
            path.parent.is_dir()
            and any(
                sib != path and sib.is_dir() and (sib / ".claude-plugin" / "plugin.json").is_file()
                for sib in path.parent.iterdir()
            )
        )
    )
    exempt_trigger_evals = _is_disable_model_invocation(md)
    require_trigger_evals = (
        (migration_complete if is_canonical_root_skill else (not repo_bound and manifest.is_file()))
        and not exempt_trigger_evals
    )
    if manifest.is_file():
        try:
            manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
            manifest_desc = manifest_data.get("description") if isinstance(manifest_data, dict) else None
            if not isinstance(manifest_desc, str) or not manifest_desc or len(manifest_desc) > 320:
                findings.append({"skill": skill, "code": "description-length", "value": len(manifest_desc) if isinstance(manifest_desc, str) else 0, "cap": 320, "file": str(manifest)})
            manifest_ver = manifest_data.get("version") if isinstance(manifest_data, dict) else None
            if not isinstance(manifest_ver, str) or not SEMVER_RE.fullmatch(manifest_ver.strip()):
                findings.append({"skill": skill, "code": "missing-version", "file": str(manifest)})
        except (OSError, UnicodeError, json.JSONDecodeError):
            findings.append({"skill": skill, "code": "invalid-manifest", "file": str(manifest)})
    elif require_manifest:
        findings.append({"skill": skill, "code": "missing-version", "file": str(manifest)})
    refs = path / "references"
    ref_docs = [p for p in refs.glob("*.md") if p.is_file() and not p.is_symlink()] if refs.is_dir() else []
    def safe_text(file: Path) -> str:
        try:
            return file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""
    all_md = text + "\n" + "\n".join(safe_text(p) for p in ref_docs)
    if not repo_bound and PRIVATE.search(all_md):
        findings.append({"skill": skill, "code": "private-identifier"})
    raw_regex_lines = [line for line in all_md.splitlines() if "forbidden_regex" in line or "regex-gate" in line]
    if len(raw_regex_lines) > 1:
        findings.append({"skill": skill, "code": "raw-regex-gates-in-markdown"})
    md_rel = f"{skill}/SKILL.md"
    if md_rel not in BUDGET_EXEMPTIONS and len(text.splitlines()) > (80 if (design or skill in {"my-designer", "design-studio"}) else 180):
        findings.append({"skill": skill, "code": "l0-lines"})
    if md_rel not in BUDGET_EXEMPTIONS and md.stat().st_size > 16 * 1024:
        findings.append({"skill": skill, "code": "l0-bytes"})
    for base in (refs, path / "scripts"):
        if base.is_dir():
            for link in base.rglob("*"):
                if link.is_symlink():
                    try:
                        target = os.readlink(link)
                        if target.startswith("/") or not link.exists():
                            findings.append({"skill": skill, "code": "broken-symlink", "file": str(link)})
                    except OSError:
                        findings.append({"skill": skill, "code": "broken-symlink", "file": str(link)})
    corpus = all_md + "\n" + sibling_corpus
    if (path / "scripts").is_dir():
        corpus += "\n" + "\n".join(safe_text(p) for p in (path / "scripts").glob("*.py") if p.is_file())
    for ref in (refs.glob("*") if refs.is_dir() else []):
        if ref.is_symlink() and not ref.exists():
            continue
        if ref.is_dir() or not ref.is_file() or ref.suffix not in REFERENCE_SUFFIXES:
            continue
        ref_rel = f"{skill}/references/{ref.name}"
        ref_text = safe_text(ref)
        if ref.suffix == ".md" and ref_rel not in BUDGET_EXEMPTIONS and len(ref_text.splitlines()) > 160:
            findings.append({"skill": skill, "code": "l1-lines", "file": str(ref)})
        if ref.suffix == ".md" and ref_rel not in BUDGET_EXEMPTIONS and ref.stat().st_size > 16 * 1024:
            findings.append({"skill": skill, "code": "l1-bytes", "file": str(ref)})
        if ref.suffix == ".md" and (repo_bound or skill in {"skill-contract", "my-designer", "design-studio", "repo-kit", "nas-smart-home", "knowledge-digest", "codebase-design"}):
            for block in re.findall(r"```[^\n]*\n(.*?)```", ref_text, re.DOTALL):
                if len(block.splitlines()) > 25:
                    findings.append({"skill": skill, "code": "fenced-code-lines", "file": str(ref)})
                    break
        if ref.suffix == ".json":
            _audit_drawer(
                skill,
                ref,
                findings,
                pkg_dir=path,
                require_trigger_evals=require_trigger_evals,
                exempt_trigger_evals=exempt_trigger_evals,
            )
        local_link = re.search(rf"(?<![A-Za-z0-9_-])(?:references/)?{re.escape(ref.name)}(?![A-Za-z0-9_.-])", all_md)
        canonical_link = re.search(rf"(?:\.\./)?{re.escape(skill)}/references/{re.escape(ref.name)}", sibling_corpus)
        if not local_link and not canonical_link:
            findings.append({"skill": skill, "code": "orphan-reference", "file": str(ref)})
    eval_drawer = refs / "eval-cases.json"
    if require_trigger_evals and not eval_drawer.is_file():
        findings.append({"skill": skill, "code": "missing-trigger-evals", "file": f"{skill}/references/eval-cases.json"})
    data_defect = path / "scripts" / "data" / "defect-cases" / "index.json"
    if data_defect.is_file():
        _audit_drawer(skill, data_defect, findings, pkg_dir=path)
    findings.extend(scan_package_zero_pii(path))
    return [_enrich_finding(item) for item in findings]


_DEFAULT_DISCOVER_PACKAGES = _discover_packages


def audit(args: argparse.Namespace, discover_packages=None) -> int:
    repo_arg = _normalize_repo_path(getattr(args, "repo", None))
    skill_names = _merge_skill_names(getattr(args, "skills", None), getattr(args, "skill", None))
    if not skill_names and not getattr(args, "all", False) and not repo_arg:
        args.all = True
    args_key = {"skills": skill_names, "all": bool(getattr(args, "all", False)), "repo": str(repo_arg or "")}
    custom_discover = discover_packages is not None or _discover_packages is not _DEFAULT_DISCOVER_PACKAGES
    cached = None if custom_discover else _cache_read("audit", repo_arg, args_key, no_cache=bool(getattr(args, "no_cache", False)))
    if isinstance(cached, dict):
        _emit_json(cached, args)
        return 1 if not cached.get("ok") and getattr(args, "strict", False) else 0
    discover = discover_packages or _discover_packages
    if skill_names:
        selected = []
        for skill_name in skill_names:
            selected.extend(discover(skill=skill_name, repo=repo_arg))
    else:
        selected = discover(skill=None, repo=repo_arg)
    all_packages = discover(repo=repo_arg)
    selected_set = {p.resolve() for p in selected}
    findings: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []
    groups: dict[Path, list[Path]] = {}
    for package in all_packages:
        groups.setdefault(package.parent.resolve(), []).append(package)
    for group in groups.values():
        group_corpus = "\n".join(
            (p / "SKILL.md").read_text(encoding="utf-8", errors="replace")
            + "\n" + "\n".join(q.read_text(encoding="utf-8", errors="replace") for q in (p / "references").glob("*.md") if q.is_file() and not q.is_symlink())
            for p in group
        )
        for package in group:
            if package.resolve() in selected_set:
                findings.extend(audit_package(package, repo_bound=bool(repo_arg), sibling_corpus=group_corpus))
                advisories.extend(audit_package_advisories(package, sibling_corpus=group_corpus))
        names: dict[str, list[str]] = {}
        for package in group:
            names.setdefault(package.name, []).append(str(package))
        findings.extend({"code": "duplicate-skill", "name": name, "paths": paths} for name, paths in names.items() if len(paths) > 1)
        scripts: dict[str, list[Path]] = {}
        for package in group:
            for script in (package / "scripts").glob("*.py") if (package / "scripts").is_dir() else []:
                if not script.is_symlink() and script.name != "__init__.py":
                    scripts.setdefault(script.name, []).append(script)
        for name, paths in scripts.items():
            real = [path for path in paths if not _thin_wrapper(path)]
            if len(real) >= 2:
                findings.append({"code": "duplicate-script-fork", "script": name, "paths": [str(path) for path in real]})
    if repo_arg and not skill_names:
        findings.extend(check_repo_appearance_hygiene(repo_arg))
    if not skill_names:
        wiring_root = Path(repo_arg).expanduser().resolve() if repo_arg else ROOT
        canonical_root = (wiring_root / "skills").resolve()
        canonical_pkgs = [p for p in selected if p.parent.resolve() == canonical_root]
        if canonical_pkgs:
            findings.extend(
                check_canonical_skill_wiring(
                    wiring_root,
                    canonical_pkgs,
                    require_registry=(repo_arg is None or bool(getattr(args, "all", False))),
                )
            )
    findings = [_enrich_finding(item) for item in findings]
    result: dict[str, Any] = {"ok": not findings, "skills": len(selected), "findings": findings, "advisories": advisories}
    if findings:
        result["guidance_drawer"] = VALVE_REFERENCE_BASE
        pii_stderr = format_zero_pii_stderr(findings, valve_reference=VALVE_REFERENCE_BASE)
        if pii_stderr:
            sys.stderr.write(pii_stderr)
        else:
            refs = sorted({str(item["reference"]) for item in findings if item.get("reference")})
            sys.stderr.write(
                f"[skill-contract] {len(findings)} valve finding(s) detected. "
                f"Read {', '.join(refs[:3])} for remediation rules.\n"
            )
    if not custom_discover:
        _cache_write("audit", repo_arg, args_key, result)
    _emit_json(result, args)
    return 1 if findings and args.strict else 0



__all__ = [name for name in globals() if not name.startswith("__")]
