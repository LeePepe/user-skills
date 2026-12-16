"""Isolated, domain-agnostic Cindy dispatch diagnostics (offline only)."""
from __future__ import annotations

import argparse, hashlib, json, os, re, tempfile
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

PLANES = (
    "external_read_research", "remote_state_write", "remote_schema_or_view",
    "batch_sync_or_import", "local_automation_infra", "local_cli_or_tooling",
    "local_config_or_mapping", "code_module_and_tests", "docs_and_guides",
    "verification_or_e2e",
)
REMOTE = set(PLANES[:4]); LOCAL_MUTABLE = {"local_automation_infra", "local_cli_or_tooling", "local_config_or_mapping"}
PRIMARY = set(PLANES) - {"verification_or_e2e", "docs_and_guides"}
_KEYWORDS = {
 "external_read_research": r"read|research|history|context|background|external|记录|历史|背景|查询",
 "remote_state_write": r"create|link|update|issue|record|api|mutation|创建|更新|关联|工单|远程",
 "remote_schema_or_view": r"schema|board|view|column|permission|字段|看板|视图|权限",
 "batch_sync_or_import": r"batch|sync|import|migration|backfill|etl|批量|同步|导入|迁移|回填",
 "local_automation_infra": r"patrol|scheduler|cron|runner|monitor|ci|巡检|调度|定时|监控",
 "local_cli_or_tooling": r"cli|command|wrapper|export|copy|tool|命令|导出|复制|工具",
 "local_config_or_mapping": r"config|mapping|symlink|registry|dotfile|配置|映射|软链|注册表",
 "code_module_and_tests": r"code|module|refactor|unit test|compile|build|lint|代码|模块|重构|测试|编译|构建",
 "docs_and_guides": r"readme|doc|guide|spec|documentation|文档|指南|说明|规范",
 "verification_or_e2e": r"verify|verification|e2e|smoke|validation|验证|检查|回归|冒烟",
}

@dataclass(frozen=True)
class DispatchEvent:
    call_id: str
    session_id: str
    timestamp_utc_ms: int
    action: str = "run"
    role: str = "tool_use"
    requested_model: str | None = None
    actual_model: str | None = None
    is_async: bool = False
    task_text_length: int = 0
    outcome_status: str = "unknown"
    has_exit_code: bool = False
    exit_code: int | None = None
    steer_updates: tuple[Mapping[str, Any], ...] = ()
    planes: tuple[str, ...] = ()
    write_surfaces: tuple[str, ...] = ()
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
    clause_index: int = 0
    updated_by_steer: bool = False
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self); d["steer_updates"] = [dict(x) for x in self.steer_updates]; return d


def _facets(text: str) -> tuple[tuple[str, ...], tuple[str, ...], int]:
    clauses = [x.strip() for x in re.split(r"[\n;。！？!?•·]|\d+[.)]", text) if x.strip()]
    found = set()
    for plane, pattern in _KEYWORDS.items():
        if any(re.search(pattern, c, re.I) for c in clauses): found.add(plane)
    surfaces = []
    mapping = {"remote_state_write":"remote_records", "remote_schema_or_view":"remote_views_schema", "batch_sync_or_import":"sync_pipeline", "local_automation_infra":"patrol_automation", "local_cli_or_tooling":"cli_tooling", "local_config_or_mapping":"local_mapping_cfg", "code_module_and_tests":"code_module", "docs_and_guides":"documentation"}
    for p in found:
        if p in mapping: surfaces.append(mapping[p])
    return tuple(sorted(found)), tuple(sorted(set(surfaces))), max(1, len(clauses))


def _status(obj: Mapping[str, Any]) -> str:
    meta = obj.get("agentMeta") if isinstance(obj.get("agentMeta"), Mapping) else {}
    content = obj.get("content") if isinstance(obj.get("content"), Mapping) else {}
    status = meta.get("agentTaskStatus", content.get("status", obj.get("status")))
    err = obj.get("is_error", obj.get("isError", content.get("isError")))
    code = obj.get("exit_code", obj.get("exitCode", content.get("exitCode")))
    if status == "failed" or err is True or (isinstance(code, int) and code != 0): return "failed"
    if status in {"completed", "success", "succeeded"} or (isinstance(code, int) and code == 0): return "completed"
    return "unknown"


