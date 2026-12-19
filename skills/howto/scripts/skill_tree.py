#!/usr/bin/env python3
"""Elastic Skill Mount Tree & Role-Affinity Layering (primary / reference / gate_first).

Single source of truth for all 31 canonical skills:
  - attach_to: tree trunk branch (`orchestration`, `design`, `dev`, `qa_release`, `ops_board`, `meta_rsi`, `standalone`)
  - stacks: applicable tech-stack tags (e.g. `("swift", "apple")`, `("python",)`, or `()` for stack-agnostic)
  - primary_roles: canonical roles from `skills/team-lead/references/runtime-profiles.yaml` (full recommendation)
  - reference_roles: canonical cross-boundary roles (1-line capability index; never locked out, never spammed)
  - trigger_mode: `"gate_first"` | `"prompt_on_demand"` | `"standalone"` (+ optional `gate_script`)

Strict separation between authoritative schema and CLI entry aliases:
  - Canonical roles are loaded dynamically from `skills/team-lead/references/runtime-profiles.yaml`
    (single source of truth; no duplicate hardcoded role list).
  - Core resolvers (`normalize_canonical_role`, `resolve_role_skill_layers`, `apply_role_layering_to_manifest`,
    `build_skill_tree`) accept ONLY exact canonical runtime roles and reject CLI entry aliases (`m2`, `m3`, `specialist`).
  - CLI entry aliases (`m2/m3 -> planner`, `specialist -> explorer`, etc.) are normalized solely at the
    CLI / router boundary via `resolve_cli_role_alias()`.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping, Sequence

_SKILLS_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_PROFILES_PATH = _SKILLS_ROOT / "team-lead" / "references" / "runtime-profiles.yaml"

CLI_ROLE_ALIAS_MAP: dict[str, str] = {
    "m3": "planner", "m2": "planner", "specialist": "explorer",
    "tl": "team_lead", "m1": "team_lead", "reviewer": "code_reviewer",
    "design": "designer", "research": "research_primary",
    "researcher": "research_primary", "scout": "explorer",
}
ENTRY_ALIAS_ROLES: frozenset[str] = frozenset({"m3", "m2", "specialist"})
ROLE_INPUT_ALIASES: dict[str, str] = dict(CLI_ROLE_ALIAS_MAP)

VALID_ATTACH_TO: tuple[str, ...] = (
    "orchestration", "design", "dev", "qa_release", "ops_board", "meta_rsi", "standalone",
)
VALID_ATTACH_TO_SET: frozenset[str] = frozenset(VALID_ATTACH_TO)
VALID_TRIGGER_MODES: frozenset[str] = frozenset({"gate_first", "prompt_on_demand", "standalone"})

BRANCH_LABELS: dict[str, str] = {
    "orchestration": "Orchestration · 入口分流与多智能体编排",
    "design": "Design · 视觉品味、灵感与预览契约",
    "dev": "Dev · 深模块设计、实现与平台编码规范",
    "qa_release": "QA & Release · 双轴审查、运行态探查与仓库门禁",
    "ops_board": "Ops & Board · 看板、日报、知识与运维流",
    "meta_rsi": "Meta & RSI · 契约防爆阀、双路复盘与指标自演进",
    "standalone": "Standalone · 独立直达与专项研究工具",
}

_RUNTIME_ROLES_CACHE: dict[str, frozenset[str]] = {}


def load_runtime_canonical_roles(runtime_profiles_path: Path | None = None) -> frozenset[str]:
    """Load authoritative canonical role names directly from `runtime-profiles.yaml` (fail-closed)."""
    rp = (runtime_profiles_path or RUNTIME_PROFILES_PATH).expanduser().resolve()
    key = str(rp)
    if key in _RUNTIME_ROLES_CACHE:
        return _RUNTIME_ROLES_CACHE[key]
    if not rp.is_file():
        raise RuntimeError(f"Authoritative runtime-profiles.yaml not found: {rp}")
    text = rp.read_text(encoding="utf-8")
    extracted: set[str] = set()
    for match in re.finditer(r"^\s*(?:roles|strong|mid|worker|research)\s*:\s*\[([^\]]+)\]", text, re.MULTILINE):
        for raw_tok in match.group(1).split(","):
            tok = raw_tok.strip().strip("\"'")
            if tok and re.fullmatch(r"[a-z][a-z0-9_]*", tok):
                extracted.add(tok)
    if not extracted:
        raise RuntimeError(f"No canonical roles parsed from runtime-profiles.yaml: {rp}")
    frozen = frozenset(extracted)
    _RUNTIME_ROLES_CACHE[key] = frozen
    return frozen


RUNTIME_CANONICAL_ROLES: frozenset[str] = load_runtime_canonical_roles()
VALID_ROLES: frozenset[str] = RUNTIME_CANONICAL_ROLES

# Complete elastic skill mount metadata for all 31 canonical skills under `skills/*/SKILL.md`.
# Zero hardcoded product names; strictly generic tech stacks and canonical runtime-profiles.yaml roles.
SKILL_TREE_METADATA: dict[str, dict[str, Any]] = {
    # --- orchestration ---
    "personal-m2-assistant": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("planner", "arbitration"),
        "reference_roles": ("team_lead", "explorer"),
        "reference_hint": "跨 M2 统一入口、4 级分流、Space 绑定与 Owner Gate 派发",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/personal-m2-assistant/SKILL.md",
    },
    "m2-dispatcher": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("planner", "team_lead"),
        "reference_roles": ("arbitration", "planner_reviewer"),
        "reference_hint": "Phase 0 Spec 冻结、M2 写入边界与 M1 TL 生命周期调度",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/m2-dispatcher/SKILL.md",
    },
    "team-lead": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("team_lead", "arbitration", "writer"),
        "reference_roles": ("planner", "code_reviewer", "pr_monitor"),
        "reference_hint": "Goal/Task 独立 Worktree 波次编排、pre-review-check 与 R10 回执",
        "trigger_mode": "gate_first",
        "gate_script": "skills/team-lead/scripts/feedback_guard.py",
        "l1_entry": "skills/team-lead/SKILL.md",
    },
    "howto": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("planner", "team_lead"),
        "reference_roles": ("writer", "designer", "code_reviewer", "explorer"),
        "reference_hint": "流程节点查询、事前必复用清单、弹性挂载树与 Jev 四级下沉",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/howto/SKILL.md",
    },
    "workflow-hub": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("planner", "arbitration"),
        "reference_roles": ("team_lead", "explorer"),
        "reference_hint": "开放能力图谱、how-to-nodes 全景节点与 capability_radar 盘点",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/workflow-hub/references/how-to-nodes.md",
    },
    "cindy-runtime": {
        "attach_to": "orchestration",
        "stacks": (),
        "primary_roles": ("team_lead", "arbitration"),
        "reference_roles": ("planner", "explorer"),
        "reference_hint": "Cindy 原生运行时子智能体、持久团队与定时调度原语路由",
        "trigger_mode": "standalone",
        "l1_entry": "skills/cindy-runtime/SKILL.md",
    },
    # --- design ---
    "my-designer": {
        "attach_to": "design",
        "stacks": ("swift", "apple"),
        "primary_roles": ("designer", "fresh_eyes"),
        "reference_roles": ("writer", "planner", "code_reviewer"),
        "reference_hint": "SwiftUI 视觉契约、120Hz PreviewHostKit、OS 原生动态外观与 Visual Traceback",
        "trigger_mode": "gate_first",
        "gate_script": "skills/my-designer/scripts/verify_design_cases.py",
        "l1_entry": "skills/my-designer/references/appearance-ledger.md",
    },
    "design-studio": {
        "attach_to": "design",
        "stacks": (),
        "primary_roles": ("designer", "fresh_eyes"),
        "reference_roles": ("planner", "writer"),
        "reference_hint": "设计灵感库入库、60-30-10 实测色板 (--measure-palette) 与 Web 画廊演示",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/design-studio/SKILL.md",
    },
    # --- dev ---
    "codebase-design": {
        "attach_to": "dev",
        "stacks": (),
        "primary_roles": ("planner", "writer", "team_lead"),
        "reference_roles": ("planner_reviewer", "code_reviewer", "designer"),
        "reference_hint": "深模块边界、领域建模 CONTEXT.md/ADR 与分层数仓 ODS/DWD/DWS/ADS 蓝图",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/codebase-design/SKILL.md",
    },
    "xcode-cli": {
        "attach_to": "dev",
        "stacks": ("swift", "apple"),
        "primary_roles": ("writer", "mechanical"),
        "reference_roles": ("team_lead", "code_reviewer", "explorer"),
        "reference_hint": "SwiftPM / xcodebuild 构建测试路由、Simulator 排障与 Apple 预推门禁",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/xcode-cli/SKILL.md",
    },
    "ios-concurrency-swiftui": {
        "attach_to": "dev",
        "stacks": ("swift", "apple"),
        "primary_roles": ("writer", "code_reviewer"),
        "reference_roles": ("designer", "planner", "fresh_eyes"),
        "reference_hint": "动效/弹簧/触觉/Liquid Glass 约束与 Swift 6 Sendable/MainActor 隔离边界",
        "trigger_mode": "gate_first",
        "gate_script": "skills/ios-concurrency-swiftui/scripts/audit_concurrency_swiftui.py",
        "l1_entry": "skills/ios-concurrency-swiftui/SKILL.md",
    },
    "ios-architecture-testing": {
        "attach_to": "dev",
        "stacks": ("swift", "apple"),
        "primary_roles": ("writer", "code_reviewer"),
        "reference_roles": ("designer", "planner", "planner_reviewer"),
        "reference_hint": "macOS/iOS 导航分流、SwiftData 迁移与 Apple Intelligence 5 端能力矩阵",
        "trigger_mode": "gate_first",
        "gate_script": "skills/ios-architecture-testing/scripts/audit_arch_testing.py",
        "l1_entry": "skills/ios-architecture-testing/SKILL.md",
    },
    "ios-debugging-performance": {
        "attach_to": "dev",
        "stacks": ("swift", "apple"),
        "primary_roles": ("writer", "code_reviewer", "explorer"),
        "reference_roles": ("designer", "team_lead", "planner"),
        "reference_hint": "Instruments 掉帧/内存剖析、MenuBar 签名公证与 App Store 隐私提审红线",
        "trigger_mode": "gate_first",
        "gate_script": "skills/ios-debugging-performance/scripts/audit_debug_perf_release.py",
        "l1_entry": "skills/ios-debugging-performance/SKILL.md",
    },
    # --- qa_release ---
    "code-review": {
        "attach_to": "qa_release",
        "stacks": (),
        "primary_roles": ("code_reviewer", "planner_reviewer", "arbitration"),
        "reference_roles": ("team_lead", "writer", "fresh_eyes"),
        "reference_hint": "独立双轴审查 (Spec + Quality)、缺陷证据引用与 Visual Traceback 核验",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/code-review/SKILL.md",
    },
    "apple-qa-explorer": {
        "attach_to": "qa_release",
        "stacks": ("swift", "apple"),
        "primary_roles": ("fresh_eyes", "code_reviewer", "explorer"),
        "reference_roles": ("designer", "writer", "team_lead"),
        "reference_hint": "AXUIElement / ScreenCaptureKit / simctl 无侵入运行态探查与 QA-001..009",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/apple-qa-explorer/SKILL.md",
    },
    "repo-kit": {
        "attach_to": "qa_release",
        "stacks": (),
        "primary_roles": ("mechanical", "code_reviewer", "team_lead"),
        "reference_roles": ("writer", "pr_monitor", "planner"),
        "reference_hint": "shared-ci 仓库级合同 (RG-001..006)、pre-push 钩子与 verify 门禁治理",
        "trigger_mode": "gate_first",
        "gate_script": "skills/repo-kit/scripts/repo_gate_auditor.py",
        "l1_entry": "skills/repo-kit/SKILL.md",
    },
    # --- ops_board ---
    "linear-board": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("planner", "explorer"),
        "reference_roles": ("team_lead", "pr_monitor"),
        "reference_hint": "Linear TIA Idea Inbox、Global Goal Status Board 与 06:00 Daily Brief",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/linear-board/SKILL.md",
    },
    "issue-brief": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("planner", "explorer"),
        "reference_roles": ("team_lead", "writer"),
        "reference_hint": "Multica/Linear 双区 Issue 格式合同与 <=45 行人类摘要校验",
        "trigger_mode": "gate_first",
        "gate_script": "skills/issue-brief/scripts/verify_issue_format.py",
        "l1_entry": "skills/issue-brief/SKILL.md",
    },
    "knowledge-digest": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("research_primary", "explorer"),
        "reference_roles": ("planner", "research_co"),
        "reference_hint": "日常概念/视频脚本拆解与 Personal Knowledge Vault (TL;DR + FAQ) 沉淀",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/knowledge-digest/SKILL.md",
    },
    "save-tool": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("explorer",),
        "reference_roles": ("planner", "designer", "research_primary"),
        "reference_hint": "工具/仓库/链接零执行收藏、Hybrid RAG 去重检索与灵感雷达",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/save-tool/SKILL.md",
    },
    "story-craft": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("planner", "research_primary"),
        "reference_roles": ("explorer", "research_co"),
        "reference_hint": "从已验收 Handoff 证据链抽取四元素叙事、脱敏博客与发布状态盘点",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/story-craft/SKILL.md",
    },
    "nas-smart-home": {
        "attach_to": "ops_board",
        "stacks": (),
        "primary_roles": ("mechanical", "explorer"),
        "reference_roles": ("planner",),
        "reference_hint": "脱敏 NAS 存储架构、Alist 增量媒体同步与智能家居拓扑参考",
        "trigger_mode": "standalone",
        "l1_entry": "skills/nas-smart-home/SKILL.md",
    },
    # --- meta_rsi ---
    "skill-contract": {
        "attach_to": "meta_rsi",
        "stacks": ("python",),
        "primary_roles": ("code_reviewer", "mechanical", "team_lead"),
        "reference_roles": ("writer", "planner"),
        "reference_hint": "技能包渐进式披露四道防爆阀门 (audit/eval/hygiene-facts) 与孤儿锁",
        "trigger_mode": "gate_first",
        "gate_script": "skills/skill-contract/scripts/skill_contract.py",
        "l1_entry": "skills/skill-contract/SKILL.md",
    },
    "skill-retro": {
        "attach_to": "meta_rsi",
        "stacks": (),
        "primary_roles": ("team_lead", "planner", "research_primary"),
        "reference_roles": ("code_reviewer", "arbitration"),
        "reference_hint": "3 阶段 Skill 渐进自演进、Handoff 蒸馏与采纳率/冗余消融",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/skill-retro/SKILL.md",
    },
    "agent-retro": {
        "attach_to": "meta_rsi",
        "stacks": (),
        "primary_roles": ("team_lead", "research_primary", "arbitration"),
        "reference_roles": ("planner", "code_reviewer"),
        "reference_hint": "6 层多智能体轨迹首错归因、工具死循环摩擦诊断与 R10 丢失探针",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/agent-retro/SKILL.md",
    },
    "retro-loop": {
        "attach_to": "meta_rsi",
        "stacks": ("python",),
        "primary_roles": ("planner", "research_primary", "team_lead"),
        "reference_roles": ("explorer",),
        "reference_hint": "基于 aidata L1-L4 发现产品/工程异常、3 把物理锁与 proposals 回流",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/retro-loop/SKILL.md",
    },
    "aidash-metrics": {
        "attach_to": "meta_rsi",
        "stacks": ("python",),
        "primary_roles": ("planner", "writer", "explorer"),
        "reference_roles": ("designer", "code_reviewer"),
        "reference_hint": "AIDash AI 指标与 aidata (L1_raw -> L5_apps) 血缘先于 UI 门禁",
        "trigger_mode": "prompt_on_demand",
        "l1_entry": "skills/aidash-metrics/SKILL.md",
    },
    # --- standalone ---
    "agent-bootstrap": {
        "attach_to": "standalone",
        "stacks": (),
        "primary_roles": ("mechanical", "explorer"),
        "reference_roles": ("planner", "team_lead"),
        "reference_hint": "跨 Agent ~/.agents 挂载、网关配置与 symlink 自愈",
        "trigger_mode": "standalone",
        "l1_entry": "skills/agent-bootstrap/SKILL.md",
    },
    "deep-research": {
        "attach_to": "standalone",
        "stacks": (),
        "primary_roles": ("research_primary", "research_co", "research_arbiter"),
        "reference_roles": ("planner", "explorer"),
        "reference_hint": "多源深度调研、主源交叉核查、置信度分级与对抗性验证",
        "trigger_mode": "standalone",
        "l1_entry": "skills/deep-research/SKILL.md",
    },
    "asset-screener": {
        "attach_to": "standalone",
        "stacks": (),
        "primary_roles": ("research_primary", "explorer"),
        "reference_roles": ("planner", "research_co"),
        "reference_hint": "客观基金/ETF/黄金/债券筛选、晨星评级与估值分位分析",
        "trigger_mode": "standalone",
        "l1_entry": "skills/asset-screener/SKILL.md",
    },
    "portfolio-advisor": {
        "attach_to": "standalone",
        "stacks": (),
        "primary_roles": ("research_primary", "explorer"),
        "reference_roles": ("planner",),
        "reference_hint": "个人持仓账本诊断、FIFO 免赎回费窗口与全天候哑铃调仓",
        "trigger_mode": "standalone",
        "l1_entry": "skills/portfolio-advisor/SKILL.md",
    },
}


def resolve_cli_role_alias(role: str | None) -> tuple[str, str | None]:
    """Boundary-only CLI/router helper: maps entry aliases (`m2 -> planner`, `m3 -> planner`,
    `specialist -> explorer`, etc.) to canonical runtime roles and returns `(canonical_role, alias_used)`.
    """
    raw = str(role or "").strip().lower().replace("-", "_")
    if not raw:
        return "", None
    resolved = CLI_ROLE_ALIAS_MAP.get(raw, raw)
    canonical = normalize_role(resolved)
    return canonical, (raw if raw != canonical else None)


def normalize_role(role: str | None) -> str:
    """Strictly validate a canonical role against `runtime-profiles.yaml`.

    Rejects CLI entry aliases (`m2`, `m3`, `specialist`, etc.) and unknown roles;
    CLI/router callers must normalize aliases at their boundary via `resolve_cli_role_alias()`.
    """
    raw = str(role or "").strip().lower().replace("-", "_")
    if not raw:
        return ""
    canonical_roles = load_runtime_canonical_roles()
    if raw not in canonical_roles:
        raise ValueError(
            f"Unsupported non-canonical role '{role}'; expected exact runtime-profiles.yaml role: "
            f"{', '.join(sorted(canonical_roles))}"
        )
    return raw


def get_skill_meta(skill_name: str) -> dict[str, Any]:
    """Return a shallow copy of a skill's tree metadata, or empty dict if unregistered."""
    meta = SKILL_TREE_METADATA.get(str(skill_name or "").strip())
    return dict(meta) if isinstance(meta, dict) else {}


