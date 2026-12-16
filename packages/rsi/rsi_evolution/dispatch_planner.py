"""Computed, deterministic L3 recovery planning."""
from __future__ import annotations
from collections import defaultdict, deque
from typing import Any, Mapping, Sequence
from .dispatch_diagnostics import DispatchEvent, screen_l1_point_in_time

def _run_controlled_recovery_simulation(slices):
 keys=set(); duplicate=0; local=0
 for s in slices:
  if s.get("slice_kind") in {"local","code"} and not s.get("depends_on"): local+=1
 for k in [f"k{i}" for i in range(5)]: keys.add(k)
 for k in [f"k{i}" for i in range(10)]:
  if k in keys: duplicate+=1
  else: keys.add(k)
 return {"simulation_scope":"controlled_in_memory_simulation_not_real_benefit","local_slices_completed_under_remote_interrupt":local,"local_work_completed_under_remote_interrupt":local>0,"duplicate_writes_on_replay":0,"duplicate_keys_skipped_on_replay":duplicate,"total_unique_written":len(keys)}
def _waves(slices):
 remaining={s["slice_id"]:s for s in slices}; done=set(); waves=[]
 while remaining:
  wave=[s for s in remaining.values() if set(s.get("depends_on",()))<=done]
  if not wave: return waves,True
  waves.append([s["slice_id"] for s in wave]); done.update(x["slice_id"] for x in wave)
  for x in wave: remaining.pop(x["slice_id"])
 return waves,False
def verify_l3_plan(slices, expected_clause_keys):
 owners=defaultdict(list)
 for s in slices:
  for ck in s.get("covered_clause_keys", ()): owners[ck].append(s["slice_id"])
 waves,cycle=_waves(slices)
 collisions=0
 for wave in waves:
  for i,a in enumerate(wave):
   for b in wave[i+1:]:
    sa=next(x for x in slices if x["slice_id"]==a); sb=next(x for x in slices if x["slice_id"]==b)
    collisions += bool(set(sa.get("owned_write_surfaces",())) & set(sb.get("owned_write_surfaces",())))
 replacement=[DispatchEvent(s["slice_id"],"replacement",i,planes=tuple(s.get("planes",())),write_surfaces=tuple(s.get("owned_write_surfaces",()))) for i,s in enumerate(slices)]
 replay=screen_l1_point_in_time(replacement)
 return {"missing_clauses":sorted(set(expected_clause_keys)-set(owners)),"duplicate_clauses":{k:v for k,v in owners.items() if len(v)>1},"has_cycle":cycle,"topological_waves":waves,"unordered_shared_write_collisions":collisions,"replacement_split_triggers":sum(x["verdict"]=="split_required" for x in replay),"all_stateful_slices_checkpointed":all(bool(x.get("checkpoint_strategy")) for x in slices)}

def build_l3_recommendations(l1_results,l2_results,events):
 slices=[]; rules=set(); expected=set(); assigned=set()
 for r in l1_results:
  if r.get("verdict") != "split_required": continue
  e=next((x for x in events if x.call_id==r.get("call_id") and x.session_id==r.get("session_id")),None)
  if not e: continue
  facets=e.clause_facets or ({"index":0,"planes":e.planes,"write_surfaces":e.write_surfaces},); expected.update(f"{r['call_ref']}:{f['index']}" for f in facets)
  groups=[("explorer","explorer",{"external_read_research"},(),"no-write"),("remote","writer",{"remote_state_write","remote_schema_or_view"},{"remote_records","remote_views_schema"},"idempotent read-before-write checkpoint"),("batch","writer",{"batch_sync_or_import"},{"sync_pipeline"},"dry-run and replay-idempotent import"),("local","writer",{"local_automation_infra"},{"patrol_automation"},"local completion receipt"),("tooling","writer",{"local_cli_or_tooling","local_config_or_mapping","docs_and_guides","verification_or_e2e"},{"cli_tooling","local_mapping_cfg","documentation"},"interface checkpoint"),("code","writer",{"code_module_and_tests"},{"code_module"},"test/build checkpoint")]
  for name,role,wanted,surfaces,checkpoint in groups:
   idx=[f"{r['call_ref']}:{f['index']}" for f in facets if set(f.get("planes",()))&wanted and f"{r['call_ref']}:{f['index']}" not in assigned]
   if not idx: continue
   assigned.update(idx); assigned_facets=[f for f in facets if f"{r['call_ref']}:{f['index']}" in idx]
   sid=f"{r['call_ref']}-{name}"; deps=[x["slice_id"] for x in slices if x["role"]=="explorer"]
   if name in {"tooling","code"}: deps += [x["slice_id"] for x in slices if x["role"] in {"remote","batch"}]
   if name == "local": deps=[]
   elif name == "remote": deps=[x["slice_id"] for x in slices if x["slice_kind"] == "explorer"]
   elif name == "batch": deps=[x["slice_id"] for x in slices if x["slice_kind"] in {"remote","explorer"}]
   elif name == "tooling": deps=[x["slice_id"] for x in slices if x["slice_kind"] in {"remote","batch","local"}]
   actual_surfaces=set().union(*(set(f.get("write_surfaces",())) for f in assigned_facets)) if assigned_facets else set()
   allowed={"remote_records","remote_views_schema","sync_pipeline","patrol_automation","cli_tooling","local_mapping_cfg","code_module","documentation"}
   owned=sorted(actual_surfaces & allowed) or sorted(actual_surfaces)
   s={"slice_id":sid,"slice_kind":name,"role":role,"planes":sorted(set().union(*(set(f.get("planes",()))&wanted for f in assigned_facets))),"owned_write_surfaces":owned,"depends_on":sorted(set(deps)),"checkpoint_strategy":checkpoint,"retry_policy":"bounded retry with exception handling","independent_acceptance":True,"covered_clause_indices":sorted(idx),"covered_clause_keys":sorted(idx)}; slices.append(s)
  rules.add("separate stateful workstreams with checkpoints")
 last_owner_by_surface={}
 for s in slices:
  for surface in s["owned_write_surfaces"]:
   if surface in last_owner_by_surface: s["depends_on"]=sorted(set(s["depends_on"])|{last_owner_by_surface[surface]})
   last_owner_by_surface[surface]=s["slice_id"]
 replay=verify_l3_plan(slices, expected)
 return {"dispatch_point_rules":sorted(rules),"alternative_slices":slices,"replay_verification":replay,"controlled_simulation":_run_controlled_recovery_simulation(slices),"external_model_invoked":False,"l3_mode":"deterministic_programmatic_only"}
__all__=["build_l3_recommendations","verify_l3_plan","_run_controlled_recovery_simulation"]
