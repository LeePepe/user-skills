#!/usr/bin/env python3
"""Minimalist dual-layer flow & self-evolution map (--map), Jev anomaly sink triage (--sink-triage), and pre-flight reuse manifest (--reuse-manifest)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
import webbrowser
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_ROOT = SCRIPT_DIR.parents[1]
CONTRACT_SCRIPTS_DIR = SKILLS_ROOT / "skill-contract" / "scripts"
if str(CONTRACT_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(CONTRACT_SCRIPTS_DIR))
from skill_runtime.cli_contract import redact_obj, redact_text  # noqa: E402
from howto_sink_scope import SINK_TIER_VALID_CRITERIA, is_cross_app_mechanism as _is_cross_app_mechanism
from howto_positive_sink import blind_obviousness_check, triage_positive_sink, main as _sink_main

JEV_CLIENT_PATH = SKILLS_ROOT / "team-lead" / "scripts" / "jev_client.py"
DEFAULT_MAP_OUTPUT = Path("/tmp/howto-flow-map.html")

FLOW_MAP_SCENARIOS: dict[str, list[dict[str, Any]]] = {
    "app": [
        {"id": "s1", "step": "01 · 立项", "title": "想法与 Spec 冻结", "oneLiner": "一句话想法经拷问澄清，冻结 spec.md 与 Linear 单据", "howto": "I7 入口 ➔ G1 任务 ➔ E5 预检", "skills": ["personal-m2-assistant", "m2-dispatcher", "grilling", "linear-board"], "shared": ["Cindy / Herdr", "Linear TIA-463", "Falcon :19823"], "output": "handoff/<goal>/spec.md"},
        {"id": "s2", "step": "02 · 设计", "title": "120Hz 预览与架构", "oneLiner": "提取 60-30-10 色板，本地原生 PreviewHost 选型与深模块拆解", "howto": "E6 架构拆解 ➔ E7 视觉设计", "skills": ["design-studio", "my-designer", "codebase-design"], "shared": ["shared-design-system", "PreviewHostKit", "Falcon score"], "output": "design.md 四表 + Preview 胜出方案"},
        {"id": "s3", "step": "03 · 编码", "title": "Worktree 并发实现", "oneLiner": "M1 按波次在独立 Worktree 派发 Writer 实现代码与单测", "howto": "E1/E3 ➔ E4a 预筛 ➔ E4 编码", "skills": ["team-lead", "xcode-cli", "ios-concurrency-swiftui", "ios-architecture-testing"], "shared": ["shared-swift-kits", "shared-telemetry", "Worktree 隔离"], "output": "代码分支 + 单测通过"},
        {"id": "s4", "step": "04 · 验收", "title": "真机 QA 与异构审查", "oneLiner": "无侵入运行态探查（遮挡/掉帧）+ 跨厂商 Reviewer 签发 R10", "howto": "E9 6DQ验证 ➔ E10 PR ➔ E11 审查", "skills": ["apple-qa-explorer", "ios-debugging-performance", "code-review", "repo-kit"], "shared": ["shared-ci", "AXUIElement / xctrace", "Astra 独立裁判"], "output": "R10 审查回执 + QA 截图证据"},
        {"id": "s5", "step": "05 · 发布", "title": "打包上线与遥测回流", "oneLiner": "合并清理分支，签名推送真机/TestFlight，运行数据入仓", "howto": "E12 发布 ➔ E8 遥测 ➔ G2 监控", "skills": ["xcode-cli (Fastlane)", "aidash-metrics", "story-craft"], "shared": ["Fastlane 签名", "aidata L1-L5 数仓", "AIDash"], "output": "TestFlight 包 + aidata 轨迹"},
    ],
    "skill": [
        {"id": "s1", "step": "01 · 定位", "title": "查图谱与定边界", "oneLiner": "跑 howto_flow 查 40 节点，判断是扩现有抽屉还是新建 Skill", "howto": "howto_flow.py --lookup", "skills": ["howto", "workflow-hub", "grilling"], "shared": ["how-to-nodes.md", "aidata"], "output": "五元组或下沉落点"},
        {"id": "s2", "step": "02 · 分层", "title": "L0/L1/L2 渐进设计", "oneLiner": "薄入口写 SKILL.md，厚案例进 references/，死规则写脚本", "howto": "P7 Make Skill", "skills": ["skill-contract", "codebase-design"], "shared": ["skill_runtime", "四阀门预算"], "output": "目录契约与脚本接口"},
        {"id": "s3", "step": "03 · 实现", "title": "单技能隔离改写", "oneLiner": "每个 Skill 独立 Worktree 修改，接入 jev_client 快思考", "howto": "E4 单技能隔离实现", "skills": ["team-lead", "skill-contract"], "shared": ["jev_client.py", "Falcon Source Key"], "output": "SKILL.md + CLI + 单测"},
        {"id": "s4", "step": "04 · 门禁", "title": "Audit & Eval 校验", "oneLiner": "跑 audit --strict 与 eval --strict 验证触发边界零退化", "howto": "E9 验证 ➔ E11 异构审查", "skills": ["skill-contract", "code-review", "repo-kit"], "shared": ["eval-cases.json", "./scripts/verify"], "output": "全绿回执 R10"},
        {"id": "s5", "step": "05 · 挂载", "title": "跨端同步生效", "oneLiner": "合入主干并挂载 ~/.agents，全客户端即刻可用", "howto": "agent-bootstrap", "skills": ["agent-bootstrap", "m2-dispatcher"], "shared": ["~/.agents/skills", "iCloud Sync"], "output": "全局生效技能"},
    ],
    "daily": [
        {"id": "s1", "step": "01 · 采集", "title": "静默汇聚多源信号", "oneLiner": "拉取昨日完成、邮件、外部好文与持仓账本（零弹窗打扰）", "howto": "I1/I2 信号 ➔ P4/P5", "skills": ["linear-board", "knowledge-digest", "save-tool"], "shared": ["workiq", "autopilot_watchdog"], "output": "标准化原始切片"},
        {"id": "s2", "step": "02 · 判别", "title": "Falcon/Raven 快思考", "oneLiner": "70-500ms 毫秒级分桶打分，仅 0.3~0.7 灰区唤醒大模型", "howto": "I3 Classify (SystemOne)", "skills": ["howto", "team-lead (jev_client)"], "shared": ["Falcon :19823", "Raven :7024"], "output": "choice/noul/score 决策"},
        {"id": "s3", "step": "03 · 提炼", "title": "生成日报 / 知识卡 / 调仓", "oneLiner": "产出极简日报、TL;DR+FAQ 知识卡或全天候哑铃调仓单", "howto": "I4 摘要 ➔ P5 拆解", "skills": ["knowledge-digest", "asset-screener", "portfolio-advisor"], "shared": ["Financial CLI", "Morningstar/AkShare"], "output": "结构化结论"},
        {"id": "s4", "step": "04 · 落盘", "title": "写入 Linear 与四大库", "oneLiner": "更新 TIA 日报与 Personal Vault（物理隔离不串库）", "howto": "I5 通知 ➔ Vault 归档", "skills": ["linear-board", "save-tool", "knowledge-digest"], "shared": ["Linear TIA", "Personal Vaults"], "output": "待拍板单据 & 知识索引"},
        {"id": "s5", "step": "05 · 顺推", "title": "勾选派单与公开叙事", "oneLiner": "勾 [x] 或 @bot 自动拉起 M2 干活；批准后脱敏发博客", "howto": "G1 任务派发 ➔ P6 博客", "skills": ["personal-m2-assistant", "story-craft"], "shared": ["Herdr Bot Bridge", "leepepe.github.io"], "output": "新 Goal 或公开文章"},
    ],
}

SELF_EVOLUTION_LOOPS: tuple[dict[str, Any], ...] = (
    {"id": "l1", "type": "core", "status": "🟢 已建成", "name": "① 演化 Skill 与门禁", "dest": "反哺 Stage 02/03/04", "targets": ["s2", "s3", "s4"], "trigger": "Agent 绕路、报错或人打回重修", "how": "agent-retro (6层首错归因) + skill-retro ➔ skill-contract", "where": "下沉到对应 Skill 的 references/ 案例表（3-5行）或 scripts/ 静态门禁（<10ms）"},
    {"id": "l2", "type": "core", "status": "🟢 已建成", "name": "② 演化 Falcon/Raven 快思考", "dest": "反哺 Stage 01/02", "targets": ["s1", "s2"], "trigger": "falcon.sqlite 中的 0.3~0.7 灰区请求或 422 异常", "how": "Falcon UI ⌘Return 点 Star + sync-jev-stars 回放", "where": "下沉到 jev_client 题型 Criteria 与 eval-cases.json 黄金样本"},
    {"id": "l3", "type": "core", "status": "🟢 已建成", "name": "③ 演化产品与设计审美库", "dest": "反哺 Stage 01/02/05", "targets": ["s1", "s2", "s5"], "trigger": "120Hz PreviewHost 胜出方案 & aidata 异常指标", "how": "design-studio 测色板 + retro-loop 生成 proposals.jsonl", "where": "色板下沉 Design Vault；产品提案点 Star 回流 Linear TIA"},
    {"id": "l4", "type": "core", "status": "🟢 已建成", "name": "④ 演化个人认知与博客", "dest": "反哺 Stage 03/05", "targets": ["s3", "s5"], "trigger": "已验收 Handoff 证据链 & 外部深度文章/工具", "how": "story-craft + knowledge-digest + save-tool", "where": "下沉 Personal Vault（技术干货再抽入 iOS Skills）并脱敏发 Blog"},
    {"id": "l5", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑤ 演化 Shared 跨仓组件", "dest": "反哺 Stage 02/03", "targets": ["s2", "s3"], "trigger": ">=2 个 App 出现重复的无业务语义机制代码", "how": "codebase-design + code-review 完结扫描提议", "where": "只把「纯机制/Token/容器」下沉到 shared-design-system / shared-swift-kits（Mechanism vs Policy）"},
    {"id": "l6", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑥ 演化模型与 M2 路由", "dest": "反哺 Stage 01/03", "targets": ["s1", "s3"], "trigger": "aidata 统计各模型 V1-V5 一次通过率、耗时与拆单偏离", "how": "agent-retro 产出模型性价比画像", "where": "下沉更新 runtime-profiles.yaml 与 m2-domain-map.json"},
    {"id": "l7", "type": "backlog", "status": "📋 Backlog · TIA-1174", "name": "⑦ 真机异常转 QA 探针", "dest": "反哺 Stage 04", "targets": ["s4"], "trigger": "人或测试在真机/模拟器发现的 UI 遮挡、热区失灵、掉帧或状态异常", "how": "修完 Bug 后 AI 附「3行下沉提案卡」（--sink-triage）➔ 人拍板后由 apple-qa-explorer 固化", "where": "静态可查入 scripts/；通用几何/性能入 QA-001..008；特定状态入单仓单测"},
)

CRYSTALLIZATION_TIER_OPTIONS: tuple[dict[str, Any], ...] = (
    {"level": 0, "tier": "tier_0_none", "label": "[0] 仅修本次（一次性偶发/笔误，不下沉）", "criteria": "One-off typo, transient environment hiccup, or local mistake; fix locally without adding global rules."},
    {"level": 1, "tier": "tier_1_repo_test", "label": "[1] 补单仓单测（Repo 级业务状态机边界）", "criteria": "Repository-specific domain rule or state machine edge; add 1-3 unit tests in the current repo."},
    {"level": 2, "tier": "tier_2_skill_rule", "label": "[2] 扩现有 Skill 的 L1 案例抽屉（3-5行）或 L2 静态脚本（<10ms）", "criteria": "Cross-task static code/config/AST antipattern or workflow rule; sink into existing Skill references/ or scripts/."},
    {"level": 3, "tier": "tier_3_qa_or_shared", "label": "[3] 入 apple-qa-explorer 运行态探针（QA-001..008）或 shared-* 纯机制组件", "criteria": "Runtime UI geometry/hit-testing/frame-drop defect or reusable mechanism across >=2 apps with zero business policy."},
)

SINK_TRIAGE_QUESTIONS: dict[str, dict[str, Any]] = {
    "root_cause": {
        "type": "choice",
        "instructions": "Select the primary technical root cause category of the reported engineering anomaly.",
        "criteria": {
            "spec_gap": "Requirement omission, ambiguous specification, or one-off human typo",
            "static_antipattern": "Static source pattern, AST structure, modifier order, or build configuration defect",
            "cross_repo_shared_drift": "Missing or drifted shared scripts, git hooks, repo contracts, or CI gates across >=2 repositories",
            "runtime_ui_perf": "Runtime layout clipping, view overlap, hit-testing failure, frame drop, or shared UI mechanism defect",
            "domain_state_edge": "Application-specific state machine transition, domain boundary condition, or business rule edge case",
        },
    },
    "root_cause_valid": {
        "type": "noul",
        "instructions": "Does the input describe a concrete engineering anomaly, regression, or specification issue?",
    },
    "sink_tier": {
        "type": "choice",
        "instructions": "Select the most appropriate crystallization sink tier to prevent recurrence without rule bloat.",
        "criteria": {
            "tier_0_none": "One-off typo or transient issue requiring only the local fix",
            "tier_1_repo_test": "Single-app or single-repository domain state machine edge (e.g., workout heart-rate .unreachable or timer transition in one app) best covered by 1 to 3 repository unit tests",
            "tier_2_skill_rule": "Cross-task static pattern or workflow rule belonging in an existing Skill reference drawer or script gate",
            "tier_3_qa_or_shared": "Runtime UI geometry/performance probe in apple-qa-explorer, or zero-business-policy framework/connectivity mechanism explicitly shared across >=2 apps in shared-swift-kits",
        },
    },
    "sink_tier_valid": {
        "type": "noul",
        "instructions": "Is this a concrete engineering anomaly or defect that maps to one of the four recurrence-prevention sink tiers (tier_0_none, tier_1_repo_test, tier_2_skill_rule, or tier_3_qa_or_shared)?",
        "criteria": SINK_TIER_VALID_CRITERIA,
    },
    "reusability_score": {
        "type": "score",
        "instructions": "Rate the cross-task and cross-repository reusability of preventing this anomaly.",
        "criteria": ["none", "low", "medium", "high"],
    },
}

_TIER_TO_LEVEL: dict[str, int] = {item["tier"]: item["level"] for item in CRYSTALLIZATION_TIER_OPTIONS}
_LEVEL_TO_TIER: dict[int, str] = {item["level"]: item["tier"] for item in CRYSTALLIZATION_TIER_OPTIONS}

_TYPO_RE = re.compile(r"(?i)(?:\btypo\b|\btypos\b|\bspelling\b|\bone[-_\s]?off\b|笔误|拼写|打错字|手误|偶发笔误|一次性偶发|文案错字)")
_MULTI_REPO_CUE_RE = re.compile(
    r"(?i)(?:多个仓库|两个仓库|多仓库|多仓|跨仓|各仓库|所有仓库|全仓|(?:>=?\s*)?(?:[2-9]|[1-9]\d+)\s*个?\s*(?:仓库|repo)|"
    r"\bmultiple\s+repos(?:itories)?\b|\bcross[-_\s]?repo\b|\bacross\s+repos(?:itories)?\b)"
)
_KNOWN_REPO_NAME_RE = re.compile(r"(?i)\b(?:vitalstride|financial|aidash|voxpocket|user-skills|shared-[a-z0-9_*-]+)\b")
_SHARED_DRIFT_ASSET_RE = re.compile(
    r"(?i)(?:scripts/verify|\bverify\b|\.githooks|pre-push|\bhooks?\b|repo-contract\.json|"
    r"\brg-00[1-6]\b|shared-ci|sync-all|shared-[\w*-]+|提交检查|门禁|共用脚本|通用配置|共用组件|shared\s+(?:scripts?|components?|gates?))"
)
_SHARED_DRIFT_SYMPTOM_RE = re.compile(
    r"(?i)(?:缺失|缺少|漂移|失步|不同步|不一致|漏配|\b(?:missing|drift(?:ed|ing)?|absent|outdated|inconsistent)\b)"
)
_RUNTIME_UI_PERF_RE = re.compile(
    r"(?i)(?:遮挡|截断|掉帧|卡顿|画面塌陷|溢出|重叠|热区失灵|闪烁|白屏|帧率|真机异常|"
    r"\bclipping\b|\btruncated\b|\btruncation\b|\bhit[-_\s]?test(?:ing)?\b|\bhitch(?:es|ing)?\b|"
    r"\bframe[-_\s]?drop(?:s)?\b|\b120hz\b|\baxuielement\b|\bsafearea\b|\boverlap\b|\bqa-00[1-8]\b|"
    r"跨\s*app\s*通用|>=?\s*2\s*个\s*app|\bshared-(?:design-system|swift-kits|telemetry|ci)\b)"
)
_STATIC_ANTIPATTERN_RE = re.compile(
    r"(?i)(?:\.designTheme\b|\bdesignTheme\b|平行主题|主题切换|\.frame\b[^\n]{0,24}(?:热区|contentShape|外层)|"
    r"外层\s*\.frame\b|\bcontentShape\b|\bproject\.yml\b|漏配|\binfo\.plist\b|\bentitlements\b|"
    r"\b@AppStorage\b|\bUserDefaults\b|\bast\b|\bregex\b|\blint\b|静态(?:写法|检查|规则|门禁|反模式)|"
    r"写法反模式|配置漏配|\bantipattern\b|\banti-pattern\b|\bsendable\b|\bmainactor\b)"
)
_DOMAIN_STATE_EDGE_RE = re.compile(
    r"(?i)(?:\.unreachable\b|\bwatch\b|心率|未连接|等待采样|组间休息|计时|状态机|"
    r"\bfifo\b|赎回|业务(?:状态|规则|边界|逻辑)|单仓|\bstate[-_\s]?machine\b|\bdomain\b)"
)


def _is_cross_repo_shared_drift(text: str) -> bool:
    if not (_SHARED_DRIFT_ASSET_RE.search(text) and _SHARED_DRIFT_SYMPTOM_RE.search(text)):
        return False
    if _MULTI_REPO_CUE_RE.search(text):
        return True
    repo_matches = {m.group(0).lower() for m in _KNOWN_REPO_NAME_RE.finditer(text)}
    return len(repo_matches) >= 2


def _load_jev_client() -> Any:
    spec = importlib.util.spec_from_file_location("howto_jev_client_mod", JEV_CLIENT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load jev_client from {JEV_CLIENT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_anomaly_input(raw_input: str) -> dict[str, Any]:
    cleaned = str(raw_input or "").strip()
    if not cleaned:
        raise ValueError("anomaly input for --sink-triage must be non-empty")
    if cleaned.startswith("{") and cleaned.endswith("}"):
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            anomaly_text = str(
                parsed.get("anomaly")
                or parsed.get("text")
                or parsed.get("issue")
                or parsed.get("summary")
                or parsed.get("description")
                or ""
            ).strip()
            if not anomaly_text:
                raise ValueError("JSON input for --sink-triage must include non-empty 'anomaly' or 'text'")
            return {
                "anomaly": anomaly_text,
                "file": str(parsed.get("file") or parsed.get("path") or "").strip(),
                "repo": str(parsed.get("repo") or "").strip(),
                "stage": str(parsed.get("stage") or "").strip(),
                "raw": parsed,
            }
    return {"anomaly": cleaned, "file": "", "repo": "", "stage": "", "raw": cleaned}


def _recommend_target_and_reason(
    root_cause: str,
    sink_tier: str,
    anomaly_text: str,
    file_hint: str = "",
) -> tuple[str, str]:
    combined = f"{anomaly_text} {file_hint}".lower()
    if sink_tier == "tier_0_none":
        return (
            "仅修本次（一次性偶发/笔误，不改全局 Skill 或跨仓门禁）",
            "一次性拼写/偶发失误，无跨任务复用价值，够用即止防规则膨胀",
        )
    if sink_tier == "tier_1_repo_test":
        return (
            "当前 Repo 补 1–3 个业务状态机边界单测（仅当单仓专有知识极厚时建仓内 Repo-Bound Skill）",
            "特定业务状态转换或领域边界漏判，锁死在单仓状态机单测最稳妥",
        )
    if sink_tier == "tier_3_qa_or_shared":
        if root_cause == "cross_repo_shared_drift" or _is_cross_repo_shared_drift(combined):
            return (
                "收口至 shared-ci / shared-* 唯一共用脚本 + repo_gate_auditor.py sync-all（repo-kit sync-all）自动同步，严禁逐仓复制粘贴修补",
                "跨仓库（>=2 仓）共性脚本/门禁/Hook 缺失或漂移，必须收归 shared-ci 唯一事实源并一键全仓同步，禁止逐仓手改复制",
            )
        if _is_cross_app_mechanism(combined): return ("shared-swift-kits（跨 App Apple 框架/连接纯机制）或 apple-qa-explorer（连接状态运行态探针）", "框架可达性与断连不是同一状态；>=2 App 共性机制应共享，业务策略仍留单仓")
        if any(tok in combined for tok in ("shared-", ">=2", "跨 app", "跨仓", "纯机制")):
            return (
                "shared-design-system / shared-swift-kits（仅下沉 >=2 App 复用且零业务语义的纯机制 Mechanism）",
                "跨 App 重复出现的无业务语义机制代码，收口至 #shared 底座统一演进",
            )
        return (
            "apple-qa-explorer（固化至 QA-001..008 无侵入运行态几何/热区/掉帧探针）",
            "运行态布局几何遮挡、点击热区或帧率退化，静态正则难以覆盖，需真机/模拟器运行态探针拦截",
        )
    # tier_2_skill_rule: respect Role & Domain Purity (Worker skills own code/build/AST; my-designer owns pure UX/visual spec)
    if any(tok in combined for tok in ("project.yml", "info.plist", "entitlements", "xcodebuild", "签名")):
        skill_target = "xcode-cli（扩 references/ 工程配置抽屉或 skills/xcode-cli/scripts/classify_changes.py 静态预检）"
    elif any(tok in combined for tok in ("designtheme", "平行主题", "颜色", "色板", "对比度", "留白", "visual traceback")):
        skill_target = "howto / my-designer（扩 references/appearance-ledger.md 视觉契约与 howto_guard.py 静态门禁）"
    elif any(tok in combined for tok in (".frame", "contentshape", "swiftui", "sendable", "mainactor", "@appstorage")):
        skill_target = "ios-concurrency-swiftui（扩 references/ 3–5 行反模式案例表或 scripts/ <10ms AST/正则门禁）"
    else:
        skill_target = "对应领域现有 Skill 的 references/ 案例表（3–5行）或 scripts/ 静态门禁（<10ms；禁盲拆新 Skill）"
    reason_map = {
        "static_antipattern": "跨任务可复现的静态写法/配置反模式，可由 <10ms 静态脚本或 L1 案例表确定性拦截",
        "cross_repo_shared_drift": "跨仓库共性脚本/门禁/配置漂移，必须收口至 shared-ci + repo-kit sync-all 统一同步",
        "spec_gap": "前置契约或流程规则缺口，适合补入现有 Skill 的 L1 检查表",
        "runtime_ui_perf": "跨任务 UI/性能约束缺口，下沉至对应 Skill 门禁",
        "domain_state_edge": "跨项目共性状态边界模式，浓缩为现有 Skill L1 3–5 行案例卡",
    }
    return skill_target, reason_map.get(root_cause, reason_map["static_antipattern"])


def _deterministic_heuristic(anomaly_text: str, file_hint: str = "") -> tuple[str, str, float]:
    combined = f"{anomaly_text} {file_hint}".strip()
    if _is_cross_repo_shared_drift(combined):
        return "cross_repo_shared_drift", "tier_3_qa_or_shared", 1.0
    if _is_cross_app_mechanism(combined):
        return "domain_state_edge", "tier_3_qa_or_shared", 1.0
    if _TYPO_RE.search(combined) and not _STATIC_ANTIPATTERN_RE.search(combined) and not _RUNTIME_UI_PERF_RE.search(combined):
        return "spec_gap", "tier_0_none", 0.0
    if _STATIC_ANTIPATTERN_RE.search(combined):
        return "static_antipattern", "tier_2_skill_rule", round(2 / 3, 4)
    if _RUNTIME_UI_PERF_RE.search(combined):
        return "runtime_ui_perf", "tier_3_qa_or_shared", 1.0
    if _DOMAIN_STATE_EDGE_RE.search(combined):
        return "domain_state_edge", "tier_1_repo_test", round(1 / 3, 4)
    return "spec_gap", "tier_1_repo_test", round(1 / 3, 4)


def _extract_choice(ans: Any, valid_keys: Mapping[str, Any]) -> str | None:
    if isinstance(ans, str) and ans in valid_keys:
        return ans
    if isinstance(ans, Mapping):
        choice = ans.get("choice") or ans.get("answer") or ans.get("value")
        if isinstance(choice, str) and choice in valid_keys:
            return choice
    return None


def _extract_noul(ans: Any) -> float | None:
    if isinstance(ans, bool):
        return None
    if isinstance(ans, (int, float)):
        val = float(ans)
        return val if 0.0 <= val <= 1.0 else None
    if isinstance(ans, Mapping):
        raw = ans.get("noul", ans.get("probability", ans.get("value")))
        if isinstance(raw, bool):
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        return val if 0.0 <= val <= 1.0 else None
    return None


def triage_anomaly_sink(
    raw_input: str,
    *,
    mock_jev_json: Any = None,
) -> dict[str, Any]:
    parsed_state = _parse_anomaly_input(raw_input)
    anomaly_text = parsed_state["anomaly"]
    file_hint = parsed_state["file"]
    jev_mod = _load_jev_client()

    state_payload = {
        "anomaly": anomaly_text,
        "file": file_hint,
        "repo": parsed_state["repo"],
        "stage": parsed_state["stage"],
    }
    raw_jev = jev_mod.jev_decide(
        state=state_payload,
        questions=SINK_TRIAGE_QUESTIONS,
        agent_role="howto",
        goal_id="howto-sink-triage",
        mock_response=mock_jev_json,
    )

    h_cause, h_tier, h_score = _deterministic_heuristic(anomaly_text, file_hint)
    jev_source = "deterministic_fallback"
    root_cause = h_cause
    sink_tier = h_tier
    reusability_score = h_score

    if isinstance(raw_jev, Mapping):
        answers = raw_jev.get("answers") if isinstance(raw_jev.get("answers"), Mapping) else raw_jev
        rc_valid = _extract_noul(answers.get("root_cause_valid"))
        st_valid = _extract_noul(answers.get("sink_tier_valid"))
        rc_choice = _extract_choice(answers.get("root_cause"), SINK_TRIAGE_QUESTIONS["root_cause"]["criteria"])
        st_choice = _extract_choice(answers.get("sink_tier"), SINK_TRIAGE_QUESTIONS["sink_tier"]["criteria"])
        norm_score = jev_mod.normalize_score(answers.get("reusability_score"))

        if rc_valid is not None or st_valid is not None or rc_choice is not None or st_choice is not None or norm_score is not None:
            jev_source = "live_or_mock"
            if (rc_valid is not None and rc_valid < 0.30) or (st_valid is not None and st_valid < 0.30):
                root_cause = rc_choice or "spec_gap"
                sink_tier = "tier_0_none"
                reusability_score = 0.0
            else:
                root_cause = rc_choice or h_cause
                if norm_score is not None:
                    reusability_score = round(float(norm_score), 4)
                if st_choice is not None:
                    sink_tier = st_choice
                elif root_cause in {"runtime_ui_perf", "cross_repo_shared_drift"} and reusability_score >= 0.60:
                    sink_tier = "tier_3_qa_or_shared"
                elif reusability_score < 0.20:
                    sink_tier = "tier_0_none"
                elif root_cause == "static_antipattern" and reusability_score >= 0.50:
                    sink_tier = "tier_2_skill_rule"
                elif root_cause == "domain_state_edge":
                    sink_tier = "tier_1_repo_test" if reusability_score < 0.75 else "tier_2_skill_rule"
    if h_cause == "cross_repo_shared_drift" or _is_cross_app_mechanism(f"{anomaly_text} {file_hint}"):
        root_cause = h_cause
        sink_tier = h_tier
        reusability_score = h_score
        jev_source = "deterministic_shared_first"

    sink_level_num = _TIER_TO_LEVEL.get(sink_tier, 1)
    sink_tier = _LEVEL_TO_TIER[sink_level_num]
    recommended_target, concise_reason = _recommend_target_and_reason(
        root_cause,
        sink_tier,
        anomaly_text,
        file_hint,
    )
    falcon_hint = (
        "在 Falcon (:19823) 按 ⌘Return 审阅本次 Jev 判断并点 Star，"
        "随后运行 `python3 skills/skill-contract/scripts/skill_contract.py sync-jev-stars --skill howto` 回流黄金样本。"
    )
    proposal_lines = [
        f"- **① AI 预判根因**：`{root_cause}`（复用度 `{reusability_score:.2f}`）— {concise_reason}",
        f"- **② 建议下沉点（4选1）**：`[{sink_level_num}] {sink_tier}` ➔ {recommended_target}",
        "- **③ 拍板与校准**：回复 `yes / 改下沉到 [0-3]` 派单落库；或在 Falcon (`:19823`) 按 `⌘Return` 审阅点 **Star** 回流评测集。",
    ]
    proposal_card_markdown = "\n".join(proposal_lines)

    return {
        "ok": True,
        "mode": "sink-triage",
        "anomaly": anomaly_text,
        "jev_source": jev_source,
        "root_cause": root_cause,
        "sink_tier": sink_tier,
        "sink_level_num": sink_level_num,
        "recommended_target": recommended_target,
        "reusability_score": reusability_score,
        "falcon_review_hint": falcon_hint,
        "questions_schema": SINK_TRIAGE_QUESTIONS,
        "tier_options": list(CRYSTALLIZATION_TIER_OPTIONS),
        "proposal_card_markdown": proposal_card_markdown,
    }


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Lee 极简业务流与自演化闭环图 (Minimalist Flow & Evolution Map)</title>
<style>
  :root { --bg: #0b0f19; --card: #131b2e; --card-hover: #19233c; --border: #263554; --text: #f8fafc; --muted: #94a3b8; --blue: #38bdf8; --amber: #f59e0b; --purple: #a855f7; --green: #22c55e; --teal: #14b8a6; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", sans-serif; background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header { height: 60px; padding: 0 28px; border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; background: rgba(11, 15, 25, 0.9); }
  .title { font-size: 15px; font-weight: 700; letter-spacing: -0.01em; }
  .tabs { display: flex; gap: 8px; }
  .tab { padding: 6px 14px; border-radius: 999px; font-size: 12.5px; font-weight: 600; background: transparent; border: 1px solid var(--border); color: var(--muted); cursor: pointer; transition: all 0.16s; }
  .tab:hover { color: #fff; border-color: #3b5280; }
  .tab.active { background: rgba(56, 189, 248, 0.15); border-color: var(--blue); color: #fff; }
  main { flex: 1; display: grid; grid-template-columns: 1fr 400px; overflow: hidden; }
  .canvas { display: flex; flex-direction: column; justify-content: center; align-items: center; padding: 40px 48px; gap: 44px; background-image: radial-gradient(rgba(255,255,255,0.04) 1px, transparent 1px); background-size: 28px 28px; overflow-y: auto; }
  .section-caption { font-size: 11.5px; font-weight: 600; color: var(--muted); letter-spacing: 0.05em; text-transform: uppercase; margin-bottom: 14px; text-align: center; }
  .flow-wrap { width: 100%; max-width: 1040px; }
  .nodes-row { display: grid; grid-template-columns: repeat(5, 1fr); gap: 18px; align-items: stretch; }
  .node { background: var(--card); border: 1.5px solid var(--border); border-radius: 14px; padding: 18px 16px; cursor: pointer; transition: all 0.18s ease; display: flex; flex-direction: column; justify-content: space-between; gap: 10px; position: relative; }
  .node:hover { transform: translateY(-3px); background: var(--card-hover); border-color: var(--blue); }
  .node.active { border-color: var(--blue); box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.25); }
  .node.highlighted { border-color: var(--amber); box-shadow: 0 0 20px rgba(245, 158, 11, 0.35); }
  .node.dimmed, .loop-pill.dimmed { opacity: 0.22; }
  .node-step { font-size: 11px; font-weight: 700; color: var(--blue); display: flex; justify-content: space-between; }
  .node-title { font-size: 15px; font-weight: 700; color: #fff; line-height: 1.3; }
  .node-one-liner { font-size: 12px; color: var(--muted); line-height: 1.45; }
  .node-foot { font-size: 11px; color: #cbd5e1; padding-top: 8px; border-top: 1px solid rgba(255,255,255,0.06); display: flex; justify-content: space-between; align-items: center; }
  .anomaly-banner { width: 100%; max-width: 1040px; background: rgba(245, 158, 11, 0.08); border: 1px dashed rgba(245, 158, 11, 0.45); border-radius: 12px; padding: 14px 20px; display: flex; align-items: center; justify-content: space-between; gap: 16px; cursor: pointer; transition: all 0.16s; }
  .anomaly-banner:hover, .anomaly-banner.active { background: rgba(245, 158, 11, 0.15); border-color: var(--amber); }
  .anomaly-left { display: flex; align-items: center; gap: 12px; }
  .anomaly-title { font-size: 13.5px; font-weight: 700; color: #fde68a; }
  .anomaly-sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .anomaly-cta { font-size: 11.5px; color: #fde68a; padding: 5px 10px; border-radius: 6px; background: rgba(245, 158, 11, 0.18); white-space: nowrap; }
  .loops-row { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; }
  .loops-ext-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-top: 12px; }
  .loop-pill { background: var(--card); border: 1.5px solid var(--border); border-radius: 12px; padding: 14px 16px; cursor: pointer; transition: all 0.18s ease; display: flex; flex-direction: column; gap: 6px; }
  .loop-pill:hover { transform: translateY(-2px); border-color: var(--amber); }
  .loop-pill.active { border-color: var(--amber); box-shadow: 0 0 0 3px rgba(245, 158, 11, 0.25); }
  .loop-pill.backlog { border-style: dashed; border-color: rgba(20, 184, 166, 0.45); }
  .loop-top { display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--muted); }
  .loop-name { font-size: 13.5px; font-weight: 700; color: #fff; }
  .loop-dest { font-size: 11.5px; color: #fde68a; }
  aside { background: #0e1422; border-left: 1px solid var(--border); padding: 24px 22px; overflow-y: auto; display: flex; flex-direction: column; gap: 18px; }
  .drawer-tag { display: inline-block; font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 5px; margin-bottom: 8px; background: rgba(56, 189, 248, 0.16); color: var(--blue); }
  .drawer-title { font-size: 17px; font-weight: 700; color: #fff; margin-bottom: 6px; }
  .drawer-desc { font-size: 13px; color: var(--muted); line-height: 1.55; }
  .drawer-section { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; display: flex; flex-direction: column; gap: 8px; }
  .drawer-section h4 { font-size: 12px; color: #cbd5e1; text-transform: uppercase; letter-spacing: 0.04em; }
  .chip-list { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip { font-size: 11.5px; padding: 4px 9px; border-radius: 6px; background: rgba(255,255,255,0.06); color: #f1f5f9; }
  .chip.skill { background: rgba(56, 189, 248, 0.15); color: #bae6fd; border: 1px solid rgba(56, 189, 248, 0.3); }
  .chip.shared { background: rgba(168, 85, 247, 0.18); color: #e9d5ff; border: 1px solid rgba(168, 85, 247, 0.35); }
  .step-list { padding-left: 16px; display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; color: #cbd5e1; line-height: 1.5; }
</style>
</head>
<body>
<header>
  <div class="title">🧭 Lee 业务流 ⇄ 异常下沉自演化图（首屏 &gt;70% 留白 · 点击展开细节）</div>
  <div class="tabs">
    <button class="tab active" onclick="setScenario('app', this)">📱 实现一个 App</button>
    <button class="tab" onclick="setScenario('skill', this)">🛠️ 演进一个 Skill</button>
    <button class="tab" onclick="setScenario('daily', this)">📬 日常信息与投研</button>
  </div>
</header>

<main>
  <div class="canvas" onclick="clearSelection()">
    <div class="flow-wrap">
      <div class="section-caption">🚀 正向交付流（左 ➔ 右 · 点击任意阶段在右侧查看挂载的 Skills 与通用底座）</div>
      <div class="nodes-row" id="nodes-row"></div>
    </div>

    <div class="anomaly-banner" id="anomaly-banner" onclick="event.stopPropagation(); showAnomalyProtocol()">
      <div class="anomaly-left">
        <span style="font-size:22px">⚡</span>
        <div>
          <div class="anomaly-title">人发现异常 / 打回重做 ➔ 「先修问题 + Jev 预判 3 行下沉提案卡 ➔ 人一句话拍板下沉」</div>
          <div class="anomaly-sub">解决“AI 判断根因可能跑偏”与“修完异常怎么顺手变成护栏”的核心枢纽（howto_flow.py --sink-triage）</div>
        </div>
      </div>
      <span class="anomaly-cta">查看三步闭环 👉</span>
    </div>

    <div class="flow-wrap">
      <div class="section-caption">🧬 逆向自我演化回路（右 ➔ 左 · 点击高亮它自动更新上方哪个阶段）</div>
      <div class="loops-row" id="loops-core"></div>
      <div class="loops-ext-row" id="loops-ext"></div>
    </div>
  </div>

  <aside id="drawer"></aside>
</main>

<script>
const SCENARIOS = __SCENARIOS_JSON__;
const LOOPS = __LOOPS_JSON__;
let cur = 'app';

function render() {
  const row = document.getElementById('nodes-row');
  row.innerHTML = '';
  SCENARIOS[cur].forEach(s => {
    const el = document.createElement('div');
    el.className = 'node';
    el.id = 'node-' + s.id;
    el.onclick = (e) => { e.stopPropagation(); selectNode(s); };
    el.innerHTML = `
      <div>
        <div class="node-step"><span>${s.step}</span><span>➔</span></div>
        <div class="node-title">${s.title}</div>
      </div>
      <div class="node-one-liner">${s.oneLiner}</div>
      <div class="node-foot">
        <span>${s.skills.length} Skills · ${s.shared.length} 底座</span>
        <span style="color:var(--blue)">详情 ›</span>
      </div>
    `;
    row.appendChild(el);
  });

  const cWrap = document.getElementById('loops-core');
  const eWrap = document.getElementById('loops-ext');
  cWrap.innerHTML = '';
  eWrap.innerHTML = '';
  LOOPS.forEach(l => {
    const pill = document.createElement('div');
    pill.className = 'loop-pill' + (l.type === 'backlog' ? ' backlog' : '');
    pill.id = 'loop-' + l.id;
    pill.onclick = (e) => { e.stopPropagation(); selectLoop(l); };
    pill.innerHTML = `
      <div class="loop-top"><span>${l.status}</span><span>🔄</span></div>
      <div class="loop-name">${l.name}</div>
      <div class="loop-dest">${l.dest}</div>
    `;
    (l.type === 'core' ? cWrap : eWrap).appendChild(pill);
  });
}

function clearSelection() {
  document.querySelectorAll('.node, .loop-pill, .anomaly-banner').forEach(el => {
    el.classList.remove('active', 'highlighted', 'dimmed');
  });
}

function selectNode(s) {
  clearSelection();
  document.getElementById('node-' + s.id).classList.add('active');
  const relatedLoops = LOOPS.filter(l => l.targets.includes(s.id));
  document.querySelectorAll('.loop-pill').forEach(el => {
    const id = el.id.replace('loop-', '');
    if (relatedLoops.some(r => r.id === id)) el.classList.add('active');
    else el.classList.add('dimmed');
  });

  document.getElementById('drawer').innerHTML = `
    <div>
      <span class="drawer-tag">${s.step} · 正向阶段详情</span>
      <div class="drawer-title">${s.title}</div>
      <div class="drawer-desc">${s.oneLiner}</div>
    </div>
    <div class="drawer-section">
      <h4>📐 How-To 节点与交接物</h4>
      <div style="font-size:12.5px;color:#fff"><b>${s.howto}</b></div>
      <div style="font-size:12px;color:var(--muted)">标准产出：<code>${s.output}</code></div>
    </div>
    <div class="drawer-section">
      <h4>🛠️ 这一步调用的 Skills</h4>
      <div class="chip-list">${s.skills.map(k => `<span class="chip skill">${k}</span>`).join('')}</div>
    </div>
    <div class="drawer-section">
      <h4>🟣 底层复用的通用组件 (#shared)</h4>
      <div class="chip-list">${s.shared.map(k => `<span class="chip shared">${k}</span>`).join('')}</div>
    </div>
    <div class="drawer-section">
      <h4>🧬 谁在自我演化这一步？</h4>
      <ul class="step-list">
        ${relatedLoops.map(r => `<li><b>${r.name}</b>：${r.where}</li>`).join('')}
      </ul>
    </div>
  `;
}

function selectLoop(l) {
  clearSelection();
  document.getElementById('loop-' + l.id).classList.add('active');
  document.querySelectorAll('.node').forEach(el => {
    const id = el.id.replace('node-', '');
    if (l.targets.includes(id)) el.classList.add('highlighted');
    else el.classList.add('dimmed');
  });

  document.getElementById('drawer').innerHTML = `
    <div>
      <span class="drawer-tag" style="background:rgba(245,158,11,0.18);color:#fde68a">${l.status} · 逆向自演化回路</span>
      <div class="drawer-title">${l.name}</div>
      <div class="drawer-desc">已在左侧用 🟡 高亮它自动反哺更新的正向阶段（${l.dest}）。</div>
    </div>
    <div class="drawer-section">
      <h4>1️⃣ 触发信号（什么时候启动）</h4>
      <div style="font-size:12.5px;color:#fff">${l.trigger}</div>
    </div>
    <div class="drawer-section">
      <h4>2️⃣ 复盘与提炼引擎（由哪个 Skill 处理）</h4>
      <div style="font-size:12.5px;color:#bae6fd">${l.how}</div>
    </div>
    <div class="drawer-section">
      <h4>3️⃣ 下沉落点与粒度边界（改哪里）</h4>
      <div style="font-size:12.5px;color:#fde68a">${l.where}</div>
    </div>
  `;
}

function showAnomalyProtocol() {
  clearSelection();
  document.getElementById('anomaly-banner').classList.add('active');
  document.getElementById('drawer').innerHTML = `
    <div>
      <span class="drawer-tag" style="background:rgba(245,158,11,0.2);color:#fde68a">⚡ 核心机制 · 人机协同四级下沉</span>
      <div class="drawer-title">人发现异常 ➔ 重修 + 顺手下沉三步法</div>
      <div class="drawer-desc">解决“AI 自己判断根因可能跑偏”与“修完 Bug 忘了沉淀护栏”的矛盾：<b>AI 负责修好并通过 Jev 预判 3 行单选提案卡，人握最终拍板权（L4 Oracle）。</b></div>
    </div>
    <div class="drawer-section">
      <h4>Step 1 · 先止血修好当前异常 + Jev 预判「3行下沉提案卡」</h4>
      <ul class="step-list">
        <li>运行 <code>howto_flow.py --sink-triage "&lt;异常描述&gt;"</code>，修完问题后<b>绝不擅自改全局 Skill</b>（防误判污染），在回复末尾附 3 行卡片：</li>
        <li>① <b>AI 预判根因</b>：<code>spec_gap</code> / <code>static_antipattern</code> / <code>runtime_ui_perf</code> / <code>domain_state_edge</code></li>
        <li>② <b>建议下沉点（四级漏斗 4选1）</b>：<br/>
          • <code>[0] tier_0_none</code>：仅修本次（偶发/笔误，不下沉）<br/>
          • <code>[1] tier_1_repo_test</code>：补单仓单测（Repo 级业务状态机边界）<br/>
          • <code>[2] tier_2_skill_rule</code>：扩现有 Skill 的 L1 案例（3-5行）或 L2 静态脚本（&lt;10ms）<br/>
          • <code>[3] tier_3_qa_or_shared</code>：入 apple-qa-explorer 探针（QA-001..008）或 shared-* 纯机制组件
        </li>
      </ul>
    </div>
    <div class="drawer-section">
      <h4>Step 2 · 你一句话裁决或 Falcon ⌘Return 加星</h4>
      <ul class="step-list">
        <li>若根因偏离，直接说<b>“不是这个原因，是因为 X，改下沉到 [0-3]”</b>；</li>
        <li>若预判准确，直接回 <b><code>yes / 按建议下沉</code></b>，或在 Falcon (<code>:19823</code>) 按 <code>⌘Return</code> 点 <b>Star</b>（<code>sync-jev-stars</code> 回流评测集）。</li>
      </ul>
    </div>
    <div class="drawer-section">
      <h4>Step 3 · 后台自动派单完成下沉</h4>
      <ul class="step-list">
        <li>仅在确认后，M2 才派独立 M1 将规则写入对应 Skill / QA 探针 / Shared 组件，保证每次踩坑都 100% 转化为精准护栏。</li>
      </ul>
    </div>
  `;
}

function setScenario(sc, btn) {
  cur = sc;
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  render();
  showAnomalyProtocol();
}

render();
showAnomalyProtocol();
</script>
</body>
</html>
"""


