"""Computed, deterministic L3 recovery planning."""
from __future__ import annotations
from collections import defaultdict, deque
from typing import Any, Mapping, Sequence
from .dispatch_diagnostics import DispatchEvent, screen_l1_point_in_time

def _run_controlled_recovery_simulation(slices):
 scope="controlled_in_memory_simulation_not_real_benefit"
 if not slices:
  return {"slices_tested":0,"has_remote_interrupt_case":False,"local_slices_completed_under_remote_interrupt":0,"local_work_completed_under_remote_interrupt":False,"duplicate_writes_on_replay":0,"duplicate_keys_skipped_on_replay":0,"total_unique_written":0,"total_writes_executed":0,"untested_reason":"no_slices_to_simulate","simulation_scope":scope}
 items={}
 for s in slices:
  sid=s["slice_id"]; pairs=[(surface,key) for surface in s.get("owned_write_surfaces",()) for key in s.get("covered_clause_keys",())]
  if s.get("owned_write_surfaces") and len(s.get("covered_clause_keys",()))<2:
   pairs=[(s["owned_write_surfaces"][0],f"{sid}:w0"),(s["owned_write_surfaces"][0],f"{sid}:w1")]
  items[sid]=pairs
 completed=set(); interrupted=[]; committed=set(); write_log=[]
 waves,cycle=_waves(slices)
 by_id={s["slice_id"]:s for s in slices}
 for wave in waves:
  for sid in wave:
   s=by_id[sid]
   if not set(s.get("depends_on",()))<=completed: continue
   vals=items[sid]
   if s.get("slice_kind") in {"remote","batch"}:
    for item in vals[:max(1,len(vals)//2)]: committed.add(item); write_log.append(item)
    interrupted.append(sid)
   else:
    for item in vals: committed.add(item); write_log.append(item)
    completed.add(sid)
 pass_one_completed=set(completed)
 skipped=duplicates=0
 for wave in waves:
  for sid in wave:
   if sid in completed and sid not in interrupted: continue
   s=by_id[sid]; idem=bool(isinstance(s.get("checkpoint_strategy"),str) and any(x in s["checkpoint_strategy"].lower() for x in ("idempotent","checkpoint","replay")))
   if not set(s.get("depends_on",()))<=completed: continue
   for item in items[sid]:
    if item in committed and idem: skipped+=1
    elif item in committed: committed.add(item); write_log.append(item); duplicates+=1
    else: committed.add(item); write_log.append(item)
   completed.add(sid)
 local=sum(1 for sid in pass_one_completed if by_id[sid].get("slice_kind") in {"local","code"} and sid not in interrupted)
 return {"slices_tested":len(slices),"has_remote_interrupt_case":bool(interrupted),"local_slices_completed_under_remote_interrupt":local,"local_work_completed_under_remote_interrupt":local>0,"duplicate_writes_on_replay":duplicates,"duplicate_keys_skipped_on_replay":skipped,"total_unique_written":len(committed),"total_writes_executed":len(write_log),"untested_reason":None if interrupted else "no_remote_or_batch_slice_to_interrupt","simulation_scope":scope}
def _waves(slices):
 remaining={s["slice_id"]:s for s in slices}; done=set(); waves=[]
 while remaining:
  wave=[s for s in remaining.values() if set(s.get("depends_on",()))<=done]
  if not wave: return waves,True
  waves.append([s["slice_id"] for s in wave]); done.update(x["slice_id"] for x in wave)
  for x in wave: remaining.pop(x["slice_id"])
 return waves,False
def verify_l3_plan(slices, expected_clause_keys, *, expected_responsibilities=(), original_l1=()):
 owners=defaultdict(list); clause_plane_owners=defaultdict(list); covered_responsibilities=set()
 explicit_legacy_collisions=defaultdict(list)
 for s in slices:
  covered=set(s.get("covered_responsibilities",()))
  covered_responsibilities.update(covered)
  for ck in s.get("covered_clause_keys", ()):
   owners[ck].append(s["slice_id"])
   for plane in s.get("planes",()):
    clause_plane_owners[(ck,plane)].append(s["slice_id"])
  if not covered:
   for ck in s.get("covered_clause_keys",()):
    explicit_legacy_collisions[ck].append(s["slice_id"])
 waves,cycle=_waves(slices)
 collisions=0
 for wave in waves:
  for i,a in enumerate(wave):
   for b in wave[i+1:]:
    sa=next(x for x in slices if x["slice_id"]==a); sb=next(x for x in slices if x["slice_id"]==b)
    same_scope=(sa.get("privacy_tier"),sa.get("scope_id"),sa.get("session_id"))==(sb.get("privacy_tier"),sb.get("scope_id"),sb.get("session_id"))
    collisions += bool(same_scope and set(sa.get("owned_write_surfaces",())) & set(sb.get("owned_write_surfaces",())))
 replacement=[DispatchEvent(s["slice_id"],s.get("session_id","replacement"),i,planes=tuple(s.get("planes",())),write_surfaces=tuple(s.get("owned_write_surfaces",())),privacy_tier=s.get("privacy_tier","work"),scope_id=s.get("scope_id","work_quarantine")) for i,s in enumerate(slices)]
 replay=screen_l1_point_in_time(replacement)
 duplicate_clause_owners={}
 for ck in set(owners):
  overlap=set()
  overlap.update(*(set(ids) for (key,_),ids in clause_plane_owners.items() if key==ck and len(set(ids))>1),set())
  if len(set(explicit_legacy_collisions.get(ck,())))>1: overlap.update(explicit_legacy_collisions[ck])
  if overlap: duplicate_clause_owners[ck]=sorted(overlap)
 original_risks=sorted({risk for item in original_l1 for risk in item.get("risk_dimensions",())})
 replacement_risks=sorted({risk for item in replay for risk in item.get("risk_dimensions",())})
 comparison={"original_risks":original_risks,"replacement_risks":replacement_risks,"risks_removed":sorted(set(original_risks)-set(replacement_risks)),"risks_remaining":sorted(set(original_risks)&set(replacement_risks)),"new_risks_introduced":sorted(set(replacement_risks)-set(original_risks))}
 return {"missing_clauses":sorted(set(expected_clause_keys)-set(owners)),"missing_responsibilities":sorted(set(expected_responsibilities)-covered_responsibilities),"duplicate_clauses":duplicate_clause_owners,"explorer_write_violations":[s["slice_id"] for s in slices if s.get("role")=="explorer" and bool(s.get("owned_write_surfaces"))],"has_cycle":cycle,"topological_waves":waves,"unordered_shared_write_collisions":collisions,"replacement_split_triggers":sum(x["verdict"]=="split_required" for x in replay),"all_stateful_slices_checkpointed":all(bool(x.get("checkpoint_strategy")) for x in slices),"risk_comparison":comparison}

def build_l3_recommendations(l1_results,l2_results,events):
 from .dispatch_diagnostics import PRIMARY, _SURF
 slices=[]; rules=set(); expected=set(); expected_responsibilities=set()
 for r in l1_results:
  if r.get("verdict") != "split_required": continue
  e=next((x for x in events if (x.privacy_tier,x.scope_id,x.session_id,x.call_id)==(r.get("privacy_tier",x.privacy_tier),r.get("scope_id",x.scope_id),r.get("session_id"),r.get("call_id"))),None)
  if not e: continue
  dispatch_slices=[]
  facets=r.get("clause_facets") or e.clause_facets or ({"index":0,"planes":e.planes,"write_surfaces":e.write_surfaces},); expected.update(f"{r['call_ref']}:{f['index']}" for f in facets)
  expected_responsibilities.update(f"{r['call_ref']}:{f['index']}:{plane}" for f in facets for plane in f.get("planes",()) if plane in PRIMARY)
  groups=[("explorer","explorer",{"external_read_research"},(),"no-write"),("remote","writer",{"remote_state_write","remote_schema_or_view"},{"remote_records","remote_views_schema"},"idempotent read-before-write checkpoint"),("batch","writer",{"batch_sync_or_import"},{"sync_pipeline"},"dry-run and replay-idempotent import"),("local","writer",{"local_automation_infra"},{"patrol_automation"},"local completion receipt"),("tooling","writer",{"local_cli_or_tooling","local_config_or_mapping","docs_and_guides","verification_or_e2e"},{"cli_tooling","local_mapping_cfg","documentation"},"interface checkpoint"),("code","writer",{"code_module_and_tests"},{"code_module"},"test/build checkpoint")]
  for name,role,wanted,surfaces,checkpoint in groups:
   matched=[f for f in facets if set(f.get("planes",()))&wanted]
   idx=[f"{r['call_ref']}:{f['index']}" for f in matched]
   if not idx: continue
   matched_planes=[set(f.get("planes",()))&wanted for f in matched]
   sid=f"{r['call_ref']}-{name}"
   if name=="explorer" or name=="local": deps=[]
   elif name=="remote": deps=[x["slice_id"] for x in dispatch_slices if x["slice_kind"]=="explorer"]
   elif name=="batch": deps=[x["slice_id"] for x in dispatch_slices if x["slice_kind"] in {"explorer","remote"}]
   elif name=="tooling": deps=[x["slice_id"] for x in dispatch_slices if x["slice_kind"] in {"explorer","remote","batch","local"}]
   elif name=="code": deps=[x["slice_id"] for x in dispatch_slices if x["slice_kind"] in {"explorer","remote","batch"}]
   actual_surfaces=set()
   for f,planes in zip(matched,matched_planes):
    actual_surfaces.update({_SURF[p] for p in planes if p in _SURF} & set(f.get("write_surfaces",())))
   if name=="explorer": owned=[]
   else: owned=sorted(actual_surfaces)
   handled=sorted({f"{r['call_ref']}:{f['index']}:{plane}" for f,planes in zip(matched,matched_planes) for plane in planes if plane in PRIMARY})
   s={"slice_id":sid,"slice_kind":name,"role":role,"privacy_tier":e.privacy_tier,"scope_id":e.scope_id,"session_id":e.session_id,"planes":(["external_read_research"] if name=="explorer" else sorted(set().union(*matched_planes))),"owned_write_surfaces":owned,"depends_on":sorted(set(deps)),"checkpoint_strategy":("no-write" if name=="explorer" else checkpoint),"retry_policy":"bounded retry with exception handling","independent_acceptance":True,"covered_clause_indices":sorted(idx),"covered_clause_keys":sorted(idx),"covered_responsibilities":handled}; slices.append(s); dispatch_slices.append(s)
  rules.add("separate stateful workstreams with checkpoints")
 last_owner_by_surface={}
 for s in slices:
  for surface in s["owned_write_surfaces"]:
   owner_key=(s["privacy_tier"],s["scope_id"],s["session_id"],surface)
   if owner_key in last_owner_by_surface: s["depends_on"]=sorted(set(s["depends_on"])|{last_owner_by_surface[owner_key]})
   last_owner_by_surface[owner_key]=s["slice_id"]
 replay=verify_l3_plan(slices,expected,expected_responsibilities=expected_responsibilities,original_l1=l1_results)
 return {"dispatch_point_rules":sorted(rules),"alternative_slices":slices,"replay_verification":replay,"controlled_simulation":_run_controlled_recovery_simulation(slices),"external_model_invoked":False,"l3_mode":"deterministic_programmatic_only"}
__all__=["build_l3_recommendations","verify_l3_plan","_run_controlled_recovery_simulation"]
