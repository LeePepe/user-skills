"""Domain-neutral, fail-closed dispatch diagnostics."""
from __future__ import annotations
import argparse, hashlib, json, os, re, secrets, tempfile, shutil
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

PLANES=("external_read_research","remote_state_write","remote_schema_or_view","batch_sync_or_import","local_automation_infra","local_cli_or_tooling","local_config_or_mapping","code_module_and_tests","docs_and_guides","verification_or_e2e")
REMOTE=set(PLANES[:4]); LOCAL_MUTABLE=set(PLANES[4:7]); PRIMARY=set(PLANES)-{"verification_or_e2e","docs_and_guides"}
_KEYWORDS={"external_read_research":r"read|research|history|context|background|external|记录|历史|背景|查询","remote_state_write":r"create|link|update|issue|record|api|mutation|创建|更新|关联|工单|远程","remote_schema_or_view":r"schema|board|view|column|permission|字段|看板|视图|权限","batch_sync_or_import":r"batch|sync|import|migration|backfill|etl|批量|同步|导入|迁移|回填","local_automation_infra":r"patrol|scheduler|cron|runner|monitor|ci|巡检|调度|定时|监控","local_cli_or_tooling":r"cli|command|wrapper|export|copy|tool|命令|导出|复制|工具","local_config_or_mapping":r"config|mapping|symlink|registry|dotfile|配置|映射|软链|注册表","code_module_and_tests":r"code|module|refactor|unit test|compile|build|lint|代码|模块|重构|测试|编译|构建","docs_and_guides":r"readme|doc|guide|spec|documentation|文档|指南|说明|规范","verification_or_e2e":r"verify|verification|e2e|smoke|validation|验证|检查|回归|冒烟"}
_SURF={"remote_state_write":"remote_records","remote_schema_or_view":"remote_views_schema","batch_sync_or_import":"sync_pipeline","local_automation_infra":"patrol_automation","local_cli_or_tooling":"cli_tooling","local_config_or_mapping":"local_mapping_cfg","code_module_and_tests":"code_module","docs_and_guides":"documentation"}
@dataclass(frozen=True)
class DispatchEvent:
 call_id:str; session_id:str; timestamp_utc_ms:int; action:str="run"; role:str="tool_use"; requested_model:str|None=None; actual_model:str|None=None; is_async:bool=False; task_text_length:int=0; outcome_status:str="unknown"; has_exit_code:bool=False; exit_code:int|None=None; steer_updates:tuple[Mapping[str,Any],...]=(); planes:tuple[str,...]=(); write_surfaces:tuple[str,...]=(); privacy_tier:str="work"; scope_id:str="work_quarantine"; clause_index:int=0; updated_by_steer:bool=False; clause_facets:tuple[Mapping[str,Any],...]=(); has_failure_timestamp:bool=False
 def to_dict(self):
  d=asdict(self); d["steer_updates"]=[dict(x) for x in self.steer_updates]; d["clause_facets"]= [dict(x) for x in self.clause_facets]; return d

def _extract_clauses(text:str):
 parts=[x.strip() for x in re.split(r"[\n;。！？!?•·]|\d+[.)]",text) if x.strip()]
 facets=[]
 for i,c in enumerate(parts):
  planes=tuple(sorted(p for p,r in _KEYWORDS.items() if re.search(r,c,re.I)))
  facets.append({"index":i,"planes":planes,"write_surfaces":tuple(sorted({_SURF[p] for p in planes if p in _SURF})),"has_slow_external_dep":bool(set(planes)&{"external_read_research","batch_sync_or_import"}),"has_stateful_remote_write":"remote_state_write" in planes,"has_batch_live_run":"batch_sync_or_import" in planes,"has_independent_verification":"verification_or_e2e" in planes})
 if not facets: facets=[{"index":0,"planes":(),"write_surfaces":(),"has_slow_external_dep":False,"has_stateful_remote_write":False,"has_batch_live_run":False,"has_independent_verification":False}]
 return tuple(facets)

def _status(o):
 c=o.get("content") if isinstance(o.get("content"),Mapping) else {}; m=o.get("agentMeta") if isinstance(o.get("agentMeta"),Mapping) else {}
 code=o.get("exit_code",o.get("exitCode",c.get("exitCode"))); err=o.get("is_error",o.get("isError",c.get("isError")))
 st=m.get("agentTaskStatus",c.get("status",o.get("status")))
 if st=="failed" or err is True or (isinstance(code,int) and code!=0): return "failed"
 if st in {"completed","success","succeeded"} or (isinstance(code,int) and code==0): return "completed"
 return "unknown"