def _stack_matches(
    skill_stacks: Sequence[str],
    active_stacks: set[str],
    *,
    repo_scoped: bool = False,
) -> bool:
    if not skill_stacks:
        return True
    if not active_stacks:
        return not repo_scoped
    return bool({s.lower() for s in skill_stacks} & active_stacks)


def resolve_role_skill_layers(
    role: str,
    *,
    detected_stacks: Sequence[str] = (),
    repo_scoped: bool = False,
    candidate_skills: Sequence[str] | None = None,
    skill_descriptions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Partition skills into `primary_skills`, `reference_index`, `gate_first_scripts`, and `filtered_out`
    for an exact canonical `runtime-profiles.yaml` role under the detected tech stacks.
    """
    norm_role = normalize_role(role)
    active_stacks = {str(s).strip().lower() for s in detected_stacks if str(s).strip()}
    desc_map = skill_descriptions or {}

    if candidate_skills is None:
        pool = list(SKILL_TREE_METADATA.keys())
    else:
        pool = []
        seen_pool: set[str] = set()
        for sk in candidate_skills:
            name = str(sk).strip()
            if name and name not in seen_pool:
                seen_pool.add(name)
                pool.append(name)
        if active_stacks:
            for sk, meta in SKILL_TREE_METADATA.items():
                if sk in seen_pool:
                    continue
                sk_stacks = meta.get("stacks") or ()
                if sk_stacks and _stack_matches(sk_stacks, active_stacks, repo_scoped=repo_scoped):
                    if norm_role in (meta.get("primary_roles") or ()) or norm_role in (meta.get("reference_roles") or ()):
                        seen_pool.add(sk)
                        pool.append(sk)

    primary_skills: list[dict[str, Any]] = []
    reference_index: list[dict[str, Any]] = []
    gate_first_scripts: list[dict[str, Any]] = []
    downstream_handoff: list[dict[str, Any]] = []
    filtered_out: list[str] = []
    seen_gates: set[str] = set()

    for sk in pool:
        meta = SKILL_TREE_METADATA.get(sk)
        if not meta:
            filtered_out.append(sk)
            continue
        sk_stacks = tuple(meta.get("stacks") or ())
        stack_ok = _stack_matches(sk_stacks, active_stacks, repo_scoped=repo_scoped)
        if sk_stacks and not stack_ok:
            filtered_out.append(sk)
            continue

        p_roles = tuple(meta.get("primary_roles") or ())
        r_roles = tuple(meta.get("reference_roles") or ())
        t_mode = str(meta.get("trigger_mode") or "prompt_on_demand")
        gate_script = str(meta.get("gate_script") or "")
        hint = str(meta.get("reference_hint") or desc_map.get(sk) or "")
        l1_entry = str(meta.get("l1_entry") or f"skills/{sk}/SKILL.md")

        if norm_role in p_roles:
            primary_skills.append({
                "skill": sk,
                "attach_to": meta["attach_to"],
                "stacks": list(sk_stacks),
                "trigger_mode": t_mode,
                "role_desc": desc_map.get(sk) or hint,
                "l1_entry": l1_entry,
                **({"gate_script": gate_script} if gate_script else {}),
            })
            if t_mode == "gate_first" and gate_script and gate_script not in seen_gates:
                seen_gates.add(gate_script)
                gate_first_scripts.append({"skill": sk, "script": gate_script, "trigger_mode": t_mode, "hint": hint})
        elif norm_role in r_roles:
            reference_index.append({
                "skill": sk,
                "attach_to": meta["attach_to"],
                "stacks": list(sk_stacks),
                "trigger_mode": t_mode,
                "hint": hint,
                "l1_entry": l1_entry,
            })
            if t_mode == "gate_first" and gate_script and gate_script not in seen_gates:
                seen_gates.add(gate_script)
                gate_first_scripts.append({"skill": sk, "script": gate_script, "trigger_mode": t_mode, "hint": hint})
            if norm_role == "planner" and any(r in p_roles for r in ("writer", "code_reviewer", "designer")):
                downstream_handoff.append({
                    "skill": sk,
                    "target_roles": [r for r in p_roles if r in {"writer", "code_reviewer", "designer", "fresh_eyes", "mechanical"}],
                    "hint": hint,
                })
        else:
            filtered_out.append(sk)
            if norm_role == "planner" and any(r in p_roles for r in ("writer", "code_reviewer", "designer", "mechanical")):
                downstream_handoff.append({
                    "skill": sk,
                    "target_roles": [r for r in p_roles if r in {"writer", "code_reviewer", "designer", "fresh_eyes", "mechanical"}],
                    "hint": hint,
                })
                if t_mode == "gate_first" and gate_script and gate_script not in seen_gates:
                    seen_gates.add(gate_script)
                    gate_first_scripts.append({"skill": sk, "script": gate_script, "trigger_mode": t_mode, "hint": hint})

    return {
        "role": norm_role,
        "repo_scoped": bool(repo_scoped),
        "detected_stacks": list(detected_stacks),
        "primary_skills": primary_skills,
        "reference_index": reference_index,
        "gate_first_scripts": gate_first_scripts,
        "downstream_handoff": downstream_handoff,
        "filtered_out": filtered_out,
    }


def apply_role_layering_to_manifest(
    manifest: Mapping[str, Any],
    *,
    role: str,
    repo_scoped: bool = False,
    requested_role_alias: str | None = None,
) -> dict[str, Any]:
    """Enrich a `build_reuse_manifest` payload with role-affinity layering for an exact canonical role."""
    out = dict(manifest)
    raw_skills = [
        item for item in (manifest.get("must_reuse_skills") or [])
        if isinstance(item, Mapping) and str(item.get("skill") or "").strip()
    ]
    desc_map = {str(item["skill"]).strip(): str(item.get("role") or "") for item in raw_skills}
    candidate_slugs = [str(item["skill"]).strip() for item in raw_skills]
    detected_stacks = [str(s) for s in (manifest.get("detected_stacks") or []) if str(s).strip()]

    layered = resolve_role_skill_layers(
        role,
        detected_stacks=detected_stacks,
        repo_scoped=repo_scoped,
        candidate_skills=candidate_slugs,
        skill_descriptions=desc_map,
    )
    norm_role = layered["role"]
    primary_skills = layered["primary_skills"]
    reference_index = layered["reference_index"]
    gate_first_scripts = layered["gate_first_scripts"]
    downstream_handoff = layered["downstream_handoff"]

    clean_query = str(manifest.get("query") or manifest.get("task_query") or "")
    matched_kits = list(manifest.get("must_reuse_shared_kits") or [])
    matched_scripts = list(manifest.get("must_reuse_scripts") or [])
    blind_critique = manifest.get("zero_hint_blind_critique") or {}

    md_lines = [
        f"## ♻️ 必复用现成资产（禁止重造 · 角色 `{norm_role}`）",
        f"- **任务范围**：{clean_query}",
    ]
    if detected_stacks:
        md_lines.append(f"- **探测技术栈 (`detected_stacks`)**：{', '.join(f'`{s}`' for s in detected_stacks)}")

    if primary_skills:
        pri_md = "；".join(f"`{it['skill']}`（{it['role_desc']}）" for it in primary_skills)
        md_lines.append(f"- **本角色必带 Skills (`primary_skills`)**：{pri_md}")
    else:
        md_lines.append("- **本角色必带 Skills (`primary_skills`)**：无强绑定（保持轻量聚焦，按需查看下方轻索引）")

    if reference_index:
        md_lines.append("- **跨界能力轻索引 (`reference_index`，1 行摘要按需拉取，不锁死)**：")
        for ref in reference_index:
            md_lines.append(f"  - `{ref['skill']}`：{ref['hint']}（按需读 `{ref['l1_entry']}`）")

    if norm_role == "planner" and downstream_handoff:
        handoff_md = "；".join(f"`{it['skill']}` → [{','.join(it['target_roles'])}]" for it in downstream_handoff)
        md_lines.append(f"- **透传给下游执行角色的清单 (`downstream_handoff`)**：{handoff_md}")

    if gate_first_scripts:
        gate_md = "；".join(f"`{g['script']}`（`{g['skill']}`）" for g in gate_first_scripts)
        md_lines.append(f"- **0-Token 门禁优先脚本 (`gate_first_scripts`，改代码/提审自动跑，全绿省 Token)**：{gate_md}")

    if norm_role != "planner":
        if matched_kits:
            kits_md = "；".join(f"`{it['kit']}` · {it['component']}" for it in matched_kits)
            md_lines.append(f"- **必复用 Shared 组件 (`must_reuse_shared_kits`)**：{kits_md}")
        if matched_scripts and norm_role not in {"designer", "fresh_eyes"}:
            scripts_md = "；".join(f"`{it['script']}`（`{it['symbol']}`）" for it in matched_scripts)
            md_lines.append(f"- **必复用确定性脚本 (`must_reuse_scripts`)**：{scripts_md}")

    rule_txt = str(blind_critique.get("rule") or "")
    audit_txt = str(blind_critique.get("post_flight_audit") or "")
    if rule_txt:
        md_lines.append(f"- **一句盲测法与事后审计**：{rule_txt}（{audit_txt}）。")

    out["role"] = norm_role
    if requested_role_alias and requested_role_alias != norm_role:
        out["requested_role_alias"] = requested_role_alias
    out["primary_skills"] = primary_skills
    out["reference_index"] = reference_index
    out["gate_first_scripts"] = gate_first_scripts
    if norm_role == "planner":
        out["downstream_handoff"] = downstream_handoff
    out["reuse_manifest_markdown"] = "\n".join(md_lines)
    return out


def maybe_log_manifest_adoption(
    manifest: dict[str, Any], *, clean_query: str, role: str | None = None,
    log_adoption: bool | None = None, adoption_surface: str = "howto",
    adoption_log_path: str | Path | None = None, session_id: str | None = None,
) -> str | None:
    """Fail-open adoption logging hook invoked by `howto_flow.generate_reuse_manifest`."""
    try:
        from skill_adoption_log import compute_query_fingerprint, generate_recommendation_id, record_recommendation, should_auto_log
        if not (bool(log_adoption) if log_adoption is not None else should_auto_log(log_path=adoption_log_path)):
            return None
        rec_id = str(manifest.get("recommendation_id") or "") or generate_recommendation_id()
        src_list = manifest.get("primary_skills" if role else "must_reuse_skills") or []
        pri = [str(it["skill"]) for it in src_list if isinstance(it, Mapping) and it.get("skill")]
        refs = [str(it["skill"]) for it in (manifest.get("reference_index") or []) if isinstance(it, Mapping) and it.get("skill")]
        gates = [str(it["script"]) for it in (manifest.get("gate_first_scripts") or []) if isinstance(it, Mapping) and it.get("script")]
        res = record_recommendation(
            surface=adoption_surface, role=str(manifest.get("role") or "unscoped"),
            stacks=list(manifest.get("detected_stacks") or []), primary_skills=pri,
            reference_skills=refs, gate_scripts=gates,
            query_fingerprint=compute_query_fingerprint(clean_query),
            recommendation_id=rec_id, session_id=session_id, log_path=adoption_log_path,
        )
        if res.get("ok"):
            manifest["recommendation_id"] = res["recommendation_id"]
            return str(res["recommendation_id"])
    except Exception:
        pass
    return None


def build_skill_tree(
    *,
    role: str | None = None,
    detected_stacks: Sequence[str] = (),
    repo_dir: str | Path | None = None,
    repo_scoped: bool | None = None,
) -> dict[str, Any]:
    """Build structured JSON and readable ASCII/Unicode tree view for all 31 canonical skills."""
    norm_role = normalize_role(role) if role else ""
    active_stacks = [str(s).strip().lower() for s in detected_stacks if str(s).strip()]
    is_repo_scoped = bool(repo_dir) if repo_scoped is None else bool(repo_scoped)

    branches: list[dict[str, Any]] = []
    for branch_id in VALID_ATTACH_TO:
        branch_skills = [
            {
                "skill": sk,
                "attach_to": meta["attach_to"],
                "stacks": list(meta.get("stacks") or ()),
                "primary_roles": list(meta.get("primary_roles") or ()),
                "reference_roles": list(meta.get("reference_roles") or ()),
                "reference_hint": str(meta.get("reference_hint") or ""),
                "trigger_mode": str(meta.get("trigger_mode") or "prompt_on_demand"),
                "l1_entry": str(meta.get("l1_entry") or f"skills/{sk}/SKILL.md"),
                **({"gate_script": meta["gate_script"]} if meta.get("gate_script") else {}),
            }
            for sk, meta in SKILL_TREE_METADATA.items()
            if meta.get("attach_to") == branch_id
        ]
        branches.append({
            "branch": branch_id,
            "label": BRANCH_LABELS.get(branch_id, branch_id),
            "skill_count": len(branch_skills),
            "skills": branch_skills,
        })

    role_view = (
        resolve_role_skill_layers(norm_role, detected_stacks=active_stacks, repo_scoped=is_repo_scoped)
        if norm_role
        else None
    )
    text = _format_tree_text(
        branches=branches,
        role=norm_role or None,
        detected_stacks=active_stacks,
        repo_dir=str(repo_dir) if repo_dir else None,
        repo_scoped=is_repo_scoped,
        role_view=role_view,
    )
    payload: dict[str, Any] = {
        "ok": True,
        "mode": "tree",
        "total_skills": len(SKILL_TREE_METADATA),
        "branch_count": len(branches),
        "repo_scoped": is_repo_scoped,
        "detected_stacks": active_stacks,
        "role": norm_role or None,
        "branches": branches,
        "text": text,
    }
    if role_view is not None:
        payload["role_view"] = role_view
    return payload


def _format_tree_text(
    *,
    branches: Sequence[dict[str, Any]],
    role: str | None,
    detected_stacks: Sequence[str],
    repo_dir: str | None,
    repo_scoped: bool,
    role_view: Mapping[str, Any] | None,
) -> str:
    total = sum(int(b.get("skill_count") or 0) for b in branches)
    header_parts = [f"Elastic Skill Mount Tree ({total} canonical skills)"]
    if role:
        header_parts.append(f"role={role}")
    if detected_stacks:
        header_parts.append(f"stacks=[{', '.join(detected_stacks)}]")
    elif repo_scoped:
        header_parts.append("stacks=[unknown:fail-closed]")
    lines: list[str] = [" · ".join(header_parts)]
    if repo_dir:
        lines.append(f"  repo_dir: {repo_dir}")

    if role and isinstance(role_view, Mapping):
        primary = role_view.get("primary_skills") or []
        ref_idx = role_view.get("reference_index") or []
        gates = role_view.get("gate_first_scripts") or []
        filtered = role_view.get("filtered_out") or []
        lines.append("")
        lines.append(f"├── ★ primary ({len(primary)} · 默认必带)")
        for idx, item in enumerate(primary):
            prefix = "│   └── " if idx == len(primary) - 1 else "│   ├── "
            st = f"[{','.join(item['stacks'])}]" if item.get("stacks") else "[any]"
            gm = " [gate_first]" if item.get("trigger_mode") == "gate_first" else ""
            lines.append(f"{prefix}{item['skill']} {st}{gm} — {item.get('role_desc', '')}")
        lines.append(f"├── 📎 reference_index ({len(ref_idx)} · 同栈跨界 1 行轻索引，按需拉取不锁死)")
        for idx, item in enumerate(ref_idx):
            prefix = "│   └── " if idx == len(ref_idx) - 1 else "│   ├── "
            st = f"[{','.join(item['stacks'])}]" if item.get("stacks") else "[any]"
            lines.append(f"{prefix}{item['skill']} {st} — {item.get('hint', '')} ({item.get('l1_entry', '')})")
        lines.append(f"├── 🛡️ gate_first ({len(gates)} · 0-Token 脚本兜底，违规才提示抽屉)")
        for idx, item in enumerate(gates):
            prefix = "│   └── " if idx == len(gates) - 1 else "│   ├── "
            lines.append(f"{prefix}{item['skill']} -> {item['script']}")
        lines.append(f"└── 🔇 filtered_out ({len(filtered)} · 当前角色/栈不打扰)")
        if filtered:
            lines.append(f"    {', '.join(filtered)}")
        return "\n".join(lines) + "\n"

    for b_idx, branch in enumerate(branches):
        is_last_branch = b_idx == len(branches) - 1
        b_conn = "└── " if is_last_branch else "├── "
        c_indent = "    " if is_last_branch else "│   "
        lines.append(f"{b_conn}{branch['branch']} ({branch['skill_count']}) — {branch['label']}")
        skills = branch.get("skills") or []
        for s_idx, sk in enumerate(skills):
            s_conn = "└── " if s_idx == len(skills) - 1 else "├── "
            st = f"[{','.join(sk['stacks'])}]".replace(" ", "") if sk.get("stacks") else "[any]"
            p_str = ",".join(sk.get("primary_roles") or ())
            r_str = ",".join(sk.get("reference_roles") or ())
            tm = sk.get("trigger_mode") or "prompt_on_demand"
            tm_badge = f"⚡{tm}" if tm == "gate_first" else tm
            lines.append(f"{c_indent}{s_conn}{sk['skill']} {st} ({tm_badge}) · primary:[{p_str}] · ref:[{r_str}]")

    return "\n".join(lines) + "\n"