def build_flow_map_html() -> str:
    scenarios_json = json.dumps(FLOW_MAP_SCENARIOS, ensure_ascii=False)
    loops_json = json.dumps(list(SELF_EVOLUTION_LOOPS), ensure_ascii=False)
    return _HTML_TEMPLATE.replace("__SCENARIOS_JSON__", scenarios_json).replace("__LOOPS_JSON__", loops_json)


def render_flow_map(
    *,
    output_path: Path | str | None = None,
    open_browser: bool = False,
) -> dict[str, Any]:
    target = Path(output_path) if output_path is not None else DEFAULT_MAP_OUTPUT
    resolved = target.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    html = build_flow_map_html()
    resolved.write_text(html, encoding="utf-8")

    opened = False
    if open_browser:
        try:
            opened = bool(webbrowser.open(resolved.as_uri()))
        except Exception:
            opened = False

    core_loops = [lp for lp in SELF_EVOLUTION_LOOPS if lp["type"] == "core"]
    backlog_loops = [lp for lp in SELF_EVOLUTION_LOOPS if lp["type"] == "backlog"]
    text_summary = (
        f"# How-To Minimalist Flow & Self-Evolution Map\n"
        f"- Output HTML: {resolved}\n"
        f"- Scenarios (3): {', '.join(FLOW_MAP_SCENARIOS.keys())} (5 forward stages each)\n"
        f"- Reverse Self-Evolution Loops (7): {len(core_loops)} core built + {len(backlog_loops)} backlog (TIA-1174)\n"
    )
    return {
        "ok": True,
        "mode": "map",
        "output_path": str(resolved),
        "opened": opened,
        "whitespace_ratio_target": ">70%",
        "scenarios": list(FLOW_MAP_SCENARIOS.keys()),
        "forward_stage_count": 5,
        "loops_core_count": len(core_loops),
        "loops_backlog_count": len(backlog_loops),
        "loops": list(SELF_EVOLUTION_LOOPS),
        "scenario_details": FLOW_MAP_SCENARIOS,
        "text": text_summary,
    }


