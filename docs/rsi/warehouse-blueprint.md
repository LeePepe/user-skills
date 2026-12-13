# RSI v2 独立分层数仓蓝图（Warehouse Blueprint）

> 权威 DDL：`rsi/warehouse/schema.sql`（SQLite 3 + WAL + 每连接强制 `PRAGMA foreign_keys = ON` & `PRAGMA recursive_triggers = ON`）
> 默认生产物理存储位置：`~/.local/state/rsi-v2/warehouse.db`，由本机 `host-manifest.json` 的 `warehouse_path` 绑定（测试/可移植环境可显式覆盖；严禁在代码中硬编码其他本机绝对路径）
> **连接级 PRAGMA 读回契约（Per-Connection PRAGMA Read-Back Contract）**：`PRAGMA foreign_keys = ON` 与 `PRAGMA recursive_triggers = ON` 均属于**每连接设置**（不持久化在 SQLite 库文件头中）。`WarehouseStore` 每次打开已有数据库文件后，**MUST** 立即执行这两条 PRAGMA 并读回 `PRAGMA foreign_keys;` 与 `PRAGMA recursive_triggers;` 断言返回值均为 `1`；否则立即失败拒绝写入。

---

## 1. 第一性原理与解耦边界

RSI v2 数仓服务于自我演进闭环（`Observation -> Candidate -> Verification -> Outcome`），从第一性原理采用 **ODS -> DIM -> DWD -> DWS -> ADS** 五层星型架构：

1. **与 `AIDash` 零耦合**：
   - 独立 SQLite WAL 物理库、独立增量采集水印、独立指标登记表与查询接口（`rsi-dw query`）。
   - 不共享 `AIDash` 表结构、不复用其私有管线或全量重建脚本、不依赖外部看板快照文件。
2. **Honest Grain 与反 OBT 原则**：
   - DWD 层严格拆分为 7 类诚实粒度原子事实表 + `OutcomeLedger` 不可变事件与去重验证表（`fact_outcome_event`、`fact_outcome_verification_exposure`）；不同粒度事实严禁直接多对多拼接，必须先各自聚合后再按一致性维度（DIM）对齐。
3. **不可变文件代次 + 同代追加 vs 轮转/截断判据 + 游标复合外键**：
   - 数百 MB 的原始会话 JSONL/日志留在本地原件存储；ODS 彻底拆分不可变文件代次表 `ods_source_generation`（以首个完整记录/首行直到首个 `\n` 的精确字节指纹 **`first_line_sha256`** + `generation_token` 标识代次，短文件 1KB 追加到 2KB 时首行字节零变化、`first_line_sha256` 100% 稳定不变，仅单调递增 `last_known_size_bytes` 仍属同一代次，截断或轮转才换代；`BEFORE DELETE` 触发器配合 `PRAGMA recursive_triggers = ON` 彻底封死同 `generation_id` 原地 `INSERT OR REPLACE`）与可变采集游标表 `ods_ingest_watermark`（通过复合外键 `(current_generation_id, device_id, source_kind, source_natural_key)` 杜绝源 A 游标指向源 B 代次）；所有 DWD 事实行仅引用不可变 `source_generation_id` + `(byte_offset_start, byte_offset_end)` + `excerpt_sha256`。
4. **严格真实 `INTEGER` UTC 毫秒时间戳（`typeof = 'integer'`）**：
   - 全部时间比较、窗口裁剪与 SCD Type 2 区间判断统一采用 `INTEGER` UTC epoch 毫秒时间戳（`*_utc_ms`），并在全仓关键时间边界列补齐 `typeof(col) = 'integer'` 物理 CHECK（拒绝 `1.5` 等小数亲和性绕过）；日历分桶统一采用 CST（UTC+8）`YYYY-MM-DD` 字符串（`event_date_cst` / `week_start_cst`），并由 `ods_warehouse_clock` 提供确定性 `as_of` 锚点。
5. **Zero-PII、复合外键作用域隔离与跨机只读边界**：
   - 所有跨表分析与视图均携带 `(privacy_tier, scope_id)`，其中 `privacy_tier IN ('work', 'single_repo', 'public')`，`public` 强制固定 `scope_id = 'global_public'`，`single_repo` 与 `work` 强制使用非 `'global_public'` 的隔离作用域标识，防止同名 Skill 在不同仓库互相串扰。
   - `dim_skill_version`、`dim_rule` 与 `dwd_evidence_bundle` 分别声明 `UNIQUE (skill_version_sk / rule_id / evidence_bundle_id, privacy_tier, scope_id)`；`fact_skill_exposure`、`dws_skill_daily`、`fact_scorer_judgement`、`fact_benchmark_trial`、`fact_info_flow_event` 与 **`fact_evolution_outcome`**（含 `baseline_skill_version_sk`、`target_skill_version_sk`、`rule_id`、`evidence_bundle_id` 四条复合外键）全部通过复合外键绑定 `(privacy_tier, scope_id)`（SQLite MATCH SIMPLE 下可空外键为 `NULL` 时自动合法跳过，非空时 100% 封死跨 tier 绑定或向 `public` ADS 泄漏 `work` 哈希/规则/证据）；同时 `fact_outcome_event` 通过触发器保证非空 `evidence_bundle_id` 与父 `fact_evolution_outcome` 同 `(privacy_tier, scope_id)`。
   - **跨机只读边界（Cross-Host Read-Only Isolation）**：双机（`primary` / `auxiliary`）间跨机只读查询与导出**仅暴露源端已分级的 `public` 视图**（即强制 `privacy_tier = 'public' AND scope_id = 'global_public'` 且已通过 `PrivacyGuard` 脱敏）；`work` 与 `single_repo` 的底层表与原件文件严禁跨机暴露或同步。