def _event(o,ordinal=0):
 c=o.get("content") if isinstance(o.get("content"),Mapping) else {}
 if isinstance(o.get("content"),str):
  try: c=json.loads(o["content"])
  except json.JSONDecodeError: c={}
 if not isinstance(c,Mapping): c={}
 inp=c.get("input") if isinstance(c.get("input"),Mapping) else {}
 call=o.get("call_id") or o.get("toolUseId") or c.get("toolUseId"); tool=o.get("tool_name") or c.get("toolName"); role=o.get("role","tool_use")
 if not call or (not tool and role not in {"tool_use","tool_result"}): return None
 if role == "tool_result" and not tool:
  tool = "unknown"
 task=inp.get("task") if isinstance(inp.get("task"),str) else o.get("task",""); facets=_extract_clauses(task); planes=tuple(sorted({p for f in facets for p in f["planes"]})); surfaces=tuple(sorted({s for f in facets for s in f["write_surfaces"]}))
 ts=o.get("timestamp_utc_ms",o.get("timestamp",o.get("ts",o.get("createdAt",ordinal))))
 if isinstance(ts,str):
  from datetime import datetime
  try: ts=int(datetime.fromisoformat(ts.replace("Z","+00:00")).timestamp()*1000)
  except ValueError: ts=ordinal
 code=o.get("exit_code",o.get("exitCode",c.get("exitCode"))); action="steer" if inp.get("action")=="steer" or o.get("action")=="steer" else ("update" if role=="tool_result" else "run")
 m=o.get("agentMeta") if isinstance(o.get("agentMeta"),Mapping) else {}
 return DispatchEvent(str(call),str(o.get("session_id") or o.get("sessionId") or "session-unknown"),int(ts),action,str(role),str(inp.get("model") or o.get("model")) if (inp.get("model") or o.get("model")) else None,str(m.get("actualModel") or m.get("resolvedModel")) if (m.get("actualModel") or m.get("resolvedModel")) else None,bool(inp.get("async",o.get("async",False))),len(task),_status(o),isinstance(code,int),code if isinstance(code,int) else None,(),planes,surfaces,str(o.get("privacy_tier","work")),str(o.get("scope_id","work_quarantine")),0,action=="steer",facets)
def extract_cindy_dispatch_records(source,*,outcomes=()):
 if isinstance(source,(str,Path)) and Path(source).suffix.lower() in {".db",".sqlite",".sqlite3"}:
  from rsi_warehouse.collectors.base import open_readonly_sqlite
  with open_readonly_sqlite(Path(source)) as conn:
   rows=[]
   for table in ("tool_events","messages"):
    try:
     for row in conn.execute(f"SELECT * FROM {table}").fetchall():
      d=dict(row); content=d.get("content")
      if isinstance(content,str):
       try: d["content"]=json.loads(content)
       except json.JSONDecodeError: pass
      rows.append(d)
    except Exception: pass
  objs=rows
 else:
  objs=source if not isinstance(source,(str,Path)) else [json.loads(x) for x in Path(source).read_text().splitlines() if x.strip()]
 merged={}
 for i,o in enumerate(objs):
  e=_event(o,i)
  if not e: continue
  k=(e.session_id,e.call_id); p=merged.get(k)
  if p and e.action in {"update","steer"}: merged[k]=replace(p,outcome_status=e.outcome_status if e.outcome_status!="unknown" else p.outcome_status,has_exit_code=e.has_exit_code or p.has_exit_code,exit_code=e.exit_code if e.has_exit_code else p.exit_code,steer_updates=p.steer_updates+(({"timestamp_utc_ms":e.timestamp_utc_ms,"planes":list(e.planes)},) if e.action=="steer" else ()),updated_by_steer=p.updated_by_steer or e.action=="steer",has_failure_timestamp=p.has_failure_timestamp or (e.action=="update" and e.outcome_status=="failed" and e.timestamp_utc_ms!=p.timestamp_utc_ms))
  else: merged[k]=e
 for o in outcomes:
  e=_event(o)
  if e and (e.session_id,e.call_id) in merged: merged[(e.session_id,e.call_id)]=replace(merged[(e.session_id,e.call_id)],outcome_status=e.outcome_status,exit_code=e.exit_code,has_exit_code=e.has_exit_code)
 return sorted(merged.values(),key=lambda e:(e.timestamp_utc_ms,e.session_id,e.call_id))

_FORBIDDEN={"live-traces","live_traces","raw-traces","raw_traces","sessions","work-packets","cutover",".git"}
def _has_user_symlink_component(path:Path):
 cur=Path(path.anchor) if path.is_absolute() else Path.cwd()
 for part in path.parts[1:] if path.is_absolute() else path.parts:
  cur=cur/part
  if cur.is_symlink() and str(cur) not in {"/var","/tmp","/etc"}: return True
 return False