REUSE_SKILL_RULES: tuple[dict[str, Any], ...] = (
    {"skill": "my-designer", "role": "SwiftUI View / 120Hz PreviewHostKit / 视觉回溯与 OS 原生动态外观契约", "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview(?:host(?:kit)?)?\b|\bliquid\s*glass\b|\bvisual\s*traceback\b|预览|运动页|页面|界面|设计|布局|留白|外观|色板|\bui\b|\bux\b)"},
    {"skill": "design-studio", "role": "灵感库入库、60-30-10 实测色板 (--measure-palette) 与 Web/Gallery 选型", "pattern": r"(?i)(?:\b60-30-10\b|\bmeasure-palette\b|\bgallery\b|\bvault\b|色板|灵感|画廊|动效)"},
    {"skill": "xcode-cli", "role": "SwiftPM / xcodebuild 构建测试路由与 Apple 预推门禁", "pattern": r"(?i)(?:\bswift(?:ui|pm|data)?\b|\bxcode(?:build)?\b|\bios\b|\bmacos\b|\bwatchos\b|\bvitalstride\b|\bvoxpocket\b|\bpreview\b|重构|运动页|运动页面|编译|构建)"},
    {"skill": "ios-concurrency-swiftui", "role": "Swift 6 Sendable/Actor 隔离、Observation 状态身份与 120Hz 弹簧/触觉反馈", "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bsendable\b|\bmainactor\b|\bobservation\b|动画|手势|并发|状态)"},
    {"skill": "ios-architecture-testing", "role": "iOS 状态驱动导航、SwiftData 迁移与 Swift Testing 参数化回归门禁", "pattern": r"(?i)(?:\bswiftdata\b|\bswift\s*testing\b|\bcloudkit\b|\bhealthkit\b|导航|状态机|迁移|架构)"},
    {"skill": "ios-debugging-performance", "role": "iOS/macOS 掉帧 Instruments 剖析、MenuBar 签名公证与提审门禁", "pattern": r"(?i)(?:\binstruments\b|\bxctrace\b|掉帧|卡顿|性能|内存|公证)"},
    {"skill": "apple-qa-explorer", "role": "AXUIElement / ScreenCaptureKit / simctl 无侵入运行态探查 (QA-001..008)", "pattern": r"(?i)(?:\bqa-00[1-8]\b|\baxuielement\b|\bsimctl\b|遮挡|热区|真机|模拟器|\bqa\b)"},
    {"skill": "aidash-metrics", "role": "AIDash 指标与 aidata (L1_raw -> L5_apps) 血缘门禁", "pattern": r"(?i)(?:\baidash\b|\baidata\b|\bmetrics?\b|\broi\b|指标|看板|数仓)"},
    {"skill": "layered-data-warehouse", "role": "ODS/DWD/DWS/ADS 分层数仓建模与增量幂等契约", "pattern": r"(?i)(?:\baidata\b|\bdwd\b|\bdws\b|\bods\b|数仓|血缘|分层)"},
    {"skill": "skill-contract", "role": "渐进式披露技能包四道防爆阀门审计 (audit/eval/hygiene-facts)", "pattern": r"(?i)(?:\bskill(?:-contract|-retro)?\b|\beval-cases\b|\bvalve\b|技能|门禁|阀门)"},
    {"skill": "skill-retro", "role": "技能渐进式自演进、Handoff 四象限蒸馏与 T0 验效消融", "pattern": r"(?i)(?:\bskill-retro\b|\bhandoff-distill\b|\beffectiveness-audit\b|复盘|自进化|消融|水位线)"},
    {"skill": "repo-kit", "role": "shared-ci 仓库级合同 (RG-001..006) 与 verify 门禁治理", "pattern": r"(?i)(?:\brepo-kit\b|\brg-00[1-6]\b|\brepo-contract\b|仓库合同)"},
    {"skill": "code-review", "role": "跨厂商独立双轴审查 (Spec + Quality)", "pattern": r"(?i)(?:\bcode-review\b|\breview\b|审查|评审)"},
    {"skill": "team-lead", "role": "Goal/Task 独立 Worktree 波次编排、jev_client 网关调用与 R10 证据回执", "pattern": r"(?i)(?:\bjev\b|\bfalcon\b|\bsystem\s*one\b|\bworktree\b|\br10\b|\bgoal\b|重构|实现|打分|编排|任务)"},
)

