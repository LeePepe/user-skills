# Blueprint Template — warehouse 蓝图产物骨架

Phase 4 产物模板。落到目标 repo 的 `docs/`(路径先 `AskUserQuestion` 确认,如
`docs/warehouse/warehouse-blueprint.md`)。**所有内容来自 Phase 0-3 的发现,不是照抄本模板**——
模板只给结构,实体/指标/grain/red-lines 永远是项目真实的那些。

**保留纪律**:`## 分层映射`、`## 指标口径登记`、`## Gap 分析`、`## Red-lines`、`## 分阶段 refine 计划`
五节永远保留;其余按项目裁剪。事实/维度用项目真实表名,别用占位。

## 1. 头部、清单与分层映射骨架

```markdown
# 数据仓库分层蓝图:{project}
> 模式:{greenfield | retrofit | audit} · 生成:{date} · 数据源:{ORM/DDL/DB 路径}
> 建模流派:{Kimball 维度建模 | Inmon | Data Vault | 已有体系沿用} · 说明:本文是**设计蓝图**,非实现代码。

## 📋 执行摘要
{3-5 句:项目现状(有无分层)、核心结论、最高优先级的 1-2 个 gap、SSOT 约束。}

## 🗂️ 数据模型清单(Phase 0 发现) & 🏷️ 来源分类(Phase 1)
| 结构 | 类型(ORM/DDL/表) | 标签(delta/anchor/维度/事实/指标) | grain & honest keys | 幂等键 | 已有聚合? |
|---|---|---|---|---|---|
| … | … | 不可变 delta 源 / anchor checkpoint / 维度 / 事实 / 指标 | … | … | 查询时现算 / 已落库 / 无 |

## 🧱 分层映射(标准术语 + 交叉映射,跨体系类比非官方对照)
| 标准层 | 本项目落到什么 | grain | Medallion | dbt |
|---|---|---|---|---|
| ODS / DWD / DIM / DWS / ADS | {真实表/明细事实/一致性维度/汇总/应用} | {一行=?} | Bronze / Silver / Gold | source / staging / marts |
```

## 2. 事实维度、指标口径、Gap、Red-lines 与分阶段计划骨架

```markdown
**事实表清单**(多 grain,别拍平成 OBT) & **一致性维度**:
| 表名 | 角色(事务/周期快照/累积快照/DIM) | grain / 自然键 | 度量 / SCD 类型 | 关联维度 / 来源 |
|---|---|---|---|---|
| fct_… / dim_… | 周期快照 / DIM | 每日×账户 / 自然键 | balance / Type 0-3 | dim_account, dim_date / anchor |

## 📊 指标口径登记("一个指标、一个口径、一次加工、多次使用")
| 指标 | 类型(原子/派生/复合) | 口径(公式 + 修饰词) | 粒度 | 来源层 | 现有实现(SSOT,别重抄) |
|---|---|---|---|---|---|

## 🔁 SCD 与增量/幂等策略 & 🔗 血缘(lineage)
- **SCD / 增量 / 幂等**:留历史维度与 Type、watermark/分区/anchor+delta 重放、幂等键与去重位点。
- **血缘**:`源 → ODS → DWD/DIM → DWS → ADS → 消费` 流向与每步加工函数。

## 🚫 Red-lines(项目专属) & 🔍 Gap 分析(现状 vs 分层理想,含数据质量六维)
1. **SSOT**:逐个点名既有派生函数/服务,数仓只 build from、禁止重抄。 2. **诚实 grain**:分表与禁 OBT 边界。
| # | Gap(查询时聚合未物化 / **SSOT 重抄红旗** / 缺维度·SCD·血缘·幂等) | 现状 -> 目标 | 优先级 |
|---|---|---|---|

## 🗺️ 分阶段 refine 计划(止于蓝图,每阶段标表/服务、验收与 red-lines) & ⚠️ 局限/待确认
- **Phase 1..4**:1 物化高价值事实表(from 既有服务) → 2 一致性维度+SCD → 3 指标口径统一 → 4 质量校验+血缘。
```

## 写蓝图纪律

- **每条设计挂到发现**:分层映射的每一行都能追到 Phase 0 清单里的真实结构,不留凭空建议。
- **grain 优先诚实**:多 grain 事实表 > 一张万能宽表;OBT 只在消费侧且写明理由。
- **SSOT 红线逐个点名**:别泛泛说"复用现有逻辑",要点名具体函数/服务,并在 Gap 表把"重抄"标红旗。
- **止于蓝图**:refine 计划是"要做什么"的清单,不是 SQL/DDL 实现;不在蓝图里写建表脚本。
- **audit 模式产物不同**:已有完整分层的项目,Gap 表列"纪律偏移"(幂等/脱敏/grain 标注),
  而非"该建什么表"。