---

## 2. 权威枚举契约矩阵（100% 对齐 `rsi-spec/v1`）

| 枚举字段 | 权威允许值 | 适用范围 |
|---|---|---|
| `host_role` | `('primary', 'auxiliary')` | `dim_device` |
| `privacy_tier` | `('work', 'single_repo', 'public')` | 全仓 DIM / DWD / DWS / ADS |
| `agent_host` | `('pi', 'cindy', 'copilot_cli', 'claude_code', 'codex')` | `dim_agent_host`, `ods_source_generation`（可为 `NULL`）, `fact_session`, `fact_tool_event`, `fact_skill_exposure` |
| `source_kind` | `('pi_session', 'cindy_session', 'copilot_cli_session', 'claude_code_session', 'codex_session', 'git_snapshot', 'pr_event', 'info_flow_event', 'benchmark_run', 'manual_entry', 'falcon_jev')` | `ods_source_generation`, `ods_ingest_watermark`, `dws_collection_coverage_daily`；仅 `*_session` 必填并严格匹配 `agent_host`，其余 6 类强制 `agent_host IS NULL` |
| `origin_source` | `('fast_sql', 'slow_semantic', 'skillopt_mine', 'info_flow', 'manual')` | `fact_evolution_outcome` |
| `evaluation_state` (8 态) | `('observed', 'confirmed', 'intervened', 'awaiting_exposure', 'preliminary', 'verified', 'inconclusive', 'no_action')` | `fact_evolution_outcome`, `fact_outcome_event`（100% 对齐 `rsi-outcome-ledger.schema.json`） |
| `deployment_state` (7 态) | `('unchanged', 'pr_opened', 'deployed', 'rollback_requested', 'reverted', 'deploy_blocked', 'rollback_blocked')` | `fact_evolution_outcome`, `fact_outcome_event`（100% 对齐 `rsi-outcome-ledger.schema.json`） |
| `target_kind` | `('public_skill', 'private_work_skill', 'repo_agents_md', 'whole_skill_create', 'whole_skill_retire')` | `fact_evolution_outcome`（对齐 `rsi-candidate.schema.json`） |
| `action_scope` | `('in_skill_autonomous', 'create_new_skill', 'retire_whole_skill')` | `fact_evolution_outcome`；`in_skill_autonomous` 物理锁定 `requires_owner = 0`，新建/退役整包物理锁定 `requires_owner = 1` |
| `verdict` | `('scored', 'incomplete_evidence', 'error')` | `fact_scorer_judgement` |
| `version_resolution_status` | `('resolved', 'unknown_historical')` | `fact_skill_exposure` |
| `retention_status` | `('available', 'rotated', 'purged')` | `ods_source_generation` |
| `coverage_status` | `('complete', 'partial', 'missing', 'stale')` | `dws_collection_coverage_daily` |

---

## 3. 分层结构与 Honest Grain 契约表

### 3.1 ODS 层（确定性时钟、试运行策略锁、采集批次、不可变文件代次与可变游标）

| 表名 | 行粒度（Honest Grain） | 主键 / 自然键 | 写入与不可变契约 |
|---|---|---|---|
| `ods_warehouse_clock` | 单行全局参考时钟（`clock_id = 1`） | `PK(clock_id)` | 存放 `as_of_utc_ms` 与 `as_of_date_cst`，作为 ADS 时间窗与覆盖校验的唯一确定性锚点；缺省回退至最新 `status = 'committed'` 的 `ods_ingest_batch.finished_at_utc_ms` |
| `ods_trial_policy` | 单行有效试运行策略锁（`policy_id = 1`） | `PK(policy_id)` | 记录 `trial_status IN ('active','graduated')`、`trial_period_days >= 1`、`auto_merge_enabled`（`active` 态锁定为 `0`）；`fact_evolution_outcome` 触发器采用 fail-closed：缺行或 `auto_merge_enabled = 0` 时一律拒绝 `auto_merge_blocked_by_trial = 0` |
| `ods_ingest_batch` | 1 次采集器执行批次 | `PK(batch_id)` | 批次开始写 `running`，事务成功原子更新为 `committed` 与 `finished_at_utc_ms` |
| `ods_source_generation` | 1 个设备 × 数据源 × 自然键下的 1 个不可变文件代次 | `PK(generation_id)` / `UNIQUE(device_id, source_kind, source_natural_key, first_line_sha256, generation_token)` + `UNIQUE(generation_id, device_id, source_kind, source_natural_key)` | 以首个完整记录/首行直到首个 `\n` 的精确字节指纹 `first_line_sha256` + `generation_token` 标识代次；触发器禁止篡改身份列与 `DELETE`/原地 `INSERT OR REPLACE`，仅允许 `last_known_size_bytes` 单调递增（同代追加）与 `retention_status` 按 `available -> rotated -> purged` 流转；截断必须换代 |
| `ods_ingest_watermark` | 1 个设备 × 数据源 × 自然键的当前采集游标 | `PK(device_id, source_kind, source_natural_key)` + 复合外键 `(current_generation_id, device_id, source_kind, source_natural_key)` | 强约束游标只能指向同一源的 `ods_source_generation`，杜绝跨源指代；记录 `watermark_byte_offset`, `file_mtime_epoch_ms`, `collection_status`, `updated_at_utc_ms` |