REUSE_SHARED_KIT_RULES: tuple[dict[str, Any], ...] = (
    {"kit": "shared-swift-kits", "component": "PreviewHostKit & Shared Swift Infra", "reason": "复用 120Hz 原生 PreviewHostKit 预览容器与跨 App 通用 Swift 基础设施，严禁重造预览宿主或私有容器", "pattern": r"(?i)(?:\bswift(?:ui)?\b|\b120hz\b|\bpreview(?:host(?:kit)?)?\b|\bvitalstride\b|\bvoxpocket\b|\bios\b|\bmacos\b|预览|运动页|运动页面)"},
    {"kit": "shared-design-system", "component": "Strata Tokens & Semantic Dynamic Appearance", "reason": "复用 Strata 60-30-10 语义动态色板与通用视觉组件，100% 绑定 OS 原生动态系统外观，严禁硬编码色值或自建 .designTheme", "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview\b|\bui\b|\bdesign\b|\bvitalstride\b|运动页|运动页面|页面|界面|色板|主题|外观|预览|样式)"},
    {"kit": "shared-telemetry", "component": "Unified Telemetry Schema & Event Bridge", "reason": "复用统一遥测 Schema 与埋点采集桥接层，避免单仓散落私有埋点格式", "pattern": r"(?i)(?:\btelemetry\b|\baidata\b|\baidash\b|\bmetrics?\b|\bjev\b|\bfalcon\b|埋点|遥测|指标|轨迹|打分)"},
    {"kit": "shared-ci", "component": "RG-001..006 Repo Gates & design_contract.py", "reason": "复用仓库级 RG-001..006 确定性门禁与 design_contract.py 静态校验，禁止复制 lint 脚本", "pattern": r"(?i)(?:\bci\b|\bverify\b|\brg-00[1-6]\b|\bgate\b|\blint\b|\bswift(?:ui)?\b|重构|门禁|校验)"},
)

