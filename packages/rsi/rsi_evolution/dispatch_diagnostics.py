"""Domain-neutral, fail-closed dispatch diagnostics."""
from __future__ import annotations
import argparse, hashlib, json, os, re, secrets, tempfile, shutil, subprocess, pwd
from sqlite3 import DatabaseError
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
 _REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
except (AttributeError, KeyError, OSError):
 _REAL_HOME = None
_CURRENT_HOME = Path.home().resolve()
_DEFAULT_TELEMETRY_DIRS = tuple("." + x for x in ("pi", "cindy", "claude", "codex", "copilot")) + ("." + "local/state/" + "rsi-" + "v2",)
_PROTECTED_COMPONENTS = {".pi", ".cindy", ".claude", ".codex", ".copilot"}

PLANES=("external_read_research","remote_state_write","remote_schema_or_view","batch_sync_or_import","local_automation_infra","local_cli_or_tooling","local_config_or_mapping","code_module_and_tests","docs_and_guides","verification_or_e2e")
REMOTE=set(PLANES[:4]); LOCAL_MUTABLE=set(PLANES[4:7]); PRIMARY=set(PLANES)-{"verification_or_e2e","docs_and_guides"}
_KEYWORDS={
 "docs_and_guides":r"readme|documentation|\bdocs?\b|guide|spec|文档|指南|说明|手册",
 "local_config_or_mapping":r"(?:local|client|app|native|mobile|desktop|user).*(?:config|setting|preference)|settings|config|mapping|symlink|registry|dotfile|配置|映射|软链|链接|注册表|设置",
 "local_cli_or_tooling":r"\bcli\b|command|wrapper|export|copy|命令行|封装|复制|导出",
 "local_automation_infra":r"patrol|precheck|scheduler|cron|runner|monitor|\bci\b|巡检|预检|运行器|调度|定时|监控",
 "code_module_and_tests":r"code|module|refactor|isolat|unit test|compile|build|lint|代码|模块|重构|隔离|单测|测试|编译|构建",
 "verification_or_e2e":r"verify|verification|e2e|smoke|validation|端到端|验收|校验|验证|回归|冒烟",
 "external_read_research":r"external|research|history|background|context|外部|协作|历史|背景|调研|查阅",
 "remote_schema_or_view":r"schema|board|field|view|column|permission|看板|字段|视图|表结构|权限",
 "batch_sync_or_import":r"batch|import|migration|backfill|\betl\b|incremental.*sync|sync.*script|批量|导入|迁移|回填|增量.*同步|同步脚本|首次同步|同步.*异常",
 "remote_state_write":r"(?:create|link|update|mutate|write|rotate|provision|rebalance|cutover|deploy|publish|promote).*(?:issue|ticket|parent|item|record|policy|rule|route|routing|retention|certificate|secret|cluster|gateway|service|control[- ]plane|production|remote.*(?:state|service|config))|(?:issue|ticket|parent|record|policy|rule|route|routing|retention|certificate|secret|cluster|gateway|service|control[- ]plane|production).*(?:create|link|mutation|update|rotate|provision|deploy|publish|promote)|新建.*(?:父项|事项|工单)|父项|关联.*事项|工单",
}
_SURF={"remote_state_write":"remote_records","remote_schema_or_view":"remote_views_schema","batch_sync_or_import":"sync_pipeline","local_automation_infra":"patrol_automation","local_cli_or_tooling":"cli_tooling","local_config_or_mapping":"local_mapping_cfg","code_module_and_tests":"code_module","docs_and_guides":"documentation"}
@dataclass(frozen=True)
class _DispatchToolSummary:
 total_calls:int
 error_calls:int
 retry_loop_count:int=0
 def to_wire_dict(self):
  return {"totalCalls":self.total_calls,"errorCalls":self.error_calls,"retryLoopCount":self.retry_loop_count}

@dataclass(frozen=True)
class DispatchEvent:
 call_id:str; session_id:str; timestamp_utc_ms:int; action:str="run"; source_ordinal:int=0; role:str="tool_use"; requested_model:str|None=None; actual_model:str|None=None; is_async:bool=False; task_text_length:int=0; outcome_status:str="unknown"; has_exit_code:bool=False; exit_code:int|None=None; base_outcome_status:str|None=None; base_has_exit_code:bool|None=None; base_exit_code:int|None=None; steer_updates:tuple[Mapping[str,Any],...]=(); outcome_updates:tuple[Mapping[str,Any],...]=(); planes:tuple[str,...]=(); write_surfaces:tuple[str,...]=(); privacy_tier:str="work"; scope_id:str="work_quarantine"; has_explicit_privacy_tier:bool=False; has_explicit_scope_id:bool=False; clause_index:int=0; updated_by_steer:bool=False; clause_facets:tuple[Mapping[str,Any],...]=(); has_failure_timestamp:bool=False; has_explicit_outcome_update:bool=False
 def to_dict(self):
  d=asdict(self); d["steer_updates"]=[dict(x) for x in self.steer_updates]; d["clause_facets"]= [dict(x) for x in self.clause_facets]; return d

def _extract_clauses(text:str):
 parts=[x.strip() for x in re.split(r"[\n;；。！？!?•·]|\d+[.)]",text) if x.strip()]
 facets=[]
 for i,c in enumerate(parts):
  planes=tuple(sorted(p for p,r in _KEYWORDS.items() if re.search(r,c,re.I)))
  facets.append({"index":i,"planes":planes,"write_surfaces":tuple(sorted({_SURF[p] for p in planes if p in _SURF})),"has_slow_external_dep":bool(set(planes)&{"external_read_research","batch_sync_or_import"}),"has_stateful_remote_write":"remote_state_write" in planes,"has_batch_live_run":"batch_sync_or_import" in planes,"has_independent_verification":"verification_or_e2e" in planes})
 if not facets: facets=[{"index":0,"planes":(),"write_surfaces":(),"has_slow_external_dep":False,"has_stateful_remote_write":False,"has_batch_live_run":False,"has_independent_verification":False}]
 return tuple(facets)

def _decode_json_mapping(value):
 if isinstance(value, Mapping): return value
 if isinstance(value, str):
  try:
   decoded=json.loads(value)
   return decoded if isinstance(decoded, Mapping) else {}
  except json.JSONDecodeError: return {}
 return {}