### 3.2 DIM 层（一致性维度）

| 表名 | 行粒度 | 主键 / 自然键 | 变更策略 |
|---|---|---|---|
| `dim_device` | 1 台采集主机（`host_role`: `primary \| auxiliary`） | `PK(device_id)` | Type 1（更新 `collection_status` 与 `last_heartbeat_utc_ms`） |
| `dim_agent_host` | 1 种 Agent 运行宿主（5 枚举值） | `PK(agent_host)` | Type 1（静态能力元数据） |
| `dim_repo` | 1 个逻辑代码仓库（含 `privacy_tier`） | `PK(repo_id)` | Type 1 |
| `dim_model_harness` | 1 组 `harness_type × model_id × provider_family × reasoning_level` | `PK(model_harness_sk)` / `UNIQUE(4元组)` | Insert-only 代理键字典 |
| `dim_skill_version` | 1 个 Skill 在特定作用域与时间区间内的不可变内容版本 | `PK(skill_version_sk)` / 自然身份 `(skill_slug, privacy_tier, scope_id)` | **严格 SCD Type 2**（整数 UTC-ms 区间防重叠，见第 5 节） |
| `dim_rule` | 1 条可审计规则（含 `privacy_tier`, `scope_id`, `rule_kind`, `active_flag`） | `PK(rule_id)` / `UNIQUE(rule_id, privacy_tier, scope_id)` | Type 1 |
| `dim_coverage_expectation` | 1 个作用域 × 设备 × 数据源的期望覆盖槽位（含 `metric_family IN ('skill_exposure','rule_reference')`, `is_required`） | `PK(privacy_tier, scope_id, device_id, source_kind)` | Type 1（显式声明本机各作用域期望覆盖源，替代 `host_role = 'primary'` 硬编码，支撑 `auxiliary` 本地 `work` 库与 `info_flow_event` 规则覆盖校验） |

### 3.3 DWD 层（已晋级证据注册表、诚实粒度原子事实表与不可变 OutcomeLedger）