REUSE_SCRIPT_RULES: tuple[dict[str, Any], ...] = (
    {"script": "skills/team-lead/scripts/jev_client.py", "symbol": "jev_decide / normalize_score", "reason": "统一经 Falcon (:19823/v1/systemone) 调用 Jev 快思考判断与 score 四级量表归一化，严禁裸调 :7024 或重写 HTTP 鉴权", "pattern": r"(?i)(?:\bjev\b|\bfalcon\b|\bsystem\s*one\b|\bnoul\b|\bscore\b|打分|快思考|判别|预判)"},
    {"script": "skills/my-designer/scripts/verify_design_cases.py", "symbol": "route / jev-gate", "reason": "复用设计路由、120Hz 预览证据链与视觉门禁校验", "pattern": r"(?i)(?:\bswiftui\b|\b120hz\b|\bpreview\b|\bvitalstride\b|\bui\b|运动页|运动页面|预览|界面|设计)"},
    {"script": "skills/skill-contract/scripts/skill_contract.py", "symbol": "audit / eval / hygiene-facts", "reason": "复用四道防爆阀门与零 Token 回归评测执行器", "pattern": r"(?i)(?:\bskill\b|\bcontract\b|\baudit\b|\beval\b|技能|阀门|门禁)"},
    {"script": "skills/team-lead/scripts/feedback_guard.py", "symbol": "pre-review-check", "reason": "复用 Owned Paths 隔离、隐私路径脱敏与 R10 回执确定性门禁", "pattern": r"(?i)(?:\bworktree\b|\br10\b|\bbrief\b|\breview\b|重构|运动页|运动页面|实现|任务)"},
    {"script": "skills/howto/scripts/howto_flow.py", "symbol": "--lookup / --reuse-manifest / --sink-triage", "reason": "复用 How-To 图谱检索、事前必复用清单生成与异常四级下沉预判", "pattern": r".+"},
)


