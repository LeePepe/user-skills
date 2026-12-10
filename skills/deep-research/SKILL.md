---
name: deep-research
description: "Use for deep, multi-source research with citations and adversarial verification (多源深度调研、交叉核查与引用验证; break questions into subproblems, cross-check primary sources, grade confidence, R09/R06 Jev checks). Not for quick factual lookups, knowledge-vault digest cards, or ETF/fund Morningstar/Graham screening."
user-invocable: true
---

# Deep Research

A provider-agnostic pipeline for precise, cited, adversarially checked research. Discovery and verification are separate roles; every claim is traceable to a source.

## When-to-Read L1 抽屉 + 必跑 L2 CLI 路由表

| Trigger | Single L1 drawer | Single L2 CLI |
|---|---|---|
| source selection | `references/source-tiers.json` | `jev_research_helper.py route --topic-type <type> --depth <depth>` |
| citation verification | `references/verification-protocol.md` | `jev_research_helper.py flow-map` |
| report synthesis | `references/report-template.md` | `jev_research_helper.py check-citations --input <file>` then `validate_research_report.py --input <report.md>` |

## Role-Based Routing

| Role | Single mandatory L1 drawer | Single mandatory L2 CLI |
|---|---|---|
| Designer | `references/channel-playbooks.md` | `jev_research_helper.py route --topic-type general --depth quick` |
| Writer | `references/verification-protocol.md` | `jev_research_helper.py check-citations --input <file>`; `validate_research_report.py --input <report.md>` |
| Reviewer | `references/cross-model-verification.md` | `jev_research_helper.py flow-map`; `validate_research_report.py --input <report.md>` |
| M1-TL | `references/report-template.md` | `skill_contract.py eval --skill deep-research --strict` |

## Pipeline

1. Clarify missing budget, geography, use, comparison baseline, or time range; ask 2–3 questions when needed.
2. Decompose into 2–3 focused questions for quick, 4–6 for standard, or 6–8 for deep, with web/GitHub/news/academic channels.
3. Fan out findings with URL, date, source type, claim, and provisional confidence. Keep child output self-contained and bounded.
4. Independently try to falsify each finding. Use `CONFIRMED`, `REFUTED`, or `UNCERTAIN` verdicts.
5. Cross-check channel agreement, label `HIGH`, `MEDIUM`, `LOW`, or `CONTESTED`, and synthesize disagreements without inventing them.
6. Report executive summary, confidence table, evidence gaps, limitations, and complete citations.
7. Run `validate_research_report.py --input <report.md>` once before delivery to catch missing sections, dangling or uncited claims, duplicate-URL `HIGH` inflation, and unverified `HIGH` violations.

R09 uses `0.65 * p_direct + 0.35 * (s_tier / 3.0)`; R06 quote failures are hard stops. Without independent verification, confidence is capped at MEDIUM. If no child CLI is available, run serially and state the downgrade.

References: `channel-playbooks.md`, `verification-protocol.md`, `cross-model-verification.md`, `report-template.md`, `source-tiers.json`, and [`eval-cases.json`](references/eval-cases.json) are disclosed only when their trigger matches.