| 表名 | 事实类型 | 诚实粒度（1 行代表） | 自然幂等键 / 主键 | 核心物理契约 |
|---|---|---|---|---|
| `dwd_evidence_bundle` | Promoted Registry | 1 份经 `PrivacyGuard` 晋级的 `EvidenceBundle` | `PK(evidence_bundle_id)` / `UNIQUE(evidence_bundle_id, privacy_tier, scope_id)` | 锁定 `zero_pii_verified = 1`、`scorable = evidence_complete`、`evidence_complete = 1 => raw_pointer_count >= 1` 与 64-hex `bundle_sha256`；`BEFORE UPDATE` / `BEFORE DELETE` 无条件 `RAISE(ABORT)` 使其彻底不可变（防评分后篡改或同 ID `INSERT OR REPLACE`；修订必须发布新 `evidence_bundle_id`） |
| `fact_session` | Transaction | 1 次 Agent 会话 | `PK(session_sk)` / `UNIQUE(device_id, agent_host, external_session_id)` | 引用 `source_generation_id` + `excerpt_sha256`，强制 `privacy_tier × scope_id` |
| `fact_tool_event` | Transaction | 1 次工具/命令调用 | `UNIQUE(session_sk, tool_call_natural_id)` | 强挂 `session_sk`，彻底杜绝跨会话 `call-1` 碰撞 |
| `fact_skill_exposure` | Transaction | 1 次 Skill / Reference / Script 加载 | `UNIQUE(session_sk, exposure_natural_id)` | 复合 FK `(skill_version_sk, privacy_tier, scope_id)` 防跨层绑定；允许 `skill_version_sk IS NULL` 配 `version_resolution_status = 'unknown_historical'`（绝不伪造 hash） |
| `fact_info_flow_event` | Transaction | 1 次信息流/自动化巡检异常 | `UNIQUE(device_id, channel_name, flow_event_natural_id)` | 复合 FK `(skill_version_sk, privacy_tier, scope_id)` + `evidence_bundle_id` FK；若绑定 `source_generation_id` 则强制非空 `excerpt_sha256` |
| `fact_scorer_judgement` | Transaction | 1 次 `scorer.md` 裁判评估 | `UNIQUE(scorer_slug, judgement_natural_id)` | 复合 FK `(skill_version_sk, privacy_tier, scope_id)` + `evidence_bundle_id REFERENCES dwd_evidence_bundle`；触发器校验 `privacy_tier/scope_id` 一致且 `verdict='scored'` 必须指向 `zero_pii_verified=1 AND evidence_complete=1 AND scorable=1` 的已晋级证据包 |
| `fact_benchmark_trial` | Transaction | 1 次多仓 Ref-Set 锁定 Benchmark 试跑 | `UNIQUE(suite_slug, task_slug, config_name, repo_refs_fingerprint_sha256, trial_natural_id)` | SQLite JSON1 强校验 `json_valid(starting_repo_refs_json)=1 AND json_type='array' AND json_array_length>=1`（拦截 `[]` 与 `[not-json]`）；复合 FK `(skill_version_sk, privacy_tier, scope_id)` + 64-hex `repo_refs_fingerprint_sha256` + 40-hex `primary_commit_sha` |
| `fact_evolution_outcome` | Projection Snapshot | 1 条演进结果的双轴当前投影 | `PK(outcome_id)` / `UNIQUE(candidate_id)` | 8×7 双轴状态、`min_verification_samples >= 5`、4 条复合外键锁死 `baseline_skill_version_sk`/`target_skill_version_sk`/`rule_id`/`evidence_bundle_id` 与 `(privacy_tier, scope_id)` 100% 一致；持久化 `trial_deadline_utc_ms`、`trial_deadline_rfc3339`、`trial_period_days`；触发器 fail-closed 绑定 `ods_trial_policy`，`BEFORE INSERT` 强制 `observed_samples = 0`，`BEFORE UPDATE OF observed_samples` 强制等于去重桥表 `COUNT(*)`，`BEFORE DELETE` 拦截含子事件或验证曝光的父快照删除/同 ID `INSERT OR REPLACE` |
| `fact_outcome_event` | Append-Only Log | 1 次双轴状态转移事件 | `UNIQUE(event_id)` / `UNIQUE(outcome_id, event_seq)` | 持久化 `event_id`, `actor`, `reason`, `evidence_ref_json`（JSON object 强校验）支持 100% 无损 `JSON -> SQL -> JSON` 审计重放；触发器校验非空 `evidence_bundle_id` 与父 `fact_evolution_outcome` 同 `(privacy_tier, scope_id)`；配合 `PRAGMA recursive_triggers = ON` 与 `BEFORE UPDATE`/`BEFORE DELETE` 触发器彻底拦截 `UPDATE`/`DELETE`/`INSERT OR REPLACE` |
| `fact_outcome_verification_exposure` | Deduplicated Bridge | 1 次去重后的验证曝光关联 | `PK(outcome_id, exposure_id)` | 重复回放同一曝光 N 次严格只计 1 次；`BEFORE UPDATE` 触发器禁止原地改绑 `outcome_id` 偷天换日（需删后重插）；`AFTER INSERT`/`AFTER DELETE` 触发器自动同步 `fact_evolution_outcome.observed_samples` |

### 3.4 DWS 层（可复用多维聚合表与日覆盖矩阵）

| 表名 | 聚合粒度（复合主键） | 存储度量（全部为可加分子/分母） | 关键防失真设计 |
|---|---|---|---|
| `dws_collection_coverage_daily` | `event_date_cst × device_id × source_kind × privacy_tier × scope_id` | `coverage_status`, `files_expected`, `files_ingested`, `last_ingested_at_utc_ms` | 支撑 Missing-is-Not-Zero 的唯一覆盖真源，逐设备逐域逐日记录 `complete \| partial \| missing \| stale` |
| `dws_skill_daily` | `event_date_cst × device_id × skill_version_sk × model_harness_sk × privacy_tier × scope_id` | `exposure_count`, `skill_md_exposure_count`, `reference_exposure_count`, `script_exposure_count`, `error_count`, `session_count`, `edit_churn_lines_sum`, `token_sum` | 复合 FK `(skill_version_sk, privacy_tier, scope_id)` 防跨层汇总；仅汇总 `version_resolution_status = 'resolved'`；`SUM(session_count)` 跨日代表 `session_days`，跨午夜真实去重会话数由 ADS 直查 DWD `COUNT(DISTINCT session_sk)` |
| `dws_bare_gap_weekly` | `week_start_cst × device_id × privacy_tier × scope_id × topic_cluster` | `bare_session_count`, `total_session_count`, `bare_turn_sum`, `bare_token_sum` | 按作用域隔离统计裸聊缺口 |
| `dws_scorer_trend_weekly` | `week_start_cst × scorer_slug × skill_slug × privacy_tier × scope_id × label` | `scored_count`, `passed_count`, `incomplete_evidence_count`, `error_count`, `score_sum` | `passed_count <= scored_count`，严禁将缺证或错误样本混入通过率分母 |

### 3.5 ADS 层（只读消费视图 — 共享唯一 `as_of` 锚点与 `dim_coverage_expectation` 显式槽位门禁）