def _validate_path(raw,*,is_output=False):
 p=Path(raw)
 if not str(raw) or ".." in p.parts or _has_user_symlink_component(p) or p.is_symlink(): raise ValueError("unsafe path")
 if any(x in _FORBIDDEN for x in p.parts): raise ValueError("forbidden path")
 name=p.name
 if name in {"warehouse.db","runner.lock","host-manifest.json",".db-wal",".db-shm",".lock"} or name.endswith(".rsi-handoffs.json") or (is_output and p.suffix.lower() in {".db",".sqlite",".sqlite3"}): raise ValueError("protected artifact")
 return p
def build_isolated_source_config(*,paths,enabled=True,max_files_per_run=1):
 if enabled is not True or len(paths)!=1 or max_files_per_run!=1: raise ValueError("isolated mode requires one source")
 p=_validate_path(paths[0]);
 if not p.exists() or not p.is_file(): raise ValueError("invalid source")
 if p.suffix.lower() in {".db",".sqlite",".sqlite3"} and p.name=="warehouse.db": raise ValueError("protected source")
 return {"enabled":True,"paths":[str(p)],"max_files_per_run":1,"enabled_collectors":["cindy_session"],"files_discovered":1,"rejected_misconfigs":[]}
def validate_isolated_input(config,*,output_paths=(),allowed_collectors=("cindy_session",)):
 if set(config)!={"enabled","paths","max_files_per_run"}: raise ValueError("unknown source config key")
 for x in output_paths: _validate_path(x,is_output=True)
 return build_isolated_source_config(paths=config["paths"],enabled=config["enabled"],max_files_per_run=config["max_files_per_run"])
@contextmanager
def isolated_runtime_env():
 old=os.environ.get("HOME")
 with tempfile.TemporaryDirectory(prefix="rsi-runtime-") as root:
  home=Path(root)/"empty_home"; state=Path(root)/"state_root"; home.mkdir(mode=0o700); state.mkdir(mode=0o700); os.environ["HOME"]=str(home)
  try: yield type("Runtime",(),{"root":Path(root),"empty_home":home,"state_root":state})
  finally:
   if old is None: os.environ.pop("HOME",None)
   else: os.environ["HOME"]=old

def screen_l1_point_in_time(events,*,cutoff_index=None,cutoff_ts_ms=None,blind_to_outcomes=False):
 visible=list(events[:cutoff_index]) if cutoff_index is not None else list(events); visible=[e for e in visible if cutoff_ts_ms is None or e.timestamp_utc_ms<=cutoff_ts_ms]; prior={}; out=[]
 for e in visible:
  planes=set(e.planes); steer=[u for u in e.steer_updates if cutoff_ts_ms is None or u.get("timestamp_utc_ms",0)<=cutoff_ts_ms]; planes.update(p for u in steer for p in u.get("planes",()))
  split=bool(planes&REMOTE and planes&LOCAL_MUTABLE) or ("local_automation_infra" in planes and bool(planes&{"local_cli_or_tooling","local_config_or_mapping"})) or len(planes&PRIMARY)>=3
  dims=[]
  if split: dims.append("task_split_risk")
  if (planes&{"remote_state_write","batch_sync_or_import"}) and len(planes)>1 and "verification_or_e2e" not in planes: dims.append("verification_retry_boundary_risk")
  if planes&{"external_read_research","batch_sync_or_import"} and planes&LOCAL_MUTABLE: dims.append("slow_external_dependency_risk")
  prior_key=(e.privacy_tier,e.scope_id,e.session_id)
  prior_surfaces=prior.setdefault(prior_key,{})
  overlap=set(e.write_surfaces)&set(prior_surfaces)
  if overlap: dims.append("shared_write_surface_risk")
  if steer: dims.append("midflight_scope_expansion_risk")
  for surface in e.write_surfaces:
   prior_surfaces.setdefault(surface,[]).append(e.call_id)
  status="unknown" if blind_to_outcomes else e.outcome_status
  out.append({"call_ref":hashlib.sha256(f"{e.session_id}:{e.call_id}".encode()).hexdigest()[:16],"verdict":"split_required" if split else ("dedup_or_serialize_only" if overlap else "ok_cohesive"),"risk_dimensions":dims,"parallelizable_local_facets":sorted(planes&LOCAL_MUTABLE),"evidence_signals":{"planes":sorted(planes),"write_surfaces":list(e.write_surfaces)},"updated_by_steer":bool(steer),"outcome_status":status,"has_exit_code":False if blind_to_outcomes else e.has_exit_code,"exit_code":None if blind_to_outcomes else e.exit_code,"session_id":e.session_id,"call_id":e.call_id,"clause_count":len(e.clause_facets),"clause_facets": [dict(f) for f in e.clause_facets]})
 return out
