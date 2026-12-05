# Positive discussion distillation

Run `scripts/howto_flow.py --distill '<text_or_json>' --json` or `scripts/howto_map_sink.py --positive-discussion '<text_or_json>' --json`. `--positive-discussion` also modifies `--sink-triage`; legacy anomaly routing remains unchanged. Use `--offline` or `--mock-jev-json '{"tier":"tier_2_existing_skill_drawer"}'` for deterministic replay.

Candidate JSON accepts `rule_summary`, `id` / `instinct_id`, `scope` (`session`, `repo`, or cross-repo), `repo`, `domain_hint`, `evidence_refs`, `recurrence_count`, and optional `capability_gap`. Inputs must be compact role-abstracted summaries, NEVER private transcripts. Zero-PII validation precedes any Falcon call.

- `tier_0_none`: complete generic advice (blind obviousness) or session-only context; discard without a model call.
- `tier_1_repo_agents_or_test`: explicit single-repo invariants; `<repo>/AGENTS.md` or repo test.
- `tier_2_existing_skill_drawer`: default reusable method; lexical query overlap selects a canonical skill and its `references/*.md` drawer.
- `tier_3_new_skill_or_shared`: nomination only; `overlap_score < 0.35` AND (`recurrence_count >= 2` or an available matching radar gap). Otherwise downgrade to tier 2 and report the reason. Owner approval still precedes creation or sinking.

Falcon Jev (`microsoft-decision-1`) uses `http://127.0.0.1:19823/v1/chat/completions` with a 1.5s bounded timeout; unavailable/invalid answers fall back to Layer 0. The model nominates, Python guards decide. Source authentication reuses `jev_client.py` (`FALCON_SOURCE_KEY` or local Falcon source keys); unit tests never call Falcon unless `GTT_JEV_LIVE=1`.

Read `capability-radar/v1` strictly read-only from `~/.local/state/workflow-hub/capability-radar.json`, `WORKFLOW_HUB_CAPABILITY_RADAR_PATH`, or `--radar-json <path>`. Matching `topic_join_matrix` gap/workflow-only rows or `bare_chat_gaps.hotspots[].orthogonal_candidate_signal` can confirm gaps. Missing/invalid snapshots and any unknown/unavailable collection cannot confirm a gap. NEVER coerce `count: null` to zero. Output distinguishes `radar_status: ok | degraded_unavailable | missing`.

`distillation_card` exposes `instinct_id`, `tier`, and exactly three display lines: `line1_rule` (规则/能力), `line2_evidence` (来源证据), `line3_target` (建议落点). Approved rules use `skill_contract.py sink-rule --kind mental-model --skill <canonical-skill> --fact '<rule>'`: incremental ADD, preserved CLI/path/redline values, Zero-PII, and automatic L0-to-L1 budget routing.