| 视图名 | 服务场景 | 关键防失真门禁 |
|---|---|---|
| `v_ads_skill_version_comparison` | 按 `(skill_slug, privacy_tier, scope_id, content_sha256)` 对比版本演进表现 | 仅统计 `version_resolution_status = 'resolved'`；区分 `session_days` 与 `distinct_session_count`（直查 DWD `COUNT(DISTINCT session_sk)` 避免跨午夜重复计数）；按 `dim_coverage_expectation`（`metric_family = 'skill_exposure'` 且 `is_required = 1`，含已转为 `offline` 的必采设备在内均保留在分母中且要求全为 `active`）核验全部 `(device_id, source_kind) × expected_days` 槽位（`complete_device_source_day_slots == expected_device_source_pairs * expected_days` 且 `non_complete_coverage_rows == 0`），无期望配置（预期槽位 `== 0`）、任一必采设备非 `active`、缺 1 天或少 1 源一律判 `missing_coverage` |
| `v_ads_unobserved_rule_refs_30d` | 识别 30 天内未观测到引用的活跃规则（**仅观测用途，严禁用于自动退役**） | 严格 CST 30 天闭区间 `[as_of_date_cst - 29d, as_of_date_cst]`（排除未来日期）；按 `dim_coverage_expectation`（`metric_family IN ('skill_exposure', 'rule_reference')` 且 `is_required = 1` — 涵盖全部会话源与 `info_flow_event`，所有必采设备含 `offline` 均留在分母中且要求全为 `active`）核验每个期望 `(device_id, source_kind)` 对均连续 30 个不同 CST 日 `complete`；若 `info_flow_event` 停采、必采设备 `offline` 或无期望配置，均严格返回 `unknown_insufficient_coverage`；固定输出 `auto_retire_eligible = 0` |
| `v_ads_zombie_skills_60d` | 识别 60 天零曝光的长期僵尸 Skill 候选 | 按稳定身份 `(skill_slug, privacy_tier, scope_id)` **跨全历史版本聚合**（避免昨日升级被误判僵尸）；要求首次出现时间早于 `as_of_utc_ms - 60d`；严格 60 个 CST 日 `[as_of_date_cst - 59d, as_of_date_cst]` 并按 `dim_coverage_expectation`（`metric_family = 'skill_exposure'` 且 `is_required = 1`，所有必采设备含 `offline` 均留在分母中且要求全为 `active`）核验全部 `(device_id, source_kind)` 对均满 60 天 `complete` 才标 `confirmed_zombie_60d`，否则标 `unknown_insufficient_coverage` |
| `v_ads_active_evolution_queue` | 统一展示 `needs_fix` / `needs_verification` / `needs_decision` 活跃演进队列 | 100% 对齐 8×7 双轴状态；`verification_ready = 1` 强制同时满足 `deployment_state = 'deployed' AND fixed_commit_sha IS NOT NULL AND observed_samples >= min_verification_samples`；同步输出 `trial_deadline_utc_ms`、`trial_deadline_rfc3339` 与 `trial_period_days` |
| `v_ads_rsi_meta_health` | Meta-RSI 自省健康面板（候选漏斗、采纳/回滚率、Jev/主人一致率、耗时与成本归因） | 严格按 `ods_warehouse_clock.as_of_utc_ms` 回放事件时间与反馈时间（不向后看）；分独立 CTE 聚合 `fact_candidate`、`fact_evolution_outcome`、`fact_scorer_judgement`、`fact_jev_observation`（零 fan-out）；灰区率分子严格取 `judge_tier = 'L15_jev'` + 外部 Jev 观测，保证比例恒 `<= 1.0` |
| `v_ads_jev_grey_zone_queue` | 按 `jev_fingerprint_sha256` 聚类未复核 Jev 灰区判定（支撑 L0 每次 `<=5` 张人话裁决卡） | 联合 `fact_scorer_judgement`（RSI 有证评分）与 `fact_jev_observation`（外部 Falcon 历史观测），严格按 `as_of_utc_ms` 回放且以显式 `owner_review_status = 'unreviewed'`（或 `owner_reviewed_at_utc_ms > as_of_utc_ms`）出队——确认同意（`confirmed`）立即可出队 |
| `v_ads_shadow_rule_readiness` | 下沉梯度 Shadow 影子实证视图（评估软约束是否可由 LLM 降本下沉为确定性非阻断检查或逆向降级） | 按 `(rule_id, rule_version_sha256, trial_id, privacy_tier, scope_id)` 聚合 `fact_shadow_evaluation`；阈值统一从单行 `ods_tuning_config`（由 `rsi/config/tuning.json` 同步）读取，严禁 SQL 硬编码；禁止 `would_block = 0` 标 TP/FP；`promote_ready` 要求 `would_block_count >= min_shadow_samples` 且有标注样本达标；降级检查采用滚动 `demote_zero_hit_days` 窗口的 `rolling_tp_count = 0` |

### 3.6 `falcon_jev` 只读采集与 `rsi-dw query --level L0|L1|L2` 渐进式披露契约