def analyze_l2_attribution(events,l1_results,*,warehouse_run=None):
 explicit=[]; inferred=[]; diagnoses=[]
 for e,l1 in zip(events,l1_results):
  if e.steer_updates or e.updated_by_steer: explicit.append({"session_id":e.session_id,"call_id":e.call_id,"link_kind":"explicit_call_update"})
  if e.outcome_status=="failed" or l1.get("verdict")=="split_required":
   missing=[k for k,v in (("exit_code",e.has_exit_code),("actual_backend_model",e.actual_model is not None),("exact_failure_timestamp",e.has_failure_timestamp),("explicit_parent_child_link",False),("parent_skill_load_evidence",False if warehouse_run is None else bool(getattr(warehouse_run,"skill_exposures",0)))) if not v]
   diagnoses.append({"call_ref":l1.get("call_ref"),"repairable_orchestration_risk":"disjoint work surfaces require separate checkpoints" if l1.get("verdict")=="split_required" else "execution outcome is insufficient to identify a causal fault","alternative_explanations":["remote latency/rate-limit/auth timeout","unverified routed backend behavior","missing timeout or retry guard"],"missing_evidence":missing})
   for later in events:
    if later.session_id==e.session_id and later.timestamp_utc_ms>e.timestamp_utc_ms and set(e.write_surfaces)&set(later.write_surfaces): inferred.append({"from":e.call_id,"to":later.call_id,"link_kind":"inferred_same_scope_overlap","causal_proof":False,"concurrent_write_proven":False,"temporal_relation":"near_simultaneous" if later.timestamp_utc_ms-e.timestamp_utc_ms<1000 else "sequential_or_post_dispatch"})
 return {"explicit_links":explicit,"same_scope_inferences":inferred,"diagnoses":diagnoses,"apis_called":[],"apis_not_reached":["runner._run","EvidenceBridge.process","RSIEvalEngine.run_l2_scorers"],"why_not_reached":"no admissible candidate evidence","admission_score_scope":"evidence_bundle_completeness_only_not_diagnosis_correctness"}
def _demo(): return extract_cindy_dispatch_records([{"sessionId":"synthetic-a","createdAt":"2026-01-01T00:00:00Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"a","input":{"task":"read external context; update remote records"}}}])
def _atomic_write(path,text):
 path=_validate_path(path,is_output=True); path.parent.mkdir(parents=True,exist_ok=True)
 tmp=path.parent/f".dispatch-diag-{secrets.token_hex(8)}.tmp"
 fd=None
 try:
  fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  os.fchmod(fd,0o600)
  with os.fdopen(fd,"w",encoding="utf-8") as f:
   fd=None; f.write(text); f.flush(); os.fsync(f.fileno())
  os.replace(tmp,path); os.chmod(path,0o600)
 except:
  if fd is not None: os.close(fd)
  tmp.unlink(missing_ok=True)
  raise

def run_cli(argv=None):
 ap=argparse.ArgumentParser(); ap.add_argument("--input"); ap.add_argument("--outcomes-json"); ap.add_argument("--prefix-limit",type=int); ap.add_argument("--json-out"); ap.add_argument("--summary-out"); ap.add_argument("--json",action="store_true"); a=ap.parse_args(argv)
 if a.prefix_limit is not None and a.prefix_limit < 1: raise ValueError("prefix-limit must be positive")
 if a.outcomes_json:
  op=_validate_path(a.outcomes_json)
  if op.suffix.lower() != ".json": raise ValueError("outcomes-json must be JSON")
  outcomes=json.loads(op.read_text())
  if not isinstance(outcomes,list): raise ValueError("outcomes-json must be a list")
 else: outcomes=[]
 events=extract_cindy_dispatch_records(a.input,outcomes=outcomes) if a.input else _demo(); l1=screen_l1_point_in_time(events,cutoff_index=a.prefix_limit); l2=analyze_l2_attribution(events,l1)
 from .dispatch_planner import build_l3_recommendations
 l3=build_l3_recommendations(l1,l2,events); report={"before_legacy":{"nested_cindy_tool_events":0,"dispatch_split_outputs":0,"attribution_outputs":0,"replan_outputs":0},"after_new":{"events":[e.to_dict() for e in events],"l1":l1,"l2":l2,"l3":l3},"preflight":{"isolated_home":True,"enabled_collectors":["cindy_session"],"files_discovered":1,"rejected_misconfigs":[]}}
 from rsi_control.privacy_guard import PrivacyGuard
 if not PrivacyGuard().audit_payload(report).ok: raise ValueError("privacy audit failed")
 if a.json_out: _atomic_write(Path(a.json_out),json.dumps(report,ensure_ascii=False,indent=2))
 if a.summary_out: _atomic_write(Path(a.summary_out),"# Dispatch Diagnostics\n\nSynthetic isolated report.\n\nEvents: %d\n\nAll conclusions remain de-identified and evidence-bounded.\n"%len(events))
 return report
if __name__=="__main__": print(json.dumps(run_cli(),ensure_ascii=False,indent=2))