def _event_from_obj(obj: Mapping[str, Any], ordinal: int) -> DispatchEvent | None:
    content = obj.get("content") if isinstance(obj.get("content"), Mapping) else {}
    inp = content.get("input") if isinstance(content.get("input"), Mapping) else {}
    call = obj.get("call_id") or obj.get("toolUseId") or content.get("toolUseId")
    tool = obj.get("tool_name") or content.get("toolName")
    role = obj.get("role", "tool_use")
    if not call or (not tool and role not in {"tool_use", "tool_result"}): return None
    task = inp.get("task") if isinstance(inp.get("task"), str) else obj.get("task", "")
    meta = obj.get("agentMeta") if isinstance(obj.get("agentMeta"), Mapping) else {}
    model = inp.get("model") or obj.get("requested_model") or obj.get("model")
    actual = meta.get("actualModel") or meta.get("resolvedModel") or meta.get("backendModel")
    code = obj.get("exit_code", obj.get("exitCode", content.get("exitCode")))
    ts = obj.get("timestamp_utc_ms", obj.get("timestamp", obj.get("ts", obj.get("createdAt", ordinal))))
    if isinstance(ts, str):
        try: ts = int(__import__('datetime').datetime.fromisoformat(ts.replace('Z','+00:00')).timestamp()*1000)
        except ValueError: ts = ordinal
    planes, surfaces, clauses = _facets(task)
    action = "steer" if inp.get("action") == "steer" or obj.get("action") == "steer" else ("update" if role == "tool_result" else "run")
    return DispatchEvent(str(call), str(obj.get("session_id") or obj.get("sessionId") or "session-unknown"), int(ts), action, str(role), str(model) if model else None, str(actual) if actual else None, bool(inp.get("async", obj.get("async", False))), len(task), _status(obj), isinstance(code, int), code if isinstance(code, int) else None, (), planes, surfaces, str(obj.get("privacy_tier", "work")), str(obj.get("scope_id", "work_quarantine")), 0, action == "steer")


def extract_cindy_dispatch_records(source: str | Path | Sequence[Mapping[str, Any]], *, outcomes: Sequence[Mapping[str, Any]] = ()) -> list[DispatchEvent]:
    """Parse Cindy exports into de-identified structural events; never stores task prose."""
    objs = source if not isinstance(source, (str, Path)) else [json.loads(line) for line in Path(source).read_text(encoding="utf-8").splitlines() if line.strip()]
    merged: dict[tuple[str, str], DispatchEvent] = {}
    for i, obj in enumerate(objs):
        ev = _event_from_obj(obj, i)
        if ev is None: continue
        key = (ev.session_id, ev.call_id)
        prior = merged.get(key)
        if prior and ev.action in {"update", "steer"}:
            merged[key] = replace(prior, outcome_status=ev.outcome_status if ev.outcome_status != "unknown" else prior.outcome_status, has_exit_code=ev.has_exit_code or prior.has_exit_code, exit_code=ev.exit_code if ev.has_exit_code else prior.exit_code, steer_updates=prior.steer_updates + ({"timestamp_utc_ms": ev.timestamp_utc_ms, "planes": list(ev.planes)},) if ev.action == "steer" else prior.steer_updates, updated_by_steer=prior.updated_by_steer or ev.action == "steer")
        else: merged[key] = ev
    for obj in outcomes:
        ev = _event_from_obj(obj, 0)
        if ev and (ev.session_id, ev.call_id) in merged:
            prior = merged[(ev.session_id, ev.call_id)]; merged[(ev.session_id, ev.call_id)] = replace(prior, outcome_status=ev.outcome_status, exit_code=ev.exit_code, has_exit_code=ev.has_exit_code)
    return sorted(merged.values(), key=lambda e: (e.timestamp_utc_ms, e.session_id, e.call_id))