- **`falcon_jev` 来源（不伪造 `EvidenceBundle`）**：以只读 `?mode=ro` 采集本机 Falcon SQLite 的 `requests`/`questions`/`reviews`（`agent_host IS NULL`），脱敏后落入专用 **`fact_jev_observation`** 表（保留无 RSI 会话绑定的全部历史 Falcon 决策；未知作用域 fail-closed 隔离至本机 `'work'`，绝不落入 `'public'`），与强制依赖 `dwd_evidence_bundle` 的 RSI `fact_scorer_judgement` 清晰分表。
- **`rsi-dw query --level L0|L1|L2`**：
  - `L0`（默认）：极简红绿灯、单句结论与核心数字（严控字节预算）；
  - `L1`：结构化 `SessionDossier` 切片、软约束分项得分、灰区选项分布与多维组合表；
  - `L2`：经 `PrivacyGuard` 校验的完整 `EvidenceBundle` 无损原件指针、Diff 与全量工具调用链。

---

## 4. ODS 不可变代次、同代追加 vs 轮转/截断判据与幂等增量策略

### 4.1 彻底拆分代次与游标

1. **同代追加（Append） vs 轮转/截断/原地改写（Rotate / Truncate — 完整前缀连续性判据）**：
   - `ods_source_generation` 同时记录首个完整行指纹 **`first_line_sha256`**、底层文件身份 **`file_inode_token`**（`(st_dev, st_ino)`）与 **`generation_token`**；`ods_ingest_watermark` 额外持久化**整个已消费前缀 `[0, watermark_byte_offset)` 的精确流式 SHA-256 摘要 `consumed_prefix_sha256`**（不再只校验末尾 4 KiB 尾窗）。
   - **同代追加（单 FD 原子校验，杜绝 `stat`→`open` TOCTOU 竞态）**：采集器必须对目标文件**仅执行一次 `open()` 获取单个文件描述符 `fd`**，并从**同一个 `fd`** 通过 `fstat(fd)` 读取 `(st_dev, st_ino, st_size)`、读取首行计算 `first_line_sha256`、校验完整已消费前缀 `consumed_prefix_sha256` 并原地续读新增字节（严禁先按路径 `stat()` 再二次 `open()`）。仅当四项全部成立——(a) `file_inode_token` 未变、(b) `first_line_sha256` 未变、(c) `new_size >= MAX(watermark_byte_offset, last_known_size_bytes)`（严禁未消费尾部物理缩短）、且 (d) 当 `watermark_byte_offset = 0` 时允许 `consumed_prefix_sha256 IS NULL`（尚未消费任何前缀，无需比对空前缀摘要；若显式存值则须等于空串 SHA-256），当 `watermark_byte_offset > 0` 时 `consumed_prefix_sha256` 必非空且同一 `fd` 上 `[0, watermark_byte_offset)` 的 SHA-256 严格等于 `consumed_prefix_sha256`——才视为同一代次的合法追加（短文件 1KB→2KB 不会误判 `rotated`）。
   - **轮转 / 截断 / 中段改写换代**：即便新文件同 inode、保留相同首行及末尾 4 KiB 且体积大于旧水印，只要中间任意字节发生改写导致 `[0, watermark_byte_offset)` 的 `consumed_prefix_sha256` 不一致，或 `new_size < last_known_size_bytes`（含未消费尾部缩短），或 `file_inode_token` 变化，采集器必须将旧代次标记为 `retention_status = 'rotated'`，新建 `generation_id` 并从 `watermark_byte_offset = 0` 全量重读。
   - **必采设备离线不降分母**：`dim_coverage_expectation` 中所有 `is_required = 1` 的设备始终计入分母；必采设备转为 `offline` / `stale` / `degraded` 均会导致 `non_active_expected_pairs > 0` 而 fail-closed，唯有显式撤销 `is_required = 0` 方可退出覆盖分母。
2. **游标复合外键防跨源指代**：`ods_ingest_watermark` 通过 `FOREIGN KEY (current_generation_id, device_id, source_kind, source_natural_key) REFERENCES ods_source_generation(generation_id, device_id, source_kind, source_natural_key)` 物理锁死源 A 游标绝不能指向源 B 的文件代次。
3. **DWD 片段级防串代校验**：每条 DWD 明细事实记录 `(source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256)`。回查原件时必须同时核验 `generation_id` 的 `retention_status = 'available'` 与截取字节段的 SHA-256 等于 `excerpt_sha256`；任何不匹配立即返回 `evidence_rotated_or_mismatched` 而非静默读错文件。
4. **单事务原子提交**：每个增量批次在同一 SQLite 事务中原子写入 DWD（`ON CONFLICT DO UPDATE`）、推进 `ods_ingest_watermark`、更新 `dws_collection_coverage_daily` 与 `ods_ingest_batch.status = 'committed'`。严禁全库 `DROP TABLE` 重建。

---

## 5. SCD Type 2 与幂等重放规范（`dim_skill_version`）

### 5.1 整数 UTC-ms 物理约束与作用域隔离