def _row_session_id(row,*,allow_id=False):
 keys=("session_id","sessionId","session_uuid","conversation_id")
 if allow_id: keys=keys+("id",)
 return str(next((row[key] for key in keys if row.get(key) not in (None,"")), ""))

def _scrub_blind_rows(rows):
  def scrub(node, *, agent_meta=False):
   if isinstance(node, Mapping):
    cleaned={}
    for key,value in node.items():
     if key in {"is_error","isError","exit_code","exitCode","status"} or (agent_meta and key=="agentTaskStatus"): continue
     cleaned[key]=scrub(value,agent_meta=key=="agentMeta")
    return cleaned
   if isinstance(node,list): return [scrub(value) for value in node]
   if isinstance(node,tuple): return [scrub(value) for value in node]
   return node
  return [scrub(row) for row in rows if not (isinstance(row,Mapping) and str(row.get("role",""))=="tool_result")]

def _resolve_sqlite_session_scopes(conn):
  from rsi_warehouse.collectors.base import QUARANTINE_SCOPE, extract_row_explicit_scopes
  tables={str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
  session_table=next((name for name in ("sessions","session","session_records") if name in tables),None)
  if session_table is None: return {}
  scopes={}
  for raw in conn.execute(f"SELECT * FROM {session_table} ORDER BY rowid ASC").fetchall():
   row=dict(raw); session_id=_row_session_id(row,allow_id=True)
   if not session_id: continue
   scopes.setdefault(session_id,set()).update(extract_row_explicit_scopes(row,always_classify_top_level=True))
  for table in ("tool_events","messages"):
   if table not in tables: continue
   for raw in conn.execute(f"SELECT * FROM {table} ORDER BY rowid ASC").fetchall():
    row=dict(raw); session_id=_row_session_id(row)
    if session_id in scopes:
     scopes[session_id].update(extract_row_explicit_scopes(row,always_classify_top_level=False))
  return {session_id:(next(iter(values)) if len(values)==1 else QUARANTINE_SCOPE) for session_id,values in scopes.items()}

def _bind_sqlite_session_scope(row, session_scopes):
  from rsi_warehouse.collectors.base import QUARANTINE_SCOPE, classify_privacy_scope
  session_id=_row_session_id(row)
  if session_id in session_scopes:
   resolved=session_scopes[session_id]
   row["privacy_tier"],row["scope_id"]=resolved
   if resolved==QUARANTINE_SCOPE:
    row.pop("repo_id",None); row.pop("repoId",None)
  else:
   resolved=classify_privacy_scope()
   explicit=("privacy_tier" in row and row.get("privacy_tier") not in (None,"")) or ("scope_id" in row and row.get("scope_id") not in (None,""))
   if not explicit:
    row["privacy_tier"],row["scope_id"]=resolved
  return row

def _require_sqlite_sessions_table(path: Path) -> None:
 from rsi_warehouse.collectors.base import open_readonly_sqlite
 with closing(open_readonly_sqlite(path)) as conn:
  tables={str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
 if not any(name in tables for name in ("sessions","session","session_records")):
  raise ValueError("zero tool_events_ingested for SQLite input: missing sessions table")

def _status(o):
 c=_decode_json_mapping(o.get("content")); m=_decode_json_mapping(o.get("agentMeta")) or _decode_json_mapping(o.get("metadata"))
 code=o.get("exit_code",o.get("exitCode",c.get("exitCode"))); err=o.get("is_error",o.get("isError",c.get("isError")))
 st=m.get("agentTaskStatus",c.get("status",o.get("status")))
 if st=="failed" or err is True or (type(err) is int and err!=0) or (type(code) is int and code!=0): return "failed"
 if st in {"completed","success","succeeded"} or (type(code) is int and code==0): return "completed"
 return "unknown"
def _event(o,ordinal=0):
 c=_decode_json_mapping(o.get("content")); inp=_decode_json_mapping(c.get("input"));
 call=o.get("call_id") or o.get("toolUseId") or c.get("toolUseId"); tool=o.get("tool_name") or c.get("toolName"); role=o.get("role","tool_use")
 if not call or (not tool and role not in {"tool_use","tool_result"}): return None
 task=inp.get("task") if isinstance(inp.get("task"),str) else o.get("task",""); facets=_extract_clauses(task); planes=tuple(sorted({p for f in facets for p in f["planes"]})); surfaces=tuple(sorted({x for f in facets for x in f["write_surfaces"]}))
 ts=o.get("timestamp_utc_ms",o.get("timestamp",o.get("ts",o.get("createdAt",ordinal))))
 if isinstance(ts,str):
  from datetime import datetime
  try: ts=int(datetime.fromisoformat(ts.replace("Z","+00:00")).timestamp()*1000)
  except ValueError: ts=ordinal
 code=o.get("exit_code",o.get("exitCode",c.get("exitCode"))); action="steer" if inp.get("action")=="steer" or o.get("action")=="steer" else ("update" if role=="tool_result" else "run")
 m=_decode_json_mapping(o.get("agentMeta")) or _decode_json_mapping(o.get("metadata"))
 status=_status(o); has_code=type(code) is int; code=code if has_code else None
 from rsi_warehouse.collectors.base import classify_privacy_scope
 privacy_tier,scope_id=classify_privacy_scope(privacy_tier=o.get("privacy_tier"),scope_id=o.get("scope_id"),repo_id=o.get("repo_id") or o.get("repoId"))
 return DispatchEvent(call_id=str(call),session_id=str(o.get("session_id") or o.get("sessionId") or o.get("session_uuid") or o.get("conversation_id") or "session-unknown"),timestamp_utc_ms=int(ts),action=action,source_ordinal=ordinal,role=str(role),requested_model=str(inp.get("model") or o.get("model")) if (inp.get("model") or o.get("model")) else None,actual_model=str(m.get("actualModel") or m.get("resolvedModel")) if (m.get("actualModel") or m.get("resolvedModel")) else None,is_async=bool(inp.get("async",o.get("async",False))),task_text_length=len(task),outcome_status=status,has_exit_code=has_code,exit_code=code,base_outcome_status=status,base_has_exit_code=has_code,base_exit_code=code,planes=planes,write_surfaces=surfaces,privacy_tier=privacy_tier,scope_id=scope_id,has_explicit_privacy_tier="privacy_tier" in o,has_explicit_scope_id="scope_id" in o,updated_by_steer=action=="steer",clause_facets=facets)

def extract_cindy_dispatch_records(source,*,outcomes=(),row_limit=None,cutoff_ts_ms=None,blind=False):
 if isinstance(source,(str,Path)) and Path(source).suffix.lower() in {".db",".sqlite",".sqlite3"}:
  from rsi_warehouse.collectors.base import open_readonly_sqlite
  with closing(open_readonly_sqlite(Path(source))) as conn:
   tables={str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
   session_scopes=_resolve_sqlite_session_scopes(conn)
   rows=[]
   for table in ("tool_events","messages"):
    if table not in tables: continue
    try:
     for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid ASC").fetchall():
      d=dict(row)
      for key in ("content","agentMeta","metadata"):
       if key in d: d[key]=_decode_json_mapping(d[key]) or d[key]
      rows.append(_bind_sqlite_session_scope(d,session_scopes))
    except DatabaseError: raise
    except Exception: pass
  objs=rows
 else: objs=source if not isinstance(source,(str,Path)) else [json.loads(x) for x in Path(source).read_text().splitlines() if x.strip()]
 if row_limit is not None: objs=objs[:row_limit]
 if blind: objs=_scrub_blind_rows(objs)
 merged={}
 def add_update(base,e,external=False):
  if e.action=="steer":
   u={"timestamp_utc_ms":e.timestamp_utc_ms,"source_ordinal":e.source_ordinal,"planes":list(e.planes),"write_surfaces":list(e.write_surfaces),"clause_facets":[dict(f) for f in e.clause_facets]}; return replace(base,steer_updates=base.steer_updates+(u,),updated_by_steer=True)
  if e.role=="tool_use":
   enrich=not any(f.get("planes") for f in base.clause_facets) and any(f.get("planes") for f in e.clause_facets)
   outcome=e.outcome_status if base.outcome_status=="unknown" and e.outcome_status!="unknown" else base.outcome_status
   base_outcome=e.outcome_status if (base.base_outcome_status or "unknown")=="unknown" and e.outcome_status!="unknown" else base.base_outcome_status
   has_exit=e.has_exit_code or base.has_exit_code; base_has_exit=e.has_exit_code or bool(base.base_has_exit_code)
   exit_code=e.exit_code if e.has_exit_code else base.exit_code; base_exit_code=e.exit_code if e.has_exit_code else base.base_exit_code
   return replace(base,planes=e.planes if enrich else (base.planes or e.planes),write_surfaces=e.write_surfaces if enrich else (base.write_surfaces or e.write_surfaces),clause_facets=e.clause_facets if enrich else (base.clause_facets or e.clause_facets),task_text_length=base.task_text_length or e.task_text_length,outcome_status=outcome,base_outcome_status=base_outcome,has_exit_code=has_exit,base_has_exit_code=base_has_exit,exit_code=exit_code,base_exit_code=base_exit_code,requested_model=base.requested_model or e.requested_model,actual_model=base.actual_model or e.actual_model,is_async=base.is_async or e.is_async)
  u={"timestamp_utc_ms":e.timestamp_utc_ms,"source_ordinal":e.source_ordinal,"outcome_status":e.outcome_status,"has_exit_code":e.has_exit_code,"exit_code":e.exit_code,"has_failure_timestamp":e.outcome_status=="failed" and e.timestamp_utc_ms!=base.timestamp_utc_ms,"from_external_outcomes":external}
  return replace(base,outcome_updates=base.outcome_updates+(u,),outcome_status=e.outcome_status if e.outcome_status != "unknown" else base.outcome_status,has_exit_code=e.has_exit_code or base.has_exit_code,exit_code=e.exit_code if e.has_exit_code else base.exit_code,has_failure_timestamp=base.has_failure_timestamp or u["has_failure_timestamp"],has_explicit_outcome_update=True)
 def merge_update(e, *, external=False):
  exact=(e.privacy_tier,e.scope_id,e.session_id,e.call_id)
  explicit=e.has_explicit_privacy_tier or e.has_explicit_scope_id
  base_key=exact if exact in merged else None
  if base_key is None and not explicit:
   candidates=[key for key in merged if key[2:]==(e.session_id,e.call_id)]
   if len(candidates)==1: base_key=candidates[0]
  if base_key is not None: merged[base_key]=add_update(merged[base_key],e,external)
  elif not explicit and e.action not in {"steer","update"}: merged[exact]=e
 for i,o in enumerate(objs):
  e=_event(o,i)
  if not e: continue
  key=(e.privacy_tier,e.scope_id,e.session_id,e.call_id)
  if key not in merged and (e.action=="run" or not any(k[2:]==(e.session_id,e.call_id) for k in merged)): merged[key]=e
  else: merge_update(e)
 for i,o in enumerate(() if blind else outcomes):
  e=_event(o, i)
  if not e: continue
  merge_update(e,external=True)
 result=sorted(merged.values(),key=lambda e:(e.timestamp_utc_ms,e.session_id,e.call_id))
 if blind: result=[replace(e,outcome_status="unknown",has_exit_code=False,exit_code=None,base_outcome_status="unknown",base_has_exit_code=False,base_exit_code=None,has_failure_timestamp=False,has_explicit_outcome_update=False,outcome_updates=()) for e in result]
 return result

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
 resolved=p.expanduser().resolve(strict=False)
 for candidate in (p, resolved):
  parts=set(candidate.parts)
  if parts & _PROTECTED_COMPONENTS or any(tuple(candidate.parts[i:i+3]) == (".local", "state", "rsi-v2") for i in range(len(candidate.parts)-2)):
   raise ValueError("protected telemetry path")
  for home in (_REAL_HOME, _CURRENT_HOME):
   if home is None: continue
   try: rel=candidate.relative_to(home)
   except ValueError: continue
   if any(str(rel)==x or str(rel).startswith(x + "/") for x in _DEFAULT_TELEMETRY_DIRS): raise ValueError("protected telemetry path")
 name=p.name
 if name in {"warehouse" + ".db","runner.lock","host-manifest.json",".db-wal",".db-shm",".lock"} or name.endswith(".rsi-" + "handoffs.json") or (is_output and p.suffix.lower() in {".db",".sqlite",".sqlite3"}): raise ValueError("protected artifact")
 return p
def build_isolated_source_config(*,paths,enabled=True,max_files_per_run=1):
 if enabled is not True or len(paths)!=1 or max_files_per_run!=1: raise ValueError("isolated mode requires one source")
 p=_validate_path(paths[0]);
 if not p.exists() or not p.is_file(): raise ValueError("invalid source")
 if p.suffix.lower() in {".db",".sqlite",".sqlite3"} and p.name=="warehouse" + ".db": raise ValueError("protected source")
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
 visible=list(events[:cutoff_index]) if cutoff_index is not None else list(events)
 visible=[e for e in visible if (cutoff_index is None or e.source_ordinal < cutoff_index or e.source_ordinal==0) and (cutoff_ts_ms is None or e.timestamp_utc_ms<=cutoff_ts_ms)]
 prior={}; out=[]
 for e in visible:
  steers=[u for u in e.steer_updates if (cutoff_index is None or u.get("source_ordinal",0)<cutoff_index) and (cutoff_ts_ms is None or u.get("timestamp_utc_ms",0)<=cutoff_ts_ms)]
  facets=[dict(f) for f in e.clause_facets]
  for u in steers:
   for f in u.get("clause_facets",()): facets.append(dict(f,index=len(facets)))
  planes=set(e.planes); surfaces=set(e.write_surfaces); planes.update(p for u in steers for p in u.get("planes",())); surfaces.update(x for u in steers for x in u.get("write_surfaces",()))
  sync_pair=planes&{"remote_schema_or_view","batch_sync_or_import"} and not (planes&{"external_read_research","remote_state_write"}|planes&LOCAL_MUTABLE)
  local_pair=planes&{"local_cli_or_tooling","local_config_or_mapping"} and not (planes&{"local_automation_infra"}|planes&REMOTE)
  split=not(sync_pair or local_pair) and (bool(planes&REMOTE and planes&LOCAL_MUTABLE) or ("local_automation_infra" in planes and bool(planes&{"local_cli_or_tooling","local_config_or_mapping"})) or len(planes&PRIMARY)>=3)
  dims=[];
  if split: dims.append("task_split_risk")
  if (planes&{"remote_state_write","batch_sync_or_import"}) and len(planes)>1 and "verification_or_e2e" not in planes: dims.append("verification_retry_boundary_risk")
  if planes&{"external_read_research","batch_sync_or_import"} and planes&LOCAL_MUTABLE: dims.append("slow_external_dependency_risk")
  key=(e.privacy_tier,e.scope_id,e.session_id); prior_surfaces=prior.setdefault(key,set()); overlap=surfaces&prior_surfaces
  if overlap: dims.append("shared_write_surface_risk")
  if steers: dims.append("midflight_scope_expansion_risk")
  prior_surfaces.update(surfaces)
  status="unknown" if blind_to_outcomes else (e.base_outcome_status if e.base_outcome_status is not None else e.outcome_status); has_exit=False if blind_to_outcomes else (e.base_has_exit_code if e.base_has_exit_code is not None else e.has_exit_code); exit_code=None if blind_to_outcomes else (e.base_exit_code if e.base_has_exit_code is not None else e.exit_code)
  has_failure_timestamp=False; has_explicit_outcome_update=False
  if not blind_to_outcomes:
   for u in sorted(e.outcome_updates,key=lambda x:(x.get("timestamp_utc_ms",0),x.get("source_ordinal",0))):
    external=u.get("from_external_outcomes",False)
    visible=(not blind_to_outcomes and (not external or cutoff_ts_ms is None or u.get("timestamp_utc_ms",0)<=cutoff_ts_ms))
    if visible and (cutoff_index is None or u.get("source_ordinal",0)<cutoff_index) and (cutoff_ts_ms is None or u.get("timestamp_utc_ms",0)<=cutoff_ts_ms):
     status=u.get("outcome_status",status); has_exit=u.get("has_exit_code",has_exit); exit_code=u.get("exit_code",exit_code); has_failure_timestamp=has_failure_timestamp or bool(u.get("has_failure_timestamp",False)); has_explicit_outcome_update=True
  out.append({"call_ref":hashlib.sha256(f"{e.privacy_tier}:{e.scope_id}:{e.session_id}:{e.call_id}".encode()).hexdigest()[:16],"verdict":"split_required" if split else ("dedup_or_serialize_only" if overlap else "ok_cohesive"),"risk_dimensions":dims,"parallelizable_local_facets":sorted(planes&LOCAL_MUTABLE),"evidence_signals":{"planes":sorted(planes),"write_surfaces":sorted(surfaces)},"updated_by_steer":bool(steers),"outcome_status":status,"has_exit_code":has_exit,"exit_code":exit_code,"has_failure_timestamp":has_failure_timestamp,"has_explicit_outcome_update":has_explicit_outcome_update,"privacy_tier":e.privacy_tier,"scope_id":e.scope_id,"session_id":e.session_id,"call_id":e.call_id,"clause_count":len(facets),"clause_facets":facets})
 return out

def analyze_l2_attribution(events,l1_results,*,warehouse_run=None):
 explicit=[]; inferred=[]; diagnoses=[]
 visible_events = list(events[:len(l1_results)])
 for e,l1 in zip(visible_events,l1_results):
  if l1.get("updated_by_steer",False) or l1.get("has_explicit_outcome_update",False): explicit.append({"session_id":l1.get("session_id"),"call_id":l1.get("call_id"),"link_kind":"explicit_call_update"})
  if l1.get("outcome_status")=="failed" or l1.get("verdict")=="split_required":
   missing=[k for k,v in (("exit_code",l1.get("has_exit_code",False)),("actual_backend_model",e.actual_model is not None),("exact_failure_timestamp",l1.get("has_failure_timestamp",False)),("explicit_parent_child_link",False),("parent_skill_load_evidence",False if warehouse_run is None else bool(getattr(warehouse_run,"skill_exposures",0)))) if not v]
   diagnoses.append({"call_ref":l1.get("call_ref"),"repairable_orchestration_risk":"disjoint work surfaces require separate checkpoints" if l1.get("verdict")=="split_required" else "execution outcome is insufficient to identify a causal fault","alternative_explanations":["remote latency/rate-limit/auth timeout","unverified routed backend behavior","missing timeout or retry guard"],"missing_evidence":missing})
   for later in visible_events:
    if (later.privacy_tier,later.scope_id,later.session_id)==(e.privacy_tier,e.scope_id,e.session_id) and later.timestamp_utc_ms>e.timestamp_utc_ms and set(e.write_surfaces)&set(later.write_surfaces): inferred.append({"from":e.call_id,"to":later.call_id,"link_kind":"inferred_same_scope_overlap","causal_proof":False,"concurrent_write_proven":False,"temporal_relation":"near_simultaneous" if later.timestamp_utc_ms-e.timestamp_utc_ms<1000 else "sequential_or_post_dispatch"})
 inferred = list({(x["from"], x["to"]): x for x in inferred}.values())
 return {"explicit_links":explicit,"same_scope_inferences":inferred,"diagnoses":diagnoses,"apis_called":[],"apis_not_reached":["runner._run","EvidenceBridge.process","RSIEvalEngine.run_l2_scorers"],"why_not_reached":"no admissible candidate evidence","admission_score_scope":"evidence_bundle_completeness_only_not_diagnosis_correctness"}
def _demo_rows():
 return [
  {"sessionId":"synthetic-a","createdAt":"2026-01-01T00:00:00Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"a","input":{"task":"implement code module and unit tests; build verification"}}},
  {"sessionId":"synthetic-b","createdAt":"2026-01-01T00:00:01Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"b","input":{"task":"read remote schema; batch import; run local patrol script; CLI wrapper; docs guide"}}},
  {"sessionId":"synthetic-b","createdAt":"2026-01-01T00:00:02Z","role":"tool_use","content":{"toolName":"dispatch","toolUseId":"c","input":{"task":"follow-up CLI wrapper and docs guide"}}},
 ]

def _demo(): return extract_cindy_dispatch_records(_demo_rows())

def _copy_private(src: Path, dst: Path):
 dst.write_bytes(src.read_bytes()); os.chmod(dst, 0o600); return dst

def _materialize_visible_sqlite_rows(input_path: Path, *, prefix_limit: int | None, blind: bool, output_path: Path):
 from rsi_warehouse.collectors.base import open_readonly_sqlite
 with closing(open_readonly_sqlite(input_path)) as conn:
  tables={str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
  session_table=next((name for name in ("sessions","session","session_records") if name in tables),None)
  session_scopes=_resolve_sqlite_session_scopes(conn)
  bound_sessions=set()
  if session_table:
   for row in conn.execute(f"SELECT * FROM {session_table} ORDER BY rowid ASC").fetchall():
    session_id=_row_session_id(dict(row),allow_id=True)
    if session_id: bound_sessions.add(session_id)
  rows=[]
  for table in ("tool_events","messages"):
   if table not in tables: continue
   rows.extend(dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid ASC").fetchall())
  if prefix_limit is not None: rows=rows[:prefix_limit]
  rows=[row for row in rows if _row_session_id(row) in bound_sessions]
  visible=[]
  for raw in rows:
   row=dict(raw)
   for key in ("content","agentMeta","metadata"):
    if isinstance(row.get(key),str):
     try: row[key]=json.loads(row[key])
     except json.JSONDecodeError: pass
   row=_bind_sqlite_session_scope(row,session_scopes)
   session_id=_row_session_id(row)
   if session_id: row["session_id"]=session_id
   visible.append(row)
  if blind: visible=_scrub_blind_rows(visible)
 output_path.write_text("".join(json.dumps(row,ensure_ascii=False,sort_keys=True)+"\n" for row in visible))
 os.chmod(output_path,0o600)
 return output_path

def _run_isolated_rsi_cycles(input_path: Path | None, demo_rows: Sequence[Mapping[str, Any]], *, prefix_limit: int | None, outcomes: Sequence[Mapping[str, Any]] = (), blind: bool = False) -> dict[str, Any]:
 from rsi_control.host_manifest import bootstrap_host_manifest
 from rsi_control.privacy_guard import PrivacyGuard
 from rsi_warehouse import RSIWarehouse
 from rsi_evolution import runner
 with isolated_runtime_env() as env:
  if input_path and input_path.suffix.lower() in {".sqlite", ".sqlite3", ".db"}:
   if prefix_limit is not None or blind:
    iso_src=_materialize_visible_sqlite_rows(input_path,prefix_limit=prefix_limit,blind=blind,output_path=env.root / "cindy-isolated.jsonl")
   else:
    iso_src=_copy_private(input_path, env.root / f"cindy-isolated{input_path.suffix.lower()}")
  else:
   rows=list(demo_rows) if input_path is None else [json.loads(x) for x in input_path.read_text().splitlines() if x.strip()]
   if prefix_limit is not None: rows=rows[:prefix_limit]
   if blind: rows=_scrub_blind_rows(rows)
   if outcomes and not blind:
    def _row_call_id(row):
     return str(row.get("toolUseId") or row.get("call_id") or (row.get("content",{}).get("toolUseId") if isinstance(row.get("content"),Mapping) else "") or "")
    overlays={(str(x.get("sessionId")),_row_call_id(x)):x for x in outcomes}
    for row in rows:
     key=(str(row.get("sessionId")),_row_call_id(row))
     if key in overlays:
      row=dict(row); meta=dict(row.get("agentMeta") or {}); meta["agentTaskStatus"]=overlays[key].get("agentTaskStatus", overlays[key].get("status", meta.get("agentTaskStatus"))); row["agentMeta"]=meta
    rows.extend(x for x in outcomes if any(str(x.get("sessionId")) == str(r.get("sessionId")) and _row_call_id(x) == _row_call_id(r) for r in rows))
   iso_src=env.root / "cindy-isolated.jsonl"; iso_src.write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows)); os.chmod(iso_src,0o600)
  sources={kind:{"enabled":kind=="cindy_session","paths":[str(iso_src)] if kind=="cindy_session" else [],"max_files_per_run":1 if kind=="cindy_session" else 0} for kind in ("pi_session","cindy_session","copilot_cli_session","claude_code_session","codex_session","info_flow_event","falcon_jev")}
  manifest=bootstrap_host_manifest(host_role="primary",device_id="dispatch-isolated",runtime_root=Path(__file__).resolve().parents[3],state_root=env.state_root,allowed_delivery_repos={},sources=sources)
  called=["bootstrap_host_manifest"]
  with RSIWarehouse(manifest.warehouse_path,promotion_verifier=PrivacyGuard().verify_promotion_proof) as wh:
   cycles={}; packets={}
   for mode in ("fast-heal","daily","weekly"):
    packet=runner._run(manifest,mode,max_files=1,max_items=10,precheck=False); packets[mode]=packet
    called += ["CindyCollectorAdapter.collect","RSIWarehouse.ingest",f"runner._run[{mode}]"]
    cycles[mode]={"recommended_action":packet["recommended_action"],"actionable_count":packet["actionable_count"],"candidate_evidence":packet["candidate_evidence"],"adapter_mode":packet.get("cycle_artifact",{}).get("adapter_mode","deterministic_packet_only"),"blocked_reasons":packet.get("source_diagnostics",{}).get("blocked_reasons",[])}
  coverage=packets["fast-heal"]["source_coverage"].get("cindy_session",{})
  before=_measure_legacy_collector_baseline(iso_src)
  if input_path is not None and input_path.suffix.lower() in {".db",".sqlite",".sqlite3"} and (coverage.get("status") not in {"ok","enabled"} or coverage.get("files_processed",0) < 1): raise ValueError("isolated cindy collection failed or source unavailable")
  if any(c["candidate_evidence"] for c in cycles.values()):
   called.append("EvidenceBridge.process")
  if any(p.get("scorerResult") is not None for p in packets.values()):
   called.append("RSIEvalEngine.run_l2_scorers")
  not_reached=[x for x in ("EvidenceBridge.process","RSIEvalEngine.run_l2_scorers","RSIEvalEngine.promote_draft") if x not in called]
  return {"cindy_coverage":coverage,"cycles":cycles,"packets":packets,"apis_called":called,"apis_not_reached":not_reached,"why_not_reached":"attribution_not_confirmed_or_no_verified_evidence_bundle","before_legacy":before}
def _measure_legacy_collector_baseline(iso_src: Path) -> dict[str, Any]:
 parsed=skipped=0
 if iso_src.suffix.lower() not in {".db",".sqlite",".sqlite3"}:
  for line in iso_src.read_text().splitlines():
   row=json.loads(line)
   if any(k in row for k in ("tool_name","name","tool")): parsed+=1
   content=_decode_json_mapping(row.get("content"))
   if row.get("role")=="tool_use" and content.get("toolName"): skipped+=1
 else:
  from rsi_warehouse.collectors.base import open_readonly_sqlite
  with closing(open_readonly_sqlite(iso_src)) as conn:
   tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
   for table in ("tool_events","events","tool_calls"):
    if table in tables: parsed += conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
   if "messages" in tables: skipped=conn.execute("SELECT COUNT(*) FROM messages WHERE role='tool_use'").fetchone()[0]
 return {"comparator_scope":"bounded_legacy_collector_parser_on_same_isolated_input","tool_events_ingested":parsed,"nested_cindy_tool_events_skipped_by_legacy":skipped,"top_level_tool_name_rows":parsed,"nested_cindy_tool_events":skipped,"l1_split_required":None,"l2_diagnoses":None,"l3_alternative_slices":None,"dispatch_diagnostics_legacy_status":"not_implemented_in_legacy"}

def _evaluate_same_domain_l2(events, l1_results, l2, l3, cycles):
 from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
 from rsi_eval.eval_engine import RSIEvalEngine
 from rsi_evolution.runner import _CANDIDATE_ADMISSION_SCORER
 from rsi_warehouse.models import EvidenceDraft, EvidenceRef, SessionDossierDraft, SessionKey
 diagnosed_refs={str(x.get("call_ref")) for x in l2.get("diagnoses",())}
 diagnosed=[(event,result) for event,result in zip(events,l1_results) if result.get("call_ref") in diagnosed_refs]
 domains={}
 for pair in diagnosed: domains.setdefault((pair[0].privacy_tier,pair[0].scope_id),[]).append(pair)
 summaries=[]; evaluations=[]; called=list(cycles["apis_called"])
 guard=PrivacyGuard(); engine=RSIEvalEngine(privacy_guard=guard)
 for (privacy_tier,scope_id), pairs in sorted(domains.items()):
  ordered=sorted(pairs,key=lambda pair:(pair[0].timestamp_utc_ms,pair[0].source_ordinal,pair[0].call_id))
  domain_diagnoses=ordered
  anchor=ordered[0][0]
  session_hash=hashlib.sha256(anchor.session_id.encode("utf-8")).hexdigest()[:16]
  external_session_id=f"sess-{session_hash}"
  observation_id="obs-"+hashlib.sha256(f"{privacy_tier}:{scope_id}:{anchor.session_id}".encode("utf-8")).hexdigest()[:20]
  sanitized={
   "domain":{"privacy_tier":privacy_tier,"scope_id":scope_id},
   "dispatches":[{"call_ref":result["call_ref"],"verdict":result["verdict"],"outcome_status":result["outcome_status"],"planes":result["evidence_signals"]["planes"],"risk_dimensions":result["risk_dimensions"]} for _,result in ordered],
  }
  raw_bytes=json.dumps(sanitized,sort_keys=True,separators=(",",":")).encode("utf-8")
  pointer_hash=hashlib.sha256(raw_bytes).hexdigest()
  pointer_uri=f"rsi-source://dispatch-isolated/cindy_session/{observation_id}"
  pointer=EvidenceRef(kind="observation",ref_id=f"ref-{observation_id}",source_generation_id=f"dispatch-{session_hash}",content_sha256=pointer_hash,pointer_uri=pointer_uri,byte_start=0,byte_end=len(raw_bytes),captured_at_utc_ms=max((event.timestamp_utc_ms for event,_ in ordered),default=0))
  resolver=InMemoryEvidenceResolver(device_id="dispatch-isolated",privacy_tier=privacy_tier,scope_id=scope_id)
  resolver.register(pointer_uri,raw_bytes,device_id="dispatch-isolated",privacy_tier=privacy_tier,scope_id=scope_id)
  total_calls=len(ordered); error_calls=sum(result.get("outcome_status")=="failed" for event,result in ordered)
  intent="dispatch diagnostic summary for "+", ".join(sorted({plane for _,result in ordered for plane in result["evidence_signals"]["planes"]}))+"; evidence supports "+", ".join(sorted({result["verdict"] for _,result in ordered}))
  tool_summary=_DispatchToolSummary(total_calls=total_calls,error_calls=error_calls,retry_loop_count=0)
  dossier=SessionDossierDraft(dossier_id=f"dossier-{observation_id}",session_key=SessionKey(device_id="dispatch-isolated",agent_host="cindy",external_session_id=external_session_id),privacy_tier=privacy_tier,scope_id=scope_id,user_intent=intent,tool_summary=tool_summary,skill_exposures=(),raw_pointers=(pointer,),observation_ids=(observation_id,))
  draft=EvidenceDraft(draft_id=f"draft-{observation_id}",eval_kind="candidate_admission",device_id="dispatch-isolated",privacy_tier=privacy_tier,scope_id=scope_id,source_observation_ids=(observation_id,),assembled_at_utc_ms=max((event.timestamp_utc_ms for event,_ in ordered),default=0),dossier=dossier,user_intent=intent,tool_events=(),skill_versions=(),artifacts={"diff":None,"verifyOutput":json.dumps(l3.get("replay_verification",{}),sort_keys=True),"rawPointers":[pointer.to_wire_dict()]})
  bundle=engine.promote_draft(draft,evidence_resolver=resolver,bundle_id=f"bundle-{observation_id}")
  called.append("RSIEvalEngine.promote_draft")
  report=engine.run_l2_scorers(bundle,scorer_specs=[_CANDIDATE_ADMISSION_SCORER])
  called.append("RSIEvalEngine.run_l2_scorers")
  summaries.append({"bundle_id":bundle.bundle_id,"privacy_tier":bundle.privacy_tier,"scope_id":bundle.scope_id,"zero_pii_verified":bundle.zero_pii_verified,"evidence_complete":bundle.evidence_complete,"scorable":bundle.scorable,"raw_pointer_sha256":pointer_hash,"skill_exposures_count":len(bundle.dossier.skill_exposures) if bundle.dossier else 0})
  for result in report.scorer_results:
   evaluations.append({"scorer_slug":result.scorer_slug,"verdict":result.verdict,"score":result.score,"passing_score":result.passing_score,"passed":result.passed,"label":result.label,"rationale":result.rationale,"evaluated_at_utc_ms":result.evaluated_at_utc_ms,"scorer_target":"same_domain_dispatch_evidence_bundle","denominator":1,"evaluated_count":1,"misses":0 if result.passed else 1,"diagnoses_covered":len(domain_diagnoses),"limitations":["deterministic_admission_check_only_not_diagnosis_correctness","no_external_llm_judge_invoked","zero_skill_exposures_in_dispatch_only_input"]})
 l2["evidence_bundles"]=summaries; l2["l2_scorer_evaluations"]=evaluations
 l2["warehouse_skill_bridge_status"]={"status":"source_observation_missing" if not any(cycles["cycles"][mode].get("candidate_evidence") for mode in cycles["cycles"]) else "attribution_not_confirmed","promoted":False}
 l2["requested_vs_actual_models"]=[{"call_ref":result.get("call_ref"),"requested_model":event.requested_model or "unknown","actual_model":event.actual_model or "unknown"} for event,result in zip(events,l1_results)]
 l2["risk_evolution"]=[{"timestamp_utc_ms":event.timestamp_utc_ms,"call_ref":result.get("call_ref"),"verdict":result.get("verdict"),"steered":result.get("updated_by_steer"),"outcome":result.get("outcome_status"),"planes":result.get("evidence_signals",{}).get("planes",[])} for event,result in zip(events,l1_results)]
 l2["apis_called"]=list(dict.fromkeys(called))
 required=("EvidenceBridge.process","RSIEvalEngine.promote_draft","RSIEvalEngine.run_l2_scorers")
 l2["apis_not_reached"]=[api for api in required if api not in l2["apis_called"]]
 l2["why_not_reached"]="warehouse skill attribution is not confirmed; dispatch bundle scoring used sanitized same-domain evidence"
 l2["admission_score_scope"]="evidence_bundle_completeness_only_not_diagnosis_correctness"
 return l2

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

def _audit_report_privacy(report):
 from rsi_control.privacy_guard import PrivacyGuard
 serialized=json.dumps(report,ensure_ascii=False)
 if not PrivacyGuard().audit_payload(report).ok or re.search(r"/" + "(?:Users|home)" + r"/|warehouse" + r"\.db|rsi-handoffs" + r"\.json",serialized,re.I):
  raise ValueError("privacy audit failed")

def _render_summary(report):
 _audit_report_privacy(report)
 after=report["after_new"]; cycles=after.get("warehouse_cycles",{})
 before=report.get("before_legacy",{}); l1_count=sum(x.get("verdict")=="split_required" for x in after.get("l1",[])); l2_count=len(after.get("l2",{}).get("diagnoses",[])); l3_count=len(after.get("l3",{}).get("alternative_slices",[]))
 lines=["# Dispatch Diagnostics","","## Overview",f"- runtime_version: `{report.get('runtime_version','unknown')}`",f"- input_fingerprint: `{report.get('input_fingerprint','redacted')}`","- preflight: isolated HOME, single Cindy source, private 0600 artifacts","","## Before vs After","","| Metric | Before (Legacy) | After (New) |","|---|---:|---:|"]
 for k,b,a in (("tool_events_ingested",before.get("tool_events_ingested"),after.get("warehouse_coverage",{}).get("tool_events_ingested",0)),("l1_split_required",before.get("l1_split_required"),l1_count),("l2_diagnoses",before.get("l2_diagnoses"),l2_count),("l3_alternative_slices",before.get("l3_alternative_slices"),l3_count)): lines.append(f"| {k} | {('N/A (not implemented in legacy)' if b is None else b)} | {a} |")
 lines += ["","## Real RSI Warehouse Cycles","","| Cycle | Action | Actionable | Adapter |","|---|---|---:|---|"]
 for mode,c in cycles.items(): lines.append(f"| {mode} | {c.get('recommended_action')} | {c.get('actionable_count',0)} | {c.get('adapter_mode')} |")
 lines += ["","## Per-Dispatch L1 Table","","| Call | Verdict | Planes | Outcome | Steered |","|---|---|---|---|---|"]
 for x in after.get("l1",[]): lines.append(f"| `{x.get('call_ref')}` | {x.get('verdict')} | {', '.join(x.get('evidence_signals',{}).get('planes',[]))} | {x.get('outcome_status')} | {x.get('updated_by_steer')} |")
 l2=after.get("l2",{}); l3=after.get("l3",{}); lines += ["","## L2 Bounded Attribution",f"- explicit_links: {len(l2.get('explicit_links',[]))}",f"- same_scope_inferences: {len(l2.get('same_scope_inferences',[]))}",f"- missing_evidence: {sum(len(x.get('missing_evidence',[])) for x in l2.get('diagnoses',[]))}","","## L3 Recovery","- Programmatic rules and alternative slices are deterministic; Explorer slices are included when available.",f"- replay: `{json.dumps(l3.get('replay_verification',{}),ensure_ascii=False)}`","- Controlled Recovery Simulation: **not_real_benefit** (in-memory only).",f"- APIs called: `{', '.join(after.get('l2',{}).get('apis_called',[]))}`",f"- APIs not reached: `{', '.join(after.get('l2',{}).get('apis_not_reached',[]))}`"]
 return "\n".join(lines)+"\n"

def run_cli(argv=None):
 return _run_cli(argv)

def main(argv=None):
 try:
  report=_run_cli(argv)
  if isinstance(report, Mapping) and argv is None:
   print(json.dumps(report,ensure_ascii=False,indent=2))
  return 0
 except SystemExit as exc:
  if exc.code not in (0,None): print(f"dispatch_diagnostics_error:SystemExit",file=__import__('sys').stderr)
  return int(exc.code or 0)
 except (OSError,ValueError,TypeError,json.JSONDecodeError,DatabaseError) as exc:
  print(f"dispatch_diagnostics_error:{type(exc).__name__}",file=__import__('sys').stderr); return 1

def _run_cli(argv=None):
 ap=argparse.ArgumentParser(); ap.add_argument("--input"); ap.add_argument("--outcomes-json"); ap.add_argument("--prefix-limit",type=int); ap.add_argument("--json-out"); ap.add_argument("--summary-out"); ap.add_argument("--json",action="store_true"); ap.add_argument("--blind",action="store_true"); a=ap.parse_args(argv)
 if a.prefix_limit is not None and a.prefix_limit < 1: raise ValueError("prefix-limit must be positive")
 output_paths=[x for x in (a.json_out,a.summary_out) if x]
 for x in output_paths: _validate_path(x,is_output=True)
 if a.input: validate_isolated_input({"enabled":True,"paths":[a.input],"max_files_per_run":1},output_paths=output_paths)
 outcomes=[]
 if a.outcomes_json:
  op=_validate_path(a.outcomes_json)
  if op.suffix.lower() != ".json": raise ValueError("outcomes-json must be JSON")
  outcomes=json.loads(op.read_text());
  if not isinstance(outcomes,list): raise ValueError("outcomes-json must be a list")
 if a.input and Path(a.input).suffix.lower() in {".db",".sqlite",".sqlite3"}: _require_sqlite_sessions_table(Path(a.input))
 events=extract_cindy_dispatch_records(a.input,outcomes=[] if a.blind else outcomes,row_limit=a.prefix_limit,blind=a.blind) if a.input else _demo()
 l1=screen_l1_point_in_time(events,cutoff_index=a.prefix_limit,blind_to_outcomes=a.blind)
 cycles=_run_isolated_rsi_cycles(Path(a.input) if a.input else None,_demo_rows(),prefix_limit=a.prefix_limit,outcomes=outcomes,blind=a.blind)
 if a.input and events and cycles["cindy_coverage"].get("tool_events_ingested",0)<1:
  reason="missing sessions table or session binding" if Path(a.input).suffix.lower() in {".db",".sqlite",".sqlite3"} else "missing session binding"
  raise ValueError(f"zero tool_events_ingested for parsed dispatch events: {reason}")
 l2=analyze_l2_attribution(events,l1,warehouse_run=cycles); l2["apis_called"]=cycles["apis_called"]; l2["apis_not_reached"]=cycles["apis_not_reached"]; l2["why_not_reached"]=cycles["why_not_reached"]; l2["warehouse_cycles"]=cycles["cycles"]; l2["warehouse_skill_bridge_status"]={"status":"source_observation_missing" if not any(cycles["cycles"][mode].get("candidate_evidence") for mode in cycles["cycles"]) else "attribution_not_confirmed","promoted":False}
 from .dispatch_planner import build_l3_recommendations
 l3=build_l3_recommendations(l1,l2,events)
 if events and l2["diagnoses"]: l2=_evaluate_same_domain_l2(events,l1,l2,l3,cycles); l2["warehouse_cycles"]=cycles["cycles"]
 coverage=cycles["cindy_coverage"]; report={"runtime_version":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),"input_fingerprint":hashlib.sha256(json.dumps([e.to_dict() for e in events],sort_keys=True).encode()).hexdigest(),"before_legacy":cycles["before_legacy"],"after_new":{"events":[e.to_dict() for e in events],"l1":l1,"l2":l2,"l3":l3,"warehouse_coverage":coverage,"warehouse_cycles":cycles["cycles"]},"preflight":{"isolated_home":True,"enabled_collectors":["cindy_session"],"files_discovered":coverage.get("files_discovered",0),"files_processed":coverage.get("files_processed",0),"rejected_misconfigs":[]}}
 _audit_report_privacy(report)
 if a.json_out: _atomic_write(Path(a.json_out),json.dumps(report,ensure_ascii=False,indent=2))
 if a.summary_out: _atomic_write(Path(a.summary_out),_render_summary(report))
 if a.json: print(json.dumps(report,ensure_ascii=False,indent=2))
 return report

if __name__=="__main__": raise SystemExit(main())