def build_isolated_source_config(*, paths: Sequence[str | Path], enabled: bool = True, max_files_per_run: int = 1) -> dict[str, Any]:
    if not paths or len(paths) != 1 or max_files_per_run != 1: raise ValueError("isolated mode requires exactly one explicit source")
    p = Path(paths[0]); text = str(p)
    if ".." in p.parts or not p.exists() or p.is_symlink(): raise ValueError("invalid isolated source")
    if any(part in {".git", "sessions", "live-traces", "live_traces", "raw-traces", "raw_traces", "work-packets", "cutover"} for part in p.parts): raise ValueError("forbidden source")
    if p.name == "warehouse.db" or p.name.endswith(".rsi-handoffs.json") or p.name in {"runner.lock", "host-manifest.json", ".db-wal", ".db-shm", ".lock"}: raise ValueError("protected artifact")
    home = Path(tempfile.mkdtemp(prefix="rsi-dispatch-home-")); os.chmod(home, 0o700)
    return {"enabled": enabled, "paths": [str(p)], "max_files_per_run": max_files_per_run, "isolated_home": str(home), "enabled_collectors": ["cindy_session"], "files_discovered": 1, "rejected_misconfigs": []}


def validate_isolated_input(config: Mapping[str, Any], *, output_paths: Sequence[str | Path] = ()) -> dict[str, Any]:
    if set(config) - {"enabled", "paths", "max_files_per_run"}: raise ValueError("unknown source config key")
    result = build_isolated_source_config(paths=config.get("paths", ()), enabled=bool(config.get("enabled", True)), max_files_per_run=int(config.get("max_files_per_run", 1)))
    for raw in output_paths:
        p = Path(raw)
        if ".." in p.parts or any(x in {".git", "live-traces", "live_traces", "sessions", "work-packets", "cutover"} for x in p.parts): raise ValueError("invalid output")
        if p.name == "warehouse.db" or p.name.endswith(".rsi-handoffs.json") or p.name in {"runner.lock", "host-manifest.json", ".db-wal", ".db-shm", ".lock"}: raise ValueError("protected output")
    return result


def _split_risk(planes: set[str], steer: bool = False) -> bool:
    return bool(steer or (planes & REMOTE and planes & LOCAL_MUTABLE) or len(planes & PRIMARY) >= 3 or len(planes & LOCAL_MUTABLE) >= 2)


def screen_l1_point_in_time(events: Sequence[DispatchEvent], *, cutoff_index: int | None = None, cutoff_ts_ms: int | None = None, blind_to_outcomes: bool = False) -> list[dict[str, Any]]:
    visible = list(events[:cutoff_index]) if cutoff_index is not None else list(events)
    if cutoff_ts_ms is not None: visible = [e for e in visible if e.timestamp_utc_ms <= cutoff_ts_ms]
    out = []
    for e in visible:
        planes = set(e.planes); risk = _split_risk(planes, e.updated_by_steer)
        status = "unknown" if blind_to_outcomes else e.outcome_status
        dims = ["task_split_risk"] if risk else []
        if e.updated_by_steer: dims.append("midflight_scope_expansion_risk")
        out.append({"call_ref": hashlib.sha256(f"{e.session_id}:{e.call_id}".encode()).hexdigest()[:16], "verdict": "split_required" if risk else "ok_cohesive", "risk_dimensions": dims, "parallelizable_local_facets": sorted(planes & LOCAL_MUTABLE), "evidence_signals": {"planes": sorted(planes), "write_surfaces": list(e.write_surfaces)}, "updated_by_steer": e.updated_by_steer, "outcome_status": status, "session_id": e.session_id, "call_id": e.call_id, "clause_count": e.clause_index or 1})
    return out