`dim_skill_version` 以 `(skill_slug, privacy_tier, scope_id)` 为稳定自然身份，使用整数半开区间 `[valid_from_utc_ms, valid_to_utc_ms)` 表示版本生效期（当前版本 `is_current = 1` 且 `valid_to_utc_ms IS NULL`）：

1. **单当前版本锁**：`uq_dim_skill_version_current ON dim_skill_version(skill_slug, privacy_tier, scope_id) WHERE is_current = 1`。
2. **零重叠整数区间锁**：`trg_dim_skill_version_no_overlap_insert` 与 `trg_dim_skill_version_no_overlap_update` 统一基于 `valid_from_utc_ms` 与 `COALESCE(valid_to_utc_ms, 9223372036854775807)` 拦截任意半开区间重叠。

### 5.2 重放幂等优先（No-Op Before Close/Open）

每次同步某 Skill 快照 `(skill_slug, privacy_tier, scope_id, content_sha256, observed_at_utc_ms)` 时，**必须按以下两步执行**：

1. **先判幂等 No-Op**：查询当前活跃行是否已具备相同内容哈希：
   ```sql
   SELECT skill_version_sk
   FROM dim_skill_version
   WHERE skill_slug = :slug
     AND privacy_tier = :tier
     AND scope_id = :scope_id
     AND content_sha256 = :sha256
     AND is_current = 1;
   ```
   若命中，直接返回该 `skill_version_sk` 并 **No-Op**（严禁重复关旧开新或触发重叠报错）。
2. **仅在内容哈希变化时原子切换**：同一事务内关闭旧版本（`valid_to_utc_ms = :T, is_current = 0`）并插入新版本（`valid_from_utc_ms = :T, valid_to_utc_ms = NULL, is_current = 1`）。

### 5.3 As-Of Join 与历史未知版本处理

采集 `fact_skill_exposure` 时按 `occurred_at_utc_ms` 匹配 `dim_skill_version`：

```sql
SELECT v.skill_version_sk
FROM dim_skill_version AS v
WHERE v.skill_slug = :skill_slug
  AND v.privacy_tier = :privacy_tier
  AND v.scope_id = :scope_id
  AND v.valid_from_utc_ms <= :occurred_at_utc_ms
  AND (:occurred_at_utc_ms < v.valid_to_utc_ms OR v.valid_to_utc_ms IS NULL)
LIMIT 1;
```

若事件发生早于首份快照且无法从 Git 历史还原真实内容哈希，直接写入 `skill_version_sk = NULL` 且 `version_resolution_status = 'unknown_historical'`，**绝不伪造假哈希，也绝不错误归因给当前版本**。

---

## 6. `EvidenceDraft -> PrivacyGuard -> EvidenceBundle` 边界与血缘回查

```text
ADS View (v_ads_active_evolution_queue / v_ads_skill_version_comparison)
  └─> DWD Fact (fact_evolution_outcome / fact_scorer_judgement / fact_skill_exposure / fact_session)
        ├─> (source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256)
        │     └─> ods_source_generation.pointer_uri (仅在 retention_status = 'available' 且片段校验一致时读取)
        │           └─> 组装未脱敏 EvidenceDraft（仅限内存/临时私有沙箱，严禁直接落盘或跨机传输）
        │                 └─> rsi_eval.PrivacyGuard（唯一权威 Zero-PII 脱敏与 PrivacyTier 边界校验）
        │                       └─> 产出 zeroPiiVerified = true 的只读 EvidenceBundle
        └─> evidence_bundle_id --> ${RSI_DATA_DIR}/evidence/<bundle_id>/
```

硬性边界约束：
1. `rsi_warehouse` 只负责按 `source_generation_id + excerpt_sha256` 组装 `EvidenceDraft`，**无权**自行签发 `zeroPiiVerified = true`。
2. 任何进入 `fact_scorer_judgement`、`fact_evolution_outcome` 或 `fact_outcome_event` 的 `evidence_bundle_id`，必须通过外键指向 `dwd_evidence_bundle` 中经 `rsi_eval.PrivacyGuard` 晋级（`zero_pii_verified = 1`）的真实记录，且 `dwd_evidence_bundle` 经 `BEFORE UPDATE` / `BEFORE DELETE` 触发器锁死为**彻底不可变**（防止评分后回改 `evidence_complete = 0`、篡改哈希/作用域或同 ID `INSERT OR REPLACE`；任何修订必须发布新 `evidence_bundle_id`）；`fact_scorer_judgement` 触发器与 `fact_evolution_outcome` 复合外键 / `fact_outcome_event` 触发器同时校验 `(privacy_tier, scope_id)` 一致性，并要求 `fact_scorer_judgement` 在 `verdict = 'scored'` 时指向 `evidence_complete = 1 AND scorable = 1` 的完整证据包；若原件已轮转/缺失导致证据不完整，评分必须落库为 `verdict = 'incomplete_evidence', evidence_complete = 0, score = NULL, passed = NULL`。

---