def build_reuse_manifest(
    task_query: str,
    *,
    lookup_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    clean_query = redact_text(str(task_query or "").strip())
    if not clean_query:
        raise ValueError("task_query for --reuse-manifest must be non-empty")

    matched_skills: list[dict[str, str]] = []
    seen_skills: set[str] = set()
    for rule in REUSE_SKILL_RULES:
        if re.search(rule["pattern"], clean_query):
            seen_skills.add(rule["skill"])
            matched_skills.append({"skill": rule["skill"], "role": rule["role"], "source": "domain_keyword"})
    if isinstance(lookup_payload, Mapping):
        for sk in lookup_payload.get("target_skills") or ():
            sk_name = str(sk).strip()
            if sk_name and sk_name not in seen_skills:
                seen_skills.add(sk_name)
                role = next((r["role"] for r in REUSE_SKILL_RULES if r["skill"] == sk_name), "How-To 路由匹配的领域技能与标准作业流")
                matched_skills.append({"skill": sk_name, "role": role, "source": "howto_lookup"})
    if "team-lead" not in seen_skills:
        matched_skills.append({"skill": "team-lead", "role": "Goal/Task 独立 Worktree 编排与 R10 证据回执门禁", "source": "default_guard"})

    matched_kits = [
        {"kit": r["kit"], "component": r["component"], "reason": r["reason"]}
        for r in REUSE_SHARED_KIT_RULES
        if re.search(r["pattern"], clean_query)
    ]
    if not matched_kits:
        matched_kits.append({"kit": "shared-ci", "component": "RG-001..006 Repo Gates", "reason": "复用仓库级确定性门禁与通用基础设施，禁止重造校验轮子"})

    matched_scripts = [
        {"script": r["script"], "symbol": r["symbol"], "reason": r["reason"]}
        for r in REUSE_SCRIPT_RULES
        if re.search(r["pattern"], clean_query)
    ]

    blind_critique = {
        "protocol": "Zero-Hint Blind Critique（一句盲测法）",
        "rule": "先用不带规则提示的极简指令盲测强模型：若模型自带常识即可一次答对（base_model_blind_pass=true），严禁写入 Skill 文档充数；仅用 --sink-triage 沉淀模型猜不到的本机架构、私有路径或反直觉真 Delta。",
        "post_flight_audit": "事后由 skill-retro 查重审计（handoff-distill 四象限水位线 + effectiveness-audit T0 验效与冗余常识消融）",
    }

    skills_md = "；".join(f"`{it['skill']}`（{it['role']}）" for it in matched_skills)
    kits_md = "；".join(f"`{it['kit']}` · {it['component']}（{it['reason']}）" for it in matched_kits)
    scripts_md = "；".join(f"`{it['script']}`（`{it['symbol']}`：{it['reason']}）" for it in matched_scripts)
    md_lines = [
        "## ♻️ 必复用现成资产（禁止重造）",
        f"- **任务范围**：{clean_query}",
        f"- **必复用 Skills (`must_reuse_skills`)**：{skills_md}",
        f"- **必复用 Shared 组件 (`must_reuse_shared_kits`)**：{kits_md}",
        f"- **必复用确定性脚本 (`must_reuse_scripts`)**：{scripts_md}",
        f"- **一句盲测法与事后审计**：{blind_critique['rule']}（{blind_critique['post_flight_audit']}）。",
    ]
    reuse_markdown = "\n".join(md_lines)
    return redact_obj({
        "ok": True, "mode": "reuse-manifest", "query": clean_query, "task_query": clean_query,
        "must_reuse_skills": matched_skills, "must_reuse_shared_kits": matched_kits,
        "must_reuse_scripts": matched_scripts, "zero_hint_blind_critique": blind_critique,
        "post_flight_audit": blind_critique["post_flight_audit"], "reuse_manifest_markdown": reuse_markdown,
    })

if __name__ == "__main__":
    raise SystemExit(_sink_main())