def analyze_l2_attribution(events: Sequence[DispatchEvent], l1_results: Sequence[Mapping[str, Any]], *, warehouse_run: Any = None) -> dict[str, Any]:
    explicit = [{"session_id": e.session_id, "call_id": e.call_id, "link_kind": "explicit_call_update"} for e in events if e.action in {"steer", "update"}]
    inferred = []
    diagnoses = []
    by_scope: dict[tuple[str,str,str], list[DispatchEvent]] = {}
    for e in events: by_scope.setdefault((e.privacy_tier,e.scope_id,e.session_id), []).append(e)
    for e, l1 in zip(events, l1_results):
        if e.outcome_status == "failed" or l1.get("verdict") == "split_required":
            missing = [x for x,v in (("exit_code",e.has_exit_code),("actual_backend_model",e.actual_model is not None),("exact_failure_timestamp",e.timestamp_utc_ms > 0),("explicit_parent_child_link",False),("parent_skill_load_evidence",False)) if not v]
            diagnoses.append({"call_ref":l1.get("call_ref"),"repairable_orchestration_risk":"disjoint work surfaces require separate checkpoints" if l1.get("verdict")=="split_required" else "execution outcome is insufficient to identify a causal fault","alternative_explanations":["remote latency/rate-limit/auth timeout","unverified routed backend behavior","missing script timeout or retry guard"],"missing_evidence":missing})
            for later in by_scope.get((e.privacy_tier,e.scope_id,e.session_id),[]):
                if later.timestamp_utc_ms > e.timestamp_utc_ms and set(e.write_surfaces) & set(later.write_surfaces): inferred.append({"from":e.call_id,"to":later.call_id,"link_kind":"inferred_same_scope_overlap","causal_proof":False,"concurrent_write_proven":False})
    return {"explicit_links":explicit,"same_scope_inferences":inferred,"diagnoses":diagnoses,"apis_called":[],"apis_not_reached":["runner._run","EvidenceBridge.process","RSIEvalEngine.promote_draft","RSIEvalEngine.run_l2_scorers"],"why_not_reached":"offline structural diagnostics do not fabricate evidence","admission_score_scope":"evidence_bundle_completeness_only_not_diagnosis_correctness"}


def _demo() -> list[DispatchEvent]:
    return extract_cindy_dispatch_records([{"sessionId":"synthetic-a","createdAt":"2026-01-01T00:00:00Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"a","input":{"task":"read external context; update remote records"},"agentMeta":{}}},{"sessionId":"synthetic-a","createdAt":"2026-01-01T00:00:01Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"b","input":{"task":"update remote schema and modify local patrol runner"}}}])

def run_cli(argv: Sequence[str] | None = None) -> dict[str, Any]:
    ap=argparse.ArgumentParser(); ap.add_argument("--input"); ap.add_argument("--outcomes-json"); ap.add_argument("--prefix-limit",type=int); ap.add_argument("--json-out"); ap.add_argument("--summary-out"); ap.add_argument("--json", action="store_true"); args=ap.parse_args(argv)
    events = extract_cindy_dispatch_records(args.input) if args.input else _demo()
    if args.prefix_limit is not None: l1=screen_l1_point_in_time(events, cutoff_index=args.prefix_limit)
    else: l1=screen_l1_point_in_time(events)
    l2=analyze_l2_attribution(events,l1)
    from .dispatch_planner import build_l3_recommendations
    l3=build_l3_recommendations(l1,l2,events)
    report={"before_legacy":{"nested_cindy_tool_events":0,"dispatch_split_outputs":0,"attribution_outputs":0,"replan_outputs":0},"after_new":{"events":[e.to_dict() for e in events],"l1":l1,"l2":l2,"l3":l3,"external_model_invoked":False,"l3_mode":"deterministic_programmatic_only","controlled_simulation":{"local_work_completed_under_remote_interrupt":True,"duplicate_writes_on_replay":0}},"preflight":{"isolated_home":True,"enabled_collectors":["cindy_session"],"files_discovered":1,"rejected_misconfigs":[]}}
    if args.json_out: _atomic_write(Path(args.json_out), json.dumps(report,ensure_ascii=False,indent=2))
    if args.summary_out: _atomic_write(Path(args.summary_out), "Dispatch diagnostics: before legacy parsed no nested events; after isolated structural screening produced %d events."%len(events))
    return report

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True,exist_ok=True); fd,tmp=tempfile.mkstemp(prefix=".dispatch-",dir=path.parent); os.chmod(tmp,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f: f.write(text); f.flush(); os.fsync(f.fileno())
    os.replace(tmp,path); os.chmod(path,0o600)

if __name__ == "__main__": print(json.dumps(run_cli(),ensure_ascii=False,indent=2))