## 7. 统一门禁注册表（Unified Gate Registry：`ciGateRegistry` `G-01`..`G-06` + `runtimeGateRegistry` `RG-01`..`RG-06`）

与 `rsi/schemas/rsi-contract-matrix.json`、`docs/adr/0002` 及 `docs/rsi/parallel-implementation-plan.md` 保持 100% 同源编号，杜绝复用与漂移：

### CI 验证门禁（`ciGateRegistry`：`G-01`..`G-06`）

| Gate ID | 生效 Wave | 校验范围与阻断条件 |
|---|---|---|
| **G-01** | **Wave 1+** | **防懒搬运与禁删库门禁**：静态扫描仓库新模块与 `rsi/warehouse/**/*.{sql,py}`，禁止引入旧系统耦合词（`\b(aidash\|aidata\|raven\|gecko\|hermes\|multica\|aidash_events)\b`）以及全量重建语句（`\bdrop\s+(table\|view)\b`） |
| **G-02** | **Wave 1+**（W3 扩展） | **双次重放 100% 幂等门禁**：W1 验证 DDL、FK、整数 UTC-ms SCD2 防重叠、ODS 不可变代次及同批采集双回放字节级一致；W3 起扩展覆盖 `Candidate`、`OutcomeLedger` 8×7 双轴（含 5 次重放同一验证曝光严格只计 1 次、`auto_merge_blocked_by_trial = 1`）与 4 张 ADS 覆盖/缺证视图 |
| **G-03** | **Wave 1+** | **跨粒度防 Fan-Out 门禁**：以多子项夹具（`fact_session × fact_tool_event × fact_skill_exposure`，含跨午夜单会话）对照独立手算期望值验证零双算（`distinct_session_count = 1` 而非日汇总误相加） |
| **G-04** | **Wave 1+** | **单一 Store 与唯一 Schema 注册表门禁**：禁止 `WarehouseStore`（真实 SQLite WAL，不造假 DuckDB Adapter）之外的直连 SQLite，禁止在 `rsi/schemas/` 之外复制平行 Schema |
| **G-05** | **Wave 1+** | **全发布文件集 Zero-PII 门禁（含 URL 解码）**：覆盖本次发布/变更的全部代码、测试、配置与文档（包含 `urllib.parse.unquote` 解码态），阻断真实路径、非 RFC 2606 邮箱、私网 IP 与内部 Bot/Owner 标识 |
| **G-06** | **Wave 2+**（W3/W4 扩展） | **运行 Profile、证据完整性、双机隐私与 CLI 兼容矩阵门禁**：W2 验 Open-Factory Execution Profile 与 `EvidenceDraft -> PrivacyGuard -> EvidenceBundle` 防空包/防无证高分（`verdict='incomplete_evidence' => score IS NULL, passed IS NULL`）与 `trialPolicy` 不可覆写；W3 验双机 7 调度编译与 `auxiliary` 源端拒答 `work` 原文；W4 验旧 CLI 兼容矩阵实跑 |

### 运行时治理门禁映射（`runtimeGateRegistry`：`RG-01`..`RG-06`）

数仓契约同时为运行时硬门禁提供物理校验支撑：`RG-01`（`zero_pii` / `EvidenceDraft -> PrivacyGuard -> EvidenceBundle`）、`RG-02`（`evidence_completeness` / `fact_scorer_judgement` 防无证高分）、`RG-03`（`autonomy_redline` / `fact_evolution_outcome` 5 行 `target_kind × action_scope × privacy_tier × requires_owner` 联合 CHECK）、`RG-04`（`clean_worktree`）、`RG-05`（`trial_pr_merge_lock` / 顶层 `trialPolicy.autoMergeEnabled = false` + `auto_merge_blocked_by_trial = 1`）、`RG-06`（`owner_approval` / `requires_owner = 1` 路由至 `needs_decision`）。

> **覆盖率防误判说明（`dim_coverage_expectation` 契约）**：ADS 视图不再硬编码 `host_role = 'primary'` 或固定宿主集合，而是按 `dim_coverage_expectation` 中为每个 `(privacy_tier, scope_id)` 显式注册的全部 `is_required = 1` 槽位（**包含状态为 `offline` 的必采设备，绝不因设备离线而缩减分母**，且要求全部必采设备状态均为 `active`）核验覆盖率。例如 `auxiliary` 本地库可自由注册 `('work', 'work_aux', 'dev-aux', 'pi_session', 'skill_exposure', 1)`；`v_ads_skill_version_comparison` 与 `v_ads_zombie_skills_60d` 核验 `metric_family = 'skill_exposure'` 的全部期望槽位，`v_ads_unobserved_rule_refs_30d` 核验 `metric_family IN ('skill_exposure', 'rule_reference')` 的全部期望槽位（涵盖所有会话源 + `info_flow_event`）。若无期望配置（预期槽位 `== 0`）、任一必采设备非 `active`（含 `offline`）、任一源（含 `info_flow_event`）停采或窗口内任一日出现缺失/`stale`/`missing`/`partial`，均严格 fail-closed 判 `missing_coverage` / `unknown_insufficient_coverage`（绝不假确认零）。
